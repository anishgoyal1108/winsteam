import os
import re
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QWidget

import winsteam.ui.wizard_ui as ui
from winsteam.ui.theme import color as theme_color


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

    def test_a_sized_label_keeps_the_colour_it_was_given(self):
        label = ui.body("Careful", "#ff8800", 9)

        self.assertIn("#ff8800", label.styleSheet())
        self.assertIn("9pt", label.styleSheet())

    def test_a_semantic_colour_still_becomes_a_tone(self):
        label = ui.body("Careful", ui.WARN, 9)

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

    def test_a_theme_colour_is_kept_as_a_role_not_frozen_as_a_value(self):
        # Anything that resolves to a palette role has to stay a role, or the
        # colour stops following the theme the moment it is applied.
        for role in ("text", "muted", "accent", "success", "warning"):
            lab = ui.body("x", theme_color(role))
            self.assertEqual(lab.property("tone"), role)
            self.assertEqual(lab.styleSheet(), "")

    def test_a_colour_outside_the_palette_is_applied_directly(self):
        lab = ui.body("x", "#ff00ff")
        self.assertIn("#ff00ff", lab.styleSheet())
        self.assertIsNone(lab.property("tone"))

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


class SemanticNameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_the_short_names_resolve_to_the_active_theme(self):
        self.assertEqual(ui.INK, theme_color("text"))
        self.assertEqual(ui.DIM, theme_color("muted"))
        self.assertEqual(ui.ACCENT, theme_color("accent"))
        self.assertEqual(ui.GO, theme_color("success"))
        self.assertEqual(ui.WARN, theme_color("warning"))

    def test_the_short_names_are_the_ones_the_wizard_actually_asks_for(self):
        used = set(re.findall(r"\bui\.([A-Z]+)\b", WIZARD_SOURCE))
        for name in sorted(used):
            self.assertTrue(hasattr(ui, name), name)

    def test_an_unknown_name_is_still_an_attribute_error(self):
        with self.assertRaises(AttributeError):
            ui.MAUVE


if __name__ == "__main__":
    unittest.main()
