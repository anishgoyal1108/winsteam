"""Store artwork for games, taken from the Steam client's own local cache.

WHY LOCAL ONLY
--------------
The Steam client already downloads artwork for every game in the signed-in
account and keeps it under appcache/librarycache. Fetching the same pictures
again over the network would be slower, would fail offline, and would depend on
a per-title URL whose format changes over time. So this reads what is already
on disk and never touches the network.

THE LAYOUT
----------
Steam has used two layouts and both are present in a long-lived install. The
filename is the stable part; the path around it is not:

    librarycache/<appid>/header.jpg                    older titles
    librarycache/<appid>/<hash>/library_header.jpg     newer titles

So a lookup is "search this appid's folder for a file with one of these known
names", at whatever depth it sits. No hash has to be guessed, no aspect-ratio
heuristic is needed, and nothing is keyed to a particular game.

    art_path(appid, "header")     460x215 banner
    art_path(appid, "portrait")   600x900 library capsule
    art_path(appid, "hero")       wide background
    art_path(appid, "logo")       transparent logo
"""
import os
from pathlib import Path

# Known filenames per artwork kind, best first. Both layouts use these same
# names, which is what makes the lookup layout-independent.
NAMES = {
    "header": ("header.jpg", "library_header.jpg", "library_capsule.jpg"),
    "portrait": ("library_600x900.jpg", "library_capsule.jpg"),
    "hero": ("library_hero.jpg", "library_hero_blur.jpg"),
    "logo": ("logo.png",),
}

_MISS = set()          # appid/kind pairs with nothing on disk, so we look once


def _safe_appid(appid) -> str:
    """Only digits reach the filesystem.

    appids come from parsed .acf files and from Steam's own caches, so they are
    influenced by file contents; letting a non-numeric one through would allow
    a crafted name to walk out of the cache directory.
    """
    s = str(appid).strip()
    return s if s.isdigit() else ""


def steam_roots():
    """Every Steam installation whose cache might hold artwork, richest first.

    The client inside the wine prefix has art for the whole signed-in library,
    so it comes before the Linux install, which only holds art for what that
    client happened to display.
    """
    roots = []
    pfx = os.environ.get("WINSTEAM_PREFIX")
    if pfx:
        roots.append(Path(pfx) / "drive_c" / "Program Files (x86)" / "Steam")
    env_root = os.environ.get("WINSTEAM_STEAM_ROOT")
    if env_root:
        roots.append(Path(env_root))
    home = Path.home()
    roots += [
        home / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
        home / ".local/share/Steam",
        home / ".steam/steam",
    ]
    out, seen = [], set()
    for r in roots:
        try:
            rp = r.resolve()
        except OSError:
            continue
        if rp not in seen and (r / "appcache" / "librarycache").is_dir():
            seen.add(rp)
            out.append(r)
    return out


def art_path(appid, kind="header"):
    """Local path to this game's artwork, or None. Never raises and never
    downloads: a missing picture is a placeholder, not an error."""
    aid = _safe_appid(appid)
    if not aid or kind not in NAMES:
        return None
    key = (aid, kind)
    if key in _MISS:
        return None
    wanted = NAMES[kind]
    for root in steam_roots():
        folder = root / "appcache" / "librarycache" / aid
        if not folder.is_dir():
            continue
        # Exact names at the top level first, then anywhere beneath, which
        # covers the <hash>/ layout without needing to know the hash.
        for name in wanted:
            p = folder / name
            try:
                if p.is_file() and p.stat().st_size > 0:
                    return p
            except OSError:
                pass
        for name in wanted:
            try:
                for hit in folder.rglob(name):
                    if hit.is_file() and hit.stat().st_size > 0:
                        return hit
            except OSError:
                continue
    _MISS.add(key)
    return None


if __name__ == "__main__":
    import sys
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    if args:
        for a in args:
            for k in NAMES:
                print(f"  {a:<10} {k:<9} {art_path(a, k)}")
    else:
        for r in steam_roots():
            n = len([d for d in (r / "appcache/librarycache").iterdir()
                     if d.name.isdigit()])
            print(f"  {n:>5} appids  {r}")
