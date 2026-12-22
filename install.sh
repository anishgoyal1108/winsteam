#!/bin/sh
# Install WinSteam for the user who runs this, without root; run it from an unpacked release.

set -eu
umask 022

# What a private Python environment gets when the system Python lacks a module.
PINS="PyQt6==6.12.1 PyQt6-Qt6==6.12.1 PyQt6-sip==13.13.1 pefile==2024.8.26"
NEEDS="PyQt6.QtWidgets, PyQt6.QtSvg, pefile"

usage() {
    cat <<'EOF'
usage: sh install.sh [--prefix DIR] [--python DIR] [--uninstall]

Installs WinSteam for you alone; root is not needed and is refused.

  --prefix DIR   install under DIR in place of ~/.local:
                 DIR/lib/winsteam holds the program, DIR/bin the commands
  --python DIR   copy the Python in DIR into the install and run WinSteam with
                 it; the AppImage installs this way, and a newer AppImage
                 updates such a copy
  --uninstall    remove what this script installed under the same prefix

Menu entries and the icon always go to your own data folder
($XDG_DATA_HOME, or ~/.local/share). Without --python the system's python3 is
used when it has PyQt6 with QtSvg and pefile; otherwise they are downloaded
into DIR/lib/winsteam/venv. Your settings, the Wine prefix and your Steam
library are never touched, by --uninstall neither.
EOF
}

say() { printf '%s\n' "$*"; }
die() { printf 'install.sh: %s\n' "$*" >&2; exit 1; }

PREFIX=""
GIVEN=""
UNINSTALL=0
while [ $# -gt 0 ]; do
    case "$1" in
        --prefix) [ $# -ge 2 ] || { usage >&2; exit 2; }; PREFIX=$2; shift 2 ;;
        --prefix=*) PREFIX=${1#--prefix=}; shift ;;
        --python) [ $# -ge 2 ] || { usage >&2; exit 2; }; GIVEN=$2; shift 2 ;;
        --python=*) GIVEN=${1#--python=}; shift ;;
        --uninstall) UNINSTALL=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; exit 2 ;;
    esac
done

[ "$(id -u)" != 0 ] \
    || die "run this as the user who will play, not as root: it installs into that user's home"
[ -n "${HOME:-}" ] || die "HOME is not set"

SRC=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
STAGE="$SRC/packaging/stage.sh"
if [ ! -f "$STAGE" ] || [ ! -f "$SRC/packaging/manifest" ]; then
    die "packaging/stage.sh and packaging/manifest are not beside this script; run it from an unpacked release"
fi

PREFIX=${PREFIX:-$HOME/.local}
case "$PREFIX" in
    /*) ;;
    *) PREFIX="$(pwd -P)/$PREFIX" ;;
esac
PREFIX=${PREFIX%/}
LIBDIR="$PREFIX/lib/winsteam"
BINDIR="$PREFIX/bin"
VENV="$LIBDIR/venv"
OWN="$LIBDIR/python"
# A relative XDG_DATA_HOME is invalid and ignored, as the desktop does.
case "${XDG_DATA_HOME:-}" in
    /*) DATADIR=${XDG_DATA_HOME%/} ;;
    *) DATADIR="$HOME/.local/share" ;;
esac
APPS="$DATADIR/applications"

SCRATCH=""
trap '[ -z "$SCRATCH" ] || rm -rf "$SCRATCH"' EXIT

exec_line() { sed -n 's/^Exec=//p' "$1" 2>/dev/null | sed -n 1p; }

# Remove what a manifest lists, but a command or menu entry only when it is this install's.
remove_listed() {
    SCRATCH=$(mktemp -d)
    grep -E '^(command|desktop) ' "$1" > "$SCRATCH/manifest" || :
    sh "$STAGE" --manifest "$SCRATCH/manifest" "$SCRATCH/tree" "$LIBDIR" "$BINDIR" "$DATADIR" \
        2>/dev/null || :
    sh "$STAGE" --list --manifest "$1" "" "$LIBDIR" "$BINDIR" "$DATADIR" > "$SCRATCH/list"
    while IFS= read -r _path; do
        [ -e "$_path" ] || [ -L "$_path" ] || continue
        case "$_path" in
            "$BINDIR"/*)
                # A wrapper of this install names this folder on its second line.
                if [ "$(sed -n 2p "$_path" 2>/dev/null)" != "$(sed -n 2p "$SCRATCH/tree$_path")" ]; then
                    say "left: $_path (not a command of this install)"
                    continue
                fi ;;
            "$APPS"/*)
                # The setup step rewrites the entries to run the scripts in the folder itself.
                if [ "$(exec_line "$_path")" != "$(exec_line "$SCRATCH/tree$_path")" ] \
                   && ! grep -qF "$LIBDIR/" "$_path" 2>/dev/null; then
                    say "left: $_path (an entry of another install)"
                    continue
                fi ;;
        esac
        rm -f "$_path"
    done < "$SCRATCH/list"
    rm -rf "$SCRATCH"
    SCRATCH=""
    # What Python compiled beside the modules goes with them; a private environment is not searched.
    for _entry in "$LIBDIR"/*; do
        [ -d "$_entry" ] && [ "$_entry" != "$VENV" ] && [ "$_entry" != "$OWN" ] || continue
        find "$_entry" -depth -type d -name __pycache__ -exec rm -rf {} \;
    done
}

# Folders this script made are removed once empty; anything else in them keeps them.
remove_empty() {
    [ -d "$1" ] || return 0
    find "$1" -depth -type d -exec rmdir {} \; 2>/dev/null || :
}

refresh_menu() {
    if command -v update-desktop-database >/dev/null 2>&1 && [ -d "$APPS" ]; then
        update-desktop-database "$APPS" 2>/dev/null || :
    fi
}

# A running KDE desktop looks into an icon folder made after it started only once it hears this signal.
refresh_icons() {
    _bus=${DBUS_SESSION_BUS_ADDRESS:-}
    if [ -z "$_bus" ] && [ -S "${XDG_RUNTIME_DIR:-}/bus" ]; then
        _bus="unix:path=${XDG_RUNTIME_DIR:-}/bus"
    fi
    [ -n "$_bus" ] || return 0
    DBUS_SESSION_BUS_ADDRESS=$_bus dbus-send --session --type=signal \
        /KIconLoader org.kde.KIconLoader.iconChanged int32:0 >/dev/null 2>&1 || :
}

# GTK looks for icons in this cache, not in the folder, unless the folder is newer by a whole second.
outdate_icon_cache() {
    _theme="$DATADIR/icons/hicolor"
    [ -e "$_theme/icon-theme.cache" ] || return 0
    touch -t 200001010000 "$_theme/icon-theme.cache" 2>/dev/null || :
    # A program that runs looks again once the folder has changed.
    touch "$_theme" 2>/dev/null || :
}

# The desktop entry that opens SCHEME:// links now; nothing where xdg-mime is missing or names none.
handler_now() {
    xdg-mime query default "x-scheme-handler/$1" 2>/dev/null || :
}

# An install changes no handler: the entry that opened the links before is written down as the default.
keep_handler() {
    [ "$(handler_now "$1")" = winsteam-url-handler.desktop ] || return 0
    case "$2" in
        winsteam-url-handler.desktop) ;;
        "") say "$1:// links had no handler, so WinSteam opens them now." ;;
        *)
            # xdg-mime writes no default while the folder for it is missing, and reports no error.
            mkdir -p "${XDG_CONFIG_HOME:-$HOME/.config}" 2>/dev/null || :
            if xdg-mime default "$2" "x-scheme-handler/$1" 2>/dev/null \
               && [ "$(handler_now "$1")" = "$2" ]; then
                say "$1:// links stay with $2 (written down as your default; WinSteam's setup asks whether it should open them)."
            else
                say "WARNING: $1:// links: $2 could not be written down as the default, so WinSteam opens them now."
            fi ;;
    esac
}

# With no entry left the caches of the menu say nothing and go; with one left they are made again.
forget_menu() {
    if [ -n "$(find "$APPS" -name '*.desktop' 2>/dev/null | sed -n 1p)" ]; then
        refresh_menu
    else
        rm -f "$APPS/mimeinfo.cache" "$APPS/intent.cache"
    fi
}

if [ "$UNINSTALL" = 1 ]; then
    _manifest="$LIBDIR/packaging/manifest"
    [ -r "$_manifest" ] || _manifest="$SRC/packaging/manifest"
    remove_listed "$_manifest"
    rm -f "$LIBDIR/.winsteam-install"
    rm -rf "$VENV" "$OWN" "$OWN.new" "$OWN.old"
    remove_empty "$LIBDIR"
    for _size in "$DATADIR"/icons/hicolor/*/apps; do
        rmdir "$_size" "${_size%/apps}" 2>/dev/null || :
    done
    if [ "$PREFIX" != "$HOME/.local" ]; then
        rmdir "$BINDIR" "$PREFIX/lib" "$PREFIX" 2>/dev/null || :
    fi
    forget_menu
    if [ -d "$LIBDIR" ]; then
        say "WinSteam is removed, but $LIBDIR holds files this script did not install:"
        find "$LIBDIR" ! -type d | sed -n '1,10s/^/  /p'
    else
        say "WinSteam is removed from $PREFIX."
    fi
    say "Your settings, the Wine prefix, game shortcuts and your Steam library were not touched."
    exit 0
fi

imports_all() { "$1" -c "import $NEEDS" >/dev/null 2>&1; }

# The scripts take venv/ before python/ before the system's, so one that does not work must not stay.
drop() {
    [ -e "$2" ] || return 0
    say "Removing $1: $2"
    rm -rf "$2"
}

# The same builds of Python and the modules, by the list the image's build left in the folder.
same_pins() {
    [ -r "$1/pins" ] && [ -r "$2/pins" ] && [ "$(cat "$1/pins")" = "$(cat "$2/pins")" ]
}

if [ -n "$GIVEN" ]; then
    KIND=appimage
    [ -x "$GIVEN/bin/python3" ] || die "there is no Python at $GIVEN/bin/python3; nothing was changed"
    if [ -x "$OWN/bin/python3" ] && same_pins "$GIVEN" "$OWN" && imports_all "$OWN/bin/python3"; then
        PYTHON_NOTE="the Python kept in $OWN"
    else
        _said=$("$GIVEN/bin/python3" -c "import $NEEDS" 2>&1) \
            || die "the Python in $GIVEN does not import $NEEDS ($(printf '%s\n' "$_said" | sed -n '$p')); nothing was changed"
        say "Copying the Python of this release to $OWN ..."
        rm -rf "$OWN.new"
        mkdir -p "$LIBDIR"
        if ! cp -RP "$GIVEN" "$OWN.new" || ! imports_all "$OWN.new/bin/python3"; then
            rm -rf "$OWN.new"
            remove_empty "$LIBDIR"
            die "could not copy the Python of this release to $OWN; nothing was changed"
        fi
        # The one in use is moved aside and removed only once the new one is in its place.
        rm -rf "$OWN.old"
        [ ! -e "$OWN" ] || mv "$OWN" "$OWN.old"
        mv "$OWN.new" "$OWN"
        rm -rf "$OWN.old"
        PYTHON_NOTE="its own Python in $OWN"
    fi
    drop "the Python environment an earlier install made" "$VENV"
else
    KIND=installer
    command -v python3 >/dev/null 2>&1 || die "python3 was not found; WinSteam needs Python 3.10 or newer"
    _version=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null) || _version=""
    case "$_version" in
        [0-9]*.[0-9]*) ;;
        *) die "python3 does not run; WinSteam needs Python 3.10 or newer" ;;
    esac
    if [ "${_version%%.*}" -lt 3 ] || { [ "${_version%%.*}" -eq 3 ] && [ "${_version#*.}" -lt 10 ]; }; then
        die "WinSteam needs Python 3.10 or newer; python3 here is Python $_version"
    fi

    if [ -x "$VENV/bin/python3" ] && imports_all "$VENV/bin/python3"; then
        PYTHON_NOTE="the Python environment kept in $VENV"
    elif [ -x "$OWN/bin/python3" ] && imports_all "$OWN/bin/python3"; then
        drop "a Python environment that no longer works" "$VENV"
        PYTHON_NOTE="the Python kept in $OWN"
    elif imports_all python3; then
        drop "a Python environment that no longer works" "$VENV"
        drop "a Python that no longer works" "$OWN"
        PYTHON_NOTE="the system's python3 ($_version)"
    else
        say "The system's python3 lacks one of: $NEEDS."
        say "Making a Python environment in $VENV ..."
        rm -rf "$VENV"
        if ! python3 -m venv "$VENV"; then
            rm -rf "$VENV"
            remove_empty "$LIBDIR"
            die "python3 -m venv failed. Install your distribution's venv package (python3-venv on Debian and Ubuntu) or the modules themselves (python3-pyqt6 with its QtSvg part, and python3-pefile), then run this again."
        fi
        # shellcheck disable=SC2086
        if ! "$VENV/bin/python3" -m pip install --disable-pip-version-check --no-input $PINS; then
            rm -rf "$VENV"
            remove_empty "$LIBDIR"
            die "could not install $PINS into $VENV; downloading them needs a network connection to the Python package index."
        fi
        # The download worked, so an import that fails now has another cause, which its last line names.
        if ! _said=$("$VENV/bin/python3" -c "import $NEEDS" 2>&1); then
            rm -rf "$VENV"
            remove_empty "$LIBDIR"
            die "the modules were downloaded, but the Python environment does not import $NEEDS ($(printf '%s\n' "$_said" | sed -n '$p')). Where that names a library of the system (Qt needs libxkbcommon, libGL and others), install it with your distribution's package tool and run this again; nothing was changed."
        fi
        drop "a Python that no longer works" "$OWN"
        PYTHON_NOTE="a Python environment of its own in $VENV"
    fi
fi

# Asked while nothing of this install is in the menu yet, or its own entry would be the answer.
BEFORE_STEAM=$(handler_now steam)
BEFORE_STEAMLINK=$(handler_now steamlink)

# A module the new version dropped must not stay behind from the old one.
if [ -r "$LIBDIR/packaging/manifest" ]; then
    remove_listed "$LIBDIR/packaging/manifest"
fi
sh "$STAGE" --kind "$KIND" "" "$LIBDIR" "$BINDIR" "$DATADIR"
refresh_menu
outdate_icon_cache
refresh_icons
keep_handler steam "$BEFORE_STEAM"
keep_handler steamlink "$BEFORE_STEAMLINK"

say "WinSteam $(cat "$LIBDIR/VERSION" 2>/dev/null) is installed in $LIBDIR"
say "  commands: $BINDIR"
say "  Python:   $PYTHON_NOTE"
say "Open WinSteam from the application menu, or run: $BINDIR/winsteam"
case ":${PATH:-}:" in
    *":$BINDIR:"*) ;;
    *) say "$BINDIR is not on your PATH; the menu entry works without it." ;;
esac
# An image is gone from where it was mounted once it has run, so its own option is named.
if [ -n "$GIVEN" ]; then
    _remove="run the AppImage with --uninstall"
else
    _remove="sh $SRC/install.sh --uninstall"
fi
if [ "$PREFIX" = "$HOME/.local" ]; then
    say "To remove it: $_remove"
else
    say "To remove it: $_remove --prefix $PREFIX"
fi
