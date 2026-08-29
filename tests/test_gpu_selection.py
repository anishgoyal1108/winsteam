import unittest
from unittest.mock import patch

import winsteam_gpu as gpu


DEVICES = [
    {
        "card": "card0",
        "vendor": "amd",
        "pci_id": "1002:1111",
        "pci_slot": "0000:01:00.0",
        "boot_vga": False,
        "driver": "amdgpu",
    },
    {
        "card": "card1",
        "vendor": "amd",
        "pci_id": "1002:2222",
        "pci_slot": "0000:02:00.0",
        "boot_vga": True,
        "driver": "amdgpu",
    },
    {
        "card": "card2",
        "vendor": "nvidia",
        "pci_id": "10de:3333",
        "pci_slot": "0000:03:00.0",
        "boot_vga": False,
        "driver": "nvidia",
    },
]


class GpuSelectionTests(unittest.TestCase):
    def setUp(self):
        self.gpus = patch.object(gpu, "gpus", return_value=DEVICES)
        self.display = patch.object(gpu, "display_gpu", return_value=DEVICES[1])
        self.gpus.start()
        self.display.start()
        self.addCleanup(self.gpus.stop)
        self.addCleanup(self.display.stop)

    def test_exact_selectors_resolve_to_the_same_device(self):
        self.assertTrue(gpu.same_device("card1", "0000:02:00.0"))
        self.assertTrue(gpu.same_device("1002:2222", "card1"))

    def test_different_devices_do_not_match(self):
        self.assertFalse(gpu.same_device("card0", "card2"))
        self.assertFalse(gpu.same_device("missing", "card2"))

    def test_legacy_vendor_selector_prefers_the_display_device(self):
        self.assertEqual(gpu.resolve("amd"), DEVICES[1])

    def test_mesa_environment_uses_the_selected_pci_slot(self):
        self.assertEqual(
            gpu.env_for("card1"),
            {"DRI_PRIME": "pci-0000_02_00_0"},
        )

    @patch.object(gpu, "_nvidia_icd", return_value="/nvidia.json")
    def test_nvidia_environment_selects_gl_and_vulkan(self, _icd):
        self.assertEqual(
            gpu.env_for("card2"),
            {
                "__NV_PRIME_RENDER_OFFLOAD": "1",
                "__GLX_VENDOR_LIBRARY_NAME": "nvidia",
                "__VK_LAYER_NV_optimus": "NVIDIA_only",
                "VK_ICD_FILENAMES": "/nvidia.json",
            },
        )

    def test_device_label_is_readable(self):
        self.assertEqual(
            gpu.device_label(DEVICES[2]),
            "NVIDIA (card2, 10de:3333)",
        )


if __name__ == "__main__":
    unittest.main()
