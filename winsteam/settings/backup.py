"""Read and write WinSteam backup files.

A reset throws away everything WinSteam knows about itself: the settings file
and the per-game configuration. Neither is reconstructable from the wine prefix
or a Steam library, so a backup is the only way a user gets those choices back
after a reset or a move to another machine.

The format is one text file that carries both pieces verbatim, so a backup is
also readable and hand-editable. Fence lines that cannot occur in either payload
mark the sections:

    #!winsteam-backup 1
    #!settings
    <the WINSTEAM_* config file, byte for byte>
    #!games
    <the per-game [appid] config, byte for byte>
    #!end

Keeping each payload verbatim means comments, unknown keys and hand edits all
survive a backup/restore round trip, which a key-by-key re-serialisation would
quietly drop.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

MAGIC = "#!winsteam-backup"
VERSION = 1
SUFFIX = ".bak"

_FENCE_SETTINGS = "#!settings"
_FENCE_GAMES = "#!games"
_FENCE_END = "#!end"

_SETTING_RE = re.compile(r"^\s*WINSTEAM_[A-Z0-9_]+=", re.M)
_GAME_SECTION_RE = re.compile(r"^\[(\d+)\]\s*$", re.M)


class BackupError(Exception):
    """A backup file that cannot be read as one."""


@dataclass(frozen=True)
class Backup:
    """The two payloads a backup carries, each as verbatim file text."""

    settings: str
    games: str
    version: int = VERSION
    created: str = ""

    def setting_count(self) -> int:
        return len(_SETTING_RE.findall(self.settings))

    def game_count(self) -> int:
        return len(_GAME_SECTION_RE.findall(self.games))

    def summary(self) -> str:
        settings = self.setting_count()
        games = self.game_count()
        return (f"{settings} setting{'' if settings == 1 else 's'} and "
                f"{games} game configuration{'' if games == 1 else 's'}")


def render_backup(settings: str, games: str, created: str = "") -> str:
    """Serialise the settings and per-game text into one backup document."""
    header = f"{MAGIC} {VERSION}"
    if created:
        header += f" {created}"
    parts = [
        header,
        _FENCE_SETTINGS,
        settings.rstrip("\n"),
        _FENCE_GAMES,
        games.rstrip("\n"),
        _FENCE_END,
        "",
    ]
    return "\n".join(parts)


def parse_backup(text: str) -> Backup:
    """Read a backup document back into its two payloads.

    Raises BackupError for anything that is not a WinSteam backup, rather than
    silently restoring an empty configuration over a working one.
    """
    lines = text.splitlines()
    if not lines or not lines[0].startswith(MAGIC):
        raise BackupError("this file is not a WinSteam backup")
    header = lines[0].split()
    version = 0
    if len(header) >= 2:
        try:
            version = int(header[1])
        except ValueError:
            version = 0
    if version < 1:
        raise BackupError("the backup does not name a version it was written at")
    created = header[2] if len(header) >= 3 else ""

    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in lines[1:]:
        if line == _FENCE_SETTINGS:
            current = "settings"
            sections[current] = []
        elif line == _FENCE_GAMES:
            current = "games"
            sections[current] = []
        elif line == _FENCE_END:
            current = None
        elif current is not None:
            sections[current].append(line)

    if "settings" not in sections or "games" not in sections:
        raise BackupError("the backup is missing its settings or games section")

    settings = "\n".join(sections["settings"]).strip("\n")
    games = "\n".join(sections["games"]).strip("\n")
    return Backup(settings=settings, games=games, version=version,
                  created=created)


def write_backup(path: Path, settings: str, games: str,
                 created: str = "") -> None:
    """Write a backup document to path (atomically via a sibling temp file)."""
    from winsteam.pinned_archive import atomic_write

    atomic_write(path, render_backup(settings, games, created).encode(
        "utf-8", "surrogateescape"))


def read_backup(path: Path) -> Backup:
    """Read and validate a backup file. Raises BackupError, including on I/O."""
    try:
        text = path.read_text(errors="surrogateescape")
    except OSError as error:
        raise BackupError(f"could not read {path}: {error.strerror}") from error
    return parse_backup(text)
