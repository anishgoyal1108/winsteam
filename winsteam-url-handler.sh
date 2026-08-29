#!/bin/sh
# winsteam-url-handler.sh: route steam:// URLs to Windows Steam.
#
# WHY THIS EXISTS: the native Linux Steam desktop entry used to own
# x-scheme-handler/steam, and two wine-protocol .desktop files also claimed it
# while pointing at the abandoned ~/.wine prefix. All were disarmed during the
# migration, which left browser "Play"/"Install" buttons with no handler at all.
#
# Behaviour:
#   * Windows Steam already running -> hand the URL to it. steam.exe forwards
#     to the running instance over its own IPC and exits.
#   * software mode, running WITHOUT the flag -> stop it and cold-start it
#     with the configured rendering mode, unless a game is already running.
#   * Not running -> cold-start through run-winsteam-safe.sh, so the session
#     guard and configured CEF mode apply, then deliver the URL once the client
#     is genuinely up.
#
# Registered via MimeType=x-scheme-handler/steam in the desktop entry.
#
#   WINSTEAM_URL_NO_RESTART=1  never restart a running client, only warn

set -u

URL="${1:-}"
. "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"
PREFIX="$WINSTEAM_PREFIX_ROOT"
# Whichever build is configured, not a fixed name.
PV="$WINSTEAM_TOOL"
S="$WINSTEAM_STEAM_ROOT"
mkdir -p "$WINSTEAM_LOG_DIR"
LOG="$WINSTEAM_LOG_DIR/winsteam-url.log"

log() { printf '%s [url] %s\n' "$(date '+%F %T')" "$*" >>"$LOG" 2>/dev/null; }

# Only ever hand steam:// to the client. A desktop entry is invoked by the
# browser with whatever the page supplied, so validate rather than trust it.
case "$URL" in
    steam://*) ;;
    "")        log "no URL given"; exit 2 ;;
    *)         log "refusing non-steam URL: $URL"; exit 2 ;;
esac
log "request: $URL"

# runinprefix, not waitforexitandrun: this is a one-shot IPC dispatch into an
# existing prefix, not a session launch. waitforexitandrun would try to own the
# wineserver session and could tear down the running client on exit.
deliver() {
    winsteam_run_shell '
        S="$1"; PREFIX="$2"; PV="$3"; URL="$4"
        export STEAM_COMPAT_CLIENT_INSTALL_PATH="$S" STEAM_COMPAT_DATA_PATH="$PREFIX"
        export PROTON_NATIVE_STEAM=1 PROTON_ENABLE_WAYLAND=1
        export SteamGameId=9999998 SteamAppId=9999998
        "$S/steamapps/common/SteamLinuxRuntime_4/_v2-entry-point" --verb=runinprefix -- \
          "$S/compatibilitytools.d/$PV/proton" runinprefix \
          "C:\\Program Files (x86)\\Steam\\steam.exe" "$URL"
    ' "$S" "$PREFIX" "$PV" "$URL" >>"$LOG" 2>&1
}

cold_start() {
    "$WINSTEAM_HOME/run-winsteam-safe.sh" >>"$LOG" 2>&1 &
    # Deliver only once the client exists, otherwise the URL is silently lost.
    n=0
    while [ $n -lt 90 ]; do
        pgrep -x steam.exe >/dev/null 2>&1 && break
        n=$((n + 1))
        sleep 2
    done
    if pgrep -x steam.exe >/dev/null 2>&1; then
        sleep 8        # let the client finish wiring up its IPC endpoint
        deliver
        log "cold-start forward rc=$?"
    else
        log "client never came up, URL dropped: $URL"
        command -v notify-send >/dev/null 2>&1 &&
            notify-send -u critical -a "Windows Steam" "Could not open link" "$URL"
        return 1
    fi
}

# Determine whether the running client uses software or GPU CEF.
#
# Three answers, not two. "unknown" means the command line could not be read at
# all, so the handler must not restart it based on a guess.
cef_flag_state() {
    _seen=0
    for _p in $(pgrep -x steam.exe 2>/dev/null); do
        _cmd=$(tr '\0' ' ' < "/proc/$_p/cmdline" 2>/dev/null)
        [ -n "$_cmd" ] || continue
        _seen=1
        case " $_cmd " in
            *" -cef-disable-gpu "*) echo software; return 0 ;;
        esac
    done
    [ "$_seen" = 1 ] && echo gpu || echo unknown
    return 0
}

# Never restart the client out from under a running game merely to apply a UI
# rendering preference.
#
# Anything ending in .exe that is not part of the client itself or of wine's own
# furniture. comm is capped at 15 characters by the kernel, so the names to
# exclude are truncated the same way before comparing -- `steamwebhelper.exe` is
# 18 characters and would otherwise never match.
game_running() {
    for _p in $(pgrep -x '.+\.exe' 2>/dev/null); do
        _c=$(cat "/proc/$_p/comm" 2>/dev/null)
        [ -n "$_c" ] || continue
        _known=0
        for _n in steam.exe steamwebhelper.exe steamservice.exe \
                  steamerrorreporter.exe services.exe winedevice.exe \
                  explorer.exe plugplay.exe svchost.exe rpcss.exe \
                  conhost.exe start.exe winemenubuilder.exe tabtip.exe; do
            [ "$_c" = "$(printf '%.15s' "$_n")" ] && { _known=1; break; }
        done
        [ "$_known" = 1 ] && continue
        return 0
    done
    return 1
}

if pgrep -x steam.exe >/dev/null 2>&1; then
    STATE=$(cef_flag_state)
    if [ "$STATE" = gpu ] && [ "${WINSTEAM_CEF_MODE:-auto}" = software ] \
       && [ "${WINSTEAM_URL_NO_RESTART:-0}" != "1" ] && ! game_running; then
        log "software CEF requested; restarting the GPU-rendered client"
        command -v notify-send >/dev/null 2>&1 &&
            notify-send -a "Windows Steam" "Restarting Steam" \
                "Restarting the client to apply software interface rendering."
        "$WINSTEAM_HOME/winsteam-stop.sh" >>"$LOG" 2>&1
        log "stop rc=$? , cold starting"
        cold_start || exit 1
    else
        case "$STATE" in
            gpu)
                if [ "${WINSTEAM_CEF_MODE:-auto}" = software ]; then
                    log "software CEF requested but not applied ($(game_running && echo 'game running' || echo 'restart disabled'))"
                fi ;;
            unknown)
                log "could not read the client command line, forwarding without changing its CEF mode" ;;
        esac
        log "client already running, forwarding"
        deliver
        log "forward rc=$?"
    fi
else
    log "client not running, cold start"
    cold_start || exit 1
fi
