import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from winsteam_settings_ui import GpuAccelerationSection
from winsteam_ui import confirm_gpu_alignment
from winsteam_gpu import Gpu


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

    def choose_gpu_alignment(self, label):
        def click_button():
            dialog = QApplication.activeModalWidget()
            button = next(b for b in dialog.buttons() if b.text() == label)
            button.click()

        QTimer.singleShot(0, click_button)
        return confirm_gpu_alignment(None, "NVIDIA", "AMD")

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


if __name__ == "__main__":
    unittest.main()
