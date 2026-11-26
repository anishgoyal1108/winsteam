"""The Wine ABI fingerprint that decides where the cross-GPU CEF payload fits.

The module this covers replaced a release-tag comparison. That comparison was
not merely strict, it was wrong in both directions for the same reason: a tag
says nothing about the interfaces the payload actually crosses. It rejected
sibling builds that are identical across every one of them -- which made
first-time setup fail on any release but one -- and it would equally have
accepted a re-tagged build that had moved them.

So the tests below are mostly about *which differences are supposed to matter*:
a renumbered syscall must change the verdict, and an unrelated library must not.
"""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import winsteam_compat as compat  # noqa: E402
from _synthetic_binaries import build_elf_so, build_syscall_dll  # noqa: E402

# A tree small enough to read at a glance, shaped like the real one: a few
# syscalls, a win32u that exports something the other drivers import, and an
# ntdll the payload draws on.
SYSCALLS = [("NtGdiCreateDIBSection", 4272), ("NtUserCreateWindowEx", 4971)]
WIN32U_EXPORTS = ["NtUserCreateWindowEx", "client_surface_create",
                  "client_surface_present"]
NTDLL_EXPORTS = ["NtClose", "RtlAllocateHeap", "__wine_unix_call_dispatcher"]
DRIVER_IMPORTS = ["client_surface_create", "malloc"]


def make_tree(where, *, syscalls=None, win32u_exports=None, ntdll_exports=None,
              driver_imports=None, filler=b"", version="testing-1.0"):
    """A Proton tree with only the four files a fingerprint reads."""
    tool = Path(where)
    unix = tool / compat.UNIX_DIR
    win = tool / compat.WIN_DIR
    unix.mkdir(parents=True, exist_ok=True)
    win.mkdir(parents=True, exist_ok=True)
    (unix / "win32u.so").write_bytes(build_elf_so(
        defined=win32u_exports if win32u_exports is not None else WIN32U_EXPORTS,
        undefined=["NtClose", "memcpy"]))
    (unix / "ntdll.so").write_bytes(build_elf_so(
        defined=ntdll_exports if ntdll_exports is not None else NTDLL_EXPORTS,
        undefined=["memcpy"]))
    (unix / "winewayland.so").write_bytes(build_elf_so(
        defined=["wayland_init"], undefined=["client_surface_present"]))
    (unix / "winex11.so").write_bytes(build_elf_so(
        defined=["x11_init" + filler.decode() if filler else "x11_init"],
        undefined=(driver_imports if driver_imports is not None
                   else DRIVER_IMPORTS)))
    (win / "win32u.dll").write_bytes(build_syscall_dll(
        syscalls if syscalls is not None else SYSCALLS))
    (tool / "version").write_text(f"1700000000 {version}\n")
    return tool


class FingerprintTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)

    def test_two_builds_with_the_same_crossings_fingerprint_the_same(self):
        # The whole point: a release that differs only where the payload never
        # looks is the same build as far as the payload is concerned. The tag
        # comparison called these two different and refused the second.
        a = make_tree(self.tmp / "a", version="cachyos-wineland-11.0-1-slr")
        b = make_tree(self.tmp / "b", version="cachyos-wineland-11.0-2rc-slr")
        (b / compat.UNIX_DIR / "winevulkan.so").write_bytes(
            build_elf_so(defined=["vulkan_init"], undefined=["malloc"]))

        self.assertEqual(compat.fingerprint(a), compat.fingerprint(b))

    def test_a_renumbered_syscall_is_a_different_build(self):
        # The failure the check exists for. The PE side calls the unix side by
        # number, so a build that renumbers one dispatches every later call to
        # the wrong function -- and nothing about that is visible in a name.
        a = make_tree(self.tmp / "a")
        b = make_tree(self.tmp / "b", syscalls=[
            ("NtGdiCreateDIBSection", 4272), ("NtUserCreateWindowEx", 4972)])

        self.assertNotEqual(compat.fingerprint(a), compat.fingerprint(b))

    def test_a_renamed_syscall_is_a_different_build(self):
        a = make_tree(self.tmp / "a")
        b = make_tree(self.tmp / "b", syscalls=[
            ("NtGdiCreateDIBSection", 4272), ("NtUserCreateWindowEx2", 4971)])

        self.assertNotEqual(compat.fingerprint(a), compat.fingerprint(b))

    def test_a_new_demand_from_an_untouched_driver_is_a_different_build(self):
        # winex11.so keeps its release build, so whatever it imports from
        # win32u the payload has to provide.
        a = make_tree(self.tmp / "a")
        b = make_tree(self.tmp / "b",
                      driver_imports=["client_surface_create",
                                      "client_surface_present", "malloc"])

        self.assertNotEqual(compat.fingerprint(a), compat.fingerprint(b))

    def test_a_changed_ntdll_surface_is_a_different_build(self):
        a = make_tree(self.tmp / "a")
        b = make_tree(self.tmp / "b", ntdll_exports=["NtClose", "RtlAllocateHeap"])

        self.assertNotEqual(compat.fingerprint(a), compat.fingerprint(b))

    def test_the_release_file_is_read_even_after_the_payload_replaced_it(self):
        # A second run of setup sees the payload's own libraries in the tree.
        # Fingerprinting those would compare the payload against itself and
        # call every build compatible.
        tool = make_tree(self.tmp / "a")
        before = compat.fingerprint(tool)
        win32u = tool / compat.UNIX_DIR / "win32u.so"
        shutil.copy2(win32u, win32u.with_name("win32u.so.winsteam-orig"))
        win32u.write_bytes(build_elf_so(defined=["something_else"],
                                        undefined=["malloc"]))

        self.assertEqual(compat.fingerprint(tool), before)

    def test_an_unreadable_tree_is_refused_rather_than_guessed_at(self):
        with self.assertRaises(compat.CompatError):
            compat.fingerprint(self.tmp / "not-a-build")


class CheckTests(unittest.TestCase):
    """check() is what the patch module asks. It must fail closed."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.patches = self.tmp / "patches"
        self.patches.mkdir()

    def _record(self, tool):
        (self.patches / "compat-fingerprint").write_text(
            f"# comment\n{compat.fingerprint(tool)}  # measured here\n")

    def test_a_build_measuring_the_recorded_surface_is_accepted(self):
        tool = make_tree(self.tmp / "a")
        self._record(tool)
        sibling = make_tree(self.tmp / "b", version="a-different-tag")

        fits, why = compat.check(sibling, self.patches)

        self.assertTrue(fits, why)

    def test_a_build_that_moved_a_crossing_is_refused(self):
        tool = make_tree(self.tmp / "a")
        self._record(tool)
        other = make_tree(self.tmp / "b", syscalls=[("NtUserCreateWindowEx", 1)])

        fits, why = compat.check(other, self.patches)

        self.assertFalse(fits)
        self.assertIn("fingerprint", why)

    def test_the_refusal_names_which_crossing_moved(self):
        # "rebuild the payload" and "this is a different Wine generation" are
        # different problems, and the breakdown is what tells them apart.
        tool = make_tree(self.tmp / "a")
        self._record(tool)
        subprocess.run([sys.executable, str(ROOT / "winsteam_compat.py"),
                        "record", str(tool), str(self.patches)],
                       capture_output=True, text=True, check=True, cwd=ROOT)
        other = make_tree(self.tmp / "b", syscalls=[("NtUserCreateWindowEx", 1)])

        _fits, why = compat.check(other, self.patches)

        self.assertIn("pe_syscalls", why)
        self.assertNotIn("ntdll_exports", why)

    def test_a_missing_fingerprint_file_is_an_error_not_a_pass(self):
        tool = make_tree(self.tmp / "a")

        with self.assertRaises(compat.CompatError):
            compat.check(tool, self.patches)

    def test_a_payload_the_drivers_would_outrun_is_refused_by_name(self):
        tool = make_tree(self.tmp / "a")
        self._record(tool)
        payload = self.tmp / "payload"
        payload.mkdir()
        # A payload that does not export what winex11.so imports resolves at
        # load time and fails when a game first touches that path.
        (payload / "win32u.so").write_bytes(build_elf_so(
            defined=["client_surface_present"], undefined=["NtClose"]))
        (payload / "winewayland.so").write_bytes(build_elf_so(
            defined=["wayland_init"], undefined=["client_surface_present"]))

        fits, why = compat.check(tool, self.patches, payload)

        self.assertFalse(fits)
        self.assertIn("client_surface_create", why)


class CommandLineTests(unittest.TestCase):
    """The patch module's and the watcher's only interface to any of this."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)

    def _main(self, *args):
        """Run a command in-process and return (exit code, stdout)."""
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = compat.main(["winsteam_compat.py", *args])
        return code, out.getvalue(), err.getvalue()

    def _run(self, *args):
        return subprocess.run([sys.executable, str(ROOT / "winsteam_compat.py"),
                               *args], capture_output=True, text=True, cwd=ROOT)

    def test_check_exits_nonzero_for_an_unreadable_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run("check", tmp)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ERROR", result.stderr)

    def test_an_unknown_command_is_refused(self):
        result = self._run("bogus", ".")

        self.assertEqual(result.returncode, 2)

    def test_no_command_prints_what_the_commands_are(self):
        code, _out, err = self._main()

        self.assertEqual(code, 2)
        for command in ("fingerprint", "describe", "check", "record",
                        "index-add", "index-status", "index-whitelist"):
            with self.subTest(command=command):
                self.assertIn(command, err)

    def test_a_command_missing_its_arguments_says_so(self):
        code, _out, err = self._main("fingerprint")

        self.assertEqual(code, 2)
        self.assertIn("needs more arguments", err)

    def test_fingerprint_prints_one_digest(self):
        tool = make_tree(self.tmp / "build")

        code, out, _err = self._main("fingerprint", str(tool))

        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), compat.fingerprint(tool))

    def test_describe_prints_every_crossing_separately(self):
        # What tells "rebuild the payload" apart from "different Wine".
        tool = make_tree(self.tmp / "build")

        code, out, _err = self._main("describe", str(tool))

        self.assertEqual(code, 0)
        for component in ("pe_syscalls", "win32u_exports",
                          "cross_driver_demand", "ntdll_exports"):
            with self.subTest(component=component):
                self.assertIn(component, out)

    def test_record_writes_the_breakdown_where_it_is_told_to(self):
        tool = make_tree(self.tmp / "build")

        code, out, _err = self._main("record", str(tool), str(self.tmp))

        self.assertEqual(code, 0)
        recorded = json.loads((self.tmp / "compat-components.json").read_text())
        self.assertEqual(recorded["fingerprint"], out.strip())

    def test_index_add_merges_one_entry_and_leaves_the_others(self):
        tool = make_tree(self.tmp / "build")
        index = self.tmp / "index.json"
        index.write_text(json.dumps({
            "schema": compat.SCHEMA,
            "builds": {"an-older-tag": {"status": "supported",
                                        "fingerprint": "f" * 64}},
        }))

        code, out, _err = self._main("index-add", str(index), "a-new-tag",
                                     str(tool))

        self.assertEqual(code, 0)
        self.assertIn("a-new-tag", out)
        builds = json.loads(index.read_text())["builds"]
        self.assertEqual(set(builds), {"an-older-tag", "a-new-tag"})

    def test_index_add_starts_a_fresh_file_when_there_is_none(self):
        tool = make_tree(self.tmp / "build")
        index = self.tmp / "brand-new.json"

        code, _out, _err = self._main("index-add", str(index), "a-tag",
                                      str(tool))

        self.assertEqual(code, 0)
        document = json.loads(index.read_text())
        self.assertEqual(document["schema"], compat.SCHEMA)
        self.assertIn("a-tag", document["builds"])

    def test_index_add_replaces_a_file_written_under_another_schema(self):
        tool = make_tree(self.tmp / "build")
        index = self.tmp / "old-schema.json"
        index.write_text(json.dumps({"schema": 99, "builds": {"x": {}}}))

        self._main("index-add", str(index), "a-tag", str(tool))

        document = json.loads(index.read_text())
        self.assertEqual(document["schema"], compat.SCHEMA)
        self.assertEqual(set(document["builds"]), {"a-tag"})

    def test_index_status_answers_from_the_first_file_that_knows(self):
        first = self.tmp / "fetched.json"
        second = self.tmp / "shipped.json"
        first.write_text(json.dumps({"schema": compat.SCHEMA, "builds": {
            "a-tag": {"status": "supported"}}}))
        second.write_text(json.dumps({"schema": compat.SCHEMA, "builds": {
            "a-tag": {"status": "incompatible"},
            "another-tag": {"status": "incompatible"}}}))

        for tag, expected in (("a-tag", "supported"),
                              ("another-tag", "incompatible"),
                              ("unmeasured-tag", "unknown")):
            with self.subTest(tag=tag):
                code, out, _err = self._main("index-status", tag, str(first),
                                             str(second))
                self.assertEqual(code, 0)
                self.assertEqual(out.strip(), expected)

    def test_index_status_of_a_build_with_no_index_at_all_is_unknown(self):
        # Exit 0, not an error: an unmeasured release is the normal case, and
        # the updater must not treat "no index" as a refusal.
        code, out, _err = self._main("index-status", "a-tag",
                                     str(self.tmp / "missing.json"))

        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "unknown")

    def test_index_add_records_the_build_epoch_from_the_version_stamp(self):
        # The epoch is what orders the whitelist: tags do not sort
        # chronologically, so "newest" has to come from the release itself.
        tool = make_tree(self.tmp / "build")
        (tool / "version").write_text("1786619576 some-tag\n")
        index = self.tmp / "index.json"

        self._main("index-add", str(index), "some-tag", str(tool))

        entry = json.loads(index.read_text())["builds"]["some-tag"]
        self.assertEqual(entry["epoch"], 1786619576)

    def test_index_whitelist_prints_supported_tags_newest_first(self):
        index = self.tmp / "index.json"
        index.write_text(json.dumps({"schema": compat.SCHEMA, "builds": {
            "older": {"status": "supported", "epoch": 1},
            "newest": {"status": "supported", "epoch": 3},
            "broken": {"status": "incompatible", "epoch": 2}}}))

        code, out, _err = self._main("index-whitelist", str(index))

        self.assertEqual(code, 0)
        self.assertEqual(out.split(), ["newest", "older"])

    def test_index_whitelist_with_no_readable_index_prints_nothing(self):
        code, out, _err = self._main("index-whitelist",
                                     str(self.tmp / "missing.json"))

        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "")


class ShippedDataTests(unittest.TestCase):
    """What is committed has to be readable by what reads it."""

    def test_the_recorded_fingerprint_is_a_sha256(self):
        values = compat.expected_fingerprints(ROOT / "patches")

        self.assertTrue(values)
        for value in values:
            with self.subTest(value=value):
                self.assertEqual(len(value), 64)
                int(value, 16)

    def test_the_recorded_breakdown_matches_the_recorded_fingerprint(self):
        recorded = json.loads(
            (ROOT / "patches" / "compat-components.json").read_text())

        self.assertEqual(recorded["fingerprint"],
                         compat.expected_fingerprints(ROOT / "patches")[0])

    def test_the_build_the_payload_was_made_for_is_listed_as_supported(self):
        index = json.loads((ROOT / "patches" / "compat-index.json").read_text())
        tag = (ROOT / "patches" / "supported-tag").read_text().strip()

        entry = index["builds"].get(tag)

        self.assertIsNotNone(entry, f"{tag} is not in the index")
        self.assertEqual(entry["status"], "supported")
        self.assertEqual(entry["fingerprint"],
                         compat.expected_fingerprints(ROOT / "patches")[0])

    def test_every_index_entry_is_one_of_the_two_verdicts(self):
        index = json.loads((ROOT / "patches" / "compat-index.json").read_text())

        for tag, entry in index["builds"].items():
            with self.subTest(tag=tag):
                self.assertIn(entry["status"], ("supported", "incompatible"))
                self.assertEqual(len(entry["fingerprint"]), 64)

    def test_an_index_the_watcher_writes_is_one_the_dropdowns_can_read(self):
        # The round trip that matters: CI writes entries with index-add and the
        # build dropdowns read them. Nothing else guarantees the two agree
        # about the shape of the file or the schema stamped on it.
        from winsteam import compat as index_reader

        with tempfile.TemporaryDirectory() as tmp:
            tool = make_tree(Path(tmp) / "build")
            index = Path(tmp) / "compat-index.json"
            written = subprocess.run(
                [sys.executable, str(ROOT / "winsteam_compat.py"), "index-add",
                 str(index), "a-measured-tag", str(tool)],
                capture_output=True, text=True, cwd=ROOT)
            self.assertEqual(written.returncode, 0, written.stderr)

            entries = index_reader.merge_indexes([index])

        # The synthetic tree is not the build the payload was made for, so the
        # verdict is "incompatible" -- what is under test is that the verdict
        # survives the trip at all, and that the whitelist accordingly keeps
        # the build off the dropdowns.
        self.assertEqual(index_reader.status(entries, "a-measured-tag"),
                         index_reader.INCOMPATIBLE)
        self.assertNotIn("a-measured-tag", index_reader.whitelist(entries))


class IndexReaderTests(unittest.TestCase):
    """The hint the dropdowns use, and the rule that it is only a hint."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        from winsteam.env import env

        self.env = env
        self.addCleanup(env.reload)

    def _use(self, home, cache=None):
        from winsteam.env import env

        patcher = patch.dict(os.environ, {
            "WINSTEAM_HOME": str(home),
            "WINSTEAM_CACHE": str(cache or (self.tmp / "cache")),
        })
        patcher.start()
        self.addCleanup(patcher.stop)
        env.reload()

    def _write_index(self, path, builds, schema=1):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"schema": schema, "builds": builds}))

    def test_the_shipped_index_is_read(self):
        from winsteam import compat as reader

        self._use(ROOT)

        index = reader.load_index()

        self.assertEqual(reader.status(index, (ROOT / "patches" /
                                               "supported-tag").read_text().strip()),
                         reader.SUPPORTED)

    def test_a_fetched_index_wins_but_does_not_erase_what_shipped(self):
        from winsteam import compat as reader

        home = self.tmp / "home"
        cache = self.tmp / "cache"
        self._write_index(home / "patches" / reader.CACHE_NAME, {
            "old-build": {"status": "incompatible", "fingerprint": "a" * 64},
            "shared": {"status": "incompatible", "fingerprint": "b" * 64},
        })
        self._write_index(cache / reader.CACHE_NAME, {
            "shared": {"status": "supported", "fingerprint": "c" * 64},
            "new-build": {"status": "supported", "fingerprint": "d" * 64},
        })
        self._use(home, cache)

        index = reader.load_index()

        self.assertEqual(reader.status(index, "shared"), reader.SUPPORTED)
        self.assertEqual(reader.status(index, "old-build"), reader.INCOMPATIBLE)
        self.assertEqual(reader.status(index, "new-build"), reader.SUPPORTED)

    def test_an_index_from_another_schema_is_ignored_rather_than_misread(self):
        from winsteam import compat as reader

        home = self.tmp / "home"
        self._write_index(home / "patches" / reader.CACHE_NAME,
                          {"a-build": {"status": "supported"}}, schema=99)
        self._use(home)

        self.assertEqual(reader.load_index(), {})

    def test_an_unreadable_index_leaves_every_build_unknown(self):
        from winsteam import compat as reader

        home = self.tmp / "home"
        (home / "patches").mkdir(parents=True)
        (home / "patches" / reader.CACHE_NAME).write_text("{not json")
        self._use(home)

        index = reader.load_index()

        self.assertEqual(reader.status(index, "anything"), reader.UNKNOWN)
        self.assertEqual(reader.whitelist(index), [])

    def test_the_whitelist_holds_only_supported_builds_newest_first(self):
        # The whitelist is what the dropdowns offer, so it must exclude
        # everything not measured supported and order by the recorded build
        # epoch: tags do not sort chronologically (".beta10" predates ".1").
        from winsteam import compat as reader

        index = {"newest": {"status": "supported", "epoch": 300},
                 "broken": {"status": "incompatible", "epoch": 400},
                 "older": {"status": "supported", "epoch": 100},
                 "middle": {"status": "supported", "epoch": 200},
                 "unlabelled": {}}

        self.assertEqual(reader.whitelist(index),
                         ["newest", "middle", "older"])

    def test_an_entry_without_an_epoch_sorts_last_rather_than_crashing(self):
        # Entries written before epochs existed (or by hand) still list; they
        # just cannot claim to be newest.
        from winsteam import compat as reader

        index = {"dated": {"status": "supported", "epoch": 5},
                 "undated": {"status": "supported"},
                 "corrupt": {"status": "supported", "epoch": "not-a-number"}}

        self.assertEqual(reader.whitelist(index)[0], "dated")
        self.assertEqual(sorted(reader.whitelist(index)),
                         ["corrupt", "dated", "undated"])

    def test_nothing_is_fetched_unless_this_install_was_told_where(self):
        from winsteam import compat as reader

        self._use(self.tmp / "home")

        self.assertFalse(reader.refresh())

    @unittest.skipUnless(shutil.which("curl"), "curl is not installed")
    def test_a_fetched_index_replaces_the_cache_only_when_it_parses(self):
        from winsteam import compat as reader

        home = self.tmp / "home"
        cache = self.tmp / "cache"
        cache.mkdir(parents=True)
        good = self.tmp / "good.json"
        self._write_index(good, {"fetched": {"status": "supported",
                                             "fingerprint": "e" * 64}})
        self._use(home, cache)
        with patch.dict(os.environ,
                        {"WINSTEAM_COMPAT_INDEX_URL": good.as_uri()}):
            self.assertTrue(reader.refresh())
        self.assertEqual(reader.status(reader.load_index(), "fetched"),
                         reader.SUPPORTED)

        junk = self.tmp / "junk.json"
        junk.write_text("<html>not an index</html>")
        with patch.dict(os.environ,
                        {"WINSTEAM_COMPAT_INDEX_URL": junk.as_uri()}):
            self.assertFalse(reader.refresh())

        # The working index survived the bad fetch.
        self.assertEqual(reader.status(reader.load_index(), "fetched"),
                         reader.SUPPORTED)


class PatchModuleTests(unittest.TestCase):
    """The shell module refuses on anything short of a match."""

    def _run(self, mode, target):
        return subprocess.run(
            ["sh", str(ROOT / "patches" / "30-wine-cross-gpu-cef.sh"), mode,
             str(target)], capture_output=True, text=True, cwd=ROOT)

    def test_a_build_that_cannot_be_fingerprinted_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run("apply", tmp)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not one the bundled payload fits", result.stderr)

    def test_a_missing_fingerprint_reader_refuses_rather_than_patches_blind(self):
        # Swapping the libraries in on the assumption that a build is fine is
        # the one outcome worse than refusing a good one. Run from a copy of
        # the module with no python beside it and no WINSTEAM_HOME to find any.
        with tempfile.TemporaryDirectory() as tmp:
            elsewhere = Path(tmp) / "elsewhere" / "patches"
            elsewhere.mkdir(parents=True)
            shutil.copy2(ROOT / "patches" / "30-wine-cross-gpu-cef.sh",
                         elsewhere)
            (elsewhere / "supported-tag").write_text("some-build\n")
            tool = make_tree(Path(tmp) / "build")

            result = subprocess.run(
                ["sh", str(elsewhere / "30-wine-cross-gpu-cef.sh"), "apply",
                 str(tool)],
                capture_output=True, text=True,
                env={"PATH": os.environ.get("PATH", ""),
                     "WINSTEAM_HOME": str(Path(tmp) / "nowhere")})

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing to patch blind", result.stderr)

    def test_the_refusal_names_the_build_and_what_the_payload_wants(self):
        with tempfile.TemporaryDirectory() as tmp:
            tool = make_tree(Path(tmp) / "build",
                             version="cachyos-wineland-11.0-99999999-slr")
            result = self._run("apply", tool)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cachyos-wineland-11.0-99999999-slr", result.stderr)
        self.assertIn(
            (ROOT / "patches" / "supported-tag").read_text().strip(),
            result.stderr)


if __name__ == "__main__":
    unittest.main()
