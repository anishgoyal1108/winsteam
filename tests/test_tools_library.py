"""The Linux-only tools library: winsteam/tools_library.py, its command, the
two places that work out where it is, the piece of run-winsteam-safe.sh that
runs it, and the three places that must never offer it to the Windows client.

Nothing here starts a Steam client. The wrapper's piece is cut out of the
real file, so a change to it is what gets tested.
"""

import errno
import io
import os
import re
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import winsteam.env
import winsteam_tools_library as cli
from winsteam import detect, tools_library

ROOT = Path(__file__).resolve().parents[1]

LIST = (
    '"libraryfolders"\n{\n'
    '\t"0"\n\t{\n'
    '\t\t"path"\t\t"%s"\n'
    '\t\t"label"\t\t""\n'
    '\t\t"contentid"\t\t"1426717532402651362"\n'
    '\t\t"totalsize"\t\t"0"\n'
    '\t\t"apps"\n\t\t{\n'
    '\t\t\t"70"\t\t"589603955"\n'
    '\t\t\t"2805730"\t\t"1273068242"\n'
    '\t\t}\n'
    '\t}\n'
    '}\n'
)


def write_manifest(steamapps, appid, installdir):
    steamapps.mkdir(parents=True, exist_ok=True)
    path = steamapps / f"appmanifest_{appid}.acf"
    path.write_text('"AppState"\n{\n'
                    f'\t"appid"\t\t"{appid}"\n'
                    f'\t"name"\t\t"{installdir}"\n'
                    '\t"StateFlags"\t\t"4"\n'
                    f'\t"installdir"\t\t"{installdir}"\n}}\n')
    return path


def make_app(steamapps, appid, installdir, tool):
    tree = steamapps / "common" / installdir
    tree.mkdir(parents=True)
    (tree / ("proton" if tool else "game.exe")).write_text("x")
    if tool:
        (tree / "toolmanifest.vdf").write_text('"manifest"\n{\n}\n')
    return write_manifest(steamapps, appid, installdir)


class LibraryCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.root = self.base / "share" / "Steam"
        self.apps = self.root / "steamapps"
        self.tools = self.base / "share" / "SteamLinuxTools"
        self.main = self.apps / "libraryfolders.vdf"
        self.second = self.root / "config" / "libraryfolders.vdf"
        make_app(self.apps, "2805730", "Proton 9.0 (Beta)", tool=True)
        make_app(self.apps, "70", "Half-Life", tool=False)
        self.second.parent.mkdir(parents=True)
        self.main.write_text(LIST % self.root)
        self.second.write_text(LIST % self.root)

    def move(self, libraries=None, tools=None):
        return tools_library.move_tools(
            self.root, libraries or [self.root], tools or self.tools)

    def folders(self, list_file):
        return tools_library.listed_folders(list_file.read_text())


class MoveTests(LibraryCase):
    def test_a_tool_and_its_manifest_leave_the_shared_library(self):
        done, left = self.move()

        self.assertEqual(left, [])
        self.assertFalse((self.apps / "appmanifest_2805730.acf").exists())
        self.assertFalse((self.apps / "common" / "Proton 9.0 (Beta)").exists())
        there = self.tools / "steamapps"
        self.assertTrue((there / "appmanifest_2805730.acf").is_file())
        self.assertEqual(
            (there / "common" / "Proton 9.0 (Beta)" / "proton").read_text(), "x")
        self.assertIn("moved Proton 9.0 (Beta) (appmanifest_2805730.acf)",
                      done[-1])

    def test_a_game_stays_where_it_is(self):
        self.move()

        self.assertTrue((self.apps / "appmanifest_70.acf").is_file())
        self.assertTrue((self.apps / "common" / "Half-Life" / "game.exe").is_file())
        self.assertEqual(
            sorted(p.name for p in (self.tools / "steamapps").glob("*.acf")),
            ["appmanifest_2805730.acf"])

    def test_the_folder_is_added_to_both_of_the_linux_clients_lists(self):
        self.move()

        inner = (self.tools / "libraryfolder.vdf").read_text()
        contentid = re.search(r'"contentid"\s+"(\d+)"', inner).group(1)
        self.assertNotEqual(contentid, "0")
        for list_file in (self.main, self.second):
            self.assertEqual(self.folders(list_file), [
                (0, str(self.root), "1426717532402651362"),
                (1, str(self.tools), contentid),
            ])

    def test_the_rest_of_a_list_is_left_byte_for_byte(self):
        before = self.main.read_text()

        self.move()

        after = self.main.read_text()
        self.assertTrue(after.startswith(before[:-2]))
        self.assertTrue(after.endswith("\t}\n}\n"))
        self.assertEqual(after.count("{"), after.count("}"))

    def test_the_folder_carries_the_marker_that_keeps_it_from_windows(self):
        self.assertFalse(tools_library.is_tools_library(self.tools))

        self.move()

        self.assertTrue(tools_library.is_tools_library(self.tools))
        self.assertIn("Do not add", (self.tools / tools_library.MARKER).read_text())

    def test_nothing_to_move_makes_no_library(self):
        (self.apps / "appmanifest_2805730.acf").unlink()
        before = self.main.read_text()

        self.assertEqual(self.move(), ([], []))

        self.assertFalse(self.tools.exists())
        self.assertEqual(self.main.read_text(), before)

    def test_a_second_run_does_nothing(self):
        self.move()
        lists = (self.main.read_text(), self.second.read_text())

        self.assertEqual(self.move(), ([], []))

        self.assertEqual((self.main.read_text(), self.second.read_text()), lists)

    def test_a_tool_installed_later_joins_the_library_that_is_there(self):
        self.move()
        lists = (self.main.read_text(), self.second.read_text())
        inner = (self.tools / "libraryfolder.vdf").read_text()
        make_app(self.apps, "4183110", "SteamLinuxRuntime_4", tool=True)

        done, left = self.move()

        self.assertEqual(left, [])
        self.assertEqual(len(done), 1)
        self.assertTrue((self.tools / "steamapps" / "common"
                         / "SteamLinuxRuntime_4" / "toolmanifest.vdf").is_file())
        self.assertEqual((self.main.read_text(), self.second.read_text()), lists)
        self.assertEqual((self.tools / "libraryfolder.vdf").read_text(), inner)

    def test_a_move_interrupted_between_its_renames_is_finished(self):
        (self.tools / "steamapps" / "common").mkdir(parents=True)
        os.rename(self.apps / "common" / "Proton 9.0 (Beta)",
                  self.tools / "steamapps" / "common" / "Proton 9.0 (Beta)")

        done, left = self.move()

        self.assertEqual(left, [])
        self.assertFalse((self.apps / "appmanifest_2805730.acf").exists())
        self.assertTrue((self.tools / "steamapps" / "appmanifest_2805730.acf").is_file())
        self.assertEqual(len(self.folders(self.main)), 2)

    def test_a_manifest_with_no_directory_anywhere_is_not_a_tool(self):
        __import__("shutil").rmtree(self.apps / "common" / "Proton 9.0 (Beta)")

        self.assertEqual(self.move(), ([], []))
        self.assertTrue((self.apps / "appmanifest_2805730.acf").is_file())

    def test_a_tool_already_in_the_library_is_not_overwritten(self):
        self.move()
        make_app(self.apps, "2805730", "Proton 9.0 (Beta)", tool=True)
        (self.apps / "common" / "Proton 9.0 (Beta)" / "proton").write_text("new")

        done, left = self.move()

        self.assertEqual(done, [])
        self.assertIn("already has one", left[0])
        self.assertEqual((self.apps / "common" / "Proton 9.0 (Beta)"
                          / "proton").read_text(), "new")
        self.assertEqual((self.tools / "steamapps" / "common"
                          / "Proton 9.0 (Beta)" / "proton").read_text(), "x")

    def test_a_manifest_in_the_way_is_not_overwritten(self):
        there = self.tools / "steamapps"
        there.mkdir(parents=True)
        (there / "appmanifest_2805730.acf").write_text("the one already there\n")

        done, left = self.move()

        self.assertIn("already has one", left[0])
        self.assertEqual((there / "appmanifest_2805730.acf").read_text(),
                         "the one already there\n")
        self.assertTrue((self.apps / "appmanifest_2805730.acf").is_file())
        self.assertTrue((self.apps / "common" / "Proton 9.0 (Beta)"
                         / "toolmanifest.vdf").is_file())

    def test_a_directory_in_the_way_is_not_merged_into(self):
        (self.tools / "steamapps" / "common" / "Proton 9.0 (Beta)").mkdir(
            parents=True)

        done, left = self.move()

        self.assertIn("already has one", left[0])
        self.assertTrue((self.apps / "appmanifest_2805730.acf").is_file())
        self.assertTrue((self.apps / "common" / "Proton 9.0 (Beta)"
                         / "toolmanifest.vdf").is_file())

    def test_without_the_linux_clients_list_nothing_is_moved(self):
        self.main.unlink()

        with self.assertRaises(tools_library.ToolsLibraryError) as raised:
            self.move()

        self.assertIn("has not run", str(raised.exception))
        self.assertTrue((self.apps / "common" / "Proton 9.0 (Beta)").is_dir())
        self.assertFalse(self.tools.exists())

    def test_a_list_that_is_not_one_is_left_alone(self):
        self.main.write_text("not a list\n")

        with self.assertRaises(tools_library.ToolsLibraryError):
            self.move()

        self.assertEqual(self.main.read_text(), "not a list\n")
        self.assertTrue((self.apps / "appmanifest_2805730.acf").is_file())

    def test_a_client_that_keeps_one_list_gets_one(self):
        self.second.unlink()

        done, left = self.move()

        self.assertEqual(left, [])
        self.assertFalse(self.second.exists())
        self.assertEqual(len(self.folders(self.main)), 2)

    def test_the_folders_own_contentid_is_the_one_listed(self):
        self.tools.mkdir(parents=True)
        (self.tools / "libraryfolder.vdf").write_text(
            '"libraryfolder"\n{\n\t"contentid"\t\t"424242"\n\t"label"\t\t""\n}\n')

        self.move()

        self.assertEqual(self.folders(self.main)[1], (1, str(self.tools), "424242"))
        self.assertEqual(self.folders(self.second)[1][2], "424242")

    def test_a_listed_folder_that_lost_its_file_gets_the_listed_contentid(self):
        self.move()
        listed = self.folders(self.main)[1][2]
        (self.tools / "libraryfolder.vdf").unlink()
        make_app(self.apps, "4183110", "SteamLinuxRuntime_4", tool=True)

        self.move()

        self.assertIn(f'"{listed}"', (self.tools / "libraryfolder.vdf").read_text())
        self.assertEqual(len(self.folders(self.main)), 2)

    def test_the_new_folder_takes_the_number_after_the_highest(self):
        text = self.main.read_text()
        third = text[text.index('\t"0"'):text.rindex("}")].replace(
            '\t"0"', '\t"2"', 1).replace(str(self.root), "/somewhere/else")
        self.main.write_text(text[:text.rindex("}")] + third + "}\n")

        self.move()

        self.assertEqual([i for i, _p, _c in self.folders(self.main)], [0, 2, 3])
        self.assertEqual(self.folders(self.main)[2][1], str(self.tools))

    def test_a_path_reached_through_a_link_is_the_same_folder(self):
        self.move()
        link = self.base / "link"
        link.symlink_to(self.tools)
        make_app(self.apps, "4183110", "SteamLinuxRuntime_4", tool=True)

        self.move(tools=link)

        self.assertEqual(len(self.folders(self.main)), 2)

    def test_the_tools_library_among_the_libraries_is_reported(self):
        self.move()
        make_app(self.tools / "steamapps", "1", "Proton 1", tool=True)

        done, left = self.move(libraries=[self.root, self.tools])

        self.assertEqual(done, [])
        self.assertIn("take it out", left[0])
        self.assertTrue((self.tools / "steamapps" / "appmanifest_1.acf").is_file())

    def test_a_tool_in_another_library_is_moved_too(self):
        other = self.base / "disk2" / "SteamLibrary"
        make_app(other / "steamapps", "1628350", "SteamLinuxRuntime_sniper",
                 tool=True)

        done, left = self.move(libraries=[self.root, other])

        self.assertEqual(left, [])
        self.assertTrue((self.tools / "steamapps" / "common"
                         / "SteamLinuxRuntime_sniper").is_dir())
        self.assertFalse((other / "steamapps" / "appmanifest_1628350.acf").exists())

    def test_a_tool_on_another_filesystem_stays_and_is_named(self):
        real = os.rename

        def rename(src, dst):
            if "Proton 9.0" in str(src):
                raise OSError(errno.EXDEV, "Invalid cross-device link")
            return real(src, dst)

        with patch.object(tools_library.os, "rename", rename):
            done, left = self.move()

        self.assertIn("another filesystem", left[0])
        self.assertTrue((self.apps / "appmanifest_2805730.acf").is_file())
        self.assertTrue((self.apps / "common" / "Proton 9.0 (Beta)").is_dir())

    def test_any_other_failure_is_reported_and_the_rest_still_moves(self):
        make_app(self.apps, "4183110", "SteamLinuxRuntime_4", tool=True)
        real = os.rename

        def rename(src, dst):
            if "Proton 9.0" in str(src):
                raise PermissionError(errno.EACCES, "Permission denied")
            return real(src, dst)

        with patch.object(tools_library.os, "rename", rename):
            done, left = self.move()

        self.assertIn("Permission denied", left[0])
        self.assertIn("Proton 9.0 (Beta)", left[0])
        self.assertTrue(any("SteamLinuxRuntime_4" in line for line in done))


class ExposedTests(LibraryCase):
    def exposed(self):
        return [d for _m, d in
                tools_library.exposed_tools(self.apps, self.tools)]

    def test_only_a_directory_with_a_tool_manifest_is_a_tool(self):
        make_app(self.apps, "228980", "Steamworks Shared", tool=False)

        self.assertEqual(self.exposed(), ["Proton 9.0 (Beta)"])

    def test_an_install_directory_that_leaves_the_library_is_ignored(self):
        outside = self.base / "share" / "elsewhere"
        outside.mkdir()
        (outside / "toolmanifest.vdf").write_text("x")
        write_manifest(self.apps, "5", "../../../elsewhere")
        self.assertTrue((self.apps / "common" / "../../../elsewhere"
                         / "toolmanifest.vdf").is_file())
        # ".." is steamapps itself, "." is common: both made to look a tool.
        (self.apps / "toolmanifest.vdf").write_text("x")
        (self.apps / "common" / "toolmanifest.vdf").write_text("x")
        write_manifest(self.apps, "6", "..")
        write_manifest(self.apps, "8", ".")
        write_manifest(self.apps, "7", "")

        self.assertEqual(self.exposed(), ["Proton 9.0 (Beta)"])

    def test_an_unreadable_manifest_is_passed_over(self):
        (self.apps / "appmanifest_999.acf").mkdir()

        self.assertEqual(self.exposed(), ["Proton 9.0 (Beta)"])

    def test_the_default_folder_is_beside_the_steam_folder(self):
        self.assertEqual(tools_library.default_dir(self.root), self.tools)

    def test_the_client_probe(self):
        # Only "no match" means not running: pgrep's usage (2) and fatal (3)
        # exits are a probe that did not answer. The client asked about is
        # this user's: another user's Linux Steam is not in the way.
        for code, expected in ((0, True), (1, False), (2, True), (3, True)):
            with self.subTest(code=code):
                with patch.object(tools_library.subprocess, "run",
                                  return_value=SimpleNamespace(returncode=code)) as run:
                    self.assertIs(tools_library.linux_steam_running(), expected)
                self.assertEqual(run.call_args.args[0],
                                 ["pgrep", "-u", str(os.getuid()), "-x", "steam"])
        with patch.object(tools_library.subprocess, "run",
                          side_effect=OSError("no pgrep")):
            self.assertTrue(tools_library.linux_steam_running())

    def test_a_probe_that_does_not_answer_reads_as_a_running_client(self):
        # A pgrep that would answer "not running", but only after the probe
        # has stopped waiting: only the time limit can give True here.
        bin_dir = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, bin_dir, True)
        pgrep = bin_dir / "pgrep"
        pgrep.write_text("#!/usr/bin/env python3\nimport sys, time\n"
                         "time.sleep(5)\nsys.exit(1)\n")
        pgrep.chmod(0o755)
        path = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
        with patch.dict(os.environ, PATH=path), \
                patch.object(tools_library, "PROBE_SECONDS", 0.5):
            started = time.monotonic()
            running = tools_library.linux_steam_running()
            waited = time.monotonic() - started

        self.assertTrue(running)
        self.assertLess(waited, 3)


class CommandTests(LibraryCase):
    def run_main(self, command, *, tools="default", linux=False, windows=False,
                 libraries=None):
        fake = SimpleNamespace(
            steam_root=self.root,
            library_roots=libraries or [self.root],
            tools_library_dir=self.tools if tools == "default" else tools)
        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(cli, "env", fake),
            patch.object(cli.tools_library, "linux_steam_running",
                         return_value=linux),
            patch.object(cli, "steam_client_running", return_value=windows),
            patch("sys.stdout", out),
            patch("sys.stderr", err),
        ):
            code = cli.main(["winsteam_tools_library.py"] + command)
        self.err = err.getvalue()
        return code, out.getvalue()

    def moved(self):
        return not (self.apps / "appmanifest_2805730.acf").exists()

    def test_move_moves_and_says_what(self):
        code, out = self.run_main(["move"])

        self.assertEqual(code, 0)
        self.assertTrue(self.moved())
        self.assertIn("made the tools library", out)
        self.assertIn("moved Proton 9.0 (Beta)", out)
        self.assertNotIn("LEFT", out)

    def test_switched_off_it_moves_nothing(self):
        code, out = self.run_main(["move"], tools=None)

        self.assertEqual(code, 0)
        self.assertIn("off", out)
        self.assertFalse(self.moved())
        self.assertFalse(self.tools.exists())

    def test_nothing_moves_under_a_running_linux_client(self):
        code, out = self.run_main(["move"], linux=True)

        self.assertEqual(code, 3)
        self.assertIn("Linux Steam client is running", out)
        self.assertFalse(self.moved())
        self.assertFalse(self.tools.exists())

    def test_nothing_moves_under_a_running_windows_client(self):
        code, out = self.run_main(["move"], windows=True)

        self.assertEqual(code, 3)
        self.assertIn("Windows Steam client is running", out)
        self.assertFalse(self.moved())

    def test_with_nothing_exposed_it_is_silent_whatever_runs(self):
        self.run_main(["move"])

        self.assertEqual(self.run_main(["move"], linux=True, windows=True),
                         (0, ""))

    def test_what_was_left_is_said_and_is_a_failure(self):
        (self.tools / "steamapps" / "common" / "Proton 9.0 (Beta)").mkdir(
            parents=True)

        code, out = self.run_main(["move"])

        self.assertEqual(code, 1)
        self.assertIn("LEFT: Proton 9.0 (Beta)", out)

    def test_a_library_that_cannot_be_made_is_said_not_raised(self):
        self.main.unlink()

        code, out = self.run_main(["move"])

        self.assertEqual(code, 1)
        self.assertIn("not moved:", out)
        self.assertIn("has not run", out)

    def test_status_names_what_is_exposed_and_moves_nothing(self):
        code, out = self.run_main(["status"])

        self.assertEqual(code, 0)
        self.assertIn(f"tools library: {self.tools} (not made yet)", out)
        self.assertIn("exposed to the Windows client: Proton 9.0 (Beta)", out)
        self.assertFalse(self.moved())

    def test_status_after_a_move(self):
        self.run_main(["move"])

        code, out = self.run_main(["status"])

        self.assertIn(f"tools library: {self.tools}\n", out)
        self.assertIn("in it: Proton 9.0 (Beta)", out)
        self.assertIn("exposed to the Windows client: nothing", out)

    # The Windows client's staging of an app in the tools library.
    def stage(self, kind, appid, root=None):
        staged = (root or self.apps) / kind / appid
        staged.mkdir(parents=True)
        (staged / "chunk").write_text("partial")
        return staged

    def test_staging_of_a_tool_moved_earlier_is_removed(self):
        self.run_main(["move"])
        downloading = self.stage("downloading", "2805730")
        temp = self.stage("temp", "2805730")
        game = self.stage("downloading", "70")       # a game's: not touched
        other = self.stage("temp", "4000")

        code, out = self.run_main(["move"])

        self.assertEqual(code, 0, out)
        self.assertFalse(downloading.exists())
        self.assertFalse(temp.exists())
        self.assertTrue(game.exists())
        self.assertTrue(other.exists())
        self.assertIn("removed the Windows client's staging of 2805730", out)
        self.assertIn(str(downloading), out)
        self.assertIn(str(temp), out)

    def test_staging_of_a_tool_moved_now_is_removed_with_it(self):
        downloading = self.stage("downloading", "2805730")

        code, out = self.run_main(["move"])

        self.assertEqual(code, 0, out)
        self.assertTrue(self.moved())
        self.assertFalse(downloading.exists())

    def test_staging_in_any_library_the_client_is_given(self):
        self.run_main(["move"])
        other = self.base / "games" / "SteamLibrary"
        staged = self.stage("downloading", "2805730", other / "steamapps")

        self.run_main(["move"], libraries=[self.root, other])

        self.assertFalse(staged.exists())

    def test_no_staging_is_removed_while_a_client_runs(self):
        self.run_main(["move"])
        staged = self.stage("downloading", "2805730")
        for running in ({"linux": True}, {"windows": True}):
            with self.subTest(running=running):
                code, _out = self.run_main(["move"], **running)

                self.assertEqual(code, 3)
                self.assertTrue(staged.exists())

    def test_a_linked_staging_directory_is_not_followed(self):
        self.run_main(["move"])
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "keep").write_text("x")
        (self.apps / "downloading").mkdir()
        (self.apps / "downloading" / "2805730").symlink_to(elsewhere)

        self.assertEqual(self.run_main(["move"]), (0, ""))
        self.assertTrue((elsewhere / "keep").exists())

    def test_staging_that_cannot_be_removed_is_said_and_a_failure(self):
        self.run_main(["move"])
        staged = self.stage("downloading", "2805730")
        staged.parent.chmod(0o500)
        self.addCleanup(staged.parent.chmod, 0o700)

        code, out = self.run_main(["move"])

        self.assertEqual(code, 1)
        self.assertIn(f"LEFT: {staged}", out)

    def test_a_manifest_with_no_app_id_in_its_name_names_no_staging(self):
        self.run_main(["move"])
        game = self.stage("downloading", "70")
        for name in ("appmanifest_.acf", "appmanifest_...acf"):
            (self.tools / "steamapps" / name).write_text("")

        code, _out = self.run_main(["move"])

        self.assertEqual(code, 0)
        self.assertTrue(game.exists())
        self.assertTrue((self.apps / "appmanifest_70.acf").exists())

    def test_status_names_the_staging_and_removes_nothing(self):
        self.run_main(["move"])
        staged = self.stage("temp", "2805730")

        code, out = self.run_main(["status"])

        self.assertEqual(code, 0)
        self.assertIn(f"the Windows client's staging of apps in it: {staged}",
                      out)
        self.assertTrue(staged.exists())

    def test_no_command_is_status(self):
        self.assertEqual(self.run_main([]), self.run_main(["status"]))

    def test_an_unknown_command_is_refused(self):
        code, out = self.run_main(["delete"])

        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("winsteam_tools_library.py move", self.err)
        self.assertFalse(self.moved())


def build_env(home, **variables):
    environment = {"HOME": str(home)}
    environment.update(variables)
    with patch.dict(os.environ, environment, clear=True):
        resolved = winsteam.env.Env()
        resolved._resolve()
        return resolved


class WhereTests(LibraryCase):
    """The folder as winsteam/env.py and winsteam-env.sh each work it out."""

    def shell(self, text, **variables):
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("WINSTEAM_")}
        environment.update({
            "HOME": str(self.base / "user"),
            "XDG_DATA_HOME": str(self.base / "user" / "share"),
            "WINSTEAM_HOME": str(ROOT),
            "WINSTEAM_CONFIG": str(self.base / "config"),
            "WINSTEAM_STATE": str(self.base / "state"),
            "WINSTEAM_CACHE": str(self.base / "cache"),
            "WINSTEAM_STEAM_ROOT": str(self.root),
            "WINSTEAM_FLATPAK": "0",
            "WINSTEAM_COMPAT_INDEX_URL": "off",
        })
        environment.update(variables)
        result = subprocess.run(
            ["sh", "-c", f'. "{ROOT}/winsteam-env.sh" && {text}'],
            capture_output=True, text=True, timeout=30, env=environment)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def python(self, **variables):
        return build_env(self.base / "user",
                         WINSTEAM_CONFIG=str(self.base / "config"),
                         WINSTEAM_STATE=str(self.base / "state"),
                         WINSTEAM_STEAM_ROOT=str(self.root),
                         WINSTEAM_FLATPAK="0", **variables)

    def test_by_default_it_is_beside_the_steam_folder_in_both(self):
        self.assertEqual(
            self.shell('printf %s "$WINSTEAM_TOOLS_LIBRARY_DIR"'),
            str(self.tools))
        self.assertEqual(self.python().tools_library_dir, self.tools)

    def test_off_is_nowhere_in_both(self):
        self.assertEqual(
            self.shell('printf "[%s]" "$WINSTEAM_TOOLS_LIBRARY_DIR"',
                       WINSTEAM_TOOLS_LIBRARY="off"), "[]")
        self.assertIsNone(self.python(WINSTEAM_TOOLS_LIBRARY="off").tools_library_dir)

    def test_a_named_folder_is_used_in_both(self):
        named = str(self.base / "elsewhere")

        self.assertEqual(
            self.shell('printf %s "$WINSTEAM_TOOLS_LIBRARY_DIR"',
                       WINSTEAM_TOOLS_LIBRARY=named), named)
        self.assertEqual(
            self.python(WINSTEAM_TOOLS_LIBRARY=named).tools_library_dir,
            Path(named))

    def test_a_directory_inherited_from_a_parent_is_worked_out_again(self):
        self.assertEqual(
            self.shell('printf %s "$WINSTEAM_TOOLS_LIBRARY_DIR"',
                       WINSTEAM_TOOLS_LIBRARY_DIR="/from/a/parent"),
            str(self.tools))

    def test_the_runtime_is_found_in_the_tools_library_once_moved(self):
        name = self.shell('printf %s "$WINSTEAM_RUNTIME_NAME"')
        shared = self.apps / "common" / name
        moved = self.tools / "steamapps" / "common" / name
        ask = 'printf %s "$WINSTEAM_LIBRARY_RUNTIME_DIR"'

        self.assertEqual(self.shell(ask), str(shared))
        self.assertEqual(self.python().library_runtime_dir, shared)

        moved.mkdir(parents=True)
        self.assertEqual(self.shell(ask), str(moved))
        self.assertEqual(self.python().library_runtime_dir, moved)
        self.assertEqual(self.shell(ask, WINSTEAM_TOOLS_LIBRARY="off"),
                         str(shared))
        self.assertEqual(
            self.python(WINSTEAM_TOOLS_LIBRARY="off").library_runtime_dir,
            shared)

        shared.mkdir(parents=True)
        self.assertEqual(self.shell(ask), str(shared))
        self.assertEqual(self.python().library_runtime_dir, shared)


class NeverTheWindowsClientsTests(LibraryCase):
    """Three places list libraries for the Windows client. None may name
    the tools library, or the move would be for nothing."""

    def setUp(self):
        super().setUp()
        tools_library.move_tools(self.root, [self.root], self.tools)
        self.other = self.base / "disk2" / "SteamLibrary"
        (self.other / "steamapps").mkdir(parents=True)

    def test_the_wizard_is_not_offered_it(self):
        text = self.main.read_text()
        self.main.write_text(text[:text.rindex("}")] + tools_library._entry(
            2, self.other, "7") + "}\n")

        self.assertEqual(detect.library_paths(self.root), [self.other])

    def test_the_library_list_of_the_scripts_leaves_it_out(self):
        result = subprocess.run(
            ["sh", "-c", f'. "{ROOT}/winsteam-env.sh" && winsteam_library_list'],
            capture_output=True, text=True, timeout=30,
            env={**{k: v for k, v in os.environ.items()
                    if not k.startswith("WINSTEAM_")},
                 "HOME": str(self.base / "user"),
                 "WINSTEAM_HOME": str(ROOT),
                 "WINSTEAM_CONFIG": str(self.base / "config"),
                 "WINSTEAM_STATE": str(self.base / "state"),
                 "WINSTEAM_CACHE": str(self.base / "cache"),
                 "WINSTEAM_STEAM_ROOT": str(self.root),
                 "WINSTEAM_FLATPAK": "0",
                 "WINSTEAM_COMPAT_INDEX_URL": "off",
                 "WINSTEAM_LIBRARIES": f"{self.tools}:{self.other}"})

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split("\n"),
                         [str(self.root), str(self.other), ""])

    def test_the_launchers_libraries_leave_it_out(self):
        resolved = build_env(
            self.base / "user",
            WINSTEAM_CONFIG=str(self.base / "config"),
            WINSTEAM_STATE=str(self.base / "state"),
            WINSTEAM_STEAM_ROOT=str(self.root), WINSTEAM_FLATPAK="0",
            WINSTEAM_LIBRARIES=f"{self.tools}:{self.other}")

        self.assertEqual(resolved.library_roots, [self.root, self.other])


SCRIPT = (ROOT / "run-winsteam-safe.sh").read_text()
HOOK = re.search(
    r'^if ! client_running && \[ -n "\$\{WINSTEAM_TOOLS_LIBRARY_DIR:-\}" \]; then$'
    r'.*?^fi$', SCRIPT, re.M | re.S)


class WrapperHookTests(unittest.TestCase):
    """The piece of run-winsteam-safe.sh that runs the move."""

    def setUp(self):
        self.assertIsNotNone(
            HOOK, "run-winsteam-safe.sh no longer runs the tools library move")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)

    def hook(self, helper, running, where="/some/where"):
        (self.home / "winsteam_tools_library.py").write_text(helper)
        script = (f"client_running() {{ return {0 if running else 1}; }}\n"
                  + HOOK.group(0) + "\necho after")
        return subprocess.run(
            ["sh", "-c", script], capture_output=True, text=True, timeout=30,
            env={"PATH": os.environ["PATH"], "WINSTEAM_HOME": str(self.home),
                 "WINSTEAM_TOOLS_LIBRARY_DIR": where})

    def test_the_move_runs_before_a_start_and_its_lines_are_labelled(self):
        result = self.hook('import sys\nprint("moved", sys.argv[1])\n',
                           running=False)

        self.assertEqual(result.stdout,
                         "tools library: moved move\nafter\n")

    def test_it_does_not_run_under_a_client_that_is_already_up(self):
        result = self.hook('print("ran")\n', running=True)

        self.assertEqual(result.stdout, "after\n")

    def test_it_does_not_run_when_switched_off(self):
        result = self.hook('print("ran")\n', running=False, where="")

        self.assertEqual(result.stdout, "after\n")

    def test_a_failing_move_is_shown_and_never_stops_the_start(self):
        result = self.hook(
            'import sys\nprint("LEFT: x")\nsys.stderr.write("boom\\n")\n'
            'sys.exit(1)\n', running=False)

        self.assertEqual(result.returncode, 0)
        lines = result.stdout.splitlines()
        self.assertEqual(sorted(lines[:2]),
                         ["tools library: LEFT: x", "tools library: boom"])
        self.assertEqual(lines[2:], ["after"])

    def test_the_move_comes_after_the_guard_and_before_the_client(self):
        guard = SCRIPT.index('if pgrep -u "$(id -u)" -x steam >/dev/null 2>&1; then')
        start = SCRIPT.index("echo \"client_args=")

        self.assertLess(guard, HOOK.start())
        self.assertLess(HOOK.start(), start)


class PackagedTests(unittest.TestCase):
    def test_the_package_installs_the_command_the_wrapper_runs(self):
        text = (ROOT / "PKGBUILD").read_text()
        block = re.search(r"local _modules=\(\n(.*?)\n\s*\)", text, re.S)

        self.assertIn("winsteam_tools_library.py", block.group(1).split())
        self.assertTrue(os.access(ROOT / "winsteam_tools_library.py", os.X_OK))


class SummaryTests(LibraryCase):
    """The line Settings shows."""

    def test_moved_tools_are_counted_where_they_are(self):
        self.move()
        self.assertEqual(
            tools_library.summary(self.tools, [self.root]),
            f"1 in {self.tools}, where only Linux Steam sees them")

    def test_tools_still_exposed_are_said(self):
        self.move()
        make_app(self.apps, "1493710", "Proton - Experimental", tool=True)
        make_app(self.apps, "1628350", "SteamLinuxRuntime_sniper", tool=True)
        self.assertEqual(
            tools_library.summary(self.tools, [self.root]),
            f"1 in {self.tools}, where only Linux Steam sees them; 2 still in "
            "the shared library, moved at the next start of Windows Steam")

    def test_every_library_given_is_asked(self):
        other = self.base / "disk2" / "SteamLibrary"
        make_app(other / "steamapps", "1493710", "Proton - Experimental", tool=True)
        self.assertIn("2 still in the shared library",
                      tools_library.summary(self.tools, [self.root, other]))

    def test_a_game_is_not_a_tool(self):
        self.move()
        (self.tools / "steamapps" / "common" / "stray").mkdir()
        self.assertTrue(tools_library.summary(self.tools, [self.root]).startswith("1 in "))
        self.assertEqual(tools_library.tools_in(self.tools), ["Proton 9.0 (Beta)"])

    def test_switched_off_says_what_that_means(self):
        self.assertEqual(
            tools_library.summary(None, [self.root]),
            "left in the shared library (WINSTEAM_TOOLS_LIBRARY=off): Windows "
            "Steam can remove or half-update them")


if __name__ == "__main__":
    unittest.main()
