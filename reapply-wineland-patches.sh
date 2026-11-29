#!/bin/sh
# Apply or verify every compatibility patch module in patches/, in numeric filename order.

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
# A seam for tests: it changes which modules run here and nothing else.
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

# Applying stops at the first failure; a check asks every module and reports all that fail.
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
