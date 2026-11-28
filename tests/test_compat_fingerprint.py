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
import hashlib
import json
import os
import re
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


# What patches/10-proton-native-steam.sh leaves in a proton script, plus the
# D7VK switch module 40 requires: a proton WinSteam's required patches fit.
PATCHED_PROTON = (
    '#!/usr/bin/env python3\n'
    'log("PROTON_NATIVE_STEAM: bypassing builtin steam.exe stub")\n'
    'if "d7vkddraw" in compat_config: pass\n')
# Stock upstream today: it knows PROTON_NATIVE_STEAM, but has none of the
# lines the module-10 patch hooks, so the patch cannot apply to it.
UNPATCHABLE_PROTON = (
    '#!/usr/bin/env python3\n'
    'if os.environ.get("PROTON_NATIVE_STEAM", "0") == "1": pass\n'
    'if "d7vkddraw" in compat_config: pass\n')


def shipped_d7vk_commit():
    return compat._provenance(ROOT / "patches")["D7VK_BASE_COMMIT"]


def make_tree(where, *, syscalls=None, win32u_exports=None, ntdll_exports=None,
              driver_imports=None, filler=b"", version="testing-1.0",
              proton=PATCHED_PROTON, d7vk=None):
    """A Proton tree with only the files the measurements read: the four a
    fingerprint needs, and the proton script and D7VK stamp works() needs.
    By default the required patches fit it; pass proton=/d7vk= to break
    that, or proton=None for a tree that is not a Proton build at all."""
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
    if proton is not None:
        (tool / "proton").write_text(proton)
        stamp = tool / "files" / "lib" / "wine" / "d7vk" / "version"
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(f" {d7vk or shipped_d7vk_commit()} extras/d7vk (test)\n")
    return tool


def make_native(tool):
    """Turn a tree into one whose own winewayland identifies the compositor
    GPU: the string upstream 915c504286 compiled into the real library."""
    library = Path(tool) / compat.UNIX_DIR / "winewayland.so"
    library.write_bytes(library.read_bytes() + b"\0"
                        + compat.NATIVE_CROSS_GPU_MARKER + b"\n\0")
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

    def _record(self, tool, release="testing-1.0"):
        (self.patches / "compat-fingerprint").write_text(
            f"# comment\n{compat.fingerprint(tool)}  {release}  # measured\n")

    def test_the_release_the_surface_was_recorded_for_is_accepted(self):
        tool = make_tree(self.tmp / "a")
        self._record(tool)
        again = make_tree(self.tmp / "another-directory-name")

        fits, why = compat.check(again, self.patches)

        self.assertTrue(fits, why)

    def test_another_release_measuring_the_same_surface_is_refused(self):
        # wineland-11.0-20261119 and 20261124: one fingerprint, 33 Wine
        # commits apart. The payload of the one in the other took 12 GB of
        # memory a second and the Steam client never drew a window.
        tool = make_tree(self.tmp / "a")
        self._record(tool)
        sibling = make_tree(self.tmp / "b", version="a-different-tag")
        self.assertEqual(compat.fingerprint(tool), compat.fingerprint(sibling))

        fits, why = compat.check(sibling, self.patches)

        self.assertFalse(fits)
        self.assertIn("fingerprint matches", why)
        self.assertIn("the Wine source of testing-1.0", why)
        self.assertIn("this is a-different-tag", why)

    def test_a_second_release_fits_once_it_is_listed_by_name(self):
        tool = make_tree(self.tmp / "a")
        sibling = make_tree(self.tmp / "b", version="a-different-tag")
        (self.patches / "compat-fingerprint").write_text(
            f"{compat.fingerprint(tool)}  testing-1.0\n"
            f"{compat.fingerprint(tool)}  a-different-tag\n")

        self.assertTrue(compat.check(sibling, self.patches)[0])
        self.assertTrue(compat.check(tool, self.patches)[0])
        self.assertEqual(compat.expected_fingerprints(self.patches),
                         [compat.fingerprint(tool)])

    def test_a_line_without_a_release_means_the_one_the_payload_was_built_against(self):
        tool = make_tree(self.tmp / "a")
        sibling = make_tree(self.tmp / "b", version="a-different-tag")
        (self.patches / "compat-fingerprint").write_text(
            f"{compat.fingerprint(tool)}  # no release beside it\n")
        payload = self.patches / "data" / "wine-cross-gpu-cef"
        payload.mkdir(parents=True)
        (payload / "built-against").write_text("testing-1.0\n")

        self.assertTrue(compat.check(tool, self.patches)[0])
        self.assertFalse(compat.check(sibling, self.patches)[0])

    def test_with_no_release_recorded_anywhere_nothing_fits(self):
        tool = make_tree(self.tmp / "a")
        (self.patches / "compat-fingerprint").write_text(
            f"{compat.fingerprint(tool)}\n")

        fits, why = compat.check(tool, self.patches)

        self.assertFalse(fits)
        self.assertIn("another release", why)

    def test_a_build_that_does_not_say_which_release_it_is_is_refused(self):
        tool = make_tree(self.tmp / "a")
        self._record(tool)
        (tool / "version").write_text("1700000000\n")

        fits, why = compat.check(tool, self.patches)

        self.assertFalse(fits)
        self.assertIn("a build without a name", why)
        self.assertFalse(compat.payload_fits(
            tool, self.patches,
            compat.component_digests(compat.components(tool))))

    def test_the_index_entry_follows_the_same_rule(self):
        tool = make_tree(self.tmp / "a")
        self._record(tool)
        sibling = make_tree(self.tmp / "b", version="a-different-tag")
        native = make_native(make_tree(self.tmp / "c", version="native-tag"))
        for name in ("data/d7vk-steam-overlay", ):
            (self.patches / name).mkdir(parents=True)
        shutil.copy2(ROOT / "patches" / "data" / "d7vk-steam-overlay" / "provenance",
                     self.patches / "data" / "d7vk-steam-overlay" / "provenance")
        shutil.copy2(ROOT / "patches" / "data" / "wineland-local-proton.patch",
                     self.patches / "data" / "wineland-local-proton.patch")

        def entry(tree):
            return compat.index_entry(
                self.patches, compat.component_digests(compat.components(tree)),
                0, tree)

        self.assertIs(entry(tool)["cef_gpu"], True)
        self.assertIs(entry(sibling)["cef_gpu"], False)
        # Not the payload's doing: this one draws across GPUs by itself.
        self.assertIs(entry(native)["cef_gpu"], True)
        self.assertEqual(entry(sibling)["status"], "supported")

    def test_the_index_entry_type_is_what_an_entry_holds(self):
        # IndexEntry is the shape read_index hands out and index_entry
        # writes: the same keys, each with the type written.
        import typing

        entry = compat.index_entry(self.patches, {"fingerprint": "f" * 64}, 7)
        hints = typing.get_type_hints(compat.IndexEntry)

        self.assertEqual(sorted(hints), sorted(entry))
        for key, value in entry.items():
            with self.subTest(key=key):
                self.assertIsInstance(value, hints[key])
        self.assertEqual(typing.get_type_hints(compat.read_index)["return"],
                         dict[str, compat.IndexEntry])

    def test_the_patch_set_name_changes_with_the_release_beside_a_fingerprint(self):
        tool = make_tree(self.tmp / "a")
        for name in ("data/d7vk-steam-overlay", ):
            (self.patches / name).mkdir(parents=True)
        shutil.copy2(ROOT / "patches" / "data" / "d7vk-steam-overlay" / "provenance",
                     self.patches / "data" / "d7vk-steam-overlay" / "provenance")
        shutil.copy2(ROOT / "patches" / "data" / "wineland-local-proton.patch",
                     self.patches / "data" / "wineland-local-proton.patch")
        self._record(tool, "one-release")
        first = compat.patchset(self.patches)
        self._record(tool, "another-release")

        self.assertNotEqual(compat.patchset(self.patches), first)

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
                        "index-add", "index-status", "index-whitelist",
                        "index-patchset", "index-refresh", "index-info"):
            with self.subTest(command=command):
                self.assertIn(command, err)

    def test_a_command_missing_its_arguments_says_so(self):
        code, _out, err = self._main("fingerprint")

        self.assertEqual(code, 2)
        self.assertIn("needs more arguments", err)

    def test_a_truncated_library_gives_no_verdict(self):
        """Exit 2 is "could not be measured" to the patch module; exit 1
        would read as "measured, and the payload does not fit"."""
        for name, stub in (("header cut after the magic", b"\x7fELF"),
                           ("header cut before the section table",
                            b"\x7fELF\x02\x01" + bytes(26))):
            with self.subTest(name):
                tool = make_tree(self.tmp / name.replace(" ", "-"))
                library = tool / compat.UNIX_DIR / "winex11.so"
                library.write_bytes(stub)

                code, _out, err = self._main("check", str(tool))

                self.assertEqual(code, 2)
                self.assertIn(f"malformed ELF file {library}", err)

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

    def test_index_add_names_the_patches_it_measured_against(self):
        tool = make_tree(self.tmp / "build")
        index = self.tmp / "index.json"

        self._main("index-add", str(index), "a-tag", str(tool))

        self.assertEqual(json.loads(index.read_text())["patchset"],
                         compat.patchset(ROOT / "patches"))

    def test_index_add_drops_what_was_measured_against_other_patches(self):
        # An entry is a measurement, and it was taken with the patches the
        # file names. Under another name it would be a claim nobody checked.
        tool = make_tree(self.tmp / "build")
        index = self.tmp / "index.json"
        index.write_text(json.dumps({
            "schema": compat.SCHEMA, "patchset": "0" * 16,
            "builds": {"measured-before": {"status": "supported",
                                           "fingerprint": "f" * 64}},
        }))

        code, _out, err = self._main("index-add", str(index), "a-new-tag",
                                     str(tool))

        self.assertEqual(code, 0)
        document = json.loads(index.read_text())
        self.assertEqual(set(document["builds"]), {"a-new-tag"})
        self.assertEqual(document["patchset"],
                         compat.patchset(ROOT / "patches"))
        self.assertIn("measured-before", err)

    def test_index_add_keeps_entries_measured_against_the_same_patches(self):
        tool = make_tree(self.tmp / "build")
        index = self.tmp / "index.json"
        self._main("index-add", str(index), "first-tag", str(tool))

        _code, _out, err = self._main("index-add", str(index), "second-tag",
                                      str(tool))

        self.assertEqual(set(json.loads(index.read_text())["builds"]),
                         {"first-tag", "second-tag"})
        self.assertNotIn("dropped", err)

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


class SameSurfaceOtherReleaseTests(unittest.TestCase):
    """Module 30 and index-add, end to end, on two builds that measure the
    same and are different releases. The real reader and the real module run
    from a copy beside a small payload of their own."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.home = self.tmp / "home"
        patches = self.home / "patches"
        payload = patches / "data" / "wine-cross-gpu-cef"
        payload.mkdir(parents=True)
        shutil.copy2(ROOT / "winsteam_compat.py", self.home)
        shutil.copy2(ROOT / "patches" / "30-wine-cross-gpu-cef.sh", patches)
        (patches / "data" / "d7vk-steam-overlay").mkdir()
        shutil.copy2(ROOT / "patches" / "data" / "d7vk-steam-overlay"
                     / "provenance", patches / "data" / "d7vk-steam-overlay")
        shutil.copy2(ROOT / "patches" / "data" / "wineland-local-proton.patch",
                     patches / "data")
        self.built_for = make_tree(self.tmp / "a", version="release-a")
        self.sibling = make_tree(self.tmp / "b", version="release-b")
        self.native = make_native(make_tree(self.tmp / "c", version="release-c"))
        (patches / "compat-fingerprint").write_text(
            f"{compat.fingerprint(self.built_for)}  release-a\n")
        (payload / "built-against").write_text("release-a\n")
        self.payload = {
            "win32u.so": build_elf_so(
                defined=WIN32U_EXPORTS + ["the_payloads_own"],
                undefined=["NtClose", "memcpy"]),
            "winewayland.so": build_elf_so(
                defined=["wayland_init", "the_payloads_own"],
                undefined=["client_surface_present"])}
        sums = {}
        for name, data in self.payload.items():
            (payload / name).write_bytes(data)
            sums[name] = hashlib.sha256(data).hexdigest()
        (payload / "provenance").write_text(
            f"WIN32U_SHA256={sums['win32u.so']}\n"
            f"WINEWAYLAND_SHA256={sums['winewayland.so']}\n")

    def _module(self, mode, tool):
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("WINSTEAM_")}
        return subprocess.run(
            ["sh", str(self.home / "patches" / "30-wine-cross-gpu-cef.sh"),
             mode, str(tool)],
            capture_output=True, text=True, env=environment, timeout=60)

    def _installed(self, tool):
        unix = Path(tool) / compat.UNIX_DIR
        return all((unix / name).read_bytes() == data
                   for name, data in self.payload.items())

    def test_the_three_builds_measure_the_same(self):
        self.assertEqual(len({compat.fingerprint(tool) for tool in (
            self.built_for, self.sibling, self.native)}), 1)

    def test_the_release_it_was_built_for_gets_the_payload(self):
        result = self._module("apply", self.built_for)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("installed the cross-GPU presentation libraries "
                      "(built for release-a)", result.stdout)
        self.assertTrue(self._installed(self.built_for))
        self.assertEqual(self._module("check", self.built_for).returncode, 0)
        self.assertEqual(self._module("active", self.built_for).returncode, 0)

    def test_another_release_with_the_same_surface_is_skipped(self):
        result = self._module("apply", self.sibling)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("skipped: cross-GPU CEF payload does not fit release-b",
                      result.stdout)
        self.assertIn("the Wine source of release-a", result.stdout)
        self.assertFalse(self._installed(self.sibling))
        self.assertEqual(self._module("check", self.sibling).returncode, 0)
        self.assertEqual(self._module("active", self.sibling).returncode, 1)
        self.assertEqual(self._module("usable", self.sibling).returncode, 1)

    def test_one_that_draws_by_itself_is_told_the_payload_is_not_for_it(self):
        result = self._module("apply", self.native)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("not installed: the cross-GPU CEF payload was not "
                      "built for release-c", result.stdout)
        self.assertFalse(self._installed(self.native))
        self.assertEqual(self._module("usable", self.native).returncode, 0)
        self.assertEqual(self._module("active", self.native).returncode, 1)

    def test_the_payload_already_in_another_release_is_an_error(self):
        # Where the rule before this one put it: wineland-11.0-20261119.
        unix = self.sibling / compat.UNIX_DIR
        for name, data in self.payload.items():
            shutil.copy2(unix / name, unix / (name + ".winsteam-orig"))
            (unix / name).write_bytes(data)

        for mode in ("check", "apply"):
            with self.subTest(mode=mode):
                result = self._module(mode, self.sibling)

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("installed in a build it does not fit",
                              result.stderr)
                self.assertIn("release-b", result.stderr)
                self.assertIn("reinstall this Proton build", result.stderr)

    def _leave_an_earlier_payload_in(self, tool, only=None):
        """What the module 30 of an earlier WinSteam left in a build its
        payload was built for: its own two libraries installed, the build's
        kept beside them. Returns the build's own bytes."""
        unix = Path(tool) / compat.UNIX_DIR
        earlier = {
            "win32u.so": build_elf_so(
                defined=WIN32U_EXPORTS + ["an_earlier_payloads_own"],
                undefined=["NtClose", "memcpy"]),
            "winewayland.so": build_elf_so(
                defined=["wayland_init", "an_earlier_payloads_own"],
                undefined=["client_surface_present"])}
        own = {}
        for name, data in earlier.items():
            own[name] = (unix / name).read_bytes()
            shutil.copy2(unix / name, unix / (name + ".winsteam-orig"))
            if only in (None, name):
                (unix / name).write_bytes(data)
        return own

    def _libraries(self, tool):
        unix = Path(tool) / compat.UNIX_DIR
        return {name: (unix / name).read_bytes() for name in self.payload}

    def test_an_earlier_payload_left_in_a_build_fails_the_check(self):
        # The payload moved on to a newer release; this build still holds the
        # one an earlier WinSteam installed.
        self._leave_an_earlier_payload_in(self.sibling)
        before = self._libraries(self.sibling)

        result = self._module("check", self.sibling)

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("an earlier cross-GPU CEF payload is still installed "
                      "in release-b", result.stderr)
        self.assertIn("was built for release-a", result.stderr)
        self.assertEqual(self._libraries(self.sibling), before,
                         "a check changes nothing")
        self.assertEqual(self._module("active", self.sibling).returncode, 1)

    def test_applying_puts_the_builds_own_libraries_back(self):
        own = self._leave_an_earlier_payload_in(self.sibling)

        result = self._module("apply", self.sibling)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("removed an earlier cross-GPU CEF payload from "
                      "release-b", result.stdout)
        self.assertIn("skipped: cross-GPU CEF payload does not fit release-b",
                      result.stdout)
        self.assertEqual(self._libraries(self.sibling), own)
        unix = self.sibling / compat.UNIX_DIR
        for name, data in own.items():
            self.assertEqual((unix / (name + ".winsteam-orig")).read_bytes(),
                             data, "the copies stay")
            self.assertFalse((unix / (name + ".winsteam-new")).exists())
        self.assertEqual(self._module("check", self.sibling).returncode, 0)
        again = self._module("apply", self.sibling)
        self.assertNotIn("removed", again.stdout)

    def test_one_replaced_library_is_enough(self):
        for name in self.payload:
            with self.subTest(replaced=name):
                tool = make_tree(self.tmp / ("one-" + name),
                                 version="release-b")
                own = self._leave_an_earlier_payload_in(tool, only=name)

                self.assertEqual(self._module("check", tool).returncode, 1)
                result = self._module("apply", tool)

                self.assertIn("removed an earlier", result.stdout)
                self.assertEqual(self._libraries(tool), own)

    def test_what_the_build_can_do_is_read_after_its_own_library_is_back(self):
        # The earlier payload here carries no marker; the build's own
        # winewayland does. Asked before the libraries went back, the answer
        # would be the software one.
        self._leave_an_earlier_payload_in(self.native)
        self.assertEqual(self._module("usable", self.native).returncode, 1)

        result = self._module("apply", self.native)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("removed an earlier", result.stdout)
        self.assertIn("not installed: the cross-GPU CEF payload was not "
                      "built for release-c", result.stdout)
        self.assertEqual(self._module("usable", self.native).returncode, 0)

    def test_a_build_with_its_own_libraries_and_the_copies_is_left_alone(self):
        # A build whose payload was taken out again by hand: the copies are
        # still beside libraries that are the build's own.
        own = self._leave_an_earlier_payload_in(self.sibling, only="neither")

        self.assertEqual(self._module("check", self.sibling).returncode, 0)
        result = self._module("apply", self.sibling)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("removed", result.stdout)
        self.assertEqual(self._libraries(self.sibling), own)

    def test_other_libraries_with_no_copy_kept_are_not_touched(self):
        # Nothing says what the build's own were, so nothing is put back.
        self._leave_an_earlier_payload_in(self.sibling)
        unix = self.sibling / compat.UNIX_DIR
        for name in self.payload:
            (unix / (name + ".winsteam-orig")).unlink()
        before = self._libraries(self.sibling)

        result = self._module("apply", self.sibling)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("removed", result.stdout)
        self.assertEqual(self._libraries(self.sibling), before)

    def test_the_release_it_was_built_for_gets_this_payload_over_an_earlier_one(self):
        # The payload was rebuilt for the same release: the build is not
        # stripped, it is brought up to date, and its own copies stay its own.
        own = self._leave_an_earlier_payload_in(self.built_for)

        self.assertEqual(self._module("check", self.built_for).returncode, 1)
        result = self._module("apply", self.built_for)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("removed", result.stdout)
        self.assertTrue(self._installed(self.built_for))
        unix = self.built_for / compat.UNIX_DIR
        for name, data in own.items():
            self.assertEqual((unix / (name + ".winsteam-orig")).read_bytes(),
                             data)

    @unittest.skipIf(os.geteuid() == 0, "root writes into a read-only directory")
    def test_libraries_that_cannot_be_put_back_are_an_error(self):
        self._leave_an_earlier_payload_in(self.sibling)
        before = self._libraries(self.sibling)
        unix = self.sibling / compat.UNIX_DIR
        unix.chmod(0o555)
        self.addCleanup(unix.chmod, 0o755)

        result = self._module("apply", self.sibling)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not put the build's own Wine libraries back",
                      result.stderr)
        self.assertIn("reinstall this Proton build", result.stderr)
        self.assertEqual(self._libraries(self.sibling), before)

    @unittest.skipIf(os.geteuid() == 0, "root reads a file without permissions")
    def test_a_restore_that_stops_halfway_leaves_nothing_half_written(self):
        # The first library's copy can be read and the second one's cannot.
        self._leave_an_earlier_payload_in(self.sibling)
        before = self._libraries(self.sibling)
        unix = self.sibling / compat.UNIX_DIR
        unreadable = unix / "winewayland.so.winsteam-orig"
        unreadable.chmod(0)
        self.addCleanup(unreadable.chmod, 0o644)

        result = self._module("apply", self.sibling)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not put the build's own Wine libraries back",
                      result.stderr)
        self.assertEqual(sorted(path.name for path in unix.iterdir()
                                if path.name.endswith(".winsteam-new")), [])
        self.assertEqual(self._libraries(self.sibling), before)

    def test_a_nameless_build_does_not_fit_a_line_that_names_no_release(self):
        patches = self.home / "patches"
        (patches / "compat-fingerprint").write_text(
            f"{compat.fingerprint(self.built_for)}\n")
        (patches / "data" / "wine-cross-gpu-cef" / "built-against").unlink()
        (self.built_for / "version").write_text("1700000000\n")
        digests = compat.component_digests(compat.components(self.built_for))

        self.assertFalse(compat.check(self.built_for, patches)[0])
        self.assertFalse(compat.payload_fits(self.built_for, patches, digests))

    def test_index_add_says_which_of_the_three_it_is(self):
        said = {}
        for tool in (self.built_for, self.sibling, self.native):
            tag = compat.build_tag(tool)
            result = subprocess.run(
                [sys.executable, str(self.home / "winsteam_compat.py"),
                 "index-add", str(self.tmp / "index.json"), tag, str(tool)],
                capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            said[tag] = result.stdout.strip()
        entries = json.loads((self.tmp / "index.json").read_text())["builds"]

        self.assertEqual(said["release-a"],
                         "release-a: supported; cross-GPU CEF payload fits")
        self.assertEqual(said["release-b"], "release-b: supported; cross-GPU "
                                            "CEF payload does not fit")
        self.assertEqual(
            said["release-c"], "release-c: supported; cross-GPU CEF payload "
            "was not built for it (the build draws by itself)")
        self.assertEqual({tag: entry["cef_gpu"]
                          for tag, entry in entries.items()},
                         {"release-a": True, "release-b": False,
                          "release-c": True})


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

    def test_the_shipped_whitelist_offers_a_build(self):
        # The newest whitelisted build is what a fresh setup installs, and
        # nothing else names one: an empty whitelist installs nothing.
        index = json.loads((ROOT / "patches" / "compat-index.json").read_text())

        offered = compat.whitelisted(index["builds"])

        self.assertTrue(offered)
        self.assertGreater(index["builds"][offered[0]]["epoch"], 0)

    def test_the_build_the_cef_payload_was_made_for_is_recorded_as_fitting(self):
        # A separate question from the whitelist since 0.2.0: the payload's
        # own build still measures as fitting it, whether or not WinSteam's
        # required patches still fit that build.
        index = json.loads((ROOT / "patches" / "compat-index.json").read_text())
        tag = (ROOT / "patches" / "data" / "wine-cross-gpu-cef" /
               "built-against").read_text().strip()

        entry = index["builds"].get(tag)

        self.assertIsNotNone(entry, f"{tag} is not in the index")
        self.assertEqual(index["payload_built_against"], tag)
        self.assertIs(entry["cef_gpu"], True)
        self.assertEqual(entry["fingerprint"],
                         compat.expected_fingerprints(ROOT / "patches")[0])
        # By name as well as by measurement: that is the rule.
        self.assertIn((entry["fingerprint"], tag),
                      compat.fitted_builds(ROOT / "patches"))

    # Builds measured to accelerate the client UI on a GPU that is not driving
    # the display with nothing replaced (WINSTEAM_CEF_FORCE_GPU=1, a window
    # capture, the GPU process on the render GPU). A tag is added here when
    # that was done for it, never because its tree carries the marker.
    NATIVE_CEF_GPU = {"wineland-11.0-20261124"}
    # Builds whose cef_gpu is true because their winewayland carries the
    # marker, without the measurement the set above asks for.
    # wineland-11.0-20261119 measures the fingerprint of 20261124 and is not
    # that release, so the payload does not go into it. Its client was
    # started with the interface on a GPU on 2026-11-27, on its own two
    # libraries: on the GPU the desktop is shown on it ran 50 s with the
    # compositor at a median 6 %; forced onto the other GPU it presented
    # from there and cost the compositor what 20261124's own libraries cost
    # (2272 % in the second the watchdog stopped it), so there is no window
    # capture and it stays out of the set above.
    MARKER_ONLY_CEF_GPU = {"wineland-11.0-20261119"}

    def test_cef_gpu_agrees_with_what_was_measured(self):
        # True for a build the payload fits (a recorded fingerprint and the
        # release it was recorded for), for one measured to do without it,
        # and for one named above as carrying the marker unmeasured. Nothing
        # else, and nothing unnamed.
        index = json.loads((ROOT / "patches" / "compat-index.json").read_text())
        fitted = compat.fitted_builds(ROOT / "patches")

        for tag, entry in index["builds"].items():
            with self.subTest(tag=tag):
                self.assertIs(entry["cef_gpu"],
                              (entry["fingerprint"], tag) in fitted
                              or tag in self.NATIVE_CEF_GPU
                              or tag in self.MARKER_ONLY_CEF_GPU)

    def test_the_same_fingerprint_under_another_name_is_not_the_payloads(self):
        # The shipped index holds the case itself.
        index = json.loads((ROOT / "patches" / "compat-index.json").read_text())
        built = index["payload_built_against"]
        same = [tag for tag, entry in index["builds"].items()
                if entry["fingerprint"] == index["builds"][built]["fingerprint"]]

        self.assertIn("wineland-11.0-20261119", same)
        self.assertEqual([release for _, release
                          in compat.fitted_builds(ROOT / "patches")], [built])
        self.assertEqual(
            (ROOT / "patches" / "data" / "wine-cross-gpu-cef"
             / "built-against").read_text().strip(), built)

    def test_the_patch_module_looks_for_the_same_marker(self):
        # Two spellings, one in python and one in sh, because the module has
        # to answer on every client start without starting python.
        module = (ROOT / "patches" / "30-wine-cross-gpu-cef.sh").read_text()

        self.assertIn(
            f"NATIVE_MARKER='{compat.NATIVE_CROSS_GPU_MARKER.decode()}'",
            module)

    def test_the_payload_is_told_from_a_native_build_by_its_bytes(self):
        # The payload is built from the release's own source, so it carries
        # the marker a native build has. "Installed" is therefore a byte
        # comparison (`active`, cef_payload_active), never the marker.
        payload = ROOT / "patches" / "data" / "wine-cross-gpu-cef"

        self.assertIn(compat.NATIVE_CROSS_GPU_MARKER,
                      (payload / "winewayland.so").read_bytes())
        for name in compat.REPLACED:
            self.assertIn(b"presented across devices through host memory"
                          if name == "win32u.so" else b"wl_shm",
                          (payload / name).read_bytes())

    def test_the_payload_ships_its_source_and_how_it_was_built(self):
        patches = ROOT / "patches"
        provenance = (patches / "data" / "wine-cross-gpu-cef"
                      / "provenance").read_text()
        values = dict(line.split("=", 1) for line in provenance.splitlines()
                      if "=" in line and not line.startswith("#"))
        payload = patches / "data" / "wine-cross-gpu-cef"
        module = (patches / "30-wine-cross-gpu-cef.sh").read_text()

        for name, key in (("win32u.so", "WIN32U_SHA256"),
                          ("winewayland.so", "WINEWAYLAND_SHA256")):
            digest = hashlib.sha256((payload / name).read_bytes()).hexdigest()
            self.assertEqual(values[key], digest)
            # Recorded once: the module reads the provenance and holds no
            # checksum of its own to drift from it.
            self.assertIn(f"provenance_value {key}", module)
        self.assertIsNone(re.search(r"\b[0-9a-f]{64}\b", module))
        listed = values["WINE_PATCHES"].strip("'").split()
        self.assertTrue(listed)
        for relative in listed:
            self.assertTrue((patches / relative).is_file(), relative)
        self.assertEqual(
            sorted(str(p.relative_to(patches)) for p in
                   (patches / "source").glob("wine-cross-gpu-host-memory-*.patch")),
            sorted(listed))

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

        # The synthetic tree takes WinSteam's required patches, so it is
        # whitelisted -- and it is not the build the CEF payload was made
        # for, so that capability is recorded as absent. What is under test
        # is that both verdicts survive the trip, separately.
        self.assertEqual(compat.status_of(entries, "a-measured-tag"),
                         "supported")
        self.assertIn("a-measured-tag", index_reader.whitelisted(entries))
        self.assertIs(compat.cef_gpu_of(entries, "a-measured-tag"),
                      False)

    def test_a_build_that_does_without_the_payload_is_recorded_as_capable(self):
        from winsteam import compat as index_reader

        with tempfile.TemporaryDirectory() as tmp:
            tool = make_native(make_tree(Path(tmp) / "build"))
            index = Path(tmp) / "compat-index.json"
            written = subprocess.run(
                [sys.executable, str(ROOT / "winsteam_compat.py"), "index-add",
                 str(index), "a-native-tag", str(tool)],
                capture_output=True, text=True, cwd=ROOT)
            self.assertEqual(written.returncode, 0, written.stderr)

            entries = index_reader.merge_indexes([index])

        # The payload still does not fit it, and that is said in words the
        # other two outcomes do not use.
        self.assertIn("payload was not built for it", written.stdout)
        self.assertIs(compat.cef_gpu_of(entries, "a-native-tag"), True)

    def test_a_build_the_required_patches_do_not_fit_stays_off_the_whitelist(self):
        from winsteam import compat as index_reader

        with tempfile.TemporaryDirectory() as tmp:
            index = Path(tmp) / "compat-index.json"
            for tag, extra in (("other-d7vk", {"d7vk": "0" * 40}),
                               ("unpatchable", {"proton": UNPATCHABLE_PROTON})):
                tool = make_tree(Path(tmp) / tag, **extra)
                written = subprocess.run(
                    [sys.executable, str(ROOT / "winsteam_compat.py"),
                     "index-add", str(index), tag, str(tool)],
                    capture_output=True, text=True, cwd=ROOT)
                self.assertEqual(written.returncode, 0, written.stderr)
            document = json.loads(index.read_text())
            entries = index_reader.merge_indexes([index])

        self.assertEqual(index_reader.whitelisted(entries), [])
        self.assertIn("D7VK", document["builds"]["other-d7vk"]["reason"])
        self.assertIn("does not apply",
                      document["builds"]["unpatchable"]["reason"])


class IndexReaderTests(unittest.TestCase):
    """The hint the dropdowns use, and the rule that it is only a hint."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        from winsteam.env import env

        self.env = env
        self.addCleanup(env.reload)

    def _use(self, home, cache=None, address=None):
        from winsteam.env import env

        patcher = patch.dict(os.environ, {
            "WINSTEAM_HOME": str(home),
            "WINSTEAM_CACHE": str(cache or (self.tmp / "cache")),
            # Somewhere with nothing behind it unless the test names one:
            # the fetched copy is read (it is not with the fetch off), and
            # nothing replaces it.
            "WINSTEAM_COMPAT_INDEX_URL":
                address or (self.tmp / "nothing-published.json").as_uri(),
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

        self.assertEqual(compat.status_of(index, reader.whitelisted(index)[0]),
                         "supported")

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

        self.assertEqual(compat.status_of(index, "shared"), "supported")
        self.assertEqual(compat.status_of(index, "old-build"), "incompatible")
        self.assertEqual(compat.status_of(index, "new-build"), "supported")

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

        self.assertEqual(compat.status_of(index, "anything"), "unknown")
        self.assertEqual(reader.whitelisted(index), [])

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

        self.assertEqual(reader.whitelisted(index),
                         ["newest", "middle", "older"])

    def test_an_entry_without_an_epoch_sorts_last_rather_than_crashing(self):
        # Entries written before epochs existed (or by hand) still list; they
        # just cannot claim to be newest.
        from winsteam import compat as reader

        index = {"dated": {"status": "supported", "epoch": 5},
                 "undated": {"status": "supported"},
                 "corrupt": {"status": "supported", "epoch": "not-a-number"}}

        self.assertEqual(reader.whitelisted(index)[0], "dated")
        self.assertEqual(sorted(reader.whitelisted(index)),
                         ["corrupt", "dated", "undated"])

    def _tool_with_libraries(self, payload_installed):
        payload = ROOT / "patches" / "data" / "wine-cross-gpu-cef"
        tool = self.tmp / "tool"
        unix = tool / compat.UNIX_DIR
        unix.mkdir(parents=True)
        for name in compat.REPLACED:
            (unix / name).write_bytes(
                (payload / name).read_bytes() if payload_installed
                else b"the release's own " + name.encode())
        return tool

    def test_the_payload_is_active_only_where_its_libraries_are_installed(self):
        from winsteam import compat as reader

        self._use(ROOT)

        self.assertTrue(reader.cef_payload_active(
            self._tool_with_libraries(payload_installed=True)))

    def test_a_build_with_its_own_libraries_has_no_active_payload(self):
        from winsteam import compat as reader

        self._use(ROOT)

        self.assertFalse(reader.cef_payload_active(
            self._tool_with_libraries(payload_installed=False)))
        self.assertFalse(reader.cef_payload_active(self.tmp / "no-such-tool"))

    def test_gpu_acceleration_is_usable_only_with_the_payload_or_a_waiver(self):
        from winsteam import compat as reader

        self._use(ROOT)
        tool = self._tool_with_libraries(payload_installed=False)

        with patch.dict(os.environ, {"WINSTEAM_CEF_FORCE_GPU": "0"}):
            self.assertFalse(reader.cef_gpu_usable(tool))
        with patch.dict(os.environ, {"WINSTEAM_CEF_FORCE_GPU": "1"}):
            self.assertTrue(reader.cef_gpu_usable(tool))

    def test_the_waiver_is_read_from_the_config_file_as_the_shell_reads_it(self):
        # winsteam-env.sh exports every WINSTEAM_* line of the config file;
        # a variable in the environment beats the file, and an empty one
        # counts as unset.
        from winsteam import compat as reader
        from winsteam import gpu
        from winsteam.env import env

        self._use(ROOT)
        tool = self._tool_with_libraries(payload_installed=False)
        config = self.tmp / "config"
        config.write_text("WINSTEAM_CEF_FORCE_GPU=1\n")
        for environment, forced in (({}, True),
                                    ({"WINSTEAM_CEF_FORCE_GPU": ""}, True),
                                    ({"WINSTEAM_CEF_FORCE_GPU": "0"}, False)):
            with (self.subTest(environment=environment),
                  patch.dict(os.environ, {"WINSTEAM_CONFIG": str(config),
                                          # This build, not one a Steam
                                          # root on the machine holds.
                                          "WINSTEAM_COMPAT_DIR": str(tool.parent),
                                          "WINSTEAM_TOOL": tool.name,
                                          **environment}),
                  patch.object(gpu, "drives_display", return_value=False),
                  patch.object(gpu, "resolve", return_value=object()),
                  patch.object(gpu, "pinned_elsewhere", return_value=False)):
                if not environment:
                    os.environ.pop("WINSTEAM_CEF_FORCE_GPU", None)
                env.reload()
                self.assertIs(reader.cef_gpu_usable(tool), forced)
                self.assertIs(reader.cef_cross_gpu("0000:01:00.0"), not forced)
        env.reload()

    def test_gpu_acceleration_is_usable_on_a_build_that_needs_no_payload(self):
        from winsteam import compat as reader

        self._use(ROOT)
        tool = make_native(self._tool_with_libraries(payload_installed=False))

        with patch.dict(os.environ, {"WINSTEAM_CEF_FORCE_GPU": "0"}):
            self.assertFalse(reader.cef_payload_active(tool))
            self.assertTrue(reader.cef_gpu_usable(tool))

    def test_big_picture_has_no_rule_of_its_own(self):
        # The Python spelling of the rule went with the shell one.
        from winsteam import compat as reader

        self.assertFalse(hasattr(reader, "cef_big_picture_software"))

    def test_the_interface_gpu_is_named_only_while_acceleration_holds(self):
        from winsteam import compat as reader

        def interface(config, usable=True, cross=False):
            with (patch.object(reader, "cef_gpu_usable", return_value=usable),
                  patch.object(reader, "cef_cross_gpu",
                               return_value=cross) as crossing):
                answer = reader.cef_interface_gpu(config)
            return answer, crossing

        on = {"WINSTEAM_CEF_MODE": "gpu", "WINSTEAM_CEF_GPU": " 0000:01:00.0 "}
        answer, crossing = interface(on)
        self.assertEqual(answer, "0000:01:00.0")
        crossing.assert_called_once_with("0000:01:00.0")

        self.assertEqual(interface(on, usable=False)[0], "")
        self.assertEqual(interface(on, cross=True)[0], "")
        # Not configured: nothing is asked, least of all the compositor.
        for config in ({}, {"WINSTEAM_CEF_MODE": "software",
                            "WINSTEAM_CEF_GPU": "0000:01:00.0"}):
            answer, crossing = interface(config)
            self.assertEqual(answer, "")
            crossing.assert_not_called()
        self.assertEqual(interface({"WINSTEAM_CEF_MODE": "gpu"})[0], "")

    def test_an_interface_gpu_off_the_display_drops_acceleration(self):
        from winsteam import compat as reader
        from winsteam import gpu

        def reason(on_display, pinned=False, selector="0000:01:00.0",
                   payload=False):
            with (patch.object(gpu, "drives_display", return_value=on_display),
                  patch.object(gpu, "resolve", return_value=object()),
                  patch.object(gpu, "pinned_elsewhere", return_value=pinned),
                  patch.object(reader, "cef_payload_active",
                               return_value=payload)):
                return reader.cef_cross_gpu_state(selector)

        with patch.dict(os.environ, {"WINSTEAM_CEF_FORCE_GPU": "0"}):
            self.assertEqual(reason(False), reader.OFF_DISPLAY)
            self.assertEqual(reason(True), "")
            # Only when it is known: "cannot be told" drops nothing.
            self.assertEqual(reason(None), "")
            self.assertEqual(reason(False, selector=""), "")
            # Steam's Flatpak overrides send it elsewhere whatever is picked.
            self.assertEqual(reason(True, pinned=True), reader.PINNED_ELSEWHERE)
            self.assertEqual(reason(False, pinned=True), reader.OFF_DISPLAY)
            # The installed payload carries the frames across: nothing is
            # dropped, and the state says how they get to the screen.
            self.assertEqual(reason(False, payload=True), reader.BRIDGED)
            self.assertEqual(reason(True, pinned=True, payload=True),
                             reader.BRIDGED)
            self.assertEqual(reason(True, payload=True), "")
            self.assertEqual(reason(None, payload=True), "")
            with (patch.object(gpu, "drives_display", return_value=False),
                  patch.object(reader, "cef_payload_active", return_value=False),
                  patch.object(gpu, "pinned_elsewhere", return_value=False)):
                self.assertTrue(reader.cef_cross_gpu("0000:01:00.0"))
            with (patch.object(gpu, "drives_display", return_value=False),
                  patch.object(reader, "cef_payload_active", return_value=True),
                  patch.object(gpu, "pinned_elsewhere", return_value=False)):
                # A bridged GPU drops nothing.
                self.assertFalse(reader.cef_cross_gpu("0000:01:00.0"))
            with (patch.object(gpu, "drives_display", return_value=True),
                  patch.object(gpu, "resolve", return_value=object()),
                  patch.object(gpu, "pinned_elsewhere", return_value=False)):
                self.assertFalse(reader.cef_cross_gpu("0000:01:00.0"))
        with patch.dict(os.environ, {"WINSTEAM_CEF_FORCE_GPU": "1"}):
            self.assertEqual(reason(False), "")
            self.assertEqual(reason(True, pinned=True), "")

    def test_nothing_is_fetched_when_the_fetch_is_turned_off(self):
        from winsteam import compat as reader

        self._use(self.tmp / "home", address="off")

        self.assertNotIn(reader.refresh_outcome(force=True)[0], compat.INDEX_OK)
        self.assertFalse((self.tmp / "cache").exists())

    @unittest.skipUnless(shutil.which("curl"), "curl is not installed")
    def test_a_fetched_index_replaces_the_cache_only_when_it_parses(self):
        from winsteam import compat as reader

        home = self.tmp / "home"
        cache = self.tmp / "cache"
        cache.mkdir(parents=True)
        good = self.tmp / "good.json"
        self._write_index(good, {"fetched": {"status": "supported",
                                             "fingerprint": "e" * 64}})
        self._use(home, cache, address=good.as_uri())
        self.assertIn(reader.refresh_outcome()[0], compat.INDEX_OK)
        self.assertEqual(compat.status_of(reader.load_index(), "fetched"),
                         "supported")

        # The same address now sends something else. Asked again because it
        # is told to: left alone it would wait out the day.
        good.write_text("<html>not an index</html>")
        self.assertNotIn(reader.refresh_outcome(force=True)[0], compat.INDEX_OK)

        # The working index survived the bad fetch.
        self.assertEqual(compat.status_of(reader.load_index(), "fetched"),
                         "supported")


class PatchModuleTests(unittest.TestCase):
    """The shell module never installs the payload on anything short of a
    match -- and a build it does not fit is skipped, not failed, because
    WinSteam runs without the payload (the client UI renders in software)."""

    def _run(self, mode, target):
        return subprocess.run(
            ["sh", str(ROOT / "patches" / "30-wine-cross-gpu-cef.sh"), mode,
             str(target)], capture_output=True, text=True, cwd=ROOT)

    def _libraries(self, tool):
        unix = Path(tool) / compat.UNIX_DIR
        return {name: (unix / name).read_bytes() for name in compat.REPLACED}

    def test_a_build_that_cannot_be_measured_is_an_error(self):
        # Not a Proton tree at all. "Does not fit" is a measurement; this is
        # the absence of one, and it must not pass as a skip.
        for mode in ("apply", "check"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                result = self._run(mode, tmp)

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("could not be measured", result.stderr)

    def test_a_missing_fingerprint_reader_refuses_rather_than_patches_blind(self):
        # Swapping the libraries in on the assumption that a build is fine is
        # the one outcome worse than refusing a good one. Run from a copy of
        # the module with no python beside it and no WINSTEAM_HOME to find any.
        with tempfile.TemporaryDirectory() as tmp:
            elsewhere = Path(tmp) / "elsewhere" / "patches"
            payload = elsewhere / "data" / "wine-cross-gpu-cef"
            payload.mkdir(parents=True)
            shutil.copy2(ROOT / "patches" / "30-wine-cross-gpu-cef.sh",
                         elsewhere)
            (payload / "built-against").write_text("some-build\n")
            tool = make_tree(Path(tmp) / "build")

            result = subprocess.run(
                ["sh", str(elsewhere / "30-wine-cross-gpu-cef.sh"), "apply",
                 str(tool)],
                capture_output=True, text=True,
                env={"PATH": os.environ.get("PATH", ""),
                     "WINSTEAM_HOME": str(Path(tmp) / "nowhere")})

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing to patch blind", result.stderr)

    def test_a_build_the_payload_does_not_fit_is_skipped_not_failed(self):
        for mode in ("apply", "check"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                tool = make_tree(Path(tmp) / "build",
                                 version="wineland-11.0-99999999")
                before = self._libraries(tool)

                result = self._run(mode, tool)

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(
                    "skipped: cross-GPU CEF payload does not fit "
                    "wineland-11.0-99999999; Steam UI will use software CEF",
                    result.stdout)
                # Names what the payload was built against, for whoever has
                # to rebuild it.
                self.assertIn(
                    (ROOT / "patches" / "data" / "wine-cross-gpu-cef" /
                     "built-against").read_text().strip(), result.stdout)
                # Skipped means untouched: no payload, no backup copies.
                self.assertEqual(self._libraries(tool), before)
                self.assertEqual(
                    list((tool / compat.UNIX_DIR).glob("*.winsteam-*")), [])

    def test_a_build_that_draws_by_itself_says_the_payload_is_not_installed(self):
        for mode in ("apply", "check"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                tool = make_native(make_tree(
                    Path(tmp) / "build", version="wineland-11.0-99999999"))
                before = self._libraries(tool)

                result = self._run(mode, tool)

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("not installed: the cross-GPU CEF payload was "
                              "not built for wineland-11.0-99999999",
                              result.stdout)
                # Not "not needed": without the payload such a build keeps
                # acceleration to a GPU the desktop is shown on.
                self.assertNotIn("not needed", result.stdout)
                self.assertIn("a GPU the desktop is shown on", result.stdout)
                self.assertNotIn("software CEF", result.stdout)
                # Still nothing installed: the payload does not fit it.
                self.assertEqual(self._libraries(tool), before)
                self.assertEqual(
                    list((tool / compat.UNIX_DIR).glob("*.winsteam-*")), [])

    def test_usable_is_true_with_the_payload_or_without_the_need_for_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            plain = make_tree(Path(tmp) / "plain")
            native = make_native(make_tree(Path(tmp) / "native"))
            patched = make_tree(Path(tmp) / "patched")
            payload = ROOT / "patches" / "data" / "wine-cross-gpu-cef"
            for name in compat.REPLACED:
                shutil.copy2(payload / name, patched / compat.UNIX_DIR / name)

            results = {name: self._run("usable", tool) for name, tool in
                       (("plain", plain), ("native", native),
                        ("patched", patched),
                        ("nowhere", Path(tmp) / "no-such-build"))}
            # "active" keeps its narrower meaning: the payload is installed.
            native_active = self._run("active", native)

        self.assertEqual({name: r.returncode for name, r in results.items()},
                         {"plain": 1, "native": 0, "patched": 0, "nowhere": 1})
        self.assertEqual(native_active.returncode, 1)
        for result in results.values():
            self.assertEqual(result.stdout + result.stderr, "")

    def test_the_payload_in_a_native_build_it_does_not_fit_is_still_an_error(self):
        # "Not needed" must not excuse two libraries from another ABI.
        with tempfile.TemporaryDirectory() as tmp:
            tool = make_native(make_tree(Path(tmp) / "build"))
            payload = ROOT / "patches" / "data" / "wine-cross-gpu-cef"
            for name in compat.REPLACED:
                installed = tool / compat.UNIX_DIR / name
                shutil.copy2(installed,
                             installed.with_name(name + ".winsteam-orig"))
                shutil.copy2(payload / name, installed)

            result = self._run("check", tool)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("installed in a build it does not fit", result.stderr)

    def test_active_is_false_wherever_the_payload_is_not_installed(self):
        with tempfile.TemporaryDirectory() as tmp:
            tool = make_tree(Path(tmp) / "build")
            self._run("apply", tool)

            result = self._run("active", tool)
            nowhere = self._run("active", Path(tmp) / "no-such-build")

        self.assertEqual(result.returncode, 1)
        self.assertEqual(nowhere.returncode, 1)
        self.assertEqual(result.stdout + result.stderr, "")

    def test_active_is_true_once_the_payload_libraries_are_the_installed_ones(self):
        with tempfile.TemporaryDirectory() as tmp:
            tool = make_tree(Path(tmp) / "build")
            payload = ROOT / "patches" / "data" / "wine-cross-gpu-cef"
            for name in compat.REPLACED:
                shutil.copy2(payload / name, tool / compat.UNIX_DIR / name)

            result = self._run("active", tool)

        self.assertEqual(result.returncode, 0)

    def test_the_payload_found_in_a_build_it_does_not_fit_is_an_error(self):
        # However it got there, it must not pass quietly: those are two Wine
        # libraries from another ABI sitting in the tree. The release's own
        # copies are kept beside them, as the module leaves them, so the
        # tree still measures as the mismatch it is.
        with tempfile.TemporaryDirectory() as tmp:
            tool = make_tree(Path(tmp) / "build")
            payload = ROOT / "patches" / "data" / "wine-cross-gpu-cef"
            for name in compat.REPLACED:
                installed = tool / compat.UNIX_DIR / name
                shutil.copy2(installed,
                             installed.with_name(name + ".winsteam-orig"))
                shutil.copy2(payload / name, installed)

            result = self._run("check", tool)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("installed in a build it does not fit", result.stderr)

    def _stand_in_module(self, tmp, provenance):
        """A copy of the module beside a small payload of its own, with a
        fingerprint reader that says "fits", so the steps after the
        measurement can be reached without a real build. Returns
        (module, home, tool, payload bytes by name)."""
        tmp = Path(tmp)
        patches = tmp / "home" / "patches"
        payload = patches / "data" / "wine-cross-gpu-cef"
        payload.mkdir(parents=True)
        shutil.copy2(ROOT / "patches" / "30-wine-cross-gpu-cef.sh", patches)
        (payload / "built-against").write_text("some-build\n")
        contents = {name: f"payload {name}\n".encode()
                    for name in compat.REPLACED}
        for name, data in contents.items():
            (payload / name).write_bytes(data)
        sums = {name: hashlib.sha256(data).hexdigest()
                for name, data in contents.items()}
        (payload / "provenance").write_text(provenance.format(
            win32u=sums["win32u.so"], wayland=sums["winewayland.so"],
            wrong="0" * 64))
        (tmp / "home" / "winsteam_compat.py").write_text(
            "raise SystemExit(0)\n")
        tool = make_tree(tmp / "build")
        return patches / "30-wine-cross-gpu-cef.sh", tmp / "home", tool, contents

    def _stand_in_apply(self, module, home, tool):
        return subprocess.run(
            ["sh", str(module), "apply", str(tool)],
            capture_output=True, text=True,
            env={"PATH": os.environ.get("PATH", ""),
                 "WINSTEAM_HOME": str(home)})

    def test_the_checksums_come_from_the_provenance(self):
        # One record of what the payload is, written by whoever built it.
        with tempfile.TemporaryDirectory() as tmp:
            module, home, tool, contents = self._stand_in_module(
                tmp, "# built somewhere\nWIN32U_SHA256={win32u}\n"
                     "WINEWAYLAND_SHA256={wayland}\n")

            result = self._stand_in_apply(module, home, tool)
            installed = self._libraries(tool)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(installed, contents)

    def test_a_payload_that_differs_from_its_provenance_is_refused(self):
        for label, provenance in (
            ("one sum is wrong", "WIN32U_SHA256={win32u}\n"
                                 "WINEWAYLAND_SHA256={wrong}\n"),
            ("one sum is missing", "WIN32U_SHA256={win32u}\n"),
            ("not a sha256", "WIN32U_SHA256={win32u}\n"
                             "WINEWAYLAND_SHA256=unknown\n"),
            ("nothing recorded", "# no sums\n"),
        ):
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                module, home, tool, _ = self._stand_in_module(tmp, provenance)
                before = self._libraries(tool)

                result = self._stand_in_apply(module, home, tool)

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("payload checksum failed", result.stderr)
                self.assertEqual(self._libraries(tool), before)
                self.assertEqual(
                    list((tool / compat.UNIX_DIR).glob("*.winsteam-*")), [])


class WorksTests(unittest.TestCase):
    """works() is the whitelist verdict: do the patches WinSteam cannot run
    without fit this build. The CEF payload is deliberately not part of it."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)

    def test_a_patched_build_with_the_payloads_d7vk_works(self):
        tool = make_tree(self.tmp / "build")

        self.assertEqual(compat.works(tool, ROOT / "patches"), (True, ""))

    def test_a_build_with_another_d7vk_does_not(self):
        tool = make_tree(self.tmp / "build", d7vk="1" * 40)

        ok, why = compat.works(tool, ROOT / "patches")

        self.assertFalse(ok)
        self.assertIn("1111111111", why)
        self.assertIn(shipped_d7vk_commit()[:10], why)

    def test_a_proton_the_native_steam_patch_cannot_apply_to_does_not(self):
        # Carrying the PROTON_NATIVE_STEAM string is not being patched:
        # stock upstream has it too.
        tool = make_tree(self.tmp / "build", proton=UNPATCHABLE_PROTON)

        ok, why = compat.works(tool, ROOT / "patches")

        self.assertFalse(ok)
        self.assertIn("does not apply", why)

    def test_a_proton_without_d7vk_support_does_not(self):
        tool = make_tree(
            self.tmp / "build",
            proton='log("PROTON_NATIVE_STEAM: bypassing builtin steam.exe stub")\n')

        ok, why = compat.works(tool, ROOT / "patches")

        self.assertFalse(ok)
        self.assertIn("PROTON_D7VK_DDRAW", why)

    def test_every_reason_is_named_not_only_the_first(self):
        # The August builds: module 10 does not go in and the D7VK is another
        # one. Recorded with the D7VK alone, the entry read as if a rebuilt
        # overlay payload were all they needed.
        tool = make_tree(self.tmp / "build", proton=UNPATCHABLE_PROTON,
                         d7vk="1" * 40)

        ok, why = compat.works(tool, ROOT / "patches")

        self.assertFalse(ok)
        self.assertEqual(
            why, "the native-Steam proton patch does not apply; its D7VK is "
                 f"1111111111, and the overlay payload was built from "
                 f"{shipped_d7vk_commit()[:10]}")
        self.assertEqual(compat.unfit(tool, ROOT / "patches"), why.split("; "))

    def test_one_reason_reads_as_it_did(self):
        tool = make_tree(self.tmp / "build", d7vk="1" * 40)

        self.assertEqual(
            compat.works(tool, ROOT / "patches")[1],
            "its D7VK is 1111111111, and the overlay payload was built from "
            f"{shipped_d7vk_commit()[:10]}")
        self.assertEqual(compat.unfit(make_tree(self.tmp / "fits"),
                                      ROOT / "patches"), [])

    def test_without_d7vk_support_the_d7vk_it_carries_is_not_asked(self):
        # Such a build may carry no D7VK at all, and that is not "the build
        # could not be read": it is measured, and it does not fit.
        tool = make_tree(
            self.tmp / "build",
            proton='if os.environ.get("PROTON_NATIVE_STEAM", "0") == "1": pass\n',
            d7vk="1" * 40)
        (tool / "files" / "lib" / "wine" / "d7vk" / "version").unlink()

        self.assertEqual(
            compat.unfit(tool, ROOT / "patches"),
            ["the native-Steam proton patch does not apply",
             "this proton has no PROTON_D7VK_DDRAW support"])

    def test_the_index_entry_carries_every_reason(self):
        tool = make_tree(self.tmp / "build", proton=UNPATCHABLE_PROTON,
                         d7vk="1" * 40)
        index = self.tmp / "index.json"

        written = subprocess.run(
            [sys.executable, str(ROOT / "winsteam_compat.py"), "index-add",
             str(index), "both", str(tool)],
            capture_output=True, text=True, cwd=ROOT)

        self.assertEqual(written.returncode, 0, written.stderr)
        reason = json.loads(index.read_text())["builds"]["both"]["reason"]
        self.assertIn("does not apply; its D7VK is 1111111111", reason)
        self.assertIn(f"both: incompatible ({reason})", written.stdout)

    def test_a_tree_with_no_proton_script_is_unreadable_not_unsupported(self):
        tool = make_tree(self.tmp / "build", proton=None)

        with self.assertRaises(compat.CompatError):
            compat.works(tool, ROOT / "patches")

    def test_the_wine_abi_is_not_part_of_the_verdict(self):
        # Two builds that differ in every crossing the CEF payload makes are
        # equally fine for WinSteam itself.
        first = make_tree(self.tmp / "first")
        second = make_tree(self.tmp / "second",
                           syscalls=[("NtUserCreateWindowEx", 1)],
                           ntdll_exports=["NtClose"])

        self.assertNotEqual(compat.fingerprint(first),
                            compat.fingerprint(second))
        self.assertTrue(compat.works(first, ROOT / "patches")[0])
        self.assertTrue(compat.works(second, ROOT / "patches")[0])

    def test_the_command_line_reports_the_verdict_in_its_exit_status(self):
        good = make_tree(self.tmp / "good")
        bad = make_tree(self.tmp / "bad", d7vk="2" * 40)

        results = [subprocess.run(
            [sys.executable, str(ROOT / "winsteam_compat.py"), "works",
             str(tool)], capture_output=True, text=True, cwd=ROOT)
            for tool in (good, bad)]

        self.assertEqual([r.returncode for r in results], [0, 1])
        self.assertIn("D7VK", results[1].stdout)


class CefCapabilityTests(unittest.TestCase):
    """cef_gpu in the index, and the reason an entry gives for a refusal."""

    def test_an_entry_says_whether_the_payload_fits(self):
        index = {"fits": {"status": "supported", "cef_gpu": True},
                 "does-not": {"status": "supported", "cef_gpu": False}}

        self.assertIs(compat.cef_gpu_of(index, "fits"), True)
        self.assertIs(compat.cef_gpu_of(index, "does-not"), False)

    def test_a_tree_is_native_only_when_its_installed_winewayland_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            plain = make_tree(Path(tmp) / "plain")
            native = make_native(make_tree(Path(tmp) / "native"))

            self.assertFalse(compat.native_cross_gpu(plain))
            self.assertTrue(compat.native_cross_gpu(native))
            self.assertFalse(compat.native_cross_gpu(Path(tmp) / "missing"))

    def test_the_native_command_answers_with_its_exit_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            plain = make_tree(Path(tmp) / "plain")
            native = make_native(make_tree(Path(tmp) / "native"))
            results = [subprocess.run(
                [sys.executable, str(ROOT / "winsteam_compat.py"), "native",
                 str(tool)], capture_output=True, text=True, cwd=ROOT)
                for tool in (native, plain)]

        self.assertEqual([r.returncode for r in results], [0, 1])
        self.assertIn("without the cross-GPU CEF payload", results[0].stdout)
        self.assertNotIn("not needed", results[0].stdout)

    def test_digests_alone_say_nothing_about_the_builds_own_winewayland(self):
        # Without a tree there is nothing to read the marker from, so the
        # entry records the payload's fit and no more.
        with tempfile.TemporaryDirectory() as tmp:
            native = make_native(make_tree(Path(tmp) / "native"))
            digests = compat.component_digests(compat.components(native))

            self.assertIs(compat.index_entry(
                ROOT / "patches", digests)["cef_gpu"], False)
            self.assertIs(compat.index_entry(
                ROOT / "patches", digests, 0, native)["cef_gpu"], True)

    def test_an_entry_that_does_not_say_is_unknown_not_assumed(self):
        index = {"old": {"status": "supported"},
                 "odd": {"status": "supported", "cef_gpu": "yes"}}

        for tag in ("old", "odd", "never-measured"):
            with self.subTest(tag=tag):
                self.assertIsNone(compat.cef_gpu_of(index, tag))

    def test_index_reason_prints_why_a_build_is_not_whitelisted(self):
        with tempfile.TemporaryDirectory() as tmp:
            index = Path(tmp) / "index.json"
            index.write_text(json.dumps({"schema": compat.SCHEMA, "builds": {
                "refused": {"status": "incompatible", "reason": "its D7VK moved"},
                "fine": {"status": "supported", "reason": ""}}}))
            out = {tag: subprocess.run(
                [sys.executable, str(ROOT / "winsteam_compat.py"),
                 "index-reason", tag, str(index)],
                capture_output=True, text=True, cwd=ROOT)
                for tag in ("refused", "fine", "unknown")}

        self.assertEqual(out["refused"].stdout.strip(), "its D7VK moved")
        self.assertEqual(out["fine"].stdout.strip(), "")
        self.assertEqual(out["unknown"].stdout.strip(), "")
        self.assertEqual({r.returncode for r in out.values()}, {0})


if __name__ == "__main__":
    unittest.main()
