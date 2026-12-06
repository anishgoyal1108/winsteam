import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QByteArray, QProcess, Qt
from PyQt6.QtGui import QAction, QIcon, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QTabWidget,
    QWidget,
)

import winsteam.gpu as winsteam_gpu
from winsteam.game_env.validation import EnvEntry, EnvIssue
from winsteam.severity import ConfigIssue
from winsteam.flatpak import SandboxEnvironment
from winsteam.renderer.ui import RendererWarningsPanel
from winsteam.ui.theme import color
from winsteam.game_env.ui import EnvironmentWarningsPanel
from winsteam.gpu import Gpu
import winsteam.games as games_module


import winsteam_launcher as launcher
import winsteam.settings.ui as settings_ui


class FakeToast:
    def __init__(self):
        self.messages = []

    def show_message(self, text, msecs=4000, kind="info"):
        self.messages.append((text, msecs, kind))


class FakeEnvPanel:
    def __init__(self, entries=(), syntax_issues=()):
        self._entries = list(entries)
        self._syntax_issues = list(syntax_issues)
        self.assignments = {}
        self.custom_issues = None
        self.loaded = None

    def entries(self):
        return list(self._entries)

    def syntax_issues(self):
        return list(self._syntax_issues)

    def set_assignment(self, key, value):
        self.assignments[key] = value

    def set_custom_issues(self, issues):
        self.custom_issues = list(issues)

    def load(self, context, text=None):
        self.loaded = (context, text)


class FakeProcess:
    """Stands in for QProcess so nothing is ever actually started."""

    instances = []
    ProcessChannelMode = QProcess.ProcessChannelMode

    def __init__(self, parent=None):
        self.parent = parent
        self.started = None
        self.environment = None
        self.channel_mode = None
        self.ready_read = []
        self.finished_slots = []
        self.readyRead = SimpleNamespace(connect=self.ready_read.append)
        self.finished = SimpleNamespace(connect=self.finished_slots.append)
        FakeProcess.instances.append(self)

    def setProcessChannelMode(self, mode):
        self.channel_mode = mode

    def setProcessEnvironment(self, environment):
        self.environment = environment

    def start(self, program, args):
        self.started = (program, list(args))

    def readAll(self):
        return QByteArray(b"")


class FakeRunner:
    """Stands in for winsteam.logs.Runner so nothing is ever started."""

    instances = []

    def __init__(self, parent, on_output=None, on_finished=None,
                 log_path=None):
        self.parent = parent
        self.on_output = on_output
        self.on_finished = on_finished
        self.log_path = log_path
        self.started = None
        self.env_extra = None
        self.released = False
        FakeRunner.instances.append(self)

    def release(self):
        self.released = True

    def start(self, program, args, label="", env_extra=None):
        self.started = (program, list(args))
        self.env_extra = env_extra
        return True


def gpu_combo(cards=("card0", "card1")):
    combo = QComboBox()
    for card in cards:
        combo.addItem(card, card)
    return combo


def renderer_combo():
    combo = QComboBox()
    for key, label, _note in launcher.RENDERERS:
        combo.addItem(label, key)
    combo.setCurrentIndex(-1)
    return combo


def launcher_stand_in(**attrs):
    """A stand-in window holding the state Launcher.__init__ declares, with ATTRS on top."""
    state = dict(
        current=None, proc=None, _auto_renderer="", _no_windows_build=False,
        _loading_renderer=False, _loading_game=False,
        _force_stop_process=None, _restart_for_gpu_alignment=False,
        _client_runner=None, _proc_game="", _offered_why="",
        _stopped_for_close=False, _close_when_stopped=False,
        env_panel=None, compatibility=None, renderer_warnings=None,
        toast=None, _gate_sub=None, gate_path=None,
        _install_states={}, _art_icons={}, _layers=None, _sandbox=None,
        _offered_gpu=None, _default_gpu="", hdr_backend="none",
        outputs=None, _hdr_want=[], _not_installed=False,
        _needs_update=False, _update_reason="", _update_tag="", session_note="",
    )
    state.update(attrs)
    return SimpleNamespace(**state)


def bind(window, *names):
    """Give a stand-in window the real methods it calls on itself."""
    for name in names:
        setattr(window, name,
                MethodType(getattr(launcher.Launcher, name), window))
    return window


def output_row(name, connected=True, hdr_capable=True, source="kde"):
    """One display.Output as the desktop reported it; source "drm" is one it does not use."""
    return launcher.display.Output(name=name, connected=connected,
                                   hdr_capable=hdr_capable, source=source)


def hdr_list(entries):
    """entries: [(output name, checked)]"""
    widget = QListWidget()
    for name, checked in entries:
        from PyQt6.QtWidgets import QListWidgetItem

        item = QListWidgetItem(name)
        item.setData(Qt.ItemDataRole.UserRole, name)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(
            Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        )
        widget.addItem(item)
    return widget


class LauncherWidgetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        FakeProcess.instances.clear()
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, True))


class ToastTests(LauncherWidgetTest):
    def make_toast(self, parent=True):
        # Held on the test case: a toast whose parent is collected loses its timer mid-test.
        self.parent = QWidget() if parent else None
        if self.parent is not None:
            self.parent.resize(900, 600)
        self.toast = launcher.Toast(self.parent)
        self.addCleanup(self.toast._timer.stop)
        return self.parent, self.toast

    def test_a_message_is_shown_and_raised_into_view(self):
        parent, toast = self.make_toast()

        toast.show_message("Settings saved", 3500, "good")

        self.assertEqual(toast.label.text(), "Settings saved")
        self.assertTrue(toast.isVisibleTo(parent))
        self.assertEqual(toast.property("tone"), "success")

    def test_every_message_kind_maps_onto_a_semantic_tone(self):
        _parent, toast = self.make_toast()
        for kind, tone in (("good", "success"), ("warn", "warning"),
                           ("info", "info"), ("anything else", "info")):
            with self.subTest(kind=kind):
                toast.show_message("hello", 1000, kind)
                self.assertEqual(toast.property("tone"), tone)

    def test_a_long_message_stays_within_the_readable_width(self):
        _parent, toast = self.make_toast()

        toast.show_message("a very long message " * 20)

        self.assertLessEqual(toast.width(), 420)
        self.assertGreaterEqual(toast.width(), 220)

    def test_the_toast_sits_inside_the_top_right_corner_of_its_parent(self):
        parent, toast = self.make_toast()

        toast.show_message("hello")

        self.assertEqual(toast.y(), 18)
        self.assertEqual(toast.x(), parent.width() - toast.width() - 18)
        self.assertGreaterEqual(toast.x(), 0)

    def test_a_parentless_toast_does_not_try_to_position_itself(self):
        _parent, toast = self.make_toast(parent=False)

        toast.reposition()

        self.assertEqual(toast.pos().x(), 0)


class LibraryListTests(LauncherWidgetTest):
    def make_window(self, games, filter_text="", installed_only=False):
        window = SimpleNamespace(
            games=games,
            filter=QLineEdit(filter_text),
            installed_only=QCheckBox(),
            list=QListWidget(),
            count_lbl=QLabel(),
            current=None,
            _sort_mode="alphabetical",
            _sort_descending=False,
            game_metadata={},
            last_played={},
            _install_states={},
            _art_icons={},
        )
        window.installed_only.setChecked(installed_only)
        return bind(window, "_game_list_item")

    def refill(self, window, states=None):
        states = states or {}
        with (
            patch.object(launcher, "art_icon", return_value=None),
            patch.object(
                launcher, "install_verdict",
                side_effect=lambda installdir, metadata: (states.get(
                    installdir, "ready"), ""),
            ),
        ):
            launcher.Launcher.refill(window)
        return [window.list.item(i) for i in range(window.list.count())]

    def test_each_game_is_judged_with_what_the_app_cache_says(self):
        # install_verdict() needs the depot platforms to tell a Linux build that ships an .exe.
        window = self.make_window({"220": ("Half-Life 2", "Half-Life 2")})
        window.game_metadata = {"220": {"name": "Half-Life 2", "type": "game",
                                        "release_date": 0,
                                        "depots": {"221": ("linux",)}}}
        asked = Mock(return_value=("ready", ""))

        with (
            patch.object(launcher, "art_icon", return_value=None),
            patch.object(launcher, "install_verdict", asked),
        ):
            launcher.Launcher.refill(window)

        asked.assert_called_once_with("Half-Life 2", window.game_metadata)
        self.assertIs(asked.call_args.args[1], window.game_metadata)

    def test_the_install_tree_is_walked_once_per_game_not_once_per_keystroke(self):
        window = self.make_window({
            "220": ("Half-Life 2", "Half-Life 2"),
            "440": ("Team Fortress 2", "Team Fortress 2"),
        })
        counter = Mock(side_effect=lambda installdir, metadata: ("ready", ""))

        with (
            patch.object(launcher, "art_icon", return_value=None),
            patch.object(launcher, "install_verdict", counter),
        ):
            for text in ("", "h", "ha", "hal"):
                window.filter.setText(text)
                launcher.Launcher.refill(window)

        self.assertEqual(counter.call_count, 2)

    def test_the_header_art_is_decoded_once_per_game(self):
        window = self.make_window({"220": ("Half-Life 2", "Half-Life 2")})
        counter = Mock(return_value=None)

        with (
            patch.object(launcher, "art_icon", counter),
            patch.object(launcher, "install_verdict", return_value=("ready", "")),
        ):
            for _ in range(4):
                launcher.Launcher.refill(window)

        self.assertEqual(counter.call_count, 1)

    def test_a_refresh_forgets_what_it_remembered(self):
        window = self.make_window({"220": ("Half-Life 2", "Half-Life 2")})
        window.reload_game_data = lambda: None
        counter = Mock(side_effect=lambda installdir, metadata: ("ready", ""))

        with (
            patch.object(launcher, "art_icon", return_value=None),
            patch.object(launcher, "install_verdict", counter),
        ):
            launcher.Launcher.refill(window)
            window._install_states = {}
            window._art_icons = {}
            launcher.Launcher.refill(window)

        self.assertEqual(counter.call_count, 2)

    def test_an_empty_library_says_so_instead_of_looking_broken(self):
        window = self.make_window({})

        items = self.refill(window)

        self.assertEqual(items, [])
        self.assertEqual(window.count_lbl.text(), "0 of 0 games")

    def test_each_row_carries_its_appid_for_later_lookup(self):
        window = self.make_window({"220": ("Half-Life 2", "Half-Life 2")})

        items = self.refill(window)

        self.assertEqual(items[0].data(Qt.ItemDataRole.UserRole), "220")
        self.assertIn("Half-Life 2", items[0].text())
        self.assertEqual(items[0].toolTip(), "appid 220")

    def test_the_filter_matches_a_title_regardless_of_case(self):
        window = self.make_window(
            {"1": ("Half-Life 2", "a"), "2": ("Portal", "b")}, filter_text="HALF"
        )

        items = self.refill(window)

        self.assertEqual([i.data(Qt.ItemDataRole.UserRole) for i in items], ["1"])
        self.assertEqual(window.count_lbl.text(), "1 of 2 games")

    def test_the_filter_also_accepts_an_appid(self):
        window = self.make_window(
            {"220": ("Half-Life 2", "a"), "400": ("Portal", "b")},
            filter_text="400",
        )

        items = self.refill(window)

        self.assertEqual([i.data(Qt.ItemDataRole.UserRole) for i in items], ["400"])

    def test_a_filter_matching_nothing_leaves_an_empty_list(self):
        window = self.make_window({"220": ("Half-Life 2", "a")},
                                  filter_text="no such game")

        self.assertEqual(self.refill(window), [])
        self.assertEqual(window.count_lbl.text(), "0 of 1 games")

    def test_installed_only_hides_absent_games_but_keeps_pending_ones(self):
        window = self.make_window(
            {
                "1": ("Ready", "ready-dir"),
                "2": ("Pending", "pending-dir"),
                "3": ("Absent", ""),
            },
            installed_only=True,
        )

        items = self.refill(window, {"pending-dir": "needs-update", "": "missing"})

        self.assertEqual(
            sorted(i.data(Qt.ItemDataRole.UserRole) for i in items), ["1", "2"]
        )

    def test_a_game_that_is_not_installed_is_shown_muted_with_an_explanation(self):
        window = self.make_window({"1": ("Absent", "")})

        items = self.refill(window, {"": "missing"})

        self.assertEqual(items[0].foreground().color().name(), color("disabled"))
        self.assertIn("Not installed", items[0].toolTip())

    def test_titles_with_unusual_characters_are_listed_verbatim(self):
        names = {
            "1": ('He said "hi"', "a"),
            "2": ("UNDERTALE — あ", "b"),
            "3": ("A" * 400, "c"),
        }
        window = self.make_window(names)

        items = self.refill(window)

        listed = {i.data(Qt.ItemDataRole.UserRole): i.text().strip() for i in items}
        self.assertEqual(listed, {k: v[0] for k, v in names.items()})

    def test_two_games_sharing_a_title_both_stay_in_the_list(self):
        window = self.make_window({"1": ("Doom", "a"), "2": ("Doom", "b")})

        items = self.refill(window)

        self.assertEqual(
            sorted(i.data(Qt.ItemDataRole.UserRole) for i in items), ["1", "2"]
        )

    def test_the_selected_game_stays_selected_across_a_refill(self):
        window = self.make_window({"1": ("Alpha", "a"), "2": ("Beta", "b")})
        window.current = "2"

        self.refill(window)

        self.assertEqual(
            window.list.currentItem().data(Qt.ItemDataRole.UserRole), "2"
        )

    def test_refilling_does_not_emit_a_selection_change(self):
        window = self.make_window({"1": ("Alpha", "a")})
        seen = []
        window.list.currentItemChanged.connect(lambda *a: seen.append(a))

        self.refill(window)

        self.assertEqual(seen, [])

    def test_available_artwork_is_used_as_the_row_thumbnail(self):
        window = self.make_window({"220": ("Half-Life 2", "Half-Life 2")})

        with (
            patch.object(launcher, "art_icon",
                         return_value=QIcon(QPixmap(88, 41))),
            patch.object(launcher, "install_verdict", return_value=("ready", "")),
        ):
            launcher.Launcher.refill(window)

        self.assertFalse(window.list.item(0).icon().isNull())

    def test_a_pending_game_without_artwork_still_gets_a_warning_marker(self):
        window = self.make_window({"220": ("Half-Life 2", "Half-Life 2")})

        items = self.refill(window, {"Half-Life 2": "needs-update"})

        self.assertFalse(items[0].icon().isNull())

    def test_the_sort_order_chosen_in_the_menu_is_the_order_shown(self):
        window = self.make_window({"1": ("Alpha", "a"), "2": ("Beta", "b")})
        window._sort_mode = "alphabetical"
        window._sort_descending = True

        items = self.refill(window)

        self.assertEqual(
            [i.data(Qt.ItemDataRole.UserRole) for i in items], ["2", "1"]
        )


class SortControlTests(LauncherWidgetTest):
    def make_window(self, mode="alphabetical", descending=False):
        window = SimpleNamespace(
            _sort_mode=mode,
            _sort_descending=descending,
            sort_btn=QPushButton(),
            sort_direction_btn=QPushButton(),
            sort_actions={m: QAction(label) for m, label
                          in launcher.SORT_LABELS.items()},
            refill=Mock(),
        )
        for action in window.sort_actions.values():
            action.setCheckable(True)
        return bind(window, "_update_sort_controls")

    def test_the_button_names_the_active_mode_and_ticks_only_that_entry(self):
        window = self.make_window("recently-played")

        launcher.Launcher._update_sort_controls(window)

        self.assertIn("Recently played", window.sort_btn.text())
        checked = [m for m, a in window.sort_actions.items() if a.isChecked()]
        self.assertEqual(checked, ["recently-played"])

    def test_the_direction_button_describes_what_a_click_will_do(self):
        window = self.make_window(descending=False)

        launcher.Launcher._update_sort_controls(window)

        self.assertEqual(window.sort_direction_btn.accessibleName(),
                         "Sort ascending")
        self.assertIn("reverse", window.sort_direction_btn.toolTip())

        window._sort_descending = True
        launcher.Launcher._update_sort_controls(window)

        self.assertEqual(window.sort_direction_btn.accessibleName(),
                         "Sort descending")

    def test_choosing_a_mode_applies_it_and_redraws_the_list(self):
        window = self.make_window()

        launcher.Launcher.set_sort_mode(window, "release-date")

        self.assertEqual(window._sort_mode, "release-date")
        window.refill.assert_called_once_with()

    def test_a_mode_that_does_not_exist_is_ignored(self):
        window = self.make_window()

        launcher.Launcher.set_sort_mode(window, "by-vibes")

        self.assertEqual(window._sort_mode, "alphabetical")
        window.refill.assert_not_called()

    def test_toggling_the_direction_flips_it_and_redraws_the_list(self):
        window = self.make_window(descending=False)

        launcher.Launcher.toggle_sort_direction(window)
        self.assertTrue(window._sort_descending)

        launcher.Launcher.toggle_sort_direction(window)
        self.assertFalse(window._sort_descending)
        self.assertEqual(window.refill.call_count, 2)

    def test_recently_played_starts_with_the_newest_game(self):
        window = self.make_window()

        launcher.Launcher.set_sort_mode(window, "recently-played")

        self.assertTrue(window._sort_descending)
        self.assertEqual(window.sort_direction_btn.accessibleName(),
                         "Sort descending")

    def test_release_date_starts_with_the_newest_game(self):
        window = self.make_window()

        launcher.Launcher.set_sort_mode(window, "release-date")

        self.assertTrue(window._sort_descending)

    def test_alphabetical_starts_at_a_again(self):
        window = self.make_window("recently-played", descending=True)

        launcher.Launcher.set_sort_mode(window, "alphabetical")

        self.assertFalse(window._sort_descending)
        self.assertEqual(window.sort_direction_btn.accessibleName(),
                         "Sort ascending")

    def test_choosing_the_active_mode_again_keeps_a_reversed_order(self):
        window = self.make_window("recently-played", descending=False)

        launcher.Launcher.set_sort_mode(window, "recently-played")

        self.assertFalse(window._sort_descending)
        window.refill.assert_called_once_with()


class SelectionTests(LauncherWidgetTest):
    def make_window(self):
        stack = QStackedWidget()
        stack.addWidget(QWidget())
        stack.addWidget(QWidget())
        return SimpleNamespace(
            current=None,
            right_stack=stack,
            list=QListWidget(),
            load_current=Mock(),
        )

    def test_selecting_nothing_returns_the_panel_to_its_empty_state(self):
        window = self.make_window()
        window.current = "220"

        launcher.Launcher.select(window, None)

        self.assertIsNone(window.current)
        self.assertEqual(window.right_stack.currentIndex(), 0)
        window.load_current.assert_not_called()

    def test_selecting_a_row_opens_that_game_in_the_editor(self):
        from PyQt6.QtWidgets import QListWidgetItem

        window = self.make_window()
        item = QListWidgetItem("Half-Life 2")
        item.setData(Qt.ItemDataRole.UserRole, "220")

        launcher.Launcher.select(window, item)

        self.assertEqual(window.current, "220")
        self.assertEqual(window.right_stack.currentIndex(), 1)
        window.load_current.assert_called_once_with()

    def test_restoring_nothing_is_a_no_op(self):
        window = self.make_window()

        launcher.Launcher._restore_current_game(window, "")

        self.assertIsNone(window.current)
        window.load_current.assert_not_called()

    def test_a_game_still_in_the_list_is_selected_again(self):
        from PyQt6.QtWidgets import QListWidgetItem

        window = self.make_window()
        for appid in ("1", "2"):
            item = QListWidgetItem(appid)
            item.setData(Qt.ItemDataRole.UserRole, appid)
            window.list.addItem(item)

        launcher.Launcher._restore_current_game(window, "2")

        self.assertEqual(
            window.list.currentItem().data(Qt.ItemDataRole.UserRole), "2"
        )

    def test_a_game_filtered_out_of_the_list_keeps_its_editor_open(self):
        window = self.make_window()

        launcher.Launcher._restore_current_game(window, "220")

        self.assertEqual(window.current, "220")
        self.assertEqual(window.right_stack.currentIndex(), 1)
        window.load_current.assert_called_once_with()


class RefreshReloadsTests(LauncherWidgetTest):
    """A refresh has to reload the open game, not just re-select its row."""

    def make_window(self, appids=("1", "2")):
        from PyQt6.QtWidgets import QListWidgetItem

        stack = QStackedWidget()
        stack.addWidget(QWidget())
        stack.addWidget(QWidget())
        window = SimpleNamespace(
            current=None,
            right_stack=stack,
            list=QListWidget(),
            load_current=Mock(),
        )
        for appid in appids:
            item = QListWidgetItem(appid)
            item.setData(Qt.ItemDataRole.UserRole, appid)
            window.list.addItem(item)
        return window

    def test_the_open_game_is_reloaded_even_when_its_row_is_already_current(self):
        # refill() re-selects with signals blocked, so the already-current row emits nothing.
        window = self.make_window()
        window.list.setCurrentRow(1)

        launcher.Launcher._restore_current_game(window, "2")

        self.assertEqual(window.current, "2")
        window.load_current.assert_called_once_with()

    def test_a_row_that_really_changes_is_reloaded_exactly_once(self):
        window = self.make_window()
        window.list.setCurrentRow(0)
        window.list.currentItemChanged.connect(
            lambda item, _prev=None: launcher.Launcher.select(window, item))

        launcher.Launcher._restore_current_game(window, "2")

        self.assertEqual(window.current, "2")
        window.load_current.assert_called_once_with()


class HdrOutputProblemsTests(unittest.TestCase):
    """hdr_output_problems says what winsteam_hdr.py will skip, from the rows reported."""

    def test_a_connected_output_without_hdr_support_is_named(self):
        problems = launcher.hdr_output_problems(
            ["DP-1"], [output_row("DP-1", hdr_capable=False)])

        self.assertEqual(problems, [
            "HDR output DP-1 does not report HDR support in its EDID. The "
            "HDR switch will do nothing and the game will run in SDR."])

    def test_an_output_the_desktop_did_not_report_is_named_with_the_others(self):
        problems = launcher.hdr_output_problems(
            ["HDMI-A-1"], [output_row("DP-2"), output_row("DP-1")])

        self.assertEqual(len(problems), 1)
        self.assertIn("HDMI-A-1 is not among the outputs this desktop reports "
                      "(DP-1, DP-2)", problems[0])

    def test_outputs_the_switch_acts_on_have_nothing_said(self):
        rows = [output_row("DP-1"), output_row("DP-2", source="drm")]
        self.assertEqual(launcher.hdr_output_problems(["DP-1"], rows), [])
        # Without a compositor answer no output is ruled out as unused.
        rows = [output_row("DP-1", source="drm")]
        self.assertEqual(launcher.hdr_output_problems(["DP-1"], rows), [])


class WarningBannerTests(LauncherWidgetTest):
    # What the launcher read from the app cache, passed on by check_warnings().
    metadata = {"220": {"name": "Half-Life 2", "type": "game",
                        "release_date": 0,
                        "depots": {"221": ("windows",)}}}

    def make_window(self, outputs=(), backend="kde"):
        return bind(launcher_stand_in(
            outputs=list(outputs),
            hdr_backend=backend,
            game_metadata=self.metadata,
            warn=QLabel(),
            warn_box=QWidget(),
            warn_icon=QLabel(),
            launch_btn=QPushButton(),
            folder_btn=QPushButton(),
        ), "_warning_messages", "_style_warning_box", "_show_warnings")

    def check(self, window, installdir, hdr, state="ready", reason=""):
        with (
            patch.object(launcher, "install_verdict",
                         return_value=(state, reason)) as asked,
        ):
            launcher.Launcher.check_warnings(window, "220", installdir, hdr)
        self.verdict_asked = asked

    def test_the_word_about_the_session_follows_the_games_own_warnings(self):
        window = self.make_window(outputs=[])
        window.session_note = "about the session"

        self.check(window, "Half-Life 2", ["DP-1"])

        lines = window.warn.text().split("\n")
        self.assertGreater(len(lines), 1)
        self.assertIn("DP-1", lines[0])
        self.assertEqual(lines[-1], "about the session")
        self.assertTrue(window.launch_btn.isEnabled())

    def test_the_word_about_the_session_alone_shows_the_line_and_keeps_play(self):
        window = self.make_window(outputs=[output_row("DP-1")])
        window.session_note = "about the session"

        self.check(window, "Half-Life 2", [])

        self.assertEqual(window.warn.text(), "about the session")
        self.assertFalse(window.warn_box.isHidden())
        self.assertTrue(window.launch_btn.isEnabled())
        self.assertEqual(window.warn_box.property("tone"), "warning")

    def test_a_ready_game_shows_no_warning_and_can_be_launched(self):
        window = self.make_window(outputs=[output_row("DP-1")])

        self.check(window, "Half-Life 2", [])

        self.assertEqual(window.warn.text(), "")
        self.assertFalse(window.warn_box.isVisible())
        self.assertTrue(window.launch_btn.isEnabled())
        self.assertEqual(window.launch_btn.toolTip(), "")

    def test_a_game_still_holding_its_linux_build_blocks_the_launch_button(self):
        window = self.make_window()

        self.check(window, "Undertale", [], state="needs-update")

        self.assertIn("Linux files", window.warn.text())
        self.assertFalse(window.launch_btn.isEnabled())
        self.assertIn("updating", window.launch_btn.toolTip())
        self.assertEqual(window.warn_box.property("tone"), "warning-banner")
        self.verdict_asked.assert_called_once_with("Undertale", self.metadata)

    def test_the_banner_says_why_the_game_cannot_start_yet(self):
        for reason, words in (
                (launcher.REASON_NEW_BUILD, "newer build"),
                (launcher.REASON_UNFINISHED, "not finished installing"),
                (launcher.REASON_NO_FILES, "removed them")):
            with self.subTest(reason=reason):
                window = self.make_window()

                self.check(window, "Undertale", [], state="needs-update",
                           reason=reason)

                self.assertEqual(window.warn.text(),
                                 launcher.update_texts(reason)[0])
                self.assertIn(words, window.warn.text())
                self.assertEqual(window._update_reason, reason)
                self.assertFalse(window.launch_btn.isEnabled())

    def test_a_ready_game_carries_no_reason(self):
        window = self.make_window()

        self.check(window, "Half-Life 2", [], reason="new-build")

        self.assertEqual(window._update_reason, "")
        self.assertEqual(window.warn.text(), "")

    def test_an_hdr_output_no_longer_present_is_called_out_by_name(self):
        window = self.make_window(outputs=[output_row("DP-1")])

        self.check(window, "Half-Life 2", ["HDMI-A-1"])

        self.assertIn("HDMI-A-1", window.warn.text())
        self.assertIn("DP-1", window.warn.text())
        self.assertTrue(window.launch_btn.isEnabled())

    def test_with_no_outputs_detected_the_warning_still_reads_sensibly(self):
        window = self.make_window(outputs=[])

        self.check(window, "Half-Life 2", ["DP-1"])

        self.assertIn("none detected", window.warn.text())

    def test_an_output_with_nothing_plugged_into_it_is_called_out(self):
        # A disconnected output is warned about, not only one missing from the list.
        window = self.make_window(
            outputs=[output_row("DP-1"), output_row("HDMI-A-1", connected=False)])

        self.check(window, "Half-Life 2", ["HDMI-A-1"])

        self.assertIn("HDMI-A-1 is not connected", window.warn.text())
        self.assertTrue(window.launch_btn.isEnabled())

    def test_a_connected_output_the_desktop_does_not_use_is_called_out(self):
        window = self.make_window(
            outputs=[output_row("DP-1"), output_row("HDMI-A-2", source="drm")])

        self.check(window, "Half-Life 2", ["HDMI-A-2"])

        self.assertIn("HDMI-A-2 is connected, but the desktop does not use it",
                      window.warn.text())
        self.assertTrue(window.launch_btn.isEnabled())

    def test_a_ticked_output_without_hdr_support_is_called_out(self):
        window = self.make_window(
            outputs=[output_row("DP-1", hdr_capable=False)])

        self.check(window, "Half-Life 2", ["DP-1"])

        self.assertIn("DP-1 does not report HDR support", window.warn.text())
        self.assertTrue(window.launch_btn.isEnabled())

    def test_a_connected_output_draws_no_warning_of_its_own(self):
        window = self.make_window(outputs=[output_row("DP-1")])

        self.check(window, "Half-Life 2", ["DP-1"])

        self.assertNotIn("DP-1 is", window.warn.text())

    def test_a_desktop_that_cannot_switch_hdr_says_so_once(self):
        for backend in ("none", "gnome"):
            with self.subTest(backend=backend):
                window = self.make_window(outputs=[output_row("DP-1")],
                                          backend=backend)

                self.check(window, "Half-Life 2", ["DP-1"])

                self.assertIn("display settings", window.warn.text())

    def test_a_supported_desktop_does_not_warn_about_switching_hdr(self):
        window = self.make_window(outputs=[output_row("DP-1")], backend="kde")

        self.check(window, "Half-Life 2", ["DP-1"])

        self.assertEqual(window.warn.text(), "")

    def ticking(self, loading=False, current="220"):
        """A loaded, ready game on a desktop with a capture device's output, nothing ticked."""
        window = self.make_window(
            outputs=[output_row("DP-1"), output_row("HDMI-A-2", source="drm")])
        window.hdr = hdr_list([("DP-1", False), ("HDMI-A-2", False)])
        window.current = current
        window._loading_game = False
        window._needs_update = window._not_installed = False
        bind(window, "_ticked_hdr_outputs", "_hdr_ticks_changed",
             "_show_warnings")
        # Through a function: Qt cannot hold a method of a stand-in.
        window.hdr.itemChanged.connect(
            lambda item: window._hdr_ticks_changed(item))
        window._loading_game = loading
        return window

    def test_ticking_an_output_the_desktop_does_not_use_says_so_at_once(self):
        """The warning is rewritten at the tick, not only when the game is loaded."""
        window = self.ticking()

        window.hdr.item(1).setCheckState(Qt.CheckState.Checked)

        self.assertIn("HDMI-A-2 is connected, but the desktop does not use it",
                      window.warn.text())
        self.assertFalse(window.warn_box.isHidden())

        window.hdr.item(1).setCheckState(Qt.CheckState.Unchecked)

        self.assertEqual(window.warn.text(), "")
        self.assertTrue(window.warn_box.isHidden())

    def test_ticking_a_usable_output_warns_of_nothing(self):
        window = self.ticking()

        window.hdr.item(0).setCheckState(Qt.CheckState.Checked)

        self.assertEqual(window.warn.text(), "")

    def test_ticks_set_while_a_game_is_loading_are_left_to_the_load(self):
        # The load writes the box itself; a half-applied list must not write over it.
        window = self.ticking(loading=True)
        window.warn.setText("from the load")

        window.hdr.item(1).setCheckState(Qt.CheckState.Checked)

        self.assertEqual(window.warn.text(), "from the load")

    def test_ticks_with_no_game_selected_write_nothing(self):
        window = self.ticking(current=None)
        window.warn.setText("untouched")

        window.hdr.item(1).setCheckState(Qt.CheckState.Checked)

        self.assertEqual(window.warn.text(), "untouched")

    def test_an_advisory_warning_uses_the_quieter_styling(self):
        window = self.make_window(outputs=[])

        self.check(window, "Half-Life 2", ["DP-1"])

        self.assertEqual(window.warn_box.property("tone"), "warning")
        self.assertTrue(window.launch_btn.isEnabled())


class RendererHintTests(LauncherWidgetTest):
    def make_window(self, detected="", selected=None, no_windows_build=False):
        combo = renderer_combo()
        if selected is not None:
            combo.setCurrentIndex(combo.findData(selected))
        window = SimpleNamespace(
            renderer=combo,
            rendernote=QLabel(),
            env_panel=None,
            _auto_renderer=detected,
            _no_windows_build=no_windows_build,
            _loading_game=False,
            _loading_renderer=False,
        )
        return bind(window, "_mark_override")

    def test_a_game_with_no_windows_build_explains_why_nothing_was_detected(self):
        window = self.make_window(no_windows_build=True)

        launcher.Launcher.renderer_hint(window)

        # From the tree, which cannot tell whose files they are.
        self.assertEqual(
            window.rendernote.text(),
            "This game has no Windows files yet, so its engine cannot be "
            "detected. Update it in Windows Steam and press Refresh.")

    def test_nothing_detected_and_nothing_chosen_asks_for_a_choice(self):
        window = self.make_window()

        launcher.Launcher.renderer_hint(window)

        self.assertIn("Pick one", window.rendernote.text())

    def test_the_note_describes_the_engine_that_is_selected(self):
        window = self.make_window(detected="dxvk", selected="dxvk")

        launcher.Launcher.renderer_hint(window)

        self.assertEqual(
            window.rendernote.text(),
            dict((key, note) for key, _label, note in launcher.RENDERERS)["dxvk"],
        )
        self.assertEqual(window.renderer.property("tone"), "")

    def test_overriding_detection_is_stated_and_marked(self):
        window = self.make_window(detected="dxvk", selected="opengl")

        launcher.Launcher.renderer_hint(window)

        self.assertTrue(window.rendernote.text().startswith("Overriding"))
        self.assertIn(launcher.RENDERER_LABEL["dxvk"], window.rendernote.text())
        self.assertEqual(window.renderer.property("tone"), "warning")

    def test_choosing_a_different_engine_asks_before_accepting_it(self):
        window = self.make_window(detected="dxvk", selected="vkd3d")
        window.renderer_hint = Mock()

        with patch.object(launcher.QTimer, "singleShot") as schedule:
            launcher.Launcher.renderer_changed(window)

        schedule.assert_called_once()
        window.renderer_hint.assert_not_called()

    def test_loading_a_game_never_prompts_about_its_stored_engine(self):
        window = self.make_window(detected="dxvk", selected="vkd3d")
        window._loading_renderer = True
        window.renderer_hint = Mock()

        with patch.object(launcher.QTimer, "singleShot") as schedule:
            launcher.Launcher.renderer_changed(window)

        schedule.assert_not_called()
        window.renderer_hint.assert_called_once_with()

    def test_keeping_the_detected_engine_only_refreshes_the_note(self):
        window = self.make_window(detected="dxvk", selected="dxvk")
        window.renderer_hint = Mock()

        with patch.object(launcher.QTimer, "singleShot") as schedule:
            launcher.Launcher.renderer_changed(window)

        schedule.assert_not_called()
        window.renderer_hint.assert_called_once_with()

    def test_the_environment_editor_follows_a_renderer_change(self):
        window = self.make_window(detected="dxvk", selected="dxvk")
        window.env_panel = FakeEnvPanel()
        window._refresh_environment_panel = Mock()

        launcher.Launcher.renderer_hint(window)

        window._refresh_environment_panel.assert_called_once_with()

    def test_the_environment_editor_is_left_alone_while_a_game_loads(self):
        window = self.make_window(detected="dxvk", selected="dxvk")
        window.env_panel = FakeEnvPanel()
        window._loading_game = True
        window._refresh_environment_panel = Mock()

        launcher.Launcher.renderer_hint(window)

        window._refresh_environment_panel.assert_not_called()

    def test_declining_the_change_puts_the_detected_engine_back(self):
        window = self.make_window(detected="dxvk", selected="vkd3d")
        window.renderer_hint = Mock()

        with patch.object(launcher.QMessageBox, "warning",
                          return_value=QMessageBox.StandardButton.Cancel):
            launcher.Launcher._confirm_renderer_change(window, "dxvk")

        self.assertEqual(window.renderer.currentData(), "dxvk")
        self.assertFalse(window._loading_renderer)

    def test_accepting_the_change_keeps_the_chosen_engine(self):
        window = self.make_window(detected="dxvk", selected="vkd3d")
        window.renderer_hint = Mock()

        with patch.object(launcher.QMessageBox, "warning",
                          return_value=QMessageBox.StandardButton.Ok):
            launcher.Launcher._confirm_renderer_change(window, "dxvk")

        self.assertEqual(window.renderer.currentData(), "vkd3d")


class EnvironmentTests(LauncherWidgetTest):
    def test_an_unset_or_disabled_sarek_switch_reads_as_off(self):
        for value in ("", "0", "false", "no", "off", "disable", "disabled",
                      " OFF ", "none", " None "):
            with self.subTest(value=value):
                window = SimpleNamespace(
                    _effective_env_pairs=lambda v=value: {"PROTON_DXVK_SAREK": v}
                )
                self.assertFalse(launcher.Launcher._sarek_enabled(window))

    def test_any_other_sarek_value_enables_it(self):
        for value in ("1", "true", "yes", "on"):
            with self.subTest(value=value):
                window = SimpleNamespace(
                    _effective_env_pairs=lambda v=value: {"PROTON_DXVK_SAREK": v}
                )
                self.assertTrue(launcher.Launcher._sarek_enabled(window))

    def test_a_missing_sarek_setting_is_not_an_error(self):
        window = SimpleNamespace(_effective_env_pairs=dict)

        self.assertFalse(launcher.Launcher._sarek_enabled(window))

    def test_global_assignments_come_before_the_per_game_ones(self):
        window = SimpleNamespace(
            _game_environment_entries=lambda: [
                EnvEntry("DXVK_HDR", "0", "game", 0)
            ]
        )
        with patch.object(
            launcher, "read_config",
            return_value={"WINSTEAM_GLOBAL_ENV": "DXVK_HDR=1 MANGOHUD=1"},
        ):
            entries = launcher.Launcher._environment_entries(window)

        self.assertEqual([entry.source for entry in entries],
                         ["global", "global", "game"])
        self.assertEqual(entries[-1].key, "DXVK_HDR")

    def test_the_per_game_table_alone_answers_for_the_game_environment(self):
        panel = FakeEnvPanel([EnvEntry("MANGOHUD", "1", "game", 0)])
        window = bind(SimpleNamespace(env_panel=panel),
                      "_game_environment_entries")

        self.assertEqual(
            launcher.effective_environment_values(
                launcher.Launcher._game_environment_entries(window)),
            {"MANGOHUD": "1"},
        )
        self.assertEqual(
            launcher.Launcher._game_environment_entries(window), panel.entries()
        )

    def test_the_selected_card_decides_which_vendor_rules_apply(self):
        window = SimpleNamespace(gpu=gpu_combo())
        with patch.object(winsteam_gpu, "resolve",
                          return_value=Gpu(card= "card0", vendor= "amd")):
            self.assertEqual(launcher.Launcher._game_gpu_vendor(window), "amd")

    def test_an_unresolvable_card_yields_no_vendor_rather_than_an_error(self):
        window = SimpleNamespace(gpu=gpu_combo())
        with patch.object(winsteam_gpu, "resolve", return_value=None):
            self.assertEqual(launcher.Launcher._game_gpu_vendor(window), "")

        with patch.object(winsteam_gpu, "resolve", side_effect=OSError):
            self.assertEqual(launcher.Launcher._game_gpu_vendor(window), "")

    def make_issue_window(self, entries, syntax_issues=()):
        combo = renderer_combo()
        combo.setCurrentIndex(combo.findData("dxvk"))
        return SimpleNamespace(
            current="220",
            renderer=combo,
            _auto_renderer="dxvk",
            env_panel=FakeEnvPanel(entries, syntax_issues),
            _game_environment_entries=lambda: list(entries),
            _game_environment_syntax_issues=lambda: list(syntax_issues),
            _environment_entries=lambda: list(entries),
            _game_gpu_vendor=lambda: "nvidia",
            _game_gpu_profile=lambda: None,
            # A native install, so nothing rewrites the environment; the sandbox has its own tests.
            _sandbox_environment=SandboxEnvironment,
            # None means "not determined" and keeps the layer check quiet.
            _installed_layers=lambda: None,
        )

    def test_a_clean_environment_produces_no_issues(self):
        window = self.make_issue_window([EnvEntry("DXVK_HDR", "1", "game", 0)])

        with patch.object(launcher, "detect_game_bitness") as bitness:
            issues = launcher.Launcher.environment_issues(window)

        self.assertEqual(issues, [])
        bitness.assert_not_called()

    def test_the_check_is_told_what_the_gpu_profile_does(self):
        window = self.make_issue_window([])
        profile = object()
        window._game_gpu_profile = lambda: profile

        with patch.object(launcher, "validate_environment",
                          return_value=[]) as check:
            launcher.Launcher.environment_issues(window)

        self.assertIs(check.call_args.kwargs["game_gpu"], profile)

    def test_the_gpu_profile_says_whether_a_profile_script_runs(self):
        # With a script the overrides' GPU variables are rewritten at launch; the check is told.
        window = SimpleNamespace(
            gpu=SimpleNamespace(currentData=lambda: "card1"))
        for script, scripted in (("/home/me/gpu-profile.sh", True), ("", False)):
            with self.subTest(script=script), \
                    patch.object(winsteam_gpu, "profile_script",
                                 return_value=script), \
                    patch.object(winsteam_gpu, "env_for",
                                 return_value={"DRI_PRIME": "x"}):
                profile = launcher.Launcher._game_gpu_profile(window)

                self.assertIs(profile.scripted, scripted)
                self.assertEqual(dict(profile.exports), {"DRI_PRIME": "x"})

    def test_syntax_problems_are_reported_before_semantic_ones(self):
        syntax = [
            EnvIssue("conflict", "syntax",
                     EnvEntry("BROKEN", "", "game", 0), "no value")
        ]
        window = self.make_issue_window([], syntax)

        with patch.object(launcher, "detect_game_bitness"):
            issues = launcher.Launcher.environment_issues(window)

        self.assertEqual(issues[0], syntax[0])

    def test_smooth_motion_is_the_only_reason_to_probe_the_executable(self):
        window = self.make_issue_window(
            [EnvEntry("NVPRESENT_ENABLE_SMOOTH_MOTION", "1", "game", 0)]
        )

        with patch.object(launcher, "detect_game_bitness",
                          return_value=32) as bitness:
            launcher.Launcher.environment_issues(window)

        bitness.assert_called_once_with("220")

    def test_a_disabled_smooth_motion_setting_probes_nothing(self):
        window = self.make_issue_window(
            [EnvEntry("NVPRESENT_ENABLE_SMOOTH_MOTION", "0", "game", 0)]
        )

        with patch.object(launcher, "detect_game_bitness") as bitness:
            launcher.Launcher.environment_issues(window)

        bitness.assert_not_called()

    def test_without_an_environment_editor_there_is_nothing_to_validate(self):
        window = SimpleNamespace(env_panel=None)

        self.assertEqual(launcher.Launcher.validate_environment_rows(window), [])

    def test_only_the_editable_rows_are_marked_up_in_the_editor(self):
        game_issue = EnvIssue("conflict", "duplicate",
                              EnvEntry("DXVK_HDR", "1", "game", 2), "twice")
        global_issue = EnvIssue("unknown", "unknown",
                                EnvEntry("MYSTERY", "1", "global"), "unknown")
        panel = FakeEnvPanel()
        window = SimpleNamespace(
            env_panel=panel,
            environment_issues=lambda: [game_issue, global_issue],
            _update_environment_warnings=Mock(),
        )

        issues = launcher.Launcher.validate_environment_rows(window)

        self.assertEqual(issues, [game_issue, global_issue])
        self.assertEqual(panel.custom_issues, [game_issue])

    def make_warnings_window(self, renderer_issues=()):
        tabs = QTabWidget()
        tabs.addTab(QWidget(), "Variables")
        tabs.addTab(QWidget(), "Advanced")
        index = tabs.addTab(QWidget(), "Warnings")
        return SimpleNamespace(
            env_tabs=tabs,
            _warnings_tab_index=index,
            environment_warnings=EnvironmentWarningsPanel(),
            renderer_warnings=RendererWarningsPanel(),
            compatibility=SimpleNamespace(
                issues=lambda: list(renderer_issues)
            ),
        )

    def test_a_clean_game_leaves_the_warnings_tab_unadorned(self):
        window = self.make_warnings_window()

        launcher.Launcher._update_environment_warnings(window, [])

        index = window._warnings_tab_index
        self.assertEqual(window.env_tabs.tabText(index), "Warnings")
        self.assertTrue(window.env_tabs.tabIcon(index).isNull())

    def test_the_warnings_tab_counts_the_categories_it_holds(self):
        window = self.make_warnings_window()
        issues = [
            EnvIssue("conflict", "duplicate",
                     EnvEntry("DXVK_HDR", "1", "game", 0), "set twice"),
        ]

        launcher.Launcher._update_environment_warnings(window, issues)

        index = window._warnings_tab_index
        self.assertEqual(window.env_tabs.tabText(index), "Warnings (1)")
        self.assertFalse(window.env_tabs.tabIcon(index).isNull())
        self.assertEqual(
            window.env_tabs.tabBar().tabTextColor(index).name(), color("warning")
        )

    def test_advisory_findings_are_coloured_apart_from_conflicts(self):
        window = self.make_warnings_window()
        issues = [
            EnvIssue("unknown", "unknown",
                     EnvEntry("MYSTERY_VAR", "1", "game", 0), "not recognised"),
        ]

        launcher.Launcher._update_environment_warnings(window, issues)

        index = window._warnings_tab_index
        self.assertEqual(
            window.env_tabs.tabBar().tabTextColor(index).name(), color("unknown")
        )

    def test_a_renderer_conflict_colours_the_tab_as_a_conflict(self):
        window = self.make_warnings_window(renderer_issues=[
            ConfigIssue("conflict", "Renderer mismatch", "a", "One."),
        ])
        issues = [
            EnvIssue("unknown", "unknown",
                     EnvEntry("MYSTERY_VAR", "1", "game", 0), "not recognised"),
        ]

        launcher.Launcher._update_environment_warnings(window, issues)

        index = window._warnings_tab_index
        self.assertEqual(window.env_tabs.tabText(index), "Warnings (2)")
        self.assertEqual(
            window.env_tabs.tabBar().tabTextColor(index).name(), color("warning")
        )


class GameLoadTests(LauncherWidgetTest):
    def make_window(self, games, conf):
        combo = renderer_combo()
        window = launcher_stand_in(
            current="220",
            games=games,
            conf=conf,
            title=QLabel(),
            name=QLineEdit(),
            args=QLineEdit(),
            prelaunch=QLineEdit(),
            postlaunch=QLineEdit(),
            gamemode=QCheckBox(),
            gpu=gpu_combo(),
            renderer=combo,
            uimode=QComboBox(),
            hdr=hdr_list([("DP-1", False), ("HDMI-A-1", False)]),
            env_panel=FakeEnvPanel(),
            _default_gpu="card1",
            _offered_gpu="card1",
            _auto_renderer="",
            _no_windows_build=False,
            _loading_renderer=False,
            show_banner=Mock(),
            renderer_hint=Mock(),
            validate_environment_rows=Mock(),
            _load_renderer_compatibility=Mock(),
            check_warnings=Mock(),
            _game_gpu_vendor=lambda: "nvidia",
        )
        window.uimode.addItem("Desktop", "desktop")
        window.uimode.addItem("Big Picture", "bigpicture")
        return bind(window, "_environment_context", "_select_stored_gpu",
                    "_game_gpu_default", "_check_hdr_outputs",
                    "_note_offered_row")

    def load(self, window, detected="dxvk", config=None):
        with (
            patch.object(launcher, "detect_renderer", return_value=detected),
            patch.object(launcher, "read_config", return_value=config or {}),
        ):
            launcher.Launcher._load_current(window)

    def test_nothing_is_loaded_without_a_selected_game(self):
        window = self.make_window({}, launcher.GamesConf(self.dir / "games.conf"))
        window.current = None

        self.load(window)

        self.assertEqual(window.title.text(), "")
        window.check_warnings.assert_not_called()

    def test_a_game_with_no_stored_section_falls_back_to_its_real_name(self):
        window = self.make_window(
            {"220": ("Half-Life 2", "Half-Life 2")},
            launcher.GamesConf(self.dir / "games.conf"),
        )

        self.load(window)

        self.assertEqual(window.title.text(), "Half-Life 2")
        self.assertEqual(window.name.text(), "Half-Life 2")
        self.assertEqual(window.args.text(), "")
        self.assertFalse(window.gamemode.isChecked())
        self.assertEqual(window.uimode.currentData(), "desktop")
        window.check_warnings.assert_called_once_with("220", "Half-Life 2", [])

    def test_stored_settings_are_put_back_into_the_editor(self):
        path = self.dir / "games.conf"
        path.write_text(
            "[220]\n"
            "NAME=My Label\n"
            "ARGS=-novid\n"
            "PRELAUNCH=./before.sh\n"
            "POSTLAUNCH=./after.sh\n"
            "GAMEMODE=1\n"
            "UIMODE=bigpicture\n"
            "RENDERER=vkd3d\n"
            "GPU=card0\n"
            "HDR=DP-1\n"
            "ENV=DXVK_HDR=1\n"
        )
        window = self.make_window(
            {"220": ("Half-Life 2", "Half-Life 2")}, launcher.GamesConf(path)
        )

        self.load(window)

        self.assertEqual(window.name.text(), "My Label")
        self.assertEqual(window.args.text(), "-novid")
        self.assertEqual(window.prelaunch.text(), "./before.sh")
        self.assertEqual(window.postlaunch.text(), "./after.sh")
        self.assertTrue(window.gamemode.isChecked())
        self.assertEqual(window.uimode.currentData(), "bigpicture")
        self.assertEqual(window.renderer.currentData(), "vkd3d")
        self.assertEqual(window.gpu.currentData(), "card0")
        self.assertEqual(window.env_panel.loaded[1], "DXVK_HDR=1")
        checked = [
            window.hdr.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(window.hdr.count())
            if window.hdr.item(i).checkState() == Qt.CheckState.Checked
        ]
        self.assertEqual(checked, ["DP-1"])

    def test_an_hdr_output_that_is_not_plugged_in_is_kept_and_ticked(self):
        path = self.dir / "games.conf"
        path.write_text("[220]\nHDR=DP-1,DP-9\n")
        window = self.make_window(
            {"220": ("Half-Life 2", "Half-Life 2")}, launcher.GamesConf(path)
        )

        self.load(window)

        rows = {
            window.hdr.item(i).data(Qt.ItemDataRole.UserRole): window.hdr.item(i)
            for i in range(window.hdr.count())
        }
        self.assertIn("DP-9", rows)
        self.assertEqual(rows["DP-9"].checkState(), Qt.CheckState.Checked)
        self.assertIn("not currently detected", rows["DP-9"].text())

    def test_a_legacy_gpu_name_is_mapped_onto_a_real_card(self):
        path = self.dir / "games.conf"
        path.write_text("[220]\nGPU=nvidia\n")
        window = self.make_window(
            {"220": ("Half-Life 2", "Half-Life 2")}, launcher.GamesConf(path)
        )

        with patch.object(winsteam_gpu, "resolve",
                          return_value=Gpu(card= "card1", vendor= "nvidia")):
            self.load(window)

        self.assertEqual(window.gpu.currentData(), "card1")

    def test_an_unusable_stored_gpu_falls_back_to_the_display_card(self):
        path = self.dir / "games.conf"
        path.write_text("[220]\nGPU=card9\n")
        window = self.make_window(
            {"220": ("Half-Life 2", "Half-Life 2")}, launcher.GamesConf(path)
        )

        with patch.object(winsteam_gpu, "resolve", return_value=None):
            self.load(window)

        self.assertEqual(window.gpu.currentData(), "card1")

    def test_an_undetected_engine_leaves_the_renderer_box_empty(self):
        window = self.make_window(
            {"220": ("Half-Life 2", "Half-Life 2")},
            launcher.GamesConf(self.dir / "games.conf"),
        )

        self.load(window, detected="")

        self.assertEqual(window.renderer.currentIndex(), -1)
        self.assertEqual(window._auto_renderer, "")

    def test_a_game_without_a_windows_build_reports_no_detected_engine(self):
        window = self.make_window(
            {"220": ("Half-Life 2", "Half-Life 2")},
            launcher.GamesConf(self.dir / "games.conf"),
        )

        self.load(window, detected="no-windows-build")

        self.assertTrue(window._no_windows_build)
        self.assertEqual(window._auto_renderer, "")
        self.assertEqual(window.renderer.currentIndex(), -1)

    def test_a_game_missing_from_the_library_still_opens(self):
        window = self.make_window({}, launcher.GamesConf(self.dir / "games.conf"))

        self.load(window)

        self.assertEqual(window.title.text(), "220")
        window.check_warnings.assert_called_once_with("220", "", [])


class CollectAndSaveTests(LauncherWidgetTest):
    def make_window(self, conf=None, entries=()):
        renderer = renderer_combo()
        renderer.setCurrentIndex(renderer.findData("dxvk"))
        uimode = QComboBox()
        uimode.addItem("Desktop", "desktop")
        uimode.addItem("Big Picture", "bigpicture")
        window = SimpleNamespace(
            current="220",
            conf=conf,
            name=QLineEdit("  My Label  "),
            args=QLineEdit("  -novid  "),
            prelaunch=QLineEdit(""),
            postlaunch=QLineEdit(" ./after.sh "),
            gamemode=QCheckBox(),
            gpu=gpu_combo(),
            renderer=renderer,
            uimode=uimode,
            hdr=hdr_list([("DP-1", True), ("HDMI-A-1", False), ("DP-2", True)]),
            env_panel=FakeEnvPanel(entries),
            _game_environment_entries=lambda: list(entries),
            compatibility=Mock(),
            toast=FakeToast(),
        )
        window.uimode.setCurrentIndex(1)
        return bind(window, "collect_game_values", "_ticked_hdr_outputs")

    def test_the_editor_contents_become_the_stored_values(self):
        window = self.make_window(
            entries=[EnvEntry("DXVK_HDR", "1", "game", 0),
                     EnvEntry("MANGOHUD", "1", "game", 1)]
        )
        window.gamemode.setChecked(True)

        vals = launcher.Launcher.collect_game_values(window)

        self.assertEqual(vals["NAME"], "My Label")
        self.assertEqual(vals["ARGS"], "-novid")
        self.assertEqual(vals["PRELAUNCH"], "")
        self.assertEqual(vals["POSTLAUNCH"], "./after.sh")
        self.assertEqual(vals["GAMEMODE"], "1")
        self.assertEqual(vals["ENV"], "DXVK_HDR=1 MANGOHUD=1")
        self.assertEqual(vals["RENDERER"], "dxvk")
        self.assertEqual(vals["UIMODE"], "bigpicture")
        self.assertEqual(vals["GPU"], "card0")

    def test_only_the_ticked_outputs_are_stored_and_in_list_order(self):
        window = self.make_window()

        self.assertEqual(launcher.Launcher.collect_game_values(window)["HDR"], "DP-1,DP-2")

    def test_a_blank_label_is_not_stored_at_all(self):
        window = self.make_window()
        window.name.setText("   ")

        self.assertNotIn("NAME", launcher.Launcher.collect_game_values(window))

    def test_gamemode_is_stored_as_an_explicit_off_rather_than_omitted(self):
        window = self.make_window()

        self.assertEqual(launcher.Launcher.collect_game_values(window)["GAMEMODE"], "0")

    def test_saving_then_reloading_returns_the_same_settings(self):
        path = self.dir / "games.conf"
        window = self.make_window(
            conf=launcher.GamesConf(path),
            entries=[EnvEntry("DXVK_HDR", "1", "game", 0)],
        )
        window.name.setText('Grüße "quoted"')

        with patch.object(launcher, "_games_conf", lambda: path):
            self.assertTrue(launcher.Launcher.save(window))

        stored = launcher.GamesConf(path).get("220")
        collected = launcher.Launcher.collect_game_values(window)
        for key, value in collected.items():
            if value == "":
                continue
            with self.subTest(key=key):
                self.assertEqual(stored[key], value)
        self.assertEqual(window.toast.messages[0][0], "Settings saved")

    def test_a_backup_that_cannot_be_made_does_not_stop_the_save(self):
        path = self.dir / "games.conf"
        existing = self.dir / "installed.conf"
        existing.write_text("[1]\n")
        window = self.make_window(conf=launcher.GamesConf(path))

        with (
            patch.object(launcher, "_games_conf", lambda: existing),
            patch.object(launcher.shutil, "copy2", side_effect=OSError),
        ):
            self.assertTrue(launcher.Launcher.save(window))

        self.assertEqual(launcher.GamesConf(path).get("220")["RENDERER"], "dxvk")

    def test_saving_without_a_game_selected_does_nothing(self):
        window = self.make_window(conf=Mock())
        window.current = None

        self.assertFalse(launcher.Launcher.save(window))
        window.conf.put.assert_not_called()

    def test_a_config_that_cannot_be_written_is_reported_not_swallowed(self):
        blocked = self.dir / "blocked"
        blocked.mkdir()
        blocked.chmod(0o500)
        self.addCleanup(blocked.chmod, 0o755)
        path = blocked / "games.conf"
        window = self.make_window(conf=launcher.GamesConf(path))

        with (
            patch.object(launcher, "_games_conf", lambda: path),
            patch.object(launcher.QMessageBox, "warning") as warning,
        ):
            self.assertFalse(launcher.Launcher.save(window))

        warning.assert_called_once()
        self.assertIn("Permission denied", warning.call_args.args[2])
        self.assertEqual(window.toast.messages, [])

    def test_a_failing_compatibility_write_is_reported(self):
        path = self.dir / "games.conf"
        window = self.make_window(conf=launcher.GamesConf(path))
        window.compatibility.save.side_effect = OSError("read-only file system")

        with (
            patch.object(launcher, "_games_conf", lambda: path),
            patch.object(launcher.QMessageBox, "warning") as warning,
        ):
            self.assertFalse(launcher.Launcher.save(window))

        self.assertIn("read-only file system", warning.call_args.args[2])
        self.assertEqual(window.toast.messages, [])

    def test_a_renderer_value_the_profile_cannot_hold_is_reported(self):
        # render_ini refuses a dxwrapper value that would open its own section; Play must stop.
        path = self.dir / "games.conf"
        window = self.make_window(conf=launcher.GamesConf(path))
        window.compatibility.save.side_effect = ValueError(
            "a dxwrapper value cannot start with [")

        with (
            patch.object(launcher, "_games_conf", lambda: path),
            patch.object(launcher.QMessageBox, "warning") as warning,
        ):
            self.assertFalse(launcher.Launcher.save(window))

        warning.assert_called_once()
        self.assertEqual(warning.call_args.args[1], "Could not save")
        self.assertIn("cannot start with [", warning.call_args.args[2])
        self.assertEqual(window.toast.messages, [])


class InstalledLayersTests(LauncherWidgetTest):
    def test_the_layer_switches_are_probed_once_and_kept(self):
        window = launcher_stand_in()

        with patch.object(launcher, "installed_layers",
                          return_value={"ENABLE_VKBASALT"}) as probe:
            first = launcher.Launcher._installed_layers(window)
            second = launcher.Launcher._installed_layers(window)

        self.assertEqual(first, frozenset({"ENABLE_VKBASALT"}))
        self.assertIs(second, first)
        probe.assert_called_once_with(launcher.LAYER_SWITCHES)


class LaunchGuardTests(LauncherWidgetTest):
    def make_window(self, **overrides):
        renderer = renderer_combo()
        renderer.setCurrentIndex(renderer.findData("dxvk"))
        window = launcher_stand_in(
            current="220",
            renderer=renderer,
            _auto_renderer="dxvk",
            _not_installed=False,
            _needs_update=False,
            _renderer_resolved=lambda: True,
            ensure_gpu_alignment=Mock(return_value=True),
            confirm_hdr_launch=Mock(return_value=True),
            validate_environment_rows=Mock(return_value=[]),
            compatibility=SimpleNamespace(issues=lambda: []),
            save=Mock(return_value=True),
            _launch=Mock(),
        )
        for key, value in overrides.items():
            setattr(window, key, value)
        return window

    def launch(self, window):
        with patch.object(launcher.QMessageBox, "warning") as warning:
            launcher.Launcher.launch(window)
        return warning

    def test_a_ready_game_runs_the_whole_pre_flight_then_starts(self):
        window = self.make_window()

        self.launch(window)

        window.ensure_gpu_alignment.assert_called_once_with()
        window.confirm_hdr_launch.assert_called_once_with()
        window.save.assert_called_once_with()
        window._launch.assert_called_once_with()

    def test_nothing_happens_without_a_selected_game(self):
        window = self.make_window(current=None)

        self.launch(window)

        window._launch.assert_not_called()
        window.ensure_gpu_alignment.assert_not_called()

    def test_a_game_that_still_needs_updating_is_refused(self):
        window = self.make_window(_needs_update=True)

        warning = self.launch(window)

        self.assertIn("Linux files", warning.call_args.args[2])
        window._launch.assert_not_called()

    def test_the_refusal_says_why_the_game_cannot_start_yet(self):
        for reason in (launcher.REASON_NEW_BUILD, launcher.REASON_UNFINISHED,
                       launcher.REASON_NO_FILES, launcher.REASON_LINUX_FILES):
            with self.subTest(reason=reason):
                window = self.make_window(_needs_update=True,
                                          _update_reason=reason)

                warning = self.launch(window)

                self.assertEqual(warning.call_args.args[1],
                                 "Game needs updating")
                self.assertEqual(warning.call_args.args[2],
                                 launcher.update_texts(reason)[1])
                window._launch.assert_not_called()
        window.save.assert_not_called()

    def test_an_unknown_engine_stops_the_launch_and_points_at_the_box(self):
        window = self.make_window(_renderer_resolved=lambda: False)
        window.renderer = Mock()

        warning = self.launch(window)

        self.assertIn("rendering engine", warning.call_args.args[2].lower())
        window.renderer.setFocus.assert_called_once_with()
        window._launch.assert_not_called()

    def test_declining_the_ensure_gpu_alignment_stops_the_launch(self):
        window = self.make_window(ensure_gpu_alignment=Mock(return_value=False))

        self.launch(window)

        window.confirm_hdr_launch.assert_not_called()
        window._launch.assert_not_called()

    def test_declining_the_hdr_advice_stops_the_launch(self):
        window = self.make_window(confirm_hdr_launch=Mock(return_value=False))

        self.launch(window)

        window.save.assert_not_called()
        window._launch.assert_not_called()

    def both_kinds_window(self):
        env_issue = EnvIssue("conflict", "duplicate",
                             EnvEntry("DXVK_HDR", "1", "game", 0), "set twice")
        renderer_issue = ConfigIssue("unknown", "Unknown renderer option",
                                     "dxvk.notAThing", "Not read.")
        window = self.make_window(
            validate_environment_rows=Mock(return_value=[env_issue]),
            compatibility=SimpleNamespace(issues=lambda: [renderer_issue]),
        )
        return window, env_issue, renderer_issue

    def test_both_kinds_of_finding_are_confirmed_in_one_call(self):
        window, env_issue, renderer_issue = self.both_kinds_window()

        with patch.object(launcher, "confirm_launch_issues",
                          return_value=True) as confirm:
            launcher.Launcher.launch(window)

        confirm.assert_called_once_with(window, [env_issue], [renderer_issue])
        window._launch.assert_called_once_with()

    def test_launch_anyway_is_asked_once_for_both_kinds(self):
        """The real dialog, answered Launch Anyway: one question, then the launch."""
        import winsteam.ui.widgets as ui_widgets
        window, _env_issue, _renderer_issue = self.both_kinds_window()
        asked = []

        class AnsweredBox(QMessageBox):
            """Drops the parent a stand-in window cannot be, and answers Launch Anyway unclicked."""
            def __init__(self, _parent=None):
                super().__init__(None)

            def exec(self):
                asked.append(self.detailedText())
                next(button for button in self.buttons()
                     if button.text().replace("&", "") == "Launch Anyway").click()
                return 0

        with patch.object(ui_widgets, "QMessageBox", AnsweredBox):
            launcher.Launcher.launch(window)

        self.assertEqual(len(asked), 1)
        self.assertIn("set twice", asked[0])
        self.assertIn("Not read.", asked[0])
        window._launch.assert_called_once_with()

    def test_unconfirmed_findings_stop_the_launch(self):
        window, _env_issue, _renderer_issue = self.both_kinds_window()

        with patch.object(launcher, "confirm_launch_issues",
                          return_value=False) as confirm:
            launcher.Launcher.launch(window)

        confirm.assert_called_once()
        window.save.assert_not_called()
        window._launch.assert_not_called()

    def test_a_failed_save_stops_the_launch(self):
        window = self.make_window(save=Mock(return_value=False))

        self.launch(window)

        window._launch.assert_not_called()


class LaunchCommandTests(LauncherWidgetTest):
    def make_window(self):
        return launcher_stand_in(
            current="220",
            games={"440": ("Team Fortress 2", "")},
            out=QPlainTextEdit(),
            proc=None,
            _restart_for_gpu_alignment=False,
            _game_finished=Mock(),
        )

    def run_launch(self, window, winsteam=False, linux=False, session="",
                   answer=QMessageBox.StandardButton.No, changes=()):
        """Play with the question answered No by default; CHANGES is what the session's game changed since."""
        del FakeRunner.instances[:]
        with (
            patch.object(launcher, "Runner", FakeRunner),
            patch.object(launcher, "linux_steam_running", return_value=linux),
            patch.object(launcher, "steam_client_running", return_value=winsteam),
            patch.object(launcher, "session_appid", return_value=session),
            patch.object(launcher, "session_changes", create=True,
                         return_value=None if changes is None else list(changes)),
            patch.object(launcher, "GAME_SH", self.dir / "winsteam-game.sh"),
            patch.object(launcher.QMessageBox, "warning") as warning,
            patch.object(launcher.QMessageBox, "question",
                         return_value=answer) as question,
        ):
            launcher.Launcher._launch(window)
        return warning, question

    def test_the_session_script_is_run_with_the_selected_appid(self):
        window = self.make_window()

        self.run_launch(window)

        self.assertEqual(
            window.proc.started,
            ("sh", [str(self.dir / "winsteam-game.sh"), "220"]),
        )
        self.assertIn("winsteam-game.sh 220", window.out.toPlainText())

    def test_the_launch_keeps_the_name_of_the_game_it_starts(self):
        # The question on closing while it comes up names it.
        window = self.make_window()
        window.current = "440"

        self.run_launch(window)

        self.assertEqual(window._proc_game, "Team Fortress 2")

    def test_a_game_without_a_name_is_kept_by_its_appid(self):
        window = self.make_window()
        window.games = {"220": ("", "")}

        self.run_launch(window)

        self.assertEqual(window._proc_game, "220")

    def test_an_ordinary_launch_does_not_ask_for_a_restart(self):
        window = self.make_window()

        self.run_launch(window)

        self.assertIsNone(window.proc.env_extra)

    def test_the_launch_is_started_to_outlive_the_window(self):
        """Its exit trap turns HDR off and restores the GPU profile, so it outlives the window."""
        window = self.make_window()

        self.run_launch(window)

        self.assertEqual(
            window.proc.log_path,
            launcher.env.log_dir / "winsteam-launcher-game.log")

    def test_the_launch_it_replaces_is_let_go_not_ended(self):
        window = self.make_window()
        self.run_launch(window)
        first = window.proc

        self.run_launch(window)

        self.assertTrue(first.released)
        self.assertIsNot(window.proc, first)
        self.assertFalse(window.proc.released)

    def test_a_launch_that_was_refused_lets_nothing_go(self):
        window = self.make_window()
        self.run_launch(window)
        first = window.proc

        self.run_launch(window, linux=True)

        self.assertFalse(first.released)
        self.assertIs(window.proc, first)

    def test_a_running_linux_client_blocks_the_launch(self):
        window = self.make_window()

        warning, _question = self.run_launch(window, linux=True)

        self.assertIn("Linux Steam", warning.call_args.args[1])
        self.assertEqual(FakeRunner.instances, [])

    def test_a_gpu_realignment_restarts_the_client_without_asking(self):
        window = self.make_window()
        window._restart_for_gpu_alignment = True

        _warning, question = self.run_launch(window, winsteam=True,
                                             session="440")

        question.assert_not_called()
        self.assertEqual(window.proc.env_extra, {"FORCE_RESTART": "1"})
        self.assertFalse(window._restart_for_gpu_alignment)

    def test_a_session_belonging_to_another_game_offers_a_restart(self):
        window = self.make_window()

        _warning, question = self.run_launch(window, winsteam=True,
                                             session="440")

        self.assertIn("Team Fortress 2", question.call_args.args[2])

    def test_declining_the_restart_leaves_the_session_alone(self):
        window = self.make_window()

        self.run_launch(window, winsteam=True, session="440",
                        answer=QMessageBox.StandardButton.No)

        self.assertIsNone(window.proc)
        self.assertEqual(FakeRunner.instances, [])

    def test_accepting_the_restart_passes_the_force_flag_through(self):
        window = self.make_window()

        self.run_launch(window, winsteam=True, session="440",
                        answer=QMessageBox.StandardButton.Yes)

        self.assertEqual(window.proc.env_extra, {"FORCE_RESTART": "1"})

    def test_its_own_session_with_its_settings_unchanged_is_used_unasked(self):
        window = self.make_window()

        _warning, question = self.run_launch(window, winsteam=True,
                                             session="220")

        question.assert_not_called()
        self.assertEqual(window.proc.started,
                         ("sh", [str(self.dir / "winsteam-game.sh"), "220"]))
        self.assertIsNone(window.proc.env_extra)

    def test_its_own_session_started_before_an_edit_offers_a_restart(self):
        window = self.make_window()
        window.games["220"] = ("Half-Life 2", "")

        _warning, question = self.run_launch(
            window, winsteam=True, session="220",
            changes=("environment", "GameMode"))

        question.assert_called_once()
        self.assertEqual(question.call_args.args[1],
                         "Restart the Steam session?")
        text = question.call_args.args[2]
        self.assertIn("<b>Half-Life 2</b>'s settings changed since Steam "
                      "started. Restart Steam with them?", text)
        self.assertIn("Changed: environment, GameMode.", text)
        self.assertIsNone(window.proc)

    def test_accepting_that_restart_passes_the_force_flag_through(self):
        window = self.make_window()

        self.run_launch(window, winsteam=True, session="220",
                        changes=("arguments",),
                        answer=QMessageBox.StandardButton.Yes)

        self.assertEqual(window.proc.started,
                         ("sh", [str(self.dir / "winsteam-game.sh"), "220"]))
        self.assertEqual(window.proc.env_extra, {"FORCE_RESTART": "1"})

    def test_its_own_session_without_a_record_offers_a_restart(self):
        window = self.make_window()

        _warning, question = self.run_launch(window, winsteam=True,
                                             session="220", changes=None)

        question.assert_called_once()
        text = question.call_args.args[2]
        self.assertIn("without a record of the settings", text)
        self.assertNotIn("Changed:", text)
        self.assertIsNone(window.proc)

    def test_another_games_session_is_not_asked_what_changed(self):
        window = self.make_window()

        _warning, question = self.run_launch(
            window, winsteam=True, session="440", changes=("arguments",))

        question.assert_called_once()
        self.assertNotIn("Changed:", question.call_args.args[2])

    def test_no_client_running_means_the_settings_are_not_compared(self):
        window = self.make_window()

        _warning, question = self.run_launch(
            window, winsteam=False, session="220", changes=("arguments",))

        question.assert_not_called()
        self.assertIsNone(window.proc.env_extra)

    def test_a_client_running_on_its_own_offers_a_restart_too(self):
        # "Launch Windows Steam", then Play: the session holds no game's settings.
        window = self.make_window()

        _warning, question = self.run_launch(window, winsteam=True, session="")

        question.assert_called_once()
        text = question.call_args.args[2]
        self.assertIn("on its own", text)
        self.assertIn("Restart Steam with this game", text)
        self.assertNotIn("another game", text)
        self.assertNotIn("<b></b>", text)

    def test_declining_that_restart_starts_nothing(self):
        window = self.make_window()

        self.run_launch(window, winsteam=True, session="",
                        answer=QMessageBox.StandardButton.No)

        self.assertIsNone(window.proc)
        self.assertEqual(FakeRunner.instances, [])

    def test_accepting_it_restarts_the_client_for_the_game(self):
        window = self.make_window()

        self.run_launch(window, winsteam=True, session="",
                        answer=QMessageBox.StandardButton.Yes)

        self.assertEqual(window.proc.started,
                         ("sh", [str(self.dir / "winsteam-game.sh"), "220"]))
        self.assertEqual(window.proc.env_extra, {"FORCE_RESTART": "1"})

    # What the client's runner says once a restart ends that client is not the launch's.
    def test_an_accepted_restart_lets_the_clients_runner_go(self):
        for answer, session, gpu_restart, let_go in (
                (QMessageBox.StandardButton.Yes, "", False, True),
                (QMessageBox.StandardButton.Yes, "440", False, True),
                (QMessageBox.StandardButton.No, "", False, False),
                (QMessageBox.StandardButton.No, "220", False, False),
                (QMessageBox.StandardButton.No, "440", True, True)):
            with self.subTest(answer=answer, session=session,
                              gpu_restart=gpu_restart):
                window = self.make_window()
                window._restart_for_gpu_alignment = gpu_restart
                window._client_runner = FakeRunner(None)

                self.run_launch(window, winsteam=True, session=session,
                                answer=answer)

                self.assertIs(window._client_runner.released, let_go)

    def test_the_old_clients_end_stays_out_of_the_launchs_run_log(self):
        """A real runner follows a stand-in client that says "exited" and ends in the restart."""
        gate = self.dir / "gate"
        client = self.dir / "client.sh"
        client.write_text(f'echo up\nwhile [ ! -e "{gate}" ]; do sleep 0.02; done\n'
                          'echo exited\n')
        window = self.make_window()
        window._client_finished = Mock()
        runner = launcher.Runner(None, on_output=window.out.appendPlainText,
                                 on_finished=window._client_finished,
                                 log_path=self.dir / "client.log")
        window._client_runner = runner
        self.addCleanup(runner.stop)
        self.assertTrue(runner.start("sh", [str(client)]))
        import time
        deadline = time.monotonic() + 10
        while "up" not in window.out.toPlainText():
            self.assertLess(time.monotonic(), deadline)
            runner._follow()
            time.sleep(0.02)

        self.run_launch(window, winsteam=True, session="",
                        answer=QMessageBox.StandardButton.Yes)
        gate.touch()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            runner._follow()
            self.app.processEvents()
            time.sleep(0.05)

        self.assertEqual(window.out.toPlainText(), "$ winsteam-game.sh 220")
        window._client_finished.assert_not_called()

    def test_no_client_running_means_no_question_whatever_the_state_says(self):
        # A name left over from the last session describes nothing.
        window = self.make_window()

        _warning, question = self.run_launch(window, winsteam=False,
                                             session="440")

        question.assert_not_called()
        self.assertIsNone(window.proc.env_extra)

    def test_relaunching_the_same_game_does_not_ask_anything(self):
        window = self.make_window()

        _warning, question = self.run_launch(window, winsteam=True,
                                             session="220")

        question.assert_not_called()
        self.assertIsNone(window.proc.env_extra)

    def test_a_clean_exit_is_noted_without_a_dialog(self):
        window = self.make_window()
        window.out.setPlainText("some output")

        with patch.object(launcher, "OutputDialog") as dialog:
            launcher.Launcher._game_finished(window, True, 0, 5.0, "")

        dialog.assert_not_called()
        self.assertIn("[exited rc=0]", window.out.toPlainText())

    def test_a_failed_session_shows_what_went_wrong(self):
        window = self.make_window()
        window.out.setPlainText("wine: could not load ntdll")

        with patch.object(launcher, "OutputDialog") as dialog:
            launcher.Launcher._game_finished(window, False, 3, 5.0, "")

        self.assertIn("[exited rc=3]", window.out.toPlainText())
        dialog.assert_called_once()
        dialog.return_value.exec.assert_called_once_with()


class ClientLaunchTests(LauncherWidgetTest):
    def make_window(self):
        return bind(
            launcher_stand_in(out=QPlainTextEdit(), toast=FakeToast()),
            "_client_finished",
        )

    def test_a_missing_start_script_is_reported(self):
        window = self.make_window()

        with (
            patch.object(launcher, "env", SimpleNamespace(home=self.dir)),
            patch.object(launcher.QMessageBox, "warning") as warning,
            patch.object(launcher, "Runner") as runner,
        ):
            launcher.Launcher.launch_client(window)

        runner.assert_not_called()
        self.assertIn("run-winsteam-safe.sh", warning.call_args.args[2])

    def test_a_client_that_is_already_running_is_not_started_twice(self):
        window = self.make_window()
        (self.dir / "run-winsteam-safe.sh").write_text("#!/bin/sh\n")

        with (
            patch.object(launcher, "env", SimpleNamespace(home=self.dir)),
            patch.object(launcher, "steam_client_running", return_value=True),
            patch.object(launcher.QMessageBox, "information") as information,
            patch.object(launcher, "Runner") as runner,
        ):
            launcher.Launcher.launch_client(window)

        runner.assert_not_called()
        self.assertIn("already running", information.call_args.args[2])

    def test_the_client_is_started_through_the_shared_start_script(self):
        window = self.make_window()
        script = self.dir / "run-winsteam-safe.sh"
        script.write_text("#!/bin/sh\n")
        runner = Mock()
        runner.return_value.start.return_value = True

        with (
            patch.object(launcher, "env", SimpleNamespace(
                home=self.dir, log_dir=self.dir / "logs")),
            patch.object(launcher, "steam_client_running", return_value=False),
            patch.object(launcher, "Runner", runner),
        ):
            launcher.Launcher.launch_client(window)

        self.assertEqual(
            runner.return_value.start.call_args.args, ("sh", [str(script)])
        )
        self.assertIn(str(script), window.out.toPlainText())
        self.assertTrue(window.toast.messages)

    def test_the_clients_wrapper_is_started_to_outlive_the_window(self):
        """The wrapper starts the client again when Steam asks to be restarted."""
        window = self.make_window()
        (self.dir / "run-winsteam-safe.sh").write_text("#!/bin/sh\n")
        del FakeRunner.instances[:]

        with (
            patch.object(launcher, "env", SimpleNamespace(
                home=self.dir, log_dir=self.dir / "logs")),
            patch.object(launcher, "steam_client_running", return_value=False),
            patch.object(launcher, "Runner", FakeRunner),
        ):
            launcher.Launcher.launch_client(window)

        self.assertEqual(window._client_runner.log_path,
                         self.dir / "logs" / "winsteam-launcher-client.log")

    def test_a_client_that_refuses_to_start_says_nothing_encouraging(self):
        window = self.make_window()
        (self.dir / "run-winsteam-safe.sh").write_text("#!/bin/sh\n")
        runner = Mock()
        runner.return_value.start.return_value = False

        with (
            patch.object(launcher, "env", SimpleNamespace(
                home=self.dir, log_dir=self.dir / "logs")),
            patch.object(launcher, "steam_client_running", return_value=False),
            patch.object(launcher, "Runner", runner),
        ):
            launcher.Launcher.launch_client(window)

        self.assertEqual(window.toast.messages, [])

    def test_a_normal_client_exit_is_logged_and_nothing_pops_up(self):
        window = self.make_window()

        with patch.object(launcher, "OutputDialog") as dialog:
            launcher.Launcher._client_finished(window, True, 0, 42.0, "")

        dialog.assert_not_called()
        self.assertIn("42s", window.out.toPlainText())

    def test_a_client_failure_is_surfaced_with_its_output(self):
        window = self.make_window()

        with patch.object(launcher, "OutputDialog") as dialog:
            launcher.Launcher._client_finished(
                window, False, 1, 0.5, "steam.exe: crashed"
            )

        self.assertIn("[failed: rc=1]", window.out.toPlainText())
        self.assertEqual(window.toast.messages[0][2], "warn")
        dialog.return_value.exec.assert_called_once_with()

    def test_a_client_that_was_stopped_is_not_one_that_did_not_start(self):
        # Force Kill, the close question, a game's restart and winsteam-stop.sh all signal it.
        window = self.make_window()
        window._client_runner = SimpleNamespace(ended_by_stop=True)

        with patch.object(launcher, "OutputDialog") as dialog:
            launcher.Launcher._client_finished(
                window, False, 15, 300.0, "[ended by signal 15]"
            )

        dialog.assert_not_called()
        self.assertEqual(window.toast.messages, [])
        self.assertIn("[client stopped after 300s]", window.out.toPlainText())
        self.assertNotIn("failed", window.out.toPlainText())

    def test_a_client_that_fails_by_itself_is_reported_as_before(self):
        window = self.make_window()
        window._client_runner = SimpleNamespace(ended_by_stop=False)

        with patch.object(launcher, "OutputDialog") as dialog:
            launcher.Launcher._client_finished(
                window, False, 2, 300.0, "NOT LAUNCHING: no runtime"
            )

        self.assertIn("[failed: rc=2]", window.out.toPlainText())
        dialog.return_value.exec.assert_called_once_with()


class OutputListTests(LauncherWidgetTest):
    def make_window(self):
        return SimpleNamespace(hdr=QListWidget(), outputs=None,
                               hdr_backend=None)

    def fill(self, window, rows, backend="kde"):
        launcher.Launcher._apply_outputs(window, (rows, backend))

    def output(self, name, connected=True, hdr_capable=True, eotf=("PQ",)):
        return launcher.display.Output(
            name=name, connected=connected,
            hdr_capable=hdr_capable, eotf=tuple(eotf))

    def test_a_connected_hdr_display_is_offered_with_its_transfer_curves(self):
        window = self.make_window()

        self.fill(window, [self.output("DP-1", eotf=["SDR", "PQ"])])

        item = window.hdr.item(0)
        self.assertEqual(item.data(Qt.ItemDataRole.UserRole), "DP-1")
        self.assertIn("SDR/PQ", item.text())
        self.assertEqual(item.checkState(), Qt.CheckState.Unchecked)
        self.assertEqual(window.hdr_backend, "kde")

    def test_a_connected_display_the_desktop_does_not_use_is_greyed(self):
        # The desktop reported DP-1 alone, so the other connected HDR output is not one it uses.
        import dataclasses
        window = self.make_window()
        shown = dataclasses.replace(self.output("DP-1"), source="kde")
        other = dataclasses.replace(self.output("HDMI-A-2"), source="drm")

        self.fill(window, [shown, other])

        labels = {window.hdr.item(i).data(Qt.ItemDataRole.UserRole):
                  window.hdr.item(i) for i in range(window.hdr.count())}
        self.assertIn("not used by the desktop", labels["HDMI-A-2"].text())
        self.assertEqual(labels["HDMI-A-2"].foreground().color().name(),
                         color("disabled"))
        self.assertNotIn("not used", labels["DP-1"].text())
        self.assertNotEqual(labels["DP-1"].foreground().color().name(),
                            color("disabled"))
        self.assertEqual(window.outputs, [shown, other])

    def test_without_a_compositor_answer_no_display_is_ruled_out(self):
        import dataclasses
        window = self.make_window()
        rows = [dataclasses.replace(self.output(name), source="drm")
                for name in ("DP-1", "HDMI-A-2")]

        self.fill(window, rows, backend="gnome")

        self.assertEqual(window.outputs, rows)
        for index in range(window.hdr.count()):
            self.assertNotIn("not used", window.hdr.item(index).text())

    def test_a_usable_display_is_not_greyed_out(self):
        window = self.make_window()

        self.fill(window, [self.output("DP-1")])

        self.assertNotEqual(
            window.hdr.item(0).foreground().color().name(), color("disabled")
        )

    def test_a_display_that_cannot_do_hdr_is_labelled_as_such(self):
        window = self.make_window()

        self.fill(window, [self.output("DP-1", hdr_capable=False)])

        self.assertIn("no HDR support", window.hdr.item(0).text())
        self.assertEqual(
            window.hdr.item(0).foreground().color().name(), color("disabled")
        )

    def test_a_known_but_unplugged_hdr_display_is_still_offered(self):
        window = self.make_window()

        self.fill(window, [self.output("DP-1", connected=False)])

        self.assertIn("not connected", window.hdr.item(0).text())
        self.assertEqual(
            window.hdr.item(0).foreground().color().name(), color("disabled")
        )

    def test_an_unplugged_display_with_no_hdr_is_not_worth_listing(self):
        window = self.make_window()

        self.fill(window, [self.output("DP-1", connected=False,
                                       hdr_capable=False)])

        self.assertEqual(window.hdr.count(), 0)

    def test_every_detected_output_is_remembered_even_when_not_listed(self):
        window = self.make_window()

        rows = [
            self.output("DP-1"),
            self.output("HDMI-A-1", connected=False, hdr_capable=False),
        ]
        self.fill(window, rows)

        self.assertEqual(window.outputs, rows)

    def test_a_desktop_that_cannot_be_queried_leaves_an_empty_list(self):
        window = self.make_window()

        with (
            patch.object(launcher.display, "outputs", side_effect=OSError),
            patch.object(launcher.display, "backend", return_value="none"),
        ):
            result = launcher.Launcher._query_outputs(window)
        launcher.Launcher._apply_outputs(window, result)

        self.assertEqual(window.hdr.count(), 0)
        self.assertEqual(window.outputs, [])

    def test_refilling_replaces_the_previous_outputs(self):
        window = self.make_window()

        self.fill(window, [self.output("DP-1"), self.output("DP-2")])
        self.fill(window, [self.output("DP-3")])

        self.assertEqual(window.hdr.count(), 1)
        self.assertEqual([o.name for o in window.outputs], ["DP-3"])

    def test_querying_returns_the_rows_and_the_backend_together(self):
        with (
            patch.object(launcher.display, "outputs",
                         return_value=[self.output("DP-1")]),
            patch.object(launcher.display, "backend", return_value="kde"),
        ):
            rows, backend = launcher.Launcher._query_outputs(self.make_window())
        self.assertEqual([o.name for o in rows], ["DP-1"])
        self.assertEqual(backend, "kde")

    def test_outputs_arriving_late_restore_the_current_games_hdr_choice(self):
        # When the query returns after a game is selected, its saved output comes back checked.
        window = bind(SimpleNamespace(
            hdr=QListWidget(), outputs=None, hdr_backend=None,
            current="220", _loading_game=False, _hdr_want=["DP-1"]),
            "_on_outputs_ready", "_apply_outputs", "_check_hdr_outputs")

        window._on_outputs_ready(([self.output("DP-1")], "kde"))

        self.assertEqual(window.hdr.item(0).data(Qt.ItemDataRole.UserRole),
                         "DP-1")
        self.assertEqual(window.hdr.item(0).checkState(),
                         Qt.CheckState.Checked)

    def test_late_outputs_do_not_touch_hdr_while_a_game_is_still_loading(self):
        window = bind(SimpleNamespace(
            hdr=QListWidget(), outputs=None, hdr_backend=None,
            current="220", _loading_game=True, _hdr_want=["DP-9"]),
            "_on_outputs_ready", "_apply_outputs", "_check_hdr_outputs")

        window._on_outputs_ready(([self.output("DP-1")], "kde"))

        # DP-9 (the saved choice) is not force-added mid-load; only the queried DP-1 is listed.
        self.assertEqual(window.hdr.count(), 1)
        self.assertEqual(window.hdr.item(0).checkState(),
                         Qt.CheckState.Unchecked)


class OfferedGpuTests(LauncherWidgetTest):
    """What a game with no saved GPU opens on, and what the sandbox check is told of the GPU."""

    CONFIG = {"WINSTEAM_CEF_MODE": "gpu", "WINSTEAM_CEF_GPU": "0000:03:00.0"}

    def make_window(self, **fields):
        window = launcher_stand_in(
            gpu=gpu_combo(("card0", "card1", "card2")),
            _offered_gpu=None,
            _default_gpu="card0",
        )
        vars(window).update(fields)
        return bind(window, "_game_gpu_default", "_select_stored_gpu",
                    "_game_gpu_profile", "_note_offered_row")

    def asking(self, device=None, fail=False, why=None):
        """The three questions behind the offer, each answered here."""
        if why is None:
            why = "interface" if device is not None else ""
        return (
            patch.object(launcher, "read_config", return_value=self.CONFIG),
            patch.object(launcher, "cef_interface_gpu",
                         return_value="0000:03:00.0"),
            patch.object(winsteam_gpu, "offered_game_gpu",
                         side_effect=OSError if fail else None,
                         return_value=(device, why)),
        )

    def rows(self, window):
        return [window.gpu.itemText(i) for i in range(window.gpu.count())]

    def test_the_row_it_opens_on_says_the_interface_chose_it(self):
        window = self.make_window()
        config, interface, default = self.asking(
            Gpu(card="card2", vendor="nvidia"), why="interface")

        with config, interface, default:
            window._select_stored_gpu("")

        self.assertEqual(self.rows(window),
                         ["card0", "card1", "card2   the Steam interface's GPU"])

    def test_the_row_it_opens_on_says_the_overrides_named_it(self):
        window = self.make_window()
        config, interface, default = self.asking(
            Gpu(card="card1", vendor="nvidia"), why="overrides")

        with config, interface, default:
            window._select_stored_gpu("")

        self.assertEqual(
            self.rows(window),
            ["card0", "card1   named by Steam's Flatpak overrides", "card2"])

    def test_the_display_card_or_nothing_told_adds_no_note(self):
        for device, why, fail in ((Gpu(card="card0", vendor="amd"), "display", False),
                                  (None, "", False), (None, "", True)):
            with self.subTest(why=why, fail=fail):
                window = self.make_window()
                config, interface, default = self.asking(device, fail, why)

                with config, interface, default:
                    window._select_stored_gpu("")

                self.assertEqual(window.gpu.currentData(), "card0")
                self.assertEqual(self.rows(window), ["card0", "card1", "card2"])

    def test_a_note_moves_when_the_offer_is_worked_out_again(self):
        # After a refresh the overrides may name another card: only the new row has a note.
        window = self.make_window()
        config, interface, default = self.asking(
            Gpu(card="card2", vendor="nvidia"), why="interface")
        with config, interface, default:
            window._select_stored_gpu("")
        window._offered_gpu = None
        config, interface, default = self.asking(
            Gpu(card="card1", vendor="nvidia"), why="overrides")
        with config, interface, default:
            window._select_stored_gpu("")

        self.assertEqual(window.gpu.currentData(), "card1")

        self.assertEqual(
            self.rows(window),
            ["card0", "card1   named by Steam's Flatpak overrides", "card2"])
        self.assertEqual([window.gpu.itemData(i) for i in range(3)],
                         ["card0", "card1", "card2"])

    def test_working_out_the_offer_touches_no_row(self):
        # It also serves checks with no list (the simulated machines).
        window = self.make_window()
        config, interface, default = self.asking(
            Gpu(card="card2", vendor="nvidia"), why="interface")

        with config, interface, default:
            self.assertEqual(window._game_gpu_default(), "card2")

        self.assertEqual(self.rows(window), ["card0", "card1", "card2"])
        self.assertEqual(window._offered_why, "interface")

    def test_the_cached_offer_keeps_its_reason_for_the_next_game(self):
        window = self.make_window()
        config, interface, default = self.asking(
            Gpu(card="card2", vendor="nvidia"), why="overrides")
        with config, interface, default as offered:
            window._select_stored_gpu("")
            window.gpu.setItemText(2, "card2")
            window._select_stored_gpu("")

        self.assertEqual(offered.call_count, 1)
        self.assertEqual(self.rows(window)[2],
                         "card2   named by Steam's Flatpak overrides")

    def test_a_saved_gpu_adds_no_note(self):
        window = self.make_window()
        config, interface, default = self.asking(Gpu(card="card2", vendor="nvidia"))

        with config, interface, default:
            window._select_stored_gpu("card1")

        self.assertEqual(self.rows(window), ["card0", "card1", "card2"])

    def test_a_game_with_no_saved_gpu_opens_on_the_card_it_would_start_on(self):
        window = self.make_window()
        config, interface, default = self.asking(Gpu(card="card2", vendor="nvidia"))

        with config, interface as asked, default as offered:
            window._select_stored_gpu("")

        self.assertEqual(window.gpu.currentData(), "card2")
        # The interface is asked about with the settings on file; the offer follows its answer.
        asked.assert_called_once_with(self.CONFIG)
        offered.assert_called_once_with("0000:03:00.0")

    def test_a_saved_gpu_is_shown_and_nothing_is_asked(self):
        window = self.make_window()
        config, interface, default = self.asking(Gpu(card="card2", vendor="nvidia"))

        with config, interface, default as offered:
            window._select_stored_gpu("card1")

        self.assertEqual(window.gpu.currentData(), "card1")
        offered.assert_not_called()

    def test_the_display_card_stands_in_when_nothing_can_be_told(self):
        for fail in (False, True):
            with self.subTest(fail=fail):
                window = self.make_window()
                config, interface, default = self.asking(None, fail=fail)

                with config, interface, default:
                    window._select_stored_gpu("")

                self.assertEqual(window.gpu.currentData(), "card0")

    def test_it_is_worked_out_once_and_again_after_it_is_forgotten(self):
        window = self.make_window()
        config, interface, default = self.asking(Gpu(card="card2", vendor="nvidia"))

        with config, interface, default as offered:
            self.assertEqual(window._game_gpu_default(), "card2")
            self.assertEqual(window._game_gpu_default(), "card2")
            self.assertEqual(offered.call_count, 1)
            window._offered_gpu = None
            self.assertEqual(window._game_gpu_default(), "card2")
            self.assertEqual(offered.call_count, 2)

    def refreshed(self, method, *args):
        window = SimpleNamespace(
            current="220", games={}, toast=Mock(), _sandbox=object(),
            _layers=object(), _offered_gpu="card2",
            reload_game_data=Mock(), refill=Mock(),
            _restore_current_game=Mock(), show_gate=Mock(return_value=False),
        )
        with (patch.object(launcher, "clear_detection_caches"),
              patch.object(launcher.env, "reload")):
            getattr(launcher.Launcher, method)(window, *args)
        return window

    def test_refresh_forgets_it_because_overrides_change_outside(self):
        self.assertIsNone(self.refreshed("refresh_library")._offered_gpu)

    def test_saved_settings_forget_it_because_the_interface_may_have_moved(self):
        self.assertIsNone(self.refreshed("reload_env")._offered_gpu)

    def test_the_profile_is_what_winsteam_exports_and_whether_a_pin_agrees(self):
        window = self.make_window()
        window.gpu.setCurrentIndex(window.gpu.findData("card1"))

        with (patch.object(winsteam_gpu, "env_for",
                           return_value={"DRI_PRIME": "pci-x"}) as exports,
              patch.object(winsteam_gpu, "pin_agrees",
                           side_effect=[True, False]) as agrees):
            profile = window._game_gpu_profile()
            answers = (profile.agrees("DRI_PRIME", "10de:3333"),
                       profile.agrees("VK_ICD_FILENAMES", "/a.json"))

        self.assertEqual(profile.exports, {"DRI_PRIME": "pci-x"})
        exports.assert_called_once_with("card1")
        self.assertEqual(answers, (True, False))
        self.assertEqual(
            [call.args for call in agrees.call_args_list],
            [("card1", "DRI_PRIME", "10de:3333"),
             ("card1", "VK_ICD_FILENAMES", "/a.json")])

    def test_a_machine_that_cannot_be_read_agrees_with_nothing(self):
        window = self.make_window()

        with (patch.object(winsteam_gpu, "env_for", side_effect=OSError),
              patch.object(winsteam_gpu, "pin_agrees", side_effect=OSError)):
            profile = window._game_gpu_profile()
            agreed = profile.agrees("DRI_PRIME", "10de:3333")

        self.assertEqual(profile.exports, {})
        self.assertFalse(agreed)


class GpuListTests(LauncherWidgetTest):
    DEVICES = [
        Gpu(card= "card0", vendor= "amd", pci_id= "1002:1111",
         driver= "amdgpu"),
        Gpu(card= "card1", vendor= "nvidia", pci_id= "10de:2222",
         driver= ""),
    ]

    def fill(self, rows, display_gpu=None, fail=False):
        window = SimpleNamespace(gpu=QComboBox(), _default_gpu=None)
        with (
            patch.object(winsteam_gpu, "gpus",
                         side_effect=OSError if fail else None,
                         return_value=rows),
            patch.object(winsteam_gpu, "display_gpu",
                         return_value=display_gpu),
        ):
            launcher.Launcher._fill_gpus(window)
        return window

    def test_each_card_is_offered_with_the_details_needed_to_tell_them_apart(self):
        window = self.fill(self.DEVICES)

        self.assertEqual(window.gpu.count(), 2)
        self.assertEqual(window.gpu.itemData(0), "card0")
        self.assertIn("1002:1111", window.gpu.itemText(0))
        self.assertIn("amdgpu", window.gpu.itemText(0))

    def test_a_card_with_no_driver_is_still_listed(self):
        window = self.fill(self.DEVICES)

        self.assertIn("10de:2222", window.gpu.itemText(1))
        self.assertNotIn(",", window.gpu.itemText(1))

    def test_the_card_driving_the_desktop_is_marked_and_used_as_the_default(self):
        window = self.fill(self.DEVICES, display_gpu=self.DEVICES[1])

        self.assertIn("drives your display", window.gpu.itemText(1))
        self.assertEqual(window._default_gpu, "card1")

    def test_no_default_is_claimed_when_the_display_card_is_unknown(self):
        window = self.fill(self.DEVICES, display_gpu=None)

        self.assertEqual(window._default_gpu, "")

    def test_a_machine_with_no_readable_cards_says_so_and_stops_offering(self):
        window = self.fill([], fail=True)

        self.assertEqual(window.gpu.count(), 1)
        self.assertEqual(window.gpu.itemData(0), "")
        self.assertFalse(window.gpu.isEnabled())


class ForceStopButtonTests(LauncherWidgetTest):
    def test_the_button_reports_a_stop_that_is_already_under_way(self):
        window = SimpleNamespace(
            _force_stop_process=object(),
            force_stop_btn=QPushButton(),
        )

        with patch.object(launcher, "winsteam_session_running") as running:
            launcher.Launcher.refresh_force_stop_button(window)

        running.assert_not_called()
        self.assertFalse(window.force_stop_btn.isEnabled())
        self.assertIn("Force stopping", window.force_stop_btn.text())
        self.assertIn("being stopped", window.force_stop_btn.toolTip())

    def make_finish_window(self):
        return SimpleNamespace(
            _force_stop_process=Mock(),
            refresh_force_stop_button=Mock(),
            toast=FakeToast(),
        )

    def test_a_successful_stop_is_confirmed_and_the_button_refreshed(self):
        window = self.make_finish_window()

        with patch.object(launcher.QMessageBox, "warning") as warning:
            launcher.Launcher._force_stop_finished(window, True, 0, 5.0, "")

        warning.assert_not_called()
        self.assertIn("force stopped", window.toast.messages[0][0])
        self.assertIsNone(window._force_stop_process)
        window.refresh_force_stop_button.assert_called_once_with()

    def test_a_failed_stop_shows_the_output_it_produced(self):
        window = self.make_finish_window()

        with patch.object(launcher.QMessageBox, "warning") as warning:
            launcher.Launcher._force_stop_finished(
                window, False, 1, 5.0, "could not kill pid 42\n")

        self.assertEqual(warning.call_args.args[2], "could not kill pid 42")
        self.assertEqual(window.toast.messages, [])

    def test_a_silent_failure_still_explains_itself(self):
        window = self.make_finish_window()

        with patch.object(launcher.QMessageBox, "warning") as warning:
            launcher.Launcher._force_stop_finished(window, False, 1, 5.0, "")

        self.assertTrue(warning.call_args.args[2].strip())

    def test_a_stop_requested_with_nothing_running_only_refreshes_the_button(self):
        window = SimpleNamespace(refresh_force_stop_button=Mock())

        with patch.object(launcher, "winsteam_session_running",
                          return_value=False):
            launcher.Launcher.force_stop_steam(window)

        window.refresh_force_stop_button.assert_called_once_with()


class BannerTests(LauncherWidgetTest):
    def test_a_game_with_no_artwork_leaves_the_banner_empty_but_visible(self):
        import winsteam.ui.art

        banner = Mock()
        window = SimpleNamespace(banner=banner)

        with (
            patch.object(launcher, "read_config", return_value={}),
            patch.object(winsteam.ui.art, "art_path", return_value=None),
        ):
            launcher.Launcher.show_banner(window, "220")

        banner.setVisible.assert_called_once_with(True)
        banner.clear.assert_called_once_with()
        banner.setPixmap.assert_not_called()

    def test_cached_artwork_is_shown_at_a_fixed_width(self):
        import winsteam.ui.art

        art = self.dir / "header.png"
        QPixmap(920, 430).save(str(art))
        banner = Mock()
        window = SimpleNamespace(banner=banner)

        with (
            patch.object(launcher, "read_config", return_value={}),
            patch.object(winsteam.ui.art, "art_path", return_value=art),
        ):
            launcher.Launcher.show_banner(window, "220")

        banner.clear.assert_not_called()
        self.assertEqual(banner.setPixmap.call_args.args[0].width(), 460)

    def test_unreadable_artwork_falls_back_to_an_empty_banner(self):
        import winsteam.ui.art

        broken = self.dir / "header.png"
        broken.write_text("not an image")
        banner = Mock()
        window = SimpleNamespace(banner=banner)

        with (
            patch.object(launcher, "read_config", return_value={}),
            patch.object(winsteam.ui.art, "art_path", return_value=broken),
        ):
            launcher.Launcher.show_banner(window, "220")

        banner.clear.assert_called_once_with()

    def test_an_art_cache_that_raises_leaves_the_banner_empty(self):
        import winsteam.ui.art

        banner = Mock()
        window = SimpleNamespace(banner=banner)

        with (
            patch.object(launcher, "read_config", return_value={}),
            patch.object(winsteam.ui.art, "art_path", side_effect=OSError),
        ):
            launcher.Launcher.show_banner(window, "220")

        banner.clear.assert_called_once_with()

    def test_the_open_game_gets_a_fresh_banner_when_artwork_arrives(self):
        from PyQt6.QtWidgets import QListWidgetItem

        widget = QListWidget()
        item = QListWidgetItem("Half-Life 2")
        item.setData(Qt.ItemDataRole.UserRole, "220")
        widget.addItem(item)
        window = SimpleNamespace(list=widget, current="220",
                                 show_banner=Mock())

        with patch.object(launcher, "art_icon",
                          return_value=QIcon(QPixmap(4, 4))):
            launcher.Launcher.refresh_icons(window)

        window.show_banner.assert_called_once_with("220")

    def test_rows_without_artwork_are_given_it_when_it_appears(self):
        from PyQt6.QtWidgets import QListWidgetItem

        widget = QListWidget()
        item = QListWidgetItem("Half-Life 2")
        item.setData(Qt.ItemDataRole.UserRole, "220")
        widget.addItem(item)
        window = SimpleNamespace(list=widget, current=None)

        icon = QIcon(QPixmap(4, 4))
        with patch.object(launcher, "art_icon", return_value=icon) as art:
            launcher.Launcher.refresh_icons(window)

        art.assert_called_once_with("220")
        self.assertFalse(item.icon().isNull())


class PrefixGateTests(LauncherWidgetTest):
    def make_window(self):
        stack = QStackedWidget()
        stack.addWidget(QWidget())
        stack.addWidget(QWidget())
        keep = QPushButton()
        keep.setVisible(True)
        return SimpleNamespace(
            stack=stack,
            gate_path=QLabel(),
            _gate_sub=QLabel(),
            _gate_keep=keep,
            _fit_gate_text=Mock(),
            current=None,
            toast=FakeToast(),
            reload_game_data=Mock(),
            refill=Mock(),
            _restore_current_game=Mock(),
            show_gate=Mock(return_value=True),
        )

    def test_a_registered_prefix_opens_straight_into_the_library(self):
        window = self.make_window()

        with patch.object(launcher, "needs_first_time_setup",
                          return_value=False):
            self.assertTrue(launcher.Launcher.show_gate(window))

        self.assertEqual(window.stack.currentIndex(), 1)

    def test_without_a_prefix_the_setup_gate_says_where_it_looked(self):
        window = self.make_window()

        with (
            patch.object(launcher, "needs_first_time_setup",
                         return_value=True),
            patch.object(launcher, "reset_kept_client", return_value=False),
            patch.object(launcher.QTimer, "singleShot"),
            patch.object(launcher, "env",
                         SimpleNamespace(prefix_root=self.dir / "prefix-1")),
        ):
            self.assertFalse(launcher.Launcher.show_gate(window))

        self.assertEqual(window.stack.currentIndex(), 0)
        self.assertIn(str(self.dir / "prefix-1"), window.gate_path.text())
        self.assertEqual(window._gate_sub.text(), launcher.GATE_TEXT_NEW)
        self.assertTrue(window._gate_keep.isHidden())

    def test_after_a_reset_that_kept_the_client_the_gate_says_so(self):
        window = self.make_window()
        window._gate_keep.setVisible(False)

        with (
            patch.object(launcher, "needs_first_time_setup",
                         return_value=True),
            patch.object(launcher, "reset_kept_client", return_value=True),
            patch.object(launcher.QTimer, "singleShot"),
            patch.object(launcher, "env",
                         SimpleNamespace(prefix_root=self.dir / "prefix-1")),
        ):
            launcher.Launcher.show_gate(window)

        self.assertEqual(window._gate_sub.text(), launcher.GATE_TEXT_KEPT)
        self.assertIn("still holds the Windows Steam client", launcher.GATE_TEXT_KEPT)
        self.assertNotIn("No Windows Steam client was found", launcher.GATE_TEXT_KEPT)
        self.assertFalse(window._gate_keep.isHidden())

    def test_using_the_prefix_as_it_is_registers_it_and_reloads(self):
        window = self.make_window()
        window.reload_env = Mock()
        root = self.dir / "prefix-9999998"

        with (
            patch.object(launcher, "env", SimpleNamespace(prefix_root=root)),
            patch.object(launcher, "register_prefix") as register,
        ):
            launcher.Launcher.use_prefix_as_is(window)

        register.assert_called_once_with(root)
        self.assertIn(str(root), window.reload_env.call_args.args[0])

    def test_a_prefix_that_cannot_be_registered_is_not_reloaded_as_used(self):
        window = self.make_window()
        window.reload_env = Mock()
        root = self.dir / "prefix-9999998"

        with (
            patch.object(launcher, "env", SimpleNamespace(prefix_root=root)),
            patch.object(launcher, "register_prefix",
                         side_effect=OSError(30, "Read-only file system")),
            patch.object(launcher.QMessageBox, "warning") as warned,
        ):
            launcher.Launcher.use_prefix_as_is(window)

        window.reload_env.assert_not_called()
        self.assertEqual(warned.call_args.args[1], "Could not save settings")
        self.assertIn("Read-only", warned.call_args.args[2])

    def test_a_backup_restored_from_the_gate_reloads(self):
        window = self.make_window()
        window.reload_env = Mock()
        with patch.object(launcher, "restore_backup_interactively",
                          return_value=False) as restore:
            launcher.Launcher.restore_backup(window)
        restore.assert_called_once_with(window)
        window.reload_env.assert_not_called()
        with patch.object(launcher, "restore_backup_interactively",
                          return_value=True):
            launcher.Launcher.restore_backup(window)
        window.reload_env.assert_called_once_with()

    def open_setup(self, installed, registered=True):
        window = self.make_window()
        window.reload_env = Mock()
        wizard = Mock()
        wizard.installed_ok = installed
        with (
            patch.object(launcher, "SetupWizard", return_value=wizard),
            patch.object(launcher, "windows_client_installed", return_value=registered),
            patch.object(launcher, "clear_needs_setup") as cleared,
        ):
            launcher.Launcher.open_setup(window)
        wizard.exec.assert_called_once_with()
        window.reload_env.assert_called_once_with()
        return cleared

    def test_closing_the_wizard_at_once_keeps_the_gate(self):
        # A client in the prefix alone must not clear it.
        self.open_setup(installed=False).assert_not_called()

    def test_a_finished_install_ends_the_gate(self):
        self.open_setup(installed=True).assert_called_once_with()

    def test_a_finished_install_without_a_client_keeps_the_gate(self):
        self.open_setup(installed=True, registered=False).assert_not_called()

    def test_cancelling_the_prefix_picker_changes_nothing(self):
        window = self.make_window()
        window.reload_env = Mock()

        with patch.object(launcher.QFileDialog, "getExistingDirectory",
                          return_value=""):
            launcher.Launcher.locate_prefix(window)

        window.reload_env.assert_not_called()

    def test_a_located_prefix_that_cannot_be_registered_is_not_reloaded(self):
        window = self.make_window()
        window.reload_env = Mock()
        root = self.dir / "prefix-9999998"

        with (
            patch.object(launcher.QFileDialog, "getExistingDirectory",
                         return_value=str(root)),
            patch.object(launcher, "normalize_prefix_root",
                         return_value=(root, None)),
            patch.object(launcher, "register_prefix",
                         side_effect=OSError(30, "Read-only file system")),
            patch.object(launcher.QMessageBox, "warning") as warned,
        ):
            launcher.Launcher.locate_prefix(window)

        window.reload_env.assert_not_called()
        self.assertEqual(warned.call_args.args[1], "Could not save settings")

    def test_a_directory_that_is_not_a_prefix_is_refused_with_a_reason(self):
        window = self.make_window()
        window.reload_env = Mock()

        with (
            patch.object(launcher.QFileDialog, "getExistingDirectory",
                         return_value=str(self.dir)),
            patch.object(launcher, "normalize_prefix_root",
                         return_value=(None, "no wine prefix found there")),
            patch.object(launcher.QMessageBox, "warning") as warning,
            patch.object(launcher, "register_prefix") as register,
        ):
            launcher.Launcher.locate_prefix(window)

        self.assertIn("no wine prefix", warning.call_args.args[2])
        register.assert_not_called()
        window.reload_env.assert_not_called()

    def test_a_valid_prefix_is_registered_and_the_launcher_reloads(self):
        window = self.make_window()
        window.reload_env = Mock()
        root = self.dir / "prefix-9999998"

        with (
            patch.object(launcher.QFileDialog, "getExistingDirectory",
                         return_value=str(root)),
            patch.object(launcher, "normalize_prefix_root",
                         return_value=(root, None)),
            patch.object(launcher, "register_prefix") as register,
        ):
            launcher.Launcher.locate_prefix(window)

        register.assert_called_once_with(root)
        self.assertIn(str(root), window.reload_env.call_args.args[0])

    def test_a_questionable_prefix_is_only_registered_once_confirmed(self):
        window = self.make_window()
        window.reload_env = Mock()
        root = self.dir / "prefix"

        with (
            patch.object(launcher.QFileDialog, "getExistingDirectory",
                         return_value=str(root)),
            patch.object(launcher, "normalize_prefix_root",
                         return_value=(root, "the name has no digits in it")),
            patch.object(launcher.QMessageBox, "question",
                         return_value=QMessageBox.StandardButton.No),
            patch.object(launcher, "register_prefix") as register,
        ):
            launcher.Launcher.locate_prefix(window)

        register.assert_not_called()

        with (
            patch.object(launcher.QFileDialog, "getExistingDirectory",
                         return_value=str(root)),
            patch.object(launcher, "normalize_prefix_root",
                         return_value=(root, "the name has no digits in it")),
            patch.object(launcher.QMessageBox, "question",
                         return_value=QMessageBox.StandardButton.Yes),
            patch.object(launcher, "register_prefix") as register,
        ):
            launcher.Launcher.locate_prefix(window)

        register.assert_called_once_with(root)

    def test_reloading_reports_through_a_toast_when_the_gate_is_open(self):
        window = self.make_window()

        with (
            patch.object(launcher.env, "reload"),
            patch.object(launcher.QMessageBox, "information") as information,
        ):
            launcher.Launcher.reload_env(window, "Registered prefix: /tmp/x")

        self.assertEqual(window.toast.messages[0][0],
                         "Registered prefix: /tmp/x")
        information.assert_not_called()
        window.reload_game_data.assert_called_once_with()
        window.refill.assert_called_once_with()

    def test_reloading_falls_back_to_a_dialog_while_the_gate_is_shut(self):
        window = self.make_window()
        window.show_gate = Mock(return_value=False)

        with (
            patch.object(launcher.env, "reload"),
            patch.object(launcher.QMessageBox, "information") as information,
        ):
            launcher.Launcher.reload_env(window, "Registered prefix: /tmp/x")

        self.assertEqual(window.toast.messages, [])
        self.assertIn("/tmp/x", information.call_args.args[2])


class LibraryRefreshTests(LauncherWidgetTest):
    def test_a_refresh_rebuilds_the_library_and_drops_stale_detections(self):
        import winsteam.games as games_module

        games_module._RENDERER_CACHE["220"] = "dxvk"
        games_module._GAME_BITNESS_CACHE["220"] = 64
        self.addCleanup(games_module._RENDERER_CACHE.clear)
        self.addCleanup(games_module._GAME_BITNESS_CACHE.clear)
        window = SimpleNamespace(
            current="220",
            games={"220": ("Half-Life 2", "Half-Life 2")},
            reload_game_data=Mock(),
            refill=Mock(),
            _restore_current_game=Mock(),
            toast=FakeToast(),
        )

        launcher.Launcher.refresh_library(window)

        window.reload_game_data.assert_called_once_with()
        window.refill.assert_called_once_with()
        window._restore_current_game.assert_called_once_with("220")
        self.assertEqual(games_module._RENDERER_CACHE, {})
        self.assertEqual(games_module._GAME_BITNESS_CACHE, {})
        self.assertIn("1 games", window.toast.messages[0][0])

    def test_reloading_game_data_takes_names_dates_and_play_times_together(self):
        window = SimpleNamespace()
        with (
            patch.object(launcher, "steam_game_metadata",
                         return_value={"220": {"name": "Half-Life 2"}}),
            patch.object(games_module, "installed_games", return_value={}),
            patch.object(launcher, "steam_last_played",
                         return_value={"220": 99}),
        ):
            launcher.Launcher.reload_game_data(window)

        self.assertEqual(window.games, {"220": ("Half-Life 2", "")})
        self.assertEqual(window.last_played, {"220": 99})


class UpdateNoticeTests(LauncherWidgetTest):
    def test_a_newer_release_is_announced_once_it_is_known(self):
        window = SimpleNamespace(show_wineland_update_notice=Mock())

        launcher.Launcher._update_checked(
            window, True, 0, 1.0, "newer release available: v9.1\n")

        self.assertEqual(window._update_tag, "v9.1")
        window.show_wineland_update_notice.assert_called_once_with()

    def test_being_up_to_date_leaves_no_tag_behind(self):
        window = SimpleNamespace(show_wineland_update_notice=Mock())

        launcher.Launcher._update_checked(window, True, 0, 1.0, "up to date\n")

        self.assertEqual(window._update_tag, "")

    def checked(self, installed):
        """The tag kept and the notices shown once the updater's check has named what is installed."""
        window = SimpleNamespace(toast=FakeToast())
        window.show_wineland_update_notice = MethodType(
            launcher.Launcher.show_wineland_update_notice, window)
        launcher.Launcher._update_checked(
            window, True, 0, 1.0,
            f"  installed: {installed}\n  newest whitelisted: build-2\n"
            "  variant:   x86_64_v3\n  -> newer release available: build-2\n")
        return window._update_tag, [text for text, _msecs, _kind in window.toast.messages]

    def test_the_first_build_of_a_fresh_install_is_not_an_update(self):
        self.assertEqual(self.checked("<none>"), ("", []))

    def test_a_newer_build_than_the_installed_one_is(self):
        tag, shown = self.checked("build-1")

        self.assertEqual(tag, "build-2")
        self.assertEqual(len(shown), 1)
        self.assertIn("Wineland update available: build-2.", shown[0])

    def test_only_a_known_tag_is_worth_a_notification(self):
        window = SimpleNamespace(_update_tag="", toast=FakeToast())
        launcher.Launcher.show_wineland_update_notice(window)
        self.assertEqual(window.toast.messages, [])

        window._update_tag = "v9.1"
        launcher.Launcher.show_wineland_update_notice(window)
        self.assertIn("v9.1", window.toast.messages[0][0])
        self.assertEqual(window.toast.messages[0][2], "warn")

    def test_the_notice_names_where_the_update_is_installed(self):
        # Settings' button installs the update, and the notice names it.
        window = SimpleNamespace(_update_tag="v9.1", toast=FakeToast())

        launcher.Launcher.show_wineland_update_notice(window)

        text = window.toast.messages[0][0]
        self.assertIn("Settings", text)
        self.assertIn(launcher.SELECT_WINELAND, text)
        section = settings_ui.MaintenanceSection()
        self.addCleanup(section.deleteLater)
        buttons = [b.text() for b in section.findChildren(QPushButton)]
        self.assertIn(launcher.SELECT_WINELAND, buttons)

    def test_the_launcher_offers_no_install_of_its_own(self):
        for name in ("run_update", "_update_done"):
            self.assertFalse(hasattr(launcher.Launcher, name), name)


class HdrAdviceTests(LauncherWidgetTest):
    def make_window(self, checked, envs, engine="dxvk"):
        renderer = renderer_combo()
        renderer.setCurrentIndex(renderer.findData(engine))
        panel = FakeEnvPanel()
        return bind(SimpleNamespace(
            hdr=hdr_list([(name, name in checked)
                          for name in ("DP-1", "HDMI-A-1")]),
            renderer=renderer,
            _auto_renderer=engine,
            env_panel=panel,
            _effective_env_pairs=lambda: dict(envs),
            _set_env=lambda key, value: panel.set_assignment(key, value),
            outputs=None,
        ), "_advise_nvidia_hdr_layer", "_ticked_hdr_outputs")

    def advise(self, window, answer=None, needs_layer=False,
               layer_installed=True):
        with (
            patch.object(launcher.display, "nvidia_needs_hdr_layer",
                         return_value=needs_layer),
            patch.object(launcher.display, "hdr_layer_installed",
                         return_value=layer_installed),
            patch.object(launcher.display, "nvidia_driver_version",
                         return_value=(560, 35, 3)),
            patch.object(launcher.QMessageBox, "question",
                         return_value=answer) as question,
            patch.object(launcher.QMessageBox, "information") as information,
        ):
            result = launcher.Launcher.confirm_hdr_launch(window)
        return result, question, information

    def advise_warned(self, window, needs_layer=True, layer_installed=False):
        with (
            patch.object(launcher.display, "nvidia_needs_hdr_layer",
                         return_value=needs_layer),
            patch.object(launcher.display, "hdr_layer_installed",
                         return_value=layer_installed),
            patch.object(launcher.display, "nvidia_driver_version",
                         return_value=(560, 35, 3)),
            patch.object(launcher.QMessageBox, "question") as question,
            patch.object(launcher.QMessageBox, "warning") as warning,
            patch.object(launcher.QMessageBox, "information"),
        ):
            result = launcher.Launcher.confirm_hdr_launch(window)
        return result, question, warning

    def ask_about_outputs(self, window, answer):
        with (
            patch.object(launcher.display, "nvidia_needs_hdr_layer",
                         return_value=False),
            patch.object(launcher, "confirm_hdr_outputs",
                         return_value=answer) as confirm,
            patch.object(launcher.QMessageBox, "information"),
        ):
            result = launcher.Launcher.confirm_hdr_launch(window)
        return result, confirm

    def test_a_ticked_output_the_desktop_does_not_use_is_asked_about(self):
        """Without the question the game would launch in SDR with nothing said."""
        window = self.make_window(["HDMI-A-1"], {})
        window.outputs = [output_row("DP-1"),
                          output_row("HDMI-A-1", source="drm")]

        result, confirm = self.ask_about_outputs(window, answer=False)

        self.assertFalse(result)
        (parent, problems), _kwargs = confirm.call_args
        self.assertIs(parent, window)
        self.assertEqual(len(problems), 1)
        self.assertIn("HDMI-A-1 is connected, but the desktop does not use it",
                      problems[0])

    def test_launching_anyway_goes_on(self):
        window = self.make_window(["HDMI-A-1"], {})
        window.outputs = [output_row("DP-1"),
                          output_row("HDMI-A-1", source="drm")]

        result, confirm = self.ask_about_outputs(window, answer=True)

        self.assertTrue(result)
        confirm.assert_called_once()

    def test_an_unplugged_and_a_vanished_output_are_asked_about_too(self):
        window = self.make_window(["DP-1", "HDMI-A-1"], {})
        window.outputs = [output_row("HDMI-A-1", connected=False)]

        _result, confirm = self.ask_about_outputs(window, answer=False)

        problems = confirm.call_args.args[1]
        self.assertEqual(len(problems), 2)
        self.assertIn("DP-1 is not among the outputs", problems[0])
        self.assertIn("HDMI-A-1 is not connected", problems[1])

    def test_outputs_not_loaded_yet_raise_no_question(self):
        window = self.make_window(["HDMI-A-1"], {})

        result, confirm = self.ask_about_outputs(window, answer=False)

        self.assertTrue(result)
        confirm.assert_not_called()

    def test_outputs_that_can_be_switched_raise_no_question(self):
        window = self.make_window(["DP-1"], {})
        window.outputs = [output_row("DP-1"),
                          output_row("HDMI-A-1", source="drm")]

        result, confirm = self.ask_about_outputs(window, answer=False)

        self.assertTrue(result)
        confirm.assert_not_called()

    def test_an_unusable_output_that_is_not_ticked_raises_no_question(self):
        window = self.make_window([], {})
        window.outputs = [output_row("DP-1"),
                          output_row("HDMI-A-1", source="drm")]

        result, confirm = self.ask_about_outputs(window, answer=False)

        self.assertTrue(result)
        confirm.assert_not_called()

    def test_a_game_with_no_hdr_output_and_no_hdr_variable_asks_nothing(self):
        window = self.make_window([], {})

        result, question, information = self.advise(window)

        self.assertTrue(result)
        question.assert_not_called()
        information.assert_not_called()

    def test_hdr_on_a_direct3d_game_without_the_variable_asks_nothing(self):
        """Ticking the monitor is enough: the launch sets DXVK_HDR=1 itself."""
        for engine in ("dxvk", "vkd3d"):
            with self.subTest(engine=engine):
                window = self.make_window(["DP-1"], {}, engine=engine)

                result, question, information = self.advise(window)

                self.assertTrue(result)
                question.assert_not_called()
                information.assert_not_called()
                self.assertEqual(window.env_panel.assignments, {})

    def test_a_game_already_rendering_hdr_is_left_alone(self):
        window = self.make_window(["DP-1"], {"DXVK_HDR": "1"})

        _result, question, information = self.advise(window)

        question.assert_not_called()
        information.assert_not_called()

    def test_an_engine_that_does_not_go_through_dxvk_is_not_asked_about(self):
        window = self.make_window(["DP-1"], {}, engine="opengl")

        _result, question, _information = self.advise(window)

        question.assert_not_called()

    def test_hdr_set_for_the_game_but_no_monitor_is_pointed_out(self):
        window = self.make_window([], {"DXVK_HDR": "1"})

        result, _question, information = self.advise(window)

        self.assertTrue(result)
        message = information.call_args.args[2]
        self.assertIn("no HDR output is selected", message)
        # It is described as an override, not as a requirement.
        self.assertIn("whatever the desktop says", message)
        self.assertIn("a launch with a monitor ticked sets it itself", message)
        self.assertNotIn("HDR follows the desktop", message)

    def test_an_old_nvidia_driver_offers_the_presentation_layer_first(self):
        window = self.make_window(["DP-1"], {"DXVK_HDR": "1"})

        result, question, _information = self.advise(
            window, QMessageBox.StandardButton.Yes, needs_layer=True)

        self.assertTrue(result)
        self.assertEqual(window.env_panel.assignments, {"ENABLE_HDR_WSI": "1"})
        self.assertIn("560.35.3", question.call_args.args[2])

    def test_cancelling_the_driver_layer_offer_stops_the_launch(self):
        window = self.make_window(["DP-1"], {"DXVK_HDR": "1"})

        result, _question, _information = self.advise(
            window, QMessageBox.StandardButton.Cancel, needs_layer=True)

        self.assertFalse(result)

    def test_a_missing_layer_is_named_instead_of_being_offered(self):
        """Setting the variable would switch on a layer that is not there."""
        window = self.make_window(["DP-1"], {"DXVK_HDR": "1"})

        result, question, warning = self.advise_warned(window)

        self.assertTrue(result)
        question.assert_not_called()
        self.assertEqual(window.env_panel.assignments, {})
        self.assertIn("not installed", warning.call_args.args[2])

    def test_the_missing_layer_is_named_by_its_project_and_no_one_distributions_package(self):
        window = self.make_window(["DP-1"], {"DXVK_HDR": "1"})

        _result, _question, warning = self.advise_warned(window)

        said = warning.call_args.args[2]
        self.assertIn("Install the Vulkan HDR layer (the VK_hdr_layer project; distributions "
                      "package it under names like vk-hdr-layer), or turn HDR off for this game, "
                      "otherwise HDR will not reach it.", said)
        self.assertNotIn("kwin6", said)

    def test_an_installed_layer_is_not_advertised_as_missing(self):
        window = self.make_window(["DP-1"], {"DXVK_HDR": "1"})

        _result, question, warning = self.advise_warned(
            window, layer_installed=True)

        warning.assert_not_called()
        self.assertIn("does not ask for it", question.call_args.args[2])

    def test_an_engine_is_resolved_from_detection_when_none_was_chosen(self):
        renderer = renderer_combo()
        window = SimpleNamespace(renderer=renderer, _auto_renderer="dxvk")

        self.assertTrue(launcher.Launcher._renderer_resolved(window))

        window._auto_renderer = ""
        self.assertFalse(launcher.Launcher._renderer_resolved(window))


class ArtworkTests(LauncherWidgetTest):
    def png(self, width=920, height=430):
        path = self.dir / "header.png"
        pixmap = QPixmap(width, height)
        pixmap.fill(Qt.GlobalColor.blue)
        pixmap.save(str(path))
        return path

    def art(self, path, **kwargs):
        import winsteam.ui.art

        with patch.object(winsteam.ui.art, "art_path", return_value=path):
            return launcher.art_icon("220", **kwargs)

    def test_cached_header_art_becomes_a_list_thumbnail(self):
        icon = self.art(self.png())

        self.assertIsNotNone(icon)
        self.assertFalse(icon.isNull())
        size = icon.availableSizes()[0]
        self.assertLessEqual(size.width(), 88)
        self.assertLessEqual(size.height(), 41)

    def test_a_game_with_no_cached_art_has_no_thumbnail(self):
        self.assertIsNone(self.art(None))

    def test_a_corrupt_image_is_treated_as_no_art_at_all(self):
        broken = self.dir / "header.png"
        broken.write_text("not an image")

        self.assertIsNone(self.art(broken))

    def test_an_art_cache_that_cannot_be_read_is_not_fatal(self):
        import winsteam.ui.art

        with patch.object(winsteam.ui.art, "art_path", side_effect=OSError):
            self.assertIsNone(launcher.art_icon("220"))

    def test_the_dimmed_and_flagged_variants_still_produce_a_thumbnail(self):
        for kwargs in ({"dim": True}, {"warning": True},
                       {"dim": True, "warning": True}):
            with self.subTest(**kwargs):
                icon = self.art(self.png(), **kwargs)
                self.assertIsNotNone(icon)
                self.assertFalse(icon.isNull())

    def test_a_requested_thumbnail_size_is_honoured(self):
        icon = self.art(self.png(), w=44, h=20)

        size = icon.availableSizes()[0]
        self.assertLessEqual(size.width(), 44)
        self.assertLessEqual(size.height(), 20)


class GatePageTests(LauncherWidgetTest):
    def test_the_empty_editor_explains_itself(self):
        page = launcher.Launcher.build_empty_state(SimpleNamespace())

        labels = page.findChildren(QLabel)
        self.assertTrue(any("Ready to launch" in label.text()
                            for label in labels))

    def test_the_welcome_page_offers_setup_and_locating_a_prefix(self):
        window = SimpleNamespace(open_setup=Mock(), locate_prefix=Mock(),
                                 use_prefix_as_is=Mock(), restore_backup=Mock(),
                                 _fit_gate_text=Mock())

        with patch.object(launcher.QTimer, "singleShot"):
            page = launcher.Launcher.build_welcome(window)

        buttons = page.findChildren(QPushButton)
        self.assertEqual(len(buttons), 4)
        for button in buttons:
            button.click()
        window.open_setup.assert_called_once()
        window.locate_prefix.assert_called_once()
        window.use_prefix_as_is.assert_called_once()
        window.restore_backup.assert_called_once()
        self.assertEqual(window.gate_path.text(), "")
        self.assertEqual(window._gate_sub.text(), launcher.GATE_TEXT_NEW)

    def test_wrapped_gate_text_is_given_room_for_every_line(self):
        window = SimpleNamespace(
            _gate_sub=QLabel("word " * 200),
            gate_path=QLabel("Looking in: /var/tmp/prefix-9999998"),
        )
        window._gate_sub.setWordWrap(True)
        window._gate_sub.setFixedWidth(560)
        window.gate_path.setFixedWidth(560)

        launcher.Launcher._fit_gate_text(window)

        self.assertGreater(window._gate_sub.minimumHeight(),
                           window.gate_path.minimumHeight())

    def test_the_gate_copes_with_labels_that_do_not_exist_yet(self):
        launcher.Launcher._fit_gate_text(
            SimpleNamespace(_gate_sub=None, gate_path=None))

    def test_running_setup_reloads_the_environment_afterwards(self):
        window = SimpleNamespace(reload_env=Mock())
        wizard = Mock()

        with (
            patch.object(launcher, "SetupWizard", return_value=wizard),
            patch.object(launcher, "windows_client_installed", return_value=False),
        ):
            launcher.Launcher.open_setup(window)

        wizard.exec.assert_called_once_with()
        window.reload_env.assert_called_once_with()

    def test_completing_setup_dismisses_the_forced_setup_gate(self):
        window = SimpleNamespace(reload_env=Mock())

        with (
            patch.object(launcher, "SetupWizard", return_value=Mock()),
            patch.object(launcher, "windows_client_installed", return_value=True),
            patch.object(launcher, "clear_needs_setup") as cleared,
        ):
            launcher.Launcher.open_setup(window)

        cleared.assert_called_once_with()

    def test_a_cancelled_setup_leaves_the_gate_forced(self):
        window = SimpleNamespace(reload_env=Mock())

        with (
            patch.object(launcher, "SetupWizard", return_value=Mock()),
            patch.object(launcher, "windows_client_installed", return_value=False),
            patch.object(launcher, "clear_needs_setup") as cleared,
        ):
            launcher.Launcher.open_setup(window)

        cleared.assert_not_called()


class SettingsHandoffTests(LauncherWidgetTest):
    def make_window(self):
        return SimpleNamespace(
            reload_env=Mock(),
            current=None,
            _refresh_environment_panel=Mock(),
            open_setup=Mock(),
        )

    def open_with(self, post_action, accepted=True):
        window = self.make_window()
        dialog = Mock()
        dialog.exec.return_value = (QDialog.DialogCode.Accepted.value if accepted
                                    else QDialog.DialogCode.Rejected.value)
        dialog.post_action = post_action
        with patch.object(launcher, "SettingsDialog", return_value=dialog):
            launcher.Launcher.open_settings(window)
        return window

    def test_asking_to_run_setup_opens_the_wizard(self):
        window = self.open_with("open-wizard")
        window.open_setup.assert_called_once_with()

    def test_a_save_or_a_reset_reloads_and_opens_no_wizard(self):
        # A reset leaves only the setup marker it wrote; the reload finds it and shows the gate.
        window = self.open_with(None)
        window.reload_env.assert_called_once_with()
        window.open_setup.assert_not_called()


class WinelandUpdateTests(LauncherWidgetTest):
    def test_the_update_check_runs_the_shared_update_script(self):
        del FakeRunner.instances[:]
        window = SimpleNamespace(_update_checked=Mock())

        with (
            patch.object(launcher, "Runner", FakeRunner),
            patch.object(launcher, "env", SimpleNamespace(home=self.dir)),
        ):
            launcher.Launcher.check_for_update(window)

        self.assertEqual(
            window._upd.started,
            ("sh", [str(self.dir / "winsteam-update.sh"), "check"]),
        )

class CompatibilityPanelTests(LauncherWidgetTest):
    def make_window(self, entries=(), renderer="dxvk"):
        combo = renderer_combo()
        combo.setCurrentIndex(combo.findData(renderer))
        panel = FakeEnvPanel(entries)
        window = SimpleNamespace(
            current="220",
            games={"220": ("Half-Life 2", "Half-Life 2")},
            renderer=combo,
            _auto_renderer=renderer,
            _loading_game=False,
            env_panel=panel,
            compatibility=Mock(),
            environment_issues=Mock(return_value=[]),
            _update_environment_warnings=Mock(),
            validate_environment_rows=Mock(),
            _load_renderer_compatibility=Mock(),
            _game_environment_entries=lambda: list(entries),
            _environment_entries=lambda: list(entries),
            _game_gpu_vendor=lambda: "nvidia",
        )
        return bind(window, "_sarek_enabled", "_effective_env_pairs",
                    "_environment_context")

    def test_the_compatibility_panel_is_given_the_whole_launch_context(self):
        window = self.make_window(
            [EnvEntry("PROTON_DXVK_SAREK", "1", "game", 0)]
        )

        with (
            patch.object(launcher, "read_config",
                         return_value={"WINSTEAM_SHOW_OTHER_RENDERER_OPTIONS": "1"}),
            patch.object(launcher, "game_install_root",
                         return_value=self.dir),
        ):
            launcher.Launcher._load_renderer_compatibility(window, reset=True)

        context = window.compatibility.load.call_args.args[0]
        self.assertEqual(context.appid, "220")
        self.assertEqual(context.renderer, "dxvk")
        self.assertTrue(context.sarek)
        self.assertEqual(context.game_root, self.dir)
        self.assertTrue(window.compatibility.load.call_args.kwargs["reset"])
        window._update_environment_warnings.assert_called_once_with([])

    def test_sarek_set_to_none_reaches_the_panel_as_off(self):
        # The launch reads none as off and prepares plain DXVK, so no Sarek-only options show.
        window = self.make_window(
            [EnvEntry("PROTON_DXVK_SAREK", "none", "game", 0)]
        )

        with (
            patch.object(launcher, "read_config",
                         return_value={"WINSTEAM_SHOW_OTHER_RENDERER_OPTIONS": "1"}),
            patch.object(launcher, "game_install_root",
                         return_value=self.dir),
        ):
            launcher.Launcher._load_renderer_compatibility(window, reset=True)

        context = window.compatibility.load.call_args.args[0]
        self.assertFalse(context.sarek)

    def test_an_environment_edit_re_examines_the_renderer_choice(self):
        window = self.make_window([EnvEntry("DXVK_HDR", "1", "game", 0)])

        launcher.Launcher._environment_changed(window)

        effective, sarek = window.compatibility.update_environment.call_args.args
        self.assertEqual(effective, {"DXVK_HDR": "1"})
        self.assertFalse(sarek)
        window.validate_environment_rows.assert_called_once_with()

    def test_edits_made_while_a_game_loads_are_not_re_examined(self):
        window = self.make_window()
        window._loading_game = True

        launcher.Launcher._environment_changed(window)

        window.compatibility.update_environment.assert_not_called()
        window.validate_environment_rows.assert_not_called()

    def test_changing_the_global_settings_reloads_the_editor(self):
        window = self.make_window()

        with patch.object(
            launcher, "read_config",
            return_value={
                "WINSTEAM_GLOBAL_ENV": "MANGOHUD=1",
                "WINSTEAM_ALLOW_CUSTOM_ENV": "1",
                "WINSTEAM_SHOW_UNSUPPORTED_ENV": "0",
            },
        ):
            launcher.Launcher._refresh_environment_panel(window)

        self.assertEqual(
            window.env_panel.loaded,
            (launcher.EnvironmentContext("dxvk", "nvidia", "MANGOHUD=1",
                                         allow_custom=True), None),
        )
        window.validate_environment_rows.assert_called_once_with()
        window._load_renderer_compatibility.assert_called_once_with()

    def test_the_editor_is_left_alone_while_a_game_is_being_loaded(self):
        window = self.make_window()
        window._loading_game = True

        launcher.Launcher._refresh_environment_panel(window)

        self.assertIsNone(window.env_panel.loaded)

    def test_a_variable_the_advice_adds_goes_into_the_per_game_table(self):
        panel = FakeEnvPanel()
        window = SimpleNamespace(env_panel=panel)

        launcher.Launcher._set_env(window, "DXVK_HDR", "1")

        self.assertEqual(panel.assignments, {"DXVK_HDR": "1"})

    def test_syntax_problems_come_straight_from_the_editor(self):
        issue = EnvIssue("conflict", "syntax",
                         EnvEntry("BROKEN", "", "game", 0), "no value")
        window = SimpleNamespace(env_panel=FakeEnvPanel([], [issue]))

        self.assertEqual(
            launcher.Launcher._game_environment_syntax_issues(window), [issue]
        )


class ForceStopDialogTests(LauncherWidgetTest):
    def make_window(self):
        del FakeRunner.instances[:]
        window = QWidget()
        self.window = window
        window._force_stop_process = None
        window.refresh_force_stop_button = Mock()
        window._read_force_stop_output = Mock()
        window._force_stop_finished = Mock()
        return window

    def test_cancelling_the_confirmation_stops_nothing(self):
        window = self.make_window()
        script = self.dir / "winsteam-stop.sh"
        script.write_text("#!/bin/sh\n")

        with (
            patch.object(launcher, "winsteam_session_running",
                         return_value=True),
            patch.object(launcher, "STOP_SCRIPT", script),
            patch.object(launcher, "Runner", FakeRunner),
            patch.object(launcher.QMessageBox, "exec", lambda self: 0),
        ):
            launcher.Launcher.force_stop_steam(window)

        self.assertEqual(FakeRunner.instances, [])
        self.assertIsNone(window._force_stop_process)

    def test_a_missing_stop_script_is_reported_instead_of_run(self):
        window = self.make_window()

        with (
            patch.object(launcher, "winsteam_session_running",
                         return_value=True),
            patch.object(launcher, "STOP_SCRIPT", self.dir / "gone.sh"),
            patch.object(launcher, "Runner", FakeRunner),
            patch.object(launcher.QMessageBox, "exec", lambda self: 0),
            patch.object(launcher.QMessageBox, "clickedButton",
                         lambda self: next(
                             button for button in self.buttons()
                             if button.text() == "Force Kill Steam")),
            patch.object(launcher.QMessageBox, "warning") as warning,
        ):
            launcher.Launcher.force_stop_steam(window)

        self.assertEqual(FakeRunner.instances, [])
        self.assertIn("gone.sh", warning.call_args.args[2])

    def test_confirming_runs_the_stop_script_and_updates_the_button(self):
        window = self.make_window()
        script = self.dir / "winsteam-stop.sh"
        script.write_text("#!/bin/sh\n")

        with (
            patch.object(launcher, "winsteam_session_running",
                         return_value=True),
            patch.object(launcher, "STOP_SCRIPT", script),
            patch.object(launcher, "Runner", FakeRunner),
            patch.object(launcher.QMessageBox, "exec", lambda self: 0),
            patch.object(launcher.QMessageBox, "clickedButton",
                         lambda self: next(
                             button for button in self.buttons()
                             if button.text() == "Force Kill Steam")),
        ):
            launcher.Launcher.force_stop_steam(window)

        self.assertEqual(window._force_stop_process.started,
                         ("/bin/sh", [str(script), "--force"]))
        window.refresh_force_stop_button.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()


class OpenGameFolderTests(LauncherWidgetTest):
    """The button hands the installed tree to the desktop's file manager."""

    def window(self, appid="7", games=None):
        return SimpleNamespace(
            current=appid,
            games=games if games is not None else {"7": ("Game", "Game")},
            _not_installed=False,
        )

    def test_the_tree_winsteam_uses_is_the_one_that_opens(self):
        """A game in two libraries opens the copy the launcher writes its per-game files into."""
        with (
            patch.object(launcher, "game_install_root",
                         return_value="/games/Game") as root,
            patch.object(launcher, "open_directory",
                         return_value=(True, "")) as opened,
            patch.object(launcher.QMessageBox, "warning") as warned,
        ):
            launcher.Launcher.open_game_folder(self.window())

        root.assert_called_once_with("Game")
        opened.assert_called_once_with("/games/Game")
        warned.assert_not_called()

    def test_a_failure_is_shown_rather_than_swallowed(self):
        with (
            patch.object(launcher, "game_install_root", return_value=None),
            patch.object(launcher, "open_directory",
                         return_value=(False, "no file manager")),
            patch.object(launcher.QMessageBox, "warning") as warned,
        ):
            launcher.Launcher.open_game_folder(self.window())

        self.assertIn("no file manager", warned.call_args.args[2])

    def test_a_game_with_no_recorded_install_folder_still_answers(self):
        with (
            patch.object(launcher, "game_install_root",
                         return_value=None) as root,
            patch.object(launcher, "open_directory",
                         return_value=(False, "unknown")),
            patch.object(launcher.QMessageBox, "warning") as warned,
        ):
            launcher.Launcher.open_game_folder(self.window(games={}))

        root.assert_called_once_with("")
        warned.assert_called_once()

    def test_with_no_game_selected_nothing_is_opened(self):
        with (
            patch.object(launcher, "game_install_root",
                         return_value="/games") as root,
            patch.object(launcher, "open_directory",
                         return_value=(True, "")) as opened,
            patch.object(launcher.QMessageBox, "warning") as warned,
        ):
            launcher.Launcher.open_game_folder(self.window(appid=None))

        root.assert_not_called()
        opened.assert_not_called()
        warned.assert_not_called()


class InstallStateButtonTests(LauncherWidgetTest):
    """A game not installed hides both buttons; one needing an update keeps them and says why."""

    def probe(self, state):
        window = bind(launcher_stand_in(
            launch_btn=QPushButton(),
            folder_btn=QPushButton(),
            warn=QLabel(),
            warn_box=QWidget(),
            warn_icon=QLabel(),
            outputs=[],
            hdr_backend="kde",
            game_metadata={},
        ), "_warning_messages", "_style_warning_box", "_show_warnings")
        with (
            patch.object(launcher, "install_verdict", return_value=(state, "")),
            patch.object(launcher, "set_tone"),
            patch.object(launcher, "set_themed_pixmap"),
        ):
            launcher.Launcher.check_warnings(window, "7", "Game", [])
        return window

    def test_an_installed_game_offers_both_buttons(self):
        window = self.probe("ready")

        self.assertFalse(window.launch_btn.isHidden())
        self.assertTrue(window.launch_btn.isEnabled())
        self.assertFalse(window.folder_btn.isHidden())
        self.assertEqual(window.warn.text(), "")

    def test_a_game_that_is_not_installed_offers_neither(self):
        window = self.probe("missing")

        self.assertTrue(window.launch_btn.isHidden())
        self.assertTrue(window.folder_btn.isHidden())

    def test_removing_the_buttons_does_not_remove_the_reason(self):
        """A button that vanishes with no explanation is its own puzzle."""
        window = self.probe("missing")

        self.assertIn("not installed", window.warn.text())
        self.assertIn("settings are kept", window.warn.text())

    def test_a_game_that_needs_updating_keeps_its_folder_button(self):
        """The tree is there, and going into it is how you check on it."""
        window = self.probe("needs-update")

        self.assertFalse(window.folder_btn.isHidden())
        self.assertFalse(window.launch_btn.isHidden())
        self.assertFalse(window.launch_btn.isEnabled())
        self.assertIn("Windows Steam", window.launch_btn.toolTip())

    def test_launching_an_uninstalled_game_is_refused_not_just_hidden(self):
        window = SimpleNamespace(current="7", _not_installed=True)

        with patch.object(launcher.QMessageBox, "warning") as warned:
            launcher.Launcher.launch(window)

        self.assertIn("nothing to", warned.call_args.args[2])

    def test_opening_the_folder_of_an_uninstalled_game_is_refused_too(self):
        window = SimpleNamespace(current="7", _not_installed=True, games={})

        with (
            patch.object(launcher, "open_directory") as opened,
            patch.object(launcher.QMessageBox, "warning") as warned,
        ):
            launcher.Launcher.open_game_folder(window)

        opened.assert_not_called()
        self.assertIn("no folder here", warned.call_args.args[2])

class LauncherConstructionTests(LauncherWidgetTest):
    """One real construction, so the builders and the stand-ins used elsewhere cannot drift."""

    SESSION_VARIABLES = ("WAYLAND_DISPLAY", "DISPLAY", "XDG_SESSION_TYPE",
                         "XDG_CURRENT_DESKTOP", "GAMESCOPE_WAYLAND_DISPLAY")

    def construct(self, unreadable=False, installed=None, session=None):
        conf = self.dir / "games.conf"
        if unreadable:
            conf.mkdir()
        else:
            conf.write_text("[220]\nNAME=Half-Life 2\n")
        # A Wayland desktop unless a test names another session, whatever runs the tests.
        environment = {key: value for key, value in os.environ.items()
                       if key not in self.SESSION_VARIABLES}
        environment.update({"WAYLAND_DISPLAY": "wayland-0", "XDG_SESSION_TYPE": "wayland"}
                           if session is None else session)
        with (
            patch.dict(os.environ, environment, clear=True),
            patch.object(launcher, "_games_conf", lambda: conf),
            patch.object(games_module, "steam_game_metadata",
                         return_value={}),
            patch.object(games_module, "steam_last_played", return_value={}),
            patch.object(games_module, "installed_games",
                         return_value=dict(installed or {})),
            patch.object(launcher.display, "outputs", return_value=[]),
            patch.object(launcher.display, "backend", return_value="none"),
            # Keeps the worker's compositor query out of the build so it starts no kscreen-doctor.
            patch.object(launcher.Launcher, "_start_output_load",
                         lambda self: None),
            patch.object(launcher.gpumod, "gpus", return_value=[]),
            patch.object(launcher.gpumod, "display_gpu", return_value=None),
            patch.object(launcher, "winsteam_session_running",
                         return_value=False),
            patch.object(launcher.QTimer, "singleShot"),
        ):
            window = launcher.Launcher()
        self.addCleanup(window.deleteLater)
        window._session_timer.stop()
        return window

    def test_a_games_file_that_cannot_be_read_is_said_when_the_window_opens(self):
        window = self.construct(unreadable=True)

        text = window.toast.label.text()
        self.assertIn("Could not read", text)
        self.assertIn(str(self.dir / "games.conf"), text)
        self.assertIn("directory", text.lower())

    def test_play_while_the_outputs_are_still_loading_asks_nothing_of_them(self):
        """Until the compositor answers, Play does not call a saved HDR output missing."""
        window = self.construct()
        window._check_hdr_outputs(["DP-1"])

        with (
            patch.object(launcher.display, "nvidia_needs_hdr_layer",
                         return_value=False),
            patch.object(launcher, "confirm_hdr_outputs",
                         return_value=False) as confirm,
            patch.object(launcher.QMessageBox, "information"),
        ):
            result = launcher.Launcher.confirm_hdr_launch(window)

        self.assertTrue(result)
        confirm.assert_not_called()

    def test_the_warnings_are_written_before_the_outputs_arrive(self):
        # A game selected first writes its warnings with no outputs yet.
        window = self.construct()
        window._needs_update = window._not_installed = False

        launcher.Launcher._show_warnings(window, ["DP-1"])

        self.assertIn("DP-1", window.warn.text())

    def test_on_a_wayland_desktop_nothing_is_said_about_the_session(self):
        window = self.construct()
        window._needs_update = window._not_installed = False

        launcher.Launcher._show_warnings(window, [])

        self.assertEqual(getattr(window, "session_note", None), "")
        self.assertEqual(window.warn.text(), "")
        self.assertTrue(window.warn_box.isHidden())

    def test_a_session_that_is_not_a_wayland_desktop_is_said_in_the_warning_line(self):
        sessions = (
            ({"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0"},
             "This is an X11 session. WinSteam is made for a Wayland session: with native "
             "Wayland on (Settings, Display backend) the client and games do not appear here, "
             "and with it off X11 is not tested."),
            ({"XDG_CURRENT_DESKTOP": "gamescope", "WAYLAND_DISPLAY": "gamescope-0"},
             "This is a gamescope session (Game Mode). WinSteam is made for the desktop "
             "session and is not tested here: switch to the desktop to play through it."),
        )
        for session, said in sessions:
            with self.subTest(session=session):
                window = self.construct(session=session)
                window._needs_update = window._not_installed = False

                launcher.Launcher._show_warnings(window, [])

                self.assertEqual(window.warn.text(), said)
                self.assertFalse(window.warn_box.isHidden())
                self.assertTrue(window.launch_btn.isEnabled())
                self.assertFalse(window.launch_btn.isHidden())

    def test_a_readable_games_file_opens_without_a_message(self):
        window = self.construct()

        self.assertNotIn("Could not read", window.toast.label.text())

    def test_the_sort_menu_offers_each_order_and_choosing_one_sorts_by_it(self):
        window = self.construct()
        actions = window.sort_menu.actions()

        self.assertEqual([action.text() for action in actions],
                         list(games_module.SORT_LABELS.values()))
        self.assertTrue(all(action.isCheckable() for action in actions))
        actions[1].trigger()
        self.assertEqual(window._sort_mode, list(games_module.SORT_LABELS)[1])
        self.assertEqual([action.isChecked() for action in actions],
                         [False, True, False])

    def test_recently_played_chosen_in_the_menu_lists_the_newest_first(self):
        window = self.construct()

        window.sort_menu.actions()[2].trigger()

        self.assertEqual(window._sort_mode, "recently-played")
        self.assertTrue(window._sort_descending)
        self.assertIn("descending", window.sort_direction_btn.toolTip())

    def test_the_filter_field_says_what_it_filters(self):
        window = self.construct()

        self.assertEqual(window.filter.placeholderText(), "Filter games...")

    def test_every_name_the_stand_in_factory_seeds_is_on_a_real_window(self):
        window = self.construct()

        for name in vars(launcher_stand_in()):
            with self.subTest(name=name):
                self.assertTrue(hasattr(window, name))

    def test_the_state_set_by_later_steps_is_declared_on_construction(self):
        window = self.construct()

        self.assertEqual(
            (window._client_runner, window._proc_game, window._offered_why,
             window._stopped_for_close, window._close_when_stopped),
            (None, "", "", False, False),
        )

    def test_a_launch_from_an_earlier_window_is_followed_from_its_end(self):
        """A stand-in winsteam-game.sh writes the launch log and is named in session-owner."""
        import signal
        import subprocess
        import time
        state, logs = self.dir / "state", self.dir / "state" / "logs"
        logs.mkdir(parents=True)
        log = logs / launcher.GAME_RUN_LOG
        gate = self.dir / "gate"
        script = self.dir / "winsteam-game.sh"
        script.write_text(f'echo earlier\nwhile [ ! -e "{gate}" ]; do sleep 0.02; done\n'
                          "echo later\n")
        with open(log, "wb") as sink:
            proc = subprocess.Popen(["sh", str(script), "220"], stdout=sink,
                                    stdin=subprocess.DEVNULL,
                                    start_new_session=True)
        self.addCleanup(lambda: (proc.poll() is None
                                 and os.killpg(proc.pid, signal.SIGKILL),
                                 proc.wait()))
        (state / "session-owner").write_text(str(proc.pid))
        while b"earlier" not in log.read_bytes():
            time.sleep(0.02)
        with (patch.object(launcher.env, "state", state),
              patch.object(launcher.env, "log_dir", logs)):
            window = self.construct()
        self.addCleanup(lambda: window.proc and window.proc.stop())

        self.assertTrue(window.proc.outliving)
        self.assertEqual(window.out.toPlainText().splitlines(), [
            "[a launch started from an earlier window is running; "
            "what it prints from now on]"])
        gate.touch()
        proc.wait(timeout=10)
        deadline = time.monotonic() + 10
        while "[the launch ended]" not in window.out.toPlainText():
            self.assertLess(time.monotonic(), deadline)
            window.proc._follow()
            time.sleep(0.02)

        self.assertEqual(window.out.toPlainText().splitlines()[1:],
                         ["later", "[the launch ended]"])

    TWO_GAMES = {"220": ("Half-Life 2", "Half-Life 2"),
                 "400": ("Portal", "Portal")}
    FOLLOWING = ("[a launch started from an earlier window is running; "
                 "what it prints from now on]")

    def window_during_a_session(self, session_game, launch=True):
        """A window opened during a session, with or without a stand-in launch to follow."""
        import signal
        import subprocess
        import time
        state, logs = self.dir / "state", self.dir / "state" / "logs"
        logs.mkdir(parents=True)
        (state / "session-appid").write_text(session_game + "\n")
        owner = os.getpid()
        if launch:
            log = logs / launcher.GAME_RUN_LOG
            script = self.dir / "winsteam-game.sh"
            script.write_text("echo earlier\nsleep 60\n")
            with open(log, "wb") as sink:
                proc = subprocess.Popen(
                    ["sh", str(script), session_game], stdout=sink,
                    stdin=subprocess.DEVNULL, start_new_session=True)
            self.addCleanup(lambda: (os.killpg(proc.pid, signal.SIGKILL),
                                     proc.wait()))
            while b"earlier" not in log.read_bytes():
                time.sleep(0.02)
            owner = proc.pid
        (state / "session-owner").write_text(str(owner))
        with (patch.object(launcher.env, "state", state),
              patch.object(launcher.env, "log_dir", logs)):
            window = self.construct(installed=self.TWO_GAMES)
        self.addCleanup(lambda: window.proc and window.proc.stop())
        return window

    def opened(self, window):
        item = window.list.currentItem()
        return (window.current,
                item and item.data(launcher.Qt.ItemDataRole.UserRole),
                window.right_stack.currentIndex())

    def test_a_followed_launch_opens_its_game_so_the_run_log_is_in_view(self):
        window = self.window_during_a_session("400")

        self.assertEqual(self.opened(window), ("400", "400", 1))
        self.assertEqual(window.title.text(), "Portal")
        self.assertEqual(window.out.toPlainText().splitlines(),
                         [self.FOLLOWING])

    def test_a_followed_launch_of_a_game_the_list_lacks_opens_none(self):
        window = self.window_during_a_session("999")

        self.assertEqual(self.opened(window), (None, None, 0))
        self.assertEqual(window.out.toPlainText().splitlines(),
                         [self.FOLLOWING])

    def test_a_session_with_no_launch_to_follow_opens_no_game(self):
        window = self.window_during_a_session("400", launch=False)

        self.assertIsNone(window.proc)
        self.assertEqual(self.opened(window), (None, None, 0))

    def test_with_no_earlier_launch_the_run_log_is_empty(self):
        state = self.dir / "state"
        (state / "logs").mkdir(parents=True)
        (state / "session-owner").write_text(str(os.getpid()))
        with (patch.object(launcher.env, "state", state),
              patch.object(launcher.env, "log_dir", state / "logs")):
            window = self.construct()

        self.assertIsNone(window.proc)
        self.assertEqual(window.out.toPlainText(), "")

    def test_the_window_builds_and_carries_the_widgets_methods_reach_for(self):
        window = self.construct()

        for name in ("env_panel", "compatibility", "renderer_warnings",
                     "toast", "list", "filter", "gpu", "renderer", "hdr",
                     "out", "launch_btn", "client_btn", "force_stop_btn"):
            with self.subTest(widget=name):
                self.assertIsNotNone(getattr(window, name))
        self.assertEqual(window.conf.get("220"), {"NAME": "Half-Life 2"})

        # The HDR list tells the window when a row is ticked, and the warning is rewritten.
        launcher.Launcher._apply_outputs(window, ([
            launcher.display.Output(name="DP-1", connected=True,
                                    hdr_capable=True, source="kde"),
            launcher.display.Output(name="HDMI-A-2", connected=True,
                                    hdr_capable=True, source="drm"),
        ], "kde"))
        window.current = "220"
        window._needs_update = window._not_installed = False
        rows = {window.hdr.item(i).data(Qt.ItemDataRole.UserRole):
                window.hdr.item(i) for i in range(window.hdr.count())}

        rows["HDMI-A-2"].setCheckState(Qt.CheckState.Checked)

        self.assertIn("HDMI-A-2 is connected, but the desktop does not use it",
                      window.warn.text())

