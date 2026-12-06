#!/bin/sh
# Build the RPM or the DEB from this tree into a folder and print the file's path.

set -eu
umask 022

usage() {
    echo "usage: build.sh rpm|deb OUTDIR" >&2
    exit 2
}

die() { echo "build.sh: $*" >&2; exit 1; }

[ $# -eq 2 ] || usage
KIND=$1
case "$KIND" in
    rpm) TOOL=rpmbuild ;;
    deb) TOOL=dpkg-deb ;;
    *) usage ;;
esac
SRC=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
VERSION=$(sed -n 1p "$SRC/VERSION")
[ -n "$VERSION" ] || die "no version in $SRC/VERSION"

# Staging leaves the PNG sizes out without the converter and still ends well.
command -v rsvg-convert >/dev/null 2>&1 \
    || die "rsvg-convert is not installed, so the package would lack the icon's PNG sizes"
command -v "$TOOL" >/dev/null 2>&1 || die "$TOOL is not installed"

mkdir -p "$2"
OUT=$(CDPATH= cd -- "$2" && pwd -P)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

case "$KIND" in
    rpm)
        rpmbuild -bb --define "_topdir $WORK" --define "winsteam_src $SRC" \
            --define "winsteam_version $VERSION" "$SRC/packaging/winsteam.spec" >&2
        BUILT=""
        for _file in "$WORK"/RPMS/*/*.rpm; do
            [ -f "$_file" ] || die "rpmbuild wrote no package"
            mv "$_file" "$OUT/"
            BUILT="$OUT/$(basename -- "$_file")"
        done ;;
    deb)
        ROOT="$WORK/root"
        sh "$SRC/packaging/stage.sh" --kind deb "$ROOT" /usr/lib/winsteam /usr/bin
        mkdir -p "$ROOT/usr/share/doc/winsteam" "$ROOT/usr/share/lintian/overrides" "$ROOT/DEBIAN"
        cp "$SRC/packaging/deb/lintian-overrides" "$ROOT/usr/share/lintian/overrides/winsteam"
        cat "$SRC/packaging/deb/copyright" "$SRC/LICENSE" \
            "$SRC/patches/data/d7vk-steam-overlay/LICENSE" > "$ROOT/usr/share/doc/winsteam/copyright"
        {
            cat "$SRC/packaging/deb/control"
            echo "Version: $VERSION-1"
            echo "Installed-Size: $(du -sk "$ROOT/usr" | cut -f1)"
        } > "$ROOT/DEBIAN/control"
        BUILT="$OUT/winsteam_$VERSION-1_amd64.deb"
        # One compression every dpkg reads, whatever the building distribution prefers.
        dpkg-deb -Zxz --root-owner-group --build "$ROOT" "$BUILT" >&2 ;;
esac
printf '%s\n' "$BUILT"
