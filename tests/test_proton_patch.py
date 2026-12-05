"""patches/10-proton-native-steam.sh and its patch, on a fixture built from the patch."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "patches" / "10-proton-native-steam.sh"
COMPAT = ROOT / "winsteam_compat.py"
PATCH = ROOT / "patches" / "data" / "wineland-local-proton.patch"
MARKER = re.compile(r"bypassing (the )?builtin steam\.exe stub")


def hunks(text):
    """The patch split into its header and one string per hunk."""
    parts = re.split(r"(?m)^(?=@@ )", text)
    return parts[0], parts[1:]


def preimage(text):
    """A file every hunk of `text` applies to, that parses as Python."""
    _header, body = hunks(text)
    lines = ["FIXTURE = r'''"]
    for hunk in body:
        for line in hunk.splitlines()[1:]:
            if line.startswith((" ", "-")):
                lines.append(line[1:])
        # Distinct filler between hunks, so no hunk can match in two places.
        lines += [f"# filler {len(lines)} {n}" for n in range(8)]
    lines.append("'''")
    return "\n".join(lines) + "\n"


def tools_path(directory, *more):
    """A PATH of what the module calls, and no patch program on it."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    for name in ("sh", "grep", "cp", "mv", "rm", "dirname", *more):
        if not (directory / name).exists():
            os.symlink(shutil.which(name), directory / name)
    return str(directory)


def recorder(path, record, real):
    """A program that notes its arguments, one call a line, and then runs the real one."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> '{record}'\nexec '{real}' \"$@\"\n")
    path.chmod(0o755)
    return str(path)


class PatchContentTests(unittest.TestCase):
    def setUp(self):
        self.text = PATCH.read_text()
        self.header, self.hunks = hunks(self.text)

    def added(self):
        return "\n".join(line[1:] for line in self.text.splitlines()
                         if line.startswith("+") and not line.startswith("+++"))

    def test_it_carries_the_marker_everything_else_keys_on(self):
        # The module, tool auto-detection and winsteam_compat.works() all look for this line.
        self.assertRegex(self.added(), MARKER)

    def test_it_has_the_four_functional_hunks(self):
        added = self.added()

        self.assertEqual(len(self.hunks), 4)
        # 1. the real client is not overwritten with SteamService.exe
        self.assertIn("not overwriting the real Steam install", added)
        # 2. no launcher-interface adverb
        self.assertIn("adverb = []", added)
        # 3. no builtin steam.exe stub
        self.assertIn("argv = [g_proton.wine_bin]", added)
        # 4. the Windows client's own Vulkan overlay layer stays enabled
        self.assertIn("DISABLE_VK_LAYER_VALVE_steam_overlay_1", self.text)

    def test_every_hunk_is_conditional_on_native_steam(self):
        # Nothing it changes may alter an ordinary Proton launch.
        for number, hunk in enumerate(self.hunks, 1):
            with self.subTest(hunk=number):
                self.assertIn("PROTON_NATIVE_STEAM", hunk)

    def test_the_overlay_layer_is_only_left_enabled_for_native_steam(self):
        # The Windows overlay's manifest reads the same variable, so native Steam must not set it.
        hunk = next(h for h in self.hunks
                    if "DISABLE_VK_LAYER_VALVE_steam_overlay_1" in h)
        added = [l[1:] for l in hunk.splitlines() if l.startswith("+")]
        guard = next(i for i, line in enumerate(added)
                     if 'os.environ.get("PROTON_NATIVE_STEAM", "0") != "1"' in line)

        self.assertIn('self.env["DISABLE_VK_LAYER_VALVE_steam_overlay_1"] = "1"',
                      added[guard + 1])

    def test_it_has_no_debug_trace_and_no_machine_specific_path(self):
        self.assertNotIn("PROTON_TRACE_EXEC", self.text)
        self.assertNotIn("/home/", self.text)
        self.assertNotIn("env-dump", self.text)

    def test_the_header_names_no_machine_specific_file(self):
        self.assertIn("--- proton.orig", self.header)
        self.assertIn("+++ proton", self.header)


class ModuleTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.tool = self.tmp / "tool"
        self.tool.mkdir()
        self.proton = self.tool / "proton"
        self.proton.write_text(preimage(PATCH.read_text()))
        self.proton.chmod(0o755)

    # Whether the module finds the patch program; without it the helper beside it does the work.
    PATCH_ON_PATH = True

    def environment(self, **extra):
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("WINSTEAM_")}
        environment["WINSTEAM_PYTHON"] = sys.executable
        if not self.PATCH_ON_PATH:
            environment["PATH"] = tools_path(self.tmp / "tools")
            environment["WINSTEAM_HOME"] = str(ROOT)
        environment.update(extra)
        return {key: value for key, value in environment.items() if value is not None}

    def run_module(self, mode, module=MODULE, tool=None, **extra):
        return subprocess.run(["sh", str(module), mode, str(tool or self.tool)],
                              capture_output=True, text=True, timeout=60,
                              env=self.environment(**extra))

    def older_module(self):
        """The same module with the patch lacking its newest hunk, the overlay-layer one."""
        patches = self.tmp / "older" / "patches"
        (patches / "data").mkdir(parents=True)
        shutil.copy2(MODULE, patches)
        header, body = hunks(PATCH.read_text())
        kept = [hunk for hunk in body
                if "DISABLE_VK_LAYER_VALVE_steam_overlay_1" not in hunk]
        assert len(kept) == len(body) - 1
        (patches / "data" / PATCH.name).write_text(header + "".join(kept))
        return patches / MODULE.name


class ApplyTests(ModuleTestCase):
    def test_the_fixture_is_stock(self):
        result = self.run_module("check")

        self.assertEqual(result.returncode, 1)
        self.assertIn("is missing", result.stderr)

    def test_apply_patches_keeps_the_original_and_check_passes(self):
        stock = self.proton.read_text()

        applied = self.run_module("apply")
        checked = self.run_module("check")

        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertIn("applied and syntax-checked", applied.stdout)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertRegex(self.proton.read_text(), MARKER)
        self.assertEqual((self.tool / "proton.orig").read_text(), stock)

    def test_the_patch_applies_without_fuzz(self):
        # Fuzz is how a hunk lands somewhere it was not written for.
        result = subprocess.run(
            ["patch", "--batch", "-s", "-p0", "-F0", "--dry-run",
             str(self.proton)], stdin=PATCH.open(),
            capture_output=True, text=True)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_second_apply_changes_nothing(self):
        self.run_module("apply")
        before = self.proton.read_text()

        result = self.run_module("apply")

        self.assertEqual(result.returncode, 0)
        self.assertIn("already applied", result.stdout)
        self.assertEqual(self.proton.read_text(), before)

    def test_an_unknown_mode_is_refused(self):
        self.assertEqual(self.run_module("frobnicate").returncode, 2)

    def test_a_proton_the_patch_does_not_fit_is_restored(self):
        self.proton.write_text("FIXTURE = 'nothing the patch recognises'\n")
        stock = self.proton.read_text()

        result = self.run_module("apply")

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.proton.read_text(), stock)


class OlderPatchTests(ModuleTestCase):
    """A proton already carrying a previous WinSteam's version of the patch."""

    def setUp(self):
        super().setUp()
        self.stock = self.proton.read_text()
        applied = self.run_module("apply", self.older_module())
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.older = self.proton.read_text()

    def test_the_older_patch_has_the_marker_but_not_the_new_hunk(self):
        self.assertRegex(self.older, MARKER)
        self.assertNotIn('!= "1"', self.older)

    def test_check_says_it_is_an_older_version_rather_than_passing(self):
        result = self.run_module("check")

        self.assertEqual(result.returncode, 1)
        self.assertIn("older version", result.stderr)

    def test_apply_replaces_it_with_the_current_patch(self):
        result = self.run_module("apply")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("replacing an older version", result.stdout)
        self.assertEqual(self.run_module("check").returncode, 0)
        self.assertIn('!= "1"', self.proton.read_text())
        # Still the release's own script, not the older patched one.
        self.assertEqual((self.tool / "proton.orig").read_text(), self.stock)
        self.assertFalse((self.tool / "proton.winsteam-previous").exists())

    def test_the_result_is_the_same_as_patching_a_stock_script(self):
        self.run_module("apply")
        upgraded = self.proton.read_text()

        self.proton.write_text(self.stock)
        (self.tool / "proton.orig").unlink()
        self.run_module("apply")

        self.assertEqual(self.proton.read_text(), upgraded)

    def test_a_script_the_patch_does_not_fit_is_left_exactly_as_it_was(self):
        # The launch check tries this at every start, so a refusal must leave nothing behind.
        original = self.tool / "proton.orig"
        self.assertIn("DISABLE_VK_LAYER_VALVE_steam_overlay_1",
                      original.read_text())
        original.write_text(original.read_text().replace(
            "DISABLE_VK_LAYER_VALVE_steam_overlay_1", "SOME_OTHER_SWITCH"))
        before = sorted(path.name for path in self.tool.iterdir())

        result = self.run_module("apply")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("older patched script is back in place", result.stderr)
        self.assertEqual(self.proton.read_text(), self.older)
        self.assertEqual(sorted(path.name for path in self.tool.iterdir()),
                         before)

    def test_without_the_original_it_refuses_instead_of_guessing(self):
        (self.tool / "proton.orig").unlink()

        result = self.run_module("apply")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no", result.stderr)
        self.assertIn("proton.orig", result.stderr)
        self.assertEqual(self.proton.read_text(), self.older)


class ApplyWithoutPatchTests(ApplyTests):
    """The same on a PATH with no patch program."""

    PATCH_ON_PATH = False


class OlderPatchWithoutPatchTests(OlderPatchTests):
    """The same on a PATH with no patch program."""

    PATCH_ON_PATH = False


class FallbackTests(ModuleTestCase):
    """The module with and without the patch program: who is asked, and that both write the same."""

    def other_tool(self, name, text=None):
        tool = self.tmp / name
        tool.mkdir()
        (tool / "proton").write_text(self.proton.read_text() if text is None else text)
        (tool / "proton").chmod(0o755)
        return tool

    def without_patch(self, **extra):
        extra.setdefault("PATH", tools_path(self.tmp / "tools"))
        extra.setdefault("WINSTEAM_HOME", str(ROOT))
        return extra

    def files(self, tool):
        return {path.name: (path.read_bytes(), path.stat().st_mode & 0o777)
                for path in Path(tool).iterdir()}

    def test_both_ways_write_the_same_files(self):
        other = self.other_tool("other")

        with_patch = self.run_module("apply")
        without = self.run_module("apply", tool=other, **self.without_patch())

        self.assertEqual(with_patch.returncode, 0, with_patch.stderr)
        self.assertEqual((without.returncode, without.stderr), (0, ""))
        self.assertEqual(without.stdout, "    applied and syntax-checked\n")
        self.assertEqual(self.files(other), self.files(self.tool))
        self.assertEqual(sorted(self.files(other)), ["proton", "proton.orig"])
        self.assertEqual(self.files(other)["proton"][1], 0o755)

    def test_both_ways_agree_on_a_script_whose_lines_moved(self):
        first, rest = self.proton.read_text().split("\n", 1)
        moved = first + "\n" + "# a line above\n" * 5 + rest
        self.proton.write_text(moved)
        other = self.other_tool("other")

        with_patch = self.run_module("apply")
        without = self.run_module("apply", tool=other, **self.without_patch())

        self.assertEqual((with_patch.returncode, without.returncode), (0, 0),
                         with_patch.stderr + without.stderr)
        self.assertEqual(self.files(other), self.files(self.tool))
        self.assertEqual(self.run_module("check", tool=other, **self.without_patch()).returncode, 0)
        self.assertEqual(self.run_module("check", tool=other).returncode, 0)
        self.assertEqual(self.run_module("check", **self.without_patch()).returncode, 0)

    def needs_fuzz(self):
        """The fixture with the first context line of the second hunk changed."""
        _header, body = hunks(PATCH.read_text())
        block = "".join(line[1:] + "\n" for line in body[1].splitlines()[1:]
                        if line.startswith((" ", "-")))
        stock = self.proton.read_text()
        self.assertEqual(stock.count(block), 1)
        first = block.split("\n", 1)[0]
        return stock.replace(block, block.replace(first, first + "  # moved on", 1))

    def test_a_hunk_the_patch_program_places_by_fuzz_is_refused_without_it(self):
        stock = self.needs_fuzz()
        self.proton.write_text(stock)
        other = self.other_tool("other")

        with_patch = self.run_module("apply")
        without = self.run_module("apply", tool=other, **self.without_patch())

        self.assertEqual(with_patch.returncode, 0, with_patch.stderr)
        self.assertIn("fuzz", with_patch.stdout)
        self.assertEqual(without.returncode, 1)
        self.assertIn(f"the diff does not go into {other}/proton without fuzz", without.stderr)
        self.assertIn(f"ERROR: proton patch failed; restored {other}/proton.orig", without.stderr)
        self.assertEqual((other / "proton").read_text(), stock)
        self.assertEqual(sorted(self.files(other)), ["proton", "proton.orig"])
        self.assertEqual(self.run_module("check", tool=other, **self.without_patch()).returncode, 1)

    def test_without_the_patch_program_the_helper_is_asked_by_the_chosen_interpreter(self):
        record = self.tmp / "python-calls"
        python = recorder(self.tmp / "stand-in/python", record, sys.executable)

        applied = self.run_module("apply", **self.without_patch(WINSTEAM_PYTHON=python))

        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertEqual(record.read_text().splitlines()[:2], [
            f"{COMPAT} diff-applied {self.proton} {PATCH}",
            f"{COMPAT} apply-diff {self.proton} {PATCH}"])

    def test_with_the_patch_program_it_is_asked_and_the_helper_is_not(self):
        calls = self.tmp / "patch-calls"
        record = self.tmp / "python-calls"
        recorder(self.tmp / "front/patch", calls, shutil.which("patch"))
        python = recorder(self.tmp / "stand-in/python", record, sys.executable)

        applied = self.run_module("apply", WINSTEAM_PYTHON=python, WINSTEAM_HOME=str(ROOT),
                                  PATH=f"{self.tmp / 'front'}{os.pathsep}{os.environ['PATH']}")

        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertEqual(calls.read_text().splitlines(), [
            f"-f -s -p0 -R -F0 --dry-run {self.proton}", f"-p0 -F3 -r - {self.proton}"])
        self.assertNotIn("winsteam_compat.py", record.read_text())

    def test_without_an_interpreter_named_it_is_python3(self):
        directory = tools_path(self.tmp / "with-python")
        record = self.tmp / "python-calls"
        recorder(Path(directory) / "python3", record, sys.executable)

        applied = self.run_module("apply", **self.without_patch(PATH=directory, WINSTEAM_PYTHON=None))

        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertIn(f"{COMPAT} apply-diff {self.proton} {PATCH}\n", record.read_text())

    def test_the_helper_is_found_beside_the_patches_folder_without_winsteam_home(self):
        applied = self.run_module("apply", **self.without_patch(WINSTEAM_HOME=None))

        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertEqual(self.run_module("check", **self.without_patch(WINSTEAM_HOME=None)).returncode, 0)

    def test_a_winsteam_home_without_the_helper_leaves_the_one_beside_the_patches_folder(self):
        empty = self.tmp / "empty home"
        empty.mkdir()

        applied = self.run_module("apply", **self.without_patch(WINSTEAM_HOME=str(empty)))

        self.assertEqual(applied.returncode, 0, applied.stderr)

    def test_the_helper_in_winsteam_home_comes_before_the_one_beside_the_patches_folder(self):
        module = self.older_module()
        (module.parent / "data" / PATCH.name).write_text(PATCH.read_text())
        (module.parent.parent / "winsteam_compat.py").write_text("raise SystemExit(7)\n")

        applied = self.run_module("apply", module, **self.without_patch())

        self.assertEqual(applied.returncode, 0, applied.stderr)

    def test_with_no_helper_anywhere_nothing_is_changed_and_the_reason_is_shown(self):
        module = self.older_module()
        stock = self.proton.read_text()
        empty = self.tmp / "empty home"
        empty.mkdir()

        checked = self.run_module("check", module, **self.without_patch(WINSTEAM_HOME=str(empty)))
        applied = self.run_module("apply", module, **self.without_patch(WINSTEAM_HOME=str(empty)))

        self.assertEqual((checked.returncode, checked.stderr),
                         (1, "    proton native-Steam patch is missing\n"))
        self.assertEqual(applied.returncode, 1)
        self.assertIn("winsteam_compat.py", applied.stderr)
        self.assertIn("ERROR: proton patch failed; restored", applied.stderr)
        self.assertEqual(self.proton.read_text(), stock)


@unittest.skipUnless(
    os.environ.get("WINSTEAM_TEST_PROTON"),
    "set WINSTEAM_TEST_PROTON to a stock proton script to test against it")
class RealScriptTests(unittest.TestCase):
    """Against an actual release's script, when one is supplied."""

    def test_the_patch_applies_to_the_real_script_without_fuzz(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "proton"
            shutil.copy2(os.environ["WINSTEAM_TEST_PROTON"], target)
            result = subprocess.run(
                ["patch", "--batch", "-s", "-p0", "-F0", str(target)],
                stdin=PATCH.open(), capture_output=True, text=True)

            self.assertEqual(result.returncode, 0,
                             result.stdout + result.stderr)
            compile(target.read_text(), str(target), "exec")


if __name__ == "__main__":
    unittest.main()
