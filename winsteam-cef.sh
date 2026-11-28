#!/bin/sh
# winsteam-cef.sh: decide how the Steam client's own UI (CEF / steamwebhelper)
# renders. Source it after winsteam-env.sh and call winsteam_cef_resolve, or
# run it directly to see what would be decided and why.
#
# CURRENT POLICY
# Use software-rendered CEF by default because it is responsive and predictable.
# GPU acceleration is an optional preference with an explicit GPU selector from
# the same hardware inventory used by the launcher. It is used when the build
# can do it and the selected GPU is one the desktop is shown on, or the build
# carries the interface's frames to it; each of those is a section below. In
# every other case "gpu" resolves to software with the reason logged, and the
# saved preference is left alone. Big Picture follows the same rules.
#
# MODES (WINSTEAM_CEF_MODE, set from the settings panel or the config file):
#   software   pass -cef-disable-gpu (default).
#   gpu        enable GPU CEF on WINSTEAM_CEF_GPU.
# winsteam-env.sh, sourced before this file, decodes the retired spellings
# ("auto", "unmanaged") into these two.
#
# GPU ACCELERATION NEEDS A BUILD THAT CAN PRESENT ACROSS GPUS
# Wine before September 2026 cannot present CEF's GPU surfaces from a card
# that is not driving the display. Two things lift that: the optional payload
# of patches/30-wine-cross-gpu-cef.sh, installed where it fits, or a build
# whose own winewayland identifies the compositor GPU
# (wineland-11.0-20261124 and later; measured 2026-11-26 with the UI on an
# RTX 5090 and the display on an RX 9060 XT). The module's "usable" mode
# says which, and winsteam/compat.py reads the same files for the configured
# build. Where neither holds, "gpu" resolves to
# software with the reason logged. The saved preference is left alone -- it
# takes effect again on a build that can do it.
#
#   WINSTEAM_CEF_FORCE_GPU=1   skip that fallback and pass the GPU selection
#                              through anyway. For measuring whether a build
#                              needs the payload; not a setting.
#
# THE INTERFACE GPU HAS TO BE ONE THE DESKTOP IS SHOWN ON
# "gpu" also resolves to software when WINSTEAM_CEF_GPU is known not to be a
# GPU the compositor drives a display from. A build that can present across
# GPUs draws the interface correctly that way, and the compositor pays for
# it. Measured 2026-11-26 on wineland-11.0-20261124, the UI on an RTX 5090
# and the display on an RX 9060 XT, client only in desktop mode:
# kwin_wayland went from 18 % to about 2600 % of 3200 % one second after the
# first frame and stayed there until the client was stopped; with software
# rendering it stays under 20 %. Nothing is logged by the kernel, KWin or
# CEF, and why KWin does it is not known. Games presenting across the same
# two GPUs do not do this.
#
# "Known" is winsteam/gpu.py's drives_display saying so: the compositor was
# asked which outputs it has (KDE, Hyprland, Sway), or only one card has a
# display attached. Where it cannot be told, nothing is dropped. The same
# selection on a single-GPU machine, or on the display GPU itself, is not
# affected. The interface on the display GPU of a two-GPU machine was measured
# on 2026-11-27: kwin_wayland at a median of 9 % in desktop mode, 11 % in Big
# Picture (patches/README.md).
#
# Under Flatpak there is a second way to end up there. Steam's overrides have
# the last word on the GPU variables, so a GPU pinned in them is where the
# interface renders whatever is selected here (measured for a game the same
# day: GPU=card1 exported DRI_PRIME for the AMD card and the process had the
# override's DRI_PRIME=10de:2b85). A selection the overrides disagree with
# (gpu.pinned_elsewhere) therefore resolves to software as well, whether or
# not the desktop can be asked: it cannot be said to render on a display GPU.
#
# BIG PICTURE FOLLOWS THE SAME RULES
# Until 2026-11-27 a client started in Big Picture (-gamepadui, -bigpicture,
# -tenfoot) was software-rendered unless the cross-GPU payload was active,
# because with GPU acceleration on a GPU the desktop is not shown on it kept
# kwin_wayland at 2888 % of 3200 % (measured 2026-11-26, wineland-11.0-20261124,
# the UI on an RTX 5090, the display on an RX 9060 XT), and the interface on
# the display GPU itself had not been measured. It was since, on the same
# pair: Big Picture on the RX 9060 XT, kwin_wayland at a median of 11 % with
# the release's own libraries and with the payload (patches/README.md). The
# cross-GPU case is the rule above, so nothing is left for Big Picture alone.
#
# THE INTERFACE'S FRAME RATE WHILE IT CROSSES GPUS
# Accelerated on a GPU the desktop is not shown on, every frame is handed to
# the desktop's GPU through system memory, and the interface presents at the
# monitor's refresh rate. Limited to 120 frames a second with DXVK, the
# display GPU went from 44 % to 28 % busy in the one pair that tried it
# (2026-11-27, 240 Hz monitors; patches/README.md). So while it crosses GPUs
# the interface is limited to WINSTEAM_CEF_FRAME_LIMIT frames a second, 120
# by default; 0 or off for no limit. It is the interface's alone: DXVK
# applies what follows a [program.exe] header in DXVK_CONFIG to that program
# only (src/util/config/config.cpp), so the games the client starts, which
# inherit the variable, are not limited. run-winsteam-safe.sh joins it to a
# DXVK_CONFIG the session already carries.
#
# WINSTEAM_CEF_FORCE_GPU=1 waives the rules above, for anyone measuring them.
#
# The resolver only decides; run-winsteam-safe.sh applies the results:
#   WINSTEAM_CEF_FLAG        "-cef-disable-gpu" or ""
#   WINSTEAM_CEF_ENV         GPU-selection environment, or ""
#   WINSTEAM_CEF_RESOLVED    one-line reason, for the logs
#   WINSTEAM_CEF_DXVK_CONFIG what to add to DXVK_CONFIG, or ""
#   WINSTEAM_CEF_CROSS_WHY   why the interface is not on a display GPU, also
#                            when the payload carries it across; or ""

# The decision is winsteam/compat.py's (cef_resolve), the same code Settings
# and the launcher's Play ask: it is run once, through the GPU command line,
# and the assignments it prints are evaluated here. It exits 1 when GPU
# acceleration could take effect but no GPU of this machine is selected,
# and so does this function. If it cannot run at all, the interface is
# software-rendered and the decision line says why.
winsteam_cef_resolve() {
    WINSTEAM_CEF_FLAG=""
    WINSTEAM_CEF_ENV=""
    WINSTEAM_CEF_RESOLVED=""
    WINSTEAM_CEF_DXVK_CONFIG=""
    WINSTEAM_CEF_CROSS_WHY=""
    _cef_out=$(python3 "$WINSTEAM_HOME/winsteam_gpu.py" cef-resolve)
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

# Executed rather than sourced: report the decision without touching anything
# beyond the generated conf. Handy for support ("run winsteam-cef.sh and paste
# the output").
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
