#!/bin/sh
# Make every shipped 64-bit DXVK dxgi.dll hookable by the Steam overlay.

set -eu

MODE=${1:?usage: $0 MODE TOOL_DIR}
TARGET=${2:?usage: $0 MODE TOOL_DIR}
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
HELPER="$ROOT/data/steam-overlay-hookfix.py"

[ -f "$HELPER" ] || { echo "ERROR: missing helper: $HELPER" >&2; exit 1; }
[ "$MODE" = apply ] || [ "$MODE" = check ] || {
    echo "ERROR: unknown mode: $MODE" >&2
    exit 2
}

found=0
for dll in "$TARGET"/files/lib/wine/dxvk*/x86_64-windows/dxgi.dll; do
    [ -f "$dll" ] || continue
    found=1
    if [ "$MODE" = apply ]; then
        if ! report=$(python3 "$HELPER" "$dll"); then
            printf '%s\n' "$report" | sed 's/^/    /' >&2
            echo "    WARNING: unsupported DXVK prologue in $dll" >&2
            continue
        fi
        printf '%s\n' "$report" | sed 's/^/    /'
    fi
    report=$(python3 "$HELPER" --check "$dll") || {
        printf '%s\n' "$report" | sed 's/^/    /' >&2
        echo "    WARNING: could not verify DXVK hookfix in $dll" >&2
        continue
    }
    if [ "$MODE" = check ]; then
        printf '%s\n' "$report" | sed 's/^/    /'
    fi
    printf '%s\n' "$report" | grep -q 'to patch: 0' || {
        echo "    WARNING: DXVK hookfix is not applicable to $dll" >&2
        continue
    }
done

[ "$found" = 1 ] || {
    echo "ERROR: no DXVK dxgi.dll found under $TARGET" >&2
    exit 1
}
