"""install.sh in a temporary home: what it installs, which Python it picks, what it removes."""

import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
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
        self.assertIn("usage: sh install.sh [--prefix DIR] [--python DIR] [--uninstall]\n", helped.stdout)
        for result in (wrong, short):
            self.assertEqual((result.returncode, result.stdout), (2, ""))
            self.assertIn("usage: sh install.sh [--prefix DIR] [--python DIR] [--uninstall]\n", result.stderr)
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

    def test_a_download_that_failed_is_not_followed_by_an_import(self):
        self.box.set(system_imports=False, pip_fails=True)

        result = self.refused("install.sh: could not install")

        self.assertEqual(len(self.box.calls("venv")), 1)
        self.assertTrue(self.box.calls("venv")[0].startswith("-m pip install "))
        self.assertNotIn("does not import", result.stderr)

    def test_an_environment_that_does_not_import_after_the_download_says_why_and_is_not_kept(self):
        self.box.set(system_imports=False, pip_installs_nothing=True)

        result = self.refused(
            "install.sh: the modules were downloaded, but the Python environment does not import "
            "PyQt6.QtWidgets, PyQt6.QtSvg, pefile (ImportError: libxkbcommon.so.0: cannot open shared "
            "object file: No such file or directory). Where that names a library of the system (Qt "
            "needs libxkbcommon, libGL and others), install it with your distribution's package tool "
            "and run this again; nothing was changed.\n")

        self.assertNotIn("network", result.stderr)
        self.assertNotIn("could not install", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(self.box.calls("venv")[-1], IMPORTS)
        self.assertEqual(self.box.files(), {})
        self.assertFalse(self.box.lib.exists())

    def test_an_environment_that_does_not_import_leaves_an_older_install_as_it_was(self):
        self.installed()
        before = self.box.files()
        self.box.set(system_imports=False, pip_installs_nothing=True)

        self.refused("the Python environment does not import")

        self.assertEqual(self.box.files(), before)

    def test_an_import_that_fails_without_a_word_is_still_not_called_a_download(self):
        self.box.set(system_imports=False, pip_installs_nothing=True)
        (self.box.box / "import-error").write_text("")

        result = self.refused("the Python environment does not import "
                              "PyQt6.QtWidgets, PyQt6.QtSvg, pefile (). Where")

        self.assertNotIn("network", result.stderr)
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


HANDLERS = """#!/bin/sh
# A written default answers, else the install's entry, else the system's; no folder for it, no default.
box={box}
printf '%s\\n' "$*" >> "$box/mime-calls"
scheme=${{3#x-scheme-handler/}}
case "$1" in
    query)
        written=$(sed -n "s/^$scheme=//p" "$box/defaults" 2>/dev/null)
        if [ -n "$written" ]; then
            printf '%s\\n' "$written"
        elif grep -q "x-scheme-handler/$scheme;" \\
                "$XDG_DATA_HOME/applications/winsteam-url-handler.desktop" 2>/dev/null; then
            echo winsteam-url-handler.desktop
        else
            cat "$box/system-$scheme" 2>/dev/null
        fi ;;
    default)
        [ ! -e "$box/default-fails" ] || {{ echo "cannot write" >&2; exit 1; }}
        [ ! -e "$box/default-is-lost" ] || exit 0
        [ -d "${{XDG_CONFIG_HOME:-$HOME/.config}}" ] || exit 0
        rest=$(grep -v "^$scheme=" "$box/defaults" 2>/dev/null)
        {{ [ -z "$rest" ] || printf '%s\\n' "$rest"; echo "$scheme=$2"; }} > "$box/defaults" ;;
esac
exit 0
"""
OURS = "winsteam-url-handler.desktop"


class HandlerTests(InstallerCase):
    """An install changes no handler of steam and steamlink links: the one from before is written down."""

    def setUp(self):
        super().setUp()
        self.box.tool("xdg-mime", HANDLERS)
        self.defaults = self.box.box / "defaults"

    def system(self, **entries):
        for scheme, entry in entries.items():
            (self.box.box / f"system-{scheme}").write_text(entry + "\n")

    def answers(self):
        """The entry that opens each of the two schemes now."""
        return tuple(
            subprocess.run(["xdg-mime", "query", "default", f"x-scheme-handler/{scheme}"],
                           capture_output=True, text=True,
                           env={"PATH": self.box.path, "XDG_DATA_HOME": str(self.box.data)}
                           ).stdout.strip()
            for scheme in ("steam", "steamlink"))

    def written(self):
        """The arguments of every call that wrote a default."""
        return [call for call in self.box.calls("mime") if call.startswith("default ")]

    def test_the_links_stay_with_the_entries_that_opened_them(self):
        self.system(steam="steam.desktop", steamlink="link.desktop")

        result = self.installed()

        self.assertEqual(self.answers(), ("steam.desktop", "link.desktop"))
        self.assertEqual(self.written(), ["default steam.desktop x-scheme-handler/steam",
                                          "default link.desktop x-scheme-handler/steamlink"])
        self.assertIn("steam:// links stay with steam.desktop (written down as your default;",
                      result.stdout.splitlines()[0])
        self.assertIn("steamlink:// links stay with link.desktop (written down",
                      result.stdout.splitlines()[1])

    def test_the_handlers_are_asked_before_anything_is_installed(self):
        self.system(steam="steam.desktop", steamlink="steam.desktop")
        self.installed()
        self.defaults.unlink(missing_ok=True)

        result = self.installed()

        self.assertEqual(self.answers(), (OURS, OURS))
        self.assertEqual(len(self.written()), 2)
        self.assertNotIn("links", result.stdout)

    def test_with_no_handler_before_the_install_takes_the_links_and_says_so(self):
        result = self.installed()

        self.assertEqual(self.answers(), (OURS, OURS))
        self.assertEqual(self.written(), [])
        self.assertFalse(self.defaults.exists())
        self.assertFalse((self.box.home / ".config").exists())
        self.assertEqual(result.stdout.splitlines()[:2], [
            "steam:// links had no handler, so WinSteam opens them now.",
            "steamlink:// links had no handler, so WinSteam opens them now."])

    def test_one_scheme_with_a_handler_and_one_without(self):
        self.system(steamlink="link.desktop")

        result = self.installed()

        self.assertEqual(self.answers(), (OURS, "link.desktop"))
        self.assertEqual(self.written(), ["default link.desktop x-scheme-handler/steamlink"])
        self.assertIn("steam:// links had no handler", result.stdout)
        self.assertIn("steamlink:// links stay with link.desktop", result.stdout)

    def test_a_default_written_for_another_entry_is_left_and_nothing_is_said_of_it(self):
        self.system(steam="steam.desktop", steamlink="steam.desktop")
        self.defaults.write_text("steamlink=other.desktop\n")

        result = self.installed()

        self.assertEqual(self.answers(), ("steam.desktop", "other.desktop"))
        self.assertEqual(self.written(), ["default steam.desktop x-scheme-handler/steam"])
        self.assertNotIn("steamlink:// links", result.stdout)

    def test_a_second_install_writes_nothing_more(self):
        self.system(steam="steam.desktop", steamlink="steam.desktop")
        self.installed()

        result = self.installed()

        self.assertEqual(len(self.written()), 2)
        self.assertEqual(self.answers(), ("steam.desktop", "steam.desktop"))
        self.assertNotIn("links", result.stdout)

    def test_a_choice_for_winsteam_made_since_survives_the_next_install(self):
        self.system(steam="steam.desktop", steamlink="steam.desktop")
        self.installed()
        self.defaults.write_text(f"steam={OURS}\nsteamlink={OURS}\n")

        result = self.installed()

        self.assertEqual(self.defaults.read_text(), f"steam={OURS}\nsteamlink={OURS}\n")
        self.assertEqual(len(self.written()), 2)
        self.assertNotIn("links", result.stdout)

    def test_a_default_that_cannot_be_written_is_said_and_the_install_goes_on(self):
        self.system(steam="steam.desktop", steamlink="steam.desktop")
        folder = self.box.home / ".config"
        for flag in ("default-fails", "default-is-lost", "a-file-where-the-folder-goes"):
            with self.subTest(flag):
                self.box.set(**{flag: True})
                shutil.rmtree(folder, ignore_errors=True)
                if flag.startswith("a-file"):
                    folder.write_text("")

                result = self.installed()

                self.assertEqual(result.stdout.splitlines()[:2], [
                    "WARNING: steam:// links: steam.desktop could not be written down as the "
                    "default, so WinSteam opens them now.",
                    "WARNING: steamlink:// links: steam.desktop could not be written down as the "
                    "default, so WinSteam opens them now."])
                self.assertIn("is installed in", result.stdout)
                self.installed("--uninstall")
                self.box.set(**{flag: False})

    def test_an_uninstall_leaves_the_written_default_where_it_is(self):
        self.system(steam="steam.desktop", steamlink="steam.desktop")
        self.installed()

        self.installed("--uninstall")

        self.assertEqual(self.text(self.defaults), "steam=steam.desktop\nsteamlink=steam.desktop\n")
        self.assertEqual(len(self.box.calls("mime")), 8)
        self.assertEqual(self.answers(), ("steam.desktop", "steam.desktop"))


SYSTEM_STEAM = """[Desktop Entry]
Type=Application
Name=Steam
Exec={program} %U
MimeType=x-scheme-handler/steam;x-scheme-handler/steamlink;
"""


@unittest.skipUnless(shutil.which("xdg-mime") and shutil.which("update-desktop-database"),
                     "needs xdg-mime and update-desktop-database")
class DesktopHandlerTests(InstallerCase):
    """The same with the desktop's own tools: a system entry for Steam, and a user with no defaults."""

    def setUp(self):
        super().setUp()
        (self.box.base / "tools" / "update-desktop-database").unlink()
        self.system = self.box.base / "system"
        (self.system / "applications").mkdir(parents=True)
        (self.system / "applications/steam.desktop").write_text(
            SYSTEM_STEAM.format(program=shutil.which("true")))
        self.environment = {
            "PATH": self.box.path + os.pathsep + os.environ["PATH"],
            "XDG_CONFIG_HOME": str(self.box.base / "settings"),
            "XDG_CONFIG_DIRS": str(self.box.base / "etc"),
            "XDG_DATA_DIRS": str(self.system)}
        self.tool("update-desktop-database", str(self.system / "applications"))
        self.assertEqual(self.answers(), ("steam.desktop", "steam.desktop"))

    def tool(self, *argv):
        env = {"HOME": str(self.box.home), "XDG_DATA_HOME": str(self.box.data), **self.environment}
        result = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def answers(self):
        return tuple(self.tool("xdg-mime", "query", "default", f"x-scheme-handler/{scheme}")
                     for scheme in ("steam", "steamlink"))

    def install(self, *arguments):
        return self.installed(*arguments, **self.environment)

    def test_the_install_leaves_both_schemes_with_steam(self):
        result = self.install()

        self.assertEqual(self.answers(), ("steam.desktop", "steam.desktop"))
        self.assertIn("steam:// links stay with steam.desktop", result.stdout)
        self.assertIn("x-scheme-handler/steam=winsteam-url-handler.desktop;",
                      self.text(self.box.data / "applications/mimeinfo.cache"))

    def test_taking_the_links_afterwards_holds_through_the_next_install(self):
        self.install()
        self.assertEqual(self.answers(), ("steam.desktop", "steam.desktop"))
        for scheme in ("steam", "steamlink"):
            self.tool("xdg-mime", "default", OURS, f"x-scheme-handler/{scheme}")

        result = self.install()

        self.assertEqual(self.answers(), (OURS, OURS))
        self.assertNotIn("links", result.stdout)

    def test_after_an_uninstall_steam_still_opens_them(self):
        self.install()
        written = self.text(self.box.base / "settings/mimeapps.list")
        self.assertIn("x-scheme-handler/steam=steam.desktop", written)

        self.install("--uninstall")

        self.assertEqual(self.answers(), ("steam.desktop", "steam.desktop"))
        self.assertEqual(self.text(self.box.base / "settings/mimeapps.list"), written)

    def test_with_no_other_entry_the_install_opens_them(self):
        (self.system / "applications/steam.desktop").unlink()
        self.tool("update-desktop-database", str(self.system / "applications"))

        result = self.install()

        self.assertEqual(self.answers(), (OURS, OURS))
        self.assertIn("steam:// links had no handler", result.stdout)
        self.assertFalse((self.box.base / "settings").exists())


REFUSING_PYTHON = """#!/bin/sh
# The system's python3 where none may be asked: says it was, and fails.
echo asked >> {box}/python-calls
exit 9
"""


class GivenPythonTests(InstallerCase):
    """--python DIR: the install runs with a copy of the Python it is given, as an AppImage installs."""

    def setUp(self):
        super().setUp()
        self.given = manifest.own_python(self.box.base.parent / "an image/python")
        self.own = self.box.lib / "python"
        self.box.tool("python3", REFUSING_PYTHON)

    def given_install(self, *arguments, **environment):
        return self.installed("--python", str(self.given), *arguments, **environment)

    def with_python(self, *more, kind=True):
        """The manifest's set and the given Python's files in the install, as paths in the box."""
        own = "/" + str(self.own.relative_to(self.box.base))
        files = dict.fromkeys((own + name for name in ("/calls", "/imports", "/pins", *more)), 0o644)
        return dict(self.box.expected(), **files, **{own + "/bin/python3": 0o755})

    def test_a_running_kde_desktop_is_told_of_the_icon_once_this_way_too(self):
        self.box.tool("dbus-send", manifest.ICON_SIGNAL)

        self.given_install(DBUS_SESSION_BUS_ADDRESS=manifest.SESSION_BUS)

        self.assertEqual(self.box.calls("bus"), [manifest.icon_signal()])

    def test_an_icon_cache_from_before_is_not_trusted_after_this_way_in_either(self):
        self.given_install()
        cache = manifest.icon_cache(self.box.data, time.time())

        self.given_install()

        self.assertFalse(manifest.gtk_trusts(cache))

    def mark(self):
        (self.own / "left-from-before").write_text("old\n")
        return self.own / "left-from-before"

    def system_python(self, **flags):
        self.box.tool("python3", manifest.SYSTEM_PYTHON)
        self.box.set(**flags)

    def test_the_python_is_copied_into_the_install_and_the_word_says_appimage(self):
        result = self.given_install()
        version = (ROOT / "VERSION").read_text().strip()

        self.assertEqual(self.box.files(), self.with_python())
        self.assertEqual(self.text(self.box.lib / manifest.KIND_FILE), "appimage\n")
        self.assertEqual(self.text(self.own / "pins"), "the builds of one image\n")
        self.assertEqual(result.stdout.splitlines(), [
            f"Copying the Python of this release to {self.own} ...",
            f"WinSteam {version} is installed in {self.box.lib}",
            f"  commands: {self.box.bin}",
            f"  Python:   its own Python in {self.own}",
            f"Open WinSteam from the application menu, or run: {self.box.bin}/winsteam",
            f"{self.box.bin} is not on your PATH; the menu entry works without it.",
            f"To remove it: run the AppImage with --uninstall --prefix {self.box.prefix}"])

    def test_with_the_usual_prefix_the_way_to_remove_it_is_the_images_option_alone(self):
        result = self.given_install(prefix=False)

        self.assertEqual(result.stdout.splitlines()[-1], "To remove it: run the AppImage with --uninstall")
        self.assertTrue((self.box.home / ".local/lib/winsteam/python/bin/python3").is_file())

    def test_the_systems_python_is_not_asked_and_need_not_be_there(self):
        self.given_install()
        self.assertEqual(self.box.calls("python"), [])
        (self.box.base / "tools/python3").unlink()

        self.given_install()

        self.assertEqual(self.box.files(), self.with_python())

    def test_the_given_python_is_asked_and_then_its_copy_before_it_is_put_in_place(self):
        self.given_install()

        self.assertEqual(self.text(self.given / "calls").splitlines(), [IMPORTS])
        self.assertEqual(self.text(self.own / "calls").splitlines(), [IMPORTS, IMPORTS])

    def test_the_option_takes_its_folder_after_an_equals_sign_or_from_the_current_folder(self):
        self.installed(f"--python={self.given}")
        self.assertEqual(self.box.files(), self.with_python())
        self.installed("--uninstall")

        self.installed("--python", "python", cwd=self.given.parent)

        self.assertEqual(self.box.files(), self.with_python())

    def test_the_option_without_a_folder_is_usage(self):
        result = self.box.run("--python", prefix=False)

        self.assertEqual((result.returncode, result.stdout), (2, ""))
        self.assertIn("usage: sh install.sh [--prefix DIR] [--python DIR] [--uninstall]\n", result.stderr)
        self.assertIn("  --python DIR   copy the Python in DIR into the install", result.stderr)
        self.assertEqual(self.box.files(), {})

    def test_a_folder_without_a_python_that_runs_is_refused_and_nothing_is_made(self):
        (self.given / "bin/python3").chmod(0o644)
        for folder in (self.given, self.box.base / "nowhere"):
            with self.subTest(folder.name):
                self.refused(f"install.sh: there is no Python at {folder}/bin/python3; "
                             "nothing was changed\n", "--python", str(folder))
                self.assertEqual(self.box.files(), {})

    def test_a_python_that_does_not_import_the_modules_is_refused_with_what_it_said(self):
        (self.given / "imports").unlink()

        self.refused(f"install.sh: the Python in {self.given} does not import PyQt6.QtWidgets, "
                     "PyQt6.QtSvg, pefile (no module of that name here); nothing was changed\n",
                     "--python", str(self.given))

        self.assertEqual(self.box.files(), {})
        self.assertFalse(self.box.prefix.exists())

    def failing_copy(self, body):
        real = shutil.which("cp", path=self.box.path)
        self.box.tool("cp", "#!/bin/sh\n# Copies as asked, but not a Python into its new place.\n"
                      'case "$*" in *python.new) ' + body + ' ;; esac\n' + f'exec {os.path.realpath(real)} "$@"\n')

    def test_a_copy_that_fails_leaves_no_half_python_and_no_folder(self):
        self.failing_copy('mkdir -p "$3/bin"; exit 1')

        self.refused(f"install.sh: could not copy the Python of this release to {self.own}; "
                     "nothing was changed\n", "--python", str(self.given))

        self.assertEqual(self.box.files(), {})
        self.assertFalse(self.box.lib.exists())

    def test_a_copy_that_ends_badly_is_not_used_though_what_it_left_imports(self):
        self.failing_copy(f'{shutil.which("cp")} -R "$2" "$3"; exit 1')

        self.refused("install.sh: could not copy the Python of this release", "--python", str(self.given))

        self.assertEqual(self.box.files(), {})

    def test_a_copy_that_does_not_import_is_not_put_in_place_of_the_one_that_is_there(self):
        self.given_install()
        mark = self.mark()
        before = self.box.files()
        (self.given / "pins").write_text("other builds\n")
        self.failing_copy(f'{shutil.which("cp")} -R "$2" "$3"; rm "$3/imports"; exit 0')

        self.refused("install.sh: could not copy the Python of this release", "--python", str(self.given))

        self.assertEqual(mark.read_text(), "old\n")
        self.assertEqual(self.text(self.own / "pins"), "the builds of one image\n")
        self.assertEqual(self.box.files(), before)

    def test_a_second_run_with_the_same_pins_keeps_the_python_and_copies_nothing(self):
        self.given_install()
        mark = self.mark()

        result = self.given_install()

        self.assertEqual(mark.read_text(), "old\n")
        self.assertIn(f"  Python:   the Python kept in {self.own}\n", result.stdout)
        self.assertNotIn("Copying", result.stdout)
        self.assertEqual(self.text(self.given / "calls").splitlines(), [IMPORTS])
        self.assertEqual(self.text(self.own / "calls").splitlines(), [IMPORTS] * 3)

    def test_other_pins_put_the_given_python_in_place_of_the_old_one_whole(self):
        self.given_install()
        mark = self.mark()
        (self.given / "pins").write_text("other builds\n")

        result = self.given_install()

        self.assertFalse(mark.exists())
        self.assertEqual(self.text(self.own / "pins"), "other builds\n")
        self.assertIn(f"Copying the Python of this release to {self.own} ...\n", result.stdout)
        self.assertEqual(self.box.files(), self.with_python())

    def test_a_python_with_the_same_pins_that_stopped_importing_is_replaced(self):
        self.given_install()
        mark = self.mark()
        (self.own / "imports").unlink()

        self.given_install()

        self.assertFalse(mark.exists())
        self.assertEqual(self.box.files(), self.with_python())

    def test_without_pins_on_either_side_the_python_is_copied_again(self):
        for missing in (("given",), ("own",), ("given", "own")):
            with self.subTest(missing):
                (self.given / "pins").write_text("the builds of one image\n")
                self.given_install()
                mark = self.mark()
                for side in missing:
                    (getattr(self, side) / "pins").unlink()

                self.given_install()

                self.assertFalse(mark.exists())

    def test_what_a_stopped_run_left_beside_the_python_is_cleared_by_the_next(self):
        self.given_install()
        for name in ("python.new", "python.old"):
            (self.box.lib / name / "bin").mkdir(parents=True)
            (self.box.lib / name / "stale").write_text("stale\n")
        (self.given / "pins").write_text("other builds\n")

        self.given_install()

        self.assertEqual(self.box.files(), self.with_python())

    def test_a_plain_file_where_a_stopped_run_would_leave_a_folder_is_cleared_too(self):
        self.given_install()
        for name in ("python.new", "python.old"):
            (self.box.lib / name).write_text("not a folder\n")
        (self.given / "pins").write_text("other builds\n")

        self.given_install()

        self.assertEqual(self.box.files(), self.with_python())

    def test_an_environment_an_installer_copy_left_goes_once_the_python_is_there(self):
        self.system_python(system_imports=False)
        self.installed()
        self.assertTrue((self.box.lib / "venv/bin/python3").is_file())

        result = self.given_install()

        self.assertIn(f"Removing the Python environment an earlier install made: {self.box.lib}/venv\n",
                      result.stdout)
        self.assertEqual(self.box.files(), self.with_python())
        self.assertEqual(self.text(self.box.lib / manifest.KIND_FILE), "appimage\n")

    def test_a_refused_python_leaves_the_environment_of_an_installer_copy(self):
        self.system_python(system_imports=False)
        self.installed()
        before = self.box.files()
        (self.given / "imports").unlink()

        self.refused("does not import", "--python", str(self.given))

        self.assertEqual(self.box.files(), before)
        self.assertEqual(self.text(self.box.lib / manifest.KIND_FILE), "installer\n")

    def test_the_installer_alone_keeps_a_python_that_works_and_takes_the_copy_over(self):
        self.given_install()
        self.system_python(system_imports=True)

        result = self.installed()

        self.assertIn(f"  Python:   the Python kept in {self.own}\n", result.stdout)
        self.assertEqual(self.box.calls("python"), [VERSION])
        self.assertEqual(self.text(self.box.lib / manifest.KIND_FILE), "installer\n")
        self.assertEqual(self.box.files(), self.with_python())
        self.assertEqual(result.stdout.splitlines()[-1],
                         f"To remove it: sh {ROOT}/install.sh --uninstall --prefix {self.box.prefix}")

    def test_the_installer_alone_removes_a_python_that_stopped_working(self):
        self.given_install()
        (self.own / "imports").unlink()
        self.system_python(system_imports=True)

        result = self.installed()

        self.assertEqual(result.stdout.splitlines()[0], f"Removing a Python that no longer works: {self.own}")
        self.assertIn("  Python:   the system's python3 (3.12)\n", result.stdout)
        self.assertEqual(self.box.files(), self.box.expected())

    def test_a_python_that_stopped_working_goes_once_an_environment_is_made_in_its_place(self):
        self.given_install()
        (self.own / "imports").unlink()
        self.system_python(system_imports=False, venv_fails=True)

        self.refused("install.sh: python3 -m venv failed.")
        self.assertTrue((self.own / "bin/python3").is_file())
        self.box.set(venv_fails=False)
        result = self.installed()

        self.assertIn(f"Removing a Python that no longer works: {self.own}\n", result.stdout)
        self.assertFalse(self.own.exists())
        self.assertTrue((self.box.lib / "venv/bin/python3").is_file())

    def test_an_environment_that_works_goes_before_a_python_as_the_scripts_take_them(self):
        self.system_python(system_imports=False)
        self.installed()
        manifest.own_python(self.own)

        result = self.installed()

        self.assertIn(f"  Python:   the Python environment kept in {self.box.lib}/venv\n", result.stdout)
        self.assertTrue((self.own / "bin/python3").is_file())
        self.assertNotIn("Removing", result.stdout)

    def test_an_environment_that_stopped_working_goes_when_a_python_is_kept(self):
        self.system_python(system_imports=False)
        self.installed()
        manifest.own_python(self.own)
        self.box.set(venv_imports=False)

        result = self.installed()

        self.assertEqual(result.stdout.splitlines()[0],
                         f"Removing a Python environment that no longer works: {self.box.lib}/venv")
        self.assertIn(f"  Python:   the Python kept in {self.own}\n", result.stdout)
        self.assertFalse((self.box.lib / "venv").exists())

    def test_what_python_compiled_inside_its_own_folder_is_left_alone_by_an_update(self):
        self.given_install()
        compiled = self.own / "lib/__pycache__/os.cpython-314.pyc"
        compiled.parent.mkdir(parents=True)
        compiled.write_bytes(b"compiled")
        beside = self.box.lib / "winsteam/__pycache__/env.cpython-314.pyc"
        beside.parent.mkdir()
        beside.write_bytes(b"compiled")

        self.given_install()

        self.assertEqual(compiled.read_bytes(), b"compiled")
        self.assertFalse(beside.exists())

    def test_uninstall_takes_the_python_and_what_a_stopped_run_left_beside_it(self):
        self.given_install()
        for name in ("python.new", "python.old"):
            (self.box.lib / name).mkdir()
            (self.box.lib / name / "stale").write_text("stale\n")

        self.installed("--uninstall")

        self.assertEqual(self.box.files(), {})
        self.assertFalse(self.box.prefix.exists())

    def test_the_handler_from_before_is_kept_by_this_way_in_too(self):
        self.box.tool("xdg-mime", HANDLERS)
        (self.box.box / "system-steam").write_text("steam.desktop\n")

        result = self.given_install()

        self.assertIn("default steam.desktop x-scheme-handler/steam", self.box.calls("mime"))
        self.assertIn("steam:// links stay with steam.desktop", result.stdout)


class IconSignalTests(InstallerCase):
    """A running KDE desktop is told that icons changed: once per install, after the icon is in place."""

    def setUp(self):
        super().setUp()
        self.box.tool("dbus-send", manifest.ICON_SIGNAL)
        self.runtime = self.box.box / "run"
        self.runtime.mkdir()

    def listening(self):
        """A socket where a session bus has one when no address is given."""
        listener = socket.socket(socket.AF_UNIX)
        self.addCleanup(listener.close)
        listener.bind(str(self.runtime / "bus"))
        return f"unix:path={self.runtime}/bus"

    def test_an_install_sends_the_signal_once_to_the_bus_of_the_session(self):
        told = self.installed(DBUS_SESSION_BUS_ADDRESS=manifest.SESSION_BUS)

        self.assertEqual(self.box.calls("bus"), [manifest.icon_signal()])
        self.assertEqual(self.box.files(), self.box.expected())
        self.installed("--uninstall")
        self.assertEqual(told.stdout, self.installed().stdout)

    def test_every_install_sends_it_and_an_uninstall_does_not(self):
        self.installed(DBUS_SESSION_BUS_ADDRESS=manifest.SESSION_BUS)
        self.installed(DBUS_SESSION_BUS_ADDRESS=manifest.SESSION_BUS)
        self.assertEqual(self.box.calls("bus"), [manifest.icon_signal()] * 2)

        self.installed("--uninstall", DBUS_SESSION_BUS_ADDRESS=manifest.SESSION_BUS)

        self.assertEqual(self.box.calls("bus"), [manifest.icon_signal()] * 2)
        self.assertEqual(self.box.files(), {})

    def test_without_an_address_the_bus_socket_of_the_runtime_folder_is_named(self):
        address = self.listening()
        for given in ({}, {"DBUS_SESSION_BUS_ADDRESS": ""}):
            with self.subTest(given=given):
                (self.box.box / "bus-calls").unlink(missing_ok=True)

                self.installed(XDG_RUNTIME_DIR=str(self.runtime), **given)

                self.assertEqual(self.box.calls("bus"), [manifest.icon_signal(address)])

    def test_an_address_that_is_given_is_used_whatever_the_runtime_folder_holds(self):
        self.listening()

        self.installed(DBUS_SESSION_BUS_ADDRESS=manifest.SESSION_BUS, XDG_RUNTIME_DIR=str(self.runtime))

        self.assertEqual(self.box.calls("bus"), [manifest.icon_signal()])

    def test_with_no_session_bus_nothing_is_sent_and_the_install_is_the_same(self):
        plain = self.installed().stdout
        self.assertEqual(self.box.calls("bus"), [])
        empty = self.box.box / "empty"
        empty.mkdir()
        (self.runtime / "bus").write_text("a file, not a socket\n")
        folder = self.box.box / "folder"
        (folder / "bus").mkdir(parents=True)
        cases = {"an empty address": {"DBUS_SESSION_BUS_ADDRESS": ""},
                 "an empty runtime folder name": {"XDG_RUNTIME_DIR": ""},
                 "a runtime folder without a bus": {"XDG_RUNTIME_DIR": str(empty)},
                 "a file named bus": {"XDG_RUNTIME_DIR": str(self.runtime)},
                 "a folder named bus": {"XDG_RUNTIME_DIR": str(folder)},
                 "a runtime folder that is not there": {"XDG_RUNTIME_DIR": str(self.box.box / "none")}}
        for name, given in cases.items():
            with self.subTest(name):
                result = self.installed(**given)

                self.assertEqual(self.box.calls("bus"), [])
                self.assertEqual(result.stdout, plain)

    def test_the_install_ends_only_once_the_signal_is_sent(self):
        os.symlink(shutil.which("sleep"), self.box.base / "tools/sleep")
        (self.box.box / "bus-slow").touch()

        ended = self.box.run(unread=True, DBUS_SESSION_BUS_ADDRESS=manifest.SESSION_BUS)

        self.assertEqual(ended.returncode, 0)
        self.assertEqual(self.box.calls("bus"), [manifest.icon_signal()])

    def test_a_bus_that_refuses_changes_nothing_of_the_install(self):
        plain = self.installed().stdout
        (self.box.box / "bus-refuses").touch()

        result = self.installed(DBUS_SESSION_BUS_ADDRESS=manifest.SESSION_BUS)

        self.assertEqual(self.box.calls("bus"), [manifest.icon_signal()])
        self.assertEqual(result.stdout, plain)
        self.assertEqual(self.box.files(), self.box.expected())

    def test_a_system_without_the_tool_installs_the_same(self):
        plain = self.installed().stdout
        (self.box.base / "tools/dbus-send").unlink()

        result = self.installed(DBUS_SESSION_BUS_ADDRESS=manifest.SESSION_BUS)

        self.assertEqual(result.stdout, plain)
        self.assertEqual(self.box.files(), self.box.expected())


TOUCH = """#!/bin/sh
# A touch that records its last argument and whether the icon was in place, and fails where it is told to.
box={box}
for last; do :; done
icon=missing; [ -f "$XDG_DATA_HOME/icons/hicolor/scalable/apps/winsteam.svg" ] && icon=staged
printf '%s\\n' "${{last##*/}} | icon $icon" >> "$box/touch-calls"
[ ! -e "$box/touch-refuses-${{last##*/}}" ] || {{ echo "touch: Permission denied" >&2; exit 1; }}
exec {real} "$@"
"""

LATE_SIGNAL = """#!/bin/sh
# A dbus-send that records whether the icon cache was outdated when the desktop was told.
theme="$XDG_DATA_HOME/icons/hicolor"
if [ "$theme/icon-theme.cache" -ot "$theme" ]; then echo outdated; else echo trusted; fi >> {box}/bus-calls
"""


class IconCacheTests(InstallerCase):
    """GTK reads icons from a cache in the folder, so one from before an install is not trusted after it."""

    def recording(self):
        self.box.tool("touch", TOUCH.replace("{real}", shutil.which("touch")))

    def test_whatever_its_date_the_cache_from_before_an_update_is_not_trusted_after_it(self):
        self.installed()
        for name, seconds in {"an hour old": -3600, "of this second": 0, "of an hour from now": 3600}.items():
            with self.subTest(name):
                cache = manifest.icon_cache(self.box.data, time.time() + seconds)
                self.assertTrue(manifest.gtk_trusts(cache))

                self.installed()

                self.assertFalse(manifest.gtk_trusts(cache))

    def test_the_cache_another_program_made_is_not_trusted_after_the_first_install(self):
        cache = manifest.icon_cache(self.box.data, time.time() + 3600)

        self.installed()

        self.assertFalse(manifest.gtk_trusts(cache))

    def test_what_the_cache_holds_is_kept(self):
        cache = manifest.icon_cache(self.box.data, time.time())
        before = cache.read_bytes()

        self.installed()

        self.assertTrue(cache.is_file())
        self.assertEqual(cache.read_bytes(), before)

    def test_the_folder_is_seen_to_change_by_a_program_that_runs(self):
        self.installed()
        cache = manifest.icon_cache(self.box.data, time.time() - 3600)

        self.installed()

        self.assertGreater(cache.parent.stat().st_mtime, time.time() - 1800)

    def test_the_icon_is_in_place_before_and_the_desktop_is_told_after(self):
        self.installed()
        self.recording()
        self.box.tool("dbus-send", LATE_SIGNAL)
        manifest.icon_cache(self.box.data, time.time())
        (self.box.data / "icons/hicolor/scalable/apps/winsteam.svg").unlink()

        self.installed(DBUS_SESSION_BUS_ADDRESS=manifest.SESSION_BUS)

        self.assertEqual(self.box.calls("touch"), ["icon-theme.cache | icon staged", "hicolor | icon staged"])
        self.assertEqual(self.box.calls("bus"), ["outdated"])

    def test_without_a_cache_none_is_made_and_the_folder_keeps_its_time(self):
        self.installed()
        theme = self.box.data / "icons/hicolor"
        os.utime(theme, (1_000_000_000, 1_000_000_000))
        self.recording()

        self.installed()

        self.assertEqual(self.box.calls("touch"), [])
        self.assertEqual(theme.stat().st_mtime, 1_000_000_000)
        self.assertEqual(self.box.files(), self.box.expected())

    def test_where_one_of_the_two_dates_cannot_be_set_the_other_is_and_nothing_is_said(self):
        plain = self.installed().stdout
        self.recording()
        for refused in ("icon-theme.cache", "hicolor"):
            with self.subTest(refused):
                flag = self.box.box / f"touch-refuses-{refused}"
                flag.touch()
                cache = manifest.icon_cache(self.box.data, time.time() - 3600)

                result = self.installed()

                flag.unlink()
                self.assertFalse(manifest.gtk_trusts(cache))
                self.assertEqual(result.stdout, plain)

    def test_a_system_without_the_tool_installs_the_same(self):
        plain = self.installed().stdout
        manifest.icon_cache(self.box.data, time.time())
        (self.box.base / "tools/touch").unlink()

        self.assertEqual(self.installed().stdout, plain)

    @unittest.skipIf(os.geteuid() == 0, "root can write anywhere")
    def test_a_folder_that_takes_no_new_file_does_not_stop_the_install(self):
        plain = self.installed().stdout
        cache = manifest.icon_cache(self.box.data, time.time())
        cache.chmod(0o400)
        cache.parent.chmod(0o500)
        self.addCleanup(cache.parent.chmod, 0o700)

        result = self.installed()

        self.assertEqual(result.stdout, plain)
        self.assertFalse(manifest.gtk_trusts(cache))

    def test_an_uninstall_leaves_the_cache_as_it_is(self):
        self.installed()
        cache = manifest.icon_cache(self.box.data, 1_000_000_000)
        self.recording()

        self.installed("--uninstall")

        self.assertEqual(self.box.calls("touch"), [])
        self.assertEqual(cache.stat().st_mtime, 1_000_000_000)


if __name__ == "__main__":
    unittest.main()
