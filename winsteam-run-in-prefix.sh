#!/bin/sh
# winsteam-run-in-prefix.sh: run a Windows program inside the live Windows-Steam
# prefix, concurrently with whatever is already running there.
#
# WHY
# ---
# On Linux Steam the usual way to attach a tool to a game is `tool %command%`.
# Windows Steam has no %command%, and even if it did, the tool people actually
# want to run alongside a Windows game is usually itself a Windows program: a
# mod loader, a trainer, an FPS unlocker, ReShade's installer, a config editor.
# Those have to run *inside the same wine prefix* to see the same registry, the
# same drive mappings and the same wineserver.
#
# Because the prefix is already up, this joins it rather than creating anything:
# same WINEPREFIX -> same wineserver -> the new process is a sibling of the game
# and can talk to it through ordinary Windows IPC. It uses proton's `run` verb
# (not `waitforexitandrun`), which is the verb meant for exactly this.
#
# THE THREE WAYS TO ATTACH A TOOL, and when each applies:
#
#   1. ENV=          for anything that is a Vulkan layer or reads the
#                    environment: MangoHud, vkBasalt, DXVK/VKD3D knobs. These
#                    load themselves into the game; nothing to launch.
#   2. POSTLAUNCH=   for a LINUX binary that attaches to the running game
#                    (ptrace/`/proc/<pid>/mem`), e.g. sekirofpsunlock. Runs once
#                    the game pid is known, with $GAMEPID exported.
#   3. PRELAUNCH=    for anything that must already be running when the game
#                    starts, including WINDOWS programs via this script.
#
# A fourth route exists and needs no launching at all: a **proxy DLL** dropped
# next to the game executable (dinput8.dll / dxgi.dll / winmm.dll) with a
# WINEDLLOVERRIDES entry. That is how ReShade and most mod loaders inject, and
# it is the same trick winsteam_renderer.py uses to place the Vulkan loader.
#
# Usage:
#   ./winsteam-run-in-prefix.sh 'C:\path\to\tool.exe' [args...]
#   ./winsteam-run-in-prefix.sh /host/path/to/tool.exe [args...]
set -u

. "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"
PREFIX="$WINSTEAM_PREFIX_ROOT"
TOOL="$WINSTEAM_TOOL_DIR"
S="$WINSTEAM_STEAM_ROOT"

EXE="${1:-}"
[ -n "$EXE" ] || { echo "usage: $0 <exe> [args...]" >&2; exit 2; }
shift

# The prefix has to exist; it does NOT have to be running. If the client is up
# this joins its wineserver, if not wine starts one for the prefix.
#
# Setup is the one caller that legitimately needs the opposite -- it runs
# wineboot to bring the prefix into existence -- so it opts in explicitly.
# Keeping this an opt-in rather than deleting the check means an ordinary typo
# still fails loudly instead of silently building a second, empty prefix.
if [ ! -d "$PREFIX/pfx" ] && [ "${WINSTEAM_ALLOW_CREATE:-0}" != 1 ]; then
    echo "ERROR: no prefix at $PREFIX/pfx" >&2
    echo "       (set WINSTEAM_ALLOW_CREATE=1 to create one, as setup does)" >&2
    exit 1
fi

# Whatever is about to run in the prefix must not reach the Linux client's
# appcache through the link Proton leaves in a new prefix (winsteam-env.sh).
winsteam_own_appcache

winsteam_exec_shell '
  S="$1"; PREFIX="$2"; TOOL="$3"; WL="$4"; AID="$5"; RT="$6"; EXE="$7"; shift 7
  export STEAM_COMPAT_CLIENT_INSTALL_PATH="$S" STEAM_COMPAT_DATA_PATH="$PREFIX"
  # Same flags the client is started with, so the tool lands in an identical
  # prefix state. Without PROTON_NATIVE_STEAM the proton script would try its
  # steam.exe fixups again on a prefix that is already live.
  export PROTON_NATIVE_STEAM=1
  export PROTON_ENABLE_WAYLAND="$WL"
  export SteamGameId="$AID" SteamAppId="$AID"
  "$RT/_v2-entry-point" --verb=run -- \
    "$TOOL/proton" run "$EXE" "$@"
' "$S" "$PREFIX" "$TOOL" "$WINSTEAM_WAYLAND" "$WINSTEAM_APPID" \
  "$(winsteam_runtime_dir)" "$EXE" "$@"
