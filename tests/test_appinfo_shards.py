"""The app cache as the Steam client of 2026-11-26 writes it: a directory of
shards, appcache/appinfo/appinfo_XX.vdf, in place of appcache/appinfo.vdf.

With only the old reader the launcher listed the installed games and nothing
else, on both clients, from the day they updated. Every shard here is built
from the layout the two real caches showed, never copied from them.
"""
import contextlib
import hashlib
import io
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

import winsteam.appinfo
from winsteam.appinfo import AppInfo, load_appinfo

from tests.test_appinfo import AppInfoFile, game, int32, text

# Spelled out from the files, not imported: see tests/test_appinfo.py.
MAGIC_V2A = 0x0756442A
HEADER = 44          # eleven u32
ENTRY = 78           # a directory entry before its two strings
SHA1 = 20            # in front of every app's tree
# Where the header keeps each of its counts and sizes.
H_APPS, H_DIRECTORY, H_STRINGS, H_TABLE, H_DATA = 16, 20, 24, 28, 32


class Shard(AppInfoFile):
    """One appinfo_XX.vdf, assembled the way the client writes it: header,
    directory, string table, then the apps back to back."""

    def __init__(self, number=0, shards=256, universe=1):
        super().__init__(universe=universe)
        self.number = number
        self.shards = shards
        self.regions = {}

    def key(self, name):
        return struct.pack("<I", self.index_of(name))

    def app(self, appid, tree, region="", named=True):
        """An app whose tree names it, as every real one does. `region` is
        the second of the two strings that end its directory entry: empty for
        nearly every app, a country code for a few."""
        body = dict(tree)
        if named:
            body = {"appid": int32(appid), **body}
        self.regions[len(self.sections)] = region
        return self.raw_app(appid, self.encode({"appinfo": body}))

    def entry(self, appid, offset, size, region=""):
        return (struct.pack("<3I", appid, offset, size)
                # info_state, change number, last_updated, pics token
                + struct.pack("<3IQ", 0x40, 37042724, 1795793263, 0)
                # a flag, the text sha1, the app's type, its parent, a zero
                + b"\x00" + b"\x11" * 20 + struct.pack("<3I", 1, 0, 0)
                # a flag and three numbers nothing reads
                + b"\x00" + struct.pack("<3I", 4, 0, 1)
                + b"\x00" + region.encode() + b"\x00")

    def record(self, payload):
        return hashlib.sha1(payload).digest() + payload

    def parts(self, entry=None, gap=b""):
        """(directory, string table, data). `gap` goes between the records;
        `entry` replaces the entry writer."""
        entry = entry or self.entry
        directory = data = b""
        for n, (appid, payload, _size) in enumerate(self.sections):
            record = self.record(payload)
            if data:
                data += gap
            directory += entry(appid, len(data), len(record),
                               self.regions.get(n, ""))
            data += record
        table = b"".join(s.encode("utf-8") + b"\x00" for s in self.strings)
        return directory, table, data

    def assemble(self, directory, table, data, apps=None, strings=None):
        head = struct.pack(
            "<9I", MAGIC_V2A, self.universe, self.number, self.shards,
            len(self.sections) if apps is None else apps, len(directory),
            len(self.strings) if strings is None else strings,
            len(table), len(data))
        head += struct.pack("<I", zlib.crc32(directory + table))
        head += struct.pack("<I", zlib.crc32(head))
        return head + directory + table + data

    def to_bytes(self, **how):
        return self.assemble(*self.parts(**how))


def patched(data, offset, value):
    """`data` with one u32 of its header replaced."""
    out = bytearray(data)
    struct.pack_into("<I", out, offset, value)
    return bytes(out)


class ShardCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "steam"
        self.cache = self.root / "appcache" / "appinfo"
        self.cache.mkdir(parents=True)

    def write(self, number, data):
        (self.cache / f"appinfo_{number:02x}.vdf").write_bytes(data)

    def load(self, *shards):
        for number, data in enumerate(shards):
            self.write(number, data)
        return AppInfo(self.cache).load()

    def two_games(self):
        return (Shard().app(440, game("Team Fortress 2"))
                .app(620, game("Portal 2")))


class ShardFormatTests(ShardCase):
    def test_constants_match_the_on_disk_format(self):
        self.assertEqual(winsteam.appinfo.MAGIC_V2A, MAGIC_V2A)
        self.assertEqual(winsteam.appinfo.SHARD_HEADER.size, HEADER)
        self.assertEqual(winsteam.appinfo.SHARD_ENTRY.size, ENTRY)
        self.assertEqual(winsteam.appinfo.RECORD_SHA1, SHA1)
        self.assertEqual(winsteam.appinfo.SHARD_DIRECTORY, "appinfo")

    def test_the_fixture_is_laid_out_as_the_real_shards_are(self):
        # An empty shard on disk is 44 bytes, and one with a single app whose
        # entry ends in two empty strings has an 80-byte directory.
        self.assertEqual(len(Shard().to_bytes()), HEADER)
        directory, _table, _data = Shard().app(70, game("Half-Life")).parts()
        self.assertEqual(len(directory), ENTRY + 2)

    def test_a_directory_of_shards_yields_every_app(self):
        first = Shard(0)
        first.app(440, game("Team Fortress 2",
                            original_release_date=int32(1224466800)))
        first.app(620, game("Portal 2", steam_release_date=int32(1303838400)))
        second = Shard(1).app(322330, game("Don't Starve Together", "Game"))

        info = self.load(first.to_bytes(), second.to_bytes())

        self.assertEqual(info.magic, MAGIC_V2A)
        self.assertEqual(
            info.apps,
            {
                "440": {"name": "Team Fortress 2", "type": "game",
                        "release_date": 1224466800},
                "620": {"name": "Portal 2", "type": "game",
                        "release_date": 1303838400},
                "322330": {"name": "Don't Starve Together", "type": "game",
                           "release_date": 0},
            },
        )

    def test_load_returns_the_instance_so_it_can_be_chained(self):
        self.write(0, self.two_games().to_bytes())
        info = AppInfo(self.cache)
        self.assertIs(info.load(), info)

    def test_an_empty_shard_is_a_shard_with_no_apps(self):
        info = self.load(Shard(0).to_bytes(), self.two_games().to_bytes(),
                         Shard(2).to_bytes())
        self.assertEqual(sorted(info.apps), ["440", "620"])

    def test_a_cache_of_empty_shards_is_a_cache_with_no_apps(self):
        info = self.load(Shard(0).to_bytes(), Shard(1).to_bytes())
        self.assertEqual(info.apps, {})

    def test_each_shard_reads_its_keys_from_its_own_string_table(self):
        # The second shard meets its keys in another order, so the same
        # index means another key there.
        first = Shard(0).app(70, game("Half-Life"))
        second = Shard(1)
        for key in ("type", "name", "common", "appid", "appinfo"):
            second.index_of(key)
        second.app(220, game("Half-Life 2", "DLC"))
        self.assertNotEqual(first.strings, second.strings)

        info = self.load(first.to_bytes(), second.to_bytes())

        self.assertEqual(info.apps["70"]["name"], "Half-Life")
        self.assertEqual(info.apps["220"],
                         {"name": "Half-Life 2", "type": "dlc",
                          "release_date": 0})

    def test_the_keys_are_not_in_the_app_records(self):
        shard = self.two_games()
        _directory, table, data = shard.parts()
        self.assertNotIn(b"name\x00", data)
        self.assertIn(b"name\x00", table)

    def test_an_entry_ends_where_its_strings_end(self):
        # Two apps in the real caches carry "JP" there, and their entries
        # are two bytes longer than every other.
        # Only the directory names these apps, so reading them at all means
        # every entry was found where the one before it ended.
        shard = Shard()
        shard.app(10, game("Counter-Strike"), region="JP", named=False)
        shard.app(20, game("Team Fortress Classic"), named=False)
        shard.app(30, game("Day of Defeat"), region="KR", named=False)
        directory, _table, _data = shard.parts()
        self.assertEqual(len(directory), 3 * (ENTRY + 2) + 4)

        info = self.load(shard.to_bytes())

        self.assertEqual(info.names(),
                         {"10": "Counter-Strike",
                          "20": "Team Fortress Classic",
                          "30": "Day of Defeat"})

    def test_the_directory_says_which_app_a_record_is(self):
        # No appid in the trees: only the directory names these.
        shard = Shard()
        shard.app(10, game("Counter-Strike"), named=False)
        shard.app(20, game("Team Fortress Classic"), named=False)

        info = self.load(shard.to_bytes())

        self.assertEqual(info.names(),
                         {"10": "Counter-Strike",
                          "20": "Team Fortress Classic"})

    def test_a_record_is_found_by_its_offset_not_by_its_turn(self):
        # Something between the records: the directory still points at each.
        shard = self.two_games().app(730, game("Counter-Strike 2"))

        info = self.load(shard.to_bytes(gap=b"\xee" * 7))

        self.assertEqual(sorted(info.apps), ["440", "620", "730"])

    def test_the_hash_in_front_of_a_tree_is_not_part_of_it(self):
        # A hash that reads as the end of a tree: taken for one, the app
        # would be over before its name.
        class EndHash(Shard):
            def record(self, payload):
                return b"\x08" * SHA1 + payload

        shard = EndHash().app(70, game("Half-Life"), named=False)
        info = self.load(shard.to_bytes())
        self.assertEqual(info.names(), {"70": "Half-Life"})

    def test_bytes_after_the_data_are_ignored(self):
        info = self.load(self.two_games().to_bytes() + b"\xff\x00\xde\xad" * 8)
        self.assertEqual(sorted(info.apps), ["440", "620"])

    def test_the_checksums_are_not_enforced(self):
        # A file that fails one is still more likely to name the library
        # than not, and nothing here says what the client does with it.
        data = self.two_games().to_bytes()
        data = patched(patched(data, 36, 0xDEADBEEF), 40, 0x0BADF00D)

        info = self.load(data)

        self.assertEqual(sorted(info.apps), ["440", "620"])

    def test_unicode_names_survive(self):
        shard = Shard().app(1, game("ダークソウル III"))
        shard.app(2, game("\U0001f9c0 Cheese Simulator"))
        info = self.load(shard.to_bytes())
        self.assertEqual(info.names(), {"1": "ダークソウル III",
                                        "2": "\U0001f9c0 Cheese Simulator"})

    def test_only_shard_files_are_read(self):
        self.write(0, self.two_games().to_bytes())
        stray = Shard().app(999, game("Stray")).to_bytes()
        (self.cache / "appinfo_00.vdf.tmp").write_bytes(stray)
        (self.cache / "packageinfo.vdf").write_bytes(stray)
        (self.cache / "appinfo_zz.vdf").mkdir()

        info = AppInfo(self.cache).load()

        self.assertEqual(sorted(info.apps), ["440", "620"])


class ShardWithoutItsDirectoryTests(ShardCase):
    """What follows an entry's first three fields was named by looking at two
    caches. Where a file's directory is not laid out that way, the apps are
    read one after the other from the data, each named by its own tree."""

    def assert_read_back_to_back(self, data, expected=("440", "620")):
        info = self.load(data)
        self.assertEqual(sorted(info.apps), sorted(expected))
        return info

    def test_longer_entries_than_this_reader_knows(self):
        shard = self.two_games()

        def longer(appid, offset, size, region):
            return shard.entry(appid, offset, size, region) + b"\x07\x00\x00\x00"

        info = self.assert_read_back_to_back(shard.to_bytes(entry=longer))
        self.assertEqual(info.apps["620"]["name"], "Portal 2")

    def test_shorter_entries_than_this_reader_knows(self):
        shard = self.two_games()

        def shorter(appid, offset, size, region):
            return shard.entry(appid, offset, size, region)[:40]

        self.assert_read_back_to_back(shard.to_bytes(entry=shorter))

    def test_bytes_left_over_after_the_last_entry(self):
        shard = self.two_games()
        directory, table, data = shard.parts()
        # The second "app" of the directory is no app: without the leftover
        # check its bytes would be taken for an entry of whatever they say.
        self.assert_read_back_to_back(
            shard.assemble(directory + b"\x00" * 3, table, data))

    def test_an_entry_whose_strings_never_end(self):
        shard = self.two_games()
        directory, table, data = shard.parts()
        self.assert_read_back_to_back(
            shard.assemble(directory[:-1] + b"J", table, data))

    def test_a_record_placed_outside_the_data(self):
        shard = self.two_games()

        def outside(appid, offset, size, region):
            return shard.entry(appid, offset + 100000, size, region)

        self.assert_read_back_to_back(shard.to_bytes(entry=outside))

    def test_a_record_that_ends_one_byte_past_the_data(self):
        shard = Shard().app(440, game("Team Fortress 2"))

        def one_more(appid, offset, size, region):
            return shard.entry(appid, offset, size + 1, region)

        self.assert_read_back_to_back(shard.to_bytes(entry=one_more),
                                      expected=("440",))

    def test_a_record_that_ends_exactly_with_the_data_is_the_directorys(self):
        # The last record always does. Named by the directory alone here, so
        # falling back would lose it.
        shard = Shard().app(440, game("Team Fortress 2"), named=False)
        info = self.load(shard.to_bytes())
        self.assertEqual(sorted(info.apps), ["440"])

    def test_a_record_too_small_to_hold_its_hash(self):
        shard = self.two_games()

        def tiny(appid, offset, size, region):
            return shard.entry(appid, offset, SHA1 - 1, region)

        self.assert_read_back_to_back(shard.to_bytes(entry=tiny))

    def test_a_record_of_a_hash_and_nothing_else_is_the_directorys(self):
        # Twenty bytes is a record with an empty tree: no app, and no reason
        # to distrust the rest of the directory.
        shard = Shard().app(440, game("Team Fortress 2"), named=False)
        shard.raw_app(5, b"")
        shard.app(620, game("Portal 2"), named=False)

        info = self.load(shard.to_bytes())

        self.assertEqual(sorted(info.apps), ["440", "620"])

    def test_a_directory_cut_off_at_the_end_of_the_file(self):
        # One app counted, ten bytes of directory, and nothing after them:
        # the entry cannot even be unpacked. Still a shard, with no apps.
        shard = Shard().app(440, game("Team Fortress 2"))
        directory, _table, _data = shard.parts()
        stub = shard.assemble(directory[:10], b"", b"", strings=0)
        self.assertEqual(len(stub), HEADER + 10)

        self.assertEqual(self.load(stub).apps, {})

    def test_an_app_count_no_file_could_hold(self):
        data = patched(self.two_games().to_bytes(), H_APPS, 0xFFFFFFFF)
        self.assert_read_back_to_back(data)

    def test_fewer_apps_counted_than_the_directory_holds(self):
        data = patched(self.two_games().to_bytes(), H_APPS, 1)
        self.assert_read_back_to_back(data)

    def test_the_tree_names_the_app_when_the_directory_cannot(self):
        shard = Shard()
        shard.app(10, game("Counter-Strike"))
        shard.app(20, game("Team Fortress Classic"))

        def lying(appid, offset, size, region):
            return shard.entry(appid + 5000, offset, size, region) + b"\x01"

        info = self.load(shard.to_bytes(entry=lying))

        self.assertEqual(info.names(),
                         {"10": "Counter-Strike",
                          "20": "Team Fortress Classic"})

    def test_a_tree_that_does_not_name_its_app_is_passed_over(self):
        shard = Shard()
        shard.app(10, game("Counter-Strike"))
        shard.app(20, game("Nameless"), named=False)
        shard.raw_app(25, shard.encode({"appinfo": {
            "appid": text("thirty"), "common": {"name": text("Texty")}}}))
        shard.raw_app(26, shard.encode({"appinfo": {
            "appid": int32(0), "common": {"name": text("Zero")}}}))
        shard.raw_app(27, shard.encode({"appinfo": {
            "appid": int32(-27), "common": {"name": text("Negative")}}}))
        shard.app(30, game("Day of Defeat"))
        directory, table, data = shard.parts()

        info = self.load(shard.assemble(directory + b"\x00", table, data))

        # Every app that was kept, whatever its type: three of the trees
        # above have a name and no type.
        self.assertEqual(sorted(info.apps), ["10", "30"])
        self.assertEqual(info.names(),
                         {"10": "Counter-Strike", "30": "Day of Defeat"})

    def test_the_walk_stops_at_a_tree_it_cannot_follow(self):
        shard = Shard()
        shard.app(10, game("Counter-Strike"))
        shard.raw_app(20, b"\x63garbage that is no tree")
        shard.app(30, game("Day of Defeat"))
        directory, table, data = shard.parts()

        info = self.load(shard.assemble(directory + b"\x00", table, data))

        # Where the third starts is unknown once the second cannot be walked.
        self.assertEqual(info.names(), {"10": "Counter-Strike"})

    def test_a_last_record_cut_short_costs_only_itself(self):
        shard = self.two_games()
        directory, table, data = shard.parts()
        cut = data[:-6]

        info = self.load(shard.assemble(directory + b"\x00", table, cut))

        self.assertEqual(info.names(), {"440": "Team Fortress 2"})

    def test_data_that_ends_inside_a_hash(self):
        shard = self.two_games()
        directory, table, data = shard.parts()

        for extra in (1, SHA1 - 1, SHA1):
            with self.subTest(extra=extra):
                info = self.load(shard.assemble(
                    directory + b"\x00", table, data + b"\x00" * extra))
                self.assertEqual(sorted(info.apps), ["440", "620"])


class ShardDamageTests(ShardCase):
    """The cache is read straight off disk while a client may be replacing
    it. A damaged shard costs its own apps and never the rest."""

    def good(self):
        return Shard(1).app(70, game("Half-Life")).to_bytes()

    def assert_only_the_good_shard(self, bad):
        info = self.load(bad, self.good())
        self.assertEqual(info.names(), {"70": "Half-Life"})

    def test_a_bad_record_costs_only_itself(self):
        shard = Shard()
        shard.app(10, game("Counter-Strike"))
        shard.raw_app(20, b"\x63garbage that is no tree")
        shard.app(30, game("Day of Defeat"))

        info = self.load(shard.to_bytes())

        self.assertEqual(info.names(),
                         {"10": "Counter-Strike", "30": "Day of Defeat"})

    def test_a_record_does_not_read_into_the_next_one(self):
        # The first tree lost its ends, and what stands where the second
        # record's hash is reads as the rest of it: a name, then three ends.
        # Bounded by its entry the first is one app with no name; unbounded
        # it would run on and be called "Stolen".
        shard = Shard()
        whole = shard.encode({"appinfo": {"common": {"type": text("game")}}})
        endless = whole[:-3]
        shard.raw_app(10, endless)
        shard.app(20, game("Team Fortress Classic"), named=False)
        bait = (shard.node(0x01, "name", b"Stolen\x00")
                + b"\x08" * 3).ljust(SHA1, b"\x00")
        hashed = shard.record
        shard.record = lambda payload: (
            hashed(payload) if payload == endless else bait + payload)

        info = self.load(shard.to_bytes())

        self.assertEqual(info.names(), {"20": "Team Fortress Classic"})

    def test_another_magic(self):
        for magic in (0x07564429, 0x0756442B, 0):
            with self.subTest(magic=hex(magic)):
                self.assert_only_the_good_shard(
                    patched(self.two_games().to_bytes(), 0, magic))

    def test_a_file_shorter_than_its_header(self):
        for size in (0, 3, HEADER - 1):
            with self.subTest(size=size):
                self.assert_only_the_good_shard(
                    self.two_games().to_bytes()[:size])

    def test_sections_that_run_past_the_end_of_the_file(self):
        data = self.two_games().to_bytes()
        for offset in (H_DIRECTORY, H_TABLE, H_DATA):
            with self.subTest(offset=offset):
                size = struct.unpack_from("<I", data, offset)[0]
                self.assert_only_the_good_shard(patched(data, offset, size + 1))
        self.assert_only_the_good_shard(data[:-1])

    def test_sections_that_end_exactly_with_the_file_are_whole(self):
        info = self.load(self.two_games().to_bytes(), self.good())
        self.assertEqual(sorted(info.apps), ["440", "620", "70"])

    def test_more_strings_counted_than_the_table_can_hold(self):
        data = self.two_games().to_bytes()
        table = struct.unpack_from("<I", data, H_TABLE)[0]
        for count in (table + 1, 0xFFFFFFFF):
            with self.subTest(count=count):
                self.assert_only_the_good_shard(patched(data, H_STRINGS, count))

    def test_a_string_table_that_runs_into_the_data(self):
        # One string more than the table holds: its end is in the first
        # record, and a table read past its own section would find one.
        shard = self.two_games()
        directory, table, data = shard.parts()
        self.assert_only_the_good_shard(shard.assemble(
            directory, table, data, strings=len(shard.strings) + 1))

    def test_a_key_that_points_outside_the_table_costs_its_app(self):
        shard = Shard()
        shard.app(10, game("Counter-Strike"))
        beyond = shard.key_index(0x00, 4000) + bytes([0x08, 0x08])
        shard.raw_app(20, beyond)

        info = self.load(shard.to_bytes())

        self.assertEqual(info.names(), {"10": "Counter-Strike"})

    def test_a_shard_that_cannot_be_opened(self):
        self.write(0, self.good())
        (self.cache / "appinfo_05.vdf").mkdir()
        info = AppInfo(self.cache).load()
        self.assertEqual(info.names(), {"70": "Half-Life"})

    def test_no_usable_shard_is_not_a_cache(self):
        for shards in ((), (b"",), (b"\x2a\x44\x56\x07", b"not a shard")):
            with self.subTest(shards=len(shards)):
                for stale in self.cache.glob("*"):
                    stale.unlink()
                with self.assertRaises(ValueError):
                    self.load(*shards)

    def test_every_truncation_ends_in_apps_or_a_refusal(self):
        shard = self.two_games().app(730, game("Counter-Strike 2"), region="JP")
        data = shard.to_bytes()
        for size in range(len(data)):
            self.write(0, data[:size])
            try:
                info = AppInfo(self.cache).load()
            except ValueError:
                continue
            self.assertLessEqual(set(info.apps), {"440", "620", "730"})


class LoadAppinfoLayoutTests(ShardCase):
    """load_appinfo() is what the launcher calls, once per Steam client."""

    def old_file(self, appid=220, name="Half-Life 2"):
        path = self.root / "appcache" / "appinfo.vdf"
        path.write_bytes(AppInfoFile().app(appid, game(name)).to_bytes())
        return path

    def test_the_shard_directory_is_read(self):
        self.write(0, self.two_games().to_bytes())
        info = load_appinfo(self.root)
        self.assertEqual(sorted(info.names()), ["440", "620"])
        self.assertEqual(info.path, self.cache)

    def test_the_single_file_is_still_read_where_there_is_no_directory(self):
        self.cache.rmdir()
        path = self.old_file()
        info = load_appinfo(self.root)
        self.assertEqual(info.names(), {"220": "Half-Life 2"})
        self.assertEqual(info.path, path)

    def test_the_directory_wins_over_a_file_left_beside_it(self):
        # A client that writes shards has stopped writing the file.
        self.old_file()
        self.write(0, self.two_games().to_bytes())
        self.assertEqual(sorted(load_appinfo(self.root).names()),
                         ["440", "620"])

    def test_the_file_is_read_when_the_directory_holds_no_usable_shard(self):
        self.old_file()
        for shards in ((), (b"torn",)):
            with self.subTest(shards=len(shards)):
                for number, data in enumerate(shards):
                    self.write(number, data)
                self.assertEqual(load_appinfo(self.root).names(),
                                 {"220": "Half-Life 2"})

    def test_a_file_named_like_the_directory_is_not_a_cache(self):
        self.cache.rmdir()
        self.cache.write_bytes(self.two_games().to_bytes())
        self.assertIsNone(load_appinfo(self.root))
        self.old_file()
        self.assertEqual(load_appinfo(self.root).names(),
                         {"220": "Half-Life 2"})

    def test_neither_layout_readable_is_none(self):
        self.assertIsNone(load_appinfo(self.root))
        self.write(0, b"torn")
        (self.root / "appcache" / "appinfo.vdf").write_bytes(b"torn too")
        self.assertIsNone(load_appinfo(self.root))

    def test_an_unexpected_parser_error_falls_back_and_is_said(self):
        # Kept from crashing the game list, but not swallowed silently: a
        # parser bug would otherwise look like an empty cache for ever.
        self.old_file()
        self.write(0, self.two_games().to_bytes())
        stderr = io.StringIO()
        with patch.object(AppInfo, "_load_shard",
                          side_effect=IndexError("index out of range")), \
                contextlib.redirect_stderr(stderr):
            info = load_appinfo(self.root)

        self.assertEqual(info.names(), {"220": "Half-Life 2"})
        lines = stderr.getvalue().splitlines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("IndexError", lines[0])
        self.assertIn(str(self.cache), lines[0])

    def test_an_unreadable_or_foreign_cache_falls_back_silently(self):
        self.old_file()
        self.write(0, b"torn")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            info = load_appinfo(self.root)

        self.assertEqual(info.names(), {"220": "Half-Life 2"})
        self.assertEqual(stderr.getvalue(), "")

    def test_names_and_metadata_filter_by_type_as_before(self):
        shard = Shard().app(440, game("Team Fortress 2"))
        shard.app(1493710, game("Proton Experimental", "Tool"))
        self.write(0, shard.to_bytes())

        info = load_appinfo(self.root)

        self.assertEqual(info.names(), {"440": "Team Fortress 2"})
        self.assertEqual(sorted(info.metadata(types=())), ["1493710", "440"])
        self.assertEqual(info.metadata(types=("tool",))["1493710"]["type"],
                         "tool")


def depot(oslist=None, **config):
    """One depot's table. Real ones also carry manifests and sizes."""
    table = {"manifests": {"public": {"gid": text("7190001")}}}
    if oslist is not None:
        config["oslist"] = oslist if not isinstance(oslist, str) else text(oslist)
    if config:
        table["config"] = config
    return table


class DepotPlatformTests(ShardCase):
    """depots/<id>/config/oslist is the one place Steam says which platform a
    depot's files are for. No appmanifest carries it."""

    def one(self, depots, **extra):
        tree = game("Terraria")
        tree["depots"] = depots
        tree.update(extra)
        info = self.load(Shard().app(105600, tree).to_bytes())
        return info.apps["105600"]

    def test_each_depot_tied_to_a_platform_is_recorded(self):
        app = self.one({"105601": depot("windows"),
                        "105602": depot("linux"),
                        "105603": depot("macos")})
        self.assertEqual(app["depots"], {"105601": ("windows",),
                                         "105602": ("linux",),
                                         "105603": ("macos",)})

    def test_a_depot_for_several_platforms_names_each(self):
        app = self.one({"1": depot("windows,linux"),
                        "2": depot(" Windows , MacOS ,"),
                        "3": depot("LINUX")})
        self.assertEqual(app["depots"], {"1": ("windows", "linux"),
                                         "2": ("windows", "macos"),
                                         "3": ("linux",)})

    def test_a_depot_with_no_platform_is_for_all_and_not_recorded(self):
        app = self.one({"1": depot("linux"),
                        "2": depot(),
                        "3": depot(language=text("german")),
                        "4": depot(""),
                        "5": depot(" , ")})
        self.assertEqual(app["depots"], {"1": ("linux",)})

    def test_an_app_with_no_such_depot_has_no_depots_at_all(self):
        self.assertNotIn("depots", self.one({"1": depot(), "2": depot("")}))
        info = self.load(Shard().app(70, game("Half-Life")).to_bytes())
        self.assertNotIn("depots", info.apps["70"])

    def test_only_a_depots_own_config_counts(self):
        app = self.one(
            {
                "1": depot("linux"),
                # Not depots: the other tables the section holds.
                "branches": {"public": {"config": {"oslist": text("macos")}}},
                "workshopdepot": depot("macos"),
                "overridescddb": {"9": {"config": {"oslist": text("macos")}}},
                "baselanguages": text("english"),
                # An oslist that is not the depot's config/oslist.
                "2": {"oslist": text("macos")},
                "3": {"config": {"extra": {"oslist": text("macos")}}},
                "4": {"settings": {"oslist": text("macos")}},
                # Not text.
                "5": depot(int32(7)),
            },
            # The app's own oslist: what the store lists, not a depot.
            config={"oslist": text("windows,macos")},
            extended={"depots": text("see above")},
        )
        self.assertEqual(app["depots"], {"1": ("linux",)})

    def test_a_table_merely_called_config_is_not_a_depot(self):
        tree = game("Odd")
        tree["config"] = {"oslist": text("linux")}
        tree["x"] = {"y": {"config": {"oslist": text("linux")}}}
        # A number where a depot's id would be, and no "depots" above it.
        tree["dlc"] = {"7": {"config": {"oslist": text("linux")}}}
        info = self.load(Shard().app(5, tree).to_bytes())
        self.assertNotIn("depots", info.apps["5"])

    def test_the_single_file_layout_carries_them_too(self):
        tree = game("Terraria")
        tree["depots"] = {"105602": depot("linux")}
        self.cache.rmdir()
        path = self.root / "appcache" / "appinfo.vdf"
        path.write_bytes(AppInfoFile().app(105600, tree).to_bytes())

        info = load_appinfo(self.root)

        self.assertEqual(info.apps["105600"]["depots"], {"105602": ("linux",)})

    def test_metadata_hands_the_depots_on(self):
        tree = game("Terraria")
        tree["depots"] = {"105602": depot("linux")}
        info = self.load(Shard().app(105600, tree).to_bytes())
        self.assertEqual(info.metadata()["105600"]["depots"],
                         {"105602": ("linux",)})

    def test_a_nameless_app_is_still_no_app(self):
        shard = Shard()
        shard.app(5, {"common": {"type": text("game")},
                      "depots": {"6": depot("linux")}})
        info = self.load(shard.to_bytes())
        self.assertEqual(info.apps, {})


if __name__ == "__main__":
    unittest.main()
