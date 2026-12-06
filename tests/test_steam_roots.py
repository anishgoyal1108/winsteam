"""Where a Steam installation is looked for by a launch, by the shell scripts and by the wizard."""
import os
import shutil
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
# What a Steam folder may hold; a client that never signed in has the last two alone.
SIGNS = ("steamapps", "userdata", "config", "steam.sh")
# What winsteam-env.sh runs, for a PATH that holds these and no flatpak.
SHELL_TOOLS = ("sh", "ls", "wc", "dirname", "sed", "awk", "head", "grep", "tr", "cat")
# The sh of the machine that runs the tests, which a PATH made for a test does not change.
SH = shutil.which("sh") or "/bin/sh"
LIST = '. "$1/winsteam-env.sh"; winsteam_library_list'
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


def shell_markers():
    """The names winsteam-env.sh takes for the sign of an installation."""
    start = "for _ws_m in "
    line = next((line.strip() for line in (ROOT / "winsteam-env.sh").read_text().splitlines()
                 if line.strip().startswith(start)), start)
    return line[len(start):].split(";")[0].split()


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

    def flatpak_command(self):
        (self.tools / "flatpak").write_text("#!/bin/sh\nexit 0\n")
        (self.tools / "flatpak").chmod(0o755)

    def path_without_flatpak(self):
        folder = self.base / "plain"
        folder.mkdir()
        for name in SHELL_TOOLS:
            (folder / name).symlink_to(shutil.which(name))
        return str(folder)

    def flatpak_has(self, installation, app=APP):
        """The folder Flatpak keeps for an installed app, in one of its installations."""
        (installation / "app" / app / "current").mkdir(parents=True)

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

    def shell(self, script, home, variables):
        """The lines a script prints after it sourced winsteam-env.sh."""
        variables = dict(variables)
        folder = variables.pop("cwd", None)
        environment = self.environment(home or self.home, variables)
        environment.update(WINSTEAM_HOME=str(ROOT), WINSTEAM_PYTHON=sys.executable,
                           WINSTEAM_PYTHON_CHECKED=sys.executable)
        done = subprocess.run([SH, "-u", "-c", script, "_", str(ROOT)], env=environment,
                              capture_output=True, text=True, timeout=30, cwd=folder)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return done.stdout.split("\n")[:-1]

    def shell_view(self, home=None, **variables):
        """(Steam root, Flatpak mode) as a script that sources winsteam-env.sh sees them."""
        root, mode = self.shell(SHOW, home, variables)
        return root, mode

    def libraries(self, home=None, **variables):
        """The libraries a session mounts, after holding Python and the shell to one list."""
        named = {key: value for key, value in variables.items() if key != "cwd"}
        with patch.dict(os.environ, self.environment(home or self.home, named), clear=True):
            resolved = winsteam.env.Env()
            resolved._resolve()
            listed = [str(path) for path in resolved.library_roots]
        self.assertEqual(self.shell(LIST, home, variables), listed)
        return listed

    def detected(self, home=None):
        """The folders the wizard reports."""
        with patch.dict(os.environ, self.environment(home or self.home, {}), clear=True):
            return [found["path"] for found in detect.detect()]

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


class NeverSignedInTests(RootCase):
    """A client that was started and never signed in has no library yet, and is an installation."""

    def bare(self, relative, *signs, home=None):
        """A Steam folder that holds only the named things, each as the client makes it."""
        root = (home or self.home) / relative
        root.mkdir(parents=True)
        for sign in signs:
            if sign == "steam.sh":
                (root / sign).write_text("")
            else:
                (root / sign).mkdir()
        return root

    def test_the_shell_and_the_wizard_know_the_signs_python_knows(self):
        self.assertEqual(getattr(winsteam.env, "STEAM_ROOT_MARKERS", None), SIGNS)
        self.assertEqual(shell_markers(), list(SIGNS))
        self.assertIs(detect.MARKERS, winsteam.env.STEAM_ROOT_MARKERS)

    def test_a_client_with_its_settings_and_no_library_is_the_root(self):
        root = self.bare(NATIVE, "config", "steam.sh")

        self.assertEqual(self.both(), (str(root), "0"))
        self.assertEqual(self.detected(), [str(root)])
        self.assertEqual(self.libraries(), [str(root)])

    def test_any_one_sign_is_enough(self):
        for sign in SIGNS:
            with self.subTest(sign=sign), tempfile.TemporaryDirectory() as directory:
                home = Path(os.path.realpath(directory))
                root = self.bare(DEBIAN, sign, home=home)

                self.assertEqual(self.both(home), (str(root), "0"))
                self.assertEqual(self.detected(home), [str(root)])

    def test_a_folder_with_none_of_the_signs_is_no_installation(self):
        root = self.bare(NATIVE)
        (root / "ubuntu12_32").mkdir()
        (root / "steamapps.old").mkdir()
        (root / "steam.sh.txt").write_text("")

        self.assertEqual(self.both(), ("", "0"))
        self.assertEqual(self.detected(), [])

    def test_a_library_without_a_game_beats_an_earlier_client_that_never_signed_in(self):
        self.bare(NATIVE, "userdata", "config", "steam.sh")
        later = self.steam(DEBIAN)

        self.assertEqual(self.both(), (str(later), "0"))

    def test_a_file_named_like_the_library_folder_is_no_library(self):
        earlier = self.bare(NATIVE)
        (earlier / "steamapps").write_text("")
        later = self.steam(DEBIAN)

        self.assertEqual(self.both(), (str(later), "0"))
        shutil.rmtree(later)
        self.assertEqual(self.both(), (str(earlier), "0"))

    def test_of_two_that_never_signed_in_the_earlier_folder_wins(self):
        earlier = self.bare(OLDER, "config")
        self.bare(SNAP, "userdata", "config", "steam.sh")

        self.assertEqual(self.both(), (str(earlier), "0"))

    def test_its_links_lead_to_its_one_folder(self):
        root = self.bare(NATIVE, "config", "steam.sh")
        self.link(OLDER, root)
        self.link(".steam/root", root)

        self.assertEqual(self.both(), (str(root), "0"))
        self.assertEqual(self.detected(), [str(root)])

    def test_what_an_uninstalled_flatpak_left_is_still_no_installation(self):
        self.flatpak_command()
        self.bare(FLATPAK, "userdata", "config", "steam.sh")

        self.assertEqual(self.both(), ("", "0"))

    def test_an_installed_flatpak_that_never_signed_in_is_the_flatpak_root(self):
        self.flatpak_command()
        self.flatpak_has(self.flatpak_user)
        root = self.bare(FLATPAK, "config")

        self.assertEqual(self.both(), (str(root), "1"))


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
        self.flatpak_command()
        self.flatpak_has(self.flatpak_user)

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


class LeftoverFlatpakTests(RootCase):
    """What an uninstalled Steam Flatpak left in the home folder does not switch Flatpak mode on."""

    def test_a_leftover_folder_with_more_games_loses_to_the_installed_steam(self):
        self.flatpak_command()
        self.steam(FLATPAK, games=5)
        native = self.steam(NATIVE, games=1)

        self.assertEqual(self.both(), (str(native), "0"))

    def test_a_leftover_folder_alone_is_no_installation(self):
        self.flatpak_command()
        self.steam(FLATPAK, games=5)
        self.steam(FLATPAK_DATA, games=5)

        self.assertEqual(self.both(), ("", "0"))

    def test_the_app_in_the_users_installation_makes_it_the_flatpak_root(self):
        self.flatpak_command()
        self.flatpak_has(self.flatpak_user)
        sandboxed = self.steam(FLATPAK, games=5)
        self.steam(NATIVE, games=1)

        self.assertEqual(self.both(), (str(sandboxed), "1"))

    def test_the_app_in_the_system_installation_does_too(self):
        self.flatpak_command()
        self.flatpak_has(self.flatpak_system)
        sandboxed = self.steam(FLATPAK, games=5)
        self.steam(NATIVE, games=1)

        self.assertEqual(self.both(), (str(sandboxed), "1"))

    def test_the_users_installation_is_found_below_the_data_folder(self):
        self.flatpak_command()
        self.flatpak_has(self.base / "data" / "flatpak")
        sandboxed = self.steam(FLATPAK, games=1)
        self.flatpak_user.mkdir()

        self.assertEqual(self.both(FLATPAK_USER_DIR="", XDG_DATA_HOME=str(self.base / "data")),
                         (str(sandboxed), "1"))

    def test_without_a_data_folder_named_it_is_found_in_the_home_folder(self):
        self.flatpak_command()
        self.flatpak_has(self.home / ".local" / "share" / "flatpak")
        sandboxed = self.steam(FLATPAK, games=1)

        self.assertEqual(self.both(FLATPAK_USER_DIR=""), (str(sandboxed), "1"))

    def test_another_app_installed_is_not_the_steam_app(self):
        self.flatpak_command()
        self.flatpak_has(self.flatpak_user, "org.example.Other")
        self.steam(FLATPAK, games=5)
        native = self.steam(NATIVE)

        self.assertEqual(self.both(), (str(native), "0"))

    def test_the_app_named_in_the_settings_is_the_one_asked_about(self):
        self.flatpak_command()
        self.flatpak_has(self.flatpak_user, "org.example.Steam")
        sandboxed = self.steam(FLATPAK, games=1)

        self.assertEqual(self.both(WINSTEAM_FLATPAK_APP="org.example.Steam"),
                         (str(sandboxed), "1"))

    def test_without_the_flatpak_command_nothing_of_flatpak_counts(self):
        self.flatpak_has(self.flatpak_user)
        self.flatpak_has(self.flatpak_system)
        self.steam(FLATPAK, games=5)
        native = self.steam(NATIVE, games=1)

        self.assertEqual(self.both(PATH=self.path_without_flatpak()), (str(native), "0"))

    def test_a_named_leftover_folder_is_a_root_outside_the_sandbox(self):
        self.flatpak_command()
        leftover = self.steam(FLATPAK, games=5)

        self.assertEqual(self.both(WINSTEAM_STEAM_ROOT=str(leftover)), (str(leftover), "0"))

    def test_a_named_folder_of_the_installed_app_is_in_the_sandbox(self):
        self.flatpak_command()
        self.flatpak_has(self.flatpak_system)
        sandboxed = self.steam(FLATPAK)

        self.assertEqual(self.both(WINSTEAM_STEAM_ROOT=str(sandboxed)), (str(sandboxed), "1"))

    def test_flatpak_mode_named_in_the_settings_is_believed(self):
        native = self.steam(NATIVE)

        self.assertEqual(self.both(WINSTEAM_FLATPAK="1", PATH=self.path_without_flatpak()),
                         (str(native), "1"))
        self.flatpak_command()
        self.flatpak_has(self.flatpak_user)
        sandboxed = self.steam(FLATPAK, games=3)
        self.assertEqual(self.both(WINSTEAM_FLATPAK="0"), (str(sandboxed), "0"))

    def test_an_app_folder_without_a_current_version_is_not_an_installed_app(self):
        self.flatpak_command()
        (self.flatpak_user / "app" / APP).mkdir(parents=True)
        (self.flatpak_system / "app" / APP).mkdir(parents=True)
        self.steam(FLATPAK, games=5)
        native = self.steam(NATIVE)

        self.assertEqual(self.both(), (str(native), "0"))

    def test_the_installed_app_does_not_put_a_native_root_in_the_sandbox(self):
        self.flatpak_command()
        self.flatpak_has(self.flatpak_user)
        self.steam(FLATPAK, games=1)
        native = self.steam(NATIVE, games=3)

        self.assertEqual(self.both(), (str(native), "0"))


class LinkedHomeTests(RootCase):
    """A home folder reached through a link: every part names a folder by one path."""

    def setUp(self):
        super().setUp()
        self.linked = self.base / "linked-home"
        self.linked.symlink_to(self.home)

    def test_the_launcher_and_the_wizard_name_one_root(self):
        self.steam(NATIVE, games=1)

        root, _mode = self.both(self.linked)

        self.assertEqual(self.detected(self.linked), [root])
        self.assertEqual(root, str(self.home / NATIVE))

    def test_the_wizard_names_the_folder_a_debian_packages_links_lead_to(self):
        self.steam(DEBIAN, games=1)
        self.link(OLDER, "debian-installation")
        self.link(".steam/root", "debian-installation")

        self.assertEqual(self.detected(), [str(self.home / DEBIAN)])
        self.assertEqual(self.detected(), [self.both()[0]])

    def test_the_wizard_keeps_the_flatpak_spelling_of_a_root_that_leads_out(self):
        self.flatpak_command()
        self.flatpak_has(self.flatpak_user)
        self.link(FLATPAK, self.steam("disk/Steam", games=1))

        self.assertEqual(self.detected(), [str(self.home / FLATPAK)])
        self.assertEqual(self.detected(), [self.both()[0]])

    def test_a_library_named_through_the_link_is_listed_once(self):
        self.steam(NATIVE, games=1)
        self.steam("Games")
        named = f"{self.linked}/{NATIVE}:{self.linked}/Games:{self.home}/Games"

        self.assertEqual(self.libraries(self.linked, WINSTEAM_LIBRARIES=named),
                         [str(self.home / NATIVE), f"{self.linked}/Games"])

    def test_a_named_root_is_not_a_library_again_by_its_other_name(self):
        self.steam(NATIVE)
        typed = f"{self.linked}/{NATIVE}"

        self.assertEqual(
            self.libraries(WINSTEAM_STEAM_ROOT=typed,
                           WINSTEAM_LIBRARIES=f"{self.home}/{NATIVE}:{typed}"),
            [typed])

    def test_a_folder_that_is_not_there_is_listed_once_too(self):
        root = self.steam(NATIVE)
        missing = f"{self.base}/gone/a:{self.base}/gone/a:{self.base}/gone/b"

        self.assertEqual(self.libraries(WINSTEAM_LIBRARIES=missing),
                         [str(root), f"{self.base}/gone/a", f"{self.base}/gone/b"])

    def test_without_a_root_the_folder_a_script_runs_in_is_still_a_library(self):
        library = self.steam("Games")

        self.assertEqual(self.libraries(WINSTEAM_LIBRARIES=str(library), cwd=library),
                         [str(library)])

    def test_libraries_that_differ_are_all_listed(self):
        root = self.steam(NATIVE)
        first, second = self.steam("Games"), self.steam("More")

        self.assertEqual(self.libraries(WINSTEAM_LIBRARIES=f"{first}:{second}"),
                         [str(root), str(first), str(second)])


class LinkedDriveTests(RootCase):
    """A library keeps its drive letter whichever way its folder is named."""

    def setUp(self):
        super().setUp()
        self.linked = self.base / "linked-home"
        self.linked.symlink_to(self.home)
        self.prefix = self.base / "prefix"
        self.drives = self.prefix / "pfx" / "dosdevices"
        self.drives.mkdir(parents=True)
        (self.home / "Games").mkdir()

    def letters(self, *folders):
        return [letter for _path, letter in
                winsteam.env.assign_drive_letters(list(folders), self.prefix)]

    def test_a_library_named_through_a_link_keeps_the_drive_of_its_folder(self):
        (self.drives / "f:").symlink_to(self.home)

        self.assertEqual(self.letters(self.linked / "Games"), ["f"])

    def test_two_names_of_one_folder_share_a_letter(self):
        self.assertEqual(self.letters(self.home / "Games", self.linked / "More"), ["d", "d"])

    def test_folders_that_differ_get_letters_of_their_own(self):
        self.assertEqual(self.letters(self.home / "Games", self.base / "disk" / "Games"),
                         ["d", "e"])

    def test_the_library_is_returned_as_it_was_named(self):
        named = self.linked / "Games"

        self.assertEqual(winsteam.env.assign_drive_letters([named], self.prefix),
                         [(str(named), "d")])
