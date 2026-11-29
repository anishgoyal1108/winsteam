"""Which client dialogs overlay-harness.py answers with a key."""
import importlib.util
import os
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "overlay_harness_dialogs", ROOT / "overlay-harness.py")
harness = importlib.util.module_from_spec(spec)
spec.loader.exec_module(harness)

WAIT = "[2026-01-01 10:00:00] GameAction [AppID 70, ActionID 1] : LaunchApp waiting for user response to {}\n"


class LaunchPickerTests(unittest.TestCase):
    def answer(self, console):
        keys, said = [], []
        with patch.object(harness, "console_launch_line", lambda *_a: ("", "")), \
                patch.object(harness, "console_appended", lambda _size: console), \
                patch.object(harness, "focus_client_dialog", lambda: None), \
                patch.object(harness, "ydotool",
                             lambda *args: (keys.append(args), True)[1]), \
                patch.object(harness, "log", said.append), \
                patch.object(harness.time, "sleep", lambda _s: None):
            result = harness.dismiss_launch_picker("70", 0)
        return result, keys, " ".join(said)

    def test_a_licence_agreement_gets_no_key(self):
        result, keys, said = self.answer(WAIT.format("ShowEula"))

        self.assertFalse(result)
        self.assertEqual(keys, [])
        self.assertEqual(said.count("licence agreement"), 1)

    def test_a_launch_picker_is_answered_with_enter(self):
        _result, keys, said = self.answer(WAIT.format("ShowInterstitials"))

        self.assertEqual(keys, [("key", "28:1", "28:0")] * 3)
        self.assertNotIn("licence", said)

    def test_a_picker_that_follows_an_accepted_agreement_is_answered(self):
        console = WAIT.format("ShowEula") + WAIT.format("ShowInterstitials")

        _result, keys, _said = self.answer(console)

        self.assertEqual(keys, [("key", "28:1", "28:0")] * 3)

    def test_an_agreement_that_follows_a_picker_gets_no_key(self):
        console = WAIT.format("ShowInterstitials") + WAIT.format("ShowEula")

        result, keys, _said = self.answer(console)

        self.assertFalse(result)
        self.assertEqual(keys, [])

    def test_a_dialog_the_log_does_not_name_is_answered_as_before(self):
        _result, keys, _said = self.answer("no wait line at all\n")

        self.assertEqual(len(keys), 3)


if __name__ == "__main__":
    unittest.main()
