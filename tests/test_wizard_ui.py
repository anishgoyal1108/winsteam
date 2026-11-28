import os
import re
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QPalette
from PyQt6.QtWidgets import QApplication, QWidget

import winsteam.ui.wizard_ui as ui
from winsteam.ui.theme import apply_app_theme, color as theme_color, reset_theme


WIZARD_SOURCE = (Path(__file__).parents[1] / "winsteam" / "ui"
                 / "wizard.py").read_text()


class SheenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_a_fresh_bar_reads_as_empty(self):
        self.assertEqual(ui.Sheen().value(), 0.0)

    def test_progress_comes_back_in_the_units_it_went_in(self):
        bar = ui.Sheen()
        for pct in (0, 1, 37, 99, 100):
            bar.setValue(pct)
            self.assertAlmostEqual(bar.value(), pct)

    def test_progress_outside_the_scale_is_pulled_back_onto_it(self):
        bar = ui.Sheen()
        bar.setValue(-40)
        self.assertEqual(bar.value(), 0.0)
        bar.setValue(1e6)
        self.assertEqual(bar.value(), 100.0)

    def test_progress_reported_as_text_is_still_a_percentage(self):
        # The install parses "@@PCT 42" out of a stream, so the value handed
        # over is whatever the caller pulled off the line.
        bar = ui.Sheen()
        bar.setValue("42")
        self.assertAlmostEqual(bar.value(), 42)

    def test_switching_to_busy_does_not_discard_the_measured_value(self):
        # A stage that stops reporting percentages must not lose the progress
        # already made: the bar goes back to it when reporting resumes.
        bar = ui.Sheen()
        bar.setValue(40)
        bar.setBusy(True)
        self.assertAlmostEqual(bar.value(), 40)
        bar.setBusy(False)
        self.assertAlmostEqual(bar.value(), 40)

    def test_the_sweep_never_leaves_its_cycle(self):
        bar = ui.Sheen()
        for _ in range(2000):
            bar._tick()
            self.assertGreaterEqual(bar._phase, 0.0)
            self.assertLess(bar._phase, 1.6)

    def test_the_bar_draws_itself_in_every_state(self):
        bar = ui.Sheen()
        bar.resize(240, 8)
        for value, busy in ((0, False), (55, False), (0, True), (100, True)):
            bar.setValue(value)
            bar.setBusy(busy)
            self.assertFalse(bar.grab().isNull())


class SheenAnimationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def shown(self):
        bar = ui.Sheen()
        self.addCleanup(bar.deleteLater)
        bar.resize(240, 8)
        bar.show()
        self.addCleanup(bar.hide)
        return bar

    def test_a_bar_nobody_is_looking_at_does_not_animate(self):
        bar = ui.Sheen()
        self.addCleanup(bar.deleteLater)

        self.assertFalse(bar._timer.isActive())

    def test_a_busy_bar_on_screen_animates(self):
        bar = self.shown()
        bar.setBusy(True)

        self.assertTrue(bar._timer.isActive())

    def test_the_sweep_stops_when_the_work_does(self):
        bar = self.shown()
        bar.setBusy(True)
        bar.setBusy(False)
        bar.setValue(100)

        self.assertFalse(bar._timer.isActive())

    def test_the_sweep_stops_when_the_bar_is_taken_off_screen(self):
        bar = self.shown()
        bar.setBusy(True)
        self.assertTrue(bar._timer.isActive())

        bar.hide()

        self.assertFalse(bar._timer.isActive())


class BodyLabelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_a_tone_is_set_beside_the_size(self):
        label = ui.body("Careful", tone="warning", size=9)

        self.assertEqual(label.property("tone"), "warning")
        self.assertEqual(label.styleSheet(), "font-size:9pt;")

    def test_a_tone_survives_a_palette_where_two_tones_share_a_colour(self):
        # In monochrome dark, success and warning are the same white: a tone
        # read back from a colour came out as success.
        previous_palette = QPalette(self.app.palette())
        previous_sheet = self.app.styleSheet()
        self.addCleanup(reset_theme)
        self.addCleanup(self.app.setStyleSheet, previous_sheet)
        self.addCleanup(self.app.setPalette, previous_palette)
        apply_app_theme(self.app, {"WINSTEAM_THEME_PALETTE": "monochrome",
                                   "WINSTEAM_THEME_MODE": "dark"})
        self.assertEqual(theme_color("success"), theme_color("warning"))

        label = ui.body("x", tone="warning", size=9)

        self.assertEqual(label.property("tone"), "warning")
        self.assertIn("9pt", label.styleSheet())


class StepRailTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    TITLES = ["One", "Two", "Three", "Four", "Five"]

    def rows(self, rail):
        """(visible, title, dot stylesheet, label tone) per step row."""
        return [
            (dot.parentWidget().isVisibleTo(rail), lab.text(),
             dot.styleSheet(), lab.property("tone"))
            for dot, lab in rail._labels
        ]

    def test_only_the_current_step_is_lit(self):
        rail = ui.StepRail(self.TITLES)
        rail.set_current(2)
        rows = self.rows(rail)
        self.assertIn(theme_color("accent"), rows[2][2])
        self.assertEqual(rows[2][3], "strong")
        for other in (0, 1, 3, 4):
            self.assertNotIn(theme_color("accent"), rows[other][2])
            self.assertEqual(rows[other][3], "muted")

    def test_finished_steps_are_marked_apart_from_the_ones_still_to_come(self):
        rail = ui.StepRail(self.TITLES)
        rail.set_current(3)
        rows = self.rows(rail)
        for done in (0, 1, 2):
            self.assertIn(theme_color("success"), rows[done][2])
        self.assertIn(theme_color("border"), rows[4][2])

    def test_a_dropped_step_disappears_and_the_rest_move_up(self):
        rail = ui.StepRail(self.TITLES)
        shorter = [t for t in self.TITLES if t != "Three"]
        rail.set_titles(shorter)
        rows = self.rows(rail)
        self.assertEqual([t for visible, t, _s, _n in rows if visible], shorter)
        self.assertFalse(rows[-1][0])
        self.assertEqual(rail.titles, shorter)

    def test_the_current_step_never_points_past_the_end_of_the_rail(self):
        rail = ui.StepRail(self.TITLES)
        rail.set_current(4)
        rail.set_titles(self.TITLES[:2])
        self.assertEqual(rail.current, 1)
        self.assertIn(theme_color("accent"), self.rows(rail)[1][2])

    def test_a_step_can_come_back_after_being_dropped(self):
        rail = ui.StepRail(self.TITLES)
        rail.set_titles(self.TITLES[:3])
        rail.set_titles(self.TITLES)
        rows = self.rows(rail)
        self.assertTrue(all(visible for visible, _t, _s, _n in rows))
        self.assertEqual([t for _v, t, _s, _n in rows], self.TITLES)

    def test_an_empty_rail_lights_nothing_and_does_not_fall_over(self):
        rail = ui.StepRail(self.TITLES)
        rail.set_titles([])
        self.assertEqual(rail.current, 0)
        self.assertFalse(any(visible for visible, _t, _s, _n in self.rows(rail)))

    def test_the_dot_is_centred_in_its_cell(self):
        # The dot is drawn by a stylesheet inside a fixed 20px square, so the
        # margin has to make up whatever the dot itself does not fill.
        for diameter in range(2, 21, 2):
            style = ui._dot(theme_color("accent"), diameter)
            margin = int(re.search(r"margin:(\d+)px", style).group(1))
            radius = int(re.search(r"border-radius:(\d+)px", style).group(1))
            self.assertEqual(margin * 2 + diameter, 20)
            self.assertEqual(radius * 2, diameter)


class FadeInTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def make_widget(self):
        w = QWidget()
        w.setGeometry(11, 22, 300, 200)
        self.addCleanup(w.deleteLater)
        return w

    def test_the_page_starts_invisible_and_finishes_where_it_belongs(self):
        widget = self.make_widget()
        target = widget.geometry()
        group = ui.fade_in(widget)
        self.addCleanup(group.stop)

        self.assertEqual(group.animationCount(), 2)
        self.assertEqual(widget.graphicsEffect().opacity(), 0.0)
        slide = next(group.animationAt(i) for i in range(2)
                     if group.animationAt(i).propertyName() == b"geometry")
        self.assertEqual(slide.endValue(), target)

    def test_the_page_slides_in_from_the_offset_it_was_given(self):
        widget = self.make_widget()
        target = widget.geometry()
        group = ui.fade_in(widget, dx=40)
        self.addCleanup(group.stop)

        slide = next(group.animationAt(i) for i in range(2)
                     if group.animationAt(i).propertyName() == b"geometry")
        self.assertEqual(slide.startValue().x(), target.x() + 40)
        self.assertEqual(slide.startValue().y(), target.y())

    def test_both_halves_of_the_transition_run_for_the_same_time(self):
        widget = self.make_widget()
        group = ui.fade_in(widget, ms=90)
        self.addCleanup(group.stop)
        for i in range(group.animationCount()):
            self.assertEqual(group.animationAt(i).duration(), 90)

    def test_the_transition_is_owned_by_the_page_it_animates(self):
        # Without an owner Qt collects the group mid-flight and the page is
        # left at whatever opacity it had reached.
        widget = self.make_widget()
        group = ui.fade_in(widget)
        self.addCleanup(group.stop)
        self.assertIs(group.parent(), widget)


class TextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_headings_are_bold_wrapped_and_prominent(self):
        lab = ui.heading("Where should the prefix live?")
        self.assertTrue(lab.font().bold())
        self.assertTrue(lab.wordWrap())
        self.assertEqual(lab.property("tone"), "strong")

    def test_a_heading_takes_the_size_it_is_asked_for(self):
        self.assertEqual(ui.heading("Ready to play!", 24).font().pointSize(), 24)

    def test_body_text_wraps_and_can_be_copied_out(self):
        lab = ui.body("A location is required.")
        self.assertTrue(lab.wordWrap())
        self.assertTrue(lab.textInteractionFlags()
                        & Qt.TextInteractionFlag.TextSelectableByMouse)
        self.assertEqual(lab.text(), "A location is required.")

    def test_a_tone_is_kept_as_a_role_not_frozen_as_a_value(self):
        # A role follows the theme; a colour written into the label would not.
        for role in ("text", "muted", "accent", "success", "warning"):
            with self.subTest(role=role):
                lab = ui.body("x", role)
                self.assertEqual(lab.property("tone"), role)
                self.assertEqual(lab.styleSheet(), "")

    def test_plain_body_text_carries_no_colour_of_its_own(self):
        lab = ui.body("x")
        self.assertEqual(lab.styleSheet(), "")
        self.assertIsNone(lab.property("tone"))


class StyleSheetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_every_named_widget_in_the_wizard_is_styled(self):
        names = set(re.findall(r'setObjectName\("([^"]+)"\)', WIZARD_SOURCE))
        self.assertTrue(names)
        qss = ui.wizard_qss()
        for name in sorted(names):
            self.assertIn("#" + name, qss)

    def test_the_wizard_sheet_holds_no_second_colour_palette(self):
        # Colours belong to the theme; a hex value here would not follow it.
        self.assertNotRegex(ui.wizard_qss(), r"#[0-9a-fA-F]{3,8}\b")


class ToneVocabularyTests(unittest.TestCase):
    def test_the_module_offers_no_colour_aliases(self):
        # Pages name theme tones; no module __getattr__ turns an unknown
        # ui.<name> into a colour, so mypy checks every name the wizard uses.
        self.assertNotIn("__getattr__", vars(ui))
        for name in ("INK", "DIM", "ACCENT", "GO", "WARN"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(ui, name))


if __name__ == "__main__":
    unittest.main()
