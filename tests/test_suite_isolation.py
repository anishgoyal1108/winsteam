"""The suite's own isolation: no test reads or writes the real WinSteam.

tests/conftest.py points the config, state and cache roots at a directory
of its own before winsteam.env is first read, and drops the WINSTEAM_
variables that name a location, so a developer's shell cannot steer the
suite back to the real files.
"""

import os
import pwd
import unittest
from pathlib import Path

import conftest
import winsteam.env


REAL_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
REAL_ROOTS = (REAL_HOME / ".config/winsteam",
              REAL_HOME / ".local/state/winsteam",
              REAL_HOME / ".cache/winsteam")


def _inside_real_roots(path: Path) -> bool:
    return any(Path(path).is_relative_to(root) for root in REAL_ROOTS)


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
                     env.cache, env.games_conf, env.prefix_root):
            with self.subTest(path=path):
                self.assertFalse(_inside_real_roots(path))

    def test_child_shells_inherit_the_suite_roots(self):
        base = Path(conftest.SUITE_ROOTS)
        self.assertEqual(os.environ["XDG_CONFIG_HOME"], str(base / "config"))
        self.assertEqual(os.environ["XDG_STATE_HOME"], str(base / "state"))
        self.assertEqual(os.environ["XDG_CACHE_HOME"], str(base / "cache"))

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
        # Data is not WinSteam's: the Flatpak lookup reads it, and tests that
        # are about that lookup set it themselves.
        self.assertEqual(environ["XDG_DATA_HOME"], "/real/data")


if __name__ == "__main__":
    unittest.main()
