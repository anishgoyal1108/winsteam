"""The RPM spec and the DEB build as the tests run them, with stand-ins for the tools that pack."""

import os
import re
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
        ["sh", "-ec", script], capture_output=True, text=True, timeout=60,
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
