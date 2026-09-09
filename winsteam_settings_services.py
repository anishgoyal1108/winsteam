"""Configuration and operational services for the WinSteam settings UI.

Kept out of winsteam-launcher.py so the launcher stays a per-game editor. Two
dialogs live here:

  SettingsActions application-wide configuration and maintenance operations
                  shared by the composed settings dialog.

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

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QListWidgetItem,
    QMessageBox,
)
from winsteam_env import assign_drive_letters, env, windows_path_for
from winsteam_env_options import ENV_OPTIONS
from winsteam_theme import set_tone

# There is one setup wizard and it lives in its own module: it is a guided
# installer, not a settings dialog, and keeping both in one file made each
# harder to follow. Re-exported here so `from winsteam_settings import
# SetupWizard` keeps working for every existing caller.
from winsteam_wizard import SetupWizard  # noqa: F401

CONFIG = Path(
    os.environ.get("WINSTEAM_CONFIG")
    or Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    / "winsteam"
    / "config"
)

# Application-wide environment offered as checkboxes. Anything not listed can
# still be typed into the free-form box; these are just the common ones.
GLOBAL_ENV_CHOICES = [
    (option.pair, option.description) for option in ENV_OPTIONS
]


# ---------------------------------------------------------------------------
# config file read/write, preserving comments and unknown keys
# ---------------------------------------------------------------------------
def read_config() -> dict:
    out = {}
    try:
        # A hand-edited config can hold bytes that are not UTF-8. Reading it is
        # the first thing the launcher does, so it degrades rather than dies.
        text = CONFIG.read_text(errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip()
    return out


def write_config(updates: dict):
    """Rewrite only the keys given; every comment and unrelated key survives.

    Raises ValueError for a value the file cannot represent and OSError when
    the existing config cannot be read, rather than writing a config that
    silently loses what was already there.
    """
    for key, value in updates.items():
        if "\n" in str(value) or "\r" in str(value):
            raise ValueError(f"{key} cannot hold a line break")
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    if CONFIG.exists():
        # surrogateescape so unrelated lines survive a round trip byte for
        # byte, whatever encoding they happen to be in.
        lines = CONFIG.read_text(errors="surrogateescape").splitlines()
    else:
        lines = ["# winsteam config, written by the settings panel."]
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
    body = "\n".join(out).rstrip("\n") + "\n"
    # Written beside the target and renamed, so an interrupted save leaves the
    # previous config intact instead of a truncated one.
    tmp = CONFIG.with_name(CONFIG.name + ".new")
    tmp.write_text(body, errors="surrogateescape")
    os.replace(tmp, CONFIG)


def hid_devices():
    """Ask winsteam-hid.py what is plugged in. Never fatal: an empty list just
    means the picker falls back to free text."""
    try:
        r = subprocess.run(
            ["python3", str(env.home / "winsteam-hid.py"), "--json"],
            capture_output=True,
            text=True,
            timeout=10,
        )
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
        return any((env.steam_dir / n).is_file() for n in ("steam.exe", "Steam.exe"))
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
    if not str(path).strip():
        return None, "no path given"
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
            return None, (
                "that is a wine prefix, but this tool expects it to "
                "sit in a directory as 'pfx' (i.e. <root>/pfx/drive_c). "
                "Pick or create the parent directory instead."
            )
        return None, "no wine prefix found there (expected pfx/drive_c inside)"

    warn = None
    # protonfixes parses an app id out of the prefix path and raises IndexError
    # when there are no digits in it, which surfaces as an opaque crash at
    # launch. Cheap to catch here, miserable to diagnose later.
    warnings = []
    if not any(c.isdigit() for c in root.name):
        warnings.append(
            f"the directory name {root.name!r} has no digits in it. "
            "protonfixes reads an app id out of this path and fails "
            "without one, rename it (e.g. append -9999998) if games "
            "crash on launch."
        )
    if not any(
        (root / "pfx" / "drive_c" / "Program Files (x86)" / "Steam" / n).is_file()
        for n in ("steam.exe", "Steam.exe")
    ):
        warnings.append(
            "this looks like a wine prefix, but there is no Windows Steam "
            "client inside it yet. You can still register it and run the "
            "setup's client stage."
        )
    return root, ("\n\n".join(warnings) or None)


def register_prefix(root) -> None:
    write_config({"WINSTEAM_PREFIX_ROOT": str(root)})


def wineland_releases(timeout=25):
    """Published release tags, newest first. Network failures are not fatal:
    the dropdown falls back to "latest", which is what the updater does anyway
    when given no tag."""
    try:
        r = subprocess.run(
            ["sh", str(env.home / "winsteam-update.sh"), "list", "--plain"],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if r.returncode != 0:
            # The updater prints its diagnostics on stdout, and those are not
            # release tags: offering them as builds is worse than offering none.
            return []
        return [l.strip() for l in r.stdout.splitlines() if l.strip()]
    except Exception:
        return []


def login_status():
    """Ask winsteam-login.py whether an account is signed in."""
    try:
        r = subprocess.run(
            ["python3", str(env.home / "winsteam-login.py"), "--json"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        return json.loads(r.stdout) if r.stdout.strip() else {}
    except Exception:
        return {}


def detect_steam():
    """Ask winsteam-detect.py what Linux Steam installs exist."""
    try:
        r = subprocess.run(
            ["python3", str(env.home / "winsteam-detect.py"), "--json"],
            capture_output=True,
            text=True,
            timeout=30,
        )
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


class SettingsActions(QDialog):
    """Operational settings slots used by the composed dialog.

    The presentation lives in winsteam_settings_dialog.py; this class keeps
    the established prefix, library, update, review, and reset behavior.
    """

    # ---- maintenance ------------------------------------------------------
    def open_logs(self):
        from winsteam_logs import LogViewer

        LogViewer(self).exec()

    def regen_shortcuts(self):
        script = env.home / "gen-game-shortcuts.sh"
        if not script.is_file():
            QMessageBox.warning(self, "Not found", f"{script} is missing.")
            return
        try:
            r = subprocess.run(
                ["sh", str(script)], capture_output=True, text=True, timeout=600
            )
        except subprocess.TimeoutExpired:
            QMessageBox.warning(
                self,
                "Desktop shortcuts",
                "The shortcut generator did not finish. A library folder on an "
                "unresponsive mount will do that; check the library list.",
            )
            return
        if r.returncode != 0:
            QMessageBox.warning(
                self,
                "Desktop shortcuts",
                (r.stderr or r.stdout or "the generator failed").strip()[-1500:],
            )
            return
        QMessageBox.information(
            self, "Desktop shortcuts", (r.stdout or "done").strip()[-1500:]
        )

    def check_wineland(self):
        installed = env.installed_tag()
        tags = wineland_releases()
        if not tags:
            QMessageBox.warning(
                self,
                "Could not check",
                "GitHub could not be reached, so the release list is unavailable.",
            )
            return
        newest = tags[0]
        if installed == newest:
            QMessageBox.information(
                self,
                "Wineland is up to date",
                f"The installed build is the newest release:\n\n{newest}",
            )
            return
        QMessageBox.information(
            self,
            "A newer Wineland build is available",
            f"Installed:\n{installed or 'nothing'}\n\nNewest:\n{newest}\n\n"
            "Replace the Proton version in the dropdown above, then press Save "
            "to install it.",
        )
        # Put the newest one in front of the user rather than making them find it.
        idx = self.proton_combo.findData(newest)
        if idx >= 0:
            self.proton_combo.setCurrentIndex(idx)

    def check_winsteam(self):
        script = env.home / "winsteam-selfupdate.sh"
        if not script.is_file():
            QMessageBox.warning(self, "Not available", "The updater is not installed.")
            return
        r = subprocess.run(
            ["sh", str(script), "check"], capture_output=True, text=True, timeout=60
        )
        out = (r.stdout or "").strip()
        if r.returncode == 10:
            if (
                QMessageBox.question(
                    self,
                    "Update available",
                    f"WinSteam has updates! Install?\n\n{out}",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                == QMessageBox.StandardButton.Yes
            ):
                ri = subprocess.run(
                    ["sh", str(script), "install"],
                    capture_output=True,
                    text=True,
                    timeout=600,
                )
                QMessageBox.information(
                    self, "Update", (ri.stdout or ri.stderr or "done").strip()[-1200:]
                )
        elif r.returncode == 0:
            QMessageBox.information(
                self, "Up to date", out or "WinSteam is up to date."
            )
        else:
            QMessageBox.warning(
                self,
                "Could not check",
                (r.stderr or out or "unknown error").strip()[-800:],
            )

    def reset_winsteam(self):
        """Two questions, then a second confirmation, because the wider option
        destroys a Steam install that can take hours to rebuild."""
        box = QMessageBox(self)
        box.setWindowTitle("Reset WinSteam")
        box.setText("What would you like to reset?")
        b_data = box.addButton(
            "Reset WinSteam data only", QMessageBox.ButtonRole.AcceptRole
        )
        b_all = box.addButton(
            "Reset everything", QMessageBox.ButtonRole.DestructiveRole
        )
        box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is b_data:
            everything = False
            first = (
                "Are you sure? This will cached data and saved settings "
                "for WinSteam! You will keep your proton prefix, and you "
                "can set it back again during first-time setup."
            )
        elif clicked is b_all:
            everything = True
            first = (
                "are you sure? this will also remove your literal winsteam "
                "installation in wine. if your games are on the c: drive "
                "in the wineprefix, then you will also have to reinstall "
                "your games. otherwise if they are outside the wineprefix "
                "mounted as a drive, then you will have to remount it "
                "during setup. Are you sure you want to proceed?"
            )
        else:
            return
        if (
            QMessageBox.question(
                self,
                "Reset WinSteam",
                first,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        if (
            QMessageBox.question(
                self,
                "Reset WinSteam",
                "Are you sure that you're sure?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            != QMessageBox.StandardButton.Yes
        ):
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
        # env.conf is the per-game file the launcher reads; the home copy is
        # the legacy location and may still be there.
        rm(env.conf)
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
        seen = {str(env.steam_root)} if env.steam_root else set()
        for path in [x for x in cfg.get("WINSTEAM_LIBRARIES", "").split(":") if x]:
            if path not in seen:
                seen.add(path)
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
        paths = [
            self._row_path(self.lib_list.item(i)) for i in range(self.lib_list.count())
        ]
        assigned = dict(assign_drive_letters(paths, self._pending_prefix_root()))
        for i in range(self.lib_list.count()):
            it = self.lib_list.item(i)
            path = self._row_path(it)
            detected = not it.data(Qt.ItemDataRole.UserRole)
            win = windows_path_for(path, assigned.get(path, "?"))
            suffix = "   (detected, always mounted)" if detected else ""
            it.setText(f"{win}      {path}{suffix}")

    def _update_lib_note(self):
        n = sum(
            1
            for i in range(self.lib_list.count())
            if self.lib_list.item(i).data(Qt.ItemDataRole.UserRole)
        )
        total = n + (1 if env.steam_root else 0)
        # Not "each as its own drive letter": the drive is mapped onto the
        # library's parent, so folders side by side on one disk share a letter.
        # Read the paths off the items rather than parsing them back out of the
        # display text, which would break the moment the display format changes.
        paths = [
            self._row_path(self.lib_list.item(i)) for i in range(self.lib_list.count())
        ]
        letters = len(
            {l for _p, l in assign_drive_letters(paths, self._pending_prefix_root())}
        )
        self.lib_note.setText(
            f"{total} folder(s) will be mounted, as {letters} drive letter(s). "
            "Folders on the same disk share a letter."
        )

    def add_library(self):
        d = QFileDialog.getExistingDirectory(
            self, "Add a Steam library folder", str(Path.home())
        )
        if not d:
            return
        p = Path(d)
        # A library folder is one with steamapps in it. Accept a pick of the
        # steamapps directory itself, which is the obvious mistake.
        if p.name == "steamapps":
            p = p.parent
        if not (p / "steamapps").is_dir():
            QMessageBox.warning(
                self,
                "Not a Steam library",
                f"{p} has no steamapps folder in it.\n\nPick the folder that "
                "contains steamapps, for example a SteamLibrary directory on "
                "another disk.",
            )
            return
        existing = [
            self.lib_list.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(self.lib_list.count())
        ]
        if str(p) in existing or (env.steam_root and p == Path(env.steam_root)):
            QMessageBox.information(
                self, "Already added", f"{p} is already in the list."
            )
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
                continue  # the detected install is not removable
            self.lib_list.takeItem(self.lib_list.row(it))
        # Removing a folder can free the letter a later folder was sharing, so
        # the remaining rows are re-rendered rather than left showing stale ones.
        self._relabel_libraries()
        self._update_lib_note()

    def collect_libraries(self):
        return ":".join(
            filter(
                None,
                (
                    self.lib_list.item(i).data(Qt.ItemDataRole.UserRole)
                    for i in range(self.lib_list.count())
                ),
            )
        )

    def review_critical_changes(self, updates):
        """Show the review dialog when something risky changed.

        Returns True to continue saving. The environment handed to the checker
        describes the settings as they WOULD be, because verifying the ones
        already on disk would answer a question nobody asked.
        """
        from winsteam_review import (
            ChangeReview,
            proton_change_note,
            vet_library,
            vet_prefix,
        )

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
            notes.append(
                (
                    "caution",
                    "Pointing WinSteam at a different prefix does not "
                    "move anything. Games installed to the old prefix's "
                    "C: drive stay there, and the new one starts empty "
                    "unless it already holds an installation.",
                )
            )
        if new_tag and new_tag != old_tag:
            changes.append(("Proton build", old_tag, new_tag))
            n = proton_change_note(old_tag, new_tag, wineland_releases())
            if n:
                notes.append(n)
        added = [x for x in new_libs if x not in old_libs]
        removed = [x for x in old_libs if x not in new_libs]
        if added or removed:
            changes.append(
                (
                    "Steam libraries",
                    ", ".join(old_libs) or "(none)",
                    ", ".join(new_libs) or "(none)",
                )
            )
            for lib in added:
                notes.append(vet_library(lib))
            if removed:
                notes.append(
                    (
                        "caution",
                        "Removing a library unmounts its drive letter. "
                        "Games installed there will show as missing in "
                        "the Windows client until it is added back.",
                    )
                )
        if not changes:
            return True

        # A folder that cannot work at all is refused outright rather than
        # offered as something to acknowledge.
        blocking = [m for lvl, m in notes if lvl == "invalid"]
        if blocking:
            QMessageBox.warning(
                self, "Cannot save these settings", "\n\n".join(blocking)
            )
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
        if (
            QMessageBox.question(
                self,
                "Install this Proton build?",
                f"Download and install:\n\n{want}\n\nYour wine prefix, games "
                "and Steam install are kept. Proton upgrades the prefix in "
                "place the next time it starts.\n\nThis downloads a few "
                "hundred MB and takes a few minutes.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            r = subprocess.run(
                ["sh", str(env.home / "winsteam-update.sh"), "update", want],
                capture_output=True,
                text=True,
                timeout=1800,
            )
        except Exception as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Install failed", str(e))
            return
        QApplication.restoreOverrideCursor()
        if r.returncode == 0:
            QMessageBox.information(
                self,
                "Proton build installed",
                f"{want} is now in use.\n\nThe previous build was kept for rollback.",
            )
            env.__init__()
        else:
            QMessageBox.warning(
                self,
                "Install failed",
                (r.stderr or r.stdout or "unknown error").strip()[-1000:],
            )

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

    def browse_prefix(self):
        d = QFileDialog.getExistingDirectory(
            self, "Locate a wine prefix", self.prefix_edit.text() or str(Path.home())
        )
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
            set_tone(self.prefix_note, "warning")
            self.prefix_note.setText(msg)
        elif msg:
            set_tone(self.prefix_note, "warning")
            self.prefix_note.setText(msg)
        else:
            set_tone(self.prefix_note, "success")
            self.prefix_note.setText("Windows Steam client found here.")


# ---------------------------------------------------------------------------
