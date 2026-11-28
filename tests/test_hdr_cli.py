import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import winsteam.display as display
import winsteam.gpu as gpu


import winsteam_hdr as hdr


def base_block(extension_count=1):
    block = bytearray(128)
    block[0:8] = bytes([0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x00])
    block[126] = extension_count
    block[127] = (-sum(block[:127])) & 0xFF
    return bytes(block)


def cta_block(payload=b""):
    block = bytearray(128)
    block[0] = 0x02
    block[1] = 0x03
    block[2] = 4 + len(payload)
    block[4:4 + len(payload)] = payload
    block[127] = (-sum(block[:127])) & 0xFF
    return bytes(block)


def hdr_edid(eotf=0x0E):
    """An EDID whose CTA extension advertises the given transfer functions."""
    metadata = bytes([(7 << 5) | 3, 0x06, eotf, 0x01])
    return base_block() + cta_block(metadata)


SDR_EDID = base_block() + cta_block(bytes([(1 << 5) | 3, 0x09, 0x7F, 0x07]))


def completed(stdout="", stderr="", returncode=0):
    return subprocess.CompletedProcess(args=[], returncode=returncode,
                                       stdout=stdout, stderr=stderr)


class HdrCliTestCase(unittest.TestCase):
    """Drives the script end to end against a fake desktop and a fake sysfs."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.drm = Path(self.dir.name)
        patcher = patch.object(gpu, "DRM", self.drm)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.calls = []
        self.control_result = completed()
        self.kscreen_outputs = []
        self.tools = {"kscreen-doctor"}
        self.env = {"XDG_CURRENT_DESKTOP": "KDE"}

    def connector(self, name, status="connected", edid=None):
        path = self.drm / name
        path.mkdir(parents=True, exist_ok=True)
        (path / "status").write_text(status + "\n")
        if edid is not None:
            (path / "edid").write_bytes(edid)

    def run_command(self, *args):
        def which(name, *rest, **kwargs):
            return "/usr/bin/" + name if name in self.tools else None

        def run(cmd, **kwargs):
            self.calls.append(list(cmd))
            if list(cmd) == ["kscreen-doctor", "-j"]:
                return completed(json.dumps({"outputs": self.kscreen_outputs}))
            return self.control_result

        buffer, errors = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, self.env, clear=True), \
                patch("shutil.which", side_effect=which), \
                patch.object(display.subprocess, "run", side_effect=run), \
                patch.object(sys, "argv", ["winsteam_hdr.py", *args]), \
                contextlib.redirect_stdout(buffer), \
                contextlib.redirect_stderr(errors):
            code = hdr.main(["winsteam_hdr.py", *args])
        self.err = errors.getvalue()
        return code, buffer.getvalue()

    @property
    def control_calls(self):
        return [c for c in self.calls if c != ["kscreen-doctor", "-j"]]


class UsageTests(HdrCliTestCase):
    def test_no_arguments_prints_usage_and_fails(self):
        code, out = self.run_command()
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("winsteam_hdr.py", self.err)
        self.assertEqual(self.calls, [])

    def test_an_unknown_action_prints_usage_and_fails(self):
        for action in ("toggle", "on", "ENABLE", "off", ""):
            with self.subTest(action=action):
                self.calls = []
                code, out = self.run_command(action)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertIn("winsteam_hdr.py", self.err)
                self.assertEqual(self.calls, [])

    def test_an_action_with_no_output_names_is_refused(self):
        for argument in ((), ("",), (" ",), (",",), (" , , ",)):
            with self.subTest(argument=argument):
                self.calls = []
                code, out = self.run_command("enable", *argument)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertIn("no outputs given", self.err)
                self.assertEqual(self.control_calls, [])


class StatusTests(HdrCliTestCase):
    def test_status_reports_the_backend_and_succeeds(self):
        self.connector("card0-DP-1", "connected", hdr_edid())
        self.kscreen_outputs = [{"name": "DP-1", "enabled": True, "hdr": True,
                                 "wideColorGamut": True}]
        code, out = self.run_command("status")
        self.assertEqual(code, 0)
        self.assertIn("compositor backend: kde", out)
        self.assertIn("DP-1", out)
        self.assertIn("hdr-capable=yes", out)
        self.assertIn("hdr on", out)

    def test_status_changes_nothing(self):
        self.connector("card0-DP-1", "connected", hdr_edid())
        self.run_command("status")
        self.assertEqual(self.control_calls, [])

    def test_status_works_on_a_machine_with_no_displays_and_no_tools(self):
        self.tools = set()
        self.env = {}
        code, out = self.run_command("status")
        self.assertEqual(code, 0)
        self.assertIn("compositor backend: none", out)


class PrimaryTests(HdrCliTestCase):
    """`primary` prints the desktop's primary monitor for
    run-winsteam-safe.sh, which hands the line to Wine as it is."""

    def test_the_name_is_printed_alone_on_one_line(self):
        self.kscreen_outputs = [
            {"name": "DP-2", "enabled": True, "connected": True, "priority": 2},
            {"name": "DP-1", "enabled": True, "connected": True, "priority": 1},
        ]

        code, out = self.run_command("primary")

        self.assertEqual((code, out), (0, "DP-1\n"))
        self.assertEqual(self.control_calls, [])

    def test_no_answer_prints_nothing_and_says_so_by_its_exit_code(self):
        self.kscreen_outputs = [
            {"name": "DP-1", "enabled": True, "connected": True}]

        code, out = self.run_command("primary")

        self.assertEqual((code, out), (1, ""))

    def test_a_desktop_without_the_notion_is_no_answer(self):
        self.tools = set()
        self.env = {}

        code, out = self.run_command("primary")

        self.assertEqual((code, out), (1, ""))

    def test_usage_names_the_command(self):
        self.run_command()

        self.assertIn("winsteam_hdr.py primary", self.err)


class OutputValidationTests(HdrCliTestCase):
    def setUp(self):
        super().setUp()
        self.connector("card0-DP-1", "connected", hdr_edid())
        self.connector("card0-DP-2", "disconnected", hdr_edid())
        self.connector("card0-HDMI-A-1", "connected", SDR_EDID)
        self.kscreen_outputs = [{"name": "DP-1", "enabled": True, "hdr": False}]

    def test_a_name_that_is_not_present_is_refused_rather_than_passed_on(self):
        # kscreen-doctor exits 0 for an output it has never heard of, so a typo
        # would otherwise be reported back to the user as a success.
        code, out = self.run_command("enable", "DP-9")
        self.assertEqual(code, 1)
        self.assertIn("DP-9", out)
        self.assertIn("not present", out)
        self.assertEqual(self.control_calls, [])

    def test_a_disconnected_output_is_refused(self):
        code, out = self.run_command("enable", "DP-2")
        self.assertEqual(code, 1)
        self.assertIn("not connected", out)
        self.assertEqual(self.control_calls, [])

    def test_a_connected_output_the_desktop_does_not_use_is_refused(self):
        # A capture device on a card that only renders, or a monitor a
        # virtual machine uses: plugged in, HDR in its EDID, and no part of
        # the desktop. kscreen-doctor exits 0 for it, so the switch was
        # reported as done.
        self.connector("card1-HDMI-A-2", "connected", hdr_edid())

        code, out = self.run_command("enable", "HDMI-A-2")

        self.assertEqual(code, 1)
        self.assertIn("'HDMI-A-2' is connected, but the desktop "
                      "does not use it", out)
        self.assertEqual(self.control_calls, [])

    def test_switching_off_stays_permissive_for_such_an_output(self):
        self.connector("card1-HDMI-A-2", "connected", hdr_edid())

        code, out = self.run_command("disable", "HDMI-A-2")

        self.assertEqual(code, 0)
        self.assertNotIn("does not use it", out)

    def test_the_outputs_the_desktop_uses_are_still_switched_beside_it(self):
        self.connector("card1-HDMI-A-2", "connected", hdr_edid())

        code, out = self.run_command("enable", "HDMI-A-2,DP-1")

        self.assertEqual(code, 1)
        self.assertEqual(self.control_calls, [[
            "kscreen-doctor", "output.DP-1.hdr.enable",
            "output.DP-1.wcg.enable"]])

    def test_where_the_desktop_cannot_be_asked_nothing_is_ruled_out(self):
        # No list of what the desktop drives is not a list with nothing on
        # it: the switch is attempted and the desktop's own answer reported.
        self.connector("card1-HDMI-A-2", "connected", hdr_edid())
        self.env = {"XDG_CURRENT_DESKTOP": "GNOME"}
        self.tools = set()

        code, out = self.run_command("enable", "HDMI-A-2")

        self.assertNotIn("does not use it", out)
        self.assertIn("GNOME has no supported command line", out)

    def test_status_marks_the_output_the_desktop_does_not_use(self):
        self.connector("card1-HDMI-A-2", "connected", hdr_edid())

        code, out = self.run_command("status")

        rows = {line.split()[0]: line for line in out.splitlines()[1:]}
        self.assertIn("not used by the desktop", rows["HDMI-A-2"])
        self.assertNotIn("not used by the desktop", rows["DP-1"])
        # Unplugged is said as unplugged, not as unused.
        self.assertNotIn("not used by the desktop", rows["DP-2"])

    def test_an_output_whose_panel_cannot_do_hdr_is_refused(self):
        code, out = self.run_command("enable", "HDMI-A-1")
        self.assertEqual(code, 1)
        self.assertIn("HDMI-A-1", out)
        self.assertIn("EDID", out)
        self.assertEqual(self.control_calls, [])

    def test_disabling_does_not_require_hdr_support(self):
        # Turning HDR off on a panel that never claimed to support it is a
        # harmless no-op, and refusing it would strand a mislabelled display.
        code, out = self.run_command("disable", "HDMI-A-1")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.control_calls), 1)
        self.assertIn("output.HDMI-A-1.hdr.disable", self.control_calls[0])

    def test_disabling_still_refuses_an_absent_output(self):
        code, out = self.run_command("disable", "DP-9")
        self.assertEqual(code, 1)
        self.assertIn("not present", out)
        self.assertEqual(self.control_calls, [])

    def test_a_machine_with_no_displays_at_all_refuses_every_name(self):
        for name in list(self.drm.iterdir()):
            for child in name.iterdir():
                child.unlink()
            name.rmdir()
        self.kscreen_outputs = []
        code, out = self.run_command("enable", "DP-1")
        self.assertEqual(code, 1)
        self.assertIn("not present", out)
        self.assertEqual(self.control_calls, [])


class SwitchingTests(HdrCliTestCase):
    def setUp(self):
        super().setUp()
        self.connector("card0-DP-1", "connected", hdr_edid())
        self.connector("card0-DP-2", "connected", hdr_edid())
        self.connector("card0-HDMI-A-1", "connected", SDR_EDID)
        self.kscreen_outputs = [
            {"name": "DP-1", "enabled": True, "hdr": False},
            {"name": "DP-2", "enabled": True, "hdr": False},
            {"name": "HDMI-A-1", "enabled": True, "hdr": False},
        ]

    def test_enabling_switches_hdr_and_the_colour_gamut_together(self):
        code, out = self.run_command("enable", "DP-1")
        self.assertEqual(code, 0)
        self.assertEqual(self.control_calls, [[
            "kscreen-doctor", "output.DP-1.hdr.enable", "output.DP-1.wcg.enable",
        ]])
        self.assertIn("HDR enabled on DP-1", out)
        self.assertIn("wide colour gamut", out)

    def test_disabling_switches_both_back(self):
        code, out = self.run_command("disable", "DP-1")
        self.assertEqual(code, 0)
        self.assertEqual(self.control_calls, [[
            "kscreen-doctor", "output.DP-1.hdr.disable",
            "output.DP-1.wcg.disable",
        ]])
        self.assertIn("HDR disabled on DP-1", out)

    def test_several_outputs_are_switched_in_one_go(self):
        code, out = self.run_command("enable", "DP-1,DP-2")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.control_calls), 1)
        self.assertIn("output.DP-1.hdr.enable", self.control_calls[0])
        self.assertIn("output.DP-2.hdr.enable", self.control_calls[0])
        self.assertIn("DP-1", out)
        self.assertIn("DP-2", out)

    def test_whitespace_around_the_names_is_tolerated(self):
        code, _ = self.run_command("enable", " DP-1 , DP-2 ,")
        self.assertEqual(code, 0)
        self.assertIn("output.DP-2.wcg.enable", self.control_calls[0])

    def test_a_repeated_name_does_not_change_the_outcome(self):
        code, _ = self.run_command("enable", "DP-1,DP-1")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.control_calls), 1)

    def test_a_rejected_name_does_not_stop_the_valid_ones(self):
        code, out = self.run_command("enable", "DP-1,HDMI-A-1,DP-9")
        self.assertEqual(code, 1)
        self.assertEqual(len(self.control_calls), 1)
        self.assertIn("output.DP-1.hdr.enable", self.control_calls[0])
        self.assertNotIn("output.HDMI-A-1.hdr.enable", self.control_calls[0])
        self.assertIn("HDR enabled on DP-1", out)

    def test_a_failing_compositor_call_is_reported_with_its_diagnostics(self):
        self.control_result = completed("", "kscreen-doctor: setup failed", 1)
        code, out = self.run_command("enable", "DP-1")
        self.assertEqual(code, 1)
        self.assertIn("could not enable HDR on DP-1", out)
        self.assertIn("setup failed", out)

    def test_a_missing_control_tool_is_reported_rather_than_ignored(self):
        self.tools = set()
        code, out = self.run_command("enable", "DP-1")
        self.assertEqual(code, 1)
        self.assertIn("could not enable HDR on DP-1", out)
        self.assertEqual(self.control_calls, [])

    def test_gnome_is_told_to_use_settings_instead(self):
        self.tools = set()
        self.env = {"XDG_CURRENT_DESKTOP": "GNOME"}
        # Without a compositor query the panels still come from the kernel.
        code, out = self.run_command("enable", "DP-1")
        self.assertEqual(code, 1)
        self.assertIn("Settings", out)
        self.assertEqual(self.calls, [])

    def test_success_is_reported_only_when_every_output_was_switched(self):
        cases = [
            (["DP-1"], completed(), 0),
            (["DP-1", "DP-2"], completed(), 0),
            (["DP-1", "DP-9"], completed(), 1),
            (["DP-1", "HDMI-A-1"], completed(), 1),
            (["DP-1"], completed("", "boom", 1), 1),
            (["DP-9"], completed(), 1),
        ]
        for names, result, expected in cases:
            with self.subTest(names=names, rc=result.returncode):
                self.calls = []
                self.control_result = result
                code, _ = self.run_command("enable", ",".join(names))
                self.assertEqual(code, expected)

    def test_an_output_already_in_hdr_is_left_alone_and_said_so(self):
        # A desktop kept in HDR: the launch must not switch it, so that it
        # does not switch it off at its end either.
        self.kscreen_outputs[1]["hdr"] = True

        code, out = self.run_command("enable", "DP-1,DP-2")

        self.assertEqual(code, 0)
        self.assertEqual(self.control_calls, [[
            "kscreen-doctor", "output.DP-1.hdr.enable", "output.DP-1.wcg.enable",
        ]])
        self.assertEqual(out.splitlines(), [
            "HDR enabled on DP-1 (with wide colour gamut)",
            "HDR already on DP-2, left as it is"])

    def test_with_every_output_already_on_nothing_is_called(self):
        for o in self.kscreen_outputs:
            o["hdr"] = True

        code, out = self.run_command("enable", "DP-2")

        self.assertEqual(code, 0)
        self.assertEqual(self.control_calls, [])
        self.assertEqual(out, "HDR already on DP-2, left as it is\n")

    def test_the_lines_come_in_the_order_the_outputs_were_given(self):
        # The launch makes the first one in HDR its primary monitor.
        self.kscreen_outputs[1]["hdr"] = True

        _code, out = self.run_command("enable", "DP-2,DP-9,DP-1")

        self.assertEqual(out.splitlines(), [
            "HDR already on DP-2, left as it is",
            "WARNING: output 'DP-9' is not present, skipping",
            "HDR enabled on DP-1 (with wide colour gamut)"])

    def test_an_output_whose_state_is_unknown_is_switched_as_before(self):
        # A compositor that does not say whether HDR is on.
        for o in self.kscreen_outputs:
            del o["hdr"]

        code, out = self.run_command("enable", "DP-2")

        self.assertEqual(code, 0)
        self.assertEqual(len(self.control_calls), 1)
        self.assertIn("HDR enabled on DP-2", out)

    def test_switching_off_does_not_ask_whether_it_is_on(self):
        self.kscreen_outputs[0]["hdr"] = True

        code, out = self.run_command("disable", "DP-1,DP-2")

        self.assertEqual(code, 0)
        self.assertEqual(self.control_calls, [[
            "kscreen-doctor", "output.DP-1.hdr.disable",
            "output.DP-1.wcg.disable", "output.DP-2.hdr.disable",
            "output.DP-2.wcg.disable"]])
        self.assertNotIn("already", out)

    def test_the_exit_code_is_always_a_small_integer(self):
        for args in ((), ("status",), ("enable",), ("enable", "DP-1"),
                      ("disable", "DP-1"), ("bogus",), ("enable", "DP-9")):
            with self.subTest(args=args):
                self.calls = []
                code, _ = self.run_command(*args)
                self.assertIsInstance(code, int)
                self.assertIn(code, (0, 1, 2))


class SwayBackendTests(HdrCliTestCase):
    def setUp(self):
        super().setUp()
        self.tools = {"swaymsg"}
        self.env = {"SWAYSOCK": "/run/user/1000/sway-ipc.sock"}
        self.connector("card0-DP-1", "connected", hdr_edid())

    def run_command(self, *args):
        def which(name, *rest, **kwargs):
            return "/usr/bin/" + name if name in self.tools else None

        def run(cmd, **kwargs):
            self.calls.append(list(cmd))
            if list(cmd)[:3] == ["swaymsg", "-t", "get_outputs"]:
                return completed(json.dumps(
                    [{"name": "DP-1", "active": True, "hdr": False}]))
            return self.control_result

        buffer = io.StringIO()
        with patch.dict(os.environ, self.env, clear=True), \
                patch("shutil.which", side_effect=which), \
                patch.object(display.subprocess, "run", side_effect=run), \
                patch.object(sys, "argv", ["winsteam_hdr.py", *args]), \
                contextlib.redirect_stdout(buffer):
            code = hdr.main(["winsteam_hdr.py", *args])
        return code, buffer.getvalue()

    def test_the_same_script_drives_a_wlroots_compositor(self):
        code, out = self.run_command("enable", "DP-1")
        self.assertEqual(code, 0)
        self.assertIn(["swaymsg", "output", "DP-1", "hdr", "on"], self.calls)
        self.assertIn("HDR enabled on DP-1", out)

    def test_validation_still_happens_before_the_compositor_is_asked(self):
        code, out = self.run_command("enable", "DP-9")
        self.assertEqual(code, 1)
        self.assertIn("not present", out)
        self.assertNotIn(["swaymsg", "output", "DP-9", "hdr", "on"], self.calls)


if __name__ == "__main__":
    unittest.main()
