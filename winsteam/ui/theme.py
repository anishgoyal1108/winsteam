"""Adaptive, semantic colour themes for every WinSteam surface.

Widgets ask for roles such as ``accent`` or ``warning``.  Source colours live
only in this module, which keeps presentation code independent of a specific
palette and lets Qt's desktop palette remain the default.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from collections.abc import Callable, Mapping
from types import MappingProxyType

from PyQt6.QtCore import QObject
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication


THEME_DEFAULTS = {
    "WINSTEAM_THEME_MODE": "system",
    "WINSTEAM_THEME_PALETTE": "system",
    "WINSTEAM_THEME_ACCENT": "system",
    "WINSTEAM_HIGH_CONTRAST": "0",
}

THEME_MODES = (
    ("system", "Follow system"),
    ("light", "Light"),
    ("dark", "Dark"),
)

PALETTE_CHOICES = (
    ("system", "System colors"),
    ("rose-pine", "Rosé Pine"),
    ("catppuccin", "Catppuccin"),
    ("monochrome", "Monochrome"),
    ("winsteam", "WinSteam Classic"),
)

ACCENT_CHOICES = (
    ("system", "System accent"),
    ("rose", "Rose"),
    ("mauve", "Mauve"),
    ("blue", "Blue"),
    ("teal", "Teal"),
    ("green", "Green"),
    ("peach", "Peach"),
    ("red", "Red"),
)


_ACCENT_VALUES = frozenset(value for value, _label in ACCENT_CHOICES)
_MODE_VALUES = frozenset(value for value, _label in THEME_MODES)
_PALETTE_VALUES = frozenset(value for value, _label in PALETTE_CHOICES)


@dataclass(frozen=True)
class Theme:
    name: str
    mode: str
    colors: Mapping[str, str]

    def __post_init__(self):
        # Frozen means the fields cannot be rebound; the dict behind one could
        # still be written to, and it is handed out process-wide by
        # current_theme(), so one caller's edit would reach every widget.
        object.__setattr__(self, "colors", MappingProxyType(dict(self.colors)))

    def __getitem__(self, role):
        return self.colors[role]


# Canonical source palettes. Rosé Pine uses Dawn for light and Moon for dark.
# Catppuccin uses Latte for light and Mocha for dark, matching the selector
# combinations formerly documented by Jessica Journals.
_SOURCES = {
    ("rose-pine", "dark"): {
        "background": "#232136", "background_deep": "#191724",
        "surface": "#2a273f", "surface_alt": "#393552",
        "border": "#44415a", "border_strong": "#6e6a86",
        "text": "#e0def4", "text_strong": "#f4f0ff", "muted": "#908caa",
        "accent": "#c4a7e7", "rose": "#ea9a97", "mauve": "#c4a7e7",
        "blue": "#9ccfd8", "teal": "#9ccfd8", "green": "#3e8fb0",
        "peach": "#f6c177", "red": "#eb6f92", "warning": "#f6c177",
        "unknown": "#f6c177", "success": "#9ccfd8", "danger": "#eb6f92",
    },
    ("rose-pine", "light"): {
        "background": "#faf4ed", "background_deep": "#f2e9e1",
        "surface": "#fffaf3", "surface_alt": "#dfdad9",
        "border": "#cecacd", "border_strong": "#9893a5",
        "text": "#575279", "text_strong": "#29233d", "muted": "#797593",
        "accent": "#907aa9", "rose": "#d7827e", "mauve": "#907aa9",
        "blue": "#286983", "teal": "#56949f", "green": "#286983",
        "peach": "#ea9d34", "red": "#b4637a", "warning": "#9b5c00",
        "unknown": "#8a6500", "success": "#28775e", "danger": "#b42343",
    },
    ("catppuccin", "dark"): {
        "background": "#1e1e2e", "background_deep": "#11111b",
        "surface": "#181825", "surface_alt": "#313244",
        "border": "#45475a", "border_strong": "#6c7086",
        "text": "#cdd6f4", "text_strong": "#ffffff", "muted": "#a6adc8",
        "accent": "#cba6f7", "rose": "#f5e0dc", "mauve": "#cba6f7",
        "blue": "#89b4fa", "teal": "#94e2d5", "green": "#a6e3a1",
        "peach": "#fab387", "red": "#f38ba8", "warning": "#f9e2af",
        "unknown": "#f9e2af", "success": "#a6e3a1", "danger": "#f38ba8",
    },
    ("catppuccin", "light"): {
        "background": "#eff1f5", "background_deep": "#e6e9ef",
        "surface": "#ffffff", "surface_alt": "#dce0e8",
        "border": "#bcc0cc", "border_strong": "#8c8fa1",
        "text": "#4c4f69", "text_strong": "#202139", "muted": "#6c6f85",
        "accent": "#8839ef", "rose": "#dc8a78", "mauve": "#8839ef",
        "blue": "#1e66f5", "teal": "#179299", "green": "#408400",
        "peach": "#b95800", "red": "#d20f39", "warning": "#8c5b00",
        "unknown": "#806600", "success": "#287700", "danger": "#c0002f",
    },
    ("monochrome", "dark"): {
        "background": "#202020", "background_deep": "#101010",
        "surface": "#282828", "surface_alt": "#383838",
        "border": "#555555", "border_strong": "#888888",
        "text": "#e8e8e8", "text_strong": "#ffffff", "muted": "#b0b0b0",
        "accent": "#ffffff", "rose": "#dddddd", "mauve": "#cccccc",
        "blue": "#eeeeee", "teal": "#dddddd", "green": "#eeeeee",
        "peach": "#dddddd", "red": "#ffffff", "warning": "#ffffff",
        "unknown": "#dddddd", "success": "#ffffff", "danger": "#ffffff",
    },
    ("monochrome", "light"): {
        "background": "#f4f4f4", "background_deep": "#ffffff",
        "surface": "#ffffff", "surface_alt": "#dddddd",
        "border": "#aaaaaa", "border_strong": "#666666",
        "text": "#202020", "text_strong": "#000000", "muted": "#555555",
        "accent": "#000000", "rose": "#333333", "mauve": "#222222",
        "blue": "#111111", "teal": "#222222", "green": "#111111",
        "peach": "#333333", "red": "#000000", "warning": "#000000",
        "unknown": "#333333", "success": "#000000", "danger": "#000000",
    },
    ("winsteam", "dark"): {
        "background": "#1b2838", "background_deep": "#0f171e",
        "surface": "#16202d", "surface_alt": "#22303f",
        "border": "#2a475e", "border_strong": "#37546d",
        "text": "#c7d5e0", "text_strong": "#ffffff", "muted": "#8f98a0",
        "accent": "#66c0f4", "rose": "#d35d8c", "mauve": "#a970ff",
        "blue": "#66c0f4", "teal": "#5fd3bc", "green": "#75b022",
        "peach": "#f5a623", "red": "#da4453", "warning": "#ff8c1a",
        "unknown": "#e5c07b", "success": "#75b022", "danger": "#da4453",
    },
    ("winsteam", "light"): {
        "background": "#eef4f8", "background_deep": "#ffffff",
        "surface": "#ffffff", "surface_alt": "#dce8ef",
        "border": "#aabfcd", "border_strong": "#68869a",
        "text": "#243645", "text_strong": "#10202c", "muted": "#536b7a",
        "accent": "#086a9f", "rose": "#a63160", "mauve": "#6841a5",
        "blue": "#086a9f", "teal": "#08766b", "green": "#397500",
        "peach": "#a65c00", "red": "#b3263e", "warning": "#9a5200",
        "unknown": "#806300", "success": "#397500", "danger": "#b3263e",
    },
}

_active_theme: Theme | None = None
_system_palette: QPalette | None = None
_theme_config = dict(THEME_DEFAULTS)

# Callbacks run after a theme is applied. Registration keeps the dependency
# pointing downward: winsteam_icons subscribes instead of being imported here.
_theme_listeners: list[Callable[[QApplication], None]] = []


def on_theme_applied(callback: Callable[[QApplication], None]) -> None:
    """Run callback(app) after every apply_app_theme."""
    _theme_listeners.append(callback)


def theme_preferences(config: Mapping[str, str] | None = None) -> dict[str, str]:
    """The appearance settings, with anything unrecognised replaced.

    Every value is checked, not just the accent. The settings combos fall back
    to their first entry for a value they cannot show, so a rule that let one
    of the others through unchecked meant two answers for one stored setting,
    and Cancel could re-apply a value the window never presented.
    """
    values = dict(THEME_DEFAULTS)
    if config:
        values.update({key: str(config.get(key, default)) for key, default in values.items()})
    for key, allowed in (("WINSTEAM_THEME_MODE", _MODE_VALUES),
                         ("WINSTEAM_THEME_PALETTE", _PALETTE_VALUES),
                         ("WINSTEAM_THEME_ACCENT", _ACCENT_VALUES),
                         ("WINSTEAM_HIGH_CONTRAST", frozenset({"0", "1"}))):
        if values[key] not in allowed:
            values[key] = THEME_DEFAULTS[key]
    return values


def saved_theme_preferences() -> dict[str, str]:
    """Read only appearance keys from the config file."""
    # Deferred import: winsteam.env surveys the filesystem when first loaded,
    # and this runs before any window exists.
    from winsteam.env import load_config

    values = {key: value for key, value in load_config().items()
              if key in THEME_DEFAULTS}
    return theme_preferences(values)


def _hex(value) -> str:
    return QColor(value).name(QColor.NameFormat.HexRgb)


def _system_is_dark(palette: QPalette) -> bool:
    color = palette.color(QPalette.ColorRole.Window)
    return color.lightnessF() < 0.5


def _system_colors(palette: QPalette, mode: str) -> dict[str, str]:
    role = QPalette.ColorRole
    result = {
        "background": _hex(palette.color(role.Window)),
        "background_deep": _hex(palette.color(role.Base)),
        "surface": _hex(palette.color(role.Base)),
        "surface_alt": _hex(palette.color(role.AlternateBase)),
        "border": _hex(palette.color(role.Mid)),
        "border_strong": _hex(palette.color(role.Dark)),
        "text": _hex(palette.color(role.WindowText)),
        "text_strong": _hex(palette.color(role.Text)),
        # Secondary text, not disabled text. The Disabled group is deliberately
        # hard to read -- 1.6:1 with Qt's stock palette -- and this role is
        # used for live captions, placeholders and hints.
        "muted": _mix(_hex(palette.color(role.WindowText)),
                      _hex(palette.color(role.Window)), 0.35),
        "accent": _hex(palette.color(role.Highlight)),
        "blue": _hex(palette.color(role.Link)),
        "mauve": _hex(palette.color(role.LinkVisited)),
    }
    # The desktop's own palette decides the surfaces, so it has to decide the
    # status hues as well. Taking these from the requested mode instead put
    # dark-mode hues on a light desktop, at 2:1 against the background.
    fallback = _SOURCES[("winsteam", "dark" if _system_is_dark(palette) else "light")]
    for name in ("rose", "teal", "green", "peach", "red", "warning", "unknown", "success", "danger"):
        result[name] = fallback[name]
    return result


def _relative_luminance(value) -> float:
    """WCAG relative luminance, which is what contrast is measured from."""
    channels = []
    for component in QColor(value).getRgbF()[:3]:
        channels.append(component / 12.92 if component <= 0.04045
                        else ((component + 0.055) / 1.055) ** 2.4)
    red, green, blue = channels
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast_ratio(one, other) -> float:
    """Contrast between two colours, from 1:1 to 21:1."""
    first, second = _relative_luminance(one), _relative_luminance(other)
    lighter, darker = max(first, second), min(first, second)
    return (lighter + 0.05) / (darker + 0.05)


def _contrast_text(background) -> str:
    """Black or white, whichever is genuinely easier to read on this colour.

    HSL lightness picks the worse of the two for saturated colours: it puts
    white on the green accent at 2.6:1 where black would give 7.8:1, and it
    made "High contrast" lower the contrast of body text on a mid-grey
    desktop.
    """
    return ("#000000"
            if contrast_ratio("#000000", background)
            >= contrast_ratio("#ffffff", background)
            else "#ffffff")


def _readable(colour, background, toward, minimum: float) -> str:
    """`colour` moved toward `toward` until it clears `minimum` against the
    background, or as close as `toward` itself can get."""
    if contrast_ratio(colour, background) >= minimum:
        return _hex(colour)
    for step in range(1, 21):
        candidate = _mix(colour, toward, step / 20)
        if contrast_ratio(candidate, background) >= minimum:
            return _hex(candidate)
    return _hex(toward)


def _mix(left, right, amount: float) -> str:
    a, b = QColor(left), QColor(right)
    return QColor.fromRgbF(
        a.redF() * (1 - amount) + b.redF() * amount,
        a.greenF() * (1 - amount) + b.greenF() * amount,
        a.blueF() * (1 - amount) + b.blueF() * amount,
    ).name()


def resolve_theme(config: Mapping[str, str] | None = None,
                  system_palette: QPalette | None = None) -> Theme:
    preferences = theme_preferences(config)
    palette = QPalette(system_palette or _system_palette or QPalette())
    mode = preferences["WINSTEAM_THEME_MODE"]
    if mode not in {"light", "dark"}:
        mode = "dark" if _system_is_dark(palette) else "light"
    family = preferences["WINSTEAM_THEME_PALETTE"]
    if family == "system" or (family, mode) not in _SOURCES:
        colors = _system_colors(palette, mode)
        family = "system"
    else:
        colors = dict(_SOURCES[(family, mode)])

    accent_choice = preferences["WINSTEAM_THEME_ACCENT"]
    if accent_choice == "system":
        colors["accent"] = _hex(palette.color(QPalette.ColorRole.Highlight))
    elif accent_choice in colors:
        colors["accent"] = colors[accent_choice]

    colors["accent_text"] = _contrast_text(colors["accent"])
    colors["selection"] = colors["accent"]
    colors["selection_text"] = colors["accent_text"]
    # Secondary text has to clear the ordinary body-text minimum, and a
    # contour has to clear the non-text one, whatever the source palette says.
    colors["muted"] = _readable(colors["muted"], colors["background"],
                                colors["text"], 4.5)
    colors["border"] = _readable(colors["border"], colors["background"],
                                 colors["text"], 3.0)
    colors["border_strong"] = _readable(colors["border_strong"],
                                        colors["background"], colors["text"],
                                        3.0)
    colors["disabled"] = _mix(colors["muted"], colors["background"], 0.35)
    colors["hover"] = _mix(colors["surface_alt"], colors["accent"], 0.18)
    colors["warning_surface"] = _mix(colors["background"], colors["warning"], 0.16)
    colors["danger_surface"] = _mix(colors["background"], colors["danger"], 0.20)
    colors["success_surface"] = _mix(colors["background"], colors["success"], 0.16)

    if preferences["WINSTEAM_HIGH_CONTRAST"] == "1":
        colors["text"] = colors["text_strong"] = _contrast_text(colors["background"])
        colors["muted"] = _mix(colors["text"], colors["background"], 0.22)
        colors["disabled"] = _mix(colors["text"], colors["background"], 0.38)
        colors["border"] = colors["border_strong"] = colors["text"]
        colors["accent_text"] = _contrast_text(colors["accent"])
        colors["selection_text"] = colors["accent_text"]
    return Theme(family, mode, colors)


def current_theme() -> Theme:
    global _active_theme
    if _active_theme is None:
        _active_theme = resolve_theme()
    return _active_theme


def reset_theme() -> None:
    """Forget the resolved theme, the captured desktop palette and the saved
    preferences, so the next caller resolves from scratch."""
    global _active_theme, _system_palette, _theme_config
    _active_theme = None
    _system_palette = None
    _theme_config = dict(THEME_DEFAULTS)


def color(role: str) -> str:
    """Return the active semantic colour as a stylesheet-ready string."""
    return current_theme()[role]


def qcolor(role: str) -> QColor:
    return QColor(color(role))


def set_tone(widget, tone: str) -> None:
    """Apply a semantic state property and refresh its stylesheet."""
    widget.setProperty("tone", tone)
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def _qss(theme: Theme) -> str:
    c = theme.colors
    return f"""
QMainWindow, QDialog, QWidget#pane, QScrollArea, QStackedWidget {{ background: {c['background']}; }}
QWidget {{ color: {c['text']}; }}
QSplitter::handle {{ background: {c['border']}; width: 2px; }}
QScrollArea {{ border: none; }}
QScrollArea > QWidget > QWidget#pane {{ background: {c['background']}; }}
QTabWidget::pane {{ background: {c['background']}; border: 1px solid {c['border']}; border-radius: 4px; }}
QTabBar::tab {{ background: {c['surface_alt']}; color: {c['muted']}; border: 1px solid {c['border']}; border-bottom: none; padding: 6px 12px; margin-right: 2px; }}
QTabBar::tab:selected {{ background: {c['background']}; color: {c['text_strong']}; }}
QTabBar::tab:hover:!selected {{ background: {c['hover']}; color: {c['text_strong']}; }}
QLineEdit, QComboBox, QPlainTextEdit, QTextEdit, QTableWidget {{ background: {c['surface']}; color: {c['text']}; border: 1px solid {c['border']}; border-radius: 4px; padding: 5px; selection-background-color: {c['selection']}; selection-color: {c['selection_text']}; }}
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus, QTextEdit:focus {{ border: 1px solid {c['accent']}; }}
QLineEdit:disabled, QComboBox:disabled {{ background: {c['surface_alt']}; color: {c['disabled']}; }}
QComboBox::drop-down {{ border: none; width: 18px; }}
QComboBox QAbstractItemView {{ background: {c['surface']}; color: {c['text']}; border: 1px solid {c['border']}; outline: none; selection-background-color: {c['selection']}; selection-color: {c['selection_text']}; }}
QComboBox QAbstractItemView::item {{ color: {c['text']}; padding: 5px; }}
QComboBox QAbstractItemView::item:selected {{ background: {c['selection']}; color: {c['selection_text']}; }}
QListWidget {{ background: {c['surface']}; color: {c['text']}; border: 1px solid {c['border']}; border-radius: 4px; outline: none; }}
QListWidget::item {{ color: {c['text']}; padding: 5px 7px; border-radius: 4px; }}
QListWidget::item:selected {{ background: {c['selection']}; color: {c['selection_text']}; }}
QListWidget::item:hover:!selected {{ background: {c['hover']}; color: {c['text_strong']}; }}
QPushButton {{ background: {c['surface_alt']}; border: 1px solid {c['border_strong']}; border-radius: 4px; padding: 6px 14px; color: {c['text']}; }}
QPushButton:hover {{ background: {c['hover']}; border-color: {c['accent']}; color: {c['text_strong']}; }}
QPushButton:pressed {{ background: {c['accent']}; color: {c['accent_text']}; }}
QPushButton:disabled {{ color: {c['disabled']}; background: {c['surface_alt']}; border-color: {c['border']}; }}
QPushButton#accent, QPushButton#next {{ background: {c['accent']}; border-color: {c['accent']}; color: {c['accent_text']}; font-weight: bold; padding: 8px 20px; }}
QPushButton#accent:hover, QPushButton#next:hover {{ background: {c['hover']}; border-color: {c['accent']}; color: {c['text_strong']}; }}
QPushButton#accent:disabled, QPushButton#next:disabled {{ background: {c['surface_alt']}; border-color: {c['border']}; color: {c['disabled']}; }}
QPushButton#danger {{ background: {c['danger_surface']}; border-color: {c['danger']}; color: {c['text_strong']}; font-weight: bold; }}
QPushButton#danger:hover {{ background: {c['danger']}; color: {c['accent_text']}; }}
QPushButton#danger:disabled {{ background: {c['surface_alt']}; border-color: {c['border']}; color: {c['disabled']}; }}
QGroupBox {{ border: 1px solid {c['border']}; border-radius: 6px; margin-top: 9px; padding-top: 9px; font-weight: bold; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 5px; color: {c['accent']}; }}
QGroupBox QLabel, QGroupBox QCheckBox, QGroupBox QLineEdit, QGroupBox QComboBox, QGroupBox QListWidget, QGroupBox QPushButton {{ font-weight: normal; }}
QHeaderView::section {{ background: {c['surface_alt']}; color: {c['text']}; border: none; padding: 5px; }}
QTableWidget {{ gridline-color: {c['border']}; }}
QMenuBar {{ background: {c['background_deep']}; color: {c['text']}; }}
QMenuBar::item:selected {{ background: {c['hover']}; color: {c['text_strong']}; }}
QMenu {{ background: {c['background']}; color: {c['text']}; border: 1px solid {c['border']}; }}
QMenu::item {{ color: {c['text']}; padding: 5px 24px; }}
QMenu::item:selected {{ background: {c['selection']}; color: {c['selection_text']}; }}
QMenu::item:disabled, QCheckBox:disabled {{ color: {c['disabled']}; }}
QCheckBox::indicator {{ width: 15px; height: 15px; border: 1px solid {c['border']}; border-radius: 3px; background: {c['surface']}; }}
QCheckBox::indicator:checked {{ background: {c['accent']}; border-color: {c['accent']}; }}
QScrollBar:vertical {{ background: {c['surface']}; width: 11px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {c['border']}; border-radius: 5px; min-height: 26px; }}
QScrollBar::handle:vertical:hover {{ background: {c['accent']}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QLabel#title, QLabel[tone="strong"] {{ color: {c['text_strong']}; }}
QLabel#section, QLabel[tone="accent"] {{ color: {c['accent']}; font-weight: bold; }}
QLabel[tone="muted"] {{ color: {c['muted']}; }}
QLabel[tone="warning"], QCheckBox[tone="warning"] {{ color: {c['warning']}; }}
QLabel[tone="unknown"], QCheckBox[tone="unknown"] {{ color: {c['unknown']}; }}
QCheckBox[tone="inherited"] {{ color: {c['warning']}; }}
QCheckBox[tone="inherited"]::indicator:checked {{ background: {c['warning']}; border-color: {c['warning']}; }}
QLabel[tone="success"] {{ color: {c['success']}; }}
QPushButton[tone="accent"] {{ color: {c['accent']}; background: transparent; border: none; text-decoration: underline; }}
QComboBox[tone="warning"] {{ background: {c['warning_surface']}; border-color: {c['warning']}; }}
QWidget[tone="warning"] QLabel {{ color: {c['warning']}; background: transparent; }}
QFrame#toast {{ background: {c['surface_alt']}; border: 1px solid {c['accent']}; border-left: 4px solid {c['accent']}; border-radius: 6px; }}
QFrame#toast[tone="warning"] {{ background: {c['warning_surface']}; border-color: {c['warning']}; }}
QFrame#toast[tone="success"] {{ background: {c['success_surface']}; border-color: {c['success']}; }}
QWidget[tone="warning-banner"] {{ background: {c['warning_surface']}; border: 1px solid {c['warning']}; border-radius: 5px; }}
QWidget[tone="warning-banner"] QLabel {{ color: {c['text_strong']}; background: transparent; font-weight: bold; }}
"""


def _qt_palette(theme: Theme) -> QPalette:
    c, palette = theme.colors, QPalette()
    role = QPalette.ColorRole
    mapping = {
        role.Window: "background", role.WindowText: "text", role.Base: "surface",
        role.AlternateBase: "surface_alt", role.ToolTipBase: "surface",
        role.ToolTipText: "text", role.Text: "text", role.Button: "surface_alt",
        role.ButtonText: "text", role.BrightText: "text_strong",
        role.Highlight: "selection", role.HighlightedText: "selection_text",
        role.PlaceholderText: "muted", role.Link: "accent", role.LinkVisited: "mauve",
    }
    for qt_role, semantic_role in mapping.items():
        palette.setColor(qt_role, QColor(c[semantic_role]))
    palette.setColor(QPalette.ColorGroup.Disabled, role.Text, QColor(c["disabled"]))
    palette.setColor(QPalette.ColorGroup.Disabled, role.ButtonText, QColor(c["disabled"]))
    return palette


class _SystemThemeWatcher(QObject):
    def __init__(self, app):
        super().__init__(app)
        self.app = app

    def refresh(self, *_args):
        if _theme_config.get("WINSTEAM_THEME_MODE") == "system" or _theme_config.get("WINSTEAM_THEME_PALETTE") == "system":
            apply_app_theme(self.app, _theme_config, capture_system=True)


def apply_app_theme(app: QApplication, config: Mapping[str, str] | None = None, *,
                    capture_system: bool = False) -> Theme:
    """Resolve and apply a theme to widgets, popup windows, and themed SVGs."""
    global _active_theme, _system_palette, _theme_config
    if _system_palette is None or capture_system:
        if capture_system:
            style = app.style()
            assert style is not None
            base = style.standardPalette()
        else:
            base = app.palette()
        _system_palette = QPalette(base)
    if config is None:
        config = saved_theme_preferences()
    _theme_config = theme_preferences(config)
    _active_theme = resolve_theme(_theme_config, _system_palette)
    app.setPalette(_qt_palette(_active_theme))
    app.setStyleSheet(_qss(_active_theme))
    for listener in _theme_listeners:
        listener(app)
    if not hasattr(app, "_winsteam_theme_watcher"):
        watcher = _SystemThemeWatcher(app)
        hints = app.styleHints()
        if hints is not None and hasattr(hints, "colorSchemeChanged"):
            hints.colorSchemeChanged.connect(watcher.refresh)
        setattr(app, "_winsteam_theme_watcher", watcher)
    return _active_theme
