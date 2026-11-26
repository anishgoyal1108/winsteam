#!/bin/sh
# Give D7VK a Vulkan loader order the Steam overlay can use, and keep the
# prefix's d3d9.dll DXVK's.
#
# The overlay for D7VK titles composites in D7VK's Vulkan present path via
# Steam's implicit layer, inserted by the real Khronos loader that
# winsteam_renderer.py stages as vulkan-1.dll next to the game executable.
# Stock D7VK loads winevulkan.dll before vulkan-1.dll, which bypasses the
# staged loader -- and the loader cannot be staged as winevulkan.dll instead,
# because wined3d loads that name in the same process and deadlocks on a
# foreign loader. So the payload is a stock-source D7VK ddraw.dll rebuilt
# with only the probe order swapped (source/d7vk-vulkan-loader-order.patch)
# plus debug-level present-site counters (source/d7vk-present-log.patch) that
# let a run's D7VK log answer how many legacy presents a title produced.
#
# This module also retires its predecessor, which shipped a shared-backend
# ddraw.dll plus a separate D7VK d3d9.dll and patched proton to install that
# d3d9.dll as the prefix's -- silently changing the D3D9 ABI for every other
# title. Any trace of that payload is removed on apply and refused on check.

set -eu

MODE=${1:?usage: $0 MODE TOOL_DIR}
TARGET=${2:?usage: $0 MODE TOOL_DIR}
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
PAYLOAD="$ROOT/data/d7vk-steam-overlay/ddraw.dll"
PROTON="$TARGET/proton"
D7VK_DIR="$TARGET/files/lib/wine/d7vk/i386-windows"
DDRAW="$D7VK_DIR/ddraw.dll"
DXVK_D3D9="$TARGET/files/lib/wine/dxvk/i386-windows/d3d9.dll"
DDRAW_BACKUP="$DDRAW.winsteam-overlay-orig"
# The payload's identity lives with the payload, not here: provenance records
# the D7VK commit it was built from and the sha256 of the shipped bytes.
PROVENANCE="$ROOT/data/d7vk-steam-overlay/provenance"
[ -f "$PROVENANCE" ] || { echo "ERROR: missing payload provenance: $PROVENANCE" >&2; exit 1; }
. "$PROVENANCE"
[ -n "${PAYLOAD_SHA256:-}" ] && [ -n "${D7VK_BASE_COMMIT:-}" ] || {
    echo "ERROR: provenance names no payload sha or D7VK commit: $PROVENANCE" >&2
    exit 1
}
DDRAW_SHA=$PAYLOAD_SHA256
# Artifacts of the retired predecessor, kept only to recognise and remove.
OLD_MARKER='WinSteam: keep D7VK and its D3D9 backend from the same build'
OLD_DDRAW_SHA=29211a49205aa9a40c58aaaa00b54450c760313472c029b20f5456f81f3c24fb
OLD_PROTON_BACKUP="$PROTON.winsteam-d7vk-orig"

[ "$MODE" = apply ] || [ "$MODE" = check ] || {
    echo "ERROR: unknown mode: $MODE" >&2
    exit 2
}

# What the seam requires of the tool itself. A build that fails here cannot
# run D7VK titles at all, so refuse loudly rather than reporting success.
[ -f "$PAYLOAD" ] || { echo "ERROR: missing payload: $PAYLOAD" >&2; exit 1; }
[ -f "$PROTON" ] || { echo "ERROR: missing proton script: $PROTON" >&2; exit 1; }
[ -f "$DDRAW" ] || { echo "ERROR: missing D7VK DirectDraw DLL: $DDRAW" >&2; exit 1; }
[ -f "$DXVK_D3D9" ] || { echo "ERROR: missing DXVK D3D9 DLL: $DXVK_D3D9" >&2; exit 1; }
grep -q d7vkddraw "$PROTON" || {
    echo "ERROR: this proton has no PROTON_D7VK_DDRAW support" >&2
    exit 1
}

# The payload only fits the D7VK it was built from. This must hold in both
# modes: a payload installed by an earlier, unguarded apply still has the
# right hash, so the hash comparison alone would report OK on a build whose
# D3D9 backend the payload has never met.
D7VK_VERSION_FILE="$TARGET/files/lib/wine/d7vk/version"
tool_tag=$(awk '{print $2}' "$TARGET/version" 2>/dev/null || true)
tool_d7vk=$(awk '{print $1; exit}' "$D7VK_VERSION_FILE" 2>/dev/null || true)
[ -n "$tool_d7vk" ] || {
    echo "ERROR: cannot read the build's D7VK commit: $D7VK_VERSION_FILE" >&2
    echo "       refusing to touch a build whose D7VK cannot be identified" >&2
    exit 1
}
if [ "$tool_d7vk" != "$D7VK_BASE_COMMIT" ]; then
    echo "ERROR: this build's D7VK is not the one the payload was built from" >&2
    echo "       build   : D7VK $tool_d7vk (${tool_tag:-unknown tag})" >&2
    echo "       payload : D7VK $D7VK_BASE_COMMIT (${D7VK_DESCRIBE:-undescribed})" >&2
    echo "       a stale ddraw.dll over a newer D3D9 backend fails silently;" >&2
    echo "       rebuild the payload (see data/d7vk-steam-overlay/provenance)" >&2
    exit 1
fi

sha() { sha256sum "$1" 2>/dev/null | awk '{print $1}'; }

payload_valid() {
    [ "$(sha "$PAYLOAD")" = "$DDRAW_SHA" ]
}

old_payload_gone() {
    ok=0
    if grep -qF "$OLD_MARKER" "$PROTON"; then
        echo "    proton still installs a D7VK d3d9.dll into the prefix" >&2
        ok=1
    fi
    if [ -f "$D7VK_DIR/d3d9.dll" ]; then
        echo "    retired D7VK d3d9.dll backend still present: $D7VK_DIR/d3d9.dll" >&2
        ok=1
    fi
    if [ -f "$OLD_PROTON_BACKUP" ]; then
        echo "    retired proton backup still present" >&2
        ok=1
    fi
    return $ok
}

is_applied() {
    [ "$(sha "$DDRAW")" = "$DDRAW_SHA" ] && old_payload_gone 2>/dev/null
}

payload_valid || { echo "ERROR: D7VK overlay payload checksum failed" >&2; exit 1; }

if [ "$MODE" = check ]; then
    status=0
    pstatus=0
    old_payload_gone || status=1
    if [ "$(sha "$DDRAW")" != "$DDRAW_SHA" ]; then
        echo "    D7VK ddraw.dll is not the loader-order build" >&2
        status=1
    fi
    # The tool can be right while the prefix is wrong: proton copies these
    # DLLs into the prefix at session start, so a prefix initialised by a
    # different build keeps its files. syswow64/d3d9.dll must be this
    # build's DXVK -- the payload's one hard ABI requirement -- and a stale
    # ddraw.dll is named outright, because D7VK's own message for that state
    # ("d3d9.dll might not be DXVK!") points at the wrong file.
    PREFIX=${WINSTEAM_PREFIX:-${XDG_STATE_HOME:-$HOME/.local/state}/winsteam/prefix-${WINSTEAM_APPID:-9999998}/pfx}
    SYSWOW64="$PREFIX/drive_c/windows/syswow64"
    if [ "${WINSTEAM_CHECK_TOOL_ONLY:-0}" = 1 ]; then
        # Asked about the build alone (reapply-wineland-patches.sh
        # --tool-only): the launch gate must not refuse over prefix files
        # that the launch itself is what refreshes.
        :
    elif [ ! -d "$SYSWOW64" ]; then
        echo "    note: no WinSteam prefix yet; prefix-side checks skipped"
    else
        prefix_d3d9=$(sha "$SYSWOW64/d3d9.dll")
        if [ "$prefix_d3d9" != "$(sha "$DXVK_D3D9")" ]; then
            echo "    prefix d3d9.dll is not this build's DXVK d3d9.dll" >&2
            echo "      prefix : ${prefix_d3d9:-missing} ($SYSWOW64/d3d9.dll)" >&2
            echo "      tool   : $(sha "$DXVK_D3D9")" >&2
            echo "      the prefix was last initialised by a different build;" >&2
            echo "      launch once with this tool, or remove the prefix" >&2
            pstatus=1
        fi
        prefix_ddraw=$(sha "$SYSWOW64/ddraw.dll")
        if [ "$prefix_ddraw" = "$OLD_DDRAW_SHA" ]; then
            echo "    the retired shared-backend ddraw.dll is still in the prefix: $SYSWOW64/ddraw.dll" >&2
            pstatus=1
        elif [ -n "$prefix_ddraw" ] && [ "$prefix_ddraw" != "$DDRAW_SHA" ]; then
            echo "    note: prefix ddraw.dll is not the loader-order build; a D7VK"
            echo "    note: session refreshes it. If D7VK then says \"d3d9.dll might"
            echo "    note: not be DXVK!\", the file to suspect is ddraw.dll"
        fi
    fi
    if [ "$status" != 0 ] || [ "$pstatus" != 0 ]; then
        [ "$status" = 0 ] || echo "    D7VK Steam overlay patch is missing" >&2
        [ "$pstatus" = 0 ] || echo "    D7VK Steam overlay prefix state is wrong for this build" >&2
        exit 1
    fi
    echo "    D7VK Steam overlay patch: OK"
    exit 0
fi

if is_applied; then
    echo "    already applied"
    exit 0
fi

# Remove the predecessor's inserted d3d9 copy from proton surgically rather
# than from a backup: the backup predates any later change to proton by
# another module, and this way apply still works when the backup is gone.
if grep -qF "$OLD_MARKER" "$PROTON"; then
    python3 - "$PROTON" "$OLD_MARKER" <<'EOF'
import ast, os, sys
from pathlib import Path

path, marker = Path(sys.argv[1]), sys.argv[2]
lines = path.read_text().splitlines(keepends=True)
kept, i = [], 0
while i < len(lines):
    if marker in lines[i]:
        # The insertion is the marker plus a two-line try_copy of d3d9.dll.
        block = "".join(lines[i + 1:i + 3])
        if "d3d9.dll" not in block or "try_copy" not in block:
            raise SystemExit("unexpected shape after the proton marker line")
        i += 3
        continue
    kept.append(lines[i])
    i += 1
source = "".join(kept)
ast.parse(source)
temporary = path.with_name(path.name + ".winsteam-new")
temporary.write_text(source)
os.chmod(temporary, path.stat().st_mode)
os.replace(temporary, path)
EOF
    echo "    removed the retired D7VK d3d9.dll prefix copy from proton"
fi
if [ -f "$D7VK_DIR/d3d9.dll" ]; then
    rm -f "$D7VK_DIR/d3d9.dll"
    echo "    removed the retired D7VK d3d9.dll backend"
fi
rm -f "$OLD_PROTON_BACKUP"

# Install the loader-order ddraw.dll, keeping the build's own as the backup.
# A backup matching the retired fork is useless for restore, and so is one
# carried over from another build when the installed file is stock: every
# build ships different stock bytes, so a stock file that differs from the
# backup is fresher than it. Refresh from the file on disk in both cases.
current=$(sha "$DDRAW")
if [ ! -f "$DDRAW_BACKUP" ] || [ "$(sha "$DDRAW_BACKUP")" = "$OLD_DDRAW_SHA" ] \
   || { [ "$current" != "$DDRAW_SHA" ] && [ "$current" != "$OLD_DDRAW_SHA" ] \
        && [ "$current" != "$(sha "$DDRAW_BACKUP")" ]; }; then
    if [ "$current" = "$OLD_DDRAW_SHA" ] || [ "$current" = "$DDRAW_SHA" ]; then
        echo "ERROR: no stock ddraw.dll to back up; reinstall the tool" >&2
        exit 1
    fi
    cp -p "$DDRAW" "$DDRAW_BACKUP"
fi
# The installed DLL is read-only, so replace it rather than write it.
cp -p "$PAYLOAD" "$DDRAW.winsteam-new"
chmod --reference="$DDRAW" "$DDRAW.winsteam-new" 2>/dev/null || true
mv -f "$DDRAW.winsteam-new" "$DDRAW"

if is_applied; then
    echo "    installed the D7VK loader-order DirectDraw library"
else
    echo "ERROR: D7VK Steam overlay patch could not be verified" >&2
    exit 1
fi
