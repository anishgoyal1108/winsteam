#!/bin/sh
# How the Steam interface (CEF) renders: source it and call winsteam_cef_resolve, or run it.

# The decision is cef_resolve of winsteam/compat.py; status 1 is gpu mode with no GPU selected.
winsteam_cef_resolve() {
    WINSTEAM_CEF_FLAG=""
    WINSTEAM_CEF_ENV=""
    WINSTEAM_CEF_RESOLVED=""
    WINSTEAM_CEF_DXVK_CONFIG=""
    WINSTEAM_CEF_CROSS_WHY=""
    _cef_out=$("$WINSTEAM_PYTHON" "$WINSTEAM_HOME/winsteam_gpu.py" cef-resolve)
    _cef_rc=$?
    case "$_cef_out" in
        *WINSTEAM_CEF_RESOLVED=*)
            eval "$_cef_out"
            unset _cef_out
            [ "$_cef_rc" = 0 ] && { unset _cef_rc; return 0; }
            unset _cef_rc
            return 1 ;;
    esac
    WINSTEAM_CEF_FLAG="-cef-disable-gpu"
    WINSTEAM_CEF_RESOLVED="software (the GPU check winsteam_gpu.py cef-resolve exited with status $_cef_rc)"
    unset _cef_out _cef_rc
    return 0
}

# Run directly, it prints the decision.
case "$0" in
    *winsteam-cef.sh)
        . "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"
        winsteam_cef_resolve
        echo "mode:     ${WINSTEAM_CEF_MODE:-software}"
        echo "args:     ${WINSTEAM_CLIENT_ARGS:-<none>}"
        echo "gpu:      ${WINSTEAM_CEF_GPU:-<not selected>}"
        echo "decision: $WINSTEAM_CEF_RESOLVED"
        echo "flag:     ${WINSTEAM_CEF_FLAG:-<none>}"
        echo "env:      ${WINSTEAM_CEF_ENV:-<none>}"
        echo "dxvk:     ${WINSTEAM_CEF_DXVK_CONFIG:-<none>}"
        ;;
esac
