"""The install manifest as the tests read it, and stand-in tools for the routes that stage it."""

import os
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "packaging" / "manifest"
STAGE = ROOT / "packaging" / "stage.sh"

# What a route's scripts call; a PATH of these alone has no icon converter.
STAGING_TOOLS = (
    "sh", "bash", "cat", "cp", "rm", "mkdir", "chmod", "dirname", "sed",
    "install", "find", "sort", "rmdir", "id", "env", "grep", "ls", "tr",
)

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


def installed(libdir, bindir, datadir, raster=True, path=MANIFEST):
    """Every path the manifest puts in a tree, with its mode."""
    found = {}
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
