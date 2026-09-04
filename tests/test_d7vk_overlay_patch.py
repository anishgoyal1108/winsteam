import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "patches/40-d7vk-steam-overlay.sh"
PATCHER = ROOT / "patches/data/d7vk-steam-overlay/patch-proton.py"
PAYLOAD = ROOT / "patches/data/d7vk-steam-overlay"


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
