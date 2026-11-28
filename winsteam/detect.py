#!/usr/bin/env python3
"""
winsteam_detect.py: find existing Linux Steam installations and describe what
is inside them, so setup can offer to migrate rather than starting empty.

WHY
---
Everything the wizard offers to bring across: the game library, compatdata and
save files, launch options, controller layouts, non-Steam shortcuts, lives in
a Linux Steam directory. Setup therefore has to find that directory before it
can offer anything, and has to be honest when it cannot: a user whose Steam
lives on a second disk or under a custom HOME gets asked to point at it, rather
than silently getting an empty client and no explanation.

A Steam directory is identified by structure, not by name, because it is
routinely renamed or bind-mounted:

    steamapps/          the games, plus libraryfolders.vdf listing other disks
    userdata/<id>/      per-account settings, launch options, cloud saves
    config/             client config, controller layouts, non-Steam shortcuts
    steamapps/compatdata/<appid>/pfx    per-game wine prefixes (Proton saves)

Usage:
    winsteam_detect.py                 human-readable
    winsteam_detect.py --json          machine-readable, for the wizard
    winsteam_detect.py --check PATH    validate a directory the user picked
"""
import json
import re
import sys
from pathlib import Path
from typing import TypedDict

from winsteam.env import STEAM_ROOT_CANDIDATES

from winsteam.steamfiles import vdf_unescape

# What a Steam directory looks like. Nothing here is a hard requirement on its
# own -- a library-only folder has steamapps and nothing else -- so the check
# is scored rather than all-or-nothing.
# One marker per distinct piece of evidence. steamapps/libraryfolders.vdf was
# listed as well, so a folder with a steamapps directory scored twice for it
# and outranked installs carrying more of the other markers.
MARKERS = ("steamapps", "userdata", "config", "steam.sh")

HINT = (
    "A Steam folder contains a 'steamapps' directory (your games), and usually "
    "'userdata' (per-account settings, launch options and cloud saves) and "
    "'config'. Common locations:\n"
    "  ~/.local/share/Steam                                   (native install)\n"
    "  ~/.steam/steam                                         (older native)\n"
    "  ~/.var/app/com.valvesoftware.Steam/.local/share/Steam  (Flatpak)\n"
    "  ~/snap/steam/common/.local/share/Steam                 (Snap)\n"
    "  /run/media/<you>/<disk>/SteamLibrary                   (second disk)"
)


def candidate_roots() -> list[tuple[Path, str]]:
    """Every place a Steam install is plausibly installed, in priority order."""
    home = Path.home()
    candidates = [
        # Same candidates the rest of the tool searches, imported rather than
        # repeated: a list that exists in two places drifts, and this one
        # decides which Steam gets adopted.
        *((home / rel, "flatpak" if "/.var/app/" in f"/{rel}" else "native")
          for rel in STEAM_ROOT_CANDIDATES),
        (home / ".local/share/Steam", "native"),
        (home / ".steam/steam", "native"),
        (home / ".steam/root", "native"),
        (home / "snap/steam/common/.local/share/Steam", "snap"),
    ]
    # The shared list already holds two of the paths spelled out below, and a
    # folder offered twice is reported twice.
    out: list[tuple[Path, str]] = []
    seen: set[Path] = set()
    for path, kind in candidates:
        if path in seen:
            continue
        seen.add(path)
        out.append((path, kind))
    return out


def score(path: Path):
    """How Steam-like a directory is: (hits, present_markers)."""
    present = [m for m in MARKERS if (path / m).exists()]
    return len(present), present


def library_paths(root: Path) -> list[Path]:
    """Extra library folders this install knows about, from libraryfolders.vdf.

    A user with games on a second disk has them listed here and nowhere else,
    so missing this would silently drop most of their library.
    """
    vdf = root / "steamapps" / "libraryfolders.vdf"
    out: list[Path] = []
    try:
        text = vdf.read_text(errors="replace")
    except OSError:
        return out
    for m in re.finditer(r'"path"\s+"([^"]+)"', text):
        p = Path(vdf_unescape(m.group(1)).replace("\\", "/"))
        # Compared resolved: the install is usually reached through a symlink
        # such as ~/.steam/steam, which is not equal to its own target.
        # The Linux client's tools library is in its list and is not a
        # library to offer the Windows client (winsteam/tools_library.py).
        if (p.is_dir() and p.resolve() != Path(root).resolve()
                and not (p / ".winsteam-linux-tools").exists()):
            out.append(p)
    return out


def count_dir(p: Path, dirs_only: bool = False) -> int:
    try:
        return sum(1 for e in p.iterdir() if not dirs_only or e.is_dir())
    except OSError:
        return 0


def is_full_install(root: Path) -> bool:
    """Distinguish a Steam *installation* from a bare *library folder*.

    They need opposite handling. An installation is what actually runs things:
    it owns compatibilitytools.d and the Steam Linux Runtime, so if detection
    missed it, WINSTEAM_STEAM_ROOT has to be repointed at it. A library folder
    on a second disk holds only steamapps/ -- pointing the runtime at one would
    break every path derived from it.
    """
    if any((root / m).exists() for m in (
            "compatibilitytools.d", "steam.sh", "ubuntu12_32", "steamui")):
        return True
    # Any generation of the runtime, not the ones that existed when this was
    # written.
    try:
        return any((root / "steamapps" / "common").glob("SteamLinuxRuntime*"))
    except OSError:
        return False


class SteamInstall(TypedDict):
    """What describe() finds in one Steam folder."""
    path: str
    kind: str
    full_install: bool
    games: int
    manifests: int
    compatdata: int
    accounts: list[str]
    has_userdata: bool
    has_config: bool
    has_shortcuts: bool
    extra_libraries: list[str]


def describe(root: Path, kind: str) -> SteamInstall:
    """What is actually inside, so the wizard can say 'migrate 83 games' rather
    than 'migrate a directory'."""
    sa = root / "steamapps"
    compat = sa / "compatdata"
    ud = root / "userdata"
    accounts = []
    try:
        accounts = [d.name for d in ud.iterdir() if d.is_dir() and d.name.isdigit()]
    except OSError:
        pass  # an unreadable userdata dir reports no accounts
    manifests = []
    try:
        manifests = [f.name for f in sa.glob("appmanifest_*.acf")]
    except OSError:
        pass  # an unreadable steamapps dir reports no manifests
    return {
        "path": str(root),
        "kind": kind,
        "full_install": is_full_install(root),
        # Directories only: a stray file beside the game folders is not a
        # game, and this number is shown to the user as "N games".
        "games": count_dir(sa / "common", dirs_only=True),
        "manifests": len(manifests),
        "compatdata": count_dir(compat),
        "accounts": accounts,
        "has_userdata": ud.is_dir(),
        "has_config": (root / "config").is_dir(),
        "has_shortcuts": any((ud / a / "config" / "shortcuts.vdf").is_file()
                             for a in accounts),
        "extra_libraries": [str(p) for p in library_paths(root)],
    }


def detect() -> list[SteamInstall]:
    """Every distinct Steam install found, best first. Resolved paths are
    de-duplicated because ~/.steam/steam is usually a symlink to one of the
    others and would otherwise be reported twice."""
    seen: dict[Path, SteamInstall] = {}
    for path, kind in candidate_roots():
        try:
            if not path.is_dir():
                continue
            real = path.resolve()
        except OSError:
            continue  # a path we cannot resolve is not a candidate root
        hits, _ = score(path)
        if hits < 1:
            continue
        if real in seen:
            continue
        seen[real] = describe(path, kind)
    out = list(seen.values())
    out.sort(key=lambda d: (d["games"], d["manifests"]), reverse=True)
    return out


def check(path: str | Path, _seen: set[Path] | None = None
          ) -> tuple[bool, str, SteamInstall | None]:
    """Validate a directory the user picked. Returns (ok, message, info)."""
    try:
        p = Path(path).expanduser().resolve()
    except OSError:
        return False, "that path cannot be read", None
    # A "Steam" symlink pointing at its own directory would otherwise send the
    # redirects below round forever.
    _seen = _seen or set()
    if p in _seen:
        return False, ("that does not look like a Steam folder, none of "
                       "steamapps/, userdata/ or config/ are in it"), None
    _seen.add(p)
    if not p.is_dir():
        return False, "that path is not a directory", None

    hits, present = score(p)
    if hits == 0:
        # A very common mistake: picking steamapps, or a library folder's
        # parent. Try to be useful rather than just saying no.
        if p.name == "steamapps" and (p / "common").is_dir():
            return check(p.parent, _seen)
        if (p / "Steam").is_dir():
            return check(p / "Steam", _seen)
        return False, ("that does not look like a Steam folder, none of "
                       "steamapps/, userdata/ or config/ are in it"), None

    info = describe(p, "custom")
    if info["full_install"] and not (p / "steamapps").is_dir():
        return True, ("this is a Steam installation but has no games in it"), info
    if not (p / "steamapps").is_dir():
        return True, ("this has Steam config but no steamapps/, so there are no "
                      "games to migrate from it"), info
    return True, f"found {info['games']} game directories", info


def main(argv: list[str]) -> int:
    if "--check" in argv:
        i = argv.index("--check")
        if i + 1 >= len(argv):
            print(HINT, file=sys.stderr)
            return 2
        ok, msg, info = check(argv[i + 1])
        if "--json" in argv:
            json.dump({"ok": ok, "message": msg, "info": info}, sys.stdout, indent=1)
            print()
        else:
            print(("OK: " if ok else "NO: ") + msg)
        return 0 if ok else 1

    found = detect()
    if "--json" in argv:
        json.dump(found, sys.stdout, indent=1)
        print()
        return 0
    if not found:
        print("No Linux Steam installation found.\n")
        print(HINT)
        return 1
    for d in found:
        print(f"{d['path']}  [{d['kind']}]")
        print(f"   games {d['games']}   manifests {d['manifests']}   "
              f"compatdata {d['compatdata']}")
        print(f"   accounts {','.join(d['accounts']) or '-'}   "
              f"shortcuts {'yes' if d['has_shortcuts'] else 'no'}")
        for e in d["extra_libraries"]:
            print(f"   extra library: {e}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
