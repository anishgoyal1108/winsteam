#!/usr/bin/env python3
"""
winsteam_tools_library.py: keep Linux Steam's tools out of the Windows
client's reach.

    winsteam_tools_library.py status   what is exposed, and what a move does
    winsteam_tools_library.py move     move the exposed tools, and remove
                                       the Windows client's download
                                       staging of every app in the tools
                                       library; run by run-winsteam-safe.sh
                                       before every start of the Windows
                                       client

winsteam/tools_library.py says why and how. In short: Proton and the Steam
Linux Runtimes are moved (a rename) into a library folder beside the Steam
installation that only the Linux Steam client is told about.

    WINSTEAM_TOOLS_LIBRARY   auto (default): <parent of the Steam folder>/
                             SteamLinuxTools; off: never move anything; or
                             the folder to use, on the Steam folder's
                             filesystem

`move` does nothing, and says so, while either client is running: the Linux
client holds the library in memory, and so does the Windows client.

Exit: 0 done or nothing to do, 1 something could not be moved, 3 a client is
running.
"""
import sys

from winsteam import tools_library
from winsteam.env import env, steam_client_running


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else "status"
    if command not in ("status", "move"):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    tools = env.tools_library_dir
    if tools is None or not env.steam_root:
        print("off: WINSTEAM_TOOLS_LIBRARY=off, or no Steam installation "
              "is configured")
        return 0
    exposed = []
    for root in env.library_roots:
        exposed += tools_library.exposed_tools(root / "steamapps", tools)
    staging = tools_library.stale_staging(env.library_roots, tools)
    if command == "status":
        print(f"tools library: {tools}"
              f"{'' if tools_library.is_tools_library(tools) else ' (not made yet)'}")
        inside = sorted(p.name for p in (tools / "steamapps" / "common").glob("*")
                        if p.is_dir()) if tools.is_dir() else []
        print(f"in it: {', '.join(inside) or 'nothing'}")
        print("exposed to the Windows client: "
              + (", ".join(d for _m, d in exposed) or "nothing"))
        print("the Windows client's staging of apps in it: "
              + (", ".join(str(d) for _a, d in staging) or "none"))
        return 0
    if not exposed and not staging:
        return 0
    if tools_library.linux_steam_running():
        print("not moved: the Linux Steam client is running")
        return 3
    if steam_client_running():
        print("not moved: the Windows Steam client is running")
        return 3
    try:
        done, left = tools_library.move_tools(
            env.steam_root, env.library_roots, tools)
    except (tools_library.ToolsLibraryError, OSError) as e:
        print(f"not moved: {e}")
        return 1
    # Asked again: what this run moved has its staging too.
    removed, kept = tools_library.remove_staging(
        tools_library.stale_staging(env.library_roots, tools))
    done += removed
    left += kept
    for line in done:
        print(line)
    for line in left:
        print(f"LEFT: {line}")
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
