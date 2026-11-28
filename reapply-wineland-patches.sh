#!/bin/sh
# Apply or verify every compatibility patch module in patches/. Modules are
# ordered by their numeric filename prefix and must support: MODE TOOL_DIR.
#
#   reapply-wineland-patches.sh [TOOL_DIR]                    apply
#   reapply-wineland-patches.sh --check [TOOL_DIR]            verify everything
#   reapply-wineland-patches.sh --check --tool-only [TOOL_DIR]
#
# --tool-only verifies the Proton build and nothing outside it. A module may
# also look at the wine prefix (40 compares the prefix's d3d9.dll with the
# build's), and right after an upgrade the prefix still holds the previous
# build's files until the first launch refreshes them. The launch gate in
# run-winsteam-safe.sh therefore asks the tool-only question: refusing to
# launch over state that only launching repairs made every upgrade a dead end.

set -eu

WINSTEAM_HOME_GUESS=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
. "$WINSTEAM_HOME_GUESS/winsteam-env.sh"

MODE=apply
while :; do
    case "${1:-}" in
        --check) MODE=check; shift ;;
        --tool-only) WINSTEAM_CHECK_TOOL_ONLY=1; export WINSTEAM_CHECK_TOOL_ONLY; shift ;;
        *) break ;;
    esac
done

TARGET=${1:-$WINSTEAM_TOOL_DIR}
# WINSTEAM_PATCH_DIR is a seam for tests, which put stand-in modules there.
# It changes which modules this script runs and nothing else: module 30 still
# takes its verdict from $WINSTEAM_HOME/patches/compat-fingerprint, and
# winsteam-cef.sh compares the build with the payload under
# $WINSTEAM_HOME/patches/data (winsteam/compat.py). A real install never
# sets it.
PATCH_DIR=${WINSTEAM_PATCH_DIR:-$WINSTEAM_HOME/patches}

[ -n "$TARGET" ] || {
    echo "ERROR: no Proton build was found or named" >&2
    exit 1
}
[ -f "$TARGET/proton" ] || {
    echo "ERROR: no proton script at: $TARGET/proton" >&2
    exit 1
}
[ -d "$PATCH_DIR" ] || {
    echo "ERROR: patch directory not found: $PATCH_DIR" >&2
    exit 1
}

set -- "$PATCH_DIR"/[0-9][0-9]-*.sh
[ -f "$1" ] || {
    echo "ERROR: no patch modules found in: $PATCH_DIR" >&2
    exit 1
}

# Applying stops at the first module that fails: the ones after it may build
# on its work. A check asks every module, so that a tree missing several
# patches is reported as missing all of them, not as "module 10 missing".
failed=""
for module in "$@"; do
    name=${module##*/}
    printf '  [%s] %s\n' "$MODE" "${name%.sh}"
    if [ "$MODE" = check ]; then
        sh "$module" "$MODE" "$TARGET" || failed="$failed ${name%.sh}"
    else
        sh "$module" "$MODE" "$TARGET"
    fi
done

if [ -n "$failed" ]; then
    echo "  compatibility patches: check FAILED for:$failed" >&2
    exit 1
fi
echo "  all compatibility patches: $MODE OK"
