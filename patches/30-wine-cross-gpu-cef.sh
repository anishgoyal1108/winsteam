#!/bin/sh
# Optional payload: two Wine unix libraries that present the Steam client UI across GPUs.

set -eu

MODE=${1:?usage: $0 MODE TOOL_DIR}
TARGET=${2:?usage: $0 MODE TOOL_DIR}
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
# WINSTEAM_HOME first: with WINSTEAM_PATCH_DIR set, the parent of patches/ holds no python.
COMPAT="${WINSTEAM_HOME:-$(dirname -- "$ROOT")}/winsteam_compat.py"
[ -f "$COMPAT" ] || COMPAT="$(dirname -- "$ROOT")/winsteam_compat.py"
PAYLOAD="$ROOT/data/wine-cross-gpu-cef"
# The release the payload was built against, read here for the diagnostics.
BUILT_AGAINST=$(cat "$PAYLOAD/built-against" 2>/dev/null || true)
[ -n "$BUILT_AGAINST" ] || {
    echo "ERROR: $PAYLOAD/built-against is missing" >&2
    exit 1
}
WINE_LIB="$TARGET/files/lib/wine/x86_64-unix"
WIN32U="$WINE_LIB/win32u.so"
WAYLAND="$WINE_LIB/winewayland.so"

case "$MODE" in
    apply|check|active|usable) ;;
    *) echo "ERROR: unknown mode: $MODE" >&2
       exit 2 ;;
esac

is_applied() {
    cmp -s "$PAYLOAD/win32u.so" "$WIN32U" \
        && cmp -s "$PAYLOAD/winewayland.so" "$WAYLAND"
}

# Whether the installed libraries differ from the kept originals; asked once is_applied is false.
holds_another_payload() {
    [ -f "$WIN32U.winsteam-orig" ] && [ -f "$WAYLAND.winsteam-orig" ] || return 1
    cmp -s "$WIN32U.winsteam-orig" "$WIN32U" \
        && cmp -s "$WAYLAND.winsteam-orig" "$WAYLAND" && return 1
    return 0
}

# Put the build's own two libraries back, each by a rename, keeping the copies.
restore_own() {
    for _name in win32u.so winewayland.so; do
        cp -p "$WINE_LIB/$_name.winsteam-orig" "$WINE_LIB/$_name.winsteam-new" \
            || return 1
    done
    mv -f "$WIN32U.winsteam-new" "$WIN32U" \
        && mv -f "$WAYLAND.winsteam-new" "$WAYLAND"
}

# Marker of a build that presents the UI across GPUs itself; same bytes as in winsteam_compat.py.
NATIVE_MARKER='compositor main device PCI identity unavailable'
is_native() {
    [ -f "$WAYLAND" ] && grep -q -a -F -- "$NATIVE_MARKER" "$WAYLAND"
}

# Asked on every client start, so these only compare two files and search one library.
if [ "$MODE" = active ]; then
    is_applied && exit 0
    exit 1
fi
if [ "$MODE" = usable ]; then
    is_applied && exit 0
    is_native && exit 0
    exit 1
fi

# The payload replaces two libraries wholesale, so the build must match its ABI and its release.
actual_tag=$(awk '{print $2}' "$TARGET/version" 2>/dev/null || true)
[ -f "$COMPAT" ] || {
    echo "ERROR: winsteam_compat.py is missing, so this build cannot be" >&2
    echo "       checked against the payload; refusing to patch blind" >&2
    exit 1
}
fits=0
verdict=$("${WINSTEAM_PYTHON:-python3}" "$COMPAT" check "$TARGET" 2>&1) || fits=$?
case "$fits" in
    0) ;;
    1)
        # A different Wine ABI or release than the payload was built for: nothing is installed.
        if is_applied; then
            # The payload in a build it does not fit is always an error.
            echo "ERROR: the cross-GPU CEF payload is installed in a build it does not fit" >&2
            echo "       build   : ${actual_tag:-unknown}" >&2
            printf '       %s\n' "$verdict" >&2
            echo "       reinstall this Proton build" >&2
            exit 1
        fi
        if holds_another_payload; then
            # A payload from an earlier WinSteam, which this one cannot verify.
            if [ "$MODE" = check ]; then
                echo "    an earlier cross-GPU CEF payload is still installed in ${actual_tag:-this build}" >&2
                echo "      this WinSteam's payload was built for $BUILT_AGAINST and cannot verify it;" >&2
                echo "      applying the patches again puts the build's own libraries back" >&2
                exit 1
            fi
            restore_own || {
                rm -f "$WIN32U.winsteam-new" "$WAYLAND.winsteam-new"
                echo "ERROR: could not put the build's own Wine libraries back" >&2
                echo "       build   : ${actual_tag:-unknown}" >&2
                echo "       reinstall this Proton build" >&2
                exit 1
            }
            echo "    removed an earlier cross-GPU CEF payload from ${actual_tag:-this build}: its own win32u.so and winewayland.so are back"
        fi
        if is_native; then
            # This Wine already does what the payload adds.
            echo "    not installed: the cross-GPU CEF payload was not built for ${actual_tag:-this build}; the Steam UI can use GPU acceleration on a GPU the desktop is shown on"
            exit 0
        fi
        echo "    skipped: cross-GPU CEF payload does not fit ${actual_tag:-this build}; Steam UI will use software CEF"
        echo "      payload built against $BUILT_AGAINST; $verdict"
        exit 0 ;;
    *)
        echo "ERROR: this Wine build could not be measured against the payload" >&2
        echo "       build   : ${actual_tag:-unknown}" >&2
        echo "       payload : built against $BUILT_AGAINST" >&2
        printf '       %s\n' "$verdict" >&2
        exit 1 ;;
esac

for name in win32u.so winewayland.so; do
    [ -f "$PAYLOAD/$name" ] || { echo "ERROR: missing payload: $PAYLOAD/$name" >&2; exit 1; }
    [ -f "$WINE_LIB/$name" ] || { echo "ERROR: missing Wine library: $WINE_LIB/$name" >&2; exit 1; }
done

# A provenance without both checksums cannot be verified and is refused like a wrong checksum.
provenance_value() {
    sed -n "s/^$1=\\([0-9a-f]\\{64\\}\\)[[:space:]]*\$/\\1/p" \
        "$PAYLOAD/provenance" 2>/dev/null | head -1
}
verify_payload() {
    _win32u_sum=$(provenance_value WIN32U_SHA256)
    _wayland_sum=$(provenance_value WINEWAYLAND_SHA256)
    [ -n "$_win32u_sum" ] && [ -n "$_wayland_sum" ] || return 1
    (cd "$PAYLOAD" && printf '%s  %s\n' \
        "$_win32u_sum" win32u.so \
        "$_wayland_sum" winewayland.so \
        | sha256sum -c - >/dev/null)
}

verify_payload || { echo "ERROR: Wine patch payload checksum failed" >&2; exit 1; }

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
    echo "    installed the cross-GPU presentation libraries (built for $BUILT_AGAINST)"
else
    rm -f "$WIN32U.winsteam-new" "$WAYLAND.winsteam-new"
    cp -f "$WIN32U.winsteam-orig" "$WIN32U"
    cp -f "$WAYLAND.winsteam-orig" "$WAYLAND"
    echo "ERROR: Wine patch failed; restored original libraries" >&2
    exit 1
fi
