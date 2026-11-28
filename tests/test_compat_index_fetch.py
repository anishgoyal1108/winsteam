"""Fetching a newer compatibility index, and what is allowed to come of it.

WinSteam ships a list of measured builds (patches/compat-index.json) and
reads a newer one from an address, by default the same file on the default
branch of its own repository. Run for real in a sandbox on 2026-11-26, the
fetch as it was did five things these tests now keep out:

  * a tag from the fetched copy was offered whatever it looked like: one with
    a line break became two lines of `list --plain`, and `../../outside`
    would have been a directory name;
  * the fetched copy overruled the shipped one for good, with nothing saying
    which patches it had been measured against. This release's own index
    calls three builds incompatible that the previous one called supported,
    and both are right, each for its own patches;
  * the address was only read from the environment, never from the config
    file;
  * a transfer cut short left its half beside the cache;
  * the two windows that asked did so on their own thread, for up to fifteen
    seconds when nothing answered.

No test here reaches the network: addresses are file:// paths or a server on
127.0.0.1 that lives in the test.
"""

import http.server
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import winsteam_compat as compat  # noqa: E402

SHIPPED = ROOT / "patches" / "compat-index.json"
PATCHSET = json.loads(SHIPPED.read_text())["patchset"]
OURS = "1111111111111111"
THEIRS = "2222222222222222"


def document(builds, patchset=OURS, schema=compat.SCHEMA, **more):
    out = {"schema": schema, "builds": builds, **more}
    if patchset is not None:
        out["patchset"] = patchset
    return json.dumps(out, indent=2, sort_keys=True) + "\n"


def build(status="supported", epoch=1, reason=""):
    return {"status": status, "epoch": epoch, "reason": reason,
            "fingerprint": "0" * 64, "cef_gpu": False}


class _Feed(http.server.BaseHTTPRequestHandler):
    """Serves the server's `body` at any path. The first path segment picks
    a fault: missing, busy, page, cut, silent."""

    def log_message(self, *_args):
        pass

    def do_GET(self):
        self.server.asked.append(self.path)
        kind = self.path.strip("/").split("/")[0]
        body = self.server.body
        if kind == "missing":
            self.send_error(404)
            return
        if kind == "busy":
            self.send_error(503)
            return
        if kind == "silent":
            time.sleep(self.server.silence)
        if kind == "page":
            body = b"<html><body>Sign in to the network</body></html>\n"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body[:len(body) // 2] if kind == "cut" else body)
        except OSError:
            pass


class FeedCase(unittest.TestCase):
    """A cache, a shipped index, and a server that counts what it is asked."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.cache = self.tmp / "cache" / "compat-index.json"
        self.shipped = self.tmp / "patches" / "compat-index.json"
        self.shipped.parent.mkdir()
        self.shipped.write_text(document({
            "shipped-good": build(epoch=10),
            "shipped-bad": build("incompatible", 5, "its D7VK is older"),
        }))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Feed)
        server.daemon_threads = True
        server.block_on_close = False
        server.asked = []
        server.silence = 6
        server.body = document({"fetched-new": build(epoch=20)}).encode()
        # Polled often: shutdown() waits for the next poll, and half a second
        # of that per test would be half a minute for this file.
        thread = threading.Thread(target=server.serve_forever,
                                  kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.server = server
        self.url = f"http://127.0.0.1:{server.server_address[1]}"

    def serve(self, builds, **how):
        self.server.body = document(builds, **how).encode()

    def refresh(self, path="/index.json", **how):
        return compat.refresh_index(self.url + path, self.cache, self.shipped,
                                    **how)

    def beside_the_cache(self):
        """What the cache directory holds besides the copy and its stamp."""
        if not self.cache.parent.is_dir():
            return []
        return sorted(path.name for path in self.cache.parent.iterdir()
                      if path.name not in ("compat-index.json",
                                           "compat-index.json.asked"))

    def offered(self):
        return compat.whitelisted(
            compat.merge_indexes([self.cache, self.shipped]))


class TagShapeTests(unittest.TestCase):
    def read(self, builds):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "index.json"
            path.write_text(document(builds))
            return compat.read_index(path)

    def test_every_tag_the_shipped_index_names_has_the_shape(self):
        tags = set(compat.read_index(SHIPPED))
        raw = set(json.loads(SHIPPED.read_text())["builds"])
        self.assertEqual(tags, raw)
        self.assertIn((ROOT / "patches" / "data" / "wine-cross-gpu-cef"
                       / "built-against").read_text().strip(), tags)

    def test_a_tag_that_is_not_a_release_name_is_not_read(self):
        odd = ["../../outside", "two\nlines", "with space", "-rf", "a/b",
               "", "tab\there", "semi;colon", "$(id)", "x" * 129, "ünïcode",
               "ends-with-a-line-break\n", ".hidden", "a\\b"]
        read = self.read({**{tag: build() for tag in odd},
                          "wineland-11.0-20261124": build(),
                          "cachyos-wineland-11.0-20260713.2rc-slr": build(),
                          "GE-Proton9+1_test": build()})

        self.assertEqual(sorted(read), ["GE-Proton9+1_test",
                                        "cachyos-wineland-11.0-20260713.2rc-slr",
                                        "wineland-11.0-20261124"])

    def test_the_longest_tag_read_is_128_characters(self):
        read = self.read({"x" * 128: build(), "y" * 129: build()})

        self.assertEqual(list(read), ["x" * 128])

    def test_a_line_break_in_a_tag_cannot_become_two_tags(self):
        self.assertEqual(self.read({"real-tag\nsmuggled-tag": build()}), {})

    def test_an_entry_that_is_not_a_table_is_dropped_and_the_rest_read(self):
        read = self.read({"a-tag": "supported", "b-tag": build()})

        self.assertEqual(list(read), ["b-tag"])


class PatchsetTests(unittest.TestCase):
    """Which patches an index was measured against, as one short name."""

    def patches(self, tmp, patch_text="hunk one\n", commit="a" * 40,
                fingerprints=("f" * 64,)):
        root = Path(tmp) / "patches"
        (root / "data" / "d7vk-steam-overlay").mkdir(parents=True,
                                                     exist_ok=True)
        (root / "data" / "wineland-local-proton.patch").write_text(patch_text)
        (root / "data" / "d7vk-steam-overlay" / "provenance").write_text(
            f"# how it was built\nD7VK_BASE_COMMIT={commit}\n")
        (root / "compat-fingerprint").write_text(
            "".join(f"{value}  # a build\n" for value in fingerprints))
        return root

    def test_the_shipped_index_names_the_patches_that_ship_with_it(self):
        # Fails when a patch changes and the index is left as it was: its
        # verdicts were measured against the old patch. Measure the builds
        # again (winsteam_compat.py index-add), which writes the new name.
        self.assertEqual(PATCHSET, compat.patchset(ROOT / "patches"))
        self.assertEqual(compat.index_patchset(SHIPPED), PATCHSET)

    def test_it_is_the_same_twice_and_sixteen_hex_digits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.patches(tmp)
            self.assertEqual(compat.patchset(root), compat.patchset(root))
            self.assertRegex(compat.patchset(root), r"\A[0-9a-f]{16}\Z")

    def test_each_thing_a_verdict_depends_on_changes_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = compat.patchset(self.patches(tmp))
            changed = {
                "the proton patch": compat.patchset(
                    self.patches(tmp, patch_text="hunk one\nhunk two\n")),
                "the D7VK commit": compat.patchset(
                    self.patches(tmp, commit="b" * 40)),
                "a fingerprint": compat.patchset(
                    self.patches(tmp, fingerprints=("e" * 64,))),
                "one more fingerprint": compat.patchset(
                    self.patches(tmp, fingerprints=("f" * 64, "e" * 64))),
            }
        for what, value in changed.items():
            with self.subTest(what=what):
                self.assertNotEqual(value, base)
        self.assertEqual(len(set(changed.values())), len(changed))

    def test_a_comment_in_the_provenance_or_the_order_of_fingerprints_does_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            one = compat.patchset(
                self.patches(tmp, fingerprints=("e" * 64, "f" * 64)))
            other = compat.patchset(
                self.patches(tmp, fingerprints=("f" * 64, "e" * 64)))
        self.assertEqual(one, other)

    def test_patches_that_cannot_be_read_are_an_error_not_a_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(compat.CompatError):
                compat.patchset(Path(tmp) / "nothing-here")

    def test_index_add_writes_the_name_of_the_patches_it_measured_with(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "winsteam_compat.py"),
             "index-patchset"], capture_output=True, text=True)
        self.assertEqual(result.stdout.strip(), PATCHSET)
        result = subprocess.run(
            [sys.executable, str(ROOT / "winsteam_compat.py"),
             "index-patchset", str(SHIPPED)], capture_output=True, text=True)
        self.assertEqual(result.stdout.strip(), PATCHSET)


class MergeTests(FeedCase):
    def fetched(self, builds, **how):
        self.cache.parent.mkdir(parents=True, exist_ok=True)
        self.cache.write_text(document(builds, **how))

    def test_a_fetched_copy_for_the_same_patches_wins_per_tag(self):
        self.fetched({"shipped-good": build("incompatible", 10, "re-tagged"),
                      "shipped-bad": build(epoch=5),
                      "fetched-new": build(epoch=20)})

        self.assertEqual(self.offered(), ["fetched-new", "shipped-bad"])

    def test_a_tag_the_fetched_copy_does_not_name_keeps_the_shipped_verdict(self):
        self.fetched({"fetched-new": build(epoch=20)})

        merged = compat.merge_indexes([self.cache, self.shipped])

        self.assertEqual(compat.status_of(merged, "shipped-good"), "supported")
        self.assertEqual(compat.status_of(merged, "shipped-bad"),
                         "incompatible")
        self.assertEqual(merged["shipped-bad"]["reason"], "its D7VK is older")

    def test_a_fetched_copy_for_other_patches_is_not_read_at_all(self):
        # What a copy fetched before an upgrade is, and what the published
        # index becomes for an install the patches have moved on from.
        self.fetched({"shipped-good": build("incompatible", 10, "re-tagged"),
                      "fetched-new": build(epoch=20)}, patchset=THEIRS)

        self.assertEqual(self.offered(), ["shipped-good"])

    def test_a_fetched_copy_that_names_no_patches_is_not_read(self):
        self.fetched({"fetched-new": build(epoch=20)}, patchset=None)

        self.assertEqual(self.offered(), ["shipped-good"])

    def test_the_shipped_copy_is_read_whatever_it_names(self):
        self.shipped.write_text(document({"only": build()}, patchset=None))

        self.assertEqual(compat.whitelisted(
            compat.merge_indexes([self.shipped])), ["only"])
        self.assertEqual(compat.merge_indexes([]), {})


class FetchTests(FeedCase):
    def test_a_newer_index_is_fetched_and_decides(self):
        outcome, said = self.refresh()

        self.assertEqual(outcome, compat.UPDATED)
        self.assertIn("fetched", said)
        self.assertEqual(self.cache.read_bytes(), self.server.body)
        self.assertEqual(self.offered(), ["fetched-new", "shipped-good"])
        self.assertEqual(self.beside_the_cache(), [])

    def test_it_is_asked_once_a_day_and_not_once_per_call(self):
        self.assertEqual(self.refresh()[0], compat.UPDATED)
        for _ in range(3):
            self.assertEqual(self.refresh()[0], compat.FRESH)

        self.assertEqual(self.server.asked, ["/index.json"])

    def test_a_day_later_it_is_asked_again(self):
        self.refresh()
        stamp = self.cache.with_name("compat-index.json.asked")
        yesterday = time.time() - compat.INDEX_MAX_AGE - 60
        os.utime(stamp, (yesterday, yesterday))

        self.assertEqual(self.refresh()[0], compat.UNCHANGED)
        self.assertEqual(len(self.server.asked), 2)

    def test_a_day_is_twenty_four_hours(self):
        self.assertEqual(compat.INDEX_MAX_AGE, 86400)
        self.refresh()
        stamp = self.cache.with_name("compat-index.json.asked")
        almost = time.time() - compat.INDEX_MAX_AGE + 120
        os.utime(stamp, (almost, almost))

        self.assertEqual(self.refresh()[0], compat.FRESH)

    def test_a_stamp_from_the_future_does_not_silence_it(self):
        self.refresh()
        stamp = self.cache.with_name("compat-index.json.asked")
        later = time.time() + 7 * 86400
        os.utime(stamp, (later, later))

        self.assertEqual(self.refresh()[0], compat.UNCHANGED)

    def test_being_told_to_asks_whatever_the_day_says(self):
        self.refresh()
        self.serve({"fetched-newer": build(epoch=30)})

        self.assertEqual(self.refresh(force=True)[0], compat.UPDATED)
        self.assertEqual(self.offered(), ["fetched-newer", "shipped-good"])

    def test_another_address_is_asked_at_once(self):
        self.refresh("/index.json")

        self.assertEqual(self.refresh("/mirror/index.json")[0],
                         compat.UNCHANGED)
        self.assertEqual(self.server.asked,
                         ["/index.json", "/mirror/index.json"])

    def test_an_attempt_that_failed_counts_for_the_day(self):
        # A machine that is offline tries once a day, not once per window.
        self.assertEqual(self.refresh("/missing/index.json")[0],
                         compat.UNREACHABLE)
        self.assertEqual(self.refresh("/missing/index.json")[0], compat.FRESH)
        self.assertEqual(len(self.server.asked), 1)

    def test_off_asks_nothing_and_writes_nothing(self):
        for address in ("off", "", None, "none", "0"):
            with self.subTest(address=address):
                outcome, _said = compat.refresh_index(
                    address, self.cache, self.shipped, force=True)
                self.assertEqual(outcome, compat.OFF)
        self.assertEqual(self.server.asked, [])
        self.assertFalse(self.cache.parent.exists())

    def failing(self, path, wanted, **served):
        """A good copy in the cache, then a fetch that must not replace it."""
        self.assertEqual(self.refresh()[0], compat.UPDATED)
        good = self.cache.read_bytes()
        if served:
            self.serve(**served)

        outcome, said = self.refresh(path, force=True)

        self.assertIn(outcome, wanted if isinstance(wanted, tuple)
                      else (wanted,), said)
        self.assertEqual(self.cache.read_bytes(), good)
        self.assertEqual(self.offered(), ["fetched-new", "shipped-good"])
        self.assertEqual(self.beside_the_cache(), [])
        return said

    def test_nothing_listening_changes_nothing(self):
        self.assertEqual(self.refresh()[0], compat.UPDATED)
        good = self.cache.read_bytes()
        self.server.shutdown()
        self.server.server_close()

        outcome, said = self.refresh(force=True)

        self.assertEqual(outcome, compat.UNREACHABLE)
        self.assertIn("curl", said)
        self.assertEqual(self.cache.read_bytes(), good)
        self.assertEqual(self.beside_the_cache(), [])

    def test_a_missing_file_changes_nothing(self):
        said = self.failing("/missing/index.json", compat.UNREACHABLE)
        self.assertIn("404", said)

    def test_a_server_error_changes_nothing(self):
        said = self.failing("/busy/index.json", compat.UNREACHABLE)
        self.assertIn("503", said)

    def test_a_transfer_cut_half_way_changes_nothing_and_leaves_nothing(self):
        self.failing("/cut/index.json", compat.UNREACHABLE)

    def test_a_sign_in_page_sent_with_200_changes_nothing(self):
        self.failing("/page/index.json", compat.MALFORMED)

    def test_an_index_of_another_schema_changes_nothing(self):
        self.failing("/index.json", compat.MALFORMED,
                     builds={"other": build()}, schema=compat.SCHEMA + 1)

    def test_an_index_with_no_builds_changes_nothing(self):
        self.failing("/index.json", compat.MALFORMED, builds={})

    def test_an_index_whose_only_tags_are_not_release_names_changes_nothing(self):
        self.failing("/index.json", compat.MALFORMED,
                     builds={"../../outside": build(), "two\nlines": build()})

    def test_an_index_measured_against_other_patches_is_refused(self):
        said = self.failing("/index.json", compat.FOREIGN,
                            builds={"for-a-newer-winsteam": build(epoch=99)},
                            patchset=THEIRS)
        self.assertIn("other patches", said)
        self.assertIn(OURS, said)

    def test_an_index_that_names_no_patches_is_refused(self):
        self.failing("/index.json", compat.FOREIGN,
                     builds={"unnamed": build(epoch=99)}, patchset=None)

    def test_an_index_whose_patch_name_is_not_text_is_refused(self):
        self.failing("/index.json", compat.FOREIGN,
                     builds={"unnamed": build(epoch=99)}, patchset=[OURS])

    def test_more_than_a_megabyte_is_not_an_index(self):
        # curl stops at the size the server announces; were it not
        # announced, what arrived would be measured here.
        self.failing("/index.json", (compat.UNREACHABLE, compat.MALFORMED),
                     builds={"padded": build()},
                     padding="x" * (compat.INDEX_MAX_BYTES + 1))

    def test_the_same_failures_with_nothing_cached_create_no_copy(self):
        for path in ("/missing/i", "/busy/i", "/cut/i", "/page/i"):
            with self.subTest(path=path):
                outcome, _said = self.refresh(path, force=True)
                self.assertNotIn(outcome, compat.INDEX_OK)
                self.assertFalse(self.cache.exists())
                self.assertEqual(self.beside_the_cache(), [])
                self.assertEqual(self.offered(), ["shipped-good"])

    def test_a_server_that_says_nothing_is_given_up_on(self):
        started = time.monotonic()

        outcome, said = self.refresh("/silent/index.json", timeout=1)

        self.assertEqual(outcome, compat.UNREACHABLE)
        self.assertLess(time.monotonic() - started, 4)
        self.assertFalse(self.cache.exists())
        self.assertEqual(self.beside_the_cache(), [])
        self.assertIn("could not be fetched", said)

    def test_a_copy_fetched_for_other_patches_is_removed_when_asking(self):
        self.cache.parent.mkdir(parents=True)
        self.cache.write_text(document({"stale": build()}, patchset=THEIRS))

        outcome, _said = self.refresh("/missing/index.json")

        self.assertEqual(outcome, compat.UNREACHABLE)
        self.assertFalse(self.cache.exists())

    def test_what_the_old_fetch_left_behind_is_removed(self):
        self.cache.parent.mkdir(parents=True)
        leftover = self.cache.with_name("compat-index.json.new")
        leftover.write_text('{"schema": 1, "builds": {"half')

        self.refresh()

        self.assertFalse(leftover.exists())

    def test_a_cache_directory_that_cannot_be_made_is_an_outcome(self):
        self.cache.parent.write_text("a file where the directory would be")

        outcome, said = self.refresh()

        self.assertEqual(outcome, compat.UNREACHABLE)
        self.assertIn("could not be fetched", said)

    def test_curl_missing_is_an_outcome_not_a_crash(self):
        with patch.dict(os.environ, {"PATH": str(self.tmp / "empty")}):
            outcome, said = self.refresh()

        self.assertEqual(outcome, compat.UNREACHABLE)
        self.assertFalse(self.cache.exists())


class CommandLineTests(FeedCase):
    """winsteam_compat.py index-refresh, as winsteam-update.sh runs it."""

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "winsteam_compat.py"), *args],
            capture_output=True, text=True, timeout=60)

    def refresh_cli(self, address, *flags):
        return self.run_cli("index-refresh", *flags, address, str(self.cache),
                            str(self.shipped))

    def test_a_fetch_exits_0_and_says_so(self):
        result = self.refresh_cli(self.url + "/index.json")

        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "a newer index was fetched\n")
        self.assertTrue(self.cache.is_file())

    def test_not_asking_again_within_the_day_exits_0(self):
        self.refresh_cli(self.url + "/index.json")

        result = self.refresh_cli(self.url + "/index.json")

        self.assertEqual(result.returncode, 0)
        self.assertIn("less than a day ago", result.stdout)
        self.assertEqual(len(self.server.asked), 1)

    def test_force_can_stand_before_or_after_the_address(self):
        self.refresh_cli(self.url + "/index.json")

        self.refresh_cli(self.url + "/index.json", "--force")
        result = self.run_cli("index-refresh", self.url + "/index.json",
                              str(self.cache), str(self.shipped), "--force")

        self.assertEqual(result.returncode, 0)
        self.assertEqual(len(self.server.asked), 3)

    def test_a_refusal_or_a_failure_exits_1_with_the_reason(self):
        for path, reason in (("/missing/i", "404"),
                             ("/page/i", "not a compatibility index")):
            with self.subTest(path=path):
                result = self.refresh_cli(self.url + path, "--force")
                self.assertEqual(result.returncode, 1)
                self.assertIn(reason, result.stdout)

    def test_off_exits_3(self):
        result = self.refresh_cli("off", "--force")

        self.assertEqual(result.returncode, 3)
        self.assertIn("turned off", result.stdout)
        self.assertEqual(self.server.asked, [])

    def test_too_few_arguments_is_an_error_that_says_so(self):
        result = self.run_cli("index-refresh", self.url)

        self.assertEqual(result.returncode, 2)
        self.assertIn("needs more arguments", result.stderr)

    def test_info_prints_what_the_function_returns(self):
        result = self.run_cli("index-info", self.url + "/index.json",
                              str(self.cache), str(self.shipped))

        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.rstrip("\n").split("\n"),
                         compat.index_info(self.url + "/index.json",
                                           self.cache, self.shipped))


class InfoTests(FeedCase):
    def info(self, url=None):
        return "\n".join(compat.index_info(
            self.url + "/index.json" if url is None else url,
            self.cache, self.shipped))

    def test_before_anything_was_asked(self):
        text = self.info()

        self.assertIn(self.url + "/index.json", text)
        self.assertIn("last asked:   never", text)
        self.assertIn(f"shipped copy: 2 builds, measured against patches {OURS}",
                      text)
        self.assertIn("fetched copy: none", text)
        self.assertEqual(self.server.asked, [])

    def test_after_a_fetch_it_says_where_the_fetched_copy_differs(self):
        self.serve({"shipped-good": build("incompatible", 10, "re-tagged"),
                    "fetched-new": build(epoch=20)})
        self.refresh()

        text = self.info()

        self.assertRegex(text, r"last asked:   \d{4}-\d\d-\d\d \d\d:\d\d")
        self.assertIn("fetched copy: in use, 2 builds", text)
        self.assertIn("decides differently for fetched-new, shipped-good", text)

    def test_a_fetched_copy_that_agrees_says_so(self):
        self.serve({"shipped-good": build(epoch=10)})
        self.refresh()

        self.assertIn("it says what the shipped one says", self.info())

    def test_a_copy_for_other_patches_is_named_as_not_used(self):
        self.cache.parent.mkdir(parents=True)
        self.cache.write_text(document({"stale": build()}, patchset=THEIRS))

        self.assertIn(f"not used, it was measured against other patches "
                      f"({THEIRS})", self.info())

    def test_off_says_off_and_that_the_copy_is_not_read(self):
        self.refresh()

        text = self.info("off")

        self.assertIn("address:      off", text)
        self.assertNotIn("last asked", text)
        self.assertIn("not read while fetching is off", text)


class ShellCase(unittest.TestCase):
    """winsteam-update.sh against the real tree, with its own home, cache
    and a directory standing in for GitHub."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.cache = self.home / "cache"
        self.feed = self.home / "feed"
        for path in (self.cache, self.feed, self.home / "state"):
            path.mkdir()
        self.repo = "someone/winsteam-fork"
        # Where the default address points when GitHub is this directory.
        self.published = (self.feed / self.repo / "raw" / "HEAD" / "patches"
                          / "compat-index.json")

    def environment(self, **extra):
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("WINSTEAM_")}
        environment.update({
            "HOME": str(self.home),
            "WINSTEAM_HOME": str(ROOT),
            "WINSTEAM_CONFIG": str(self.home / "config"),
            "WINSTEAM_STATE": str(self.home / "state"),
            "WINSTEAM_CACHE": str(self.cache),
            "WINSTEAM_STEAM_ROOT": str(self.home / "steam"),
            "WINSTEAM_GITHUB_API": f"file://{self.feed}",
            "WINSTEAM_GITHUB": f"file://{self.feed}",
            "WINSTEAM_SELF_REPO": self.repo,
        })
        environment.update(extra)
        return environment

    def updater(self, *args, **extra):
        return subprocess.run(
            ["sh", str(ROOT / "winsteam-update.sh"), *args],
            capture_output=True, text=True, timeout=60,
            env=self.environment(**extra))

    def publish(self, builds, **how):
        self.published.parent.mkdir(parents=True, exist_ok=True)
        self.published.write_text(document(builds, **{"patchset": PATCHSET,
                                                      **how}))

    def listed(self, **extra):
        return self.updater("list", "--plain", **extra).stdout.split()

    def cached(self):
        return sorted(path.name for path in self.cache.iterdir())


class DefaultAddressTests(ShellCase):
    def dumped(self, **extra):
        out = self.updater("env", **extra).stdout
        return {name: (rest[0] if rest else "")
                for name, *rest in (line.split(None, 1)
                                    for line in out.splitlines() if line.strip())}

    def test_it_is_the_index_on_the_default_branch_of_winsteams_repository(self):
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("WINSTEAM_")}
        environment["HOME"] = str(self.home)
        out = subprocess.run(
            ["sh", "-c", f'. "{ROOT}/winsteam-env.sh"; '
             'printf "%s\\n%s\\n%s" "$WINSTEAM_COMPAT_INDEX_URL" '
             '"$WINSTEAM_GITHUB" "$WINSTEAM_SELF_REPO"'],
            capture_output=True, text=True, env=environment).stdout
        address, github, repo = out.split("\n")

        self.assertEqual(
            address, f"{github}/{repo}/raw/HEAD/patches/compat-index.json")
        self.assertTrue(address.startswith("https://"))
        # The path it names is the file this tree ships.
        self.assertTrue((ROOT / "patches" / "compat-index.json").is_file())

    def test_a_process_started_by_a_script_is_handed_the_same_address(self):
        # The python half works the default out for itself; a child that is
        # handed one must be handed the same one.
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("WINSTEAM_")}
        environment["HOME"] = str(self.home)
        out = subprocess.run(
            ["sh", "-c", f'. "{ROOT}/winsteam-env.sh"; '
             'printf "%s\n" "$WINSTEAM_COMPAT_INDEX_URL"; '
             'sh -c \'printf "%s" "$WINSTEAM_COMPAT_INDEX_URL"\''],
            capture_output=True, text=True, env=environment).stdout
        here, child = out.split("\n")

        self.assertTrue(here)
        self.assertEqual(child, here)

    def test_it_follows_the_repository_and_the_host(self):
        self.assertEqual(
            self.dumped()["WINSTEAM_COMPAT_INDEX_URL"],
            f"file://{self.published}")

    def test_the_config_file_names_another_one(self):
        (self.home / "config").write_text(
            "WINSTEAM_COMPAT_INDEX_URL=https://mirror.example/index.json\n")

        self.assertEqual(self.dumped()["WINSTEAM_COMPAT_INDEX_URL"],
                         "https://mirror.example/index.json")

    def test_the_environment_beats_the_config_file(self):
        (self.home / "config").write_text(
            "WINSTEAM_COMPAT_INDEX_URL=https://mirror.example/index.json\n")

        self.assertEqual(
            self.dumped(WINSTEAM_COMPAT_INDEX_URL="off")
            ["WINSTEAM_COMPAT_INDEX_URL"], "off")

    def python_address(self, **extra):
        return subprocess.run(
            [sys.executable, "-B", "-c",
             "import sys; sys.path.insert(0, sys.argv[1]);"
             "from winsteam.env import env; print(env.compat_index_url)",
             str(ROOT)], capture_output=True, text=True,
            env=self.environment(**extra)).stdout.strip()

    def test_the_python_half_resolves_the_same_address(self):
        cases = [{}, {"WINSTEAM_COMPAT_INDEX_URL": "off"},
                 {"WINSTEAM_COMPAT_INDEX_URL": "https://mirror.example/i.json"}]
        for extra in cases:
            with self.subTest(extra=extra):
                self.assertEqual(
                    self.python_address(**extra),
                    self.dumped(**extra)["WINSTEAM_COMPAT_INDEX_URL"])

        (self.home / "config").write_text(
            "WINSTEAM_COMPAT_INDEX_URL=https://mirror.example/index.json\n"
            "WINSTEAM_SELF_REPO=from/config\n")
        self.assertEqual(self.python_address(),
                         "https://mirror.example/index.json")
        without_repo = self.environment()
        del without_repo["WINSTEAM_SELF_REPO"]
        (self.home / "config").write_text("WINSTEAM_SELF_REPO=from/config\n")
        python = subprocess.run(
            [sys.executable, "-B", "-c",
             "import sys; sys.path.insert(0, sys.argv[1]);"
             "from winsteam.env import env; print(env.compat_index_url)",
             str(ROOT)], capture_output=True, text=True,
            env=without_repo).stdout.strip()
        shell = subprocess.run(
            ["sh", str(ROOT / "winsteam-update.sh"), "env"],
            capture_output=True, text=True, env=without_repo).stdout
        self.assertIn("from/config/raw/HEAD/patches/compat-index.json", python)
        self.assertRegex(
            shell, rf"WINSTEAM_COMPAT_INDEX_URL +{re.escape(python)}\n")

    def test_the_suite_itself_runs_with_the_fetch_off(self):
        self.assertEqual(os.environ.get("WINSTEAM_COMPAT_INDEX_URL"), "off")


class UpdaterFetchTests(ShellCase):
    def test_check_learns_of_a_build_published_after_the_release(self):
        self.publish({"made-up-newer-tag": build(epoch=1999999999)})

        result = self.updater("check")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("newer release available: made-up-newer-tag",
                      result.stdout)
        self.assertEqual(self.listed()[0], "made-up-newer-tag")
        self.assertEqual(self.cached(), ["compat-index.json",
                                         "compat-index.json.asked"])

    def test_check_prints_nothing_about_the_fetch(self):
        self.publish({"made-up-newer-tag": build(epoch=1999999999)})

        result = self.updater("check")

        self.assertEqual(result.stderr, "")
        self.assertEqual(len(result.stdout.splitlines()), 4)

    def test_listing_asks_nothing(self):
        # What the windows read while they are drawn.
        self.publish({"made-up-newer-tag": build(epoch=1999999999)})

        for args in (("list",), ("list", "--plain")):
            self.updater(*args)

        self.assertEqual(self.cached(), [])
        self.assertNotIn("made-up-newer-tag", self.listed())

    def test_update_with_no_tag_takes_the_newest_one_published(self):
        self.publish({"made-up-newer-tag": build(epoch=1999999999)})

        result = self.updater("update")

        # As far as the download, which this feed does not have.
        self.assertIn("proton-made-up-newer-tag-", result.stderr)
        self.assertIn("no asset", result.stderr)

    def test_within_the_day_a_newer_publication_waits(self):
        self.publish({"made-up-first": build(epoch=1999999998)})
        self.updater("check")
        self.publish({"made-up-second": build(epoch=1999999999)})

        self.updater("check")

        self.assertEqual(self.listed()[0], "made-up-first")
        self.assertEqual(self.updater("index", "--refresh").returncode, 0)
        self.assertEqual(self.listed()[0], "made-up-second")

    def test_nothing_published_changes_nothing_and_fails_nothing(self):
        before = self.listed()

        result = self.updater("check")

        self.assertIn("newest whitelisted", result.stdout)
        self.assertEqual(result.stderr, "")
        self.assertEqual(self.listed(), before)
        self.assertEqual(self.cached(), ["compat-index.json.asked"])

    def test_an_index_for_other_patches_is_not_offered(self):
        self.publish({"for-a-newer-winsteam": build(epoch=1999999999)},
                     patchset=THEIRS)
        before = self.listed()

        self.updater("check")

        self.assertEqual(self.listed(), before)
        refused = self.updater("index", "--refresh")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("other patches", refused.stdout)

    def test_a_published_index_cannot_put_an_odd_tag_on_the_list(self):
        self.publish({"../../outside": build(epoch=1999999999),
                      "two\nlines": build(epoch=1999999999),
                      "made-up-newer-tag": build(epoch=1999999998)})

        self.updater("check")

        self.assertEqual(self.listed()[0], "made-up-newer-tag")
        self.assertNotIn("lines", self.listed())
        self.assertFalse(any("/" in tag for tag in self.listed()))

    def test_the_address_from_the_config_file_is_asked(self):
        elsewhere = self.home / "elsewhere.json"
        elsewhere.write_text(document(
            {"made-up-mirror-tag": build(epoch=1999999999)},
            patchset=PATCHSET))
        (self.home / "config").write_text(
            f"WINSTEAM_COMPAT_INDEX_URL=file://{elsewhere}\n")

        self.updater("check")

        self.assertEqual(self.listed()[0], "made-up-mirror-tag")

    def test_off_asks_nothing_and_does_not_read_a_fetched_copy(self):
        self.publish({"made-up-newer-tag": build(epoch=1999999999)})
        self.updater("check")
        self.assertEqual(self.listed()[0], "made-up-newer-tag")
        off = {"WINSTEAM_COMPAT_INDEX_URL": "off"}
        stamp = self.cache / "compat-index.json.asked"
        stamp.unlink()

        result = self.updater("check", **off)

        self.assertNotIn("made-up-newer-tag", result.stdout)
        self.assertNotIn("made-up-newer-tag", self.listed(**off))
        self.assertFalse(stamp.exists())
        told = self.updater("index", "--refresh", **off)
        self.assertEqual(told.returncode, 3)
        self.assertIn("turned off", told.stdout)
        self.assertIn("address:      off", self.updater("index", **off).stdout)

    def test_the_index_verb_reports_and_asks_nothing(self):
        result = self.updater("index")

        self.assertEqual(result.returncode, 0)
        self.assertIn(f"address:      file://{self.published}", result.stdout)
        self.assertIn("last asked:   never", result.stdout)
        self.assertIn(f"measured against patches {PATCHSET}", result.stdout)
        self.assertEqual(self.cached(), [])

    def test_the_daily_verb_says_when_it_did_not_ask(self):
        self.publish({"made-up-newer-tag": build(epoch=1999999999)})

        first = self.updater("index", "--daily")
        second = self.updater("index", "--daily")

        self.assertEqual((first.returncode, second.returncode), (0, 0))
        self.assertIn("a newer index was fetched", first.stdout)
        self.assertIn("less than a day ago", second.stdout)

    def test_a_failed_refresh_says_why_and_exits_1(self):
        result = self.updater("index", "--refresh")

        self.assertEqual(result.returncode, 1)
        self.assertIn("could not be fetched", result.stdout)
        self.assertIn("curl", result.stdout)

    def test_an_unknown_option_to_the_verb_is_a_usage_error(self):
        result = self.updater("index", "--sideways")

        self.assertEqual(result.returncode, 2)
        self.assertIn("usage", result.stderr)

    def test_the_usage_text_names_the_verb(self):
        result = self.updater("sideways")

        self.assertEqual(result.returncode, 2)
        self.assertIn("index --refresh", result.stdout)
        self.assertIn("WINSTEAM_COMPAT_INDEX_URL", result.stdout)


class NothingOnTheWayToAGameTests(unittest.TestCase):
    """The fetch belongs to the updater. Starting Steam or a game never
    waits for it, because nothing on that path can start it."""

    # Everything a launch goes through, from the desktop entry to the client.
    LAUNCH_PATH = ("run-winsteam-safe.sh", "winsteam-game.sh",
                   "winsteam-url-handler.sh", "winsteam-cef.sh",
                   "winsteam-env.sh", "winsteam-runtime.sh",
                   "winsteam-stop.sh", "winsteam-run-in-prefix.sh",
                   "reapply-wineland-patches.sh")
    STARTS_A_FETCH = re.compile(
        r"index-refresh|refresh_index|refresh_outcome|compat_mod\.refresh|"
        r"index_daily|\"--daily\"|--refresh")

    def code(self, path):
        """The file without its comments and without what it only prints."""
        lines = []
        for line in path.read_text(errors="replace").splitlines():
            stripped = line.strip()
            if stripped.startswith(("#", "echo ")):
                continue
            lines.append(line)
        return "\n".join(lines)

    def test_the_launch_scripts_exist(self):
        for name in self.LAUNCH_PATH:
            self.assertTrue((ROOT / name).is_file(), name)

    def test_no_launch_script_runs_the_updater_or_the_fetch(self):
        for name in self.LAUNCH_PATH:
            with self.subTest(script=name):
                code = self.code(ROOT / name)
                self.assertNotIn("winsteam-update.sh", code)
                self.assertNotIn("winsteam_compat.py index", code)
                self.assertIsNone(self.STARTS_A_FETCH.search(code))

    def test_only_these_files_can_start_a_fetch(self):
        shipped = [ROOT / name for name in os.listdir(ROOT)
                   if name.endswith((".sh", ".py"))
                   and name != "overlay-harness.py"]
        shipped += sorted((ROOT / "winsteam").rglob("*.py"))
        shipped += sorted((ROOT / "patches").glob("*.sh"))
        found = sorted(
            str(path.relative_to(ROOT)) for path in shipped
            if self.STARTS_A_FETCH.search(self.code(path)))

        self.assertEqual(found, [
            "winsteam-update.sh",            # check, update, the index verb
            "winsteam/compat.py",            # the settings button's wrapper
            "winsteam/settings/services.py",  # the settings button
            "winsteam/ui/wizard.py",         # index --daily, in a process
            "winsteam_compat.py",            # the fetch itself
        ])

    def test_resolving_the_environment_asks_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            asked = Path(tmp) / "asked"
            shim = Path(tmp) / "bin"
            shim.mkdir()
            (shim / "curl").write_text(
                f'#!/bin/sh\necho "$@" >> "{asked}"\nexit 7\n')
            (shim / "curl").chmod(0o755)
            environment = {key: value for key, value in os.environ.items()
                           if not key.startswith("WINSTEAM_")}
            environment.update({"HOME": tmp,
                                "PATH": f"{shim}:{environment['PATH']}"})
            result = subprocess.run(
                ["sh", "-c", f'. "{ROOT}/winsteam-env.sh"; '
                 'printf %s "$WINSTEAM_COMPAT_INDEX_URL"'],
                capture_output=True, text=True, env=environment)

            self.assertIn("compat-index.json", result.stdout)
            self.assertFalse(asked.exists())


class PythonHalfTests(unittest.TestCase):
    """winsteam/compat.py: the wrapper the settings button uses, and which
    copies the windows read."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        from winsteam.env import env

        self.addCleanup(env.reload)
        self.home = self.tmp / "home"
        self.cache = self.tmp / "cache"
        (self.home / "patches").mkdir(parents=True)
        (self.home / "patches" / "compat-index.json").write_text(
            document({"shipped-good": build(epoch=10)}))
        self.published = self.tmp / "published.json"
        self.published.write_text(document({"fetched-new": build(epoch=20)}))

    def use(self, address):
        from winsteam.env import env

        patcher = patch.dict(os.environ, {
            "WINSTEAM_HOME": str(self.home),
            "WINSTEAM_CACHE": str(self.cache),
            "WINSTEAM_CONFIG": str(self.tmp / "config"),
            "WINSTEAM_COMPAT_INDEX_URL": address,
        })
        patcher.start()
        self.addCleanup(patcher.stop)
        env.reload()

    def test_the_wrapper_fetches_from_the_resolved_address(self):
        from winsteam import compat as reader

        self.use(self.published.as_uri())

        self.assertIn(reader.refresh_outcome()[0], compat.INDEX_OK)
        self.assertEqual(reader.whitelisted(reader.load_index()),
                         ["fetched-new", "shipped-good"])
        self.assertEqual(reader.refresh_outcome()[0], compat.FRESH)
        self.assertEqual(reader.refresh_outcome(force=True)[0],
                         compat.UNCHANGED)

    def test_the_address_in_the_config_file_is_the_one_asked(self):
        from winsteam import compat as reader
        from winsteam.env import env

        (self.tmp / "config").write_text(
            f"WINSTEAM_COMPAT_INDEX_URL={self.published.as_uri()}\n")
        self.use("")
        self.assertEqual(env.compat_index_url, self.published.as_uri())

        self.assertIn(reader.refresh_outcome()[0], compat.INDEX_OK)
        self.assertIn("fetched-new", reader.load_index())

    def test_a_refused_index_is_false_and_says_why(self):
        from winsteam import compat as reader

        self.published.write_text(
            document({"fetched-new": build(epoch=20)}, patchset=THEIRS))
        self.use(self.published.as_uri())

        self.assertNotIn(reader.refresh_outcome()[0], compat.INDEX_OK)
        outcome, said = reader.refresh_outcome(force=True)
        self.assertEqual(outcome, compat.FOREIGN)
        self.assertIn(outcome, reader.INDEX_NOT_READ)
        self.assertIn("other patches", said)
        self.assertEqual(reader.whitelisted(reader.load_index()),
                         ["shipped-good"])

    def test_off_fetches_nothing_and_reads_only_the_shipped_copy(self):
        from winsteam import compat as reader

        self.cache.mkdir()
        (self.cache / "compat-index.json").write_text(
            document({"fetched-earlier": build(epoch=20)}))
        self.use("off")

        self.assertNotIn(reader.refresh_outcome(force=True)[0], compat.INDEX_OK)
        self.assertEqual(reader.refresh_outcome(force=True)[0], compat.OFF)
        self.assertNotIn(compat.OFF, reader.INDEX_NOT_READ)
        self.assertEqual(reader.index_files(),
                         [self.home / "patches" / "compat-index.json"])
        self.assertEqual(reader.whitelisted(reader.load_index()),
                         ["shipped-good"])

    def test_the_reader_offers_only_what_its_callers_use(self):
        # The status words, the bool refresh, the schema and the per-tag
        # readers are winsteam_compat's; the reader passes none of them on.
        from winsteam import compat as reader

        for name in ("refresh", "SUPPORTED", "INCOMPATIBLE", "UNKNOWN",
                     "INDEX_OK", "status_of", "cef_gpu_of", "SCHEMA",
                     "cef_cross_gpu_reason"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(reader, name))

    def test_with_an_address_the_fetched_copy_is_read_first(self):
        from winsteam import compat as reader

        self.use(self.published.as_uri())

        self.assertEqual(reader.index_files(),
                         [self.cache / "compat-index.json",
                          self.home / "patches" / "compat-index.json"])


if __name__ == "__main__":
    unittest.main()
