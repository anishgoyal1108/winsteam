import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from winsteam_settings_ui import GpuAccelerationSection
from winsteam_ui import WarningConfirmationDialog, confirm_gpu_alignment


DEVICES = [
    {
        "card": "card0",
        "vendor": "amd",
        "pci_id": "1002:1111",
        "pci_slot": "0000:01:00.0",
        "boot_vga": False,
    },
    {
        "card": "card1",
        "vendor": "nvidia",
        "pci_id": "10de:2222",
        "pci_slot": "0000:02:00.0",
        "boot_vga": True,
    },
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

    @patch.object(WarningConfirmationDialog, "confirmed", return_value=True)
    def test_gpu_warning_uses_the_shared_confirmation_dialog(self, confirmed):
        self.assertTrue(confirm_gpu_alignment(None, "NVIDIA", "AMD"))
        confirmed.assert_called_once()
        title, heading, text, button = confirmed.call_args.args[1:]
        self.assertEqual(title, "GPU settings do not match")
        self.assertIn("same GPU", heading)
        self.assertIn("cannot be used together", text)
        self.assertEqual(button, "Use the Steam interface GPU")
        self.assertNotIn("—", text)
        self.assertNotIn(";", text)


if __name__ == "__main__":
    unittest.main()
