import os
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import winsteam.ui.art
from winsteam.ui.art import NAMES, _safe_appid, art_path, steam_roots


class ArtTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        # The lookup remembers appid/kind pairs it found nothing for, so each
        # test starts from an empty one.
        winsteam.ui.art._MISS.clear()
        self.addCleanup(winsteam.ui.art._MISS.clear)
        self.home = self.tmp / "home"
        self.home.mkdir()
        home = patch("pathlib.Path.home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)

    def environment(self, WINSTEAM_PREFIX=None, WINSTEAM_STEAM_ROOT=None):
        """The env object with only the locations under our control."""
        from winsteam.env import env

        env._resolve()
        steam_dir = (
            Path(WINSTEAM_PREFIX) / "drive_c" / "Program Files (x86)" / "Steam"
            if WINSTEAM_PREFIX else self.tmp / "no-prefix-steam"
        )
        root = Path(WINSTEAM_STEAM_ROOT) if WINSTEAM_STEAM_ROOT else None
        return patch.multiple(env, steam_dir=steam_dir, steam_root=root)

    def make_root(self, name):
        root = self.tmp / name
        (root / "appcache" / "librarycache").mkdir(parents=True)
        return root

    def make_prefix(self, name="prefix"):
        prefix = self.tmp / name
        steam = prefix / "drive_c" / "Program Files (x86)" / "Steam"
        (steam / "appcache" / "librarycache").mkdir(parents=True)
        return prefix, steam

    def put(self, root, appid, relative, data=b"\xff\xd8\xff"):
        target = root / "appcache" / "librarycache" / str(appid) / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return target


class SafeAppIdTests(ArtTestCase):
    def test_plain_appids_pass_through(self):
        self.assertEqual(_safe_appid("440"), "440")
        self.assertEqual(_safe_appid(440), "440")
        self.assertEqual(_safe_appid(" 620 "), "620")

    def test_anything_that_could_leave_the_cache_directory_is_dropped(self):
        for hostile in ("../../etc/passwd", "..", "/etc", "440/../..",
                        "440\x00", "~", "440;rm -rf", ".", "*"):
            with self.subTest(appid=hostile):
                self.assertEqual(_safe_appid(hostile), "")

    def test_non_numeric_appids_are_dropped(self):
        for value in ("", "   ", "abc", "44 0", "4.4", "-440", "+440", None):
            with self.subTest(appid=value):
                self.assertEqual(_safe_appid(value), "")


class SteamRootTests(ArtTestCase):
    def test_nothing_is_reported_when_no_cache_exists(self):
        with self.environment():
            self.assertEqual(steam_roots(), [])

    def test_a_root_without_a_librarycache_is_not_offered(self):
        root = self.tmp / "bare"
        (root / "appcache").mkdir(parents=True)
        with self.environment(WINSTEAM_STEAM_ROOT=str(root)):
            self.assertEqual(steam_roots(), [])

    def test_the_prefix_client_is_searched_before_the_linux_one(self):
        # The client inside the prefix holds art for the whole signed-in
        # library; the Linux one only for what it happened to show.
        prefix, prefix_steam = self.make_prefix()
        linux = self.make_root("linux")
        with self.environment(WINSTEAM_PREFIX=str(prefix),
                              WINSTEAM_STEAM_ROOT=str(linux)):
            self.assertEqual([p.resolve() for p in steam_roots()],
                             [prefix_steam.resolve(), linux.resolve()])

    def test_home_installations_are_found_without_any_variables(self):
        flatpak = self.home / ".var/app/com.valvesoftware.Steam/.local/share/Steam"
        native = self.home / ".local/share/Steam"
        legacy = self.home / ".steam/steam"
        for root in (flatpak, native, legacy):
            (root / "appcache" / "librarycache").mkdir(parents=True)
        with self.environment():
            self.assertEqual([p.resolve() for p in steam_roots()],
                             [flatpak.resolve(), native.resolve(),
                              legacy.resolve()])

    def test_the_same_installation_is_only_searched_once(self):
        native = self.home / ".local/share/Steam"
        (native / "appcache" / "librarycache").mkdir(parents=True)
        link = self.home / ".steam" / "steam"
        link.parent.mkdir(parents=True)
        link.symlink_to(native)
        with self.environment(WINSTEAM_STEAM_ROOT=str(native)):
            self.assertEqual(len(steam_roots()), 1)


class ArtPathTests(ArtTestCase):
    def test_header_art_in_the_flat_layout(self):
        root = self.make_root("steam")
        wanted = self.put(root, 440, "header.jpg")
        with self.environment(WINSTEAM_STEAM_ROOT=str(root)):
            self.assertEqual(art_path(440), wanted)
            self.assertEqual(art_path("440", "header"), wanted)

    def test_header_art_in_the_hashed_layout(self):
        root = self.make_root("steam")
        wanted = self.put(root, 620, "9f3a1c/library_header.jpg")
        with self.environment(WINSTEAM_STEAM_ROOT=str(root)):
            self.assertEqual(art_path(620), wanted)

    def test_the_flat_name_wins_over_a_nested_one(self):
        root = self.make_root("steam")
        flat = self.put(root, 620, "header.jpg")
        self.put(root, 620, "9f3a1c/library_header.jpg")
        with self.environment(WINSTEAM_STEAM_ROOT=str(root)):
            self.assertEqual(art_path(620), flat)

    def test_the_first_known_name_wins(self):
        root = self.make_root("steam")
        self.put(root, 620, "library_capsule.jpg")
        preferred = self.put(root, 620, "library_header.jpg")
        with self.environment(WINSTEAM_STEAM_ROOT=str(root)):
            self.assertEqual(art_path(620), preferred)

    def test_every_kind_finds_its_own_artwork(self):
        root = self.make_root("steam")
        expected = {
            "header": self.put(root, 70, "header.jpg"),
            "portrait": self.put(root, 70, "library_600x900.jpg"),
            "hero": self.put(root, 70, "library_hero.jpg"),
            "logo": self.put(root, 70, "logo.png"),
        }
        with self.environment(WINSTEAM_STEAM_ROOT=str(root)):
            for kind, path in expected.items():
                with self.subTest(kind=kind):
                    self.assertEqual(art_path(70, kind), path)

    def test_every_declared_name_is_actually_looked_for(self):
        root = self.make_root("steam")
        with self.environment(WINSTEAM_STEAM_ROOT=str(root)):
            for appid, (kind, names) in enumerate(NAMES.items(), start=1000):
                for offset, name in enumerate(names):
                    winsteam.ui.art._MISS.clear()
                    with self.subTest(kind=kind, name=name):
                        target = self.put(root, appid + offset, name)
                        self.assertEqual(art_path(appid + offset, kind), target)

    def test_a_richer_cache_is_preferred_over_a_poorer_one(self):
        prefix, prefix_steam = self.make_prefix()
        linux = self.make_root("linux")
        in_prefix = self.put(prefix_steam, 440, "header.jpg")
        self.put(linux, 440, "header.jpg")
        with self.environment(WINSTEAM_PREFIX=str(prefix),
                              WINSTEAM_STEAM_ROOT=str(linux)):
            self.assertEqual(art_path(440), in_prefix)

    def test_a_second_cache_is_consulted_when_the_first_has_nothing(self):
        prefix, prefix_steam = self.make_prefix()
        (prefix_steam / "appcache" / "librarycache" / "440").mkdir()
        linux = self.make_root("linux")
        fallback = self.put(linux, 440, "header.jpg")
        with self.environment(WINSTEAM_PREFIX=str(prefix),
                              WINSTEAM_STEAM_ROOT=str(linux)):
            self.assertEqual(art_path(440), fallback)

    def test_placeholder_files_of_zero_length_are_not_artwork(self):
        root = self.make_root("steam")
        self.put(root, 440, "header.jpg", data=b"")
        with self.environment(WINSTEAM_STEAM_ROOT=str(root)):
            self.assertIsNone(art_path(440))

    def test_an_empty_zero_length_file_does_not_hide_a_real_one(self):
        root = self.make_root("steam")
        self.put(root, 440, "header.jpg", data=b"")
        real = self.put(root, 440, "0a1b2c/library_header.jpg")
        with self.environment(WINSTEAM_STEAM_ROOT=str(root)):
            self.assertEqual(art_path(440), real)

    def test_a_directory_named_like_the_artwork_is_not_returned(self):
        root = self.make_root("steam")
        (root / "appcache" / "librarycache" / "440" / "header.jpg").mkdir(
            parents=True)
        with self.environment(WINSTEAM_STEAM_ROOT=str(root)):
            self.assertIsNone(art_path(440))

    def test_a_game_with_no_cached_art_is_not_an_error(self):
        root = self.make_root("steam")
        (root / "appcache" / "librarycache" / "440").mkdir()
        with self.environment(WINSTEAM_STEAM_ROOT=str(root)):
            self.assertIsNone(art_path(440))
            self.assertIsNone(art_path(999999))

    def test_unknown_kinds_are_refused(self):
        root = self.make_root("steam")
        self.put(root, 440, "header.jpg")
        with self.environment(WINSTEAM_STEAM_ROOT=str(root)):
            for kind in ("banner", "", "HEADER", "icon"):
                with self.subTest(kind=kind):
                    self.assertIsNone(art_path(440, kind))

    def test_an_unsafe_appid_never_reaches_the_filesystem(self):
        root = self.make_root("steam")
        self.put(root, 440, "header.jpg")
        with self.environment(WINSTEAM_STEAM_ROOT=str(root)):
            for appid in ("../440", "440/..", "", "abc", "./440"):
                with self.subTest(appid=appid):
                    self.assertIsNone(art_path(appid))

    def test_nothing_is_fetched_over_the_network(self):
        root = self.make_root("steam")
        with self.environment(WINSTEAM_STEAM_ROOT=str(root)):
            with patch.object(urllib.request, "urlopen") as opened:
                self.assertIsNone(art_path(440))
                self.assertIsNone(art_path(620, "portrait"))
            opened.assert_not_called()

    def test_asking_twice_for_a_game_with_no_art_still_answers(self):
        root = self.make_root("steam")
        (root / "appcache" / "librarycache" / "440").mkdir()
        with self.environment(WINSTEAM_STEAM_ROOT=str(root)):
            self.assertIsNone(art_path(440))
            self.assertIsNone(art_path(440))
            self.assertIsNone(art_path(440, "hero"))

    def test_lookup_works_with_no_steam_installation_at_all(self):
        with self.environment():
            self.assertIsNone(art_path(440))
            self.assertIsNone(art_path(440, "logo"))


class ArtNameTableTests(ArtTestCase):
    def test_the_kinds_the_launcher_asks_for_are_all_covered(self):
        self.assertEqual(set(NAMES), {"header", "portrait", "hero", "logo"})

    def test_the_names_are_the_ones_the_client_writes(self):
        self.assertEqual(NAMES["header"][0], "header.jpg")
        self.assertIn("library_header.jpg", NAMES["header"])
        self.assertEqual(NAMES["portrait"][0], "library_600x900.jpg")
        self.assertEqual(NAMES["hero"][0], "library_hero.jpg")
        self.assertEqual(NAMES["logo"], ("logo.png",))

    def test_no_name_carries_a_path_separator(self):
        for kind, names in NAMES.items():
            for name in names:
                with self.subTest(name=name):
                    self.assertNotIn("/", name)
                    self.assertTrue(name.endswith((".jpg", ".png")))


class MissCacheTests(ArtTestCase):
    def test_artwork_that_arrives_after_a_miss_is_picked_up(self):
        root = self.make_root("Steam")
        (root / "appcache" / "librarycache" / "440").mkdir(parents=True)
        with self.environment(WINSTEAM_STEAM_ROOT=str(root)):
            self.assertIsNone(art_path(440))

            wanted = self.put(root, 440, "header.jpg")

            self.assertEqual(art_path(440), wanted)

    def test_artwork_arriving_in_a_hashed_folder_is_picked_up(self):
        root = self.make_root("Steam")
        folder = root / "appcache" / "librarycache" / "440" / "abc123"
        folder.mkdir(parents=True)
        with self.environment(WINSTEAM_STEAM_ROOT=str(root)):
            self.assertIsNone(art_path(440))

            wanted = self.put(root, 440, "abc123/library_header.jpg")

            self.assertEqual(art_path(440), wanted)

    def test_nothing_is_blacklisted_when_there_was_nowhere_to_look(self):
        root = self.make_root("Steam")
        wanted = self.put(root, 440, "header.jpg")

        with self.environment():
            self.assertIsNone(art_path(440))

        with self.environment(WINSTEAM_STEAM_ROOT=str(root)):
            self.assertEqual(art_path(440), wanted)

    def test_a_recorded_miss_still_saves_the_second_search(self):
        root = self.make_root("Steam")
        (root / "appcache" / "librarycache" / "440").mkdir(parents=True)
        with self.environment(WINSTEAM_STEAM_ROOT=str(root)):
            self.assertIsNone(art_path(440))
            self.assertIn(("440", "header"), winsteam.ui.art._MISS)

    def test_the_recorded_misses_can_be_forgotten(self):
        root = self.make_root("Steam")
        (root / "appcache" / "librarycache" / "440").mkdir(parents=True)
        with self.environment(WINSTEAM_STEAM_ROOT=str(root)):
            art_path(440)

        winsteam.ui.art.clear_cache()

        self.assertEqual(winsteam.ui.art._MISS, {})

    def test_the_record_of_misses_does_not_grow_without_end(self):
        root = self.make_root("Steam")
        with self.environment(WINSTEAM_STEAM_ROOT=str(root)):
            for appid in range(winsteam.ui.art._MISS_LIMIT + 5):
                art_path(appid)

        self.assertLessEqual(len(winsteam.ui.art._MISS),
                             winsteam.ui.art._MISS_LIMIT)


class DeterministicLookupTests(ArtTestCase):
    def test_the_same_appid_always_gives_the_same_file(self):
        root = self.make_root("Steam")
        for folder in ("zzz", "aaa", "mmm"):
            self.put(root, 440, f"{folder}/library_header.jpg")

        with self.environment(WINSTEAM_STEAM_ROOT=str(root)):
            first = art_path(440)
            winsteam.ui.art.clear_cache()
            second = art_path(440)

        self.assertEqual(first, second)
        self.assertEqual(first.parent.name, "aaa")

    def test_digits_from_another_script_are_not_a_path(self):
        # str.isdigit() is true for these, but a path is built from ASCII.
        for appid in ("\u0660\u0664\u0660", "\u06f4\u06f4\u06f0", "\u2074"):
            with self.subTest(appid=appid):
                self.assertEqual(_safe_appid(appid), "")


if __name__ == "__main__":
    unittest.main()
