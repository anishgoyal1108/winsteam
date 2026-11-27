"""Direct coverage of the shared VDF and appmanifest helpers."""

import tempfile
import unittest
from pathlib import Path

from winsteam import steamfiles


class ManifestTests(unittest.TestCase):
    def test_a_field_is_read_from_the_quoted_form(self):
        text = '"AppState"\n{\n\t"name"\t\t"Half-Life 2"\n}\n'
        self.assertEqual(steamfiles.manifest_field(text, "name"), "Half-Life 2")

    def test_a_missing_field_reads_as_none(self):
        self.assertIsNone(steamfiles.manifest_field('"AppState"\n{\n}\n', "name"))

    def test_a_manifest_yields_the_fields_it_carries_and_empty_for_the_rest(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "appmanifest_220.acf"
            path.write_text('"AppState"\n{\n\t"name"\t\t"HL2"\n'
                            '\t"installdir"\t\t"Half-Life 2"\n'
                            '\t"StateFlags"\t\t"4"\n}\n')
            fields = steamfiles.read_manifest(path)
        self.assertEqual(fields,
                         {"name": "HL2", "installdir": "Half-Life 2",
                          "StateFlags": "4", "buildid": "",
                          "TargetBuildID": "", "SizeOnDisk": ""})
        self.assertEqual(tuple(fields), steamfiles.MANIFEST_FIELDS)

    def test_an_unreadable_manifest_reads_as_none(self):
        self.assertIsNone(steamfiles.read_manifest(Path("/no/such/appmanifest_1.acf")))

    def test_the_appid_is_taken_from_the_filename(self):
        self.assertEqual(
            steamfiles.manifest_appid(Path("appmanifest_440.acf")), "440")


class VdfEscapeTests(unittest.TestCase):
    def test_backslash_and_quote_are_escaped(self):
        self.assertEqual(steamfiles.vdf_escape('a\\b"c'), 'a\\\\b\\"c')

    def test_the_named_escapes_round_trip_back(self):
        self.assertEqual(steamfiles.vdf_unescape('a\\\\b\\"c'), 'a\\b"c')

    def test_the_control_escapes_are_resolved(self):
        self.assertEqual(steamfiles.vdf_unescape("line\\ntab\\t"), "line\ntab\t")

    def test_an_unknown_escape_keeps_its_backslash(self):
        self.assertEqual(steamfiles.vdf_unescape("a\\qb"), "a\\qb")

    def test_a_trailing_backslash_is_left_as_is(self):
        self.assertEqual(steamfiles.vdf_unescape("end\\"), "end\\")


class FindBlockTests(unittest.TestCase):
    def test_a_named_block_reports_its_key_open_and_close_lines(self):
        lines = ['"apps"', "{", '\t"220"', "\t{", "\t}", "}"]
        self.assertEqual(steamfiles.find_block(lines, 0, "apps"), (0, 1, 5))

    def test_a_nested_block_of_the_same_shape_is_spanned_whole(self):
        lines = ['"root"', "{", '\t"inner"', "\t{", "\t}", "}"]
        self.assertEqual(steamfiles.find_block(lines, 0, "root"), (0, 1, 5))

    def test_a_missing_block_is_none(self):
        self.assertIsNone(steamfiles.find_block(['"other"', "{", "}"], 0, "apps"))


if __name__ == "__main__":
    unittest.main()
