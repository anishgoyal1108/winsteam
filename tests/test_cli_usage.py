"""A usage error goes to stderr with a short usage text, and nothing on stdout."""
import contextlib
import importlib.util
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import winsteam.detect
import winsteam_compat
import winsteam.games
import winsteam.gpu
import winsteam_hdr
import winsteam_launchopts
import winsteam_library
import winsteam_linux_mapping
import winsteam_migrate
import winsteam_renderer
import winsteam_tools_library
from tests.test_shell_without_steam import shell_environment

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


ROOT = Path(__file__).resolve().parent.parent
USAGE_LINES = 20

# (module, argv that reaches the usage, patches, the words the usage must hold)
USAGES = [
    (winsteam_hdr, ["winsteam_hdr.py"], [],
     ["hdr.py enable", "hdr.py disable", "hdr.py status", "hdr.py primary"]),
    (winsteam_launchopts, ["winsteam_launchopts.py"], [],
     ["get", "set", "--clear", "args", "list", "reconcile"]),
    (winsteam_library, ["winsteam_library.py"], [], ["list", "add"]),
    (winsteam_linux_mapping, ["winsteam_linux_mapping.py", "wibble"],
     [("env", SimpleNamespace(steam_root=NOWHERE))],
     ["add", "list", "remove", "WINSTEAM_LINUX_MAPPING_TOOL"]),
    (winsteam_migrate, ["winsteam_migrate.py"], [],
     ["report", "launchopts", "saves", "controllers", "nonsteam", "all",
      "--apply"]),
    (winsteam_renderer, ["winsteam_renderer.py", "prepare"], [],
     ["detect", "bitness", "prepare", "status"]),
    (winsteam_tools_library, ["winsteam_tools_library.py", "wibble"], [],
     ["status", "move", "WINSTEAM_TOOLS_LIBRARY"]),
    (winsteam_compat, ["winsteam_compat.py"], [],
     ["fingerprint", "describe", "check", "native"]),
]

# (script, a first argument that is no command, the words its usage must hold)
SHELL_USAGES = [
    ("winsteam-update.sh", "wibble",
     ["check", "update TAG", "list --remote", "index --refresh"]),
    ("winsteam-selfupdate.sh", "wibble",
     ["check", "install", "version", "releases"]),
    ("winsteam-runtime.sh", "wibble", ["status", "ensure", "update", "path"]),
    ("winsteam-setup.sh", "--beta", ["preflight", "run --beta", "verify"]),
]


def harness_module():
    spec = importlib.util.spec_from_file_location(
        "overlay_harness_usage", ROOT / "overlay-harness.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class UsageTextTests(unittest.TestCase):
    def usage_of(self, module, argv, patches):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            for name, value in patches:
                stack.enter_context(patch.object(module, name, value))
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            code = module.main(argv)
        return code, out.getvalue() + err.getvalue()

    def test_each_usage_is_short_and_names_every_command(self):
        for module, argv, patches, words in USAGES:
            with self.subTest(module.__name__):
                code, text = self.usage_of(module, argv, patches)
                self.assertEqual(code, 2)
                self.assertIn(Path(argv[0]).name, text)
                for word in words:
                    self.assertIn(word, text)
                self.assertLessEqual(len(text.splitlines()), USAGE_LINES)

    def test_no_usage_is_the_module_docstring(self):
        for module, argv, patches, _words in USAGES:
            with self.subTest(module.__name__):
                with patch.object(module, "__doc__", "DOCSTRING-MARKER"):
                    _code, text = self.usage_of(module, argv, patches)
                self.assertNotIn("DOCSTRING-MARKER", text)

    def test_the_harness_usage_is_short_and_names_commands_and_flags(self):
        harness = harness_module()

        with patch.object(harness, "__doc__", "DOCSTRING-MARKER"):
            code, text = self.usage_of(harness, ["overlay-harness.py"], [])

        self.assertEqual(code, 2)
        for word in ("check", "run", "install", "validate", "--stage",
                     "--variant", "--dxvk-config", "--args", "--reg", "--swap",
                     "--ini", "--env", "--require", "--d7vk-debug", "--phase2",
                     "--no-restart"):
            self.assertIn(word, text)
        self.assertNotIn("DOCSTRING-MARKER", text)
        self.assertLessEqual(len(text.splitlines()), USAGE_LINES)


class ShellUsageTests(unittest.TestCase):
    def usage_of(self, script, argument):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            return subprocess.run(
                ["sh", str(ROOT / script), argument], capture_output=True,
                text=True, timeout=60, cwd=home, env=shell_environment(home))

    def test_an_unknown_command_prints_a_short_usage_and_exits_2(self):
        for script, argument, words in SHELL_USAGES:
            with self.subTest(script):
                result = self.usage_of(script, argument)

                self.assertEqual(result.returncode, 2)
                self.assertIn(script, result.stdout)
                for word in words:
                    self.assertIn(word, result.stdout)
                self.assertLessEqual(len(result.stdout.splitlines()),
                                     USAGE_LINES)

    def test_the_usage_is_text_of_its_own_not_the_script_header(self):
        for script, argument, _words in SHELL_USAGES:
            with self.subTest(script):
                lines = self.usage_of(script, argument).stdout.splitlines()

                self.assertTrue(lines)
                self.assertEqual([l for l in lines if l.startswith("#")], [])
                source = (ROOT / script).read_text().splitlines()
                self.assertEqual(
                    [l for l in source if "sed -n" in l and '"$0"' in l], [])


if __name__ == "__main__":
    unittest.main()
