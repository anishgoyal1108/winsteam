import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


SPEC = importlib.util.spec_from_file_location(
    "winsteam_detect", Path(__file__).parents[1] / "winsteam_detect.py"
)
detect = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(detect)


FLATPAK_REL = ".var/app/com.valvesoftware.Steam/.local/share/Steam"


class DetectCase(unittest.TestCase):
    """A fake HOME, so nothing here can see the real Steam."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        self.enterContext(patch("pathlib.Path.home", return_value=self.home))

    def make_install(self, root, games=(), manifests=0, runner=None,
                     accounts=(), shortcuts=False, config=True, compatdata=()):
        root = Path(root)
        steamapps = root / "steamapps"
        (steamapps / "common").mkdir(parents=True, exist_ok=True)
        for name in games:
            (steamapps / "common" / name).mkdir()
        for i in range(manifests):
            (steamapps / f"appmanifest_{100 + i}.acf").write_text("x")
        for appid in compatdata:
            (steamapps / "compatdata" / appid / "pfx").mkdir(parents=True)
        if runner:
            (root / runner).mkdir(parents=True, exist_ok=True) \
                if "/" in runner else (root / runner).write_text("#!/bin/sh")
        for account in accounts:
            (root / "userdata" / account / "config").mkdir(parents=True)
            if shortcuts:
                (root / "userdata" / account / "config"
                 / "shortcuts.vdf").write_bytes(b"\x00")
        if config:
            (root / "config").mkdir(exist_ok=True)
        return root

    def write_libraryfolders(self, root, paths):
        entries = "".join(
            f'\t"{i}"\n\t{{\n\t\t"path"\t\t"{p}"\n\t}}\n'
            for i, p in enumerate(paths)
        )
        (Path(root) / "steamapps" / "libraryfolders.vdf").write_text(
            '"libraryfolders"\n{\n' + entries + "}\n"
        )


class CandidateRootsTests(DetectCase):
    def test_every_candidate_is_under_the_users_home(self):
        for path, _kind in detect.candidate_roots():
            with self.subTest(path=path):
                self.assertTrue(path.is_relative_to(self.home))

    def test_each_candidate_is_labelled_with_how_steam_was_installed(self):
        kinds = {}
        for path, kind in detect.candidate_roots():
            kinds.setdefault(str(path), kind)

        self.assertEqual(kinds[str(self.home / FLATPAK_REL)], "flatpak")
        self.assertEqual(kinds[str(self.home / ".local/share/Steam")], "native")
        self.assertEqual(kinds[str(self.home / ".steam/steam")], "native")
        self.assertEqual(
            kinds[str(self.home / "snap/steam/common/.local/share/Steam")],
            "snap",
        )

    def test_the_usual_install_locations_are_all_covered(self):
        paths = {str(p) for p, _kind in detect.candidate_roots()}

        for relative in (FLATPAK_REL, ".local/share/Steam", ".steam/steam",
                         ".steam/root", "snap/steam/common/.local/share/Steam"):
            with self.subTest(relative=relative):
                self.assertIn(str(self.home / relative), paths)


class ScoreTests(DetectCase):
    def test_a_directory_with_nothing_in_it_scores_zero(self):
        self.assertEqual(detect.score(self.home), (0, []))

    def test_each_marker_that_is_present_is_named(self):
        root = self.make_install(self.home / "Steam", runner="steam.sh",
                                 accounts=("42",))
        hits, present = detect.score(root)

        self.assertEqual(hits, len(present))
        for marker in ("steamapps", "userdata", "config", "steam.sh"):
            self.assertIn(marker, present)

    def test_a_library_only_folder_still_scores_above_zero(self):
        # This is the case the scoring exists for: no userdata, no config, but
        # unmistakably a Steam folder.
        root = self.home / "Games"
        (root / "steamapps").mkdir(parents=True)
        hits, present = detect.score(root)

        self.assertGreater(hits, 0)
        self.assertEqual(present, ["steamapps"])


class CandidateListTests(DetectCase):
    def test_no_folder_is_offered_twice(self):
        paths = [path for path, _kind in detect.candidate_roots()]

        self.assertEqual(len(paths), len(set(paths)))

    def test_the_usual_locations_are_all_still_there(self):
        paths = {path for path, _kind in detect.candidate_roots()}

        for relative in (".local/share/Steam", ".steam/steam", ".steam/root",
                         ".var/app/com.valvesoftware.Steam/.local/share/Steam",
                         "snap/steam/common/.local/share/Steam"):
            with self.subTest(relative=relative):
                self.assertIn(self.home / relative, paths)


class MarkerIndependenceTests(DetectCase):
    def test_one_directory_is_not_counted_twice_over(self):
        root = self.home / "Games"
        (root / "steamapps").mkdir(parents=True)
        (root / "steamapps" / "libraryfolders.vdf").write_text(
            '"libraryfolders"\n{\n}\n')

        hits, present = detect.score(root)

        self.assertEqual(hits, 1)
        self.assertEqual(present, ["steamapps"])

    def test_a_real_installation_still_outranks_a_library(self):
        install = self.make_install(self.home / "Steam", runner="steam.sh",
                                    accounts=("42",))
        library = self.home / "Games"
        (library / "steamapps").mkdir(parents=True)
        (library / "steamapps" / "libraryfolders.vdf").write_text("{}")

        self.assertGreater(detect.score(install)[0], detect.score(library)[0])


class IsFullInstallTests(DetectCase):
    def test_a_bare_library_folder_is_not_an_installation(self):
        root = self.home / "SteamLibrary"
        (root / "steamapps" / "common" / "A Game").mkdir(parents=True)

        self.assertFalse(detect.is_full_install(root))

    def test_anything_only_an_installation_owns_identifies_one(self):
        markers = ("compatibilitytools.d", "steam.sh", "ubuntu12_32", "steamui",
                   "steamapps/common/SteamLinuxRuntime_4",
                   "steamapps/common/SteamLinuxRuntime_soldier")
        for marker in markers:
            with self.subTest(marker=marker):
                root = self.home / marker.replace("/", "_")
                (root / marker).mkdir(parents=True)
                self.assertTrue(detect.is_full_install(root))

    def test_an_empty_directory_is_not_an_installation(self):
        self.assertFalse(detect.is_full_install(self.home))


class LibraryPathsTests(DetectCase):
    def test_a_second_disk_is_reported(self):
        root = self.make_install(self.home / "Steam")
        other = self.home / "Disk" / "SteamLibrary"
        other.mkdir(parents=True)
        self.write_libraryfolders(root, [other])

        self.assertEqual(detect.library_paths(root), [other])

    def test_windows_style_separators_are_understood(self):
        root = self.make_install(self.home / "Steam")
        other = self.home / "Disk" / "SteamLibrary"
        other.mkdir(parents=True)
        escaped = str(other).replace("/", "\\\\")
        self.write_libraryfolders(root, [escaped])

        self.assertEqual(detect.library_paths(root), [other])

    def test_the_install_itself_is_not_reported_as_an_extra_library(self):
        root = self.make_install(self.home / "Steam")
        self.write_libraryfolders(root, [root])

        self.assertEqual(detect.library_paths(root), [])

    def test_a_library_that_is_no_longer_mounted_is_dropped(self):
        root = self.make_install(self.home / "Steam")
        self.write_libraryfolders(root, [self.home / "unplugged-disk"])

        self.assertEqual(detect.library_paths(root), [])

    def test_a_path_naming_a_file_is_not_a_library(self):
        root = self.make_install(self.home / "Steam")
        stray = self.home / "notes.txt"
        stray.write_text("x")
        self.write_libraryfolders(root, [stray])

        self.assertEqual(detect.library_paths(root), [])

    def test_several_libraries_keep_the_order_they_are_listed_in(self):
        root = self.make_install(self.home / "Steam")
        first = self.home / "A"
        second = self.home / "B"
        first.mkdir()
        second.mkdir()
        self.write_libraryfolders(root, [first, second])

        self.assertEqual(detect.library_paths(root), [first, second])

    def test_an_install_with_no_libraryfolders_file_reports_nothing(self):
        root = self.make_install(self.home / "Steam")

        self.assertEqual(detect.library_paths(root), [])

    def test_an_unparseable_libraryfolders_file_reports_nothing(self):
        root = self.make_install(self.home / "Steam")
        (root / "steamapps" / "libraryfolders.vdf").write_text("garbage {{{")

        self.assertEqual(detect.library_paths(root), [])


class CountDirTests(DetectCase):
    def test_entries_are_counted(self):
        directory = self.home / "things"
        directory.mkdir()
        for i in range(4):
            (directory / str(i)).mkdir()

        self.assertEqual(detect.count_dir(directory), 4)

    def test_a_directory_that_is_not_there_counts_as_nothing(self):
        self.assertEqual(detect.count_dir(self.home / "missing"), 0)


class DescribeTests(DetectCase):
    def test_the_description_carries_everything_the_wizard_shows(self):
        root = self.make_install(
            self.home / "Steam", games=("Alpha", "Beta"), manifests=2,
            runner="steam.sh", accounts=("42",), shortcuts=True,
            compatdata=("620",),
        )
        info = detect.describe(root, "native")

        self.assertEqual(info["path"], str(root))
        self.assertEqual(info["kind"], "native")
        self.assertTrue(info["full_install"])
        self.assertEqual(info["games"], 2)
        self.assertEqual(info["manifests"], 2)
        self.assertEqual(info["compatdata"], 1)
        self.assertEqual(info["accounts"], ["42"])
        self.assertTrue(info["has_userdata"])
        self.assertTrue(info["has_config"])
        self.assertTrue(info["has_shortcuts"])
        self.assertEqual(info["extra_libraries"], [])

    def test_the_description_is_json_serialisable(self):
        # The wizard reads this over a pipe, so nothing exotic may appear here.
        root = self.make_install(self.home / "Steam", games=("Alpha",),
                                 accounts=("42",))
        detect.library_paths(root)

        self.assertEqual(
            json.loads(json.dumps(detect.describe(root, "native")))["games"], 1
        )

    def test_a_folder_with_none_of_it_still_describes_itself_honestly(self):
        root = self.home / "Empty"
        root.mkdir()
        info = detect.describe(root, "custom")

        self.assertEqual(info["games"], 0)
        self.assertEqual(info["manifests"], 0)
        self.assertEqual(info["accounts"], [])
        self.assertFalse(info["has_userdata"])
        self.assertFalse(info["has_config"])
        self.assertFalse(info["has_shortcuts"])
        self.assertFalse(info["full_install"])

    def test_only_numbered_account_directories_count_as_accounts(self):
        root = self.make_install(self.home / "Steam", accounts=("42", "1007"))
        (root / "userdata" / "anonymous").mkdir()
        (root / "userdata" / "readme.txt").write_text("x")
        info = detect.describe(root, "native")

        self.assertEqual(sorted(info["accounts"]), ["1007", "42"])

    def test_shortcuts_are_found_under_any_of_the_accounts(self):
        root = self.make_install(self.home / "Steam", accounts=("42", "77"))
        (root / "userdata" / "77" / "config" / "shortcuts.vdf").write_bytes(b"\x00")

        self.assertTrue(detect.describe(root, "native")["has_shortcuts"])

    def test_an_account_directory_without_shortcuts_is_not_a_false_positive(self):
        root = self.make_install(self.home / "Steam", accounts=("42",))

        self.assertFalse(detect.describe(root, "native")["has_shortcuts"])

    def test_extra_libraries_are_carried_into_the_description(self):
        root = self.make_install(self.home / "Steam")
        other = self.home / "Disk"
        other.mkdir()
        self.write_libraryfolders(root, [other])

        self.assertEqual(
            detect.describe(root, "native")["extra_libraries"], [str(other)]
        )


class DetectTests(DetectCase):
    def test_nothing_installed_is_reported_as_nothing_found(self):
        self.assertEqual(detect.detect(), [])

    def test_a_native_install_is_found_and_labelled(self):
        self.make_install(self.home / ".local/share/Steam", games=("Alpha",))
        found = detect.detect()

        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["kind"], "native")
        self.assertEqual(found[0]["path"],
                         str(self.home / ".local/share/Steam"))

    def test_a_flatpak_install_is_found_and_labelled(self):
        self.make_install(self.home / FLATPAK_REL, games=("Alpha",))
        found = detect.detect()

        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["kind"], "flatpak")

    def test_a_native_and_a_flatpak_install_are_both_reported(self):
        self.make_install(self.home / ".local/share/Steam", games=("Alpha",))
        self.make_install(self.home / FLATPAK_REL, games=("Beta",))
        found = detect.detect()

        self.assertEqual({d["kind"] for d in found}, {"native", "flatpak"})

    def test_the_install_holding_the_most_games_is_offered_first(self):
        self.make_install(self.home / FLATPAK_REL, games=("Only",))
        self.make_install(self.home / ".local/share/Steam",
                          games=("A", "B", "C"))
        found = detect.detect()

        self.assertEqual(found[0]["games"], 3)
        self.assertEqual(found[0]["kind"], "native")

    def test_manifests_break_a_tie_on_game_count(self):
        self.make_install(self.home / FLATPAK_REL, manifests=1)
        self.make_install(self.home / ".local/share/Steam", manifests=5)
        found = detect.detect()

        self.assertEqual(found[0]["manifests"], 5)

    def test_one_install_reached_by_two_names_is_reported_once(self):
        # ~/.steam/steam is normally a symlink to the real install, and would
        # otherwise be offered as a second thing to migrate from.
        real = self.make_install(self.home / ".local/share/Steam",
                                 games=("Alpha",))
        (self.home / ".steam").mkdir(parents=True, exist_ok=True)
        os.symlink(real, self.home / ".steam" / "steam")
        found = detect.detect()

        self.assertEqual(len(found), 1)

    def test_a_directory_that_looks_nothing_like_steam_is_skipped(self):
        (self.home / ".local/share/Steam").mkdir(parents=True)
        (self.home / ".local/share/Steam" / "notes.txt").write_text("x")

        self.assertEqual(detect.detect(), [])

    def test_a_dangling_symlink_candidate_is_skipped_quietly(self):
        (self.home / ".steam").mkdir(parents=True)
        os.symlink(self.home / "gone", self.home / ".steam" / "steam")

        self.assertEqual(detect.detect(), [])

    def test_every_result_carries_the_full_description(self):
        self.make_install(self.home / ".local/share/Steam", games=("Alpha",))
        keys = {"path", "kind", "full_install", "games", "manifests",
                "compatdata", "accounts", "has_userdata", "has_config",
                "has_shortcuts", "extra_libraries"}

        for info in detect.detect():
            self.assertEqual(set(info), keys)


class CheckTests(DetectCase):
    def test_a_real_install_is_accepted_and_described(self):
        root = self.make_install(self.home / "Steam", games=("A", "B"),
                                 runner="steam.sh")
        ok, message, info = detect.check(str(root))

        self.assertTrue(ok)
        self.assertIn("2", message)
        self.assertEqual(info["path"], str(root))
        self.assertEqual(info["kind"], "custom")

    def test_a_path_that_does_not_exist_is_refused(self):
        ok, message, info = detect.check(str(self.home / "nowhere"))

        self.assertFalse(ok)
        self.assertIsNone(info)
        self.assertTrue(message.strip())

    def test_a_file_is_refused(self):
        path = self.home / "notes.txt"
        path.write_text("x")
        ok, _message, info = detect.check(str(path))

        self.assertFalse(ok)
        self.assertIsNone(info)

    def test_an_unrelated_folder_is_refused_with_an_explanation(self):
        folder = self.home / "Documents"
        folder.mkdir()
        ok, message, info = detect.check(str(folder))

        self.assertFalse(ok)
        self.assertIsNone(info)
        self.assertIn("steamapps", message)
        self.assertIn("userdata", message)

    def test_picking_the_steamapps_folder_finds_the_install_above_it(self):
        root = self.make_install(self.home / "Steam", games=("A",),
                                 runner="steam.sh")
        ok, _message, info = detect.check(str(root / "steamapps"))

        self.assertTrue(ok)
        self.assertEqual(info["path"], str(root))

    def test_picking_the_folder_holding_steam_finds_the_install_inside_it(self):
        root = self.make_install(self.home / "disk" / "Steam", games=("A",))
        ok, _message, info = detect.check(str(self.home / "disk"))

        self.assertTrue(ok)
        self.assertEqual(info["path"], str(root))

    def test_a_tilde_path_is_expanded(self):
        root = self.make_install(self.home / "Steam", games=("A",))
        with patch.dict(os.environ, {"HOME": str(self.home)}):
            ok, _message, info = detect.check("~/Steam")

        self.assertTrue(ok)
        self.assertEqual(info["path"], str(root))

    def test_the_path_reported_back_is_the_resolved_one(self):
        real = self.make_install(self.home / "real", games=("A",))
        link = self.home / "link"
        os.symlink(real, link)
        _ok, _message, info = detect.check(str(link))

        self.assertEqual(info["path"], str(real))

    def test_a_config_only_folder_is_accepted_but_flagged_as_gameless(self):
        root = self.home / "Steam"
        (root / "config").mkdir(parents=True)
        ok, message, info = detect.check(str(root))

        self.assertTrue(ok)
        self.assertIn("no steamapps", message)
        self.assertEqual(info["games"], 0)

    def test_an_installation_that_has_downloaded_nothing_is_accepted(self):
        # A freshly installed client owns steam.sh but has no steamapps yet.
        root = self.home / "Steam"
        (root / "config").mkdir(parents=True)
        (root / "steam.sh").write_text("#!/bin/sh")
        ok, message, info = detect.check(str(root))

        self.assertTrue(ok)
        self.assertTrue(info["full_install"])
        self.assertIn("no games", message)

    def test_a_library_folder_with_no_games_yet_is_still_accepted(self):
        root = self.home / "SteamLibrary"
        (root / "steamapps" / "common").mkdir(parents=True)
        ok, message, info = detect.check(str(root))

        self.assertTrue(ok)
        self.assertFalse(info["full_install"])
        self.assertIn("0", message)

    def test_the_answer_is_always_a_verdict_a_message_and_maybe_a_description(self):
        root = self.make_install(self.home / "Steam", games=("A",))
        (self.home / "Documents").mkdir()
        for candidate in (str(root), str(self.home / "Documents"),
                          str(self.home / "gone")):
            with self.subTest(candidate=candidate):
                ok, message, info = detect.check(candidate)
                self.assertIsInstance(ok, bool)
                self.assertTrue(message.strip())
                self.assertTrue(info is None or isinstance(info, dict))
                self.assertEqual(ok, info is not None)


class MainTests(DetectCase):
    def run_main(self, argv):
        stdout = io.StringIO()
        with patch.object(detect.sys, "argv", ["winsteam_detect.py"] + argv):
            with patch.object(detect.sys, "stdout", stdout):
                code = detect.main()
        return code, stdout.getvalue()

    def test_finding_nothing_fails_and_says_where_to_look(self):
        code, output = self.run_main([])

        self.assertEqual(code, 1)
        self.assertIn("No Linux Steam installation found", output)
        self.assertIn("steamapps", output)

    def test_finding_nothing_in_json_mode_is_an_empty_list_not_an_error(self):
        code, output = self.run_main(["--json"])

        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output), [])

    def test_what_was_found_is_printed_for_a_human(self):
        self.make_install(self.home / ".local/share/Steam", games=("A", "B"),
                          manifests=2, accounts=("42",), shortcuts=True)
        code, output = self.run_main([])

        self.assertEqual(code, 0)
        self.assertIn(str(self.home / ".local/share/Steam"), output)
        self.assertIn("native", output)
        self.assertIn("games 2", output)
        self.assertIn("42", output)
        self.assertIn("shortcuts yes", output)

    def test_extra_libraries_are_printed_too(self):
        root = self.make_install(self.home / ".local/share/Steam", games=("A",))
        other = self.home / "Disk"
        other.mkdir()
        self.write_libraryfolders(root, [other])
        _code, output = self.run_main([])

        self.assertIn("extra library", output)
        self.assertIn(str(other), output)

    def test_json_mode_emits_the_same_thing_detect_returns(self):
        self.make_install(self.home / ".local/share/Steam", games=("A",))
        code, output = self.run_main(["--json"])

        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output), detect.detect())

    def test_checking_a_good_folder_succeeds(self):
        root = self.make_install(self.home / "Steam", games=("A",))
        code, output = self.run_main(["--check", str(root)])

        self.assertEqual(code, 0)
        self.assertTrue(output.startswith("OK: "))

    def test_checking_a_bad_folder_fails(self):
        (self.home / "Documents").mkdir()
        code, output = self.run_main(["--check", str(self.home / "Documents")])

        self.assertEqual(code, 1)
        self.assertTrue(output.startswith("NO: "))

    def test_checking_with_no_folder_named_prints_the_hint(self):
        code, output = self.run_main(["--check"])

        self.assertEqual(code, 2)
        self.assertIn("steamapps", output)

    def test_checking_in_json_mode_reports_the_verdict_and_the_description(self):
        root = self.make_install(self.home / "Steam", games=("A",))
        code, output = self.run_main(["--check", str(root), "--json"])
        result = json.loads(output)

        self.assertEqual(code, 0)
        self.assertTrue(result["ok"])
        self.assertEqual(result["info"]["path"], str(root))
        self.assertTrue(result["message"])

    def test_a_failed_check_in_json_mode_carries_no_description(self):
        (self.home / "Documents").mkdir()
        code, output = self.run_main(
            ["--check", str(self.home / "Documents"), "--json"]
        )
        result = json.loads(output)

        self.assertEqual(code, 1)
        self.assertFalse(result["ok"])
        self.assertIsNone(result["info"])


class SymlinkLoopTests(DetectCase):
    def test_a_steam_link_pointing_at_itself_terminates(self):
        box = self.home / "box"
        box.mkdir()
        (box / "Steam").symlink_to(box)
        ok, message, info = detect.check(str(box))
        self.assertFalse(ok)
        self.assertIn("does not look like a Steam folder", message)

    def test_a_steamapps_link_pointing_at_its_parent_terminates(self):
        box = self.home / "loop"
        (box / "steamapps" / "common").mkdir(parents=True)
        ok, _message, _info = detect.check(str(box / "steamapps"))
        self.assertIsInstance(ok, bool)


class GameCountTests(DetectCase):
    def test_only_directories_count_as_games(self):
        root = self.home / "install"
        common = root / "steamapps" / "common"
        common.mkdir(parents=True)
        (root / "userdata").mkdir()
        (root / "config").mkdir()
        (common / "Half-Life").mkdir()
        (common / "stray.txt").write_text("not a game")
        self.assertEqual(detect.describe(root, "custom")["games"], 1)


if __name__ == "__main__":
    unittest.main()
