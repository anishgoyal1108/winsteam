"""The RPM spec and the builds of the release files as tests run them, with stand-ins for the packers."""

import hashlib
import io
import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

from tests import _manifest as manifest

ROOT = manifest.ROOT
SPEC = ROOT / "packaging" / "winsteam.spec"
# Where a package puts the shared folder, the commands and the data.
FOLDERS = ("/usr/lib/winsteam", "/usr/bin", "/usr/share")
RPM_LICENCES = {"/usr/share/licenses/winsteam/LICENSE": 0o644,
                "/usr/share/licenses/winsteam/LICENSE.d7vk": 0o644}
SECTIONS = ("description", "prep", "build", "install", "check", "files", "changelog")


def text(path):
    """A packaging file's text; one that is not there fails the test that asks."""
    assert Path(path).is_file(), f"{path} is not there"
    return Path(path).read_text()


def spec_fields(name):
    """Every value the spec's preamble gives one tag, in order."""
    return re.findall(rf"^{name}:[ \t]*(.*)$", text(SPEC), re.M)


def spec_globals():
    return dict(re.findall(r"^%global (\w+) (.*)$", text(SPEC), re.M))


def spec_section(name):
    """The lines under one section of the spec, up to the next one."""
    ends = "|".join(SECTIONS)
    match = re.search(rf"^%{name}\b[^\n]*\n(.*?)(?=^%(?:{ends})\b|\Z)", text(SPEC), re.M | re.S)
    assert match, f"the spec has no %{name}"
    return match.group(1)


def spec_macros(base):
    """What rpmbuild would put for the macros the spec uses, with the build's folders under a base."""
    return dict(spec_globals(), buildroot=str(Path(base) / "root"), winsteam_src=str(ROOT),
                _builddir=str(Path(base) / "build"), _bindir="/usr/bin",
                _licensedir="/usr/share/licenses", name="winsteam")


def expanded(spec_text, macros):
    """Spec text with every macro put in; one the test cannot answer fails it."""
    def value(match):
        assert match.group(1) in macros, f"the spec uses a macro the tests cannot answer: {match.group(0)}"
        return macros[match.group(1)]
    return re.sub(r"%\{(\w+)\}", value, spec_text).replace("%%", "%")


def rpm_route(base, path=None):
    """The spec's install section as rpmbuild runs it, by sh on a temporary build root."""
    base = Path(base)
    (base / "build").mkdir(parents=True, exist_ok=True)
    script = expanded(spec_section("install"), spec_macros(base))
    result = subprocess.run(
        ["sh", "-ec", script], capture_output=True, text=True, timeout=60, cwd=base / "build",
        env=dict(os.environ, PATH=path or manifest.staging_path(base / "bin")))
    return result, base / "root", FOLDERS, RPM_LICENCES


def rpm_file_list(base):
    """What the files section names once the install section ran: files, folders, licence files."""
    section = text(SPEC)[text(SPEC).index("\n%files"):]
    lines = (Path(base) / "build" / "winsteam.files").read_text().splitlines()
    lines += expanded(section, spec_macros(base)).splitlines()
    return ({line for line in lines if line.startswith("/")},
            {line.split(" ", 1)[1] for line in lines if line.startswith("%dir ")},
            {line.split(" ", 1)[1] for line in lines if line.startswith("%license ")})


DEB = ROOT / "packaging" / "deb"


def control_fields(control_text=None):
    """The fields of a DEB control file; the description keeps its first line alone."""
    control_text = text(DEB / "control") if control_text is None else control_text
    return dict(re.findall(r"^([A-Za-z-]+): (.*)$", control_text, re.M))


def names(field_text):
    """The packages one dependency field names, an alternative kept as written."""
    return [name.strip() for name in field_text.split(",")]


BUILD = ROOT / "packaging" / "build.sh"
# What the DEB build puts in its root beyond the manifest's files.
DEB_ADDED = {"/usr/share/doc/winsteam/copyright": 0o644,
             "/usr/share/lintian/overrides/winsteam": 0o644,
             "/DEBIAN/control": 0o644}
# What the build script calls beyond the staging tools.
BUILD_TOOLS = ("du", "cut", "basename", "mv", "curl", "sha256sum", "tar", "gzip", "ln")

DPKG_DEB = """#!/bin/sh
# Records what it was asked, keeps a copy of the root and writes the file.
box={box}
printf '%s\\n' "$@" > "$box/dpkg-deb-arguments"
echo "dpkg-deb: building package"
[ ! -e "$box/dpkg-deb-fails" ] || exit 3
cp -R "$4" "$box/root"
echo packed > "$5"
"""

RPMBUILD = """#!/bin/sh
# Records what it was asked and writes a package where rpmbuild would, unless told otherwise.
box={box}
printf '%s\\n' "$@" > "$box/rpmbuild-arguments"
echo "rpmbuild: building"
[ ! -e "$box/rpmbuild-fails" ] || exit 3
[ ! -e "$box/rpmbuild-writes-nothing" ] || exit 0
for word; do
    case "$word" in "_topdir "*) top=${{word#_topdir }} ;; esac
done
mkdir -p "$top/RPMS/x86_64"
echo packed > "$top/RPMS/x86_64/winsteam-test-1.x86_64.rpm"
"""

MKSQUASHFS = """#!/bin/sh
# Records what it was asked, keeps a copy of the folder and writes the file.
box={box}
printf '%s\\n' "$@" > "$box/mksquashfs-arguments"
echo "mksquashfs: packing"
[ ! -e "$box/mksquashfs-fails" ] || exit 3
cp -R "$1" "$box/image"
echo packed > "$2"
"""

STAND_INS = {"rpmbuild": RPMBUILD, "dpkg-deb": DPKG_DEB, "mksquashfs": MKSQUASHFS}


class BuildBox:
    """A PATH with stand-ins for the tools that pack, a scratch folder and a folder for what they record."""

    def __init__(self, base, script=BUILD, rsvg=True, tools=tuple(STAND_INS), without=()):
        self.base = Path(base)
        self.script = Path(script)
        self.box = self.base / "box"
        self.scratch = self.base / "scratch"
        self.out = self.base / "out"
        for folder in (self.box, self.scratch):
            folder.mkdir(parents=True)
        self.path = manifest.staging_path(self.base / "tools", rsvg=rsvg)
        for name in BUILD_TOOLS:
            if name not in without:
                os.symlink(shutil.which(name), self.base / "tools" / name)
        for name, stand_in in STAND_INS.items():
            if name in tools:
                tool = self.base / "tools" / name
                tool.write_text(stand_in.format(box=manifest.quoted(self.box)))
                tool.chmod(0o755)

    def flag(self, name):
        (self.box / name).touch()

    def arguments(self, tool):
        record = self.box / f"{tool}-arguments"
        return record.read_text().splitlines() if record.is_file() else None

    def run(self, *arguments, cwd=None, umask=0o022):
        """Run the build script in the box; one that is not there answers like a missing command."""
        if not self.script.is_file():
            return subprocess.CompletedProcess([], 127, "", "no build.sh")
        return subprocess.run(
            ["sh", str(self.script), *arguments], capture_output=True, text=True, cwd=cwd,
            env=dict(os.environ, PATH=self.path, TMPDIR=str(self.scratch)), timeout=60, umask=umask)


def deb_route(base):
    """The build script on the real tree, up to the root it hands to the tool that packs it."""
    box = BuildBox(base)
    return box.run("deb", str(box.out)), box.box / "root", FOLDERS, DEB_ADDED


def listed_mode(permissions):
    """The mode bits of a listing's permission word, such as -rwxr-xr-x."""
    return sum(1 << (8 - place) for place, letter in enumerate(permissions[1:10]) if letter != "-")


IMAGE_PINS = ROOT / "packaging" / "appimage" / "pins"
RUNTIME = b"the runtime of a test\n"
# What the image holds beside the release and the Python, and what the stand-in Python leaves in its folder.
IMAGE_TOP = {"/AppRun": 0o755, "/winsteam.desktop": 0o644, "/winsteam.svg": 0o644,
             "/winsteam.png": 0o644, "/.DirIcon": 0o777}
IMAGE_PYTHON = {"/python/bin/python3": 0o755, "/python/calls": 0o644, "/python/imports": 0o644,
                "/python/pins": 0o644, "/python/lib/kept.py": 0o644}


def python_archive(top="python", interpreter=manifest.OWN_PYTHON):
    """A gzipped tar shaped like the standalone Python's, with a stand-in interpreter."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz", compresslevel=1) as tar:
        for name, text, mode in ((f"{top}/bin/python3", interpreter, 0o755),
                                 (f"{top}/lib/kept.py", "# a module\n", 0o644)):
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(text.encode()), mode
            tar.addfile(info, io.BytesIO(text.encode()))
    return buffer.getvalue()


def downloads():
    """What a build of the image fetches, as (kind, name, bytes); the names sort as they are listed."""
    return [("python", "cpython-0.0+test-x86_64.tar.gz", python_archive()),
            ("wheel", "one-1.0-py3-none-any.whl", b"the first wheel\n"),
            ("wheel", "two-2.0-cp314-x86_64.whl", b"the second wheel\n"),
            ("runtime", "runtime-x86_64", RUNTIME)]


def serve(folder, files):
    """Write the downloads into a folder and give the pins that name them there by file:// address."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    lines = ["# Kinds as the tree's own pins have them.", ""]
    for kind, name, data in files:
        (folder / name).write_bytes(data)
        lines.append(f"{kind} {hashlib.sha256(data).hexdigest()} {name} file://{folder}/{name}")
    return "\n".join(lines) + "\n"


def tree_with_pins(base, pins):
    """The tree here through links, but with pins of the test's own; the build finds itself in it."""
    tree = Path(base)
    (tree / "packaging/appimage").mkdir(parents=True)
    for folder, real in ((tree, ROOT), (tree / "packaging", ROOT / "packaging"),
                         (tree / "packaging/appimage", ROOT / "packaging/appimage")):
        for entry in (real.iterdir() if real.is_dir() else ()):
            if entry.name not in ("packaging", "appimage", "pins", ".git"):
                os.symlink(entry, folder / entry.name)
    (tree / "packaging/appimage/pins").write_text(pins)
    return tree


def image_route(base):
    """The folder the build hands to the tool that packs it, and what its entry script installs from it."""
    base = Path(base)
    tree = tree_with_pins(base / "tree", serve(base / "served", downloads()))
    build = BuildBox(base / "build", script=tree / "packaging/build.sh")
    built = build.run("appimage", str(build.out))
    if built.returncode != 0:
        return built, base, ("/none", "/none", "/none"), {}
    box = manifest.InstallerBox(base / "box", script=build.box / "image/AppRun")
    installed = box.run("--install")
    added = {path: mode for path, mode in manifest.tree(box.base).items()
             if path.startswith(("/box/", "/tools/"))}
    lib = "/" + str(box.lib.relative_to(box.base))
    added.update({lib + path: mode for path, mode in IMAGE_PYTHON.items()})
    return installed, box.base, (box.lib, box.bin, box.data), added


def tree_at_version(base, version):
    """The tree here through links, but with a version of the test's own; the build finds itself in it."""
    tree = Path(base)
    (tree / "packaging").mkdir(parents=True)
    for folder, real in ((tree, ROOT), (tree / "packaging", ROOT / "packaging")):
        for entry in real.iterdir():
            if entry.name not in ("packaging", "VERSION", ".git"):
                os.symlink(entry, folder / entry.name)
    (tree / "VERSION").write_text(version + "\n")
    return tree


def archive_members(archive):
    """Every entry of a gzipped tar as {name: (kind, mode, owner ids, content)}, folders with a slash."""
    found = {}
    with tarfile.open(archive, mode="r:gz") as tar:
        for member in tar.getmembers():
            kind = "folder" if member.isdir() else "file" if member.isfile() else "other"
            content = tar.extractfile(member).read() if member.isfile() else None
            found[member.name + ("/" if member.isdir() else "")] = (
                kind, member.mode & 0o777, (member.uid, member.gid), content)
    return found
