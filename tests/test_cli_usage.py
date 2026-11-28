"""A usage error goes to stderr, with nothing on stdout.

A shell caller reads a command's stdout as its answer: winsteam-game.sh takes
the first line of `winsteam_games.py name` as the game's name. Usage text on
stdout would be taken for an answer.
"""
import contextlib
import io
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import winsteam.detect
import winsteam.games
import winsteam.gpu
import winsteam_hdr
import winsteam_launchopts
import winsteam_library
import winsteam_linux_mapping
import winsteam_migrate
import winsteam_renderer
import winsteam_tools_library

NOWHERE = Path("/nonexistent/winsteam-cli-usage")

# (label, module, argv, patches that let the call reach its usage branch)
CASES = [
    ("detect --check without a folder", winsteam.detect,
     ["winsteam-detect", "--check"], []),
    ("games without arguments", winsteam.games, ["winsteam_games.py"], []),
    ("games with a name that is not an appid", winsteam.games,
     ["winsteam_games.py", "name", "abc"], []),
    ("gpu with an unknown verb", winsteam.gpu, ["winsteam-gpu", "wibble"], []),
    ("hdr without arguments", winsteam_hdr, ["winsteam_hdr.py"], []),
    ("hdr with an unknown verb", winsteam_hdr, ["winsteam_hdr.py", "wibble"],
     []),
    ("hdr enable without outputs", winsteam_hdr,
     ["winsteam_hdr.py", "enable"], []),
    ("launchopts without arguments", winsteam_launchopts,
     ["winsteam_launchopts.py"], []),
    ("launchopts get without an appid", winsteam_launchopts,
     ["winsteam_launchopts.py", "get"], []),
    ("launchopts with an unknown verb", winsteam_launchopts,
     ["winsteam_launchopts.py", "wibble", "70"], []),
    ("library without arguments", winsteam_library, ["winsteam_library.py"],
     []),
    ("library add without a folder", winsteam_library,
     ["winsteam_library.py", "add"], []),
    ("library with an unknown verb", winsteam_library,
     ["winsteam_library.py", "wibble"], []),
    # Without a Steam root main returns 0 before it reads the command.
    ("linux mapping with an unknown verb", winsteam_linux_mapping,
     ["winsteam_linux_mapping.py", "wibble"],
     [("env", SimpleNamespace(steam_root=NOWHERE))]),
    ("migrate without arguments", winsteam_migrate, ["winsteam_migrate.py"],
     []),
    # Without a Linux Steam to read from main returns 1 before the lookup.
    ("migrate with an unknown verb", winsteam_migrate,
     ["winsteam_migrate.py", "wibble"],
     [("linux_root", lambda: NOWHERE)]),
    ("renderer without an appid", winsteam_renderer,
     ["winsteam_renderer.py", "prepare"], []),
    ("tools library with an unknown verb", winsteam_tools_library,
     ["winsteam_tools_library.py", "wibble"], []),
]


class UsageErrorTests(unittest.TestCase):
    def test_every_usage_error_goes_to_stderr(self):
        for label, module, argv, patches in CASES:
            with self.subTest(label):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.ExitStack() as stack:
                    for name, value in patches:
                        stack.enter_context(patch.object(module, name, value))
                    stack.enter_context(contextlib.redirect_stdout(out))
                    stack.enter_context(contextlib.redirect_stderr(err))
                    code = module.main(argv)
                self.assertEqual(code, 2)
                self.assertEqual(out.getvalue(), "")
                self.assertTrue(err.getvalue().strip())


if __name__ == "__main__":
    unittest.main()
