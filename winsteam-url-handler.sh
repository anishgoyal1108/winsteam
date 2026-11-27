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
#   * Not running -> cold-start through run-winsteam-safe.sh, so the session
#     guard and configured CEF mode apply, then deliver the URL once the client
#     is genuinely up.
#
# Registered via MimeType=x-scheme-handler/steam in the desktop entry.

set -u

URL="${1:-}"
. "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"
PREFIX="$WINSTEAM_PREFIX_ROOT"
# Whichever build is configured, wherever it is installed: WINSTEAM_COMPAT_DIR
# need not be under the Steam root.
TOOL="$WINSTEAM_TOOL_DIR"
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
        S="$1"; PREFIX="$2"; TOOL="$3"; URL="$4"; RT="$5"; AID="$6"
        export STEAM_COMPAT_CLIENT_INSTALL_PATH="$S" STEAM_COMPAT_DATA_PATH="$PREFIX"
        export PROTON_NATIVE_STEAM=1 PROTON_ENABLE_WAYLAND=1
        export SteamGameId="$AID" SteamAppId="$AID"
        "$RT/_v2-entry-point" --verb=runinprefix -- \
          "$TOOL/proton" runinprefix \
          "C:\\Program Files (x86)\\Steam\\steam.exe" "$URL"
    ' "$S" "$PREFIX" "$TOOL" "$URL" "$(winsteam_runtime_dir)" "$WINSTEAM_APPID" >>"$LOG" 2>&1
}

cold_start() {
    "$WINSTEAM_HOME/run-winsteam-safe.sh" >>"$LOG" 2>&1 &
    # Deliver only once the client exists, otherwise the URL is silently lost.
    n=0
    while [ $n -lt 90 ]; do
        client_running && break
        n=$((n + 1))
        sleep 2
    done
    if client_running; then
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

if client_running; then
    log "client already running, forwarding"
    deliver
    log "forward rc=$?"
elif [ "${WINSTEAM_URL_NO_COLD_START:-0}" = 1 ]; then
    # For a caller that only means to reach a running client, such as
    # winsteam-stop.sh asking it to exit: starting one would be the opposite.
    log "client not running, and asked not to start it: $URL"
    exit 3
else
    log "client not running, cold start"
    cold_start || exit 1
fi
