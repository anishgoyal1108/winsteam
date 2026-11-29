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

# The commands put on PATH; the other scripts are helpers.
_commands=(
    "winsteam:winsteam_launcher.py"
    "winsteam-launcher:winsteam_launcher.py"
    "winsteam-setup:winsteam-setup.sh"
    "winsteam-game:winsteam-game.sh"
    "winsteam-stop:winsteam-stop.sh"
    "winsteam-detect:winsteam_detect.py"
    "winsteam-migrate:winsteam_migrate.py"
    "winsteam-library:winsteam_library.py"
    "winsteam-update:winsteam-update.sh"
    "winsteam-runtime:winsteam-runtime.sh"
    "winsteam-hdr:winsteam_hdr.py"
    "winsteam-gpu:winsteam_gpu.py"
    "winsteam-url-handler:winsteam-url-handler.sh"
)

package() {
    cd "$startdir"

    install -dm755 "$pkgdir$_libdir" "$pkgdir$_libdir/icons"

    # An explicit list, so a stray script cannot ship; vet-launch-args.sh is a developer tool.
    local _modules=(
        gen-game-shortcuts.sh
        install-prefix-graphics.sh
        reapply-wineland-patches.sh
        run-winsteam-safe.sh
        winsteam-cef.sh
        winsteam-env.sh
        winsteam-game.sh
        winsteam-run-in-prefix.sh
        winsteam-runtime.sh
        winsteam-selfupdate.sh
        winsteam-setup.sh
        winsteam-stop.sh
        winsteam-update.sh
        winsteam-url-handler.sh
        winsteam_compat.py
        winsteam_detect.py
        winsteam_games.py
        winsteam_gpu.py
        winsteam_hdr.py
        winsteam_hid.py
        winsteam_icon.py
        winsteam_launcher.py
        winsteam_launchopts.py
        winsteam_library.py
        winsteam_linux_mapping.py
        winsteam_login.py
        winsteam_migrate.py
        winsteam_perms.py
        winsteam_renderer.py
        winsteam_tools_library.py
        winsteam_vksumi.py
    )
    local f
    for f in "${_modules[@]}"; do
        install -Dm755 "$f" "$pkgdir$_libdir/$f"
    done

    # The winsteam/ package the entry points import.
    while IFS= read -r -d '' f; do
        install -Dm644 "$f" "$pkgdir$_libdir/$f"
    done < <(find winsteam -type f -name '*.py' ! -path '*/__pycache__/*' -print0)
    for f in *.svg; do
        [ -e "$f" ] || continue
        install -Dm644 "$f" "$pkgdir$_libdir/$f"
    done

    # Patch modules and payloads are read at run time; their sources and documents stay out.
    [ -e VERSION ] && install -Dm644 VERSION "$pkgdir$_libdir/VERSION"
    if [ -d patches ]; then
        local mode
        while IFS= read -r -d '' f; do
            mode=644
            [ -x "$f" ] && mode=755
            install -Dm"$mode" "$f" "$pkgdir$_libdir/$f"
        done < <(find patches -type f \
            ! -path 'patches/source/*' \
            ! -name '*.md' \
            ! -path '*/__pycache__/*' -print0)
    fi
    for f in icons/*.svg; do
        [ -e "$f" ] || continue
        install -Dm644 "$f" "$pkgdir$_libdir/icons/${f##*/}"
    done

    # Wrappers, not symlinks: a script reads its folder from $0, which a symlink would misstate.
    install -dm755 "$pkgdir/usr/bin"
    local entry name target exec_line
    for entry in "${_commands[@]}"; do
        name=${entry%%:*}
        target=${entry#*:}
        case "$target" in
            *.py) exec_line="exec python3 \"\$WINSTEAM_HOME/$target\" \"\$@\"" ;;
            *)    exec_line="exec sh \"\$WINSTEAM_HOME/$target\" \"\$@\"" ;;
        esac
        cat > "$pkgdir/usr/bin/$name" <<EOF
#!/bin/sh
WINSTEAM_HOME=${_libdir}
export WINSTEAM_HOME
$exec_line
EOF
        chmod 755 "$pkgdir/usr/bin/$name"
    done

    # The icon is the mark without the wordmark, which is unreadable at panel sizes.
    install -Dm644 winsteam-mark.svg \
        "$pkgdir/usr/share/icons/hicolor/scalable/apps/winsteam.svg"
    local size
    for size in 16 22 24 32 48 64 128 256; do
        if command -v rsvg-convert >/dev/null 2>&1; then
            install -dm755 "$pkgdir/usr/share/icons/hicolor/${size}x${size}/apps"
            rsvg-convert -w "$size" -h "$size" -o \
                "$pkgdir/usr/share/icons/hicolor/${size}x${size}/apps/winsteam.png" \
                winsteam-mark.svg
        fi
    done

    # The file names the per-user setup writes, so a user entry overrides this one.
    install -dm755 "$pkgdir/usr/share/applications"
    cat > "$pkgdir/usr/share/applications/winsteam-launcher.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=WinSteam
GenericName=Windows Steam Launcher
Comment=Per-game settings and launcher for the Windows Steam client
Exec=winsteam-launcher
Icon=winsteam
Terminal=false
StartupNotify=true
StartupWMClass=WinSteam
Categories=Game;
Keywords=steam;proton;wine;windows;overlay;wayland;gaming;
EOF
    cat > "$pkgdir/usr/share/applications/winsteam-url-handler.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=WinSteam URL Handler
GenericName=Steam Link Handler
Comment=Routes steam:// links to the Windows Steam client
Exec=winsteam-url-handler %u
Icon=winsteam
Terminal=false
NoDisplay=true
StartupNotify=false
MimeType=x-scheme-handler/steam;x-scheme-handler/steamlink;
Categories=Network;
EOF

    install -Dm644 LICENSE "$pkgdir/usr/share/licenses/$pkgname/LICENSE"
    install -Dm644 patches/data/d7vk-steam-overlay/LICENSE \
        "$pkgdir/usr/share/licenses/$pkgname/LICENSE.d7vk"
}
