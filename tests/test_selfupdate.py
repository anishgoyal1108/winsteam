"""WinSteam's own updater, and the hosts everything that asks GitHub goes to.

The release feed and the tag archive used to be fetched from addresses
spelled out in the script, so the updater could only ever be exercised
against a published release: the one situation in which a fault in it is
already in users' hands. WINSTEAM_GITHUB_API and WINSTEAM_GITHUB name the two
hosts, which lets a directory served as file:// stand in for both.
"""

import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = "someone/winsteam-fork"


class FeedTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        # A checkout of its own: `install` writes over WINSTEAM_HOME.
        self.home = self.base / "winsteam"
        (self.home / "patches").mkdir(parents=True)
        for name in ("winsteam-selfupdate.sh", "winsteam-update.sh",
                     "winsteam-env.sh", "winsteam_compat.py"):
            shutil.copy2(ROOT / name, self.home / name)
        for name in ("steam-runtimes.tsv", "compat-index.json"):
            shutil.copy2(ROOT / "patches" / name, self.home / "patches" / name)
        (self.home / "winsteam_launcher.py").write_text("# installed copy\n")
        (self.home / "VERSION").write_text("1.0.0\n")
        self.feed = self.base / "feed"

    def publish(self, tag, version=None):
        """Lay a release out the way GitHub serves one."""
        latest = self.feed / "api" / "repos" / REPO / "releases" / "latest"
        latest.parent.mkdir(parents=True, exist_ok=True)
        latest.write_text(json.dumps({"tag_name": tag, "name": tag}))
        archive = (self.feed / "web" / REPO / "archive" / "refs" / "tags"
                   / f"{tag}.tar.gz")
        archive.parent.mkdir(parents=True, exist_ok=True)
        top = f"winsteam-fork-{tag.lstrip('v')}"
        with tarfile.open(archive, "w:gz") as tar:
            for name, text in (
                ("winsteam_launcher.py", f"# release {tag}\n"),
                ("VERSION", f"{version or tag.lstrip('v')}\n"),
                ("new-in-this-release.sh", "#!/bin/sh\n"),
            ):
                data = text.encode()
                info = tarfile.TarInfo(f"{top}/{name}")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))

    def environment(self, **extra):
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("WINSTEAM_")
                       and key != "GITHUB_TOKEN"}
        environment.update({
            "HOME": str(self.base / "user"),
            "WINSTEAM_HOME": str(self.home),
            "WINSTEAM_CONFIG": str(self.base / "config"),
            "WINSTEAM_STATE": str(self.base / "state"),
            "WINSTEAM_CACHE": str(self.base / "cache"),
            "WINSTEAM_STEAM_ROOT": str(self.base / "steam"),
            "WINSTEAM_SELF_REPO": REPO,
            "WINSTEAM_GITHUB_API": f"file://{self.feed / 'api'}",
            "WINSTEAM_GITHUB": f"file://{self.feed / 'web'}",
        })
        environment.update(extra)
        return environment

    def run_script(self, script, *args, **extra):
        return subprocess.run(
            ["sh", str(self.home / script), *args],
            capture_output=True, text=True, timeout=60,
            env=self.environment(**extra))


class SelfUpdateTests(FeedTestCase):
    def selfupdate(self, *args, **extra):
        return self.run_script("winsteam-selfupdate.sh", *args, **extra)

    def test_check_finds_a_newer_release_in_the_feed(self):
        self.publish("v1.2.0")

        result = self.selfupdate("check")

        self.assertEqual(result.returncode, 10, result.stdout + result.stderr)
        self.assertIn("Installed: 1.0.0", result.stdout)
        self.assertIn("Available: v1.2.0", result.stdout)

    def test_check_is_quiet_about_the_release_already_installed(self):
        self.publish("v1.0.0")

        result = self.selfupdate("check")

        self.assertEqual(result.returncode, 0)
        self.assertIn("WinSteam 1.0.0 is up to date", result.stdout)

    def test_an_older_release_in_the_feed_is_not_an_update(self):
        self.publish("v0.9.0")

        self.assertEqual(self.selfupdate("check").returncode, 0)

    def test_a_feed_that_cannot_be_reached_is_said_and_is_not_an_error(self):
        result = self.selfupdate("check")

        self.assertEqual(result.returncode, 0)
        self.assertIn("Could not reach the release feed", result.stdout)
        # The page a person would open is named, on the configured host.
        self.assertIn(f"file://{self.feed / 'web'}/{REPO}/releases",
                      result.stdout)

    def test_install_unpacks_the_tag_archive_over_the_checkout(self):
        self.publish("v1.2.0")

        result = self.selfupdate("install")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("updated to v1.2.0", result.stdout)
        self.assertEqual((self.home / "VERSION").read_text(), "1.2.0\n")
        self.assertEqual((self.home / "winsteam_launcher.py").read_text(),
                         "# release v1.2.0\n")
        self.assertTrue((self.home / "new-in-this-release.sh").is_file())
        # What the release does not carry is left where it was.
        self.assertTrue((self.home / "winsteam-env.sh").is_file())

    def test_install_keeps_the_previous_tree_for_a_rollback(self):
        self.publish("v1.2.0")

        self.selfupdate("install")
        kept = list((self.base / "state").glob("winsteam-previous-*"))

        self.assertEqual(len(kept), 1)
        self.assertEqual((kept[0] / "VERSION").read_text(), "1.0.0\n")
        self.assertEqual((kept[0] / "winsteam_launcher.py").read_text(),
                         "# installed copy\n")

    def test_an_archive_that_is_not_winsteam_is_not_installed(self):
        self.publish("v1.2.0")
        archive = (self.feed / "web" / REPO / "archive" / "refs" / "tags"
                   / "v1.2.0.tar.gz")
        with tarfile.open(archive, "w:gz") as tar:
            data = b"something else\n"
            info = tarfile.TarInfo("other-project/README")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

        result = self.selfupdate("install")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not look like WinSteam", result.stderr)
        self.assertEqual((self.home / "VERSION").read_text(), "1.0.0\n")

    def test_a_missing_archive_installs_nothing(self):
        self.publish("v1.2.0")
        shutil.rmtree(self.feed / "web")

        result = self.selfupdate("install")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("download failed", result.stderr)
        self.assertEqual((self.home / "VERSION").read_text(), "1.0.0\n")

    def test_the_default_hosts_are_githubs(self):
        result = self.selfupdate("releases", WINSTEAM_GITHUB="",
                                 WINSTEAM_GITHUB_API="")

        self.assertEqual(result.stdout.strip(),
                         f"https://github.com/{REPO}/releases")


class BuildFeedTests(FeedTestCase):
    """The build updater asks the same two hosts."""

    UPSTREAM = "someone/proton-fork"

    def test_the_remote_listing_comes_from_the_configured_api_host(self):
        listing = (self.feed / "api" / "repos" / self.UPSTREAM / "releases")
        listing.parent.mkdir(parents=True)
        # curl appends the query string to the file name it asks for.
        text = json.dumps([{"tag_name": "build-two"}, {"tag_name": "build-one"}],
                          indent=1)
        for name in ("releases", "releases?per_page=20"):
            (listing.parent / name).write_text(text)

        result = self.run_script("winsteam-update.sh", "list", "--remote",
                                 WINSTEAM_REPO=self.UPSTREAM)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.split(), ["build-two", "build-one"])

    def test_no_script_spells_out_a_github_host_for_a_request(self):
        for name in ("winsteam-update.sh", "winsteam-selfupdate.sh"):
            with self.subTest(script=name):
                code = "\n".join(
                    line for line in (ROOT / name).read_text().splitlines()
                    if not line.lstrip().startswith("#"))

                self.assertNotIn("https://api.github.com", code)
                self.assertNotIn("https://github.com", code)

    def test_the_client_installer_has_an_address_override(self):
        text = (ROOT / "winsteam-setup.sh").read_text()

        self.assertIn("${WINSTEAM_STEAMSETUP_URL:-https://", text)


if __name__ == "__main__":
    unittest.main()
