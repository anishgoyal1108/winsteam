"""Keep the Linux Steam client from changing the games WinSteam plays.

WHY
---
The Steam library WinSteam mounts is the Linux client's own. When the Linux
client logs on it looks at every game the account played in the last day or
so (its own record, up to about 26 hours; not the manifest's LastPlayed), and
changes the ones it would install differently, at once: a game with a Linux
build is switched to it, and one without loses its files. Windows Steam
downloads both again at its next start (1.19 GB and 0.56 GB here,
measured). Games with a Proton mapping of their own in the Linux client's
config.vdf are left alone: the client installs them as Windows games, which
is what they are here.

HOW
---
Before WinSteam starts a game it writes such a mapping for it, while the
Linux client is down (it rewrites config.vdf when it exits, so a write while
it runs is lost), and only when the game has none: a mapping the user chose
is never touched. The tool named is WINSTEAM_LINUX_MAPPING_TOOL, Valve's
Proton Experimental (proton_experimental) by default, which is what the game
then runs with if it is started from the Linux client. config.vdf is copied
once, before the first write, to config.vdf.winsteam-backup. Each mapping
written is recorded in WinSteam's state directory, so that remove takes back
those, and only those still as written.

Steam writes config.vdf one key or brace per line, indented with tabs; this
reads and writes it that way and leaves every other line as it is.
"""
import os
import re
import shutil
from pathlib import Path

from winsteam.atomicfile import atomic_write
from winsteam.steamfiles import vdf_escape, vdf_unescape

DEFAULT_TOOL = "proton_experimental"
# What Steam writes for a mapping chosen in a game's properties.
PRIORITY = "250"
RECORD_NAME = "linux-mappings"
BACKUP_SUFFIX = ".winsteam-backup"

_KEY = re.compile(r'^(\s*)"((?:[^"\\]|\\.)*)"\s*$')
_PAIR = re.compile(r'^\s*"((?:[^"\\]|\\.)*)"\s+"((?:[^"\\]|\\.)*)"\s*$')


def config_vdf(steam_root: Path) -> Path:
    return Path(steam_root) / "config" / "config.vdf"


def _block_end(lines: list[str], key_at: int) -> int | None:
    """The index of the brace closing the block whose key is at key_at."""
    if key_at + 1 >= len(lines) or lines[key_at + 1].strip() != "{":
        return None
    depth = 0
    for i in range(key_at + 1, len(lines)):
        token = lines[i].strip()
        if token == "{":
            depth += 1
        elif token == "}":
            depth -= 1
            if depth == 0:
                return i
    return None


def _children(lines: list[str], key_at: int) -> list[tuple[str, int, int]]:
    """(key, its line, the line of its closing brace) of each block directly
    inside the block whose key is at key_at."""
    end = _block_end(lines, key_at)
    if end is None:
        return []
    out = []
    i = key_at + 2
    while i < end:
        m = _KEY.match(lines[i])
        child_end = _block_end(lines, i) if m else None
        if m is not None and child_end is not None:
            out.append((vdf_unescape(m.group(2)), i, child_end))
            i = child_end + 1
        else:
            i += 1
    return out


def _find_path(lines: list[str], path: list[str]) -> int | None:
    """The line of the block at this path of keys (case as Steam ignores it)."""
    at = None
    for name in path:
        if at is None:
            candidates = [i for i, line in enumerate(lines)
                          if (m := _KEY.match(line))
                          and vdf_unescape(m.group(2)).lower() == name.lower()
                          and _block_end(lines, i) is not None]
        else:
            candidates = [i for key, i, _e in _children(lines, at)
                          if key.lower() == name.lower()]
        if not candidates:
            return None
        at = candidates[0]
    return at


STEAM_PATH = ["InstallConfigStore", "Software", "Valve", "Steam"]


def _mapping_block(lines: list[str]) -> int | None:
    steam = _find_path(lines, STEAM_PATH)
    if steam is None:
        return None
    for key, i, _e in _children(lines, steam):
        if key == "CompatToolMapping":
            return i
    return None


def _fields(lines: list[str], start: int, end: int) -> dict[str, str]:
    out = {}
    for line in lines[start + 2:end]:
        m = _PAIR.match(line)
        if m:
            out[vdf_unescape(m.group(1)).lower()] = vdf_unescape(m.group(2))
    return out


def mappings(text: str) -> dict[str, str]:
    """App id (as written, "0" is the default for every title) -> tool name."""
    lines = text.splitlines()
    block = _mapping_block(lines)
    if block is None:
        return {}
    return {key: _fields(lines, i, e).get("name", "")
            for key, i, e in _children(lines, block)}


def _indent(line: str) -> str:
    """The whitespace a line starts with."""
    return line[:len(line) - len(line.lstrip())]


def _entry(indent: str, appid: str, tool: str) -> list[str]:
    inner = indent + "\t"
    return [f'{indent}"{vdf_escape(appid)}"', f"{indent}{{",
            f'{inner}"name"\t\t"{vdf_escape(tool)}"',
            f'{inner}"config"\t\t""',
            f'{inner}"priority"\t\t"{PRIORITY}"',
            f"{indent}}}"]


def with_mapping(text: str, appid: str, tool: str) -> str | None:
    """The text with a mapping of appid to tool added, or None when the game
    has one already or the file has no Steam section to put it in."""
    lines = text.splitlines()
    block = _mapping_block(lines)
    if block is None:
        steam = _find_path(lines, STEAM_PATH)
        if steam is None:
            return None
        indent = _indent(lines[steam]) + "\t"
        new = ([f'{indent}"CompatToolMapping"', f"{indent}{{"]
               + _entry(indent + "\t", appid, tool) + [f"{indent}}}"])
        lines[steam + 2:steam + 2] = new
    else:
        if any(key == appid for key, _i, _e in _children(lines, block)):
            return None
        end = _block_end(lines, block)
        indent = _indent(lines[block]) + "\t"
        lines[end:end] = _entry(indent, appid, tool)
    return "\n".join(lines) + ("\n" if text.endswith("\n") else "")


def without_mapping(text: str, appid: str, tool: str) -> str | None:
    """The text without appid's mapping when it is still the one WinSteam
    wrote (that tool, no config); None when there is no such mapping."""
    lines = text.splitlines()
    block = _mapping_block(lines)
    if block is None:
        return None
    for key, i, e in _children(lines, block):
        if key != appid:
            continue
        fields = _fields(lines, i, e)
        if fields.get("name") != tool or fields.get("config", ""):
            return None
        del lines[i:e + 1]
        return "\n".join(lines) + ("\n" if text.endswith("\n") else "")
    return None


def read_record(path: Path) -> list[tuple[str, str]]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        appid, sep, tool = line.partition("\t")
        if sep and appid.isdigit() and tool:
            out.append((appid, tool))
    return out


def _write_record(path: Path, rows: list[tuple[str, str]]) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    atomic_write(Path(path), "".join(f"{a}\t{t}\n" for a, t in rows).encode())


def _write_vdf(vdf: Path, text: str) -> None:
    mode = vdf.stat().st_mode & 0o7777
    atomic_write(vdf, text.encode("utf-8", "surrogateescape"))
    os.chmod(vdf, mode)


def add(steam_root: Path, record: Path, appid: str, tool: str,
        linux_running: bool) -> str:
    """Write appid's mapping if it has none. Returns what to say, or ""
    when there is nothing to say (a mapping is there already, or the Linux
    client has never written its config). A write that fails raises
    OSError."""
    if not appid.isdigit():
        return ""
    vdf = config_vdf(steam_root)
    try:
        text = vdf.read_text(encoding="utf-8", errors="surrogateescape")
    except OSError:
        return ""
    if appid in mappings(text):
        return ""
    if linux_running:
        return (f"no Proton mapping written for {appid}: the Linux Steam "
                "client is running, and it would write over it")
    new = with_mapping(text, appid, tool)
    if new is None:
        return f"no Proton mapping written for {appid}: {vdf} has no Steam section"
    backup = vdf.with_name(vdf.name + BACKUP_SUFFIX)
    if not backup.exists():
        shutil.copy2(vdf, backup)
    _write_vdf(vdf, new)
    rows = [r for r in read_record(record) if r[0] != appid] + [(appid, tool)]
    _write_record(record, rows)
    return (f"wrote a Proton mapping ({tool}) for {appid} in the Linux "
            "client, which then leaves its Windows files alone")


def remove(steam_root: Path, record: Path) -> tuple[list[str], list[str]]:
    """Take back every recorded mapping still as written. Returns (removed
    app ids, app ids left because the user changed or removed them). The
    record is emptied either way: what is left is the user's now.

    With no config.vdf there is no mapping left to take back, and the
    record is emptied. A config.vdf that is there but cannot be read or
    written raises OSError, and the record is kept."""
    rows = read_record(record)
    if not rows:
        return [], []
    vdf = config_vdf(steam_root)
    try:
        text = vdf.read_text(encoding="utf-8", errors="surrogateescape")
    except FileNotFoundError:
        _write_record(record, [])
        return [], []
    removed, left = [], []
    for appid, tool in rows:
        new = without_mapping(text, appid, tool)
        if new is None:
            left.append(appid)
        else:
            text = new
            removed.append(appid)
    if removed:
        _write_vdf(vdf, text)
    _write_record(record, [])
    return removed, left
