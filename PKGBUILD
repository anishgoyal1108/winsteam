# Maintainer: WinSteam
pkgname=winsteam
pkgver=0.2.0
pkgrel=1
pkgdesc="Windows Steam client under patched Proton: overlay and Steam Input on Wayland"
arch=('x86_64')
url="https://github.com/anishgoyal1108/winsteam"
license=('MIT AND LGPL-2.1-or-later AND Zlib')
depends=(
    'python'
    'python-pyqt6'
    'qt6-svg'
    'python-pefile'
    'sh'
    'patch'
    'coreutils'
    'diffutils'
    'grep'
    'sed'
    'gawk'
    'procps-ng'
    'curl'
    'tar'
    'findutils'
    'xz'
    'gzip'
    'bzip2'
    'hicolor-icon-theme'
)
optdepends=(
    'flatpak: when Steam itself is installed as a Flatpak'
    'librsvg: faster application icon rendering at install time'
    'gamemode: per-game gamemoderun support'
    'mangohud: per-game performance overlay'
    'libkscreen: HDR output switching on KDE Plasma'
    'xdg-utils: steam:// link handler registration'
    'desktop-file-utils: menu refresh after game shortcuts change'
    'libnotify: desktop notification when a launch is refused'
)
makedepends=('librsvg')
options=('!strip' '!debug')

# Built from the working tree this file sits in: nothing to download, no checksum.
source=()
sha256sums=()

# The scripts find each other through WINSTEAM_HOME, so they share one directory.
_libdir=/usr/lib/winsteam

package() {
    cd "$startdir"

    # One list for every install route: packaging/manifest, staged by packaging/stage.sh.
    sh packaging/stage.sh --kind pacman "$pkgdir" "$_libdir" /usr/bin

    install -Dm644 LICENSE "$pkgdir/usr/share/licenses/$pkgname/LICENSE"
    install -Dm644 patches/data/d7vk-steam-overlay/LICENSE \
        "$pkgdir/usr/share/licenses/$pkgname/LICENSE.d7vk"
}
