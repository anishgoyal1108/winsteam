#!/bin/sh
# install-prefix-graphics.sh: make DXVK / vkd3d-proton / NVAPI authoritative in
# the Windows Steam prefix.
#
# FINDING (2026-08-08): the DLLs were ALREADY present. wineboot seeded this
# prefix from wineland's share/default_pfx, which ships them pre-installed.
# verified byte-identical to the dist copies:
#   d3d9 d3d10core d3d11 dxgi  -> dxvk
#   d3d12 d3d12core            -> vkd3d-proton
#   nvapi64 nvofapi64          -> nvapi
# So the prefix was never going to render everything through wined3d/OpenGL.
#
# What WAS genuinely missing: DllOverrides. Proton normally passes
# WINEDLLOVERRIDES in the environment at launch, but games started by Windows
# Steam never go through the proton script, so nothing declares these DLLs
# native. Absent an explicit override the load order is wine's default rather
# than a guarantee: not something to leave to chance for every DX9/11/12 title.
#
# Applied via reg.exe, NOT by editing user.reg: a running wineserver owns the
# registry in memory and would overwrite a direct file edit when it flushes.
#
#   DRY_RUN=1  print what would be set, change nothing

set -u

. "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"
PREFIX="$WINSTEAM_PREFIX_ROOT"
# Whichever build is configured, wherever it is installed: WINSTEAM_COMPAT_DIR
# need not be under the Steam root.
TOOL="$WINSTEAM_TOOL_DIR"
S="$WINSTEAM_STEAM_ROOT"
mkdir -p "$WINSTEAM_LOG_DIR"
LOG="$WINSTEAM_LOG_DIR/install-prefix-graphics.log"

# native,builtin, prefer the PE in system32 (DXVK/vkd3d/nvapi), but fall back to
# wine's builtin rather than hard-failing if a DLL is ever absent.
#
# atiadlxx stays disabled (already set in the prefix): AMD's ADL library confuses
# NVAPI-based frame-generation paths on a mixed AMD+NVIDIA box.
OVERRIDES="d3d9 d3d10core d3d11 dxgi d3d12 d3d12core nvapi nvapi64 nvofapi64"

: >"$LOG"
echo "prefix: $PREFIX"

# Build one reg.exe invocation per key. reg.exe is cheap, but each call spins a
# wine process, so batch them into a single shell inside the container.
cmds=""
for dll in $OVERRIDES; do
    cmds="$cmds reg add 'HKCU\\Software\\Wine\\DllOverrides' /v $dll /t REG_SZ /d 'native,builtin' /f;"
done

if [ "${DRY_RUN:-0}" = "1" ]; then
    echo "DRY RUN, would set these to native,builtin:"
    for dll in $OVERRIDES; do echo "  $dll"; done
    exit 0
fi

winsteam_run_shell '
    S="$1"; PREFIX="$2"; TOOL="$3"; DLLS="$4"; RT="$5"; AID="$6"
    export STEAM_COMPAT_CLIENT_INSTALL_PATH="$S" STEAM_COMPAT_DATA_PATH="$PREFIX"
    export PROTON_NATIVE_STEAM=1
    export SteamGameId="$AID" SteamAppId="$AID"
    for dll in $DLLS; do
        "$RT/_v2-entry-point" --verb=runinprefix -- \
          "$TOOL/proton" runinprefix \
          reg.exe add "HKCU\\Software\\Wine\\DllOverrides" \
            /v "$dll" /t REG_SZ /d "native,builtin" /f \
          && echo "set $dll=native,builtin" || echo "FAILED $dll"
    done
' "$S" "$PREFIX" "$TOOL" "$OVERRIDES" "$(winsteam_runtime_dir)" "$WINSTEAM_APPID" >>"$LOG" 2>&1

grep -cE '^set ' "$LOG" | sed 's/^/overrides set: /'
grep -E '^FAILED' "$LOG" && echo "(some overrides failed, see $LOG)" || true

echo "--- verifying against the on-disk registry ---"
for dll in $OVERRIDES; do
    v=$(grep -aoE "\"$dll\"=\"[^\"]*\"" "$PREFIX/pfx/user.reg" 2>/dev/null | head -1)
    printf '  %-11s %s\n' "$dll" "${v:-<not yet flushed to disk>}"
done
echo "NOTE: wineserver flushes user.reg lazily; values may only appear on disk"
echo "      after the prefix's wineserver exits. The in-memory registry is live."
