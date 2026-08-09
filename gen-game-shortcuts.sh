#!/bin/sh
# gen-game-shortcuts.sh: generate desktop entries that launch installed Steam
# games through Windows Steam instead of the native Linux client.
#
# Each entry calls winsteam-game.sh <appid>, so a game gets its per-game
# environment, HDR toggle and gamemode from winsteam-games.conf. Games with no
# config section still launch, just with defaults.
#
# Entries are written to ~/.local/share/applications/winsteam-<appid>.desktop and
# marked with X-WinSteam-Generated=true so this script can safely clean up its
# own output without touching anything hand-made.
#
#   DRY_RUN=1   list what would be written (default 0)
#   CLEAN=1     remove previously generated entries, then exit

set -u

. "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"
LS="$WINSTEAM_STEAM_ROOT"
APPS="$HOME/.local/share/applications"
DIR="$WINSTEAM_HOME"
CONF="$WINSTEAM_GAMES_CONF"
DRY_RUN="${DRY_RUN:-0}"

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
for acf in "$LS"/steamapps/appmanifest_*.acf; do
    [ -f "$acf" ] || continue
    aid=$(basename "$acf" | sed 's/appmanifest_\([0-9]*\)\.acf/\1/')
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
Comment=Launch via Windows Steam on native Wayland, with per-game environment from winsteam-games.conf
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

[ "$DRY_RUN" = "1" ] || update-desktop-database "$APPS" 2>/dev/null
echo
echo "entries $([ "$DRY_RUN" = "1" ] && echo 'that would be created' || echo created): $made"
echo "skipped (runtimes/redistributables): $skipped"
[ "$DRY_RUN" = "1" ] && echo "DRY RUN, nothing written."
exit 0
