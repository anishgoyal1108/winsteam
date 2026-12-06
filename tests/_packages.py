"""The RPM spec and the DEB build as the tests run them, with stand-ins for the tools that pack."""

import os
import re
import shutil
import subprocess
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
BUILD_TOOLS = ("du", "cut", "basename", "mv")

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


class BuildBox:
    """A PATH with stand-ins for the tools that pack, a scratch folder and a folder for what they record."""

    def __init__(self, base, script=BUILD, rsvg=True, tools=("rpmbuild", "dpkg-deb")):
        self.base = Path(base)
        self.script = Path(script)
        self.box = self.base / "box"
        self.scratch = self.base / "scratch"
        self.out = self.base / "out"
        for folder in (self.box, self.scratch):
            folder.mkdir(parents=True)
        self.path = manifest.staging_path(self.base / "tools", rsvg=rsvg)
        for name in BUILD_TOOLS:
            os.symlink(shutil.which(name), self.base / "tools" / name)
        for name, stand_in in (("rpmbuild", RPMBUILD), ("dpkg-deb", DPKG_DEB)):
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
            env={"PATH": self.path, "TMPDIR": str(self.scratch)}, timeout=60, umask=umask)


def deb_route(base):
    """The build script on the real tree, up to the root it hands to the tool that packs it."""
    box = BuildBox(base)
    return box.run("deb", str(box.out)), box.box / "root", FOLDERS, DEB_ADDED


def listed_mode(permissions):
    """The mode bits of a listing's permission word, such as -rwxr-xr-x."""
    return sum(1 << (8 - place) for place, letter in enumerate(permissions[1:10]) if letter != "-")
