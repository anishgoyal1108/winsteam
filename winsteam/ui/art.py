"""Store artwork for games, read from the Steam client's own local cache and never downloaded."""
import os
from pathlib import Path

from winsteam.env import env

# Known filenames per artwork kind, best first; both cache layouts use the same names.
NAMES = {
    "header": ("header.jpg", "library_header.jpg", "library_capsule.jpg"),
    "portrait": ("library_600x900.jpg", "library_capsule.jpg"),
    "hero": ("library_hero.jpg", "library_hero_blur.jpg"),
    "logo": ("logo.png",),
}

# Recorded misses, each valid until the folders that were searched change.
_MISS: dict[tuple[str | int, str], object] = {}
_MISS_LIMIT = 4096


def clear_cache():
    """Forget every recorded miss, so the next lookup searches again."""
    _MISS.clear()


def _safe_appid(appid) -> str:
    """The appid when it is ASCII digits, else "": nothing else may reach the filesystem."""
    s = str(appid).strip()
    return s if s.isascii() and s.isdigit() else ""


def _stamp(roots, appid):
    """What a search for this appid depended on: the folders and their times."""
    out = []
    for root in roots:
        folder = root / "appcache" / "librarycache" / appid
        try:
            times = [folder.stat().st_mtime_ns]
            for child in sorted(folder.iterdir()):
                if child.is_dir():
                    times.append(child.stat().st_mtime_ns)
        except OSError:
            times = None
        out.append((str(folder), tuple(times) if times else None))
    return tuple(out)


def steam_roots() -> list[Path]:
    """Every Steam installation whose cache might hold artwork, richest first."""
    roots = [env.steam_dir]
    if env.steam_root:
        roots.append(Path(env.steam_root))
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
            continue  # an unresolvable root is not a library to search
        if rp not in seen and (r / "appcache" / "librarycache").is_dir():
            seen.add(rp)
            out.append(r)
    return out


def art_path(appid: str | int, kind: str = "header") -> Path | None:
    """Local path to this game's artwork, or None; never raises and never downloads."""
    appid = _safe_appid(appid)
    if not appid or kind not in NAMES:
        return None
    key = (appid, kind)
    roots = steam_roots()
    if not roots:
        # Nothing was searched, so nothing is known to be missing and no miss is recorded.
        return None
    stamp = _stamp(roots, appid)
    if _MISS.get(key) == stamp:
        return None
    wanted = NAMES[kind]
    for root in roots:
        folder = root / "appcache" / "librarycache" / appid
        if not folder.is_dir():
            continue
        # Exact names at the top level first, then anywhere beneath for the <hash>/ layout.
        for name in wanted:
            p = folder / name
            try:
                if p.is_file() and p.stat().st_size > 0:
                    _MISS.pop(key, None)
                    return p
            except OSError:
                pass  # unreadable candidate; fall through to the search below
        for name in wanted:
            try:
                # Sorted: the same filename can occur twice, and directory order must not decide.
                for hit in sorted(folder.rglob(name)):
                    if hit.is_file() and hit.stat().st_size > 0:
                        _MISS.pop(key, None)
                        return hit
            except OSError:
                continue  # an unwalkable folder holds no art to find
    if len(_MISS) >= _MISS_LIMIT:
        _MISS.clear()
    _MISS[key] = stamp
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
