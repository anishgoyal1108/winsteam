import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from winsteam_dxwrapper import (
    DxvkSelection,
    MARKER_NAME,
    VERSION,
    cleanup,
    conflicting_files,
    ensure_d3d8_backend,
    parse_ini,
    prepare,
    render_ini,
)


class DxwrapperTests(unittest.TestCase):
    def _runtime(self, root: Path) -> Path:
        runtime = root / "dxwrapper" / VERSION
        runtime.mkdir(parents=True)
        for name in ("dxwrapper.dll", "ddraw.dll", "d3d8.dll", "License.txt"):
            (runtime / name).write_bytes(name.encode())
        return runtime

    def _tool(self, root: Path) -> Path:
        tool = root / "tool"
        for build in ("dxvk", "dxvk-sarek", "dxvk-low-latency"):
            for arch in ("i386-windows", "x86_64-windows"):
                directory = tool / "files/lib/wine" / build / arch
                directory.mkdir(parents=True)
                for name in ("d3d8.dll", "d3d9.dll"):
                    (directory / name).write_bytes(
                        f"{build}:{arch}:{name}".encode()
                    )
        return tool

    def test_ini_round_trip_and_required_conversion_switch(self):
        values = {
            "dxwrapper.Dd7to9.DdrawCustomWidth": "2880",
            "dxwrapper.Dd7to9.DdrawMaintainAspectRatio": "True",
            "dxwrapper.Compatibility.EnableD3d9Wrapper": "1",
        }
        text = render_ini(values, "ddraw")

        self.assertIn("Dd7to9=1", text)
        self.assertIn("EnableD3d9Wrapper=0", text)
        self.assertEqual(text.count("EnableD3d9Wrapper="), 1)
        self.assertIn("DdrawCustomWidth=2880", text)
        self.assertEqual(parse_ini(text), {
            "dxwrapper.Dd7to9.DdrawCustomWidth": "2880",
            "dxwrapper.Dd7to9.DdrawMaintainAspectRatio": "1",
        })

    def test_prepare_stages_wrapper_and_uses_proton_dxvk_backend(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / "cache"
            self._runtime(cache)
            tool = self._tool(root)
            target = root / "game"

            overrides = prepare(
                target,
                {"dxwrapper.Dd7to9.DdrawCustomHeight": "2160"},
                DxvkSelection(tool, sarek=True, cache_root=cache),
            )

            self.assertEqual(overrides, "ddraw=n,b;d3d9=n,b")
            self.assertFalse((target / "d3d9.dll").exists())
            self.assertTrue((target / "ddraw.dll").is_file())
            self.assertTrue((target / "dxwrapper.dll").is_file())
            self.assertIn("Dd7to9=1", (target / "dxwrapper.ini").read_text())

    def test_prepare_removes_only_an_old_managed_d3d9_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / "cache"
            self._runtime(cache)
            tool = self._tool(root)
            target = root / "game"
            target.mkdir()
            old_d3d9 = target / "d3d9.dll"
            old_d3d9.write_bytes(b"managed")
            marker = {
                "version": VERSION,
                "files": {
                    old_d3d9.name: hashlib.sha256(b"managed").hexdigest(),
                },
            }
            (target / MARKER_NAME).write_text(json.dumps(marker))

            prepare(
                target,
                {},
                DxvkSelection(tool, cache_root=cache),
            )

            self.assertFalse(old_d3d9.exists())
            files = json.loads((target / MARKER_NAME).read_text())["files"]
            self.assertNotIn("d3d9.dll", files)

    def test_prepare_never_replaces_game_owned_files(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            (target / "ddraw.dll").write_bytes(b"game")

            self.assertEqual(
                conflicting_files(target),
                (target / "ddraw.dll",),
            )

    def test_cleanup_removes_unchanged_files_and_preserves_edits(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            unchanged = target / "dxwrapper.dll"
            changed = target / "dxwrapper.ini"
            unchanged.write_bytes(b"wrapper")
            changed.write_bytes(b"original")
            marker = {
                "version": VERSION,
                "files": {
                    unchanged.name: hashlib.sha256(b"wrapper").hexdigest(),
                    changed.name: hashlib.sha256(b"original").hexdigest(),
                },
            }
            (target / MARKER_NAME).write_text(json.dumps(marker))
            changed.write_bytes(b"user edit")

            preserved = cleanup(target)

            self.assertFalse(unchanged.exists())
            self.assertEqual(preserved, (changed,))
            self.assertEqual(changed.read_bytes(), b"user edit")

    def test_modified_managed_file_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            ini = target / "dxwrapper.ini"
            ini.write_bytes(b"managed")
            marker = {
                "version": VERSION,
                "files": {
                    ini.name: hashlib.sha256(b"managed").hexdigest(),
                },
            }
            (target / MARKER_NAME).write_text(json.dumps(marker))
            ini.write_bytes(b"user edit")

            self.assertEqual(conflicting_files(target), (ini,))

    def test_cleanup_ignores_marker_paths_outside_the_game(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "game"
            target.mkdir()
            outside = root / "outside.txt"
            outside.write_bytes(b"keep")
            marker = {
                "version": VERSION,
                "files": {
                    "../outside.txt": hashlib.sha256(b"keep").hexdigest(),
                },
            }
            (target / MARKER_NAME).write_text(json.dumps(marker))

            cleanup(target)

            self.assertEqual(outside.read_bytes(), b"keep")

    def test_d3d8_backend_fills_both_dlls_for_both_architectures(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tool = self._tool(root)
            prefix = root / "prefix"

            installed = ensure_d3d8_backend(
                DxvkSelection(tool, low_latency=True), prefix
            )

            self.assertEqual(len(installed), 4)
            for arch in ("syswow64", "system32"):
                self.assertTrue(
                    (prefix / "drive_c/windows" / arch / "d3d8.dll").is_file()
                )
                self.assertTrue(
                    (prefix / "drive_c/windows" / arch / "d3d9.dll").is_file()
                )


if __name__ == "__main__":
    unittest.main()
