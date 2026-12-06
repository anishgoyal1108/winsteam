#!/bin/sh
# Copy what packaging/manifest lists into a tree; every install route stages through this file.

set -eu
umask 022

usage() {
    cat >&2 <<'EOF'
usage: stage.sh [--list] [--manifest FILE] [--kind WORD] DESTDIR LIBDIR BINDIR [DATADIR]

  DESTDIR   where the tree is built; empty to install in place
  LIBDIR    the folder the scripts share, such as /usr/lib/winsteam
  BINDIR    the folder for the commands, such as /usr/bin
  DATADIR   the folder for menu entries and icons; the share beside BINDIR by default

  --list           print every path the manifest names in the tree and copy nothing
  --manifest FILE  read FILE in place of the manifest beside this script
  --kind WORD      note in LIBDIR/.winsteam-install which route installed the tree:
                   installer, appimage, pacman, rpm or deb
EOF
    exit 2
}

die() { echo "stage.sh: $*" >&2; exit 1; }

SRC=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
MANIFEST="$SRC/packaging/manifest"
LIST=0
KIND=""
while [ $# -gt 0 ]; do
    case "$1" in
        --list) LIST=1; shift ;;
        --manifest) [ $# -ge 2 ] || usage; MANIFEST=$2; shift 2 ;;
        --kind)
            [ $# -ge 2 ] || usage
            case "$2" in
                installer|appimage|pacman|rpm|deb) KIND=$2 ;;
                *) echo "stage.sh: not an install kind: $2" >&2; exit 2 ;;
            esac
            shift 2 ;;
        --) shift; break ;;
        -?*) usage ;;
        *) break ;;
    esac
done
[ $# -eq 3 ] || [ $# -eq 4 ] || usage
DESTDIR=$1
LIBDIR=$2
BINDIR=$3
_up=$(dirname -- "$BINDIR")
DATADIR=${4:-${_up%/}/share}
for _dir in "$LIBDIR" "$BINDIR" "$DATADIR"; do
    case "$_dir" in
        /*) ;;
        *) echo "stage.sh: not an absolute path: $_dir" >&2; exit 2 ;;
    esac
done
[ -r "$MANIFEST" ] || die "no manifest at $MANIFEST"

APPS="$DATADIR/applications"
ICONS="$DATADIR/icons/hicolor"

# A word a shell reads back as the same text.
sh_quote() {
    printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"
}

# A path as one Exec= argument: quoted, then escaped as a desktop entry string, percent doubled.
desktop_quote() {
    printf '"%s"' "$(printf '%s' "$1" \
        | sed -e 's/["`$\\]/\\&/g' -e 's/\\/\\\\/g' -e 's/%/%%/g')"
}

# The bare name where every session finds it on PATH, the quoted path anywhere else.
exec_word() {
    case "$BINDIR" in
        /usr/bin|/usr/local/bin|/bin) printf '%s' "$1" ;;
        *) desktop_quote "$BINDIR/$1" ;;
    esac
}

put() {
    [ -f "$2" ] || die "the manifest names a file that is not there: ${2#"$SRC"/}"
    mkdir -p "$(dirname -- "$3")"
    rm -f "$3"
    cp "$2" "$3"
    chmod "$1" "$3"
}

# Wrappers, not symlinks: a script reads its folder from $0, which a symlink would misstate.
wrapper() {
    case "$2" in
        *.py)
            # Only the interpreter is taken from winsteam-env.sh: its other exports would read as the user's.
            _run='WINSTEAM_ENV_ONLY=python
. "$WINSTEAM_HOME/winsteam-env.sh"
exec "$WINSTEAM_PYTHON" "$WINSTEAM_HOME/'$2'" "$@"' ;;
        *)  _run='exec sh "$WINSTEAM_HOME/'$2'" "$@"' ;;
    esac
    mkdir -p "$DESTDIR$BINDIR"
    rm -f "$DESTDIR$BINDIR/$1"
    cat > "$DESTDIR$BINDIR/$1" <<EOF
#!/bin/sh
WINSTEAM_HOME=$(sh_quote "$LIBDIR")
export WINSTEAM_HOME
$_run
EOF
    chmod 755 "$DESTDIR$BINDIR/$1"
}

# The file names the per-user setup writes, so a user entry overrides a system one.
desktop_entry() {
    mkdir -p "$DESTDIR$APPS"
    rm -f "$DESTDIR$APPS/$1.desktop"
    case "$1" in
        winsteam-launcher)
            cat > "$DESTDIR$APPS/$1.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=WinSteam
GenericName=Windows Steam Launcher
Comment=Per-game settings and launcher for the Windows Steam client
Exec=$(exec_word winsteam-launcher)
Icon=winsteam
Terminal=false
StartupNotify=true
StartupWMClass=WinSteam
Categories=Game;
Keywords=steam;proton;wine;windows;overlay;wayland;gaming;
EOF
            ;;
        winsteam-url-handler)
            cat > "$DESTDIR$APPS/$1.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=WinSteam URL Handler
GenericName=Steam Link Handler
Comment=Routes steam:// links to the Windows Steam client
Exec=$(exec_word winsteam-url-handler) %u
Icon=winsteam
Terminal=false
NoDisplay=true
StartupNotify=false
Categories=Network;
EOF
            # A package's entry offers itself for no link: setup's entry does, once the user had the say.
            case "$KIND" in
                installer|appimage)
                    printf '%s\n' 'MimeType=x-scheme-handler/steam;x-scheme-handler/steamlink;' \
                        >> "$DESTDIR$APPS/$1.desktop" ;;
            esac
            ;;
        *) die "the manifest names a menu entry this script cannot write: $1" ;;
    esac
}

# The icon is the mark without the wordmark, which is unreadable at panel sizes.
icon_path() {
    case "$1" in
        scalable) printf '%s' "$ICONS/scalable/apps/winsteam.svg" ;;
        *[!0-9]*|'') die "the manifest names an icon size that is no number: $1" ;;
        *) printf '%s' "$ICONS/${1}x$1/apps/winsteam.png" ;;
    esac
}

SKIPPED=""
while read -r kind first second rest || [ -n "${kind:-}" ]; do
    case "$kind" in
        ''|\#*) continue ;;
        module|data)
            path="$LIBDIR/$first"
            mode=755
            [ "$kind" = data ] && mode=${second:-644}
            case "$mode" in
                644|755) ;;
                *) die "the manifest names a mode that is not 644 or 755: $first $mode" ;;
            esac ;;
        command) path="$BINDIR/$first" ;;
        desktop) path="$APPS/$first.desktop" ;;
        icon) path=$(icon_path "$first") || exit 1 ;;
        *)
            # A list for removal may come from a newer release; staging must know every line.
            [ "$LIST" = 1 ] && continue
            die "the manifest has a line this script cannot read: $kind $first" ;;
    esac
    if [ "$LIST" = 1 ]; then
        printf '%s\n' "$DESTDIR$path"
        continue
    fi
    case "$kind" in
        module|data) put "$mode" "$SRC/$first" "$DESTDIR$path" ;;
        command) wrapper "$first" "$second" ;;
        desktop) desktop_entry "$first" ;;
        icon)
            if [ "$first" = scalable ]; then
                put 644 "$SRC/$second" "$DESTDIR$path"
            elif command -v rsvg-convert >/dev/null 2>&1; then
                [ -f "$SRC/$second" ] || die "the manifest names a file that is not there: $second"
                mkdir -p "$(dirname -- "$DESTDIR$path")"
                rm -f "$DESTDIR$path"
                rsvg-convert -w "$first" -h "$first" -o "$DESTDIR$path" "$SRC/$second"
            else
                SKIPPED="$SKIPPED $first"
            fi ;;
    esac
done < "$MANIFEST"

# The updater reads this word to know how this copy is replaced by a newer one.
if [ -n "$KIND" ]; then
    if [ "$LIST" = 1 ]; then
        printf '%s\n' "$DESTDIR$LIBDIR/.winsteam-install"
    else
        mkdir -p "$DESTDIR$LIBDIR"
        rm -f "$DESTDIR$LIBDIR/.winsteam-install"
        printf '%s\n' "$KIND" > "$DESTDIR$LIBDIR/.winsteam-install"
    fi
fi

if [ -n "$SKIPPED" ]; then
    echo "stage.sh: no rsvg-convert, so the icon is installed as SVG only (sizes left out:$SKIPPED)" >&2
fi
