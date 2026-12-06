#!/bin/sh
# Starts a game in a Steam session opened with its environment: a game inherits what steam.exe has.

set -u

APPID="${1:-}"
. "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"
DIR="$WINSTEAM_HOME"
CONF="$WINSTEAM_GAMES_CONF"
mkdir -p "$WINSTEAM_LOG_DIR" "$WINSTEAM_STATE"
LOG="$WINSTEAM_LOG_DIR/winsteam-game.log"
STATE="$WINSTEAM_STATE/session-appid"
PREFIX_STEAM="$WINSTEAM_STEAM_DIR"

case "$APPID" in ""|*[!0-9]*) echo "usage: $0 <appid>" >&2; exit 2 ;; esac
[ -f "$CONF" ] || { echo "ERROR: missing $CONF" >&2; exit 1; }

log() { printf '%s [game] %s\n' "$(date '+%F %T')" "$*" >>"$LOG" 2>/dev/null; }

# First value of KEY= in a config section, the rule GamesConf applies.
conf_field() { printf '%s\n' "$2" | sed -n "s/^$1=//p" | head -1; }

# Same rules as GamesConf: a header with trailing spaces counts, and only the first block is read.
sect=$(awk -v want="[$APPID]" '
    { line = $0; sub(/[ \t]+$/, "", line) }
    line == want && !seen { inside = 1; seen = 1; next }
    line ~ /^\[/          { inside = 0 }
    inside && NF && $0 !~ /^#/ { print }
' "$CONF")

GAME_ENV=""
GAME_HDR=""
GAME_GAMEMODE=0
GAME_ARGS=""
GAME_NAME=""
GAME_GPU=""
GAME_RENDERER=""
GAME_POSTLAUNCH=""
GAME_PRELAUNCH=""
GAME_UIMODE=""

if [ -z "$sect" ]; then
    echo "No config for appid $APPID in $CONF, launching with defaults." >&2
else
    GAME_ENV=$(conf_field ENV "$sect")
    GAME_HDR=$(conf_field HDR "$sect")
    GAME_GAMEMODE=$(conf_field GAMEMODE "$sect")
    GAME_ARGS=$(conf_field ARGS "$sect")
    GAME_NAME=$(conf_field NAME "$sect")
    GAME_GPU=$(conf_field GPU "$sect")
    GAME_RENDERER=$(conf_field RENDERER "$sect")
    GAME_POSTLAUNCH=$(conf_field POSTLAUNCH "$sect")
    GAME_PRELAUNCH=$(conf_field PRELAUNCH "$sect")
    GAME_UIMODE=$(conf_field UIMODE "$sect")
fi
: "${GAME_GAMEMODE:=0}"
# With no NAME=, the game is named as Steam names it.
if [ -z "$GAME_NAME" ]; then
    GAME_NAME=$("$WINSTEAM_PYTHON" "$DIR/winsteam_games.py" name "$APPID" 2>>"$LOG" | head -1)
fi
: "${GAME_NAME:=appid $APPID}"

log "=== $GAME_NAME ($APPID) env='$GAME_ENV' hdr='$GAME_HDR' gamemode=$GAME_GAMEMODE"
echo "launching: $GAME_NAME ($APPID)"

# A game whose install cannot start yet is refused, as in the launcher; NO_LAUNCH=1 is let through.
if [ "${FORCE_INSTALL_STATE:-0}" != 1 ] && [ "${NO_LAUNCH:-0}" != 1 ]; then
    _why=$("$WINSTEAM_PYTHON" "$DIR/winsteam_games.py" refusal "$APPID" 2>>"$LOG")
    _rc=$?
    if [ "$_rc" = 5 ] && [ -n "$_why" ]; then
        printf '%s cannot start yet.\n\n%s\n\nTo start it all the same: FORCE_INSTALL_STATE=1 %s %s\n' \
            "$GAME_NAME" "$_why" "$0" "$APPID" >&2
        log "refused: the install cannot start yet: $(printf '%s' "$_why" | head -1)"
        if [ ! -t 2 ] && command -v notify-send >/dev/null 2>&1; then
            timeout 10 notify-send -a WinSteam -i dialog-warning \
                "$GAME_NAME cannot start yet" "$_why" >/dev/null 2>&1
        fi
        exit 5
    elif [ "$_rc" != 0 ]; then
        echo "WARNING: the install check for $GAME_NAME could not run (exit $_rc; see $LOG). The game starts without it." >&2
        log "install check could not run (exit $_rc); the game starts without it"
    fi
    unset _why _rc
fi

# hdr enable|disable OUTPUTS, comma separated, through the display module.
hdr() {
    [ -n "$2" ] || return 0
    out=$("$WINSTEAM_PYTHON" "$DIR/winsteam_hdr.py" "$1" "$2" 2>&1); rc=$?
    HDR_SAID=$out
    printf '%s\n' "$out" >>"$LOG"
    printf '%s\n' "$out" | sed 's/^/  /'
    log "hdr $1 on $2 rc=$rc"
}

# The outputs the HDR switch reports it switched on, one per line.
hdr_switched() { printf '%s\n' "$1" | sed -n 's/^HDR enabled on \([^ ]*\) .*/\1/p'; }

# The first output the HDR switch reports in HDR, switched on now or already on, or nothing.
hdr_accepted() { printf '%s\n' "$1" | sed -nE 's/^HDR (enabled|already) on ([^ ,]+).*/\2/p' | head -1; }

# Whoever wrote the token last owns the session; other launches leave HDR and the display alone.
OWNER="$WINSTEAM_STATE/session-owner"
i_own_session() { [ "$(cat "$OWNER" 2>/dev/null)" = "$$" ]; }

# Whether pid $1 is a live launch, the test winsteam-stop.sh makes.
launch_alive() {
    case "$1" in ""|*[!0-9]*) return 1 ;; esac
    kill -0 "$1" 2>/dev/null || return 1
    tr '\0' '\n' < "/proc/$1/cmdline" 2>/dev/null | head -3 |
        grep -q 'winsteam-game\.sh$'
}

# The outputs launches switched to HDR in this session, one per line; the owner switches them off.
HDR_FILE="$WINSTEAM_STATE/session-hdr"

# Takes the session and its teardown: cleanup runs on EXIT only and a signal exits, so it runs once.
take_session() {
    launch_alive "$(cat "$OWNER" 2>/dev/null)" || rm -f "$HDR_FILE"
    printf '%s' "$$" > "$OWNER"
    trap cleanup EXIT
    trap 'exit 143' TERM
    trap 'exit 130' INT
    trap 'exit 129' HUP
}

# winsteam-stop.sh ends this sleep by name; the group silences the shell report of the killed child.
nap() { { sleep "$1"; } 2>/dev/null; }

cleanup() {
    if i_own_session; then
        if [ -n "${GPU_PREV:-}" ] && [ -x "${WINSTEAM_GPU_TOOL:-/nonexistent}" ]; then
            if "$WINSTEAM_GPU_TOOL" "$GPU_PREV" "$WINSTEAM_FLATPAK_APP" >>"$LOG" 2>&1; then
                log "gpu restored -> $GPU_PREV"
            else
                log "gpu restore FAILED"
            fi
        fi
        hdr disable "$(paste -sd, "$HDR_FILE" 2>/dev/null)"
        rm -f "$HDR_FILE" "$OWNER"
        log "cleanup done (owner)"
    else
        log "cleanup: another run owns the session, leaving HDR/display alone"
    fi
}

# Prefix-scoped: a Steam client in another Wine prefix is not this session.
running=0
client_running && running=1
prev=$(cat "$STATE" 2>/dev/null || echo "")

# A session keeps the settings it started with: its own game asks what changed, a new start records them.
changed=""
FINGERPRINT=""
if [ "$running" = "1" ] && [ "${FORCE_RESTART:-0}" != "1" ]; then
    if [ "$prev" = "$APPID" ]; then
        changed=$("$WINSTEAM_PYTHON" "$DIR/winsteam_games.py" changed "$APPID" 2>>"$LOG")
        _rc=$?
        if [ "$_rc" != 0 ] && [ "$_rc" != 3 ]; then
            echo "WARNING: $GAME_NAME's settings could not be compared with the running session's (exit $_rc; see $LOG). The session is used as it is." >&2
            log "settings check could not run (exit $_rc); the session is used as it is"
            changed=""
        fi
        unset _rc
    fi
elif ! FINGERPRINT=$("$WINSTEAM_PYTHON" "$DIR/winsteam_games.py" fingerprint "$APPID" 2>>"$LOG"); then
    FINGERPRINT=""
    log "the session's settings could not be recorded; the next launch of this game will ask"
fi

if [ "$running" = "1" ] && {
    [ "${FORCE_RESTART:-0}" = "1" ] || [ "$prev" != "$APPID" ] || [ -n "$changed" ]
}; then
    if [ "${FORCE_RESTART:-0}" = "1" ]; then
        echo "Steam is running with different session settings, restarting."
        log "restarting session: was '$prev' want '$APPID'"
        # Taken before the client goes, so the launch that owns it finds itself displaced.
        take_session
        # Only a request to a running client: the handler must not start one.
        WINSTEAM_URL_NO_COLD_START=1 "$DIR/winsteam-url-handler.sh" \
            steam://exit >/dev/null 2>&1
        n=0; while [ $n -lt 30 ] && client_running; do n=$((n+1)); nap 2; done
        # The client can go while its game and wineserver remain, so the prefix-aware stop is asked.
        if "$DIR/winsteam-stop.sh" --status >/dev/null 2>&1; then
            "$DIR/winsteam-stop.sh" >/dev/null 2>&1 || \
                "$DIR/winsteam-stop.sh" --force >/dev/null 2>&1
        fi
        running=0
    elif [ -n "$changed" ]; then
        cat >&2 <<EOF
Steam is already running with the settings $GAME_NAME had when it started.
Changed since: $changed
A game inherits the client's environment, so $GAME_NAME would run WITHOUT what
changed. Options:
  FORCE_RESTART=1 $0 $APPID    restart Steam with the settings as they are now
  $DIR/winsteam-url-handler.sh steam://rungameid/$APPID   launch anyway, as-is
EOF
        log "refused: the session was started before these settings changed: $changed"
        exit 3
    else
        # Be explicit rather than launching with silently wrong settings.
        if [ -n "$prev" ]; then
            _whose="with the environment of '$prev'"
        else
            _whose="on its own, without any game's environment"
        fi
        cat >&2 <<EOF
Steam is already running $_whose.
A game inherits the client's environment, so $GAME_NAME would run WITHOUT its
own settings (env/gamemode). Options:
  FORCE_RESTART=1 $0 $APPID    restart Steam with this game's environment
  $DIR/winsteam-url-handler.sh steam://rungameid/$APPID   launch anyway, as-is
      (wrong renderer env by construction; the game may silently render on
       the wrong backend, and the overlay can draw there as if all were well)
EOF
        log "refused: session env belongs to '${prev:-no game, the client was started on its own}'"
        exit 3
    fi
fi

# Steam Flatpak overrides can remove a variable set for the game; the launch says so.
flatpak_env_warnings() {
    _ov=$(flatpak override --user --show "$WINSTEAM_FLATPAK_APP" 2>/dev/null
          flatpak override --show "$WINSTEAM_FLATPAK_APP" 2>/dev/null)
    _gone=""
    for _kv in $1; do
        case "$_kv" in *=*) _k=${_kv%%=*} ;; *) continue ;; esac
        case ", $_gone," in *", $_k,"*) continue ;; esac
        if printf '%s\n' "$_ov" | awk -v k="$_k" '
               !set && index($0, k "=") == 1 { set = 1; gone = ($0 == k "=") }
               index($0, "unset-environment=") == 1 {
                   n = split(substr($0, 19), names, ";")
                   for (i = 1; i <= n; i++) if (names[i] == k) unset = 1
               }
               END { exit !(set ? gone : unset) }'; then
            _gone="${_gone:+$_gone, }$_k"
        fi
    done
    if [ -n "$_gone" ]; then
        echo "  WARNING: Steam's Flatpak overrides remove $_gone on the way in: the game starts without what is set here." >&2
        echo "           Delete the name from the [Environment] and unset-environment lines of the override file (flatpak override --user --show $WINSTEAM_FLATPAK_APP prints it), or use Flatseal." >&2
        log "env: WARNING flatpak overrides remove $_gone"
    fi
    unset _ov _kv _k _gone
}

if [ "${WINSTEAM_FLATPAK:-0}" = 1 ]; then
    flatpak_env_warnings "$GAME_ENV ${WINSTEAM_GLOBAL_ENV:-}"
fi

# GameMode as gamemoderun does it: the client is started with the preload, so it and the game register.
GAME_PRELOAD=""
# Whether a library is where a distribution keeps its 64-bit ones; only the tests name another root.
gamemode_library() {
    for _gl in /usr/lib /usr/lib64 /usr/lib/x86_64-linux-gnu; do
        [ -e "${WINSTEAM_GAMEMODE_ROOT:-}$_gl/$1" ] && return 0
    done
    return 1
}
# Whether a library is where a distribution keeps its 32-bit ones: /usr/lib only beside its own /usr/lib64.
gamemode_library32() {
    for _gl in /usr/lib32 /usr/lib/i386-linux-gnu; do
        [ -e "${WINSTEAM_GAMEMODE_ROOT:-}$_gl/$1" ] && return 0
    done
    [ -d "${WINSTEAM_GAMEMODE_ROOT:-}/usr/lib64" ] && [ ! -L "${WINSTEAM_GAMEMODE_ROOT:-}/usr/lib64" ] \
        && [ -e "${WINSTEAM_GAMEMODE_ROOT:-}/usr/lib/$1" ]
}
if [ "$GAME_GAMEMODE" = "1" ]; then
    if command -v gamemoderun >/dev/null 2>&1 || gamemode_library libgamemodeauto.so.0; then
        # Not a variable of the game: the wrapper preloads it into the client alone.
        GAME_PRELOAD=libgamemodeauto.so.0
        # Inside the runtime the first library cannot open the second, so it goes in already loaded.
        if [ "${WINSTEAM_FLATPAK:-0}" = 1 ] || gamemode_library libgamemode.so.0; then
            GAME_PRELOAD=libgamemodeauto.so.0:libgamemode.so.0
            # A 32-bit game loads only a 32-bit library; what a Steam Flatpak holds is not looked at.
            if [ "${WINSTEAM_FLATPAK:-0}" != 1 ] && ! gamemode_library32 libgamemodeauto.so.0 \
               && [ "$("$WINSTEAM_PYTHON" "$DIR/winsteam_renderer.py" bitness "$APPID" 2>>"$LOG")" = 32 ]; then
                echo "  gamemode: this game is 32-bit and the 32-bit GameMode library is not installed, so only the client registers, not the game itself (the package: gamemode.i686 on Fedora, libgamemodeauto0:i386 on Debian and Ubuntu, lib32-gamemode on Arch)"
                log "gamemode: 32-bit game without a 32-bit libgamemodeauto.so.0, the game itself will not register"
            else
                echo "  gamemode: game will register itself (libgamemodeauto and libgamemode preloaded)"
            fi
        else
            echo "  gamemode: libgamemode.so.0 was not found, so only libgamemodeauto is preloaded; inside the Steam Linux Runtime the game may not register"
        fi
        log "gamemode via LD_PRELOAD=$GAME_PRELOAD"
    else
        echo "  gamemode: requested but GameMode is not installed, skipping"
        log "gamemode requested but libgamemodeauto/gamemoderun not found"
    fi
fi

# GPU: a Flatpak override through WINSTEAM_GPU_TOOL before the client starts, or session variables.
GPU_PREV=""

# One warning when a GPU pinned in the Flatpak overrides beats the variables chosen for the game.
flatpak_pin_warnings() {
    _ov=$(flatpak override --user --show "$WINSTEAM_FLATPAK_APP" 2>/dev/null
          flatpak override --show "$WINSTEAM_FLATPAK_APP" 2>/dev/null)
    _pins=""; _unset=""
    for _k in DRI_PRIME __NV_PRIME_RENDER_OFFLOAD __GLX_VENDOR_LIBRARY_NAME \
              __VK_LAYER_NV_optimus VK_ICD_FILENAMES VK_LOADER_DRIVERS_DISABLE; do
        _pin=$(printf '%s\n' "$_ov" | grep -m1 "^$_k=." || true)
        [ -n "$_pin" ] || continue
        case " $GPU_ENV " in *" $_pin "*) continue ;; esac
        "$WINSTEAM_PYTHON" "$DIR/winsteam_gpu.py" pin-agrees "$GAME_GPU" "$_pin" \
            2>/dev/null && continue
        _pins="${_pins:+$_pins, }$_pin"
        _unset="$_unset --unset-env=$_k"
    done
    if [ -n "$_pins" ]; then
        echo "  WARNING: Steam's Flatpak overrides pin $_pins, which win over this game's GPU choice." >&2
        echo "           Remove them (flatpak override --user$_unset $WINSTEAM_FLATPAK_APP) or set WINSTEAM_GPU_TOOL." >&2
        log "gpu: WARNING flatpak overrides pin $_pins; they win over '$GPU_ENV'"
    fi
    unset _ov _k _pin _pins _unset
}

# UIMODE=bigpicture is the client switch -gamepadui; set early because winsteam-cef.sh reads it.
case "${GAME_UIMODE:-desktop}" in
    bigpicture) WINSTEAM_CLIENT_ARGS="-gamepadui" ;;
    *)          WINSTEAM_CLIENT_ARGS="" ;;
esac
export WINSTEAM_CLIENT_ARGS
# Acceleration that does not take effect ties nothing together, so the game keeps its own GPU.
CEF_EFFECTIVE=$WINSTEAM_CEF_MODE
if [ "$CEF_EFFECTIVE" = gpu ]; then
    . "$DIR/winsteam-cef.sh"
    # Status 1 is no GPU selected that exists here, which the block below refuses.
    winsteam_cef_resolve || :
    if [ -n "$WINSTEAM_CEF_FLAG" ] && [ -n "$WINSTEAM_CEF_CROSS_WHY" ]; then
        CEF_EFFECTIVE=software
        echo "  cef: the Steam interface is software-rendered ($WINSTEAM_CEF_GPU: $WINSTEAM_CEF_CROSS_WHY)"
        log "gpu: interface GPU acceleration on $WINSTEAM_CEF_GPU is not used ($WINSTEAM_CEF_CROSS_WHY); the game keeps its own GPU"
    elif [ -n "$WINSTEAM_CEF_FLAG" ]; then
        CEF_EFFECTIVE=software
        log "gpu: the Steam interface is not accelerated: $WINSTEAM_CEF_RESOLVED; the game keeps its own GPU"
    elif [ -n "$WINSTEAM_CEF_CROSS_WHY" ]; then
        # Accelerated, with the installed payload carrying the frames across.
        echo "  cef: the Steam interface is GPU-accelerated on $WINSTEAM_CEF_GPU and shown through system memory ($WINSTEAM_CEF_CROSS_WHY)"
        log "gpu: interface GPU acceleration on $WINSTEAM_CEF_GPU is shown through system memory ($WINSTEAM_CEF_CROSS_WHY)"
    fi
fi
case "$CEF_EFFECTIVE" in
    gpu)
        # No interface GPU saved: refused, as a game launch does not write the config.
        if [ -z "$WINSTEAM_CEF_GPU" ] ||
           ! "$WINSTEAM_PYTHON" "$DIR/winsteam_gpu.py" env "$WINSTEAM_CEF_GPU" >/dev/null 2>&1; then
            echo "ERROR: GPU acceleration for the Steam interface needs a valid GPU selection." >&2
            echo "Open WinSteam Settings and choose a Steam interface GPU." >&2
            exit 4
        fi
        if [ -z "$GAME_GPU" ] || [ "$GAME_GPU" = "auto" ]; then
            GAME_GPU=$WINSTEAM_CEF_GPU
            log "gpu: game follows accelerated interface GPU $GAME_GPU"
        elif ! "$WINSTEAM_PYTHON" "$DIR/winsteam_gpu.py" same \
                 "$WINSTEAM_CEF_GPU" "$GAME_GPU"; then
            if [ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] ||
               ! "$WINSTEAM_PYTHON" "$DIR/winsteam_gpu.py" confirm \
                   "$WINSTEAM_CEF_GPU" "$GAME_GPU"; then
                echo "ERROR: the game GPU must match the accelerated Steam interface GPU." >&2
                echo "Change either GPU in the WinSteam launcher or Settings." >&2
                exit 4
            fi
            GAME_GPU=$WINSTEAM_CEF_GPU
            log "gpu: conflict accepted, using interface GPU $GAME_GPU for both"
        fi
        ;;
esac

# From here on the launch switches things and starts the client, so it owns the session.
i_own_session || take_session

if [ -n "$GAME_GPU" ] && [ "$GAME_GPU" != "auto" ]; then
    GPU_ENV=$("$WINSTEAM_PYTHON" "$DIR/winsteam_gpu.py" env "$GAME_GPU" 2>>"$LOG")
    if [ -z "$GPU_ENV" ]; then
        echo "  WARNING: no GPU matches '$GAME_GPU' on this machine - leaving it alone" >&2
        log "gpu: no match for '$GAME_GPU'"
    elif [ "${WINSTEAM_FLATPAK:-0}" = 1 ] && [ -x "${WINSTEAM_GPU_TOOL:-/nonexistent}" ]; then
        GPU_PREV=$("$WINSTEAM_PYTHON" "$DIR/winsteam_gpu.py" current 2>>"$LOG")
        if [ "$GPU_PREV" = "$GAME_GPU" ]; then
            echo "  gpu: already on $GAME_GPU"; log "gpu: already $GAME_GPU"
            GPU_PREV=""
        elif "$WINSTEAM_GPU_TOOL" "$GAME_GPU" "$WINSTEAM_FLATPAK_APP" >>"$LOG" 2>&1; then
            echo "  gpu: $GPU_PREV -> $GAME_GPU (restored on exit)"
            log "gpu switched $GPU_PREV -> $GAME_GPU"
        else
            echo "  WARNING: GPU switch to $GAME_GPU failed" >&2
            log "gpu switch FAILED"; GPU_PREV=""
        fi
    else
        # Native, or Flatpak with no profile script: the variables go in the session environment.
        GAME_ENV="$GAME_ENV $GPU_ENV"
        echo "  gpu: $GAME_GPU via $GPU_ENV"
        log "gpu env: $GPU_ENV"
        if [ "${WINSTEAM_FLATPAK:-0}" = 1 ]; then
            flatpak_pin_warnings
        fi
    fi
fi

# What the overlay needs differs per renderer; the helper prints it as VAR=VALUE lines.
if [ -f "$DIR/winsteam_renderer.py" ]; then
    _rerr="${TMPDIR:-/tmp}/.winsteam-render.$$"
    # The helper gets the game ENV so it merges WINEDLLOVERRIDES instead of replacing it.
    RENDER_OUT=$(WINSTEAM_GAME_ENV="$GAME_ENV" \
                 "$WINSTEAM_PYTHON" "$DIR/winsteam_renderer.py" prepare "$APPID" \
                 "${GAME_RENDERER:-auto}" 2>"$_rerr")
    if [ -s "$_rerr" ]; then
        cat "$_rerr"
        cat "$_rerr" >> "$LOG" 2>/dev/null
    fi
    rm -f "$_rerr"
    # Appended, so the merged values win over the raw ENV= copies they subsume.
    [ -n "$RENDER_OUT" ] && GAME_ENV="$GAME_ENV $(printf '%s' "$RENDER_OUT" | tr '\n' ' ')"
else
    echo "  WARNING: winsteam_renderer.py is missing; the renderer is not prepared" >&2
    log "renderer: winsteam_renderer.py missing, not prepared"
fi

hdr enable "$GAME_HDR"
# Kept for the teardown: what this launch switched on, beside what an earlier one left on.
for _o in $(hdr_switched "${HDR_SAID:-}"); do
    grep -qxF "$_o" "$HDR_FILE" 2>/dev/null || printf '%s\n' "$_o" >> "$HDR_FILE"
done
unset _o

# The first output in HDR becomes the primary monitor so the game opens on the HDR monitor.
if [ -n "$GAME_HDR" ] && [ -z "${WAYLANDDRV_PRIMARY_MONITOR+set}" ]; then
    case " $GAME_ENV ${WINSTEAM_GLOBAL_ENV:-} " in
        *" WAYLANDDRV_PRIMARY_MONITOR="*) ;;
        *)  _hdr_primary=$(hdr_accepted "${HDR_SAID:-}")
            if [ -n "$_hdr_primary" ]; then
                GAME_ENV="$GAME_ENV WAYLANDDRV_PRIMARY_MONITOR=$_hdr_primary"
                echo "  hdr: $_hdr_primary is the primary monitor for this session"
                log "hdr: WAYLANDDRV_PRIMARY_MONITOR=$_hdr_primary (first ticked output in HDR)"
            else
                echo "  hdr: no output was switched to HDR, the primary monitor is left to the desktop"
                log "hdr: no output was switched to HDR; WAYLANDDRV_PRIMARY_MONITOR is left to the desktop"
            fi
            unset _hdr_primary ;;
    esac
fi

# A game that asks whether HDR is on is told so once an output of this launch is in HDR.
if [ -n "$(hdr_accepted "${HDR_SAID:-}")" ] && [ -z "${DXVK_HDR+set}${DXVK_NO_HDR+set}" ]; then
    case " $GAME_ENV ${WINSTEAM_GLOBAL_ENV:-} " in
        *" DXVK_HDR="*|*" DXVK_NO_HDR="*) ;;
        *)  GAME_ENV="$GAME_ENV DXVK_HDR=1"
            echo "  hdr: DXVK_HDR=1 for this session, so the game is told HDR is on"
            log "hdr: DXVK_HDR=1 added (an output of this launch is in HDR)" ;;
    esac
fi

# A session that is reused was started with these settings, so its client is in this UI mode already.
if [ -n "$WINSTEAM_CLIENT_ARGS" ]; then
    if [ "$running" = "1" ]; then
        echo "  uimode: bigpicture (the running client was started with it)"
        log "uimode: bigpicture, as the running client was started"
    else
        echo "  uimode: bigpicture (client starts with $WINSTEAM_CLIENT_ARGS)"
        log "uimode: bigpicture via $WINSTEAM_CLIENT_ARGS"
    fi
fi

# ARGS go to LaunchOptions in localconfig.vdf, written only while the client is down.
if [ -n "$GAME_ARGS" ] && [ -f "$DIR/winsteam_launchopts.py" ]; then
    if [ "$running" = "0" ]; then
        if "$WINSTEAM_PYTHON" "$DIR/winsteam_launchopts.py" args "$APPID" "$GAME_ARGS" >>"$LOG" 2>&1; then
            echo "  args: launch options set"
            log "args set: $GAME_ARGS"
        else
            echo "  WARNING: could not set launch options, args will not apply" >&2
            log "args: FAILED to set"
        fi
    else
        echo "  args: client already up; its launch options are unchanged for this session" >&2
        log "args: skipped, client running"
    fi
fi

# A Proton mapping keeps the Linux client from changing this game; not for NO_LAUNCH=1.
if [ "${NO_LAUNCH:-0}" != 1 ] && [ -f "$DIR/winsteam_linux_mapping.py" ]; then
    _lm=$("$WINSTEAM_PYTHON" "$DIR/winsteam_linux_mapping.py" add "$APPID" 2>>"$LOG")
    if [ -n "$_lm" ]; then
        echo "  linux client: $_lm"
        log "linux client: $_lm"
    fi
    unset _lm
fi

if [ "$running" = "0" ]; then
    echo "  starting Windows Steam with this game's environment..."
    winsteam_note_session "$APPID" "$FINGERPRINT"
    # The game's variables are exported in the wrapper's process alone, so no helper here inherits one.
    (
        # Read first: a variable of the game may be named like one of this script's own.
        set -- "$DIR/run-winsteam-safe.sh" "$GAME_PRELOAD" "$APPID" "$FINGERPRINT"
        # shellcheck disable=SC2086
        [ -z "$GAME_ENV" ] || export $GAME_ENV
        # The wrapper records whose session this is; a start without the name is the client on its own.
        export WINSTEAM_GAME_PRELOAD="$2" WINSTEAM_SESSION_APPID="$3" \
               WINSTEAM_SESSION_FINGERPRINT="$4"
        exec "$1"
    ) >>"$LOG" 2>&1 &
    safe_pid=$!
    n=0
    while [ $n -lt 120 ]; do
        client_running && break
        # A launcher that has exited without a client refused, so the wait ends.
        if ! kill -0 "$safe_pid" 2>/dev/null; then
            nap 2                     # a moment for a just-forked client
            client_running && break
            echo "Windows Steam did not start, see $LOG" >&2
            log "launcher exited before the client came up"
            exit 1
        fi
        n=$((n + 1)); nap 2
    done
    if ! client_running; then
        echo "Windows Steam failed to start, see $LOG" >&2
        log "client never came up"
        exit 1
    fi
    nap 10        # let the client finish logging in before dispatching a URL
else
    echo "  reusing the running session (same game)"
fi

if [ "${NO_LAUNCH:-0}" = "1" ]; then
    echo "  NO_LAUNCH=1, session ready, not launching."
    exit 0
fi
# PRELAUNCH runs detached once the client is up and before the game is dispatched; it is not killed.
if [ -n "$GAME_PRELAUNCH" ]; then
    echo "  prelaunch: $GAME_PRELAUNCH"
    log "prelaunch: $GAME_PRELAUNCH"
    ( cd "$DIR" && sh -c "$GAME_PRELAUNCH" >>"$LOG" 2>&1 ) &
    # Give a resident tool a moment to be up before the game starts.
    nap 2
fi

echo "  dispatching steam://rungameid/$APPID"
"$DIR/winsteam-url-handler.sh" "steam://rungameid/$APPID" >>"$LOG" 2>&1
log "dispatched rungameid/$APPID rc=$?"

# The client log names the launched exe; its ProcID is a Wine pid and means nothing to the host.
CLOG="$PREFIX_STEAM/logs/console_log.txt"

# Match order: install folder in a command line, the exe name, a prefix process working in the tree.
resolve_game_pid() {
    exe="$1"; dir="$2"
    # The logged exe can be a launcher that exits early; the install folder finds the real game.
    if [ -n "$dir" ]; then
        # pgrep -f also matches this script, so its own pid is excluded.
        p=$(pgrep -f "\\\\$dir\\\\" 2>/dev/null | grep -vx "$$" | tail -1)
        [ -n "$p" ] && { printf '%s' "$p"; return 0; }
    fi
    if [ -n "$exe" ]; then
        p=$(pgrep -x "$(printf '%.15s' "$exe")" 2>/dev/null | head -1)
        [ -n "$p" ] && { printf '%s' "$p"; return 0; }
    fi
    # A game started by a relative path has empty comm and argv[0]: match by working directory.
    [ -n "$dir" ] || return 1
    _rg_pfx=${WINSTEAM_PREFIX%/}; p=""
    for _rg_d in /proc/[0-9]*; do
        _rg_q=${_rg_d#/proc/}
        [ "$_rg_q" = "$$" ] && continue
        grep -zFqx -e "WINEPREFIX=$_rg_pfx" -e "WINEPREFIX=$_rg_pfx/" \
            "$_rg_d/environ" 2>/dev/null || continue
        _rg_cwd=$(readlink "$_rg_d/cwd" 2>/dev/null) || continue
        case "$_rg_cwd/" in *"/steamapps/common/$dir/"*) ;; *) continue ;; esac
        if [ -z "$p" ] || [ "$_rg_q" -gt "$p" ]; then p=$_rg_q; fi
    done
    [ -n "$p" ] && printf '%s' "$p"
}
# POSTLAUNCH runs once the game is up, with GAMEPID exported, for tools that attach to a process.
if [ -n "$GAME_POSTLAUNCH" ]; then
    n=0
    while [ $n -lt 90 ]; do
        n=$((n + 1))
        LINE=$(grep -a "Game process updated : AppID $APPID " "$CLOG" 2>/dev/null | tail -1)
        EXE=$(printf '%s' "$LINE" | grep -oE '[^\\"]+\.exe' | tail -1)
        GDIR=$(printf '%s' "$LINE" | grep -oE 'steamapps\\common\\[^\\"]+' | head -1 | sed 's/.*\\//')
        if [ -n "$EXE" ] || [ -n "$GDIR" ]; then
            GPID=$(resolve_game_pid "$EXE" "$GDIR")
            if [ -n "$GPID" ]; then
                if [ -n "$GAME_POSTLAUNCH" ]; then
                    echo "  postlaunch: $GAME_POSTLAUNCH (pid $GPID)"
                    log "postlaunch: $GAME_POSTLAUNCH (pid $GPID)"
                    # Backgrounded: these tools poll for the process and would hold up the launch.
                    ( cd "$DIR" && GAMEPID="$GPID" GAMEEXE="$EXE" \
                      sh -c "$GAME_POSTLAUNCH" >>"$LOG" 2>&1 ) &
                fi
                break
            fi
        fi
        nap 2
    done
fi

# Hold until the client exits so HDR/gamemode are torn down at the right time.
while client_running; do nap 10; done
log "client exited"
