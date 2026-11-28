import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtGui import QTextDocument
from PyQt6.QtWidgets import (
    QApplication,
    QLabel,
    QPushButton,
    QStackedWidget,
    QWidget,
)

import winsteam.ui.wizard as wizard
import winsteam.ui.wizard_ui as ui
from winsteam.ui.wizard import OPT_IN, REQUIRED_STAGES, STAGES, STEP_TITLES


REPO = Path(__file__).parents[1]
SETUP_SCRIPT = (REPO / "winsteam-setup.sh").read_text()

# The option parser and the defaults it starts from, taken out of the script
# the wizard drives. Everything the wizard can ask for has to survive a trip
# through this.
_ARG_LOOP = SETUP_SCRIPT.split('for a in "$@"; do', 1)[1].split("\ndone", 1)[0]
ACCEPTED_FLAGS = set(re.findall(r"--[a-z][a-z0-9-]*", _ARG_LOOP))
SCRIPT_DEFAULTS = {
    name: value == "1"
    for name, value in re.findall(
        r"\b(DO_[A-Z_]+)=([01])\b", SETUP_SCRIPT.split('for a in "$@"; do', 1)[0])
}

# Which shell variable each stage key switches. Written out rather than derived
# so a renamed stage shows up as a failure here instead of quietly matching.
STAGE_VARIABLES = {
    "tool": "DO_TOOL",
    "patches": "DO_PATCHES",
    "prefix": "DO_PREFIX",
    "client": "DO_CLIENT",
    "library": "DO_LIBRARY",
    "graphics": "DO_GRAPHICS",
    "desktop": "DO_DESKTOP",
    "migrate-launchopts": "DO_MIG_LAUNCHOPTS",
    "migrate-saves": "DO_MIG_SAVES",
    "migrate-controllers": "DO_MIG_CONTROLLERS",
    "migrate-nonsteam": "DO_MIG_NONSTEAM",
    "beta": "DO_BETA",
    "shortcuts": "DO_SHORTCUTS",
    "replace-entries": "DO_REPLACE_ENTRIES",
    "mime": "DO_MIME",
}

STAGE_DEFAULTS = {key: default for key, _t, default, _b in STAGES}


class Wizard:
    """A SetupWizard with the QDialog base left out.

    The pages, the navigation and every helper are the real ones; only the
    dialog itself is stood in for, so a page can be driven without a window.
    """

    accept = None

    def parent(self):
        """QDialog's answer for a dialog nothing opened."""
        return None


for _name, _value in vars(wizard.SetupWizard).items():
    if not _name.startswith("__"):
        setattr(Wizard, _name, _value)


def completed(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def requirement(label, target, mode="read", ok=False, detail=""):
    r = wizard.perms.Requirement(label, target, mode)
    r.ok = ok
    r.detail = detail
    return r


class StageCatalogueTests(unittest.TestCase):
    """The stage list is a contract with winsteam-setup.sh."""

    def test_every_stage_maps_onto_a_switch_the_script_understands(self):
        for key in STAGE_DEFAULTS:
            self.assertIn(f"--{key}", ACCEPTED_FLAGS, key)
            self.assertIn(f"--no-{key}", ACCEPTED_FLAGS, key)

    def test_every_stage_starts_out_the_way_the_script_starts_out(self):
        # A checkbox that shows "on" while the script defaults to off would
        # silently skip work the user believes they asked for.
        self.assertEqual(set(STAGE_VARIABLES), set(STAGE_DEFAULTS))
        for key, variable in STAGE_VARIABLES.items():
            self.assertIn(variable, SCRIPT_DEFAULTS, variable)
            self.assertEqual(SCRIPT_DEFAULTS[variable], STAGE_DEFAULTS[key], key)

    def test_stage_keys_are_unique(self):
        keys = [key for key, _t, _d, _b in STAGES]
        self.assertEqual(len(keys), len(set(keys)))

    def test_opt_in_is_exactly_the_set_that_starts_switched_off(self):
        self.assertEqual(
            OPT_IN, {key for key, on in STAGE_DEFAULTS.items() if not on})

    def test_a_required_stage_is_never_one_of_the_optional_ones(self):
        self.assertTrue(REQUIRED_STAGES)
        self.assertFalse(REQUIRED_STAGES & OPT_IN)
        for key in REQUIRED_STAGES:
            self.assertTrue(STAGE_DEFAULTS[key], key)

    def test_the_per_account_stages_say_which_account_uses_them(self):
        # Controller layouts and non-Steam games are copied under the
        # Linux account's id, which the Windows client reads only for the
        # account that signs in there.
        blurbs = {key: blurb for key, _t, _d, blurb in STAGES}
        for key in ("migrate-controllers", "migrate-nonsteam"):
            self.assertIn("when the same account signs in there", blurbs[key])
        self.assertNotIn("same account", blurbs["migrate-saves"])

    def test_hiding_the_entries_says_the_link_handler_stays_usable(self):
        # The entry the links stay with gets NoDisplay, not Hidden.
        blurbs = {key: blurb for key, _t, _d, blurb in STAGES}
        self.assertIn("The one steam:// links stay with is only taken out of "
                      "the menu.", blurbs["replace-entries"])

    def test_every_stage_explains_itself(self):
        for key, title, _default, blurb in STAGES:
            self.assertTrue(title.strip(), key)
            self.assertTrue(blurb.strip(), key)

    def test_the_rail_has_a_title_for_every_page(self):
        self.assertEqual(len(STEP_TITLES), wizard.SetupWizard.PAGE_DONE + 1)
        self.assertEqual(STEP_TITLES[wizard.SetupWizard.PAGE_PERMS],
                         "Flatpak permissions")
        self.assertEqual(STEP_TITLES[wizard.SetupWizard.PAGE_CONFIRM], "Confirm")
        self.assertEqual(STEP_TITLES[wizard.SetupWizard.PAGE_INSTALL],
                         "Installing")
        self.assertEqual(STEP_TITLES[wizard.SetupWizard.PAGE_LOGIN], "Sign in")

    def test_the_pages_run_in_the_order_the_constants_claim(self):
        order = [wizard.SetupWizard.PAGE_PERMS, wizard.SetupWizard.PAGE_CONFIRM,
                 wizard.SetupWizard.PAGE_INSTALL, wizard.SetupWizard.PAGE_LOGIN,
                 wizard.SetupWizard.PAGE_DONE]
        self.assertEqual(order, sorted(order))
        self.assertEqual(len(set(order)), len(order))


class WizardCase(unittest.TestCase):
    """Base for the tests that drive real pages.

    Everything outside the process is redirected into a temporary directory:
    the home directory, the config, the state directory and the tools folder.
    """

    flatpak = False

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        # Registered first so it runs last, once the real environment is back.
        self.addCleanup(wizard.env.reload)

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.tools = self.root / "tools"
        self.prefix_root = self.root / "state" / "prefix-9999998"
        self.steam_root = self.root / "steam"
        for d in (self.home, self.tools, self.steam_root / "steamapps"):
            d.mkdir(parents=True, exist_ok=True)

        self.enterContext(patch.dict(os.environ, {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "XDG_STATE_HOME": str(self.home / ".local" / "state"),
            "XDG_CACHE_HOME": str(self.home / ".cache"),
            "WINSTEAM_CONFIG": str(self.root / "config"),
            "WINSTEAM_HOME": str(self.tools),
            "WINSTEAM_STEAM_ROOT": str(self.steam_root),
            "WINSTEAM_PREFIX_ROOT": str(self.prefix_root),
            "WINSTEAM_FLATPAK": "1" if self.flatpak else "0",
        }))
        wizard.env.reload()

        # Nothing in the wizard needs a real timer: the queued callbacks are
        # collected and fired by hand so the tests stay synchronous.
        self.timer = self.enterContext(patch.object(wizard, "QTimer"))
        self.wiz = self.make_wizard()

    def make_wizard(self):
        w = Wizard()
        w.index = 0
        w._setup_runner = wizard.Runner(
            w, on_output=w._install_line,
            on_finished=lambda ok, code, ran_for, text: w._finished(code))
        w._anim = None
        w.migrate_from = ""
        w._extra_paths = []
        w._perm_missing = []
        w._perm_ok = False
        w.installed_ok = False
        w.migrate_full = False
        w._stopping_client = False
        w._finishing = False
        w._problems = []
        w._signed_in = True
        w._client_runner = None
        w._flatpak_for = None
        w.accept = MagicMock()

        nav = QWidget()
        self.addCleanup(nav.deleteLater)
        w.back_btn = QPushButton("Back", nav)
        w.next_btn = QPushButton("Next", nav)
        w.back_btn.clicked.connect(w.go_back)
        w.next_btn.clicked.connect(w.go_next)

        w.pages = QStackedWidget()
        self.addCleanup(w.pages.deleteLater)
        builders = {
            1: w.page_ack, 2: w.page_proton, 3: w.page_prefix,
            4: w.page_library, 5: w.page_stages, 6: w.page_perms,
            7: w.page_confirm, 8: w.page_install, 9: w.page_login,
            10: w.page_done,
        }
        for index in range(len(STEP_TITLES)):
            build = builders.get(index)
            w.pages.addWidget(build() if build else QWidget())

        w.rail = ui.StepRail(STEP_TITLES)
        self.addCleanup(w.rail.deleteLater)
        w._sync_rail()
        w.show_page(0)
        return w

    def queued(self):
        """The callbacks handed to QTimer.singleShot, oldest first."""
        return [call.args[1] for call in self.timer.singleShot.call_args_list]

    def run_queued(self):
        for callback in self.queued():
            callback()
        self.timer.singleShot.reset_mock()

    def goto(self, index):
        self.wiz.show_page(index)


class NavigationTests(WizardCase):
    def test_the_wizard_opens_on_the_welcome_page(self):
        self.assertEqual(self.wiz.index, 0)
        self.assertTrue(self.wiz.back_btn.isHidden())
        self.assertTrue(self.wiz.next_btn.isEnabled())
        self.assertEqual(self.wiz.next_btn.text(), "Get started")

    def test_going_back_from_the_first_page_stays_put(self):
        self.wiz.go_back()
        self.assertEqual(self.wiz.index, 0)

    def test_the_acknowledgement_has_to_be_ticked_to_move_on(self):
        self.goto(1)
        self.assertFalse(self.wiz.next_btn.isEnabled())
        self.wiz.next_btn.click()
        self.assertEqual(self.wiz.index, 1)

        self.wiz.ack_box.setChecked(True)
        self.assertTrue(self.wiz.next_btn.isEnabled())
        self.wiz.next_btn.click()
        self.assertEqual(self.wiz.index, 2)

    def test_unticking_the_acknowledgement_locks_the_page_again(self):
        self.goto(1)
        self.wiz.ack_box.setChecked(True)
        self.wiz.ack_box.setChecked(False)
        self.assertFalse(self.wiz.next_btn.isEnabled())

    def test_an_acknowledgement_ticked_earlier_survives_going_back(self):
        self.goto(1)
        self.wiz.ack_box.setChecked(True)
        self.wiz.next_btn.click()
        self.wiz.go_back()
        self.assertTrue(self.wiz.ack_box.isChecked())
        self.assertTrue(self.wiz.next_btn.isEnabled())

    def test_an_empty_prefix_blocks_the_prefix_page(self):
        self.goto(3)
        self.assertTrue(self.wiz.next_btn.isEnabled())
        self.wiz.prefix_edit.setText("   ")
        self.assertFalse(self.wiz.next_btn.isEnabled())
        self.wiz.prefix_edit.setText(str(self.prefix_root))
        self.assertTrue(self.wiz.next_btn.isEnabled())

    def test_the_permissions_step_is_skipped_without_a_sandbox(self):
        self.goto(5)
        self.assertEqual(self.wiz.next_btn.text(), "Review")
        self.wiz.next_btn.click()
        self.assertEqual(self.wiz.index, wizard.SetupWizard.PAGE_CONFIRM)

    def test_going_back_over_the_skipped_permissions_step_lands_on_the_stages(self):
        self.goto(wizard.SetupWizard.PAGE_CONFIRM)
        self.wiz.go_back()
        self.assertEqual(self.wiz.index, 5)

    def test_the_rail_does_not_list_a_step_that_will_not_happen(self):
        self.assertEqual(len(self.wiz.rail.titles), len(STEP_TITLES) - 1)
        self.assertNotIn("Flatpak permissions", self.wiz.rail.titles)

    def test_the_rail_position_keeps_up_once_a_step_is_dropped(self):
        self.goto(wizard.SetupWizard.PAGE_CONFIRM)
        self.assertEqual(
            self.wiz.rail.titles[self.wiz.rail.current], "Confirm")
        self.goto(wizard.SetupWizard.PAGE_DONE)
        self.assertEqual(self.wiz.rail.titles[self.wiz.rail.current], "Ready")

    def test_the_last_page_is_the_end_of_the_road(self):
        self.goto(wizard.SetupWizard.PAGE_DONE)
        self.wiz.go_next()
        self.assertEqual(self.wiz.index, wizard.SetupWizard.PAGE_DONE)

    def test_every_page_before_sign_in_offers_a_next_button(self):
        for index in (wizard.SetupWizard.PAGE_CONFIRM,
                      wizard.SetupWizard.PAGE_INSTALL):
            with self.subTest(page=index):
                self.goto(index)
                self.assertFalse(self.wiz.next_btn.isHidden())

    def test_the_sign_in_page_offers_no_next_button(self):
        self.goto(wizard.SetupWizard.PAGE_LOGIN)
        self.assertTrue(self.wiz.next_btn.isHidden())
        self.assertFalse(self.wiz.back_btn.isHidden())

    def test_back_stays_available_after_the_install(self):
        # Re-reading the log or changing a setting afterwards is the user's
        # call, not the wizard's.
        for index in (wizard.SetupWizard.PAGE_LOGIN,
                      wizard.SetupWizard.PAGE_DONE):
            self.goto(index)
            self.assertFalse(self.wiz.back_btn.isHidden())

    def test_every_page_can_be_walked_back_to_the_start(self):
        self.goto(wizard.SetupWizard.PAGE_DONE)
        seen = [self.wiz.index]
        for _ in range(len(STEP_TITLES) * 2):
            self.wiz.go_back()
            seen.append(self.wiz.index)
            if self.wiz.index == 0:
                break
        self.assertEqual(self.wiz.index, 0)
        self.assertNotIn(wizard.SetupWizard.PAGE_PERMS, seen)


class FlatpakNavigationTests(WizardCase):
    flatpak = True

    def setUp(self):
        super().setUp()
        self.check = self.enterContext(
            patch.object(wizard.perms, "check", return_value=[]))
        self.caps = self.enterContext(
            patch.object(wizard.perms, "missing_capabilities", return_value=[]))

    def test_the_permissions_step_sits_between_the_stages_and_the_confirmation(self):
        self.goto(5)
        self.assertEqual(self.wiz.next_btn.text(), "Review permissions")
        self.wiz.next_btn.click()
        self.assertEqual(self.wiz.index, wizard.SetupWizard.PAGE_PERMS)
        self.wiz.next_btn.click()
        self.assertEqual(self.wiz.index, wizard.SetupWizard.PAGE_CONFIRM)

    def test_going_back_from_the_confirmation_returns_to_the_permissions(self):
        self.goto(wizard.SetupWizard.PAGE_CONFIRM)
        self.wiz.go_back()
        self.assertEqual(self.wiz.index, wizard.SetupWizard.PAGE_PERMS)

    def test_the_rail_lists_the_permissions_step(self):
        self.assertEqual(self.wiz.rail.titles, list(STEP_TITLES))
        self.goto(wizard.SetupWizard.PAGE_CONFIRM)
        self.assertEqual(self.wiz.rail.titles[self.wiz.rail.current], "Confirm")

    def test_arriving_on_the_permissions_page_runs_the_check(self):
        self.goto(wizard.SetupWizard.PAGE_PERMS)
        self.assertTrue(self.check.called)


class FlatpakGateFollowsTheAdoptedSteamTests(WizardCase):
    """The permission page is there when the Steam setup will run from is a
    Flatpak, whatever the Steam WinSteam found by itself is."""

    def setUp(self):
        super().setUp()
        self.check = self.enterContext(
            patch.object(wizard.perms, "check", return_value=[]))
        self.enterContext(
            patch.object(wizard.perms, "missing_capabilities", return_value=[]))
        # Without WINSTEAM_FLATPAK the backend follows the Steam folder, by
        # the rule winsteam/env.py shares with winsteam-env.sh.
        self.enterContext(patch.dict(os.environ))
        del os.environ["WINSTEAM_FLATPAK"]
        self.sandboxed = (self.home / ".var" / "app" / "com.valvesoftware.Steam"
                          / ".local" / "share" / "Steam")
        self.native = self.root / "native" / "Steam"
        for root in (self.sandboxed, self.native):
            (root / "steamapps").mkdir(parents=True)

    def adopt(self, live, chosen):
        os.environ["WINSTEAM_STEAM_ROOT"] = str(live)
        wizard.env.reload()
        found = [{"path": str(chosen), "full_install": True, "kind": "Steam"}]
        with patch.object(wizard.detect_module, "detect", return_value=found):
            self.wiz.detect_steam_install()
        self.assertEqual(self.wiz.adopted_steam_root(), chosen)

    def test_an_adopted_flatpak_steam_gets_the_permission_page(self):
        self.adopt(live=self.native, chosen=self.sandboxed)
        self.assertFalse(wizard.env.flatpak)

        self.goto(5)
        self.assertEqual(self.wiz.next_btn.text(), "Review permissions")
        self.wiz.next_btn.click()

        self.assertEqual(self.wiz.index, wizard.SetupWizard.PAGE_PERMS)
        self.assertEqual(self.wiz.rail.titles, list(STEP_TITLES))
        self.assertTrue(self.check.called)

    def test_an_adopted_native_steam_skips_it(self):
        self.adopt(live=self.sandboxed, chosen=self.native)
        self.assertTrue(wizard.env.flatpak)

        self.goto(5)
        self.wiz.next_btn.click()

        self.assertEqual(self.wiz.index, wizard.SetupWizard.PAGE_CONFIRM)
        self.assertNotIn(STEP_TITLES[wizard.SetupWizard.PAGE_PERMS],
                         self.wiz.rail.titles)
        self.wiz.go_back()
        self.assertEqual(self.wiz.index, 5)

    def test_a_steam_folder_picked_by_hand_moves_the_rail_too(self):
        os.environ["WINSTEAM_STEAM_ROOT"] = str(self.native)
        wizard.env.reload()
        self.wiz._sync_rail()
        self.assertNotIn(STEP_TITLES[wizard.SetupWizard.PAGE_PERMS],
                         self.wiz.rail.titles)
        info = {"path": str(self.sandboxed), "full_install": True}
        with patch.object(wizard.QFileDialog, "getExistingDirectory",
                          return_value=str(self.sandboxed)), \
                patch.object(wizard.detect_module, "check",
                             return_value=(True, "a Steam install", info)):
            self.wiz._pick_source()

        self.assertEqual(self.wiz.rail.titles, list(STEP_TITLES))

    def test_the_backend_is_asked_once_per_adopted_steam(self):
        # The navigation asks on every page change, and an env for another
        # Steam folder is resolved from disk.
        with patch.object(wizard.perms, "is_flatpak_backend",
                          wraps=wizard.perms.is_flatpak_backend) as asked:
            self.adopt(live=self.native, chosen=self.sandboxed)
            for page in (3, 4, 5, 4, 5):
                self.goto(page)

        self.assertEqual(asked.call_count, 1)


class PrefixPageTests(WizardCase):
    def test_the_configured_location_is_offered_to_start_with(self):
        self.assertEqual(self.wiz.prefix_edit.text(), str(self.prefix_root))

    def test_an_empty_location_says_so(self):
        self.wiz.prefix_edit.setText("")
        self.assertIn("required", self.wiz.prefix_note.text().lower())

    def test_an_existing_prefix_is_announced_as_reusable(self):
        (self.prefix_root / "pfx" / "drive_c").mkdir(parents=True)
        self.wiz.prefix_edit.setText("")
        self.wiz.prefix_edit.setText(str(self.prefix_root))
        self.assertIn("already exists", self.wiz.prefix_note.text())

    def test_a_folder_name_without_digits_is_flagged(self):
        # protonfixes parses an app id out of the path and cannot cope without
        # one, so the warning matters even though it is not fatal here.
        target = self.root / "plainname"
        self.wiz.prefix_edit.setText(str(target))
        note = self.wiz.prefix_note.text()
        self.assertIn("plainname", note)
        self.assertIn("digits", note)
        self.assertEqual(self.wiz.prefix_note.property("tone"), "warning")

    def test_an_emptied_location_is_shown_as_a_warning(self):
        # The first check must leave no colour of its own on the note, or it
        # would outrank the warning tone the empty field asks for.
        self.wiz.prefix_edit.setText(str(self.root / "prefix-9999998"))
        self.wiz.prefix_edit.setText("")

        self.assertEqual(self.wiz.prefix_note.styleSheet(), "")
        self.assertEqual(self.wiz.prefix_note.property("tone"), "warning")

    def test_a_usable_location_after_a_flagged_one_is_muted_again(self):
        self.wiz.prefix_edit.setText(str(self.root / "plainname"))
        self.wiz.prefix_edit.setText(str(self.root / "prefix-9999998"))

        self.assertEqual(self.wiz.prefix_note.property("tone"), "muted")
        self.assertEqual(self.wiz.prefix_note.styleSheet(), "")

    def test_a_folder_name_with_digits_is_not_flagged(self):
        self.wiz.prefix_edit.setText(str(self.root / "prefix-9999998"))
        self.assertNotIn("digits", self.wiz.prefix_note.text())

    def test_free_space_is_reported_for_a_location_that_does_not_exist_yet(self):
        self.wiz.prefix_edit.setText(str(self.root / "a" / "b" / "c-1"))
        self.assertIn("GB free", self.wiz.prefix_note.text())

    def test_a_location_whose_size_cannot_be_read_is_still_accepted(self):
        # Not knowing how much room there is is not a reason to refuse the
        # location; only an empty one is.
        import shutil
        with patch.object(shutil, "disk_usage", side_effect=OSError("no stat")):
            self.wiz.prefix_edit.setText(str(self.root / "unmeasured-1"))
        self.assertNotIn("GB free", self.wiz.prefix_note.text())
        self.goto(3)
        self.assertTrue(self.wiz.next_btn.isEnabled())

    def test_browsing_keeps_the_prefix_folder_name(self):
        picked = self.root / "elsewhere"
        picked.mkdir()
        with patch.object(wizard.QFileDialog, "getExistingDirectory",
                          return_value=str(picked)):
            self.wiz._pick_prefix()
        self.assertEqual(Path(self.wiz.prefix_edit.text()),
                         picked / self.prefix_root.name)

    def test_browsing_straight_to_the_prefix_folder_does_not_nest_it(self):
        picked = self.root / "elsewhere" / self.prefix_root.name
        picked.mkdir(parents=True)
        with patch.object(wizard.QFileDialog, "getExistingDirectory",
                          return_value=str(picked)):
            self.wiz._pick_prefix()
        self.assertEqual(Path(self.wiz.prefix_edit.text()), picked)

    def test_cancelling_the_browser_leaves_the_location_alone(self):
        before = self.wiz.prefix_edit.text()
        with patch.object(wizard.QFileDialog, "getExistingDirectory",
                          return_value=""):
            self.wiz._pick_prefix()
        self.assertEqual(self.wiz.prefix_edit.text(), before)

    def test_the_browser_opens_where_the_current_location_points(self):
        with patch.object(wizard.QFileDialog, "getExistingDirectory",
                          return_value="") as dialog:
            self.wiz._pick_prefix()
        self.assertEqual(dialog.call_args.args[2], str(self.prefix_root.parent))


class ProtonPageTests(WizardCase):
    def releases(self, tags):
        return patch.object(wizard, "wineland_releases", return_value=list(tags))

    def test_the_list_is_the_whitelist_read_in_this_process(self):
        with self.releases(["9.0-3", "9.0-2"]), \
                patch.object(wizard.subprocess, "run",
                             side_effect=AssertionError("a process was started")):
            self.wiz.load_releases()
        self.assertEqual(
            [self.wiz.tool_combo.itemData(i)
             for i in range(self.wiz.tool_combo.count())],
            ["9.0-3", "9.0-2"])

    def test_the_newest_release_is_offered_first_and_named_as_such(self):
        with self.releases(["9.0-3", "9.0-2", "9.0-1"]):
            self.wiz.load_releases()
        self.assertEqual(self.wiz.tool_combo.currentData(), "9.0-3")
        self.assertIn("newest", self.wiz.tool_combo.itemText(0))
        self.assertIn("3 whitelisted builds", self.wiz.tool_note.text())

    def test_the_build_already_installed_is_pointed_out(self):
        with self.releases(["9.0-3", "9.0-2"]), \
                patch.object(wizard.env, "installed_tag", return_value="9.0-2"):
            self.wiz.load_releases()
        self.assertIn("already installed", self.wiz.tool_combo.itemText(1))
        self.assertNotIn("already installed", self.wiz.tool_combo.itemText(0))

    def test_a_release_list_that_cannot_be_read_falls_back_to_the_newest(self):
        with self.releases([]):
            self.wiz.load_releases()
        self.assertEqual(self.wiz.tool_combo.count(), 1)
        self.assertEqual(self.wiz.tool_combo.currentData(), "")
        self.assertIn("newest", self.wiz.tool_note.text())


    def test_reloading_the_releases_does_not_double_the_list(self):
        with self.releases(["9.0-3", "9.0-2"]):
            self.wiz.load_releases()
            self.wiz.load_releases()
        self.assertEqual(self.wiz.tool_combo.count(), 2)

    def test_no_compatibility_verdicts_appear_on_the_entries(self):
        # The list *is* the whitelist: every build offered has been measured
        # against the bundled patches, so per-entry "(compatible)" or "needs
        # a rebuilt payload" labels have nothing left to say. A release that
        # is not known to fit is not listed at all.
        with self.releases(["9.0-3", "9.0-2"]):
            self.wiz.load_releases()

        for i in range(self.wiz.tool_combo.count()):
            self.assertNotIn("compatible", self.wiz.tool_combo.itemText(i))
            self.assertNotIn("payload", self.wiz.tool_combo.itemText(i))
        self.assertIn("verified against the bundled patches",
                      self.wiz.tool_note.text())

    def test_the_newest_whitelisted_build_is_the_one_preselected(self):
        # The updater's list is whitelisted builds newest-first, so the top
        # entry is both the newest and known to install cleanly.
        with self.releases(["9.0-4", "9.0-3", "9.0-2"]):
            self.wiz.load_releases()

        self.assertEqual(self.wiz.tool_combo.currentData(), "9.0-4")

    def test_a_single_whitelisted_build_reads_as_singular(self):
        with self.releases(["9.0-3"]):
            self.wiz.load_releases()

        self.assertIn("1 whitelisted build.", self.wiz.tool_note.text())



class NewerWhitelistTests(WizardCase):
    """Whether a newer whitelist was published is asked in a process of its
    own. The page is drawn from what is on the machine and never waits."""

    def setUp(self):
        super().setUp()
        import winsteam.logs as logs_module
        self.process = self.enterContext(patch.object(logs_module, "QProcess"))
        (self.tools / "winsteam-update.sh").write_text("#!/bin/sh\n")

    def releases(self, tags):
        return patch.object(wizard, "wineland_releases", return_value=list(tags))

    def tags(self):
        return [self.wiz.tool_combo.itemData(i)
                for i in range(self.wiz.tool_combo.count())]

    def test_drawing_the_list_starts_nothing(self):
        with self.releases(["9.0-3"]) as listed, \
                patch.object(wizard.subprocess, "run") as run:
            self.wiz.load_releases()

        self.assertEqual(listed.call_count, 1)
        self.assertFalse(run.called)
        self.assertFalse(self.process.return_value.start.called)
        self.assertFalse(hasattr(wizard, "compat_mod"))

    def test_the_question_goes_to_the_updater_in_its_own_process(self):
        self.wiz.ask_for_newer_whitelist()

        program, args = self.process.return_value.start.call_args.args
        self.assertEqual(program, "sh")
        self.assertEqual(args, [str(self.tools / "winsteam-update.sh"),
                                "index", "--daily"])

    def test_without_the_updater_nothing_is_started(self):
        (self.tools / "winsteam-update.sh").unlink()

        self.wiz.ask_for_newer_whitelist()

        self.assertFalse(self.process.return_value.start.called)

    def test_a_newer_whitelist_is_read_and_the_default_follows_it(self):
        with self.releases(["9.0-3", "9.0-2"]):
            self.wiz.load_releases()

        with self.releases(["9.0-4", "9.0-3", "9.0-2"]):
            self.wiz._whitelist_asked(True, 0, 1.0, "a newer index was fetched")

        self.assertEqual(self.tags(), ["9.0-4", "9.0-3", "9.0-2"])
        self.assertEqual(self.wiz.tool_combo.currentData(), "9.0-4")

    def test_a_build_the_user_already_picked_stays_picked(self):
        with self.releases(["9.0-3", "9.0-2"]):
            self.wiz.load_releases()
        self.wiz.tool_combo.setCurrentIndex(1)

        with self.releases(["9.0-4", "9.0-3", "9.0-2"]):
            self.wiz._whitelist_asked(True, 0, 1.0, "")

        self.assertEqual(self.wiz.tool_combo.currentData(), "9.0-2")

    def test_a_picked_build_that_left_the_whitelist_falls_back_to_the_newest(self):
        with self.releases(["9.0-3", "9.0-2"]):
            self.wiz.load_releases()
        self.wiz.tool_combo.setCurrentIndex(1)

        with self.releases(["9.0-4", "9.0-3"]):
            self.wiz._whitelist_asked(True, 0, 1.0, "")

        self.assertEqual(self.wiz.tool_combo.currentData(), "9.0-4")

    def test_an_answer_that_did_not_come_leaves_the_list_as_drawn(self):
        with self.releases(["9.0-3", "9.0-2"]):
            self.wiz.load_releases()
        self.wiz.tool_combo.setCurrentIndex(1)

        for code in (1, 3, -1):
            with self.subTest(code=code), self.releases(["9.0-9"]) as run:
                self.wiz._whitelist_asked(False, code, 1.0, "")
                self.assertFalse(run.called)

        self.assertEqual(self.tags(), ["9.0-3", "9.0-2"])
        self.assertEqual(self.wiz.tool_combo.currentData(), "9.0-2")

    def test_the_window_asks_shortly_after_it_opens(self):
        source = Path(wizard.__file__).read_text()

        self.assertIn("QTimer.singleShot(100, self.ask_for_newer_whitelist)",
                      source)


class LibraryPageTests(WizardCase):
    def make_library(self, name):
        path = self.root / name
        (path / "steamapps" / "common").mkdir(parents=True)
        return path

    def detect(self, payload):
        return patch.object(wizard.detect_module, "detect",
                            return_value=payload)

    def test_a_detected_install_is_named_and_kept_out_of_the_extras(self):
        found = self.make_library("Steam")
        with self.detect([{"path": str(found), "kind": "native", "games": 12}]):
            self.wiz.detect_steam_install()
        self.assertEqual(self.wiz.migrate_from, str(found))
        self.assertIn(str(found), self.wiz.src_label.text())
        self.assertIn("12", self.wiz.src_label.text())
        self.assertEqual(self.wiz.extra_libraries(), [])

    def test_a_payload_missing_its_fields_does_not_wedge_the_step(self):
        for payload in ([{}], [{"kind": "native"}], [{"path": ""}], [None],
                        [{"path": None, "games": 3}], {"path": "/x"}):
            with self.subTest(payload=payload):
                with self.detect(payload):
                    self.wiz.detect_steam_install()
                self.assertEqual(self.wiz.migrate_from, "")
                self.assertIn("steamapps", self.wiz.src_hint.text())

    def test_a_partial_payload_still_names_the_folder_it_found(self):
        found = self.make_library("Steam")
        with self.detect([{"path": str(found)}]):
            self.wiz.detect_steam_install()

        self.assertEqual(self.wiz.migrate_from, str(found))
        self.assertIn(str(found), self.wiz.src_label.text())

    def test_a_detected_path_with_markup_in_it_is_shown_verbatim(self):
        awkward = str(self.root / "<b>Steam</b> & Games")
        with self.detect([{"path": awkward, "kind": "native", "games": 2}]):
            self.wiz.detect_steam_install()

        doc = QTextDocument()
        doc.setHtml(self.wiz.src_label.text())
        self.assertIn(awkward, doc.toPlainText())

    def test_nothing_detected_asks_the_user_where_to_look(self):
        with self.detect([]):
            self.wiz.detect_steam_install()
        self.assertEqual(self.wiz.migrate_from, "")
        self.assertIn("steamapps", self.wiz.src_hint.text())

    def test_a_detection_that_fails_outright_still_leaves_a_usable_wizard(self):
        with patch.object(wizard.detect_module, "detect",
                          side_effect=OSError("boom")):
            self.wiz.detect_steam_install()
        self.assertEqual(self.wiz.migrate_from, "")
        self.assertEqual(self.wiz.extra_list.count(), 1)

    def test_detecting_twice_does_not_stack_up_rows(self):
        found = self.make_library("Steam")
        with self.detect([{"path": str(found), "kind": "flatpak", "games": 1}]):
            self.wiz.detect_steam_install()
            self.wiz.detect_steam_install()
        self.assertEqual(self.wiz.extra_list.count(), 1)

    def test_an_empty_list_says_so_and_leaves_nothing_to_remove(self):
        self.wiz.refresh_library_list()
        self.assertEqual(self.wiz.extra_list.count(), 1)
        self.assertIn("No Steam library", self.wiz.extra_list.item(0).text())
        self.assertFalse(self.wiz.rm_btn.isEnabled())

    def test_the_detected_install_cannot_be_selected_for_removal(self):
        found = self.make_library("Steam")
        self.wiz.migrate_from = str(found)
        self.wiz.refresh_library_list()
        item = self.wiz.extra_list.item(0)
        self.assertIn("detected", item.text())
        self.assertFalse(item.flags() & wizard.Qt.ItemFlag.ItemIsSelectable)
        self.assertFalse(self.wiz.rm_btn.isEnabled())

    def test_each_library_is_shown_with_the_drive_it_will_appear_as(self):
        found = self.make_library("Steam")
        extra = self.make_library("Games")
        self.wiz.migrate_from = str(found)
        self.wiz._extra_paths = [str(extra)]
        self.wiz.refresh_library_list()

        rows = [self.wiz.extra_list.item(i).text()
                for i in range(self.wiz.extra_list.count())]
        self.assertEqual(len(rows), 2)
        for row, path in zip(rows, (found, extra)):
            self.assertRegex(row, r"^[A-Z]:\\" + re.escape(path.name) + r"\s")
            self.assertIn(str(path), row)

    def test_adding_a_folder_records_it_and_shows_it(self):
        extra = self.make_library("Games")
        with patch.object(wizard.QFileDialog, "getExistingDirectory",
                          return_value=str(extra)):
            self.wiz._add_library()
        self.assertEqual(self.wiz.extra_libraries(), [str(extra)])
        self.assertTrue(self.wiz.rm_btn.isEnabled())

    def test_pointing_at_a_steamapps_folder_records_the_library_above_it(self):
        extra = self.make_library("Games")
        with patch.object(wizard.QFileDialog, "getExistingDirectory",
                          return_value=str(extra / "steamapps")):
            self.wiz._add_library()
        self.assertEqual(self.wiz.extra_libraries(), [str(extra)])

    def test_a_steamapps_folder_without_a_common_folder_adds_its_parent(self):
        # A library nothing is installed in yet has no steamapps/common.
        # Settings takes the folder above it; the wizard does the same.
        bare = self.root / "Bare"
        (bare / "steamapps").mkdir(parents=True)
        with patch.object(wizard.QFileDialog, "getExistingDirectory",
                          return_value=str(bare / "steamapps")), \
                patch.object(wizard.QMessageBox, "warning") as warned:
            self.wiz._add_library()

        self.assertEqual(self.wiz.extra_libraries(), [str(bare)])
        warned.assert_not_called()

    def test_a_prefix_typed_at_its_pfx_level_predicts_the_drive_it_mounts(self):
        # The letters come from <root>/pfx/dosdevices, so a prefix typed as
        # <root>/pfx is read as <root>, as Settings reads it.
        typed = self.root / "other-9999990"
        (typed / "pfx" / "drive_c").mkdir(parents=True)
        (typed / "pfx" / "dosdevices").mkdir()
        disk = self.root / "disk"
        library = self.make_library("disk/Games")
        os.symlink(disk, typed / "pfx" / "dosdevices" / "g:")
        self.wiz.prefix_edit.setText(str(typed / "pfx"))
        self.wiz._extra_paths = [str(library)]

        self.wiz.refresh_library_list()

        self.assertTrue(self.wiz.extra_list.item(0).text().startswith("G:\\Games"),
                        self.wiz.extra_list.item(0).text())

    def test_a_folder_that_is_not_a_library_is_refused(self):
        plain = self.root / "documents"
        plain.mkdir()
        with patch.object(wizard.QFileDialog, "getExistingDirectory",
                          return_value=str(plain)), \
                patch.object(wizard.QMessageBox, "warning") as warned:
            self.wiz._add_library()
        self.assertEqual(self.wiz.extra_libraries(), [])
        self.assertTrue(warned.called)

    def test_the_same_folder_cannot_be_added_twice(self):
        extra = self.make_library("Games")
        with patch.object(wizard.QFileDialog, "getExistingDirectory",
                          return_value=str(extra)), \
                patch.object(wizard.QMessageBox, "information") as told:
            self.wiz._add_library()
            self.wiz._add_library()
        self.assertEqual(self.wiz.extra_libraries(), [str(extra)])
        self.assertTrue(told.called)

    def test_the_detected_install_cannot_be_added_a_second_time(self):
        found = self.make_library("Steam")
        self.wiz.migrate_from = str(found)
        with patch.object(wizard.QFileDialog, "getExistingDirectory",
                          return_value=str(found)), \
                patch.object(wizard.QMessageBox, "information") as told:
            self.wiz._add_library()
        self.assertEqual(self.wiz.extra_libraries(), [])
        self.assertTrue(told.called)

    def test_cancelling_the_folder_picker_adds_nothing(self):
        with patch.object(wizard.QFileDialog, "getExistingDirectory",
                          return_value=""):
            self.wiz._add_library()
        self.assertEqual(self.wiz.extra_libraries(), [])

    def test_removing_a_selection_drops_only_what_was_selected(self):
        first = self.make_library("Games")
        second = self.make_library("More")
        self.wiz._extra_paths = [str(first), str(second)]
        self.wiz.refresh_library_list()
        self.wiz.extra_list.item(0).setSelected(True)
        self.wiz._remove_library()
        self.assertEqual(self.wiz.extra_libraries(), [str(second)])

    def test_removing_with_nothing_selected_keeps_every_folder(self):
        extra = self.make_library("Games")
        self.wiz._extra_paths = [str(extra)]
        self.wiz.refresh_library_list()
        self.wiz._remove_library()
        self.assertEqual(self.wiz.extra_libraries(), [str(extra)])

    def test_a_folder_added_before_being_detected_is_not_listed_twice(self):
        shared = self.make_library("Steam")
        self.wiz._extra_paths = [str(shared)]
        self.wiz.migrate_from = str(shared)
        self.wiz.refresh_library_list()
        self.assertEqual(self.wiz.extra_list.count(), 1)
        self.assertEqual(self.wiz.extra_libraries(), [])

    def test_a_folder_the_checker_rejects_is_not_adopted(self):
        with patch.object(wizard.QFileDialog, "getExistingDirectory",
                          return_value=str(self.root)), \
                patch.object(wizard.detect_module, "check",
                             return_value=(False, "no steamapps", {})), \
                patch.object(wizard.QMessageBox, "warning") as warned:
            self.wiz._pick_source()
        self.assertEqual(self.wiz.migrate_from, "")
        self.assertEqual(warned.call_args.args[2], "no steamapps")

    def test_a_checker_that_cannot_answer_is_treated_as_a_refusal(self):
        with patch.object(wizard.QFileDialog, "getExistingDirectory",
                          return_value=str(self.root)), \
                patch.object(wizard.detect_module, "check",
                             side_effect=OSError("cannot read")), \
                patch.object(wizard.QMessageBox, "warning") as warned:
            self.wiz._pick_source()
        self.assertEqual(self.wiz.migrate_from, "")
        self.assertEqual(warned.call_args.args[2], "could not check that folder")

    def test_an_accepted_folder_becomes_the_source(self):
        found = self.make_library("Steam")
        with patch.object(wizard.QFileDialog, "getExistingDirectory",
                          return_value=str(found)), \
                patch.object(wizard.detect_module, "check",
                             return_value=(True, "22 games",
                                           {"path": str(found)})):
            self.wiz._pick_source()
        self.assertEqual(self.wiz.migrate_from, str(found))
        self.assertIn("22 games", self.wiz.src_label.text())
        self.assertEqual(self.wiz.extra_list.count(), 1)

    def test_an_accepted_folder_without_a_description_is_taken_as_picked(self):
        found = self.make_library("Steam")
        with patch.object(wizard.QFileDialog, "getExistingDirectory",
                          return_value=str(found)), \
                patch.object(wizard.detect_module, "check",
                             return_value=(True, "a Steam folder", None)):
            self.wiz._pick_source()
        self.assertEqual(self.wiz.migrate_from, str(found))
        self.assertIs(self.wiz.migrate_full, False)
        self.assertIn("a Steam folder", self.wiz.src_label.text())

    def test_a_described_full_install_is_migrated_whole(self):
        found = self.make_library("Steam")
        info = {"path": str(found), "full_install": True}
        with patch.object(wizard.QFileDialog, "getExistingDirectory",
                          return_value=str(found / "steamapps")), \
                patch.object(wizard.detect_module, "check",
                             return_value=(True, "22 games", info)):
            self.wiz._pick_source()
        self.assertEqual(self.wiz.migrate_from, str(found))
        self.assertIs(self.wiz.migrate_full, True)

    def test_choosing_a_source_can_be_cancelled(self):
        with patch.object(wizard.QFileDialog, "getExistingDirectory",
                          return_value=""), \
                patch.object(wizard.detect_module, "check") as ran:
            self.wiz._pick_source()
        self.assertFalse(ran.called)
        self.assertEqual(self.wiz.migrate_from, "")


class StagePageTests(WizardCase):
    def test_the_stage_list_offers_every_stage(self):
        self.assertEqual(set(self.wiz.boxes), set(STAGE_DEFAULTS))

    def test_the_stages_start_the_way_the_catalogue_says(self):
        for key, expected in STAGE_DEFAULTS.items():
            self.assertEqual(self.wiz.boxes[key].isChecked(), expected, key)

    def test_a_required_stage_cannot_be_switched_off(self):
        for key in REQUIRED_STAGES:
            box = self.wiz.boxes[key]
            self.assertFalse(box.isEnabled(), key)
            self.assertTrue(box.isChecked(), key)
            self.assertIn("required", box.text())

    def test_the_default_run_asks_for_the_defaults_and_nothing_else(self):
        args = self.wiz.build_args()
        self.assertEqual(args[0], "run")
        for key, on in STAGE_DEFAULTS.items():
            self.assertNotIn(f"--{key}", args, key)
            if key == "beta":
                # Left as the client is (BetaBranchTests).
                self.assertNotIn("--no-beta", args)
            elif on:
                self.assertNotIn(f"--no-{key}", args, key)
            else:
                self.assertIn(f"--no-{key}", args, key)

    def test_switching_a_stage_on_asks_for_it_by_name(self):
        self.wiz.boxes["migrate-saves"].setChecked(True)
        args = self.wiz.build_args()
        self.assertIn("--migrate-saves", args)
        self.assertNotIn("--no-migrate-saves", args)

    def test_switching_a_stage_off_asks_for_it_to_be_skipped(self):
        self.wiz.boxes["graphics"].setChecked(False)
        args = self.wiz.build_args()
        self.assertIn("--no-graphics", args)
        self.assertNotIn("--graphics", args)

    def test_a_required_stage_is_never_negated(self):
        for key in REQUIRED_STAGES:
            self.assertNotIn(f"--no-{key}", self.wiz.build_args())

    def test_no_stage_is_both_asked_for_and_skipped(self):
        self.wiz.boxes["beta"].setChecked(True)
        self.wiz.boxes["desktop"].setChecked(False)
        args = self.wiz.build_args()
        for key in STAGE_DEFAULTS:
            self.assertFalse(f"--{key}" in args and f"--no-{key}" in args, key)

    def test_the_source_and_the_build_are_passed_on_when_they_are_known(self):
        self.wiz.migrate_from = "/games/Steam"
        self.wiz.tool_combo.addItem("9.0-3", "9.0-3")
        args = self.wiz.build_args()
        self.assertIn("--migrate-from=/games/Steam", args)
        self.assertIn("--tool-tag=9.0-3", args)

    def test_an_unknown_source_or_build_is_left_out_rather_than_sent_empty(self):
        self.wiz.tool_combo.addItem("Newest release", "")
        args = self.wiz.build_args()
        self.assertFalse([a for a in args if a.startswith("--migrate-from")])
        self.assertFalse([a for a in args if a.startswith("--tool-tag")])

    def test_asking_twice_asks_for_the_same_thing(self):
        self.wiz.boxes["mime"].setChecked(True)
        self.assertEqual(self.wiz.build_args(), self.wiz.build_args())

    def test_every_flag_the_wizard_can_send_is_one_the_script_accepts(self):
        for key, box in self.wiz.boxes.items():
            box.setChecked(key in OPT_IN or key in REQUIRED_STAGES)
        self.wiz.migrate_from = "/games/Steam"
        self.wiz.tool_combo.addItem("9.0-3", "9.0-3")
        for arg in self.wiz.build_args()[1:]:
            self.assertIn(arg.split("=")[0], ACCEPTED_FLAGS, arg)


class SummaryTests(WizardCase):
    def test_the_summary_names_every_choice_that_was_made(self):
        found = self.root / "Steam"
        (found / "steamapps").mkdir(parents=True)
        self.wiz.migrate_from = str(found)
        self.wiz.tool_combo.addItem("9.0-3", "9.0-3")
        self.wiz.boxes["migrate-saves"].setChecked(True)
        self.wiz.boxes["desktop"].setChecked(False)
        self.goto(wizard.SetupWizard.PAGE_CONFIRM)

        text = self.wiz.summary.toPlainText()
        will_do, will_skip = text.split("Will skip:")
        self.assertIn("9.0-3", text)
        self.assertIn(str(found), text)
        self.assertIn(self.wiz.prefix_edit.text(), text)
        self.assertIn("Bring across saves and compatdata", will_do)
        self.assertIn("Add application menu entries", will_skip)

    def test_a_missing_installation_is_stated_rather_than_left_blank(self):
        self.goto(wizard.SetupWizard.PAGE_CONFIRM)
        text = self.wiz.summary.toPlainText()
        self.assertIn("(none found)", text)
        self.assertIn("(newest available)", text)
        self.assertIn("just the detected installation", text)

    def test_returning_to_the_confirmation_shows_the_new_choices(self):
        self.goto(wizard.SetupWizard.PAGE_CONFIRM)
        self.assertIn("  - Install the Proton build",
                      self.wiz.summary.toPlainText())
        self.goto(5)
        self.wiz.boxes["tool"].setChecked(False)
        self.goto(wizard.SetupWizard.PAGE_CONFIRM)
        text = self.wiz.summary.toPlainText()
        self.assertIn("Install the Proton build",
                      text.split("Will skip:")[1])

    def test_extra_library_folders_are_listed(self):
        extra = self.root / "Games"
        (extra / "steamapps").mkdir(parents=True)
        self.wiz._extra_paths = [str(extra)]
        self.goto(wizard.SetupWizard.PAGE_CONFIRM)
        self.assertIn(str(extra), self.wiz.summary.toPlainText())


class PermissionPageTests(WizardCase):
    flatpak = True

    def test_a_check_that_cannot_run_blocks_the_install(self):
        # A check that could not be made must never read as a check that passed.
        with patch.object(wizard.perms, "check",
                          side_effect=AttributeError("no such api")), \
                patch.object(wizard.perms, "missing_capabilities",
                             return_value=[]):
            self.wiz.refresh_perms()
        self.assertFalse(self.wiz._perm_ok)
        self.assertIn("AttributeError", self.wiz.perm_status.text())
        self.assertEqual(self.wiz.perm_status.property("tone"), "warning")

    def test_a_check_with_no_answer_blocks_even_when_nothing_failed(self):
        unknown = requirement("Wine prefix", self.prefix_root, "write", ok=None,
                              detail="the sandbox never replied")
        with patch.object(wizard.perms, "check", return_value=[unknown]), \
                patch.object(wizard.perms, "missing_capabilities",
                             return_value=[]):
            self.wiz.refresh_perms()
        self.assertFalse(self.wiz._perm_ok)
        self.assertIn("the sandbox never replied", self.wiz.perm_status.text())

    def test_a_check_with_no_answer_is_reported_alongside_a_failure(self):
        # Held back until the failures were cleared, an unanswered check only
        # showed up after the user had already granted everything named.
        denied = requirement("Steam library (Games)", self.root / "Games",
                             "read", ok=False)
        unknown = requirement("Wine prefix", self.prefix_root, "write", ok=None,
                              detail="the sandbox never replied")
        with patch.object(wizard.perms, "check",
                          return_value=[denied, unknown]), \
                patch.object(wizard.perms, "missing_capabilities",
                             return_value=[]):
            self.wiz.refresh_perms()

        self.assertFalse(self.wiz._perm_ok)
        self.assertIn("could not be run", self.wiz.perm_status.text())
        self.assertIn("the sandbox never replied", self.wiz.perm_status.text())

    def test_a_capability_probe_that_could_not_run_blocks_the_install(self):
        with patch.object(wizard.perms, "check", return_value=[]), \
                patch.object(
                    wizard.perms, "missing_capabilities",
                    side_effect=wizard.perms.ProbeUnavailable("no flatpak")):
            self.wiz.refresh_perms()

        self.assertFalse(self.wiz._perm_ok)
        self.assertIn("no flatpak", self.wiz.perm_status.text())

    def test_a_denied_folder_still_shows_when_only_the_capability_probe_failed(self):
        denied = requirement("Steam library (Games)", self.root / "Games",
                             "read", ok=False)
        with patch.object(wizard.perms, "check", return_value=[denied]), \
                patch.object(
                    wizard.perms, "missing_capabilities",
                    side_effect=wizard.perms.ProbeUnavailable("no flatpak")):
            self.wiz.refresh_perms()

        self.assertFalse(self.wiz._perm_ok)
        self.assertEqual(self.wiz._perm_missing, [denied])
        self.assertIn("1 folder(s) still unreachable",
                      self.wiz.perm_status.text())
        self.assertIn("no flatpak", self.wiz.perm_status.text())
        commands = self.command_rows()
        self.assertEqual(len(commands), 1)
        self.assertIn(str(self.root / "Games"), commands[0])
        self.assertEqual(self.wiz.perm_heading.text(),
                         wizard.PERM_TEXTS["missing"][0])

    def test_a_denied_folder_outranks_a_missing_capability_in_the_heading(self):
        denied = requirement("Steam library (Games)", self.root / "Games",
                             "read", ok=False)
        with patch.object(wizard.perms, "check", return_value=[denied]), \
                patch.object(wizard.perms, "missing_capabilities",
                             return_value=[("Controllers (raw HID)",
                                            "flatpak override --device=all")]):
            self.wiz.refresh_perms()

        self.assertEqual(self.wiz.perm_heading.text(),
                         wizard.PERM_TEXTS["missing"][0])
        self.assertIn("1 folder(s) still unreachable, 1 capability issue(s).",
                      self.wiz.perm_status.text())

    def test_only_an_unanswered_capability_probe_reads_as_unknown(self):
        with patch.object(wizard.perms, "check", return_value=[]), \
                patch.object(
                    wizard.perms, "missing_capabilities",
                    side_effect=wizard.perms.ProbeUnavailable("no flatpak")):
            self.wiz.refresh_perms()

        self.assertFalse(self.wiz._perm_ok)
        self.assertEqual(self.wiz.perm_heading.text(),
                         wizard.PERM_TEXTS["unknown"][0])
        self.assertIn("Could not verify sandbox access",
                      self.wiz.perm_status.text())
        self.assertEqual(self.command_rows(), [])

    def test_a_broken_capability_probe_is_not_taken_for_an_unreachable_sandbox(self):
        ok = requirement("Wine prefix", self.prefix_root, "write", ok=True)
        with patch.object(wizard.perms, "check", return_value=[ok]), \
                patch.object(wizard.perms, "missing_capabilities",
                             return_value=[]):
            self.goto(wizard.SetupWizard.PAGE_PERMS)
        self.assertTrue(self.wiz.next_btn.isEnabled())

        with patch.object(wizard.perms, "check", return_value=[]), \
                patch.object(wizard.perms, "missing_capabilities",
                             side_effect=AttributeError("renamed")):
            with self.assertRaises(AttributeError):
                self.wiz.refresh_perms()

        self.assertFalse(self.wiz._perm_ok)
        self.assertFalse(self.wiz.next_btn.isEnabled())

    def test_everything_reachable_unlocks_the_next_step(self):
        ok = requirement("Wine prefix", self.prefix_root, "write", ok=True)
        with patch.object(wizard.perms, "check", return_value=[ok]), \
                patch.object(wizard.perms, "missing_capabilities",
                             return_value=[]):
            self.goto(wizard.SetupWizard.PAGE_PERMS)
        self.assertTrue(self.wiz._perm_ok)
        self.assertEqual(self.wiz.perm_status.property("tone"), "success")
        self.assertTrue(self.wiz.next_btn.isEnabled())

    def test_an_unreachable_folder_is_named_with_the_command_that_shares_it(self):
        denied = requirement("Steam library (Games)", self.root / "Games",
                             "read", ok=False)
        with patch.object(wizard.perms, "check", return_value=[denied]), \
                patch.object(wizard.perms, "missing_capabilities",
                             return_value=[]):
            self.goto(wizard.SetupWizard.PAGE_PERMS)

        self.assertFalse(self.wiz._perm_ok)
        self.assertFalse(self.wiz.next_btn.isEnabled())
        self.assertIn("1 folder(s)", self.wiz.perm_status.text())
        commands = self.command_rows()
        self.assertEqual(len(commands), 1)
        self.assertIn(str(self.root / "Games"), commands[0])
        self.assertIn("flatpak override", commands[0])

    def test_a_missing_capability_is_reported_with_its_own_fix(self):
        with patch.object(wizard.perms, "check", return_value=[]), \
                patch.object(wizard.perms, "missing_capabilities",
                             return_value=[("Controllers (raw HID)",
                                            "flatpak override --device=all")]):
            self.goto(wizard.SetupWizard.PAGE_PERMS)
        self.assertFalse(self.wiz._perm_ok)
        self.assertIn("1 capability", self.wiz.perm_status.text())
        self.assertEqual(self.command_rows(),
                         ["flatpak override --device=all"])

    def test_re_checking_replaces_the_previous_answer(self):
        denied = requirement("Wine prefix", self.prefix_root, "write", ok=False)
        with patch.object(wizard.perms, "check", return_value=[denied]), \
                patch.object(wizard.perms, "missing_capabilities",
                             return_value=[]):
            self.goto(wizard.SetupWizard.PAGE_PERMS)
        self.assertTrue(self.command_rows())

        granted = requirement("Wine prefix", self.prefix_root, "write", ok=True)
        with patch.object(wizard.perms, "check", return_value=[granted]), \
                patch.object(wizard.perms, "missing_capabilities",
                             return_value=[]):
            self.wiz.recheck_btn.click()

        self.assertTrue(self.wiz._perm_ok)
        self.assertEqual(self.command_rows(), [])

    def test_a_second_failure_does_not_stack_on_top_of_the_first(self):
        denied = requirement("Wine prefix", self.prefix_root, "write", ok=False)
        with patch.object(wizard.perms, "check", return_value=[denied]), \
                patch.object(wizard.perms, "missing_capabilities",
                             return_value=[]):
            self.wiz.refresh_perms()
            first = len(self.command_rows())
            self.wiz.refresh_perms()
        self.assertEqual(len(self.command_rows()), first)

    def test_the_check_is_made_against_the_paths_chosen_earlier(self):
        chosen = self.root / "elsewhere-9999998"
        extra = self.root / "Games"
        (extra / "steamapps").mkdir(parents=True)
        self.wiz.prefix_edit.setText(str(chosen))
        self.wiz._extra_paths = [str(extra)]

        seen = {}

        def record(env, *_a, **_k):
            seen["prefix"] = Path(env.prefix_root)
            seen["extras"] = [Path(x) for x in env.extra_libraries]
            return []

        with patch.object(wizard.perms, "check", side_effect=record), \
                patch.object(wizard.perms, "missing_capabilities",
                             return_value=[]):
            self.wiz.refresh_perms()

        self.assertEqual(seen["prefix"], chosen)
        self.assertEqual(seen["extras"], [extra])

    def test_the_check_is_asked_about_the_proposed_environment(self):
        with patch.object(wizard.perms, "check", return_value=[]) as check, \
                patch.object(wizard.perms, "missing_capabilities",
                             return_value=[]) as caps:
            self.wiz.refresh_perms()
        proposed = check.call_args.args[0]
        self.assertEqual(proposed.flatpak, wizard.env.flatpak)
        self.assertEqual(proposed.flatpak_app, wizard.env.flatpak_app)
        self.assertIs(caps.call_args.kwargs["env"], proposed)

    def command_rows(self):
        return [row.command for row in
                self.wiz.perm_box.findChildren(wizard.CommandRow)]


class PermissionPageWordingTests(WizardCase):
    """What the page says above its list follows what the check found. It
    read "cannot reach these paths yet ... the install would fail partway
    through" above "The sandbox can reach everything it needs." once."""

    flatpak = True

    def page(self, reqs=(), caps=(), error=None):
        check = (patch.object(wizard.perms, "check", side_effect=error)
                 if error is not None else
                 patch.object(wizard.perms, "check", return_value=list(reqs)))
        with check, patch.object(wizard.perms, "missing_capabilities",
                                 return_value=list(caps)):
            self.goto(wizard.SetupWizard.PAGE_PERMS)
        w = self.wiz
        page = w.pages.widget(wizard.SetupWizard.PAGE_PERMS)
        howto = w.perm_howto.text() if w.perm_howto.isVisibleTo(page) else None
        return w.perm_heading.text(), w.perm_intro.text(), howto

    def test_everything_reachable_is_not_called_unreachable(self):
        ok = requirement("Wine prefix", self.prefix_root, "write", ok=True)

        head, intro, howto = self.page([ok])

        self.assertEqual(head, "The Steam sandbox can reach these folders")
        self.assertNotIn("cannot reach", intro)
        self.assertNotIn("fail", intro)
        self.assertIsNone(howto)

    def test_an_unreachable_folder_keeps_the_warning_and_the_commands(self):
        denied = requirement("Wine prefix", self.prefix_root, "write", ok=False)

        head, intro, howto = self.page([denied])

        self.assertEqual(head, "Flatpak needs permission for these folders")
        self.assertIn("cannot reach these paths yet", intro)
        self.assertIn("Run each command", howto)
        self.assertIn("Nothing else is granted", howto)

    def test_a_missing_capability_is_not_called_a_folder(self):
        head, intro, howto = self.page(
            caps=[("Controllers (raw HID)", "flatpak override --device=all")])

        self.assertEqual(head, "The Steam sandbox needs more permissions")
        self.assertNotIn("cannot reach", intro)
        self.assertIn("Run each command", howto)
        # The command grants a device, so "nothing else is granted" is not said.
        self.assertNotIn("Nothing else is granted", howto)

    def test_a_check_that_could_not_run_says_so_above_the_list(self):
        head, intro, howto = self.page(error=AttributeError("no such api"))

        self.assertEqual(head, "Sandbox access could not be checked")
        self.assertNotIn("cannot reach these paths", intro)
        self.assertIsNone(howto)

    def test_re_checking_rewrites_the_texts(self):
        denied = requirement("Wine prefix", self.prefix_root, "write", ok=False)
        self.page([denied])
        ok = requirement("Wine prefix", self.prefix_root, "write", ok=True)

        head, _intro, howto = self.page([ok])

        self.assertEqual(head, "The Steam sandbox can reach these folders")
        self.assertIsNone(howto)


class SignInPageWordingTests(WizardCase):
    def test_the_page_does_not_say_steam_is_downloading(self):
        # It opens before anything has been started: the client starts when
        # its button is pressed.
        self.goto(wizard.SetupWizard.PAGE_LOGIN)
        page = self.wiz.pages.widget(wizard.SetupWizard.PAGE_LOGIN)
        said = " ".join(label.text() for label in page.findChildren(QLabel))

        self.assertNotIn("Steam is downloading", said)
        self.assertNotIn("migrate your game library", said)
        self.assertIn(self.wiz.open_steam_btn.text().strip(), said)
        self.assertIn(self.wiz.signed_btn.text(), said)


class CommandRowTests(WizardCase):
    def test_the_command_is_shown_but_cannot_be_edited(self):
        row = wizard.CommandRow("flatpak override --user --filesystem=/games")
        box = row.findChild(wizard.QLineEdit)
        self.assertEqual(box.text(), row.command)
        self.assertTrue(box.isReadOnly())

    def test_copying_puts_the_command_on_the_clipboard_and_says_so(self):
        row = wizard.CommandRow("flatpak override --user --device=all")
        row.btn.click()
        self.assertEqual(wizard.QGuiApplication.clipboard().text(), row.command)
        self.assertEqual(row.btn.text(), "Copied")

    def test_the_confirmation_reverts_so_a_second_copy_still_reads(self):
        row = wizard.CommandRow("flatpak override --user")
        row.btn.click()
        self.assertEqual(row.btn.text(), "Copied")
        # The revert timer is owned by the button so a deleted row cannot
        # leave one behind. Fire it directly instead of waiting 1.4 seconds.
        from PyQt6.QtCore import QTimer
        timer, = row.btn.findChildren(QTimer)
        timer.stop()
        timer.timeout.emit()
        self.assertEqual(row.btn.text(), "Copy")


class InstallTests(WizardCase):
    def setUp(self):
        super().setUp()
        import winsteam.logs as logs_module
        self.process = self.enterContext(patch.object(logs_module, "QProcess"))
        self.write_config = self.enterContext(
            patch("winsteam.ui.wizard.write_config"))

    def started(self):
        return self.process.return_value.start.call_args

    def test_confirming_moves_to_the_install_page_and_starts_the_run(self):
        self.goto(wizard.SetupWizard.PAGE_CONFIRM)
        self.assertEqual(self.wiz.next_btn.text(), "Install now")
        self.wiz.next_btn.click()
        self.assertEqual(self.wiz.index, wizard.SetupWizard.PAGE_INSTALL)
        self.assertIsNone(self.wiz.proc)

        self.run_queued()
        self.assertIsNotNone(self.wiz.proc)
        program, args = self.started().args
        self.assertEqual(program, "sh")
        self.assertEqual(args[0], str(self.tools / "winsteam-setup.sh"))
        self.assertEqual(args[1:], self.wiz.build_args())

    def test_pressing_install_twice_only_starts_one_run(self):
        self.goto(wizard.SetupWizard.PAGE_CONFIRM)
        self.wiz.next_btn.click()
        self.wiz.next_btn.click()
        self.run_queued()
        self.assertEqual(self.process.call_count, 1)

    def test_nothing_is_touched_before_the_install_is_confirmed(self):
        self.goto(wizard.SetupWizard.PAGE_CONFIRM)
        self.assertFalse(self.write_config.called)
        self.assertFalse(self.process.called)

    def test_choices_that_cannot_be_written_stop_the_run_before_it_starts(self):
        self.write_config.side_effect = OSError(13, "Permission denied")
        with patch.object(wizard.QMessageBox, "warning") as warned:
            self.wiz.start_install()
        self.assertIsNone(self.started())
        self.assertEqual(warned.call_args.args[1], "Could not save settings")
        self.assertIn("Permission denied", warned.call_args.args[2])

    def test_the_choices_are_written_down_before_the_run_starts(self):
        extra = self.root / "Games"
        (extra / "steamapps").mkdir(parents=True)
        self.wiz._extra_paths = [str(extra)]
        self.wiz.start_install()
        updates = self.write_config.call_args.args[0]
        self.assertEqual(updates["WINSTEAM_PREFIX_ROOT"],
                         str(self.prefix_root))
        self.assertEqual(updates["WINSTEAM_LIBRARIES"], str(extra))

    def test_the_detected_installation_is_not_written_as_an_extra_folder(self):
        found = self.root / "Steam"
        (found / "steamapps").mkdir(parents=True)
        self.wiz.migrate_from = str(found)
        self.wiz._extra_paths = [str(found)]
        self.wiz.persist_choices()
        self.assertEqual(
            self.write_config.call_args.args[0]["WINSTEAM_LIBRARIES"], "")

    def test_several_library_folders_are_written_as_one_list(self):
        first = self.root / "Games"
        second = self.root / "More"
        for path in (first, second):
            (path / "steamapps").mkdir(parents=True)
        self.wiz._extra_paths = [str(first), str(second)]
        self.wiz.persist_choices()
        self.assertEqual(
            self.write_config.call_args.args[0]["WINSTEAM_LIBRARIES"],
            f"{first}:{second}")

    def test_a_blank_location_is_not_written_over_the_configured_one(self):
        self.wiz.prefix_edit.setText("")
        self.wiz.persist_choices()
        self.assertNotIn("WINSTEAM_PREFIX_ROOT",
                         self.write_config.call_args.args[0])

    def test_a_second_start_does_not_launch_a_second_run(self):
        self.wiz.start_install()
        self.wiz.start_install()
        self.assertEqual(self.process.call_count, 1)

    def test_the_wizard_is_pinned_while_the_install_runs(self):
        # Neither direction may be taken while a process is live, or the run
        # is left behind with nothing watching it.
        self.goto(wizard.SetupWizard.PAGE_INSTALL)
        self.wiz.start_install()
        self.assertFalse(self.wiz.next_btn.isEnabled())
        self.assertFalse(self.wiz.back_btn.isEnabled())
        self.wiz.back_btn.click()
        self.wiz.next_btn.click()
        self.assertEqual(self.wiz.index, wizard.SetupWizard.PAGE_INSTALL)

    def test_a_finished_install_waits_for_the_user_before_moving_on(self):
        self.goto(wizard.SetupWizard.PAGE_INSTALL)
        self.wiz.start_install()
        self.wiz._finished(0)

        self.assertEqual(self.wiz.index, wizard.SetupWizard.PAGE_INSTALL)
        self.assertTrue(self.wiz.installed_ok)
        self.assertAlmostEqual(self.wiz.bar.value(), 100)
        self.assertTrue(self.wiz.next_btn.isEnabled())
        self.assertEqual(self.wiz.next_btn.text(), "Continue")
        self.assertFalse(self.wiz.back_btn.isHidden())

        self.wiz.next_btn.click()
        self.assertEqual(self.wiz.index, wizard.SetupWizard.PAGE_LOGIN)

    def test_the_exit_code_is_recorded_in_the_log(self):
        self.goto(wizard.SetupWizard.PAGE_INSTALL)
        self.wiz.start_install()
        self.wiz._finished(3)
        self.assertIn("rc=3", self.wiz.log.toPlainText())

    def test_a_failed_install_offers_a_retry_and_will_not_move_on(self):
        self.goto(wizard.SetupWizard.PAGE_INSTALL)
        self.wiz.start_install()
        self.wiz._finished(1)

        self.assertFalse(self.wiz.installed_ok)
        self.assertEqual(self.wiz.next_btn.text(), "Retry")
        self.assertTrue(self.wiz.next_btn.isEnabled())

        self.wiz.next_btn.click()
        self.assertEqual(self.wiz.index, wizard.SetupWizard.PAGE_INSTALL)
        self.assertEqual(self.process.call_count, 2)

    def test_a_second_run_that_fails_is_retried_not_skipped(self):
        # The first run's success must not carry over to a run started
        # again from the summary: Next after that one fails retries setup.
        self.goto(wizard.SetupWizard.PAGE_INSTALL)
        self.wiz.start_install()
        self.wiz._finished(0)
        self.wiz.go_back()
        self.assertEqual(self.wiz.index, wizard.SetupWizard.PAGE_CONFIRM)
        self.wiz.next_btn.click()
        self.run_queued()
        self.wiz._finished(1)

        self.assertFalse(self.wiz.installed_ok)
        self.wiz.next_btn.click()

        self.assertEqual(self.wiz.index, wizard.SetupWizard.PAGE_INSTALL)
        self.assertEqual(self.process.call_count, 3)

    def test_the_install_can_be_reviewed_and_started_again_from_the_summary(self):
        self.goto(wizard.SetupWizard.PAGE_INSTALL)
        self.wiz.start_install()
        self.wiz._finished(1)
        self.wiz.go_back()
        self.assertEqual(self.wiz.index, wizard.SetupWizard.PAGE_CONFIRM)

        self.wiz.boxes["graphics"].setChecked(False)
        self.wiz.next_btn.click()
        self.run_queued()
        self.assertEqual(self.wiz.index, wizard.SetupWizard.PAGE_INSTALL)
        self.assertIn("--no-graphics", self.started().args[1])

    def test_the_command_that_was_run_is_the_first_thing_in_the_log(self):
        self.wiz.start_install()
        self.assertIn("winsteam-setup.sh",
                      self.wiz.log.toPlainText().splitlines()[0])

    def test_a_retry_starts_from_a_clean_log(self):
        self.wiz.start_install()
        self.wiz.log.appendPlainText("some old output")
        self.wiz._finished(1)
        self.wiz.start_install()
        self.assertNotIn("some old output", self.wiz.log.toPlainText())


class ClosingDuringInstallTests(WizardCase):
    """The real dialog, because this is about the window itself closing."""

    def setUp(self):
        super().setUp()
        import winsteam.logs as logs_module
        self.process = self.enterContext(patch.object(logs_module, "QProcess"))
        self.enterContext(patch("winsteam.ui.wizard.write_config"))
        self.dialog = wizard.SetupWizard()
        self.addCleanup(self.dialog.deleteLater)

    def answer(self, verdict):
        return patch.object(wizard.SetupWizard,
                            "confirm_close_during_install",
                            return_value=verdict)

    def test_closing_mid_install_does_not_abandon_the_run(self):
        self.dialog.start_install()
        running = self.dialog.proc

        with self.answer("keep"):
            self.dialog.close()

        self.assertIs(self.dialog.proc, running)
        self.assertFalse(running.kill.called)

    def test_escape_asks_the_same_question_the_close_button_does(self):
        self.dialog.start_install()
        running = self.dialog.proc

        with self.answer("keep"):
            self.dialog.reject()

        self.assertIs(self.dialog.proc, running)
        self.assertFalse(running.kill.called)

    def test_choosing_to_stop_leaves_nothing_running_behind(self):
        self.dialog.start_install()
        running = self.dialog.proc

        with self.answer("stop"):
            self.dialog.close()

        self.assertIsNone(self.dialog.proc)
        self.assertTrue(running.kill.called)

    def test_closing_with_no_install_running_asks_nothing(self):
        with patch.object(wizard.SetupWizard, "confirm_close_during_install",
                          side_effect=AssertionError("asked anyway")):
            self.dialog.close()
            self.dialog.reject()


class InstallNavigationTests(WizardCase):
    def setUp(self):
        super().setUp()
        import winsteam.logs as logs_module
        self.enterContext(patch.object(logs_module, "QProcess"))
        self.enterContext(patch("winsteam.ui.wizard.write_config"))

    def test_back_is_out_of_the_way_while_the_install_runs(self):
        # Greyed out but still on screen reads as "this might come back";
        # while a process is live it cannot.
        self.goto(wizard.SetupWizard.PAGE_INSTALL)
        self.wiz.start_install()

        self.assertTrue(self.wiz.back_btn.isHidden())

        self.wiz._finished(0)

        self.assertFalse(self.wiz.back_btn.isHidden())


class ProposedConfigurationTests(WizardCase):
    flatpak = True

    def test_the_check_never_reconfigures_the_running_process(self):
        chosen = self.root / "elsewhere-9999998"
        extra = self.root / "Games"
        (extra / "steamapps").mkdir(parents=True)
        before = (wizard.env.prefix_root, wizard.env.prefix,
                  wizard.env.steam_dir, list(wizard.env.extra_libraries))
        self.wiz.prefix_edit.setText(str(chosen))
        self.wiz._extra_paths = [str(extra)]

        with patch.object(wizard.perms, "check", return_value=[]), \
                patch.object(wizard.perms, "missing_capabilities",
                             return_value=[]):
            self.wiz.refresh_perms()

        self.assertEqual((wizard.env.prefix_root, wizard.env.prefix,
                          wizard.env.steam_dir,
                          list(wizard.env.extra_libraries)), before)

    def test_the_configuration_asked_about_is_consistent_with_itself(self):
        chosen = self.root / "elsewhere-9999998"
        self.wiz.prefix_edit.setText(str(chosen))
        seen = {}

        def record(proposed, *_a, **_k):
            seen["root"] = Path(proposed.prefix_root)
            seen["prefix"] = Path(proposed.prefix)
            seen["steam_dir"] = Path(proposed.steam_dir)
            return []

        with patch.object(wizard.perms, "check", side_effect=record), \
                patch.object(wizard.perms, "missing_capabilities",
                             return_value=[]):
            self.wiz.refresh_perms()

        self.assertEqual(seen["root"], chosen)
        self.assertEqual(seen["prefix"], chosen / "pfx")
        self.assertTrue(str(seen["steam_dir"]).startswith(str(chosen)))

    def test_a_typed_home_shortcut_is_resolved_before_it_is_used(self):
        self.wiz.prefix_edit.setText("~/winsteam-9999998")

        self.assertEqual(self.wiz.prefix_choice(),
                         Path.home() / "winsteam-9999998")
        self.assertNotIn("~", str(self.wiz.prefix_choice()))


class InstallOutputTests(WizardCase):
    def feed(self, text):
        for line in text.split("\n")[:-1]:
            self.wiz._install_line(line)

    def test_a_step_marker_becomes_the_headline(self):
        self.feed("@@STEP 3 12 Creating the wine prefix\n")
        self.assertEqual(self.wiz.stage_label.text(),
                         "Step 3 of 12, Creating the wine prefix")

    def test_a_percentage_marker_turns_the_bar_from_busy_into_a_measure(self):
        self.wiz.bar.setBusy(True)
        self.feed("@@PCT 45\n")
        self.assertFalse(self.wiz.bar._busy)
        self.assertAlmostEqual(self.wiz.bar.value(), 45)

    def test_a_result_marker_becomes_the_current_detail(self):
        self.feed("@@DONE ok prefix created\n")
        self.assertEqual(self.wiz.substep.text(), "prefix created")

    def test_markers_are_kept_out_of_the_log(self):
        self.feed("@@STEP 1 2 Starting\n@@PCT 10\n@@DONE ok fine\nreal output\n")
        log = self.wiz.log.toPlainText()
        self.assertIn("real output", log)
        for marker in ("@@STEP", "@@PCT", "@@DONE"):
            self.assertNotIn(marker, log)

    def test_ordinary_output_is_logged_in_full_and_summarised_short(self):
        long_line = "x" * 400
        self.feed(long_line + "\n")
        self.assertIn(long_line, self.wiz.log.toPlainText())
        self.assertEqual(len(self.wiz.substep.text()), 120)

    def test_blank_lines_do_not_wipe_the_current_detail(self):
        self.feed("something happened\n")
        self.feed("\n   \n")
        self.assertEqual(self.wiz.substep.text(), "something happened")


    def test_a_completion_marker_with_no_message_is_not_echoed_raw(self):
        for line in ("@@DONE ok", "@@DONE fail", "@@DONE ok "):
            with self.subTest(line=line):
                self.wiz.substep.setText("working")
                self.feed(line + "\n")

                self.assertNotIn("@@DONE", self.wiz.substep.text())
                self.assertNotIn("@@DONE", self.wiz.log.toPlainText())

    def test_a_completion_marker_with_a_message_still_shows_it(self):
        self.feed("@@DONE ok graphics installed\n")

        self.assertEqual(self.wiz.substep.text(), "graphics installed")


    def test_progress_survives_a_line_split_across_two_reads(self):
        self.feed("@@PCT 20\n")
        self.feed("@@PCT 80\n")
        self.assertAlmostEqual(self.wiz.bar.value(), 80)


class SignInTests(WizardCase):
    def setUp(self):
        super().setUp()
        self.script = self.tools / "run-winsteam-safe.sh"
        self.script.write_text("#!/bin/sh\n")
        self.runner = self.enterContext(patch.object(wizard, "Runner"))
        # What a real Runner says of a client nobody stopped; a Mock's own
        # attribute would be a truthy answer.
        self.runner.return_value.ended_by_stop = False
        self.output = self.enterContext(patch.object(wizard, "OutputDialog"))

    def status(self, payload):
        return patch.object(wizard.login_module, "status",
                            return_value=payload)

    def test_opening_the_client_runs_the_wrapper_and_keeps_its_output(self):
        self.wiz._open_client()
        program, args = self.runner.return_value.start.call_args.args
        self.assertEqual(program, "sh")
        self.assertEqual(args, [str(self.script)])
        self.assertIn(str(self.script), self.wiz.log.toPlainText())

    def test_a_missing_wrapper_is_reported_instead_of_being_run(self):
        self.script.unlink()
        self.wiz._open_client()
        self.assertFalse(self.runner.called)
        self.assertIn(str(self.script), self.wiz.login_note.text())
        self.assertEqual(self.wiz.login_note.property("tone"), "warning")

    def test_a_client_that_does_not_start_shows_what_it_printed(self):
        self.wiz._client_launch_finished(False, 1, 0.4, "could not open display")
        self.assertTrue(self.output.return_value.exec.called)
        self.assertEqual(self.wiz.login_note.property("tone"), "warning")

    def test_a_client_that_starts_says_nothing(self):
        self.wiz._client_launch_finished(True, 0, 30.0, "")
        self.assertFalse(self.output.called)

    def test_a_client_the_wizard_closed_itself_is_not_one_that_did_not_start(self):
        # After "I've signed in" the wizard stops the client; the wrapper
        # then ends with the stop's code, 70 seconds after it started.
        self.wiz._open_client()
        with patch.object(wizard.subprocess, "run",
                          return_value=completed()):
            self.wiz._stop_client()

        self.wiz._client_launch_finished(False, 15, 70.0, "ITER=2 RC=137")

        self.assertFalse(self.output.called)
        self.assertNotEqual(self.wiz.login_note.property("tone"), "warning")

    def test_a_client_opened_again_after_that_is_reported_again(self):
        self.wiz._open_client()
        with patch.object(wizard.subprocess, "run",
                          return_value=completed()):
            self.wiz._stop_client()
        self.wiz._open_client()

        self.wiz._client_launch_finished(False, 1, 0.4, "could not open display")

        self.assertTrue(self.output.return_value.exec.called)

    def test_a_stop_that_fails_still_marks_the_end_as_the_wizards_doing(self):
        # The forced stop is what ends the wrapper then; its end is no
        # failed start either.
        self.wiz._open_client()
        with patch.object(wizard.subprocess, "run",
                          side_effect=[completed(returncode=1), completed()]):
            self.wiz._stop_client()

        self.wiz._client_launch_finished(False, 137, 70.0, "")

        self.assertFalse(self.output.called)

    def test_a_client_somebody_else_stopped_later_did_start(self):
        # Started here, closed later with Force Kill or winsteam-stop.sh:
        # the wrapper ends by a signal.
        self.wiz._open_client()
        self.wiz._client_runner.ended_by_stop = True

        self.wiz._client_launch_finished(False, 15, 3600.0,
                                         "[ended by signal 15]")

        self.assertFalse(self.output.called)
        self.assertNotEqual(self.wiz.login_note.property("tone"), "warning")

    def test_a_wrapper_that_fails_by_itself_after_a_while_is_still_reported(self):
        self.wiz._open_client()
        self.wiz._client_runner.ended_by_stop = False

        self.wiz._client_launch_finished(False, 2, 3600.0, "NOT LAUNCHING")

        self.assertTrue(self.output.return_value.exec.called)

    def test_signing_in_is_not_taken_on_trust(self):
        self.goto(wizard.SetupWizard.PAGE_LOGIN)
        with self.status({"signed_in": False}):
            self.wiz.signed_btn.click()
        self.assertTrue(self.wiz.signed_btn.isEnabled())
        self.assertFalse(self.wiz.login_bar.isVisibleTo(self.wiz.pages))
        self.assertEqual(self.wiz.login_note.property("tone"), "warning")
        self.assertEqual(self.queued(), [])

    def test_a_login_check_that_fails_is_not_read_as_a_login(self):
        with patch.object(wizard.login_module, "status",
                          side_effect=OSError("gone")):
            self.assertEqual(self.wiz.login_status(), {})
            self.wiz.confirm_login()
        self.assertTrue(self.wiz.signed_btn.isEnabled())
        self.assertEqual(self.queued(), [])

    def test_a_signed_in_account_is_named_and_the_button_stops_repeating(self):
        payload = {"signed_in": True,
                   "matched": [{"persona": "Ada", "account": "ada_l"}]}
        with self.status(payload):
            self.wiz.confirm_login()
        self.assertIn("Ada", self.wiz.login_note.text())
        self.assertFalse(self.wiz.signed_btn.isEnabled())
        self.assertEqual(self.wiz.login_note.property("tone"), "success")

    def test_an_account_with_no_display_name_still_reads_sensibly(self):
        with self.status({"signed_in": True, "matched": []}):
            self.wiz.confirm_login()
        self.assertIn("your account", self.wiz.login_note.text())

    def test_confirming_the_login_queues_the_finishing_steps(self):
        with self.status({"signed_in": True, "matched": [{"account": "ada"}]}):
            self.wiz.confirm_login()
        self.assertEqual(self.queued(), [self.wiz.run_finishing])


class FinishingTests(WizardCase):
    def setUp(self):
        super().setUp()
        self.goto(wizard.SetupWizard.PAGE_LOGIN)
        self.calls = []

    def shell(self, results):
        """Answer each subprocess call in turn from the given results."""

        def run(cmd, **_kwargs):
            self.calls.append(list(cmd))
            return results[min(len(self.calls) - 1, len(results) - 1)]

        return patch.object(wizard.subprocess, "run", side_effect=run)

    def commands(self):
        return [" ".join(c) for c in self.calls]

    def test_a_clean_finish_walks_the_steps_and_lands_on_the_last_page(self):
        with self.shell([completed("done\n")]):
            self.wiz.run_finishing()
        self.assertEqual(self.wiz.index, wizard.SetupWizard.PAGE_DONE)
        self.assertAlmostEqual(self.wiz.login_bar.value(), 100)
        self.assertFalse(self.wiz._finishing)

    def test_the_client_is_stopped_before_anything_is_migrated(self):
        self.wiz.boxes["migrate-launchopts"].setChecked(True)
        with self.shell([completed()]):
            self.wiz.run_finishing()
        self.assertIn("winsteam-stop.sh", self.commands()[0])
        self.assertTrue(any("winsteam_migrate.py" in c
                            for c in self.commands()[1:]))

    def test_a_client_that_ignores_the_first_stop_is_forced(self):
        with self.shell([completed(returncode=1), completed()]):
            self.assertEqual(self.wiz._stop_client(), "force-stopped")
        self.assertEqual(len(self.calls), 2)
        self.assertNotIn("--force", self.calls[0])
        self.assertIn("--force", self.calls[1])

    def test_a_client_that_will_not_stop_is_raised_rather_than_ignored(self):
        # Migrating while the client is up loses the changes, so this has to
        # be an error and not a note.
        with self.shell([completed(returncode=1, stdout="steam.exe alive\n")]):
            with self.assertRaises(RuntimeError) as raised:
                self.wiz._stop_client()
        self.assertIn("steam.exe alive", str(raised.exception))

    def test_a_client_that_stops_straight_away_is_not_forced(self):
        with self.shell([completed()]):
            self.assertEqual(self.wiz._stop_client(), "done")
        self.assertEqual(len(self.calls), 1)

    def test_migrating_launch_options_reports_its_last_word(self):
        with self.shell([completed("reading config\n\n42 games updated\n")]):
            self.assertEqual(self.wiz._migrate_launchopts(), "42 games updated")

    def test_migrating_nothing_reports_nothing(self):
        with self.shell([completed("")]):
            self.assertEqual(self.wiz._migrate_launchopts(), "")

    def test_the_rescan_runs_the_library_stage_and_nothing_else(self):
        with self.shell([completed()]):
            self.wiz._rescan()
        args = self.calls[0]
        self.assertIn("--library", args)
        for key, on in STAGE_DEFAULTS.items():
            if key == "library":
                self.assertNotIn("--no-library", args)
            elif on:
                self.assertIn(f"--no-{key}", args, key)
            else:
                self.assertNotIn(f"--no-{key}", args, key)
                self.assertNotIn(f"--{key}", args, key)

    def test_the_rescan_only_sends_flags_the_script_accepts(self):
        with self.shell([completed()]):
            self.wiz._rescan()
        for arg in self.calls[0][2:]:
            if arg.startswith("--"):
                self.assertIn(arg.split("=")[0], ACCEPTED_FLAGS, arg)

    def test_a_rescan_is_the_setup_run_alone(self):
        with self.shell([completed()]):
            self.assertEqual(self.wiz._rescan(), "done")
        self.assertEqual(len(self.calls), 1)
        self.assertIn("winsteam-setup.sh", self.calls[0][1])

    def test_a_rescan_that_fails_says_why_and_does_not_list_anything(self):
        with self.shell([completed(returncode=2, stderr="no such library\n")]):
            message = self.wiz._rescan()
        self.assertIn("could not re-attach libraries", message)
        self.assertIn("no such library", message)
        self.assertEqual(len(self.calls), 1)

    def test_the_finishing_run_happens_once_however_often_it_is_asked_for(self):
        self.wiz._finishing = True
        with self.shell([completed()]):
            self.wiz.run_finishing()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.wiz.index, wizard.SetupWizard.PAGE_LOGIN)


class DonePageTests(WizardCase):
    def setUp(self):
        super().setUp()
        self.output = self.enterContext(patch.object(wizard, "OutputDialog"))

    def test_launching_the_client_closes_the_wizard_behind_it(self):
        (self.tools / "run-winsteam-safe.sh").write_text("#!/bin/sh\n")
        with patch.object(wizard, "Runner"):
            self.wiz._launch_client_and_close()
        self.assertTrue(self.wiz.accept.called)

    def from_launcher(self, visible=True):
        """The wizard as the launcher opens it: the launcher is its parent."""
        owner = MagicMock()
        owner.isVisible.return_value = visible
        self.wiz.parent = lambda: owner
        return owner

    def test_from_the_launcher_the_launcher_is_brought_forward_not_started(self):
        # The wizard is only ever opened from the launcher, so "Open the
        # game launcher" used to put a second launcher beside the first.
        owner = self.from_launcher()
        with patch.object(wizard.subprocess, "Popen") as popen:
            self.wiz._launch_launcher_and_close()

        popen.assert_not_called()
        self.assertTrue(self.wiz.accept.called)
        owner.raise_.assert_called_once_with()
        owner.activateWindow.assert_called_once_with()

    def test_from_the_launcher_the_client_is_started_by_the_launcher(self):
        # Its output belongs in the Run Log, and its end to a window that
        # is still there.
        owner = self.from_launcher()
        (self.tools / "run-winsteam-safe.sh").write_text("#!/bin/sh\n")
        with patch.object(wizard, "Runner") as runner:
            self.wiz._launch_client_and_close()

        runner.assert_not_called()
        self.assertTrue(self.wiz.accept.called)
        owner.launch_client.assert_not_called()      # not before this closes
        self.timer.singleShot.assert_called_with(0, owner.launch_client)

    def test_a_launcher_that_is_not_on_screen_is_not_relied_on(self):
        self.from_launcher(visible=False)
        proc = MagicMock()
        proc.communicate.side_effect = subprocess.TimeoutExpired("python3", 3)
        with patch.object(wizard.subprocess, "Popen", return_value=proc) as popen:
            self.wiz._launch_launcher_and_close()

        popen.assert_called_once()
        self.assertTrue(self.wiz.accept.called)

    def test_a_parent_that_is_no_launcher_changes_nothing(self):
        widget = QWidget()
        self.addCleanup(widget.deleteLater)
        widget.show()
        self.assertTrue(widget.isVisible())
        self.wiz.parent = lambda: widget

        self.assertIsNone(self.wiz._launcher_window())

    def test_without_a_parent_there_is_no_launcher_window(self):
        self.assertIsNone(self.wiz._launcher_window())

    def test_a_launcher_that_will_not_start_keeps_the_wizard_open(self):
        with patch.object(wizard.subprocess, "Popen",
                          side_effect=OSError("no python3")):
            self.wiz._launch_launcher_and_close()
        self.assertTrue(self.output.return_value.exec.called)
        self.assertFalse(self.wiz.accept.called)

    def test_a_launcher_that_dies_immediately_is_reported(self):
        proc = MagicMock()
        proc.communicate.return_value = (b"Traceback: no display\n",)
        proc.returncode = 1
        with patch.object(wizard.subprocess, "Popen", return_value=proc):
            self.wiz._launch_launcher_and_close()
        self.assertTrue(self.output.return_value.exec.called)
        self.assertFalse(self.wiz.accept.called)

    def test_a_launcher_that_keeps_running_closes_the_wizard(self):
        proc = MagicMock()
        proc.communicate.side_effect = subprocess.TimeoutExpired("python3", 3)
        with patch.object(wizard.subprocess, "Popen", return_value=proc):
            self.wiz._launch_launcher_and_close()
        self.assertFalse(self.output.called)
        self.assertTrue(self.wiz.accept.called)

    def test_the_launcher_is_started_detached_from_the_wizard(self):
        proc = MagicMock()
        proc.communicate.side_effect = subprocess.TimeoutExpired("python3", 3)
        with patch.object(wizard.subprocess, "Popen", return_value=proc) as popen:
            self.wiz._launch_launcher_and_close()
        self.assertEqual(popen.call_args.args[0],
                         ["python3", str(self.tools / "winsteam_launcher.py")])
        self.assertTrue(popen.call_args.kwargs["start_new_session"])


class ConstructionTests(WizardCase):
    """The wizard is the whole first-run flow, so it has to open."""

    def test_the_wizard_can_be_constructed(self):
        dialog = wizard.SetupWizard()
        self.addCleanup(dialog.deleteLater)
        self.assertTrue(dialog.windowTitle())

    def test_the_welcome_and_done_pages_build(self):
        dialog = wizard.SetupWizard()
        self.addCleanup(dialog.deleteLater)
        for builder in (dialog.page_welcome, dialog.page_done):
            page, _layout = builder(), None
            self.assertIsNotNone(page)

    def test_the_state_later_steps_read_is_declared_on_construction(self):
        dialog = wizard.SetupWizard()
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(
            (dialog.migrate_full, dialog._stopping_client, dialog._finishing,
             dialog._problems, dialog._signed_in, dialog._client_runner),
            (False, False, False, [], True, None))

    def test_every_field_the_stand_in_seeds_is_on_a_real_wizard(self):
        # make_wizard seeds by hand what __init__ declares; a field it
        # seeds that the wizard no longer has is a stand-in gone stale.
        dialog = wizard.SetupWizard()
        self.addCleanup(dialog.deleteLater)
        for name in vars(self.wiz):
            with self.subTest(name=name):
                self.assertTrue(hasattr(dialog, name))

    def test_no_page_builder_reaches_for_a_helper_that_is_gone(self):
        dialog = wizard.SetupWizard()
        self.addCleanup(dialog.deleteLater)
        for name in dir(dialog):
            if name.startswith("page_"):
                with self.subTest(page=name):
                    getattr(dialog, name)()


class FinishingSequenceTests(WizardCase):
    def test_a_client_that_will_not_stop_halts_the_sequence(self):
        wiz = self.wiz
        calls = []

        def stop():
            calls.append("stop")
            raise RuntimeError("Steam is still running: nope")

        wiz._stop_client = stop
        wiz._migrate_launchopts = lambda: calls.append("migrate") or ""
        wiz._rescan = lambda: calls.append("rescan") or ""
        wiz.run_finishing()
        # Migrating under a live client loses the changes it just wrote.
        self.assertEqual(calls, ["stop"])
        self.assertFalse(wiz._finishing)
        self.assertIn("still running", wiz.login_note.text())

    def test_a_clean_stop_runs_every_step(self):
        wiz = self.wiz
        wiz.boxes["migrate-launchopts"].setChecked(True)
        calls = []
        wiz._stop_client = lambda: calls.append("stop") or "done"
        wiz._migrate_launchopts = lambda: calls.append("migrate") or ""
        wiz._rescan = lambda: calls.append("rescan") or ""
        wiz.go_next = lambda: calls.append("next")
        wiz.run_finishing()
        self.assertEqual(calls, ["stop", "migrate", "rescan", "next"])


class BetaBranchTests(WizardCase):
    """The branch is changed only when the box says something else than
    the client in the chosen prefix is on."""

    def put_on_beta(self, prefix_root, branch="publicbeta"):
        package = (Path(prefix_root) / "pfx" / "drive_c" / "Program Files (x86)"
                   / "Steam" / "package")
        package.mkdir(parents=True, exist_ok=True)
        (package / "beta").write_text(branch + "\n")

    def beta_flags(self):
        return [a for a in self.wiz.build_args() if a in ("--beta", "--no-beta")]

    def test_a_client_on_stable_left_alone_gets_no_branch_flag(self):
        self.goto(wizard.SetupWizard.PAGE_STAGES)
        self.assertFalse(self.wiz.boxes["beta"].isChecked())
        self.assertEqual(self.beta_flags(), [])

    def test_a_client_on_the_beta_shows_ticked_and_stays_there(self):
        self.put_on_beta(self.prefix_root)
        self.goto(wizard.SetupWizard.PAGE_STAGES)
        self.assertTrue(self.wiz.boxes["beta"].isChecked())
        self.assertEqual(self.beta_flags(), [])

    def test_unticking_a_client_on_the_beta_takes_it_to_stable(self):
        self.put_on_beta(self.prefix_root)
        self.goto(wizard.SetupWizard.PAGE_STAGES)
        self.wiz.boxes["beta"].setChecked(False)
        self.assertEqual(self.beta_flags(), ["--no-beta"])

    def test_ticking_a_client_on_stable_puts_it_on_the_beta(self):
        self.goto(wizard.SetupWizard.PAGE_STAGES)
        self.wiz.boxes["beta"].setChecked(True)
        self.assertEqual(self.beta_flags(), ["--beta"])

    def test_a_box_changed_by_hand_survives_coming_back_to_the_page(self):
        self.goto(wizard.SetupWizard.PAGE_STAGES)
        self.wiz.boxes["beta"].setChecked(True)
        self.goto(wizard.SetupWizard.PAGE_STAGES - 1)
        self.goto(wizard.SetupWizard.PAGE_STAGES)
        self.assertTrue(self.wiz.boxes["beta"].isChecked())
        self.assertEqual(self.beta_flags(), ["--beta"])

    def test_another_prefix_chosen_is_the_one_read(self):
        self.goto(wizard.SetupWizard.PAGE_STAGES)
        other = self.root / "elsewhere" / "prefix-9999997"
        self.put_on_beta(other)
        self.goto(3)
        self.wiz.prefix_edit.setText(str(other))
        self.goto(wizard.SetupWizard.PAGE_STAGES)
        self.assertTrue(self.wiz.boxes["beta"].isChecked())
        self.assertEqual(self.beta_flags(), [])

    def test_a_box_shown_ticked_follows_a_prefix_on_stable_chosen_after(self):
        self.put_on_beta(self.prefix_root)
        self.goto(wizard.SetupWizard.PAGE_STAGES)
        self.assertTrue(self.wiz.boxes["beta"].isChecked())
        self.goto(3)
        self.wiz.prefix_edit.setText(str(self.root / "elsewhere" / "prefix-9999997"))
        self.goto(wizard.SetupWizard.PAGE_STAGES)
        self.assertFalse(self.wiz.boxes["beta"].isChecked())
        self.assertEqual(self.beta_flags(), [])

    def test_an_empty_branch_file_is_stable(self):
        self.put_on_beta(self.prefix_root, branch="")
        self.goto(wizard.SetupWizard.PAGE_STAGES)
        self.assertFalse(self.wiz.boxes["beta"].isChecked())
        self.assertEqual(self.beta_flags(), [])


class FinishingLaunchOptionsTests(WizardCase):
    """The launch options are brought across after the sign-in only when
    their box was ticked, and the page names the step while it runs."""

    def run_steps(self):
        wiz = self.wiz
        calls, notes = [], []
        wiz._stop_client = lambda: calls.append("stop") or "done"

        def migrate():
            calls.append("migrate")
            notes.append(wiz.login_note.text())
            return ""

        wiz._migrate_launchopts = migrate
        wiz._rescan = lambda: calls.append("rescan") or ""
        wiz.go_next = lambda: calls.append("next")
        wiz.run_finishing()
        return calls, notes

    def test_an_unticked_box_brings_nothing_across(self):
        self.assertFalse(self.wiz.boxes["migrate-launchopts"].isChecked())
        calls, _notes = self.run_steps()
        self.assertEqual(calls, ["stop", "rescan", "next"])

    def test_a_ticked_box_brings_them_across_and_says_so(self):
        self.wiz.boxes["migrate-launchopts"].setChecked(True)
        calls, notes = self.run_steps()
        self.assertEqual(calls, ["stop", "migrate", "rescan", "next"])
        self.assertEqual(notes, ["Bringing across launch options..."])

    def test_no_subprocess_runs_the_migration_when_unticked(self):
        self.goto(wizard.SetupWizard.PAGE_LOGIN)
        commands = []

        def run(cmd, **_kwargs):
            commands.append(" ".join(cmd))
            return completed("done\n")

        with patch.object(wizard.subprocess, "run", side_effect=run):
            self.wiz.run_finishing()
        self.assertTrue(commands)
        self.assertFalse([c for c in commands if "winsteam_migrate.py" in c])
        self.assertEqual(self.wiz.index, wizard.SetupWizard.PAGE_DONE)


class WizardClientOutlivesTests(WizardCase):
    """The client the sign-in page starts has a log file of its own, so
    closing the wizard or the launcher does not end it."""

    def setUp(self):
        super().setUp()
        (self.tools / "run-winsteam-safe.sh").write_text("#!/bin/sh\n")
        self.runner = self.enterContext(patch.object(wizard, "Runner"))

    def test_the_client_is_started_with_a_log_file_in_the_log_directory(self):
        self.wiz._open_client()
        kwargs = self.runner.call_args.kwargs
        self.assertEqual(kwargs["log_path"],
                         wizard.env.log_dir / "winsteam-wizard-client.log")
        self.assertEqual(wizard.WIZARD_CLIENT_LOG, "winsteam-wizard-client.log")

    def test_its_lines_still_reach_the_install_log(self):
        self.wiz._open_client()
        self.runner.call_args.kwargs["on_output"]("Steam> loaded")
        self.assertIn("Steam> loaded", self.wiz.log.toPlainText())


class FinishWithoutSignInTests(WizardCase):
    """A way on from the sign-in page without an account."""

    def setUp(self):
        super().setUp()
        self.goto(wizard.SetupWizard.PAGE_LOGIN)

    def steps(self):
        wiz = self.wiz
        calls = []
        wiz._stop_client = lambda: calls.append("stop") or "done"
        wiz._migrate_launchopts = lambda: calls.append("migrate") or ""
        wiz._rescan = lambda: calls.append("rescan") or ""
        return calls

    def test_the_way_on_is_offered_only_after_the_check_found_no_one(self):
        self.assertFalse(self.wiz.skip_login_btn.isVisibleTo(self.wiz.pages))
        with patch.object(wizard.login_module, "status",
                          return_value={"signed_in": False}):
            self.wiz.confirm_login()
        self.assertTrue(self.wiz.skip_login_btn.isVisibleTo(self.wiz.pages))
        self.assertIn("finish without signing in", self.wiz.login_note.text())

    def test_a_found_account_does_not_offer_it(self):
        with patch.object(wizard.login_module, "status",
                          return_value={"signed_in": True, "matched": []}):
            self.wiz.confirm_login()
        self.assertFalse(self.wiz.skip_login_btn.isVisibleTo(self.wiz.pages))

    def test_finishing_without_it_skips_only_the_launch_options(self):
        self.wiz.boxes["migrate-launchopts"].setChecked(True)
        calls = self.steps()
        self.wiz.skip_login_btn.click()
        self.assertEqual(calls, ["stop", "rescan"])
        self.assertEqual(self.wiz.index, wizard.SetupWizard.PAGE_DONE)
        self.assertFalse(self.wiz.signed_btn.isEnabled())

    def test_the_last_page_says_the_sign_in_is_still_to_come(self):
        self.steps()
        self.wiz.finish_without_login()
        self.assertEqual(self.wiz.done_note.text(), wizard.NOT_SIGNED_IN_NOTE)
        self.assertIn("Windows Steam asks for it when it starts",
                      wizard.NOT_SIGNED_IN_NOTE)

    def test_with_the_launch_options_box_it_says_they_wait_too(self):
        self.wiz.boxes["migrate-launchopts"].setChecked(True)
        self.steps()
        self.wiz.finish_without_login()
        self.assertEqual(self.wiz.done_note.text(),
                         wizard.NOT_SIGNED_IN_NOTE + " "
                         + wizard.LAUNCHOPTS_LATER_NOTE)

    def test_after_a_sign_in_the_last_page_says_nothing_more(self):
        self.steps()
        self.wiz.run_finishing()
        self.assertEqual(self.wiz.done_note.text(), "")

    def test_a_stop_that_fails_gives_the_button_back(self):
        wiz = self.wiz

        def stop():
            raise RuntimeError("Steam is still running: nope")

        wiz._stop_client = stop
        wiz.finish_without_login()
        self.assertTrue(wiz.skip_login_btn.isEnabled())
        self.assertEqual(wiz.index, wizard.SetupWizard.PAGE_LOGIN)


class FinishingProblemTests(WizardCase):
    """A finishing step that did not do its work is said on the last
    page; the sign-in page's note, which named it, is left at once."""

    def setUp(self):
        super().setUp()
        self.goto(wizard.SetupWizard.PAGE_LOGIN)
        self.calls = []

    def shell(self, answer):
        """Answer each subprocess call with answer(command)."""

        def run(cmd, **_kwargs):
            self.calls.append(list(cmd))
            return answer(" ".join(cmd))

        return patch.object(wizard.subprocess, "run", side_effect=run)

    @staticmethod
    def library_fails(cmd):
        if "winsteam-setup.sh" in cmd:
            return completed("  stage library\n", returncode=2,
                             stderr="FAILED: verification failed\n")
        return completed("done\n")

    def test_a_library_that_was_not_re_attached_is_said_on_the_last_page(self):
        with self.shell(self.library_fails):
            self.wiz.run_finishing()
        self.assertEqual(self.wiz.index, wizard.SetupWizard.PAGE_DONE)
        self.assertEqual(
            self.wiz.done_note.text(),
            "Refreshing the library did not work: could not re-attach "
            "libraries: FAILED: verification failed. Run first-time setup "
            "again from Settings to try it again.")
        self.assertEqual(self.wiz.done_note.property("tone"), "warning")

    def test_a_clean_finish_says_nothing_on_the_last_page(self):
        with self.shell(lambda _cmd: completed("done\n")):
            self.wiz.run_finishing()
        self.assertEqual(self.wiz.index, wizard.SetupWizard.PAGE_DONE)
        self.assertEqual(self.wiz.done_note.text(), "")
        self.assertEqual(self.wiz.done_note.property("tone"), "muted")
        self.assertEqual(self.wiz._problems, [])

    def test_a_second_finish_does_not_repeat_the_first_ones_problem(self):
        with self.shell(self.library_fails):
            self.wiz.run_finishing()
        self.goto(wizard.SetupWizard.PAGE_LOGIN)
        with self.shell(lambda _cmd: completed("done\n")):
            self.wiz.run_finishing()
        self.assertEqual(self.wiz.done_note.text(), "")
        self.assertEqual(self.wiz.done_note.property("tone"), "muted")

    def test_the_note_without_a_sign_in_keeps_the_page_s_dim_tone(self):
        with self.shell(lambda _cmd: completed("done\n")):
            self.wiz.finish_without_login()
        self.assertEqual(self.wiz.done_note.text(), wizard.NOT_SIGNED_IN_NOTE)
        self.assertEqual(self.wiz.done_note.property("tone"), "muted")

    def test_the_rescan_says_a_failure_is_a_problem_and_a_success_is_not(self):
        with self.shell(self.library_fails):
            failed = self.wiz._rescan()
        with self.shell(lambda _cmd: completed("done\n")):
            fine = self.wiz._rescan()
        self.assertIsInstance(failed, wizard.StepProblem)
        self.assertEqual(failed, "could not re-attach libraries: FAILED: "
                                 "verification failed")
        self.assertNotIsInstance(fine, wizard.StepProblem)

    def test_a_migration_that_failed_gives_its_reason_not_its_count(self):
        with self.shell(lambda _cmd: completed(
                "  111  -dx11\n\nwrote LaunchOptions for 0 game(s)\n",
                returncode=1,
                stderr="\nsteam.exe is running; it rewrites localconfig.vdf "
                       "on exit. Stop it first.\n")):
            out = self.wiz._migrate_launchopts()
        self.assertIsInstance(out, wizard.StepProblem)
        self.assertEqual(out, "not every game's launch options came across: "
                              "steam.exe is running; it rewrites "
                              "localconfig.vdf on exit. Stop it first.")

    def test_a_migration_that_failed_silently_still_says_so(self):
        with self.shell(lambda _cmd: completed("", returncode=1)):
            out = self.wiz._migrate_launchopts()
        self.assertEqual(out, "not every game's launch options came across: "
                              "failed")

    def test_a_migration_that_worked_is_no_problem(self):
        with self.shell(lambda _cmd: completed("wrote LaunchOptions for 2 game(s)\n")):
            out = self.wiz._migrate_launchopts()
        self.assertEqual(out, "wrote LaunchOptions for 2 game(s)")
        self.assertNotIsInstance(out, wizard.StepProblem)

    def test_a_failed_migration_reaches_the_last_page(self):
        self.wiz.boxes["migrate-launchopts"].setChecked(True)

        def answer(cmd):
            if "winsteam_migrate.py" in cmd:
                return completed("wrote LaunchOptions for 1 game(s)\n",
                                 returncode=1, stderr="  app 222: no\n")
            return completed("done\n")

        with self.shell(answer):
            self.wiz.run_finishing()
        self.assertEqual(
            self.wiz.done_note.text(),
            "Bringing across launch options did not work: not every game's "
            "launch options came across: app 222: no. Run first-time setup "
            "again from Settings to try it again.")

    def test_a_reason_that_ends_a_sentence_is_not_given_a_second_full_stop(self):
        self.wiz.boxes["migrate-launchopts"].setChecked(True)

        def answer(cmd):
            if "winsteam_migrate.py" in cmd:
                return completed("", returncode=1,
                                 stderr="steam.exe is running. Stop it first.\n")
            return completed("done\n")

        with self.shell(answer):
            self.wiz.run_finishing()
        self.assertIn("came across: steam.exe is running. Stop it first. Run "
                      "first-time setup", self.wiz.done_note.text())
        self.assertNotIn("..", self.wiz.done_note.text())

    def test_a_failed_migration_with_nothing_on_stderr_gives_its_last_line(self):
        with self.shell(lambda _cmd: completed(
                "reading config\nwrote LaunchOptions for 0 game(s)\n",
                returncode=1)):
            out = self.wiz._migrate_launchopts()
        self.assertEqual(out, "not every game's launch options came across: "
                              "wrote LaunchOptions for 0 game(s)")

    def test_without_a_sign_in_the_problem_comes_first_then_the_sign_in(self):
        with self.shell(self.library_fails):
            self.wiz.finish_without_login()
        problem, sign_in = self.wiz.done_note.text().split("\n\n")
        self.assertTrue(problem.startswith("Refreshing the library did not work"))
        self.assertEqual(sign_in, wizard.NOT_SIGNED_IN_NOTE)
        self.assertEqual(self.wiz.done_note.property("tone"), "warning")


class AdoptedSteamRootTests(WizardCase):
    """A whole Steam installation setup will adopt is written down and
    is what the permissions page checks."""

    flatpak = True

    def install(self, name="other-steam"):
        root = self.root / name
        (root / "steamapps").mkdir(parents=True)
        (root / "compatibilitytools.d").mkdir()
        return root

    def config_text(self):
        path = self.root / "config"
        return path.read_text() if path.exists() else ""

    def test_a_chosen_installation_is_written_down(self):
        chosen = self.install()
        self.wiz.migrate_from = str(chosen)
        self.wiz.migrate_full = True
        self.wiz.persist_choices()
        self.assertIn(f"WINSTEAM_STEAM_ROOT={chosen}", self.config_text().splitlines())

    def test_the_installation_winsteam_finds_itself_is_not(self):
        self.wiz.migrate_from = str(self.steam_root)
        self.wiz.migrate_full = True
        self.wiz.persist_choices()
        self.assertNotIn("WINSTEAM_STEAM_ROOT", self.config_text())

    def test_a_library_folder_is_not_an_installation(self):
        library = self.root / "Games"
        (library / "steamapps").mkdir(parents=True)
        self.wiz.migrate_from = str(library)
        self.wiz.migrate_full = False
        self.wiz.persist_choices()
        self.assertNotIn("WINSTEAM_STEAM_ROOT", self.config_text())

    def test_the_permissions_page_checks_the_adopted_installation(self):
        chosen = self.install()
        self.wiz.migrate_from = str(chosen)
        self.wiz.migrate_full = True
        seen = {}

        def record(proposed, *_a, **_k):
            seen["root"] = proposed.steam_root
            seen["compat"] = proposed.compat_dir
            return []

        with patch.object(wizard.perms, "check", side_effect=record), \
                patch.object(wizard.perms, "missing_capabilities", return_value=[]):
            self.wiz.refresh_perms()
        self.assertEqual(seen["root"], chosen)
        self.assertEqual(seen["compat"], chosen / "compatibilitytools.d")
        self.assertEqual(wizard.env.steam_root, self.steam_root)

    def test_detection_and_the_picker_say_whether_it_is_an_installation(self):
        chosen = self.install()
        found = [{"path": str(chosen), "kind": "snap", "full_install": True}]
        with patch.object(wizard.detect_module, "detect", return_value=found):
            self.wiz.detect_steam_install()
        self.assertTrue(self.wiz.migrate_full)
        self.assertEqual(self.wiz.adopted_steam_root(), chosen)
        library = self.root / "Games"
        (library / "steamapps").mkdir(parents=True)
        with patch.object(wizard.QFileDialog, "getExistingDirectory",
                          return_value=str(library)), \
                patch.object(wizard.detect_module, "check", return_value=(
                    True, "a library", {"path": str(library), "full_install": False})):
            self.wiz._pick_source()
        self.assertFalse(self.wiz.migrate_full)
        self.assertIsNone(self.wiz.adopted_steam_root())


class ToolsMoveTextTests(WizardCase):
    """The library page says where Linux Steam's tools go."""

    def test_the_folder_they_are_moved_into_is_named(self):
        self.wiz.refresh_library_list()
        self.assertEqual(self.wiz.tools_note.text(), wizard.TOOLS_MOVED_TEXT.format(
            folder=self.steam_root.parent / "SteamLinuxTools"))
        self.assertIn("Windows Steam cannot remove them", self.wiz.tools_note.text())

    def test_switched_off_it_says_they_stay(self):
        with patch.dict(os.environ, {"WINSTEAM_TOOLS_LIBRARY": "off"}):
            wizard.env.reload()
            self.wiz.refresh_library_list()
        self.assertEqual(self.wiz.tools_note.text(), wizard.TOOLS_LEFT_TEXT)

    def test_a_folder_of_ones_own_is_named(self):
        mine = self.root / "my tools & more"
        with patch.dict(os.environ, {"WINSTEAM_TOOLS_LIBRARY": str(mine)}):
            wizard.env.reload()
            self.wiz.refresh_library_list()
        self.assertIn(str(mine), self.wiz.tools_note.text())
        # Shown as written: a folder name is not markup.
        self.assertEqual(self.wiz.tools_note.textFormat(), wizard.Qt.TextFormat.PlainText)

    def test_it_follows_the_installation_setup_will_adopt(self):
        other = self.root / "elsewhere" / "Steam"
        (other / "steamapps").mkdir(parents=True)
        self.wiz.migrate_from = str(other)
        self.wiz.migrate_full = True
        self.wiz.refresh_library_list()
        self.assertIn(str(other.parent / "SteamLinuxTools"),
                      self.wiz.tools_note.text())


class PackageEdgeTests(unittest.TestCase):
    def test_the_wizard_loads_no_settings_service(self):
        # The wizard is a ui/ module: what it shares with the settings window
        # comes from compat and ui.widgets, never from winsteam.settings.
        result = subprocess.run(
            [sys.executable, "-B", "-c",
             "import sys, winsteam.ui.wizard; "
             "print(sorted(m for m in sys.modules "
             "if m.startswith('winsteam.settings')))"],
            cwd=Path(__file__).resolve().parents[1], capture_output=True,
            text=True, timeout=60,
            env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "[]")


if __name__ == "__main__":
    unittest.main()
