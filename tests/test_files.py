import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from winsteam_files import open_directory


class OpenDirectoryTests(unittest.TestCase):
    """Ask the desktop to open a folder, and say so when it cannot.

    A button that silently does nothing reads as a broken button, so every
    path out of here either starts something or explains itself.
    """

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)
        self.calls = []

    def _spawn(self, command):
        self.calls.append(command)

    def test_the_desktop_default_is_asked_first(self):
        """xdg-open, not a named file manager.

        Looking for dolphin or nautilus by name would ignore a user who set
        something else, and would pick the wrong one on a machine with both
        installed.
        """
        opened, message = open_directory(self.path, spawn=self._spawn)

        self.assertTrue(opened)
        self.assertEqual(message, "")
        self.assertEqual(self.calls[0][0], "xdg-open")
        self.assertEqual(self.calls[0][1], str(self.path.resolve()))

    def test_only_one_opener_runs(self):
        open_directory(self.path, spawn=self._spawn)

        self.assertEqual(len(self.calls), 1)

    def test_the_next_opener_is_tried_when_one_cannot_start(self):
        def refuse(command):
            self.calls.append(command)
            if command[0] == "xdg-open":
                raise OSError(2, "No such file or directory")

        opened, _message = open_directory(self.path, spawn=refuse)

        self.assertTrue(opened)
        self.assertEqual([call[0] for call in self.calls], ["xdg-open", "gio"])

    def test_a_desktop_with_no_opener_at_all_is_reported_with_the_path(self):
        def refuse(_command):
            raise OSError(2, "No such file or directory")

        opened, message = open_directory(self.path, spawn=refuse)

        self.assertFalse(opened)
        self.assertIn("xdg-utils", message)
        self.assertIn(str(self.path.resolve()), message)

    def test_a_game_that_is_no_longer_installed_says_so(self):
        opened, message = open_directory(self.path / "gone", spawn=self._spawn)

        self.assertFalse(opened)
        self.assertEqual(self.calls, [])
        self.assertIn("moved or uninstalled", message)

    def test_no_install_root_at_all_is_its_own_message(self):
        opened, message = open_directory(None, spawn=self._spawn)

        self.assertFalse(opened)
        self.assertEqual(self.calls, [])
        self.assertIn("does not know where", message)

    def test_a_file_is_not_a_folder(self):
        target = self.path / "game.exe"
        target.write_bytes(b"MZ")

        opened, _message = open_directory(target, spawn=self._spawn)

        self.assertFalse(opened)
        self.assertEqual(self.calls, [])

    def test_a_relative_path_is_resolved_before_it_is_handed_over(self):
        """The file manager does not inherit WinSteam's working directory."""
        nested = self.path / "Game"
        nested.mkdir()
        cwd = os.getcwd()
        os.chdir(self.path)
        self.addCleanup(os.chdir, cwd)

        open_directory(Path("Game"), spawn=self._spawn)

        self.assertEqual(self.calls[0][1], str(nested.resolve()))

    def test_an_opener_that_is_not_installed_is_skipped_without_running(self):
        with patch("winsteam_files.shutil.which", side_effect=lambda p: None if p == "xdg-open" else f"/usr/bin/{p}"):
            opened, _message = open_directory(self.path, spawn=self._spawn)

        self.assertTrue(opened)
        self.assertEqual([call[0] for call in self.calls], ["gio"])

    def test_the_spawned_process_outlives_the_launcher(self):
        """Otherwise closing WinSteam closes the file manager window with it."""
        with patch("winsteam_files.subprocess.Popen") as popen:
            from winsteam_files import _spawn

            _spawn(["xdg-open", str(self.path)])

        self.assertTrue(popen.call_args.kwargs["start_new_session"])
