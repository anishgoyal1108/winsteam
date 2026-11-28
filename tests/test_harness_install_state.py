"""The overlay harness judges an install as the launcher does.

An install is judged with the app cache: a game in
a library shared with the Linux client can hold the Linux build, and that
build can ship an .exe. The harness called install_state with the tree
alone, so it called such a game ready, skipped its install, and launched a
game Windows Steam could not start.

Every fixture here holds a Windows executable in the game's tree, so the
tree alone says "ready": only the app cache's word on the installed depot
can say otherwise.
"""

import contextlib
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import PropertyMock, patch

from winsteam.env import Env

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "overlay_harness_install", ROOT / "overlay-harness.py")
harness = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(harness)

APPID = "4815162"
LINUX_BUILD = {APPID: {"name": "Fixture Game",
                       "depots": {"9001": ("linux",)}}}


class HarnessInstallStateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        steamapps = self.dir / "library" / "steamapps"
        game = steamapps / "common" / "Fixture Game"
        game.mkdir(parents=True)
        (game / "game.exe").write_bytes(b"MZ")
        (steamapps / f"appmanifest_{APPID}.acf").write_text(
            '"AppState"\n{\n'
            f'\t"appid"\t\t"{APPID}"\n\t"name"\t\t"Fixture Game"\n'
            '\t"StateFlags"\t\t"4"\n\t"installdir"\t\t"Fixture Game"\n'
            '\t"SizeOnDisk"\t\t"2"\n\t"buildid"\t\t"7"\n'
            '\t"TargetBuildID"\t\t"7"\n'
            '\t"InstalledDepots"\n\t{\n'
            '\t\t"9001"\n\t\t{\n\t\t\t"manifest"\t\t"1"\n\t\t}\n\t}\n'
            '}\n')
        self.sent = []
        for target, name, value in (
                (Env, "libraries", PropertyMock(return_value=[steamapps])),
                (harness, "run_quiet", self.run_quiet),
                (harness, "log", lambda message: None),
                (harness.time, "sleep", lambda seconds: None)):
            patcher = (patch.object(target, name, new_callable=lambda v=value: v)
                       if isinstance(value, PropertyMock)
                       else patch.object(target, name, value))
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_quiet(self, cmd, timeout=120):
        self.sent.append(cmd)
        return 1, "stand-in: nothing was run"

    def cache(self, metadata):
        patcher = patch.object(harness, "steam_game_metadata",
                               return_value=metadata)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_check_calls_the_linux_build_not_ready(self):
        self.cache(LINUX_BUILD)
        out = io.StringIO()

        with contextlib.redirect_stdout(out):
            harness.check(APPID, "dxvk")

        self.assertIn(f"FAIL: Fixture Game ({APPID}) install state",
                      out.getvalue())
        self.assertIn("needs-update", out.getvalue())

    def test_check_still_calls_a_windows_build_ready(self):
        self.cache({APPID: {"depots": {"9001": ("windows",)}}})
        out = io.StringIO()

        with contextlib.redirect_stdout(out):
            harness.check(APPID, "dxvk")

        self.assertIn(f"PASS: Fixture Game ({APPID}) install state",
                      out.getvalue())

    def test_check_with_no_build_reports_the_backend_missing(self):
        # No build configured: env.tool_dir is None, and the check
        # says the tool's DXVK is missing instead of raising.
        self.cache({APPID: {"depots": {"9001": ("windows",)}}})
        out = io.StringIO()

        with contextlib.redirect_stdout(out), \
                patch.object(Env, "tool_dir", new_callable=PropertyMock,
                             return_value=None, create=True):
            code = harness.check(APPID, "dxvk")
            labels = set(harness.reference_hashes().values())

        self.assertEqual(code, 1)
        self.assertIn("FAIL: syswow64/d3d9.dll is byte-identical to the "
                      "tool's DXVK build", out.getvalue())
        self.assertFalse(labels & {"dxvk-d3d9", "dxvk-d3d8", "d7vk-ddraw",
                                   "wine-ddraw", "wine-d3d8"})

    def test_install_does_not_skip_the_linux_build_as_installed(self):
        self.cache(LINUX_BUILD)
        out = io.StringIO()

        with (contextlib.redirect_stdout(out),
              patch.object(harness, "env",
                           SimpleNamespace(active_runtime_dir=lambda: self.dir))):
            code = harness.install_one(APPID, "install")

        self.assertNotIn("already installed", out.getvalue())
        self.assertEqual(self.sent[-1][-1], f"steam://install/{APPID}")
        self.assertEqual(code, 1)       # the stand-in dispatch says no

    def test_the_install_wait_judges_with_the_cache_too(self):
        # The dispatch goes through; the wait must not take the Linux
        # build's tree for the installed game.
        self.cache(LINUX_BUILD)
        self.run_quiet = lambda cmd, timeout=120: (self.sent.append(cmd), (0, ""))[1]
        clock = iter(range(0, 10 ** 6, 600))
        out = io.StringIO()

        with (contextlib.redirect_stdout(out),
              patch.object(harness, "run_quiet", self.run_quiet),
              patch.object(harness.time, "time", lambda: next(clock)),
              patch.object(harness, "env",
                           SimpleNamespace(active_runtime_dir=lambda: self.dir))):
            code = harness.install_one(APPID, "install")

        self.assertEqual(code, 1)
        self.assertIn("TIMEOUT", out.getvalue())
        self.assertIn("still 'needs-update'", out.getvalue())
