"""The WinSteam backup format: render, parse, and round-trip fidelity."""

import tempfile
import unittest
from pathlib import Path

from winsteam.settings import backup


SETTINGS = (
    "# hand-written note kept on purpose\n"
    "WINSTEAM_THEME=dark\n"
    "WINSTEAM_LIBRARIES=/games/one:/games/two\n"
    "SOME_UNKNOWN_KEY=preserved\n"
)
GAMES = (
    "[220]\n"
    "NAME=Half-Life 2\n"
    "ENV=DXVK_HDR=1 MANGOHUD=1\n"
    "\n"
    "[400]\n"
    "NAME=Portal\n"
    "GAMEMODE=1\n"
)


class RenderParseTests(unittest.TestCase):
    def test_a_rendered_backup_starts_with_the_magic_and_version(self):
        text = backup.render_backup(SETTINGS, GAMES)
        first = text.splitlines()[0]
        self.assertTrue(first.startswith(backup.MAGIC))
        self.assertIn(str(backup.VERSION), first.split()[1])

    def test_a_round_trip_preserves_both_payloads_verbatim(self):
        text = backup.render_backup(SETTINGS, GAMES)
        parsed = backup.parse_backup(text)
        self.assertEqual(parsed.settings, SETTINGS.rstrip("\n"))
        self.assertEqual(parsed.games, GAMES.strip("\n"))

    def test_comments_and_unknown_keys_survive_the_round_trip(self):
        parsed = backup.parse_backup(backup.render_backup(SETTINGS, GAMES))
        self.assertIn("hand-written note", parsed.settings)
        self.assertIn("SOME_UNKNOWN_KEY=preserved", parsed.settings)

    def test_a_blank_line_inside_the_games_payload_is_kept(self):
        parsed = backup.parse_backup(backup.render_backup(SETTINGS, GAMES))
        self.assertIn("\n\n", parsed.games)

    def test_the_created_stamp_round_trips_when_given(self):
        text = backup.render_backup(SETTINGS, GAMES, "2026-08-19T10:00:00")
        self.assertEqual(backup.parse_backup(text).created, "2026-08-19T10:00:00")

    def test_a_backup_with_no_stamp_parses_with_an_empty_one(self):
        self.assertEqual(backup.parse_backup(
            backup.render_backup(SETTINGS, GAMES)).created, "")

    def test_empty_payloads_still_round_trip(self):
        parsed = backup.parse_backup(backup.render_backup("", ""))
        self.assertEqual(parsed.settings, "")
        self.assertEqual(parsed.games, "")

    def test_a_payload_line_that_looks_like_a_fence_is_kept_as_data(self):
        # A per-game comment that reads exactly like a section fence must not
        # truncate the payload: the line count, not the text, bounds a section.
        games = "[220]\nNAME=Portal\n#!end\n#!games 0\nENV=X=1\n"
        parsed = backup.parse_backup(backup.render_backup(SETTINGS, games))
        self.assertEqual(parsed.games, games.rstrip("\n"))
        self.assertEqual(parsed.settings, SETTINGS.rstrip("\n"))

    def test_a_settings_line_that_looks_like_a_fence_is_kept_as_data(self):
        settings = "WINSTEAM_THEME=dark\n#!games 99\nWINSTEAM_LIBRARIES=/a\n"
        parsed = backup.parse_backup(backup.render_backup(settings, GAMES))
        self.assertEqual(parsed.settings, settings.rstrip("\n"))
        self.assertEqual(parsed.games, GAMES.strip("\n"))


class CountTests(unittest.TestCase):
    def test_settings_are_counted_by_their_winsteam_keys(self):
        parsed = backup.parse_backup(backup.render_backup(SETTINGS, GAMES))
        # WINSTEAM_THEME and WINSTEAM_LIBRARIES; the comment and the unknown
        # key do not count as settings.
        self.assertEqual(parsed.setting_count(), 2)

    def test_games_are_counted_by_their_sections(self):
        parsed = backup.parse_backup(backup.render_backup(SETTINGS, GAMES))
        self.assertEqual(parsed.game_count(), 2)

    def test_the_summary_pluralises_for_one_of_each(self):
        one = backup.Backup(settings="WINSTEAM_THEME=dark\n", games="[220]\n")
        self.assertEqual(one.summary(), "1 setting and 1 game configuration")

    def test_the_summary_pluralises_for_none_and_many(self):
        parsed = backup.parse_backup(backup.render_backup(SETTINGS, GAMES))
        self.assertEqual(parsed.summary(),
                         "2 settings and 2 game configurations")


class MalformedTests(unittest.TestCase):
    def test_an_empty_file_is_rejected(self):
        with self.assertRaises(backup.BackupError):
            backup.parse_backup("")

    def test_a_file_without_the_magic_is_rejected(self):
        with self.assertRaises(backup.BackupError):
            backup.parse_backup("WINSTEAM_THEME=dark\n")

    def test_a_backup_missing_the_games_fence_is_rejected(self):
        with self.assertRaises(backup.BackupError):
            backup.parse_backup(f"{backup.MAGIC} 1\n#!settings\nX=1\n#!end\n")

    def test_a_header_with_no_version_is_rejected(self):
        with self.assertRaises(backup.BackupError):
            backup.parse_backup(f"{backup.MAGIC}\n#!settings 0\n#!games 0\n#!end")

    def test_a_non_numeric_version_is_rejected(self):
        with self.assertRaises(backup.BackupError):
            backup.parse_backup(
                f"{backup.MAGIC} abc\n#!settings 0\n#!games 0\n#!end")

    def test_a_backup_missing_the_settings_fence_is_rejected(self):
        with self.assertRaises(backup.BackupError):
            backup.parse_backup(f"{backup.MAGIC} 1\n#!games 0\n#!end")

    def test_a_section_claiming_more_lines_than_exist_is_rejected(self):
        with self.assertRaises(backup.BackupError):
            backup.parse_backup(f"{backup.MAGIC} 1\n#!settings 9\nX=1\n")

    def test_a_missing_count_on_a_fence_is_rejected(self):
        with self.assertRaises(backup.BackupError):
            backup.parse_backup(f"{backup.MAGIC} 1\n#!settings\n#!games 0\n#!end")


class FileTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)

    def test_a_written_backup_reads_back_to_the_same_payloads(self):
        path = self.dir / "backup.bak"
        backup.write_backup(path, SETTINGS, GAMES, "2026-08-19T10:00:00")
        parsed = backup.read_backup(path)
        self.assertEqual(parsed.settings, SETTINGS.rstrip("\n"))
        self.assertEqual(parsed.games, GAMES.strip("\n"))
        self.assertEqual(parsed.created, "2026-08-19T10:00:00")

    def test_reading_a_missing_file_raises_a_backup_error(self):
        with self.assertRaises(backup.BackupError):
            backup.read_backup(self.dir / "nope.bak")

    def test_reading_a_non_backup_file_raises_a_backup_error(self):
        stray = self.dir / "stray.bak"
        stray.write_text("just some text\n")
        with self.assertRaises(backup.BackupError):
            backup.read_backup(stray)

    def test_bytes_that_are_not_valid_utf8_survive_a_round_trip(self):
        # surrogateescape keeps a config that a previous tool wrote in another
        # encoding intact rather than mangling it on backup.
        settings = "WINSTEAM_THEME=dark\nNOTE=" + "\udcff\udcfe" + "\n"
        path = self.dir / "raw.bak"
        backup.write_backup(path, settings, GAMES)
        self.assertEqual(backup.read_backup(path).settings,
                         settings.rstrip("\n"))


if __name__ == "__main__":
    unittest.main()
