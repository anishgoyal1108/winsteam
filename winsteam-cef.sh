#!/bin/sh
# winsteam-cef.sh: decide how the Steam client's own UI (CEF / steamwebhelper)
# renders. Source it after winsteam-env.sh and call winsteam_cef_resolve, or
# run it directly to see what would be decided and why.
#
# THE PROBLEM THIS SOLVES
# On a machine where the desktop is composited by a non-NVIDIA GPU and an
# NVIDIA card is also present, GPU-accelerated CEF picks the NVIDIA adapter
# (DXVK's usual default), renders its surfaces into NVIDIA VRAM, and exports
# them as dma-bufs. The compositor's driver imports one, and the import is
# accepted -- but vidmem-backed nvidia-drm buffers cannot produce the sg_table
# the importing driver needs, so the first *use* fails inside the COMPOSITOR's
# own command submission:
#
#   amdgpu: [drm] *ERROR* Not enough memory for command submission!
#
# (nothing is out of memory; nvidia-drm returns a misleading -ENOMEM), and the
# compositor can lose its GL context for good. Root-caused 2026-08-16 with
# kretprobes: nv_drm_gem_prime_get_sg_table -> dma_buf_map_attachment ->
# amdgpu_bo_move -> amdgpu_cs_ioctl, all in kwin's CS thread, 4 imports
# attempted, 4 failed. It is not a leak and not load-dependent: the first
# GPU-composited CEF surface is enough.
#
# CURRENT POLICY
# Use software-rendered CEF by default. GPU acceleration is an explicit,
# experimental opt-in with a GPU selector populated from the same hardware
# inventory used by the launcher.
#
# MODES (WINSTEAM_CEF_MODE, set from the settings panel or the config file):
#   software   pass -cef-disable-gpu (default).
#   gpu        enable GPU CEF and select WINSTEAM_CEF_GPU when possible.
#   auto       legacy spelling, treated as software.
#   unmanaged  legacy spelling, treated as GPU acceleration until the settings
#              dialog migrates it on the next save.
#
# The resolver only decides; run-winsteam-safe.sh applies the results:
#   WINSTEAM_CEF_FLAG        "-cef-disable-gpu" or ""
#   WINSTEAM_CEF_ENV         GPU-selection environment, or ""
#   WINSTEAM_CEF_RESOLVED    one-line reason, for the logs

winsteam_cef_resolve() {
    WINSTEAM_CEF_FLAG=""
    WINSTEAM_CEF_ENV=""
    WINSTEAM_CEF_RESOLVED=""

    case "${WINSTEAM_CEF_MODE:-auto}" in
        auto|software)
            WINSTEAM_CEF_FLAG="-cef-disable-gpu"
            WINSTEAM_CEF_RESOLVED="software (configured)"
            return 0 ;;
        gpu|unmanaged)
            _cef_gpu=${WINSTEAM_CEF_GPU:-}
            if [ -n "$_cef_gpu" ] && [ -x "$WINSTEAM_HOME/winsteam-gpu.py" ]; then
                WINSTEAM_CEF_ENV=$(python3 "$WINSTEAM_HOME/winsteam-gpu.py" \
                    env "$_cef_gpu" 2>/dev/null || true)
            fi
            if [ -n "$WINSTEAM_CEF_ENV" ]; then
                WINSTEAM_CEF_RESOLVED="GPU acceleration (experimental), $_cef_gpu"
            else
                WINSTEAM_CEF_RESOLVED="GPU acceleration (experimental), system default"
            fi
            unset _cef_gpu
            return 0 ;;
    esac

    WINSTEAM_CEF_FLAG="-cef-disable-gpu"
    WINSTEAM_CEF_RESOLVED="software (invalid mode '${WINSTEAM_CEF_MODE:-}')"
    return 0
}

# Executed rather than sourced: report the decision without touching anything
# beyond the generated conf. Handy for support ("run winsteam-cef.sh and paste
# the output").
case "$0" in
    *winsteam-cef.sh)
        . "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"
        winsteam_cef_resolve
        echo "mode:     ${WINSTEAM_CEF_MODE:-auto}"
        echo "gpu:      ${WINSTEAM_CEF_GPU:-<default>}"
        echo "decision: $WINSTEAM_CEF_RESOLVED"
        echo "flag:     ${WINSTEAM_CEF_FLAG:-<none>}"
        echo "env:      ${WINSTEAM_CEF_ENV:-<none>}"
        ;;
esac
