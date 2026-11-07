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
import tempfile
from pathlib import Path

from winsteam.pinned_archive import atomic_write

# Sizes a desktop actually asks for: panel and menu at the small end, dock and
# alt-tab in the middle, settings dialogs and Wayland toplevel icons at 256.
SIZES = [16, 22, 24, 32, 48, 64, 128, 256]

ICON_NAME = "winsteam"

# A converter that never returns must not take the installer with it, and the
# cache refresh runs on a desktop that may be busy.
RENDER_TIMEOUT = 60
REFRESH_TIMEOUT = 30

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def source_svg() -> Path:
    """The mark to install, from WINSTEAM_HOME when it is set.

    The same seam data_home() has: without one, the source is wherever this
    file happens to sit, which nothing outside a checkout can redirect.
    """
    base = os.environ.get("WINSTEAM_HOME")
    root = Path(base) if base else Path(__file__).resolve().parent
    return root / "winsteam-mark.svg"


def _looks_like_png(png: Path) -> bool:
    """Whether a rendered file is a PNG at all.

    A converter that exits 0 having written nothing useful, or that left an
    older file in place, otherwise counts as a rendered size.
    """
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


# The one QGuiApplication this process makes. Held at module level because Qt
# does not support creating a second one after the first is destroyed on every
# platform, and install() renders eight sizes in a row.
_QT_APP = None


def _qt_application():
    """The one Qt application object this process makes.

    Only one may exist at a time, and a widget cannot be created under a bare
    QGuiApplication, so the wider of the two is used wherever it is available.
    """
    from PyQt6.QtGui import QGuiApplication
    global _QT_APP
    existing = QGuiApplication.instance()
    if existing is not None:
        return existing
    # Offscreen so this works over ssh and in an install script with no
    # display.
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


def install(verbose=True):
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
    # The PNGs are rendered from the same artwork whether or not the scalable
    # directory could be written. Reading it back from there meant one
    # unwritable folder cost all eight sizes, and said so eight times.
    with tempfile.TemporaryDirectory() as staging:
        if svg_ok:
            artwork = installed_svg
        elif themed is not None:
            artwork = Path(staging) / f"{ICON_NAME}.svg"
            atomic_write(artwork, themed.encode())
        else:
            artwork = None
        for size in SIZES if artwork is not None else []:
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

    # Tell the desktop the theme changed. Both are best-effort: the icon is
    # already on disk and will be picked up on the next login regardless.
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
    # Both halves have to land. The PNG sizes exist for the panels that do not
    # rasterise SVG well, so an install with none of them is the case they
    # were added for, and reporting success hides it.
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
