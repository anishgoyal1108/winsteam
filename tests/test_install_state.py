import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QLabel,
    QLineEdit,
    QListWidget,
)

from winsteam_theme import color
import winsteam_games as games_module


def _patched_libraries(paths):
    """Patch the live env.libraries property for the with-block."""
    from unittest.mock import PropertyMock

    from winsteam_env import Env

    return patch.object(Env, "libraries", new_callable=PropertyMock,
                        return_value=list(paths))


SPEC = importlib.util.spec_from_file_location(
    "winsteam_launcher_install_state",
    Path(__file__).parents[1] / "winsteam_launcher.py",
)
launcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launcher)


class InstallStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def make_install(self, directory, flags, executable="helper.exe"):
        library = Path(directory) / "steamapps"
        game = library / "common" / "Example Game"
        game.mkdir(parents=True)
        (game / executable).write_bytes(b"MZ")
        (library / "appmanifest_123.acf").write_text(
            '"AppState"\n{\n'
            f'\t"StateFlags"\t\t"{flags}"\n'
            '\t"installdir"\t\t"Example Game"\n'
            '}\n'
        )
        return library

    def test_pending_manifest_outweighs_stray_windows_executable(self):
        with tempfile.TemporaryDirectory() as directory:
            library = self.make_install(directory, 6)
            with _patched_libraries([library]):
                state = launcher.install_state("Example Game")

        self.assertEqual(state, "needs-update")

    def test_fully_installed_windows_tree_is_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            library = self.make_install(directory, 4, "game.exe")
            with _patched_libraries([library]):
                state = launcher.install_state("Example Game")

        self.assertEqual(state, "ready")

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
        with (
            patch.object(launcher, "install_state", return_value="needs-update"),
            patch.object(launcher, "art_icon", return_value=None),
        ):
            launcher.Launcher.refill(window)

        item = window.list.item(0)
        self.assertEqual(item.foreground().color().name(), color("warning"))
        self.assertFalse(item.icon().isNull())
        self.assertIn("Linux files", item.toolTip())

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
