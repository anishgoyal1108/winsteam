import hashlib
import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "patches/40-d7vk-steam-overlay.sh"
PATCHER = ROOT / "patches/data/d7vk-steam-overlay/patch-proton.py"
PAYLOAD = ROOT / "patches/data/d7vk-steam-overlay"

SPEC = importlib.util.spec_from_file_location("d7vk_patch_proton", PATCHER)
patcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(patcher)


def proton_source() -> str:
    return '''#!/usr/bin/env python3
def install():
    if first:
        if second:
            if third:
                if fourth:
                    try_copy(g_proton.arch_pe_dir("wine/" + d7vk_path, True) + "ddraw.dll", "drive_c/windows/syswow64",
                            prefix=self.prefix_dir, track_file=tracked_files, link_debug=True, optional=optional)
                    g_session.dlloverrides["ddraw"] = "n,b"
'''


class D7vkOverlayPatchTests(unittest.TestCase):
    def test_proton_patcher_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temporary:
            proton = Path(temporary) / "proton"
            proton.write_text(proton_source())

            subprocess.run(["python3", PATCHER, proton], check=True)
            first = proton.read_text()
            subprocess.run(["python3", PATCHER, proton], check=True)

            self.assertEqual(proton.read_text(), first)
            self.assertEqual(first.count("same build"), 1)
            self.assertEqual(first.count('+ "d3d9.dll"'), 1)

    def test_the_d3d9_copy_lands_right_after_protons_ddraw_copy(self):
        with tempfile.TemporaryDirectory() as temporary:
            proton = Path(temporary) / "proton"
            proton.write_text(proton_source())

            patcher.patch(proton)

            text = proton.read_text()
            self.assertIn(patcher.MARKER, text)
            ddraw_at = text.index('+ "ddraw.dll"')
            d3d9_at = text.index('+ "d3d9.dll"')
            self.assertLess(ddraw_at, d3d9_at)
            compile(text, "proton", "exec")

    def test_a_proton_without_the_ddraw_block_is_refused_untouched(self):
        with tempfile.TemporaryDirectory() as temporary:
            proton = Path(temporary) / "proton"
            proton.write_text("def install():\n    pass\n")

            with self.assertRaisesRegex(RuntimeError, "DirectDraw copy block"):
                patcher.patch(proton)

            self.assertEqual(proton.read_text(), "def install():\n    pass\n")

    def test_an_already_marked_proton_is_left_byte_identical(self):
        with tempfile.TemporaryDirectory() as temporary:
            proton = Path(temporary) / "proton"
            proton.write_text(proton_source())
            patcher.patch(proton)
            before = proton.read_bytes()

            patcher.patch(proton)

            self.assertEqual(proton.read_bytes(), before)

    def test_a_proton_that_already_copies_d3d9_only_gains_the_marker(self):
        for existing in (patcher.D3D9_COPY_STOCK, patcher.D3D9_COPY):
            with tempfile.TemporaryDirectory() as temporary:
                proton = Path(temporary) / "proton"
                proton.write_text(proton_source() + existing)

                patcher.patch(proton)

                text = proton.read_text()
                self.assertIn(patcher.MARKER, text)
                self.assertEqual(text.count('+ "d3d9.dll"'), 1)

    def test_the_inserted_d3d9_copy_is_mandatory(self):
        with tempfile.TemporaryDirectory() as temporary:
            proton = Path(temporary) / "proton"
            proton.write_text(proton_source())

            patcher.patch(proton)

            text = proton.read_text()
            self.assertIn(patcher.D3D9_COPY, text)
            self.assertEqual(text.count("optional=False"), 1)
            self.assertEqual(text.count("optional=optional"), 1)

    def test_the_execute_bit_survives_the_rewrite(self):
        with tempfile.TemporaryDirectory() as temporary:
            proton = Path(temporary) / "proton"
            proton.write_text(proton_source())
            proton.chmod(0o755)

            patcher.patch(proton)

            self.assertEqual(proton.stat().st_mode & 0o777, 0o755)

    def test_module_installs_and_checks_the_paired_libraries(self):
        with tempfile.TemporaryDirectory() as temporary:
            tool = Path(temporary)
            proton = tool / "proton"
            proton.write_text(proton_source())
            proton.chmod(0o755)
            target = tool / "files/lib/wine/d7vk/i386-windows"
            target.mkdir(parents=True)
            (target / "ddraw.dll").write_bytes(b"original ddraw")

            subprocess.run(["sh", MODULE, "apply", tool], check=True)
            subprocess.run(["sh", MODULE, "check", tool], check=True)

            for name in ("ddraw.dll", "d3d9.dll"):
                installed = hashlib.sha256((target / name).read_bytes()).digest()
                expected = hashlib.sha256((PAYLOAD / name).read_bytes()).digest()
                self.assertEqual(installed, expected)
            self.assertTrue((target / "ddraw.dll.winsteam-overlay-orig").is_file())
            self.assertTrue((tool / "proton.winsteam-d7vk-orig").is_file())


if __name__ == "__main__":
    unittest.main()
