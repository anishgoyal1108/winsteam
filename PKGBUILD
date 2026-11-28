# Maintainer: WinSteam
pkgname=winsteam
pkgver=0.2.0
pkgrel=1
pkgdesc="Run the Windows Steam client under a patched Proton build so the Steam overlay and Steam Input work on Wayland"
arch=('any')
url="https://github.com/anishgoyal1108/winsteam"
license=('MIT')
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
)
optdepends=(
    'flatpak: when Steam itself is installed as a Flatpak'
    'librsvg: faster application icon rendering at install time'
    'gamemode: per-game gamemoderun support'
    'mangohud: per-game performance overlay'
    'kscreen: HDR output switching on KDE Plasma'
)
makedepends=('librsvg')
options=('!strip' '!debug')

# Built from the working tree this PKGBUILD sits in, so there is nothing to
# download and no checksum to keep in step with the sources.
source=()
sha256sums=()

# Everything that makes up the tool. The scripts locate their siblings through
# WINSTEAM_HOME, so they all have to land in one directory.
_libdir=/usr/lib/winsteam

# Commands worth exposing on PATH. The rest are internal helpers that the tool
# calls through WINSTEAM_HOME and that nobody runs by hand.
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

    # Explicit, so a stray script at the root cannot ship by accident.
    # vet-launch-args.sh stays out on purpose: it is a developer diagnostic.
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

    # The winsteam/ package the entry points import, mirroring the patches loop.
    while IFS= read -r -d '' f; do
        install -Dm644 "$f" "$pkgdir$_libdir/$f"
    done < <(find winsteam -type f -name '*.py' ! -path '*/__pycache__/*' -print0)
    for f in *.svg; do
        [ -e "$f" ] || continue
        install -Dm644 "$f" "$pkgdir$_libdir/$f"
    done

    # Data the scripts read at run time, including the auto-discovered patch
    # modules and their payloads. Documentation (*.md) and the source form of
    # the patches (patches/source) are not read by anything and stay out.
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

    # Wrappers rather than symlinks: the shell scripts work out where they live
    # from $0, which for a symlink in /usr/bin resolves to /usr/bin and not to
    # the directory holding the rest of the tool.
    install -dm755 "$pkgdir/usr/bin"
    local entry name target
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

    # The application icon is the mark on its own, without the wordmark, which
    # is illegible at the sizes a panel actually draws.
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

    # Same file names the per-user setup writes, so a user-level entry cleanly
    # overrides this one instead of appearing twice in the menu.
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

    if [ -f LICENSE ]; then
        install -Dm644 LICENSE "$pkgdir/usr/share/licenses/$pkgname/LICENSE"
    fi
}
