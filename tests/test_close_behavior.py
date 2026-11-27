import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from winsteam.ui.icons import system_icon
from winsteam.ui import choose_close_action, confirm_hdr_outputs


import winsteam_launcher as launcher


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

    def test_nothing_running_closes_without_a_question(self):
        for window in (SimpleNamespace(),
                       SimpleNamespace(proc=None, _client_runner=None),
                       SimpleNamespace(proc=SimpleNamespace(outliving=False))):
            with self.subTest(window=window):
                event, asked = self.close(window, session=False)

                self.assertTrue(event.accepted)
                asked.assert_not_called()

    def test_a_launch_still_coming_up_is_asked_about_too(self):
        """Before the client is there, no process of the prefix exists. The
        launch outlives the window, so closing without a word would leave
        it bringing the client up with nobody watching."""
        for window in (
                SimpleNamespace(proc=SimpleNamespace(outliving=True)),
                SimpleNamespace(
                    proc=None,
                    _client_runner=SimpleNamespace(outliving=True))):
            with self.subTest(window=window):
                event, asked = self.close(window, session=False,
                                          action="cancel")

                asked.assert_called_once()
                self.assertFalse(event.accepted)

    def test_a_stand_in_runner_is_not_taken_for_a_running_launch(self):
        event, asked = self.close(SimpleNamespace(proc=Mock()), session=False)

        self.assertTrue(event.accepted)
        asked.assert_not_called()

    def test_closing_anyway_ends_nothing(self):
        proc = Mock(outliving=True)
        client = Mock(outliving=True)
        stop_backend = Mock()
        window = SimpleNamespace(proc=proc, _client_runner=client,
                                 _force_stop_steam=stop_backend)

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
    @patch.object(launcher, "choose_close_action", return_value="force")
    def test_force_close_uses_stop_backend(self, _confirm, _running):
        event = FakeCloseEvent()
        stop_backend = Mock(return_value=(True, ""))
        window = SimpleNamespace(_force_stop_steam=stop_backend)

        launcher.Launcher.closeEvent(window, event)

        self.assertTrue(event.accepted)
        stop_backend.assert_called_once_with()

    @patch.object(launcher, "winsteam_session_running", return_value=True)
    @patch.object(launcher, "choose_close_action", return_value="cancel")
    def test_cancel_keeps_launcher_open(self, _confirm, _running):
        event = FakeCloseEvent()

        launcher.Launcher.closeEvent(SimpleNamespace(), event)

        self.assertFalse(event.accepted)

    def test_force_stop_calls_existing_backend(self):
        with tempfile.TemporaryDirectory() as directory:
            stop_script = Path(directory) / "winsteam-stop.sh"
            stop_script.touch()
            completed = SimpleNamespace(returncode=0, stdout="", stderr="")
            with (
                patch.object(launcher, "STOP_SCRIPT", stop_script),
                patch.object(launcher.subprocess, "run", return_value=completed) as run,
            ):
                self.assertEqual(launcher.Launcher._force_stop_steam(), (True, ""))

        run.assert_called_once_with(
            ["/bin/sh", str(stop_script), "--force"],
            capture_output=True,
            text=True,
            timeout=60,
        )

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


if __name__ == "__main__":
    unittest.main()
