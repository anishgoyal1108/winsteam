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

The module used to answer "does it fit?" by comparing the release tag against
one string. That is a proxy for "this is the combination that was tested", and
a bad one: it rejects a sibling build whose crossings are byte-for-byte the
ones the payload was built against, so a first-time setup on any other release
failed at the last patch with nothing the user could do about it.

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
import re
import struct
import subprocess
import sys
from pathlib import Path
from collections.abc import Sequence
from typing import Any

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
# the compositor GPU", 2026-09-01). A winewayland.so that carries it is from a
# Wine that looks up which GPU the compositor runs on, and such a build was
# measured to present the client UI from another GPU with no payload at all
# (wineland-11.0-20261124, 2026-11-26: UI rendered on an RTX 5090, display on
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
    sections = _sections(data, path)
    for section in sections:
        if section["type"] != SHT_DYNSYM or not section["entsize"]:
            continue
        strtab = sections[section["link"]]
        for i in range(section["size"] // section["entsize"]):
            offset = section["off"] + i * section["entsize"]
            st_name, _info, _other, st_shndx, _value, _size = struct.unpack_from(
                "<IBBHQQ", data, offset)
            if not st_name:
                continue
            name = _string_at(data, strtab["off"], st_name)
            (undefined if st_shndx == SHN_UNDEF else defined).add(name)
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


def expected_fingerprint(patches_dir: str | Path) -> str:
    """The recorded value, from patches/compat-fingerprint.

    One hash per line, '#' comments ignored, so a tested-good sibling can be
    added without rebuilding anything -- and so the file says out loud which
    build each entry came from.
    """
    values = expected_fingerprints(patches_dir)
    return values[0] if values else ""


def expected_fingerprints(patches_dir: str | Path) -> list[str]:
    path = Path(patches_dir) / "compat-fingerprint"
    try:
        text = path.read_text()
    except OSError as exc:
        raise CompatError(f"cannot read {path}: {exc}") from exc
    out = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(line)
    if not out:
        raise CompatError(f"{path} records no fingerprint")
    return out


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
    wanted = expected_fingerprints(patches_dir)
    parts = components(tool_dir)
    digests = component_digests(parts)
    if digests["fingerprint"] not in wanted:
        moved = _moved_components(patches_dir, digests)
        detail = (f"changed: {', '.join(moved)}" if moved else
                  "no recorded fingerprint matches this build")
        return False, (
            f"this build's Wine ABI fingerprint is {digests['fingerprint'][:16]}, "
            f"and the payload was built for {wanted[0][:16]} ({detail})")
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
def read_index(path: str | Path) -> dict[str, dict[str, str]]:
    """tag -> entry, or {} for anything unreadable or of another schema."""
    try:
        document = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(document, dict) or document.get("schema") != SCHEMA:
        return {}
    builds = document.get("builds")
    if not isinstance(builds, dict):
        return {}
    return {tag: entry for tag, entry in builds.items()
            if isinstance(entry, dict)}


def merge_indexes(paths: "Sequence[str | Path]") -> dict[str, dict[str, str]]:
    """Merge newest-first paths, earlier files winning per tag.

    Later files fill in tags the earlier ones do not mention rather than
    replacing them, so a fetched index listing only recent releases does not
    erase what the shipped one knows about older ones.
    """
    merged: dict[str, dict[str, str]] = {}
    for path in reversed(list(paths)):
        merged.update(read_index(path))
    return merged


def status_of(index: dict[str, dict[str, str]], tag: str) -> str:
    """'supported', 'incompatible' or 'unknown'."""
    value = (index.get(tag) or {}).get("status", "unknown")
    return value if value in ("supported", "incompatible") else "unknown"


def cef_gpu_of(index: dict[str, dict[str, Any]], tag: str) -> bool | None:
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


def whitelisted(index: dict[str, dict[str, str]]) -> list[str]:
    """Tags WinSteam's required patches are measured to fit, newest first.

    This is the list the dropdowns offer: under the whitelist model a release
    is not shown at all until it has been measured supported, so nothing in
    the UI needs a per-entry verdict any more. Ordered by the recorded build
    epoch because the tags themselves do not sort chronologically.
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
    """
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
            return False, "the native-Steam proton patch does not apply"
    if "d7vkddraw" not in text:
        return False, "this proton has no PROTON_D7VK_DDRAW support"

    wanted = _provenance(patches).get("D7VK_BASE_COMMIT", "")
    if not wanted:
        raise CompatError("the D7VK payload provenance names no commit")
    version = tool / "files" / "lib" / "wine" / "d7vk" / "version"
    try:
        found = version.read_text().split()[0]
    except (OSError, IndexError) as exc:
        raise CompatError(f"cannot read the build's D7VK commit: "
                          f"{version}") from exc
    if found != wanted:
        return False, (f"its D7VK is {found[:10]}, and the overlay payload "
                       f"was built from {wanted[:10]}")
    return True, ""


def index_entry(patches_dir: str | Path, digests: dict[str, str],
                epoch: int = 0, tool_dir: str | Path | None = None,
                ) -> dict[str, str | int | bool]:
    """What the index records about one measured build.

    `status` is whether WinSteam works on it (see works()); `cef_gpu` is
    whether the client UI can be GPU-accelerated on it: the optional
    cross-GPU CEF payload fits, or the build does not need one. Without a
    tree to measure -- only the digests -- nothing can be said about `status`
    or about the build's own winewayland, so the entry is not whitelisted (an
    unmeasured build is never offered) and `cef_gpu` is the payload's fit
    alone.
    """
    cef_gpu = digests["fingerprint"] in expected_fingerprints(patches_dir)
    if tool_dir is None:
        supported, reason = False, "the build was not measured"
    else:
        supported, reason = works(tool_dir, patches_dir)
        cef_gpu = cef_gpu or native_cross_gpu(tool_dir)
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
              "  index-whitelist [INDEX ...]     whitelisted tags, newest first",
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
            # measured against, and no longer the build WinSteam targets.
            document["payload_built_against"] = (
                (payload / "built-against").read_text().strip())
            index_file.write_text(
                json.dumps(document, indent=2, sort_keys=True) + "\n")
            detail = f" ({entry['reason']})" if entry["reason"] else ""
            if digests["fingerprint"] in expected_fingerprints(patches):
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
