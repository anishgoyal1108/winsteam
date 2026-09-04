#!/bin/sh
# Install a hookable D7VK frontend with its matching D3D9 backend.

set -eu

MODE=${1:?usage: $0 MODE TOOL_DIR}
TARGET=${2:?usage: $0 MODE TOOL_DIR}
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
PAYLOAD="$ROOT/data/d7vk-steam-overlay"
PATCHER="$PAYLOAD/patch-proton.py"
PROTON="$TARGET/proton"
D7VK_DIR="$TARGET/files/lib/wine/d7vk/i386-windows"
DDRAW="$D7VK_DIR/ddraw.dll"
D3D9="$D7VK_DIR/d3d9.dll"
DDRAW_SHA=29211a49205aa9a40c58aaaa00b54450c760313472c029b20f5456f81f3c24fb
D3D9_SHA=5facd074dc65ddb597c9b2930910d8d445412db57f3db5270c3c05effb807957
MARKER='WinSteam: keep D7VK and its D3D9 backend from the same build'

[ "$MODE" = apply ] || [ "$MODE" = check ] || {
    echo "ERROR: unknown mode: $MODE" >&2
    exit 2
}

for file in "$PAYLOAD/ddraw.dll" "$PAYLOAD/d3d9.dll" "$PATCHER" "$PROTON"; do
    [ -f "$file" ] || { echo "ERROR: missing file: $file" >&2; exit 1; }
done
[ -d "$D7VK_DIR" ] || { echo "ERROR: missing D7VK directory: $D7VK_DIR" >&2; exit 1; }

payload_valid() {
    printf '%s  %s\n%s  %s\n' \
        "$DDRAW_SHA" "$PAYLOAD/ddraw.dll" \
        "$D3D9_SHA" "$PAYLOAD/d3d9.dll" \
        | sha256sum -c - >/dev/null
}

is_applied() {
    [ "$(sha256sum "$DDRAW" 2>/dev/null | awk '{print $1}')" = "$DDRAW_SHA" ] \
        && [ "$(sha256sum "$D3D9" 2>/dev/null | awk '{print $1}')" = "$D3D9_SHA" ] \
        && grep -qF "$MARKER" "$PROTON"
}

payload_valid || { echo "ERROR: D7VK overlay payload checksum failed" >&2; exit 1; }

if [ "$MODE" = check ]; then
    is_applied || { echo "    D7VK Steam overlay patch is missing" >&2; exit 1; }
    echo "    D7VK Steam overlay patch: OK"
    exit 0
fi

if is_applied; then
    echo "    already applied"
    exit 0
fi

[ -f "$PROTON.winsteam-d7vk-orig" ] || cp -p "$PROTON" "$PROTON.winsteam-d7vk-orig"
[ -f "$DDRAW.winsteam-overlay-orig" ] || cp -p "$DDRAW" "$DDRAW.winsteam-overlay-orig"

python3 "$PATCHER" "$PROTON"
for name in ddraw.dll d3d9.dll; do
    destination="$D7VK_DIR/$name"
    cp -p "$PAYLOAD/$name" "$destination.winsteam-new"
    chmod --reference="$DDRAW" "$destination.winsteam-new"
    mv -f "$destination.winsteam-new" "$destination"
done

if is_applied; then
    echo "    installed paired D7VK DirectDraw and D3D9 libraries"
else
    echo "ERROR: D7VK Steam overlay patch could not be verified" >&2
    exit 1
fi
