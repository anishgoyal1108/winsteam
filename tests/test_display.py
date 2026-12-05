import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import winsteam.display as display
import winsteam.gpu as gpu



class PlacementTests(unittest.TestCase):
    """Display control imports no Qt, so the HDR and GPU command lines do not load PyQt6."""

    def test_the_module_is_winsteam_display(self):
        import importlib.util

        self.assertIsNotNone(importlib.util.find_spec("winsteam.display"))
        self.assertIsNone(importlib.util.find_spec("winsteam.ui.display"))

    def test_the_hdr_and_gpu_command_lines_load_no_qt(self):
        root = Path(__file__).resolve().parents[1]
        for module in ("winsteam_hdr", "winsteam_gpu"):
            with self.subTest(module=module):
                result = subprocess.run(
                    [sys.executable, "-B", "-c",
                     f"import sys, {module}\n"
                     "print(sorted(m for m in sys.modules"
                     " if m.startswith(('PyQt6', 'winsteam.ui'))))"],
                    cwd=root, capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), "[]")


# EDID fixtures in the CTA-861 layout the kernel hands out of /sys/class/drm.
def base_block(extension_count=1):
    block = bytearray(128)
    block[0:8] = bytes([0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x00])
    block[8:10] = b"\x10\xAC"          # manufacturer id
    block[126] = extension_count
    block[127] = (-sum(block[:127])) & 0xFF
    return bytes(block)


def data_block(tag, payload):
    payload = bytes(payload)
    assert len(payload) <= 31
    return bytes([(tag << 5) | len(payload)]) + payload


def hdr_static_metadata(eotf, static_metadata=0x01):
    """CTA extended tag 0x06: the HDR static metadata data block."""
    return data_block(7, [0x06, eotf, static_metadata])


def cta_block(blocks=()):
    payload = b"".join(blocks)
    block = bytearray(128)
    block[0] = 0x02                    # CTA-861 extension tag
    block[1] = 0x03                    # revision 3
    block[2] = 4 + len(payload)        # end of the data block collection
    block[3] = 0x00
    block[4:4 + len(payload)] = payload
    block[127] = (-sum(block[:127])) & 0xFF
    return bytes(block)


def edid(blocks=(), extensions=None):
    if extensions is None:
        extensions = [cta_block(blocks)]
    return base_block(len(extensions)) + b"".join(extensions)


AUDIO_BLOCK = data_block(1, [0x09, 0x7F, 0x07])
VIDEO_BLOCK = data_block(2, [0x90, 0x04, 0x13])
VENDOR_BLOCK = data_block(3, [0x03, 0x0C, 0x00, 0x10, 0x00])


# Helpers for the fake sysfs tree and the fake desktop session
class SysfsFixture:
    """A throwaway /sys/class/drm that the module is pointed at."""

    def __init__(self, case):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        case.addCleanup(self.dir.cleanup)
        patcher = patch.object(gpu, "DRM", self.root)
        patcher.start()
        case.addCleanup(patcher.stop)

    def connector(self, name, status="connected", edid_bytes=None):
        path = self.root / name
        path.mkdir(parents=True, exist_ok=True)
        (path / "status").write_text(status + "\n")
        if edid_bytes is not None:
            (path / "edid").write_bytes(edid_bytes)
        return path


@contextlib.contextmanager
def session(env=None, tools=()):
    """Pretend to be a particular desktop with a particular set of tools."""
    available = set(tools)

    def which(name, *args, **kwargs):
        return "/usr/bin/" + name if name in available else None

    with patch.dict(os.environ, env or {}, clear=True), \
            patch("shutil.which", side_effect=which):
        yield


def completed(stdout="", stderr="", returncode=0):
    return subprocess.CompletedProcess(args=[], returncode=returncode,
                                       stdout=stdout, stderr=stderr)


class Runner:
    """Stands in for subprocess.run and records what was asked for."""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []
        self.kwargs = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        self.kwargs.append(kwargs)
        outcome = self.handler(list(cmd))
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def install(self, case):
        patcher = patch.object(display.subprocess, "run", self)
        patcher.start()
        case.addCleanup(patcher.stop)
        return self


def always(result):
    return lambda cmd: result


KSCREEN_JSON = json.dumps({
    "outputs": [
        {"id": 1, "name": "DP-2", "enabled": True, "connected": True,
         "hdrEnabled": True, "wcgEnabled": True},
        {"id": 2, "name": "HDMI-A-1", "enabled": False, "connected": True,
         "hdrEnabled": False, "wcgEnabled": False},
    ]
})


class EdidHdrTests(unittest.TestCase):
    def test_empty_or_short_edid_is_not_hdr(self):
        self.assertEqual(display._edid_hdr(b""), (False, ()))
        self.assertEqual(display._edid_hdr(b"\x00" * 64), (False, ()))

    def test_base_block_alone_reports_nothing(self):
        self.assertEqual(display._edid_hdr(base_block(0)), (False, ()))

    def test_cta_block_without_hdr_metadata_is_not_hdr(self):
        result = display._edid_hdr(edid([AUDIO_BLOCK, VIDEO_BLOCK, VENDOR_BLOCK]))
        self.assertEqual(result, (False, ()))

    def test_traditional_gamma_only_panel_is_not_hdr_capable(self):
        # ET_0 and ET_1 are the SDR and traditional gamma HDR curves, not what a game means by HDR.
        capable, names = display._edid_hdr(edid([hdr_static_metadata(0x03)]))
        self.assertFalse(capable)
        self.assertEqual(names, ("SDR", "HDR"))

    def test_pq_panel_is_hdr_capable(self):
        capable, names = display._edid_hdr(edid([hdr_static_metadata(0x06)]))
        self.assertTrue(capable)
        self.assertEqual(names, ("HDR", "PQ"))

    def test_hlg_only_panel_is_hdr_capable(self):
        capable, names = display._edid_hdr(edid([hdr_static_metadata(0x08)]))
        self.assertTrue(capable)
        self.assertEqual(names, ("HLG",))

    def test_all_transfer_functions_are_named_in_bit_order(self):
        capable, names = display._edid_hdr(edid([hdr_static_metadata(0x0F)]))
        self.assertTrue(capable)
        self.assertEqual(names, ("SDR", "HDR", "PQ", "HLG"))

    def test_metadata_block_present_but_advertising_nothing(self):
        self.assertEqual(display._edid_hdr(edid([hdr_static_metadata(0x00)])),
                         (False, ()))

    def test_capability_is_exactly_pq_or_hlg_for_every_bitmask(self):
        # "HDR capable" tracks the two transfer functions that carry an HDR signal, nothing else.
        for eotf in range(256):
            capable, names = display._edid_hdr(edid([hdr_static_metadata(eotf)]))
            with self.subTest(eotf=eotf):
                self.assertEqual(capable, bool(eotf & 0x0C))
                self.assertEqual(capable, "PQ" in names or "HLG" in names)
                self.assertEqual(("SDR" in names), bool(eotf & 0x01))
                self.assertEqual(("HDR" in names), bool(eotf & 0x02))

    def test_metadata_block_is_found_after_other_data_blocks(self):
        blocks = [AUDIO_BLOCK, VIDEO_BLOCK, VENDOR_BLOCK,
                  hdr_static_metadata(0x0E)]
        capable, names = display._edid_hdr(edid(blocks))
        self.assertTrue(capable)
        self.assertEqual(names, ("HDR", "PQ", "HLG"))

    def test_other_extended_tags_are_not_mistaken_for_hdr_metadata(self):
        # Extended tag 0x05 is the colorimetry block; it says nothing about HDR.
        colorimetry = data_block(7, [0x05, 0xE0, 0x00])
        self.assertEqual(display._edid_hdr(edid([colorimetry])), (False, ()))

    def test_non_cta_extension_is_skipped(self):
        displayid = bytearray(128)
        displayid[0] = 0x70
        result = display._edid_hdr(edid(extensions=[bytes(displayid)]))
        self.assertEqual(result, (False, ()))

    def test_metadata_in_a_later_extension_block_is_found(self):
        extensions = [cta_block([AUDIO_BLOCK]),
                      cta_block([hdr_static_metadata(0x04)])]
        capable, names = display._edid_hdr(edid(extensions=extensions))
        self.assertTrue(capable)
        self.assertEqual(names, ("PQ",))

    def test_padding_after_the_last_data_block_terminates_the_walk(self):
        block = bytearray(cta_block([AUDIO_BLOCK]))
        block[2] = 100                     # claim more room than is used
        result = display._edid_hdr(base_block(1) + bytes(block))
        self.assertEqual(result, (False, ()))


class ConnectorNameTests(unittest.TestCase):
    def test_card_prefix_is_stripped(self):
        self.assertEqual(display._connector_name("card1-DP-2"), "DP-2")

    def test_compound_connector_names_keep_their_hyphens(self):
        self.assertEqual(display._connector_name("card0-HDMI-A-1"), "HDMI-A-1")
        self.assertEqual(display._connector_name("card2-DP-1"), "DP-1")
        self.assertEqual(display._connector_name("card0-eDP-1"), "eDP-1")

    def test_double_digit_card_numbers(self):
        self.assertEqual(display._connector_name("card10-DP-3"), "DP-3")

    def test_only_the_card_prefix_is_removed(self):
        # Exactly one cardN- segment is dropped, however many hyphens the connector name has.
        for sysfs_name in ("card0-DP-1", "card0-HDMI-A-1", "card3-DP-2",
                           "card0-Writeback-1"):
            with self.subTest(sysfs_name=sysfs_name):
                self.assertEqual(display._connector_name(sysfs_name),
                                 sysfs_name.split("-", 1)[1])
                self.assertNotIn("card", display._connector_name(sysfs_name))


class DrmOutputsTests(unittest.TestCase):
    def setUp(self):
        self.sysfs = SysfsFixture(self)

    def test_missing_drm_directory_yields_no_outputs(self):
        with patch.object(gpu, "DRM", self.sysfs.root / "absent"):
            self.assertEqual(display.drm_outputs(), [])

    def test_empty_drm_directory_yields_no_outputs(self):
        self.assertEqual(display.drm_outputs(), [])

    def test_connected_hdr_panel_is_reported_with_its_transfer_functions(self):
        self.sysfs.connector("card0-DP-1", "connected",
                             edid([hdr_static_metadata(0x0E)]))
        record, = display.drm_outputs()
        self.assertEqual(record["name"], "DP-1")
        self.assertTrue(record["connected"])
        self.assertTrue(record["hdr_capable"])
        self.assertEqual(record["eotf"], ("HDR", "PQ", "HLG"))

    def test_disconnected_connector_is_listed_but_not_connected(self):
        self.sysfs.connector("card0-HDMI-A-1", "disconnected")
        record, = display.drm_outputs()
        self.assertEqual(record["name"], "HDMI-A-1")
        self.assertFalse(record["connected"])

    def test_unknown_status_is_not_treated_as_connected(self):
        # DP-MST and some KVMs report "unknown"; only "connected" counts.
        self.sysfs.connector("card0-DP-3", "unknown")
        record, = display.drm_outputs()
        self.assertFalse(record["connected"])

    def test_writeback_connectors_are_excluded(self):
        self.sysfs.connector("card0-Writeback-1", "connected")
        self.sysfs.connector("card0-DP-1", "connected")
        self.assertEqual([r["name"] for r in display.drm_outputs()], ["DP-1"])

    def test_connector_without_an_edid_file_is_not_hdr_capable(self):
        self.sysfs.connector("card0-DP-1", "connected")
        record, = display.drm_outputs()
        self.assertFalse(record["hdr_capable"])
        self.assertEqual(record["eotf"], ())

    def test_empty_edid_file_is_not_hdr_capable(self):
        # The kernel exposes a zero-length edid when nothing is plugged in.
        self.sysfs.connector("card0-DP-1", "disconnected", b"")
        record, = display.drm_outputs()
        self.assertFalse(record["hdr_capable"])

    @unittest.skipIf(os.geteuid() == 0, "root ignores file permissions")
    def test_connector_with_an_unreadable_status_is_skipped(self):
        path = self.sysfs.connector("card0-DP-1", "connected")
        (path / "status").chmod(0o000)
        self.addCleanup((path / "status").chmod, 0o644)
        self.sysfs.connector("card0-DP-2", "connected")
        self.assertEqual([r["name"] for r in display.drm_outputs()], ["DP-2"])

    @unittest.skipIf(os.geteuid() == 0, "root ignores file permissions")
    def test_unreadable_edid_falls_back_to_no_capability(self):
        path = self.sysfs.connector("card0-DP-1", "connected",
                                    edid([hdr_static_metadata(0x0E)]))
        (path / "edid").chmod(0o000)
        self.addCleanup((path / "edid").chmod, 0o644)
        record, = display.drm_outputs()
        self.assertEqual(record["name"], "DP-1")
        self.assertFalse(record["hdr_capable"])

    def test_every_record_carries_the_full_shape(self):
        # Callers index these keys directly, so all of them must always exist.
        self.sysfs.connector("card0-DP-1", "connected",
                             edid([hdr_static_metadata(0x0C)]))
        self.sysfs.connector("card0-HDMI-A-1", "disconnected")
        for record in display.drm_outputs():
            with self.subTest(name=record["name"]):
                self.assertEqual(
                    set(record),
                    {"name", "connected", "hdr_capable", "eotf",
                     "hdr_enabled", "wcg_enabled", "source"},
                )
                self.assertIsInstance(record["connected"], bool)
                self.assertIsInstance(record["hdr_capable"], bool)
                self.assertIsInstance(record["eotf"], tuple)
                self.assertEqual(record["source"], "drm")
                # Live state is a compositor question; sysfs cannot answer it.
                self.assertIsNone(record["hdr_enabled"])
                self.assertIsNone(record["wcg_enabled"])

    def test_capability_always_implies_a_pq_or_hlg_transfer_function(self):
        self.sysfs.connector("card0-DP-1", "connected",
                             edid([hdr_static_metadata(0x03)]))
        self.sysfs.connector("card0-DP-2", "connected",
                             edid([hdr_static_metadata(0x0E)]))
        self.sysfs.connector("card0-HDMI-A-1", "connected")
        for record in display.drm_outputs():
            with self.subTest(name=record["name"]):
                self.assertEqual(
                    record["hdr_capable"],
                    bool({"PQ", "HLG"} & set(record["eotf"])),
                )

    def test_a_dozen_connectors_are_all_enumerated(self):
        for index in range(1, 5):
            self.sysfs.connector(f"card0-DP-{index}", "disconnected")
            self.sysfs.connector(f"card0-HDMI-A-{index}", "disconnected")
        self.assertEqual(len(display.drm_outputs()), 8)


class BackendTests(unittest.TestCase):
    KNOWN = {"kde", "hyprland", "sway", "gnome", "none"}

    def test_bare_session_with_no_tools_is_unsupported(self):
        with session():
            self.assertEqual(display.backend(), "none")

    def test_hyprland_is_detected_from_its_instance_signature(self):
        with session({"HYPRLAND_INSTANCE_SIGNATURE": "abc123_17"},
                     tools=["hyprctl"]):
            self.assertEqual(display.backend(), "hyprland")

    def test_hyprland_signature_without_hyprctl_is_not_hyprland(self):
        with session({"HYPRLAND_INSTANCE_SIGNATURE": "abc123_17"}):
            self.assertEqual(display.backend(), "none")

    def test_sway_is_detected_from_its_socket(self):
        with session({"SWAYSOCK": "/run/user/1000/sway-ipc.sock"},
                     tools=["swaymsg"]):
            self.assertEqual(display.backend(), "sway")

    def test_hyprland_wins_when_both_sockets_are_exported(self):
        with session({"HYPRLAND_INSTANCE_SIGNATURE": "abc",
                      "SWAYSOCK": "/run/sway.sock"},
                     tools=["hyprctl", "swaymsg"]):
            self.assertEqual(display.backend(), "hyprland")

    def test_plasma_session_with_kscreen_doctor(self):
        with session({"XDG_CURRENT_DESKTOP": "KDE"}, tools=["kscreen-doctor"]):
            self.assertEqual(display.backend(), "kde")

    def test_plasma_is_matched_case_insensitively_and_in_either_variable(self):
        for env in ({"XDG_CURRENT_DESKTOP": "KDE"},
                    {"XDG_CURRENT_DESKTOP": "kde"},
                    {"XDG_SESSION_DESKTOP": "plasma"},
                    {"XDG_CURRENT_DESKTOP": "X-Cinnamon:KDE"}):
            with self.subTest(env=env):
                with session(env, tools=["kscreen-doctor"]):
                    self.assertEqual(display.backend(), "kde")

    def test_plasma_without_kscreen_doctor_reports_unsupported(self):
        with session({"XDG_CURRENT_DESKTOP": "KDE"}):
            self.assertEqual(display.backend(), "none")

    def test_gnome_is_named_even_though_it_cannot_be_driven(self):
        # Naming GNOME lets the user be pointed at Settings, not at a command that does nothing.
        with session({"XDG_CURRENT_DESKTOP": "GNOME"}):
            self.assertEqual(display.backend(), "gnome")

    def test_gnome_is_not_overridden_by_an_installed_kde_tool(self):
        with session({"XDG_CURRENT_DESKTOP": "ubuntu:GNOME"},
                     tools=["kscreen-doctor"]):
            self.assertEqual(display.backend(), "gnome")

    def test_plain_shell_falls_back_to_whichever_tool_is_installed(self):
        for tool, expected in (("kscreen-doctor", "kde"), ("hyprctl", "hyprland"),
                               ("swaymsg", "sway")):
            with self.subTest(tool=tool):
                with session(tools=[tool]):
                    self.assertEqual(display.backend(), expected)

    def test_unrecognised_desktop_still_falls_back_to_an_installed_tool(self):
        with session({"XDG_CURRENT_DESKTOP": "XFCE"}, tools=["swaymsg"]):
            self.assertEqual(display.backend(), "sway")

    def test_result_is_always_one_of_the_documented_backends(self):
        environments = [
            {}, {"XDG_CURRENT_DESKTOP": "KDE"}, {"XDG_CURRENT_DESKTOP": "GNOME"},
            {"XDG_SESSION_DESKTOP": "sway"}, {"SWAYSOCK": "/x"},
            {"HYPRLAND_INSTANCE_SIGNATURE": "x"},
            {"XDG_CURRENT_DESKTOP": "Unity:Something"},
        ]
        toolsets = [(), ("kscreen-doctor",), ("hyprctl", "swaymsg"),
                    ("kscreen-doctor", "hyprctl", "swaymsg")]
        for env in environments:
            for tools in toolsets:
                with self.subTest(env=env, tools=tools):
                    with session(env, tools=tools):
                        self.assertIn(display.backend(), self.KNOWN)


def plasma(*outputs):
    """kscreen-doctor -j for outputs given as (name, priority, enabled, connected)."""
    return json.dumps({"outputs": [
        {"name": name, "priority": priority, "enabled": enabled,
         "connected": connected}
        for name, priority, enabled, connected in outputs]})


def mutter(*outputs):
    """busctl's GetResources reply for (name, crtc, primary) outputs; crtc -1 shows nothing."""
    rows = []
    for index, (name, crtc, primary) in enumerate(outputs):
        properties = {"vendor": {"type": "s", "data": "ACME"}}
        if primary is not None:
            properties["primary"] = {"type": "b", "data": primary}
        rows.append([index, index + 60, crtc, [0, 1], name, [], [], properties])
    return json.dumps({"type": "(ua(uxiiiiiuaua{sv})a(uxiausauaua{sv})"
                               "a(uxuudu)ii)",
                       "data": [7, [], rows, [], 16384, 16384]})


class PrimaryOutputTests(unittest.TestCase):
    """Which output WinSteam takes as the desktop's primary, asked outside Steam's runtime."""

    KDE = ({"XDG_CURRENT_DESKTOP": "KDE"}, ["kscreen-doctor"])
    GNOME = ({"XDG_CURRENT_DESKTOP": "GNOME"}, [])

    def ask(self, desktop, reply):
        runner = Runner(always(reply)).install(self)
        env, tools = desktop
        with session(env, tools=tools):
            return display.primary_output(), runner

    def test_plasmas_primary_is_the_output_with_priority_one(self):
        name, runner = self.ask(self.KDE, completed(plasma(
            ("DP-2", 2, True, True), ("DP-1", 1, True, True))))

        self.assertEqual(name, "DP-1")
        self.assertEqual(runner.calls, [["kscreen-doctor", "-j"]])
        # Asked at every client start: a busy desktop is not waited for.
        self.assertEqual(runner.kwargs[0]["timeout"], display.PRIMARY_TIMEOUT)
        self.assertLessEqual(display.PRIMARY_TIMEOUT, 3)

    def test_it_does_not_depend_on_where_the_outputs_are(self):
        # The desktop's primary is returned, not the output at the top-left corner.
        name, _runner = self.ask(self.KDE, completed(plasma(
            ("DP-1", 2, True, True), ("DP-2", 1, True, True))))

        self.assertEqual(name, "DP-2")

    def test_an_output_that_is_off_or_unplugged_is_not_the_primary(self):
        for enabled, connected in ((False, True), (True, False)):
            with self.subTest(enabled=enabled, connected=connected):
                name, _runner = self.ask(self.KDE, completed(plasma(
                    ("DP-1", 1, enabled, connected),
                    ("DP-2", 2, True, True))))

                self.assertIsNone(name)

    def test_two_outputs_with_priority_one_are_no_answer(self):
        name, _runner = self.ask(self.KDE, completed(plasma(
            ("DP-1", 1, True, True), ("DP-2", 1, True, True))))

        self.assertIsNone(name)

    def test_a_plasma_reply_without_priorities_is_no_answer(self):
        for reply in (json.dumps({"outputs": [{"name": "DP-1",
                                               "enabled": True,
                                               "connected": True}]}),
                      json.dumps({"outputs": "none"}), json.dumps({}),
                      json.dumps({"outputs": ["DP-1", None]}),
                      json.dumps({"outputs": [{"priority": 1, "enabled": True,
                                               "connected": True}]}),
                      "not json"):
            with self.subTest(reply=reply):
                name, _runner = self.ask(self.KDE, completed(reply))

                self.assertIsNone(name)

    def test_a_desktop_that_does_not_answer_is_no_answer(self):
        for outcome in (completed("", "no KScreen backend", 1),
                        subprocess.TimeoutExpired("kscreen-doctor", 3),
                        FileNotFoundError(2, "No such file or directory")):
            with self.subTest(outcome=outcome):
                name, _runner = self.ask(self.KDE, outcome)

                self.assertIsNone(name)

    def test_gnomes_primary_is_the_output_mutter_flags(self):
        name, runner = self.ask(self.GNOME, completed(mutter(
            ("DP-1", 0, False), ("HDMI-1", 1, True))))

        self.assertEqual(name, "HDMI-1")
        self.assertEqual(runner.calls[0][0], "busctl")
        self.assertEqual(runner.calls[0][-4:], [
            "org.gnome.Mutter.DisplayConfig",
            "/org/gnome/Mutter/DisplayConfig",
            "org.gnome.Mutter.DisplayConfig", "GetResources"])
        self.assertIn("--user", runner.calls[0])
        self.assertIn("--json=short", runner.calls[0])

    def test_a_flagged_gnome_output_that_shows_nothing_is_not_the_primary(self):
        name, _runner = self.ask(self.GNOME, completed(mutter(
            ("DP-1", -1, True), ("HDMI-1", 1, False))))

        self.assertIsNone(name)

    def test_gnome_outputs_with_no_flag_at_all_are_no_answer(self):
        name, _runner = self.ask(self.GNOME, completed(mutter(
            ("DP-1", 0, None), ("HDMI-1", 1, None))))

        self.assertIsNone(name)

    def test_a_mutter_reply_of_another_shape_is_no_answer(self):
        good = json.loads(mutter(("DP-1", 0, True)))
        short = dict(good, data=good["data"][:5])
        row_short = json.loads(mutter(("DP-1", 0, True)))
        row_short["data"][2][0] = row_short["data"][2][0][:7]
        crtc_text = json.loads(mutter(("DP-1", 0, True)))
        crtc_text["data"][2][0][2] = "0"
        flag_text = json.loads(mutter(("DP-1", 0, True)))
        flag_text["data"][2][0][7]["primary"] = True
        for reply in (short, row_short, crtc_text, flag_text,
                      {"data": None}, []):
            with self.subTest(reply=reply):
                name, _runner = self.ask(self.GNOME,
                                         completed(json.dumps(reply)))

                self.assertIsNone(name)

    def test_desktops_with_no_such_notion_are_not_asked_anything(self):
        for env, tools in (
                ({"HYPRLAND_INSTANCE_SIGNATURE": "abc"}, ["hyprctl"]),
                ({"SWAYSOCK": "/run/user/1000/sway.sock"}, ["swaymsg"]),
                ({}, [])):
            with self.subTest(env=env):
                name, runner = self.ask((env, tools), completed(plasma(
                    ("DP-1", 1, True, True))))

                self.assertIsNone(name)
                self.assertEqual(runner.calls, [])


class CompositorStateTests(unittest.TestCase):
    def test_kde_state_is_read_from_the_json_report(self):
        runner = Runner(always(completed(KSCREEN_JSON))).install(self)
        state = display._kde_state()
        self.assertEqual(runner.calls, [["kscreen-doctor", "-j"]])
        self.assertEqual(state["DP-2"],
                         {"hdr_enabled": True, "wcg_enabled": True})
        self.assertEqual(state["HDMI-A-1"],
                         {"hdr_enabled": False, "wcg_enabled": False})

    def test_kde_state_accepts_the_shorter_key_names(self):
        payload = json.dumps({"outputs": [
            {"name": "DP-1", "enabled": True, "hdr": True,
             "wideColorGamut": False},
        ]})
        Runner(always(completed(payload))).install(self)
        self.assertEqual(display._kde_state()["DP-1"],
                         {"hdr_enabled": True, "wcg_enabled": False})

    def test_kde_state_reads_the_wcg_key_beside_hdr(self):
        payload = json.dumps({"outputs": [
            {"name": "DP-1", "enabled": True, "hdr": True, "wcg": True},
            {"name": "DP-2", "enabled": True, "hdr": True, "wcg": False},
        ]})
        Runner(always(completed(payload))).install(self)
        state = display._kde_state()
        self.assertEqual(state["DP-1"],
                         {"hdr_enabled": True, "wcg_enabled": True})
        self.assertEqual(state["DP-2"],
                         {"hdr_enabled": True, "wcg_enabled": False})

    def test_kde_output_that_reports_no_hdr_field_leaves_state_unknown(self):
        payload = json.dumps({"outputs": [{"name": "DP-1", "enabled": True}]})
        Runner(always(completed(payload))).install(self)
        self.assertEqual(display._kde_state()["DP-1"],
                         {"hdr_enabled": None, "wcg_enabled": None})

    def test_kde_outputs_without_a_name_are_dropped(self):
        payload = json.dumps({"outputs": [{"enabled": True, "hdr": True},
                                          {"name": "", "hdr": True},
                                          {"name": "DP-1", "enabled": True}]})
        Runner(always(completed(payload))).install(self)
        self.assertEqual(list(display._kde_state()), ["DP-1"])

    def test_kde_state_is_empty_when_the_tool_is_not_installed(self):
        Runner(always(FileNotFoundError(2, "No such file or directory"))).install(self)
        self.assertEqual(display._kde_state(), {})

    def test_kde_state_is_empty_when_the_tool_times_out(self):
        Runner(always(subprocess.TimeoutExpired("kscreen-doctor", 8))).install(self)
        self.assertEqual(display._kde_state(), {})

    def test_kde_state_is_empty_on_a_non_zero_exit(self):
        Runner(always(completed("", "no KScreen backend", 1))).install(self)
        self.assertEqual(display._kde_state(), {})

    def test_kde_state_is_empty_on_empty_or_malformed_output(self):
        for stdout in ("", "   ", "not json at all", "{\"outputs\": ["):
            with self.subTest(stdout=stdout):
                Runner(always(completed(stdout))).install(self)
                self.assertEqual(display._kde_state(), {})

    def test_kde_state_is_empty_when_the_report_has_no_outputs_key(self):
        Runner(always(completed(json.dumps({"screens": []})))).install(self)
        self.assertEqual(display._kde_state(), {})

    def test_hyprland_state_is_read_from_the_monitor_list(self):
        payload = json.dumps([
            {"name": "DP-1", "disabled": False, "currentFormat": "XRGB2101010"},
            {"name": "DP-2", "disabled": True, "currentFormat": "XRGB8888"},
        ])
        runner = Runner(always(completed(payload))).install(self)
        state = display._hypr_state()
        self.assertEqual(runner.calls, [["hyprctl", "-j", "monitors"]])
        self.assertEqual(sorted(state), ["DP-1", "DP-2"])
        self.assertFalse(state["DP-1"]["hdr_enabled"])

    def test_hyprland_reports_hdr_from_either_the_format_or_a_flag(self):
        payload = json.dumps([
            {"name": "DP-1", "currentFormat": "XRGB2101010_HDR"},
            {"name": "DP-2", "hdr": True},
            {"name": "DP-3", "cm": "hdr"},
        ])
        Runner(always(completed(payload))).install(self)
        state = display._hypr_state()
        self.assertTrue(state["DP-1"]["hdr_enabled"])
        self.assertTrue(state["DP-2"]["hdr_enabled"])
        self.assertTrue(state["DP-3"]["hdr_enabled"])

    def test_hyprland_monitors_without_a_name_are_dropped(self):
        payload = json.dumps([{"description": "unnamed"}, {"name": ""},
                              {"name": "DP-1", "cm": "hdr"}])
        Runner(always(completed(payload))).install(self)
        self.assertEqual(list(display._hypr_state()), ["DP-1"])

    def test_sway_outputs_without_a_name_are_dropped(self):
        payload = json.dumps([{"active": True}, {"name": None, "active": True},
                              {"name": "DP-1", "active": True}])
        Runner(always(completed(payload))).install(self)
        self.assertEqual(list(display._sway_state()), ["DP-1"])

    def test_hyprland_never_claims_to_know_about_wide_colour_gamut(self):
        payload = json.dumps([{"name": "DP-1", "cm": "hdr"}])
        Runner(always(completed(payload))).install(self)
        self.assertIsNone(display._hypr_state()["DP-1"]["wcg_enabled"])

    def test_hyprland_state_is_empty_when_hyprctl_is_missing_or_fails(self):
        for outcome in (FileNotFoundError(2, "missing"),
                        completed("", "", 1),
                        completed("garbage")):
            with self.subTest(outcome=type(outcome).__name__):
                Runner(always(outcome)).install(self)
                self.assertEqual(display._hypr_state(), {})

    def test_sway_state_is_read_from_get_outputs(self):
        payload = json.dumps([
            {"name": "DP-1", "active": True, "hdr": True},
            {"name": "HDMI-A-1", "active": False, "hdr": False},
        ])
        runner = Runner(always(completed(payload))).install(self)
        state = display._sway_state()
        self.assertEqual(runner.calls,
                         [["swaymsg", "-t", "get_outputs", "-r"]])
        self.assertEqual(state["DP-1"],
                         {"hdr_enabled": True, "wcg_enabled": None})
        self.assertIn("HDMI-A-1", state)

    def test_sway_without_colour_management_leaves_hdr_unknown(self):
        # A wlroots build without colour management omits the field, which is not HDR off.
        payload = json.dumps([{"name": "DP-1", "active": True}])
        Runner(always(completed(payload))).install(self)
        self.assertIsNone(display._sway_state()["DP-1"]["hdr_enabled"])

    def test_sway_state_is_empty_when_swaymsg_is_missing_or_fails(self):
        for outcome in (FileNotFoundError(2, "missing"),
                        completed("", "", 1),
                        completed("[")):
            with self.subTest(outcome=type(outcome).__name__):
                Runner(always(outcome)).install(self)
                self.assertEqual(display._sway_state(), {})

    def test_every_compositor_call_is_bounded_by_a_timeout(self):
        # The module's stated contract: no compositor call may hang.
        def handler(cmd):
            if cmd[0] == "kscreen-doctor":
                return completed(json.dumps({"outputs": []}))
            return completed("[]")

        runner = Runner(handler).install(self)
        display._kde_state()
        display._hypr_state()
        display._sway_state()
        self.assertEqual(len(runner.kwargs), 3)
        for kwargs in runner.kwargs:
            self.assertIsInstance(kwargs.get("timeout"), (int, float))
            self.assertGreater(kwargs["timeout"], 0)
            self.assertTrue(kwargs.get("capture_output"))
            self.assertTrue(kwargs.get("text"))


class OutputsTests(unittest.TestCase):
    def setUp(self):
        self.sysfs = SysfsFixture(self)

    def test_without_a_compositor_the_edid_view_is_what_is_reported(self):
        self.sysfs.connector("card0-DP-1", "connected",
                             edid([hdr_static_metadata(0x0E)]))
        with session():
            records = display.outputs()
        self.assertEqual([r.name for r in records], ["DP-1"])
        self.assertTrue(records[0].hdr_capable)
        self.assertIsNone(records[0].hdr_enabled)
        self.assertEqual(records[0].source, "drm")

    def test_compositor_state_is_merged_onto_the_edid_capability(self):
        self.sysfs.connector("card0-DP-2", "connected",
                             edid([hdr_static_metadata(0x0E)]))
        Runner(always(completed(KSCREEN_JSON))).install(self)
        with session({"XDG_CURRENT_DESKTOP": "KDE"}, tools=["kscreen-doctor"]):
            records = {r.name: r for r in display.outputs()}
        self.assertTrue(records["DP-2"].hdr_capable)
        self.assertTrue(records["DP-2"].hdr_enabled)
        self.assertTrue(records["DP-2"].wcg_enabled)
        self.assertEqual(records["DP-2"].source, "kde")

    def test_a_compositor_cannot_invent_a_capability_the_panel_lacks(self):
        # The EDID decides hdr_capable, whatever the compositor claims.
        self.sysfs.connector("card0-DP-2", "connected",
                             edid([hdr_static_metadata(0x03)]))
        Runner(always(completed(KSCREEN_JSON))).install(self)
        with session({"XDG_CURRENT_DESKTOP": "KDE"}, tools=["kscreen-doctor"]):
            records = {r.name: r for r in display.outputs()}
        self.assertFalse(records["DP-2"].hdr_capable)
        self.assertEqual(records["DP-2"].eotf, ("SDR", "HDR"))

    def test_unknown_compositor_state_does_not_overwrite_known_values(self):
        self.sysfs.connector("card0-DP-1", "connected",
                             edid([hdr_static_metadata(0x0C)]))
        payload = json.dumps({"outputs": [{"name": "DP-1", "enabled": True}]})
        Runner(always(completed(payload))).install(self)
        with session({"XDG_CURRENT_DESKTOP": "KDE"}, tools=["kscreen-doctor"]):
            record, = display.outputs()
        self.assertTrue(record.hdr_capable)
        self.assertIsNone(record.hdr_enabled)
        self.assertIsNone(record.wcg_enabled)

    def test_disconnected_panels_survive_the_merge(self):
        self.sysfs.connector("card0-DP-1", "connected",
                             edid([hdr_static_metadata(0x0C)]))
        self.sysfs.connector("card0-HDMI-A-1", "disconnected")
        payload = json.dumps({"outputs": [{"name": "DP-1", "enabled": True,
                                           "hdr": False}]})
        Runner(always(completed(payload))).install(self)
        with session({"XDG_CURRENT_DESKTOP": "KDE"}, tools=["kscreen-doctor"]):
            records = {r.name: r for r in display.outputs()}
        self.assertFalse(records["HDMI-A-1"].connected)
        self.assertFalse(records["DP-1"].hdr_enabled)

    def test_mixed_capability_multi_monitor_setup(self):
        self.sysfs.connector("card0-DP-1", "connected",
                             edid([hdr_static_metadata(0x0E)]))
        self.sysfs.connector("card0-DP-2", "connected",
                             edid([hdr_static_metadata(0x0E)]))
        self.sysfs.connector("card0-HDMI-A-1", "connected",
                             edid([AUDIO_BLOCK]))
        self.sysfs.connector("card0-eDP-1", "disconnected")
        payload = json.dumps({"outputs": [
            {"name": "DP-1", "enabled": True, "hdr": True, "wideColorGamut": True},
            {"name": "DP-2", "enabled": True, "hdr": False, "wideColorGamut": False},
            {"name": "HDMI-A-1", "enabled": True, "hdr": False},
        ]})
        Runner(always(completed(payload))).install(self)
        with session({"XDG_CURRENT_DESKTOP": "KDE"}, tools=["kscreen-doctor"]):
            records = {r.name: r for r in display.outputs()}
        self.assertEqual(sorted(records), ["DP-1", "DP-2", "HDMI-A-1", "eDP-1"])
        self.assertTrue(records["DP-1"].hdr_enabled)
        self.assertFalse(records["DP-2"].hdr_enabled)
        self.assertTrue(records["DP-2"].hdr_capable)
        self.assertFalse(records["HDMI-A-1"].hdr_capable)

    def test_results_are_sorted_by_name_and_each_name_appears_once(self):
        for name in ("card0-HDMI-A-1", "card0-DP-3", "card0-DP-1", "card0-eDP-1"):
            self.sysfs.connector(name, "disconnected")
        with session():
            records = display.outputs()
        names = [r.name for r in records]
        self.assertEqual(names, sorted(names))
        self.assertEqual(len(names), len(set(names)))

    def test_no_connectors_and_no_compositor_gives_an_empty_list(self):
        with session():
            self.assertEqual(display.outputs(), [])


    def test_an_output_only_the_compositor_reports_is_a_whole_row(self):
        # No DRM connector behind it, so the record comes from the default and must be hashable.
        with (
            patch.object(display, "backend", return_value="kde"),
            patch.object(display, "_kde_state",
                         return_value={"DP-5": {"hdr_enabled": True}}),
        ):
            rows = display.outputs()
        self.assertEqual([r.name for r in rows], ["DP-5"])
        for row in rows:
            self.assertIsInstance(row.eotf, tuple)
            hash(row)


class HdrSkipReasonTests(unittest.TestCase):
    """The one rule for which outputs the HDR switch passes over."""

    def row(self, name="DP-1", connected=True, hdr_capable=True):
        return display.Output(name=name, connected=connected,
                              hdr_capable=hdr_capable)

    def test_an_unplugged_output_is_skipped_either_way(self):
        for enable in (True, False):
            with self.subTest(enable=enable):
                self.assertEqual(
                    display.hdr_skip_reason(self.row(connected=False),
                                            {"DP-1"}, enable),
                    "is not connected")

    def test_an_output_without_hdr_in_its_edid_is_skipped(self):
        self.assertEqual(
            display.hdr_skip_reason(self.row(hdr_capable=False), {"DP-1"}),
            "does not report HDR support in its EDID")

    def test_an_output_the_desktop_does_not_drive_is_skipped(self):
        self.assertEqual(
            display.hdr_skip_reason(self.row(), {"DP-2"}),
            "is connected, but the desktop does not use it")

    def test_an_answer_that_names_no_output_rules_each_one_out(self):
        self.assertEqual(display.hdr_skip_reason(self.row(), set()),
                         "is connected, but the desktop does not use it")

    def test_with_no_answer_from_the_compositor_nothing_is_ruled_out(self):
        self.assertIsNone(display.hdr_skip_reason(self.row(), None))

    def test_a_driven_hdr_output_is_switched(self):
        self.assertIsNone(display.hdr_skip_reason(self.row(), {"DP-1"}))

    def test_switching_off_passes_over_only_an_unplugged_output(self):
        for row in (self.row(hdr_capable=False), self.row()):
            with self.subTest(row=row):
                self.assertIsNone(
                    display.hdr_skip_reason(row, {"DP-2"}, enable=False))


class SetHdrTests(unittest.TestCase):
    def test_no_names_means_no_work_and_no_process(self):
        runner = Runner(always(completed())).install(self)
        for names in ([], "", ["", None], ()):
            with self.subTest(names=names):
                with session(tools=["kscreen-doctor"]):
                    self.assertEqual(display.set_hdr(names), [])
        self.assertEqual(runner.calls, [])

    def test_a_bare_string_is_accepted_as_a_single_output(self):
        Runner(always(completed())).install(self)
        with session({"XDG_CURRENT_DESKTOP": "KDE"}, tools=["kscreen-doctor"]):
            results = display.set_hdr("DP-1")
        self.assertEqual([name for name, _, _ in results], ["DP-1"])

    def test_kde_enables_hdr_and_wide_colour_gamut_in_one_invocation(self):
        runner = Runner(always(completed())).install(self)
        with session({"XDG_CURRENT_DESKTOP": "KDE"}, tools=["kscreen-doctor"]):
            results = display.set_hdr(["DP-1", "HDMI-A-1"], True, wcg=True)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(runner.calls[0], [
            "kscreen-doctor",
            "output.DP-1.hdr.enable", "output.DP-1.wcg.enable",
            "output.HDMI-A-1.hdr.enable", "output.HDMI-A-1.wcg.enable",
        ])
        self.assertEqual([(n, ok) for n, ok, _ in results],
                         [("DP-1", True), ("HDMI-A-1", True)])

    def test_kde_can_be_asked_to_leave_the_colour_gamut_alone(self):
        runner = Runner(always(completed())).install(self)
        with session({"XDG_CURRENT_DESKTOP": "KDE"}, tools=["kscreen-doctor"]):
            display.set_hdr(["DP-1"], True, wcg=False)
        self.assertEqual(runner.calls[0], ["kscreen-doctor",
                                           "output.DP-1.hdr.enable"])

    def test_kde_disable_uses_the_disable_verb_for_both_switches(self):
        runner = Runner(always(completed())).install(self)
        with session({"XDG_CURRENT_DESKTOP": "KDE"}, tools=["kscreen-doctor"]):
            display.set_hdr(["DP-1"], False)
        self.assertEqual(runner.calls[0], ["kscreen-doctor",
                                           "output.DP-1.hdr.disable",
                                           "output.DP-1.wcg.disable"])

    def test_kde_failure_is_reported_with_the_tool_diagnostics(self):
        Runner(always(completed("", "Error: Output DP-9 not found", 1))).install(self)
        with session({"XDG_CURRENT_DESKTOP": "KDE"}, tools=["kscreen-doctor"]):
            (name, ok, detail), = display.set_hdr(["DP-9"])
        self.assertFalse(ok)
        self.assertIn("not found", detail)

    def test_kde_detail_is_trimmed_so_it_can_be_shown_to_a_user(self):
        Runner(always(completed("", "x" * 5000, 1))).install(self)
        with session({"XDG_CURRENT_DESKTOP": "KDE"}, tools=["kscreen-doctor"]):
            (_, ok, detail), = display.set_hdr(["DP-1"])
        self.assertFalse(ok)
        self.assertLessEqual(len(detail), 200)

    def test_kde_reports_failure_when_the_tool_cannot_be_run(self):
        Runner(always(FileNotFoundError(2, "kscreen-doctor"))).install(self)
        with session({"XDG_CURRENT_DESKTOP": "KDE"}, tools=["kscreen-doctor"]):
            (_, ok, detail), = display.set_hdr(["DP-1"])
        self.assertFalse(ok)
        self.assertTrue(detail)

    def test_hyprland_issues_one_keyword_call_per_output(self):
        runner = Runner(always(completed("ok"))).install(self)
        with session({"HYPRLAND_INSTANCE_SIGNATURE": "sig"}, tools=["hyprctl"]):
            results = display.set_hdr(["DP-1", "DP-2"], True)
        self.assertEqual(len(runner.calls), 2)
        for call, name in zip(runner.calls, ("DP-1", "DP-2")):
            self.assertEqual(call[:3], ["hyprctl", "keyword", "monitor"])
            self.assertTrue(call[3].startswith(name + ","))
            self.assertTrue(call[3].endswith(",cm,hdr"))
            self.assertIn("bitdepth,10", call[3])
        self.assertTrue(all(ok for _, ok, _ in results))

    def test_hyprland_disable_returns_the_output_to_srgb(self):
        runner = Runner(always(completed("ok"))).install(self)
        with session({"HYPRLAND_INSTANCE_SIGNATURE": "sig"}, tools=["hyprctl"]):
            display.set_hdr(["DP-1"], False)
        self.assertTrue(runner.calls[0][3].endswith(",cm,srgb"))

    def test_hyprland_failure_is_reported_per_output(self):
        def handler(cmd):
            return completed("ok") if "DP-1," in cmd[3] else completed("", "", 1)

        Runner(handler).install(self)
        with session({"HYPRLAND_INSTANCE_SIGNATURE": "sig"}, tools=["hyprctl"]):
            results = display.set_hdr(["DP-1", "DP-2"])
        self.assertEqual([(n, ok) for n, ok, _ in results],
                         [("DP-1", True), ("DP-2", False)])

    def test_sway_switches_each_output_with_swaymsg(self):
        runner = Runner(always(completed())).install(self)
        with session({"SWAYSOCK": "/run/sway.sock"}, tools=["swaymsg"]):
            display.set_hdr(["DP-1", "DP-2"], True)
            display.set_hdr(["DP-1"], False)
        self.assertEqual(runner.calls, [
            ["swaymsg", "output", "DP-1", "hdr", "on"],
            ["swaymsg", "output", "DP-2", "hdr", "on"],
            ["swaymsg", "output", "DP-1", "hdr", "off"],
        ])

    def test_sway_failure_carries_the_error_text(self):
        Runner(always(completed("", "Unknown output DP-9", 1))).install(self)
        with session({"SWAYSOCK": "/run/sway.sock"}, tools=["swaymsg"]):
            (_, ok, detail), = display.set_hdr(["DP-9"])
        self.assertFalse(ok)
        self.assertIn("Unknown output", detail)

    def test_gnome_says_so_instead_of_pretending(self):
        runner = Runner(always(completed())).install(self)
        with session({"XDG_CURRENT_DESKTOP": "GNOME"}):
            results = display.set_hdr(["DP-1", "DP-2"])
        self.assertEqual(runner.calls, [])
        for _, ok, detail in results:
            self.assertFalse(ok)
            self.assertIn("Settings", detail)

    def test_an_unsupported_desktop_explains_itself(self):
        runner = Runner(always(completed())).install(self)
        with session({"XDG_CURRENT_DESKTOP": "XFCE"}):
            results = display.set_hdr(["DP-1"])
        self.assertEqual(runner.calls, [])
        (_, ok, detail), = results
        self.assertFalse(ok)
        self.assertIn("No supported way", detail)

    def test_one_result_per_requested_output_in_request_order(self):
        names = ["HDMI-A-1", "DP-1", "eDP-1"]
        sessions = [
            ({"XDG_CURRENT_DESKTOP": "KDE"}, ["kscreen-doctor"]),
            ({"HYPRLAND_INSTANCE_SIGNATURE": "sig"}, ["hyprctl"]),
            ({"SWAYSOCK": "/run/sway.sock"}, ["swaymsg"]),
            ({"XDG_CURRENT_DESKTOP": "GNOME"}, []),
            ({"XDG_CURRENT_DESKTOP": "XFCE"}, []),
        ]
        Runner(always(completed())).install(self)
        for env, tools in sessions:
            for enable in (True, False):
                with self.subTest(env=env, enable=enable):
                    with session(env, tools=tools):
                        results = display.set_hdr(list(names), enable)
                    self.assertEqual([n for n, _, _ in results], names)
                    for _, ok, detail in results:
                        self.assertIsInstance(ok, bool)
                        self.assertIsInstance(detail, str)

    def test_a_desktop_with_no_backend_never_reports_success(self):
        Runner(always(completed())).install(self)
        for env in ({"XDG_CURRENT_DESKTOP": "GNOME"},
                    {"XDG_CURRENT_DESKTOP": "XFCE"},
                    {}):
            with self.subTest(env=env):
                with session(env):
                    results = display.set_hdr(["DP-1"])
                self.assertFalse(any(ok for _, ok, _ in results))
                self.assertTrue(all(detail for _, _, detail in results))


class DescribeTests(unittest.TestCase):
    def setUp(self):
        self.sysfs = SysfsFixture(self)

    def test_the_first_line_names_the_backend(self):
        with session():
            self.assertEqual(display.describe().splitlines()[0],
                             "compositor backend: none")

    def test_each_connector_gets_a_line_with_its_capability(self):
        self.sysfs.connector("card0-DP-1", "connected",
                             edid([hdr_static_metadata(0x0E)]))
        self.sysfs.connector("card0-HDMI-A-1", "disconnected")
        with session():
            lines = display.describe().splitlines()
        self.assertEqual(len(lines), 3)
        panel = next(line for line in lines if "DP-1" in line)
        self.assertIn("connected", panel)
        self.assertIn("hdr-capable=yes", panel)
        self.assertIn("HDR/PQ/HLG", panel)
        unplugged = next(line for line in lines if "HDMI-A-1" in line)
        self.assertIn("disconnected", unplugged)
        self.assertIn("hdr-capable=no", unplugged)

    def test_live_state_is_shown_when_a_compositor_reports_it(self):
        self.sysfs.connector("card0-DP-2", "connected",
                             edid([hdr_static_metadata(0x0E)]))
        Runner(always(completed(KSCREEN_JSON))).install(self)
        with session({"XDG_CURRENT_DESKTOP": "KDE"}, tools=["kscreen-doctor"]):
            text = display.describe()
        self.assertIn("compositor backend: kde", text)
        line = next(l for l in text.splitlines() if "DP-2" in l)
        self.assertIn("hdr on", line)
        self.assertIn("wcg on", line)

    def test_live_state_is_omitted_when_the_compositor_cannot_say(self):
        self.sysfs.connector("card0-DP-1", "connected")
        with session():
            line = display.describe().splitlines()[1]
        self.assertNotIn("hdr on", line)
        self.assertNotIn("hdr off", line)

    def test_a_panel_with_no_transfer_functions_shows_a_placeholder(self):
        self.sysfs.connector("card0-DP-1", "connected", edid([AUDIO_BLOCK]))
        with session():
            self.assertIn("-", display.describe().splitlines()[1])

    def test_describe_survives_a_machine_with_no_connectors(self):
        with session():
            self.assertEqual(display.describe(), "compositor backend: none")


class NvidiaDriverTests(unittest.TestCase):
    NVIDIA_VERSION_PATH = "/proc/driver/nvidia/version"

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name)
        self.file = self.root / "version"

    def use(self, text=None):
        if text is not None:
            self.file.write_text(text)
        patcher = patch.object(display, "NVIDIA_VERSION", self.file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_driver_version_is_read_from_the_kernel_by_default(self):
        self.assertEqual(str(display.NVIDIA_VERSION), self.NVIDIA_VERSION_PATH)

    def test_another_version_file_can_be_named_from_the_environment(self):
        self.use()
        elsewhere = self.root / "elsewhere"
        elsewhere.write_text(
            "NVRM version: NVIDIA UNIX x86_64 Kernel Module  570.10.02\n")

        with patch.dict(os.environ,
                        {"WINSTEAM_NVIDIA_VERSION_FILE": str(elsewhere)}):
            self.assertEqual(display.nvidia_driver_version(), (570, 10, 2))
        with patch.dict(os.environ, {"WINSTEAM_NVIDIA_VERSION_FILE": ""}):
            self.assertIsNone(display.nvidia_driver_version())

    def test_the_connector_tree_can_be_named_from_the_environment(self):
        with patch.dict(os.environ, {"WINSTEAM_SYS_DRM": str(self.root)}):
            self.assertEqual(display.drm_root(), self.root)
            self.assertEqual(display.drm_outputs(), [])
        with patch.dict(os.environ, {"WINSTEAM_SYS_DRM": ""}):
            self.assertEqual(display.drm_root(), gpu.DRM)

    def test_no_nvidia_driver_loaded(self):
        self.use()
        self.assertIsNone(display.nvidia_driver_version())
        self.assertFalse(display.nvidia_needs_hdr_layer())

    def test_proprietary_kernel_module_version_is_parsed(self):
        self.use("NVRM version: NVIDIA UNIX x86_64 Kernel Module  "
                 "580.82.09  Wed Aug 13 21:33:04 UTC 2025\n"
                 "GCC version:  gcc version 15.2.1\n")
        self.assertEqual(display.nvidia_driver_version(), (580, 82, 9))

    def test_a_two_component_version_gets_a_zero_patch_level(self):
        self.use("NVRM version: NVIDIA UNIX x86_64 Kernel Module  550.54  "
                 "Thu Feb 22 01:44:05 UTC 2024\n")
        self.assertEqual(display.nvidia_driver_version(), (550, 54, 0))

    def test_unparseable_content_is_reported_as_no_driver(self):
        for text in ("", "\n", "something else entirely\n",
                     "NVRM version: NVIDIA UNIX x86_64 Kernel Module\n"):
            with self.subTest(text=text):
                self.setUp()
                self.use(text)
                self.assertIsNone(display.nvidia_driver_version())

    def test_undecodable_content_does_not_crash(self):
        self.file.write_bytes(b"NVRM version: Kernel Module  \xff\xfe 550.54\n")
        self.use()
        self.assertIsNone(display.nvidia_driver_version())

    def test_drivers_older_than_native_hdr_wsi_need_the_layer(self):
        older = (display.NVIDIA_HDR_NATIVE[0] - 1,
                 display.NVIDIA_HDR_NATIVE[1] + 40, 0)
        self.use("NVRM version: NVIDIA UNIX x86_64 Kernel Module  "
                 "%d.%d.%02d  Release Build\n" % older)
        self.assertEqual(display.nvidia_driver_version(), older)
        self.assertTrue(display.nvidia_needs_hdr_layer())

    def test_the_first_driver_with_native_hdr_wsi_does_not_need_the_layer(self):
        self.use("NVRM version: NVIDIA UNIX x86_64 Kernel Module  "
                 "%d.%d.%02d  Release Build\n" % display.NVIDIA_HDR_NATIVE)
        self.assertEqual(display.nvidia_driver_version(),
                         display.NVIDIA_HDR_NATIVE)
        self.assertFalse(display.nvidia_needs_hdr_layer())

    def test_newer_drivers_do_not_need_the_layer(self):
        newer = (display.NVIDIA_HDR_NATIVE[0] + 15, 12, 4)
        self.use("NVRM version: NVIDIA UNIX x86_64 Kernel Module  "
                 "%d.%d.%02d  Release Build\n" % newer)
        self.assertFalse(display.nvidia_needs_hdr_layer())

    def test_the_layer_decision_follows_the_parsed_version_exactly(self):
        boundary = display.NVIDIA_HDR_NATIVE
        candidates = [
            (boundary[0] - 1, boundary[1], boundary[2]),
            (boundary[0], boundary[1] - 1, boundary[2]),
            (boundary[0], boundary[1], boundary[2] - 1),
            boundary,
            (boundary[0], boundary[1], boundary[2] + 1),
            (boundary[0], boundary[1] + 1, 0),
            (boundary[0] + 1, 0, 0),
        ]
        for version in candidates:
            with self.subTest(version=version):
                self.setUp()
                self.use("NVRM version: NVIDIA UNIX x86_64 Kernel Module  "
                         "%d.%d.%02d  Release Build\n" % version)
                self.assertEqual(display.nvidia_needs_hdr_layer(),
                                 version < boundary)


class NvidiaHdrReleaseTextTests(unittest.TestCase):
    """The NVIDIA release that presents HDR by itself is one value; the option texts use it."""

    SOURCE = Path(__file__).resolve().parents[1] / "winsteam/game_env/options.py"

    def build(self, release):
        import re
        import sys
        import types

        source, count = re.subn(r"^NVIDIA_HDR_NATIVE = \(.*\)$",
                                f"NVIDIA_HDR_NATIVE = {release!r}",
                                self.SOURCE.read_text(), flags=re.M)
        self.assertEqual(count, 1, "the release is no longer written once")
        module = types.ModuleType("options_with_another_release")
        sys.modules[module.__name__] = module
        self.addCleanup(sys.modules.pop, module.__name__, None)
        exec(compile(source, str(self.SOURCE), "exec"), module.__dict__)
        return {option.pair: option.detail for option in module.ENV_OPTIONS}

    def test_both_texts_name_the_release_they_are_built_from(self):
        texts = self.build((601, 2, 0))

        for pair in ("DXVK_HDR=1", "ENABLE_HDR_WSI=1"):
            with self.subTest(pair=pair):
                self.assertIn("NVIDIA drivers older than 601.2.0", texts[pair])
                self.assertNotIn("595", texts[pair])

    def test_the_comparison_uses_the_same_value(self):
        from winsteam.game_env import options

        self.assertIs(display.NVIDIA_HDR_NATIVE, options.NVIDIA_HDR_NATIVE)
        shipped = {o.pair: o.detail for o in options.ENV_OPTIONS}
        said = ".".join(map(str, display.NVIDIA_HDR_NATIVE))
        self.assertIn(f"older than {said}", shipped["DXVK_HDR=1"])
        self.assertIn(f"older than {said}", shipped["ENABLE_HDR_WSI=1"])


class ModuleContractTests(unittest.TestCase):
    def test_connectors_are_read_from_the_tree_the_cards_are_read_from(self):
        # The DRM tree given to winsteam.gpu is the tree the connectors are read from too.
        with tempfile.TemporaryDirectory() as tmp:
            connector = Path(tmp) / "card7-DP-9"
            connector.mkdir()
            (connector / "status").write_text("connected\n")
            with patch.object(gpu, "DRM", Path(tmp)), \
                    patch.dict(os.environ, {"WINSTEAM_SYS_DRM": ""}):
                names = [o["name"] for o in display.drm_outputs()]

        self.assertEqual(names, ["DP-9"])
        self.assertIs(display.drm_root, gpu.drm_root)

    def test_the_command_line_summary_is_printable_without_a_desktop(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(gpu, "DRM", Path(tmp)), session():
                buffer = io.StringIO()
                with contextlib.redirect_stdout(buffer):
                    print(display.describe())
        self.assertIn("compositor backend", buffer.getvalue())


class NvidiaOpenModuleTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.file = Path(self.dir.name) / "version"

    def use(self, text):
        self.file.write_text(text)
        patcher = patch.object(display, "NVIDIA_VERSION", self.file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_open_kernel_module_version_is_parsed(self):
        # The open module names the architecture between "Kernel Module" and the version.
        self.use("NVRM version: NVIDIA UNIX Open Kernel Module for x86_64  "
                 "610.57.04  Release Build  (root@archlinux)\n")
        self.assertEqual(display.nvidia_driver_version(), (610, 57, 4))
        self.assertFalse(display.nvidia_needs_hdr_layer())

    def test_an_old_open_module_still_needs_the_layer(self):
        self.use("NVRM version: NVIDIA UNIX Open Kernel Module for aarch64  "
                 "570.86.16  Release Build\n")
        self.assertEqual(display.nvidia_driver_version(), (570, 86, 16))
        self.assertTrue(display.nvidia_needs_hdr_layer())

    def test_both_module_spellings_agree_on_the_same_version(self):
        for text in (
            "NVRM version: NVIDIA UNIX x86_64 Kernel Module  610.57.04  x\n",
            "NVRM version: NVIDIA UNIX Open Kernel Module for x86_64  "
            "610.57.04  x\n",
        ):
            with self.subTest(text=text):
                self.file.write_text(text)
                with patch.object(display, "NVIDIA_VERSION", self.file):
                    self.assertEqual(
                        display.nvidia_driver_version(), (610, 57, 4)
                    )


class MalformedEdidTests(unittest.TestCase):
    def base_block(self):
        return bytes(128)

    def test_a_truncated_extension_block_does_not_raise(self):
        edid = self.base_block() + bytes(
            [0x02, 0x03, 0x30, 0x00, (1 << 5) | 3, 0x01, 0x02, 0x03]
        )
        self.assertEqual(display._edid_hdr(edid), (False, ()))

    def test_a_data_block_running_past_the_end_does_not_raise(self):
        block = bytearray(128)
        block[0], block[1], block[2] = 0x02, 0x03, 0x7F
        block[126] = (7 << 5) | 3
        block[127] = 0x06
        self.assertEqual(display._edid_hdr(self.base_block() + bytes(block)),
                         (False, ()))

    def test_a_well_formed_hdr_block_is_still_read(self):
        block = bytearray(128)
        block[0], block[1], block[2] = 0x02, 0x03, 0x08
        block[4] = (7 << 5) | 3
        block[5] = 0x06
        block[6] = 0x0C
        capable, names = display._edid_hdr(self.base_block() + bytes(block))
        self.assertTrue(capable)
        self.assertTrue(names)


class DesktopToolEnvironmentTests(unittest.TestCase):
    """A Qt platform chosen for WinSteam's windows must not reach kscreen-doctor, a Qt program."""

    DESKTOP = {"XDG_CURRENT_DESKTOP": "KDE", "WAYLAND_DISPLAY": "wayland-7"}
    ASKS = {
        "outputs": lambda: display.outputs(),
        "primary": lambda: display.primary_output(),
        "switch": lambda: display.set_hdr(["DP-2"]),
    }

    def ask_all(self, platform):
        reply = completed(plasma(("DP-2", 1, True, True)))
        runner = Runner(always(reply)).install(self)
        seen = {}
        with session({**self.DESKTOP, "QT_QPA_PLATFORM": platform},
                     tools=["kscreen-doctor"]):
            for name, ask in self.ASKS.items():
                before = len(runner.kwargs)
                ask()
                seen[name] = [kw.get("env") for kw in runner.kwargs[before:]]
            seen["ours"] = os.environ.get("QT_QPA_PLATFORM")
        return seen

    def test_no_kscreen_doctor_call_inherits_the_qt_platform(self):
        for platform in ("offscreen", "xcb"):
            seen = self.ask_all(platform)
            for name in self.ASKS:
                with self.subTest(platform=platform, ask=name):
                    self.assertTrue(seen[name])
                    for given in seen[name]:
                        self.assertIsNotNone(given)
                        self.assertNotIn("QT_QPA_PLATFORM", given)

    def test_the_rest_of_the_environment_reaches_the_tool(self):
        seen = self.ask_all("offscreen")
        for name in self.ASKS:
            with self.subTest(ask=name):
                for given in seen[name]:
                    self.assertEqual(given, self.DESKTOP)

    def test_winsteams_own_environment_keeps_its_qt_platform(self):
        self.assertEqual(self.ask_all("offscreen")["ours"], "offscreen")

    def test_a_real_tool_answers_while_the_qt_platform_is_set(self):
        script = ("#!/bin/sh\n"
                  "[ -z \"${QT_QPA_PLATFORM+set}\" ] || { echo '{\"outputs\": []}'; exit 0; }\n"
                  "echo '" + plasma(("DP-9", 1, True, True)) + "'\n")
        with tempfile.TemporaryDirectory() as tmp:
            tool = Path(tmp) / "kscreen-doctor"
            tool.write_text(script)
            tool.chmod(0o755)
            env = {"XDG_CURRENT_DESKTOP": "KDE", "QT_QPA_PLATFORM": "offscreen",
                   "PATH": tmp + os.pathsep + "/usr/bin" + os.pathsep + "/bin"}
            with patch.dict(os.environ, env, clear=True):
                self.assertEqual(display.primary_output(), "DP-9")


class CompositorShapeTests(unittest.TestCase):
    def reply(self, stdout):
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    def test_kde_json_of_the_wrong_shape_is_ignored(self):
        for payload in ("[]", '"text"', "42", "null"):
            with self.subTest(payload=payload):
                with patch.object(display, "_run", return_value=self.reply(payload)):
                    self.assertEqual(display._kde_state(), {})

    def test_hyprland_json_of_the_wrong_shape_is_ignored(self):
        for payload in ("{}", '["DP-1"]', "7"):
            with self.subTest(payload=payload):
                with patch.object(display, "_run", return_value=self.reply(payload)):
                    self.assertEqual(display._hypr_state(), {})

    def test_sway_json_of_the_wrong_shape_is_ignored(self):
        for payload in ("{}", '["DP-1"]', "null"):
            with self.subTest(payload=payload):
                with patch.object(display, "_run", return_value=self.reply(payload)):
                    self.assertEqual(display._sway_state(), {})



class ReadmeHdrTests(unittest.TestCase):
    """The README names a desktop for HDR switching only when a launch can switch it there."""

    README = (Path(__file__).resolve().parent.parent / "README.md").read_text()
    BACKENDS = {"KDE Plasma": "kde", "GNOME": "gnome", "Hyprland": "hyprland", "Sway": "sway"}

    def named(self):
        """The desktops in the README's sentence on HDR switching."""
        sentence = re.search(r"HDR switching supports ([^.;]+)[.;]", self.README)
        self.assertIsNotNone(sentence, "the README no longer says where HDR switching works")
        return [name.strip() for name in re.split(r",| and ", sentence.group(1)) if name.strip()]

    def switched(self, backend):
        """Whether a launch reports success there when the desktop's tool accepts the request."""
        accepted = SimpleNamespace(returncode=0, stdout="", stderr="")
        with patch.object(display, "backend", return_value=backend), \
                patch.object(display, "_run", return_value=accepted):
            return [ok for _name, ok, _detail in display.set_hdr(["DP-1"], True)]

    def test_every_desktop_it_names_can_be_switched_from_a_launch(self):
        named = self.named()

        self.assertGreaterEqual(len(named), 3)
        for name in named:
            with self.subTest(desktop=name):
                self.assertIn(name, self.BACKENDS)
                self.assertEqual(self.switched(self.BACKENDS[name]), [True])

    def test_gnome_is_told_to_turn_hdr_on_by_hand(self):
        self.assertEqual(self.switched("gnome"), [False])
        self.assertNotIn("GNOME", self.named())
        self.assertIn("on GNOME, turn HDR on in Settings > Displays before a launch.", self.README)


if __name__ == "__main__":
    unittest.main()
