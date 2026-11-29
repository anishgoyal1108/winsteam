#!/bin/sh
# winsteam-setup.sh: first-time deployment of Windows Steam under a patched
# proton-salkim (Wineland) build.
#
#   winsteam-setup.sh preflight     check dependencies only, change nothing
#   winsteam-setup.sh run           do the setup
#   winsteam-setup.sh run --beta    ... and opt the client into the Steam beta
#
# Every stage is idempotent: re-running skips work that is already done, so a
# failed run can simply be repeated rather than unpicked.
#
# PROGRESS PROTOCOL
# For the GUI wizard, machine-readable markers go to stdout interleaved with the
# human log, all prefixed with @@ so they can be filtered:
#
#   @@STEP <n> <total> <short title>
#   @@PCT  <0-100>
#   @@DONE <ok|fail> <message>
#
# Anything not prefixed with @@ is ordinary log output meant to be shown live.
set -u

. "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"

STEP=0
SETUP_LOG="$WINSTEAM_LOG_DIR/setup.log"

# Every stage is opt-out (--no-<stage>); the two that touch things outside this
# tool are opt-IN, because replacing a user's application-menu entries or
# changing their client branch should never be assumed.
DO_TOOL=1 DO_PATCHES=1 DO_PREFIX=1 DO_CLIENT=1 DO_GRAPHICS=1 DO_DESKTOP=1
DO_LIBRARY=1
# Migration and takeover stages. All default OFF: they touch data and desktop
# integration the user already has, and a first run should never assume consent
# to rearrange someone's application menu or move their saves.
DO_MIG_LAUNCHOPTS=0 DO_MIG_SAVES=0 DO_MIG_CONTROLLERS=0 DO_MIG_NONSTEAM=0
DO_REPLACE_ENTRIES=0 DO_MIME=0
MIME_SET=0
# Where to migrate from. Empty means "use the auto-detected Linux Steam".
MIGRATE_FROM=""
# Which release to install: the one --tool-tag names. A run that names none
# keeps the build that is in use, and with nothing installed the updater takes
# the newest whitelisted one, which is what it does on its own.
#
# No default here: a default would make "a run that never mentioned a build"
# mean "that build", so a re-run of setup would move an install that chose
# another whitelisted build back onto it, and with the network down fail at
# "could not install the compat tool" with a working build installed. The
# whitelist decides what a fresh install gets; nothing else names a build.
TOOL_TAG=""
# An explicit --tool-tag names the build this run is about, and outranks both
# the configured tool and whatever is newest on disk.
TOOL_TAG_SET=0
DO_BETA=0 DO_SHORTCUTS=0
# Distinguish "the user chose stable" from "the user said nothing". Without
# this, a run that never mentions the branch would silently move someone who
# had opted into the beta by hand back onto stable.
BETA_SET=0
for a in "$@"; do
    case "$a" in
        # Both forms for every stage: the help advertises --[no-]x, so --x has
        # to exist even where the default is already on.
        --tool) DO_TOOL=1 ;;           --no-tool) DO_TOOL=0 ;;
        --patches) DO_PATCHES=1 ;;     --no-patches) DO_PATCHES=0 ;;
        --prefix) DO_PREFIX=1 ;;       --no-prefix) DO_PREFIX=0 ;;
        --client) DO_CLIENT=1 ;;       --no-client) DO_CLIENT=0 ;;
        --graphics) DO_GRAPHICS=1 ;;   --no-graphics) DO_GRAPHICS=0 ;;
        --desktop) DO_DESKTOP=1 ;;     --no-desktop) DO_DESKTOP=0 ;;
        --library) DO_LIBRARY=1 ;; --no-library) DO_LIBRARY=0 ;;
        --migrate-launchopts) DO_MIG_LAUNCHOPTS=1 ;;
        --no-migrate-launchopts) DO_MIG_LAUNCHOPTS=0 ;;
        --migrate-saves) DO_MIG_SAVES=1 ;;
        --no-migrate-saves) DO_MIG_SAVES=0 ;;
        --migrate-controllers) DO_MIG_CONTROLLERS=1 ;;
        --no-migrate-controllers) DO_MIG_CONTROLLERS=0 ;;
        --migrate-nonsteam) DO_MIG_NONSTEAM=1 ;;
        --no-migrate-nonsteam) DO_MIG_NONSTEAM=0 ;;
        --replace-entries) DO_REPLACE_ENTRIES=1 ;;
        --no-replace-entries) DO_REPLACE_ENTRIES=0 ;;
        --mime) DO_MIME=1; MIME_SET=1 ;;
        --no-mime) DO_MIME=0; MIME_SET=1 ;;
        --migrate-from=*) MIGRATE_FROM=${a#--migrate-from=} ;;
        --tool-tag=*) TOOL_TAG=${a#--tool-tag=}; TOOL_TAG_SET=1 ;;
        --beta|--yes-beta) DO_BETA=1; BETA_SET=1 ;;
        --no-beta) DO_BETA=0; BETA_SET=1 ;;
        --shortcuts) DO_SHORTCUTS=1 ;; --no-shortcuts) DO_SHORTCUTS=0 ;;
        # The subcommand itself is in "$@" too; it is dispatched separately.
        run|preflight|verify) ;;
        # Refuse rather than ignore. A typo that fell through this case would
        # run every stage with defaults, which looks identical to a deliberate
        # full run right up until it has changed something the user meant to
        # decline.
        *) printf 'unknown option: %s\n\n' "$a" >&2
           printf 'install : --[no-]tool --[no-]patches --[no-]prefix --[no-]client\n' >&2
           printf '          --[no-]library --[no-]graphics --[no-]desktop\n' >&2
           printf 'migrate : --[no-]migrate-launchopts --[no-]migrate-saves\n' >&2
           printf '          --[no-]migrate-controllers --[no-]migrate-nonsteam\n' >&2
           printf '          --migrate-from=PATH\n' >&2
           printf 'build   : --tool-tag=TAG\n' >&2
           printf 'choices : --beta/--no-beta --shortcuts/--no-shortcuts\n' >&2
           printf '          --replace-entries/--no-replace-entries\n' >&2
           printf '          --mime/--no-mime\n' >&2
           exit 2 ;;
    esac
done
# Progress is scaled to what was actually selected, so the bar is honest.
# One for every `step` below: the dependency check, the runtime and the
# verification always run, the client branch and the steam:// handler when
# the run said anything about them. A step left out of the count shows as
# "Step 12 of 10" in the wizard.
TOTAL=$((1 + DO_TOOL + DO_PATCHES + 1 + DO_PREFIX + DO_CLIENT + DO_LIBRARY \
         + DO_MIG_LAUNCHOPTS + DO_MIG_SAVES + DO_MIG_CONTROLLERS \
         + DO_MIG_NONSTEAM + BETA_SET + DO_GRAPHICS + DO_DESKTOP + DO_SHORTCUTS \
         + DO_REPLACE_ENTRIES + MIME_SET + 1))

# A user-picked Steam directory overrides detection everywhere downstream.
# The folder the user picked is the library to adopt and migrate from. It is
# NOT automatically the Steam installation that runs things: those are separate
# roles, and a library folder on a second disk has no compatibilitytools.d or
# Steam Linux Runtime in it.
#
# Repointing WINSTEAM_STEAM_ROOT here would also be too late to work properly --
# winsteam-env.sh derived COMPAT_DIR, TOOL_DIR and the runtime entry point from
# it further up, and those do not recompute. So only adopt the override when
# the folder really is a full installation, and re-derive what depends on it.
ADOPT_LIB="${WINSTEAM_STEAM_ROOT:-}"
if [ -n "$MIGRATE_FROM" ]; then
    export WINSTEAM_MIGRATE_FROM="$MIGRATE_FROM"
    ADOPT_LIB="$MIGRATE_FROM"
    if python3 "$WINSTEAM_HOME/winsteam_detect.py" --check "$MIGRATE_FROM" --json \
         2>/dev/null | grep -q '"full_install": true'; then
        _old_root=${WINSTEAM_STEAM_ROOT:-}
        export WINSTEAM_STEAM_ROOT="$MIGRATE_FROM"
        # Only the folder derived from the old root follows the new one (none
        # without a root, as winsteam-env.sh derives it): a WINSTEAM_COMPAT_DIR
        # the user set is kept.
        if [ "$WINSTEAM_COMPAT_DIR" = "${_old_root:+$_old_root/compatibilitytools.d}" ]; then
            WINSTEAM_COMPAT_DIR="$WINSTEAM_STEAM_ROOT/compatibilitytools.d"
        fi
        unset _old_root
        WINSTEAM_TOOL_DIR=$(winsteam_tool_dir)
        export WINSTEAM_COMPAT_DIR WINSTEAM_TOOL_DIR
    fi
fi
export ADOPT_LIB

# winsteam-env.sh derived WINSTEAM_TOOL_DIR before the arguments were parsed,
# from the configured tool or the newest build on disk. A requested --tool-tag
# is a deliberate switch to a different build, so repoint at it here: otherwise
# the install lands in the requested directory while every later stage -- the
# patches above all -- still works on the previously selected one.
if [ "$TOOL_TAG_SET" = 1 ] && [ -n "$TOOL_TAG" ]; then
    WINSTEAM_TOOL="$TOOL_TAG"
    WINSTEAM_TOOL_DIR="$WINSTEAM_COMPAT_DIR/$TOOL_TAG"
    export WINSTEAM_TOOL WINSTEAM_TOOL_DIR
fi

mkdir -p "$WINSTEAM_LOG_DIR" "$WINSTEAM_STATE" "$WINSTEAM_CACHE"

# Needed by both install_desktop and the shortcut backup, which can run
# independently of each other.
_apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"

# SteamSetup.exe writes "Steam.exe"; other paths produce "steam.exe". Wine is
# case-insensitive so the client works either way, but every check on the Linux
# side is case-sensitive and would report a perfectly good install as missing.
client_exe() {
    for _c in "$WINSTEAM_STEAM_DIR/steam.exe" "$WINSTEAM_STEAM_DIR/Steam.exe"; do
        [ -f "$_c" ] && { printf '%s' "$_c"; return 0; }
    done
    return 1
}

# A Windows program starts with the two letters "MZ". Not proof of a good
# installer, but a page of text or an empty file never passes.
is_windows_program() {
    [ "$(dd if="$1" bs=2 count=1 2>/dev/null)" = MZ ]
}

say()  { printf '%s\n' "$*"; printf '%s %s\n' "$(date '+%F %T')" "$*" >>"$SETUP_LOG" 2>/dev/null; }
step() { STEP=$((STEP + 1)); printf '@@STEP %d %d %s\n' "$STEP" "$TOTAL" "$1"; say "== $1"; }
pct()  { printf '@@PCT %s\n' "$1"; }
die()  { printf '@@DONE fail %s\n' "$*"; say "FAILED: $*"; exit 1; }
ok()   { printf '@@DONE ok %s\n' "$*"; say "$*"; }
have() { command -v "$1" >/dev/null 2>&1; }

# ---------------------------------------------------------------------------
# 0. preflight, report everything missing at once rather than one per run
# ---------------------------------------------------------------------------
# What is missing, in words: these reach the wizard as they are, in its log
# and in the line under its bar, so they are not the names of the checks
# ("steam-library", "flatpak:com.valvesoftware.Steam").
need() { MISSING="${MISSING:+$MISSING; }$1"; }

preflight() {
    MISSING=""
    for c in curl tar patch python3; do
        have "$c" || need "the command $c"
    done
    python3 -c "import pefile" 2>/dev/null \
        || need "the Python module pefile (python-pefile)"
    [ -n "$WINSTEAM_STEAM_ROOT" ] \
        || need "a Steam installation (none was found; WINSTEAM_STEAM_ROOT names one)"
    # Flatpak is only a dependency when Steam IS a Flatpak. Requiring it
    # unconditionally would make setup refuse to run on a native install,
    # which is the one case that has no sandbox to talk to in the first place.
    if [ "${WINSTEAM_FLATPAK:-0}" = 1 ]; then
        have flatpak || need "the command flatpak"
        flatpak info "$WINSTEAM_FLATPAK_APP" >/dev/null 2>&1 \
            || need "the Steam Flatpak ($WINSTEAM_FLATPAK_APP is not installed)"
    fi

    if [ -n "$MISSING" ]; then
        say "missing: $MISSING"
        printf '@@DONE fail missing: %s\n' "$MISSING"
        return 1
    fi
    say "all dependencies present"
    say "  steam install : $WINSTEAM_STEAM_ROOT"
    say "  steam backend : $([ "${WINSTEAM_FLATPAK:-0}" = 1 ] && echo flatpak || echo native)"
    say "  library to use: $ADOPT_LIB"
    say "  compat tools  : $WINSTEAM_COMPAT_DIR"
    say "  prefix        : $WINSTEAM_PREFIX_ROOT"
    printf '@@DONE ok preflight passed\n'
    return 0
}

# ---------------------------------------------------------------------------
run_setup() {
    say "=== winsteam setup started ==="
    pct 0

    step "Checking dependencies"
    preflight >/dev/null 2>&1 || { preflight; die "missing: $MISSING"; }
    # Before the desktop stage writes WinSteam's entry, which can open them.
    HANDLER_BEFORE_STEAM=$(handler_now steam)
    HANDLER_BEFORE_STEAMLINK=$(handler_now steamlink)
    pct 8

    # -- 1. the compatibility tool ------------------------------------------
    if [ "$DO_TOOL" = 1 ]; then
    step "Installing the Proton build ($WINSTEAM_REPO)"
    _have=$(cat "$WINSTEAM_TOOL_DIR/version" 2>/dev/null | awk '{print $2}')
    if [ -f "$WINSTEAM_TOOL_DIR/proton" ] && [ "${WINSTEAM_FORCE:-0}" != "1" ] \
       && { [ -z "$TOOL_TAG" ] || [ "$_have" = "$TOOL_TAG" ]; }; then
        say "already installed: $(cat "$WINSTEAM_TOOL_DIR/version" 2>/dev/null)"
        # Nothing was installed, so the updater wrote nothing down either.
        # After a reset the config names no build, and every start would then
        # take whichever patched build is newest on disk: the build this run
        # verified today, another one the day a second build is unpacked
        # (seen: setup over a reset left a config without the line the
        # first setup had written). Write down the build found, unless the
        # config already names one.
        if ! grep -q '^WINSTEAM_TOOL=' "$WINSTEAM_CONFIG" 2>/dev/null; then
            winsteam_record_tool "$WINSTEAM_TOOL" \
                && say "recorded WINSTEAM_TOOL=$WINSTEAM_TOOL (the config named no build)"
        fi
    else
        # A chosen tag that differs from what is installed is a deliberate
        # switch, so it overrides the "already installed" shortcut above.
        [ -n "$TOOL_TAG" ] && say "installing requested release: $TOOL_TAG"
        "$WINSTEAM_HOME/winsteam-update.sh" update $TOOL_TAG \
            || die "could not install the compat tool"
        # The updater chooses the release when no tag was given, and records
        # it; this shell still holds the value from before the install. Adopt
        # what it wrote, so the patch step and everything after it work on the
        # build that was just installed rather than the one it replaced.
        _new=$(sed -n 's/^WINSTEAM_TOOL=//p' "$WINSTEAM_CONFIG" 2>/dev/null | tail -1)
        if [ -n "$_new" ] && [ -f "$WINSTEAM_COMPAT_DIR/$_new/proton" ]; then
            WINSTEAM_TOOL="$_new"
            WINSTEAM_TOOL_DIR="$WINSTEAM_COMPAT_DIR/$_new"
            export WINSTEAM_TOOL WINSTEAM_TOOL_DIR
        fi
    fi
    fi
    pct 30

    # -- 2. patches ----------------------------------------------------------
    # Compatibility patches modify the installed tool tree, so every module in
    # patches/ must be re-applied after an install or upgrade.
    if [ "$DO_PATCHES" = 1 ]; then
        step "Applying compatibility patches"
        "$WINSTEAM_HOME/reapply-wineland-patches.sh" "$WINSTEAM_TOOL_DIR" \
            || die "patching failed"
    else
        say "SKIPPED: patches (the client will be destroyed on launch without them)"
    fi
    # The Steam Linux Runtime Proton starts through. WinSteam keeps its own
    # copy, because the Windows client deletes the one in the shared library
    # whenever Valve updates it (winsteam-runtime.sh has the details). Every
    # later step that runs something in the prefix goes through it.
    step "Installing the Steam Linux Runtime"
    "$WINSTEAM_HOME/winsteam-runtime.sh" ensure >>"$SETUP_LOG" 2>&1 \
        || die "could not install the Steam Linux Runtime. See $SETUP_LOG"
    pct 40

    # -- 3. the prefix -------------------------------------------------------
    # Proton runs inside the Steam flatpak sandbox, so the prefix has to be
    # visible from in there. The default location (~/.local/state) is NOT in
    # the sandbox's filesystem list, so without this a fresh install fails in a
    # way that looks like "the installer did nothing": every command runs, and
    # every file it writes lands somewhere the sandbox cannot see.
    if [ "$DO_PREFIX" = 1 ] && [ "$WINSTEAM_FLATPAK" = 1 ]; then
        mkdir -p "$WINSTEAM_PREFIX_ROOT" 2>/dev/null
        # An existence test inside the sandbox proves nothing: the sandbox has
        # a private home, so the path can "exist" there without being the
        # shared host directory. Write a token on the host and require the
        # sandbox to read the same bytes back.
        _probe="$WINSTEAM_PREFIX_ROOT/.winsteam-setup-probe"
        _token="winsteam-$$-$(date +%s)"
        printf '%s' "$_token" > "$_probe" 2>/dev/null
        _seen=$(flatpak run --command=sh "$WINSTEAM_FLATPAK_APP" \
                -c 'cat "$1" 2>/dev/null' _ "$_probe" 2>/dev/null)
        rm -f "$_probe" 2>/dev/null
        if [ "$_seen" != "$_token" ]; then
            say "granting the Steam sandbox access to $WINSTEAM_PREFIX_ROOT"
            flatpak override --user \
                --filesystem="$WINSTEAM_PREFIX_ROOT" "$WINSTEAM_FLATPAK_APP" \
                2>>"$SETUP_LOG" \
                && say "  (undo with: flatpak override --user --nofilesystem=$WINSTEAM_PREFIX_ROOT $WINSTEAM_FLATPAK_APP)" \
                || say "WARNING: could not grant sandbox access; install may fail"
        fi
    fi

    if [ "$DO_PREFIX" = 1 ]; then
    step "Creating the wine prefix"
    if [ -d "$WINSTEAM_PREFIX/drive_c" ]; then
        say "prefix already exists at $WINSTEAM_PREFIX"
    else
        mkdir -p "$WINSTEAM_PREFIX_ROOT" || die "cannot create $WINSTEAM_PREFIX_ROOT"
        say "running wineboot (first run takes a minute)"
        # Through proton so the prefix matches what the client will run under.
        WINSTEAM_ALLOW_CREATE=1 \
        "$WINSTEAM_HOME/winsteam-run-in-prefix.sh" wineboot -u >>"$SETUP_LOG" 2>&1 \
            || die "wineboot failed (see $SETUP_LOG)"
    fi
    if [ ! -d "$WINSTEAM_PREFIX/drive_c" ]; then
        # Under Flatpak the usual cause is that the sandbox cannot write here,
        # so Proton created the prefix inside its own private home where the
        # host cannot see it. wineboot reports success either way, which is why
        # this looks like a mystery unless it is spelled out.
        if [ "${WINSTEAM_FLATPAK:-0}" = 1 ]; then
            say "the prefix was not created on disk."
            say "The Steam Flatpak sandbox almost certainly cannot write to:"
            say "    $WINSTEAM_PREFIX_ROOT"
            say "Grant it and run setup again:"
            say "    flatpak override --user --filesystem=$WINSTEAM_PREFIX_ROOT $WINSTEAM_FLATPAK_APP"
            die "prefix was not created (sandbox cannot write to $WINSTEAM_PREFIX_ROOT)"
        fi
        die "prefix was not created (see $SETUP_LOG)"
    fi
    # Proton has just linked the new prefix's Steam/appcache to the Linux
    # client's, and the installer below deletes what it finds under that
    # name (winsteam-env.sh has the measurement).
    winsteam_own_appcache
    fi
    pct 55

    # -- 4. Windows Steam ----------------------------------------------------
    if [ "$DO_CLIENT" = 1 ]; then
    step "Installing the Windows Steam client"
    if client_exe >/dev/null; then
        say "the client is already present"
    else
        _ss="$WINSTEAM_CACHE/SteamSetup.exe"
        [ -f "$WINSTEAM_HOME/SteamSetup.exe" ] && cp "$WINSTEAM_HOME/SteamSetup.exe" "$_ss"
        # What an earlier run left under this name is only the installer if
        # it is a Windows program. Anything else is fetched again.
        is_windows_program "$_ss" || rm -f "$_ss"
        if [ ! -f "$_ss" ]; then
            say "downloading SteamSetup.exe"
            # Valve's installer. WINSTEAM_STEAMSETUP_URL names another
            # place to fetch it from; a SteamSetup.exe beside these scripts
            # is used without any download (above).
            _ss_url="${WINSTEAM_STEAMSETUP_URL:-https://cdn.akamai.steamstatic.com/client/installer/SteamSetup.exe}"
            # Under another name until it is whole: a transfer that broke
            # half way must not stay in the cache as SteamSetup.exe, or every
            # later run runs that half without asking the network again.
            rm -f "$_ss.part"
            curl -fL --retry 3 -o "$_ss.part" "$_ss_url" \
                || { rm -f "$_ss.part"; die "could not download SteamSetup.exe from $_ss_url"; }
            # A network that answers every address with its own sign-in page
            # sends a page, with success. Running that gives two minutes of
            # waiting and "Steam did not install".
            is_windows_program "$_ss.part" || {
                rm -f "$_ss.part"
                die "$_ss_url did not send a Windows program (a network sign-in page, perhaps); nothing was installed"
            }
            mv "$_ss.part" "$_ss" || die "cannot write $_ss"
        fi
        # Run it from inside drive_c. $WINSTEAM_CACHE is on the host and is
        # not part of the sandbox's filesystem list, so passing that path
        # gives an installer that starts, finds nothing, and exits 0.
        cp "$_ss" "$WINSTEAM_PREFIX/drive_c/SteamSetup.exe" \
            || die "cannot stage the installer into the prefix"
        # Again here: this stage also runs on a prefix made some other way.
        winsteam_own_appcache
        say "running the installer silently"
        "$WINSTEAM_HOME/winsteam-run-in-prefix.sh" 'C:\SteamSetup.exe' /S \
            >>"$SETUP_LOG" 2>&1 || true
        # /S returns before it has finished writing; wait for the artefact.
        _n=0
        while [ $_n -lt 60 ] && ! client_exe >/dev/null; do
            _n=$((_n + 1)); sleep 2
        done
        rm -f "$WINSTEAM_PREFIX/drive_c/SteamSetup.exe"
        # The installer removed the appcache it found, which was the
        # prefix's own directory. Put one back: with nothing there Proton
        # links it to the Linux client's at the next start.
        winsteam_own_appcache
        # The installer that did not install is not kept for the next run:
        # nothing here can tell a damaged one from a good one that failed
        # for another reason, and it is a small download.
        client_exe >/dev/null || {
            rm -f "$_ss"
            die "Steam did not install (see $SETUP_LOG)"
        }
    fi
    fi
    pct 70

    # -- 5. mount the Steam libraries ----------------------------------------
    # Without this a fresh prefix produces a client that sees no games at all:
    # wineboot creates only c: and z:, so an existing library is not reachable
    # from inside the prefix and every installed title looks uninstalled.
    #
    # Each library needs two things. A drive mapping, so it has a Windows path
    # at all -- the PARENT is mapped, so a library at <parent>/Steam appears as
    # D:\Steam. And an entry in the client's libraryfolders.vdf, because Steam
    # only scans folders it has been told about. Games are not copied: a Proton
    # title on Linux already holds the Windows depots, which is why the same
    # files serve both clients.
    #
    # Several libraries are supported, each taking the next free drive letter.
    if [ "$DO_LIBRARY" = 1 ]; then
    step "Mounting the Steam libraries"
    _dos="$WINSTEAM_PREFIX/dosdevices"
    mkdir -p "$_dos" 2>/dev/null
    mkdir -p "$WINSTEAM_STEAM_DIR/steamapps" 2>/dev/null
    _lf="$WINSTEAM_STEAM_DIR/steamapps/libraryfolders.vdf"
    _any=0

    # Next drive letter that is not already taken by something we did not make.
    # s: and t: are missing on purpose: Proton recreates s: for
    # PROTON_SET_GAME_DRIVE and t: for PROTON_SET_STEAM_DRIVE on every launch,
    # and removes whichever one it is not asked for. A library mounted there
    # would be repointed or unmounted between launches.
    next_letter() {
        for _c in d e f g h i j k l m n o p q r u v w x y; do
            # Free means nothing is there at all. -e follows symlinks, so a
            # dangling one needs -L as well. A symlink is never free: that
            # would hand the same letter to every library and silently
            # unmount the previous one.
            if [ ! -e "$_dos/$_c:" ] && [ ! -L "$_dos/$_c:" ]; then
                printf '%s' "$_c"; return 0
            fi
        done
        return 1
    }
    # A library already mounted keeps its letter, so re-running does not
    # shuffle drives underneath an installed game's stored paths.
    letter_for() {
        _target=$1
        for _l in "$_dos"/?:; do
            [ -L "$_l" ] || continue
            case "$(basename "$_l")" in c:|z:) continue ;; esac
            if [ "$(readlink -f "$_l")" = "$(readlink -f "$_target")" ]; then
                basename "$_l" | cut -c1; return 0
            fi
        done
        return 1
    }

    winsteam_library_list | while IFS= read -r _lib; do
        [ -d "$_lib" ] || { say "skipping missing library: $_lib"; continue; }
        _libparent=$(dirname "$_lib")
        _libname=$(basename "$_lib")
        _let=$(letter_for "$_libparent") || _let=$(next_letter) || {
            say "WARNING: no free drive letter for $_lib"; continue; }
        ln -sfn "$_libparent" "$_dos/$_let:" || {
            say "WARNING: cannot map $_let: -> $_libparent"; continue; }
        _up=$(printf '%s' "$_let" | tr 'a-z' 'A-Z')
        _winpath="$_up:\\$_libname"
        _winpath_esc="$_up:\\\\$_libname"
        say "mapped $_let: -> $_libparent   ($_winpath)"

        # The file stores the path escaped ("D:\\Steam"), so search for that
        # form; grepping the unescaped one never matches, and every run would
        # report "registered" even when it had changed nothing.
        if grep -qF "$_winpath_esc" "$_lf" 2>/dev/null; then
            say "  already registered as $_winpath"
        elif client_running; then
            # The client rewrites this file on exit, so an edit now is lost.
            say "  WARNING: steam.exe is running; not editing libraryfolders.vdf"
        else
            python3 "$WINSTEAM_HOME/winsteam_library.py" add "$_winpath" >>"$SETUP_LOG" 2>&1 \
                && say "  registered $_winpath" \
                || say "  WARNING: could not register $_winpath (see $SETUP_LOG)"
        fi
        _n=$(ls "$_lib/steamapps/common" 2>/dev/null | wc -l)
        say "  $_n game directories reachable as $_winpath"
    done
    fi
    pct 74

    # -- 6. migration from the Linux install ---------------------------------
    # Each of these is separately opt-in. They move data the user already has,
    # so consenting to "install Windows Steam" is not consent to rearrange
    # saves or launch options.
    _mig="$WINSTEAM_HOME/winsteam_migrate.py"
    if [ "$DO_MIG_LAUNCHOPTS" = 1 ]; then
    step "Migrating launch options"
    python3 "$_mig" launchopts --apply 2>&1 | tee -a "$SETUP_LOG"
    say "note: anything using %command% or a wrapper cannot be represented by"
    say "      Windows Steam and was reported above rather than dropped"
    fi
    pct 76

    if [ "$DO_MIG_SAVES" = 1 ]; then
    step "Migrating saves and compatdata"
    python3 "$_mig" saves --apply 2>&1 | tee -a "$SETUP_LOG"
    fi
    pct 78

    if [ "$DO_MIG_CONTROLLERS" = 1 ]; then
    step "Migrating controller layouts"
    python3 "$_mig" controllers --apply 2>&1 | tee -a "$SETUP_LOG"
    fi
    pct 80

    if [ "$DO_MIG_NONSTEAM" = 1 ]; then
    step "Migrating non-Steam games"
    python3 "$_mig" nonsteam --apply 2>&1 | tee -a "$SETUP_LOG"
    fi
    pct 82

    # -- 7. beta opt-in ------------------------------------------------------
    if [ "$BETA_SET" = 1 ]; then
    step "Selecting the client branch"
    _pkg="$WINSTEAM_STEAM_DIR/package"
    mkdir -p "$_pkg" 2>/dev/null
    if [ "$DO_BETA" = "1" ]; then
        # Steam reads this file at startup and self-updates onto that branch.
        printf 'publicbeta\n' > "$_pkg/beta" || die "cannot write $_pkg/beta"
        say "opted into publicbeta: the client will update itself on first run"
    else
        rm -f "$_pkg/beta"
        say "using the stable branch"
    fi
    else
        say "client branch left as-is (no --beta/--no-beta given)"
    fi
    pct 84

    # -- 8. graphics ---------------------------------------------------------
    # Without this the prefix renders through wined3d: no DXVK_HDR, no
    # VKD3D_FRAME_RATE, and poor DX11/12 performance.
    if [ "$DO_GRAPHICS" = 1 ]; then
    step "Installing renderer and layer components"
    if [ -x "$WINSTEAM_HOME/install-prefix-graphics.sh" ]; then
        "$WINSTEAM_HOME/install-prefix-graphics.sh" >>"$SETUP_LOG" 2>&1 \
            || say "WARNING: graphics install reported an error (see $SETUP_LOG)"
    else
        say "WARNING: install-prefix-graphics.sh missing; prefix may use wined3d"
    fi
    if [ -f "$WINSTEAM_HOME/winsteam/renderer/dxwrapper.py" ]; then
        PYTHONPATH="$WINSTEAM_HOME" python3 -m winsteam.renderer.dxwrapper install \
            >>"$SETUP_LOG" 2>&1 \
            || say "WARNING: dxwrapper install reported an error (see $SETUP_LOG)"
    else
        say "WARNING: the dxwrapper module is missing. dxwrapper is unavailable"
    fi
    if [ -f "$WINSTEAM_HOME/winsteam/vulkan_runtime.py" ]; then
        PYTHONPATH="$WINSTEAM_HOME" python3 -m winsteam.vulkan_runtime install \
            >>"$SETUP_LOG" 2>&1 \
            || say "WARNING: Vulkan overlay runtime install failed. See $SETUP_LOG"
    else
        say "WARNING: Vulkan overlay runtime helper is missing"
    fi
    # vkSumi is the one layer Proton does not carry itself, so unlike vkBasalt
    # and the low latency layer it has to be installed for its enable switch to
    # mean anything. Never fatal: a machine without it simply has one fewer
    # option, and WinSteam says so in the warnings rather than here.
    if [ -f "$WINSTEAM_HOME/winsteam_vksumi.py" ]; then
        _vksumi=$(python3 "$WINSTEAM_HOME/winsteam_vksumi.py" install 2>>"$SETUP_LOG")
        say "  vkSumi colour grading layer: ${_vksumi:-install failed, see $SETUP_LOG}"
    else
        say "WARNING: winsteam_vksumi.py is missing. vkSumi is unavailable"
    fi
    fi
    pct 88

    # -- 9. desktop integration ----------------------------------------------
    # Adding entries is additive and safe. Becoming the *default* steam://
    # handler, and removing the Linux Steam entries, are separate decisions
    # with visible consequences, so they are separate prompts.
    if [ "$DO_DESKTOP" = 1 ]; then
        step "Adding desktop entries"
        install_desktop
    else
        say "SKIPPED: desktop entries"
    fi
    pct 90

    # -- 10. per-game Windows Steam entries ----------------------------------
    # Purely additive: writes winsteam-* entries and touches nothing existing.
    if [ "$DO_SHORTCUTS" = 1 ]; then
    step "Adding per-game Windows Steam entries"
    if [ -x "$WINSTEAM_HOME/gen-game-shortcuts.sh" ]; then
        "$WINSTEAM_HOME/gen-game-shortcuts.sh" >>"$SETUP_LOG" 2>&1 \
            && say "wrote per-game entries" \
            || say "WARNING: shortcut generation reported an error"
    else
        say "WARNING: gen-game-shortcuts.sh missing"
    fi
    fi
    pct 92

    # -- 11. replace the Linux Steam application entries ----------------------
    if [ "$DO_REPLACE_ENTRIES" = 1 ]; then
    step "Replacing Linux Steam application entries"
    _bk="$WINSTEAM_STATE/desktop-backup-$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$_bk"
    _n=0 _nw=0 _already=0 _made=0 _kept=0
    # Every entry under the folder, not only the ones at its top: Wine puts
    # the entries of programs installed in a prefix under wine/Programs/, and
    # a Windows Steam installed in a plain Wine prefix is a "Steam" in the
    # menu that starts a second client beside this one.
    _list="$_bk/.entries"
    find "$_apps" -type f -name '*.desktop' 2>/dev/null > "$_list"
    while IFS= read -r _f; do
        [ -f "$_f" ] || continue
        case "$(basename "$_f")" in winsteam-*) continue ;; esac
        _kind=$(steam_entry_kind "$_f") || continue
        # Under the path it has below the folder: two entries of one name in
        # two sub-folders are two files to give back.
        _rel=${_f#"$_apps"/}
        _id=$(printf '%s' "$_rel" | tr / -)
        # An entry an earlier run hid is left as it is: hiding it again would
        # add the line again, count the entry as newly hidden, and put the
        # already hidden file into the new backup as if it were the original.
        if [ "$(entry_key "$_f" Hidden)" = true ] || { keeps_links "$_id" \
             && [ "$(entry_key "$_f" NoDisplay)" = true ]; }; then
            _already=$((_already + 1))
            continue
        fi
        mkdir -p "$_bk/$(dirname "$_rel")" 2>/dev/null
        cp -p "$_f" "$_bk/$_rel" 2>/dev/null
        # Hidden rather than deleted: reversible, and the package manager
        # will not fight a user-level override the way it would a deletion.
        # The entry that keeps the links is only taken out of the menu.
        if keeps_links "$_id"; then
            menu_hide_entry "$_f" || continue
            _kept=$((_kept + 1))
        else
            hide_entry "$_f" || continue
        fi
        _n=$((_n + 1))
        [ "$_kind" = wine ] && _nw=$((_nw + 1))
    done < "$_list"
    # Entries outside the user's folder: a package's, a system-wide
    # Flatpak's. The Linux client's own entry is normally one of these, so
    # the user's folder alone would leave it in the menu. Such a file is not
    # ours to edit. A file of the same name in the user's folder decides for
    # it, and one with Hidden=true takes it out of the menu: deleting that
    # file is the undo.
    _seen="$_bk/.seen"; : > "$_seen"
    _oifs=$IFS; IFS=:
    for _d in ${XDG_DATA_DIRS:-/usr/local/share:/usr/share}; do
        IFS=$_oifs
        _sys="${_d%/}/applications"
        [ -d "$_sys" ] || continue
        find "$_sys" -type f -name '*.desktop' 2>/dev/null > "$_list"
        while IFS= read -r _f; do
            _rel=${_f#"$_sys"/}
            # The first folder that has a name decides it; later ones are
            # not in the menu under it anyway.
            grep -qxF "$_rel" "$_seen" && continue
            printf '%s\n' "$_rel" >> "$_seen"
            # The user's folder decides for this name already.
            [ -e "$_apps/$_rel" ] && continue
            case "$(basename "$_f")" in winsteam-*) continue ;; esac
            _kind=$(steam_entry_kind "$_f") || continue
            mkdir -p "$(dirname "$_apps/$_rel")" 2>/dev/null
            if keeps_links "$(printf '%s' "$_rel" | tr / -)"; then
                # The links stay with this entry: a file with Hidden=true
                # would make it not exist, so the whole entry is written,
                # out of the menu only.
                {
                    printf '# Written by WinSteam setup to take %s out of the menu.\n' "$_f"
                    printf '# It still opens the steam:// links. Delete this file to show it again.\n'
                    menu_hidden_text "$_f"
                } > "$_apps/$_rel" || continue
                _kept=$((_kept + 1))
            else
            {
                printf '# Written by WinSteam setup to take %s out of the menu.\n' "$_f"
                printf '# Delete this file to show it again.\n'
                printf '[Desktop Entry]\nType=Application\nName=%s\nHidden=true\n' \
                    "$(entry_key "$_f" Name)"
            } > "$_apps/$_rel" || continue
            fi
            printf '%s\n' "$_apps/$_rel" >> "$_bk/made-by-winsteam.txt"
            _n=$((_n + 1)); _made=$((_made + 1))
            [ "$_kind" = wine ] && _nw=$((_nw + 1))
        done < "$_list"
    done
    IFS=$_oifs
    rm -f "$_list" "$_seen"
    if [ "$_n" -gt 0 ]; then
        say "hid $_n Steam entries (backed up to $_bk)"
        [ "$_nw" -gt 0 ] && say "  $_nw of them start a Windows Steam installed in another Wine prefix"
        [ "$_n" -gt "$_made" ] && say "to undo: restore the .desktop files from that directory"
        [ "$_made" -gt 0 ] && say "  $_made of them are system entries, hidden by a file of the same name in $_apps; to show one again, delete that file (listed in $_bk/made-by-winsteam.txt)"
        [ "$_kept" -gt 0 ] && say "  $_kept of them still open steam:// links, which stay with them: taken out of the menu (NoDisplay=true), not hidden"
    else
        rmdir "$_bk" 2>/dev/null
        say "hid no Steam entries: none are left to hide in $_apps or the system's application folders"
    fi
    [ "$_already" -gt 0 ] && say "  $_already were hidden already and were left as they are"
    if [ "$DO_SHORTCUTS" != 1 ] && [ -x "$WINSTEAM_HOME/gen-game-shortcuts.sh" ]; then
        # Otherwise hiding the Linux entries would leave no way to start games.
        "$WINSTEAM_HOME/gen-game-shortcuts.sh" >>"$SETUP_LOG" 2>&1 \
            && say "wrote Windows Steam entries for installed games" \
            || say "WARNING: shortcut generation reported an error"
    fi
    have update-desktop-database && update-desktop-database "$_apps" 2>/dev/null
    fi
    pct 94

    # -- 12. default steam:// handler -----------------------------------------
    if [ "$MIME_SET" = 1 ]; then
    step "Choosing the default steam:// handler"
    if [ "$DO_MIME" = 1 ]; then
        if have xdg-mime; then
            xdg-mime default winsteam-url-handler.desktop x-scheme-handler/steam 2>/dev/null
            xdg-mime default winsteam-url-handler.desktop x-scheme-handler/steamlink 2>/dev/null
            say "steam:// links now open in Windows Steam"
        else
            say "WARNING: xdg-mime not available; handler unchanged"
        fi
    else
        keep_handler steam "$HANDLER_BEFORE_STEAM"
        keep_handler steamlink "$HANDLER_BEFORE_STEAMLINK"
    fi
    else
        say "steam:// handler: neither --mime nor --no-mime was given"
        keep_handler steam "$HANDLER_BEFORE_STEAM"
        keep_handler steamlink "$HANDLER_BEFORE_STEAMLINK"
    fi
    pct 96

    # -- 13. verify ----------------------------------------------------------
    step "Verifying"
    verify_install || die "verification failed"
    pct 100
    ok "setup complete"
}

# The value of KEY in FILE's [Desktop Entry] group. Only that group: an
# entry's actions have Exec lines of their own (a "Native Linux Steam" action
# would make a "Steam (Windows)" entry pass for Linux Steam), and a key in an
# action group says nothing about the entry.
entry_key() {
    awk -v k="$2" '
        /^\[/ { main = ($0 == "[Desktop Entry]"); next }
        main && index($0, k "=") == 1 { print substr($0, length(k) + 2); exit }
    ' "$1" 2>/dev/null
}

# linux or wine for an entry that starts a Steam client, by its Exec line;
# nothing and status 1 for any other. Matching on the Exec line rather than
# the filename avoids touching entries that merely mention Steam.
steam_entry_kind() {
    _sek=Exec=$(entry_key "$1" Exec)
    if printf '%s\n' "$_sek" | grep -qE '^Exec=.*(com\.valvesoftware\.Steam|/steam(\.sh)?( |$)|steam://)'; then
        echo linux
    elif printf '%s\n' "$_sek" | grep -qE '^Exec=.*(^|[ /"=])wine(64)?"? .*[\\/][Ss]team\.(lnk|exe)"?[[:space:]]*$'; then
        echo wine
    else
        return 1
    fi
}

# Hidden=true into FILE's [Desktop Entry] group, not at the end of the file:
# that is the last group, which in an entry with actions (Linux Steam's has
# eleven) is an action, and the entry would stay in the menu.
hide_entry() {
    # Written back into the same file, so that it keeps its mode and owner.
    _he=$(awk '{ print } $0 == "[Desktop Entry]" && !done { print "Hidden=true"; done = 1 }' "$1") \
        && printf '%s\n' "$_he" > "$1"
}

# NoDisplay=true in FILE's [Desktop Entry] group, in place of any NoDisplay
# line there: out of the menu, and still an application that opens what it
# is the default for. Hidden=true means the entry does not exist: with the
# links left with the Linux client's entry and that entry hidden, KDE's
# xdg-mime still names it and gio sends the links to WinSteam.
menu_hidden_text() {
    awk '/^\[/ { main = ($0 == "[Desktop Entry]") }
         main && index($0, "NoDisplay=") == 1 { next }
         { print }
         $0 == "[Desktop Entry]" && !done { print "NoDisplay=true"; done = 1 }' "$1"
}
menu_hide_entry() {
    # Written back into the same file, so that it keeps its mode and owner.
    _mh=$(menu_hidden_text "$1") && printf '%s\n' "$_mh" > "$1"
}

# Whether the entry with desktop ID $1 is the one steam:// or steamlink://
# links stay with after this run: they were not taken (--mime), and it is
# what answered them before.
keeps_links() {
    [ "$DO_MIME" = 1 ] && return 1
    [ -n "$1" ] || return 1
    [ "$1" = "${HANDLER_BEFORE_STEAM:-}" ] || [ "$1" = "${HANDLER_BEFORE_STEAMLINK:-}" ]
}

# The desktop entry that answers SCHEME:// links now, as xdg-mime says.
handler_now() {
    have xdg-mime || return 0
    xdg-mime query default "x-scheme-handler/$1" 2>/dev/null
}

# A run that was not asked to take SCHEME:// links over leaves them with the
# handler that answered before it (BEFORE). WinSteam's entry can open them,
# and where no default was ever chosen it is the one xdg-mime and gio answer
# with once it is written: setup would say "left with the existing handler"
# and the links would go to WinSteam (measured with a system-wide
# steam.desktop). So the handler from before is written down as the default.
keep_handler() {
    _kh_s=$1; _kh_was=$2
    if ! have xdg-mime; then
        say "$_kh_s:// links: xdg-mime is not available, so the handler was neither asked nor changed"
        return 0
    fi
    _kh_now=$(handler_now "$_kh_s")
    if [ "$_kh_now" != winsteam-url-handler.desktop ]; then
        say "$_kh_s:// links left with ${_kh_now:-no handler}"
    elif [ "$_kh_was" = winsteam-url-handler.desktop ]; then
        say "$_kh_s:// links: WinSteam answered them before this run already; left as they are"
    elif [ -z "$_kh_was" ]; then
        say "$_kh_s:// links: no handler was set before, so WinSteam's entry answers them now"
    elif xdg-mime default "$_kh_was" "x-scheme-handler/$_kh_s" 2>/dev/null \
         && [ "$(handler_now "$_kh_s")" = "$_kh_was" ]; then
        say "$_kh_s:// links left with $_kh_was (written down as the default, so WinSteam's entry does not take them)"
    else
        say "WARNING: $_kh_s:// links: $_kh_was could not be written down as the default; WinSteam's entry answers them now"
    fi
}

install_desktop() {
    mkdir -p "$_apps"
    # The icon must be installed BEFORE the entries reference it, or the first
    # thing that reads them finds Icon=winsteam with nothing behind it and
    # caches the miss. Without its own icon WinSteam would look exactly like
    # Linux Steam in the application menu -- the one place the two most need
    # telling apart.
    if [ -f "$WINSTEAM_HOME/winsteam_icon.py" ]; then
        python3 "$WINSTEAM_HOME/winsteam_icon.py" 2>&1 | while IFS= read -r _l; do
            say "$_l"
        done
    else
        say "WARNING: winsteam_icon.py is missing; entries will have no icon"
    fi
    cat > "$_apps/winsteam-url-handler.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=WinSteam URL Handler
GenericName=Steam Link Handler
Comment=Routes steam:// links to the Windows Steam client
Exec=$WINSTEAM_HOME/winsteam-url-handler.sh %u
Icon=winsteam
Terminal=false
NoDisplay=true
StartupNotify=false
MimeType=x-scheme-handler/steam;x-scheme-handler/steamlink;
Categories=Network;
EOF
    cat > "$_apps/winsteam-launcher.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=WinSteam
GenericName=Windows Steam Launcher
Comment=Per-game settings and launcher for the Windows Steam client
Exec=python3 $WINSTEAM_HOME/winsteam_launcher.py
Icon=winsteam
Terminal=false
StartupNotify=true
StartupWMClass=WinSteam
Categories=Game;
Keywords=steam;proton;wine;windows;overlay;wayland;gaming;
EOF
    have update-desktop-database && update-desktop-database "$_apps" 2>/dev/null
    # Deliberately NOT calling `xdg-mime default` here. Advertising that this
    # entry *can* handle steam:// is additive; becoming the default handler
    # takes the association away from Linux Steam, which is the user's call
    # and is asked separately.
    say "desktop entries written to $_apps"
}

verify_install() {
    _rc=0
    _chk() { printf '  %-42s %s\n' "$1" "$2"; [ "$2" = "OK" ] || _rc=1; }
    [ -f "$WINSTEAM_TOOL_DIR/proton" ] && _chk "compat tool installed" OK || _chk "compat tool installed" MISSING
    "$WINSTEAM_HOME/reapply-wineland-patches.sh" --check --tool-only "$WINSTEAM_TOOL_DIR" >/dev/null 2>&1 \
        && _chk "compatibility patch modules" OK || _chk "compatibility patch modules" MISSING
    client_exe >/dev/null && _chk "Windows Steam client" OK || _chk "Windows Steam client" MISSING
    [ -d "$WINSTEAM_PREFIX/drive_c" ] && _chk "wine prefix" OK || _chk "wine prefix" MISSING
    # Reported but never fatal: without it the vkSumi switch is simply one
    # fewer option, which is not a broken install.
    _vks=$(python3 "$WINSTEAM_HOME/winsteam_vksumi.py" status 2>/dev/null)
    printf '  %-42s %s\n' "vkSumi colour grading layer" "${_vks:-not installed}"
    # Whose steam:// links are is the user's choice, and the wizard's default
    # leaves them with the handler they had, so another handler does not
    # fail the verification: a first-time setup that did everything it was
    # asked would end "verification failed". It fails a run that was asked
    # to take the links over and did not. Anything else is reported.
    _h=$(xdg-mime query default x-scheme-handler/steam 2>/dev/null)
    if [ "$_h" = "winsteam-url-handler.desktop" ]; then
        _chk "steam:// handler" OK
    elif [ "$MIME_SET" = 1 ] && [ "$DO_MIME" = 1 ]; then
        _chk "steam:// handler" "${_h:-none} (WinSteam was asked for)"
    else
        printf '  %-42s %s\n' "steam:// handler" "${_h:-none} (not WinSteam, left as it is)"
    fi
    # The same sandbox requirement list the wizard gates its install on. It
    # prints the flatpak override commands for anything unreachable.
    if python3 "$WINSTEAM_HOME/winsteam_perms.py"; then
        _chk "sandbox requirements" OK
    else
        _chk "sandbox requirements" INCOMPLETE
    fi
    return $_rc
}

usage() {
    cat <<'EOF'
usage: winsteam-setup.sh preflight     check dependencies only, change nothing
       winsteam-setup.sh run           do the setup
       winsteam-setup.sh run --beta    the same, and opt the client into the Steam beta
       winsteam-setup.sh verify        check an existing installation
Every stage can be run again: work that is already done is skipped.
EOF
}

case "${1:-run}" in
    preflight) preflight ;;
    verify)    verify_install ;;
    run)       run_setup ;;
    *) usage; exit 2 ;;
esac
