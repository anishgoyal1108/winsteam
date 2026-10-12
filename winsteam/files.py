"""Hand a directory to whatever file manager the desktop already uses.

WinSteam should not have an opinion about which one that is. A KDE session
wants Dolphin, GNOME wants Nautilus, and a user who has set something else
wants that. All three are answered by asking the desktop rather than by
looking for known binaries, which is why there is no list of file managers
here.
"""

import os
import shutil
import subprocess
from pathlib import Path


# Tried in order, and the order is the point. xdg-open is the freedesktop
# standard every desktop routes inode/directory through, so it honours a user
# who changed their default. gio is the same question asked of GLib, for a
# system without xdg-utils installed. The D-Bus interface is last because it
# needs a file manager that is running or activatable, but it is the only one
# that works when neither helper binary is present.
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
    """Open one directory in the desktop's file manager.

    Returns (opened, message). The message is empty on success and says what
    to do about it otherwise, because a button that silently does nothing is
    the same as a button that is broken.
    """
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
    """Start the file manager detached, so it outlives WinSteam.

    Without a new session it is a child of the launcher: closing WinSteam
    takes the file manager's window with it, and a file manager that opens on
    an already-open window returns immediately and looks like a failure.
    """
    subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        cwd=os.sep,
    )
