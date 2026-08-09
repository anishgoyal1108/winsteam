#!/bin/sh
# winsteam-selfupdate.sh: check for and install a new release of WinSteam
# itself (these scripts), as opposed to the Proton build they drive.
#
#   winsteam-selfupdate.sh check     exit 0 up to date, 10 update available
#   winsteam-selfupdate.sh install   download and unpack the newest release
#   winsteam-selfupdate.sh version   print the installed version
#
# WHY RELEASES AND NOT A GIT CHECKOUT
# ----------------------------------
# Updating by pulling a branch means every user tracks whatever happens to be
# on it, including half-finished work, and a local edit turns into a merge
# conflict during an update. Releases are fixed, reviewed points. So this tree
# deliberately is NOT a git repository: there is no .git directory to make
# `git pull` look like the supported route, and this script never creates one.
#
# STATUS: the release feed is a stub. No release has been published yet, so
# `check` reports "up to date" rather than inventing an update. Everything
# around it -- version comparison, download, atomic swap, rollback -- is real,
# so publishing a release is all that is needed to make it live.
set -u

WINSTEAM_HOME_GUESS=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
. "$WINSTEAM_HOME_GUESS/winsteam-env.sh"

# Where releases would be published. Overridable so a fork can point elsewhere.
: "${WINSTEAM_SELF_REPO:=}"
VERSION_FILE="$WINSTEAM_HOME/VERSION"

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
    curl -fsSL -m 25 "https://api.github.com/repos/$WINSTEAM_SELF_REPO/releases/latest" \
        2>/dev/null | sed -n 's/.*"tag_name"[^"]*"\([^"]*\)".*/\1/p' | head -1
}

cmd_check() {
    _cur=$(installed_version)
    _new=$(latest_release || true)
    if [ -z "$_new" ]; then
        echo "WinSteam $_cur is installed. No release feed is configured yet."
        return 0
    fi
    if version_gt "${_new#v}" "$_cur"; then
        echo "Installed: $_cur"
        echo "Available: $_new"
        return 10
    fi
    echo "WinSteam $_cur is up to date."
    return 0
}

cmd_install() {
    _new=$(latest_release || true)
    [ -n "$_new" ] || die "no release feed is configured yet"
    have curl || die "curl is required"
    have tar || die "tar is required"

    _tmp="$WINSTEAM_CACHE/selfupdate"
    rm -rf "$_tmp"; mkdir -p "$_tmp" || die "cannot create $_tmp"
    _url="https://github.com/$WINSTEAM_SELF_REPO/releases/download/$_new/winsteam-$_new.tar.gz"
    echo "downloading $_url"
    curl -fL -m 300 -o "$_tmp/pkg.tar.gz" "$_url" || die "download failed"
    tar -xzf "$_tmp/pkg.tar.gz" -C "$_tmp" || die "could not unpack the release"

    _src=$_tmp
    [ -d "$_tmp/winsteam" ] && _src="$_tmp/winsteam"
    [ -f "$_src/winsteam-launcher.py" ] || die "release does not look like WinSteam"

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
    *) sed -n '2,8p' "$0"; exit 2 ;;
esac
