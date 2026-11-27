import unittest
from unittest.mock import patch

import winsteam.gpu as gpu


DEVICES = [
    gpu.Gpu(
        card= "card0",
        vendor= "amd",
        pci_id= "1002:1111",
        pci_slot= "0000:01:00.0",
        boot_vga= False,
        driver= "amdgpu",
    ),
    gpu.Gpu(
        card= "card1",
        vendor= "amd",
        pci_id= "1002:2222",
        pci_slot= "0000:02:00.0",
        boot_vga= True,
        driver= "amdgpu",
    ),
    gpu.Gpu(
        card= "card2",
        vendor= "nvidia",
        pci_id= "10de:3333",
        pci_slot= "0000:03:00.0",
        boot_vga= False,
        driver= "nvidia",
    ),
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


class PinAgreesTests(unittest.TestCase):
    """A GPU variable pinned in Steam's Flatpak overrides only matters when
    it steers a game away from the card the game selected."""

    def setUp(self):
        for patcher in (
            patch.object(gpu, "gpus", return_value=DEVICES),
            patch.object(gpu, "display_gpu", return_value=DEVICES[1]),
            patch.object(gpu, "_nvidia_icd",
                         return_value="/usr/share/vulkan/icd.d/nvidia_icd.json"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_dri_prime_pin_naming_the_selected_card_agrees(self):
        # The pin is a vendor:device pair, the game chose by PCI slot or card.
        self.assertTrue(gpu.pin_agrees("0000:03:00.0", "DRI_PRIME", "10de:3333"))
        self.assertTrue(gpu.pin_agrees("card1", "DRI_PRIME", "pci-0000_02_00_0"))
        self.assertTrue(gpu.pin_agrees("card1", "DRI_PRIME", "1002:2222!"))

    def test_a_dri_prime_pin_naming_another_card_does_not(self):
        self.assertFalse(gpu.pin_agrees("card1", "DRI_PRIME", "10de:3333"))
        self.assertFalse(gpu.pin_agrees("card0", "DRI_PRIME", "pci-0000_02_00_0"))

    def test_a_numeric_dri_prime_names_no_particular_card(self):
        # It counts from whichever card would otherwise be used.
        self.assertFalse(gpu.pin_agrees("card1", "DRI_PRIME", "1"))

    def test_a_card_that_is_not_present_agrees_with_nothing(self):
        self.assertFalse(gpu.pin_agrees("card1", "DRI_PRIME", "8086:9999"))
        self.assertFalse(gpu.pin_agrees("no-such-gpu", "DRI_PRIME", "10de:3333"))

    def test_disabling_other_vendors_drivers_agrees(self):
        self.assertTrue(gpu.pin_agrees(
            "card2", "VK_LOADER_DRIVERS_DISABLE", "*radeon*,*lvp*"))

    def test_disabling_the_selected_cards_driver_does_not(self):
        self.assertFalse(gpu.pin_agrees(
            "card1", "VK_LOADER_DRIVERS_DISABLE", "*radeon*,*lvp*"))
        self.assertFalse(gpu.pin_agrees(
            "card2", "VK_LOADER_DRIVERS_DISABLE", "*"))

    def test_the_nvidia_offload_variables_agree_with_an_nvidia_card_only(self):
        for key, value in (("__NV_PRIME_RENDER_OFFLOAD", "1"),
                           ("__GLX_VENDOR_LIBRARY_NAME", "nvidia"),
                           ("__VK_LAYER_NV_optimus", "NVIDIA_only")):
            with self.subTest(key=key):
                self.assertTrue(gpu.pin_agrees("card2", key, value))
                self.assertFalse(gpu.pin_agrees("card1", key, value))

    def test_a_pinned_driver_list_agrees_when_it_has_the_selected_cards_driver(self):
        # Inside the sandbox the manifest sits somewhere else; the name is
        # what the loader goes by.
        sandbox = "/usr/lib/x86_64-linux-gnu/GL/vulkan/icd.d/nvidia_icd.json"
        self.assertTrue(gpu.pin_agrees("card2", "VK_ICD_FILENAMES", sandbox))
        self.assertFalse(gpu.pin_agrees("card1", "VK_ICD_FILENAMES", sandbox))
        self.assertTrue(gpu.pin_agrees(
            "card1", "VK_ICD_FILENAMES",
            sandbox + ":/usr/share/vulkan/icd.d/radeon_icd.x86_64.json"))

    def test_overrides_that_pin_another_card_send_rendering_elsewhere(self):
        nvidia_pins = {"DRI_PRIME": "10de:3333",
                       "__NV_PRIME_RENDER_OFFLOAD": "1",
                       "VK_LOADER_DRIVERS_DISABLE": "*radeon*,*lvp*"}
        with patch.object(gpu, "sandbox_pins", return_value=nvidia_pins):
            self.assertFalse(gpu.pinned_elsewhere("card2"))
            self.assertTrue(gpu.pinned_elsewhere("card1"))
            self.assertEqual(
                gpu.main(["winsteam-gpu", "pinned-elsewhere", "card1"]), 0)
            self.assertEqual(
                gpu.main(["winsteam-gpu", "pinned-elsewhere", "card2"]), 1)
        with patch.object(gpu, "sandbox_pins", return_value={}):
            self.assertFalse(gpu.pinned_elsewhere("card1"))

    def test_with_a_profile_script_no_override_is_a_pin(self):
        """The script rewrites the overrides for each game at launch,
        so the ones there now are the last game's. They pin another card
        here, and only the script makes the answer empty."""
        import os
        import tempfile
        from pathlib import Path

        from winsteam import flatpak
        from winsteam.env import env

        sandbox = flatpak.SandboxEnvironment(assigned={
            "DRI_PRIME": "10de:3333", "__NV_PRIME_RENDER_OFFLOAD": "1"})
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "profile.sh"
            script.write_text("#!/bin/sh\nexit 0\n")
            script.chmod(0o755)
            with (patch.object(flatpak, "sandbox_environment",
                               return_value=sandbox),
                  patch.object(env, "flatpak", True)):
                with patch.dict(os.environ, {"WINSTEAM_GPU_TOOL": str(script)}):
                    self.assertEqual(gpu.sandbox_pins(), {})
                    self.assertFalse(gpu.pinned_elsewhere("card1"))
                with patch.dict(os.environ, {
                        "WINSTEAM_GPU_TOOL": "",
                        "WINSTEAM_CONFIG": str(Path(directory) / "none")}):
                    self.assertEqual(sorted(gpu.sandbox_pins()),
                                     ["DRI_PRIME", "__NV_PRIME_RENDER_OFFLOAD"])
                    self.assertTrue(gpu.pinned_elsewhere("card1"))

    def test_only_the_gpu_variables_of_a_flatpak_install_count_as_pins(self):
        from winsteam import flatpak
        from winsteam.env import env

        assigned = {"DRI_PRIME": "10de:3333", "MANGOHUD_CONFIG": "fps",
                    "VK_ICD_FILENAMES": "", "__GLX_VENDOR_LIBRARY_NAME": "nvidia"}
        sandbox = flatpak.SandboxEnvironment(assigned=assigned)
        with (patch.object(flatpak, "sandbox_environment", return_value=sandbox),
              patch.object(env, "flatpak", True)):
            self.assertEqual(gpu.sandbox_pins(), {
                "DRI_PRIME": "10de:3333",
                "__GLX_VENDOR_LIBRARY_NAME": "nvidia"})
        with (patch.object(flatpak, "sandbox_environment", return_value=sandbox),
              patch.object(env, "flatpak", False)):
            self.assertEqual(gpu.sandbox_pins(), {})

    def test_the_command_reports_agreement_through_its_exit_status(self):
        self.assertEqual(gpu.main(
            ["winsteam-gpu", "pin-agrees", "card2", "DRI_PRIME=10de:3333"]), 0)
        self.assertEqual(gpu.main(
            ["winsteam-gpu", "pin-agrees", "card1", "DRI_PRIME=10de:3333"]), 1)
        self.assertEqual(gpu.main(["winsteam-gpu", "pin-agrees", "card1"]), 2)
        self.assertEqual(gpu.main(
            ["winsteam-gpu", "pin-agrees", "card1", "not-an-assignment"]), 2)



class DefaultGameGpuTests(unittest.TestCase):
    """What a game with no saved GPU is offered: the accelerated interface's
    GPU, else the one Steam's Flatpak overrides leave a game on, else the
    display GPU. DEVICES[1] shows the desktop."""

    def setUp(self):
        for name, value in (("gpus", DEVICES), ("display_gpu", DEVICES[1])):
            patcher = patch.object(gpu, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def default(self, pins=None, interface=None):
        with patch.object(gpu, "sandbox_pins", return_value=pins or {}):
            return gpu.default_game_gpu(interface)

    def test_the_accelerated_interfaces_gpu_comes_first(self):
        pins = {"DRI_PRIME": "pci-0000_01_00_0"}

        for selector in ("0000:03:00.0", "card2", "10de:3333"):
            with self.subTest(selector=selector):
                self.assertEqual(self.default(pins, selector), DEVICES[2])

    def test_without_it_the_card_the_overrides_pin_is_offered(self):
        pins = {"DRI_PRIME": "10de:3333", "__NV_PRIME_RENDER_OFFLOAD": "1",
                "VK_LOADER_DRIVERS_DISABLE": "*radeon*,*lvp*"}

        self.assertEqual(self.default(pins), DEVICES[2])
        self.assertEqual(self.default(pins, ""), DEVICES[2])

    def test_a_card_has_to_pass_every_pin_not_just_one_of_them(self):
        # Every card passes the second; only the NVIDIA card passes both.
        pins = {"DRI_PRIME": "10de:3333", "VK_LOADER_DRIVERS_DISABLE": "*lvp*"}

        self.assertEqual(self.default(pins), DEVICES[2])

    def test_an_interface_selector_that_names_no_card_is_no_answer(self):
        self.assertEqual(
            self.default({"DRI_PRIME": "10de:3333"}, "card9"), DEVICES[2])

    def test_overrides_that_leave_the_display_card_usable_change_nothing(self):
        # Every card passes the first, both AMD cards pass the second.
        for pins in ({"VK_LOADER_DRIVERS_DISABLE": "*lvp*"},
                     {"VK_LOADER_DRIVERS_DISABLE": "*nvidia*"}):
            with self.subTest(pins=pins):
                self.assertEqual(self.default(pins), DEVICES[1])

    def test_several_cards_the_overrides_allow_and_none_shows_the_desktop(self):
        with patch.object(gpu, "display_gpu", return_value=DEVICES[2]):
            self.assertEqual(
                self.default({"VK_LOADER_DRIVERS_DISABLE": "*nvidia*"}),
                DEVICES[0])

    def test_overrides_no_card_satisfies_fall_back_to_the_display_card(self):
        self.assertEqual(self.default({"DRI_PRIME": "1234:5678"}), DEVICES[1])

    def test_with_a_profile_script_the_overrides_do_not_decide(self):
        # The pins name the NVIDIA card, which the second step would offer;
        # with a script they are the last game's, so the display card is.
        from winsteam import flatpak
        from winsteam.env import env

        sandbox = flatpak.SandboxEnvironment(assigned={
            "DRI_PRIME": "10de:3333", "__NV_PRIME_RENDER_OFFLOAD": "1"})
        with (patch.object(flatpak, "sandbox_environment", return_value=sandbox),
              patch.object(env, "flatpak", True)):
            with patch.object(gpu, "profile_script", return_value="/x/p.sh"):
                self.assertEqual(gpu.default_game_gpu(), DEVICES[1])
            with patch.object(gpu, "profile_script", return_value=""):
                self.assertEqual(gpu.default_game_gpu(), DEVICES[2])

    def test_with_nothing_pinned_it_is_the_display_card(self):
        self.assertEqual(self.default(), DEVICES[1])

    def test_a_machine_with_no_cards_is_offered_none(self):
        with (patch.object(gpu, "gpus", return_value=[]),
              patch.object(gpu, "display_gpu", return_value=None)):
            self.assertIsNone(self.default({"DRI_PRIME": "10de:3333"}))


class OfferedGameGpuTests(unittest.TestCase):
    """What chose the card a game with no saved GPU is offered, which the
    launcher says on the card's row. DEVICES[1] shows the desktop."""

    def setUp(self):
        for name, value in (("gpus", DEVICES), ("display_gpu", DEVICES[1])):
            patcher = patch.object(gpu, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def offered(self, pins=None, interface=None):
        with patch.object(gpu, "sandbox_pins", return_value=pins or {}):
            return gpu.offered_game_gpu(interface)

    def test_the_interfaces_gpu_is_said_to_be_it(self):
        self.assertEqual(self.offered({"DRI_PRIME": "pci-0000_01_00_0"},
                                      "0000:03:00.0"),
                         (DEVICES[2], "interface"))

    def test_the_interface_is_named_even_on_the_display_card(self):
        # The display card's row says "drives your display" already; that
        # the interface chose it is said too.
        self.assertEqual(self.offered(None, "card1"), (DEVICES[1], "interface"))

    def test_a_card_the_overrides_pin_is_said_to_be_theirs(self):
        self.assertEqual(self.offered({"DRI_PRIME": "10de:3333"}),
                         (DEVICES[2], "overrides"))
        with patch.object(gpu, "display_gpu", return_value=DEVICES[2]):
            self.assertEqual(
                self.offered({"VK_LOADER_DRIVERS_DISABLE": "*nvidia*"}),
                (DEVICES[0], "overrides"))

    def test_the_display_card_is_said_to_be_only_that(self):
        for pins in (None, {"VK_LOADER_DRIVERS_DISABLE": "*lvp*"},
                     {"DRI_PRIME": "1234:5678"}):
            with self.subTest(pins=pins):
                self.assertEqual(self.offered(pins), (DEVICES[1], "display"))

    def test_nothing_offered_is_nothing_said(self):
        with (patch.object(gpu, "gpus", return_value=[]),
              patch.object(gpu, "display_gpu", return_value=None)):
            self.assertEqual(self.offered({"DRI_PRIME": "10de:3333"}),
                             (None, ""))

    def test_the_old_name_answers_the_card_alone(self):
        with patch.object(gpu, "sandbox_pins",
                          return_value={"DRI_PRIME": "10de:3333"}):
            self.assertEqual(gpu.default_game_gpu(), DEVICES[2])


if __name__ == "__main__":
    unittest.main()
