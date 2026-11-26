#!/bin/sh
# winsteam-cef.sh: decide how the Steam client's own UI (CEF / steamwebhelper)
# renders. Source it after winsteam-env.sh and call winsteam_cef_resolve, or
# run it directly to see what would be decided and why.
#
# CURRENT POLICY
# Use software-rendered CEF by default because it is responsive and predictable.
# GPU acceleration is an optional preference with an explicit GPU selector from
# the same hardware inventory used by the launcher. It is used when the build
# can do it, the selected GPU is one the desktop is shown on, and the client
# is not starting in Big Picture; each of those is a section below. In every
# other case "gpu" resolves to software with the reason logged, and the saved
# preference is left alone.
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
# "Known" is winsteam_gpu.py drives-display saying so: the compositor was
# asked which outputs it has (KDE, Hyprland, Sway), or only one card has a
# display attached. Where it cannot be told, nothing is dropped. The same
# selection on a single-GPU machine, or on the display GPU itself, is not
# affected. Not measured on this build: the interface on the display GPU of
# a two-GPU machine.
#
# Under Flatpak there is a second way to end up there. Steam's overrides have
# the last word on the GPU variables, so a GPU pinned in them is where the
# interface renders whatever is selected here (measured for a game the same
# day: GPU=card1 exported DRI_PRIME for the AMD card and the process had the
# override's DRI_PRIME=10de:2b85). A selection the overrides disagree with
# (winsteam_gpu.py pinned-elsewhere) therefore resolves to software as well:
# it cannot be said to render on a display GPU.
#
# BIG PICTURE IS ALWAYS SOFTWARE-RENDERED
# A client started in Big Picture (WINSTEAM_CLIENT_ARGS carries -gamepadui,
# which is what UIMODE=bigpicture sets, or the older -bigpicture / -tenfoot)
# resolves to software even when "gpu" is configured. Measured 2026-11-26 on
# wineland-11.0-20261124, the UI on an RTX 5090 and the display on an
# RX 9060 XT, client only, 30 s each:
#
#                         GPU acceleration   software
#   kwin_wayland CPU      2888 % (of 3200)   3 %
#   system CPU            93 %               6 %
#
# The whole desktop stutters for as long as the Big Picture window is up, and
# nothing is logged by the kernel, KWin or CEF. Why KWin does it is not known,
# and neither is whether it happens with the UI on the display GPU itself, so
# this rule stands next to the one above instead of being folded into it.
# Not covered: switching to Big Picture from inside a client that was started
# in desktop mode.
#
# WINSTEAM_CEF_FORCE_GPU=1 waives both rules, for anyone measuring them.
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

# Whether the cross-GPU payload is installed in the configured build. With it
# an interface rendered on one GPU reaches a desktop shown on another through
# system memory, which the desktop's GPU can always read, so neither rule
# below applies. Measured 2026-11-26 on wineland-11.0-20261124, the interface
# on an RTX 5090 and the desktop on an RX 9060 XT: see patches/README.md.
winsteam_cef_bridged() {
    sh "$WINSTEAM_HOME/patches/30-wine-cross-gpu-cef.sh" active \
        "${WINSTEAM_TOOL_DIR:-}" >/dev/null 2>&1
}

# Whether a client started with these arguments comes up in Big Picture.
# Defaults to WINSTEAM_CLIENT_ARGS; winsteam-game.sh passes the arguments it
# is about to export.
winsteam_cef_big_picture() {
    for _cef_arg in ${1-${WINSTEAM_CLIENT_ARGS:-}}; do
        case "$_cef_arg" in
            -gamepadui|-bigpicture|-tenfoot) unset _cef_arg; return 0 ;;
        esac
    done
    unset _cef_arg
    return 1
}

# Whether a configured "gpu" is dropped to software because the client starts
# in Big Picture (see the header). One place, asked by the resolver below and
# by winsteam-game.sh before it ties a game's GPU to the interface GPU.
winsteam_cef_big_picture_software() {
    [ "${WINSTEAM_CEF_FORCE_GPU:-0}" = 1 ] && return 1
    winsteam_cef_big_picture "$@" || return 1
    winsteam_cef_bridged && return 1
    return 0
}

# Whether a configured "gpu" is dropped to software because the interface
# would not render on a GPU the desktop is shown on (see the header), with
# the reason in WINSTEAM_CEF_CROSS_WHY. Exit status 1 from drives-display is
# the only "known not"; 3 is "cannot be told".
winsteam_cef_cross_gpu() {
    winsteam_cef_off_display || return 1
    # Known to be off the display, and the build bridges that: not dropped.
    # WINSTEAM_CEF_CROSS_WHY stays set, so the caller can say how the
    # interface gets to the screen.
    winsteam_cef_bridged && return 1
    return 0
}

# Whether the interface is known not to render on a GPU the desktop is shown
# on, whatever the build does about it. The reason is left in
# WINSTEAM_CEF_CROSS_WHY, empty when this returns 1.
winsteam_cef_off_display() {
    WINSTEAM_CEF_CROSS_WHY=""
    [ "${WINSTEAM_CEF_FORCE_GPU:-0}" = 1 ] && return 1
    [ -n "${WINSTEAM_CEF_GPU:-}" ] || return 1
    [ -x "$WINSTEAM_HOME/winsteam_gpu.py" ] || return 1
    python3 "$WINSTEAM_HOME/winsteam_gpu.py" drives-display \
        "$WINSTEAM_CEF_GPU" >/dev/null 2>&1
    case $? in
        1) WINSTEAM_CEF_CROSS_WHY="the desktop is shown on another GPU"
           return 0 ;;
        0) ;;
        *) return 1 ;;
    esac
    if python3 "$WINSTEAM_HOME/winsteam_gpu.py" pinned-elsewhere \
            "$WINSTEAM_CEF_GPU" >/dev/null 2>&1; then
        WINSTEAM_CEF_CROSS_WHY="Steam's Flatpak overrides pin rendering to another GPU"
        return 0
    fi
    return 1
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
            if winsteam_cef_big_picture_software; then
                WINSTEAM_CEF_FLAG="-cef-disable-gpu"
                WINSTEAM_CEF_RESOLVED="software (GPU acceleration is configured, but Big Picture is always software-rendered: with GPU acceleration it overloads the desktop compositor)"
                unset _cef_mode
                return 0
            fi
            if winsteam_cef_cross_gpu; then
                WINSTEAM_CEF_FLAG="-cef-disable-gpu"
                WINSTEAM_CEF_RESOLVED="software (GPU acceleration is configured on ${WINSTEAM_CEF_GPU}, but $WINSTEAM_CEF_CROSS_WHY: accelerating the interface from a GPU the desktop is not shown on overloads the desktop compositor)"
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
                # Not an error and not a fallback: say that the frames take
                # the longer way, so a log shows which path was measured.
                [ -n "${WINSTEAM_CEF_CROSS_WHY:-}" ] && \
                    WINSTEAM_CEF_RESOLVED="$WINSTEAM_CEF_RESOLVED, shown through system memory ($WINSTEAM_CEF_CROSS_WHY)"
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
        echo "args:     ${WINSTEAM_CLIENT_ARGS:-<none>}"
        echo "gpu:      ${WINSTEAM_CEF_GPU:-<not selected>}"
        echo "decision: $WINSTEAM_CEF_RESOLVED"
        echo "flag:     ${WINSTEAM_CEF_FLAG:-<none>}"
        echo "env:      ${WINSTEAM_CEF_ENV:-<none>}"
        ;;
esac
