"""Keep the Windows Steam client away from Linux Steam's tools.

WHY
---
The Steam library WinSteam mounts is the Linux client's own, and the Linux
client keeps its compatibility tools in it: every Proton it installs and the
Steam Linux Runtimes. The Windows client treats each app in a library it scans
as its own, and it damages these in one of two ways (both measured):

* Tools whose depot is tagged for Linux (the runtimes, Proton 9.0, Proton
  Experimental). At every start it logs "config changed : removed depots" and
  schedules the removal with a delay it draws anew each time, from two hours
  to two weeks. When the delay runs out inside a session, the tool is emptied.
* Tools whose depot has no platform tag (Proton 8.0, 10.0, 11.0, Hotfix). It
  takes them for its own and updates them, and the commit fails half way on
  the symlinks a Proton tree is full of.

Nothing in the manifest stops either: the client ignores AutoUpdateBehavior
and a platform override alike. What does stop it is the client not seeing the
manifest at all.

HOW
---
A second library folder beside the Steam installation, registered with the
Linux client only. Tools are moved into it (a rename: same filesystem, no
copy), the Linux client goes on finding and updating them there, and the
Windows client never learns the folder exists. Nothing has to be put back
when a session ends, so a crash leaves nothing half done.

A tool is an app whose install directory holds toolmanifest.vdf, the file
Steam itself reads to treat a directory as a compatibility tool. Games,
Steamworks Common Redistributables and everything else stay where they are.

The Linux client installs a tool it downloads later into its default library
again, which is the shared one. So the move runs before every start of the
Windows client, when the Linux client is known to be down.

What the Windows client had staged for such an app before it lost sight of
it stays behind in the shared library: steamapps/downloading/<appid> and
steamapps/temp/<appid> (Proton 8.0's and 10.0's, measured).
Nothing will finish or clear a download of an app the client cannot see, so
the same run removes the staging of every app in the tools library.
"""
import errno
import os
import re
import secrets
import shutil
import subprocess
from pathlib import Path

from winsteam.atomicfile import atomic_write
from winsteam.steamfiles import (manifest_appid, read_manifest, vdf_escape,
                                 vdf_unescape)

DEFAULT_NAME = "SteamLinuxTools"
# Inside the folder, so that nothing of WinSteam's offers it to the Windows
# client as a library to mount (detect.library_paths, winsteam-env.sh).
MARKER = ".winsteam-linux-tools"
MARKER_TEXT = (
    "This Steam library folder holds the Linux Steam client's compatibility\n"
    "tools (Proton, the Steam Linux Runtimes). WinSteam moved them here so\n"
    "that the Windows Steam client it runs cannot see them: it removes or\n"
    "half-updates them otherwise. Linux Steam uses them from here. Do not add\n"
    "this folder to WinSteam's libraries.\n"
)
TOOL_FILE = "toolmanifest.vdf"

_FOLDER = re.compile(r'^\t"(\d+)"[ \t]*\n\t\{\n(.*?)^\t\}\n', re.M | re.S)


class ToolsLibraryError(Exception):
    """The folder cannot be made into a library the Linux client reads."""


def default_dir(steam_root: Path) -> Path:
    return Path(steam_root).parent / DEFAULT_NAME


def is_tools_library(path: Path) -> bool:
    return (Path(path) / MARKER).is_file()


# pgrep reads /proc, and a read there can wait on a process stuck in the
# kernel; the probe gives up after this long.
PROBE_SECONDS = 10


def linux_steam_running() -> bool:
    """Whether this user's Linux Steam client runs. Only pgrep's "no match"
    (exit 1) reads as not running; a probe that cannot run, does not answer
    or fails reads as running, since a library must not move under a client
    that has it loaded. Another user's client is not asked about."""
    try:
        return subprocess.run(["pgrep", "-u", str(os.getuid()), "-x", "steam"],
                              capture_output=True,
                              timeout=PROBE_SECONDS).returncode != 1
    except (OSError, subprocess.TimeoutExpired):
        return True


def _field(block: str, name: str) -> str:
    m = re.search(r'"%s"\s+"((?:[^"\\]|\\.)*)"' % re.escape(name), block)
    return vdf_unescape(m.group(1)) if m else ""


def listed_folders(text: str) -> list[tuple[int, str, str]]:
    """(index, path, contentid) of every folder in a libraryfolders.vdf."""
    return [(int(m.group(1)), _field(m.group(2), "path"),
             _field(m.group(2), "contentid"))
            for m in _FOLDER.finditer(text)]


def _same(a: str | Path, b: str | Path) -> bool:
    return os.path.realpath(a) == os.path.realpath(b)


def _entry(index: int, path: Path, contentid: str) -> str:
    return (f'\t"{index}"\n\t{{\n'
            f'\t\t"path"\t\t"{vdf_escape(str(path))}"\n'
            '\t\t"label"\t\t""\n'
            f'\t\t"contentid"\t\t"{contentid}"\n'
            '\t\t"totalsize"\t\t"0"\n'
            '\t\t"update_clean_bytes_tally"\t\t"0"\n'
            '\t\t"time_last_update_verified"\t\t"0"\n'
            '\t\t"apps"\n\t\t{\n\t\t}\n'
            '\t}\n')


def register(list_file: Path, tools: Path, contentid: str) -> bool:
    """Add the folder to one of the Linux client's two lists. True if it
    was written. The client fills in the sizes and the apps itself."""
    text = list_file.read_text(errors="surrogateescape")
    folders = listed_folders(text)
    if any(_same(path, tools) for _i, path, _c in folders):
        return False
    end = text.rstrip()
    if not folders or not end.endswith("}"):
        raise ToolsLibraryError(
            f"{list_file} is not a library list this understands")
    index = max(i for i, _p, _c in folders) + 1
    atomic_write(list_file, (end[:-1] + _entry(index, tools, contentid)
                             + "}\n").encode(errors="surrogateescape"))
    return True


def ensure_library(tools: Path, steam_root: Path) -> list[str]:
    """Make `tools` a library folder the Linux client of `steam_root` reads.

    A folder needs two things that agree (winsteam_library.py found this the
    hard way for the Windows client): libraryfolder.vdf inside it with a
    contentid, and an entry repeating that contentid in the client's lists.
    The client keeps the list twice, under steamapps/ and under config/.
    """
    steam_root, tools = Path(steam_root), Path(tools)
    main = steam_root / "steamapps" / "libraryfolders.vdf"
    if not main.is_file():
        raise ToolsLibraryError(
            f"{main} does not exist: the Linux Steam client has not run "
            "here, so there is no library list to add the folder to")
    lists = [main]
    second = steam_root / "config" / "libraryfolders.vdf"
    if second.is_file():
        lists.append(second)

    said = []
    inner = tools / "libraryfolder.vdf"
    contentid = ""
    if inner.is_file():
        contentid = _field(inner.read_text(errors="replace"), "contentid")
    for list_file in lists:
        for _i, path, listed in listed_folders(
                list_file.read_text(errors="replace")):
            if not contentid and listed and _same(path, tools):
                contentid = listed
    if not contentid:
        contentid = str(secrets.randbits(62) + 1)
    (tools / "steamapps" / "common").mkdir(parents=True, exist_ok=True)
    if not inner.is_file():
        atomic_write(inner, ('"libraryfolder"\n{\n'
                             f'\t"contentid"\t\t"{contentid}"\n'
                             '\t"label"\t\t""\n}\n').encode())
        said.append(f"made the tools library {tools}")
    if not is_tools_library(tools):
        atomic_write(tools / MARKER, MARKER_TEXT.encode())
    for list_file in lists:
        if register(list_file, tools, contentid):
            said.append(f"added it to {list_file}")
    return said


def tools_in(tools: Path) -> list[str]:
    """The install directories of the tools the tools library holds."""
    common = Path(tools) / "steamapps" / "common"
    try:
        return sorted(p.name for p in common.iterdir()
                      if (p / TOOL_FILE).is_file())
    except OSError:
        return []


def summary(tools: Path | None, libraries: list[Path]) -> str:
    """One line on where Linux Steam's tools are, for Settings.

    It is what tells the user the tools are moved at all;
    `winsteam_tools_library.py status` has the details.
    """
    if tools is None:
        return ("left in the shared library (WINSTEAM_TOOLS_LIBRARY=off): "
                "Windows Steam can remove or half-update them")
    exposed = []
    for root in libraries:
        exposed += exposed_tools(Path(root) / "steamapps", tools)
    text = f"{len(tools_in(tools))} in {tools}, where only Linux Steam sees them"
    if exposed:
        text += (f"; {len(exposed)} still in the shared library, moved at the "
                 "next start of Windows Steam")
    return text


def exposed_tools(steamapps: Path, tools: Path) -> list[tuple[Path, str]]:
    """(manifest, installdir) of every tool whose manifest the Windows
    client would load from this steamapps directory.

    A manifest whose directory is already in the tools library counts: that
    is a move interrupted between its two renames.
    """
    out = []
    for manifest in sorted(Path(steamapps).glob("appmanifest_*.acf")):
        fields = read_manifest(manifest)
        installdir = fields["installdir"] if fields else ""
        if not installdir or "/" in installdir or installdir in (".", ".."):
            continue
        here = Path(steamapps) / "common" / installdir
        there = Path(tools) / "steamapps" / "common" / installdir
        if (here / TOOL_FILE).is_file() or (
                not here.exists() and (there / TOOL_FILE).is_file()):
            out.append((manifest, installdir))
    return out


def move_tools(steam_root: Path, libraries: list[Path],
               tools: Path) -> tuple[list[str], list[str]]:
    """Move every exposed tool into the tools library.

    `libraries` are the library roots the Windows client is given (the Steam
    root among them). Returns (what was done, what was left and why). The
    directory goes first: if the second rename never happens, the manifest
    still in the shared library is recognised and moved by the next run.
    """
    steam_root, tools = Path(steam_root), Path(tools)
    done: list[str] = []
    left: list[str] = []
    found = []
    for root in libraries:
        if _same(root, tools) or is_tools_library(root):
            left.append(f"{root} is the tools library itself and is among "
                        "WinSteam's libraries: take it out of them")
            continue
        found += exposed_tools(Path(root) / "steamapps", tools)
    if not found:
        return done, left
    done += ensure_library(tools, steam_root)
    for manifest, installdir in found:
        src = manifest.parent / "common" / installdir
        dst = tools / "steamapps" / "common" / installdir
        new_manifest = tools / "steamapps" / manifest.name
        if new_manifest.exists() or (src.exists() and dst.exists()):
            left.append(f"{installdir}: the tools library already has one "
                        f"({dst}); look at both")
            continue
        try:
            if src.exists():
                os.rename(src, dst)
            os.rename(manifest, new_manifest)
        except OSError as e:
            if e.errno == errno.EXDEV:
                left.append(f"{installdir}: {manifest.parent} is on another "
                            "filesystem than the tools library; it stays "
                            "where the Windows client can see it")
            else:
                left.append(f"{installdir}: {e}")
            continue
        done.append(f"moved {installdir} ({manifest.name}) to {tools}")
    return done, left


STAGING = ("downloading", "temp")


def stale_staging(libraries: list[Path], tools: Path) -> list[tuple[str, Path]]:
    """(app id, directory) of the Windows client's download staging, in the
    libraries it is given, for every app whose manifest is in the tools
    library: moved by this run or an earlier one."""
    tools = Path(tools)
    moved = sorted({manifest_appid(m) for m in
                    (tools / "steamapps").glob("appmanifest_*.acf")})
    out = []
    for root in libraries:
        if _same(root, tools) or is_tools_library(root):
            continue
        for appid in moved:
            # A stray file name in there ("appmanifest_.acf", or one whose
            # id reads "..") would name downloading/ itself, or steamapps.
            if not appid.isdigit():
                continue
            for kind in STAGING:
                staged = Path(root) / "steamapps" / kind / appid
                if staged.is_dir() and not staged.is_symlink():
                    out.append((appid, staged))
    return out


def remove_staging(found: list[tuple[str, Path]]) -> tuple[list[str], list[str]]:
    """Remove what stale_staging found. Returns (what was done, what was
    left and why). Only while neither client runs: the caller's to check."""
    done, left = [], []
    for appid, staged in found:
        try:
            shutil.rmtree(staged)
        except OSError as e:
            left.append(f"{staged}: {e.strerror or e}")
            continue
        done.append(f"removed the Windows client's staging of {appid}, which "
                    f"is in the tools library: {staged}")
    return done, left
