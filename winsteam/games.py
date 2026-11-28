"""The Steam library and per-game configuration.

Everything the launcher knows about games that does not need Qt: the games
config file, manifests and metadata from the Steam clients, install state,
process probes and renderer detection caching.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import winsteam.renderer.detect as renderer_detect
from winsteam.appinfo import AppMeta
from winsteam.env import env, steam_client_running
from winsteam.steamfiles import installed_depots, manifest_appid, read_manifest
from winsteam.pinned_archive import atomic_write

KEYS = ("NAME", "RENDERER", "UIMODE", "ENV", "HDR", "GAMEMODE", "ARGS", "GPU",
        "PRELAUNCH", "POSTLAUNCH")

# appid -> (display name, install directory); the install directory is "" for
# an owned game that is not installed.
GameMap = dict[str, tuple[str, str]]
MetadataMap = dict[str, AppMeta]


# --------------------------------------------------------------------------
# config file: parsed line-wise so comments survive a save
# --------------------------------------------------------------------------
class GamesConf:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lines = []
        self.unreadable = ""
        if path.exists():
            try:
                # An unreadable config must not stop the window from
                # opening, or there is no way to fix it from the UI: the
                # launcher says what `unreadable` holds, and reports what
                # save() raises.
                self.lines = path.read_text(errors="replace").splitlines()
            except OSError as e:
                self.unreadable = e.strerror or str(e)

    def sections(self) -> dict[str, tuple[int, int]]:
        """appid -> (start_index, end_index_exclusive)

        The first block wins when an appid appears twice, which is the one
        winsteam-game.sh reads. Taking the last meant the window edited one
        block and the launch script obeyed another.
        """
        out: dict[str, tuple[int, int]] = {}
        cur: str | None = None
        start = 0
        for i, ln in enumerate(self.lines):
            m = re.match(r"^\[(\d+)\]\s*$", ln)
            if m:
                if cur is not None:
                    out.setdefault(cur, (start, i))
                cur, start = m.group(1), i
            elif re.match(r"^\[", ln) and cur is not None:
                out.setdefault(cur, (start, i))
                cur = None
        if cur is not None:
            out.setdefault(cur, (start, len(self.lines)))
        return out

    def get(self, appid: str) -> dict[str, str] | None:
        sec = self.sections().get(appid)
        if not sec:
            return None
        vals: dict[str, str] = {}
        for ln in self.lines[sec[0] + 1:sec[1]]:
            m = re.match(r"^([A-Z]+)=(.*)$", ln)
            if m and m.group(1) in KEYS:
                vals.setdefault(m.group(1), m.group(2))
        return vals

    def put(self, appid: str, vals: dict[str, str]) -> None:
        sec = self.sections().get(appid)
        if sec is None:
            block = [""] + [f"[{appid}]"] + [f"{k}={vals.get(k, '')}" for k in KEYS
                                             if vals.get(k, "") != "" or k in ("ENV", "HDR", "GAMEMODE")]
            self.lines.extend(block)
            return
        start, end = sec
        body = self.lines[start + 1:end]
        seen = set()
        kept = []
        for ln in body:
            m = re.match(r"^([A-Z]+)=(.*)$", ln)
            if m and m.group(1) in KEYS:
                k = m.group(1)
                # Later copies of a key are dropped, not left behind. The
                # reader takes the first, so an untouched second line made the
                # file say two different things about the same setting.
                if k in seen:
                    continue
                seen.add(k)
                kept.append(f"{k}={vals.get(k, '')}")
                continue
            kept.append(ln)
        body = kept
        # append keys that had no line yet, after the last KEY= line (keeps
        # trailing blank lines and comments where they were)
        missing = [k for k in KEYS if k not in seen and vals.get(k, "") != ""]
        if missing:
            last = max((i for i, ln in enumerate(body)
                        if re.match(r"^[A-Z]+=", ln)), default=-1)
            for off, k in enumerate(missing):
                body.insert(last + 1 + off, f"{k}={vals[k]}")
        self.lines[start + 1:end] = body

    def save(self):
        """Write the file back, raising OSError when it cannot be written."""
        backup = self.path.with_suffix(self.path.suffix + ".bak")
        if self.path.exists():
            shutil.copy2(self.path, backup)
        atomic_write(
            self.path,
            ("\n".join(self.lines).rstrip("\n") + "\n").encode())


# --------------------------------------------------------------------------
# environment probes
# --------------------------------------------------------------------------


# Steam's StateFlags bitfield. 4 is "fully installed"; 2 adds "update
# required". Anything without 4 has not finished downloading.
STATE_FULLY_INSTALLED = 4
STATE_UPDATE_REQUIRED = 2
SORT_LABELS = {
    "alphabetical": "Alphabetical",
    "release-date": "Release date",
    "recently-played": "Recently played",
}

# Steam's own common/type for apps that are not a game to launch. The
# toolmanifest.vdf check below is the on-disk version of the same question,
# but it only answers it for tools that ship one: Proton Experimental and
# Steam Linux Runtime 2.0 (soldier) have none anywhere in their trees, so
# both reached the library list as launchable titles.
NON_LAUNCHABLE_TYPES = frozenset({
    "tool", "config", "music", "video", "series", "hardware", "driver",
    "dlc", "beta", "franchise",
})

# Steam writes this into an appmanifest when it installs an app before it has
# the store metadata, and never rewrites the file once the real name arrives.
# So an ordinary installed game sits on disk called "appid_294100", and the
# manifest is not the place to learn its title.
_PLACEHOLDER_NAME = re.compile(r"^appid_\d+$")


def installed_games(metadata: MetadataMap | None = None) -> GameMap:
    """Everything the manifests say is on disk, named from the appinfo cache.

    `metadata` is what steam_game_metadata() returns. It is optional because
    the manifests alone still describe the install, but without it the two
    metadata-informed corrections below cannot be made.
    """
    metadata = metadata or {}
    games = {}
    for lib in env.libraries:
        for f in lib.glob("appmanifest_*.acf"):
            appid = manifest_appid(f)
            # One unreadable manifest is one missing game, not an empty
            # library.
            fields = read_manifest(f)
            if fields is None:
                continue
            installdir = fields["installdir"]
            cached = metadata.get(appid)
            if cached is not None and cached.get("type", "") in NON_LAUNCHABLE_TYPES:
                continue
            # Compat tools and runtimes carry appmanifests exactly like games,
            # so they showed up in the list as launchable titles -- the six
            # Proton builds even came back "detected: d3d9". Steam marks them
            # with a toolmanifest.vdf, which is the signal it uses itself.
            if installdir and (lib / "common" / installdir / "toolmanifest.vdf").is_file():
                continue
            # Shared redistributables (VC++ runtimes, DirectX) ship as an app
            # with an ordinary appmanifest but are not launchable.
            if installdir == "Steamworks Shared":
                continue
            name = fields["name"]
            if not name or _PLACEHOLDER_NAME.match(name):
                name = (cached.get("name", "") if cached else "") or name
            games[appid] = (name or appid, installdir)
    return games


def steam_client_roots() -> tuple[Path, ...]:
    """Steam installations that can contribute local library metadata."""
    roots = [env.steam_dir]
    if env.steam_root:
        roots.append(env.steam_root)
    return tuple(dict.fromkeys(roots))


def steam_game_metadata() -> MetadataMap:
    """Cached names and release dates from every available Steam client."""
    merged: MetadataMap = {}
    try:
        from winsteam.appinfo import load_appinfo
        for root in steam_client_roots():
            appinfo = load_appinfo(root)
            if not appinfo:
                continue
            # Every type, not just "game": the installed-library scan needs to
            # recognise a tool in order to drop it, and the owned half filters
            # down to games below.
            for appid, values in appinfo.metadata(types=()).items():
                current = merged.get(appid)
                if current is None:
                    merged[appid] = values.copy()
                    continue
                if not current.get("release_date") and values.get("release_date"):
                    current["release_date"] = values["release_date"]
                # Depot platforms are the same public record in every client;
                # a client that has not fetched them yet has none to give.
                if "depots" not in current and "depots" in values:
                    current["depots"] = values["depots"]
    except (OSError, ValueError, KeyError):
        pass  # an unreadable or malformed appcache yields no metadata
    return merged


def owned_games(metadata: MetadataMap | None = None) -> dict[str, str]:
    """{appid: name} for the whole signed-in library, installed or not.

    Read from the Steam client's own appcache/appinfo.vdf, which it maintains
    for every app the account owns. Nothing is fetched and no API key is
    involved. Returns {} when the cache cannot be read, in which case the
    caller still has the installed games from the manifests.
    """
    metadata = steam_game_metadata() if metadata is None else metadata
    return {
        appid: values["name"] for appid, values in metadata.items()
        if values.get("name") and values.get("type", "game") == "game"
    }


def all_games(metadata: MetadataMap | None = None) -> GameMap:
    """Installed games merged with the rest of the library.

    Installed entries win: their manifest carries the install directory, which
    is what every state check needs. Owned-but-not-installed entries come in
    with an empty directory and resolve to the 'missing' state.
    """
    metadata = steam_game_metadata() if metadata is None else metadata
    games = installed_games(metadata)
    for appid, name in owned_games(metadata).items():
        if appid not in games:
            games[appid] = (name, "")
    return games


def _localconfig_last_played(path: Path) -> dict[str, int]:
    """Read app timestamps from Steam's text VDF without changing it."""
    played: dict[str, int] = {}
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return played
    depth = 0
    in_apps = False
    apps_depth = None
    current_app = None
    for line in lines:
        text = line.strip()
        if text == "{":
            depth += 1
            continue
        if text == "}":
            depth -= 1
            if in_apps and apps_depth is not None and depth < apps_depth:
                in_apps = False
            current_app = None
            continue
        key = re.fullmatch(r'"([^"]+)"', text)
        if key:
            name = key.group(1)
            if name.lower() == "apps":
                in_apps = True
                apps_depth = depth + 1
            elif in_apps and name.isdigit():
                current_app = name
            continue
        last_played = re.fullmatch(r'"LastPlayed"\s+"(\d+)"', text)
        if last_played and current_app:
            played[current_app] = int(last_played.group(1))
    return played


def steam_last_played() -> dict[str, int]:
    """Newest local LastPlayed timestamp for each app across Steam clients."""
    played: dict[str, int] = {}
    for root in steam_client_roots():
        for path in root.glob("userdata/*/config/localconfig.vdf"):
            for appid, timestamp in _localconfig_last_played(path).items():
                played[appid] = max(timestamp, played.get(appid, 0))
    return played


def sorted_game_items(
    games: GameMap,
    mode: str = "alphabetical",
    descending: bool = False,
    metadata: MetadataMap | None = None,
    last_played: dict[str, int] | None = None,
) -> list[tuple[str, tuple[str, str]]]:
    """Sort games while keeping entries with missing dates at the bottom."""
    items = list(games.items())
    if mode == "alphabetical":
        return sorted(
            items,
            key=lambda item: item[1][0].casefold(),
            reverse=descending,
        )
    metadata = metadata or {}
    last_played = last_played or {}
    if mode == "release-date":
        def sort_value(item):
            return metadata.get(item[0], {}).get("release_date", 0)
    elif mode == "recently-played":
        def sort_value(item):
            return last_played.get(item[0], 0)
    else:
        raise ValueError(f"unknown game sort mode: {mode}")
    valued_items = [(sort_value(item), item) for item in items]
    known = [pair for pair in valued_items if pair[0]]
    missing = [item for value, item in valued_items if not value]
    known.sort(
        key=lambda pair: (pair[0], pair[1][1][0].casefold()),
        reverse=descending,
    )
    missing.sort(
        key=lambda item: item[1][0].casefold(),
        reverse=descending,
    )
    return [item for _value, item in known] + missing


# Why install_state() says "needs-update". The launcher has one sentence for
# each, because "open Windows Steam and let it update" is only useful advice
# when it says what Windows Steam is going to do.
REASON_LINUX_FILES = "linux-files"   # the tree holds another platform's build
REASON_MAC_FILES = "macos-files"     # ... and the app cache says it is macOS's
REASON_NEW_BUILD = "new-build"       # Steam wants a newer build than is here
REASON_UNFINISHED = "unfinished"     # the install never completed
REASON_NO_FILES = "no-files"         # a manifest, and no depot behind it


# Why an installed game cannot start yet, by reason: what is wrong, and what
# to let Windows Steam do about it. The launcher's dialog and a refused start
# from anywhere else (winsteam-game.sh: a desktop entry, the command line) say
# the same; only the last step differs.
UPDATE_CAUSES = {
    REASON_LINUX_FILES: (
        "This game still has its Linux files, so Windows Steam cannot "
        "start it yet.",
        "Open Windows Steam, let it update the game"),
    # Said only where the app cache ties every other installed depot to
    # macOS alone: a library shared with Linux Steam holds Linux files, and
    # the tree alone cannot tell.
    REASON_MAC_FILES: (
        "This game still has its macOS files, so Windows Steam cannot "
        "start it yet.",
        "Open Windows Steam, let it update the game"),
    REASON_NEW_BUILD: (
        "Steam has a newer build of this game than the one installed, and "
        "Windows Steam has not installed it yet.",
        "Open Windows Steam, let it update the game"),
    REASON_UNFINISHED: (
        "Steam has not finished installing this game.",
        "Open Windows Steam, let the download finish"),
    REASON_NO_FILES: (
        "This game's files are not in the library any more: another Steam "
        "client removed them.",
        "Open Windows Steam, let it download the game again"),
}


def update_refusal(reason: str, then: str = "then press Refresh here") -> str:
    """What to say for a game that is installed and cannot start yet. An
    unknown reason is said the way the Linux files are."""
    problem, remedy = UPDATE_CAUSES.get(reason, UPDATE_CAUSES[REASON_LINUX_FILES])
    return f"{problem}\n\n{remedy}, {then}."


def installdir_of(appid: str) -> str:
    """The install directory an appid's manifest names, in the first library
    that has one, or "" where no library has it."""
    for library in env.libraries:
        fields = read_manifest(library / f"appmanifest_{appid}.acf")
        if fields is not None and fields["installdir"]:
            return fields["installdir"]
    return ""


def start_refusal(appid: str) -> str:
    """Why a start of this game outside the launcher must not go on, or "".

    The launcher refuses Play for a game that is installed and cannot start
    yet (unfinished, a newer build pending, another platform's files, files
    removed). Nothing else asked: a desktop entry or `winsteam-game.sh APPID`
    started the session and handed the game to a client that could not run
    it. A game no library has, or one with no files at all, is not refused
    here: Windows Steam offers to install it.
    """
    installdir = installdir_of(appid)
    if not installdir:
        return ""
    metadata = steam_game_metadata()
    if install_state(installdir, metadata) != "needs-update":
        return ""
    return update_refusal(update_reason(installdir, metadata),
                          "then start the game again")


REFUSED = 5     # the exit code winsteam-game.sh refuses a start with


def game_name(appid: str) -> str:
    """The name Steam has for a game: its manifest's, or the app cache's
    where the manifest holds Steam's placeholder or the game is not
    installed; "" when neither knows it.

    For winsteam-game.sh, for a game with no NAME= in the games file (one
    started from a desktop entry or the command line), which it called
    "appid N" in every message, the refusal and its notification included.
    """
    metadata = steam_game_metadata()
    name = installed_games(metadata).get(appid, ("", ""))[0]
    if name == appid or _PLACEHOLDER_NAME.match(name):
        name = ""
    meta = metadata.get(appid)
    return name or (meta.get("name", "") if meta else "")


def main(argv: list[str]) -> int:
    """winsteam_games.py refusal APPID: the text and exit code 5 when the
    game cannot start yet; nothing and 0 otherwise.
    winsteam_games.py name APPID: the game's name and 0; nothing and 1 when
    Steam has none."""
    if len(argv) != 3 or argv[1] not in ("refusal", "name") or not argv[2].isdigit():
        print("usage: winsteam_games.py refusal APPID | name APPID")
        return 2
    if argv[1] == "name":
        name = game_name(argv[2])
        if not name:
            return 1
        print(name)
        return 0
    text = start_refusal(argv[2])
    if not text:
        return 0
    print(text)
    return REFUSED


def install_state(installdir: str, metadata: MetadataMap | None = None) -> str:
    """'ready' | 'needs-update' | 'missing'.

    The interesting case is 'needs-update'. This library was adopted from a
    Linux Steam install, so a game installed there holds Linux binaries and no
    Windows ones. Steam handles that by offering an update that fetches the
    Windows build, and the game cannot start here until that finishes.

    Derived entirely from what is on disk, never from a list of app ids: the
    same game flips to 'ready' the moment its update lands, and a title that
    was never installed on Linux is 'ready' from the start.

    `metadata` is what steam_game_metadata() returns. With it, a game whose
    installed depots are another platform's is 'needs-update' even when its
    tree holds an .exe; without it, the tree alone decides that.
    """
    return _install_verdict(installdir, metadata)[0]


def update_reason(installdir: str, metadata: MetadataMap | None = None) -> str:
    """Which REASON_* is behind 'needs-update', or "" for any other state."""
    return _install_verdict(installdir, metadata)[1]


def _install_verdict(installdir: str,
                     metadata: MetadataMap | None = None) -> tuple[str, str]:
    if not installdir:
        return "missing", ""
    found_install = False
    reason = ""
    for lib in env.libraries:
        d = lib / "common" / installdir
        if d.is_dir():
            found_install = True
            verdict = _manifest_verdict(lib, installdir, metadata)
            if verdict is not None:
                # For a tree Steam calls ready, the reason is only what to
                # say should the tree then turn out to hold nothing to run.
                reason = reason or verdict[1]
                if verdict[0] == "needs-update":
                    continue
            if _tree_has_windows_exe(d):
                return "ready", ""
    if not found_install:
        return "missing", ""
    return "needs-update", reason or REASON_LINUX_FILES


def _manifest_verdict(library: Path, installdir: str,
                      metadata: MetadataMap | None = None,
                      ) -> tuple[str, str] | None:
    """Steam's explicit (state, reason) for one installed tree, when it has one.

    The library is shared with the Linux Steam client, and each client marks
    the other's installs "update required" when it logs on: it wants its own
    platform's depots there. Such a mark says nothing about the files, and it
    stays: the Windows client rewrites the manifest and keeps the flag until
    the game is next started or the other client's schedule comes up (measured
    2026-11-27: ten games, days each). So the flag refuses a game only when
    the file also names a build newer than the installed one.

    The file names the depots that are installed and not the platform each
    is for; the client's app cache has that (`metadata`). A game whose
    installed depots include one for another platform holds that platform's
    build, whatever its tree looks like: the Linux build of a game can ship
    an .exe. Windows Steam fetches its own build before it starts such a
    game, so it is not ready here. Without the cache, or for a depot the
    cache does not tie to a platform, the tree decides as before: the caller
    looks for a Windows executable.

    A manifest that calls the game installed with nothing on disk
    (SizeOnDisk 0) is what the Linux client leaves after removing a game it
    has no build of. Steam's state is "ready"; the reason is for the caller,
    which will find no executable.
    """
    for manifest in library.glob("appmanifest_*.acf"):
        fields = read_manifest(manifest)
        if fields is None or fields["installdir"] != installdir:
            continue
        if not fields["StateFlags"].isdigit():
            return None
        flags = int(fields["StateFlags"])
        if not flags & STATE_FULLY_INSTALLED:
            return "needs-update", REASON_UNFINISHED
        if (flags & STATE_UPDATE_REQUIRED
                and fields["TargetBuildID"] not in ("", "0", fields["buildid"])):
            return "needs-update", REASON_NEW_BUILD
        other = _another_platform_installed(manifest, metadata)
        if other:
            return "needs-update", other
        emptied = REASON_NO_FILES if fields["SizeOnDisk"] == "0" else ""
        return "ready", emptied
    return None


def _another_platform_installed(manifest: Path,
                                metadata: MetadataMap | None) -> str:
    """Whether a depot this manifest calls installed is not one for Windows:
    REASON_MAC_FILES when every such depot is macOS's alone, else
    REASON_LINUX_FILES; "" when none is.

    Only a depot the app cache ties to platforms can say so. One it does not
    know, or one with no platform, is no evidence either way.
    """
    cached = (metadata or {}).get(manifest_appid(manifest))
    platforms = cached.get("depots") if cached else None
    if not platforms:
        return ""
    others = [platforms[depot] for depot in installed_depots(manifest)
              if depot in platforms and "windows" not in platforms[depot]]
    if not others:
        return ""
    if all(set(p) == {"macos"} for p in others):
        return REASON_MAC_FILES
    return REASON_LINUX_FILES


def has_windows_exe(installdir: str) -> bool:
    """True if ANY library holds a tree for this game containing an .exe.

    Some installs are Linux-native ELF builds with no Windows executable, so
    Windows Steam cannot run them from the adopted depot.
    Rather than hardcoding app IDs, this checks the actual trees -- and it has to
    check both libraries, because a game can be native in one and Windows in the
    other.
    """
    roots = [lib / "common" / installdir for lib in env.libraries]
    roots = [r for r in roots if r.is_dir()]
    if not roots:
        return True  # unknown -- do not cry wolf
    return any(_tree_has_windows_exe(root) for root in roots)


def game_install_root(installdir: str) -> Path | None:
    """Return the installed tree WinSteam will use for per-game files."""
    roots = [lib / "common" / installdir for lib in env.libraries]
    existing = [root for root in roots if root.is_dir()]
    return next(
        (root for root in existing if _tree_has_windows_exe(root)),
        existing[0] if existing else None,
    )


def _tree_has_windows_exe(root: Path) -> bool:
    base = str(root).count(os.sep)
    for cur, dirs, files in os.walk(root):
        if any(filename.lower().endswith(".exe") for filename in files):
            return True
        if cur.count(os.sep) - base > 3:
            dirs[:] = []
    return False



def linux_steam_running() -> bool:
    return subprocess.run(["pgrep", "-x", "steam"], capture_output=True).returncode == 0


def winsteam_session_running() -> bool:
    """Whether a process belongs to the configured WinSteam Wine prefix."""
    root = str(env.prefix_root).rstrip("/")
    prefix = str(env.prefix).rstrip("/")
    markers = {
        f"STEAM_COMPAT_DATA_PATH={root}".encode(),
        f"STEAM_COMPAT_DATA_PATH={root}/".encode(),
        f"WINEPREFIX={prefix}".encode(),
        f"WINEPREFIX={prefix}/".encode(),
    }
    user_id = os.getuid()
    with os.scandir("/proc") as processes:
        for process in processes:
            if not process.name.isdigit():
                continue
            try:
                if process.stat(follow_symlinks=False).st_uid != user_id:
                    continue
                environ = Path(process.path, "environ").read_bytes()
            except OSError:
                continue  # a process that exited or is not ours is not the game
            if markers.intersection(environ.split(b"\0")):
                return True
    return False


def session_appid() -> str:
    try:
        return (env.state / "session-appid").read_text().strip()
    except OSError:
        return ""


_RENDERER_CACHE: dict[str, str] = {}
_GAME_BITNESS_CACHE: dict[str, int | None] = {}


def detect_renderer(appid: str) -> str:
    """The detected engine for a game, or "".

    Same detector the launch path uses (PE import tables, Source 2 rendersystem
    modules), so what the UI shows is what would actually be chosen -- a second
    heuristic here would be a second thing to keep in sync.
    """
    if appid in _RENDERER_CACHE:
        return _RENDERER_CACHE[appid]
    try:
        eng, _source = renderer_detect.detect(appid)
    except OSError:
        eng = None
    eng = _RENDERER_CACHE[appid] = eng or ""
    return eng


def detect_game_bitness(appid: str) -> int | None:
    """Return the detected game executable's PE bitness, or None."""
    if appid in _GAME_BITNESS_CACHE:
        return _GAME_BITNESS_CACHE[appid]
    try:
        exe = renderer_detect.detected_game_executable(appid)
        bits = renderer_detect.pe_bitness(exe) if exe is not None else None
    except OSError:
        bits = None
    _GAME_BITNESS_CACHE[appid] = bits
    return bits


def clear_detection_caches() -> None:
    """Forget cached renderer and bitness results; the library changed on disk."""
    _RENDERER_CACHE.clear()
    _GAME_BITNESS_CACHE.clear()
