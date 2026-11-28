"""Path resolution for the Windows-Steam tooling: the Python half of
winsteam-env.sh.

Import it instead of hardcoding anything:

    from winsteam.env import env
    env.prefix, env.steam_dir, env.tool_dir, ...

Resolution order for every value is the same as the shell version: an existing
environment variable, then ~/.config/winsteam/config, then auto-detection. The
two implementations must agree, so both read the same variable names and the
same config file.
"""
import copy
import os
import re
from collections.abc import Mapping
from pathlib import Path

import winsteam_compat
from winsteam.atomicfile import atomic_write

# Which Steam Linux Runtime a build starts through: the table both halves
# read, and the two lookups winsteam-env.sh spells in sed and awk.
RUNTIME_TABLE_NAME = "steam-runtimes.tsv"
_REQUIRED_TOOL = re.compile(r'"require_tool_appid"\s*"(\d+)"')


def runtime_asked(tool_dir: str | Path) -> str:
    """The app id of the runtime a build names in toolmanifest.vdf, or ""."""
    try:
        text = (Path(tool_dir) / "toolmanifest.vdf").read_text(errors="replace")
    except OSError:
        return ""
    found = _REQUIRED_TOOL.search(text)
    return found.group(1) if found else ""


def runtime_row(asked: str, table: str | Path) -> tuple[str, str, str]:
    """(app id, directory, image index) for the runtime a build asked for.

    The table's first row when the build named none or one that is not
    listed, and three empty strings when there is no table to read.
    """
    first = None
    try:
        lines = Path(table).read_text(errors="replace").splitlines()
    except OSError:
        lines = []
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        fields = (line.split("\t") + ["", ""])[:3]
        if first is None:
            first = fields
        if fields[0] == asked:
            return fields[0], fields[1], fields[2]
    if first is None:
        return "", "", ""
    return first[0], first[1], first[2]


def config_path() -> Path:
    cfg = os.environ.get("WINSTEAM_CONFIG")
    if cfg:
        return Path(cfg)
    base = os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")
    return Path(base) / "winsteam" / "config"


def load_config(path: str | Path | None = None, *,
                only_winsteam: bool = True) -> dict[str, str]:
    """Parse the config file. The one reader every module shares.

    only_winsteam=False also returns keys outside the WINSTEAM_ namespace,
    which the settings backend keeps for hand-edited files.
    """
    out: dict[str, str] = {}
    f = Path(path) if path is not None else config_path()
    try:
        # surrogateescape so a byte the shell half tolerates does not take the
        # python half down and write_config can round-trip it; the BOM would
        # otherwise stay glued to the first key.
        text = f.read_text(encoding="utf-8", errors="surrogateescape")
    except OSError:
        return out
    for line in text.lstrip("\ufeff").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        # Stripped on both sides: "KEY = value" is what a person writes, and
        # an unstripped key matches no lookup while an unstripped value
        # becomes a path that cannot exist.
        k, v = k.strip(), v.strip()
        if only_winsteam and not k.startswith("WINSTEAM_"):
            continue
        out[k] = v
    return out


def read_config() -> dict[str, str]:
    """All settings from the config file, unprefixed hand-edited keys too.

    Retired WINSTEAM_CEF_MODE spellings are normalized here so no reader has
    to know them: "unmanaged" reads as "gpu" and "auto" as "software".
    """
    values = load_config(config_path(), only_winsteam=False)
    mode = values.get("WINSTEAM_CEF_MODE")
    if mode == "unmanaged":
        values["WINSTEAM_CEF_MODE"] = "gpu"
    elif mode == "auto":
        values["WINSTEAM_CEF_MODE"] = "software"
    return values


def _rewrite_config_lines(lines, updates):
    """Replace updated keys in place, appending any the file did not have."""
    seen = set()
    out = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            k = stripped.split("=", 1)[0].strip()
            if k in updates:
                if k in seen:
                    # read_config takes the last assignment, so a duplicate
                    # left behind would win over the value just written.
                    continue
                seen.add(k)
                out.append(f"{k}={updates[k]}")
                continue
        out.append(line)
    for k, v in updates.items():
        if k not in seen:
            out.append(f"{k}={v}")
    return out


def write_config(updates: Mapping[str, str]) -> None:
    """Rewrite only the keys given; every comment and unrelated key survives.

    Raises ValueError for a value the file cannot represent and OSError when
    the existing config cannot be read, rather than writing a config that
    silently loses what was already there.
    """
    for key, value in updates.items():
        if "\n" in str(value) or "\r" in str(value):
            raise ValueError(f"{key} cannot hold a line break")
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        # surrogateescape so unrelated lines survive a round trip byte for
        # byte, whatever encoding they happen to be in.
        lines = path.read_text(errors="surrogateescape").splitlines()
    else:
        lines = ["# winsteam config, written by the settings panel."]
    out = _rewrite_config_lines(lines, updates)
    body = "\n".join(out).rstrip("\n") + "\n"
    atomic_write(path, body.encode("utf-8", "surrogateescape"))
    # The refresh has one owner: whoever changed the config reloads the
    # singleton here, so no caller re-constructs it.
    env.reload()


# Candidate Steam installations, in the order used to break ties. Flatpak
# first only because something has to be first; it is not a preference.
STEAM_ROOT_CANDIDATES = (
    ".var/app/com.valvesoftware.Steam/.local/share/Steam",
    ".var/app/com.valvesoftware.Steam/data/Steam",
    ".local/share/Steam",
    ".steam/steam",
)


def _pick_steam_root(home: Path) -> str | None:
    """Which Steam installation to use, chosen by installed-game count.

    Preferring Flatpak outright would be wrong for anyone whose Flatpak Steam
    is a leftover. Game count is used rather than most-recently-used because
    the latter would flip the whole configuration the first time the other
    client was opened. Must stay equivalent to the same selection in
    winsteam-env.sh.
    """
    best, best_n = None, -1
    for rel in STEAM_ROOT_CANDIDATES:
        c = home / rel
        if not (c / "steamapps").is_dir():
            continue
        try:
            n = len(list((c / "steamapps").glob("*.acf")))
        except OSError:
            n = 0
        if n > best_n:
            best, best_n = str(c), n
    return best


def steam_dir_of(prefix_root: Path) -> Path:
    """Where the Windows Steam client lives in the prefix rooted at
    PREFIX_ROOT."""
    return Path(prefix_root) / "pfx" / "drive_c" / "Program Files (x86)" / "Steam"


def steam_client_in(steam_dir: Path) -> bool:
    """True when a Windows Steam client is a file in STEAM_DIR; False when
    it is not, or the folder cannot be read."""
    try:
        # SteamSetup.exe writes "Steam.exe"; other routes produce "steam.exe".
        # Wine is case-insensitive, Linux is not, and checking one spelling
        # reports a working install as missing.
        return any((Path(steam_dir) / n).is_file()
                   for n in ("steam.exe", "Steam.exe"))
    except OSError:
        return False


class Env:
    """The detected installation. Resolved lazily on first attribute access,
    so importing this module costs no filesystem work. env.reload() forgets
    everything and the next access re-resolves, which is the reload protocol
    the settings surfaces use."""

    # Resolved by _resolve() on first access. Declared so the 28 importers see
    # the shape, in particular that steam_root can be absent.
    cfg: dict[str, str]
    home: Path
    state: Path
    log_dir: Path
    cache: Path
    steam_root: Path | None
    flatpak_app: str
    flatpak: bool
    compat_dir: Path | None
    runtime_dir: Path | None
    library_runtime_dir: Path | None
    tools_library_dir: Path | None
    gpu_tool: str
    linux_mapping_tool: str
    runtime_asked: str
    runtime_appid: str
    runtime_name: str
    runtime_source: str
    tool: str
    tool_dir: Path | None
    appid: str
    prefix_root: Path
    extra_libraries: list[Path]
    repo: str
    self_repo: str
    compat_index_url: str
    prefix: Path
    steam_dir: Path

    def __init__(self) -> None:
        self._reset()

    def _reset(self) -> None:
        self.__dict__.clear()
        self.__dict__["_resolved"] = False

    def reload(self) -> None:
        """Forget the resolved environment; the next access re-resolves."""
        self._reset()

    def __getattr__(self, name):
        if self.__dict__.get("_resolved") or name.startswith("__"):
            raise AttributeError(name)
        self._resolve()
        return object.__getattribute__(self, name)

    def _resolve(self) -> None:
        self.__dict__["_resolved"] = True
        # Kept: the live properties below have to consult the same file the
        # frozen values came from, or the two halves disagree.
        self.cfg = cfg = load_config()
        # Set by proposed() only: a choice not saved yet outranks both.
        overrides = self.__dict__.get("_overrides") or {}

        def get(name, default=None):
            # environment beats config beats default, matching winsteam-env.sh
            return (overrides.get(name) or os.environ.get(name)
                    or cfg.get(name) or default)

        home = Path.home()
        # Where the tooling lives: this file's own directory unless told
        # otherwise, so the tree can be relocated without edits.
        # This file lives in the winsteam/ package one level below the tree.
        self.home = Path(get(
            "WINSTEAM_HOME", str(Path(__file__).resolve().parent.parent)))

        state = get("WINSTEAM_STATE") or str(
            Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state") / "winsteam")
        self.state = Path(state)
        self.log_dir = Path(get("WINSTEAM_LOG_DIR", str(self.state / "logs")))
        self.cache = Path(get("WINSTEAM_CACHE") or str(
            Path(os.environ.get("XDG_CACHE_HOME") or home / ".cache") / "winsteam"))

        root = get("WINSTEAM_STEAM_ROOT") or _pick_steam_root(home)
        self.steam_root = Path(root) if root else None

        self.flatpak_app = get("WINSTEAM_FLATPAK_APP", "com.valvesoftware.Steam")
        fp = get("WINSTEAM_FLATPAK")
        if fp is None:
            # Same rule as winsteam-env.sh: any path inside a Flatpak's
            # per-app data directory is a sandboxed install.
            fp = "1" if self.steam_root and "/.var/app/" in str(self.steam_root) else "0"
        self.flatpak = fp == "1"

        # None without a setting or a Steam root: an empty Path would be the
        # working directory, and a Proton build there would be taken for ours.
        named_compat = get("WINSTEAM_COMPAT_DIR")
        self.compat_dir = (Path(named_compat) if named_compat
                           else self.steam_root / "compatibilitytools.d"
                           if self.steam_root else None)

        # Compat tool: named, or the most recent thing that looks like one.
        tool = get("WINSTEAM_TOOL")
        if not tool and self.compat_dir is not None and self.compat_dir.is_dir():
            try:
                cands = [d for d in self.compat_dir.iterdir()
                         if (d / "proton").is_file()]
                cands.sort(key=lambda d: d.stat().st_mtime, reverse=True)
            except OSError:
                cands = []
            # A patched build first: a stock proton starts but cannot run the
            # Windows client, so choosing one silently produces a broken setup.
            # Keyed on the marker patches/10-proton-native-steam.sh leaves,
            # not on the PROTON_NATIVE_STEAM string, which stock proton-salkim
            # and proton-cachyos contain too.
            def patched(d):
                try:
                    return bool(winsteam_compat.PROTON_MARKER.search(
                        (d / "proton").read_text(errors="replace")))
                except OSError:
                    return False
            tool = next((d.name for d in cands if patched(d)),
                        cands[0].name if cands else "")
        self.tool = tool or ""
        # None without a build: the compat folder itself is not one, and
        # readers take None for "no build configured".
        self.tool_dir = (self.compat_dir / self.tool
                         if self.compat_dir is not None and self.tool else None)

        # The Steam Linux Runtime Proton starts through. WinSteam keeps its
        # own copy outside steamapps/ (winsteam-runtime.sh says why) and falls
        # back to the library's only until that copy exists. Which runtime
        # that is comes from the configured build, as in winsteam-env.sh.
        self.runtime_asked = runtime_asked(self.tool_dir) if self.tool_dir else ""
        (self.runtime_appid, self.runtime_name,
         self.runtime_source) = runtime_row(
            self.runtime_asked,
            get("WINSTEAM_RUNTIME_TABLE",
                str(self.home / "patches" / RUNTIME_TABLE_NAME)))
        # Where Linux Steam's tools are kept out of the Windows client's
        # sight (winsteam/tools_library.py), as winsteam-env.sh has it:
        # "auto" is beside the Steam folder, "off" is nowhere.
        asked = get("WINSTEAM_TOOLS_LIBRARY", "auto")
        if asked == "auto":
            self.tools_library_dir = (
                self.steam_root.parent / "SteamLinuxTools"
                if self.steam_root else None)
        elif asked == "off":
            self.tools_library_dir = None
        else:
            self.tools_library_dir = Path(asked)
        self.library_runtime_dir = (
            self.steam_root / "steamapps" / "common" / self.runtime_name
            if self.steam_root else None)
        if self.tools_library_dir and (self.library_runtime_dir is None
                                       or not self.library_runtime_dir.is_dir()):
            moved = (self.tools_library_dir / "steamapps" / "common"
                     / self.runtime_name)
            if moved.is_dir():
                self.library_runtime_dir = moved
        # A directory winsteam-env.sh worked out in a parent process is not
        # a choice of the user's: it is worked out again for this build.
        named = get("WINSTEAM_RUNTIME_DIR")
        if named and named == os.environ.get("WINSTEAM_RUNTIME_DIR_AUTO"):
            named = None
        self.runtime_dir = (Path(named) if named
                            else self.steam_root / "winsteam-runtime" / self.runtime_name
                            if self.steam_root else None)

        # External helpers the launch runs: a GPU profile script, and the
        # tool a Linux client mapping names (winsteam/linux_mapping.py).
        self.gpu_tool = get("WINSTEAM_GPU_TOOL", "")
        self.linux_mapping_tool = get("WINSTEAM_LINUX_MAPPING_TOOL", "")

        # The prefix directory name must contain digits or protonfixes raises
        # IndexError parsing an app id out of the path.
        self.appid = get("WINSTEAM_APPID", "9999998")
        self.prefix_root = Path(get("WINSTEAM_PREFIX_ROOT",
                                    str(self.state / f"prefix-{self.appid}")))
        self._derive_prefix()

        # Extra library folders the user mounted, colon separated like PATH.
        raw = get("WINSTEAM_LIBRARIES", "") or ""
        self.extra_libraries = [
            Path(x.strip()) for x in raw.split(":") if x.strip()
        ]

        self.repo = get("WINSTEAM_REPO", "nanomatters/proton-salkim")
        # WinSteam's own repository, and where a newer list of measured
        # builds is read from. The same defaults as winsteam-env.sh; "off"
        # (anything that is not an address) means it is never fetched.
        self.self_repo = get("WINSTEAM_SELF_REPO", "anishgoyal1108/winsteam")
        github = get("WINSTEAM_GITHUB", "https://github.com")
        self.compat_index_url = get("WINSTEAM_COMPAT_INDEX_URL") or (
            f"{github}/{self.self_repo}/raw/HEAD/patches/compat-index.json")

    def _derive_prefix(self) -> None:
        """Everything that follows from where the prefix root is."""
        self.prefix = self.prefix_root / "pfx"
        self.steam_dir = steam_dir_of(self.prefix_root)

    def proposed(self, prefix_root: str | Path | None = None,
                 extra_libraries: list[str | Path] | None = None,
                 steam_root: str | Path | None = None) -> "Env":
        """A copy of this environment with somewhere else chosen.

        For asking questions about a configuration that has not been saved
        yet. Assigning to prefix_root on the live environment instead leaves
        prefix, steam_dir and libraries pointing at the old location, and the
        change outlives whatever made it: a cancelled dialog would leave the
        rest of the process reconfigured.

        Another steam_root is resolved afresh, since the compatibility tools,
        the runtime and the backend follow from it; a WINSTEAM_COMPAT_DIR of
        the user's stays as it is, as in winsteam-setup.sh.
        """
        if not self.__dict__.get("_resolved"):
            self._resolve()
        if steam_root is not None and Path(steam_root) != self.steam_root:
            other = Env()
            other.__dict__["_overrides"] = {"WINSTEAM_STEAM_ROOT": str(steam_root)}
            other._resolve()
        else:
            other = copy.copy(self)
        if prefix_root is not None:
            other.prefix_root = Path(prefix_root)
        if extra_libraries is not None:
            other.extra_libraries = [Path(p) for p in extra_libraries]
        other._derive_prefix()
        return other

    # ---- convenience ------------------------------------------------------
    @property
    def library_roots(self) -> list[Path]:
        """Host paths of every Steam library, the detected install first."""
        out = []
        if self.steam_root:
            out.append(self.steam_root)
        for p in self.extra_libraries:
            # The Linux-only tools library is never the Windows client's.
            if p not in out and not (p / ".winsteam-linux-tools").exists():
                out.append(p)
        return out

    @property
    def libraries(self) -> list[Path]:
        """Every steamapps directory the Windows client can see: each mounted
        library plus the prefix's own. A game may exist in more than one."""
        out = [r / "steamapps" for r in self.library_roots]
        out.append(self.steam_dir / "steamapps")
        return out

    @property
    def games_conf(self) -> Path:
        """Where the per-game settings live.

        Not beside the code: an installed copy lives under a read-only prefix,
        so writing there fails. A file already sitting next to the scripts is
        still honoured, which keeps a working copy run from a checkout intact.
        """
        explicit = (os.environ.get("WINSTEAM_GAMES_CONF")
                    or self.cfg.get("WINSTEAM_GAMES_CONF", ""))
        if explicit:
            return Path(explicit)
        xdg = Path(os.environ.get("XDG_CONFIG_HOME") or
                   Path.home() / ".config") / "winsteam" / "games.conf"
        legacy = self.home / "winsteam-games.conf"
        if not xdg.exists() and legacy.exists():
            return legacy
        return xdg

    def installed_tag(self) -> str:
        """Tag of the installed compat tool, from <dist>/version; "" when
        there is none."""
        return winsteam_compat.build_tag(self.tool_dir) if self.tool_dir else ""

    @staticmethod
    def runtime_healthy(directory: str | Path) -> bool:
        """A runtime that can actually start something.

        The same three things winsteam_runtime_healthy checks in the shell
        half: the entry point, the launcher it execs, and a platform image
        (its file manifest plus a non-empty content store). A directory the
        Windows client emptied still exists and still holds subdirectories.
        """
        root = Path(directory)
        try:
            if not (root / "_v2-entry-point").is_file():
                return False
            wrap = root / "pressure-vessel" / "bin" / "pressure-vessel-wrap"
            if not (wrap.is_file() and os.access(wrap, os.X_OK)):
                return False
            for platform in root.glob("*_platform_*"):
                if not (platform / "usr-mtree.txt.gz").is_file():
                    continue
                files = platform / "files"
                if files.is_dir() and next(files.iterdir(), None) is not None:
                    return True
            return False
        except OSError:
            return False

    def active_runtime_dir(self) -> Path | None:
        """The runtime a launch goes through: WinSteam's own when it works,
        the library's otherwise; None without a Steam root or a named
        runtime. Decided at call time, like the shell half."""
        if self.runtime_dir is not None and self.runtime_healthy(self.runtime_dir):
            return self.runtime_dir
        return self.library_runtime_dir

    def dump(self) -> None:
        for k in ("home", "state", "log_dir", "cache", "steam_root", "flatpak",
                  "compat_dir", "runtime_dir", "tool", "tool_dir", "appid",
                  "prefix", "repo",
                  "extra_libraries"):
            print(f"  {k:<12} {getattr(self, k)}")


env = Env()


PROC = Path("/proc")

# comm is truncated to 15 characters by the kernel; "steam.exe" fits whole.
_STEAM_CLIENT_COMM = "steam.exe"


def _prefix_process_running(comm: str | None = None) -> bool:
    """Whether a process of ours whose environment names WinSteam's own
    prefix is up; with COMM, only a process of that name counts.

    Scoped to env.prefix on purpose: a Steam client running in a different wine
    prefix -- a plain ~/.wine install, another tool's prefix -- is not WinSteam's
    and must not be mistaken for it. Matching only the process name (as a bare
    `pgrep steam.exe` does) would report any such client as ours and then
    refuse to launch the client or a game, with no way out of the UI.

    Raises OSError when PROC cannot be listed; each caller decides what that
    means.
    """
    root = str(env.prefix_root).rstrip("/")
    prefix = str(env.prefix).rstrip("/")
    markers = {
        f"WINEPREFIX={prefix}".encode(),
        f"WINEPREFIX={prefix}/".encode(),
        f"STEAM_COMPAT_DATA_PATH={root}".encode(),
        f"STEAM_COMPAT_DATA_PATH={root}/".encode(),
    }
    uid = os.getuid()
    with os.scandir(PROC) as entries:
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                if entry.stat(follow_symlinks=False).st_uid != uid:
                    continue
                if comm is not None and \
                        (Path(entry.path) / "comm").read_text().strip() != comm:
                    continue
                environ = (Path(entry.path) / "environ").read_bytes()
            except OSError:
                continue  # the process exited, or is not ours to read
            if markers.intersection(environ.split(b"\0")):
                return True
    return False


def steam_client_running() -> bool:
    """Whether WinSteam's own Windows Steam client is running.

    True when the probe cannot run: refusing to write is recoverable, while
    rewriting a config under a live client is not.
    """
    try:
        return _prefix_process_running(_STEAM_CLIENT_COMM)
    except OSError:
        return True


def winsteam_session_running() -> bool:
    """Whether any process at all runs in WinSteam's prefix: the client, a
    game, or a helper left behind.

    An unlistable PROC raises instead of answering. True would offer Force
    Kill for nothing, and the exception already stops a reset.
    """
    return _prefix_process_running()


def assign_drive_letters(
    paths: list[str | Path],
    prefix_root: str | Path | None = None,
) -> list[tuple[str, str]]:
    """[(path, letter)] for library folders, matching what setup.sh mounts.

    Shared deliberately. The wizard and the Settings window both show the user
    which drive a library will appear as, and the two must agree with each
    other and with the drives setup.sh creates.

    Two rules, both taken from the install:

      * the drive points at the library's PARENT, so a library at
        <parent>/Steam shows up as D:\\Steam, and several libraries sitting side
        by side on one disk share a single letter
      * a folder already mounted keeps the letter it has, so re-running does not
        move drives underneath a game's stored paths
    """
    root = Path(prefix_root) if prefix_root else env.prefix_root
    dos = Path(root) / "pfx" / "dosdevices"
    existing = {}
    taken = {"c", "z"}
    try:
        for link in sorted(dos.glob("?:")):
            letter = link.name[0].lower()
            taken.add(letter)
            try:
                existing[str(link.resolve())] = letter
            except OSError:
                continue  # a broken drive link maps to no real target
    except OSError:
        pass  # no readable dosdevices means no existing mappings

    out = []
    # s: and t: are left out on purpose. Proton owns them: setup_dir_drive()
    # recreates s: for PROTON_SET_GAME_DRIVE and t: for PROTON_SET_STEAM_DRIVE
    # on every launch, and deletes whichever one its compat config does not
    # ask for. A library mounted on either letter would be repointed at the
    # game's own directory, or removed outright, between one launch and the
    # next.
    pool = [c for c in "defghijklmnopqruvwxy" if c not in taken]
    for path in paths:
        parent = str(Path(path).parent)
        assigned = existing.get(parent)
        if assigned is None:
            assigned = pool.pop(0) if pool else "?"
            taken.add(assigned)
            existing[parent] = assigned
        out.append((str(path), assigned))
    return out


def windows_path_for(path: str | Path, letter: str) -> str:
    """How a library folder is addressed inside the prefix."""
    return f"{letter.upper()}:\\{Path(path).name}"


def library_folder_of(picked: str | Path) -> Path | None:
    """The library folder a pick stands for, or None when it is not one.

    A library folder is one with steamapps in it. A pick of the steamapps
    folder itself, the obvious mistake, stands for the folder above it.
    """
    folder = Path(picked)
    if folder.name == "steamapps":
        folder = folder.parent
    return folder if (folder / "steamapps").is_dir() else None


def prefix_root_of(p: Path) -> Path | None:
    """The prefix root implied by a pick at any of the three accepted levels."""
    if (p / "pfx" / "drive_c").is_dir():
        return p
    if p.name == "pfx" and (p / "drive_c").is_dir():
        return p.parent
    # Walk up from a deeper pick until the pfx/drive_c pair appears.
    for anc in p.parents:
        if anc.name == "pfx" and (anc / "drive_c").is_dir():
            return anc.parent
    return None


def pending_prefix_root(text: str, saved: Path) -> Path | str:
    """The prefix drive letters are predicted against, from the text typed
    for it: the saved prefix when the text is blank, else the prefix root the
    typed folder names, else the text as typed.

    Letters come from <prefix>/pfx/dosdevices, so a different prefix means
    different mappings. A half-typed path is normal while typing; its missing
    dosdevices reads as "nothing mounted yet", which is the right prediction
    for a prefix that does not exist.
    """
    text = text.strip()
    if not text:
        return saved
    try:
        picked = Path(text).expanduser().resolve()
        root = prefix_root_of(picked) if picked.is_dir() else None
    except (OSError, RuntimeError, ValueError):
        root = None  # an unreadable or malformed path predicts as typed
    return root or text


if __name__ == "__main__":
    # Diagnostic dump, not a supported command.
    env.dump()
    print(f"  {'installed':<12} {env.installed_tag()}")
