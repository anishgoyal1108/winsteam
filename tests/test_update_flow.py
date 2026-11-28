"""winsteam-update.sh `update`, start to finish, against a release feed on disk.

The guard in front of the download had tests; what happens after it did not,
because the only feed was GitHub and the only archive was 360 MB. Run for
real in a sandbox on 2026-11-26, three of its failures left more behind than
they should have:

- a build the patch step refused stayed installed *and* became the
  configured one, so WinSteam was left set to a build its own launch check
  rejects;
- an archive that did not unpack left its stage directory in the cache, and
  a download that failed its checksum replaced the good archive of the same
  name;
- with the network down the answer was "no asset in release", about a
  release that was fine.

WINSTEAM_GITHUB_API and WINSTEAM_GITHUB let a directory stand in for the
feed, WINSTEAM_PATCH_DIR lets a one-line module stand in for the real
patches, so each of those is a test that needs neither.
"""

import hashlib
import io
import json
import os
import shutil
import socket
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

from tests.test_runtime import make_runtime

ROOT = Path(__file__).resolve().parents[1]
PATCHSET = json.loads(
    (ROOT / "patches" / "compat-index.json").read_text())["patchset"]
REPO = "someone/proton-fork"
VARIANT = "x86_64"

# A patch module small enough to read: it stamps the proton script, and it
# refuses a tree that carries a file named REFUSE the way a real module
# refuses a build its payload does not fit.
MODULE = """#!/bin/sh
MODE=$1; TARGET=$2
case "$MODE" in
    apply)
        if [ -e "$TARGET/REFUSE" ]; then
            echo "ERROR: this build does not take the stamp" >&2
            exit 1
        fi
        echo "# stamped" >> "$TARGET/proton" ;;
    check) grep -q "# stamped" "$TARGET/proton" ;;
esac
"""


def unused_port():
    """A local port nothing listens on: a host that does not answer."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class UpdateFlowTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.steam = self.base / "steam"
        self.compat = self.steam / "compatibilitytools.d"
        self.cache = self.base / "cache"
        self.config = self.base / "config"
        self.feed = self.base / "feed"
        self.patches = self.base / "patches"
        for path in (self.compat, self.cache, self.patches,
                     self.feed / "api", self.feed / "web"):
            path.mkdir(parents=True)
        (self.patches / "10-stamp.sh").write_text(MODULE)
        # A working private runtime, so the updater's last step has nothing
        # to fetch.
        make_runtime(self.steam / "winsteam-runtime" / "SteamLinuxRuntime_4")
        self.known = {}

    def whitelist(self, *tags):
        for tag in tags:
            self.known[tag] = {"status": "supported", "fingerprint": "0" * 64,
                               "epoch": 100 + len(self.known)}
        # Said to be measured against the patches in the tree, as a fetched
        # copy has to be before the updater reads it.
        (self.cache / "compat-index.json").write_text(
            json.dumps({"schema": 1, "builds": self.known,
                        "patchset": PATCHSET}))

    def archive(self, tag, label="", refuse=False, proton=True):
        files = {"version": f"1700000000 {tag}\n"}
        if proton:
            files["proton"] = f"#!/usr/bin/env python3\n# {tag} {label}\n"
        if refuse:
            files["REFUSE"] = ""
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:xz") as tar:
            for name, text in files.items():
                body = text.encode()
                info = tarfile.TarInfo(f"proton-{tag}/{name}")
                info.size = len(body)
                info.mode = 0o755 if name == "proton" else 0o644
                tar.addfile(info, io.BytesIO(body))
        return data.getvalue()

    def asset(self, tag):
        return f"proton-{tag}-{VARIANT}.tar.xz"

    def publish(self, tag, checksum="right", truncate=False, where=None,
                **content):
        """Lay a release out the way GitHub serves its downloads."""
        self.whitelist(tag)
        data = self.archive(tag, **content)
        digest = hashlib.sha512(data).hexdigest()
        if truncate:
            data = data[:len(data) // 2]
        directory = where or (self.feed / "web" / REPO / "releases"
                              / "download" / tag)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / self.asset(tag)).write_bytes(data)
        listed = directory / f"proton-{tag}-{VARIANT}.sha512sum"
        if checksum == "right":
            listed.write_text(f"{digest}  {self.asset(tag)}\n")
        elif checksum == "wrong":
            listed.write_text(f"{'0' * 128}  {self.asset(tag)}\n")
        elif checksum == "empty":
            listed.write_text("\n")
        elif checksum == "page":
            # What a proxy or captive portal answers with a 200.
            listed.write_text("<!DOCTYPE html><html><body>Sign in</body>"
                              "</html>\n")
        elif checksum == "short":
            listed.write_text(f"{digest[:127]}  {self.asset(tag)}\n")
        elif checksum == "upper":
            listed.write_text(f"{digest.upper()}  {self.asset(tag)}\n")
        elif listed.exists():
            listed.unlink()
        return data

    def environment(self, **extra):
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("WINSTEAM_")
                       and key != "GITHUB_TOKEN"}
        environment.update({
            "HOME": str(self.base / "user"),
            "WINSTEAM_HOME": str(ROOT),
            "WINSTEAM_CONFIG": str(self.config),
            "WINSTEAM_STATE": str(self.base / "state"),
            "WINSTEAM_CACHE": str(self.cache),
            "WINSTEAM_STEAM_ROOT": str(self.steam),
            "WINSTEAM_PATCH_DIR": str(self.patches),
            "WINSTEAM_REPO": REPO,
            "WINSTEAM_VARIANT": VARIANT,
            "WINSTEAM_GITHUB_API": f"file://{self.feed / 'api'}",
            "WINSTEAM_GITHUB": f"file://{self.feed / 'web'}",
        })
        environment.update(extra)
        return environment

    def updater(self, *args, **extra):
        return subprocess.run(
            ["sh", str(ROOT / "winsteam-update.sh"), *args],
            capture_output=True, text=True, timeout=60,
            env=self.environment(**extra))

    def update(self, tag, **extra):
        return self.updater("update", tag, **extra)

    def configured(self):
        if not self.config.exists():
            return ""
        lines = [line for line in self.config.read_text().splitlines()
                 if line.startswith("WINSTEAM_TOOL=")]
        return lines[-1].split("=", 1)[1] if lines else ""

    def leftovers(self):
        """Whatever a run left in the cache besides archives, the index and
        the note of when the published one was last asked."""
        return sorted(
            path.name for path in self.cache.iterdir()
            if path.name not in ("compat-index.json",
                                 # when the published index was last asked
                                 "compat-index.json.asked")
            and not path.name.endswith((".tar.xz", ".tar.xz.sha512sum")))

    def stamped(self, tag):
        return "# stamped" in (self.compat / tag / "proton").read_text()


class InstallTests(UpdateFlowTestCase):
    def test_a_fresh_install_is_unpacked_patched_and_recorded(self):
        self.publish("tag-a")

        result = self.update("tag-a")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("checksum OK", result.stdout)
        self.assertTrue(self.stamped("tag-a"))
        self.assertEqual(self.configured(), "tag-a")
        self.assertEqual(self.leftovers(), [])
        self.assertTrue((self.cache / self.asset("tag-a")).is_file())

    def test_a_fresh_install_does_not_speak_of_a_copy_it_replaced(self):
        # It used to end "previous build kept at <tag>.previous" every time,
        # naming a directory that did not exist.
        self.publish("tag-a")

        result = self.update("tag-a")

        self.assertNotIn(".previous", result.stdout)
        self.assertFalse((self.compat / "tag-a.previous").exists())

    def test_a_reinstall_keeps_the_copy_it_replaced_and_says_where(self):
        self.publish("tag-a", label="first")
        self.update("tag-a")
        self.publish("tag-a", label="second")

        result = self.update("tag-a", WINSTEAM_FORCE="1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("second", (self.compat / "tag-a" / "proton").read_text())
        previous = self.compat / "tag-a.previous"
        self.assertIn("first", (previous / "proton").read_text())
        self.assertIn(str(previous), result.stdout)

    def test_the_build_already_configured_is_not_downloaded_again(self):
        self.publish("tag-a")
        self.update("tag-a")

        result = self.update("tag-a")

        self.assertEqual(result.returncode, 0)
        self.assertIn("already on tag-a", result.stdout)
        self.assertNotIn("downloading", result.stdout)

    def test_the_api_listing_names_the_download_when_it_answers(self):
        # The asset is only where the listing says it is, not at the address
        # worked out from the tag, so an install proves the listing was read.
        elsewhere = self.feed / "elsewhere"
        self.publish("tag-a", where=elsewhere)
        listing = self.feed / "api" / "repos" / REPO / "releases" / "tags"
        listing.mkdir(parents=True)
        (listing / "tag-a").write_text(json.dumps({"assets": [
            {"name": name,
             "browser_download_url": f"file://{elsewhere / name}"}
            for name in ("unrelated.txt", self.asset("tag-a"))]}))

        result = self.update("tag-a")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.stamped("tag-a"))


class RefusedByThePatchesTests(UpdateFlowTestCase):
    """A build the patches do not go into must not become the build in use."""

    def setUp(self):
        super().setUp()
        self.publish("tag-old")
        self.assertEqual(self.update("tag-old").returncode, 0)

    def test_it_is_taken_away_and_the_working_build_stays_configured(self):
        self.publish("tag-new", refuse=True)

        result = self.update("tag-new")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("this build does not take the stamp", result.stderr)
        self.assertEqual(self.configured(), "tag-old")
        self.assertFalse((self.compat / "tag-new").exists())
        self.assertTrue(self.stamped("tag-old"))

    def test_the_message_says_what_is_in_use_now(self):
        self.publish("tag-new", refuse=True)

        result = self.update("tag-new")

        self.assertIn("tag-new was not installed", result.stderr)
        self.assertIn("still uses tag-old", result.stderr)
        self.assertNotIn("recorded WINSTEAM_TOOL", result.stdout)

    def test_a_refused_reinstall_puts_the_copy_it_replaced_back(self):
        self.publish("tag-old", label="second", refuse=True)

        result = self.update("tag-old", WINSTEAM_FORCE="1")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("back in place", result.stderr)
        self.assertTrue(self.stamped("tag-old"))
        self.assertFalse((self.compat / "tag-old" / "REFUSE").exists())
        self.assertFalse((self.compat / "tag-old.previous").exists())
        self.assertEqual(self.configured(), "tag-old")

    def test_the_archive_is_kept_so_nothing_has_to_be_fetched_twice(self):
        self.publish("tag-new", refuse=True)

        self.update("tag-new")

        self.assertTrue((self.cache / self.asset("tag-new")).is_file())
        self.assertEqual(self.leftovers(), [])


class RefusedFirstInstallTests(UpdateFlowTestCase):
    def test_nothing_is_recorded_when_there_was_nothing_before(self):
        self.publish("tag-a", refuse=True)

        result = self.update("tag-a")

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.configured(), "")
        self.assertEqual(list(self.compat.iterdir()), [])
        self.assertIn("tag-a was not installed", result.stderr)
        self.assertNotIn("still uses", result.stderr)


class NoPatchRunnerTests(UpdateFlowTestCase):
    def test_an_install_without_the_patch_runner_is_not_recorded(self):
        # It used to warn that the build was UNPATCHED and then record it as
        # the build in use, which no launch gets past.
        home = self.base / "winsteam"
        (home / "patches").mkdir(parents=True)
        for name in ("winsteam-update.sh", "winsteam-env.sh",
                     "winsteam_compat.py"):
            shutil.copy2(ROOT / name, home / name)
        for name in ("steam-runtimes.tsv", "compat-index.json"):
            shutil.copy2(ROOT / "patches" / name, home / "patches" / name)
        self.publish("tag-a")

        result = subprocess.run(
            ["sh", str(home / "winsteam-update.sh"), "update", "tag-a"],
            capture_output=True, text=True, timeout=60,
            env=self.environment(WINSTEAM_HOME=str(home)))

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("reapply-wineland-patches.sh not found", result.stderr)
        self.assertIn("tag-a was not installed", result.stderr)
        self.assertEqual(self.configured(), "")
        self.assertEqual(list(self.compat.iterdir()), [])


class BadDownloadTests(UpdateFlowTestCase):
    def setUp(self):
        super().setUp()
        self.good = self.publish("tag-a", label="good")
        self.assertEqual(self.update("tag-a").returncode, 0)

    def unchanged(self):
        self.assertIn("good", (self.compat / "tag-a" / "proton").read_text())
        self.assertFalse((self.compat / "tag-a.previous").exists())
        self.assertEqual(self.configured(), "tag-a")
        self.assertEqual(self.leftovers(), [])

    def test_a_wrong_checksum_changes_nothing(self):
        self.publish("tag-a", label="tampered", checksum="wrong")

        result = self.update("tag-a", WINSTEAM_FORCE="1")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("sha512 mismatch", result.stderr)
        self.unchanged()

    def test_a_wrong_checksum_does_not_replace_the_good_archive(self):
        # The cache held a verified archive under this name; the failed
        # download used to overwrite it before it was checked.
        self.publish("tag-a", label="tampered", checksum="wrong")

        self.update("tag-a", WINSTEAM_FORCE="1")

        self.assertEqual((self.cache / self.asset("tag-a")).read_bytes(),
                         self.good)

    def test_an_empty_published_checksum_changes_nothing(self):
        # Published but holding no hash: that is not "no checksum", and the
        # archive used to go in unverified without a word about it.
        self.publish("tag-a", label="unchecked", checksum="empty")

        result = self.update("tag-a", WINSTEAM_FORCE="1")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("checksum file for proton-tag-a", result.stderr)
        self.assertIn("is empty; nothing was changed", result.stderr)
        self.assertNotIn("downloading", result.stdout)
        self.unchanged()
        self.assertEqual((self.cache / self.asset("tag-a")).read_bytes(),
                         self.good)

    def test_a_published_checksum_that_is_not_a_sum_stops_before_the_download(self):
        # Caught before 360 MB are fetched, not as "sha512 mismatch" after.
        for form in ("page", "short", "upper"):
            with self.subTest(form=form):
                self.publish("tag-a", label="unchecked", checksum=form)

                result = self.update("tag-a", WINSTEAM_FORCE="1")

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("checksum file for proton-tag-a", result.stderr)
                self.assertIn("does not hold a sha512 sum; nothing was "
                              "changed", result.stderr)
                self.assertNotIn("downloading", result.stdout)
                self.assertNotIn("mismatch", result.stderr)
                self.unchanged()
                self.assertEqual(
                    (self.cache / self.asset("tag-a")).read_bytes(),
                    self.good)

    def test_an_archive_that_does_not_unpack_leaves_no_stage_directory(self):
        self.publish("tag-a", checksum=None, truncate=True)

        result = self.update("tag-a", WINSTEAM_FORCE="1")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("extract failed", result.stderr)
        self.assertIn("not verified", result.stderr)
        self.unchanged()
        self.assertEqual((self.cache / self.asset("tag-a")).read_bytes(),
                         self.good)

    def test_an_archive_without_a_proton_script_is_not_installed(self):
        self.publish("tag-a", proton=False)

        result = self.update("tag-a", WINSTEAM_FORCE="1")

        self.assertNotEqual(result.returncode, 0)
        # The updater's own words: the patch runner refuses such a tree too,
        # but only after it has replaced the installed one.
        self.assertIn("extracted tree has no proton script", result.stderr)
        self.assertNotIn("applying patches", result.stdout)
        self.unchanged()

    def test_an_unverified_archive_is_not_left_beside_an_old_checksum(self):
        # Published without a checksum this time: the one in the cache is
        # for the bytes of the first download, not these.
        self.publish("tag-a", label="unverified", checksum=None)

        result = self.update("tag-a", WINSTEAM_FORCE="1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(
            (self.cache / (self.asset("tag-a") + ".sha512sum")).exists())


class NoAnswerTests(UpdateFlowTestCase):
    """"Nothing answered" and "the answer was no" are different failures."""

    def nowhere(self):
        address = f"http://127.0.0.1:{unused_port()}"
        return {"WINSTEAM_GITHUB_API": address, "WINSTEAM_GITHUB": address}

    def test_no_network_is_not_reported_as_a_missing_asset(self):
        self.whitelist("tag-a")

        result = self.update("tag-a", **self.nowhere())

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not reach", result.stderr)
        self.assertNotIn("no asset", result.stderr)
        self.assertEqual(self.configured(), "")

    def test_a_release_without_the_asset_is_reported_as_that(self):
        self.whitelist("tag-a")

        result = self.update("tag-a")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"no asset {self.asset('tag-a')}", result.stderr)
        self.assertNotIn("could not reach", result.stderr)

    def test_the_download_address_answers_when_the_api_does_not(self):
        # The API unreachable, the downloads fine: what a rate-limited or
        # blocked api.github.com looks like from here.
        self.publish("tag-a")
        address = f"http://127.0.0.1:{unused_port()}"

        result = self.update("tag-a", WINSTEAM_GITHUB_API=address)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.stamped("tag-a"))

    def test_the_remote_listing_says_when_nothing_answered(self):
        result = self.updater("list", "--remote", **self.nowhere())

        self.assertEqual(result.returncode, 1)
        self.assertIn("could not be reached", result.stderr)
        self.assertNotIn("60 requests", result.stderr)

    def test_the_remote_listing_says_when_it_was_refused(self):
        # An empty feed answers, and the answer is no.
        result = self.updater("list", "--remote")

        self.assertEqual(result.returncode, 1)
        self.assertIn("refused", result.stderr)
        self.assertIn("GITHUB_TOKEN", result.stderr)

    def test_the_whitelist_is_listed_with_nothing_reachable(self):
        self.whitelist("tag-a")

        result = self.updater("list", "--plain", **self.nowhere())

        self.assertEqual(result.returncode, 0)
        self.assertIn("tag-a", result.stdout.split())


class OlderIsNotAnUpdateTests(UpdateFlowTestCase):
    """`check` and a no-tag `update` compared tag names and nothing else, so
    whenever the installed build was not the newest one listed, the newest
    one listed was "a newer release". With the installed build newer than the
    list (installed while a fetched index offered it and that copy is not
    read any more, or taken off by a published index) that named an older
    build, the launcher offered it as an update, and `update` moved the
    install back onto it. Seen in a sandbox on 2026-11-26."""

    # Later than any build the shipped index records, so these outrank it.
    OLD, NEW = 4_000_000_001, 4_000_000_002

    def setUp(self):
        super().setUp()
        for tag in ("tag-old", "tag-new"):
            self.publish(tag)
        self.listed({"tag-old": ("supported", self.OLD),
                     "tag-new": ("supported", self.NEW)})

    def listed(self, builds, reason=""):
        """Rewrite the fetched index: tag -> (status, epoch)."""
        (self.cache / "compat-index.json").write_text(json.dumps({
            "schema": 1, "patchset": PATCHSET,
            "builds": {tag: {"status": status, "epoch": epoch,
                             "fingerprint": "0" * 64,
                             "reason": reason if status != "supported" else ""}
                       for tag, (status, epoch) in builds.items()}}))

    def install(self, tag, built=None):
        self.assertEqual(self.update(tag).returncode, 0)
        if built is not None:
            (self.compat / tag / "version").write_text(f"{built} {tag}\n")

    def test_an_older_installed_build_is_told_of_the_newer_one(self):
        self.install("tag-old")

        result = self.updater("check")

        self.assertEqual(result.returncode, 0)
        self.assertIn("-> newer release available: tag-new", result.stdout)

    def test_no_tag_moves_an_older_install_to_the_newest(self):
        self.install("tag-old")

        result = self.updater("update")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.configured(), "tag-new")

    def test_a_build_newer_than_the_list_is_not_offered_an_older_one(self):
        self.install("tag-new", built=self.NEW)
        self.listed({"tag-old": ("supported", self.OLD)})

        result = self.updater("check")

        self.assertEqual(result.returncode, 1)
        self.assertNotIn("newer release available", result.stdout)
        self.assertIn("nothing newer", result.stdout)
        self.assertIn("not on the whitelist", result.stdout)

    def test_no_tag_does_not_take_such_an_install_back(self):
        self.install("tag-new", built=self.NEW)
        self.listed({"tag-old": ("supported", self.OLD)})

        result = self.updater("update")

        self.assertEqual(result.returncode, 0)
        self.assertNotIn("downloading", result.stdout)
        self.assertIn("Nothing was changed", result.stdout)
        self.assertIn("winsteam-update.sh update tag-old", result.stdout)
        self.assertEqual(self.configured(), "tag-new")
        self.assertFalse((self.compat / "tag-old").exists())

    def test_named_the_older_build_is_still_installed(self):
        self.install("tag-new", built=self.NEW)
        self.listed({"tag-old": ("supported", self.OLD)})

        result = self.update("tag-old")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.configured(), "tag-old")

    def test_a_build_taken_off_the_list_is_told_why_and_where_to(self):
        self.install("tag-new")
        self.listed({"tag-old": ("supported", self.OLD),
                     "tag-new": ("incompatible", self.NEW)},
                    reason="withdrawn upstream")

        result = self.updater("check")

        self.assertEqual(result.returncode, 1)
        self.assertNotIn("newer release available", result.stdout)
        self.assertIn("measured incompatible: withdrawn upstream",
                      result.stdout)
        self.assertIn("moves to tag-old", result.stdout)

    def test_no_tag_moves_off_a_build_measured_incompatible(self):
        # There is nothing else to move to, and WinSteam does not run on it.
        self.install("tag-new")
        self.listed({"tag-old": ("supported", self.OLD),
                     "tag-new": ("incompatible", self.NEW)})

        result = self.updater("update")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("which is older", result.stdout)
        self.assertEqual(self.configured(), "tag-old")

    def test_the_index_orders_a_build_it_knows_not_the_build_itself(self):
        # The version file of the installed build says it is ancient; the
        # index, which is what orders the list, says it is the newer one.
        self.install("tag-new", built=1)
        self.listed({"tag-old": ("supported", self.OLD),
                     "tag-new": ("incompatible", self.NEW)})

        self.assertIn("nothing newer", self.updater("check").stdout)

    def test_a_build_of_unknown_age_is_treated_as_before(self):
        self.install("tag-new")
        (self.compat / "tag-new" / "version").write_text("unknown tag-new\n")
        self.listed({"tag-old": ("supported", self.OLD)})

        result = self.updater("check")

        self.assertEqual(result.returncode, 0)
        self.assertIn("-> newer release available: tag-old", result.stdout)

    def test_the_same_age_is_not_newer(self):
        self.install("tag-new", built=self.OLD)
        self.listed({"tag-old": ("supported", self.OLD)})

        self.assertIn("-> newer release available: tag-old",
                      self.updater("check").stdout)


class CacheReuseTests(UpdateFlowTestCase):
    """An archive in the cache that matches the published checksum is
    the download. The feed's archive is replaced by bytes that fail the
    checksum, so a download cannot be what installs it."""

    def setUp(self):
        super().setUp()
        self.good = self.publish("tag-a", label="good")
        self.assertEqual(self.update("tag-a").returncode, 0)
        feed = (self.feed / "web" / REPO / "releases" / "download" / "tag-a"
                / self.asset("tag-a"))
        feed.write_bytes(b"not the archive")
        self.cached = self.cache / self.asset("tag-a")
        self.inode = self.cached.stat().st_ino

    def test_a_verified_archive_in_the_cache_is_not_downloaded_again(self):
        result = self.update("tag-a", WINSTEAM_FORCE="1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("already in the cache", result.stdout)
        self.assertNotIn("  downloading proton-", result.stdout)
        self.assertIn("good", (self.compat / "tag-a" / "proton").read_text())
        self.assertTrue(self.stamped("tag-a"))
        self.assertTrue((self.compat / "tag-a.previous").is_dir())
        self.assertEqual(self.cached.stat().st_ino, self.inode)
        self.assertEqual(self.cached.read_bytes(), self.good)
        # Verified, so the checksum it was verified against stays beside it.
        self.assertEqual(
            (self.cache / (self.asset("tag-a") + ".sha512sum")).read_text(),
            f"{hashlib.sha512(self.good).hexdigest()}  {self.asset('tag-a')}\n")
        self.assertEqual(self.leftovers(), [])

    def test_an_archive_that_does_not_match_is_downloaded(self):
        # The checksum published now is for other bytes: the cached
        # archive is not this release any more.
        self.publish("tag-a", label="second")

        result = self.update("tag-a", WINSTEAM_FORCE="1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("  downloading proton-", result.stdout)
        self.assertNotIn("already in the cache", result.stdout)
        self.assertIn("second", (self.compat / "tag-a" / "proton").read_text())

    def test_without_a_published_checksum_the_cache_is_not_trusted(self):
        listed = (self.feed / "web" / REPO / "releases" / "download"
                  / "tag-a" / f"proton-tag-a-{VARIANT}.sha512sum")
        listed.unlink()

        result = self.update("tag-a", WINSTEAM_FORCE="1")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("  downloading proton-", result.stdout)
        self.assertIn("extract failed", result.stderr)


class ChecksumUnreachableTests(UpdateFlowTestCase):
    """A checksum that could not be fetched is not one that was never
    published. A curl in front of the real one fails every .sha512sum
    address the way a dropped connection does (exit 7), and serves the
    rest, so only the updater's reading of that failure decides."""

    def setUp(self):
        super().setUp()
        real = shutil.which("curl")
        shim = self.base / "shim"
        shim.mkdir()
        (shim / "curl").write_text(
            "#!/bin/sh\n"
            "for a in \"$@\"; do case \"$a\" in *.sha512sum) exit 7 ;; esac; done\n"
            f"exec {real} \"$@\"\n")
        (shim / "curl").chmod(0o755)
        self.path = f"{shim}:{os.environ.get('PATH', '')}"
        self.publish("tag-a")

    def test_the_install_is_refused_and_nothing_changes(self):
        result = self.update("tag-a", PATH=self.path)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not fetch the published checksum", result.stderr)
        self.assertNotIn("not verified", result.stderr)
        self.assertNotIn("  downloading proton-", result.stdout)
        self.assertEqual(self.configured(), "")
        self.assertFalse((self.compat / "tag-a").exists())
        self.assertFalse((self.cache / self.asset("tag-a")).exists())
        self.assertEqual(self.leftovers(), [])

    def test_none_published_still_installs_unverified(self):
        listed = (self.feed / "web" / REPO / "releases" / "download"
                  / "tag-a" / f"proton-tag-a-{VARIANT}.sha512sum")
        listed.unlink()

        result = self.update("tag-a")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no published checksum", result.stderr)
        self.assertEqual(self.configured(), "tag-a")


class TreeOnDiskTests(UpdateFlowTestCase):
    """A build already unpacked (installed before, then replaced by
    another in Settings, which lists it "(installed)") is not downloaded
    again. The feed is made unreachable for the second install, so only
    the copy on disk can be what is installed."""

    def setUp(self):
        super().setUp()
        self.publish("tag-a", label="on disk")
        self.publish("tag-b")
        self.assertEqual(self.update("tag-a").returncode, 0)
        self.assertEqual(self.update("tag-b").returncode, 0)
        self.assertEqual(self.configured(), "tag-b")
        address = f"http://127.0.0.1:{unused_port()}"
        self.nowhere = {"WINSTEAM_GITHUB_API": address,
                        "WINSTEAM_GITHUB": address}

    def test_the_copy_on_disk_is_patched_and_recorded(self):
        before = (self.compat / "tag-a").stat().st_ino

        result = self.update("tag-a", **self.nowhere)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("already unpacked", result.stdout)
        self.assertNotIn("  downloading proton-", result.stdout)
        self.assertEqual(self.configured(), "tag-a")
        self.assertEqual((self.compat / "tag-a").stat().st_ino, before)
        self.assertIn("on disk", (self.compat / "tag-a" / "proton").read_text())
        self.assertTrue(self.stamped("tag-a"))
        self.assertFalse((self.compat / "tag-a.previous").exists())

    def test_a_tree_of_another_tag_under_the_name_is_not_used(self):
        (self.compat / "tag-a" / "version").write_text("1 tag-z\n")

        result = self.update("tag-a", **self.nowhere)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not reach", result.stderr)
        self.assertEqual(self.configured(), "tag-b")

    def test_a_tree_recorded_as_another_variant_is_not_used(self):
        (self.compat / "tag-a" / ".winsteam-variant").write_text("x86_64_v3\n")

        result = self.update("tag-a", **self.nowhere)

        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("already unpacked", result.stdout)
        self.assertEqual(self.configured(), "tag-b")

    def test_a_reinstall_unpacks_anew(self):
        result = self.update("tag-a", WINSTEAM_FORCE="1", **self.nowhere)

        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("already unpacked", result.stdout)
        self.assertEqual(self.configured(), "tag-b")

    def test_a_copy_the_patches_refuse_is_downloaded_again(self):
        (self.compat / "tag-a" / "REFUSE").write_text("")

        result = self.update("tag-a")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("downloading tag-a again", result.stdout)
        self.assertEqual(self.configured(), "tag-a")
        self.assertFalse((self.compat / "tag-a" / "REFUSE").exists())
        self.assertTrue((self.compat / "tag-a.previous" / "REFUSE").exists())
        self.assertTrue(self.stamped("tag-a"))


class VariantRecordTests(UpdateFlowTestCase):
    """The installed tree says which variant it is, and `check` and
    `update` compare it with what this machine picks."""

    def setUp(self):
        super().setUp()
        self.publish("tag-a")
        # Later than any build the shipped index records, so it is the
        # newest whitelisted one and `check` is about it.
        self.known["tag-a"]["epoch"] = 4_000_000_001
        self.whitelist()
        self.assertEqual(self.update("tag-a").returncode, 0)
        self.record = self.compat / "tag-a" / ".winsteam-variant"

    def test_an_install_records_its_variant_in_the_tree(self):
        self.assertEqual(self.record.read_text(), f"{VARIANT}\n")

    def test_check_offers_the_variant_this_machine_needs(self):
        result = self.updater("check", WINSTEAM_VARIANT="x86_64_v3")

        self.assertEqual(result.returncode, 0)
        self.assertIn(f"is the {VARIANT} build", result.stdout)
        self.assertIn("needs x86_64_v3", result.stdout)
        self.assertNotIn("up to date", result.stdout)

    def test_check_with_the_same_variant_is_up_to_date(self):
        result = self.updater("check")

        self.assertEqual(result.returncode, 1)
        self.assertIn("up to date", result.stdout)

    def test_a_tree_with_no_record_is_up_to_date(self):
        self.record.unlink()

        result = self.updater("check", WINSTEAM_VARIANT="x86_64_v3")

        self.assertEqual(result.returncode, 1)
        self.assertIn("up to date", result.stdout)

    def test_update_fetches_the_other_variant(self):
        result = self.updater("update", "tag-a", WINSTEAM_VARIANT="x86_64_v3")

        self.assertNotIn("already on tag-a", result.stdout)
        self.assertNotIn("already unpacked", result.stdout)
        self.assertIn("no asset proton-tag-a-x86_64_v3.tar.xz", result.stderr)
        self.assertEqual(self.record.read_text(), f"{VARIANT}\n")


class EmptyWhitelistTests(UpdateFlowTestCase):
    """A published index can take the installed build, the only one,
    off the list. That is not an error of the install."""

    def empty(self, reason="withdrawn upstream"):
        shipped = json.loads(
            (ROOT / "patches" / "compat-index.json").read_text())["builds"]
        builds = {tag: {"status": "incompatible", "epoch": 1,
                        "fingerprint": "0" * 64, "reason": reason}
                  for tag in list(shipped) + list(self.known)}
        (self.cache / "compat-index.json").write_text(json.dumps(
            {"schema": 1, "patchset": PATCHSET, "builds": builds}))

    def test_the_installed_build_is_kept_and_said_to_be(self):
        self.publish("tag-a")
        self.assertEqual(self.update("tag-a").returncode, 0)
        self.empty()

        result = self.updater("check")

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertNotIn("ERROR", result.stderr)
        self.assertIn("newest whitelisted: <none>", result.stdout)
        self.assertIn("keeps using tag-a", result.stdout)
        self.assertIn("measured incompatible: withdrawn upstream", result.stdout)

    def test_with_nothing_installed_it_is_still_an_error(self):
        self.whitelist("tag-a")
        self.empty()

        result = self.updater("check")

        self.assertEqual(result.returncode, 1)
        self.assertIn("the whitelist is empty", result.stderr)


class IndexEpochTests(unittest.TestCase):
    def epoch(self, entry):
        with tempfile.TemporaryDirectory() as tmp:
            index = Path(tmp) / "index.json"
            index.write_text(json.dumps({
                "schema": 1, "patchset": PATCHSET, "builds": {"a": entry}}))
            return subprocess.run(
                ["python3", str(ROOT / "winsteam_compat.py"), "index-epoch",
                 "a", str(index)],
                capture_output=True, text=True, timeout=30)

    def test_it_prints_the_recorded_build_epoch(self):
        result = self.epoch({"status": "supported", "epoch": 1795121151})

        self.assertEqual((result.returncode, result.stdout),
                         (0, "1795121151\n"))

    def test_it_prints_nothing_for_an_epoch_that_is_not_one(self):
        for value in (0, -5, "1795121151", True, None, 1.5):
            with self.subTest(epoch=value):
                self.assertEqual(
                    self.epoch({"status": "supported", "epoch": value}).stdout,
                    "\n")

    def test_it_prints_nothing_for_a_build_the_index_does_not_have(self):
        result = subprocess.run(
            ["python3", str(ROOT / "winsteam_compat.py"), "index-epoch",
             "no-such-build", str(ROOT / "patches" / "compat-index.json")],
            capture_output=True, text=True, timeout=30)

        self.assertEqual((result.returncode, result.stdout), (0, "\n"))


if __name__ == "__main__":
    unittest.main()
