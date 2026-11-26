"""The D7VK overlay module against synthetic tool trees.

The module under test installs a rebuilt ddraw.dll whose identity lives in a
provenance file next to the payload. These tests drive the real shell script
against small fabricated trees, so what they pin down is the durability
contract of the version gate: a tool whose D7VK commit is not the one the
payload was built from is refused in both modes -- even when a past, unguarded
apply already installed bytes with the right hash -- and every failure names
the file that is actually wrong.

The fixture patch directory carries its own tiny payload and a provenance
recording that payload's sha256 under a fixture commit. That the script can be
retargeted this way without edits is itself part of the design under test: a
payload rebuild must be a data change only.

One state stays uncovered: a prefix ddraw.dll matching the retired fork's
recorded sha256 cannot be fabricated without the retired blob itself.

The last class reads the shipped payload itself. A rebuild for a newer D7VK
changes the bytes and the provenance but must keep what the seam relies on:
a 32-bit ddraw.dll that probes vulkan-1.dll before winevulkan.dll, carries its
D3D9 backend inside itself, and says which source it was built from. None of
it names a D7VK version, so a rebuild still changes no test.
"""

import hashlib
import os
import shutil
import stat
import struct
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "patches" / "40-d7vk-steam-overlay.sh"
SHIPPED = ROOT / "patches" / "data" / "d7vk-steam-overlay"

PIN = "1" * 40
OTHER = "2" * 40

PAYLOAD = b"loader-order ddraw payload"
STOCK = b"stock ddraw"
DXVK_D3D9 = b"dxvk d3d9 backend"

# Valid python once the marker and the two lines after it are removed, which
# the retired-fork remover requires of the result.
PROTON_STOCK = (
    "import os\n"
    "d7vkddraw = os.environ.get('PROTON_D7VK_DDRAW')\n"
)
OLD_MARKER = "# WinSteam: keep D7VK and its D3D9 backend from the same build\n"
PROTON_WITH_FORK = (
    PROTON_STOCK
    + OLD_MARKER
    + "try_copy('d3d9.dll',\n"
    + "         'prefix')\n"
)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def make_patch_dir(where, *, payload=PAYLOAD, payload_sha=None, commit=PIN,
                   describe="v9.9-fixture", provenance=True):
    """A patch directory holding the real script and a fixture payload."""
    patches = Path(where) / "patches"
    data = patches / "data" / "d7vk-steam-overlay"
    data.mkdir(parents=True)
    shutil.copy2(SCRIPT, patches / SCRIPT.name)
    if payload is not None:
        (data / "ddraw.dll").write_bytes(payload)
    if provenance:
        recorded = payload_sha or sha256(payload if payload is not None
                                         else b"")
        lines = [f"PAYLOAD_SHA256={recorded}\n"]
        if commit is not None:
            lines.append(f"D7VK_BASE_COMMIT={commit}\n")
        lines.append(f"D7VK_DESCRIBE={describe}\n")
        (data / "provenance").write_text("".join(lines))
    return patches


def make_tool(where, *, d7vk_commit=PIN, ddraw=STOCK, dxvk=DXVK_D3D9,
              proton=PROTON_STOCK, version_line=" {} extras/d7vk (v2.3)\n",
              tag="1700000000 fixture-tag\n"):
    """A tool tree with only the files the module reads."""
    tool = Path(where) / "tool"
    d7vk = tool / "files" / "lib" / "wine" / "d7vk"
    d7vk_win = d7vk / "i386-windows"
    dxvk_win = tool / "files" / "lib" / "wine" / "dxvk" / "i386-windows"
    d7vk_win.mkdir(parents=True)
    dxvk_win.mkdir(parents=True)
    (tool / "proton").write_text(proton)
    (tool / "version").write_text(tag)
    if ddraw is not None:
        target = d7vk_win / "ddraw.dll"
        target.write_bytes(ddraw)
        # The real tool ships it read-only; apply must still replace it.
        target.chmod(0o444)
    if dxvk is not None:
        (dxvk_win / "d3d9.dll").write_bytes(dxvk)
    if d7vk_commit is not None:
        (d7vk / "version").write_text(version_line.format(d7vk_commit))
    return tool


def make_prefix(where, *, d3d9=DXVK_D3D9, ddraw=None):
    prefix = Path(where) / "prefix" / "pfx"
    syswow = prefix / "drive_c" / "windows" / "syswow64"
    syswow.mkdir(parents=True)
    if d3d9 is not None:
        (syswow / "d3d9.dll").write_bytes(d3d9)
    if ddraw is not None:
        (syswow / "ddraw.dll").write_bytes(ddraw)
    return prefix


class ModuleTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(self.enterContext(
            __import__("tempfile").TemporaryDirectory()))
        self.patches = make_patch_dir(self._tmp)

    def run_module(self, mode, tool, *, prefix=None, patches=None,
                   tool_only=False):
        env = dict(os.environ)
        # Never let the host's real prefix leak into a verdict.
        env["WINSTEAM_PREFIX"] = str(prefix if prefix is not None
                                     else self._tmp / "no-such-prefix" / "pfx")
        env.pop("WINSTEAM_CHECK_TOOL_ONLY", None)
        if tool_only:
            env["WINSTEAM_CHECK_TOOL_ONLY"] = "1"
        return subprocess.run(
            ["sh", str((patches or self.patches) / SCRIPT.name),
             mode, str(tool)],
            capture_output=True, text=True, env=env, timeout=60)

    def ddraw(self, tool):
        return tool / "files" / "lib" / "wine" / "d7vk" / "i386-windows" / "ddraw.dll"


class ApplyTests(ModuleTestCase):
    def test_apply_installs_the_payload_and_check_reports_ok(self):
        tool = make_tool(self._tmp)
        applied = self.run_module("apply", tool)
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertEqual(self.ddraw(tool).read_bytes(), PAYLOAD)
        checked = self.run_module("check", tool)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertIn("OK", checked.stdout)

    def test_the_stock_file_becomes_the_backup_with_its_permissions(self):
        tool = make_tool(self._tmp)
        self.run_module("apply", tool)
        backup = Path(str(self.ddraw(tool)) + ".winsteam-overlay-orig")
        self.assertEqual(backup.read_bytes(), STOCK)
        installed = stat.S_IMODE(self.ddraw(tool).stat().st_mode)
        self.assertEqual(installed, 0o444)

    def test_a_second_apply_changes_nothing(self):
        tool = make_tool(self._tmp)
        self.run_module("apply", tool)
        before = self.ddraw(tool).read_bytes()
        again = self.run_module("apply", tool)
        self.assertEqual(again.returncode, 0)
        self.assertIn("already applied", again.stdout)
        self.assertEqual(self.ddraw(tool).read_bytes(), before)

    def test_a_payload_over_no_backup_is_refused_not_backed_up(self):
        # The installed file already being the payload means the stock bytes
        # are gone; backing that up would enshrine the wrong file. Fork
        # remnants keep this from short-circuiting as "already applied".
        tool = make_tool(self._tmp, ddraw=PAYLOAD, proton=PROTON_WITH_FORK)
        result = self.run_module("apply", tool)
        self.assertEqual(result.returncode, 1)
        self.assertIn("no stock ddraw.dll to back up", result.stderr)

    def test_a_backup_from_another_build_is_refreshed_from_stock(self):
        tool = make_tool(self._tmp)
        backup = Path(str(self.ddraw(tool)) + ".winsteam-overlay-orig")
        backup.write_bytes(b"stock bytes of some other build")
        self.run_module("apply", tool)
        self.assertEqual(backup.read_bytes(), STOCK)

    def test_a_backup_matching_stock_is_left_alone(self):
        tool = make_tool(self._tmp)
        backup = Path(str(self.ddraw(tool)) + ".winsteam-overlay-orig")
        backup.write_bytes(STOCK)
        recorded = backup.stat().st_mtime_ns
        self.run_module("apply", tool)
        self.assertEqual(backup.stat().st_mtime_ns, recorded)

    def test_an_unknown_mode_is_refused(self):
        tool = make_tool(self._tmp)
        result = self.run_module("revert", tool)
        self.assertEqual(result.returncode, 2)
        self.assertIn("unknown mode", result.stderr)


class VersionGateTests(ModuleTestCase):
    def test_apply_refuses_an_unseen_d7vk_naming_both_commits(self):
        tool = make_tool(self._tmp, d7vk_commit=OTHER)
        result = self.run_module("apply", tool)
        self.assertEqual(result.returncode, 1)
        self.assertIn(OTHER, result.stderr)
        self.assertIn(PIN, result.stderr)
        # Refused before touching anything.
        self.assertEqual(self.ddraw(tool).read_bytes(), STOCK)

    def test_check_fails_on_an_unseen_d7vk_even_with_the_right_hash(self):
        # The state a past, unguarded apply leaves behind: our bytes on disk,
        # a D7VK the payload has never met. The hash alone would say OK.
        tool = make_tool(self._tmp, d7vk_commit=OTHER, ddraw=PAYLOAD)
        result = self.run_module("check", tool)
        self.assertEqual(result.returncode, 1)
        self.assertIn(OTHER, result.stderr)
        self.assertIn(PIN, result.stderr)

    def test_a_tool_without_a_d7vk_version_file_is_refused(self):
        tool = make_tool(self._tmp, d7vk_commit=None)
        for mode in ("apply", "check"):
            with self.subTest(mode=mode):
                result = self.run_module(mode, tool)
                self.assertEqual(result.returncode, 1)
                self.assertIn("cannot be identified", result.stderr)

    def test_an_empty_d7vk_version_file_is_refused(self):
        tool = make_tool(self._tmp, version_line="{}", d7vk_commit="")
        result = self.run_module("check", tool)
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot be identified", result.stderr)


class ProvenanceTests(ModuleTestCase):
    def test_a_missing_provenance_file_is_its_own_loud_refusal(self):
        patches = make_patch_dir(self._tmp / "p2", provenance=False)
        tool = make_tool(self._tmp)
        result = self.run_module("check", tool, patches=patches)
        self.assertEqual(result.returncode, 1)
        self.assertIn("provenance", result.stderr)

    def test_a_provenance_without_the_pin_is_refused(self):
        patches = make_patch_dir(self._tmp / "p2", commit=None)
        tool = make_tool(self._tmp)
        result = self.run_module("check", tool, patches=patches)
        self.assertEqual(result.returncode, 1)
        self.assertIn("names no payload sha or D7VK commit", result.stderr)

    def test_a_missing_payload_names_the_payload_not_d3d9(self):
        patches = make_patch_dir(self._tmp / "p2", payload=None,
                                 payload_sha=sha256(PAYLOAD))
        tool = make_tool(self._tmp)
        result = self.run_module("apply", tool, patches=patches)
        self.assertEqual(result.returncode, 1)
        self.assertIn("missing payload", result.stderr)
        self.assertIn("ddraw.dll", result.stderr)

    def test_payload_bytes_that_do_not_match_the_record_are_refused(self):
        patches = make_patch_dir(self._tmp / "p2", payload=b"corrupted",
                                 payload_sha=sha256(PAYLOAD))
        tool = make_tool(self._tmp)
        result = self.run_module("apply", tool, patches=patches)
        self.assertEqual(result.returncode, 1)
        self.assertIn("checksum failed", result.stderr)


class RetiredForkTests(ModuleTestCase):
    def test_apply_removes_every_trace_of_the_fork(self):
        tool = make_tool(self._tmp, proton=PROTON_WITH_FORK)
        d7vk_win = self.ddraw(tool).parent
        (d7vk_win / "d3d9.dll").write_bytes(b"retired backend")
        (tool / "proton.winsteam-d7vk-orig").write_text("old backup")
        result = self.run_module("apply", tool)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((tool / "proton").read_text(), PROTON_STOCK)
        self.assertFalse((d7vk_win / "d3d9.dll").exists())
        self.assertFalse((tool / "proton.winsteam-d7vk-orig").exists())

    def test_check_refuses_while_the_fork_lingers(self):
        tool = make_tool(self._tmp, ddraw=PAYLOAD, proton=PROTON_WITH_FORK)
        backup = Path(str(self.ddraw(tool)) + ".winsteam-overlay-orig")
        backup.write_bytes(STOCK)
        result = self.run_module("check", tool)
        self.assertEqual(result.returncode, 1)
        self.assertIn("proton still installs", result.stderr)


class PrefixTests(ModuleTestCase):
    def applied_tool(self):
        tool = make_tool(self._tmp)
        self.run_module("apply", tool)
        return tool

    def test_a_matching_prefix_passes(self):
        tool = self.applied_tool()
        prefix = make_prefix(self._tmp, d3d9=DXVK_D3D9, ddraw=PAYLOAD)
        result = self.run_module("check", tool, prefix=prefix)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_no_prefix_is_a_note_not_a_failure(self):
        tool = self.applied_tool()
        result = self.run_module("check", tool)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no WinSteam prefix yet", result.stdout)

    def test_a_foreign_prefix_d3d9_fails_naming_d3d9(self):
        tool = self.applied_tool()
        prefix = make_prefix(self._tmp, d3d9=b"some other build's dxvk")
        result = self.run_module("check", tool, prefix=prefix)
        self.assertEqual(result.returncode, 1)
        self.assertIn("prefix d3d9.dll is not this build's DXVK", result.stderr)
        self.assertIn("prefix state is wrong", result.stderr)

    def test_a_tool_only_check_ignores_the_previous_builds_prefix(self):
        # Right after an upgrade the prefix still holds the old build's DXVK,
        # and the next launch is what replaces it. The launch gate asks the
        # tool-only question so that state cannot block the launch that
        # repairs it; the full check above still reports it.
        tool = self.applied_tool()
        prefix = make_prefix(self._tmp, d3d9=b"the previous build's dxvk")
        result = self.run_module("check", tool, prefix=prefix, tool_only=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("D7VK Steam overlay patch: OK", result.stdout)

    def test_a_tool_only_check_still_fails_an_unpatched_tool(self):
        tool = make_tool(self._tmp)
        prefix = make_prefix(self._tmp, d3d9=DXVK_D3D9)
        result = self.run_module("check", tool, prefix=prefix, tool_only=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("not the loader-order build", result.stderr)

    def test_a_prefix_missing_d3d9_fails_rather_than_passes(self):
        tool = self.applied_tool()
        prefix = make_prefix(self._tmp, d3d9=None)
        result = self.run_module("check", tool, prefix=prefix)
        self.assertEqual(result.returncode, 1)
        self.assertIn("missing", result.stderr)

    def test_a_stale_prefix_ddraw_is_a_note_that_names_ddraw(self):
        # The misleading upstream message for this state blames d3d9.dll;
        # the note must point the reader at the actual file.
        tool = self.applied_tool()
        prefix = make_prefix(self._tmp, d3d9=DXVK_D3D9, ddraw=b"wine builtin")
        result = self.run_module("check", tool, prefix=prefix)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("the file to suspect is ddraw.dll", result.stdout)


class PE32:
    """Just enough of a 32-bit PE image to answer what the seam relies on."""

    def __init__(self, data):
        self.data = data
        pe = struct.unpack_from("<I", data, 0x3C)[0]
        if data[:2] != b"MZ" or data[pe:pe + 4] != b"PE\0\0":
            raise ValueError("not a PE image")
        self.machine, count = struct.unpack_from("<HH", data, pe + 4)
        self.characteristics = struct.unpack_from("<H", data, pe + 22)[0]
        optional = pe + 24
        self.magic = struct.unpack_from("<H", data, optional)[0]
        self.image_base = struct.unpack_from("<I", data, optional + 28)[0]
        # PE32 data directories start 96 bytes into the optional header.
        self.directories = [struct.unpack_from("<II", data, optional + 96 + 8 * i)
                            for i in range(16)]
        table = optional + struct.unpack_from("<H", data, pe + 20)[0]
        self.sections = []
        for i in range(count):
            vsize, rva, rawsize, raw = struct.unpack_from(
                "<IIII", data, table + 40 * i + 8)
            self.sections.append((rva, max(vsize, rawsize), raw, rawsize))

    def offset(self, rva):
        for start, size, raw, _ in self.sections:
            if start <= rva < start + size:
                return rva - start + raw
        raise ValueError(f"rva {rva:#x} is in no section")

    def address(self, offset):
        for start, _, raw, rawsize in self.sections:
            if raw <= offset < raw + rawsize:
                return self.image_base + offset - raw + start
        raise ValueError(f"offset {offset:#x} is in no section")

    def string(self, rva):
        start = self.offset(rva)
        return self.data[start:self.data.index(b"\0", start)].decode("ascii")

    def imported_dlls(self):
        at = self.offset(self.directories[1][0])
        names = []
        while True:
            entry = struct.unpack_from("<IIIII", self.data, at)
            if not any(entry):
                return names
            names.append(self.string(entry[3]).lower())
            at += 20

    def exports(self):
        """Exported names by ordinal."""
        at = self.offset(self.directories[0][0])
        base, _, count, _, names, ordinals = struct.unpack_from(
            "<IIIIII", self.data, at + 16)
        found = {}
        for i in range(count):
            name = struct.unpack_from("<I", self.data, self.offset(names) + 4 * i)[0]
            index = struct.unpack_from("<H", self.data, self.offset(ordinals) + 2 * i)[0]
            found[base + index] = self.string(name)
        return found

    def addresses_of(self, text):
        """Where a whole NUL-terminated string sits in the loaded image."""
        needle = b"\0" + text.encode("ascii") + b"\0"
        found, at = [], self.data.find(needle)
        while at != -1:
            found.append(self.address(at + 1))
            at = self.data.find(needle, at + 1)
        return found

    def has_pointer_pair(self, first, second):
        return any(struct.pack("<II", a, b) in self.data
                   for a in self.addresses_of(first)
                   for b in self.addresses_of(second))


class ShippedDataTests(unittest.TestCase):
    """The repo's real payload and provenance agree with each other."""

    def provenance(self):
        text = (SHIPPED / "provenance").read_text()
        values = {}
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            values[key] = value.strip("'")
        return values

    def payload(self):
        return (SHIPPED / "ddraw.dll").read_bytes()

    def test_the_recorded_sha_matches_the_shipped_payload(self):
        recorded = self.provenance()["PAYLOAD_SHA256"]
        self.assertEqual(recorded, sha256(self.payload()))

    def test_the_recorded_pin_is_a_commit(self):
        pin = self.provenance()["D7VK_BASE_COMMIT"]
        self.assertEqual(len(pin), 40)
        int(pin, 16)

    def test_the_shell_reads_the_provenance_as_this_file_does(self):
        # The module sources the file, so a value only this parser can read
        # would pass here and fail there.
        keys = ("D7VK_BASE_COMMIT", "D7VK_HEAD_COMMIT", "D7VK_DESCRIBE",
                "D7VK_REMOTE", "D7VK_PATCHES", "PAYLOAD_SHA256", "BUILT")
        script = '. "$1"; shift; for k; do eval "printf \'%s\\n\' \\"\\$$k\\""; done'
        sourced = subprocess.run(
            ["sh", "-euc", script, "sh", str(SHIPPED / "provenance"), *keys],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(sourced.returncode, 0, sourced.stderr)
        recorded = self.provenance()
        self.assertEqual(sourced.stdout.splitlines(),
                         [recorded[key] for key in keys])

    def test_the_recorded_patches_are_shipped(self):
        patches = self.provenance()["D7VK_PATCHES"].split()
        self.assertTrue(patches)
        for patch in patches:
            with self.subTest(patch=patch):
                self.assertTrue((ROOT / "patches" / patch).is_file())

    def test_the_payload_says_which_source_it_was_built_from(self):
        # D7VK compiles its git describe into the DLL, so a payload swapped
        # without its provenance (or the reverse) shows up here even when the
        # recorded hash was updated to match.
        recorded = self.provenance()
        describe = recorded["D7VK_DESCRIBE"]
        self.assertIn(describe.encode("ascii") + b"\0", self.payload())
        self.assertTrue(recorded["D7VK_HEAD_COMMIT"].startswith(
            describe.rpartition("-g")[2]))

    def test_the_payload_is_a_32_bit_dll(self):
        image = PE32(self.payload())
        self.assertEqual(image.machine, 0x14C)       # IMAGE_FILE_MACHINE_I386
        self.assertEqual(image.magic, 0x10B)         # PE32, not PE32+
        self.assertTrue(image.characteristics & 0x2000)  # IMAGE_FILE_DLL

    def test_the_payload_probes_vulkan_1_before_winevulkan(self):
        # The one change the seam exists for: D7VK walks an array of two DLL
        # names, and the staged Khronos loader is only reached when
        # vulkan-1.dll is the first of them. Stock D7VK has the reverse.
        image = PE32(self.payload())
        self.assertTrue(image.has_pointer_pair("vulkan-1.dll", "winevulkan.dll"))
        self.assertFalse(image.has_pointer_pair("winevulkan.dll", "vulkan-1.dll"))

    def test_the_payload_carries_its_own_d3d9_backend(self):
        # A payload importing d3d9.dll would bind to whatever the prefix has
        # under that name, which is the ABI coupling the retired fork had.
        imported = PE32(self.payload()).imported_dlls()
        self.assertIn("kernel32.dll", imported)
        self.assertNotIn("d3d9.dll", imported)

    def test_the_payload_exports_the_directdraw_entry_points(self):
        exported = PE32(self.payload()).exports()
        for ordinal, name in ((9, "DirectDrawCreate"),
                              (10, "DirectDrawCreateClipper"),
                              (11, "DirectDrawCreateEx"),
                              (12, "DirectDrawEnumerateA"),
                              (13, "DirectDrawEnumerateExA"),
                              (17, "DllGetClassObject")):
            with self.subTest(name=name):
                self.assertEqual(exported.get(ordinal), name)


if __name__ == "__main__":
    unittest.main()
