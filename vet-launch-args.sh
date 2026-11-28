#!/bin/sh
# vet-launch-args.sh: check a game's trailing launch arguments against the
# strings actually present in its shipped binaries.
#
# Under Windows Steam there is no %command%; anything in the launch-options box
# is handed to the game as plain trailing arguments. That makes it easy to carry
# over options from a Linux setup that the Windows build has never heard of, and
# nothing warns you. Source engines silently ignore an unknown +convar, so a
# typo or an engine-generation mismatch costs performance or settings with no
# error anywhere.
#
# A convar or command-line switch has to exist as a literal in one of the game's
# modules to be readable at all. Absence here is strong evidence the option is
# inert; presence means the name exists (not that the value is sensible).
#
# Usage: ./vet-launch-args.sh <game-dir> <args...>
set -u
DIR="${1:-}"; shift 2>/dev/null || true
[ -d "$DIR" ] || { echo "usage: $0 <game-dir> <args...>" >&2; exit 2; }

# find hands the names on itself: most game folders have a space in theirs.
modules() {
    find "$DIR" \( -name '*.dll' -o -name '*.exe' -o -name '*.so' \) -size +40k "$@" 2>/dev/null
}
NBINS=$(modules | wc -l)
[ "$NBINS" -gt 0 ] || { echo "no binaries under $DIR" >&2; exit 1; }

CACHE=$(mktemp)
# One pass over every module; matching each arg separately would re-read ~1 GB.
modules -exec strings -a {} + | sort -u > "$CACHE"
echo "indexed $(wc -l < "$CACHE") unique strings from $NBINS modules"
echo

seen=""
for a in "$@"; do
    case "$a" in
        +*|-*) name=$(printf '%s' "$a" | sed 's/^[+-]//') ;;
        *)     continue ;;   # bare values belong to the preceding option
    esac
    # skip pure values (numbers, true/false)
    case "$name" in
        ''|*[!A-Za-z0-9_@]*) case "$name" in *[A-Za-z]*) ;; *) continue ;; esac ;;
    esac
    dup=""
    case " $seen " in *" $a "*) dup=" [DUPLICATE]" ;; esac
    seen="$seen $a"

    if grep -qxF "$name" "$CACHE"; then
        printf 'FOUND    %-58s%s\n' "$a" "$dup"
    elif grep -qF "$name" "$CACHE"; then
        printf 'partial  %-58s%s  (substring only)\n' "$a" "$dup"
    else
        printf 'MISSING  %-58s%s\n' "$a" "$dup"
    fi
done
rm -f "$CACHE"
