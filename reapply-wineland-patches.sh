#!/bin/sh
# Apply or verify every compatibility patch module in patches/. Modules are
# ordered by their numeric filename prefix and must support: MODE TOOL_DIR.

set -eu

WINSTEAM_HOME_GUESS=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
. "$WINSTEAM_HOME_GUESS/winsteam-env.sh"

MODE=apply
if [ "${1:-}" = "--check" ]; then
    MODE=check
    shift
fi

TARGET=${1:-$WINSTEAM_TOOL_DIR}
PATCH_DIR=${WINSTEAM_PATCH_DIR:-$WINSTEAM_HOME/patches}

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

export WINSTEAM_PATCH_DIR="$PATCH_DIR"
for module in "$@"; do
    name=${module##*/}
    printf '  [%s] %s\n' "$MODE" "${name%.sh}"
    sh "$module" "$MODE" "$TARGET"
done

echo "  all compatibility patches: $MODE OK"
