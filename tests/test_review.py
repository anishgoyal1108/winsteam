import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtGui import QTextDocument
from PyQt6.QtWidgets import QApplication, QLabel, QLineEdit

import winsteam.perms as perms
import winsteam.review as review


LEVELS = ("ok", "caution", "danger", "invalid")


class FakeRequirement:
    """Stands in for winsteam_perms.Requirement, which the dialog only reads."""

    def __init__(self, ok, label="Prefix", target="/prefix", mode="write",
                 detail=""):
        self.ok = ok
        self.label = label
        self.target = target
        self.mode = mode
        self.detail = detail


class VetPrefixTests(unittest.TestCase):
    def make_prefix(self, root, client=None):
        drive_c = Path(root) / "pfx" / "drive_c"
        drive_c.mkdir(parents=True)
        if client:
            steam = drive_c / "Program Files (x86)" / "Steam"
            steam.mkdir(parents=True)
            (steam / client).write_bytes(b"MZ")
        return Path(root)

    def test_every_answer_uses_one_of_the_documented_levels(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "empty").mkdir()
            (root / "cluttered" / "src").mkdir(parents=True)
            (root / "afile").write_text("x")
            self.make_prefix(root / "prefix")
            candidates = [
                "",
                "   ",
                str(root / "empty"),
                str(root / "cluttered"),
                str(root / "afile"),
                str(root / "prefix"),
                str(root / "does" / "not" / "exist"),
            ]
            for candidate in candidates:
                with self.subTest(candidate=candidate):
                    level, message = review.vet_prefix(candidate)
                    self.assertIn(level, LEVELS)
                    self.assertTrue(message.strip())

    def test_a_blank_location_is_rejected_rather_than_treated_as_the_cwd(self):
        for blank in ("", "   ", "\t", "\n"):
            with self.subTest(blank=repr(blank)):
                self.assertEqual(
                    review.vet_prefix(blank), ("invalid", "No location given.")
                )

    def test_an_existing_prefix_holding_the_windows_client_is_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.make_prefix(directory, client="steam.exe")
            level, message = review.vet_prefix(path)

        self.assertEqual(level, "ok")
        self.assertIn("reused", message)

    def test_the_client_is_recognised_under_either_capitalisation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.make_prefix(directory, client="Steam.exe")
            self.assertEqual(review.vet_prefix(path)[0], "ok")

    def test_a_prefix_without_the_client_is_usable_but_flagged(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.make_prefix(directory)
            level, message = review.vet_prefix(path)

        # Setup can still install the client into it, so this must not be a
        # refusal -- but it is not the "reuse it as-is" case either.
        self.assertEqual(level, "caution")
        self.assertIn("install the client", message)

    def test_a_missing_folder_with_an_existing_parent_is_fine(self):
        with tempfile.TemporaryDirectory() as directory:
            level, message = review.vet_prefix(Path(directory) / "winsteam")

        self.assertEqual(level, "ok")
        self.assertIn("will be created", message)

    def test_a_missing_folder_whose_parent_is_also_missing_says_so(self):
        with tempfile.TemporaryDirectory() as directory:
            level, message = review.vet_prefix(Path(directory) / "a" / "b")

        self.assertEqual(level, "caution")
        self.assertIn("parent", message)

    def test_a_regular_file_cannot_be_a_prefix(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "notes.txt"
            path.write_text("hello")
            level, message = review.vet_prefix(path)

        self.assertEqual(level, "invalid")
        self.assertIn("not a folder", message)

    def test_an_empty_folder_is_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            level, message = review.vet_prefix(directory)

        self.assertEqual(level, "ok")
        self.assertIn("empty", message)

    def test_a_folder_with_unrelated_contents_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in ("notes.txt", "photos", "taxes.pdf"):
                (Path(directory) / name).mkdir() if "." not in name else (
                    Path(directory) / name
                ).write_text("x")
            level, message = review.vet_prefix(directory)

        self.assertEqual(level, "danger")
        self.assertIn("3 item(s)", message)
        # The entries are named so the user can recognise what they picked.
        for name in ("notes.txt", "photos", "taxes.pdf"):
            self.assertIn(name, message)

    def test_a_small_home_directory_gets_the_specific_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / ".bashrc").write_text("")
            (Path(directory) / "Desktop").mkdir()
            level, message = review.vet_prefix(directory)

        self.assertEqual(level, "danger")
        self.assertIn("home or documents", message)
        self.assertIn("scatter", message)

    def test_a_long_listing_is_elided_and_a_short_one_is_not(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            crowded = root / "crowded"
            crowded.mkdir()
            for i in range(9):
                (crowded / f"item{i}").mkdir()
            short = root / "short"
            short.mkdir()
            for i in range(2):
                (short / f"item{i}").mkdir()

            crowded_message = review.vet_prefix(crowded)[1]
            short_message = review.vet_prefix(short)[1]

        self.assertIn("...", crowded_message)
        self.assertIn("9 item(s)", crowded_message)
        self.assertNotIn("...", short_message)

    def test_a_prefix_marker_that_is_a_file_does_not_count_as_a_prefix(self):
        with tempfile.TemporaryDirectory() as directory:
            pfx = Path(directory) / "pfx"
            pfx.mkdir()
            (pfx / "drive_c").write_text("not a directory")
            level, _message = review.vet_prefix(directory)

        self.assertEqual(level, "danger")

    def test_a_tilde_path_is_expanded_before_it_is_judged(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"HOME": directory}):
                level, message = review.vet_prefix("~/winsteam-prefix")

        self.assertEqual(level, "ok")
        self.assertNotIn("~", message)
        self.assertIn(directory, message)


class VetLibraryTests(unittest.TestCase):
    def make_library(self, root, games=()):
        common = Path(root) / "steamapps" / "common"
        common.mkdir(parents=True)
        for name in games:
            (common / name).mkdir()
        return Path(root)

    def test_every_answer_uses_one_of_the_documented_levels(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_library(root / "library", ["A Game"])
            (root / "plain").mkdir()
            (root / "afile").write_text("x")
            for candidate in ("", "  ", str(root / "library"), str(root / "plain"),
                              str(root / "afile"), str(root / "missing")):
                with self.subTest(candidate=candidate):
                    level, message = review.vet_library(candidate)
                    self.assertIn(level, LEVELS)
                    self.assertTrue(message.strip())

    def test_a_blank_location_is_rejected(self):
        for blank in ("", "   ", "\t"):
            with self.subTest(blank=repr(blank)):
                self.assertEqual(
                    review.vet_library(blank), ("invalid", "No location given.")
                )

    def test_a_missing_folder_is_invalid_not_merely_risky(self):
        with tempfile.TemporaryDirectory() as directory:
            level, message = review.vet_library(Path(directory) / "gone")

        self.assertEqual(level, "invalid")
        self.assertIn("does not exist", message)

    def test_a_regular_file_is_invalid(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "library.txt"
            path.write_text("x")
            level, message = review.vet_library(path)

        self.assertEqual(level, "invalid")
        self.assertIn("not a folder", message)

    def test_a_folder_without_steamapps_is_dangerous_not_invalid(self):
        # The folder exists and could be picked by mistake; Steam would simply
        # ignore it, which is the failure this level is meant to describe.
        with tempfile.TemporaryDirectory() as directory:
            level, message = review.vet_library(directory)

        self.assertEqual(level, "danger")
        self.assertIn("steamapps", message)

    def test_a_library_reports_how_many_game_folders_it_holds(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.make_library(directory, ["Alpha", "Beta", "Gamma"])
            level, message = review.vet_library(path)

        self.assertEqual(level, "ok")
        self.assertIn("3 game folder(s)", message)

    def test_a_library_that_has_never_downloaded_anything_is_still_valid(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "steamapps").mkdir()
            level, message = review.vet_library(directory)

        self.assertEqual(level, "ok")
        self.assertIn("0 game folder(s)", message)

    def test_only_directories_under_common_are_counted_as_games(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.make_library(directory, ["Alpha"])
            (path / "steamapps" / "common" / "readme.txt").write_text("x")
            (path / "steamapps" / "appmanifest_1.acf").write_text("x")
            level, message = review.vet_library(path)

        self.assertEqual(level, "ok")
        self.assertIn("1 game folder(s)", message)


class ProtonChangeNoteTests(unittest.TestCase):
    # Newest first, which is the ordering the function documents.
    RELEASES = ["GE-Proton10-2", "GE-Proton10-1", "GE-Proton9-5", "GE-Proton8-1"]

    def test_no_note_when_nothing_is_changing(self):
        self.assertIsNone(
            review.proton_change_note("GE-Proton9-5", "GE-Proton9-5", self.RELEASES)
        )

    def test_no_note_when_no_build_has_been_chosen(self):
        for new_tag in ("", None):
            with self.subTest(new_tag=new_tag):
                self.assertIsNone(
                    review.proton_change_note("GE-Proton9-5", new_tag, self.RELEASES)
                )

    def test_moving_to_an_older_build_is_the_dangerous_direction(self):
        level, message = review.proton_change_note(
            "GE-Proton10-2", "GE-Proton8-1", self.RELEASES
        )

        self.assertEqual(level, "danger")
        self.assertIn("OLDER", message)
        # Both tags appear so the user can see which way the change goes.
        self.assertIn("GE-Proton10-2", message)
        self.assertIn("GE-Proton8-1", message)

    def test_moving_to_a_newer_build_is_routine(self):
        level, message = review.proton_change_note(
            "GE-Proton8-1", "GE-Proton10-2", self.RELEASES
        )

        self.assertEqual(level, "caution")
        self.assertIn("upgraded in place", message)
        self.assertIn("kept", message)

    def test_adjacent_releases_are_ordered_by_position_not_by_name(self):
        # A purely lexical comparison would call 10-1 older than 9-5.
        self.assertEqual(
            review.proton_change_note(
                "GE-Proton9-5", "GE-Proton10-1", self.RELEASES
            )[0],
            "caution",
        )
        self.assertEqual(
            review.proton_change_note(
                "GE-Proton10-1", "GE-Proton9-5", self.RELEASES
            )[0],
            "danger",
        )

    def test_a_first_install_has_no_previous_build_to_compare_against(self):
        level, message = review.proton_change_note("", "GE-Proton10-2", self.RELEASES)

        self.assertEqual(level, "caution")
        self.assertIn("none", message)

    def test_an_unrankable_pair_is_never_reported_as_a_downgrade(self):
        # Without both tags in a known ordering there is no evidence of a
        # downgrade, and claiming one would be a guess.
        unrankable = [
            ("GE-Proton10-2", "locally-built", self.RELEASES),
            ("locally-built", "GE-Proton8-1", self.RELEASES),
            ("GE-Proton10-2", "GE-Proton8-1", []),
            ("GE-Proton10-2", "GE-Proton8-1", None),
        ]
        for old_tag, new_tag, releases in unrankable:
            with self.subTest(old_tag=old_tag, new_tag=new_tag):
                self.assertEqual(
                    review.proton_change_note(old_tag, new_tag, releases)[0],
                    "caution",
                )

    def test_the_answer_is_always_a_level_and_a_message_or_nothing(self):
        cases = [
            ("GE-Proton9-5", "GE-Proton9-5", self.RELEASES),
            ("GE-Proton9-5", "", self.RELEASES),
            ("", "GE-Proton9-5", self.RELEASES),
            ("GE-Proton10-2", "GE-Proton8-1", self.RELEASES),
            ("GE-Proton8-1", "GE-Proton10-2", self.RELEASES),
            (None, "GE-Proton8-1", None),
        ]
        for old_tag, new_tag, releases in cases:
            with self.subTest(old_tag=old_tag, new_tag=new_tag):
                note = review.proton_change_note(old_tag, new_tag, releases)
                if note is None:
                    continue
                level, message = note
                self.assertIn(level, LEVELS)
                self.assertTrue(message.strip())


class UnreadableLibraryTests(unittest.TestCase):
    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0,
                     "permission bits do not restrict root")
    def test_a_folder_nobody_can_read_is_not_called_incomplete(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "library"
            (root / "steamapps").mkdir(parents=True)
            root.chmod(0o000)
            try:
                level, message = review.vet_library(root)
            finally:
                root.chmod(0o700)

        self.assertEqual(level, "invalid")
        self.assertIn("cannot be read", message)
        self.assertNotIn("steamapps", message)

    def test_a_readable_folder_without_steamapps_still_says_so(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "library"
            root.mkdir()

            level, message = review.vet_library(root)

        self.assertEqual(level, "danger")
        self.assertIn("steamapps", message)


class ChangeReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        # The dialog kicks off a deferred permission check under Flatpak. A
        # safe default is installed for the whole class so that a timer firing
        # between tests can never reach the real sandbox.
        for name, result in (("check", []), ("missing_capabilities", []),
                             ("override_commands", [])):
            patcher = patch.object(perms, name, return_value=result)
            patcher.start()
            cls.addClassCleanup(patcher.stop)
        # Dialogs are kept alive for the session: a pending timer bound to a
        # destroyed dialog is not something these tests should provoke.
        cls.dialogs = []

    def build(self, changes=(), notes=(), env_after=None, flatpak=False):
        dialog = review.ChangeReview(
            None, list(changes), list(notes), env_after or {}, flatpak
        )
        self.dialogs.append(dialog)
        return dialog

    def perm_widgets(self, dialog):
        """Only what the permission area is actually laying out."""
        layout = dialog.perm_layout
        widgets = []
        for i in range(layout.count()):
            widget = layout.itemAt(i).widget()
            if widget is not None:
                widgets.append(widget)
        return widgets

    def command_rows(self, dialog):
        return [w for w in self.perm_widgets(dialog)
                if isinstance(w, review.CommandRow)]

    def perm_texts(self, dialog):
        return [w.text() for w in self.perm_widgets(dialog)
                if isinstance(w, QLabel)]

    def rendered(self, label):
        """What the user actually reads, after Qt has interpreted the text."""
        doc = QTextDocument()
        doc.setHtml(label.text())
        return doc.toPlainText()

    def test_a_path_with_markup_in_it_is_shown_as_it_will_be_saved(self):
        awkward = "/games/<b>Half & Half</b>"
        dialog = self.build(changes=[("Wine prefix", "/old/pfx", awkward)])

        shown = [self.rendered(w) for w in dialog.findChildren(QLabel)]

        self.assertTrue(any(awkward in text for text in shown), shown)

    def test_an_unreachable_path_with_markup_in_it_is_shown_verbatim(self):
        awkward = "/games/<i>Steam</i>"
        denied = FakeRequirement(False, label="Steam library", target=awkward,
                                 mode="read")
        with (
            patch.object(perms, "check", return_value=[denied]),
            patch.object(perms, "missing_capabilities", return_value=[]),
        ):
            dialog = self.build(flatpak=True)
            dialog.run_check()

        shown = [self.rendered(w) for w in self.perm_widgets(dialog)
                 if isinstance(w, QLabel)]

        self.assertTrue(any(awkward in text for text in shown), shown)

    def test_old_permission_rows_leave_the_layout_at_once(self):
        # deleteLater only queues the deletion; until the event loop runs
        # again an old label with a parent is still painted over the new one.
        denied = FakeRequirement(False, label="Steam library", target="/games")
        with (
            patch.object(perms, "check", return_value=[denied]),
            patch.object(perms, "missing_capabilities", return_value=[]),
            patch.object(perms, "override_commands", return_value=["flatpak x"]),
        ):
            dialog = self.build(flatpak=True)
            dialog.run_check()
            stale = [w for w in self.perm_widgets(dialog)]
            self.assertTrue(stale)
            dialog.run_check()

        for widget in stale:
            self.assertIsNone(widget.parent())

    def test_unanswered_checks_are_shown_alongside_failures(self):
        denied = FakeRequirement(False, label="Steam library", target="/games")
        unknown = FakeRequirement(None, label="Prefix",
                                  detail="sandbox gave no answer")
        with (
            patch.object(perms, "check", return_value=[denied, unknown]),
            patch.object(perms, "missing_capabilities", return_value=[]),
            patch.object(perms, "override_commands", return_value=["flatpak x"]),
        ):
            dialog = self.build(flatpak=True)
            dialog.run_check()

        self.assertIn("could not be run", dialog.status.text())
        self.assertIn("sandbox gave no answer", dialog.status.text())

    def test_a_native_install_has_nothing_to_verify(self):
        dialog = self.build(flatpak=False)

        self.assertTrue(dialog._verified)
        self.assertTrue(dialog.recheck.isHidden())
        self.assertIn("not a Flatpak", dialog.status.text())

    def test_saving_is_blocked_until_the_change_is_acknowledged(self):
        dialog = self.build(flatpak=False)

        self.assertFalse(dialog.ok.isEnabled())
        self.assertIn("Tick the box", dialog.ok.toolTip())

        dialog.ack.setChecked(True)
        self.assertTrue(dialog.ok.isEnabled())
        self.assertEqual(dialog.ok.toolTip(), "")

        # Un-ticking has to close the gate again.
        dialog.ack.setChecked(False)
        self.assertFalse(dialog.ok.isEnabled())

    def test_each_change_is_shown_as_a_before_and_an_after(self):
        dialog = self.build(
            changes=[("Wine prefix", "/old/prefix", "/new/prefix")], flatpak=False
        )
        joined = "\n".join(w.text() for w in dialog.findChildren(QLabel))

        self.assertIn("Wine prefix", joined)
        self.assertIn("/old/prefix", joined)
        self.assertIn("/new/prefix", joined)

    def test_a_side_of_a_change_that_is_unset_reads_as_none(self):
        dialog = self.build(changes=[("Libraries", "", "")], flatpak=False)
        joined = "\n".join(w.text() for w in dialog.findChildren(QLabel))

        self.assertIn("(none)", joined)

    def test_every_note_is_shown_whatever_its_level(self):
        notes = [
            ("danger", "the prefix folder is not empty"),
            ("caution", "the build will be upgraded"),
            ("ok", "the library looks fine"),
            ("mystery", "an unrecognised level"),
        ]
        dialog = self.build(notes=notes, flatpak=False)
        shown = [w.text() for w in dialog.findChildren(QLabel)]

        for _level, text in notes:
            self.assertIn(text, shown)

    def test_a_flatpak_backend_verifies_before_it_allows_a_save(self):
        with (
            patch.object(perms, "check", return_value=[FakeRequirement(True)]),
            patch.object(perms, "missing_capabilities", return_value=[]),
        ):
            dialog = self.build(env_after={"WINEPREFIX": "/new"}, flatpak=True)
            dialog.run_check()

        self.assertFalse(dialog.recheck.isHidden())
        self.assertTrue(dialog._verified)
        self.assertIn("Verified", dialog.status.text())

        dialog.ack.setChecked(True)
        self.assertTrue(dialog.ok.isEnabled())

    def test_the_check_runs_against_the_new_settings_not_the_saved_ones(self):
        env_after = {"WINEPREFIX": "/brand/new", "STEAM_COMPAT_DATA_PATH": "/x"}
        with (
            patch.object(perms, "check", return_value=[]) as check,
            patch.object(perms, "missing_capabilities", return_value=[]),
        ):
            dialog = self.build(env_after=env_after, flatpak=True)
            dialog.run_check()

        check.assert_called_with(env_after)
        self.assertIs(dialog.env_after, env_after)

    def test_a_denied_path_keeps_the_save_button_shut(self):
        failed = FakeRequirement(False, "Wine prefix", "/new/prefix", "write")
        with (
            patch.object(perms, "check", return_value=[failed]),
            patch.object(perms, "missing_capabilities", return_value=[]),
            patch.object(perms, "override_commands",
                         return_value=["flatpak override --user "
                                       "--filesystem=/new/prefix app"]),
        ):
            dialog = self.build(flatpak=True)
            dialog.run_check()
            dialog.ack.setChecked(True)

        self.assertFalse(dialog._verified)
        self.assertFalse(dialog.ok.isEnabled())
        self.assertIn("cannot reach", dialog.ok.toolTip())
        self.assertIn("Re-check", dialog.status.text())

    def test_the_offered_command_is_the_one_the_sandbox_check_produced(self):
        # The user copies this into a terminal, so it must survive the trip to
        # the screen untouched.
        command = "flatpak override --user --filesystem=/srv/games' dir app"
        failed = FakeRequirement(False, "Library", "/srv/games' dir", "read")
        with (
            patch.object(perms, "check", return_value=[failed]),
            patch.object(perms, "missing_capabilities", return_value=[]),
            patch.object(perms, "override_commands", return_value=[command]),
        ):
            dialog = self.build(flatpak=True)
            dialog.run_check()

        rows = self.command_rows(dialog)
        self.assertEqual([row.command for row in rows], [command])
        box = rows[0].findChild(QLineEdit)
        self.assertEqual(box.text(), command)
        self.assertTrue(box.isReadOnly())

    def test_a_missing_capability_is_listed_with_its_own_fix(self):
        fix = "flatpak override --user --device=all com.valvesoftware.Steam"
        with (
            patch.object(perms, "check", return_value=[]),
            patch.object(perms, "missing_capabilities",
                         return_value=[("Controllers (raw HID)", fix)]),
        ):
            dialog = self.build(flatpak=True)
            dialog.run_check()

        self.assertFalse(dialog._verified)
        self.assertIn(fix, [row.command for row in self.command_rows(dialog)])
        self.assertTrue(
            any("Controllers" in text for text in self.perm_texts(dialog))
        )

    def test_the_count_of_problems_covers_paths_and_capabilities_together(self):
        failures = [
            FakeRequirement(False, "Prefix", "/a", "write"),
            FakeRequirement(False, "Library", "/b", "read"),
        ]
        with (
            patch.object(perms, "check", return_value=failures),
            patch.object(perms, "missing_capabilities",
                         return_value=[("GPU access", "flatpak override x")]),
            patch.object(perms, "override_commands", return_value=[]),
        ):
            dialog = self.build(flatpak=True)
            dialog.run_check()

        self.assertIn("3 thing(s)", dialog.status.text())

    def test_a_check_that_could_not_be_run_is_reported_but_not_counted(self):
        with (
            patch.object(perms, "check",
                         return_value=[FakeRequirement(True),
                                       FakeRequirement(None)]),
            patch.object(perms, "missing_capabilities", return_value=[]),
        ):
            dialog = self.build(flatpak=True)
            dialog.run_check()

        self.assertIn("1 check(s) could not be run", dialog.status.text())

    def test_checks_that_all_went_unanswered_are_not_a_verification(self):
        with (
            patch.object(perms, "check",
                         return_value=[FakeRequirement(
                             None, detail="the sandbox never replied")]),
            patch.object(perms, "missing_capabilities", return_value=[]),
        ):
            dialog = self.build(flatpak=True)
            dialog.run_check()
            dialog.ack.setChecked(True)

        self.assertFalse(dialog._verified)
        self.assertFalse(dialog.ok.isEnabled())
        self.assertIn("the sandbox never replied", dialog.status.text())

    def test_a_capability_probe_that_could_not_run_blocks_the_save(self):
        with (
            patch.object(perms, "check", return_value=[]),
            patch.object(perms, "missing_capabilities",
                         side_effect=perms.ProbeUnavailable("no flatpak")),
        ):
            dialog = self.build(flatpak=True)
            dialog.run_check()
            dialog.ack.setChecked(True)

        self.assertFalse(dialog._verified)
        self.assertFalse(dialog.ok.isEnabled())

    def test_a_denied_folder_still_shows_when_only_the_capability_probe_failed(self):
        denied = FakeRequirement(False, label="Steam library", target="/games/lib",
                                 mode="read")
        with (
            patch.object(perms, "check", return_value=[denied]),
            patch.object(perms, "missing_capabilities",
                         side_effect=perms.ProbeUnavailable("no flatpak")),
            patch.object(perms, "override_commands",
                         return_value=["flatpak override x"]) as commands,
        ):
            dialog = self.build(flatpak=True)
            dialog.run_check()
            dialog.ack.setChecked(True)

        shown = [self.rendered(w) for w in self.perm_widgets(dialog)
                 if isinstance(w, QLabel)]
        self.assertTrue(any("/games/lib" in text for text in shown), shown)
        self.assertEqual(commands.call_args.args[0], [denied])
        self.assertEqual(len(self.command_rows(dialog)), 1)
        self.assertEqual(dialog._failed, [denied])
        self.assertIn("Capabilities could not be checked: no flatpak",
                      dialog.status.text())
        self.assertFalse(dialog._verified)
        self.assertFalse(dialog.ok.isEnabled())

    def test_a_capability_probe_that_could_not_run_names_its_reason(self):
        with (
            patch.object(perms, "check", return_value=[]),
            patch.object(perms, "missing_capabilities",
                         side_effect=perms.ProbeUnavailable("no flatpak")),
        ):
            dialog = self.build(flatpak=True)
            dialog.run_check()

        self.assertIn("Capabilities could not be checked: no flatpak",
                      dialog.status.text())
        self.assertNotIn("Could not check the sandbox", dialog.status.text())

    def test_a_broken_capability_probe_is_not_taken_for_an_unreachable_sandbox(self):
        # Only ProbeUnavailable means "no answer"; any other exception is a
        # bug and is not dressed up as one.
        dialog = self.build(flatpak=True)
        with (
            patch.object(perms, "check", return_value=[]),
            patch.object(perms, "missing_capabilities", return_value=[]),
        ):
            dialog.run_check()
        self.assertTrue(dialog._verified)

        # run_check processes pending events, and a deferred check of any
        # dialog this class keeps alive may be among them: raising in that
        # slot would abort the whole run.
        with (
            patch.object(perms, "check", return_value=[]),
            patch.object(perms, "missing_capabilities",
                         side_effect=AttributeError("renamed")),
            patch.object(review.QGuiApplication, "processEvents"),
        ):
            with self.assertRaises(AttributeError):
                dialog.run_check()

        self.assertFalse(dialog._verified)

    def test_a_sandbox_that_cannot_be_asked_at_all_blocks_the_save(self):
        with patch.object(perms, "check", side_effect=OSError("no flatpak here")):
            dialog = self.build(flatpak=True)
            dialog.run_check()
            dialog.ack.setChecked(True)

        self.assertFalse(dialog._verified)
        self.assertFalse(dialog.ok.isEnabled())
        self.assertEqual(dialog.status.text(),
                         "These settings are not verified.\n"
                         "OSError: no flatpak here")

    def test_granting_the_missing_access_and_rechecking_opens_the_gate(self):
        failed = FakeRequirement(False, "Prefix", "/new/prefix", "write")
        with (
            patch.object(perms, "check", return_value=[failed]),
            patch.object(perms, "missing_capabilities", return_value=[]),
            patch.object(perms, "override_commands", return_value=["flatpak x"]),
        ):
            dialog = self.build(flatpak=True)
            dialog.run_check()
            dialog.ack.setChecked(True)
            self.assertFalse(dialog.ok.isEnabled())

        with (
            patch.object(perms, "check", return_value=[FakeRequirement(True)]),
            patch.object(perms, "missing_capabilities", return_value=[]),
        ):
            dialog.run_check()

        self.assertTrue(dialog.ok.isEnabled())
        # The stale instructions must not still be on screen once they no
        # longer apply.
        self.assertEqual(self.command_rows(dialog), [])

    def test_a_recheck_that_starts_failing_again_shuts_the_gate(self):
        with (
            patch.object(perms, "check", return_value=[FakeRequirement(True)]),
            patch.object(perms, "missing_capabilities", return_value=[]),
        ):
            dialog = self.build(flatpak=True)
            dialog.run_check()
            dialog.ack.setChecked(True)
            self.assertTrue(dialog.ok.isEnabled())

        with (
            patch.object(perms, "check",
                         return_value=[FakeRequirement(False, "Prefix", "/p")]),
            patch.object(perms, "missing_capabilities", return_value=[]),
            patch.object(perms, "override_commands", return_value=["flatpak x"]),
        ):
            dialog.run_check()

        self.assertFalse(dialog._verified)
        self.assertFalse(dialog.ok.isEnabled())

    def test_repeating_a_passing_check_does_not_stack_up_widgets(self):
        with (
            patch.object(perms, "check", return_value=[FakeRequirement(True)]),
            patch.object(perms, "missing_capabilities", return_value=[]),
        ):
            dialog = self.build(flatpak=True)
            dialog.run_check()
            first = len(self.perm_texts(dialog))
            dialog.run_check()
            second = len(self.perm_texts(dialog))

        self.assertEqual(first, second)


class CommandRowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.rows = []

    def test_the_command_is_shown_exactly_as_given(self):
        command = ("flatpak override --user "
                   "--filesystem='/run/media/me/Games Disk' "
                   "com.valvesoftware.Steam")
        row = review.CommandRow(command)
        self.rows.append(row)

        self.assertEqual(row.command, command)
        self.assertEqual(row.findChild(QLineEdit).text(), command)

    def test_the_command_cannot_be_edited_in_place(self):
        row = review.CommandRow("flatpak override --user --device=all app")
        self.rows.append(row)

        self.assertTrue(row.findChild(QLineEdit).isReadOnly())

    def test_the_start_of_a_long_command_is_what_is_visible(self):
        command = "flatpak override --user --filesystem=" + "/very-long-path" * 20
        row = review.CommandRow(command)
        self.rows.append(row)

        self.assertEqual(row.findChild(QLineEdit).cursorPosition(), 0)


if __name__ == "__main__":
    unittest.main()
