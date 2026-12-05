"""Whether this user can open the raw HID nodes of the controllers a session passes to Windows."""
import contextlib
import io
import os
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import winsteam.env
import winsteam.hid as hid
from winsteam import perms

PAD = ("0003:000028DE:00001304", "0x28DE/0x1304")
OTHER_PAD = ("0003:0000045E:000002FD", "0x045E/0x02FD")
KEYBOARD = ("0003:0000046D:0000C31C", "0x046D/0xC31C")
WARNING = ("WARNING: this user cannot open {nodes}, so that controller does not reach "
           "Windows Steam as raw HID")
ADVICE = (
    "this user cannot open {nodes}, so that controller does not reach Windows Steam as raw "
    "HID. The udev rules for game controllers are missing: they come with Steam's own "
    "package, or with one named steam-devices. Install them and plug the controller in again.")


def native():
    """What perms reads of an Env, for a Steam that is not a Flatpak."""
    return SimpleNamespace(flatpak=False, flatpak_app="com.valvesoftware.Steam")


class NodeCase(unittest.TestCase):
    """A device tree and a /dev of its own: no test reads this machine's controllers."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.devices = self.base / "sys" / "devices"
        self.devices.mkdir(parents=True)
        self.dev = self.base / "dev"
        self.dev.mkdir()
        (self.base / "modules.alias").write_text("")
        (self.base / "config").write_text("")
        self.enterContext(patch.dict(os.environ, {
            "WINSTEAM_SYS_HID": str(self.devices), "WINSTEAM_DEV": str(self.dev),
            "WINSTEAM_MODULES_ALIAS": str(self.base / "modules.alias"),
            "WINSTEAM_CONFIG": str(self.base / "config")}))
        for name in ("WINSTEAM_HIDRAW", "WINSTEAM_HIDRAW_AUTO"):
            os.environ.pop(name, None)

    def device(self, entry, hid_id, node=None, mode=0o600, driver=None):
        """One interface of a device, with its raw node and the driver bound to it."""
        folder = self.devices / entry
        folder.mkdir()
        (folder / "uevent").write_text(f"HID_ID={hid_id}\nHID_NAME=Fixture\n")
        if driver:
            os.symlink(f"../../drivers/{driver}", folder / "driver")
        if node:
            (folder / "hidraw" / node).mkdir(parents=True)
            (self.dev / node).write_text("")
            (self.dev / node).chmod(mode)
        return folder

    def controller(self, node="hidraw3", mode=0o000, entry="0003:28DE:1304.0001"):
        return self.device(entry, PAD[0], node, mode, hid.STEAM_INPUT_DRIVER)

    def session_lines(self):
        """What `winsteam_hid.py raw-list` prints for the session script."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = hid.main(["winsteam_hid.py", "raw-list"])
        self.assertEqual(code, 0)
        return out.getvalue().split("\n")

    def unopenable(self, chosen="", auto=True):
        """The nodes the session's line warns about, with these settings."""
        with patch.dict(os.environ, {"WINSTEAM_HIDRAW": chosen,
                                     "WINSTEAM_HIDRAW_AUTO": "1" if auto else "0"}):
            reason = self.session_lines()[1]
        named = re.search(r"WARNING: this user cannot open (.*), so that controller", reason)
        return named.group(1).split(", ") if named else []


class UnopenableNodeTests(NodeCase):

    def test_a_steam_input_controller_whose_node_this_user_cannot_open_is_found(self):
        self.controller()

        self.assertEqual(self.unopenable(), [str(self.dev / "hidraw3")])

    def test_a_node_this_user_can_open_is_not(self):
        self.controller(mode=0o600)

        self.assertEqual(self.unopenable(), [])

    def test_reading_alone_or_writing_alone_is_not_enough(self):
        for mode in (0o400, 0o200):
            with self.subTest(mode=oct(mode)):
                self.setUp()
                self.controller(mode=mode)

                self.assertEqual(self.unopenable(), [str(self.dev / "hidraw3")])

    def test_a_device_that_is_not_passed_on_is_not_asked_about(self):
        self.device("0003:046D:C31C.0002", KEYBOARD[0], "hidraw0", 0o000)

        self.assertEqual(self.unopenable(), [])

    def test_a_device_named_in_the_settings_is_asked_about(self):
        self.device("0003:045E:02FD.0003", OTHER_PAD[0], "hidraw5", 0o000)

        self.assertEqual(self.unopenable(OTHER_PAD[1]), [str(self.dev / "hidraw5")])
        self.assertEqual(self.unopenable(OTHER_PAD[1].lower()), [str(self.dev / "hidraw5")])
        self.assertEqual(self.unopenable(KEYBOARD[1]), [])

    def test_a_product_the_driver_handles_is_asked_about_before_it_is_bound(self):
        (self.base / "modules.alias").write_text(
            "alias hid:b0003g*v000028DEp00001304 hid_steam\n")
        self.device("0003:28DE:1304.0001", PAD[0], "hidraw3", 0o000)

        self.assertEqual(self.unopenable(), [str(self.dev / "hidraw3")])

    def test_with_every_device_passed_only_a_controllers_node_is_expected_to_open(self):
        self.controller()
        self.device("0003:046D:C31C.0002", KEYBOARD[0], "hidraw0", 0o000)

        self.assertEqual(self.unopenable("1"), [str(self.dev / "hidraw3")])

    def test_a_controller_that_is_not_passed_on_is_not_asked_about(self):
        self.controller()

        self.assertEqual(self.unopenable(auto=False), [])

    def test_each_interface_is_asked_about_in_order(self):
        self.controller("hidraw7", 0o000, "0003:28DE:1304.0002")
        self.controller("hidraw4", 0o600, "0003:28DE:1304.0003")
        self.controller("hidraw2", 0o000, "0003:28DE:1304.0001")

        self.assertEqual(self.unopenable(),
                         [str(self.dev / "hidraw2"), str(self.dev / "hidraw7")])

    def test_every_node_an_interface_lists_is_asked_about(self):
        folder = self.controller("hidraw3")
        (folder / "hidraw" / "hidraw4").mkdir()
        (self.dev / "hidraw4").write_text("")
        (self.dev / "hidraw4").chmod(0)

        self.assertEqual(self.unopenable(),
                         [str(self.dev / "hidraw3"), str(self.dev / "hidraw4")])

    def test_an_interface_without_a_raw_node_has_nothing_to_open(self):
        self.device("0003:28DE:1304.0001", PAD[0], None, driver=hid.STEAM_INPUT_DRIVER)

        self.assertEqual(self.unopenable(), [])

    def test_a_node_that_is_gone_from_dev_is_not_reported(self):
        self.controller()
        (self.dev / "hidraw3").unlink()

        self.assertEqual(self.unopenable(), [])

    def test_an_entry_that_names_no_device_is_passed_over(self):
        self.controller()
        broken = self.devices / "0003:0000:0000.0009"
        (broken / "hidraw" / "hidraw9").mkdir(parents=True)
        (broken / "uevent").write_text("HID_NAME=Nothing\n")
        (self.dev / "hidraw9").write_text("")
        (self.dev / "hidraw9").chmod(0)

        self.assertEqual(self.unopenable(), [str(self.dev / "hidraw3")])

    def test_without_a_device_tree_there_is_nothing_to_report(self):
        with patch.dict(os.environ, {"WINSTEAM_SYS_HID": str(self.base / "absent")}):
            self.assertEqual(self.unopenable("1"), [])

    def test_the_nodes_are_looked_for_in_dev_unless_the_tests_say_otherwise(self):
        self.controller()
        del os.environ["WINSTEAM_DEV"]

        self.assertEqual(getattr(hid, "DEV", None), Path("/dev"))
        with patch.object(hid, "DEV", self.dev, create=True):
            self.assertEqual(self.unopenable(), [str(self.dev / "hidraw3")])


class SessionLineTests(NodeCase):
    """`winsteam_hid.py raw-list`, whose second line the session prints."""

    def lines(self):
        return self.session_lines()

    def test_a_node_that_cannot_be_opened_is_a_warning_after_the_reason(self):
        self.controller()

        value, reason, rest = self.lines()

        self.assertEqual((value, rest), (PAD[1], ""))
        self.assertEqual(
            reason, f"{PAD[1]} automatic, handled by hid-steam; "
            + WARNING.format(nodes=self.dev / "hidraw3"))

    def test_several_nodes_are_named_together(self):
        self.controller("hidraw2", 0o000, "0003:28DE:1304.0001")
        self.controller("hidraw7", 0o000, "0003:28DE:1304.0002")

        self.assertTrue(self.lines()[1].endswith(
            WARNING.format(nodes=f"{self.dev / 'hidraw2'}, {self.dev / 'hidraw7'}")))

    def test_with_every_node_open_the_line_is_the_reason_alone(self):
        self.controller(mode=0o600)

        self.assertEqual(self.lines(),
                         [PAD[1], f"{PAD[1]} automatic, handled by hid-steam", ""])

    def test_the_settings_of_the_session_decide_which_nodes_are_asked_about(self):
        self.controller()
        os.environ["WINSTEAM_HIDRAW_AUTO"] = "0"

        self.assertNotIn("WARNING", self.lines()[1])
        (self.base / "config").write_text(f"WINSTEAM_HIDRAW={PAD[1]}\n")
        self.assertIn("WARNING", self.lines()[1])


class NativeCapabilityTests(NodeCase):
    """Without a sandbox, the permission check still says when a controller cannot be opened."""

    def setUp(self):
        super().setUp()
        self.sandbox = self.enterContext(patch.object(
            perms.subprocess, "run", Mock(side_effect=AssertionError("a sandbox was asked"))))

    def test_a_controller_this_user_cannot_open_is_a_missing_capability(self):
        self.controller()

        self.assertEqual(
            perms.missing_capabilities(env=native()),
            [("Controllers (raw HID)", ADVICE.format(nodes=self.dev / "hidraw3"))])

    def test_every_node_is_named(self):
        self.controller("hidraw2", 0o000, "0003:28DE:1304.0001")
        self.controller("hidraw7", 0o000, "0003:28DE:1304.0002")

        found = perms.missing_capabilities(env=native())

        self.assertEqual(
            [advice for _label, advice in found],
            [ADVICE.format(nodes=f"{self.dev / 'hidraw2'}, {self.dev / 'hidraw7'}")])

    def test_a_controller_that_opens_is_nothing_to_report(self):
        self.controller(mode=0o600)

        self.assertEqual(perms.missing_capabilities(env=native()), [])

    def test_the_settings_of_the_session_are_the_ones_read(self):
        self.controller()
        os.environ["WINSTEAM_HIDRAW_AUTO"] = "0"

        self.assertEqual(perms.missing_capabilities(env=native()), [])

    def test_the_verdict_carries_it(self):
        self.controller()

        verdict = perms.sandbox_verdict(SimpleNamespace(
            flatpak=False, flatpak_app="x", steam_root=None, runtime_dir=None, tool_dir=None,
            compat_dir=None, library_roots=[], prefix_root=None))

        self.assertEqual([label for label, _advice in verdict.caps], ["Controllers (raw HID)"])
        self.assertEqual((verdict.failed, verdict.notes), ([], []))

    def test_under_flatpak_the_sandbox_is_asked_instead(self):
        self.controller()
        self.sandbox.side_effect = None
        self.sandbox.return_value = SimpleNamespace(stdout="Y\nY\nY\n", stderr="", returncode=0)

        self.assertEqual(perms.missing_capabilities(
            env=SimpleNamespace(flatpak=True, flatpak_app="com.valvesoftware.Steam")), [])
        self.assertEqual(self.sandbox.call_count, 1)


class NativeReportTests(NodeCase):
    """`winsteam_perms.py` on a Steam that is not a Flatpak."""

    def report(self):
        out = io.StringIO()
        with patch.object(winsteam.env, "env", native()), contextlib.redirect_stdout(out):
            code = perms.main(["winsteam_perms.py"])
        return code, out.getvalue()

    def test_a_controller_that_cannot_be_opened_is_said_and_not_counted_against_the_install(self):
        self.controller()

        self.assertEqual(self.report(), (
            0, "Steam is not a Flatpak here; no overrides are needed.\n"
            "\nControllers (raw HID): " + ADVICE.format(nodes=self.dev / "hidraw3") + "\n"))

    def test_with_nothing_in_the_way_one_line_is_printed(self):
        self.controller(mode=0o600)

        self.assertEqual(
            self.report(), (0, "Steam is not a Flatpak here; no overrides are needed.\n"))
