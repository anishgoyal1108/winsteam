"""How run-winsteam-safe.sh hands the interface's frame limit to the
session. Only its pieces run, cut out of the real file: the script around
them starts a Steam client, which a test must never do."""

import os
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / "run-winsteam-safe.sh").read_text()
JOIN = re.search(r'^  if \[ -n "\$\{WINSTEAM_CEF_DXVK_CONFIG:-\}" \]; then$.*?^  fi$',
                 SCRIPT, re.M | re.S)
GLOBAL = re.search(r'^  if \[ -n "\$GENV" \]; then$.*?^  fi$', SCRIPT, re.M | re.S)


class JoinTests(unittest.TestCase):
    UNSET = "<unset>"

    def join(self, ours, already=None, genv=""):
        env = {"PATH": os.environ["PATH"]}
        if ours is not None:
            env["WINSTEAM_CEF_DXVK_CONFIG"] = ours
        if already is not None:
            env["DXVK_CONFIG"] = already
        result = subprocess.run(
            ["sh", "-c", 'GENV="$1"\n' + GLOBAL.group(0) + "\n" + JOIN.group(0)
             + f'\nprintf "%s" "${{DXVK_CONFIG-{self.UNSET}}}"', "_", genv],
            capture_output=True, text=True, timeout=30, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_the_pieces_are_there(self):
        self.assertIsNotNone(JOIN)
        self.assertIsNotNone(GLOBAL)

    def test_the_limit_alone_is_the_whole_value(self):
        self.assertEqual(self.join("[steamwebhelper.exe];dxgi.maxFrameRate=120"),
                         "[steamwebhelper.exe];dxgi.maxFrameRate=120")

    def test_a_games_own_value_comes_first_and_stays(self):
        # What precedes the [steamwebhelper.exe] header applies to every
        # program, so the game's options are untouched.
        self.assertEqual(
            self.join("[steamwebhelper.exe];dxgi.maxFrameRate=120",
                      already="ddraw.forceLegacyPresent=True"),
            "ddraw.forceLegacyPresent=True;[steamwebhelper.exe];dxgi.maxFrameRate=120")

    def test_the_global_environments_value_is_applied_first(self):
        # Set before the defaults were applied, the limit would have been
        # "a value already carried" and the global one dropped.
        self.assertEqual(
            self.join("[steamwebhelper.exe];dxgi.maxFrameRate=60",
                      genv="DXVK_CONFIG=dxgi.syncInterval=0 MANGOHUD=1"),
            "dxgi.syncInterval=0;[steamwebhelper.exe];dxgi.maxFrameRate=60")

    def test_without_a_limit_nothing_is_set_or_changed(self):
        self.assertEqual(self.join(""), self.UNSET)
        self.assertEqual(self.join(None), self.UNSET)
        self.assertEqual(self.join("", already="d3d9.x=1"), "d3d9.x=1")


class CallSiteTests(unittest.TestCase):
    def test_the_join_runs_after_the_global_environment_inside_the_session(self):
        start = SCRIPT.index("winsteam_run_shell '")
        self.assertLess(start, SCRIPT.index(GLOBAL.group(0)))
        self.assertLess(SCRIPT.index(GLOBAL.group(0)), SCRIPT.index(JOIN.group(0)))

    def test_the_resolvers_value_reaches_the_session(self):
        exported = SCRIPT.index("export WINSTEAM_CEF_DXVK_CONFIG\n")
        self.assertLess(SCRIPT.index("winsteam_cef_resolve"), exported)
        self.assertLess(exported, SCRIPT.index("winsteam_run_shell '"))
        self.assertNotIn("export DXVK_CONFIG",
                         SCRIPT[:SCRIPT.index("winsteam_run_shell '")])


if __name__ == "__main__":
    unittest.main()
