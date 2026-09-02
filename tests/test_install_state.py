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

from winsteam_theme import WARN_ORANGE


SPEC = importlib.util.spec_from_file_location(
    "winsteam_launcher_install_state",
    Path(__file__).parents[1] / "winsteam-launcher.py",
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
            with patch.object(launcher, "LIBRARIES", [library]):
                state = launcher.install_state("Example Game")

        self.assertEqual(state, "needs-update")

    def test_fully_installed_windows_tree_is_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            library = self.make_install(directory, 4, "game.exe")
            with patch.object(launcher, "LIBRARIES", [library]):
                state = launcher.install_state("Example Game")

        self.assertEqual(state, "ready")

    def test_pending_linux_build_row_is_orange_with_warning_icon(self):
        window = SimpleNamespace(
            games={"123": ("Example Game", "Example Game")},
            filter=QLineEdit(),
            installed_only=QCheckBox(),
            list=QListWidget(),
            count_lbl=QLabel(),
        )
        with (
            patch.object(launcher, "install_state", return_value="needs-update"),
            patch.object(launcher, "art_icon", return_value=None),
        ):
            launcher.Launcher.refill(window)

        item = window.list.item(0)
        self.assertEqual(item.foreground().color().name(), WARN_ORANGE)
        self.assertFalse(item.icon().isNull())
        self.assertIn("Linux files", item.toolTip())


if __name__ == "__main__":
    unittest.main()
