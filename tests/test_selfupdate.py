"""WinSteam's own updater, with a directory served as file:// in place of both GitHub hosts."""

import functools
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path

from tests import _manifest as manifest
from tests import _packages as packages
from tests._manifest import modules as installed_modules

ROOT = Path(__file__).resolve().parents[1]
REPO = "someone/winsteam-fork"
UPDATER = ROOT / "winsteam-selfupdate.sh"


def release_names(version):
    """The files a release carries, named as the feed lists them."""
    return [f"winsteam-{version}.tar.gz", f"winsteam-{version}-1-x86_64.pkg.tar.zst",
            f"winsteam-{version}-1.x86_64.rpm", f"winsteam_{version}-1_amd64.deb",
            f"WinSteam-{version}-x86_64.AppImage", "SHA256SUMS"]


def packed(files, top="winsteam-release"):
    """A gzipped tar of {path: text or bytes}, under one folder unless `top` is empty."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz", compresslevel=1) as tar:
        for name, content in files.items():
            data = content.encode() if isinstance(content, str) else content
            info = tarfile.TarInfo(f"{top}/{name}" if top else name)
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


@functools.lru_cache(maxsize=None)
def full_release(version, updater=None):
    """The archive of a whole release of that version, as the tree here would publish it."""
    names = [words[1] for words in manifest.entries() if words[0] in ("module", "data")]
    files = {name: (ROOT / name).read_bytes() for name in [*names, "install.sh", "packaging/stage.sh"]}
    files["VERSION"] = f"{version}\n"
    if updater is not None:
        files["winsteam-selfupdate.sh"] = updater
    return packed(files, top=f"winsteam-{version}")


def small_release(installer, leave_out=(), top="winsteam-release"):
    """An archive with the four files the updater asks for and an installer of the test's own."""
    files = {"winsteam_launcher.py": "# a release\n", "install.sh": installer,
             "packaging/stage.sh": (ROOT / "packaging/stage.sh").read_text(),
             "packaging/manifest": (ROOT / "packaging/manifest").read_text()}
    return packed({name: text for name, text in files.items() if name not in leave_out}, top=top)


# Takes the copy apart the way a release that fails half way would, then says how it ends.
BREAKING_INSTALLER = """#!/bin/sh
printf '%s\\n' "$@" > "$RECORD"
lib="$2/lib/winsteam"
[ -z "${SIGNAL_THE_UPDATER:-}" ] || kill -TERM "$PPID"
[ -z "${FLAG:-}" ] || : > "$FLAG"
rm -rf "$lib/winsteam" "$lib/VERSION" "$2/bin/winsteam-game"
rm -f "$XDG_DATA_HOME/applications/winsteam-launcher.desktop"
rm -f "$XDG_DATA_HOME/icons/hicolor/scalable/apps/winsteam.svg"
echo "half a release" > "$lib/winsteam-game.sh"
echo "#!/bin/sh" > "$lib/patches/50-from-the-failed-release.sh"
echo "from the failed release" > "$lib/.winsteam-install"
echo "from the failed release" > "$lib/.left-by-the-failed-release"
rm -f "$2/bin/old-tool"
echo "the stand-in installer says why" >&2
exit "${INSTALLER_ENDS:-1}"
"""


class FeedTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        # A copy of its own, laid out flat as a checkout is.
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

    def publish(self, tag, files=None, sums=None, names=None, indent=2):
        """Lay a release out the way GitHub serves one: the feed's entry and the files to download."""
        version = tag.lstrip("v")
        latest = self.feed / "api" / "repos" / REPO / "releases" / "latest"
        latest.parent.mkdir(parents=True, exist_ok=True)
        listed = release_names(version) if names is None else names
        latest.write_text(json.dumps({
            "tag_name": tag, "name": tag, "author": {"login": "someone", "name": "x.rpm"},
            "assets": [{"name": "shown " + name, "uploader": {"login": "someone"}, "size": 1,
                        "browser_download_url": f"https://example.invalid/{REPO}/releases/download/"
                                                f"{tag}/{name}"} for name in listed]}, indent=indent))
        folder = self.feed / "web" / REPO / "releases" / "download" / tag
        folder.mkdir(parents=True, exist_ok=True)
        for name, data in (files or {}).items():
            (folder / name).write_bytes(data)
        if sums is None:
            sums = "".join(f"{hashlib.sha256(data).hexdigest()}  {name}\n"
                           for name, data in (files or {}).items())
        if sums is not False:
            (folder / "SHA256SUMS").write_text(sums)
        return folder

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
        return {key: value for key, value in environment.items() if value is not None}

    def run_script(self, script, *args, **extra):
        return subprocess.run(
            ["sh", str(self.home / script), *args],
            capture_output=True, text=True, timeout=60,
            env=self.environment(**extra))

    def selfupdate(self, *args, **extra):
        return self.run_script("winsteam-selfupdate.sh", *args, **extra)

    def kind(self, word):
        (self.home / manifest.KIND_FILE).write_text(word)

    def shim(self, name, script):
        """A command of that name that the script finds first."""
        directory = self.base / "shim"
        directory.mkdir(exist_ok=True)
        (directory / name).write_text(script)
        (directory / name).chmod(0o755)
        return f"{directory}{os.pathsep}{os.environ['PATH']}"

    def page(self, tag="v1.2.0"):
        return f"file://{self.feed / 'web'}/{REPO}/releases/tag/{tag}"


class CheckTests(FeedTestCase):
    """What `check` answers, for each way a copy can have come."""

    def checked(self, code, **extra):
        result = self.selfupdate("check", **extra)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        return result.stdout

    def test_an_installer_or_appimage_copy_is_told_a_newer_release_can_be_put_in_here(self):
        for word in ("installer\n", "appimage\n"):
            with self.subTest(kind=word):
                self.kind(word)
                self.publish("v1.2.0")

                self.assertEqual(self.checked(10), "Installed: 1.0.0\nAvailable: v1.2.0\n")

    def test_check_is_quiet_about_the_release_already_installed(self):
        for word in ("installer\n", "pacman\n", "appimage\n", None):
            with self.subTest(kind=word):
                (self.home / manifest.KIND_FILE).unlink(missing_ok=True)
                if word:
                    self.kind(word)
                self.publish("v1.0.0")

                self.assertEqual(self.checked(0), "WinSteam 1.0.0 is up to date.\n")

    def test_an_older_release_in_the_feed_is_not_an_update(self):
        self.kind("installer\n")
        self.publish("v0.9.0")

        self.assertEqual(self.checked(0), "WinSteam 1.0.0 is up to date.\n")

    def test_a_feed_that_cannot_be_reached_is_said_with_a_code_of_its_own(self):
        # Not 0, which the settings window shows as "Up to date".
        self.kind("installer\n")

        said = self.checked(12)

        # The page a person would open is named, on the configured host.
        self.assertEqual(said, "WinSteam 1.0.0 is installed.\nCould not reach the release feed at "
                         f"file://{self.feed / 'web'}/{REPO}/releases\n")

    def test_each_package_is_told_its_own_command_and_the_file_to_give_it(self):
        self.publish("v1.2.0")
        for word, tool, command, name in (
                ("pacman", "pacman", "sudo pacman -U", "winsteam-1.2.0-1-x86_64.pkg.tar.zst"),
                ("rpm", "dnf", "sudo dnf install", "winsteam-1.2.0-1.x86_64.rpm"),
                ("deb", "apt", "sudo apt install", "winsteam_1.2.0-1_amd64.deb")):
            with self.subTest(kind=word):
                self.kind(word + "\n")

                self.assertEqual(self.checked(11), (
                    "Installed: 1.0.0\nAvailable: v1.2.0\n\n"
                    f"This copy was installed as a package, so it is updated with {tool} "
                    "and not from here.\n"
                    f"Download {name} from:\n  {self.page()}\nand install it:\n"
                    f"  {command} ./{name}\n"))

    def test_a_feed_on_one_line_is_read_the_same(self):
        self.kind("rpm\n")
        self.publish("v1.2.0", indent=None)

        self.assertIn("\n  sudo dnf install ./winsteam-1.2.0-1.x86_64.rpm\n", self.checked(11))

    def test_a_feed_that_lists_no_such_file_gets_the_ending_in_place_of_a_name(self):
        self.publish("v1.2.0", names=["winsteam-1.2.0.tar.gz", "SHA256SUMS"])
        for word, command, ending in (("pacman", "sudo pacman -U", ".pkg.tar.zst"),
                                      ("rpm", "sudo dnf install", ".rpm"),
                                      ("deb", "sudo apt install", ".deb")):
            with self.subTest(kind=word):
                self.kind(word + "\n")

                said = self.checked(11)

                self.assertIn(f"\nDownload the {ending} file from:\n  {self.page()}\n", said)
                self.assertTrue(said.endswith(f"and install it:\n  {command} ./winsteam*{ending}\n"), said)

    def test_a_name_that_is_more_than_a_file_name_is_never_put_into_the_command(self):
        self.kind("rpm\n")
        self.publish("v1.2.0", names=["x; touch owned.rpm", "$(id).rpm", "a b.rpm", "`id`.rpm", "a'b.rpm"])

        said = self.checked(11)

        self.assertTrue(said.endswith("and install it:\n  sudo dnf install ./winsteam*.rpm\n"), said)

    def test_the_first_file_with_the_ending_is_the_one_named(self):
        self.kind("deb\n")
        self.publish("v1.2.0", names=["notes.txt", "winsteam_1.2.0-1_amd64.deb", "other.deb"])

        self.assertTrue(self.checked(11).endswith("  sudo apt install ./winsteam_1.2.0-1_amd64.deb\n"))

    def test_an_appimage_copy_is_offered_the_install_whatever_the_feed_lists(self):
        self.kind("appimage\n")
        self.publish("v1.2.0", names=[])

        self.assertEqual(self.checked(10), "Installed: 1.0.0\nAvailable: v1.2.0\n")

    def test_a_copy_with_no_word_is_told_to_run_the_installer_of_the_release(self):
        self.publish("v1.2.0")
        for word in (None, "", "snap\n", "pacman extra\n", "PACMAN\n"):
            with self.subTest(kind=word):
                (self.home / manifest.KIND_FILE).unlink(missing_ok=True)
                if word is not None:
                    self.kind(word)

                said = self.checked(11)

                self.assertEqual(said, (
                    "Installed: 1.0.0\nAvailable: v1.2.0\n\n"
                    "This copy has no record of how it was installed, so it is not replaced "
                    "from here.\n"
                    f"Download winsteam-1.2.0.tar.gz from:\n  {self.page()}\n"
                    "unpack it and run its install.sh.\n"))
                self.assertNotIn("git", said)

    def test_a_word_without_its_newline_is_read(self):
        self.kind("deb")
        self.publish("v1.2.0")

        self.assertIn("updated with apt", self.checked(11))

    def make_checkout(self):
        (self.home / ".git" / "objects").mkdir(parents=True)
        (self.home / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        (self.home / ".git" / "objects" / "work").write_text("not pushed\n")

    def test_a_git_checkout_is_told_to_use_git(self):
        self.make_checkout()
        self.publish("v1.2.0")

        # Not 10, which is "install puts it in here": install refuses a checkout.
        self.assertEqual(self.checked(11), (
            "Installed: 1.0.0\nAvailable: v1.2.0\n\n"
            "This copy is a git checkout, so it is updated with git and not from here:\n"
            f'  git -C "{self.home}" pull\n'))

    def test_a_git_checkout_is_one_whatever_word_lies_in_it(self):
        self.make_checkout()
        self.kind("installer\n")
        self.publish("v1.2.0")

        self.assertIn("is a git checkout", self.checked(11))

    def test_no_package_manager_is_asked_who_owns_the_copy(self):
        asked = self.base / "asked"
        path = self.shim("pacman", f"#!/bin/sh\necho \"$*\" >> '{asked}'\nexit 0\n")
        self.publish("v1.2.0")

        without_word = self.checked(11, PATH=path)
        self.kind("installer\n")
        self.checked(10, PATH=path)

        self.assertIn("no record of how it was installed", without_word)
        self.assertFalse(asked.exists())

    def test_the_default_hosts_are_githubs(self):
        result = self.selfupdate("releases", WINSTEAM_GITHUB="",
                                 WINSTEAM_GITHUB_API="")

        self.assertEqual(result.stdout.strip(),
                         f"https://github.com/{REPO}/releases")

    def test_the_usage_names_the_two_other_ways(self):
        result = self.selfupdate("wibble")

        self.assertEqual(result.returncode, 2)
        self.assertIn("11 when a newer release comes another way (a package or git),\n", result.stdout)
        self.assertNotIn("AppImage", result.stdout)
        self.assertNotIn("pacman", result.stdout)


class RefusedInstallTests(FeedTestCase):
    """`install` on a copy that is replaced another way: said, and nothing is touched."""

    def snapshot(self):
        return {str(path.relative_to(self.base)): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in self.base.rglob("*") if path.is_file() and self.feed not in path.parents}

    def test_every_copy_but_the_installers_is_told_its_way_and_left_alone(self):
        self.publish("v1.2.0", files={"winsteam-1.2.0.tar.gz": full_release("1.2.0")})
        for word, said in (("pacman\n", "  sudo pacman -U ./winsteam-1.2.0-1-x86_64.pkg.tar.zst\n"),
                           ("rpm\n", "  sudo dnf install ./winsteam-1.2.0-1.x86_64.rpm\n"),
                           ("deb\n", "  sudo apt install ./winsteam_1.2.0-1_amd64.deb\n"),
                           (None, "unpack it and run its install.sh.\n"),
                           ("snap\n", "unpack it and run its install.sh.\n")):
            for force in (None, "1"):
                with self.subTest(kind=word, force=force):
                    (self.home / manifest.KIND_FILE).unlink(missing_ok=True)
                    if word:
                        self.kind(word)
                    before = self.snapshot()

                    result = self.selfupdate("install", WINSTEAM_FORCE=force)

                    self.assertEqual((result.returncode, result.stderr), (3, ""), result.stdout)
                    self.assertIn(said, result.stdout)
                    self.assertNotIn("Installed:", result.stdout)
                    self.assertEqual(self.snapshot(), before)

    def test_a_git_checkout_is_not_replaced_forced_or_not(self):
        # Replacing a checkout would remove .git and every commit made there.
        (self.home / ".git").mkdir()
        (self.home / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        self.kind("installer\n")
        self.publish("v1.2.0", files={"winsteam-1.2.0.tar.gz": full_release("1.2.0")})
        before = self.snapshot()

        for force in (None, "1"):
            with self.subTest(force=force):
                result = self.selfupdate("install", WINSTEAM_FORCE=force)

                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn("is a git checkout", result.stdout)
                self.assertIn(f'git -C "{self.home}" pull', result.stdout)
                self.assertEqual(self.snapshot(), before)

    def test_an_installer_copy_in_a_folder_the_installer_does_not_make_is_refused(self):
        self.kind("installer\n")
        self.publish("v1.2.0", files={"winsteam-1.2.0.tar.gz": full_release("1.2.0")})
        before = self.snapshot()

        result = self.selfupdate("install")

        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr, f"ERROR: {self.home} is not a folder the installer made "
                         "(PREFIX/lib/winsteam); nothing was changed\n")
        self.assertEqual(self.snapshot(), before)

    def test_install_says_when_the_feed_cannot_be_reached(self):
        self.kind("installer\n")

        result = self.selfupdate("install")

        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr, "ERROR: could not reach the release feed at "
                         f"file://{self.feed / 'web'}/{REPO}/releases\n")


class InstalledCase(unittest.TestCase):
    """A copy the installer made, at version 1.0.0, in a box with a feed beside it."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.box = manifest.InstallerBox(self.base / "t")
        self.outside = self.base / "outside"
        self.outside.mkdir()
        self.feed = self.outside / "feed"
        self.state = self.outside / "state"
        self.cache = self.outside / "cache"
        self.record = self.outside / "installer-arguments"

    def install(self):
        made = self.box.run()
        self.assertEqual(made.returncode, 0, made.stderr)
        (self.box.lib / "VERSION").write_text("1.0.0\n")

    publish = FeedTestCase.publish

    def release(self, tag, archive, **keywords):
        return self.publish(tag, files={f"winsteam-{tag.lstrip('v')}.tar.gz": archive}, **keywords)

    def shim(self, name, script):
        directory = self.outside / "shim"
        directory.mkdir(exist_ok=True)
        (directory / name).write_text(script)
        (directory / name).chmod(0o755)
        return directory

    def update(self, *arguments, front=None, **extra):
        """The installed copy's own updater, with the box's stand-in tools before the real ones."""
        folders = [str(front)] if front else []
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith(("WINSTEAM_", "XDG_")) and key != "GITHUB_TOKEN"}
        environment.update({
            "PATH": os.pathsep.join([*folders, self.box.path, os.environ["PATH"]]),
            "HOME": str(self.box.home), "XDG_DATA_HOME": str(self.box.data),
            "TMPDIR": str(self.box.scratch),
            "WINSTEAM_PYTHON": sys.executable,
            "WINSTEAM_CONFIG": str(self.outside / "config"),
            "WINSTEAM_STATE": str(self.state),
            "WINSTEAM_CACHE": str(self.cache),
            "WINSTEAM_STEAM_ROOT": str(self.outside / "steam"),
            "WINSTEAM_SELF_REPO": REPO,
            "WINSTEAM_GITHUB_API": f"file://{self.feed / 'api'}",
            "WINSTEAM_GITHUB": f"file://{self.feed / 'web'}",
            "RECORD": str(self.record),
        })
        environment.update(extra)
        return subprocess.run(
            ["sh", str(self.box.lib / "winsteam-selfupdate.sh"), *(arguments or ("install",))],
            capture_output=True, text=True, timeout=120,
            env={key: value for key, value in environment.items() if value is not None})

    def snapshot(self):
        """Every file and link of the home, the data folder and the prefix: its mode and a digest."""
        found = {}
        for path in self.box.base.rglob("*"):
            name = "/" + str(path.relative_to(self.box.base))
            if name.startswith(("/box/", "/tools/")) or (path.is_dir() and not path.is_symlink()):
                continue
            found[name] = (path.lstat().st_mode & 0o777, os.readlink(path) if path.is_symlink()
                           else hashlib.sha256(path.read_bytes()).hexdigest())
        return found

    def kept(self):
        return sorted(self.state.glob("winsteam-previous-*")) if self.state.is_dir() else []

    def backup(self):
        """The one copy of the previous files the update kept."""
        kept = self.kept()
        self.assertEqual(len(kept), 1, kept)
        return kept[0]

    def recorded(self):
        """What the stand-in installer was started with."""
        self.assertTrue(self.record.is_file(), "the release's installer was not run")
        return self.record.read_text()

    def assert_unchanged(self, before, result, said):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(said, result.stderr)
        self.assertNotIn("updated to", result.stdout)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.cache / "selfupdate").exists())


class InstallTests(InstalledCase):
    """`install` on a copy the installer made: the release's own installer puts the new one in."""

    def test_the_release_is_downloaded_checked_and_installed_over_the_copy(self):
        self.install()
        folder = self.release("v1.2.0", full_release("1.2.0"))

        result = self.update()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("ERROR", result.stderr)
        backup = self.backup()
        self.assertEqual(result.stdout, (
            f"downloading file://{folder}/winsteam-1.2.0.tar.gz\n"
            f"updated to v1.2.0\nprevious version kept at {backup}\n"))
        self.assertEqual((self.box.lib / "VERSION").read_text(), "1.2.0\n")
        self.assertEqual((self.box.lib / manifest.KIND_FILE).read_text(), "installer\n")
        self.assertEqual(self.box.files(), self.box.expected())
        self.assertFalse((self.cache / "selfupdate").exists())
        self.assertEqual(self.update("check").returncode, 0)

    def test_a_running_kde_desktop_is_told_once_that_icons_changed(self):
        self.install()
        self.box.tool("dbus-send", manifest.ICON_SIGNAL)
        self.box.tool("xdg-mime", manifest.ASKING_XDG_MIME)
        self.assertEqual(self.box.calls("bus"), [])
        self.release("v1.2.0", full_release("1.2.0"))

        result = self.update(DBUS_SESSION_BUS_ADDRESS=manifest.SESSION_BUS)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.box.lib / "VERSION").read_text(), "1.2.0\n")
        asked = [call for call in self.box.calls("bus") if call.startswith(manifest.DESKTOP_QUESTION)]
        self.assertTrue(asked)
        told = [call for call in self.box.calls("bus") if call not in asked]
        self.assertEqual(told, [manifest.icon_signal()])

    def test_an_icon_cache_from_before_is_not_trusted_after_the_update(self):
        self.install()
        cache = manifest.icon_cache(self.box.data, time.time())
        self.release("v1.2.0", full_release("1.2.0"))

        result = self.update()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.box.lib / "VERSION").read_text(), "1.2.0\n")
        self.assertFalse(manifest.gtk_trusts(cache))

    def test_the_archive_and_the_checksums_the_build_script_makes_are_what_the_updater_installs_from(self):
        tree = packages.tree_at_version(self.outside / "tree", "1.2.0")
        build = packages.BuildBox(self.outside / "build", script=tree / "packaging/build.sh", rsvg=False)
        built = build.run("archive", str(build.out))
        self.assertEqual((built.returncode, built.stderr), (0, ""))
        for name in release_names("1.2.0")[1:5]:
            (build.out / name).write_text("another file of the release\n")
        summed = build.run("sums", str(build.out))
        self.assertEqual((summed.returncode, summed.stderr), (0, ""))
        self.install()
        self.release("v1.2.0", (build.out / "winsteam-1.2.0.tar.gz").read_bytes(),
                     sums=(build.out / "SHA256SUMS").read_text())

        result = self.update()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("updated to v1.2.0\n", result.stdout)
        self.assertEqual((self.box.lib / "VERSION").read_text(), "1.2.0\n")
        self.assertEqual(self.box.files(), self.box.expected())
        self.assertEqual(self.update("check").returncode, 0)

    def test_the_copy_as_it_was_is_kept_without_its_python_environment(self):
        self.box.set(system_imports=False)
        self.install()
        (self.box.lib / "winsteam-games.conf").write_text("[10]\nNAME=mine\n")
        before = self.snapshot()
        self.release("v1.2.0", full_release("1.2.0"))

        self.assertEqual(self.update().returncode, 0)

        backup = self.backup()
        prefix = "/" + str(self.box.lib.relative_to(self.box.base)) + "/"
        self.assertEqual(
            {name: (path.stat().st_mode & 0o777, hashlib.sha256(path.read_bytes()).hexdigest())
             for name, path in ((prefix + str(path.relative_to(backup / "lib")), path)
                                for path in (backup / "lib").rglob("*") if path.is_file())},
            {name: value for name, value in before.items()
             if name.startswith(prefix) and not name.startswith(prefix + "venv/")})
        self.assertEqual((backup / "lib/VERSION").read_text(), "1.0.0\n")
        self.assertFalse((backup / "lib/venv").exists())
        self.assertTrue((backup / "outside.tar").is_file())
        with tarfile.open(backup / "outside.tar") as tar:
            self.assertEqual(sorted("/" + name for name in tar.getnames()),
                             sorted(str(self.box.base) + name for name in before
                                    if not name.startswith(prefix)))

    def test_the_python_environment_and_a_file_of_the_users_stay_where_they_are(self):
        self.box.set(system_imports=False)
        self.install()
        (self.box.lib / "venv/made-by-the-first-install").write_text("kept\n")
        (self.box.lib / "winsteam-games.conf").write_text("[10]\nNAME=mine\n")
        made = self.box.calls("python").count(f"-m venv {self.box.lib}/venv")
        self.release("v1.2.0", full_release("1.2.0"))

        self.assertEqual(self.update().returncode, 0)

        self.assertEqual((self.box.lib / "venv/made-by-the-first-install").read_text(), "kept\n")
        self.assertEqual(self.box.calls("python").count(f"-m venv {self.box.lib}/venv"), made)
        self.assertEqual((self.box.lib / "winsteam-games.conf").read_text(), "[10]\nNAME=mine\n")
        self.assertEqual((self.box.lib / "VERSION").read_text(), "1.2.0\n")

    def test_a_python_an_image_left_in_an_installer_copy_stays_and_is_not_copied(self):
        self.install()
        (self.box.lib / "python/bin").mkdir(parents=True)
        (self.box.lib / "python/bin/python3").write_text("kept\n")
        self.release("v1.2.0", small_release(BREAKING_INSTALLER))

        self.assertEqual(self.update().returncode, 1)

        self.assertEqual((self.box.lib / "python/bin/python3").read_text(), "kept\n")
        self.assertFalse((self.backup() / "lib/python").exists())

    def test_a_module_the_older_copy_listed_and_the_release_lacks_is_gone(self):
        self.install()
        with open(self.box.lib / "packaging/manifest", "a") as listed:
            listed.write("module patches/20-dropped.sh\n")
        (self.box.lib / "patches/20-dropped.sh").write_text("#!/bin/sh\n")
        self.release("v1.2.0", full_release("1.2.0"))

        self.assertEqual(self.update().returncode, 0)

        self.assertFalse((self.box.lib / "patches/20-dropped.sh").exists())
        self.assertTrue((self.backup() / "lib/patches/20-dropped.sh").is_file())

    def test_the_releases_installer_is_run_with_the_prefix_of_the_copy(self):
        self.install()
        self.release("v1.2.0", small_release(BREAKING_INSTALLER.replace("rm -", ": rm -")))

        self.update(INSTALLER_ENDS="0")

        self.assertEqual(self.recorded(), f"--prefix\n{self.box.prefix}\n")

    def test_an_archive_without_a_folder_of_its_own_is_taken_too(self):
        self.install()
        self.release("v1.2.0", small_release("#!/bin/sh\nexit 0\n", top=""))

        result = self.update()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("updated to v1.2.0\n", result.stdout)

    def test_the_updater_survives_being_replaced_while_it_runs(self):
        # Written in place, the script would change under the shell reading it and run "exit 99".
        self.install()
        self.release("v1.2.0", full_release("1.2.0", "#!/bin/sh\n" + "exit 99\n" * 8000))

        result = self.update()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("updated to v1.2.0\nprevious version kept at ", result.stdout)
        self.assertTrue((self.box.lib / "winsteam-selfupdate.sh").read_text()
                        .startswith("#!/bin/sh\nexit 99\n"))

    def test_install_does_not_go_back_to_an_older_release_or_repeat_the_same(self):
        self.install()
        before = self.snapshot()
        for tag in ("v0.9.0", "v1.0.0"):
            with self.subTest(tag):
                self.release(tag, full_release(tag.lstrip("v")))

                result = self.update()

                self.assertEqual((result.returncode, result.stderr), (0, ""))
                self.assertEqual(result.stdout, f"WinSteam 1.0.0 is installed and the newest "
                                 f"release is {tag}: nothing to install.\n")
                self.assertEqual(self.snapshot(), before)
                self.assertEqual(self.kept(), [])

    def test_force_installs_the_same_release_again(self):
        self.install()
        (self.box.lib / "winsteam-game.sh").write_text("edited\n")
        self.release("v1.0.0", full_release("1.0.0"))

        result = self.update(WINSTEAM_FORCE="1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("updated to v1.0.0\n", result.stdout)
        self.assertEqual((self.box.lib / "winsteam-game.sh").read_bytes(),
                         (ROOT / "winsteam-game.sh").read_bytes())
        self.assertEqual(len(self.kept()), 1)


class LinkedPrefixTests(InstalledCase):
    """A copy installed through a link in its path, updated by the path of its updater."""

    # Writes down what it was started with and installs nothing.
    QUIET_INSTALLER = "#!/bin/sh\nprintf '%s\\n' \"$@\" > \"$RECORD\"\n"

    def setUp(self):
        super().setUp()
        (self.base / "real").mkdir()
        os.symlink(self.base / "real", self.base / "link")
        self.box = manifest.InstallerBox(self.base / "link" / "t")
        self.real = self.base / "real" / "t" / "pre fix"
        self.install()

    def given(self, **extra):
        """The prefix the release's installer is started with."""
        self.release("v1.2.0", small_release(self.QUIET_INSTALLER))
        self.record.unlink(missing_ok=True)
        result = self.update(**extra)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("No such file", result.stderr)
        return self.recorded().splitlines()[1]

    def name_in_command(self, folder, line=2, after=""):
        """Write the folder into the main command the way the installer does, on the given line."""
        lines = (self.box.bin / "winsteam").read_text().splitlines()
        lines[1] = "export WINSTEAM_HOME"
        lines[line - 1] = "WINSTEAM_HOME='" + str(folder).replace("'", "'\\''") + "'" + after
        (self.box.bin / "winsteam").write_text("\n".join(lines) + "\n")

    def test_the_commands_and_entries_keep_the_spelling_and_an_uninstall_then_removes_them(self):
        self.release("v1.2.0", full_release("1.2.0"))

        result = self.update()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.box.lib / "VERSION").read_text(), "1.2.0\n")
        commands = sorted(self.box.bin.iterdir())
        self.assertEqual(len(commands), 13)
        self.assertEqual({command.read_text().splitlines()[1] for command in commands},
                         {f"WINSTEAM_HOME='{self.box.lib}'"})
        entries = sorted((self.box.data / "applications").glob("winsteam*.desktop"))
        self.assertEqual(len(entries), 2)
        for written in (*commands, *entries):
            with self.subTest(written=written.name):
                self.assertNotIn(str(self.base / "real"), written.read_text())
        self.assertIn(f'Exec="{self.box.bin}/winsteam-launcher"', entries[0].read_text())
        removed = self.box.run("--uninstall")
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertNotIn("left:", removed.stdout)
        self.assertEqual([path for path in (*commands, *entries) if path.exists()], [])

    def test_the_releases_installer_is_given_the_prefix_as_the_install_spelled_it(self):
        self.assertEqual(self.given(), str(self.box.prefix))

    def test_started_as_a_command_of_the_install_starts_it_the_spelling_is_the_same(self):
        self.assertEqual(self.given(WINSTEAM_HOME=str(self.box.lib)), str(self.box.prefix))

    def test_a_copy_installed_under_the_folders_own_name_keeps_that_one(self):
        self.name_in_command(self.real / "lib/winsteam")

        self.assertEqual(self.given(), str(self.real))

    def test_a_link_with_a_quote_in_its_name_is_read_back_whole(self):
        os.symlink(self.base / "real", self.base / "li'nk")
        through = self.base / "li'nk" / "t" / "pre fix"
        self.name_in_command(through / "lib/winsteam")

        self.assertEqual(self.given(), str(through))

    def test_a_command_that_names_no_folder_or_another_one_changes_nothing(self):
        other = self.base / "other" / "lib/winsteam"
        other.mkdir(parents=True)
        relative = os.path.relpath(self.real / "lib/winsteam")
        for name, said in (("another install", other), ("a folder that is not there", "/nowhere/lib/winsteam"),
                           ("a relative path to this one", relative),
                           ("this one, not as the installer writes it", f"{self.box.lib}/"),
                           ("no folder", "")):
            with self.subTest(name):
                self.name_in_command(said)
                self.assertEqual(self.given(), str(self.real))
        with self.subTest("this one, with a part after the quoted one"):
            self.name_in_command(self.box.prefix, after="/lib/winsteam")
            self.assertEqual(self.given(), str(self.real))
        with self.subTest("the folder on another line"):
            self.name_in_command(self.box.lib, line=3)
            self.assertEqual(self.given(), str(self.real))
        with self.subTest("no such command"):
            (self.box.bin / "winsteam").unlink()
            self.assertEqual(self.given(), str(self.real))


class DownloadTests(InstalledCase):
    """A download that is missing, damaged or not WinSteam changes nothing."""

    def setUp(self):
        super().setUp()
        self.install()
        self.before = self.snapshot()
        self.archive = small_release("#!/bin/sh\necho ran > \"$RECORD\"\nexit 0\n")
        self.digest = hashlib.sha256(self.archive).hexdigest()

    def assert_refused(self, said):
        result = self.update()
        self.assert_unchanged(self.before, result, said)
        self.assertEqual(self.kept(), [])
        self.assertFalse(self.record.exists())

    def test_a_missing_archive(self):
        self.publish("v1.2.0")

        self.assert_refused("ERROR: download failed; nothing was changed\n")
        self.assertNotIn("another way", self.update().stderr)

    def test_an_archive_that_does_not_have_its_checksum(self):
        self.release("v1.2.0", self.archive, sums=f"{'0' * 64}  winsteam-1.2.0.tar.gz\n")

        self.assert_refused("ERROR: winsteam-1.2.0.tar.gz does not have the checksum SHA256SUMS "
                            "gives for it; nothing was changed\n")

    def test_an_archive_changed_after_its_checksum_was_written(self):
        folder = self.release("v1.2.0", self.archive)
        (folder / "winsteam-1.2.0.tar.gz").write_bytes(self.archive + b"\0")

        self.assert_refused("does not have the checksum SHA256SUMS gives for it")

    def test_a_release_without_its_checksums(self):
        self.release("v1.2.0", self.archive, sums=False)

        self.assert_refused("ERROR: could not download the release's SHA256SUMS; nothing was changed\n")

    def test_checksums_that_do_not_list_the_archive(self):
        for sums in ("", f"{self.digest}  winsteam-1.2.0.tar.gz.sig\n{self.digest}  other.tar.gz\n",
                     f"{self.digest}  x/winsteam-1.2.0.tar.gz\n"):
            with self.subTest(sums):
                self.release("v1.2.0", self.archive, sums=sums)

                self.assert_refused("ERROR: the release's SHA256SUMS does not list "
                                    "winsteam-1.2.0.tar.gz; nothing was changed\n")

    def test_the_line_of_the_archive_decides_and_no_other(self):
        self.release("v1.2.0", self.archive,
                     sums=f"{self.digest}  other.tar.gz\n{'1' * 64}  winsteam-1.2.0.tar.gz\n")

        self.assert_refused("does not have the checksum SHA256SUMS gives for it")

    def test_a_checksum_in_capitals_or_marked_binary_is_the_same_checksum(self):
        for sums in (f"{self.digest.upper()}  winsteam-1.2.0.tar.gz\n",
                     f"{'2' * 64}  other\n{self.digest} *winsteam-1.2.0.tar.gz\n"):
            with self.subTest(sums):
                self.record.unlink(missing_ok=True)
                self.release("v1.2.0", self.archive, sums=sums)

                result = self.update()

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.recorded(), "ran\n")

    def test_an_archive_cut_short(self):
        self.release("v1.2.0", self.archive[:40])

        self.assert_refused("ERROR: could not unpack the release; nothing was changed\n")

    def test_an_archive_that_is_not_winsteam(self):
        for missing in ("winsteam_launcher.py", "install.sh", "packaging/stage.sh",
                        "packaging/manifest"):
            for top in ("winsteam-release", ""):
                with self.subTest(missing=missing, top=top):
                    self.release("v1.2.0", small_release("#!/bin/sh\necho ran > \"$RECORD\"\n",
                                                         leave_out=(missing,), top=top))

                    self.assert_refused("ERROR: release does not look like WinSteam; "
                                        "nothing was changed\n")

    def test_without_a_program_to_check_it_nothing_is_downloaded(self):
        self.release("v1.2.0", self.archive)
        every = self.outside / "all-but"
        every.mkdir()
        for folder in reversed(os.environ["PATH"].split(os.pathsep)):
            for program in (Path(folder).iterdir() if Path(folder).is_dir() else ()):
                if program.name != "sha256sum" and not (every / program.name).is_symlink():
                    os.symlink(program, every / program.name)

        result = self.update(PATH=f"{self.box.path}{os.pathsep}{every}")

        self.assert_unchanged(self.before, result,
                              "ERROR: sha256sum is required to verify the download\n")
        self.assertNotIn("downloading", result.stdout)

    def test_a_listed_icon_that_is_not_there_does_not_stop_the_update(self):
        (self.box.data / "icons/hicolor/16x16/apps/winsteam.png").unlink()
        self.release("v1.2.0", self.archive)

        result = self.update()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.recorded(), "ran\n")

    def test_no_copy_is_left_when_the_copy_of_the_current_files_fails(self):
        self.release("v1.2.0", self.archive)
        front = self.shim("cp", "#!/bin/sh\necho 'cp: no space left' >&2\nexit 1\n")

        result = self.update(front=front)

        self.assert_unchanged(self.before, result, "ERROR: could not keep a copy of the current "
                              f"files in {self.state}; nothing was changed\n")
        self.assertIn("no space left", result.stderr)
        self.assertEqual(self.kept(), [])
        self.assertFalse(self.record.exists())

    def test_a_copy_that_lost_its_own_list_is_not_replaced(self):
        # Without the list nobody knows which commands and entries to keep for the way back.
        (self.box.lib / "packaging/manifest").unlink()
        before = self.snapshot()
        self.release("v1.2.0", self.archive)

        result = self.update()

        self.assert_unchanged(before, result, "ERROR: could not keep a copy of the current files")
        self.assertEqual(self.kept(), [])
        self.assertFalse(self.record.exists())

    def test_no_copy_is_left_when_the_commands_and_entries_cannot_be_kept(self):
        self.release("v1.2.0", self.archive)
        real = shutil.which("tar")
        front = self.shim("tar", f'#!/bin/sh\n[ "$1" = -cf ] && exit 1\nexec {real} "$@"\n')

        result = self.update(front=front)

        self.assert_unchanged(self.before, result, "ERROR: could not keep a copy of the current files")
        self.assertEqual(self.kept(), [])
        self.assertFalse(self.record.exists())


class RollbackTests(InstalledCase):
    """An installer that fails, or an update that is interrupted, leaves the copy as it was."""

    def setUp(self):
        super().setUp()
        self.box.set(system_imports=False)
        self.install()
        (self.box.lib / "winsteam-games.conf").write_text("[10]\nNAME=mine\n")
        # A command only the installed copy's own list names, which the release no longer has.
        with open(self.box.lib / "packaging/manifest", "a") as listed:
            listed.write("module old-tool.sh\ncommand old-tool old-tool.sh\n")
        (self.box.lib / "old-tool.sh").write_text("old\n")
        shutil.copy(self.box.bin / "winsteam-stop", self.box.bin / "old-tool")
        self.before = self.snapshot()
        self.release("v1.2.0", small_release(BREAKING_INSTALLER))

    def test_a_failed_installer_gets_the_files_as_they_were_put_back(self):
        result = self.update()

        backup = self.backup()
        self.assert_unchanged(self.before, result, (
            "the stand-in installer says why\n"
            "ERROR: the installer of v1.2.0 failed; the files as they were are back in place "
            f"(a copy stays in {backup})\n"))
        self.assertEqual(self.recorded(), f"--prefix\n{self.box.prefix}\n")
        self.assertEqual((backup / "lib/VERSION").read_text(), "1.0.0\n")
        self.assertEqual(self.update("check").returncode, 10)

    def test_an_update_that_is_interrupted_gets_them_put_back_too(self):
        # The updater is sent TERM while the installer runs and the installer then ends well.
        result = self.update(SIGNAL_THE_UPDATER="1", INSTALLER_ENDS="0")

        backup = self.backup()
        self.assert_unchanged(self.before, result, (
            "ERROR: the update was interrupted; the files as they were are back in place "
            f"(a copy stays in {backup})\n"))

    def test_when_putting_back_fails_too_it_says_where_the_copy_is_and_how_to_use_it(self):
        flag = self.outside / "flag"
        real = shutil.which("cp")
        front = self.shim("cp", f'#!/bin/sh\n[ -e \'{flag}\' ] && exit 1\nexec {real} "$@"\n')

        result = self.update(front=front, FLAG=str(flag))

        backup = self.backup()
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"ERROR: the installer of v1.2.0 failed, and putting the files back failed too: "
                      f"{self.box.lib} may be incomplete. The files as they were are in {backup}; "
                      "put them back with:\n"
                      f'  cp -a "{backup}/lib"/. "{self.box.lib}"/ && tar -xf "{backup}/outside.tar" -C /\n',
                      result.stderr)
        self.assertEqual((backup / "lib/VERSION").read_text(), "1.0.0\n")

    def test_the_way_back_it_names_works(self):
        flag = self.outside / "flag"
        real = shutil.which("cp")
        front = self.shim("cp", f'#!/bin/sh\n[ -e \'{flag}\' ] && exit 1\nexec {real} "$@"\n')
        result = self.update(front=front, FLAG=str(flag))
        self.assertIn("put them back with:\n", result.stderr)
        command = result.stderr.split("put them back with:\n", 1)[1].strip()

        subprocess.run(["sh", "-c", command], check=True)

        after = self.snapshot()
        self.assertEqual({name: value for name, value in after.items() if name in self.before},
                         self.before)

# Asked to unpack itself, lays its folders out in the current folder, as an image does.
IMAGE = """#!/bin/sh
printf '%s\\n' "$PWD" "$@" > {record}
[ "$*" = --appimage-extract ] || exit 64
[ ! -e {contents}/does-not-unpack ] || exit 1
echo "squashfs-root/release"
cp -R {contents} squashfs-root
"""

# Says what it was started with and changes nothing.
RECORDING_INSTALLER = """#!/bin/sh
printf '%s\\n' "$@" > "$RECORD"
exit "${INSTALLER_ENDS:-0}"
"""


class ImageCase(InstalledCase):
    """A copy an image made, at version 1.0.0, and a stand-in for the image of a release."""

    NAME = "WinSteam-1.2.0-x86_64.AppImage"

    def setUp(self):
        super().setUp()
        self.install()
        (self.box.lib / manifest.KIND_FILE).write_text("appimage\n")
        self.python = self.box.lib / "python"
        (self.python / "bin").mkdir(parents=True)
        (self.python / "bin/python3").write_text("#!/bin/sh\n# the Python the copy came with\n")
        (self.python / "bin/python3").chmod(0o755)
        self.contents = self.outside / "contents"
        self.asked = self.outside / "image-arguments"
        self.unpacked = self.cache / "selfupdate/squashfs-root"

    def image(self, installer=RECORDING_INSTALLER, leave_out=(), python_mode=0o755):
        """The bytes of a file that unpacks to release/ with that installer and python/."""
        files = {"release/winsteam_launcher.py": "# a release\n", "release/install.sh": installer,
                 "release/packaging/stage.sh": (ROOT / "packaging/stage.sh").read_text(),
                 "release/packaging/manifest": (ROOT / "packaging/manifest").read_text(),
                 "python/bin/python3": "#!/bin/sh\n# the Python of the image\n"}
        for name, text in files.items():
            if name not in leave_out:
                (self.contents / name).parent.mkdir(parents=True, exist_ok=True)
                (self.contents / name).write_text(text)
        if "python/bin/python3" not in leave_out:
            (self.contents / "python/bin/python3").chmod(python_mode)
        return IMAGE.format(record=manifest.quoted(self.asked),
                            contents=manifest.quoted(self.contents)).encode()

    def whole_image(self, version, pins):
        """The bytes of a file that unpacks to a whole release of a version and a Python with those pins."""
        names = [words[1] for words in manifest.entries() if words[0] in ("module", "data")]
        for name in [*names, "install.sh", "packaging/stage.sh"]:
            (self.contents / "release" / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, self.contents / "release" / name)
        (self.contents / "release/VERSION").write_text(f"{version}\n")
        manifest.own_python(self.contents / "python", pins=pins)
        return IMAGE.format(record=manifest.quoted(self.asked),
                            contents=manifest.quoted(self.contents)).encode()

    def offer(self, image=None, name=NAME, **keywords):
        files = {name: self.image() if image is None else image}
        return self.publish("v1.2.0", files=files, **keywords)

    def assert_refused(self, before, said):
        result = self.update()
        self.assert_unchanged(before, result, said)
        self.assertEqual(self.kept(), [])
        self.assertFalse(self.record.exists())


class ImageInstallTests(ImageCase):
    """`install` on a copy an image made: the release's image is unpacked and its installer run."""

    def test_the_image_is_downloaded_checked_unpacked_and_its_installer_run_with_its_python(self):
        folder = self.offer()

        result = self.update()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, (
            f"downloading file://{folder}/{self.NAME}\n"
            f"updated to v1.2.0\nprevious version kept at {self.backup()}\n"))
        self.assertEqual(self.recorded(),
                         f"--prefix\n{self.box.prefix}\n--python\n{self.unpacked}/python\n")
        self.assertEqual(self.asked.read_text(), f"{self.cache}/selfupdate\n--appimage-extract\n")
        self.assertFalse((self.cache / "selfupdate").exists())

    def test_a_whole_release_in_an_image_replaces_the_copy_and_brings_its_python(self):
        given = manifest.own_python(self.outside / "first image/python", pins="the first builds\n")
        made = self.box.run("--python", str(given))
        self.assertEqual(made.returncode, 0, made.stderr)
        (self.box.lib / "VERSION").write_text("1.0.0\n")
        (self.python / "left-from-before").write_text("old\n")
        self.offer(self.whole_image("1.2.0", pins="the second builds\n"))

        result = self.update()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("updated to v1.2.0\n", result.stdout)
        self.assertEqual((self.box.lib / "VERSION").read_text(), "1.2.0\n")
        self.assertEqual((self.box.lib / manifest.KIND_FILE).read_text(), "appimage\n")
        self.assertEqual((self.python / "pins").read_text(), "the second builds\n")
        own = "/" + str(self.python.relative_to(self.box.base))
        self.assertEqual(self.box.files(), dict(
            self.box.expected(), **{own + "/bin/python3": 0o755},
            **dict.fromkeys((own + name for name in ("/calls", "/imports", "/pins")), 0o644)))
        self.assertFalse((self.backup() / "lib/python").exists())
        self.assertFalse((self.cache / "selfupdate").exists())
        self.assertEqual(self.update("check").returncode, 0)

    def test_the_archive_of_the_release_is_not_what_an_image_copy_gets(self):
        archive = small_release("#!/bin/sh\necho archive > \"$RECORD\"\n")
        self.offer()
        self.publish("v1.2.0", files={"winsteam-1.2.0.tar.gz": archive, self.NAME: self.image()})

        self.assertEqual(self.update().returncode, 0)

        self.assertTrue(self.recorded().startswith("--prefix\n"), self.recorded())

    def test_the_image_is_the_file_with_that_ending_whatever_it_is_called(self):
        folder = self.offer(name="winsteam_9-any.AppImage",
                            names=["notes.txt", "winsteam_9-any.AppImage", self.NAME])

        result = self.update()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"downloading file://{folder}/winsteam_9-any.AppImage\n", result.stdout)

    def test_the_copy_is_kept_without_the_python_it_came_with(self):
        (self.box.lib / "winsteam-games.conf").write_text("[10]\nNAME=mine\n")
        self.offer()

        self.assertEqual(self.update().returncode, 0)

        backup = self.backup()
        self.assertEqual((backup / "lib/VERSION").read_text(), "1.0.0\n")
        self.assertEqual((backup / "lib/winsteam-games.conf").read_text(), "[10]\nNAME=mine\n")
        self.assertEqual((backup / "lib" / manifest.KIND_FILE).read_text(), "appimage\n")
        self.assertFalse((backup / "lib/python").exists())
        self.assertIn("the Python the copy came with", (self.python / "bin/python3").read_text())

    def test_a_release_that_lists_no_image_is_refused(self):
        before = self.snapshot()
        self.offer(names=["winsteam-1.2.0.tar.gz", "SHA256SUMS", "WinSteam-1.2.0-x86_64.AppImage.zsync"])

        self.assert_refused(before, "ERROR: the release v1.2.0 lists no .AppImage file; "
                                    "nothing was changed\n")
        self.assertFalse(self.asked.exists())

    def test_an_image_that_is_not_there_or_does_not_have_its_checksum_is_never_run(self):
        before = self.snapshot()
        folder = self.publish("v1.2.0")
        self.assert_refused(before, "The image can be downloaded another way and run, which updates this copy: "
                                    f"file://{folder}/{self.NAME}\nERROR: download failed; nothing was changed\n")
        self.offer(sums=f"{'0' * 64}  {self.NAME}\n")
        self.assert_refused(before, f"ERROR: {self.NAME} does not have the checksum SHA256SUMS "
                                    "gives for it; nothing was changed\n")
        self.offer(sums="")
        self.assert_refused(before, f"ERROR: the release's SHA256SUMS does not list {self.NAME}; "
                                    "nothing was changed\n")
        self.assertFalse(self.asked.exists())

    def test_an_image_that_does_not_unpack_changes_nothing(self):
        before = self.snapshot()
        self.offer()
        (self.contents / "does-not-unpack").touch()

        self.assert_refused(before, "ERROR: could not unpack the release; nothing was changed\n")
        self.assertEqual(self.asked.read_text(), f"{self.cache}/selfupdate\n--appimage-extract\n")

    def test_an_image_without_a_python_that_runs_or_without_a_release_is_not_winsteam(self):
        before = self.snapshot()
        for keywords in ({"leave_out": ("python/bin/python3",)}, {"python_mode": 0o644},
                         {"leave_out": ("release/install.sh",)},
                         {"leave_out": ("release/winsteam_launcher.py",)},
                         {"leave_out": ("release/packaging/manifest",)}):
            with self.subTest(keywords):
                shutil.rmtree(self.contents, ignore_errors=True)
                self.offer(self.image(**keywords))

                self.assert_refused(before, "ERROR: release does not look like WinSteam; "
                                            "nothing was changed\n")

    def test_a_failed_installer_gets_the_files_put_back_around_the_python(self):
        before = self.snapshot()
        self.offer(self.image(BREAKING_INSTALLER))

        result = self.update()

        self.assert_unchanged(before, result, (
            "ERROR: the installer of v1.2.0 failed; the files as they were are back in place "
            f"(a copy stays in {self.backup()})\n"))
        self.assertEqual(self.recorded(),
                         f"--prefix\n{self.box.prefix}\n--python\n{self.unpacked}/python\n")

    def test_a_python_the_failed_installer_had_put_in_stays(self):
        before = self.snapshot()
        swapping = ('#!/bin/sh\nlib="$2/lib/winsteam"\nrm -rf "$lib/python"\n'
                    'cp -R "$4" "$lib/python"\nrm -f "$lib/VERSION"\nexit 1\n')
        self.offer(self.image(swapping))

        self.assertEqual(self.update().returncode, 1)

        after = self.snapshot()
        name = "/" + str((self.python / "bin/python3").relative_to(self.box.base))
        self.assertIn("the Python of the image", (self.python / "bin/python3").read_text())
        self.assertEqual({key: value for key, value in after.items() if key != name},
                         {key: value for key, value in before.items() if key != name})

    def test_an_installer_stopped_between_moving_the_old_python_and_the_new_gets_the_old_back(self):
        before = self.snapshot()
        stopped = ('#!/bin/sh\nlib="$2/lib/winsteam"\ncp -R "$4" "$lib/python.new"\n'
                   'mv "$lib/python" "$lib/python.old"\nexit 1\n')
        self.offer(self.image(stopped))

        result = self.update()

        self.assert_unchanged(before, result, "the files as they were are back in place")
        self.assertFalse((self.box.lib / "python.new").exists())
        self.assertFalse((self.box.lib / "python.old").exists())

    def test_a_new_python_already_in_place_is_not_replaced_by_the_old_one_beside_it(self):
        swapped = ('#!/bin/sh\nlib="$2/lib/winsteam"\nmv "$lib/python" "$lib/python.old"\n'
                   'cp -R "$4" "$lib/python"\nexit 1\n')
        self.offer(self.image(swapped))

        self.assertEqual(self.update().returncode, 1)

        self.assertIn("the Python of the image", (self.python / "bin/python3").read_text())
        self.assertEqual([path.name for path in self.python.iterdir()], ["bin"])
        self.assertFalse((self.box.lib / "python.old").exists())


class InstallKindTests(FeedTestCase):
    """winsteam-env.sh reads the word a route left in the folder."""

    def kind_read(self, strict="", **extra):
        probe = self.base / "probe.sh"
        probe.write_text(f'{strict}. "$WINSTEAM_HOME/winsteam-env.sh"\n'
                         'printf \'[%s]\' "$WINSTEAM_INSTALL_KIND"\n'
                         'sh -c \'printf "[%s]" "${WINSTEAM_INSTALL_KIND-not exported}"\'\n')
        result = subprocess.run(["sh", str(probe)], capture_output=True, text=True, timeout=60,
                                env=self.environment(**extra))
        self.assertEqual(result.stderr, "")
        return result.stdout

    def test_each_of_the_five_words_is_read_and_kept_out_of_the_environment(self):
        for word in manifest.KINDS:
            with self.subTest(word):
                self.kind(word + "\n")

                self.assertEqual(self.kind_read(), f"[{word}][not exported]")

    def test_no_file_or_another_word_reads_as_nothing(self):
        self.assertEqual(self.kind_read(), "[][not exported]")
        for text in ("", "\n", "snap\n", "pacman extra\n", "Pacman\n", "\npacman\n"):
            with self.subTest(text):
                self.kind(text)

                self.assertEqual(self.kind_read(), "[][not exported]")

    def test_a_value_from_the_environment_is_not_believed(self):
        self.assertTrue(self.kind_read(WINSTEAM_INSTALL_KIND="pacman").startswith("[]"))

    def test_a_word_without_its_newline_is_read_by_a_script_that_stops_on_errors(self):
        (self.base / "steam/compatibilitytools.d").mkdir(parents=True)
        self.kind("rpm")

        self.assertEqual(self.kind_read(strict="set -e\n"), "[rpm][not exported]")

    def test_every_route_writes_a_word_the_environment_file_knows(self):
        for script in ("winsteam-env.sh", "packaging/stage.sh"):
            with self.subTest(script):
                self.assertIn("installer|appimage|pacman|rpm|deb) ", (ROOT / script).read_text())
        self.assertEqual(manifest.KINDS, ("installer", "appimage", "pacman", "rpm", "deb"))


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

    def test_the_release_marker_is_pinned(self):
        """Installed updaters recognise a release by winsteam_launcher.py at the archive's top."""
        self.assertTrue((ROOT / "winsteam_launcher.py").is_file())
        self.assertIn('[ -f "$_d/winsteam_launcher.py" ]', UPDATER.read_text())
        self.assertIn("winsteam_launcher.py", installed_modules())


if __name__ == "__main__":
    unittest.main()
