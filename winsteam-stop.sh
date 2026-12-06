#!/bin/sh
# Stops the Windows Steam session; --force skips the clean exit, --status only reports.
set -u

. "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"

MODE="${1:-}"
LOG="$WINSTEAM_LOG_DIR/winsteam-stop.log"
mkdir -p "$WINSTEAM_LOG_DIR" 2>/dev/null
log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >>"$LOG"; }

SELF=$$
CURRENT_UID=$(id -u)

# Every ancestor is excluded: pgrep -f matches any shell whose command line names this script.
ANCESTORS=" $SELF "
_a=$SELF
while [ -n "$_a" ] && [ "$_a" != "0" ] && [ "$_a" != "1" ]; do
    _a=$(ps -o ppid= -p "$_a" 2>/dev/null | tr -d ' ')
    [ -n "$_a" ] && ANCESTORS="$ANCESTORS$_a "
done

# Whether the pid runs the wrapper: only argv[0] and argv[1] count, not a mention elsewhere.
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
    # Zombies are skipped: they have exited and hold no files, sockets or prefix locks.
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

# A kill that fails is logged, so a surviving process is explained.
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

# Waits for the pids to go: Steam under Flatpak takes a few seconds to tear its sandbox down.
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
    # Names are cut to 15 characters, all the kernel keeps in comm, or pgrep -x matches nothing.
    for _n in steam.exe steamwebhelper.exe steamservice.exe \
              steamerrorreporter.exe; do
        for _p in $(pgrep -x "$(printf '%.15s' "$_n")" 2>/dev/null); do
            process_uses_prefix "$_p" && printf '%s\n' "$_p"
        done
    done | sort -u
}

# The wine servers of this prefix.
server_pids() {
    for _p in $(pgrep -u "$CURRENT_UID" -x wineserver 2>/dev/null); do
        process_uses_prefix "$_p" && printf '%s\n' "$_p"
    done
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

# A wrapper serves this prefix when the pid file names it or one of its descendants carries it.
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

# Processes of this user whose environment cannot be read, so whose prefix cannot be told.
unreadable_pids() {
    for _n in steam.exe steamwebhelper.exe wineserver; do
        for _p in $(pgrep -u "$CURRENT_UID" -x "$(printf '%.15s' "$_n")" 2>/dev/null); do
            case "$ANCESTORS" in *" $_p "*) continue ;; esac
            cat "/proc/$_p/environ" >/dev/null 2>&1 && continue
            # A zombie cannot be read either, and holds nothing.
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

# The wrapper's restart loop runs in a child no signal below reaches; it reads this before a restart.
touch "$WINSTEAM_STOP_MARK" 2>/dev/null

# 1. The wrapper first: while it lives, a client that exits with 42 is started again.
for p in $(wrapper_pids); do signal TERM "$p" wrapper; done
wait_gone wrapper_pids 5 || {
    for p in $(wrapper_pids); do signal KILL "$p" wrapper; done
    wait_gone wrapper_pids 5
}

# 2. Steam is asked through steam://exit so it flushes its config; TERM skips its own shutdown.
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

# 3. The wine server takes down the CEF children and anything else that holds the prefix.
SERVER_WAIT=${WINSTEAM_STOP_SERVER_WAIT:-5}
_servers=$(server_pids | tr '\n' ' ')
if [ -n "$_servers" ]; then
    echo "shutting down the wine prefix..."
    # The signal "wineserver -k" sends, from here: no program of the build has to run on this system.
    for p in $_servers; do signal INT "$p" "wine server"; done
    if ! wait_gone server_pids "$SERVER_WAIT"; then
        _servers=$(server_pids | tr '\n' ' ')
        echo "  the wine server (pid ${_servers% }) did not shut down in ${SERVER_WAIT}s; stopping what is left directly"
        log "wine server still up after ${SERVER_WAIT}s: $_servers"
    fi
fi

# 4. Whatever is left is killed; membership is by environment, so the game and wineserver count.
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
    # A process of another user cannot be signalled; the warning says so.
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
# No session is up, so no game owns its environment.
winsteam_note_session
# 6. The owning launch restores HDR and the GPU profile: end its sleep, wait for its token to go.
OWNER_FILE="$WINSTEAM_STATE/session-owner"
# Seconds to wait. The tests shorten it; nothing else sets it.
OWNER_WAIT=${WINSTEAM_STOP_OWNER_WAIT:-15}

# The pid of a live winsteam-game.sh that holds the token, unless it is an ancestor of this script.
session_owner() {
    _o=$(cat "$OWNER_FILE" 2>/dev/null) || return 1
    case "$_o" in ""|*[!0-9]*) return 1 ;; esac
    case "$ANCESTORS" in *" $_o "*) return 1 ;; esac
    kill -0 "$_o" 2>/dev/null || return 1
    # A stale token whose pid belongs to something else is nobody to wait for.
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
