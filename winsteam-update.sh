#!/bin/sh
# winsteam-update.sh: install and patch a whitelisted wineland release.
#
#   winsteam-update.sh check         installed vs newest whitelisted build
#   winsteam-update.sh update        install the newest whitelisted build
#   winsteam-update.sh update TAG    install a specific whitelisted tag
#   winsteam-update.sh list          whitelisted builds, newest first
#   winsteam-update.sh list --remote published releases (for triage only)
#
# Only whitelisted builds are offered or installed. A release enters the
# whitelist by being measured against the bundled patch payload -- the
# whitelist-wineland procedure walks that process -- so everything this
# script lists is a build the patches are known to fit, and listing it
# needs no network at all.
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

have curl    || die "curl is required"
have tar     || die "tar is required"
have python3 || die "python3 is required"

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

# Whitelisted builds, newest first. The fetched index (if any) wins per tag
# over the shipped one, same as everywhere else the index is read.
whitelist_tags() {
    python3 "$WINSTEAM_HOME/winsteam_compat.py" index-whitelist \
        "$WINSTEAM_CACHE/compat-index.json" \
        "$WINSTEAM_HOME/patches/compat-index.json" 2>/dev/null
}

whitelist_status() {
    python3 "$WINSTEAM_HOME/winsteam_compat.py" index-status "$1" \
        "$WINSTEAM_CACHE/compat-index.json" \
        "$WINSTEAM_HOME/patches/compat-index.json" 2>/dev/null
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

# The default listing is the whitelist: what the dropdowns offer and what
# `update` will install. --plain prints bare tags for the wizard's dropdown;
# the indented form stays the default so the human output is unchanged.
# --remote lists what upstream has published, whitelisted or not -- that is
# triage input for whitelisting a new release, never something to install.
cmd_list() {
    if [ "${1:-}" = "--remote" ]; then
        api_get "$API/releases?per_page=${WINSTEAM_LIST_COUNT:-20}" \
          | grep '"tag_name"' \
          | sed 's/.*"tag_name"[^"]*"\([^"]*\)".*/\1/'
        return
    fi
    _fmt='  %s\n'
    [ "${1:-}" = "--plain" ] && _fmt='%s\n'
    whitelist_tags | while read -r _t; do printf "$_fmt" "$_t"; done
}

cmd_check() {
    _cur=$(installed_tag); _new=$(whitelist_tags | head -1)
    [ -n "$_new" ] || die "the whitelist is empty; no build has been measured"
    echo "  installed: ${_cur:-<none>}"
    echo "  newest whitelisted: $_new"
    echo "  variant:   $(pick_variant)"
    if [ "$_cur" = "$_new" ]; then echo "  -> up to date"; return 1; fi
    echo "  -> newer release available: $_new"; return 0
}

cmd_update() {
    _tag=${1:-$(whitelist_tags | head -1)}
    [ -n "$_tag" ] || die "no tag, and the whitelist is empty"
    _var=$(pick_variant)
    _cur=$(installed_tag)
    if [ "$_cur" = "$_tag" ] && [ "${WINSTEAM_FORCE:-0}" != "1" ]; then
        echo "already on $_tag (WINSTEAM_FORCE=1 to reinstall)"; return 0
    fi

    # Only whitelisted builds install. Said before the download rather than
    # after it: the patch step decides for itself by measuring the extracted
    # tree -- the whitelist is only a record of that measurement taken earlier
    # -- but 320 MB is a long way to travel to be told the payload does not
    # fit this build.
    _state=$(whitelist_status "$_tag")
    if [ "$_state" != supported ] && \
       [ "${WINSTEAM_IGNORE_COMPAT_INDEX:-0}" != "1" ]; then
        if [ "$_state" = incompatible ]; then
            echo "$_tag is measured incompatible: its Wine ABI differs from" >&2
            echo "the build the bundled patches were made for, so the patch" >&2
            echo "step would refuse it after the download. It needs the" >&2
            echo "cross-GPU CEF payload rebuilt against it first." >&2
        else
            echo "$_tag is not on the whitelist: nobody has measured it" >&2
            echo "against the bundled patches yet. Run the whitelist-wineland" >&2
            echo "skill to measure it; if it fits, it becomes installable." >&2
        fi
        echo >&2
        # Its own switch rather than WINSTEAM_FORCE, which means "reinstall".
        # This one overrides a recorded measurement, and the patch step still
        # measures the extracted tree, so the override cannot install anything
        # the check would have rejected -- it only spends the bandwidth.
        echo "WINSTEAM_IGNORE_COMPAT_INDEX=1 installs it anyway and lets the" >&2
        echo "patch step measure the extracted tree and decide." >&2
        die "refusing to install a build outside the whitelist"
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

    # Runtime patch modules modify files in the tool tree, so every upgrade
    # wipes their work and must auto-apply the whole patches/ directory again.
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
    *) sed -n '2,14p' "$0"; exit 2 ;;
esac
