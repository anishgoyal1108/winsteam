"""Hand a directory to whatever file manager the desktop already uses."""

import os
import shutil
import subprocess
from pathlib import Path


# Tried in order: xdg-open honours the user's default, gio needs no xdg-utils, D-Bus needs neither.
def _openers(directory: str) -> list[tuple[str, list[str]]]:
    return [
        ("xdg-open", ["xdg-open", directory]),
        ("gio", ["gio", "open", directory]),
        ("dbus-send", [
            "dbus-send", "--session", "--print-reply",
            "--dest=org.freedesktop.FileManager1",
            "/org/freedesktop/FileManager1",
            "org.freedesktop.FileManager1.ShowFolders",
            f"array:string:file://{directory}",
            "string:",
        ]),
    ]


def open_directory(path, spawn=None) -> tuple[bool, str]:
    """Open one directory in the desktop's file manager; returns (opened, message for the user)."""
    spawn = spawn or _spawn
    if path is None:
        return False, "WinSteam does not know where this game is installed."
    directory = Path(path)
    if not directory.is_dir():
        return False, (
            f"{directory} is not there any more. The game may have been "
            "moved or uninstalled since this list was built."
        )
    resolved = str(directory.resolve())
    missing = []
    for program, command in _openers(resolved):
        if shutil.which(program) is None:
            missing.append(program)
            continue
        try:
            spawn(command)
        except OSError as error:
            missing.append(f"{program} ({error.strerror or error})")
            continue
        return True, ""
    return False, (
        "WinSteam could not find a way to ask this desktop to open a folder. "
        f"It tried {', '.join(missing)}. Installing xdg-utils gives every "
        f"desktop one. The folder is {resolved}"
    )


def _spawn(command: list[str]) -> None:
    """Start the file manager detached, so it outlives WinSteam."""
    subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        cwd=os.sep,
    )
