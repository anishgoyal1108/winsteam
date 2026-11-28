"""The overlay harness sends host input to WinSteam windows only.

ydotool is a uinput device: a key it presses goes to whatever window the
compositor has focused. The harness runs on a desktop somebody is using, and
on 2026-11-26 a Shift+Tab meant for a game landed in the user's terminal
because the window activation lost the race against their click.

So what is under test is the property that prevents it: a key press or a
click goes out only while the focused window belongs to the WinSteam Wine
session (decided by the window's process, not its caption), a click also
needs the pointer inside that window, and a key release is never withheld.
"""

import contextlib
import copy
import importlib.util
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "overlay_harness", ROOT / "overlay-harness.py")
harness = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(harness)

GAME = {"caption": "Outlast", "pid": 4242, "x": 1920, "y": 0,
        "w": 1920, "h": 1080}
TERMINAL = {"caption": "Steam notes : vim — Konsole", "pid": 77, "x": 0,
            "y": 0, "w": 1920, "h": 1080}


class Guarded(unittest.TestCase):
    """ydotool() with the compositor and the process table stubbed out."""

    def setUp(self):
        self.sent = []
        self.active = GAME
        self.cursor = (2880, 540)
        for name, fake in (
                ("run_quiet", self.run_quiet),
                ("kwin_active_window", lambda: self.active),
                ("kwin_cursor_pos", lambda: self.cursor),
                ("session_pid", lambda pid: pid == GAME["pid"]),
                ("log", lambda msg: None)):
            p = patch.object(harness, name, fake)
            p.start()
            self.addCleanup(p.stop)

    def run_quiet(self, cmd, timeout=120):
        self.sent.append(cmd)
        return 0, ""

    def test_a_key_goes_to_the_focused_game(self):
        self.assertTrue(harness.ydotool("key", "42:1", "15:1"))
        self.assertEqual(self.sent, [["ydotool", "key", "42:1", "15:1"]])

    def test_a_key_is_withheld_from_somebody_elses_window(self):
        # The caption says "Steam"; the process is not the session's.
        self.active = TERMINAL
        self.assertFalse(harness.ydotool("key", "42:1", "15:1"))
        self.assertEqual(self.sent, [])

    def test_a_key_is_withheld_when_nothing_has_focus(self):
        self.active = {}
        self.assertFalse(harness.ydotool("key", "28:1", "28:0"))
        self.assertEqual(self.sent, [])

    def test_a_key_is_withheld_when_focus_cannot_be_read(self):
        self.active = None
        self.assertFalse(harness.ydotool("key", "28:1", "28:0"))
        self.assertEqual(self.sent, [])

    def test_a_release_is_sent_whoever_has_focus(self):
        # Withholding it would leave Shift+Tab held in the user's window.
        self.active = TERMINAL
        self.assertTrue(harness.ydotool("key", "15:0", "42:0"))
        self.assertEqual(self.sent, [["ydotool", "key", "15:0", "42:0"]])

    def test_a_click_needs_the_pointer_inside_the_game(self):
        self.assertTrue(harness.ydotool("click", "0xC0"))
        self.cursor = (400, 300)          # the other monitor
        self.assertFalse(harness.ydotool("click", "0xC0"))
        self.cursor = None                # position unreadable
        self.assertFalse(harness.ydotool("click", "0xC0"))
        self.assertEqual(self.sent, [["ydotool", "click", "0xC0"]])

    def test_a_click_is_withheld_from_somebody_elses_window(self):
        self.active, self.cursor = TERMINAL, (400, 300)
        self.assertFalse(harness.ydotool("click", "0xC0"))
        self.assertEqual(self.sent, [])

    def test_pointer_moves_are_not_gated(self):
        self.active = TERMINAL
        self.assertTrue(harness.ydotool("mousemove", "-x", "3", "-y", "3"))
        self.assertEqual(len(self.sent), 1)

    def test_no_capture_of_somebody_elses_window(self):
        self.active = TERMINAL
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(harness.screenshot(Path(d) / "shot.png"))
        self.assertEqual(self.sent, [])

    def test_the_capture_is_of_the_active_window(self):
        with tempfile.TemporaryDirectory() as d:
            harness.screenshot(Path(d) / "shot.png")
        self.assertEqual(self.sent[0][:4], ["spectacle", "-b", "-n", "-a"])


class OutsideWindowsStayUnnamed(unittest.TestCase):
    """What the guard says when it refuses names no window outside the
    session. Their captions are whatever the person at this desktop has
    open, and the guard's words go into run logs and result files."""

    def setUp(self):
        self.logged = []
        for name, fake in (
                ("run_quiet", lambda cmd, timeout=120: (0, "")),
                ("kwin_active_window", lambda: TERMINAL),
                ("kwin_cursor_pos", lambda: (400, 300)),
                ("session_pid", lambda pid: pid == GAME["pid"]),
                ("log", self.logged.append)):
            p = patch.object(harness, name, fake)
            p.start()
            self.addCleanup(p.stop)

    def test_the_refusal_names_the_process_not_the_caption(self):
        ok, what, _win = harness.input_focus()
        self.assertFalse(ok)
        self.assertNotIn(TERMINAL["caption"], what)
        self.assertIn(f"pid {TERMINAL['pid']}", what)

    def test_a_withheld_key_logs_no_caption(self):
        self.assertFalse(harness.ydotool("key", "42:1", "15:1"))
        self.assertTrue(self.logged)
        self.assertEqual(
            [m for m in self.logged if TERMINAL["caption"] in m], [])

    def test_a_skipped_capture_logs_no_caption(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(harness.screenshot(Path(d) / "shot.png"))
        self.assertTrue(self.logged)
        self.assertEqual(
            [m for m in self.logged if TERMINAL["caption"] in m], [])


class SessionMembership(unittest.TestCase):
    """A process belongs to the session when its WINEPREFIX is the session's."""

    def test_this_process_follows_its_own_environment(self):
        # /proc/<pid>/environ is the environment the process STARTED with,
        # so the answer for this process is fixed; compare against that.
        started = dict(
            item.split(b"=", 1) for item in
            Path(f"/proc/{os.getpid()}/environ").read_bytes().split(b"\0")
            if b"=" in item)
        own = started.get(b"WINEPREFIX", b"").rstrip(b"/")
        expected = own == os.fsencode(str(harness.env.prefix)).rstrip(b"/")
        self.assertEqual(harness.session_pid(os.getpid()), expected)

    def test_a_trailing_slash_does_not_matter(self):
        prefix = str(harness.env.prefix).rstrip("/")
        for value in (prefix, prefix + "/"):
            blob = b"HOME=/x\0WINEPREFIX=" + os.fsencode(value) + b"\0"
            with patch.object(Path, "read_bytes", return_value=blob):
                self.assertTrue(harness.session_pid(1))

    def test_another_prefix_or_none_is_not_the_session(self):
        for blob in (b"WINEPREFIX=/somewhere/else/pfx\0", b"HOME=/x\0", b""):
            with patch.object(Path, "read_bytes", return_value=blob):
                self.assertFalse(harness.session_pid(1))

    def test_an_unreadable_or_absent_process_is_not_the_session(self):
        self.assertFalse(harness.session_pid(0))
        self.assertFalse(harness.session_pid(None))
        with patch.object(Path, "read_bytes", side_effect=PermissionError):
            self.assertFalse(harness.session_pid(1))


class Backend(unittest.TestCase):
    """Which build a mapped DLL is, by content."""

    def test_both_bitnesses_of_dxvk_are_dxvk(self):
        with tempfile.TemporaryDirectory() as d:
            tool = Path(d)
            for arch, dll in (("i386-windows", "d3d9.dll"),
                              ("x86_64-windows", "d3d9.dll"),
                              ("i386-windows", "d3d8.dll"),
                              ("x86_64-windows", "d3d8.dll")):
                f = tool / "files" / "lib" / "wine" / "dxvk" / arch / dll
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(arch + dll)
            fake = type("E", (), {"tool_dir": tool,
                                  "cache": tool / "cache"})()
            with patch.object(harness, "env", fake):
                refs = harness.reference_hashes()
            for arch in ("i386-windows", "x86_64-windows"):
                base = tool / "files" / "lib" / "wine" / "dxvk" / arch
                self.assertEqual(
                    refs[harness.sha256(base / "d3d9.dll")], "dxvk-d3d9")
                self.assertEqual(
                    refs[harness.sha256(base / "d3d8.dll")], "dxvk-d3d8")


class GameProcess(unittest.TestCase):
    """Finding the process that renders the game in a fake /proc."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.proc = Path(self.tmp.name)
        self.session = set()
        for name, fake in (
                ("session_pid", lambda pid: pid in self.session),):
            p = patch.object(harness, name, fake)
            p.start()
            self.addCleanup(p.stop)
        real_scandir = os.scandir
        p = patch.object(harness.os, "scandir",
                         lambda _path: real_scandir(self.proc))
        p.start()
        self.addCleanup(p.stop)

    def add(self, pid, cmdline, cwd, comm=b"", start=100, session=True):
        d = self.proc / str(pid)
        d.mkdir()
        (d / "cmdline").write_bytes(cmdline)
        (d / "comm").write_bytes(comm + b"\n")
        stat = [b"0"] * 30
        stat[19] = str(start).encode()
        (d / "stat").write_bytes(
            str(pid).encode() + b" (x) " + b" ".join(stat))
        os.symlink(cwd, d / "cwd")
        if session:
            self.session.add(pid)

    def test_a_relative_path_child_is_found_by_its_working_directory(self):
        # Outlast as measured: no name anywhere, argv[0] empty.
        lib = "/home/u/Steam/steamapps/common"
        self.add(900, b"\0-installed\0-seekfreeloadingpcconsole\0",
                 lib + "/Outlast")
        self.add(901, b"C:\\Steam\\steam.exe\0", "/home/u/pfx/Steam")
        self.assertEqual(
            harness.resolve_game_pid("OutlastLauncher.exe", "Outlast"), 900)

    def test_the_working_directory_alone_is_not_enough(self):
        # A terminal somebody opened in the game's folder is not the game.
        self.add(77, b"zsh\0", "/home/u/Steam/steamapps/common/Outlast",
                 comm=b"zsh", session=False)
        self.assertIsNone(
            harness.resolve_game_pid("OutlastLauncher.exe", "Outlast"))

    def test_a_longer_install_name_is_another_game(self):
        self.add(900, b"\0-installed\0",
                 "/home/u/Steam/steamapps/common/Outlast 2")
        self.assertIsNone(
            harness.resolve_game_pid("OutlastLauncher.exe", "Outlast"))

    def test_the_newest_match_wins(self):
        lib = "/home/u/Steam/steamapps/common/Outlast"
        self.add(900, b"\0-a\0", lib, start=100)
        self.add(950, b"\0-b\0", lib + "/Binaries/Win64", start=200)
        self.assertEqual(
            harness.resolve_game_pid("OutlastLauncher.exe", "Outlast"), 950)


class RunRecordTests(unittest.TestCase):
    """run_one on the path where no game process appears: the record is
    saved, and the session stopped, only once every piece of evidence the
    run gathers afterwards is in it."""

    def test_a_launch_without_a_game_saves_its_evidence_with_the_record(self):
        order = []
        saved = []

        class Sampler:
            def __init__(self, _installdir):
                pass

            def start(self):
                return self

            def stop(self):
                return ["order"]

        def prepare_title(_info, _root, rec):
            rec["evidence"]["prepare"] = ["noted"]

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            stubs = {
                "REPO": repo,
                "OUT_DIR": repo / "out",
                "check": lambda *_a: 0,
                "run_quiet": lambda *_a, **_k: (0, ""),
                "installed_games": lambda *_a: {"220": ("Game", "Game")},
                "game_install_root": lambda _d: repo / "game",
                "title_info": lambda *_a: {"env": {}, "conf": {},
                                           "window": "", "frame_timeout": 1},
                "configure_conf": lambda *_a, **_k: None,
                "prepare_title": prepare_title,
                "clear_d7vk_logs": lambda: None,
                "prefix_d3d9_hash": lambda: "hash",
                "prefix_legacy_hashes": lambda: {},
                "dxvk_d3d9_hash": lambda: "hash",
                "renderer_snapshots": lambda: {},
                "snapshot": lambda _p: (0, 0.0),
                "steam_logs": lambda: repo,
                "proton_log_path": lambda: repo / "proton.log",
                "launch_session": lambda *_a, **_k: None,
                "wait_for_game": lambda *_a, **_k: (None, None),
                "ModuleOrderSampler": Sampler,
                "collect_d7vk_logs": lambda *_a: order.append("d7vk logs"),
                "stop_session": lambda: order.append("stop"),
                "append_result": lambda rec: (order.append("record"),
                                              saved.append(copy.deepcopy(rec))),
                "log": lambda _m: None,
            }
            with contextlib.ExitStack() as stack:
                for name, value in stubs.items():
                    stack.enter_context(patch.object(harness, name, value))
                stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                harness.run_one("220", "d7vk", keep_session=False,
                                force=False, no_restart=True)

        self.assertEqual(order, ["d7vk logs", "record", "stop"])
        record, = saved
        self.assertEqual(record["evidence"]["module_order"], ["order"])
        self.assertEqual(record["d3d9_after"], "hash")
        self.assertIs(record["signals"]["d3d9_hash"], True)
        self.assertEqual(record["evidence"]["prepare"], ["noted"])
        self.assertEqual(record["evidence"]["prepare_in_session"], [])
        self.assertEqual(record["notes"],
                         ["game process never resolved from console_log"])


if __name__ == "__main__":
    unittest.main()
