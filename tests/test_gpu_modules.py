import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import winsteam.gpu as gpu


ICD_D = "usr/share/vulkan/icd.d"
SAYS = '{"ICD": {"library_path": "libGLX_nvidia.so.0", "library_arch": %s}}'
AMD = "0x1002"
AMD_ALT = "0x1022"
NVIDIA = "0x10de"
INTEL = "0x8086"


class DrmFixture:
    """A throwaway /sys/class/drm with real symlinks, since the code resolves card<N>/device."""

    def __init__(self, case):
        self.dir = tempfile.TemporaryDirectory()
        case.addCleanup(self.dir.cleanup)
        self.base = Path(self.dir.name)
        self.root = self.base / "drm"
        self.devices = self.base / "devices"
        self.drivers = self.base / "drivers"
        for path in (self.root, self.devices, self.drivers):
            path.mkdir(parents=True)
        patcher = patch.object(gpu, "DRM", self.root)
        patcher.start()
        case.addCleanup(patcher.stop)
        # No test may reach the real Vulkan ICD directories either.
        self.sysroot = self.base / "sysroot"
        self.sysroot.mkdir()
        path_patcher = patch.object(
            gpu, "Path", lambda p: self.sysroot / str(p).lstrip("/"))
        path_patcher.start()
        case.addCleanup(path_patcher.stop)

    def card(self, name, vendor=AMD, device="0x744c", slot=None,
             driver="amdgpu", boot_vga="0", attach_device=True):
        card = self.root / name
        card.mkdir(parents=True, exist_ok=True)
        if not attach_device:
            return card
        slot = slot or "0000:%02d:00.0" % (len(list(self.devices.iterdir())) + 1)
        node = self.devices / slot
        node.mkdir(exist_ok=True)
        if vendor is not None:
            (node / "vendor").write_text(vendor + "\n")
        if device is not None:
            (node / "device").write_text(device + "\n")
        if boot_vga is not None:
            (node / "boot_vga").write_text(boot_vga + "\n")
        if driver:
            module = self.drivers / driver
            module.mkdir(exist_ok=True)
            link = node / "driver"
            if not link.exists():
                os.symlink(module, link)
        link = card / "device"
        if not link.exists():
            os.symlink(node, link)
        return card

    def connector(self, name, status="connected"):
        path = self.root / name
        path.mkdir(parents=True, exist_ok=True)
        (path / "status").write_text(status + "\n")
        return path

    def icd(self, directory, filename, body="{}"):
        target = self.sysroot / directory.lstrip("/")
        target.mkdir(parents=True, exist_ok=True)
        (target / filename).write_text(body)
        return "/" + directory.lstrip("/") + "/" + filename


class GpuEnumerationTests(unittest.TestCase):
    def setUp(self):
        self.drm = DrmFixture(self)

    def test_a_machine_with_no_drm_directory_has_no_gpus(self):
        with patch.object(gpu, "DRM", self.drm.base / "absent"):
            self.assertEqual(gpu.gpus(), [])

    def test_an_empty_drm_directory_has_no_gpus(self):
        self.assertEqual(gpu.gpus(), [])

    def test_a_single_amd_card_is_described_from_sysfs(self):
        self.drm.card("card0", AMD, "0x744c", "0000:03:00.0", "amdgpu")
        record, = gpu.gpus()
        self.assertEqual(record.card, "card0")
        self.assertEqual(record.vendor, "amd")
        self.assertEqual(record.pci_id, "1002:744c")
        self.assertEqual(record.pci_slot, "0000:03:00.0")
        self.assertEqual(record.driver, "amdgpu")
        self.assertFalse(record.boot_vga)

    def test_known_pci_vendor_ids_map_to_readable_names(self):
        self.drm.card("card0", AMD, slot="0000:01:00.0", driver="amdgpu")
        self.drm.card("card1", AMD_ALT, slot="0000:02:00.0", driver="amdgpu")
        self.drm.card("card2", NVIDIA, slot="0000:03:00.0", driver="nvidia")
        self.drm.card("card3", INTEL, slot="0000:00:02.0", driver="i915")
        self.assertEqual([g.vendor for g in gpu.gpus()],
                         ["amd", "amd", "nvidia", "intel"])

    def test_an_unknown_vendor_id_falls_back_to_the_bare_number(self):
        self.drm.card("card0", "0x1af4", "0x1050", "0000:04:00.0", "virtio_gpu")
        record, = gpu.gpus()
        self.assertEqual(record.vendor, "1af4")
        self.assertEqual(record.pci_id, "1af4:1050")

    def test_vendor_ids_are_matched_regardless_of_case(self):
        self.drm.card("card0", "0X10DE", "0x2B85", "0000:01:00.0", "nvidia")
        record, = gpu.gpus()
        self.assertEqual(record.vendor, "nvidia")

    def test_cards_are_listed_in_numeric_kernel_order(self):
        for index in (2, 10, 0, 1):
            self.drm.card("card%d" % index, AMD, slot="0000:%02d:00.0" % index)
        self.assertEqual([g.card for g in gpu.gpus()],
                         ["card0", "card1", "card2", "card10"])

    def test_connectors_are_not_mistaken_for_cards(self):
        self.drm.card("card0", AMD, slot="0000:03:00.0")
        self.drm.connector("card0-DP-1")
        self.drm.connector("card0-HDMI-A-1", "disconnected")
        self.assertEqual([g.card for g in gpu.gpus()], ["card0"])

    def test_render_and_control_nodes_are_ignored(self):
        # renderD128 and controlD64 sit in the same directory but are not cards.
        self.drm.card("card0", AMD, slot="0000:03:00.0")
        (self.drm.root / "renderD128").mkdir()
        (self.drm.root / "controlD64").mkdir()
        (self.drm.root / "version").write_text("drm 1.1.0\n")
        self.assertEqual([g.card for g in gpu.gpus()], ["card0"])

    def test_a_card_with_no_device_link_is_skipped(self):
        self.drm.card("card0", attach_device=False)
        self.drm.card("card1", NVIDIA, slot="0000:01:00.0", driver="nvidia")
        self.assertEqual([g.card for g in gpu.gpus()], ["card1"])

    def test_a_card_with_no_vendor_attribute_is_skipped(self):
        # Virtual devices such as vkms have no PCI vendor and cannot be steered with DRI_PRIME.
        self.drm.card("card0", vendor=None, device=None, slot="virtual0",
                      driver="vkms")
        self.drm.card("card1", AMD, slot="0000:03:00.0")
        self.assertEqual([g.card for g in gpu.gpus()], ["card1"])

    @unittest.skipIf(os.geteuid() == 0, "root ignores file permissions")
    def test_a_card_whose_vendor_cannot_be_read_is_skipped(self):
        self.drm.card("card0", AMD, slot="0000:01:00.0")
        blocked = self.drm.devices / "0000:01:00.0" / "vendor"
        blocked.chmod(0o000)
        self.addCleanup(blocked.chmod, 0o644)
        self.drm.card("card1", NVIDIA, slot="0000:02:00.0", driver="nvidia")
        self.assertEqual([g.card for g in gpu.gpus()], ["card1"])

    def test_a_card_with_no_device_id_still_reports_its_vendor(self):
        self.drm.card("card0", AMD, device=None, slot="0000:03:00.0")
        record, = gpu.gpus()
        self.assertEqual(record.pci_id, "1002")
        self.assertEqual(record.vendor, "amd")

    def test_an_unbound_card_reports_no_driver(self):
        self.drm.card("card0", AMD, slot="0000:03:00.0", driver=None)
        self.assertEqual(gpu.gpus()[0].driver, "")

    def test_boot_vga_reflects_the_firmware_console_device(self):
        self.drm.card("card0", AMD, slot="0000:01:00.0", boot_vga="1")
        self.drm.card("card1", NVIDIA, slot="0000:02:00.0", driver="nvidia",
                      boot_vga="0")
        self.drm.card("card2", INTEL, slot="0000:00:02.0", driver="i915",
                      boot_vga=None)
        self.assertEqual([g.boot_vga for g in gpu.gpus()],
                         [True, False, False])

    def test_two_cards_sharing_a_vendor_keep_distinct_identities(self):
        self.drm.card("card0", AMD, "0x744c", "0000:03:00.0")
        self.drm.card("card1", AMD, "0x744c", "0000:0a:00.0")
        first, second = gpu.gpus()
        self.assertEqual(first.pci_id, second.pci_id)
        self.assertNotEqual(first.pci_slot, second.pci_slot)
        self.assertNotEqual(gpu.device_key(first), gpu.device_key(second))

    def test_every_record_has_the_full_shape_and_stable_types(self):
        self.drm.card("card0", AMD, slot="0000:01:00.0", boot_vga="1")
        self.drm.card("card1", NVIDIA, slot="0000:02:00.0", driver="nvidia")
        self.drm.card("card2", INTEL, device=None, slot="0000:00:02.0",
                      driver=None)
        for record in gpu.gpus():
            with self.subTest(card=record.card):
                self.assertIsInstance(record, gpu.Gpu)
                self.assertIsInstance(record.boot_vga, bool)
                for key in ("card", "vendor", "pci_id", "pci_slot", "driver"):
                    self.assertIsInstance(getattr(record, key), str)
                self.assertTrue(record.vendor)
                self.assertFalse(record.pci_id.startswith("0x"))
                self.assertFalse(record.vendor.startswith("0x"))

    def test_a_ten_gpu_machine_is_enumerated_without_collisions(self):
        for index in range(10):
            self.drm.card("card%d" % index, AMD, "0x%04x" % (0x7000 + index),
                          "0000:%02x:00.0" % (index + 1))
        records = gpu.gpus()
        self.assertEqual(len(records), 10)
        self.assertEqual(len({g.pci_slot for g in records}), 10)
        self.assertEqual(len({gpu.device_key(g) for g in records}), 10)


class DisplayGpuTests(unittest.TestCase):
    def setUp(self):
        self.drm = DrmFixture(self)

    def test_no_gpus_at_all_means_no_display_gpu(self):
        self.assertIsNone(gpu.display_gpu())

    def test_the_card_owning_a_connected_connector_wins(self):
        self.drm.card("card0", NVIDIA, slot="0000:01:00.0", driver="nvidia")
        self.drm.card("card1", AMD, slot="0000:02:00.0")
        self.drm.connector("card0-DP-1", "disconnected")
        self.drm.connector("card1-DP-1", "connected")
        self.assertEqual(gpu.display_gpu().card, "card1")

    def test_a_machine_with_nothing_plugged_in_falls_back_to_the_first_card(self):
        self.drm.card("card0", NVIDIA, slot="0000:01:00.0", driver="nvidia")
        self.drm.card("card1", AMD, slot="0000:02:00.0")
        self.drm.connector("card0-DP-1", "disconnected")
        self.drm.connector("card1-HDMI-A-1", "disconnected")
        self.assertEqual(gpu.display_gpu().card, "card0")

    def test_a_connector_reporting_unknown_is_not_treated_as_connected(self):
        self.drm.card("card0", NVIDIA, slot="0000:01:00.0", driver="nvidia")
        self.drm.card("card1", AMD, slot="0000:02:00.0")
        self.drm.connector("card1-DP-1", "unknown")
        self.assertEqual(gpu.display_gpu().card, "card0")

    def test_a_connector_with_no_status_file_is_ignored(self):
        self.drm.card("card0", AMD, slot="0000:01:00.0")
        self.drm.card("card1", NVIDIA, slot="0000:02:00.0", driver="nvidia")
        (self.drm.root / "card1-DP-1").mkdir()
        self.assertEqual(gpu.display_gpu().card, "card0")

    def test_a_connector_on_a_card_that_is_not_enumerable_is_skipped(self):
        # A connector can belong to a virtual card with no PCI identity, and the search goes on.
        self.drm.card("card0", vendor=None, device=None, slot="virtual0",
                      driver="vkms")
        self.drm.card("card1", AMD, slot="0000:03:00.0")
        self.drm.connector("card0-Virtual-1", "connected")
        self.drm.connector("card1-DP-1", "connected")
        self.assertEqual(gpu.display_gpu().card, "card1")

    def test_the_result_is_always_one_of_the_enumerated_gpus(self):
        self.drm.card("card0", AMD, slot="0000:01:00.0")
        self.drm.card("card1", NVIDIA, slot="0000:02:00.0", driver="nvidia")
        for status in ("connected", "disconnected", "unknown"):
            with self.subTest(status=status):
                self.drm.connector("card1-DP-1", status)
                self.assertIn(gpu.display_gpu(), gpu.gpus())


class DrivesDisplayTests(unittest.TestCase):
    """Whether the desktop is shown on a GPU; a connected connector alone does not say that."""

    def setUp(self):
        self.drm = DrmFixture(self)
        self.drm.card("card1", AMD, "0x7590", "0000:07:00.0")
        self.drm.card("card2", AMD, "0x13c0", "0000:12:00.0")
        self.drm.card("card3", NVIDIA, "0x2b85", "0000:01:00.0", "nvidia")
        self.drm.connector("card1-DP-1", "connected")
        self.drm.connector("card1-DP-2", "connected")
        self.drm.connector("card1-HDMI-A-1", "disconnected")
        self.drm.connector("card2-HDMI-A-2", "connected")
        self.drm.connector("card3-HDMI-A-3", "connected")

    def compositor(self, *live, source="kde"):
        from winsteam import display

        records = [display.Output(name=name, connected=True, source=source)
                   for name in live]
        # What the kernel alone knows about, which every desktop reports too.
        records.append(display.Output(name="HDMI-A-3", connected=True,
                                      source="drm"))
        patcher = patch.object(display, "outputs", return_value=records)
        patcher.start()
        self.addCleanup(patcher.stop)

    def no_compositor(self):
        from winsteam import display

        patcher = patch.object(display, "outputs",
                               side_effect=OSError("nothing to ask"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_display_module_that_cannot_be_imported_is_not_no_compositor(self):
        # A broken install is an error to see, not a desktop without a compositor.
        import sys
        import winsteam

        self.compositor("DP-1")
        # As in a process that has not imported it: no module and no package attribute for it.
        loaded = winsteam.display
        self.addCleanup(setattr, winsteam, "display", loaded)
        del winsteam.display
        with patch.dict(sys.modules, {"winsteam.display": None}):
            with self.assertRaises(ImportError):
                gpu.compositor_gpus()

    def test_an_error_in_the_display_code_is_not_no_compositor(self):
        from winsteam import display

        with patch.object(display, "outputs",
                          side_effect=RuntimeError("a bug, not an answer")):
            with self.assertRaises(RuntimeError):
                gpu.compositor_gpus()

    def test_an_answer_with_no_output_list_means_no_compositor(self):
        # kscreen-doctor -j printing "outputs": null is a desktop that did not answer.
        from winsteam import display

        with (patch.object(display, "backend", return_value="kde"),
              patch.object(display, "_json", return_value={"outputs": None})):
            with self.assertRaises(TypeError):
                display.outputs()
            self.assertEqual(gpu.compositor_gpus(), [])

    def test_the_card_behind_the_compositors_outputs_drives_the_display(self):
        self.compositor("DP-1", "DP-2")

        self.assertEqual([g.card for g in gpu.compositor_gpus()], ["card1"])
        self.assertIs(gpu.drives_display("0000:07:00.0"), True)
        self.assertIs(gpu.drives_display("card1"), True)

    def test_which_outputs_are_the_desktops_is_display_s_rule(self):
        """compositor_gpus() follows display.desktop_outputs() even when it narrows the list."""
        from winsteam import display

        self.compositor("DP-1", "HDMI-A-2")
        rows = display.outputs()
        with patch.object(display, "desktop_outputs",
                          return_value={"HDMI-A-2"}) as rule:
            self.assertEqual([g.card for g in gpu.compositor_gpus()],
                             ["card2"])
        rule.assert_called_once_with(rows)

    def test_a_desktop_output_with_nothing_connected_names_no_card(self):
        # kscreen lists the empty connectors of the cards it drives as well.
        self.compositor("HDMI-A-1")

        self.assertEqual(gpu.compositor_gpus(), [])

    def test_no_desktop_output_at_all_names_no_card(self):
        from winsteam import display

        self.compositor("DP-1")
        with patch.object(display, "desktop_outputs", return_value=None):
            self.assertEqual(gpu.compositor_gpus(), [])

    def test_a_card_with_something_plugged_in_that_the_desktop_ignores_does_not(self):
        # Three cards have a connected connector; the desktop uses one.
        self.compositor("DP-1", "DP-2")

        self.assertIs(gpu.drives_display("0000:01:00.0"), False)
        self.assertIs(gpu.drives_display("card2"), False)

    def test_a_desktop_spread_over_two_cards_counts_both(self):
        self.compositor("DP-1", "HDMI-A-2")

        self.assertIs(gpu.drives_display("card1"), True)
        self.assertIs(gpu.drives_display("card2"), True)
        self.assertIs(gpu.drives_display("card3"), False)

    def test_a_selector_that_names_no_gpu_cannot_be_told(self):
        self.compositor("DP-1")

        self.assertIsNone(gpu.drives_display("no-such-gpu"))
        self.assertIsNone(gpu.drives_display(""))

    def test_without_a_compositor_several_connected_cards_cannot_be_told(self):
        self.no_compositor()

        self.assertEqual(gpu.compositor_gpus(), [])
        self.assertIsNone(gpu.drives_display("card3"))
        self.assertIsNone(gpu.drives_display("card1"))

    def test_without_a_compositor_a_single_connected_card_is_the_display(self):
        self.no_compositor()
        self.drm.connector("card2-HDMI-A-2", "disconnected")
        self.drm.connector("card3-HDMI-A-3", "disconnected")

        self.assertIs(gpu.drives_display("card1"), True)
        self.assertIs(gpu.drives_display("card3"), False)

    def test_the_command_reports_all_three_answers(self):
        self.compositor("DP-1", "DP-2")

        self.assertEqual(gpu.main(["winsteam-gpu", "drives-display", "card1"]), 0)
        self.assertEqual(gpu.main(["winsteam-gpu", "drives-display", "card3"]), 1)
        self.assertEqual(gpu.main(["winsteam-gpu", "drives-display", "nope"]), 3)
        self.assertEqual(gpu.main(["winsteam-gpu", "drives-display"]), 2)


class ResolveTests(unittest.TestCase):
    def setUp(self):
        self.drm = DrmFixture(self)
        self.drm.card("card0", AMD, "0x1111", "0000:01:00.0", "amdgpu")
        self.drm.card("card1", AMD, "0x2222", "0000:02:00.0", "amdgpu",
                      boot_vga="1")
        self.drm.card("card2", NVIDIA, "0x3333", "0000:03:00.0", "nvidia")
        self.drm.connector("card1-DP-1", "connected")

    def test_nothing_selected_means_change_nothing(self):
        for selector in ("", None, "auto", "default"):
            with self.subTest(selector=selector):
                self.assertIsNone(gpu.resolve(selector))

    def test_an_index_picks_the_card_at_that_position(self):
        rows = gpu.gpus()
        for index, expected in enumerate(rows):
            with self.subTest(index=index):
                self.assertEqual(gpu.resolve(str(index)), expected)

    def test_an_index_past_the_end_matches_nothing(self):
        self.assertIsNone(gpu.resolve("3"))
        self.assertIsNone(gpu.resolve("99"))

    def test_a_card_name_a_pci_id_and_a_slot_all_reach_the_same_gpu(self):
        for record in gpu.gpus():
            with self.subTest(card=record.card):
                self.assertEqual(gpu.resolve(record.card), record)
                self.assertEqual(gpu.resolve(record.pci_slot), record)
                self.assertEqual(gpu.resolve(record.pci_id), record)

    def test_selectors_are_case_insensitive_and_tolerate_stray_whitespace(self):
        expected = gpu.gpus()[2]
        for selector in ("CARD2", " card2 ", "\tcard2\n", "10DE:3333",
                         "0000:03:00.0 "):
            with self.subTest(selector=selector):
                self.assertEqual(gpu.resolve(selector), expected)

    def test_an_unknown_selector_matches_nothing(self):
        for selector in ("card9", "0000:99:00.0", "dead:beef", "gpu",
                         "radeon", "-1", "nvidia0"):
            with self.subTest(selector=selector):
                self.assertIsNone(gpu.resolve(selector))

    def test_a_vendor_with_one_card_resolves_to_it(self):
        self.assertEqual(gpu.resolve("nvidia").card, "card2")

    def test_a_vendor_with_several_cards_prefers_the_one_driving_a_display(self):
        self.assertEqual(gpu.resolve("amd").card, "card1")

    def test_a_vendor_with_no_display_card_falls_back_to_the_first(self):
        (self.drm.root / "card1-DP-1" / "status").write_text("disconnected\n")
        self.assertEqual(gpu.resolve("amd").card, "card0")

    def test_a_vendor_that_is_not_installed_matches_nothing(self):
        self.assertIsNone(gpu.resolve("intel"))

    def test_resolution_is_never_a_fabricated_record(self):
        rows = gpu.gpus()
        for selector in ("0", "1", "2", "card0", "amd", "nvidia",
                         "0000:03:00.0", "1002:1111"):
            with self.subTest(selector=selector):
                self.assertIn(gpu.resolve(selector), rows)

    def test_an_empty_machine_resolves_nothing_at_all(self):
        with patch.object(gpu, "DRM", self.drm.base / "absent"):
            for selector in ("0", "card0", "amd", "nvidia", "0000:01:00.0"):
                with self.subTest(selector=selector):
                    self.assertIsNone(gpu.resolve(selector))


class DeviceIdentityTests(unittest.TestCase):
    def setUp(self):
        self.drm = DrmFixture(self)
        self.drm.card("card0", AMD, "0x1111", "0000:01:00.0", "amdgpu")
        self.drm.card("card1", NVIDIA, "0x2222", "0000:02:00.0", "nvidia")

    def test_no_device_has_no_key(self):
        self.assertEqual(gpu.device_key(None), "")
        self.assertEqual(gpu.device_key(None), "")

    def test_the_slot_is_preferred_because_it_is_unique(self):
        self.assertEqual(
            gpu.device_key(gpu.Gpu(vendor="amd", pci_slot="0000:01:00.0",
                                   card="card0", pci_id="1002:1111")),
            "0000:01:00.0",
        )

    def test_the_key_falls_back_to_the_card_then_the_pci_id(self):
        self.assertEqual(gpu.device_key(gpu.Gpu(vendor="amd", card="card0",
                                                pci_id="1002:1111")), "card0")
        self.assertEqual(gpu.device_key(gpu.Gpu(vendor="amd", card="",
                                                pci_id="1002:1111")),
                         "1002:1111")
        self.assertEqual(gpu.device_key(gpu.Gpu(vendor="", card="")), "")

    def test_every_spelling_of_a_gpu_compares_equal_to_every_other(self):
        for record in gpu.gpus():
            spellings = [record.card, record.pci_slot, record.pci_id]
            for first in spellings:
                for second in spellings:
                    with self.subTest(first=first, second=second):
                        self.assertTrue(gpu.same_device(first, second))

    def test_distinct_gpus_never_compare_equal(self):
        self.assertFalse(gpu.same_device("card0", "card1"))
        self.assertFalse(gpu.same_device("0000:01:00.0", "0000:02:00.0"))
        self.assertFalse(gpu.same_device("amd", "nvidia"))

    def test_comparison_is_symmetric(self):
        selectors = ["card0", "card1", "0000:01:00.0", "amd", "nvidia",
                     "0", "1", "missing", "auto"]
        for first in selectors:
            for second in selectors:
                with self.subTest(first=first, second=second):
                    self.assertEqual(gpu.same_device(first, second),
                                     gpu.same_device(second, first))

    def test_an_unresolvable_selector_never_matches_anything(self):
        for other in ("card0", "card1", "amd", "missing", "auto", ""):
            with self.subTest(other=other):
                self.assertFalse(gpu.same_device("card9", other))


class DeviceLabelTests(unittest.TestCase):
    def test_a_missing_device_is_named_honestly(self):
        self.assertEqual(gpu.device_label(None), "unknown GPU")

    def test_a_label_carries_the_vendor_and_enough_to_tell_cards_apart(self):
        label = gpu.device_label(gpu.Gpu(vendor="amd", card="card1",
                                         pci_id="1002:2222"))
        self.assertTrue(label.startswith("AMD"))
        self.assertIn("card1", label)
        self.assertIn("1002:2222", label)

    def test_a_record_with_only_a_vendor_still_produces_a_label(self):
        self.assertEqual(gpu.device_label(gpu.Gpu(vendor="intel", card="")), "INTEL")

    def test_two_cards_from_one_vendor_get_different_labels(self):
        first = gpu.device_label(gpu.Gpu(vendor="amd", card="card0",
                                         pci_id="1002:1111"))
        second = gpu.device_label(gpu.Gpu(vendor="amd", card="card1",
                                          pci_id="1002:2222"))
        self.assertNotEqual(first, second)


class NvidiaIcdTests(unittest.TestCase):
    def setUp(self):
        self.drm = DrmFixture(self)

    def test_a_machine_with_no_vulkan_directories_has_no_icd(self):
        self.assertIsNone(gpu._nvidia_icd())

    def test_a_vulkan_directory_with_no_nvidia_driver_has_no_icd(self):
        self.drm.icd("usr/share/vulkan/icd.d", "radeon_icd.x86_64.json")
        self.drm.icd("usr/share/vulkan/icd.d", "intel_icd.x86_64.json")
        self.assertIsNone(gpu._nvidia_icd())

    def test_the_distribution_icd_is_found(self):
        expected = self.drm.icd("usr/share/vulkan/icd.d", "nvidia_icd.json")
        self.assertEqual(gpu._nvidia_icd(), str(self.drm.sysroot / expected.lstrip("/")))

    def test_a_locally_installed_icd_is_found_too(self):
        expected = self.drm.icd("etc/vulkan/icd.d", "nvidia_icd.json")
        self.assertEqual(gpu._nvidia_icd(), str(self.drm.sysroot / expected.lstrip("/")))

    def test_a_manually_installed_icd_is_found_too(self):
        expected = self.drm.icd("usr/local/share/vulkan/icd.d",
                                "nvidia_icd.json")
        self.assertEqual(gpu._nvidia_icd(), str(self.drm.sysroot / expected.lstrip("/")))

    def test_every_path_of_the_result_is_a_file_that_exists(self):
        self.drm.icd("usr/share/vulkan/icd.d", "nvidia_icd.i686.json")
        self.drm.icd("usr/share/vulkan/icd.d", "nvidia_icd.x86_64.json")
        with patch.object(gpu, "_machine", return_value="x86_64"):
            found = gpu._nvidia_icd()
        self.assertIsNotNone(found)
        self.assertEqual(len(found.split(":")), 2)
        for part in found.split(":"):
            self.assertTrue(Path(part).is_file())
            self.assertIn("nvidia", Path(part).name)

    def found(self, machine="x86_64"):
        """What is pinned on a machine of this architecture, as paths below the fixture."""
        with patch.object(gpu, "_machine", return_value=machine, create=True):
            found = gpu._nvidia_icd()
        root = str(self.drm.sysroot)
        return found and ":".join(part[len(root):] if part.startswith(root + "/") else part
                                  for part in found.split(":"))

    def test_the_manifest_of_this_machines_architecture_goes_before_the_32_bit_one(self):
        second = self.drm.icd("usr/share/vulkan/icd.d", "nvidia_icd.i686.json")
        first = self.drm.icd("usr/share/vulkan/icd.d", "nvidia_icd.x86_64.json")

        self.assertEqual(self.found(), first + ":" + second)

    def test_a_driver_with_a_manifest_per_architecture_gets_both_pinned(self):
        # A program loads only the driver of its own word size.
        for vendor in ("asahi", "intel", "lvp", "nouveau", "radeon"):
            for arch in ("i686", "x86_64"):
                self.drm.icd(ICD_D, f"{vendor}_icd.{arch}.json")
        second = self.drm.icd(ICD_D, "nvidia_icd.i686.json",
                              '{"ICD": {"library_path": "/usr/lib/libGLX_nvidia.so.0"}}')
        first = self.drm.icd(ICD_D, "nvidia_icd.x86_64.json",
                             '{"ICD": {"library_path": "/usr/lib64/libGLX_nvidia.so.0"}}')

        self.assertEqual(self.found(), first + ":" + second)

    def test_a_manifest_that_says_it_is_32_bit_is_pinned_beside_the_64_bit_one(self):
        for word in ('"32"', "32"):
            with self.subTest(word=word):
                self.drm = DrmFixture(self)
                first = self.drm.icd(ICD_D, "nvidia_icd.json", SAYS % '"64"')
                second = self.drm.icd(ICD_D, "nvidia_icd32.json", SAYS % word)

                self.assertEqual(self.found(), first + ":" + second
                                 if sys.maxsize > 2 ** 32 else second)

    def test_a_plain_manifest_serves_both_word_sizes_and_stays_alone(self):
        self.drm.icd(ICD_D, "nvidia_icd.i686.json")
        self.drm.icd(ICD_D, "nvidia_icd32.json", SAYS % '"32"')
        expected = self.drm.icd(ICD_D, "nvidia_icd.json")

        self.assertEqual(self.found(), expected)

    def test_a_32_bit_name_that_says_it_is_32_bit_is_pinned(self):
        first = self.drm.icd(ICD_D, "nvidia_icd.x86_64.json", SAYS % '"64"')
        second = self.drm.icd(ICD_D, "nvidia_icd.i686.json", SAYS % '"32"')

        self.assertEqual(self.found(), first + ":" + second)

    def test_a_kept_copy_of_a_manifest_is_not_a_manifest(self):
        self.drm.icd(ICD_D, "nvidia_icd.amd64.json.rpmsave")
        self.drm.icd(ICD_D, "nvidia_icd.i386.json.rpmsave")
        second = self.drm.icd(ICD_D, "nvidia_icd.i686.json")
        first = self.drm.icd(ICD_D, "nvidia_icd.x86_64.json")

        self.assertEqual(self.found(), first + ":" + second)

    def test_a_32_bit_name_that_says_it_is_64_bit_is_not_pinned(self):
        first = self.drm.icd(ICD_D, "nvidia_icd.x86_64.json")
        self.drm.icd(ICD_D, "nvidia_icd.i686.json", SAYS % '"64"')

        self.assertEqual(self.found(), first)

    def test_another_machines_manifest_is_never_pinned(self):
        self.drm.icd(ICD_D, "nvidia_icd.aarch64.json")
        self.drm.icd(ICD_D, "nvidia_icd.arm64.json", SAYS % '"32"')
        second = self.drm.icd(ICD_D, "nvidia_icd.i686.json")
        first = self.drm.icd(ICD_D, "nvidia_icd.x86_64.json")

        self.assertEqual(self.found(), first + ":" + second)

    def test_only_a_64_bit_x86_machine_has_a_32_bit_manifest_beside_its_own(self):
        self.drm.icd(ICD_D, "nvidia_icd.aarch64.json")
        self.drm.icd(ICD_D, "nvidia_icd.i686.json")
        self.drm.icd(ICD_D, "nvidia_icd32.json", SAYS % '"32"')

        self.assertEqual(self.found("aarch64"), "/" + ICD_D + "/nvidia_icd.aarch64.json")
        self.assertEqual(self.found("i686"), "/" + ICD_D + "/nvidia_icd.i686.json")

    def test_each_word_size_gets_one_manifest(self):
        for name in ("x86_64", "amd64", "i686", "i586", "i386"):
            self.drm.icd(ICD_D, f"nvidia_icd.{name}.json")

        self.assertEqual(self.found(), "/" + ICD_D + "/nvidia_icd.amd64.json"
                         ":/" + ICD_D + "/nvidia_icd.i386.json")

    def test_a_manifest_that_is_both_this_pythons_and_the_32_bit_one_is_pinned_once(self):
        expected = self.drm.icd(ICD_D, "nvidia_icd.json", SAYS % '"32"')

        with patch.object(gpu, "sys", SimpleNamespace(maxsize=2 ** 31 - 1)):
            self.assertEqual(self.found(), expected)

    def test_the_32_bit_manifest_is_found_in_another_folder(self):
        first = self.drm.icd("etc/vulkan/icd.d", "nvidia_icd.x86_64.json")
        second = self.drm.icd("usr/local/share/vulkan/icd.d", "nvidia_icd.i686.json")

        self.assertEqual(self.found(), first + ":" + second)

    def test_the_32_bit_manifest_beside_the_first_goes_before_another_folders(self):
        self.drm.icd(ICD_D, "nvidia_icd.i686.json")
        first = self.drm.icd("etc/vulkan/icd.d", "nvidia_icd.x86_64.json")
        second = self.drm.icd("etc/vulkan/icd.d", "nvidia_icd.i686.json")

        self.assertEqual(self.found(), first + ":" + second)

    def test_with_none_beside_the_first_the_folders_are_asked_in_their_order(self):
        second = self.drm.icd(ICD_D, "nvidia_icd.i686.json")
        first = self.drm.icd("etc/vulkan/icd.d", "nvidia_icd.x86_64.json")
        self.drm.icd("usr/local/share/vulkan/icd.d", "nvidia_icd.i686.json")

        self.assertEqual(self.found(), first + ":" + second)

    def test_a_manifest_of_another_architecture_alone_is_not_chosen(self):
        for name in ("nvidia_icd.i686.json", "nvidia_icd.i386.json",
                     "nvidia_icd.i586.json", "nvidia_icd.aarch64.json",
                     "nvidia_icd.arm64.json", "nvidia_icd.I686.json"):
            with self.subTest(name=name):
                fixture = DrmFixture(self)
                fixture.icd("usr/share/vulkan/icd.d", name)

                with patch.object(gpu, "_machine", return_value="x86_64", create=True):
                    self.assertIsNone(gpu._nvidia_icd())

    def test_a_manifest_named_for_this_machine_goes_before_a_plain_one(self):
        self.drm.icd("usr/share/vulkan/icd.d", "nvidia_icd.json")
        expected = self.drm.icd("usr/share/vulkan/icd.d", "nvidia_icd.x86_64.json")

        self.assertEqual(self.found(), expected)

    def test_another_spelling_of_this_machines_architecture_counts(self):
        second = self.drm.icd("usr/share/vulkan/icd.d", "nvidia_icd.i686.json")
        expected = self.drm.icd("usr/share/vulkan/icd.d", "nvidia_icd.amd64.json")

        self.assertEqual(self.found(), expected + ":" + second)
        self.assertEqual(self.found("i686"), "/usr/share/vulkan/icd.d/nvidia_icd.i686.json")
        self.assertIsNone(self.found("aarch64"))

    def test_every_spelling_leads_to_its_machine(self):
        for name, machine in (("amd64", "x86_64"), ("arm64", "aarch64"), ("i386", "i686"),
                              ("i486", "i686"), ("i586", "i686"), ("i686", "i686")):
            with self.subTest(name=name):
                self.drm = DrmFixture(self)
                expected = self.drm.icd("usr/share/vulkan/icd.d", f"nvidia_icd.{name}.json")
                self.drm.icd("usr/share/vulkan/icd.d", "nvidia_icd.json")
                self.drm.icd("usr/share/vulkan/icd.d", "nvidia_icd.zz.json")

                self.assertEqual(self.found(machine), expected)

    def test_each_machine_gets_its_own_manifest(self):
        self.drm.icd("usr/share/vulkan/icd.d", "nvidia_icd.x86_64.json")
        self.drm.icd("usr/share/vulkan/icd.d", "nvidia_icd.aarch64.json")
        self.drm.icd("usr/share/vulkan/icd.d", "nvidia_icd.i386.json")

        self.assertEqual(self.found("aarch64"),
                         "/usr/share/vulkan/icd.d/nvidia_icd.aarch64.json")
        self.assertEqual(self.found("i686"), "/usr/share/vulkan/icd.d/nvidia_icd.i386.json")
        self.assertEqual(self.found("x86_64"), "/usr/share/vulkan/icd.d/nvidia_icd.x86_64.json"
                         ":/usr/share/vulkan/icd.d/nvidia_icd.i386.json")

    def test_a_folder_with_only_another_architecture_is_passed_over(self):
        self.drm.icd("usr/share/vulkan/icd.d", "nvidia_icd.i686.json")
        expected = self.drm.icd("etc/vulkan/icd.d", "nvidia_icd.json")

        self.assertEqual(self.found(), expected)

    def test_a_word_inside_a_longer_name_is_not_an_architecture(self):
        for name in ("nvidia_ci686.json", "nvidia_i686x.json", "nvidia_icd.i6860.json"):
            with self.subTest(name=name):
                self.drm = DrmFixture(self)
                expected = self.drm.icd("usr/share/vulkan/icd.d", name)

                self.assertEqual(self.found(), expected)

    def test_a_plain_manifest_that_says_it_is_32_bit_is_not_chosen(self):
        self.drm.icd("usr/share/vulkan/icd.d", "nvidia_icd.json",
                     '{"ICD": {"library_path": "libGLX_nvidia.so.0", "library_arch": "32"}}')

        self.assertEqual(self.found(), None if sys.maxsize > 2 ** 32
                         else "/usr/share/vulkan/icd.d/nvidia_icd.json")

    def test_a_plain_manifest_that_says_it_is_64_bit_is_chosen_on_a_64_bit_machine(self):
        expected = self.drm.icd(
            "usr/share/vulkan/icd.d", "nvidia_icd.json",
            '{"ICD": {"library_path": "libGLX_nvidia.so.0", "library_arch": 64}}')

        self.assertEqual(self.found(), expected if sys.maxsize > 2 ** 32 else None)

    def test_a_manifest_this_user_cannot_read_is_judged_by_its_name(self):
        expected = self.drm.icd("usr/share/vulkan/icd.d", "nvidia_icd.json")
        (self.drm.sysroot / expected.lstrip("/")).chmod(0)

        self.assertEqual(self.found(), expected)

    def test_a_manifest_that_cannot_be_read_as_one_is_judged_by_its_name(self):
        for body in ("not json", "[]", '{"ICD": []}', '{"ICD": {"library_path": "x"}}', "7"):
            with self.subTest(body=body):
                fixture = DrmFixture(self)
                expected = fixture.icd("usr/share/vulkan/icd.d", "nvidia_icd.json", body)

                found = gpu._nvidia_icd()

                self.assertEqual(found, str(fixture.sysroot / expected.lstrip("/")))

    def test_a_vulkan_path_that_is_a_file_rather_than_a_directory_is_skipped(self):
        stray = self.drm.sysroot / "usr/share/vulkan"
        stray.parent.mkdir(parents=True, exist_ok=True)
        stray.write_text("not a directory")
        expected = self.drm.icd("etc/vulkan/icd.d", "nvidia_icd.json")
        self.assertEqual(gpu._nvidia_icd(), str(self.drm.sysroot / expected.lstrip("/")))


class EnvForTests(unittest.TestCase):
    def setUp(self):
        self.drm = DrmFixture(self)
        self.drm.card("card0", AMD, "0x1111", "0000:01:00.0", "amdgpu")
        self.drm.card("card1", NVIDIA, "0x2222", "0000:02:00.0", "nvidia")
        self.drm.card("card2", INTEL, "0x3333", "0000:00:02.0", "i915")

    def test_the_default_imposes_nothing(self):
        for selector in ("", None, "auto", "default"):
            with self.subTest(selector=selector):
                self.assertEqual(gpu.env_for(selector), {})

    def test_an_unresolvable_selector_imposes_nothing(self):
        self.assertEqual(gpu.env_for("card9"), {})
        self.assertEqual(gpu.env_for("nosuchvendor"), {})

    def test_mesa_cards_are_selected_by_their_pci_slot(self):
        # DRI_PRIME=pci-<domain>_<bus>_<dev>_<fn> stays unambiguous when two cards share a vendor.
        self.assertEqual(gpu.env_for("card0"),
                         {"DRI_PRIME": "pci-0000_01_00_0"})
        self.assertEqual(gpu.env_for("card2"),
                         {"DRI_PRIME": "pci-0000_00_02_0"})

    def test_an_nvidia_card_uses_prime_render_offload_rather_than_dri_prime(self):
        env = gpu.env_for("card1")
        self.assertEqual(env["__NV_PRIME_RENDER_OFFLOAD"], "1")
        self.assertEqual(env["__GLX_VENDOR_LIBRARY_NAME"], "nvidia")
        self.assertNotIn("DRI_PRIME", env)

    def test_an_nvidia_card_without_an_installed_icd_still_steers_opengl(self):
        env = gpu.env_for("card1")
        self.assertNotIn("VK_ICD_FILENAMES", env)
        self.assertEqual(env["__NV_PRIME_RENDER_OFFLOAD"], "1")

    def test_an_nvidia_card_pins_the_vulkan_loader_to_the_nvidia_icd(self):
        expected = self.drm.icd("usr/share/vulkan/icd.d", "nvidia_icd.json")
        env = gpu.env_for("card1")
        self.assertEqual(env["VK_ICD_FILENAMES"],
                         str(str(self.drm.sysroot / expected.lstrip("/"))))

    def per_architecture(self):
        """A driver with a manifest per architecture is installed: what a game is pinned to."""
        self.drm.icd(ICD_D, "radeon_icd.i686.json")
        self.drm.icd(ICD_D, "radeon_icd.x86_64.json")
        second = self.drm.icd(ICD_D, "nvidia_icd.i686.json")
        first = self.drm.icd(ICD_D, "nvidia_icd.x86_64.json")
        patcher = patch.object(gpu, "_machine", return_value="x86_64")
        patcher.start()
        self.addCleanup(patcher.stop)
        return ":".join(str(self.drm.sysroot / name.lstrip("/")) for name in (first, second))

    def test_an_nvidia_card_pins_the_manifests_of_both_architectures(self):
        expected = self.per_architecture()

        self.assertEqual(gpu.env_for("card1").get("VK_ICD_FILENAMES"), expected)
        self.assertEqual(gpu.env_for("nvidia").get("VK_ICD_FILENAMES"), expected)
        self.assertEqual(gpu.env_for("card0"), {"DRI_PRIME": "pci-0000_01_00_0"})

    def test_both_manifests_are_printed_as_one_word(self):
        expected = self.per_architecture()
        printed = io.StringIO()

        with contextlib.redirect_stdout(printed):
            self.assertEqual(gpu.main(["winsteam-gpu", "env", "card1"]), 0)

        self.assertEqual(printed.getvalue().split(),
                         ["__NV_PRIME_RENDER_OFFLOAD=1", "__GLX_VENDOR_LIBRARY_NAME=nvidia",
                          "__VK_LAYER_NV_optimus=NVIDIA_only", "VK_ICD_FILENAMES=" + expected])

    def test_a_pin_of_both_manifests_agrees_with_the_nvidia_card_alone(self):
        expected = self.per_architecture()
        elsewhere = "/x/nvidia_icd.x86_64.json:/x/nvidia_icd.i686.json"

        for value in (expected, elsewhere):
            with self.subTest(value=value):
                self.assertTrue(gpu.pin_agrees("card1", "VK_ICD_FILENAMES", value))
                self.assertFalse(gpu.pin_agrees("card0", "VK_ICD_FILENAMES", value))
                self.assertFalse(gpu.pin_agrees("card2", "VK_ICD_FILENAMES", value))

    def test_the_environment_is_always_plain_strings(self):
        for selector in ("card0", "card1", "card2", "0", "1", "2",
                         "amd", "nvidia", "intel", "0000:01:00.0"):
            with self.subTest(selector=selector):
                env = gpu.env_for(selector)
                for key, value in env.items():
                    self.assertIsInstance(key, str)
                    self.assertIsInstance(value, str)
                    self.assertNotIn("\n", value)

    def test_selecting_a_gpu_twice_by_different_names_gives_the_same_env(self):
        for record in gpu.gpus():
            with self.subTest(card=record.card):
                self.assertEqual(gpu.env_for(record.card),
                                 gpu.env_for(record.pci_slot))


class ProfileScriptTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name)
        # The setting is also read from this config file, empty unless a test writes it.
        self.config = self.root / "config"
        import winsteam.env
        self.env = winsteam.env.env
        self.addCleanup(self.env.reload)

    def script(self, **environ):
        with patch.dict(os.environ, {"HOME": str(self.root),
                                     "WINSTEAM_CONFIG": str(self.config),
                                     **environ}, clear=True):
            self.env.reload()
            return gpu.profile_script()

    def test_the_resolved_setting_is_the_one_read(self):
        script = self.root / "profile.sh"
        script.write_text("#!/bin/sh\nexit 0\n")
        script.chmod(0o755)
        with patch.dict(os.environ, {"HOME": str(self.root),
                                     "WINSTEAM_CONFIG": str(self.config)},
                        clear=True):
            self.env.reload()
            with patch.object(self.env, "gpu_tool", str(script), create=True):
                self.assertEqual(gpu.profile_script(), str(script))

    def test_no_helper_configured(self):
        self.assertEqual(self.script(), "")

    def test_an_empty_setting_is_the_same_as_none(self):
        self.assertEqual(self.script(WINSTEAM_GPU_TOOL=""), "")

    def test_a_helper_that_does_not_exist_is_not_offered(self):
        missing = str(self.root / "nope.sh")
        self.assertEqual(self.script(WINSTEAM_GPU_TOOL=missing), "")

    @unittest.skipIf(os.geteuid() == 0, "root can execute anything")
    def test_a_helper_that_is_not_executable_is_not_offered(self):
        script = self.root / "profile.sh"
        script.write_text("#!/bin/sh\n")
        script.chmod(0o644)
        self.assertEqual(self.script(WINSTEAM_GPU_TOOL=str(script)), "")

    def test_an_executable_helper_is_reported(self):
        script = self.root / "profile.sh"
        script.write_text("#!/bin/sh\nexit 0\n")
        script.chmod(0o755)
        self.assertEqual(self.script(WINSTEAM_GPU_TOOL=str(script)), str(script))

    def test_a_helper_named_in_the_config_file_is_reported(self):
        # Where the launch script finds it too; the environment has none.
        script = self.root / "profile.sh"
        script.write_text("#!/bin/sh\nexit 0\n")
        script.chmod(0o755)
        self.config.write_text(f"WINSTEAM_CEF_MODE=gpu\nWINSTEAM_GPU_TOOL={script}\n")
        self.assertEqual(self.script(), str(script))

    def test_the_environment_wins_over_the_config_file(self):
        first, second = self.root / "env.sh", self.root / "file.sh"
        for script in (first, second):
            script.write_text("#!/bin/sh\nexit 0\n")
            script.chmod(0o755)
        self.config.write_text(f"WINSTEAM_GPU_TOOL={second}\n")
        self.assertEqual(self.script(WINSTEAM_GPU_TOOL=str(first)), str(first))



class SeamTests(unittest.TestCase):
    """The tree the hardware is read from can be named, so another machine's tree reads the same."""

    def test_the_tree_can_be_pointed_elsewhere_from_the_environment(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, {"WINSTEAM_SYS_DRM": tmp}):
            self.assertEqual(gpu.drm_root(), Path(tmp))
            self.assertEqual(gpu.describe(), f"no GPUs found in {tmp}")
        with patch.dict(os.environ, {"WINSTEAM_SYS_DRM": ""}):
            self.assertEqual(gpu.drm_root(), gpu.DRM)

    def test_driver_manifest_directories_can_be_named(self):
        with patch.dict(os.environ,
                        {"WINSTEAM_VULKAN_ICD_DIRS": "/one:/two::"}):
            self.assertEqual(gpu.vulkan_icd_dirs(), ("/one", "/two"))
        with patch.dict(os.environ, {"WINSTEAM_VULKAN_ICD_DIRS": ""}):
            self.assertEqual(gpu.vulkan_icd_dirs(), gpu.VULKAN_ICD_DIRS)


class DescribeTests(unittest.TestCase):
    def setUp(self):
        self.drm = DrmFixture(self)

    def test_a_machine_with_no_gpus_says_so(self):
        # The message names the tree that was read, which here is not /sys/class/drm.
        self.assertEqual(gpu.describe(), f"no GPUs found in {gpu.DRM}")
        self.assertNotEqual(gpu.DRM, Path("/sys/class/drm"))

    def test_each_gpu_is_listed_with_the_index_that_selects_it(self):
        self.drm.card("card0", AMD, "0x744c", "0000:03:00.0", "amdgpu")
        self.drm.card("card1", NVIDIA, "0x2b85", "0000:01:00.0", "nvidia",
                      boot_vga="1")
        lines = gpu.describe().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("[0]", lines[0])
        self.assertIn("card0", lines[0])
        self.assertIn("amd", lines[0])
        self.assertIn("1002:744c", lines[0])
        self.assertIn("amdgpu", lines[0])
        self.assertIn("0000:03:00.0", lines[0])
        self.assertIn("[1]", lines[1])
        self.assertIn("nvidia", lines[1])
        self.assertIn("boot", lines[1])

    def test_the_indexes_shown_are_the_ones_resolve_accepts(self):
        for index in range(4):
            self.drm.card("card%d" % index, AMD,
                          slot="0000:%02d:00.0" % (index + 1))
        for index, line in enumerate(gpu.describe().splitlines()):
            with self.subTest(index=index):
                self.assertIn("[%d]" % index, line)
                self.assertIn(gpu.resolve(str(index)).card, line)

    def test_a_card_with_no_driver_bound_is_shown_with_a_placeholder(self):
        self.drm.card("card0", AMD, slot="0000:03:00.0", driver=None)
        self.assertIn("driver=-", gpu.describe())


class ModuleContractTests(unittest.TestCase):
    def test_the_sysfs_root_is_a_redirectable_module_constant(self):
        self.assertEqual(gpu.DRM, Path("/sys/class/drm"))

    def test_the_vendor_table_covers_the_three_desktop_gpu_vendors(self):
        self.assertEqual(
            {gpu.VENDORS[key] for key in gpu.VENDORS},
            {"amd", "nvidia", "intel"},
        )
        for key in gpu.VENDORS:
            self.assertTrue(key.startswith("0x"))
            self.assertEqual(key, key.lower())


if __name__ == "__main__":
    unittest.main()
