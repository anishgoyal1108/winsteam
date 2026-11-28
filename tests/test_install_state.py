import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QLabel,
    QLineEdit,
    QListWidget,
)

from winsteam.ui.theme import color
import winsteam.games as games_module


def _patched_libraries(paths):
    """Patch the live env.libraries property for the with-block."""
    from unittest.mock import PropertyMock

    from winsteam.env import Env

    return patch.object(Env, "libraries", new_callable=PropertyMock,
                        return_value=list(paths))


import winsteam_launcher as launcher


class InstallStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def make_install(self, directory, flags, executable="helper.exe",
                     target="8"):
        library = Path(directory) / "steamapps"
        game = library / "common" / "Example Game"
        game.mkdir(parents=True)
        (game / executable).write_bytes(b"MZ")
        (library / "appmanifest_123.acf").write_text(
            '"AppState"\n{\n'
            f'\t"StateFlags"\t\t"{flags}"\n'
            '\t"installdir"\t\t"Example Game"\n'
            '\t"buildid"\t\t"7"\n'
            f'\t"TargetBuildID"\t\t"{target}"\n'
            '}\n'
        )
        return library

    def test_pending_manifest_outweighs_stray_windows_executable(self):
        with tempfile.TemporaryDirectory() as directory:
            library = self.make_install(directory, 6)
            with _patched_libraries([library]):
                state = games_module.install_state("Example Game")

        self.assertEqual(state, "needs-update")

    def test_fully_installed_windows_tree_is_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            library = self.make_install(directory, 4, "game.exe")
            with _patched_libraries([library]):
                state = games_module.install_state("Example Game")

        self.assertEqual(state, "ready")

    def test_the_banner_walks_the_install_tree_once(self):
        # State and reason come from one walk: a tree with no .exe and no
        # manifest was walked once for the state and again for the reason.
        with tempfile.TemporaryDirectory() as directory:
            library = Path(directory) / "steamapps"
            (library / "common" / "Example Game").mkdir(parents=True)
            window = SimpleNamespace(game_metadata={},
                                     _show_warnings=lambda _outputs: None)
            walk = games_module._tree_has_windows_exe
            with _patched_libraries([library]), \
                    patch.object(games_module, "_tree_has_windows_exe",
                                 wraps=walk) as walked:
                launcher.Launcher.check_warnings(
                    window, "123", "Example Game", "")

        self.assertEqual(walked.call_count, 1)
        self.assertTrue(window._needs_update)
        self.assertEqual(window._update_reason, games_module.REASON_LINUX_FILES)

    def test_pending_linux_build_row_is_orange_with_warning_icon(self):
        window = SimpleNamespace(
            games={"123": ("Example Game", "Example Game")},
            filter=QLineEdit(),
            installed_only=QCheckBox(),
            list=QListWidget(),
            count_lbl=QLabel(),
            current=None,
            _sort_mode="alphabetical",
            _sort_descending=False,
            game_metadata={},
            last_played={},
            _install_states={},
            _art_icons={},
        )
        window._game_list_item = MethodType(
            launcher.Launcher._game_list_item, window)
        with (
            patch.object(launcher, "install_verdict", return_value=(
                "needs-update", games_module.REASON_LINUX_FILES)),
            patch.object(launcher, "art_icon", return_value=None),
        ):
            launcher.Launcher.refill(window)

        item = window.list.item(0)
        self.assertEqual(item.foreground().color().name(), color("warning"))
        self.assertFalse(item.icon().isNull())
        self.assertIn("Linux files", item.toolTip())

    def test_a_listed_row_says_the_reason_its_walk_found(self):
        # The row is built from the verdict refill holds, not a second walk.
        window = SimpleNamespace(
            games={"123": ("Example Game", "Example Game")},
            filter=QLineEdit(),
            installed_only=QCheckBox(),
            list=QListWidget(),
            count_lbl=QLabel(),
            current=None,
            _sort_mode="alphabetical",
            _sort_descending=False,
            game_metadata={},
            last_played={},
            _install_states={},
            _art_icons={},
        )
        window._game_list_item = MethodType(
            launcher.Launcher._game_list_item, window)
        with (
            patch.object(launcher, "install_verdict", return_value=(
                "needs-update", games_module.REASON_NEW_BUILD)),
            patch.object(launcher, "art_icon", return_value=None),
        ):
            launcher.Launcher.refill(window)

        self.assertIn("newer build", window.list.item(0).toolTip())

    def test_the_row_of_a_game_with_a_newer_build_says_so(self):
        metadata = {"123": {"name": "Example Game", "type": "game",
                            "release_date": 0}}
        window = SimpleNamespace(
            games={"123": ("Example Game", "Example Game")},
            game_metadata=metadata,
            _art_icons={},
        )
        with patch.object(launcher, "art_icon", return_value=None):
            item = launcher.Launcher._game_list_item(
                window, "123", "Example Game", "needs-update",
                games_module.REASON_NEW_BUILD)

        self.assertIn("appid 123\n", item.toolTip())
        self.assertIn("newer build", item.toolTip())
        self.assertNotIn("Linux files", item.toolTip())

    def test_game_sort_modes_and_directions_use_local_metadata(self):
        games = {
            "1": ("Beta", ""),
            "2": ("Alpha", ""),
            "3": ("Gamma", ""),
        }
        metadata = {
            "1": {"release_date": 200},
            "2": {"release_date": 100},
        }
        last_played = {"1": 300, "3": 400}

        self.assertEqual(
            [appid for appid, _game in launcher.sorted_game_items(games)],
            ["2", "1", "3"],
        )
        self.assertEqual(
            [
                appid for appid, _game in launcher.sorted_game_items(
                    games, "release-date", True, metadata, last_played
                )
            ],
            ["1", "2", "3"],
        )
        self.assertEqual(
            [
                appid for appid, _game in launcher.sorted_game_items(
                    games, "recently-played", False, metadata, last_played
                )
            ],
            ["1", "3", "2"],
        )

    def test_games_without_sort_dates_remain_at_the_bottom(self):
        games = {
            "1": ("Dated", ""),
            "2": ("Unknown", ""),
        }

        ascending = launcher.sorted_game_items(
            games, "release-date", False, {"1": {"release_date": 100}}, {}
        )
        descending = launcher.sorted_game_items(
            games, "release-date", True, {"1": {"release_date": 100}}, {}
        )

        self.assertEqual([item[0] for item in ascending], ["1", "2"])
        self.assertEqual([item[0] for item in descending], ["1", "2"])

    def test_last_played_parser_reads_the_apps_block(self):
        with tempfile.TemporaryDirectory() as directory:
            localconfig = Path(directory) / "localconfig.vdf"
            localconfig.write_text(
                '"UserLocalConfigStore"\n{\n'
                '\t"Software"\n\t{\n\t\t"Valve"\n\t\t{\n'
                '\t\t\t"Steam"\n\t\t\t{\n\t\t\t\t"apps"\n'
                '\t\t\t\t{\n\t\t\t\t\t"6310"\n'
                '\t\t\t\t\t{\n\t\t\t\t\t\t"LastPlayed"\t"1234"\n'
                '\t\t\t\t\t}\n\t\t\t\t}\n\t\t\t}\n'
                '\t\t}\n\t}\n}\n'
            )

            played = games_module._localconfig_last_played(localconfig)

        self.assertEqual(played, {"6310": 1234})


if __name__ == "__main__":
    unittest.main()


WINDOWS_CLIENT = "C:\\\\Program Files (x86)\\\\Steam\\\\steam.exe"


def write_state(library, installdir, flags, *, build="100", target=None,
                launcher_path=None, size="5000", appid="123", depots=()):
    """A manifest with the fields that say what its state is about."""
    library.mkdir(parents=True, exist_ok=True)
    lines = ['"AppState"', "{", f'\t"appid"\t\t"{appid}"']
    if launcher_path is not None:
        lines.append(f'\t"LauncherPath"\t\t"{launcher_path}"')
    lines += [f'\t"name"\t\t"{installdir}"', f'\t"StateFlags"\t\t"{flags}"',
              f'\t"installdir"\t\t"{installdir}"',
              f'\t"SizeOnDisk"\t\t"{size}"', f'\t"buildid"\t\t"{build}"']
    if target is not None:
        lines.append(f'\t"TargetBuildID"\t\t"{target}"')
    if depots:
        lines += ['\t"InstalledDepots"', "\t{"]
        for depot in depots:
            lines += [f'\t\t"{depot}"', "\t\t{",
                      '\t\t\t"manifest"\t\t"6582930167153291234"',
                      '\t\t\t"size"\t\t"5000"', "\t\t}"]
        lines.append("\t}")
    lines.append("}")
    path = library / f"appmanifest_{appid}.acf"
    path.write_text("\n".join(lines) + "\n")
    return path


def write_tree(library, installdir, files=("game.exe",)):
    tree = library / "common" / installdir
    tree.mkdir(parents=True, exist_ok=True)
    for name in files:
        (tree / name).write_bytes(b"MZ")
    return tree


class SharedLibraryMarkTests(unittest.TestCase):
    """The library is shared with the Linux Steam client, and each client
    marks the other's installs "update required" when it logs on. The flag
    alone refused seventeen startable games after one Linux-client run."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, True))
        self.library = self.dir / "steamapps"

    def verdict(self, installdir="Game", libraries=None):
        with _patched_libraries(libraries or [self.library]):
            return games_module.install_verdict(installdir)

    def test_another_clients_mark_on_intact_windows_files_is_ready(self):
        # As the Linux client left Half-Life on 2026-11-27: flag 6, the
        # build it has is the build it wants, LauncherPath gone.
        write_state(self.library, "Game", 6, build="15961492",
                    target="15961492")
        write_tree(self.library, "Game")

        self.assertEqual(self.verdict(), ("ready", ""))

    def test_a_mark_with_no_target_build_at_all_is_still_another_clients(self):
        for target in (None, "0", ""):
            with self.subTest(target=target):
                write_state(self.library, "Game", 6, target=target)
                write_tree(self.library, "Game")

                self.assertEqual(self.verdict(), ("ready", ""))

    def test_another_clients_mark_does_not_make_linux_files_startable(self):
        write_state(self.library, "Game", 6, target="100")
        write_tree(self.library, "Game", ["game.x86_64", "data.pak"])

        self.assertEqual(self.verdict(),
                         ("needs-update", games_module.REASON_LINUX_FILES))

    def test_the_mark_stays_ready_after_the_windows_client_rewrote_it(self):
        # Half-Life after the next Windows-client start: the flag is still
        # 6, and the file is the Windows client's own again.
        write_state(self.library, "Game", 6, build="15961492",
                    target="15961492", launcher_path=WINDOWS_CLIENT)
        write_tree(self.library, "Game")

        self.assertEqual(self.verdict(), ("ready", ""))

    def test_a_newer_build_refuses_whoever_noticed_it(self):
        for writer in (None, WINDOWS_CLIENT):
            with self.subTest(writer=writer):
                write_state(self.library, "Game", 6, build="100",
                            target="101", launcher_path=writer)
                write_tree(self.library, "Game")

                self.assertEqual(
                    self.verdict(),
                    ("needs-update", games_module.REASON_NEW_BUILD))

    def test_an_install_that_never_finished_says_that(self):
        for flags in (2, 1026, 0):
            with self.subTest(flags=flags):
                write_state(self.library, "Game", flags, target="100")
                write_tree(self.library, "Game")

                self.assertEqual(
                    self.verdict(),
                    ("needs-update", games_module.REASON_UNFINISHED))

    def test_a_game_the_other_client_emptied_says_its_files_are_gone(self):
        # The Longest Journey after the Linux client: flag 4, no depot,
        # SizeOnDisk 0, two files of WinSteam's own left in the tree.
        write_state(self.library, "Game", 4, size="0")
        write_tree(self.library, "Game", ["dxvk.conf", "winsteam.log"])

        self.assertEqual(self.verdict(),
                         ("needs-update", games_module.REASON_NO_FILES))

    def test_an_emptied_and_marked_game_says_its_files_are_gone_too(self):
        write_state(self.library, "Game", 6, size="0", target="100")
        write_tree(self.library, "Game", ["notes.txt"])

        self.assertEqual(self.verdict(),
                         ("needs-update", games_module.REASON_NO_FILES))

    def test_a_size_of_zero_does_not_refuse_a_tree_that_can_start(self):
        write_state(self.library, "Game", 4, size="0")
        write_tree(self.library, "Game")

        self.assertEqual(self.verdict(), ("ready", ""))

    def test_an_installed_tree_without_an_executable_has_linux_files(self):
        write_state(self.library, "Game", 4)
        write_tree(self.library, "Game", ["game.x86_64"])

        self.assertEqual(self.verdict(),
                         ("needs-update", games_module.REASON_LINUX_FILES))

    def test_no_manifest_and_no_executable_is_linux_files(self):
        write_tree(self.library, "Game", ["game.x86_64"])

        self.assertEqual(self.verdict(),
                         ("needs-update", games_module.REASON_LINUX_FILES))

    def test_there_is_no_reason_without_a_refusal(self):
        write_state(self.library, "Game", 4)
        write_tree(self.library, "Game")

        self.assertEqual(self.verdict(), ("ready", ""))
        self.assertEqual(self.verdict("Absent"), ("missing", ""))
        self.assertEqual(self.verdict(""), ("missing", ""))

    def test_a_startable_copy_in_another_library_outweighs_a_refusal(self):
        other = self.dir / "b" / "steamapps"
        write_state(self.library, "Game", 6, build="100", target="101")
        write_tree(self.library, "Game")
        write_state(other, "Game", 4)
        write_tree(other, "Game")

        self.assertEqual(self.verdict(libraries=[self.library, other]),
                         ("ready", ""))

    def test_the_first_librarys_reason_is_the_one_reported(self):
        other = self.dir / "b" / "steamapps"
        write_state(self.library, "Game", 2)
        write_tree(self.library, "Game")
        write_state(other, "Game", 6, build="100", target="101")
        write_tree(other, "Game")

        self.assertEqual(self.verdict(libraries=[self.library, other]),
                         ("needs-update", games_module.REASON_UNFINISHED))

    def test_the_mark_is_read_from_the_manifest_of_this_install_only(self):
        write_state(self.library, "Other", 6, build="100", target="101",
                    appid="9")
        write_state(self.library, "Game", 6, target="100")
        write_tree(self.library, "Game")

        self.assertEqual(self.verdict(), ("ready", ""))


def cached(depots=None, appid="123"):
    """What steam_game_metadata() holds for one app."""
    app = {"name": "Game", "type": "game", "release_date": 0}
    if depots is not None:
        app["depots"] = depots
    return {appid: app}


# Terraria's depots, as the app cache has them.
WINDOWS_DEPOT, LINUX_DEPOT, MAC_DEPOT = "105601", "105602", "105603"
PLATFORMS = {WINDOWS_DEPOT: ("windows",), LINUX_DEPOT: ("linux",),
             MAC_DEPOT: ("macos",)}


class InstalledPlatformTests(unittest.TestCase):
    """The Linux client switches a game it was told was played lately to its
    Linux build (Terraria, at every logon). That build ships an .exe, the
    manifest says "fully installed", and nothing in the file says the depot
    is a Linux one. The app cache does."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, True))
        self.library = self.dir / "steamapps"

    def verdict(self, metadata, installdir="Game", libraries=None):
        with _patched_libraries(libraries or [self.library]):
            return games_module.install_verdict(installdir, metadata)

    LINUX_FILES = ("needs-update", games_module.REASON_LINUX_FILES)

    def test_a_linux_depot_with_an_exe_in_its_tree_is_not_ready(self):
        write_state(self.library, "Game", 4, depots=[LINUX_DEPOT])
        write_tree(self.library, "Game", ["Terraria.exe", "Terraria.bin.x86_64"])

        self.assertEqual(self.verdict(cached(PLATFORMS)), self.LINUX_FILES)

    def test_without_the_cache_the_tree_still_decides(self):
        write_state(self.library, "Game", 4, depots=[LINUX_DEPOT])
        write_tree(self.library, "Game")

        for metadata in (None, {}, cached(), cached({}),
                         cached(PLATFORMS, appid="999")):
            with self.subTest(metadata=metadata):
                self.assertEqual(self.verdict(metadata), ("ready", ""))

    def test_the_mark_of_the_other_client_does_not_hide_it(self):
        # Flag 6 with no newer build is a mark; the depot is still Linux's.
        write_state(self.library, "Game", 6, build="100", target="100",
                    depots=[LINUX_DEPOT])
        write_tree(self.library, "Game")

        self.assertEqual(self.verdict(cached(PLATFORMS)), self.LINUX_FILES)

    def test_a_windows_depot_is_ready(self):
        for flags in (4, 6):
            with self.subTest(flags=flags):
                write_state(self.library, "Game", flags, depots=[WINDOWS_DEPOT])
                write_tree(self.library, "Game")

                self.assertEqual(self.verdict(cached(PLATFORMS)), ("ready", ""))

    def test_a_depot_for_windows_and_others_is_ready(self):
        write_state(self.library, "Game", 4, depots=["7"])
        write_tree(self.library, "Game")

        for platforms in (("windows", "linux"), ("macos", "windows")):
            with self.subTest(platforms=platforms):
                self.assertEqual(self.verdict(cached({"7": platforms})),
                                 ("ready", ""))

    def test_a_depot_the_cache_does_not_tie_to_a_platform_says_nothing(self):
        # Content for every platform has no oslist, and a depot of another
        # app's (a DLC, a shared runtime) may not be listed at all.
        write_state(self.library, "Game", 4, depots=["731", "228988"])
        write_tree(self.library, "Game")

        self.assertEqual(self.verdict(cached(PLATFORMS)), ("ready", ""))

    def test_one_foreign_depot_among_windows_ones_is_enough(self):
        write_state(self.library, "Game", 4,
                    depots=[WINDOWS_DEPOT, "731", LINUX_DEPOT])
        write_tree(self.library, "Game")

        self.assertEqual(self.verdict(cached(PLATFORMS)), self.LINUX_FILES)

    MAC_FILES = ("needs-update", games_module.REASON_MAC_FILES)

    def test_a_depot_for_macos_alone_is_said_to_be_macos_files(self):
        # The Linux-files text named the wrong platform for it.
        write_state(self.library, "Game", 4, depots=[MAC_DEPOT])
        write_tree(self.library, "Game")

        self.assertEqual(self.verdict(cached(PLATFORMS)), self.MAC_FILES)

    def test_macos_beside_windows_depots_is_still_macos_files(self):
        write_state(self.library, "Game", 4, depots=[WINDOWS_DEPOT, "731", MAC_DEPOT])
        write_tree(self.library, "Game")

        self.assertEqual(self.verdict(cached(PLATFORMS)), self.MAC_FILES)

    def test_anything_but_macos_alone_is_linux_files(self):
        # Linux beside macOS, a depot for both, or a platform with no text
        # of its own: the library is shared with Linux Steam.
        cases = (([LINUX_DEPOT, MAC_DEPOT], PLATFORMS),
                 (["7"], {"7": ("macos", "linux")}),
                 (["7"], {"7": ("haiku",)}))
        for depots, platforms in cases:
            with self.subTest(depots=depots, platforms=platforms):
                write_state(self.library, "Game", 4, depots=depots)
                write_tree(self.library, "Game")

                self.assertEqual(self.verdict(cached(platforms)),
                                 self.LINUX_FILES)

    def test_no_installed_depots_named_is_no_evidence(self):
        write_state(self.library, "Game", 4)
        write_tree(self.library, "Game")

        self.assertEqual(self.verdict(cached(PLATFORMS)), ("ready", ""))

    def test_the_depots_are_looked_up_under_the_manifests_own_app(self):
        # Depot numbers are only told apart by the app that owns them here.
        write_state(self.library, "Game", 4, appid="456", depots=["7"])
        write_tree(self.library, "Game")
        metadata = {**cached({"7": ("linux",)}, appid="123"),
                    **cached({"7": ("windows",)}, appid="456")}

        self.assertEqual(self.verdict(metadata), ("ready", ""))

        metadata["456"]["depots"] = {"7": ("linux",)}
        metadata["123"]["depots"] = {"7": ("windows",)}
        self.assertEqual(self.verdict(metadata), self.LINUX_FILES)

    def test_a_newer_build_and_an_unfinished_install_keep_their_own_reason(self):
        write_tree(self.library, "Game")
        for flags, target, reason in (
                (6, "101", games_module.REASON_NEW_BUILD),
                (2, "100", games_module.REASON_UNFINISHED),
                (1026, None, games_module.REASON_UNFINISHED)):
            with self.subTest(flags=flags):
                write_state(self.library, "Game", flags, build="100",
                            target=target, depots=[LINUX_DEPOT])

                self.assertEqual(self.verdict(cached(PLATFORMS)),
                                 ("needs-update", reason))

    def test_linux_files_with_no_exe_are_what_they_were(self):
        write_state(self.library, "Game", 4, depots=[LINUX_DEPOT])
        write_tree(self.library, "Game", ["game.x86_64"])

        self.assertEqual(self.verdict(cached(PLATFORMS)), self.LINUX_FILES)
        self.assertEqual(self.verdict(None), self.LINUX_FILES)

    def test_an_emptied_install_is_still_called_emptied(self):
        write_state(self.library, "Game", 4, size="0")
        (self.library / "common" / "Game").mkdir(parents=True)

        self.assertEqual(self.verdict(cached(PLATFORMS)),
                         ("needs-update", games_module.REASON_NO_FILES))

    def test_a_windows_install_in_a_second_library_is_ready(self):
        other = self.dir / "other" / "steamapps"
        write_state(self.library, "Game", 4, depots=[LINUX_DEPOT])
        write_tree(self.library, "Game")
        write_state(other, "Game", 4, depots=[WINDOWS_DEPOT])
        write_tree(other, "Game")

        for libraries in ([self.library, other], [other, self.library]):
            with self.subTest(first=libraries[0].parent.name):
                self.assertEqual(
                    self.verdict(cached(PLATFORMS), libraries=libraries),
                    ("ready", ""))

    def test_a_linux_install_in_both_libraries_is_not_ready(self):
        other = self.dir / "other" / "steamapps"
        for library in (self.library, other):
            write_state(library, "Game", 4, depots=[LINUX_DEPOT])
            write_tree(library, "Game")

        self.assertEqual(
            self.verdict(cached(PLATFORMS), libraries=[self.library, other]),
            self.LINUX_FILES)


class ManifestFieldTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, True))

    def test_the_fields_that_explain_a_state_are_read(self):
        from winsteam.steamfiles import read_manifest

        path = write_state(self.dir, "Game", 6, build="100", target="101",
                           launcher_path=WINDOWS_CLIENT, size="77")

        self.assertEqual(read_manifest(path), {
            "name": "Game", "installdir": "Game", "StateFlags": "6",
            "buildid": "100", "TargetBuildID": "101", "SizeOnDisk": "77",
        })

    def test_a_field_the_file_does_not_have_is_empty(self):
        from winsteam.steamfiles import read_manifest

        path = write_state(self.dir, "Game", 4, build="100")

        fields = read_manifest(path)
        self.assertEqual(fields["TargetBuildID"], "")
        self.assertEqual(fields["buildid"], "100")

    def test_the_target_build_is_not_taken_for_the_installed_one(self):
        from winsteam.steamfiles import read_manifest

        path = self.dir / "appmanifest_5.acf"
        path.write_text('"AppState"\n{\n\t"installdir"\t\t"Game"\n'
                        '\t"TargetBuildID"\t\t"101"\n}\n')

        self.assertEqual(read_manifest(path)["buildid"], "")


class UpdateTextTests(unittest.TestCase):
    """One sentence per reason: "let Windows Steam update it" is only advice
    when it says what Windows Steam will do."""

    REASONS = ("REASON_LINUX_FILES", "REASON_MAC_FILES", "REASON_NEW_BUILD",
               "REASON_UNFINISHED", "REASON_NO_FILES")

    def test_every_reason_has_its_own_banner_and_dialog(self):
        texts = [launcher.update_texts(getattr(games_module, name))
                 for name in self.REASONS]

        self.assertEqual(len({banner for banner, _ in texts}), 5)
        self.assertEqual(len({dialog for _, dialog in texts}), 5)
        for banner, dialog in texts:
            self.assertIn("Open Windows Steam", banner)
            self.assertIn("press Refresh", banner)
            self.assertIn("\n\nOpen Windows Steam", dialog)
            self.assertIn("press Refresh here", dialog)

    def test_each_reason_names_what_is_wrong(self):
        expected = {
            "REASON_LINUX_FILES": "Linux files",
            "REASON_MAC_FILES": "macOS files",
            "REASON_NEW_BUILD": "newer build",
            "REASON_UNFINISHED": "not finished installing",
            "REASON_NO_FILES": "removed them",
        }
        for name, words in expected.items():
            banner, dialog = launcher.update_texts(getattr(games_module, name))
            self.assertIn(words, banner, name)
            self.assertIn(words, dialog, name)
            for other, theirs in expected.items():
                if other != name:
                    self.assertNotIn(theirs, banner, name)
                    self.assertNotIn(theirs, dialog, name)

    def test_only_linux_files_are_called_linux_files(self):
        for name in self.REASONS[1:]:
            banner, dialog = launcher.update_texts(getattr(games_module, name))
            self.assertNotIn("Linux files", banner + dialog, name)

    def test_the_macos_texts_say_what_the_linux_ones_say_of_macos(self):
        linux = launcher.update_texts(games_module.REASON_LINUX_FILES)
        mac = launcher.update_texts(games_module.REASON_MAC_FILES)
        self.assertEqual(
            tuple(t.replace("Linux files", "macOS files") for t in linux), mac)
        self.assertEqual(
            games_module.update_refusal(games_module.REASON_MAC_FILES),
            "This game still has its macOS files, so Windows Steam cannot "
            "start it yet.\n\nOpen Windows Steam, let it update the game, "
            "then press Refresh here.")

    def test_an_unknown_reason_falls_back_to_the_linux_files_text(self):
        self.assertEqual(
            launcher.update_texts(""),
            launcher.update_texts(games_module.REASON_LINUX_FILES))
        self.assertEqual(
            launcher.update_texts("something-new"),
            launcher.update_texts(games_module.REASON_LINUX_FILES))
