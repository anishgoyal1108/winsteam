"""WinSteam's private copy of the Steam Linux Runtime.

Proton starts through the runtime's _v2-entry-point. The only copy used to be
the one in the Steam library, which is shared with the Windows client -- and
the Windows client, finding an app with no Windows depots, "updates" it to
nothing (8003 files deleted on 2026-11-26, _v2-entry-point among them). A
session that did that was the last one that could start.

So what is under test is the property that fixes it: a launch goes through a
copy that lives outside steamapps/, and a gutted library copy is recognised
as gutted instead of being trusted because the directory is still there.
"""

import hashlib
import os
import shutil
import socket
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def make_runtime(where, version="4.0.1", platform="steamrt4"):
    """The files a usable runtime has, and nothing else."""
    root = Path(where)
    (root / "pressure-vessel" / "bin").mkdir(parents=True)
    wrap = root / "pressure-vessel" / "bin" / "pressure-vessel-wrap"
    wrap.write_text("#!/bin/sh\n")
    wrap.chmod(0o755)
    entry = root / "_v2-entry-point"
    entry.write_text("#!/bin/sh\n")
    entry.chmod(0o755)
    platform = root / f"{platform}_platform_{version}"
    (platform / "files" / "a0").mkdir(parents=True)
    (platform / "files" / "a0" / "blob").write_text("content")
    (platform / "usr-mtree.txt.gz").write_bytes(b"\x1f\x8b")
    (root / "VERSIONS.txt").write_text(
        "#Name\tVersion\t\tRuntime\tRuntime_Version\tComment\n"
        f"depot\t{version}\t\t\t# Overall version number\n")
    return root


def gut(runtime):
    """What the Windows client leaves: the directories, none of the files
    that mattered. Measured: the platform directories survive, empty, and
    pressure-vessel/ keeps a couple of stragglers."""
    root = Path(runtime)
    (root / "_v2-entry-point").unlink()
    (root / "pressure-vessel" / "bin" / "pressure-vessel-wrap").unlink()
    for platform in root.glob("steamrt4_platform_*"):
        for path in sorted(platform.rglob("*"), reverse=True):
            path.unlink() if path.is_file() else path.rmdir()
    (root / "var").mkdir(exist_ok=True)


class RuntimeTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.steam = self.home / "steam"
        self.library = self.steam / "steamapps" / "common" / "SteamLinuxRuntime_4"
        self.private = self.steam / "winsteam-runtime" / "SteamLinuxRuntime_4"
        (self.steam / "steamapps" / "common").mkdir(parents=True)

    def environment(self, **extra):
        environment = dict(os.environ)
        for name in [key for key in environment if key.startswith("WINSTEAM_")]:
            del environment[name]
        environment.update({
            "HOME": str(self.home),
            "WINSTEAM_HOME": str(ROOT),
            "WINSTEAM_CONFIG": str(self.home / "config"),
            "WINSTEAM_STATE": str(self.home / "state"),
            "WINSTEAM_CACHE": str(self.home / "cache"),
            "WINSTEAM_STEAM_ROOT": str(self.steam),
        })
        environment.update(extra)
        return environment

    def runtime(self, *args, **extra):
        return subprocess.run(
            ["sh", str(ROOT / "winsteam-runtime.sh"), *args],
            capture_output=True, text=True, timeout=60,
            env=self.environment(**extra))

    def shell(self, script, **extra):
        return subprocess.run(
            ["sh", "-c", f". {ROOT / 'winsteam-env.sh'}; {script}"],
            capture_output=True, text=True, timeout=30,
            env=self.environment(**extra))


class HealthTests(RuntimeTestCase):
    def healthy(self, directory):
        return self.shell(
            f'winsteam_runtime_healthy "{directory}" && echo yes || echo no'
        ).stdout.strip()

    def test_a_complete_runtime_is_healthy(self):
        self.assertEqual(self.healthy(make_runtime(self.library)), "yes")

    def test_a_runtime_the_windows_client_gutted_is_not(self):
        # The directory is still there, with subdirectories in it. That is
        # exactly the state "does it exist" used to wave through.
        runtime = make_runtime(self.library)
        gut(runtime)

        self.assertTrue(runtime.is_dir())
        self.assertEqual(self.healthy(runtime), "no")

    def test_each_missing_piece_is_enough_to_fail(self):
        for missing in ("_v2-entry-point",
                        "pressure-vessel/bin/pressure-vessel-wrap",
                        "steamrt4_platform_4.0.1/usr-mtree.txt.gz",
                        "steamrt4_platform_4.0.1/files/a0/blob"):
            with self.subTest(missing=missing), \
                    tempfile.TemporaryDirectory() as tmp:
                runtime = make_runtime(Path(tmp) / "rt")
                (runtime / missing).unlink()
                if missing.endswith("blob"):
                    (runtime / missing).parent.rmdir()

                self.assertEqual(self.healthy(runtime), "no")

    def test_a_directory_that_does_not_exist_is_not_healthy(self):
        self.assertEqual(self.healthy(self.home / "nowhere"), "no")

    def test_python_and_shell_agree(self):
        import sys
        sys.path.insert(0, str(ROOT))
        from winsteam.env import Env

        good = make_runtime(self.home / "good")
        bad = make_runtime(self.home / "bad")
        gut(bad)

        for runtime in (good, bad, self.home / "nowhere"):
            with self.subTest(runtime=runtime.name):
                self.assertEqual(Env.runtime_healthy(runtime),
                                 self.healthy(runtime) == "yes")


class SelectionTests(RuntimeTestCase):
    """Which runtime a launch goes through."""

    def chosen(self):
        return self.shell("winsteam_runtime_dir").stdout

    def test_the_private_copy_is_used_when_it_works(self):
        make_runtime(self.library)
        make_runtime(self.private)

        self.assertEqual(self.chosen(), str(self.private))

    def test_the_library_is_only_the_fallback(self):
        make_runtime(self.library)

        self.assertEqual(self.chosen(), str(self.library))

    def test_a_gutted_library_does_not_matter_once_the_private_copy_exists(self):
        # The whole point: what the Windows client does to the library can no
        # longer reach the runtime a launch uses.
        gut(make_runtime(self.library))
        make_runtime(self.private)

        self.assertEqual(self.chosen(), str(self.private))

    def test_the_private_copy_lives_outside_steamapps(self):
        # Neither client's content system looks outside steamapps/, which is
        # what makes the copy safe from both.
        location = self.shell('printf %s "$WINSTEAM_RUNTIME_DIR"').stdout

        self.assertEqual(location, str(self.private))
        self.assertNotIn("steamapps", Path(location).parts)

    def test_python_resolves_the_same_directory(self):
        import sys
        sys.path.insert(0, str(ROOT))
        from winsteam.env import Env

        gut(make_runtime(self.library))
        make_runtime(self.private)
        previous = dict(os.environ)
        os.environ.clear()
        os.environ.update(self.environment())
        try:
            resolved = Env()
            self.assertEqual(resolved.runtime_dir, self.private)
            self.assertEqual(resolved.library_runtime_dir, self.library)
            self.assertEqual(resolved.active_runtime_dir(), self.private)
        finally:
            os.environ.clear()
            os.environ.update(previous)


class EnsureTests(RuntimeTestCase):
    def test_an_intact_library_runtime_is_copied_without_the_network(self):
        make_runtime(self.library, version="4.0.7")
        (self.library / "var").mkdir()
        (self.library / "var" / "scratch").write_text("another session's state")

        result = self.runtime(
            "ensure", WINSTEAM_RUNTIME_URL="http://127.0.0.1:1/unreachable")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.private / "_v2-entry-point").is_file())
        self.assertIn("4.0.7", result.stdout)
        # The runtime's scratch space is regenerated, never carried over.
        self.assertFalse((self.private / "var").exists())
        # A copy, not a move: the library's own is left alone.
        self.assertTrue((self.library / "_v2-entry-point").is_file())

    def test_a_working_private_copy_is_left_exactly_as_it_is(self):
        make_runtime(self.private, version="4.0.1")
        make_runtime(self.library, version="4.0.9")
        before = (self.private / "VERSIONS.txt").read_text()

        result = self.runtime(
            "ensure", WINSTEAM_RUNTIME_URL="http://127.0.0.1:1/unreachable")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual((self.private / "VERSIONS.txt").read_text(), before)

    def test_a_gutted_library_is_never_copied(self):
        # With nothing usable locally and nothing reachable, the honest
        # result is a failure -- not a private copy of the wreckage.
        gut(make_runtime(self.library))

        result = self.runtime(
            "ensure", WINSTEAM_RUNTIME_URL="http://127.0.0.1:1/unreachable")

        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.private.exists())
        self.assertEqual(
            list(self.private.parent.glob("*.new.*"))
            if self.private.parent.exists() else [], [])

    def _published(self, version="4.0.5", corrupt=False):
        """A directory laid out like Valve's image index, served by file://."""
        channel = self.home / "repo" / "latest-container-runtime-depot"
        channel.mkdir(parents=True)
        source = make_runtime(self.home / "build" / "SteamLinuxRuntime_4",
                              version=version)
        archive = channel / "SteamLinuxRuntime_4.tar.xz"
        with tarfile.open(archive, "w:xz") as tar:
            tar.add(source, arcname="SteamLinuxRuntime_4")
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        if corrupt:
            digest = "0" * 64
        (channel / "SHA256SUMS").write_text(
            f"{'1' * 64} *SteamLinuxRuntime_4-arm64.tar.xz\n"
            f"{digest} *SteamLinuxRuntime_4.tar.xz\n")
        return f"file://{self.home / 'repo'}"

    def test_with_no_usable_library_copy_valves_build_is_downloaded(self):
        gut(make_runtime(self.library))

        result = self.runtime("ensure",
                              WINSTEAM_RUNTIME_URL=self._published("4.0.5"))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("checksum OK", result.stdout)
        self.assertIn("4.0.5", result.stdout)
        self.assertTrue((self.private / "_v2-entry-point").is_file())

    def test_a_download_that_fails_its_checksum_is_not_installed(self):
        result = self.runtime(
            "ensure", WINSTEAM_RUNTIME_URL=self._published(corrupt=True))

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("sha256 mismatch", result.stderr)
        self.assertFalse(self.private.exists())

    def test_update_replaces_the_private_copy_and_keeps_no_leftovers(self):
        make_runtime(self.private, version="4.0.1")

        result = self.runtime("update",
                              WINSTEAM_RUNTIME_URL=self._published("4.0.8"))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("4.0.8", (self.private / "VERSIONS.txt").read_text())
        self.assertEqual(
            sorted(p.name for p in self.private.parent.iterdir()),
            ["SteamLinuxRuntime_4"])

    def test_a_failed_update_leaves_the_working_copy_in_place(self):
        make_runtime(self.private, version="4.0.1")

        result = self.runtime(
            "update", WINSTEAM_RUNTIME_URL=self._published(corrupt=True))

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("4.0.1", (self.private / "VERSIONS.txt").read_text())


class InterruptedInstallTests(RuntimeTestCase):
    """An install is staged beside the private copy, as a whole runtime.

    Measured 2026-11-26 on the real one: a run stopped after the archive was
    unpacked, or after the library's copy was made, left 700 MB under
    `<runtime>.new.<pid>` for good; the next run used another name.
    """

    _published = EnsureTests._published

    def stop_after(self, command):
        """PATH with a `command` that does its work and then ends the script
        that called it, the way closing the launcher or Ctrl-C would."""
        directory = self.home / "shim"
        directory.mkdir(exist_ok=True)
        shim = directory / command
        shim.write_text(f'#!/bin/sh\n{shutil.which(command)} "$@"\n'
                        'kill -TERM "$PPID"\n')
        shim.chmod(0o755)
        return f"{directory}{os.pathsep}{os.environ['PATH']}"

    def beside_the_private_copy(self):
        return sorted(path.name for path in self.private.parent.iterdir())

    def test_a_download_stopped_after_unpacking_leaves_no_stage(self):
        make_runtime(self.private, version="4.0.1")

        result = self.runtime("update", PATH=self.stop_after("tar"),
                              WINSTEAM_RUNTIME_URL=self._published("4.0.8"))

        self.assertEqual(result.returncode, 143, result.stdout + result.stderr)
        self.assertIn("extracting", result.stdout)
        self.assertEqual(self.beside_the_private_copy(), ["SteamLinuxRuntime_4"])
        self.assertIn("4.0.1", (self.private / "VERSIONS.txt").read_text())

    def test_a_library_copy_stopped_half_way_leaves_no_stage(self):
        make_runtime(self.library, version="4.0.7")

        result = self.runtime("ensure", PATH=self.stop_after("cp"))

        self.assertEqual(result.returncode, 143, result.stdout + result.stderr)
        self.assertIn("copying", result.stdout)
        self.assertEqual(self.beside_the_private_copy(), [])

    def test_stages_a_killed_install_left_are_removed_by_the_next(self):
        make_runtime(self.private, version="4.0.1")
        # No process has this id: it is above the kernel's highest.
        dead = int(Path("/proc/sys/kernel/pid_max").read_text()) + 7
        left = [self.private.parent / f"SteamLinuxRuntime_4.new.{dead}",
                self.private.parent / f"SteamLinuxRuntime_4.new.{dead}.x"]
        for directory in left:
            make_runtime(directory / "SteamLinuxRuntime_4")
        # This one belongs to a process that is still there (this test).
        running = self.private.parent / f"SteamLinuxRuntime_4.new.{os.getpid()}"
        running.mkdir()

        result = self.runtime("update",
                              WINSTEAM_RUNTIME_URL=self._published("4.0.8"))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.beside_the_private_copy(),
                         ["SteamLinuxRuntime_4", running.name])

    def test_a_failed_download_leaves_nothing_beside_the_private_copy(self):
        make_runtime(self.private, version="4.0.1")

        self.runtime("update",
                     WINSTEAM_RUNTIME_URL=self._published(corrupt=True))

        self.assertEqual(self.beside_the_private_copy(), ["SteamLinuxRuntime_4"])

    def test_a_copy_moved_aside_by_a_killed_install_is_the_runtime(self):
        # Killed between the two renames: nothing under the real name, the
        # working copy under the other. Nothing else is reachable here.
        previous = Path(f"{self.private}.previous")
        make_runtime(previous, version="4.0.1")

        result = self.runtime(
            "ensure", WINSTEAM_RUNTIME_URL="http://127.0.0.1:1/unreachable")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("4.0.1", (self.private / "VERSIONS.txt").read_text())
        self.assertEqual(self.beside_the_private_copy(), ["SteamLinuxRuntime_4"])

    def test_status_and_path_never_move_anything(self):
        previous = Path(f"{self.private}.previous")
        make_runtime(previous, version="4.0.1")

        self.runtime("status")
        self.runtime("path")

        self.assertTrue(previous.is_dir())
        self.assertFalse(self.private.exists())

    def test_an_archive_already_downloaded_is_said_and_not_fetched_again(self):
        url = self._published("4.0.8")
        first = self.runtime("update", WINSTEAM_RUNTIME_URL=url)
        self.assertIn("downloading SteamLinuxRuntime_4.tar.xz", first.stdout)
        # Only the checksum list is left to ask for.
        (self.home / "repo" / "latest-container-runtime-depot"
         / "SteamLinuxRuntime_4.tar.xz").unlink()

        second = self.runtime("update", WINSTEAM_RUNTIME_URL=url)

        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertNotIn("  downloading ", second.stdout)
        self.assertIn("already in the cache", second.stdout)
        self.assertIn("checksum OK", second.stdout)


class OfflineEnsureTests(RuntimeTestCase):
    """With no private copy, no usable library copy and no network,
    `ensure` installs an archive already in the cache when the checksums
    fetched before verify it. The published directory is removed and the
    address points at a port nothing listens on, so the cache is the only
    place the runtime can come from."""

    _published = EnsureTests._published

    def setUp(self):
        super().setUp()
        first = self.runtime("update",
                             WINSTEAM_RUNTIME_URL=self._published("4.0.7"))
        self.assertEqual(first.returncode, 0, first.stderr)
        shutil.rmtree(self.private)
        shutil.rmtree(self.home / "repo")
        shutil.rmtree(self.home / "build")
        self.sums = self.home / "cache" / "runtime" / "SHA256SUMS"
        self.kept = self.sums.read_text()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        self.nowhere = f"http://127.0.0.1:{port}"

    def test_a_verified_archive_in_the_cache_is_installed(self):
        result = self.runtime("ensure", WINSTEAM_RUNTIME_URL=self.nowhere)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("could not reach", result.stdout)
        self.assertIn("checksum OK", result.stdout)
        self.assertNotIn("  downloading ", result.stdout)
        self.assertTrue((self.private / "_v2-entry-point").is_file())
        self.assertIn("4.0.7", (self.private / "VERSIONS.txt").read_text())
        self.assertEqual(self.sums.read_text(), self.kept)
        self.assertFalse(self.sums.with_name("SHA256SUMS.part").exists())

    def test_an_archive_the_kept_checksums_do_not_verify_is_refused(self):
        archive = self.home / "cache" / "runtime" / "SteamLinuxRuntime_4.tar.xz"
        archive.write_bytes(archive.read_bytes()[:-1] + b"x")

        result = self.runtime("ensure", WINSTEAM_RUNTIME_URL=self.nowhere)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("holds no archive the checksums fetched before verify",
                      result.stderr)
        self.assertFalse(self.private.exists())

    def test_with_no_checksums_kept_it_fails_as_before(self):
        self.sums.unlink()

        result = self.runtime("ensure", WINSTEAM_RUNTIME_URL=self.nowhere)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not fetch", result.stderr)
        self.assertNotIn("holds no archive", result.stderr)
        self.assertFalse(self.private.exists())

    def test_a_list_that_arrives_replaces_the_kept_one(self):
        url = self._published("4.0.9")

        result = self.runtime("ensure", WINSTEAM_RUNTIME_URL=url)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(self.sums.read_text(), self.kept)
        self.assertFalse(self.sums.with_name("SHA256SUMS.part").exists())
        self.assertIn("4.0.9", (self.private / "VERSIONS.txt").read_text())


class StatusTests(RuntimeTestCase):
    def test_status_names_a_gutted_library_and_fails_when_nothing_works(self):
        gut(make_runtime(self.library))

        result = self.runtime("status")

        self.assertEqual(result.returncode, 1)
        self.assertIn("INCOMPLETE", result.stdout)
        self.assertIn("NONE", result.stdout)

    def test_status_reports_the_copy_in_use_and_its_version(self):
        gut(make_runtime(self.library))
        make_runtime(self.private, version="4.0.3")

        result = self.runtime("status")

        self.assertEqual(result.returncode, 0)
        self.assertIn("4.0.3", result.stdout)
        self.assertIn(f"in use:   {self.private}", result.stdout)


class WhichRuntimeTests(RuntimeTestCase):
    """Which runtime it is belongs to the configured build, not to WinSteam.

    A Proton build names the runtime it starts through in toolmanifest.vdf.
    The name used to be spelled out in four files, so a build that asked for
    another runtime would have been started through the wrong one, and the
    next runtime generation would have needed a code change in each.
    """

    TABLE = ROOT / "patches" / "steam-runtimes.tsv"

    def rows(self):
        return [line.split("\t") for line in self.TABLE.read_text().splitlines()
                if line.strip() and not line.startswith("#")]

    def build(self, name, appid=None):
        tool = self.steam / "compatibilitytools.d" / name
        tool.mkdir(parents=True)
        (tool / "proton").write_text("#!/usr/bin/env python3\n")
        if appid is not None:
            (tool / "toolmanifest.vdf").write_text(
                '"manifest"\n{\n  "version" "2"\n'
                '  "commandline" "/proton %verb%"\n'
                f'  "require_tool_appid" "{appid}"\n}}\n')
        return name

    def names(self, **extra):
        out = self.shell(
            'printf "%s|%s|%s|%s|%s" "$WINSTEAM_RUNTIME_ASKED" '
            '"$WINSTEAM_RUNTIME_APPID" "$WINSTEAM_RUNTIME_NAME" '
            '"$WINSTEAM_RUNTIME_DIR" "$WINSTEAM_LIBRARY_RUNTIME_DIR"',
            **extra).stdout
        return out.split("|")

    def python(self, **extra):
        import sys
        sys.path.insert(0, str(ROOT))
        from winsteam.env import Env

        previous = dict(os.environ)
        os.environ.clear()
        os.environ.update(self.environment(**extra))
        try:
            resolved = Env()
            return [resolved.runtime_asked, resolved.runtime_appid,
                    resolved.runtime_name, str(resolved.runtime_dir),
                    str(resolved.library_runtime_dir)]
        finally:
            os.environ.clear()
            os.environ.update(previous)

    def test_the_shipped_table_is_well_formed(self):
        rows = self.rows()

        self.assertTrue(rows)
        self.assertEqual(len({row[0] for row in rows}), len(rows))
        for row in rows:
            with self.subTest(row=row):
                self.assertEqual(len(row), 3)
                self.assertTrue(row[0].isdecimal())
                self.assertTrue(row[1].startswith("SteamLinuxRuntime"))
                self.assertTrue(row[2].startswith("https://"))

    def test_each_listed_runtime_is_chosen_by_the_build_that_asks_for_it(self):
        for appid, name, source in self.rows():
            with self.subTest(runtime=name):
                tool = self.build(f"build-for-{appid}", appid)
                expected = [
                    appid, appid, name,
                    str(self.steam / "winsteam-runtime" / name),
                    str(self.steam / "steamapps" / "common" / name)]

                self.assertEqual(self.names(WINSTEAM_TOOL=tool), expected)
                self.assertEqual(self.python(WINSTEAM_TOOL=tool), expected)

    def test_a_build_with_no_manifest_gets_the_first_row(self):
        appid, name, _ = self.rows()[0]
        tool = self.build("no-manifest")

        asked, chosen, chosen_name, *_ = self.names(WINSTEAM_TOOL=tool)
        status = self.runtime("status", WINSTEAM_TOOL=tool)

        self.assertEqual((asked, chosen, chosen_name), ("", appid, name))
        self.assertEqual(self.python(WINSTEAM_TOOL=tool)[:3], ["", appid, name])
        self.assertIn("names none; using the default", status.stdout)

    def test_a_runtime_the_table_does_not_list_is_said_not_hidden(self):
        appid, name, _ = self.rows()[0]
        tool = self.build("from-the-future", "7777777")

        asked, chosen, chosen_name, *_ = self.names(WINSTEAM_TOOL=tool)
        status = self.runtime("status", WINSTEAM_TOOL=tool)

        self.assertEqual((asked, chosen, chosen_name),
                         ("7777777", appid, name))
        self.assertEqual(self.python(WINSTEAM_TOOL=tool)[:3],
                         ["7777777", appid, name])
        self.assertIn("asks for app 7777777", status.stdout)

    def test_nothing_is_said_when_the_build_gets_what_it_asked_for(self):
        appid = self.rows()[0][0]
        tool = self.build("ordinary", appid)

        status = self.runtime("status", WINSTEAM_TOOL=tool)

        self.assertNotIn("runtime:", status.stdout)

    def test_a_new_generation_is_a_line_in_the_table(self):
        # No code names it: the directory, the archive and the platform image
        # all follow from the row.
        channel = self.home / "repo" / "latest-container-runtime-depot"
        channel.mkdir(parents=True)
        source = make_runtime(self.home / "build" / "SteamLinuxRuntime_next",
                              version="9.0.2", platform="next")
        archive = channel / "SteamLinuxRuntime_next.tar.xz"
        with tarfile.open(archive, "w:xz") as tar:
            tar.add(source, arcname="SteamLinuxRuntime_next")
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        (channel / "SHA256SUMS").write_text(
            f"{digest} *SteamLinuxRuntime_next.tar.xz\n")
        table = self.home / "runtimes.tsv"
        table.write_text(
            self.TABLE.read_text()
            + f"7777777\tSteamLinuxRuntime_next\tfile://{self.home / 'repo'}\n")
        tool = self.build("from-the-future", "7777777")
        extra = {"WINSTEAM_TOOL": tool, "WINSTEAM_RUNTIME_TABLE": str(table)}
        private = self.steam / "winsteam-runtime" / "SteamLinuxRuntime_next"

        result = self.runtime("ensure", **extra)
        status = self.runtime("status", **extra)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((private / "_v2-entry-point").is_file())
        self.assertEqual(status.returncode, 0)
        self.assertIn(f"in use:   {private}", status.stdout)
        self.assertIn("9.0.2", status.stdout)
        self.assertEqual(self.python(**extra)[3], str(private))

    def test_a_derived_directory_is_derived_again_for_another_build(self):
        # winsteam-update.sh installs a build, exports its name and runs
        # winsteam-runtime.sh ensure: the child must not inherit the runtime
        # of the build that was configured before.
        first, second = self.rows()[0], self.rows()[1]
        old = self.build("old-build", first[0])
        new = self.build("new-build", second[0])
        script = (f'WINSTEAM_TOOL={new}; export WINSTEAM_TOOL; '
                  f'sh -c \'. "{ROOT / "winsteam-env.sh"}"; '
                  'printf "%s" "$WINSTEAM_RUNTIME_DIR"\'')

        inherited = self.shell(script, WINSTEAM_TOOL=old).stdout
        named = self.shell(script, WINSTEAM_TOOL=old,
                           WINSTEAM_RUNTIME_DIR=str(self.home / "mine")).stdout

        self.assertEqual(inherited,
                         str(self.steam / "winsteam-runtime" / second[1]))
        self.assertEqual(named, str(self.home / "mine"))

    def test_python_derives_again_too_and_keeps_a_named_directory(self):
        first, second = self.rows()[0], self.rows()[1]
        new = self.build("new-build", second[0])
        stale = str(self.steam / "winsteam-runtime" / first[1])

        derived = self.python(WINSTEAM_TOOL=new, WINSTEAM_RUNTIME_DIR=stale,
                              WINSTEAM_RUNTIME_DIR_AUTO=stale)[3]
        named = self.python(WINSTEAM_TOOL=new, WINSTEAM_RUNTIME_DIR=stale)[3]

        self.assertEqual(derived,
                         str(self.steam / "winsteam-runtime" / second[1]))
        self.assertEqual(named, stale)

    def test_a_runtime_of_another_generation_is_recognised_as_healthy(self):
        runtime = make_runtime(self.home / "other", platform="sniper")

        shell = self.shell(
            f'winsteam_runtime_healthy "{runtime}" && echo yes || echo no')
        import sys
        sys.path.insert(0, str(ROOT))
        from winsteam.env import Env

        self.assertEqual(shell.stdout.strip(), "yes")
        self.assertTrue(Env.runtime_healthy(runtime))

    def test_a_missing_table_stops_the_runtime_script_with_the_reason(self):
        result = self.runtime(
            "status", WINSTEAM_RUNTIME_TABLE=str(self.home / "absent.tsv"))

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no runtime is listed in", result.stderr)


class CallSiteTests(unittest.TestCase):
    """Nothing may spell out the library's runtime path any more: every
    launch has to go through the resolved directory."""

    LAUNCHERS = ("run-winsteam-safe.sh", "winsteam-run-in-prefix.sh",
                 "install-prefix-graphics.sh", "winsteam-url-handler.sh",
                 "overlay-harness.py")

    def test_no_launcher_hardcodes_the_library_runtime(self):
        for name in self.LAUNCHERS:
            with self.subTest(script=name):
                text = (ROOT / name).read_text()
                self.assertNotIn(
                    "steamapps/common/SteamLinuxRuntime_4/_v2-entry-point",
                    text)
                self.assertIn("_v2-entry-point", text)

    def test_the_client_launch_installs_the_runtime_before_it_needs_it(self):
        text = (ROOT / "run-winsteam-safe.sh").read_text()

        self.assertLess(text.index("winsteam-runtime.sh\" ensure"),
                        text.index("--verb=waitforexitandrun"))


if __name__ == "__main__":
    unittest.main()
