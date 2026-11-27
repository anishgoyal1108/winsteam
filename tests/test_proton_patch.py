"""patches/10-proton-native-steam.sh and the patch it applies.

The patch edits Proton's launcher script so a real Windows Steam client
survives being started through it. Two things about it have gone wrong in
practice and are pinned here:

  * what it must and must not contain (a debug hunk that dumped the whole
    environment to a hard-coded home path shipped in 0.1), and
  * what happens to a proton that already carries an OLDER version of the
    patch. The module used to look for one marker line and call the job done,
    so a WinSteam upgrade that added a hunk left every installed build on the
    old set. 0.2.0 added one (the Vulkan overlay layer), which is how this
    was found.

The fixture is built from the patch itself: the pre-image of every hunk,
wrapped in one raw string literal so the result is valid Python before and
after patching (the module syntax-checks what it wrote). No copy of Proton's
script is needed, and the fixture can never drift from the patch.
"""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "patches" / "10-proton-native-steam.sh"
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


class PatchContentTests(unittest.TestCase):
    def setUp(self):
        self.text = PATCH.read_text()
        self.header, self.hunks = hunks(self.text)

    def added(self):
        return "\n".join(line[1:] for line in self.text.splitlines()
                         if line.startswith("+") and not line.startswith("+++"))

    def test_it_carries_the_marker_everything_else_keys_on(self):
        # The module's own check, tool auto-detection (winsteam-env.sh and
        # winsteam/env.py) and winsteam_compat.works() all look for this line.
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
        # Upstream sets the variable to switch off the LINUX client's overlay
        # when its Wayland bridge is off. The Windows client's layer manifest
        # uses the same variable name, so under PROTON_NATIVE_STEAM setting it
        # turns the Windows overlay off in native-Vulkan and D7VK games. The
        # assignment has to survive for every other launch.
        hunk = next(h for h in self.hunks
                    if "DISABLE_VK_LAYER_VALVE_steam_overlay_1" in h)
        added = [l[1:] for l in hunk.splitlines() if l.startswith("+")]
        guard = next(i for i, line in enumerate(added)
                     if 'os.environ.get("PROTON_NATIVE_STEAM", "0") != "1"' in line)

        self.assertIn('self.env["DISABLE_VK_LAYER_VALVE_steam_overlay_1"] = "1"',
                      added[guard + 1])

    def test_it_has_no_debug_trace_and_no_machine_specific_path(self):
        # 0.1 shipped a PROTON_TRACE_EXEC hunk that wrote the complete
        # environment to a path under one user's home directory.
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

    def run_module(self, mode, module=MODULE):
        return subprocess.run(["sh", str(module), mode, str(self.tool)],
                              capture_output=True, text=True, timeout=60)

    def older_module(self):
        """The same module shipping the patch without its newest hunk -- the
        overlay-layer one, added in 0.2.0 -- which is exactly what an
        earlier WinSteam was."""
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
        # An older release's script: the launch check tries this at every
        # start before it refuses, so it must leave nothing behind.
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
