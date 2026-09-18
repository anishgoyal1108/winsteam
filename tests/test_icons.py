"""Behavioural tests for themed icon loading and SVG templating.

Icons are authored once with a ``currentColor`` stroke and logos with
``{{role}}`` tokens; both are recoloured from the active theme at load time.
These tests cover that substitution, the caching around it, and the repaint
pass that runs when the palette changes underneath live widgets.
"""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtGui import QColor, QIcon, QPalette
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

import winsteam_icons
import winsteam_theme
from winsteam_icons import (
    icon_label,
    refresh_themed_assets,
    set_themed_icon,
    set_themed_pixmap,
    set_themed_svg,
    svg_icon,
    system_icon,
    themed_svg_icon,
    themed_svg_pixmap,
)
from winsteam_theme import resolve_theme


REPO_ROOT = Path(__file__).resolve().parents[1]

STROKE_ICON = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="4">'
    '<path d="M3 3 L21 21"/><path d="M21 3 L3 21"/></svg>'
)
FILL_ICON = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
    '<rect x="0" y="0" width="24" height="24" fill="currentColor"/></svg>'
)
WIDE_TEMPLATE = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="10" '
    'viewBox="0 0 40 10"><rect width="40" height="10" fill="{{accent}}"/>'
    '<rect width="10" height="10" fill="{{surface}}"/></svg>'
)


def dominant_colours(pixmap):
    """The set of opaque colours a rendered pixmap actually contains."""
    image = pixmap.toImage()
    found = set()
    for y in range(image.height()):
        for x in range(image.width()):
            pixel = image.pixelColor(x, y)
            if pixel.alpha() > 250:
                found.add(pixel.name())
    return found


class IconTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.addCleanup(self._restore_caches,
                        dict(winsteam_icons._ICON_CACHE),
                        dict(winsteam_icons._SYSTEM_ICON_CACHE))
        winsteam_icons._ICON_CACHE.clear()
        self.addCleanup(self._restore_env, "WINSTEAM_HOME",
                        os.environ.get("WINSTEAM_HOME"))
        self.addCleanup(self._restore_active_theme, winsteam_theme._active_theme)
        self.theme = self.use_theme("winsteam", "dark")

    @staticmethod
    def _restore_caches(icons, system_icons):
        winsteam_icons._ICON_CACHE.clear()
        winsteam_icons._ICON_CACHE.update(icons)
        winsteam_icons._SYSTEM_ICON_CACHE.clear()
        winsteam_icons._SYSTEM_ICON_CACHE.update(system_icons)

    @staticmethod
    def _restore_active_theme(theme):
        winsteam_theme._active_theme = theme

    @staticmethod
    def _restore_env(key, previous):
        if previous is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = previous

    def use_theme(self, family, mode, accent="mauve"):
        """Pin the active theme so recolouring is never desktop dependent."""
        theme = resolve_theme({
            "WINSTEAM_THEME_PALETTE": family,
            "WINSTEAM_THEME_MODE": mode,
            "WINSTEAM_THEME_ACCENT": accent,
        }, QPalette())
        winsteam_theme._active_theme = theme
        winsteam_icons._ICON_CACHE.clear()
        return theme

    def icon_home(self, **files):
        """A throwaway WINSTEAM_HOME holding the given icons/<name>.svg."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / "icons").mkdir()
        for name, body in files.items():
            (root / "icons" / f"{name}.svg").write_text(body)
        os.environ["WINSTEAM_HOME"] = str(root)
        return root

    def temp_file(self, name, body):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / name
        path.write_text(body)
        return path


class IconDirectoryTests(IconTestCase):
    def test_the_icon_directory_follows_the_install_root(self):
        root = self.icon_home()
        self.assertEqual(winsteam_icons._icons_dir(), root / "icons")

    def test_without_an_install_root_the_shipped_icons_are_used(self):
        os.environ.pop("WINSTEAM_HOME", None)
        self.assertEqual(winsteam_icons._icons_dir(), REPO_ROOT / "icons")

    def test_an_empty_install_root_is_treated_as_unset(self):
        os.environ["WINSTEAM_HOME"] = ""
        self.assertEqual(winsteam_icons._icons_dir(), REPO_ROOT / "icons")


class ShippedIconTests(IconTestCase):
    def test_every_shipped_icon_is_authored_for_recolouring(self):
        # A file that hard-codes its stroke would stay the wrong colour in the
        # opposite mode, which is exactly what the token exists to prevent.
        icons = sorted((REPO_ROOT / "icons").glob("*.svg"))
        self.assertTrue(icons)
        for path in icons:
            with self.subTest(icon=path.name):
                self.assertIn("currentColor", path.read_text())

    def test_every_shipped_icon_renders(self):
        os.environ.pop("WINSTEAM_HOME", None)
        for path in sorted((REPO_ROOT / "icons").glob("*.svg")):
            with self.subTest(icon=path.stem):
                self.assertFalse(svg_icon(path.stem, 16).isNull())


class SvgIconTests(IconTestCase):
    def test_an_icon_is_tinted_with_the_requested_colour(self):
        self.icon_home(cross=FILL_ICON)
        pixmap = svg_icon("cross", 8, "#ff0000").pixmap(8, 8)
        self.assertEqual(dominant_colours(pixmap), {"#ff0000"})

    def test_two_colours_produce_two_different_renderings(self):
        self.icon_home(cross=FILL_ICON)
        red = dominant_colours(svg_icon("cross", 8, "#ff0000").pixmap(8, 8))
        blue = dominant_colours(svg_icon("cross", 8, "#0000ff").pixmap(8, 8))
        self.assertNotEqual(red, blue)

    def test_a_semantic_role_is_resolved_against_the_active_theme(self):
        self.icon_home(cross=FILL_ICON)
        by_role = svg_icon("cross", 8, role="warning").pixmap(8, 8)
        self.assertEqual(
            dominant_colours(by_role), {QColor(self.theme["warning"]).name()}
        )

    def test_an_explicit_colour_overrides_the_role(self):
        self.icon_home(cross=FILL_ICON)
        pixmap = svg_icon("cross", 8, "#00ff00", role="warning").pixmap(8, 8)
        self.assertEqual(dominant_colours(pixmap), {"#00ff00"})

    def test_the_default_role_is_body_text(self):
        self.icon_home(cross=FILL_ICON)
        self.assertEqual(
            dominant_colours(svg_icon("cross", 8).pixmap(8, 8)),
            {QColor(self.theme["text"]).name()},
        )

    def test_the_requested_size_is_honoured(self):
        self.icon_home(cross=STROKE_ICON)
        for size in (12, 16, 32):
            with self.subTest(size=size):
                pixmap = svg_icon("cross", size).pixmap(size, size)
                self.assertEqual(
                    (pixmap.width(), pixmap.height()),
                    (int(size * pixmap.devicePixelRatio()),) * 2,
                )

    def test_a_missing_icon_yields_an_empty_icon_rather_than_raising(self):
        self.icon_home()
        self.assertTrue(svg_icon("does-not-exist").isNull())

    def test_a_missing_icon_is_not_remembered_as_a_result(self):
        # Caching a null icon would make a late install of the asset invisible
        # until the process restarts.
        root = self.icon_home()
        self.assertTrue(svg_icon("late", 8).isNull())
        (root / "icons" / "late.svg").write_text(FILL_ICON)
        self.assertFalse(svg_icon("late", 8).isNull())

    def test_a_file_that_is_not_an_svg_yields_an_empty_icon(self):
        self.icon_home(rubbish="this is not markup <<<")
        self.assertTrue(svg_icon("rubbish").isNull())

    def test_a_file_that_is_not_markup_is_only_parsed_once(self):
        # It is on disk, so nothing is going to change under us; re-parsing it
        # on every repaint is pure waste.
        self.icon_home(rubbish="this is not markup <<<")
        first = svg_icon("rubbish", 8)

        self.assertTrue(first.isNull())
        self.assertIs(svg_icon("rubbish", 8), first)

    def test_a_repaired_asset_is_picked_up_after_a_palette_change(self):
        root = self.icon_home(rubbish="this is not markup <<<")
        self.assertTrue(svg_icon("rubbish", 8).isNull())

        (root / "icons" / "rubbish.svg").write_text(FILL_ICON)
        winsteam_icons._ICON_CACHE.clear()

        self.assertFalse(svg_icon("rubbish", 8).isNull())

    def test_results_are_cached_per_name_size_and_colour(self):
        self.icon_home(cross=FILL_ICON)
        first = svg_icon("cross", 16, "#ff0000")
        self.assertIs(svg_icon("cross", 16, "#ff0000"), first)
        self.assertIsNot(svg_icon("cross", 16, "#00ff00"), first)
        self.assertIsNot(svg_icon("cross", 24, "#ff0000"), first)

    def test_the_cache_does_not_outlive_a_palette_change(self):
        self.icon_home(cross=FILL_ICON)
        dark = dominant_colours(svg_icon("cross", 8, role="text").pixmap(8, 8))
        light = self.use_theme("winsteam", "light")
        repainted = dominant_colours(
            svg_icon("cross", 8, role="text").pixmap(8, 8)
        )
        self.assertNotEqual(dark, repainted)
        self.assertEqual(repainted, {QColor(light["text"]).name()})


class SystemIconTests(IconTestCase):
    def test_a_system_icon_lookup_never_raises(self):
        self.assertIsInstance(system_icon("edit-copy"), QIcon)
        self.assertIsInstance(system_icon("no-such-icon-anywhere"), QIcon)

    def test_a_system_icon_lookup_is_only_performed_once(self):
        first = system_icon("winsteam-test-cache-probe")
        self.assertIs(system_icon("winsteam-test-cache-probe"), first)


class ThemedWidgetPropertyTests(IconTestCase):
    def test_a_button_records_what_it_asked_for(self):
        self.icon_home(cross=FILL_ICON)
        button = set_themed_icon(QPushButton(), "cross", 20, "warning")
        self.assertEqual(button.property("winsteam-icon-name"), "cross")
        self.assertEqual(button.property("winsteam-icon-size"), 20)
        self.assertEqual(button.property("winsteam-icon-role"), "warning")
        self.assertFalse(button.icon().isNull())

    def test_a_label_records_what_it_asked_for(self):
        self.icon_home(cross=FILL_ICON)
        label = set_themed_pixmap(QLabel(), "cross", 20, "accent")
        self.assertEqual(label.property("winsteam-icon-name"), "cross")
        self.assertEqual(label.property("winsteam-icon-size"), 20)
        self.assertEqual(label.property("winsteam-icon-role"), "accent")
        self.assertFalse(label.pixmap().isNull())
        self.assertEqual(
            dominant_colours(label.pixmap()),
            {QColor(self.theme["accent"]).name()},
        )

    def test_the_widget_is_returned_so_calls_can_be_chained(self):
        self.icon_home(cross=FILL_ICON)
        button = QPushButton()
        label = QLabel()
        self.assertIs(set_themed_icon(button, "cross"), button)
        self.assertIs(set_themed_pixmap(label, "cross"), label)


class SvgTemplateTests(IconTestCase):
    def test_role_tokens_are_replaced_with_the_active_colours(self):
        path = self.temp_file("wide.svg", WIDE_TEMPLATE)
        rendered = winsteam_icons._themed_svg_text(path)
        self.assertIn(self.theme["accent"], rendered)
        self.assertIn(self.theme["surface"], rendered)
        self.assertNotIn("{{accent}}", rendered)
        self.assertNotIn("{{surface}}", rendered)

    def test_the_same_template_follows_the_theme(self):
        path = self.temp_file("wide.svg", WIDE_TEMPLATE)
        dark = winsteam_icons._themed_svg_text(path)
        self.use_theme("winsteam", "light")
        self.assertNotEqual(winsteam_icons._themed_svg_text(path), dark)

    def test_a_token_that_names_nothing_is_left_untouched(self):
        # A typo in a logo must not be silently swallowed or crash startup.
        path = self.temp_file(
            "odd.svg",
            '<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4">'
            '<rect width="4" height="4" fill="{{not_a_role}}"/></svg>',
        )
        self.assertIn("{{not_a_role}}", winsteam_icons._themed_svg_text(path))

    def test_a_template_without_tokens_is_passed_through_unchanged(self):
        body = ('<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4">'
                '<rect width="4" height="4" fill="#123456"/></svg>')
        path = self.temp_file("plain.svg", body)
        self.assertEqual(winsteam_icons._themed_svg_text(path), body)

    def test_a_missing_template_is_reported_as_a_read_error(self):
        with self.assertRaises(OSError):
            winsteam_icons._themed_svg_text(
                Path(tempfile.gettempdir()) / "winsteam-absent-template.svg"
            )


class ThemedSvgRasterisationTests(IconTestCase):
    def test_the_natural_size_is_used_when_nothing_is_requested(self):
        pixmap = themed_svg_pixmap(self.temp_file("wide.svg", WIDE_TEMPLATE))
        ratio = pixmap.devicePixelRatio()
        self.assertEqual((pixmap.width() / ratio, pixmap.height() / ratio),
                         (40.0, 10.0))

    def test_a_requested_width_preserves_the_aspect_ratio(self):
        pixmap = themed_svg_pixmap(
            self.temp_file("wide.svg", WIDE_TEMPLATE), width=80
        )
        ratio = pixmap.devicePixelRatio()
        self.assertEqual((pixmap.width() / ratio, pixmap.height() / ratio),
                         (80.0, 20.0))

    def test_a_requested_height_preserves_the_aspect_ratio(self):
        pixmap = themed_svg_pixmap(
            self.temp_file("wide.svg", WIDE_TEMPLATE), height=20
        )
        ratio = pixmap.devicePixelRatio()
        self.assertEqual((pixmap.width() / ratio, pixmap.height() / ratio),
                         (80.0, 20.0))

    def test_both_dimensions_are_obeyed_when_both_are_given(self):
        pixmap = themed_svg_pixmap(
            self.temp_file("wide.svg", WIDE_TEMPLATE), width=30, height=30
        )
        ratio = pixmap.devicePixelRatio()
        self.assertEqual((pixmap.width() / ratio, pixmap.height() / ratio),
                         (30.0, 30.0))

    def test_the_rasterised_logo_uses_the_active_palette(self):
        pixmap = themed_svg_pixmap(
            self.temp_file("wide.svg", WIDE_TEMPLATE), width=40, height=10
        )
        self.assertIn(QColor(self.theme["accent"]).name(),
                      dominant_colours(pixmap))

    def test_a_missing_file_rasterises_to_nothing(self):
        self.assertIsNone(themed_svg_pixmap(
            Path(tempfile.gettempdir()) / "winsteam-absent-logo.svg"
        ))

    def test_a_directory_rasterises_to_nothing(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.assertIsNone(themed_svg_pixmap(Path(directory.name)))

    def test_markup_that_is_not_an_svg_rasterises_to_nothing(self):
        self.assertIsNone(
            themed_svg_pixmap(self.temp_file("bad.svg", "<<< not markup"))
        )

    def test_an_icon_from_a_template_is_empty_when_the_file_is_absent(self):
        self.assertTrue(themed_svg_icon(
            Path(tempfile.gettempdir()) / "winsteam-absent-logo.svg"
        ).isNull())

    def test_an_icon_from_a_template_is_populated_when_the_file_exists(self):
        icon = themed_svg_icon(self.temp_file("wide.svg", WIDE_TEMPLATE), 32)
        self.assertFalse(icon.isNull())

    def test_a_label_remembers_the_template_it_was_given(self):
        path = self.temp_file("wide.svg", WIDE_TEMPLATE)
        label = QLabel()
        pixmap = set_themed_svg(label, path, height=20)
        self.assertEqual(label.property("winsteam-svg-path"), str(path))
        self.assertEqual(label.property("winsteam-svg-height"), 20)
        self.assertEqual(label.property("winsteam-svg-width"), 0)
        self.assertIsNotNone(pixmap)
        self.assertFalse(label.pixmap().isNull())

    def test_a_label_given_an_unusable_template_keeps_its_previous_pixmap(self):
        label = QLabel()
        good = self.temp_file("wide.svg", WIDE_TEMPLATE)
        set_themed_svg(label, good, height=10)
        before = label.pixmap().cacheKey()
        self.assertIsNone(set_themed_svg(
            label, Path(tempfile.gettempdir()) / "winsteam-absent-logo.svg"
        ))
        self.assertEqual(label.pixmap().cacheKey(), before)


class RefreshTests(IconTestCase):
    def build_tree(self):
        self.icon_home(cross=FILL_ICON)
        root = QWidget()
        self.addCleanup(root.deleteLater)
        button = QPushButton(root)
        set_themed_icon(button, "cross", 8, "accent")
        label = QLabel(root)
        set_themed_pixmap(label, "cross", 8, "warning")
        logo = QLabel(root)
        set_themed_svg(logo, self.temp_file("wide.svg", WIDE_TEMPLATE), height=10)
        return root, button, label, logo

    def test_a_repaint_recolours_registered_labels(self):
        root, _button, label, _logo = self.build_tree()
        self.assertEqual(dominant_colours(label.pixmap()),
                         {QColor(self.theme["warning"]).name()})
        light = self.use_theme("winsteam", "light")
        refresh_themed_assets(root)
        self.assertEqual(dominant_colours(label.pixmap()),
                         {QColor(light["warning"]).name()})

    def test_a_repaint_recolours_registered_buttons(self):
        root, button, _label, _logo = self.build_tree()
        before = button.icon().pixmap(8, 8).toImage()
        self.use_theme("catppuccin", "light")
        refresh_themed_assets(root)
        self.assertNotEqual(button.icon().pixmap(8, 8).toImage(), before)

    def test_a_repaint_recolours_registered_logos(self):
        root, _button, _label, logo = self.build_tree()
        before = logo.pixmap().toImage()
        self.use_theme("catppuccin", "light")
        refresh_themed_assets(root)
        self.assertNotEqual(logo.pixmap().toImage(), before)

    def test_a_repaint_empties_the_tint_cache(self):
        self.icon_home(cross=FILL_ICON)
        svg_icon("cross", 8, "#ff0000")
        self.assertTrue(winsteam_icons._ICON_CACHE)
        refresh_themed_assets(QWidget())
        self.assertFalse(winsteam_icons._ICON_CACHE)

    def test_a_repaint_leaves_unregistered_widgets_alone(self):
        self.icon_home(cross=FILL_ICON)
        root = QWidget()
        self.addCleanup(root.deleteLater)
        plain = QLabel("text only", root)
        refresh_themed_assets(root)
        self.assertEqual(plain.text(), "text only")
        self.assertTrue(plain.pixmap().isNull())

    def test_a_repaint_preserves_the_registration_properties(self):
        root, button, label, logo = self.build_tree()
        self.use_theme("monochrome", "light")
        refresh_themed_assets(root)
        self.assertEqual(button.property("winsteam-icon-role"), "accent")
        self.assertEqual(label.property("winsteam-icon-size"), 8)
        self.assertEqual(logo.property("winsteam-svg-height"), 10)

    def test_repainting_the_whole_application_refreshes_the_window_icon(self):
        path = self.temp_file("wide.svg", WIDE_TEMPLATE)
        previous_property = self.app.property("winsteam-app-icon-svg")
        previous_icon = self.app.windowIcon()
        self.addCleanup(self.app.setWindowIcon, previous_icon)
        self.addCleanup(
            self.app.setProperty, "winsteam-app-icon-svg", previous_property
        )
        self.app.setProperty("winsteam-app-icon-svg", str(path))
        self.app.setWindowIcon(QIcon())
        refresh_themed_assets(self.app)
        self.assertFalse(self.app.windowIcon().isNull())

    def test_repainting_the_application_without_a_logo_leaves_the_icon_alone(self):
        previous_property = self.app.property("winsteam-app-icon-svg")
        previous_icon = self.app.windowIcon()
        self.addCleanup(self.app.setWindowIcon, previous_icon)
        self.addCleanup(
            self.app.setProperty, "winsteam-app-icon-svg", previous_property
        )
        self.app.setProperty("winsteam-app-icon-svg", None)
        self.app.setWindowIcon(QIcon())
        refresh_themed_assets(self.app)
        self.assertTrue(self.app.windowIcon().isNull())


class IconLabelTests(IconTestCase):
    def test_the_row_pairs_an_image_with_its_text(self):
        self.icon_home(cross=FILL_ICON)
        row = icon_label("cross", "Prefix location")
        labels = row.findChildren(QLabel)
        self.assertEqual(len(labels), 2)
        picture, caption = labels
        self.assertFalse(picture.pixmap().isNull())
        self.assertEqual(caption.text(), "Prefix location")

    def test_the_row_follows_the_theme_when_no_colour_is_named(self):
        self.icon_home(cross=FILL_ICON)
        row = icon_label("cross", "Prefix location")
        picture = row.findChildren(QLabel)[0]
        self.assertEqual(picture.property("winsteam-icon-name"), "cross")
        self.assertEqual(
            dominant_colours(picture.pixmap()),
            {QColor(self.theme["text"]).name()},
        )

    def test_an_explicit_colour_pins_the_row_icon(self):
        self.icon_home(cross=FILL_ICON)
        row = icon_label("cross", "Prefix location", "#ff0000")
        picture = row.findChildren(QLabel)[0]
        self.assertEqual(dominant_colours(picture.pixmap()), {"#ff0000"})
        self.assertIsNone(picture.property("winsteam-icon-name"))

    def test_a_missing_icon_still_produces_a_readable_row(self):
        self.icon_home()
        row = icon_label("does-not-exist", "Prefix location", "#ff0000")
        labels = row.findChildren(QLabel)
        self.assertTrue(labels[0].pixmap().isNull())
        self.assertEqual(labels[1].text(), "Prefix location")

    def test_the_row_is_a_widget_suitable_for_a_form_label(self):
        self.icon_home(cross=FILL_ICON)
        row = icon_label("cross", "Prefix location")
        self.assertIsInstance(row, QWidget)
        self.assertEqual(row.layout().contentsMargins().left(), 0)


if __name__ == "__main__":
    unittest.main()
