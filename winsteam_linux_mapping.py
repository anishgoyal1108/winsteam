#!/usr/bin/env python3
"""Keep the Linux Steam client from switching or emptying the Windows games WinSteam plays."""
import sys

from winsteam import linux_mapping
from winsteam.env import env
from winsteam.tools_library import linux_steam_running

USAGE = """\
usage: winsteam_linux_mapping.py add APPID    write a Proton mapping for the game if it has none
       winsteam_linux_mapping.py list         the mappings WinSteam wrote
       winsteam_linux_mapping.py remove       take them back
WINSTEAM_LINUX_MAPPING_TOOL names the tool a mapping uses (proton_experimental by default).
Nothing is written while the Linux Steam client runs, and a mapping the user chose is never touched.
Exit: 0 done or nothing to do, 1 config.vdf could not be read or written, 2 usage, 3 the Linux client is running."""


def record_path():
    return env.state / linux_mapping.RECORD_NAME


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else ""
    if not env.steam_root:
        return 0
    if command == "add" and len(argv) == 3:
        said = linux_mapping.add(
            env.steam_root, record_path(), argv[2],
            env.linux_mapping_tool or linux_mapping.DEFAULT_TOOL,
            linux_steam_running())
        if said:
            print(said)
        return 0
    if command == "list" and len(argv) == 2:
        for appid, tool in linux_mapping.read_record(record_path()):
            print(f"{appid}\t{tool}")
        return 0
    if command == "remove" and len(argv) == 2:
        if linux_steam_running():
            print("not removed: the Linux Steam client is running")
            return 3
        try:
            removed, left = linux_mapping.remove(env.steam_root, record_path())
        except OSError as error:
            print(f"not removed: {error}")
            return 1
        print(f"removed {len(removed)} mapping(s)"
              + (f"; left {len(left)} the user changed: {' '.join(left)}"
                 if left else ""))
        return 0
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
