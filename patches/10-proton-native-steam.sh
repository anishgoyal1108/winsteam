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

# The marker says some version of the patch is in. Whether it is THIS version
# is a separate question, and the one that matters after a WinSteam upgrade:
# the patch has grown hunks before (the overlay-layer one arrived in 0.2.0),
# and a proton carrying an older set starts fine and misbehaves quietly. The
# patch is current exactly when it un-applies cleanly, hunk for hunk.
is_applied() {
    grep -qE 'bypassing (the )?builtin steam\.exe stub' "$PROTON" 2>/dev/null
}

# -f, not --batch: asked to reverse a patch that was never applied, --batch
# decides the patch "looks unreversed", ignores -R, dry-runs it forwards and
# reports success -- which called a completely stock proton patched. -f takes
# the direction as given, so this fails unless every hunk is really in.
is_current() {
    patch -f -s -p0 -R -F0 --dry-run "$PROTON" < "$PAYLOAD" >/dev/null 2>&1
}

if [ "$MODE" = check ]; then
    if is_current; then
        echo "    proton native-Steam patch: OK"
        exit 0
    fi
    if is_applied; then
        echo "    proton carries an older version of the native-Steam patch" >&2
        echo "    (re-apply: reapply-wineland-patches.sh)" >&2
    else
        echo "    proton native-Steam patch is missing" >&2
    fi
    exit 1
fi
[ "$MODE" = apply ] || { echo "ERROR: unknown mode: $MODE" >&2; exit 2; }

if is_current; then
    echo "    already applied"
    exit 0
fi

if is_applied; then
    # An older version of the patch. It cannot be patched forward, only
    # replaced: go back to the release's own script and apply the current one.
    [ -f "$PROTON.orig" ] || {
        echo "ERROR: proton carries an older version of the patch and there is" >&2
        echo "       no $PROTON.orig to start again from; reinstall this build" >&2
        exit 1
    }
    cp -f "$PROTON" "$PROTON.winsteam-previous"
    cp -f "$PROTON.orig" "$PROTON"
    echo "    replacing an older version of the patch"
else
    [ -f "$PROTON.orig" ] || cp -p "$PROTON" "$PROTON.orig"
fi

# -r -: no reject file. A build the patch does not fit is asked again at every
# launch (run-winsteam-safe.sh tries to re-apply before it refuses), and each
# try left a proton.rej in the build's directory.
if patch -p0 -F3 -r - "$PROTON" < "$PAYLOAD" \
   && python3 -c 'import ast, sys; ast.parse(open(sys.argv[1]).read())' "$PROTON" \
   && is_applied; then
    rm -f "$PROTON.winsteam-previous"
    echo "    applied and syntax-checked"
else
    if [ -f "$PROTON.winsteam-previous" ]; then
        mv -f "$PROTON.winsteam-previous" "$PROTON"
        echo "ERROR: proton patch failed; the older patched script is back in place" >&2
    else
        cp -f "$PROTON.orig" "$PROTON"
        echo "ERROR: proton patch failed; restored $PROTON.orig" >&2
    fi
    exit 1
fi
