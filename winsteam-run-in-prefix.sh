#!/bin/sh
# Runs a Windows program (Windows or host path) in the prefix, beside whatever already runs there.
set -u

. "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"
PREFIX="$WINSTEAM_PREFIX_ROOT"
TOOL="$WINSTEAM_TOOL_DIR"
S="$WINSTEAM_STEAM_ROOT"

EXE="${1:-}"
[ -n "$EXE" ] || { echo "usage: $0 <exe> [args...]" >&2; exit 2; }
shift
# A file named from the caller's folder is named whole: the runtime starts from the home folder.
case "$EXE" in
    /*) ;;
    *) [ -e "$EXE" ] && EXE="$(pwd -P)/${EXE#./}" ;;
esac

# The prefix has to exist, running or not; setup opts in to creating it, so a typo still fails.
if [ ! -d "$PREFIX/pfx" ] && [ "${WINSTEAM_ALLOW_CREATE:-0}" != 1 ]; then
    echo "ERROR: no prefix at $PREFIX/pfx" >&2
    echo "       (set WINSTEAM_ALLOW_CREATE=1 to create one, as setup does)" >&2
    exit 1
fi

# Nothing run in the prefix may reach the Linux client appcache through the link Proton leaves.
winsteam_own_appcache

# Beside a running client Proton must not log: it would replace the log file the client is writing.
QUIET=0
client_running && QUIET=1

winsteam_exec_shell '
  S="$1"; PREFIX="$2"; TOOL="$3"; WL="$4"; AID="$5"; RT="$6"; QUIET="$7"; EXE="$8"; shift 8
  export STEAM_COMPAT_CLIENT_INSTALL_PATH="$S" STEAM_COMPAT_DATA_PATH="$PREFIX"
  # PROTON_NATIVE_STEAM keeps the proton script from redoing its steam.exe fixups on a live prefix.
  export PROTON_NATIVE_STEAM=1
  export PROTON_ENABLE_WAYLAND="$WL"
  export SteamGameId="$AID" SteamAppId="$AID"
  [ "$QUIET" = 1 ] && export PROTON_LOG=0
  "$RT/_v2-entry-point" --verb=run -- \
    "$TOOL/proton" run "$EXE" "$@"
' "$S" "$PREFIX" "$TOOL" "$WINSTEAM_WAYLAND" "$WINSTEAM_APPID" \
  "$(winsteam_runtime_dir)" "$QUIET" "$EXE" "$@"
