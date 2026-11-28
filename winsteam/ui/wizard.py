"""The first-run wizard: a guided install rather than a wall of checkboxes.

DESIGN
------
One idea per screen, a rail on the left showing how much is left, and a Next
button that is disabled until the screen's question is actually answered. The
steps are ordered so that nothing destructive or slow happens until every
choice has been made:

    1  what WinSteam is, and what it is for
    2  how it relates to your existing Steam (must be acknowledged)
    3  which Proton build
    4  where the wine prefix goes
    5  which Steam install and library folders to use
    6  what to install
    7  Flatpak permissions          (only shown when Steam is a Flatpak)
    8  install, with live progress
    9  sign in
    10 done

Step 7 sits immediately before the install because it can only be computed once
the prefix location and library folders are known, and the install is the first
thing that actually needs those paths to be reachable.

Every choice is written to the same config file the Settings window reads, so
what the user picks here is what they see afterwards.
"""
import os
import re
import subprocess
from html import escape
from pathlib import Path

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QFont, QGuiApplication
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QStackedWidget,
    QVBoxLayout, QWidget,
)

from winsteam.env import assign_drive_letters, env, windows_path_for
from winsteam.ui.icons import set_themed_svg, svg_icon
from winsteam.logs import LogViewer, OutputDialog, Runner, failure_message
from winsteam.settings.services import config_not_saved, write_config
from winsteam.ui import CommandRow
import winsteam.detect as detect_module
import winsteam.login as login_module
import winsteam.perms as perms
import winsteam.ui.wizard_ui as ui


STEP_TITLES = [
    "Welcome",
    "How it works",
    "Proton build",
    "Wine prefix",
    "Your Steam library",
    "What to install",
    "Flatpak permissions",
    "Confirm",
    "Installing",
    "Sign in",
    "Ready",
]

# Stages the script understands. Everything except the patches is optional; the
# patches are what stop the Windows client destroying itself on first launch,
# so they are not offered as a choice.
STAGES = [
    ("tool", "Install the Proton build", True,
     "Downloads the release chosen earlier and installs it as a Steam "
     "compatibility tool."),
    ("patches", "Apply the Proton and overlay patches", True,
     "Required. Without these the Windows client is destroyed the first time "
     "it launches, and the Steam overlay never appears."),
    ("prefix", "Create the wine prefix", True,
     "Skipped automatically if one already exists at the location you chose."),
    ("client", "Install the Windows Steam client", True,
     "Runs the official Steam installer inside the prefix."),
    ("library", "Mount your Steam libraries", True,
     "Maps each library folder to a drive letter so the Windows client can "
     "see games you already have."),
    ("graphics", "Install DirectX renderer components", True,
     "Installs DXVK, vkd3d and dxwrapper support for DirectX games."),
    ("desktop", "Add application menu entries", True,
     "Adds WinSteam to your application menu and registers steam:// links."),
    ("migrate-launchopts", "Bring across launch options", False,
     "Copies per-game launch options from your existing Steam."),
    ("migrate-saves", "Bring across saves and compatdata", False,
     "Copies each game's save data into the shared prefix. Existing files are "
     "never overwritten."),
    ("migrate-controllers", "Bring across controller layouts", False,
     "Copies Steam Input configurations and per-game remappings. Windows "
     "Steam uses them when the same account signs in there."),
    ("migrate-nonsteam", "Bring across non-Steam games", False,
     "Copies your non-Steam shortcuts. Their paths will need repointing, "
     "and Windows Steam shows them when the same account signs in there."),
    ("beta", "Use the Steam beta client", False,
     "The client updates itself onto the beta branch on first run."),
    ("shortcuts", "Add a menu entry per game", False,
     "One application menu entry per installed game."),
    ("replace-entries", "Hide the existing Steam menu entries", False,
     "Reversible: the originals are backed up and marked hidden, not deleted. "
     "The one steam:// links stay with is only taken out of the menu."),
    ("mime", "Open steam:// links with WinSteam", False,
     "Leave unticked to keep your current Steam as the handler."),
]
REQUIRED_STAGES = {"patches"}

# The permissions page, by what the check found: (heading, first paragraph).
PERM_TEXTS = {
    "ok": ("The Steam sandbox can reach these folders",
           "Your Steam is a Flatpak, so it runs in a sandbox. Proton has to "
           "read and write these paths, and the sandbox allows it."),
    "missing": ("Flatpak needs permission for these folders",
                "Your Steam is a Flatpak, so it runs in a sandbox and cannot "
                "reach these paths yet. Proton has to read and write them, so "
                "the install would fail partway through."),
    "capabilities": ("The Steam sandbox needs more permissions",
                     "Your Steam is a Flatpak, so it runs in a sandbox. It "
                     "can reach these folders, but something the client "
                     "needs is not available in it yet."),
    "unknown": ("Sandbox access could not be checked",
                "Your Steam is a Flatpak, so it runs in a sandbox. Whether it "
                "can reach these paths was not answered, so the install is "
                "not started."),
}
PERM_HOWTO = "Run each command in a terminal, then press Re-check."
PERM_NOTHING_ELSE = ("Nothing else is granted: environment variables, display "
                     "control and GPU selection all work without extra "
                     "permissions.")

# The sign-in page. It opens before anything was started (the client starts
# when "Open Windows Steam" is pressed), and it said "Now that Steam is
# downloading". What follows the sign-in is named by the bar as it goes.
LOGIN_TEXT = (
    "Press \u201cOpen Windows Steam\u201d and sign in to your account. The "
    "client updates itself before it asks, which can take a few minutes.\n\n"
    "Press \u201cI've signed in\u201d once you are. WinSteam then closes "
    "Steam again and finishes the setup.")
OPT_IN = {k for k, _t, d, _b in STAGES if not d}
# The last page, after "Finish without signing in".
NOT_SIGNED_IN_NOTE = ("You have not signed in yet: Windows Steam asks for it "
                      "when it starts.")
LAUNCHOPTS_LATER_NOTE = ("Launch options were not brought across. Once you have "
                         "signed in, run first-time setup again from Settings "
                         "with that box ticked.")
# The library page, on Linux Steam's own tools.
TOOLS_MOVED_TEXT = (
    "Linux Steam's own tools (Proton, the Steam Linux Runtimes) are moved into "
    "{folder} before each start of Windows Steam: a library only Linux Steam "
    "is told about, so Windows Steam cannot remove them. "
    "WINSTEAM_TOOLS_LIBRARY=off in the config leaves them where they are.")
TOOLS_LEFT_TEXT = (
    "Linux Steam's own tools stay in the shared library "
    "(WINSTEAM_TOOLS_LIBRARY=off), where Windows Steam can remove them.")
# Where the client the sign-in page starts writes, in the log directory.
WIZARD_CLIENT_LOG = "winsteam-wizard-client.log"


class StepProblem(str):
    """What a finishing step returns when it did not do its work and setup
    goes on without it. Such a step was named only in the sign-in
    page's note, which the wizard leaves at once, so nobody saw it; the
    last page says it now."""


# The last page, for each StepProblem the finishing steps returned.
FINISH_PROBLEM_NOTE = "{title} did not work: {why}."
FINISH_RETRY_NOTE = "Run first-time setup again from Settings to try it again."

ACK_TEXT = (
    "WinSteam technically still calls your Proton runtime from your system's "
    "native Steam package to run the games themselves. It's just the "
    "interactions within the Steam client that are facilitated through the "
    "Wine layer of Steam rather than native, which is also why Steam Input and "
    "Steam Overlay works on Wayland!\n\n"
    "However, for this reason, DO NOT ever delete the native Steam runtime "
    "from your system!\n\n"
    "If you are on Flatpak and configure the application to use Flatpak, then "
    "migrate over to non-Flatpak later on, you'll probably have to reset your "
    "WinSteam data and go through this first-time setup again (and vice-versa)."
)


class SetupWizard(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("WinSteam setup")
        self.resize(960, 660)
        self.setStyleSheet(ui.wizard_qss())
        # The setup run goes through the shared Runner so its output arrives
        # in whole lines and a failure to start is reported, not swallowed.
        self._setup_runner = Runner(
            self,
            on_output=self._install_line,
            on_finished=lambda ok, code, ran_for, text: self._finished(code))
        self._anim = None
        # Set before the pages are built: a page can validate itself during
        # construction, and that path reads these.
        self.index = 0
        self.migrate_from = ""
        self._extra_paths = []
        self._perm_missing = []
        self._perm_ok = False
        self._installed_ok = False

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        railwrap = QWidget()
        railwrap.setObjectName("rail")
        rv = QVBoxLayout(railwrap)
        rv.setContentsMargins(0, 22, 0, 18)
        logo = QLabel()
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pm = set_themed_svg(logo, env.home / "winsteam-logo.svg", width=168)
        if pm is not None:
            logo.setPixmap(pm)
        else:
            logo.setText("WinSteam")
            f = QFont(); f.setPointSize(15); f.setBold(True)
            logo.setFont(f)
            ui.set_tone(logo, "accent")
        rv.addWidget(logo)
        rv.addSpacing(18)
        self.rail = ui.StepRail(STEP_TITLES)
        self.rail.setObjectName("rail")
        rv.addWidget(self.rail)
        rv.addStretch(1)
        root.addWidget(railwrap)

        right = QVBoxLayout()
        right.setContentsMargins(30, 26, 30, 20)
        right.setSpacing(14)
        self.pages = QStackedWidget()
        right.addWidget(self.pages, 1)

        nav = QHBoxLayout()
        self.back_btn = QPushButton("Back")
        self.back_btn.setObjectName("back")
        self.back_btn.clicked.connect(self.go_back)
        self.next_btn = QPushButton("Next")
        self.next_btn.setObjectName("next")
        self.next_btn.setIcon(svg_icon("chevron-right", 15, role="accent_text"))
        self.next_btn.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.next_btn.clicked.connect(self.go_next)
        nav.addWidget(self.back_btn)
        nav.addStretch(1)
        nav.addWidget(self.next_btn)
        right.addLayout(nav)
        root.addLayout(right, 1)

        for build in (self.page_welcome, self.page_ack, self.page_proton,
                      self.page_prefix, self.page_library, self.page_stages,
                      self.page_perms, self.page_confirm, self.page_install,
                      self.page_login, self.page_done):
            self.pages.addWidget(build())

        self._sync_rail()
        self.show_page(0)
        QTimer.singleShot(60, self.load_releases)
        QTimer.singleShot(100, self.ask_for_newer_whitelist)
        QTimer.singleShot(80, self.detect_steam_install)

    # ---- chrome -----------------------------------------------------------
    def _scroll(self, inner):
        sa = QScrollArea()
        sa.setWidget(inner)
        sa.setWidgetResizable(True)
        sa.setFrameShape(QFrame.Shape.NoFrame)
        return sa

    def _page(self):
        w = QWidget()
        w.setObjectName("page")
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        return w, v

    # ---- 1 welcome ---------------------------------------------------------
    def page_welcome(self):
        w, v = self._page()
        v.addStretch(2)
        big = QLabel()
        big.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pm = set_themed_svg(big, env.home / "winsteam-logo.svg", width=330)
        if pm is not None:
            big.setPixmap(pm)
        v.addWidget(big)
        v.addSpacing(6)
        v.addWidget(ui.heading("Run the Windows Steam client on Linux", 20))
        v.addWidget(ui.body(
            "WinSteam installs the Windows build of Steam into its own wine "
            "prefix and runs it through Proton, while your games keep running "
            "on the Proton runtime you already have."))
        v.addSpacing(4)
        v.addWidget(ui.body(
            "<b>What it is for.</b> The Linux Steam client cannot show the "
            "overlay on Wayland, and Steam Input support is patchy. Running the "
            "Windows client instead brings both back, and lets you use the same "
            "games you already have installed without downloading them again.",
            ui.INK))
        v.addWidget(ui.body(
            "This wizard will pick a Proton build, create the prefix, install "
            "the client, and connect it to your existing Steam library. You can "
            "change any of it later in Settings.", ui.DIM))
        v.addStretch(2)
        return w

    # ---- 2 acknowledgement -------------------------------------------------
    def page_ack(self):
        w, v = self._page()
        v.addWidget(ui.heading("How WinSteam relates to your Steam"))
        card = QLabel(ACK_TEXT)
        card.setWordWrap(True)
        card.setProperty("tone", "warning-banner")
        v.addWidget(card)
        self.ack_box = QCheckBox("I understand, and I will keep my existing "
                                 "Steam installed")
        self.ack_box.stateChanged.connect(self._refresh_nav)
        v.addWidget(self.ack_box)
        v.addStretch(1)
        return w

    # ---- 3 proton ----------------------------------------------------------
    def page_proton(self):
        w, v = self._page()
        v.addWidget(ui.heading("Choose a Proton build"))
        v.addWidget(ui.body(
            "WinSteam runs the Windows client on a patched Proton build. The "
            "newest release is usually the right choice."))
        # No "newest release" placeholder: the newest release is already in
        # the list, and having both meant the same build appeared twice.
        self.tool_combo = QComboBox()
        v.addWidget(self.tool_combo)
        self.tool_note = ui.body("Looking for releases...", ui.DIM)
        v.addWidget(self.tool_note)
        v.addSpacing(6)
        v.addWidget(ui.body(
            "Changing this later keeps your prefix and your games: Proton "
            "upgrades the prefix in place rather than recreating it.", ui.DIM))
        v.addStretch(1)
        return w

    def load_releases(self):
        # Cleared first: if this ever runs twice the entries would otherwise
        # accumulate, which looks exactly like the duplicate entry this list
        # used to have on purpose.
        self.tool_combo.clear()
        # Read from the copies of the whitelist that are on this machine, so
        # the page is drawn without waiting for anything. Whether a newer
        # one was published is asked beside it (ask_for_newer_whitelist).
        try:
            r = subprocess.run(
                ["sh", str(env.home / "winsteam-update.sh"), "list", "--plain"],
                capture_output=True, text=True, timeout=30)
            tags = [x.strip() for x in r.stdout.splitlines() if x.strip()]
        except (OSError, subprocess.SubprocessError):
            tags = []
        if not tags:
            # Nothing to choose from, so offer the one thing that still works:
            # an empty tag tells the installer to take the newest whitelisted
            # build once the whitelist is readable again.
            self.tool_combo.addItem("Newest whitelisted build", "")
            self.tool_note.setText(
                "Could not read the build whitelist. The newest whitelisted "
                "build will be installed.")
            return
        installed = env.installed_tag()
        # The list is the whitelist, newest first: every entry has been
        # measured against the bundled patches, so the newest one is both the
        # default and safe to preselect. No per-entry verdicts needed -- a
        # build that is not known to fit is not listed at all.
        for i, t in enumerate(tags):
            label = t
            if i == 0:
                label += "   (newest)"
            if t == installed:
                label += "   (already installed)"
            self.tool_combo.addItem(label, t)
        self.tool_combo.setCurrentIndex(0)
        count = len(tags)
        self.tool_note.setText(
            ("1 whitelisted build. It has been "
             if count == 1 else f"{count} whitelisted builds. Each has been ")
            + "verified against the bundled patches, so any of them installs "
              "cleanly.")

    def ask_for_newer_whitelist(self):
        """Ask whether a newer whitelist was published, in a process of its
        own, and read the list again when the answer is in.

        A fresher index may whitelist builds the shipped one predates, and a
        first-time setup is when that matters most. The updater asks at most
        once a day and gives up after ten seconds; this window waits for
        neither.
        """
        script = env.home / "winsteam-update.sh"
        if not script.is_file():
            return
        self._index_runner = Runner(self, on_finished=self._whitelist_asked)
        self._index_runner.start("sh", [str(script), "index", "--daily"])

    def _whitelist_asked(self, _ok, code, _ran_for, _text):
        if code != 0:
            # Not reachable, refused, or turned off: the list stays as drawn.
            return
        # A build the user picked stays picked; the default stays "newest",
        # which may be another build now.
        picked = (self.tool_combo.currentData()
                  if self.tool_combo.currentIndex() > 0 else None)
        self.load_releases()
        if picked is not None:
            at = self.tool_combo.findData(picked)
            if at >= 0:
                self.tool_combo.setCurrentIndex(at)

    # ---- 4 prefix ----------------------------------------------------------
    def page_prefix(self):
        w, v = self._page()
        v.addWidget(ui.heading("Where should the prefix live?"))
        v.addWidget(ui.body(
            "This folder holds the Windows Steam installation. It needs a few "
            "GB free, and anything you install to the prefix's C: drive lives "
            "here too."))
        row = QHBoxLayout()
        self.prefix_edit = QLineEdit(str(env.prefix_root))
        self.prefix_edit.textChanged.connect(self._check_prefix)
        browse = QPushButton("Browse...")
        browse.setObjectName("copy")
        browse.clicked.connect(self._pick_prefix)
        row.addWidget(self.prefix_edit, 1)
        row.addWidget(browse)
        v.addLayout(row)
        self.prefix_note = ui.body("", ui.DIM)
        v.addWidget(self.prefix_note)
        v.addStretch(1)
        self._check_prefix()
        return w

    def prefix_choice(self):
        """The prefix location as typed, with ~ resolved.

        Left as typed, a leading ~ reported free space for the wrong
        filesystem, went into the config verbatim, and produced a directory
        literally named "~".
        """
        return Path(self.prefix_edit.text().strip()
                    or str(env.prefix_root)).expanduser()

    def _pick_prefix(self):
        cur = self.prefix_choice()
        start = cur if cur.is_dir() else cur.parent
        d = QFileDialog.getExistingDirectory(self, "Choose a location", str(start))
        if d:
            picked = Path(d)
            if picked.name != cur.name:
                picked = picked / cur.name
            self.prefix_edit.setText(str(picked))

    def _check_prefix(self, _t=None):
        t = self.prefix_edit.text().strip()
        if not t:
            self.prefix_note.setText("A location is required.")
            ui.set_tone(self.prefix_note, "warning")
            self._refresh_nav()
            return
        p = self.prefix_choice()
        msgs = []
        colour = ui.DIM
        if (p / "pfx" / "drive_c").is_dir():
            msgs.append("A prefix already exists here and will be reused.")
        if not any(c.isdigit() for c in p.name):
            # protonfixes parses an app id out of this path and raises
            # IndexError without one, which surfaces as an opaque launch crash.
            colour = ui.WARN
            msgs.append(f"The folder name {p.name!r} has no digits in it; "
                        "Proton needs some. Try adding -9999998.")
        try:
            import shutil as _sh
            probe = p
            while not probe.exists() and probe != probe.parent:
                probe = probe.parent
            free = _sh.disk_usage(probe).free / 1e9
            msgs.append(f"{free:.0f} GB free here.")
        except Exception:
            pass
        self.prefix_note.setText(" ".join(msgs))
        self.prefix_note.setStyleSheet(f"color:{colour};")
        self._refresh_nav()

    # ---- 5 library ---------------------------------------------------------
    def page_library(self):
        w, v = self._page()
        v.addWidget(ui.heading("Your existing Steam"))
        self.src_label = ui.body("Looking for a Steam installation...")
        v.addWidget(self.src_label)
        row = QHBoxLayout()
        self.src_btn = QPushButton("Locate my Steam folder...")
        self.src_btn.setObjectName("copy")
        self.src_btn.clicked.connect(self._pick_source)
        row.addWidget(self.src_btn)
        self.extra_btn = QPushButton("Add another library folder...")
        self.extra_btn.setObjectName("copy")
        self.extra_btn.clicked.connect(self._add_library)
        row.addWidget(self.extra_btn)
        row.addStretch(1)
        v.addLayout(row)
        v.addWidget(ui.body(
            "These folders will be symlinked as separate drives under Steam.",
            ui.DIM))
        # Said nowhere before.
        self.tools_note = ui.body("", ui.DIM)
        self.tools_note.setTextFormat(Qt.TextFormat.PlainText)
        v.addWidget(self.tools_note)
        self.extra_list = QListWidget()
        self.extra_list.setMinimumHeight(96)
        self.extra_list.setMaximumHeight(150)
        v.addWidget(self.extra_list)
        rmrow = QHBoxLayout()
        self.rm_btn = QPushButton("Remove selected")
        self.rm_btn.setObjectName("copy")
        self.rm_btn.clicked.connect(self._remove_library)
        rmrow.addWidget(self.rm_btn)
        rmrow.addStretch(1)
        v.addLayout(rmrow)
        self.src_hint = ui.body("", ui.DIM)
        v.addWidget(self.src_hint)
        v.addStretch(1)
        return w

    def adopted_steam_root(self):
        """The Steam folder setup will run things from, when it is not the one
        WinSteam finds by itself; None otherwise.

        Setup adopts a chosen (or detected) folder that is a whole Steam
        installation, not a bare library folder. It did so for that run
        only: nothing wrote it down, the permissions page did not check it,
        and a Steam outside the places WinSteam looks (a snap) was set up
        into and then not found.
        """
        if not self.migrate_from or not getattr(self, "migrate_full", False):
            return None
        chosen = Path(self.migrate_from)
        found = env.steam_root
        try:
            if found is not None and chosen.resolve() == Path(found).resolve():
                return None
        except OSError:
            pass
        return chosen

    def detect_steam_install(self):
        self.migrate_from = ""
        self.migrate_full = False
        try:
            found = detect_module.detect()
        except OSError:
            found = []
        # Every field is defaulted rather than indexed. A payload missing one
        # is a detection that did not work, and a KeyError raised here escapes
        # a timer callback, leaving the step on "Looking for a Steam
        # installation..." for good.
        first = found[0] if isinstance(found, list) and found else None
        d = first if isinstance(first, dict) else {}
        path = str(d.get("path") or "")
        if path:
            self.migrate_from = path
            self.migrate_full = d.get("full_install") is True
            kind = str(d.get("kind") or "").strip()
            games = d.get("games")
            self.src_label.setText(
                f"Found a {escape(kind) + ' ' if kind else ''}Steam install"
                + (f" with {escape(str(games))} games" if games is not None else "")
                + f":<br><b>{escape(path)}</b>")
            self.src_btn.setText("Use a different folder...")
            self.src_hint.setText("")
        else:
            self.src_label.setText(
                "<b>We couldn't find a previously installed Linux Steam.</b>"
                "<br>Can you point to it? Without it there is nothing to bring "
                "across, though setup will still install a working client.")
            self.src_hint.setText(
                "A Steam folder contains a 'steamapps' directory, and usually "
                "'userdata' and 'config'.")
        self.refresh_library_list()
        self._refresh_nav()

    def _pick_source(self):
        d = QFileDialog.getExistingDirectory(self, "Locate your Steam folder",
                                             str(Path.home()))
        if not d:
            return
        try:
            ok, message, info = detect_module.check(d)
            res = {"ok": ok, "message": message, "info": info}
        except OSError:
            res = {"ok": False, "message": "could not check that folder"}
        if not res.get("ok"):
            QMessageBox.warning(self, "That doesn't look like Steam",
                                res.get("message", ""))
            return
        info = res.get("info") or {}
        self.migrate_from = info.get("path", d)
        self.migrate_full = info.get("full_install") is True
        self.src_label.setText(
            f"Using:<br><b>{escape(str(self.migrate_from))}</b><br>"
            f"{escape(str(res.get('message', '')))}")
        self.src_btn.setText("Use a different folder...")
        self.refresh_library_list()
        self._refresh_nav()

    def _assign_letters(self, paths):
        """[(path, letter)], from the shared rule the Settings window also uses.

        This used to be implemented here. Two copies of the same rule drifted
        apart, so it lives in winsteam.env now and both callers share it.
        """
        return assign_drive_letters(
            paths, self.prefix_edit.text().strip() or env.prefix_root)

    def refresh_library_list(self):
        """Rebuild the list so the detected install is in it, not just implied.

        It used to show only folders the user added, which left the list blank
        on a normal install even though a library was very much going to be
        mounted. Showing every mount, with the drive letter and the Windows
        path each will have, means the screen describes the whole outcome.
        """
        extras = getattr(self, "_extra_paths", [])
        self.extra_list.clear()
        rows = []
        if self.migrate_from:
            rows.append((self.migrate_from, True))
        for x in extras:
            if x != self.migrate_from:
                rows.append((x, False))
        assigned = dict(self._assign_letters([p for p, _d in rows]))
        for path, detected in rows:
            letter = assigned.get(path, "?").upper()
            win = windows_path_for(path, letter)
            label = f"{win}      {path}"
            if detected:
                label += "      (detected, always mounted)"
            it = QListWidgetItem(label)
            it.setData(Qt.ItemDataRole.UserRole, "" if detected else path)
            if detected:
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            self.extra_list.addItem(it)
        if not rows:
            it = QListWidgetItem("No Steam library selected yet")
            it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            self.extra_list.addItem(it)
        self.rm_btn.setEnabled(bool(extras))
        self.tools_note.setText(self._tools_text())

    def _tools_text(self):
        """Where Linux Steam's tools go, for the Steam setup will run from."""
        adopted = self.adopted_steam_root()
        where = (env.proposed(steam_root=adopted) if adopted is not None
                 else env).tools_library_dir
        if where is None:
            return TOOLS_LEFT_TEXT
        return TOOLS_MOVED_TEXT.format(folder=where)

    def _remove_library(self):
        keep = []
        selected = {it.data(Qt.ItemDataRole.UserRole)
                    for it in self.extra_list.selectedItems()}
        for x in getattr(self, "_extra_paths", []):
            if x not in selected:
                keep.append(x)
        self._extra_paths = keep
        self.refresh_library_list()

    def _add_library(self):
        d = QFileDialog.getExistingDirectory(self, "Add a Steam library folder",
                                             str(Path.home()))
        if not d:
            return
        p = Path(d)
        if p.name == "steamapps" and (p / "common").is_dir():
            p = p.parent
        if not (p / "steamapps").is_dir():
            QMessageBox.warning(
                self, "Not a Steam library",
                f"{p} has no steamapps folder in it.")
            return
        have = getattr(self, "_extra_paths", [])
        if str(p) in have or str(p) == self.migrate_from:
            QMessageBox.information(self, "Already added", f"{p} is in the list.")
            return
        self._extra_paths = have + [str(p)]
        self.refresh_library_list()

    def extra_libraries(self):
        """Folders added here, excluding the detected install.

        The detected install is mounted regardless and is recorded separately,
        so including it would make it appear twice in the config.
        """
        return [x for x in getattr(self, "_extra_paths", [])
                if x != self.migrate_from]

    # ---- 6 stages ----------------------------------------------------------
    def page_stages(self):
        w, v = self._page()
        v.addWidget(ui.heading("What should setup do?"))
        v.addWidget(ui.body("Everything here is optional except the patches."))
        inner = QWidget()
        iv = QVBoxLayout(inner)
        iv.setContentsMargins(0, 0, 8, 0)
        self.boxes = {}
        for key, title, default, blurb in STAGES:
            cb = QCheckBox(title)
            cb.setChecked(default)
            # The title is the thing being chosen, so it outranks its own
            # explanation. Without this the label sat dimmer than the blurb
            # beneath it and the hierarchy read backwards.
            cb.setProperty("tone", "strong")
            if key in REQUIRED_STAGES:
                cb.setEnabled(False)
                cb.setText(title + "   (required)")
            self.boxes[key] = cb
            iv.addWidget(cb)
            note = ui.body("      " + blurb, ui.DIM)
            ui.set_tone(note, "muted")
            iv.addWidget(note)
        iv.addStretch(1)
        v.addWidget(self._scroll(inner), 1)
        # What the beta box was last set to from the prefix; see
        # _sync_beta_box.
        self._beta_shown = False
        return w

    def _client_on_beta(self):
        """Whether the client in the chosen prefix is on a beta branch now.

        Steam reads the branch from package/beta at startup, which is the file
        setup's beta stage writes or removes.
        """
        steam = env.proposed(prefix_root=self.prefix_choice()).steam_dir
        try:
            return bool((steam / "package" / "beta").read_text().strip())
        except (OSError, UnicodeDecodeError):
            return False

    def _sync_beta_box(self):
        """Show the client's branch in the beta box, unless it was changed by
        hand since it was last shown. The box always started unticked, and a
        run of setup on a client put on the beta by hand took it back to
        stable."""
        box = self.boxes["beta"]
        if box.isChecked() == self._beta_shown:
            self._beta_shown = self._client_on_beta()
            box.setChecked(self._beta_shown)

    # ---- 7 flatpak permissions --------------------------------------------
    def page_perms(self):
        w, v = self._page()
        # Written by refresh_perms from what the check found. Fixed texts said
        # "cannot reach these paths yet ... would fail partway through" above
        # "The sandbox can reach everything it needs." (seen 2026-11-26).
        self.perm_heading = ui.heading(PERM_TEXTS["missing"][0])
        v.addWidget(self.perm_heading)
        self.perm_intro = ui.body(PERM_TEXTS["missing"][1])
        v.addWidget(self.perm_intro)
        self.perm_howto = ui.body(PERM_HOWTO + " " + PERM_NOTHING_ELSE, ui.DIM)
        v.addWidget(self.perm_howto)
        self.perm_box = QWidget()
        self.perm_layout = QVBoxLayout(self.perm_box)
        self.perm_layout.setContentsMargins(0, 0, 0, 0)
        self.perm_layout.setSpacing(8)
        v.addWidget(self._scroll(self.perm_box), 1)
        row = QHBoxLayout()
        self.recheck_btn = QPushButton("Re-check")
        self.recheck_btn.setObjectName("copy")
        self.recheck_btn.clicked.connect(self.refresh_perms)
        row.addWidget(self.recheck_btn)
        row.addStretch(1)
        v.addLayout(row)
        self.perm_status = ui.body("", ui.DIM)
        v.addWidget(self.perm_status)
        return w

    def refresh_perms(self):
        for i in reversed(range(self.perm_layout.count())):
            item = self.perm_layout.takeAt(i)
            widget = item.widget()
            if widget is not None:
                # Unparented first: deleteLater only queues the deletion, so
                # until the event loop runs again the old rows are still
                # painted, over whatever has replaced them.
                widget.setParent(None)
                widget.deleteLater()
        # The choices from earlier steps decide which paths matter, so they are
        # applied to the environment before asking.
        # A copy, not the live environment. Assigning prefix_root to the
        # singleton left env.prefix and env.steam_dir pointing at the old
        # location for the rest of the process, and cancelling the wizard left
        # the reconfiguration behind for the Settings window.
        proposed = env.proposed(prefix_root=self.prefix_choice(),
                                extra_libraries=self.extra_libraries(),
                                steam_root=self.adopted_steam_root())
        # A check that cannot run must never look like a check that passed:
        # whatever stops it blocks the step and is named. Only a capability
        # probe the sandbox could not answer is "no answer"; any other
        # exception from it is a bug and is not dressed up as one.
        self._perm_ok = False
        self._refresh_nav()
        missing, caps, reqs, notes = [], [], [], []
        try:
            reqs = perms.check(proposed)
        except Exception as e:
            notes.append(f"{type(e).__name__}: {e}")
        else:
            missing = [r for r in reqs if r.ok is False]
            try:
                caps = perms.missing_capabilities(env=proposed)
            except perms.ProbeUnavailable as e:
                notes.append(f"Capabilities could not be checked: {e}")
            # Reported whether or not something else also failed. Held back
            # until the failures were cleared, it made the user grant the
            # named folders, press Re-check, and only then find out there
            # were questions nobody had answered.
            unknown = [r for r in reqs if r.ok is None]
            if unknown:
                notes.insert(0, f"{len(unknown)} check(s) could not be run: "
                             + (unknown[0].detail or "no answer from the sandbox"))
        err = "\n".join(notes)
        self._perm_missing = missing
        outcome = ("missing" if missing else "capabilities" if caps
                   else "unknown" if err else "ok")
        self._say_perm_outcome(outcome, bool(caps))
        if outcome == "unknown":
            # Cannot verify: block, and say why, rather than waving it through.
            self._perm_ok = False
            self.perm_status.setText(
                "Could not verify sandbox access, so the install is not safe "
                f"to start.\n{err}")
            ui.set_tone(self.perm_status, "warning")
            self.perm_layout.addWidget(ui.body(
                "Press Re-check to try again. If this keeps happening, run "
                "'python3 winsteam_perms.py' in a terminal for the details.",
                ui.DIM))
        elif outcome == "ok":
            self._perm_ok = True
            self.perm_status.setText("The sandbox can reach everything it needs.")
            ui.set_tone(self.perm_status, "success")
            for r in reqs:
                self.perm_layout.addWidget(ui.body(
                    f"ok    {r.mode:<6} {r.label}", ui.DIM))
        else:
            self._perm_ok = False
            bits = []
            if missing:
                bits.append(f"{len(missing)} folder(s) still unreachable")
            if caps:
                bits.append(f"{len(caps)} capability issue(s)")
            self.perm_status.setText(
                ", ".join(bits) + "." + (f"\n{err}" if err else ""))
            ui.set_tone(self.perm_status, "warning")
            for r in missing:
                self.perm_layout.addWidget(ui.body(
                    f"<b>{escape(str(r.label))}</b><br>"
                    f"cannot {escape(str(r.mode))}: {escape(str(r.target))}",
                    ui.INK))
            for cmd in perms.override_commands(missing, env=proposed):
                self.perm_layout.addWidget(CommandRow(cmd))
            for label, fix in caps:
                self.perm_layout.addWidget(
                    ui.body(f"{label} is not available in the sandbox", ui.INK))
                self.perm_layout.addWidget(CommandRow(fix))
        self.perm_layout.addStretch(1)
        self._refresh_nav()

    def _say_perm_outcome(self, outcome, caps):
        """The heading and the two paragraphs above the list, for OUTCOME
        (ok, missing, capabilities, unknown). The commands' paragraph is only
        there when there are commands, and it says that nothing else is
        granted only when no capability is among them."""
        head, intro = PERM_TEXTS[outcome]
        self.perm_heading.setText(head)
        self.perm_intro.setText(intro)
        self.perm_howto.setText(
            PERM_HOWTO + ("" if caps else " " + PERM_NOTHING_ELSE))
        self.perm_howto.setVisible(outcome in ("missing", "capabilities"))

    # ---- 8 confirm ---------------------------------------------------------
    def page_confirm(self):
        w, v = self._page()
        v.addWidget(ui.heading("Ready to install"))
        v.addWidget(ui.body(
            "Nothing has been changed yet. Check this over, and go Back to fix "
            "anything that is wrong."))
        self.summary = QPlainTextEdit()
        self.summary.setReadOnly(True)
        v.addWidget(self.summary, 1)
        return w

    def refresh_summary(self):
        lines = []
        tag = self.tool_combo.currentData() or "(newest available)"
        lines.append(f"Proton build       {tag}")
        lines.append(f"Wine prefix        {self.prefix_edit.text().strip()}")
        lines.append(f"Steam installation {self.migrate_from or '(none found)'}")
        extras = self.extra_libraries()
        lines.append("Library folders    "
                     + (", ".join(extras) if extras
                        else "just the detected installation"))
        lines.append("")
        on = [t for k, t, _d, _b in STAGES if self.boxes[k].isChecked()]
        off = [t for k, t, _d, _b in STAGES if not self.boxes[k].isChecked()]
        lines.append("Will do:")
        lines += [f"  - {t}" for t in on]
        if off:
            lines.append("")
            lines.append("Will skip:")
            lines += [f"  - {t}" for t in off]
        self.summary.setPlainText("\n".join(lines))

    # ---- 9 install ---------------------------------------------------------
    def page_install(self):
        w, v = self._page()
        v.addWidget(ui.heading("Installing"))
        self.stage_label = ui.body("Ready when you are.", ui.INK)
        v.addWidget(self.stage_label)
        self.bar = ui.Sheen()
        v.addWidget(self.bar)
        self.substep = ui.body("", ui.DIM)
        v.addWidget(self.substep)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMinimumHeight(200)
        v.addWidget(self.log, 1)
        row = QHBoxLayout()
        logs = QPushButton("Open full logs")
        logs.setObjectName("copy")
        logs.clicked.connect(lambda: LogViewer(self).exec())
        row.addWidget(logs)
        row.addStretch(1)
        v.addLayout(row)
        return w

    def build_args(self):
        args = ["run"]
        for key, cb in self.boxes.items():
            if key == "beta":
                # The branch is changed only when the box says something else
                # than the client is on: --no-beta for an unticked box moved
                # a client put on the beta by hand back to stable.
                if cb.isChecked() != self._client_on_beta():
                    args.append("--beta" if cb.isChecked() else "--no-beta")
                continue
            if not cb.isChecked():
                args.append(f"--no-{key}")
            elif key in OPT_IN:
                args.append(f"--{key}")
        if self.migrate_from:
            args.append(f"--migrate-from={self.migrate_from}")
        tag = self.tool_combo.currentData()
        if tag:
            args.append(f"--tool-tag={tag}")
        return args

    def persist_choices(self):
        """Write what was chosen where the Settings window reads it.

        Done before the install so that a run which fails halfway still leaves
        the choices visible rather than silently discarding them. False, once
        the user is told, when they could not be written: the install does
        not start without them.
        """
        updates = {}
        chosen = self.prefix_edit.text().strip()
        if chosen:
            updates["WINSTEAM_PREFIX_ROOT"] = str(self.prefix_choice())
        extra = self.extra_libraries()
        updates["WINSTEAM_LIBRARIES"] = ":".join(extra)
        adopted = self.adopted_steam_root()
        if adopted is not None:
            updates["WINSTEAM_STEAM_ROOT"] = str(adopted)
        if updates:
            try:
                write_config(updates)
            except (OSError, ValueError) as error:
                config_not_saved(self, error)
                return False
        return True

    @property
    def proc(self):
        """The running setup process, None when no install is in flight."""
        return self._setup_runner.proc

    def start_install(self):
        if self.proc is not None:
            return
        if not self.persist_choices():
            return
        args = self.build_args()
        self.log.clear()
        self.log.appendPlainText("$ winsteam-setup.sh " + " ".join(args))
        self.bar.setBusy(True)
        self.stage_label.setText("Starting...")
        self._setup_runner.start(
            "sh", [str(env.home / "winsteam-setup.sh")] + args,
            label="winsteam-setup.sh")
        # Once the process exists the navigation rules already say what the
        # buttons should look like. Setting them by hand here and never asking
        # again is why Back stayed on screen, greyed out, for the whole
        # install.
        self._refresh_nav()

    def _install_line(self, line):
        m = re.match(r"@@STEP (\d+) (\d+) (.*)", line)
        if m:
            self.stage_label.setText(
                f"Step {m.group(1)} of {m.group(2)}, {m.group(3)}")
            return
        m = re.match(r"@@PCT (\d+)", line)
        if m:
            self.bar.setBusy(False)
            self.bar.setValue(int(m.group(1)))
            return
        # The message is optional: a bare "@@DONE ok" used to fall through
        # and get echoed to the user as a raw marker.
        m = re.match(r"@@DONE (ok|fail)\s*(.*)$", line)
        if m:
            if m.group(2).strip():
                self.substep.setText(m.group(2).strip())
            return
        if line.strip():
            self.substep.setText(line.strip()[:120])
            self.log.appendPlainText(line)

    def confirm_close_during_install(self):
        """What to do about a running install when the window is closed."""
        box = QMessageBox(self)
        box.setWindowTitle("Setup is still running")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(
            "Setup is still running. Closing this window now would leave it "
            "running with nothing showing what it is doing.")
        stop = box.addButton("Stop setup and close",
                             QMessageBox.ButtonRole.DestructiveRole)
        keep = box.addButton("Keep installing",
                             QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(keep)
        box.setEscapeButton(keep)
        box.exec()
        return "stop" if box.clickedButton() is stop else "keep"

    def _may_close(self):
        """Whether the window may go away, stopping the install if it must."""
        if self.proc is None:
            return True
        if self.confirm_close_during_install() != "stop":
            return False
        self._setup_runner.stop()
        return True

    def closeEvent(self, event):
        if not self._may_close():
            event.ignore()
            return
        super().closeEvent(event)

    def reject(self):
        # Escape closes a QDialog without going through closeEvent, so both
        # doors need the same question asked at them.
        if not self._may_close():
            return
        super().reject()

    def _finished(self, code, _status=None):
        # Already cleared when the Runner delivered this; direct calls (kill
        # paths, tests) still need the slot freed before the nav re-reads it.
        self._setup_runner.proc = None
        self.bar.setBusy(False)
        self.back_btn.setEnabled(True)
        self.log.appendPlainText(f"[exited rc={code}]")
        if code == 0:
            self.bar.setValue(100)
            self.stage_label.setText("Installed.")
            self._installed_ok = True
            # No auto-advance. The log is the only record of what happened, and
            # skipping past it means a warning that scrolled by is never seen.
            self.substep.setText(
                "Finished. Read the log if you like, then press Continue.")
            self._refresh_nav()
        else:
            self.stage_label.setText(
                "Setup did not finish. Nothing already done is repeated, so "
                "fixing the problem and trying again is safe.")
            self._refresh_nav()
            self.next_btn.setText("Retry")
            self.next_btn.setEnabled(True)

    # ---- 9 sign in ---------------------------------------------------------
    def page_login(self):
        w, v = self._page()
        v.addStretch(1)
        v.addWidget(ui.heading("Almost there"))
        v.addWidget(ui.body(LOGIN_TEXT))
        v.addSpacing(6)
        # Said plainly and given its own emphasis, because the consequence is
        # not obvious: your library folders are attached in the step after this
        # one, so a download started now goes to the wrong drive, and an update
        # started now is written where the client cannot find it afterwards.
        warn = ui.body(
            "Please do NOT start downloading or updating anything in your Steam "
            "library yet. Just log in for now.")
        ui.set_tone(warn, "warning")
        v.addWidget(warn)
        v.addSpacing(10)
        row = QHBoxLayout()
        row.addStretch(1)
        self.open_steam_btn = QPushButton("  Open Windows Steam")
        self.open_steam_btn.setObjectName("copy")
        self.open_steam_btn.setIcon(svg_icon("play", 14))
        self.open_steam_btn.clicked.connect(self._open_client)
        row.addWidget(self.open_steam_btn)
        self.signed_btn = QPushButton("I've signed in")
        self.signed_btn.setObjectName("next")
        self.signed_btn.clicked.connect(self.confirm_login)
        row.addWidget(self.signed_btn)
        # Offered once the check found no account: the page had no way on
        # without a sign-in, and closing the wizard skipped the steps that
        # follow it.
        self.skip_login_btn = QPushButton("Finish without signing in")
        self.skip_login_btn.setObjectName("copy")
        self.skip_login_btn.clicked.connect(self.finish_without_login)
        self.skip_login_btn.setVisible(False)
        row.addWidget(self.skip_login_btn)
        row.addStretch(1)
        v.addLayout(row)
        self.login_note = ui.body("", ui.DIM)
        self.login_note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(self.login_note)
        self.login_bar = ui.Sheen()
        self.login_bar.setVisible(False)
        v.addWidget(self.login_bar)
        v.addStretch(2)
        return w

    def _open_client(self):
        script = env.home / "run-winsteam-safe.sh"
        if not script.is_file():
            self.login_note.setText(f"{script} is missing.")
            ui.set_tone(self.login_note, "warning")
            return
        # Output is kept. This used to go to /dev/null, so a client that failed
        # left the wizard reading "Starting..." forever with nothing to look at.
        self.log.appendPlainText(f"$ {script}")
        # A new client: how it ends is news again.
        self._stopping_client = False
        # With a log file of its own, as the launcher's start has: on a pipe,
        # closing the wizard or the launcher killed the wrapper with them
        # The client is not the wizard's to end; it goes on, and the
        # launcher's stop and Force Kill reach it.
        self._client_runner = Runner(
            self,
            on_output=lambda line: self.log.appendPlainText(line),
            on_finished=self._client_launch_finished,
            log_path=env.log_dir / WIZARD_CLIENT_LOG)
        self._client_runner.start("sh", [str(script)],
                                  label="The Windows Steam client")
        self.login_note.setText("Starting the Windows Steam client\u2026")
        ui.set_tone(self.login_note, "muted")

    def _client_launch_finished(self, ok, code, ran_for, output):
        if ok:
            return
        if getattr(self, "_stopping_client", False):
            # The wizard closed this client itself, after "I've signed in".
            # A wrapper that was told to stop ends with the stop's code, and
            # reporting that as "Windows Steam did not start" put an error
            # in front of everyone who followed the wizard to this point
            # (seen 2026-11-26, the first time anyone did, in a sandbox).
            return
        if getattr(getattr(self, "_client_runner", None),
                   "ended_by_stop", False) is True:
            # Stopped by somebody else, on purpose: a client this wizard
            # started and that was closed later with Force Kill or
            # winsteam-stop.sh did start.
            return
        summary, tail = failure_message(
            "The Windows Steam client", code, ran_for, output,
            log_path=env.log_dir / "winsteam-safe.log")
        self.login_note.setText("The Windows Steam client did not start.")
        ui.set_tone(self.login_note, "warning")
        OutputDialog(self, "Windows Steam did not start", summary, tail,
                     log_path=env.log_dir / "winsteam-safe.log").exec()

    def login_status(self):
        try:
            return login_module.status()
        except OSError:
            return {}

    def confirm_login(self):
        st = self.login_status()
        if not st.get("signed_in"):
            self.login_note.setText(
                "We couldn't find an account signed in. Please log in and try "
                "again, or finish without signing in: Windows Steam then asks "
                "for it when it starts.")
            ui.set_tone(self.login_note, "warning")
            self.skip_login_btn.setVisible(True)
            return
        a = (st.get("matched") or [{}])[0]
        who = a.get("persona") or a.get("account") or "your account"
        self.login_note.setText(f"Signed in as {who}.")
        ui.set_tone(self.login_note, "success")
        self.signed_btn.setEnabled(False)
        self.login_bar.setVisible(True)
        self.login_bar.setBusy(True)
        QTimer.singleShot(120, self.run_finishing)

    def finish_without_login(self):
        """The steps after the sign-in, without the one that needs it."""
        self.signed_btn.setEnabled(False)
        self.skip_login_btn.setEnabled(False)
        self.login_bar.setVisible(True)
        self.run_finishing(signed_in=False)

    def run_finishing(self, signed_in=True):
        if getattr(self, "_finishing", False):
            return
        self._finishing = True
        self._signed_in = signed_in
        self._problems = []
        steps = [("Closing Steam", self._stop_client)]
        # Only when its box was ticked: this ran whatever the box said, and
        # the box starts unticked. It runs here rather than in setup
        # because the client writes the account's launch options file at
        # the first sign-in, which is after setup; without one there is
        # nothing to write them into.
        if signed_in and self.boxes["migrate-launchopts"].isChecked():
            steps.append(("Bringing across launch options",
                          self._migrate_launchopts))
        steps.append(("Refreshing the library", self._rescan))
        for i, (title, fn) in enumerate(steps):
            self.login_note.setText(title + "...")
            self.login_bar.setBusy(False)
            self.login_bar.setValue(int(i * 100 / len(steps)))
            QApplication.processEvents()
            try:
                out = fn()
            except Exception as e:
                # Carrying on past a client that would not stop is what the
                # escalation exists to prevent: the migration would be
                # overwritten when the client finally exits.
                self.login_note.setText(f"{title}: {e}")
                self.login_bar.setValue(0)
                self._finishing = False
                self.skip_login_btn.setEnabled(True)
                self._refresh_nav()
                return
            if isinstance(out, StepProblem):
                self._problems.append(FINISH_PROBLEM_NOTE.format(
                    title=title, why=str(out).rstrip(".")))
            if out:
                self.login_note.setText(f"{title}: {out}")
            QApplication.processEvents()
        self.login_bar.setValue(100)
        self._finishing = False
        self.go_next()

    def _stop_client(self):
        """Stop the session for real.

        pkill on steam.exe alone brought Steam back: the wrapper relaunches it
        when it exits with 42. winsteam-stop.sh stops the wrapper first.
        """
        # Before the stop, not after: the client's own end is only heard of
        # once this returns and events run again.
        self._stopping_client = True
        r = subprocess.run(["sh", str(env.home / "winsteam-stop.sh")],
                           capture_output=True, text=True, timeout=180)
        if r.returncode == 0:
            # Shown as "Closing Steam: <this>", so a whole sentence reads twice.
            return "done"
        # Escalate rather than carry on: migrating while the client is up
        # loses the changes, because it rewrites its config when it exits.
        r2 = subprocess.run(
            ["sh", str(env.home / "winsteam-stop.sh"), "--force"],
            capture_output=True, text=True, timeout=180)
        if r2.returncode != 0:
            raise RuntimeError(
                "Steam is still running: "
                + ((r2.stdout or r2.stderr).strip().splitlines() or [""])[-1])
        return "force-stopped"

    def _migrate_launchopts(self):
        r = subprocess.run(
            ["python3", str(env.home / "winsteam_migrate.py"), "launchopts",
             "--apply"], capture_output=True, text=True, timeout=180)
        lines = [l for l in (r.stdout or "").splitlines() if l.strip()]
        if r.returncode != 0:
            # Why is on stderr ("has not logged in yet", "steam.exe is
            # running", one line per game that failed); the last stdout line
            # still read "wrote LaunchOptions for N game(s)".
            why = [l.strip() for l in (r.stderr or "").splitlines() if l.strip()]
            return StepProblem("not every game's launch options came across: "
                               + (why or lines or ["failed"])[-1])
        return lines[-1] if lines else ""

    def _rescan(self):
        """Re-attach the libraries now that the client has run once.

        This is not cosmetic. Setup registers the libraries before the client
        has ever started, and the client rewrites libraryfolders.vdf on its
        first run -- so the entry written during setup does not necessarily
        survive to the point where the user first opens their library. Running
        the stage again here, with Steam stopped, registers against the file the
        client itself just wrote.
        """
        # Only the library stage. Derived from STAGES rather than hardcoded, so
        # a stage added later cannot silently start running here too.
        args = ["run", "--library"]
        for key, _t, default_on, _b in STAGES:
            if key != "library" and default_on:
                args.append(f"--no-{key}")
        r = subprocess.run(["sh", str(env.home / "winsteam-setup.sh")] + args,
                           capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()
            return StepProblem("could not re-attach libraries: "
                               + (tail[-1] if tail else "failed"))
        subprocess.run(["python3", str(env.home / "winsteam_library.py"), "list"],
                       capture_output=True, text=True, timeout=60)
        return "done"

    # ---- 10 done -----------------------------------------------------------
    def page_done(self):
        w, v = self._page()
        v.addStretch(1)
        big = QLabel()
        big.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pm = set_themed_svg(big, env.home / "winsteam-logo.svg", width=260)
        if pm is not None:
            big.setPixmap(pm)
        v.addWidget(big)
        v.addSpacing(10)
        h = ui.heading("Ready to play!", 24)
        h.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(h)
        self.done_note = ui.body("", ui.DIM)
        self.done_note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(self.done_note)
        v.addSpacing(16)
        row = QHBoxLayout()
        row.addStretch(1)
        b1 = QPushButton("Launch Windows Steam")
        b1.setObjectName("next")
        b1.clicked.connect(self._launch_client_and_close)
        row.addWidget(b1)
        b2 = QPushButton("Open the game launcher")
        b2.setObjectName("copy")
        b2.clicked.connect(self._launch_launcher_and_close)
        row.addWidget(b2)
        row.addStretch(1)
        v.addLayout(row)
        v.addStretch(2)
        return w

    def _done_text(self):
        parts = []
        problems = getattr(self, "_problems", [])
        if problems:
            parts.append(" ".join(problems + [FINISH_RETRY_NOTE]))
        if not getattr(self, "_signed_in", True):
            if self.boxes["migrate-launchopts"].isChecked():
                parts.append(NOT_SIGNED_IN_NOTE + " " + LAUNCHOPTS_LATER_NOTE)
            else:
                parts.append(NOT_SIGNED_IN_NOTE)
        return "\n\n".join(parts)

    def _launcher_window(self):
        """The launcher this wizard was opened from, when it is on screen."""
        owner = self.parent()
        if (owner is not None and callable(getattr(owner, "launch_client", None))
                and owner.isVisible()):
            return owner
        return None

    def _launch_client_and_close(self):
        owner = self._launcher_window()
        if owner is not None:
            # The launcher starts it, once this dialog is gone: the client's
            # output goes to its Run Log and its end is reported by a window
            # that is still there. Started from here, the client belonged to
            # a closed dialog, which raised "Windows Steam did not start"
            # from nowhere when the client was stopped later (2026-11-27).
            self.accept()
            QTimer.singleShot(0, owner.launch_client)
            return
        self._open_client()
        self.accept()

    def _launch_launcher_and_close(self):
        owner = self._launcher_window()
        if owner is not None:
            # Opened from the launcher, which is the only way in: it is
            # already there, behind this dialog. Starting another one put two
            # launcher windows on the same games (seen 2026-11-27).
            self.accept()
            owner.raise_()
            owner.activateWindow()
            return
        script = env.home / "winsteam_launcher.py"
        try:
            # Not detached silently: if the launcher cannot start, say so here
            # rather than closing the wizard onto an empty desktop.
            # No pipe: once this returns, nothing is left to drain it, and a
            # launcher that keeps writing would block on a full buffer.
            proc = subprocess.Popen(["python3", str(script)],
                                    start_new_session=True,
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
        except Exception as e:
            OutputDialog(self, "Could not start the launcher", str(e), "").exec()
            return
        try:
            out = proc.communicate(timeout=3)[0]
        except subprocess.TimeoutExpired:
            out = b""            # still running, which is what we want
        else:
            if proc.returncode not in (0, None):
                summary, tail = failure_message(
                    "winsteam_launcher.py", proc.returncode, 0,
                    (out or b"").decode("utf-8", "replace"))
                OutputDialog(self, "The launcher did not start", summary,
                             tail).exec()
                return
        self.accept()

    # ---- navigation --------------------------------------------------------
    PAGE_STAGES = 5
    PAGE_PERMS = 6
    PAGE_CONFIRM = 7
    PAGE_INSTALL = 8
    PAGE_LOGIN = 9
    PAGE_DONE = 10

    def _flatpak_step_needed(self):
        return bool(env.flatpak)

    def _sync_rail(self):
        titles = list(STEP_TITLES)
        if not self._flatpak_step_needed():
            titles.pop(6)
        self.rail.set_titles(titles)

    def _rail_index(self, page):
        if not self._flatpak_step_needed() and page > self.PAGE_PERMS:
            return page - 1
        return page

    def show_page(self, idx):
        self.index = idx
        self.pages.setCurrentIndex(idx)
        self.rail.set_current(self._rail_index(idx))
        page = self.pages.widget(idx)
        self._anim = ui.fade_in(page)
        if idx == self.PAGE_DONE:
            self.done_note.setText(self._done_text())
            # Dim, as the page made it, unless a step did not work.
            ui.set_tone(self.done_note,
                        "warning" if getattr(self, "_problems", []) else "muted")
        elif idx == self.PAGE_STAGES:
            self._sync_beta_box()
        elif idx == self.PAGE_PERMS:
            self.refresh_perms()
        elif idx == self.PAGE_CONFIRM:
            self.refresh_summary()
        self._refresh_nav()

    def _refresh_nav(self):
        idx = self.index
        # Back is available on every page except the first. Blocking it on the
        # last two assumed nobody would want to re-read the install log or
        # change a setting after signing in, which is not a call this dialog
        # should be making. The only exception is while an install is actually
        # running, where going back would leave a live process behind.
        installing = self.proc is not None
        self.back_btn.setVisible(idx > 0 and not installing)
        self.back_btn.setEnabled(not installing)
        self.next_btn.setVisible(idx < self.PAGE_LOGIN or idx == self.PAGE_INSTALL)
        labels = {
            0: "Get started",
            5: "Review permissions" if self._flatpak_step_needed() else "Review",
            self.PAGE_PERMS: "Review",
            self.PAGE_CONFIRM: "Install now",
            self.PAGE_INSTALL: "Continue",
        }
        self.next_btn.setText(labels.get(idx, "Next"))
        ok = True
        if idx == 1:
            ok = self.ack_box.isChecked()
        elif idx == 3:
            ok = bool(self.prefix_edit.text().strip())
        elif idx == self.PAGE_PERMS:
            ok = self._perm_ok
        elif idx == self.PAGE_INSTALL:
            ok = self._installed_ok and not installing
        self.next_btn.setEnabled(ok)

    def go_next(self):
        idx = self.index
        if idx == 5:
            # Straight to the confirmation when there is no sandbox to check.
            self.show_page(self.PAGE_PERMS if self._flatpak_step_needed()
                           else self.PAGE_CONFIRM)
            return
        if idx == self.PAGE_PERMS:
            self.show_page(self.PAGE_CONFIRM)
            return
        if idx == self.PAGE_CONFIRM:
            self.show_page(self.PAGE_INSTALL)
            QTimer.singleShot(250, self.start_install)
            return
        if idx == self.PAGE_INSTALL:
            if not self._installed_ok:
                self.start_install()
                return
            self.show_page(self.PAGE_LOGIN)
            return
        if idx >= self.pages.count() - 1:
            return
        self.show_page(idx + 1)

    def go_back(self):
        idx = self.index
        if idx == self.PAGE_CONFIRM and not self._flatpak_step_needed():
            self.show_page(5)
            return
        if idx == self.PAGE_INSTALL:
            self.show_page(self.PAGE_CONFIRM)
            return
        if idx > 0:
            self.show_page(idx - 1)
