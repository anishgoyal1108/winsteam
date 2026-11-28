#!/bin/sh
# winsteam-game.sh: launch a Steam game under Windows Steam with per-game
# environment, HDR and gamemode.
#
# THE CONSTRAINT THAT DICTATES THIS DESIGN
# Windows Steam has no %command% and no per-game environment field, so the usual
# Linux trick is unavailable. Three other routes were tried and rejected:
#
#   * IFEO Debugger (intercept game.exe in the registry): wine does not
#     implement it. Verified empirically: zero "Image File Execution Options"
#     references anywhere in the wine dist, and a live Debugger key never fired.
#   * dxvk.conf per game directory: works, and IS worth using for DXVK-only
#     settings, but vkd3d-proton has no config file at all (env vars only), so
#     it cannot cover DX12 titles.
#   * Setting env after the client is up: impossible. Games are spawned by
#     steam.exe and inherit ITS environment, which is fixed once it starts.
#
# That last point is the whole reason this script exists: to control a game's
# environment you must set it BEFORE the Steam client starts. So one Steam
# session is scoped to one game's config, and the game is then launched into it
# via steam://rungameid.
#
# Usage:
#   ./winsteam-game.sh <appid>
#   ./winsteam-game.sh 3489700
#
#   FORCE_RESTART=1   if a Steam session is already up with the wrong env,
#                     shut it down and restart with this game's env
#   NO_LAUNCH=1       set up the session but do not fire rungameid
#   FORCE_INSTALL_STATE=1
#                     start a game whose install is not ready (unfinished,
#                     a newer build pending, another platform's files);
#                     without it such a start ends here with rc 5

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

# First value of KEY= in a config section, or empty. Only the first wins, the
# same rule GamesConf applies, so a duplicated key cannot shadow the one above.
conf_field() { printf '%s\n' "$2" | sed -n "s/^$1=//p" | head -1; }

# The LD_PRELOAD assignment that registers a game with GameMode. Appends to a
# preload already in effect rather than replacing it, so an existing shim is
# not dropped when gamemode is switched on.
gamemode_preload() {
    if [ -n "$1" ]; then
        printf 'LD_PRELOAD=%s:libgamemodeauto.so.0' "$1"
    else
        printf 'LD_PRELOAD=libgamemodeauto.so.0'
    fi
}

# --- parse the [appid] section ---
# Same rules as GamesConf in winsteam/games.py: a trailing-space header still
# counts, and only the FIRST block for an appid is read.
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
# With no NAME= (no section at all: a desktop entry, the command line), the
# game is named as Steam names it, from its manifest or the app cache,
# rather than "appid N" in every message below, the refusal and its
# notification included.
if [ -z "$GAME_NAME" ]; then
    GAME_NAME=$(python3 "$DIR/winsteam_games.py" name "$APPID" 2>>"$LOG" | head -1)
fi
: "${GAME_NAME:=appid $APPID}"

log "=== $GAME_NAME ($APPID) env='$GAME_ENV' hdr='$GAME_HDR' gamemode=$GAME_GAMEMODE"
echo "launching: $GAME_NAME ($APPID)"

# --- can the game start here at all? -----------------------------------------
# The launcher refuses Play for a game that is installed and cannot start yet:
# the install is unfinished, Steam wants a newer build, or the files are
# another platform's (a library shared with the Linux client) or gone. A
# desktop entry and the command line come here without the launcher, so the
# same refusal is made here, or the game goes to a client that cannot run
# it. Asked before anything is switched or started, and said as the launcher
# says it: on stderr, in the log, and as a notification when nobody is at a
# terminal (a desktop entry). A start that only opens the session for the
# game (NO_LAUNCH=1) is let through: that is how its update gets done.
# A check that cannot run (any other exit, or exit 5 with no reason: a
# broken install of WinSteam, a Python error) says nothing about the game.
# The start goes on, with a warning on stderr and in the log.
if [ "${FORCE_INSTALL_STATE:-0}" != 1 ] && [ "${NO_LAUNCH:-0}" != 1 ]; then
    _why=$(python3 "$DIR/winsteam_games.py" refusal "$APPID" 2>>"$LOG")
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

# kscreen-doctor EXITS 0 FOR AN UNKNOWN OUTPUT. It prints "Output with name or
# uuid X not found" and still returns success, so its `rc=$?` reads rc=0 for
# a game that points at DP-1 -- a connector that exists on the 9060 XT but has
# nothing plugged into it -- while the game runs in SDR. Check the output
# exists first, and say so loudly when it does not.
# HDR is applied through the display module, which knows how to do it on KDE,
# Hyprland and Sway and says so honestly when it cannot. kscreen-doctor alone
# does nothing on any other desktop, and the game would run in SDR with no
# message.
#
# GAME_HDR may name several outputs, comma separated, so a multi-monitor setup
# can switch together rather than one display at a time.
#
# `hdr enable|disable OUTPUTS`. The switch says "HDR already on NAME" for an
# output that was in HDR before and leaves it alone, and the launch switches
# off at the end only what it switched on (HDR_FILE): an output the user keeps
# in HDR on the desktop stays in HDR after the game.
hdr() {
    [ -n "$2" ] || return 0
    out=$(python3 "$DIR/winsteam_hdr.py" "$1" "$2" 2>&1); rc=$?
    HDR_SAID=$out
    printf '%s\n' "$out" >>"$LOG"
    printf '%s\n' "$out" | sed 's/^/  /'
    log "hdr $1 on $2 rc=$rc"
}

# The outputs the HDR switch reports it switched on, one per line, from what
# it printed ("HDR enabled on NAME ...").
hdr_switched() { printf '%s\n' "$1" | sed -n 's/^HDR enabled on \([^ ]*\) .*/\1/p'; }

# The first output the HDR switch reports in HDR, switched on now or already
# on before ("HDR already on NAME ..."), or nothing. It prints them in the
# order they were ticked. An output it passed over (not plugged in, not used
# by the desktop, no HDR in its EDID) or could not switch has no such line.
hdr_accepted() { printf '%s\n' "$1" | sed -nE 's/^HDR (enabled|already) on ([^ ,]+).*/\2/p' | head -1; }

# Ownership token. Overlapping invocations would stomp each other: launching
# game B restarts the client, game A's still-running instance sees steam.exe
# vanish, decides "client exited" and runs ITS cleanup -- which disables HDR one
# second after B enabled it. Observed live:
#
#   09:51:41 [Stellar Blade] hdr enable on DP-2 rc=0
#   09:51:42 [Super Battle Golf] client exited
#   09:51:42 [Super Battle Golf] hdr disable on DP-2 rc=0
#
# Whoever writes the token last owns the session; everyone else leaves shared
# state (HDR, the display) alone.
#
# The token is taken where the launch starts to change something shared (see
# take_session), not at the top: a launch refused further down (another
# game's session, rc 3) must not write it, or the launch that really owns the
# session sees itself displaced and leaves HDR on at its end.
OWNER="$WINSTEAM_STATE/session-owner"
i_own_session() { [ "$(cat "$OWNER" 2>/dev/null)" = "$$" ]; }

# Whether pid $1 is a live launch, the test winsteam-stop.sh makes: a token
# whose pid now belongs to something else names nobody.
launch_alive() {
    case "$1" in ""|*[!0-9]*) return 1 ;; esac
    kill -0 "$1" 2>/dev/null || return 1
    tr '\0' '\n' < "/proc/$1/cmdline" 2>/dev/null | head -3 |
        grep -q 'winsteam-game\.sh$'
}

# The outputs WinSteam launches switched to HDR in this session, one per
# line; the owner switches these off at the end, and nothing else.
HDR_FILE="$WINSTEAM_STATE/session-hdr"

# Take the session, and with it the teardown. The traps are set here, with
# the token: before this nothing is switched and an exit leaves nothing to
# put back. cleanup runs on EXIT only, and a signal exits, so a TERM (the
# desktop ending the launch, a stop) tears down once and the launch ends.
# A handler that ran cleanup itself on INT, TERM and HUP would put HDR and
# the GPU profile back, go on waiting for a client that is still up, and run
# cleanup again when it finally leaves.
#
# The outputs switched by a launch that is still alive (a FORCE_RESTART, or
# the same game started again) stay on the list for this one to put back.
# A list whose launch is gone is dropped: what it named was not put back,
# and is the user's now, as an output that was already on is.
take_session() {
    launch_alive "$(cat "$OWNER" 2>/dev/null)" || rm -f "$HDR_FILE"
    printf '%s' "$$" > "$OWNER"
    trap cleanup EXIT
    trap 'exit 143' TERM
    trap 'exit 130' INT
    trap 'exit 129' HUP
}

# Every wait from here on goes through nap. winsteam-stop.sh ends the sleep of
# the launch that owns the session so that it looks at the client at once, and
# the shell reports a child that died of a signal: the Run Log would show
# "Terminated  sleep 10" at every stop. The report goes to the shell's stderr
# while the group runs, which is the one place it can be silenced; the sleep
# stays a direct child named sleep, which is how the stop script finds it.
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

# --- is a session already up, and is it the right one? ---
# Prefix-scoped, not a bare `pgrep steam.exe`: a Steam client running in a
# different wine prefix (a plain ~/.wine install) is not ours, and matching it
# would refuse every launch with no way out. winsteam-stop.sh --status only
# counts processes whose environment names this prefix.
running=0
client_running && running=1
prev=$(cat "$STATE" 2>/dev/null || echo "")

if [ "$running" = "1" ] && {
    [ "${FORCE_RESTART:-0}" = "1" ] || [ "$prev" != "$APPID" ]
}; then
    if [ "${FORCE_RESTART:-0}" = "1" ]; then
        echo "Steam is running with different session settings, restarting."
        log "restarting session: was '$prev' want '$APPID'"
        # Taken before the client goes: the launch that owns it sees it gone
        # and must find itself displaced, or it puts HDR back under this one.
        take_session
        # Only a request to the running client: if it has left since the
        # check above, the handler would otherwise start one (rc 3 instead).
        WINSTEAM_URL_NO_COLD_START=1 "$DIR/winsteam-url-handler.sh" \
            steam://exit >/dev/null 2>&1
        n=0; while [ $n -lt 30 ] && client_running; do n=$((n+1)); nap 2; done
        # The client can disappear while its game and wineserver remain. Ask
        # the prefix-aware backend instead of checking only Steam and CEF.
        if "$DIR/winsteam-stop.sh" --status >/dev/null 2>&1; then
            "$DIR/winsteam-stop.sh" >/dev/null 2>&1 || \
                "$DIR/winsteam-stop.sh" --force >/dev/null 2>&1
        fi
        running=0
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

# Steam's Flatpak overrides can remove a variable set for the game; a launch from a menu entry or a link says so here.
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

# --- per-game gamemode ---
# This uses gamemoderun's actual mechanism, which is simply
# LD_PRELOAD=libgamemodeauto.so.0 -- the preloaded library registers its own
# process with the GameMode daemon on startup and releases on exit.
#
# The game is started by steam.exe inside the prefix, and the preload still
# reaches it: with the preload set in the session environment, steam.exe
# carries libgamemodeauto in its environ, `gamemoded -s` reports active, and
# steam.exe itself sits at nice -2 -- the per-process tuning is applied. The
# preload is inherited by children, so the game registers itself the same way.
#
# So nothing polls the client log, parses "Game process updated" (which some
# launchers never emit) or keeps a holder running, and the daemon releases
# when the processes exit rather than when this script remembers to clean up.

# GameMode, the way gamemoderun does it.
#
# A placeholder client (`gamemoderun sleep`) would switch on GameMode's
# SYSTEM-wide effects (CPU governor, GPU performance level), because those
# apply as soon as any client registers -- but not the PER-PROCESS work
# GameMode exists for: scheduling policy, nice level and I/O priority are
# applied to the pid that asks, and that pid would be a sleep.
#
# gamemoderun is not magic: it sets LD_PRELOAD=libgamemodeauto.so.0 and execs.
# The preload is inherited by every child, so putting it in the session
# environment makes the client AND the game register themselves -- which is
# exactly what wrapping the game would do, and is available here even though
# Windows Steam has no %command%. GameMode refcounts clients, so several
# registering is normal and it releases when the last one exits.
if [ "$GAME_GAMEMODE" = "1" ]; then
    if command -v gamemoderun >/dev/null 2>&1 || \
       [ -e /usr/lib/libgamemodeauto.so.0 ] || \
       [ -e /usr/lib/x86_64-linux-gnu/libgamemodeauto.so.0 ]; then
        # Append rather than assign: something else may already be preloaded.
        GAME_ENV="$GAME_ENV $(gamemode_preload "${LD_PRELOAD:-}")"
        echo "  gamemode: game will register itself (libgamemodeauto preloaded)"
        log "gamemode via LD_PRELOAD=libgamemodeauto.so.0"
    else
        echo "  gamemode: requested but GameMode is not installed, skipping"
        log "gamemode requested but libgamemodeauto/gamemoderun not found"
    fi
fi

# --- per-game GPU selection ---
# Only for the rare title that needs it; empty means leave everything alone,
# which is right for the overwhelming majority of machines that have one GPU.
#
# Two very different mechanisms, chosen by how Steam is installed:
#
#   Flatpak   A sandbox override, applied by an external profile script if the
#             user configured one (WINSTEAM_GPU_TOOL). Overrides have to outlive
#             this process, which an exported variable cannot do, and they are
#             only read when the sandbox starts -- so this must happen before
#             the client launches. Restarting the client is already part of the
#             flow, so that ordering is free.
#
#   Native    Environment variables in the session: DRI_PRIME for Mesa, the
#             __NV_PRIME/VK_ICD set for NVIDIA. No sandbox, nothing to restore.
#
# The selector is resolved against the GPUs actually present, so "nvidia",
# "amd", "intel", a card index or a PCI id all work, and a machine with three
# GPUs is not forced into a two-way choice.
GPU_PREV=""

# `flatpak run` lays the app's own [Environment] overrides over what it
# inherits, so a GPU pinned there (DRI_PRIME=..., the __NV_PRIME set) beats the
# variables chosen for the game, and the game starts on the pinned card while
# the log claims the other one. Measured: GPU=card1 (AMD) logged
# DRI_PRIME=pci-0000_07_00_0 and the game process had the override's
# DRI_PRIME=10de:2b85. Say so.
#
# Only for a pin that steers somewhere else. Comparing the strings would warn
# twice on every launch of a game that chose the pinned card itself:
# DRI_PRIME=10de:2b85 names the same card the game selected by its PCI slot,
# and VK_LOADER_DRIVERS_DISABLE=*radeon*,*lvp* switches off drivers an NVIDIA
# game never uses. winsteam_gpu.py pin-agrees compares what they select.
#
# One warning for all of them, not one per variable: it is one fact (the
# overrides choose the GPU), and its one command removes them all at once.
flatpak_pin_warnings() {
    _ov=$(flatpak override --user --show "$WINSTEAM_FLATPAK_APP" 2>/dev/null
          flatpak override --show "$WINSTEAM_FLATPAK_APP" 2>/dev/null)
    _pins=""; _unset=""
    for _k in DRI_PRIME __NV_PRIME_RENDER_OFFLOAD __GLX_VENDOR_LIBRARY_NAME \
              __VK_LAYER_NV_optimus VK_ICD_FILENAMES VK_LOADER_DRIVERS_DISABLE; do
        _pin=$(printf '%s\n' "$_ov" | grep -m1 "^$_k=." || true)
        [ -n "$_pin" ] || continue
        case " $GPU_ENV " in *" $_pin "*) continue ;; esac
        python3 "$DIR/winsteam_gpu.py" pin-agrees "$GAME_GPU" "$_pin" \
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

# GPU-accelerated CEF and games launched by Steam inherit the same graphics
# environment. An unspecified game follows the interface GPU. A conflicting
# explicit choice must be acknowledged, then the interface GPU is used for both
# for this launch. The graphical launcher also saves that aligned choice.
# Which arguments the client starts with for this game's UI mode (the reason
# is under "client UI mode" below). Decided this early: the block after this
# asks winsteam-cef.sh, which reads them.
case "${GAME_UIMODE:-desktop}" in
    bigpicture) WINSTEAM_CLIENT_ARGS="-gamepadui" ;;
    *)          WINSTEAM_CLIENT_ARGS="" ;;
esac
export WINSTEAM_CLIENT_ARGS
# Acceleration that does not take effect ties nothing together, so the game
# keeps whatever GPU it was given. winsteam-cef.sh renders the interface in
# software in two cases: the build can present across GPUs neither by itself
# nor with the cross-GPU CEF payload, or the interface would not render on a
# GPU the desktop is shown on, which does not apply to a build with the
# payload installed. Big Picture follows the same rules (winsteam-cef.sh).
# The configured mode is left as it is for run-winsteam-safe.sh, which logs
# why it fell back.
CEF_EFFECTIVE=$WINSTEAM_CEF_MODE
if [ "$CEF_EFFECTIVE" = gpu ]; then
    . "$DIR/winsteam-cef.sh"
    # Exit status 1 is "no GPU selected that exists here", which the block
    # below refuses with its own message.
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
        # No interface GPU saved: refused, and the user is sent to Settings.
        # A game launch does not write the config. The launcher's Play is
        # the other half of this rule (Launcher.ensure_gpu_alignment): it
        # picks the first GPU and saves it before it runs this script.
        if [ -z "$WINSTEAM_CEF_GPU" ] ||
           ! python3 "$DIR/winsteam_gpu.py" env "$WINSTEAM_CEF_GPU" >/dev/null 2>&1; then
            echo "ERROR: GPU acceleration for the Steam interface needs a valid GPU selection." >&2
            echo "Open WinSteam Settings and choose a Steam interface GPU." >&2
            exit 4
        fi
        if [ -z "$GAME_GPU" ] || [ "$GAME_GPU" = "auto" ]; then
            GAME_GPU=$WINSTEAM_CEF_GPU
            log "gpu: game follows accelerated interface GPU $GAME_GPU"
        elif ! python3 "$DIR/winsteam_gpu.py" same \
                 "$WINSTEAM_CEF_GPU" "$GAME_GPU"; then
            if [ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] ||
               ! python3 "$DIR/winsteam_gpu.py" confirm \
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

# From here on the launch switches things (the GPU profile, HDR) and starts
# the client: it owns the session now, unless a restart above took it.
i_own_session || take_session

if [ -n "$GAME_GPU" ] && [ "$GAME_GPU" != "auto" ]; then
    GPU_ENV=$(python3 "$DIR/winsteam_gpu.py" env "$GAME_GPU" 2>>"$LOG")
    if [ -z "$GPU_ENV" ]; then
        echo "  WARNING: no GPU matches '$GAME_GPU' on this machine - leaving it alone" >&2
        log "gpu: no match for '$GAME_GPU'"
    elif [ "${WINSTEAM_FLATPAK:-0}" = 1 ] && [ -x "${WINSTEAM_GPU_TOOL:-/nonexistent}" ]; then
        GPU_PREV=$(python3 "$DIR/winsteam_gpu.py" current 2>>"$LOG")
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
        # Native, or Flatpak with no profile script: put the variables in the
        # session environment, which the client and its children inherit.
        GAME_ENV="$GAME_ENV $GPU_ENV"
        echo "  gpu: $GAME_GPU via $GPU_ENV"
        log "gpu env: $GPU_ENV"
        if [ "${WINSTEAM_FLATPAK:-0}" = 1 ]; then
            flatpak_pin_warnings
        fi
    fi
fi

# --- per-renderer Steam-overlay prerequisites ---------------------------------
# Each rendering engine needs a different thing before the overlay can draw:
#   d7vk         PROTON_D7VK_DDRAW=1 installs D7VK's ddraw.dll; the overlay
#                composites in D7VK's Vulkan present path through Steam's
#                implicit layer, loaded by a real Khronos loader staged as
#                vulkan-1.dll next to the game executable (the patch-40
#                D7VK build tries that name first)
#   dxwrapper    the wrapper converts legacy calls to the system DXVK D3D9 path
#   d3d9         nothing, it always worked
#   dxvk/vkd3d   nothing: DXVK 3.1+ ships hot-patchable DXGI entry points
#   vulkan       the real Khronos loader next to the game exe, plus
#                WINEDLLOVERRIDES=vulkan-1=n,b and the layer's enable_environment
#                key -- wine's builtin loader never reads the Windows implicit
#                layer registry, so Steam's Vulkan overlay layer is otherwise
#                never loaded at all.
# RENDERER= in the conf declares it; blank means auto-detect. The helper prints
# VAR=VALUE lines on stdout and commentary on stderr.
if [ -f "$DIR/winsteam_renderer.py" ]; then
    _rerr="${TMPDIR:-/tmp}/.winsteam-render.$$"
    # The helper gets the game's own ENV so it can MERGE WINEDLLOVERRIDES rather
    # than replace it -- Black Ops III sets dsound=n,b, and a native-Vulkan title
    # that also needed a dsound override would otherwise silently lose one.
    RENDER_OUT=$(WINSTEAM_GAME_ENV="$GAME_ENV" \
                 python3 "$DIR/winsteam_renderer.py" prepare "$APPID" \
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
# Kept for the teardown: what this launch switched on, beside what a launch
# it took the session from switched and has not put back.
for _o in $(hdr_switched "${HDR_SAID:-}"); do
    grep -qxF "$_o" "$HDR_FILE" 2>/dev/null || printf '%s\n' "$_o" >> "$HDR_FILE"
done
unset _o

# A game asks Windows whether HDR is on for the monitor it is on, and on this
# build an HDR10 swapchain only comes up as HDR10 on Wine's primary monitor
# (measured with a D3D11 test program: on the other monitor of two
# the swapchain was sRGB although Windows reported HDR for it). So the first
# ticked output that is in HDR, switched now or already on before, is made
# Wine's primary monitor for this session, which is also where a fullscreen
# game opens. An explicit WAYLANDDRV_PRIMARY_MONITOR, per game, global or from
# the caller, wins.
#
# One the switch reports in HDR, not merely the first one ticked: the switch
# passes over some outputs (a capture device, an unplugged monitor), and the
# game must not be told to open on a monitor Wine may not have. With none in HDR
# the choice is left to run-winsteam-safe.sh, which asks the desktop.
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

# --- start the client with this game's environment, if needed ---
# --- client UI mode -----------------------------------------------------------
# Which UI the Steam client starts in:
#   UIMODE=desktop      (default) an ordinary window
#   UIMODE=bigpicture             the fullscreen gamepad UI, via -gamepadui
#
# HKCU\Software\Valve\Steam\StartupMode in user.reg is the wrong mechanism.
# user.reg may only be edited while nothing holds the prefix open, because
# wineserver rewrites it from memory on shutdown, so an edit would be skipped
# whenever the client is up -- which is the normal case. And Steam rewrites
# StartupMode from whatever mode it exited in, so the value would have to be
# reapplied on every launch and would still race the client.
#
# -gamepadui is the client's own switch (this build's steam.exe and SteamUI.dll
# both carry it, alongside -bigpicture and -tenfoot). It is applied when the
# client starts, needs no prefix access, and Steam cannot undo it by rewriting
# its own config. run-winsteam-safe.sh appends WINSTEAM_CLIENT_ARGS to the
# client's command line. The variable is set above the GPU selection, which
# needs to know the mode.

# The UI mode is decided when the client starts, so a session that is already up
# keeps the mode it was started with. Say that plainly rather than printing
# something that implies the setting was applied.
if [ -n "$WINSTEAM_CLIENT_ARGS" ]; then
    if [ "$running" = "1" ]; then
        echo "  uimode: bigpicture requested, but the client is already running" >&2
        echo "          and keeps the UI mode it started in. To switch:" >&2
        echo "          FORCE_RESTART=1 $0 $APPID" >&2
        log "uimode: bigpicture not applied, client already running"
    else
        echo "  uimode: bigpicture (client starts with $WINSTEAM_CLIENT_ARGS)"
        log "uimode: bigpicture via $WINSTEAM_CLIENT_ARGS"
    fi
fi

# --- ARGS -> the client's per-app launch options ------------------------------
# There is no %command% and no way to smuggle arguments through
# steam://rungameid, so they have to be written where Windows Steam actually
# reads them: the per-app LaunchOptions key in localconfig.vdf, which the
# client appends to the game's command line. The client rewrites that file
# when it exits, so this only works while it is down -- which is exactly the
# case on the path that starts it below.
#
# The tool notes what it wrote, and run-winsteam-safe.sh has it take back
# the launch option of a game whose ARGS has since been emptied: an empty
# ARGS writes nothing, so the old argument would otherwise stay for good.
if [ -n "$GAME_ARGS" ] && [ -f "$DIR/winsteam_launchopts.py" ]; then
    if [ "$running" = "0" ]; then
        if python3 "$DIR/winsteam_launchopts.py" args "$APPID" "$GAME_ARGS" >>"$LOG" 2>&1; then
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

# --- the Linux client leaves this game alone ---------------------------------
# The Linux client changes a Windows game played in the last day or so as
# soon as it logs on: one with a Linux build is switched to it, one without
# loses its files, and Windows Steam downloads them again. It leaves every game
# with a Proton mapping of its own alone, so one is written for this game
# while the Linux client is down, when it has none (winsteam/linux_mapping.py;
# Settings takes back the ones written). Not for a start that only opens the
# session (NO_LAUNCH=1): nothing is played then.
if [ "${NO_LAUNCH:-0}" != 1 ] && [ -f "$DIR/winsteam_linux_mapping.py" ]; then
    _lm=$(python3 "$DIR/winsteam_linux_mapping.py" add "$APPID" 2>>"$LOG")
    if [ -n "$_lm" ]; then
        echo "  linux client: $_lm"
        log "linux client: $_lm"
    fi
    unset _lm
fi

if [ "$running" = "0" ]; then
    echo "  starting Windows Steam with this game's environment..."
    # flatpak run propagates the caller's environment into the sandbox, which is
    # what carries these vars through to steam.exe and therefore to the game.
    # shellcheck disable=SC2086
    if [ -n "$GAME_ENV" ]; then
        export $GAME_ENV
    fi
    printf '%s' "$APPID" > "$STATE"
    # The wrapper records whose session this is (winsteam_note_session); a
    # start without the name is the client on its own.
    WINSTEAM_SESSION_APPID="$APPID" "$DIR/run-winsteam-safe.sh" >>"$LOG" 2>&1 &
    safe_pid=$!
    n=0
    while [ $n -lt 120 ]; do
        client_running && break
        # If the launcher has already exited without bringing the client up,
        # stop waiting: it refused (missing patches, unresolved CEF mode, ...)
        # and spinning the full timeout would turn that into a 4-minute hang.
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

# --- launch the game ---
if [ "${NO_LAUNCH:-0}" = "1" ]; then
    echo "  NO_LAUNCH=1, session ready, not launching."
    exit 0
fi
# --- PRELAUNCH: anything that must already be running when the game starts ----
# The client is up and the prefix is live at this point, but the game has not
# been dispatched yet, so this is the window a %command% wrapper would occupy.
# For a WINDOWS tool use the in-prefix runner, which joins this prefix's
# wineserver so the tool is a sibling of the game:
#   PRELAUNCH=./winsteam-run-in-prefix.sh 'C:\tools\thing.exe'
# For a Linux helper just run it. Backgrounded and detached either way, so a
# tool that stays resident does not block the launch; it is not killed on exit,
# because these usually manage their own lifetime.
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

# --- resolve the real game pid, for POSTLAUNCH ---
# The client logs the launch as:
#   Game process updated : AppID <id> ""C:\...\GAME.exe"", ProcID <winpid>
# ProcID is a WINE pid and means nothing to the host, so the exe basename is
# what gets matched instead. On the host the wine process's comm IS the exe
# basename -- but comm is capped at 15 chars by the kernel, so a long name like
# Crysis2Remastered.exe never matches `pgrep -x` unless it is cut to 15 first.
CLOG="$PREFIX_STEAM/logs/console_log.txt"

# Resolving the host pid from the client log is harder than it looks. Two traps,
# both hit in testing against Stellar Blade:
#
#   1. The logged path can carry ARGUMENTS -- Steam writes
#        "D:\...\StellarBlade\SB.exe -DistributionPlatform=Steam", ProcID 1676
#      so a pattern anchored on `.exe",` never matches. Take the last path
#      component ending in .exe instead, ignoring anything after it.
#   2. Steam reports the LAUNCHER, not the renderer. It says SB.exe; the process
#      that actually exists on the host is SB-Win64-Shipping.exe, a child. Name
#      matching alone therefore cannot work for this class of game.
#
# So: match the game's install DIRECTORY anywhere in a process command line
# first, which catches the real child regardless of what it is called, then the
# exe name, then a process of this prefix working in the install tree. Both
# directory matches take the newest process.
resolve_game_pid() {
    exe="$1"; dir="$2"
    # Directory match FIRST. The exe name from the log is the launcher, so
    # matching it finds SB.exe (which may exit early while the game is still
    # up) instead of SB-Win64-Shipping.exe, which is the process that actually
    # renders. Matching the install directory in the command line finds the
    # renderer whatever it is called; newest wins.
    if [ -n "$dir" ]; then
        # Never a bare `pgrep -f` on a pattern this script's own command line
        # contains -- the invoking shell self-matches. Exclude our own pid.
        p=$(pgrep -f "\\\\$dir\\\\" 2>/dev/null | grep -vx "$$" | tail -1)
        [ -n "$p" ] && { printf '%s' "$p"; return 0; }
    fi
    if [ -n "$exe" ]; then
        p=$(pgrep -x "$(printf '%.15s' "$exe")" 2>/dev/null | head -1)
        [ -n "$p" ] && { printf '%s' "$p"; return 0; }
    fi
    # Last, a game a launcher started by a RELATIVE path and then left: its
    # comm and argv[0] are empty, so nothing names it. What is left is a
    # process of this prefix whose working directory is the game's install
    # tree. Newest (highest pid) wins here too.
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
# The pid hunt runs for POSTLAUNCH: a command run once the game is up, with
# $GAMEPID exported. POSTLAUNCH is how the Linux-side tools that ride along
# with %command% on Linux Steam are reproduced here: they attach to the running
# game rather than wrapping it, which is the only thing that can work when the
# process is started by steam.exe inside the prefix and not by this script.
# Example (Sekiro):  POSTLAUNCH=./sekirofpsunlock 25 set-fps 255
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
                    # Backgrounded: these tools poll for the process and would
                    # otherwise hold up the rest of the launch.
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
