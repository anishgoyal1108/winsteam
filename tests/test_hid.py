import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import winsteam.hid as hid


# Report descriptors start with a Usage Page item followed by a Usage item.
# 0x05 = one-byte Usage Page, 0x09 = one-byte Usage, 0x06 = two-byte Usage Page.
GAMEPAD = bytes([0x05, 0x01, 0x09, 0x05])
MOUSE = bytes([0x05, 0x01, 0x09, 0x02])
KEYBOARD = bytes([0x05, 0x01, 0x09, 0x06])
JOYSTICK = bytes([0x05, 0x01, 0x09, 0x04])
KEYPAD = bytes([0x05, 0x01, 0x09, 0x07])
CONSUMER = bytes([0x05, 0x0C, 0x09, 0x01])
VENDOR_PAGE = bytes([0x06, 0x00, 0xFF, 0x09, 0x01])


class _Sysfs:
    """A throwaway stand-in for /sys/bus/hid/devices."""

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def add(self, directory, uevent=None, descriptor=None):
        node = self.root / directory
        node.mkdir()
        if uevent is not None:
            (node / "uevent").write_text(uevent)
        if descriptor is not None:
            (node / "report_descriptor").write_bytes(descriptor)
        return node

    def device(self, directory, hid_id, name=None, descriptor=None,
               driver=None):
        lines = [f"HID_ID={hid_id}"]
        if name is not None:
            lines.append(f"HID_NAME={name}")
        node = self.add(directory, "\n".join(lines) + "\n", descriptor)
        if driver is not None:
            self.bind(node, driver)
        return node

    def bind(self, node, driver):
        """What the kernel leaves in a bound device: a link to its driver."""
        os.symlink(f"../../../../bus/hid/drivers/{driver}", node / "driver")

    def module(self, driver, module):
        """The driver's own entry, naming the module it comes from."""
        entry = self.root.parent / "drivers" / driver
        entry.mkdir(parents=True)
        os.symlink(f"../../../../module/{module}", entry / "module")

    @property
    def alias_file(self):
        return self.root.parent / "modules.alias"

    def aliases(self, *lines):
        self.alias_file.write_text("".join(line + "\n" for line in lines))


@contextlib.contextmanager
def sysfs():
    """A device tree of its own, and a module table of its own: without the
    second, a test would read which products this machine's kernel knows."""
    with tempfile.TemporaryDirectory() as directory:
        tree = _Sysfs(Path(directory) / "devices")
        with patch.object(hid, "SYS_HID", tree.root), \
                patch.dict(os.environ,
                           {"WINSTEAM_MODULES_ALIAS": str(tree.alias_file)}):
            os.environ.pop("WINSTEAM_SYS_HID", None)
            yield tree


class ReadTests(unittest.TestCase):
    def test_a_missing_file_yields_the_default(self):
        with tempfile.TemporaryDirectory() as directory:
            absent = Path(directory) / "nothing"

            self.assertEqual(hid.read(absent), "")
            self.assertEqual(hid.read(absent, "fallback"), "fallback")

    def test_surrounding_whitespace_is_stripped(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "value"
            path.write_text("  spread  \n\n")

            self.assertEqual(hid.read(path), "spread")

    def test_undecodable_bytes_do_not_raise(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "value"
            path.write_bytes(b"Xbox \xff\xfe pad")

            self.assertIn("Xbox", hid.read(path))

    def test_a_directory_in_place_of_a_file_yields_the_default(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(hid.read(Path(directory), "fallback"), "fallback")


class ParseUeventTests(unittest.TestCase):
    def test_key_value_pairs_are_recovered(self):
        with sysfs() as tree:
            node = tree.add(
                "node", "HID_ID=0003:0000045E:000002FD\nHID_NAME=Pad\n"
            )

            values = hid.parse_uevent(node)

            self.assertEqual(values["HID_ID"], "0003:0000045E:000002FD")
            self.assertEqual(values["HID_NAME"], "Pad")

    def test_a_value_containing_an_equals_sign_is_kept_whole(self):
        with sysfs() as tree:
            node = tree.add("node", "MODALIAS=hid:b0003g0001v0000045E\nA=b=c\n")

            self.assertEqual(hid.parse_uevent(node)["A"], "b=c")

    def test_a_missing_uevent_file_yields_no_settings(self):
        with sysfs() as tree:
            node = tree.add("node")

            self.assertEqual(hid.parse_uevent(node).get("HID_ID"), None)

    def test_a_repeated_key_keeps_the_last_value(self):
        with sysfs() as tree:
            node = tree.add("node", "HID_NAME=first\nHID_NAME=second\n")

            self.assertEqual(hid.parse_uevent(node)["HID_NAME"], "second")

    def test_blank_and_malformed_lines_do_not_disturb_real_settings(self):
        with sysfs() as tree:
            node = tree.add(
                "node",
                "\nrubbish\nHID_ID=0003:00000001:00000002\n\n   \nmore junk\n",
            )

            self.assertEqual(
                hid.parse_uevent(node)["HID_ID"], "0003:00000001:00000002"
            )


class GuessKindTests(unittest.TestCase):
    def test_each_recognised_usage_maps_to_its_name(self):
        cases = (
            (GAMEPAD, "gamepad"),
            (MOUSE, "mouse"),
            (KEYBOARD, "keyboard"),
            (JOYSTICK, "joystick"),
            (KEYPAD, "keypad"),
            (CONSUMER, "consumer"),
        )
        with sysfs() as tree:
            for index, (descriptor, expected) in enumerate(cases):
                with self.subTest(kind=expected):
                    node = tree.add(f"node{index}", descriptor=descriptor)

                    self.assertEqual(hid.guess_kind(node), expected)

    def test_a_missing_report_descriptor_gives_no_kind(self):
        with sysfs() as tree:
            self.assertEqual(hid.guess_kind(tree.add("node")), "")

    def test_an_empty_report_descriptor_gives_no_kind(self):
        with sysfs() as tree:
            self.assertEqual(
                hid.guess_kind(tree.add("node", descriptor=b"")), ""
            )

    def test_a_vendor_defined_usage_page_gives_no_kind(self):
        with sysfs() as tree:
            node = tree.add("node", descriptor=VENDOR_PAGE)

            self.assertEqual(hid.guess_kind(node), "")

    def test_an_unknown_generic_desktop_usage_gives_no_kind(self):
        with sysfs() as tree:
            # 0x0E is a "system multi-axis controller"; not one of the classes
            # this tool calls out.
            node = tree.add(
                "node", descriptor=bytes([0x05, 0x01, 0x09, 0x0E])
            )

            self.assertEqual(hid.guess_kind(node), "")

    def test_the_top_level_usage_wins_over_nested_control_usages(self):
        with sysfs() as tree:
            # Usage Page (Generic Desktop), Usage (Mouse), Collection
            # (Application), Usage (Pointer) -- the mouse is what matters.
            node = tree.add("node", descriptor=bytes([
                0x05, 0x01, 0x09, 0x02, 0xA1, 0x01, 0x09, 0x01,
            ]))

            self.assertEqual(hid.guess_kind(node), "mouse")

    def test_padding_before_the_usage_page_is_skipped(self):
        with sysfs() as tree:
            node = tree.add(
                "node", descriptor=bytes([0x00, 0x00]) + KEYBOARD
            )

            self.assertEqual(hid.guess_kind(node), "keyboard")


class DevicesTests(unittest.TestCase):
    def test_an_absent_sysfs_tree_yields_an_empty_list(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(hid, "SYS_HID", Path(directory) / "absent"):
                self.assertEqual(hid.devices(), [])

    def test_an_empty_sysfs_tree_yields_an_empty_list(self):
        with sysfs():
            self.assertEqual(hid.devices(), [])

    def test_a_single_device_is_described_from_its_uevent(self):
        with sysfs() as tree:
            tree.device(
                "0003:0000045E:000002FD.0001",
                "0003:0000045E:000002FD",
                "Xbox Wireless Controller",
                GAMEPAD,
            )

            self.assertEqual(hid.devices(), [{
                "vidpid": "0x045E/0x02FD",
                "vendor": "045e",
                "product": "02fd",
                "name": "Xbox Wireless Controller",
                "interfaces": 1,
                "kinds": ["gamepad"],
                "steam_input": False,
            }])

    def test_a_directory_without_a_uevent_is_skipped(self):
        with sysfs() as tree:
            tree.add("0003:0001:0001.0001")

            self.assertEqual(hid.devices(), [])

    def test_a_uevent_without_a_hid_id_is_skipped(self):
        with sysfs() as tree:
            tree.add("node", "HID_NAME=Nameless\nDRIVER=hid-generic\n")

            self.assertEqual(hid.devices(), [])

    def test_malformed_hid_ids_are_skipped(self):
        malformed = (
            "",
            "0003",
            "0003:0000045E",
            "0003:0000045E:000002FD:extra",
            "0003:zzzz:000002FD",
            "0003:0000045E:",
            " 0003:0000045E:000002FD ",
            "0003-0000045E-000002FD",
        )
        with sysfs() as tree:
            for index, value in enumerate(malformed):
                tree.device(f"node{index}", value)

            self.assertEqual(hid.devices(), [])

    def test_a_malformed_neighbour_does_not_hide_a_valid_device(self):
        with sysfs() as tree:
            tree.device("0000:broken", "not-an-id")
            tree.device(
                "0003:0000045E:000002FD.0001",
                "0003:0000045E:000002FD",
                "Xbox Wireless Controller",
                GAMEPAD,
            )

            self.assertEqual(
                [device["vidpid"] for device in hid.devices()],
                ["0x045E/0x02FD"],
            )

    def test_a_plain_file_among_the_devices_is_ignored(self):
        with sysfs() as tree:
            (tree.root / "uevent").write_text("SUBSYSTEM=hid\n")
            tree.device(
                "0003:0000045E:000002FD.0001",
                "0003:0000045E:000002FD",
                "Pad",
                GAMEPAD,
            )

            self.assertEqual(len(hid.devices()), 1)

    @unittest.skipIf(os.geteuid() == 0, "root can read any file")
    def test_an_unreadable_uevent_does_not_stop_the_listing(self):
        with sysfs() as tree:
            blocked = tree.device("0003:0001:0001.0001", "0003:0001:0002")
            (blocked / "uevent").chmod(0o000)
            tree.device(
                "0003:0000045E:000002FD.0001",
                "0003:0000045E:000002FD",
                "Pad",
                GAMEPAD,
            )

            devices = hid.devices()

            self.assertIn("0x045E/0x02FD",
                          [device["vidpid"] for device in devices])

    @unittest.skipIf(os.geteuid() == 0, "root can read any file")
    def test_an_unreadable_report_descriptor_leaves_the_device_listed(self):
        with sysfs() as tree:
            node = tree.device(
                "0003:0000045E:000002FD.0001",
                "0003:0000045E:000002FD",
                "Pad",
                GAMEPAD,
            )
            (node / "report_descriptor").chmod(0o000)

            self.assertEqual(hid.devices(), [{
                "vidpid": "0x045E/0x02FD",
                "vendor": "045e",
                "product": "02fd",
                "name": "Pad",
                "interfaces": 1,
                "kinds": [],
                "steam_input": False,
            }])

    def test_the_directory_name_stands_in_for_a_missing_device_name(self):
        with sysfs() as tree:
            tree.device("0003:0000045E:000002FD.0001", "0003:0000045E:000002FD")

            self.assertEqual(
                hid.devices()[0]["name"], "0003:0000045E:000002FD.0001"
            )

    def test_a_non_ascii_device_name_survives_intact(self):
        name = "Manette sans fil — 日本語 ✓"
        with sysfs() as tree:
            tree.device("0003:0000054C:00000CE6.0001",
                        "0003:0000054C:00000CE6", name, GAMEPAD)

            self.assertEqual(hid.devices()[0]["name"], name)

    def test_an_unknown_vendor_and_product_are_still_reported(self):
        with sysfs() as tree:
            tree.device("0003:0000DEAD:0000BEEF.0001",
                        "0003:0000DEAD:0000BEEF", "Mystery box", GAMEPAD)

            device = hid.devices()[0]

            self.assertEqual(device["vidpid"], "0xDEAD/0xBEEF")
            self.assertEqual(device["vendor"], "dead")
            self.assertEqual(device["product"], "beef")
            self.assertEqual(device["name"], "Mystery box")

    def test_identifiers_wider_than_four_digits_are_not_truncated(self):
        with sysfs() as tree:
            tree.device("node", "0003:00012345:00006789", "Odd", None)

            device = hid.devices()[0]

            self.assertEqual(device["vidpid"], "0x12345/0x6789")
            self.assertEqual(device["vendor"], "12345")
            self.assertEqual(device["product"], "6789")

    def test_hexadecimal_identifiers_are_read_case_insensitively(self):
        with sysfs() as tree:
            tree.device("a", "0003:0000abcd:0000ef01", "Lower", None)
            tree.device("b", "0003:0000ABCD:0000EF01", "Upper", None)

            self.assertEqual(
                [device["vidpid"] for device in hid.devices()],
                ["0xABCD/0xEF01"],
            )

    def test_interfaces_of_one_device_collapse_into_a_single_entry(self):
        with sysfs() as tree:
            for index, descriptor in enumerate(
                (GAMEPAD, KEYBOARD, MOUSE, GAMEPAD, VENDOR_PAGE)
            ):
                tree.device(
                    f"0003:000028DE:00001142.000{index}",
                    "0003:000028DE:00001142",
                    "Steam Controller",
                    descriptor,
                )

            devices = hid.devices()

            self.assertEqual(len(devices), 1)
            self.assertEqual(devices[0]["interfaces"], 5)
            self.assertEqual(
                sorted(devices[0]["kinds"]), ["gamepad", "keyboard", "mouse"]
            )

    def test_a_repeated_kind_is_listed_only_once(self):
        with sysfs() as tree:
            for index in range(3):
                tree.device(f"0003:0001:0001.000{index}",
                            "0003:00000001:00000001", "Puck", GAMEPAD)

            self.assertEqual(hid.devices()[0]["kinds"], ["gamepad"])

    def test_devices_sharing_a_product_id_but_not_a_vendor_stay_separate(self):
        with sysfs() as tree:
            tree.device("a", "0003:00000001:00001142", "One", GAMEPAD)
            tree.device("b", "0003:00000002:00001142", "Two", MOUSE)

            self.assertEqual(
                [device["vidpid"] for device in hid.devices()],
                ["0x0001/0x1142", "0x0002/0x1142"],
            )

    def test_the_listing_is_ordered_by_the_sysfs_device_name(self):
        with sysfs() as tree:
            tree.device("0003:0000000B:00000001.0001",
                        "0003:0000000B:00000001", "Later", None)
            tree.device("0003:0000000A:00000001.0001",
                        "0003:0000000A:00000001", "Earlier", None)

            self.assertEqual(
                [device["name"] for device in hid.devices()],
                ["Earlier", "Later"],
            )

    def test_the_summary_always_adds_up_to_the_devices_on_the_bus(self):
        with sysfs() as tree:
            plan = (
                ("0003:00000001:00000001", GAMEPAD),
                ("0003:00000001:00000001", KEYBOARD),
                ("0003:00000002:00000002", MOUSE),
                ("0003:00000003:00000003", None),
                ("0003:00000003:00000003", CONSUMER),
                ("0003:00000003:00000003", CONSUMER),
            )
            for index, (hid_id, descriptor) in enumerate(plan):
                tree.device(f"node{index:02d}", hid_id, f"Device {index}",
                            descriptor)
            tree.device("node99", "garbage")

            devices = hid.devices()

            self.assertEqual(
                sum(device["interfaces"] for device in devices), len(plan)
            )
            identifiers = [device["vidpid"] for device in devices]
            self.assertEqual(len(identifiers), len(set(identifiers)))
            for device in devices:
                self.assertEqual(
                    len(device["kinds"]), len(set(device["kinds"]))
                )
                self.assertGreaterEqual(device["interfaces"], 1)
                self.assertEqual(
                    device["vidpid"],
                    f"0x{device['vendor'].upper()}/"
                    f"0x{device['product'].upper()}",
                )


class MainTests(unittest.TestCase):
    def _run(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(hid.sys, "argv", argv), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = hid.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_the_json_form_reproduces_the_device_listing(self):
        with sysfs() as tree:
            tree.device("0003:0000045E:000002FD.0001",
                        "0003:0000045E:000002FD", "Xbox Wireless Controller",
                        GAMEPAD)
            tree.device("0003:0000045E:000002FD.0002",
                        "0003:0000045E:000002FD", "Xbox Wireless Controller",
                        MOUSE)

            code, out, _ = self._run(["winsteam_hid.py", "--json"])

            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out), hid.devices())

    def test_the_json_form_is_valid_when_nothing_is_attached(self):
        # Still valid JSON, and the same "nothing here" status the human form
        # reports, so a caller can tell an empty bus from a listing.
        with sysfs():
            code, out, _ = self._run(["winsteam_hid.py", "--json"])

            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out), [])

    def test_the_human_listing_shows_what_a_user_has_to_pick_from(self):
        with sysfs() as tree:
            tree.device("0003:000028DE:00001142.0001",
                        "0003:000028DE:00001142", "Steam Controller", GAMEPAD)

            code, out, _ = self._run(["winsteam_hid.py"])

            self.assertEqual(code, 0)
            self.assertIn("0x28DE/0x1142", out)
            self.assertIn("gamepad", out)
            self.assertIn("Steam Controller", out)

    def test_a_device_with_no_recognised_kind_still_appears(self):
        with sysfs() as tree:
            tree.device("0003:0000DEAD:0000BEEF.0001",
                        "0003:0000DEAD:0000BEEF", "Mystery box", VENDOR_PAGE)

            code, out, _ = self._run(["winsteam_hid.py"])

            self.assertEqual(code, 0)
            self.assertIn("0xDEAD/0xBEEF", out)
            self.assertIn("Mystery box", out)

    def test_a_very_long_name_does_not_break_the_listing(self):
        name = "A" * 200
        with sysfs() as tree:
            tree.device("0003:0000DEAD:0000BEEF.0001",
                        "0003:0000DEAD:0000BEEF", name, GAMEPAD)

            code, out, _ = self._run(["winsteam_hid.py"])

            self.assertEqual(code, 0)
            self.assertEqual(len(out.splitlines()[1].rstrip()), 92)

    def test_an_empty_bus_is_explained_rather_than_printed_as_a_table(self):
        with sysfs():
            code, out, _ = self._run(["winsteam_hid.py"])

            self.assertEqual(code, 1)
            self.assertIn("no HID devices found", out)
            self.assertNotIn("VID/PID", out)


class UnreadableDeviceTests(unittest.TestCase):
    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0,
                     "permission bits do not restrict root")
    def test_a_device_that_cannot_be_read_is_said_out_loud(self):
        with sysfs() as tree:
            tree.device("0003:000028DE:00001142.0001",
                        "0003:000028DE:00001142", "Steam Controller")
            hidden = tree.device("0003:000028DE:00001142.0002",
                                 "0003:000028DE:00001142", "Hidden")
            (hidden / "uevent").chmod(0o000)
            try:
                found, unreadable = hid.scan()
            finally:
                (hidden / "uevent").chmod(0o600)

            self.assertEqual([d["vidpid"] for d in found], ["0x28DE/0x1142"])
            self.assertEqual(unreadable, [hidden])

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0,
                     "permission bits do not restrict root")
    def test_the_listing_says_which_device_it_could_not_read(self):
        with sysfs() as tree:
            hidden = tree.device("0003:000028DE:00001142.0001",
                                 "0003:000028DE:00001142", "Hidden")
            (hidden / "uevent").chmod(0o000)
            try:
                with patch.object(hid.sys, "argv", ["winsteam_hid.py"]), \
                        patch("sys.stdout", io.StringIO()), \
                        patch("sys.stderr", io.StringIO()) as err:
                    code = hid.main(["winsteam_hid.py"])
            finally:
                (hidden / "uevent").chmod(0o600)

        self.assertEqual(code, 1)
        self.assertIn(f"  warning: {hidden} could not be read, so it is not "
                      "listed\n", err.getvalue())

    def test_a_device_with_no_uevent_at_all_is_still_just_skipped(self):
        with sysfs() as tree:
            tree.add("empty")

            self.assertEqual(hid.scan(), ([], []))


class UeventShapeTests(unittest.TestCase):
    def test_a_line_that_is_not_a_setting_is_not_stored_as_one(self):
        with sysfs() as tree:
            node = tree.add("node", "\nrubbish\n   \nHID_NAME=Pad\n=orphan\n")

            values = hid.parse_uevent(node)

            self.assertEqual(values, {"HID_NAME": "Pad"})


class HidRootTests(unittest.TestCase):
    def test_the_device_tree_can_be_pointed_somewhere_else(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"WINSTEAM_SYS_HID": directory}):
                self.assertEqual(hid.hid_root(), Path(directory))

    def test_without_an_override_the_kernel_location_is_used(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WINSTEAM_SYS_HID", None)

            self.assertEqual(hid.hid_root(), hid.SYS_HID)

    def test_an_override_is_what_the_listing_reads(self):
        with sysfs() as tree:
            tree.device("0003:000028DE:00001142.0001",
                        "0003:000028DE:00001142", "Steam Controller")
            elsewhere = tree.root

        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ,
                            {"WINSTEAM_SYS_HID": str(elsewhere)}), \
                    patch.object(hid, "SYS_HID", Path(directory)):
                self.assertEqual(hid.hid_root(), elsewhere)


# Made-up devices throughout: the rule under test is "whatever the driver
# handles", and a fixture carrying a real controller's ids would pass just as
# well against a rule that listed them.
PAD = ("0003:0000ABCD:00001001.0001", "0003:0000ABCD:00001001")
PAD_TAG = "0xABCD/0x1001"
OTHER = ("0003:00001111:00002222.0003", "0003:00001111:00002222")
OTHER_TAG = "0x1111/0x2222"


class SteamInputDeviceTests(unittest.TestCase):
    def test_a_device_the_steam_driver_is_bound_to_is_marked(self):
        with sysfs() as tree:
            tree.device(*PAD, "Some Pad", driver=hid.STEAM_INPUT_DRIVER)

            self.assertTrue(hid.devices()[0]["steam_input"])

    def test_a_device_bound_to_another_driver_is_not(self):
        with sysfs() as tree:
            tree.device(*PAD, "Some Pad", driver="hid-generic")

            self.assertFalse(hid.devices()[0]["steam_input"])

    def test_a_device_with_no_driver_at_all_is_not(self):
        with sysfs() as tree:
            tree.device(*PAD, "Some Pad")

            self.assertFalse(hid.devices()[0]["steam_input"])

    def test_one_bound_interface_marks_the_whole_device(self):
        with sysfs() as tree:
            tree.device(PAD[0], PAD[1], "Some Pad", driver="hid-generic")
            tree.device("0003:0000ABCD:00001001.0002", PAD[1], "Some Pad",
                        driver=hid.STEAM_INPUT_DRIVER)

            (device,) = hid.devices()
            self.assertEqual(device["interfaces"], 2)
            self.assertTrue(device["steam_input"])

    def test_a_driver_whose_name_merely_starts_the_same_does_not_count(self):
        with sysfs() as tree:
            tree.device(*PAD, "Some Pad",
                        driver=hid.STEAM_INPUT_DRIVER + "-deck")

            self.assertFalse(hid.devices()[0]["steam_input"])

    def test_the_human_listing_marks_it(self):
        with sysfs() as tree:
            tree.device(*PAD, "Some Pad", driver=hid.STEAM_INPUT_DRIVER)
            tree.device(*OTHER, "Other Pad", driver="hid-generic")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                hid.main(["winsteam_hid.py"])

        rows = {line.split()[0]: line for line in out.getvalue().splitlines()
                if line.startswith("0x")}
        self.assertIn("[Steam Input]", rows[PAD_TAG])
        self.assertNotIn("[Steam Input]", rows[OTHER_TAG])


class DriverProductsTests(unittest.TestCase):
    MODULE = hid.STEAM_INPUT_DRIVER.replace("-", "_")

    def test_the_products_of_the_drivers_module_are_read(self):
        with sysfs() as tree:
            tree.aliases(
                f"alias hid:b0003g*v0000ABCDp00001001 {self.MODULE}",
                f"alias hid:b0005g*v0000ABCDp00001002 {self.MODULE}",
                "alias hid:b0003g*v00001111p00002222 hid_other",
                "alias usb:v1111p2222d*dc*dsc*dp*ic*isc*ip*in* " + self.MODULE,
            )

            self.assertEqual(hid.driver_products(),
                             ["0xABCD/0x1001", "0xABCD/0x1002"])

    def test_a_wildcard_names_no_product(self):
        with sysfs() as tree:
            tree.aliases(f"alias hid:b0003g*v0000ABCDp* {self.MODULE}",
                         f"alias hid:b0003g*v*p* {self.MODULE}")

            self.assertEqual(hid.driver_products(), [])

    def test_a_product_listed_twice_is_reported_once(self):
        with sysfs() as tree:
            tree.aliases(f"alias hid:b0003g*v0000ABCDp00001001 {self.MODULE}",
                         f"alias hid:b0005g*v0000ABCDp00001001 {self.MODULE}")

            self.assertEqual(hid.driver_products(), [PAD_TAG])

    def test_no_table_means_no_products(self):
        with sysfs():
            self.assertEqual(hid.driver_products(), [])

    def test_the_module_name_is_the_one_the_kernel_gives_the_driver(self):
        with sysfs() as tree:
            tree.module(hid.STEAM_INPUT_DRIVER, "renamed_module")
            tree.aliases(
                "alias hid:b0003g*v0000ABCDp00001001 renamed_module",
                f"alias hid:b0003g*v00001111p00002222 {self.MODULE}")

            self.assertEqual(hid.driver_products(), [PAD_TAG])

    def test_the_table_location_follows_the_running_kernel(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WINSTEAM_MODULES_ALIAS", None)

            self.assertEqual(
                hid.modules_alias_path(),
                Path("/lib/modules") / os.uname().release / "modules.alias")


class RecordTypeTests(unittest.TestCase):
    """HidDevice and RawHidAnswer are the shapes scan() and raw_hid() build,
    which the --json output and Settings read."""

    def assertShape(self, record, kind):
        from typing import get_args, get_origin, get_type_hints

        hints = get_type_hints(kind)
        self.assertEqual(set(record), set(hints))
        for key, hint in hints.items():
            with self.subTest(key=key):
                self.assertIsInstance(record[key], get_origin(hint) or hint)
                for item in (record[key] if get_origin(hint) is list else ()):
                    self.assertIsInstance(item, get_args(hint)[0])

    def test_a_device_record_is_a_hid_device(self):
        with sysfs() as tree:
            tree.device(*PAD, "Some Pad", GAMEPAD,
                        driver=hid.STEAM_INPUT_DRIVER)
            found, unreadable = hid.scan()

        self.assertEqual(unreadable, [])
        self.assertShape(found[0], hid.HidDevice)

    def test_a_raw_hid_answer_is_a_raw_hid_answer(self):
        with sysfs() as tree:
            tree.device(*PAD, "Some Pad", driver=hid.STEAM_INPUT_DRIVER)
            for explicit, auto in (("", True), ("1", True), ("", False)):
                with self.subTest(explicit=explicit, auto=auto):
                    self.assertShape(hid.raw_hid(explicit, auto),
                                     hid.RawHidAnswer)


class RawHidTests(unittest.TestCase):
    MODULE = DriverProductsTests.MODULE

    def test_nothing_plugged_in_and_nothing_chosen_passes_nothing(self):
        with sysfs():
            answer = hid.raw_hid("", True)

        self.assertEqual(hid.raw_hid_value(answer), "")
        self.assertIn("no device handled by", hid.raw_hid_reason(answer))

    def test_a_steam_input_device_is_passed_with_nothing_chosen(self):
        with sysfs() as tree:
            tree.device(*PAD, "Some Pad", driver=hid.STEAM_INPUT_DRIVER)
            tree.device(*OTHER, "Other Pad", driver="hid-generic")
            answer = hid.raw_hid("", True)

        self.assertEqual(hid.raw_hid_value(answer), PAD_TAG)
        self.assertEqual(answer["bound"], [PAD_TAG])
        self.assertIn(f"{PAD_TAG} automatic", hid.raw_hid_reason(answer))

    def test_switched_off_only_the_users_list_is_passed(self):
        with sysfs() as tree:
            tree.device(*PAD, "Some Pad", driver=hid.STEAM_INPUT_DRIVER)
            tree.aliases(f"alias hid:b0003g*v0000ABCDp00001002 {self.MODULE}")
            empty = hid.raw_hid("", False)
            chosen = hid.raw_hid(OTHER_TAG, False)

        self.assertEqual(hid.raw_hid_value(empty), "")
        self.assertEqual(hid.raw_hid_value(chosen), OTHER_TAG)
        self.assertIn("WINSTEAM_HIDRAW_AUTO=0", hid.raw_hid_reason(empty))

    def test_the_users_list_comes_first_and_is_kept_as_written(self):
        with sysfs() as tree:
            tree.device(*PAD, "Some Pad", driver=hid.STEAM_INPUT_DRIVER)
            answer = hid.raw_hid(f" {OTHER_TAG} , ,{OTHER_TAG}", True)

        self.assertEqual(hid.raw_hid_value(answer), f"{OTHER_TAG},{PAD_TAG}")

    def test_a_device_the_user_also_chose_is_not_repeated(self):
        with sysfs() as tree:
            tree.device(*PAD, "Some Pad", driver=hid.STEAM_INPUT_DRIVER)
            tree.aliases(f"alias hid:b0003g*v0000ABCDp00001001 {self.MODULE}")
            answer = hid.raw_hid(PAD_TAG.lower(), True)

        self.assertEqual(hid.raw_hid_value(answer), PAD_TAG.lower())
        self.assertEqual(answer["bound"], [])
        self.assertEqual(answer["known"], [])

    def test_every_device_stays_every_device(self):
        with sysfs() as tree:
            tree.device(*PAD, "Some Pad", driver=hid.STEAM_INPUT_DRIVER)
            answer = hid.raw_hid(f"{OTHER_TAG},1", True)

        self.assertEqual(hid.raw_hid_value(answer), "1")
        self.assertEqual(hid.raw_hid_reason(answer),
                         "every HID device, as configured")

    def test_products_the_driver_would_bind_follow_the_ones_plugged_in(self):
        """A controller plugged in after the session started is judged
        against the list the session started with."""
        with sysfs() as tree:
            tree.device(*PAD, "Some Pad", driver=hid.STEAM_INPUT_DRIVER)
            tree.aliases(
                f"alias hid:b0003g*v0000ABCDp00001001 {self.MODULE}",
                f"alias hid:b0003g*v0000ABCDp00001002 {self.MODULE}",
                f"alias hid:b0005g*v0000ABCDp00001003 {self.MODULE}")
            answer = hid.raw_hid("", True)

        self.assertEqual(hid.raw_hid_value(answer),
                         f"{PAD_TAG},0xABCD/0x1002,0xABCD/0x1003")
        self.assertEqual(answer["known"], ["0xABCD/0x1002", "0xABCD/0x1003"])
        self.assertIn("2 more", hid.raw_hid_reason(answer))

    def test_every_entry_has_the_shape_wine_looks_for(self):
        """Wine formats a device as 0x%04X/0x%04X and searches the list for
        that text, so any other spelling matches nothing."""
        with sysfs() as tree:
            tree.device("0003:000000AB:0000000C.0001",
                        "0003:000000AB:0000000C", "Short Ids",
                        driver=hid.STEAM_INPUT_DRIVER)
            tree.aliases(f"alias hid:b0003g*v000000ABp0000000D {self.MODULE}")
            answer = hid.raw_hid("", True)

        self.assertEqual(hid.raw_hid_value(answer),
                         "0x00AB/0x000C,0x00AB/0x000D")

    def test_a_list_wine_would_ignore_gives_up_unplugged_products_first(self):
        """Wine's buffer is 1024 characters and a longer value is not cut
        short but dropped whole, taking the plugged-in controller with it."""
        with sysfs() as tree:
            tree.device(*PAD, "Some Pad", driver=hid.STEAM_INPUT_DRIVER)
            tree.aliases(*(
                f"alias hid:b0003g*v0000ABCDp0000{n:04X} {self.MODULE}"
                for n in range(0x2000, 0x2000 + 200)))
            answer = hid.raw_hid(OTHER_TAG, True)

        value = hid.raw_hid_value(answer)
        self.assertLessEqual(len(value), hid.RAW_LIST_LIMIT)
        self.assertTrue(value.startswith(f"{OTHER_TAG},{PAD_TAG},"))
        self.assertEqual(len(answer["known"]) + len(answer["dropped"]), 200)
        self.assertGreater(len(answer["dropped"]), 100)
        self.assertIn("left out", hid.raw_hid_reason(answer))
        self.assertNotIn("TOO LONG", hid.raw_hid_reason(answer))

    def test_a_users_list_that_is_itself_too_long_is_said_out_loud(self):
        with sysfs():
            answer = hid.raw_hid(
                ",".join(f"0x1111/0x{n:04X}" for n in range(100)), True)

        self.assertIn("TOO LONG", hid.raw_hid_reason(answer))


class RawListCommandTests(unittest.TestCase):
    """`winsteam_hid.py raw-list`, which the session script runs."""

    def _run(self, **settings):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config"
            config.write_text(settings.pop("config", ""))
            environment = {"WINSTEAM_CONFIG": str(config), **settings}
            with patch.dict(os.environ, environment), \
                    contextlib.redirect_stdout(out):
                for name in ("WINSTEAM_HIDRAW", "WINSTEAM_HIDRAW_AUTO"):
                    if name not in settings:
                        os.environ.pop(name, None)
                code = hid.main(["winsteam_hid.py", "raw-list"])
        return code, out.getvalue().split("\n")

    def test_the_value_is_the_first_line_and_the_reason_the_second(self):
        with sysfs() as tree:
            tree.device(*PAD, "Some Pad", driver=hid.STEAM_INPUT_DRIVER)
            code, lines = self._run()

        self.assertEqual(code, 0)
        self.assertEqual(lines[0], PAD_TAG)
        self.assertIn("automatic", lines[1])
        self.assertEqual(lines[2:], [""])

    def test_nothing_to_pass_is_an_empty_first_line_not_a_failure(self):
        with sysfs():
            code, lines = self._run()

        self.assertEqual(code, 0)
        self.assertEqual(lines[0], "")
        self.assertTrue(lines[1])

    def test_a_config_as_the_settings_panel_wrote_it_still_gets_the_device(self):
        """The panel writes WINSTEAM_HIDRAW= for nothing ticked. That line,
        with no automatic switch beside it, is every existing config."""
        with sysfs() as tree:
            tree.device(*PAD, "Some Pad", driver=hid.STEAM_INPUT_DRIVER)
            _, lines = self._run(config="WINSTEAM_HIDRAW=\n")

        self.assertEqual(lines[0], PAD_TAG)

    def test_the_switch_is_read_from_the_config_file(self):
        with sysfs() as tree:
            tree.device(*PAD, "Some Pad", driver=hid.STEAM_INPUT_DRIVER)
            _, lines = self._run(
                config=f"WINSTEAM_HIDRAW={OTHER_TAG}\nWINSTEAM_HIDRAW_AUTO=0\n")

        self.assertEqual(lines[0], OTHER_TAG)

    def test_the_environment_wins_over_the_config_file(self):
        with sysfs() as tree:
            tree.device(*PAD, "Some Pad", driver=hid.STEAM_INPUT_DRIVER)
            _, off = self._run(config="WINSTEAM_HIDRAW_AUTO=1\n",
                               WINSTEAM_HIDRAW_AUTO="0")
            _, on = self._run(config="WINSTEAM_HIDRAW_AUTO=0\n",
                              WINSTEAM_HIDRAW_AUTO="1", WINSTEAM_HIDRAW="")

        self.assertEqual(off[0], "")
        self.assertEqual(on[0], PAD_TAG)

    def test_an_empty_variable_does_not_hide_the_config_file(self):
        """winsteam-env.sh takes the file's value over an empty variable,
        and a second reader that did not would disagree with it."""
        with sysfs() as tree:
            tree.device(*PAD, "Some Pad", driver=hid.STEAM_INPUT_DRIVER)
            _, lines = self._run(
                config=f"WINSTEAM_HIDRAW={OTHER_TAG}\nWINSTEAM_HIDRAW_AUTO=0\n",
                WINSTEAM_HIDRAW="", WINSTEAM_HIDRAW_AUTO="")

        self.assertEqual(lines[0], OTHER_TAG)

    def test_only_a_plain_zero_switches_it_off(self):
        with sysfs() as tree:
            tree.device(*PAD, "Some Pad", driver=hid.STEAM_INPUT_DRIVER)
            for value in ("", "1", "yes", "00"):
                with self.subTest(value=value):
                    _, lines = self._run(WINSTEAM_HIDRAW_AUTO=value)
                    self.assertEqual(lines[0], PAD_TAG)


if __name__ == "__main__":
    unittest.main()
