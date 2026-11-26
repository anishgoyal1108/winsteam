#!/bin/sh
# winsteam-cef.sh: decide how the Steam client's own UI (CEF / steamwebhelper)
# renders. Source it after winsteam-env.sh and call winsteam_cef_resolve, or
# run it directly to see what would be decided and why.
#
# CURRENT POLICY
# Use software-rendered CEF by default because it is responsive and predictable.
# GPU acceleration is an optional preference with an explicit GPU selector from
# the same hardware inventory used by the launcher. Wine handles presentation
# for the selected device without treating the display GPU as an implicit
# default.
#
# MODES (WINSTEAM_CEF_MODE, set from the settings panel or the config file):
#   software   pass -cef-disable-gpu (default).
#   gpu        enable GPU CEF on WINSTEAM_CEF_GPU.
#   auto       legacy spelling, treated as software.
#   unmanaged  legacy spelling, treated as GPU acceleration until the settings
#              dialog migrates it on the next save.
#
# GPU ACCELERATION NEEDS A BUILD THAT CAN PRESENT ACROSS GPUS
# Wine before September 2026 cannot present CEF's GPU surfaces from a card
# that is not driving the display. Two things lift that: the optional payload
# of patches/30-wine-cross-gpu-cef.sh, installed where it fits, or a build
# whose own winewayland identifies the compositor GPU
# (wineland-11.0-20261124 and later; measured 2026-11-26 with the UI on an
# RTX 5090 and the display on an RX 9060 XT). The module's "usable" mode
# answers for the configured build. Where neither holds, "gpu" resolves to
# software with the reason logged. The saved preference is left alone -- it
# takes effect again on a build that can do it.
#
#   WINSTEAM_CEF_FORCE_GPU=1   skip that fallback and pass the GPU selection
#                              through anyway. For measuring whether a build
#                              needs the payload; not a setting.
#
# The resolver only decides; run-winsteam-safe.sh applies the results:
#   WINSTEAM_CEF_FLAG        "-cef-disable-gpu" or ""
#   WINSTEAM_CEF_ENV         GPU-selection environment, or ""
#   WINSTEAM_CEF_RESOLVED    one-line reason, for the logs

# Whether GPU acceleration can take effect in the configured build: the
# cross-GPU CEF payload is installed, the build does not need it, or the
# fallback was explicitly waived. winsteam-game.sh asks the same question
# before it ties a game's GPU to the interface GPU, so the rule lives in one
# place.
winsteam_cef_gpu_usable() {
    [ "${WINSTEAM_CEF_FORCE_GPU:-0}" = 1 ] && return 0
    sh "$WINSTEAM_HOME/patches/30-wine-cross-gpu-cef.sh" usable \
        "${WINSTEAM_TOOL_DIR:-}" >/dev/null 2>&1
}

winsteam_cef_resolve() {
    WINSTEAM_CEF_FLAG=""
    WINSTEAM_CEF_ENV=""
    WINSTEAM_CEF_RESOLVED=""

    _cef_mode=${WINSTEAM_CEF_MODE:-software}
    case "$_cef_mode" in
        auto) _cef_mode=software ;;
        unmanaged) _cef_mode=gpu ;;
    esac

    case "$_cef_mode" in
        software)
            WINSTEAM_CEF_FLAG="-cef-disable-gpu"
            WINSTEAM_CEF_RESOLVED="software (configured)"
            unset _cef_mode
            return 0 ;;
        gpu)
            if ! winsteam_cef_gpu_usable; then
                WINSTEAM_CEF_FLAG="-cef-disable-gpu"
                WINSTEAM_CEF_RESOLVED="software (GPU acceleration is configured, but the cross-GPU CEF payload is not installed in ${WINSTEAM_TOOL:-this build} and that build cannot do without it)"
                unset _cef_mode
                return 0
            fi
            _cef_gpu=${WINSTEAM_CEF_GPU:-}
            if [ -n "$_cef_gpu" ] && [ -x "$WINSTEAM_HOME/winsteam_gpu.py" ]; then
                WINSTEAM_CEF_ENV=$(python3 "$WINSTEAM_HOME/winsteam_gpu.py" \
                    env "$_cef_gpu" 2>/dev/null || true)
            fi
            if [ -n "$WINSTEAM_CEF_ENV" ]; then
                WINSTEAM_CEF_RESOLVED="GPU acceleration, $_cef_gpu"
                unset _cef_mode _cef_gpu
                return 0
            else
                WINSTEAM_CEF_RESOLVED="GPU acceleration needs a valid GPU selection"
            fi
            unset _cef_mode _cef_gpu
            return 1 ;;
    esac

    WINSTEAM_CEF_FLAG="-cef-disable-gpu"
    WINSTEAM_CEF_RESOLVED="software (invalid mode '${WINSTEAM_CEF_MODE:-}')"
    unset _cef_mode
    return 0
}

# Executed rather than sourced: report the decision without touching anything
# beyond the generated conf. Handy for support ("run winsteam-cef.sh and paste
# the output").
case "$0" in
    *winsteam-cef.sh)
        . "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"
        winsteam_cef_resolve
        echo "mode:     ${WINSTEAM_CEF_MODE:-software}"
        echo "gpu:      ${WINSTEAM_CEF_GPU:-<not selected>}"
        echo "decision: $WINSTEAM_CEF_RESOLVED"
        echo "flag:     ${WINSTEAM_CEF_FLAG:-<none>}"
        echo "env:      ${WINSTEAM_CEF_ENV:-<none>}"
        ;;
esac
