"""install.sh in a temporary home: what it installs, which Python it picks, what it removes."""

import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from tests import _manifest as manifest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "install.sh"
PINS = "PyQt6==6.12.1 PyQt6-Qt6==6.12.1 PyQt6-sip==13.13.1 pefile==2024.8.26"
IMPORTS = "-c import PyQt6.QtWidgets, PyQt6.QtSvg, pefile"
VERSION = '-c import sys; print("%d.%d" % sys.version_info[:2])'


def source():
    return SCRIPT.read_text() if SCRIPT.is_file() else ""


class InstallerCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.box = manifest.InstallerBox(Path(directory.name) / "t")

    def installed(self, *arguments, **environment):
        result = self.box.run(*arguments, **environment)
        self.assertEqual((result.returncode, result.stderr), (0, ""), result.stdout)
        return result

    def refused(self, message, *arguments, code=1, **environment):
        result = self.box.run(*arguments, **environment)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertIn(message, result.stderr)
        return result

    def text(self, path):
        self.assertTrue(Path(path).is_file(), f"{path} was not written")
        return Path(path).read_text()


class InstallTests(InstallerCase):
    def test_it_puts_the_manifests_set_under_the_prefix_and_the_data_home(self):
        self.installed()

        self.assertGreaterEqual(len(self.box.expected()), 140)
        self.assertEqual(self.box.files(), self.box.expected())

    def test_without_a_prefix_it_is_the_local_folder_of_the_home_and_never_its_share(self):
        self.installed(prefix=False, XDG_DATA_HOME=None)
        local = self.box.home / ".local"

        self.assertEqual(self.box.files(), self.box.expected(
            lib=local / "lib/winsteam", bin=local / "bin", data=local / "share"))
        self.assertFalse((local / "share/winsteam").exists())

    def test_a_data_home_that_is_no_absolute_path_is_ignored(self):
        self.installed(XDG_DATA_HOME="relative/data", cwd=self.box.base)

        self.assertEqual(self.box.files(),
                         self.box.expected(data=self.box.home / ".local/share"))

    def test_the_prefix_can_be_one_word_and_a_relative_one_is_under_the_current_folder(self):
        self.installed("--prefix=" + str(self.box.prefix), prefix=False)
        self.installed("--prefix", "rel/", prefix=False, cwd=self.box.home)

        self.assertTrue((self.box.lib / "VERSION").is_file())
        self.assertTrue((self.box.home / "rel/lib/winsteam/VERSION").is_file())
        self.assertIn(f"WINSTEAM_HOME='{self.box.home}/rel/lib/winsteam'\n",
                      self.text(self.box.home / "rel/bin/winsteam"))

    def test_the_commands_name_the_installed_folder(self):
        self.installed()

        self.assertEqual(self.text(self.box.bin / "winsteam-setup").splitlines()[:3], [
            "#!/bin/sh", f"WINSTEAM_HOME='{self.box.lib}'", "export WINSTEAM_HOME"])

    def test_the_menu_entries_run_the_commands_by_their_quoted_paths(self):
        self.installed()
        apps = self.box.data / "applications"

        self.assertIn(f'\nExec="{self.box.bin}/winsteam-launcher"\n',
                      self.text(apps / "winsteam-launcher.desktop"))
        self.assertIn(f'\nExec="{self.box.bin}/winsteam-url-handler" %u\n',
                      self.text(apps / "winsteam-url-handler.desktop"))

    def test_the_menu_is_refreshed_once_the_entries_are_there(self):
        self.installed(XDG_DATA_HOME=str(self.box.data) + "/")

        self.assertEqual(self.box.calls("menu"), [str(self.box.data / "applications")])

    def test_a_private_umask_does_not_reach_the_install(self):
        self.box.set(system_imports=False)

        self.installed(umask=0o077)

        self.assertEqual(self.box.lib.stat().st_mode & 0o777, 0o755)
        self.assertEqual((self.box.lib / "venv").stat().st_mode & 0o777, 0o755)

    def test_a_missing_home_is_said(self):
        self.refused("install.sh: HOME is not set\n", HOME=None)
        self.refused("install.sh: HOME is not set\n", HOME="")
        self.assertEqual(self.box.files(), {})

    def test_it_says_where_things_are_and_how_to_remove_them(self):
        result = self.installed()
        version = (ROOT / "VERSION").read_text().strip()

        self.assertEqual(result.stdout.splitlines(), [
            f"WinSteam {version} is installed in {self.box.lib}",
            f"  commands: {self.box.bin}",
            "  Python:   the system's python3 (3.12)",
            f"Open WinSteam from the application menu, or run: {self.box.bin}/winsteam",
            f"{self.box.bin} is not on your PATH; the menu entry works without it.",
            f"To remove it: sh {ROOT}/install.sh --uninstall --prefix {self.box.prefix}"])

    def test_a_command_folder_on_the_path_and_the_usual_prefix_shorten_what_it_says(self):
        local = self.box.home / ".local"
        result = self.installed(prefix=False, PATH=f"{self.box.path}:{local}/bin")

        self.assertEqual(result.stdout.splitlines()[4:],
                         [f"To remove it: sh {ROOT}/install.sh --uninstall"])

    def test_root_is_refused_before_anything_is_written(self):
        self.box.tool("id", "#!/bin/sh\necho 0\n")

        self.refused("install.sh: run this as the user who will play, not as root")
        self.assertEqual(self.box.files(), {})
        self.assertEqual(self.box.calls("python"), [])

    def test_a_script_away_from_its_release_says_what_is_missing(self):
        alone = self.box.base / "alone"
        alone.mkdir()
        if SCRIPT.is_file():
            shutil.copy(SCRIPT, alone / "install.sh")
        box = manifest.InstallerBox(self.box.base / "second", script=alone / "install.sh")

        result = box.run()

        self.assertEqual(result.returncode, 1)
        self.assertIn("install.sh: packaging/stage.sh and packaging/manifest are not beside "
                      "this script; run it from an unpacked release\n", result.stderr)
        self.assertEqual(box.files(), {})

    def test_help_is_printed_and_a_wrong_call_is_usage(self):
        helped = self.box.run("--help", prefix=False)
        wrong = self.box.run("--force", prefix=False)
        short = self.box.run("--prefix", prefix=False)

        self.assertEqual((helped.returncode, helped.stderr), (0, ""))
        self.assertIn("usage: sh install.sh [--prefix DIR] [--uninstall]\n", helped.stdout)
        for result in (wrong, short):
            self.assertEqual((result.returncode, result.stdout), (2, ""))
            self.assertIn("usage: sh install.sh [--prefix DIR] [--uninstall]\n", result.stderr)
        self.assertEqual(self.box.files(), {})

    def test_it_is_posix_shell_with_nothing_of_one_shell(self):
        text = source()

        self.assertTrue(text.startswith("#!/bin/sh\n"))
        for bashism in ("[[", "local ", "function ", "<<<", "$'", "&>", "pipefail"):
            with self.subTest(bashism):
                self.assertNotIn(bashism, text)


class PythonTests(InstallerCase):
    def test_a_system_python_with_the_modules_is_used_as_it_is(self):
        self.installed()

        self.assertEqual(self.box.calls("python"), [VERSION, IMPORTS])
        self.assertFalse((self.box.lib / "venv").exists())

    def test_a_python_older_than_the_oldest_supported_is_refused_in_one_line(self):
        for version in ("3.9", "2.7", "3.0"):
            with self.subTest(version):
                self.box.set(version=version)
                result = self.refused("")
                self.assertEqual(result.stderr, "install.sh: WinSteam needs Python 3.10 or newer; "
                                 f"python3 here is Python {version}\n")
                self.assertEqual(self.box.files(), {})

    def test_the_oldest_supported_and_anything_newer_is_taken(self):
        for version in ("3.10", "3.14", "4.0"):
            with self.subTest(version):
                self.box.set(version=version)
                self.assertIn(f"the system's python3 ({version})", self.installed().stdout)

    def test_no_python_at_all_and_one_that_does_not_answer_are_said(self):
        self.box.set(version="what")
        self.refused("install.sh: python3 does not run; WinSteam needs Python 3.10 or newer\n")
        (self.box.base / "tools/python3").unlink()
        self.refused("install.sh: python3 was not found; WinSteam needs Python 3.10 or newer\n")
        self.assertEqual(self.box.files(), {})

    def test_missing_modules_are_downloaded_into_an_environment_at_pinned_versions(self):
        self.box.set(system_imports=False)

        result = self.installed()

        self.assertEqual(self.box.calls("python"),
                         [VERSION, IMPORTS, f"-m venv {self.box.lib}/venv"])
        self.assertEqual(self.box.calls("venv"), [
            f"-m pip install --disable-pip-version-check --no-input {PINS}", IMPORTS])
        self.assertEqual(self.box.files(), dict(
            self.box.expected(), **{"/pre fix/lib/winsteam/venv/bin/python3": 0o755,
            "/pre fix/lib/winsteam/venv/pyvenv.cfg": 0o644}))
        self.assertIn("The system's python3 lacks one of: PyQt6.QtWidgets, PyQt6.QtSvg, pefile.\n"
                      f"Making a Python environment in {self.box.lib}/venv ...\n", result.stdout)
        self.assertIn(f"  Python:   a Python environment of its own in {self.box.lib}/venv\n",
                      result.stdout)

    def test_every_pin_is_an_exact_version(self):
        pins = re.search(r'^PINS="(.*)"$', source(), re.M)

        self.assertIsNotNone(pins)
        self.assertEqual(pins.group(1), PINS)
        for pin in pins.group(1).split():
            with self.subTest(pin):
                self.assertRegex(pin, r"^[A-Za-z0-9-]+==[0-9][0-9.]*$")

    def test_a_failing_venv_step_names_the_package_and_leaves_nothing(self):
        self.box.set(system_imports=False, venv_fails=True)

        result = self.refused(
            "install.sh: python3 -m venv failed. Install your distribution's venv package "
            "(python3-venv on Debian and Ubuntu) or the modules themselves (python3-pyqt6 with "
            "its QtSvg part, and python3-pefile), then run this again.\n")

        self.assertIn("ensurepip is not available\n", result.stderr)
        self.assertEqual(self.box.files(), {})
        self.assertFalse(self.box.lib.exists())

    def test_a_failing_download_says_so_and_leaves_no_half_environment(self):
        self.box.set(system_imports=False, pip_fails=True)

        self.refused(f"install.sh: could not install {PINS} into {self.box.lib}/venv; downloading "
                     "them needs a network connection to the Python package index.\n")

        self.assertEqual(self.box.files(), {})
        self.assertFalse(self.box.lib.exists())

    def test_an_environment_that_still_lacks_a_module_is_not_kept(self):
        self.box.set(system_imports=False, pip_installs_nothing=True)

        self.refused(f"install.sh: could not install {PINS}")

        self.assertEqual(self.box.calls("venv")[-1], IMPORTS)
        self.assertEqual(self.box.files(), {})

    def test_a_failed_environment_leaves_an_older_install_as_it_was(self):
        self.installed()
        before = self.box.files()
        self.box.set(system_imports=False, pip_fails=True)

        self.refused("install.sh: could not install")

        self.assertEqual(self.box.files(), before)

    def test_an_environment_that_works_is_kept_whatever_the_system_has(self):
        self.box.set(system_imports=False)
        self.installed()
        made = len(self.box.calls("python"))
        self.box.set(system_imports=True)

        result = self.installed()

        self.assertEqual(self.box.calls("python")[made:], [VERSION])
        self.assertEqual(len(self.box.calls("venv")), 3)
        self.assertTrue((self.box.lib / "venv/bin/python3").is_file())
        self.assertIn(f"  Python:   the Python environment kept in {self.box.lib}/venv\n",
                      result.stdout)

    def test_an_environment_that_stopped_working_goes_when_the_system_has_the_modules(self):
        self.box.set(system_imports=False)
        self.installed()
        self.box.set(system_imports=True, venv_imports=False)

        result = self.installed()

        self.assertFalse((self.box.lib / "venv").exists())
        self.assertIn(f"Removing a Python environment that no longer works: {self.box.lib}/venv\n",
                      result.stdout)
        self.assertEqual(self.box.files(), self.box.expected())

    def test_an_environment_that_stopped_working_is_made_again_when_the_system_lacks_them(self):
        self.box.set(system_imports=False)
        self.installed()
        (self.box.lib / "venv/stale").write_text("from the old one\n")
        self.box.set(venv_imports=False)

        self.installed()

        self.assertFalse((self.box.lib / "venv/stale").exists())
        self.assertEqual(self.box.calls("python").count(f"-m venv {self.box.lib}/venv"), 2)
        self.assertTrue((self.box.lib / "venv/bin/python3").is_file())


class KindTests(InstallerCase):
    """The word in the install's folder that tells the updater how this copy came."""

    def test_an_install_says_it_came_by_the_installer(self):
        self.installed()

        self.assertEqual(self.text(self.box.lib / manifest.KIND_FILE), "installer\n")

    def test_a_second_run_writes_the_word_again_over_another_routes(self):
        self.installed()
        (self.box.lib / manifest.KIND_FILE).write_text("appimage\n")

        self.installed()

        self.assertEqual(self.text(self.box.lib / manifest.KIND_FILE), "installer\n")
        self.assertEqual(self.box.files(), self.box.expected())

    def test_uninstall_takes_the_word_away_whatever_it_says(self):
        for word in ("installer\n", "appimage\n", "something else\n"):
            with self.subTest(word):
                self.installed()
                (self.box.lib / manifest.KIND_FILE).write_text(word)

                self.installed("--uninstall")

                self.assertEqual(self.box.files(), {})
                self.assertFalse(self.box.lib.exists())

    def test_uninstall_of_a_folder_with_no_list_of_its_own_takes_the_word_away_too(self):
        self.installed()
        (self.box.lib / "packaging/manifest").unlink()

        self.installed("--uninstall")

        self.assertEqual(self.box.files(), {})


class UpgradeTests(InstallerCase):
    def older_install(self):
        """An install whose manifest lists a module and a command the new one no longer has."""
        self.box.set(system_imports=False)
        self.installed()
        with open(self.box.lib / "packaging/manifest", "a") as listed:
            listed.write("module old-tool.sh\ncommand old-tool old-tool.sh\nlater kind\n")
        (self.box.lib / "old-tool.sh").write_text("old\n")
        shutil.copy(self.box.bin / "winsteam-stop", self.box.bin / "old-tool")
        cache = self.box.lib / "winsteam/ui/__pycache__"
        cache.mkdir()
        (cache / "wizard.cpython-312.pyc").write_bytes(b"compiled")
        (self.box.lib / "venv/lib/__pycache__").mkdir(parents=True)
        (self.box.lib / "venv/lib/__pycache__/site.pyc").write_bytes(b"compiled")
        (self.box.lib / "winsteam-games.conf").write_text("[10]\nNAME=kept\n")

    def test_what_the_older_manifest_listed_and_the_new_one_lacks_is_removed(self):
        self.older_install()

        self.installed()

        self.assertFalse((self.box.lib / "old-tool.sh").exists())
        self.assertFalse((self.box.bin / "old-tool").exists())
        self.assertFalse((self.box.lib / "winsteam/ui/__pycache__").exists())

    def test_the_environment_and_a_file_of_the_users_stay(self):
        self.older_install()

        self.installed()

        self.assertEqual(self.box.files(), dict(self.box.expected(), **{
            "/pre fix/lib/winsteam/venv/bin/python3": 0o755,
            "/pre fix/lib/winsteam/venv/pyvenv.cfg": 0o644,
            "/pre fix/lib/winsteam/venv/lib/__pycache__/site.pyc": 0o644,
            "/pre fix/lib/winsteam/winsteam-games.conf": 0o644}))
        self.assertEqual(len(self.box.calls("venv")), 3)

    def test_a_changed_file_is_put_back_as_the_release_has_it(self):
        self.installed()
        (self.box.lib / "winsteam-game.sh").write_text("edited\n")
        (self.box.bin / "winsteam").write_text("#!/bin/sh\nedited\n")

        self.installed()

        self.assertEqual(self.text(self.box.lib / "winsteam-game.sh"),
                         (ROOT / "winsteam-game.sh").read_text())
        self.assertIn(f"WINSTEAM_HOME='{self.box.lib}'\n", self.text(self.box.bin / "winsteam"))


class UninstallTests(InstallerCase):
    def user_files(self):
        """What a user has that no installer owns, each with its text."""
        home, data = self.box.home, self.box.data
        files = {
            home / ".config/winsteam/config": "WINSTEAM_TOOL=x\n",
            home / ".config/winsteam/games.conf": "[10]\n",
            home / ".config/mimeapps.list": "[Default Applications]\n"
                                            "x-scheme-handler/steam=winsteam-url-handler.desktop\n",
            home / ".local/state/winsteam/prefix-9999998/pfx/system.reg": "registry\n",
            home / ".local/state/winsteam/session-appid": "10",
            home / ".cache/winsteam/download": "cached\n",
            data / "winsteam/vksumi/layer.json": "{}\n",
            data / "applications/winsteam-10.desktop": "[Desktop Entry]\nName=A game\n",
            data / "applications/other.desktop": "[Desktop Entry]\nName=Other\n",
            data / "icons/hicolor/48x48/apps/other.png": "png\n",
            home / "steam/steamapps/appmanifest_10.acf": "acf\n",
            self.box.bin / "something-else": "#!/bin/sh\n",
        }
        for path, text in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return files

    def test_after_it_nothing_the_installer_put_there_is_left(self):
        self.installed()

        result = self.installed("--uninstall")

        self.assertEqual(self.box.files(), {})
        self.assertFalse(self.box.prefix.exists())
        self.assertEqual(result.stdout.splitlines(), [
            f"WinSteam is removed from {self.box.prefix}.",
            "Your settings, the Wine prefix, game shortcuts and your Steam library were not touched."])

    def test_the_environment_and_compiled_files_go_too(self):
        self.box.set(system_imports=False)
        self.installed()
        cache = self.box.lib / "winsteam/__pycache__"
        cache.mkdir()
        (cache / "env.cpython-312.pyc").write_bytes(b"compiled")
        (self.box.lib / "__pycache__").mkdir()
        (self.box.lib / "__pycache__/winsteam_compat.cpython-312.pyc").write_bytes(b"compiled")

        self.installed("--uninstall")

        self.assertEqual(self.box.files(), {})
        self.assertFalse(self.box.lib.exists())

    def test_settings_state_the_prefix_shortcuts_and_the_library_are_as_they_were(self):
        self.installed()
        files = self.user_files()

        self.installed("--uninstall")

        self.assertEqual(self.box.files(), {
            "/" + str(path.relative_to(self.box.base)): 0o644 for path in files})
        for path, text in files.items():
            with self.subTest(path.name):
                self.assertEqual(path.read_text(), text)

    def test_the_usual_prefix_keeps_its_shared_folders(self):
        self.installed(prefix=False)
        local = self.box.home / ".local"

        self.installed("--uninstall", prefix=False)

        self.assertEqual(self.box.files(), {})
        self.assertTrue((local / "bin").is_dir())
        self.assertTrue((local / "lib").is_dir())
        self.assertFalse((local / "lib/winsteam").exists())
        self.assertTrue((self.box.data / "applications").is_dir())
        self.assertFalse((self.box.data / "icons/hicolor/48x48").exists())

    def test_a_file_someone_keeps_in_the_folder_stays_and_is_named(self):
        self.installed()
        kept = self.box.lib / "winsteam-games.conf"
        kept.write_text("[10]\nNAME=kept\n")

        result = self.installed("--uninstall")

        self.assertEqual(self.box.files(), {"/pre fix/lib/winsteam/winsteam-games.conf": 0o644})
        self.assertEqual(result.stdout.splitlines()[:2], [
            f"WinSteam is removed, but {self.box.lib} holds files this script did not install:",
            f"  {kept}"])

    def test_a_command_of_the_same_name_that_is_not_this_installs_stays_and_is_named(self):
        self.installed()
        foreign = self.box.bin / "winsteam-gpu"
        foreign.write_text("#!/bin/sh\nWINSTEAM_HOME='/usr/lib/winsteam'\nexport WINSTEAM_HOME\n")

        result = self.installed("--uninstall")

        self.assertEqual(self.box.files(), {"/pre fix/bin/winsteam-gpu": 0o755})
        self.assertIn(f"left: {foreign} (not a command of this install)\n", result.stdout)

    def test_an_entry_the_setup_step_rewrote_for_this_folder_goes(self):
        self.installed()
        entry = self.box.data / "applications/winsteam-url-handler.desktop"
        entry.write_text(f"[Desktop Entry]\nExec={self.box.lib}/winsteam-url-handler.sh %u\n")

        self.installed("--uninstall")

        self.assertEqual(self.box.files(), {})

    def test_an_entry_of_another_install_stays_and_is_named(self):
        self.installed()
        entry = self.box.data / "applications/winsteam-launcher.desktop"
        entry.write_text("[Desktop Entry]\nExec=python3 /usr/lib/winsteam/winsteam_launcher.py\n")

        result = self.installed("--uninstall")

        self.assertEqual(self.box.files(),
                         {"/data home/applications/winsteam-launcher.desktop": 0o644})
        self.assertIn(f"left: {entry} (an entry of another install)\n", result.stdout)

    def test_with_an_entry_left_the_menu_is_refreshed_after_this_installs_are_gone(self):
        self.installed()
        self.user_files()

        self.installed("--uninstall")

        self.assertEqual(self.box.calls("menu"), [str(self.box.data / "applications")] * 2)

    def test_with_no_entry_left_there_is_nothing_to_index(self):
        self.installed()

        self.installed("--uninstall")

        self.assertEqual(self.box.calls("menu"), [str(self.box.data / "applications")])

    def test_with_nothing_installed_it_removes_nothing_and_makes_nothing(self):
        files = self.user_files()

        result = self.installed("--uninstall")

        self.assertEqual(len(self.box.files()), len(files))
        self.assertEqual(result.stdout.splitlines()[0],
                         f"WinSteam is removed, but {self.box.lib} holds files this script "
                         "did not install:" if self.box.lib.exists() else
                         f"WinSteam is removed from {self.box.prefix}.")
        self.assertEqual(len(result.stdout.splitlines()), 2)
        self.assertEqual(self.box.calls("python"), [])

    def test_in_an_empty_home_it_says_so_and_touches_nothing(self):
        result = self.installed("--uninstall")

        self.assertEqual(self.box.files(), {})
        self.assertEqual(len(result.stdout.splitlines()), 2)
        self.assertEqual(self.box.calls("menu"), [])
        self.assertFalse(self.box.data.exists())

    def test_a_link_left_dangling_where_a_file_was_goes_too(self):
        self.installed()
        (self.box.lib / "VERSION").unlink()
        os.symlink(self.box.base / "nowhere", self.box.lib / "VERSION")

        self.installed("--uninstall")

        self.assertEqual(self.box.files(), {})
        self.assertFalse(self.box.lib.exists())

    def test_an_install_that_lost_its_list_is_removed_by_the_releases_own(self):
        self.installed()
        (self.box.lib / "packaging/manifest").unlink()

        self.installed("--uninstall")

        self.assertEqual(self.box.files(), {})

    def test_it_never_asks_for_python(self):
        self.installed()
        asked = len(self.box.calls("python"))
        (self.box.base / "tools/python3").unlink()

        self.installed("--uninstall")

        self.assertEqual(len(self.box.calls("python")), asked)
        self.assertEqual(self.box.files(), {})


# Indexes a folder as the real tool does: it leaves a cache file there.
MENU_CACHE = """#!/bin/sh
printf '%s\\n' "$*" >> {box}/menu-calls
printf '[MIME Cache]\\n' > "$1/mimeinfo.cache"
"""


class MenuCacheTests(InstallerCase):
    """The caches the menu's index leaves in the applications folder go with the last entry."""

    def setUp(self):
        super().setUp()
        self.box.tool("update-desktop-database", MENU_CACHE)
        self.apps = self.box.data / "applications"

    def other(self, relative, text="[Desktop Entry]\nName=Other\n"):
        path = self.apps / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def test_an_install_leaves_the_cache_its_index_made(self):
        self.installed()

        self.assertEqual((self.apps / "mimeinfo.cache").read_text(), "[MIME Cache]\n")

    def test_after_an_uninstall_with_no_entry_left_no_cache_is_left(self):
        self.installed()
        (self.apps / "intent.cache").write_text("cache\n")

        self.installed("--uninstall")

        self.assertEqual(self.box.files(), {})
        self.assertEqual(self.box.calls("menu"), [str(self.apps)])

    def test_another_programs_entry_keeps_the_caches_and_they_are_made_again(self):
        self.installed()
        entry = self.other("other.desktop")
        (self.apps / "intent.cache").write_text("cache\n")
        (self.apps / "mimeinfo.cache").write_text("stale\n")

        self.installed("--uninstall")

        self.assertEqual(sorted(self.box.files()), [
            "/data home/applications/intent.cache", "/data home/applications/mimeinfo.cache",
            "/data home/applications/other.desktop"])
        self.assertEqual(entry.read_text(), "[Desktop Entry]\nName=Other\n")
        self.assertEqual((self.apps / "mimeinfo.cache").read_text(), "[MIME Cache]\n")
        self.assertEqual((self.apps / "intent.cache").read_text(), "cache\n")

    def test_a_game_shortcut_is_an_entry_too(self):
        self.installed()
        self.other("winsteam-10.desktop",
                   "[Desktop Entry]\nName=A game\nX-WinSteam-Generated=true\n")

        self.installed("--uninstall")

        self.assertEqual(sorted(self.box.files()), [
            "/data home/applications/mimeinfo.cache",
            "/data home/applications/winsteam-10.desktop"])

    def test_an_entry_in_a_folder_below_counts(self):
        self.installed()
        self.other("wine/Programs/tool.desktop")

        self.installed("--uninstall")

        self.assertIn("/data home/applications/mimeinfo.cache", self.box.files())

    def test_a_file_that_is_no_entry_keeps_no_cache_and_stays(self):
        self.installed()
        self.other("defaults.list", "[Default Applications]\n")
        self.other("desktop-notes", "not an entry\n")

        self.installed("--uninstall")

        self.assertEqual(sorted(self.box.files()), [
            "/data home/applications/defaults.list", "/data home/applications/desktop-notes"])

    def test_the_shared_folder_itself_stays(self):
        self.installed(prefix=False)

        self.installed("--uninstall", prefix=False)

        self.assertEqual(self.box.files(), {})
        self.assertTrue(self.apps.is_dir())

    def test_without_the_folder_nothing_is_made(self):
        result = self.installed("--uninstall")

        self.assertEqual(result.stderr, "")
        self.assertFalse(self.apps.exists())
        self.assertEqual(self.box.calls("menu"), [])


if __name__ == "__main__":
    unittest.main()
