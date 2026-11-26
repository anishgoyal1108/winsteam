#!/bin/sh
# run-winsteam-safe.sh: Windows Steam on native Wayland through the configured
# proton-salkim (Wineland) build.
#
# CEF rendering is a user preference, resolved by winsteam-cef.sh: GPU
# acceleration takes effect where the build can present across GPUs (by
# itself, or with the optional cross-GPU CEF payload installed), and falls
# back to software rendering everywhere else.

set -u
. "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"
PREFIX="$WINSTEAM_PREFIX_ROOT"
# Whichever build is configured, not a fixed name.
PV="$WINSTEAM_TOOL"
S="$WINSTEAM_STEAM_ROOT"
mkdir -p "$WINSTEAM_LOG_DIR"
LOG="$WINSTEAM_LOG_DIR/winsteam-safe.log"

# An unpatched Proton build can replace steam.exe with SteamService.exe. Setup
# and updates apply every required module, and this check prevents a manually
# selected or partially updated build from reaching that destructive path.
# --tool-only: the prefix still holds the previous build's DLLs right after an
# upgrade, and this launch is what replaces them.
if ! "$WINSTEAM_HOME/reapply-wineland-patches.sh" --check --tool-only \
        "$WINSTEAM_TOOL_DIR" >/dev/null 2>&1; then
    # Missing patches on a build that takes them (a tool directory restored
    # or replaced behind WinSteam's back) are simply applied: that is all
    # setup would do. What cannot be fixed here is a build the patches do not
    # fit -- after a WinSteam upgrade the configured build can be one whose
    # D7VK the bundled overlay payload was not built from -- and for that the
    # answer is a supported build, not re-running setup on the old one.
    if "$WINSTEAM_HOME/reapply-wineland-patches.sh" "$WINSTEAM_TOOL_DIR" \
            >/dev/null 2>&1 \
       && "$WINSTEAM_HOME/reapply-wineland-patches.sh" --check --tool-only \
            "$WINSTEAM_TOOL_DIR" >/dev/null 2>&1; then
        echo "compatibility patches were missing from $WINSTEAM_TOOL and have been re-applied"
    else
        echo "NOT LAUNCHING: the compatibility patches do not fit this Proton build ($WINSTEAM_TOOL)." >&2
        "$WINSTEAM_HOME/reapply-wineland-patches.sh" --check --tool-only \
            "$WINSTEAM_TOOL_DIR" 2>&1 | grep -E '^(ERROR| +(build|payload) *:)' | head -4 >&2
        echo "Install a supported build: winsteam-update.sh update (or WinSteam Settings)." >&2
        exit 2
    fi
fi

# The Steam Linux Runtime Proton starts through. WinSteam uses its own copy,
# because the one in the Steam library does not survive the Windows client
# (winsteam-runtime.sh has the story). Normally this is a no-op; the first
# launch after an upgrade copies the library's, or downloads Valve's build
# when the library's is already gone.
if ! "$WINSTEAM_HOME/winsteam-runtime.sh" ensure; then
    msg="The Steam Linux Runtime could not be installed, and Proton cannot start without it. Run: winsteam-runtime.sh ensure"
    echo "NOT LAUNCHING: $msg" >&2
    command -v notify-send >/dev/null 2>&1 && \
        notify-send -u critical -a "Windows Steam" "Not launching" "$msg"
    exit 2
fi
RT=$(winsteam_runtime_dir)

# Resolve the configured software or GPU-accelerated client rendering mode.
. "$WINSTEAM_HOME/winsteam-cef.sh"
if ! winsteam_cef_resolve; then
    echo "NOT LAUNCHING: $WINSTEAM_CEF_RESOLVED" >&2
    exit 2
fi
# The client and its games inherit one graphics environment. The game launcher
# verifies that both GPU selectors resolve to the same physical device before
# this point. Clear any stale selector from the caller, then apply the complete
# environment for the selected GPU.
if [ -n "${WINSTEAM_CEF_ENV:-}" ]; then
    unset DRI_PRIME __NV_PRIME_RENDER_OFFLOAD __GLX_VENDOR_LIBRARY_NAME \
          __VK_LAYER_NV_optimus VK_ICD_FILENAMES
    # shellcheck disable=SC2086
    export $WINSTEAM_CEF_ENV
fi
# Per-game client arguments, currently just -gamepadui for UIMODE=bigpicture
# (set by winsteam-game.sh).
CLIENT_ARGS="$WINSTEAM_CEF_FLAG${WINSTEAM_CLIENT_ARGS:+ $WINSTEAM_CLIENT_ARGS}"

# --- session-conflict guard ---
# Steam allows ONE session per account. If the native Linux client is running,
# logging Windows Steam in kicks it offline mid-download/mid-game
# ("RecvMsgClientLoggedOff('Session Replaced')", observed 2026-08-08 00:13:09).
# This script is wired to a desktop launcher, so refuse loudly instead of
# silently stealing the session. Override with SAFE_FORCE=1.
#
# pgrep -x (comm match): the Linux client binary is exactly "steam"; Windows
# Steam under wine is "steam.exe". Do NOT use pgrep -f here, any shell whose
# command line quotes a path pattern self-matches and causes false refusals.
if [ "${SAFE_FORCE:-0}" != "1" ]; then
    if pgrep -x steam >/dev/null 2>&1; then
        msg="Native Linux Steam is running, launching Windows Steam would kick its session (one session per account). Quit Linux Steam first, or run with SAFE_FORCE=1."
        echo "NOT LAUNCHING: $msg" >&2
        command -v notify-send >/dev/null 2>&1 && \
            notify-send -u critical -a "Windows Steam" "Not launching" "$msg"
        exit 1
    fi
fi

echo "client_args='${CLIENT_ARGS:-<none>}'"
echo "cef: $WINSTEAM_CEF_RESOLVED"
winsteam_run_shell '
  S="$1"; PREFIX="$2"; PV="$3"; CEF="$4"; APPID="$5"; WL="$6"; HIDRAW="$7"; GENV="$8"; RT="$9"
  export STEAM_COMPAT_CLIENT_INSTALL_PATH="$S" STEAM_COMPAT_DATA_PATH="$PREFIX"
  export PROTON_NATIVE_STEAM=1        # bypasses stub + disables lsteamclient + skips the clobber
  export PROTON_ENABLE_WAYLAND="$WL"  # 1 = native Wayland, 0 = XWayland
  export SteamGameId="$APPID" SteamAppId="$APPID"
  # Global env chosen in the settings panel (MANGOHUD, PROTON_LOG, ...).
  #
  # These are DEFAULTS: a variable that already carries a value from the
  # per-game ENV is left alone. Exporting the list outright looked equivalent
  # but did the exact opposite, because the per-game values are inherited into
  # this script, so a plain export overwrote them and a global MANGOHUD=1
  # silently beat a per-game MANGOHUD=0.
  # NOTE: no apostrophes in this block -- it lives inside a single-quoted
  # sh -c string, where one would end the quote early.
  if [ -n "$GENV" ]; then
    for _pair in $GENV; do
      _k=${_pair%%=*}; _v=${_pair#*=}
      [ "$_k" = "$_pair" ] && continue          # not a KEY=VALUE token
      eval "_cur=\${$_k+set}"
      [ "${_cur:-}" = set ] || export "$_k=$_v"
      unset _cur
    done
  fi
  # Steam Controller puck (28de:1304): force raw HID on ALL its interfaces.
  #
  # The puck exposes one USB interface per controller slot (MI_02..MI_05) plus a
  # vendor control interface (MI_06). Each slot interface has Mouse/Keyboard as
  # its top-level usage (lizard mode), so winebus.sys hands it to mouhid/kbdhid
  # and never surfaces it as raw HID -- "Ignoring unsupported %04X:%04X hidraw
  # mouse/keyboard" in dlls/winebus.sys/main.c. Net effect: Linux Steam opens
  # five devices (hidraw5,6,8,10,11), Windows Steam opens only MI_06, so it can
  # talk to the puck but cannot read controller reports from any slot.
  #
  # PROTON_ENABLE_HIDRAW takes either a VID/PID list (the syntax proton:2169 uses
  # for PROTON_DISABLE_HIDRAW) or "1" for every device. Scoped to the puck, NOT 1.
  # With 1, every HID device becomes raw HID -- the 7 puck interfaces plus the
  # Logitech receiver, mouse, headset and RGB node -- and a game that enumerates
  # HID at startup must walk all of them. No Mans Sky hung 26s in and its own
  # watchdog wrote a *-HANG dump (2026-08-08 10:29). Feature reports on this
  # hardware have been seen to block for 20s, so a stalled probe is credible.
  # The controller only ever needed this VID/PID anyway.
  # NOTE: no apostrophes in this block -- it lives inside a single-quoted
  # sh -c string, where one would end the quote early.
  # The device list is a user setting (WINSTEAM_HIDRAW): which controller needs
  # raw HID depends on the hardware, and turning it on for everything has a real
  # cost. Unset means leave proton alone.
  [ -n "$HIDRAW" ] && export PROTON_ENABLE_HIDRAW="$HIDRAW"
  n=0
  while [ $n -lt 6 ]; do
    n=$((n+1))
    "$RT/_v2-entry-point" --verb=waitforexitandrun -- \
      "$S/compatibilitytools.d/$PV/proton" waitforexitandrun \
      "C:\\Program Files (x86)\\Steam\\steam.exe" $CEF
    rc=$?; echo "ITER=$n RC=$rc"
    [ $rc -ne 42 ] && break
  done
' "$S" "$PREFIX" "$PV" "$CLIENT_ARGS" "$WINSTEAM_APPID" \
     "$WINSTEAM_WAYLAND" "$WINSTEAM_HIDRAW" "$WINSTEAM_GLOBAL_ENV" "$RT" >"$LOG" 2>&1

echo "exited"
