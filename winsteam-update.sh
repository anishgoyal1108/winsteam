#!/bin/sh
# winsteam-update.sh: check for, install, and patch a new wineland release.
#
#   winsteam-update.sh check      what is installed vs what is published
#   winsteam-update.sh update     install the newest release and patch it
#   winsteam-update.sh update TAG install a specific tag
#   winsteam-update.sh list       recent releases
#
# WHAT THIS DOES NOT DO, AND WHY
# Releases are prebuilt tarballs produced by the fork's release.yml, not a tree
# to clone and build. The asset name is mechanically derived from the tag:
#
#   tag    cachyos-wineland-11.0-20260713.beta9.1-slr
#   asset  proton-<tag>-<variant>.tar.xz   (+ a .sha512sum beside it)
#
# so there is nothing to compile for Proton itself -- `proton` is a Python
# script, and the patch that completes PROTON_NATIVE_STEAM is a text edit.
#
# DXVK is likewise NOT rebuilt here. The fork ships three separately patched
# DXVK trees (dxvk, dxvk-low-latency, dxvk-sarek) whose source commits are not
# published per release, and DXVK's dxgi.dll and d3d11.dll speak private COM
# interfaces to each other -- a rebuild from a different DXVK revision fails at
# QueryInterface rather than at load. The overlay hookfix therefore patches the
# shipped dxgi.dll in place, which needs no toolchain and covers all variants.
set -u

WINSTEAM_HOME_GUESS=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
. "$WINSTEAM_HOME_GUESS/winsteam-env.sh"

REAPPLY="$WINSTEAM_HOME/reapply-wineland-patches.sh"
API="repos/$WINSTEAM_REPO"

die() { echo "ERROR: $*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

have curl || die "curl is required"
have tar  || die "tar is required"

# --- which build variant suits this CPU -------------------------------------
# release.yml builds x86_64 (-march=nocona), x86_64_v3 (-march=x86-64-v3) and
# x86_64-wow64. v3 needs AVX2; picking it without that is an illegal-instruction
# crash at launch, so probe rather than assume.
pick_variant() {
    [ -n "${WINSTEAM_VARIANT:-}" ] && { printf '%s' "$WINSTEAM_VARIANT"; return; }
    if grep -qm1 '\bavx2\b' /proc/cpuinfo 2>/dev/null; then printf 'x86_64_v3'
    else printf 'x86_64'; fi
}

installed_tag() {
    # <dist>/version is "<build epoch> <tag>"
    [ -r "$WINSTEAM_TOOL_DIR/version" ] || { printf ''; return; }
    awk '{print $2}' "$WINSTEAM_TOOL_DIR/version" 2>/dev/null
}

# GitHub API without gh, so this works on a machine that has never seen gh.
api_get() {
    _auth=""
    [ -n "${GITHUB_TOKEN:-}" ] && _auth="-H \"Authorization: Bearer $GITHUB_TOKEN\""
    curl -fsSL -H "Accept: application/vnd.github+json" \
         ${GITHUB_TOKEN:+-H "Authorization: Bearer $GITHUB_TOKEN"} \
         "https://api.github.com/$1"
}

# Latest release TAG. /releases/latest hides prereleases and every wineland
# build is tagged as one, so take the first entry of /releases instead.
latest_tag() {
    # Buffer the response rather than piping into `grep -m1`: grep exits early,
    # curl gets SIGPIPE and prints a spurious write error.
    _j=$(api_get "$API/releases?per_page=1") || return 1
    printf '%s' "$_j" | grep '"tag_name"' | head -1 \
      | sed 's/.*"tag_name"[^"]*"\([^"]*\)".*/\1/'
}

# Only accept the canonical asset for this tag+variant. The beta9.1 tag also
# carries a hand-uploaded proton-...-beta10rc-slr.tar.xz with no arch suffix
# and no checksum; a "newest asset" heuristic would install the wrong build.
asset_url() {
    _tag=$1; _var=$2; _want="proton-$_tag-$_var.tar.xz"
    api_get "$API/releases/tags/$_tag" \
      | tr ',' '\n' | grep '"browser_download_url"' \
      | sed 's/.*"browser_download_url"[^"]*"\([^"]*\)".*/\1/' \
      | while read -r u; do [ "$(basename "$u")" = "$_want" ] && printf '%s' "$u"; done
}

# --plain prints bare tags, newest first, for the wizard's dropdown. The
# indented form stays the default so the human output is unchanged.
cmd_list() {
    _fmt='  \1'
    [ "${1:-}" = "--plain" ] && _fmt='\1'
    api_get "$API/releases?per_page=${WINSTEAM_LIST_COUNT:-20}" | grep '"tag_name"' \
      | sed "s/.*\"tag_name\"[^\"]*\"\\([^\"]*\\)\".*/$_fmt/"
}

cmd_check() {
    _cur=$(installed_tag); _new=$(latest_tag)
    [ -n "$_new" ] || die "could not reach the GitHub API"
    echo "  installed: ${_cur:-<none>}"
    echo "  latest:    $_new"
    echo "  variant:   $(pick_variant)"
    if [ "$_cur" = "$_new" ]; then echo "  -> up to date"; return 1; fi
    echo "  -> update available"; return 0
}

cmd_update() {
    _tag=${1:-$(latest_tag)}
    [ -n "$_tag" ] || die "no tag"
    _var=$(pick_variant)
    _cur=$(installed_tag)
    if [ "$_cur" = "$_tag" ] && [ "${WINSTEAM_FORCE:-0}" != "1" ]; then
        echo "already on $_tag (WINSTEAM_FORCE=1 to reinstall)"; return 0
    fi

    _url=$(asset_url "$_tag" "$_var")
    [ -n "$_url" ] || die "no asset proton-$_tag-$_var.tar.xz in release $_tag"

    mkdir -p "$WINSTEAM_CACHE" "$WINSTEAM_COMPAT_DIR" || die "cannot create dirs"
    _tb="$WINSTEAM_CACHE/$(basename "$_url")"
    echo "  downloading $(basename "$_url")"
    curl -fL --retry 3 -o "$_tb" "$_url" || die "download failed"

    # Verify when a checksum is published (the out-of-band assets have none).
    _sum=$(printf '%s' "$_url" | sed 's/\.tar\.xz$/.sha512sum/')
    if curl -fsSL -o "$_tb.sha512sum" "$_sum" 2>/dev/null; then
        if have sha512sum; then
            _want=$(awk '{print $1}' "$_tb.sha512sum")
            _got=$(sha512sum "$_tb" | awk '{print $1}')
            [ "$_want" = "$_got" ] || die "sha512 mismatch for $(basename "$_tb")"
            echo "  checksum OK"
        fi
    else
        echo "  WARNING: no published checksum for this asset; not verified" >&2
    fi

    # The extension is not the format. The beta10rc asset is bzip2 despite
    # being named .tar.xz, so dispatch on the magic bytes instead.
    case "$(dd if="$_tb" bs=6 count=1 2>/dev/null | od -An -tx1 | tr -d ' \n')" in
        fd377a585a00*) _d=J ;;   # xz
        425a68*)       _d=j ;;   # bzip2
        1f8b*)         _d=z ;;   # gzip
        *)             _d=a ;;   # let tar decide
    esac

    _stage="$WINSTEAM_CACHE/stage.$$"
    rm -rf "$_stage"; mkdir -p "$_stage"
    echo "  extracting"
    tar -x${_d}f "$_tb" -C "$_stage" || die "extract failed"
    _top=$(find "$_stage" -mindepth 1 -maxdepth 1 -type d | head -1)
    [ -f "$_top/proton" ] || die "extracted tree has no proton script"

    # Install beside the existing tool, then swap, so a failure never leaves a
    # half-written toolchain in place.
    # Named after the release, not a fixed "wineland-local". A constant name
    # meant a second build overwrote the first, and the config still pointed at
    # a directory whose contents were now something else entirely. With the tag
    # as the name several builds coexist and the directory says what it holds.
    _dest="$WINSTEAM_COMPAT_DIR/$_tag"
    if [ -e "$_dest" ]; then
        rm -rf "$_dest.previous"
        mv "$_dest" "$_dest.previous" || die "cannot move old tool aside"
    fi
    mv "$_top" "$_dest" || { [ -e "$_dest.previous" ] && mv "$_dest.previous" "$_dest"; die "install failed"; }
    rm -rf "$_stage"
    echo "  installed $_tag -> $_dest"
    # Record which tool to use, so every script resolves to the build that was
    # actually installed rather than guessing at whatever is lying around.
    _cfg="${WINSTEAM_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/winsteam/config}"
    mkdir -p "$(dirname "$_cfg")" 2>/dev/null
    if [ -f "$_cfg" ] && grep -q "^WINSTEAM_TOOL=" "$_cfg" 2>/dev/null; then
        sed -i "s|^WINSTEAM_TOOL=.*|WINSTEAM_TOOL=$_tag|" "$_cfg"
    else
        printf 'WINSTEAM_TOOL=%s\n' "$_tag" >> "$_cfg"
    fi
    echo "  recorded WINSTEAM_TOOL=$_tag in $_cfg"
    WINSTEAM_TOOL="$_tag"; export WINSTEAM_TOOL
    WINSTEAM_TOOL_DIR="$_dest"; export WINSTEAM_TOOL_DIR

    # Patches. Without these a new build silently reverts to stock behaviour:
    # the proton hunks and the dxgi.dll overlay hookfix both live in the tool
    # tree, so every upgrade wipes them.
    if [ -x "$REAPPLY" ]; then
        echo "  applying patches"
        "$REAPPLY" "$_dest" || die "patching failed -- tool is installed but unpatched"
    else
        echo "  WARNING: $REAPPLY not found; the new build is UNPATCHED" >&2
    fi
    echo "  done. previous build kept at $_dest.previous"
}

case "${1:-check}" in
    check)  cmd_check ;;
    list)   shift; cmd_list "${1:-}" ;;
    update) shift; cmd_update "${1:-}" ;;
    env)    winsteam_env_dump ;;
    *) sed -n '2,12p' "$0"; exit 2 ;;
esac
