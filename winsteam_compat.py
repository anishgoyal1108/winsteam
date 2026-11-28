#!/usr/bin/env python3
"""Decide whether the prebuilt Wine payload fits an installed Proton build,
and record what was measured about each release.

Two separate questions are answered here, and since WinSteam 0.2.0 they are
kept apart in the index:

    status   does WinSteam work on this build at all? That needs the
             native-Steam proton patch (module 10) to apply and the build's
             D7VK to be the one the overlay payload (module 40) was built
             from. This is what puts a release on the whitelist.
    cef_gpu  can the Steam client UI render on a GPU that is not driving the
             display? Either the optional cross-GPU CEF payload (module 30)
             fits the build, or the build does not need it (see
             native_cross_gpu). When neither holds, the client UI renders in
             software and nothing else changes.

The fingerprint below answers only whether the payload fits.

`patches/30-wine-cross-gpu-cef.sh` does not patch anything: it replaces the
release's own `win32u.so` and `winewayland.so` with two libraries built from
`wine-wineland` PR 2. Those files sit on Wine's *internal* unix-side ABI, which
is rebuilt as one unit per release and is guaranteed nowhere:

  * the PE `win32u.dll` reaches the unix `win32u.so` by syscall *number*, not
    by name, so a build that adds or removes one Nt* entry renumbers the rest;
  * `win32u.so` hands function-pointer structs to the unix drivers that are
    *not* replaced (`winex11.so`, `winevulkan.so`);
  * everything talks to `wineserver` over wire structures shared with the
    `ntdll.so` that is also not replaced.

Answering "does it fit?" by comparing the release tag against one string would
be a proxy for "this is the combination that was tested", and a bad one: it
rejects a sibling build whose crossings are byte-for-byte the ones the payload
was built against, so a first-time setup on any other release would fail at
the last patch with nothing the user could do about it.

What is compared instead is the surface the payload actually crosses:

    pe_syscalls         win32u.dll's (name, ordinal, syscall number) table
    win32u_exports      what the release's own win32u.so offers the rest of
                        the tree -- the surface the payload has to reproduce
    cross_driver_demand the win32u symbols the *untouched* unix drivers import
    ntdll_exports       the unix-lib surface the payload consumes

All four are read out of the release itself, so CI can fingerprint a build
without having a payload, and the client can fingerprint the tree it just
extracted without asking anyone. Equal fingerprint means every crossing the
payload makes is identical to the one it was built against.

It is still a fingerprint, not a proof. Struct *layouts* passed across those
crossings do not appear in any symbol table, and a build that moves a field
while keeping every name and number would pass this check and corrupt memory
at runtime. So the fingerprint is deliberately an equality test against a
recorded value rather than a compatibility heuristic: a build earns it by
matching what was tested, not by looking close enough.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import time
from pathlib import Path
from collections.abc import Sequence
from typing import Any, TypedDict

# Bumped when the component set changes, so an index written by an older
# version is not silently compared against fingerprints that mean something
# else. It is part of the hashed input for exactly that reason.
#
# winsteam/compat.py, which reads the index for the dropdowns, pins the same
# number. The two are deliberately separate modules -- this one has to run
# from a patch script with nothing but python3 and pefile, with no winsteam
# package on the path -- so a test asserts they still agree.
SCHEMA = 1

# The two libraries the payload replaces. Their own contents say nothing about
# whether the payload fits -- they are what gets thrown away -- but the tree
# has to be read *before* the swap, so a re-run reads the copies the module
# keeps beside them.
REPLACED = ("win32u.so", "winewayland.so")

UNIX_DIR = "files/lib/wine/x86_64-unix"
WIN_DIR = "files/lib/wine/x86_64-windows"

# A string from upstream wine-salkim 915c504286 ("winewayland.drv: Identify
# the compositor GPU"). A winewayland.so that carries it is from a
# Wine that looks up which GPU the compositor runs on, and such a build was
# measured to present the client UI from another GPU with no payload at all
# (wineland-11.0-20261124: UI rendered on an RTX 5090, display on
# an RX 9060 XT). The nine older builds on hand and the payload itself do not
# carry it. That the commit is the cause was not isolated; it is the marker
# for "this Wine generation", and patches/30-wine-cross-gpu-cef.sh greps for
# the same bytes (a test keeps the two spellings equal).
NATIVE_CROSS_GPU_MARKER = b"compositor main device PCI identity unavailable"

SHT_DYNSYM = 11
SHN_UNDEF = 0


class CompatError(Exception):
    """The tree could not be read, so no verdict is possible.

    Never treated as "compatible": every caller fails closed on it.
    """


# ---------------------------------------------------------------------------
# ELF, by hand
#
# binutils is not a dependency of this project -- preflight asks for curl, tar,
# patch, python3 and pefile -- so shelling out to nm would add one on the path
# where the failure is least recoverable. .dynsym is a fixed-layout table; the
# 40 lines below are cheaper than the dependency.
def _sections(data: bytes, path: Path) -> list[dict[str, int]]:
    if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        raise CompatError(f"not a 64-bit little-endian ELF file: {path}")
    (e_shoff,) = struct.unpack_from("<Q", data, 0x28)
    e_shentsize, e_shnum, _e_shstrndx = struct.unpack_from("<HHH", data, 0x3A)
    out = []
    for i in range(e_shnum):
        offset = e_shoff + i * e_shentsize
        if offset + e_shentsize > len(data):
            raise CompatError(f"truncated section table: {path}")
        _name, typ, _flags, _addr, off, size, link, _info, _align, entsize = (
            struct.unpack_from("<IIQQQQIIQQ", data, offset))
        out.append({"type": typ, "off": off, "size": size, "link": link,
                    "entsize": entsize})
    return out


def _string_at(data: bytes, base: int, offset: int) -> str:
    end = data.find(b"\0", base + offset)
    if end < 0:
        raise CompatError("unterminated string in .dynstr")
    return data[base + offset:end].decode("utf-8", "replace")


def dynsym(path: Path) -> tuple[set[str], set[str]]:
    """(defined, undefined) symbol names from .dynsym.

    Defined is what the library offers other libraries; undefined is what it
    needs from them. Those two sets are the only part of an ELF file that
    describes a crossing without disassembling it.
    """
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise CompatError(f"cannot read {path}: {exc}") from exc
    defined: set[str] = set()
    undefined: set[str] = set()
    # A file cut short, or a header that points past its end, fails inside
    # the reads below. It is a tree that cannot be measured, which callers
    # answer with no verdict, never with "does not fit".
    try:
        sections = _sections(data, path)
        for section in sections:
            if section["type"] != SHT_DYNSYM or not section["entsize"]:
                continue
            strtab = sections[section["link"]]
            for i in range(section["size"] // section["entsize"]):
                offset = section["off"] + i * section["entsize"]
                st_name, _info, _other, st_shndx, _value, _size = (
                    struct.unpack_from("<IBBHQQ", data, offset))
                if not st_name:
                    continue
                name = _string_at(data, strtab["off"], st_name)
                (undefined if st_shndx == SHN_UNDEF else defined).add(name)
    except (struct.error, IndexError) as exc:
        raise CompatError(f"malformed ELF file {path}: {exc}") from exc
    if not defined and not undefined:
        raise CompatError(f"no dynamic symbols in {path}")
    return defined, undefined


# ---------------------------------------------------------------------------
def syscall_table(dll: Path) -> list[tuple[str, int, int | None]]:
    """(name, ordinal, syscall number) for every export of win32u.dll.

    The number is the immediate of the `mov eax, imm32` in the export's stub,
    which is how the PE side addresses the unix side. Names and ordinals alone
    would miss a renumbering, which is the failure this check exists to catch.
    """
    try:
        import pefile
    except ImportError as exc:  # pragma: no cover - preflight requires it
        raise CompatError("python-pefile is required to read win32u.dll") from exc
    try:
        pe = pefile.PE(str(dll), fast_load=True)
        pe.parse_data_directories(
            directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_EXPORT"]])
        image = pe.get_memory_mapped_image()
        symbols = pe.DIRECTORY_ENTRY_EXPORT.symbols
    except Exception as exc:  # pefile raises its own hierarchy
        raise CompatError(f"cannot read {dll}: {exc}") from exc
    table: list[tuple[str, int, int | None]] = []
    for export in symbols:
        if not export.name:
            continue
        stub = image[export.address:export.address + 16]
        number = None
        for offset in range(min(8, max(0, len(stub) - 5))):
            if stub[offset] == 0xB8:  # mov eax, imm32
                number = int.from_bytes(stub[offset + 1:offset + 5], "little")
                break
        table.append((export.name.decode("utf-8", "replace"), export.ordinal,
                      number))
    if not table:
        raise CompatError(f"no exports in {dll}")
    return sorted(table)


def stock(path: Path) -> Path:
    """The release's own file, even after the payload has replaced it.

    A second run of setup would otherwise fingerprint the payload against
    itself and call every tree compatible.
    """
    original = path.with_name(path.name + ".winsteam-orig")
    return original if original.is_file() else path


def native_cross_gpu(tool_dir: str | Path) -> bool:
    """Whether the build presents the client UI from any GPU by itself.

    Read from the winewayland.so that is installed, not the kept original:
    what matters is the library a session will load. The payload is built
    from such a build's own source and carries the marker too, so this says
    nothing about whether the payload is installed: that is a byte
    comparison (`30-wine-cross-gpu-cef.sh active`, cef_payload_active).

    "By itself" is about drawing only. Such a build hands the compositor the
    render GPU's dma-bufs, which a compositor on another GPU may be unable
    to import; the payload exists to give it system memory instead.
    """
    try:
        data = (Path(tool_dir) / UNIX_DIR / "winewayland.so").read_bytes()
    except OSError:
        return False
    return NATIVE_CROSS_GPU_MARKER in data


def components(tool_dir: str | Path) -> dict[str, Any]:
    """The four crossings, as comparable data rather than a hash."""
    tool = Path(tool_dir)
    unix = tool / UNIX_DIR
    if not unix.is_dir():
        raise CompatError(f"no {UNIX_DIR} in {tool}")
    win32u_defined, _ = dynsym(stock(unix / "win32u.so"))
    ntdll_defined, _ = dynsym(unix / "ntdll.so")

    # What the drivers that keep their release build need from win32u. A
    # payload missing one of these does not fail to load -- the dynamic linker
    # resolves lazily -- it fails when a game first touches that path.
    demand: set[str] = set()
    for library in sorted(unix.glob("*.so")):
        if library.name in REPLACED:
            continue
        _, undefined = dynsym(library)
        demand |= undefined & win32u_defined

    return {
        "schema": SCHEMA,
        "pe_syscalls": [list(entry) for entry in
                        syscall_table(tool / WIN_DIR / "win32u.dll")],
        "win32u_exports": sorted(win32u_defined),
        "cross_driver_demand": sorted(demand),
        "ntdll_exports": sorted(ntdll_defined),
    }


def fingerprint(tool_dir: str | Path) -> str:
    """One hex digest over every crossing. Equal digest, same surface."""
    return component_digests(components(tool_dir))["fingerprint"]


def component_digests(parts: dict[str, Any]) -> dict[str, str]:
    """Per-component digests plus the combined one.

    Reported on a mismatch so the failure names *which* crossing moved, which
    is the difference between "rebuild the payload" and "this is a different
    Wine generation entirely".
    """
    digests = {}
    for key, value in parts.items():
        if key == "schema":
            continue
        blob = json.dumps(value, sort_keys=True, separators=(",", ":"))
        digests[key] = hashlib.sha256(blob.encode()).hexdigest()
    combined = json.dumps({"schema": parts.get("schema", SCHEMA), **digests},
                          sort_keys=True, separators=(",", ":"))
    digests["fingerprint"] = hashlib.sha256(combined.encode()).hexdigest()
    return digests


# ---------------------------------------------------------------------------
def payload_gaps(tool_dir: str | Path, payload_dir: str | Path) -> list[str]:
    """Symbol-level breakage between this payload and this tree.

    Weaker than the fingerprint and not a substitute for it: identical syscall
    numbering is what actually matters, and that is invisible here. This
    catches the crude half -- a payload that cannot satisfy the drivers around
    it -- and it catches it with a message naming the symbol.
    """
    tool = Path(tool_dir)
    payload = Path(payload_dir)
    unix = tool / UNIX_DIR
    parts = components(tool)
    demand = set(parts["cross_driver_demand"])
    payload_defined: set[str] = set()
    payload_undefined: set[str] = set()
    for name in REPLACED:
        defined, undefined = dynsym(payload / name)
        payload_defined |= defined
        payload_undefined |= undefined

    gaps = [f"the release's drivers need win32u.{symbol}, which the payload "
            f"does not export" for symbol in sorted(demand - payload_defined)]

    # Only Wine's own symbols are checked. A libc the payload wants and the
    # release does not is resolved by the host, not by this tree, so counting
    # it would reject builds for a difference that does not exist.
    available = set(payload_defined)
    for library in sorted(unix.glob("*.so")):
        if library.name in REPLACED:
            continue
        defined, _ = dynsym(library)
        available |= defined
    wine_symbols = {s for s in payload_undefined
                    if s.startswith(("__wine", "wine", "Nt", "Rtl", "Ldr"))}
    gaps += [f"the payload needs {symbol}, which this release does not provide"
             for symbol in sorted(wine_symbols - available)]
    return gaps


def expected_fingerprints(patches_dir: str | Path) -> list[str]:
    return list(dict.fromkeys(
        fingerprint for fingerprint, _ in fitted_builds(patches_dir)))


def fitted_builds(patches_dir: str | Path) -> list[tuple[str, str]]:
    """(fingerprint, release) for every build the payload is known to fit,
    from patches/compat-fingerprint: a fingerprint and the release it was
    measured on, per line. A line with no release stands for the one the
    payload was built against (data/wine-cross-gpu-cef/built-against).

    The release is part of it because the fingerprint alone is not enough.
    The payload is two libraries built from one release's Wine source, and it
    replaces the same two in a tree whose every other Wine binary has to come
    from that source too. wineland-11.0-20261119 measures exactly the
    fingerprint of 20261124, 33 Wine commits apart; with the payload of the
    one in the other, the Steam client took 12 GB of memory a second and
    never drew a window. So a build gets the payload when it
    measures a recorded fingerprint *and* is the release that fingerprint was
    recorded for.
    """
    patches = Path(patches_dir)
    path = patches / "compat-fingerprint"
    try:
        text = path.read_text()
    except OSError as exc:
        raise CompatError(f"cannot read {path}: {exc}") from exc
    try:
        built = (patches / "data" / "wine-cross-gpu-cef"
                 / "built-against").read_text().strip()
    except OSError:
        built = ""
    out = []
    for line in text.splitlines():
        fields = line.split("#", 1)[0].split()
        if fields:
            out.append((fields[0], fields[1] if len(fields) > 1 else built))
    if not out:
        raise CompatError(f"{path} records no fingerprint")
    return out


def build_tag(tool_dir: str | Path) -> str:
    """The release name from the build's version stamp, "" if it has none.

    `<tool>/version` is "<build epoch> <tag>": the name the release was
    published under, whatever the directory is called.
    """
    try:
        return (Path(tool_dir) / "version").read_text().split()[1]
    except (OSError, IndexError):
        return ""


def build_epoch(tool_dir: str | Path) -> int:
    """The build timestamp from the release's version stamp.

    `<tool>/version` is "<build epoch> <tag>". The epoch is what orders
    releases: tags do not sort chronologically (".beta10" predates ".1"), and
    the whitelist has to know which of its entries is newest without asking
    the network.
    """
    try:
        first = (Path(tool_dir) / "version").read_text().split()[0]
        return int(first)
    except (OSError, ValueError, IndexError):
        return 0


def check(tool_dir: str | Path, patches_dir: str | Path,
          payload_dir: str | Path | None = None) -> tuple[bool, str]:
    """(fits, explanation). Any doubt is a no."""
    fitted = fitted_builds(patches_dir)
    wanted = [fingerprint for fingerprint, _ in fitted]
    parts = components(tool_dir)
    digests = component_digests(parts)
    if digests["fingerprint"] not in wanted:
        moved = _moved_components(patches_dir, digests)
        detail = (f"changed: {', '.join(moved)}" if moved else
                  "no recorded fingerprint matches this build")
        return False, (
            f"this build's Wine ABI fingerprint is {digests['fingerprint'][:16]}, "
            f"and the payload was built for {wanted[0][:16]} ({detail})")
    tag = build_tag(tool_dir)
    releases = [release for fingerprint, release in fitted
                if fingerprint == digests["fingerprint"]]
    if not tag or tag not in releases:
        named = ", ".join(dict.fromkeys(r for r in releases if r))
        return False, (
            f"this build's Wine ABI fingerprint matches "
            f"({digests['fingerprint'][:16]}), but the payload was built "
            f"from the Wine source of {named or 'another release'}, and "
            f"this is {tag or 'a build without a name'}")
    if payload_dir is not None:
        gaps = payload_gaps(tool_dir, payload_dir)
        if gaps:
            return False, gaps[0]
    return True, f"ABI fingerprint {digests['fingerprint'][:16]} matches"


def _moved_components(patches_dir: str | Path,
                      digests: dict[str, str]) -> list[str]:
    """Which crossings differ from the recorded breakdown, when there is one.

    patches/compat-components.json is written beside the fingerprint by
    `record`; without it the caller still gets a verdict, just no breakdown.
    """
    path = Path(patches_dir) / "compat-components.json"
    try:
        recorded = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    return sorted(key for key, value in recorded.items()
                  if key != "fingerprint" and digests.get(key) != value)


# ---------------------------------------------------------------------------
# The index: the same measurement taken ahead of time, so a dropdown or the
# updater can label a release before 320 MB of it is downloaded. Reading it
# lives here, next to what writes it; where the files are is the caller's
# business, because the shell half and the GUI half resolve paths differently.
#
# It is a hint and never a verdict. A stale entry, a re-tagged upstream
# release, or an index built for a different payload must not be able to wave
# a mismatched payload through, so nothing here is consulted by check().
# What a release tag may look like. An index that arrives over the network is
# somebody else's text, and a tag from it becomes a line of `list --plain`, a
# directory under compatibilitytools.d and part of a download address: a tag
# with a slash, a space or a line break in it is not offered at all.
TAG_SHAPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}\Z")


def parse_document(text: str | bytes) -> dict[str, Any]:
    """An index document from its text, or {} for anything that is not one:
    not JSON, another schema, or builds that are not a table."""
    try:
        document = json.loads(text)
    except ValueError:
        return {}
    if not isinstance(document, dict) or document.get("schema") != SCHEMA:
        return {}
    builds = document.get("builds")
    if not isinstance(builds, dict):
        return {}
    document["builds"] = {
        tag: entry for tag, entry in builds.items()
        if isinstance(tag, str) and TAG_SHAPE.match(tag)
        and isinstance(entry, dict)}
    return document


def read_document(path: str | Path) -> dict[str, Any]:
    """The index file as written, or {} when it cannot be read or is not an
    index (see parse_document)."""
    try:
        return parse_document(Path(path).read_bytes())
    except OSError:
        return {}


class IndexEntry(TypedDict, total=False):
    """What the index records about one build: what index_entry writes.

    Every key may be missing from an entry that arrived over the network or
    from an older WinSteam, and a value may be of another type there: the
    readers below check what they use.
    """
    fingerprint: str
    status: str
    reason: str
    cef_gpu: bool
    epoch: int


# tag -> entry
Index = dict[str, IndexEntry]


def read_index(path: str | Path) -> Index:
    """tag -> entry, or {} for anything unreadable or of another schema."""
    return read_document(path).get("builds", {})


def patchset(patches_dir: str | Path) -> str:
    """One short digest of everything a verdict in the index was measured
    against: the proton patch module 10 applies, the D7VK commit the overlay
    payload (module 40) was built from, and the builds the cross-GPU
    payload (module 30) fits (each a fingerprint and a release).

    An index is a list of measurements, and a measurement is only true of the
    patches it was taken with: this release's index calls three builds
    incompatible that the previous release's called supported, and both were
    right. So every index says which patches it was measured against, and a
    copy that names other ones than the installed ones is not read.
    """
    patches = Path(patches_dir)
    payload = patches / "data" / "wineland-local-proton.patch"
    try:
        proton_patch = hashlib.sha256(payload.read_bytes()).hexdigest()
    except OSError as exc:
        raise CompatError(f"cannot read {payload}: {exc}") from exc
    d7vk = _provenance(patches).get("D7VK_BASE_COMMIT", "")
    parts = [proton_patch, d7vk,
             *sorted(f"{fingerprint} {release}"
                     for fingerprint, release in fitted_builds(patches))]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


def index_patchset(path: str | Path) -> str:
    """The patches an index file says it was measured against, "" if unsaid
    or unreadable."""
    value = read_document(path).get("patchset", "")
    return value if isinstance(value, str) else ""


def merge_indexes(paths: "Sequence[str | Path]") -> Index:
    """Merge newest-first paths, earlier files winning per tag.

    Later files fill in tags the earlier ones do not mention rather than
    replacing them, so a fetched index listing only recent releases does not
    erase what the shipped one knows about older ones.

    The last path is the copy that shipped with these patches. A file before
    it is read only when it was measured against the same patches (see
    patchset): a copy fetched before WinSteam was upgraded, or published for
    a newer WinSteam, would otherwise overrule the measurements that belong
    to what is installed.
    """
    files = list(paths)
    if not files:
        return {}
    ours = index_patchset(files[-1])
    merged: Index = {}
    for path in reversed(files):
        if path is not files[-1] and index_patchset(path) != ours:
            continue
        merged.update(read_index(path))
    return merged


# ---------------------------------------------------------------------------
# Fetching a newer index
#
# One function, used by winsteam-update.sh (through the CLI below) and by the
# settings window (through winsteam/compat.py). Where the address, the cache
# and the shipped copy are is the caller's business.
INDEX_MAX_AGE = 24 * 60 * 60
INDEX_MAX_BYTES = 1 << 20
INDEX_OFF = "off"

# How a fetch can end. The first three mean the cached copy is as new as the
# address has; the rest mean nothing was changed.
UPDATED = "updated"
UNCHANGED = "unchanged"
FRESH = "fresh"
OFF = "off"
UNREACHABLE = "unreachable"
MALFORMED = "malformed"
FOREIGN = "foreign"
INDEX_OK = (UPDATED, UNCHANGED, FRESH)


def index_address_off(url: str | None) -> bool:
    """Whether an address means "do not fetch": empty, or anything that is
    not an address at all (`off` is the documented spelling)."""
    return "://" not in (url or "")


def _asked_file(cache: Path) -> Path:
    return cache.with_name(cache.name + ".asked")


def index_asked(cache: str | Path, url: str) -> float | None:
    """When this address was last asked (a file time), or None if it never
    was. The stamp holds the address, so pointing WinSteam at another one
    does not wait out the first one's day."""
    stamp = _asked_file(Path(cache))
    try:
        if stamp.read_text().strip() != url:
            return None
        return stamp.stat().st_mtime
    except OSError:
        return None


def refresh_index(url: str | None, cache: str | Path, shipped: str | Path, *,
                  force: bool = False, max_age: float = INDEX_MAX_AGE,
                  timeout: int = 10) -> tuple[str, str]:
    """Fetch the index from `url` into `cache`. Returns (outcome, sentence).

    Asked at most once per `max_age` seconds unless `force`; a failed attempt
    counts, so a machine that is offline tries once a day and not once per
    window. What arrives replaces the cached copy only when it is an index
    (half a download, or a sign-in page sent with 200, must not evict a
    working one) and was measured against the patches installed here. It
    never raises: every failure is an outcome, and leaves the cached copy and
    the shipped one deciding exactly as before.
    """
    cache = Path(cache)
    if index_address_off(url):
        return OFF, "fetching the index is turned off"
    assert url is not None
    asked = index_asked(cache, url)
    if not force and asked is not None and 0 <= time.time() - asked < max_age:
        return FRESH, "the address was asked less than a day ago"
    scratch = cache.with_name(f"{cache.name}.new.{os.getpid()}")
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        # Before the request, not after it: a second window that opens while
        # this one waits does not ask as well.
        _asked_file(cache).write_text(url + "\n")
        # The name the fetch downloaded to before 0.2.0; a transfer cut short
        # left it behind.
        cache.with_name(cache.name + ".new").unlink(missing_ok=True)
        ours = index_patchset(shipped)
        # A copy fetched for other patches is never read again (see
        # merge_indexes); it only looks like something that is in use.
        if cache.is_file() and index_patchset(cache) != ours:
            cache.unlink()
        # Into memory, not into a file: whatever goes wrong on the way, there
        # is nothing beside the cache to clean up, however this process ends.
        result = subprocess.run(
            ["curl", "-fsSL", "--connect-timeout", str(min(5, timeout)),
             "--max-time", str(timeout),
             "--max-filesize", str(INDEX_MAX_BYTES), "-o", "-", url],
            capture_output=True, timeout=timeout + 5)
        if result.returncode != 0:
            said = (result.stderr.decode("utf-8", "replace").strip()
                    .splitlines() or
                    [f"curl ended with status {result.returncode}"])[-1]
            return UNREACHABLE, f"the index could not be fetched ({said})"
        document = (parse_document(result.stdout)
                    if len(result.stdout) <= INDEX_MAX_BYTES else {})
        if not document.get("builds"):
            return MALFORMED, ("what the address sent is not a compatibility "
                               "index")
        theirs = document.get("patchset", "")
        if not isinstance(theirs, str) or theirs != ours:
            return FOREIGN, (
                "the published index was measured against other patches "
                f"than the ones installed here ({ours or 'unnamed'}); it is "
                "not used")
        if cache.is_file() and cache.read_bytes() == result.stdout:
            return UNCHANGED, "the index is the one already fetched"
        scratch.write_bytes(result.stdout)
        scratch.replace(cache)
        return UPDATED, "a newer index was fetched"
    except (OSError, subprocess.SubprocessError) as exc:
        return UNREACHABLE, f"the index could not be fetched ({exc})"
    finally:
        try:
            scratch.unlink(missing_ok=True)
        except OSError:
            pass


def index_info(url: str | None, cache: str | Path,
               shipped: str | Path) -> list[str]:
    """What `winsteam-update.sh index` prints: where the index comes from,
    when it was last asked, and which copies decide."""
    cache = Path(cache)
    lines = []
    off = index_address_off(url)
    lines.append(f"  address:      {'off' if off else url}")
    if not off:
        assert url is not None
        asked = index_asked(cache, url)
        lines.append("  last asked:   " + (
            time.strftime("%Y-%m-%d %H:%M", time.localtime(asked))
            if asked is not None else "never"))
    ours = index_patchset(shipped)
    shipped_builds = read_index(shipped)
    lines.append(f"  shipped copy: {len(shipped_builds)} builds, measured "
                 f"against patches {ours or 'unnamed'}")
    if off:
        lines.append("  fetched copy: not read while fetching is off")
    elif not cache.is_file():
        lines.append("  fetched copy: none")
    elif not read_index(cache):
        lines.append("  fetched copy: unreadable, not used")
    elif index_patchset(cache) != ours:
        lines.append("  fetched copy: not used, it was measured against "
                     f"other patches ({index_patchset(cache) or 'unnamed'})")
    else:
        fetched = read_index(cache)
        differs = sorted(tag for tag, entry in fetched.items()
                         if status_of(fetched, tag)
                         != status_of(shipped_builds, tag))
        lines.append(f"  fetched copy: in use, {len(fetched)} builds"
                     + (f"; it decides differently for {', '.join(differs)}"
                        if differs else "; it says what the shipped one says"))
    return lines


def status_of(index: Index, tag: str) -> str:
    """'supported', 'incompatible' or 'unknown'."""
    value = (index.get(tag) or {}).get("status", "unknown")
    return value if value in ("supported", "incompatible") else "unknown"


def cef_gpu_of(index: Index, tag: str) -> bool | None:
    """Whether GPU acceleration of the client UI was measured to be
    available (the payload fits, or the build does not need it), None if
    unsaid.

    Entries written before the two questions were separated carry no
    `cef_gpu`, and nothing is inferred for them: unknown stays unknown. The
    index is only a hint anyway; whether acceleration is offered is decided
    from the installed build (`30-wine-cross-gpu-cef.sh usable`).
    """
    entry = index.get(tag) or {}
    value = entry.get("cef_gpu")
    if isinstance(value, bool):
        return value
    return None


def whitelisted(index: Index) -> list[str]:
    """Tags WinSteam's required patches are measured to fit, newest first.

    This is the list the dropdowns offer: under the whitelist model a release
    is not shown at all until it has been measured supported, so nothing in
    the UI needs a per-entry verdict any more. Ordered by the recorded build
    epoch because the tags themselves do not sort chronologically. See the
    whitelist-wineland skill for how a new release earns an entry.
    """
    tags = [tag for tag in index if status_of(index, tag) == "supported"]

    def order(tag: str) -> tuple[int, str]:
        raw = index[tag].get("epoch", 0)
        try:
            epoch = int(raw)
        except (TypeError, ValueError):
            epoch = 0
        return epoch, tag

    return sorted(tags, key=order, reverse=True)


# What patches/10-proton-native-steam.sh leaves behind, and greps for.
PROTON_MARKER = re.compile(r"bypassing (the )?builtin steam\.exe stub")


def _provenance(patches_dir: str | Path) -> dict[str, str]:
    """KEY=VALUE pairs from the D7VK overlay payload's provenance file."""
    path = Path(patches_dir) / "data" / "d7vk-steam-overlay" / "provenance"
    out: dict[str, str] = {}
    try:
        text = path.read_text()
    except OSError as exc:
        raise CompatError(f"cannot read {path}: {exc}") from exc
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        out[key.strip()] = value.strip().strip("'\"")
    return out


def works(tool_dir: str | Path, patches_dir: str | Path) -> tuple[bool, str]:
    """(WinSteam runs on this build, why not). The whitelist verdict.

    The same two things the required patch modules decide when they are
    pointed at the tree, read ahead of time:

      * module 10 must be applied already or must apply -- `patch --dry-run`
        of the shipped payload against the stock proton script;
      * the build's D7VK must be the commit the overlay payload (module 40)
        was built from, because a ddraw.dll from another D7VK over this
        build's D3D9 backend fails silently.

    The cross-GPU CEF payload is deliberately not part of it; see cef_gpu.

    The reason names everything that does not fit, in module order, joined
    with "; ", so whoever rebuilds a payload for a build learns at once of
    every module that does not go in, not only the first.
    """
    found = unfit(tool_dir, patches_dir)
    return not found, "; ".join(found)


def unfit(tool_dir: str | Path, patches_dir: str | Path) -> list[str]:
    """Every reason a required patch module does not fit this build; empty
    when WinSteam runs on it. See works()."""
    found: list[str] = []
    tool = Path(tool_dir)
    patches = Path(patches_dir)
    proton = tool / "proton"
    stock_proton = tool / "proton.orig"
    try:
        text = proton.read_text(errors="replace")
    except OSError as exc:
        raise CompatError(f"cannot read {proton}: {exc}") from exc
    if not PROTON_MARKER.search(text):
        source = stock_proton if stock_proton.is_file() else proton
        payload = patches / "data" / "wineland-local-proton.patch"
        try:
            result = subprocess.run(
                ["patch", "--dry-run", "-s", "-p0", "-F3", "-o", "/dev/null",
                 str(source), "-i", str(payload)],
                capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError) as exc:
            raise CompatError(f"cannot run patch: {exc}") from exc
        if result.returncode != 0:
            found.append("the native-Steam proton patch does not apply")
    if "d7vkddraw" not in text:
        # Which D7VK such a build carries, if any, is then beside the point.
        found.append("this proton has no PROTON_D7VK_DDRAW support")
        return found

    wanted = _provenance(patches).get("D7VK_BASE_COMMIT", "")
    if not wanted:
        raise CompatError("the D7VK payload provenance names no commit")
    version = tool / "files" / "lib" / "wine" / "d7vk" / "version"
    try:
        carried = version.read_text().split()[0]
    except (OSError, IndexError) as exc:
        raise CompatError(f"cannot read the build's D7VK commit: "
                          f"{version}") from exc
    if carried != wanted:
        found.append(f"its D7VK is {carried[:10]}, and the overlay payload "
                     f"was built from {wanted[:10]}")
    return found


def payload_fits(tool_dir: str | Path, patches_dir: str | Path,
                 digests: dict[str, str]) -> bool:
    """Whether the cross-GPU payload goes into this build: it measures a
    recorded fingerprint and is the release that was recorded for. The same
    rule as check(), from digests already taken."""
    tag = build_tag(tool_dir)
    return bool(tag) and (digests["fingerprint"], tag) in fitted_builds(
        patches_dir)


def index_entry(patches_dir: str | Path, digests: dict[str, str],
                epoch: int = 0, tool_dir: str | Path | None = None,
                ) -> IndexEntry:
    """What the index records about one measured build.

    `status` is whether WinSteam works on it (see works()); `cef_gpu` is
    whether the client UI can be GPU-accelerated on it: the optional
    cross-GPU CEF payload fits, or the build does not need one. Without a
    tree to measure -- only the digests -- nothing can be said about `status`,
    about the build's own winewayland or about which release it is, so the
    entry is not whitelisted (an unmeasured build is never offered) and
    `cef_gpu` is false.
    """
    if tool_dir is None:
        # No tree, so no release name either: the payload cannot be said to
        # fit, whatever the fingerprint is.
        supported, reason, cef_gpu = False, "the build was not measured", False
    else:
        supported, reason = works(tool_dir, patches_dir)
        cef_gpu = (payload_fits(tool_dir, patches_dir, digests)
                   or native_cross_gpu(tool_dir))
    return {
        "fingerprint": digests["fingerprint"],
        "status": "supported" if supported else "incompatible",
        "reason": reason,
        "cef_gpu": cef_gpu,
        "epoch": epoch,
    }


# ---------------------------------------------------------------------------
def _repo() -> Path:
    return Path(__file__).resolve().parent


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__.strip().splitlines()[0], file=sys.stderr)
        print("usage: winsteam_compat.py COMMAND ...\n"
              "  fingerprint TOOL_DIR            one digest for the build\n"
              "  describe    TOOL_DIR            each crossing separately\n"
              "  check       TOOL_DIR            does the payload fit it\n"
              "  native      TOOL_DIR            GPU CEF without the payload\n"
              "  record      TOOL_DIR [OUT_DIR]  save the breakdown\n"
              "  works       TOOL_DIR            can WinSteam run on it\n"
              "  index-add   INDEX TAG TOOL_DIR  record one measured build\n"
              "  index-status TAG [INDEX ...]    what an index says about it\n"
              "  index-reason TAG [INDEX ...]    why it is not whitelisted\n"
              "  index-epoch TAG [INDEX ...]     its build epoch, if recorded\n"
              "  index-whitelist [INDEX ...]     whitelisted tags, newest first\n"
              "  index-patchset [INDEX]          the patches an index was\n"
              "                                  measured against (no INDEX:\n"
              "                                  the ones in this tree)\n"
              "  index-refresh [--force] URL CACHE SHIPPED\n"
              "                                  fetch a newer index\n"
              "  index-info URL CACHE SHIPPED    where the index comes from",
              file=sys.stderr)
        return 2
    command = argv[1]
    patches = _repo() / "patches"
    payload = patches / "data" / "wine-cross-gpu-cef"
    try:
        if command == "fingerprint":
            print(fingerprint(argv[2]))
            return 0
        if command == "describe":
            digests = component_digests(components(argv[2]))
            for key, value in digests.items():
                print(f"{key:24s} {value}")
            return 0
        if command == "check":
            fits, why = check(argv[2], patches,
                              payload if payload.is_dir() else None)
            print(why)
            return 0 if fits else 1
        if command == "native":
            native = native_cross_gpu(argv[2])
            print("this build's winewayland identifies the compositor GPU; "
                  "it draws an accelerated Steam interface without the "
                  "cross-GPU CEF payload, on a GPU the desktop is shown on" if native else
                  "this build's winewayland does not identify the "
                  "compositor GPU")
            return 0 if native else 1
        if command == "works":
            ok, why = works(argv[2], patches)
            print("WinSteam's required patches fit this build" if ok else why)
            return 0 if ok else 1
        if command == "record":
            # Writes what a build measures, for the tree the payload was built
            # against. Deliberately not run by setup: recording a fingerprint
            # from whatever is installed would make the check tautological.
            # The destination is an argument so a test can record somewhere
            # that is not the shipped copy.
            destination = Path(argv[3]) if len(argv) > 3 else patches
            digests = component_digests(components(argv[2]))
            (destination / "compat-components.json").write_text(
                json.dumps(digests, indent=2, sort_keys=True) + "\n")
            print(digests["fingerprint"])
            return 0
        if command == "index-add":
            # What the watcher calls once per newly published release: measure
            # the extracted tree, merge one entry, leave the rest alone. The
            # index is rewritten sorted so a re-run produces no diff and a
            # real change produces a small one.
            index_file = Path(argv[2])
            entry_tag = argv[3]
            digests = component_digests(components(argv[4]))
            try:
                document = json.loads(index_file.read_text())
            except (OSError, ValueError):
                document = {}
            if document.get("schema") != SCHEMA:
                document = {"schema": SCHEMA, "builds": {}}
            entry = index_entry(patches, digests, build_epoch(argv[4]),
                                argv[4])
            document.setdefault("builds", {})[entry_tag] = entry
            # Which build the *CEF* payload came from; it is what cef_gpu is
            # measured against, which need not be the build WinSteam targets.
            document["payload_built_against"] = (
                (payload / "built-against").read_text().strip())
            # Which patches every entry was measured against. An entry
            # measured before the patches changed is not true of these, so
            # the builds the file already held are dropped with the old name.
            ours = patchset(patches)
            if document.get("patchset") not in (None, ours):
                stale = sorted(set(document["builds"]) - {entry_tag})
                document["builds"] = {entry_tag: entry}
                if stale:
                    print("dropped, measured against other patches: "
                          + ", ".join(stale), file=sys.stderr)
            document["patchset"] = ours
            index_file.write_text(
                json.dumps(document, indent=2, sort_keys=True) + "\n")
            detail = f" ({entry['reason']})" if entry["reason"] else ""
            if payload_fits(argv[4], patches, digests):
                cef = "fits"
            elif entry["cef_gpu"]:
                cef = "was not built for it (the build draws by itself)"
            else:
                cef = "does not fit"
            print(f"{entry_tag}: {entry['status']}{detail}; cross-GPU CEF "
                  f"payload {cef}")
            return 0
        if command == "index-status":
            # For the shell half, which knows where its own index files are.
            # Prints one word and always exits 0: an unknown build is not an
            # error, it is the normal state of a release nobody has measured.
            print(status_of(merge_indexes(argv[3:]), argv[2]))
            return 0
        if command == "index-reason":
            # Why the index does not whitelist a build. Empty for a supported
            # or unknown one; always exits 0, like index-status.
            print((merge_indexes(argv[3:]).get(argv[2]) or {})
                  .get("reason", "") or "")
            return 0
        if command == "index-epoch":
            # The build epoch an index records for a tag, which is what
            # orders builds; empty when it records none. Always exits 0.
            raw = (merge_indexes(argv[3:]).get(argv[2]) or {}).get("epoch")
            print(raw if isinstance(raw, int) and not isinstance(raw, bool)
                  and raw > 0 else "")
            return 0
        if command == "index-patchset":
            print(index_patchset(argv[2]) if len(argv) > 2
                  else patchset(patches))
            return 0
        if command == "index-refresh":
            # Says how it ended on one line. Exits 0 when the cached copy is
            # as new as the address has, 1 when nothing could be fetched or
            # what came was refused, 3 when fetching is off.
            args = [a for a in argv[2:] if a != "--force"]
            outcome, said = refresh_index(args[0], args[1], args[2],
                                          force="--force" in argv[2:])
            print(said)
            if outcome == OFF:
                return 3
            return 0 if outcome in INDEX_OK else 1
        if command == "index-info":
            print("\n".join(index_info(argv[2], argv[3], argv[4])))
            return 0
        if command == "index-whitelist":
            # One tag per line, newest build first. This is the release list
            # the updater and the dropdowns now work from: whitelisted builds
            # are the only ones offered, so listing needs no network at all.
            for tag in whitelisted(merge_indexes(argv[2:])):
                print(tag)
            return 0
    except CompatError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except IndexError:
        print(f"ERROR: {command} needs more arguments", file=sys.stderr)
        return 2
    print(f"ERROR: unknown command: {command}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
