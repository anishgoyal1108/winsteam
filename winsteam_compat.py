#!/usr/bin/env python3
"""Decide whether the prebuilt Wine payload fits an installed Proton build."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import time
from pathlib import Path
from collections.abc import Sequence
from typing import Any, NamedTuple, TypedDict

# Bumped when the component set changes; part of the hashed input, so old indexes do not match.
SCHEMA = 1

# The two libraries the payload replaces; a re-run reads the copies kept beside them.
REPLACED = ("win32u.so", "winewayland.so")

UNIX_DIR = "files/lib/wine/x86_64-unix"
WIN_DIR = "files/lib/wine/x86_64-windows"

# Marks a winewayland.so that finds the compositor GPU; 30-wine-cross-gpu-cef.sh greps for it too.
NATIVE_CROSS_GPU_MARKER = b"compositor main device PCI identity unavailable"

SHT_DYNSYM = 11
SHN_UNDEF = 0


class CompatError(Exception):
    """The tree could not be read, so no verdict is possible; every caller fails closed on it."""


# ELF is read by hand: binutils is not a dependency, and .dynsym is a fixed-layout table.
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
    """(defined, undefined) symbol names from .dynsym: what the library offers and what it needs."""
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise CompatError(f"cannot read {path}: {exc}") from exc
    defined: set[str] = set()
    undefined: set[str] = set()
    # A truncated file fails inside the reads below; callers answer that with no verdict.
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


def syscall_table(dll: Path) -> list[tuple[str, int, int | None]]:
    """(name, ordinal, syscall number) per win32u.dll export, the number read from its stub."""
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
    """The release's own file, even after the payload has replaced it."""
    original = path.with_name(path.name + ".winsteam-orig")
    return original if original.is_file() else path


def native_cross_gpu(tool_dir: str | Path) -> bool:
    """Whether the installed winewayland.so presents the client UI from any GPU by itself."""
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

    # What the drivers that keep their release build need from win32u; a gap fails at first use.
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
    """Per-component digests plus the combined one, so a mismatch names which crossing moved."""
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


def payload_gaps(tool_dir: str | Path, payload_dir: str | Path) -> list[str]:
    """Symbol-level breakage between this payload and this tree; weaker than the fingerprint."""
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

    # Only Wine's own symbols are checked: the host resolves the rest, not this tree.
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
    """(fingerprint, release) for every build the payload fits, from patches/compat-fingerprint."""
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
    """The release name from the build's version file, "" if it has none."""
    try:
        return (Path(tool_dir) / "version").read_text().split()[1]
    except (OSError, IndexError):
        return ""


def build_epoch(tool_dir: str | Path) -> int:
    """The build timestamp from the version file; it orders releases, as tags do not sort by age."""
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
    """Which crossings differ from the breakdown in compat-components.json, when there is one."""
    path = Path(patches_dir) / "compat-components.json"
    try:
        recorded = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    return sorted(key for key, value in recorded.items()
                  if key != "fingerprint" and digests.get(key) != value)


# What a release tag may look like; a fetched tag becomes a directory name and part of an address.
TAG_SHAPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}\Z")


def parse_document(text: str | bytes) -> dict[str, Any]:
    """An index document from its text, or {} for anything that is not one."""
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
    """The index file as written, or {} when it cannot be read or is not an index."""
    try:
        return parse_document(Path(path).read_bytes())
    except OSError:
        return {}


class IndexEntry(TypedDict, total=False):
    """What the index records about one build; any key may be missing or of another type."""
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
    """One short digest of the patches a verdict in the index was taken against."""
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
    """The patchset an index file names, "" if unsaid or unreadable."""
    value = read_document(path).get("patchset", "")
    return value if isinstance(value, str) else ""


def merge_indexes(paths: "Sequence[str | Path]") -> Index:
    """Merge newest-first paths, earlier files winning per tag; the last is the shipped copy."""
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


INDEX_MAX_AGE = 24 * 60 * 60
INDEX_MAX_BYTES = 1 << 20
INDEX_OFF = "off"

# How a fetch can end: the first three leave the cache current, the rest change nothing.
UPDATED = "updated"
UNCHANGED = "unchanged"
FRESH = "fresh"
OFF = "off"
UNREACHABLE = "unreachable"
MALFORMED = "malformed"
FOREIGN = "foreign"
INDEX_OK = (UPDATED, UNCHANGED, FRESH)


def index_address_off(url: str | None) -> bool:
    """Whether an address means do not fetch: empty, or not an address at all."""
    return "://" not in (url or "")


def _asked_file(cache: Path) -> Path:
    return cache.with_name(cache.name + ".asked")


def index_asked(cache: str | Path, url: str) -> float | None:
    """When this address was last asked (a file time), or None if it never was."""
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
    """Fetch the index into `cache`; returns (outcome, sentence) and never raises."""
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
        # Stamped before the request, so a second window opening meanwhile does not ask as well.
        _asked_file(cache).write_text(url + "\n")
        # A leftover of the name older versions downloaded to.
        cache.with_name(cache.name + ".new").unlink(missing_ok=True)
        ours = index_patchset(shipped)
        # A copy fetched for other patches is never read again, so it is removed.
        if cache.is_file() and index_patchset(cache) != ours:
            cache.unlink()
        # Into memory, not a file, so nothing is left beside the cache however this ends.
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
    """`winsteam-update.sh index` output: the address, when it was asked, which copies decide."""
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
    """Whether the index says the client UI can be GPU-accelerated on the build; None if unsaid."""
    entry = index.get(tag) or {}
    value = entry.get("cef_gpu")
    if isinstance(value, bool):
        return value
    return None


def whitelisted(index: Index) -> list[str]:
    """Tags the required patches fit, newest first by recorded build epoch."""
    tags = [tag for tag in index if status_of(index, tag) == "supported"]

    def order(tag: str) -> tuple[int, str]:
        raw = index[tag].get("epoch", 0)
        try:
            epoch = int(raw)
        except (TypeError, ValueError):
            epoch = 0
        return epoch, tag

    return sorted(tags, key=order, reverse=True)


HUNK_HEADER = re.compile(rb"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
NO_NEWLINE = b"\\"


class Hunk(NamedTuple):
    """One hunk of a unified diff: where each side starts, and its lines as (sign, bytes)."""
    old_start: int
    new_start: int
    body: list[tuple[bytes, bytes]]


def _lines(data: bytes) -> list[bytes]:
    """Lines with their newline; a last line without one stays without."""
    parts = data.split(b"\n")
    lines = [part + b"\n" for part in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def parse_diff(data: bytes) -> list[Hunk]:
    """The hunks of a unified diff of one file; anything else in it is an error."""
    lines = _lines(data)
    at = 0
    while at < len(lines) and not lines[at].startswith(b"@@ "):
        at += 1
    hunks: list[Hunk] = []
    while at < len(lines):
        header = HUNK_HEADER.match(lines[at])
        if not header:
            raise CompatError(f"not a unified diff of one file (line {at + 1})")
        old_start, old_count, new_start, new_count = (
            1 if number is None else int(number) for number in header.groups())
        # A side that starts at line 0 makes or removes a file, which the patch program treats apart.
        if not old_start or not new_start:
            raise CompatError(f"the diff makes or empties a file (line {at + 1})")
        at += 1
        body: list[tuple[bytes, bytes]] = []
        while old_count or new_count:
            sign = lines[at][:1] if at < len(lines) else b""
            if sign not in (b" ", b"-", b"+"):
                raise CompatError(f"a hunk of the diff ends early (line {at + 1})")
            old_count -= sign != b"+"
            new_count -= sign != b"-"
            if old_count < 0 or new_count < 0:
                raise CompatError(f"a hunk of the diff is longer than it says (line {at + 1})")
            body.append((sign, lines[at][1:]))
            at += 1
            if at < len(lines) and lines[at].startswith(NO_NEWLINE):
                body[-1] = (sign, body[-1][1].removesuffix(b"\n"))
                at += 1
        hunks.append(Hunk(old_start, new_start, body))
    if not hunks:
        raise CompatError("the diff has no hunk")
    return hunks


def _locate(lines: list[bytes], pattern: list[bytes], first: int, guess: int,
            frozen: int, lead: int, trail: int) -> int | None:
    """The line a hunk goes at by GNU patch's search with no fuzz, or None."""
    def fits(where: int) -> bool:
        return where >= 1 and lines[where - 1:where - 1 + len(pattern)] == pattern

    last = len(lines) - len(pattern) + 1
    low = frozen + 1
    # Less context before than after means the top of the file, less after than before its end.
    if lead < trail and first <= 1:
        return 1 if fits(1) else None
    if trail < lead:
        return last if last >= low and fits(last) else None
    down = guess - low
    for offset in range(max(last - guess, down) + 1):
        if fits(guess + offset):
            return guess + offset
        if 0 < offset <= down and fits(guess - offset):
            return guess - offset
    return None


def patched(data: bytes, diff: bytes, reverse: bool = False) -> bytes | None:
    """`data` with the diff put in, or taken out again; None when a hunk does not fit exactly."""
    lines = _lines(data)
    out: list[bytes] = []
    frozen = 0
    drift = 0
    for hunk in parse_diff(diff):
        body = hunk.body
        first = hunk.old_start
        if reverse:
            body = [({b"-": b"+", b"+": b"-"}.get(sign, sign), line) for sign, line in body]
            first = hunk.new_start
        pattern = [line for sign, line in body if sign != b"+"]
        first += not pattern
        signs = [sign for sign, _ in body]
        lead = next((i for i, sign in enumerate(signs) if sign != b" "), len(signs))
        trail = next((i for i, sign in enumerate(reversed(signs)) if sign != b" "), len(signs))
        where = _locate(lines, pattern, first, first + drift, frozen, lead, trail)
        if where is None:
            return None
        drift = where - first
        passed = 0
        for sign, line in body:
            if sign == b" ":
                passed += 1
                continue
            upto = where + passed - 1
            if upto < frozen:
                return None
            out += lines[frozen:upto]
            frozen = upto
            if sign == b"-":
                frozen += 1
                passed += 1
            else:
                out.append(line)
    out += lines[frozen:]
    # Only the last line may lack its newline; the patch program gives one to any other.
    return b"".join(line if line.endswith(b"\n") else line + b"\n"
                    for line in out[:-1]) + b"".join(out[-1:])


def _diff_inputs(target: str | Path, diff: str | Path) -> tuple[bytes, bytes]:
    try:
        return Path(target).read_bytes(), Path(diff).read_bytes()
    except OSError as exc:
        raise CompatError(f"cannot read {exc.filename}: {exc.strerror}") from exc


def diff_fits(target: str | Path, diff: str | Path) -> bool:
    """Whether the diff goes into the file without fuzz; nothing is written."""
    return patched(*_diff_inputs(target, diff)) is not None


def diff_applied(target: str | Path, diff: str | Path) -> bool:
    """Whether the file holds the diff, in that it comes out again without fuzz."""
    return patched(*_diff_inputs(target, diff), reverse=True) is not None


def apply_diff(target: str | Path, diff: str | Path) -> bool:
    """Put the diff into the file, all of it or nothing; False when a hunk does not fit."""
    target = Path(target)
    result = patched(*_diff_inputs(target, diff))
    if result is None:
        return False
    # A new file renamed over the old one, as the patch program does, with the old one's mode.
    scratch = target.with_name(f"{target.name}.winsteam-new.{os.getpid()}")
    try:
        scratch.write_bytes(result)
        scratch.chmod(stat.S_IMODE(target.stat().st_mode))
        scratch.replace(target)
    except OSError as exc:
        raise CompatError(f"cannot write {target}: {exc}") from exc
    finally:
        scratch.unlink(missing_ok=True)
    return True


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
    """(WinSteam runs on this build, every reason it does not joined with "; ")."""
    found = unfit(tool_dir, patches_dir)
    return not found, "; ".join(found)


def unfit(tool_dir: str | Path, patches_dir: str | Path) -> list[str]:
    """Every reason a required patch module does not fit this build; empty when all fit."""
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
        if shutil.which("patch"):
            try:
                result = subprocess.run(
                    ["patch", "--dry-run", "-s", "-p0", "-F3", "-o", "/dev/null",
                     str(source), "-i", str(payload)],
                    capture_output=True, text=True, timeout=60)
            except (OSError, subprocess.SubprocessError) as exc:
                raise CompatError(f"cannot run patch: {exc}") from exc
            fits = result.returncode == 0
        else:
            # Without the patch program the same placement is tried here, with no fuzz.
            fits = diff_fits(source, payload)
        if not fits:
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
    """Whether the cross-GPU payload goes into this build, by the rule of check()."""
    tag = build_tag(tool_dir)
    return bool(tag) and (digests["fingerprint"], tag) in fitted_builds(
        patches_dir)


def index_entry(patches_dir: str | Path, digests: dict[str, str],
                epoch: int = 0, tool_dir: str | Path | None = None,
                ) -> IndexEntry:
    """What the index records about one build; without a tree it is not whitelisted."""
    if tool_dir is None:
        # No tree means no release name, so the payload cannot be said to fit.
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


def _repo() -> Path:
    return Path(__file__).resolve().parent


def main(argv: list[str]) -> int:
    if len(argv) < 2:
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
              "  index-info URL CACHE SHIPPED    where the index comes from\n"
              "  apply-diff FILE DIFF            put a diff in, with no fuzz\n"
              "  diff-applied FILE DIFF          does the file hold that diff",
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
            # Not run by setup: a fingerprint recorded from the installed build would prove nothing.
            destination = Path(argv[3]) if len(argv) > 3 else patches
            digests = component_digests(components(argv[2]))
            (destination / "compat-components.json").write_text(
                json.dumps(digests, indent=2, sort_keys=True) + "\n")
            print(digests["fingerprint"])
            return 0
        if command == "index-add":
            # Merges one entry; the index is rewritten sorted so a re-run produces no diff.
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
            # The build the CEF payload came from, which need not be the build WinSteam targets.
            document["payload_built_against"] = (
                (payload / "built-against").read_text().strip())
            # Entries taken against other patches are not true of these, so they are dropped.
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
            # Prints one word and always exits 0: an unknown build is not an error.
            print(status_of(merge_indexes(argv[3:]), argv[2]))
            return 0
        if command == "index-reason":
            # Empty for a supported or unknown build; always exits 0, like index-status.
            print((merge_indexes(argv[3:]).get(argv[2]) or {})
                  .get("reason", "") or "")
            return 0
        if command == "index-epoch":
            # Empty when the index records no epoch for the tag; always exits 0.
            raw = (merge_indexes(argv[3:]).get(argv[2]) or {}).get("epoch")
            print(raw if isinstance(raw, int) and not isinstance(raw, bool)
                  and raw > 0 else "")
            return 0
        if command == "index-patchset":
            print(index_patchset(argv[2]) if len(argv) > 2
                  else patchset(patches))
            return 0
        if command == "index-refresh":
            # Exits 0 when the cache is current, 1 when nothing usable came, 3 when fetching is off.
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
        if command == "apply-diff":
            if apply_diff(argv[2], argv[3]):
                return 0
            print(f"the diff does not go into {argv[2]} without fuzz; "
                  "nothing was written", file=sys.stderr)
            return 1
        if command == "diff-applied":
            return 0 if diff_applied(argv[2], argv[3]) else 1
        if command == "index-whitelist":
            # One tag per line, newest build first.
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
