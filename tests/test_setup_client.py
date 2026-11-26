"""Setup's "Installing the Windows Steam client" stage, as far as the file.

The stage fetches Valve's SteamSetup.exe, puts it in the prefix and runs it
there. What is under test is the fetching: measured 2026-11-26, a transfer
that broke half way stayed in the cache under the installer's name and every
later run used that half without asking the network again, and a page of
text sent with "200 OK" (what a network with a sign-in page answers) was
cached, run, and waited on for two minutes.

Nothing is installed here. The scripts run from a copy in which
winsteam-run-in-prefix.sh is a stub that records what it was handed.
"""

import http.server
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from tests.test_runtime import make_runtime

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = b"MZ" + bytes(range(256)) * 40
PAGE = b"<html><body>Sign in to the hotel network</body></html>\n"
STAGE = ["run", "--no-tool", "--no-patches", "--no-prefix", "--client",
         "--no-library", "--no-graphics", "--no-desktop"]


class ClientInstallerTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.home = self.base / "winsteam"
        (self.home / "patches").mkdir(parents=True)
        for name in ("winsteam-setup.sh", "winsteam-env.sh",
                     "winsteam-runtime.sh"):
            shutil.copy2(ROOT / name, self.home / name)
        for name in ("steam-runtimes.tsv", "supported-tag"):
            shutil.copy2(ROOT / "patches" / name, self.home / "patches" / name)
        self.steam = self.base / "steam"
        make_runtime(self.steam / "winsteam-runtime" / "SteamLinuxRuntime_4")
        self.cache = self.base / "cache"
        self.drive_c = self.base / "state" / "prefix-7777777" / "pfx" / "drive_c"
        self.drive_c.mkdir(parents=True)
        self.record = self.base / "ran"
        self.feed = self.base / "feed"
        self.feed.mkdir()
        self.installs(True)
        # The stage polls for the client with `sleep 2`, sixty times.
        self.bin = self.base / "bin"
        self.bin.mkdir()
        (self.bin / "sleep").write_text("#!/bin/sh\nexit 0\n")
        (self.bin / "sleep").chmod(0o755)

    def installs(self, works):
        """The stand-in for running the installer in the prefix: it copies
        what was staged, and leaves a client behind when `works`."""
        stub = self.home / "winsteam-run-in-prefix.sh"
        stub.write_text(
            "#!/bin/sh\n"
            f'printf "%s\\n" "$*" > "{self.record}.args"\n'
            f'cp "$WINSTEAM_PREFIX/drive_c/SteamSetup.exe" "{self.record}.file"\n'
            + ('mkdir -p "$WINSTEAM_STEAM_DIR" && : > "$WINSTEAM_STEAM_DIR/Steam.exe"\n'
               if works else ""))
        stub.chmod(0o755)

    def setup(self, **extra):
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("WINSTEAM_")}
        environment.update({
            "HOME": str(self.base / "user"),
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "XDG_DATA_HOME": str(self.base / "user" / "share"),
            "WINSTEAM_HOME": str(self.home),
            "WINSTEAM_CONFIG": str(self.base / "config"),
            "WINSTEAM_STATE": str(self.base / "state"),
            "WINSTEAM_CACHE": str(self.cache),
            "WINSTEAM_STEAM_ROOT": str(self.steam),
            "WINSTEAM_APPID": "7777777",
            "WINSTEAM_STEAMSETUP_URL": f"file://{self.feed / 'SteamSetup.exe'}",
        })
        environment.update(extra)
        return subprocess.run(
            ["sh", str(self.home / "winsteam-setup.sh"), *STAGE],
            capture_output=True, text=True, timeout=60, env=environment)

    def cached(self):
        return sorted(path.name for path in self.cache.glob("SteamSetup*"))

    def ran(self):
        return Path(f"{self.record}.args").exists()


class ClientInstallerTests(ClientInstallerTestCase):
    def test_the_installer_is_fetched_from_the_address_given_and_run(self):
        (self.feed / "SteamSetup.exe").write_bytes(INSTALLER)

        result = self.setup()

        self.assertIn("downloading SteamSetup.exe", result.stdout)
        self.assertIn("running the installer silently", result.stdout)
        self.assertEqual(Path(f"{self.record}.args").read_text(),
                         "C:\\SteamSetup.exe /S\n")
        self.assertEqual(Path(f"{self.record}.file").read_bytes(), INSTALLER)
        self.assertEqual(self.cached(), ["SteamSetup.exe"])
        # Not left in the prefix once it has run.
        self.assertFalse((self.drive_c / "SteamSetup.exe").exists())

    def test_an_installer_beside_the_scripts_needs_no_download(self):
        (self.home / "SteamSetup.exe").write_bytes(INSTALLER)

        result = self.setup(
            WINSTEAM_STEAMSETUP_URL="http://127.0.0.1:1/unreachable")

        self.assertNotIn("downloading", result.stdout)
        self.assertEqual(Path(f"{self.record}.file").read_bytes(), INSTALLER)

    def test_an_address_that_has_no_installer_stops_the_stage(self):
        result = self.setup()

        self.assertEqual(result.returncode, 1)
        self.assertIn("@@DONE fail could not download SteamSetup.exe from "
                      f"file://{self.feed}", result.stdout)
        self.assertFalse(self.ran())
        self.assertEqual(self.cached(), [])

    def test_a_page_of_text_is_not_run_as_the_installer(self):
        (self.feed / "SteamSetup.exe").write_bytes(PAGE)

        result = self.setup()

        self.assertEqual(result.returncode, 1)
        self.assertIn("did not send a Windows program", result.stdout)
        self.assertIn("nothing was installed", result.stdout)
        self.assertFalse(self.ran())
        self.assertEqual(self.cached(), [])

    def test_an_empty_answer_is_not_run_either(self):
        (self.feed / "SteamSetup.exe").write_bytes(b"")

        result = self.setup()

        self.assertIn("did not send a Windows program", result.stdout)
        self.assertFalse(self.ran())
        self.assertEqual(self.cached(), [])

    def test_a_cached_file_that_is_no_program_is_fetched_again(self):
        # What a run from before this check can have left there.
        self.cache.mkdir()
        (self.cache / "SteamSetup.exe").write_bytes(PAGE)
        (self.feed / "SteamSetup.exe").write_bytes(INSTALLER)

        result = self.setup()

        self.assertIn("downloading SteamSetup.exe", result.stdout)
        self.assertEqual(Path(f"{self.record}.file").read_bytes(), INSTALLER)
        self.assertEqual((self.cache / "SteamSetup.exe").read_bytes(), INSTALLER)

    def test_a_cached_installer_is_used_without_asking_again(self):
        self.cache.mkdir()
        (self.cache / "SteamSetup.exe").write_bytes(INSTALLER)

        result = self.setup(
            WINSTEAM_STEAMSETUP_URL="http://127.0.0.1:1/unreachable")

        self.assertNotIn("downloading", result.stdout)
        self.assertEqual(Path(f"{self.record}.file").read_bytes(), INSTALLER)

    def test_an_installer_that_installed_nothing_is_not_kept(self):
        # A damaged installer still starts with "MZ". When the client does
        # not appear, the next run starts from a fresh download.
        (self.feed / "SteamSetup.exe").write_bytes(INSTALLER)
        self.installs(False)

        result = self.setup()

        self.assertEqual(result.returncode, 1)
        self.assertTrue(self.ran())
        self.assertIn("@@DONE fail Steam did not install", result.stdout)
        self.assertEqual(self.cached(), [])
        self.assertFalse((self.drive_c / "SteamSetup.exe").exists())

    def test_the_client_already_there_is_left_alone(self):
        steam = self.drive_c / "Program Files (x86)" / "Steam"
        steam.mkdir(parents=True)
        (steam / "steam.exe").write_bytes(b"MZ")

        result = self.setup(
            WINSTEAM_STEAMSETUP_URL="http://127.0.0.1:1/unreachable")

        self.assertIn("the client is already present", result.stdout)
        self.assertFalse(self.ran())


class _CutShort(http.server.BaseHTTPRequestHandler):
    """Promises the whole installer and hangs up after half of it."""

    requests = 0

    def do_GET(self):
        type(self).requests += 1
        self.send_response(200)
        self.send_header("Content-Length", str(len(INSTALLER)))
        self.end_headers()
        self.wfile.write(INSTALLER[:len(INSTALLER) // 2])

    def log_message(self, *args):
        pass


class BrokenTransferTests(ClientInstallerTestCase):
    def setUp(self):
        super().setUp()
        _CutShort.requests = 0
        self.server = http.server.HTTPServer(("127.0.0.1", 0), _CutShort)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}/SteamSetup.exe"

    def test_half_an_installer_is_not_kept_as_the_installer(self):
        result = self.setup(WINSTEAM_STEAMSETUP_URL=self.url)

        self.assertEqual(result.returncode, 1)
        self.assertEqual(_CutShort.requests, 1)
        self.assertIn("@@DONE fail could not download SteamSetup.exe",
                      result.stdout)
        self.assertFalse(self.ran())
        self.assertEqual(self.cached(), [])

    def test_the_run_after_a_broken_transfer_downloads_again(self):
        self.setup(WINSTEAM_STEAMSETUP_URL=self.url)
        (self.feed / "SteamSetup.exe").write_bytes(INSTALLER)

        result = self.setup()

        self.assertIn("downloading SteamSetup.exe", result.stdout)
        self.assertEqual(Path(f"{self.record}.file").read_bytes(), INSTALLER)


if __name__ == "__main__":
    unittest.main()
