import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication
import winsteam.games as games_module


def _patched_libraries(paths):
    """Patch the live env.libraries property for the with-block."""
    from unittest.mock import PropertyMock

    from winsteam.env import Env

    return patch.object(Env, "libraries", new_callable=PropertyMock,
                        return_value=list(paths))


import winsteam_launcher as launcher


MANIFEST = (
    '"AppState"\n'
    "{{\n"
    '\t"appid"\t\t"{appid}"\n'
    '\t"name"\t\t"{name}"\n'
    '\t"installdir"\t\t"{installdir}"\n'
    '\t"StateFlags"\t\t"{flags}"\n'
    "}}\n"
)


def write_manifest(library, appid, name, installdir, flags=4):
    library.mkdir(parents=True, exist_ok=True)
    (library / f"appmanifest_{appid}.acf").write_text(
        MANIFEST.format(appid=appid, name=name, installdir=installdir, flags=flags)
    )


def make_tree(library, installdir, files=("game.exe",)):
    tree = library / "common" / installdir
    tree.mkdir(parents=True, exist_ok=True)
    for name in files:
        target = tree / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"MZ")
    return tree


class ConfRoundTripTests(unittest.TestCase):
    """The config file is edited line-wise, so a save has to leave everything
    it does not own -- comments, blank lines, foreign keys -- untouched."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, True))
        self.path = self.dir / "games.conf"

    def test_missing_file_reads_as_empty_and_is_created_on_save(self):
        conf = launcher.GamesConf(self.path)

        self.assertEqual(conf.sections(), {})
        self.assertIsNone(conf.get("123"))

        conf.put("123", {"NAME": "Alpha"})
        conf.save()
        self.assertTrue(self.path.exists())
        self.assertEqual(launcher.GamesConf(self.path).get("123")["NAME"], "Alpha")

    def test_sections_span_from_their_header_to_the_next_one(self):
        self.path.write_text(
            "# hand written\n"
            "[123]\n"
            "NAME=Alpha\n"
            "\n"
            "[456]\n"
            "NAME=Beta\n"
        )
        conf = launcher.GamesConf(self.path)

        self.assertEqual(set(conf.sections()), {"123", "456"})
        self.assertEqual(conf.sections()["123"], (1, 4))
        self.assertEqual(conf.sections()["456"], (4, 6))

    def test_a_non_numeric_header_terminates_the_previous_section(self):
        self.path.write_text("[123]\nNAME=Alpha\n[defaults]\nNAME=Wrong\n")
        conf = launcher.GamesConf(self.path)

        self.assertEqual(set(conf.sections()), {"123"})
        self.assertEqual(conf.get("123"), {"NAME": "Alpha"})

    def test_unknown_appid_has_no_values(self):
        self.path.write_text("[123]\nNAME=Alpha\n")

        self.assertIsNone(launcher.GamesConf(self.path).get("999"))

    def test_keys_outside_the_known_set_are_ignored_but_preserved(self):
        self.path.write_text(
            "[123]\n"
            "NAME=Alpha\n"
            "FUTUREKEY=keep me\n"
            "lowercase=keep me too\n"
        )
        conf = launcher.GamesConf(self.path)

        self.assertEqual(conf.get("123"), {"NAME": "Alpha"})

        conf.put("123", {"NAME": "Renamed", "ENV": "A=1"})
        conf.save()
        text = self.path.read_text()

        self.assertIn("FUTUREKEY=keep me", text)
        self.assertIn("lowercase=keep me too", text)
        self.assertIn("NAME=Renamed", text)
        self.assertNotIn("NAME=Alpha", text)

    def test_comments_and_neighbouring_sections_survive_an_edit(self):
        self.path.write_text(
            "# top of file\n"
            "[123]\n"
            "# why this game is special\n"
            "NAME=Alpha\n"
            "ENV=OLD=1\n"
            "\n"
            "[456]\n"
            "NAME=Beta\n"
            "ENV=KEEP=1\n"
        )
        conf = launcher.GamesConf(self.path)
        conf.put("123", {"NAME": "Alpha", "ENV": "NEW=2"})
        conf.save()

        text = self.path.read_text()
        self.assertIn("# top of file", text)
        self.assertIn("# why this game is special", text)
        self.assertEqual(launcher.GamesConf(self.path).get("456"),
                         {"NAME": "Beta", "ENV": "KEEP=1"})
        self.assertEqual(launcher.GamesConf(self.path).get("123")["ENV"], "NEW=2")

    def test_a_new_section_is_appended_without_disturbing_the_old_ones(self):
        self.path.write_text("[123]\nNAME=Alpha\n")
        conf = launcher.GamesConf(self.path)

        conf.put("456", {"NAME": "Beta", "ARGS": "-novid"})
        conf.save()

        reloaded = launcher.GamesConf(self.path)
        self.assertEqual(reloaded.get("123"), {"NAME": "Alpha"})
        self.assertEqual(reloaded.get("456")["NAME"], "Beta")
        self.assertEqual(reloaded.get("456")["ARGS"], "-novid")

    def test_a_key_absent_from_the_section_is_added_to_it(self):
        self.path.write_text("[123]\nNAME=Alpha\n\n[456]\nNAME=Beta\n")
        conf = launcher.GamesConf(self.path)

        conf.put("123", {"NAME": "Alpha", "ARGS": "-novid", "GPU": "card0"})
        conf.save()

        reloaded = launcher.GamesConf(self.path)
        self.assertEqual(reloaded.get("123")["ARGS"], "-novid")
        self.assertEqual(reloaded.get("123")["GPU"], "card0")
        # The added lines belong to [123], not to the section after it.
        self.assertEqual(reloaded.get("456"), {"NAME": "Beta"})

    def test_values_survive_a_save_load_save_cycle_unchanged(self):
        awkward = {
            "NAME": 'Grüße "quoted" & <friends>',
            "ENV": "DXVK_HDR=1 MANGOHUD=1",
            "HDR": "DP-1,HDMI-A-1",
            "GAMEMODE": "1",
            "ARGS": "-novid -applaunch \"my game\"",
            "PRELAUNCH": "./run.sh 'a b'",
            "POSTLAUNCH": "",
            "GPU": "card0",
            "RENDERER": "dxvk",
            "UIMODE": "bigpicture",
        }
        conf = launcher.GamesConf(self.path)
        conf.put("123", awkward)
        conf.save()
        first_text = self.path.read_text()

        reloaded = launcher.GamesConf(self.path)
        stored = reloaded.get("123")
        for key, value in awkward.items():
            if value == "":
                continue
            with self.subTest(key=key):
                self.assertEqual(stored[key], value)

        # Saving the same values again must be a no-op on disk, otherwise the
        # file grows or reshuffles every time a game is opened and saved.
        reloaded.put("123", awkward)
        reloaded.save()
        self.assertEqual(self.path.read_text(), first_text)

    def test_a_very_long_value_is_stored_verbatim(self):
        value = "-arg " * 4000
        conf = launcher.GamesConf(self.path)
        conf.put("123", {"ARGS": value})
        conf.save()

        self.assertEqual(launcher.GamesConf(self.path).get("123")["ARGS"], value)

    def test_repeated_key_lines_read_back_the_value_that_was_written(self):
        self.path.write_text("[123]\nENV=FIRST=1\nENV=SECOND=1\n")
        conf = launcher.GamesConf(self.path)

        conf.put("123", {"ENV": "THIRD=1"})
        conf.save()

        self.assertEqual(launcher.GamesConf(self.path).get("123")["ENV"], "THIRD=1")

    def test_save_keeps_a_backup_of_the_previous_contents(self):
        self.path.write_text("[123]\nNAME=Alpha\n")
        conf = launcher.GamesConf(self.path)
        conf.put("123", {"NAME": "Beta"})

        conf.save()

        backup = self.path.with_suffix(".conf.bak")
        self.assertEqual(backup.read_text(), "[123]\nNAME=Alpha\n")

    def test_save_reports_failure_when_the_file_cannot_be_written(self):
        blocked = self.dir / "blocked"
        blocked.mkdir()
        blocked.chmod(0o500)
        self.addCleanup(blocked.chmod, 0o755)
        conf = launcher.GamesConf(blocked / "games.conf")
        conf.put("123", {"NAME": "Alpha"})

        with self.assertRaises(OSError):
            conf.save()

    def test_save_ends_the_file_with_exactly_one_newline(self):
        conf = launcher.GamesConf(self.path)
        conf.put("123", {"NAME": "Alpha"})
        conf.save()

        text = self.path.read_text()
        self.assertTrue(text.endswith("\n"))
        self.assertFalse(text.endswith("\n\n"))


class DuplicateSectionTests(unittest.TestCase):
    """winsteam-game.sh reads the first block for an appid, so this must too."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, True))
        self.path = self.dir / "games.conf"

    def test_the_first_block_for_an_appid_is_the_one_read(self):
        self.path.write_text(
            "[220]\nNAME=First\nARGS=-first\n\n[220]\nNAME=Second\n")

        self.assertEqual(launcher.GamesConf(self.path).get("220")["NAME"], "First")

    def test_the_first_block_for_an_appid_is_the_one_written(self):
        self.path.write_text(
            "[220]\nNAME=First\n\n[220]\nNAME=Second\n")
        conf = launcher.GamesConf(self.path)

        conf.put("220", {"NAME": "Edited"})
        conf.save()

        text = self.path.read_text()
        self.assertIn("NAME=Edited", text)
        self.assertIn("NAME=Second", text)
        self.assertEqual(launcher.GamesConf(self.path).get("220")["NAME"], "Edited")

    def test_a_foreign_section_between_two_blocks_is_not_swallowed(self):
        self.path.write_text(
            "[220]\nNAME=First\n\n[global]\nX=1\n\n[220]\nNAME=Second\n")

        sections = launcher.GamesConf(self.path).sections()

        start, end = sections["220"]
        self.assertEqual(start, 0)
        self.assertLess(end, 4)


class RepeatedKeyTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, True))
        self.path = self.dir / "games.conf"

    def test_a_saved_section_does_not_keep_saying_two_things_at_once(self):
        self.path.write_text(
            "[123]\nENV=FIRST=1\nARGS=-a\nENV=SECOND=1\n")
        conf = launcher.GamesConf(self.path)

        conf.put("123", {"ENV": "THIRD=1", "ARGS": "-a"})
        conf.save()

        text = self.path.read_text()
        self.assertEqual(text.count("ENV="), 1)
        self.assertIn("ENV=THIRD=1", text)
        self.assertIn("ARGS=-a", text)

    def test_lines_that_are_not_settings_are_still_left_alone(self):
        self.path.write_text(
            "[123]\n# a note\nENV=FIRST=1\n\nENV=SECOND=1\nOTHER=keep\n")
        conf = launcher.GamesConf(self.path)

        conf.put("123", {"ENV": "THIRD=1"})
        conf.save()

        text = self.path.read_text()
        self.assertIn("# a note", text)
        self.assertIn("OTHER=keep", text)
        self.assertEqual(text.count("ENV="), 1)


class LibraryScanTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, True))
        self.library = self.dir / "steamapps"

    def test_manifest_name_and_install_directory_are_read(self):
        write_manifest(self.library, "220", "Half-Life 2", "Half-Life 2")

        with _patched_libraries([self.library]):
            games = games_module.installed_games()

        self.assertEqual(games, {"220": ("Half-Life 2", "Half-Life 2")})

    def test_a_manifest_without_a_name_falls_back_to_its_appid(self):
        (self.library).mkdir(parents=True)
        (self.library / "appmanifest_770.acf").write_text(
            '"AppState"\n{\n\t"installdir"\t\t"Thing"\n}\n'
        )

        with _patched_libraries([self.library]):
            games = games_module.installed_games()

        self.assertEqual(games, {"770": ("770", "Thing")})

    def test_compat_tools_and_shared_redistributables_are_not_games(self):
        write_manifest(self.library, "1", "Proton 9.0", "Proton 9.0")
        make_tree(self.library, "Proton 9.0", ["toolmanifest.vdf"])
        write_manifest(self.library, "228980", "Steamworks Common",
                       "Steamworks Shared")
        write_manifest(self.library, "220", "Half-Life 2", "Half-Life 2")

        with _patched_libraries([self.library]):
            games = games_module.installed_games()

        self.assertEqual(set(games), {"220"})

    def test_a_tool_with_no_toolmanifest_is_still_not_a_game(self):
        # Proton Experimental and the soldier runtime ship no toolmanifest.vdf
        # anywhere in their trees, so the on-disk check cannot see them. The
        # client's own appinfo type can.
        write_manifest(self.library, "1493710", "Proton Experimental",
                       "Proton - Experimental")
        make_tree(self.library, "Proton - Experimental", ["files/bin/wine"])
        write_manifest(self.library, "220", "Half-Life 2", "Half-Life 2")
        metadata = {
            "1493710": {"name": "Proton Experimental", "type": "tool"},
            "220": {"name": "Half-Life 2", "type": "game"},
        }

        with _patched_libraries([self.library]):
            games = games_module.installed_games(metadata)

        self.assertEqual(set(games), {"220"})

    def test_an_app_steam_never_named_is_titled_from_the_appinfo_cache(self):
        # Steam installs before it has the store metadata and leaves the
        # placeholder in the manifest forever, so RimWorld sat in the list as
        # "appid_294100".
        write_manifest(self.library, "294100", "appid_294100", "RimWorld")
        metadata = {"294100": {"name": "RimWorld", "type": "game"}}

        with _patched_libraries([self.library]):
            games = games_module.installed_games(metadata)

        self.assertEqual(games, {"294100": ("RimWorld", "RimWorld")})

    def test_a_real_title_is_never_replaced_by_the_cached_one(self):
        write_manifest(self.library, "220", "Half-Life 2", "Half-Life 2")
        metadata = {"220": {"name": "Half-Life 2 (cached)", "type": "game"}}

        with _patched_libraries([self.library]):
            games = games_module.installed_games(metadata)

        self.assertEqual(games["220"][0], "Half-Life 2")

    def test_a_placeholder_name_with_no_cache_entry_falls_back_to_the_appid(self):
        write_manifest(self.library, "294100", "appid_294100", "RimWorld")

        with _patched_libraries([self.library]):
            games = games_module.installed_games({})

        self.assertEqual(games, {"294100": ("appid_294100", "RimWorld")})

    def test_owned_games_leave_out_tools_and_other_non_games(self):
        metadata = {
            "220": {"name": "Half-Life 2", "type": "game"},
            "1493710": {"name": "Proton Experimental", "type": "tool"},
            "431960": {"name": "Wallpaper Engine", "type": "application"},
        }

        self.assertEqual(games_module.owned_games(metadata),
                         {"220": "Half-Life 2"})

    def test_an_installed_application_stays_in_the_library(self):
        # Wallpaper Engine is type "application", not "game". It is installed
        # and launchable, so the type filter must not reach for it.
        write_manifest(self.library, "431960", "Wallpaper Engine",
                       "wallpaper_engine")
        metadata = {"431960": {"name": "Wallpaper Engine",
                               "type": "application"}}

        with _patched_libraries([self.library]):
            games = games_module.installed_games(metadata)

        self.assertEqual(set(games), {"431960"})

    def test_unicode_and_punctuation_in_a_title_survive_the_scan(self):
        write_manifest(self.library, "391540", "UNDERTALE — あ", "Undertale")

        with _patched_libraries([self.library]):
            games = games_module.installed_games()

        self.assertEqual(games["391540"][0], "UNDERTALE — あ")

    def test_the_same_game_in_two_libraries_yields_one_entry(self):
        second = self.dir / "other" / "steamapps"
        write_manifest(self.library, "220", "Half-Life 2", "Half-Life 2")
        write_manifest(second, "220", "Half-Life 2", "Half-Life 2")

        with _patched_libraries([self.library, second]):
            games = games_module.installed_games()

        self.assertEqual(len(games), 1)

    def test_no_libraries_means_no_games_rather_than_an_error(self):
        with _patched_libraries([]):
            self.assertEqual(games_module.installed_games(), {})

    def test_owned_games_keep_only_entries_that_carry_a_name(self):
        metadata = {
            "220": {"name": "Half-Life 2", "release_date": 100},
            "440": {"release_date": 200},
            "480": {"name": ""},
        }

        self.assertEqual(games_module.owned_games(metadata), {"220": "Half-Life 2"})

    def test_the_library_is_read_from_the_metadata_it_is_given(self):
        # No hidden fetch: every caller already holds steam_game_metadata().
        for read in (games_module.all_games, games_module.owned_games):
            with self.subTest(read=read.__name__), \
                    patch.object(games_module, "steam_game_metadata",
                                 side_effect=AssertionError("fetched")):
                with self.assertRaises(TypeError):
                    read()

    def test_installed_entries_win_over_the_owned_library(self):
        write_manifest(self.library, "220", "Half-Life 2", "Half-Life 2")
        metadata = {
            "220": {"name": "Half-Life 2 (owned)"},
            "440": {"name": "Team Fortress 2"},
        }

        with _patched_libraries([self.library]):
            games = launcher.all_games(metadata)

        # The installed entry carries the install directory every state check
        # needs, so it must not be replaced by the name-only owned entry.
        self.assertEqual(games["220"], ("Half-Life 2", "Half-Life 2"))
        self.assertEqual(games["440"], ("Team Fortress 2", ""))

    def test_an_unreadable_appinfo_cache_leaves_the_installed_games_alone(self):
        import winsteam.appinfo

        write_manifest(self.library, "220", "Half-Life 2", "Half-Life 2")

        with (
            _patched_libraries([self.library]),
            patch.object(games_module, "steam_client_roots", return_value=(self.dir,)),
            patch.object(winsteam.appinfo, "load_appinfo",
                         side_effect=OSError("appinfo.vdf is unreadable")),
        ):
            # A broken cache costs the not-installed half of the library and
            # nothing else: the manifests still describe what is on disk.
            self.assertEqual(launcher.steam_game_metadata(), {})
            self.assertEqual(launcher.all_games(launcher.steam_game_metadata()),
                             {"220": ("Half-Life 2", "Half-Life 2")})

    def test_release_dates_are_merged_across_steam_installations(self):
        import winsteam.appinfo

        first = SimpleNamespace(metadata=lambda types=(): {"220": {"name": "HL2"}})
        second = SimpleNamespace(
            metadata=lambda types=(): {"220": {"name": "HL2", "release_date": 42}}
        )
        with (
            patch.object(games_module, "steam_client_roots",
                         return_value=(self.dir / "a", self.dir / "b")),
            patch.object(winsteam.appinfo, "load_appinfo",
                         side_effect=[first, second]),
        ):
            metadata = launcher.steam_game_metadata()

        self.assertEqual(metadata["220"]["release_date"], 42)

    def test_depot_platforms_are_merged_across_steam_installations(self):
        import winsteam.appinfo

        def client(**apps):
            return SimpleNamespace(metadata=lambda types=(): {
                appid: dict(values) for appid, values in apps.items()})

        linux, windows = {"105602": ("linux",)}, {"105601": ("windows",)}
        first = client(a={"name": "A"}, b={"name": "B", "depots": windows},
                       c={"name": "C"})
        second = client(a={"name": "A", "depots": linux},
                        b={"name": "B", "depots": linux},
                        c={"name": "C"}, d={"name": "D", "depots": linux})
        with (
            patch.object(games_module, "steam_client_roots",
                         return_value=(self.dir / "a", self.dir / "b")),
            patch.object(winsteam.appinfo, "load_appinfo",
                         side_effect=[first, second]),
        ):
            metadata = launcher.steam_game_metadata()

        # A client that has not fetched an app's depots yet has none to
        # give; the first client that has them is the one believed.
        self.assertEqual(metadata["a"]["depots"], linux)
        self.assertEqual(metadata["b"]["depots"], windows)
        self.assertNotIn("depots", metadata["c"])
        self.assertEqual(metadata["d"]["depots"], linux)

    def test_the_whole_library_is_named_from_a_cache_of_shards(self):
        # The client of 2026-11-26 keeps its app cache as a directory of
        # shards. Read as the single file it replaced, the cache was "not
        # there", and the launcher listed the installed games and no others.
        from tests.test_appinfo import game
        from tests.test_appinfo_shards import Shard, depot

        portal = game("Portal 2")
        portal["depots"] = {"621": depot("windows"), "622": depot("linux")}
        shards = [
            Shard(0).app(220, game("Half-Life 2")).app(620, portal),
            Shard(1).app(1493710, game("Proton Experimental", "Tool")),
            Shard(2),
        ]
        cache = self.dir / "appcache" / "appinfo"
        cache.mkdir(parents=True)
        for number, shard in enumerate(shards):
            (cache / f"appinfo_{number:02x}.vdf").write_bytes(shard.to_bytes())
        write_manifest(self.library, "220", "appid_220", "Half-Life 2")
        write_manifest(self.library, "1493710", "Proton Experimental",
                       "Proton - Experimental")

        with (
            _patched_libraries([self.library]),
            patch.object(games_module, "steam_client_roots",
                         return_value=(self.dir,)),
        ):
            metadata = launcher.steam_game_metadata()
            games = launcher.all_games(metadata)

        # The installed game gets its title, the tool is dropped by its
        # type, and the game that is owned and not installed is listed.
        self.assertEqual(games, {"220": ("Half-Life 2", "Half-Life 2"),
                                 "620": ("Portal 2", "")})
        self.assertEqual(metadata["620"]["depots"],
                         {"621": ("windows",), "622": ("linux",)})

    def test_a_steam_install_with_no_cache_contributes_nothing(self):
        import winsteam.appinfo

        with (
            patch.object(games_module, "steam_client_roots",
                         return_value=(self.dir,)),
            patch.object(winsteam.appinfo, "load_appinfo", return_value=None),
        ):
            self.assertEqual(launcher.steam_game_metadata(), {})

    def test_client_roots_are_deduplicated_and_skip_a_missing_steam(self):
        prefix_steam = self.dir / "pfx-steam"
        with patch.object(
            games_module, "env",
            SimpleNamespace(steam_dir=prefix_steam, steam_root=None),
        ):
            self.assertEqual(games_module.steam_client_roots(), (prefix_steam,))

        with patch.object(
            games_module, "env",
            SimpleNamespace(steam_dir=prefix_steam, steam_root=prefix_steam),
        ):
            self.assertEqual(games_module.steam_client_roots(), (prefix_steam,))


class InstallTreeTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, True))
        self.library = self.dir / "steamapps"

    def test_a_game_that_was_never_installed_is_missing(self):
        with _patched_libraries([self.library]):
            self.assertEqual(games_module.install_state(""), "missing")
            self.assertEqual(games_module.install_state("Nowhere"), "missing")

    def test_a_windows_build_in_the_second_library_makes_the_game_ready(self):
        linux_lib = self.dir / "a" / "steamapps"
        windows_lib = self.dir / "b" / "steamapps"
        make_tree(linux_lib, "Undertale", ["UNDERTALE"])
        make_tree(windows_lib, "Undertale", ["UNDERTALE.exe"])

        with _patched_libraries([linux_lib, windows_lib]):
            self.assertEqual(games_module.install_state("Undertale"), "ready")

    def test_an_installed_tree_with_no_windows_executable_needs_updating(self):
        make_tree(self.library, "Undertale", ["UNDERTALE", "data.win"])

        with _patched_libraries([self.library]):
            self.assertEqual(games_module.install_state("Undertale"), "needs-update")

    def test_a_deeply_nested_tree_does_not_hide_the_executable_beside_it(self):
        make_tree(self.library, "Game", ["a/b/c/d/e/f/readme.txt",
                                         "zz/game.exe"])

        with _patched_libraries([self.library]):
            self.assertEqual(games_module.install_state("Game"), "ready")

    def test_an_executable_in_a_subdirectory_still_counts(self):
        make_tree(self.library, "Game", ["bin/win64/game.exe"])

        with _patched_libraries([self.library]):
            self.assertEqual(games_module.install_state("Game"), "ready")

    def test_an_uppercase_extension_is_recognised(self):
        make_tree(self.library, "Game", ["GAME.EXE"])

        with _patched_libraries([self.library]):
            self.assertEqual(games_module.install_state("Game"), "ready")

    def test_the_install_root_prefers_the_tree_holding_the_windows_build(self):
        linux_lib = self.dir / "a" / "steamapps"
        windows_lib = self.dir / "b" / "steamapps"
        make_tree(linux_lib, "Undertale", ["UNDERTALE"])
        windows_tree = make_tree(windows_lib, "Undertale", ["UNDERTALE.exe"])

        with _patched_libraries([linux_lib, windows_lib]):
            self.assertEqual(launcher.game_install_root("Undertale"), windows_tree)

    def test_the_install_root_falls_back_to_the_only_tree_there_is(self):
        tree = make_tree(self.library, "Undertale", ["UNDERTALE"])

        with _patched_libraries([self.library]):
            self.assertEqual(launcher.game_install_root("Undertale"), tree)

    def test_there_is_no_install_root_for_a_game_that_is_not_installed(self):
        with _patched_libraries([self.library]):
            self.assertIsNone(launcher.game_install_root("Absent"))

    def test_an_unfinished_download_is_not_ready_despite_a_stray_executable(self):
        write_manifest(self.library, "220", "Half-Life 2", "Half-Life 2", flags=2)
        make_tree(self.library, "Half-Life 2", ["hl2.exe"])

        with _patched_libraries([self.library]):
            self.assertEqual(games_module.install_state("Half-Life 2"), "needs-update")

    def test_a_manifest_without_state_flags_falls_back_to_the_tree(self):
        (self.library).mkdir(parents=True)
        (self.library / "appmanifest_220.acf").write_text(
            '"AppState"\n{\n\t"installdir"\t\t"Half-Life 2"\n}\n'
        )
        make_tree(self.library, "Half-Life 2", ["hl2.exe"])

        with _patched_libraries([self.library]):
            self.assertEqual(games_module.install_state("Half-Life 2"), "ready")

    def test_manifest_state_is_only_read_for_the_matching_install_directory(self):
        write_manifest(self.library, "220", "Half-Life 2", "Half-Life 2", flags=2)
        write_manifest(self.library, "440", "Team Fortress 2", "Team Fortress 2")
        make_tree(self.library, "Team Fortress 2", ["tf2.exe"])

        with _patched_libraries([self.library]):
            self.assertEqual(games_module.install_state("Team Fortress 2"), "ready")

    def test_an_unreadable_manifest_does_not_stop_the_state_check(self):
        write_manifest(self.library, "220", "Half-Life 2", "Half-Life 2")
        # A directory where a manifest should be: reading it raises, and the
        # scan has to carry on to the manifest that does describe this game.
        (self.library / "appmanifest_999.acf").mkdir()
        make_tree(self.library, "Half-Life 2", ["hl2.exe"])

        with _patched_libraries([self.library]):
            self.assertEqual(games_module.install_state("Half-Life 2"), "ready")


class InstallStateNameTests(unittest.TestCase):
    """The install states and the no-Windows-build sentinel cross module
    boundaries by name, not as string literals each side spells."""

    def test_the_states_are_the_values_of_their_type(self):
        from typing import get_args

        names = (games_module.READY, games_module.NEEDS_UPDATE,
                 games_module.MISSING)
        self.assertEqual(get_args(games_module.InstallState), names)
        # The values winsteam-game.sh, the harness and the tests read.
        self.assertEqual(names, ("ready", "needs-update", "missing"))

    def test_no_state_is_compared_as_a_bare_string(self):
        import ast

        spelled = {"ready", "needs-update", "missing", "no-windows-build"}
        root = Path(__file__).parents[1]
        for name in ("winsteam/games.py", "winsteam_launcher.py",
                     "overlay-harness.py"):
            tree = ast.parse((root / name).read_text())
            bare = [
                (node.lineno, operand.value)
                for node in ast.walk(tree) if isinstance(node, ast.Compare)
                for operand in (node.left, *node.comparators)
                if isinstance(operand, ast.Constant) and operand.value in spelled
            ]
            with self.subTest(file=name):
                self.assertEqual(bare, [])

    def test_the_warnings_follow_the_state_they_are_given(self):
        for state, needs, gone in (
            (games_module.READY, False, False),
            (games_module.NEEDS_UPDATE, True, False),
            (games_module.MISSING, False, True),
        ):
            window = SimpleNamespace(game_metadata={}, _show_warnings=Mock())
            with self.subTest(state=state), \
                    patch.object(launcher, "install_verdict", return_value=(
                        state, games_module.REASON_NEW_BUILD)):
                launcher.Launcher.check_warnings(window, "220", "Half-Life 2", "")
                self.assertEqual((window._needs_update, window._not_installed),
                                 (needs, gone))
                self.assertEqual(window._update_reason,
                                 games_module.REASON_NEW_BUILD if needs else "")


class EnvironmentIssuesTests(unittest.TestCase):
    def test_a_validation_pass_reads_no_config_file(self):
        window = SimpleNamespace(
            renderer=SimpleNamespace(currentData=lambda: "dxvk"),
            _auto_renderer="", current="220",
            _environment_entries=lambda: [],
            _game_gpu_vendor=lambda: "nvidia",
            _sandbox_environment=lambda: None,
            _installed_layers=lambda: None,
            _game_gpu_profile=lambda: None,
            _game_environment_syntax_issues=lambda: [],
        )
        with patch.object(launcher, "read_config") as read:
            self.assertEqual(launcher.Launcher.environment_issues(window), [])

        read.assert_not_called()


class LastPlayedTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, True))

    def write_localconfig(self, root, entries):
        path = root / "userdata" / "1234" / "config" / "localconfig.vdf"
        path.parent.mkdir(parents=True, exist_ok=True)
        body = "".join(
            f'\t\t\t\t\t"{appid}"\n'
            "\t\t\t\t\t{\n"
            f'\t\t\t\t\t\t"LastPlayed"\t"{stamp}"\n'
            "\t\t\t\t\t}\n"
            for appid, stamp in entries.items()
        )
        path.write_text(
            '"UserLocalConfigStore"\n{\n'
            '\t"Software"\n\t{\n\t\t"Valve"\n\t\t{\n'
            '\t\t\t"Steam"\n\t\t\t{\n\t\t\t\t"apps"\n\t\t\t\t{\n'
            f"{body}"
            "\t\t\t\t}\n\t\t\t}\n\t\t}\n\t}\n}\n"
        )
        return path

    def test_a_missing_localconfig_is_not_an_error(self):
        self.assertEqual(
            games_module._localconfig_last_played(self.dir / "nope.vdf"), {}
        )

    def test_timestamps_outside_the_apps_block_are_ignored(self):
        path = self.dir / "localconfig.vdf"
        path.write_text(
            '"UserLocalConfigStore"\n{\n'
            '\t"news"\n\t{\n\t\t"4242"\n\t\t{\n'
            '\t\t\t"LastPlayed"\t"999"\n\t\t}\n\t}\n'
            '\t"apps"\n\t{\n\t\t"220"\n\t\t{\n'
            '\t\t\t"LastPlayed"\t"1111"\n\t\t}\n\t}\n'
            "}\n"
        )

        self.assertEqual(games_module._localconfig_last_played(path), {"220": 1111})

    def test_timestamps_after_the_apps_block_are_ignored(self):
        path = self.dir / "localconfig.vdf"
        path.write_text(
            '"UserLocalConfigStore"\n{\n'
            '\t"apps"\n\t{\n\t\t"220"\n\t\t{\n'
            '\t\t\t"LastPlayed"\t"1111"\n\t\t}\n\t}\n'
            '\t"news"\n\t{\n\t\t"4242"\n\t\t{\n'
            '\t\t\t"LastPlayed"\t"999"\n\t\t}\n\t}\n'
            "}\n"
        )

        self.assertEqual(games_module._localconfig_last_played(path), {"220": 1111})

    def test_an_entry_of_the_map_that_is_no_app_lends_nothing_to_the_one_before(self):
        # Leaving an app's own block ends it, not only the next app's key.
        path = self.dir / "localconfig.vdf"
        path.write_text(
            '"UserLocalConfigStore"\n{\n'
            '\t"apps"\n\t{\n\t\t"220"\n\t\t{\n'
            '\t\t\t"LastPlayed"\t"1111"\n\t\t}\n'
            '\t\t"BadgeData"\n\t\t{\n'
            '\t\t\t"LastPlayed"\t"5"\n\t\t}\n\t}\n'
            "}\n"
        )

        self.assertEqual(games_module._localconfig_last_played(path), {"220": 1111})

    def test_a_nested_block_in_an_app_entry_keeps_its_timestamp(self):
        # The client sorts "cloud" and friends ahead of LastPlayed, and a
        # sub-block can hold numeric keys of its own (playtime by day).
        path = self.dir / "localconfig.vdf"
        path.write_text(
            '"UserLocalConfigStore"\n{\n'
            '\t"Software"\n\t{\n\t\t"Valve"\n\t\t{\n'
            '\t\t\t"Steam"\n\t\t\t{\n\t\t\t\t"apps"\n\t\t\t\t{\n'
            '\t\t\t\t\t"220"\n\t\t\t\t\t{\n'
            '\t\t\t\t\t\t"cloud"\n\t\t\t\t\t\t{\n'
            '\t\t\t\t\t\t\t"last_sync_state"\t"5"\n'
            '\t\t\t\t\t\t}\n'
            '\t\t\t\t\t\t"LastPlayed"\t"1111"\n'
            '\t\t\t\t\t}\n'
            '\t\t\t\t\t"440"\n\t\t\t\t\t{\n'
            '\t\t\t\t\t\t"playtime"\n\t\t\t\t\t\t{\n'
            '\t\t\t\t\t\t\t"7"\n\t\t\t\t\t\t\t{\n'
            '\t\t\t\t\t\t\t\t"minutes"\t"30"\n'
            '\t\t\t\t\t\t\t}\n'
            '\t\t\t\t\t\t}\n'
            '\t\t\t\t\t\t"LastPlayed"\t"2222"\n'
            '\t\t\t\t\t}\n'
            "\t\t\t\t}\n\t\t\t}\n\t\t}\n\t}\n}\n"
        )

        self.assertEqual(games_module._localconfig_last_played(path),
                         {"220": 1111, "440": 2222})

    def test_the_newest_timestamp_across_clients_wins(self):
        first = self.dir / "flatpak"
        second = self.dir / "native"
        # The newer stamp is in the client that is read first, so it has to
        # survive the second client's older one.
        self.write_localconfig(first, {"220": 900, "440": 500})
        self.write_localconfig(second, {"220": 100})

        with patch.object(
            games_module, "steam_client_roots", return_value=(first, second)
        ):
            played = launcher.steam_last_played()

        self.assertEqual(played, {"220": 900, "440": 500})

    def test_a_client_root_that_does_not_exist_contributes_nothing(self):
        with patch.object(
            games_module, "steam_client_roots", return_value=(self.dir / "gone",)
        ):
            self.assertEqual(launcher.steam_last_played(), {})


class SortOrderTests(unittest.TestCase):
    # Deliberately mixed case: sorted by raw code point "Banana" would come
    # first, which is not how a player reads the list.
    GAMES = {
        "1": ("Banana", ""),
        "2": ("apple", ""),
        "3": ("cherry", ""),
    }

    def test_alphabetical_order_ignores_case(self):
        self.assertEqual(
            [appid for appid, _ in launcher.sorted_game_items(self.GAMES)],
            ["2", "1", "3"],
        )

    def test_alphabetical_order_reverses_on_request(self):
        self.assertEqual(
            [appid for appid, _ in
             launcher.sorted_game_items(self.GAMES, "alphabetical", True)],
            ["3", "1", "2"],
        )

    def test_an_empty_library_sorts_to_an_empty_list(self):
        for mode in launcher.SORT_LABELS:
            with self.subTest(mode=mode):
                self.assertEqual(launcher.sorted_game_items({}, mode), [])

    def test_games_sharing_a_date_fall_back_to_the_title(self):
        metadata = {"1": {"release_date": 5}, "2": {"release_date": 5},
                    "3": {"release_date": 5}}

        self.assertEqual(
            [appid for appid, _ in launcher.sorted_game_items(
                self.GAMES, "release-date", False, metadata, {})],
            ["2", "1", "3"],
        )

    def test_every_game_is_listed_exactly_once_in_every_mode(self):
        metadata = {"1": {"release_date": 5}}
        played = {"3": 9}
        for mode in launcher.SORT_LABELS:
            for descending in (False, True):
                with self.subTest(mode=mode, descending=descending):
                    ordered = launcher.sorted_game_items(
                        self.GAMES, mode, descending, metadata, played)
                    self.assertEqual(
                        sorted(appid for appid, _ in ordered),
                        sorted(self.GAMES),
                    )

    def test_an_unknown_sort_mode_is_rejected(self):
        with self.assertRaises(ValueError):
            launcher.sorted_game_items(self.GAMES, "by-vibes")

    def test_every_offered_sort_label_is_a_mode_the_sorter_accepts(self):
        for mode in launcher.SORT_LABELS:
            with self.subTest(mode=mode):
                launcher.sorted_game_items(self.GAMES, mode, False, {}, {})


class RendererDetectionTests(unittest.TestCase):
    def setUp(self):
        games_module._RENDERER_CACHE.clear()
        games_module._GAME_BITNESS_CACHE.clear()
        self.addCleanup(games_module._RENDERER_CACHE.clear)
        self.addCleanup(games_module._GAME_BITNESS_CACHE.clear)

    def test_the_detected_engine_is_used(self):
        with patch.object(launcher.renderer_detect, "detect",
                          return_value=("dxvk", None)):
            self.assertEqual(launcher.detect_renderer("220"), "dxvk")

    def test_an_undetected_engine_reads_as_empty(self):
        with patch.object(launcher.renderer_detect, "detect",
                          return_value=(None, None)):
            self.assertEqual(launcher.detect_renderer("220"), "")

    def test_a_missing_windows_build_is_passed_through(self):
        with patch.object(
            launcher.renderer_detect, "detect",
            return_value=(launcher.renderer_detect.NO_WINDOWS_BUILD, None),
        ):
            self.assertEqual(launcher.detect_renderer("220"),
                             launcher.renderer_detect.NO_WINDOWS_BUILD)

    def test_a_detector_that_blows_up_does_not_take_the_launcher_with_it(self):
        with patch.object(launcher.renderer_detect, "detect",
                          side_effect=OSError("unreadable tree")):
            self.assertEqual(launcher.detect_renderer("220"), "")

    def test_the_detector_runs_once_per_game(self):
        with patch.object(launcher.renderer_detect, "detect",
                          return_value=("dxvk", None)) as run:
            launcher.detect_renderer("220")
            launcher.detect_renderer("220")

        run.assert_called_once()

    def test_bitness_comes_from_the_detected_executable(self):
        exe = Path("game.exe")
        with (
            patch.object(launcher.renderer_detect, "detected_game_executable",
                         return_value=exe),
            patch.object(launcher.renderer_detect, "pe_bitness",
                         return_value=64) as bitness,
        ):
            self.assertEqual(launcher.detect_game_bitness("220"), 64)

        bitness.assert_called_once_with(exe)

    def test_a_game_without_an_executable_has_no_bitness(self):
        with patch.object(launcher.renderer_detect, "detected_game_executable",
                          return_value=None):
            self.assertIsNone(launcher.detect_game_bitness("220"))

    def test_a_bitness_probe_that_fails_reports_nothing_rather_than_raising(self):
        with patch.object(launcher.renderer_detect, "detected_game_executable",
                          side_effect=OSError("unreadable tree")):
            self.assertIsNone(launcher.detect_game_bitness("220"))

    def test_bitness_is_detected_once_per_game(self):
        with (
            patch.object(launcher.renderer_detect, "detected_game_executable",
                         return_value=None) as detected,
            patch.object(launcher.renderer_detect, "pe_bitness"),
        ):
            launcher.detect_game_bitness("220")
            launcher.detect_game_bitness("220")

        detected.assert_called_once()

class SessionProbeTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, True))

    def test_the_linux_steam_probe_asks_about_the_right_process_name(self):
        import winsteam.tools_library as tools_library
        found = SimpleNamespace(returncode=0)
        with patch.object(tools_library.subprocess, "run",
                          return_value=found) as run:
            self.assertTrue(launcher.linux_steam_running())
        self.assertEqual(run.call_args.args[0],
                         ["pgrep", "-u", str(os.getuid()), "-x", "steam"])

    def test_a_linux_steam_probe_that_cannot_run_reads_as_a_running_client(self):
        # The library must not move under a client that may have it loaded.
        with patch.object(subprocess, "run",
                          side_effect=FileNotFoundError(2, "pgrep")):
            self.assertTrue(launcher.linux_steam_running())

    def test_the_windows_client_probe_is_scoped_to_our_prefix(self):
        # An empty /proc means nothing of ours is up; a foreign steam.exe in a
        # different prefix must not be read as ours (see EnvClientProbeTests).
        import winsteam.env as env_mod
        with patch.object(env_mod, "PROC", self.dir):
            self.assertFalse(launcher.steam_client_running())

    def test_the_session_appid_is_read_from_the_state_file(self):
        (self.dir / "session-appid").write_text("220\n")

        with patch.object(games_module.env, "state", self.dir):
            self.assertEqual(launcher.session_appid(), "220")

    def test_a_missing_state_file_means_no_session(self):
        with patch.object(games_module.env, "state", self.dir / "gone"):
            self.assertEqual(launcher.session_appid(), "")

    def test_an_unwritten_prefix_is_never_reported_as_running(self):
        # The probe lives in winsteam.env and reads that module's env and
        # PROC, so those are the ones to replace: patching the launcher's
        # reference left the scan pointed at the real prefix, and the test
        # failed whenever a real WinSteam session happened to be running.
        import winsteam.env as env_mod
        root = self.dir / "prefix-9999998"
        proc = self.dir / "proc" / "1"
        proc.mkdir(parents=True)
        (proc / "environ").write_bytes(b"WINEPREFIX=/home/x/.wine\0")
        with patch.object(env_mod, "env",
                          SimpleNamespace(prefix_root=root, prefix=root / "pfx")), \
                patch.object(env_mod, "PROC", self.dir / "proc"):
            self.assertFalse(launcher.winsteam_session_running())
            (proc / "environ").write_bytes(f"WINEPREFIX={root / 'pfx'}\0".encode())
            self.assertTrue(launcher.winsteam_session_running())


class GamesModuleSurfaceTests(unittest.TestCase):
    def test_the_process_probes_are_not_offered_by_the_games_module(self):
        # They live in winsteam.env, and every caller imports them from
        # there; winsteam.games neither uses nor passes one on.
        self.assertFalse(hasattr(games_module, "steam_client_running"))


class ShellConfReaderParityTests(unittest.TestCase):
    """winsteam-game.sh parses games.conf with awk; it must agree with
    GamesConf on the cases a hand-edited file actually produces."""

    AWK = None

    @classmethod
    def setUpClass(cls):
        import re

        source = (Path(__file__).parents[1] / "winsteam-game.sh").read_text()
        match = re.search(r"awk -v want=\"\[\$APPID\]\" '(.*?)'", source,
                          re.S)
        assert match, "the awk section reader moved"
        cls.AWK = match.group(1)

    def shell_section(self, text, appid):
        with tempfile.TemporaryDirectory() as directory:
            conf = Path(directory) / "games.conf"
            conf.write_text(text)
            result = subprocess.run(
                ["awk", "-v", f"want=[{appid}]", self.AWK, str(conf)],
                capture_output=True, text=True, check=True)
        values = {}
        for line in result.stdout.splitlines():
            key, _, value = line.partition("=")
            values.setdefault(key.strip(), value)
        return {k: v for k, v in values.items() if k in games_module.KEYS}

    CASES = (
        "[220]\nNAME=First\nARGS=-novid\n",
        # a header someone left a trailing space on
        "[220] \nNAME=Spaced\n",
        # a comment inside the block
        "[220]\n# note\nNAME=Commented\n",
        # duplicate blocks: the first one wins in both readers
        "[220]\nNAME=First\n\n[220]\nNAME=Second\nARGS=-later\n",
        # a value holding an equals sign
        "[220]\nENV=DXVK_HUD=fps MANGOHUD=1\n",
    )

    def test_both_readers_agree_on_edge_case_configs(self):
        for text in self.CASES:
            with self.subTest(text=text):
                with tempfile.TemporaryDirectory() as directory:
                    conf = Path(directory) / "games.conf"
                    conf.write_text(text)
                    python_view = launcher.GamesConf(conf).get("220") or {}
                self.assertEqual(self.shell_section(text, "220"), python_view)


if __name__ == "__main__":
    unittest.main()
