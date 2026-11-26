#!/bin/sh
# Install the Wine side of wine-wineland PR 2 for external-host CEF surfaces.
#
# OPTIONAL. The payload lets the Steam client's own UI (CEF) render on a GPU
# that is not the one driving the display. WinSteam runs without it -- the
# client UI then renders in software -- so a build the payload does not fit is
# skipped, not refused. Builds from wineland-11.0-20261124 on do not need it:
# their own winewayland identifies the compositor GPU, and the client UI was
# measured to render on another GPU with nothing replaced.
#
#   apply   fits: install the payload.   does not fit: say so, exit 0
#           ("not needed" on a build that does without it, else "skipped").
#   check   fits: the payload must be installed, else exit 1.
#           does not fit: nothing to verify, exit 0.
#   active  exit 0 only when the payload is installed in this build; it
#           prints nothing on success.
#   usable  exit 0 when GPU acceleration can take effect in this build: the
#           payload is installed, or the build does not need it. This is the
#           question winsteam-cef.sh asks on every client start; it prints
#           nothing.
#
# What never changes: a payload is never installed into a build it was not
# measured to fit, and a build that cannot be measured at all is an error.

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
# The build the prebuilt payload was built against. Named in diagnostics only;
# what decides whether a release gets the payload is the fingerprint below.
# Not patches/supported-tag: that names the build WinSteam as a whole is
# verified on, which stopped being this one when the payload became optional.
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

# Whether this build presents the client UI from any GPU by itself. The string
# is from upstream wine-salkim 915c504286 ("winewayland.drv: Identify the
# compositor GPU"); winsteam_compat.py has the measurement behind it and
# spells the same bytes as NATIVE_CROSS_GPU_MARKER.
NATIVE_MARKER='compositor main device PCI identity unavailable'
is_native() {
    [ -f "$WAYLAND" ] && grep -q -a -F -- "$NATIVE_MARKER" "$WAYLAND"
}

# Asked on every client start, so these answer from two file comparisons and
# one search of a single library, and never measure anything.
if [ "$MODE" = active ]; then
    is_applied && exit 0
    exit 1
fi
if [ "$MODE" = usable ]; then
    is_applied && exit 0
    is_native && exit 0
    exit 1
fi

# Whether the payload fits is decided by measuring the release, not by its
# name. The payload replaces two Wine unix libraries wholesale, so what has to
# match is the ABI they cross into the rest of the tree -- win32u.dll's syscall
# numbering, win32u.so's exports, what the untouched drivers demand of it, and
# ntdll.so's exports. Releases that differ only in ways the payload never
# touches install; the ones that would corrupt memory do not.
actual_tag=$(awk '{print $2}' "$TARGET/version" 2>/dev/null || true)
# No reader, no verdict, no patch. Swapping the libraries in on the assumption
# that a build is fine is the one outcome worse than refusing a good one.
[ -f "$COMPAT" ] || {
    echo "ERROR: winsteam_compat.py is missing, so this build cannot be" >&2
    echo "       checked against the payload; refusing to patch blind" >&2
    exit 1
}
fits=0
verdict=$(python3 "$COMPAT" check "$TARGET" 2>&1) || fits=$?
case "$fits" in
    0) ;;
    1)
        # Measured, and it is a different Wine ABI. Nothing is installed and
        # nothing is wrong: the client UI falls back to software rendering
        # (winsteam-cef.sh), and everything else WinSteam does is unaffected.
        if is_applied; then
            # The payload sitting in a tree it does not fit is the one state
            # that must not pass quietly, however it got there.
            echo "ERROR: the cross-GPU CEF payload is installed in a build it does not fit" >&2
            echo "       build   : ${actual_tag:-unknown}" >&2
            printf '       %s\n' "$verdict" >&2
            echo "       reinstall this Proton build" >&2
            exit 1
        fi
        if is_native; then
            # Nothing to install and nothing lost: this Wine does what the
            # payload was written to add.
            echo "    not needed: ${actual_tag:-this build} identifies the compositor GPU itself; the Steam UI can use GPU acceleration without the cross-GPU CEF payload"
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

verify_payload() {
    (cd "$PAYLOAD" && printf '%s  %s\n' \
        '241e15f2bdfb7532ac2d2ca7be8461d635c84016a61a2876a19bcd2b9985a76c' win32u.so \
        'c969d523f45a7146ce05fc03d5019902dd232dacf7453cc7068d369cf8443c01' winewayland.so \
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
    echo "    installed Wine libraries built from wine-wineland PR 2"
else
    rm -f "$WIN32U.winsteam-new" "$WAYLAND.winsteam-new"
    cp -f "$WIN32U.winsteam-orig" "$WIN32U"
    cp -f "$WAYLAND.winsteam-orig" "$WAYLAND"
    echo "ERROR: Wine patch failed; restored original libraries" >&2
    exit 1
fi
