"""WinSteam on machines it has never run on: each fixture directory is read by the real tools."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests._machines import (CPU_FLAGS_V1, FLATPAK_APP, Machine, put_on_path,
                             python_environment)

SOFTWARE = "-cef-disable-gpu"
NVIDIA_OFFLOAD = {
    "__NV_PRIME_RENDER_OFFLOAD": "1",
    "__GLX_VENDOR_LIBRARY_NAME": "nvidia",
    "__VK_LAYER_NV_optimus": "NVIDIA_only",
}


def mesa_prime(slot):
    """The DRI_PRIME tag Mesa takes for a PCI slot."""
    return "pci-" + slot.replace(":", "_").replace(".", "_")


class ToolFolderTests(unittest.TestCase):
    """The folder of host commands a machine runs with, when python3 is a Python environment's."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.environment = python_environment(self.base / "environment")
        path = f"{self.environment / 'bin'}{os.pathsep}{os.environ['PATH']}"
        self.enterContext(patch.dict(os.environ, {"PATH": path}))

    def prefix(self, machine):
        try:
            said = machine.run("python3", "-c", "import sys; print(sys.prefix)")
        except OSError as error:
            return str(error)
        return said.stdout.strip() or said.stderr

    def test_the_environment_made_by_hand_is_one(self):
        said = os.popen(f"'{self.environment}/bin/python3' -c 'import sys; print(sys.prefix)'").read()

        self.assertEqual(said.strip(), str(self.environment))

    def test_a_machines_python3_is_still_the_environments(self):
        machine = Machine(self.base / "machine")

        self.assertEqual(self.prefix(machine), str(self.environment))
        self.assertFalse((machine.bin / "python3").is_symlink())

    def test_a_program_outside_an_environment_is_a_link_as_before(self):
        machine = Machine(self.base / "machine")

        self.assertTrue((machine.bin / "sh").is_symlink())
        self.assertEqual(machine.run("sh", "-c", "echo said").stdout, "said\n")

    def test_an_argument_with_a_space_or_a_quote_arrives_whole(self):
        put_on_path(self.environment / "bin" / "python3", self.base / "python3")
        said = os.popen(f"'{self.base}/python3' -c 'import sys; print(sys.argv[1:])' \"a b\" \"it's\"").read()

        self.assertEqual(said.strip(), str(["a b", "it's"]))

    def test_an_environment_in_a_folder_with_a_space_and_a_quote_is_run(self):
        odd = python_environment(self.base / "an odd' place")
        put_on_path(odd / "bin" / "python3", self.base / "python3")
        said = os.popen(f"'{self.base}/python3' -c 'import sys; print(sys.prefix)'").read()

        self.assertEqual(said.strip(), str(odd))


class MachineTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.machine = Machine(directory.name)
        self.describe(self.machine)

    def describe(self, machine):
        raise NotImplementedError

    def assertAccelerated(self, report, selector):
        self.assertEqual(report["rc"], 0, report["stderr"])
        self.assertEqual(report["flag"], "<none>", report["decision"])
        self.assertTrue(
            report["decision"].startswith(f"GPU acceleration, {selector}"),
            report["decision"])

    def assertSoftware(self, report, because):
        self.assertEqual(report["rc"], 0, report["stderr"])
        self.assertEqual(report["flag"], SOFTWARE, report["decision"])
        self.assertEqual(report["env"], "<none>")
        self.assertIn("software", report["decision"])
        self.assertIn(because, report["decision"])


class OneIntelGpu(MachineTestCase):
    """A laptop with only integrated Intel graphics and its own panel, on Sway, native Steam."""

    def describe(self, machine):
        self.slot = machine.gpu("card0", "8086", "a7a0", "0000:00:02.0",
                                "i915", boot=True)
        machine.connector("card0", "eDP-1")
        machine.connector("card0", "HDMI-A-1", connected=False)
        machine.sway(["eDP-1"])
        machine.steam_native()
        machine.build(runtime_appid="4183110")
        machine.configure(WINSTEAM_CEF_MODE="gpu", WINSTEAM_CEF_GPU=self.slot)

    def test_the_one_card_is_listed_as_what_it_is(self):
        self.assertEqual(self.machine.gpu_rows(),
                         [("card0", "intel", "8086:a7a0", "i915", self.slot)])

    def test_the_interface_is_accelerated_on_the_only_gpu(self):
        report = self.machine.interface()

        self.assertAccelerated(report, self.slot)
        self.assertEqual(report["env"], f"DRI_PRIME={mesa_prime(self.slot)}")
        # The card that draws is the card that shows, so nothing is carried across.
        self.assertNotIn("system memory", report["decision"])

    def test_a_game_is_steered_by_slot_and_an_unset_choice_by_nothing(self):
        self.assertEqual(self.machine.gpu_env("intel"),
                         {"DRI_PRIME": mesa_prime(self.slot)})
        self.assertEqual(self.machine.gpu_env("auto"), {})
        # A vendor this machine does not have selects nothing.
        self.assertEqual(self.machine.gpu_env("nvidia"), {})

    def test_no_hdr_switch_is_offered_for_an_sdr_panel(self):
        backend, capable = self.machine.hdr_status()

        self.assertEqual(backend, "sway")
        self.assertEqual(capable, {"eDP-1": False})
        self.assertEqual(self.machine.hdr_offer(), [])

    def test_the_build_variant_follows_the_cpu(self):
        self.assertEqual(self.machine.variant(), "x86_64_v3")

    def test_steam_is_found_as_a_native_install(self):
        self.assertEqual(
            self.machine.shell('printf "%s %s" "$WINSTEAM_FLATPAK" '
                               '"$WINSTEAM_STEAM_ROOT"'),
            f"0 {self.machine.steam}")


class OneNvidiaGpu(MachineTestCase):
    """One NVIDIA card driving an HDR television and an SDR monitor, on Plasma, Flatpak Steam."""

    def describe(self, machine):
        self.slot = machine.gpu("card0", "10de", "1111", "0000:03:00.0",
                                "nvidia", boot=True)
        machine.connector("card0", "HDMI-A-1", hdr=True)
        machine.connector("card0", "DP-1")
        machine.connector("card0", "DP-2", connected=False)
        machine.nvidia_driver()
        machine.kde(["HDMI-A-1", "DP-1"])
        machine.steam_flatpak()
        machine.build()
        machine.configure(WINSTEAM_CEF_MODE="gpu", WINSTEAM_CEF_GPU=self.slot)

    def offload(self):
        return dict(NVIDIA_OFFLOAD, VK_ICD_FILENAMES=str(
            self.machine.icd / "nvidia_icd.json"))

    def test_the_interface_is_accelerated_with_the_nvidia_variables(self):
        report = self.machine.interface()

        self.assertAccelerated(report, self.slot)
        self.assertEqual(dict(pair.split("=", 1)
                              for pair in report["env"].split()),
                         self.offload())
        self.assertNotIn("system memory", report["decision"])

    def test_a_game_gets_the_offload_set_and_the_driver_manifest(self):
        self.assertEqual(self.machine.gpu_env("nvidia"), self.offload())
        self.assertEqual(self.machine.gpu_env(self.slot), self.offload())
        self.assertEqual(self.machine.gpu_env("0"), self.offload())

    def test_without_a_driver_manifest_none_is_invented(self):
        (self.machine.icd / "nvidia_icd.json").unlink()

        self.assertEqual(self.machine.gpu_env("nvidia"), NVIDIA_OFFLOAD)

    def test_the_hdr_switch_is_offered_for_the_hdr_output_only(self):
        backend, capable = self.machine.hdr_status()

        self.assertEqual(backend, "kde")
        self.assertEqual(capable, {"HDMI-A-1": True, "DP-1": False})
        self.assertEqual(self.machine.hdr_offer(), ["HDMI-A-1"])

    def test_switching_asks_plasma_for_hdr_and_wide_gamut_together(self):
        result = self.machine.hdr_enable("HDMI-A-1")

        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.machine.compositor_calls(), [
            "kscreen-doctor output.HDMI-A-1.hdr.enable "
            "output.HDMI-A-1.wcg.enable"])

    def test_an_sdr_output_is_refused_before_plasma_is_asked(self):
        result = self.machine.hdr_enable("DP-1")

        self.assertEqual(result.returncode, 1)
        self.assertIn("does not report HDR support", result.stdout)
        self.assertEqual(self.machine.compositor_calls(), [])

    def test_play_asks_nothing_about_a_game_nobody_configured(self):
        self.assertEqual(self.machine.play(), ("card0", []))

    def test_no_override_pins_anything(self):
        # 1: Steam's overrides do not send rendering elsewhere.
        self.assertEqual(
            self.machine.gpu_rc("pinned-elsewhere", self.slot), 1)


class NvidiaWithAManifestPerArchitecture(MachineTestCase):
    """One NVIDIA card whose driver ships a Vulkan manifest per architecture, native Steam."""

    def describe(self, machine):
        self.slot = machine.gpu("card0", "10de", "1111", "0000:01:00.0",
                                "nvidia", boot=True)
        machine.connector("card0", "DP-1")
        machine.nvidia_driver(per_architecture=True)
        machine.kde(["DP-1"])
        machine.steam_native()
        machine.build()

    def test_a_game_gets_the_manifests_of_both_architectures(self):
        both = ":".join(str(self.machine.icd / name)
                        for name in ("nvidia_icd.x86_64.json", "nvidia_icd.i686.json"))

        for selector in ("nvidia", self.slot, "0"):
            with self.subTest(selector=selector):
                self.assertEqual(self.machine.gpu_env(selector, machine="x86_64"),
                                 dict(NVIDIA_OFFLOAD, VK_ICD_FILENAMES=both))

    def test_a_machine_of_another_architecture_is_pinned_to_neither(self):
        self.assertEqual(self.machine.gpu_env("nvidia", machine="aarch64"), NVIDIA_OFFLOAD)


class OneAmdGpu(MachineTestCase):
    """One AMD card and an HDR monitor on Hyprland, the interface left at its default."""

    def describe(self, machine):
        self.slot = machine.gpu("card0", "1002", "2222", "0000:0a:00.0",
                                "amdgpu", boot=True)
        machine.connector("card0", "DP-3", hdr=True)
        machine.hyprland(["DP-3"])
        machine.steam_flatpak()
        machine.build()

    def test_the_default_interface_is_software_and_says_it_is_configured(self):
        report = self.machine.interface()

        self.assertSoftware(report, "configured")
        self.assertEqual(report["mode"], "software")

    def test_acceleration_works_when_it_is_chosen(self):
        self.machine.configure(WINSTEAM_CEF_MODE="gpu",
                               WINSTEAM_CEF_GPU=self.slot)

        report = self.machine.interface()

        self.assertAccelerated(report, self.slot)
        self.assertEqual(report["env"], f"DRI_PRIME={mesa_prime(self.slot)}")

    def test_a_game_is_steered_by_slot(self):
        self.assertEqual(self.machine.gpu_env("amd"),
                         {"DRI_PRIME": mesa_prime(self.slot)})

    def test_hdr_is_offered_and_switched_the_hyprland_way(self):
        self.assertEqual(self.machine.hdr_status(), ("hyprland", {"DP-3": True}))

        result = self.machine.hdr_enable("DP-3")

        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.machine.compositor_calls(), [
            "hyprctl keyword monitor DP-3,preferred,auto,1,bitdepth,10,cm,hdr"])


class NvidiaRenderIntelDisplay(MachineTestCase):
    """A laptop: the panel is on the Intel graphics and an NVIDIA card renders. Plasma, Flatpak."""

    def describe(self, machine):
        self.intel = machine.gpu("card0", "8086", "3333", "0000:00:02.0",
                                 "i915", boot=True)
        self.nvidia = machine.gpu("card1", "10de", "4444", "0000:02:00.0",
                                  "nvidia")
        machine.connector("card0", "eDP-1")
        machine.connector("card1", "HDMI-A-1", connected=False)
        machine.nvidia_driver()
        machine.kde(["eDP-1"])
        machine.steam_flatpak()
        machine.configure(WINSTEAM_CEF_MODE="gpu",
                          WINSTEAM_CEF_GPU=self.nvidia)

    def test_plasma_is_what_says_which_card_the_desktop_is_on(self):
        self.machine.build()

        self.assertEqual(self.machine.gpu_rc("drives-display", self.intel), 0)
        self.assertEqual(self.machine.gpu_rc("drives-display", self.nvidia), 1)

    def test_without_the_payload_the_interface_is_software_with_the_reason(self):
        self.machine.build(native=True, payload=False)

        report = self.machine.interface()

        self.assertSoftware(report, "the desktop is shown on another GPU")
        self.assertIn(f"configured on {self.nvidia}", report["decision"])

    def test_with_the_payload_it_is_accelerated_and_says_how_it_is_shown(self):
        self.machine.build(payload=True)

        report = self.machine.interface()

        self.assertAccelerated(report, self.nvidia)
        self.assertIn("shown through system memory", report["decision"])
        self.assertIn("the desktop is shown on another GPU",
                      report["decision"])
        self.assertIn("__NV_PRIME_RENDER_OFFLOAD=1", report["env"])

    def test_the_payload_changes_nothing_for_the_display_gpu(self):
        self.machine.build(payload=True)
        self.machine.configure(WINSTEAM_CEF_GPU=self.intel)

        report = self.machine.interface()

        self.assertAccelerated(report, self.intel)
        self.assertNotIn("system memory", report["decision"])

    def test_settings_is_told_the_same_thing_the_resolver_decides(self):
        # The note: "display" for software rendering, "bridged" for carried acceleration, else "".
        self.machine.build(native=True, payload=False)
        self.assertEqual(self.machine.settings_state(self.nvidia),
                         (True, "display"))
        self.assertEqual(self.machine.settings_state(self.intel), (True, ""))

    def test_settings_says_bridged_once_the_payload_is_installed(self):
        self.machine.build(payload=True)

        self.assertEqual(self.machine.settings_state(self.nvidia),
                         (True, "bridged"))
        self.assertEqual(self.machine.settings_state(self.intel), (True, ""))

    def test_settings_says_unavailable_on_a_build_that_can_do_neither(self):
        self.machine.build("an-older-build", native=False, payload=False)

        self.assertFalse(self.machine.settings_state(self.nvidia)[0])

    def test_a_build_that_can_do_neither_says_which_build(self):
        self.machine.build("an-older-build", native=False, payload=False)

        report = self.machine.interface()

        self.assertSoftware(report, "an-older-build")
        self.assertIn("payload is not installed", report["decision"])

    def test_big_picture_on_the_display_gpu_is_accelerated_without_the_payload(self):
        self.machine.build(native=True, payload=False)
        self.machine.configure(WINSTEAM_CEF_GPU=self.intel)

        report = self.machine.interface(WINSTEAM_CLIENT_ARGS="-gamepadui")

        self.assertAccelerated(report, self.intel)

    def test_big_picture_across_gpus_without_the_payload_is_software(self):
        self.machine.build(native=True, payload=False)

        report = self.machine.interface(WINSTEAM_CLIENT_ARGS="-gamepadui")

        self.assertSoftware(report, "the desktop is shown on another GPU")

    def test_big_picture_is_accelerated_with_the_payload(self):
        self.machine.build(payload=True)

        report = self.machine.interface(WINSTEAM_CLIENT_ARGS="-gamepadui")

        self.assertAccelerated(report, self.nvidia)

    def test_a_new_game_opens_on_the_card_the_interface_is_drawn_on(self):
        # No overrides here: a game follows the client it inherits its graphics environment from.
        self.machine.build(native=False, payload=True)

        self.assertEqual(self.machine.play(), ("card1", []))

    def test_with_a_software_interface_it_opens_on_the_display_card(self):
        self.machine.build(native=False, payload=False)

        self.assertEqual(self.machine.play(), ("card0", []))

    def test_each_vendor_name_selects_its_own_card(self):
        self.machine.build()

        self.assertEqual(self.machine.gpu_env("intel"),
                         {"DRI_PRIME": mesa_prime(self.intel)})
        self.assertEqual(self.machine.gpu_env("nvidia")
                         ["__NV_PRIME_RENDER_OFFLOAD"], "1")
        self.assertEqual(self.machine.gpu_rc("same", "nvidia", "card1"), 0)
        self.assertEqual(self.machine.gpu_rc("same", "nvidia", "intel"), 1)


class RenderCardDisplayCardAndIntegrated(MachineTestCase):
    """Three GPUs: NVIDIA renders with a capture device on it, AMD shows, integrated AMD is idle."""

    def describe(self, machine):
        self.display = machine.gpu("card0", "1002", "5555", "0000:0b:00.0",
                                   "amdgpu", boot=True)
        self.integrated = machine.gpu("card1", "1002", "6666", "0000:0e:00.0",
                                      "amdgpu")
        self.render = machine.gpu("card2", "10de", "7777", "0000:04:00.0",
                                  "nvidia")
        machine.connector("card0", "DP-4", hdr=True)
        machine.connector("card0", "DP-5", hdr=True)
        machine.connector("card0", "HDMI-A-1", connected=False)
        machine.connector("card1", "HDMI-A-2", connected=False)
        machine.connector("card2", "DP-6", connected=False)
        machine.connector("card2", "HDMI-A-3", hdr=True)
        machine.nvidia_driver()
        machine.kde(["DP-4", "DP-5"])
        machine.steam_flatpak({
            "DRI_PRIME": "10de:7777",
            "__NV_PRIME_RENDER_OFFLOAD": "1",
            "__GLX_VENDOR_LIBRARY_NAME": "nvidia",
            "__VK_LAYER_NV_optimus": "NVIDIA_only",
            "VK_LOADER_DRIVERS_DISABLE": "*radeon*,*lvp*",
        })
        machine.configure(WINSTEAM_CEF_MODE="gpu",
                          WINSTEAM_CEF_GPU=self.render)

    def test_three_cards_are_three_choices(self):
        self.machine.build()

        self.assertEqual([row[:2] for row in self.machine.gpu_rows()],
                         [("card0", "amd"), ("card1", "amd"),
                          ("card2", "nvidia")])

    def test_with_the_payload_the_interface_is_accelerated_across_gpus(self):
        self.machine.build(payload=True)

        report = self.machine.interface()

        self.assertAccelerated(report, self.render)
        self.assertIn("shown through system memory "
                      "(the desktop is shown on another GPU)",
                      report["decision"])

    def test_without_it_the_interface_is_software(self):
        self.machine.build(native=True, payload=False)

        self.assertSoftware(self.machine.interface(),
                            "the desktop is shown on another GPU")

    def test_settings_names_the_overrides_when_they_are_the_reason(self):
        self.machine.build(native=True, payload=False)

        self.assertEqual(self.machine.settings_state(self.render),
                         (True, "display"))
        self.assertEqual(self.machine.settings_state(self.display),
                         (True, "sandbox"))

    def test_the_vendor_name_means_the_card_with_the_monitors(self):
        # Of two AMD cards, "amd" is the one the desktop is on, not the first to enumerate.
        self.machine.build()

        self.assertEqual(self.machine.gpu_env("amd"),
                         {"DRI_PRIME": mesa_prime(self.display)})
        self.assertEqual(self.machine.gpu_env("card1"),
                         {"DRI_PRIME": mesa_prime(self.integrated)})

    def test_the_overrides_agree_with_the_card_they_pin_and_no_other(self):
        self.machine.build()

        # 0: pinned elsewhere. 1: not.
        self.assertEqual(self.machine.gpu_rc("pinned-elsewhere", self.render), 1)
        self.assertEqual(self.machine.gpu_rc("pinned-elsewhere", self.display), 0)
        self.assertEqual(
            self.machine.gpu_rc("pinned-elsewhere", self.integrated), 0)

    PINNED = ("DRI_PRIME", "__NV_PRIME_RENDER_OFFLOAD",
              "__GLX_VENDOR_LIBRARY_NAME", "__VK_LAYER_NV_optimus",
              "VK_LOADER_DRIVERS_DISABLE")

    def clear_two_more(self):
        """The overrides' pins, plus two Mesa names blanked that WinSteam exports for no card."""
        self.machine.flatpak_overrides({
            "DRI_PRIME": "10de:7777",
            "__NV_PRIME_RENDER_OFFLOAD": "1",
            "__GLX_VENDOR_LIBRARY_NAME": "nvidia",
            "__VK_LAYER_NV_optimus": "NVIDIA_only",
            "VK_LOADER_DRIVERS_DISABLE": "*radeon*,*lvp*",
            "MESA_VK_DEVICE_SELECT": "",
            "VK_DRIVER_FILES": "",
        })

    def test_play_asks_nothing_about_a_game_nobody_configured(self):
        # The game opens on the card the interface and overrides agree on, with nothing to report.
        self.machine.build(payload=True)
        self.clear_two_more()

        self.assertEqual(self.machine.play(), ("card2", []))

    def test_without_acceleration_it_opens_on_the_card_the_overrides_pin(self):
        self.machine.build(native=False, payload=False)
        self.clear_two_more()

        self.assertEqual(self.machine.play(), ("card2", []))

    def test_a_game_moved_to_another_card_is_told_the_overrides_win(self):
        self.machine.build(native=False, payload=False)
        self.clear_two_more()

        for card in ("card0", "card1"):
            with self.subTest(card=card):
                _offered, findings = self.machine.play(card)

                self.assertEqual(sorted(findings), sorted(
                    ("Overridden by the Flatpak sandbox", name)
                    for name in self.PINNED))

    def test_the_display_card_cannot_be_accelerated_past_the_overrides(self):
        # Selected and shown on, yet not where the interface is drawn: the sandbox decides last.
        self.machine.build(native=True, payload=False)
        self.machine.configure(WINSTEAM_CEF_GPU=self.display)

        self.assertSoftware(self.machine.interface(),
                            "Steam's Flatpak overrides pin rendering "
                            "to another GPU")

    def test_a_plugged_in_port_does_not_make_the_render_card_a_display_card(self):
        # Something is connected to it, and Plasma shows nothing on it.
        self.machine.build()

        self.assertEqual(self.machine.gpu_rc("drives-display", self.render), 1)
        self.assertEqual(self.machine.gpu_rc("drives-display", self.display), 0)

    def test_the_capture_device_gets_no_hdr_switch(self):
        self.machine.build()

        result = self.machine.hdr_enable("HDMI-A-3")

        self.assertNotIn("HDMI-A-3", self.machine.hdr_offer())
        self.assertEqual(result.returncode, 1)
        self.assertIn("the desktop does not use it", result.stdout)
        self.assertEqual(self.machine.compositor_calls(), [])

    def test_both_monitors_get_an_hdr_switch_and_one_call_switches_both(self):
        self.machine.build()
        self.assertEqual(self.machine.hdr_offer(), ["DP-4", "DP-5"])

        result = self.machine.hdr_enable("DP-5,DP-4")

        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.machine.compositor_calls(), [
            "kscreen-doctor output.DP-5.hdr.enable output.DP-5.wcg.enable "
            "output.DP-4.hdr.enable output.DP-4.wcg.enable"])


class NoHdrOutput(MachineTestCase):
    """Plasma with two ordinary monitors and nothing HDR anywhere."""

    def describe(self, machine):
        machine.gpu("card0", "1002", "8888", "0000:06:00.0", "amdgpu",
                    boot=True)
        machine.connector("card0", "DP-1")
        machine.connector("card0", "HDMI-A-1")
        machine.kde(["DP-1", "HDMI-A-1"])
        machine.steam_flatpak()
        machine.build()

    def test_nothing_is_offered(self):
        backend, capable = self.machine.hdr_status()

        self.assertEqual(backend, "kde")
        self.assertEqual(capable, {"DP-1": False, "HDMI-A-1": False})
        self.assertEqual(self.machine.hdr_offer(), [])

    def test_asking_anyway_is_refused_and_plasma_is_left_alone(self):
        result = self.machine.hdr_enable("DP-1,HDMI-A-1")

        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout.count("does not report HDR support"), 2)
        self.assertEqual(self.machine.compositor_calls(), [])

    def test_an_output_that_is_not_there_is_refused_by_name(self):
        result = self.machine.hdr_enable("DP-9")

        self.assertEqual(result.returncode, 1)
        self.assertIn("'DP-9' is not present", result.stdout)


class GnomeWithTwoDisplayCards(MachineTestCase):
    """GNOME with a monitor on an AMD and on an NVIDIA card; nothing says which the desktop uses."""

    def describe(self, machine):
        self.amd = machine.gpu("card0", "1002", "9999", "0000:08:00.0",
                               "amdgpu", boot=True)
        self.nvidia = machine.gpu("card1", "10de", "aaaa", "0000:09:00.0",
                                  "nvidia")
        machine.connector("card0", "DP-1", hdr=True)
        machine.connector("card1", "HDMI-A-1")
        machine.nvidia_driver()
        machine.gnome()
        machine.steam_flatpak()
        machine.build()
        machine.configure(WINSTEAM_CEF_MODE="gpu",
                          WINSTEAM_CEF_GPU=self.nvidia)

    def test_which_card_shows_the_desktop_cannot_be_told(self):
        # 3 is "cannot be told", for either card.
        self.assertEqual(self.machine.gpu_rc("drives-display", self.amd), 3)
        self.assertEqual(self.machine.gpu_rc("drives-display", self.nvidia), 3)

    def test_what_is_not_known_drops_nothing(self):
        report = self.machine.interface()

        self.assertAccelerated(report, self.nvidia)
        self.assertNotIn("system memory", report["decision"])

    def test_one_display_card_is_enough_to_know_without_a_compositor(self):
        # Take the second monitor away and the connectors do settle it.
        (self.machine.drm / "card1-HDMI-A-1" / "status").write_text(
            "disconnected\n")

        self.assertEqual(self.machine.gpu_rc("drives-display", self.amd), 0)
        self.assertEqual(self.machine.gpu_rc("drives-display", self.nvidia), 1)
        self.assertSoftware(self.machine.interface(),
                            "the desktop is shown on another GPU")

    def test_the_monitor_is_hdr_capable_and_gnome_cannot_be_switched(self):
        backend, capable = self.machine.hdr_status()
        result = self.machine.hdr_enable("DP-1")

        self.assertEqual(backend, "gnome")
        self.assertEqual(capable, {"DP-1": True, "HDMI-A-1": False})
        self.assertEqual(result.returncode, 1)
        self.assertIn("GNOME has no supported command line for HDR",
                      result.stdout)


class NativeSteamOnAnUnknownDesktop(MachineTestCase):
    """Distro-packaged Steam, a desktop with no backend, Intel on the panel, AMD to render."""

    def describe(self, machine):
        self.intel = machine.gpu("card0", "8086", "bbbb", "0000:00:02.0",
                                 "xe", boot=True)
        self.amd = machine.gpu("card1", "1002", "cccc", "0000:05:00.0",
                               "amdgpu")
        machine.connector("card0", "eDP-1", hdr=True)
        machine.connector("card1", "DP-1", connected=False)
        machine.no_desktop_tools()
        machine.steam_native()
        # Left over from a Flatpak Steam that is not the one in use.
        machine.flatpak_overrides({"DRI_PRIME": "8086:bbbb"})
        machine.build(runtime_appid="1628350")
        machine.configure(WINSTEAM_CEF_MODE="gpu", WINSTEAM_CEF_GPU=self.amd)

    def test_steam_is_not_treated_as_a_flatpak(self):
        self.assertEqual(self.machine.shell('printf "%s" "$WINSTEAM_FLATPAK"'),
                         "0")

    def test_a_flatpak_override_file_means_nothing_to_a_native_steam(self):
        self.assertEqual(self.machine.gpu_rc("pinned-elsewhere", self.amd), 1)

    def test_one_display_card_settles_it_without_a_compositor(self):
        self.assertSoftware(self.machine.interface(),
                            "the desktop is shown on another GPU")

    def test_a_game_goes_to_the_render_card_by_its_slot(self):
        self.assertEqual(self.machine.gpu_env("amd"),
                         {"DRI_PRIME": mesa_prime(self.amd)})

    def test_hdr_is_listed_and_switching_says_it_cannot(self):
        backend, capable = self.machine.hdr_status()
        result = self.machine.hdr_enable("eDP-1")

        self.assertEqual(backend, "none")
        self.assertEqual(capable, {"eDP-1": True})
        self.assertEqual(result.returncode, 1)
        self.assertIn("No supported way to switch HDR", result.stdout)

    def test_the_runtime_is_the_one_this_build_asks_for(self):
        path = self.machine.script("winsteam-runtime.sh", "path").stdout

        self.assertEqual(
            path.strip(),
            str(self.machine.steam / "steamapps" / "common"
                / "SteamLinuxRuntime_sniper"))


class CpuWithoutAvx2(MachineTestCase):
    """An older CPU: the v3 build would die on its first AVX2 instruction."""

    def describe(self, machine):
        machine.gpu("card0", "8086", "dddd", "0000:00:02.0", "i915", boot=True)
        machine.connector("card0", "LVDS-1")
        machine.no_desktop_tools()
        machine.steam_native()
        machine.build()
        machine.cpu(CPU_FLAGS_V1)

    def test_the_generic_variant_is_chosen(self):
        self.assertEqual(self.machine.variant(), "x86_64")

    def test_the_flag_has_to_be_the_whole_word(self):
        self.machine.cpu(CPU_FLAGS_V1 + " avx2_like_but_not avx512f")

        self.assertEqual(self.machine.variant(), "x86_64")

    def test_a_named_variant_wins_over_the_probe(self):
        self.assertEqual(self.machine.variant(WINSTEAM_VARIANT="x86_64_v3"),
                         "x86_64_v3")

    def test_a_cpu_list_that_cannot_be_read_gets_the_safe_variant(self):
        (self.machine.base / "cpuinfo").unlink()

        self.assertEqual(self.machine.variant(), "x86_64")


class SteamInputController(MachineTestCase):
    """A controller the kernel's Steam driver handles, beside one it does not, with made-up ids."""

    DRIVER = "hid-steam"
    PAD = "0xAAAA/0x0101"
    DOCKED = "0xAAAA/0x0202"
    OTHER = "0xBBBB/0x0303"

    def describe(self, machine):
        machine.gpu("card0", "1002", "eeee", "0000:07:00.0", "amdgpu",
                    boot=True)
        machine.connector("card0", "DP-7")
        machine.no_desktop_tools()
        machine.steam_native()
        machine.build()
        machine.controller("aaaa", "0101", "Receiver", self.DRIVER,
                           interfaces=5)
        machine.controller("bbbb", "0303", "Third-party Pad", "hid-generic")

    def test_it_is_passed_with_a_config_that_ticks_nothing(self):
        value, reason = self.machine.raw_hid()

        self.assertEqual(value, self.PAD)
        self.assertIn("automatic", reason)

    def test_a_config_the_settings_panel_wrote_before_changes_nothing(self):
        self.machine.configure(WINSTEAM_HIDRAW="")

        self.assertEqual(self.machine.raw_hid()[0], self.PAD)

    def test_the_users_own_choice_is_passed_as_well(self):
        self.machine.configure(WINSTEAM_HIDRAW=self.OTHER)

        self.assertEqual(self.machine.raw_hid()[0],
                         f"{self.OTHER},{self.PAD}")

    def test_switched_off_only_the_users_choice_is_left(self):
        self.machine.configure(WINSTEAM_HIDRAW_AUTO="0")
        self.assertEqual(self.machine.raw_hid()[0], "")

        self.machine.configure(WINSTEAM_HIDRAW=self.OTHER)
        self.assertEqual(self.machine.raw_hid()[0], self.OTHER)

    def test_a_product_the_driver_would_bind_is_covered_before_it_arrives(self):
        self.machine.driver_table("hid_steam", ("aaaa", "0101"),
                                  ("aaaa", "0202"))
        self.machine.driver_table("hid_other", ("cccc", "0404"))

        self.assertEqual(self.machine.raw_hid()[0],
                         f"{self.PAD},{self.DOCKED}")

    def test_the_same_controller_on_another_driver_is_left_alone(self):
        """Without the Steam driver for it, the device is unmarked and takes the user's tick."""
        with tempfile.TemporaryDirectory() as tmp:
            machine = Machine(tmp)
            machine.no_desktop_tools()
            machine.steam_native()
            machine.build()
            machine.controller("aaaa", "0101", "Receiver", "hid-generic",
                               interfaces=5)

            value, reason = machine.raw_hid()
            self.assertEqual(value, "")
            self.assertIn("no device handled by", reason)
            self.assertEqual(
                machine.raw_hid(WINSTEAM_HIDRAW=self.PAD)[0], self.PAD)

    def test_the_setting_reaches_every_script_through_the_environment(self):
        self.assertEqual(
            self.machine.shell('printf "%s" "$WINSTEAM_HIDRAW_AUTO"'), "1")
        self.machine.configure(WINSTEAM_HIDRAW_AUTO="0")
        self.assertEqual(
            self.machine.shell('printf "%s" "$WINSTEAM_HIDRAW_AUTO"'), "0")
        self.assertIn("WINSTEAM_HIDRAW_AUTO",
                      self.machine.shell("winsteam_env_dump"))


class FixtureIsolationTests(unittest.TestCase):
    """A fixture describes a machine completely, so nothing from the host leaks into an answer."""

    def test_an_empty_machine_has_no_gpus_outputs_or_desktop(self):
        with tempfile.TemporaryDirectory() as tmp:
            machine = Machine(tmp)
            machine.no_desktop_tools()
            machine.steam_native()
            machine.build()

            self.assertEqual(machine.gpu_rows(), [])
            self.assertEqual(machine.hdr_status(), ("none", {}))
            self.assertEqual(machine.gpu_env("nvidia"), {})
            self.assertEqual(machine.raw_hid()[0], "")
            self.assertIn(str(machine.drm),
                          machine.python("winsteam_gpu.py", "list").stdout)

    def test_the_flatpak_app_is_the_default_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            machine = Machine(tmp)
            machine.steam_flatpak()
            machine.build()

            self.assertEqual(
                machine.shell('printf "%s %s" "$WINSTEAM_FLATPAK" '
                              '"$WINSTEAM_FLATPAK_APP"'),
                f"1 {FLATPAK_APP}")


if __name__ == "__main__":
    unittest.main()
