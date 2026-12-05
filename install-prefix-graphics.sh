#!/bin/sh
# Sets the DllOverrides Proton would pass: games started by Windows Steam skip the proton script.

set -u

. "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"
PREFIX="$WINSTEAM_PREFIX_ROOT"
# The configured build, which need not be under the Steam root.
TOOL="$WINSTEAM_TOOL_DIR"
S="$WINSTEAM_STEAM_ROOT"
mkdir -p "$WINSTEAM_LOG_DIR"
LOG="$WINSTEAM_LOG_DIR/install-prefix-graphics.log"

# native,builtin falls back to the Wine builtin when a DLL is absent.
OVERRIDES="d3d9 d3d10core d3d11 dxgi d3d12 d3d12core nvapi nvapi64 nvofapi64"

: >"$LOG"
echo "prefix: $PREFIX"

# reg.exe, not an edit of user.reg: a running wineserver would overwrite the file.
cmds=""
for dll in $OVERRIDES; do
    cmds="$cmds reg add 'HKCU\\Software\\Wine\\DllOverrides' /v $dll /t REG_SZ /d 'native,builtin' /f;"
done

if [ "${DRY_RUN:-0}" = "1" ]; then
    echo "DRY RUN, would set these to native,builtin:"
    for dll in $OVERRIDES; do echo "  $dll"; done
    exit 0
fi

# Beside a running client Proton must not log: it would replace the log file the client is writing.
QUIET=0
client_running && QUIET=1

winsteam_run_shell '
    S="$1"; PREFIX="$2"; TOOL="$3"; DLLS="$4"; RT="$5"; AID="$6"; QUIET="$7"
    export STEAM_COMPAT_CLIENT_INSTALL_PATH="$S" STEAM_COMPAT_DATA_PATH="$PREFIX"
    export PROTON_NATIVE_STEAM=1
    export SteamGameId="$AID" SteamAppId="$AID"
    [ "$QUIET" = 1 ] && export PROTON_LOG=0
    for dll in $DLLS; do
        "$RT/_v2-entry-point" --verb=runinprefix -- \
          "$TOOL/proton" runinprefix \
          reg.exe add "HKCU\\Software\\Wine\\DllOverrides" \
            /v "$dll" /t REG_SZ /d "native,builtin" /f \
          && echo "set $dll=native,builtin" || echo "FAILED $dll"
    done
' "$S" "$PREFIX" "$TOOL" "$OVERRIDES" "$(winsteam_runtime_dir)" "$WINSTEAM_APPID" "$QUIET" >>"$LOG" 2>&1

grep -cE '^set ' "$LOG" | sed 's/^/overrides set: /'
grep -E '^FAILED' "$LOG" && echo "(some overrides failed, see $LOG)" || true

echo "--- verifying against the on-disk registry ---"
for dll in $OVERRIDES; do
    v=$(grep -aoE "\"$dll\"=\"[^\"]*\"" "$PREFIX/pfx/user.reg" 2>/dev/null | head -1)
    printf '  %-11s %s\n' "$dll" "${v:-<not yet flushed to disk>}"
done
echo "NOTE: wineserver flushes user.reg lazily; values may only appear on disk"
echo "      after the prefix's wineserver exits. The in-memory registry is live."
