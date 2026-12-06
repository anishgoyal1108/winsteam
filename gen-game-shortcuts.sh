#!/bin/sh
# Generates desktop entries that start installed games through Windows Steam.

set -u

. "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"
# The folder winsteam-setup.sh writes its entries into; it follows XDG_DATA_HOME.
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
# Every library the launcher lists, one per line because the prefix path has spaces.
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
Exec=$(winsteam_desktop_word "$DIR/winsteam-game.sh") $aid
$(winsteam_tryexec_line "$DIR/winsteam-game.sh")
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

# Prune generated entries whose app id is in no library; $seen holds every id, runtimes too.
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
