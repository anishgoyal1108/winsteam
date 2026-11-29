"""Where overlay-harness.py keeps its results and evidence."""
import importlib.util
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "overlay-harness.py"


def load_harness(**environment):
    cleared = {key: value for key, value in os.environ.items()
               if key != "WINSTEAM_HARNESS_OUT"}
    with patch.dict(os.environ, {**cleared, **environment}, clear=True):
        spec = importlib.util.spec_from_file_location("overlay_harness_results", SOURCE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


class ResultsFolderTests(unittest.TestCase):
    def test_a_folder_named_in_the_environment_is_used(self):
        with tempfile.TemporaryDirectory() as directory:
            harness = load_harness(WINSTEAM_HARNESS_OUT=directory)

            self.assertEqual(harness.OUT_DIR, Path(directory))

    def test_the_default_is_in_the_cache_folder_and_outside_the_checkout(self):
        with tempfile.TemporaryDirectory() as directory:
            harness = load_harness(XDG_CACHE_HOME=directory)

            self.assertEqual(harness.OUT_DIR,
                             Path(directory) / "winsteam" / "overlay-harness")
            self.assertNotIn(ROOT, harness.OUT_DIR.parents)

    def test_without_a_cache_variable_the_default_is_under_the_home_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            harness = load_harness(XDG_CACHE_HOME="", HOME=directory)

            self.assertEqual(harness.OUT_DIR, Path(directory) / ".cache"
                             / "winsteam" / "overlay-harness")

    def test_the_default_file_prefix_is_run(self):
        harness = load_harness()

        self.assertEqual(harness.STAGE, "run")
        self.assertEqual(harness.results_file().name, "run-results.jsonl")

    def test_no_file_name_carries_a_number_of_its_own(self):
        source = SOURCE.read_text()

        self.assertEqual(re.findall(r'"[0-9]{2}-[a-z]', source), [])
        self.assertNotIn('"04"', source)

    def test_the_usage_says_where_results_go(self):
        usage = load_harness().USAGE

        self.assertIn("WINSTEAM_HARNESS_OUT", usage)
        self.assertIn("~/.cache/winsteam/overlay-harness", usage)


class WindowListTests(unittest.TestCase):
    def listing(self, built, output="win pid=7 class='a' title='b' rect=0,0-1,1\nnoise\n"):
        harness = load_harness()
        asked = []

        def build(name, source):
            asked.append((name, "EnumWindows" in source))
            return built

        with patch.object(harness, "_build_tool", build), \
                patch.object(harness, "run_in_prefix",
                             lambda exe: (asked.append(exe), (0, output))[1]):
            return harness.prefix_windows(), asked

    def test_the_helper_is_built_from_the_harness_and_run_in_the_prefix(self):
        exe = Path("/nowhere/list-windows.exe")

        windows, asked = self.listing(exe)

        self.assertEqual(asked, [("list-windows", True), exe])
        self.assertEqual(windows, ["win pid=7 class='a' title='b' rect=0,0-1,1"])

    def test_a_helper_that_cannot_be_built_lists_no_windows(self):
        windows, asked = self.listing(None)

        self.assertEqual(windows, [])
        self.assertEqual(asked, [("list-windows", True)])

    def test_the_embedded_source_is_the_window_lister(self):
        harness = load_harness()

        self.assertIn("IsWindowVisible", harness._LIST_WINDOWS_C)
        self.assertIn(r'rect=%ld,%ld-%ld,%ld\n"', harness._LIST_WINDOWS_C)


if __name__ == "__main__":
    unittest.main()
