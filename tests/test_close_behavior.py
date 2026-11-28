import importlib.util
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from winsteam.ui.icons import system_icon
from winsteam.ui.widgets import choose_close_action, confirm_hdr_outputs


import winsteam_launcher as launcher
from tests.test_launcher_widgets import bind, launcher_stand_in


def stand_in(**attrs):
    """A window with the state Launcher.__init__ declares and the two
    methods closeEvent asks about a launch still coming up."""
    return bind(launcher_stand_in(**attrs),
                "_launch_coming_up", "_coming_up_name")


class FakeCloseEvent:
    def __init__(self):
        self.accepted = False

    def accept(self):
        self.accepted = True

    def ignore(self):
        self.accepted = False


class FakeButton:
    def setEnabled(self, enabled):
        self.enabled = enabled

    def setText(self, text):
        self.text = text

    def setToolTip(self, tooltip):
        self.tooltip = tooltip


class CloseBehaviorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def choose_dialog_button(self, label):
        def click_button():
            dialog = QApplication.activeModalWidget()
            button = next(b for b in dialog.buttons() if b.text() == label)
            button.click()

        QTimer.singleShot(0, click_button)
        return choose_close_action(None)

    def answer_hdr_question(self, label, seen):
        def click_button():
            dialog = QApplication.activeModalWidget()
            seen.append((dialog.windowTitle(), dialog.text(),
                         [b.text() for b in dialog.buttons()],
                         dialog.defaultButton().text(),
                         dialog.escapeButton().text()))
            next(b for b in dialog.buttons() if b.text() == label).click()

        QTimer.singleShot(0, click_button)
        return confirm_hdr_outputs(None, ["first problem", "second problem"])

    def test_the_hdr_question_launches_only_on_launch_anyway(self):
        seen = []

        self.assertTrue(self.answer_hdr_question("Launch Anyway", seen))
        self.assertFalse(self.answer_hdr_question("Cancel", seen))

        title, text, buttons, default, escape = seen[0]
        self.assertEqual(title, "HDR will not be switched on")
        self.assertEqual(text, "first problem\n\nsecond problem")
        self.assertEqual(sorted(buttons), ["Cancel", "Launch Anyway"])
        # Pressing Return or Escape on it starts nothing.
        self.assertEqual((default, escape), ("Cancel", "Cancel"))

    def close(self, window, session, action="close"):
        event = FakeCloseEvent()
        with (
            patch.object(launcher, "winsteam_session_running",
                         return_value=session),
            patch.object(launcher, "choose_close_action",
                         return_value=action) as asked,
        ):
            launcher.Launcher.closeEvent(window, event)
        return event, asked

    def test_a_stand_in_without_the_declared_state_is_refused(self):
        # closeEvent reads the attributes Launcher.__init__ declares as
        # they are: a stand-in that lacks one fails loudly instead of
        # reading a default and closing.
        with self.assertRaises(AttributeError):
            self.close(SimpleNamespace(), session=False)

    def test_nothing_running_closes_without_a_question(self):
        for window in (stand_in(),
                       stand_in(proc=SimpleNamespace(outliving=False)),
                       stand_in(_client_runner=SimpleNamespace(outliving=False))):
            with self.subTest(window=window):
                event, asked = self.close(window, session=False)

                self.assertTrue(event.accepted)
                asked.assert_not_called()

    def test_a_launch_still_coming_up_is_asked_about_too(self):
        """Before the client is there, no process of the prefix exists. The
        launch outlives the window, so closing without a word would leave
        it bringing the client up with nobody watching."""
        for window in (
                stand_in(proc=SimpleNamespace(outliving=True)),
                stand_in(
                    proc=None,
                    _client_runner=SimpleNamespace(outliving=True))):
            with self.subTest(window=window):
                event, asked = self.close(window, session=False,
                                          action="cancel")

                asked.assert_called_once()
                self.assertFalse(event.accepted)

    def asked_with(self, window, session):
        event, asked = self.close(window, session=session, action="cancel")
        asked.assert_called_once()
        self.assertFalse(event.accepted)
        return asked.call_args

    def test_a_launch_coming_up_is_asked_about_by_its_game(self):
        # No prefix process yet, so the question says what is coming.
        window = stand_in(proc=SimpleNamespace(outliving=True),
                          _proc_game="Terraria",
                          _client_runner=SimpleNamespace(outliving=True))

        call = self.asked_with(window, session=False)

        self.assertEqual(call.args, (window,))
        self.assertEqual(call.kwargs, {"starting": "Terraria"})

    def test_the_client_coming_up_on_its_own_is_asked_about_as_such(self):
        for proc in (None, SimpleNamespace(outliving=False)):
            with self.subTest(proc=proc):
                window = stand_in(
                    proc=proc, _proc_game="Terraria",
                    _client_runner=SimpleNamespace(outliving=True))

                call = self.asked_with(window, session=False)

                self.assertEqual(call.kwargs, {"starting": ""})

    def test_a_game_launch_with_no_name_kept_is_still_a_game(self):
        window = stand_in(proc=SimpleNamespace(outliving=True))

        self.assertEqual(self.asked_with(window, False).kwargs,
                         {"starting": "a game"})

    def test_a_running_session_is_asked_about_as_running(self):
        window = stand_in(proc=SimpleNamespace(outliving=True),
                          _proc_game="Terraria")

        call = self.asked_with(window, session=True)

        self.assertEqual((call.args, call.kwargs), ((window,), {}))

    def answer_close_question(self, label, starting, seen):
        def click_button():
            dialog = QApplication.activeModalWidget()
            seen.append((dialog.windowTitle(), dialog.text(),
                         sorted(b.text() for b in dialog.buttons()),
                         dialog.defaultButton().text(),
                         dialog.escapeButton().text()))
            next(b for b in dialog.buttons() if b.text() == label).click()

        QTimer.singleShot(0, click_button)
        return choose_close_action(None, starting=starting)

    def test_a_game_still_starting_is_asked_in_its_own_words(self):
        seen = []

        self.assertEqual(self.answer_close_question(
            "Close WinSteam Anyway", "Terraria", seen), "close")
        self.assertEqual(self.answer_close_question(
            "Cancel", "Terraria", seen), "cancel")

        self.assertEqual(seen[0], (
            "A game is still starting",
            "WinSteam is still starting Windows Steam for Terraria. The "
            "launch goes on without this window. Close WinSteam anyway?",
            ["Cancel", "Close WinSteam Anyway"], "Cancel", "Cancel"))

    def test_the_client_still_starting_is_asked_in_its_own_words(self):
        seen = []

        self.assertEqual(self.answer_close_question(
            "Close WinSteam Anyway", "", seen), "close")

        self.assertEqual(seen[0], (
            "Windows Steam is still starting",
            "WinSteam is still starting Windows Steam. The start goes on "
            "without this window. Close WinSteam anyway?",
            ["Cancel", "Close WinSteam Anyway"], "Cancel", "Cancel"))

    def test_a_question_closed_without_a_button_never_reads_as_force(self):
        # Without a Force Kill button, "no button clicked" (None) must not
        # be taken for it.
        for starting in ("Terraria", ""):
            with self.subTest(starting=starting):
                def close_it():
                    QApplication.activeModalWidget().reject()

                QTimer.singleShot(0, close_it)
                self.assertEqual(choose_close_action(None, starting=starting),
                                 "cancel")

    def test_running_steam_is_still_asked_as_before(self):
        seen = []

        self.assertEqual(self.answer_close_question(
            "Force Kill Steam", None, seen), "force")

        self.assertEqual(seen[0][:3], (
            "Windows Steam is still running",
            "Windows Steam is still running under Proton. Close WinSteam "
            "anyway?",
            ["Cancel", "Close WinSteam Anyway", "Force Kill Steam"]))

    def test_closing_anyway_ends_nothing(self):
        proc = Mock(outliving=True)
        client = Mock(outliving=True)
        stop_backend = Mock()
        window = stand_in(proc=proc, _client_runner=client,
                          _stop_then_close=stop_backend)

        event, _asked = self.close(window, session=True, action="close")

        self.assertTrue(event.accepted)
        stop_backend.assert_not_called()
        proc.stop.assert_not_called()
        client.stop.assert_not_called()

    def test_close_dialog_offers_all_three_actions(self):
        self.assertEqual(
            self.choose_dialog_button("Close WinSteam Anyway"), "close"
        )
        self.assertEqual(self.choose_dialog_button("Force Kill Steam"), "force")
        self.assertEqual(self.choose_dialog_button("Cancel"), "cancel")

    @patch.object(launcher, "winsteam_session_running", return_value=True)
    @patch.object(launcher, "choose_close_action", return_value="cancel")
    def test_cancel_keeps_launcher_open(self, _confirm, _running):
        event = FakeCloseEvent()

        launcher.Launcher.closeEvent(stand_in(), event)

        self.assertFalse(event.accepted)

    @patch.object(launcher, "winsteam_session_running", return_value=True)
    def test_force_button_is_enabled_for_running_prefix(self, _running):
        button = FakeButton()
        window = SimpleNamespace(
            _force_stop_process=None,
            force_stop_btn=button,
        )

        launcher.Launcher.refresh_force_stop_button(window)

        self.assertTrue(button.enabled)
        self.assertEqual(button.text.strip(), "Force Kill Steam")
        self.assertIn("every process", button.tooltip)

    @patch.object(launcher, "winsteam_session_running", return_value=False)
    def test_force_button_is_disabled_without_running_prefix(self, _running):
        button = FakeButton()
        window = SimpleNamespace(
            _force_stop_process=None,
            force_stop_btn=button,
        )

        launcher.Launcher.refresh_force_stop_button(window)

        self.assertFalse(button.enabled)
        self.assertIn("No running", button.tooltip)

    def test_force_button_uses_installed_system_icon(self):
        self.assertFalse(system_icon("process-stop").isNull())

    def test_stop_status_detects_prefix_processes(self):
        with tempfile.TemporaryDirectory() as directory:
            prefix_root = Path(directory) / "prefix-9999998"
            process_env = os.environ | {
                "WINEPREFIX": str(prefix_root / "pfx"),
            }
            process = subprocess.Popen(["/usr/bin/sleep", "10"], env=process_env)
            try:
                status_env = os.environ | {
                    "WINSTEAM_PREFIX_ROOT": str(prefix_root),
                }
                result = subprocess.run(
                    ["/bin/sh", str(launcher.STOP_SCRIPT), "--status"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    env=status_env,
                )
            finally:
                process.terminate()
                process.wait(timeout=5)

        self.assertEqual(result.returncode, 0)
        self.assertIn(str(process.pid), result.stdout.split("prefix :", 1)[1])



class CloseForceKillTests(unittest.TestCase):
    """Force Kill Steam in the close question runs the stop in the
    background, as the button does, and closes the window when the stop has
    ended. It ran it in the window's own thread: the window answered
    nothing while the stop took its time, and said nothing either."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.stop = self.dir / "winsteam-stop.sh"
        self.stop.write_text("exit 0\n")
        for name, value in (("STOP_SCRIPT", self.stop),
                            ("winsteam_session_running", Mock(return_value=True))):
            patcher = patch.object(launcher, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.asked = []

    def window(self, **extra):
        window = launcher_stand_in(
            toast=Mock(), close=Mock(), refresh_force_stop_button=Mock(),
            **extra)
        for name in ("closeEvent", "_stop_then_close", "_close_stop_finished",
                     "_could_not_stop_for_close"):
            setattr(window, name,
                    getattr(launcher.Launcher, name).__get__(window))
        return window

    def close(self, window, action="force"):
        event = FakeCloseEvent()
        with patch.object(launcher, "choose_close_action",
                          side_effect=lambda _w: self.asked.append(1) or action):
            window.closeEvent(event)
        return event

    def test_the_window_answers_while_the_stop_runs_and_closes_after_it(self):
        # A real stop that takes a second: the old code sat in it.
        self.stop.write_text("sleep 1\nexit 0\n")
        warning = patch.object(launcher.QMessageBox, "warning")
        warning.start()
        self.addCleanup(warning.stop)
        window = self.window()
        window.close.side_effect = lambda: self.close(window, action="cancel")

        real_runner = launcher.Runner
        started = time.monotonic()
        with patch.object(launcher, "Runner",
                          lambda _parent, **kw: real_runner(None, **kw)):
            event = self.close(window)
        took = time.monotonic() - started

        self.assertLess(took, 0.5)
        self.assertFalse(event.accepted)
        runner = window._force_stop_process
        # Stopped at the end with nobody listening: a failed assertion must
        # not leave it to report into a later test.
        self.addCleanup(lambda: (setattr(runner, "on_finished", None),
                                 runner.stop()))
        self.assertIsNotNone(runner.proc)
        window.refresh_force_stop_button.assert_called()
        self.assertIn("Force stopping Steam", window.toast.show_message.call_args.args[0])
        # Closing again meanwhile asks nothing and waits for the stop.
        self.assertFalse(self.close(window).accepted)
        self.assertEqual(len(self.asked), 1)
        deadline = time.monotonic() + 15
        while not window.close.called:
            self.assertLess(time.monotonic(), deadline)
            self.app.processEvents()
            time.sleep(0.02)
        # The window's own close() then goes through without a question.
        self.assertTrue(window._stopped_for_close)
        self.assertEqual(len(self.asked), 1)
        self.assertIsNone(window._force_stop_process)

    def test_the_stop_is_the_force_stop_in_the_background(self):
        started = []
        with patch.object(launcher, "Runner") as runner_class:
            runner_class.return_value.start.side_effect = (
                lambda *a, **k: started.append(a) or True)
            window = self.window()
            self.close(window)

        self.assertEqual(started, [("/bin/sh", [str(self.stop), "--force"])])
        self.assertEqual(runner_class.call_args.kwargs["on_finished"],
                         window._close_stop_finished)

    def test_a_stop_that_fails_keeps_the_window_open_and_says_why(self):
        window = self.window()
        with patch.object(launcher, "Runner"):
            self.close(window)
        with patch.object(launcher.QMessageBox, "warning") as warning:
            window._close_stop_finished(False, 1, 2.0, "x" * 2000 + "still up\n")

        window.close.assert_not_called()
        self.assertIsNone(window._force_stop_process)
        text = warning.call_args.args[2]
        self.assertTrue(text.startswith("Windows Steam could not be stopped, "
                                        "so WinSteam will remain open."))
        self.assertTrue(text.endswith("still up"))
        self.assertLess(len(text), 1600)
        # The next close asks again.
        self.assertFalse(self.close(window, action="cancel").accepted)
        self.assertEqual(len(self.asked), 2)

    def test_a_silent_failure_still_says_something(self):
        window = self.window()
        with patch.object(launcher.QMessageBox, "warning") as warning:
            window._close_stop_finished(False, 1, 2.0, "")
        self.assertIn("The force-stop command failed.", warning.call_args.args[2])

    def test_a_missing_stop_command_is_said_and_nothing_runs(self):
        self.stop.unlink()
        window = self.window()
        with (patch.object(launcher, "Runner") as runner_class,
              patch.object(launcher.QMessageBox, "warning") as warning):
            event = self.close(window)

        self.assertFalse(event.accepted)
        runner_class.assert_not_called()
        self.assertIn("The stop command is missing", warning.call_args.args[2])
        self.assertFalse(getattr(window, "_close_when_stopped", False))

    def test_a_stop_from_the_button_already_running_is_waited_for(self):
        button_stop = SimpleNamespace(on_finished=Mock())
        window = self.window()
        window._force_stop_process = button_stop
        with patch.object(launcher, "Runner") as runner_class:
            self.close(window)

        runner_class.assert_not_called()
        self.assertEqual(button_stop.on_finished, window._close_stop_finished)


if __name__ == "__main__":
    unittest.main()
