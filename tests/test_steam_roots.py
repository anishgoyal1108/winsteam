"""Where a Steam installation is looked for by a launch, by the shell scripts and by the wizard."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import winsteam.env
from winsteam import detect

ROOT = Path(__file__).resolve().parent.parent
APP = "com.valvesoftware.Steam"
FLATPAK = f".var/app/{APP}/.local/share/Steam"
FLATPAK_DATA = f".var/app/{APP}/data/Steam"
NATIVE = ".local/share/Steam"
OLDER = ".steam/steam"
DEBIAN = ".steam/debian-installation"
SNAP = "snap/steam/common/.local/share/Steam"
SHOW = '. "$1/winsteam-env.sh"; printf "%s\\n%s\\n" "$WINSTEAM_STEAM_ROOT" "$WINSTEAM_FLATPAK"'


def shell_candidates():
    """The folders winsteam-env.sh looks in, in its order."""
    lines = (ROOT / "winsteam-env.sh").read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "for _c in \\")
    found = []
    for line in lines[start + 1:]:
        if line.strip() == "do":
            break
        found.append(line.strip().rstrip("\\").strip().strip('"'))
    return found


class RootCase(unittest.TestCase):

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(os.path.realpath(directory.name))
        self.home = self.base / "home"
        self.home.mkdir()
        self.tools = self.base / "tools"
        self.tools.mkdir()
        self.flatpak_user = self.base / "flatpak-user"
        self.flatpak_system = self.base / "flatpak-system"

    def steam(self, relative, games=0, home=None):
        apps = (home or self.home) / relative / "steamapps"
        apps.mkdir(parents=True)
        for number in range(games):
            (apps / f"appmanifest_{number}.acf").write_text("")
        return apps.parent

    def link(self, relative, target):
        (self.home / relative).parent.mkdir(parents=True, exist_ok=True)
        (self.home / relative).symlink_to(target)

    def environment(self, home, variables):
        environment = {
            "HOME": str(home), "PATH": f"{self.tools}:/usr/bin:/bin",
            "FLATPAK_USER_DIR": str(self.flatpak_user),
            "FLATPAK_SYSTEM_DIR": str(self.flatpak_system),
            "WINSTEAM_CONFIG": str(self.base / "no-config"),
        }
        environment.update(variables)
        return environment

    def python_view(self, home=None, **variables):
        """(Steam root, Flatpak mode) as the Python side resolves them."""
        with patch.dict(os.environ, self.environment(home or self.home, variables), clear=True):
            resolved = winsteam.env.Env()
            resolved._resolve()
        return (str(resolved.steam_root) if resolved.steam_root else "",
                "1" if resolved.flatpak else "0")

    def shell_view(self, home=None, **variables):
        """(Steam root, Flatpak mode) as a script that sources winsteam-env.sh sees them."""
        environment = self.environment(home or self.home, variables)
        environment.update(WINSTEAM_HOME=str(ROOT), WINSTEAM_PYTHON=sys.executable,
                           WINSTEAM_PYTHON_CHECKED=sys.executable)
        done = subprocess.run(["sh", "-u", "-c", SHOW, "_", str(ROOT)], env=environment,
                              capture_output=True, text=True, timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        root, mode = done.stdout.split("\n")[:2]
        return root, mode

    def both(self, home=None, **variables):
        """What Python and the shell resolve, after holding the two to one answer."""
        python = self.python_view(home, **variables)
        self.assertEqual(self.shell_view(home, **variables), python)
        return python


class OneListTests(RootCase):
    """A launch, the scripts and the wizard look in the same folders."""

    def test_the_shell_looks_where_python_does_in_the_same_order(self):
        self.assertEqual(shell_candidates(), list(winsteam.env.STEAM_ROOT_CANDIDATES))

    def test_the_wizard_offers_exactly_those_folders(self):
        with patch.dict(os.environ, {"HOME": str(self.home)}):
            offered = [path for path, _kind in detect.candidate_roots()]

        self.assertEqual(
            offered, [self.home / rel for rel in winsteam.env.STEAM_ROOT_CANDIDATES])

    def test_the_wizard_says_how_each_was_installed(self):
        with patch.dict(os.environ, {"HOME": str(self.home)}):
            kinds = {str(path.relative_to(self.home)): kind
                     for path, kind in detect.candidate_roots()}

        self.assertEqual(
            kinds, {FLATPAK: "flatpak", FLATPAK_DATA: "flatpak", NATIVE: "native",
                    OLDER: "native", ".steam/root": "native", DEBIAN: "native",
                    SNAP: "snap"})

    def test_the_folders_of_a_debian_package_and_of_the_snap_are_looked_in(self):
        for relative in (".steam/root", DEBIAN, SNAP):
            with self.subTest(relative=relative):
                self.assertIn(relative, winsteam.env.STEAM_ROOT_CANDIDATES)

    def test_the_hint_for_a_folder_picked_by_hand_names_the_debian_folder(self):
        self.assertIn("~/" + DEBIAN, detect.HINT)


class EveryFolderTests(RootCase):
    """Each folder alone is found, and comes out the same in Python and in the shell."""

    def test_an_installation_in_any_one_folder_is_the_root(self):
        for relative in (NATIVE, OLDER, ".steam/root", DEBIAN, SNAP):
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as directory:
                home = Path(os.path.realpath(directory))
                self.steam(relative, home=home)

                self.assertEqual(self.both(home), (str(home / relative), "0"))

    def test_the_folder_with_the_most_games_wins_wherever_it_is(self):
        self.steam(NATIVE, games=1)
        self.steam(SNAP, games=3)
        self.steam(DEBIAN, games=2)

        self.assertEqual(self.both(), (str(self.home / SNAP), "0"))

    def test_an_earlier_folder_wins_a_tie(self):
        self.steam(OLDER, games=2)
        self.steam(DEBIAN, games=2)

        self.assertEqual(self.both(), (str(self.home / OLDER), "0"))

    def test_a_named_root_is_used_as_it_was_typed(self):
        self.steam(DEBIAN, games=2)
        self.link(OLDER, "debian-installation")
        typed = str(self.home / OLDER)

        self.assertEqual(self.both(WINSTEAM_STEAM_ROOT=typed), (typed, "0"))


class LinkedRootTests(RootCase):
    """A root reached through a link comes out as the folder it leads to."""

    def test_the_links_of_a_debian_package_lead_to_its_one_folder(self):
        self.steam(DEBIAN, games=2)
        self.link(OLDER, "debian-installation")
        self.link(".steam/root", "debian-installation")

        self.assertEqual(self.both(), (str(self.home / DEBIAN), "0"))

    def test_the_links_of_a_native_install_lead_to_its_one_folder(self):
        self.steam(NATIVE, games=2)
        self.link(OLDER, self.home / NATIVE)
        self.link(".steam/root", self.home / NATIVE)

        self.assertEqual(self.both(), (str(self.home / NATIVE), "0"))

    def test_only_a_link_leaves_the_folder_behind_it(self):
        elsewhere = self.steam("disk/Steam", games=1)
        self.link(OLDER, elsewhere)

        self.assertEqual(self.both(), (str(elsewhere), "0"))

    def test_a_home_reached_through_a_link_gives_the_folder_itself(self):
        self.steam(NATIVE, games=1)
        linked = self.base / "linked-home"
        linked.symlink_to(self.home)

        self.assertEqual(self.both(linked), (str(self.home / NATIVE), "0"))


class FlatpakRootTests(RootCase):
    """A root in the Steam Flatpak's own folder says so, also when it is reached through a link."""

    def setUp(self):
        super().setUp()
        (self.flatpak_user / "app" / APP / "current").mkdir(parents=True)
        (self.tools / "flatpak").write_text("#!/bin/sh\nexit 0\n")
        (self.tools / "flatpak").chmod(0o755)

    def test_the_flatpak_folder_is_a_flatpak_root(self):
        self.steam(FLATPAK, games=1)

        self.assertEqual(self.both(), (str(self.home / FLATPAK), "1"))

    def test_a_link_inside_the_apps_folder_gives_the_folder_it_leads_to(self):
        self.steam(FLATPAK_DATA, games=1)
        self.link(f".var/app/{APP}/.local/share", "../data")

        self.assertEqual(self.both(), (str(self.home / FLATPAK_DATA), "1"))

    def test_a_link_out_of_the_apps_folder_keeps_the_spelling_that_says_flatpak(self):
        elsewhere = self.steam("disk/Steam", games=1)
        self.link(FLATPAK, elsewhere)

        self.assertEqual(self.both(), (str(self.home / FLATPAK), "1"))
