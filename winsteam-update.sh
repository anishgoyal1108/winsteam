#!/bin/sh
# winsteam-update.sh: install and patch a whitelisted proton-salkim release.
#
#   winsteam-update.sh check         installed vs newest whitelisted build
#   winsteam-update.sh update        install the newest whitelisted build
#   winsteam-update.sh update TAG    install a specific whitelisted tag
#   winsteam-update.sh list          whitelisted builds, newest first
#   winsteam-update.sh list --remote published releases (for triage only)
#   winsteam-update.sh index         where the whitelist comes from
#   winsteam-update.sh index --refresh   fetch a newer whitelist now
#
# Only whitelisted builds are offered or installed. A release enters the
# whitelist by being measured against the bundled patch modules -- the
# whitelist-wineland procedure walks that process -- so everything this
# script lists is a build WinSteam's required patches are known to fit, and
# listing it needs no network at all. `check` and `update` ask once a day
# whether a newer whitelist has been published (WINSTEAM_COMPAT_INDEX_URL in
# winsteam-env.sh; `off` turns that off).
#
# WHAT THIS DOES NOT DO, AND WHY
# Releases are prebuilt tarballs produced by the fork's release.yml, not a tree
# to clone and build. The asset name is mechanically derived from the tag:
#
#   tag    wineland-11.0-20261124
#   asset  proton-<tag>-<variant>.tar.xz   (+ a .sha512sum beside it)
#
# (The same rule covers the fork's older cachyos-wineland-11.0-*-slr tags.)
# So there is nothing to compile for Proton itself -- `proton` is a Python
# script, and the patch that completes PROTON_NATIVE_STEAM is a text edit.
#
# DXVK is NOT rebuilt or patched here. DXVK 3.1 and later ship hot-patchable
# DXGI entry points, which is what the Steam overlay needs.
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
#
# WINSTEAM_VARIANT names the variant outright. WINSTEAM_CPUINFO names another
# file to read the CPU flags from, for asking what a different machine gets.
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

# Which variant a tree was installed as. The release's own files do not say,
# and a tag compares equal whatever the variant, so a v3 tree copied to a CPU
# without AVX2 would read "up to date" and crash at launch. `update` writes this
# file into every tree it installs; a tree with none says nothing.
VARIANT_FILE=.winsteam-variant
tree_variant() { cat "$1/$VARIANT_FILE" 2>/dev/null; }

# Whether a tree was recorded as a variant other than the one this machine
# picks. A tree with no record is not one.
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

# The two copies of the index: the one fetched from
# WINSTEAM_COMPAT_INDEX_URL (winsteam-env.sh) and the one that shipped. The
# fetched one wins per tag, when it was measured against the patches that are
# installed here; winsteam_compat.py decides that wherever both are read.
# With fetching off the fetched copy is not read at all.
COMPAT="$WINSTEAM_HOME/winsteam_compat.py"
INDEX_SHIPPED="$WINSTEAM_HOME/patches/compat-index.json"
INDEX_FETCHED="$WINSTEAM_CACHE/compat-index.json"
case "$WINSTEAM_COMPAT_INDEX_URL" in
    *://*) ;;
    *) WINSTEAM_COMPAT_INDEX_URL=off; INDEX_FETCHED= ;;
esac

# Ask the address for a newer index, when it was not asked in the last day.
# Silent, bounded (ten seconds at the very worst) and never a reason to
# fail: whatever happens, the copies that are here decide as before. `list`
# does not call this; it is what the windows read while they are drawn.
index_daily() {
    [ -n "$INDEX_FETCHED" ] || return 0
    python3 "$COMPAT" index-refresh "$WINSTEAM_COMPAT_INDEX_URL" \
        "$INDEX_FETCHED" "$INDEX_SHIPPED" >/dev/null 2>&1
    return 0
}

# Whitelisted builds, newest first.
whitelist_tags() {
    python3 "$COMPAT" index-whitelist \
        ${INDEX_FETCHED:+"$INDEX_FETCHED"} "$INDEX_SHIPPED" 2>/dev/null
}

whitelist_status() {
    python3 "$COMPAT" index-status "$1" \
        ${INDEX_FETCHED:+"$INDEX_FETCHED"} "$INDEX_SHIPPED" 2>/dev/null
}

# Why an entry is not whitelisted, in the index's own words; empty if unsaid.
whitelist_reason() {
    python3 "$COMPAT" index-reason "$1" \
        ${INDEX_FETCHED:+"$INDEX_FETCHED"} "$INDEX_SHIPPED" 2>/dev/null
}

# The build epoch the index records for a tag; empty when it has none.
whitelist_epoch() {
    python3 "$COMPAT" index-epoch "$1" \
        ${INDEX_FETCHED:+"$INDEX_FETCHED"} "$INDEX_SHIPPED" 2>/dev/null
}

# Whether the installed build is newer than the build named, which is the
# newest one on the whitelist. Tags do not sort by age, so this compares
# build epochs: the index's own number for the installed build when it knows
# the build, the number in the build's version file when it does not.
#
# It happens when the installed build is not on the whitelist any more: it was
# installed while a fetched index offered it and that copy is not read now
# (fetching turned off, or WinSteam upgraded to other patches), it was
# installed past the whitelist on purpose, or a published index took it off.
# Without this, `check` would call the older build "newer release available",
# the launcher would offer it as an update, and `update` would move the
# install back onto it. A wine prefix does not go back to an older build safely.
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

# index            where the index comes from, when it was last asked, and
#                  which copy decides. Asks nothing.
# index --refresh  ask now, whatever the day says, and say how it went.
# index --daily    ask if a day has passed; what the setup wizard runs.
cmd_index() {
    case "${1:-}" in
        --refresh|--daily)
            if [ -z "$INDEX_FETCHED" ]; then
                echo "fetching the index is turned off (WINSTEAM_COMPAT_INDEX_URL=off)"
                return 3
            fi
            _force=; [ "$1" = --refresh ] && _force=--force
            python3 "$COMPAT" index-refresh $_force \
                "$WINSTEAM_COMPAT_INDEX_URL" "$INDEX_FETCHED" "$INDEX_SHIPPED"
            ;;
        '')
            python3 "$COMPAT" index-info "$WINSTEAM_COMPAT_INDEX_URL" \
                "${INDEX_FETCHED:-$WINSTEAM_CACHE/compat-index.json}" \
                "$INDEX_SHIPPED"
            ;;
        *) echo "usage: winsteam-update.sh index [--refresh|--daily]" >&2; return 2 ;;
    esac
}

# Only accept the canonical asset for this tag+variant. The beta9.1 tag also
# carries a hand-uploaded proton-...-beta10rc-slr.tar.xz with no arch suffix
# and no checksum; a "newest asset" heuristic would install the wrong build.
#
# The API is asked first, and when it cannot be asked at all the file itself
# is. Unauthenticated callers get 60 API requests an hour per address, shared
# with everything else on the machine, and running out must not read as
# "no asset in release" for a release that is sitting right there. The
# download URL is as mechanical as the asset name, so a HEAD request for it
# answers the same question without the API.
#
# Prints the URL and returns 0. Returns 1 when the release was looked at and
# has no such asset, and 2 when nothing answered at all: reading both as "no
# asset in release" would send people with the network down looking for a
# fault in a release that is fine.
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

# curl's exit status when the other side answered and the answer was no: 22
# is an HTTP error under -f, 37 a file:// path that cannot be read. Every
# other failure (the name did not resolve, nothing accepted the connection,
# it timed out) means the question was never answered.
curl_said_no() { [ "$1" = 22 ] || [ "$1" = 37 ]; }

# The default listing is the whitelist: what the dropdowns offer and what
# `update` will install. --plain prints bare tags for the wizard's dropdown;
# the default is the indented form, for people.
# --remote lists what upstream has published, whitelisted or not -- that is
# triage input for whitelisting a new release, never something to install.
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
        # A published index can take the only build off the list. That is
        # not an error of this install: the build stays, and there is simply
        # nothing to move to.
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
    # Builds are installed in the Steam folder's compatibilitytools.d unless
    # WINSTEAM_COMPAT_DIR names another folder.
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
    # "The newest whitelisted build" is not an update when the installed one
    # is newer. Asked for by name it is still installed; and when the
    # installed build is measured incompatible there is nothing else to move
    # to, so that goes ahead and says so.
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

    # Only whitelisted builds install. Said before the download rather than
    # after it: the patch step decides for itself by measuring the extracted
    # tree -- the whitelist is only a record of that measurement taken earlier
    # -- but 320 MB is a long way to travel to be told the payload does not
    # fit this build.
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

    # The build may be on disk already: installed before and then replaced
    # by another one in Settings, which lists it as "(installed)". Fetching it
    # again would be 360 MB to unpack the same tree over itself.
    # The copy on disk is used when its version file names the tag and it
    # was not recorded as another variant; the patch step then decides as
    # it does for a download. A reinstall (WINSTEAM_FORCE=1) unpacks anew.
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
    # Downloaded and unpacked under names of their own, and removed however
    # this ends. The archive takes its real name in the cache only once it has
    # passed its checksum and unpacked: a download that fails must not stay
    # there under the name of the good one it overwrote, and a failed
    # extraction must not leave a few hundred MB of stage.<pid> behind.
    _part="$_tb.part"
    _stage="$WINSTEAM_CACHE/stage.$$"
    trap 'rm -rf "$_stage" "$_part" "$_part.sha512sum"' EXIT
    trap 'exit 1' HUP INT TERM
    # The published checksum first (the out-of-band assets have none). It is
    # what tells an archive already in the cache from one to download, so a
    # reinstall does not fetch 360 MB again. Not being able to ask is not the
    # same answer as there being none: a network blip must not read "no
    # published checksum, not verified" and let the install go on unverified.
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

    # The extension is not the format. The beta10rc asset is bzip2 despite
    # being named .tar.xz, so dispatch on the magic bytes instead.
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

    # Install beside the existing tool, then swap, so a failure never leaves a
    # half-written toolchain in place.
    # Named after the release, not a fixed "wineland-local". Under a constant
    # name a second build would overwrite the first, and the config would point
    # at a directory whose contents are something else entirely. With the tag
    # as the name several builds coexist and the directory says what it holds.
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

    # Runtime patch modules modify files in the tool tree, so every upgrade
    # wipes their work and must auto-apply the whole patches/ directory again.
    #
    # A build the patches do not go into cannot start the Windows client, so
    # it does not stay and it is not recorded. The config is pointed at the
    # new build only after the patch step accepts it: otherwise a refusal
    # would leave WinSteam configured for a build its own launch check
    # rejects, with the working one a setting away.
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

# What every install ends with, the tree unpacked and patched. Records which
# tool to use, so every script resolves to the build that was actually
# installed rather than guessing at whatever is lying around. Proton starts
# through the Steam Linux Runtime, and WinSteam keeps its own copy of it
# (winsteam-runtime.sh); an update is when there is a progress display to
# download behind, so make sure of it here rather than leave it to the first
# launch.
finish_install() {
    _cfg="${WINSTEAM_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/winsteam/config}"
    winsteam_record_tool "$1"
    echo "  recorded WINSTEAM_TOOL=$1 in $_cfg"
    if [ -x "$WINSTEAM_HOME/winsteam-runtime.sh" ]; then
        "$WINSTEAM_HOME/winsteam-runtime.sh" ensure \
            || echo "  WARNING: the Steam Linux Runtime is not installed; run winsteam-runtime.sh ensure" >&2
    fi
}

# The patch step refused the tree that was just unpacked: take it away again,
# put back the copy it replaced if there was one, and leave the config alone.
# The archive stays in the cache, and the module's own message, printed just
# above this, is the reason.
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
