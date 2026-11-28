import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from unittest import mock

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QMessageBox, QPushButton,
)

import winsteam.env
import winsteam.review
import winsteam.settings.dialog as dialog_module
import winsteam.settings.services as services
from winsteam.env import env
from winsteam.settings.dialog import SettingsDialog
from winsteam.ui.theme import THEME_DEFAULTS, theme_preferences
from winsteam.ui.widgets import SettingsSection
from winsteam.gpu import Gpu


RETIRED_ACCENT = "palette"

GPU_DEVICES = [
    Gpu(
        card= "card0",
        vendor= "amd",
        pci_id= "1002:1111",
        pci_slot= "0000:01:00.0",
        boot_vga= False,
    ),
    Gpu(
        card= "card1",
        vendor= "nvidia",
        pci_id= "10de:2222",
        pci_slot= "0000:02:00.0",
        boot_vga= True,
    ),
]

HID_DEVICES = [
    {
        "vidpid": "0x28DE/0x1205",
        "name": "Steam Controller",
        "interfaces": 3,
        "kinds": ["gamepad"],
    },
]


class StubReview:
    """Stands in for the modal change-review dialog."""

    instances = []

    def __init__(self, parent, changes, notes, env_after, flatpak):
        self.changes = changes
        self.notes = notes
        self.env_after = env_after
        self.flatpak = flatpak
        self.result = QDialog.DialogCode.Accepted
        StubReview.instances.append(self)

    def exec(self):
        return self.result


class SettingsDialogTestCase(unittest.TestCase):
    """Builds the dialog against a throwaway config and a fabricated machine."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        # Last of the clean-ups, after the patches below are undone. A save
        # reloads env (write_config), which empties it; undoing the patches
        # then puts back only the patched names, unresolved, and the next
        # test's first read of any other name resolved this machine's own
        # environment over that test's patches. Resolved before they are
        # made, so that undoing each one puts its value back.
        self.addCleanup(env.reload)
        _ = env.home

        self.config_path = self.root / "winsteam" / "config"
        self.config_path.parent.mkdir(parents=True)
        self.tools = self.root / "tools"
        self.tools.mkdir()
        self.prefix_root = self.root / "prefix-9999998"
        self.steam_dir = (
            self.prefix_root / "pfx" / "drive_c" / "Program Files (x86)" / "Steam"
        )
        self.compat_dir = self.root / "compatibilitytools.d"
        self.tool_dir = self.compat_dir / "proton-cachyos"
        self.tool_dir.mkdir(parents=True)

        self.enter(mock.patch.dict(os.environ, {
            "WINSTEAM_CONFIG": str(self.config_path),
            "XDG_CONFIG_HOME": str(self.root),
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
        }))
        self.enter(mock.patch.object(
            winsteam.env, "config_path", lambda: self.config_path))
        self.enter(mock.patch.object(
            dialog_module, "config_path", lambda: self.config_path))

        for name, value in (
            ("home", self.tools),
            ("steam_root", None),
            ("prefix_root", self.prefix_root),
            ("prefix", self.prefix_root / "pfx"),
            ("steam_dir", self.steam_dir),
            ("compat_dir", self.compat_dir),
            ("tool", "proton-cachyos"),
            ("tool_dir", self.tool_dir),
            ("extra_libraries", []),
            ("flatpak", False),
            ("state", self.root / "state"),
            # The build list reads the compatibility index, whose fetched copy
            # lives in the cache. Leaving it unpatched let the first access
            # resolve the *real* environment, which quietly replaced every
            # value above with this machine's own and turned an ordinary save
            # into a modal "critical settings changed" dialog that never
            # returned.
            ("cache", self.root / "cache"),
        ):
            self.enter(mock.patch.object(env, name, value))

        self.devices = []
        self.display = None
        self.hid = []
        # Whether the cross-GPU CEF payload is installed in the configured
        # build. Read from the fabricated tool otherwise, which has none.
        self.cef_usable = True
        self.enter(mock.patch.object(
            dialog_module.compat_mod, "cef_gpu_usable",
            lambda *_args: self.cef_usable))
        # How the saved interface GPU relates to the display. Asked of this
        # machine's compositor otherwise.
        self.cef_crossed = ""
        self.enter(mock.patch.object(
            dialog_module.compat_mod, "cef_cross_gpu_state",
            lambda *_args: self.cef_crossed))
        self.enter(mock.patch.object(
            dialog_module, "gpus", lambda: list(self.devices)))
        self.enter(mock.patch.object(
            dialog_module, "display_gpu", lambda: self.display))
        self.enter(mock.patch.object(
            dialog_module, "hid_devices", lambda: list(self.hid)))

        self.applied = []
        self.enter(mock.patch.object(
            dialog_module, "apply_app_theme",
            lambda _app, values: self.applied.append(dict(values))))

        self.informed = self.enter(mock.patch.object(QMessageBox, "information"))
        self.warned = self.enter(mock.patch.object(QMessageBox, "warning"))
        self.asked = self.enter(mock.patch.object(
            QMessageBox, "question",
            return_value=QMessageBox.StandardButton.No))
        self.picked = self.enter(mock.patch.object(
            QFileDialog, "getExistingDirectory", return_value=""))

        del StubReview.instances[:]
        # The whitelist the Proton build list is drawn from.
        self.releases = []
        self.enter(mock.patch.object(
            dialog_module, "wineland_releases", lambda: list(self.releases)))

    def enter(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    # -- fixtures ---------------------------------------------------------
    def write_config(self, text):
        self.config_path.write_text(text)

    def stored_config(self):
        values = {}
        for line in self.config_path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip()
        return values

    def install_client(self):
        self.steam_dir.mkdir(parents=True, exist_ok=True)
        (self.steam_dir / "steam.exe").write_text("")

    def install_build(self, tag):
        (self.tool_dir / "version").write_text(f"1700000000 {tag}\n")

    def build(self):
        dialog = SettingsDialog()
        self.addCleanup(dialog.deleteLater)
        return dialog

    def labels(self, dialog):
        from PyQt6.QtWidgets import QLabel

        return [label.text() for label in dialog.findChildren(QLabel)]


class InstallationReportTests(SettingsDialogTestCase):
    def test_a_machine_with_no_install_says_so_instead_of_guessing(self):
        dialog = self.build()
        texts = self.labels(dialog)
        self.assertIn("Proton build:", texts)
        self.assertIn("Windows Steam:", texts)
        self.assertEqual(texts.count("not installed"), 2)
        self.assertIn("not found", texts)

    def test_where_linux_steams_tools_are_is_reported(self):
        # The line Settings shows for it.
        with mock.patch.object(env, "steam_root", self.root / "Steam"), \
                mock.patch.object(env, "tools_library_dir", self.root / "SteamLinuxTools"), \
                mock.patch.object(dialog_module.tools_library, "summary",
                                  return_value="3 in somewhere") as summary:
            texts = self.labels(self.build())
        self.assertIn("Linux Steam's tools:", texts)
        self.assertIn("3 in somewhere", texts)
        self.assertEqual(summary.call_args.args[0], self.root / "SteamLinuxTools")

    def test_without_steam_there_are_no_tools_to_report(self):
        with mock.patch.object(env, "steam_root", None):
            texts = self.labels(self.build())
        self.assertIn("no Steam installation", texts)

    def test_an_existing_install_is_reported_from_the_environment(self):
        self.install_build("proton-cachyos-10.0-20260101")
        self.install_client()
        with mock.patch.object(env, "steam_root", self.root / "Steam"):
            dialog = self.build()
        texts = self.labels(dialog)
        self.assertIn("proton-cachyos-10.0-20260101", texts)
        self.assertIn("installed", texts)
        self.assertIn(str(self.root / "Steam"), texts)

    def test_the_capitalised_client_spelling_also_counts_as_installed(self):
        # SteamSetup.exe writes Steam.exe; wine does not care about case but
        # the host filesystem does.
        self.steam_dir.mkdir(parents=True)
        (self.steam_dir / "Steam.exe").write_text("")
        dialog = self.build()
        self.assertIn("installed", self.labels(dialog))


class DialogCompositionTests(SettingsDialogTestCase):
    SECTIONS = (
        "installation_section", "theme_section", "prefix_section",
        "proton_section", "library_section", "environment_section",
        "display_section", "game_editor_section", "gpu_section",
        "hid_section", "maintenance_section",
    )

    def test_no_config_at_all_still_produces_a_complete_dialog(self):
        dialog = self.build()
        for name in self.SECTIONS:
            with self.subTest(section=name):
                self.assertIsInstance(getattr(dialog, name), SettingsSection)

    def test_defaults_are_applied_when_no_config_exists(self):
        dialog = self.build()
        self.assertTrue(dialog.display_section.wayland.isChecked())
        self.assertTrue(dialog.game_editor_section.show_banner.isChecked())
        self.assertFalse(
            dialog.game_editor_section.show_other_renderers.isChecked())
        self.assertFalse(dialog.environment_section.allow_custom.isChecked())
        self.assertFalse(dialog.environment_section.show_unsupported.isChecked())
        self.assertFalse(dialog.gpu_section.acceleration.isChecked())
        self.assertEqual(dialog.theme_section.values(), dict(THEME_DEFAULTS))

    def test_a_config_with_every_key_missing_reads_the_same_as_none_at_all(self):
        self.write_config("# nothing here yet\n")
        dialog = self.build()
        self.assertTrue(dialog.display_section.wayland.isChecked())
        self.assertEqual(dialog.theme_section.values(), dict(THEME_DEFAULTS))
        self.assertEqual(dialog.prefix_edit.text(), str(self.prefix_root))

    def test_showing_the_dialog_gives_it_a_size_without_blocking(self):
        dialog = self.build()
        dialog.show()
        self.addCleanup(dialog.close)
        self.assertGreater(dialog.width(), 0)
        self.assertGreater(dialog.height(), 0)


class SaveRoundTripTests(SettingsDialogTestCase):
    FULL_CONFIG = "\n".join([
        "WINSTEAM_WAYLAND=0",
        "WINSTEAM_SHOW_GAME_BANNER=0",
        "WINSTEAM_SHOW_OTHER_RENDERER_OPTIONS=1",
        "WINSTEAM_ALLOW_CUSTOM_ENV=1",
        "WINSTEAM_SHOW_UNSUPPORTED_ENV=1",
        "WINSTEAM_GLOBAL_ENV=MANGOHUD=1 MY_VAR=7",
        "WINSTEAM_THEME_MODE=dark",
        "WINSTEAM_THEME_PALETTE=catppuccin",
        "WINSTEAM_THEME_ACCENT=teal",
        "WINSTEAM_HIGH_CONTRAST=1",
        "WINSTEAM_HIDRAW=0x28DE/0x1205",
        "WINSTEAM_HIDRAW_AUTO=0",
        "WINSTEAM_CEF_MODE=gpu",
        "WINSTEAM_CEF_GPU=0000:02:00.0",
        "",
    ])

    def test_stored_settings_survive_a_save_that_changes_nothing(self):
        self.devices = GPU_DEVICES
        self.display = GPU_DEVICES[1]
        self.hid = HID_DEVICES
        self.write_config(self.FULL_CONFIG)
        dialog = self.build()
        dialog.save()

        stored = self.stored_config()
        for line in self.FULL_CONFIG.splitlines():
            if not line:
                continue
            key, _, value = line.partition("=")
            with self.subTest(key=key):
                self.assertEqual(stored[key], value)

    def test_an_unchanged_config_is_written_back_key_for_key(self):
        # Every key a save writes, set to something other than its default.
        self.devices = GPU_DEVICES
        self.display = GPU_DEVICES[1]
        self.hid = HID_DEVICES
        library = self.root / "disk2" / "SteamLibrary"
        fixture = {
            "WINSTEAM_LIBRARIES": str(library),
            "WINSTEAM_GLOBAL_ENV": "MANGOHUD=1 MY_VAR=7",
            "WINSTEAM_ALLOW_CUSTOM_ENV": "1",
            "WINSTEAM_SHOW_UNSUPPORTED_ENV": "1",
            "WINSTEAM_SHOW_GAME_BANNER": "0",
            "WINSTEAM_SHOW_OTHER_RENDERER_OPTIONS": "1",
            "WINSTEAM_WAYLAND": "0",
            "WINSTEAM_HIDRAW": "0x28DE/0x1205",
            "WINSTEAM_HIDRAW_AUTO": "0",
            "WINSTEAM_CEF_MODE": "gpu",
            "WINSTEAM_CEF_GPU": "0000:02:00.0",
            "WINSTEAM_CEF_FRAME_LIMIT": "60",
            "WINSTEAM_THEME_MODE": "dark",
            "WINSTEAM_THEME_PALETTE": "catppuccin",
            "WINSTEAM_THEME_ACCENT": "teal",
            "WINSTEAM_HIGH_CONTRAST": "1",
            "WINSTEAM_PREFIX_ROOT": str(self.root / "elsewhere-9999990"),
        }
        self.write_config("".join(f"{k}={v}\n" for k, v in fixture.items()))

        self.build().save()

        self.assertEqual(self.stored_config(), fixture)

    def test_a_first_save_writes_its_keys_in_one_order(self):
        self.build().save()

        keys = [line.partition("=")[0]
                for line in self.config_path.read_text().splitlines()
                if line.startswith("WINSTEAM_")]
        self.assertEqual(keys, [
            "WINSTEAM_LIBRARIES", "WINSTEAM_GLOBAL_ENV",
            "WINSTEAM_ALLOW_CUSTOM_ENV", "WINSTEAM_SHOW_UNSUPPORTED_ENV",
            "WINSTEAM_SHOW_GAME_BANNER", "WINSTEAM_SHOW_OTHER_RENDERER_OPTIONS",
            "WINSTEAM_WAYLAND", "WINSTEAM_HIDRAW", "WINSTEAM_HIDRAW_AUTO",
            "WINSTEAM_CEF_MODE", "WINSTEAM_CEF_GPU", "WINSTEAM_CEF_FRAME_LIMIT",
            *THEME_DEFAULTS, "WINSTEAM_PREFIX_ROOT",
        ])

    def test_settings_that_cannot_be_written_keep_the_dialog_open(self):
        self.write_config("WINSTEAM_WAYLAND=1\n")
        before = self.config_path.read_bytes()
        dialog = self.build()
        with mock.patch.object(winsteam.env, "atomic_write",
                               side_effect=OSError(28, "No space left")):
            dialog.save()
        self.assertEqual(self.warned.call_args.args[1],
                         "Could not save settings")
        self.assertIn("No space left", self.warned.call_args.args[2])
        self.informed.assert_not_called()
        self.assertNotEqual(dialog.result(),
                            QDialog.DialogCode.Accepted.value)
        self.assertEqual(self.config_path.read_bytes(), before)

    def test_saving_reports_where_the_settings_went_and_closes_the_dialog(self):
        dialog = self.build()
        dialog.save()
        self.assertEqual(self.informed.call_count, 1)
        self.assertIn(str(self.config_path), self.informed.call_args.args[-1])
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted.value)

    def test_a_build_that_was_not_installed_is_said_in_the_saved_message(self):
        # What apply_proton_choice says stayed ends the message.
        dialog = self.build()
        with mock.patch.object(dialog, "apply_proton_choice",
                               return_value="v2 was not installed, so v1 "
                               "stays the Proton build in use."):
            dialog.save()
        self.assertTrue(self.informed.call_args.args[-1].endswith(
            "\n\nThey apply to the next Steam session. v2 was not "
            "installed, so v1 stays the Proton build in use."))

    def test_the_saved_message_ends_where_nothing_stayed_behind(self):
        dialog = self.build()
        with mock.patch.object(dialog, "apply_proton_choice", return_value=""):
            dialog.save()
        self.assertTrue(self.informed.call_args.args[-1].endswith(
            "\n\nThey apply to the next Steam session."))

    def test_a_running_install_keeps_the_dialog_open_until_it_ends(self):
        # None from apply_proton_choice: the install was started and runs.
        dialog = self.build()
        with mock.patch.object(dialog, "apply_proton_choice", return_value=None):
            dialog.save()

        self.informed.assert_not_called()
        self.assertNotEqual(dialog.result(), QDialog.DialogCode.Accepted.value)
        self.assertFalse(dialog.buttons.isEnabled())
        self.assertIn("closes when the install ends", dialog.proton_note.text())

        dialog.proton_install_ended("v2 was not installed, so v1 stays the "
                                    "Proton build in use.")

        self.assertEqual(self.informed.call_count, 1)
        self.assertTrue(self.informed.call_args.args[-1].endswith(
            "\n\nThey apply to the next Steam session. v2 was not "
            "installed, so v1 stays the Proton build in use."))
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted.value)
        self.assertTrue(dialog.buttons.isEnabled())

    def test_an_install_that_worked_ends_with_the_plain_saved_message(self):
        dialog = self.build()
        with mock.patch.object(dialog, "apply_proton_choice", return_value=None):
            dialog.save()

        dialog.proton_install_ended("")

        self.assertTrue(self.informed.call_args.args[-1].endswith(
            "\n\nThey apply to the next Steam session."))
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted.value)

    def test_the_window_cannot_be_closed_under_a_running_install(self):
        dialog = self.build()
        dialog.show()
        self.addCleanup(dialog.hide)
        dialog._proton_runner = mock.Mock(proc=object())

        dialog.reject()

        self.assertTrue(dialog.isVisible())
        dialog._proton_runner.proc = None
        dialog.reject()
        self.assertFalse(dialog.isVisible())

    def test_an_empty_config_is_completed_rather_than_left_half_written(self):
        dialog = self.build()
        dialog.save()
        stored = self.stored_config()
        expected = {
            "WINSTEAM_LIBRARIES", "WINSTEAM_GLOBAL_ENV",
            "WINSTEAM_ALLOW_CUSTOM_ENV", "WINSTEAM_SHOW_UNSUPPORTED_ENV",
            "WINSTEAM_SHOW_GAME_BANNER", "WINSTEAM_SHOW_OTHER_RENDERER_OPTIONS",
            "WINSTEAM_WAYLAND", "WINSTEAM_HIDRAW", "WINSTEAM_HIDRAW_AUTO",
            "WINSTEAM_CEF_MODE", "WINSTEAM_CEF_GPU", "WINSTEAM_PREFIX_ROOT",
        } | set(THEME_DEFAULTS)
        self.assertLessEqual(expected, set(stored))

    def test_comments_and_unrelated_keys_survive_a_save(self):
        self.write_config(
            "# hand written, do not lose me\n"
            "WINSTEAM_REPO=someone/proton\n"
            "WINSTEAM_WAYLAND=1\n"
        )
        dialog = self.build()
        dialog.save()
        text = self.config_path.read_text()
        self.assertIn("# hand written, do not lose me", text)
        self.assertEqual(self.stored_config()["WINSTEAM_REPO"], "someone/proton")

    def test_a_key_is_rewritten_in_place_rather_than_appended_twice(self):
        self.write_config("WINSTEAM_WAYLAND=1\n")
        dialog = self.build()
        dialog.display_section.wayland.setChecked(False)
        dialog.save()
        lines = [
            line for line in self.config_path.read_text().splitlines()
            if line.startswith("WINSTEAM_WAYLAND=")
        ]
        self.assertEqual(lines, ["WINSTEAM_WAYLAND=0"])

    def test_toggles_round_trip_through_the_widgets(self):
        self.write_config("WINSTEAM_WAYLAND=1\nWINSTEAM_SHOW_GAME_BANNER=1\n")
        dialog = self.build()
        dialog.display_section.wayland.setChecked(False)
        dialog.game_editor_section.show_banner.setChecked(False)
        dialog.game_editor_section.show_other_renderers.setChecked(True)
        dialog.environment_section.show_unsupported.setChecked(True)
        dialog.save()
        stored = self.stored_config()
        self.assertEqual(stored["WINSTEAM_WAYLAND"], "0")
        self.assertEqual(stored["WINSTEAM_SHOW_GAME_BANNER"], "0")
        self.assertEqual(stored["WINSTEAM_SHOW_OTHER_RENDERER_OPTIONS"], "1")
        self.assertEqual(stored["WINSTEAM_SHOW_UNSUPPORTED_ENV"], "1")


class EnvironmentSaveTests(SettingsDialogTestCase):
    def checkbox(self, dialog, pair):
        return next(
            box for box in dialog.environment_section.boxes if box.property("pair") == pair
        )

    def test_checked_options_are_written_as_a_space_separated_list(self):
        dialog = self.build()
        self.checkbox(dialog, "MANGOHUD=1").setChecked(True)
        self.checkbox(dialog, "PROTON_NO_ESYNC=1").setChecked(True)
        dialog.save()
        self.assertEqual(
            set(self.stored_config()["WINSTEAM_GLOBAL_ENV"].split()),
            {"MANGOHUD=1", "PROTON_NO_ESYNC=1"},
        )

    def test_a_stored_selection_round_trips(self):
        self.write_config("WINSTEAM_GLOBAL_ENV=MANGOHUD=1 PROTON_LOG=1\n")
        dialog = self.build()
        dialog.save()
        self.assertEqual(
            set(self.stored_config()["WINSTEAM_GLOBAL_ENV"].split()),
            {"MANGOHUD=1", "PROTON_LOG=1"},
        )

    def test_entries_this_build_does_not_offer_are_kept(self):
        self.write_config(
            "WINSTEAM_GLOBAL_ENV=MANGOHUD=1 MY_VAR=7 OTHER=x\n"
            "WINSTEAM_ALLOW_CUSTOM_ENV=0\n"
        )
        dialog = self.build()
        # The dialog has to switch custom entries on by itself, otherwise
        # simply opening settings and saving would delete them.
        self.assertTrue(dialog.environment_section.allow_custom.isChecked())
        dialog.save()
        stored = self.stored_config()
        self.assertEqual(
            set(stored["WINSTEAM_GLOBAL_ENV"].split()),
            {"MANGOHUD=1", "MY_VAR=7", "OTHER=x"},
        )
        self.assertEqual(stored["WINSTEAM_ALLOW_CUSTOM_ENV"], "1")

    def test_a_pair_listed_twice_is_written_once(self):
        self.write_config(
            "WINSTEAM_GLOBAL_ENV=MANGOHUD=1 MANGOHUD=1\n"
            "WINSTEAM_ALLOW_CUSTOM_ENV=1\n"
        )
        dialog = self.build()
        dialog.environment_section.extra.setPlainText("MANGOHUD=1\nMY_VAR=7")
        dialog.save()
        self.assertEqual(
            self.stored_config()["WINSTEAM_GLOBAL_ENV"].split(),
            ["MANGOHUD=1", "MY_VAR=7"],
        )

    def test_a_line_that_cannot_be_saved_is_reported_before_it_is_dropped(self):
        dialog = self.build()
        dialog.environment_section.allow_custom.setChecked(True)
        dialog.environment_section.extra.setPlainText("MY_VAR=7\njust a note")

        dialog.save()

        self.assertTrue(self.warned.called)
        self.assertIn("just a note", self.warned.call_args.args[2])
        self.assertEqual(
            self.stored_config()["WINSTEAM_GLOBAL_ENV"].split(), ["MY_VAR=7"])

    def test_nothing_is_said_when_every_line_is_an_assignment(self):
        dialog = self.build()
        dialog.environment_section.allow_custom.setChecked(True)
        dialog.environment_section.extra.setPlainText("MY_VAR=7\nOTHER=x")

        dialog.save()

        self.assertFalse(self.warned.called)

    def test_a_line_with_a_space_in_its_value_is_named_and_not_written(self):
        # Stored as one pair it would read back as two tokens, FOO=a and b.
        dialog = self.build()
        dialog.environment_section.allow_custom.setChecked(True)
        dialog.environment_section.extra.setPlainText("MY_VAR=7\nFOO=a b")

        dialog.save()

        self.assertEqual(self.warned.call_count, 1)
        self.assertIn("FOO=a b", self.warned.call_args.args[2])
        self.assertEqual(
            self.stored_config()["WINSTEAM_GLOBAL_ENV"].split(), ["MY_VAR=7"])

    def test_free_text_that_is_not_an_assignment_is_not_written(self):
        dialog = self.build()
        dialog.environment_section.allow_custom.setChecked(True)
        dialog.environment_section.extra.setPlainText("MY_VAR=7\njust a note\n\n  OTHER=x  ")
        dialog.save()
        self.assertEqual(
            self.stored_config()["WINSTEAM_GLOBAL_ENV"].split(),
            ["MY_VAR=7", "OTHER=x"],
        )


class AppearanceTests(SettingsDialogTestCase):
    def test_building_the_dialog_does_not_repaint_the_application(self):
        self.write_config(
            "WINSTEAM_THEME_MODE=dark\nWINSTEAM_THEME_PALETTE=monochrome\n")
        self.build()
        self.assertEqual(self.applied, [])

    def test_each_appearance_change_previews_once(self):
        dialog = self.build()
        section = dialog.theme_section
        section.mode.setCurrentIndex(section.mode.findData("dark"))
        self.assertEqual(len(self.applied), 1)
        section.palette.setCurrentIndex(section.palette.findData("rose-pine"))
        self.assertEqual(len(self.applied), 2)
        section.accent.setCurrentIndex(section.accent.findData("peach"))
        self.assertEqual(len(self.applied), 3)
        section.high_contrast.setChecked(True)
        self.assertEqual(len(self.applied), 4)
        self.assertEqual(self.applied[-1], section.values())

    def test_cancel_restores_the_appearance_that_was_in_effect(self):
        stored = {
            "WINSTEAM_THEME_MODE": "light",
            "WINSTEAM_THEME_PALETTE": "winsteam",
            "WINSTEAM_THEME_ACCENT": "blue",
            "WINSTEAM_HIGH_CONTRAST": "0",
        }
        self.write_config(
            "".join(f"{k}={v}\n" for k, v in stored.items()))
        dialog = self.build()
        section = dialog.theme_section
        section.mode.setCurrentIndex(section.mode.findData("dark"))
        dialog.reject()
        self.assertEqual(self.applied[-1], stored)

    def test_cancel_writes_nothing_to_the_config(self):
        self.write_config("WINSTEAM_WAYLAND=1\n")
        before = self.config_path.read_text()
        dialog = self.build()
        dialog.display_section.wayland.setChecked(False)
        dialog.theme_section.high_contrast.setChecked(True)
        dialog.reject()
        self.assertEqual(self.config_path.read_text(), before)
        self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected.value)

    def test_appearance_choices_round_trip(self):
        dialog = self.build()
        section = dialog.theme_section
        section.mode.setCurrentIndex(section.mode.findData("dark"))
        section.palette.setCurrentIndex(section.palette.findData("rose-pine"))
        section.accent.setCurrentIndex(section.accent.findData("green"))
        section.high_contrast.setChecked(True)
        chosen = section.values()
        dialog.save()
        stored = self.stored_config()
        self.assertEqual({k: stored[k] for k in chosen}, chosen)

    def test_a_saved_appearance_becomes_the_one_cancel_would_restore(self):
        dialog = self.build()
        section = dialog.theme_section
        section.mode.setCurrentIndex(section.mode.findData("dark"))
        saved = section.values()
        dialog.save()
        del self.applied[:]
        dialog.reject()
        self.assertEqual(self.applied, [saved])

    def test_a_retired_accent_is_presented_and_saved_the_same_way(self):
        # The engine normalises the value it can no longer honour; the dialog
        # must agree, so that opening settings and cancelling leaves the same
        # look as opening settings and saving.
        self.write_config(f"WINSTEAM_THEME_ACCENT={RETIRED_ACCENT}\n")
        dialog = self.build()
        expected = theme_preferences(
            {"WINSTEAM_THEME_ACCENT": RETIRED_ACCENT}
        )["WINSTEAM_THEME_ACCENT"]

        self.assertEqual(dialog.theme_section.accent.currentData(), expected)
        self.assertEqual(dialog._original_theme["WINSTEAM_THEME_ACCENT"], expected)
        dialog.save()
        self.assertEqual(self.stored_config()["WINSTEAM_THEME_ACCENT"], expected)


class GpuSaveTests(SettingsDialogTestCase):
    def setUp(self):
        super().setUp()
        self.devices = GPU_DEVICES
        self.display = GPU_DEVICES[1]

    def test_a_stored_gpu_choice_round_trips(self):
        self.write_config(
            "WINSTEAM_CEF_MODE=gpu\nWINSTEAM_CEF_GPU=0000:02:00.0\n")
        dialog = self.build()
        self.assertTrue(dialog.gpu_section.acceleration.isChecked())
        dialog.save()
        stored = self.stored_config()
        self.assertEqual(stored["WINSTEAM_CEF_MODE"], "gpu")
        self.assertEqual(stored["WINSTEAM_CEF_GPU"], "0000:02:00.0")

    def test_the_cross_gpu_note_says_what_compat_answers(self):
        self.write_config(
            "WINSTEAM_CEF_MODE=gpu\nWINSTEAM_CEF_GPU=0000:02:00.0\n")
        self.cef_crossed = "display"
        dialog = self.build()
        self.assertIn("Not used with", dialog.gpu_section.cross_note.text())

        self.cef_crossed = ""
        dialog = self.build()
        self.assertEqual(dialog.gpu_section.cross_note.text(), "")

    def test_the_frame_limit_round_trips(self):
        # The interface's frame limit.
        self.write_config("WINSTEAM_CEF_MODE=gpu\nWINSTEAM_CEF_GPU=0000:02:00.0\n"
                          "WINSTEAM_CEF_FRAME_LIMIT=60\n")
        dialog = self.build()
        self.assertEqual(dialog.gpu_section.frame_limit.currentData(), "60")
        dialog.save()
        self.assertEqual(self.stored_config()["WINSTEAM_CEF_FRAME_LIMIT"], "60")

    def test_a_new_frame_limit_is_saved(self):
        self.write_config("WINSTEAM_CEF_MODE=gpu\nWINSTEAM_CEF_GPU=0000:02:00.0\n")
        dialog = self.build()
        combo = dialog.gpu_section.frame_limit
        combo.setCurrentIndex(combo.findData("0"))
        dialog.save()
        self.assertEqual(self.stored_config()["WINSTEAM_CEF_FRAME_LIMIT"], "0")

    def test_the_retired_accelerated_mode_is_migrated_without_being_offered(self):
        self.write_config(
            "WINSTEAM_CEF_MODE=unmanaged\nWINSTEAM_CEF_GPU=0000:01:00.0\n")
        dialog = self.build()
        self.assertTrue(dialog.gpu_section.acceleration.isChecked())
        dialog.save()
        self.assertEqual(self.stored_config()["WINSTEAM_CEF_MODE"], "gpu")

    def test_turning_acceleration_off_records_cpu_rendering(self):
        self.write_config(
            "WINSTEAM_CEF_MODE=gpu\nWINSTEAM_CEF_GPU=0000:02:00.0\n")
        dialog = self.build()
        dialog.gpu_section.acceleration.setChecked(False)
        dialog.save()
        self.assertEqual(self.stored_config()["WINSTEAM_CEF_MODE"], "software")

    def test_a_legacy_card_name_is_rewritten_as_a_stable_selector(self):
        self.write_config("WINSTEAM_CEF_MODE=gpu\nWINSTEAM_CEF_GPU=card0\n")
        dialog = self.build()
        dialog.save()
        self.assertEqual(
            self.stored_config()["WINSTEAM_CEF_GPU"], "0000:01:00.0")

    def test_acceleration_without_a_usable_gpu_is_refused_and_writes_nothing(self):
        self.devices = []
        self.display = None
        self.write_config("WINSTEAM_WAYLAND=1\n")
        before = self.config_path.read_text()
        dialog = self.build()
        dialog.gpu_section.acceleration.setChecked(True)
        dialog.save()
        self.assertEqual(self.warned.call_count, 1)
        self.assertEqual(self.config_path.read_text(), before)
        self.assertFalse(dialog.isVisible())
        self.informed.assert_not_called()


class GpuUnavailableTests(SettingsDialogTestCase):
    """On a Proton build the cross-GPU CEF payload does not fit, acceleration
    cannot take effect. The dialog says so instead of offering a switch that
    does nothing, and a save leaves the stored preference exactly as it was."""

    def setUp(self):
        super().setUp()
        self.devices = GPU_DEVICES
        self.display = GPU_DEVICES[1]
        self.cef_usable = False
        self.install_build("wineland-11.0-20261124")

    def test_the_switch_is_shown_but_cannot_be_changed(self):
        self.write_config(
            "WINSTEAM_CEF_MODE=gpu\nWINSTEAM_CEF_GPU=0000:02:00.0\n")
        dialog = self.build()
        section = dialog.gpu_section
        # Still reflects what is saved, so the user can see their choice.
        self.assertTrue(section.acceleration.isChecked())
        self.assertFalse(section.acceleration.isEnabled())
        self.assertFalse(section.gpu.isEnabled())

    def test_the_reason_names_the_build_and_the_consequence(self):
        dialog = self.build()
        text = dialog.gpu_section.unavailable_note.text()
        self.assertIn("wineland-11.0-20261124", text)
        self.assertIn("CPU rendering", text)
        self.assertIn(text, self.labels(dialog))

    def test_a_save_keeps_an_accelerated_preference_untouched(self):
        self.write_config(
            "WINSTEAM_CEF_MODE=gpu\nWINSTEAM_CEF_GPU=0000:02:00.0\n")
        dialog = self.build()
        dialog.save()
        stored = self.stored_config()
        self.assertEqual(stored["WINSTEAM_CEF_MODE"], "gpu")
        self.assertEqual(stored["WINSTEAM_CEF_GPU"], "0000:02:00.0")
        self.warned.assert_not_called()

    def test_a_save_keeps_the_frame_limit_untouched(self):
        self.write_config("WINSTEAM_CEF_MODE=gpu\nWINSTEAM_CEF_GPU=0000:02:00.0\n"
                          "WINSTEAM_CEF_FRAME_LIMIT=45\n")
        dialog = self.build()
        combo = dialog.gpu_section.frame_limit
        combo.setCurrentIndex(combo.findData("0"))
        dialog.save()
        self.assertEqual(self.stored_config()["WINSTEAM_CEF_FRAME_LIMIT"], "45")

    def test_an_accelerated_preference_without_a_gpu_is_kept_without_asking(self):
        # The refusal is for a choice made here; nothing here can be chosen.
        self.write_config("WINSTEAM_CEF_MODE=gpu\n")
        dialog = self.build()
        dialog.save()
        self.warned.assert_not_called()
        self.assertEqual(self.stored_config()["WINSTEAM_CEF_MODE"], "gpu")
        self.assertEqual(self.stored_config()["WINSTEAM_CEF_GPU"], "")

    def test_a_save_keeps_a_frame_limit_written_as_off(self):
        self.write_config("WINSTEAM_CEF_MODE=gpu\nWINSTEAM_CEF_GPU=0000:02:00.0\n"
                          "WINSTEAM_CEF_FRAME_LIMIT=off\n")
        dialog = self.build()
        dialog.save()
        self.assertEqual(self.stored_config()["WINSTEAM_CEF_FRAME_LIMIT"], "off")

    def test_a_save_keeps_a_gpu_the_picker_could_not_show(self):
        # Not rewritten to a "stable selector", not dropped: nothing in this
        # section was editable, so nothing in it is rewritten.
        self.write_config("WINSTEAM_CEF_MODE=gpu\nWINSTEAM_CEF_GPU=card7\n")
        dialog = self.build()
        dialog.save()
        self.assertEqual(self.stored_config()["WINSTEAM_CEF_GPU"], "card7")

    def test_a_save_keeps_cpu_rendering_as_cpu_rendering(self):
        self.write_config("WINSTEAM_CEF_MODE=software\n")
        dialog = self.build()
        dialog.save()
        self.assertEqual(self.stored_config()["WINSTEAM_CEF_MODE"], "software")

    def test_where_the_payload_is_installed_nothing_is_said(self):
        self.cef_usable = True
        dialog = self.build()
        self.assertIsNone(dialog.gpu_section.unavailable_note)
        self.assertTrue(dialog.gpu_section.acceleration.isEnabled())


class HidSaveTests(SettingsDialogTestCase):
    def setUp(self):
        super().setUp()
        self.hid = HID_DEVICES

    def test_a_stored_controller_round_trips(self):
        self.write_config("WINSTEAM_HIDRAW=0x28DE/0x1205\n")
        dialog = self.build()
        dialog.save()
        self.assertEqual(
            self.stored_config()["WINSTEAM_HIDRAW"], "0x28DE/0x1205")

    def test_a_controller_that_is_not_plugged_in_round_trips(self):
        self.write_config("WINSTEAM_HIDRAW=0xAAAA/0xBBBB\n")
        dialog = self.build()
        dialog.save()
        self.assertEqual(
            self.stored_config()["WINSTEAM_HIDRAW"], "0xAAAA/0xBBBB")

    def test_the_catch_all_round_trips(self):
        self.write_config("WINSTEAM_HIDRAW=1\n")
        dialog = self.build()
        self.assertTrue(dialog.hid_section.every.isChecked())
        dialog.save()
        self.assertEqual(self.stored_config()["WINSTEAM_HIDRAW"], "1")

    def test_checking_a_controller_records_it(self):
        dialog = self.build()
        dialog.hid_section.list.item(0).setCheckState(Qt.CheckState.Checked)
        dialog.save()
        self.assertEqual(
            self.stored_config()["WINSTEAM_HIDRAW"], "0x28DE/0x1205")

    def test_no_controllers_selected_records_nothing(self):
        self.write_config("WINSTEAM_HIDRAW=0x28DE/0x1205\n")
        dialog = self.build()
        dialog.hid_section.list.item(0).setCheckState(Qt.CheckState.Unchecked)
        dialog.save()
        self.assertEqual(self.stored_config()["WINSTEAM_HIDRAW"], "")

    def test_a_config_from_before_the_switch_shows_it_on_and_saves_it_on(self):
        self.write_config("WINSTEAM_HIDRAW=\n")
        dialog = self.build()
        self.assertTrue(dialog.hid_section.auto.isChecked())
        dialog.save()
        self.assertEqual(self.stored_config()["WINSTEAM_HIDRAW_AUTO"], "1")
        self.assertEqual(self.stored_config()["WINSTEAM_HIDRAW"], "")

    def test_switching_automatic_off_is_stored_and_read_back(self):
        dialog = self.build()
        dialog.hid_section.auto.setChecked(False)
        dialog.save()
        self.assertEqual(self.stored_config()["WINSTEAM_HIDRAW_AUTO"], "0")
        self.assertFalse(self.build().hid_section.auto.isChecked())

    def test_an_automatic_device_is_not_written_into_the_users_list(self):
        self.hid = [{"vidpid": "0xABCD/0x1001", "name": "Some Pad",
                     "interfaces": 9, "kinds": [], "steam_input": True}]
        dialog = self.build()
        dialog.save()
        self.assertEqual(self.stored_config()["WINSTEAM_HIDRAW"], "")
        self.assertEqual(self.stored_config()["WINSTEAM_HIDRAW_AUTO"], "1")


class PrefixTests(SettingsDialogTestCase):
    def test_the_stored_prefix_is_shown_and_kept(self):
        stored = str(self.root / "elsewhere-9999998")
        self.write_config(f"WINSTEAM_PREFIX_ROOT={stored}\n")
        with mock.patch.object(env, "prefix_root", Path(stored)):
            dialog = self.build()
            self.assertEqual(dialog.prefix_edit.text(), stored)
            dialog.save()
        self.assertEqual(self.stored_config()["WINSTEAM_PREFIX_ROOT"], stored)

    def test_the_environment_prefix_is_offered_when_none_was_stored(self):
        dialog = self.build()
        self.assertEqual(dialog.prefix_edit.text(), str(self.prefix_root))

    def test_clearing_the_field_leaves_the_stored_prefix_alone(self):
        stored = str(self.root / "elsewhere-9999998")
        self.write_config(f"WINSTEAM_PREFIX_ROOT={stored}\n")
        with mock.patch.object(env, "prefix_root", Path(stored)):
            dialog = self.build()
            dialog.prefix_edit.setText("   ")
            dialog.save()
        self.assertEqual(self.stored_config()["WINSTEAM_PREFIX_ROOT"], stored)

    def test_a_complete_prefix_is_reported_as_usable(self):
        self.prefix_root.mkdir()
        (self.prefix_root / "pfx" / "drive_c").mkdir(parents=True)
        self.steam_dir.mkdir(parents=True)
        (self.steam_dir / "steam.exe").write_text("")
        dialog = self.build()
        self.assertEqual(
            dialog.prefix_note.text(), "Windows Steam client found here.")

    def test_a_folder_that_is_not_a_prefix_is_reported_as_the_field_is_typed(self):
        plain = self.root / "not-a-prefix"
        plain.mkdir()
        dialog = self.build()
        dialog.prefix_edit.setText(str(plain))
        self.assertIn("no wine prefix found", dialog.prefix_note.text())

    def test_an_empty_field_reports_nothing(self):
        dialog = self.build()
        dialog.prefix_edit.setText("")
        self.assertEqual(dialog.prefix_note.text(), "")

    def test_browsing_to_a_prefix_fills_the_field_with_its_root(self):
        picked = self.root / "picked-9999998"
        (picked / "pfx" / "drive_c").mkdir(parents=True)
        self.picked.return_value = str(picked / "pfx" / "drive_c")
        dialog = self.build()
        dialog.browse_prefix()
        self.assertEqual(dialog.prefix_edit.text(), str(picked))

    def test_browsing_to_something_that_is_not_a_prefix_leaves_the_field_alone(self):
        plain = self.root / "documents"
        plain.mkdir()
        self.picked.return_value = str(plain)
        dialog = self.build()
        before = dialog.prefix_edit.text()
        dialog.browse_prefix()
        self.assertEqual(dialog.prefix_edit.text(), before)
        self.assertEqual(self.warned.call_count, 1)

    def test_cancelling_the_folder_picker_leaves_the_field_alone(self):
        self.picked.return_value = ""
        dialog = self.build()
        before = dialog.prefix_edit.text()
        dialog.browse_prefix()
        self.assertEqual(dialog.prefix_edit.text(), before)


class LibraryTests(SettingsDialogTestCase):
    def test_stored_library_folders_round_trip(self):
        first = self.root / "SteamLibrary"
        second = self.root / "disk2" / "SteamLibrary"
        second.mkdir(parents=True)
        first.mkdir()
        stored = f"{first}:{second}"
        self.write_config(f"WINSTEAM_LIBRARIES={stored}\n")
        with mock.patch.object(env, "extra_libraries", [first, second]):
            dialog = self.build()
            self.assertEqual(dialog.lib_list.count(), 2)
            dialog.save()
        self.assertEqual(self.stored_config()["WINSTEAM_LIBRARIES"], stored)

    def test_the_detected_install_is_listed_but_never_written_back(self):
        # It comes from the environment, not from the config, and writing it
        # into WINSTEAM_LIBRARIES would mount it twice.
        detected = self.root / "Steam"
        detected.mkdir()
        with mock.patch.object(env, "steam_root", detected):
            dialog = self.build()
            self.assertEqual(dialog.lib_list.count(), 1)
            self.assertIn("detected", dialog.lib_list.item(0).text())
            self.assertEqual(dialog.collect_libraries(), "")

    def test_the_detected_install_cannot_be_removed(self):
        detected = self.root / "Steam"
        detected.mkdir()
        with mock.patch.object(env, "steam_root", detected):
            dialog = self.build()
            dialog.lib_list.item(0).setSelected(True)
            dialog.remove_library()
            self.assertEqual(dialog.lib_list.count(), 1)

    def test_the_note_counts_the_folders_that_will_be_mounted(self):
        dialog = self.build()
        self.assertIn("0 folder(s)", dialog.lib_note.text())

    def test_a_folder_without_steamapps_is_refused(self):
        plain = self.root / "not-a-library"
        plain.mkdir()
        self.picked.return_value = str(plain)
        dialog = self.build()
        dialog.add_library()
        self.assertEqual(dialog.lib_list.count(), 0)
        self.assertEqual(self.warned.call_count, 1)

    def test_an_added_folder_is_written_on_save(self):
        library = self.root / "SteamLibrary"
        (library / "steamapps").mkdir(parents=True)
        self.picked.return_value = str(library)
        dialog = self.build()
        dialog.add_library()
        with mock.patch.object(
            dialog_module.SettingsDialog, "review_critical_changes",
            lambda self, updates: True,
        ):
            dialog.save()
        self.assertEqual(
            self.stored_config()["WINSTEAM_LIBRARIES"], str(library))


class ReviewTests(SettingsDialogTestCase):
    def test_an_unchanged_dialog_is_saved_without_a_review(self):
        dialog = self.build()
        with mock.patch.object(winsteam.review, "ChangeReview", StubReview):
            dialog.save()
        self.assertEqual(StubReview.instances, [])
        self.assertEqual(self.informed.call_count, 1)

    def test_a_prefix_change_is_reviewed_against_the_pending_settings(self):
        target = self.root / "moved-9999998"
        target.mkdir()
        dialog = self.build()
        dialog.prefix_edit.setText(str(target))
        with mock.patch.object(winsteam.review, "ChangeReview", StubReview):
            dialog.save()
        self.assertEqual(len(StubReview.instances), 1)
        review = StubReview.instances[0]
        self.assertIn(
            ("Wine prefix", str(self.prefix_root), str(target)), review.changes
        )
        # The checker must see the prefix as it would be, not the one on disk.
        self.assertEqual(review.env_after.prefix_root, target)
        self.assertEqual(self.stored_config()["WINSTEAM_PREFIX_ROOT"], str(target))

    def assert_saved_as_root(self, below):
        # env derives the prefix as <root>/pfx, so <root>/pfx saved as it
        # was typed made the prefix <root>/pfx/pfx.
        picked = self.root / "picked-9999998"
        (picked / "pfx" / "drive_c" / "Program Files (x86)" / "Steam").mkdir(
            parents=True)
        dialog = self.build()
        dialog.prefix_edit.setText(str(picked.joinpath(*below)))
        with mock.patch.object(winsteam.review, "ChangeReview", StubReview):
            dialog.save()
        self.assertEqual(self.stored_config()["WINSTEAM_PREFIX_ROOT"],
                         str(picked.resolve()))
        review = StubReview.instances[0]
        self.assertIn(("Wine prefix", str(self.prefix_root),
                       str(picked.resolve())), review.changes)
        self.assertNotIn("danger", [level for level, _m in review.notes])

    def test_a_pick_of_the_pfx_folder_is_saved_as_its_root(self):
        self.assert_saved_as_root(["pfx"])

    def test_a_pick_deeper_inside_a_prefix_is_saved_as_its_root(self):
        self.assert_saved_as_root(
            ["pfx", "drive_c", "Program Files (x86)", "Steam"])

    def test_a_folder_beside_a_prefix_is_not_taken_for_it(self):
        # Only a pick inside pfx names the root above it.
        root = self.root / "beside-9999998"
        (root / "pfx" / "drive_c").mkdir(parents=True)
        (root / "saves").mkdir()
        dialog = self.build()
        dialog.prefix_edit.setText(str(root / "saves"))
        with mock.patch.object(winsteam.review, "ChangeReview", StubReview):
            dialog.save()
        self.assertEqual(self.stored_config()["WINSTEAM_PREFIX_ROOT"],
                         str(root / "saves"))

    def test_a_root_typed_as_itself_keeps_its_spelling(self):
        # A link to the root is the root: saved as typed, not resolved.
        real = self.root / "real-9999998"
        (real / "pfx" / "drive_c").mkdir(parents=True)
        link = self.root / "link-9999998"
        link.symlink_to(real)
        dialog = self.build()
        dialog.prefix_edit.setText(str(link))
        with mock.patch.object(winsteam.review, "ChangeReview", StubReview):
            dialog.save()
        self.assertEqual(self.stored_config()["WINSTEAM_PREFIX_ROOT"],
                         str(link))

    def test_declining_the_review_writes_nothing(self):
        target = self.root / "moved-9999998"
        target.mkdir()
        self.write_config("WINSTEAM_WAYLAND=1\n")
        before = self.config_path.read_text()
        dialog = self.build()
        dialog.prefix_edit.setText(str(target))

        class Declined(StubReview):
            def exec(self):
                return QDialog.DialogCode.Rejected

        with mock.patch.object(winsteam.review, "ChangeReview", Declined):
            dialog.save()
        self.assertEqual(self.config_path.read_text(), before)
        self.informed.assert_not_called()

    def test_an_unusable_prefix_is_refused_outright(self):
        target = self.root / "documents-9999998"
        target.mkdir()
        (target / "Documents").mkdir()
        (target / ".bashrc").write_text("")
        dialog = self.build()
        dialog.prefix_edit.setText(str(target / "Documents" / "nope"))
        with mock.patch.object(winsteam.review, "vet_prefix",
                               lambda path: ("invalid", "cannot be used")):
            with mock.patch.object(winsteam.review, "ChangeReview", StubReview):
                dialog.save()
        self.assertEqual(StubReview.instances, [])
        self.assertEqual(self.warned.call_count, 1)
        self.assertFalse(self.config_path.exists())


class ProtonBuildTests(SettingsDialogTestCase):
    def test_without_the_updater_script_only_the_installed_build_is_offered(self):
        self.install_build("proton-cachyos-10.0")
        dialog = self.build()
        self.assertEqual(
            [dialog.proton_combo.itemData(i)
             for i in range(dialog.proton_combo.count())],
            ["proton-cachyos-10.0"],
        )
        self.assertIn("(in use)", dialog.proton_combo.itemText(0))
        self.assertEqual(dialog._proton_start, "proton-cachyos-10.0")

    def test_with_nothing_installed_the_list_is_empty_and_says_so(self):
        dialog = self.build()
        self.assertEqual(dialog.proton_combo.count(), 0)
        self.assertEqual(
            dialog.proton_note.text(), "No compatibility tool is installed yet.")
        self.assertEqual(dialog._proton_start, "")

    def test_released_builds_are_listed_after_the_one_in_use(self):
        self.install_build("proton-cachyos-10.0")
        dialog = self.build()
        dialog._populate_proton_builds(
            ["proton-cachyos-10.1", "proton-cachyos-10.0", "proton-cachyos-9.9"]
        )
        self.assertEqual(
            [dialog.proton_combo.itemData(i)
             for i in range(dialog.proton_combo.count())],
            ["proton-cachyos-10.0", "proton-cachyos-10.1", "proton-cachyos-9.9"],
        )
        self.assertIn("Switching build", dialog.proton_note.text())

    def test_builds_already_unpacked_on_disk_are_marked_as_installed(self):
        self.install_build("proton-cachyos-10.0")
        other = self.compat_dir / "proton-cachyos-9.9"
        other.mkdir()
        (other / "version").write_text("1600000000 proton-cachyos-9.9\n")
        dialog = self.build()
        dialog._populate_proton_builds(
            ["proton-cachyos-9.9", "proton-cachyos-10.1"])
        labels = [
            dialog.proton_combo.itemText(i)
            for i in range(dialog.proton_combo.count())
        ]
        self.assertIn("(installed)", labels[1])
        self.assertNotIn("(installed)", labels[2])

    def test_the_whitelist_becomes_the_offered_builds(self):
        self.releases = ["proton-cachyos-10.1", "proton-cachyos-10.0"]
        dialog = self.build()
        self.assertEqual(
            [dialog.proton_combo.itemData(i)
             for i in range(dialog.proton_combo.count())],
            ["proton-cachyos-10.1", "proton-cachyos-10.0"],
        )

    def test_an_empty_whitelist_leaves_nothing_selected(self):
        dialog = self.build()
        self.assertEqual(dialog.proton_combo.count(), 0)
        self.assertEqual(dialog._proton_start, "")

    def test_keeping_the_build_in_use_installs_nothing(self):
        self.install_build("proton-cachyos-10.0")
        dialog = self.build()
        dialog.apply_proton_choice()
        self.asked.assert_not_called()

    def test_choosing_another_build_asks_before_downloading_it(self):
        self.install_build("proton-cachyos-10.0")
        dialog = self.build()
        dialog._populate_proton_builds(["proton-cachyos-10.1"])
        dialog.proton_combo.setCurrentIndex(1)
        dialog.apply_proton_choice()
        self.assertEqual(self.asked.call_count, 1)
        self.assertIn("proton-cachyos-10.1", self.asked.call_args.args[2])


class ProtonBuildLoadingTests(SettingsDialogTestCase):
    """The release list is the whitelist on disk, read while the dialog is
    built: nothing is started and nothing is waited for."""

    def setUp(self):
        super().setUp()
        self.install_build("proton-cachyos-10.0")

    def test_the_list_is_there_when_the_dialog_opens(self):
        self.releases = ["proton-cachyos-10.1", "proton-cachyos-10.0"]
        dialog = self.build()
        self.assertEqual(
            [dialog.proton_combo.itemData(i)
             for i in range(dialog.proton_combo.count())],
            ["proton-cachyos-10.0", "proton-cachyos-10.1"],
        )
        self.assertIn("Switching build", dialog.proton_note.text())

    def test_no_whitelist_still_offers_the_installed_build(self):
        dialog = self.build()
        self.assertEqual(
            [dialog.proton_combo.itemData(i)
             for i in range(dialog.proton_combo.count())],
            ["proton-cachyos-10.0"],
        )

    def test_no_process_is_started_for_it(self):
        self.assertFalse(hasattr(dialog_module, "QProcess"))
        self.assertFalse(hasattr(dialog_module, "QTimer"))


class MaintenanceWiringTests(SettingsDialogTestCase):
    def wired(self, slot, signal):
        calls = []
        with mock.patch.object(
            dialog_module.SettingsDialog, slot,
            lambda self, *args: calls.append(slot),
        ):
            dialog = self.build()
            getattr(dialog.maintenance_section, signal).emit()
        return calls

    def test_each_maintenance_request_reaches_its_action(self):
        for slot, signal in (
            ("open_logs", "logsRequested"),
            ("regen_shortcuts", "shortcutsRequested"),
            ("select_wineland", "winelandUpdateRequested"),
            ("check_winsteam", "winsteamUpdateRequested"),
            ("reset_winsteam", "resetRequested"),
            ("backup_winsteam", "backupRequested"),
            ("restore_winsteam", "restoreRequested"),
            ("run_first_time_setup", "firstTimeSetupRequested"),
            ("remove_linux_mappings", "linuxMappingsRequested"),
        ):
            with self.subTest(slot=slot):
                self.assertEqual(self.wired(slot, signal), [slot])

    def test_the_dialog_offers_save_and_cancel(self):
        dialog = self.build()
        labels = {
            button.text().replace("&", "")
            for button in dialog.buttons.findChildren(QPushButton)
        }
        self.assertEqual(labels, {"Save", "Cancel"})


if __name__ == "__main__":
    unittest.main()
