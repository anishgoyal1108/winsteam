import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


SPEC = importlib.util.spec_from_file_location(
    "winsteam_launcher_install_state",
    Path(__file__).parents[1] / "winsteam-launcher.py",
)
launcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launcher)


class InstallStateTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
