"""The shell scripts on a machine where no Steam folder is found.

Every script that sources winsteam-env.sh runs under `set -u`. With no
Steam folder found, winsteam-env.sh left WINSTEAM_STEAM_ROOT unset, and its
own next read of it ended every one of those scripts with
"WINSTEAM_STEAM_ROOT: unbound variable", winsteam-stop.sh --status included,
before setup could say what was missing. winsteam/env.py has steam_root None
then, and the folders it derives from it None too.
"""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NO_STEAM = "no Steam installation was found (WINSTEAM_STEAM_ROOT names one)"
# What bash (as sh) and dash say when `set -u` stops a script.
UNSET = ("unbound variable", "parameter not set")


def shell_environment(home, **extra):
    """A shell environment with no Steam folder anywhere one is looked for.

    HOME is an empty folder, and the suite's own WINSTEAM_STEAM_ROOT goes
    with every other WINSTEAM_ setting. Each folder a script writes to is
    named under HOME, and GitHub, the compatibility index and the runtime's
    source are folders that do not exist, so nothing here can reach the
    network.
    """
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith("WINSTEAM_")}
    environment.update({
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "WINSTEAM_HOME": str(ROOT),
        "WINSTEAM_CONFIG": str(home / "config"),
        "WINSTEAM_GAMES_CONF": str(home / "games.conf"),
        "WINSTEAM_STATE": str(home / "state"),
        "WINSTEAM_LOG_DIR": str(home / "state" / "logs"),
        "WINSTEAM_CACHE": str(home / "cache"),
        "WINSTEAM_PREFIX_ROOT": str(home / "state" / "prefix-1"),
        "WINSTEAM_APPID": "1",
        "WINSTEAM_COMPAT_INDEX_URL": "off",
        "WINSTEAM_GITHUB_API": (home / "no-api").as_uri(),
        "WINSTEAM_GITHUB": (home / "no-github").as_uri(),
        "WINSTEAM_RUNTIME_URL": (home / "no-runtime").as_uri(),
        "WINSTEAM_CEF_MODE": "software",
        "WINSTEAM_HIDRAW_AUTO": "0",
    })
    environment.update(extra)
    return environment


class WithoutSteamTestCase(unittest.TestCase):

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.work = self.home / "work"
        self.work.mkdir()

    def run_script(self, name, *args, **extra):
        return subprocess.run(
            ["sh", str(ROOT / name), *args], capture_output=True, text=True,
            timeout=60, cwd=self.work,
            env=shell_environment(self.home, **extra))


class NoSteamFolderTests(WithoutSteamTestCase):

    def test_sourcing_under_set_u_leaves_every_steam_folder_empty(self):
        result = subprocess.run(
            ["sh", "-c",
             'set -u; . "$1"; printf "%s|" "$WINSTEAM_STEAM_ROOT" '
             '"$WINSTEAM_COMPAT_DIR" "$WINSTEAM_RUNTIME_DIR" '
             '"$WINSTEAM_LIBRARY_RUNTIME_DIR" "$WINSTEAM_TOOLS_LIBRARY_DIR" '
             '"$WINSTEAM_FLATPAK"',
             "_", str(ROOT / "winsteam-env.sh")],
            capture_output=True, text=True, timeout=30, cwd=self.work,
            env=shell_environment(self.home))

        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(result.stdout, "|||||0|")

    def test_a_named_compat_folder_is_still_used(self):
        # WINSTEAM_COMPAT_DIR is a setting of its own (test_launch_tool_dir).
        result = subprocess.run(
            ["sh", "-c", 'set -u; . "$1"; printf "%s" "$WINSTEAM_COMPAT_DIR"',
             "_", str(ROOT / "winsteam-env.sh")],
            capture_output=True, text=True, timeout=30, cwd=self.work,
            env=shell_environment(self.home,
                                  WINSTEAM_COMPAT_DIR=str(self.home / "tools")))

        self.assertEqual((result.returncode, result.stdout),
                         (0, str(self.home / "tools")), result.stderr)

    def test_no_script_stops_on_an_unset_variable(self):
        # Every script that sources winsteam-env.sh under `set -u`, each in
        # a mode that writes nothing outside HOME.
        calls = (
            ("gen-game-shortcuts.sh", (), {"DRY_RUN": "1"}),
            ("install-prefix-graphics.sh", (), {"DRY_RUN": "1"}),
            ("reapply-wineland-patches.sh", ("--check",), {}),
            ("run-winsteam-safe.sh", (), {}),
            ("winsteam-game.sh", (), {}),
            ("winsteam-run-in-prefix.sh", (), {}),
            ("winsteam-runtime.sh", ("status",), {}),
            ("winsteam-selfupdate.sh", ("version",), {}),
            ("winsteam-setup.sh", ("preflight",), {}),
            ("winsteam-stop.sh", ("--status",), {}),
            ("winsteam-update.sh", ("env",), {}),
            ("winsteam-url-handler.sh", (), {}),
        )
        for name, args, extra in calls:
            with self.subTest(script=name):
                result = self.run_script(name, *args, **extra)

                for said in UNSET:
                    self.assertNotIn(said, result.stderr)

    def test_the_status_report_says_what_runs(self):
        result = self.run_script("winsteam-stop.sh", "--status")

        self.assertEqual(result.stderr, "")
        self.assertIn("prefix :", result.stdout)

    def test_setup_says_no_steam_installation_was_found(self):
        result = self.run_script("winsteam-setup.sh", "preflight")

        self.assertIn("a Steam installation (none was found; "
                      "WINSTEAM_STEAM_ROOT names one)", result.stdout)
        self.assertNotEqual(result.returncode, 0)


class NoSteamFolderWriterTests(WithoutSteamTestCase):
    """The scripts that write into a folder of the Steam installation stop
    first and say why, rather than write where an empty folder name puts
    them."""

    def test_a_client_start_stops_and_says_so(self):
        result = self.run_script("run-winsteam-safe.sh")

        self.assertEqual(result.returncode, 2, result.stderr)
        # Said once, and nothing after it: the start ends there.
        self.assertEqual(result.stderr.strip(), f"NOT LAUNCHING: {NO_STEAM}.")

    def test_an_update_stops_before_it_looks_for_the_build(self):
        result = self.run_script("winsteam-update.sh", "update", "a-tag")

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stderr.strip(), f"ERROR: {NO_STEAM}")

    def test_the_runtime_stops_and_leaves_the_working_folder_alone(self):
        for command in ("ensure", "update"):
            with self.subTest(command=command):
                result = self.run_script("winsteam-runtime.sh", command)

                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stderr.strip(), f"ERROR: {NO_STEAM}")
                self.assertEqual(list(self.work.iterdir()), [])


class NoBuildTests(WithoutSteamTestCase):
    """A Steam folder with no build in it. winsteam-env.sh named the compat
    folder itself as the build's folder then, where env.py has tool_dir
    None, and a client start said the compatibility patches do not fit
    "this Proton build ()"."""

    def setUp(self):
        super().setUp()
        self.steam = self.home / "steam"
        (self.steam / "steamapps").mkdir(parents=True)
        self.compat = self.steam / "compatibilitytools.d"
        self.compat.mkdir()

    def resolved(self, **extra):
        result = subprocess.run(
            ["sh", "-c",
             'set -u; . "$1"; printf "%s|%s" "$WINSTEAM_TOOL" "$WINSTEAM_TOOL_DIR"',
             "_", str(ROOT / "winsteam-env.sh")],
            capture_output=True, text=True, timeout=30, cwd=self.work,
            env=shell_environment(self.home, **extra))
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        return result.stdout

    def test_an_empty_compat_folder_gives_no_build_folder(self):
        self.assertEqual(self.resolved(WINSTEAM_STEAM_ROOT=str(self.steam)), "|")

    def test_a_build_named_with_no_compat_folder_gives_none_either(self):
        # No Steam folder found, so nowhere to look for the build named.
        self.assertEqual(self.resolved(WINSTEAM_TOOL="a-build"), "a-build|")

    def test_an_installed_build_is_its_folder(self):
        (self.compat / "a-build").mkdir()
        (self.compat / "a-build" / "proton").write_text("#!/bin/sh\n")

        self.assertEqual(self.resolved(WINSTEAM_STEAM_ROOT=str(self.steam)),
                         f"a-build|{self.compat / 'a-build'}")

    def test_a_client_start_says_no_build_is_installed(self):
        result = self.run_script("run-winsteam-safe.sh",
                                 WINSTEAM_STEAM_ROOT=str(self.steam))

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stderr.strip().splitlines(), [
            f"NOT LAUNCHING: no Proton build is installed in {self.compat}.",
            "Install one: winsteam-update.sh update (or WinSteam Settings)."])

    def test_the_patch_check_says_no_build_was_found(self):
        result = self.run_script("reapply-wineland-patches.sh", "--check",
                                 WINSTEAM_STEAM_ROOT=str(self.steam))

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stderr.strip(),
                         "ERROR: no Proton build was found or named")


if __name__ == "__main__":
    unittest.main()
