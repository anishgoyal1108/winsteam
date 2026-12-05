"""What an environment option says about the Steam Flatpak, and when it says it."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from winsteam.game_env.options import ENV_OPTIONS, OPTION_BY_KEY
from winsteam.game_env.ui import EnvironmentContext, GameEnvironmentPanel
from winsteam.settings.ui import EnvironmentSection

# The options with something to say that holds inside the sandbox only.
SANDBOXED = {
    "MANGOHUD_CONFIGFILE": (
        "MangoHud falls back to its own defaults without saying so when it cannot open the file.",
        "The games run inside the Steam Flatpak, so this has to name a file the sandbox can "
        "open: a path under your home directory is not readable there unless you have granted "
        "it with flatpak override."),
    "MANGOHUD_PRESETSFILE": (
        "Presets are the layouts MangoHud's toggle key cycles through.",
        "The same sandbox rule as the config file applies: the Steam Flatpak has to be able "
        "to open the path."),
    "ENABLE_VKSUMI": (
        "Runtime colour grading, the Linux answer to the driver-level controls in NVIDIA "
        "Freestyle or AMD Adrenalin: brightness, contrast, saturation, temperature and a "
        "3-band lift. It is not bundled with Proton, so the layer has to be installed. "
        "Settings live in the renderer's Advanced tab.",
        "The layer has to be somewhere the Steam Flatpak can load it."),
}


def shown(option, flatpak):
    """What the option shows in one mode, or None from a version that shows one text only."""
    asked = getattr(option, "detail_for", None)
    return asked(flatpak) if asked else None


class OptionTextTests(unittest.TestCase):

    def test_no_option_talks_about_the_flatpak_to_a_steam_that_is_none(self):
        for option in ENV_OPTIONS:
            with self.subTest(option=option.key):
                self.assertNotRegex(option.detail, "(?i)flatpak|sandbox")
                self.assertEqual(shown(option, False), option.detail)

    def test_the_three_options_say_the_same_as_before_to_a_steam_flatpak(self):
        for key, (plain, sandboxed) in SANDBOXED.items():
            with self.subTest(option=key):
                option = OPTION_BY_KEY[key]

                self.assertEqual(option.detail, plain)
                self.assertEqual(shown(option, True), f"{plain} {sandboxed}")

    def test_only_those_three_have_something_to_add(self):
        adding = {option.key for option in ENV_OPTIONS if shown(option, True) != option.detail}

        self.assertEqual(adding, set(SANDBOXED))

    def test_an_option_without_a_detail_shows_the_addition_alone(self):
        option = OPTION_BY_KEY["MANGOHUD"]
        self.assertEqual(option.detail, "")
        self.assertEqual(shown(option, True), "")
        added = type(option)(option.pair, option.description,
                             **{"flatpak_detail": "Only in the sandbox."}
                             ) if hasattr(option, "flatpak_detail") else None

        self.assertEqual(shown(added, True) if added else None, "Only in the sandbox.")
        self.assertEqual(shown(added, False) if added else None, "")


class TooltipTests(unittest.TestCase):
    """The game editor and Settings show the addition when Steam is a Flatpak, and only then."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def mode(self, flatpak):
        """Steam as the widgets see it."""
        for module in ("winsteam.game_env.ui", "winsteam.settings.ui"):
            self.enterContext(patch(f"{module}.env", SimpleNamespace(flatpak=flatpak),
                                    create=True))

    def editor_tooltip(self, pair):
        panel = GameEnvironmentPanel()
        self.addCleanup(panel.deleteLater)
        panel.load(EnvironmentContext("dxvk", "nvidia", ""), "")
        return panel._boxes[pair][0].toolTip()

    def settings_tooltips(self, key):
        option = OPTION_BY_KEY[key]
        section = EnvironmentSection([(option.pair, option.description)], [])
        self.addCleanup(section.deleteLater)
        box, = [box for box in section.boxes if box.property("pair") == option.pair]
        return box.toolTip(), section.value_fields[option.pair].toolTip()

    def test_the_editor_leaves_the_sandbox_out_for_a_native_steam(self):
        self.mode(False)

        for key, (plain, _sandboxed) in SANDBOXED.items():
            with self.subTest(option=key):
                self.assertEqual(self.editor_tooltip(OPTION_BY_KEY[key].pair), plain)

    def test_the_editor_adds_it_for_a_steam_flatpak(self):
        self.mode(True)

        for key, (plain, sandboxed) in SANDBOXED.items():
            with self.subTest(option=key):
                self.assertEqual(self.editor_tooltip(OPTION_BY_KEY[key].pair),
                                 f"{plain} {sandboxed}")

    def test_settings_follow_the_mode_on_the_box_and_on_the_value_field(self):
        plain, sandboxed = SANDBOXED["MANGOHUD_CONFIGFILE"]
        self.mode(False)
        self.assertEqual(self.settings_tooltips("MANGOHUD_CONFIGFILE"), (plain, plain))
        self.mode(True)
        self.assertEqual(self.settings_tooltips("MANGOHUD_CONFIGFILE"),
                         (f"{plain} {sandboxed}",) * 2)

    def test_settings_show_no_tooltip_for_an_option_with_nothing_to_say(self):
        self.mode(True)
        option = OPTION_BY_KEY["MANGOHUD"]
        section = EnvironmentSection([(option.pair, option.description)], [])
        self.addCleanup(section.deleteLater)

        self.assertEqual(section.boxes[0].toolTip(), "")


if __name__ == "__main__":
    unittest.main()
