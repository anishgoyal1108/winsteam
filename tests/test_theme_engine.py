"""Behavioural tests for the semantic theme engine.

These exercise the parts of :mod:`winsteam.ui.theme` that turn a resolved theme
into something Qt can consume -- the stylesheet builder and the QPalette
mapping -- plus the module level state that the application mutates at
startup and the appearance keys read straight off disk.
"""
import os
import re
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication, QLabel

import winsteam.ui.theme
from winsteam.ui.theme import (
    ACCENT_CHOICES,
    PALETTE_CHOICES,
    THEME_DEFAULTS,
    THEME_MODES,
    Theme,
    apply_app_theme,
    color,
    current_theme,
    qcolor,
    resolve_theme,
    saved_theme_preferences,
    set_tone,
    theme_preferences,
)


NAMED_PALETTES = tuple(
    value for value, _label in PALETTE_CHOICES if value != "system"
)
CONCRETE_MODES = tuple(value for value, _label in THEME_MODES if value != "system")
ACCENT_VALUES = tuple(value for value, _label in ACCENT_CHOICES)

# Roles every surface in the application is allowed to ask for.  A theme that
# omits one of these makes the stylesheet builder raise, so the list doubles as
# the contract between the theme engine and every widget module.
SEMANTIC_ROLES = (
    "background", "background_deep", "surface", "surface_alt", "border",
    "border_strong", "text", "text_strong", "muted", "accent", "accent_text",
    "selection", "selection_text", "disabled", "hover", "warning",
    "warning_surface", "unknown", "success", "success_surface", "danger",
    "danger_surface", "rose", "mauve", "blue", "teal", "green", "peach", "red",
)


def _relative_luminance(value):
    channels = []
    for component in QColor(value).getRgbF()[:3]:
        channels.append(
            component / 12.92
            if component <= 0.04045
            else ((component + 0.055) / 1.055) ** 2.4
        )
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def contrast_ratio(left, right):
    lighter, darker = sorted(
        (_relative_luminance(left), _relative_luminance(right)), reverse=True
    )
    return (lighter + 0.05) / (darker + 0.05)


def palette_with(window, text=None):
    """A QPalette pinned to known colours so tests never read the desktop."""
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(window))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(text or "#101010"))
    return palette


LIGHT_SYSTEM = palette_with("#f2f2f2", "#101010")
DARK_SYSTEM = palette_with("#1a1a1a", "#f0f0f0")


class ThemeStateTestCase(unittest.TestCase):
    """Base class that quarantines the theme module's global state."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        saved = (
            winsteam.ui.theme._active_theme,
            winsteam.ui.theme._system_palette,
            dict(winsteam.ui.theme._theme_config),
        )
        self.addCleanup(self._restore_theme_globals, saved)

    def _restore_theme_globals(self, saved):
        active, system_palette, config = saved
        winsteam.ui.theme._active_theme = active
        winsteam.ui.theme._system_palette = system_palette
        winsteam.ui.theme._theme_config = config

    def set_env(self, **values):
        for key, value in values.items():
            self.addCleanup(self._restore_env, key, os.environ.get(key))
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    @staticmethod
    def _restore_env(key, previous):
        if previous is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = previous

    def temp_dir(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return Path(directory.name)

    def every_theme(self, palettes=PALETTE_CHOICES, accents=ACCENT_CHOICES,
                    high_contrast=("0", "1"), system_palette=LIGHT_SYSTEM):
        for family in (p[0] if isinstance(p, tuple) else p for p in palettes):
            for mode in CONCRETE_MODES:
                for accent in (a[0] if isinstance(a, tuple) else a
                               for a in accents):
                    for contrast in high_contrast:
                        yield resolve_theme({
                            "WINSTEAM_THEME_MODE": mode,
                            "WINSTEAM_THEME_PALETTE": family,
                            "WINSTEAM_THEME_ACCENT": accent,
                            "WINSTEAM_HIGH_CONTRAST": contrast,
                        }, system_palette)


class ThemeResolutionTests(ThemeStateTestCase):
    def test_every_theme_supplies_every_semantic_role(self):
        # Widgets index a theme by role name; a missing role is a KeyError at
        # paint time rather than a visual glitch, so the whole vocabulary has
        # to be present for every combination the settings panel can produce.
        for theme in self.every_theme():
            for role in SEMANTIC_ROLES:
                with self.subTest(theme=theme.name, mode=theme.mode, role=role):
                    self.assertIn(role, theme.colors)
                    self.assertTrue(QColor(theme[role]).isValid())

    def test_resolution_is_pure_and_repeatable(self):
        config = {
            "WINSTEAM_THEME_MODE": "dark",
            "WINSTEAM_THEME_PALETTE": "catppuccin",
            "WINSTEAM_THEME_ACCENT": "peach",
        }
        original_config = dict(config)
        palette = palette_with("#123456")
        first = resolve_theme(config, palette)
        second = resolve_theme(config, palette)

        self.assertEqual(first.colors, second.colors)
        self.assertIsNot(first, second)
        self.assertEqual(config, original_config)
        self.assertEqual(
            palette.color(QPalette.ColorRole.Window).name(), "#123456"
        )

    def test_resolution_does_not_touch_module_state(self):
        winsteam.ui.theme._active_theme = None
        winsteam.ui.theme._system_palette = None
        resolve_theme({"WINSTEAM_THEME_PALETTE": "monochrome"}, DARK_SYSTEM)

        self.assertIsNone(winsteam.ui.theme._active_theme)
        self.assertIsNone(winsteam.ui.theme._system_palette)

    def test_resolution_does_not_edit_the_shipped_source_palettes(self):
        # resolve_theme adds derived roles such as hover and accent_text; if it
        # wrote them back into the source tables the second caller would see a
        # palette contaminated by the first caller's accent choice.
        before = {key: dict(value) for key, value in winsteam.ui.theme._SOURCES.items()}
        for _theme in self.every_theme():
            pass
        self.assertEqual(before, winsteam.ui.theme._SOURCES)

    def test_named_palettes_report_the_family_and_mode_they_resolved_to(self):
        for family in NAMED_PALETTES:
            for mode in CONCRETE_MODES:
                theme = resolve_theme({
                    "WINSTEAM_THEME_PALETTE": family,
                    "WINSTEAM_THEME_MODE": mode,
                }, LIGHT_SYSTEM)
                self.assertEqual((theme.name, theme.mode), (family, mode))

    def test_retired_palette_and_mode_names_fall_back_to_system(self):
        # Old configs may still name a palette that has since been dropped.
        # Startup has to survive that rather than raise.
        theme = resolve_theme({
            "WINSTEAM_THEME_PALETTE": "gruvbox",
            "WINSTEAM_THEME_MODE": "sepia",
            "WINSTEAM_THEME_ACCENT": "chartreuse",
        }, DARK_SYSTEM)

        self.assertEqual(theme.name, "system")
        self.assertEqual(theme.mode, "dark")
        self.assertTrue(all(QColor(theme[r]).isValid() for r in SEMANTIC_ROLES))

    def test_unset_mode_follows_the_lightness_of_the_system_window(self):
        self.assertEqual(resolve_theme({}, DARK_SYSTEM).mode, "dark")
        self.assertEqual(resolve_theme({}, LIGHT_SYSTEM).mode, "light")

    def test_a_mid_lightness_system_window_still_picks_one_mode(self):
        # Exactly-half lightness is the only ambiguous input; the answer only
        # has to be a real mode and the same one every time.
        modes = {resolve_theme({}, palette_with("#808080")).mode for _ in range(5)}
        self.assertEqual(len(modes), 1)
        self.assertIn(modes.pop(), set(CONCRETE_MODES))

    def test_light_and_dark_are_genuinely_different_for_named_palettes(self):
        for family in NAMED_PALETTES:
            light = resolve_theme({
                "WINSTEAM_THEME_PALETTE": family, "WINSTEAM_THEME_MODE": "light",
            }, LIGHT_SYSTEM)
            dark = resolve_theme({
                "WINSTEAM_THEME_PALETTE": family, "WINSTEAM_THEME_MODE": "dark",
            }, LIGHT_SYSTEM)
            with self.subTest(palette=family):
                self.assertGreater(
                    _relative_luminance(light["background"]),
                    _relative_luminance(dark["background"]),
                )
                self.assertLess(
                    _relative_luminance(light["text"]),
                    _relative_luminance(dark["text"]),
                )

    def test_named_accent_choices_select_that_hue(self):
        for family in NAMED_PALETTES:
            for accent in ACCENT_VALUES:
                if accent == "system":
                    continue
                theme = resolve_theme({
                    "WINSTEAM_THEME_PALETTE": family,
                    "WINSTEAM_THEME_MODE": "dark",
                    "WINSTEAM_THEME_ACCENT": accent,
                }, LIGHT_SYSTEM)
                with self.subTest(palette=family, accent=accent):
                    self.assertEqual(theme["accent"], theme[accent])
                    self.assertEqual(theme["selection"], theme["accent"])
                    self.assertEqual(
                        theme["selection_text"], theme["accent_text"]
                    )

    def test_system_accent_tracks_the_desktop_highlight_colour(self):
        palette = palette_with("#f2f2f2")
        palette.setColor(QPalette.ColorRole.Highlight, QColor("#00806a"))
        theme = resolve_theme({
            "WINSTEAM_THEME_PALETTE": "winsteam",
            "WINSTEAM_THEME_MODE": "dark",
            "WINSTEAM_THEME_ACCENT": "system",
        }, palette)
        self.assertEqual(theme["accent"], "#00806a")

    def test_accent_text_is_a_plain_black_or_white_overlay(self):
        for theme in self.every_theme():
            with self.subTest(theme=theme.name, mode=theme.mode):
                self.assertIn(theme["accent_text"], ("#000000", "#ffffff"))

    def test_body_text_clears_the_normal_contrast_minimum(self):
        # 4.5:1 is the smallest ratio at which body copy stays readable.
        for family in NAMED_PALETTES:
            for mode in CONCRETE_MODES:
                theme = resolve_theme({
                    "WINSTEAM_THEME_PALETTE": family, "WINSTEAM_THEME_MODE": mode,
                }, LIGHT_SYSTEM)
                for surface in ("background", "surface", "surface_alt"):
                    with self.subTest(palette=family, mode=mode, on=surface):
                        self.assertGreaterEqual(
                            contrast_ratio(theme["text"], theme[surface]), 4.5
                        )
                        self.assertGreaterEqual(
                            contrast_ratio(theme["text_strong"], theme[surface]),
                            4.5,
                        )

    def test_status_colours_stay_above_the_non_body_text_floor(self):
        for family in NAMED_PALETTES:
            for mode in CONCRETE_MODES:
                theme = resolve_theme({
                    "WINSTEAM_THEME_PALETTE": family, "WINSTEAM_THEME_MODE": mode,
                }, LIGHT_SYSTEM)
                for role in ("muted", "warning", "unknown", "success"):
                    for surface in ("background", "surface"):
                        with self.subTest(palette=family, mode=mode, role=role):
                            self.assertGreaterEqual(
                                contrast_ratio(theme[role], theme[surface]), 3.0
                            )

    def test_tinted_surfaces_stay_close_to_the_page_background(self):
        # warning/danger/success surfaces are washes behind ordinary text, so
        # they must remain nearer the background than the status hue itself.
        for theme in self.every_theme(high_contrast=("0",)):
            for role in ("warning", "danger", "success"):
                wash = theme[f"{role}_surface"]
                with self.subTest(theme=theme.name, mode=theme.mode, role=role):
                    self.assertLess(
                        abs(_relative_luminance(wash)
                            - _relative_luminance(theme["background"])),
                        abs(_relative_luminance(theme[role])
                            - _relative_luminance(theme["background"])) + 1e-9,
                    )

    def test_high_contrast_collapses_text_and_contours_onto_one_colour(self):
        for family in NAMED_PALETTES:
            for mode in CONCRETE_MODES:
                theme = resolve_theme({
                    "WINSTEAM_THEME_PALETTE": family,
                    "WINSTEAM_THEME_MODE": mode,
                    "WINSTEAM_HIGH_CONTRAST": "1",
                }, LIGHT_SYSTEM)
                with self.subTest(palette=family, mode=mode):
                    self.assertEqual(theme["text"], theme["text_strong"])
                    self.assertEqual(theme["border"], theme["text"])
                    self.assertEqual(theme["border_strong"], theme["text"])

    def test_high_contrast_raises_body_contrast_for_named_palettes(self):
        for family in NAMED_PALETTES:
            for mode in CONCRETE_MODES:
                base = resolve_theme({
                    "WINSTEAM_THEME_PALETTE": family, "WINSTEAM_THEME_MODE": mode,
                }, LIGHT_SYSTEM)
                strong = resolve_theme({
                    "WINSTEAM_THEME_PALETTE": family,
                    "WINSTEAM_THEME_MODE": mode,
                    "WINSTEAM_HIGH_CONTRAST": "1",
                }, LIGHT_SYSTEM)
                with self.subTest(palette=family, mode=mode):
                    self.assertGreater(
                        contrast_ratio(strong["text"], strong["background"]),
                        contrast_ratio(base["text"], base["background"]),
                    )

    def test_high_contrast_flag_only_responds_to_the_enabled_value(self):
        variants = {
            value: resolve_theme({
                "WINSTEAM_THEME_PALETTE": "winsteam",
                "WINSTEAM_THEME_MODE": "light",
                "WINSTEAM_HIGH_CONTRAST": value,
            }, LIGHT_SYSTEM)["text"]
            for value in ("0", "", "no", "true", "1")
        }
        self.assertEqual(len({variants["0"], variants[""], variants["no"],
                              variants["true"]}), 1)
        self.assertNotEqual(variants["1"], variants["0"])

    def test_theme_lookup_rejects_roles_that_do_not_exist(self):
        theme = resolve_theme({"WINSTEAM_THEME_PALETTE": "winsteam"}, LIGHT_SYSTEM)
        with self.assertRaises(KeyError):
            theme["chartreuse"]

    def test_theme_identity_is_the_family_and_mode_pair(self):
        theme = resolve_theme({
            "WINSTEAM_THEME_PALETTE": "rose-pine", "WINSTEAM_THEME_MODE": "dark",
        }, LIGHT_SYSTEM)
        self.assertIsInstance(theme, Theme)
        with self.assertRaises(Exception):
            theme.name = "other"


class ColourMixingTests(ThemeStateTestCase):
    def test_mixing_is_anchored_at_both_ends(self):
        self.assertEqual(winsteam.ui.theme._mix("#123456", "#abcdef", 0.0), "#123456")
        self.assertEqual(winsteam.ui.theme._mix("#123456", "#abcdef", 1.0), "#abcdef")

    def test_mixing_moves_monotonically_towards_the_second_colour(self):
        steps = [
            _relative_luminance(winsteam.ui.theme._mix("#000000", "#ffffff", i / 8))
            for i in range(9)
        ]
        self.assertEqual(steps, sorted(steps))
        self.assertLess(steps[0], steps[-1])

    def test_mixing_always_yields_a_usable_colour_string(self):
        blended = winsteam.ui.theme._mix("#ff0000", "#0000ff", 0.5)
        self.assertTrue(QColor(blended).isValid())
        self.assertRegex(blended, r"^#[0-9a-f]{6}$")


class PreferenceParsingTests(ThemeStateTestCase):
    def test_preferences_are_a_fresh_mapping_each_call(self):
        first = theme_preferences()
        first["WINSTEAM_THEME_MODE"] = "dark"
        self.assertEqual(theme_preferences()["WINSTEAM_THEME_MODE"], "system")
        self.assertEqual(THEME_DEFAULTS["WINSTEAM_THEME_MODE"], "system")

    def test_unrelated_configuration_keys_are_ignored(self):
        values = theme_preferences({
            "WINSTEAM_THEME_MODE": "dark", "WINSTEAM_PREFIX": "/tmp/pfx",
        })
        self.assertEqual(set(values), set(THEME_DEFAULTS))
        self.assertEqual(values["WINSTEAM_THEME_MODE"], "dark")

    def test_non_string_values_are_normalised_to_text(self):
        values = theme_preferences({"WINSTEAM_HIGH_CONTRAST": 1})
        self.assertEqual(values["WINSTEAM_HIGH_CONTRAST"], "1")

    def test_an_accent_outside_the_offered_set_reverts_to_the_default(self):
        for bogus in ("chartreuse", "", None, "SYSTEM"):
            with self.subTest(accent=bogus):
                self.assertEqual(
                    theme_preferences({"WINSTEAM_THEME_ACCENT": bogus})[
                        "WINSTEAM_THEME_ACCENT"],
                    THEME_DEFAULTS["WINSTEAM_THEME_ACCENT"],
                )

    def test_every_offered_accent_survives_validation(self):
        for accent in ACCENT_VALUES:
            self.assertEqual(
                theme_preferences({"WINSTEAM_THEME_ACCENT": accent})[
                    "WINSTEAM_THEME_ACCENT"],
                accent,
            )


class SavedPreferenceFileTests(ThemeStateTestCase):
    def write_config(self, text, name="config", *, binary=False):
        path = self.temp_dir() / name
        if binary:
            path.write_bytes(text)
        else:
            path.write_text(text)
        self.set_env(WINSTEAM_CONFIG=str(path))
        return path

    def test_appearance_keys_are_read_from_the_configured_file(self):
        self.write_config(
            "# written by the settings panel\n"
            "WINSTEAM_PREFIX=/srv/prefix\n"
            "WINSTEAM_THEME_MODE=dark\n"
            "WINSTEAM_THEME_PALETTE=rose-pine\n"
            "WINSTEAM_THEME_ACCENT=teal\n"
            "WINSTEAM_HIGH_CONTRAST=1\n"
        )
        self.assertEqual(saved_theme_preferences(), {
            "WINSTEAM_THEME_MODE": "dark",
            "WINSTEAM_THEME_PALETTE": "rose-pine",
            "WINSTEAM_THEME_ACCENT": "teal",
            "WINSTEAM_HIGH_CONTRAST": "1",
        })

    def test_a_file_with_no_trailing_newline_is_read_completely(self):
        self.write_config("WINSTEAM_THEME_MODE=dark")
        self.assertEqual(
            saved_theme_preferences()["WINSTEAM_THEME_MODE"], "dark"
        )

    def test_windows_line_endings_do_not_leak_into_values(self):
        self.write_config(
            "WINSTEAM_THEME_MODE=dark\r\nWINSTEAM_HIGH_CONTRAST=1\r\n"
        )
        values = saved_theme_preferences()
        self.assertEqual(values["WINSTEAM_THEME_MODE"], "dark")
        self.assertEqual(values["WINSTEAM_HIGH_CONTRAST"], "1")

    def test_padding_around_keys_and_values_is_discarded(self):
        self.write_config("   WINSTEAM_THEME_MODE  =   dark   \n")
        self.assertEqual(
            saved_theme_preferences()["WINSTEAM_THEME_MODE"], "dark"
        )

    def test_comments_and_malformed_lines_are_skipped(self):
        self.write_config(
            "\n"
            "just some prose\n"
            "# WINSTEAM_THEME_MODE=dark\n"
            "WINSTEAM_THEME_PALETTE\n"
            "=orphan\n"
            "WINSTEAM_THEME_MODE=light\n"
        )
        values = saved_theme_preferences()
        self.assertEqual(values["WINSTEAM_THEME_MODE"], "light")
        self.assertEqual(values["WINSTEAM_THEME_PALETTE"], "system")

    def test_a_repeated_key_resolves_to_the_last_assignment(self):
        # The config writer appends, so the value nearest the end of the file
        # is the one the user saved most recently.
        self.write_config(
            "WINSTEAM_THEME_MODE=dark\nWINSTEAM_THEME_MODE=light\n"
        )
        self.assertEqual(
            saved_theme_preferences()["WINSTEAM_THEME_MODE"], "light"
        )

    def test_a_line_with_further_equals_signs_does_not_derail_the_read(self):
        # Split on the first "=" only, so the rest of the line is the value.
        # Nothing offers "a=b" as a palette, so that setting lands on the
        # default while the settings around it are still read.
        self.write_config(
            "WINSTEAM_THEME_PALETTE=a=b\nWINSTEAM_THEME_MODE=dark\n"
        )
        preferences = saved_theme_preferences()

        self.assertEqual(preferences["WINSTEAM_THEME_PALETTE"],
                         THEME_DEFAULTS["WINSTEAM_THEME_PALETTE"])
        self.assertEqual(preferences["WINSTEAM_THEME_MODE"], "dark")

    def test_a_missing_file_yields_the_documented_defaults(self):
        self.set_env(WINSTEAM_CONFIG=str(self.temp_dir() / "absent"))
        self.assertEqual(saved_theme_preferences(), dict(THEME_DEFAULTS))

    def test_a_directory_in_place_of_the_config_yields_defaults(self):
        directory = self.temp_dir() / "config"
        directory.mkdir()
        self.set_env(WINSTEAM_CONFIG=str(directory))
        self.assertEqual(saved_theme_preferences(), dict(THEME_DEFAULTS))

    def test_an_unreadable_file_yields_defaults_rather_than_raising(self):
        path = self.write_config("WINSTEAM_THEME_MODE=dark\n")
        path.chmod(0o000)
        self.addCleanup(path.chmod, 0o600)
        if os.access(path, os.R_OK):
            self.skipTest("file permissions are not enforced for this user")
        self.assertEqual(saved_theme_preferences(), dict(THEME_DEFAULTS))

    def test_an_empty_file_yields_defaults(self):
        self.write_config("")
        self.assertEqual(saved_theme_preferences(), dict(THEME_DEFAULTS))

    def test_saved_values_are_validated_like_any_other_configuration(self):
        self.write_config("WINSTEAM_THEME_ACCENT=chartreuse\n")
        self.assertEqual(
            saved_theme_preferences()["WINSTEAM_THEME_ACCENT"], "system"
        )

    def test_the_xdg_location_is_used_when_no_override_is_set(self):
        root = self.temp_dir()
        (root / "winsteam").mkdir()
        (root / "winsteam" / "config").write_text("WINSTEAM_THEME_MODE=dark\n")
        self.set_env(WINSTEAM_CONFIG=None, XDG_CONFIG_HOME=str(root))
        self.assertEqual(
            saved_theme_preferences()["WINSTEAM_THEME_MODE"], "dark"
        )

    def test_an_empty_override_falls_back_to_the_xdg_location(self):
        root = self.temp_dir()
        (root / "winsteam").mkdir()
        (root / "winsteam" / "config").write_text("WINSTEAM_THEME_MODE=light\n")
        self.set_env(WINSTEAM_CONFIG="", XDG_CONFIG_HOME=str(root))
        self.assertEqual(
            saved_theme_preferences()["WINSTEAM_THEME_MODE"], "light"
        )

    def test_the_override_wins_over_the_xdg_location(self):
        root = self.temp_dir()
        (root / "winsteam").mkdir()
        (root / "winsteam" / "config").write_text("WINSTEAM_THEME_MODE=light\n")
        override = self.temp_dir() / "other"
        override.write_text("WINSTEAM_THEME_MODE=dark\n")
        self.set_env(WINSTEAM_CONFIG=str(override), XDG_CONFIG_HOME=str(root))
        self.assertEqual(
            saved_theme_preferences()["WINSTEAM_THEME_MODE"], "dark"
        )


class StylesheetBuilderTests(ThemeStateTestCase):
    def stylesheet(self, **config):
        return winsteam.ui.theme._qss(resolve_theme(config, LIGHT_SYSTEM))

    @staticmethod
    def declaration_blocks(sheet):
        return re.findall(r"\{([^{}]*)\}", sheet)

    def test_the_stylesheet_builds_for_every_offered_combination(self):
        for theme in self.every_theme():
            with self.subTest(theme=theme.name, mode=theme.mode):
                sheet = winsteam.ui.theme._qss(theme)
                self.assertGreater(len(sheet), 0)

    def test_no_template_placeholder_survives_into_the_stylesheet(self):
        for theme in self.every_theme():
            sheet = winsteam.ui.theme._qss(theme)
            with self.subTest(theme=theme.name, mode=theme.mode):
                self.assertNotIn("{{", sheet)
                self.assertNotIn("}}", sheet)
                self.assertNotRegex(sheet, r"\{[a-z_]+\}")
                self.assertEqual(sheet.count("{"), sheet.count("}"))

    def test_every_declaration_carries_a_value(self):
        # A role that resolved to an empty string would produce "color: ;",
        # which Qt drops silently and which is invisible in a screenshot.
        for theme in self.every_theme(accents=("system", "green")):
            sheet = winsteam.ui.theme._qss(theme)
            for block in self.declaration_blocks(sheet):
                for declaration in block.split(";"):
                    if not declaration.strip():
                        continue
                    with self.subTest(declaration=declaration.strip()):
                        self.assertIn(":", declaration)
                        prop, _, value = declaration.partition(":")
                        self.assertTrue(prop.strip())
                        self.assertTrue(value.strip())
                        self.assertNotIn("None", value)

    def test_the_stylesheet_only_paints_with_colours_from_the_theme(self):
        # Any literal that is not one of the resolved roles is a colour that
        # cannot follow the palette, mode, or accent the user chose.
        for theme in self.every_theme(accents=("system", "rose")):
            sheet = winsteam.ui.theme._qss(theme)
            allowed = {value.lower() for value in theme.colors.values()}
            used = {token.lower() for token in re.findall(r"#[0-9a-fA-F]{3,8}\b", sheet)}
            with self.subTest(theme=theme.name, mode=theme.mode):
                self.assertTrue(used)
                self.assertLessEqual(used, allowed)

    def test_every_colour_literal_in_the_stylesheet_is_parseable(self):
        sheet = self.stylesheet(WINSTEAM_THEME_PALETTE="catppuccin",
                                WINSTEAM_THEME_MODE="dark")
        for token in re.findall(r"#[0-9a-fA-F]{3,8}\b", sheet):
            self.assertTrue(QColor(token).isValid(), token)

    def test_the_stylesheet_styles_every_semantic_tone_widgets_apply(self):
        # set_tone is the only way a widget signals its state; a tone with no
        # rule looks exactly like an ordinary label.
        sheet = self.stylesheet(WINSTEAM_THEME_PALETTE="winsteam",
                                WINSTEAM_THEME_MODE="dark")
        for tone in ("strong", "accent", "muted", "warning", "unknown",
                     "inherited", "success", "warning-banner"):
            with self.subTest(tone=tone):
                self.assertIn(f'[tone="{tone}"]', sheet)

    def test_the_stylesheet_styles_the_named_widget_roles(self):
        sheet = self.stylesheet(WINSTEAM_THEME_PALETTE="winsteam",
                                WINSTEAM_THEME_MODE="dark")
        for object_name in ("pane", "title", "section", "toast", "accent",
                            "next", "danger"):
            with self.subTest(object_name=object_name):
                self.assertIn(f"#{object_name}", sheet)

    def test_light_and_dark_stylesheets_are_not_interchangeable(self):
        for family in NAMED_PALETTES:
            light = self.stylesheet(WINSTEAM_THEME_PALETTE=family,
                                    WINSTEAM_THEME_MODE="light")
            dark = self.stylesheet(WINSTEAM_THEME_PALETTE=family,
                                   WINSTEAM_THEME_MODE="dark")
            with self.subTest(palette=family):
                self.assertNotEqual(light, dark)

    def test_changing_the_accent_changes_the_stylesheet(self):
        base = self.stylesheet(WINSTEAM_THEME_PALETTE="catppuccin",
                               WINSTEAM_THEME_MODE="dark",
                               WINSTEAM_THEME_ACCENT="blue")
        other = self.stylesheet(WINSTEAM_THEME_PALETTE="catppuccin",
                                WINSTEAM_THEME_MODE="dark",
                                WINSTEAM_THEME_ACCENT="peach")
        self.assertNotEqual(base, other)

    def test_selection_colours_are_declared_for_editable_widgets(self):
        theme = resolve_theme({"WINSTEAM_THEME_PALETTE": "winsteam",
                               "WINSTEAM_THEME_MODE": "dark"}, LIGHT_SYSTEM)
        sheet = winsteam.ui.theme._qss(theme)
        self.assertIn(f"selection-background-color: {theme['selection']}", sheet)
        self.assertIn(f"selection-color: {theme['selection_text']}", sheet)

    def test_qt_accepts_the_stylesheet_the_theme_builds(self):
        # Qt reports a parse failure by refusing to store the sheet.
        widget = QLabel()
        for theme in self.every_theme(accents=("system",)):
            sheet = winsteam.ui.theme._qss(theme)
            widget.setStyleSheet(sheet)
            with self.subTest(theme=theme.name, mode=theme.mode):
                self.assertEqual(widget.styleSheet(), sheet)


class QtPaletteMappingTests(ThemeStateTestCase):
    def test_the_palette_carries_the_theme_onto_every_painted_role(self):
        theme = resolve_theme({"WINSTEAM_THEME_PALETTE": "catppuccin",
                               "WINSTEAM_THEME_MODE": "dark"}, LIGHT_SYSTEM)
        palette = winsteam.ui.theme._qt_palette(theme)
        role = QPalette.ColorRole
        expected = {
            role.Window: "background", role.WindowText: "text",
            role.Base: "surface", role.AlternateBase: "surface_alt",
            role.Text: "text", role.Button: "surface_alt",
            role.ButtonText: "text", role.BrightText: "text_strong",
            role.Highlight: "selection", role.HighlightedText: "selection_text",
            role.PlaceholderText: "muted", role.Link: "accent",
        }
        for qt_role, semantic in expected.items():
            with self.subTest(role=qt_role):
                self.assertEqual(
                    palette.color(qt_role).name(), QColor(theme[semantic]).name()
                )

    def test_disabled_text_is_dimmer_than_active_text(self):
        for family in NAMED_PALETTES:
            for mode in CONCRETE_MODES:
                theme = resolve_theme({"WINSTEAM_THEME_PALETTE": family,
                                       "WINSTEAM_THEME_MODE": mode}, LIGHT_SYSTEM)
                palette = winsteam.ui.theme._qt_palette(theme)
                group = QPalette.ColorGroup.Disabled
                role = QPalette.ColorRole
                disabled = palette.color(group, role.Text)
                with self.subTest(palette=family, mode=mode):
                    self.assertEqual(disabled.name(), QColor(theme["disabled"]).name())
                    self.assertEqual(
                        palette.color(group, role.ButtonText).name(),
                        QColor(theme["disabled"]).name(),
                    )
                    self.assertLess(
                        contrast_ratio(theme["disabled"], theme["background"]),
                        contrast_ratio(theme["text"], theme["background"]),
                    )

    def test_a_themed_palette_round_trips_through_system_resolution(self):
        # Applying a theme replaces the application palette; re-resolving from
        # that palette in system mode must reproduce the same surfaces, or a
        # second startup would drift away from the first.
        for family in NAMED_PALETTES:
            for mode in CONCRETE_MODES:
                theme = resolve_theme({"WINSTEAM_THEME_PALETTE": family,
                                       "WINSTEAM_THEME_MODE": mode}, LIGHT_SYSTEM)
                derived = resolve_theme(
                    {"WINSTEAM_THEME_PALETTE": "system"},
                    winsteam.ui.theme._qt_palette(theme),
                )
                with self.subTest(palette=family, mode=mode):
                    self.assertEqual(derived["background"], theme["background"])
                    self.assertEqual(derived["text"], theme["text"])
                    self.assertEqual(derived["surface"], theme["surface"])
                    self.assertEqual(derived.mode, mode)

    def test_the_palette_is_independent_of_the_theme_it_came_from(self):
        theme = resolve_theme({"WINSTEAM_THEME_PALETTE": "monochrome",
                               "WINSTEAM_THEME_MODE": "dark"}, LIGHT_SYSTEM)
        first = winsteam.ui.theme._qt_palette(theme)
        second = winsteam.ui.theme._qt_palette(theme)
        self.assertIsNot(first, second)
        self.assertEqual(
            first.color(QPalette.ColorRole.Window).name(),
            second.color(QPalette.ColorRole.Window).name(),
        )


class ActiveThemeStateTests(ThemeStateTestCase):
    def test_the_active_theme_is_resolved_once_and_reused(self):
        winsteam.ui.theme._active_theme = None
        first = current_theme()
        self.assertIs(current_theme(), first)

    def test_role_lookups_read_from_the_active_theme(self):
        pinned = resolve_theme({"WINSTEAM_THEME_PALETTE": "monochrome",
                                "WINSTEAM_THEME_MODE": "dark"}, LIGHT_SYSTEM)
        winsteam.ui.theme._active_theme = pinned
        self.assertEqual(color("accent"), pinned["accent"])
        self.assertEqual(qcolor("accent"), QColor(pinned["accent"]))
        self.assertTrue(qcolor("background").isValid())

    def test_an_unknown_role_is_reported_rather_than_painted_blank(self):
        winsteam.ui.theme._active_theme = resolve_theme({}, LIGHT_SYSTEM)
        with self.assertRaises(KeyError):
            color("chartreuse")


class ToneTests(ThemeStateTestCase):
    def test_setting_a_tone_records_it_for_the_stylesheet_to_match(self):
        label = QLabel("status")
        set_tone(label, "warning")
        self.assertEqual(label.property("tone"), "warning")

    def test_a_tone_can_be_replaced_and_cleared(self):
        label = QLabel("status")
        set_tone(label, "warning")
        set_tone(label, "success")
        self.assertEqual(label.property("tone"), "success")
        set_tone(label, "")
        self.assertEqual(label.property("tone"), "")

    def test_setting_a_tone_leaves_the_widget_stylesheet_alone(self):
        # Tones are matched by the application stylesheet; writing a per-widget
        # sheet instead would defeat live theme changes.
        label = QLabel("status")
        label.setStyleSheet("font-weight: bold;")
        set_tone(label, "muted")
        self.assertEqual(label.styleSheet(), "font-weight: bold;")


class ApplicationThemeTests(ThemeStateTestCase):
    def setUp(self):
        super().setUp()
        previous_palette = QPalette(self.app.palette())
        previous_sheet = self.app.styleSheet()
        self.addCleanup(self.app.setStyleSheet, previous_sheet)
        self.addCleanup(self.app.setPalette, previous_palette)

    def test_applying_a_theme_paints_the_application(self):
        theme = apply_app_theme(self.app, {
            "WINSTEAM_THEME_PALETTE": "catppuccin",
            "WINSTEAM_THEME_MODE": "dark",
        })
        self.assertEqual(
            self.app.palette().color(QPalette.ColorRole.Window).name(),
            QColor(theme["background"]).name(),
        )
        self.assertEqual(self.app.styleSheet(), winsteam.ui.theme._qss(theme))

    def test_applying_a_theme_publishes_it_as_the_active_theme(self):
        theme = apply_app_theme(self.app, {
            "WINSTEAM_THEME_PALETTE": "monochrome",
            "WINSTEAM_THEME_MODE": "light",
        })
        self.assertIs(current_theme(), theme)
        self.assertEqual(color("background"), theme["background"])

    def test_the_applied_configuration_is_normalised_before_it_is_stored(self):
        apply_app_theme(self.app, {
            "WINSTEAM_THEME_PALETTE": "rose-pine",
            "WINSTEAM_THEME_ACCENT": "chartreuse",
        })
        self.assertEqual(set(winsteam.ui.theme._theme_config), set(THEME_DEFAULTS))
        self.assertEqual(
            winsteam.ui.theme._theme_config["WINSTEAM_THEME_ACCENT"], "system"
        )

    def test_switching_palettes_repaints_rather_than_accumulating(self):
        first = apply_app_theme(self.app, {
            "WINSTEAM_THEME_PALETTE": "winsteam", "WINSTEAM_THEME_MODE": "dark",
        })
        second = apply_app_theme(self.app, {
            "WINSTEAM_THEME_PALETTE": "winsteam", "WINSTEAM_THEME_MODE": "light",
        })
        self.assertNotEqual(first["background"], second["background"])
        self.assertEqual(self.app.styleSheet(), winsteam.ui.theme._qss(second))
        self.assertIs(current_theme(), second)

    def test_applying_the_same_theme_twice_is_stable(self):
        config = {"WINSTEAM_THEME_PALETTE": "rose-pine",
                  "WINSTEAM_THEME_MODE": "dark"}
        first = apply_app_theme(self.app, config)
        sheet = self.app.styleSheet()
        second = apply_app_theme(self.app, config)
        self.assertEqual(first.colors, second.colors)
        self.assertEqual(self.app.styleSheet(), sheet)

    def test_the_system_palette_is_captured_once_and_survives_theming(self):
        winsteam.ui.theme._system_palette = None
        apply_app_theme(self.app, {"WINSTEAM_THEME_PALETTE": "monochrome",
                                   "WINSTEAM_THEME_MODE": "dark"})
        captured = QPalette(winsteam.ui.theme._system_palette)
        apply_app_theme(self.app, {"WINSTEAM_THEME_PALETTE": "monochrome",
                                   "WINSTEAM_THEME_MODE": "light"})
        self.assertEqual(
            winsteam.ui.theme._system_palette.color(QPalette.ColorRole.Window).name(),
            captured.color(QPalette.ColorRole.Window).name(),
        )

    def test_recapturing_the_system_palette_uses_the_untouched_style_palette(self):
        winsteam.ui.theme._system_palette = None
        apply_app_theme(self.app, {"WINSTEAM_THEME_PALETTE": "monochrome",
                                   "WINSTEAM_THEME_MODE": "dark"})
        apply_app_theme(
            self.app,
            {"WINSTEAM_THEME_PALETTE": "monochrome", "WINSTEAM_THEME_MODE": "dark"},
            capture_system=True,
        )
        self.assertEqual(
            winsteam.ui.theme._system_palette.color(QPalette.ColorRole.Window).name(),
            self.app.style().standardPalette().color(
                QPalette.ColorRole.Window).name(),
        )

    def test_omitting_the_configuration_reads_the_saved_preferences(self):
        directory = self.temp_dir()
        config = directory / "config"
        config.write_text(
            "WINSTEAM_THEME_PALETTE=rose-pine\nWINSTEAM_THEME_MODE=dark\n"
        )
        self.set_env(WINSTEAM_CONFIG=str(config))
        theme = apply_app_theme(self.app)
        self.assertEqual((theme.name, theme.mode), ("rose-pine", "dark"))

    def test_an_absent_configuration_file_still_produces_a_usable_theme(self):
        self.set_env(WINSTEAM_CONFIG=str(self.temp_dir() / "absent"))
        theme = apply_app_theme(self.app)
        for role in SEMANTIC_ROLES:
            self.assertTrue(QColor(theme[role]).isValid(), role)

    def test_an_empty_configuration_is_not_treated_as_a_request_to_read_disk(self):
        directory = self.temp_dir()
        config = directory / "config"
        config.write_text("WINSTEAM_THEME_PALETTE=rose-pine\n")
        self.set_env(WINSTEAM_CONFIG=str(config))
        self.assertEqual(apply_app_theme(self.app, {}).name, "system")

    def test_a_watcher_is_installed_exactly_once(self):
        apply_app_theme(self.app, {})
        watcher = getattr(self.app, "_winsteam_theme_watcher", None)
        self.assertIsNotNone(watcher)
        apply_app_theme(self.app, {})
        self.assertIs(self.app._winsteam_theme_watcher, watcher)

    def test_the_watcher_only_repaints_when_a_choice_follows_the_system(self):
        apply_app_theme(self.app, {"WINSTEAM_THEME_PALETTE": "monochrome",
                                   "WINSTEAM_THEME_MODE": "dark"})
        pinned = current_theme()
        self.app._winsteam_theme_watcher.refresh()
        self.assertIs(current_theme(), pinned)

    def test_the_watcher_repaints_a_system_following_choice(self):
        apply_app_theme(self.app, {"WINSTEAM_THEME_PALETTE": "system",
                                   "WINSTEAM_THEME_MODE": "system"})
        pinned = current_theme()
        self.app._winsteam_theme_watcher.refresh()
        self.assertIsNot(current_theme(), pinned)
        self.assertEqual(current_theme().name, "system")


class ReadabilityTests(ThemeStateTestCase):
    def test_the_overlay_on_the_accent_is_the_more_readable_of_the_two(self):
        for theme in self.every_theme():
            with self.subTest(theme=theme.name, mode=theme.mode,
                              accent=theme["accent"]):
                other = ("#000000" if theme["accent_text"] == "#ffffff"
                         else "#ffffff")
                self.assertGreaterEqual(
                    contrast_ratio(theme["accent_text"], theme["accent"]),
                    contrast_ratio(other, theme["accent"]),
                )

    def test_a_saturated_accent_gets_the_dark_overlay_it_needs(self):
        theme = resolve_theme({
            "WINSTEAM_THEME_PALETTE": "winsteam",
            "WINSTEAM_THEME_MODE": "dark",
            "WINSTEAM_THEME_ACCENT": "green",
        }, LIGHT_SYSTEM)

        self.assertEqual(theme["accent_text"], "#000000")
        self.assertGreaterEqual(
            contrast_ratio(theme["accent_text"], theme["accent"]), 4.5)

    def test_high_contrast_never_lowers_the_contrast_it_promises(self):
        for window in ("#6a6a6a", "#757575", "#7f7f7f", "#8a8a8a", "#8f8f8f",
                       "#404040", "#d0d0d0"):
            palette = palette_with(window)
            plain = resolve_theme({"WINSTEAM_HIGH_CONTRAST": "0"}, palette)
            strong = resolve_theme({"WINSTEAM_HIGH_CONTRAST": "1"}, palette)
            with self.subTest(window=window):
                self.assertGreaterEqual(
                    contrast_ratio(strong["text"], strong["background"]),
                    contrast_ratio(plain["text"], plain["background"]),
                )

    def test_secondary_text_clears_the_body_text_minimum_everywhere(self):
        for theme in self.every_theme(accents=("system",)):
            with self.subTest(theme=theme.name, mode=theme.mode):
                self.assertGreaterEqual(
                    contrast_ratio(theme["muted"], theme["background"]), 4.5)

    def test_secondary_text_is_readable_on_the_stock_desktop_palette(self):
        theme = resolve_theme({}, QPalette())

        self.assertGreaterEqual(
            contrast_ratio(theme["muted"], theme["background"]), 4.5)

    def test_contours_clear_the_non_text_minimum(self):
        for theme in self.every_theme(accents=("system",)):
            with self.subTest(theme=theme.name, mode=theme.mode):
                self.assertGreaterEqual(
                    contrast_ratio(theme["border"], theme["background"]), 3.0)


class SystemPaletteConsistencyTests(ThemeStateTestCase):
    def test_status_hues_match_the_desktop_the_surfaces_came_from(self):
        # The desktop palette decides the surfaces, so it has to decide these
        # too: dark-mode hues on a light desktop landed at 2:1.
        for palette in (LIGHT_SYSTEM, DARK_SYSTEM):
            for mode in CONCRETE_MODES:
                theme = resolve_theme({"WINSTEAM_THEME_PALETTE": "system",
                                       "WINSTEAM_THEME_MODE": mode}, palette)
                for role in ("warning", "unknown", "success", "danger"):
                    with self.subTest(mode=mode, role=role,
                                      window=palette.color(
                                          QPalette.ColorRole.Window).name()):
                        self.assertGreaterEqual(
                            contrast_ratio(theme[role], theme["background"]),
                            3.0)


class OneFallbackRuleTests(ThemeStateTestCase):
    """What a stored appearance value means is decided in one place."""

    def test_a_value_nothing_offers_falls_back_to_the_default(self):
        preferences = theme_preferences({
            "WINSTEAM_THEME_MODE": "sepia",
            "WINSTEAM_THEME_PALETTE": "gruvbox",
            "WINSTEAM_THEME_ACCENT": "chartreuse",
            "WINSTEAM_HIGH_CONTRAST": "maybe",
        })

        self.assertEqual(preferences, THEME_DEFAULTS)

    def test_a_value_that_is_offered_is_left_alone(self):
        chosen = {
            "WINSTEAM_THEME_MODE": "dark",
            "WINSTEAM_THEME_PALETTE": "rose-pine",
            "WINSTEAM_THEME_ACCENT": "rose",
            "WINSTEAM_HIGH_CONTRAST": "1",
        }

        self.assertEqual(theme_preferences(chosen), chosen)

    def test_the_appearance_controls_show_what_would_be_restored(self):
        from winsteam.settings.ui import ThemeSection

        stored = {
            "WINSTEAM_THEME_MODE": "sepia",
            "WINSTEAM_THEME_PALETTE": "gruvbox",
            "WINSTEAM_THEME_ACCENT": "chartreuse",
            "WINSTEAM_HIGH_CONTRAST": "maybe",
        }
        section = ThemeSection(stored)
        self.addCleanup(section.deleteLater)

        self.assertEqual(section.values(), theme_preferences(stored))


class ThemeImmutabilityTests(ThemeStateTestCase):
    def test_the_resolved_colours_cannot_be_written_to(self):
        theme = resolve_theme({"WINSTEAM_THEME_PALETTE": "winsteam"},
                              LIGHT_SYSTEM)

        with self.assertRaises(TypeError):
            theme.colors["text"] = "#ff0000"

    def test_one_caller_cannot_repaint_every_other_one(self):
        theme = resolve_theme({"WINSTEAM_THEME_PALETTE": "winsteam"},
                              LIGHT_SYSTEM)
        source = dict(theme.colors)
        source["text"] = "#ff0000"

        self.assertNotEqual(theme["text"], "#ff0000")


class ThemeResetTests(ThemeStateTestCase):
    def test_the_resolved_theme_can_be_thrown_away(self):
        apply_app_theme(self.app, {"WINSTEAM_THEME_PALETTE": "rose-pine",
                                   "WINSTEAM_THEME_MODE": "dark"})
        self.assertIsNotNone(winsteam.ui.theme._active_theme)

        winsteam.ui.theme.reset_theme()

        self.assertIsNone(winsteam.ui.theme._active_theme)
        self.assertIsNone(winsteam.ui.theme._system_palette)
        self.assertEqual(winsteam.ui.theme._theme_config, THEME_DEFAULTS)

    def test_the_next_lookup_resolves_from_scratch(self):
        apply_app_theme(self.app, {"WINSTEAM_THEME_PALETTE": "rose-pine",
                                   "WINSTEAM_THEME_MODE": "dark"})
        winsteam.ui.theme.reset_theme()

        self.assertEqual(current_theme().name, "system")


class StylesheetScopeTests(ThemeStateTestCase):
    def sheet(self):
        return winsteam.ui.theme._qss(resolve_theme(
            {"WINSTEAM_THEME_PALETTE": "winsteam",
             "WINSTEAM_THEME_MODE": "dark"}, LIGHT_SYSTEM))

    def test_the_desktop_font_size_is_left_to_the_desktop(self):
        # Setting it on the universal selector overrides the accessibility
        # setting for every widget in the application.
        self.assertNotIn("font-size", self.sheet())

    def test_every_named_widget_rule_matches_a_widget_that_exists(self):
        root = Path(__file__).resolve().parents[1]
        sources = "\n".join(
            path.read_text(errors="replace")
            for pattern in ("winsteam*.py", "winsteam/**/*.py")
            for path in sorted(root.glob(pattern))
        )
        names = {token for token in re.findall(r"#([A-Za-z][\w-]*)",
                                               self.sheet())
                 if not re.fullmatch(r"[0-9a-fA-F]{3,8}", token)}

        self.assertTrue(names)
        for name in sorted(names):
            with self.subTest(object_name=name):
                self.assertIn(f'setObjectName("{name}")', sources)


if __name__ == "__main__":
    unittest.main()


class ThemePreferenceDefaultsTests(ThemeStateTestCase):
    def test_theme_defaults_follow_system(self):
        preferences = theme_preferences()
        self.assertEqual(preferences["WINSTEAM_THEME_MODE"], "system")
        self.assertEqual(preferences["WINSTEAM_THEME_PALETTE"], "system")
        self.assertEqual(preferences["WINSTEAM_THEME_ACCENT"], "system")
        self.assertEqual(preferences["WINSTEAM_HIGH_CONTRAST"], "0")

    def test_appearance_controls_round_trip_saved_values(self):
        from winsteam.settings.ui import ThemeSection

        saved = {
            "WINSTEAM_THEME_MODE": "dark",
            "WINSTEAM_THEME_PALETTE": "rose-pine",
            "WINSTEAM_THEME_ACCENT": "rose",
            "WINSTEAM_HIGH_CONTRAST": "1",
        }
        section = ThemeSection(dict(saved))
        self.assertEqual(section.values(), saved)


class PaletteCoverageTests(ThemeStateTestCase):
    REQUIRED = {
        "background", "surface", "border", "text", "text_strong", "muted",
        "accent", "accent_text", "warning", "unknown", "success", "danger",
    }

    def test_every_palette_resolves_in_light_and_dark_modes(self):
        for family, _label in PALETTE_CHOICES:
            for mode, _mode_label in THEME_MODES:
                if mode == "system":
                    continue
                for accent, _accent_label in ACCENT_CHOICES:
                    with self.subTest(family=family, mode=mode, accent=accent):
                        theme = resolve_theme({
                            "WINSTEAM_THEME_MODE": mode,
                            "WINSTEAM_THEME_PALETTE": family,
                            "WINSTEAM_THEME_ACCENT": accent,
                        }, QPalette())
                        self.assertLessEqual(
                            self.REQUIRED, theme.colors.keys())
                        for role in self.REQUIRED:
                            self.assertTrue(
                                QColor(theme.colors[role]).isValid())

    @staticmethod
    def _luminance(value):
        channels = []
        for component in QColor(value).getRgbF()[:3]:
            channels.append(
                component / 12.92
                if component <= 0.04045
                else ((component + 0.055) / 1.055) ** 2.4
            )
        return (0.2126 * channels[0] + 0.7152 * channels[1]
                + 0.0722 * channels[2])

    @classmethod
    def _contrast(cls, left, right):
        lighter, darker = sorted(
            (cls._luminance(left), cls._luminance(right)), reverse=True)
        return (lighter + 0.05) / (darker + 0.05)

    def test_high_contrast_text_meets_enhanced_contrast_target(self):
        for family, _label in PALETTE_CHOICES:
            for mode in ("light", "dark"):
                with self.subTest(family=family, mode=mode):
                    theme = resolve_theme({
                        "WINSTEAM_THEME_MODE": mode,
                        "WINSTEAM_THEME_PALETTE": family,
                        "WINSTEAM_HIGH_CONTRAST": "1",
                    }, QPalette())
                    self.assertGreaterEqual(
                        self._contrast(theme["text"], theme["background"]), 7)

    def test_logo_templates_use_only_semantic_colors(self):
        from winsteam.ui.icons import themed_svg_text

        root = Path(__file__).resolve().parents[1]
        for filename in ("winsteam-logo.svg", "winsteam-mark.svg"):
            with self.subTest(filename=filename):
                source = (root / filename).read_text()
                self.assertIn("#badge", source)
                rendered = themed_svg_text(root / filename)
                self.assertNotIn("{{", rendered)
                self.assertNotIn("}}", rendered)
