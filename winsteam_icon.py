#!/usr/bin/env python3
"""Install the WinSteam application icon into the user's icon theme, as SVG and sized PNGs."""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from winsteam.env import env
from winsteam.atomicfile import atomic_write

# The sizes a desktop asks for, from panel and menu up to Wayland toplevel icons.
SIZES = [16, 22, 24, 32, 48, 64, 128, 256]

ICON_NAME = "winsteam"

# A converter or cache refresh that never returns must not take the installer with it.
RENDER_TIMEOUT = 60
REFRESH_TIMEOUT = 30

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def source_svg() -> Path:
    """The mark to install, from the tree WinSteam resolved."""
    return env.home / "winsteam-mark.svg"


def _looks_like_png(png: Path) -> bool:
    """Whether a rendered file is a PNG at all, as a converter can exit 0 without writing one."""
    try:
        with open(png, "rb") as handle:
            return handle.read(len(PNG_SIGNATURE)) == PNG_SIGNATURE
    except OSError:
        return False


def _run(argv, timeout):
    """A converter run that cannot hang the installer."""
    try:
        return subprocess.run(argv, capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None


def _render_external(svg: Path, png: Path, size: int) -> bool:
    """rsvg-convert or Inkscape, if either is installed."""
    if shutil.which("rsvg-convert"):
        r = _run(["rsvg-convert", "-w", str(size), "-h", str(size),
                  "-o", str(png), str(svg)], RENDER_TIMEOUT)
        if r is not None and r.returncode == 0 and _looks_like_png(png):
            return True
    if shutil.which("inkscape"):
        r = _run(["inkscape", str(svg), "--export-type=png",
                  f"--export-filename={png}",
                  f"--export-width={size}", f"--export-height={size}"],
                 RENDER_TIMEOUT)
        if r is not None and r.returncode == 0 and _looks_like_png(png):
            return True
    return False


# Held at module level: Qt does not support making a second application after the first.
_QT_APP = None


def _qt_application():
    """The one Qt application object this process makes, a QApplication where available."""
    from PyQt6.QtGui import QGuiApplication
    global _QT_APP
    existing = QGuiApplication.instance()
    if existing is not None:
        return existing
    # Offscreen so this works over ssh and in an install script with no display.
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from PyQt6.QtWidgets import QApplication
    except ImportError:
        _QT_APP = QGuiApplication([])
    else:
        _QT_APP = QApplication([])
    return _QT_APP


def _render_qt(svg: Path, png: Path, size: int) -> bool:
    """Qt's SVG renderer. Present wherever the launcher runs."""
    try:
        from PyQt6.QtCore import QSize, Qt
        from PyQt6.QtGui import QImage, QPainter
        from PyQt6.QtSvg import QSvgRenderer
    except ImportError:
        return False
    _qt_application()
    try:
        r = QSvgRenderer(str(svg))
        if not r.isValid():
            return False
        img = QImage(QSize(size, size), QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        r.render(p)
        p.end()
        return bool(img.save(str(png), "PNG"))
    except Exception:
        return False


def install(verbose=True) -> tuple[bool, int, list[str]]:
    """Returns (svg_installed, png_count, errors)."""
    svg = source_svg()
    errors = []
    if not svg.is_file():
        return False, 0, [f"{svg} is missing"]

    theme = data_home() / "icons" / "hicolor"
    scalable = theme / "scalable" / "apps"
    installed_svg = scalable / f"{ICON_NAME}.svg"
    themed = None
    try:
        from winsteam.ui.icons import themed_svg_text
        themed = themed_svg_text(svg)
    except (ImportError, OSError) as e:
        errors.append(f"could not prepare the SVG: {e}")

    svg_ok = False
    if themed is not None:
        try:
            scalable.mkdir(parents=True, exist_ok=True)
            atomic_write(installed_svg, themed.encode())
            svg_ok = True
            if verbose:
                print(f"  installed {installed_svg}")
        except OSError as e:
            errors.append(f"could not install the SVG: {e}")

    made = 0
    # The PNGs are rendered from the same artwork whether or not the SVG could be installed.
    with tempfile.TemporaryDirectory() as staging:
        if svg_ok:
            artwork = installed_svg
        elif themed is not None:
            artwork = Path(staging) / f"{ICON_NAME}.svg"
            atomic_write(artwork, themed.encode())
        else:
            artwork = None
        if artwork is not None:
            for size in SIZES:
                d = theme / f"{size}x{size}" / "apps"
                png = d / f"{ICON_NAME}.png"
                try:
                    d.mkdir(parents=True, exist_ok=True)
                except OSError as e:
                    errors.append(f"{d}: {e.strerror}")
                    continue
                if (_render_external(artwork, png, size)
                        or _render_qt(artwork, png, size)):
                    made += 1
                else:
                    errors.append(f"could not render {size}x{size}")
    if verbose and made:
        print(f"  rendered {made} PNG size(s) under {theme}")

    # Tell the desktop the theme changed; best-effort, as the icon is already on disk.
    if shutil.which("gtk-update-icon-cache"):
        _run(["gtk-update-icon-cache", "-f", "-t", str(theme)], REFRESH_TIMEOUT)
    if shutil.which("xdg-icon-resource"):
        _run(["xdg-icon-resource", "forceupdate"], REFRESH_TIMEOUT)
    try:
        # Touching the theme root is what several loaders watch for.
        os.utime(theme, None)
    except OSError:
        pass

    return svg_ok, made, errors


def main(argv: list[str]) -> int:
    verbose = "--quiet" not in argv
    svg_ok, made, errors = install(verbose=verbose)
    for e in errors:
        print(f"  warning: {e}", file=sys.stderr)
    # Both halves have to land: the PNG sizes are for panels that do not rasterise SVG well.
    if not svg_ok:
        print("the application icon could not be installed", file=sys.stderr)
        return 1
    if not made:
        print("the application icon was installed with no PNG sizes at all",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
