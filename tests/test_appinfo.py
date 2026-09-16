import os
import struct
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import winsteam_appinfo
from winsteam_appinfo import AppInfo, load_appinfo


# The container magics and the binary-VDF type tags are spelled out here from
# the on-disk format rather than imported, so a typo in the module's own
# constants shows up as a failure instead of agreeing with itself.
MAGIC_V27 = 0x07564427
MAGIC_V28 = 0x07564428
MAGIC_V29 = 0x07564429

T_NONE = 0x00
T_STRING = 0x01
T_INT32 = 0x02
T_FLOAT32 = 0x03
T_POINTER = 0x04
T_WIDESTRING = 0x05
T_COLOR = 0x06
T_UINT64 = 0x07
T_END = 0x08
T_INT64 = 0x0A
T_END_ALT = 0x0B


class Value:
    """A leaf in an app's binary VDF tree: one type tag plus its raw bytes."""

    def __init__(self, tag, payload):
        self.tag = tag
        self.payload = payload


def text(s, encoding="utf-8"):
    return Value(T_STRING, s.encode(encoding) + b"\x00")


def int32(n):
    return Value(T_INT32, struct.pack("<i", n))


def uint64(n):
    return Value(T_UINT64, struct.pack("<Q", n))


def int64(n):
    return Value(T_INT64, struct.pack("<q", n))


class AppInfoFile:
    """Assembles an appcache/appinfo.vdf the way the Steam client writes one.

    Keys are deduplicated into the trailing string table for v29 and written
    inline for the older versions, which is the difference the reader exists to
    cope with.
    """

    def __init__(self, magic=MAGIC_V29, universe=1):
        self.magic = magic
        self.universe = universe
        self.strings = []
        self.sections = []

    # -- key encoding -------------------------------------------------------
    def index_of(self, key):
        if key not in self.strings:
            self.strings.append(key)
        return self.strings.index(key)

    def key(self, name):
        if self.magic == MAGIC_V29:
            return struct.pack("<I", self.index_of(name))
        return name.encode("utf-8") + b"\x00"

    def node(self, tag, name, payload=b""):
        """One raw node, for fixtures that need bytes the encoder won't make."""
        return bytes([tag]) + self.key(name) + payload

    def key_index(self, tag, index, payload=b""):
        """A v29 node whose key points at an arbitrary string-table slot."""
        return bytes([tag]) + struct.pack("<I", index) + payload

    # -- tree encoding ------------------------------------------------------
    def encode(self, table):
        out = b""
        for name, value in table.items():
            if isinstance(value, dict):
                out += bytes([T_NONE]) + self.key(name) + self.encode(value)
            else:
                out += bytes([value.tag]) + self.key(name) + value.payload
        return out + bytes([T_END])

    # -- app sections -------------------------------------------------------
    def app(self, appid, tree):
        """An app whose payload is the usual appinfo/... wrapper table."""
        self.raw_app(appid, self.encode({"appinfo": tree}))
        return self

    def raw_app(self, appid, payload, size=None):
        self.sections.append((appid, payload, size))
        return self

    def _app_header(self):
        # info_state, last_updated, pics token, text sha1, change number, and
        # from v28 the sha1 of the binary payload.
        head = (struct.pack("<II", 2, 1700000000)
                + struct.pack("<Q", 0x0123456789ABCDEF)
                + b"\x11" * 20
                + struct.pack("<I", 7))
        if self.magic >= MAGIC_V28:
            head += b"\x22" * 20
        return head

    def to_bytes(self, terminate=True, trailing=b"", string_table=True):
        body = b""
        for appid, payload, size in self.sections:
            head = self._app_header()
            declared = len(head) + len(payload) if size is None else size
            body += struct.pack("<II", appid, declared) + head + payload
        if terminate:
            body += struct.pack("<I", 0)
        if self.magic != MAGIC_V29:
            return struct.pack("<II", self.magic, self.universe) + body + trailing
        header = struct.pack("<II", self.magic, self.universe)
        header += struct.pack("<q", len(header) + 8 + len(body))
        table = b""
        if string_table:
            table = (struct.pack("<I", len(self.strings))
                     + b"".join(s.encode("utf-8") + b"\x00" for s in self.strings))
        return header + body + table + trailing


def game(name, kind="game", **fields):
    tree = {"name": text(name), "type": text(kind)}
    tree.update(fields)
    return {"common": tree}


class AppInfoFormatTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)

    def load(self, data):
        path = self.tmp / "appinfo.vdf"
        path.write_bytes(data)
        return AppInfo(path).load()

    def test_constants_match_the_on_disk_format(self):
        self.assertEqual(winsteam_appinfo.MAGIC_V27, MAGIC_V27)
        self.assertEqual(winsteam_appinfo.MAGIC_V28, MAGIC_V28)
        self.assertEqual(winsteam_appinfo.MAGIC_V29, MAGIC_V29)
        self.assertEqual(winsteam_appinfo.BIN_NONE, T_NONE)
        self.assertEqual(winsteam_appinfo.BIN_STRING, T_STRING)
        self.assertEqual(winsteam_appinfo.BIN_INT32, T_INT32)
        self.assertEqual(winsteam_appinfo.BIN_FLOAT32, T_FLOAT32)
        self.assertEqual(winsteam_appinfo.BIN_POINTER, T_POINTER)
        self.assertEqual(winsteam_appinfo.BIN_WIDESTRING, T_WIDESTRING)
        self.assertEqual(winsteam_appinfo.BIN_COLOR, T_COLOR)
        self.assertEqual(winsteam_appinfo.BIN_UINT64, T_UINT64)
        self.assertEqual(winsteam_appinfo.BIN_END, T_END)
        self.assertEqual(winsteam_appinfo.BIN_INT64, T_INT64)

    def test_v29_file_yields_every_app(self):
        f = AppInfoFile()
        f.app(440, game("Team Fortress 2", original_release_date=int32(1224466800)))
        f.app(620, game("Portal 2", steam_release_date=int32(1303838400)))
        f.app(322330, game("Don't Starve Together"))
        info = self.load(f.to_bytes())

        self.assertEqual(info.magic, MAGIC_V29)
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
        f = AppInfoFile()
        f.app(70, game("Half-Life"))
        path = self.tmp / "appinfo.vdf"
        path.write_bytes(f.to_bytes())
        info = AppInfo(path)
        self.assertIs(info.load(), info)

    def test_v29_keys_come_from_the_trailing_string_table(self):
        f = AppInfoFile()
        f.app(70, game("Half-Life"))
        data = f.to_bytes()
        info = self.load(data)

        # The literal key text lives only in the table at the end of the file,
        # which is why scanning the app sections for "name\0" finds nothing.
        table_off = struct.unpack_from("<q", data, 8)[0]
        self.assertNotIn(b"name\x00", data[:table_off])
        self.assertIn("name", info.strings)
        self.assertEqual(info.apps["70"]["name"], "Half-Life")

    def test_v27_uses_inline_key_text_and_no_string_table(self):
        f = AppInfoFile(magic=MAGIC_V27)
        f.app(70, game("Half-Life"))
        info = self.load(f.to_bytes())

        self.assertEqual(info.magic, MAGIC_V27)
        self.assertEqual(info.strings, [])
        self.assertEqual(info.apps["70"]["name"], "Half-Life")

    def test_v28_accounts_for_the_extra_binary_sha1(self):
        # v28 inserted 20 bytes between the change number and the payload; a
        # reader that misses them starts parsing inside the hash.
        f = AppInfoFile(magic=MAGIC_V28)
        f.app(220, game("Half-Life 2"))
        info = self.load(f.to_bytes())

        self.assertEqual(info.apps["220"]["name"], "Half-Life 2")

    def test_appid_zero_ends_the_app_list(self):
        f = AppInfoFile(magic=MAGIC_V27)
        f.app(10, game("Counter-Strike"))
        data = f.to_bytes()

        after = AppInfoFile(magic=MAGIC_V27)
        after.app(80, game("Condition Zero"))
        beyond = after.to_bytes()[8:]

        info = self.load(data + beyond)
        self.assertEqual(sorted(info.apps), ["10"])

    def test_trailing_garbage_after_the_terminator_is_ignored(self):
        f = AppInfoFile(magic=MAGIC_V27)
        f.app(10, game("Counter-Strike"))
        info = self.load(f.to_bytes(trailing=b"\xff\x00\xde\xad" * 32))

        self.assertEqual(info.apps["10"]["name"], "Counter-Strike")

    def test_unicode_names_survive_the_round_trip(self):
        names = {
            1: "Ori and the Blind Forest",
            2: "ダークソウル III",
            3: "Cuphead – The Delicious Last Course",
            4: "\U0001f9c0 Cheese Simulator",
        }
        f = AppInfoFile()
        for appid, name in names.items():
            f.app(appid, game(name))
        info = self.load(f.to_bytes())

        self.assertEqual(info.names(), {str(k): v for k, v in names.items()})

    def test_non_utf8_name_is_replaced_rather_than_raising(self):
        f = AppInfoFile()
        f.app(400, game("placeholder"))
        # Overwrite the payload with a latin-1 encoded name, as an older cache
        # entry can carry.
        f.sections = []
        payload = (f.node(T_NONE, "appinfo")
                   + f.node(T_NONE, "common")
                   + f.node(T_STRING, "name", "Pok\xe9mon".encode("latin-1") + b"\x00")
                   + f.node(T_STRING, "type", b"game\x00")
                   + bytes([T_END, T_END]))
        f.raw_app(400, payload)
        info = self.load(f.to_bytes())

        name = info.apps["400"]["name"]
        self.assertTrue(name.startswith("Pok"))
        self.assertIn("�", name)

    def test_alternate_end_marker_closes_a_table(self):
        f = AppInfoFile()
        payload = (f.node(T_NONE, "appinfo")
                   + f.node(T_NONE, "common")
                   + f.node(T_STRING, "name", b"Alt Terminated\x00")
                   + f.node(T_STRING, "type", b"game\x00")
                   + bytes([T_END_ALT, T_END_ALT]))
        f.raw_app(500, payload)
        f.app(501, game("Neighbour"))
        info = self.load(f.to_bytes())

        self.assertEqual(info.apps["500"]["name"], "Alt Terminated")
        self.assertEqual(info.apps["501"]["name"], "Neighbour")

    def test_key_index_outside_the_string_table_is_skipped(self):
        f = AppInfoFile()
        f.app(600, game("Good Neighbour"))
        payload = (f.node(T_NONE, "appinfo")
                   + f.node(T_NONE, "common")
                   + f.key_index(T_STRING, 4096, b"orphan\x00")
                   + f.node(T_STRING, "name", b"Still Named\x00")
                   + f.node(T_STRING, "type", b"game\x00")
                   + bytes([T_END, T_END]))
        f.raw_app(601, payload)
        info = self.load(f.to_bytes())

        self.assertEqual(info.apps["601"]["name"], "Still Named")
        self.assertEqual(info.apps["600"]["name"], "Good Neighbour")

    def test_unknown_type_tag_costs_only_its_own_app(self):
        f = AppInfoFile()
        f.app(1, game("Before"))
        payload = (f.node(T_NONE, "appinfo")
                   + f.node(T_NONE, "common")
                   + bytes([0x7F]) + f.key("name") + b"\x00\x00\x00\x00")
        f.raw_app(2, payload)
        f.app(3, game("After"))
        info = self.load(f.to_bytes())

        self.assertEqual(sorted(info.apps), ["1", "3"])

    def test_nested_tables_do_not_leak_into_the_next_app(self):
        f = AppInfoFile()
        f.app(900, {
            "common": {"name": text("Deeply Nested"), "type": text("game")},
            "extended": {"developer": text("Someone"),
                         "listofdlc": {"0": int32(11), "1": int32(12)}},
            "depots": {"branches": {"public": {"buildid": int32(4242)}}},
        })
        f.app(901, game("Untouched"))
        info = self.load(f.to_bytes())

        self.assertEqual(info.apps["900"]["name"], "Deeply Nested")
        self.assertEqual(info.apps["901"]["name"], "Untouched")

    def test_missing_table_terminator_at_the_end_of_a_section_is_tolerated(self):
        f = AppInfoFile()
        payload = (f.node(T_NONE, "appinfo")
                   + f.node(T_NONE, "common")
                   + f.node(T_STRING, "name", b"No Terminator\x00")
                   + f.node(T_STRING, "type", b"game\x00"))
        f.raw_app(700, payload)
        f.app(701, game("Next"))
        info = self.load(f.to_bytes())

        self.assertEqual(info.apps["700"]["name"], "No Terminator")
        self.assertEqual(info.apps["701"]["name"], "Next")


class AppInfoFieldTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)

    def load(self, data):
        path = self.tmp / "appinfo.vdf"
        path.write_bytes(data)
        return AppInfo(path).load()

    def one(self, tree, appid=10):
        f = AppInfoFile()
        f.app(appid, tree)
        return self.load(f.to_bytes()).apps.get(str(appid))

    def test_original_release_date_wins_over_the_steam_one(self):
        # A re-release carries both; the original date is the one that sorts a
        # library the way a player expects.
        app = self.one(game("Reissue",
                            original_release_date=int32(946684800),
                            steam_release_date=int32(1546300800)))
        self.assertEqual(app["release_date"], 946684800)

    def test_steam_release_date_is_used_when_there_is_no_original(self):
        app = self.one(game("Steam Only", steam_release_date=int32(1546300800)))
        self.assertEqual(app["release_date"], 1546300800)

    def test_zero_original_release_date_falls_back(self):
        app = self.one(game("Unset Original",
                            original_release_date=int32(0),
                            steam_release_date=int32(1546300800)))
        self.assertEqual(app["release_date"], 1546300800)

    def test_release_date_defaults_to_zero_when_absent(self):
        app = self.one(game("Dateless"))
        self.assertEqual(app["release_date"], 0)

    def test_release_date_stored_as_a_64_bit_value(self):
        app = self.one(game("Wide", original_release_date=uint64(1700000000)))
        self.assertEqual(app["release_date"], 1700000000)
        app = self.one(game("Wider", original_release_date=int64(1700000001)))
        self.assertEqual(app["release_date"], 1700000001)

    def test_release_date_written_as_text_is_coerced_to_an_integer(self):
        app = self.one(game("Texty", original_release_date=text("1224466800")))
        self.assertEqual(app["release_date"], 1224466800)
        self.assertIsInstance(app["release_date"], int)

    def test_unparseable_release_date_becomes_zero(self):
        app = self.one(game("Nonsense", original_release_date=text("soon")))
        self.assertEqual(app["release_date"], 0)

    def test_type_is_lowercased(self):
        self.assertEqual(self.one(game("Cased", kind="Game"))["type"], "game")
        self.assertEqual(self.one(game("Shout", kind="DLC"))["type"], "dlc")

    def test_missing_type_is_the_empty_string(self):
        app = self.one({"common": {"name": text("Typeless")}})
        self.assertEqual(app["type"], "")

    def test_app_without_a_name_is_not_listed(self):
        self.assertIsNone(self.one({"common": {"type": text("game")}}))
        self.assertIsNone(self.one(game("")))


class AppInfoSelectionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.library = {
            "10": ("Counter-Strike", "game"),
            "620": ("Portal 2", "game"),
            "323180": ("Portal 2 Soundtrack", "music"),
            "247120": ("Portal 2 DLC", "dlc"),
            "228980": ("Steamworks Common Redistributables", "tool"),
            "1900": ("Some Demo", "demo"),
        }
        f = AppInfoFile()
        for appid, (name, kind) in self.library.items():
            f.app(int(appid), game(name, kind=kind,
                                   original_release_date=int32(int(appid))))
        path = self.tmp / "appinfo.vdf"
        path.write_bytes(f.to_bytes())
        self.info = AppInfo(path).load()

    def test_names_lists_only_games_by_default(self):
        self.assertEqual(self.info.names(), {"10": "Counter-Strike",
                                             "620": "Portal 2"})

    def test_names_honours_an_explicit_type_filter(self):
        self.assertEqual(self.info.names(types=("music",)),
                         {"323180": "Portal 2 Soundtrack"})
        self.assertEqual(self.info.names(types=("dlc", "demo")),
                         {"247120": "Portal 2 DLC", "1900": "Some Demo"})

    def test_empty_type_filter_means_everything(self):
        self.assertEqual(
            self.info.names(types=()),
            {appid: name for appid, (name, _) in self.library.items()},
        )

    def test_metadata_carries_the_fields_needed_to_sort_a_library(self):
        self.assertEqual(
            self.info.metadata(),
            {"10": {"name": "Counter-Strike", "type": "game",
                    "release_date": 10},
             "620": {"name": "Portal 2", "type": "game",
                     "release_date": 620}},
        )

    def test_metadata_hands_back_copies(self):
        first = self.info.metadata()
        first["620"]["name"] = "Vandalised"
        self.assertEqual(self.info.metadata()["620"]["name"], "Portal 2")
        self.assertEqual(self.info.apps["620"]["name"], "Portal 2")

    def test_every_entry_is_keyed_by_a_decimal_appid_string(self):
        for appid, values in self.info.apps.items():
            self.assertIsInstance(appid, str)
            self.assertTrue(appid.isdigit(), appid)
            self.assertIsInstance(values["name"], str)
            self.assertIsInstance(values["type"], str)
            self.assertIsInstance(values["release_date"], int)
            self.assertEqual(values["type"], values["type"].lower())

    def test_a_large_library_round_trips_intact(self):
        kinds = ("game", "dlc", "music", "tool", "demo", "video")
        expected = {}
        f = AppInfoFile()
        for n in range(1, 251):
            appid = n * 17
            kind = kinds[n % len(kinds)]
            name = f"Title {n:03d} – Édition"
            f.app(appid, game(name, kind=kind,
                              original_release_date=int32(1000000 + n)))
            expected[str(appid)] = {"name": name, "type": kind,
                                    "release_date": 1000000 + n}
        path = self.tmp / "big.vdf"
        path.write_bytes(f.to_bytes())
        info = AppInfo(path).load()

        self.assertEqual(info.metadata(types=()), expected)
        self.assertEqual(
            info.names(),
            {a: v["name"] for a, v in expected.items() if v["type"] == "game"},
        )


class AppInfoMalformedInputTests(unittest.TestCase):
    """appinfo.vdf is read straight off disk, so a damaged or hostile file has
    to end in a refusal rather than a hang, a crash or invented data."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.root = self.tmp / "steam"
        (self.root / "appcache").mkdir(parents=True)

    def read(self, data):
        (self.root / "appcache" / "appinfo.vdf").write_bytes(data)
        return load_appinfo(self.root)

    def valid(self):
        f = AppInfoFile()
        f.app(440, game("Team Fortress 2"))
        f.app(620, game("Portal 2"))
        return f.to_bytes()

    def test_a_healthy_file_is_parsed(self):
        info = self.read(self.valid())
        self.assertIsNotNone(info)
        self.assertEqual(sorted(info.names()), ["440", "620"])

    def test_missing_file_is_not_an_error(self):
        self.assertIsNone(load_appinfo(self.tmp / "no-such-steam"))

    def test_directory_in_place_of_the_file_is_not_an_error(self):
        (self.root / "appcache" / "appinfo.vdf").mkdir()
        self.assertIsNone(load_appinfo(self.root))

    def test_empty_file(self):
        self.assertIsNone(self.read(b""))

    def test_file_shorter_than_the_header(self):
        for size in range(1, 16):
            with self.subTest(size=size):
                self.assertIsNone(self.read(self.valid()[:size]))

    def test_unsupported_magic_is_refused(self):
        self.assertIsNone(self.read(struct.pack("<II", 0xDEADBEEF, 1) + b"\x00" * 64))
        self.assertIsNone(self.read(struct.pack("<II", MAGIC_V29 + 1, 1) + b"\x00" * 64))

    def test_unsupported_magic_names_itself_when_read_directly(self):
        path = self.tmp / "bad.vdf"
        path.write_bytes(struct.pack("<II", 0xDEADBEEF, 1) + b"\x00" * 64)
        with self.assertRaises(ValueError) as caught:
            AppInfo(path).load()
        self.assertIn("0xdeadbeef", str(caught.exception))

    def test_truncated_anywhere_never_invents_a_library(self):
        data = self.valid()
        for cut in range(1, len(data), 7):
            with self.subTest(cut=cut):
                info = self.read(data[:cut])
                if info is not None:
                    for values in info.apps.values():
                        self.assertIn(values["name"], ("Team Fortress 2",
                                                       "Portal 2"))

    def test_string_table_offset_past_the_end_of_the_file(self):
        header = struct.pack("<II", MAGIC_V29, 1) + struct.pack("<q", 1 << 40)
        self.assertIsNone(self.read(header + b"\x00" * 32))

    def test_absurd_string_table_count_terminates(self):
        # A count field is 32 bits wide; the file it indexes is not, so the
        # reader must stop when the bytes run out instead of trusting it.
        header = struct.pack("<II", MAGIC_V29, 1) + struct.pack("<q", 16)
        payload = struct.pack("<I", 0xFFFFFFFF) + b"\x00" * (256 * 1024)
        self.assertIsNone(self.read(header + payload))

    def test_app_section_claiming_more_bytes_than_exist(self):
        f = AppInfoFile()
        f.app(440, game("Team Fortress 2"))
        f.raw_app(620, f.encode({"appinfo": game("Portal 2")}), size=0xFFFFFFFF)
        info = self.read(f.to_bytes())

        self.assertIsNotNone(info)
        self.assertEqual(sorted(info.apps), ["440"])

    def test_zero_length_app_section_does_not_stall(self):
        f = AppInfoFile()
        f.raw_app(440, b"", size=0)
        f.app(620, game("Portal 2"))
        self.assertIsNotNone(self.read(f.to_bytes()))

    def test_app_list_without_a_terminator(self):
        f = AppInfoFile()
        f.app(440, game("Team Fortress 2"))
        info = self.read(f.to_bytes(terminate=False))

        self.assertIsNotNone(info)
        self.assertEqual(info.names(), {"440": "Team Fortress 2"})

    def test_v29_file_whose_string_table_is_missing(self):
        f = AppInfoFile()
        f.app(440, game("Team Fortress 2"))
        self.assertIsNone(self.read(f.to_bytes(string_table=False)))

    def test_random_looking_bytes_never_raise_through_the_loader(self):
        chunks = [
            b"\x00" * 512,
            b"\xff" * 512,
            bytes(range(256)) * 2,
            struct.pack("<II", MAGIC_V29, 1) + bytes(range(256)),
            struct.pack("<II", MAGIC_V27, 1) + b"\x01" * 256,
            struct.pack("<II", MAGIC_V28, 1) + bytes(range(256))[::-1],
        ]
        for n, chunk in enumerate(chunks):
            with self.subTest(chunk=n):
                info = self.read(chunk)
                if info is not None:
                    self.assertIsInstance(info.apps, dict)


class HeaderBoundsTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "appinfo.vdf"

    def load(self, payload):
        self.path.write_bytes(payload)
        return AppInfo(self.path)

    def test_a_negative_string_table_offset_is_refused(self):
        payload = struct.pack("<II", MAGIC_V29, 1)
        payload += struct.pack("<q", -8) + b"\x00" * 32
        with self.assertRaises(ValueError):
            self.load(payload).load()

    def test_a_string_table_offset_past_the_end_is_refused(self):
        payload = struct.pack("<II", MAGIC_V29, 1)
        payload += struct.pack("<q", 1 << 40) + b"\x00" * 32
        with self.assertRaises(ValueError):
            self.load(payload).load()

    def test_an_impossible_string_count_is_refused(self):
        payload = struct.pack("<II", MAGIC_V29, 1)
        payload += struct.pack("<q", 16)
        payload += struct.pack("<I", 0xFFFFFFFF) + b"\x00" * 32
        with self.assertRaises(ValueError):
            self.load(payload).load()

    def test_a_load_of_garbage_never_hangs(self):
        payload = struct.pack("<II", MAGIC_V29, 1) + b"\xff" * 64
        with self.assertRaises(Exception):
            self.load(payload).load()


def wide(s):
    """A UTF-16 value, terminated the way the format terminates one."""
    return Value(T_WIDESTRING, s.encode("utf-16-le") + b"\x00\x00")


class RecordBoundaryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)

    def load(self, data):
        path = self.tmp / "appinfo.vdf"
        path.write_bytes(data)
        return AppInfo(path).load()

    def test_a_wide_value_does_not_swallow_the_rest_of_the_app(self):
        for greeting in ("H", "Hi", "Hello"):
            with self.subTest(greeting=greeting):
                f = AppInfoFile()
                f.app(620, {"common": {"greeting": wide(greeting),
                                       "name": text("Portal 2"),
                                       "type": text("game")}})

                self.assertEqual(self.load(f.to_bytes()).names(),
                                 {"620": "Portal 2"})

    def test_an_empty_wide_value_is_stepped_over(self):
        f = AppInfoFile()
        f.app(620, {"common": {"greeting": wide(""),
                               "name": text("Portal 2"),
                               "type": text("game")}})

        self.assertEqual(self.load(f.to_bytes()).names(), {"620": "Portal 2"})

    def test_a_value_with_no_terminator_stops_at_its_own_record(self):
        f = AppInfoFile()
        unterminated = (bytes([T_NONE]) + f.key("appinfo")
                        + bytes([T_NONE]) + f.key("common")
                        + bytes([T_STRING]) + f.key("name") + b"Half-Life")
        f.raw_app(70, unterminated)
        f.app(620, game("Portal 2"))

        apps = self.load(f.to_bytes()).apps

        self.assertNotIn("70", apps)
        self.assertIn("620", apps)

    def test_the_shallowest_table_naming_a_field_is_the_one_that_counts(self):
        f = AppInfoFile()
        f.app(620, {"common": {"name": text("Portal 2"),
                               "type": text("game"),
                               "extended": {"common": {"name": text("Wrong"),
                                                       "type": text("dlc")}}}})

        apps = self.load(f.to_bytes()).apps

        self.assertEqual(apps["620"]["name"], "Portal 2")
        self.assertEqual(apps["620"]["type"], "game")

    def test_a_tree_nested_past_all_reason_costs_only_that_app(self):
        f = AppInfoFile()
        tree = {"common": {"name": text("Deep"), "type": text("game")}}
        for _ in range(AppInfo.MAX_DEPTH + 5):
            tree = {"nested": tree}
        f.app(70, tree)
        f.app(620, game("Portal 2"))

        apps = self.load(f.to_bytes()).apps

        self.assertNotIn("70", apps)
        self.assertIn("620", apps)


class OddFieldTypeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)

    def load(self, data):
        path = self.tmp / "appinfo.vdf"
        path.write_bytes(data)
        return AppInfo(path).load()

    def test_a_type_that_is_not_text_does_not_cost_the_whole_app(self):
        f = AppInfoFile()
        f.app(620, {"common": {"name": text("Portal 2"), "type": int32(3)}})

        apps = self.load(f.to_bytes()).apps

        self.assertEqual(apps["620"]["name"], "Portal 2")
        self.assertEqual(apps["620"]["type"], "")

    def test_a_name_that_is_not_text_is_not_offered_as_one(self):
        f = AppInfoFile()
        f.app(620, {"common": {"name": int32(5), "type": text("game")}})
        f.app(440, game("Team Fortress 2"))

        loaded = self.load(f.to_bytes())

        self.assertNotIn("620", loaded.apps)
        for value in loaded.names(types=()).values():
            self.assertIsInstance(value, str)


class ErrorContractTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "appinfo.vdf"

    def test_a_file_too_short_to_have_a_header_is_a_value_error(self):
        # A caller catching (OSError, ValueError) has to be enough.
        for payload in (b"", b"\x29", struct.pack("<I", MAGIC_V29),
                        struct.pack("<II", MAGIC_V29, 1) + b"\x00"):
            with self.subTest(length=len(payload)):
                self.path.write_bytes(payload)
                with self.assertRaises(ValueError):
                    AppInfo(self.path).load()

    def test_the_convenience_loader_still_answers_none(self):
        root = self.path.parent / "root"
        (root / "appcache").mkdir(parents=True)
        (root / "appcache" / "appinfo.vdf").write_bytes(b"\x29\x44")

        self.assertIsNone(load_appinfo(root))


if __name__ == "__main__":
    unittest.main()
