#!/bin/sh
# winsteam-selfupdate.sh: check for and install a new release of WinSteam
# itself (these scripts), as opposed to the Proton build they drive.
#
#   winsteam-selfupdate.sh check     exit 0 up to date, 10 update available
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
set -u

WINSTEAM_HOME_GUESS=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
. "$WINSTEAM_HOME_GUESS/winsteam-env.sh"

# Where releases are published. Overridable so a fork can point elsewhere:
# WINSTEAM_SELF_REPO names the repository, and WINSTEAM_GITHUB_API and
# WINSTEAM_GITHUB (winsteam-env.sh) say where the release feed and the tag
# archive are fetched from.
: "${WINSTEAM_SELF_REPO:=anishgoyal1108/winsteam}"
RELEASES_URL="$WINSTEAM_GITHUB/$WINSTEAM_SELF_REPO/releases"
VERSION_FILE="$WINSTEAM_HOME/VERSION"

# True when these files came from a package rather than a checkout.
package_managed() {
    case "$WINSTEAM_HOME" in
        /usr/*|/opt/*) return 0 ;;
    esac
    have pacman && pacman -Qo "$WINSTEAM_HOME/winsteam_launcher.py" >/dev/null 2>&1
}

die() { echo "ERROR: $*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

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
    # No repository configured means no feed to ask, which is the current
    # state: report nothing rather than guessing at a URL that does not exist.
    [ -n "$WINSTEAM_SELF_REPO" ] || return 1
    have curl || return 1
    curl -fsSL -m 25 "$WINSTEAM_GITHUB_API/repos/$WINSTEAM_SELF_REPO/releases/latest" \
        2>/dev/null | sed -n 's/.*"tag_name"[^"]*"\([^"]*\)".*/\1/p' | head -1
}

cmd_check() {
    _cur=$(installed_version)
    _new=$(latest_release || true)
    if [ -z "$_new" ]; then
        echo "WinSteam $_cur is installed."
        echo "Could not reach the release feed at $RELEASES_URL"
        return 0
    fi
    if version_gt "${_new#v}" "$_cur"; then
        echo "Installed: $_cur"
        echo "Available: $_new"
        if package_managed; then
            echo
            echo "This copy was installed as a package, so update it with pacman"
            echo "rather than from here. Download the package from:"
            echo "  $RELEASES_URL"
        fi
        return 10
    fi
    echo "WinSteam $_cur is up to date."
    return 0
}

cmd_install() {
    _new=$(latest_release || true)
    [ -n "$_new" ] || die "could not reach the release feed at $RELEASES_URL"
    have curl || die "curl is required"
    have tar || die "tar is required"

    if package_managed; then
        echo "$WINSTEAM_HOME belongs to a package, so it is not replaced here."
        echo "Install $_new with pacman instead. The package is attached to:"
        echo "  $RELEASES_URL/tag/$_new"
        exit 3
    fi

    _tmp="$WINSTEAM_CACHE/selfupdate"
    rm -rf "$_tmp"; mkdir -p "$_tmp" || die "cannot create $_tmp"
    _url="$WINSTEAM_GITHUB/$WINSTEAM_SELF_REPO/archive/refs/tags/$_new.tar.gz"
    echo "downloading $_url"
    curl -fL -m 300 -o "$_tmp/pkg.tar.gz" "$_url" || die "download failed"
    tar -xzf "$_tmp/pkg.tar.gz" -C "$_tmp" || die "could not unpack the release"

    # The tag archive unpacks into a single directory named for the tag.
    _src=$_tmp
    for _d in "$_tmp"/*/; do
        [ -f "$_d/winsteam_launcher.py" ] && { _src=${_d%/}; break; }
    done
    [ -f "$_src/winsteam_launcher.py" ] || die "release does not look like WinSteam"

    # Keep the previous tree so a bad release can be rolled back by hand, and
    # never copy a .git directory in even if one is in the archive.
    _bk="$WINSTEAM_STATE/winsteam-previous-$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$_bk" || die "cannot create $_bk"
    cp -a "$WINSTEAM_HOME"/. "$_bk"/ 2>/dev/null
    rm -rf "$_bk/.git"

    (cd "$_src" && rm -rf .git && tar cf - .) | (cd "$WINSTEAM_HOME" && tar xf -) \
        || die "could not install the new files"
    rm -rf "$WINSTEAM_HOME/.git"
    rm -rf "$_tmp"
    echo "updated to $_new"
    echo "previous version kept at $_bk"
}

case "${1:-check}" in
    check)   cmd_check ;;
    install) cmd_install ;;
    version) installed_version; echo ;;
    releases) echo "$RELEASES_URL" ;;
    *) sed -n '2,8p' "$0"; exit 2 ;;
esac
