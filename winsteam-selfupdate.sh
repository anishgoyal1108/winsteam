#!/bin/sh
# winsteam-selfupdate.sh: check for and install a new release of WinSteam
# itself (these scripts), as opposed to the Proton build they drive.
#
#   winsteam-selfupdate.sh check     exit 0 up to date, 10 a newer release
#                                    `install` puts in here, 11 a newer
#                                    release this copy takes from pacman or
#                                    git instead, 12 the feed was not read
#   winsteam-selfupdate.sh install   download and unpack the newest release
#   winsteam-selfupdate.sh version   print the installed version
#   winsteam-selfupdate.sh releases  print the releases page URL
#
# Updates come from published releases rather than a branch, so a user is never
# tracking half-finished work and a local edit does not become a merge conflict.
#
# An installation owned by a package manager is never overwritten here. Files
# under /usr belong to pacman, and replacing them behind its back leaves the
# package database describing files that no longer exist. In that case this
# reports what is available and points at the releases page instead.
#
# Neither is a git checkout: unpacking a release over one would leave a tree
# git no longer describes, and the working copy's history is not this
# script's to touch. A checkout is updated with git.
#
# `install` only ever moves forward: the newest release is installed when it
# is newer than what is here. WINSTEAM_FORCE=1 installs it regardless (to
# repair a damaged copy of the same version).
set -u

WINSTEAM_HOME_GUESS=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
. "$WINSTEAM_HOME_GUESS/winsteam-env.sh"

# Where releases are published. Overridable so a fork can point elsewhere:
# WINSTEAM_SELF_REPO names the repository, and WINSTEAM_GITHUB_API and
# WINSTEAM_GITHUB say where the release feed and the tag archive are fetched
# from. All three get their defaults in winsteam-env.sh.
RELEASES_URL="$WINSTEAM_GITHUB/$WINSTEAM_SELF_REPO/releases"
VERSION_FILE="$WINSTEAM_HOME/VERSION"

# True when these files came from a package rather than a checkout.
package_managed() {
    case "$WINSTEAM_HOME" in
        /usr/*|/opt/*) return 0 ;;
    esac
    have pacman && pacman -Qo "$WINSTEAM_HOME/winsteam_launcher.py" >/dev/null 2>&1
}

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

latest_release() {
    # No repository configured means no feed to ask: report nothing rather
    # than guessing at a URL that does not exist.
    [ -n "$WINSTEAM_SELF_REPO" ] || return 1
    have curl || return 1
    curl -fsSL -m 25 "$WINSTEAM_GITHUB_API/repos/$WINSTEAM_SELF_REPO/releases/latest" \
        2>/dev/null | sed -n 's/.*"tag_name"[^"]*"\([^"]*\)".*/\1/p' | head -1
}

cmd_check() {
    _cur=$(installed_version)
    _new=$(latest_release || true)
    # Not "up to date": nothing is known about what is published, and exit 0
    # would put this under "Up to date" in the settings window.
    if [ -z "$_new" ]; then
        echo "WinSteam $_cur is installed."
        echo "Could not reach the release feed at $RELEASES_URL"
        return 12
    fi
    if version_gt "${_new#v}" "$_cur"; then
        echo "Installed: $_cur"
        echo "Available: $_new"
        # A copy `install` refuses has its own code, so that whoever asks
        # does not offer an install that can only end in that refusal.
        if package_managed; then
            echo
            echo "This copy was installed as a package, so update it with pacman"
            echo "rather than from here. Download the package from:"
            echo "  $RELEASES_URL"
            return 11
        elif git_checkout; then
            echo
            echo "This copy is a git checkout, so update it with git rather than"
            echo "from here:"
            echo "  git -C \"$WINSTEAM_HOME\" pull"
            return 11
        fi
        return 10
    fi
    echo "WinSteam $_cur is up to date."
    return 0
}

# The top-level files of the installed release, one per line; see cmd_install.
RELEASE_FILES=.winsteam-release-files

# The replacement went wrong: put the copy kept before it back and stop.
# cp, as the hand-written command does; the tree it writes into is the one
# the failure left. The kept copy stays where it was.
put_back() {
    exit_on_signals
    if cp -a "$_bk"/. "$WINSTEAM_HOME"/; then
        die "$1; the files as they were are back in place (a copy stays in $_bk)"
    fi
    die "$1, and putting the files back failed too: $WINSTEAM_HOME may be incomplete. $_undo"
}

cmd_install() {
    _new=$(latest_release || true)
    [ -n "$_new" ] || die "could not reach the release feed at $RELEASES_URL"
    have curl || die "curl is required"
    have tar || die "tar is required"

    # Forward only. The feed's newest release is not always newer than what
    # is installed (a copy made from the development branch is ahead of it),
    # and installing it then would be a step back called "updated".
    _cur=$(installed_version)
    if [ "${WINSTEAM_FORCE:-0}" != 1 ] && ! version_gt "${_new#v}" "$_cur"; then
        echo "WinSteam $_cur is installed and the newest release is $_new: nothing to install."
        return 0
    fi

    if package_managed; then
        echo "$WINSTEAM_HOME belongs to a package, so it is not replaced here."
        echo "Install $_new with pacman instead. The package is attached to:"
        echo "  $RELEASES_URL/tag/$_new"
        exit 3
    fi
    if git_checkout; then
        echo "$WINSTEAM_HOME is a git checkout, so it is not replaced here."
        echo "Update it to $_new with git instead:"
        echo "  git -C \"$WINSTEAM_HOME\" pull"
        exit 3
    fi

    TMP="$WINSTEAM_CACHE/selfupdate"
    rm -rf "$TMP"; mkdir -p "$TMP" || die "cannot create $TMP"
    _url="$WINSTEAM_GITHUB/$WINSTEAM_SELF_REPO/archive/refs/tags/$_new.tar.gz"
    echo "downloading $_url"
    curl -fL -m 300 -o "$TMP/pkg.tar.gz" "$_url" || die "download failed; nothing was changed"
    mkdir "$TMP/x" || die "cannot create $TMP/x"
    tar -xzf "$TMP/pkg.tar.gz" -C "$TMP/x" \
        || die "could not unpack the release; nothing was changed"

    # The tag archive unpacks into a single directory named for the tag.
    _src=$TMP/x
    for _d in "$TMP"/x/*/; do
        [ -f "$_d/winsteam_launcher.py" ] && { _src=${_d%/}; break; }
    done
    [ -f "$_src/winsteam_launcher.py" ] \
        || die "release does not look like WinSteam; nothing was changed"
    rm -rf "$_src/.git"

    # Keep the previous tree so a bad release can be rolled back by hand.
    # Nothing is replaced unless that copy is complete: a copy that fails
    # stops the update here.
    _bk="$WINSTEAM_STATE/winsteam-previous-$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$_bk" || die "cannot create $_bk"
    cp -a "$WINSTEAM_HOME"/. "$_bk"/ || {
        rm -rf "$_bk"
        die "could not keep a copy of the current files in $WINSTEAM_STATE; nothing was changed"
    }
    _undo="The files as they were are in $_bk; put them back with:
  cp -a \"$_bk\"/. \"$WINSTEAM_HOME\"/"
    # From here on the installed tree is being changed. A replacement that
    # fails, or is interrupted (TERM, INT, HUP), puts the kept copy back by
    # itself instead of leaving a tree that is half one release and half the
    # other. Only a kill that cannot be caught still needs the command above.
    trap 'put_back "the update was interrupted"' HUP INT TERM

    # Top-level files the release before this one installed, as it noted
    # them. One the new release does not have is removed, and said: a
    # dropped script could otherwise still be run, and a dropped module
    # could shadow a package of the same name. A file it did not note is
    # not ours to remove (a copy with no list noted nothing, so nothing is
    # removed).
    _list="$WINSTEAM_HOME/$RELEASE_FILES"
    : > "$TMP/files"
    for _e in "$_src"/* "$_src"/.[!.]*; do
        [ -f "$_e" ] && printf '%s\n' "${_e##*/}"
    done | LC_ALL=C sort > "$TMP/files"

    # A directory the release ships replaces the installed one; it is not
    # merged into it. A file a release dropped would otherwise stay, and two
    # kinds of leftover are not inert: the patch runner runs every module it
    # finds in patches/, and Python prefers a leftover package directory to
    # the module that replaced it. Files beside the directories are only
    # ever added or overwritten, so a file of the user's there stays.
    : > "$TMP/gone"
    for _e in "$_src"/* "$_src"/.[!.]*; do
        [ -d "$_e" ] && [ ! -L "$_e" ] || continue
        _n=${_e##*/}
        [ -d "$WINSTEAM_HOME/$_n" ] || continue
        (cd "$WINSTEAM_HOME" && find "$_n" -type f ! -path '*/__pycache__/*') \
            | while IFS= read -r _f; do
                  [ -e "$_src/$_f" ] || printf '  %s\n' "$_f"
              done >> "$TMP/gone"
        rm -rf "${WINSTEAM_HOME:?}/$_n" \
            || put_back "could not replace $WINSTEAM_HOME/$_n"
    done
    if [ -f "$_list" ]; then
        LC_ALL=C sort "$_list" | LC_ALL=C comm -23 - "$TMP/files" |
            while IFS= read -r _f; do
                case "$_f" in ""|*/*|.|..) continue ;; esac
                [ -f "$WINSTEAM_HOME/$_f" ] || continue
                rm -f "${WINSTEAM_HOME:?}/$_f" && printf '  %s\n' "$_f"
            done >> "$TMP/gone"
    fi
    # tar, not cp: it writes each file under a new inode, and this script is
    # one of the files being replaced while the shell is still reading it.
    (cd "$_src" && tar cf - .) | (cd "$WINSTEAM_HOME" && tar xf -) \
        || put_back "could not install the new files"
    cp "$TMP/files" "$_list" 2>/dev/null \
        || echo "note: could not write $_list; the next update cannot tell which files this release installed" >&2
    exit_on_signals
    echo "updated to $_new"
    if [ -s "$TMP/gone" ]; then
        echo "no longer installed, because $_new does not have them:"
        cat "$TMP/gone"
    fi
    echo "previous version kept at $_bk"
}

usage() {
    cat <<'EOF'
usage: winsteam-selfupdate.sh check       look for a newer WinSteam release
       winsteam-selfupdate.sh install     download and unpack the newest release
       winsteam-selfupdate.sh version     print the installed version
       winsteam-selfupdate.sh releases    print the address of the releases page
check exits 0 when up to date, 10 when install can put a newer release in here,
11 when a newer release comes from pacman or git instead, 12 when the feed was not read.
EOF
}

case "${1:-check}" in
    check)   cmd_check ;;
    install) cmd_install ;;
    version) installed_version; echo ;;
    releases) echo "$RELEASES_URL" ;;
    *) usage; exit 2 ;;
esac
