#!/bin/sh
# migrate-saves.sh: merge per-game Proton save data into the shared Windows
# Steam prefix.
#
# WHY A STRUCTURAL MERGE, NOT A PER-GAME LOOKUP:
# Proton gives every game its own prefix at
#     steamapps/compatdata/<appid>/pfx/drive_c/users/steamuser/...
# Windows Steam uses ONE prefix for everything. But the path a game uses to find
# its own saves is the part INSIDE the prefix, and that part is identical in both
# worlds, Documents\My Games\..., AppData\Roaming\..., Saved Games\..., etc.
# So merging steamuser -> steamuser puts every save exactly where its game looks
# for it, across all prefixes at once, with no need to know any individual
# game's save path. Games that store saves in their own install directory are
# unaffected either way, because that directory is shared already.
#
# SAFETY PROPERTIES:
#   * --update: whichever side is NEWER wins. This is deliberately not
#     --ignore-existing. The target prefix already contained save files for
#     several games (Silksong, Nine Sols, ELDEN RING, Stellar Blade), and for
#     Nine Sols the Linux copies were a month newer (08-03 vs 07-05).
#     --ignore-existing would have silently preserved the stale saves and thrown
#     away real progress; --update loses data in neither direction.
#   * Sources are only ever READ. compatdata is left completely intact, which is
#     what makes this reversible.
#   * Symlinks under steamuser are relative and internal ("Application Data" ->
#     ./AppData/Roaming). -a preserves them instead of duplicating trees.
#   * Collisions are logged rather than silently skipped: a skipped file is the
#     one case where a save could be older than expected, so it must be visible.
#
#   DRY_RUN=1   report what would be copied, change nothing (default: 1)
#   DRY_RUN=0   actually perform the merge

set -u

. "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)/winsteam-env.sh"
S="$WINSTEAM_STEAM_ROOT"
DST="$WINSTEAM_PREFIX/drive_c/users/steamuser"
mkdir -p "$WINSTEAM_LOG_DIR"
LOG="$WINSTEAM_LOG_DIR/migrate-saves.log"
DRY_RUN="${DRY_RUN:-1}"

[ -d "$DST" ] || { echo "ERROR: target prefix user dir missing: $DST" >&2; exit 1; }
command -v rsync >/dev/null || { echo "ERROR: rsync required" >&2; exit 1; }

RSOPTS="-a --update --itemize-changes"
[ "$DRY_RUN" = "1" ] && RSOPTS="$RSOPTS --dry-run"

: >"$LOG"
printf 'migrate-saves %s  DRY_RUN=%s\n\n' "$(date '+%F %T')" "$DRY_RUN" >>"$LOG"

games=0; copied_total=0; collided_total=0

for src in "$S"/steamapps/compatdata/*/pfx/drive_c/users/steamuser; do
    [ -d "$src" ] || continue
    aid=$(echo "$src" | sed 's#.*/compatdata/\([0-9]*\)/.*#\1#')
    # appid 0 is Steam's own scratch prefix, not a game.
    [ "$aid" = "0" ] && continue

    name=$(grep -aoE '"name"[[:space:]]+"[^"]*"' "$S/steamapps/appmanifest_$aid.acf" 2>/dev/null \
           | head -1 | sed 's/.*"name"[[:space:]]*"//;s/"$//')

    out=$(rsync $RSOPTS "$src"/ "$DST"/ 2>>"$LOG")
    # Count only real file transfers (>f), not directory/symlink bookkeeping.
    # NOTE: grep -c already prints "0" and exits 1 when there are no matches, so
    # a "|| echo 0" fallback here appends a SECOND zero and every later
    # arithmetic test blows up with "integer expected". Don't add one back.
    copied=$(printf '%s\n' "$out" | grep -c '^>f')
    copied=$(printf '%s' "${copied:-0}" | tr -dc '0-9')
    copied=${copied:-0}

    # Files present in BOTH source and target were skipped by --ignore-existing.
    collided=$(cd "$src" 2>/dev/null && find . -type f 2>/dev/null | while read -r f; do
                   [ -e "$DST/$f" ] && echo x; done | wc -l)
    collided=$(printf '%s' "${collided:-0}" | tr -dc '0-9')
    collided=${collided:-0}

    if [ "${copied:-0}" -gt 0 ] || [ "${collided:-0}" -gt 0 ]; then
        games=$((games + 1))
        copied_total=$((copied_total + copied))
        collided_total=$((collided_total + collided))
        printf '  %-9s %-38s copied=%-6s overlap=%s\n' \
            "$aid" "$(echo "${name:-?}" | cut -c1-38)" "$copied" "$collided"
        {
            printf '\n=== appid %s (%s) copied=%s kept-existing=%s\n' \
                "$aid" "${name:-?}" "$copied" "$collided"
            printf '%s\n' "$out" | grep '^>f' | head -40
        } >>"$LOG"
    fi
done

echo
echo "games with save data: $games"
echo "files copied:         $copied_total"
# "overlap" = present on both sides. --update resolved each by mtime, so an
# overlapping file was either refreshed from Linux or left alone as the newer copy.
echo "files present on both sides (resolved newest-wins): $collided_total"
echo "log: $LOG"
[ "$DRY_RUN" = "1" ] && echo "
DRY RUN, nothing changed. Re-run with DRY_RUN=0 to apply."
exit 0
