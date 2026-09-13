#!/usr/bin/env python3
"""
winsteam-launchopts.py: get/set a game's launch options in the Windows Steam
client's localconfig.vdf.

WHY
---
`ARGS=` in winsteam-games.conf was parsed and then never used: the value went
nowhere, so every trailing argument configured for a game was silently inert.
There is no way to smuggle arguments through `steam://rungameid/<id>`, and
Windows Steam has no %command%. What it does have is the ordinary per-app
launch-options box, whose value lives in

    userdata/<steamid>/config/localconfig.vdf
        UserLocalConfigStore/Software/Valve/Steam/apps/<appid>/LaunchOptions

and which Steam appends to the game's command line. So the honest way to make
ARGS= work is to write that key before the client starts.

IMPORTANT: the client rewrites localconfig.vdf when it exits, so edits made
while it is running are lost. This refuses to write in that case.

The file is edited line-wise; the rest of the config -- which holds a lot of
state that is not ours -- is left byte-identical.

Usage:
    winsteam-launchopts.py get <appid>
    winsteam-launchopts.py set <appid> "<launch options>"
    winsteam-launchopts.py list
"""
import re
import shutil
import subprocess
import sys

from winsteam_env import env

STEAM = env.steam_dir


def config_path():
    hits = sorted(STEAM.glob("userdata/*/config/localconfig.vdf"))
    if not hits:
        sys.exit(f"no localconfig.vdf under {STEAM}/userdata")
    if len(hits) > 1:
        print(f"note: {len(hits)} user configs, using {hits[0]}", file=sys.stderr)
    return hits[0]


def client_running():
    return subprocess.run(["pgrep", "-x", "steam.exe"],
                          capture_output=True).returncode == 0


def find_block(lines, start, key):
    """Index of the line opening `"key" {` at or after `start`, else None.

    Returns (key_line, open_brace_line, close_brace_line).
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


def apps_block(lines):
    b = find_block(lines, 0, "apps")
    if b is None:
        sys.exit('no "apps" block in localconfig.vdf')
    return b


def _escape(value: str) -> str:
    """VDF escaping for a value string: only backslash and quote matter."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _unescape(value: str) -> str:
    """The inverse of _escape. Without it a value that survives a round trip
    grows a backslash every time, and winsteam-game.sh writes on every launch.
    """
    out = []
    i = 0
    while i < len(value):
        if value[i] == "\\" and i + 1 < len(value):
            out.append(value[i + 1])
            i += 2
            continue
        out.append(value[i])
        i += 1
    return "".join(out)


def get(appid):
    lines = config_path().read_text(errors="replace").splitlines()
    _, o, c = apps_block(lines)
    app = find_block(lines, o, appid)
    if app is None or app[0] > c:
        return None
    for i in range(app[1], app[2]):
        m = re.match(r'^\s*"LaunchOptions"\s+"(.*)"\s*$', lines[i])
        if m:
            return _unescape(m.group(1))
    return ""


def set_(appid, value):
    if client_running():
        sys.exit("steam.exe is running: it rewrites localconfig.vdf on exit, so "
                 "this edit would be lost. Stop the client first.")
    if any(ch in value for ch in "\n\r"):
        sys.exit("launch options cannot contain a line break: the config is "
                 "line oriented and writing one would corrupt it.")
    path = config_path()
    lines = path.read_text(errors="replace").splitlines()
    _, o, c = apps_block(lines)
    esc = _escape(value)

    app = find_block(lines, o, appid)
    if app is None or app[0] > c:
        indent = "\t" * 5
        block = [f'{indent}"{appid}"', f'{indent}{{',
                 f'{indent}\t"LaunchOptions"\t\t"{esc}"', f'{indent}}}']
        lines[o + 1:o + 1] = block
        print(f"created app block for {appid}")
    else:
        for i in range(app[1], app[2]):
            if re.match(r'^\s*"LaunchOptions"\s+".*"\s*$', lines[i]):
                ind = re.match(r"^(\s*)", lines[i]).group(1)
                lines[i] = f'{ind}"LaunchOptions"\t\t"{esc}"'
                break
        else:
            ind = re.match(r"^(\s*)", lines[app[1] + 1]).group(1) \
                if app[1] + 1 < app[2] else "\t" * 6
            lines.insert(app[1] + 1, f'{ind}"LaunchOptions"\t\t"{esc}"')
    # Best-effort backup. A .bak left behind by a run under a different user is
    # not a reason to refuse the edit -- copy2 would fail on it, and the actual
    # config is what matters.
    try:
        shutil.copy2(path, str(path) + ".bak")
    except OSError as e:
        print(f"note: could not refresh backup ({e.strerror}); continuing",
              file=sys.stderr)
    path.write_text("\n".join(lines) + "\n")
    print(f"set LaunchOptions for {appid}: {value or '(cleared)'}")


def list_all():
    lines = config_path().read_text(errors="replace").splitlines()
    _, o, c = apps_block(lines)
    cur = None
    for i in range(o, c):
        m = re.match(r'^\t{5}"(\d+)"\s*$', lines[i])
        if m:
            cur = m.group(1)
        m = re.match(r'^\s*"LaunchOptions"\s+"(.*)"\s*$', lines[i])
        if m and m.group(1):
            print(f"  {cur}: {m.group(1)}")


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    cmd = sys.argv[1]
    if cmd == "list":
        list_all()
        return 0
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    appid = sys.argv[2]
    if cmd == "get":
        v = get(appid)
        print("(no app block)" if v is None else v)
        return 0
    if cmd == "set":
        set_(appid, sys.argv[3] if len(sys.argv) > 3 else "")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
