"""The overlay harness from any folder: results go where they are sent, commands start in the home folder."""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "overlay-harness.py"
APPID = "4815163"
GAME = ("Fixture Game", "Fixture")
SHOWN = "Showing overlay\n"

# Writes down where it was started and which install its caller found, and runs nothing.
ENTRY_POINT = """#!/bin/sh
printf '%s\\n%s\\n' "$(pwd -P)" "$WINSTEAM_HOME" > "{record}"
"""


class Commands:
    """Stands in for starting processes: notes each command and its folder, and answers for it."""

    def __init__(self):
        self.seen = []
        self.codes = {}
        self.starts = {}

    def note(self, command, options):
        self.seen.append(([str(word) for word in command], options.get("cwd")))

    def run(self, command, **options):
        self.note(command, options)
        code = next((code for word, code in self.codes.items() if word in command), 0)
        return subprocess.CompletedProcess(command, code, "", "")

    def start(self, command, **options):
        self.note(command, options)
        for word, act in self.starts.items():
            if any(word in str(part) for part in command):
                act()
        return SimpleNamespace(pid=4242, poll=lambda: 0, kill=lambda: None,
                               communicate=lambda timeout=None: ("hotkey: sent\n", None))

    def scripts(self):
        """Every word of a command that names a file of the tree, as it was written."""
        return [word for command, _folder in self.seen for word in command
                if word.endswith((".sh", ".py"))]


class Sampler:
    def __init__(self, installdir):
        pass

    def start(self):
        return self

    def stop(self):
        return []


class HarnessCase(unittest.TestCase):
    """The harness with a home and an out folder of the test's, started from a third folder, not its own."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.base)
        self.home = self.base / "home"
        self.home.mkdir()
        self.out = self.base / "results"
        kept = {key: value for key, value in os.environ.items()
                if not key.startswith("WINSTEAM_")}
        self.use(patch.dict(os.environ, {**kept, **self.environment()}, clear=True))
        spec = importlib.util.spec_from_file_location("overlay_harness_folders", SOURCE)
        self.harness = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.harness)
        self.logs = self.base / "client" / "logs"
        self.logs.mkdir(parents=True)
        self.stand_in("env", SimpleNamespace(
            tool="a-build", tool_dir=self.base / "steam" / "compatibilitytools.d" / "a-build",
            steam_dir=self.base / "client", steam_root=self.base / "steam",
            prefix_root=self.base / "prefix", prefix=self.base / "prefix" / "pfx",
            cache=self.base / "cache", cfg={}, appid="7777773",
            active_runtime_dir=lambda: self.base / "runtime"))
        self.stand_in("log", lambda message: None)
        self.use(patch.object(self.harness.time, "sleep", lambda seconds: None))

    def environment(self):
        return {"HOME": str(self.home), "WINSTEAM_HARNESS_OUT": str(self.out)}

    def use(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def stand_in(self, name, value):
        self.use(patch.object(self.harness, name, value))

    def recorded(self):
        commands = Commands()
        self.use(patch.object(self.harness.subprocess, "run", commands.run))
        self.use(patch.object(self.harness.subprocess, "Popen", commands.start))
        return commands


class RunCase(HarnessCase):
    """One run over a game that is only files: the launch writes the logs a real one leaves."""

    def setUp(self):
        super().setUp()
        self.commands = self.recorded()
        self.real_check = self.harness.check
        self.held = []
        self.renderer_log = self.logs / "gameoverlay_renderer.txt"
        for word in ("winsteam-game.sh", "winsteam-url-handler.sh"):
            self.commands.starts[word] = self.launched
        self.commands.starts["inprefix"] = self.drawn
        self.commands.codes["--status"] = 1
        for name, value in (
                ("check", lambda appid, renderer: 0),
                ("installed_games", lambda *given: {APPID: GAME}),
                ("game_install_root", lambda installdir: None),
                ("configure_conf", lambda *given, **named: None),
                ("prepare_title", lambda *given: None),
                ("prefix_d3d9_hash", lambda: "same"),
                ("dxvk_d3d9_hash", lambda: "same"),
                ("prefix_legacy_hashes", lambda: {}),
                ("ModuleOrderSampler", Sampler),
                ("wait_for_game", lambda *given, **named: (4242, GAME[1])),
                ("wait_for_frame", lambda *given: (True, "a window", [])),
                ("resolve_game_pid", lambda *given: 4242),
                ("console_overlay_ui_started", lambda size: True),
                ("backend_verdict", lambda *given: (True, [])),
                ("legacy_module_providers", lambda pid: {}),
                ("overlay_chain", lambda *given: []),
                ("loaddll_events", lambda *given: {}),
                ("hotkey_exe", lambda: self.out / "hotkey.exe"),
                ("kwin_activate", lambda *given: True),
                ("input_focus", lambda: (True, "", {})),
                ("ydotool", self.key),
                ("screenshot", self.shot)):
            self.stand_in(name, value)

    def launched(self):
        self.renderer_log.write_text(f"GameID = {APPID}, hooking\n")
        (self.logs / "gameoverlay_ui.txt").write_text("started\n")
        temp = self.base / "prefix" / "pfx" / "drive_c" / "windows" / "temp"
        temp.mkdir(parents=True, exist_ok=True)
        (temp / "game_ddraw.log").write_text("info:    ddraw.option = 1\n")

    def drawn(self):
        with self.renderer_log.open("a") as log:
            log.write(SHOWN)

    def key(self, *given):
        self.held.append(given)
        return True

    def shot(self, destination):
        destination.write_bytes(b"picture")
        return True

    def run_one(self, renderer="dxvk", **named):
        try:
            code = self.harness.run_one(APPID, renderer, named.pop("keep_session", False),
                                        False, **named)
        except ValueError as stopped:
            self.fail(f"the run stopped before its verdict: {stopped}")
        record = json.loads((self.out / "run-results.jsonl").read_text().splitlines()[-1])
        return code, record

    def assertInTheOutFolder(self, name, ending):
        self.assertEqual((Path(name).parent, Path(name).is_file()), (self.out, True), name)
        self.assertTrue(name.endswith(ending), name)


class EvidenceTests(RunCase):
    """What a record says of its files, with the out folder nowhere near the harness."""

    def test_a_run_reaches_its_verdict_and_names_its_files_by_their_whole_paths(self):
        code, record = self.run_one()

        self.assertEqual((code, record["verdict"]), (0, "PASS"))
        evidence = record["evidence"]
        self.assertInTheOutFolder(evidence["launch_log"], f"run-{record['tag']}-launch.log")
        self.assertInTheOutFolder(evidence["gameoverlay_renderer.txt"],
                                  f"run-{record['tag']}-gameoverlay_renderer.txt")
        self.assertInTheOutFolder(evidence["gameoverlay_ui.txt"],
                                  f"run-{record['tag']}-gameoverlay_ui.txt")
        self.assertInTheOutFolder(evidence["screenshot"], f"run-{record['tag']}-overlay.png")

    def test_a_picture_taken_while_a_real_key_is_held_is_named_the_same_way(self):
        del self.commands.starts["inprefix"]

        def key(*given):
            if not self.held:
                self.drawn()
            return self.key(*given)

        self.stand_in("ydotool", key)

        code, record = self.run_one()

        self.assertEqual((code, record["verdict"]), (0, "PASS"))
        self.assertIn("hotkey: real Shift+Tab held (ydotool)", record["evidence"]["injector"])
        self.assertInTheOutFolder(record["evidence"]["screenshot"],
                                  f"run-{record['tag']}-overlay.png")

    def test_the_logs_of_the_older_direct3d_path_are_named_the_same_way(self):
        _code, record = self.run_one("d7vk")

        self.assertEqual(len(record["evidence"]["ddraw_logs"]), 1)
        self.assertInTheOutFolder(record["evidence"]["ddraw_logs"][0],
                                  f"run-{record['tag']}-ddraw-game_ddraw.log")
        self.assertEqual(record["d7vk_options"], ["ddraw.option = 1"])


class CommandTests(RunCase):
    """Where the harness starts its commands, and how it names the scripts of the tree."""

    def assertStartedFromHome(self, *expected):
        self.assertTrue(self.commands.seen)
        for command, folder in self.commands.seen:
            with self.subTest(command=" ".join(command)[:80]):
                self.assertEqual(str(folder), str(self.home))
                self.assertEqual([word for word in command if word.startswith("./")], [])
        for script in self.commands.scripts():
            with self.subTest(script=script):
                self.assertTrue(Path(script).is_absolute(), script)
                self.assertTrue(Path(script).is_file(), script)
                self.assertIn(ROOT, Path(script).parents)
        self.assertEqual({str(Path(script).relative_to(ROOT))
                          for script in self.commands.scripts()
                          if ROOT in Path(script).parents}, set(expected))

    def test_a_run_with_its_own_session(self):
        self.run_one()

        self.assertStartedFromHome("winsteam-game.sh", "overlay-harness.py",
                                   "winsteam-url-handler.sh", "winsteam-stop.sh")

    def test_a_run_into_the_live_session(self):
        self.commands.codes["--status"] = 0

        self.run_one("d7vk", no_restart=True)

        self.assertStartedFromHome("winsteam-stop.sh", "winsteam_renderer.py",
                                   "winsteam-url-handler.sh", "overlay-harness.py")
        self.assertIn(["sh", str(ROOT / "winsteam-stop.sh")], [command for command, _folder
                                                              in self.commands.seen])

    def test_the_checks_before_a_run(self):
        for name, value in (("check", self.real_check),
                            ("steam_game_metadata", lambda: {}),
                            ("install_state", lambda *given: self.harness.READY)):
            self.stand_in(name, value)

        with contextlib.redirect_stdout(io.StringIO()):
            self.harness.check(APPID, "d7vk")

        self.assertStartedFromHome("patches/40-d7vk-steam-overlay.sh", "winsteam_renderer.py")

    def test_an_install_sent_to_the_client(self):
        self.commands.codes[f"steam://validate/{APPID}"] = 1
        self.stand_in("steam_game_metadata", lambda: {})

        self.assertEqual(self.harness.install_one(APPID, verb="validate"), 1)

        self.assertStartedFromHome("winsteam-url-handler.sh")


class InPrefixTests(HarnessCase):
    """A helper program is started through the tree's own environment file, from the home folder."""

    def environment(self):
        return {**super().environment(),
                "XDG_CONFIG_HOME": str(self.home / "config"),
                "WINSTEAM_CONFIG": str(self.base / "config"),
                "WINSTEAM_STATE": str(self.base / "state"),
                "WINSTEAM_CACHE": str(self.base / "cache"),
                "WINSTEAM_STEAM_ROOT": str(self.base / "steam"),
                "WINSTEAM_FLATPAK": "0",
                "WINSTEAM_COMPAT_INDEX_URL": "off",
                "WINSTEAM_TOOLS_LIBRARY": "off",
                "WINSTEAM_BWRAP_ROOT": str(self.base / "system")}

    def test_its_shell_starts_in_the_home_folder_and_still_finds_the_tree(self):
        (self.base / "config").write_text("")
        runtime = self.base / "runtime"
        runtime.mkdir()
        record = self.base / "entry-point"
        (runtime / "_v2-entry-point").write_text(ENTRY_POINT.format(record=record))
        (runtime / "_v2-entry-point").chmod(0o755)
        started = []
        real = subprocess.run

        def run(command, **options):
            started.append(options.get("cwd"))
            return real(command, **options)

        with patch.object(self.harness.subprocess, "run", run):
            code, output = self.harness.run_in_prefix(r"C:\helper.exe")

        self.assertEqual((code, output), (0, ""))
        self.assertEqual([str(folder) for folder in started], [str(self.home)])
        self.assertEqual(record.read_text().splitlines(), [str(self.home), str(ROOT)])


class OutFolderTests(unittest.TestCase):
    def test_a_folder_named_from_where_the_harness_was_started_is_made_whole(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(directory.name)
        with patch.dict(os.environ, {"WINSTEAM_HARNESS_OUT": "results/here"}):
            spec = importlib.util.spec_from_file_location("overlay_harness_out", SOURCE)
            harness = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(harness)

        self.assertEqual(harness.OUT_DIR, Path(os.getcwd()) / "results" / "here")
        self.assertNotIn(ROOT, harness.OUT_DIR.parents)


if __name__ == "__main__":
    unittest.main()
