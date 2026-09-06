import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication

from winsteam_icons import _themed_svg_text
from winsteam_settings_ui import ThemeSection
from winsteam_theme import (
    ACCENT_CHOICES,
    PALETTE_CHOICES,
    THEME_MODES,
    resolve_theme,
    theme_preferences,
)


def _luminance(value):
    channels = []
    for component in QColor(value).getRgbF()[:3]:
        channels.append(
            component / 12.92
            if component <= 0.04045
            else ((component + 0.055) / 1.055) ** 2.4
        )
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _contrast(left, right):
    lighter, darker = sorted((_luminance(left), _luminance(right)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def test_theme_defaults_follow_system():
    preferences = theme_preferences()
    assert preferences["WINSTEAM_THEME_MODE"] == "system"
    assert preferences["WINSTEAM_THEME_PALETTE"] == "system"
    assert preferences["WINSTEAM_THEME_ACCENT"] == "system"
    assert preferences["WINSTEAM_HIGH_CONTRAST"] == "0"


def test_appearance_controls_round_trip_saved_values():
    app = QApplication.instance() or QApplication([])
    section = ThemeSection({
        "WINSTEAM_THEME_MODE": "dark",
        "WINSTEAM_THEME_PALETTE": "rose-pine",
        "WINSTEAM_THEME_ACCENT": "rose",
        "WINSTEAM_HIGH_CONTRAST": "1",
    })
    assert app is not None
    assert section.values() == {
        "WINSTEAM_THEME_MODE": "dark",
        "WINSTEAM_THEME_PALETTE": "rose-pine",
        "WINSTEAM_THEME_ACCENT": "rose",
        "WINSTEAM_HIGH_CONTRAST": "1",
    }


def test_every_palette_resolves_in_light_and_dark_modes():
    required = {
        "background", "surface", "border", "text", "text_strong", "muted",
        "accent", "accent_text", "warning", "unknown", "success", "danger",
    }
    for family, _label in PALETTE_CHOICES:
        for mode, _label in THEME_MODES:
            if mode == "system":
                continue
            for accent, _label in ACCENT_CHOICES:
                theme = resolve_theme({
                    "WINSTEAM_THEME_MODE": mode,
                    "WINSTEAM_THEME_PALETTE": family,
                    "WINSTEAM_THEME_ACCENT": accent,
                }, QPalette())
                assert required <= theme.colors.keys()
                assert all(QColor(theme.colors[role]).isValid() for role in required)


def test_high_contrast_text_meets_enhanced_contrast_target():
    for family, _label in PALETTE_CHOICES:
        for mode in ("light", "dark"):
            theme = resolve_theme({
                "WINSTEAM_THEME_MODE": mode,
                "WINSTEAM_THEME_PALETTE": family,
                "WINSTEAM_HIGH_CONTRAST": "1",
            }, QPalette())
            assert _contrast(theme["text"], theme["background"]) >= 7


def test_logo_templates_use_only_semantic_colors():
    root = Path(__file__).resolve().parents[1]
    for filename in ("winsteam-logo.svg", "winsteam-mark.svg"):
        source = (root / filename).read_text()
        assert "#badge" in source
        rendered = _themed_svg_text(root / filename)
        assert "{{" not in rendered
        assert "}}" not in rendered
