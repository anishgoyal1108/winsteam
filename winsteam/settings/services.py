"""Configuration and operational services for the WinSteam settings UI.

Kept out of winsteam_launcher.py so the launcher stays a per-game editor.
SettingsActions holds the application-wide configuration and maintenance
operations shared by the composed settings dialog.
"""

import json
from collections.abc import Mapping
from datetime import datetime
import os
import re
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
from winsteam.env import (
    assign_drive_letters, config_path, env, load_config, windows_path_for,
)
import winsteam.compat as compat_mod
from winsteam.pinned_archive import atomic_write
from winsteam.game_env.options import ENV_OPTIONS
from winsteam.ui.theme import set_tone

# Application-wide environment offered as checkboxes. Anything not listed can
# still be typed into the free-form box; these are just the common ones.
GLOBAL_ENV_CHOICES = [
    (option.pair, option.description) for option in ENV_OPTIONS
]


# ---------------------------------------------------------------------------
# config file read/write, preserving comments and unknown keys
# ---------------------------------------------------------------------------
def read_config() -> dict[str, str]:
    """All settings from the config file, unprefixed hand-edited keys too.

    Retired WINSTEAM_CEF_MODE spellings are normalized here so no reader has
    to know them: "unmanaged" was the opt-in accelerated mode and "auto" the
    old default.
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
    # The refresh has one owner: whoever changed the config. Callers no longer
    # re-construct the singleton by convention.
    env.reload()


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
    still on disk and prefix_registered() alone would send the user straight
    back to a launcher that has forgotten everything. This marker forces the
    setup gate until setup runs or a prefix is located again.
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
    return _setup_marker().exists() or not prefix_registered()


def reset_kept_client() -> bool:
    """Whether the gate is up after a reset that left the client in place.

    The gate then said "No Windows Steam client was found yet" above a prefix
    that held one.
    """
    return _setup_marker().exists() and prefix_registered()


def session_running() -> bool:
    """Whether anything is running in the configured wine prefix.

    Imported at call time: winsteam.games reads the libraries and has no
    business being loaded for a module that only edits the settings file.
    """
    from winsteam.games import winsteam_session_running
    return winsteam_session_running()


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
        # Per-game data too, once left behind: each game's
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
    "Reset everything" deletes it with the prefix. The reset said "Either
    choice keeps your installed games".
    """
    steamapps = Path(env.steam_dir) / "steamapps"
    games = []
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
    Linux client, when it wrote any: they are in the Linux client's
    config, which a reset does not touch, and their record in the state
    folder stays with them, so Settings can still take them back."""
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

    Used by Settings and by the setup gate, which could not reach Settings
    once. True when the backup was restored.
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
    back that way, the settings file lost its last setting on the shell side:
    winsteam-env.sh reads it a line at a time, and `read` reports a line with
    no line break after it as the end of the file. Seen on 2026-11-27, where
    the last line was WINSTEAM_TOOL: the launcher showed the restored build
    and the session scripts fell back to whichever build was newest on disk.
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


def wineland_releases(timeout=25):
    """Whitelisted build tags, newest first.

    The updater's `list` reads the local whitelist rather than GitHub, so
    this is an offline call now; the subprocess plumbing stays because the
    script owns the merge order of the index files."""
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
    except (OSError, subprocess.SubprocessError):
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
        self.flatpak = env.flatpak
        self.flatpak_app = env.flatpak_app

    @property
    def library_roots(self):
        out = []
        if self.steam_root:
            out.append(Path(self.steam_root))
        for p in self.extra_libraries:
            if p not in out:
                out.append(p)
        return out


def proton_installed_text(new: str, old: str, compat_dir) -> str:
    """What a finished install did. It said "The previous build was kept for
    rollback", and there is no rollback: the build it replaces stays in its
    own folder, unused, and a prefix does not go back to an older build
    safely (winsteam-update.sh refuses to move one there on its own)."""
    text = f"{new} is now in use."
    if old and old != new:
        text += (f"\n\nThe build it replaces, {old}, stays in {compat_dir} "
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

    lib_list = None
    lib_note = None
    prefix_edit = None
    prefix_note = None
    proton_combo = None
    _proton_start = ""

    # ---- maintenance ------------------------------------------------------
    def open_logs(self):
        from winsteam.logs import LogViewer

        LogViewer(self).exec()

    def remove_linux_mappings(self):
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

    def regen_shortcuts(self):
        script = env.home / "gen-game-shortcuts.sh"
        if not script.is_file():
            QMessageBox.warning(self, "Not found", f"{script} is missing.")
            return
        try:
            # PRUNE=1: the entries of games no library has any more go too
            # (setup runs the same script without it, adding only).
            r = subprocess.run(
                ["sh", str(script)], capture_output=True, text=True, timeout=600,
                env=dict(os.environ, PRUNE="1"),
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

    def select_wineland(self):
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
        tags = compat_mod.whitelist(compat_mod.load_index())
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
        # making them find it, and say that it is there: the text asked to
        # replace the Proton version after this had selected it.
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

    def check_winsteam(self):
        """Ask winsteam-selfupdate.sh, and offer an install only where it can
        put one in.

        Its exit codes: 0 up to date, 10 a newer release it can install here,
        11 a newer release this copy takes from pacman or git (its own text
        says which), 12 the feed was not read. Every answer used to be either
        "Install?" or "Up to date": a package or a checkout was asked
        "WinSteam has updates! Install?" and Yes could only show the refusal,
        and a feed that could not be reached was titled "Up to date".
        """
        script = env.home / "winsteam-selfupdate.sh"
        if not script.is_file():
            QMessageBox.warning(self, "Not available", "The updater is not installed.")
            return
        r = self._run_selfupdate(script, "check", 60, "Could not check")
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
            ri = self._run_selfupdate(script, "install", 600, "Update failed")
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

    def _run_selfupdate(self, script, command, timeout, title):
        """One call of the self-updater with the wait cursor up; None, and the
        reason shown under TITLE, when it could not be run or did not end in
        time. A timeout raised out of this slot would end the program."""
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            return subprocess.run(
                ["sh", str(script), command],
                capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            reason = (f"winsteam-selfupdate.sh {command} did not finish "
                      f"within {timeout} s.")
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
    def reset_winsteam(self):
        """Pick a scope, offer a backup, confirm once, then wipe and hand the
        user back to first-time setup."""
        # Before any question: a reset under a running session deletes the
        # settings it was started with, and the wider one deletes the wine
        # prefix out from under the client (its processes go on running from
        # files that are gone, and setup then finds "Steam is running" in a
        # prefix that does not exist). Until 2026-11-27 nothing here looked.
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

        def rm(path):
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
        # The launcher checks this after the dialog closes and opens setup.
        self.post_action = "first-time-setup"
        msg = f"Removed {len(removed)} item(s)."
        if failed:
            msg += "\n\nCould not remove:\n" + "\n".join(failed[:6])
        msg += "\n\nWinSteam will return to first-time setup."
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

    def remove_library(self):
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

    def _critical_changes(self, updates, vet_prefix, vet_library, proton_change_note):
        """Gather the (label, old, new) rows and their notes for a save."""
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
        return changes, notes, _PendingEnv(new_prefix, new_libs)

    def review_critical_changes(self, updates):
        """Show the review dialog when something risky changed.

        Returns True to continue saving. The environment handed to the checker
        describes the settings as they WOULD be, because verifying the ones
        already on disk would answer a question nobody asked.
        """
        from winsteam.review import (
            ChangeReview,
            proton_change_note,
            vet_library,
            vet_prefix,
        )

        changes, notes, after = self._critical_changes(
            updates, vet_prefix, vet_library, proton_change_note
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

        dlg = ChangeReview(self, changes, notes, after, bool(env.flatpak))
        return dlg.exec() == QDialog.DialogCode.Accepted

    def apply_proton_choice(self):
        """Install the selected build if it is not the one already in use.

        Done after the config is written so the rest of the settings are saved
        even if the download fails.

        Returns what to add to "Settings Saved" when the selected build was
        not installed (declined, or the install failed), else "". The saved
        message said only that the settings apply to the next session, which
        read as the new build too.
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
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            r = subprocess.run(
                ["sh", str(env.home / "winsteam-update.sh"), "update", want],
                capture_output=True,
                text=True,
                timeout=1800,
            )
        except (OSError, subprocess.SubprocessError) as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Install failed", str(e))
            return kept
        QApplication.restoreOverrideCursor()
        if r.returncode == 0:
            QMessageBox.information(
                self, "Proton build installed",
                proton_installed_text(want, self._proton_start,
                                      env.compat_dir))
            env.reload()
            return ""
        QMessageBox.warning(
            self,
            "Install failed",
            (r.stderr or r.stdout or "unknown error").strip()[-1000:],
        )
        return kept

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
            pass  # an unreadable compat dir lists no installed tags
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
        _root, msg = normalize_prefix_root(t)
        if msg:
            set_tone(self.prefix_note, "warning")
            self.prefix_note.setText(msg)
        else:
            set_tone(self.prefix_note, "success")
            self.prefix_note.setText("Windows Steam client found here.")


# ---------------------------------------------------------------------------
