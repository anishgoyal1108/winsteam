#!/bin/sh
# winsteam-env.sh: resolve every machine-specific path once, for all the
# Windows-Steam tooling. Source it; do not execute it.
#
#   . "$(dirname "$0")/winsteam-env.sh"
#
# Nothing here is hardcoded to one user or one install. Each value is taken
# from, in order: an existing environment variable, the config file, then an
# auto-detected default. That means the same scripts work for another user, a
# native (non-Flatpak) Steam, a different prefix location, or a differently
# named compatibility tool, without editing any script.
#
# Config file (optional), simple KEY=VALUE lines:
#   ${XDG_CONFIG_HOME:-$HOME/.config}/winsteam/config

# --- where the tooling itself lives -----------------------------------------
# Resolved from this file's own location, so the tree can be moved anywhere.
if [ -z "${WINSTEAM_HOME:-}" ]; then
    _src=$0
    # When sourced, $0 is the *caller*; prefer that caller's directory.
    WINSTEAM_HOME=$(CDPATH= cd -- "$(dirname -- "$_src")" && pwd -P)
fi
export WINSTEAM_HOME

WINSTEAM_CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/winsteam"
WINSTEAM_CONFIG="${WINSTEAM_CONFIG:-$WINSTEAM_CONFIG_DIR/config}"
if [ -r "$WINSTEAM_CONFIG" ]; then
    # Read as env.load_config reads it: KEY=VALUE lines, split at the first
    # "=", the key and the value stripped of spaces, a BOM before the first
    # line dropped, comments and lines without "=" skipped, and a later
    # line beating an earlier one. A variable the environment already set
    # beats every line of the file; _file_keys holds the keys the file set,
    # so a later line can replace those and only those.
    # "|| [ -n "$_line" ]": a last line with no line break after it is still
    # a line. `read` returns non-zero for it, having filled the variable, and
    # without this the loop would end one setting early (a file written by
    # hand, or restored from elsewhere). The whole line is read and split
    # here because `read` with IFS="=" drops a "=" the value ends with.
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
                # The "already set?" test below evaluates the key, so a key
                # with anything but [A-Za-z0-9_] (e.g. from a restored config
                # carrying WINSTEAM_x:-}"$(cmd)") could run a command. Reject
                # those keys rather than trust the file.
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

# Write the build to use into the config file, the line every script and the
# launcher resolve WINSTEAM_TOOL from: an existing line is replaced, otherwise
# one is added. A file whose last line has no line break gets one first, or
# the key would be glued to that line and neither would be read.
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

# --- state, logs, cache ------------------------------------------------------
: "${WINSTEAM_STATE:=${XDG_STATE_HOME:-$HOME/.local/state}/winsteam}"
: "${WINSTEAM_LOG_DIR:=$WINSTEAM_STATE/logs}"
: "${WINSTEAM_CACHE:=${XDG_CACHE_HOME:-$HOME/.cache}/winsteam}"
export WINSTEAM_STATE WINSTEAM_LOG_DIR WINSTEAM_CACHE

# --- the Steam library root --------------------------------------------------
# Chosen by installed-game count, not by preferring one packaging over the
# other: a leftover Flatpak must not win over a real native install. An explicit
# WINSTEAM_STEAM_ROOT always wins; the fixed order only breaks ties. Kept
# equivalent to _pick_steam_root() in winsteam/env.py, because the shell and
# Python disagreeing here would make every derived path disagree too.
# Empty, not unset, when none is found: every script that sources this file
# runs under `set -u`, and the folders below are empty then too (env.py has
# None for each). The scripts that write into one of them stop first.
if [ -z "${WINSTEAM_STEAM_ROOT:-}" ]; then
    _ws_best=""; _ws_best_n=-1
    for _c in \
        "$HOME/.var/app/com.valvesoftware.Steam/.local/share/Steam" \
        "$HOME/.var/app/com.valvesoftware.Steam/data/Steam" \
        "$HOME/.local/share/Steam" \
        "$HOME/.steam/steam"
    do
        [ -d "$_c/steamapps" ] || continue
        _ws_n=$(ls -1 "$_c/steamapps"/*.acf 2>/dev/null | wc -l)
        if [ "$_ws_n" -gt "$_ws_best_n" ]; then
            _ws_best=$_c; _ws_best_n=$_ws_n
        fi
    done
    WINSTEAM_STEAM_ROOT=$_ws_best
    unset _ws_best _ws_best_n _ws_n
fi
export WINSTEAM_STEAM_ROOT

# Is Steam a Flatpak? Everything that must run *inside* the sandbox keys on this.
if [ -z "${WINSTEAM_FLATPAK:-}" ]; then
    # Any path inside a Flatpak's per-app data directory means the sandbox.
    # Matched on /.var/app/ rather than on one app id under $HOME, so a Steam
    # installed under a different id, or a home directory somewhere unusual,
    # is still recognised -- and so this agrees with winsteam/env.py, which
    # applies the same rule.
    case "$WINSTEAM_STEAM_ROOT" in
        */.var/app/*) WINSTEAM_FLATPAK=1 ;;
        *) WINSTEAM_FLATPAK=0 ;;
    esac
fi
: "${WINSTEAM_FLATPAK_APP:=com.valvesoftware.Steam}"
export WINSTEAM_FLATPAK WINSTEAM_FLATPAK_APP

: "${WINSTEAM_COMPAT_DIR:=${WINSTEAM_STEAM_ROOT:+$WINSTEAM_STEAM_ROOT/compatibilitytools.d}}"
export WINSTEAM_COMPAT_DIR

# --- the compatibility tool (the wineland build) -----------------------------
# Default to the newest install that looks like a wineland build, so a fresh
# machine works before anything is configured.
# Prefer a build that has been patched for WinSteam. Any proton script will
# start, but only a patched one bypasses the steam.exe stub, so picking the
# newest directory that merely looks like a compat tool can silently select a
# stock build that cannot run the Windows client at all.
#
# "Patched" is the marker patches/10-proton-native-steam.sh leaves, the same
# expression its own check uses. The string PROTON_NATIVE_STEAM is not one:
# stock proton-salkim and proton-cachyos ship that variable, so every
# unpatched build contains it.
if [ -z "${WINSTEAM_TOOL:-}" ]; then
    WINSTEAM_TOOL=$(ls -1t "$WINSTEAM_COMPAT_DIR" 2>/dev/null \
        | while read -r _d; do
              _p="$WINSTEAM_COMPAT_DIR/$_d/proton"
              [ -f "$_p" ] || continue
              grep -qE 'bypassing (the )?builtin steam\.exe stub' "$_p" 2>/dev/null \
                  && { printf '%s\n' "$_d"; break; }
          done)
fi
# Nothing patched: fall back to any compat tool, so the tooling can still
# report what is wrong instead of pointing at a directory that does not exist.
if [ -z "${WINSTEAM_TOOL:-}" ]; then
    WINSTEAM_TOOL=$(ls -1t "$WINSTEAM_COMPAT_DIR" 2>/dev/null \
        | while read -r _d; do
              [ -f "$WINSTEAM_COMPAT_DIR/$_d/proton" ] && { printf '%s\n' "$_d"; break; }
          done)
fi
export WINSTEAM_TOOL
# The build's folder, or empty without a build: the compat folder itself is
# not one (env.py has tool_dir None then). Setup derives it again once it has
# moved the compat folder.
winsteam_tool_dir() {
    if [ -n "$WINSTEAM_COMPAT_DIR" ] && [ -n "$WINSTEAM_TOOL" ]; then
        printf '%s' "$WINSTEAM_COMPAT_DIR/$WINSTEAM_TOOL"
    fi
}
WINSTEAM_TOOL_DIR=$(winsteam_tool_dir)
export WINSTEAM_TOOL_DIR

# --- the Steam Linux Runtime -------------------------------------------------
# Proton starts through the runtime's _v2-entry-point. WinSteam keeps its own
# copy (winsteam-runtime.sh says why: the Windows client deletes the library's
# whenever the runtime is updated) and falls back to the library's only while
# the private one does not exist yet. Inside the Steam directory, not under
# the state directory: it has to be visible from Steam's Flatpak sandbox.
#
# WHICH runtime is the configured build's to say, not this file's. A Proton
# build names the runtime it starts through in its toolmanifest.vdf
# ("require_tool_appid"), and patches/steam-runtimes.tsv maps that app id to
# the directory Steam installs it in and to where Valve publishes it. The
# table's first row answers for a build with no readable manifest, and for
# one that asks for a runtime the table does not list; WINSTEAM_RUNTIME_ASKED
# keeps the app id the build named, so winsteam-runtime.sh can say when the
# two differ.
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
# Exported, so a child process inherits it: a directory this file worked out
# itself is worked out again there, because the child may be configured for
# another build (winsteam-update.sh makes sure of the runtime right after it
# has installed one). A directory the user named is kept as it is.
if [ -z "${WINSTEAM_RUNTIME_DIR:-}" ] \
   || [ "$WINSTEAM_RUNTIME_DIR" = "${WINSTEAM_RUNTIME_DIR_AUTO:-}" ]; then
    WINSTEAM_RUNTIME_DIR=${WINSTEAM_STEAM_ROOT:+$WINSTEAM_STEAM_ROOT/winsteam-runtime/$WINSTEAM_RUNTIME_NAME}
    WINSTEAM_RUNTIME_DIR_AUTO=$WINSTEAM_RUNTIME_DIR
fi
export WINSTEAM_RUNTIME_DIR WINSTEAM_RUNTIME_DIR_AUTO
# --- Linux Steam's tools --------------------------------------------------------
# The Windows client removes or half-updates the Linux client's Proton and
# runtime installs when it finds them in a library it scans. WinSteam moves
# them into a library folder only the Linux client is told about
# (winsteam/tools_library.py; winsteam_tools_library.py does it before each
# start of the Windows client).
#   WINSTEAM_TOOLS_LIBRARY   auto: beside the Steam folder; off: never; or
#                            the folder itself
# The directory is worked out here every time and never taken from a parent
# process: the parent may have been configured for another Steam folder.
: "${WINSTEAM_TOOLS_LIBRARY:=auto}"
case "$WINSTEAM_TOOLS_LIBRARY" in
    off)  WINSTEAM_TOOLS_LIBRARY_DIR= ;;
    auto) WINSTEAM_TOOLS_LIBRARY_DIR=${WINSTEAM_STEAM_ROOT:+$(dirname "$WINSTEAM_STEAM_ROOT")/SteamLinuxTools} ;;
    *)    WINSTEAM_TOOLS_LIBRARY_DIR=$WINSTEAM_TOOLS_LIBRARY ;;
esac
export WINSTEAM_TOOLS_LIBRARY WINSTEAM_TOOLS_LIBRARY_DIR

# The Linux client's own copy of the runtime: in the library, or in the tools
# library once it has been moved there.
WINSTEAM_LIBRARY_RUNTIME_DIR=${WINSTEAM_STEAM_ROOT:+$WINSTEAM_STEAM_ROOT/steamapps/common/$WINSTEAM_RUNTIME_NAME}
if [ ! -d "$WINSTEAM_LIBRARY_RUNTIME_DIR" ] && [ -n "$WINSTEAM_TOOLS_LIBRARY_DIR" ] \
   && [ -d "$WINSTEAM_TOOLS_LIBRARY_DIR/steamapps/common/$WINSTEAM_RUNTIME_NAME" ]; then
    WINSTEAM_LIBRARY_RUNTIME_DIR="$WINSTEAM_TOOLS_LIBRARY_DIR/steamapps/common/$WINSTEAM_RUNTIME_NAME"
fi
export WINSTEAM_LIBRARY_RUNTIME_DIR

# A runtime that can actually start something: the entry point, the launcher
# it execs, and a platform image (its file manifest plus a non-empty content
# store; the runtime unpacks that into var/ itself on first use). A directory
# the Windows client emptied still exists and still holds subdirectories, so
# "is it there" proves nothing.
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

# The runtime directory a launch goes through, decided at call time because
# winsteam-runtime.sh may have installed the private copy since this was
# sourced. Prints the library path when neither works, so the error a caller
# reports names a real place to look.
winsteam_runtime_dir() {
    if winsteam_runtime_healthy "$WINSTEAM_RUNTIME_DIR"; then
        printf '%s' "$WINSTEAM_RUNTIME_DIR"
    else
        printf '%s' "$WINSTEAM_LIBRARY_RUNTIME_DIR"
    fi
}

# --- the wine prefix ---------------------------------------------------------
# The directory name must contain digits or protonfixes raises IndexError when
# it tries to read an app id out of the path, hence the numeric suffix.
: "${WINSTEAM_APPID:=9999998}"
: "${WINSTEAM_PREFIX_ROOT:=$WINSTEAM_STATE/prefix-$WINSTEAM_APPID}"
export WINSTEAM_APPID WINSTEAM_PREFIX_ROOT
WINSTEAM_PREFIX="$WINSTEAM_PREFIX_ROOT/pfx"
WINSTEAM_STEAM_DIR="$WINSTEAM_PREFIX/drive_c/Program Files (x86)/Steam"
export WINSTEAM_PREFIX WINSTEAM_STEAM_DIR
# The pid of the run-winsteam-safe.sh that serves this prefix, beside the
# prefix rather than in it (the prefix may not exist yet when the wrapper
# starts). winsteam-stop.sh stops the wrapper this names, and not the wrappers
# of other prefixes.
WINSTEAM_WRAPPER_PID_FILE="${WINSTEAM_PREFIX_ROOT%/}.wrapper-pid"
export WINSTEAM_WRAPPER_PID_FILE

# Whether a Windows Steam client is running in OUR wine prefix. A bare
# `pgrep steam.exe` also matches a Steam in a different prefix (a plain
# ~/.wine install), which would refuse launches, drop forwarded URLs, skip
# library registration, and make a wait-for-exit loop spin forever on a
# foreign client that never exits. Membership is read from the process
# environment so only our own client counts.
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

# --- whose environment the session carries ------------------------------------
# A game inherits the environment of the client that starts it, so a session
# belongs to the game it was started for. $WINSTEAM_STATE/session-appid says
# which, and the launcher and winsteam-game.sh read it before a launch into a
# running client. Every client start goes through run-winsteam-safe.sh,
# which calls this with the game's appid, or with nothing for the client on
# its own: otherwise, after a game's session, a client started on its own
# (the launcher's button, the menu entry, a steam:// link, the wizard) would
# still read as that game's, and the same game would be launched into it
# without its settings.
winsteam_note_session() {
    mkdir -p "$WINSTEAM_STATE" 2>/dev/null
    if [ -n "${1:-}" ]; then
        printf '%s' "$1" > "$WINSTEAM_STATE/session-appid"
    else
        rm -f "$WINSTEAM_STATE/session-appid"
    fi
}

# --- the prefix's appcache is its own -----------------------------------------
# Whenever Proton creates a prefix it links <prefix>/.../Steam/appcache to the
# appcache of the Steam install it was told about
# (STEAM_COMPAT_CLIENT_INSTALL_PATH): its stand-in steam.exe is meant to share
# the Linux client's cache. WinSteam puts a real Windows client in that
# directory, and everything that then touches appcache goes through the link
# into the LINUX client's files. Valve's installer removes the appcache it
# finds: measured, the Linux client's whole appcache directory was
# gone after `SteamSetup.exe /S` in a new prefix, the link left dangling. And a
# Windows client that starts with the link in place keeps its cache in the
# Linux client's.
#
# So the link is replaced by a directory of the prefix's own before anything
# Windows-side runs in it. Only a symlink is ever removed; what it points at
# is not touched. Proton leaves a real directory alone afterwards.
#
# And a client folder with no appcache at all gets an empty one. Proton does
# not only link when it creates a prefix: at every start it makes the link
# wherever nothing is in the way (create_symlink in its proton script). The
# installer removes the directory this function made, so without a new one
# the first start after a first-time setup finds nothing there, Proton
# links, and the Windows client moves into the Linux client's appcache after
# all (seen in a first setup run from nothing, in a sandbox: appinfo.vdf,
# packageinfo.vdf, httpcache and librarycache written through the link).
#
# Nothing is made before the client's folder exists: a directory here would
# be a prefix out of nothing, and setup takes "drive_c is there" for "the
# prefix is there".
winsteam_own_appcache() {
    _oa="$WINSTEAM_STEAM_DIR/appcache"
    [ -d "$WINSTEAM_STEAM_DIR" ] || return 0
    if [ -L "$_oa" ]; then
        rm -f "$_oa" || return 1
    fi
    [ -d "$_oa" ] || mkdir "$_oa"
}

# --- user-settable global behaviour ------------------------------------------
# These come from the same config chain as everything else, so another user
# can set their own without editing a script.
#
#   WINSTEAM_HIDRAW      devices the user wants passed to Windows as raw HID
#                        (PROTON_ENABLE_HIDRAW), on top of the automatic ones
#                        below. A VID/PID list written 0xVVVV/0xPPPP, several
#                        separated by commas, "1" for every HID device, or
#                        empty for none. NOT defaulted to a specific
#                        controller: which one that would be is one machine's
#                        answer, not everyone's. "1" is deliberately not the
#                        default either -- it turns every HID device into raw
#                        HID, and a game that enumerates HID at startup then
#                        has to walk all of them (No Man's Sky hung for 26s
#                        and wrote a watchdog dump).
#   WINSTEAM_HIDRAW_AUTO anything but 0 (the default) adds the devices the
#                        kernel's hid-steam driver handles, which is what
#                        gives Windows Steam its Steam Input. Nothing is
#                        listed here: winsteam_hid.py asks the kernel at every
#                        session start. 0 passes WINSTEAM_HIDRAW alone. It is
#                        its own switch because the settings panel writes
#                        WINSTEAM_HIDRAW= for "nothing ticked", so an empty
#                        list cannot also mean "work it out".
#   WINSTEAM_WAYLAND     1 for native Wayland (winewayland.drv), 0 for XWayland.
#   WINSTEAM_GLOBAL_ENV  space-separated VAR=VALUE applied to every session,
#                        e.g. "MANGOHUD=1 PROTON_LOG=1". Per-game ENV= wins.
#   WINSTEAM_CEF_MODE    how the client UI (CEF/steamwebhelper) renders:
#                        "software" passes -cef-disable-gpu; "gpu" enables
#                        acceleration; legacy "auto" and "unmanaged" values
#                        map to software and GPU respectively.
#   WINSTEAM_CEF_GPU     optional GPU selector used for accelerated client UI.
: "${WINSTEAM_HIDRAW:=}"
: "${WINSTEAM_HIDRAW_AUTO:=1}"
: "${WINSTEAM_WAYLAND:=1}"
: "${WINSTEAM_GLOBAL_ENV:=}"
: "${WINSTEAM_CEF_MODE:=software}"
# The retired spellings, decoded once here for every script that sources
# this file (read_config does the same for the Python half):
#   auto       the old default, treated as software.
#   unmanaged  the old opt-in, treated as GPU acceleration until the
#              settings dialog migrates it on the next save.
case "$WINSTEAM_CEF_MODE" in
    auto) WINSTEAM_CEF_MODE=software ;;
    unmanaged) WINSTEAM_CEF_MODE=gpu ;;
esac
: "${WINSTEAM_CEF_GPU:=}"
export WINSTEAM_HIDRAW WINSTEAM_HIDRAW_AUTO WINSTEAM_WAYLAND WINSTEAM_GLOBAL_ENV
export WINSTEAM_CEF_MODE WINSTEAM_CEF_GPU

# --- running things in Steam's runtime ----------------------------------------
# Steam is a Flatpak on some machines and a native package on others, and the
# tooling has to work either way. Everything that needs to run "where Steam
# runs" goes through these, instead of each script spelling out `flatpak run`
# and failing on a native install.
#
# The script text is passed to sh either inside the sandbox or directly, with
# the same positional arguments in both cases, so callers do not branch.
# LD_PRELOAD is handed to the sandbox with --env instead of being inherited.
#
# WHY: `flatpak run` propagates the caller's environment, and that includes its
# OWN host-side helpers -- the bwrap that supervises the sandbox and the
# xdg-dbus-proxy it starts. With gamemode enabled the session carries
# LD_PRELOAD=libgamemodeauto.so.0, so those helpers would preload it too,
# register themselves with GameMode, and then die on the way out:
#
#   gamemode_request_end -> libgamemode -> dbus_pending_call_block(NULL)
#   -> _dbus_warn_check_failed -> abort()
#
# The pending call is NULL because the earlier RegisterGame fails ("Portal
# operation not allowed: Could not parse .../bwrapinfo.json: empty file"), and
# libdbus treats a failed check as fatal by default. Result: a SIGABRT core
# dump from bwrap on every single launch, and a desktop crash notification with
# it.
#
# --env= sets the variable inside the sandbox only, which is the only place it
# is wanted: steam.exe and the game are in there, flatpak's plumbing is
# not. Measured: sandbox processes still load the library, bwrap and
# xdg-dbus-proxy come up with an empty LD_PRELOAD and map nothing.
#
# Only LD_PRELOAD is treated this way. Everything else is plain inheritance,
# which the helpers do not care about.
winsteam_flatpak_run() {
    if [ -n "${LD_PRELOAD:-}" ]; then
        LD_PRELOAD= flatpak run --env=LD_PRELOAD="$LD_PRELOAD" \
            --command=sh "$WINSTEAM_FLATPAK_APP" "$@"
    else
        flatpak run --command=sh "$WINSTEAM_FLATPAK_APP" "$@"
    fi
}

winsteam_run_shell() {
    _ws_script=$1; shift
    if [ "${WINSTEAM_FLATPAK:-0}" = 1 ]; then
        winsteam_flatpak_run -c "$_ws_script" _ "$@"
    else
        sh -c "$_ws_script" _ "$@"
    fi
}

winsteam_exec_shell() {
    _ws_script=$1; shift
    if [ "${WINSTEAM_FLATPAK:-0}" = 1 ]; then
        # Spelled out rather than reusing winsteam_flatpak_run: exec has to
        # replace THIS process, and a function cannot do that for its caller.
        if [ -n "${LD_PRELOAD:-}" ]; then
            exec env LD_PRELOAD= flatpak run --env=LD_PRELOAD="$LD_PRELOAD" \
                --command=sh "$WINSTEAM_FLATPAK_APP" -c "$_ws_script" _ "$@"
        else
            exec flatpak run --command=sh "$WINSTEAM_FLATPAK_APP" \
                -c "$_ws_script" _ "$@"
        fi
    else
        exec sh -c "$_ws_script" _ "$@"
    fi
}

# Per-game settings. Not beside the code: an installed copy lives under a
# read-only prefix. A file already next to the scripts still wins, so a working
# copy run from a checkout keeps using it.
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

# --- extra Steam library folders ---------------------------------------------
# Colon-separated host paths, like PATH. Each becomes its own drive letter
# inside the prefix so the Windows client can see games that live outside it.
# Empty means "just the detected Steam install".
: "${WINSTEAM_LIBRARIES:=}"
export WINSTEAM_LIBRARIES

# Every library to mount, one per line: the detected install first (it is the
# one that holds compatibilitytools.d), then any the user added.
winsteam_library_list() {
    [ -n "${WINSTEAM_STEAM_ROOT:-}" ] && printf '%s\n' "$WINSTEAM_STEAM_ROOT"
    [ -n "$WINSTEAM_LIBRARIES" ] || return 0
    # Trailing newline matters: without it `read` returns non-zero on the last
    # field and the loop exits before handling it, silently dropping one entry.
    printf '%s\n' "$WINSTEAM_LIBRARIES" | tr ':' '\n' | while IFS= read -r _l; do
        [ -n "$_l" ] || continue
        [ "$_l" = "${WINSTEAM_STEAM_ROOT:-}" ] && continue
        # The Linux-only tools library is never the Windows client's.
        [ -e "$_l/.winsteam-linux-tools" ] && continue
        printf '%s\n' "$_l"
    done
}

# --- upstream ----------------------------------------------------------------
# proton-salkim is the fork formerly published as nanomatters/proton-cachyos
# ("Wineland"). GitHub still redirects the old name, but the redirect is a
# courtesy that ends the day someone reuses it.
: "${WINSTEAM_REPO:=nanomatters/proton-salkim}"
export WINSTEAM_REPO

# Where GitHub is, for everything that asks it: the build updater, and the
# self-updater for WinSteam's own releases. Overridable as a pair so a mirror,
# or a directory served as file://, can stand in for both the API and the
# downloads; the paths below each host stay GitHub's.
: "${WINSTEAM_GITHUB_API:=https://api.github.com}"
: "${WINSTEAM_GITHUB:=https://github.com}"
export WINSTEAM_GITHUB_API WINSTEAM_GITHUB

# WinSteam's own repository: where its releases are published
# (winsteam-selfupdate.sh) and where the list of measured builds is kept up
# to date between releases. A fork points this at itself.
: "${WINSTEAM_SELF_REPO:=anishgoyal1108/winsteam}"
export WINSTEAM_SELF_REPO

# The compatibility index: which proton-salkim builds have been measured
# against the bundled patches. A copy ships in patches/; this is where a newer
# one is read from, so a build measured after a WinSteam release can be
# offered without a new release. HEAD is the repository's default branch,
# whatever it is called.
#
# Only winsteam-update.sh asks this address (check and update, at most once a
# day; `index --refresh` when told to), and only it and the settings window
# read what came back. Nothing on the way to starting Steam or a game does.
# WINSTEAM_COMPAT_INDEX_URL=off turns it off, and the fetched copy is then
# not read either.
: "${WINSTEAM_COMPAT_INDEX_URL:=$WINSTEAM_GITHUB/$WINSTEAM_SELF_REPO/raw/HEAD/patches/compat-index.json}"
export WINSTEAM_COMPAT_INDEX_URL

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
