import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QMimeData, Qt
from PyQt6.QtGui import QTextCursor
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from winsteam.game_env.validation import (
    CONFLICT,
    UNKNOWN,
    EnvEntry,
    EnvIssue,
    effective_environment_values,
    serialize_environment_entries,
)
from winsteam.game_env.ui import (
    EnvironmentContext, EnvironmentTextEdit, GameEnvironmentPanel,
)


KEYS = {"DXVK_HDR", "DXVK_HUD", "MANGOHUD", "PROTON_LOG"}


def _pairs(entries):
    return [f"{entry.key}={entry.value}" for entry in entries]


def _block_spans(editor, row):
    block = editor.document().findBlockByNumber(row)
    return [(run.start, run.length) for run in block.layout().formats()]


class EnvironmentTextEditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.editor = EnvironmentTextEdit(KEYS)
        self.addCleanup(self.editor.deleteLater)

    def test_paste_without_text_leaves_the_document_untouched(self):
        self.editor.setPlainText("DXVK_HDR=1")

        # A drop or paste carrying no text at all has to fall through to the
        # base editor instead of inserting an empty line.
        self.editor.insertFromMimeData(QMimeData())

        self.assertEqual(self.editor.toPlainText(), "DXVK_HDR=1")

    def test_pasting_a_block_normalizes_rows_and_keeps_blank_lines(self):
        mime = QMimeData()
        mime.setText(
            "DXVK_HDR=1 MANGOHUD=1\r\nPROTON_LOG=1\n\nWINE_WMCLASS=Café"
        )

        self.editor.insertFromMimeData(mime)

        self.assertEqual(
            self.editor.toPlainText().splitlines(),
            [
                "DXVK_HDR=1",
                "MANGOHUD=1",
                "PROTON_LOG=1",
                "",
                "WINE_WMCLASS=Café",
            ],
        )

    def test_a_byte_order_mark_never_reaches_the_first_name(self):
        self.editor.setPlainText("﻿DXVK_HDR=1")

        self.assertEqual(self.editor.toPlainText(), "DXVK_HDR=1")

    def test_rendering_the_document_again_is_stable(self):
        # Loading what the editor produced must never reshuffle the rows.
        for text in (
            "DXVK_HDR=1 MANGOHUD=1",
            "A=1\n\n\nB=Café\nC=x=y",
            "DXVK_HDR=1\nDXVK_HDR=0",
            "FOO=" + "a" * 5000,
        ):
            self.editor.setPlainText(text)
            once = self.editor.toPlainText()
            self.editor.setPlainText(once)

            self.assertEqual(self.editor.toPlainText(), once)

    def test_a_very_long_value_is_kept_on_one_row(self):
        value = "a" * 5000
        self.editor.setPlainText(f"WINEDLLOVERRIDES={value}")

        self.assertEqual(self.editor.document().blockCount(), 1)
        self.assertEqual(
            self.editor.toPlainText(), f"WINEDLLOVERRIDES={value}"
        )

    def test_completing_a_name_never_adds_a_second_equals_sign(self):
        self.editor.show()
        self.editor.setFocus()
        self.editor.setPlainText("DXVK_H=1")
        cursor = self.editor.textCursor()
        cursor.setPosition(len("DXVK_H"))
        self.editor.setTextCursor(cursor)
        QApplication.processEvents()

        QTest.keyClick(self.editor, Qt.Key.Key_Tab)
        QTest.keyClick(self.editor, Qt.Key.Key_Return)

        text = self.editor.toPlainText()
        self.assertEqual(text.count("="), 1)
        self.assertEqual(text, "DXVK_HDR=1")
        self.editor.close()

    def test_return_accepts_the_first_match_without_navigating_first(self):
        self.editor.show()
        self.editor.setFocus()
        QTest.keyClicks(self.editor, "DXVK_H")
        QApplication.processEvents()

        self.assertFalse(self.editor.completer.popup().currentIndex().isValid())

        QTest.keyClick(self.editor, Qt.Key.Key_Return)

        self.assertEqual(
            self.editor.toPlainText(), self.editor.completer.currentCompletion()
        )
        self.assertFalse(self.editor.completer.popup().isVisible())
        self.editor.close()

    def test_typing_the_equals_sign_keeps_the_completion_on_the_key(self):
        self.editor.show()
        self.editor.setFocus()
        QTest.keyClicks(self.editor, "DXVK_H")
        QApplication.processEvents()

        QTest.keyClicks(self.editor, "=1")
        QApplication.processEvents()

        # Only the name is completed, so the prefix must not grow into the
        # value that was just typed.
        self.assertEqual(self.editor.completer.completionPrefix(), "DXVK_H")
        self.assertEqual(self.editor.toPlainText(), "DXVK_H=1")
        self.editor.close()

    def test_completion_navigation_is_inert_when_nothing_matches(self):
        self.editor.completer.setCompletionPrefix("ZZZ_NO_SUCH_NAME")

        self.assertEqual(self.editor.completer.completionCount(), 0)

        self.editor._move_completion_selection(1)
        self.assertEqual(self.editor._completion_row, -1)

        self.editor._move_completion_selection(-1)
        self.assertEqual(self.editor._completion_row, -1)

        self.editor._accept_selected_completion()
        self.assertEqual(self.editor.toPlainText(), "")
        self.assertFalse(self.editor.completer.popup().isVisible())

    def test_backwards_navigation_wraps_to_the_last_match(self):
        self.editor.show()
        self.editor.setFocus()
        QTest.keyClicks(self.editor, "DXVK_H")
        QApplication.processEvents()

        QTest.keyClick(self.editor, Qt.Key.Key_Backtab)
        last = self.editor.completer.popup().currentIndex().data()
        QTest.keyClick(self.editor, Qt.Key.Key_Tab)
        wrapped = self.editor.completer.popup().currentIndex().data()

        self.assertIn(last, {"DXVK_HDR", "DXVK_HUD"})
        self.assertNotEqual(last, wrapped)
        self.editor.close()

    def test_undo_and_redo_return_the_document_to_a_known_state(self):
        self.editor.setPlainText("DXVK_HDR=1 MANGOHUD=1")
        loaded = self.editor.toPlainText()
        cursor = self.editor.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.editor.setTextCursor(cursor)
        self.editor.insertPlainText("\nPROTON_LOG=1")
        edited = self.editor.toPlainText()

        self.editor.undo()
        self.assertEqual(self.editor.toPlainText(), loaded)

        self.editor.redo()
        self.assertEqual(self.editor.toPlainText(), edited)
        self.assertEqual(self.editor.document().blockCount(), 3)

    def test_space_only_breaks_the_row_once_an_assignment_exists(self):
        self.editor.show()
        self.editor.setFocus()
        QTest.keyClicks(self.editor, "DXVK")
        QTest.keyClick(self.editor, Qt.Key.Key_Space)

        # Without an equals sign on the row the key is still being typed, so a
        # space must stay a space.
        self.assertEqual(self.editor.toPlainText(), "DXVK ")
        self.editor.close()


class GameEnvironmentPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _panel(self, text=None, renderer="", vendor="", global_text="",
               **context_kwargs):
        panel = GameEnvironmentPanel()
        self.addCleanup(panel.deleteLater)
        if text is not None:
            panel.load(
                EnvironmentContext(renderer, vendor, global_text,
                                   **context_kwargs),
                text,
            )
        return panel

    def test_a_second_load_unparents_the_rows_of_the_first_at_once(self):
        """Before the deletion runs, an old row that still has its parent is
        painted over the new ones."""
        panel = self._panel("DXVK_HDR=1", "dxvk", "nvidia")
        layout = panel.options_layout
        first = [layout.itemAt(index).widget() for index in range(layout.count())
                 if layout.itemAt(index).widget()]

        panel.load(EnvironmentContext("vkd3d", "amd"), "PROTON_LOG=1")

        self.assertTrue(first)
        self.assertEqual([row for row in first if row.parent() is not None], [])

    def test_showing_unsupported_keeps_every_assignment_across_renderers(self):
        panel = self._panel(
            "DXVK_HDR=1 UNKNOWN_LOCAL=2", "dxvk", "nvidia", "",
            allow_custom=True, show_unsupported=True,
        )
        expected = sorted(_pairs(panel.entries()))

        for renderer, vendor in (
            ("vkd3d", "nvidia"), ("opengl", "amd"), ("d7vk", "amd"), ("", ""),
        ):
            panel.load(
                EnvironmentContext(renderer, vendor, allow_custom=True,
                                   show_unsupported=True),
            )

            self.assertEqual(sorted(_pairs(panel.entries())), expected)

    def test_hiding_unsupported_stops_passing_them_to_the_game(self):
        """Turning the rows off has to turn the settings off with them.

        DXVK_HDR has no row on an OpenGL game, so there is nothing to un-tick
        and no way to discover it is still there. It used to be kept and
        launched anyway.
        """
        panel = self._panel(
            "DXVK_HDR=1 UNKNOWN_LOCAL=2", "dxvk", "nvidia", "",
            allow_custom=True,
        )
        self.assertIn("DXVK_HDR=1", _pairs(panel.entries()))

        panel.load(EnvironmentContext("opengl", "amd", "", allow_custom=True))

        self.assertEqual(sorted(_pairs(panel.entries())), ["UNKNOWN_LOCAL=2"])
        # isVisibleTo, not isVisible: the panel is never shown in a headless
        # test, so isVisible is False for every widget in it.
        self.assertTrue(panel.dropped_note.isVisibleTo(panel))
        self.assertIn("DXVK_HDR", panel.dropped_note.text())

    def test_a_dropped_assignment_comes_back_when_it_is_shown_again(self):
        panel = self._panel(
            "DXVK_HDR=1", "opengl", "amd", "", show_unsupported=True
        )

        self.assertEqual(_pairs(panel.entries()), ["DXVK_HDR=1"])
        self.assertFalse(panel.dropped_note.isVisibleTo(panel))

    def test_rebuilding_replaces_the_option_rows_instead_of_stacking_them(self):
        panel = self._panel("", "dxvk", "amd", "", allow_custom=True)
        first = len(panel._boxes)

        panel.load(EnvironmentContext("dxvk", "amd", "", allow_custom=True))

        self.assertGreater(first, 0)
        self.assertEqual(len(panel._boxes), first)
        self.assertEqual(len(panel._option_rows), first)

    def test_syntax_issues_are_empty_while_the_custom_editor_is_hidden(self):
        panel = self._panel("DXVK_HDR=1", "dxvk", "amd", "")

        self.assertFalse(panel.custom.isVisibleTo(panel))
        self.assertEqual(panel.syntax_issues(), [])

    def test_two_assignments_on_one_row_are_reported_against_that_row(self):
        panel = self._panel("", "dxvk", "amd", "", allow_custom=True)
        panel.custom.textCursor().insertText("DXVK_HUD=fps MANGOHUD=1")

        issues = panel.syntax_issues()

        self.assertEqual(
            [(issue.category, issue.entry.row) for issue in issues],
            [("Multiple assignments on one line", 0)],
        )
        self.assertEqual(issues[0].severity, CONFLICT)
        # Both assignments still round-trip so nothing typed is lost.
        self.assertEqual(
            _pairs(panel.entries()), ["DXVK_HUD=fps", "MANGOHUD=1"]
        )

    def test_blank_and_comment_rows_keep_the_row_numbering_aligned(self):
        panel = self._panel("", "dxvk", "amd", "", allow_custom=True)
        panel.custom.setPlainText("DXVK_HUD=fps\n\n# a note\nMANGOHUD=1")

        entries = panel.entries()
        issues = panel.syntax_issues()

        self.assertEqual([(e.key, e.row) for e in entries],
                         [("DXVK_HUD", 0), ("MANGOHUD", 3)])
        # A comment is not an assignment format the launcher understands.
        self.assertEqual({issue.entry.row for issue in issues}, {2})
        self.assertTrue(all(
            issue.category == "Invalid assignment" for issue in issues
        ))

    def test_duplicate_rows_are_preserved_with_the_last_one_winning(self):
        panel = self._panel(
            "", "dxvk", "amd", "", allow_custom=True
        )
        panel.custom.setPlainText("DXVK_HUD=fps\nDXVK_HUD=devinfo")

        entries = panel.entries()

        self.assertEqual(_pairs(entries), ["DXVK_HUD=fps", "DXVK_HUD=devinfo"])
        self.assertEqual(effective_environment_values(entries), {"DXVK_HUD": "devinfo"})
        self.assertEqual(
            serialize_environment_entries(entries), "DXVK_HUD=fps DXVK_HUD=devinfo"
        )

    def test_issues_without_a_row_do_not_highlight_anything(self):
        panel = self._panel("UNKNOWN_LOCAL=1", "dxvk", "amd", "", allow_custom=True)
        global_entry = EnvEntry("DXVK_HDR", "1", "global")

        panel.set_custom_issues([
            EnvIssue(CONFLICT, "Renderer mismatch", global_entry, "elsewhere"),
        ])

        self.assertEqual(panel._highlighter._severities, {})
        self.assertEqual(_block_spans(panel.custom, 0), [])
        self.assertIn("elsewhere", panel.custom.toolTip())

    def test_only_the_flagged_row_is_shaded(self):
        panel = self._panel(
            "UNKNOWN_LOCAL=1 WINE_WMCLASS=game",
            "dxvk",
            "amd",
            "",
            allow_custom=True,
        )
        entries = panel.entries()
        flagged = next(e for e in entries if e.key == "UNKNOWN_LOCAL")

        panel.set_custom_issues([
            EnvIssue(UNKNOWN, "Unknown variable", flagged, "not in the stack"),
        ])

        rows = {entry.key: entry.row for entry in entries}
        self.assertEqual(
            _block_spans(panel.custom, rows["UNKNOWN_LOCAL"]),
            [(0, len("UNKNOWN_LOCAL=1"))],
        )
        self.assertEqual(_block_spans(panel.custom, rows["WINE_WMCLASS"]), [])

    def test_clearing_the_issue_list_removes_the_shading(self):
        panel = self._panel("UNKNOWN_LOCAL=1", "dxvk", "amd", "", allow_custom=True)
        entry = panel.entries()[0]
        panel.set_custom_issues([
            EnvIssue(UNKNOWN, "Unknown variable", entry, "not in the stack"),
        ])

        panel.set_custom_issues([])

        self.assertEqual(panel._highlighter._severities, {})
        self.assertEqual(_block_spans(panel.custom, 0), [])

    def test_a_conflict_outranks_an_unknown_name_on_the_same_row(self):
        panel = self._panel("UNKNOWN_LOCAL=1", "dxvk", "amd", "", allow_custom=True)
        entry = panel.entries()[0]

        panel.set_custom_issues([
            EnvIssue(UNKNOWN, "Unknown variable", entry, "unverified"),
            EnvIssue(CONFLICT, "Renderer mismatch", entry, "wrong renderer"),
            EnvIssue(UNKNOWN, "Unknown variable", entry, "unverified again"),
        ])

        self.assertEqual(panel._highlighter._severities, {0: CONFLICT})

    def test_validating_from_the_change_signal_does_not_re_enter(self):
        panel = self._panel("", "dxvk", "amd", "", allow_custom=True)
        rounds = []

        def revalidate():
            rounds.append(len(rounds))
            panel.set_custom_issues([
                EnvIssue(UNKNOWN, "Unknown variable", entry, "unverified")
                for entry in panel.entries()
            ])

        panel.changed.connect(revalidate)
        panel.custom.setPlainText("UNKNOWN_LOCAL=1\nDXVK_HUD=fps")

        # Re-shading the document must not feed another edit back into the
        # handler that produced it.
        self.assertEqual(len(rounds), 1)
        self.assertEqual(panel._highlighter._severities, {0: UNKNOWN, 1: UNKNOWN})
        self.assertEqual(
            panel.custom.toPlainText(), "UNKNOWN_LOCAL=1\nDXVK_HUD=fps"
        )


class SetAssignmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _panel(self, text=None, renderer="", vendor="", global_text="",
               **context_kwargs):
        panel = GameEnvironmentPanel()
        self.addCleanup(panel.deleteLater)
        if text is not None:
            panel.load(
                EnvironmentContext(renderer, vendor, global_text,
                                   **context_kwargs),
                text,
            )
        return panel

    def test_a_curated_switch_is_ticked_instead_of_being_typed_out(self):
        panel = self._panel("", "dxvk", "amd", "")
        changes = []
        panel.changed.connect(lambda: changes.append(True))

        panel.set_assignment("DXVK_HDR", "1")

        self.assertEqual(_pairs(panel.entries()), ["DXVK_HDR=1"])
        self.assertEqual(panel.custom.toPlainText(), "")
        self.assertTrue(panel._boxes["DXVK_HDR=1"][0].isChecked())
        self.assertEqual(len(changes), 1)

    def test_an_uncurated_name_is_appended_to_the_custom_rows(self):
        panel = self._panel("", "dxvk", "amd", "", allow_custom=True)

        panel.set_assignment("WINE_WMCLASS", "gamewindow")

        self.assertEqual(panel.custom.toPlainText(), "WINE_WMCLASS=gamewindow")
        self.assertEqual(_pairs(panel.entries()), ["WINE_WMCLASS=gamewindow"])

    def test_setting_a_name_twice_replaces_the_row_it_already_owns(self):
        panel = self._panel("", "dxvk", "amd", "", allow_custom=True)
        panel.custom.setPlainText("WINEDEBUG=-all\nWINE_WMCLASS=first")

        panel.set_assignment("WINE_WMCLASS", "second")

        self.assertEqual(
            panel.custom.toPlainText().splitlines(),
            ["WINEDEBUG=-all", "WINE_WMCLASS=second"],
        )
        self.assertEqual(
            _pairs(panel.entries()),
            ["WINEDEBUG=-all", "WINE_WMCLASS=second"],
        )

    def test_setting_an_assignment_reveals_a_hidden_custom_editor(self):
        panel = self._panel("", "dxvk", "amd", "")

        self.assertFalse(panel.custom.isVisibleTo(panel))

        panel.set_assignment("WINE_WMCLASS", "gamewindow")

        self.assertTrue(panel.custom.isVisibleTo(panel))
        self.assertTrue(panel.custom_label.isVisibleTo(panel))
        self.assertEqual(panel.syntax_issues(), [])

    def test_a_switch_hidden_by_the_renderer_filter_falls_back_to_text(self):
        # ENABLE_LAYER_MESA_ANTI_LAG is curated but only offered to native
        # Vulkan games, so while the game renders through DXVK there is no box
        # to tick.
        panel = self._panel("", "dxvk", "amd", "", allow_custom=True)

        panel.set_assignment("ENABLE_LAYER_MESA_ANTI_LAG", "1")

        self.assertNotIn("ENABLE_LAYER_MESA_ANTI_LAG=1", panel._boxes)
        self.assertEqual(
            panel.custom.toPlainText(), "ENABLE_LAYER_MESA_ANTI_LAG=1"
        )
        self.assertEqual(
            _pairs(panel.entries()), ["ENABLE_LAYER_MESA_ANTI_LAG=1"]
        )

    def test_a_retired_switch_has_no_box_and_lands_in_the_custom_editor(self):
        """A retired name is not offered, so it cannot be ticked back on.

        PROTON_VKD3D_LOWLATENCY used to have a checkbox for DirectX 12 games.
        On the right renderer it now goes where its warning can be read.
        """
        panel = self._panel("", "vkd3d", "amd", "", allow_custom=True)

        panel.set_assignment("PROTON_VKD3D_LOWLATENCY", "1")

        self.assertNotIn("PROTON_VKD3D_LOWLATENCY=1", panel._boxes)
        self.assertEqual(
            panel.custom.toPlainText(), "PROTON_VKD3D_LOWLATENCY=1"
        )


class ReloadResetsHighlightingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _panel(self):
        panel = GameEnvironmentPanel()
        self.addCleanup(panel.deleteLater)
        return panel

    def test_the_previous_games_shading_does_not_follow_the_next_one(self):
        panel = self._panel()
        panel.load(EnvironmentContext("dxvk", "nvidia", "", allow_custom=True), "BROKEN_ONE=1")
        entry = EnvEntry("BROKEN_ONE", "1", "game", 0)
        panel.set_custom_issues([
            EnvIssue(CONFLICT, "Unknown variable", entry, "Nothing reads it."),
        ])
        self.assertTrue(panel._highlighter._severities)

        panel.load(EnvironmentContext("dxvk", "nvidia", "", allow_custom=True), "MANGOHUD=1")

        self.assertEqual(panel._highlighter._severities, {})

    def test_the_previous_games_tooltip_does_not_follow_the_next_one(self):
        panel = self._panel()
        panel.load(EnvironmentContext("dxvk", "nvidia", "", allow_custom=True), "BROKEN_ONE=1")
        entry = EnvEntry("BROKEN_ONE", "1", "game", 0)
        panel.set_custom_issues([
            EnvIssue(UNKNOWN, "Unknown variable", entry, "Nothing reads it."),
        ])
        self.assertIn("Unknown variable", panel.custom.toolTip())

        panel.load(EnvironmentContext("dxvk", "nvidia", "", allow_custom=True), "MANGOHUD=1")

        self.assertEqual(panel.custom.toolTip(), "")


class InheritedAssignmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _panel(self, text=None, renderer="", vendor="", global_text="",
               **context_kwargs):
        panel = GameEnvironmentPanel()
        self.addCleanup(panel.deleteLater)
        if text is not None:
            panel.load(
                EnvironmentContext(renderer, vendor, global_text,
                                   **context_kwargs),
                text,
            )
        return panel

    def test_an_inherited_switch_is_not_copied_into_the_custom_rows(self):
        # A per-game copy of a global assignment is dropped by the next save
        # and reload, so writing one only makes the editor disagree with what
        # is stored.
        panel = self._panel("", "dxvk", "amd", "DXVK_HDR=1", allow_custom=True)
        self.assertTrue(panel._boxes["DXVK_HDR=1"][1])

        panel.set_assignment("DXVK_HDR", "1")

        self.assertEqual(panel.custom.toPlainText(), "")
        self.assertEqual(_pairs(panel.entries()), [])

    def test_a_switch_of_its_own_is_still_ticked(self):
        panel = self._panel("", "dxvk", "amd", "", allow_custom=True)

        panel.set_assignment("DXVK_HDR", "1")

        self.assertEqual(_pairs(panel.entries()), ["DXVK_HDR=1"])


if __name__ == "__main__":
    unittest.main()


class ValuedOptionRowTests(unittest.TestCase):
    """Some switches carry a value of their own, such as a library version.

    PROTON_USE_OPTISCALER=0.9.4 is the same switch as PROTON_USE_OPTISCALER=1
    with a version attached, so it has to stay a checkbox rather than fall
    through into the free-form box, which is where a pair-keyed lookup would
    put it.
    """

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _panel(self, text=None, renderer="", vendor="", global_text="",
               **context_kwargs):
        panel = GameEnvironmentPanel()
        self.addCleanup(panel.deleteLater)
        if text is not None:
            panel.load(
                EnvironmentContext(renderer, vendor, global_text,
                                   **context_kwargs),
                text,
            )
        return panel

    def test_a_pinned_version_is_kept_on_the_switch_and_not_in_the_custom_box(self):
        panel = self._panel(
            "PROTON_USE_OPTISCALER=0.9.4", "dxvk", "nvidia", "",
            allow_custom=True,
        )

        self.assertEqual(
            _pairs(panel.entries()), ["PROTON_USE_OPTISCALER=0.9.4"]
        )
        self.assertEqual(panel.custom.toPlainText(), "")

    def test_editing_the_field_changes_the_saved_value(self):
        panel = self._panel("PROTON_USE_OPTISCALER=1", "dxvk", "nvidia", "")
        field = panel._value_fields["PROTON_USE_OPTISCALER=1"]

        field.setText("nightly")

        self.assertEqual(
            _pairs(panel.entries()), ["PROTON_USE_OPTISCALER=nightly"]
        )

    def test_clearing_the_field_falls_back_to_the_plain_switch(self):
        panel = self._panel("PROTON_USE_OPTISCALER=0.9.4", "dxvk", "nvidia", "")

        panel._value_fields["PROTON_USE_OPTISCALER=1"].setText("")

        self.assertEqual(_pairs(panel.entries()), ["PROTON_USE_OPTISCALER=1"])

    def test_a_pinned_version_survives_a_renderer_change(self):
        panel = self._panel("PROTON_USE_OPTISCALER=0.9.4", "dxvk", "nvidia", "")

        panel.load(EnvironmentContext("vkd3d", "nvidia", ""))

        self.assertEqual(
            _pairs(panel.entries()), ["PROTON_USE_OPTISCALER=0.9.4"]
        )

    def test_setting_an_assignment_fills_the_field_rather_than_the_custom_box(self):
        panel = self._panel("", "dxvk", "amd", "", allow_custom=True)

        panel.set_assignment("PROTON_HUD", "3,hide")

        self.assertIn("PROTON_HUD=3,hide", _pairs(panel.entries()))
        self.assertEqual(panel.custom.toPlainText(), "")

    def test_the_long_form_warning_reaches_the_checkbox_as_a_tooltip(self):
        panel = self._panel("", "dxvk", "nvidia", "")
        box = panel._boxes["PROTON_DXVK_SAREK=1"][0]

        self.assertIn("async branch", box.toolTip())
        self.assertIn("anti-cheat", box.toolTip())

    def test_an_inherited_value_is_shown_and_left_alone(self):
        panel = self._panel(
            "", "dxvk", "nvidia", "PROTON_USE_OPTISCALER=0.9.4"
        )
        field = panel._value_fields["PROTON_USE_OPTISCALER=1"]
        box = panel._boxes["PROTON_USE_OPTISCALER=1"][0]

        self.assertEqual(field.text(), "0.9.4")
        self.assertTrue(box.isChecked())
        self.assertFalse(box.isEnabled())
        self.assertEqual(_pairs(panel.entries()), [])


class SalkimBuildOptionRowTests(unittest.TestCase):
    """What the editor offers for wineland-11.0-20261124, and what it stopped."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _panel(self, renderer, vendor, text="", **context_kwargs):
        panel = GameEnvironmentPanel()
        self.addCleanup(panel.deleteLater)
        panel.load(
            EnvironmentContext(renderer, vendor, "", **context_kwargs), text
        )
        return panel

    def test_the_unified_upscaler_switches_are_offered_to_either_vendor(self):
        for vendor in ("nvidia", "amd"):
            with self.subTest(vendor=vendor):
                panel = self._panel("vkd3d", vendor)

                self.assertIn("PROTON_UPSCALER_UPGRADE=1", panel._boxes)
                self.assertIn("PROTON_UPSCALER_INFO=1", panel._boxes)

    def test_the_per_vendor_switches_they_replaced_have_no_row(self):
        panel = self._panel("vkd3d", "nvidia", show_unsupported=True)
        offered = {pair.partition("=")[0] for pair in panel._boxes}

        for key in (
            "PROTON_DLSS_UPGRADE", "PROTON_FSR4_UPGRADE", "PROTON_XESS_UPGRADE",
            "PROTON_FFX3_UPGRADE", "PROTON_FFX4_UPGRADE",
            "PROTON_DLSS_INDICATOR", "PROTON_FSR4_INDICATOR",
            "PROTON_VKD3D_LOWLATENCY", "LOW_LATENCY_LAYER",
            "LOW_LATENCY_LAYER_REFLEX", "VKD3D_LOW_LATENCY_OFFSET",
            "PROTON_CLOAK_OCCLUDERS",
        ):
            with self.subTest(key=key):
                self.assertNotIn(key, offered)

    def test_the_bundled_radv_switches_are_amd_only(self):
        amd = self._panel("vkd3d", "amd")
        nvidia = self._panel("vkd3d", "nvidia")

        for pair in ("PROTON_RADV=1", "AMD_USERQ=0"):
            with self.subTest(pair=pair):
                self.assertIn(pair, amd._boxes)
                self.assertNotIn(pair, nvidia._boxes)

    def test_the_hud_level_is_an_editable_value(self):
        panel = self._panel("dxvk", "nvidia", "PROTON_HUD=4")

        self.assertEqual(panel._value_fields["PROTON_HUD=1"].text(), "4")
        self.assertEqual(_pairs(panel.entries()), ["PROTON_HUD=4"])

    def test_the_cursor_scale_is_an_editable_value(self):
        panel = self._panel("dxvk", "nvidia", "PROTON_WAYLAND_CURSOR_SCALE=1.5")

        field = panel._value_fields["PROTON_WAYLAND_CURSOR_SCALE=2"]
        self.assertEqual(field.text(), "1.5")
        self.assertEqual(
            _pairs(panel.entries()), ["PROTON_WAYLAND_CURSOR_SCALE=1.5"]
        )

    def test_the_overlay_bridge_switches_are_not_offered(self):
        """They are inert under WinSteam, so a checkbox would be a decoration."""
        panel = self._panel("vulkan", "nvidia", show_unsupported=True)
        offered = {pair.partition("=")[0] for pair in panel._boxes}

        for key in (
            "PROTON_WAYLAND_STEAM_OVERLAY", "PROTON_WAYLAND_OPENGL_OVERLAY",
            "PROTON_WAYLAND_VULKAN_LAYER_ORDER", "WINE_GRAPHICS_DRIVER",
            "PROTON_BUILD_NAME",
        ):
            with self.subTest(key=key):
                self.assertNotIn(key, offered)

    def test_the_new_names_complete_in_the_custom_editor(self):
        panel = self._panel("dxvk", "nvidia", allow_custom=True)
        offered = set(panel.custom.completer.model().stringList())

        for key in (
            "PROTON_UPSCALER_UPGRADE", "PROTON_WAYLAND_STEAM_OVERLAY",
            "ENABLE_VK_LAYER_VALVE_steam_overlay_1",
            "DISABLE_VK_LAYER_VALVE_steam_overlay_1", "WINE_HIDE_AMD_CPU",
            "WINE_GRAPHICS_DRIVER", "PROTON_BUILD_NAME", "AMD_USERQ",
        ):
            with self.subTest(key=key):
                self.assertIn(key, offered)
        self.assertNotIn("PROTON_TRACE_EXEC", offered)
        self.assertNotIn("PROTON_DLSS_UPGRADE", offered)

    def test_the_hdr_switch_says_the_launch_sets_it_and_names_the_opposite(self):
        panel = self._panel("dxvk", "nvidia")
        tooltip = panel._boxes["DXVK_HDR=1"][0].toolTip()

        self.assertIn("The launch sets this by itself", tooltip)
        self.assertIn("a monitor ticked under HDR is in HDR", tooltip)
        self.assertIn("DXVK_NO_HDR=1", tooltip)
        self.assertNotIn("needs no variable", tooltip)

    def test_the_proton_config_file_is_mentioned_where_variables_are_edited(self):
        """salkim's own store is said out loud, and so is that it is not read."""
        panel = self._panel("dxvk", "nvidia", allow_custom=True)

        for widget in (panel.search, panel.custom_label):
            with self.subTest(widget=type(widget).__name__):
                self.assertIn("proton/config.ini", widget.toolTip())
                self.assertIn("does not read or write", widget.toolTip())
                self.assertIn("[global]", widget.toolTip())
