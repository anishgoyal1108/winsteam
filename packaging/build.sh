#!/bin/sh
# Build one file of a release from this tree into a folder, or the checksums of all, and print its path.

set -eu
umask 022

usage() {
    echo "usage: build.sh rpm|deb|appimage|archive|sums OUTDIR" >&2
    exit 2
}

die() { echo "build.sh: $*" >&2; exit 1; }

[ $# -eq 2 ] || usage
KIND=$1
case "$KIND" in
    rpm) TOOLS=rpmbuild ;;
    deb) TOOLS=dpkg-deb ;;
    appimage) TOOLS="mksquashfs curl sha256sum tar" ;;
    archive) TOOLS="tar gzip" ;;
    sums) TOOLS=sha256sum ;;
    *) usage ;;
esac
SRC=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
VERSION=$(sed -n 1p "$SRC/VERSION")
[ -n "$VERSION" ] || die "no version in $SRC/VERSION"

# Staging leaves the PNG sizes out without the converter and still ends well; an archive holds none.
case "$KIND" in
    archive|sums) ;;
    *) command -v rsvg-convert >/dev/null 2>&1 \
        || die "rsvg-convert is not installed, so the package would lack the icon's PNG sizes" ;;
esac
for _tool in $TOOLS; do
    command -v "$_tool" >/dev/null 2>&1 || die "$_tool is not installed"
done

[ "$KIND" != sums ] || [ -d "$2" ] || die "there is no folder $2"
mkdir -p "$2"
OUT=$(CDPATH= cd -- "$2" && pwd -P)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

# What a release unpacks to: the installer, the script that stages and every file the manifest lists.
release_tree() {
    # The commands, the menu entries and the icon sizes are made where a release is installed.
    grep -E '^(module|data) ' "$SRC/packaging/manifest" > "$WORK/carried"
    sh "$SRC/packaging/stage.sh" --manifest "$WORK/carried" "$WORK/staged" /release /release/bin >&2
    mv "$WORK/staged/release" "$1"
    cp "$SRC/install.sh" "$1/install.sh"
    cp "$SRC/packaging/stage.sh" "$1/packaging/stage.sh"
    chmod 755 "$1/install.sh" "$1/packaging/stage.sh"
}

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
    appimage)
        PINS="$SRC/packaging/appimage/pins"
        ROOT="$WORK/image"
        mkdir -p "$ROOT" "$WORK/python" "$WORK/wheel" "$WORK/runtime"
        # Every download is one the pins name, and is used only with the checksum they give for it.
        while read -r _kind _sum _name _from || [ -n "${_kind:-}" ]; do
            case "$_kind" in
                ''|\#*) continue ;;
                python|wheel|runtime) ;;
                *) die "the pins have a line this script cannot read: $_kind" ;;
            esac
            curl -fsSL -o "$WORK/$_kind/$_name" "$_from" >&2 || die "could not download $_name"
            [ "$(sha256sum < "$WORK/$_kind/$_name" | cut -d' ' -f1)" = "$_sum" ] \
                || die "$_name does not have the checksum the pins give for it"
        done < "$PINS"
        [ -n "$(ls "$WORK/python")" ] || die "the pins name no Python"
        [ -n "$(ls "$WORK/runtime")" ] || die "the pins name no runtime"
        tar -xzf "$WORK"/python/* -C "$ROOT" >&2
        [ -x "$ROOT/python/bin/python3" ] || die "the pinned Python did not unpack to python/bin/python3"
        "$ROOT/python/bin/python3" -m pip install --disable-pip-version-check --no-input --no-index \
            --no-deps --no-compile "$WORK"/wheel/* >&2
        # An install compares this file with its own to know whether the Python it has is this one.
        cp "$PINS" "$ROOT/python/pins"
        release_tree "$ROOT/release"
        cp "$SRC/packaging/appimage/AppRun" "$ROOT/AppRun"
        chmod 755 "$ROOT/AppRun"
        cp "$SRC/winsteam-mark.svg" "$ROOT/winsteam.svg"
        rsvg-convert -w 256 -h 256 -o "$ROOT/winsteam.png" "$SRC/winsteam-mark.svg"
        ln -s winsteam.png "$ROOT/.DirIcon"
        cat > "$ROOT/winsteam.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=WinSteam
Comment=Per-game settings and launcher for the Windows Steam client
Exec=AppRun
Icon=winsteam
Terminal=false
Categories=Game;
EOF
        mksquashfs "$ROOT" "$WORK/image.squashfs" -noappend -root-owned -no-xattrs -comp zstd >&2
        BUILT="$OUT/WinSteam-$VERSION-x86_64.AppImage"
        # An image is the runtime that mounts or unpacks it with the packed folder behind it.
        cat "$WORK"/runtime/* "$WORK/image.squashfs" > "$BUILT"
        chmod 755 "$BUILT" ;;
    archive)
        release_tree "$WORK/winsteam-$VERSION"
        # Packed beside the tree first: the folder asked for gets a whole archive or none.
        tar -czf "$WORK/packed" --owner=0 --group=0 -C "$WORK" "winsteam-$VERSION" >&2
        BUILT="$OUT/winsteam-$VERSION.tar.gz"
        mv "$WORK/packed" "$BUILT" ;;
    sums)
        # An update asks this list for the file of its kind, so a release has one of each.
        set --
        for _end in .pkg.tar.zst .rpm .deb .AppImage .tar.gz; do
            _one=""
            for _file in "$OUT"/*"$_end"; do
                [ -f "$_file" ] || continue
                [ -z "$_one" ] || die "$OUT holds more than one $_end file"
                _one=$(basename -- "$_file")
            done
            [ -n "$_one" ] || die "$OUT holds no $_end file"
            set -- "$@" "$_one"
        done
        (cd "$OUT" && sha256sum -- "$@") > "$WORK/sums"
        BUILT="$OUT/SHA256SUMS"
        mv "$WORK/sums" "$BUILT" ;;
esac
printf '%s\n' "$BUILT"
