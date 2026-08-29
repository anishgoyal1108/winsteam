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

set -u

APPID="${1:-}"
. "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"
DIR="$WINSTEAM_HOME"
CONF="$WINSTEAM_GAMES_CONF"
mkdir -p "$WINSTEAM_LOG_DIR" "$WINSTEAM_STATE"
LOG="$WINSTEAM_LOG_DIR/winsteam-game.log"
STATE="$WINSTEAM_STATE/session-appid"
PREFIX_STEAM="$WINSTEAM_STEAM_DIR"

[ -n "$APPID" ] || { echo "usage: $0 <appid>" >&2; exit 2; }
[ -f "$CONF" ] || { echo "ERROR: missing $CONF" >&2; exit 1; }

log() { printf '%s [game] %s\n' "$(date '+%F %T')" "$*" >>"$LOG" 2>/dev/null; }

# --- parse the [appid] section ---
sect=$(awk -v want="[$APPID]" '
    $0 == want { inside = 1; next }
    /^\[/      { inside = 0 }
    inside && NF && $0 !~ /^#/ { print }
' "$CONF")

if [ -z "$sect" ]; then
    echo "No config for appid $APPID in $CONF, launching with defaults." >&2
    GAME_ENV=""; GAME_HDR=""; GAME_GAMEMODE=0; GAME_ARGS=""; GAME_NAME="appid $APPID"; GAME_GPU=""
else
    GAME_ENV=$(printf '%s\n' "$sect"      | sed -n 's/^ENV=//p'      | head -1)
    GAME_HDR=$(printf '%s\n' "$sect"      | sed -n 's/^HDR=//p'      | head -1)
    GAME_GAMEMODE=$(printf '%s\n' "$sect" | sed -n 's/^GAMEMODE=//p' | head -1)
    GAME_ARGS=$(printf '%s\n' "$sect"     | sed -n 's/^ARGS=//p'     | head -1)
    GAME_NAME=$(printf '%s\n' "$sect"     | sed -n 's/^NAME=//p'     | head -1)
    GAME_GPU=$(printf '%s\n' "$sect"      | sed -n 's/^GPU=//p'      | head -1)
    GAME_RENDERER=$(printf '%s\n' "$sect" | sed -n 's/^RENDERER=//p' | head -1)
    GAME_POSTLAUNCH=$(printf '%s\n' "$sect" | sed -n 's/^POSTLAUNCH=//p' | head -1)
    GAME_PRELAUNCH=$(printf '%s\n' "$sect"  | sed -n 's/^PRELAUNCH=//p'  | head -1)
    GAME_UIMODE=$(printf '%s\n' "$sect"     | sed -n 's/^UIMODE=//p'     | head -1)
    GAME_CLOAK=$(printf '%s\n' "$sect"      | sed -n 's/^CLOAK=//p'      | head -1)
fi
: "${GAME_UIMODE:=}"
: "${GAME_PRELAUNCH:=}"
: "${GAME_POSTLAUNCH:=}"
: "${GAME_RENDERER:=}"
: "${GAME_GPU:=}"
: "${GAME_GAMEMODE:=0}"
: "${GAME_NAME:=appid $APPID}"

log "=== $GAME_NAME ($APPID) env='$GAME_ENV' hdr='$GAME_HDR' gamemode=$GAME_GAMEMODE"
echo "launching: $GAME_NAME ($APPID)"

# kscreen-doctor EXITS 0 FOR AN UNKNOWN OUTPUT. It prints "Output with name or
# uuid X not found" and still returns success, so the old `rc=$?` log recorded
# rc=0 for every one of the 11 games that pointed at DP-1 -- a connector that
# exists on the 9060 XT but has nothing plugged into it. Those games ran in SDR
# for months and the log claimed the toggle worked. Check the output exists
# first, and say so loudly when it does not.
# HDR is applied through winsteam_display.py, which knows how to do it on KDE,
# Hyprland and Sway and says so honestly when it cannot. The old version called
# kscreen-doctor directly, so on any other desktop the switch silently did
# nothing and the game ran in SDR with no message.
#
# GAME_HDR may name several outputs, comma separated, so a multi-monitor setup
# can switch together rather than one display at a time.
hdr() {
    [ -n "$GAME_HDR" ] || return 0
    out=$(python3 "$DIR/winsteam-hdr.py" "$1" "$GAME_HDR" 2>&1); rc=$?
    printf '%s\n' "$out" >>"$LOG"
    printf '%s\n' "$out" | sed 's/^/  /'
    log "hdr $1 on $GAME_HDR rc=$rc"
}

# Ownership token. Overlapping invocations used to stomp each other: launching
# game B restarts the client, game A's still-running instance sees steam.exe
# vanish, decides "client exited" and runs ITS cleanup -- which disabled HDR one
# second after B enabled it, and killed B's gamemode holder. Observed live:
#
#   09:51:41 [Stellar Blade] hdr enable on DP-2 rc=0
#   09:51:42 [Super Battle Golf] client exited
#   09:51:42 [Super Battle Golf] hdr disable on DP-2 rc=0
#
# Whoever writes the token last owns the session; everyone else tears down only
# their own holder and leaves shared state (HDR, the display) alone.
OWNER="$WINSTEAM_STATE/session-owner"
printf '%s' "$$" > "$OWNER"
i_own_session() { [ "$(cat "$OWNER" 2>/dev/null)" = "$$" ]; }

cleanup() {
    # If the game is already gone the daemon has released this itself; the call
    # is idempotent, so an error here is expected and ignored.
    if i_own_session; then
        if [ -n "${GPU_PREV:-}" ] && [ -x "${WINSTEAM_GPU_TOOL:-/nonexistent}" ]; then
            "$WINSTEAM_GPU_TOOL" "$GPU_PREV" "$WINSTEAM_FLATPAK_APP" >>"$LOG" 2>&1 \
                && log "gpu restored -> $GPU_PREV" || log "gpu restore FAILED"
        fi
        hdr disable
        rm -f "$OWNER"
        log "cleanup done (owner)"
    else
        log "cleanup: another run owns the session, leaving HDR/display alone"
    fi
}

# --- is a session already up, and is it the right one? ---
running=0
pgrep -x steam.exe >/dev/null 2>&1 && running=1
prev=$(cat "$STATE" 2>/dev/null || echo "")

if [ "$running" = "1" ] && [ "$prev" != "$APPID" ]; then
    if [ "${FORCE_RESTART:-0}" = "1" ]; then
        echo "Steam is running with a different game's environment (was '${prev:-unknown}'), restarting."
        log "restarting session: was '$prev' want '$APPID'"
        "$DIR/winsteam-url-handler.sh" steam://exit >/dev/null 2>&1
        n=0; while [ $n -lt 30 ] && pgrep -x steam.exe >/dev/null 2>&1; do n=$((n+1)); sleep 2; done
        # Finish the job properly rather than with `pkill -x steam.exe`, which
        # left steamwebhelper and the launcher wrapper behind. The wrapper is
        # the important one: it restarts Steam when the client exits, so the
        # new session would inherit the OLD game's environment -- the exact
        # thing this restart exists to avoid.
        if pgrep -x steam.exe >/dev/null 2>&1 || pgrep -x steamwebhelper. >/dev/null 2>&1; then
            "$DIR/winsteam-stop.sh" >/dev/null 2>&1 || \
                "$DIR/winsteam-stop.sh" --force >/dev/null 2>&1
        fi
        running=0
    else
        # Be explicit rather than launching with silently wrong settings.
        cat >&2 <<EOF
Steam is already running with the environment of '${prev:-another game}'.
A game inherits the client's environment, so $GAME_NAME would run WITHOUT its
own settings (env/gamemode). Options:
  FORCE_RESTART=1 $0 $APPID    restart Steam with this game's environment
  $DIR/winsteam-url-handler.sh steam://rungameid/$APPID   launch anyway, as-is
EOF
        log "refused: session env belongs to '$prev'"
        exit 3
    fi
fi

# --- per-game gamemode ---
# This uses gamemoderun's actual mechanism, which is simply
# LD_PRELOAD=libgamemodeauto.so.0 -- the preloaded library registers its own
# process with the GameMode daemon on startup and releases on exit.
#
# An earlier version of this file asserted that "gamemoderun cannot wrap the
# game: the game is started by steam.exe inside the prefix, out of reach of
# LD_PRELOAD from here", and worked around it with a `gamemoderun sleep` holder
# plus a D-Bus RegisterGameByPID against the real game pid, found by polling the
# client log. That assertion is wrong, and was re-measured: with the preload set
# in the session environment, steam.exe carries libgamemodeauto in its environ,
# `gamemoded -s` reports active, and steam.exe itself sits at nice -2 -- i.e.
# the per-process tuning the old comment called "genuinely out of reach" is
# applied. The preload is inherited by children, so the game registers itself
# the same way.
#
# This is strictly better than the old pair: no 90-iteration poll of the client
# log, no dependency on parsing "Game process updated" (which some launchers
# never emit), no 24h holder left running if the pid was never resolved, and
# the daemon releases when the processes exit rather than when this script
# remembers to clean up.

# GameMode, the way gamemoderun does it.
#
# The previous approach ran `gamemoderun sleep 86400` as a placeholder client.
# That did switch on GameMode's SYSTEM-wide effects (CPU governor, GPU
# performance level), because those apply as soon as any client registers --
# but the game itself never registered, so it got none of the PER-PROCESS
# work GameMode exists for: scheduling policy, nice level and I/O priority are
# applied to the pid that asks, and that pid was a sleep. It also held GameMode
# on for 24h regardless of when the game exited.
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
        if [ -n "${LD_PRELOAD:-}" ]; then
            GAME_ENV="$GAME_ENV LD_PRELOAD=$LD_PRELOAD:libgamemodeauto.so.0"
        else
            GAME_ENV="$GAME_ENV LD_PRELOAD=libgamemodeauto.so.0"
        fi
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
if [ -n "$GAME_GPU" ] && [ "$GAME_GPU" != "auto" ]; then
    GPU_ENV=$(python3 "$DIR/winsteam-gpu.py" env "$GAME_GPU" 2>>"$LOG")
    if [ -z "$GPU_ENV" ]; then
        echo "  WARNING: no GPU matches '$GAME_GPU' on this machine - leaving it alone" >&2
        log "gpu: no match for '$GAME_GPU'"
    elif [ "${WINSTEAM_FLATPAK:-0}" = 1 ] && [ -x "${WINSTEAM_GPU_TOOL:-/nonexistent}" ]; then
        GPU_PREV=$(python3 "$DIR/winsteam-gpu.py" current 2>>"$LOG")
        if [ "$GPU_PREV" = "$GAME_GPU" ]; then
            echo "  gpu: already on $GAME_GPU"; log "gpu: already $GAME_GPU"
            GPU_PREV=""
        else
            "$WINSTEAM_GPU_TOOL" "$GAME_GPU" "$WINSTEAM_FLATPAK_APP" >>"$LOG" 2>&1 \
                && { echo "  gpu: $GPU_PREV -> $GAME_GPU (restored on exit)"
                     log "gpu switched $GPU_PREV -> $GAME_GPU"; } \
                || { echo "  WARNING: GPU switch to $GAME_GPU failed" >&2
                     log "gpu switch FAILED"; GPU_PREV=""; }
        fi
    else
        # Native, or Flatpak with no profile script: put the variables in the
        # session environment, which the client and its children inherit.
        GAME_ENV="$GAME_ENV $GPU_ENV"
        echo "  gpu: $GAME_GPU via $GPU_ENV"
        log "gpu env: $GPU_ENV"
    fi
fi

trap cleanup EXIT INT TERM HUP

# --- per-renderer Steam-overlay prerequisites ---------------------------------
# Each rendering engine needs a different thing before the overlay can draw:
#   d3d9         nothing, it always worked
#   dxvk/vkd3d   the dxgi.dll hookfix, which is global (in the Proton dist), so
#                this only verifies it and warns if a new build lost it
#   vulkan       the real Khronos loader next to the game exe, plus
#                WINEDLLOVERRIDES=vulkan-1=n,b and the layer's enable_environment
#                key -- wine's builtin loader never reads the Windows implicit
#                layer registry, so Steam's Vulkan overlay layer is otherwise
#                never loaded at all.
# RENDERER= in the conf declares it; blank means auto-detect. The helper prints
# VAR=VALUE lines on stdout and commentary on stderr.
if [ -x "$DIR/winsteam-renderer.py" ]; then
    _rerr="${TMPDIR:-/tmp}/.winsteam-render.$$"
    # The helper gets the game's own ENV so it can MERGE WINEDLLOVERRIDES rather
    # than replace it -- Black Ops III sets dsound=n,b, and a native-Vulkan title
    # that also needed a dsound override would otherwise silently lose one.
    RENDER_OUT=$(WINSTEAM_GAME_ENV="$GAME_ENV" \
                 "$DIR/winsteam-renderer.py" prepare "$APPID" \
                 "${GAME_RENDERER:-auto}" 2>"$_rerr")
    if [ -s "$_rerr" ]; then
        cat "$_rerr"
        cat "$_rerr" >> "$LOG" 2>/dev/null
    fi
    rm -f "$_rerr"
    # Appended, so the merged values win over the raw ENV= copies they subsume.
    [ -n "$RENDER_OUT" ] && GAME_ENV="$GAME_ENV $(printf '%s' "$RENDER_OUT" | tr '\n' ' ')"
fi

hdr enable

# --- start the client with this game's environment, if needed ---
# --- occluded-window freeze ---------------------------------------------------
# Symptom: once a game is up, the Steam client window stops repainting AND stops
# accepting activation or clicks, and only recovers when the game exits. It is
# not a hang -- wineserver sits idle in epoll_wait and every thread in steam.exe
# and steamwebhelper.exe is sleeping normally -- so nothing is deadlocked; the
# window simply stops being driven. That is the shape of a Wayland surface whose
# frame callbacks stop when it is occluded and never resume.
#
# PROTON_CLOAK_OCCLUDERS=cover is the fix the wineland developer pointed at,
# described as being for exactly this ("if you cannot control the steam app
# when the game is running"), alongside PROTON_NATIVE_STEAM=1 which
# run-winsteam-safe.sh already sets. He also called the underlying problem a
# generic proton issue he did not yet understand, so treat it as a lead.
#
# It is NOT in the installed build. All 8551 files of
# cachyos-wineland-11.0-20260713.beta9.1-slr were byte-scanned for
# cloak/occlud in every case: the only hits are unrelated -- dwmapi.dll's own
# DWMWA_CLOAKED constants, SDL3's SDL_WINDOW_OCCLUDED, and a gecko spellcheck
# dictionary. Neither winewayland.so nor winewayland.drv nor the proton script
# mentions it, no release note does, and a GitHub code search finds it in no
# public repository. beta9.1 is the newest release, so it is unreleased or
# local to the developer.
#
# Exported anyway: it is inert on a build that does not read it, and this way
# the fix applies the moment such a build is installed rather than being
# forgotten. Override per game with CLOAK= if a different value is wanted.
#
# No longer forced on for every game: it is a checkbox in the settings, which
# sets PROTON_CLOAK_OCCLUDERS globally. Setting it unconditionally here meant
# the checkbox could never be turned off. A per-game CLOAK= still wins, because
# it is applied to this game's own environment.
if [ -n "$GAME_CLOAK" ]; then
    GAME_ENV="$GAME_ENV PROTON_CLOAK_OCCLUDERS=$GAME_CLOAK"
    log "cloak: PROTON_CLOAK_OCCLUDERS=$GAME_CLOAK (inert unless the build implements it)"
fi

# --- client UI mode -----------------------------------------------------------
# Which UI the Steam client starts in:
#   UIMODE=desktop      (default) an ordinary window
#   UIMODE=bigpicture             the fullscreen gamepad UI, via -gamepadui
#
# This used to poke HKCU\Software\Valve\Steam\StartupMode in user.reg. That
# never once worked: it wrote to "$DIR/winelandsteam-9999998/pfx/user.reg",
# which is both the wrong base (DIR is the script directory, not the state
# directory) and a prefix name this tooling retired. The `[ -f "$reg" ]` guard
# in front of it turned every launch into a silent no-op, and the live prefix
# accordingly never had a StartupMode key at all -- so Steam started in desktop
# mode no matter what UIMODE said.
#
# It was the wrong mechanism regardless of the path. user.reg may only be edited
# while nothing holds the prefix open, because wineserver rewrites it from
# memory on shutdown, so it had to skip whenever the client was up -- which is
# the normal case. And Steam rewrites StartupMode from whatever mode it exited
# in, so the value had to be reapplied on every launch and still raced the
# client.
#
# -gamepadui is the client's own switch (this build's steam.exe and SteamUI.dll
# both carry it, alongside -bigpicture and -tenfoot). It is applied when the
# client starts, needs no prefix access, and Steam cannot undo it by rewriting
# its own config. run-winsteam-safe.sh appends WINSTEAM_CLIENT_ARGS to the
# client's command line.
case "${GAME_UIMODE:-desktop}" in
    bigpicture) WINSTEAM_CLIENT_ARGS="-gamepadui" ;;
    *)          WINSTEAM_CLIENT_ARGS="" ;;
esac
export WINSTEAM_CLIENT_ARGS

# The UI mode is decided when the client starts, so a session that is already up
# keeps the mode it was started with. Say that plainly rather than printing
# something that implies the setting was applied -- the silent version of this
# is what hid the broken registry code for so long.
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
# ARGS= used to be parsed here and then never used, so every trailing argument
# configured for a game was silently inert. There is no %command% and no way to
# smuggle arguments through steam://rungameid, so they have to be written where
# Windows Steam actually reads them: the per-app LaunchOptions key in
# localconfig.vdf, which the client appends to the game's command line.
# The client rewrites that file when it exits, so this only works while it is
# down -- which is exactly the case on the path that starts it below.
if [ -n "$GAME_ARGS" ] && [ -x "$DIR/winsteam-launchopts.py" ]; then
    if [ "$running" = "0" ]; then
        if "$DIR/winsteam-launchopts.py" set "$APPID" "$GAME_ARGS" >>"$LOG" 2>&1; then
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

if [ "$running" = "0" ]; then
    echo "  starting Windows Steam with this game's environment..."
    # flatpak run propagates the caller's environment into the sandbox, which is
    # what carries these vars through to steam.exe and therefore to the game.
    # shellcheck disable=SC2086
    if [ -n "$GAME_ENV" ]; then
        export $GAME_ENV
    fi
    printf '%s' "$APPID" > "$STATE"
    "$DIR/run-winsteam-safe.sh" >>"$LOG" 2>&1 &
    n=0
    while [ $n -lt 120 ]; do
        pgrep -x steam.exe >/dev/null 2>&1 && break
        n=$((n + 1)); sleep 2
    done
    if ! pgrep -x steam.exe >/dev/null 2>&1; then
        echo "Windows Steam failed to start, see $LOG" >&2
        log "client never came up"
        exit 1
    fi
    sleep 10        # let the client finish logging in before dispatching a URL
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
# been dispatched yet, so this is the window a %command% wrapper used to occupy.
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
    sleep 2
fi

echo "  dispatching steam://rungameid/$APPID"
"$DIR/winsteam-url-handler.sh" "steam://rungameid/$APPID" >>"$LOG" 2>&1
log "dispatched rungameid/$APPID rc=$?"

# --- resolve the real game pid and register it with gamemode ---
# The client logs the launch as:
#   Game process updated : AppID <id> ""C:\...\GAME.exe"", ProcID <winpid>
# ProcID is a WINE pid and means nothing to the host, so the exe basename is
# what gets matched instead. On the host the wine process's comm IS the exe
# basename -- but comm is capped at 15 chars by the kernel, so a long name like
# Crysis2Remastered.exe never matches `pgrep -x`. Try the truncated comm first,
# then fall back to a full-path match on the command line.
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
# So: try the exe name, then fall back to matching the game's install DIRECTORY
# anywhere in a process command line, which catches the real child regardless of
# what it is called. Newest match wins.
resolve_game_pid() {
    exe="$1"; dir="$2"
    # Directory match FIRST. The exe name from the log is the launcher, so
    # matching it registers SB.exe (which may exit early and release gamemode
    # while the game is still up) instead of SB-Win64-Shipping.exe, which is the
    # process that actually renders. Matching the install directory in the
    # command line finds the renderer whatever it is called; newest wins.
    if [ -n "$dir" ]; then
        # Never a bare `pgrep -f` on a pattern this script's own command line
        # contains -- the invoking shell self-matches. Exclude our own pid.
        p=$(pgrep -f "\\\\$dir\\\\" 2>/dev/null | grep -vx "$$" | tail -1)
        [ -n "$p" ] && { printf '%s' "$p"; return 0; }
    fi
    [ -n "$exe" ] && pgrep -x "$(printf '%.15s' "$exe")" 2>/dev/null | head -1 && return 0
    [ -n "$exe" ] && pgrep -f "[\\\\/]$exe" 2>/dev/null | grep -vx "$$" | head -1
}
# The pid hunt now serves two consumers, so it runs when EITHER wants it:
# gamemode registration, and POSTLAUNCH -- a command run once the game is up,
# with $GAMEPID exported. POSTLAUNCH is how the Linux-side tools that used to
# ride along with %command% are reproduced here: they attach to the running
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
        sleep 2
    done
fi

# Hold until the client exits so HDR/gamemode are torn down at the right time.
while pgrep -x steam.exe >/dev/null 2>&1; do sleep 10; done
log "client exited"
