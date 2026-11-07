"""Read and write WinSteam backup files.

A reset throws away everything WinSteam knows about itself: the settings file
and the per-game configuration. Neither is reconstructable from the wine prefix
or a Steam library, so a backup is the only way a user gets those choices back
after a reset or a move to another machine.

The format is one text file that carries both pieces verbatim, so a backup is
also readable. Each section fence declares how many lines its payload has, and
the parser then consumes exactly that many lines:

    #!winsteam-backup 1
    #!settings 3
    <3 lines of the WINSTEAM_* config file>
    #!games 5
    <5 lines of the per-game [appid] config>
    #!end

The line count, rather than a sentinel the parser scans for, is what makes the
format safe: a config comment that happens to read "#!end" is consumed as data
because it falls inside the declared span, so it cannot truncate the payload.
Keeping each payload verbatim means comments, unknown keys and hand edits all
survive a backup/restore round trip, which a key-by-key re-serialisation would
quietly drop. A hand edit that leaves a count wrong fails as a BackupError
rather than restoring a silently truncated configuration.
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


def _payload_lines(payload: str) -> list[str]:
    """A payload split into the lines a fence counts. Empty text is no lines,
    not one blank line, so an absent config round-trips as absent."""
    stripped = payload.strip("\n")
    return stripped.split("\n") if stripped else []


def render_backup(settings: str, games: str, created: str = "") -> str:
    """Serialise the settings and per-game text into one backup document."""
    header = f"{MAGIC} {VERSION}"
    if created:
        header += f" {created}"
    settings_lines = _payload_lines(settings)
    games_lines = _payload_lines(games)
    parts = [
        header,
        f"{_FENCE_SETTINGS} {len(settings_lines)}",
        *settings_lines,
        f"{_FENCE_GAMES} {len(games_lines)}",
        *games_lines,
        _FENCE_END,
        "",
    ]
    return "\n".join(parts)


def _take_section(lines: list[str], index: int, fence: str) -> tuple[str, int]:
    """Read a `<fence> <count>` line at index and the count lines after it.

    Returns the joined payload and the index just past it. Raises BackupError
    when the fence is missing or its count does not match what follows, so a
    truncated or hand-mangled backup is refused rather than half-restored.
    """
    if index >= len(lines):
        raise BackupError(f"the backup ends before its {fence} section")
    head = lines[index].split()
    if not head or head[0] != fence:
        raise BackupError(f"expected {fence} but found {lines[index]!r}")
    if len(head) < 2 or not head[1].isdigit():
        raise BackupError(f"the {fence} section does not declare a line count")
    count = int(head[1])
    start = index + 1
    end = start + count
    if end > len(lines):
        raise BackupError(f"the {fence} section claims more lines than the "
                          "backup holds")
    return "\n".join(lines[start:end]), end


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

    settings, index = _take_section(lines, 1, _FENCE_SETTINGS)
    games, index = _take_section(lines, index, _FENCE_GAMES)
    if index >= len(lines) or lines[index] != _FENCE_END:
        raise BackupError("the backup does not end where it should")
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
        text = path.read_text(encoding="utf-8", errors="surrogateescape")
    except OSError as error:
        raise BackupError(f"could not read {path}: {error.strerror}") from error
    return parse_backup(text)
