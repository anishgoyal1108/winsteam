#!/usr/bin/env python3
"""winsteam-launcher.py -- per-game config editor and launcher for Windows Steam.

A GUI front end for `winsteam-games.conf` + `winsteam-game.sh`. It exists
because Windows Steam has no `%command%` and no per-game environment field, so
a game's environment has to be set BEFORE the client starts -- which makes
"edit the settings, then launch" a single operation rather than two.

What it handles that a text editor does not:

  * session scoping -- one Steam session carries one game's environment; the
    launcher shows which game the running session belongs to and offers to
    restart when it is the wrong one
  * the awkward cases: the Linux-client session conflict, games with no
    Windows executable, and HDR outputs that are not currently connected

Comments in winsteam-games.conf are preserved on save -- the file is edited
line-wise, not regenerated.
"""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from PyQt6.QtCore import Qt, QProcess, QSize, QTimer
from PyQt6.QtGui import QBrush, QColor, QFont, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout,
    QDialog, QFrame, QLabel, QLineEdit, QListWidget, QMenu,
    QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit, QPushButton,
    QScrollArea, QSizePolicy, QSplitter, QStackedWidget, QTabWidget,
    QVBoxLayout, QWidget,
)

from winsteam_env import env
from winsteam_files import open_directory
import winsteam_flatpak
from winsteam_icons import (
    icon_label, set_themed_icon, set_themed_pixmap, set_themed_svg, svg_icon,
    system_icon, themed_svg_icon,
)
from winsteam_logs import (LogViewer, OutputDialog, Runner,
                           failure_message)
from winsteam_theme import apply_app_theme, color, set_tone
from winsteam_env_validation import (
    CONFLICT as ENV_CONFLICT,
    FALSE_VALUES as ENV_FALSE_VALUES,
    effective_env_values,
    parse_environment,
    serialize_env_entries,
    validate_environment,
)
import winsteam_display as display
from winsteam_settings import (
    SettingsDialog, SetupWizard, normalize_prefix_root, prefix_registered,
    read_config, register_prefix, write_config,
)
from winsteam_renderer_ui import (
    RendererContext,
    RendererCompatibilityPanel,
    RendererWarningsPanel,
)
from winsteam_renderer_options import RENDERER_LABELS
from winsteam_game_env_ui import GameEnvironmentPanel
from winsteam_ui import (
    EnvironmentWarningsPanel,
    confirm_close_with_running_steam,
    confirm_environment_issues,
    confirm_gpu_alignment,
    confirm_renderer_issues,
)

# The art module locates Steam's own image caches from these.
os.environ.setdefault("WINSTEAM_PREFIX", str(env.prefix))
if env.steam_root:
    os.environ.setdefault("WINSTEAM_STEAM_ROOT", str(env.steam_root))

DIR = env.home
CONF = env.conf
GAME_SH = DIR / "winsteam-game.sh"
STOP_SCRIPT = DIR / "winsteam-stop.sh"
STEAM = env.steam_root
STEAMAPPS = STEAM / "steamapps"
STATE = env.state / "session-appid"

KEYS = ("NAME", "RENDERER", "UIMODE", "ENV", "HDR", "GAMEMODE", "ARGS", "GPU",
        "PRELAUNCH", "POSTLAUNCH")



# --------------------------------------------------------------------------
# config file: parsed line-wise so comments survive a save
# --------------------------------------------------------------------------
class Conf:
    def __init__(self, path):
        self.path = path
        self.lines = []
        self.unreadable = ""
        if path.exists():
            try:
                # errors="replace" for the same reason save() reports rather
                # than raises: an unreadable config must not stop the window
                # from opening, or there is no way to fix it from the UI.
                self.lines = path.read_text(errors="replace").splitlines()
            except OSError as e:
                self.unreadable = e.strerror or str(e)

    def sections(self):
        """appid -> (start_index, end_index_exclusive)

        The first block wins when an appid appears twice, which is the one
        winsteam-game.sh reads. Taking the last meant the window edited one
        block and the launch script obeyed another.
        """
        out, cur, start = {}, None, None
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

    def get(self, appid):
        sec = self.sections().get(appid)
        if not sec:
            return None
        vals = {}
        for ln in self.lines[sec[0] + 1:sec[1]]:
            m = re.match(r"^([A-Z]+)=(.*)$", ln)
            if m and m.group(1) in KEYS:
                vals.setdefault(m.group(1), m.group(2))
        return vals

    def put(self, appid, vals):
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
        """Write the file back. Returns True on success.

        The return value matters: the caller reports failure when this is
        falsey, and with no return statement it was None on every successful
        write, so saving always claimed to have failed.
        """
        try:
            backup = self.path.with_suffix(self.path.suffix + ".bak")
            if self.path.exists():
                shutil.copy2(self.path, backup)
            self.path.write_text("\n".join(self.lines).rstrip("\n") + "\n")
            return True
        except OSError:
            return False


# --------------------------------------------------------------------------
# environment probes
# --------------------------------------------------------------------------
# Both libraries the Windows client sees: the adopted D:\Steam (the Flatpak
# tree) and the prefix's own C:\Program Files (x86)\Steam. A game can be present
# in either or both -- Undertale, for one, is a Linux-native ELF build in the
# adopted library and a separate Windows build inside the prefix.
LIBRARIES = env.libraries


# Steam's StateFlags bitfield. 4 is "fully installed"; 2 adds "update
# required". Anything without 4 has not finished downloading.
STATE_FULLY_INSTALLED = 4
STATE_UPDATE_REQUIRED = 2
SORT_LABELS = {
    "alphabetical": "Alphabetical",
    "release-date": "Release date",
    "recently-played": "Recently played",
}


def installed_games():
    games = {}
    for lib in LIBRARIES:
        for f in lib.glob("appmanifest_*.acf"):
            appid = f.name[len("appmanifest_"):-len(".acf")]
            try:
                txt = f.read_text(errors="replace")
            except OSError:
                # One unreadable manifest is one missing game, not an empty
                # library.
                continue
            n = re.search(r'"name"\s+"(.*)"', txt)
            d = re.search(r'"installdir"\s+"(.*)"', txt)
            installdir = d.group(1) if d else ""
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
            games[appid] = (n.group(1) if n else appid, installdir)
    return games


def steam_client_roots():
    """Steam installations that can contribute local library metadata."""
    roots = [env.steam_dir]
    if env.steam_root:
        roots.append(env.steam_root)
    return tuple(dict.fromkeys(roots))


def steam_game_metadata():
    """Cached names and release dates from every available Steam client."""
    merged = {}
    try:
        from winsteam_appinfo import load_appinfo
        for root in steam_client_roots():
            appinfo = load_appinfo(root)
            if not appinfo:
                continue
            for appid, values in appinfo.metadata().items():
                current = merged.get(appid)
                if current is None:
                    merged[appid] = dict(values)
                elif not current.get("release_date") and values.get("release_date"):
                    current["release_date"] = values["release_date"]
    except Exception:
        pass
    return merged


def owned_games(metadata=None):
    """{appid: name} for the whole signed-in library, installed or not.

    Read from the Steam client's own appcache/appinfo.vdf, which it maintains
    for every app the account owns. Nothing is fetched and no API key is
    involved. Returns {} when the cache cannot be read, in which case the
    caller still has the installed games from the manifests.
    """
    metadata = steam_game_metadata() if metadata is None else metadata
    return {
        appid: values["name"] for appid, values in metadata.items()
        if values.get("name")
    }


def all_games(metadata=None):
    """Installed games merged with the rest of the library.

    Installed entries win: their manifest carries the install directory, which
    is what every state check needs. Owned-but-not-installed entries come in
    with an empty directory and resolve to the 'missing' state.
    """
    games = installed_games()
    for appid, name in owned_games(metadata).items():
        if appid not in games:
            games[appid] = (name, "")
    return games


def _localconfig_last_played(path):
    """Read app timestamps from Steam's text VDF without changing it."""
    played = {}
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


def steam_last_played():
    """Newest local LastPlayed timestamp for each app across Steam clients."""
    played = {}
    for root in steam_client_roots():
        for path in root.glob("userdata/*/config/localconfig.vdf"):
            for appid, timestamp in _localconfig_last_played(path).items():
                played[appid] = max(timestamp, played.get(appid, 0))
    return played


def sorted_game_items(
    games,
    mode="alphabetical",
    descending=False,
    metadata=None,
    last_played=None,
):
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


def install_state(installdir):
    """'ready' | 'needs-update' | 'missing'.

    The interesting case is 'needs-update'. This library was adopted from a
    Linux Steam install, so a game installed there holds Linux binaries and no
    Windows ones. Steam handles that by offering an update that fetches the
    Windows build, and the game cannot start here until that finishes.

    Derived entirely from what is on disk, never from a list of app ids: the
    same game flips to 'ready' the moment its update lands, and a title that
    was never installed on Linux is 'ready' from the start.
    """
    if not installdir:
        return "missing"
    found_install = False
    for lib in LIBRARIES:
        d = lib / "common" / installdir
        if d.is_dir():
            found_install = True
            manifest_state = _manifest_install_state(lib, installdir)
            if manifest_state == "needs-update":
                continue
            if _tree_has_windows_exe(d):
                return "ready"
    return "needs-update" if found_install else "missing"


def _manifest_install_state(library, installdir):
    """Return Steam's explicit state for one installed tree when available."""
    for manifest in library.glob("appmanifest_*.acf"):
        try:
            text = manifest.read_text(errors="replace")
        except OSError:
            continue
        directory = re.search(r'"installdir"\s+"(.*)"', text)
        if not directory or directory.group(1) != installdir:
            continue
        state = re.search(r'"StateFlags"\s+"(\d+)"', text)
        if not state:
            return None
        flags = int(state.group(1))
        if (not flags & STATE_FULLY_INSTALLED
                or flags & STATE_UPDATE_REQUIRED):
            return "needs-update"
        return "ready"
    return None


def has_windows_exe(installdir):
    """True if ANY library holds a tree for this game containing an .exe.

    Some installs are Linux-native ELF builds with no Windows executable, so
    Windows Steam cannot run them from the adopted depot.
    Rather than hardcoding app IDs, this checks the actual trees -- and it has to
    check both libraries, because a game can be native in one and Windows in the
    other.
    """
    roots = [lib / "common" / installdir for lib in LIBRARIES]
    roots = [r for r in roots if r.is_dir()]
    if not roots:
        return True  # unknown -- do not cry wolf
    return any(_tree_has_windows_exe(root) for root in roots)


def game_install_root(installdir):
    """Return the installed tree WinSteam will use for per-game files."""
    roots = [lib / "common" / installdir for lib in LIBRARIES]
    existing = [root for root in roots if root.is_dir()]
    return next(
        (root for root in existing if _tree_has_windows_exe(root)),
        existing[0] if existing else None,
    )


def _tree_has_windows_exe(root):
    base = str(root).count(os.sep)
    for cur, dirs, files in os.walk(root):
        if any(filename.lower().endswith(".exe") for filename in files):
            return True
        if cur.count(os.sep) - base > 3:
            dirs[:] = []
    return False



def linux_steam_running():
    return subprocess.run(["pgrep", "-x", "steam"], capture_output=True).returncode == 0


def winsteam_running():
    return subprocess.run(["pgrep", "-x", "steam.exe"], capture_output=True).returncode == 0


def winsteam_session_running():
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
                continue
            if markers.intersection(environ.split(b"\0")):
                return True
    return False


def session_appid():
    try:
        return STATE.read_text().strip()
    except OSError:
        return ""


_RENDERER_CACHE = {}
_GAME_BITNESS_CACHE = {}


def detect_renderer(appid):
    """What winsteam-renderer.py thinks this game renders with, or "".

    Same detector the launch path uses (PE import tables, Source 2 rendersystem
    modules), so what the UI shows is what would actually be chosen -- a second
    heuristic here would be a second thing to keep in sync.
    """
    if appid in _RENDERER_CACHE:
        return _RENDERER_CACHE[appid]
    eng = ""
    try:
        r = subprocess.run(
            ["python3", str(env.home / "winsteam-renderer.py"), "detect", appid],
            capture_output=True, text=True, timeout=30)
        first = (r.stdout or "").strip().splitlines()
        if first and first[0].strip() not in ("unknown", ""):
            eng = first[0].strip()
    except Exception:
        pass
    _RENDERER_CACHE[appid] = eng
    return eng


def detect_game_bitness(appid):
    """Return the detected game executable's PE bitness, or None."""
    if appid in _GAME_BITNESS_CACHE:
        return _GAME_BITNESS_CACHE[appid]
    bits = None
    try:
        result = subprocess.run(
            ["python3", str(env.home / "winsteam-renderer.py"), "bitness", appid],
            capture_output=True, text=True, timeout=30,
        )
        value = (result.stdout or "").strip().splitlines()
        if value and value[0] in {"32", "64"}:
            bits = int(value[0])
    except Exception:
        pass
    _GAME_BITNESS_CACHE[appid] = bits
    return bits


# --------------------------------------------------------------------------
# look and feel
# --------------------------------------------------------------------------
# Engine names as a player would recognise them. The label is the API and
# nothing else -- what it implies belongs in the note underneath, not in a
# dropdown entry people have to read twice.
# No "auto" or "default" entry. Detection selects the matching real renderer,
# and the note below the list explains when the user has changed it.
RENDERERS = [
    ("d7vk", RENDERER_LABELS["d7vk"],
     "Legacy Direct3D through D7VK. If a game fails here, try dxwrapper."),
    ("dxwrapper", RENDERER_LABELS["dxwrapper"],
     "Converts DirectDraw and legacy Direct3D to Direct3D 9, then uses DXVK."),
    ("d3d8", RENDERER_LABELS["d3d8"],
     "DXVK's Direct3D 8 frontend with its Direct3D 9 backend."),
    ("d3d9", RENDERER_LABELS["d3d9"],
     "Typically older or 32-bit titles."),
    ("opengl", RENDERER_LABELS["opengl"],
     "Typically Unity, Source 1, or titles with Linux-native roots."),
    ("dxvk", RENDERER_LABELS["dxvk"],
     "The most common choice for modern titles."),
    ("vkd3d", RENDERER_LABELS["vkd3d"],
     "Recent titles that ship a DirectX 12 renderer."),
    ("vulkan", RENDERER_LABELS["vulkan"],
     "Titles that render with Vulkan directly, such as id Tech games."),
]
RENDERER_LABEL = {k: v for k, v, _ in RENDERERS}


def renderer_overrides_detection(detected: str, selected: str) -> bool:
    """Return whether a renderer is a meaningful detection override."""
    if not detected or not selected or selected == detected:
        return False
    return not {detected, selected} <= {"d7vk", "dxwrapper"}


def steam_icon():
    """The Steam logo, looked up the way any desktop app finds an icon.

    Theme lookup first, then the standard XDG icon directories -- derived from
    the environment, never a fixed path, so this works on a machine where Steam
    is a Flatpak, a native package, or absent. Returns None when nothing is
    installed and the caller falls back to text.
    """
    for name in ("steam", "com.valvesoftware.Steam", "steam_icon"):
        ic = QIcon.fromTheme(name)
        if not ic.isNull():
            return ic
    roots = []
    xdg = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    home_share = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    roots.append(Path(home_share))
    roots += [Path(d) for d in xdg.split(":") if d]
    if env.steam_root:
        roots.append(Path(env.steam_root))
    for r in roots:
        for pat in ("icons/hicolor/*/apps/steam.*",
                    "icons/hicolor/*/apps/com.valvesoftware.Steam.*",
                    "public/steam_icon.*"):
            try:
                for hit in sorted(r.glob(pat)):
                    if hit.is_file():
                        ic = QIcon(str(hit))
                        if not ic.isNull():
                            return ic
            except OSError:
                continue
    return None


def art_icon(appid, w=88, h=41, dim=False, warning=False):
    """List thumbnail, or None. Read straight from the Steam client's own
    image cache on disk, so it is instant and works offline."""
    try:
        from winsteam_art import art_path
        p = art_path(appid, "header")
        if not p:
            return None
        pm = QPixmap(str(p))
        if pm.isNull():
            return None
        pm = pm.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatio,
                       Qt.TransformationMode.SmoothTransformation)
        if dim:
            # Darken and fade rather than grey out: keeps the art recognisable
            # while making "not runnable yet" obvious at a glance.
            faded = QPixmap(pm.size())
            faded.fill(Qt.GlobalColor.transparent)
            pt = QPainter(faded)
            pt.setOpacity(0.35)
            pt.drawPixmap(0, 0, pm)
            pt.end()
            pm = faded
        if warning:
            marker = svg_icon("warning", 18, role="warning").pixmap(18, 18)
            pt = QPainter(pm)
            pt.drawPixmap(max(0, pm.width() - 20), 2, marker)
            pt.end()
        return QIcon(pm)
    except Exception:
        return None


class Toast(QFrame):
    """A short-lived message in the corner of the window.

    Replaces the status bar, which spent most of its life empty and the rest
    showing text nobody was looking at. A toast appears where the eye already
    is, says one thing, and leaves.
    """

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("toast")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        self.label = QLabel("")
        self.label.setWordWrap(True)
        lay.addWidget(self.label)
        self.setVisible(False)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

    def show_message(self, text, msecs=4000, kind="info"):
        set_tone(self, {"good": "success", "warn": "warning"}.get(kind, "info"))
        self.label.setText(text)
        self.adjustSize()
        self.setFixedWidth(min(420, max(220, self.sizeHint().width())))
        self.adjustSize()
        self.reposition()
        self.setVisible(True)
        self.raise_()
        self._timer.start(msecs)

    def reposition(self):
        par = self.parentWidget()
        if par is None:
            return
        margin = 18
        self.move(max(0, par.width() - self.width() - margin), margin)


class Launcher(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("WinSteam Launcher")
        self.resize(1180, 780)
        self.conf = Conf(CONF)
        self.game_metadata = steam_game_metadata()
        self.games = all_games(self.game_metadata)
        self.last_played = steam_last_played()
        self._sort_mode = "alphabetical"
        self._sort_descending = False
        self.current = None
        self.proc = None
        self._auto_renderer = ""
        self._no_windows_build = False
        self._loading_renderer = False
        self._loading_game = False
        self._force_stop_process = None
        self._force_stop_output = bytearray()
        self._restart_for_gpu_alignment = False
        # Widgets built further down. Declared here so slots that fire during
        # construction can test `is None` instead of probing with hasattr.
        self.env_panel = None
        self.compatibility = None
        self.renderer_warnings = None
        self.toast = None
        self._gate_sub = None
        self.gate_path = None
        # Per-refresh caches. For the two below, None means not computed yet.
        self._install_states = {}
        self._art_icons = {}
        self._layers = None
        self._sandbox = None
        self._default_gpu = ""
        self.hdr_backend = "none"
        self._not_installed = False
        self._needs_update = False

        split = QSplitter(Qt.Orientation.Horizontal)

        # ---- left: the library -------------------------------------------
        left = QWidget()
        left.setObjectName("pane")
        lv = QVBoxLayout(left)
        lv.setContentsMargins(8, 8, 6, 8)
        lv.setSpacing(7)

        brand = QLabel()
        brand.setAlignment(Qt.AlignmentFlag.AlignCenter)
        _logo = set_themed_svg(brand, env.home / "winsteam-logo.svg", height=92)
        if _logo is not None:
            brand.setPixmap(_logo)
        else:
            # The SVG ships beside this script, but a missing asset must never
            # be the reason the window fails to come up.
            bf = QFont(); bf.setPointSize(15); bf.setBold(True)
            brand.setFont(bf)
            set_tone(brand, "accent")
            brand.setText("WinSteam")
        brand.setContentsMargins(0, 4, 0, 4)
        lv.addWidget(brand)

        # Above the library, not inside the per-game editor: starting the
        # client is not a property of whichever game happens to be selected.
        # Wrapped onto two lines: the sidebar can be dragged narrow, and a
        # single line of this length clips before the splitter hits its minimum.
        self.client_btn = QPushButton(
            "  Launch Windows Steam\n(No specific games, client only)")
        set_themed_icon(self.client_btn, "play", 16, "accent_text")
        # Same accent styling and glyph as "Save & Launch Game": both start
        # something, and the difference is what they start, not how important
        # they are.
        self.client_btn.setObjectName("accent")
        self.client_btn.setToolTip(
            "Start the Windows Steam client on its own, with no per-game "
            "overrides applied.")
        self.client_btn.clicked.connect(self.launch_client)
        lv.addWidget(self.client_btn)

        self.force_stop_btn = QPushButton("  Force Kill Steam")
        self.force_stop_btn.setObjectName("danger")
        self.force_stop_btn.setIcon(system_icon("process-stop"))
        self.force_stop_btn.setEnabled(False)
        self.force_stop_btn.clicked.connect(self.force_stop_steam)
        lv.addWidget(self.force_stop_btn)

        frow = QHBoxLayout()
        # No menu bar. One cog opens Settings, which is where every action that
        # used to live under Tools now is: a single place to look, rather than
        # a menu duplicating the settings window.
        self.cog_btn = QPushButton("  Settings")
        set_themed_icon(self.cog_btn, "cog", 15)
        self.cog_btn.setToolTip("Settings, maintenance and updates")
        self.cog_btn.clicked.connect(self.open_settings)
        frow.addWidget(self.cog_btn)
        self.logs_btn = QPushButton("  Logs")
        set_themed_icon(self.logs_btn, "terminal", 15)
        self.logs_btn.setToolTip("Read the setup and launch logs")
        self.logs_btn.clicked.connect(lambda: LogViewer(self).exec())
        frow.addWidget(self.logs_btn)
        self.refresh_btn = QPushButton("  Refresh")
        set_themed_icon(self.refresh_btn, "refresh", 15)
        self.refresh_btn.setToolTip(
            "Re-scan the libraries and re-check which games are ready to run.")
        self.refresh_btn.clicked.connect(self.refresh_library)
        frow.addWidget(self.refresh_btn)
        lv.addLayout(frow)

        self.filter = QLineEdit(placeholderText="Filter games...")
        self.filter.textChanged.connect(self.refill)
        lv.addWidget(self.filter)

        sort_row = QHBoxLayout()
        self.sort_btn = QPushButton()
        self.sort_btn.setIcon(system_icon("view-sort"))
        self.sort_menu = QMenu(self.sort_btn)
        self.sort_actions = {}
        for mode, label in SORT_LABELS.items():
            action = self.sort_menu.addAction(label)
            action.setCheckable(True)
            action.triggered.connect(
                lambda _checked=False, selected=mode: self.set_sort_mode(selected)
            )
            self.sort_actions[mode] = action
        self.sort_btn.setMenu(self.sort_menu)
        sort_row.addWidget(self.sort_btn, 1)
        self.sort_direction_btn = QPushButton()
        self.sort_direction_btn.setFixedWidth(38)
        self.sort_direction_btn.clicked.connect(self.toggle_sort_direction)
        sort_row.addWidget(self.sort_direction_btn)
        lv.addLayout(sort_row)
        self._update_sort_controls()

        self.installed_only = QCheckBox("Show installed games only")
        self.installed_only.setToolTip(
            "Hide games that still need updating before they can run here.")
        self.installed_only.stateChanged.connect(self.refill)
        lv.addWidget(self.installed_only)

        self.list = QListWidget()
        self.list.setIconSize(QSize(88, 41))
        self.list.currentItemChanged.connect(self.select)
        lv.addWidget(self.list, 1)

        self.count_lbl = QLabel("")
        self.count_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        set_tone(self.count_lbl, "muted")
        lv.addWidget(self.count_lbl)
        split.addWidget(left)

        # ---- right: the editor -------------------------------------------
        right = QWidget()
        right.setObjectName("pane")
        rv = QVBoxLayout(right)
        rv.setContentsMargins(12, 10, 12, 10)
        rv.setSpacing(8)

        self.editor_split = QSplitter(Qt.Orientation.Vertical)
        self.editor_split.setChildrenCollapsible(False)
        self.editor_split.setHandleWidth(6)
        upper = QWidget()
        upper_layout = QVBoxLayout(upper)
        upper_layout.setContentsMargins(0, 0, 0, 0)
        upper_layout.setSpacing(8)

        self.banner = QLabel()
        self.banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.banner.setMinimumHeight(0)
        upper_layout.addWidget(self.banner)

        self.title = QLabel("Select a game")
        self.title.setObjectName("title")
        tf = QFont(); tf.setPointSize(16); tf.setBold(True)
        self.title.setFont(tf)
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        upper_layout.addWidget(self.title)

        self.warn_box = QWidget()
        _wl = QHBoxLayout(self.warn_box)
        _wl.setContentsMargins(0, 0, 0, 0)
        _wl.setSpacing(10)
        self.warn_icon = QLabel()
        self.warn_icon.setAlignment(Qt.AlignmentFlag.AlignTop)
        _wl.addWidget(self.warn_icon, 0)
        self.warn = QLabel("")
        self.warn.setWordWrap(True)
        _wl.addWidget(self.warn, 1)
        set_tone(self.warn, "warning")
        self.warn_box.setVisible(False)
        upper_layout.addWidget(self.warn_box)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setSpacing(7)
        self.name = QLineEdit()
        # A list, because a multi-monitor setup wants HDR switched on both at
        # once rather than one game launch at a time. Only HDR-capable outputs
        # are offered; the capability comes from the monitor's EDID, so it is
        # the same answer on every desktop.
        self.hdr = QListWidget()
        self.hdr.setMaximumHeight(84)
        # The real GPUs on this machine, not a fixed amd/nvidia/auto list.
        # There is no "leave alone" entry: a blank setting did nothing and
        # meant nothing, so a choice is always made, and on a single-GPU
        # machine there is only one thing to choose.
        self.gpu = QComboBox()
        self._fill_gpus()
        self.gpu.currentIndexChanged.connect(
            lambda _index: self._refresh_environment_panel()
            if self.env_panel is not None else None
        )
        self.renderer = QComboBox()
        for key, label, _ in RENDERERS:
            self.renderer.addItem(label, key)
        self.renderer.currentIndexChanged.connect(self.renderer_changed)
        self.rendernote = QLabel("")
        self.rendernote.setWordWrap(True)
        set_tone(self.rendernote, "muted")
        self.rendernote.setSizePolicy(QSizePolicy.Policy.Ignored,
                                      QSizePolicy.Policy.Preferred)
        self.rendernote.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.uimode = QComboBox()
        self.uimode.addItem("Desktop", "desktop")
        self.uimode.addItem("Big Picture", "bigpicture")
        self.gamemode = QCheckBox("")
        self.gamemode.setToolTip(
            "Applies gamemoderun to the Steam session, so the game itself "
            "registers with the GameMode daemon and gets its per-process "
            "tuning (scheduling and I/O priority) as well as the system-wide "
            "CPU/GPU performance settings.")
        self.args = QLineEdit(placeholderText="trailing arguments, e.g. -novid")
        self.prelaunch = QLineEdit(placeholderText=(
            "runs before the game starts. For a Windows tool: "
            "./winsteam-run-in-prefix.sh 'C:\\tools\\x.exe'"))
        self.postlaunch = QLineEdit(placeholderText=(
            "runs once the game pid is known, with $GAMEPID set, "
            "e.g. ./sekirofpsunlock 25 set-fps 255"))

        # Combo and note as one field, with the label pinned to the top so
        # "Renderer" sits level with the box rather than drifting down beside
        # the wrapped note underneath it.
        # Combo and note share one row: the note takes the remaining width and
        # wraps within it, rather than pushing itself onto a line of its own.
        rbox = QWidget()
        rbl = QHBoxLayout(rbox)
        rbl.setContentsMargins(0, 0, 0, 0)
        rbl.setSpacing(10)
        self.renderer.setSizePolicy(QSizePolicy.Policy.Fixed,
                                    QSizePolicy.Policy.Fixed)
        self.renderer.setMinimumWidth(190)
        rbl.addWidget(self.renderer, 0)
        rbl.addWidget(self.rendernote, 1)

        form.addRow(icon_label("tag", "Label"), self.name)
        form.addRow(icon_label("monitor", "Renderer"), rbox)
        form.addRow(icon_label("display", "Client UI"), self.uimode)
        form.addRow(icon_label("sun", "HDR output"), self.hdr)
        form.addRow(icon_label("chip", "GPU profile"), self.gpu)
        form.addRow(icon_label("bolt", "GameMode"), self.gamemode)
        form.addRow(icon_label("terminal", "Arguments"), self.args)
        form.addRow(icon_label("arrow-in", "Pre-launch"), self.prelaunch)
        form.addRow(icon_label("arrow-out", "Post-launch"), self.postlaunch)
        upper_layout.addLayout(form)
        upper_layout.addStretch(1)

        upper_scroll = QScrollArea()
        upper_scroll.setWidget(upper)
        upper_scroll.setWidgetResizable(True)
        upper_scroll.setFrameShape(QFrame.Shape.NoFrame)
        upper_scroll.setMinimumHeight(180)
        self.editor_split.addWidget(upper_scroll)

        configuration = QWidget()
        configuration_layout = QVBoxLayout(configuration)
        configuration_layout.setContentsMargins(0, 0, 0, 0)
        configuration_layout.setSpacing(8)

        envlbl = QLabel("Game Configuration")
        envlbl.setObjectName("section")
        configuration_layout.addWidget(envlbl)

        self.env_tabs = QTabWidget()
        self.env_panel = GameEnvironmentPanel()
        self.env_panel.changed.connect(self._environment_changed)

        self.environment_warnings = EnvironmentWarningsPanel()
        self.compatibility = RendererCompatibilityPanel()
        self.compatibility.changed.connect(self.validate_environment_rows)
        warnings_page = QWidget()
        warnings_layout = QVBoxLayout(warnings_page)
        warnings_layout.setContentsMargins(0, 6, 0, 0)
        warnings_layout.addWidget(self.environment_warnings)
        self.renderer_warnings = RendererWarningsPanel()
        warnings_layout.addWidget(self.renderer_warnings)
        self.env_tabs.addTab(self.env_panel, "Variables")
        self.env_tabs.addTab(self.compatibility, "Advanced")
        self._warnings_tab_index = self.env_tabs.addTab(
            warnings_page, "Warnings"
        )
        row = QHBoxLayout()
        b_rev = QPushButton("  Revert"); b_rev.setIcon(svg_icon("undo", 14))
        b_rev.clicked.connect(self.load_current)
        b_save = QPushButton("  Save"); b_save.setIcon(svg_icon("save", 14))
        b_save.clicked.connect(self.save)
        self.folder_btn = QPushButton("  Open Game Folder")
        self.folder_btn.setIcon(svg_icon("folder", 14))
        self.folder_btn.setToolTip(
            "Open the game's installed files in your file manager."
        )
        self.folder_btn.clicked.connect(self.open_game_folder)
        row.addWidget(b_rev); row.addWidget(b_save)
        row.addWidget(self.folder_btn)
        row.addStretch(1)
        self.launch_btn = QPushButton("  Save && Launch Game")
        set_themed_icon(self.launch_btn, "play", 16, "accent_text")
        self.launch_btn.setObjectName("accent")
        self.launch_btn.clicked.connect(self.launch)
        row.addWidget(self.launch_btn)
        configuration_layout.addWidget(self.env_tabs)
        configuration_layout.addLayout(row)
        configuration.setMinimumHeight(180)
        self.editor_split.addWidget(configuration)

        run_log = QWidget()
        run_log_layout = QVBoxLayout(run_log)
        run_log_layout.setContentsMargins(0, 0, 0, 0)
        run_log_layout.setSpacing(8)
        run_log_label = QLabel("Run Log")
        run_log_label.setObjectName("section")
        run_log_layout.addWidget(run_log_label)
        self.out = QPlainTextEdit(readOnly=True, maximumBlockCount=500)
        self.out.setMinimumHeight(70)
        self.out.setPlaceholderText("Launch output appears here...")
        run_log_layout.addWidget(self.out)
        self.editor_split.addWidget(run_log)

        self.editor_split.setStretchFactor(0, 2)
        self.editor_split.setStretchFactor(1, 2)
        self.editor_split.setStretchFactor(2, 1)
        self.editor_split.setSizes([360, 300, 130])
        rv.addWidget(self.editor_split, 1)

        # The editor is taller than most windows once the env table has room,
        # so the pane itself scrolls rather than squeezing every widget.
        rscroll = QScrollArea()
        rscroll.setWidget(right)
        rscroll.setWidgetResizable(True)
        rscroll.setFrameShape(QFrame.Shape.NoFrame)
        rscroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        # With no game selected, every field would be blank and every control
        # would act on nothing, so show why the panel is empty instead.
        self.right_stack = QStackedWidget()
        self.right_stack.addWidget(self.build_empty_state())
        self.right_stack.addWidget(rscroll)
        split.addWidget(self.right_stack)
        split.setSizes([360, 820])

        self.stack = QStackedWidget()
        self.stack.addWidget(self.build_welcome())
        self.stack.addWidget(split)
        self.setCentralWidget(self.stack)

        # No status bar: transient feedback goes to a toast in the corner.
        self.toast = Toast(self)
        self.fill_outputs()
        self.refill()
        self._update_tag = ""
        self.update_status()
        QTimer.singleShot(1500, self.check_for_update)
        self._session_timer = QTimer(self)
        self._session_timer.timeout.connect(self.refresh_force_stop_button)
        self._session_timer.start(1500)
        self.refresh_force_stop_button()
        self.show_gate()

    def refresh_library(self):
        """Re-read the libraries and re-evaluate every game's state.

        Needed because a game's state changes outside this window: Steam
        finishes an update and what was unrunnable a minute ago is now ready.
        """
        keep = self.current
        self.reload_game_data()
        _RENDERER_CACHE.clear()
        _GAME_BITNESS_CACHE.clear()
        # Overrides change outside this window too, and Flatseal is exactly
        # the kind of thing someone reaches for while the launcher is open.
        self._sandbox = None
        # A layer can be installed while the launcher is open too.
        self._layers = None
        self.refill()
        self._restore_current_game(keep)
        self.toast.show_message(f"Re-scanned {len(self.games)} games", 4000, "good")

    def reload_game_data(self):
        self.game_metadata = steam_game_metadata()
        self.games = all_games(self.game_metadata)
        self.last_played = steam_last_played()
        # What the list needs per game and cannot change under it: whether the
        # game is installed, and its decoded header art. Both are worked out
        # once here rather than once per game per keystroke in the filter box,
        # and both are forgotten by the refresh that calls this.
        self._install_states = {}
        self._art_icons = {}


    def set_sort_mode(self, mode):
        if mode not in SORT_LABELS:
            return
        self._sort_mode = mode
        self._update_sort_controls()
        self.refill()

    def toggle_sort_direction(self):
        self._sort_descending = not self._sort_descending
        self._update_sort_controls()
        self.refill()

    def _update_sort_controls(self):
        label = SORT_LABELS[self._sort_mode]
        self.sort_btn.setText(f"  Sort: {label}")
        for mode, action in self.sort_actions.items():
            action.setChecked(mode == self._sort_mode)
        direction = "Descending" if self._sort_descending else "Ascending"
        icon_name = (
            "view-sort-descending"
            if self._sort_descending else "view-sort-ascending"
        )
        self.sort_direction_btn.setText("")
        self.sort_direction_btn.setAccessibleName(f"Sort {direction.lower()}")
        self.sort_direction_btn.setIcon(system_icon(icon_name))
        self.sort_direction_btn.setToolTip(
            f"Sort {direction.lower()}. Click to reverse the order."
        )

    def _restore_current_game(self, appid):
        """Put the editor back on the game that was open, and reload it.

        refill() has already re-selected the row with signals blocked, so
        setting the current item to the row that is already current emits
        nothing and load_current() never runs: after Steam finished an update
        the pane kept the stale banner and the disabled launch button until
        the user clicked away and back.
        """
        if not appid:
            return
        self.current = appid
        for index in range(self.list.count()):
            item = self.list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == appid:
                if self.list.currentItem() is not item:
                    # The selection really did change, so select() reloads.
                    self.list.setCurrentItem(item)
                    return
                break
        self.right_stack.setCurrentIndex(1)
        self.load_current()

    def build_empty_state(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.addStretch(1)

        head = QLabel("Ready to launch a game")
        hf = QFont(); hf.setPointSize(19); hf.setBold(True)
        head.setFont(hf)
        set_tone(head, "strong")
        head.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(head)
        v.addStretch(2)
        return w

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.toast is not None and self.toast.isVisible():
            self.toast.reposition()

    # ---- artwork -----------------------------------------------------------
    def refresh_icons(self):
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.icon().isNull():
                ic = art_icon(it.data(Qt.ItemDataRole.UserRole))
                if ic:
                    it.setIcon(ic)
        if self.current:
            self.show_banner(self.current)

    def show_banner(self, appid):
        enabled = read_config().get("WINSTEAM_SHOW_GAME_BANNER", "1") == "1"
        self.banner.setVisible(enabled)
        if not enabled:
            self.banner.clear()
            return
        try:
            from winsteam_art import art_path
            p = art_path(appid, "header")
            if p:
                pm = QPixmap(str(p))
                if not pm.isNull():
                    self.banner.setPixmap(pm.scaledToWidth(
                        460, Qt.TransformationMode.SmoothTransformation))
                    return
        except Exception:
            pass
        self.banner.clear()

    def _fill_gpus(self):
        import winsteam_gpu as gpumod
        self.gpu.clear()
        try:
            rows = gpumod.gpus()
            disp = gpumod.display_gpu()
        except Exception:
            rows, disp = [], None
        self._default_gpu = ""
        for g in rows:
            label = f"{g['vendor']}  {g['pci_id']}  ({g['card']}"
            if g["driver"]:
                label += ", " + g["driver"]
            label += ")"
            if disp and g["card"] == disp["card"]:
                label += "   drives your display"
                self._default_gpu = g["card"]
            self.gpu.addItem(label, g["card"])
        if not rows:
            self.gpu.addItem("no GPU detected", "")
            self.gpu.setEnabled(False)

    # ---- population --------------------------------------------------------
    def fill_outputs(self):
        self.hdr.clear()
        self.outputs = []
        try:
            rows = display.outputs()
        except Exception:
            rows = []
        for o in rows:
            self.outputs.append((o["name"], o["connected"]))
            if not o["connected"] and not o["hdr_capable"]:
                continue
            label = o["name"]
            if not o["connected"]:
                label += "  (not connected)"
            elif not o["hdr_capable"]:
                label += "  (no HDR support)"
            elif o["eotf"]:
                label += "  (" + "/".join(o["eotf"]) + ")"
            it = QListWidgetItem(label)
            it.setData(Qt.ItemDataRole.UserRole, o["name"])
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Unchecked)
            if not (o["connected"] and o["hdr_capable"]):
                it.setForeground(QBrush(QColor(color("disabled"))))
            self.hdr.addItem(it)
        self.hdr_backend = display.backend()

    def refill(self, _text=None):
        """_text because this is also connected to filter.textChanged, which
        emits the new string. Without it the signal raises TypeError inside a
        slot, which PyQt escalates to qFatal()."""
        want = (self.filter.text() or "").lower()
        self.list.blockSignals(True)
        self.list.clear()
        shown = 0
        ordered_games = sorted_game_items(
            self.games,
            self._sort_mode,
            self._sort_descending,
            self.game_metadata,
            self.last_played,
        )
        selected_appid = self.current
        for appid, (name, _d) in ordered_games:
            if want and want not in name.lower() and want not in appid:
                continue
            # Remembered per game until the next refresh. install_state walks
            # the install tree looking for a Windows executable, and this
            # runs for every game on every keystroke in the filter box.
            states = self._install_states
            state = states.get(appid)
            if state is None:
                state = states[appid] = install_state(_d)
            # Only hides games that are not installed at all. A game that is
            # installed but still needs its update is exactly the one the user
            # has to act on, so hiding it would bury the problem.
            if self.installed_only.isChecked() and state == "missing":
                continue
            needs = state == "needs-update"
            gone = state == "missing"
            # Three states, three looks. Needs-update stands out in orange
            # because the user has to act on it; not-installed recedes because
            # there is nothing wrong with it, it is simply not here yet.
            it = QListWidgetItem("   " + name)
            it.setData(Qt.ItemDataRole.UserRole, appid)
            art = self._art_icons
            art_key = (appid, gone, needs)
            if art_key not in art:
                art[art_key] = art_icon(appid, dim=gone, warning=needs)
            ic = art[art_key]
            if ic:
                it.setIcon(ic)
            elif needs:
                it.setIcon(svg_icon("warning", 18, role="warning"))
            if needs:
                it.setForeground(QBrush(QColor(color("warning"))))
                it.setToolTip(f"appid {appid}\nThis game still has its Linux "
                              "files. Steam has to update it before it can run "
                              "here.")
            elif gone:
                it.setForeground(QBrush(QColor(color("disabled"))))
                it.setToolTip(f"appid {appid}\nNot installed. Install it in "
                              "Windows Steam, then press Refresh.")
            else:
                it.setToolTip(f"appid {appid}")
            self.list.addItem(it)
            if appid == selected_appid:
                self.list.setCurrentItem(it)
            shown += 1
        self.list.blockSignals(False)
        self.count_lbl.setText(f"{shown} of {len(self.games)} games")

    def select(self, item, _prev=None):
        if item is None:
            self.current = None
            self.right_stack.setCurrentIndex(0)
            return
        self.current = item.data(Qt.ItemDataRole.UserRole)
        self.right_stack.setCurrentIndex(1)
        self.load_current()

    def load_current(self):
        self._loading_game = True
        try:
            self._load_current()
        finally:
            self._loading_game = False

    def _load_current(self):
        appid = self.current
        if not appid:
            return
        game_name, installdir = self.games.get(appid, (appid, ""))
        self.title.setText(game_name)
        self.show_banner(appid)
        vals = self.conf.get(appid) or {}
        self.name.setText(vals.get("NAME", game_name))
        self.args.setText(vals.get("ARGS", ""))
        self.prelaunch.setText(vals.get("PRELAUNCH", ""))
        self.postlaunch.setText(vals.get("POSTLAUNCH", ""))
        self.gamemode.setChecked(vals.get("GAMEMODE", "0") == "1")
        # Legacy values ("amd", "nvidia", "auto", or nothing at all) are mapped
        # onto a real card so an old config still selects something sensible
        # rather than silently landing on whichever entry happens to be first.
        stored_gpu = (vals.get("GPU", "") or "").strip()
        idx = self.gpu.findData(stored_gpu)
        if idx < 0 and stored_gpu and stored_gpu != "auto":
            import winsteam_gpu as gpumod
            g = gpumod.resolve(stored_gpu)
            if g:
                idx = self.gpu.findData(g["card"])
        if idx < 0:
            idx = self.gpu.findData(self._default_gpu)
        self.gpu.setCurrentIndex(max(0, idx))

        det = detect_renderer(appid)
        self._no_windows_build = (det == "no-windows-build")
        self._auto_renderer = "" if self._no_windows_build else det
        stored_renderer = vals.get("RENDERER", "")
        show = stored_renderer or self._auto_renderer
        self._loading_renderer = True
        # -1 when nothing was detected and nothing is stored, so the combo does
        # not imply a choice that was never made. The launch guard blocks then.
        self.renderer.setCurrentIndex(self.renderer.findData(show) if show else -1)
        self._loading_renderer = False
        self.renderer_hint()

        self.uimode.setCurrentIndex(
            max(0, self.uimode.findData(vals.get("UIMODE", "") or "desktop")))
        want = [x.strip() for x in vals.get("HDR", "").split(",") if x.strip()]
        have = {self.hdr.item(i).data(Qt.ItemDataRole.UserRole): i
                for i in range(self.hdr.count())}
        # Keep a configured output that is not currently detected, rather than
        # dropping it: opening the game and pressing Save would otherwise erase
        # a monitor that is merely switched off right now.
        for output_name in want:
            if output_name not in have:
                it = QListWidgetItem(f"{output_name}  (not currently detected)")
                it.setData(Qt.ItemDataRole.UserRole, output_name)
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setForeground(QBrush(QColor(color("disabled"))))
                self.hdr.addItem(it)
                have[output_name] = self.hdr.count() - 1
        for i in range(self.hdr.count()):
            nm = self.hdr.item(i).data(Qt.ItemDataRole.UserRole)
            self.hdr.item(i).setCheckState(
                Qt.CheckState.Checked if nm in want else Qt.CheckState.Unchecked)

        saved_environment = vals.get("ENV", "")
        app_config = read_config()
        self.env_panel.load(
            saved_environment,
            self.renderer.currentData() or self._auto_renderer,
            self._game_gpu_vendor(),
            app_config.get("WINSTEAM_GLOBAL_ENV", ""),
            app_config.get("WINSTEAM_ALLOW_CUSTOM_ENV", "0") == "1",
            app_config.get("WINSTEAM_SHOW_UNSUPPORTED_ENV", "0") == "1",
        )
        self.validate_environment_rows()
        self._load_renderer_compatibility(reset=True)
        self.check_warnings(appid, installdir, want)

    # ---- first-run gate ----------------------------------------------------
    def build_welcome(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.addStretch(1)
        head = QLabel("Let's get set up")
        f = QFont(); f.setPointSize(24); f.setBold(True)
        head.setFont(f)
        head.setAlignment(Qt.AlignmentFlag.AlignCenter)
        set_tone(head, "strong")
        head.setMinimumHeight(head.fontMetrics().height() + 8)
        v.addWidget(head)
        sub = QLabel("No Windows Steam client was found yet. Setup builds the "
                     "wine prefix and installs the client. You choose which "
                     "steps to run.")
        sub.setWordWrap(True)
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # A fixed width, not a maximum. Centred inside a layout, a wrapped
        # label with only a maximum collapses to its own narrow size hint and
        # is then given a single line of height, so the rest is clipped. With
        # the width pinned, heightForWidth is answerable and the label can be
        # told how tall it needs to be.
        _sub_w = 560
        sub.setFixedWidth(_sub_w)
        self._gate_sub = sub
        v.addWidget(sub, alignment=Qt.AlignmentFlag.AlignCenter)
        v.addSpacing(24)
        go = QPushButton("Run setup")
        go.setObjectName("accent")
        go.clicked.connect(self.open_setup)
        v.addWidget(go, alignment=Qt.AlignmentFlag.AlignCenter)
        v.addSpacing(10)
        loc = QPushButton("Already set up? Locate an existing wine prefix...")
        loc.setFlat(True)
        set_tone(loc, "accent")
        loc.setCursor(Qt.CursorShape.PointingHandCursor)
        loc.clicked.connect(self.locate_prefix)
        v.addWidget(loc, alignment=Qt.AlignmentFlag.AlignCenter)
        self.gate_path = QLabel("")
        self.gate_path.setWordWrap(True)
        self.gate_path.setAlignment(Qt.AlignmentFlag.AlignCenter)
        set_tone(self.gate_path, "muted")
        self.gate_path.setFixedWidth(_sub_w)
        v.addSpacing(16)
        v.addWidget(self.gate_path, alignment=Qt.AlignmentFlag.AlignCenter)
        v.addStretch(2)
        # Heights are set after the window is shown, not here. A wrapped label
        # asked at construction time answers with the default font, and the
        # stylesheet that changes it is applied later, so the value computed
        # now is short by a line once it is on screen.
        QTimer.singleShot(0, self._fit_gate_text)
        return w

    def _fit_gate_text(self):
        """Give each wrapped label on the gate the height its text needs."""
        for lab in (self._gate_sub, self.gate_path):
            if lab is None:
                continue
            fm = lab.fontMetrics()
            rect = fm.boundingRect(0, 0, lab.width() or 560, 10000,
                                   int(Qt.TextFlag.TextWordWrap), lab.text())
            lab.setMinimumHeight(rect.height() + 6)

    def show_gate(self):
        ready = prefix_registered()
        self.stack.setCurrentIndex(1 if ready else 0)
        if not ready:
            self.gate_path.setText(f"Looking in: {env.prefix_root}")
            # The path just changed, so its wrapped height may have too.
            QTimer.singleShot(0, self._fit_gate_text)
        return ready

    def locate_prefix(self):
        d = QFileDialog.getExistingDirectory(
            self, "Locate an existing wine prefix",
            str(Path(env.prefix_root).parent if env.prefix_root else Path.home()))
        if not d:
            return
        root, msg = normalize_prefix_root(d)
        if root is None:
            QMessageBox.warning(self, "Not a wine prefix", msg)
            return
        if msg and QMessageBox.question(
                self, "Register this prefix?", msg + "\n\nRegister it anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        ) != QMessageBox.StandardButton.Yes:
            return
        register_prefix(root)
        self.reload_env(f"Registered prefix: {root}")

    def reload_env(self, note=""):
        keep = self.current
        env.__init__()
        self.reload_game_data()
        self.refill()
        self._restore_current_game(keep)
        if self.show_gate() and note:
            self.toast.show_message(note, 6000, "good")
        elif note:
            QMessageBox.information(self, "Prefix registered", note)

    def open_settings(self):
        dialog = SettingsDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.reload_env()
            if self.current:
                self._refresh_environment_panel()

    def open_setup(self):
        SetupWizard(self).exec()
        self.reload_env()

    # ---- wineland updates --------------------------------------------------
    def check_for_update(self):
        self._upd = QProcess(self)
        self._upd.finished.connect(self._update_checked)
        self._upd.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self._upd.start("sh", [str(env.home / "winsteam-update.sh"), "check"])

    def _update_checked(self, *_):
        try:
            txt = bytes(self._upd.readAll()).decode("utf-8", "replace")
        except Exception:
            return
        m = re.search(r"newer release available:\s*(\S+)", txt)
        self._update_tag = m.group(1) if m else ""
        self.update_status()

    def run_update(self):
        if QMessageBox.question(
                self, "Install wineland update",
                "Download and install the newest wineland release, then "
                "re-apply the Proton and DXVK patches?\n\nThe previous build "
                "is kept for rollback.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        ) != QMessageBox.StandardButton.Yes:
            return
        self.out.clear()
        self.out.appendPlainText("$ winsteam-update.sh update")
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.proc.readyRead.connect(
            lambda: self.out.appendPlainText(
                bytes(self.proc.readAll()).decode("utf-8", "replace").rstrip()))
        self.proc.finished.connect(self._update_done)
        self.proc.start("sh", [str(env.home / "winsteam-update.sh"), "update"])

    def _update_done(self, code, _status=None):
        self.proc = None
        self.out.appendPlainText(f"[exited rc={code}]")
        if code == 0:
            self._update_tag = ""
            QMessageBox.information(self, "Update complete",
                                    "The new build is installed and patched.")
        else:
            QMessageBox.warning(self, "Update failed",
                                "See the output above. The previous build is "
                                "still in place.")
        self.update_status()

    # ---- renderer ----------------------------------------------------------
    def _mark_override(self):
        """Tint the combo when the engine is not the detected one."""
        selected = self.renderer.currentData() or ""
        if renderer_overrides_detection(self._auto_renderer, selected):
            set_tone(self.renderer, "warning")
        else:
            set_tone(self.renderer, "")

    def renderer_changed(self, _index=None):
        if self._loading_renderer:
            self.renderer_hint()
            return
        chosen = self.renderer.currentData() or ""
        auto = self._auto_renderer
        effective = chosen or auto
        if renderer_overrides_detection(auto, effective):
            # Deferred to the next event-loop turn on purpose. Running a modal
            # dialog directly inside currentIndexChanged executes it while the
            # combo's popup is still tearing itself down, and dismissing that
            # dialog can take the popup -- and the window -- down with it.
            QTimer.singleShot(0, lambda a=auto: self._confirm_renderer_change(a))
            return
        self.renderer_hint()

    def _confirm_renderer_change(self, auto):
        r = QMessageBox.warning(
            self, "Change the rendering engine?",
            "The rendering engine was auto-set based on what the game runs on "
            "best.\n\nChanging the engine could alter any environment variables "
            "that you've set for the game itself or cause frame rate "
            "losses/crashes.\n\nOnly do this if you know what you're doing!",
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if r != QMessageBox.StandardButton.Ok:
            self._loading_renderer = True
            self.renderer.setCurrentIndex(max(0, self.renderer.findData(auto)))
            self._loading_renderer = False
        self.renderer_hint()

    def renderer_hint(self, _index=None):
        r = self.renderer.currentData() or ""
        auto = self._auto_renderer
        if self._no_windows_build:
            txt = ("This game still has its Linux files, so its engine cannot be "
                   "detected yet. Update it in Windows Steam and press "
                   "Refresh.")
        elif r == "":
            # Nothing selected, which now only happens when detection found
            # nothing: there is no "auto" entry to fall back on.
            txt = "No engine detected for this game. Pick one to launch it."
        else:
            txt = dict((k, d) for k, _l, d in RENDERERS).get(r, "")
            if renderer_overrides_detection(auto, r):
                txt = (f"Overriding the detected engine "
                       f"({RENDERER_LABEL.get(auto, auto)}). " + txt)
        self.rendernote.setText(txt)
        self._mark_override()
        if self.env_panel is not None and not self._loading_game:
            self._refresh_environment_panel()

    def _sarek_enabled(self):
        value = self._effective_env_pairs().get("PROTON_DXVK_SAREK", "")
        return value.strip().lower() not in {
            "", "0", "false", "no", "off", "disable", "disabled"
        }

    def _load_renderer_compatibility(self, reset=False):
        installdir = self.games.get(self.current, ("", ""))[1]
        self.compatibility.load(
            RendererContext(
                str(self.current or ""),
                self.renderer.currentData() or "",
                self._sarek_enabled(),
                game_install_root(installdir),
                self._effective_env_pairs(),
                read_config().get(
                    "WINSTEAM_SHOW_OTHER_RENDERER_OPTIONS", "0"
                ) == "1",
            ),
            reset=reset,
        )
        self._update_environment_warnings(self.environment_issues())

    def _refresh_environment_panel(self):
        if self._loading_game or self.env_panel is None:
            return
        app_config = read_config()
        self.env_panel.refresh(
            self.renderer.currentData() or self._auto_renderer,
            self._game_gpu_vendor(),
            app_config.get("WINSTEAM_GLOBAL_ENV", ""),
            app_config.get("WINSTEAM_ALLOW_CUSTOM_ENV", "0") == "1",
            app_config.get("WINSTEAM_SHOW_UNSUPPORTED_ENV", "0") == "1",
        )
        self.validate_environment_rows()
        if self.compatibility is not None and self.current:
            self._load_renderer_compatibility()

    def _environment_changed(self):
        if self._loading_game:
            return
        effective = self._effective_env_pairs()
        self.compatibility.update_environment(
            effective,
            self._sarek_enabled(),
        )
        self.validate_environment_rows()

    def open_game_folder(self):
        """Show the installed tree, so files can be edited by hand.

        The same tree WinSteam writes per-game files into, rather than the
        first library that happens to hold a folder of that name: a game
        present in two libraries would otherwise open the copy the launcher
        does not use.
        """
        if self._not_installed:
            QMessageBox.warning(
                self, "Game not installed",
                "This game is not installed, so it has no folder here "
                "yet.\n\nInstall it in Windows Steam, then press Refresh.")
            return
        installdir = self.games.get(self.current, ("", ""))[1]
        opened, message = open_directory(game_install_root(installdir))
        if not opened:
            QMessageBox.warning(self, "Cannot open the game folder", message)

    def check_warnings(self, appid, installdir, hdr_output):
        msgs = []
        # One walk of the install tree, three questions asked of the answer.
        state = install_state(installdir)
        self._needs_update = state == "needs-update"
        self._not_installed = state == "missing"
        if self._not_installed:
            msgs.append("This game is not installed. Install it in Windows "
                        "Steam and press Refresh. Its settings are kept here "
                        "and will apply once it is.")
        if self._needs_update:
            msgs.append("This game still has its Linux files, so it cannot "
                        "start here yet. Open Windows Steam and let it update "
                        "the game, then press Refresh.")
        known = {n for n, _connected in self.outputs}
        # Connected is what matters, and it was thrown away here: an output
        # the desktop reports but has nothing plugged into it read as fine,
        # and the warning could only ever fire for one that had vanished.
        connected = {n for n, is_connected in self.outputs if is_connected}
        for name in (hdr_output or []):
            if name not in known:
                msgs.append(f"HDR output {name} is not among the outputs this "
                            f"desktop reports "
                            f"({', '.join(sorted(known)) or 'none detected'}). "
                            "The HDR switch will do nothing and the game will "
                            "run in SDR.")
            elif name not in connected:
                msgs.append(f"HDR output {name} is not currently connected. "
                            "The HDR switch will do nothing and the game will "
                            "run in SDR.")
        if hdr_output and self.hdr_backend in ("none", "gnome"):
            msgs.append("HDR is selected, but this desktop has no supported way "
                        "to switch it from a script. Turn HDR on in your "
                        "display settings before launching.")
        self.warn.setText("\n".join(msgs) if msgs else "")
        self.warn_box.setVisible(bool(msgs))
        # Two weights of warning. The blocking one gets a filled orange bar
        # because it stops the game starting; an advisory like a stale HDR
        # output is worth saying but must not shout on every game.
        if self._needs_update:
            set_tone(self.warn_box, "warning-banner")
            self.warn_box.setContentsMargins(12, 9, 12, 9)
            set_themed_pixmap(self.warn_icon, "warning", 17, "accent_text")
        else:
            set_tone(self.warn_box, "warning")
            self.warn_box.setContentsMargins(0, 2, 0, 2)
            set_themed_pixmap(self.warn_icon, "warning", 15, "warning")
        # Two different reasons, two different treatments. An update is
        # something the user can go and finish, so the button stays where it
        # is and says what to do; a game that is not installed has no launch
        # and no folder to speak of, so the buttons go rather than sit there
        # greyed out next to a game that was never here.
        self.launch_btn.setVisible(not self._not_installed)
        self.folder_btn.setVisible(not self._not_installed)
        self.launch_btn.setEnabled(not self._needs_update)
        self.launch_btn.setToolTip(
            "This game has to finish updating in Windows Steam first."
            if self._needs_update else "")

    # ---- environment -------------------------------------------------------
    def _game_environment_entries(self):
        """Return every present assignment from the active per-game editor."""
        return list(self.env_panel.entries())

    def _game_environment_syntax_issues(self):
        return self.env_panel.syntax_issues()

    def _environment_entries(self):
        """Return global assignments followed by per-game assignments."""
        global_entries = parse_environment(
            read_config().get("WINSTEAM_GLOBAL_ENV", ""), "global"
        ).entries
        return list(global_entries) + self._game_environment_entries()

    def _game_gpu_vendor(self):
        try:
            import winsteam_gpu as gpumod
            device = gpumod.resolve(self.gpu.currentData() or "")
            return device.get("vendor", "") if device else ""
        except (ImportError, OSError):
            return ""

    def environment_issues(self):
        renderer = self.renderer.currentData() or getattr(
            self, "_auto_renderer", ""
        )
        entries = self._environment_entries()
        effective = effective_env_values(entries)
        smooth_motion = effective.get(
            "NVPRESENT_ENABLE_SMOOTH_MOTION", ""
        ).strip().lower() not in ENV_FALSE_VALUES
        game_bitness = (
            detect_game_bitness(self.current)
            if smooth_motion and self.current else None
        )
        issues = validate_environment(
            entries, renderer, self._game_gpu_vendor(), game_bitness,
            sandbox=self._sandbox_environment(),
            # Proton turns Steam Input off under winewayland, so the Display
            # backend decides whether the Steam Input settings mean anything.
            wayland=read_config().get("WINSTEAM_WAYLAND", "1") == "1",
            installed_layers=self._installed_layers(),
        )
        return self._game_environment_syntax_issues() + issues

    def _installed_layers(self):
        """Which layer switches have a layer behind them, probed once.

        Cached with the sandbox environment because it is the same kind of
        answer: a filesystem fact that only changes when something is
        installed, and re-walking the layer directories on every keystroke in
        the environment editor would be wasteful.
        """
        cached = self._layers
        if cached is None:
            from winsteam_display import layer_installed
            from winsteam_env_validation import LAYER_SWITCHES

            cached = frozenset(
                key for key in LAYER_SWITCHES if layer_installed(key)
            )
            self._layers = cached
        return cached

    def _sandbox_environment(self):
        """What the Steam Flatpak does to the environment, read once.

        Reading the override files costs a few stats and running flatpak info
        costs a process, and this is called on every keystroke in the editor.
        A native install has no sandbox and caches an empty answer just the
        same, so the question is asked once either way.
        """
        cached = self._sandbox
        if cached is None:
            if env.flatpak:
                app = env.flatpak_app
                cached = winsteam_flatpak.sandbox_environment(
                    app, metadata=winsteam_flatpak.read_metadata(app)
                )
            else:
                cached = winsteam_flatpak.SandboxEnvironment()
            self._sandbox = cached
        return cached

    def _update_environment_warnings(self, issues):
        groups = self.environment_warnings.set_issues(issues)
        renderer_issues = (
            self.compatibility.issues()
            if self.compatibility is not None else []
        )
        renderer_groups = (
            self.renderer_warnings.set_issues(renderer_issues)
            if self.renderer_warnings is not None else {}
        )
        count = len(groups) + len(renderer_groups)
        index = self._warnings_tab_index
        self.env_tabs.setTabText(
            index, f"Warnings ({count})" if count else "Warnings"
        )
        if not groups and not renderer_groups:
            self.env_tabs.setTabIcon(index, QIcon())
            self.env_tabs.tabBar().setTabTextColor(index, QColor())
            return
        issue_color = (
            color("warning")
            if (
                any(group.severity == ENV_CONFLICT for group in groups)
                or any(issue.severity == "conflict" for issue in renderer_issues)
            )
            else color("unknown")
        )
        self.env_tabs.setTabIcon(index, svg_icon("warning", 15, issue_color))
        self.env_tabs.tabBar().setTabTextColor(index, QColor(issue_color))

    def validate_environment_rows(self, _item=None):
        """Refresh categorized issues and the custom editor warning state."""
        if self.env_panel is None:
            return []
        issues = self.environment_issues()
        self._update_environment_warnings(issues)

        custom_issues = [
            issue for issue in issues
            if issue.entry.source == "game" and issue.entry.row is not None
        ]
        self.env_panel.set_custom_issues(custom_issues)
        self._env_issues = issues
        return issues

    def collect(self):
        vals = {}
        if self.name.text().strip():
            vals["NAME"] = self.name.text().strip()
        vals["ENV"] = serialize_env_entries(self._game_environment_entries())
        vals["HDR"] = ",".join(
            self.hdr.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(self.hdr.count())
            if self.hdr.item(i).checkState() == Qt.CheckState.Checked)
        vals["GAMEMODE"] = "1" if self.gamemode.isChecked() else "0"
        vals["ARGS"] = self.args.text().strip()
        vals["PRELAUNCH"] = self.prelaunch.text().strip()
        vals["POSTLAUNCH"] = self.postlaunch.text().strip()
        vals["GPU"] = self.gpu.currentData() or ""
        vals["RENDERER"] = self.renderer.currentData() or ""
        vals["UIMODE"] = self.uimode.currentData() or "desktop"
        return vals

    def save(self):
        if not self.current:
            return False
        try:
            if CONF.exists():
                shutil.copy2(CONF, str(CONF) + ".bak")
        except OSError:
            pass
        self.conf.put(self.current, self.collect())
        if not self.conf.save():
            QMessageBox.warning(self, "Could not save",
                                f"Writing {CONF} failed. Check its ownership.")
            return False
        try:
            self.compatibility.save()
        except OSError as error:
            QMessageBox.warning(
                self,
                "Could not save compatibility settings",
                str(error),
            )
            return False
        self.toast.show_message("Settings saved", 3500, "good")
        return True

    # ---- status ------------------------------------------------------------
    def update_status(self):
        """The status bar carries results of things the user just did, and one
        actionable notice.

        It used to poll and print whether each Steam client and the GameMode
        daemon were running. That was noise: it changed on its own, needed no
        response, and its periodic refresh overwrote the messages that did
        matter, such as a save confirmation, after three seconds.
        """
        if self._update_tag:
            self.toast.show_message(
                f"Update available: {self._update_tag}", 8000, "warn")

    def refresh_force_stop_button(self):
        stopping = self._force_stop_process is not None
        running = False if stopping else winsteam_session_running()
        self.force_stop_btn.setEnabled(running)
        self.force_stop_btn.setText(
            "  Force stopping Steam..." if stopping else "  Force Kill Steam"
        )
        if running:
            tip = (
                "Immediately stop Windows Steam and every process in its "
                "Wine prefix."
            )
        elif stopping:
            tip = "The WinSteam Wine prefix is being stopped."
        else:
            tip = "No running WinSteam Wine prefix was detected."
        self.force_stop_btn.setToolTip(tip)

    def force_stop_steam(self):
        if not winsteam_session_running():
            self.refresh_force_stop_button()
            return

        dialog = QMessageBox(self)
        dialog.setWindowTitle("Force kill Windows Steam?")
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setText(
            "This will immediately stop Windows Steam and any game running "
            "in its Wine prefix. Unsaved game progress will be lost."
        )
        force_button = dialog.addButton(
            "Force Kill Steam", QMessageBox.ButtonRole.DestructiveRole
        )
        cancel_button = dialog.addButton(QMessageBox.StandardButton.Cancel)
        dialog.setDefaultButton(cancel_button)
        dialog.setEscapeButton(cancel_button)
        dialog.exec()
        if dialog.clickedButton() is not force_button:
            return

        if not STOP_SCRIPT.is_file():
            QMessageBox.warning(
                self, "Could not stop Windows Steam",
                f"The stop command is missing: {STOP_SCRIPT}",
            )
            return

        self._force_stop_output.clear()
        self._force_stop_process = QProcess(self)
        self._force_stop_process.setProcessChannelMode(
            QProcess.ProcessChannelMode.MergedChannels
        )
        self._force_stop_process.readyRead.connect(self._read_force_stop_output)
        self._force_stop_process.finished.connect(self._force_stop_finished)
        self._force_stop_process.start(
            "/bin/sh", [str(STOP_SCRIPT), "--force"]
        )
        self.refresh_force_stop_button()

    def _read_force_stop_output(self):
        if self._force_stop_process is not None:
            self._force_stop_output.extend(
                bytes(self._force_stop_process.readAll())
            )

    def _force_stop_finished(self, code, _status=None):
        self._read_force_stop_output()
        output = self._force_stop_output.decode("utf-8", "replace").strip()
        self._force_stop_process = None
        self.refresh_force_stop_button()
        if code == 0:
            self.toast.show_message("Windows Steam was force stopped", 5000, "good")
            return
        QMessageBox.warning(
            self,
            "Could not stop Windows Steam",
            output[-1500:] or "The force-stop command failed.",
        )

    # ---- launching ---------------------------------------------------------
    def launch_client(self):
        """Start the client exactly as the desktop entry does: the script, no
        arguments, no environment of ours. Anything added here would make this
        button quietly different from the menu entry it mirrors."""
        script = env.home / "run-winsteam-safe.sh"
        if not script.is_file():
            QMessageBox.warning(self, "Not found", f"{script} is missing.")
            return
        if winsteam_running():
            QMessageBox.information(self, "Already running",
                                    "The Windows Steam client is already running.")
            return
        # Output is kept, not discarded. When this failed before, the launcher
        # said "Starting..." and nothing else: the reason was printed straight
        # into /dev/null.
        self.out.clear()
        self.out.appendPlainText(f"$ {script}")
        self._client_runner = Runner(
            self,
            on_output=lambda line: self.out.appendPlainText(line),
            on_finished=self._client_finished)
        if not self._client_runner.start("sh", [str(script)],
                                         label="The Windows Steam client"):
            return
        self.toast.show_message("Starting Windows Steam\u2026", 6000)

    def _client_finished(self, ok, code, ran_for, output):
        if ok:
            self.out.appendPlainText(f"[client exited normally after {ran_for:.0f}s]")
            return
        summary, tail = failure_message(
            "The Windows Steam client", code, ran_for, output,
            log_path=env.log_dir / "winsteam-safe.log")
        self.out.appendPlainText(f"[failed: rc={code}]")
        self.toast.show_message("Windows Steam failed to start", 8000, "warn")
        OutputDialog(self, "Windows Steam did not start", summary, tail,
                     log_path=env.log_dir / "winsteam-safe.log").exec()

    # ---- HDR advice --------------------------------------------------------
    def _env_pairs(self):
        """{VAR: value} currently in the per-game environment table."""
        return effective_env_values(self._game_environment_entries())

    def _effective_env_pairs(self):
        """Global environment with explicit per-game values taking priority."""
        return effective_env_values(self._environment_entries())

    def _set_env(self, key, value):
        self.env_panel.set_assignment(key, value)

    def hdr_advice(self):
        """Warn about the combinations that produce washed-out or SDR output.

        Turning HDR on for the monitor only widens what the display can show.
        The game still has to render into an HDR swapchain, and on DXVK and
        vkd3d that is DXVK_HDR. Without it the picture is SDR content on an HDR
        screen, which is the most common "HDR looks worse" report.

        Returns True to continue, False if the user cancelled.
        """
        hdr_on = [self.hdr.item(i).data(Qt.ItemDataRole.UserRole)
                  for i in range(self.hdr.count())
                  if self.hdr.item(i).checkState() == Qt.CheckState.Checked]
        envs = self._effective_env_pairs()
        engine = self.renderer.currentData() or self._auto_renderer
        is_dx = engine in ("dxvk", "vkd3d")

        # NVIDIA before native HDR WSI needs the layer, or the swapchain has
        # nowhere to go regardless of what else is set.
        if hdr_on and display.nvidia_needs_hdr_layer():
            v = display.nvidia_driver_version()
            ver = ".".join(str(x) for x in v) if v else "unknown"
            native = ".".join(str(x) for x in display.NVIDIA_HDR_NATIVE)
            preamble = (
                f"Your NVIDIA driver is {ver}, which is older than {native} "
                "and does not support HDR presentation on its own."
            )
            if not display.hdr_layer_installed():
                # Offering to set the variable here would hand the user a
                # setting that switches on a layer the loader cannot find.
                QMessageBox.warning(
                    self, "The HDR layer is not installed",
                    f"{preamble}\n\n"
                    "The layer ENABLE_HDR_WSI switches on is not installed "
                    "anywhere the Vulkan loader looks. Install vk-hdr-layer "
                    "(vk-hdr-layer-kwin6 on KDE), or turn HDR off for this "
                    "game, otherwise HDR will not reach it.")
            elif envs.get("ENABLE_HDR_WSI") != "1":
                r = QMessageBox.question(
                    self, "NVIDIA driver needs the HDR layer",
                    f"{preamble}\n\n"
                    "The HDR layer is installed, but this game does not ask "
                    "for it, so HDR will not reach the game.\n\n"
                    "Add ENABLE_HDR_WSI=1 now?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                    | QMessageBox.StandardButton.Cancel)
                if r == QMessageBox.StandardButton.Cancel:
                    return False
                if r == QMessageBox.StandardButton.Yes:
                    self._set_env("ENABLE_HDR_WSI", "1")
                    envs["ENABLE_HDR_WSI"] = "1"

        if hdr_on and envs.get("DXVK_HDR") != "1" and is_dx:
            r = QMessageBox.question(
                self, "HDR is on, but the game is not rendering in HDR",
                "Your HDR display is enabled, but this game is not set to "
                "render HDR through DXVK or VKD3D. Add DXVK_HDR=1 for this "
                "game?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                | QMessageBox.StandardButton.Cancel)
            if r == QMessageBox.StandardButton.Cancel:
                return False
            if r == QMessageBox.StandardButton.Yes:
                self._set_env("DXVK_HDR", "1")
                envs["DXVK_HDR"] = "1"

        # The reverse mistake: the game is told to render HDR but the monitor
        # was never switched, so the compositor tone-maps it back down.
        if not hdr_on and envs.get("DXVK_HDR") == "1":
            QMessageBox.information(
                self, "HDR is set for the game but not the monitor",
                "DXVK_HDR=1 is set, but no HDR output is selected above. The "
                "game will render HDR and the desktop will map it back to SDR."
                "\n\nTick the monitors you want HDR on.")
        return True

    def _renderer_resolved(self):
        return bool(self.renderer.currentData() or self._auto_renderer)

    def gpu_advice(self):
        """Keep the game and accelerated Steam UI on one physical GPU."""
        self._restart_for_gpu_alignment = False
        cfg = read_config()
        if cfg.get("WINSTEAM_CEF_MODE", "software") not in ("gpu", "unmanaged"):
            return True

        import winsteam_gpu as gpumod

        interface_selector = cfg.get("WINSTEAM_CEF_GPU", "").strip()
        if not interface_selector:
            devices = gpumod.gpus()
            if devices:
                interface_selector = gpumod.device_key(devices[0])
                write_config({"WINSTEAM_CEF_GPU": interface_selector})
        interface_gpu = gpumod.resolve(interface_selector)
        if interface_gpu is None:
            QMessageBox.warning(
                self,
                "Choose a Steam interface GPU",
                "GPU acceleration is enabled for the Steam interface, but no "
                "valid GPU is selected. Open Settings and choose a graphics "
                "processor for the Steam interface before launching a game.",
            )
            return False

        game_selector = self.gpu.currentData() or ""
        game_gpu = gpumod.resolve(game_selector)
        if game_gpu is None or gpumod.same_device(interface_selector, game_selector):
            return True

        interface_label = gpumod.device_label(interface_gpu)
        game_label = gpumod.device_label(game_gpu)
        alignment = confirm_gpu_alignment(self, interface_label, game_label)
        if alignment == "use_game_for_interface":
            write_config({"WINSTEAM_CEF_GPU": gpumod.device_key(game_gpu)})
            self._restart_for_gpu_alignment = winsteam_running()
            return True
        if alignment != "use_interface_for_game":
            return False

        index = self.gpu.findData(interface_gpu["card"])
        if index < 0:
            QMessageBox.warning(
                self,
                "Steam interface GPU is unavailable",
                "The GPU selected for the Steam interface is not available in "
                "the game GPU list. Refresh the launcher and check Settings.",
            )
            return False
        self.gpu.setCurrentIndex(index)
        return True

    def launch(self):
        if not self.current:
            return
        if self._not_installed:
            QMessageBox.warning(
                self, "Game not installed",
                "This game is not installed, so there is nothing to "
                "start.\n\nInstall it in Windows Steam, then press Refresh "
                "here.")
            return
        if self._needs_update:
            QMessageBox.warning(
                self, "Game needs updating",
                "This game still has its Linux files, so Windows Steam cannot "
                "start it yet.\n\nOpen Windows Steam, let it update the game, "
                "then press Refresh here.")
            return
        # Refuse rather than guess. Launching with no engine means the overlay
        # setup step does nothing, and that surfaces much later as "the overlay
        # doesn't work", with nothing pointing back here.
        if not self._renderer_resolved():
            QMessageBox.warning(
                self, "Rendering engine unknown",
                "The rendering engine for this game could not be determined "
                "automatically, and none has been set.\n\nPick one in the "
                "Renderer box before launching, so the Steam overlay can be "
                "set up correctly for it.")
            self.renderer.setFocus()
            return
        if not self.gpu_advice():
            return
        if not self.hdr_advice():
            return
        issues = self.validate_environment_rows()
        if issues and not confirm_environment_issues(self, issues):
            return
        renderer_issues = self.compatibility.issues()
        if renderer_issues and not confirm_renderer_issues(
            self, renderer_issues
        ):
            return
        if not self.save():
            return
        self._launch()

    def _launch(self):
        appid = self.current
        if linux_steam_running():
            QMessageBox.warning(
                self, "Linux Steam is running",
                "Steam allows one session per account. Launching Windows Steam "
                "now would kick the Linux client offline mid-download or "
                "mid-game.\n\nQuit the Linux client first.")
            return
        force = "1" if self._restart_for_gpu_alignment else ""
        self._restart_for_gpu_alignment = False
        if winsteam_running() and not force:
            sid = session_appid()
            if sid and sid != appid:
                nm = self.games.get(sid, ("another game", ""))[0]
                if QMessageBox.question(
                        self, "Restart the Steam session?",
                        f"Windows Steam is already running with the environment "
                        f"of <b>{nm}</b>.<br><br>A game inherits the client's "
                        "environment, which is fixed once the client starts, so "
                        "launching now would run this game <b>without</b> its "
                        "settings.<br><br>Restart Steam with this game's "
                        "environment?",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                ) != QMessageBox.StandardButton.Yes:
                    return
                force = "1"
        self.out.clear()
        self.out.appendPlainText(f"$ winsteam-game.sh {appid}")
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.proc.readyRead.connect(
            lambda: self.out.appendPlainText(
                bytes(self.proc.readAll()).decode("utf-8", "replace").rstrip()))
        self.proc.finished.connect(self._game_finished)
        e = self._qenv({"FORCE_RESTART": force} if force else {})
        self.proc.setProcessEnvironment(e)
        self.proc.start("sh", [str(GAME_SH), appid])

    def _game_finished(self, code, _status=None):
        self.out.appendPlainText(f"[exited rc={code}]")
        if code == 0:
            return
        # A non-zero exit here is the game session script failing, which is
        # exactly the case that used to leave the user with a blank panel and
        # no idea what went wrong.
        summary, tail = failure_message(
            "winsteam-game.sh", code, 999, self.out.toPlainText(),
            log_path=env.log_dir / "winsteam-game.log")
        OutputDialog(self, "The game session failed", summary, tail,
                     log_path=env.log_dir / "winsteam-game.log").exec()

    @staticmethod
    def _qenv(d):
        from PyQt6.QtCore import QProcessEnvironment
        e = QProcessEnvironment.systemEnvironment()
        for k, v in d.items():
            e.insert(k, v)
        return e

    def closeEvent(self, event):
        if not winsteam_session_running():
            event.accept()
            return

        action = confirm_close_with_running_steam(self)
        if action == "close":
            event.accept()
            return
        if action != "force":
            event.ignore()
            return

        stopped, detail = self._force_stop_steam()
        if stopped:
            event.accept()
            return

        QMessageBox.warning(
            self,
            "Could not stop Windows Steam",
            "Windows Steam could not be stopped, so WinSteam will remain "
            f"open.\n\n{detail}",
        )
        event.ignore()

    @staticmethod
    def _force_stop_steam():
        script = STOP_SCRIPT
        if not script.is_file():
            return False, f"The stop command is missing: {script}"
        try:
            result = subprocess.run(
                ["/bin/sh", str(script), "--force"],
                capture_output=True,
                text=True,
                timeout=60,
            )
        except subprocess.TimeoutExpired:
            return False, "The force-stop command did not finish within 60 seconds."

        if result.returncode == 0:
            return True, ""
        output = (result.stderr or result.stdout).strip()
        return False, output[-1500:] or "The force-stop command failed."

    def regen_shortcuts(self):
        script = env.home / "gen-game-shortcuts.sh"
        if not script.is_file():
            QMessageBox.warning(self, "Not found", f"{script} is missing.")
            return
        r = subprocess.run(["sh", str(script)], capture_output=True, text=True)
        QMessageBox.information(self, "Desktop shortcuts",
                                (r.stdout or "done").strip()[-1500:])



def main():
    # PyQt calls qFatal() -- an immediate abort() -- when a Python exception
    # escapes a slot and sys.excepthook is still the default one. For a config
    # editor that means one bad slot takes the whole window down mid-edit and
    # loses whatever was typed. Installing any custom hook suppresses the abort,
    # so a bug shows up as a message instead of a coredump.
    def hook(exc_type, exc, tb):
        import traceback
        traceback.print_exception(exc_type, exc, tb)
    sys.excepthook = hook

    app = QApplication(sys.argv)
    app.setApplicationName("WinSteam")
    apply_app_theme(app, read_config())

    # Make the running window carry the WinSteam mark too, not just the menu
    # entry. Two separate mechanisms, because they fail in different places:
    #
    #   setDesktopFileName  on Wayland a window has no icon of its own. The
    #                       compositor matches the surface's app id to a
    #                       .desktop file and takes the icon from there, so
    #                       without this the task bar shows a placeholder no
    #                       matter what icon is set below.
    #   setWindowIcon       used by X11, and by anything reading the window's
    #                       own icon rather than its desktop entry.
    app.setDesktopFileName("winsteam-launcher")
    mark = env.home / "winsteam-mark.svg"
    icon = themed_svg_icon(mark) if mark.is_file() else QIcon.fromTheme("winsteam")
    if mark.is_file():
        app.setProperty("winsteam-app-icon-svg", str(mark))
    if not icon.isNull():
        app.setWindowIcon(icon)
    w = Launcher()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
