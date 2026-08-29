#!/bin/sh
# run-winsteam-safe.sh, Windows Steam on native Wayland via patched
# proton-cachyos-wineland, with GPU-OOM protection.
#
# WHY THE FLAG: Steam's CEF GPU process leaks VRAM under winewayland.drv.
# On this box the compositor runs on the 9060 XT (0000:07:00.0), so once
# amdgpu returns "Not enough memory for command submission!" KWin's own
# submissions fail and the session dies (confirmed 2026-08-07 23:36:08-38).
# -cef-disable-gpu makes CEF render its UI on CPU. For a login window and a
# library list that costs nothing. GPU profile (DRI_PRIME/NVIDIA) is untouched.
#
# WATCHDOG: kills Steam on the first ENOMEM. There is ~30s between the first
# event and fatal context loss, so this should always win the race.
#
#   SAFE_NO_FLAG=1   launch WITHOUT -cef-disable-gpu (to reproduce the leak)
#   SAFE_NO_WATCH=1  disable the watchdog (not recommended)

set -u
. "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"
PREFIX="$WINSTEAM_PREFIX_ROOT"
# Whichever build is configured, not a fixed name.
PV="$WINSTEAM_TOOL"
S="$WINSTEAM_STEAM_ROOT"
# Reference copy of a genuine bootstrap, only used to seed the cache the
# first time. Override with WINSTEAM_STEAM_EXE_REF on a machine without one.
GOOD="${WINSTEAM_STEAM_EXE_REF:-$HOME/.wine/drive_c/Program Files (x86)/Steam/steam.exe}"
SD="$PREFIX/pfx/drive_c/Program Files (x86)/Steam"
# Find the GPU that is actually driving a display, by walking DRM rather than
# by a PCI id. A hardcoded id was correct on exactly one machine; a card index
# is worse still, because DRM numbering shifts when a card is added, removed or
# bound to vfio-pci for a VM.
#
# The card that owns a connected connector is the one presenting the desktop,
# which is the one whose VRAM matters here. Overridable for the unusual setups
# where that guess is wrong.
#
# This only affects REPORTING. The watchdog below greps the journal for the
# driver's out-of-memory message and is therefore card-agnostic, which is what
# actually protects the session.
CARD=/nonexistent
if [ -n "${WINSTEAM_COMPOSITOR_GPU:-}" ]; then
    for _c in /sys/class/drm/card[0-9]*; do
        [ -r "$_c/device/vendor" ] || continue
        _v=$(cat "$_c/device/vendor" 2>/dev/null); _d=$(cat "$_c/device/device" 2>/dev/null)
        if [ "${_v#0x}:${_d#0x}" = "$WINSTEAM_COMPOSITOR_GPU" ]; then
            CARD="$_c/device"
            echo "compositor GPU $WINSTEAM_COMPOSITOR_GPU -> $(basename "$_c")"
            break
        fi
    done
else
    for _conn in /sys/class/drm/card[0-9]*-*; do
        [ -r "$_conn/status" ] || continue
        [ "$(cat "$_conn/status" 2>/dev/null)" = "connected" ] || continue
        _card=${_conn##*/}; _card=${_card%%-*}
        if [ -r "/sys/class/drm/$_card/device/vendor" ]; then
            CARD="/sys/class/drm/$_card/device"
            _v=$(cat "$CARD/vendor" 2>/dev/null); _d=$(cat "$CARD/device" 2>/dev/null)
            echo "compositor GPU ${_v#0x}:${_d#0x} -> $_card (drives $(basename "$_conn"))"
            break
        fi
    done
fi
[ "$CARD" = /nonexistent ] &&
    echo "WARNING: GPU $COMPOSITOR_GPU_ID not present, VRAM sampling disabled (watchdog unaffected)" >&2
mkdir -p "$WINSTEAM_LOG_DIR"
LOG="$WINSTEAM_LOG_DIR/winsteam-safe.log"
VLOG="$WINSTEAM_LOG_DIR/vram.log"

# Resolve the settings panel's software/default or experimental GPU mode.
. "$WINSTEAM_HOME/winsteam-cef.sh"
winsteam_cef_resolve
CEF_ARGS=$WINSTEAM_CEF_FLAG

# The GPU dropdown uses the same inventory helper as per-game selection. Its
# output is a trusted list of KEY=VALUE export operands.
if [ -n "${WINSTEAM_CEF_ENV:-}" ]; then
    # shellcheck disable=SC2086
    export $WINSTEAM_CEF_ENV
fi

if [ "${SAFE_NO_FLAG:-0}" = "1" ]; then
    CEF_ARGS=""
    WINSTEAM_CEF_RESOLVED="raw GPU CEF (SAFE_NO_FLAG=1)"
fi

# --- session-conflict guard ---
# Steam allows ONE session per account. If the native Linux client is running,
# logging Windows Steam in kicks it offline mid-download/mid-game
# ("RecvMsgClientLoggedOff('Session Replaced')", observed 2026-08-08 00:13:09).
# This script is wired to a desktop launcher, so refuse loudly instead of
# silently stealing the session. Override with SAFE_FORCE=1.
#
# pgrep -x (comm match): the Linux client binary is exactly "steam"; Windows
# Steam under wine is "steam.exe". Do NOT use pgrep -f here, any shell whose
# command line quotes a path pattern self-matches and causes false refusals.
if [ "${SAFE_FORCE:-0}" != "1" ]; then
    if pgrep -x steam >/dev/null 2>&1; then
        msg="Native Linux Steam is running, launching Windows Steam would kick its session (one session per account). Quit Linux Steam first, or run with SAFE_FORCE=1."
        echo "NOT LAUNCHING: $msg" >&2
        command -v notify-send >/dev/null 2>&1 && \
            notify-send -u critical -a "Windows Steam" "Not launching" "$msg"
        exit 1
    fi
fi

# Proton's setup copies SteamService.exe over steam.exe unless the patched
# build sees PROTON_NATIVE_STEAM; restore defensively in case of a stock build.
#
# Detect the clobber by CONTENT, never by size. Comparing sizes against a fixed
# reference copy reverts every legitimate client update: Steam self-updates the
# bootstrap, the size stops matching the reference, and this block "restores"
# the older binary on every launch: an update-revert loop. That was not
# hypothetical; by 2026-08-08 the prefix had already reached 5775000 bytes while
# the ~/.wine reference sat at 5774488.
#
# The SteamService binary carries OriginalFilename "SteamService.exe" in its
# UTF-16 version resource; a real bootstrap carries "steam.exe". That distinction
# survives updates, so it is the thing worth testing.
CACHE="${WINSTEAM_STEAM_EXE_CACHE:-$WINSTEAM_STATE/steam.exe.known-good}"
is_steamservice() { strings -el "$1" 2>/dev/null | grep -qiE '^steamservice\.exe$'; }

if ! command -v strings >/dev/null 2>&1; then
    # Fail safe: without a detector, never overwrite. A missed restore costs one
    # manual repair; a wrong restore silently eats client updates forever.
    echo "WARNING: 'strings' not found (install binutils), skipping steam.exe integrity check"
else
    # Resolve the real spelling once. SteamSetup.exe writes "Steam.exe" while
    # other routes produce "steam.exe"; wine does not care but this guard reads
    # the file directly, and checking one spelling silently disabled the whole
    # protection on a freshly installed client.
    EXE=""
    for _c in "$SD/steam.exe" "$SD/Steam.exe"; do
        [ -f "$_c" ] && { EXE="$_c"; break; }
    done
fi
if [ -n "${EXE:-}" ]; then
    if is_steamservice "$EXE"; then
        for src in "$CACHE" "$GOOD"; do
            if [ -f "$src" ] && ! is_steamservice "$src"; then
                cp -f "$src" "$EXE" &&
                    echo "$(basename "$EXE") had been clobbered by SteamService, restored from $src"
                break
            fi
        done
    else
        # A real bootstrap, possibly newer than what we cached. Adopt it, so the
        # cache follows updates forward instead of pinning us to an old build.
        cmp -s "$EXE" "$CACHE" 2>/dev/null ||
            { cp -f "$EXE" "$CACHE" &&
              echo "$(basename "$EXE") OK, known-good cache refreshed ($(stat -c %s "$EXE") bytes)"; }
    fi
fi

vram() { echo $(( $(cat "$CARD/mem_info_vram_used" 2>/dev/null || echo 0) / 1048576 )); }
gtt()  { echo $(( $(cat "$CARD/mem_info_gtt_used"  2>/dev/null || echo 0) / 1048576 )); }
echo "baseline: vram=$(vram)MiB gtt=$(gtt)MiB   cef_args='${CEF_ARGS:-<none>}'"

# --- watchdog: kill Steam the instant amdgpu reports OOM ---
if [ "${SAFE_NO_WATCH:-0}" != "1" ]; then
    # -n 0 is REQUIRED. `journalctl -f` replays the last 10 lines before it
    # starts following, so after any OOM storm those messages sit in the tail and
    # the watchdog matches one the instant it arms -- killing Steam on every
    # subsequent launch, forever, for an event that already finished. Observed
    # 2026-08-08: two launches died this way with all 10 tail lines being ENOMEM.
    ( journalctl -kf -n 0 -o cat 2>/dev/null \
        | grep --line-buffered -m1 'Not enough memory for command submission' >/dev/null \
      && { echo "!!! amdgpu OOM, killing Steam to save the session" >&2
           pkill -f winelandsteam-9999998; } ) &
    WATCH=$!
    echo "watchdog armed (pid $WATCH)"
fi

# --- VRAM sampler ---
( while :; do printf '%s vram=%s gtt=%s\n' "$(date +%T)" "$(vram)" "$(gtt)" >>"$VLOG"; sleep 2; done ) &
SAMPLER=$!

cleanup() {
    kill "$SAMPLER" 2>/dev/null
    [ -n "${WATCH:-}" ] && kill "$WATCH" 2>/dev/null
    pkill -f 'journalctl -kf' 2>/dev/null
}
trap cleanup EXIT INT TERM HUP

: >"$VLOG"
winsteam_run_shell '
  S="$1"; PREFIX="$2"; PV="$3"; CEF="$4"; APPID="$5"; WL="$6"; HIDRAW="$7"; GENV="$8"
  export STEAM_COMPAT_CLIENT_INSTALL_PATH="$S" STEAM_COMPAT_DATA_PATH="$PREFIX"
  export PROTON_NATIVE_STEAM=1        # bypasses stub + disables lsteamclient + skips the clobber
  export PROTON_ENABLE_WAYLAND="$WL"  # 1 = native Wayland, 0 = XWayland
  export SteamGameId="$APPID" SteamAppId="$APPID"
  # Global env chosen in the settings panel (MANGOHUD, PROTON_LOG, ...).
  #
  # These are DEFAULTS: a variable that already carries a value from the
  # per-game ENV is left alone. Exporting the list outright looked equivalent
  # but did the exact opposite, because the per-game values are inherited into
  # this script, so a plain export overwrote them and a global MANGOHUD=1
  # silently beat a per-game MANGOHUD=0.
  # NOTE: no apostrophes in this block -- it lives inside a single-quoted
  # sh -c string, where one would end the quote early.
  if [ -n "$GENV" ]; then
    for _pair in $GENV; do
      _k=${_pair%%=*}; _v=${_pair#*=}
      [ "$_k" = "$_pair" ] && continue          # not a KEY=VALUE token
      eval "_cur=\${$_k+set}"
      [ "${_cur:-}" = set ] || export "$_k=$_v"
      unset _cur
    done
  fi
  # Steam Controller puck (28de:1304): force raw HID on ALL its interfaces.
  #
  # The puck exposes one USB interface per controller slot (MI_02..MI_05) plus a
  # vendor control interface (MI_06). Each slot interface has Mouse/Keyboard as
  # its top-level usage (lizard mode), so winebus.sys hands it to mouhid/kbdhid
  # and never surfaces it as raw HID -- "Ignoring unsupported %04X:%04X hidraw
  # mouse/keyboard" in dlls/winebus.sys/main.c. Net effect: Linux Steam opens
  # five devices (hidraw5,6,8,10,11), Windows Steam opens only MI_06, so it can
  # talk to the puck but cannot read controller reports from any slot.
  #
  # PROTON_ENABLE_HIDRAW takes either a VID/PID list (the syntax proton:2169 uses
  # for PROTON_DISABLE_HIDRAW) or "1" for every device. Scoped to the puck, NOT 1.
  # With 1, every HID device becomes raw HID -- the 7 puck interfaces plus the
  # Logitech receiver, mouse, headset and RGB node -- and a game that enumerates
  # HID at startup must walk all of them. No Mans Sky hung 26s in and its own
  # watchdog wrote a *-HANG dump (2026-08-08 10:29). Feature reports on this
  # hardware have been seen to block for 20s, so a stalled probe is credible.
  # The controller only ever needed this VID/PID anyway.
  # NOTE: no apostrophes in this block -- it lives inside a single-quoted
  # sh -c string, where one would end the quote early.
  # The device list is a user setting (WINSTEAM_HIDRAW): which controller needs
  # raw HID depends on the hardware, and turning it on for everything has a real
  # cost. Unset means leave proton alone.
  [ -n "$HIDRAW" ] && export PROTON_ENABLE_HIDRAW="$HIDRAW"
  n=0
  while [ $n -lt 6 ]; do
    n=$((n+1))
    "$S/steamapps/common/SteamLinuxRuntime_4/_v2-entry-point" --verb=waitforexitandrun -- \
      "$S/compatibilitytools.d/$PV/proton" waitforexitandrun \
      "C:\\Program Files (x86)\\Steam\\steam.exe" $CEF
    rc=$?; echo "ITER=$n RC=$rc"
    [ $rc -ne 42 ] && break
  done
' "$S" "$PREFIX" "$PV" "$CEF_ARGS" "$WINSTEAM_APPID" \
     "$WINSTEAM_WAYLAND" "$WINSTEAM_HIDRAW" "$WINSTEAM_GLOBAL_ENV" >"$LOG" 2>&1

echo "exited. peak vram: $(awk -F'vram=' '{print $2}' "$VLOG" 2>/dev/null | awk '{print $1}' | sort -n | tail -1)MiB"
