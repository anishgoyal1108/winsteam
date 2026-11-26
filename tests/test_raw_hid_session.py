"""The two pieces of run-winsteam-safe.sh that decide PROTON_ENABLE_HIDRAW.

Only those pieces are run: the script around them starts a Steam client,
which a test must never do. They are cut out of the real file, so a change
to either is what gets tested.

    the scan     outside Steam's runtime: ask winsteam_hid.py for the list
    the export   inside it: join the list with a PROTON_ENABLE_HIDRAW the
                 game or the global environment already carries
"""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / "run-winsteam-safe.sh").read_text()


def piece(pattern):
    match = re.search(pattern, SCRIPT, re.M | re.S)
    assert match, f"run-winsteam-safe.sh no longer has {pattern!r}"
    return match.group(0)


SCAN = piece(r'^HIDRAW_LIST=\$WINSTEAM_HIDRAW$.*?^unset _hid$')
EXPORT = piece(r'^  if \[ -n "\$HIDRAW" \]; then$.*?^  fi$')


class ScanTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)

    def scan(self, helper, configured=""):
        if helper is not None:
            (self.home / "winsteam_hid.py").write_text(helper)
        result = subprocess.run(
            ["sh", "-c", SCAN + '\nprintf "%s|%s" "$HIDRAW_LIST" "$HIDRAW_WHY"'],
            capture_output=True, text=True, timeout=30,
            env={"PATH": os.environ["PATH"], "WINSTEAM_HOME": str(self.home),
                 "WINSTEAM_HIDRAW": configured})
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.split("|")

    def test_the_helpers_two_lines_become_the_list_and_its_reason(self):
        value, why = self.scan(
            'print("0xAAAA/0x0101,0xAAAA/0x0202")\nprint("because")\n')

        self.assertEqual(value, "0xAAAA/0x0101,0xAAAA/0x0202")
        self.assertEqual(why, "because")

    def test_an_empty_first_line_is_an_empty_list(self):
        """Not the configured list: the helper has already merged it, and
        with the switch off and nothing ticked its answer is nothing."""
        value, why = self.scan('print("")\nprint("nothing to pass")\n',
                               configured="0xBBBB/0x0303")

        self.assertEqual(value, "")
        self.assertEqual(why, "nothing to pass")

    def test_a_helper_that_fails_leaves_the_users_own_list(self):
        value, why = self.scan("raise SystemExit(3)\n",
                               configured="0xBBBB/0x0303")

        self.assertEqual(value, "0xBBBB/0x0303")
        self.assertIn("did not run", why)

    def test_a_missing_helper_leaves_the_users_own_list(self):
        value, why = self.scan(None, configured="0xBBBB/0x0303")

        self.assertEqual(value, "0xBBBB/0x0303")
        self.assertIn("did not run", why)

    def test_the_real_helper_answers_in_that_shape(self):
        """Against an empty device tree: what matters here is two lines."""
        with tempfile.TemporaryDirectory() as tree:
            result = subprocess.run(
                ["python3", "-B", str(ROOT / "winsteam_hid.py"), "raw-list"],
                capture_output=True, text=True, timeout=30,
                env={"PATH": os.environ["PATH"], "WINSTEAM_SYS_HID": tree,
                     "WINSTEAM_MODULES_ALIAS": str(Path(tree) / "none"),
                     "WINSTEAM_CONFIG": str(Path(tree) / "none"),
                     "WINSTEAM_HIDRAW": "0xBBBB/0x0303",
                     "PYTHONDONTWRITEBYTECODE": "1"})

        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.split("\n")
        self.assertEqual(lines[0], "0xBBBB/0x0303")
        self.assertEqual(len(lines), 3)


class ExportTests(unittest.TestCase):
    UNSET = "<unset>"

    def export(self, resolved, already=None):
        env = {"PATH": os.environ["PATH"]}
        if already is not None:
            env["PROTON_ENABLE_HIDRAW"] = already
        result = subprocess.run(
            ["sh", "-c", 'HIDRAW="$1"\n' + EXPORT +
             f'\nprintf "%s" "${{PROTON_ENABLE_HIDRAW-{self.UNSET}}}"',
             "_", resolved],
            capture_output=True, text=True, timeout=30, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_the_resolved_list_is_exported(self):
        self.assertEqual(self.export("0xAAAA/0x0101"), "0xAAAA/0x0101")

    def test_an_empty_list_leaves_proton_alone(self):
        self.assertEqual(self.export(""), self.UNSET)
        self.assertEqual(self.export("", already="0xCCCC/0x0404"),
                         "0xCCCC/0x0404")

    def test_a_games_own_list_is_joined_not_replaced(self):
        """The list is no longer empty by default, so replacing would take
        a per-game controller away from everyone with a Steam Input device."""
        self.assertEqual(
            self.export("0xAAAA/0x0101", already="0xCCCC/0x0404"),
            "0xCCCC/0x0404,0xAAAA/0x0101")

    def test_every_device_on_either_side_stays_every_device(self):
        self.assertEqual(self.export("0xAAAA/0x0101", already="1"), "1")
        self.assertEqual(self.export("1", already="0xCCCC/0x0404"), "1")
        self.assertEqual(self.export("1"), "1")


class CallSiteTests(unittest.TestCase):
    def test_the_session_is_handed_the_resolved_list(self):
        call = SCRIPT[SCRIPT.rindex("' \"$S\" \"$PREFIX\""):]

        self.assertIn('"$HIDRAW_LIST"', call)
        self.assertNotIn('"$WINSTEAM_HIDRAW"', call)

    def test_the_list_is_resolved_before_the_session_starts(self):
        self.assertLess(SCRIPT.index(SCAN), SCRIPT.index("winsteam_run_shell '"))

    def test_the_log_says_which_list_was_used(self):
        self.assertIn('echo "raw hid: ${HIDRAW_LIST:-<none>} ($HIDRAW_WHY)"',
                      SCRIPT)

    def test_the_part_inside_the_quoted_script_has_no_apostrophe(self):
        """It lives inside a single-quoted sh -c string."""
        start = SCRIPT.index("winsteam_run_shell '") + len("winsteam_run_shell '")
        end = SCRIPT.rindex("' \"$S\" \"$PREFIX\"")
        self.assertNotIn("'", SCRIPT[start:end])


if __name__ == "__main__":
    unittest.main()
