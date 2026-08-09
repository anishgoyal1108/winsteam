"""Settings panel and first-run setup wizard for the Windows Steam launcher.

Kept out of winsteam-launcher.py so the launcher stays a per-game editor. Two
dialogs live here:

  SettingsDialog  application-wide behaviour: environment applied to every
                  session, the display backend, and which HID devices get raw
                  HID. These were previously constants inside shell scripts,
                  which quietly meant "correct for one machine".

  SetupWizard     first-time deployment. Every stage is a checkbox the user can
                  decline, because several of them touch things outside this
                  tool -- replacing desktop entries, changing the default
                  steam:// handler, writing into game directories.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QComboBox, QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMessageBox, QApplication, QFileDialog, QPushButton, QScrollArea, QFrame,
    QVBoxLayout, QWidget,
)

from winsteam_env import assign_drive_letters, env, windows_path_for
from winsteam_icons import svg_icon

# There is one setup wizard and it lives in its own module: it is a guided
# installer, not a settings dialog, and keeping both in one file made each
# harder to follow. Re-exported here so `from winsteam_settings import
# SetupWizard` keeps working for every existing caller.
from winsteam_wizard import SetupWizard          # noqa: F401

CONFIG = Path(os.environ.get("WINSTEAM_CONFIG") or
              Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
              / "winsteam" / "config")

# Application-wide environment offered as checkboxes. Anything not listed can
# still be typed into the free-form box; these are just the common ones.
GLOBAL_ENV_CHOICES = [
    ("MANGOHUD=1", "MangoHud overlay in every game"),
    ("PROTON_LOG=1", "Proton logging (writes $HOME/steam-<appid>.log)"),
    ("WINEDEBUG=-all", "Silence wine debug output (slightly faster)"),
    ("DXVK_LOG_LEVEL=none", "Silence DXVK logging"),
    ("VKD3D_DEBUG=none", "Silence vkd3d-proton logging"),
    ("DXVK_HDR=1", "Offer HDR to DXVK titles (needs an HDR output)"),
    ("PROTON_NO_ESYNC=1", "Disable esync (only for titles that need it)"),
    ("PROTON_NO_FSYNC=1", "Disable fsync (only for titles that need it)"),
    ("PROTON_CLOAK_OCCLUDERS=cover",
     "Stop the client freezing while a game runs (cloak occluded windows)"),
    ("PROTON_DXVK_LOWLATENCY=1",
     "Use the low latency DXVK fork (D3D9/10/11)"),
    ("PROTON_VKD3D_LOWLATENCY=1",
     "Use the low latency vkd3d-proton fork (D3D12)"),
    ("LOW_LATENCY_LAYER=1",
     "Enable the low latency Vulkan layer"),
]


# ---------------------------------------------------------------------------
# config file read/write, preserving comments and unknown keys
# ---------------------------------------------------------------------------
def read_config() -> dict:
    out = {}
    try:
        for line in CONFIG.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def write_config(updates: dict):
    """Rewrite only the keys given; every comment and unrelated key survives."""
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    try:
        lines = CONFIG.read_text().splitlines()
    except OSError:
        lines = ["# winsteam config, written by the settings panel."]
    seen = set()
    for i, line in enumerate(lines):
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k = s.split("=", 1)[0].strip()
        if k in updates:
            if k in seen:
                continue
            seen.add(k)
            lines[i] = f"{k}={updates[k]}"
    for k, v in updates.items():
        if k not in seen:
            lines.append(f"{k}={v}")
    CONFIG.write_text("\n".join(lines).rstrip("\n") + "\n")


def hid_devices():
    """Ask winsteam-hid.py what is plugged in. Never fatal: an empty list just
    means the picker falls back to free text."""
    try:
        r = subprocess.run(["python3", str(env.home / "winsteam-hid.py"), "--json"],
                           capture_output=True, text=True, timeout=10)
        return json.loads(r.stdout) if r.returncode == 0 else []
    except Exception:
        return []


# ---------------------------------------------------------------------------
# wine prefix registration
# ---------------------------------------------------------------------------
# The prefix is what makes an install "set up": everything else (the compat
# tool, the patches, the client) is either shared or lives inside it. So the
# launcher gates on this, and a user who already has a prefix from an earlier
# install can point at it instead of building a new one.

def prefix_registered() -> bool:
    """True when a Windows Steam client actually exists at the resolved prefix.

    Deliberately checks for steam.exe rather than just a config key: a key
    pointing at a directory that was moved or deleted is not a working setup,
    and silently loading an empty launcher is worse than offering the wizard.
    """
    try:
        # SteamSetup.exe writes "Steam.exe"; other routes produce "steam.exe".
        # Wine is case-insensitive, Linux is not, and checking one spelling
        # reports a working install as missing.
        return any((env.steam_dir / n).is_file()
                   for n in ("steam.exe", "Steam.exe"))
    except OSError:
        return False


def normalize_prefix_root(path):
    """Map whatever the user picked in the file dialog onto the prefix root.

    People reasonably point at any of three levels, so accept all of them:
        <root>                              (contains pfx/)
        <root>/pfx                          (contains drive_c/)
        <root>/pfx/drive_c/Program Files (x86)/Steam
    Returns (root: Path, warning: str|None), or (None, reason) if it is not a
    wine prefix at all.
    """
    p = Path(path).expanduser().resolve()
    if not p.is_dir():
        return None, "that path is not a directory"

    root = None
    if (p / "pfx" / "drive_c").is_dir():
        root = p
    elif p.name == "pfx" and (p / "drive_c").is_dir():
        root = p.parent
    else:
        # Walk up from a deeper pick until the pfx/drive_c pair appears.
        for anc in p.parents:
            if anc.name == "pfx" and (anc / "drive_c").is_dir():
                root = anc.parent
                break
    if root is None:
        if (p / "drive_c").is_dir():
            return None, ("that is a wine prefix, but this tool expects it to "
                          "sit in a directory as 'pfx' (i.e. <root>/pfx/drive_c). "
                          "Pick or create the parent directory instead.")
        return None, "no wine prefix found there (expected pfx/drive_c inside)"

    warn = None
    # protonfixes parses an app id out of the prefix path and raises IndexError
    # when there are no digits in it, which surfaces as an opaque crash at
    # launch. Cheap to catch here, miserable to diagnose later.
    if not any(c.isdigit() for c in root.name):
        warn = (f"the directory name {root.name!r} has no digits in it. "
                "protonfixes reads an app id out of this path and fails "
                "without one, rename it (e.g. append -9999998) if games "
                "crash on launch.")
    elif not any((root / "pfx" / "drive_c" / "Program Files (x86)" / "Steam" /
                  n).is_file() for n in ("steam.exe", "Steam.exe")):
        warn = ("this looks like a wine prefix, but there is no Windows Steam "
                "client inside it yet. You can still register it and run the "
                "setup's client stage.")
    return root, warn


def register_prefix(root) -> None:
    write_config({"WINSTEAM_PREFIX_ROOT": str(root)})


def wineland_releases(timeout=25):
    """Published release tags, newest first. Network failures are not fatal:
    the dropdown falls back to "latest", which is what the updater does anyway
    when given no tag."""
    try:
        r = subprocess.run(["sh", str(env.home / "winsteam-update.sh"),
                            "list", "--plain"],
                           capture_output=True, text=True, timeout=timeout)
        return [l.strip() for l in r.stdout.splitlines() if l.strip()]
    except Exception:
        return []


def login_status():
    """Ask winsteam-login.py whether an account is signed in."""
    try:
        r = subprocess.run(["python3", str(env.home / "winsteam-login.py"),
                            "--json"], capture_output=True, text=True, timeout=30)
        return json.loads(r.stdout) if r.stdout.strip() else {}
    except Exception:
        return {}


def detect_steam():
    """Ask winsteam-detect.py what Linux Steam installs exist."""
    try:
        r = subprocess.run(["python3", str(env.home / "winsteam-detect.py"), "--json"],
                           capture_output=True, text=True, timeout=30)
        return json.loads(r.stdout) if r.stdout.strip() else []
    except Exception:
        return []


# ---------------------------------------------------------------------------
class _PendingEnv:
    """The settings as they would be after saving.

    The permission checker reads attributes off an env-like object, so this
    presents the pending values without mutating the real one: a review that
    ends in Cancel must leave nothing behind.
    """

    def __init__(self, prefix_root, extra_libraries):
        self.steam_root = env.steam_root
        self.compat_dir = env.compat_dir
        self.tool_dir = env.tool_dir
        self.prefix_root = Path(prefix_root) if prefix_root else env.prefix_root
        self.extra_libraries = [Path(x) for x in extra_libraries]

    @property
    def library_roots(self):
        out = []
        if self.steam_root:
            out.append(Path(self.steam_root))
        for p in self.extra_libraries:
            if p not in out:
                out.append(p)
        return out


class SettingsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Windows Steam, Settings")
        self.resize(760, 720)
        cfg = read_config()
        # The dialog outgrew the screen once maintenance and libraries were
        # added, and Qt was shrinking rows to fit rather than scrolling, which
        # is what clipped the group titles. Content scrolls; the buttons stay.
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        inner = QWidget()
        v = QVBoxLayout(inner)
        v.setContentsMargins(14, 14, 14, 8)
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)

        # -- what is actually installed ---------------------------------------
        # Read-only, at the top: every field below is a setting, and it is much
        # easier to reason about them when what they currently resolve to is on
        # the same screen.
        ig = QGroupBox("Current installation")
        il = QFormLayout(ig)
        tag = env.installed_tag() or "not installed"
        il.addRow("Proton build:", QLabel(tag))
        il.addRow("Compat tool:", QLabel(f"{env.tool}"))
        il.addRow("Steam library:", QLabel(str(env.steam_root or "not found")))
        _client = "installed" if any((env.steam_dir / n).is_file()
                                     for n in ("steam.exe", "Steam.exe")) \
                  else "not installed"
        il.addRow("Windows Steam:", QLabel(_client))
        for _r in range(il.rowCount()):
            _w = il.itemAt(_r, QFormLayout.ItemRole.FieldRole)
            if _w and _w.widget():
                _w.widget().setTextInteractionFlags(
                    Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addWidget(ig)

        # -- wine prefix ------------------------------------------------------
        # First, because it is the setting everything else operates inside.
        pg = QGroupBox("Wine prefix")
        pl = QVBoxLayout(pg)
        pl.addWidget(QLabel(
            "The prefix holding the Windows Steam client. Change this to use an "
            "install from elsewhere: the client, its library and its settings "
            "all live inside it."))
        prow = QHBoxLayout()
        self.prefix_edit = QLineEdit(cfg.get("WINSTEAM_PREFIX_ROOT",
                                             str(env.prefix_root)))
        browse = QPushButton("Browse...")
        browse.clicked.connect(self.browse_prefix)
        prow.addWidget(self.prefix_edit, 1)
        prow.addWidget(browse)
        pl.addLayout(prow)
        self.prefix_note = QLabel("")
        self.prefix_note.setWordWrap(True)
        pl.addWidget(self.prefix_note)
        self.prefix_edit.textChanged.connect(self.check_prefix)
        # The prefix decides which dosdevices the letters come from, so the
        # library rows are re-rendered as it is edited rather than going stale.
        self.prefix_edit.textChanged.connect(self._prefix_changed)
        v.addWidget(pg)

        # -- proton build -----------------------------------------------------
        # Changing this does NOT touch the prefix. The prefix lives at its own
        # path and records which build made it; Proton upgrades it in place on
        # the next launch, so games, saves and the Steam install all survive.
        # Going backwards is the risky direction, which is why the note says so.
        bg = QGroupBox("Proton build")
        bl = QVBoxLayout(bg)
        self.proton_combo = QComboBox()
        bl.addWidget(self.proton_combo)
        self.proton_note = QLabel("Reading installed build\u2026")
        self.proton_note.setWordWrap(True)
        self.proton_note.setStyleSheet("color:palette(mid);")
        bl.addWidget(self.proton_note)
        bl.addWidget(QLabel(
            "Switching builds keeps your wine prefix, your games and your "
            "Steam install. Proton upgrades the prefix in place the next time "
            "it starts. Moving to an older build than the one that made the "
            "prefix is not supported by Proton and can fail."))
        v.addWidget(bg)

        # -- steam library folders --------------------------------------------
        lg = QGroupBox("Steam library folders")
        ll = QVBoxLayout(lg)
        ll.addWidget(QLabel(
            "These folders will be symlinked as separate drives under Steam."))
        self.lib_list = QListWidget()
        self.lib_list.setMinimumHeight(96)
        self.lib_list.setMaximumHeight(150)
        ll.addWidget(self.lib_list)
        lrow = QHBoxLayout()
        b_lib_add = QPushButton("  Add folder")
        b_lib_add.setIcon(svg_icon("plus", 14))
        b_lib_add.clicked.connect(self.add_library)
        b_lib_del = QPushButton("  Remove selected")
        b_lib_del.setIcon(svg_icon("minus", 14))
        b_lib_del.clicked.connect(self.del_library)
        lrow.addWidget(b_lib_add); lrow.addWidget(b_lib_del); lrow.addStretch(1)
        ll.addLayout(lrow)
        self.lib_note = QLabel("")
        self.lib_note.setWordWrap(True)
        self.lib_note.setStyleSheet("color:palette(mid);")
        ll.addWidget(self.lib_note)
        v.addWidget(lg)
        self.load_libraries()
        # Off the constructor: listing releases hits the network and must not
        # hold the dialog closed.
        QTimer.singleShot(50, self.load_proton_builds)

        # -- global environment ---------------------------------------------
        g = QGroupBox("Environment applied to every game")
        gl = QVBoxLayout(g)
        gl.addWidget(QLabel(
            "Applied to the whole Steam session. A game's own ENV= still wins, "
            "so this is a default rather than an override."))
        current = cfg.get("WINSTEAM_GLOBAL_ENV", "").split()
        self.env_boxes = []
        for pair, blurb in GLOBAL_ENV_CHOICES:
            cb = QCheckBox(f"{pair}, {blurb}")
            cb.setChecked(pair in current)
            cb.setProperty("pair", pair)
            self.env_boxes.append(cb)
            gl.addWidget(cb)
        extra = [p for p in current
                 if p not in [c for c, _ in GLOBAL_ENV_CHOICES]]
        gl.addWidget(QLabel("Additional VAR=VALUE pairs, space separated:"))
        self.env_extra = QLineEdit(" ".join(extra))
        gl.addWidget(self.env_extra)
        v.addWidget(g)

        # -- display backend --------------------------------------------------
        d = QGroupBox("Display backend")
        dl = QVBoxLayout(d)
        self.wayland = QCheckBox("Native Wayland (winewayland.drv)")
        self.wayland.setChecked(cfg.get("WINSTEAM_WAYLAND", "1") == "1")
        dl.addWidget(self.wayland)
        dl.addWidget(QLabel("Unchecked runs the session under XWayland instead."))
        v.addWidget(d)

        # -- raw HID ----------------------------------------------------------
        h = QGroupBox("Controllers (raw HID)")
        hl = QVBoxLayout(h)
        hl.addWidget(QLabel(
            "Tick the controllers that need raw HID. Leaving everything "
            "unticked is fine for most setups.\n"
            "Enabling it for every device is possible but costly: a game that "
            "enumerates HID at startup then has to walk them all, which has "
            "been seen to stall a title for ~26 seconds."))
        self.hid_list = QListWidget()
        self.hid_list.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        chosen = {t.strip() for t in cfg.get("WINSTEAM_HIDRAW", "").split(",") if t.strip()}
        self.hid_all = "1" in chosen
        for dev in hid_devices():
            label = (f"{dev['vidpid']}   {dev['name'][:44]}"
                     f"   [{dev['interfaces']} iface"
                     f"{'s' if dev['interfaces'] != 1 else ''}"
                     f"{', ' + ','.join(dev['kinds']) if dev['kinds'] else ''}]")
            it = QListWidgetItem(label)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if dev["vidpid"] in chosen
                             else Qt.CheckState.Unchecked)
            it.setData(Qt.ItemDataRole.UserRole, dev["vidpid"])
            self.hid_list.addItem(it)
        hl.addWidget(self.hid_list)
        self.hid_every = QCheckBox("Enable raw HID for every device (not recommended)")
        self.hid_every.setChecked(self.hid_all)
        hl.addWidget(self.hid_every)
        self.hid_manual = QLineEdit(",".join(sorted(
            t for t in chosen
            if t != "1" and t not in {d["vidpid"] for d in hid_devices()})))
        self.hid_manual.setPlaceholderText(
            "extra VID/PID entries for hardware not plugged in right now, e.g. 0x28DE/0x1205")
        hl.addWidget(self.hid_manual)
        v.addWidget(h)

        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save
                              | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.save)
        bb.rejected.connect(self.reject)
        # These are read when the Steam client session starts, and games inherit
        # them as children of steam.exe. Changing them while the client is up
        # therefore does nothing until it is restarted -- say so rather than
        # letting it look like the setting was ignored.
        # -- maintenance -------------------------------------------------------
        mg = QGroupBox("Maintenance")
        ml = QVBoxLayout(mg)
        r1 = QHBoxLayout()
        b_logs = QPushButton("  View logs")
        b_logs.setIcon(svg_icon("terminal", 14))
        b_logs.clicked.connect(self.open_logs)
        r1.addWidget(b_logs)
        b_short = QPushButton("  Regenerate desktop shortcuts")
        b_short.setIcon(svg_icon("refresh", 14))
        b_short.clicked.connect(self.regen_shortcuts)
        r1.addWidget(b_short)
        b_wl = QPushButton("  Check for Wineland updates")
        b_wl.setIcon(svg_icon("download", 14))
        b_wl.clicked.connect(self.check_wineland)
        r1.addWidget(b_wl)
        ml.addLayout(r1)
        r2 = QHBoxLayout()
        b_ws = QPushButton("  Check for WinSteam updates")
        b_ws.setIcon(svg_icon("download", 14))
        b_ws.clicked.connect(self.check_winsteam)
        r2.addWidget(b_ws)
        b_reset = QPushButton("  Reset WinSteam")
        b_reset.setIcon(svg_icon("warning", 14, "#ff8c1a"))
        b_reset.setStyleSheet("color:#ff8c1a;")
        b_reset.clicked.connect(self.reset_winsteam)
        r2.addWidget(b_reset)
        ml.addLayout(r2)
        v.addWidget(mg)

        note = QLabel("Applied when the Steam session starts. If the client is "
                      "already running, close it and launch again for changes "
                      "to take effect.")
        note.setWordWrap(True)
        v.addWidget(note)
        v.addStretch(1)
        bar = QWidget()
        _bl = QHBoxLayout(bar)
        _bl.setContentsMargins(14, 8, 14, 12)
        _bl.addWidget(bb)
        outer.addWidget(bar, 0)


    # ---- maintenance ------------------------------------------------------
    def open_logs(self):
        from winsteam_logs import LogViewer
        LogViewer(self).exec()

    def regen_shortcuts(self):
        script = env.home / "gen-game-shortcuts.sh"
        if not script.is_file():
            QMessageBox.warning(self, "Not found", f"{script} is missing.")
            return
        r = subprocess.run(["sh", str(script)], capture_output=True, text=True)
        QMessageBox.information(self, "Desktop shortcuts",
                                (r.stdout or "done").strip()[-1500:])

    def check_wineland(self):
        installed = env.installed_tag()
        tags = wineland_releases()
        if not tags:
            QMessageBox.warning(self, "Could not check",
                                "GitHub could not be reached, so the release "
                                "list is unavailable.")
            return
        newest = tags[0]
        if installed == newest:
            QMessageBox.information(
                self, "Wineland is up to date",
                f"The installed build is the newest release:\n\n{newest}")
            return
        QMessageBox.information(
            self, "A newer Wineland build is available",
            f"Installed:\n{installed or 'nothing'}\n\nNewest:\n{newest}\n\n"
            "Replace the Proton version in the dropdown above, then press Save "
            "to install it.")
        # Put the newest one in front of the user rather than making them find it.
        idx = self.proton_combo.findData(newest)
        if idx >= 0:
            self.proton_combo.setCurrentIndex(idx)

    def check_winsteam(self):
        script = env.home / "winsteam-selfupdate.sh"
        if not script.is_file():
            QMessageBox.warning(self, "Not available",
                                "The updater is not installed.")
            return
        r = subprocess.run(["sh", str(script), "check"],
                           capture_output=True, text=True, timeout=60)
        out = (r.stdout or "").strip()
        if r.returncode == 10:
            if QMessageBox.question(
                    self, "Update available",
                    f"WinSteam has updates! Install?\n\n{out}",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
            ) == QMessageBox.StandardButton.Yes:
                ri = subprocess.run(["sh", str(script), "install"],
                                    capture_output=True, text=True, timeout=600)
                QMessageBox.information(
                    self, "Update", (ri.stdout or ri.stderr or "done").strip()[-1200:])
        elif r.returncode == 0:
            QMessageBox.information(self, "Up to date",
                                    out or "WinSteam is up to date.")
        else:
            QMessageBox.warning(self, "Could not check",
                                (r.stderr or out or "unknown error").strip()[-800:])

    def reset_winsteam(self):
        """Two questions, then a second confirmation, because the wider option
        destroys a Steam install that can take hours to rebuild."""
        box = QMessageBox(self)
        box.setWindowTitle("Reset WinSteam")
        box.setText("What would you like to reset?")
        b_data = box.addButton("Reset WinSteam data only",
                               QMessageBox.ButtonRole.AcceptRole)
        b_all = box.addButton("Reset everything",
                              QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is b_data:
            everything = False
            first = ("Are you sure? This will cached data and saved settings "
                     "for WinSteam! You will keep your proton prefix, and you "
                     "can set it back again during first-time setup.")
        elif clicked is b_all:
            everything = True
            first = ("are you sure? this will also remove your literal winsteam "
                     "installation in wine. if your games are on the c: drive "
                     "in the wineprefix, then you will also have to reinstall "
                     "your games. otherwise if they are outside the wineprefix "
                     "mounted as a drive, then you will have to remount it "
                     "during setup. Are you sure you want to proceed?")
        else:
            return
        if QMessageBox.question(
                self, "Reset WinSteam", first,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if QMessageBox.question(
                self, "Reset WinSteam", "Are you sure that you're sure?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.do_reset(everything)

    def do_reset(self, everything):
        removed, failed = [], []

        def rm(path):
            path = Path(path)
            if not path.exists():
                return
            try:
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink()
                removed.append(str(path))
            except OSError as e:
                failed.append(f"{path}: {e.strerror}")

        rm(env.cache)
        rm(env.state / "session-appid")
        rm(CONFIG)
        rm(env.home / "winsteam-games.conf")
        if everything:
            # The prefix holds the Windows Steam install and anything installed
            # on C:, which is why this is behind two confirmations.
            rm(env.prefix_root)
        msg = f"Removed {len(removed)} item(s)."
        if failed:
            msg += "\n\nCould not remove:\n" + "\n".join(failed[:6])
        msg += "\n\nRun first-time setup to start again."
        QMessageBox.information(self, "Reset complete", msg)
        self.accept()

    # ---- library folders --------------------------------------------------
    def load_libraries(self):
        """The detected install is shown but not editable: it is where the
        compatibility tools live, so removing it would break the session."""
        self.lib_list.clear()
        cfg = read_config()
        # Rows in the order the install mounts them, so the letters shown are
        # the letters assigned: the detected install first, then the extras.
        rows = []
        if env.steam_root:
            rows.append((str(env.steam_root), True))
        for path in [x for x in cfg.get("WINSTEAM_LIBRARIES", "").split(":") if x]:
            if path != str(env.steam_root):
                rows.append((path, False))
        for path, detected in rows:
            it = QListWidgetItem("")
            it.setData(Qt.ItemDataRole.UserRole, "" if detected else path)
            if detected:
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            self.lib_list.addItem(it)
        self._relabel_libraries()
        self._update_lib_note()

    def _prefix_changed(self, _text=None):
        """Re-render the library rows for the prefix now being pointed at.

        Guarded: this fires on every keystroke, including while the rest of the
        dialog is still being built, and an exception escaping a Qt slot aborts
        the process rather than raising.
        """
        if getattr(self, "lib_list", None) is None:
            return
        try:
            self._relabel_libraries()
            self._update_lib_note()
        except Exception:
            pass

    def _pending_prefix_root(self):
        """The prefix the letters are predicted against: the one being typed,
        not the one last saved.

        Letters come from <prefix>/pfx/dosdevices, so a different prefix means
        different mappings. A half-typed path is normal here and falls back to
        the saved prefix; a missing dosdevices reads as "nothing mounted yet",
        which is the right prediction for a prefix that does not exist.
        """
        edit = getattr(self, "prefix_edit", None)
        text = edit.text().strip() if edit is not None else ""
        if not text:
            return env.prefix_root
        try:
            root, _msg = normalize_prefix_root(text)
        except Exception:
            root = None
        return root or text

    def _row_path(self, item):
        """The folder a row stands for. The detected install stores no path of
        its own, because it is not editable and is read from the environment."""
        return item.data(Qt.ItemDataRole.UserRole) or str(env.steam_root or "")

    def _relabel_libraries(self):
        """Rewrite every row's text.

        All rows, not just the changed one: a letter depends on the whole set,
        so adding or removing a folder can move another folder's letter. The
        Windows path is shown because a library is reached through a drive
        mapped onto its parent, so it differs from the Linux path.
        """
        paths = [self._row_path(self.lib_list.item(i))
                 for i in range(self.lib_list.count())]
        assigned = dict(assign_drive_letters(paths, self._pending_prefix_root()))
        for i in range(self.lib_list.count()):
            it = self.lib_list.item(i)
            path = self._row_path(it)
            detected = not it.data(Qt.ItemDataRole.UserRole)
            win = windows_path_for(path, assigned.get(path, "?"))
            suffix = "   (detected, always mounted)" if detected else ""
            it.setText(f"{win}      {path}{suffix}")

    def _update_lib_note(self):
        n = sum(1 for i in range(self.lib_list.count())
                if self.lib_list.item(i).data(Qt.ItemDataRole.UserRole))
        total = n + (1 if env.steam_root else 0)
        # Not "each as its own drive letter": the drive is mapped onto the
        # library's parent, so folders side by side on one disk share a letter.
        # Read the paths off the items rather than parsing them back out of the
        # display text, which would break the moment the display format changes.
        paths = [self._row_path(self.lib_list.item(i))
                 for i in range(self.lib_list.count())]
        letters = len({l for _p, l in
                       assign_drive_letters(paths, self._pending_prefix_root())})
        self.lib_note.setText(
            f"{total} folder(s) will be mounted, as {letters} drive letter(s). "
            "Folders on the same disk share a letter.")

    def add_library(self):
        d = QFileDialog.getExistingDirectory(
            self, "Add a Steam library folder", str(Path.home()))
        if not d:
            return
        p = Path(d)
        # A library folder is one with steamapps in it. Accept a pick of the
        # steamapps directory itself, which is the obvious mistake.
        if p.name == "steamapps" and (p / "common").is_dir():
            p = p.parent
        if not (p / "steamapps").is_dir():
            QMessageBox.warning(
                self, "Not a Steam library",
                f"{p} has no steamapps folder in it.\n\nPick the folder that "
                "contains steamapps, for example a SteamLibrary directory on "
                "another disk.")
            return
        existing = [self.lib_list.item(i).data(Qt.ItemDataRole.UserRole)
                    for i in range(self.lib_list.count())]
        if str(p) in existing or (env.steam_root and p == Path(env.steam_root)):
            QMessageBox.information(self, "Already added",
                                    f"{p} is already in the list.")
            return
        # Added through the same renderer as every other row, so the new folder
        # shows the drive it will become instead of a bare path. Adding one can
        # also change what letter a later folder gets, so the whole list is
        # rebuilt rather than appended to.
        it = QListWidgetItem(str(p))
        it.setData(Qt.ItemDataRole.UserRole, str(p))
        self.lib_list.addItem(it)
        self._relabel_libraries()
        self._update_lib_note()

    def del_library(self):
        for it in self.lib_list.selectedItems():
            if not it.data(Qt.ItemDataRole.UserRole):
                continue          # the detected install is not removable
            self.lib_list.takeItem(self.lib_list.row(it))
        # Removing a folder can free the letter a later folder was sharing, so
        # the remaining rows are re-rendered rather than left showing stale ones.
        self._relabel_libraries()
        self._update_lib_note()

    def collect_libraries(self):
        return ":".join(
            filter(None, (self.lib_list.item(i).data(Qt.ItemDataRole.UserRole)
                          for i in range(self.lib_list.count()))))

    def review_critical_changes(self, updates):
        """Show the review dialog when something risky changed.

        Returns True to continue saving. The environment handed to the checker
        describes the settings as they WOULD be, because verifying the ones
        already on disk would answer a question nobody asked.
        """
        from winsteam_review import (ChangeReview, proton_change_note,
                                     vet_library, vet_prefix)

        old_prefix = str(env.prefix_root or "")
        new_prefix = updates.get("WINSTEAM_PREFIX_ROOT", old_prefix)
        old_libs = [str(p) for p in (env.extra_libraries or [])]
        new_libs = [x for x in updates.get("WINSTEAM_LIBRARIES", "").split(":") if x]
        old_tag = env.installed_tag() or ""
        new_tag = self.proton_combo.currentData() or old_tag

        changes, notes = [], []
        if new_prefix and new_prefix != old_prefix:
            changes.append(("Wine prefix", old_prefix, new_prefix))
            notes.append(vet_prefix(new_prefix))
            notes.append(("caution",
                          "Pointing WinSteam at a different prefix does not "
                          "move anything. Games installed to the old prefix's "
                          "C: drive stay there, and the new one starts empty "
                          "unless it already holds an installation."))
        if new_tag and new_tag != old_tag:
            changes.append(("Proton build", old_tag, new_tag))
            n = proton_change_note(old_tag, new_tag, wineland_releases())
            if n:
                notes.append(n)
        added = [x for x in new_libs if x not in old_libs]
        removed = [x for x in old_libs if x not in new_libs]
        if added or removed:
            changes.append(("Steam libraries",
                            ", ".join(old_libs) or "(none)",
                            ", ".join(new_libs) or "(none)"))
            for lib in added:
                notes.append(vet_library(lib))
            if removed:
                notes.append(("caution",
                              "Removing a library unmounts its drive letter. "
                              "Games installed there will show as missing in "
                              "the Windows client until it is added back."))
        if not changes:
            return True

        # A folder that cannot work at all is refused outright rather than
        # offered as something to acknowledge.
        blocking = [m for lvl, m in notes if lvl == "invalid"]
        if blocking:
            QMessageBox.warning(self, "Cannot save these settings",
                                "\n\n".join(blocking))
            return False

        after = _PendingEnv(new_prefix, new_libs)
        dlg = ChangeReview(self, changes, notes, after, bool(env.flatpak))
        return dlg.exec() == QDialog.DialogCode.Accepted

    def apply_proton_choice(self):
        """Install the selected build if it is not the one already in use.

        Done after the config is written so the rest of the settings are saved
        even if the download fails.
        """
        want = self.proton_combo.currentData() or ""
        if not want or want == getattr(self, "_proton_start", ""):
            return
        if QMessageBox.question(
                self, "Install this Proton build?",
                f"Download and install:\n\n{want}\n\nYour wine prefix, games "
                "and Steam install are kept. Proton upgrades the prefix in "
                "place the next time it starts.\n\nThis downloads a few "
                "hundred MB and takes a few minutes.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            r = subprocess.run(
                ["sh", str(env.home / "winsteam-update.sh"), "update", want],
                capture_output=True, text=True, timeout=1800)
        except Exception as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Install failed", str(e))
            return
        QApplication.restoreOverrideCursor()
        if r.returncode == 0:
            QMessageBox.information(
                self, "Proton build installed",
                f"{want} is now in use.\n\nThe previous build was kept for "
                "rollback.")
            env.__init__()
        else:
            QMessageBox.warning(
                self, "Install failed",
                (r.stderr or r.stdout or "unknown error").strip()[-1000:])

    def local_tags(self):
        """Release tags that are unpacked in compatibilitytools.d.

        A build can be on disk without being the one in use, so "installed" and
        "in use" are different labels and only the real one gets each.
        """
        out = set()
        try:
            for d in env.compat_dir.iterdir():
                vf = d / "version"
                if vf.is_file():
                    parts = vf.read_text(errors="replace").split()
                    if len(parts) > 1:
                        out.add(parts[1])
        except OSError:
            pass
        return out

    def load_proton_builds(self):
        in_use = env.installed_tag()
        local = self.local_tags()
        self.proton_combo.clear()
        if in_use:
            self.proton_combo.addItem(f"{in_use}   (in use)", in_use)
        self.proton_note.setText(
            "Switching build downloads it and re-applies the patches."
            if in_use else "No compatibility tool is installed yet.")
        for t in wineland_releases():
            if t == in_use:
                continue
            self.proton_combo.addItem(
                t + ("   (installed)" if t in local else ""), t)
        if not in_use and self.proton_combo.count():
            self.proton_combo.setCurrentIndex(0)
        self._proton_start = self.proton_combo.currentData() or ""

    def browse_prefix(self):
        d = QFileDialog.getExistingDirectory(
            self, "Locate a wine prefix", self.prefix_edit.text() or str(Path.home()))
        if d:
            root, msg = normalize_prefix_root(d)
            if root is None:
                QMessageBox.warning(self, "Not a wine prefix", msg)
                return
            self.prefix_edit.setText(str(root))

    def check_prefix(self, _text=None):
        """Live feedback, but never blocking -- a path that does not exist yet is
        legitimate if the user is about to run setup into it."""
        t = self.prefix_edit.text().strip()
        if not t:
            self.prefix_note.setText("")
            return
        root, msg = normalize_prefix_root(t)
        if root is None:
            self.prefix_note.setStyleSheet("color:#f57c00;")
            self.prefix_note.setText(msg)
        elif msg:
            self.prefix_note.setStyleSheet("color:#f57c00;")
            self.prefix_note.setText(msg)
        else:
            self.prefix_note.setStyleSheet("color:#2e7d32;")
            self.prefix_note.setText("Windows Steam client found here.")

    def save(self):
        pairs = [cb.property("pair") for cb in self.env_boxes if cb.isChecked()]
        pairs += [p for p in self.env_extra.text().split() if "=" in p]

        if self.hid_every.isChecked():
            hid = "1"
        else:
            ticked = []
            for i in range(self.hid_list.count()):
                it = self.hid_list.item(i)
                if it.checkState() == Qt.CheckState.Checked:
                    ticked.append(it.data(Qt.ItemDataRole.UserRole))
            ticked += [t.strip() for t in self.hid_manual.text().split(",") if t.strip()]
            hid = ",".join(dict.fromkeys(ticked))

        updates = {
            "WINSTEAM_LIBRARIES": self.collect_libraries(),
            "WINSTEAM_GLOBAL_ENV": " ".join(dict.fromkeys(pairs)),
            "WINSTEAM_WAYLAND": "1" if self.wayland.isChecked() else "0",
            "WINSTEAM_HIDRAW": hid,
        }
        pt = self.prefix_edit.text().strip()
        if pt:
            updates["WINSTEAM_PREFIX_ROOT"] = pt

        # Prefix, Proton build and libraries can break an installation, so a
        # change to any of them is reviewed before it is written: the folder is
        # vetted, the risk is spelled out, and under Flatpak the sandbox has to
        # be verified against the NEW values before Save is allowed.
        if not self.review_critical_changes(updates):
            return
        write_config(updates)
        self.apply_proton_choice()
        QMessageBox.information(
            self, "Saved",
            "Settings written to\n" + str(CONFIG) +
            "\n\nThey apply to the next Steam session: the environment is "
            "fixed once the client starts, so a running session keeps the old "
            "values.")
        self.accept()


# ---------------------------------------------------------------------------
