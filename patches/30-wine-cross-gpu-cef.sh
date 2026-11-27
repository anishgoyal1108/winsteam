#!/bin/sh
# Install two Wine unix libraries that present the Steam client's own UI
# (CEF) across GPUs through system memory.
#
# OPTIONAL. The payload lets the Steam client's UI render on a GPU that is
# not the one the desktop is shown on, without loading the desktop
# compositor. WinSteam runs without it: a build the payload does not fit is
# skipped, not refused, and winsteam-cef.sh then keeps GPU acceleration to a
# GPU the desktop is shown on (or to software rendering).
#
# Why it exists. Wine hands the compositor the client UI's frames as
# dma-bufs of the GPU that rendered them. A compositor on another GPU cannot
# always import those (an NVIDIA GPU rendering for a desktop on an AMD or
# Intel GPU is such a pair), and KWin then burns more than twenty CPU cores
# for as long as the window is up. Builds from wineland-11.0-20261124 on
# draw the UI in that situation by themselves, and still do that to the
# compositor. The payload makes the rendering GPU write into system memory
# and gives the compositor that memory, as a udmabuf where /dev/udmabuf can
# be opened and as a wl_shm buffer otherwise. Sources: patches/source/
# wine-cross-gpu-host-memory-*.patch; how it was built: data/
# wine-cross-gpu-cef/provenance; what was measured: patches/README.md.
#
#   apply   fits: install the payload.   does not fit: say so, exit 0
#           ("not installed" on a build that draws the UI across GPUs by
#           itself, else "skipped").
#   check   fits: the payload must be installed, else exit 1.
#           does not fit: nothing to verify, exit 0.
#   active  exit 0 only when the payload is installed in this build; it
#           prints nothing on success.
#   usable  exit 0 when GPU acceleration can take effect in this build at
#           all: the payload is installed, or the build draws the UI from
#           any GPU by itself. winsteam-cef.sh asks this on every client
#           start, and then `active` to decide whether a GPU the desktop is
#           not shown on may be used; it prints nothing.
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
# The release the prebuilt payload was built against. It is read here for the
# diagnostics; winsteam_compat.py reads the same file to decide (below).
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

# Whether the payload fits is decided by measuring the release and by which
# release it is. The payload replaces two Wine unix libraries wholesale, so
# the ABI they cross into the rest of the tree has to match -- win32u.dll's
# syscall numbering, win32u.so's exports, what the untouched drivers demand of
# it, and ntdll.so's exports -- and the tree has to be the release whose Wine
# source the payload was built from (patches/compat-fingerprint lists both).
# The measurement alone was the rule until 2026-11-26: wineland-11.0-20261119
# measures exactly what 20261124 does and is 33 Wine commits older, and with
# this payload in it the Steam client took 12 GB of memory a second and never
# drew a window.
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
        # Measured, and it is a different Wine ABI or another release than
        # the payload was built for. Nothing is installed and nothing is
        # wrong: the client UI is accelerated on a GPU the desktop is shown
        # on where the build can do that itself, and rendered in software
        # otherwise (winsteam-cef.sh). Everything else is unaffected.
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

# The two checksums are recorded once, in the payload's provenance, by
# whoever built it. A provenance that does not carry both is a payload that
# cannot be verified, and that is refused like a wrong checksum.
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
