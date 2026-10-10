import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "winsteam_hid", Path(__file__).parents[1] / "winsteam_hid.py"
)
hid = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hid)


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

    def device(self, directory, hid_id, name=None, descriptor=None):
        lines = [f"HID_ID={hid_id}"]
        if name is not None:
            lines.append(f"HID_NAME={name}")
        return self.add(directory, "\n".join(lines) + "\n", descriptor)


@contextlib.contextmanager
def sysfs():
    with tempfile.TemporaryDirectory() as directory:
        tree = _Sysfs(Path(directory) / "devices")
        with patch.object(hid, "SYS_HID", tree.root):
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
            code = hid.main()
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
                    code = hid.main()
            finally:
                (hidden / "uevent").chmod(0o600)

        self.assertEqual(code, 1)
        self.assertIn(str(hidden), err.getvalue())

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


if __name__ == "__main__":
    unittest.main()
