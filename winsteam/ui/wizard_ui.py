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
from winsteam.ui.theme import color as theme_color, set_tone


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

    def _tick(self):
        self._phase = (self._phase + 0.006) % 1.6
        self.update()

    def _sweeping(self):
        """Whether there is anything for the sweep to say right now.

        Started unconditionally in the constructor, it would wake the process
        60 times a second from the moment the dialog opens and carry on after
        the install has finished.
        """
        return self.isVisible() and (self._busy or 0.0 < self._value < 1.0)

    def _sync_sweep(self):
        if self._sweeping():
            if not self._timer.isActive():
                self._timer.start(16)             # ~60fps, cheap: one rect
        else:
            self._timer.stop()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_sweep()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._sync_sweep()

    def setValue(self, v):
        self._value = max(0.0, min(100.0, float(v))) / 100.0
        self._sync_sweep()
        self.update()

    def value(self):
        return self._value * 100.0

    def setBusy(self, on):
        self._busy = bool(on)
        self._sync_sweep()
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(self.rect())
        radius = r.height() / 2

        track = QPainterPath()
        track.addRoundedRect(r, radius, radius)
        p.fillPath(track, QColor(theme_color("surface_alt")))

        frac = 1.0 if self._busy else self._value
        if frac <= 0:
            return
        fill = QRectF(r.left(), r.top(), r.width() * frac, r.height())
        path = QPainterPath()
        path.addRoundedRect(fill, radius, radius)
        p.setClipPath(path)

        grad = QLinearGradient(fill.left(), 0, fill.right(), 0)
        if self._busy:
            grad.setColorAt(0.0, QColor(theme_color("border")))
            grad.setColorAt(1.0, QColor(theme_color("border")))
        else:
            grad.setColorAt(0.0, QColor(theme_color("accent")))
            grad.setColorAt(1.0, QColor(theme_color("success")))
        p.fillRect(fill, grad)

        # The sweep: a soft band travelling left to right, clipped to the fill.
        x = (self._phase - 0.3) * r.width()
        band = QLinearGradient(x, 0, x + r.width() * 0.3, 0)
        sheen = QColor(theme_color("text_strong"))
        sheen.setAlpha(0)
        band.setColorAt(0.0, sheen)
        sheen = QColor(theme_color("text_strong"))
        sheen.setAlpha(70)
        band.setColorAt(0.5, sheen)
        sheen = QColor(theme_color("text_strong"))
        sheen.setAlpha(0)
        band.setColorAt(1.0, sheen)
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

    def set_titles(self, titles) -> None:
        """Steps can disappear: the Flatpak page has no meaning on a native
        install, and a rail that lists it anyway is lying about the length."""
        for i, (dot, lab) in enumerate(self._labels):
            visible = i < len(titles)
            dot.parentWidget().setVisible(visible)
            if visible:
                lab.setText(titles[i])
        self.titles = list(titles)
        self.set_current(min(self.current, max(0, len(titles) - 1)))

    def set_current(self, idx) -> None:
        self.current = idx
        for i, (dot, lab) in enumerate(self._labels):
            if i >= len(self.titles):
                continue
            if i < idx:
                dot.setStyleSheet(_dot(theme_color("success"), 8))
                set_tone(lab, "muted")
            elif i == idx:
                dot.setStyleSheet(_dot(theme_color("accent"), 12))
                set_tone(lab, "strong")
            else:
                dot.setStyleSheet(_dot(theme_color("border"), 8))
                set_tone(lab, "muted")


def fade_in(widget, ms=260, dx=18) -> QParallelAnimationGroup:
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
    set_tone(lab, "strong")
    lab.setWordWrap(True)
    return lab


def body(text, colour=None, size=None) -> QLabel:
    lab = QLabel(text)
    lab.setWordWrap(True)
    semantic = next(
        (role for role in ("text", "muted", "accent", "success", "warning")
         if colour == theme_color(role)),
        None,
    ) if colour else None
    # One stylesheet, built once: a second setStyleSheet call replaces the
    # first, so a separate call for the size would throw the colour away.
    rules = []
    if semantic:
        set_tone(lab, semantic)
    elif colour:
        rules.append(f"color:{colour};")
    if size:
        rules.append(f"font-size:{size}pt;")
    if rules:
        lab.setStyleSheet("".join(rules))
    lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return lab


def wizard_qss() -> str:
    """Wizard-specific geometry without a second, fixed colour palette."""
    return """
QWidget#rail { background: palette(base); }
QWidget#page { background: transparent; }
QPushButton#next { font-weight: bold; padding: 9px 26px; }
QPushButton#back { padding: 9px 20px; }
QPushButton#copy { padding: 5px 12px; }
QPlainTextEdit, QTextEdit { font-family: monospace; }
"""


def __getattr__(name):
    """Keep concise semantic names available to wizard page composition."""
    roles = {
        "INK": "text", "DIM": "muted", "ACCENT": "accent",
        "GO": "success", "WARN": "warning",
    }
    if name in roles:
        return theme_color(roles[name])
    raise AttributeError(name)
