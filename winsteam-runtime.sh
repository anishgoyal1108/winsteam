#!/bin/sh
# Keeps a private Steam Linux Runtime: the Windows client deletes the one in the shared library.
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
    # The version is in the depot row of VERSIONS.txt, or in the row named after the runtime.
    awk -F'\t' '($1 == "depot" || ($4 != "" && $1 == $4)) && $2 != "" { print $2; exit }' \
        "$1/VERSIONS.txt" 2>/dev/null
}

describe() {
    _v=$(version_of "$1")
    printf '%s%s' "$1" "${_v:+ ($_v)}"
}

# The stage of an install, a whole runtime; whatever ends this script removes it.
STAGE=
cleanup() {
    # Only a run that began an install has anything to take back.
    [ -n "$STAGE" ] || return 0
    rm -rf "$STAGE" "$STAGE.x"
    restore_previous
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# A run that ended between the two renames of install_tree left the runtime under .previous.
restore_previous() {
    if [ ! -e "$WINSTEAM_RUNTIME_DIR" ] && [ -e "$WINSTEAM_RUNTIME_DIR.previous" ]; then
        mv "$WINSTEAM_RUNTIME_DIR.previous" "$WINSTEAM_RUNTIME_DIR"
    fi
}

# Removes stages left by killed runs; one whose process is still alive is left alone.
sweep_stale_stages() {
    for _old in "$WINSTEAM_RUNTIME_DIR".new.*; do
        [ -e "$_old" ] || continue
        _pid=${_old##*.new.}
        _pid=${_pid%%.*}
        case "$_pid" in ''|*[!0-9]*) continue ;; esac
        kill -0 "$_pid" 2>/dev/null && continue
        rm -rf "$_old"
    done
}

# Staged beside the destination so the final rename is atomic; a failure keeps the old copy.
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

# Sets STAGE (and so what cleanup removes) before anything is written to it.
begin_stage() {
    sweep_stale_stages
    STAGE="$WINSTEAM_RUNTIME_DIR.new.$$"
    rm -rf "$STAGE" "$STAGE.x"
    mkdir -p "$(dirname "$STAGE")" || die "cannot create $(dirname "$STAGE")"
}

snapshot_library() {
    begin_stage
    say "copying the Steam library's runtime"
    # var/ is scratch space the runtime regenerates, so it is not copied.
    cp -a "$WINSTEAM_LIBRARY_RUNTIME_DIR" "$STAGE" || die "copy failed"
    rm -rf "$STAGE/var"
    install_tree "$STAGE"
}

download() {
    command -v curl >/dev/null 2>&1 || die "curl is required to download the runtime"
    command -v sha256sum >/dev/null 2>&1 || die "sha256sum is required to verify the runtime"
    _base="$WINSTEAM_RUNTIME_URL/$WINSTEAM_RUNTIME_CHANNEL"
    _cache="$WINSTEAM_CACHE/runtime"
    mkdir -p "$_cache" || die "cannot create $_cache"
    # Without a network the checksum list kept from last time still verifies a cached archive.
    _offline=0
    if curl -fsSL --retry 3 -o "$_cache/SHA256SUMS.part" "$_base/SHA256SUMS"; then
        mv -f "$_cache/SHA256SUMS.part" "$_cache/SHA256SUMS" \
            || die "cannot keep $_cache/SHA256SUMS"
    else
        rm -f "$_cache/SHA256SUMS.part"
        [ -f "$_cache/SHA256SUMS" ] || die "could not fetch $_base/SHA256SUMS"
        _offline=1
    fi
    # "<sha256> *<name>": the name is matched exactly, the star is optional.
    _want=$(awk -v n="$ARCHIVE" '{ f=$2; sub(/^\*/, "", f); if (f == n) { print $1; exit } }' \
            "$_cache/SHA256SUMS")
    if [ "$_offline" = 1 ]; then
        _got=$(sha256sum "$_cache/$ARCHIVE" 2>/dev/null | awk '{print $1}')
        [ -n "$_want" ] && [ "$_got" = "$_want" ] \
            || die "could not fetch $_base/SHA256SUMS, and the cache holds no archive the checksums fetched before verify"
        say "could not reach $_base; using the archive already in the cache, verified against the checksums fetched before"
    fi
    [ -n "$_want" ] || die "$_base/SHA256SUMS does not list $ARCHIVE"
    # An archive already in the cache with the right checksum is the download.
    _got=$(sha256sum "$_cache/$ARCHIVE" 2>/dev/null | awk '{print $1}')
    if [ "$_got" != "$_want" ]; then
        say "downloading $ARCHIVE ($WINSTEAM_RUNTIME_CHANNEL)"
        curl -fL --retry 3 -o "$_cache/$ARCHIVE" "$_base/$ARCHIVE" \
            || die "download of $_base/$ARCHIVE failed"
        _got=$(sha256sum "$_cache/$ARCHIVE" | awk '{print $1}')
    else
        say "$ARCHIVE is already in the cache ($WINSTEAM_RUNTIME_CHANNEL); not downloading it again"
    fi
    # Refused, not warned about: this archive is what every game then runs in.
    [ "$_got" = "$_want" ] || die "sha256 mismatch for $ARCHIVE; not installing it"
    say "checksum OK"
    begin_stage
    mkdir -p "$STAGE.x" || die "cannot create $STAGE.x"
    say "extracting"
    tar -xJf "$_cache/$ARCHIVE" -C "$STAGE.x" || die "extract failed"
    [ -d "$STAGE.x/$WINSTEAM_RUNTIME_NAME" ] \
        || die "the archive holds no $WINSTEAM_RUNTIME_NAME"
    mv "$STAGE.x/$WINSTEAM_RUNTIME_NAME" "$STAGE" || die "cannot stage the runtime"
    rm -rf "$STAGE.x"
    install_tree "$STAGE"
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
    restore_previous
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
    restore_previous
    download
    say "installed $(describe "$WINSTEAM_RUNTIME_DIR")"
}

# The private copy lives in the Steam folder, so installing needs one.
case "${1:-status}" in
    ensure|update)
        [ -n "$WINSTEAM_RUNTIME_DIR" ] \
            || die "no Steam installation was found (WINSTEAM_STEAM_ROOT names one)" ;;
esac

usage() {
    cat <<'EOF'
usage: winsteam-runtime.sh status    which runtime a launch would use, and why
       winsteam-runtime.sh ensure    make sure the private copy exists and works
       winsteam-runtime.sh update    replace the private copy with the current one
       winsteam-runtime.sh path      print the runtime folder a launch would use
EOF
}

case "${1:-status}" in
    status) cmd_status ;;
    ensure) cmd_ensure ;;
    update) cmd_update ;;
    path)   winsteam_runtime_dir; echo ;;
    *) usage; exit 2 ;;
esac
