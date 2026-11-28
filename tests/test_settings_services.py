import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
)

import winsteam.env
import winsteam.logs
import winsteam.perms as winsteam_perms
import winsteam.review
import winsteam.settings.services as services
from winsteam.settings import backup as backup_mod
from winsteam.settings.services import (
    SettingsActions,
    backup_payload,
    hid_devices,
    mark_needs_setup,
    needs_first_time_setup,
    normalize_prefix_root,
    windows_client_installed,
    register_prefix,
    restore_from_backup,
    winsteam_data_paths,
)
from winsteam.env import read_config, write_config


def completed(stdout="", stderr="", returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


class ServiceTestCase(unittest.TestCase):
    """Shared temp-directory scaffolding.

    Everything the module reaches for -- the config file and the paths hanging
    off the shared env object -- is redirected into a throwaway directory, so a
    test never sees the real installation.
    """

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.config = self.tmp / "config" / "winsteam" / "config"
        # Both: read_config and write_config resolve it in winsteam.env, and
        # the backup and restore code here calls its own imported name.
        for module in (services, winsteam.env):
            patcher = patch.object(module, "config_path", lambda: self.config)
            patcher.start()
            self.addCleanup(patcher.stop)
        # No test may put a modal box on screen; one that does would wait for a
        # click that never comes. Individual tests re-patch what they assert on.
        self.boxes = {}
        for name in ("question", "information", "warning", "critical", "exec"):
            box = patch.object(services.QMessageBox, name)
            self.boxes[name] = box.start()
            self.addCleanup(box.stop)

    def make_env(self, **overrides):
        """An env-like stand-in whose every path lives under the temp dir."""
        home = self.tmp / "home"
        state = self.tmp / "state"
        steam_root = self.tmp / "disk1" / "Steam"
        prefix_root = self.tmp / "prefix-9999998"
        values = dict(
            home=home,
            state=state,
            cache=self.tmp / "cache",
            steam_root=steam_root,
            compat_dir=steam_root / "compatibilitytools.d",
            tool_dir=steam_root / "compatibilitytools.d" / "proton",
            prefix_root=prefix_root,
            steam_dir=prefix_root
            / "pfx"
            / "drive_c"
            / "Program Files (x86)"
            / "Steam",
            extra_libraries=[],
            flatpak=False,
            flatpak_app="com.valvesoftware.Steam",
            installed_tag=lambda: "",
            reload=lambda: None,
            games_conf=self.tmp / "config" / "winsteam" / "games.conf",
        )
        values.update(overrides)
        fake = SimpleNamespace(**values)
        patcher = patch.object(services, "env", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def make_prefix(self, name="prefix-9999998", client="steam.exe"):
        root = self.tmp / name
        steam = root / "pfx" / "drive_c" / "Program Files (x86)" / "Steam"
        steam.mkdir(parents=True, exist_ok=True)
        if client:
            (steam / client).write_bytes(b"MZ")
        return root

    def make_library(self, path, games=()):
        path = Path(path)
        common = path / "steamapps" / "common"
        common.mkdir(parents=True, exist_ok=True)
        for game in games:
            (common / game).mkdir(exist_ok=True)
        return path


# ---------------------------------------------------------------------------
# config file
# ---------------------------------------------------------------------------
class ConfigFileCharacterizationTests(ServiceTestCase):
    """The exact file write_config leaves behind, and what read_config makes
    of the retired WINSTEAM_CEF_MODE spellings: pinned before the two moved
    out of this Qt module into winsteam.env, and unchanged by the move."""

    def test_the_exact_bytes_an_update_leaves(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_bytes(
            b"# my settings\n"
            b"WINSTEAM_TOOL=old\n"
            b"  # WINSTEAM_TOOL=in-a-comment\n"
            b"OTHER = keep me \n"
            b"WINSTEAM_TOOL=older-duplicate\n"
            b"\n"
            b"  WINSTEAM_WAYLAND = 1\n"
            b"caf\xe9=not utf-8\n")

        write_config({"WINSTEAM_TOOL": "new", "WINSTEAM_WAYLAND": "0",
                      "WINSTEAM_CEF_GPU": "0000:01:00.0"})

        self.assertEqual(self.config.read_bytes(),
                         b"# my settings\n"
                         b"WINSTEAM_TOOL=new\n"
                         b"  # WINSTEAM_TOOL=in-a-comment\n"
                         b"OTHER = keep me \n"
                         b"\n"
                         b"WINSTEAM_WAYLAND=0\n"
                         b"caf\xe9=not utf-8\n"
                         b"WINSTEAM_CEF_GPU=0000:01:00.0\n")

    def test_a_new_file_starts_with_its_header(self):
        write_config({"WINSTEAM_TOOL": "new"})

        self.assertEqual(self.config.read_bytes(),
                         b"# winsteam config, written by the settings panel.\n"
                         b"WINSTEAM_TOOL=new\n")

    def test_a_save_has_env_resolve_again(self):
        from winsteam.env import env

        env.tool
        write_config({"WINSTEAM_TOOL": "new"})

        self.assertEqual(env.__dict__, {"_resolved": False})

    def test_read_config_decodes_the_retired_cef_spellings(self):
        self.config.parent.mkdir(parents=True)
        for written, meant in (("auto", "software"), ("unmanaged", "gpu"),
                               ("gpu", "gpu"), ("software", "software"),
                               ("bogus", "bogus")):
            with self.subTest(written=written):
                self.config.write_text(
                    f"WINSTEAM_CEF_MODE={written}\nHAND=edited\n")

                self.assertEqual(read_config(), {"WINSTEAM_CEF_MODE": meant,
                                                 "HAND": "edited"})


class ReadConfigTests(ServiceTestCase):
    def write(self, text):
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(text)

    def test_missing_file_reads_as_no_settings_rather_than_failing(self):
        self.assertEqual(read_config(), {})

    def test_unreadable_config_reads_as_no_settings(self):
        self.config.mkdir(parents=True)

        self.assertEqual(read_config(), {})

    def test_empty_file_reads_as_no_settings(self):
        self.write("")

        self.assertEqual(read_config(), {})

    def test_comments_blank_lines_and_keyless_lines_are_skipped(self):
        self.write(
            "# a comment\n"
            "\n"
            "   \n"
            "not a setting at all\n"
            "WINSTEAM_WAYLAND=1\n"
        )

        self.assertEqual(read_config(), {"WINSTEAM_WAYLAND": "1"})

    def test_only_a_leading_hash_marks_a_comment(self):
        # An indented comment is still a comment; a '#' after the value is not.
        self.write("   # indented\nA=1 # trailing\n")

        self.assertEqual(read_config(), {"A": "1 # trailing"})

    def test_key_and_value_are_stripped_of_surrounding_whitespace(self):
        self.write("  A  =   1   \n")

        self.assertEqual(read_config(), {"A": "1"})

    def test_everything_after_the_first_equals_belongs_to_the_value(self):
        self.write("WINSTEAM_GLOBAL_ENV=DXVK_HUD=fps PROTON_LOG=1\n")

        self.assertEqual(
            read_config(),
            {"WINSTEAM_GLOBAL_ENV": "DXVK_HUD=fps PROTON_LOG=1"},
        )

    def test_a_key_with_no_value_reads_as_an_empty_string(self):
        self.write("WINSTEAM_LIBRARIES=\n")

        self.assertEqual(read_config(), {"WINSTEAM_LIBRARIES": ""})

    def test_a_repeated_key_takes_the_last_value_in_the_file(self):
        # Matches how winsteam.env loads the same file, so the two halves of
        # the tooling agree about what the config says.
        self.write("A=first\nA=second\n")

        self.assertEqual(read_config(), {"A": "second"})

    def test_carriage_returns_and_unicode_values_survive_the_parse(self):
        self.write("A=café\r\nB=naïve\n")

        self.assertEqual(read_config(), {"A": "café", "B": "naïve"})

    def test_reading_twice_gives_the_same_answer(self):
        self.write("A=1\nB=2\n")

        self.assertEqual(read_config(), read_config())


class WriteConfigTests(ServiceTestCase):
    def write(self, text):
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(text)

    def test_missing_directories_are_created_along_with_a_header(self):
        self.assertFalse(self.config.parent.exists())

        write_config({"A": "1"})

        self.assertTrue(self.config.is_file())
        text = self.config.read_text()
        self.assertTrue(text.startswith("#"))
        self.assertIn("A=1", text.splitlines())

    def test_comments_and_unrelated_keys_survive_an_update(self):
        self.write(
            "# header\n"
            "WINSTEAM_PREFIX_ROOT=/old\n"
            "\n"
            "# about libraries\n"
            "WINSTEAM_LIBRARIES=/games\n"
        )

        write_config({"WINSTEAM_PREFIX_ROOT": "/new"})

        self.assertEqual(
            self.config.read_text(),
            "# header\n"
            "WINSTEAM_PREFIX_ROOT=/new\n"
            "\n"
            "# about libraries\n"
            "WINSTEAM_LIBRARIES=/games\n",
        )

    def test_an_updated_key_keeps_its_position_in_the_file(self):
        self.write("A=1\nB=2\nC=3\n")

        write_config({"B": "changed"})

        self.assertEqual(
            self.config.read_text().splitlines(), ["A=1", "B=changed", "C=3"]
        )

    def test_a_key_the_file_does_not_have_is_appended(self):
        self.write("A=1\n")

        write_config({"B": "2"})

        self.assertEqual(self.config.read_text().splitlines(), ["A=1", "B=2"])

    def test_a_key_hiding_in_a_comment_is_not_treated_as_a_setting(self):
        self.write("# A=commented-out\n")

        write_config({"A": "1"})

        lines = self.config.read_text().splitlines()
        self.assertEqual(lines, ["# A=commented-out", "A=1"])

    def test_writing_no_updates_leaves_the_file_alone(self):
        self.write("# header\nA=1\nB=2\n")
        before = self.config.read_text()

        write_config({})

        self.assertEqual(self.config.read_text(), before)

    def test_the_file_ends_with_exactly_one_newline(self):
        self.write("A=1\n\n\n")

        write_config({"B": "2"})

        text = self.config.read_text()
        self.assertTrue(text.endswith("\n"))
        self.assertFalse(text.endswith("\n\n"))

    def test_writing_the_same_update_twice_changes_nothing_the_second_time(self):
        write_config({"A": "1", "B": "2"})
        once = self.config.read_text()

        write_config({"A": "1", "B": "2"})

        self.assertEqual(self.config.read_text(), once)

    def test_values_come_back_unchanged_through_a_save_and_reload(self):
        values = {
            "WINSTEAM_PREFIX_ROOT": "/home/someone/My Games/prefix-9999998",
            "WINSTEAM_GLOBAL_ENV": "DXVK_HUD=fps MANGOHUD=1",
            "WINSTEAM_LIBRARIES": "/disk1/Steam:/disk2/Games",
            "WINSTEAM_THEME": "café",
            "WINSTEAM_WAYLAND": "0",
        }

        write_config(values)

        self.assertEqual(read_config(), values)

    def test_an_emptied_value_replaces_the_old_one_on_reload(self):
        write_config({"WINSTEAM_LIBRARIES": "/disk1/Steam"})

        write_config({"WINSTEAM_LIBRARIES": ""})

        self.assertEqual(read_config()["WINSTEAM_LIBRARIES"], "")

    def test_a_later_write_does_not_disturb_an_earlier_unrelated_key(self):
        write_config({"A": "1"})
        write_config({"B": "2"})
        write_config({"A": "3"})

        self.assertEqual(read_config(), {"A": "3", "B": "2"})


class RegisterPrefixTests(ServiceTestCase):
    def test_registering_a_prefix_is_readable_back_as_the_prefix_setting(self):
        root = self.make_prefix()

        register_prefix(root)

        self.assertEqual(read_config()["WINSTEAM_PREFIX_ROOT"], str(root))

    def test_registering_a_prefix_leaves_other_settings_in_place(self):
        write_config({"WINSTEAM_LIBRARIES": "/disk2/Games"})

        register_prefix(self.make_prefix())

        self.assertEqual(read_config()["WINSTEAM_LIBRARIES"], "/disk2/Games")

    def test_registering_twice_records_only_the_second_prefix(self):
        first = self.make_prefix("prefix-1111111")
        second = self.make_prefix("prefix-2222222")

        register_prefix(first)
        register_prefix(second)

        self.assertEqual(read_config()["WINSTEAM_PREFIX_ROOT"], str(second))
        self.assertEqual(
            self.config.read_text().count("WINSTEAM_PREFIX_ROOT"), 1
        )


# ---------------------------------------------------------------------------
# prefix discovery
# ---------------------------------------------------------------------------
class PrefixRegisteredTests(ServiceTestCase):
    def test_a_prefix_without_a_client_is_not_a_working_install(self):
        root = self.make_prefix(client=None)
        self.make_env(
            steam_dir=root / "pfx" / "drive_c" / "Program Files (x86)" / "Steam"
        )

        self.assertFalse(windows_client_installed())

    def test_a_missing_prefix_is_not_a_working_install(self):
        self.make_env(steam_dir=self.tmp / "nowhere" / "Steam")

        self.assertFalse(windows_client_installed())

    def test_a_lowercase_client_counts_as_installed(self):
        root = self.make_prefix(client="steam.exe")
        self.make_env(
            steam_dir=root / "pfx" / "drive_c" / "Program Files (x86)" / "Steam"
        )

        self.assertTrue(windows_client_installed())

    def test_the_setup_exe_spelling_of_the_client_counts_too(self):
        # SteamSetup.exe writes "Steam.exe"; Linux will not match that against
        # "steam.exe", and reporting a working install as missing pushes the
        # user back into the wizard.
        root = self.make_prefix(client="Steam.exe")
        self.make_env(
            steam_dir=root / "pfx" / "drive_c" / "Program Files (x86)" / "Steam"
        )

        self.assertTrue(windows_client_installed())

    def test_a_directory_named_like_the_client_is_not_a_client(self):
        root = self.make_prefix(client=None)
        steam = root / "pfx" / "drive_c" / "Program Files (x86)" / "Steam"
        (steam / "steam.exe").mkdir()
        self.make_env(steam_dir=steam)

        self.assertFalse(windows_client_installed())


class NormalizePrefixRootTests(ServiceTestCase):
    def test_the_prefix_root_itself_is_accepted_without_complaint(self):
        root = self.make_prefix()

        self.assertEqual(normalize_prefix_root(root), (root, None))

    def test_picking_the_pfx_directory_resolves_to_its_parent(self):
        root = self.make_prefix()

        self.assertEqual(normalize_prefix_root(root / "pfx"), (root, None))

    def test_picking_the_steam_folder_deep_inside_resolves_to_the_root(self):
        root = self.make_prefix()
        deep = root / "pfx" / "drive_c" / "Program Files (x86)" / "Steam"

        self.assertEqual(normalize_prefix_root(deep), (root, None))

    def test_picking_drive_c_resolves_to_the_root(self):
        root = self.make_prefix()

        self.assertEqual(
            normalize_prefix_root(root / "pfx" / "drive_c"), (root, None)
        )

    def test_the_result_is_stable_when_fed_back_in(self):
        root = self.make_prefix()

        first, _ = normalize_prefix_root(root / "pfx" / "drive_c")
        second, warning = normalize_prefix_root(first)

        self.assertEqual(second, first)
        self.assertIsNone(warning)

    def test_a_relative_or_dotted_path_is_normalised_to_the_real_root(self):
        root = self.make_prefix()

        result, _ = normalize_prefix_root(f"{root}/./pfx/..")

        self.assertEqual(result, root)

    def test_a_symlinked_prefix_resolves_to_the_directory_it_points_at(self):
        root = self.make_prefix()
        link = self.tmp / "link-9999998"
        link.symlink_to(root)

        result, _ = normalize_prefix_root(link)

        self.assertEqual(result, root)

    def test_a_path_that_does_not_exist_is_refused(self):
        root, message = normalize_prefix_root(self.tmp / "nowhere")

        self.assertIsNone(root)
        self.assertIn("not a directory", message)

    def test_a_file_is_refused(self):
        target = self.tmp / "afile"
        target.write_text("x")

        root, message = normalize_prefix_root(target)

        self.assertIsNone(root)
        self.assertIn("not a directory", message)

    def test_an_ordinary_directory_is_refused_with_the_expected_layout(self):
        plain = self.tmp / "documents-1"
        plain.mkdir()

        root, message = normalize_prefix_root(plain)

        self.assertIsNone(root)
        self.assertIn("pfx/drive_c", message)

    def test_a_bare_prefix_is_refused_with_advice_about_the_pfx_wrapper(self):
        # A prefix built by something else may be <root>/drive_c with no pfx
        # level. It is recognisably a prefix, so say so instead of claiming
        # there is nothing there.
        bare = self.tmp / "bare-1"
        (bare / "drive_c").mkdir(parents=True)

        root, message = normalize_prefix_root(bare)

        self.assertIsNone(root)
        self.assertIn("wine prefix", message)
        self.assertIn("pfx", message)
        self.assertNotEqual(
            message, "no wine prefix found there (expected pfx/drive_c inside)"
        )

    def test_a_root_name_without_digits_is_accepted_but_warned_about(self):
        root = self.tmp / "MyPrefix"
        (root / "pfx" / "drive_c").mkdir(parents=True)

        result, warning = normalize_prefix_root(root)

        self.assertEqual(result, root)
        self.assertIn("MyPrefix", warning)
        self.assertIn("app id", warning)

    def test_a_prefix_with_no_windows_client_is_accepted_but_warned_about(self):
        root = self.make_prefix(client=None)

        result, warning = normalize_prefix_root(root)

        self.assertEqual(result, root)
        self.assertIn("no Windows Steam", warning)

    def test_either_spelling_of_the_client_silences_the_missing_client_warning(self):
        for spelling in ("steam.exe", "Steam.exe"):
            with self.subTest(spelling=spelling):
                root = self.make_prefix(f"prefix-{len(spelling)}0", spelling)

                self.assertEqual(normalize_prefix_root(root), (root, None))

    def test_a_unicode_prefix_name_is_handled_like_any_other(self):
        root = self.tmp / "préfixe-9999998"
        (root / "pfx" / "drive_c").mkdir(parents=True)

        result, warning = normalize_prefix_root(root)

        self.assertEqual(result, root)
        self.assertIn("no Windows Steam", warning)

    def test_a_path_with_spaces_is_handled_like_any_other(self):
        root = self.make_prefix("My Wine Prefix 9999998")

        self.assertEqual(normalize_prefix_root(root), (root, None))

    def test_a_plain_string_is_accepted_as_well_as_a_path(self):
        root = self.make_prefix()

        self.assertEqual(normalize_prefix_root(str(root)), (root, None))


# ---------------------------------------------------------------------------
# helper processes
# ---------------------------------------------------------------------------
class HelperProcessTests(ServiceTestCase):
    # ---- hid_devices ----
    def test_hid_devices_returns_what_the_scanner_found(self):
        self.make_env()
        with patch("winsteam.hid.devices",
                   return_value=[{"name": "Pad", "vidpid": "0x28DE/0x1205"}]):
            self.assertEqual(
                hid_devices(),
                [{"name": "Pad", "vidpid": "0x28DE/0x1205"}])

    def test_hid_devices_is_never_fatal(self):
        self.make_env()
        with patch("winsteam.hid.devices", side_effect=OSError):
            self.assertEqual(hid_devices(), [])


# ---------------------------------------------------------------------------
# the pending environment handed to the permission checker
# ---------------------------------------------------------------------------
def real_env(case, steam_root, prefix_root, libraries=(), tag="v2", home=None):
    """A real winsteam.env.Env for CASE, resolved from the environment the way
    the Settings window's is, with a Proton build stamped TAG under
    STEAM_ROOT, patched in as services.env."""
    if steam_root is not None:
        build = Path(steam_root) / "compatibilitytools.d" / "proton-test"
        build.mkdir(parents=True, exist_ok=True)
        (build / "proton").write_text("#!/bin/sh\n")
        (build / "version").write_text(f"1700000000 {tag}\n")
    os.environ.update(
        WINSTEAM_STEAM_ROOT=str(steam_root or ""),
        WINSTEAM_PREFIX_ROOT=str(prefix_root),
        WINSTEAM_LIBRARIES=":".join(str(x) for x in libraries),
        WINSTEAM_FLATPAK="0",
    )
    os.environ.pop("WINSTEAM_COMPAT_DIR", None)
    os.environ.pop("WINSTEAM_TOOL", None)
    if home is not None:
        os.environ["HOME"] = str(home)
    resolved = winsteam.env.Env()
    resolved.prefix_root  # resolved now, while the variables are set
    patcher = patch.object(services, "env", resolved)
    patcher.start()
    case.addCleanup(patcher.stop)
    return resolved


class PendingLibraryRootsTests(ServiceTestCase):
    """The libraries the change review vets are the pending Env's own
    library_roots, the same list the wizard checks."""

    def pending(self, libraries, steam_root="detected"):
        root = (self.make_library(self.tmp / "disk1" / "Steam")
                if steam_root == "detected" else steam_root)
        resolved = real_env(self, root, self.make_prefix(),
                            home=self.tmp / "home")
        return resolved, resolved.proposed(prefix_root=None,
                                           extra_libraries=libraries)

    def test_the_detected_install_leads_the_library_list(self):
        resolved, pending = self.pending(["/disk2/Games"])

        self.assertEqual(pending.library_roots,
                         [resolved.steam_root, Path("/disk2/Games")])

    def test_a_library_repeating_the_detected_install_is_not_listed_twice(self):
        root = self.make_library(self.tmp / "disk1" / "Steam")
        _resolved, pending = self.pending([str(root), "/disk2/Games"],
                                          steam_root=root)

        self.assertEqual(pending.library_roots, [root, Path("/disk2/Games")])

    def test_a_repeated_extra_library_is_not_listed_twice(self):
        _resolved, pending = self.pending(["/disk2/Games", "/disk2/Games"])

        self.assertEqual(pending.library_roots.count(Path("/disk2/Games")), 1)

    def test_no_detected_install_means_only_the_extras_are_listed(self):
        _resolved, pending = self.pending(["/disk2/Games"], steam_root=None)

        self.assertIsNone(pending.steam_root)
        self.assertEqual(pending.library_roots, [Path("/disk2/Games")])

    def test_it_satisfies_everything_the_permission_checker_reads(self):
        # The checker takes an env-like object; a missing attribute would only
        # surface as a crash in the middle of the review dialog.
        library = self.make_library(self.tmp / "disk2" / "Games")
        _resolved, pending = self.pending([str(library)])
        requirements = winsteam_perms.requirements(pending)

        self.assertTrue(
            any("Wine prefix" in r.label for r in requirements), requirements
        )
        self.assertTrue(
            any(str(library) in str(r.target) for r in requirements), requirements
        )


# ---------------------------------------------------------------------------
# library list editing
# ---------------------------------------------------------------------------
class LibraryListTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.disk1 = self.tmp / "disk1"
        self.disk2 = self.tmp / "disk2"
        self.steam_root = self.make_library(self.disk1 / "Steam")
        self.env = self.make_env(steam_root=self.steam_root)
        self.dialog = SettingsActions()
        self.addCleanup(self.dialog.deleteLater)
        self.dialog.lib_list = QListWidget(self.dialog)
        self.dialog.lib_note = QLabel(self.dialog)
        self.dialog.prefix_edit = QLineEdit(self.dialog)

    def add_row(self, path):
        item = QListWidgetItem("")
        item.setData(Qt.ItemDataRole.UserRole, str(path))
        self.dialog.lib_list.addItem(item)
        return item

    def row_paths(self):
        return [
            self.dialog.lib_list.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(self.dialog.lib_list.count())
        ]

    # ---- load ----
    def test_the_detected_install_leads_the_list_and_carries_no_path(self):
        write_config({"WINSTEAM_LIBRARIES": str(self.disk2 / "Games")})

        self.dialog.load_libraries()

        self.assertEqual(self.row_paths(), ["", str(self.disk2 / "Games")])

    def test_a_configured_copy_of_the_detected_install_is_not_shown_twice(self):
        write_config(
            {
                "WINSTEAM_LIBRARIES": ":".join(
                    [str(self.steam_root), str(self.disk2 / "Games")]
                )
            }
        )

        self.dialog.load_libraries()

        self.assertEqual(self.row_paths(), ["", str(self.disk2 / "Games")])

    def test_an_empty_library_setting_leaves_only_the_detected_install(self):
        write_config({"WINSTEAM_LIBRARIES": ""})

        self.dialog.load_libraries()

        self.assertEqual(self.row_paths(), [""])

    def test_loading_twice_does_not_duplicate_the_rows(self):
        write_config({"WINSTEAM_LIBRARIES": str(self.disk2 / "Games")})

        self.dialog.load_libraries()
        self.dialog.load_libraries()

        self.assertEqual(self.row_paths(), ["", str(self.disk2 / "Games")])

    def test_the_detected_row_cannot_be_selected(self):
        self.dialog.load_libraries()

        flags = self.dialog.lib_list.item(0).flags()
        self.assertFalse(bool(flags & Qt.ItemFlag.ItemIsSelectable))

    def test_no_detected_install_means_only_the_configured_folders(self):
        self.make_env(steam_root=None)
        write_config({"WINSTEAM_LIBRARIES": str(self.disk2 / "Games")})

        self.dialog.load_libraries()

        self.assertEqual(self.row_paths(), [str(self.disk2 / "Games")])

    # ---- collect ----
    def test_only_user_added_folders_are_collected_for_the_config(self):
        self.dialog.load_libraries()
        self.add_row(self.disk2 / "Games")
        self.add_row(self.disk2 / "More")

        self.assertEqual(
            self.dialog.collect_libraries(),
            f"{self.disk2 / 'Games'}:{self.disk2 / 'More'}",
        )

    def test_a_list_holding_only_the_detected_install_collects_nothing(self):
        self.dialog.load_libraries()

        self.assertEqual(self.dialog.collect_libraries(), "")

    def test_what_is_collected_reloads_into_the_same_rows(self):
        self.dialog.load_libraries()
        self.add_row(self.disk2 / "Games")

        write_config({"WINSTEAM_LIBRARIES": self.dialog.collect_libraries()})
        self.dialog.load_libraries()

        self.assertEqual(self.row_paths(), ["", str(self.disk2 / "Games")])

    # ---- row rendering ----
    def test_a_row_reports_the_drive_it_will_be_reached_through(self):
        self.dialog.load_libraries()

        text = self.dialog.lib_list.item(0).text()
        self.assertRegex(text, r"^[A-Z]:\\Steam\s")
        self.assertIn(str(self.steam_root), text)
        self.assertIn("detected", text)

    def test_a_user_added_row_is_not_labelled_as_detected(self):
        self.dialog.load_libraries()
        self.add_row(self.disk2 / "Games")

        self.dialog._relabel_libraries()

        self.assertNotIn("detected", self.dialog.lib_list.item(1).text())

    def test_folders_on_one_disk_are_reported_as_sharing_a_drive_letter(self):
        self.make_library(self.disk1 / "SteamLibrary")
        self.dialog.load_libraries()
        self.add_row(self.disk1 / "SteamLibrary")
        self.add_row(self.disk2 / "Games")

        self.dialog._relabel_libraries()
        self.dialog._update_lib_note()

        letters = {
            self.dialog.lib_list.item(i).text()[0]
            for i in range(self.dialog.lib_list.count())
        }
        self.assertEqual(len(letters), 2)
        self.assertIn("3 folder(s)", self.dialog.lib_note.text())
        self.assertIn("2 drive letter(s)", self.dialog.lib_note.text())

    def test_the_note_counts_the_detected_install_among_the_folders(self):
        self.dialog.load_libraries()

        self.assertIn("1 folder(s)", self.dialog.lib_note.text())

    # ---- add ----
    def test_adding_a_library_folder_stores_it_and_re_renders_the_list(self):
        library = self.make_library(self.disk2 / "Games")
        self.dialog.load_libraries()

        with patch.object(
            services.QFileDialog, "getExistingDirectory", return_value=str(library)
        ):
            self.dialog.add_library()

        self.assertEqual(self.row_paths(), ["", str(library)])
        self.assertIn(str(library), self.dialog.lib_list.item(1).text())
        self.assertIn("2 folder(s)", self.dialog.lib_note.text())
        self.assertFalse(self.boxes["warning"].called)

    def test_picking_the_steamapps_folder_stores_its_parent_instead(self):
        library = self.make_library(self.disk2 / "Games")
        self.dialog.load_libraries()

        with patch.object(
            services.QFileDialog,
            "getExistingDirectory",
            return_value=str(library / "steamapps"),
        ):
            self.dialog.add_library()

        self.assertEqual(self.row_paths(), ["", str(library)])

    def test_a_folder_without_steamapps_is_refused_with_an_explanation(self):
        plain = self.disk2 / "NotALibrary"
        plain.mkdir(parents=True)
        self.dialog.load_libraries()

        with (
            patch.object(
                services.QFileDialog,
                "getExistingDirectory",
                return_value=str(plain),
            ),
            patch.object(services.QMessageBox, "warning") as warning,
        ):
            self.dialog.add_library()

        self.assertEqual(self.row_paths(), [""])
        self.assertIn("steamapps", warning.call_args.args[2])

    def test_cancelling_the_folder_picker_adds_nothing(self):
        self.dialog.load_libraries()

        with patch.object(
            services.QFileDialog, "getExistingDirectory", return_value=""
        ):
            self.dialog.add_library()

        self.assertEqual(self.row_paths(), [""])

    def test_adding_the_same_folder_twice_is_refused(self):
        library = self.make_library(self.disk2 / "Games")
        self.dialog.load_libraries()

        with patch.object(
            services.QFileDialog, "getExistingDirectory", return_value=str(library)
        ):
            self.dialog.add_library()
            with patch.object(services.QMessageBox, "information") as info:
                self.dialog.add_library()

        self.assertEqual(self.row_paths(), ["", str(library)])
        self.assertIn("already", info.call_args.args[2].lower())

    def test_adding_the_detected_install_again_is_refused(self):
        self.dialog.load_libraries()

        with (
            patch.object(
                services.QFileDialog,
                "getExistingDirectory",
                return_value=str(self.steam_root),
            ),
            patch.object(services.QMessageBox, "information") as info,
        ):
            self.dialog.add_library()

        self.assertEqual(self.row_paths(), [""])
        self.assertTrue(info.called)

    # ---- delete ----
    def test_removing_a_selected_folder_drops_it_from_the_list(self):
        self.dialog.load_libraries()
        item = self.add_row(self.disk2 / "Games")
        item.setSelected(True)

        self.dialog.remove_library()

        self.assertEqual(self.row_paths(), [""])
        self.assertIn("1 folder(s)", self.dialog.lib_note.text())

    def test_the_detected_install_is_never_removed(self):
        self.dialog.load_libraries()
        self.dialog.lib_list.item(0).setSelected(True)

        self.dialog.remove_library()

        self.assertEqual(self.row_paths(), [""])

    def test_a_row_with_no_folder_behind_it_is_never_removed(self):
        # Whatever put it there, a row carrying no path stands for the detected
        # install, which the list must not lose.
        self.dialog.load_libraries()
        item = self.add_row("")
        item.setSelected(True)

        self.dialog.remove_library()

        self.assertEqual(self.dialog.lib_list.count(), 2)

    def test_removing_nothing_leaves_the_list_alone(self):
        self.dialog.load_libraries()
        self.add_row(self.disk2 / "Games")

        self.dialog.remove_library()

        self.assertEqual(self.row_paths(), ["", str(self.disk2 / "Games")])

    def test_removing_one_of_two_folders_keeps_the_other(self):
        self.dialog.load_libraries()
        keep = self.add_row(self.disk2 / "Keep")
        drop = self.add_row(self.disk2 / "Drop")
        drop.setSelected(True)

        self.dialog.remove_library()

        self.assertEqual(self.row_paths(), ["", str(self.disk2 / "Keep")])
        self.assertIn(str(self.disk2 / "Keep"), keep.text())


# ---------------------------------------------------------------------------
# the prefix being predicted against
# ---------------------------------------------------------------------------
class PendingPrefixTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.env = self.make_env()
        self.dialog = SettingsActions()
        self.addCleanup(self.dialog.deleteLater)
        self.dialog.prefix_edit = QLineEdit(self.dialog)

    def test_an_empty_box_falls_back_to_the_saved_prefix(self):
        self.assertEqual(
            self.dialog._pending_prefix_root(), self.env.prefix_root
        )

    def test_whitespace_only_counts_as_empty(self):
        self.dialog.prefix_edit.setText("   ")

        self.assertEqual(
            self.dialog._pending_prefix_root(), self.env.prefix_root
        )

    def test_a_deep_pick_is_reduced_to_the_prefix_root(self):
        root = self.make_prefix()
        self.dialog.prefix_edit.setText(str(root / "pfx" / "drive_c"))

        self.assertEqual(self.dialog._pending_prefix_root(), root)

    def test_a_half_typed_path_is_used_as_typed(self):
        # Nothing exists there yet, which is exactly the case while the user is
        # still typing, and predicts "no drives mounted" rather than crashing.
        self.dialog.prefix_edit.setText("/does/not/exist/yet")

        self.assertEqual(
            self.dialog._pending_prefix_root(), "/does/not/exist/yet"
        )

    def test_a_missing_prefix_box_falls_back_to_the_saved_prefix(self):
        del self.dialog.prefix_edit

        self.assertEqual(
            self.dialog._pending_prefix_root(), self.env.prefix_root
        )

    def test_relabelling_is_skipped_before_the_library_list_exists(self):
        # The slot fires on every keystroke, including while the dialog is
        # still being assembled, and a raise from a Qt slot aborts the process.
        self.assertIsNone(self.dialog._prefix_changed("anything"))

        self.dialog.lib_list = None
        self.assertIsNone(self.dialog._prefix_changed())

    def test_a_failure_while_relabelling_never_escapes_the_slot(self):
        self.dialog.lib_list = QListWidget(self.dialog)
        self.dialog.lib_note = QLabel(self.dialog)

        with patch.object(
            services, "assign_drive_letters", side_effect=RuntimeError("boom")
        ):
            self.assertIsNone(self.dialog._prefix_changed())

    def test_pointing_at_another_prefix_re_renders_the_library_rows(self):
        # Drive letters come out of the prefix's dosdevices, so the whole list
        # has to be redrawn when the prefix changes, not just one row.
        library = self.make_library(self.tmp / "disk2" / "Games")
        self.dialog.lib_list = QListWidget(self.dialog)
        self.dialog.lib_note = QLabel(self.dialog)
        item = QListWidgetItem("stale")
        item.setData(Qt.ItemDataRole.UserRole, str(library))
        self.dialog.lib_list.addItem(item)

        self.dialog.prefix_edit.setText(str(self.make_prefix()))
        self.dialog._prefix_changed()

        self.assertIn(str(library), item.text())
        self.assertIn("drive letter(s)", self.dialog.lib_note.text())

    def test_a_prefix_that_cannot_be_parsed_is_used_as_typed(self):
        # A folder, so the prefix walk is reached and its failure is seen.
        self.dialog.prefix_edit.setText(str(self.tmp))

        with patch.object(
            winsteam.env, "prefix_root_of", side_effect=RuntimeError("boom")
        ):
            self.assertEqual(self.dialog._pending_prefix_root(), str(self.tmp))


class PrefixFeedbackTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.env = self.make_env()
        self.dialog = SettingsActions()
        self.addCleanup(self.dialog.deleteLater)
        self.dialog.prefix_edit = QLineEdit(self.dialog)
        self.dialog.prefix_note = QLabel(self.dialog)

    def test_an_empty_box_says_nothing_at_all(self):
        self.dialog.prefix_note.setText("stale")
        self.dialog.prefix_edit.setText("  ")

        self.dialog.check_prefix()

        self.assertEqual(self.dialog.prefix_note.text(), "")

    def test_a_working_prefix_is_reported_as_such(self):
        self.dialog.prefix_edit.setText(str(self.make_prefix()))

        self.dialog.check_prefix()

        self.assertIn("found", self.dialog.prefix_note.text())
        self.assertEqual(self.dialog.prefix_note.property("tone"), "success")

    def test_a_path_that_is_not_a_prefix_warns_without_blocking(self):
        self.dialog.prefix_edit.setText(str(self.tmp / "not/created/yet"))

        self.dialog.check_prefix()

        self.assertTrue(self.dialog.prefix_note.text())
        self.assertEqual(self.dialog.prefix_note.property("tone"), "warning")

    def test_a_prefix_with_a_warning_is_shown_as_a_warning(self):
        self.dialog.prefix_edit.setText(str(self.make_prefix(client=None)))

        self.dialog.check_prefix()

        self.assertIn("no Windows Steam", self.dialog.prefix_note.text())
        self.assertEqual(self.dialog.prefix_note.property("tone"), "warning")

    def test_browsing_to_a_prefix_writes_the_root_into_the_box(self):
        root = self.make_prefix()

        with patch.object(
            services.QFileDialog,
            "getExistingDirectory",
            return_value=str(root / "pfx"),
        ):
            self.dialog.browse_prefix()

        self.assertEqual(self.dialog.prefix_edit.text(), str(root))
        self.assertFalse(self.boxes["warning"].called)

    def test_cancelling_the_prefix_picker_leaves_the_box_alone(self):
        self.dialog.prefix_edit.setText("/kept")

        with patch.object(
            services.QFileDialog, "getExistingDirectory", return_value=""
        ):
            self.dialog.browse_prefix()

        self.assertEqual(self.dialog.prefix_edit.text(), "/kept")

    def test_browsing_to_something_that_is_not_a_prefix_is_refused(self):
        self.dialog.prefix_edit.setText("/kept")
        plain = self.tmp / "documents-1"
        plain.mkdir()

        with (
            patch.object(
                services.QFileDialog,
                "getExistingDirectory",
                return_value=str(plain),
            ),
            patch.object(services.QMessageBox, "warning") as warning,
        ):
            self.dialog.browse_prefix()

        self.assertEqual(self.dialog.prefix_edit.text(), "/kept")
        self.assertIn("pfx", warning.call_args.args[2])


# ---------------------------------------------------------------------------
# maintenance actions
# ---------------------------------------------------------------------------
class ResetTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.env = self.make_env()
        self.dialog = SettingsActions()
        self.addCleanup(self.dialog.deleteLater)
        self.env.cache.mkdir(parents=True)
        (self.env.cache / "art.png").write_bytes(b"x")
        self.env.state.mkdir(parents=True)
        (self.env.state / "session-appid").write_text("9999998")
        (self.env.state / "logs").mkdir()
        self.env.home.mkdir(parents=True)
        (self.env.home / "winsteam-games.conf").write_text("[game]\n")
        write_config({"WINSTEAM_PREFIX_ROOT": str(self.env.prefix_root)})
        self.prefix = self.make_prefix()

    def reset(self, everything):
        with patch.object(services.QMessageBox, "information") as info:
            self.dialog._perform_reset(everything)
        return info.call_args.args[2]

    def test_resetting_data_clears_the_cache_session_and_settings(self):
        self.reset(False)

        self.assertFalse(self.env.cache.exists())
        self.assertFalse((self.env.state / "session-appid").exists())
        self.assertFalse(self.config.exists())

    def test_resetting_data_keeps_the_prefix_and_the_rest_of_the_state(self):
        self.reset(False)

        self.assertTrue(self.prefix.is_dir())
        self.assertTrue((self.env.state / "logs").is_dir())

    def test_resetting_everything_also_removes_the_prefix(self):
        self.reset(True)

        self.assertFalse(self.prefix.exists())
        self.assertFalse(self.config.exists())

    def test_the_report_counts_what_was_actually_removed(self):
        message = self.reset(False)

        self.assertIn("Removed 4 item(s)", message)
        self.assertNotIn("Could not remove", message)
        self.assertIn("first-time setup", message)

    def test_things_that_were_already_gone_are_not_counted_or_blamed(self):
        shutil.rmtree(self.env.cache)
        (self.env.state / "session-appid").unlink()

        message = self.reset(False)

        self.assertIn("Removed 2 item(s)", message)
        self.assertNotIn("Could not remove", message)

    def test_a_folder_that_cannot_be_deleted_is_reported_not_swallowed(self):
        with patch.object(
            services.shutil, "rmtree", side_effect=OSError(13, "Permission denied")
        ):
            message = self.reset(False)

        self.assertIn("Could not remove", message)
        self.assertIn("Permission denied", message)
        self.assertTrue(self.env.cache.is_dir())
        # The failures do not stop the rest of the reset.
        self.assertFalse(self.config.exists())

    def test_resetting_twice_is_harmless(self):
        self.reset(False)
        message = self.reset(False)

        self.assertIn("Removed 0 item(s)", message)
        self.assertNotIn("Could not remove", message)

    def test_the_dialog_closes_once_the_reset_has_run(self):
        results = []
        self.dialog.finished.connect(results.append)

        self.reset(False)

        self.assertEqual(results, [QDialog.DialogCode.Accepted.value])


class ResetConfirmationTests(ServiceTestCase):
    """The button dance in front of _perform_reset, which is what stops an accident."""

    def setUp(self):
        super().setUp()
        self.env = self.make_env()
        self.env.home.mkdir(parents=True)
        self.dialog = SettingsActions()
        self.addCleanup(self.dialog.deleteLater)
        self.prefix = self.make_prefix()
        write_config({"WINSTEAM_PREFIX_ROOT": str(self.prefix)})

    def choose(self, label, answers, backup_ok=True):
        """Click the scope button whose text contains `label`, then answer the
        backup prompt and the confirmation in turn."""
        remaining = list(answers)
        self.backup_calls = 0

        def fake_exec(box):
            return 0

        def clicked(box):
            if label is None:
                return None
            matches = [b for b in box.buttons() if label in b.text()]
            self.assertEqual(len(matches), 1, [b.text() for b in box.buttons()])
            return matches[0]

        def question(*_args, **_kwargs):
            return remaining.pop(0)

        def fake_backup():
            self.backup_calls += 1
            return backup_ok

        with (
            patch.object(services.QMessageBox, "exec", fake_exec),
            patch.object(services.QMessageBox, "clickedButton", clicked),
            patch.object(services.QMessageBox, "question", question),
            patch.object(services.QMessageBox, "information"),
            patch.object(self.dialog, "backup_winsteam", fake_backup),
        ):
            self.dialog.reset_winsteam()
        return remaining

    def test_a_running_session_stops_the_reset_before_any_question(self):
        asked = []
        with (
            patch.object(services, "session_running", return_value=True),
            patch.object(services.QMessageBox, "warning") as warned,
            patch.object(services.QMessageBox, "exec",
                         lambda box: asked.append("scope")),
            patch.object(services.QMessageBox, "question",
                         lambda *a, **k: asked.append("question")),
            patch.object(self.dialog, "_perform_reset") as performed,
        ):
            self.dialog.reset_winsteam()

        self.assertEqual(asked, [])
        self.assertFalse(performed.called)
        self.assertEqual(warned.call_args.args[1], "Windows Steam is running")
        self.assertIn("Force Kill Steam", warned.call_args.args[2])
        self.assertTrue(self.config.exists())
        self.assertTrue(self.prefix.is_dir())

    def test_with_nothing_running_the_reset_asks_its_questions(self):
        with (
            patch.object(services, "session_running", return_value=False),
            patch.object(services.QMessageBox, "warning") as warned,
        ):
            self.choose("Cancel", [])
        self.assertFalse(warned.called)

    def test_the_session_check_is_the_prefix_wide_one(self):
        # Not steam.exe alone: a game or a helper left in the prefix is as
        # much in the way of deleting it as the client is.
        with patch("winsteam.env.winsteam_session_running",
                   return_value=True) as wide:
            self.assertTrue(services.session_running())
        self.assertTrue(wide.called)

    def test_dismissing_the_first_box_destroys_nothing(self):
        self.choose(None, [])

        self.assertTrue(self.config.exists())
        self.assertTrue(self.prefix.is_dir())

    def test_choosing_cancel_destroys_nothing(self):
        self.choose("Cancel", [])

        self.assertTrue(self.config.exists())
        self.assertTrue(self.prefix.is_dir())

    def test_cancelling_the_backup_prompt_destroys_nothing(self):
        self.choose("settings", [QMessageBox.StandardButton.Cancel])

        self.assertTrue(self.config.exists())
        self.assertEqual(self.backup_calls, 0)

    def test_backing_out_of_the_confirmation_destroys_nothing(self):
        self.choose(
            "settings",
            [QMessageBox.StandardButton.No, QMessageBox.StandardButton.No],
        )

        self.assertTrue(self.config.exists())

    def test_declining_the_backup_then_confirming_resets(self):
        remaining = self.choose(
            "settings",
            [QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes],
        )

        self.assertEqual(remaining, [])
        self.assertEqual(self.backup_calls, 0)
        self.assertFalse(self.config.exists())
        self.assertTrue(self.prefix.is_dir())

    def test_a_requested_backup_runs_before_the_reset(self):
        self.choose(
            "settings",
            [QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Yes],
        )

        self.assertEqual(self.backup_calls, 1)
        self.assertFalse(self.config.exists())

    def test_a_backup_that_is_not_written_stops_the_reset(self):
        # Asking for a backup and then cancelling the save dialog must not go
        # on to delete exactly what the user tried to preserve.
        self.choose("settings", [QMessageBox.StandardButton.Yes],
                    backup_ok=False)

        self.assertEqual(self.backup_calls, 1)
        self.assertTrue(self.config.exists())

    def test_the_wider_reset_removes_the_prefix_too(self):
        self.choose(
            "everything",
            [QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes],
        )

        self.assertFalse(self.config.exists())
        self.assertFalse(self.prefix.exists())


class ResetMappingsTests(ServiceTestCase):
    """The Proton mappings WinSteam wrote into the Linux client stay
    through a reset, and so does their record; the reset says so."""

    SENTENCE = ("The Proton mappings WinSteam wrote into Linux Steam for 2 "
                "game(s) stay too; after setup, \"Remove WinSteam's Proton "
                "mappings\" in Settings takes them back.")

    def setUp(self):
        super().setUp()
        self.env = self.make_env()
        self.env.home.mkdir(parents=True)
        self.env.state.mkdir(parents=True)
        self.dialog = SettingsActions()
        self.addCleanup(self.dialog.deleteLater)
        self.make_prefix()
        write_config({"WINSTEAM_PREFIX_ROOT": str(self.env.prefix_root)})
        self.record = self.env.state / "linux-mappings"

    def texts(self, label):
        said = []

        def clicked(box):
            return next(b for b in box.buttons() if label in b.text())

        def question(_parent, title, text, *_a, **_k):
            # No backup, then no to the confirmation: nothing is reset.
            said.append((title, text))
            return QMessageBox.StandardButton.No

        with (
            patch.object(services, "session_running", return_value=False),
            patch.object(services.QMessageBox, "exec", lambda box: 0),
            patch.object(services.QMessageBox, "clickedButton", clicked),
            patch.object(services.QMessageBox, "question", question),
            patch.object(self.dialog, "_perform_reset") as performed,
        ):
            self.dialog.reset_winsteam()
        performed.assert_not_called()
        return said

    def test_both_scopes_say_the_mappings_stay_and_how_to_take_them_back(self):
        self.record.write_text("105600\tproton_experimental\n"
                               "6310\tproton_experimental\n"
                               "not a row\n")
        for label in ("settings", "everything"):
            with self.subTest(label=label):
                said = self.texts(label)

                self.assertEqual([t for t, _ in said],
                                 ["Back up first?", "Reset WinSteam"])
                for _title, text in said:
                    self.assertIn(services.RESET_KEEPS + " " + self.SENTENCE,
                                  text)

    def test_without_a_record_nothing_is_said_of_mappings(self):
        for content in (None, "", "garbage\n"):
            with self.subTest(content=content):
                if content is None:
                    self.record.unlink(missing_ok=True)
                else:
                    self.record.write_text(content)

                for _title, text in self.texts("settings"):
                    self.assertIn(services.RESET_KEEPS, text)
                    self.assertNotIn("Proton mappings", text)

    def test_the_record_survives_both_resets(self):
        for everything in (False, True):
            with self.subTest(everything=everything):
                self.record.write_text("105600\tproton_experimental\n")
                with patch.object(services.QMessageBox, "information"):
                    self.dialog._perform_reset(everything)
                self.assertEqual(self.record.read_text(),
                                 "105600\tproton_experimental\n")


class DataPathTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.env = self.make_env()

    def test_the_prefix_is_never_in_the_data_only_set(self):
        self.assertNotIn(self.env.prefix_root, winsteam_data_paths())

    def test_the_wider_set_adds_the_prefix_and_only_the_prefix(self):
        data = winsteam_data_paths()
        both = winsteam_data_paths(include_prefix=True)
        self.assertEqual(set(both) - set(data), {self.env.prefix_root})

    def test_logs_are_kept_out_of_the_reset_set(self):
        # Logs are diagnostics, not settings or per-game data.
        self.assertNotIn(self.env.state / "logs", winsteam_data_paths())

    def test_the_cache_settings_and_per_game_config_are_all_covered(self):
        paths = winsteam_data_paths()
        self.assertIn(self.env.cache, paths)
        self.assertIn(self.config, paths)
        self.assertIn(self.env.games_conf, paths)
        self.assertIn(self.env.home / "winsteam-games.conf", paths)
        self.assertIn(self.env.state / "session-owner", paths)


class FirstTimeSetupStateTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.env = self.make_env()
        self.env.state.mkdir(parents=True)

    def test_a_registered_prefix_and_no_marker_means_no_setup_needed(self):
        self.make_prefix()
        self.assertFalse(needs_first_time_setup())

    def test_a_missing_prefix_means_setup_is_needed(self):
        self.assertTrue(needs_first_time_setup())

    def test_the_marker_forces_setup_even_with_a_working_prefix(self):
        self.make_prefix()
        mark_needs_setup()
        self.assertTrue(needs_first_time_setup())

    def test_clearing_the_marker_lets_a_working_prefix_through(self):
        self.make_prefix()
        mark_needs_setup()
        services.clear_needs_setup()
        self.assertFalse(needs_first_time_setup())

    def test_registering_a_prefix_clears_the_marker(self):
        self.make_prefix()
        mark_needs_setup()
        register_prefix(self.env.prefix_root)
        self.assertFalse(services._setup_marker().exists())

    def test_naming_the_backup_and_the_stamp_are_single_tokens(self):
        # parse_backup recovers the created stamp as one whitespace-delimited
        # token, so the stamp must never contain a space.
        self.assertNotIn(" ", services._backup_timestamp())
        name = services._default_backup_name()
        self.assertTrue(name.startswith("winsteam-backup-"))
        self.assertTrue(name.endswith(".bak"))
        self.assertNotIn(" ", name)

    def test_a_marker_that_cannot_be_written_does_not_raise(self):
        # Best-effort: a reset must finish even if the marker cannot be dropped.
        self.make_prefix()
        with patch.object(services.Path, "write_text",
                          side_effect=OSError(13, "denied")):
            mark_needs_setup()  # must not raise


class BackupPayloadTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.env = self.make_env()
        self.config.parent.mkdir(parents=True)
        self.config.write_text("WINSTEAM_THEME=dark\n")
        self.env.games_conf.parent.mkdir(parents=True, exist_ok=True)
        self.env.games_conf.write_text("[220]\nNAME=Half-Life 2\n")

    def test_the_payload_reads_the_settings_and_per_game_files(self):
        settings, games = backup_payload()
        self.assertIn("WINSTEAM_THEME=dark", settings)
        self.assertIn("NAME=Half-Life 2", games)

    def test_missing_files_read_as_empty_rather_than_raising(self):
        self.config.unlink()
        self.env.games_conf.unlink()
        self.assertEqual(backup_payload(), ("", ""))

    def test_a_file_that_is_there_but_cannot_be_read_raises(self):
        # Read as "" it became a backup of nothing that said it was saved.
        for broken in (self.config, self.env.games_conf):
            with self.subTest(file=broken.name):
                text = broken.read_text()
                broken.unlink()
                broken.mkdir()
                with self.assertRaises(OSError):
                    backup_payload()
                broken.rmdir()
                broken.write_text(text)

    def test_restoring_writes_both_files_back(self):
        self.config.unlink()
        self.env.games_conf.unlink()
        parsed = backup_mod.Backup(settings="WINSTEAM_THEME=light\n",
                                   games="[400]\nNAME=Portal\n")
        restore_from_backup(parsed)
        # Exactly one line break at the end, whatever the payload came with.
        self.assertEqual(self.config.read_text(), "WINSTEAM_THEME=light\n")
        self.assertEqual(self.env.games_conf.read_text(),
                         "[400]\nNAME=Portal\n")

    def test_a_restored_file_ends_its_last_line(self):
        # The shell half reads the settings a line at a time and never sees a
        # last line that has no line break after it.
        target = self.tmp / "round.bak"
        backup_mod.write_backup(target, *backup_payload())
        before = (self.config.read_bytes(), self.env.games_conf.read_bytes())
        restore_from_backup(backup_mod.read_backup(target))
        self.assertEqual(
            (self.config.read_bytes(), self.env.games_conf.read_bytes()),
            before)
        self.assertTrue(self.config.read_bytes().endswith(b"=dark\n"))
        self.assertTrue(
            self.env.games_conf.read_bytes().endswith(b"Half-Life 2\n"))

    def test_an_empty_payload_restores_an_empty_file(self):
        restore_from_backup(backup_mod.Backup(settings="", games=""))
        self.assertEqual(self.config.read_bytes(), b"")
        self.assertEqual(self.env.games_conf.read_bytes(), b"")

    def test_restoring_clears_a_pending_setup_marker(self):
        self.env.state.mkdir(parents=True, exist_ok=True)
        mark_needs_setup()
        restore_from_backup(backup_mod.Backup(settings="", games=""))
        self.assertFalse(services._setup_marker().exists())


class BackupDialogTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.env = self.make_env()
        self.dialog = SettingsActions()
        self.addCleanup(self.dialog.deleteLater)
        self.config.parent.mkdir(parents=True)
        self.config.write_text("WINSTEAM_THEME=dark\nWINSTEAM_LIBRARIES=/a\n")
        self.env.games_conf.parent.mkdir(parents=True, exist_ok=True)
        self.env.games_conf.write_text("[220]\nNAME=Half-Life 2\n")

    def test_a_backup_writes_a_readable_file_at_the_chosen_path(self):
        target = self.tmp / "my-backup.bak"
        with patch.object(services.QFileDialog, "getSaveFileName",
                          return_value=(str(target), "")):
            self.assertTrue(self.dialog.backup_winsteam())
        parsed = backup_mod.read_backup(target)
        self.assertIn("WINSTEAM_THEME=dark", parsed.settings)
        self.assertIn("NAME=Half-Life 2", parsed.games)

    def test_the_bak_suffix_is_added_when_the_user_leaves_it_off(self):
        chosen = self.tmp / "plain"
        with patch.object(services.QFileDialog, "getSaveFileName",
                          return_value=(str(chosen), "")):
            self.dialog.backup_winsteam()
        self.assertTrue((self.tmp / "plain.bak").is_file())

    def test_cancelling_the_save_dialog_writes_nothing_and_reports_false(self):
        with patch.object(services.QFileDialog, "getSaveFileName",
                          return_value=("", "")):
            self.assertFalse(self.dialog.backup_winsteam())

    def test_a_backup_that_cannot_be_written_reports_false_not_true(self):
        # reset relies on this False to abort before deleting anything.
        target = self.tmp / "out.bak"
        with (
            patch.object(services.QFileDialog, "getSaveFileName",
                         return_value=(str(target), "")),
            patch.object(backup_mod, "write_backup",
                         side_effect=OSError(13, "denied")),
            patch.object(services.QMessageBox, "warning") as warned,
        ):
            self.assertFalse(self.dialog.backup_winsteam())
        self.assertTrue(warned.called)
        self.assertFalse(target.exists())

    def test_a_config_that_cannot_be_read_is_a_failed_backup(self):
        # reset deletes the original after a True: it must not get one for a
        # backup that holds nothing.
        target = self.tmp / "out.bak"
        self.config.unlink()
        self.config.mkdir()
        with (
            patch.object(services.QFileDialog, "getSaveFileName",
                         return_value=(str(target), "")),
            patch.object(services.QMessageBox, "warning") as warned,
            patch.object(services.QMessageBox, "information") as told,
        ):
            self.assertFalse(self.dialog.backup_winsteam())
        self.assertEqual(warned.call_args.args[1], "Backup failed")
        self.assertIn("Could not read", warned.call_args.args[2])
        self.assertIn(str(self.config), warned.call_args.args[2])
        told.assert_not_called()
        self.assertFalse(target.exists())

    def test_restoring_replaces_the_settings_and_per_game_config(self):
        source = self.tmp / "in.bak"
        backup_mod.write_backup(source, "WINSTEAM_THEME=light\n",
                                "[400]\nNAME=Portal\n")
        self.boxes["question"].return_value = QMessageBox.StandardButton.Yes
        with patch.object(services.QFileDialog, "getOpenFileName",
                          return_value=(str(source), "")):
            self.dialog.restore_winsteam()
        self.assertIn("WINSTEAM_THEME=light", self.config.read_text())
        self.assertIn("NAME=Portal", self.env.games_conf.read_text())

    def test_declining_the_restore_confirmation_changes_nothing(self):
        source = self.tmp / "in.bak"
        backup_mod.write_backup(source, "WINSTEAM_THEME=light\n", "")
        self.boxes["question"].return_value = QMessageBox.StandardButton.No
        with patch.object(services.QFileDialog, "getOpenFileName",
                          return_value=(str(source), "")):
            self.dialog.restore_winsteam()
        self.assertIn("WINSTEAM_THEME=dark", self.config.read_text())

    def test_a_file_that_is_not_a_backup_is_refused_without_touching_config(self):
        stray = self.tmp / "stray.bak"
        stray.write_text("not a backup\n")
        with (
            patch.object(services.QFileDialog, "getOpenFileName",
                         return_value=(str(stray), "")),
            patch.object(services.QMessageBox, "warning") as warned,
        ):
            self.dialog.restore_winsteam()
        self.assertTrue(warned.called)
        self.assertIn("WINSTEAM_THEME=dark", self.config.read_text())

    def test_a_restore_whose_write_fails_is_reported(self):
        source = self.tmp / "in.bak"
        backup_mod.write_backup(source, "WINSTEAM_THEME=light\n", "")
        self.boxes["question"].return_value = QMessageBox.StandardButton.Yes
        with (
            patch.object(services.QFileDialog, "getOpenFileName",
                         return_value=(str(source), "")),
            patch.object(services, "restore_from_backup",
                         side_effect=OSError(28, "no space")),
            patch.object(services.QMessageBox, "warning") as warned,
        ):
            self.dialog.restore_winsteam()
        self.assertTrue(warned.called)
        self.assertIn("Restore failed", warned.call_args.args[1])


class FirstTimeSetupHandoffTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.env = self.make_env()
        self.dialog = SettingsActions()
        self.addCleanup(self.dialog.deleteLater)

    def test_running_setup_closes_the_dialog_with_the_wizard_handoff(self):
        results = []
        self.dialog.finished.connect(results.append)
        self.dialog.run_first_time_setup()
        self.assertEqual(self.dialog.post_action, "open-wizard")
        self.assertEqual(results, [QDialog.DialogCode.Accepted.value])

    def test_a_dialog_closed_any_other_way_hands_nothing_back(self):
        # The launcher reads the attribute as declared, without a default.
        self.assertIsNone(self.dialog.post_action)

    def test_a_reset_hands_back_only_the_setup_marker(self):
        # The marker is the reset's handoff: the launcher's reload finds it
        # and shows the setup gate. No second value says the same thing.
        self.env.state.mkdir(parents=True, exist_ok=True)
        self.assertFalse(services._setup_marker().exists())
        with patch.object(services.QMessageBox, "information"):
            self.dialog._perform_reset(False)
        self.assertIsNone(self.dialog.post_action)
        self.assertTrue(services._setup_marker().exists())


class RestoreHardeningTests(ServiceTestCase):
    """A restored backup is untrusted input; it must not steer WinSteam's own
    file locations or smuggle shell-executable config keys."""

    def setUp(self):
        super().setUp()
        self.env = self.make_env()
        self.config.parent.mkdir(parents=True)
        self.env.games_conf.parent.mkdir(parents=True, exist_ok=True)

    def test_sanitising_keeps_comments_and_well_formed_keys(self):
        kept = services._sanitize_settings(
            "# a note\nWINSTEAM_THEME=dark\nWINSTEAM_LIBRARIES=/a:/b\n")
        self.assertIn("# a note", kept)
        self.assertIn("WINSTEAM_THEME=dark", kept)
        self.assertIn("WINSTEAM_LIBRARIES=/a:/b", kept)

    def test_sanitising_drops_a_shell_injection_key(self):
        # winsteam-env.sh evaluates keys; a crafted key must never be written
        # back to the config the shell then sources.
        evil = 'WINSTEAM_x:-}"$(touch /tmp/pwned)"z=1'
        kept = services._sanitize_settings(f"WINSTEAM_THEME=dark\n{evil}\n")
        self.assertIn("WINSTEAM_THEME=dark", kept)
        self.assertNotIn("pwned", kept)

    def test_sanitising_drops_non_winsteam_keys(self):
        kept = services._sanitize_settings("PATH=/evil\nWINSTEAM_THEME=dark\n")
        self.assertNotIn("PATH=/evil", kept)

    def test_restore_writes_games_to_the_trusted_path_not_a_redirected_one(self):
        # A backup whose settings relocate WINSTEAM_GAMES_CONF must not make the
        # games write land on an attacker-named file.
        redirect = self.tmp / "outside" / "victim"
        parsed = backup_mod.Backup(
            settings=f"WINSTEAM_GAMES_CONF={redirect}\n",
            games="[220]\nNAME=Half-Life 2\n")
        restore_from_backup(parsed)
        self.assertFalse(redirect.exists())
        self.assertIn("NAME=Half-Life 2", self.env.games_conf.read_text())

    def test_restore_strips_an_injection_key_before_writing_config(self):
        parsed = backup_mod.Backup(
            settings='WINSTEAM_THEME=dark\nWINSTEAM_x:-}"$(id)"z=1\n', games="")
        restore_from_backup(parsed)
        written = self.config.read_text()
        self.assertIn("WINSTEAM_THEME=dark", written)
        self.assertNotIn("$(id)", written)


class SafeRemoveTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.env = self.make_env()

    def test_the_home_directory_and_its_ancestors_are_never_removed(self):
        self.assertFalse(services._safe_to_remove(Path.home()))
        self.assertFalse(services._safe_to_remove(Path(Path.home().anchor)))

    def test_well_known_user_folders_are_never_removed(self):
        for name in ("Pictures", "Documents", ".config", ".cache", ".ssh"):
            self.assertFalse(services._safe_to_remove(Path.home() / name))

    def test_a_folder_inside_winsteams_own_storage_is_removable(self):
        self.assertTrue(services._safe_to_remove(self.tmp / "cache"))
        self.assertTrue(services._safe_to_remove(self.env.prefix_root))

    def test_a_reset_refuses_a_cache_redirected_at_the_home_directory(self):
        # A poisoned WINSTEAM_CACHE must not turn a reset into deleting HOME.
        self.env.cache = Path.home()
        self.env.state.mkdir(parents=True, exist_ok=True)
        with patch.object(services.QMessageBox, "information") as info:
            self.dialog = SettingsActions()
            self.addCleanup(self.dialog.deleteLater)
            self.dialog._perform_reset(False)
        message = info.call_args.args[2]
        self.assertTrue(Path.home().exists())
        self.assertIn("refused", message)


class ShortcutRegenerationTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.env = self.make_env()
        self.env.home.mkdir(parents=True)
        self.dialog = SettingsActions()
        self.addCleanup(self.dialog.deleteLater)

    def test_a_missing_script_is_reported_and_nothing_is_run(self):
        with (
            patch.object(services.subprocess, "run") as run,
            patch.object(services.QMessageBox, "warning") as warning,
        ):
            self.dialog.regen_shortcuts()

        run.assert_not_called()
        self.assertIn("gen-game-shortcuts.sh", warning.call_args.args[2])

    def test_the_script_output_is_shown_back_to_the_user(self):
        (self.env.home / "gen-game-shortcuts.sh").write_text("#!/bin/sh\n")

        with (
            patch.object(
                services.subprocess, "run", return_value=completed(stdout="wrote 3\n")
            ) as run,
            patch.object(services.QMessageBox, "information") as info,
        ):
            self.dialog.regen_shortcuts()

        self.assertEqual(
            run.call_args.args[0],
            ["sh", str(self.env.home / "gen-game-shortcuts.sh")],
        )
        self.assertEqual(info.call_args.args[2], "wrote 3")
        # The button removes the entries of games that are gone.
        self.assertEqual(run.call_args.kwargs["env"]["PRUNE"], "1")
        self.assertEqual(run.call_args.kwargs["env"]["PATH"], os.environ["PATH"])

    def test_a_silent_script_still_reports_completion(self):
        (self.env.home / "gen-game-shortcuts.sh").write_text("#!/bin/sh\n")

        with (
            patch.object(
                services.subprocess, "run", return_value=completed(stdout="")
            ),
            patch.object(services.QMessageBox, "information") as info,
        ):
            self.dialog.regen_shortcuts()

        self.assertEqual(info.call_args.args[2], "done")

    def restore_cursor(self):
        while QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()

    def test_a_generator_that_cannot_be_run_is_reported(self):
        # An OSError raised out of this slot would end the program.
        (self.env.home / "gen-game-shortcuts.sh").write_text("#!/bin/sh\n")
        self.addCleanup(self.restore_cursor)

        with (
            patch.object(services.subprocess, "run", side_effect=OSError("no sh")),
            patch.object(services.QMessageBox, "warning") as warning,
            patch.object(services.QMessageBox, "information") as info,
        ):
            self.dialog.regen_shortcuts()

        self.assertEqual(warning.call_args.args[1], "Desktop shortcuts")
        self.assertIn("no sh", warning.call_args.args[2])
        info.assert_not_called()
        self.assertIsNone(QApplication.overrideCursor())

    def test_a_generator_that_does_not_finish_names_the_likely_cause(self):
        (self.env.home / "gen-game-shortcuts.sh").write_text("#!/bin/sh\n")
        self.addCleanup(self.restore_cursor)
        waiting = []

        def hang(argv, **_kwargs):
            waiting.append(QApplication.overrideCursor() is not None)
            raise subprocess.TimeoutExpired(argv, 600)

        with (
            patch.object(services.subprocess, "run", hang),
            patch.object(services.QMessageBox, "warning") as warning,
        ):
            self.dialog.regen_shortcuts()

        self.assertEqual(waiting, [True])
        self.assertTrue(warning.call_args.args[2].startswith(
            "gen-game-shortcuts.sh did not finish within 600 s. "))
        self.assertIn("unresponsive mount", warning.call_args.args[2])
        self.assertIsNone(QApplication.overrideCursor())

    def test_a_torrent_of_output_is_trimmed_to_the_tail(self):
        (self.env.home / "gen-game-shortcuts.sh").write_text("#!/bin/sh\n")
        noise = "".join(f"line {i}\n" for i in range(2000))

        with (
            patch.object(
                services.subprocess, "run", return_value=completed(stdout=noise)
            ),
            patch.object(services.QMessageBox, "information") as info,
        ):
            self.dialog.regen_shortcuts()

        shown = info.call_args.args[2]
        self.assertLessEqual(len(shown), 1500)
        self.assertTrue(noise.strip().endswith(shown))


class LogViewerTests(ServiceTestCase):
    def test_opening_the_logs_hands_the_viewer_the_dialog_as_its_parent(self):
        import winsteam.logs

        self.make_env()
        dialog = SettingsActions()
        self.addCleanup(dialog.deleteLater)

        with patch.object(winsteam.logs, "LogViewer") as viewer:
            dialog.open_logs()

        self.assertIs(viewer.call_args.args[0], dialog)
        viewer.return_value.exec.assert_called_once_with()


class WinelandSelectTests(ServiceTestCase):
    """Selecting a version is a whitelist question, answered locally.

    The dropdown offers only whitelisted builds, so the maintenance action no
    longer asks GitHub anything: it reads the index, names the newest
    whitelisted build, and preselects it. Releases that are unmeasured or
    measured incompatible are simply not on the whitelist.
    """

    def setUp(self):
        super().setUp()
        self.env = self.make_env()
        self.dialog = SettingsActions()
        self.addCleanup(self.dialog.deleteLater)
        self.dialog.proton_combo = QComboBox(self.dialog)
        for tag in ("v1", "v2", "v3"):
            self.dialog.proton_combo.addItem(tag, tag)
        self.dialog.proton_combo.setCurrentIndex(0)

    WHITELIST = {"v3": {"status": "supported", "epoch": 3},
                 "v2": {"status": "supported", "epoch": 2},
                 "v1": {"status": "supported", "epoch": 1}}

    def select(self, entries, installed, fetch=("off", "turned off")):
        self.env.installed_tag = lambda: installed
        with (
            patch.object(services.compat_mod, "refresh_outcome",
                         return_value=fetch) as self.asked,
            patch.object(services.compat_mod, "load_index",
                         return_value=entries),
            patch.object(services.QMessageBox, "information") as info,
            patch.object(services.QMessageBox, "warning") as warning,
        ):
            self.dialog.select_wineland()
        return info, warning

    def test_an_empty_whitelist_is_reported_and_changes_nothing(self):
        info, warning = self.select({}, "v1")

        self.assertTrue(warning.called)
        self.assertFalse(info.called)
        self.assertEqual(self.dialog.proton_combo.currentData(), "v1")

    def test_running_the_newest_whitelisted_build_is_up_to_date(self):
        info, warning = self.select(self.WHITELIST, "v3")

        self.assertFalse(warning.called)
        self.assertIn("up to date", info.call_args.args[1].lower())
        self.assertEqual(self.dialog.proton_combo.currentData(), "v1")

    def test_an_older_build_preselects_the_newest_whitelisted_one(self):
        info, _ = self.select(self.WHITELIST, "v1")

        self.assertIn("v3", info.call_args.args[2])
        self.assertEqual(self.dialog.proton_combo.currentData(), "v3")

    def test_the_answer_says_the_newest_is_selected_and_save_installs_it(self):
        # It asked to replace the Proton version after selecting it.
        info, _warning = self.select(self.WHITELIST, "v1")

        text = info.call_args.args[2]
        self.assertIn("bundled patches. v3 is now selected as the Proton "
                      "version above; Save installs it.", text)
        self.assertNotIn("Replace", text)
        self.assertNotIn("Choose it", text)

    def test_a_build_the_list_lacks_is_to_be_chosen_by_hand(self):
        self.dialog.proton_combo.clear()
        self.dialog.proton_combo.addItem("v1", "v1")

        info, _warning = self.select(self.WHITELIST, "v1")

        text = info.call_args.args[2]
        self.assertIn("bundled patches. Choose it as the Proton version "
                      "above, then press Save to install it.", text)
        self.assertNotIn("is now selected", text)
        self.assertEqual(self.dialog.proton_combo.currentData(), "v1")

    def test_no_build_installed_still_offers_the_newest_release(self):
        info, _ = self.select(self.WHITELIST, None)

        self.assertIn("nothing", info.call_args.args[2])
        self.assertEqual(self.dialog.proton_combo.currentData(), "v3")

    def test_the_whitelist_orders_by_build_epoch_not_by_tag(self):
        # Tags do not sort chronologically (".beta10" predates ".1"), so the
        # newest build is the one with the largest recorded epoch.
        info, _ = self.select({"v2": {"status": "supported", "epoch": 9},
                               "v3": {"status": "supported", "epoch": 1}},
                              "v3")

        self.assertIn("v2", info.call_args.args[2])
        self.assertEqual(self.dialog.proton_combo.currentData(), "v2")

    def test_an_incompatible_release_is_not_on_the_whitelist_at_all(self):
        # Under the whitelist model there is nothing to warn about: a build
        # measured incompatible is never offered in the first place.
        info, _ = self.select({"v3": {"status": "incompatible", "epoch": 3},
                               "v2": {"status": "supported", "epoch": 2}},
                              "v1")

        self.assertIn("v2", info.call_args.args[2])
        self.assertNotIn("v3", info.call_args.args[2])
        self.assertEqual(self.dialog.proton_combo.currentData(), "v2")

    def test_a_build_the_dropdown_does_not_list_leaves_the_choice_alone(self):
        self.select({"v9": {"status": "supported", "epoch": 9}}, "v1")

        self.assertEqual(self.dialog.proton_combo.currentData(), "v1")

    def test_the_button_asks_the_published_list_whatever_the_day_says(self):
        self.select(self.WHITELIST, "v3", fetch=("updated", "fetched"))

        self.asked.assert_called_once_with(force=True)
        self.assertIsNone(services.QApplication.overrideCursor())

    def test_a_list_that_was_read_adds_nothing_to_the_answer(self):
        for outcome in ("updated", "unchanged", "off"):
            with self.subTest(outcome=outcome):
                info, _ = self.select(self.WHITELIST, "v3",
                                      fetch=(outcome, "a sentence"))
                self.assertNotIn("not read", info.call_args.args[2])
                self.assertNotIn("a sentence", info.call_args.args[2])

    def test_a_list_that_could_not_be_read_is_said_with_the_reason(self):
        cases = {
            "v3": "up to date",       # nothing newer known here
            "v1": "newer whitelisted",  # something newer known here
        }
        for installed, heading in cases.items():
            for outcome in ("unreachable", "malformed", "foreign"):
                with self.subTest(installed=installed, outcome=outcome):
                    info, _ = self.select(
                        self.WHITELIST, installed,
                        fetch=(outcome, "curl: (6) could not resolve host"))
                    self.assertIn(heading, info.call_args.args[1].lower())
                    text = info.call_args.args[2]
                    self.assertIn("was not read just now", text)
                    self.assertIn("curl: (6) could not resolve host", text)
                    self.assertIn("the list on this machine", text)

    def test_an_empty_whitelist_also_says_the_list_was_not_read(self):
        _, warning = self.select({}, "v1", fetch=("unreachable", "no route"))

        self.assertIn("no route", warning.call_args.args[2])

    def test_the_wait_cursor_is_put_back_when_the_fetch_raises(self):
        with patch.object(services.compat_mod, "refresh_outcome",
                          side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.dialog.select_wineland()

        self.assertIsNone(services.QApplication.overrideCursor())


class SelfUpdateTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.env = self.make_env()
        self.env.home.mkdir(parents=True)
        self.dialog = SettingsActions()
        self.addCleanup(self.dialog.deleteLater)
        self.script = self.env.home / "winsteam-selfupdate.sh"

    def run_check(self, results, answer=None):
        calls = []

        def fake_run(argv, **kwargs):
            calls.append(argv)
            return results.pop(0)

        with (
            patch.object(services.subprocess, "run", fake_run),
            patch.object(services.QMessageBox, "question", return_value=answer),
            patch.object(services.QMessageBox, "information") as info,
            patch.object(services.QMessageBox, "warning") as warning,
        ):
            self.dialog.check_winsteam()
        return calls, info, warning

    def test_a_missing_updater_is_reported_and_nothing_is_run(self):
        with (
            patch.object(services.subprocess, "run") as run,
            patch.object(services.QMessageBox, "warning") as warning,
        ):
            self.dialog.check_winsteam()

        run.assert_not_called()
        self.assertIn("not installed", warning.call_args.args[2])

    def test_being_up_to_date_is_reported_without_offering_an_install(self):
        self.script.write_text("#!/bin/sh\n")

        calls, info, warning = self.run_check([completed(stdout="current\n")])

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][-1], "check")
        self.assertEqual(info.call_args.args[2], "current")
        self.assertFalse(warning.called)

    def test_a_check_that_fails_is_reported_as_a_failure(self):
        self.script.write_text("#!/bin/sh\n")

        calls, info, warning = self.run_check(
            [completed(stderr="no network\n", returncode=1)]
        )

        self.assertEqual(len(calls), 1)
        self.assertFalse(info.called)
        self.assertIn("no network", warning.call_args.args[2])

    def test_an_offered_update_is_only_installed_once_accepted(self):
        self.script.write_text("#!/bin/sh\n")

        calls, info, _ = self.run_check(
            [
                completed(stdout="2 commits\n", returncode=10),
                completed(stdout="installed\n"),
            ],
            answer=QMessageBox.StandardButton.Yes,
        )

        self.assertEqual([c[-1] for c in calls], ["check", "install"])
        self.assertEqual(info.call_args.args[2], "installed")

    def test_declining_an_offered_update_installs_nothing(self):
        self.script.write_text("#!/bin/sh\n")

        calls, info, warning = self.run_check(
            [completed(stdout="2 commits\n", returncode=10)],
            answer=QMessageBox.StandardButton.No,
        )

        self.assertEqual([c[-1] for c in calls], ["check"])
        self.assertFalse(info.called)
        self.assertFalse(warning.called)

    def test_a_silent_install_still_reports_back(self):
        self.script.write_text("#!/bin/sh\n")

        _calls, info, _ = self.run_check(
            [
                completed(stdout="2 commits\n", returncode=10),
                completed(stdout="", stderr=""),
            ],
            answer=QMessageBox.StandardButton.Yes,
        )

        self.assertEqual(info.call_args.args[2], "done")

    # What each of the updater's answers is called.
    def run_answer(self, results, answer=QMessageBox.StandardButton.Yes):
        self.script.write_text("#!/bin/sh\n")
        calls = []

        def fake_run(argv, **kwargs):
            calls.append(argv)
            return results.pop(0)

        with (
            patch.object(services.subprocess, "run", fake_run),
            patch.object(services.QMessageBox, "question",
                         return_value=answer) as question,
            patch.object(services.QMessageBox, "information") as info,
            patch.object(services.QMessageBox, "warning") as warning,
        ):
            self.dialog.check_winsteam()
        return calls, question, info, warning

    def test_a_release_this_copy_cannot_install_is_not_offered(self):
        # A package or a checkout: install would only refuse it.
        text = "Installed: 1.0.0\nAvailable: v1.2.0\n\nThis copy is a git checkout"
        calls, question, info, warning = self.run_answer(
            [completed(stdout=text + "\n", returncode=11)])

        self.assertEqual([c[-1] for c in calls], ["check"])
        self.assertFalse(question.called)
        self.assertEqual(info.call_args.args[1], "WinSteam update available")
        self.assertEqual(info.call_args.args[2], text)
        self.assertFalse(warning.called)

    def test_an_unread_feed_is_not_called_up_to_date(self):
        text = "WinSteam 1.0.0 is installed.\nCould not reach the release feed at x"
        calls, question, info, warning = self.run_answer(
            [completed(stdout=text + "\n", returncode=12)])

        self.assertEqual([c[-1] for c in calls], ["check"])
        self.assertFalse(question.called)
        self.assertFalse(info.called)
        self.assertEqual(warning.call_args.args[1], "Could not check")
        self.assertIn("Could not reach the release feed", warning.call_args.args[2])

    def test_only_an_installable_release_is_offered(self):
        _calls, question, _info, _warning = self.run_answer(
            [completed(stdout="Available: v1.2.0\n", returncode=10),
             completed(stdout="updated to v1.2.0\n")])

        question.assert_called_once()
        self.assertIn("Available: v1.2.0", question.call_args.args[2])
        self.assertNotIn("has updates!", question.call_args.args[2])

    def test_a_failed_install_is_a_warning_with_what_it_said(self):
        _calls, _question, info, warning = self.run_answer(
            [completed(stdout="Available: v1.2.0\n", returncode=10),
             completed(stderr="ERROR: download failed; nothing was changed\n",
                       returncode=1)])

        self.assertFalse(info.called)
        self.assertEqual(warning.call_args.args[1], "Update failed")
        self.assertIn("download failed", warning.call_args.args[2])

    def test_a_check_that_does_not_finish_is_said_and_does_not_escape(self):
        self.script.write_text("#!/bin/sh\n")

        def too_slow(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))

        with (
            patch.object(services.subprocess, "run", too_slow),
            patch.object(services.QMessageBox, "question") as question,
            patch.object(services.QMessageBox, "warning") as warning,
        ):
            self.dialog.check_winsteam()

        self.assertFalse(question.called)
        self.assertEqual(warning.call_args.args[1], "Could not check")
        self.assertIn("did not finish", warning.call_args.args[2])
        self.assertIsNone(QApplication.overrideCursor())

    def test_the_wait_cursor_is_up_while_the_updater_runs(self):
        self.script.write_text("#!/bin/sh\n")
        seen = []

        def fake_run(argv, **kwargs):
            cursor = QApplication.overrideCursor()
            seen.append(cursor.shape() if cursor is not None else None)
            return completed(stdout="Available: v1.2.0\n", returncode=10) \
                if argv[-1] == "check" else completed(stdout="updated\n")

        with (
            patch.object(services.subprocess, "run", fake_run),
            patch.object(services.QMessageBox, "question",
                         return_value=QMessageBox.StandardButton.Yes),
            patch.object(services.QMessageBox, "information"),
        ):
            self.dialog.check_winsteam()

        self.assertEqual(seen, [Qt.CursorShape.WaitCursor] * 2)
        self.assertIsNone(QApplication.overrideCursor())


class ProtonInstalledTextTests(unittest.TestCase):
    """What a finished build install says. It said "The previous build
    was kept for rollback", and there is no rollback."""

    def test_the_replaced_build_is_named_with_where_it_stays(self):
        self.assertIn("v1, stays in its own folder",
                      services.proton_installed_text("v2", "v1", None))
        text = services.proton_installed_text("v2", "v1", "/x/compat")

        self.assertTrue(text.startswith("v2 is now in use."))
        self.assertIn("v1, stays in /x/compat", text)
        self.assertIn("no longer used", text)
        self.assertIn("not a way back", text)
        self.assertNotIn("rollback", text)

    def test_nothing_is_said_of_a_build_that_was_not_there(self):
        self.assertEqual(services.proton_installed_text("v2", "", "/x"),
                         "v2 is now in use.")
        self.assertEqual(services.proton_installed_text("v2", "v2", "/x"),
                         "v2 is now in use.")


class StubRunner:
    """Stands in for winsteam.logs.Runner: records the start and keeps
    on_finished for the test to call."""

    instances: list = []

    def __init__(self, parent, on_output=None, on_finished=None,
                 log_path=None):
        self.parent = parent
        self.on_finished = on_finished
        self.started = None
        self.proc = None
        StubRunner.instances.append(self)

    def start(self, program, args, label="", env_extra=None):
        self.started = (program, list(args), label)
        self.proc = object()
        return True

    def finish(self, ok, code, ran_for, text):
        self.proc = None
        self.on_finished(ok, code, ran_for, text)


class ProtonInstallTests(ServiceTestCase):
    """The install runs through Runner, not on the window's thread; how it
    ended reaches the dialog through proton_install_ended."""

    KEPT = "v2 was not installed, so v1 stays the Proton build in use."

    def setUp(self):
        super().setUp()
        self.env = self.make_env(reload=Mock())
        self.dialog = SettingsActions()
        self.addCleanup(self.dialog.deleteLater)
        self.dialog.proton_combo = QComboBox(self.dialog)
        for tag in ("v1", "v2"):
            self.dialog.proton_combo.addItem(tag, tag)
        self.dialog._proton_start = "v1"
        self.ended = []
        self.dialog.proton_install_ended = self.ended.append
        del StubRunner.instances[:]
        patcher = patch.object(services, "Runner", StubRunner, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(services.subprocess, "run")
        self.run = patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.restore_cursor)

    def restore_cursor(self):
        while QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()

    def choose(self, answer=QMessageBox.StandardButton.Yes, index=1):
        self.dialog.proton_combo.setCurrentIndex(index)
        self.boxes["question"].return_value = answer
        return self.dialog.apply_proton_choice()

    def runner(self):
        runner, = StubRunner.instances
        return runner

    def test_accepting_starts_the_updater_and_returns_before_it_ends(self):
        self.assertIsNone(self.choose())

        self.run.assert_not_called()
        runner = self.runner()
        self.assertIs(self.dialog._proton_runner, runner)
        self.assertEqual(runner.started, (
            "sh", [str(self.env.home / "winsteam-update.sh"), "update", "v2"],
            "winsteam-update.sh"))
        self.assertEqual(self.ended, [])

    def test_a_finished_install_says_so_and_keeps_nothing_back(self):
        self.choose()

        # A quick run is not ok to Runner, which is made for the client:
        # the exit code is what says the install worked.
        self.runner().finish(False, 0, 3.0, "")

        info = self.boxes["information"]
        self.assertEqual(info.call_args.args[1], "Proton build installed")
        self.assertEqual(
            info.call_args.args[2],
            services.proton_installed_text("v2", "v1", self.env.compat_dir))
        self.env.reload.assert_called_once_with()
        self.boxes["warning"].assert_not_called()
        self.assertEqual(self.ended, [""])

    def test_a_failed_install_reports_the_error_and_what_stays(self):
        self.choose()

        self.runner().finish(False, 1, 30.0, "fetching\ndownload failed\n")

        warning = self.boxes["warning"]
        self.assertEqual(warning.call_args.args[1], "Install failed")
        self.assertTrue(warning.call_args.args[2].endswith("download failed"))
        self.boxes["information"].assert_not_called()
        self.env.reload.assert_not_called()
        self.assertEqual(self.ended, [self.KEPT])

    def test_an_updater_that_cannot_be_started_reports_it_and_what_stays(self):
        self.choose()

        self.runner().finish(False, -1, 0.0, "")

        self.assertEqual(self.boxes["warning"].call_args.args[2],
                         "unknown error")
        self.assertEqual(self.ended, [self.KEPT])

    def test_with_no_build_in_use_only_the_new_one_is_named(self):
        self.dialog._proton_start = ""
        self.choose()

        self.runner().finish(False, 1, 30.0, "")

        self.assertEqual(self.ended, ["v2 was not installed."])

    def test_declining_the_download_starts_nothing_and_says_what_stays(self):
        self.assertEqual(self.choose(QMessageBox.StandardButton.No), self.KEPT)

        self.assertEqual(StubRunner.instances, [])
        self.run.assert_not_called()

    def test_keeping_the_build_in_use_or_choosing_none_starts_nothing(self):
        self.assertEqual(self.choose(index=0), "")
        self.dialog.proton_combo.clear()
        self.assertEqual(self.dialog.apply_proton_choice(), "")

        self.assertEqual(StubRunner.instances, [])
        self.boxes["question"].assert_not_called()

    def test_the_window_is_not_held_under_a_wait_cursor(self):
        self.choose()

        self.assertIsNone(QApplication.overrideCursor())

    def test_the_real_runner_reports_the_install_s_end(self):
        """The stand-in above keeps Runner's on_finished shape; this runs
        the real one against a script that fails as an updater would."""
        self.env.home.mkdir(parents=True)
        (self.env.home / "winsteam-update.sh").write_text(
            'echo "no such release: $2"\nexit 3\n')
        with patch.object(services, "Runner", winsteam.logs.Runner):
            self.assertIsNone(self.choose())
        runner = self.dialog._proton_runner

        deadline = time.monotonic() + 10
        while not self.ended:
            self.assertLess(time.monotonic(), deadline)
            QApplication.processEvents()
            time.sleep(0.02)

        self.assertIsNone(runner.proc)
        self.assertEqual(self.ended, [self.KEPT])
        self.assertIn("no such release: v2",
                      self.boxes["warning"].call_args.args[2])


class LocalTagsTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.env = self.make_env()
        self.dialog = SettingsActions()
        self.addCleanup(self.dialog.deleteLater)

    def make_tool(self, name, version_text=None):
        directory = self.env.compat_dir / name
        directory.mkdir(parents=True)
        if version_text is not None:
            (directory / "version").write_text(version_text)
        return directory

    def test_a_missing_compatibility_directory_yields_no_tags(self):
        self.assertEqual(self.dialog.local_tags(), set())

    def test_no_compatibility_directory_at_all_yields_no_tags(self):
        self.env.compat_dir = None

        self.assertEqual(self.dialog.local_tags(), set())

    def test_every_unpacked_build_is_reported_by_its_tag(self):
        self.make_tool("proton-a", "1700000000 proton-cachyos-10.0\n")
        self.make_tool("proton-b", "1700000001 proton-cachyos-9.0\n")

        self.assertEqual(
            self.dialog.local_tags(),
            {"proton-cachyos-10.0", "proton-cachyos-9.0"},
        )

    def test_a_directory_with_no_version_file_is_skipped(self):
        self.make_tool("proton-a", "1700000000 proton-cachyos-10.0\n")
        self.make_tool("half-extracted")

        self.assertEqual(self.dialog.local_tags(), {"proton-cachyos-10.0"})

    def test_a_version_file_with_no_tag_in_it_is_skipped(self):
        self.make_tool("proton-a", "1700000000\n")

        self.assertEqual(self.dialog.local_tags(), set())

    def test_an_empty_version_file_is_skipped(self):
        self.make_tool("proton-a", "")

        self.assertEqual(self.dialog.local_tags(), set())

    def test_a_version_file_that_is_not_text_does_not_break_the_scan(self):
        directory = self.make_tool("proton-a")
        (directory / "version").write_bytes(b"\xff\xfe1700 proton-cachyos-10.0\n")

        self.assertEqual(self.dialog.local_tags(), {"proton-cachyos-10.0"})

    def test_a_loose_file_beside_the_builds_is_ignored(self):
        self.env.compat_dir.mkdir(parents=True)
        (self.env.compat_dir / "notes.txt").write_text("1700 tag\n")

        self.assertEqual(self.dialog.local_tags(), set())

    def test_two_builds_carrying_the_same_tag_are_reported_once(self):
        self.make_tool("proton-a", "1700000000 proton-cachyos-10.0\n")
        self.make_tool("proton-b", "1700000009 proton-cachyos-10.0\n")

        self.assertEqual(self.dialog.local_tags(), {"proton-cachyos-10.0"})


# ---------------------------------------------------------------------------
# the review shown before risky settings are written
# ---------------------------------------------------------------------------
class ReviewCriticalChangesTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.disk1 = self.tmp / "disk1"
        self.disk2 = self.tmp / "disk2"
        self.steam_root = self.make_library(self.disk1 / "Steam")
        self.prefix = self.make_prefix()
        self.env = real_env(self, self.steam_root, self.prefix, tag="v2")
        self.dialog = SettingsActions()
        self.addCleanup(self.dialog.deleteLater)
        self.dialog.proton_combo = QComboBox(self.dialog)
        for tag in ("v3", "v2", "v1"):
            self.dialog.proton_combo.addItem(tag, tag)
        self.dialog.proton_combo.setCurrentIndex(1)

    def review(self, updates, accepted=True, releases="v3\nv2\nv1\n"):
        """Run the review, recording what the dialog was handed."""
        recorded = {}

        class FakeReview:
            def __init__(_self, parent, changes, notes, after, flatpak):
                recorded["changes"] = changes
                recorded["notes"] = notes
                recorded["after"] = after
                recorded["flatpak"] = flatpak

            def exec(_self):
                return (
                    QDialog.DialogCode.Accepted
                    if accepted
                    else QDialog.DialogCode.Rejected
                )

        with (
            patch.object(winsteam.review, "ChangeReview", FakeReview),
            patch.object(services, "wineland_releases",
                         return_value=releases.split()),
            patch.object(services.QMessageBox, "warning") as warning,
        ):
            result = self.dialog.review_critical_changes(updates)
        recorded["warning"] = warning
        return result, recorded

    def unchanged(self):
        return {
            "WINSTEAM_PREFIX_ROOT": str(self.prefix),
            "WINSTEAM_LIBRARIES": "",
        }

    def test_saving_nothing_risky_needs_no_review(self):
        result, recorded = self.review(self.unchanged())

        self.assertTrue(result)
        self.assertNotIn("changes", recorded)

    def test_settings_unrelated_to_the_review_need_no_review(self):
        updates = self.unchanged()
        updates["WINSTEAM_WAYLAND"] = "1"

        result, recorded = self.review(updates)

        self.assertTrue(result)
        self.assertNotIn("changes", recorded)

    def test_a_new_prefix_is_reviewed_with_the_old_and_new_locations(self):
        wanted = self.make_prefix("prefix-9999999")
        updates = self.unchanged()
        updates["WINSTEAM_PREFIX_ROOT"] = str(wanted)

        result, recorded = self.review(updates)

        self.assertTrue(result)
        self.assertIn(
            ("Wine prefix", str(self.prefix), str(wanted)), recorded["changes"]
        )
        self.assertTrue(
            any("does not move anything" in m.replace("\n", " ").lower()
                or "stay there" in m
                for _lvl, m in recorded["notes"])
        )

    def test_the_review_describes_the_settings_as_they_would_be(self):
        wanted = self.make_prefix("prefix-9999999")
        library = self.make_library(self.disk2 / "Games")
        updates = {
            "WINSTEAM_PREFIX_ROOT": str(wanted),
            "WINSTEAM_LIBRARIES": str(library),
        }

        _result, recorded = self.review(updates)

        after = recorded["after"]
        self.assertEqual(after.prefix_root, wanted)
        self.assertEqual(
            after.library_roots, [Path(self.steam_root), Path(library)]
        )
        # ...and the real environment is untouched until the save goes through.
        self.assertEqual(self.env.prefix_root, self.prefix)

    def test_the_review_is_handed_a_resolved_environment(self):
        library = self.make_library(self.disk2 / "Games")

        _result, recorded = self.review(
            {"WINSTEAM_PREFIX_ROOT": str(self.prefix),
             "WINSTEAM_LIBRARIES": str(library)})

        after = recorded["after"]
        self.assertIsInstance(after, winsteam.env.Env)
        self.assertEqual(after.prefix, self.prefix / "pfx")
        self.assertIsNot(after, self.env)

    def test_the_linux_only_tools_library_is_not_vetted_as_a_library(self):
        # Env.library_roots leaves it out, as the wizard's check does; the
        # review is handed the same list.
        library = self.make_library(self.disk2 / "Games")
        tools = self.make_library(self.disk2 / "SteamLinuxTools")
        (tools / ".winsteam-linux-tools").write_text("")

        _result, recorded = self.review(
            {"WINSTEAM_PREFIX_ROOT": str(self.prefix),
             "WINSTEAM_LIBRARIES": f"{library}:{tools}"})

        self.assertEqual(recorded["after"].library_roots,
                         [self.steam_root, library])

    def test_an_empty_prefix_setting_keeps_the_saved_prefix(self):
        library = self.make_library(self.disk2 / "Games")

        _result, recorded = self.review(
            {"WINSTEAM_PREFIX_ROOT": "", "WINSTEAM_LIBRARIES": str(library)})

        self.assertEqual(recorded["after"].prefix_root, self.prefix)

    def test_a_proton_change_is_reviewed_against_the_release_order(self):
        self.dialog.proton_combo.setCurrentIndex(2)

        _result, recorded = self.review(self.unchanged())

        self.assertIn(("Proton build", "v2", "v1"), recorded["changes"])
        self.assertIn(
            "danger", [level for level, _m in recorded["notes"]]
        )

    def test_moving_to_a_newer_proton_build_is_not_flagged_as_dangerous(self):
        self.dialog.proton_combo.setCurrentIndex(0)

        _result, recorded = self.review(self.unchanged())

        self.assertIn(("Proton build", "v2", "v3"), recorded["changes"])
        self.assertNotIn("danger", [level for level, _m in recorded["notes"]])

    def test_an_added_library_is_reviewed_and_vetted(self):
        library = self.make_library(self.disk2 / "Games", games=("A", "B"))
        updates = self.unchanged()
        updates["WINSTEAM_LIBRARIES"] = str(library)

        _result, recorded = self.review(updates)

        self.assertEqual(
            recorded["changes"],
            [("Steam libraries", "(none)", str(library))],
        )
        self.assertIn(("ok", "A Steam library with 2 game folder(s)."),
                      recorded["notes"])

    def test_a_removed_library_is_reviewed_with_a_warning_about_the_drive(self):
        library = self.make_library(self.disk2 / "Games")
        self.env.extra_libraries = [library]

        _result, recorded = self.review(self.unchanged())

        self.assertEqual(
            recorded["changes"],
            [("Steam libraries", str(library), "(none)")],
        )
        self.assertTrue(
            any("unmounts" in m for _lvl, m in recorded["notes"])
        )

    def test_reordering_the_libraries_is_not_a_change_worth_reviewing(self):
        first = self.make_library(self.disk2 / "A")
        second = self.make_library(self.disk2 / "B")
        self.env.extra_libraries = [first, second]
        updates = self.unchanged()
        updates["WINSTEAM_LIBRARIES"] = f"{second}:{first}"

        result, recorded = self.review(updates)

        self.assertTrue(result)
        self.assertNotIn("changes", recorded)

    def test_a_library_that_cannot_work_blocks_the_save_outright(self):
        updates = self.unchanged()
        updates["WINSTEAM_LIBRARIES"] = str(self.disk2 / "gone")

        result, recorded = self.review(updates)

        self.assertFalse(result)
        self.assertNotIn("changes", recorded)
        self.assertIn("does not exist", recorded["warning"].call_args.args[2])

    def test_declining_the_review_abandons_the_save(self):
        library = self.make_library(self.disk2 / "Games")
        updates = self.unchanged()
        updates["WINSTEAM_LIBRARIES"] = str(library)

        result, _recorded = self.review(updates, accepted=False)

        self.assertFalse(result)

    def test_the_review_is_told_whether_a_sandbox_is_in_use(self):
        library = self.make_library(self.disk2 / "Games")
        updates = self.unchanged()
        updates["WINSTEAM_LIBRARIES"] = str(library)
        self.env.flatpak = True

        _result, recorded = self.review(updates)

        self.assertIs(recorded["flatpak"], True)

    def test_several_risky_changes_at_once_are_all_reviewed(self):
        wanted = self.make_prefix("prefix-9999999")
        library = self.make_library(self.disk2 / "Games")
        self.dialog.proton_combo.setCurrentIndex(0)

        _result, recorded = self.review(
            {
                "WINSTEAM_PREFIX_ROOT": str(wanted),
                "WINSTEAM_LIBRARIES": str(library),
            }
        )

        self.assertEqual(
            [what for what, _old, _new in recorded["changes"]],
            ["Wine prefix", "Proton build", "Steam libraries"],
        )


class GlobalEnvChoicesTests(unittest.TestCase):
    def test_every_choice_is_a_settable_pair_with_an_explanation(self):
        self.assertTrue(services.GLOBAL_ENV_CHOICES)
        for pair, description in services.GLOBAL_ENV_CHOICES:
            self.assertIn("=", pair)
            self.assertTrue(description.strip())

    def test_no_variable_is_offered_twice(self):
        keys = [pair.split("=", 1)[0] for pair, _d in services.GLOBAL_ENV_CHOICES]

        self.assertEqual(len(keys), len(set(keys)))


class ConfigRoundTripTests(ServiceTestCase):
    def test_a_duplicated_key_is_left_with_one_value(self):
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text("K=a\nOTHER=keep\nK=b\n")
        write_config({"K": "new"})
        # read_config takes the last assignment, so a leftover duplicate would
        # win over what was just written.
        self.assertEqual(read_config()["K"], "new")
        self.assertEqual(read_config()["OTHER"], "keep")
        self.assertEqual(self.config.read_text().count("K="), 1)

    def test_saving_twice_is_stable(self):
        write_config({"A": "1"})
        write_config({"A": "1"})
        self.assertEqual(self.config.read_text().count("A=1"), 1)

    def test_comments_and_unrelated_keys_survive(self):
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text("# a note\nKEEP=yes\n")
        write_config({"NEW": "1"})
        text = self.config.read_text()
        self.assertIn("# a note", text)
        self.assertIn("KEEP=yes", text)
        self.assertIn("NEW=1", text)

    def test_a_config_that_is_not_utf8_still_reads(self):
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_bytes(b"\xff\xfeA=1\nB=2\n")
        self.assertEqual(read_config().get("B"), "2")

    def test_a_config_that_is_not_utf8_survives_a_write(self):
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_bytes(b"# \xff\xfe note\nKEEP=yes\n")
        write_config({"NEW": "1"})
        raw = self.config.read_bytes()
        self.assertIn(b"\xff\xfe", raw)
        self.assertIn(b"KEEP=yes", raw)

    def test_a_value_with_a_line_break_is_refused(self):
        with self.assertRaises(ValueError):
            write_config({"K": "a\nb"})

    def test_nothing_is_written_when_a_value_is_refused(self):
        write_config({"GOOD": "1"})
        before = self.config.read_text()
        with self.assertRaises(ValueError):
            write_config({"K": "a\nb"})
        self.assertEqual(self.config.read_text(), before)

    def test_an_unreadable_config_is_not_replaced(self):
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text("KEEP=yes\n")
        with patch.object(
            services.Path, "read_text", side_effect=OSError(5, "io error")
        ):
            with self.assertRaises(OSError):
                write_config({"NEW": "1"})
        self.assertEqual(self.config.read_text(), "KEEP=yes\n")

    def test_no_stray_temporary_file_is_left_behind(self):
        write_config({"A": "1"})
        self.assertEqual(
            sorted(p.name for p in self.config.parent.iterdir()),
            [self.config.name],
        )


class ReleaseListingTests(ServiceTestCase):
    """The whitelist is read in this process from the index files on disk,
    as winsteam-update.sh list --plain reads them; nothing is run."""

    def setUp(self):
        super().setUp()
        import winsteam.compat as compat_mod
        self.home = self.tmp / "tree"
        (self.home / "patches").mkdir(parents=True)
        self.enterContext(patch.object(compat_mod, "env", SimpleNamespace(
            home=self.home, cache=self.tmp / "cache", compat_index_url="off")))
        self.enterContext(patch.object(
            services.subprocess, "run",
            side_effect=AssertionError("a process was started")))

    def write_index(self, builds):
        import json
        (self.home / "patches" / "compat-index.json").write_text(json.dumps({
            "schema": 1, "patchset": "0" * 16, "builds": {
                tag: {"status": status, "epoch": epoch, "reason": "",
                      "fingerprint": "0" * 64, "cef_gpu": False}
                for tag, (status, epoch) in builds.items()}}))

    def test_the_whitelisted_builds_are_listed_newest_first(self):
        self.write_index({"b-old": ("supported", 1),
                          "b-new": ("supported", 3),
                          "b-unfit": ("incompatible", 2)})

        self.assertEqual(services.wineland_releases(), ["b-new", "b-old"])

    def test_no_readable_index_offers_no_builds(self):
        self.assertEqual(services.wineland_releases(), [])

    def test_an_index_that_is_not_json_offers_no_builds(self):
        (self.home / "patches" / "compat-index.json").write_text("<html>")

        self.assertEqual(services.wineland_releases(), [])


class PrefixNormalisationTests(ServiceTestCase):
    def test_an_empty_path_is_refused_rather_than_taken_as_the_cwd(self):
        root, warning = services.normalize_prefix_root("")
        self.assertIsNone(root)
        self.assertIn("no path", warning)

    def test_whitespace_only_is_refused(self):
        self.assertIsNone(services.normalize_prefix_root("   ")[0])

    def test_both_problems_are_reported_together(self):
        root = self.tmp / "noDigitsHere"
        (root / "pfx" / "drive_c").mkdir(parents=True)
        found, warning = services.normalize_prefix_root(str(root))
        self.assertEqual(found, root)
        self.assertIn("no digits", warning)
        self.assertIn("no Windows Steam", warning)

    def test_a_complete_prefix_warns_about_nothing(self):
        root = self.make_prefix()
        found, warning = services.normalize_prefix_root(str(root))
        self.assertEqual(found, root)
        self.assertIsNone(warning)


class ResetLeavesNothingOfItsOwnTests(ServiceTestCase):
    """What "settings and data" covers beside the files it named."""

    def setUp(self):
        super().setUp()
        self.env = self.make_env()
        self.dialog = SettingsActions()
        self.addCleanup(self.dialog.deleteLater)
        self.env.state.mkdir(parents=True)
        conf = self.env.games_conf
        conf.parent.mkdir(parents=True, exist_ok=True)
        conf.write_text("[220]\nNAME=Half-Life 2\n")
        for name in ("games.conf.bak", "games.conf.bak-20260821-172504"):
            (conf.parent / name).write_text("[220]\n")
        (conf.parent / "games.conf.bak.mine").write_text("mine")
        (conf.parent / "other.conf.bak").write_text("mine")
        self.saved = self.config.parent / "renderers" / "220"
        self.saved.mkdir(parents=True)
        (self.saved / "dxvk.conf").write_text("dxgi.maxFrameRate = 60\n")
        self.prefix = self.make_prefix()
        self.active = self.prefix / "renderers" / "220"
        self.active.mkdir(parents=True)
        (self.active / "dxvk.conf").write_text("dxgi.maxFrameRate = 60\n")
        self.state_backup = self.env.state / "desktop-backup-20260808-232307"
        self.state_backup.mkdir()
        (self.env.state / "launch-options.json").write_text("{}")

    def reset(self, everything=False):
        with patch.object(services.QMessageBox, "information"):
            self.dialog._perform_reset(everything)

    def test_the_copies_of_the_per_game_configuration_go(self):
        self.reset()
        folder = self.env.games_conf.parent
        self.assertFalse((folder / "games.conf.bak").exists())
        self.assertFalse((folder / "games.conf.bak-20260821-172504").exists())

    def test_files_that_only_look_alike_stay(self):
        self.reset()
        folder = self.env.games_conf.parent
        self.assertEqual((folder / "games.conf.bak.mine").read_text(), "mine")
        self.assertEqual((folder / "other.conf.bak").read_text(), "mine")

    def test_renderer_settings_go_from_the_config_and_the_kept_prefix(self):
        self.reset()
        self.assertFalse((self.config.parent / "renderers").exists())
        self.assertFalse((self.prefix / "renderers").exists())
        self.assertTrue((self.prefix / "pfx").is_dir())

    def test_what_a_reset_keeps_is_kept(self):
        self.reset()
        self.assertTrue(self.state_backup.is_dir())
        self.assertTrue((self.env.state / "launch-options.json").is_file())


class PrefixLibraryGamesTests(ServiceTestCase):
    """The games "Reset everything" deletes with the prefix."""

    def setUp(self):
        super().setUp()
        self.env = self.make_env()
        self.steamapps = Path(self.env.steam_dir) / "steamapps"
        self.steamapps.mkdir(parents=True)

    def manifest(self, appid, name=None, size=None):
        lines = ['"AppState"', "{", f'\t"appid"\t\t"{appid}"']
        if name is not None:
            lines.append(f'\t"name"\t\t"{name}"')
        if size is not None:
            lines.append(f'\t"SizeOnDisk"\t\t"{size}"')
        lines.append("}")
        (self.steamapps / f"appmanifest_{appid}.acf").write_text("\n".join(lines))

    def test_each_manifest_in_the_prefix_library_is_a_game_with_its_size(self):
        self.manifest(391540, "Undertale", 156_000_000)
        self.manifest(105600, "Terraria", 563_400_000)
        self.assertEqual(services.prefix_library_games(),
                         [("Terraria", 563_400_000), ("Undertale", 156_000_000)])

    def test_a_manifest_without_a_name_is_named_by_its_app_id(self):
        self.manifest(4000)
        self.assertEqual(services.prefix_library_games(), [("app 4000", 0)])

    def test_no_library_is_no_games(self):
        shutil.rmtree(self.steamapps)
        self.assertEqual(services.prefix_library_games(), [])

    def test_the_games_are_named_and_counted_in_one_line(self):
        self.assertEqual(services.games_text([("Undertale", 156_000_000)]),
                         "Undertale (156 MB)")
        self.assertEqual(
            services.games_text([("Terraria", 563_400_000),
                                 ("Undertale", 156_000_000)]),
            "Terraria (563 MB) and Undertale (156 MB)")
        many = [(f"Game {i}", 2_500_000_000) for i in range(7)]
        self.assertEqual(
            services.games_text(many),
            "Game 0 (2.5 GB), Game 1 (2.5 GB), Game 2 (2.5 GB), "
            "Game 3 (2.5 GB), Game 4 (2.5 GB) and 2 more")


class ResetTextTests(ResetConfirmationTests):
    """What the reset's questions say about the games."""

    def manifest(self, appid, name, size):
        steamapps = (self.prefix / "pfx" / "drive_c" / "Program Files (x86)"
                     / "Steam" / "steamapps")
        steamapps.mkdir(parents=True, exist_ok=True)
        (steamapps / f"appmanifest_{appid}.acf").write_text(
            f'"AppState"\n{{\n\t"name"\t\t"{name}"\n'
            f'\t"SizeOnDisk"\t\t"{size}"\n}}\n')

    def texts(self, label):
        infos, questions = [], []
        real = services.QMessageBox.setInformativeText

        def informative(box, text):
            infos.append(text)
            real(box, text)

        def question(*args, **_kwargs):
            questions.append(args[2])
            return QMessageBox.StandardButton.Cancel

        with (
            patch.object(services.QMessageBox, "setInformativeText", informative),
            patch.object(services.QMessageBox, "exec", lambda box: 0),
            patch.object(services.QMessageBox, "clickedButton",
                         lambda box: [b for b in box.buttons()
                                      if label in b.text()][0]),
            patch.object(services.QMessageBox, "question", question),
        ):
            self.dialog.reset_winsteam()
        return infos, questions

    def test_with_games_in_the_prefix_the_first_question_counts_them(self):
        self.manifest(391540, "Undertale", 156_000_000)
        infos, _ = self.texts("Cancel")
        self.assertEqual(len(infos), 1)
        self.assertNotIn("Either choice keeps your installed games", infos[0])
        self.assertIn("\"Settings & data\" keeps your wine prefix and every "
                      "installed game", infos[0])
        self.assertIn("with the 1 game(s) installed inside it", infos[0])

    def test_without_games_in_the_prefix_either_choice_keeps_them(self):
        infos, _ = self.texts("Cancel")
        self.assertEqual(infos, ["Either choice keeps your installed games "
                                 "and, unless you pick the second, your wine "
                                 "prefix."])

    def test_everything_names_the_games_it_deletes(self):
        self.manifest(391540, "Undertale", 156_000_000)
        self.manifest(105600, "Terraria", 563_400_000)
        _, questions = self.texts("everything")
        self.assertIn("including 2 game(s) installed there, which will need "
                      "downloading again: Terraria (563 MB) and Undertale "
                      "(156 MB).", questions[0])
        self.assertIn(services.RESET_KEEPS, questions[0])
        self.assertIn("Regenerate desktop shortcuts", questions[0])

    def test_everything_without_games_in_the_prefix_names_none(self):
        _, questions = self.texts("everything")
        self.assertIn("anything on its C: drive. Games on a mounted drive",
                      questions[0])
        self.assertNotIn("Regenerate desktop shortcuts", questions[0])

    def test_settings_and_data_says_what_it_keeps(self):
        _, questions = self.texts("settings")
        self.assertIn(services.RESET_KEEPS, questions[0])


class ResetKeptClientTests(ServiceTestCase):
    """The gate's second text is for a marker over a working client."""

    def setUp(self):
        super().setUp()
        self.env = self.make_env()
        self.env.state.mkdir(parents=True)

    def test_a_marker_over_a_client_is_a_reset_that_kept_it(self):
        self.make_prefix()
        mark_needs_setup()
        self.assertTrue(services.reset_kept_client())

    def test_a_marker_without_a_client_is_not(self):
        mark_needs_setup()
        self.assertFalse(services.reset_kept_client())

    def test_a_client_without_a_marker_is_not(self):
        self.make_prefix()
        self.assertFalse(services.reset_kept_client())


class RestoredPrefixNoteTests(ServiceTestCase):
    """A backup naming a prefix that holds no client here."""

    def setUp(self):
        super().setUp()
        self.env = self.make_env()

    def test_a_prefix_with_a_client_needs_no_note(self):
        root = self.make_prefix("prefix-1")
        self.assertEqual(
            services.restored_prefix_note(f"WINSTEAM_PREFIX_ROOT={root}\n"), "")

    def test_a_prefix_written_from_the_home_folder_is_looked_for_there(self):
        self.make_prefix("prefix-4")
        with patch.dict(os.environ, {"HOME": str(self.tmp)}):
            self.assertEqual(services.restored_prefix_note(
                "WINSTEAM_PREFIX_ROOT=~/prefix-4\n"), "")

    def test_a_prefix_that_is_not_here_is_named(self):
        gone = self.tmp / "other-machine" / "prefix-9999998"
        note = services.restored_prefix_note(
            f"WINSTEAM_THEME=dark\nWINSTEAM_PREFIX_ROOT=\"{gone}\"\n")
        self.assertIn(f"names the wine prefix {gone}, which holds no Windows "
                      "Steam client on this machine", note)
        self.assertIn("first-time setup", note)

    def test_a_prefix_without_a_client_is_named_too(self):
        root = self.make_prefix("prefix-2", client=None)
        self.assertIn(str(root), services.restored_prefix_note(
            f"WINSTEAM_PREFIX_ROOT={root}\n"))

    def test_the_last_line_for_the_key_is_the_one_read(self):
        root = self.make_prefix("prefix-3")
        gone = self.tmp / "gone"
        self.assertEqual(services.restored_prefix_note(
            f"WINSTEAM_PREFIX_ROOT={gone}\nWINSTEAM_PREFIX_ROOT={root}\n"), "")

    def test_a_backup_without_the_key_needs_no_note(self):
        self.assertEqual(services.restored_prefix_note("WINSTEAM_THEME=dark\n"), "")

    def test_the_restore_question_carries_the_note(self):
        dialog = SettingsActions()
        self.addCleanup(dialog.deleteLater)
        gone = self.tmp / "gone" / "prefix-9999998"
        source = self.tmp / "in.bak"
        backup_mod.write_backup(source, f"WINSTEAM_PREFIX_ROOT={gone}\n", "")
        self.boxes["question"].return_value = QMessageBox.StandardButton.No
        with patch.object(services.QFileDialog, "getOpenFileName",
                          return_value=(str(source), "")):
            dialog.restore_winsteam()
        text = self.boxes["question"].call_args.args[2]
        self.assertIn("Your wine prefix and installed games are not touched.", text)
        self.assertIn(f"names the wine prefix {gone}", text)

    def test_settings_close_after_a_restore_and_only_then(self):
        dialog = SettingsActions()
        self.addCleanup(dialog.deleteLater)
        results = []
        dialog.finished.connect(results.append)
        with patch.object(services, "restore_backup_interactively",
                          return_value=False):
            dialog.restore_winsteam()
        self.assertEqual(results, [])
        with patch.object(services, "restore_backup_interactively",
                          return_value=True):
            dialog.restore_winsteam()
        self.assertEqual(results, [QDialog.DialogCode.Accepted.value])

    def test_the_restore_reports_whether_it_restored(self):
        source = self.tmp / "in.bak"
        backup_mod.write_backup(source, "WINSTEAM_THEME=light\n", "")
        with patch.object(services.QFileDialog, "getOpenFileName",
                          return_value=(str(source), "")):
            self.boxes["question"].return_value = QMessageBox.StandardButton.No
            self.assertFalse(services.restore_backup_interactively(None))
            self.boxes["question"].return_value = QMessageBox.StandardButton.Yes
            self.assertTrue(services.restore_backup_interactively(None))
        self.assertIn("WINSTEAM_THEME=light", self.config.read_text())


if __name__ == "__main__":
    unittest.main()
