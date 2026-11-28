#!/bin/sh
# gen-game-shortcuts.sh: generate desktop entries that launch installed Steam
# games through Windows Steam instead of the native Linux client.
#
# Each entry calls winsteam-game.sh <appid>, so a game gets its per-game
# environment, HDR toggle and gamemode from games.conf (in the winsteam folder
# of the XDG config directory, or wherever WINSTEAM_GAMES_CONF points). Games
# with no config section still launch, just with defaults.
#
# Entries are written to the user's applications folder
# (~/.local/share/applications, or under XDG_DATA_HOME) as winsteam-<appid>.desktop and
# marked with X-WinSteam-Generated=true so this script can safely clean up its
# own output without touching anything hand-made.
#
# With PRUNE=1 (Settings' "Regenerate desktop shortcuts"), a generated entry
# of a game no library has any more is removed, and the count said: those
# entries started a game that is not there (20 of 70 on the machine this was
# written on). Nothing is removed while a library folder cannot be read (a
# drive not mounted): its games would look gone. Setup runs this without
# PRUNE, as an addition only: its libraries may not all be added yet.
#
#   DRY_RUN=1   list what would be written (and with PRUNE=1 removed)
#   PRUNE=1     remove the entries of games that are gone (default 0)
#   CLEAN=1     remove previously generated entries, then exit

set -u

. "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"
# The same folder winsteam-setup.sh writes its two entries into and looks
# through when it hides the Linux client's. A fixed $HOME/.local/share would
# ignore XDG_DATA_HOME and put the per-game entries in a folder the desktop
# does not read and setup does not look in.
APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
DIR="$WINSTEAM_HOME"
CONF="$WINSTEAM_GAMES_CONF"
DRY_RUN="${DRY_RUN:-0}"
PRUNE="${PRUNE:-0}"

mkdir -p "$APPS"

if [ "${CLEAN:-0}" = "1" ]; then
    n=0
    for f in "$APPS"/winsteam-*.desktop; do
        [ -f "$f" ] || continue
        grep -q '^X-WinSteam-Generated=true' "$f" 2>/dev/null || continue
        rm -f "$f"; n=$((n + 1))
    done
    update-desktop-database "$APPS" 2>/dev/null
    echo "removed $n generated entries"
    exit 0
fi

made=0; skipped=0
# Every library the launcher lists games from: the detected install, the
# folders added in Settings, and the prefix's own (a first install made from
# Windows Steam lands there). Reading only the first would leave a game in any
# other library in the launcher's list with no entry. One per line, because
# the prefix's path has spaces in it; a game present in two libraries gets
# one entry.
_libs=$(winsteam_library_list; printf '%s\n' "$WINSTEAM_STEAM_DIR")
_ifs=$IFS
IFS='
'
set -f
# shellcheck disable=SC2086
set -- $_libs
set +f
IFS=$_ifs
seen=" "
for lib in "$@"; do
for acf in "$lib"/steamapps/appmanifest_*.acf; do
    [ -f "$acf" ] || continue
    aid=$(basename "$acf" | sed 's/appmanifest_\([0-9]*\)\.acf/\1/')
    case "$seen" in *" $aid "*) continue ;; esac
    seen="$seen$aid "
    name=$(grep -aoE '"name"[[:space:]]+"[^"]*"' "$acf" | head -1 \
           | sed 's/.*"name"[[:space:]]*"//;s/"$//')
    [ -n "$name" ] || { skipped=$((skipped + 1)); continue; }

    # Steam's own runtime/redistributable entries are not games.
    case "$name" in
        *"Steamworks Common"*|*"Steam Linux Runtime"*|*"Proton"*|*"SteamVR"*)
            skipped=$((skipped + 1)); continue ;;
    esac

    tuned=""
    grep -q "^\[$aid\]" "$CONF" 2>/dev/null && tuned=" (tuned)"

    # Escape % for the desktop spec, and strip newlines from the name.
    safe=$(printf '%s' "$name" | tr -d '\n\r' | sed 's/%/%%/g')
    out="$APPS/winsteam-$aid.desktop"

    if [ "$DRY_RUN" = "1" ]; then
        printf '  would write %-9s %s%s\n' "$aid" "$safe" "$tuned"
        made=$((made + 1))
        continue
    fi

    cat > "$out" <<EOF
[Desktop Entry]
Type=Application
Name=$safe
GenericName=Steam game (Windows Steam)
Comment=Launch via Windows Steam on native Wayland, with per-game environment from games.conf
Exec=$DIR/winsteam-game.sh $aid
Icon=steam_icon_$aid
Terminal=false
StartupNotify=true
Categories=Game;
Keywords=steam;game;
X-WinSteam-Generated=true
X-WinSteam-AppID=$aid
EOF
    made=$((made + 1))
done
done

# --- entries of games that are gone -----------------------------------------
# Only generated ones (the marker), each by its app id (X-WinSteam-AppID, or
# the file name of an entry written before that line existed), against every
# app id a library has now, runtimes included ($seen).
unreadable=""
IFS='
'
set -f
for lib in $(winsteam_library_list); do
    [ -d "$lib/steamapps" ] || unreadable="${unreadable:+$unreadable, }$lib"
done
set +f
IFS=$_ifs
gone=0
if [ "$PRUNE" = "1" ] && [ -z "$unreadable" ]; then
    for f in "$APPS"/winsteam-*.desktop; do
        [ -f "$f" ] || continue
        grep -q '^X-WinSteam-Generated=true' "$f" 2>/dev/null || continue
        aid=$(sed -n 's/^X-WinSteam-AppID=//p' "$f" | head -1)
        if [ -z "$aid" ]; then aid=${f##*/winsteam-}; aid=${aid%.desktop}; fi
        case "$aid" in ""|*[!0-9]*) continue ;; esac
        case "$seen" in *" $aid "*) continue ;; esac
        if [ "$DRY_RUN" = "1" ]; then
            printf '  would remove %-9s %s\n' "$aid" "$(sed -n 's/^Name=//p' "$f" | head -1)"
        else
            rm -f "$f"
        fi
        gone=$((gone + 1))
    done
fi

[ "$DRY_RUN" = "1" ] || update-desktop-database "$APPS" 2>/dev/null
echo
echo "entries $([ "$DRY_RUN" = "1" ] && echo 'that would be created' || echo created): $made"
echo "skipped (runtimes/redistributables): $skipped"
if [ "$PRUNE" != "1" ]; then
    :
elif [ -n "$unreadable" ]; then
    echo "entries of games no longer installed: none removed, because a library cannot be read: $unreadable"
else
    echo "entries $([ "$DRY_RUN" = "1" ] && echo 'that would be removed' || echo removed) (games no longer in any library): $gone"
fi
[ "$DRY_RUN" = "1" ] && echo "DRY RUN, nothing written."
exit 0
