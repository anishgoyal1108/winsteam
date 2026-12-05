#!/bin/sh
# Preserve the Windows Steam prefix and bypass Proton's builtin steam stub.

set -eu

MODE=${1:?usage: $0 MODE TOOL_DIR}
TARGET=${2:?usage: $0 MODE TOOL_DIR}
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
PAYLOAD="$ROOT/data/wineland-local-proton.patch"
PROTON="$TARGET/proton"
# WINSTEAM_HOME first: with WINSTEAM_PATCH_DIR set, the parent of patches/ holds no python.
COMPAT="${WINSTEAM_HOME:-$(dirname -- "$ROOT")}/winsteam_compat.py"
[ -f "$COMPAT" ] || COMPAT="$(dirname -- "$ROOT")/winsteam_compat.py"

[ -f "$PAYLOAD" ] || { echo "ERROR: missing payload: $PAYLOAD" >&2; exit 1; }
[ -f "$PROTON" ] || { echo "ERROR: missing proton script: $PROTON" >&2; exit 1; }

# The marker says some version of the patch is in; it is current when it reverses cleanly.
is_applied() {
    grep -qE 'bypassing (the )?builtin steam\.exe stub' "$PROTON" 2>/dev/null
}

# Without the patch program, winsteam_compat.py places the hunks the same way, with no fuzz.
have_patch() { command -v patch >/dev/null 2>&1; }
run_python() { "${WINSTEAM_PYTHON:-python3}" "$@"; }

# -f, not --batch: --batch ignores -R for an unapplied patch and calls a stock proton patched.
is_current() {
    if have_patch; then
        patch -f -s -p0 -R -F0 --dry-run "$PROTON" < "$PAYLOAD" >/dev/null 2>&1
    else
        run_python "$COMPAT" diff-applied "$PROTON" "$PAYLOAD" >/dev/null 2>&1
    fi
}

# -r -: no reject file, because a build the patch does not fit is retried at every launch.
put_in() {
    if have_patch; then
        patch -p0 -F3 -r - "$PROTON" < "$PAYLOAD"
    else
        run_python "$COMPAT" apply-diff "$PROTON" "$PAYLOAD"
    fi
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
    # An older version cannot be patched forward: restore the release script, then apply.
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

if put_in \
   && run_python -c 'import ast, sys; ast.parse(open(sys.argv[1]).read())' "$PROTON" \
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
