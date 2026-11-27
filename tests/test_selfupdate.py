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

    def publish(self, tag, version=None, files=()):
        """Lay a release out the way GitHub serves one. `files` adds
        (path, text) pairs to the three every release here has."""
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
                *files,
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

    def test_a_feed_that_cannot_be_reached_is_said_with_a_code_of_its_own(self):
        # Not 0: the settings window put this under "Up to date" when it was.
        result = self.selfupdate("check")

        self.assertEqual(result.returncode, 12)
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

    def kept_copies(self):
        return list((self.base / "state").glob("winsteam-previous-*"))

    def assert_untouched(self):
        self.assertEqual((self.home / "VERSION").read_text(), "1.0.0\n")
        self.assertEqual((self.home / "winsteam_launcher.py").read_text(),
                         "# installed copy\n")
        self.assertEqual(self.kept_copies(), [])

    def test_install_does_not_go_back_to_an_older_release(self):
        # Measured before this existed: a 0.2.0 tree and a feed whose newest
        # release was older ended as that older release, "updated to" it.
        self.publish("v0.9.0")

        result = self.selfupdate("install")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("nothing to install", result.stdout)
        self.assertNotIn("updated to", result.stdout)
        self.assert_untouched()

    def test_install_does_nothing_when_the_release_is_the_installed_one(self):
        self.publish("v1.0.0")

        result = self.selfupdate("install")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("nothing to install", result.stdout)
        self.assert_untouched()

    def test_force_installs_the_same_release_again(self):
        self.publish("v1.0.0")

        result = self.selfupdate("install", WINSTEAM_FORCE="1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("updated to v1.0.0", result.stdout)
        self.assertEqual((self.home / "winsteam_launcher.py").read_text(),
                         "# release v1.0.0\n")
        self.assertEqual(len(self.kept_copies()), 1)

    def make_checkout(self):
        (self.home / ".git" / "objects").mkdir(parents=True)
        (self.home / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        (self.home / ".git" / "objects" / "work").write_text("not pushed\n")

    def test_a_git_checkout_is_not_replaced(self):
        # Measured before this existed: install removed .git from the tree
        # and from the copy it kept, and with it every commit made there.
        self.make_checkout()
        self.publish("v1.2.0")

        result = self.selfupdate("install")

        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("is a git checkout", result.stdout)
        self.assertIn("pull", result.stdout)
        self.assertEqual((self.home / ".git" / "objects" / "work").read_text(),
                         "not pushed\n")
        self.assert_untouched()
        self.assertFalse((self.base / "cache" / "selfupdate").exists())

    def test_a_git_checkout_is_not_replaced_when_forced_either(self):
        self.make_checkout()
        self.publish("v1.2.0")

        result = self.selfupdate("install", WINSTEAM_FORCE="1")

        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertTrue((self.home / ".git" / "HEAD").is_file())
        self.assert_untouched()

    def test_check_tells_a_git_checkout_to_use_git(self):
        self.make_checkout()
        self.publish("v1.2.0")

        result = self.selfupdate("check")

        # Not 10, which is "install puts it in here": install refuses a
        # checkout, and the settings window offered it all the same.
        self.assertEqual(result.returncode, 11, result.stdout + result.stderr)
        self.assertIn("git checkout", result.stdout)
        self.assertIn(f'git -C "{self.home}" pull', result.stdout)

    def test_check_tells_a_package_to_use_pacman_with_the_same_code(self):
        self.publish("v1.2.0")
        path = self.shim("pacman", "#!/bin/sh\nexit 0\n")

        result = self.selfupdate("check", PATH=path)

        self.assertEqual(result.returncode, 11, result.stdout + result.stderr)
        self.assertIn("installed as a package", result.stdout)
        self.assertIn("Available: v1.2.0", result.stdout)
        # And install refuses it, which is why check does not say 10.
        self.assertEqual(self.selfupdate("install", PATH=path).returncode, 3)

    def test_a_package_that_is_up_to_date_is_up_to_date(self):
        self.publish("v1.0.0")
        path = self.shim("pacman", "#!/bin/sh\nexit 0\n")

        self.assertEqual(self.selfupdate("check", PATH=path).returncode, 0)

    def test_check_says_nothing_about_git_to_a_plain_copy(self):
        self.publish("v1.2.0")

        self.assertNotIn("git", self.selfupdate("check").stdout)

    def shim(self, name, script):
        """A command of that name that the script finds first."""
        directory = self.base / "shim"
        directory.mkdir(exist_ok=True)
        (directory / name).write_text(script)
        (directory / name).chmod(0o755)
        return f"{directory}{os.pathsep}{os.environ['PATH']}"

    def test_nothing_is_replaced_when_the_copy_of_the_current_files_fails(self):
        # Measured before this existed: cp's failure was sent to /dev/null,
        # the update went ahead, and "previous version kept at" named an
        # empty directory.
        self.publish("v1.2.0")
        path = self.shim("cp", "#!/bin/sh\necho 'cp: no space left' >&2\nexit 1\n")

        result = self.selfupdate("install", PATH=path)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not keep a copy of the current files",
                      result.stderr)
        self.assertIn("nothing was changed", result.stderr)
        self.assertIn("no space left", result.stderr)
        self.assert_untouched()

    def test_a_directory_of_the_release_replaces_the_installed_one(self):
        # Measured before this existed: a patch module a release had dropped
        # stayed in patches/, where the patch runner runs whatever it finds.
        dropped = self.home / "patches" / "20-dropped-module.sh"
        dropped.write_text("#!/bin/sh\n")
        (self.home / "patches" / "__pycache__").mkdir()
        (self.home / "patches" / "__pycache__" / "x.pyc").write_text("")
        (self.home / "my-notes.txt").write_text("mine\n")
        (self.home / ".github" / "workflows").mkdir(parents=True)
        (self.home / ".github" / "workflows" / "dropped.yml").write_text("")
        self.publish("v1.2.0", files=(
            ("patches/10-kept-module.sh", "#!/bin/sh\n"),
            ("patches/data/payload", "new\n"),
            (".github/workflows/tests.yml", "on: push\n"),
        ))

        result = self.selfupdate("install")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            sorted(path.relative_to(self.home / "patches").as_posix()
                   for path in (self.home / "patches").rglob("*")
                   if path.is_file()),
            ["10-kept-module.sh", "data/payload"])
        self.assertEqual(
            [path.name for path in (self.home / ".github" / "workflows").iterdir()],
            ["tests.yml"])
        # Said, and still in the copy that was kept.
        self.assertIn("no longer installed", result.stdout)
        self.assertIn("  patches/20-dropped-module.sh\n", result.stdout)
        self.assertIn("  patches/compat-index.json\n", result.stdout)
        self.assertNotIn("__pycache__", result.stdout)
        kept, = self.kept_copies()
        self.assertTrue((kept / "patches" / "20-dropped-module.sh").is_file())
        # Beside the directories nothing is taken away.
        self.assertEqual((self.home / "my-notes.txt").read_text(), "mine\n")
        self.assertTrue((self.home / "winsteam-env.sh").is_file())

    def test_a_release_without_that_directory_leaves_it_alone(self):
        self.publish("v1.2.0")

        result = self.selfupdate("install")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("no longer installed", result.stdout)
        self.assertTrue((self.home / "patches" / "compat-index.json").is_file())

    def test_the_updater_survives_being_replaced_while_it_runs(self):
        # The release carries the updater itself. Written in place it would
        # change under the shell that is reading it, and the shell would go
        # on at its old position in the new text: here, into "exit 99".
        self.publish("v1.2.0", files=(
            ("winsteam-selfupdate.sh", "#!/bin/sh\n" + "exit 99\n" * 8000),
        ))

        result = self.selfupdate("install")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("previous version kept at", result.stdout)
        self.assertIn("updated to v1.2.0", result.stdout)
        self.assertTrue((self.home / "winsteam-selfupdate.sh").read_text()
                        .startswith("#!/bin/sh\nexit 99\n"))

    def test_nothing_temporary_is_left_after_an_install_or_a_failure(self):
        self.publish("v1.2.0")
        self.selfupdate("install")
        self.assertFalse((self.base / "cache" / "selfupdate").exists())

        (self.home / "VERSION").write_text("1.0.0\n")
        archive = (self.feed / "web" / REPO / "archive" / "refs" / "tags"
                   / "v1.2.0.tar.gz")
        archive.write_bytes(archive.read_bytes()[:40])

        result = self.selfupdate("install")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not unpack the release", result.stderr)
        self.assertFalse((self.base / "cache" / "selfupdate").exists())

    # A replacement that fails or is interrupted.
    REAL_TAR = shutil.which("tar")

    def test_a_failed_replacement_puts_the_kept_copy_back(self):
        # patches/ is replaced by the release's, so it is gone by the time
        # the new files are written, and writing them fails.
        self.publish("v1.2.0", files=(("patches/10-new.sh", "#!/bin/sh\n"),))
        path = self.shim("tar", "#!/bin/sh\n"
                         '[ "$1" = xf ] && { cat >/dev/null; exit 1; }\n'
                         f'exec {self.REAL_TAR} "$@"\n')

        result = self.selfupdate("install", PATH=path)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not install the new files", result.stderr)
        self.assertIn("back in place", result.stderr)
        self.assertEqual((self.home / "VERSION").read_text(), "1.0.0\n")
        self.assertTrue((self.home / "patches" / "compat-index.json").is_file())
        self.assertFalse((self.home / "patches" / "10-new.sh").exists())
        self.assertFalse((self.home / ".winsteam-release-files").exists())
        self.assertEqual(len(self.kept_copies()), 1)

    def test_an_interrupted_replacement_puts_the_kept_copy_back(self):
        # The new files are written whole, and the updater is sent TERM
        # while it writes them: only the trap can put the old ones back.
        self.publish("v1.2.0")
        path = self.shim("tar", "#!/bin/sh\n"
                         'if [ "$1" = xf ]; then\n'
                         '  p=$PPID; top=\n'
                         '  while [ -n "$p" ] && [ "$p" -gt 1 ]; do\n'
                         "    tr '\\0' ' ' < /proc/$p/cmdline | grep -qx 'sh [^ ]*/winsteam-selfupdate.sh install ' && top=$p\n"
                         "    p=$(ps -o ppid= -p \"$p\" | tr -d ' ')\n"
                         '  done\n'
                         '  [ -n "$top" ] && kill -TERM "$top"\n'
                         'fi\n'
                         f'exec {self.REAL_TAR} "$@"\n')

        result = self.selfupdate("install", PATH=path)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("the update was interrupted", result.stderr)
        self.assertIn("back in place", result.stderr)
        self.assertEqual((self.home / "VERSION").read_text(), "1.0.0\n")
        self.assertEqual((self.home / "winsteam_launcher.py").read_text(),
                         "# installed copy\n")

    def test_an_install_notes_the_releases_top_level_files(self):
        self.publish("v1.2.0", files=(("patches/x.sh", ""),))

        self.assertEqual(self.selfupdate("install").returncode, 0)

        self.assertEqual(
            (self.home / ".winsteam-release-files").read_text(),
            "VERSION\nnew-in-this-release.sh\nwinsteam_launcher.py\n")

    def test_a_top_level_file_the_next_release_dropped_is_removed(self):
        self.publish("v1.2.0", files=(("old-tool.sh", "#!/bin/sh\n"),))
        self.assertEqual(self.selfupdate("install").returncode, 0)
        (self.home / "my-notes.txt").write_text("mine\n")
        self.publish("v1.3.0")

        result = self.selfupdate("install")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.home / "old-tool.sh").exists())
        self.assertIn("no longer installed", result.stdout)
        self.assertIn("  old-tool.sh\n", result.stdout)
        self.assertEqual((self.home / "my-notes.txt").read_text(), "mine\n")
        self.assertTrue((self.home / "winsteam-env.sh").is_file())
        self.assertNotIn("old-tool.sh",
                         (self.home / ".winsteam-release-files").read_text())
        newest = max(self.kept_copies())
        self.assertTrue((newest / "old-tool.sh").is_file())

    def test_with_no_list_nothing_beside_the_release_is_removed(self):
        (self.home / "old-tool.sh").write_text("#!/bin/sh\n")
        self.publish("v1.2.0")

        result = self.selfupdate("install")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.home / "old-tool.sh").is_file())
        self.assertNotIn("old-tool.sh", result.stdout)

    def test_a_listed_name_outside_the_install_is_never_removed(self):
        victim = self.base / "victim"
        victim.write_text("not ours\n")
        (self.home / "patches" / "inner").write_text("")
        (self.home / ".winsteam-release-files").write_text(
            "../victim\npatches/inner\n..\n")
        self.publish("v1.2.0")

        result = self.selfupdate("install")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(victim.read_text(), "not ours\n")
        self.assertNotIn("victim", result.stdout)

    # The name every installed updater recognises a release by.
    def test_the_release_marker_is_pinned(self):
        """Every copy already installed, 0.2.0's included, recognises a
        release by winsteam_launcher.py at the top of the archive. Renaming
        that file strands every copy that updates in place, as the 0.1.0
        rename did: only rename it with a second marker the updater accepts
        for at least one release before."""
        self.assertTrue((ROOT / "winsteam_launcher.py").is_file())
        script = (ROOT / "winsteam-selfupdate.sh").read_text()
        self.assertIn('[ -f "$_d/winsteam_launcher.py" ]', script)
        self.assertIn('[ -f "$_src/winsteam_launcher.py" ]', script)
        package = (ROOT / "PKGBUILD").read_text()
        self.assertIn("winsteam_launcher.py", package)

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
