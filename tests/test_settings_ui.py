import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from unittest import mock

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QPalette
from PyQt6.QtWidgets import (
    QApplication, QLabel, QMessageBox, QPushButton,
)

import winsteam.settings.ui as ui
from winsteam.game_env.options import ENV_CATEGORY_ORDER, OPTION_BY_PAIR
from winsteam.settings.services import GLOBAL_ENV_CHOICES
from winsteam.settings.ui import (
    DisplaySection, EnvironmentSection, GameEditorSection,
    GpuAccelerationSection, HidSection, InstallationSection, LibrarySection,
    MaintenanceSection, PrefixSection, ProtonSection, ThemeSection,
)
from winsteam.gpu import Gpu
from winsteam.ui.theme import (
    ACCENT_CHOICES, PALETTE_CHOICES, THEME_DEFAULTS, THEME_MODES,
    theme_preferences,
)


# "palette" was offered as an accent until it was retired for being a no-op
# duplicate of the palette's own accent. Configs written back then still
# carry it.
RETIRED_ACCENT = "palette"

SAREK_PAIR = "PROTON_DXVK_SAREK=1"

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
    {
        "vidpid": "0x054C/0x0CE6",
        "name": "DualSense Wireless Controller",
        "interfaces": 1,
        "kinds": [],
    },
]


def combo_values(combo):
    return [combo.itemData(i) for i in range(combo.count())]


def label_texts(widget):
    return [label.text() for label in widget.findChildren(QLabel)]


def button_named(widget, text):
    return next(
        button for button in widget.findChildren(QPushButton)
        if button.text() == text
    )


def body_widgets(section):
    out = []
    for index in range(section.body.count()):
        item = section.body.itemAt(index)
        if item.widget() is not None:
            out.append(item.widget())
    return out


class QtSectionTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])


class ThemeSectionTests(QtSectionTestCase):
    def test_empty_config_presents_the_documented_defaults(self):
        section = ThemeSection({})
        self.assertEqual(section.values(), dict(THEME_DEFAULTS))

    def test_config_missing_every_appearance_key_matches_the_theme_defaults(self):
        # A config that only holds unrelated keys must land on exactly the
        # preferences the theme engine would have derived for itself.
        section = ThemeSection({"WINSTEAM_WAYLAND": "1", "UNRELATED": "x"})
        self.assertEqual(section.values(), theme_preferences({"UNRELATED": "x"}))

    def test_values_expose_exactly_the_appearance_keys(self):
        section = ThemeSection({})
        self.assertEqual(set(section.values()), set(THEME_DEFAULTS))

    def test_every_offered_choice_round_trips_unchanged(self):
        for mode, _mode_label in THEME_MODES:
            for family, _family_label in PALETTE_CHOICES:
                for accent, _accent_label in ACCENT_CHOICES:
                    for contrast in ("0", "1"):
                        stored = {
                            "WINSTEAM_THEME_MODE": mode,
                            "WINSTEAM_THEME_PALETTE": family,
                            "WINSTEAM_THEME_ACCENT": accent,
                            "WINSTEAM_HIGH_CONTRAST": contrast,
                        }
                        with self.subTest(stored=stored):
                            self.assertEqual(ThemeSection(stored).values(), stored)

    def test_retired_accent_is_no_longer_offered(self):
        section = ThemeSection({})
        self.assertEqual(section.accent.findData(RETIRED_ACCENT), -1)

    def test_retired_accent_presents_and_saves_as_the_normalised_value(self):
        # The combo cannot show a value it no longer offers, so it has to agree
        # with the normalisation the theme engine applies to the same config
        # rather than quietly landing on whichever entry happens to be first.
        stored = {"WINSTEAM_THEME_ACCENT": RETIRED_ACCENT}
        section = ThemeSection(stored)
        expected = theme_preferences(stored)["WINSTEAM_THEME_ACCENT"]
        self.assertEqual(expected, "system")
        self.assertEqual(section.accent.currentData(), expected)
        self.assertEqual(section.values()["WINSTEAM_THEME_ACCENT"], expected)

    def test_unknown_brightness_and_palette_fall_back_to_following_the_system(self):
        section = ThemeSection({
            "WINSTEAM_THEME_MODE": "nocturne",
            "WINSTEAM_THEME_PALETTE": "solarized",
        })
        self.assertEqual(section.mode.currentData(), "system")
        self.assertEqual(section.palette.currentData(), "system")

    def test_blank_stored_values_fall_back_to_following_the_system(self):
        section = ThemeSection({
            "WINSTEAM_THEME_MODE": "",
            "WINSTEAM_THEME_PALETTE": "",
            "WINSTEAM_THEME_ACCENT": "",
            "WINSTEAM_HIGH_CONTRAST": "",
        })
        self.assertEqual(section.values(), dict(THEME_DEFAULTS))

    def test_high_contrast_only_reads_as_on_for_the_stored_flag(self):
        for stored, expected in (("1", True), ("0", False), ("yes", False)):
            with self.subTest(stored=stored):
                section = ThemeSection({"WINSTEAM_HIGH_CONTRAST": stored})
                self.assertEqual(section.high_contrast.isChecked(), expected)

    def test_each_control_announces_a_single_change(self):
        section = ThemeSection({})
        seen = []
        section.changed.connect(lambda: seen.append(section.values()))

        section.mode.setCurrentIndex(section.mode.findData("dark"))
        self.assertEqual(len(seen), 1)
        section.palette.setCurrentIndex(section.palette.findData("catppuccin"))
        self.assertEqual(len(seen), 2)
        section.accent.setCurrentIndex(section.accent.findData("teal"))
        self.assertEqual(len(seen), 3)
        section.high_contrast.setChecked(True)
        self.assertEqual(len(seen), 4)
        # Each notification must carry the state as it stands after the change,
        # so a live preview never renders a stale palette.
        self.assertEqual(seen[-1], {
            "WINSTEAM_THEME_MODE": "dark",
            "WINSTEAM_THEME_PALETTE": "catppuccin",
            "WINSTEAM_THEME_ACCENT": "teal",
            "WINSTEAM_HIGH_CONTRAST": "1",
        })

    def test_reselecting_the_same_value_announces_nothing(self):
        section = ThemeSection({"WINSTEAM_THEME_MODE": "dark"})
        seen = []
        section.changed.connect(lambda: seen.append(1))
        section.mode.setCurrentIndex(section.mode.findData("dark"))
        section.high_contrast.setChecked(section.high_contrast.isChecked())
        self.assertEqual(seen, [])


class InstallationSectionTests(QtSectionTestCase):
    def test_every_row_is_rendered_as_a_labelled_value(self):
        rows = [
            ("Proton build:", "proton-cachyos-10.0"),
            ("Compat tool:", "proton-cachyos"),
            ("Steam library:", "/home/someone/.local/share/Steam"),
            ("Windows Steam:", "installed"),
        ]
        section = InstallationSection(rows)
        texts = label_texts(section)
        for name, value in rows:
            self.assertIn(name, texts)
            self.assertIn(value, texts)

    def test_missing_install_shows_the_supplied_placeholders_verbatim(self):
        section = InstallationSection([
            ("Proton build:", "not installed"),
            ("Steam library:", "not found"),
            ("Windows Steam:", "not installed"),
        ])
        texts = label_texts(section)
        self.assertEqual(texts.count("not installed"), 2)
        self.assertIn("not found", texts)

    def test_non_string_values_are_rendered_rather_than_dropped(self):
        section = InstallationSection([("Steam library:", None)])
        self.assertIn("None", label_texts(section))

    def test_values_can_be_selected_for_copying(self):
        section = InstallationSection([("Proton build:", "proton-cachyos-10.0")])
        value = next(
            label for label in section.findChildren(QLabel)
            if label.text() == "proton-cachyos-10.0"
        )
        self.assertTrue(
            value.textInteractionFlags()
            & Qt.TextInteractionFlag.TextSelectableByMouse
        )

    def test_no_rows_still_builds(self):
        self.assertEqual(InstallationSection([]).title(), "Current installation")


class PrefixSectionTests(QtSectionTestCase):
    def test_stored_prefix_is_shown_for_editing(self):
        section = PrefixSection("/data/prefix-9999998")
        self.assertEqual(section.edit.text(), "/data/prefix-9999998")

    def test_absent_prefix_leaves_the_field_empty(self):
        section = PrefixSection("")
        self.assertEqual(section.edit.text(), "")

    def test_browse_button_asks_the_owner_to_pick_a_folder(self):
        section = PrefixSection("/data/prefix-9999998")
        seen = []
        section.browseRequested.connect(lambda: seen.append(1))
        button_named(section, "Browse…").click()
        self.assertEqual(seen, [1])

    def test_status_starts_empty_and_then_reports_what_was_found(self):
        section = PrefixSection("/data/prefix-9999998")
        self.assertEqual(section.note.text(), "")
        section.set_status("Windows Steam client found here.")
        self.assertEqual(section.note.text(), "Windows Steam client found here.")
        section.set_status("that path is not a directory",
                           QPalette.ColorRole.WindowText)
        self.assertEqual(section.note.text(), "that path is not a directory")


class ProtonSectionTests(QtSectionTestCase):
    def test_build_list_starts_empty_while_it_is_still_being_read(self):
        section = ProtonSection()
        self.assertEqual(section.combo.count(), 0)
        self.assertEqual(section.note.text(), "Reading installed build…")


class LibrarySectionTests(QtSectionTestCase):
    def test_folder_list_starts_empty(self):
        section = LibrarySection()
        self.assertEqual(section.list.count(), 0)
        self.assertEqual(section.note.text(), "")

    def test_buttons_ask_the_owner_to_add_and_remove(self):
        section = LibrarySection()
        added, removed = [], []
        section.addRequested.connect(lambda: added.append(1))
        section.removeRequested.connect(lambda: removed.append(1))
        button_named(section, "Add folder…").click()
        button_named(section, "Remove selected").click()
        self.assertEqual((added, removed), ([1], [1]))


class EnvironmentSectionTests(QtSectionTestCase):
    CHOICES = [
        ("MANGOHUD=1", "frame overlay"),
        ("PROTON_NO_ESYNC=1", "disable esync"),
        ("PROTON_LOG=1", "write a proton log"),
    ]

    def checked_pairs(self, section):
        return [box.property("pair") for box in section.boxes if box.isChecked()]

    def test_every_choice_becomes_a_checkbox_carrying_its_pair(self):
        section = EnvironmentSection(self.CHOICES, [])
        self.assertEqual(
            [box.property("pair") for box in section.boxes],
            [pair for pair, _blurb in self.CHOICES],
        )
        self.assertEqual(self.checked_pairs(section), [])

    def test_stored_selection_is_restored(self):
        section = EnvironmentSection(self.CHOICES, ["PROTON_LOG=1", "MANGOHUD=1"])
        self.assertEqual(
            sorted(self.checked_pairs(section)),
            ["MANGOHUD=1", "PROTON_LOG=1"],
        )

    def test_no_choices_at_all_still_builds(self):
        section = EnvironmentSection([], [])
        self.assertEqual(section.boxes, [])
        self.assertEqual(section.extra.toPlainText(), "")

    def test_unrecognised_entries_survive_as_free_text(self):
        # An entry this build does not offer as a checkbox is still the user's
        # setting, so it has to remain visible and editable instead of being
        # dropped on the floor.
        section = EnvironmentSection(
            self.CHOICES, ["MANGOHUD=1", "MY_VAR=7", "OTHER=x"]
        )
        self.assertEqual(
            section.extra.toPlainText().splitlines(), ["MY_VAR=7", "OTHER=x"]
        )
        self.assertEqual(self.checked_pairs(section), ["MANGOHUD=1"])

    def test_free_text_is_switched_on_when_entries_need_it(self):
        section = EnvironmentSection(
            self.CHOICES, ["MY_VAR=7"], allow_custom=False
        )
        self.assertTrue(section.allow_custom.isChecked())
        self.assertTrue(section.extra.isVisibleTo(section))

    def test_free_text_stays_hidden_when_it_is_not_wanted(self):
        section = EnvironmentSection(self.CHOICES, ["MANGOHUD=1"], allow_custom=False)
        self.assertFalse(section.allow_custom.isChecked())
        self.assertFalse(section.extra.isVisibleTo(section))
        self.assertFalse(section.extra_label.isVisibleTo(section))

    def test_toggling_free_text_reveals_and_hides_the_editor(self):
        section = EnvironmentSection(self.CHOICES, [], allow_custom=False)
        section.allow_custom.setChecked(True)
        self.assertTrue(section.extra.isVisibleTo(section))
        self.assertTrue(section.extra_label.isVisibleTo(section))
        section.allow_custom.setChecked(False)
        self.assertFalse(section.extra.isVisibleTo(section))

    def test_turning_free_text_off_asks_before_discarding_the_entries(self):
        section = EnvironmentSection(self.CHOICES, ["MY_VAR=7"],
                                     allow_custom=True)
        with mock.patch.object(
            QMessageBox, "question",
            return_value=QMessageBox.StandardButton.Cancel,
        ) as asked:
            section.allow_custom.setChecked(False)

        self.assertTrue(asked.called)
        self.assertIn("MY_VAR=7", asked.call_args.args[2])
        self.assertTrue(section.allow_custom.isChecked())
        self.assertEqual(section.extra.toPlainText(), "MY_VAR=7")
        self.assertTrue(section.extra.isVisibleTo(section))

    def test_agreeing_to_discard_them_actually_discards_them(self):
        section = EnvironmentSection(self.CHOICES, ["MY_VAR=7"],
                                     allow_custom=True)
        with mock.patch.object(
            QMessageBox, "question",
            return_value=QMessageBox.StandardButton.Discard,
        ):
            section.allow_custom.setChecked(False)

        self.assertFalse(section.allow_custom.isChecked())
        self.assertEqual(section.extra.toPlainText(), "")

    def test_turning_it_off_with_nothing_typed_asks_nothing(self):
        section = EnvironmentSection(self.CHOICES, [], allow_custom=False)
        section.allow_custom.setChecked(True)

        with mock.patch.object(
            QMessageBox, "question",
            side_effect=AssertionError("asked anyway"),
        ):
            section.allow_custom.setChecked(False)

        self.assertFalse(section.allow_custom.isChecked())

    def test_unsupported_toggle_reflects_what_was_stored(self):
        shown = EnvironmentSection(self.CHOICES, [], show_unsupported=True)
        hidden = EnvironmentSection(self.CHOICES, [], show_unsupported=False)
        self.assertTrue(shown.show_unsupported.isChecked())
        self.assertFalse(hidden.show_unsupported.isChecked())

    def test_choices_are_grouped_under_their_catalogue_category(self):
        section = EnvironmentSection(self.CHOICES, [])
        expected = {OPTION_BY_PAIR[pair].category for pair, _blurb in self.CHOICES}
        self.assertEqual(set(section.category_labels), expected)

    def test_headings_follow_the_catalogue_order(self):
        choices = [
            (OPTION_BY_PAIR["PROTON_LOG=1"].pair, "log"),
            (OPTION_BY_PAIR["MANGOHUD=1"].pair, "overlay"),
            (OPTION_BY_PAIR["PROTON_NO_ESYNC=1"].pair, "esync"),
        ]
        section = EnvironmentSection(choices, [])
        widgets = body_widgets(section)
        headings = [
            widget for widget in widgets
            if widget in section.category_labels.values()
        ]
        shown = [heading.text() for heading in headings]
        self.assertEqual(
            shown, [c for c in ENV_CATEGORY_ORDER if c in shown]
        )

    def test_empty_categories_get_no_heading(self):
        section = EnvironmentSection([("MANGOHUD=1", "overlay")], [])
        self.assertEqual(list(section.category_labels), ["Monitoring"])

    def test_unknown_pairs_are_grouped_as_compatibility(self):
        section = EnvironmentSection([("MY_VAR=7", "custom")], [])
        self.assertEqual(list(section.category_labels), ["Compatibility"])

    def test_loading_a_stored_sarek_choice_does_not_warn(self):
        with mock.patch.object(QMessageBox, "warning") as warned:
            EnvironmentSection([(SAREK_PAIR, "legacy GPUs")], [SAREK_PAIR])
        warned.assert_not_called()

    def test_turning_sarek_on_warns_once_and_turning_it_off_does_not(self):
        section = EnvironmentSection([(SAREK_PAIR, "legacy GPUs")], [])
        box = section.boxes[0]
        with mock.patch.object(QMessageBox, "warning") as warned:
            box.setChecked(True)
            self.assertEqual(warned.call_count, 1)
            self.assertIn("anti-cheat", warned.call_args.args[-1])
            box.setChecked(False)
            self.assertEqual(warned.call_count, 1)

    def test_other_choices_do_not_warn(self):
        section = EnvironmentSection(self.CHOICES, [])
        with mock.patch.object(QMessageBox, "warning") as warned:
            for box in section.boxes:
                box.setChecked(True)
        warned.assert_not_called()


class DisplaySectionTests(QtSectionTestCase):
    def test_wayland_toggle_reflects_what_was_stored(self):
        enabled = DisplaySection({"WINSTEAM_WAYLAND": "1"})
        disabled = DisplaySection({"WINSTEAM_WAYLAND": "0"})
        self.assertTrue(enabled.wayland.isChecked())
        self.assertFalse(disabled.wayland.isChecked())
        unset = DisplaySection({})
        self.assertTrue(unset.wayland.isChecked())

    def test_its_values_are_the_wayland_key(self):
        section = DisplaySection({"WINSTEAM_WAYLAND": "1"})
        self.assertEqual(section.values(), {"WINSTEAM_WAYLAND": "1"})
        section.wayland.setChecked(False)
        self.assertEqual(section.values(), {"WINSTEAM_WAYLAND": "0"})


class GameEditorSectionTests(QtSectionTestCase):
    def test_defaults_show_artwork_and_hide_advanced_renderers(self):
        section = GameEditorSection({})
        self.assertTrue(section.show_banner.isChecked())
        self.assertFalse(section.show_other_renderers.isChecked())

    def test_stored_choices_are_restored(self):
        section = GameEditorSection({
            "WINSTEAM_SHOW_GAME_BANNER": "0",
            "WINSTEAM_SHOW_OTHER_RENDERER_OPTIONS": "1",
        })
        self.assertFalse(section.show_banner.isChecked())
        self.assertTrue(section.show_other_renderers.isChecked())

    def test_its_values_are_its_two_keys(self):
        section = GameEditorSection({})
        self.assertEqual(section.values(), {
            "WINSTEAM_SHOW_GAME_BANNER": "1",
            "WINSTEAM_SHOW_OTHER_RENDERER_OPTIONS": "0",
        })
        section.show_banner.setChecked(False)
        section.show_other_renderers.setChecked(True)
        self.assertEqual(section.values(), {
            "WINSTEAM_SHOW_GAME_BANNER": "0",
            "WINSTEAM_SHOW_OTHER_RENDERER_OPTIONS": "1",
        })


class EnvironmentValuesTests(QtSectionTestCase):
    CHOICES = [("MANGOHUD=1", "overlay"), ("PROTON_LOG=1", "log")]

    def section(self, custom):
        section = EnvironmentSection(self.CHOICES, ["MANGOHUD=1"],
                                     allow_custom=True)
        section.extra.setPlainText(custom)
        return section

    def test_checked_boxes_then_usable_custom_lines_make_the_environment(self):
        section = self.section("MY_VAR=7\nFOO=a b")

        self.assertEqual(section.values(), {
            "WINSTEAM_GLOBAL_ENV": "MANGOHUD=1 MY_VAR=7",
            "WINSTEAM_ALLOW_CUSTOM_ENV": "1",
            "WINSTEAM_SHOW_UNSUPPORTED_ENV": "0",
        })
        self.assertEqual(section.rejected_lines(), ["FOO=a b"])

    def test_every_line_that_is_not_an_assignment_is_rejected(self):
        section = self.section("  OTHER=x  \njust a note\n\n=7\nA=1 B=2")

        self.assertEqual(section.rejected_lines(), ["just a note", "=7"])
        self.assertEqual(section.values()["WINSTEAM_GLOBAL_ENV"],
                         "MANGOHUD=1 OTHER=x A=1 B=2")

    def test_a_pair_given_twice_is_kept_once(self):
        section = self.section("MANGOHUD=1\nMY_VAR=7\nMY_VAR=7")

        self.assertEqual(section.values()["WINSTEAM_GLOBAL_ENV"],
                         "MANGOHUD=1 MY_VAR=7")

    def test_custom_lines_count_only_while_custom_entries_are_allowed(self):
        section = EnvironmentSection(self.CHOICES, [], allow_custom=False,
                                     show_unsupported=True)
        section.extra.setPlainText("MY_VAR=7\njust a note")

        self.assertEqual(section.values(), {
            "WINSTEAM_GLOBAL_ENV": "",
            "WINSTEAM_ALLOW_CUSTOM_ENV": "0",
            "WINSTEAM_SHOW_UNSUPPORTED_ENV": "1",
        })
        self.assertEqual(section.rejected_lines(), [])


class GpuAccelerationSectionTests(QtSectionTestCase):
    def test_an_unavailable_section_greys_out_but_still_shows_the_choice(self):
        section = GpuAccelerationSection(
            GPU_DEVICES, enabled=True, selected="0000:02:00.0",
            unavailable="Unavailable with this Proton build.",
        )
        self.assertTrue(section.acceleration.isChecked())
        self.assertFalse(section.acceleration.isEnabled())
        self.assertFalse(section.gpu.isEnabled())
        self.assertEqual(section.unavailable_note.text(),
                         "Unavailable with this Proton build.")
        self.assertEqual(section.stored_selector(), "0000:02:00.0")

    def test_the_frame_limit_starts_at_120(self):
        # On by default.
        section = GpuAccelerationSection(GPU_DEVICES, enabled=True, selected="")
        self.assertEqual(section.frame_limit.currentData(), "120")
        self.assertEqual([section.frame_limit.itemData(i)
                          for i in range(section.frame_limit.count())],
                         ["120", "60", "0"])

    def test_the_saved_frame_limit_is_shown(self):
        for saved, shown in (("60", "60"), ("0", "0"), ("off", "0"), ("", "120")):
            with self.subTest(saved=saved):
                section = GpuAccelerationSection(GPU_DEVICES, enabled=True,
                                                 selected="", frame_limit=saved)
                self.assertEqual(section.frame_limit.currentData(), shown)

    def test_a_frame_limit_written_by_hand_is_kept(self):
        section = GpuAccelerationSection(GPU_DEVICES, enabled=True, selected="",
                                         frame_limit="90")
        self.assertEqual(section.frame_limit.currentData(), "90")
        self.assertEqual(section.frame_limit.currentText(), "90 frames a second")

    def test_the_frame_limit_follows_the_switch(self):
        section = GpuAccelerationSection(GPU_DEVICES, enabled=True, selected="")
        self.assertTrue(section.frame_limit.isEnabled())
        section.acceleration.setChecked(False)
        self.assertFalse(section.frame_limit.isEnabled())
        unavailable = GpuAccelerationSection(GPU_DEVICES, enabled=True, selected="",
                                             unavailable="Unavailable.")
        self.assertFalse(unavailable.frame_limit.isEnabled())

    def test_the_note_has_no_rule_of_its_own_for_big_picture(self):
        # Big Picture follows desktop mode's rules.
        section = GpuAccelerationSection(GPU_DEVICES, enabled=True, selected="")
        self.assertNotIn("Big Picture", section.note.text())
        self.assertTrue(section.note.text().endswith("before it starts."))

    def test_a_gpu_off_the_display_is_selectable_and_says_what_happens(self):
        off_display = GPU_DEVICES[0].pci_slot
        section = GpuAccelerationSection(
            GPU_DEVICES, enabled=True, selected=off_display,
            cross_gpu=lambda selector: (
                "display" if selector == off_display else ""),
        )
        # Not greyed out: it is a property of the card, and another card
        # can be picked.
        self.assertTrue(section.acceleration.isEnabled())
        self.assertTrue(section.gpu.isEnabled())
        self.assertIn("uses CPU rendering while it is selected",
                      section.cross_note.text())
        self.assertIn(section.gpu.currentText(), section.cross_note.text())
        self.assertFalse(section.cross_note.isHidden())

        # The note follows the picker and the toggle.
        section.gpu.setCurrentIndex(1)
        self.assertEqual(section.cross_note.text(), "")
        self.assertTrue(section.cross_note.isHidden())
        section.gpu.setCurrentIndex(0)
        self.assertFalse(section.cross_note.isHidden())
        section.acceleration.setChecked(False)
        self.assertTrue(section.cross_note.isHidden())

    def test_a_bridged_gpu_is_used_and_says_it_is_not_native(self):
        # The warning for "works, but not natively": acceleration is in
        # effect on a card the desktop is not shown on, through the payload.
        off_display = GPU_DEVICES[0].pci_slot
        section = GpuAccelerationSection(
            GPU_DEVICES, enabled=True, selected=off_display,
            cross_gpu=lambda selector: (
                "bridged" if selector == off_display else ""),
        )
        note = section.cross_note.text()
        self.assertFalse(section.cross_note.isHidden())
        self.assertIn("Used, but not natively", note)
        self.assertIn("system memory", note)
        self.assertNotIn("CPU rendering", note)

        section.gpu.setCurrentIndex(1)
        self.assertTrue(section.cross_note.isHidden())

    def test_a_gpu_the_flatpak_overrides_pin_away_from_says_so(self):
        section = GpuAccelerationSection(
            GPU_DEVICES, enabled=True, selected=GPU_DEVICES[1].pci_slot,
            cross_gpu=lambda _selector: "sandbox",
        )
        self.assertIn("Flatpak overrides pin rendering to a different "
                      "graphics processor", section.cross_note.text())
        # Sending someone to the display GPU would not help here.
        self.assertNotIn("(display) to use", section.cross_note.text())
        self.assertFalse(section.cross_note.isHidden())

    def test_without_the_question_there_is_no_such_note(self):
        section = GpuAccelerationSection(GPU_DEVICES, enabled=True, selected="")
        self.assertEqual(section.cross_note.text(), "")
        self.assertTrue(section.cross_note.isHidden())

    def test_an_available_section_has_no_unavailable_note(self):
        section = GpuAccelerationSection(GPU_DEVICES, enabled=True, selected="")
        self.assertIsNone(section.unavailable_note)
        self.assertTrue(section.acceleration.isEnabled())
        self.assertTrue(section.gpu.isEnabled())

    def test_no_detected_gpu_offers_nothing_selectable(self):
        section = GpuAccelerationSection([], enabled=False, selected="")
        self.assertEqual(section.gpu.currentText(), "No GPU detected")
        self.assertEqual(section.selector(), "")

    def test_saved_gpu_that_is_not_present_is_reported_as_unavailable(self):
        # Reporting an absent card as some other card would silently move the
        # Steam interface onto hardware the user never picked.
        section = GpuAccelerationSection(
            GPU_DEVICES, enabled=True, selected="0000:09:00.0",
            display_card="card1",
        )
        self.assertIn("unavailable", section.gpu.currentText())
        self.assertIn("0000:09:00.0", section.gpu.currentText())
        self.assertEqual(section.selector(), "")
        # The card may only be unplugged, so what a save writes keeps it.
        self.assertEqual(section.stored_selector(), "0000:09:00.0")

    def test_saved_gpu_is_reported_as_unavailable_when_nothing_is_detected(self):
        section = GpuAccelerationSection(
            [], enabled=True, selected="0000:09:00.0"
        )
        self.assertIn("unavailable", section.gpu.currentText())
        self.assertEqual(section.selector(), "")
        self.assertEqual(section.stored_selector(), "0000:09:00.0")

    def test_every_stored_spelling_of_a_card_resolves_to_one_selector(self):
        for stored in ("card1", "10de:2222", "0000:02:00.0", "0000:02:00.0"):
            with self.subTest(stored=stored):
                section = GpuAccelerationSection(
                    GPU_DEVICES, enabled=True, selected=stored,
                    display_card="card1",
                )
                self.assertEqual(section.selector(), "0000:02:00.0")

    def test_stored_spellings_are_matched_case_insensitively(self):
        section = GpuAccelerationSection(
            GPU_DEVICES, enabled=True, selected="  10DE:2222 ",
            display_card="card1",
        )
        self.assertEqual(section.selector(), "0000:02:00.0")

    def test_a_stored_vendor_resolves_to_that_vendor_only(self):
        section = GpuAccelerationSection(
            GPU_DEVICES, enabled=True, selected="nvidia", display_card="card0",
        )
        self.assertEqual(section.selector(), "0000:02:00.0")

    def test_an_ambiguous_vendor_prefers_the_card_driving_the_display(self):
        from dataclasses import replace
        devices = [
            replace(GPU_DEVICES[0], card="card0", vendor="amd",
                    pci_slot="0000:01:00.0"),
            replace(GPU_DEVICES[0], card="card1", vendor="amd",
                    pci_slot="0000:03:00.0"),
        ]
        section = GpuAccelerationSection(
            devices, enabled=True, selected="amd", display_card="card1",
        )
        self.assertEqual(section.selector(), "0000:03:00.0")

    def test_devices_are_offered_in_the_order_they_were_detected(self):
        section = GpuAccelerationSection(GPU_DEVICES, enabled=True, selected="")
        self.assertEqual(
            combo_values(section.gpu), ["0000:01:00.0", "0000:02:00.0"]
        )

    def test_display_and_boot_cards_are_labelled(self):
        section = GpuAccelerationSection(
            GPU_DEVICES, enabled=True, selected="", display_card="card1",
        )
        self.assertNotIn("display", section.gpu.itemText(0))
        self.assertIn("display", section.gpu.itemText(1))
        self.assertIn("boot", section.gpu.itemText(1))

    def test_a_device_without_a_slot_falls_back_to_a_usable_selector(self):
        section = GpuAccelerationSection(
            [Gpu(card= "card0", vendor= "amd", pci_id= "1002:1111")],
            enabled=True, selected="",
        )
        self.assertEqual(section.selector(), "1002:1111")

    def test_the_picker_follows_the_acceleration_toggle(self):
        section = GpuAccelerationSection(GPU_DEVICES, enabled=False, selected="")
        self.assertFalse(section.gpu.isEnabled())
        section.acceleration.setChecked(True)
        self.assertTrue(section.gpu.isEnabled())
        section.acceleration.setChecked(False)
        self.assertFalse(section.gpu.isEnabled())

    def test_acceleration_starts_from_what_was_stored(self):
        enabled = GpuAccelerationSection(GPU_DEVICES, enabled=True, selected="")
        disabled = GpuAccelerationSection(GPU_DEVICES, enabled=False, selected="")
        self.assertTrue(enabled.acceleration.isChecked())
        self.assertFalse(disabled.acceleration.isChecked())


class GpuAccelerationValuesTests(QtSectionTestCase):
    def test_its_values_are_what_the_controls_show(self):
        section = GpuAccelerationSection(GPU_DEVICES, enabled=True,
                                         selected="0000:02:00.0",
                                         frame_limit="60")
        self.assertEqual(section.values(), {
            "WINSTEAM_CEF_MODE": "gpu",
            "WINSTEAM_CEF_GPU": "0000:02:00.0",
            "WINSTEAM_CEF_FRAME_LIMIT": "60",
        })
        section.acceleration.setChecked(False)
        self.assertEqual(section.values()["WINSTEAM_CEF_MODE"], "software")

    def test_an_unavailable_section_gives_back_what_it_was_built_with(self):
        # Nothing in it could be changed, so nothing in it is rewritten: not
        # a GPU the picker cannot show, and not a frame limit written as off.
        section = GpuAccelerationSection(GPU_DEVICES, enabled=True,
                                         selected="card7", frame_limit="off",
                                         unavailable="no payload")
        section.frame_limit.setCurrentIndex(section.frame_limit.findData("120"))
        self.assertEqual(section.values(), {
            "WINSTEAM_CEF_MODE": "gpu",
            "WINSTEAM_CEF_GPU": "card7",
            "WINSTEAM_CEF_FRAME_LIMIT": "off",
        })
        off = GpuAccelerationSection(GPU_DEVICES, enabled=False, selected="",
                                     unavailable="no payload")
        self.assertEqual(off.values()["WINSTEAM_CEF_MODE"], "software")


class HidSectionTests(QtSectionTestCase):
    def test_nothing_plugged_in_and_nothing_stored_selects_nothing(self):
        section = HidSection([], set())
        self.assertEqual(section.list.count(), 0)
        self.assertFalse(section.every.isChecked())
        self.assertEqual(section.values()["WINSTEAM_HIDRAW"], "")

    def test_every_detected_device_is_listed_unchecked_by_default(self):
        section = HidSection(HID_DEVICES, set())
        self.assertEqual(section.list.count(), 2)
        for index in range(section.list.count()):
            self.assertEqual(
                section.list.item(index).checkState(), Qt.CheckState.Unchecked
            )
        self.assertEqual(section.values()["WINSTEAM_HIDRAW"], "")

    def test_stored_devices_round_trip(self):
        stored = {"0x28DE/0x1205"}
        section = HidSection(HID_DEVICES, stored)
        self.assertEqual(section.values()["WINSTEAM_HIDRAW"], "0x28DE/0x1205")
        self.assertEqual(section.manual.text(), "")

    def test_all_stored_devices_round_trip(self):
        stored = {"0x28DE/0x1205", "0x054C/0x0CE6"}
        section = HidSection(HID_DEVICES, stored)
        self.assertEqual(set(section.values()["WINSTEAM_HIDRAW"].split(",")), stored)

    def test_the_catch_all_marker_round_trips_on_its_own(self):
        section = HidSection(HID_DEVICES, {"1"})
        self.assertTrue(section.every.isChecked())
        self.assertEqual(section.manual.text(), "")
        self.assertEqual(section.values()["WINSTEAM_HIDRAW"], "1")

    def test_devices_that_are_not_plugged_in_are_kept_as_free_text(self):
        # An unplugged controller is still a stored preference; losing it
        # because it was absent when settings were opened would be a silent
        # downgrade.
        section = HidSection(HID_DEVICES, {"0xAAAA/0xBBBB"})
        self.assertEqual(section.manual.text(), "0xAAAA/0xBBBB")
        self.assertEqual(section.values()["WINSTEAM_HIDRAW"], "0xAAAA/0xBBBB")

    def test_free_text_survives_when_nothing_is_detected_at_all(self):
        section = HidSection([], {"0xAAAA/0xBBBB", "0xCCCC/0xDDDD"})
        self.assertEqual(
            set(section.values()["WINSTEAM_HIDRAW"].split(",")), {"0xAAAA/0xBBBB", "0xCCCC/0xDDDD"}
        )

    def test_checked_devices_and_free_text_are_combined_without_duplicates(self):
        section = HidSection(HID_DEVICES, {"0x28DE/0x1205"})
        section.manual.setText("0x28DE/0x1205, 0xAAAA/0xBBBB ,")
        self.assertEqual(section.values()["WINSTEAM_HIDRAW"], "0x28DE/0x1205,0xAAAA/0xBBBB")

    def test_the_catch_all_replaces_individual_choices(self):
        section = HidSection(HID_DEVICES, {"0x28DE/0x1205"})
        section.every.setChecked(True)
        self.assertEqual(section.values()["WINSTEAM_HIDRAW"], "1")

    def test_checking_and_clearing_a_device_changes_what_is_reported(self):
        section = HidSection(HID_DEVICES, set())
        section.list.item(1).setCheckState(Qt.CheckState.Checked)
        self.assertEqual(section.values()["WINSTEAM_HIDRAW"], "0x054C/0x0CE6")
        section.list.item(1).setCheckState(Qt.CheckState.Unchecked)
        self.assertEqual(section.values()["WINSTEAM_HIDRAW"], "")

    def test_rows_describe_the_device_and_pluralise_its_interfaces(self):
        section = HidSection(HID_DEVICES, set())
        first = section.list.item(0).text()
        second = section.list.item(1).text()
        self.assertIn("0x28DE/0x1205", first)
        self.assertIn("Steam Controller", first)
        self.assertIn("3 interfaces", first)
        self.assertIn("gamepad", first)
        self.assertIn("1 interface]", second)

    def test_the_description_says_nothing_needs_ticking_for_steam_input(self):
        # It used to say leaving everything unchecked is correct for most
        # setups, and then that a Steam Controller needs its row ticked;
        # either left a Steam Controller owner to find the setting first.
        section = HidSection([], set())
        text = section.description.text()
        self.assertIn("passed to it automatically", text)
        self.assertIn("Steam Input", text)
        self.assertIn("hid-steam", text)
        self.assertNotIn("needs its row ticked", text)
        self.assertNotIn("correct for most setups", text)

    def test_the_description_says_what_is_not_passed_and_where_firmware_goes(self):
        """A Steam controller the kernel's driver does not know yet is an
        ordinary row, and nothing names a product, so the text says to tick
        it. Windows Steam offers a firmware update it cannot finish."""
        section = HidSection([], set())
        text = section.description.text()

        self.assertIn("A Steam controller that driver does not know yet "
                      "(a newer model on an older kernel) is not passed "
                      "automatically: tick its row.", text)
        self.assertIn("Update a controller's firmware from the Linux Steam "
                      "client: Windows Steam offers the update but cannot "
                      "finish it.", text)

    def test_steam_input_rows_come_first_and_the_rest_keep_their_order(self):
        """With eight rows and the puck's seventh, it was out of view
        until the list was scrolled."""
        others = [{"vidpid": f"0x1234/0x000{i}", "name": f"Device {i}",
                   "interfaces": 1, "kinds": []} for i in range(6)]
        second = dict(self.PAD, vidpid="0xABCD/0x1002", name="Other Pad")
        devices = others[:3] + [self.PAD] + others[3:] + [second]

        section = HidSection(devices, set())

        shown = [section.list.item(i).data(Qt.ItemDataRole.UserRole)
                 for i in range(section.list.count())]
        self.assertEqual(shown, ["0xABCD/0x1001", "0xABCD/0x1002"]
                         + [d["vidpid"] for d in others])
        self.assertEqual(sorted(section._labels), [0, 1])
        for index in (0, 1):
            self.assertIn(HidSection.AUTO_HINT, section.list.item(index).text())
        # What a save writes is still the user's own ticks only.
        section.list.item(2).setCheckState(Qt.CheckState.Checked)
        self.assertEqual(section.values()["WINSTEAM_HIDRAW"], "0x1234/0x0000")

    # A made-up device: the mark comes from winsteam.hid saying the Steam
    # driver handles it, and a test with a real controller's ids would pass
    # against a product list too.
    PAD = {"vidpid": "0xABCD/0x1001", "name": "Some Pad", "interfaces": 9,
           "kinds": ["mouse"], "steam_input": True}

    def steam_row(self, section):
        return section.list.item(0)

    def test_automatic_is_on_unless_the_config_says_otherwise(self):
        on = HidSection([], set())
        self.assertTrue(on.auto.isChecked())
        self.assertEqual(on.values()["WINSTEAM_HIDRAW_AUTO"], "1")
        off = HidSection([], set(), auto=False)
        self.assertFalse(off.auto.isChecked())
        self.assertEqual(off.values()["WINSTEAM_HIDRAW_AUTO"], "0")

    def test_a_steam_input_row_is_shown_ticked_and_locked(self):
        section = HidSection([self.PAD] + HID_DEVICES, set())
        row = self.steam_row(section)

        self.assertIn(HidSection.AUTO_HINT, row.text())
        self.assertEqual(row.checkState(), Qt.CheckState.Checked)
        self.assertFalse(row.flags() & Qt.ItemFlag.ItemIsEnabled)
        self.assertFalse(row.flags() & Qt.ItemFlag.ItemIsUserCheckable)
        self.assertEqual(row.data(Qt.ItemDataRole.UserRole), "0xABCD/0x1001")
        # Shown ticked, and still not written into the user's own list.
        self.assertEqual(section.values()["WINSTEAM_HIDRAW"], "")

    def test_only_what_the_driver_handles_carries_the_mark(self):
        # 0x28DE/0x1205 in HID_DEVICES is a Valve product, and without the
        # driver's word for it the row says nothing about Steam Input.
        section = HidSection([self.PAD] + HID_DEVICES, set())
        for index in range(1, section.list.count()):
            row = section.list.item(index)
            self.assertNotIn("Steam Input", row.text())
            self.assertTrue(row.flags() & Qt.ItemFlag.ItemIsUserCheckable)
            self.assertEqual(row.checkState(), Qt.CheckState.Unchecked)

    def test_switched_off_the_row_becomes_an_ordinary_unticked_one(self):
        section = HidSection([self.PAD], set(), auto=False)
        row = self.steam_row(section)

        self.assertIn(HidSection.MANUAL_HINT, row.text())
        self.assertNotIn(HidSection.AUTO_HINT, row.text())
        self.assertEqual(row.checkState(), Qt.CheckState.Unchecked)
        self.assertTrue(row.flags() & Qt.ItemFlag.ItemIsEnabled)
        self.assertTrue(row.flags() & Qt.ItemFlag.ItemIsUserCheckable)
        self.assertEqual(section.values()["WINSTEAM_HIDRAW"], "")

        row.setCheckState(Qt.CheckState.Checked)
        self.assertEqual(section.values()["WINSTEAM_HIDRAW"], "0xABCD/0x1001")

    def test_toggling_the_switch_relabels_and_relocks_the_row(self):
        section = HidSection([self.PAD], set())
        row = self.steam_row(section)

        section.auto.setChecked(False)
        self.assertIn(HidSection.MANUAL_HINT, row.text())
        self.assertEqual(row.checkState(), Qt.CheckState.Unchecked)

        section.auto.setChecked(True)
        self.assertIn(HidSection.AUTO_HINT, row.text())
        self.assertEqual(row.checkState(), Qt.CheckState.Checked)
        self.assertFalse(row.flags() & Qt.ItemFlag.ItemIsEnabled)
        self.assertEqual(section.values()["WINSTEAM_HIDRAW"], "")

    def test_the_users_own_tick_survives_under_the_automatic_one(self):
        section = HidSection([self.PAD], {"0xABCD/0x1001"})
        self.assertEqual(section.values()["WINSTEAM_HIDRAW"], "0xABCD/0x1001")

        section.auto.setChecked(False)
        row = self.steam_row(section)
        self.assertEqual(row.checkState(), Qt.CheckState.Checked)

        row.setCheckState(Qt.CheckState.Unchecked)
        section.auto.setChecked(True)
        self.assertEqual(row.checkState(), Qt.CheckState.Checked)
        self.assertEqual(section.values()["WINSTEAM_HIDRAW"], "")

    def test_every_device_still_wins_over_everything(self):
        section = HidSection([self.PAD], set())
        section.every.setChecked(True)
        self.assertEqual(section.values()["WINSTEAM_HIDRAW"], "1")

    def test_rows_carry_the_device_id_rather_than_their_label(self):
        section = HidSection(HID_DEVICES, set())
        self.assertEqual(
            [
                section.list.item(i).data(Qt.ItemDataRole.UserRole)
                for i in range(section.list.count())
            ],
            ["0x28DE/0x1205", "0x054C/0x0CE6"],
        )


class MaintenanceSectionTests(QtSectionTestCase):
    def test_each_button_asks_for_its_own_action(self):
        section = MaintenanceSection()
        seen = []
        for name in (
            "logsRequested", "shortcutsRequested", "winelandUpdateRequested",
            "winsteamUpdateRequested", "resetRequested", "backupRequested",
            "restoreRequested", "firstTimeSetupRequested",
            "linuxMappingsRequested",
        ):
            getattr(section, name).connect(
                lambda name=name: seen.append(name)
            )
        for text, expected in (
            ("View logs", "logsRequested"),
            ("Regenerate desktop shortcuts", "shortcutsRequested"),
            ("Select Wineland version", "winelandUpdateRequested"),
            ("Check for WinSteam updates", "winsteamUpdateRequested"),
            ("Run first-time setup…", "firstTimeSetupRequested"),
            ("Back up WinSteam data…", "backupRequested"),
            ("Restore from backup…", "restoreRequested"),
            ("Reset WinSteam…", "resetRequested"),
            ("Remove WinSteam's Proton mappings", "linuxMappingsRequested"),
        ):
            del seen[:]
            button_named(section, text).click()
            self.assertEqual(seen, [expected])


class SectionSurfaceTests(QtSectionTestCase):
    def test_every_section_is_a_titled_settings_section(self):
        sections = [
            ThemeSection({}),
            InstallationSection([]),
            PrefixSection(""),
            ProtonSection(),
            LibrarySection(),
            EnvironmentSection([], []),
            DisplaySection({}),
            GameEditorSection({}),
            GpuAccelerationSection([], enabled=False, selected=""),
            HidSection([], set()),
            MaintenanceSection(),
        ]
        for section in sections:
            with self.subTest(section=type(section).__name__):
                self.assertIsInstance(section, ui.SettingsSection)
                self.assertTrue(section.title())


if __name__ == "__main__":
    unittest.main()


class GlobalValuedOptionTests(QtSectionTestCase):
    """A version pin in the global environment has to survive a round trip.

    The dialog saves whatever each checkbox carries as its "pair" property, so
    the field has to write into that property rather than sit beside it.
    """

    PAIR = "PROTON_USE_OPTISCALER=1"

    def _section(self, current):
        return EnvironmentSection(GLOBAL_ENV_CHOICES, current)

    def _checked(self, section):
        return [box.property("pair") for box in section.boxes if box.isChecked()]

    def test_a_stored_pin_is_saved_back_unchanged_without_being_touched(self):
        section = self._section(["PROTON_USE_OPTISCALER=0.9.4"])

        self.assertEqual(self._checked(section), ["PROTON_USE_OPTISCALER=0.9.4"])
        self.assertEqual(section.value_fields[self.PAIR].text(), "0.9.4")
        self.assertEqual(section.extra.toPlainText(), "")

    def test_editing_the_field_rewrites_what_the_dialog_will_save(self):
        section = self._section(["PROTON_USE_OPTISCALER=0.9.4"])

        section.value_fields[self.PAIR].setText("0.9.5")

        self.assertEqual(self._checked(section), ["PROTON_USE_OPTISCALER=0.9.5"])

    def test_an_emptied_field_falls_back_to_the_plain_switch(self):
        section = self._section(["PROTON_USE_OPTISCALER=0.9.4"])

        section.value_fields[self.PAIR].setText("  ")

        self.assertEqual(self._checked(section), [self.PAIR])

    def test_an_unset_option_keeps_its_default_and_stays_unchecked(self):
        section = self._section([])

        box = next(
            box for box in section.boxes if box.property("pair") == self.PAIR
        )
        self.assertFalse(box.isChecked())
        self.assertEqual(section.value_fields[self.PAIR].text(), "1")

    def test_the_long_form_warning_reaches_the_checkbox_as_a_tooltip(self):
        section = self._section([])

        box = next(
            box for box in section.boxes
            if box.property("pair") == "PROTON_USE_PIPEWIRE=0"
        )
        self.assertIn("enabled by default", box.toolTip())
