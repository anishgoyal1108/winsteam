#!/usr/bin/env python3
"""
winsteam_linux_mapping.py: keep the Linux Steam client from switching or
emptying the Windows games WinSteam plays.

    winsteam_linux_mapping.py add APPID   write a Proton mapping for the
                                          game in the Linux client's
                                          config.vdf if it has none; run by
                                          winsteam-game.sh before each start
    winsteam_linux_mapping.py list        the mappings WinSteam wrote
    winsteam_linux_mapping.py remove      take them back (Settings' button)

winsteam/linux_mapping.py says why and how. Nothing is written while the
Linux client runs, and a mapping the user chose is never touched.

    WINSTEAM_LINUX_MAPPING_TOOL   the tool a mapping names; proton_experimental
                                  by default

Exit: 0 done or nothing to do, 1 the Linux client's config.vdf could not be
read or written (remove only), 2 usage, 3 the Linux client is running
(remove only).
"""
import sys

from winsteam import linux_mapping
from winsteam.env import env
from winsteam.tools_library import linux_steam_running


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
    print(__doc__.strip(), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
