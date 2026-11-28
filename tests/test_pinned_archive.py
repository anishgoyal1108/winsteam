"""The parts of a pinned runtime the dxwrapper and Vulkan runtime modules share:
whether its archive is unpacked, unpacking it once, and its command line."""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import winsteam.pinned_archive as pinned
from winsteam.pinned_archive import (
    PinnedSource,
    archive_unpacked,
    ensure_pinned_archive,
    runtime_command,
)

MEMBERS = {
    "Stub/ddraw.dll": "ddraw.dll",
    "Root-1.0/x64/loader.dll": "x64/loader.dll",
}
SOURCE = PinnedSource(
    "https://example.invalid/a.zip", "example.invalid", "0" * 64, 1024,
    "test runtime", "test agent",
)


def _unpack(base, names):
    for name in names:
        (base / name).parent.mkdir(parents=True, exist_ok=True)
        (base / name).write_bytes(name.encode())


class ArchiveUnpackedTests(unittest.TestCase):
    def test_every_destination_present_is_unpacked(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            _unpack(base, MEMBERS.values())

            self.assertTrue(archive_unpacked(MEMBERS, base))

    def test_one_missing_destination_is_not_unpacked(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            for present in MEMBERS.values():
                with self.subTest(present=present):
                    _unpack(base, [present])
                    self.assertFalse(archive_unpacked(MEMBERS, base))
                    (base / present).unlink()

    def test_the_destinations_are_checked_not_the_archive_names(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            _unpack(base, MEMBERS.keys())

            self.assertFalse(archive_unpacked(MEMBERS, base))

    def test_a_directory_in_place_of_a_member_is_not_unpacked(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            _unpack(base, ["x64/loader.dll"])
            (base / "ddraw.dll").mkdir()

            self.assertFalse(archive_unpacked(MEMBERS, base))


class EnsurePinnedArchiveTests(unittest.TestCase):
    def test_an_unpacked_archive_is_not_fetched_again(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            _unpack(base, MEMBERS.values())
            installer = Mock(side_effect=AssertionError("fetched again"))
            with patch.object(pinned, "install_pinned_archive", installer):
                self.assertEqual(ensure_pinned_archive(SOURCE, MEMBERS, base),
                                 base)

            installer.assert_not_called()

    def test_a_missing_member_fetches_the_archive_once(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            _unpack(base, ["ddraw.dll"])
            installed = base / "installed"
            with patch.object(pinned, "install_pinned_archive",
                              return_value=installed) as installer:
                self.assertEqual(ensure_pinned_archive(SOURCE, MEMBERS, base),
                                 installed)

            installer.assert_called_once_with(SOURCE, MEMBERS, base)


class RuntimeCommandTests(unittest.TestCase):
    USAGE = "usage: python3 -m winsteam.example [install|status]"

    def _run(self, argv, ready=False, installed="/cache/example"):
        install = Mock(return_value=installed)
        is_ready = Mock(return_value=ready)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = runtime_command(argv, install, is_ready, self.USAGE)
        return code, out.getvalue(), err.getvalue(), install, is_ready

    def test_status_of_a_ready_runtime(self):
        code, out, err, install, ready = self._run(["x", "status"], ready=True)

        self.assertEqual((code, out, err), (0, "ready\n", ""))
        ready.assert_called_with()
        install.assert_not_called()

    def test_status_of_a_missing_runtime_fails(self):
        code, out, err, install, _ready = self._run(["x", "status"])

        self.assertEqual((code, out, err), (1, "not installed\n", ""))
        install.assert_not_called()

    def test_status_is_the_default_command(self):
        code, out, _err, install, _ready = self._run(["x"], ready=True)

        self.assertEqual((code, out), (0, "ready\n"))
        install.assert_not_called()

    def test_install_prints_where_the_runtime_is(self):
        code, out, err, install, _ready = self._run(["x", "install"])

        self.assertEqual((code, out, err), (0, "/cache/example\n", ""))
        install.assert_called_once_with()

    def test_an_unknown_command_prints_the_usage_to_stderr(self):
        code, out, err, install, ready = self._run(["x", "frobnicate"])

        self.assertEqual((code, out, err), (2, "", self.USAGE + "\n"))
        install.assert_not_called()
        ready.assert_not_called()


if __name__ == "__main__":
    unittest.main()
