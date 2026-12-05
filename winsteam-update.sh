#!/bin/sh
# Installs and patches a whitelisted proton-salkim release.
set -u

WINSTEAM_HOME_GUESS=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
. "$WINSTEAM_HOME_GUESS/winsteam-env.sh"

REAPPLY="$WINSTEAM_HOME/reapply-wineland-patches.sh"
API="repos/$WINSTEAM_REPO"

die() { echo "ERROR: $*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

have curl    || die "curl is required"
have tar     || die "tar is required"
have "$WINSTEAM_PYTHON" || die "python3 is required"

# The v3 build needs AVX2 and crashes at launch without it, so the CPU flags are read.
pick_variant() {
    [ -n "${WINSTEAM_VARIANT:-}" ] && { printf '%s' "$WINSTEAM_VARIANT"; return; }
    if grep -qm1 '\bavx2\b' "${WINSTEAM_CPUINFO:-/proc/cpuinfo}" 2>/dev/null; then
        printf 'x86_64_v3'
    else printf 'x86_64'; fi
}

installed_tag() {
    # <dist>/version is "<build epoch> <tag>"
    [ -r "$WINSTEAM_TOOL_DIR/version" ] || { printf ''; return; }
    awk '{print $2}' "$WINSTEAM_TOOL_DIR/version" 2>/dev/null
}

# Which variant a tree was installed as; update writes this file, since the tag does not say.
VARIANT_FILE=.winsteam-variant
tree_variant() { cat "$1/$VARIANT_FILE" 2>/dev/null; }

# Whether a tree was recorded as a variant other than the one this CPU gets.
variant_differs() {
    _vd=$(tree_variant "$1")
    [ -n "$_vd" ] && [ "$_vd" != "$(pick_variant)" ]
}

# GitHub API without gh, so this works on a machine that has never seen gh.
api_get() {
    curl -fsSL -H "Accept: application/vnd.github+json" \
         ${GITHUB_TOKEN:+-H "Authorization: Bearer $GITHUB_TOKEN"} \
         "$WINSTEAM_GITHUB_API/$1"
}

# The index as fetched and as shipped; winsteam_compat.py decides which copy wins per tag.
COMPAT="$WINSTEAM_HOME/winsteam_compat.py"
INDEX_SHIPPED="$WINSTEAM_HOME/patches/compat-index.json"
INDEX_FETCHED="$WINSTEAM_CACHE/compat-index.json"
case "$WINSTEAM_COMPAT_INDEX_URL" in
    *://*) ;;
    *) WINSTEAM_COMPAT_INDEX_URL=off; INDEX_FETCHED= ;;
esac

# Asks for a newer index at most once a day; silent, bounded, and never a reason to fail.
index_daily() {
    [ -n "$INDEX_FETCHED" ] || return 0
    "$WINSTEAM_PYTHON" "$COMPAT" index-refresh "$WINSTEAM_COMPAT_INDEX_URL" \
        "$INDEX_FETCHED" "$INDEX_SHIPPED" >/dev/null 2>&1
    return 0
}

# Whitelisted builds, newest first.
whitelist_tags() {
    "$WINSTEAM_PYTHON" "$COMPAT" index-whitelist \
        ${INDEX_FETCHED:+"$INDEX_FETCHED"} "$INDEX_SHIPPED" 2>/dev/null
}

whitelist_status() {
    "$WINSTEAM_PYTHON" "$COMPAT" index-status "$1" \
        ${INDEX_FETCHED:+"$INDEX_FETCHED"} "$INDEX_SHIPPED" 2>/dev/null
}

# Why an entry is not whitelisted, in the index's own words; empty if unsaid.
whitelist_reason() {
    "$WINSTEAM_PYTHON" "$COMPAT" index-reason "$1" \
        ${INDEX_FETCHED:+"$INDEX_FETCHED"} "$INDEX_SHIPPED" 2>/dev/null
}

# The build epoch the index records for a tag; empty when it has none.
whitelist_epoch() {
    "$WINSTEAM_PYTHON" "$COMPAT" index-epoch "$1" \
        ${INDEX_FETCHED:+"$INDEX_FETCHED"} "$INDEX_SHIPPED" 2>/dev/null
}

# Whether the installed build is newer than the tag named, by build epoch: tags do not sort by age.
installed_is_newer_than() {
    _in_cur=$(installed_tag)
    [ -n "$_in_cur" ] || return 1
    _in_have=$(whitelist_epoch "$_in_cur")
    [ -n "$_in_have" ] || _in_have=$(awk '{print $1; exit}' "$WINSTEAM_TOOL_DIR/version" 2>/dev/null)
    _in_newest=$(whitelist_epoch "$1")
    case "$_in_have" in ''|*[!0-9]*) return 1 ;; esac
    case "$_in_newest" in ''|*[!0-9]*) return 1 ;; esac
    [ "$_in_have" -gt "$_in_newest" ]
}

# index shows where the whitelist comes from; --refresh asks now, --daily at most once a day.
cmd_index() {
    case "${1:-}" in
        --refresh|--daily)
            if [ -z "$INDEX_FETCHED" ]; then
                echo "fetching the index is turned off (WINSTEAM_COMPAT_INDEX_URL=off)"
                return 3
            fi
            _force=; [ "$1" = --refresh ] && _force=--force
            "$WINSTEAM_PYTHON" "$COMPAT" index-refresh $_force \
                "$WINSTEAM_COMPAT_INDEX_URL" "$INDEX_FETCHED" "$INDEX_SHIPPED"
            ;;
        '')
            "$WINSTEAM_PYTHON" "$COMPAT" index-info "$WINSTEAM_COMPAT_INDEX_URL" \
                "${INDEX_FETCHED:-$WINSTEAM_CACHE/compat-index.json}" \
                "$INDEX_SHIPPED"
            ;;
        *) echo "usage: winsteam-update.sh index [--refresh|--daily]" >&2; return 2 ;;
    esac
}

# Prints the asset URL for this tag and variant; 1 means no such asset, 2 that nothing answered.
asset_url() {
    _tag=$1; _var=$2; _want="proton-$_tag-$_var.tar.xz"
    if _json=$(api_get "$API/releases/tags/$_tag" 2>/dev/null) && [ -n "$_json" ]; then
        _found=$(printf '%s' "$_json" \
          | tr ',' '\n' | grep '"browser_download_url"' \
          | sed 's/.*"browser_download_url"[^"]*"\([^"]*\)".*/\1/' \
          | while read -r u; do [ "$(basename "$u")" = "$_want" ] && printf '%s' "$u"; done)
        [ -n "$_found" ] || return 1
        printf '%s' "$_found"
        return 0
    fi
    _direct="$WINSTEAM_GITHUB/$WINSTEAM_REPO/releases/download/$_tag/$_want"
    curl -fsIL --max-time 30 -o /dev/null "$_direct" 2>/dev/null
    _rc=$?
    [ "$_rc" = 0 ] && { printf '%s' "$_direct"; return 0; }
    curl_said_no "$_rc" && return 1
    return 2
}

# The curl statuses for an answer of no: 22 is an HTTP error, 37 an unreadable file:// path.
curl_said_no() { [ "$1" = 22 ] || [ "$1" = 37 ]; }

# Lists the whitelist; --plain prints bare tags, --remote what upstream has published.
cmd_list() {
    if [ "${1:-}" = "--remote" ]; then
        _json=$(api_get "$API/releases?per_page=${WINSTEAM_LIST_COUNT:-20}" 2>/dev/null)
        _rc=$?
        if [ "$_rc" != 0 ] && ! curl_said_no "$_rc"; then
            echo "could not list $WINSTEAM_REPO releases: $WINSTEAM_GITHUB_API" >&2
            echo "could not be reached. Is the network up? The whitelisted builds" >&2
            echo "are listed without it: winsteam-update.sh list" >&2
            return 1
        elif [ "$_rc" != 0 ]; then
            echo "could not list $WINSTEAM_REPO releases: the GitHub API refused." >&2
            echo "Unauthenticated use is limited to 60 requests an hour per address;" >&2
            echo "wait for the limit to reset or set GITHUB_TOKEN. Whitelisted builds" >&2
            echo "still install without it." >&2
            return 1
        fi
        printf '%s\n' "$_json" | grep '"tag_name"' \
          | sed 's/.*"tag_name"[^"]*"\([^"]*\)".*/\1/'
        return
    fi
    _fmt='  %s\n'
    [ "${1:-}" = "--plain" ] && _fmt='%s\n'
    whitelist_tags | while read -r _t; do printf "$_fmt" "$_t"; done
}

cmd_check() {
    index_daily
    _cur=$(installed_tag); _new=$(whitelist_tags | head -1)
    if [ -z "$_new" ]; then
        [ -n "$_cur" ] || die "the whitelist is empty; no build has been measured"
        # A published index can take the only build off the list; the build stays in use.
        echo "  installed: $_cur"
        echo "  newest whitelisted: <none>"
        echo "  -> nothing to install: the whitelist names no build for these patches."
        echo "     WinSteam keeps using $_cur."
        if [ "$(whitelist_status "$_cur")" = incompatible ]; then
            echo "     It is measured incompatible: $(whitelist_reason "$_cur")"
        fi
        return 1
    fi
    echo "  installed: ${_cur:-<none>}"
    echo "  newest whitelisted: $_new"
    echo "  variant:   $(pick_variant)"
    if [ "$_cur" = "$_new" ] && variant_differs "$WINSTEAM_TOOL_DIR"; then
        echo "  -> the installed tree is the $(tree_variant "$WINSTEAM_TOOL_DIR") build, and this machine needs $(pick_variant)"
        echo "     \`winsteam-update.sh update\` installs the $(pick_variant) build of $_new"
        return 0
    fi
    if [ "$_cur" = "$_new" ]; then echo "  -> up to date"; return 1; fi
    if installed_is_newer_than "$_new"; then
        echo "  -> nothing newer: the installed build is newer than every whitelisted one"
        if [ "$(whitelist_status "$_cur")" = incompatible ]; then
            echo "     and it is measured incompatible: $(whitelist_reason "$_cur")"
            echo "     \`winsteam-update.sh update\` moves to $_new"
        else
            echo "     and it is not on the whitelist: it has not been measured against these patches"
        fi
        return 1
    fi
    echo "  -> newer release available: $_new"; return 0
}

cmd_update() {
    # Builds go into compatibilitytools.d of the Steam folder unless WINSTEAM_COMPAT_DIR is set.
    [ -n "$WINSTEAM_COMPAT_DIR" ] \
        || die "no Steam installation was found (WINSTEAM_STEAM_ROOT names one)"
    index_daily
    _tag=${1:-$(whitelist_tags | head -1)}
    [ -n "$_tag" ] || die "no tag, and the whitelist is empty"
    _var=$(pick_variant)
    _cur=$(installed_tag)
    if [ "$_cur" = "$_tag" ] && [ "${WINSTEAM_FORCE:-0}" != "1" ] \
       && ! variant_differs "$WINSTEAM_TOOL_DIR"; then
        echo "already on $_tag (WINSTEAM_FORCE=1 to reinstall)"; return 0
    fi
    # The newest whitelisted build is not an update when the installed one is newer.
    if [ -z "${1:-}" ] && installed_is_newer_than "$_tag"; then
        if [ "$(whitelist_status "$_cur")" = incompatible ]; then
            echo "  $_cur is measured incompatible; moving to the newest whitelisted build, $_tag, which is older"
        else
            echo "the installed build, $_cur, is newer than the newest whitelisted one ($_tag)."
            echo "Nothing was changed: a wine prefix does not go back to an older build safely."
            echo "To install $_tag all the same: winsteam-update.sh update $_tag"
            return 0
        fi
    fi

    # Only whitelisted builds install, and that is said before the download, not after it.
    _state=$(whitelist_status "$_tag")
    if [ "$_state" != supported ] && \
       [ "${WINSTEAM_IGNORE_COMPAT_INDEX:-0}" != "1" ]; then
        if [ "$_state" = incompatible ]; then
            _why=$(whitelist_reason "$_tag")
            echo "$_tag is measured incompatible: a patch WinSteam cannot" >&2
            echo "run without does not fit it, so the patch step would" >&2
            echo "refuse it after the download." >&2
            [ -n "$_why" ] && echo "  measured: $_why" >&2
        else
            echo "$_tag is not on the whitelist: nobody has measured it" >&2
            echo "against the bundled patches yet. winsteam_compat.py index-add" >&2
            echo "measures a downloaded build; if it fits, it becomes installable." >&2
        fi
        echo >&2
        # A switch of its own, not WINSTEAM_FORCE: the patch step still checks the extracted tree.
        echo "WINSTEAM_IGNORE_COMPAT_INDEX=1 installs it anyway and lets the" >&2
        echo "patch step measure the extracted tree and decide." >&2
        die "refusing to install a build outside the whitelist"
    fi

    # A copy already on disk with this tag and variant is patched in place, not downloaded again.
    _dest="$WINSTEAM_COMPAT_DIR/$_tag"
    if [ "${WINSTEAM_FORCE:-0}" != "1" ] && [ -f "$_dest/proton" ] \
       && [ "$(awk '{print $2}' "$_dest/version" 2>/dev/null)" = "$_tag" ] \
       && ! variant_differs "$_dest"; then
        echo "  $_tag is already unpacked in $_dest; not downloading it again"
        echo "  applying patches"
        if [ -x "$REAPPLY" ] && "$REAPPLY" "$_dest"; then
            WINSTEAM_TOOL="$_tag"; export WINSTEAM_TOOL
            WINSTEAM_TOOL_DIR="$_dest"; export WINSTEAM_TOOL_DIR
            finish_install "$_tag"
            echo "  done."
            return 0
        fi
        echo "  the patches do not go into the copy on disk; downloading $_tag again"
    fi

    _url=$(asset_url "$_tag" "$_var")
    _rc=$?
    if [ -z "$_url" ]; then
        [ "$_rc" = 2 ] && die "could not reach $WINSTEAM_GITHUB to fetch proton-$_tag-$_var.tar.xz (is the network up?); nothing was changed"
        die "no asset proton-$_tag-$_var.tar.xz in release $_tag"
    fi

    mkdir -p "$WINSTEAM_CACHE" "$WINSTEAM_COMPAT_DIR" || die "cannot create dirs"
    _tb="$WINSTEAM_CACHE/$(basename "$_url")"
    # Downloaded and unpacked under temporary names that are removed however this ends.
    _part="$_tb.part"
    _stage="$WINSTEAM_CACHE/stage.$$"
    trap 'rm -rf "$_stage" "$_part" "$_part.sha512sum"' EXIT
    trap 'exit 1' HUP INT TERM
    # The published checksum comes first; failing to fetch it is not the same as there being none.
    _sum=$(printf '%s' "$_url" | sed 's/\.tar\.xz$/.sha512sum/')
    _verified=0; _want=""
    if curl -fsSL -o "$_part.sha512sum" "$_sum" 2>/dev/null; then
        if have sha512sum; then
            _want=$(awk '{print $1}' "$_part.sha512sum")
            [ -n "$_want" ] || die "the published checksum file for $(basename "$_url") is empty; nothing was changed"
            [ "${#_want}" -eq 128 ] && case $_want in *[!0-9a-f]*) false ;; esac \
                || die "the published checksum file for $(basename "$_url") does not hold a sha512 sum; nothing was changed"
        else
            echo "  WARNING: sha512sum is not installed; the archive is not verified" >&2
        fi
    else
        _crc=$?
        curl_said_no "$_crc" || die "could not fetch the published checksum for $(basename "$_url") (is the network up?); nothing was changed"
        echo "  WARNING: no published checksum for this asset; not verified" >&2
    fi

    _archive=$_part
    if [ -n "$_want" ] && [ -f "$_tb" ] \
       && [ "$(sha512sum "$_tb" | awk '{print $1}')" = "$_want" ]; then
        echo "  $(basename "$_tb") is already in the cache and matches the published checksum; not downloading it again"
        _archive=$_tb
        _verified=1
    else
        echo "  downloading $(basename "$_url")"
        curl -fL --retry 3 -o "$_part" "$_url" || die "download failed"
        if [ -n "$_want" ]; then
            _got=$(sha512sum "$_part" | awk '{print $1}')
            [ "$_want" = "$_got" ] || die "sha512 mismatch for $(basename "$_tb"); nothing was changed"
            echo "  checksum OK"
            _verified=1
        fi
    fi

    # The extension is not the format, so dispatch on the magic bytes.
    case "$(dd if="$_archive" bs=6 count=1 2>/dev/null | od -An -tx1 | tr -d ' \n')" in
        fd377a585a00*) _d=J ;;   # xz
        425a68*)       _d=j ;;   # bzip2
        1f8b*)         _d=z ;;   # gzip
        *)             _d=a ;;   # let tar decide
    esac

    rm -rf "$_stage"; mkdir -p "$_stage"
    echo "  extracting"
    tar -x${_d}f "$_archive" -C "$_stage" || die "extract failed; nothing was changed"
    _top=$(find "$_stage" -mindepth 1 -maxdepth 1 -type d | head -1)
    [ -f "$_top/proton" ] || die "extracted tree has no proton script; nothing was changed"
    printf '%s\n' "$_var" > "$_top/$VARIANT_FILE"
    if [ "$_archive" = "$_part" ]; then
        mv -f "$_part" "$_tb" || die "cannot keep the archive in $WINSTEAM_CACHE"
    fi
    # A checksum beside the archive is the one it was verified against.
    if [ "$_verified" = 1 ]; then
        mv -f "$_part.sha512sum" "$_tb.sha512sum"
    else
        rm -f "$_tb.sha512sum"
    fi

    # Installed beside the existing tool and then swapped, under the tag as the directory name.
    _had_previous=0
    if [ -e "$_dest" ]; then
        rm -rf "$_dest.previous"
        mv "$_dest" "$_dest.previous" || die "cannot move old tool aside"
        _had_previous=1
    fi
    mv "$_top" "$_dest" || {
        [ "$_had_previous" = 1 ] && mv "$_dest.previous" "$_dest"
        die "install failed"
    }
    rm -rf "$_stage"
    echo "  unpacked $_tag -> $_dest"
    WINSTEAM_TOOL="$_tag"; export WINSTEAM_TOOL
    WINSTEAM_TOOL_DIR="$_dest"; export WINSTEAM_TOOL_DIR

    # Patches are applied to every new tree; the config points at it only once they are accepted.
    echo "  applying patches"
    if [ ! -x "$REAPPLY" ]; then
        echo "ERROR: $REAPPLY not found" >&2
        back_out "$_tag" "$_dest" "$_had_previous" "$_cur"
    fi
    "$REAPPLY" "$_dest" || back_out "$_tag" "$_dest" "$_had_previous" "$_cur"

    finish_install "$_tag"
    if [ "$_had_previous" = 1 ]; then
        echo "  done. the copy of $_tag this replaced is kept at $_dest.previous"
    else
        echo "  done."
    fi
}

# Ends every install: records the tool in the config and installs the Steam Linux Runtime.
finish_install() {
    _cfg="${WINSTEAM_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/winsteam/config}"
    winsteam_record_tool "$1"
    echo "  recorded WINSTEAM_TOOL=$1 in $_cfg"
    if [ -x "$WINSTEAM_HOME/winsteam-runtime.sh" ]; then
        "$WINSTEAM_HOME/winsteam-runtime.sh" ensure \
            || echo "  WARNING: the Steam Linux Runtime is not installed; run winsteam-runtime.sh ensure" >&2
    fi
}

# The patch step refused the new tree: remove it and put back the copy it replaced.
back_out() {
    _bo_tag=$1; _bo_dest=$2; _bo_had=$3; _bo_cur=$4
    rm -rf "$_bo_dest"
    if [ "$_bo_had" = 1 ] && mv "$_bo_dest.previous" "$_bo_dest"; then
        echo "  the copy of $_bo_tag that was installed before is back in place" >&2
    fi
    if [ -n "$_bo_cur" ]; then
        die "patching failed -- $_bo_tag was not installed; WinSteam still uses $_bo_cur"
    fi
    die "patching failed -- $_bo_tag was not installed"
}

usage() {
    cat <<'EOF'
usage: winsteam-update.sh check              installed against the newest whitelisted build
       winsteam-update.sh update             install the newest whitelisted build
       winsteam-update.sh update TAG         install one whitelisted tag
       winsteam-update.sh list               whitelisted builds, newest first
       winsteam-update.sh list --remote      published releases
       winsteam-update.sh index              where the whitelist comes from
       winsteam-update.sh index --refresh    fetch a newer whitelist now
Only whitelisted builds are offered or installed.
check and update ask once a day for a newer whitelist (WINSTEAM_COMPAT_INDEX_URL=off turns that off).
EOF
}

case "${1:-check}" in
    check)  cmd_check ;;
    list)   shift; cmd_list "${1:-}" ;;
    update) shift; cmd_update "${1:-}" ;;
    index)  shift; cmd_index "${1:-}" ;;
    env)    winsteam_env_dump ;;
    *) usage; exit 2 ;;
esac
