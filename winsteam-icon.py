#!/usr/bin/env python3
"""Install the WinSteam application icon into the user's icon theme.

The entries previously used the Steam icon, which made WinSteam
indistinguishable from Linux Steam in the application menu. The icon is the
mark alone, without the wordmark, which is illegible at panel sizes.

Both an SVG in hicolor/scalable/apps and fixed-size PNGs are installed: the
SVG is enough for Plasma and GNOME, but some panels and trays do not rasterise
SVG well and would fall back to a generic placeholder. Rendering prefers
rsvg-convert or Inkscape when present and otherwise uses Qt, which the
launcher already depends on.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

# Sizes a desktop actually asks for: panel and menu at the small end, dock and
# alt-tab in the middle, settings dialogs and Wayland toplevel icons at 256.
SIZES = [16, 22, 24, 32, 48, 64, 128, 256]

ICON_NAME = "winsteam"


def data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def source_svg() -> Path:
    return Path(__file__).resolve().parent / "winsteam-mark.svg"


def _render_external(svg: Path, png: Path, size: int) -> bool:
    """rsvg-convert or Inkscape, if either is installed."""
    if shutil.which("rsvg-convert"):
        r = subprocess.run(["rsvg-convert", "-w", str(size), "-h", str(size),
                            "-o", str(png), str(svg)], capture_output=True)
        if r.returncode == 0 and png.exists():
            return True
    if shutil.which("inkscape"):
        r = subprocess.run(["inkscape", str(svg), "--export-type=png",
                            f"--export-filename={png}",
                            f"--export-width={size}", f"--export-height={size}"],
                           capture_output=True)
        if r.returncode == 0 and png.exists():
            return True
    return False


def _render_qt(svg: Path, png: Path, size: int) -> bool:
    """Qt's SVG renderer. Present wherever the launcher runs."""
    try:
        from PyQt6.QtCore import QSize, Qt
        from PyQt6.QtGui import QGuiApplication, QImage, QPainter
        from PyQt6.QtSvg import QSvgRenderer
    except ImportError:
        return False
    # A QGuiApplication is needed before any painting happens; offscreen so this
    # works over ssh and in an install script with no display.
    if QGuiApplication.instance() is None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        _app = QGuiApplication([])          # noqa: F841  (kept alive by scope)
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


def install(verbose=True):
    """Returns (svg_installed, png_count, errors)."""
    svg = source_svg()
    errors = []
    if not svg.is_file():
        return False, 0, [f"{svg} is missing"]

    theme = data_home() / "icons" / "hicolor"
    scalable = theme / "scalable" / "apps"
    installed_svg = scalable / f"{ICON_NAME}.svg"
    try:
        from winsteam_icons import _themed_svg_text
        scalable.mkdir(parents=True, exist_ok=True)
        installed_svg.write_text(_themed_svg_text(svg))
        svg_ok = True
        if verbose:
            print(f"  installed {installed_svg}")
    except (ImportError, OSError) as e:
        svg_ok = False
        errors.append(f"could not install the SVG: {e}")

    made = 0
    for size in SIZES:
        d = theme / f"{size}x{size}" / "apps"
        png = d / f"{ICON_NAME}.png"
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            errors.append(f"{d}: {e.strerror}")
            continue
        if svg_ok and (
            _render_external(installed_svg, png, size)
            or _render_qt(installed_svg, png, size)
        ):
            made += 1
        else:
            errors.append(f"could not render {size}x{size}")
    if verbose and made:
        print(f"  rendered {made} PNG size(s) under {theme}")

    # Tell the desktop the theme changed. Both are best-effort: the icon is
    # already on disk and will be picked up on the next login regardless.
    if shutil.which("gtk-update-icon-cache"):
        subprocess.run(["gtk-update-icon-cache", "-f", "-t", str(theme)],
                       capture_output=True)
    if shutil.which("xdg-icon-resource"):
        subprocess.run(["xdg-icon-resource", "forceupdate"], capture_output=True)
    try:
        # Touching the theme root is what several loaders watch for.
        os.utime(theme, None)
    except OSError:
        pass

    return svg_ok, made, errors


def main():
    verbose = "--quiet" not in sys.argv
    svg_ok, made, errors = install(verbose=verbose)
    for e in errors:
        print(f"  warning: {e}", file=sys.stderr)
    if not svg_ok and not made:
        print("the application icon could not be installed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
