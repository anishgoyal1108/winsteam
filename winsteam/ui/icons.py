"""Shared icon loading for the WinSteam windows.

One implementation rather than one per window: the launcher and the settings
dialog draw from the same icons/ directory, and an icon that renders in one
place should look identical in the other.

Every icon is authored with stroke="currentColor" on a 24x24 grid, so a single
file serves every state. The token is substituted for the wanted colour before
rendering, which is why there is no per-colour copy of anything.
"""
import os
from pathlib import Path

from PyQt6.QtCore import QByteArray, Qt
from PyQt6.QtGui import QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import QApplication, QAbstractButton, QHBoxLayout, QLabel, QWidget

from winsteam.env import env
from winsteam.ui.theme import color, current_theme, on_theme_applied


def _icons_dir():
    # env.home already honors WINSTEAM_HOME and falls back to this tree.
    return Path(env.home) / "icons"


_ICON_CACHE: dict[tuple[str, int, str | None], QIcon] = {}
_SYSTEM_ICON_CACHE: dict[str, QIcon] = {}


def system_icon(name: str) -> QIcon:
    """Load an icon from the desktop theme with installed-pack fallbacks."""
    if name in _SYSTEM_ICON_CACHE:
        return _SYSTEM_ICON_CACHE[name]

    icon: QIcon = QIcon.fromTheme(name)
    if icon.isNull():
        roots = (
            Path("/usr/share/icons/breeze-dark/actions/16"),
            Path("/usr/share/icons/breeze/actions/16"),
            Path("/usr/share/icons/Adwaita/symbolic/actions"),
        )
        filenames = (f"{name}.svg", f"{name}-symbolic.svg")
        for root in roots:
            for filename in filenames:
                path = root / filename
                if path.is_file():
                    icon = QIcon(str(path))
                    break
            if not icon.isNull():
                break

    _SYSTEM_ICON_CACHE[name] = icon
    return icon


def _rasterize(renderer, width, height):
    """Draw an SVG renderer onto a transparent pixmap at the screen's DPR."""
    screen = QApplication.primaryScreen()
    dpr = screen.devicePixelRatio() if screen else 1.0
    pixmap = QPixmap(round(width * dpr), round(height * dpr))
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer.render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(dpr)
    return pixmap


def svg_icon(name: str, size: int = 16, colour: str | None = None, *, role: str = "text") -> QIcon:
    """A QIcon from icons/<name>.svg, tinted.

    Every icon is drawn with stroke="currentColor", so one file serves every
    state: the token is substituted before rendering rather than keeping a
    separate file per colour.
    """
    colour = colour or color(role)
    key = (name, size, colour)
    if key in _ICON_CACHE:
        return _ICON_CACHE[key]
    path = _icons_dir() / f"{name}.svg"
    if not path.is_file():
        # Deliberately not cached: an asset installed after this call should
        # appear without a restart.
        return QIcon()
    try:
        from PyQt6.QtSvg import QSvgRenderer
        data = path.read_text().replace("currentColor", colour)
        r = QSvgRenderer(QByteArray(data.encode()))
        if not r.isValid():
            # A file that is there but is not usable markup. Cached like any
            # other answer, or a malformed asset is re-read and re-parsed on
            # every repaint of every widget asking for it; a palette change
            # clears the cache, which is when it is worth looking again.
            _ICON_CACHE[key] = QIcon()
            return _ICON_CACHE[key]
        pm = _rasterize(r, size, size)
        ic = QIcon(pm)
    except Exception:
        ic = QIcon()
    _ICON_CACHE[key] = ic
    return ic


def set_themed_icon(widget, name, size=16, role="text"):
    """Set an icon and remember its semantic role for live theme changes."""
    widget.setProperty("winsteam-icon-name", name)
    widget.setProperty("winsteam-icon-size", size)
    widget.setProperty("winsteam-icon-role", role)
    widget.setIcon(svg_icon(name, size, role=role))
    return widget


def set_themed_pixmap(label, name, size=16, role="text"):
    label.setProperty("winsteam-icon-name", name)
    label.setProperty("winsteam-icon-size", size)
    label.setProperty("winsteam-icon-role", role)
    label.setPixmap(svg_icon(name, size, role=role).pixmap(size, size))
    return label


def themed_svg_text(path: str | Path) -> str:
    """Substitute every role the active theme defines.

    A fixed subset silently left unknown tokens in the markup, where the
    renderer discards the fill without complaint and nothing looks wrong.
    """
    data = Path(path).read_text()
    for role, value in current_theme().colors.items():
        data = data.replace("{{" + role + "}}", value)
    return data


def themed_svg_pixmap(path: str | Path, *, height: int | None = None, width: int | None = None) -> QPixmap | None:
    """Rasterize a tokenized SVG using the active palette."""
    try:
        from PyQt6.QtSvg import QSvgRenderer
        renderer = QSvgRenderer(QByteArray(themed_svg_text(path).encode()))
        if not renderer.isValid():
            return None
        natural = renderer.defaultSize()
        if height is None and width is None:
            height, width = natural.height(), natural.width()
        elif width is None:
            assert height is not None
            width = round(height * natural.width() / natural.height())
        elif height is None:
            assert width is not None
            height = round(width * natural.height() / natural.width())
        return _rasterize(renderer, width, height)
    except (OSError, ValueError):
        return None


def set_themed_svg(label, path, *, height=None, width=None):
    label.setProperty("winsteam-svg-path", str(path))
    label.setProperty("winsteam-svg-height", height or 0)
    label.setProperty("winsteam-svg-width", width or 0)
    pixmap = themed_svg_pixmap(path, height=height, width=width)
    if pixmap is not None:
        label.setPixmap(pixmap)
    return pixmap


def themed_svg_icon(path, size=256):
    pixmap = themed_svg_pixmap(path, width=size, height=size)
    return QIcon(pixmap) if pixmap is not None else QIcon()


def refresh_themed_assets(root: "QApplication | QWidget") -> None:
    """Repaint registered icons and logos after a live palette change."""
    _ICON_CACHE.clear()
    widgets = (root.allWidgets() if isinstance(root, QApplication)
               # findChildren skips the widget itself, which is the one a
               # caller passing a single label means.
               else [root, *root.findChildren(QWidget)])
    for widget in widgets:
        name = widget.property("winsteam-icon-name")
        if name and isinstance(widget, QAbstractButton):
            size = int(widget.property("winsteam-icon-size") or 16)
            role = widget.property("winsteam-icon-role") or "text"
            widget.setIcon(svg_icon(name, size, role=role))
        elif name and isinstance(widget, QLabel):
            size = int(widget.property("winsteam-icon-size") or 16)
            role = widget.property("winsteam-icon-role") or "text"
            widget.setPixmap(svg_icon(name, size, role=role).pixmap(size, size))
        path = widget.property("winsteam-svg-path")
        if path and isinstance(widget, QLabel):
            height = int(widget.property("winsteam-svg-height") or 0) or None
            width = int(widget.property("winsteam-svg-width") or 0) or None
            pixmap = themed_svg_pixmap(path, height=height, width=width)
            if pixmap is not None:
                widget.setPixmap(pixmap)
    if isinstance(root, QApplication):
        app_icon_path = root.property("winsteam-app-icon-svg")
        if app_icon_path:
            root.setWindowIcon(themed_svg_icon(app_icon_path))


def icon_label(name: str, text: str, colour: str | None = None) -> QWidget:
    """A form-row label: icon then text, as one widget.

    QFormLayout takes a string or a widget for the label; a widget is the only
    way to put a real icon there rather than a character that happens to look
    like one.
    """
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(7)
    lay.addStretch(1)
    pic = QLabel()
    if colour is None:
        set_themed_pixmap(pic, name, 15)
    else:
        ic = svg_icon(name, 15, colour)
        if not ic.isNull():
            pic.setPixmap(ic.pixmap(15, 15))
    lay.addWidget(pic)
    lab = QLabel(text)
    lay.addWidget(lab)
    return w


on_theme_applied(refresh_themed_assets)
