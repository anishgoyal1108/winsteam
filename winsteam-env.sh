#!/bin/sh
# Resolve every machine-specific path once; source this file, do not execute it.

# WINSTEAM_HOME comes from where the scripts are, so the tree can be moved anywhere.
if [ -z "${WINSTEAM_HOME:-}" ]; then
    _src=$0
    # When sourced, $0 is the *caller*; prefer that caller's directory.
    WINSTEAM_HOME=$(CDPATH= cd -- "$(dirname -- "$_src")" && pwd -P)
fi
export WINSTEAM_HOME

# One interpreter for every script and helper: the environment's, the install's own, then the system's.
if [ -z "${WINSTEAM_PYTHON:-}" ]; then
    if [ -x "$WINSTEAM_HOME/venv/bin/python3" ]; then
        WINSTEAM_PYTHON="$WINSTEAM_HOME/venv/bin/python3"
    elif [ -x "$WINSTEAM_HOME/python/bin/python3" ]; then
        WINSTEAM_PYTHON="$WINSTEAM_HOME/python/bin/python3"
    else
        WINSTEAM_PYTHON=python3
    fi
fi
export WINSTEAM_PYTHON
# Asked once per process tree; an interpreter that does not answer is left to the script that needs it.
if [ "${WINSTEAM_PYTHON_CHECKED:-}" != "$WINSTEAM_PYTHON" ]; then
    _ws_py=$("$WINSTEAM_PYTHON" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null) \
        || _ws_py=""
    case "$_ws_py" in
        [0-9]*.[0-9]*)
            if [ "${_ws_py%%.*}" -lt 3 ] 2>/dev/null \
               || { [ "${_ws_py%%.*}" -eq 3 ] && [ "${_ws_py#*.}" -lt 10 ]; } 2>/dev/null; then
                echo "WinSteam needs Python 3.10 or newer; $WINSTEAM_PYTHON is Python $_ws_py" >&2
                exit 1
            fi
            WINSTEAM_PYTHON_CHECKED=$WINSTEAM_PYTHON
            export WINSTEAM_PYTHON_CHECKED ;;
    esac
    unset _ws_py
fi
# A command wrapper asks for the interpreter and nothing else of this file.
if [ "${WINSTEAM_ENV_ONLY:-}" = python ]; then
    unset WINSTEAM_ENV_ONLY
    return 0
fi

# The route that installed this copy, from the word it left in the folder; empty for a checkout.
WINSTEAM_INSTALL_KIND=""
if [ -r "$WINSTEAM_HOME/.winsteam-install" ]; then
    read -r WINSTEAM_INSTALL_KIND < "$WINSTEAM_HOME/.winsteam-install" || :
    case "$WINSTEAM_INSTALL_KIND" in
        installer|appimage|pacman|rpm|deb) ;;
        *) WINSTEAM_INSTALL_KIND="" ;;
    esac
fi

WINSTEAM_CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/winsteam"
WINSTEAM_CONFIG="${WINSTEAM_CONFIG:-$WINSTEAM_CONFIG_DIR/config}"
if [ -r "$WINSTEAM_CONFIG" ]; then
    # Parsed as env.load_config does: the environment beats the file, a later line an earlier one.
    _bom=$(printf '\357\273\277')
    _file_keys=" "
    while IFS= read -r _line || [ -n "$_line" ]; do
        [ -n "$_bom" ] && { _line=${_line#"$_bom"}; _bom=; }
        case "$_line" in *=*) ;; *) continue ;; esac
        _k=${_line%%=*}
        _v=${_line#*=}
        _k=${_k#"${_k%%[![:space:]]*}"}
        _k=${_k%"${_k##*[![:space:]]}"}
        _v=${_v#"${_v%%[![:space:]]*}"}
        _v=${_v%"${_v##*[![:space:]]}"}
        case "$_k" in
            ''|\#*) continue ;;
            WINSTEAM_*)
                # The test below evaluates the key, so a key outside [A-Za-z0-9_] is rejected.
                case "$_k" in *[!A-Za-z0-9_]*) continue ;; esac
                case "$_file_keys" in
                    *" $_k "*) export "$_k=$_v" ;;
                    *)
                        if [ -z "$(eval "printf '%s' \"\${$_k:-}\"")" ]; then
                            export "$_k=$_v"
                            _file_keys="$_file_keys$_k "
                        fi ;;
                esac ;;
        esac
    done < "$WINSTEAM_CONFIG"
    unset _bom _file_keys _line _k _v
fi

# Record the build to use as the WINSTEAM_TOOL line of the config file.
winsteam_record_tool() {
    _rt_cfg="${WINSTEAM_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/winsteam/config}"
    mkdir -p "$(dirname "$_rt_cfg")" 2>/dev/null
    if [ -f "$_rt_cfg" ] && grep -q "^WINSTEAM_TOOL=" "$_rt_cfg" 2>/dev/null; then
        sed -i "s|^WINSTEAM_TOOL=.*|WINSTEAM_TOOL=$1|" "$_rt_cfg"
    else
        if [ -s "$_rt_cfg" ] && [ -n "$(tail -c 1 "$_rt_cfg")" ]; then
            printf '\n' >> "$_rt_cfg" || return 1
        fi
        printf 'WINSTEAM_TOOL=%s\n' "$1" >> "$_rt_cfg"
    fi
}

: "${WINSTEAM_STATE:=${XDG_STATE_HOME:-$HOME/.local/state}/winsteam}"
: "${WINSTEAM_LOG_DIR:=$WINSTEAM_STATE/logs}"
: "${WINSTEAM_CACHE:=${XDG_CACHE_HOME:-$HOME/.cache}/winsteam}"
export WINSTEAM_STATE WINSTEAM_LOG_DIR WINSTEAM_CACHE

: "${WINSTEAM_FLATPAK_APP:=com.valvesoftware.Steam}"
# Whether Flatpak has the Steam app, read from its own folders; never without the flatpak command.
winsteam_flatpak_installed() {
    command -v flatpak >/dev/null 2>&1 || return 1
    [ -e "${FLATPAK_USER_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/flatpak}/app/$WINSTEAM_FLATPAK_APP/current" ] \
        || [ -e "${FLATPAK_SYSTEM_DIR:-/var/lib/flatpak}/app/$WINSTEAM_FLATPAK_APP/current" ]
}

# The Steam root is chosen by installed-game count, as _pick_steam_root() in winsteam/env.py does.
if [ -z "${WINSTEAM_STEAM_ROOT:-}" ]; then
    _ws_best=""; _ws_best_n=-2
    _ws_fp=0; winsteam_flatpak_installed && _ws_fp=1
    for _c in \
        ".var/app/com.valvesoftware.Steam/.local/share/Steam" \
        ".var/app/com.valvesoftware.Steam/data/Steam" \
        ".local/share/Steam" \
        ".steam/steam" \
        ".steam/root" \
        ".steam/debian-installation" \
        "snap/steam/common/.local/share/Steam"
    do
        # What an uninstalled Flatpak app left behind is not an installation.
        case "$_ws_fp:$_c" in 0:.var/app/*) continue ;; esac
        # Any one of these makes it an installation, as STEAM_ROOT_MARKERS in winsteam/env.py says.
        _ws_is=0
        for _ws_m in steamapps userdata config steam.sh; do
            [ -e "$HOME/$_c/$_ws_m" ] && _ws_is=1
        done
        [ "$_ws_is" = 1 ] || continue
        # An installation without a library counts below every one that has a library.
        _ws_n=-1
        [ -d "$HOME/$_c/steamapps" ] \
            && _ws_n=$(ls -1 "$HOME/$_c/steamapps"/*.acf 2>/dev/null | wc -l)
        if [ "$_ws_n" -gt "$_ws_best_n" ]; then
            _ws_best=$_c; _ws_best_n=$_ws_n
        fi
    done
    WINSTEAM_STEAM_ROOT=${_ws_best:+$HOME/$_ws_best}
    if [ -n "$_ws_best" ] \
       && _ws_real=$(CDPATH= cd -P -- "$WINSTEAM_STEAM_ROOT" 2>/dev/null && pwd -P); then
        # A Flatpak root that leads out of the app's folder keeps the spelling that says it is one.
        case "$_ws_best:$_ws_real" in
            .var/app/*:*/.var/app/*) WINSTEAM_STEAM_ROOT=$_ws_real ;;
            .var/app/*) ;;
            *) WINSTEAM_STEAM_ROOT=$_ws_real ;;
        esac
    fi
    unset _ws_best _ws_best_n _ws_n _ws_real _ws_fp _ws_m _ws_is
fi
export WINSTEAM_STEAM_ROOT

# Is Steam a Flatpak? Everything that must run *inside* the sandbox keys on this.
if [ -z "${WINSTEAM_FLATPAK:-}" ]; then
    # A root under /.var/app/ means the sandbox while the app is installed, as in winsteam/env.py.
    WINSTEAM_FLATPAK=0
    case "$WINSTEAM_STEAM_ROOT" in
        */.var/app/*) winsteam_flatpak_installed && WINSTEAM_FLATPAK=1 ;;
    esac
fi
export WINSTEAM_FLATPAK WINSTEAM_FLATPAK_APP

: "${WINSTEAM_COMPAT_DIR:=${WINSTEAM_STEAM_ROOT:+$WINSTEAM_STEAM_ROOT/compatibilitytools.d}}"
export WINSTEAM_COMPAT_DIR

# Default to the newest build carrying the marker patches/10-proton-native-steam.sh leaves.
if [ -z "${WINSTEAM_TOOL:-}" ]; then
    WINSTEAM_TOOL=$(ls -1t "$WINSTEAM_COMPAT_DIR" 2>/dev/null \
        | while read -r _d; do
              _p="$WINSTEAM_COMPAT_DIR/$_d/proton"
              [ -f "$_p" ] || continue
              grep -qE 'bypassing (the )?builtin steam\.exe stub' "$_p" 2>/dev/null \
                  && { printf '%s\n' "$_d"; break; }
          done)
fi
# Nothing patched: fall back to any build, so the tooling can still report what is wrong.
if [ -z "${WINSTEAM_TOOL:-}" ]; then
    WINSTEAM_TOOL=$(ls -1t "$WINSTEAM_COMPAT_DIR" 2>/dev/null \
        | while read -r _d; do
              [ -f "$WINSTEAM_COMPAT_DIR/$_d/proton" ] && { printf '%s\n' "$_d"; break; }
          done)
fi
export WINSTEAM_TOOL
# The folder of the configured build, or empty without one.
winsteam_tool_dir() {
    if [ -n "$WINSTEAM_COMPAT_DIR" ] && [ -n "$WINSTEAM_TOOL" ]; then
        printf '%s' "$WINSTEAM_COMPAT_DIR/$WINSTEAM_TOOL"
    fi
}
WINSTEAM_TOOL_DIR=$(winsteam_tool_dir)
export WINSTEAM_TOOL_DIR

# The runtime is the one the build names in toolmanifest.vdf, mapped by steam-runtimes.tsv.
winsteam_runtime_asked() {
    sed -n 's/.*"require_tool_appid"[[:space:]]*"\([0-9][0-9]*\)".*/\1/p' \
        "$1/toolmanifest.vdf" 2>/dev/null | head -1
}
winsteam_runtime_row() {
    awk -F'\t' -v want="$1" '
        /^[[:space:]]*(#|$)/ { next }
        first == "" { first = $0 }
        $1 == want { print; found = 1; exit }
        END { if (!found && first != "") print first }' \
        "${WINSTEAM_RUNTIME_TABLE:-$WINSTEAM_HOME/patches/steam-runtimes.tsv}" \
        2>/dev/null
}
WINSTEAM_RUNTIME_ASKED=$(winsteam_runtime_asked "$WINSTEAM_TOOL_DIR")
_ws_rt=$(winsteam_runtime_row "$WINSTEAM_RUNTIME_ASKED")
_ws_tab=$(printf '\t')
WINSTEAM_RUNTIME_APPID=${_ws_rt%%"$_ws_tab"*}
_ws_rt=${_ws_rt#*"$_ws_tab"}
WINSTEAM_RUNTIME_NAME=${_ws_rt%%"$_ws_tab"*}
WINSTEAM_RUNTIME_SOURCE=${_ws_rt#*"$_ws_tab"}
unset _ws_rt _ws_tab
export WINSTEAM_RUNTIME_APPID WINSTEAM_RUNTIME_NAME WINSTEAM_RUNTIME_SOURCE \
       WINSTEAM_RUNTIME_ASKED
# A directory worked out here is worked out again in a child; one the user named is kept.
if [ -z "${WINSTEAM_RUNTIME_DIR:-}" ] \
   || [ "$WINSTEAM_RUNTIME_DIR" = "${WINSTEAM_RUNTIME_DIR_AUTO:-}" ]; then
    WINSTEAM_RUNTIME_DIR=${WINSTEAM_STEAM_ROOT:+$WINSTEAM_STEAM_ROOT/winsteam-runtime/$WINSTEAM_RUNTIME_NAME}
    WINSTEAM_RUNTIME_DIR_AUTO=$WINSTEAM_RUNTIME_DIR
fi
export WINSTEAM_RUNTIME_DIR WINSTEAM_RUNTIME_DIR_AUTO
# Linux Proton and runtime installs are kept in a library the Windows client does not scan.
: "${WINSTEAM_TOOLS_LIBRARY:=auto}"
case "$WINSTEAM_TOOLS_LIBRARY" in
    off)  WINSTEAM_TOOLS_LIBRARY_DIR= ;;
    auto) WINSTEAM_TOOLS_LIBRARY_DIR=${WINSTEAM_STEAM_ROOT:+$(dirname "$WINSTEAM_STEAM_ROOT")/SteamLinuxTools} ;;
    *)    WINSTEAM_TOOLS_LIBRARY_DIR=$WINSTEAM_TOOLS_LIBRARY ;;
esac
export WINSTEAM_TOOLS_LIBRARY WINSTEAM_TOOLS_LIBRARY_DIR

# The runtime copy of the Linux client: in the library, or in the tools library once moved.
WINSTEAM_LIBRARY_RUNTIME_DIR=${WINSTEAM_STEAM_ROOT:+$WINSTEAM_STEAM_ROOT/steamapps/common/$WINSTEAM_RUNTIME_NAME}
if [ ! -d "$WINSTEAM_LIBRARY_RUNTIME_DIR" ] && [ -n "$WINSTEAM_TOOLS_LIBRARY_DIR" ] \
   && [ -d "$WINSTEAM_TOOLS_LIBRARY_DIR/steamapps/common/$WINSTEAM_RUNTIME_NAME" ]; then
    WINSTEAM_LIBRARY_RUNTIME_DIR="$WINSTEAM_TOOLS_LIBRARY_DIR/steamapps/common/$WINSTEAM_RUNTIME_NAME"
fi
export WINSTEAM_LIBRARY_RUNTIME_DIR

# Healthy means the entry point, its launcher and a non-empty platform image all exist.
winsteam_runtime_healthy() {
    [ -f "$1/_v2-entry-point" ] || return 1
    [ -x "$1/pressure-vessel/bin/pressure-vessel-wrap" ] || return 1
    for _rt in "$1"/*_platform_*; do
        [ -f "$_rt/usr-mtree.txt.gz" ] || continue
        for _rf in "$_rt"/files/*; do
            [ -e "$_rf" ] && return 0
            break
        done
    done
    return 1
}

# Decided at call time, because winsteam-runtime.sh may have installed the private copy since.
winsteam_runtime_dir() {
    if winsteam_runtime_healthy "$WINSTEAM_RUNTIME_DIR"; then
        printf '%s' "$WINSTEAM_RUNTIME_DIR"
    else
        printf '%s' "$WINSTEAM_LIBRARY_RUNTIME_DIR"
    fi
}

# The directory name needs digits, or protonfixes fails to read an app id from the path.
: "${WINSTEAM_APPID:=9999998}"
: "${WINSTEAM_PREFIX_ROOT:=$WINSTEAM_STATE/prefix-$WINSTEAM_APPID}"
export WINSTEAM_APPID WINSTEAM_PREFIX_ROOT
WINSTEAM_PREFIX="$WINSTEAM_PREFIX_ROOT/pfx"
WINSTEAM_STEAM_DIR="$WINSTEAM_PREFIX/drive_c/Program Files (x86)/Steam"
export WINSTEAM_PREFIX WINSTEAM_STEAM_DIR
# The pid of the run-winsteam-safe.sh that serves this prefix, kept beside the prefix.
WINSTEAM_WRAPPER_PID_FILE="${WINSTEAM_PREFIX_ROOT%/}.wrapper-pid"
export WINSTEAM_WRAPPER_PID_FILE
# Left by winsteam-stop.sh inside the prefix folder, the one place a sandboxed wrapper loop sees too.
WINSTEAM_STOP_MARK="$WINSTEAM_PREFIX_ROOT/winsteam-stopping"

# Only a steam.exe whose environment names this prefix counts, not a Steam in another prefix.
client_running() {
    _cr_root=${WINSTEAM_PREFIX_ROOT%/}
    _cr_pfx=${WINSTEAM_PREFIX%/}
    for _cr_p in $(pgrep -x steam.exe 2>/dev/null); do
        _cr_e="/proc/$_cr_p/environ"
        grep -zFqx "WINEPREFIX=$_cr_pfx" "$_cr_e" 2>/dev/null && return 0
        grep -zFqx "WINEPREFIX=$_cr_pfx/" "$_cr_e" 2>/dev/null && return 0
        grep -zFqx "STEAM_COMPAT_DATA_PATH=$_cr_root" "$_cr_e" 2>/dev/null && return 0
        grep -zFqx "STEAM_COMPAT_DATA_PATH=$_cr_root/" "$_cr_e" 2>/dev/null && return 0
    done
    return 1
}

# Record which game the session was started for and with which settings, or clear both for the client alone.
winsteam_note_session() {
    mkdir -p "$WINSTEAM_STATE" 2>/dev/null
    if [ -n "${1:-}" ]; then
        printf '%s' "$1" > "$WINSTEAM_STATE/session-appid"
    else
        rm -f "$WINSTEAM_STATE/session-appid"
    fi
    # A start that names no settings leaves none on file, so the next launch asks.
    if [ -n "${1:-}" ] && [ -n "${2:-}" ]; then
        printf '%s\n' "$2" > "$WINSTEAM_STATE/session-fingerprint"
    else
        rm -f "$WINSTEAM_STATE/session-fingerprint"
    fi
}

# Replace the appcache link Proton makes with a directory, so the Linux client cache stays apart.
winsteam_own_appcache() {
    _oa="$WINSTEAM_STEAM_DIR/appcache"
    [ -d "$WINSTEAM_STEAM_DIR" ] || return 0
    if [ -L "$_oa" ]; then
        rm -f "$_oa" || return 1
    fi
    [ -d "$_oa" ] || mkdir "$_oa"
}

# WINSTEAM_HIDRAW is empty by default: 1 would turn every HID device into raw HID.
: "${WINSTEAM_HIDRAW:=}"
: "${WINSTEAM_HIDRAW_AUTO:=1}"
: "${WINSTEAM_WAYLAND:=1}"
: "${WINSTEAM_GLOBAL_ENV:=}"
: "${WINSTEAM_CEF_MODE:=software}"
# The retired values auto and unmanaged are read as software and gpu.
case "$WINSTEAM_CEF_MODE" in
    auto) WINSTEAM_CEF_MODE=software ;;
    unmanaged) WINSTEAM_CEF_MODE=gpu ;;
esac
: "${WINSTEAM_CEF_GPU:=}"
export WINSTEAM_HIDRAW WINSTEAM_HIDRAW_AUTO WINSTEAM_WAYLAND WINSTEAM_GLOBAL_ENV
export WINSTEAM_CEF_MODE WINSTEAM_CEF_GPU

# LD_PRELOAD is set with --env, inside the sandbox only, so the flatpak helpers do not preload it.
winsteam_flatpak_run() {
    if [ -n "${LD_PRELOAD:-}" ]; then
        LD_PRELOAD= flatpak run --env=LD_PRELOAD="$LD_PRELOAD" \
            --command=sh "$WINSTEAM_FLATPAK_APP" "$@"
    else
        flatpak run --command=sh "$WINSTEAM_FLATPAK_APP" "$@"
    fi
}

# Reads 1 where Ubuntu's AppArmor refuses user namespaces to every program it has no profile for.
WINSTEAM_USERNS_SWITCH="${WINSTEAM_BWRAP_ROOT:-}/proc/sys/kernel/apparmor_restrict_unprivileged_userns"
winsteam_userns_restricted() {
    _ws_restricts=""
    # The value decides, not what read returns: dash meets the end of this file before a newline.
    [ -r "$WINSTEAM_USERNS_SWITCH" ] && read -r _ws_restricts < "$WINSTEAM_USERNS_SWITCH"
    [ "$_ws_restricts" = 1 ]
}
# The distribution's bubblewrap, which has a profile there; the runtime's own copy has none.
WINSTEAM_HOST_BWRAP="${WINSTEAM_BWRAP_ROOT:-}/usr/bin/bwrap"

# A runtime started on the host is told to use it there, unless the user named one.
winsteam_runtime_bwrap() {
    [ -z "${PRESSURE_VESSEL_BWRAP:-}" ] || return 0
    winsteam_userns_restricted || return 0
    [ -x "$WINSTEAM_HOST_BWRAP" ] || return 0
    export PRESSURE_VESSEL_BWRAP="$WINSTEAM_HOST_BWRAP"
}

winsteam_run_shell() {
    _ws_script=$1; shift
    if [ "${WINSTEAM_FLATPAK:-0}" = 1 ]; then
        winsteam_flatpak_run -c "$_ws_script" _ "$@"
    else
        winsteam_runtime_bwrap
        # From the home folder: the container cannot enter the caller's when that is under /usr.
        ( cd -- "$HOME" 2>/dev/null; exec sh -c "$_ws_script" _ "$@" )
    fi
}

winsteam_exec_shell() {
    _ws_script=$1; shift
    if [ "${WINSTEAM_FLATPAK:-0}" = 1 ]; then
        # Not winsteam_flatpak_run: exec must replace this process, which a function cannot do.
        if [ -n "${LD_PRELOAD:-}" ]; then
            exec env LD_PRELOAD= flatpak run --env=LD_PRELOAD="$LD_PRELOAD" \
                --command=sh "$WINSTEAM_FLATPAK_APP" -c "$_ws_script" _ "$@"
        else
            exec flatpak run --command=sh "$WINSTEAM_FLATPAK_APP" \
                -c "$_ws_script" _ "$@"
        fi
    else
        winsteam_runtime_bwrap
        cd -- "$HOME" 2>/dev/null
        exec sh -c "$_ws_script" _ "$@"
    fi
}

# Per-game settings: the config directory, or a file beside the scripts when only that exists.
if [ -z "${WINSTEAM_GAMES_CONF:-}" ]; then
    _ws_xdg="${XDG_CONFIG_HOME:-$HOME/.config}/winsteam/games.conf"
    if [ ! -f "$_ws_xdg" ] && [ -f "$WINSTEAM_HOME/winsteam-games.conf" ]; then
        WINSTEAM_GAMES_CONF="$WINSTEAM_HOME/winsteam-games.conf"
    else
        WINSTEAM_GAMES_CONF="$_ws_xdg"
    fi
    unset _ws_xdg
fi
export WINSTEAM_GAMES_CONF

# Colon-separated host paths; each becomes its own drive letter inside the prefix.
: "${WINSTEAM_LIBRARIES:=}"
export WINSTEAM_LIBRARIES

# A folder's path with every link followed; the path as given when it cannot be entered.
winsteam_physical() {
    { [ -n "$1" ] && (CDPATH= cd -P -- "$1" 2>/dev/null && pwd -P); } || printf '%s\n' "$1"
}

# Every library to mount, one per line: the detected install first, then the added ones.
winsteam_library_list() {
    [ -n "${WINSTEAM_STEAM_ROOT:-}" ] && printf '%s\n' "$WINSTEAM_STEAM_ROOT"
    [ -n "$WINSTEAM_LIBRARIES" ] || return 0
    _ll_seen=$(winsteam_physical "${WINSTEAM_STEAM_ROOT:-}")
    # The trailing newline matters: without it read drops the last entry.
    printf '%s\n' "$WINSTEAM_LIBRARIES" | tr ':' '\n' | while IFS= read -r _l; do
        [ -n "$_l" ] || continue
        # A folder named twice, or the root by another name, is listed once.
        _ll_real=$(winsteam_physical "$_l")
        case "
$_ll_seen
" in *"
$_ll_real
"*) continue ;; esac
        # The Linux-only tools library is never the Windows client's.
        [ -e "$_l/.winsteam-linux-tools" ] && continue
        _ll_seen="$_ll_seen
$_ll_real"
        printf '%s\n' "$_l"
    done
}

: "${WINSTEAM_REPO:=nanomatters/proton-salkim}"
export WINSTEAM_REPO

# Overridable as a pair, so a mirror or a file:// directory can stand in for API and downloads.
: "${WINSTEAM_GITHUB_API:=https://api.github.com}"
: "${WINSTEAM_GITHUB:=https://github.com}"
export WINSTEAM_GITHUB_API WINSTEAM_GITHUB

# The WinSteam repository, where its releases are published; a fork points this at itself.
: "${WINSTEAM_SELF_REPO:=anishgoyal1108/winsteam}"
export WINSTEAM_SELF_REPO

# Where a newer compatibility index is read from; off turns the fetch off.
: "${WINSTEAM_COMPAT_INDEX_URL:=$WINSTEAM_GITHUB/$WINSTEAM_SELF_REPO/raw/HEAD/patches/compat-index.json}"
export WINSTEAM_COMPAT_INDEX_URL

# One Exec= word, quoted by the desktop entry rules when it holds a character they reserve.
winsteam_desktop_word() {
    case "$1" in
        *[!A-Za-z0-9_./:@+,=-]*)
            printf '"%s"' "$(printf '%s' "$1" \
                | sed -e 's/["`$\\]/\\&/g' -e 's/\\/\\\\/g' -e 's/%/%%/g')" ;;
        *) printf '%s' "$1" ;;
    esac
}

# The TryExec line of an entry that runs FILE: a desktop then hides the entry once FILE is gone.
winsteam_tryexec_line() {
    # No line for a file that cannot be run now, or the entry would be hidden while it works.
    [ -x "$1" ] || return 0
    case "$1" in
        *"
"*) return 0 ;;
    esac
    printf 'TryExec=%s\n' "$(printf '%s' "$1" | sed 's/\\/\\\\/g')"
}

winsteam_env_dump() {
    for _v in WINSTEAM_HOME WINSTEAM_CONFIG WINSTEAM_STATE WINSTEAM_LOG_DIR \
              WINSTEAM_CACHE WINSTEAM_STEAM_ROOT WINSTEAM_FLATPAK \
              WINSTEAM_COMPAT_DIR WINSTEAM_TOOL WINSTEAM_TOOL_DIR \
              WINSTEAM_RUNTIME_DIR \
              WINSTEAM_APPID WINSTEAM_PREFIX WINSTEAM_REPO \
              WINSTEAM_SELF_REPO WINSTEAM_COMPAT_INDEX_URL \
              WINSTEAM_HIDRAW WINSTEAM_HIDRAW_AUTO \
              WINSTEAM_WAYLAND WINSTEAM_GLOBAL_ENV \
              WINSTEAM_CEF_MODE WINSTEAM_CEF_GPU \
              WINSTEAM_LIBRARIES WINSTEAM_TOOLS_LIBRARY_DIR; do
        eval "printf '  %-22s %s\n' \"\$_v\" \"\$$_v\""
    done
}
