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

from winsteam_icons import system_icon
from winsteam_ui import confirm_close_with_running_steam


SPEC = importlib.util.spec_from_file_location(
    "winsteam_launcher", Path(__file__).parents[1] / "winsteam-launcher.py"
)
launcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launcher)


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
        return confirm_close_with_running_steam(None)

    def test_close_dialog_offers_all_three_actions(self):
        self.assertEqual(
            self.choose_dialog_button("Close WinSteam Anyway"), "close"
        )
        self.assertEqual(self.choose_dialog_button("Force Kill Steam"), "force")
        self.assertEqual(self.choose_dialog_button("Cancel"), "cancel")

    @patch.object(launcher, "winsteam_session_running", return_value=True)
    @patch.object(launcher, "confirm_close_with_running_steam", return_value="force")
    def test_force_close_uses_stop_backend(self, _confirm, _running):
        event = FakeCloseEvent()
        stop_backend = Mock(return_value=(True, ""))
        window = SimpleNamespace(_force_stop_steam=stop_backend)

        launcher.Launcher.closeEvent(window, event)

        self.assertTrue(event.accepted)
        stop_backend.assert_called_once_with()

    @patch.object(launcher, "winsteam_session_running", return_value=True)
    @patch.object(launcher, "confirm_close_with_running_steam", return_value="cancel")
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
