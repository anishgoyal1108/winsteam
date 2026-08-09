"""Presentation pieces for the first-run wizard.

The installer is the first thing anyone sees, and a stack of grey group boxes
says nothing about what the program is for. This keeps the visual language the
rest of the app already commits to -- the Steam-derived palette, the monoline
icon set, the WinSteam mark -- and adds the two things a guided flow needs that
plain Qt widgets do not provide: a progress bar with actual motion, and page
transitions that make "next" feel like forward movement rather than a redraw.

Nothing here knows what a step contains; it only knows how to present one.
"""
from PyQt6.QtCore import (
    QEasingCurve, QPropertyAnimation, QRectF, QParallelAnimationGroup, Qt,
    QTimer,
)
from PyQt6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath
from PyQt6.QtWidgets import (QGraphicsOpacityEffect, QHBoxLayout, QLabel,
                             QSizePolicy, QVBoxLayout, QWidget)

# The palette the rest of the application already uses.
BG = "#1b2838"
BG_DEEP = "#0f171e"
INK = "#c7d5e0"
DIM = "#7d8b99"
ACCENT = "#66c0f4"
GO = "#75b022"
WARN = "#ff8c1a"


class Sheen(QWidget):
    """A progress bar with a light sweeping across it.

    Two states matter during an install and a plain bar only shows one: a
    percentage when the work reports progress, and "still going" when it does
    not. The sweep runs in both, so a long download never looks like a freeze.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(8)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._value = 0.0
        self._phase = 0.0
        self._busy = False
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(16)                     # ~60fps, cheap: one rect

    def _tick(self):
        self._phase = (self._phase + 0.006) % 1.6
        self.update()

    def setValue(self, v):
        self._value = max(0.0, min(100.0, float(v))) / 100.0
        self.update()

    def value(self):
        return self._value * 100.0

    def setBusy(self, on):
        self._busy = bool(on)
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(self.rect())
        radius = r.height() / 2

        track = QPainterPath()
        track.addRoundedRect(r, radius, radius)
        p.fillPath(track, QColor("#22303f"))

        frac = 1.0 if self._busy else self._value
        if frac <= 0:
            return
        fill = QRectF(r.left(), r.top(), r.width() * frac, r.height())
        path = QPainterPath()
        path.addRoundedRect(fill, radius, radius)
        p.setClipPath(path)

        grad = QLinearGradient(fill.left(), 0, fill.right(), 0)
        if self._busy:
            grad.setColorAt(0.0, QColor("#2a475e"))
            grad.setColorAt(1.0, QColor("#2a475e"))
        else:
            grad.setColorAt(0.0, QColor(ACCENT))
            grad.setColorAt(1.0, QColor(GO))
        p.fillRect(fill, grad)

        # The sweep: a soft band travelling left to right, clipped to the fill.
        x = (self._phase - 0.3) * r.width()
        band = QLinearGradient(x, 0, x + r.width() * 0.3, 0)
        band.setColorAt(0.0, QColor(255, 255, 255, 0))
        band.setColorAt(0.5, QColor(255, 255, 255, 70))
        band.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(fill, band)
        p.end()


def _dot(colour, diameter):
    """A filled circle drawn by the stylesheet inside the 20px dot cell.

    Drawn rather than written as a bullet character so the rail does not depend
    on the font having that glyph.
    """
    inset = (20 - diameter) // 2
    return (f"background:{colour}; border-radius:{diameter // 2}px; "
            f"margin:{inset}px;")


class StepRail(QWidget):
    """The vertical list of steps, with the current one lit.

    Shown throughout so the flow always answers "how much is left", which is
    the question a first-time installer most often leaves unanswered.
    """

    def __init__(self, titles, parent=None):
        super().__init__(parent)
        self.titles = list(titles)
        self.current = 0
        self.setFixedWidth(212)
        self._labels = []
        v = QVBoxLayout(self)
        v.setContentsMargins(18, 8, 8, 8)
        v.setSpacing(2)
        for i, t in enumerate(self.titles):
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 5, 0, 5)
            h.setSpacing(11)
            dot = QLabel()
            dot.setFixedSize(20, 20)
            lab = QLabel(t)
            lab.setWordWrap(True)
            h.addWidget(dot)
            h.addWidget(lab, 1)
            v.addWidget(row)
            self._labels.append((dot, lab))
        v.addStretch(1)
        self.set_current(0)

    def set_titles(self, titles):
        """Steps can disappear: the Flatpak page has no meaning on a native
        install, and a rail that lists it anyway is lying about the length."""
        for i, (dot, lab) in enumerate(self._labels):
            visible = i < len(titles)
            dot.parentWidget().setVisible(visible)
            if visible:
                lab.setText(titles[i])
        self.titles = list(titles)
        self.set_current(min(self.current, max(0, len(titles) - 1)))

    def set_current(self, idx):
        self.current = idx
        for i, (dot, lab) in enumerate(self._labels):
            if i >= len(self.titles):
                continue
            if i < idx:
                dot.setStyleSheet(_dot(GO, 8))
                lab.setStyleSheet(f"color:{DIM};")
            elif i == idx:
                dot.setStyleSheet(_dot(ACCENT, 12))
                lab.setStyleSheet("color:#ffffff; font-weight:bold;")
            else:
                dot.setStyleSheet(_dot("#33414f", 8))
                lab.setStyleSheet(f"color:{DIM};")


def fade_in(widget, ms=260, dx=18):
    """Slide-and-fade a page in. Returns the animation group so the caller can
    keep a reference; without one Qt garbage-collects it mid-flight and the
    widget is left at whatever opacity it had reached."""
    eff = QGraphicsOpacityEffect(widget)
    widget.setGraphicsEffect(eff)
    eff.setOpacity(0.0)

    fade = QPropertyAnimation(eff, b"opacity", widget)
    fade.setDuration(ms)
    fade.setStartValue(0.0)
    fade.setEndValue(1.0)
    fade.setEasingCurve(QEasingCurve.Type.OutCubic)

    geo = widget.geometry()
    slide = QPropertyAnimation(widget, b"geometry", widget)
    slide.setDuration(ms)
    slide.setStartValue(geo.translated(dx, 0))
    slide.setEndValue(geo)
    slide.setEasingCurve(QEasingCurve.Type.OutCubic)

    group = QParallelAnimationGroup(widget)
    group.addAnimation(fade)
    group.addAnimation(slide)
    group.start()
    return group


def heading(text, size=21):
    lab = QLabel(text)
    f = QFont()
    f.setPointSize(size)
    f.setBold(True)
    lab.setFont(f)
    lab.setStyleSheet("color:#ffffff;")
    lab.setWordWrap(True)
    return lab


def body(text, colour=INK, size=None):
    lab = QLabel(text)
    lab.setWordWrap(True)
    lab.setStyleSheet(f"color:{colour};" + (f"font-size:{size}pt;" if size else ""))
    lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return lab


WIZARD_QSS = f"""
QDialog {{ background: {BG}; }}
QWidget#rail {{ background: {BG_DEEP}; }}
QWidget#page {{ background: transparent; }}
QLabel {{ color: {INK}; }}
QPushButton#next {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                                stop:0 #75b022, stop:1 #588a1b);
    border: none; border-radius: 5px; color: #ffffff;
    font-weight: bold; padding: 9px 26px;
}}
QPushButton#next:hover {{ background: #8ed629; }}
QPushButton#next:disabled {{ background: #3a463a; color: #7f8c7f; }}
QPushButton#back {{
    background: transparent; border: 1px solid #2a475e; border-radius: 5px;
    color: {INK}; padding: 9px 20px;
}}
QPushButton#back:hover {{ border-color: {ACCENT}; color: #ffffff; }}
QPushButton#copy {{
    background: #2a475e; border: 1px solid #37546d; border-radius: 4px;
    color: {INK}; padding: 5px 12px;
}}
QPushButton#copy:hover {{ border-color: {ACCENT}; color: #ffffff; }}
QPlainTextEdit, QTextEdit {{
    background: #10171e; border: 1px solid #2a475e; border-radius: 5px;
    color: #9fb4c7; font-family: monospace;
}}
QCheckBox {{ color: {INK}; }}
QCheckBox::indicator {{
    width: 16px; height: 16px; border: 1px solid #2a475e;
    border-radius: 3px; background: #16202d;
}}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
QComboBox, QLineEdit, QListWidget {{
    background: #16202d; border: 1px solid #2a475e; border-radius: 5px;
    padding: 6px; color: {INK};
}}
QComboBox:focus, QLineEdit:focus {{ border-color: {ACCENT}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; }}
QScrollBar::handle:vertical {{ background: #2a475e; border-radius: 5px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
"""
