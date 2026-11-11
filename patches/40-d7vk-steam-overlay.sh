#!/bin/sh
# Keep the D7VK overlay seam sound: stock D7VK, stock proton, and no
# D7VK-built d3d9.dll anywhere in the tool.
#
# The overlay for D7VK titles composites in D7VK's Vulkan present path via
# Steam's implicit layer (staged per game by winsteam_renderer.py), so the
# tool needs no forked binaries at all. This module's job is the opposite of
# its predecessor's: it removes the retired fork payload (a shared-backend
# ddraw.dll importing a D7VK-built d3d9.dll that Proton was patched to install
# as the prefix's d3d9.dll) wherever an older WinSteam left it, and verifies
# the tool still has what the seam does need.

set -eu

MODE=${1:?usage: $0 MODE TOOL_DIR}
TARGET=${2:?usage: $0 MODE TOOL_DIR}
PROTON="$TARGET/proton"
D7VK_DIR="$TARGET/files/lib/wine/d7vk/i386-windows"
DDRAW="$D7VK_DIR/ddraw.dll"
DXVK_D3D9="$TARGET/files/lib/wine/dxvk/i386-windows/d3d9.dll"
PROTON_BACKUP="$PROTON.winsteam-d7vk-orig"
DDRAW_BACKUP="$DDRAW.winsteam-overlay-orig"
OLD_MARKER='WinSteam: keep D7VK and its D3D9 backend from the same build'
# Checksum of the retired fork ddraw.dll, kept only to recognise it.
OLD_DDRAW_SHA=29211a49205aa9a40c58aaaa00b54450c760313472c029b20f5456f81f3c24fb

[ "$MODE" = apply ] || [ "$MODE" = check ] || {
    echo "ERROR: unknown mode: $MODE" >&2
    exit 2
}

# What the seam requires of the tool itself. A build that fails here cannot
# run D7VK titles at all, so refuse loudly rather than reporting success.
[ -f "$PROTON" ] || { echo "ERROR: missing proton script: $PROTON" >&2; exit 1; }
[ -f "$DDRAW" ] || { echo "ERROR: missing D7VK DirectDraw DLL: $DDRAW" >&2; exit 1; }
[ -f "$DXVK_D3D9" ] || { echo "ERROR: missing DXVK D3D9 DLL: $DXVK_D3D9" >&2; exit 1; }
grep -q d7vkddraw "$PROTON" || {
    echo "ERROR: this proton has no PROTON_D7VK_DDRAW support" >&2
    exit 1
}

sha() { sha256sum "$1" 2>/dev/null | awk '{print $1}'; }

# Every trace the retired patch could have left, checked one by one so check
# mode can name exactly what is wrong.
converged() {
    ok=0
    if grep -qF "$OLD_MARKER" "$PROTON"; then
        echo "    proton still installs a D7VK d3d9.dll into the prefix" >&2
        ok=1
    fi
    if [ -f "$D7VK_DIR/d3d9.dll" ]; then
        echo "    retired D7VK d3d9.dll backend still present: $D7VK_DIR/d3d9.dll" >&2
        ok=1
    fi
    if [ "$(sha "$DDRAW")" = "$OLD_DDRAW_SHA" ]; then
        echo "    ddraw.dll is still the retired shared-backend fork" >&2
        ok=1
    fi
    if [ -f "$PROTON_BACKUP" ] || [ -f "$DDRAW_BACKUP" ]; then
        echo "    old-patch backup files still present" >&2
        ok=1
    fi
    return $ok
}

if [ "$MODE" = check ]; then
    converged || { echo "    D7VK Vulkan overlay seam is not converged" >&2; exit 1; }
    echo "    D7VK Vulkan overlay seam: OK"
    exit 0
fi

if converged 2>/dev/null; then
    echo "    already applied"
    exit 0
fi

# Remove the inserted d3d9 copy from proton surgically rather than from the
# backup: the backup predates any later change to proton by another module,
# and this way apply still works when the backup is gone.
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
    echo "    removed the D7VK d3d9.dll prefix copy from proton"
fi

if [ "$(sha "$DDRAW")" = "$OLD_DDRAW_SHA" ]; then
    if [ -f "$DDRAW_BACKUP" ] && [ "$(sha "$DDRAW_BACKUP")" != "$OLD_DDRAW_SHA" ]; then
        # The installed DLL is read-only, so replace it rather than write it.
        cp -p "$DDRAW_BACKUP" "$DDRAW.winsteam-new"
        mv -f "$DDRAW.winsteam-new" "$DDRAW"
        echo "    restored the stock D7VK ddraw.dll"
    else
        echo "ERROR: ddraw.dll is the retired fork and no stock backup exists;" >&2
        echo "ERROR: reinstall the compatibility tool" >&2
        exit 1
    fi
fi

if [ -f "$D7VK_DIR/d3d9.dll" ]; then
    rm -f "$D7VK_DIR/d3d9.dll"
    echo "    removed the retired D7VK d3d9.dll backend"
fi
rm -f "$PROTON_BACKUP" "$DDRAW_BACKUP"

if converged; then
    echo "    D7VK Vulkan overlay seam converged"
else
    echo "ERROR: the retired D7VK overlay payload could not be fully removed" >&2
    exit 1
fi
