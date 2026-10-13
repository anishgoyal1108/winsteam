"""Executable tests for the shell spine, run against a throwaway HOME."""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run_setup(*args, home):
    environment = dict(os.environ)
    environment.update({
        "HOME": str(home),
        "WINSTEAM_HOME": str(ROOT),
        "WINSTEAM_STATE": str(home / "state"),
        "WINSTEAM_LOG_DIR": str(home / "logs"),
        "WINSTEAM_STEAM_ROOT": str(home / "steam"),
        "WINSTEAM_PREFIX_ROOT": str(home / "prefix"),
    })
    return subprocess.run(
        ["sh", str(ROOT / "winsteam-setup.sh"), *args],
        capture_output=True, text=True, env=environment, timeout=30)


class SetupArgumentParsingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        (self.home / "state").mkdir()
        (self.home / "logs").mkdir()

    def test_an_unknown_option_is_refused_with_the_option_menu(self):
        # A typo used to fall through and run every stage with defaults.
        result = run_setup("run", "--bogus-option", home=self.home)

        self.assertEqual(result.returncode, 2)
        self.assertIn("unknown option: --bogus-option", result.stderr)
        self.assertIn("--[no-]tool", result.stderr)

    def test_the_flags_the_wizard_generates_are_all_accepted(self):
        # The wizard builds its command line from these exact spellings; any
        # of them being refused breaks the guided install.
        flags = [
            "--no-tool", "--no-patches", "--no-prefix", "--no-client",
            "--no-library", "--no-graphics", "--no-desktop",
            "--migrate-launchopts", "--migrate-saves",
            "--migrate-controllers", "--migrate-nonsteam",
            "--migrate-from=/nonexistent", "--tool-tag=some-tag",
            "--beta", "--no-beta", "--shortcuts", "--no-shortcuts",
            "--replace-entries", "--no-replace-entries",
            "--mime", "--no-mime",
        ]
        for flag in flags:
            with self.subTest(flag=flag):
                result = run_setup("verify", flag, home=self.home)
                self.assertNotIn("unknown option", result.stderr)
                self.assertNotEqual(result.returncode, 2, result.stderr)


class SessionOwnerTests(unittest.TestCase):
    """The last launch to write session-owner owns the shared teardown."""

    OWNERSHIP = None

    @classmethod
    def setUpClass(cls):
        source = (ROOT / "winsteam-game.sh").read_text()
        match = re.search(
            r'^OWNER="\$WINSTEAM_STATE/session-owner"\n'
            r'printf .*\n'
            r'i_own_session\(\) \{.*\}$',
            source, re.M)
        assert match, "the session-owner block moved"
        cls.OWNERSHIP = match.group(0)

    def claim(self, state, then=""):
        script = f'WINSTEAM_STATE="{state}"\n{self.OWNERSHIP}\n{then}'
        return subprocess.run(["sh", "-c", script],
                              capture_output=True, text=True, timeout=10)

    def test_the_latest_claim_owns_the_session(self):
        with tempfile.TemporaryDirectory() as state:
            first = self.claim(
                state,
                # A second launch claims the token while this one still runs.
                'printf "%s" 99999999 > "$OWNER"\n'
                'i_own_session && echo OWNER || echo NOT-OWNER')
            self.assertEqual(first.stdout.strip(), "NOT-OWNER")

    def test_an_uncontested_claim_keeps_ownership(self):
        with tempfile.TemporaryDirectory() as state:
            result = self.claim(
                state, "i_own_session && echo OWNER || echo NOT-OWNER")
            self.assertEqual(result.stdout.strip(), "OWNER")


if __name__ == "__main__":
    unittest.main()
