"""vet-launch-args.sh, the developer check of a game's launch arguments
against the strings in its binaries.

It split the list of binaries at spaces, and most game folders have one in
their name ("Half-Life 2"): nothing was read, and every argument came out
MISSING.
"""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Over the script's 40 KiB floor, with two names in it as a module has them.
MODULE = (b"\0" * 1024 + b"fps_max\0" + b"\0" * 1024 + b"mat_queue_mode\0"
          + b"\0" * (50 * 1024))


@unittest.skipUnless(shutil.which("strings"), "needs strings (binutils)")
class VetLaunchArgsTests(unittest.TestCase):

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.game = Path(directory.name) / "Some Game"
        (self.game / "bin").mkdir(parents=True)
        (self.game / "bin" / "client.dll").write_bytes(MODULE)

    def vet(self, *args):
        result = subprocess.run(
            ["sh", str(ROOT / "vet-launch-args.sh"), str(self.game), *args],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines()

    def test_a_folder_with_a_space_in_its_name_is_read(self):
        lines = self.vet("+fps_max", "0", "-novid")

        self.assertIn("from 1 modules", lines[0])
        found = {line.split()[1]: line.split()[0] for line in lines[2:]}
        self.assertEqual(found, {"+fps_max": "FOUND", "-novid": "MISSING"})

    def test_a_name_inside_a_longer_string_is_partial(self):
        lines = self.vet("+mat_queue")

        self.assertEqual(lines[2].split()[:2], ["partial", "+mat_queue"])

    def test_a_folder_with_no_binaries_says_so(self):
        (self.game / "bin" / "client.dll").unlink()
        result = subprocess.run(
            ["sh", str(ROOT / "vet-launch-args.sh"), str(self.game), "+fps_max"],
            capture_output=True, text=True, timeout=60)

        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr.strip(), f"no binaries under {self.game}")


if __name__ == "__main__":
    unittest.main()
