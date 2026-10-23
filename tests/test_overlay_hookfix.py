"""The overlay hookfix rewrites x86-64 prologue bytes; the byte maths must
hold exactly or Steam's hot patcher crashes the game it hooks."""

import importlib.util
import os
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SPEC = importlib.util.spec_from_file_location(
    "steam_overlay_hookfix",
    Path(__file__).parents[1] / "patches" / "data" / "steam-overlay-hookfix.py",
)
hookfix = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hookfix)


def original_window(disp=0xD8, je_rel=0x10):
    """The 20-byte entry shape the patch understands."""
    return (bytes.fromhex("554889e5488b45") + bytes([disp])
            + bytes.fromhex("4885c0")
            + b"\x74" + bytes([je_rel])
            + bytes.fromhex("48c70000000000"))


class BuildPatchTests(unittest.TestCase):
    def test_the_documented_original_produces_the_documented_replacement(self):
        patch = hookfix.build_patch(original_window(disp=0xD8, je_rel=0x10))

        self.assertEqual(len(patch), hookfix.ORIG_LEN)
        self.assertEqual(
            patch,
            b"\x55\x90\x48\x89\xe5"
            + b"\x48\x8b\x45\xd8"
            + b"\x48\x85\xc0"
            + b"\x74\x0f"
            + b"\x45\x31\xd2"
            + b"\x4c\x89\x10",
        )

    def test_the_jump_target_is_preserved_across_the_shift(self):
        # The je moves one byte later, so the same destination needs rel8 - 1.
        for je_rel in (0x01, 0x10, 0x7F):
            with self.subTest(je_rel=je_rel):
                patch = hookfix.build_patch(original_window(je_rel=je_rel))
                self.assertEqual(patch[13], je_rel - 1)

    def test_the_rbp_displacement_is_carried_over(self):
        for disp in (0x10, 0xD8, 0xF0):
            with self.subTest(disp=disp):
                patch = hookfix.build_patch(original_window(disp=disp))
                self.assertEqual(patch[8], disp)

    def test_malformed_windows_are_refused(self):
        good = original_window()
        cases = {
            "short window": good[:10],
            "wrong prologue": b"\x90" + good[1:],
            "wrong null test": good[:8] + b"\x90\x90\x90" + good[11:],
            "not a je": good[:11] + b"\x75" + good[12:],
            "wrong store": good[:13] + b"\x90" * 7,
        }
        for label, window in cases.items():
            with self.subTest(case=label):
                self.assertIsNone(hookfix.build_patch(window))

    def test_a_jump_that_would_underflow_is_refused(self):
        self.assertIsNone(hookfix.build_patch(original_window(je_rel=0x00)))

    def test_a_second_run_sees_the_patch_as_already_hookable(self):
        patch = hookfix.build_patch(original_window())

        self.assertTrue(hookfix.hookable_prologue(patch))
        # And the patched shape is not itself patchable again.
        self.assertIsNone(hookfix.build_patch(patch))


if __name__ == "__main__":
    unittest.main()


import os
import struct
import tempfile

from _synthetic_pe import build_pe

WINDOW = (
    bytes.fromhex("554889e5488b45") + bytes([0xD8])
    + bytes.fromhex("4885c0") + bytes([0x74, 0x10])
    + bytes.fromhex("48c70000000000")
)
# UNWIND_INFO the patcher accepts: version 1, SizeOfProlog 4, one code, frame
# register set, and a single SET_FPREG at code offset 4.
UNWIND = bytes([1, 4, 1, 0, 4, 3]) + b"\x00\x00"


def _dll_with_one_entry(window=WINDOW, unwind=UNWIND, unwind_rva=0x1100):
    text = bytearray(0x400)
    text[0:len(window)] = window
    return build_pe(
        bytes(text),
        [(0x1000, 0x1000 + len(window), unwind_rva)],
        {unwind_rva: unwind},
    )


class OverlayDllPatchTests(unittest.TestCase):
    def _written(self, blob):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "dxgi.dll")
            with open(path, "wb") as handle:
                handle.write(blob)
            unhandled = hookfix.patch_overlay_dll(path, False)
            with open(path, "rb") as handle:
                patched = handle.read()
            backup = os.path.exists(path + ".orig")
        return unhandled, patched

    def _window_at(self, blob, rva=0x1000):
        import pefile

        pe = pefile.PE(data=blob, fast_load=True)
        offset = pe.get_offset_from_rva(rva)
        return bytes(pe.__data__[offset:offset + 20])

    def test_check_reports_the_target_without_writing(self):
        blob = _dll_with_one_entry()
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "dxgi.dll")
            with open(path, "wb") as handle:
                handle.write(blob)

            self.assertFalse(hookfix.patch_overlay_dll(path, True))

            with open(path, "rb") as handle:
                self.assertEqual(handle.read(), blob)
            self.assertFalse(os.path.exists(path + ".orig"))

    def test_applying_rewrites_the_prologue_to_a_hookable_one(self):
        unhandled, patched = self._written(_dll_with_one_entry())

        self.assertFalse(unhandled)
        self.assertTrue(hookfix.hookable_prologue(self._window_at(patched)))

    def test_applying_bumps_the_unwind_prolog_length(self):
        _unhandled, patched = self._written(_dll_with_one_entry())

        import pefile

        pe = pefile.PE(data=patched, fast_load=True)
        unwind_offset = pe.get_offset_from_rva(0x1100)
        self.assertEqual(patched[unwind_offset + 1], 5)
        self.assertEqual(patched[unwind_offset + 4], 5)

    def test_an_already_hookable_dll_is_left_alone(self):
        hookable = hookfix.HOOKABLE_PROLOGUES[0] + bytes(20 - len(hookfix.HOOKABLE_PROLOGUES[0]))
        unhandled, patched = self._written(_dll_with_one_entry(window=hookable))

        self.assertFalse(unhandled)
        self.assertEqual(self._window_at(patched)[:len(hookfix.HOOKABLE_PROLOGUES[0])],
                         hookfix.HOOKABLE_PROLOGUES[0])

    def test_an_unsupported_prologue_is_reported_but_not_touched(self):
        alien = b"\xcc" * 20
        unhandled, patched = self._written(_dll_with_one_entry(window=alien))

        self.assertFalse(unhandled)
        self.assertEqual(self._window_at(patched), alien)

    def test_a_shared_unwind_record_is_refused(self):
        text = bytearray(0x400)
        text[0:len(WINDOW)] = WINDOW
        blob = build_pe(
            bytes(text),
            [(0x1000, 0x1000 + len(WINDOW), 0x1100),
             (0x1200, 0x1210, 0x1100)],
            {0x1100: UNWIND},
        )
        _unhandled, patched = self._written(blob)

        self.assertEqual(self._window_at(patched), WINDOW)
