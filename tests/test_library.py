import contextlib
import importlib.util
import io
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import winsteam.env


# winsteam_library.py binds the shared environment object when it is imported
# (from winsteam.env import env), so that object is replaced while the script
# is loaded and the module keeps the placeholder: nothing it does at import
# can reach the machine's real Steam install. Its VDF path is read live
# (_vdf), not at import.
PLACEHOLDER_ENV = SimpleNamespace(
    prefix=Path("/nonexistent/winsteam/pfx"),
    steam_dir=Path("/nonexistent/winsteam/pfx/drive_c/Program Files (x86)/Steam"),
)

with patch.object(winsteam.env, "env", PLACEHOLDER_ENV):
    SPEC = importlib.util.spec_from_file_location(
        "winsteam_library", Path(__file__).parents[1] / "winsteam_library.py"
    )
    library = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(library)

IMPORTED_VDF = library._vdf()


SAMPLE = ('"libraryfolders"\n'
          '{\n'
          '\t"0"\n'
          '\t{\n'
          '\t\t"path"\t\t"C:\\\\Program Files (x86)\\\\Steam"\n'
          '\t\t"label"\t\t""\n'
          '\t\t"contentid"\t\t"1111111111111111"\n'
          '\t\t"totalsize"\t\t"0"\n'
          '\t}\n'
          '\t"1"\n'
          '\t{\n'
          '\t\t"path"\t\t"D:\\\\SteamLibrary"\n'
          '\t\t"label"\t\t"SteamLibrary"\n'
          '\t\t"contentid"\t\t"2222222222222222"\n'
          '\t\t"totalsize"\t\t"500107862016"\n'
          '\t}\n'
          '}\n')


class LibraryTestCase(unittest.TestCase):
    """Every test runs against a throwaway prefix: a dosdevices directory with
    c: and d: pointing at temporary folders, and its own libraryfolders.vdf."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)

        self.prefix = self.tmp / "pfx"
        dosdevices = self.prefix / "dosdevices"
        dosdevices.mkdir(parents=True)

        self.drive_c = self.prefix / "drive_c"
        self.client_dir = self.drive_c / "Program Files (x86)" / "Steam"
        (self.client_dir / "steamapps").mkdir(parents=True)
        (dosdevices / "c:").symlink_to(self.drive_c)

        self.disk = self.tmp / "disk"
        self.host_library = self.disk / "SteamLibrary"
        self.host_library.mkdir(parents=True)
        (dosdevices / "d:").symlink_to(self.disk)

        self.vdf = self.client_dir / "steamapps" / "libraryfolders.vdf"
        self.env = SimpleNamespace(prefix=self.prefix, steam_dir=self.client_dir,
                                   steam_root=None)
        patcher = patch.object(library, "env", self.env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, function, *args):
        """Run one of the command functions, capturing what it printed."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = function(*args)
        return code, out.getvalue(), err.getvalue()

    def field(self, text, key, block=None):
        if block is not None:
            text = text.split(f'"{block}"\n', 1)[1].split("\t}", 1)[0]
        found = re.search(rf'"{key}"\s+"([^"]*)"', text)
        return found.group(1) if found else None


class VdfPathTests(LibraryTestCase):
    def test_the_file_edited_is_the_client_s_own_libraryfolders_vdf(self):
        # Steam only scans folders listed in this one file, inside the Steam
        # installation that lives in the prefix.
        self.assertEqual(IMPORTED_VDF.name, "libraryfolders.vdf")
        self.assertEqual(IMPORTED_VDF.parent.name, "steamapps")
        self.assertEqual(IMPORTED_VDF.parent.parent, PLACEHOLDER_ENV.steam_dir)

    def test_empty_stands_in_for_a_file_that_is_not_there_yet(self):
        self.assertEqual(library.read(), library.EMPTY)
        self.assertEqual(library.entries(library.EMPTY), [])
        self.assertIn("libraryfolders", library.EMPTY)
        self.assertTrue(any(line.strip() == "}"
                            for line in library.EMPTY.splitlines()))

    def test_an_existing_file_is_read_verbatim(self):
        self.vdf.write_text(SAMPLE)
        self.assertEqual(library.read(), SAMPLE)

    def test_an_unreadable_file_is_not_read_as_empty(self):
        # Read as empty, the file add() then writes would hold only the new
        # entry, and every other library the client had listed would go.
        self.vdf.mkdir()
        with self.assertRaises(IsADirectoryError):
            library.read()


class WinToHostTests(LibraryTestCase):
    def test_a_mapped_drive_resolves_to_its_host_directory(self):
        self.assertEqual(library.win_to_host("D:\\SteamLibrary"),
                         self.disk.resolve() / "SteamLibrary")

    def test_the_drive_letter_is_not_case_sensitive(self):
        self.assertEqual(library.win_to_host("d:\\SteamLibrary"),
                         library.win_to_host("D:\\SteamLibrary"))

    def test_forward_slashes_are_accepted(self):
        self.assertEqual(library.win_to_host("D:/SteamLibrary"),
                         self.disk.resolve() / "SteamLibrary")

    def test_a_deeper_path_keeps_its_components(self):
        self.assertEqual(library.win_to_host("D:\\Games\\Steam\\Library"),
                         self.disk.resolve() / "Games" / "Steam" / "Library")

    def test_the_root_of_a_drive_is_the_link_target(self):
        self.assertEqual(library.win_to_host("D:\\"), self.disk.resolve())

    def test_a_vdf_escaped_path_resolves_the_same_way(self):
        self.assertEqual(library.win_to_host("D:\\\\SteamLibrary"),
                         library.win_to_host("D:\\SteamLibrary"))

    def test_anything_that_is_not_a_drive_path_is_rejected(self):
        for value in ("", "SteamLibrary", "/home/user/Steam", "D:",
                      "\\\\server\\share", "1:\\Games", "::\\x"):
            with self.subTest(path=value):
                self.assertIsNone(library.win_to_host(value))


class EntryParsingTests(LibraryTestCase):
    def test_every_listed_folder_is_reported_with_its_index(self):
        self.assertEqual(
            library.entries(SAMPLE),
            [("0", "C:\\Program Files (x86)\\Steam"),
             ("1", "D:\\SteamLibrary")],
        )

    def test_a_block_without_a_path_is_not_an_entry(self):
        text = ('"libraryfolders"\n{\n'
                '\t"0"\n\t{\n\t\t"label"\t\t"broken"\n\t}\n'
                '\t"1"\n\t{\n\t\t"path"\t\t"D:\\\\Games"\n\t}\n'
                '}\n')
        self.assertEqual(library.entries(text), [("1", "D:\\Games")])

    def test_a_path_outside_any_numbered_block_is_ignored(self):
        text = '"libraryfolders"\n{\n\t\t"path"\t\t"D:\\\\Games"\n}\n'
        self.assertEqual(library.entries(text), [])

    def test_windows_line_endings_are_handled(self):
        self.assertEqual(library.entries(SAMPLE.replace("\n", "\r\n")),
                         library.entries(SAMPLE))

    def test_no_text_means_no_entries(self):
        self.assertEqual(library.entries(""), [])

    def test_labels_already_in_use_are_collected(self):
        self.assertEqual(library.used_labels(SAMPLE), {"SteamLibrary"})

    def test_blank_labels_are_not_counted_as_taken(self):
        self.assertEqual(library.used_labels('"label"\t\t""\n'), set())


class EntryLabelTests(LibraryTestCase):
    def test_the_folder_name_is_used_when_it_is_free(self):
        self.assertEqual(library.entry_label(Path("/mnt/games/Extra"), SAMPLE),
                         "Extra")

    def test_a_taken_name_is_qualified_by_its_parent_folder(self):
        self.assertEqual(
            library.entry_label(Path("/mnt/nvme1/SteamLibrary"), SAMPLE),
            "SteamLibrary (nvme1)",
        )

    def test_a_counter_is_used_when_the_parent_is_taken_too(self):
        text = SAMPLE + ('\t"2"\n\t{\n'
                         '\t\t"path"\t\t"E:\\\\SteamLibrary"\n'
                         '\t\t"label"\t\t"SteamLibrary (nvme1)"\n\t}\n')
        self.assertEqual(
            library.entry_label(Path("/mnt/nvme1/SteamLibrary"), text),
            "SteamLibrary (2)",
        )

    def test_the_counter_keeps_climbing_past_names_already_taken(self):
        text = SAMPLE + ('\t\t"label"\t\t"SteamLibrary (nvme1)"\n'
                         '\t\t"label"\t\t"SteamLibrary (2)"\n'
                         '\t\t"label"\t\t"SteamLibrary (3)"\n')
        self.assertEqual(
            library.entry_label(Path("/mnt/nvme1/SteamLibrary"), text),
            "SteamLibrary (4)",
        )

    def test_a_nameless_folder_still_gets_a_label(self):
        self.assertEqual(library.entry_label(Path("/"), SAMPLE), "Library")


class EntryBlockTests(LibraryTestCase):
    def test_a_block_carries_the_four_fields_steam_reconciles(self):
        block = library.entry_block(3, "D:\\Games", "99887766", 1024, "Games")
        self.assertEqual(self.field(block, "path"), "D:\\\\Games")
        self.assertEqual(self.field(block, "label"), "Games")
        self.assertEqual(self.field(block, "contentid"), "99887766")
        self.assertEqual(self.field(block, "totalsize"), "1024")

    def test_path_separators_are_escaped_for_vdf(self):
        block = library.entry_block(1, "C:\\Program Files (x86)\\Steam", "1", 0)
        self.assertIn('"C:\\\\Program Files (x86)\\\\Steam"', block)

    def test_a_block_reads_back_as_an_entry(self):
        text = '"libraryfolders"\n{\n' + library.entry_block(
            7, "D:\\Games", "5", 0) + "}\n"
        self.assertEqual(library.entries(text), [("7", "D:\\Games")])

    def test_the_label_defaults_to_empty(self):
        block = library.entry_block(1, "D:\\Games", "5", 0)
        self.assertEqual(self.field(block, "label"), "")


class MarkerContentIdTests(LibraryTestCase):
    def marker_text(self, host):
        return (host / "libraryfolder.vdf").read_text()

    def test_a_new_folder_gets_a_marker_with_a_numeric_contentid(self):
        cid, created = library.ensure_marker_contentid(self.host_library)

        self.assertTrue(created)
        self.assertTrue(cid.isdigit(), cid)
        self.assertEqual(self.field(self.marker_text(self.host_library),
                                    "contentid"), cid)

    def test_the_derived_contentid_is_stable_for_a_folder(self):
        first, _ = library.ensure_marker_contentid(self.host_library)
        (self.host_library / "libraryfolder.vdf").unlink()
        second, _ = library.ensure_marker_contentid(self.host_library)
        self.assertEqual(first, second)

    def test_different_folders_get_different_contentids(self):
        other = self.disk / "OtherLibrary"
        other.mkdir()
        self.assertNotEqual(library.ensure_marker_contentid(self.host_library)[0],
                            library.ensure_marker_contentid(other)[0])

    def test_a_marker_that_is_already_there_is_authoritative(self):
        existing = ('"libraryfolder"\n{\n'
                    '\t"contentid"\t\t"4056920491881948"\n'
                    '\t"label"\t\t"My Games"\n'
                    '\t"extra"\t\t"kept"\n}\n')
        (self.host_library / "libraryfolder.vdf").write_text(existing)

        cid, created = library.ensure_marker_contentid(self.host_library, label="New")

        self.assertEqual(cid, "4056920491881948")
        self.assertFalse(created)
        # Rewriting it would rename the library in the client that owns it.
        self.assertEqual(self.marker_text(self.host_library), existing)

    def test_a_space_separated_marker_is_read_too(self):
        (self.host_library / "libraryfolder.vdf").write_text(
            '"libraryfolder" { "contentid" "1234567890" }')
        self.assertEqual(library.ensure_marker_contentid(self.host_library),
                         ("1234567890", False))

    def test_the_contentid_the_owning_client_recorded_is_reused(self):
        # Inventing a different one makes that client prune the folder.
        (self.host_library / "config").mkdir()
        (self.host_library / "config" / "libraryfolders.vdf").write_text(
            '"libraryfolders"\n{\n\t"0"\n\t{\n'
            f'\t\t"path"\t\t"{self.host_library}"\n'
            '\t\t"contentid"\t\t"8080808080"\n\t}\n}\n')

        cid, _ = library.ensure_marker_contentid(self.host_library)

        self.assertEqual(cid, "8080808080")
        self.assertEqual(self.field(self.marker_text(self.host_library),
                                    "contentid"), "8080808080")

    def test_a_recorded_contentid_under_steamapps_is_found(self):
        (self.host_library / "steamapps").mkdir()
        (self.host_library / "steamapps" / "libraryfolders.vdf").write_text(
            '"libraryfolders"\n{\n\t"0"\n\t{\n'
            '\t\t"path"\t\t"/somewhere/else"\n'
            '\t\t"contentid"\t\t"1111"\n\t}\n\t"1"\n\t{\n'
            f'\t\t"path"\t\t"{self.host_library}"\n'
            '\t\t"contentid"\t\t"2222"\n\t}\n}\n')

        self.assertEqual(library.ensure_marker_contentid(self.host_library)[0], "2222")

    def test_a_recorded_entry_for_another_folder_is_not_borrowed(self):
        (self.host_library / "config").mkdir()
        (self.host_library / "config" / "libraryfolders.vdf").write_text(
            '"libraryfolders"\n{\n\t"0"\n\t{\n'
            '\t\t"path"\t\t"/some/other/library"\n'
            '\t\t"contentid"\t\t"9999"\n\t}\n}\n')

        self.assertNotEqual(library.ensure_marker_contentid(self.host_library)[0],
                            "9999")

    def test_the_marker_is_not_given_a_label_by_default(self):
        # The marker is shared with the client that owns the folder, and a
        # label there renames the library in that client.
        library.ensure_marker_contentid(self.host_library)
        self.assertEqual(self.field(self.marker_text(self.host_library),
                                    "label"), "")

    def test_a_marker_without_a_contentid_is_left_alone(self):
        (self.host_library / "libraryfolder.vdf").write_text(
            '"libraryfolder"\n{\n\t"label"\t\t"Someone Else"\n}\n')

        cid, created = library.ensure_marker_contentid(self.host_library)

        self.assertIsNone(cid)
        self.assertFalse(created)

    def test_a_marker_that_cannot_be_read_is_not_guessed_at(self):
        marker = self.host_library / "libraryfolder.vdf"
        marker.write_text("whatever")
        with patch.object(library.Path, "read_text",
                          side_effect=OSError(13, "denied")):
            cid, created = library.ensure_marker_contentid(self.host_library)

        self.assertIsNone(cid)
        self.assertFalse(created)

    def linux_steam(self, where):
        """A Linux Steam root as env.steam_root, whose libraryfolders.vdf
        under WHERE records this folder with contentid 7070707070."""
        root = self.tmp / f"linux-steam-{where}"
        (root / where).mkdir(parents=True)
        (root / where / "libraryfolders.vdf").write_text(
            '"libraryfolders"\n{\n\t"0"\n\t{\n'
            f'\t\t"path"\t\t"{root}"\n'
            '\t\t"contentid"\t\t"1212121212"\n\t}\n\t"1"\n\t{\n'
            f'\t\t"path"\t\t"{self.host_library}"\n'
            '\t\t"contentid"\t\t"7070707070"\n\t}\n}\n')
        self.env.steam_root = root
        return root

    def test_the_contentid_the_linux_client_recorded_is_reused(self):
        # The folder belongs to the Linux client, which prunes it on exit if
        # its marker disagrees with what it recorded.
        for where in ("config", "steamapps"):
            with self.subTest(where=where):
                marker = self.host_library / "libraryfolder.vdf"
                marker.unlink(missing_ok=True)
                self.linux_steam(where)

                self.assertEqual(
                    library.ensure_marker_contentid(self.host_library),
                    ("7070707070", True))
                self.assertEqual(self.field(self.marker_text(self.host_library),
                                            "contentid"), "7070707070")

    def test_a_linux_client_list_that_cannot_be_read_writes_no_marker(self):
        # A derived id here would be the one the owning client then prunes.
        root = self.tmp / "linux-steam"
        (root / "config" / "libraryfolders.vdf").mkdir(parents=True)
        self.env.steam_root = root

        found, _out, err = self.call(library.ensure_marker_contentid,
                                     self.host_library)

        self.assertEqual(found, (None, False))
        self.assertIn("cannot read", err)
        self.assertFalse((self.host_library / "libraryfolder.vdf").exists())

    def test_a_marker_that_cannot_be_written_reports_no_id(self):
        with patch.object(library, "atomic_write",
                          side_effect=OSError(28, "no space")):
            cid, created = library.ensure_marker_contentid(self.host_library)

        self.assertIsNone(cid)
        self.assertFalse(created)


class AddTests(LibraryTestCase):
    def marker_id(self, host):
        return self.field((host / "libraryfolder.vdf").read_text(), "contentid")

    def test_a_registered_folder_matches_its_own_marker(self):
        # The entry and the marker must agree or the client prunes the entry
        # the next time it writes the file, which looks like nothing happened.
        code, _, _ = self.call(library.add, "D:\\SteamLibrary")
        text = self.vdf.read_text()

        self.assertEqual(code, 0)
        self.assertEqual(self.field(text, "contentid", block="1"),
                         self.marker_id(self.host_library))

    def test_the_entry_records_the_windows_path_and_a_label(self):
        self.call(library.add, "D:\\SteamLibrary")
        text = self.vdf.read_text()

        self.assertEqual(self.field(text, "path", block="1"),
                         "D:\\\\SteamLibrary")
        self.assertEqual(self.field(text, "label", block="1"), "SteamLibrary")
        self.assertTrue(self.field(text, "totalsize", block="1").isdigit())

    def test_the_result_is_still_a_readable_library_list(self):
        self.call(library.add, "D:\\SteamLibrary")
        self.assertIn(("1", "D:\\SteamLibrary"),
                      library.entries(self.vdf.read_text()))

    def test_slot_zero_is_seeded_with_the_client_s_own_install(self):
        # Steam rewrites slot 0 to point at itself, so an adopted library put
        # there is quietly turned into an entry for the client's own directory.
        self.call(library.add, "D:\\SteamLibrary")
        text = self.vdf.read_text()

        self.assertEqual(self.field(text, "path", block="0"),
                         "C:\\\\Program Files (x86)\\\\Steam")
        self.assertEqual(self.field(text, "path", block="1"),
                         "D:\\\\SteamLibrary")

    def test_an_adopted_library_is_never_given_slot_zero(self):
        (self.prefix / "dosdevices" / "c:").unlink()
        code, _, _ = self.call(library.add, "D:\\SteamLibrary")
        entries = library.entries(self.vdf.read_text())

        self.assertEqual(code, 0)
        self.assertEqual(entries, [("1", "D:\\SteamLibrary")])

    def test_an_already_registered_folder_is_left_alone(self):
        self.call(library.add, "D:\\SteamLibrary")
        before = self.vdf.read_text()

        code, out, _ = self.call(library.add, "D:\\SteamLibrary")

        self.assertEqual(code, 0)
        self.assertIn("already registered", out)
        self.assertEqual(self.vdf.read_text(), before)

    def test_the_duplicate_check_ignores_case_escaping_and_trailing_slashes(self):
        self.call(library.add, "D:\\SteamLibrary")
        before = self.vdf.read_text()

        for variant in ("d:\\steamlibrary", "D:\\\\SteamLibrary",
                        "D:\\SteamLibrary\\"):
            with self.subTest(path=variant):
                code, out, _ = self.call(library.add, variant)
                self.assertEqual(code, 0)
                self.assertIn("already registered", out)
                self.assertEqual(self.vdf.read_text(), before)

    def test_a_second_library_takes_the_next_free_index(self):
        second = self.disk / "Second"
        second.mkdir()
        self.call(library.add, "D:\\SteamLibrary")
        self.call(library.add, "D:\\Second")

        self.assertEqual(
            library.entries(self.vdf.read_text()),
            [("0", "C:\\Program Files (x86)\\Steam"),
             ("1", "D:\\SteamLibrary"),
             ("2", "D:\\Second")],
        )

    def test_entries_that_are_already_there_are_kept(self):
        second = self.disk / "Second"
        second.mkdir()
        self.vdf.write_text(SAMPLE)

        self.call(library.add, "D:\\Second")
        text = self.vdf.read_text()

        self.assertEqual(self.field(text, "contentid", block="1"),
                         "2222222222222222")
        self.assertEqual(self.field(text, "path", block="2"), "D:\\\\Second")

    def test_a_new_library_does_not_borrow_a_label_already_in_use(self):
        other = self.tmp / "nvme1" / "SteamLibrary"
        other.mkdir(parents=True)
        (self.prefix / "dosdevices" / "e:").symlink_to(self.tmp / "nvme1")
        self.vdf.write_text(SAMPLE)

        self.call(library.add, "E:\\SteamLibrary")
        text = self.vdf.read_text()

        self.assertEqual(self.field(text, "label", block="2"),
                         "SteamLibrary (nvme1)")

    def test_the_previous_file_is_backed_up_before_it_is_replaced(self):
        second = self.disk / "Second"
        second.mkdir()
        self.vdf.write_text(SAMPLE)

        self.call(library.add, "D:\\Second")

        self.assertEqual(Path(str(self.vdf) + ".bak").read_text(), SAMPLE)

    def test_a_path_that_is_not_mapped_into_the_prefix_is_refused(self):
        self.vdf.write_text(SAMPLE)
        code, _, err = self.call(library.add, "Q:\\Games")

        self.assertEqual(code, 1)
        self.assertIn("drive mapped", err)
        self.assertEqual(self.vdf.read_text(), SAMPLE)

    def test_a_folder_that_does_not_exist_is_refused(self):
        self.vdf.write_text(SAMPLE)
        code, _, err = self.call(library.add, "D:\\Missing")

        self.assertEqual(code, 1)
        self.assertIn("cannot resolve", err)
        self.assertEqual(self.vdf.read_text(), SAMPLE)

    def test_a_file_with_no_closing_brace_is_not_guessed_at(self):
        self.vdf.write_text('"libraryfolders"\n')
        code, _, err = self.call(library.add, "D:\\SteamLibrary")

        self.assertEqual(code, 1)
        self.assertIn("refusing to guess", err)
        self.assertEqual(self.vdf.read_text(), '"libraryfolders"\n')

    def test_the_file_is_created_when_the_client_has_never_written_one(self):
        self.vdf.parent.rmdir()
        code, _, _ = self.call(library.add, "D:\\SteamLibrary")

        self.assertEqual(code, 0)
        self.assertTrue(self.vdf.is_file())
        self.assertEqual(library.entries(self.vdf.read_text())[-1],
                         ("1", "D:\\SteamLibrary"))

    def test_a_list_that_cannot_be_read_is_refused_before_any_marker(self):
        self.vdf.mkdir()

        code, _out, err = self.call(library.add, "D:\\SteamLibrary")

        self.assertEqual(code, 1)
        self.assertIn("cannot read", err)
        self.assertTrue(self.vdf.is_dir())
        self.assertFalse((self.host_library / "libraryfolder.vdf").exists())
        self.assertFalse((self.client_dir / "libraryfolder.vdf").exists())

    def test_a_list_it_may_not_read_is_left_as_it_was(self):
        # Rewritten from an empty list, it would keep only slot 0 and the new
        # entry: every other library the client had would be gone.
        self.vdf.write_text(SAMPLE)
        with patch.object(library.Path, "read_text",
                          side_effect=PermissionError(13, "Permission denied")):
            code, _out, err = self.call(library.add, "D:\\Games")

        self.assertEqual(code, 1)
        self.assertIn(f"cannot read {self.vdf}", err)
        self.assertEqual(self.vdf.read_text(), SAMPLE)

    def test_adopting_a_library_does_not_rename_it(self):
        self.call(library.add, "D:\\SteamLibrary")
        marker = (self.host_library / "libraryfolder.vdf").read_text()

        self.assertEqual(self.field(marker, "label"), "")
        self.assertEqual(
            self.field(self.vdf.read_text(), "label", block="1"),
            "SteamLibrary",
        )


class CommandTests(LibraryTestCase):
    def run_main(self, *argv):
        return self.call(library.main, ["winsteam_library.py", *argv])

    def test_no_arguments_prints_the_usage(self):
        code, out, err = self.run_main()
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("winsteam_library.py add", err)

    def test_an_unknown_command_prints_the_usage(self):
        code, out, err = self.run_main("remove", "D:\\SteamLibrary")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("winsteam_library.py list", err)

    def test_list_shows_every_registered_folder(self):
        self.vdf.write_text(SAMPLE)
        code, out, _ = self.run_main("list")

        self.assertEqual(code, 0)
        self.assertIn("0: C:\\Program Files (x86)\\Steam", out)
        self.assertIn("1: D:\\SteamLibrary", out)

    def test_list_works_with_no_file_at_all(self):
        code, out, _ = self.run_main("list")
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "")

    def test_list_reads_a_list_it_cannot_open_as_empty(self):
        # list writes nothing, so it only says what it can see.
        self.vdf.mkdir()
        code, out, _ = self.run_main("list")
        self.assertEqual(code, 0)
        self.assertEqual(out, "")

    def test_add_without_a_path_prints_the_usage(self):
        code, out, err = self.run_main("add")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("usage: winsteam_library.py", err)

    def test_add_refuses_while_the_client_is_running(self):
        # The client rewrites this file when it exits, so the edit would go.
        self.vdf.write_text(SAMPLE)
        with patch.object(library, "steam_client_running", return_value=True):
            code, _, err = self.run_main("add", "D:\\SteamLibrary")

        self.assertEqual(code, 1)
        self.assertIn("Stop the client first", err)
        self.assertEqual(self.vdf.read_text(), SAMPLE)

    def test_add_registers_the_folder_when_the_client_is_stopped(self):
        with patch.object(library, "steam_client_running", return_value=False):
            code, _, _ = self.run_main("add", "D:\\SteamLibrary")

        self.assertEqual(code, 0)
        self.assertIn(("1", "D:\\SteamLibrary"),
                      library.entries(self.vdf.read_text()))

    def test_the_running_check_is_scoped_to_our_prefix(self):
        # A steam.exe only counts when its wine prefix is WinSteam's own, not
        # any client the user happens to have running elsewhere.
        import winsteam.env as env_mod
        proc = self.tmp / "proc"
        proc.mkdir()
        with patch.object(env_mod, "PROC", proc):
            self.assertFalse(library.steam_client_running())
            ours = proc / "77"
            ours.mkdir()
            (ours / "comm").write_text("steam.exe\n")
            (ours / "environ").write_bytes(
                f"WINEPREFIX={env_mod.env.prefix}\0".encode())
            self.assertTrue(library.steam_client_running())


class DriveMappingTests(LibraryTestCase):
    def test_a_letter_with_no_mapping_resolves_to_nothing(self):
        for winpath in ("Z:\\Games", "z:\\", "Q:\\SteamLibrary"):
            with self.subTest(winpath=winpath):
                self.assertIsNone(library.win_to_host(winpath))

    def test_a_mapped_letter_still_resolves(self):
        self.assertEqual(library.win_to_host("D:\\SteamLibrary"),
                         self.host_library)

    def test_a_path_cannot_climb_out_of_the_drive_it_names(self):
        for winpath in ("D:\\..\\..\\etc", "D:\\..", "D:\\a\\..\\..\\.."):
            with self.subTest(winpath=winpath):
                self.assertIsNone(library.win_to_host(winpath))

    def test_a_harmless_dot_segment_is_simply_dropped(self):
        self.assertEqual(library.win_to_host("D:\\.\\SteamLibrary"),
                         self.host_library)
        self.assertEqual(library.win_to_host("D:\\Games\\..\\SteamLibrary"),
                         self.host_library)


class RecordEscapingTests(LibraryTestCase):
    def test_a_quote_in_a_folder_name_does_not_break_the_record(self):
        block = library.entry_block(2, 'D:\\My "Games"', "3333", 0,
                                    label='My "Games"')

        # Four quoted fields plus the index line: eighteen quotes that end a
        # string, and every quote from the folder name escaped rather than
        # ending one early.
        self.assertEqual(len(re.findall(r'(?<!\\)"', block)), 18)
        self.assertIn('\\"Games\\"', block)

    def test_a_written_record_reads_back_as_one_entry(self):
        self.vdf.write_text(SAMPLE)
        awkward = self.disk / 'Odd "Name"'
        awkward.mkdir()

        code, _out, _err = self.call(library.add, 'D:\\Odd "Name"')

        self.assertEqual(code, 0)
        text = self.vdf.read_text()
        self.assertEqual(text.count('"path"'), 3)
        self.assertEqual(len(library.entries(text)), 3)


class SlotAllocationTests(LibraryTestCase):
    def test_a_block_without_a_path_still_holds_its_slot(self):
        self.vdf.write_text(
            '"libraryfolders"\n{\n'
            '\t"0"\n\t{\n\t\t"label"\t\t""\n\t}\n'
            '\t"1"\n\t{\n\t\t"label"\t\t""\n\t}\n'
            '}\n')

        code, out, _err = self.call(library.add, "D:\\SteamLibrary")

        self.assertEqual(code, 0)
        self.assertIn("index 2", out)
        self.assertEqual(sorted(library.used_indices(self.vdf.read_text())),
                         ["0", "1", "2"])

    def test_an_app_id_inside_a_block_is_not_mistaken_for_a_slot(self):
        self.vdf.write_text(SAMPLE.replace(
            '\t\t"totalsize"\t\t"500107862016"\n',
            '\t\t"totalsize"\t\t"500107862016"\n'
            '\t\t"apps"\n\t\t{\n\t\t\t"220"\t\t"12345"\n\t\t}\n'))

        self.assertEqual(sorted(library.used_indices(self.vdf.read_text())),
                         ["0", "1"])


class RefusalLeavesNothingBehindTests(LibraryTestCase):
    def test_a_file_it_cannot_edit_is_refused_before_any_marker_is_written(self):
        self.vdf.write_text('"libraryfolders"\n{\n\t"0"\n')

        code, _out, err = self.call(library.add, "D:\\SteamLibrary")

        self.assertEqual(code, 1)
        self.assertIn("closing brace", err)
        self.assertFalse((self.host_library / "libraryfolder.vdf").exists())
        self.assertFalse(
            (self.client_dir / "libraryfolder.vdf").exists())


if __name__ == "__main__":
    unittest.main()
