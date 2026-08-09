#!/bin/sh
# reapply-wineland-patches.sh: re-apply the PROTON_NATIVE_STEAM patches to a
# proton-cachyos-wineland build.
#
# WHY THIS EXISTS: the three patches that make Windows Steam work live only in a
# hand-edited copy of the `proton` script. Every new wineland release ships the
# stock script, and the stock script destroys the Windows Steam install on the
# first launch (see PATCH 1). Run this against any freshly installed build
# BEFORE launching Windows Steam with it.
#
# Usage:
#   ./reapply-wineland-patches.sh                       # patch wineland-local
#   ./reapply-wineland-patches.sh <compat-tool-dir>     # patch a specific build
#
# Verified: the patch applies cleanly to pristine
# proton-cachyos-wineland-11.0-20260713.beta9.1 (its `proton` is byte-identical
# to the one this patch was authored against).

set -eu

# Paths come from winsteam-env.sh so this works on any machine and for any
# user; pass a directory to patch a specific build instead of the default one.
. "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"
PATCH="${WINSTEAM_PROTON_PATCH:-$WINSTEAM_HOME/wineland-local-proton.patch}"
TARGET="${1:-$WINSTEAM_TOOL_DIR}"
P="$TARGET/proton"

[ -f "$PATCH" ] || { echo "ERROR: patch not found: $PATCH" >&2; exit 1; }
[ -f "$P" ]     || { echo "ERROR: no proton script at: $P" >&2; exit 1; }

# --- DXVK Steam-overlay hookfix ------------------------------------------
# The overlay's inline-hook engine length-decodes a prologue to build its
# trampoline and only knows MSVC instruction forms. DXVK is Clang-built, and
# DxgiFactory::CreateSwapChainForHwnd starts `push rbp; mov rbp,rsp;
# mov rax,[rbp+0x40]` -- the engine dies on that last instruction with 4 of the
# 5 bytes it needs, silently skips the hook, and no swapchain is ever wrapped,
# so the overlay never renders for ANY D3D10/11/12 title.
#
# This is independent of the three proton-script patches and must run for every
# new build, so it happens BEFORE the idempotency check below (which exits 0
# early when the proton script is already patched). The fixer is itself
# idempotent and writes a .orig beside each file.
HOOKFIX="${WINSTEAM_HOOKFIX:-$WINSTEAM_HOME/steam-overlay-hookfix.py}"
if [ -f "$HOOKFIX" ]; then
    found=0
    for d in "$TARGET"/files/lib/wine/dxvk*/x86_64-windows/dxgi.dll; do
        [ -f "$d" ] || continue
        found=1
        python3 "$HOOKFIX" "$d" 2>&1 | sed 's/^/  [dxgi] /' \
            || echo "  [dxgi] WARNING: hookfix failed for $d, overlay may not render" >&2
    done
    [ "$found" = 1 ] || echo "  [dxgi] no DXVK dxgi.dll found under $TARGET" >&2
else
    echo "WARNING: $HOOKFIX is missing: the Steam overlay will not render for" >&2
    echo "         DXVK/vkd3d titles on this build." >&2
fi

# Idempotency marker. Do NOT test for PROTON_NATIVE_STEAM itself, upstream
# beta9.1 already ships one use of it (the builtin-steam-wrapper guard around
# line 1648), so that string matches a pristine script and would make this
# script silently refuse to patch anything. This log line exists only in the
# patched version.
if grep -q 'bypassing builtin steam.exe stub' "$P"; then
    echo "already patched: $P"
    exit 0
fi

# Keep the pristine script. It is the base every future diff is taken against,
# so never overwrite an existing .orig with an already-patched file.
[ -f "$P.orig" ] || cp -p "$P" "$P.orig"

if patch -p0 -F3 "$P" < "$PATCH"; then
    echo
    echo "patched OK: $P"
    python3 -c "import ast,sys; ast.parse(open(sys.argv[1]).read())" "$P" \
        && echo "python syntax: OK"
    grep -c 'PROTON_NATIVE_STEAM' "$P" | sed 's/^/PROTON_NATIVE_STEAM sites: /'
else
    echo "PATCH FAILED, restoring pristine script" >&2
    cp -f "$P.orig" "$P"
    echo "The upstream script has drifted, so the stored patch no longer" >&2
    echo "applies. Re-apply the changes to the new script by hand, then" >&2
    echo "regenerate the patch with:" >&2
    echo "  diff -u '$P.orig' '$P' > $PATCH" >&2
    exit 1
fi
