#!/bin/sh
# Preserve the Windows Steam prefix and bypass Proton's builtin steam stub.

set -eu

MODE=${1:?usage: $0 MODE TOOL_DIR}
TARGET=${2:?usage: $0 MODE TOOL_DIR}
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
PAYLOAD="$ROOT/data/wineland-local-proton.patch"
PROTON="$TARGET/proton"

[ -f "$PAYLOAD" ] || { echo "ERROR: missing payload: $PAYLOAD" >&2; exit 1; }
[ -f "$PROTON" ] || { echo "ERROR: missing proton script: $PROTON" >&2; exit 1; }

is_applied() {
    grep -qE 'bypassing (the )?builtin steam\.exe stub' "$PROTON" 2>/dev/null
}

if [ "$MODE" = check ]; then
    is_applied || { echo "    proton native-Steam patch is missing" >&2; exit 1; }
    echo "    proton native-Steam patch: OK"
    exit 0
fi
[ "$MODE" = apply ] || { echo "ERROR: unknown mode: $MODE" >&2; exit 2; }

if is_applied; then
    echo "    already applied"
    exit 0
fi

[ -f "$PROTON.orig" ] || cp -p "$PROTON" "$PROTON.orig"
if patch -p0 -F3 "$PROTON" < "$PAYLOAD" \
   && python3 -c 'import ast, sys; ast.parse(open(sys.argv[1]).read())' "$PROTON" \
   && is_applied; then
    echo "    applied and syntax-checked"
else
    cp -f "$PROTON.orig" "$PROTON"
    echo "ERROR: proton patch failed; restored $PROTON.orig" >&2
    exit 1
fi
