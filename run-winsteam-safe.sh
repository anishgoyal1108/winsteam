#!/bin/sh
# Start Windows Steam on native Wayland through the configured proton-salkim build.

set -u
. "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"
PREFIX="$WINSTEAM_PREFIX_ROOT"
# WINSTEAM_COMPAT_DIR need not be under the Steam root.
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

# An unpatched Proton build can replace steam.exe with SteamService.exe; check the build first.
if ! "$WINSTEAM_HOME/reapply-wineland-patches.sh" --check --tool-only \
        "$WINSTEAM_TOOL_DIR" >/dev/null 2>&1; then
    # Missing patches are applied here; a build they do not fit needs a supported build instead.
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

# WinSteam keeps its own copy of the Steam Linux Runtime (winsteam-runtime.sh says why).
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
# Clear any GPU selector inherited from the caller, then apply the one for the selected GPU.
if [ -n "${WINSTEAM_CEF_ENV:-}" ]; then
    unset DRI_PRIME __NV_PRIME_RENDER_OFFLOAD __GLX_VENDOR_LIBRARY_NAME \
          __VK_LAYER_NV_optimus VK_ICD_FILENAMES
    # shellcheck disable=SC2086
    export $WINSTEAM_CEF_ENV
fi
# Joined to DXVK_CONFIG inside the session, after the global environment is applied as defaults.
export WINSTEAM_CEF_DXVK_CONFIG
# Per-game client arguments, such as -gamepadui for UIMODE=bigpicture.
CLIENT_ARGS="$WINSTEAM_CEF_FLAG${WINSTEAM_CLIENT_ARGS:+ $WINSTEAM_CLIENT_ARGS}"

# One session per account: refuse while Linux Steam or a Steam in another Wine prefix is running.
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

# The raw HID list is resolved outside the runtime: the kernel module table is not in the sandbox.
HIDRAW_LIST=$WINSTEAM_HIDRAW
HIDRAW_WHY="the configured list only, the device scan did not run"
if _hid=$("$WINSTEAM_PYTHON" "$WINSTEAM_HOME/winsteam_hid.py" raw-list 2>/dev/null); then
    HIDRAW_LIST=$(printf '%s\n' "$_hid" | sed -n 1p)
    HIDRAW_WHY=$(printf '%s\n' "$_hid" | sed -n 2p)
fi
unset _hid

# Ask the desktop for its primary monitor out here: inside the runtime its tools are missing.
PRIMARY_WHY="left to Wine: the desktop names none"
if [ -n "${WAYLANDDRV_PRIMARY_MONITOR+set}" ]; then
    PRIMARY_WHY="set for this session"
else
    case " ${WINSTEAM_GLOBAL_ENV:-} " in
        *" WAYLANDDRV_PRIMARY_MONITOR="*)
            PRIMARY_WHY="set in the global environment" ;;
        *)  if _mon=$("$WINSTEAM_PYTHON" "$WINSTEAM_HOME/winsteam_hdr.py" primary 2>/dev/null) \
                    && [ -n "$_mon" ]; then
                export WAYLANDDRV_PRIMARY_MONITOR="$_mon"
                PRIMARY_WHY="the desktop's primary monitor"
            fi
            unset _mon ;;
    esac
fi

# Launch options WinSteam wrote for a game whose ARGS is now empty are taken back here.
if ! client_running; then
    "$WINSTEAM_PYTHON" "$WINSTEAM_HOME/winsteam_launchopts.py" reconcile 2>&1 |
        sed 's/^/launch options: /'
fi

# The Windows client removes Linux runtimes and Protons it finds, so they are moved out first.
if ! client_running && [ -n "${WINSTEAM_TOOLS_LIBRARY_DIR:-}" ]; then
    "$WINSTEAM_PYTHON" "$WINSTEAM_HOME/winsteam_tools_library.py" move 2>&1 |
        sed 's/^/tools library: /'
fi

# The Windows client must not keep its cache in the Linux client appcache (winsteam-env.sh).
winsteam_own_appcache

# Record whose environment the session carries, unless a client of this prefix is already up.
client_running || winsteam_note_session "${WINSTEAM_SESSION_APPID:-}" \
    "${WINSTEAM_SESSION_FINGERPRINT:-}"

echo "client_args='${CLIENT_ARGS:-<none>}'"
echo "cef: $WINSTEAM_CEF_RESOLVED"
echo "raw hid: ${HIDRAW_LIST:-<none>} ($HIDRAW_WHY)"
echo "primary monitor: ${WAYLANDDRV_PRIMARY_MONITOR-<none>} ($PRIMARY_WHY)"
# A mark an earlier stop left is not about this start.
rm -f "$WINSTEAM_STOP_MARK"
winsteam_run_shell '
  S="$1"; PREFIX="$2"; TOOL="$3"; CEF="$4"; APPID="$5"; WL="$6"; HIDRAW="$7"; GENV="$8"; RT="$9"
  MARK="${10}"
  export STEAM_COMPAT_CLIENT_INSTALL_PATH="$S" STEAM_COMPAT_DATA_PATH="$PREFIX"
  export PROTON_NATIVE_STEAM=1        # bypasses stub + disables lsteamclient + skips the clobber
  export PROTON_ENABLE_WAYLAND="$WL"  # 1 = native Wayland, 0 = XWayland
  export SteamGameId="$APPID" SteamAppId="$APPID"
  # Global environment values are defaults: a per-game value already set is left alone.
  if [ -n "$GENV" ]; then
    for _pair in $GENV; do
      _k=${_pair%%=*}; _v=${_pair#*=}
      [ "$_k" = "$_pair" ] && continue          # not a KEY=VALUE token
      eval "_cur=\${$_k+set}"
      [ "${_cur:-}" = set ] || export "$_k=$_v"
      unset _cur
    done
  fi
  # The resolved list is joined to a PROTON_ENABLE_HIDRAW the game or global environment carries.
  if [ -n "$HIDRAW" ]; then
    case "${PROTON_ENABLE_HIDRAW:-}" in
      "") export PROTON_ENABLE_HIDRAW="$HIDRAW" ;;
      1)  ;;
      *)  if [ "$HIDRAW" = 1 ]; then export PROTON_ENABLE_HIDRAW=1
          else export PROTON_ENABLE_HIDRAW="$PROTON_ENABLE_HIDRAW,$HIDRAW"; fi ;;
    esac
  fi
  # The frame limit goes last: DXVK applies what follows [steamwebhelper.exe] to that program only.
  if [ -n "${WINSTEAM_CEF_DXVK_CONFIG:-}" ]; then
    export DXVK_CONFIG="${DXVK_CONFIG:+$DXVK_CONFIG;}$WINSTEAM_CEF_DXVK_CONFIG"
  fi
  # GameMode registers whatever preloads its library: the entry point and what it starts, nothing earlier.
  if [ -n "${WINSTEAM_GAME_PRELOAD:-}" ]; then
    set -- env "LD_PRELOAD=${LD_PRELOAD:+$LD_PRELOAD:}$WINSTEAM_GAME_PRELOAD"
  else
    set --
  fi
  n=0
  while [ $n -lt 6 ]; do
    n=$((n+1))
    "$@" "$RT/_v2-entry-point" --verb=waitforexitandrun -- \
      "$TOOL/proton" waitforexitandrun \
      "C:\\Program Files (x86)\\Steam\\steam.exe" $CEF
    rc=$?; echo "ITER=$n RC=$rc"
    [ $rc -ne 42 ] && break
    # A stop cannot signal this shell, so it leaves a mark: the client it is ending is not started again.
    [ -e "$MARK" ] && break
  done
' "$S" "$PREFIX" "$TOOL" "$CLIENT_ARGS" "$WINSTEAM_APPID" \
     "$WINSTEAM_WAYLAND" "$HIDRAW_LIST" "$WINSTEAM_GLOBAL_ENV" "$RT" \
     "$WINSTEAM_STOP_MARK" >"$LOG" 2>&1

[ "$(cat "$WINSTEAM_WRAPPER_PID_FILE" 2>/dev/null)" = "$$" ] &&
    rm -f "$WINSTEAM_WRAPPER_PID_FILE"
echo "exited"
