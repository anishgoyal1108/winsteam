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


# An appmanifest as either client writes one, cut to what matters here.
TERRARIA = '''"AppState"
{
	"appid"		"105600"
	"name"		"Terraria"
	"StateFlags"		"4"
	"installdir"		"Terraria"
	"buildid"		"16547892"
	"InstalledDepots"
	{
		"105601"
		{
			"manifest"		"6582930167153291234"
			"size"		"563318743"
		}
		"731"
		{
			"manifest"		"7"
			"size"		"10"
			"dlcappid"		"409210"
		}
	}
	"SharedDepots"
	{
		"228988"		"228980"
	}
	"UserConfig"
	{
		"language"		"english"
	}
}
'''


class InstalledDepotsTests(unittest.TestCase):
    """Which depots a manifest calls installed. The app cache says what
    platform each is for; together they say whose build is on disk."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "appmanifest_105600.acf"

    def depots(self, text):
        self.path.write_text(text)
        return steamfiles.installed_depots(self.path)

    def test_the_depots_of_the_block_are_listed_in_order(self):
        self.assertEqual(self.depots(TERRARIA), ("105601", "731"))

    def test_a_shared_depot_is_not_an_installed_one(self):
        only_shared = TERRARIA.replace('"InstalledDepots"', '"FormerDepots"')
        self.assertEqual(self.depots(only_shared), ())

    def test_a_number_inside_a_depot_is_not_a_depot(self):
        nested = TERRARIA.replace(
            '\t\t\t"dlcappid"\t\t"409210"\n',
            '\t\t\t"dlcappid"\t\t"409210"\n'
            '\t\t\t"9001"\n\t\t\t{\n\t\t\t\t"1"\n\t\t\t\t{\n\t\t\t\t}\n\t\t\t}\n')
        self.assertIn('"9001"', nested)
        self.assertEqual(self.depots(nested), ("105601", "731"))

    def test_a_depot_after_a_nested_one_is_still_listed(self):
        nested = TERRARIA.replace(
            '\t\t"731"\n',
            '\t\t"7"\n\t\t{\n\t\t\t"8"\n\t\t\t{\n\t\t\t}\n\t\t}\n\t\t"731"\n')
        self.assertEqual(self.depots(nested), ("105601", "7", "731"))

    def test_only_a_number_names_a_depot(self):
        odd = TERRARIA.replace('\t\t"731"\n', '\t\t"branch"\n')
        self.assertEqual(self.depots(odd), ("105601",))

    def test_an_empty_block_and_no_block_list_nothing(self):
        self.assertEqual(
            self.depots('"AppState"\n{\n\t"InstalledDepots"\n\t{\n\t}\n}\n'), ())
        self.assertEqual(self.depots('"AppState"\n{\n\t"appid"\t\t"5"\n}\n'), ())

    def test_what_follows_the_block_is_not_in_it(self):
        # A numbered table in a later block sits as deep as a depot does.
        after = TERRARIA.replace(
            '\t\t"language"\t\t"english"\n',
            '\t\t"language"\t\t"english"\n\t\t"4242"\n\t\t{\n\t\t}\n')
        self.assertIn('"4242"', after)
        self.assertEqual(self.depots(after), ("105601", "731"))

    def test_an_unreadable_manifest_lists_nothing(self):
        self.assertEqual(steamfiles.installed_depots(self.path), ())
        self.path.mkdir()
        self.assertEqual(steamfiles.installed_depots(self.path), ())


if __name__ == "__main__":
    unittest.main()
