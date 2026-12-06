"""The suite's own isolation: no test reads or writes the real WinSteam."""

import json
import os
import pwd
import shutil
import subprocess
import unittest
from pathlib import Path

import conftest
import winsteam.env


REAL_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
REAL_ROOTS = (REAL_HOME / ".config/winsteam",
              REAL_HOME / ".local/state/winsteam",
              REAL_HOME / ".cache/winsteam",
              *(REAL_HOME / rel for rel in winsteam.env.STEAM_ROOT_CANDIDATES))
ROOT = Path(__file__).resolve().parents[1]


def _inside_real_roots(path: Path) -> bool:
    return any(Path(path).is_relative_to(root) for root in REAL_ROOTS)


class SuiteDesktopTests(unittest.TestCase):
    def test_the_kscreen_doctor_a_test_finds_is_the_suites_own(self):
        tool = shutil.which("kscreen-doctor")
        self.assertEqual(tool, str(Path(conftest.SUITE_ROOTS) / "bin/kscreen-doctor"))
        said = subprocess.run([tool, "-j"], capture_output=True, text=True, timeout=10)
        self.assertEqual(json.loads(said.stdout), {"outputs": []})

    def test_a_shell_script_a_test_starts_finds_it_too(self):
        said = subprocess.run(["sh", "-c", "command -v kscreen-doctor"],
                              capture_output=True, text=True, timeout=10)
        self.assertEqual(said.stdout.strip(),
                         str(Path(conftest.SUITE_ROOTS) / "bin/kscreen-doctor"))


class SuiteWidgetTests(unittest.TestCase):
    """What becomes of the widgets a test makes; the two tests run in the order of their names."""

    made = None

    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication, QLineEdit, QWidget
        cls.application = QApplication.instance() or QApplication([])
        cls.shared = QWidget()
        cls.edit = QLineEdit(cls.shared)

    @classmethod
    def tearDownClass(cls):
        cls.shared.deleteLater()

    def test_a_test_makes_widgets_of_every_kind(self):
        from PyQt6.QtWidgets import QCompleter, QDialog, QLabel, QWidget
        window = QWidget()
        completer = QCompleter(["one", "two"], self.edit)
        type(self).made = {
            "window": window, "child": QLabel("inside", window), "loose": QLabel("alone"),
            "dialog": QDialog(self.shared), "popup": completer.popup()}

        self.assertIsNone(self.made["popup"].parent())
        self.assertTrue(self.made["dialog"].isWindow())

    def test_the_widgets_of_the_test_before_are_deleted_and_no_others(self):
        from PyQt6 import sip
        if self.made is None:
            self.skipTest("looks at what the test before it made")
        deleted = {name for name, widget in self.made.items() if sip.isdeleted(widget)}

        self.assertEqual(deleted, {"window", "child", "loose"})
        self.assertFalse(sip.isdeleted(self.shared))
        self.assertFalse(sip.isdeleted(self.edit))

    def test_the_widgets_still_alive_are_few(self):
        from PyQt6.QtWidgets import QApplication, QWidget
        mine = [QWidget() for _ in range(3)]
        alive = [widget for widget in conftest._own_widgets() if widget not in mine]

        self.assertLess(len(alive), 400, "widgets of earlier tests are still alive")
        self.assertEqual(len(QApplication.topLevelWidgets()) >= 3, True)


class SuiteRootsTests(unittest.TestCase):
    def test_a_fresh_environment_resolves_inside_the_suite_roots(self):
        base = Path(conftest.SUITE_ROOTS)
        env = winsteam.env.Env()

        self.assertEqual(winsteam.env.config_path(),
                         base / "config/winsteam/config")
        self.assertEqual(env.state, base / "state/winsteam")
        self.assertEqual(env.log_dir, base / "state/winsteam/logs")
        self.assertEqual(env.cache, base / "cache/winsteam")
        self.assertEqual(env.games_conf, base / "config/winsteam/games.conf")

    def test_no_root_a_test_sees_is_the_real_one(self):
        env = winsteam.env.Env()
        for path in (winsteam.env.config_path(), env.state, env.log_dir,
                     env.cache, env.games_conf, env.prefix_root,
                     env.steam_root, env.compat_dir, env.tool_dir):
            with self.subTest(path=path):
                self.assertFalse(path is not None and _inside_real_roots(path))

    def test_the_steam_root_is_an_empty_folder_of_the_suite(self):
        base = Path(conftest.SUITE_ROOTS)
        env = winsteam.env.Env()

        self.assertEqual(env.steam_root, base / "steam")
        self.assertTrue(env.steam_root.is_dir())
        self.assertEqual(list(env.steam_root.iterdir()), [])
        self.assertEqual(env.compat_dir, base / "steam/compatibilitytools.d")
        self.assertEqual(env.tool, "")
        self.assertIsNone(env.tool_dir)
        self.assertFalse(env.flatpak)

    def test_child_shells_resolve_the_suite_steam_root(self):
        base = Path(conftest.SUITE_ROOTS)
        result = subprocess.run(
            ["sh", "-c", '. "$1/winsteam-env.sh" && '
             'printf "%s\\n%s\\n" "$WINSTEAM_STEAM_ROOT" "$WINSTEAM_COMPAT_DIR"',
             "sh", str(ROOT)],
            capture_output=True, text=True, timeout=30)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         [str(base / "steam"),
                          str(base / "steam/compatibilitytools.d")])

    def test_child_shells_inherit_the_suite_roots(self):
        base = Path(conftest.SUITE_ROOTS)
        self.assertEqual(os.environ["XDG_CONFIG_HOME"], str(base / "config"))
        self.assertEqual(os.environ["XDG_STATE_HOME"], str(base / "state"))
        self.assertEqual(os.environ["XDG_CACHE_HOME"], str(base / "cache"))
        self.assertEqual(os.environ["WINSTEAM_STEAM_ROOT"], str(base / "steam"))

    def test_the_suite_roots_are_not_under_the_real_home(self):
        self.assertFalse(Path(conftest.SUITE_ROOTS).is_relative_to(REAL_HOME))


class RedirectRootsTests(unittest.TestCase):
    LOCATIONS = ("WINSTEAM_CONFIG", "WINSTEAM_STATE", "WINSTEAM_CACHE",
                 "WINSTEAM_LOG_DIR", "WINSTEAM_GAMES_CONF",
                 "WINSTEAM_PREFIX_ROOT")

    def test_location_variables_from_the_shell_are_dropped(self):
        environ = {name: f"/real/{name}" for name in self.LOCATIONS}
        environ["WINSTEAM_APPID"] = "9999998"

        conftest.redirect_roots(environ, "/suite")

        for name in self.LOCATIONS:
            with self.subTest(name=name):
                self.assertNotIn(name, environ)
        self.assertEqual(environ["WINSTEAM_APPID"], "9999998")

    def test_the_xdg_roots_are_set_below_the_base(self):
        environ = {"XDG_CONFIG_HOME": "/real/config",
                   "XDG_STATE_HOME": "/real/state",
                   "XDG_CACHE_HOME": "/real/cache",
                   "XDG_DATA_HOME": "/real/data"}

        conftest.redirect_roots(environ, "/suite")

        self.assertEqual(environ["XDG_CONFIG_HOME"], "/suite/config")
        self.assertEqual(environ["XDG_STATE_HOME"], "/suite/state")
        self.assertEqual(environ["XDG_CACHE_HOME"], "/suite/cache")
        # Data is not WinSteam's: tests about the Flatpak lookup set it themselves.
        self.assertEqual(environ["XDG_DATA_HOME"], "/real/data")

    def test_a_steam_root_from_the_shell_is_replaced(self):
        environ = {"WINSTEAM_STEAM_ROOT": "/real/Steam"}

        conftest.redirect_roots(environ, "/suite")

        self.assertEqual(environ["WINSTEAM_STEAM_ROOT"], "/suite/steam")


class ContinuousIntegrationUserTests(unittest.TestCase):
    """The CI workflow runs the suite as a non-root user, so the tests that skip as root run."""

    WORKFLOW = (ROOT / ".github" / "workflows" / "tests.yml").read_text()

    def lines_running(self, command):
        return [line for line in self.WORKFLOW.splitlines() if command in line]

    def test_the_user_is_made_after_the_checkout_and_owns_it(self):
        checkout = self.WORKFLOW.index("uses: actions/checkout@")
        made = self.WORKFLOW.index("useradd -m tester\n")
        owned = self.WORKFLOW.index('chown -R tester "$GITHUB_WORKSPACE"\n')

        self.assertLess(checkout, made)
        self.assertLess(made, owned)
        self.assertLess(owned, self.WORKFLOW.index("python3 -m pytest tests"))

    def test_the_suite_and_the_coverage_report_run_as_that_user(self):
        for command in ("python3 -m pytest tests", "python3 -m coverage"):
            with self.subTest(command=command):
                lines = self.lines_running(command)
                self.assertEqual(len(lines), 1, lines)
                before = lines[0].split(command)[0]
                self.assertTrue(
                    before.lstrip().startswith("runuser -u tester -- "), lines[0])
                self.assertNotIn("&&", before)

    def test_the_suite_still_runs_offscreen(self):
        line, = self.lines_running("python3 -m pytest tests")
        self.assertIn("QT_QPA_PLATFORM=offscreen python3 -m pytest", line)


if __name__ == "__main__":
    unittest.main()
