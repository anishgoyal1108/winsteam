"""Reading Steam's text VDF and appmanifest files.

One owner for the field regexes, escaping rules and block scanning that the
entry-point scripts each carried a private copy of.
"""

import re
from pathlib import Path


def manifest_field(text: str, name: str) -> str | None:
    """One quoted field from an appmanifest, or None."""
    match = re.search(r'"' + re.escape(name) + r'"\s+"(.*)"', text)
    return match.group(1) if match else None


# The fields read_manifest returns. The last three say what the state in the
# file is about (games.install_state): which build is installed, which one
# Steam wants, and whether any depot is installed at all.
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
    """The depot ids one appmanifest lists under InstalledDepots.

    () when the file cannot be read or has no such block. Only the block's
    own entries count: a number further in belongs to a depot, it is not one.
    """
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
    """Locate the `"key" {` block at or after line `start`.

    Returns (key_line, open_brace_line, close_brace_line), or None.
    """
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
    """Which app block of a localconfig.vdf a line sits inside.

    Fed one stripped line at a time; `appid` is the app the line belongs
    to, None outside the "apps" map. An app entry holds blocks of its own
    ("cloud" sorts ahead of LaunchOptions and LastPlayed, and a block can
    hold numeric keys), so only a key at the depth of the map's own entries
    names an app, and only leaving that app's block ends it.
    """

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
