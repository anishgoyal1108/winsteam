"""Reading Steam's text VDF and appmanifest files."""

import re
from pathlib import Path


def manifest_field(text: str, name: str) -> str | None:
    """One quoted field from an appmanifest, or None."""
    match = re.search(r'"' + re.escape(name) + r'"\s+"(.*)"', text)
    return match.group(1) if match else None


# The fields read_manifest returns; the last three describe the install state.
MANIFEST_FIELDS = ("name", "installdir", "StateFlags",
                   "buildid", "TargetBuildID", "SizeOnDisk")


def read_manifest(path: Path) -> dict[str, str] | None:
    """The MANIFEST_FIELDS of one appmanifest ("" when absent), or None."""
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return None
    return {
        name: manifest_field(text, name) or ""
        for name in MANIFEST_FIELDS
    }


def manifest_appid(path: Path) -> str:
    return path.name[len("appmanifest_"):-len(".acf")]


def installed_depots(path: Path) -> tuple[str, ...]:
    """The depot ids one appmanifest lists under InstalledDepots; () when there is no such block."""
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return ()
    block = find_block(lines, 0, "InstalledDepots")
    if block is None:
        return ()
    _key, opened, closed = block
    depots = []
    depth = 0
    for line in lines[opened + 1:closed]:
        text = line.strip()
        if text == "{":
            depth += 1
        elif text == "}":
            depth -= 1
        elif depth == 0:
            entry = re.fullmatch(r'"(\d+)"', text)
            if entry:
                depots.append(entry.group(1))
    return tuple(depots)


def vdf_escape(value: str) -> str:
    """VDF escaping for a value string: only backslash and quote matter."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


_VDF_ESCAPES = {'"': '"', "\\": "\\", "n": "\n", "t": "\t", "r": "\r"}


def vdf_unescape(value: str) -> str:
    """Resolve the backslash escapes Steam writes into text VDF values."""
    out = []
    i = 0
    while i < len(value):
        ch = value[i]
        if ch == "\\" and i + 1 < len(value):
            nxt = value[i + 1]
            out.append(_VDF_ESCAPES.get(nxt, "\\" + nxt))
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def find_block(lines: list[str], start: int, key: str
               ) -> tuple[int, int, int] | None:
    """Find the `"key" {` block from line `start`: (key_line, open_line, close_line), or None."""
    pat = re.compile(r'^\s*"' + re.escape(key) + r'"\s*$')
    for i in range(start, len(lines)):
        if pat.match(lines[i]):
            j = i + 1
            while j < len(lines) and lines[j].strip() == "":
                j += 1
            if j < len(lines) and lines[j].strip() == "{":
                depth, k = 1, j + 1
                while k < len(lines) and depth:
                    s = lines[k].strip()
                    if s == "{":
                        depth += 1
                    elif s == "}":
                        depth -= 1
                    k += 1
                return i, j, k - 1
    return None


class AppsWalker:
    """Which app block of a localconfig.vdf a line sits inside; fed one stripped line at a time."""

    def __init__(self) -> None:
        self.depth = 0
        self.in_apps = False
        self.apps_depth: int | None = None
        self.appid: str | None = None

    def feed(self, text: str) -> None:
        if text == "{":
            self.depth += 1
        elif text == "}":
            self.depth -= 1
            if self.apps_depth is not None and self.depth <= self.apps_depth:
                self.appid = None
            if self.in_apps and self.apps_depth is not None and self.depth < self.apps_depth:
                self.in_apps = False
        else:
            name = re.match(r'^"([^"]+)"$', text)
            if name and name.group(1).lower() == "apps":
                self.in_apps, self.apps_depth = True, self.depth + 1
            elif (name and self.in_apps and self.depth == self.apps_depth
                  and name.group(1).isdigit()):
                self.appid = name.group(1)
