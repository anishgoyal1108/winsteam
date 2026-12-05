"""The Steam library and per-game configuration, without Qt."""

import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Final, Literal, get_args

import winsteam.appinfo as appinfo_module
import winsteam.renderer.config as renderer_config
import winsteam.renderer.detect as renderer_detect
from winsteam.appinfo import AppMeta
from winsteam.env import env, load_config
from winsteam.renderer.options import Renderer
from winsteam.steamfiles import (AppsWalker, installed_depots, manifest_appid,
                                 read_manifest)
from winsteam.atomicfile import atomic_write

KEYS = ("NAME", "RENDERER", "UIMODE", "ENV", "HDR", "GAMEMODE", "ARGS", "GPU",
        "PRELAUNCH", "POSTLAUNCH")

# What a client is started with, by the name the editor gives it; the other keys are read by each launch.
SESSION_INPUTS = {
    "ENV": "environment",
    "RENDERER": "renderer",
    "UIMODE": "client UI",
    "HDR": "HDR output",
    "GAMEMODE": "GameMode",
    "ARGS": "arguments",
    "GPU": "GPU profile",
    "GLOBAL": "global environment",
    "PROFILE": "renderer settings",
}
LAUNCH_KEYS = ("NAME", "PRELAUNCH", "POSTLAUNCH")

# appid -> (display name, install directory); the directory is "" for a game not installed.
GameMap = dict[str, tuple[str, str]]
MetadataMap = dict[str, AppMeta]


# The config file is parsed line-wise so comments survive a save.
class GamesConf:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lines = []
        self.unreadable = ""
        if path.exists():
            try:
                # An unreadable config must not block the window; the launcher reports the error.
                self.lines = path.read_text(errors="replace").splitlines()
            except OSError as e:
                self.unreadable = e.strerror or str(e)

    def sections(self) -> dict[str, tuple[int, int]]:
        """appid -> (start, end exclusive); the first block wins, as it does in winsteam-game.sh."""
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
                # Later copies of a key are dropped: the reader takes the first.
                if k in seen:
                    continue
                seen.add(k)
                kept.append(f"{k}={vals.get(k, '')}")
                continue
            kept.append(ln)
        body = kept
        # Keys with no line yet go after the last KEY= line; trailing blanks and comments stay put.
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


# Steam's StateFlags bits: 4 is fully installed, 2 is update required.
STATE_FULLY_INSTALLED = 4
STATE_UPDATE_REQUIRED = 2
SORT_LABELS = {
    "alphabetical": "Alphabetical",
    "release-date": "Release date",
    "recently-played": "Recently played",
}


def sort_starts_descending(mode: str) -> bool:
    """Whether a sort order opens with its largest value: the newest date."""
    return mode != "alphabetical"

# Steam's own common/type for apps that are not a game; some tools ship no toolmanifest.vdf.
NON_LAUNCHABLE_TYPES = frozenset({
    "tool", "config", "music", "video", "series", "hardware", "driver",
    "dlc", "beta", "franchise",
})

# Steam's placeholder name in a manifest written before the store metadata arrived.
_PLACEHOLDER_NAME = re.compile(r"^appid_\d+$")


def installed_games(metadata: MetadataMap | None = None) -> GameMap:
    """Everything the manifests say is on disk, named from the appinfo cache."""
    metadata = metadata or {}
    games = {}
    for lib in env.libraries:
        for f in lib.glob("appmanifest_*.acf"):
            appid = manifest_appid(f)
            # One unreadable manifest is one missing game, not an empty library.
            fields = read_manifest(f)
            if fields is None:
                continue
            installdir = fields["installdir"]
            cached = metadata.get(appid)
            if cached is not None and cached.get("type", "") in NON_LAUNCHABLE_TYPES:
                continue
            # Compat tools and runtimes have appmanifests too; toolmanifest.vdf marks them.
            if installdir and (lib / "common" / installdir / "toolmanifest.vdf").is_file():
                continue
            # Shared redistributables ship as an app with an appmanifest but are not launchable.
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
        for root in steam_client_roots():
            appinfo = appinfo_module.load_appinfo(root)
            if not appinfo:
                continue
            # Every type, not just games: the installed scan must recognise a tool to drop it.
            for appid, values in appinfo.metadata(types=()).items():
                current = merged.get(appid)
                if current is None:
                    merged[appid] = values.copy()
                    continue
                if not current.get("release_date") and values.get("release_date"):
                    current["release_date"] = values["release_date"]
                # Depot platforms are the same in every client; take them from whichever has them.
                if "depots" not in current and "depots" in values:
                    current["depots"] = values["depots"]
    except (OSError, ValueError, KeyError):
        pass  # an unreadable or malformed appcache yields no metadata
    return merged


def owned_games(metadata: MetadataMap) -> dict[str, str]:
    """{appid: name} for the whole signed-in library, read from the client's appinfo cache."""
    return {
        appid: values["name"] for appid, values in metadata.items()
        if values.get("name") and values.get("type", "game") == "game"
    }


def all_games(metadata: MetadataMap) -> GameMap:
    """Installed games merged with the rest of the library; installed entries win."""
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
    walker = AppsWalker()
    for line in lines:
        text = line.strip()
        walker.feed(text)
        last_played = re.fullmatch(r'"LastPlayed"\s+"(\d+)"', text)
        if last_played and walker.appid:
            played[walker.appid] = int(last_played.group(1))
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


# What install_state() says of a game's files; overlay-harness.py compares these names too.
READY: Final = "ready"                # Windows Steam can start it
NEEDS_UPDATE: Final = "needs-update"  # installed, without files it can start
MISSING: Final = "missing"            # no library holds it
InstallState = Literal["ready", "needs-update", "missing"]


# Why install_state() says NEEDS_UPDATE; the launcher has one sentence for each.
REASON_LINUX_FILES = "linux-files"   # the tree holds another platform's build
REASON_MAC_FILES = "macos-files"     # ... and the app cache says it is macOS's
REASON_NEW_BUILD = "new-build"       # Steam wants a newer build than is here
REASON_UNFINISHED = "unfinished"     # the install never completed
REASON_NO_FILES = "no-files"         # a manifest, and no depot behind it


# Per reason: what is wrong, and what to let Windows Steam do about it.
UPDATE_CAUSES = {
    REASON_LINUX_FILES: (
        "This game still has its Linux files, so Windows Steam cannot "
        "start it yet.",
        "Open Windows Steam, let it update the game"),
    # Said only where the app cache ties every other installed depot to macOS alone.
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
    """What to say for a game that is installed and cannot start yet."""
    problem, remedy = UPDATE_CAUSES.get(reason, UPDATE_CAUSES[REASON_LINUX_FILES])
    return f"{problem}\n\n{remedy}, {then}."


def installdir_of(appid: str) -> str:
    """The install directory an appid's manifest names, or "" where no library has it."""
    for library in env.libraries:
        fields = read_manifest(library / f"appmanifest_{appid}.acf")
        if fields is not None and fields["installdir"]:
            return fields["installdir"]
    return ""


def start_refusal(appid: str) -> str:
    """Why a start of this game outside the launcher must not go on, or ""."""
    installdir = installdir_of(appid)
    if not installdir:
        return ""
    state, reason = install_verdict(installdir, steam_game_metadata())
    if state != NEEDS_UPDATE:
        return ""
    return update_refusal(reason, "then start the game again")


REFUSED = 5     # the exit code winsteam-game.sh refuses a start with
CHANGED = 3     # the exit code for a session started with other settings, here and in winsteam-game.sh
COMMANDS = ("refusal", "name", "fingerprint", "changed")
# What 'changed' prints for a session whose settings were never written down.
NO_RECORD = "unknown (Steam was started without a record of its settings)"


def game_name(appid: str) -> str:
    """The name Steam has for a game, from its manifest or the app cache; "" when neither has it."""
    metadata = steam_game_metadata()
    name = installed_games(metadata).get(appid, ("", ""))[0]
    if name == appid or _PLACEHOLDER_NAME.match(name):
        name = ""
    meta = metadata.get(appid)
    return name or (meta.get("name", "") if meta else "")


def main(argv: list[str]) -> int:
    """CLI: refusal, name, fingerprint or changed, each for one APPID."""
    if len(argv) != 3 or argv[1] not in COMMANDS or not argv[2].isdigit():
        print("usage: winsteam_games.py " + " | ".join(
            f"{command} APPID" for command in COMMANDS), file=sys.stderr)
        return 2
    if argv[1] == "name":
        name = game_name(argv[2])
        if not name:
            return 1
        print(name)
        return 0
    if argv[1] == "fingerprint":
        print(session_fingerprint(argv[2]))
        return 0
    if argv[1] == "changed":
        changes = session_changes(argv[2])
        if changes == []:
            return 0
        print(", ".join(changes) if changes else NO_RECORD)
        return CHANGED
    text = start_refusal(argv[2])
    if not text:
        return 0
    print(text)
    return REFUSED


def install_state(installdir: str,
                  metadata: MetadataMap | None = None) -> InstallState:
    """'ready' | 'needs-update' | 'missing', derived from what is on disk and never from app ids."""
    return install_verdict(installdir, metadata)[0]


def install_verdict(installdir: str, metadata: MetadataMap | None = None,
                    ) -> tuple[InstallState, str]:
    """(install_state, reason) from one walk of the install tree; reason is a REASON_* or ""."""
    if not installdir:
        return MISSING, ""
    found_install = False
    reason = ""
    for lib in env.libraries:
        d = lib / "common" / installdir
        if d.is_dir():
            found_install = True
            verdict = _manifest_verdict(lib, installdir, metadata)
            if verdict is not None:
                # Steam calls this tree ready; the reason is for a tree that holds nothing to run.
                reason = reason or verdict[1]
                if verdict[0] == NEEDS_UPDATE:
                    continue
            if _tree_has_windows_exe(d):
                return READY, ""
    if not found_install:
        return MISSING, ""
    return NEEDS_UPDATE, reason or REASON_LINUX_FILES


def _manifest_verdict(library: Path, installdir: str,
                      metadata: MetadataMap | None = None,
                      ) -> tuple[InstallState, str] | None:
    """Steam's explicit (state, reason) for one installed tree, or None when it has none."""
    for manifest in library.glob("appmanifest_*.acf"):
        fields = read_manifest(manifest)
        if fields is None or fields["installdir"] != installdir:
            continue
        if not fields["StateFlags"].isdigit():
            return None
        flags = int(fields["StateFlags"])
        if not flags & STATE_FULLY_INSTALLED:
            return NEEDS_UPDATE, REASON_UNFINISHED
        if (flags & STATE_UPDATE_REQUIRED
                and fields["TargetBuildID"] not in ("", "0", fields["buildid"])):
            return NEEDS_UPDATE, REASON_NEW_BUILD
        other = _another_platform_installed(manifest, metadata)
        if other:
            return NEEDS_UPDATE, other
        emptied = REASON_NO_FILES if fields["SizeOnDisk"] == "0" else ""
        return READY, emptied
    return None


def _another_platform_installed(manifest: Path,
                                metadata: MetadataMap | None) -> str:
    """REASON_MAC_FILES or REASON_LINUX_FILES when an installed depot is not Windows's, else ""."""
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


def session_appid() -> str:
    try:
        return (env.state / "session-appid").read_text().strip()
    except OSError:
        return ""


def _session_values(appid: str) -> dict[str, str]:
    """What a client started for this game would carry, read as winsteam-game.sh reads it."""
    section = GamesConf(env.games_conf).get(appid) or {}
    renderer = section.get("RENDERER") or "auto"
    # Left to detection, any saved profile can be the one that applies.
    engines = get_args(Renderer) if renderer == "auto" else (renderer,)
    profiles = {engine: values for engine in engines
                if (values := renderer_config.read_renderer_config(appid, engine))}
    shared = (os.environ.get("WINSTEAM_GLOBAL_ENV")
              or load_config().get("WINSTEAM_GLOBAL_ENV", ""))
    return {
        "ENV": " ".join(section.get("ENV", "").split()),
        "RENDERER": renderer,
        "UIMODE": "bigpicture" if section.get("UIMODE") == "bigpicture" else "desktop",
        "HDR": section.get("HDR", ""),
        "GAMEMODE": "1" if section.get("GAMEMODE") == "1" else "0",
        "ARGS": section.get("ARGS", ""),
        "GPU": section.get("GPU") or "auto",
        "GLOBAL": " ".join(shared.split()),
        "PROFILE": json.dumps(profiles, sort_keys=True),
    }


def session_fingerprint(appid: str) -> str:
    """One line of INPUT:digest words for the settings a client started for this game would carry."""
    return " ".join(
        f"{name}:{hashlib.sha256(value.encode('utf-8', 'surrogateescape')).hexdigest()[:12]}"
        for name, value in _session_values(appid).items())


def session_fingerprint_file() -> Path:
    return env.state / "session-fingerprint"


def session_changes(appid: str) -> list[str] | None:
    """The inputs that differ between this game's settings and the running session's; None with no record."""
    try:
        recorded = dict(word.split(":", 1)
                        for word in session_fingerprint_file().read_text().split())
    except (OSError, ValueError):
        return None
    if not recorded:
        return None
    current = dict(word.split(":", 1)
                   for word in session_fingerprint(appid).split())
    return [label for name, label in SESSION_INPUTS.items()
            if recorded.get(name) != current.get(name)]


_RENDERER_CACHE: dict[str, str] = {}
_GAME_BITNESS_CACHE: dict[str, int | None] = {}


def detect_renderer(appid: str) -> str:
    """The detected engine, NO_WINDOWS_BUILD when no Windows build is on disk, or "" for none."""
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
