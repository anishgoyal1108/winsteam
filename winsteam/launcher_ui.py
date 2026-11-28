"""Presentation-only pieces of the launcher window.

Kept out of winsteam_launcher.py for the same reason wizard_ui.py sits beside
the wizard: the widget-building and image helpers have no launcher state to
reach for, so separating them keeps the QMainWindow file to behaviour.
"""
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel

import winsteam.ui.art as art_module
from winsteam.ui.icons import svg_icon
from winsteam.ui.theme import set_tone


def art_icon(appid: str | int, w: int = 88, h: int = 41, dim: bool = False,
             warning: bool = False) -> QIcon | None:
    """List thumbnail, or None. Read straight from the Steam client's own
    image cache on disk, so it is instant and works offline."""
    try:
        p = art_module.art_path(appid, "header")
        if not p:
            return None
        pm = QPixmap(str(p))
        if pm.isNull():
            return None
        pm = pm.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatio,
                       Qt.TransformationMode.SmoothTransformation)
        if dim:
            # Darken and fade rather than grey out: keeps the art recognisable
            # while making "not runnable yet" obvious at a glance.
            faded = QPixmap(pm.size())
            faded.fill(Qt.GlobalColor.transparent)
            pt = QPainter(faded)
            pt.setOpacity(0.35)
            pt.drawPixmap(0, 0, pm)
            pt.end()
            pm = faded
        if warning:
            marker = svg_icon("warning", 18, role="warning").pixmap(18, 18)
            pt = QPainter(pm)
            pt.drawPixmap(max(0, pm.width() - 20), 2, marker)
            pt.end()
        return QIcon(pm)
    except Exception:
        return None


class Toast(QFrame):
    """A short-lived message in the corner of the window.

    Replaces the status bar, which spent most of its life empty and the rest
    showing text nobody was looking at. A toast appears where the eye already
    is, says one thing, and leaves.
    """

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("toast")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        self.label = QLabel("")
        self.label.setWordWrap(True)
        lay.addWidget(self.label)
        self.setVisible(False)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

    def show_message(self, text: str, msecs: int = 4000, kind: str = "info") -> None:
        set_tone(self, {"good": "success", "warn": "warning"}.get(kind, "info"))
        self.label.setText(text)
        self.adjustSize()
        self.setFixedWidth(min(420, max(220, self.sizeHint().width())))
        self.adjustSize()
        self.reposition()
        self.setVisible(True)
        self.raise_()
        self._timer.start(msecs)

    def reposition(self):
        par = self.parentWidget()
        if par is None:
            return
        margin = 18
        self.move(max(0, par.width() - self.width() - margin), margin)
