"""Configuration and operational services for the WinSteam settings UI."""

import json
from datetime import datetime
import os
import re
import shutil
import subprocess
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
)
from winsteam.env import (
    assign_drive_letters, config_path, env, library_folder_of,
    pending_prefix_root, prefix_root_of, read_config, steam_client_in,
    steam_dir_of, windows_path_for, winsteam_session_running, write_config,
)
import winsteam.compat as compat_mod
from winsteam import hid, linux_mapping, logs, review, tools_library
from winsteam.atomicfile import atomic_write
from winsteam.game_env.options import ENV_OPTIONS
from winsteam.logs import Runner
from winsteam.settings import backup as backup_mod
from winsteam.ui.theme import set_tone

# Application-wide environment offered as checkboxes; anything else goes in the free-form box.
GLOBAL_ENV_CHOICES = [
    (option.pair, option.description) for option in ENV_OPTIONS
]


def hid_devices():
    """The HID devices plugged in; an empty list makes the picker fall back to free text."""
    try:
        return hid.devices()
    except OSError:
        return []


def windows_client_installed() -> bool:
    """True when steam.exe exists at the resolved prefix, not just a config key that names it."""
    return steam_client_in(env.steam_dir)


def _prefix_root_warnings(root):
    """Non-fatal things worth saying about an otherwise usable prefix root."""
    warnings = []
    # protonfixes parses an app id out of the prefix path and raises IndexError without digits.
    if not any(c.isdigit() for c in root.name):
        warnings.append(
            f"the directory name {root.name!r} has no digits in it. "
            "protonfixes reads an app id out of this path and fails "
            "without one, rename it (e.g. append -9999998) if games "
            "crash on launch."
        )
    if not steam_client_in(steam_dir_of(root)):
        warnings.append(
            "this looks like a wine prefix, but there is no Windows Steam "
            "client inside it yet. You can still register it and run the "
            "setup's client stage."
        )
    return warnings


def normalize_prefix_root(path: str | Path) -> tuple[Path | None, str | None]:
    """Map the picked folder, at any of three depths, to (root, warning) or (None, reason)."""
    if not str(path).strip():
        return None, "no path given"
    p = Path(path).expanduser().resolve()
    if not p.is_dir():
        return None, "that path is not a directory"

    root = prefix_root_of(p)
    if root is None:
        if (p / "drive_c").is_dir():
            return None, (
                "that is a wine prefix, but this tool expects it to "
                "sit in a directory as 'pfx' (i.e. <root>/pfx/drive_c). "
                "Pick or create the parent directory instead."
            )
        return None, "no wine prefix found there (expected pfx/drive_c inside)"
    return root, ("\n\n".join(_prefix_root_warnings(root)) or None)


def register_prefix(root) -> None:
    write_config({"WINSTEAM_PREFIX_ROOT": str(root)})
    clear_needs_setup()


def _setup_marker() -> Path:
    """The flag a reset drops so the launcher offers first-time setup over a kept prefix."""
    return env.state / "needs-first-time-setup"


def mark_needs_setup() -> None:
    try:
        marker = _setup_marker()
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("Delete this file to dismiss the setup gate.\n")
    except OSError:
        pass  # the gate still shows this session; persistence is best-effort


def clear_needs_setup() -> None:
    try:
        _setup_marker().unlink()
    except OSError:
        pass  # already gone, or unwritable, either way nothing to dismiss


def needs_first_time_setup() -> bool:
    """Whether the launcher should show the setup gate rather than the games."""
    return _setup_marker().exists() or not windows_client_installed()


def reset_kept_client() -> bool:
    """Whether the gate is up after a reset that left the client in place."""
    return _setup_marker().exists() and windows_client_installed()


def _safe_to_remove(path: Path) -> bool:
    """Whether a reset may delete this path: never home, an ancestor of it or a user data folder."""
    try:
        resolved = path.resolve()
        home = Path.home().resolve()
    except OSError:
        return False
    if resolved == Path(resolved.anchor) or resolved == home \
            or resolved in home.parents:
        return False
    protected = {home / name for name in (
        "Documents", "Pictures", "Downloads", "Desktop", "Music", "Videos",
        "Public", "Templates", ".config", ".local", ".cache", ".ssh",
        ".gnupg", ".mozilla", ".steam")}
    return resolved not in protected


def winsteam_data_paths(include_prefix: bool = False) -> list[Path]:
    """Every path holding WinSteam's own cache, settings and per-game data; the prefix if asked."""
    # Logs stay: they are diagnostics, and often explain the reset.
    paths = [
        env.cache,
        config_path(),
        env.games_conf,
        env.home / "winsteam-games.conf",   # legacy location
        env.state / "session-appid",
        env.state / "session-fingerprint",
        env.state / "session-owner",
        # Per-game renderer settings, and the copies a running game reads from the prefix root.
        config_path().parent / "renderers",
        Path(env.prefix_root) / "renderers",
    ]
    # GamesConf.save keeps games.conf.bak beside the config; older copies carry a suffix.
    games = Path(env.games_conf)
    try:
        paths += sorted(p for p in games.parent.iterdir()
                        if p.name == games.name + ".bak"
                        or p.name.startswith(games.name + ".bak-"))
    except OSError:
        pass
    if include_prefix:
        # The prefix holds the Windows Steam install and everything on C:.
        paths.append(env.prefix_root)
    return paths


def prefix_library_games() -> list[tuple[str, int]]:
    """The games installed in the prefix's own library, as (name, bytes), for the reset to name."""
    steamapps = Path(env.steam_dir) / "steamapps"
    games: list[tuple[str, int]] = []
    try:
        manifests = sorted(steamapps.glob("appmanifest_*.acf"))
    except OSError:
        return games
    for manifest in manifests:
        try:
            text = manifest.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        name = re.search(r'"name"\s+"([^"]*)"', text)
        size = re.search(r'"SizeOnDisk"\s+"(\d+)"', text)
        label = (name.group(1).strip() if name else "") \
            or "app " + manifest.stem.removeprefix("appmanifest_")
        games.append((label, int(size.group(1)) if size else 0))
    return games


def _size_text(size: int) -> str:
    if size >= 10**9:
        return f"{size / 10**9:.1f} GB"
    return f"{max(size, 0) / 10**6:.0f} MB"


def games_text(games: list[tuple[str, int]], shown: int = 5) -> str:
    """"Undertale (156 MB), Terraria (563 MB) and 3 more", for the reset."""
    named = [f"{name} ({_size_text(size)})" for name, size in games[:shown]]
    more = len(games) - len(named)
    if more:
        return ", ".join(named) + f" and {more} more"
    if len(named) > 1:
        return ", ".join(named[:-1]) + " and " + named[-1]
    return "".join(named)


# Said by both reset scopes: what a reset does not take away.
RESET_KEEPS = ("Menu entries WinSteam added, their icons and the backups of "
               "your Steam menu entries stay.")


def mappings_kept_text() -> str:
    """What the reset says about the Proton mappings in the Linux client, which it leaves alone."""
    rows = linux_mapping.read_record(env.state / linux_mapping.RECORD_NAME)
    if not rows:
        return ""
    return (f"The Proton mappings WinSteam wrote into Linux Steam for "
            f"{len(rows)} game(s) stay too; after setup, \"Remove WinSteam's "
            "Proton mappings\" in Settings takes them back.")


def restored_prefix_note(settings: str) -> str:
    """What to say when a backup names a prefix that holds no client here."""
    root = ""
    for line in settings.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() == "WINSTEAM_PREFIX_ROOT":
            root = value.strip().strip("\"'")
    if not root:
        return ""
    if steam_client_in(steam_dir_of(Path(root).expanduser())):
        return ""
    return (f"The backup names the wine prefix {root}, which holds no "
            "Windows Steam client on this machine. After the restore, "
            "WinSteam opens on first-time setup, where you can locate a "
            "prefix or build one.")


def restore_backup_interactively(parent) -> bool:
    """Ask for a .bak, confirm, and write its settings and per-game config; True when restored."""
    path, _ = QFileDialog.getOpenFileName(
        parent, "Restore WinSteam from backup", str(Path.home()),
        "WinSteam backup (*.bak);;All files (*)")
    if not path:
        return False
    try:
        parsed = backup_mod.read_backup(Path(path))
    except backup_mod.BackupError as error:
        QMessageBox.warning(parent, "Not a WinSteam backup", str(error))
        return False
    note = restored_prefix_note(parsed.settings)
    if QMessageBox.question(
            parent, "Restore this backup?",
            f"This will replace your current settings and per-game "
            f"configuration with {parsed.summary()} from:\n{path}\n\n"
            "Your wine prefix and installed games are not touched."
            + (f"\n\n{note}" if note else ""),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
    ) != QMessageBox.StandardButton.Yes:
        return False
    try:
        restore_from_backup(parsed)
    except OSError as error:
        QMessageBox.warning(parent, "Restore failed",
                            f"Could not write the restored files:\n{error}")
        return False
    QMessageBox.information(
        parent, "Backup restored",
        f"Restored {parsed.summary()}. WinSteam will reload with them.")
    return True


def backup_payload() -> tuple[str, str]:
    """The settings file and per-game config, verbatim; a missing file reads as empty."""
    def read(path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8", errors="surrogateescape")
        except FileNotFoundError:
            return ""

    return read(config_path()), read(env.games_conf)


# Only these keys are written back from a backup, because the shell reader evaluates keys.
_SETTING_KEY = re.compile(r"^WINSTEAM_[A-Z0-9_]+$")


def _sanitize_settings(text: str) -> str:
    """Keep comments and well-formed WINSTEAM_ assignments; drop the rest."""
    kept = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            kept.append(line)
            continue
        key = line.partition("=")[0].strip()
        if "=" in line and _SETTING_KEY.match(key):
            kept.append(line)
    return "\n".join(kept)


def _backup_timestamp() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _default_backup_name() -> str:
    return "winsteam-backup-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".bak"


def _restored_file(payload: str) -> bytes:
    """A backup payload as file bytes, newline-terminated so the shell reader sees the last line."""
    text = payload.rstrip("\n")
    return (text + "\n" if text else "").encode("utf-8", "surrogateescape")


def restore_from_backup(backup) -> None:
    """Write a backup's settings and per-game config to disk, the latter at the current path."""
    games_path = env.games_conf
    settings_path = config_path()
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(settings_path,
                 _restored_file(_sanitize_settings(backup.settings)))
    games_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(games_path, _restored_file(backup.games))
    clear_needs_setup()


def proton_installed_text(new: str, old: str, compat_dir) -> str:
    """What a finished install did; the replaced build stays in its folder but is not a way back."""
    text = f"{new} is now in use."
    if old and old != new:
        text += (f"\n\nThe build it replaces, {old}, stays in "
                 f"{compat_dir or 'its own folder'} "
                 "and is no longer used. It is not a way back: a wine prefix "
                 "does not go back to an older build safely.")
    return text


class SettingsActions(QDialog):
    """Operational settings slots; the composing dialog assigns the widgets declared below."""

    lib_list: QListWidget = None  # type: ignore[assignment]
    lib_note: QLabel = None  # type: ignore[assignment]
    prefix_edit: QLineEdit = None  # type: ignore[assignment]
    prefix_note: QLabel = None  # type: ignore[assignment]
    proton_combo: QComboBox = None  # type: ignore[assignment]
    # What the launcher does once this dialog has closed: "open-wizard" or None.
    post_action: str | None = None
    _proton_start = ""
    # The Proton install Save started, while it runs and after it ended.
    _proton_runner: Runner | None = None
    _proton_want = ""
    _proton_kept = ""

    # Maintenance
    def open_logs(self):
        logs.LogViewer(self).exec()

    def remove_linux_mappings(self) -> None:
        """Take back the Proton mappings WinSteam wrote for the games it started."""
        record = env.state / linux_mapping.RECORD_NAME
        written = linux_mapping.read_record(record)
        if not written or not env.steam_root:
            QMessageBox.information(
                self, "No Proton mappings",
                "WinSteam has written no Proton mapping into the Linux Steam "
                "client.")
            return
        if tools_library.linux_steam_running():
            QMessageBox.warning(
                self, "Linux Steam is running",
                "Quit the Linux Steam client first: it writes its settings "
                "back when it exits, and would put the mappings back.")
            return
        try:
            removed, left = linux_mapping.remove(env.steam_root, record)
        except OSError as error:
            QMessageBox.warning(self, "Not removed",
                                f"Could not change the Linux client's "
                                f"settings:\n{error}")
            return
        text = (f"Removed {len(removed)} Proton mapping(s) from the Linux "
                "Steam client. A game WinSteam starts again gets one again.")
        if left:
            text += (f"\n\n{len(left)} had been changed since and were left "
                     "as they are: " + ", ".join(left))
        QMessageBox.information(self, "Proton mappings removed", text)

    def regen_shortcuts(self) -> None:
        script = env.home / "gen-game-shortcuts.sh"
        if not script.is_file():
            QMessageBox.warning(self, "Not found", f"{script} is missing.")
            return
        # PRUNE=1 also removes the entries of games no library has any more.
        r = self._run_script(
            ["sh", str(script)], 600, "Desktop shortcuts",
            environment=dict(os.environ, PRUNE="1"),
            hint="A library folder on an unresponsive mount will do that; "
                 "check the library list.")
        if r is None:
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

    def select_wineland(self) -> None:
        """Refresh the whitelist and select the newest whitelisted build for the user."""
        installed = env.installed_tag()
        # The button is the question, so the list is fetched now whatever the once-a-day rule says.
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            outcome, said = compat_mod.refresh_outcome(force=True)
        finally:
            QApplication.restoreOverrideCursor()
        # Said only when the published list was asked for and not read.
        unread = ""
        if outcome in compat_mod.INDEX_NOT_READ:
            unread = ("\n\nThe published list of measured builds was not "
                      f"read just now: {said}. This is from the list on "
                      "this machine.")
        tags = compat_mod.wineland_releases()
        if not tags:
            QMessageBox.warning(
                self,
                "No whitelisted builds",
                "The whitelist is empty: no release has been measured "
                "against the bundled patches, so there is nothing safe to "
                f"offer.{unread}",
            )
            return
        newest = tags[0]
        if installed == newest:
            QMessageBox.information(
                self,
                "Wineland is up to date",
                "The installed build is the newest whitelisted release:\n\n"
                f"{newest}{unread}",
            )
            return
        # Select the newest build for the user and say that it is selected.
        idx = self.proton_combo.findData(newest)
        if idx >= 0:
            self.proton_combo.setCurrentIndex(idx)
            how = (f"{newest} is now selected as the Proton version above; "
                   "Save installs it.")
        else:
            how = ("Choose it as the Proton version above, then press Save "
                   "to install it.")
        QMessageBox.information(
            self,
            "A newer whitelisted build is available",
            f"Installed:\n{installed or 'nothing'}\n\n"
            f"Newest whitelisted:\n{newest}\n\n"
            "Every build in the dropdown has been verified against the "
            f"bundled patches. {how}{unread}",
        )

    def check_winsteam(self) -> None:
        """Ask winsteam-selfupdate.sh, and offer an install only where it can put one in."""
        script = env.home / "winsteam-selfupdate.sh"
        if not script.is_file():
            QMessageBox.warning(self, "Not available", "The updater is not installed.")
            return
        r = self._run_script(["sh", str(script), "check"], 60, "Could not check")
        if r is None:
            return
        out = (r.stdout or "").strip()
        if r.returncode == 10:
            if (
                QMessageBox.question(
                    self,
                    "WinSteam update available",
                    f"{out}\n\nInstall it now? The files as they are now are "
                    "kept in WinSteam's state folder.",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                != QMessageBox.StandardButton.Yes
            ):
                return
            ri = self._run_script(["sh", str(script), "install"], 600,
                                  "Update failed")
            if ri is None:
                return
            if ri.returncode == 0:
                QMessageBox.information(
                    self, "WinSteam updated",
                    (ri.stdout or "done").strip()[-1200:])
            else:
                QMessageBox.warning(
                    self, "Update failed",
                    ((ri.stderr or "") + (ri.stdout or "")).strip()[-1200:]
                    or f"winsteam-selfupdate.sh install ended with {ri.returncode}")
        elif r.returncode == 11:
            QMessageBox.information(self, "WinSteam update available", out)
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

    def _run_script(self, argv: list[str], timeout: int, title: str,
                    environment: dict[str, str] | None = None,
                    hint: str = "") -> subprocess.CompletedProcess[str] | None:
        """Run a WinSteam script; None, with the reason shown, if it did not start or timed out."""
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            return subprocess.run(argv, capture_output=True, text=True,
                                  timeout=timeout, env=environment)
        except subprocess.TimeoutExpired:
            reason = (" ".join([Path(argv[1]).name, *argv[2:]])
                      + f" did not finish within {timeout} s."
                      + (f" {hint}" if hint else ""))
        except (OSError, subprocess.SubprocessError) as error:
            reason = str(error)
        finally:
            QApplication.restoreOverrideCursor()
        QMessageBox.warning(self, title, reason)
        return None

    # Backup and restore
    def backup_winsteam(self) -> bool:
        """Write the settings and per-game config to a .bak the user picks; True when written."""
        default = str(Path.home() / _default_backup_name())
        chosen, _ = QFileDialog.getSaveFileName(
            self, "Back up WinSteam", default,
            "WinSteam backup (*.bak);;All files (*)")
        if not chosen:
            return False
        path = chosen
        if not path.lower().endswith(backup_mod.SUFFIX):
            path += backup_mod.SUFFIX
        # The dialog only checked the typed name, so confirm when the appended .bak hits a file.
        if path != chosen and Path(path).exists() and QMessageBox.question(
                self, "Replace the existing backup?",
                f"{path}\n\nalready exists. Replace it?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return False
        try:
            settings, games = backup_payload()
        except OSError as error:
            QMessageBox.warning(self, "Backup failed",
                                f"Could not read the settings to back up:\n{error}")
            return False
        try:
            backup_mod.write_backup(Path(path), settings, games,
                                    _backup_timestamp())
        except OSError as error:
            QMessageBox.warning(self, "Backup failed",
                                f"Could not write the backup:\n{error}")
            return False
        parsed = backup_mod.Backup(settings=settings, games=games)
        QMessageBox.information(
            self, "Backup saved",
            f"Saved {parsed.summary()} to:\n{path}")
        return True

    def restore_winsteam(self) -> None:
        """Load settings and per-game config from a .bak the user picks."""
        if restore_backup_interactively(self):
            self.accept()

    def run_first_time_setup(self) -> None:
        """Close settings and ask the launcher to open the setup wizard."""
        self.post_action = "open-wizard"
        self.accept()

    # Reset
    def reset_winsteam(self) -> None:
        """Pick a scope, offer a backup, confirm once, then wipe and return to first-time setup."""
        # A reset under a running session deletes its settings, or the prefix it runs in.
        if winsteam_session_running():
            QMessageBox.warning(
                self, "Windows Steam is running",
                "Close Windows Steam before resetting.\n\n"
                "A reset deletes the settings the running session was "
                "started with, and \"Reset everything\" deletes the wine "
                "prefix it is running in. Quit Steam, or use Force Kill "
                "Steam in the launcher, then reset.")
            return
        in_prefix = prefix_library_games()
        box = QMessageBox(self)
        box.setWindowTitle("Reset WinSteam")
        box.setText("What would you like to reset?")
        if in_prefix:
            box.setInformativeText(
                "\"Settings & data\" keeps your wine prefix and every "
                "installed game. \"Everything\" also deletes the wine "
                f"prefix, with the {len(in_prefix)} game(s) installed "
                "inside it.")
        else:
            box.setInformativeText(
                "Either choice keeps your installed games and, unless you "
                "pick the second, your wine prefix.")
        b_data = box.addButton(
            "Reset settings && data", QMessageBox.ButtonRole.AcceptRole)
        b_all = box.addButton(
            "Reset everything (including the wine prefix)",
            QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        keeps = RESET_KEEPS
        mappings = mappings_kept_text()
        if mappings:
            keeps += " " + mappings
        if clicked is b_data:
            everything = False
            warning = (
                "This deletes WinSteam's cache, settings and per-game "
                "configuration. Your wine prefix and installed games are "
                "kept, and you can point WinSteam back at the prefix during "
                "first-time setup. " + keeps)
        elif clicked is b_all:
            everything = True
            inside = (f", including {len(in_prefix)} game(s) installed there, "
                      f"which will need downloading again: "
                      f"{games_text(in_prefix)}" if in_prefix else "")
            warning = (
                "This also deletes the wine prefix, which holds the Windows "
                f"Steam install and anything on its C: drive{inside}. Games "
                "on a mounted drive stay put and are remounted during setup. "
                + keeps
                + (" The entries of games that were only inside the prefix "
                   "go when you press \"Regenerate desktop shortcuts\" in "
                   "Settings after setup." if in_prefix else ""))
        else:
            return

        # Neither file can be rebuilt from the prefix or a library, so a backup is offered first.
        answer = QMessageBox.question(
            self, "Back up first?",
            "Back up your WinSteam settings and per-game configuration "
            "before resetting?\n\n" + warning,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Yes)
        if answer == QMessageBox.StandardButton.Cancel:
            return
        if answer == QMessageBox.StandardButton.Yes and not self.backup_winsteam():
            # A backup was asked for but not written, so a reset now would lose it.
            return

        if QMessageBox.question(
                self, "Reset WinSteam",
                "Are you sure? This cannot be undone.\n\n" + warning,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        self._perform_reset(everything)

    def _perform_reset(self, everything):
        removed, failed = [], []

        def rm(path: str | Path) -> None:
            path = Path(path)
            if not path.exists():
                return
            if not _safe_to_remove(path):
                # A poisoned config could point a reset target at a user directory.
                failed.append(f"{path}: refused (outside WinSteam's data)")
                return
            try:
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink()
                removed.append(str(path))
            except OSError as e:
                failed.append(f"{path}: {e.strerror}")

        for path in winsteam_data_paths(include_prefix=everything):
            rm(path)
        # Written after the wipe so it survives: a kept prefix still has steam.exe.
        mark_needs_setup()
        msg = f"Removed {len(removed)} item(s)."
        if failed:
            msg += "\n\nCould not remove:\n" + "\n".join(failed[:6])
        msg += "\n\nWinSteam will return to first-time setup."
        QMessageBox.information(self, "Reset complete", msg)
        self.accept()

    # Library folders
    def load_libraries(self) -> None:
        """Fill the list; the detected install holds the compat tools, so it is not editable."""
        self.lib_list.clear()
        cfg = read_config()
        # Rows in the order the install mounts them, so the letters shown are the letters assigned.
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
        """Re-render the library rows for the typed prefix; guarded, as a slot must not raise."""
        if self.lib_list is None:
            return
        try:
            self._relabel_libraries()
            self._update_lib_note()
        except Exception:
            pass  # a half-built dialog cannot relabel yet; the next edit will

    def _pending_prefix_root(self):
        """The prefix the letters are predicted against: the one typed, not the one last saved."""
        edit = self.prefix_edit
        return pending_prefix_root(edit.text() if edit is not None else "",
                                   env.prefix_root)

    def _row_path(self, item):
        """The folder a row stands for; the detected install's row stores none and reads the env."""
        return item.data(Qt.ItemDataRole.UserRole) or str(env.steam_root or "")

    def _relabel_libraries(self):
        """Rewrite every row's text, because a letter depends on the whole set of folders."""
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
        # Paths come from the items, not the display text; folders on one disk share a letter.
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

    def add_library(self) -> None:
        d = QFileDialog.getExistingDirectory(
            self, "Add a Steam library folder", str(Path.home())
        )
        if not d:
            return
        p = library_folder_of(d)
        if p is None:
            QMessageBox.warning(
                self,
                "Not a Steam library",
                f"{d} has no steamapps folder in it.\n\nPick the folder that "
                "contains steamapps, for example a SteamLibrary directory on "
                "another disk.",
            )
            return
        existing = [item.data(Qt.ItemDataRole.UserRole)
                    for item in self._library_items()]
        if str(p) in existing or (env.steam_root and p == Path(env.steam_root)):
            QMessageBox.information(
                self, "Already added", f"{p} is already in the list."
            )
            return
        # One more folder can change another folder's letter, so every row is rendered again.
        it = QListWidgetItem(str(p))
        it.setData(Qt.ItemDataRole.UserRole, str(p))
        self.lib_list.addItem(it)
        self._relabel_libraries()
        self._update_lib_note()

    def remove_library(self):
        for it in self.lib_list.selectedItems():
            if not it.data(Qt.ItemDataRole.UserRole):
                continue  # the detected install is not removable
            self.lib_list.takeItem(self.lib_list.row(it))
        # A removed folder can free a letter a later one shared, so the rows are rendered again.
        self._relabel_libraries()
        self._update_lib_note()

    def collect_libraries(self) -> str:
        return ":".join(
            filter(
                None,
                (
                    item.data(Qt.ItemDataRole.UserRole)
                    for item in self._library_items()
                ),
            )
        )

    def _library_items(self) -> list[QListWidgetItem]:
        rows = (self.lib_list.item(i) for i in range(self.lib_list.count()))
        return [item for item in rows if item is not None]

    def _critical_changes(self, updates):
        """The (label, old, new) rows and notes for a save, and the environment after it."""
        old_prefix = str(env.prefix_root or "")
        new_prefix = updates.get("WINSTEAM_PREFIX_ROOT", old_prefix)
        old_libs = [str(p) for p in (env.extra_libraries or [])]
        new_libs = [x for x in updates.get("WINSTEAM_LIBRARIES", "").split(":") if x]
        old_tag = env.installed_tag()
        new_tag = self.proton_combo.currentData() or old_tag

        changes, notes = [], []
        if new_prefix and new_prefix != old_prefix:
            changes.append(("Wine prefix", old_prefix, new_prefix))
            notes.append(review.vet_prefix(new_prefix))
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
            n = review.proton_change_note(
                old_tag, new_tag, compat_mod.wineland_releases())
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
                notes.append(review.vet_library(lib))
            if removed:
                notes.append(
                    (
                        "caution",
                        "Removing a library unmounts its drive letter. "
                        "Games installed there will show as missing in "
                        "the Windows client until it is added back.",
                    )
                )
        return changes, notes, env.proposed(prefix_root=new_prefix or None,
                                            extra_libraries=new_libs)

    def review_critical_changes(self, updates: dict[str, str]) -> bool:
        """Show the review dialog when something risky changed; True to continue saving."""
        changes, notes, after = self._critical_changes(updates)
        if not changes:
            return True

        # A folder that cannot work at all is refused, not offered as something to acknowledge.
        blocking = [m for lvl, m in notes if lvl == "invalid"]
        if blocking:
            QMessageBox.warning(
                self, "Cannot save these settings", "\n\n".join(blocking)
            )
            return False

        dlg = review.ChangeReview(self, changes, notes, after,
                                  bool(env.flatpak))
        return dlg.exec() == QDialog.DialogCode.Accepted

    def apply_proton_choice(self) -> str | None:
        """Install the selected build; None when started, else text for the saved message."""
        want = self.proton_combo.currentData() or ""
        if not want or want == self._proton_start:
            return ""
        old = self._proton_start
        kept = (f"{want} was not installed"
                + (f", so {old} stays the Proton build in use." if old
                   else "."))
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
            return kept
        self._proton_want, self._proton_kept = want, kept
        self._proton_runner = Runner(self,
                                     on_finished=self._proton_install_finished)
        self._proton_runner.start(
            "sh", [str(env.home / "winsteam-update.sh"), "update", want],
            label="winsteam-update.sh")
        return None

    def _proton_install_finished(self, _ok, code, _ran_for, text) -> None:
        # By the exit code: Runner's ok is also False for a command that ends too quickly.
        if code == 0:
            QMessageBox.information(
                self, "Proton build installed",
                proton_installed_text(self._proton_want, self._proton_start,
                                      env.compat_dir))
            env.reload()
            self.proton_install_ended("")
            return
        QMessageBox.warning(
            self, "Install failed",
            (text or "").strip()[-1000:] or "unknown error")
        self.proton_install_ended(self._proton_kept)

    def proton_install_ended(self, kept: str) -> None:
        """The install Save started has ended; KEPT as apply_proton_choice returns it."""

    def local_tags(self) -> set[str]:
        """Release tags that are unpacked in compatibilitytools.d, in use or not."""
        out: set[str] = set()
        if env.compat_dir is None:
            return out
        try:
            for d in env.compat_dir.iterdir():
                vf = d / "version"
                if vf.is_file():
                    parts = vf.read_text(errors="replace").split()
                    if len(parts) > 1:
                        out.add(parts[1])
        except OSError:
            pass  # an unreadable compat dir lists no installed tags
        return out

    def browse_prefix(self) -> None:
        d = QFileDialog.getExistingDirectory(
            self, "Locate a wine prefix", self.prefix_edit.text() or str(Path.home())
        )
        if d:
            root, msg = normalize_prefix_root(d)
            if root is None:
                QMessageBox.warning(self, "Not a wine prefix", msg)
                return
            self.prefix_edit.setText(str(root))

    def check_prefix(self, _text: str | None = None) -> None:
        """Live feedback, never blocking: a path that does not exist yet is fine before setup."""
        t = self.prefix_edit.text().strip()
        if not t:
            self.prefix_note.setText("")
            return
        _root, msg = normalize_prefix_root(t)
        if msg:
            set_tone(self.prefix_note, "warning")
            self.prefix_note.setText(msg)
        else:
            set_tone(self.prefix_note, "success")
            self.prefix_note.setText("Windows Steam client found here.")
