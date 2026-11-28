import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from winsteam.settings.ui import GpuAccelerationSection
from winsteam.ui.widgets import choose_gpu_alignment
from winsteam.gpu import Gpu


DEVICES = [
    Gpu(
        card= "card0",
        vendor= "amd",
        pci_id= "1002:1111",
        pci_slot= "0000:01:00.0",
        boot_vga= False,
    ),
    Gpu(
        card= "card1",
        vendor= "nvidia",
        pci_id= "10de:2222",
        pci_slot= "0000:02:00.0",
        boot_vga= True,
    ),
]


class GpuUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_cef_picker_does_not_default_to_the_display_gpu(self):
        section = GpuAccelerationSection(
            DEVICES,
            enabled=True,
            selected="",
            display_card="card1",
        )
        self.assertEqual(section.selector(), "0000:01:00.0")
        self.assertIn("display", section.gpu.itemText(1))

    def test_legacy_cef_selector_matches_visible_gpu(self):
        section = GpuAccelerationSection(
            DEVICES,
            enabled=True,
            selected="card1",
            display_card="card1",
        )
        self.assertEqual(section.selector(), "0000:02:00.0")

    def test_invalid_cef_selector_is_not_shown_as_another_gpu(self):
        section = GpuAccelerationSection(
            DEVICES,
            enabled=True,
            selected="0000:99:00.0",
            display_card="card1",
        )
        self.assertEqual(section.selector(), "")
        self.assertIn("unavailable", section.gpu.currentText())

    def choose_gpu_alignment(self, label, pinned_away=None, seen=None,
                             **kwargs):
        def click_button():
            dialog = QApplication.activeModalWidget()
            if seen is not None:
                seen["buttons"] = [b.text() for b in dialog.buttons()]
                seen["text"] = dialog.informativeText()
                seen["default"] = dialog.defaultButton().text()
                seen["escape"] = dialog.escapeButton().text()
            # A button that is not there must fail the test, not the
            # interpreter: an exception in a slot aborts Qt.
            button = next((b for b in dialog.buttons() if b.text() == label),
                          None)
            if button is None:
                self.missing.append(label)
                dialog.reject()
            else:
                button.click()

        self.missing = []
        QTimer.singleShot(0, click_button)
        if pinned_away is None:
            choice = choose_gpu_alignment(None, "NVIDIA", "AMD", **kwargs)
        else:
            choice = choose_gpu_alignment(None, "NVIDIA", "AMD", pinned_away,
                                          **kwargs)
        self.assertEqual(self.missing, [])
        return choice

    def test_gpu_warning_offers_both_alignment_directions(self):
        self.assertEqual(
            self.choose_gpu_alignment("Use Steam GPU for Game"),
            "use_interface_for_game",
        )
        self.assertEqual(
            self.choose_gpu_alignment("Use Game GPU for Steam"),
            "use_game_for_interface",
        )
        self.assertEqual(self.choose_gpu_alignment("Cancel"), "cancel")

    def test_both_directions_are_offered_when_nothing_pins_the_game_gpu(self):
        # Said outright as well as by default, and the text is the plain one.
        for pinned_away in (None, False):
            with self.subTest(pinned_away=pinned_away):
                seen = {}
                self.assertEqual(
                    self.choose_gpu_alignment("Use Game GPU for Steam",
                                              pinned_away, seen),
                    "use_game_for_interface",
                )
                self.assertEqual(
                    sorted(seen["buttons"]),
                    ["Cancel", "Use Game GPU for Steam",
                     "Use Steam GPU for Game"],
                )
                self.assertIn("Choose which GPU WinSteam should use for both",
                              seen["text"])
                self.assertIn("will restart it", seen["text"])
                self.assertNotIn("overrides", seen["text"])

    def test_a_game_gpu_the_overrides_beat_is_not_offered_to_the_interface(self):
        # Steam's Flatpak overrides send the sandbox to another GPU than the
        # game's (the answer once wrote the display GPU into the
        # settings as the interface's, and nothing was drawn on it). The
        # prompt keeps the answer that is true and says why the other is not
        # there.
        seen = {}
        self.assertEqual(
            self.choose_gpu_alignment("Use Steam GPU for Game", True, seen),
            "use_interface_for_game",
        )
        self.assertEqual(sorted(seen["buttons"]),
                         ["Cancel", "Use Steam GPU for Game"])
        self.assertEqual(seen["default"], "Cancel")
        self.assertEqual(seen["escape"], "Cancel")
        self.assertIn("The Steam interface is set to NVIDIA", seen["text"])
        self.assertIn("This game is set to AMD", seen["text"])
        self.assertIn("Steam's Flatpak overrides send everything Steam "
                      "starts to another GPU", seen["text"])
        self.assertIn("would not run on AMD", seen["text"])
        self.assertIn("To use AMD, change the Flatpak overrides first",
                      seen["text"])
        self.assertNotIn("Choose which GPU", seen["text"])
        self.assertNotIn("restart", seen["text"])

        self.assertEqual(self.choose_gpu_alignment("Cancel", True), "cancel")


    def test_a_caller_that_cannot_move_the_interface_offers_only_the_game(self):
        # winsteam_gpu.py confirm (winsteam-game.sh) cannot give the
        # interface the game's GPU; the button was there and did what Cancel
        # does. Said where it is changed instead.
        for pinned_away in (None, False):
            with self.subTest(pinned_away=pinned_away):
                seen = {}
                self.assertEqual(
                    self.choose_gpu_alignment("Use Steam GPU for Game",
                                              pinned_away, seen,
                                              can_move_interface=False),
                    "use_interface_for_game")
                self.assertEqual(sorted(seen["buttons"]),
                                 ["Cancel", "Use Steam GPU for Game"])
                self.assertEqual(seen["default"], "Cancel")
                self.assertEqual(
                    seen["text"],
                    "The Steam interface is set to NVIDIA. This game is set "
                    "to AMD. WinSteam can use the Steam interface's GPU for "
                    "the game. To use AMD for both, choose it as the Steam "
                    "interface's GPU in WinSteam Settings, then start the "
                    "game again.")
                self.assertEqual(
                    self.choose_gpu_alignment("Cancel", pinned_away,
                                              can_move_interface=False),
                    "cancel")

    def test_overrides_that_beat_the_game_gpu_are_said_first(self):
        seen = {}
        self.choose_gpu_alignment("Cancel", True, seen,
                                  can_move_interface=False)
        self.assertEqual(sorted(seen["buttons"]),
                         ["Cancel", "Use Steam GPU for Game"])
        self.assertIn("change the Flatpak overrides first", seen["text"])
        self.assertNotIn("WinSteam Settings", seen["text"])

if __name__ == "__main__":
    unittest.main()
