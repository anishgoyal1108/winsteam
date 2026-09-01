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
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QLabel, QWidget


def _icons_dir():
    base = os.environ.get("WINSTEAM_HOME")
    if base:
        return Path(base) / "icons"
    return Path(__file__).resolve().parent / "icons"


_ICON_CACHE = {}
_SYSTEM_ICON_CACHE = {}


def system_icon(name):
    """Load an icon from the desktop theme with installed-pack fallbacks."""
    if name in _SYSTEM_ICON_CACHE:
        return _SYSTEM_ICON_CACHE[name]

    icon = QIcon.fromTheme(name)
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


def svg_icon(name, size=16, colour="#c7d5e0"):
    """A QIcon from icons/<name>.svg, tinted.

    Every icon is drawn with stroke="currentColor", so one file serves every
    state: the token is substituted before rendering rather than keeping a
    separate file per colour.
    """
    key = (name, size, colour)
    if key in _ICON_CACHE:
        return _ICON_CACHE[key]
    path = _icons_dir() / f"{name}.svg"
    if not path.is_file():
        return QIcon()
    try:
        from PyQt6.QtSvg import QSvgRenderer
        data = path.read_text().replace("currentColor", colour)
        r = QSvgRenderer(QByteArray(data.encode()))
        if not r.isValid():
            return QIcon()
        scr = QApplication.primaryScreen()
        dpr = scr.devicePixelRatio() if scr else 1.0
        pm = QPixmap(int(size * dpr), int(size * dpr))
        pm.fill(Qt.GlobalColor.transparent)
        pt = QPainter(pm)
        pt.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r.render(pt)
        pt.end()
        pm.setDevicePixelRatio(dpr)
        ic = QIcon(pm)
    except Exception:
        ic = QIcon()
    _ICON_CACHE[key] = ic
    return ic


def icon_label(name, text, colour="#c7d5e0"):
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
    ic = svg_icon(name, 15, colour)
    if not ic.isNull():
        pic.setPixmap(ic.pixmap(15, 15))
    lay.addWidget(pic)
    lab = QLabel(text)
    lay.addWidget(lab)
    return w

