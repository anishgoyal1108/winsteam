"""The suite's autouse fixture (tests/conftest.py) leaves nothing behind.

Run as a suite of its own, in a process of its own, so the order is known:
the first test leaves state in every process-wide cache and in the env
singleton, and the second must find all of it gone. Once a test that
patched env and saved left env half restored, and the next test resolved
this machine's environment over its own patches.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

LEAVES = '''
import os
from pathlib import Path

from winsteam.env import env
import winsteam.games as games
import winsteam.ui.art as art
import winsteam.ui.icons as icons
import winsteam.ui.theme as theme


def test_1_leaves_state_everywhere():
    assert Path(os.environ["WINSTEAM_STEAM_ROOT"]).is_dir()
    env.tool
    env.__dict__["tool"] = "left-behind"
    games._RENDERER_CACHE["440"] = "left-behind"
    games._GAME_BITNESS_CACHE["440"] = 32
    art._MISS[("440", "header")] = "left-behind"
    icons._ICON_CACHE[("left-behind", 16, None)] = object()
    icons._SYSTEM_ICON_CACHE["left-behind"] = object()
    theme._active_theme = object()
    theme._system_palette = object()
    theme._theme_config["left-behind"] = "yes"
    build = Path(os.environ["WINSTEAM_STEAM_ROOT"]) / "compatibilitytools.d/left-behind"
    build.mkdir(parents=True)
    (build / "proton").write_text("#!/bin/sh\\n")


def test_2_finds_none_of_it():
    assert env.__dict__ == {"_resolved": False}, env.__dict__
    assert env.tool != "left-behind"
    assert games._RENDERER_CACHE == {}
    assert games._GAME_BITNESS_CACHE == {}
    assert art._MISS == {}
    assert icons._ICON_CACHE == {}
    assert icons._SYSTEM_ICON_CACHE == {}
    assert theme._active_theme is None
    assert theme._system_palette is None
    assert theme._theme_config == dict(theme.THEME_DEFAULTS)
    steam = Path(os.environ["WINSTEAM_STEAM_ROOT"])
    assert steam.is_dir() and list(steam.iterdir()) == [], list(steam.iterdir())
    assert env.tool == "", env.tool
'''


class AutouseFixtureTests(unittest.TestCase):
    def test_nothing_one_test_leaves_reaches_the_next(self):
        with tempfile.TemporaryDirectory() as directory:
            suite = Path(directory)
            shutil.copy2(ROOT / "tests" / "conftest.py", suite / "conftest.py")
            (suite / "test_order.py").write_text(LEAVES)
            environment = dict(os.environ, PYTHONPATH=str(ROOT),
                               QT_QPA_PLATFORM="offscreen",
                               PYTHONDONTWRITEBYTECODE="1")
            result = subprocess.run(
                [sys.executable, "-B", "-m", "pytest", "-q",
                 "-p", "no:cacheprovider", "test_order.py"],
                cwd=suite, capture_output=True, text=True, timeout=120,
                env=environment)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("2 passed", result.stdout)


if __name__ == "__main__":
    unittest.main()
