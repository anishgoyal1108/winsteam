#!/usr/bin/env python3
"""Get and set a game's launch options in the Windows Steam client's localconfig.vdf."""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

from winsteam.atomicfile import atomic_write
from winsteam.env import env, steam_client_running
from winsteam import login
from winsteam.games import GamesConf
from winsteam.steamfiles import find_block, vdf_escape, vdf_unescape

USAGE = """\
usage: winsteam_launchopts.py get APPID
       winsteam_launchopts.py set APPID "LAUNCH OPTIONS"
       winsteam_launchopts.py set APPID --clear
       winsteam_launchopts.py args APPID "THE GAME'S ARGS="
       winsteam_launchopts.py list
       winsteam_launchopts.py reconcile
Nothing is written while the Steam client runs: the client rewrites the file when it exits."""


def _steam() -> Path:
    """The Steam directory, read live rather than snapshotted at import."""
    return env.steam_dir


class LaunchOptsError(Exception):
    """A launch-options operation that cannot proceed, reported by main()."""


def _read_lines(path):
    """The file as lines, split on line feeds only, with bytes that are not UTF-8 kept intact."""
    return path.read_bytes().decode("utf-8", "surrogateescape").split("\n")


def _write_lines(path, lines):
    atomic_write(path, "\n".join(lines).encode("utf-8", "surrogateescape"))


def _active_account_id():
    """The account the client is signed in to, as a userdata folder name; None when signed out."""
    value = login.active_user()
    return str(value) if value else None


def config_path() -> Path:
    """The localconfig.vdf of the account the client will actually read."""
    hits = sorted(_steam().glob("userdata/*/config/localconfig.vdf"))
    if not hits:
        raise LaunchOptsError(f"no localconfig.vdf under {_steam()}/userdata")
    if len(hits) == 1:
        return hits[0]
    active = _active_account_id()
    for h in hits:
        if h.parent.parent.name == active:
            print(f"note: {len(hits)} user configs, using signed-in account "
                  f"{active}: {h}", file=sys.stderr)
            return h
    print(f"note: {len(hits)} user configs and no signed-in account to choose "
          f"between them, using {hits[0]}", file=sys.stderr)
    return hits[0]


def apps_block(lines):
    b = find_block(lines, 0, "apps")
    if b is None:
        raise LaunchOptsError('no "apps" block in localconfig.vdf')
    return b


def leading_space(line: str) -> str:
    """The whitespace a line starts with."""
    return line[:len(line) - len(line.lstrip())]


def app_indent(lines, open_brace, close_brace) -> str:
    """The indentation this file uses for an app block inside "apps", read from the file."""
    for i in range(open_brace + 1, close_brace):
        m = re.match(r'^(\s*)"[^"]+"\s*$', lines[i])
        if m:
            return m.group(1)
    return "\t" * 5


def launch_options(appid) -> str | None:
    lines = _read_lines(config_path())
    _, o, c = apps_block(lines)
    app = find_block(lines, o, appid)
    if app is None or app[0] > c:
        return None
    for i in range(app[1], app[2]):
        m = re.match(r'^\s*"LaunchOptions"\s+"(.*)"\s*$', lines[i])
        if m:
            return vdf_unescape(m.group(1))
    return ""


def set_launch_options(appid, value) -> None:
    if steam_client_running():
        raise LaunchOptsError("steam.exe is running: it rewrites localconfig.vdf on exit, so "
                              "this edit would be lost. Stop the client first.")
    if any(ch in value for ch in "\n\r"):
        raise LaunchOptsError("launch options cannot contain a line break: the config is "
                              "line oriented and writing one would corrupt it.")
    path = config_path()
    lines = _read_lines(path)
    _, o, c = apps_block(lines)
    esc = vdf_escape(value)
    # Whatever the file ends its lines with, the new ones end with too.
    eol = "\r" if lines[o].endswith("\r") else ""

    app = find_block(lines, o, appid)
    if app is None or app[0] > c:
        indent = app_indent(lines, o, c)
        block = [f'{indent}"{appid}"{eol}', f'{indent}{{{eol}',
                 f'{indent}\t"LaunchOptions"\t\t"{esc}"{eol}',
                 f'{indent}}}{eol}']
        lines[o + 1:o + 1] = block
        print(f"created app block for {appid}")
    else:
        for i in range(app[1], app[2]):
            if re.match(r'^\s*"LaunchOptions"\s+".*"\s*$', lines[i]):
                ind = leading_space(lines[i])
                lines[i] = f'{ind}"LaunchOptions"\t\t"{esc}"{eol}'
                break
        else:
            ind = leading_space(lines[app[1] + 1]) \
                if app[1] + 1 < app[2] else "\t" * 6
            lines.insert(app[1] + 1,
                         f'{ind}"LaunchOptions"\t\t"{esc}"{eol}')
    _backup_once(path)
    _write_lines(path, lines)
    print(f"set LaunchOptions for {appid}: {value or '(cleared)'}")


def _backup_once(path):
    """Best-effort backup, made once, so it stays the file as the client wrote it."""
    backup = path.with_name(path.name + ".bak")
    if not backup.exists():
        try:
            shutil.copy2(path, backup)
        except OSError as e:
            print(f"note: could not write backup ({e.strerror}); continuing",
                  file=sys.stderr)


def remove_launch_options(appid) -> bool:
    """Take an app's LaunchOptions line out of its block; True if a line was removed."""
    if steam_client_running():
        raise LaunchOptsError("steam.exe is running: it rewrites localconfig.vdf on exit, so "
                              "this edit would be lost. Stop the client first.")
    path = config_path()
    lines = _read_lines(path)
    _, o, c = apps_block(lines)
    app = find_block(lines, o, appid)
    if app is None or app[0] > c:
        return False
    for i in range(app[1], app[2]):
        if re.match(r'^\s*"LaunchOptions"\s+".*"\s*$', lines[i]):
            del lines[i]
            break
    else:
        return False
    _backup_once(path)
    _write_lines(path, lines)
    return True


def _record_path() -> Path:
    return env.state / "launch-options.json"


def _configured_args() -> dict[str, str]:
    """appid -> ARGS= for every game in the games file; LaunchOptsError when it cannot be read."""
    conf = GamesConf(env.games_conf)
    if conf.unreadable:
        raise LaunchOptsError(f"cannot read {env.games_conf}: {conf.unreadable}")
    return {appid: (conf.get(appid) or {}).get("ARGS", "")
            for appid in conf.sections()}


def _seed_record() -> dict[str, str]:
    """Notes for an install that has none: games whose launch option equals their ARGS=."""
    record = {}
    for appid, args in _configured_args().items():
        if args and launch_options(appid) == args:
            record[appid] = args
    return record


def _load_record() -> dict[str, str]:
    """The notes, seeded on first use; a file that cannot be read is no notes at all."""
    path = _record_path()
    if not path.exists():
        return _seed_record()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, str)}


def _save_record(record: dict[str, str]) -> None:
    atomic_write(_record_path(), (json.dumps(record, indent=1, sort_keys=True)
                                  + "\n").encode("utf-8"))


def note_written(appid: str, value: str) -> None:
    """Remember that WinSteam wrote `value` for `appid` from its ARGS=."""
    record = _load_record()
    record[appid] = value
    _save_record(record)


def reconcile() -> list[str]:
    """Take back the launch options of games whose ARGS= is empty now; returns what was done."""
    known = _record_path().exists()
    try:
        record = _load_record()
    except LaunchOptsError:
        return []       # no config to read yet: nothing written, nothing noted
    args = _configured_args()
    stale = sorted(appid for appid in record if not args.get(appid, "").strip())
    if not stale:
        if not known:
            _save_record(record)
        return []
    if steam_client_running():
        return []
    said = []
    for appid in stale:
        wrote = record.pop(appid)
        if launch_options(appid) == wrote:
            remove_launch_options(appid)
            said.append(f"{appid}: its arguments were emptied, so the launch "
                        f"option WinSteam wrote was removed ({wrote})")
        else:
            said.append(f"{appid}: its launch option was changed in Steam "
                        "since WinSteam wrote it, left as it is")
    _save_record(record)
    return said


def list_all() -> None:
    lines = _read_lines(config_path())
    _, o, c = apps_block(lines)
    indent = app_indent(lines, o, c)
    cur = None
    for i in range(o, c):
        m = re.match(r'^(\s*)"(\d+)"\s*$', lines[i])
        if m and m.group(1) == indent:
            cur = m.group(2)
            continue
        # Printed only under an app id that was recognised.
        m = re.match(r'^\s*"LaunchOptions"\s+"(.*)"\s*$', lines[i])
        if m and m.group(1) and cur is not None:
            print(f"  {cur}: {vdf_unescape(m.group(1))}")


def main(argv: list[str]) -> int:
    try:
        return _dispatch(argv[1:])
    except LaunchOptsError as error:
        print(error, file=sys.stderr)
        return 1


def _dispatch(argv):
    if not argv:
        print(USAGE, file=sys.stderr)
        return 2
    cmd = argv[0]
    if cmd == "list":
        list_all()
        return 0
    if cmd == "reconcile":
        for line in reconcile():
            print(line)
        return 0
    if len(argv) < 2:
        print(USAGE, file=sys.stderr)
        return 2
    appid = argv[1]
    if cmd == "get":
        v = launch_options(appid)
        print("(no app block)" if v is None else v)
        return 0
    if cmd == "set":
        if len(argv) < 3:
            print("set needs the launch options to write. To empty them, pass "
                  "--clear.", file=sys.stderr)
            return 2
        set_launch_options(appid, "" if argv[2] == "--clear" else argv[2])
        return 0
    if cmd == "args":
        if len(argv) < 3 or not argv[2]:
            print("args needs the game's arguments. A game with none is "
                  "handled by reconcile.", file=sys.stderr)
            return 2
        set_launch_options(appid, argv[2])
        note_written(appid, argv[2])
        return 0
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
