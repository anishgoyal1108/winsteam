#!/bin/sh
# Install the Wine side of wine-wineland PR 2 for external-host CEF surfaces.

set -eu

MODE=${1:?usage: $0 MODE TOOL_DIR}
TARGET=${2:?usage: $0 MODE TOOL_DIR}
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
# The fingerprint reader lives one level up, beside the other entry points.
# WINSTEAM_HOME first because patches/ can be pointed elsewhere with
# WINSTEAM_PATCH_DIR, in which case its parent holds no python at all.
COMPAT="${WINSTEAM_HOME:-$(dirname -- "$ROOT")}/winsteam_compat.py"
[ -f "$COMPAT" ] || COMPAT="$(dirname -- "$ROOT")/winsteam_compat.py"
PAYLOAD="$ROOT/data/wine-cross-gpu-cef"
# The build the prebuilt payload was built against. Named in diagnostics, and
# what setup and the wizard offer by default -- but no longer what decides
# whether a release may be patched. See the fingerprint check below.
SUPPORTED_TAG=$(cat "$ROOT/supported-tag" 2>/dev/null || true)
[ -n "$SUPPORTED_TAG" ] || { echo "ERROR: patches/supported-tag is missing" >&2; exit 1; }
WINE_LIB="$TARGET/files/lib/wine/x86_64-unix"
WIN32U="$WINE_LIB/win32u.so"
WAYLAND="$WINE_LIB/winewayland.so"

[ "$MODE" = apply ] || [ "$MODE" = check ] || {
    echo "ERROR: unknown mode: $MODE" >&2
    exit 2
}

# Whether the payload fits is decided by measuring the release, not by its
# name. The payload replaces two Wine unix libraries wholesale, so what has to
# match is the ABI they cross into the rest of the tree -- win32u.dll's syscall
# numbering, win32u.so's exports, what the untouched drivers demand of it, and
# ntdll.so's exports. Releases that differ only in ways the payload never
# touches now install; the ones that would corrupt memory still do not.
#
# A tag comparison rejected every sibling build of the one it was built on,
# which made first-time setup fail on any other release with nothing the user
# could do about it.
actual_tag=$(awk '{print $2}' "$TARGET/version" 2>/dev/null || true)
# No reader, no verdict, no patch. Swapping the libraries in on the assumption
# that a build is fine is the one outcome worse than refusing a good one.
[ -f "$COMPAT" ] || {
    echo "ERROR: winsteam_compat.py is missing, so this build cannot be" >&2
    echo "       checked against the payload; refusing to patch blind" >&2
    exit 1
}
if ! verdict=$(python3 "$COMPAT" check "$TARGET" 2>&1); then
    echo "ERROR: this Wine build is not one the bundled payload fits" >&2
    echo "       build   : ${actual_tag:-unknown}" >&2
    echo "       payload : built against $SUPPORTED_TAG" >&2
    printf '       %s\n' "$verdict" >&2
    echo "       rebuild the payload against this release before applying it" >&2
    exit 1
fi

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
