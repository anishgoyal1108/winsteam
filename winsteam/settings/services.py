"""Configuration and operational services for the WinSteam settings UI.

Kept out of winsteam_launcher.py so the launcher stays a per-game editor.
SettingsActions holds the application-wide configuration and maintenance
operations shared by the composed settings dialog.
"""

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
    assign_drive_letters, config_path, env, read_config, windows_path_for,
    write_config,
)
import winsteam.compat as compat_mod
import winsteam.env as env_module
from winsteam.atomicfile import atomic_write
from winsteam.game_env.options import ENV_OPTIONS
from winsteam.logs import Runner
from winsteam.ui.theme import set_tone

# Application-wide environment offered as checkboxes. Anything not listed can
# still be typed into the free-form box; these are just the common ones.
GLOBAL_ENV_CHOICES = [
    (option.pair, option.description) for option in ENV_OPTIONS
]


# ---------------------------------------------------------------------------
# config file: read_config and write_config live in winsteam.env
# ---------------------------------------------------------------------------
def config_not_saved(parent, error: Exception) -> None:
    """Say that write_config raised, for a window that then stops where it
    is. The file is replaced in one step, so it holds what it held before."""
    QMessageBox.warning(parent, "Could not save settings",
                        f"{config_path()} was not changed:\n{error}")


def hid_devices():
    """The HID devices plugged in. Never fatal: an empty list just means the
    picker falls back to free text."""
    try:
        from winsteam.hid import devices
        return devices()
    except OSError:
        return []


# ---------------------------------------------------------------------------
# wine prefix registration
# ---------------------------------------------------------------------------
# The prefix is what makes an install "set up": everything else (the compat
# tool, the patches, the client) is either shared or lives inside it. So the
# launcher gates on this, and a user who already has a prefix from an earlier
# install can point at it instead of building a new one.


def windows_client_installed() -> bool:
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


def _prefix_root_of(p):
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


def _prefix_root_warnings(root):
    """Non-fatal things worth saying about an otherwise usable prefix root."""
    warnings = []
    # protonfixes parses an app id out of the prefix path and raises IndexError
    # when there are no digits in it, which surfaces as an opaque crash at
    # launch. Cheap to catch here, miserable to diagnose later.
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
    return warnings


def normalize_prefix_root(path: str | Path) -> tuple[Path | None, str | None]:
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

    root = _prefix_root_of(p)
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


# ---------------------------------------------------------------------------
# first-time-setup state and data reset
# ---------------------------------------------------------------------------
def _setup_marker() -> Path:
    """The flag a reset drops so the launcher offers first-time setup again.

    A reset deletes the config that told WinSteam where its prefix and
    libraries are, but it deliberately keeps the wine prefix, so steam.exe is
    still on disk and windows_client_installed() alone would send the user
    straight back to a launcher that has forgotten everything. This marker
    forces the setup gate until setup runs or a prefix is located again.
    """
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
    """Whether the gate is up after a reset that left the client in place.

    The gate must not then say "No Windows Steam client was found yet" above
    a prefix that holds one.
    """
    return _setup_marker().exists() and windows_client_installed()


def session_running() -> bool:
    """Whether anything is running in the configured wine prefix, not
    steam.exe alone: a game or a helper left in the prefix is as much in the
    way of deleting it as the client is."""
    return env_module.winsteam_session_running()


def _safe_to_remove(path: Path) -> bool:
    """Whether a reset may delete this path.

    Reset targets are resolved from the live config (env.cache, env.prefix_root
    and friends), and a restored backup can steer those. This refuses to delete
    the home directory, an ancestor of it, or a well-known user data folder, so
    a poisoned WINSTEAM_CACHE=~/Pictures cannot turn a reset into data loss well
    outside WinSteam.
    """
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
    """Every path holding WinSteam's own cache, settings and per-game data.

    Never the wine prefix unless include_prefix, and never a game's installed
    tree, which lives in a Steam library rather than here. Reset uses this so
    "reset data" cannot reach through to a game a user has spent hours
    downloading.
    """
    # Logs are deliberately left alone: they are diagnostics, not settings or
    # per-game data, and a reset is often the thing whose outcome the next log
    # line explains.
    paths = [
        env.cache,
        config_path(),
        env.games_conf,
        env.home / "winsteam-games.conf",   # legacy location
        env.state / "session-appid",
        env.state / "session-owner",
        # Per-game data too: each game's
        # renderer settings (winsteam.renderer.config.config_root, spelled
        # out so it follows the config_path this module is given), and the
        # copies of them a running game reads, which live in the prefix
        # root (active_config_root) but are WinSteam's, not the client's.
        config_path().parent / "renderers",
        Path(env.prefix_root) / "renderers",
    ]
    # Copies of the per-game configuration beside it: GamesConf.save keeps
    # one as games.conf.bak, and older ones carry a suffix after it.
    games = Path(env.games_conf)
    try:
        paths += sorted(p for p in games.parent.iterdir()
                        if p.name == games.name + ".bak"
                        or p.name.startswith(games.name + ".bak-"))
    except OSError:
        pass
    if include_prefix:
        # The prefix holds the Windows Steam install and anything on C:, which
        # is why removing it is a separate, louder choice.
        paths.append(env.prefix_root)
    return paths


def prefix_library_games() -> list[tuple[str, int]]:
    """The games installed in the prefix's own library, as (name, bytes).

    A first install lands there, on C:, under WinSteam's state directory, and
    "Reset everything" deletes it with the prefix, so the reset names them
    rather than saying "Either choice keeps your installed games".
    """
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
    """What the reset says about the Proton mappings WinSteam wrote into the
    Linux client, when it wrote any: they are in the Linux client's config,
    which a reset does not touch, and their record in the state folder stays
    with them, so Settings can still take them back."""
    from winsteam import linux_mapping

    rows = linux_mapping.read_record(env.state / linux_mapping.RECORD_NAME)
    if not rows:
        return ""
    return (f"The Proton mappings WinSteam wrote into Linux Steam for "
            f"{len(rows)} game(s) stay too; after setup, \"Remove WinSteam's "
            "Proton mappings\" in Settings takes them back.")


def restored_prefix_note(settings: str) -> str:
    """What to say when a backup names a prefix that holds no client here.

    A backup carries WINSTEAM_PREFIX_ROOT as written; restored on another
    machine, or after the prefix went, the config names a prefix that does
    not exist and the launcher then shows first-time setup.
    """
    root = ""
    for line in settings.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() == "WINSTEAM_PREFIX_ROOT":
            root = value.strip().strip("\"'")
    if not root:
        return ""
    steam = Path(root).expanduser() / "pfx" / "drive_c" / "Program Files (x86)" / "Steam"
    if any((steam / n).is_file() for n in ("steam.exe", "Steam.exe")):
        return ""
    return (f"The backup names the wine prefix {root}, which holds no "
            "Windows Steam client on this machine. After the restore, "
            "WinSteam opens on first-time setup, where you can locate a "
            "prefix or build one.")


def restore_backup_interactively(parent) -> bool:
    """Ask for a .bak, confirm, and write its settings and per-game config.

    Used by Settings and by the setup gate, which cannot reach Settings.
    True when the backup was restored.
    """
    from winsteam.settings import backup as backup_mod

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
    """The two texts a backup preserves: the settings file and the per-game
    config, each read verbatim so comments and hand edits survive.

    A file that is not there is backed up as empty. One that is there but
    cannot be read raises OSError: a backup without it would not hold it.
    """
    def read(path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8", errors="surrogateescape")
        except FileNotFoundError:
            return ""

    return read(config_path()), read(env.games_conf)


# A config key WinSteam and winsteam-env.sh will actually honour. Anything
# else in a restored settings file is dropped rather than written back: the
# shell reader evaluates keys, so a line like WINSTEAM_x:-}"$(cmd)" in an
# untrusted backup must never reach config_path().
_SETTING_KEY = re.compile(r"^WINSTEAM_[A-Z0-9_]+$")


def _sanitize_settings(text: str) -> str:
    """Keep comments and well-formed WINSTEAM_ assignments; drop the rest.

    A backup of a user's own config only ever holds those, so this is lossless
    for a real backup and defuses a hand-crafted one.
    """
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
    """A backup payload as the bytes of the file it came from.

    A backup carries each payload without its outer line breaks (the fence
    above it counts lines), so the last line arrives unterminated. Written
    back that way, the settings file loses its last setting on the shell
    side: winsteam-env.sh reads it a line at a time, and `read` reports a
    line with no line break after it as the end of the file. With
    WINSTEAM_TOOL last, the launcher would show the restored build while the
    session scripts fall back to whichever build is newest on disk.
    """
    text = payload.rstrip("\n")
    return (text + "\n" if text else "").encode("utf-8", "surrogateescape")


def restore_from_backup(backup) -> None:
    """Write a parsed backup's settings and per-game config back to disk.

    The per-game config is written to the CURRENT games-conf path, resolved
    before the restored settings take effect: a backup must not be able to
    redirect the write (via a WINSTEAM_GAMES_CONF in its settings) to a file
    outside WinSteam's own storage. The launcher reloads the environment once
    the dialog closes, so the restored settings still take effect.
    """
    games_path = env.games_conf
    settings_path = config_path()
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(settings_path,
                 _restored_file(_sanitize_settings(backup.settings)))
    games_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(games_path, _restored_file(backup.games))
    clear_needs_setup()


def wineland_releases() -> list[str]:
    """Whitelisted build tags, newest first.

    Read in this process from the index files winsteam-update.sh list
    --plain merges (compat.index_files): the fetched copy when fetching is
    on, then the one that shipped. Nothing is run and nothing waits."""
    return compat_mod.whitelisted(compat_mod.load_index())


# ---------------------------------------------------------------------------
def proton_installed_text(new: str, old: str, compat_dir) -> str:
    """What a finished install did. It said "The previous build was kept for
    rollback", and there is no rollback: the build it replaces stays in its
    own folder, unused, and a prefix does not go back to an older build
    safely (winsteam-update.sh refuses to move one there on its own)."""
    text = f"{new} is now in use."
    if old and old != new:
        text += (f"\n\nThe build it replaces, {old}, stays in "
                 f"{compat_dir or 'its own folder'} "
                 "and is no longer used. It is not a way back: a wine prefix "
                 "does not go back to an older build safely.")
    return text


class SettingsActions(QDialog):
    """Operational settings slots used by the composed dialog.

    The presentation lives in winsteam/settings/dialog.py; this class keeps
    the established prefix, library, update, review, and reset behavior.
    The composing dialog must assign the widgets declared below before its
    slots can fire.
    """

    lib_list: QListWidget = None  # type: ignore[assignment]
    lib_note: QLabel = None  # type: ignore[assignment]
    prefix_edit: QLineEdit = None  # type: ignore[assignment]
    prefix_note: QLabel = None  # type: ignore[assignment]
    proton_combo: QComboBox = None  # type: ignore[assignment]
    # What the launcher does once this dialog has closed: "open-wizard"
    # after run_first_time_setup, None otherwise.
    post_action: str | None = None
    _proton_start = ""
    # The Proton install Save started, while it runs and after it ended.
    _proton_runner: Runner | None = None
    _proton_want = ""
    _proton_kept = ""

    # ---- maintenance ------------------------------------------------------
    def open_logs(self):
        from winsteam.logs import LogViewer

        LogViewer(self).exec()

    def remove_linux_mappings(self) -> None:
        """Take back the Proton mappings WinSteam wrote for the games it
        started (winsteam/linux_mapping.py)."""
        from winsteam import linux_mapping
        from winsteam.tools_library import linux_steam_running

        record = env.state / linux_mapping.RECORD_NAME
        written = linux_mapping.read_record(record)
        if not written or not env.steam_root:
            QMessageBox.information(
                self, "No Proton mappings",
                "WinSteam has written no Proton mapping into the Linux Steam "
                "client.")
            return
        if linux_steam_running():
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
        # PRUNE=1: the entries of games no library has any more go too
        # (setup runs the same script without it, adding only).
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
        """Refresh the whitelist and put the newest build in front of the user.

        There is nothing to "check" upstream any more: only whitelisted
        builds are offered or installable, so choosing a version is a local
        question. A published release that is absent here has simply not
        been measured against the bundled patches yet -- the
        whitelist-wineland skill is how it gets measured and added.
        """
        installed = env.installed_tag()
        # The button is the question, so the address is asked now whatever
        # the once-a-day rule says, and the window waits for the answer: ten
        # seconds at the very worst.
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            outcome, said = compat_mod.refresh_outcome(force=True)
        finally:
            QApplication.restoreOverrideCursor()
        # Said only when the published list was asked for and not read: the
        # answer below is then what this machine already knew.
        unread = ""
        if outcome in compat_mod.INDEX_NOT_READ:
            unread = ("\n\nThe published list of measured builds was not "
                      f"read just now: {said}. This is from the list on "
                      "this machine.")
        tags = wineland_releases()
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
        # Put the one worth installing in front of the user rather than
        # making them find it, and say that it is there: the text must not
        # ask to replace a Proton version this has already selected.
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
        """Ask winsteam-selfupdate.sh, and offer an install only where it can
        put one in.

        Its exit codes: 0 up to date, 10 a newer release it can install here,
        11 a newer release this copy takes from pacman or git (its own text
        says which), 12 the feed was not read. Each has its own answer: a
        package or a checkout asked "WinSteam has updates! Install?" could
        only show the refusal on Yes, and a feed that could not be reached is
        not "Up to date".
        """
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
        """One short call of a WinSteam script (argv is ["sh", script,
        ...]) with the wait cursor up; None, and the reason shown under
        TITLE, when it could not be run or did not end in time. An error
        raised out of a slot would end the program."""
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

    # ---- backup / restore -------------------------------------------------
    def backup_winsteam(self) -> bool:
        """Write the settings and per-game config to a .bak the user picks.

        Returns True only when a file was actually written, so the reset flow
        can tell a real backup from a cancelled dialog.
        """
        from winsteam.settings import backup as backup_mod

        default = str(Path.home() / _default_backup_name())
        chosen, _ = QFileDialog.getSaveFileName(
            self, "Back up WinSteam", default,
            "WinSteam backup (*.bak);;All files (*)")
        if not chosen:
            return False
        path = chosen
        if not path.lower().endswith(backup_mod.SUFFIX):
            path += backup_mod.SUFFIX
        # The dialog's own overwrite check only saw the name the user typed; if
        # appending .bak now lands on an existing file, confirm before it is
        # clobbered rather than silently overwriting a prior backup.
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

    # ---- reset ------------------------------------------------------------
    def reset_winsteam(self) -> None:
        """Pick a scope, offer a backup, confirm once, then wipe and hand the
        user back to first-time setup."""
        # Before any question: a reset under a running session deletes the
        # settings it was started with, and the wider one deletes the wine
        # prefix out from under the client (its processes go on running from
        # files that are gone, and setup then finds "Steam is running" in a
        # prefix that does not exist).
        if session_running():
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

        # The per-game configuration and settings are about to go, and neither
        # can be rebuilt from the prefix or a Steam library, so a backup is
        # offered before anything is deleted.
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
            # A backup was asked for but not written (cancelled or failed);
            # resetting now would lose exactly what the user tried to save.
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
                # A poisoned config could point a reset target at a user
                # directory; refuse rather than delete outside WinSteam.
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
        # Written after the wipe so it survives it: the launcher reads this to
        # show the setup gate even though a kept prefix still has steam.exe.
        mark_needs_setup()
        msg = f"Removed {len(removed)} item(s)."
        if failed:
            msg += "\n\nCould not remove:\n" + "\n".join(failed[:6])
        msg += "\n\nWinSteam will return to first-time setup."
        QMessageBox.information(self, "Reset complete", msg)
        self.accept()

    # ---- library folders --------------------------------------------------
    def load_libraries(self) -> None:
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
        if self.lib_list is None:
            return
        try:
            self._relabel_libraries()
            self._update_lib_note()
        except Exception:
            pass  # a half-built dialog cannot relabel yet; the next edit will

    def _pending_prefix_root(self):
        """The prefix the letters are predicted against: the one being typed,
        not the one last saved.

        Letters come from <prefix>/pfx/dosdevices, so a different prefix means
        different mappings. A half-typed path is normal here and falls back to
        the saved prefix; a missing dosdevices reads as "nothing mounted yet",
        which is the right prediction for a prefix that does not exist.
        """
        edit = self.prefix_edit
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

    def add_library(self) -> None:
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
        existing = [item.data(Qt.ItemDataRole.UserRole)
                    for item in self._library_items()]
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

    def remove_library(self):
        for it in self.lib_list.selectedItems():
            if not it.data(Qt.ItemDataRole.UserRole):
                continue  # the detected install is not removable
            self.lib_list.takeItem(self.lib_list.row(it))
        # Removing a folder can free the letter a later folder was sharing, so
        # the remaining rows are re-rendered rather than left showing stale ones.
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
        """Gather the (label, old, new) rows and their notes for a save, and
        the environment as it would be after it."""
        from winsteam.review import proton_change_note, vet_library, vet_prefix

        old_prefix = str(env.prefix_root or "")
        new_prefix = updates.get("WINSTEAM_PREFIX_ROOT", old_prefix)
        old_libs = [str(p) for p in (env.extra_libraries or [])]
        new_libs = [x for x in updates.get("WINSTEAM_LIBRARIES", "").split(":") if x]
        old_tag = env.installed_tag()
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
        return changes, notes, env.proposed(prefix_root=new_prefix or None,
                                            extra_libraries=new_libs)

    def review_critical_changes(self, updates: dict[str, str]) -> bool:
        """Show the review dialog when something risky changed.

        Returns True to continue saving. The environment handed to the checker
        describes the settings as they WOULD be, because verifying the ones
        already on disk would answer a question nobody asked.
        """
        from winsteam.review import ChangeReview

        changes, notes, after = self._critical_changes(updates)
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

        dlg = ChangeReview(self, changes, notes, after, bool(env.flatpak))
        return dlg.exec() == QDialog.DialogCode.Accepted

    def apply_proton_choice(self) -> str | None:
        """Install the selected build if it is not the one already in use.

        Done after the config is written so the rest of the settings are saved
        even if the download fails.

        Returns what to add to "Settings Saved" when the selected build is
        not installed (no change, or the download declined), and None when
        the install was started. It runs through Runner, so the window is
        not held for the minutes a download takes, and how it ended goes to
        proton_install_ended: "" when the build was installed, else what to
        add. Without that text, the saved message says only that the
        settings apply to the next session, which reads as the new build
        too.
        """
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
        # By the exit code: Runner's ok is also False for any command that
        # ends within TOO_QUICK_SECONDS, which a cached download can.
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
        """The install Save started has ended; KEPT as apply_proton_choice
        returns it. The composing dialog finishes its save here."""

    def local_tags(self) -> set[str]:
        """Release tags that are unpacked in compatibilitytools.d.

        A build can be on disk without being the one in use, so "installed" and
        "in use" are different labels and only the real one gets each.
        """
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
        """Live feedback, but never blocking -- a path that does not exist yet is
        legitimate if the user is about to run setup into it."""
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


# ---------------------------------------------------------------------------
