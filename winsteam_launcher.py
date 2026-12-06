#!/usr/bin/env python3
"""Per-game config editor and launcher for Windows Steam, on games.conf and winsteam-game.sh."""

import os
import re
import shutil
import sys
import threading
import traceback
from pathlib import Path

from PyQt6.QtCore import Qt, QProcess, QSize, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QBrush, QColor, QFont, QIcon, QPixmap
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout,
    QDialog, QFrame, QLabel, QLineEdit, QListWidget, QMenu,
    QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit, QPushButton,
    QScrollArea, QSizePolicy, QSplitter, QStackedWidget, QTabWidget,
    QVBoxLayout, QWidget,
)

from winsteam.compat import cef_cross_gpu, cef_gpu_usable, cef_interface_gpu
from winsteam.env import (
    env, read_config, steam_client_running, winsteam_session_running,
    write_config,
)
from winsteam.files import open_directory
from winsteam.launcher_ui import Toast, art_icon
import winsteam.ui.art as art_module
import winsteam.flatpak
import winsteam.gpu as gpumod
import winsteam.renderer.detect as renderer_detect
from winsteam.games import (
    MISSING,
    NEEDS_UPDATE,
    InstallState,
    REASON_LINUX_FILES,
    REASON_MAC_FILES,
    REASON_NEW_BUILD,
    REASON_NO_FILES,
    REASON_UNFINISHED,
    update_refusal,
    SORT_LABELS,
    GamesConf,
    all_games,
    clear_detection_caches,
    detect_game_bitness,
    detect_renderer,
    game_install_root,
    install_verdict,
    session_appid,
    session_changes,
    sort_starts_descending,
    sorted_game_items,
    steam_game_metadata,
    steam_last_played,
)
from winsteam.tools_library import linux_steam_running
from winsteam.ui.icons import (
    icon_label, set_themed_icon, set_themed_pixmap, set_themed_svg, svg_icon,
    system_icon, themed_svg_icon,
)
from winsteam.logs import (LogViewer, OutputDialog, Runner,
                           failure_message, launch_writing_to)
from winsteam.ui.theme import apply_app_theme, color, set_tone
from winsteam.severity import CONFLICT
from winsteam.game_env.validation import (
    LAYER_SWITCHES,
    EnvIssue,
    FALSE_VALUES as ENV_FALSE_VALUES,
    GameGpu,
    Renderer,
    effective_environment_values,
    parse_environment,
    serialize_environment_entries,
    validate_environment,
)
import winsteam.display as display
from winsteam.vulkan_layers import installed_layers
from winsteam.settings.dialog import SettingsDialog
from winsteam.settings.ui import SELECT_WINELAND
from winsteam.settings.services import (
    clear_needs_setup, needs_first_time_setup, normalize_prefix_root,
    windows_client_installed, register_prefix, reset_kept_client,
    restore_backup_interactively,
)
from winsteam.ui.wizard import SetupWizard
from winsteam.renderer.ui import (
    RendererContext,
    RendererCompatibilityPanel,
    RendererWarningsPanel,
)
from winsteam.renderer.options import RENDERER_LABELS, environment_enabled
from winsteam.game_env.ui import (
    EnvironmentContext,
    EnvironmentWarningsPanel,
    GameEnvironmentPanel,
    confirm_launch_issues,
)
from winsteam.ui.widgets import (
    choose_close_action,
    choose_gpu_alignment,
    config_not_saved,
    confirm_hdr_outputs,
)

DIR = env.home
GAME_SH = DIR / "winsteam-game.sh"
STOP_SCRIPT = DIR / "winsteam-stop.sh"
# Log directory files that hold the output of the two commands that outlive this window.
GAME_RUN_LOG = "winsteam-launcher-game.log"
CLIENT_RUN_LOG = "winsteam-launcher-client.log"


def _games_conf() -> Path:
    """The per-game settings file, read live so a config reload takes effect."""
    return env.games_conf



# The note on the GPU row offered to a game with no saved GPU, and the role for the row's text.
OFFERED_GPU_NOTES = {
    "interface": "the Steam interface's GPU",
    "overrides": "named by Steam's Flatpak overrides",
}
GPU_ROW_TEXT = Qt.ItemDataRole.UserRole + 1

# No "auto" entry: detection selects the matching real renderer.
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


def hdr_output_problems(names, outputs) -> list[str]:
    """One sentence for each of `names` the HDR switch will pass over."""
    rows = {o.name: o for o in outputs}
    driven = display.desktop_outputs(list(outputs))
    problems = []
    for name in names:
        row = rows.get(name)
        if row is None:
            problems.append(f"HDR output {name} is not among the outputs this "
                            f"desktop reports "
                            f"({', '.join(sorted(rows)) or 'none detected'}). "
                            "The HDR switch will do nothing and the game will "
                            "run in SDR.")
            continue
        reason = display.hdr_skip_reason(row, driven)
        if reason:
            problems.append(f"HDR output {name} {reason}. The HDR switch will "
                            "do nothing and the game will run in SDR.")
    return problems


# Per games.install_verdict() reason: the banner under the title and the dialog Play raises.
UPDATE_TEXTS = {
    REASON_LINUX_FILES: (
        "This game still has its Linux files, so it cannot start here yet. "
        "Open Windows Steam and let it update the game, then press Refresh.",
        update_refusal(REASON_LINUX_FILES)),
    REASON_MAC_FILES: (
        "This game still has its macOS files, so it cannot start here yet. "
        "Open Windows Steam and let it update the game, then press Refresh.",
        update_refusal(REASON_MAC_FILES)),
    REASON_NEW_BUILD: (
        "Steam has a newer build of this game than the one installed, and "
        "Windows Steam has not installed it yet. Open Windows Steam and let "
        "it update the game, then press Refresh.",
        update_refusal(REASON_NEW_BUILD)),
    REASON_UNFINISHED: (
        "Steam has not finished installing this game. Open Windows Steam "
        "and let the download finish, then press Refresh.",
        update_refusal(REASON_UNFINISHED)),
    REASON_NO_FILES: (
        "This game's files are not in the library any more: another Steam "
        "client removed them. Open Windows Steam and let it download the "
        "game again, then press Refresh.",
        update_refusal(REASON_NO_FILES)),
}


def update_texts(reason: str) -> tuple[str, str]:
    """(banner, dialog) for a game that is installed and cannot start yet."""
    return UPDATE_TEXTS.get(reason, UPDATE_TEXTS[REASON_LINUX_FILES])


def renderer_overrides_detection(detected: str, selected: str) -> bool:
    """Return whether a renderer is a meaningful detection override."""
    if not detected or not selected or selected == detected:
        return False
    return not {detected, selected} <= {"d7vk", "dxwrapper"}


def changed_settings_question(name: str, changes: list[str] | None) -> str:
    """The restart question for a session its own game's settings may have outgrown, or ""."""
    if changes is None:
        return ("Windows Steam is running without a record of the settings "
                f"it was started with, so whether <b>{name}</b>'s settings "
                "changed since cannot be told.<br><br>A game inherits the "
                "client's environment, which is fixed once the client "
                "starts.<br><br>Restart Steam with them?")
    if not changes:
        return ""
    return (f"<b>{name}</b>'s settings changed since Steam started. Restart "
            f"Steam with them?<br><br>Changed: {', '.join(changes)}.")


# The setup gate's text, by state.
GATE_TEXT_NEW = ("No Windows Steam client was found yet. Setup builds the wine "
                 "prefix and installs the client. You choose which steps to "
                 "run.")
GATE_TEXT_KEPT = ("WinSteam was reset, but the wine prefix below still holds "
                  "the Windows Steam client. Run setup to set WinSteam up on "
                  "it again (steps already done are skipped), or use the "
                  "prefix as it is. Settings you backed up can be restored "
                  "from here.")

class Launcher(QMainWindow):
    # Carries the compositor query's (rows, backend) from the worker thread to the main thread.
    _outputs_ready = pyqtSignal(object)  # type: ignore[call-arg]

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("WinSteam Launcher")
        self.resize(1180, 780)
        self.conf = GamesConf(_games_conf())
        self.game_metadata = steam_game_metadata()
        self.games = all_games(self.game_metadata)
        self.last_played = steam_last_played()
        self._sort_mode = "alphabetical"
        self._sort_descending = False
        self.current: str | None = None
        self.proc: Runner | None = None
        self._auto_renderer: Renderer = ""
        self._no_windows_build = False
        self._loading_renderer = False
        self._loading_game = False
        self._force_stop_process: Runner | None = None
        self._restart_for_gpu_alignment = False
        # Set by the steps that use them: client start, game launch, the GPU question, close.
        self._client_runner: Runner | None = None
        self._proc_game = ""
        self._offered_why = ""
        self._stopped_for_close = False
        self._close_when_stopped = False
        # Widgets built further down; declared so slots firing during construction can test None.
        self.env_panel: GameEnvironmentPanel = None  # type: ignore[assignment]
        self.compatibility: RendererCompatibilityPanel = None  # type: ignore[assignment]
        self.renderer_warnings: RendererWarningsPanel = None  # type: ignore[assignment]
        self.toast: Toast = None  # type: ignore[assignment]
        self._gate_sub: QLabel = None  # type: ignore[assignment]
        self.gate_path: QLabel = None  # type: ignore[assignment]
        # Per-refresh caches. For the three below, None means not computed yet.
        self._install_states: dict[str, tuple[InstallState, str]] = {}
        self._art_icons: dict[tuple[str, bool, bool], QIcon | None] = {}
        self._layers: frozenset[str] | None = None
        self._sandbox: winsteam.flatpak.SandboxEnvironment | None = None
        self._offered_gpu: str | None = None
        self._default_gpu = ""
        self.hdr_backend = "none"
        # What the warning line says about a session that is not a Wayland desktop.
        self.session_note = display.session_advice()
        # The rows the desktop reported, None until its answer arrives.
        self.outputs: list[display.Output] | None = None
        self._hdr_want: list[str] = []
        self._not_installed = False
        self._needs_update = False
        self._update_reason = ""
        # The newer Wineland build the update check found, "" until it does.
        self._update_tag = ""
        self._outputs_ready.connect(self._on_outputs_ready)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self.build_library_pane())

        right = self.build_game_editor()
        # The editor is taller than most windows, so the pane itself scrolls.
        rscroll = QScrollArea()
        rscroll.setWidget(right)
        rscroll.setWidgetResizable(True)
        rscroll.setFrameShape(QFrame.Shape.NoFrame)
        rscroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        # With no game selected the editor would act on nothing, so the empty state shows.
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
        self._start_output_load()
        self.refill()
        if self.conf.unreadable:
            self.toast.show_message(
                f"Could not read {self.conf.path}: {self.conf.unreadable}. "
                "No game shows its saved settings.", 10000, "warn")
        QTimer.singleShot(1500, self.check_for_update)
        self._session_timer = QTimer(self)
        self._session_timer.timeout.connect(self.refresh_force_stop_button)
        self._session_timer.start(1500)
        self.refresh_force_stop_button()
        self._follow_earlier_launch()
        self.show_gate()

    def build_library_pane(self) -> QWidget:
        """The left pane: brand, client controls, filter and game list."""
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
            # A missing logo must never stop the window from coming up.
            bf = QFont(); bf.setPointSize(15); bf.setBold(True)
            brand.setFont(bf)
            set_tone(brand, "accent")
            brand.setText("WinSteam")
        brand.setContentsMargins(0, 4, 0, 4)
        lv.addWidget(brand)

        # Starting the client is not per game, so it sits above the library; two lines fit narrow.
        self.client_btn = QPushButton(
            "  Launch Windows Steam\n(No specific games, client only)")
        set_themed_icon(self.client_btn, "play", 16, "accent_text")
        # Same accent styling as "Save & Launch Game": both start something.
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
        # No menu bar: one cog opens Settings, which holds every maintenance and update action.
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

        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter games...")
        self.filter.textChanged.connect(self.refill)
        lv.addWidget(self.filter)

        sort_row = QHBoxLayout()
        self.sort_btn = QPushButton()
        self.sort_btn.setIcon(system_icon("view-sort"))
        self.sort_menu = QMenu(self.sort_btn)
        self.sort_actions = {}
        for mode, label in SORT_LABELS.items():
            action = QAction(label, self.sort_menu)
            self.sort_menu.addAction(action)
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
        return left


    def build_game_editor(self) -> QWidget:
        """The right pane: the per-game editor stack of three sub-panes."""
        right = QWidget()
        right.setObjectName("pane")
        rv = QVBoxLayout(right)
        rv.setContentsMargins(12, 10, 12, 10)
        rv.setSpacing(8)

        self.editor_split = QSplitter(Qt.Orientation.Vertical)
        self.editor_split.setChildrenCollapsible(False)
        self.editor_split.setHandleWidth(6)
        self.editor_split.addWidget(self._build_editor_upper())
        self.editor_split.addWidget(self._build_editor_configuration())
        self.editor_split.addWidget(self._build_editor_runlog())
        self.editor_split.setStretchFactor(0, 2)
        self.editor_split.setStretchFactor(1, 2)
        self.editor_split.setStretchFactor(2, 1)
        self.editor_split.setSizes([360, 300, 130])
        rv.addWidget(self.editor_split, 1)
        return right

    def _build_editor_upper(self):
        """The scrolling per-game form: banner, title, warnings and fields."""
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
        # A list, so HDR can be on for several monitors at once; only HDR-capable outputs show.
        self.hdr = QListWidget()
        self.hdr.setMaximumHeight(84)
        self.hdr.itemChanged.connect(self._hdr_ticks_changed)
        # The GPUs actually present; there is no blank entry, so a choice is always made.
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

        # Combo and note share one row; the note takes the remaining width and wraps within it.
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
        return upper_scroll

    def _build_editor_configuration(self):
        """The environment tabs and the revert/save/launch button row."""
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
        return configuration

    def _build_editor_runlog(self):
        """The launch-output pane at the bottom of the editor stack."""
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
        return run_log

    def refresh_library(self) -> None:
        """Re-read the libraries and every game's state: Steam changes them outside this window."""
        keep = self.current
        self.reload_game_data()
        clear_detection_caches()
        # Flatpak overrides change outside this window too.
        self._sandbox = None
        # A layer can be installed while the launcher is open too.
        self._layers = None
        # The overrides are half of what a game with no saved GPU is offered.
        self._offered_gpu = None
        self.refill()
        self._restore_current_game(keep)
        self.toast.show_message(f"Re-scanned {len(self.games)} games", 4000, "good")

    def reload_game_data(self) -> None:
        self.game_metadata = steam_game_metadata()
        self.games = all_games(self.game_metadata)
        self.last_played = steam_last_played()
        # Install state and header art per game, computed once per refresh, not per keystroke.
        self._install_states = {}
        self._art_icons = {}


    def set_sort_mode(self, mode):
        if mode not in SORT_LABELS:
            return
        if mode != self._sort_mode:
            self._sort_descending = sort_starts_descending(mode)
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
        """Put the editor back on the game that was open, and reload it."""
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

    def build_empty_state(self) -> QWidget:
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

    # Artwork
    def refresh_icons(self):
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.icon().isNull():
                ic = art_icon(it.data(Qt.ItemDataRole.UserRole))
                if ic:
                    it.setIcon(ic)
        if self.current:
            self.show_banner(self.current)

    def show_banner(self, appid) -> None:
        enabled = read_config().get("WINSTEAM_SHOW_GAME_BANNER", "1") == "1"
        self.banner.setVisible(enabled)
        if not enabled:
            self.banner.clear()
            return
        try:
            p = art_module.art_path(appid, "header")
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
        self.gpu.clear()
        try:
            rows = gpumod.gpus()
            disp = gpumod.display_gpu()
        except Exception:
            rows, disp = [], None
        self._default_gpu = ""
        for g in rows:
            label = f"{g.vendor}  {g.pci_id}  ({g.card}"
            if g.driver:
                label += ", " + g.driver
            label += ")"
            if disp and g.card == disp.card:
                label += "   drives your display"
                self._default_gpu = g.card
            self.gpu.addItem(label, g.card)
        if not rows:
            self.gpu.addItem("no GPU detected", "")
            self.gpu.setEnabled(False)

    # Population
    def _query_outputs(self):
        """(rows, backend) from the compositor; touches no widgets, so safe off the main thread."""
        try:
            rows = list(display.outputs())
        except Exception:
            rows = []
        return rows, display.backend()

    def _apply_outputs(self, result):
        """Populate the HDR list from a query result. Main thread only."""
        rows, backend = result
        self.hdr.clear()
        self.outputs = list(rows)
        # A connected output the desktop shows nothing on is listed the way an unplugged one is.
        driven = display.desktop_outputs(rows)
        unused = {
            o.name for o in rows
            if o.connected and driven is not None and o.name not in driven}
        for o in rows:
            if not o.connected and not o.hdr_capable:
                continue
            label = o.name
            if not o.connected:
                label += "  (not connected)"
            elif o.name in unused:
                label += "  (not used by the desktop)"
            elif not o.hdr_capable:
                label += "  (no HDR support)"
            elif o.eotf:
                label += "  (" + "/".join(o.eotf) + ")"
            it = QListWidgetItem(label)
            it.setData(Qt.ItemDataRole.UserRole, o.name)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Unchecked)
            if (not (o.connected and o.hdr_capable)
                    or o.name in unused):
                it.setForeground(QBrush(QColor(color("disabled"))))
            self.hdr.addItem(it)
        self.hdr_backend = backend

    def _start_output_load(self):
        """Query the outputs on a worker thread so a stalled compositor cannot delay the window."""
        def work():
            result = self._query_outputs()
            try:
                self._outputs_ready.emit(result)
            except RuntimeError:
                pass  # the window was closed before the query returned

        threading.Thread(target=work, daemon=True).start()

    def _on_outputs_ready(self, result):
        self._apply_outputs(result)
        # A game selected before the outputs arrived gets its saved HDR selection now.
        if self.current and not self._loading_game:
            self._check_hdr_outputs(self._hdr_want)

    def refill(self, _text=None) -> None:
        """Fill the game list; _text takes the string filter.textChanged emits."""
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
        for appid, (name, installdir) in ordered_games:
            if want and want not in name.lower() and want not in appid:
                continue
            # Remembered until the next refresh: install_verdict walks the install tree.
            states = self._install_states
            verdict = states.get(appid)
            if verdict is None:
                verdict = states[appid] = install_verdict(
                    installdir, self.game_metadata)
            state, reason = verdict
            # Hides only games that are not installed: one awaiting its update is one to act on.
            if self.installed_only.isChecked() and state == MISSING:
                continue
            it = self._game_list_item(appid, name, state, reason)
            self.list.addItem(it)
            if appid == selected_appid:
                self.list.setCurrentItem(it)
            shown += 1
        self.list.blockSignals(False)
        self.count_lbl.setText(f"{shown} of {len(self.games)} games")

    def _game_list_item(self, appid, name, state, reason):
        """One library row, coloured for its install state; `reason` is a REASON_* or empty."""
        needs = state == NEEDS_UPDATE
        gone = state == MISSING
        # Needs-update stands out in orange because it needs action; not-installed recedes.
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
            it.setToolTip(f"appid {appid}\n" + update_texts(reason)[0])
        elif gone:
            it.setForeground(QBrush(QColor(color("disabled"))))
            it.setToolTip(f"appid {appid}\nNot installed. Install it in "
                          "Windows Steam, then press Refresh.")
        else:
            it.setToolTip(f"appid {appid}")
        return it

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
        self._select_stored_gpu(vals.get("GPU", ""))

        det = detect_renderer(appid)
        self._no_windows_build = (det == renderer_detect.NO_WINDOWS_BUILD)
        self._auto_renderer = "" if self._no_windows_build else det
        stored_renderer = vals.get("RENDERER", "")
        show = stored_renderer or self._auto_renderer
        self._loading_renderer = True
        # -1 when nothing is detected or stored, so the combo implies no choice.
        self.renderer.setCurrentIndex(self.renderer.findData(show) if show else -1)
        self._loading_renderer = False
        self.renderer_hint()

        self.uimode.setCurrentIndex(
            max(0, self.uimode.findData(vals.get("UIMODE", "") or "desktop")))
        want = [x.strip() for x in vals.get("HDR", "").split(",") if x.strip()]
        self._hdr_want = want
        self._check_hdr_outputs(want)

        self.env_panel.load(self._environment_context(), vals.get("ENV", ""))
        self.validate_environment_rows()
        self._load_renderer_compatibility(reset=True)
        self.check_warnings(appid, installdir, want)

    def _select_stored_gpu(self, stored):
        """Select the saved GPU, mapping legacy amd/nvidia/auto onto a card."""
        # A stored value that names no real card still selects a sensible one, not the first.
        stored = (stored or "").strip()
        idx = self.gpu.findData(stored)
        if idx < 0 and stored and stored != "auto":
            g = gpumod.resolve(stored)
            if g:
                idx = self.gpu.findData(g.card)
        if idx < 0:
            offered = self._game_gpu_default()
            idx = self.gpu.findData(offered)
            self._note_offered_row(offered, self._offered_why)
        self.gpu.setCurrentIndex(max(0, idx))

    def _game_gpu_default(self):
        """The card a game with no saved GPU opens on, worked out once per refresh."""
        cached = self._offered_gpu
        if cached is None:
            why = ""
            try:
                device, why = gpumod.offered_game_gpu(
                    cef_interface_gpu(read_config()))
            except OSError:
                device = None
            cached = device.card if device else self._default_gpu
            self._offered_gpu = cached
            # What chose it, for the note on the row.
            self._offered_why = why
        return cached

    def _note_offered_row(self, card, why):
        """Note on the offered GPU's row why it was chosen; other rows get their own text back."""
        note = OFFERED_GPU_NOTES.get(why, "")
        for i in range(self.gpu.count()):
            base = self.gpu.itemData(i, GPU_ROW_TEXT)
            if base is None:
                base = self.gpu.itemText(i)
                self.gpu.setItemData(i, base, GPU_ROW_TEXT)
            if note and self.gpu.itemData(i) == card:
                self.gpu.setItemText(i, base + "   " + note)
            else:
                self.gpu.setItemText(i, base)

    def _check_hdr_outputs(self, want):
        """Check the wanted outputs, keeping any that are not detected now."""
        have = {self.hdr.item(i).data(Qt.ItemDataRole.UserRole): i
                for i in range(self.hdr.count())}
        # A configured output that is not detected now is kept, so Save does not erase it.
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

    # First-run gate
    def build_welcome(self) -> QWidget:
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
        sub = QLabel(GATE_TEXT_NEW)
        sub.setWordWrap(True)
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # A fixed width, not a maximum: a centred wrapped label needs it to know its height.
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
        # After a reset that kept the prefix: the way back to its client without setup.
        keep = QPushButton("Use this prefix as it is")
        keep.setObjectName("copy")
        keep.clicked.connect(self.use_prefix_as_is)
        self._gate_keep = keep
        v.addWidget(keep, alignment=Qt.AlignmentFlag.AlignCenter)
        v.addSpacing(10)
        # Settings cannot be reached from here, so a backup is restored from the gate itself.
        restore = QPushButton("Restore a backup...")
        restore.setFlat(True)
        set_tone(restore, "accent")
        restore.setCursor(Qt.CursorShape.PointingHandCursor)
        restore.clicked.connect(self.restore_backup)
        v.addWidget(restore, alignment=Qt.AlignmentFlag.AlignCenter)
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
        # Heights are set once the window is shown, when the stylesheet's font is in effect.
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

    def show_gate(self) -> bool:
        ready = not needs_first_time_setup()
        self.stack.setCurrentIndex(1 if ready else 0)
        if not ready:
            kept = reset_kept_client()
            self._gate_sub.setText(GATE_TEXT_KEPT if kept else GATE_TEXT_NEW)
            self._gate_keep.setVisible(kept)
            self.gate_path.setText(f"Looking in: {env.prefix_root}")
            # The path just changed, so its wrapped height may have too.
            QTimer.singleShot(0, self._fit_gate_text)
        return ready

    def locate_prefix(self) -> None:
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
        try:
            register_prefix(root)
        except (OSError, ValueError) as error:
            config_not_saved(self, error)
            return
        self.reload_env(f"Registered prefix: {root}")

    def use_prefix_as_is(self):
        """Leave the gate for the client a reset left in the prefix."""
        try:
            register_prefix(env.prefix_root)
        except (OSError, ValueError) as error:
            config_not_saved(self, error)
            return
        self.reload_env(f"Using the prefix at {env.prefix_root}")

    def restore_backup(self):
        if restore_backup_interactively(self):
            self.reload_env()

    def reload_env(self, note="") -> None:
        keep = self.current
        env.reload()
        # Settings may have changed how the Steam interface is drawn, which decides the offered GPU.
        self._offered_gpu = None
        self.reload_game_data()
        # Detection is answered from the libraries, which just moved with the environment.
        clear_detection_caches()
        self.refill()
        self._restore_current_game(keep)
        if self.show_gate() and note:
            self.toast.show_message(note, 6000, "good")
        elif note:
            QMessageBox.information(self, "Prefix registered", note)

    def open_settings(self) -> None:
        dialog = SettingsDialog(self)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        action = dialog.post_action
        if accepted:
            self.reload_env()
            if self.current:
                self._refresh_environment_panel()
        # The user asked to run setup from within settings.
        if action == "open-wizard":
            self.open_setup()

    def open_setup(self) -> None:
        wizard = SetupWizard(self)
        wizard.exec()
        # Only a finished install with a working client ends the gate; a kept prefix has one too.
        if wizard.installed_ok and windows_client_installed():
            clear_needs_setup()
        self.reload_env()

    # Wineland updates
    def check_for_update(self):
        self._upd = Runner(self, on_finished=self._update_checked)
        self._upd.start("sh", [str(env.home / "winsteam-update.sh"), "check"])

    def _update_checked(self, _ok, _code, _ran_for, text):
        m = re.search(r"newer release available:\s*(\S+)", text)
        # With no build installed the newest one is setup's to install, not an update.
        fresh = re.search(r"^\s*installed:\s*<none>\s*$", text, re.M)
        self._update_tag = m.group(1) if m and not fresh else ""
        self.show_wineland_update_notice()

    # Renderer
    def _mark_override(self):
        """Tint the combo when the engine is not the detected one."""
        selected = self.renderer.currentData() or ""
        if renderer_overrides_detection(self._auto_renderer, selected):
            set_tone(self.renderer, "warning")
        else:
            set_tone(self.renderer, "")

    def renderer_changed(self, _index=None) -> None:
        if self._loading_renderer:
            self.renderer_hint()
            return
        chosen = self.renderer.currentData() or ""
        auto = self._auto_renderer
        effective = chosen or auto
        if renderer_overrides_detection(auto, effective):
            # Deferred a turn: a modal dialog run while the combo popup closes can close the window.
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

    def renderer_hint(self, _index=None) -> None:
        r = self.renderer.currentData() or ""
        auto = self._auto_renderer
        if self._no_windows_build:
            # Known from the tree alone: none of its files is a Windows program.
            txt = ("This game has no Windows files yet, so its engine cannot "
                   "be detected. Update it in Windows Steam and press "
                   "Refresh.")
        elif r == "":
            # Nothing selected means detection found nothing: there is no "auto" entry.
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
        return environment_enabled(
            self._effective_env_pairs().get("PROTON_DXVK_SAREK"))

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

    def _environment_context(self):
        app_config = read_config()
        return EnvironmentContext(
            renderer=self.renderer.currentData() or self._auto_renderer,
            vendor=self._game_gpu_vendor(),
            global_text=app_config.get("WINSTEAM_GLOBAL_ENV", ""),
            allow_custom=app_config.get(
                "WINSTEAM_ALLOW_CUSTOM_ENV", "0") == "1",
            show_unsupported=app_config.get(
                "WINSTEAM_SHOW_UNSUPPORTED_ENV", "0") == "1",
        )

    def _refresh_environment_panel(self):
        if self._loading_game or self.env_panel is None:
            return
        self.env_panel.load(self._environment_context())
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

    def open_game_folder(self) -> None:
        """Open the installed tree WinSteam writes per-game files into, in the file manager."""
        appid = self.current
        if appid is None:
            return    # the button is on the editor, shown with a game only
        if self._not_installed:
            QMessageBox.warning(
                self, "Game not installed",
                "This game is not installed, so it has no folder here "
                "yet.\n\nInstall it in Windows Steam, then press Refresh.")
            return
        installdir = self.games.get(appid, ("", ""))[1]
        opened, message = open_directory(game_install_root(installdir))
        if not opened:
            QMessageBox.warning(self, "Cannot open the game folder", message)

    def check_warnings(self, appid, installdir, hdr_outputs) -> None:
        # One walk of the install tree, with the client's record of each depot's platform.
        state, reason = install_verdict(installdir, self.game_metadata)
        self._needs_update = state == NEEDS_UPDATE
        self._update_reason = reason if self._needs_update else ""
        self._not_installed = state == MISSING
        self._show_warnings(hdr_outputs)

    def _show_warnings(self, hdr_outputs):
        msgs = self._warning_messages(hdr_outputs)
        self.warn.setText("\n".join(msgs) if msgs else "")
        self.warn_box.setVisible(bool(msgs))
        self._style_warning_box()

    def _ticked_hdr_outputs(self):
        return [self.hdr.item(i).data(Qt.ItemDataRole.UserRole)
                for i in range(self.hdr.count())
                if self.hdr.item(i).checkState() == Qt.CheckState.Checked]

    def _hdr_ticks_changed(self, _item=None):
        """Refresh the warning under the title when an HDR tick changes."""
        if self._loading_game or not self.current:
            return
        self._show_warnings(self._ticked_hdr_outputs())

    def _warning_messages(self, hdr_outputs):
        """The install-state and HDR warnings for the current game."""
        msgs = []
        if self._not_installed:
            msgs.append("This game is not installed. Install it in Windows "
                        "Steam and press Refresh. Its settings are kept here "
                        "and will apply once it is.")
        if self._needs_update:
            msgs.append(update_texts(self._update_reason)[0])
        msgs.extend(hdr_output_problems(hdr_outputs or [], self.outputs or []))
        if hdr_outputs and self.hdr_backend in ("none", "gnome"):
            msgs.append("HDR is selected, but this desktop has no supported way "
                        "to switch it from a script. Turn HDR on in your "
                        "display settings before launching.")
        if self.session_note:
            msgs.append(self.session_note)
        return msgs

    def _style_warning_box(self):
        """Weight the warning banner and buttons for the current game state."""
        # The blocking warning gets a filled orange bar; an advisory stays quiet.
        if self._needs_update:
            set_tone(self.warn_box, "warning-banner")
            self.warn_box.setContentsMargins(12, 9, 12, 9)
            set_themed_pixmap(self.warn_icon, "warning", 17, "accent_text")
        else:
            set_tone(self.warn_box, "warning")
            self.warn_box.setContentsMargins(0, 2, 0, 2)
            set_themed_pixmap(self.warn_icon, "warning", 15, "warning")
        # An update keeps the launch button, disabled; a game not installed hides both buttons.
        self.launch_btn.setVisible(not self._not_installed)
        self.folder_btn.setVisible(not self._not_installed)
        self.launch_btn.setEnabled(not self._needs_update)
        self.launch_btn.setToolTip(
            "This game has to finish updating in Windows Steam first."
            if self._needs_update else "")

    # Environment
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
            device = gpumod.resolve(self.gpu.currentData() or "")
            return device.vendor if device else ""
        except OSError:
            return ""

    def _game_gpu_profile(self):
        """What the GPU profile sets for the selected GPU, for the sandbox check to compare with."""
        selector = self.gpu.currentData() or ""

        def agrees(key, value):
            try:
                return gpumod.pin_agrees(selector, key, value)
            except OSError:
                return False

        try:
            exports = gpumod.env_for(selector)
        except OSError:
            exports = {}
        return GameGpu(exports, agrees,
                       scripted=bool(gpumod.profile_script()))

    def environment_issues(self) -> list[EnvIssue]:
        renderer = self.renderer.currentData() or self._auto_renderer
        entries = self._environment_entries()
        effective = effective_environment_values(entries)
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
            installed_layers=self._installed_layers(),
            game_gpu=self._game_gpu_profile(),
        )
        return self._game_environment_syntax_issues() + issues

    def _installed_layers(self):
        """Which layer switches have a layer behind them, probed once per refresh."""
        cached = self._layers
        if cached is None:
            cached = frozenset(installed_layers(LAYER_SWITCHES))
            self._layers = cached
        return cached

    def _sandbox_environment(self):
        """What the Steam Flatpak does to the environment, read once per refresh."""
        cached = self._sandbox
        if cached is None:
            if env.flatpak:
                app = env.flatpak_app
                cached = winsteam.flatpak.sandbox_environment(
                    app, metadata=winsteam.flatpak.read_metadata(app)
                )
            else:
                cached = winsteam.flatpak.SandboxEnvironment()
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
            if any(issue.severity == CONFLICT
                   for issue in [*issues, *renderer_issues])
            else color("unknown")
        )
        self.env_tabs.setTabIcon(index, svg_icon("warning", 15, issue_color))
        self.env_tabs.tabBar().setTabTextColor(index, QColor(issue_color))

    def validate_environment_rows(self, _item=None) -> list[EnvIssue]:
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
        return issues

    def collect_game_values(self) -> dict[str, str]:
        vals: dict[str, str] = {}
        if self.name.text().strip():
            vals["NAME"] = self.name.text().strip()
        vals["ENV"] = serialize_environment_entries(self._game_environment_entries())
        vals["HDR"] = ",".join(self._ticked_hdr_outputs())
        vals["GAMEMODE"] = "1" if self.gamemode.isChecked() else "0"
        vals["ARGS"] = self.args.text().strip()
        vals["PRELAUNCH"] = self.prelaunch.text().strip()
        vals["POSTLAUNCH"] = self.postlaunch.text().strip()
        vals["GPU"] = self.gpu.currentData() or ""
        vals["RENDERER"] = self.renderer.currentData() or ""
        vals["UIMODE"] = self.uimode.currentData() or "desktop"
        return vals

    def save(self) -> bool:
        if not self.current:
            return False
        self.conf.put(self.current, self.collect_game_values())
        try:
            self.conf.save()
            self.compatibility.save()
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Could not save", str(error))
            return False
        self.toast.show_message("Settings saved", 3500, "good")
        return True

    # Status
    def show_wineland_update_notice(self) -> None:
        """Show the toast for a newer Wineland build, when the update check found one."""
        # The notice names Settings because that is the one place a build is installed.
        if self._update_tag:
            self.toast.show_message(
                f"Wineland update available: {self._update_tag}. Settings "
                f"\u2192 {SELECT_WINELAND} installs it.", 8000, "warn")

    def refresh_force_stop_button(self) -> None:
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

    def force_stop_steam(self) -> None:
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

        self._force_stop_process = Runner(
            self, on_finished=self._force_stop_finished)
        self._force_stop_process.start(
            "/bin/sh", [str(STOP_SCRIPT), "--force"]
        )
        self.refresh_force_stop_button()

    def _force_stop_finished(self, _ok, code, _ran_for, text):
        output = text.strip()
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

    # Launching
    def launch_client(self) -> None:
        """Start the client exactly as the desktop entry does: the script and nothing added."""
        script = env.home / "run-winsteam-safe.sh"
        if not script.is_file():
            QMessageBox.warning(self, "Not found", f"{script} is missing.")
            return
        if steam_client_running():
            QMessageBox.information(self, "Already running",
                                    "The Windows Steam client is already running.")
            return
        # Output is kept: when the client fails to start, the reason is in it.
        self.out.clear()
        self.out.appendPlainText(f"$ {script}")
        # The wrapper outlives this window: it restarts the client when Steam asks for a restart.
        self._client_runner = Runner(
            self,
            on_output=lambda line: self.out.appendPlainText(line),
            on_finished=self._client_finished,
            log_path=env.log_dir / CLIENT_RUN_LOG)
        if not self._client_runner.start("sh", [str(script)],
                                         label="The Windows Steam client"):
            return
        self.toast.show_message("Starting Windows Steam\u2026", 6000)

    def _client_finished(self, ok, code, ran_for, output):
        if ok:
            self.out.appendPlainText(f"[client exited normally after {ran_for:.0f}s]")
            return
        runner = self._client_runner
        if runner is not None and runner.ended_by_stop:
            # Stopped on purpose (the wrapper ends with a signal), so no failure is reported.
            self.out.appendPlainText(f"[client stopped after {ran_for:.0f}s]")
            return
        summary, tail = failure_message(
            "The Windows Steam client", code, ran_for, output,
            log_path=env.log_dir / "winsteam-safe.log")
        self.out.appendPlainText(f"[failed: rc={code}]")
        self.toast.show_message("Windows Steam failed to start", 8000, "warn")
        OutputDialog(self, "Windows Steam did not start", summary, tail,
                     log_path=env.log_dir / "winsteam-safe.log").exec()

    # HDR advice
    def _effective_env_pairs(self):
        """Global environment with explicit per-game values taking priority."""
        return effective_environment_values(self._environment_entries())

    def _set_env(self, key, value):
        self.env_panel.set_assignment(key, value)

    def _advise_nvidia_hdr_layer(self, envs):
        """Advise on the vk-hdr-layer an old NVIDIA driver needs; False if the user cancelled."""
        v = display.nvidia_driver_version()
        ver = ".".join(str(x) for x in v) if v else "unknown"
        native = ".".join(str(x) for x in display.NVIDIA_HDR_NATIVE)
        preamble = (
            f"Your NVIDIA driver is {ver}, which is older than {native} "
            "and does not support HDR presentation on its own."
        )
        if not display.hdr_layer_installed():
            # No offer to set the variable: it would switch on a layer the loader cannot find.
            QMessageBox.warning(
                self, "The HDR layer is not installed",
                f"{preamble}\n\n"
                "The layer ENABLE_HDR_WSI switches on is not installed "
                "anywhere the Vulkan loader looks. Install the Vulkan HDR "
                "layer (the VK_hdr_layer project; distributions package it "
                "under names like vk-hdr-layer), or turn HDR off for this "
                "game, otherwise HDR will not reach it.")
            return True
        if envs.get("ENABLE_HDR_WSI") != "1":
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
        return True

    def confirm_hdr_launch(self) -> bool:
        """Advise on combinations that cannot give an HDR picture; False if the user cancels."""
        hdr_on = self._ticked_hdr_outputs()
        # A ticked output the switch will pass over is asked about, once the desktop has answered.
        if hdr_on and self.outputs is not None:
            problems = hdr_output_problems(hdr_on, self.outputs)
            if problems and not confirm_hdr_outputs(self, problems):
                return False
        envs = self._effective_env_pairs()

        # NVIDIA before native HDR WSI needs the layer, or the swapchain has nowhere to go.
        if hdr_on and display.nvidia_needs_hdr_layer():
            if not self._advise_nvidia_hdr_layer(envs):
                return False

        # The override without the monitor: the desktop is still SDR and tone-maps the game down.
        if not hdr_on and envs.get("DXVK_HDR") == "1":
            QMessageBox.information(
                self, "HDR is forced for the game but not on for the monitor",
                "DXVK_HDR=1 makes this game render HDR whatever the desktop "
                "says, but no HDR output is selected above. The game will "
                "render HDR and the desktop will map it back to SDR."
                "\n\nTick the monitors you want HDR on. The variable is not "
                "needed then: a launch with a monitor ticked sets it itself.")
        return True

    def _renderer_resolved(self):
        return bool(self.renderer.currentData() or self._auto_renderer)

    def ensure_gpu_alignment(self) -> bool:
        """Keep the game and accelerated Steam UI on one physical GPU; False stops the launch."""
        cfg = read_config()
        if cfg.get("WINSTEAM_CEF_MODE", "software") != "gpu":
            return True
        # Where acceleration cannot take effect the interface is software: nothing to align.
        if not cef_gpu_usable():
            return True

        # No interface GPU saved: the first one is picked and saved; winsteam-game.sh refuses.
        interface_selector = cfg.get("WINSTEAM_CEF_GPU", "").strip()
        if not interface_selector:
            devices = gpumod.gpus()
            if devices:
                interface_selector = gpumod.device_key(devices[0])
                try:
                    write_config({"WINSTEAM_CEF_GPU": interface_selector})
                except (OSError, ValueError) as error:
                    config_not_saved(self, error)
                    return False
        # Asked about the GPU the interface will be drawn on, the default included.
        if cef_cross_gpu(interface_selector):
            return True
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
        # Overrides that send the sandbox to another GPU than the game's beat that choice.
        alignment = choose_gpu_alignment(
            self, interface_label, game_label,
            gpumod.pinned_elsewhere(game_selector))
        if alignment == "use_game_for_interface":
            try:
                write_config({"WINSTEAM_CEF_GPU": gpumod.device_key(game_gpu)})
            except (OSError, ValueError) as error:
                config_not_saved(self, error)
                return False
            self._restart_for_gpu_alignment = steam_client_running()
            return True
        if alignment != "use_interface_for_game":
            return False

        index = self.gpu.findData(interface_gpu.card)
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

    def launch(self) -> None:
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
                update_texts(self._update_reason)[1])
            return
        # Refuse rather than guess: with no engine the overlay setup step does nothing.
        if not self._renderer_resolved():
            QMessageBox.warning(
                self, "Rendering engine unknown",
                "The rendering engine for this game could not be determined "
                "automatically, and none has been set.\n\nPick one in the "
                "Renderer box before launching, so the Steam overlay can be "
                "set up correctly for it.")
            self.renderer.setFocus()
            return
        if not self.ensure_gpu_alignment():
            return
        if not self.confirm_hdr_launch():
            return
        if not confirm_launch_issues(
            self, self.validate_environment_rows(), self.compatibility.issues()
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
        if steam_client_running() and not force:
            sid = session_appid()
            if sid != appid:
                if sid:
                    nm = self.games.get(sid, ("another game", ""))[0]
                    whose = ("Windows Steam is already running with the "
                             f"environment of <b>{nm}</b>.")
                else:
                    # Started on its own, with no game's settings; the launch script would refuse.
                    whose = ("Windows Steam is already running on its own, "
                             "without any game's settings.")
                ask = (f"{whose}<br><br>A game inherits the client's "
                       "environment, which is fixed once the client starts, so "
                       "launching now would run this game <b>without</b> its "
                       "settings.<br><br>Restart Steam with this game's "
                       "environment?")
            else:
                # Its own session, started before an edit, carries the settings as they were.
                ask = changed_settings_question(
                    self.games.get(appid, (appid, ""))[0] or appid,
                    session_changes(appid))
            if ask:
                if QMessageBox.question(
                        self, "Restart the Steam session?", ask,
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                ) != QMessageBox.StandardButton.Yes:
                    return
                force = "1"
        if force:
            # The restart ends the client this window started, so its runner is let go quietly.
            client = self._client_runner
            if client is not None:
                client.release()
        self.out.clear()
        self.out.appendPlainText(f"$ winsteam-game.sh {appid}")
        # A launch this one replaces is let go, not ended: it still owes its own teardown.
        previous = self.proc
        if previous is not None:
            previous.release()
        # The launch outlives this window: its exit trap turns HDR off and restores the GPU profile.
        self.proc = Runner(self, on_output=self.out.appendPlainText,
                           on_finished=self._game_finished,
                           log_path=env.log_dir / GAME_RUN_LOG)
        # Named in the question on closing while it comes up.
        self._proc_game = self.games.get(appid, (appid, ""))[0] or appid
        self.proc.start("sh", [str(GAME_SH), appid],
                        env_extra={"FORCE_RESTART": force} if force else None)

    def _game_finished(self, _ok, code, _ran_for, _text):
        self.out.appendPlainText(f"[exited rc={code}]")
        if code == 0:
            return
        # A non-zero exit is the game session script failing; the dialog says what went wrong.
        summary, tail = failure_message(
            "winsteam-game.sh", code, 999, self.out.toPlainText(),
            log_path=env.log_dir / "winsteam-game.log")
        OutputDialog(self, "The game session failed", summary, tail,
                     log_path=env.log_dir / "winsteam-game.log").exec()

    def _follow_earlier_launch(self):
        """Follow in the Run Log a launch that an earlier window started and that still runs."""
        log_path = env.log_dir / GAME_RUN_LOG
        pid = launch_writing_to(env.state / "session-owner", log_path)
        if pid is None:
            return
        runner = Runner(self, on_output=self.out.appendPlainText,
                        on_finished=self._earlier_launch_finished,
                        log_path=log_path)
        if not runner.adopt(pid):
            return
        self.proc = runner
        self.out.appendPlainText(
            "[a launch started from an earlier window is running; "
            "what it prints from now on]")
        self._open_session_game()

    def _open_session_game(self):
        """Open the game the running session was started for: its page holds the Run Log."""
        appid = session_appid()
        for index in range(self.list.count()):
            item = self.list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == appid:
                self.list.setCurrentItem(item)
                return

    def _earlier_launch_finished(self, *_result):
        # Its exit code went to the window that started it.
        self.out.appendPlainText("[the launch ended]")

    def _launch_coming_up(self):
        """Whether a launch this window started is still running; it outlives the window."""
        return any(runner is not None and runner.outliving
                   for runner in (self.proc, self._client_runner))

    def _coming_up_name(self):
        """What the launch still coming up starts: the game's name, or "" for the client alone."""
        proc = self.proc
        if proc is not None and proc.outliving:
            return self._proc_game or "a game"
        return ""

    def closeEvent(self, event) -> None:
        if self._stopped_for_close:
            event.accept()
            return
        if self._close_when_stopped:
            # The stop the close question started is still running; the window closes when it ends.
            event.ignore()
            return
        running = winsteam_session_running()
        if not (running or self._launch_coming_up()):
            event.accept()
            return

        if running:
            action = choose_close_action(self)
        else:
            action = choose_close_action(
                self, starting=self._coming_up_name())
        if action == "close":
            event.accept()
            return
        event.ignore()
        if action == "force":
            self._stop_then_close()

    def _stop_then_close(self):
        """Force Kill Steam from the close question: stop in the background, then close."""
        if not STOP_SCRIPT.is_file():
            self._could_not_stop_for_close(
                f"The stop command is missing: {STOP_SCRIPT}")
            return
        self._close_when_stopped = True
        running = self._force_stop_process
        if running is not None:
            # The button's stop is already under way: close when it ends.
            running.on_finished = self._close_stop_finished
        else:
            self._force_stop_process = Runner(
                self, on_finished=self._close_stop_finished)
            self._force_stop_process.start(
                "/bin/sh", [str(STOP_SCRIPT), "--force"])
        self.refresh_force_stop_button()
        self.toast.show_message(
            "Force stopping Steam\u2026 WinSteam closes when it has stopped.",
            8000)

    def _close_stop_finished(self, _ok, code, _ran_for, text):
        self._force_stop_process = None
        self._close_when_stopped = False
        self.refresh_force_stop_button()
        if code == 0:
            self._stopped_for_close = True
            self.close()
            return
        self._could_not_stop_for_close(
            text.strip()[-1500:] or "The force-stop command failed.")

    def _could_not_stop_for_close(self, detail):
        QMessageBox.warning(
            self,
            "Could not stop Windows Steam",
            "Windows Steam could not be stopped, so WinSteam will remain "
            f"open.\n\n{detail}",
        )



def main(argv: list[str]) -> int:
    # A custom excepthook stops PyQt aborting the process when an exception escapes a slot.
    def hook(exc_type, exc, tb):
        traceback.print_exception(exc_type, exc, tb)
    sys.excepthook = hook

    app = QApplication(argv)
    app.setApplicationName("WinSteam")
    apply_app_theme(app, read_config())

    # setDesktopFileName gives the Wayland task bar its icon; setWindowIcon covers X11.
    app.setDesktopFileName("winsteam-launcher")
    mark = env.home / "winsteam-mark.svg"
    icon = themed_svg_icon(mark) if mark.is_file() else QIcon.fromTheme("winsteam")
    if mark.is_file():
        app.setProperty("winsteam-app-icon-svg", str(mark))
    if not icon.isNull():
        app.setWindowIcon(icon)
    w = Launcher()
    w.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
