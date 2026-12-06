#!/bin/sh
# First-time deployment of Windows Steam under a patched proton-salkim (Wineland) build.
set -u

. "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"

STEP=0
SETUP_LOG="$WINSTEAM_LOG_DIR/setup.log"

# Install stages run unless turned off.
DO_TOOL=1 DO_PATCHES=1 DO_PREFIX=1 DO_CLIENT=1 DO_GRAPHICS=1 DO_DESKTOP=1
DO_LIBRARY=1
# Migration and takeover stages touch data the user already has, so they are off unless asked for.
DO_MIG_LAUNCHOPTS=0 DO_MIG_SAVES=0 DO_MIG_CONTROLLERS=0 DO_MIG_NONSTEAM=0
DO_REPLACE_ENTRIES=0 DO_MIME=0
MIME_SET=0
# Where to migrate from. Empty means "use the auto-detected Linux Steam".
MIGRATE_FROM=""
# No default: a run that names no build keeps the one in use, or the updater picks the newest.
TOOL_TAG=""
# Set when the run names a build, which outranks the configured tool and the newest on disk.
TOOL_TAG_SET=0
DO_BETA=0 DO_SHORTCUTS=0
# Set when the run names a branch: saying nothing must not move a beta client back to stable.
BETA_SET=0
for a in "$@"; do
    case "$a" in
        # Every stage takes both forms, since the help advertises both.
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
        # Refuse an unknown option: a typo that fell through would run every stage with defaults.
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
# One per step that runs, so the wizard never shows a step number above the total.
TOTAL=$((1 + DO_TOOL + DO_PATCHES + 1 + DO_PREFIX + DO_CLIENT + DO_LIBRARY \
         + DO_MIG_LAUNCHOPTS + DO_MIG_SAVES + DO_MIG_CONTROLLERS \
         + DO_MIG_NONSTEAM + BETA_SET + DO_GRAPHICS + DO_DESKTOP + DO_SHORTCUTS \
         + DO_REPLACE_ENTRIES + MIME_SET + 1))

# The picked folder is the library to adopt, and the Steam root only when it is a full install.
ADOPT_LIB="${WINSTEAM_STEAM_ROOT:-}"
if [ -n "$MIGRATE_FROM" ]; then
    export WINSTEAM_MIGRATE_FROM="$MIGRATE_FROM"
    ADOPT_LIB="$MIGRATE_FROM"
    if "$WINSTEAM_PYTHON" "$WINSTEAM_HOME/winsteam_detect.py" --check "$MIGRATE_FROM" --json \
         2>/dev/null | grep -q '"full_install": true'; then
        _old_root=${WINSTEAM_STEAM_ROOT:-}
        export WINSTEAM_STEAM_ROOT="$MIGRATE_FROM"
        # Only a compat folder derived from the old root follows the new one; a user-set one stays.
        if [ "$WINSTEAM_COMPAT_DIR" = "${_old_root:+$_old_root/compatibilitytools.d}" ]; then
            WINSTEAM_COMPAT_DIR="$WINSTEAM_STEAM_ROOT/compatibilitytools.d"
        fi
        unset _old_root
        WINSTEAM_TOOL_DIR=$(winsteam_tool_dir)
        export WINSTEAM_COMPAT_DIR WINSTEAM_TOOL_DIR
    fi
fi
export ADOPT_LIB

# The env file picked the tool before the arguments were parsed; a requested tag repoints it.
if [ "$TOOL_TAG_SET" = 1 ] && [ -n "$TOOL_TAG" ]; then
    WINSTEAM_TOOL="$TOOL_TAG"
    WINSTEAM_TOOL_DIR="$WINSTEAM_COMPAT_DIR/$TOOL_TAG"
    export WINSTEAM_TOOL WINSTEAM_TOOL_DIR
fi

mkdir -p "$WINSTEAM_LOG_DIR" "$WINSTEAM_STATE" "$WINSTEAM_CACHE"

# Used by install_desktop and by the shortcut backup, which run independently.
_apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"

# The installer writes Steam.exe or steam.exe, and checks on the Linux side are case-sensitive.
client_exe() {
    for _c in "$WINSTEAM_STEAM_DIR/steam.exe" "$WINSTEAM_STEAM_DIR/Steam.exe"; do
        [ -f "$_c" ] && { printf '%s' "$_c"; return 0; }
    done
    return 1
}

# A Windows program starts with the letters MZ; a page of text or an empty file does not.
is_windows_program() {
    [ "$(dd if="$1" bs=2 count=1 2>/dev/null)" = MZ ]
}

say()  { printf '%s\n' "$*"; printf '%s %s\n' "$(date '+%F %T')" "$*" >>"$SETUP_LOG" 2>/dev/null; }
step() { STEP=$((STEP + 1)); printf '@@STEP %d %d %s\n' "$STEP" "$TOTAL" "$1"; say "== $1"; }
pct()  { printf '@@PCT %s\n' "$1"; }
die()  { printf '@@DONE fail %s\n' "$*"; say "FAILED: $*"; exit 1; }
ok()   { printf '@@DONE ok %s\n' "$*"; say "$*"; }
have() { command -v "$1" >/dev/null 2>&1; }

# What is missing, in words: the wizard shows these as they are.
need() { MISSING="${MISSING:+$MISSING; }$1"; }

# Where this copy gets the Python module from: its distribution's package, or its installer again.
pefile_from() {
    case "$WINSTEAM_INSTALL_KIND" in
        pacman) echo "the package python-pefile" ;;
        rpm|deb) echo "the package python3-pefile" ;;
        installer) echo "run the release's install.sh again, which brings it" ;;
        appimage) echo "run the AppImage again, which brings it" ;;
        *) echo "pip install pefile, or your distribution's package of it" ;;
    esac
}

preflight() {
    MISSING=""
    BWRAP_USED=""
    for c in curl tar "$WINSTEAM_PYTHON"; do
        have "$c" || need "the command $c"
    done
    "$WINSTEAM_PYTHON" -c "import pefile" 2>/dev/null \
        || need "the Python module pefile ($(pefile_from))"
    [ -n "$WINSTEAM_STEAM_ROOT" ] \
        || need "a Steam installation (none was found; WINSTEAM_STEAM_ROOT names one)"
    # Flatpak is a dependency only when Steam is a Flatpak.
    if [ "${WINSTEAM_FLATPAK:-0}" = 1 ]; then
        have flatpak || need "the command flatpak"
        flatpak info "$WINSTEAM_FLATPAK_APP" >/dev/null 2>&1 \
            || need "the Steam Flatpak ($WINSTEAM_FLATPAK_APP is not installed)"
    elif winsteam_userns_restricted; then
        # On the host the runtime makes its own container, which takes a bubblewrap AppArmor allows.
        BWRAP_USED=${PRESSURE_VESSEL_BWRAP:-$WINSTEAM_HOST_BWRAP}
        _why="AppArmor on this system refuses user namespaces to the Steam Linux Runtime's own copy"
        [ -n "${PRESSURE_VESSEL_BWRAP:-}" ] || [ -x "$WINSTEAM_HOST_BWRAP" ] \
            || need "the package bubblewrap ($WINSTEAM_HOST_BWRAP is not there, and $_why)"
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
    [ -z "$BWRAP_USED" ] \
        || say "  bubblewrap    : $BWRAP_USED (AppArmor restricts user namespaces here)"
    printf '@@DONE ok preflight passed\n'
    return 0
}

run_setup() {
    say "=== winsteam setup started ==="
    pct 0

    step "Checking dependencies"
    preflight >/dev/null 2>&1 || { preflight; die "missing: $MISSING"; }
    # Before the desktop stage writes WinSteam's entry, which can open them.
    HANDLER_BEFORE_STEAM=$(handler_now steam)
    HANDLER_BEFORE_STEAMLINK=$(handler_now steamlink)
    pct 8

    if [ "$DO_TOOL" = 1 ]; then
    step "Installing the Proton build ($WINSTEAM_REPO)"
    _have=$(cat "$WINSTEAM_TOOL_DIR/version" 2>/dev/null | awk '{print $2}')
    if [ -f "$WINSTEAM_TOOL_DIR/proton" ] && [ "${WINSTEAM_FORCE:-0}" != "1" ] \
       && { [ -z "$TOOL_TAG" ] || [ "$_have" = "$TOOL_TAG" ]; }; then
        say "already installed: $(cat "$WINSTEAM_TOOL_DIR/version" 2>/dev/null)"
        # Nothing was installed, so the updater recorded nothing: write down the build found.
        if ! grep -q '^WINSTEAM_TOOL=' "$WINSTEAM_CONFIG" 2>/dev/null; then
            winsteam_record_tool "$WINSTEAM_TOOL" \
                && say "recorded WINSTEAM_TOOL=$WINSTEAM_TOOL (the config named no build)"
        fi
    else
        # A requested tag that differs from the installed build is a deliberate switch.
        [ -n "$TOOL_TAG" ] && say "installing requested release: $TOOL_TAG"
        "$WINSTEAM_HOME/winsteam-update.sh" update $TOOL_TAG \
            || die "could not install the compat tool"
        # The updater records the release it chose; adopt it so later stages work on that build.
        _new=$(sed -n 's/^WINSTEAM_TOOL=//p' "$WINSTEAM_CONFIG" 2>/dev/null | tail -1)
        if [ -n "$_new" ] && [ -f "$WINSTEAM_COMPAT_DIR/$_new/proton" ]; then
            WINSTEAM_TOOL="$_new"
            WINSTEAM_TOOL_DIR="$WINSTEAM_COMPAT_DIR/$_new"
            export WINSTEAM_TOOL WINSTEAM_TOOL_DIR
        fi
    fi
    fi
    pct 30

    # Patches modify the installed tool tree, so they are applied again after every install.
    if [ "$DO_PATCHES" = 1 ]; then
        step "Applying compatibility patches"
        "$WINSTEAM_HOME/reapply-wineland-patches.sh" "$WINSTEAM_TOOL_DIR" \
            || die "patching failed"
    else
        say "SKIPPED: patches (the client will be destroyed on launch without them)"
    fi
    # WinSteam keeps its own copy of the runtime: the Windows client deletes the shared one.
    step "Installing the Steam Linux Runtime"
    "$WINSTEAM_HOME/winsteam-runtime.sh" ensure >>"$SETUP_LOG" 2>&1 \
        || die "could not install the Steam Linux Runtime. See $SETUP_LOG"
    pct 40

    # Under Flatpak the prefix must be visible in the sandbox, and the default location is not.
    if [ "$DO_PREFIX" = 1 ] && [ "$WINSTEAM_FLATPAK" = 1 ]; then
        mkdir -p "$WINSTEAM_PREFIX_ROOT" 2>/dev/null
        # The sandbox has a private home, so it must read back a token written on the host.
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
        # Usually a Flatpak sandbox that cannot write here; wineboot reports success either way.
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
    # Proton links the appcache to the Linux client copy, and the installer deletes what it finds.
    winsteam_own_appcache
    fi
    pct 55

    if [ "$DO_CLIENT" = 1 ]; then
    step "Installing the Windows Steam client"
    if client_exe >/dev/null; then
        say "the client is already present"
    else
        _ss="$WINSTEAM_CACHE/SteamSetup.exe"
        [ -f "$WINSTEAM_HOME/SteamSetup.exe" ] && cp "$WINSTEAM_HOME/SteamSetup.exe" "$_ss"
        # A cached file that is not a Windows program is fetched again.
        is_windows_program "$_ss" || rm -f "$_ss"
        if [ ! -f "$_ss" ]; then
            say "downloading SteamSetup.exe"
            # WINSTEAM_STEAMSETUP_URL names another place to fetch the installer from.
            _ss_url="${WINSTEAM_STEAMSETUP_URL:-https://cdn.akamai.steamstatic.com/client/installer/SteamSetup.exe}"
            # Downloaded under another name, so a broken transfer is never cached as the installer.
            rm -f "$_ss.part"
            curl -fL --retry 3 -o "$_ss.part" "$_ss_url" \
                || { rm -f "$_ss.part"; die "could not download SteamSetup.exe from $_ss_url"; }
            # A captive network answers with its sign-in page and success, so the file is checked.
            is_windows_program "$_ss.part" || {
                rm -f "$_ss.part"
                die "$_ss_url did not send a Windows program (a network sign-in page, perhaps); nothing was installed"
            }
            mv "$_ss.part" "$_ss" || die "cannot write $_ss"
        fi
        # Run from inside drive_c: the cache is on the host, outside what the sandbox can see.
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
        # The installer removed the appcache; put one back or Proton links it to the Linux one.
        winsteam_own_appcache
        # A failed installer is not kept: a damaged one cannot be told from a good one that failed.
        client_exe >/dev/null || {
            rm -f "$_ss"
            die "Steam did not install (see $SETUP_LOG)"
        }
    fi
    fi
    pct 70

    # Each library gets a drive letter for its parent and an entry in libraryfolders.vdf.
    if [ "$DO_LIBRARY" = 1 ]; then
    step "Mounting the Steam libraries"
    _dos="$WINSTEAM_PREFIX/dosdevices"
    mkdir -p "$_dos" 2>/dev/null
    mkdir -p "$WINSTEAM_STEAM_DIR/steamapps" 2>/dev/null
    _lf="$WINSTEAM_STEAM_DIR/steamapps/libraryfolders.vdf"
    _any=0

    # s: and t: are left out: Proton recreates or removes them on every launch.
    next_letter() {
        for _c in d e f g h i j k l m n o p q r u v w x y; do
            # Free means nothing is there, not even a dangling symlink, which -e alone would miss.
            if [ ! -e "$_dos/$_c:" ] && [ ! -L "$_dos/$_c:" ]; then
                printf '%s' "$_c"; return 0
            fi
        done
        return 1
    }
    # A mounted library keeps its letter, so stored game paths stay valid across runs.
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

        # The file stores the path escaped, so that is the form to search for.
        if grep -qF "$_winpath_esc" "$_lf" 2>/dev/null; then
            say "  already registered as $_winpath"
        elif client_running; then
            # The client rewrites this file on exit, so an edit now is lost.
            say "  WARNING: steam.exe is running; not editing libraryfolders.vdf"
        else
            "$WINSTEAM_PYTHON" "$WINSTEAM_HOME/winsteam_library.py" add "$_winpath" >>"$SETUP_LOG" 2>&1 \
                && say "  registered $_winpath" \
                || say "  WARNING: could not register $_winpath (see $SETUP_LOG)"
        fi
        _n=$(ls "$_lib/steamapps/common" 2>/dev/null | wc -l)
        say "  $_n game directories reachable as $_winpath"
    done
    fi
    pct 74

    # Each migration is opt-in on its own, since it moves data the user already has.
    _mig="$WINSTEAM_HOME/winsteam_migrate.py"
    if [ "$DO_MIG_LAUNCHOPTS" = 1 ]; then
    step "Migrating launch options"
    "$WINSTEAM_PYTHON" "$_mig" launchopts --apply 2>&1 | tee -a "$SETUP_LOG"
    say "note: anything using %command% or a wrapper cannot be represented by"
    say "      Windows Steam and was reported above rather than dropped"
    fi
    pct 76

    if [ "$DO_MIG_SAVES" = 1 ]; then
    step "Migrating saves and compatdata"
    "$WINSTEAM_PYTHON" "$_mig" saves --apply 2>&1 | tee -a "$SETUP_LOG"
    fi
    pct 78

    if [ "$DO_MIG_CONTROLLERS" = 1 ]; then
    step "Migrating controller layouts"
    "$WINSTEAM_PYTHON" "$_mig" controllers --apply 2>&1 | tee -a "$SETUP_LOG"
    fi
    pct 80

    if [ "$DO_MIG_NONSTEAM" = 1 ]; then
    step "Migrating non-Steam games"
    "$WINSTEAM_PYTHON" "$_mig" nonsteam --apply 2>&1 | tee -a "$SETUP_LOG"
    fi
    pct 82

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

    # Without these the prefix renders through wined3d.
    if [ "$DO_GRAPHICS" = 1 ]; then
    step "Installing renderer and layer components"
    if [ -x "$WINSTEAM_HOME/install-prefix-graphics.sh" ]; then
        "$WINSTEAM_HOME/install-prefix-graphics.sh" >>"$SETUP_LOG" 2>&1 \
            || say "WARNING: graphics install reported an error (see $SETUP_LOG)"
    else
        say "WARNING: install-prefix-graphics.sh missing; prefix may use wined3d"
    fi
    if [ -f "$WINSTEAM_HOME/winsteam/renderer/dxwrapper.py" ]; then
        PYTHONPATH="$WINSTEAM_HOME" "$WINSTEAM_PYTHON" -m winsteam.renderer.dxwrapper install \
            >>"$SETUP_LOG" 2>&1 \
            || say "WARNING: dxwrapper install reported an error (see $SETUP_LOG)"
    else
        say "WARNING: the dxwrapper module is missing. dxwrapper is unavailable"
    fi
    if [ -f "$WINSTEAM_HOME/winsteam/vulkan_runtime.py" ]; then
        PYTHONPATH="$WINSTEAM_HOME" "$WINSTEAM_PYTHON" -m winsteam.vulkan_runtime install \
            >>"$SETUP_LOG" 2>&1 \
            || say "WARNING: Vulkan overlay runtime install failed. See $SETUP_LOG"
    else
        say "WARNING: Vulkan overlay runtime helper is missing"
    fi
    # Proton does not carry vkSumi, so it is installed here; a failure is never fatal.
    if [ -f "$WINSTEAM_HOME/winsteam_vksumi.py" ]; then
        _vksumi=$("$WINSTEAM_PYTHON" "$WINSTEAM_HOME/winsteam_vksumi.py" install 2>>"$SETUP_LOG")
        say "  vkSumi colour grading layer: ${_vksumi:-install failed, see $SETUP_LOG}"
    else
        say "WARNING: winsteam_vksumi.py is missing. vkSumi is unavailable"
    fi
    fi
    pct 88

    # Entries are only added here; the default handler and the Linux entries are separate choices.
    if [ "$DO_DESKTOP" = 1 ]; then
        step "Adding desktop entries"
        install_desktop
    else
        say "SKIPPED: desktop entries"
    fi
    pct 90

    # Additive: writes winsteam-* entries and touches nothing existing.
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

    if [ "$DO_REPLACE_ENTRIES" = 1 ]; then
    step "Replacing Linux Steam application entries"
    _bk="$WINSTEAM_STATE/desktop-backup-$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$_bk"
    _n=0 _nw=0 _already=0 _made=0 _kept=0
    # Sub-folders too: Wine puts entries of programs installed in a prefix under wine/Programs/.
    _list="$_bk/.entries"
    find "$_apps" -type f -name '*.desktop' 2>/dev/null > "$_list"
    while IFS= read -r _f; do
        [ -f "$_f" ] || continue
        case "$(basename "$_f")" in winsteam-*) continue ;; esac
        _kind=$(steam_entry_kind "$_f") || continue
        # Named by its path below the folder, so same-named entries in two sub-folders stay apart.
        _rel=${_f#"$_apps"/}
        _id=$(printf '%s' "$_rel" | tr / -)
        # An entry already hidden by an earlier run is left alone and kept out of the new backup.
        if [ "$(entry_key "$_f" Hidden)" = true ] || { keeps_links "$_id" \
             && [ "$(entry_key "$_f" NoDisplay)" = true ]; }; then
            _already=$((_already + 1))
            continue
        fi
        mkdir -p "$_bk/$(dirname "$_rel")" 2>/dev/null
        cp -p "$_f" "$_bk/$_rel" 2>/dev/null
        # Hidden, not deleted: it can be undone. The entry keeping the links only leaves the menu.
        if keeps_links "$_id"; then
            menu_hide_entry "$_f" || continue
            _kept=$((_kept + 1))
        else
            hide_entry "$_f" || continue
        fi
        _n=$((_n + 1))
        [ "$_kind" = wine ] && _nw=$((_nw + 1))
    done < "$_list"
    # System entries are not ours to edit; a same-named file in the user folder overrides them.
    _seen="$_bk/.seen"; : > "$_seen"
    _oifs=$IFS; IFS=:
    for _d in ${XDG_DATA_DIRS:-/usr/local/share:/usr/share}; do
        IFS=$_oifs
        _sys="${_d%/}/applications"
        [ -d "$_sys" ] || continue
        find "$_sys" -type f -name '*.desktop' 2>/dev/null > "$_list"
        while IFS= read -r _f; do
            _rel=${_f#"$_sys"/}
            # The first folder that has a name decides it.
            grep -qxF "$_rel" "$_seen" && continue
            printf '%s\n' "$_rel" >> "$_seen"
            # The user's folder decides for this name already.
            [ -e "$_apps/$_rel" ] && continue
            case "$(basename "$_f")" in winsteam-*) continue ;; esac
            _kind=$(steam_entry_kind "$_f") || continue
            mkdir -p "$(dirname "$_apps/$_rel")" 2>/dev/null
            if keeps_links "$(printf '%s' "$_rel" | tr / -)"; then
                # This entry keeps the links, so it is copied whole and only taken out of the menu.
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

    step "Verifying"
    verify_install || die "verification failed"
    pct 100
    ok "setup complete"
}

# The value of KEY in the [Desktop Entry] group of FILE; action groups have keys of their own.
entry_key() {
    awk -v k="$2" '
        /^\[/ { main = ($0 == "[Desktop Entry]"); next }
        main && index($0, k "=") == 1 { print substr($0, length(k) + 2); exit }
    ' "$1" 2>/dev/null
}

# Prints linux or wine for an entry whose Exec line starts a Steam client; status 1 otherwise.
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

# Adds Hidden=true inside [Desktop Entry]; the end of the file can be an action group.
hide_entry() {
    # Written back into the same file, so that it keeps its mode and owner.
    _he=$(awk '{ print } $0 == "[Desktop Entry]" && !done { print "Hidden=true"; done = 1 }' "$1") \
        && printf '%s\n' "$_he" > "$1"
}

# FILE with NoDisplay=true in [Desktop Entry]: out of the menu, still able to open its links.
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

# Whether the entry with desktop ID $1 keeps the steam:// or steamlink:// links after this run.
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

# Writes the earlier handler down as the default, or the new WinSteam entry would take the links.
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
    # The icon goes in before the entries that reference it, or their readers cache the miss.
    if [ -f "$WINSTEAM_HOME/winsteam_icon.py" ]; then
        "$WINSTEAM_PYTHON" "$WINSTEAM_HOME/winsteam_icon.py" 2>&1 | while IFS= read -r _l; do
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
Exec=$(winsteam_desktop_word "$WINSTEAM_HOME/winsteam-url-handler.sh") %u
$(winsteam_tryexec_line "$WINSTEAM_HOME/winsteam-url-handler.sh")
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
Exec=$(winsteam_desktop_word "$WINSTEAM_PYTHON") $(winsteam_desktop_word "$WINSTEAM_HOME/winsteam_launcher.py")
$(winsteam_tryexec_line "$WINSTEAM_HOME/winsteam_launcher.py")
Icon=winsteam
Terminal=false
StartupNotify=true
StartupWMClass=WinSteam
Categories=Game;
Keywords=steam;proton;wine;windows;overlay;wayland;gaming;
EOF
    have update-desktop-database && update-desktop-database "$_apps" 2>/dev/null
    # No xdg-mime default here: becoming the default handler is asked separately.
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
    # Reported but never fatal: without vkSumi there is one option fewer.
    _vks=$("$WINSTEAM_PYTHON" "$WINSTEAM_HOME/winsteam_vksumi.py" status 2>/dev/null)
    printf '  %-42s %s\n' "vkSumi colour grading layer" "${_vks:-not installed}"
    # Another handler fails verification only when this run was asked to take the links over.
    _h=$(xdg-mime query default x-scheme-handler/steam 2>/dev/null)
    if [ "$_h" = "winsteam-url-handler.desktop" ]; then
        _chk "steam:// handler" OK
    elif [ "$MIME_SET" = 1 ] && [ "$DO_MIME" = 1 ]; then
        _chk "steam:// handler" "${_h:-none} (WinSteam was asked for)"
    else
        printf '  %-42s %s\n' "steam:// handler" "${_h:-none} (not WinSteam, left as it is)"
    fi
    # The sandbox requirement list the wizard checks; it prints the override commands needed.
    if "$WINSTEAM_PYTHON" "$WINSTEAM_HOME/winsteam_perms.py"; then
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
