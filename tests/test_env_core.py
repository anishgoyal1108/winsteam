import io
import contextlib
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import winsteam.env
import winsteam_compat
from winsteam.env import assign_drive_letters, windows_path_for
from winsteam.game_env.catalog import (
    AMD_ONLY,
    APP_MANAGED_NAMES,
    DEFAULT_VALUES,
    RENDERER_MANAGED_NAMES,
    COMMON_NAMES,
    D7VK_UNSUPPORTED,
    LAYER_NAMES,
    MESA_NAMES,
    RDNA4_ONLY,
    SAREK_UNSUPPORTED,
    SHADER_CACHE_NAMES,
    VERSIONED_UPGRADES,
    D7VK_NAMES,
    D7VK_ONLY,
    DXVK_NAMES,
    DXVK_ONLY,
    KNOWN_NAMES,
    MANAGED_GPU_NAMES,
    NATIVE_STEAM_INERT,
    NVAPI_NAMES,
    NVIDIA_ONLY,
    PROTON_NAMES,
    RETIRED,
    SAREK_NAMES,
    SHARED_DXGI,
    VKD3D_NAMES,
    VKD3D_ONLY,
    WINE_NAMES,
    WINED3D_ONLY,
)
from winsteam.game_env.options import (
    ALL_RENDERERS,
    DXVK_RENDERERS,
    ENV_CATEGORY_ORDER,
    ENV_OPTIONS,
    OPTION_BY_KEY,
    OPTION_BY_PAIR,
    PROTON_CONFIG_NOTE,
    VALUED_KEYS,
    is_curated,
    option_supported,
    env_options_for_renderer,
)
from winsteam.game_env.issues import group_environment_issues
from winsteam.severity import ConfigIssue, group_by_severity
from winsteam.game_env.validation import (
    CONFLICT,
    UNKNOWN,
    EnvEntry,
    EnvIssue,
    validate_environment,
)


FLATPAK_ROOT = ".var/app/com.valvesoftware.Steam/.local/share/Steam"
NATIVE_ROOT = ".local/share/Steam"


def build_env(home, **variables):
    """An Env resolved against a throwaway home and nothing else."""
    environment = {"HOME": str(home)}
    environment.update({k: v for k, v in variables.items() if v is not None})
    with patch.dict(os.environ, environment, clear=True):
        resolved = winsteam.env.Env()
        # Resolution is lazy; force it while the replacement environment is
        # still in place.
        resolved._resolve()
        return resolved


def make_steam_root(home, relative, games=0):
    apps = Path(home) / relative / "steamapps"
    apps.mkdir(parents=True)
    for index in range(games):
        (apps / f"appmanifest_{index}.acf").write_text("")
    return apps.parent


# What patches/10-proton-native-steam.sh leaves in a proton script: the log
# line that winsteam_compat.PROTON_MARKER looks for.
PATCHED_PROTON = (
    "#!/usr/bin/env python3\n"
    'log("PROTON_NATIVE_STEAM: bypassing builtin steam.exe stub")\n'
)
# What stock proton-salkim carries on its own (proton:1675-1680 in
# wineland-11.0-20261124). It names the same variable and is not the patch.
STOCK_SALKIM_PROTON = (
    "#!/usr/bin/env python3\n"
    'if os.environ.get("PROTON_NATIVE_STEAM", "0") == "1":\n'
    '    self.dlloverrides.pop("steam.exe", None)\n'
    '    self.env["PROTON_DISABLE_LSTEAMCLIENT"] = "1"\n'
)


def make_compat_tool(compat_dir, name, patched=False, mtime=None,
                     launcher_text=None):
    directory = compat_dir / name
    directory.mkdir(parents=True)
    launcher = directory / "proton"
    if launcher_text is None:
        launcher_text = PATCHED_PROTON if patched else "#!/usr/bin/env python3\n"
    launcher.write_text(launcher_text)
    if mtime is not None:
        os.utime(directory, (mtime, mtime))
    return directory


class EnvResolutionTests(unittest.TestCase):
    """The documented order is environment, then config file, then default."""

    def test_environment_beats_config_file_which_beats_the_default(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            config = home / "config"
            config.write_text("WINSTEAM_REPO=from/config\n")

            self.assertEqual(
                build_env(home, WINSTEAM_CONFIG=str(config)).repo,
                "from/config",
            )
            self.assertEqual(
                build_env(
                    home,
                    WINSTEAM_CONFIG=str(config),
                    WINSTEAM_REPO="from/environment",
                ).repo,
                "from/environment",
            )
            self.assertEqual(
                build_env(home).repo, "nanomatters/proton-salkim"
            )

    def test_config_is_read_from_the_xdg_location_by_default(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            config = home / "xdg" / "winsteam" / "config"
            config.parent.mkdir(parents=True)
            config.write_text("WINSTEAM_APPID=4242\n")

            resolved = build_env(home, XDG_CONFIG_HOME=str(home / "xdg"))

            self.assertEqual(resolved.appid, "4242")
            self.assertTrue(str(resolved.prefix).endswith("prefix-4242/pfx"))

    def test_config_ignores_comments_blanks_and_foreign_names(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            config = home / "config"
            config.write_text(
                "\n"
                "# WINSTEAM_APPID=commented\n"
                "   \n"
                "PATH=/should/not/be/read\n"
                "WINSTEAM_APPID_WITHOUT_VALUE\n"
                "  WINSTEAM_APPID=1234  \n"
                "WINSTEAM_REPO=owner/name\n"
            )

            resolved = build_env(home, WINSTEAM_CONFIG=str(config))

            self.assertEqual(resolved.appid, "1234")
            self.assertEqual(resolved.repo, "owner/name")

    def test_config_values_keep_every_character_after_the_first_equals(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            config = home / "config"
            config.write_text("WINSTEAM_REPO=owner/name=with=equals\n")

            self.assertEqual(
                build_env(home, WINSTEAM_CONFIG=str(config)).repo,
                "owner/name=with=equals",
            )

    def test_an_unreadable_config_falls_back_to_the_defaults(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            missing = home / "does-not-exist" / "config"
            unreadable = home / "config-directory"
            unreadable.mkdir()

            for candidate in (missing, unreadable):
                resolved = build_env(home, WINSTEAM_CONFIG=str(candidate))
                self.assertEqual(resolved.appid, "9999998")

    def test_state_log_and_cache_follow_the_xdg_base_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)

            default = build_env(home)
            self.assertEqual(default.state, home / ".local/state/winsteam")
            self.assertEqual(default.log_dir, default.state / "logs")
            self.assertEqual(default.cache, home / ".cache/winsteam")

            moved = build_env(
                home,
                XDG_STATE_HOME=str(home / "state"),
                XDG_CACHE_HOME=str(home / "cache"),
            )
            self.assertEqual(moved.state, home / "state" / "winsteam")
            self.assertEqual(moved.log_dir, moved.state / "logs")
            self.assertEqual(moved.cache, home / "cache" / "winsteam")

    def test_log_dir_can_be_moved_without_moving_the_state_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)

            resolved = build_env(home, WINSTEAM_LOG_DIR=str(home / "logs"))

            self.assertEqual(resolved.log_dir, home / "logs")
            self.assertEqual(resolved.state, home / ".local/state/winsteam")


class SteamRootSelectionTests(unittest.TestCase):
    """Game count decides, not packaging: a leftover Flatpak must not win."""

    def test_the_installation_with_the_most_games_wins(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            make_steam_root(home, FLATPAK_ROOT, games=1)
            native = make_steam_root(home, NATIVE_ROOT, games=7)

            self.assertEqual(build_env(home).steam_root, native)

    def test_candidate_order_only_breaks_a_tie(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            flatpak = make_steam_root(home, FLATPAK_ROOT, games=3)
            make_steam_root(home, NATIVE_ROOT, games=3)

            self.assertEqual(build_env(home).steam_root, flatpak)

    def test_a_candidate_without_steamapps_is_not_an_installation(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / FLATPAK_ROOT).mkdir(parents=True)
            native = make_steam_root(home, NATIVE_ROOT, games=0)

            self.assertEqual(build_env(home).steam_root, native)

    def test_no_installation_leaves_the_root_unset(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)

            resolved = build_env(home)

            self.assertIsNone(resolved.steam_root)
            self.assertIsNone(resolved.compat_dir)
            self.assertEqual(resolved.library_roots, [])

    def test_an_explicit_root_overrides_the_detected_one(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            make_steam_root(home, NATIVE_ROOT, games=9)
            chosen = home / "elsewhere" / "Steam"

            resolved = build_env(home, WINSTEAM_STEAM_ROOT=str(chosen))

            self.assertEqual(resolved.steam_root, chosen)
            self.assertEqual(
                resolved.compat_dir, chosen / "compatibilitytools.d"
            )

    def test_flatpak_is_decided_by_the_selected_root_not_the_app_id(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            sandboxed = home / ".var/app/org.example.Steam/data/Steam"

            self.assertTrue(
                build_env(home, WINSTEAM_STEAM_ROOT=str(sandboxed)).flatpak
            )
            self.assertFalse(
                build_env(
                    home, WINSTEAM_STEAM_ROOT=str(home / "Steam")
                ).flatpak
            )

    def test_an_explicit_flatpak_flag_overrides_the_path_rule(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            native = home / "Steam"

            self.assertTrue(
                build_env(
                    home,
                    WINSTEAM_STEAM_ROOT=str(native),
                    WINSTEAM_FLATPAK="1",
                ).flatpak
            )
            self.assertFalse(
                build_env(
                    home,
                    WINSTEAM_STEAM_ROOT=str(home / FLATPAK_ROOT),
                    WINSTEAM_FLATPAK="0",
                ).flatpak
            )


class CompatToolSelectionTests(unittest.TestCase):
    """A stock Proton starts but cannot run the Windows client."""

    def test_a_patched_build_wins_over_a_newer_stock_build(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            root = make_steam_root(home, NATIVE_ROOT)
            compat = root / "compatibilitytools.d"
            make_compat_tool(compat, "patched-old", patched=True, mtime=1_000)
            make_compat_tool(compat, "stock-new", patched=False, mtime=2_000)

            resolved = build_env(home)

            self.assertEqual(resolved.tool, "patched-old")
            self.assertEqual(resolved.tool_dir, compat / "patched-old")

    def test_the_newest_build_is_used_when_none_is_patched(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            compat = make_steam_root(home, NATIVE_ROOT) / "compatibilitytools.d"
            make_compat_tool(compat, "older", mtime=1_000)
            make_compat_tool(compat, "newer", mtime=2_000)

            self.assertEqual(build_env(home).tool, "newer")

    def test_the_patch_marker_is_what_the_fixture_writes(self):
        """The fixture has to stay the thing the detector looks for.

        Stock proton-salkim names PROTON_NATIVE_STEAM without being patched,
        so the two launcher texts below are only worth anything while the
        marker tells them apart.
        """
        marker = winsteam_compat.PROTON_MARKER

        self.assertTrue(marker.search(PATCHED_PROTON))
        self.assertTrue(marker.search(
            'log("PROTON_NATIVE_STEAM: bypassing the builtin steam.exe stub")'
        ))
        self.assertIn("PROTON_NATIVE_STEAM", STOCK_SALKIM_PROTON)
        self.assertFalse(marker.search(STOCK_SALKIM_PROTON))

    def test_stock_salkim_naming_the_variable_does_not_count_as_patched(self):
        """A newer stock salkim must not displace an older patched build.

        The stock launcher reads PROTON_NATIVE_STEAM itself now, so a detector
        keyed on that string picked whichever build was newest and called it
        patched.
        """
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            compat = make_steam_root(home, NATIVE_ROOT) / "compatibilitytools.d"
            make_compat_tool(compat, "patched-old", patched=True, mtime=1_000)
            make_compat_tool(
                compat, "stock-salkim-new", mtime=2_000,
                launcher_text=STOCK_SALKIM_PROTON,
            )

            resolved = build_env(home)

            self.assertEqual(resolved.tool, "patched-old")
            self.assertEqual(resolved.tool_dir, compat / "patched-old")

    def test_the_newest_build_is_the_fallback_when_only_stock_salkim_exists(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            compat = make_steam_root(home, NATIVE_ROOT) / "compatibilitytools.d"
            make_compat_tool(
                compat, "stock-salkim-old", mtime=1_000,
                launcher_text=STOCK_SALKIM_PROTON,
            )
            make_compat_tool(compat, "plain-middle", mtime=1_500)
            make_compat_tool(
                compat, "stock-salkim-new", mtime=2_000,
                launcher_text=STOCK_SALKIM_PROTON,
            )

            self.assertEqual(build_env(home).tool, "stock-salkim-new")

    def test_a_directory_without_a_proton_launcher_is_not_a_compat_tool(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            compat = make_steam_root(home, NATIVE_ROOT) / "compatibilitytools.d"
            (compat / "leftover").mkdir(parents=True)
            (compat / "leftover" / "notes.txt").write_text("")
            make_compat_tool(compat, "real", mtime=1_000)

            self.assertEqual(build_env(home).tool, "real")

    def test_an_empty_compat_directory_leaves_no_build(self):
        # No build means no build directory: the compat folder itself is not
        # one, and every reader of tool_dir takes None for "nothing
        # configured".
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            compat = make_steam_root(home, NATIVE_ROOT) / "compatibilitytools.d"
            compat.mkdir()

            resolved = build_env(home)

            self.assertEqual(resolved.compat_dir, compat)
            self.assertEqual(resolved.tool, "")
            self.assertIsNone(resolved.tool_dir)
            self.assertEqual(resolved.installed_tag(), "")
            self.assertEqual(resolved.runtime_asked, "")

    def test_a_named_build_is_its_directory_whether_or_not_it_is_there(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            compat = home / "compat"
            compat.mkdir()

            resolved = build_env(home, WINSTEAM_COMPAT_DIR=str(compat),
                                 WINSTEAM_TOOL="not-unpacked-yet")

            self.assertEqual(resolved.tool_dir, compat / "not-unpacked-yet")

    @unittest.skipIf(os.geteuid() == 0, "root can read any file")
    def test_an_unreadable_launcher_counts_as_unpatched(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            compat = make_steam_root(home, NATIVE_ROOT) / "compatibilitytools.d"
            locked = make_compat_tool(compat, "locked", patched=True, mtime=1000)
            make_compat_tool(compat, "readable", patched=False, mtime=2000)
            launcher = locked / "proton"
            os.chmod(launcher, 0o000)
            try:
                # A launcher whose contents cannot be read cannot be claimed as
                # patched, so the newest-build fallback decides instead.
                self.assertEqual(build_env(home).tool, "readable")
            finally:
                os.chmod(launcher, 0o644)

    def test_a_named_tool_is_used_without_inspecting_the_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            compat = make_steam_root(home, NATIVE_ROOT) / "compatibilitytools.d"
            make_compat_tool(compat, "patched", patched=True)

            resolved = build_env(home, WINSTEAM_TOOL="chosen-by-hand")

            self.assertEqual(resolved.tool, "chosen-by-hand")
            self.assertEqual(resolved.tool_dir, compat / "chosen-by-hand")

    def test_installed_tag_is_the_second_field_of_the_version_file(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            compat = make_steam_root(home, NATIVE_ROOT) / "compatibilitytools.d"
            tool = make_compat_tool(compat, "wineland", patched=True)
            resolved = build_env(home)

            self.assertEqual(resolved.installed_tag(), "")

            (tool / "version").write_text("1755000000 proton-cachyos-10.0\n")
            self.assertEqual(resolved.installed_tag(), "proton-cachyos-10.0")

            (tool / "version").write_text("1755000000\n")
            self.assertEqual(resolved.installed_tag(), "")


class LibraryAndConfTests(unittest.TestCase):
    def test_extra_libraries_are_colon_separated_and_deduplicated(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            root = make_steam_root(home, NATIVE_ROOT)

            resolved = build_env(
                home,
                WINSTEAM_LIBRARIES=f"/mnt/one::/mnt/two:  :/mnt/one:{root}",
            )

            self.assertEqual(
                resolved.library_roots,
                [root, Path("/mnt/one"), Path("/mnt/two")],
            )

    def test_libraries_end_with_the_prefix_own_steamapps(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            root = make_steam_root(home, NATIVE_ROOT)

            resolved = build_env(home, WINSTEAM_LIBRARIES="/mnt/games")

            self.assertEqual(
                resolved.libraries,
                [
                    root / "steamapps",
                    Path("/mnt/games/steamapps"),
                    resolved.steam_dir / "steamapps",
                ],
            )
            self.assertEqual(
                resolved.steam_dir,
                resolved.prefix / "drive_c" / "Program Files (x86)" / "Steam",
            )

    def test_an_empty_library_list_still_offers_the_prefix(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)

            resolved = build_env(home, WINSTEAM_LIBRARIES="   ")

            self.assertEqual(resolved.extra_libraries, [])
            self.assertEqual(
                resolved.libraries, [resolved.steam_dir / "steamapps"]
            )

    def test_games_conf_prefers_explicit_then_xdg_then_a_checkout_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            config_home = home / "config"
            xdg = config_home / "winsteam" / "games.conf"
            xdg.parent.mkdir(parents=True)
            checkout = home / "checkout"
            checkout.mkdir()
            legacy = checkout / "winsteam-games.conf"

            settings = {
                "HOME": str(home),
                "XDG_CONFIG_HOME": str(config_home),
                "WINSTEAM_HOME": str(checkout),
            }

            def resolve_conf(**extra):
                # conf is a live property, so it has to be read while the
                # replacement environment is still in place.
                with patch.dict(os.environ, settings | extra, clear=True):
                    return winsteam.env.Env().games_conf

            self.assertEqual(resolve_conf(), xdg)

            legacy.write_text("")
            self.assertEqual(resolve_conf(), legacy)

            xdg.write_text("")
            self.assertEqual(resolve_conf(), xdg)

            chosen = home / "somewhere.conf"
            self.assertEqual(
                resolve_conf(WINSTEAM_GAMES_CONF=str(chosen)), chosen
            )

    def test_dump_reports_every_resolved_value(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            resolved = build_env(home, WINSTEAM_LIBRARIES="/mnt/games")

            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                resolved.dump()
            report = buffer.getvalue()

            for name in (
                "home", "state", "log_dir", "cache", "steam_root", "flatpak",
                "compat_dir", "tool", "tool_dir", "appid", "prefix", "repo",
                "extra_libraries",
            ):
                self.assertIn(name, report)
            self.assertIn("/mnt/games", report)
            self.assertIn(str(resolved.prefix), report)


class DriveLetterTests(unittest.TestCase):
    """Drives point at a library's parent, and existing mounts never move."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()
        self.dosdevices = self.root / "prefix" / "pfx" / "dosdevices"
        self.dosdevices.mkdir(parents=True)

    def mount(self, letter, target):
        target.mkdir(parents=True, exist_ok=True)
        os.symlink(target, self.dosdevices / f"{letter}:")

    def assign(self, paths):
        return assign_drive_letters(paths, self.root / "prefix")

    def test_libraries_sharing_a_parent_share_one_letter(self):
        disk = self.root / "disk"
        first = disk / "Steam"
        second = disk / "SteamLibrary"
        other = self.root / "second-disk" / "Games"

        assigned = self.assign([first, second, other])

        self.assertEqual(assigned[0][1], assigned[1][1])
        self.assertNotEqual(assigned[0][1], assigned[2][1])
        self.assertEqual([path for path, _ in assigned],
                         [str(first), str(second), str(other)])

    def test_an_already_mounted_parent_keeps_its_letter(self):
        disk = self.root / "disk"
        self.mount("k", disk)

        assigned = self.assign([disk / "Steam", self.root / "other" / "Games"])

        self.assertEqual(assigned[0][1], "k")
        self.assertNotEqual(assigned[1][1], "k")

    def test_the_letters_another_owner_holds_are_never_handed_out(self):
        """c: and z: are Wine's. s: and t: are Proton's.

        setup_dir_drive() recreates s: for PROTON_SET_GAME_DRIVE and t: for
        PROTON_SET_STEAM_DRIVE on every launch, and deletes whichever one the
        compat config does not ask for, so a library mounted on either letter
        is repointed or unmounted between one launch and the next.
        """
        parents = [self.root / f"disk{index}" for index in range(20)]

        assigned = self.assign([parent / "Steam" for parent in parents])
        letters = [letter for _, letter in assigned]

        for reserved in ("c", "z", "s", "t"):
            self.assertNotIn(reserved, letters)
        self.assertEqual(len(set(letters)), len(letters))

    def test_letters_run_out_before_the_libraries_do(self):
        parents = [self.root / f"disk{index}" for index in range(21)]

        assigned = self.assign([parent / "Steam" for parent in parents])

        self.assertEqual(assigned[-1][1], "?")
        self.assertEqual(
            [letter for _, letter in assigned[:20]].count("?"), 0
        )

    def test_a_mounted_letter_is_not_reused_for_a_different_disk(self):
        self.mount("d", self.root / "mounted")

        assigned = self.assign([self.root / "fresh" / "Steam"])

        self.assertNotEqual(assigned[0][1], "d")

    def test_a_missing_dosdevices_directory_still_assigns_letters(self):
        assigned = assign_drive_letters(
            [self.root / "disk" / "Steam"], self.root / "no-such-prefix"
        )

        self.assertEqual(assigned, [(str(self.root / "disk" / "Steam"), "d")])

    def test_windows_paths_agree_with_the_assigned_letters(self):
        disk = self.root / "disk"
        paths = [disk / "Steam", disk / "SteamLibrary"]

        assigned = self.assign(paths)
        windows = [windows_path_for(path, letter) for path, letter in assigned]

        self.assertEqual(windows, ["D:\\Steam", "D:\\SteamLibrary"])
        for path, letter in assigned:
            self.assertTrue(
                windows_path_for(path, letter).startswith(f"{letter.upper()}:\\")
            )

    def test_a_windows_path_uses_the_folder_name_and_an_upper_case_letter(self):
        self.assertEqual(windows_path_for("/mnt/disk/Games/", "e"), "E:\\Games")
        self.assertEqual(windows_path_for(Path("/mnt/disk/Games"), "E"),
                         "E:\\Games")


class LibraryFolderTests(unittest.TestCase):
    """The one rule for which folder a library pick stands for."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def test_a_folder_holding_steamapps_is_the_library(self):
        library = self.root / "Games"
        (library / "steamapps").mkdir(parents=True)

        self.assertEqual(winsteam.env.library_folder_of(library), library)

    def test_a_steamapps_pick_stands_for_its_parent(self):
        library = self.root / "Games"
        (library / "steamapps").mkdir(parents=True)

        self.assertEqual(
            winsteam.env.library_folder_of(library / "steamapps"), library)

    def test_a_folder_without_steamapps_is_no_library(self):
        plain = self.root / "documents"
        plain.mkdir()

        self.assertIsNone(winsteam.env.library_folder_of(plain))
        self.assertIsNone(winsteam.env.library_folder_of(self.root / "absent"))

    def test_a_file_named_steamapps_is_no_library(self):
        (self.root / "steamapps").write_text("")

        self.assertIsNone(
            winsteam.env.library_folder_of(self.root / "steamapps"))


class PendingPrefixRootTests(unittest.TestCase):
    """The prefix the drive letters are predicted against, from typed text."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()
        self.prefix = self.root / "prefix-9999990"
        (self.prefix / "pfx" / "drive_c").mkdir(parents=True)
        self.saved = self.root / "saved-9999991"

    def test_blank_text_is_the_saved_prefix(self):
        for text in ("", "   "):
            with self.subTest(text=text):
                self.assertEqual(
                    winsteam.env.pending_prefix_root(text, self.saved),
                    self.saved)

    def test_each_accepted_level_is_read_as_the_prefix_root(self):
        steam = self.prefix / "pfx" / "drive_c" / "Program Files (x86)" / "Steam"
        steam.mkdir(parents=True)
        for typed in (self.prefix, self.prefix / "pfx",
                      self.prefix / "pfx" / "drive_c", steam):
            with self.subTest(typed=typed):
                self.assertEqual(
                    winsteam.env.pending_prefix_root(f" {typed} ", self.saved),
                    self.prefix)

    def test_a_home_relative_path_is_expanded(self):
        with patch.dict(os.environ, {"HOME": str(self.root)}):
            self.assertEqual(
                winsteam.env.pending_prefix_root("~/prefix-9999990/pfx",
                                                 self.saved),
                self.prefix)

    def test_text_that_names_no_prefix_is_used_as_typed(self):
        plain = self.root / "plain"
        plain.mkdir()
        for typed in ("/does/not/exist/yet", str(plain)):
            with self.subTest(typed=typed):
                self.assertEqual(
                    winsteam.env.pending_prefix_root(typed, self.saved), typed)

    def test_a_walk_that_fails_leaves_the_text_as_typed(self):
        with patch.object(winsteam.env, "prefix_root_of",
                          side_effect=OSError("unreadable")):
            self.assertEqual(
                winsteam.env.pending_prefix_root(str(self.prefix), self.saved),
                str(self.prefix))


class EnvironmentOptionTableTests(unittest.TestCase):
    """Invariants the curated switch table has to satisfy as a whole."""

    def test_every_pair_is_a_single_assignment_with_a_value(self):
        for option in ENV_OPTIONS:
            with self.subTest(pair=option.pair):
                self.assertIn("=", option.pair)
                self.assertTrue(option.key)
                self.assertTrue(option.value)
                self.assertEqual(option.pair, f"{option.key}={option.value}")
                self.assertEqual(option.pair.strip(), option.pair)

    def test_no_switch_is_offered_twice(self):
        self.assertEqual(len(OPTION_BY_PAIR), len(ENV_OPTIONS))
        self.assertEqual(len(OPTION_BY_KEY), len(ENV_OPTIONS))

    def test_every_offered_name_is_read_by_the_installed_stack(self):
        for option in ENV_OPTIONS:
            with self.subTest(key=option.key):
                self.assertIn(option.key, KNOWN_NAMES)
                self.assertNotIn(option.key, RETIRED)

    def test_every_switch_lands_in_a_category_the_ui_can_order(self):
        for option in ENV_OPTIONS:
            with self.subTest(pair=option.pair):
                self.assertIn(option.category, ENV_CATEGORY_ORDER)

    def test_every_switch_names_renderers_the_launcher_knows(self):
        for option in ENV_OPTIONS:
            with self.subTest(pair=option.pair):
                self.assertTrue(option.renderers)
                self.assertLessEqual(option.renderers, ALL_RENDERERS)

    def test_renderer_families_agree_with_the_catalog(self):
        for option in ENV_OPTIONS:
            with self.subTest(pair=option.pair):
                if option.key in DXVK_ONLY:
                    self.assertLessEqual(option.renderers, DXVK_RENDERERS)
                if option.key in D7VK_ONLY:
                    self.assertEqual(option.renderers, frozenset({"d7vk"}))
                if option.key in VKD3D_ONLY:
                    self.assertEqual(option.renderers, frozenset({"vkd3d"}))
                if option.key in WINED3D_ONLY:
                    self.assertEqual(option.renderers, frozenset({"opengl"}))

    def test_vendor_restrictions_agree_with_the_catalog(self):
        for option in ENV_OPTIONS:
            with self.subTest(pair=option.pair):
                self.assertLessEqual(option.vendors, {"nvidia", "amd"})
                if option.key in NVIDIA_ONLY:
                    self.assertEqual(option.vendors, frozenset({"nvidia"}))
                if option.key in AMD_ONLY:
                    self.assertEqual(option.vendors, frozenset({"amd"}))
                if option.vendors:
                    self.assertTrue(option.vendors <= NVIDIA_ONLY | AMD_ONLY
                                    or option.key in NVIDIA_ONLY | AMD_ONLY)

    def test_filtering_and_the_single_option_check_never_disagree(self):
        for renderer in ("", *sorted(ALL_RENDERERS)):
            for vendor in ("", "nvidia", "amd", "NVIDIA", "intel"):
                with self.subTest(renderer=renderer, vendor=vendor):
                    self.assertEqual(
                        env_options_for_renderer(renderer, vendor),
                        tuple(
                            option for option in ENV_OPTIONS
                            if option_supported(option, renderer, vendor)
                        ),
                    )

    def test_an_unset_renderer_offers_every_vendor_neutral_switch(self):
        offered = env_options_for_renderer("")

        self.assertEqual(
            offered,
            tuple(option for option in ENV_OPTIONS if not option.vendors),
        )
        self.assertEqual(env_options_for_renderer(None), offered)

    def test_showing_unsupported_switches_hides_nothing(self):
        self.assertEqual(
            env_options_for_renderer("d3d9", "", show_unsupported=True),
            ENV_OPTIONS,
        )
        self.assertEqual(
            env_options_for_renderer("nonsense", "nonsense", show_unsupported=True),
            ENV_OPTIONS,
        )

    def test_vendor_matching_ignores_the_case_of_the_reported_vendor(self):
        reflex = OPTION_BY_KEY["DXVK_NVAPI_VKREFLEX"]

        self.assertTrue(option_supported(reflex, "dxvk", "NVIDIA"))
        self.assertTrue(option_supported(reflex, "dxvk", "nvidia"))
        self.assertFalse(option_supported(reflex, "dxvk", "amd"))
        self.assertIn(reflex, env_options_for_renderer("dxvk", "NvIdIa"))

    def test_an_unknown_renderer_offers_nothing(self):
        self.assertEqual(env_options_for_renderer("glide"), ())


class EnvironmentCatalogTests(unittest.TestCase):
    """The name catalog is what tells a typo from a supported switch."""

    families = {
        "PROTON_NAMES": PROTON_NAMES,
        "DXVK_NAMES": DXVK_NAMES,
        "SAREK_NAMES": SAREK_NAMES,
        "D7VK_NAMES": D7VK_NAMES,
        "VKD3D_NAMES": VKD3D_NAMES,
        "NVAPI_NAMES": NVAPI_NAMES,
        "WINE_NAMES": WINE_NAMES,
        "COMMON_NAMES": COMMON_NAMES,
        "LAYER_NAMES": LAYER_NAMES,
        "MESA_NAMES": MESA_NAMES,
        "SHADER_CACHE_NAMES": SHADER_CACHE_NAMES,
    }

    def test_every_catalog_entry_is_a_usable_variable_name(self):
        pattern = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
        for name in KNOWN_NAMES | MANAGED_GPU_NAMES | set(RETIRED):
            with self.subTest(name=name):
                self.assertRegex(name, pattern)
                self.assertEqual(name, name.strip())

    def test_the_families_do_not_claim_the_same_name_twice(self):
        names = sorted(self.families)
        for index, first in enumerate(names):
            for second in names[index + 1:]:
                with self.subTest(first=first, second=second):
                    self.assertEqual(
                        self.families[first] & self.families[second],
                        frozenset(),
                    )

    def test_known_names_is_exactly_the_union_of_the_families(self):
        union = frozenset().union(*self.families.values())

        self.assertEqual(KNOWN_NAMES, union)

    def test_a_retired_name_is_never_also_advertised_as_supported(self):
        self.assertEqual(set(RETIRED) & KNOWN_NAMES, set())
        self.assertEqual(set(RETIRED) & MANAGED_GPU_NAMES, set())

    def test_every_retirement_message_points_at_a_real_replacement(self):
        for name, message in RETIRED.items():
            with self.subTest(name=name):
                self.assertTrue(message.endswith("."))
                referenced = {
                    word for word in re.findall(r"\b[A-Z][A-Z0-9_]*\b", message)
                    if "_" in word
                }
                for candidate in referenced:
                    self.assertIn(candidate, KNOWN_NAMES)
                    self.assertNotEqual(candidate, name)

    def test_renderer_partitions_are_disjoint_and_catalogued(self):
        partitions = {
            "DXVK_ONLY": DXVK_ONLY,
            "D7VK_ONLY": D7VK_ONLY,
            "VKD3D_ONLY": VKD3D_ONLY,
            "WINED3D_ONLY": WINED3D_ONLY,
            "SHARED_DXGI": SHARED_DXGI,
        }
        names = sorted(partitions)
        for index, first in enumerate(names):
            for second in names[index + 1:]:
                with self.subTest(first=first, second=second):
                    self.assertEqual(
                        partitions[first] & partitions[second], frozenset()
                    )
        for label, partition in partitions.items():
            with self.subTest(partition=label):
                self.assertLessEqual(partition, KNOWN_NAMES)

    def test_a_name_belongs_to_at_most_one_gpu_vendor(self):
        self.assertEqual(NVIDIA_ONLY & AMD_ONLY, frozenset())
        self.assertLessEqual(NVIDIA_ONLY, KNOWN_NAMES)
        self.assertLessEqual(AMD_ONLY, KNOWN_NAMES)

    def test_gpu_selection_names_are_recognized_even_though_winsteam_owns_them(
        self,
    ):
        recognized = KNOWN_NAMES | set(RETIRED) | MANAGED_GPU_NAMES

        self.assertLessEqual(MANAGED_GPU_NAMES, recognized)
        self.assertTrue(MANAGED_GPU_NAMES - KNOWN_NAMES)


class SalkimBuildCatalogTests(unittest.TestCase):
    """The catalog as rebuilt from proton-salkim wineland-11.0-20261124.

    Every name here was read off that build: the `proton` launcher and the
    modules beside it for the PROTON_ ones, and the Wine and Mesa binaries it
    ships for the rest. The retired ones were confirmed absent from all of it.
    """

    ADDED = (
        "PROTON_UPSCALER_UPGRADE", "PROTON_UPSCALER_INFO", "PROTON_HUD",
        "PROTON_RADV", "AMD_USERQ", "PROTON_WAYLAND_STEAM_OVERLAY",
        "PROTON_WAYLAND_OPENGL_OVERLAY", "PROTON_WAYLAND_CURSOR_SCALE",
        "PROTON_WAYLAND_VULKAN_LAYER_ORDER",
        "ENABLE_VK_LAYER_VALVE_steam_overlay_1",
        "DISABLE_VK_LAYER_VALVE_steam_overlay_1", "WINE_HIDE_AMD_CPU",
        "WINE_GRAPHICS_DRIVER", "PROTON_BUILD_NAME",
        # Found by the scan of the sibling modules and binaries.
        "PROTON_WAYLAND_SLICING", "WINE_FSR4_LITE", "WINE_FSR4_PROVIDER",
        "WINE_FFX_PROVIDER", "WINE_DLSS_PROVIDER", "WINE_XESS_PROVIDER",
        "VK_ADD_DRIVER_FILES", "VK_LAYER_PATH", "VK_ADD_LAYER_PATH",
        "DRIRC_CONFIGDIR", "AMDGPU_ASIC_ID_TABLE_PATHS",
    )
    # Name, then the name its retirement message has to point at.
    REPLACED = (
        ("PROTON_DLSS_UPGRADE", "PROTON_UPSCALER_UPGRADE"),
        ("PROTON_FSR3_UPGRADE", "PROTON_UPSCALER_UPGRADE"),
        ("PROTON_FSR4_UPGRADE", "PROTON_UPSCALER_UPGRADE"),
        ("PROTON_XESS_UPGRADE", "PROTON_UPSCALER_UPGRADE"),
        ("PROTON_FFX3_UPGRADE", "PROTON_UPSCALER_UPGRADE"),
        ("PROTON_FFX4_UPGRADE", "PROTON_UPSCALER_UPGRADE"),
        ("PROTON_FSR4_RDNA3_UPGRADE", "PROTON_UPSCALER_UPGRADE"),
        ("PROTON_ENABLE_NGX_UPDATER", "PROTON_UPSCALER_UPGRADE"),
        ("FSR4_UPGRADE", "WINE_FSR4_PROVIDER"),
        ("WINE_UPSCALER_REPLACE", "WINE_DLSS_PROVIDER"),
        ("PROTON_DLSS_INDICATOR", "PROTON_UPSCALER_INFO"),
        ("PROTON_FSR4_INDICATOR", "PROTON_UPSCALER_INFO"),
    )
    # Removed with nothing to move to.
    REMOVED = (
        "PROTON_VKD3D_LOWLATENCY", "VKD3D_LOW_LATENCY_OFFSET",
        "LOW_LATENCY_LAYER", "LOW_LATENCY_LAYER_REFLEX",
        "LOW_LATENCY_LAYER_FORCE_DECOUPLED", "LOW_LATENCY_LAYER_SPOOF_NVIDIA",
        "DISABLE_LOW_LATENCY_LAYER", "WINE_MOVE_HACK", "PROTON_CLOAK_OCCLUDERS",
        "WINE_LOADDLL_REDIRECT", "DXIL_SPIRV_GRAPHVIZ_PATH",
        "DXVK_DISABLE_DYASYNC",
    )

    def test_every_added_name_is_known(self):
        for name in self.ADDED:
            with self.subTest(name=name):
                self.assertIn(name, KNOWN_NAMES)
                self.assertNotIn(name, RETIRED)

    def test_the_user_facing_additions_are_offered_with_a_description(self):
        for key, category in (
            ("PROTON_UPSCALER_UPGRADE", "Display and scaling"),
            ("PROTON_UPSCALER_INFO", "Display and scaling"),
            ("PROTON_HUD", "Monitoring"),
            ("PROTON_RADV", "AMD features"),
            ("AMD_USERQ", "AMD features"),
            ("PROTON_WAYLAND_CURSOR_SCALE", "Display and scaling"),
            ("WINE_HIDE_AMD_CPU", "Compatibility"),
        ):
            with self.subTest(key=key):
                option = OPTION_BY_KEY[key]
                self.assertEqual(option.category, category)
                self.assertTrue(option.description)
                self.assertTrue(option.detail)

    def test_every_replaced_name_says_what_replaced_it(self):
        for name, replacement in self.REPLACED:
            with self.subTest(name=name):
                self.assertNotIn(name, KNOWN_NAMES)
                self.assertNotIn(name, OPTION_BY_KEY)
                self.assertIn(replacement, RETIRED[name])
                self.assertIn(replacement, KNOWN_NAMES)

    def test_every_removed_name_is_retired_and_no_longer_offered(self):
        for name in self.REMOVED:
            with self.subTest(name=name):
                self.assertIn(name, RETIRED)
                self.assertNotIn(name, KNOWN_NAMES)
                self.assertNotIn(name, OPTION_BY_KEY)

    def test_no_retirement_message_names_a_release(self):
        # A message is read by someone who may be on any build: it says what
        # the installed build does. Which release made the change is history
        # and lives in the comments beside the table.
        release = re.compile(r"wineland-\d|\b20\d{6}\b")
        for name, message in RETIRED.items():
            with self.subTest(name=name):
                self.assertIsNone(release.search(message), message)

    def test_the_low_latency_removals_speak_of_the_installed_build(self):
        for name in (
            "PROTON_VKD3D_LOWLATENCY", "VKD3D_LOW_LATENCY_OFFSET",
            "LOW_LATENCY_LAYER",
        ):
            with self.subTest(name=name):
                self.assertIn("installed", RETIRED[name])

    def test_the_low_latency_dxvk_build_is_still_a_known_switch(self):
        """Kept on purpose: wineland-11.0-20261124 still ships that build.

        The 20261022 notes say the separate DXVK Low Latency was removed, but
        files/lib/wine/dxvk-low-latency is in the archive and proton:2012
        still reads the switch.
        """
        self.assertIn("PROTON_DXVK_LOWLATENCY", KNOWN_NAMES)
        self.assertIn("PROTON_DXVK_LOWLATENCY", OPTION_BY_KEY)
        self.assertIn("PROTON_MLFG_UPGRADE", KNOWN_NAMES)

    def test_the_debug_trace_switch_is_not_a_name_at_all(self):
        """It was a WinSteam debug hunk in the proton patch, never Proton's."""
        self.assertNotIn("PROTON_TRACE_EXEC", KNOWN_NAMES)
        self.assertNotIn("PROTON_TRACE_EXEC", RETIRED)

        issues = validate_environment(
            [EnvEntry("PROTON_TRACE_EXEC", "1", "game")], ""
        )

        self.assertEqual(
            [(issue.severity, issue.category) for issue in issues],
            [(UNKNOWN, "Unknown variable")],
        )

    def test_hdr_advice_follows_the_desktop_and_keeps_both_overrides(self):
        message = RETIRED["PROTON_ENABLE_HDR"]

        self.assertIn("desktop HDR state", message)
        self.assertIn("launcher's HDR setting", message)
        self.assertIn("DXVK_HDR=1", message)
        self.assertIn("DXVK_NO_HDR=1", message)
        self.assertNotIn("Use DXVK_HDR for", message)
        self.assertIn("DXVK_HDR", SHARED_DXGI)
        self.assertIn("DXVK_NO_HDR", SHARED_DXGI)

    def test_the_overlay_bridge_names_are_inert_and_never_offered(self):
        self.assertEqual(
            set(NATIVE_STEAM_INERT),
            {
                "PROTON_WAYLAND_STEAM_OVERLAY",
                "PROTON_WAYLAND_OPENGL_OVERLAY",
                "PROTON_WAYLAND_VULKAN_LAYER_ORDER",
            },
        )
        for name, reason in NATIVE_STEAM_INERT.items():
            with self.subTest(name=name):
                self.assertIn(name, KNOWN_NAMES)
                self.assertNotIn(name, OPTION_BY_KEY)
                self.assertIn("PROTON_NATIVE_STEAM=1", reason)
                self.assertTrue(reason.endswith("."))

    def test_the_graphics_driver_belongs_to_the_display_backend_setting(self):
        self.assertIn("WINE_GRAPHICS_DRIVER", APP_MANAGED_NAMES)
        self.assertIn("Display backend", APP_MANAGED_NAMES["WINE_GRAPHICS_DRIVER"])

    def test_only_optiscaler_still_takes_a_version(self):
        self.assertEqual(VERSIONED_UPGRADES, frozenset({"PROTON_USE_OPTISCALER"}))
        self.assertFalse(OPTION_BY_KEY["PROTON_UPSCALER_UPGRADE"].value_label)

    def test_the_bundled_radv_names_are_amd_names(self):
        for name in ("PROTON_RADV", "AMD_USERQ"):
            with self.subTest(name=name):
                self.assertIn(name, AMD_ONLY)
        self.assertIn("AMD_USERQ", MESA_NAMES)

    def test_the_steam_overlay_layer_pair_is_catalogued_as_a_layer(self):
        for name in (
            "ENABLE_VK_LAYER_VALVE_steam_overlay_1",
            "DISABLE_VK_LAYER_VALVE_steam_overlay_1",
        ):
            with self.subTest(name=name):
                self.assertIn(name, LAYER_NAMES)

    def test_the_config_file_note_says_where_it_is_and_that_it_is_unused(self):
        self.assertIn("$XDG_CONFIG_HOME/proton/config.ini", PROTON_CONFIG_NOTE)
        self.assertIn("[steam:<appid>]", PROTON_CONFIG_NOTE)
        self.assertIn("does not read or write", PROTON_CONFIG_NOTE)
        # No more than the sentence or two it was asked to be.
        self.assertLessEqual(PROTON_CONFIG_NOTE.count(". "), 1)


class EnvironmentIssueGroupingTests(unittest.TestCase):
    def test_unknown_groups_are_listed_after_conflicts(self):
        conflict = EnvEntry("PROTON_NO_ESYNC", "1", "global")
        unknown = EnvEntry("PROTON_MADE_UP", "1", "game")
        second_conflict = EnvEntry("PROTON_NO_FSYNC", "1", "game")

        groups = group_environment_issues([
            EnvIssue(UNKNOWN, "Unknown variable", unknown, "Not read."),
            EnvIssue(CONFLICT, "First conflict", conflict, "One."),
            EnvIssue(CONFLICT, "Second conflict", second_conflict, "Two."),
        ])

        self.assertEqual(
            [group.category for group in groups],
            ["First conflict", "Second conflict", "Unknown variable"],
        )
        self.assertEqual(groups[-1].severity, UNKNOWN)

    def test_one_entry_can_appear_under_several_categories(self):
        entry = EnvEntry("DXVK_HDR", "1", "global")

        groups = group_environment_issues([
            EnvIssue(CONFLICT, "Renderer mismatch", entry, "Wrong renderer."),
            EnvIssue(CONFLICT, "Display conflict", entry, "Two HDR paths."),
        ])

        self.assertEqual(len(groups), 2)
        for group in groups:
            self.assertEqual(group.entries, (entry,))

    def test_a_repeated_reason_is_only_stored_once_per_group(self):
        first = EnvEntry("DXVK_HDR", "1", "global")
        second = EnvEntry("DXVK_NO_HDR", "1", "game")

        groups = group_environment_issues([
            EnvIssue(CONFLICT, "HDR conflict", first, "Pick one."),
            EnvIssue(CONFLICT, "HDR conflict", second, "Pick one."),
            EnvIssue(CONFLICT, "HDR conflict", first, "Pick one."),
            EnvIssue(CONFLICT, "HDR conflict", first, "Also this."),
        ])

        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].entries, (first, second))
        self.assertEqual(groups[0].reasons, ("Pick one.", "Also this."))

    def test_no_findings_produce_no_groups(self):
        self.assertEqual(group_environment_issues([]), [])


class GroupBySeverityTests(unittest.TestCase):
    """The one grouper behind the environment and renderer findings."""

    def test_conflicts_come_first_and_each_kind_keeps_its_first_seen_order(self):
        issues = [
            ConfigIssue(UNKNOWN, "U1", "a", "1"),
            ConfigIssue(CONFLICT, "C1", "b", "2"),
            ConfigIssue(UNKNOWN, "U2", "c", "3"),
            ConfigIssue(CONFLICT, "C2", "d", "4"),
            ConfigIssue(CONFLICT, "C1", "e", "5"),
        ]

        groups = group_by_severity(issues)

        self.assertEqual([key for key, _records in groups], [
            (CONFLICT, "C1"), (CONFLICT, "C2"), (UNKNOWN, "U1"), (UNKNOWN, "U2")])
        self.assertEqual([record.key for record in groups[0][1]], ["b", "e"])

    def test_the_same_category_under_two_severities_is_two_groups(self):
        groups = group_by_severity([
            ConfigIssue(UNKNOWN, "Same", "a", "1"),
            ConfigIssue(CONFLICT, "Same", "b", "2"),
        ])

        self.assertEqual([key for key, _records in groups],
                         [(CONFLICT, "Same"), (UNKNOWN, "Same")])

    def test_environment_findings_group_through_it_too(self):
        entry = EnvEntry("DXVK_HDR", "1", "global")
        issue = EnvIssue(CONFLICT, "HDR conflict", entry, "Pick one.")

        self.assertEqual(group_by_severity([issue]),
                         [((CONFLICT, "HDR conflict"), [issue])])


class SteamClientHelperTests(unittest.TestCase):
    """Where the Windows client sits in a prefix, and whether it is there:
    one rule for the launcher's gate, Settings, the review, the restore
    note and the sign-in status."""

    def test_either_spelling_of_the_client_counts(self):
        for present, expected in ((["steam.exe"], True), (["Steam.exe"], True),
                                  ([], False), (["steamwebhelper.exe"], False)):
            with self.subTest(present=present), \
                    tempfile.TemporaryDirectory() as directory:
                steam_dir = Path(directory)
                for name in present:
                    (steam_dir / name).write_bytes(b"MZ")
                self.assertIs(winsteam.env.steam_client_in(steam_dir), expected)

    def test_a_folder_named_like_the_client_is_not_one(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "steam.exe").mkdir()

            self.assertFalse(winsteam.env.steam_client_in(Path(directory)))

    def test_a_folder_that_cannot_be_read_holds_no_client(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(Path, "is_file",
                             side_effect=PermissionError(13, "denied")):
            self.assertFalse(winsteam.env.steam_client_in(Path(directory)))

    def test_the_client_folder_is_the_one_an_env_resolves(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            root = home / "prefixes" / "prefix-9999998"
            resolved = build_env(home, WINSTEAM_PREFIX_ROOT=str(root))

            self.assertEqual(winsteam.env.steam_dir_of(root), resolved.steam_dir)
            self.assertEqual(
                winsteam.env.steam_dir_of(root),
                root / "pfx" / "drive_c" / "Program Files (x86)" / "Steam")


class ProposedSteamRootTests(unittest.TestCase):
    """A Steam root not saved yet, resolved as if it were."""

    def proposed(self, home, root, **variables):
        environment = {"HOME": str(home)}
        environment.update(variables)
        with patch.dict(os.environ, environment, clear=True):
            live = winsteam.env.Env()
            live._resolve()
            return live, live.proposed(steam_root=root)

    def test_the_compat_folder_follows_a_chosen_root(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            make_steam_root(home, NATIVE_ROOT, games=2)
            snap = make_steam_root(home, "snap/steam/common/.local/share/Steam")
            make_compat_tool(snap / "compatibilitytools.d", "build-1", patched=True)
            live, other = self.proposed(home, snap)
            self.assertEqual(other.steam_root, snap)
            self.assertEqual(other.compat_dir, snap / "compatibilitytools.d")
            self.assertEqual(other.tool, "build-1")
            self.assertEqual(live.steam_root, home / NATIVE_ROOT)
            self.assertEqual(live.compat_dir, home / NATIVE_ROOT / "compatibilitytools.d")

    def test_a_compat_folder_the_user_set_stays(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            make_steam_root(home, NATIVE_ROOT, games=2)
            snap = make_steam_root(home, "snap/steam/common/.local/share/Steam")
            mine = home / "my-tools"
            _live, other = self.proposed(home, snap, WINSTEAM_COMPAT_DIR=str(mine))
            self.assertEqual(other.compat_dir, mine)

    def test_the_chosen_root_outranks_one_named_in_the_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            named = make_steam_root(home, NATIVE_ROOT)
            chosen = make_steam_root(home, FLATPAK_ROOT)
            live, other = self.proposed(home, chosen, WINSTEAM_STEAM_ROOT=str(named))
            self.assertEqual(other.steam_root, chosen)
            self.assertTrue(other.flatpak)
            self.assertFalse(live.flatpak)

    def test_the_same_root_is_the_copy_it_was(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            root = make_steam_root(home, NATIVE_ROOT)
            live, other = self.proposed(home, root)
            self.assertEqual(other.steam_root, live.steam_root)
            self.assertNotIn("_overrides", other.__dict__)


if __name__ == "__main__":
    unittest.main()


class EnvironmentStackAgreementTests(unittest.TestCase):
    """The five places a variable has to land have to agree with each other.

    Every defect this suite is guarding against was a name that reached one
    place and not the rest: offered but unknown, constrained but never offered,
    given a grammar its own default value fails.
    """

    def test_no_offered_switch_is_a_retired_name(self):
        for option in ENV_OPTIONS:
            with self.subTest(pair=option.pair):
                self.assertNotIn(option.key, RETIRED)
                self.assertIn(option.key, KNOWN_NAMES)

    def test_every_offered_default_passes_its_own_value_grammar(self):
        for option in ENV_OPTIONS:
            with self.subTest(pair=option.pair):
                entry = EnvEntry(option.key, option.value, "game")
                invalid = [
                    issue for issue in validate_environment([entry], "")
                    if issue.category == "Invalid value"
                ]
                self.assertEqual(invalid, [])

    def test_only_options_with_an_editable_value_are_matched_by_key(self):
        self.assertEqual(
            VALUED_KEYS,
            frozenset(
                option.key for option in ENV_OPTIONS if option.value_label
            ),
        )
        for option in ENV_OPTIONS:
            pair = option.pair
            with self.subTest(pair=pair):
                self.assertTrue(is_curated(option.key, pair))
        self.assertFalse(is_curated("MANGOHUD", "MANGOHUD=0"))
        self.assertTrue(is_curated("PROTON_USE_OPTISCALER", "PROTON_USE_OPTISCALER=0.9.4"))
        # A retired upgrade switch is no longer one of the offered ones, so a
        # saved copy lands in the custom box where its warning can be seen.
        self.assertFalse(is_curated("PROTON_DLSS_UPGRADE", "PROTON_DLSS_UPGRADE=310.2"))

    def test_a_version_pin_reaches_the_editor_as_a_switch_and_a_value(self):
        for key in VALUED_KEYS:
            with self.subTest(key=key):
                self.assertIn(key, OPTION_BY_KEY)
                self.assertTrue(OPTION_BY_KEY[key].value_label)

    def test_the_build_support_sets_name_variables_the_catalog_knows(self):
        for name in SAREK_UNSUPPORTED | D7VK_UNSUPPORTED | VERSIONED_UPGRADES:
            with self.subTest(name=name):
                self.assertIn(name, KNOWN_NAMES)
        # A name Sarek does not read is still a DXVK name, or the renderer
        # rule would already have caught it for a different reason.
        self.assertTrue(SAREK_UNSUPPORTED <= DXVK_NAMES)

    def test_rdna4_names_are_a_subset_of_the_amd_names(self):
        self.assertTrue(RDNA4_ONLY <= AMD_ONLY)

    def test_no_offered_switch_sets_a_value_the_stack_already_has(self):
        """A switch that restates the default is a decoration, not a setting.

        PROTON_FORCE_LARGE_ADDRESS_AWARE=1 shipped as a checkbox whose own
        tooltip admitted it changed nothing. When the stack already enables
        something, the switch worth offering is the one that turns it off.
        """
        for option in ENV_OPTIONS:
            with self.subTest(pair=option.pair):
                default = DEFAULT_VALUES.get(option.key)
                if default is None:
                    continue
                self.assertNotEqual(option.value.lower(), default.lower())

    def test_no_offered_switch_duplicates_a_control_elsewhere_in_the_app(self):
        """One setting, one owner.

        The Display backend switch and the renderer selector both write
        environment variables of their own, and WinSteam appends their copies
        after the game's ENV, so a second checkbox here can only disagree.
        """
        owned = set(APP_MANAGED_NAMES) | set(RENDERER_MANAGED_NAMES)
        for option in ENV_OPTIONS:
            with self.subTest(pair=option.pair):
                self.assertNotIn(option.key, owned)

    def test_no_offered_switch_duplicates_a_renderer_advanced_option(self):
        """The Advanced tab is the home for renderer-scoped variables.

        It carries the prerequisites and ranges these names need, so offering
        the same variable as a plain checkbox here gives the user two controls
        for one value and an immediate "set in both places" warning.
        """
        from winsteam.renderer.options import RENDERER_OPTIONS

        adapted = {
            option.key for option in RENDERER_OPTIONS
            if option.adapter == "env"
        }
        for option in ENV_OPTIONS:
            with self.subTest(pair=option.pair):
                self.assertNotIn(option.key, adapted)

    def test_every_stack_default_is_a_name_the_catalog_knows(self):
        for name in DEFAULT_VALUES:
            with self.subTest(name=name):
                self.assertIn(name, KNOWN_NAMES)
        for name in APP_MANAGED_NAMES:
            with self.subTest(name=name):
                self.assertIn(name, KNOWN_NAMES)
        for name, (renderer, _label) in RENDERER_MANAGED_NAMES.items():
            with self.subTest(name=name):
                self.assertIn(name, KNOWN_NAMES)
                self.assertIn(renderer, ALL_RENDERERS)

    def test_a_detail_never_repeats_the_one_line_description(self):
        for option in ENV_OPTIONS:
            if not option.detail:
                continue
            with self.subTest(pair=option.pair):
                self.assertNotEqual(option.detail, option.description)
                self.assertTrue(option.detail.endswith((".", "!")))


class OfferedRestrictionsAreEnforcedTests(unittest.TestCase):
    """Whatever the editor greys out, the validator has to object to.

    The checkbox for an unsupported switch says "Selecting it will add a
    launch warning". That promise was kept by a second, hand-written list of
    renderer families, and the two drifted: ENABLE_VKBASALT and ENABLE_HDR_WSI
    were greyed out and then reported nothing at all. The warning is derived
    from EnvOption.renderers now, so the two cannot disagree.
    """

    def _wrong_vendor(self, option):
        if not option.vendors:
            return "nvidia"
        return "amd" if "nvidia" in option.vendors else "nvidia"

    def _right_vendor(self, option):
        return next(iter(option.vendors)) if option.vendors else "nvidia"

    def test_every_renderer_a_switch_excludes_produces_a_finding(self):
        for option in ENV_OPTIONS:
            excluded = ALL_RENDERERS - option.renderers
            for renderer in sorted(excluded):
                with self.subTest(pair=option.pair, renderer=renderer):
                    issues = validate_environment(
                        [EnvEntry(option.key, option.value, "game")],
                        renderer,
                        self._right_vendor(option),
                    )
                    self.assertTrue(issues, "silently accepted")

    def test_every_vendor_a_switch_excludes_produces_a_finding(self):
        for option in ENV_OPTIONS:
            if not option.vendors:
                continue
            with self.subTest(pair=option.pair):
                issues = validate_environment(
                    [EnvEntry(option.key, option.value, "game")],
                    sorted(option.renderers)[0],
                    self._wrong_vendor(option),
                )
                self.assertIn(
                    "GPU requirement", {issue.category for issue in issues}
                )

    def test_a_switch_is_accepted_on_every_renderer_it_is_offered_for(self):
        """The other direction: no restriction may invent a warning either."""
        for option in ENV_OPTIONS:
            for renderer in sorted(option.renderers):
                with self.subTest(pair=option.pair, renderer=renderer):
                    issues = validate_environment(
                        [EnvEntry(option.key, option.value, "game")],
                        renderer,
                        self._right_vendor(option),
                    )
                    self.assertEqual(
                        [
                            issue for issue in issues
                            if issue.category in {
                                "Renderer mismatch", "GPU requirement",
                                "Sarek renderer mismatch",
                                "Smooth Motion renderer requirement",
                            }
                        ],
                        [],
                    )

    def test_the_offered_set_is_what_the_editor_filters_on(self):
        """Same predicate on both sides, or the promise is only half true.

        Renderer scope is reported under several category names because the
        specific rules explain themselves better than the derived one, so the
        comparison is against all of them rather than one string.
        """
        scoped = {
            "Renderer mismatch",
            "Sarek renderer mismatch",
            "Smooth Motion renderer requirement",
        }
        for option in ENV_OPTIONS:
            for renderer in sorted(ALL_RENDERERS):
                with self.subTest(pair=option.pair, renderer=renderer):
                    shown = option_supported(
                        option, renderer, self._right_vendor(option)
                    )
                    complained = bool(scoped & {
                        issue.category
                        for issue in validate_environment(
                            [EnvEntry(option.key, option.value, "game")],
                            renderer,
                            self._right_vendor(option),
                        )
                    })
                    self.assertNotEqual(shown, complained)


class PrefixProcessProbeTests(unittest.TestCase):
    """The two probes that scan /proc for WinSteam's prefix: steam.exe alone
    (steam_client_running) and anything at all (winsteam_session_running)."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.proc = Path(directory.name) / "proc"
        self.proc.mkdir()
        self.root = Path(directory.name) / "prefix-9999998"
        self.enterContext(patch.object(winsteam.env, "PROC", self.proc))
        self.enterContext(patch.object(
            winsteam.env, "env",
            SimpleNamespace(prefix_root=self.root, prefix=self.root / "pfx")))

    def add_process(self, pid, comm, *environ):
        d = self.proc / str(pid)
        d.mkdir()
        (d / "comm").write_text(comm + "\n")
        (d / "environ").write_bytes(b"".join(
            e.encode() + b"\0" for e in ("HOME=/home/x", *environ)))

    def test_any_process_in_the_prefix_is_a_session(self):
        self.add_process(201, "wineserver", f"WINEPREFIX={self.root / 'pfx'}")

        self.assertTrue(winsteam.env.winsteam_session_running())
        self.assertFalse(winsteam.env.steam_client_running())

    def test_a_game_named_by_its_compat_data_path_is_a_session(self):
        self.add_process(202, "game.exe", f"STEAM_COMPAT_DATA_PATH={self.root}/")

        self.assertTrue(winsteam.env.winsteam_session_running())

    def test_the_client_in_the_prefix_is_both(self):
        self.add_process(203, "steam.exe", f"WINEPREFIX={self.root / 'pfx'}/")

        self.assertTrue(winsteam.env.winsteam_session_running())
        self.assertTrue(winsteam.env.steam_client_running())

    def test_a_process_in_another_prefix_is_neither(self):
        self.add_process(204, "steam.exe", "WINEPREFIX=/home/x/.wine")

        self.assertFalse(winsteam.env.winsteam_session_running())
        self.assertFalse(winsteam.env.steam_client_running())

    def test_an_unlistable_proc_stops_the_session_probe(self):
        # True would offer Force Kill; the exception already stops a reset.
        with patch.object(winsteam.env, "PROC", self.proc / "gone"):
            with self.assertRaises(OSError):
                winsteam.env.winsteam_session_running()

    def test_an_unlistable_proc_reads_as_a_running_client(self):
        with patch.object(winsteam.env, "PROC", self.proc / "gone"):
            self.assertTrue(winsteam.env.steam_client_running())


class NoSteamRootPathTests(unittest.TestCase):
    """Without a Steam root or a named setting the tool paths are None. An
    empty Path is the working directory, and a Proton build there was taken
    for the configured one."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name) / "home"
        self.home.mkdir()
        self.cwd = Path(directory.name) / "cwd"
        make_compat_tool(self.cwd, "stray", patched=True)
        (self.cwd / "stray" / "version").write_text("1700000000 stray-tag\n")
        # What a reader of Path("") would find: the working directory read
        # as a build.
        (self.cwd / "version").write_text("1700000000 cwd-tag\n")
        (self.cwd / "toolmanifest.vdf").write_text(
            '"manifest"\n{\n  "require_tool_appid" "1628350"\n}\n')
        (self.cwd / "_v2-entry-point").write_text("#!/bin/sh\n")
        wrap = self.cwd / "pressure-vessel" / "bin" / "pressure-vessel-wrap"
        wrap.parent.mkdir(parents=True)
        wrap.write_text("#!/bin/sh\n")
        wrap.chmod(0o755)
        platform = self.cwd / "sniper_platform_0.1" / "files"
        platform.mkdir(parents=True)
        (platform.parent / "usr-mtree.txt.gz").write_bytes(b"")
        (platform / "usr").mkdir()
        self.enterContext(contextlib.chdir(self.cwd))

    def test_a_proton_build_in_the_working_directory_is_not_the_tool(self):
        import winsteam.perms as perms
        resolved = build_env(self.home)

        self.assertIsNone(resolved.compat_dir)
        self.assertIsNone(resolved.tool_dir)
        self.assertEqual(resolved.tool, "")
        self.assertEqual(resolved.installed_tag(), "")
        self.assertEqual(perms._proton_requirements(resolved), [])

    def test_a_build_named_without_a_compat_folder_has_no_directory(self):
        # The name is kept, but there is nowhere to look for it: the working
        # directory's "stray" build is not it.
        resolved = build_env(self.home, WINSTEAM_TOOL="stray")

        self.assertEqual(resolved.tool, "stray")
        self.assertIsNone(resolved.compat_dir)
        self.assertIsNone(resolved.tool_dir)
        self.assertEqual(resolved.installed_tag(), "")

    def test_the_runtime_paths_are_unset_and_none_is_active(self):
        resolved = build_env(self.home)

        self.assertIsNone(resolved.runtime_dir)
        self.assertIsNone(resolved.library_runtime_dir)
        self.assertIsNone(resolved.active_runtime_dir())
        self.assertEqual(resolved.runtime_asked, "")

    def test_a_named_folder_for_builds_is_used_without_a_steam_root(self):
        compat = self.home / "builds"
        tool = make_compat_tool(compat, "wineland", patched=True)
        resolved = build_env(self.home, WINSTEAM_COMPAT_DIR=str(compat))

        self.assertEqual(resolved.compat_dir, compat)
        self.assertEqual(resolved.tool_dir, tool)

    def test_a_named_runtime_is_used_without_a_steam_root(self):
        resolved = build_env(self.home, WINSTEAM_RUNTIME_DIR="/opt/runtime")

        self.assertEqual(resolved.runtime_dir, Path("/opt/runtime"))

    def test_reload_forgets_what_was_resolved(self):
        compat = self.home / "builds"
        make_compat_tool(compat, "first", patched=True, mtime=1)
        with patch.dict(os.environ, {"HOME": str(self.home),
                                     "WINSTEAM_COMPAT_DIR": str(compat)},
                        clear=True):
            resolved = winsteam.env.Env()
            self.assertEqual(resolved.tool, "first")
            os.environ["WINSTEAM_TOOL"] = "second"
            self.assertEqual(resolved.tool, "first")
            resolved.reload()
            self.assertEqual(resolved.tool, "second")


class AbsentToolDirReaderTests(unittest.TestCase):
    """Every reader of env.tool_dir and env.compat_dir answers "nothing there"
    when they are None, instead of raising TypeError on Path(None)."""

    def absent(self, module):
        return patch.object(module, "env", SimpleNamespace(
            tool_dir=None, compat_dir=None, home=Path(winsteam.env.env.home),
            cfg={}))

    def test_no_cross_gpu_payload_is_active_in_no_build(self):
        import winsteam.compat as compat
        with self.absent(compat), patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WINSTEAM_CEF_FORCE_GPU", None)
            self.assertFalse(compat.cef_payload_active())
            self.assertFalse(compat.cef_gpu_usable())

    def test_no_build_carries_no_layers(self):
        import winsteam.vulkan_layers as layers
        with self.absent(layers):
            self.assertEqual(layers._tool_layer_roots(), ())


class ConfigFileWithoutQtTests(unittest.TestCase):
    def test_the_config_reader_and_writer_come_without_qt(self):
        # They lived in the Qt settings module, so a command-line tool that
        # saved a setting loaded PyQt6 to do it. Asked in a process of its
        # own: this one has loaded PyQt6 already.
        result = subprocess.run(
            [sys.executable, "-B", "-c",
             "import sys\n"
             "from winsteam.env import read_config, write_config\n"
             "qt = sorted(m for m in sys.modules if m.startswith('PyQt6'))\n"
             "assert not qt, qt\n"],
            cwd=Path(__file__).resolve().parents[1], capture_output=True,
            text=True, timeout=30)

        self.assertEqual(result.returncode, 0, result.stderr)
