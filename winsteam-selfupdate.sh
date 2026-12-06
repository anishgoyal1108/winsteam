#!/bin/sh
# Checks for and installs a new release of WinSteam itself, not the Proton build it drives.
set -u

WINSTEAM_HOME_GUESS=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
. "$WINSTEAM_HOME_GUESS/winsteam-env.sh"

# Where releases are published; the repository and hosts get their defaults in winsteam-env.sh.
RELEASES_URL="$WINSTEAM_GITHUB/$WINSTEAM_SELF_REPO/releases"
VERSION_FILE="$WINSTEAM_HOME/VERSION"

# True when these files are a git working copy (a worktree's .git is a file).
git_checkout() {
    [ -e "$WINSTEAM_HOME/.git" ]
}

die() { echo "ERROR: $*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

# The download and what it unpacks to. Whatever ends the script takes it away.
TMP=
cleanup() { [ -n "$TMP" ] && rm -rf "$TMP"; return 0; }
trap cleanup EXIT
# A signal ends the script through its EXIT trap, so the temporary files go.
exit_on_signals() {
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM
}
exit_on_signals

installed_version() {
    [ -r "$VERSION_FILE" ] && head -1 "$VERSION_FILE" | tr -d ' \n' || printf '0.0.0'
}

# Highest of two dot-separated versions, for deciding what is newer.
version_gt() {
    [ "$1" = "$2" ] && return 1
    _hi=$(printf '%s\n%s\n' "$1" "$2" | sort -V | tail -1)
    [ "$_hi" = "$1" ]
}

# What the feed says about the newest release; empty when it was not read.
FEED=
read_feed() {
    # No repository configured means no feed to ask.
    [ -n "$WINSTEAM_SELF_REPO" ] || return 1
    have curl || return 1
    curl -fsSL -m 25 "$WINSTEAM_GITHUB_API/repos/$WINSTEAM_SELF_REPO/releases/latest" 2>/dev/null
}

latest_release() {
    printf '%s\n' "$FEED" | sed -n 's/.*"tag_name"[^"]*"\([^"]*\)".*/\1/p' | head -1
}

# The release's file whose name ends as asked, from the addresses the feed lists; nothing when none does.
release_file() {
    printf '%s\n' "$FEED" | tr ',{}[]' '\n\n\n\n\n' \
        | sed -n 's/^[[:space:]]*"browser_download_url"[[:space:]]*:[[:space:]]*"[^"]*\/\([A-Za-z0-9._+~-]*\)"[[:space:]]*$/\1/p' \
        | while IFS= read -r _name; do
              case "$_name" in
                  *"$1") printf '%s\n' "$_name"; break ;;
              esac
          done
}

# Says how a copy that is not replaced from here gets the release; fails for one that is.
elsewhere() {
    if git_checkout; then
        echo "This copy is a git checkout, so it is updated with git and not from here:"
        echo "  git -C \"$WINSTEAM_HOME\" pull"
        return 0
    fi
    case "$WINSTEAM_INSTALL_KIND" in
        installer|appimage) return 1 ;;
        pacman) _with=pacman; _end=.pkg.tar.zst; _run="sudo pacman -U" ;;
        rpm) _with=dnf; _end=.rpm; _run="sudo dnf install" ;;
        deb) _with=apt; _end=.deb; _run="sudo apt install" ;;
        *)
            echo "This copy has no record of how it was installed, so it is not replaced from here."
            echo "Download winsteam-${1#v}.tar.gz from:"
            echo "  $RELEASES_URL/tag/$1"
            echo "unpack it and run its install.sh."
            return 0 ;;
    esac
    _file=$(release_file "$_end")
    echo "This copy was installed as a package, so it is updated with $_with and not from here."
    echo "Download ${_file:-the $_end file} from:"
    echo "  $RELEASES_URL/tag/$1"
    echo "and install it:"
    echo "  $_run ./${_file:-winsteam*$_end}"
}

cmd_check() {
    _cur=$(installed_version)
    FEED=$(read_feed || true)
    _new=$(latest_release)
    # Unknown is not up to date: exit 0 would show as up to date in the settings window.
    if [ -z "$_new" ]; then
        echo "WinSteam $_cur is installed."
        echo "Could not reach the release feed at $RELEASES_URL"
        return 12
    fi
    if version_gt "${_new#v}" "$_cur"; then
        echo "Installed: $_cur"
        echo "Available: $_new"
        # A copy that install refuses has a code of its own, so callers do not offer the install.
        if _advice=$(elsewhere "$_new"); then
            echo
            printf '%s\n' "$_advice"
            return 11
        fi
        return 10
    fi
    echo "WinSteam $_cur is up to date."
    return 0
}

# The replacement went wrong: take what it left away, put the copy kept before it back and stop.
put_back() {
    exit_on_signals
    # An installer stopped between the two renames of its Python left the old one beside its place.
    [ -e "$WINSTEAM_HOME/python" ] || mv "$WINSTEAM_HOME/python.old" "$WINSTEAM_HOME/python" 2>/dev/null
    for _e in "${WINSTEAM_HOME:?}"/* "${WINSTEAM_HOME:?}"/.[!.]*; do
        case "$_e" in
            "$WINSTEAM_HOME/venv"|"$WINSTEAM_HOME/python") ;;
            *) rm -rf "$_e" ;;
        esac
    done
    if cp -a "$_bk/lib"/. "$WINSTEAM_HOME"/ && (cd / && tar -xf "$_bk/outside.tar"); then
        die "$1; the files as they were are back in place (a copy stays in $_bk)"
    fi
    die "$1, and putting the files back failed too: $WINSTEAM_HOME may be incomplete. $_undo"
}

# The copy of the current files could not be made: nothing was replaced yet.
not_kept() {
    rm -rf "$_bk"
    die "could not keep a copy of the current files in $WINSTEAM_STATE; nothing was changed"
}

cmd_install() {
    have curl || die "curl is required"
    have tar || die "tar is required"
    FEED=$(read_feed || true)
    _new=$(latest_release)
    [ -n "$_new" ] || die "could not reach the release feed at $RELEASES_URL"

    # Forward only: the newest release can be older than a copy made from the development branch.
    _cur=$(installed_version)
    if [ "${WINSTEAM_FORCE:-0}" != 1 ] && ! version_gt "${_new#v}" "$_cur"; then
        echo "WinSteam $_cur is installed and the newest release is $_new: nothing to install."
        return 0
    fi

    if _advice=$(elsewhere "$_new"); then
        printf '%s\n' "$_advice"
        exit 3
    fi
    have sha256sum || die "sha256sum is required to verify the download"

    # Both routes keep a copy in PREFIX/lib/winsteam and are run again with that PREFIX.
    case "$WINSTEAM_HOME" in
        /*/lib/winsteam) _prefix=${WINSTEAM_HOME%/lib/winsteam} ;;
        *) die "$WINSTEAM_HOME is not a folder the installer made (PREFIX/lib/winsteam); nothing was changed" ;;
    esac
    # The commands name this folder as the install spelled it, through a link or not: that spelling is kept.
    _named=$(sed -n "2s/^WINSTEAM_HOME='\(.*\)'\$/\1/p" "$_prefix/bin/winsteam" 2>/dev/null \
        | sed "s/'\\\\''/'/g")
    case "$_named" in
        /*/lib/winsteam)
            if [ "$(CDPATH= cd -- "$_named" 2>/dev/null && pwd -P)" = "$(CDPATH= cd -- "$WINSTEAM_HOME" && pwd -P)" ]; then
                _prefix=${_named%/lib/winsteam}
            fi ;;
    esac

    TMP="$WINSTEAM_CACHE/selfupdate"
    rm -rf "$TMP"; mkdir -p "$TMP" || die "cannot create $TMP"
    # An AppImage copy gets the release's image, which brings its own Python; any other the archive.
    if [ "$WINSTEAM_INSTALL_KIND" = appimage ]; then
        _file=$(release_file .AppImage)
        [ -n "$_file" ] || die "the release $_new lists no .AppImage file; nothing was changed"
    else
        _file="winsteam-${_new#v}.tar.gz"
    fi
    _from="$RELEASES_URL/download/$_new"
    echo "downloading $_from/$_file"
    if ! curl -fL -m 300 -o "$TMP/$_file" "$_from/$_file"; then
        # An image is large for a slow line; fetched by any other means and run, it does the same update.
        [ "$WINSTEAM_INSTALL_KIND" != appimage ] \
            || echo "The image can be downloaded another way and run, which updates this copy: $_from/$_file" >&2
        die "download failed; nothing was changed"
    fi
    curl -fsSL -m 60 -o "$TMP/SHA256SUMS" "$_from/SHA256SUMS" \
        || die "could not download the release's SHA256SUMS; nothing was changed"
    _want=$(awk -v file="$_file" '{ name = $2; sub(/^\*/, "", name) }
        name == file { print tolower($1); exit }' "$TMP/SHA256SUMS")
    [ -n "$_want" ] || die "the release's SHA256SUMS does not list $_file; nothing was changed"
    _got=$(sha256sum < "$TMP/$_file" | cut -d' ' -f1)
    [ "$_want" = "$_got" ] \
        || die "$_file does not have the checksum SHA256SUMS gives for it; nothing was changed"
    set -- --prefix "$_prefix"
    if [ "$WINSTEAM_INSTALL_KIND" = appimage ]; then
        # The image unpacks itself into a folder beside it, so an update mounts nothing.
        chmod 755 "$TMP/$_file" && (cd "$TMP" && "./$_file" --appimage-extract >/dev/null 2>&1) \
            || die "could not unpack the release; nothing was changed"
        _src=$TMP/squashfs-root/release
        [ -x "$TMP/squashfs-root/python/bin/python3" ] \
            || die "release does not look like WinSteam; nothing was changed"
        set -- "$@" --python "$TMP/squashfs-root/python"
    else
        mkdir "$TMP/x" || die "cannot create $TMP/x"
        tar -xzf "$TMP/$_file" -C "$TMP/x" \
            || die "could not unpack the release; nothing was changed"
        # The release unpacks into a single directory named for it.
        _src=$TMP/x
        for _d in "$TMP"/x/*/; do
            [ -f "$_d/winsteam_launcher.py" ] && { _src=${_d%/}; break; }
        done
    fi
    for _need in winsteam_launcher.py install.sh packaging/stage.sh packaging/manifest; do
        [ -f "$_src/$_need" ] || die "release does not look like WinSteam; nothing was changed"
    done

    # The previous tree is kept for rollback; nothing is replaced unless that copy is complete.
    _bk="$WINSTEAM_STATE/winsteam-previous-$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$_bk/lib" || die "cannot create $_bk"
    # A Python of the copy's own stays: the installer keeps one that works or swaps in a whole one.
    for _e in "$WINSTEAM_HOME"/* "$WINSTEAM_HOME"/.[!.]*; do
        [ -e "$_e" ] || [ -L "$_e" ] || continue
        case "$_e" in "$WINSTEAM_HOME/venv"|"$WINSTEAM_HOME/python") continue ;; esac
        cp -a "$_e" "$_bk/lib/" || not_kept
    done
    # The commands, menu entries and icons the installed copy's own list names are kept too.
    case "${XDG_DATA_HOME:-}" in
        /*) _data=${XDG_DATA_HOME%/} ;;
        *) _data="$HOME/.local/share" ;;
    esac
    sh "$_src/packaging/stage.sh" --list --manifest "$WINSTEAM_HOME/packaging/manifest" \
        "" "$WINSTEAM_HOME" "$_prefix/bin" "$_data" > "$TMP/listed" || not_kept
    while IFS= read -r _path; do
        case "$_path" in "$WINSTEAM_HOME"/*) continue ;; esac
        [ -f "$_path" ] && printf '%s\n' "${_path#/}"
    done < "$TMP/listed" > "$TMP/outside"
    (cd / && tar -cf "$_bk/outside.tar" -T "$TMP/outside") || not_kept
    _undo="The files as they were are in $_bk; put them back with:
  cp -a \"$_bk/lib\"/. \"$WINSTEAM_HOME\"/ && tar -xf \"$_bk/outside.tar\" -C /"
    # From here a failure or a caught signal puts the kept copy back.
    trap 'put_back "the update was interrupted"' HUP INT TERM

    # The release's own installer replaces the files; this script goes on from its old copy.
    if ! sh "$_src/install.sh" "$@" > "$TMP/install.log" 2>&1; then
        cat "$TMP/install.log" >&2
        put_back "the installer of $_new failed"
    fi
    exit_on_signals
    echo "updated to $_new"
    echo "previous version kept at $_bk"
}

usage() {
    cat <<'EOF'
usage: winsteam-selfupdate.sh check       look for a newer WinSteam release
       winsteam-selfupdate.sh install     download, verify and install the newest release
       winsteam-selfupdate.sh version     print the installed version
       winsteam-selfupdate.sh releases    print the address of the releases page
check exits 0 when up to date, 10 when install can put a newer release in here,
11 when a newer release comes another way (a package or git),
12 when the feed was not read.
EOF
}

case "${1:-check}" in
    check)   cmd_check ;;
    install) cmd_install ;;
    version) installed_version; echo ;;
    releases) echo "$RELEASES_URL" ;;
    *) usage; exit 2 ;;
esac
