#!/bin/sh
# run-winsteam-safe.sh: Windows Steam on native Wayland through the configured
# proton-salkim (Wineland) build.
#
# CEF rendering is a user preference, resolved by winsteam-cef.sh: GPU
# acceleration takes effect where the build can present across GPUs (by
# itself, or with the optional cross-GPU CEF payload installed) and the
# selected GPU is one the desktop is shown on, Big Picture included. It falls
# back to software rendering everywhere else, and the line this script
# prints as "cef:" says which rule decided.

set -u
. "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"
PREFIX="$WINSTEAM_PREFIX_ROOT"
# Whichever build is configured, wherever it is installed: WINSTEAM_COMPAT_DIR
# need not be under the Steam root.
TOOL="$WINSTEAM_TOOL_DIR"
S="$WINSTEAM_STEAM_ROOT"
mkdir -p "$WINSTEAM_LOG_DIR"
LOG="$WINSTEAM_LOG_DIR/winsteam-safe.log"
# Which wrapper serves this prefix (winsteam-env.sh), for winsteam-stop.sh.
mkdir -p "$(dirname -- "$WINSTEAM_WRAPPER_PID_FILE")" 2>/dev/null
printf '%s\n' "$$" > "$WINSTEAM_WRAPPER_PID_FILE" 2>/dev/null

# Proton is given the Linux Steam folder as STEAM_COMPAT_CLIENT_INSTALL_PATH.
if [ -z "$S" ]; then
    echo "NOT LAUNCHING: no Steam installation was found (WINSTEAM_STEAM_ROOT names one)." >&2
    exit 2
fi
if [ -z "$TOOL" ]; then
    echo "NOT LAUNCHING: no Proton build is installed in $WINSTEAM_COMPAT_DIR." >&2
    echo "Install one: winsteam-update.sh update (or WinSteam Settings)." >&2
    exit 2
fi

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
# (winsteam-runtime.sh has the details). Normally this is a no-op; the first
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
# The interface's frame limit while it crosses GPUs (winsteam-cef.sh). Joined
# to DXVK_CONFIG inside the session, after the global environment has been
# applied as defaults: set out here, it would be "a value already carried"
# there and a DXVK_CONFIG of the user's would be dropped.
export WINSTEAM_CEF_DXVK_CONFIG
# Per-game client arguments: -gamepadui for UIMODE=bigpicture (set by
# winsteam-game.sh).
CLIENT_ARGS="$WINSTEAM_CEF_FLAG${WINSTEAM_CLIENT_ARGS:+ $WINSTEAM_CLIENT_ARGS}"

# --- session-conflict guard ---
# Steam allows ONE session per account. If the native Linux client is running,
# logging Windows Steam in kicks it offline mid-download/mid-game
# (it logs "RecvMsgClientLoggedOff('Session Replaced')").
# This script is wired to a desktop launcher, so refuse loudly instead of
# silently stealing the session. Override with SAFE_FORCE=1.
#
# pgrep -x (comm match): the Linux client binary is exactly "steam"; Windows
# Steam under wine is "steam.exe". Do NOT use pgrep -f here, any shell whose
# command line quotes a path pattern self-matches and causes false refusals.
# -u: this user's own client; another user's Linux Steam is not this session.
#
# A Windows Steam from another Wine prefix is the same conflict: a second
# client on the account, and it holds the controller's raw HID as well. A
# plain-Wine install (~/.wine) puts a "Steam" of its own in the menu, and
# that one, started beside this client, takes the controller.
# Its prefix is read from its environment; no WINEPREFIX is Wine's default.
# Proton's own steam.exe, from C:\windows\system32, starts every game of the
# Linux client and is no client at all.
other_windows_steam() {
    _ows_our=$(cd "$WINSTEAM_PREFIX" 2>/dev/null && pwd -P) || _ows_our=${WINSTEAM_PREFIX%/}
    for _ows_p in $(pgrep -u "$(id -u)" -x steam.exe 2>/dev/null); do
        case "$(tr '\0' ' ' < "/proc/$_ows_p/cmdline" 2>/dev/null)" in
            *[Ss]ystem32[\\/][Ss]team.exe*) continue ;;
        esac
        _ows_pfx=$(tr '\0' '\n' < "/proc/$_ows_p/environ" 2>/dev/null \
                   | sed -n 's/^WINEPREFIX=//p' | head -1)
        [ -n "$_ows_pfx" ] || _ows_pfx=$HOME/.wine
        if _ows_real=$(cd "$_ows_pfx" 2>/dev/null && pwd -P); then
            _ows_pfx=$_ows_real
        else
            _ows_pfx=${_ows_pfx%/}
        fi
        [ "$_ows_pfx" = "$_ows_our" ] && continue
        printf '%s\n' "$_ows_pfx"
        return 0
    done
    return 1
}

refuse() {
    echo "NOT LAUNCHING: $1" >&2
    command -v notify-send >/dev/null 2>&1 && \
        notify-send -u critical -a "Windows Steam" "Not launching" "$1"
    exit 1
}

if [ "${SAFE_FORCE:-0}" != "1" ]; then
    if pgrep -u "$(id -u)" -x steam >/dev/null 2>&1; then
        refuse "Native Linux Steam is running, launching Windows Steam would kick its session (one session per account). Quit Linux Steam first, or run with SAFE_FORCE=1."
    fi
    if _other=$(other_windows_steam); then
        refuse "Windows Steam from another Wine prefix ($_other) is running, launching this one would kick its session (one session per account) and take the controller from it. Quit that Steam first, or run with SAFE_FORCE=1."
    fi
fi

# --- raw HID -----------------------------------------------------------------
# Which devices Windows gets as raw HID: the user's list (WINSTEAM_HIDRAW) plus
# the Steam Input devices the kernel's hid-steam driver handles, unless
# WINSTEAM_HIDRAW_AUTO=0. The rule is winsteam/hid.py's; this only carries its
# answer into the session. Asked here, outside Steam's runtime, because the
# kernel's module table is not in the sandbox. If the scan cannot run the
# user's own list still applies, and the log says the rest is missing.
HIDRAW_LIST=$WINSTEAM_HIDRAW
HIDRAW_WHY="the configured list only, the device scan did not run"
if _hid=$(python3 "$WINSTEAM_HOME/winsteam_hid.py" raw-list 2>/dev/null); then
    HIDRAW_LIST=$(printf '%s\n' "$_hid" | sed -n 1p)
    HIDRAW_WHY=$(printf '%s\n' "$_hid" | sed -n 2p)
fi
unset _hid

# --- the desktop's primary monitor ----------------------------------------------
# Wine opens a game on its primary monitor: the output at the top-left corner
# unless WAYLANDDRV_PRIMARY_MONITOR names another. The Proton build asks the
# desktop for it from inside Steam's runtime, where the desktop's tools are
# not installed and, in a Flatpak, cannot be reached, so the answer never
# arrives. It is asked here instead, outside the runtime, and only when
# nothing has chosen already: the caller's environment (winsteam-game.sh puts
# a game's own value and the HDR output there) and the global environment
# both win, an empty value included.
PRIMARY_WHY="left to Wine: the desktop names none"
if [ -n "${WAYLANDDRV_PRIMARY_MONITOR+set}" ]; then
    PRIMARY_WHY="set for this session"
else
    case " ${WINSTEAM_GLOBAL_ENV:-} " in
        *" WAYLANDDRV_PRIMARY_MONITOR="*)
            PRIMARY_WHY="set in the global environment" ;;
        *)  if _mon=$(python3 "$WINSTEAM_HOME/winsteam_hdr.py" primary 2>/dev/null) \
                    && [ -n "$_mon" ]; then
                export WAYLANDDRV_PRIMARY_MONITOR="$_mon"
                PRIMARY_WHY="the desktop's primary monitor"
            fi
            unset _mon ;;
    esac
fi

# --- launch options WinSteam wrote ----------------------------------------------
# winsteam-game.sh writes a game's ARGS into Steam's launch options. A game
# whose ARGS is emptied afterwards would keep the old option for good. The tool
# remembers what it wrote and takes back exactly that, here, because every
# start of the client comes through this script and the file can only be
# edited while the client is down. An option the user typed into Steam is
# not in its record and is left alone. Never a reason not to start.
if ! client_running; then
    python3 "$WINSTEAM_HOME/winsteam_launchopts.py" reconcile 2>&1 |
        sed 's/^/launch options: /'
fi

# --- Linux Steam's tools --------------------------------------------------------
# The Windows client schedules the removal of every Linux runtime and of some
# Protons each time it starts, and half-updates the other Protons
# (winsteam/tools_library.py has the measurements). They are moved into a
# library only the Linux client knows, here, because every start of the
# Windows client comes through this script and the Linux client is known to
# be down (the guard above). Tools it has installed since the last start are
# caught the same way. Never a reason not to start.
if ! client_running && [ -n "${WINSTEAM_TOOLS_LIBRARY_DIR:-}" ]; then
    python3 "$WINSTEAM_HOME/winsteam_tools_library.py" move 2>&1 |
        sed 's/^/tools library: /'
fi

# A prefix can hold Proton's link from Steam/appcache to the Linux client's
# appcache, and one whose appcache is missing would be given that link by
# Proton in a moment; the Windows client must not keep its cache there
# (winsteam-env.sh).
winsteam_own_appcache

# Whose environment this session carries (winsteam-env.sh). winsteam-game.sh
# names its game; every other start is the client on its own. Not touched
# when a client of this prefix is already up: this start then only hands
# over to it, and the session stays whose it was.
client_running || winsteam_note_session "${WINSTEAM_SESSION_APPID:-}"

echo "client_args='${CLIENT_ARGS:-<none>}'"
echo "cef: $WINSTEAM_CEF_RESOLVED"
echo "raw hid: ${HIDRAW_LIST:-<none>} ($HIDRAW_WHY)"
echo "primary monitor: ${WAYLANDDRV_PRIMARY_MONITOR-<none>} ($PRIMARY_WHY)"
winsteam_run_shell '
  S="$1"; PREFIX="$2"; TOOL="$3"; CEF="$4"; APPID="$5"; WL="$6"; HIDRAW="$7"; GENV="$8"; RT="$9"
  export STEAM_COMPAT_CLIENT_INSTALL_PATH="$S" STEAM_COMPAT_DATA_PATH="$PREFIX"
  export PROTON_NATIVE_STEAM=1        # bypasses stub + disables lsteamclient + skips the clobber
  export PROTON_ENABLE_WAYLAND="$WL"  # 1 = native Wayland, 0 = XWayland
  export SteamGameId="$APPID" SteamAppId="$APPID"
  # Global env chosen in the settings panel (MANGOHUD, PROTON_LOG, ...).
  #
  # These are DEFAULTS: a variable that already carries a value from the
  # per-game ENV is left alone. Exporting the list outright would do the exact
  # opposite: the per-game values are inherited into this script, so a plain
  # export would overwrite them and a global MANGOHUD=1 would silently beat a
  # per-game MANGOHUD=0.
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
  # Raw HID: the list resolved above becomes PROTON_ENABLE_HIDRAW.
  #
  # For a Steam Controller on its puck this decides whether the Windows
  # client gets Steam Input at all. Measured on
  # wineland-11.0-20261124, host hid-steam bound to every puck interface,
  # controller out of its dock and on (Sekiro, appid 814380):
  #
  #   not listed     The client opens only the vendor interface MI_06, logs
  #                  "Docked slot = true" and keeps controller 0 disconnected.
  #                  No layout, no Steam button, virtualgamepadinfo.txt stays
  #                  empty. The game still gets a gamepad, because winebus
  #                  registers the controller itself as a plain XInput device
  #                  ("Wine XInput compatible device"): sticks and buttons
  #                  work, nothing of Steam Input does.
  #   listed         Each slot interface MI_02..MI_05 reaches Windows as three
  #                  HID collections. The client opens the vendor one (COL03)
  #                  of each plus MI_06, logs wireless_established, fills slot
  #                  0 of virtualgamepadinfo.txt, loads the per-game layout,
  #                  and the Steam button opens the overlay.
  #
  # Why an unlisted puck hides the slots: each slot interface has Mouse and
  # Keyboard as top-level usages (the firmware lizard mode), and winebus.sys
  # does not hand a hidraw mouse or keyboard to Windows as raw HID unless told
  # to ("Ignoring unsupported %04X:%04X hidraw mouse/keyboard",
  # dlls/winebus.sys/main.c).
  #
  # Nothing is needed on the host side. winedevice.exe opens all five puck
  # hidraw nodes with or without the entry, and hid-steam withdraws its own
  # gamepad and motion-sensor input nodes while they are open and registers
  # them again once the session is gone.
  #
  # The value is a VID/PID list (the syntax the proton script uses for
  # PROTON_DISABLE_HIDRAW) or "1" for every device. It is scoped to the
  # controllers, NOT 1: with 1 every HID device becomes raw HID (a receiver,
  # mouse, headset and RGB node beside the puck on the machine this was
  # measured on), and a game that enumerates HID at startup has to walk all
  # of them.
  #
  # A game or the global environment may carry its own PROTON_ENABLE_HIDRAW.
  # The two are joined, not replaced: the list is not empty by default
  # (WINSTEAM_HIDRAW_AUTO), so replacing would take a per-game controller
  # away from everyone who has a Steam Input device plugged in. "1" on either
  # side already means every device.
  # NOTE: no apostrophes in this block -- it lives inside a single-quoted
  # sh -c string, where one would end the quote early.
  if [ -n "$HIDRAW" ]; then
    case "${PROTON_ENABLE_HIDRAW:-}" in
      "") export PROTON_ENABLE_HIDRAW="$HIDRAW" ;;
      1)  ;;
      *)  if [ "$HIDRAW" = 1 ]; then export PROTON_ENABLE_HIDRAW=1
          else export PROTON_ENABLE_HIDRAW="$PROTON_ENABLE_HIDRAW,$HIDRAW"; fi ;;
    esac
  fi
  # The interface frame limit (winsteam-cef.sh), after what the game or the
  # global environment put in DXVK_CONFIG: DXVK applies what follows its
  # [steamwebhelper.exe] header to that program only, so theirs stays in
  # force for every program, the games included.
  if [ -n "${WINSTEAM_CEF_DXVK_CONFIG:-}" ]; then
    export DXVK_CONFIG="${DXVK_CONFIG:+$DXVK_CONFIG;}$WINSTEAM_CEF_DXVK_CONFIG"
  fi
  n=0
  while [ $n -lt 6 ]; do
    n=$((n+1))
    "$RT/_v2-entry-point" --verb=waitforexitandrun -- \
      "$TOOL/proton" waitforexitandrun \
      "C:\\Program Files (x86)\\Steam\\steam.exe" $CEF
    rc=$?; echo "ITER=$n RC=$rc"
    [ $rc -ne 42 ] && break
  done
' "$S" "$PREFIX" "$TOOL" "$CLIENT_ARGS" "$WINSTEAM_APPID" \
     "$WINSTEAM_WAYLAND" "$HIDRAW_LIST" "$WINSTEAM_GLOBAL_ENV" "$RT" >"$LOG" 2>&1

[ "$(cat "$WINSTEAM_WRAPPER_PID_FILE" 2>/dev/null)" = "$$" ] &&
    rm -f "$WINSTEAM_WRAPPER_PID_FILE"
echo "exited"
