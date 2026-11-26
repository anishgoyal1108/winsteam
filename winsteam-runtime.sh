#!/bin/sh
# winsteam-runtime.sh: WinSteam's own copy of the Steam Linux Runtime.
#
#   winsteam-runtime.sh status   which runtime a launch would use, and why
#   winsteam-runtime.sh ensure   make sure the private copy exists and works
#   winsteam-runtime.sh update   replace the private copy with Valve's current
#   winsteam-runtime.sh path     print the runtime directory a launch would use
#
# WHY WINSTEAM KEEPS ITS OWN
# Proton is started through the Steam Linux Runtime's _v2-entry-point, and the
# only copy used to be the one in the Steam library:
#
#   <Steam>/steamapps/common/<runtime>     (SteamLinuxRuntime_4 today)
#
# That library is shared with the Windows Steam client WinSteam runs, and the
# Windows client treats every app in it as its own. The runtime has no Windows
# depots, so the moment Valve publishes a runtime update and the Windows
# client is the first to notice, it "updates" the app to nothing:
#
#   AppID 4183110 starting commit ... to "D:\Steam\steamapps\common\
#   SteamLinuxRuntime_4" : 0 updated, 0 moved, 8003 deleted files
#
# (measured 2026-11-26, and before that on 2026-08-21). _v2-entry-point is
# among the deleted files, so the session that did it was the last one that
# could start: WinSteam deleted what WinSteam launches through, and stayed
# broken until the Linux client was started and told to validate the runtime.
#
# The private copy lives outside steamapps/, where neither client's content
# system looks, so nothing either of them does to the library reaches it.
# It is inside the Steam directory because that is the one place guaranteed
# to be visible from Steam's Flatpak sandbox, where Proton actually runs.
#
# WHERE IT COMES FROM
#   1. the library's copy, when that one is intact (no network needed), else
#   2. Valve's own published build of the same runtime:
#        <image index>/<channel>/<runtime>.tar.xz
#      checked against the SHA256SUMS published beside it.
#
# Which runtime, and its image index, come from the configured build's
# toolmanifest.vdf through patches/steam-runtimes.tsv (winsteam-env.sh).
#
#   WINSTEAM_RUNTIME_DIR      where the private copy lives
#   WINSTEAM_RUNTIME_CHANNEL  which published build `update` and a download
#                             take; default latest-container-runtime-depot,
#                             the build Steam itself ships as stable
#   WINSTEAM_RUNTIME_URL      the image index, for a mirror
#   WINSTEAM_RUNTIME_TABLE    another table of runtimes
set -u

. "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"

: "${WINSTEAM_RUNTIME_CHANNEL:=latest-container-runtime-depot}"
: "${WINSTEAM_RUNTIME_URL:=$WINSTEAM_RUNTIME_SOURCE}"
ARCHIVE=$WINSTEAM_RUNTIME_NAME.tar.xz

die() { echo "ERROR: $*" >&2; exit 1; }
say() { echo "  $*"; }

[ -n "$WINSTEAM_RUNTIME_NAME" ] \
    || die "no runtime is listed in ${WINSTEAM_RUNTIME_TABLE:-$WINSTEAM_HOME/patches/steam-runtimes.tsv}"

version_of() {
    # VERSIONS.txt is a tab-separated table; the "depot" row carries the
    # overall version, and so does the row named after the runtime itself
    # (its fourth column repeats its name). Absent or unreadable is not an
    # error, just unknown.
    awk -F'\t' '($1 == "depot" || ($4 != "" && $1 == $4)) && $2 != "" { print $2; exit }' \
        "$1/VERSIONS.txt" 2>/dev/null
}

describe() {
    _v=$(version_of "$1")
    printf '%s%s' "$1" "${_v:+ ($_v)}"
}

# Staged beside the destination so the final rename is atomic and on the same
# filesystem. A failure leaves the previous private copy exactly as it was.
install_tree() {
    _src=$1
    winsteam_runtime_healthy "$_src" || {
        rm -rf "$_src"
        die "the runtime that was just staged is incomplete; not installing it"
    }
    _dest=$WINSTEAM_RUNTIME_DIR
    mkdir -p "$(dirname "$_dest")" || die "cannot create $(dirname "$_dest")"
    rm -rf "$_dest.previous"
    if [ -e "$_dest" ]; then
        mv "$_dest" "$_dest.previous" || die "cannot move the old runtime aside"
    fi
    if mv "$_src" "$_dest"; then
        rm -rf "$_dest.previous"
    else
        [ -e "$_dest.previous" ] && mv "$_dest.previous" "$_dest"
        die "could not install the runtime into $_dest"
    fi
}

stage_dir() {
    _stage="$WINSTEAM_RUNTIME_DIR.new.$$"
    rm -rf "$_stage"
    mkdir -p "$(dirname "$_stage")" || die "cannot create $(dirname "$_stage")"
    printf '%s' "$_stage"
}

snapshot_library() {
    _stage=$(stage_dir) || exit 1
    say "copying the Steam library's runtime"
    # var/ is the runtime's own scratch space (unpacked copies it regenerates
    # on demand); copying it would only carry over another session's state.
    cp -a "$WINSTEAM_LIBRARY_RUNTIME_DIR" "$_stage" \
        || { rm -rf "$_stage"; die "copy failed"; }
    rm -rf "$_stage/var"
    install_tree "$_stage"
}

download() {
    command -v curl >/dev/null 2>&1 || die "curl is required to download the runtime"
    command -v sha256sum >/dev/null 2>&1 || die "sha256sum is required to verify the runtime"
    _base="$WINSTEAM_RUNTIME_URL/$WINSTEAM_RUNTIME_CHANNEL"
    _cache="$WINSTEAM_CACHE/runtime"
    mkdir -p "$_cache" || die "cannot create $_cache"
    say "downloading $ARCHIVE ($WINSTEAM_RUNTIME_CHANNEL)"
    curl -fsSL --retry 3 -o "$_cache/SHA256SUMS" "$_base/SHA256SUMS" \
        || die "could not fetch $_base/SHA256SUMS"
    # "<sha256> *<name>": the name is matched exactly, the star is optional.
    _want=$(awk -v n="$ARCHIVE" '{ f=$2; sub(/^\*/, "", f); if (f == n) { print $1; exit } }' \
            "$_cache/SHA256SUMS")
    [ -n "$_want" ] || die "$_base/SHA256SUMS does not list $ARCHIVE"
    # An archive already in the cache with the right checksum is the download.
    _got=$(sha256sum "$_cache/$ARCHIVE" 2>/dev/null | awk '{print $1}')
    if [ "$_got" != "$_want" ]; then
        curl -fL --retry 3 -o "$_cache/$ARCHIVE" "$_base/$ARCHIVE" \
            || die "download failed"
        _got=$(sha256sum "$_cache/$ARCHIVE" | awk '{print $1}')
    fi
    # Refused, not warned about: this archive is what every game then runs in.
    [ "$_got" = "$_want" ] || die "sha256 mismatch for $ARCHIVE; not installing it"
    say "checksum OK"
    _stage=$(stage_dir) || exit 1
    mkdir -p "$_stage.x" || die "cannot create $_stage.x"
    say "extracting"
    tar -xJf "$_cache/$ARCHIVE" -C "$_stage.x" \
        || { rm -rf "$_stage.x"; die "extract failed"; }
    mv "$_stage.x/$WINSTEAM_RUNTIME_NAME" "$_stage" \
        || { rm -rf "$_stage.x"; die "the archive holds no $WINSTEAM_RUNTIME_NAME"; }
    rm -rf "$_stage.x"
    install_tree "$_stage"
}

cmd_status() {
    _use=$(winsteam_runtime_dir)
    # Said only when the answer is not simply what the build asked for.
    if [ -z "$WINSTEAM_RUNTIME_ASKED" ]; then
        echo "  runtime:  $WINSTEAM_RUNTIME_NAME (${WINSTEAM_TOOL:-the build} names none; using the default)"
    elif [ "$WINSTEAM_RUNTIME_ASKED" != "$WINSTEAM_RUNTIME_APPID" ]; then
        echo "  runtime:  $WINSTEAM_RUNTIME_NAME (${WINSTEAM_TOOL:-the build} asks for app $WINSTEAM_RUNTIME_ASKED, which WinSteam does not know; using the default)"
    fi
    if winsteam_runtime_healthy "$WINSTEAM_RUNTIME_DIR"; then
        echo "  private:  $(describe "$WINSTEAM_RUNTIME_DIR")"
    else
        echo "  private:  not installed ($WINSTEAM_RUNTIME_DIR)"
    fi
    if winsteam_runtime_healthy "$WINSTEAM_LIBRARY_RUNTIME_DIR"; then
        echo "  library:  $(describe "$WINSTEAM_LIBRARY_RUNTIME_DIR")"
    elif [ -d "$WINSTEAM_LIBRARY_RUNTIME_DIR" ]; then
        echo "  library:  INCOMPLETE ($WINSTEAM_LIBRARY_RUNTIME_DIR)"
    else
        echo "  library:  not installed"
    fi
    if winsteam_runtime_healthy "$_use"; then
        echo "  in use:   $_use"
        return 0
    fi
    echo "  in use:   NONE -- run: winsteam-runtime.sh ensure"
    return 1
}

cmd_ensure() {
    if winsteam_runtime_healthy "$WINSTEAM_RUNTIME_DIR"; then
        return 0
    fi
    echo "  WinSteam's private Steam Linux Runtime is not installed yet"
    if winsteam_runtime_healthy "$WINSTEAM_LIBRARY_RUNTIME_DIR"; then
        snapshot_library
    else
        download
    fi
    say "installed $(describe "$WINSTEAM_RUNTIME_DIR")"
}

cmd_update() {
    download
    say "installed $(describe "$WINSTEAM_RUNTIME_DIR")"
}

case "${1:-status}" in
    status) cmd_status ;;
    ensure) cmd_ensure ;;
    update) cmd_update ;;
    path)   winsteam_runtime_dir; echo ;;
    *) sed -n '2,7p' "$0"; exit 2 ;;
esac
