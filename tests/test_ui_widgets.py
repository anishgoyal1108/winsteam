"""Behavioural tests for the shared widget library.

The settings surfaces compose these pieces and add no layout or confirmation
policy of their own, so wrapping, keyboard reach, the scrolling shell, and the
answer each confirmation dialog returns are all specified here.
"""
import ast
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QEvent, QPointF, Qt, QTimer
from PyQt6.QtGui import QColor, QMouseEvent, QPalette
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (
    QAbstractScrollArea, QApplication, QDialog, QDialogButtonBox, QFrame,
    QLabel, QMessageBox, QSizePolicy, QVBoxLayout, QWidget,
)

import winsteam.ui.theme
import winsteam.ui.widgets as ui
from winsteam.game_env.validation import CONFLICT, UNKNOWN, EnvEntry, EnvIssue
from winsteam.ui.theme import resolve_theme
from winsteam.game_env.ui import (
    EnvironmentWarningsPanel,
    confirm_launch_issues,
)
from winsteam.ui.widgets import (
    SettingsScrollDialog,
    SettingsSection,
    WarningConfirmationDialog,
    WrappingCheckBox,
    WrappingLabel,
    apply_screen_aware_size,
    configure_text_wrapping,
    setup_settings_window,
)

ROOT = Path(__file__).resolve().parents[1]


class UiPackageTests(unittest.TestCase):
    """winsteam/ui/ is a package of modules and not a facade: a widget is
    imported from winsteam.ui.widgets, and importing the package itself
    loads no Qt."""

    def test_importing_the_package_loads_no_qt_and_names_nothing(self):
        result = subprocess.run(
            [sys.executable, "-B", "-c",
             "import sys\n"
             "import winsteam.ui as package\n"
             "print(sorted(m for m in sys.modules if m.startswith('PyQt6')))\n"
             "print(sorted(n for n in vars(package) if not n.startswith('_')))\n"],
            cwd=ROOT, capture_output=True, text=True, timeout=60)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["[]", "[]"])

    def test_nothing_imports_a_name_from_the_package_itself(self):
        submodules = {path.stem for path in (ROOT / "winsteam" / "ui").glob("*.py")}
        files = [*(ROOT / "winsteam").rglob("*.py"), *ROOT.glob("winsteam_*.py"),
                 *(ROOT / "tests").glob("*.py")]
        offenders = []
        for path in files:
            for node in ast.walk(ast.parse(path.read_text(), str(path))):
                if (isinstance(node, ast.ImportFrom) and node.level == 0
                        and node.module == "winsteam.ui"):
                    offenders += [f"{path.relative_to(ROOT)}:{node.lineno} {alias.name}"
                                  for alias in node.names
                                  if alias.name not in submodules]

        self.assertEqual(offenders, [])


LONG_TEXT = (
    "Windows Steam runs under Proton, so a launch option that works on the "
    "native client may behave differently here and needs checking first."
)



def _screen_of(width, height):
    """A stand-in QGuiApplication reporting one screen of the given size."""
    from types import SimpleNamespace

    screen = SimpleNamespace(
        availableGeometry=lambda: SimpleNamespace(
            size=lambda: SimpleNamespace(width=lambda: width,
                                         height=lambda: height)))
    return SimpleNamespace(primaryScreen=lambda: screen)


class RendererIssue:
    def __init__(self, severity, category, key, reason):
        self.severity = severity
        self.category = category
        self.key = key
        self.reason = reason


def mouse_release(button=Qt.MouseButton.LeftButton):
    return QMouseEvent(
        QEvent.Type.MouseButtonRelease, QPointF(2, 2), QPointF(2, 2),
        button, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
    )


class WidgetTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.addCleanup(self._restore_theme, winsteam.ui.theme._active_theme)
        self.theme = resolve_theme({
            "WINSTEAM_THEME_PALETTE": "winsteam",
            "WINSTEAM_THEME_MODE": "dark",
            "WINSTEAM_THEME_ACCENT": "mauve",
        }, QPalette())
        winsteam.ui.theme._active_theme = self.theme

    @staticmethod
    def _restore_theme(theme):
        winsteam.ui.theme._active_theme = theme

    def answer_dialog(self, label, call, *, inspect=None):
        """Run a modal confirmation and press the button with this label."""
        captured = {}

        def press():
            dialog = QApplication.activeModalWidget()
            captured["dialog"] = dialog
            if inspect is not None:
                inspect(dialog)
            button = next(
                candidate for candidate in dialog.buttons()
                if candidate.text().replace("&", "") == label
            )
            button.click()

        QTimer.singleShot(0, press)
        return call(), captured.get("dialog")


class ClearLayoutTests(WidgetTestCase):
    def fill(self):
        holder = QWidget()
        self.addCleanup(holder.deleteLater)
        layout = QVBoxLayout(holder)
        widgets = [QLabel("first"), QLabel("second")]
        for widget in widgets:
            layout.addWidget(widget)
        layout.addStretch(1)
        return layout, widgets

    def test_every_item_goes_and_each_widget_is_unparented_at_once(self):
        layout, widgets = self.fill()

        ui.clear_layout(layout)

        self.assertEqual(layout.count(), 0)
        for widget in widgets:
            self.assertIsNone(widget.parent())

    def test_the_widgets_are_deleted_when_the_event_loop_runs(self):
        from PyQt6 import sip
        layout, widgets = self.fill()

        ui.clear_layout(layout)
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)

        self.assertTrue(all(sip.isdeleted(widget) for widget in widgets))


class WrappingLabelTests(WidgetTestCase):
    def test_a_wrapping_label_grows_taller_as_it_gets_narrower(self):
        # The whole point of the widget: height is a function of width, so a
        # settings column can shrink without truncating a sentence.
        label = WrappingLabel(LONG_TEXT)
        self.assertTrue(label.wordWrap())
        self.assertTrue(label.sizePolicy().hasHeightForWidth())
        self.assertGreater(label.heightForWidth(160), label.heightForWidth(640))

    def test_markup_in_the_text_is_shown_literally(self):
        # Values come from config files and command output; interpreting them
        # as rich text would both mangle them and follow embedded links.
        label = WrappingLabel("<b>PROTON_LOG</b> & <i>1</i>")
        self.assertEqual(label.textFormat(), Qt.TextFormat.PlainText)
        self.assertEqual(label.text(), "<b>PROTON_LOG</b> & <i>1</i>")

    def test_text_starts_at_the_top_left_of_its_box(self):
        label = WrappingLabel(LONG_TEXT)
        self.assertTrue(label.alignment() & Qt.AlignmentFlag.AlignLeft)
        self.assertTrue(label.alignment() & Qt.AlignmentFlag.AlignTop)

    def test_a_secondary_label_is_painted_in_the_muted_role(self):
        self.assertEqual(
            WrappingLabel("note", secondary=True).foregroundRole(),
            QPalette.ColorRole.PlaceholderText,
        )
        self.assertEqual(
            WrappingLabel("note").foregroundRole(), QPalette.ColorRole.WindowText
        )

    def test_a_selectable_label_can_be_copied_from(self):
        selectable = WrappingLabel("/srv/prefix", selectable=True)
        self.assertTrue(
            selectable.textInteractionFlags()
            & Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.assertFalse(
            WrappingLabel("/srv/prefix").textInteractionFlags()
            & Qt.TextInteractionFlag.TextSelectableByMouse
        )

    def test_a_wrapping_label_takes_a_parent_like_any_widget(self):
        parent = QWidget()
        self.assertIs(WrappingLabel("x", parent).parent(), parent)


class WrappingCheckBoxTests(WidgetTestCase):
    def test_the_text_is_reachable_from_both_the_box_and_the_label(self):
        box = WrappingCheckBox(LONG_TEXT)
        self.assertEqual(box.text(), LONG_TEXT)
        self.assertEqual(box.checkbox.accessibleName(), LONG_TEXT)
        self.assertEqual(box.label.text(), LONG_TEXT)

    def test_the_label_wraps_rather_than_forcing_the_dialog_wider(self):
        box = WrappingCheckBox(LONG_TEXT)
        self.assertTrue(box.label.wordWrap())
        self.assertGreater(
            box.label.heightForWidth(160), box.label.heightForWidth(640)
        )

    def test_the_label_is_the_checkbox_buddy_for_keyboard_users(self):
        box = WrappingCheckBox("Enable overlay")
        self.assertIs(box.label.buddy(), box.checkbox)

    def test_clicking_the_label_toggles_the_box(self):
        box = WrappingCheckBox("Enable overlay")
        self.assertFalse(box.isChecked())
        self.app.sendEvent(box.label, mouse_release())
        self.assertTrue(box.isChecked())
        self.app.sendEvent(box.label, mouse_release())
        self.assertFalse(box.isChecked())

    def test_only_the_primary_button_toggles_the_box(self):
        box = WrappingCheckBox("Enable overlay")
        self.app.sendEvent(box.label, mouse_release(Qt.MouseButton.RightButton))
        self.assertFalse(box.isChecked())

    def test_a_disabled_row_ignores_clicks_on_its_label(self):
        # Qt already withholds mouse events from disabled widgets, so the
        # handler is invoked directly to prove the guard inside it holds too.
        box = WrappingCheckBox("Enable overlay")
        box.setEnabled(False)
        box.label.mouseReleaseEvent(mouse_release())
        self.assertFalse(box.isChecked())

    def test_a_disabled_row_receives_no_click_from_the_event_loop(self):
        box = WrappingCheckBox("Enable overlay")
        box.setEnabled(False)
        self.app.sendEvent(box.label, mouse_release())
        self.assertFalse(box.isChecked())

    def test_disabling_the_row_disables_both_halves(self):
        box = WrappingCheckBox("Enable overlay")
        box.setEnabled(False)
        self.assertFalse(box.checkbox.isEnabled())
        self.assertFalse(box.label.isEnabled())
        box.setEnabled(True)
        self.assertTrue(box.checkbox.isEnabled())
        self.assertTrue(box.label.isEnabled())

    def test_the_checked_state_can_be_driven_programmatically(self):
        box = WrappingCheckBox("Enable overlay")
        box.setChecked(True)
        self.assertTrue(box.isChecked())
        box.toggle()
        self.assertFalse(box.isChecked())

    def test_state_changes_are_reported_to_listeners(self):
        box = WrappingCheckBox("Enable overlay")
        toggled, changed = [], []
        box.toggled.connect(toggled.append)
        box.stateChanged.connect(changed.append)
        box.setChecked(True)
        self.app.sendEvent(box.label, mouse_release())
        self.assertEqual(toggled, [True, False])
        self.assertEqual(len(changed), 2)

    def test_retitling_the_row_keeps_the_accessible_name_in_step(self):
        box = WrappingCheckBox("Old")
        box.setText("New wording")
        self.assertEqual(box.text(), "New wording")
        self.assertEqual(box.checkbox.accessibleName(), "New wording")


class SettingsSectionTests(WidgetTestCase):
    def test_a_section_is_titled_and_ready_to_take_content(self):
        section = SettingsSection("Compatibility")
        self.assertEqual(section.title(), "Compatibility")
        self.assertIsNotNone(section.body)
        self.assertEqual(section.body.count(), 0)

    def test_descriptions_are_added_in_order_and_wrap(self):
        section = SettingsSection("Compatibility")
        first = section.add_description("First")
        second = section.add_description("Second", secondary=True)
        self.assertEqual(section.body.count(), 2)
        self.assertIs(section.body.itemAt(0).widget(), first)
        self.assertIs(section.body.itemAt(1).widget(), second)
        self.assertIsInstance(first, WrappingLabel)
        self.assertTrue(first.wordWrap())

    def test_a_secondary_description_is_visually_de_emphasised(self):
        section = SettingsSection("Compatibility")
        self.assertEqual(
            section.add_description("Note", secondary=True).foregroundRole(),
            QPalette.ColorRole.PlaceholderText,
        )


class TextWrappingConfigurationTests(WidgetTestCase):
    def build_surface(self):
        root = QWidget()
        prose = QLabel("Some explanatory sentence", root)
        prose.setWordWrap(False)
        empty = QLabel("", root)
        pinned = QLabel("16 px", root)
        pinned.setProperty("winsteam-nowrap", True)
        return root, prose, empty, pinned

    def test_every_label_with_prose_is_made_to_wrap(self):
        root, prose, _empty, _pinned = self.build_surface()
        configure_text_wrapping(root)
        self.assertTrue(prose.wordWrap())
        self.assertTrue(prose.sizePolicy().hasHeightForWidth())
        self.assertEqual(
            prose.sizePolicy().verticalPolicy(), QSizePolicy.Policy.Minimum
        )

    def test_labels_that_opt_out_keep_their_own_geometry(self):
        # Icon holders and fixed-width readouts must not be reflowed.
        root, _prose, _empty, pinned = self.build_surface()
        configure_text_wrapping(root)
        self.assertFalse(pinned.wordWrap())

    def test_empty_labels_are_left_alone(self):
        root, _prose, empty, _pinned = self.build_surface()
        configure_text_wrapping(root)
        self.assertFalse(empty.wordWrap())

    def test_configuring_wrapping_twice_changes_nothing_further(self):
        root, prose, _empty, _pinned = self.build_surface()
        configure_text_wrapping(root)
        policy = prose.sizePolicy()
        configure_text_wrapping(root)
        self.assertEqual(prose.sizePolicy(), policy)
        self.assertTrue(prose.wordWrap())

    def test_labels_nested_any_depth_down_are_reached(self):
        root = QWidget()
        middle = QWidget(root)
        deep = QLabel("Nested explanation", middle)
        deep.setWordWrap(False)
        configure_text_wrapping(root)
        self.assertTrue(deep.wordWrap())


class SettingsWindowShellTests(WidgetTestCase):
    def build_dialog(self):
        dialog = QDialog()
        self.addCleanup(dialog.deleteLater)
        setup_settings_window(dialog)
        return dialog

    def test_the_shell_scrolls_content_and_pins_the_actions(self):
        dialog = self.build_dialog()
        self.assertTrue(dialog.scroll.widgetResizable())
        self.assertIs(dialog.scroll.widget(), dialog.content)
        self.assertIsNot(dialog.button_bar.parent(), dialog.scroll)
        self.assertIs(dialog.button_bar.parent(), dialog)

    def test_content_never_scrolls_sideways(self):
        # Horizontal scrolling in a settings pane means text was not wrapped.
        dialog = self.build_dialog()
        self.assertEqual(
            dialog.scroll.horizontalScrollBarPolicy(),
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
        )
        self.assertEqual(
            dialog.scroll.verticalScrollBarPolicy(),
            Qt.ScrollBarPolicy.ScrollBarAsNeeded,
        )
        self.assertEqual(dialog.scroll.frameShape(), QFrame.Shape.NoFrame)
        self.assertEqual(
            dialog.scroll.sizeAdjustPolicy(),
            QAbstractScrollArea.SizeAdjustPolicy.AdjustToContentsOnFirstShow,
        )

    def test_the_content_pane_is_named_so_the_stylesheet_can_paint_it(self):
        self.assertEqual(self.build_dialog().content.objectName(), "pane")

    def test_the_shell_offers_save_and_cancel(self):
        dialog = self.build_dialog()
        self.assertEqual(
            sorted(b.text().replace("&", "") for b in dialog.buttons.buttons()),
            ["Cancel", "Save"],
        )

    def test_a_fresh_shell_has_not_chosen_its_size_yet(self):
        self.assertFalse(self.build_dialog()._initial_size_applied)

    def test_the_initial_size_stays_within_the_intended_envelope(self):
        dialog = self.build_dialog()
        apply_screen_aware_size(dialog)
        self.assertTrue(dialog._initial_size_applied)
        self.assertGreaterEqual(dialog.width(), 680)
        self.assertLessEqual(dialog.width(), 980)
        self.assertGreaterEqual(dialog.height(), 540)
        self.assertLessEqual(dialog.height(), 820)

    def test_the_size_follows_the_screen_the_parent_window_is_on(self):
        # A settings window opened from the launcher belongs on the launcher's
        # monitor, not on whichever screen the system calls primary.
        parent = QWidget()
        self.addCleanup(parent.deleteLater)
        parent.show()
        self.addCleanup(parent.hide)
        dialog = QDialog(parent)
        self.addCleanup(dialog.deleteLater)
        setup_settings_window(dialog)
        apply_screen_aware_size(dialog)
        available = parent.windowHandle().screen().availableGeometry().size()
        self.assertTrue(dialog._initial_size_applied)
        self.assertLessEqual(dialog.width(), available.width())
        self.assertLessEqual(dialog.height(), available.height())
        self.assertGreaterEqual(dialog.width(), 680)
        self.assertGreaterEqual(dialog.height(), 540)

    def test_a_small_desktop_is_never_exceeded(self):
        # The minimum was applied after taking a fraction of the available
        # space, so on a narrow screen the dialog came out wider than it.
        for width, height in ((800, 600), (640, 480), (1024, 768)):
            with self.subTest(size=(width, height)):
                dialog = self.build_dialog()
                with patch.object(ui, "QGuiApplication",
                                  _screen_of(width, height)):
                    apply_screen_aware_size(dialog)

                self.assertLessEqual(dialog.width(), width)
                self.assertLessEqual(dialog.height(), height)

    def test_a_roomy_desktop_still_gets_the_intended_size(self):
        dialog = self.build_dialog()
        with patch.object(ui, "QGuiApplication",
                          _screen_of(2560, 1440)):
            apply_screen_aware_size(dialog)

        self.assertGreaterEqual(dialog.width(), 680)
        self.assertLessEqual(dialog.width(), 980)

    def test_the_empty_panel_says_the_same_thing_however_it_got_there(self):
        panel = EnvironmentWarningsPanel()
        self.addCleanup(panel.deleteLater)
        built = panel.summary.text()

        panel.set_issues([])

        self.assertEqual(panel.summary.text(), built)

    def test_the_size_is_only_chosen_once_so_a_resize_survives(self):
        dialog = self.build_dialog()
        apply_screen_aware_size(dialog)
        dialog.resize(500, 400)
        apply_screen_aware_size(dialog)
        self.assertEqual((dialog.width(), dialog.height()), (500, 400))

    def test_the_scroll_dialog_installs_the_same_shell(self):
        dialog = SettingsScrollDialog()
        self.addCleanup(dialog.deleteLater)
        self.assertIsNotNone(dialog.scroll)
        self.assertEqual(dialog.content.objectName(), "pane")
        self.assertFalse(dialog._initial_size_applied)

    def test_showing_the_scroll_dialog_wraps_its_content_and_sizes_it(self):
        dialog = SettingsScrollDialog()
        self.addCleanup(dialog.deleteLater)
        label = QLabel(LONG_TEXT, dialog.content)
        label.setWordWrap(False)
        dialog.content_layout.addWidget(label)
        dialog.show()
        self.addCleanup(dialog.hide)
        self.assertTrue(label.wordWrap())
        self.assertTrue(dialog._initial_size_applied)

    def test_finalising_the_ui_can_be_requested_without_showing(self):
        dialog = SettingsScrollDialog()
        self.addCleanup(dialog.deleteLater)
        label = QLabel("Explanation", dialog.content)
        label.setWordWrap(False)
        dialog.finalize_settings_ui()
        self.assertTrue(label.wordWrap())


class WarningConfirmationDialogTests(WidgetTestCase):
    def press(self, label, **kwargs):
        seen = {}

        def press_button():
            dialog = QApplication.activeModalWidget()
            seen["dialog"] = dialog
            box = dialog.findChild(QDialogButtonBox)
            button = next(
                candidate for candidate in box.buttons()
                if candidate.text().replace("&", "") == label
            )
            button.click()

        QTimer.singleShot(0, press_button)
        result = WarningConfirmationDialog.confirmed(
            None, "Reset prefix", "This deletes the prefix",
            "Every installed game will need downloading again.", **kwargs
        )
        return result, seen["dialog"]

    def test_acknowledging_the_warning_confirms_the_action(self):
        result, _dialog = self.press("I understand, save anyway")
        self.assertTrue(result)

    def test_cancelling_refuses_the_action(self):
        result, _dialog = self.press("Cancel")
        self.assertFalse(result)

    def test_the_dialog_blocks_the_window_behind_it(self):
        _result, dialog = self.press("Cancel")
        self.assertTrue(dialog.isModal())
        self.assertEqual(dialog.windowTitle(), "Reset prefix")

    def test_the_heading_and_the_explanation_are_both_shown(self):
        _result, dialog = self.press("Cancel")
        texts = [label.text() for label in dialog.findChildren(QLabel)]
        self.assertIn("This deletes the prefix", texts)
        self.assertIn(
            "Every installed game will need downloading again.", texts
        )

    def test_the_heading_is_emphasised_over_the_explanation(self):
        _result, dialog = self.press("Cancel")
        labels = {label.text(): label for label in dialog.findChildren(QLabel)}
        heading = labels["This deletes the prefix"]
        body = labels["Every installed game will need downloading again."]
        self.assertTrue(heading.font().bold())
        self.assertGreater(heading.font().pointSizeF(), body.font().pointSizeF())

    def test_the_warning_icon_is_exempt_from_text_wrapping(self):
        _result, dialog = self.press("Cancel")
        icons = [
            label for label in dialog.findChildren(QLabel)
            if label.property("winsteam-nowrap")
        ]
        self.assertEqual(len(icons), 1)
        self.assertFalse(icons[0].pixmap().isNull())

    def test_the_dialog_stays_wide_enough_to_read(self):
        _result, dialog = self.press("Cancel")
        self.assertGreaterEqual(dialog.minimumWidth(), 480)

    def test_the_accepting_action_can_be_relabelled(self):
        result, _dialog = self.press(
            "Delete it", accept_text="Delete it"
        )
        self.assertTrue(result)

    def test_an_omitted_label_falls_back_to_the_standard_wording(self):
        result, dialog = self.press("I understand, save anyway",
                                    accept_text=None)
        self.assertTrue(result)
        box = dialog.findChild(QDialogButtonBox)
        self.assertIn(
            "I understand, save anyway",
            [b.text().replace("&", "") for b in box.buttons()],
        )


class EnvironmentWarningsPanelTests(WidgetTestCase):
    CONFLICT_ISSUES = (
        EnvIssue(
            CONFLICT, "Low latency renderer conflict",
            EnvEntry("PROTON_DXVK_LOWLATENCY", "1", "global"),
            "Pick the low latency path that matches the renderer.",
        ),
        EnvIssue(
            CONFLICT, "Low latency renderer conflict",
            EnvEntry("PROTON_VKD3D_LOWLATENCY", "1", "game", 0),
            "Pick the low latency path that matches the renderer.",
        ),
    )
    UNKNOWN_ISSUE = EnvIssue(
        UNKNOWN, "Unrecognised variable",
        EnvEntry("MADE_UP_VARIABLE", "1", "game", 1),
        "WinSteam does not know this variable.",
    )

    def test_a_fresh_panel_shows_nothing_to_review(self):
        panel = EnvironmentWarningsPanel()
        self.assertEqual(panel.groups, [])
        self.assertTrue(panel.details_scroll.isHidden())
        self.assertEqual(panel.details.text(), "")

    def test_no_findings_hides_the_list_entirely(self):
        panel = EnvironmentWarningsPanel()
        self.assertEqual(panel.set_issues([]), [])
        self.assertTrue(panel.list.isHidden())
        self.assertTrue(panel.details_scroll.isHidden())
        self.assertIn("No environment warnings", panel.summary.text())

    def test_the_summary_counts_categories_rather_than_variables(self):
        panel = EnvironmentWarningsPanel()
        panel.set_issues(list(self.CONFLICT_ISSUES))
        self.assertIn("1 environment warning category", panel.summary.text())
        panel.set_issues([*self.CONFLICT_ISSUES, self.UNKNOWN_ISSUE])
        self.assertIn("2 environment warning categories", panel.summary.text())

    def test_each_row_names_its_category_and_the_variables_behind_it(self):
        panel = EnvironmentWarningsPanel()
        panel.set_issues(list(self.CONFLICT_ISSUES))
        text = panel.list.item(0).text()
        self.assertIn("Low latency renderer conflict", text)
        self.assertIn("PROTON_DXVK_LOWLATENCY=1 (global)", text)
        self.assertIn("PROTON_VKD3D_LOWLATENCY=1 (game)", text)

    def test_a_variable_reported_twice_is_only_listed_once(self):
        panel = EnvironmentWarningsPanel()
        panel.set_issues([self.CONFLICT_ISSUES[0], self.CONFLICT_ISSUES[0]])
        self.assertEqual(panel.list.item(0).text().count("PROTON_DXVK"), 1)

    def test_the_reason_is_available_to_pointer_and_screen_reader_users(self):
        panel = EnvironmentWarningsPanel()
        panel.set_issues(list(self.CONFLICT_ISSUES))
        item = panel.list.item(0)
        reason = self.CONFLICT_ISSUES[0].reason
        self.assertEqual(item.toolTip(), reason)
        self.assertEqual(
            item.data(Qt.ItemDataRole.AccessibleDescriptionRole), reason
        )

    def test_rows_are_tinted_by_severity_from_the_active_theme(self):
        panel = EnvironmentWarningsPanel()
        panel.set_issues([*self.CONFLICT_ISSUES, self.UNKNOWN_ISSUE])
        self.assertEqual(
            panel.list.item(0).foreground().color(),
            QColor(self.theme["warning"]),
        )
        self.assertEqual(
            panel.list.item(1).foreground().color(),
            QColor(self.theme["unknown"]),
        )

    def test_each_severity_says_which_one_it_is(self):
        panel = EnvironmentWarningsPanel()
        panel.set_issues([*self.CONFLICT_ISSUES, self.UNKNOWN_ISSUE])

        self.assertTrue(panel.list.item(0).text().startswith("Conflict:"))
        self.assertTrue(
            panel.list.item(1).text().startswith("Unrecognised:"))

    def test_the_two_severities_differ_without_any_colour_between_them(self):
        # warning and unknown are the same hue in some palettes, and every row
        # otherwise carried the same icon, prefix and shape.
        panel = EnvironmentWarningsPanel()
        with patch.object(ui, "color", return_value="#808080"):
            panel.set_issues([*self.CONFLICT_ISSUES, self.UNKNOWN_ISSUE])

        conflict = panel.list.item(0).icon().pixmap(15, 15).toImage()
        unknown = panel.list.item(1).icon().pixmap(15, 15).toImage()

        self.assertNotEqual(conflict, unknown)

    def test_the_first_category_is_selected_and_explained_immediately(self):
        panel = EnvironmentWarningsPanel()
        panel.set_issues([*self.CONFLICT_ISSUES, self.UNKNOWN_ISSUE])
        self.assertEqual(panel.list.currentRow(), 0)
        self.assertEqual(panel.details.text(), self.CONFLICT_ISSUES[0].reason)
        self.assertFalse(panel.details_scroll.isHidden())

    def test_selecting_another_category_swaps_the_explanation(self):
        panel = EnvironmentWarningsPanel()
        panel.set_issues([*self.CONFLICT_ISSUES, self.UNKNOWN_ISSUE])
        panel.list.setCurrentRow(1)
        self.assertEqual(panel.details.text(), self.UNKNOWN_ISSUE.reason)

    def test_a_selection_outside_the_list_clears_the_explanation(self):
        panel = EnvironmentWarningsPanel()
        panel.set_issues(list(self.CONFLICT_ISSUES))
        panel._show_group(-1)
        self.assertEqual(panel.details.text(), "")
        self.assertTrue(panel.details_scroll.isHidden())
        panel._show_group(99)
        self.assertEqual(panel.details.text(), "")

    def test_reloading_with_no_findings_clears_the_previous_ones(self):
        panel = EnvironmentWarningsPanel()
        panel.set_issues(list(self.CONFLICT_ISSUES))
        panel.set_issues([])
        self.assertEqual(panel.list.count(), 0)
        self.assertEqual(panel.groups, [])
        self.assertTrue(panel.details_scroll.isHidden())

    def test_reloading_replaces_rather_than_appends(self):
        panel = EnvironmentWarningsPanel()
        panel.set_issues(list(self.CONFLICT_ISSUES))
        panel.set_issues([self.UNKNOWN_ISSUE])
        self.assertEqual(panel.list.count(), 1)
        self.assertIn("MADE_UP_VARIABLE", panel.list.item(0).text())

    def test_several_reasons_in_one_category_are_all_shown(self):
        panel = EnvironmentWarningsPanel()
        panel.set_issues([
            self.CONFLICT_ISSUES[0],
            EnvIssue(
                CONFLICT, "Low latency renderer conflict",
                EnvEntry("PROTON_VKD3D_LOWLATENCY", "1", "game", 0),
                "A second, different explanation.",
            ),
        ])
        self.assertIn(self.CONFLICT_ISSUES[0].reason, panel.details.text())
        self.assertIn("A second, different explanation.", panel.details.text())


class EnvironmentConfirmationTests(WidgetTestCase):
    ISSUES = [
        EnvIssue(
            UNKNOWN, "Unrecognised variable",
            EnvEntry("MADE_UP_VARIABLE", "1", "game", 0),
            "WinSteam does not know this variable.",
        ),
        EnvIssue(
            CONFLICT, "Renderer mismatch",
            EnvEntry("PROTON_USE_WINED3D", "1", "global"),
            "This forces a renderer the game cannot use.",
        ),
    ]

    def ask(self, label, issues=None, inspect=None):
        issues = self.ISSUES if issues is None else issues
        return self.answer_dialog(
            label, lambda: confirm_launch_issues(None, issues, []),
            inspect=inspect,
        )

    def test_the_user_can_launch_despite_the_findings(self):
        result, _dialog = self.ask("Launch Anyway")
        self.assertTrue(result)

    def test_cancelling_stops_the_launch(self):
        result, _dialog = self.ask("Cancel")
        self.assertFalse(result)

    def test_cancel_is_the_safe_default_and_the_escape_route(self):
        _result, dialog = self.ask("Cancel")
        self.assertEqual(dialog.defaultButton().text().replace("&", ""), "Cancel")
        self.assertEqual(dialog.escapeButton().text().replace("&", ""), "Cancel")

    def test_the_details_carry_every_variable_and_reason(self):
        _result, dialog = self.ask("Cancel")
        details = dialog.detailedText()
        for issue in self.ISSUES:
            self.assertIn(issue.entry.key, details)
            self.assertIn(issue.category, details)
            self.assertIn(issue.reason, details)

    def test_both_severities_are_counted_separately(self):
        _result, dialog = self.ask("Cancel")
        self.assertIn("1 conflict category", dialog.informativeText())
        self.assertIn("1 unknown category", dialog.informativeText())

    def test_a_single_category_is_described_in_the_singular(self):
        _result, dialog = self.ask("Cancel", issues=[self.ISSUES[1]])
        self.assertIn("1 conflict category.", dialog.informativeText())
        self.assertNotIn("unknown", dialog.informativeText())

    def test_several_categories_are_described_in_the_plural(self):
        extra = EnvIssue(
            CONFLICT, "Another conflict",
            EnvEntry("PROTON_LOG", "1", "global"), "Second reason.",
        )
        _result, dialog = self.ask("Cancel", issues=[self.ISSUES[1], extra])
        self.assertIn("2 conflict categories", dialog.informativeText())

    def test_the_dialog_is_presented_as_a_warning(self):
        _result, dialog = self.ask("Cancel")
        self.assertEqual(dialog.icon(), QMessageBox.Icon.Warning)
        self.assertEqual(
            dialog.text(), "Some settings for this game may not work as intended"
        )


class RendererConfirmationTests(WidgetTestCase):
    ISSUES = [
        RendererIssue(CONFLICT, "Renderer mismatch", "WINSTEAM_RENDERER",
                      "Vulkan and wined3d cannot both be forced."),
        RendererIssue(CONFLICT, "Renderer mismatch", "WINSTEAM_DXWRAPPER",
                      "Vulkan and wined3d cannot both be forced."),
        RendererIssue(CONFLICT, "Overlay conflict", "WINSTEAM_OVERLAY",
                      "Two overlays cannot both inject."),
        RendererIssue(UNKNOWN, "Unrecognised option", "WINSTEAM_MYSTERY",
                      "WinSteam does not know this option."),
    ]

    def ask(self, label, issues=None):
        issues = self.ISSUES if issues is None else issues
        return self.answer_dialog(
            label, lambda: confirm_launch_issues(None, [], issues)
        )

    def test_the_user_can_launch_despite_the_findings(self):
        result, _dialog = self.ask("Launch Anyway")
        self.assertTrue(result)

    def test_cancelling_stops_the_launch(self):
        result, _dialog = self.ask("Cancel")
        self.assertFalse(result)

    def test_cancel_is_the_safe_default_and_the_escape_route(self):
        _result, dialog = self.ask("Cancel")
        self.assertEqual(dialog.defaultButton().text().replace("&", ""), "Cancel")
        self.assertEqual(dialog.escapeButton().text().replace("&", ""), "Cancel")

    def test_options_sharing_a_category_are_listed_together(self):
        _result, dialog = self.ask("Cancel")
        details = dialog.detailedText()
        self.assertIn("WINSTEAM_RENDERER, WINSTEAM_DXWRAPPER", details)
        self.assertEqual(details.count("Renderer mismatch"), 1)

    def test_a_repeated_explanation_is_only_printed_once(self):
        _result, dialog = self.ask("Cancel")
        self.assertEqual(
            dialog.detailedText().count(
                "Vulkan and wined3d cannot both be forced."
            ),
            1,
        )

    def test_every_category_reaches_the_details(self):
        _result, dialog = self.ask("Cancel")
        details = dialog.detailedText()
        self.assertIn("Unrecognised option", details)
        self.assertIn("WINSTEAM_MYSTERY", details)
        self.assertIn("WinSteam does not know this option.", details)

    def test_conflicts_are_listed_before_unknowns(self):
        unknown_first = [self.ISSUES[3], self.ISSUES[2]]
        _result, dialog = self.ask("Cancel", issues=unknown_first)
        details = dialog.detailedText()
        self.assertLess(details.index("Overlay conflict"),
                        details.index("Unrecognised option"))

    def test_the_two_severities_are_counted_separately(self):
        _result, dialog = self.ask("Cancel")
        informative = dialog.informativeText()
        self.assertIn("2 conflict categories", informative)
        self.assertIn("1 unknown", informative)

    def test_the_dialog_is_presented_as_a_warning(self):
        _result, dialog = self.ask("Cancel")
        self.assertEqual(dialog.icon(), QMessageBox.Icon.Warning)
        self.assertEqual(
            dialog.text(), "Some settings for this game may not work as intended"
        )


class ConfirmLaunchAnywayTests(WidgetTestCase):
    """The one Launch Anyway / Cancel question the launch confirms share."""

    def ask(self, label, **details):
        return self.answer_dialog(label, lambda: ui.confirm_launch_anyway(
            None, "A title", "The text", "The informative text", **details))

    def test_only_launch_anyway_answers_yes(self):
        self.assertTrue(self.ask("Launch Anyway")[0])
        self.assertFalse(self.ask("Cancel")[0])

    def test_cancel_is_the_default_and_the_escape_route(self):
        _result, dialog = self.ask("Cancel")
        self.assertEqual(dialog.defaultButton().text().replace("&", ""), "Cancel")
        self.assertEqual(dialog.escapeButton().text().replace("&", ""), "Cancel")

    def test_escape_cancels(self):
        captured = {}

        def press_escape():
            dialog = QApplication.activeModalWidget()
            captured["dialog"] = dialog
            QTest.keyClick(dialog, Qt.Key.Key_Escape)

        QTimer.singleShot(0, press_escape)
        self.assertFalse(ui.confirm_launch_anyway(None, "T", "X", "I"))
        self.assertIsNotNone(captured.get("dialog"))

    def test_the_texts_reach_a_warning_dialog(self):
        _result, dialog = self.ask("Cancel")
        self.assertEqual(dialog.windowTitle(), "A title")
        self.assertEqual(dialog.text(), "The text")
        self.assertEqual(dialog.informativeText(), "The informative text")
        self.assertEqual(dialog.icon(), QMessageBox.Icon.Warning)

    def test_details_are_set_only_when_given(self):
        _result, dialog = self.ask("Cancel", details="Every reason.")
        self.assertEqual(dialog.detailedText(), "Every reason.")
        _result, dialog = self.ask("Cancel")
        self.assertEqual(dialog.detailedText(), "")


class LaunchIssuesConfirmationTests(WidgetTestCase):
    """Environment and renderer findings share one Launch Anyway question."""

    ENV = [
        EnvIssue(UNKNOWN, "Unrecognised variable",
                 EnvEntry("MADE_UP_VARIABLE", "1", "game", 0), "Env unknown."),
        EnvIssue(CONFLICT, "Low latency conflict",
                 EnvEntry("PROTON_DXVK_LOWLATENCY", "1", "global"), "Env conflict."),
    ]
    RENDERER = [
        RendererIssue(UNKNOWN, "Unknown renderer option", "dxvk.notAThing",
                      "Renderer unknown."),
        RendererIssue(CONFLICT, "Frame limiter conflict", "dxvk.maxFrameRate",
                      "Renderer conflict."),
    ]

    def ask(self, label):
        return self.answer_dialog(
            label, lambda: confirm_launch_issues(None, self.ENV, self.RENDERER))

    def test_one_dialog_holds_both_kinds(self):
        result, dialog = self.ask("Launch Anyway")
        self.assertTrue(result)
        self.assertEqual(dialog.windowTitle(), "Settings need attention")
        details = dialog.detailedText()
        for reason in ("Env unknown.", "Env conflict.",
                       "Renderer unknown.", "Renderer conflict."):
            self.assertIn(reason, details)

    def test_every_conflict_comes_before_any_unknown(self):
        _result, dialog = self.ask("Cancel")
        details = dialog.detailedText()
        order = [details.index(reason) for reason in (
            "Env conflict.", "Renderer conflict.",
            "Env unknown.", "Renderer unknown.")]
        self.assertEqual(order, sorted(order))

    def test_the_categories_of_both_kinds_are_counted(self):
        _result, dialog = self.ask("Cancel")
        self.assertIn("2 conflict categories and 2 unknown categories",
                      dialog.informativeText())


class EmptyIssueDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_no_findings_of_either_kind_raise_no_dialog(self):
        with patch.object(ui.QMessageBox, "exec") as shown:
            self.assertTrue(confirm_launch_issues(None, [], []))
        shown.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class EnvironmentWarningScrollingTests(WidgetTestCase):
    """Both boxes have to scroll, because both routinely overflow.

    A reason is a paragraph and the panel shares a tab with the editor, so the
    details were cut off at the bottom edge with no way to reach the rest.
    That looked like the later findings were never reported, which is how a
    real bug went unnoticed for a whole round of fixes.
    """

    def _panel(self, count=1, words=1):
        panel = EnvironmentWarningsPanel()
        self.addCleanup(panel.deleteLater)
        panel.resize(600, 260)
        panel.set_issues([
            EnvIssue(
                "conflict", f"Category {index}",
                EnvEntry(f"VAR_{index}", "1", "game"),
                ("reason " * words).strip(),
            )
            for index in range(count)
        ])
        panel.show()
        QApplication.processEvents()
        return panel

    def test_a_long_reason_can_be_scrolled_rather_than_cut_off(self):
        panel = self._panel(words=200)

        self.assertGreater(panel.details_scroll.verticalScrollBar().maximum(), 0)

    def test_a_short_reason_needs_no_scrolling(self):
        panel = self._panel(words=2)

        self.assertEqual(panel.details_scroll.verticalScrollBar().maximum(), 0)

    def test_more_categories_than_fit_can_be_scrolled_to(self):
        panel = self._panel(count=25)

        self.assertGreater(panel.list.verticalScrollBar().maximum(), 0)

    def test_neither_box_ever_scrolls_sideways(self):
        """The text wraps, so a horizontal bar would only hide a wrap point."""
        panel = self._panel(count=6, words=80)

        for box in (panel.list, panel.details_scroll):
            with self.subTest(box=type(box).__name__):
                self.assertEqual(
                    box.horizontalScrollBarPolicy(),
                    Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
                )

    def test_choosing_another_category_starts_at_its_beginning(self):
        panel = self._panel(count=3, words=200)
        panel.details_scroll.verticalScrollBar().setValue(
            panel.details_scroll.verticalScrollBar().maximum()
        )

        panel.list.setCurrentRow(1)
        QApplication.processEvents()

        self.assertEqual(panel.details_scroll.verticalScrollBar().value(), 0)

    def test_the_scrolling_details_still_disappear_when_nothing_is_wrong(self):
        panel = self._panel(words=200)

        panel.set_issues([])

        self.assertTrue(panel.details_scroll.isHidden())
        self.assertTrue(panel.list.isHidden())
