#!/bin/sh
# Install the Wine side of wine-wineland PR 2 for external-host CEF surfaces.

set -eu

MODE=${1:?usage: $0 MODE TOOL_DIR}
TARGET=${2:?usage: $0 MODE TOOL_DIR}
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
PAYLOAD="$ROOT/data/wine-cross-gpu-cef"
# The one build the prebuilt payload matches, shared with setup and the
# wizard so all three agree on what "supported" means.
SUPPORTED_TAG=$(cat "$ROOT/../supported-tag" 2>/dev/null || true)
[ -n "$SUPPORTED_TAG" ] || { echo "ERROR: patches/supported-tag is missing" >&2; exit 1; }
WINE_LIB="$TARGET/files/lib/wine/x86_64-unix"
WIN32U="$WINE_LIB/win32u.so"
WAYLAND="$WINE_LIB/winewayland.so"

[ "$MODE" = apply ] || [ "$MODE" = check ] || {
    echo "ERROR: unknown mode: $MODE" >&2
    exit 2
}

actual_tag=$(awk '{print $2}' "$TARGET/version" 2>/dev/null || true)
[ "$actual_tag" = "$SUPPORTED_TAG" ] || {
    echo "ERROR: Wine patch supports $SUPPORTED_TAG, not ${actual_tag:-an unknown build}" >&2
    echo "       rebuild the payload against the new release before applying it" >&2
    exit 1
}

for name in win32u.so winewayland.so; do
    [ -f "$PAYLOAD/$name" ] || { echo "ERROR: missing payload: $PAYLOAD/$name" >&2; exit 1; }
    [ -f "$WINE_LIB/$name" ] || { echo "ERROR: missing Wine library: $WINE_LIB/$name" >&2; exit 1; }
done

verify_payload() {
    (cd "$PAYLOAD" && printf '%s  %s\n' \
        '241e15f2bdfb7532ac2d2ca7be8461d635c84016a61a2876a19bcd2b9985a76c' win32u.so \
        'c969d523f45a7146ce05fc03d5019902dd232dacf7453cc7068d369cf8443c01' winewayland.so \
        | sha256sum -c - >/dev/null)
}

verify_payload || { echo "ERROR: Wine patch payload checksum failed" >&2; exit 1; }

is_applied() {
    cmp -s "$PAYLOAD/win32u.so" "$WIN32U" \
        && cmp -s "$PAYLOAD/winewayland.so" "$WAYLAND"
}

if [ "$MODE" = check ]; then
    is_applied || { echo "    Wine cross-GPU CEF patch is missing" >&2; exit 1; }
    echo "    Wine cross-GPU CEF patch: OK"
    exit 0
fi

if is_applied; then
    echo "    already applied"
    exit 0
fi

for name in win32u.so winewayland.so; do
    destination="$WINE_LIB/$name"
    [ -f "$destination.winsteam-orig" ] || cp -p "$destination" "$destination.winsteam-orig"
    cp -p "$PAYLOAD/$name" "$destination.winsteam-new"
    chmod --reference="$destination" "$destination.winsteam-new"
done

if mv -f "$WIN32U.winsteam-new" "$WIN32U" \
   && mv -f "$WAYLAND.winsteam-new" "$WAYLAND" \
   && is_applied; then
    echo "    installed Wine libraries built from wine-wineland PR 2"
else
    rm -f "$WIN32U.winsteam-new" "$WAYLAND.winsteam-new"
    cp -f "$WIN32U.winsteam-orig" "$WIN32U"
    cp -f "$WAYLAND.winsteam-orig" "$WAYLAND"
    echo "ERROR: Wine patch failed; restored original libraries" >&2
    exit 1
fi
