#!/bin/sh
# winsteam-stop.sh: stop the Windows Steam session completely.
#
#   winsteam-stop.sh            stop it, waiting for a clean exit first, then
#                               for the launch that started it to put HDR and
#                               the GPU profile back
#   winsteam-stop.sh --force    skip the clean exit and kill straight away
#   winsteam-stop.sh --status   report what is running, change nothing
#
# Stopping in the wrong order brings Steam back: the wrapper relaunches the
# client when it exits with 42, which is how "Restart Steam" works. So the
# wrapper goes first, then the client is asked to exit (flushing its config),
# then wineserver -k takes down anything still holding the prefix.
set -u

. "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"

MODE="${1:-}"
LOG="$WINSTEAM_LOG_DIR/winsteam-stop.log"
mkdir -p "$WINSTEAM_LOG_DIR" 2>/dev/null
log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >>"$LOG"; }

# Never a bare `pkill -f` on a pattern this script's own command line contains:
# the invoking shell matches itself and the script dies mid-way. Every search
# below excludes this process and its parent.
SELF=$$
CURRENT_UID=$(id -u)

# The whole ancestor chain, not just the immediate parent. This script is run
# from a shell, which may itself have been run from another shell whose command
# line names this script; excluding only the parent still let a grandparent be
# matched and, in one case, killed.
ANCESTORS=" $SELF "
_a=$SELF
while [ -n "$_a" ] && [ "$_a" != "0" ] && [ "$_a" != "1" ]; do
    _a=$(ps -o ppid= -p "$_a" 2>/dev/null | tr -d ' ')
    [ -n "$_a" ] && ANCESTORS="$ANCESTORS$_a "
done

# Is this pid really RUNNING the wrapper, or does its command line merely
# mention it? `pgrep -f` cannot tell the difference, so it matched a terminal
# in which the command had been typed, an editor with the file open, and this
# script's own caller. Only argv[0] and argv[1] are considered: a shell script
# runs as `sh /path/run-winsteam-safe.sh`, so the name is always one of those.
runs_script() {
    _cmd=$(tr '\0' '\n' < "/proc/$1/cmdline" 2>/dev/null | head -2)
    for _f in $_cmd; do
        case "${_f##*/}" in
            run-winsteam-safe.sh) return 0 ;;
        esac
    done
    return 1
}

pids_matching() {
    # Zombies are filtered out. A zombie has already exited and holds no files,
    # sockets or prefix locks; counting one as "still running" made this script
    # report failure for a session that had in fact stopped.
    for _p in $(pgrep -f "$1" 2>/dev/null); do
        case "$ANCESTORS" in *" $_p "*) continue ;; esac
        _st=$(ps -o stat= -p "$_p" 2>/dev/null | tr -d ' ')
        case "$_st" in
            "" ) : ;;              # already gone
            Z* ) : ;;              # zombie: exited, just not reaped
            *  ) printf '%s\n' "$_p" ;;
        esac
    done
}

# Signal a pid and say what happened. The previous version wrote its log line
# only when kill succeeded, so a kill that failed left no trace at all -- which
# is exactly how a surviving process went unexplained.
signal() {
    _sig=$1; _p=$2; _what=$3
    if kill "-$_sig" "$_p" 2>/dev/null; then
        log "$_sig -> $_what pid $_p"
    elif kill -0 "$_p" 2>/dev/null; then
        log "COULD NOT signal $_what pid $_p (not permitted)"
    else
        log "$_what pid $_p had already exited"
    fi
}

# Wait for a set of pids to actually go away, rather than assuming a signal was
# instant. Steam under Flatpak takes a few seconds to tear its sandbox down, and
# checking immediately after the kill reported a failure for a session that was
# already on its way out.
wait_gone() {
    _lister=$1; _secs=$2
    _n=0
    while [ "$_n" -lt "$_secs" ]; do
        [ -z "$($_lister)" ] && return 0
        _n=$((_n + 1)); sleep 1
    done
    [ -z "$($_lister)" ]
}

client_pids() {
    # The Windows-side processes. Names are truncated to 15 characters first:
    # the kernel stores only that much in comm, so `pgrep -x steamwebhelper.exe`
    # (18 characters) silently matches nothing and the CEF children survived
    # every attempt to stop them.
    for _n in steam.exe steamwebhelper.exe steamservice.exe \
              steamerrorreporter.exe; do
        for _p in $(pgrep -x "$(printf '%.15s' "$_n")" 2>/dev/null); do
            process_uses_prefix "$_p" && printf '%s\n' "$_p"
        done
    done | sort -u
}

# Every process below a pid, children first found first.
descendants() {
    _queue=$1
    while [ -n "$_queue" ]; do
        set -- $_queue; _head=$1; shift; _queue="$*"
        for _child in $(pgrep -P "$_head" 2>/dev/null); do
            printf '%s\n' "$_child"
            _queue="$_queue $_child"
        done
    done
}

# A wrapper serves this prefix when the file beside the prefix names it
# (run-winsteam-safe.sh writes it), or, for a wrapper started before that
# file existed, when something it started carries the prefix. The wrappers
# of other prefixes are left alone: every one on the machine used to be
# stopped, a sandbox's together with the user's own.
wrapper_pids() {
    _own=$(cat "$WINSTEAM_WRAPPER_PID_FILE" 2>/dev/null)
    for _p in $(pids_matching "run-winsteam-safe\.sh"); do
        runs_script "$_p" || continue
        if [ "$_p" = "$_own" ]; then
            printf '%s\n' "$_p"
            continue
        fi
        for _d in $(descendants "$_p"); do
            if process_uses_prefix "$_d"; then
                printf '%s\n' "$_p"
                break
            fi
        done
    done
}

process_uses_prefix() {
    _env="/proc/$1/environ"
    _root=${WINSTEAM_PREFIX_ROOT%/}
    _prefix=${WINSTEAM_PREFIX%/}
    grep -zFqx "WINEPREFIX=$_prefix" "$_env" 2>/dev/null ||
        grep -zFqx "WINEPREFIX=$_prefix/" "$_env" 2>/dev/null ||
        grep -zFqx "STEAM_COMPAT_DATA_PATH=$_root" "$_env" 2>/dev/null ||
        grep -zFqx "STEAM_COMPAT_DATA_PATH=$_root/" "$_env" 2>/dev/null
}

prefix_pids() {
    for _p in $(pgrep -u "$CURRENT_UID" -f . 2>/dev/null); do
        case "$ANCESTORS" in *" $_p "*) continue ;; esac
        process_uses_prefix "$_p" || continue
        _st=$(ps -o stat= -p "$_p" 2>/dev/null | tr -d ' ')
        case "$_st" in
            ""|Z*) continue ;;
        esac
        printf '%s\n' "$_p"
    done | sort -u
}

session_pids() {
    {
        wrapper_pids
        client_pids
        prefix_pids
    } | sort -u
}

# This user's Windows Steam and wine server processes whose environment
# cannot be read, so whose prefix cannot be told: they run in another
# sandbox or namespace, or have made themselves unreadable. Without this a
# stop that could see nothing said "Windows Steam is stopped" while a client
# of this prefix ran on where it could not look.
unreadable_pids() {
    for _n in steam.exe steamwebhelper.exe wineserver; do
        for _p in $(pgrep -u "$CURRENT_UID" -x "$(printf '%.15s' "$_n")" 2>/dev/null); do
            case "$ANCESTORS" in *" $_p "*) continue ;; esac
            cat "/proc/$_p/environ" >/dev/null 2>&1 && continue
            # A zombie's environment cannot be read either, and it holds
            # nothing: it has exited and is only waiting to be reaped.
            case "$(ps -o stat= -p "$_p" 2>/dev/null | tr -d ' ')" in
                ""|Z*) continue ;;
            esac
            printf '%s\n' "$_p"
        done
    done | sort -u
}

status() {
    _w=$(wrapper_pids | tr '\n' ' ')
    _c=$(client_pids | tr '\n' ' ')
    _p=$(prefix_pids | tr '\n' ' ')
    printf 'wrapper: %s\n' "${_w:-none}"
    printf 'client : %s\n' "${_c:-none}"
    printf 'prefix : %s\n' "${_p:-none}"
    _u=$(unreadable_pids | tr '\n' ' ')
    [ -n "$_u" ] && printf 'unknown: %s(environment not readable; prefix cannot be told)\n' "$_u"
    [ -z "$_w$_c$_p" ] && return 1
    return 0
}

if [ "$MODE" = "--status" ]; then
    status
    exit $?
fi

log "=== stop requested (mode=${MODE:-clean}) ==="

# 1. The restarter first. While this lives, anything that makes Steam exit 42
#    simply brings it back.
for p in $(wrapper_pids); do signal TERM "$p" wrapper; done
wait_gone wrapper_pids 5 || {
    for p in $(wrapper_pids); do signal KILL "$p" wrapper; done
    wait_gone wrapper_pids 5
}

# 2. Ask Steam to exit properly, so it flushes localconfig and libraryfolders.
#    Skipped with --force, where the caller has decided it is already wedged.
#    Asked the way the client is asked to do anything, steam://exit through
#    a steam.exe in the prefix (never starting a client that is not up): a
#    SIGTERM ends a Wine process without letting it run its own shutdown, so
#    the step did not do what it is here for. TERM is only for a client that
#    has not gone after that.
EXIT_WAIT=${WINSTEAM_STOP_EXIT_WAIT:-20}
if [ "$MODE" != "--force" ] && [ -n "$(client_pids)" ]; then
    echo "asking Steam to exit..."
    WINSTEAM_URL_NO_COLD_START=1 "$WINSTEAM_HOME/winsteam-url-handler.sh" \
        steam://exit >/dev/null 2>&1
    log "asked through steam://exit rc=$?"
    n=0
    while [ $n -lt "$EXIT_WAIT" ]; do
        [ -z "$(client_pids)" ] && break
        n=$((n + 1)); sleep 1
    done
    if [ -n "$(client_pids)" ]; then
        log "still up after ${EXIT_WAIT}s: $(client_pids | tr '\n' ' ')"
        for p in $(client_pids); do signal TERM "$p" client; done
        wait_gone client_pids 5
    else
        log "the client exited after ${n}s"
    fi
    log "after asking: $(client_pids | tr '\n' ' ')"
fi

# 3. Tear down the prefix. This is what actually catches the CEF children and
#    anything else holding the prefix open.
WS="$WINSTEAM_TOOL_DIR/files/bin/wineserver"
if [ -x "$WS" ] && [ -d "$WINSTEAM_PREFIX" ]; then
    echo "shutting down the wine prefix..."
    # Run it where Proton ran: under Flatpak the server socket lives in the
    # sandbox's namespace, so a host-side wineserver would not find it.
    winsteam_run_shell '
        WINEPREFIX="$1"; WS="$2"
        export WINEPREFIX
        "$WS" -k 2>/dev/null || true
    ' "$WINSTEAM_PREFIX" "$WS" >>"$LOG" 2>&1
    log "wineserver -k issued"
    sleep 2
fi

# 4. Whatever is left gets killed outright, and then we wait for it to go.
#    Prefix membership comes from the process environment, so this also catches
#    the active game and wineserver instead of stopping at Steam and CEF.
if [ -n "$(session_pids)" ]; then
    echo "force-stopping remaining processes..."
    _round=0
    while [ $_round -lt 3 ]; do
        _any=""
        for p in $(session_pids); do
            signal KILL "$p" leftover; _any=y
        done
        [ -z "$_any" ] && break
        wait_gone session_pids 5
        [ -z "$(session_pids)" ] && break
        _round=$((_round + 1))
    done
fi

# 5. Say plainly whether it worked, rather than assuming.
_w=$(wrapper_pids | tr '\n' ' ')
_c=$(client_pids | tr '\n' ' ')
_p=$(prefix_pids | tr '\n' ' ')
if [ -n "$_w$_c$_p" ]; then
    # Distinguish "refused to die" from "not ours to kill": a process owned by
    # another user cannot be signalled at all, and saying "still running" without
    # that detail sends people looking for a fault in Steam.
    _foreign=""
    for p in $_w $_c $_p; do
        kill -0 "$p" 2>/dev/null || _foreign="$_foreign $p"
    done
    echo "WARNING: still running -> wrapper:[${_w:-none}] client:[${_c:-none}] prefix:[${_p:-none}]"
    if [ -n "$_foreign" ]; then
        echo "  (pid(s)$_foreign belong to another user and cannot be stopped"
        echo "   from this account)"
    fi
    log "FAILED to stop everything: wrapper=[$_w] client=[$_c] prefix=[$_p] foreign=[$_foreign]"
    exit 1
fi
_u=$(unreadable_pids | tr '\n' ' ')
if [ -n "$_u" ]; then
    echo "WARNING: could not tell whether Windows Steam is stopped: the environment"
    echo "  of pid(s) $_u(Windows Steam or its wine server, run by this user) cannot"
    echo "  be read, so whether they belong to this prefix cannot be told. They run"
    echo "  in another sandbox or namespace; stop them from there."
    log "UNKNOWN: unreadable environment of pid(s) $_u"
    exit 1
fi
# Whose environment the session carried: nobody's now. A launch into a
# client that is not up anymore was told the name of a game long stopped.
rm -f "$WINSTEAM_STATE/session-appid"
# 6. Let the launch that owns the session finish its own teardown.
#    winsteam-game.sh switches things for the game -- HDR on the monitor, the
#    Flatpak GPU profile -- and puts them back when it sees the client gone.
#    It looks every ten seconds, so this script used to report "stopped" up to
#    ten seconds before the display left HDR, and anything that checked the
#    display straight afterwards saw the game's state. Its sleep is ended so
#    it looks now, and its token going away is the sign that it has finished.
#    Bounded: a launch that does not finish in time is reported, not waited
#    on, and the session is stopped either way.
OWNER_FILE="$WINSTEAM_STATE/session-owner"
# Seconds to wait. The tests shorten it; nothing else sets it.
OWNER_WAIT=${WINSTEAM_STOP_OWNER_WAIT:-15}

# The pid of a live winsteam-game.sh that holds the token, if there is one to
# wait for. Not this script's own caller: a launch that restarts the client
# stops the old session from inside itself and is nowhere near its teardown.
session_owner() {
    _o=$(cat "$OWNER_FILE" 2>/dev/null) || return 1
    case "$_o" in ""|*[!0-9]*) return 1 ;; esac
    case "$ANCESTORS" in *" $_o "*) return 1 ;; esac
    kill -0 "$_o" 2>/dev/null || return 1
    # A stale token whose pid now belongs to something else is nobody to
    # wait for.
    tr '\0' '\n' < "/proc/$_o/cmdline" 2>/dev/null | head -3 |
        grep -q 'winsteam-game\.sh$' || return 1
    printf '%s\n' "$_o"
}

if _owner=$(session_owner); then
    echo "restoring the display and GPU settings of the last launch..."
    for p in $(pgrep -P "$_owner" -x sleep 2>/dev/null); do
        kill "$p" 2>/dev/null
    done
    n=0
    while [ "$n" -lt "$OWNER_WAIT" ] && [ "$(session_owner)" = "$_owner" ]; do
        n=$((n + 1)); sleep 1
    done
    if [ "$(session_owner)" = "$_owner" ]; then
        echo "  the launch (pid $_owner) has not finished restoring them yet; it will on its own."
        log "owner pid $_owner still tearing down after ${OWNER_WAIT}s"
    else
        log "owner pid $_owner finished its teardown after ${n}s"
    fi
fi

echo "Windows Steam is stopped."
log "stopped cleanly"
exit 0
