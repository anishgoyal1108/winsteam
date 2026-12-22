"""The install manifest as the tests read it, and stand-in tools for the routes that stage it."""

import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "packaging" / "manifest"
STAGE = ROOT / "packaging" / "stage.sh"
# The file in an install's folder that names the route it came by, and the routes there are.
KIND_FILE = ".winsteam-install"
KINDS = ("installer", "appimage", "pacman", "rpm", "deb")

# What a route's scripts call; a PATH of these alone has no icon converter.
STAGING_TOOLS = (
    "sh", "bash", "cat", "cp", "rm", "mkdir", "chmod", "dirname", "sed",
    "install", "find", "sort", "rmdir", "id", "env", "grep", "ls", "tr", "mktemp",
)

# What the installer calls beyond them.
INSTALLER_TOOLS = ("mv", "touch")

RSVG_STAND_IN = (
    "#!/bin/sh\n"
    "# Writes what it was asked for where the picture would go.\n"
    'printf \'%s\\n\' "$*" > "$6"\n')


def entries(path=MANIFEST):
    """Every line of the manifest as its words; a manifest that is not there has none."""
    path = Path(path)
    lines = path.read_text().splitlines() if path.is_file() else []
    return [line.split() for line in lines
            if line.strip() and not line.lstrip().startswith("#")]


def of_kind(kind, path=MANIFEST):
    return [words[1:] for words in entries(path) if words[0] == kind]


def modules():
    """The scripts and entry points an install holds, as paths from the top of the tree."""
    return [words[0] for words in of_kind("module")]


def commands():
    """Each command on PATH with the module it runs."""
    return {words[0]: words[1] for words in of_kind("command")}


def installed_code():
    """Every file of code an install holds: the modules and the package's Python."""
    data = [words[0] for words in of_kind("data") if words[0].endswith(".py")]
    return [ROOT / name for name in modules() + data]


def icon_path(size):
    if size == "scalable":
        return "icons/hicolor/scalable/apps/winsteam.svg"
    return f"icons/hicolor/{size}x{size}/apps/winsteam.png"


def installed(libdir, bindir, datadir, raster=True, path=MANIFEST, kind=False):
    """Every path the manifest puts in a tree, with its mode; with a kind, the file that names it."""
    found = {f"{libdir}/{KIND_FILE}": 0o644} if kind else {}
    for kind, *words in entries(path):
        if kind == "module":
            found[f"{libdir}/{words[0]}"] = 0o755
        elif kind == "data":
            found[f"{libdir}/{words[0]}"] = int(words[1], 8) if len(words) > 1 else 0o644
        elif kind == "command":
            found[f"{bindir}/{words[0]}"] = 0o755
        elif kind == "desktop":
            found[f"{datadir}/applications/{words[0]}.desktop"] = 0o644
        elif kind == "icon" and (raster or words[0] == "scalable"):
            found[f"{datadir}/{icon_path(words[0])}"] = 0o644
    return found


def tree(root):
    """Every file and link under a folder with its mode, as paths from the folder."""
    root = Path(root)
    return {"/" + str(path.relative_to(root)): path.lstat().st_mode & 0o777
            for path in root.rglob("*") if path.is_symlink() or not path.is_dir()}


def staging_path(directory, rsvg=True):
    """A PATH of the staging tools alone, with a stand-in icon converter when asked."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    for name in STAGING_TOOLS:
        real = shutil.which(name)
        if real and not (directory / name).exists():
            os.symlink(real, directory / name)
    if rsvg:
        converter = directory / "rsvg-convert"
        converter.write_text(RSVG_STAND_IN)
        converter.chmod(0o755)
    return str(directory)


SYSTEM_PYTHON = """#!/bin/sh
# The system's python3: answers from the files beside it and makes a stand-in environment.
box={box}
printf '%s\\n' "$*" >> "$box/python-calls"
case "$1 $2" in
    "-c import sys"*) cat "$box/version" ;;
    "-c import "*) [ -e "$box/system-imports" ] ;;
    "-m venv")
        mkdir -p "$3/bin"
        echo "home = /usr/bin" > "$3/pyvenv.cfg"
        [ ! -e "$box/venv-fails" ] || {{ echo "ensurepip is not available" >&2; exit 1; }}
        cp "$box/venv-python" "$3/bin/python3"
        chmod 755 "$3/bin/python3" ;;
    *) exit 64 ;;
esac
"""

# What an interpreter says when Qt's own library is there and one it needs from the system is not.
IMPORT_ERROR = ("Traceback (most recent call last):\n"
                '  File "<string>", line 1, in <module>\n'
                "ImportError: libxkbcommon.so.0: cannot open shared object file: No such file or directory\n")

VENV_PYTHON = """#!/bin/sh
# The python3 of a private environment: pip is a record, imports work once it ran.
box={box}
printf '%s\\n' "$*" >> "$box/venv-calls"
case "$1 $2" in
    "-c import "*)
        [ -e "$box/venv-imports" ] || {{ cat "$box/import-error" >&2; exit 1; }} ;;
    "-m pip")
        [ ! -e "$box/pip-fails" ] || {{ echo "no network" >&2; exit 1; }}
        [ -e "$box/pip-installs-nothing" ] || : > "$box/venv-imports" ;;
    *) exit 64 ;;
esac
"""

OWN_PYTHON = """#!/bin/sh
# A Python an install is given: notes what it is asked and imports the modules once pip ran in its folder.
here=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
printf '%s\\n' "$*" >> "$here/calls"
case "$1 $2" in
    "-c import "*) [ -e "$here/imports" ] || { printf '%s\\n' "Traceback:" "no module of that name here" >&2; exit 1; } ;;
    "-m pip") echo "pip: installing"; [ ! -e "$here/pip-fails" ] || exit 1; : > "$here/imports" ;;
    *) exit 64 ;;
esac
"""


def own_python(folder, imports=True, pins="the builds of one image\n"):
    """A folder shaped like the Python an image carries, with a stand-in interpreter in it."""
    folder = Path(folder)
    (folder / "bin").mkdir(parents=True)
    (folder / "bin/python3").write_text(OWN_PYTHON)
    (folder / "bin/python3").chmod(0o755)
    if pins is not None:
        (folder / "pins").write_text(pins)
    if imports:
        (folder / "imports").touch()
    return folder


MENU_REFRESH = """#!/bin/sh
# Records the folder it was asked to index and writes no cache.
printf '%s\\n' "$*" >> {box}/menu-calls
"""


SESSION_BUS = "unix:path=/nonexistent/a-bus-of-the-tests"

ICON_SIGNAL = """#!/bin/sh
# A dbus-send that records its arguments, the bus it was pointed at and what of the install was in place.
box={box}
icon=missing; [ -f "$XDG_DATA_HOME/icons/hicolor/scalable/apps/winsteam.svg" ] && icon=staged
entry=missing; [ -f "$XDG_DATA_HOME/applications/winsteam-launcher.desktop" ] && entry=staged
[ ! -e "$box/bus-slow" ] || sleep 1
printf '%s\\n' "$* | bus ${{DBUS_SESSION_BUS_ADDRESS-none}} | icon $icon | entry $entry" >> "$box/bus-calls"
[ ! -e "$box/bus-refuses" ] || {{ echo "no reply"; echo "Failed to open connection to the bus" >&2; exit 1; }}
"""

DESKTOP_QUESTION = ("--print-reply --dest=org.freedesktop.DBus /org/freedesktop/DBus"
                    " org.freedesktop.DBus.GetNameOwner string:org.gnome.SessionManager")

ASKING_XDG_MIME = f"""#!/bin/sh
# An xdg-mime that asks the session bus which desktop runs before it answers, as the real one may.
dbus-send {DESKTOP_QUESTION} > /dev/null 2>&1
exit 0
"""


def icon_signal(bus=SESSION_BUS):
    """The stand-in's record of the signal KDE's icon loaders hear, sent once the install is in place."""
    return ("--session --type=signal /KIconLoader org.kde.KIconLoader.iconChanged int32:0"
            f" | bus {bus} | icon staged | entry staged")


def icon_cache(data, at):
    """The icon cache of a data folder, and the folder it is in, both last changed at that time."""
    theme = Path(data) / "icons/hicolor"
    theme.mkdir(parents=True, exist_ok=True)
    cache = theme / "icon-theme.cache"
    cache.write_bytes(b"icons that were here once")
    for path in (cache, theme):
        os.utime(path, (at, at))
    return cache


def gtk_trusts(cache):
    """Whether GTK takes its icons from the cache: it does unless the folder is newer by a whole second."""
    return int(cache.stat().st_mtime) >= int(cache.parent.stat().st_mtime)


def quoted(path):
    return "'" + str(path).replace("'", "'\\''") + "'"


class InstallerBox:
    """A home, a data folder and a prefix in one folder, with stand-in tools on a PATH of its own."""

    def __init__(self, base, script=ROOT / "install.sh"):
        self.base = Path(base)
        self.script = Path(script)
        self.box = self.base / "box"
        self.home = self.base / "home"
        self.data = self.base / "data home"
        self.prefix = self.base / "pre fix"
        self.lib = self.prefix / "lib/winsteam"
        self.bin = self.prefix / "bin"
        self.scratch = self.base / "scratch"
        for folder in (self.box, self.home, self.scratch):
            folder.mkdir(parents=True)
        self.path = staging_path(self.base / "tools")
        for name in INSTALLER_TOOLS:
            os.symlink(shutil.which(name), self.base / "tools" / name)
        self.tool("python3", SYSTEM_PYTHON)
        self.tool("update-desktop-database", MENU_REFRESH)
        (self.box / "venv-python").write_text(VENV_PYTHON.format(box=quoted(self.box)))
        (self.box / "import-error").write_text(IMPORT_ERROR)
        self.set(version="3.12", system_imports=True)

    def tool(self, name, text):
        tool = self.base / "tools" / name
        tool.unlink(missing_ok=True)
        tool.write_text(text.format(box=quoted(self.box)))
        tool.chmod(0o755)

    def set(self, version=None, **flags):
        """Say what the stand-ins answer: a version, and a flag file per keyword."""
        if version is not None:
            (self.box / "version").write_text(version + "\n")
        for name, on in flags.items():
            flag = self.box / name.replace("_", "-")
            flag.touch() if on else flag.unlink(missing_ok=True)

    def calls(self, name):
        record = self.box / f"{name}-calls"
        return record.read_text().splitlines() if record.is_file() else []

    def run(self, *arguments, prefix=True, cwd=None, umask=0o022, unread=False, **environment):
        """Run the installer in the box; one that is not there answers like a missing command."""
        if not self.script.is_file():
            return subprocess.CompletedProcess([], 127, "", "no install.sh")
        argv = ["sh", str(self.script), *arguments]
        if prefix:
            argv += ["--prefix", str(self.prefix)]
        env = {"PATH": self.path, "HOME": str(self.home), "XDG_DATA_HOME": str(self.data),
               "TMPDIR": str(self.scratch)}
        env.update(environment)
        env = {name: value for name, value in env.items() if value is not None}
        # With its output unread the call ends when the script does, whatever it left running.
        streams = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL} if unread \
            else {"capture_output": True}
        return subprocess.run(argv, text=True, env=env, cwd=cwd, timeout=60, umask=umask, **streams)

    def expected(self, **folders):
        """What the manifest puts in the box, as paths from its top."""
        lib = folders.get("lib", self.lib)
        binaries = folders.get("bin", self.bin)
        data = folders.get("data", self.data)
        return {"/" + str(Path(path).relative_to(self.base)): mode
                for path, mode in installed(lib, binaries, data, kind=True).items()}

    def files(self):
        """Every file in the home, the data folder, the prefix and the scratch folder, with its mode."""
        found = tree(self.base)
        return {path: mode for path, mode in found.items()
                if not path.startswith(("/box/", "/tools/"))}
