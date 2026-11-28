import contextlib
import hashlib
import io
import os
import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

import winsteam.vulkan_runtime as runtime
from winsteam.env import env
import winsteam.pinned_archive as archive_transport


class _Response:
    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _size):
        return self.data


def _archive_bytes():
    output = BytesIO()
    with zipfile.ZipFile(output, "w") as bundle:
        for member, destination in runtime.ARCHIVE_MEMBERS.items():
            bundle.writestr(member, f"payload:{destination}".encode())
    return output.getvalue()


@contextlib.contextmanager
def _served(archive):
    with patch.object(
        runtime, "ARCHIVE_SHA256", hashlib.sha256(archive).hexdigest()
    ), patch.object(
        archive_transport.urllib.request, "urlopen", return_value=_Response(archive)
    ):
        yield


def _populate(root):
    base = runtime.runtime_root(root)
    for name in runtime.ARCHIVE_MEMBERS.values():
        path = base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode())
    return base


class CopyLoaderTests(unittest.TestCase):
    def test_the_loader_arrives_byte_for_byte_in_a_new_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "vulkan-1.dll"
            source.write_bytes(bytes(range(256)))
            destination = root / "game" / "bin" / "vulkan-1.dll"

            runtime.copy_loader(source, destination)

            self.assertEqual(destination.read_bytes(), bytes(range(256)))

    def test_copying_over_an_older_loader_replaces_it_completely(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "new.dll"
            source.write_bytes(b"new")
            destination = root / "old.dll"
            destination.write_bytes(b"a much longer previous loader")

            runtime.copy_loader(source, destination)

            self.assertEqual(destination.read_bytes(), b"new")

    def test_no_partially_written_file_is_left_beside_the_loader(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "vulkan-1.dll"
            source.write_bytes(b"loader")
            destination = root / "target" / "vulkan-1.dll"

            runtime.copy_loader(source, destination)

            self.assertEqual(
                [path.name for path in destination.parent.iterdir()],
                ["vulkan-1.dll"],
            )


class LoaderPathTests(unittest.TestCase):
    def test_each_supported_bitness_maps_to_its_own_architecture(self):
        with tempfile.TemporaryDirectory() as directory:
            base = runtime.runtime_root(directory)
            self.assertEqual(
                runtime.loader_path(32, directory),
                base / "x86" / "vulkan-1.dll",
            )
            self.assertEqual(
                runtime.loader_path(64, directory),
                base / "x64" / "vulkan-1.dll",
            )

    def test_an_unsupported_bitness_is_refused_and_named(self):
        for bits in (0, 8, 16, 63, 128, -32):
            with self.subTest(bits=bits):
                with self.assertRaises(ValueError) as caught:
                    runtime.loader_path(bits)

                self.assertIn(str(bits), str(caught.exception))

    def test_the_cache_environment_variable_selects_the_base(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"WINSTEAM_CACHE": directory}):
                env.reload()
                self.addCleanup(env.reload)
                self.assertEqual(
                    runtime.runtime_root(),
                    Path(directory) / "vulkan-runtime" / runtime.VERSION,
                )

    def test_the_base_falls_back_to_the_user_cache_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"HOME": directory}, clear=False):
                os.environ.pop("WINSTEAM_CACHE", None)
                os.environ.pop("XDG_CACHE_HOME", None)
                env.reload()
                self.addCleanup(env.reload)
                self.assertEqual(
                    runtime.runtime_root(),
                    Path(directory) / ".cache" / "winsteam"
                    / "vulkan-runtime" / runtime.VERSION,
                )


class ReadinessTests(unittest.TestCase):
    def test_an_empty_cache_is_not_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertFalse(runtime.runtime_ready(directory))

    def test_every_extracted_member_is_required(self):
        with tempfile.TemporaryDirectory() as directory:
            base = _populate(directory)
            self.assertTrue(runtime.runtime_ready(directory))

            for name in runtime.ARCHIVE_MEMBERS.values():
                (base / name).unlink()
                self.assertFalse(runtime.runtime_ready(directory), name)
                (base / name).write_bytes(b"x")

    def test_the_licence_alone_does_not_count_as_installed(self):
        with tempfile.TemporaryDirectory() as directory:
            base = runtime.runtime_root(directory)
            base.mkdir(parents=True)
            (base / "VulkanRT-License.txt").write_bytes(b"licence")

            self.assertFalse(runtime.runtime_ready(directory))


class InstallRuntimeTests(unittest.TestCase):
    def test_a_ready_cache_is_never_downloaded_again(self):
        with tempfile.TemporaryDirectory() as directory:
            base = _populate(directory)
            opener = Mock(side_effect=AssertionError("network was contacted"))
            with patch.object(archive_transport.urllib.request, "urlopen", opener):
                self.assertEqual(runtime.install_runtime(directory), base)

            opener.assert_not_called()
            self.assertEqual(
                runtime.loader_path(64, directory).read_bytes(),
                b"x64/vulkan-1.dll",
            )

    def test_a_plain_http_download_is_refused_before_any_request(self):
        opener = Mock(side_effect=AssertionError("network was contacted"))
        with tempfile.TemporaryDirectory() as directory, patch.object(
            runtime, "ARCHIVE_URL", "http://sdk.lunarg.com/a.zip"
        ), patch.object(archive_transport.urllib.request, "urlopen", opener):
            with self.assertRaisesRegex(ValueError, "sdk.lunarg.com over HTTPS"):
                runtime.install_runtime(directory)

        opener.assert_not_called()

    def test_a_foreign_download_host_is_refused(self):
        opener = Mock(side_effect=AssertionError("network was contacted"))
        with tempfile.TemporaryDirectory() as directory, patch.object(
            runtime, "ARCHIVE_URL", "https://sdk.lunarg.com.evil.example/a.zip"
        ), patch.object(archive_transport.urllib.request, "urlopen", opener):
            with self.assertRaisesRegex(ValueError, "sdk.lunarg.com over HTTPS"):
                runtime.install_runtime(directory)

        opener.assert_not_called()

    def test_an_oversized_response_is_rejected_without_extraction(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            runtime, "MAX_ARCHIVE_SIZE", 8
        ), patch.object(
            archive_transport.urllib.request, "urlopen",
            return_value=_Response(b"x" * 9),
        ):
            with self.assertRaisesRegex(ValueError, "size limit"):
                runtime.install_runtime(directory)

            self.assertFalse(runtime.runtime_root(directory).exists())

    def test_a_tampered_archive_reports_the_digest_it_actually_saw(self):
        payload = b"not the pinned archive"
        with tempfile.TemporaryDirectory() as directory, patch.object(
            archive_transport.urllib.request, "urlopen", return_value=_Response(payload)
        ):
            with self.assertRaises(ValueError) as caught:
                runtime.install_runtime(directory)

            self.assertIn(
                hashlib.sha256(payload).hexdigest(), str(caught.exception)
            )
            self.assertFalse(runtime.runtime_root(directory).exists())

    def test_the_versioned_archive_prefix_is_stripped_on_extraction(self):
        archive = _archive_bytes()
        with tempfile.TemporaryDirectory() as directory, _served(archive):
            base = runtime.install_runtime(directory)

            self.assertFalse((base / runtime.ARCHIVE_ROOT).exists())
            self.assertEqual(
                (base / "VulkanRT-License.txt").read_bytes(),
                b"payload:VulkanRT-License.txt",
            )


class EnsureLoaderTests(unittest.TestCase):
    def test_a_missing_loader_triggers_one_install_and_is_then_usable(self):
        archive = _archive_bytes()
        with tempfile.TemporaryDirectory() as directory, _served(archive):
            path = runtime.ensure_loader(32, directory)

            self.assertEqual(path, runtime.loader_path(32, directory))
            self.assertTrue(path.is_file())
            self.assertEqual(path.read_bytes(), b"payload:x86/vulkan-1.dll")

    def test_an_installed_loader_is_returned_without_downloading(self):
        with tempfile.TemporaryDirectory() as directory:
            _populate(directory)
            opener = Mock(side_effect=AssertionError("network was contacted"))
            with patch.object(archive_transport.urllib.request, "urlopen", opener):
                path = runtime.ensure_loader(64, directory)

            opener.assert_not_called()
            self.assertEqual(path.read_bytes(), b"x64/vulkan-1.dll")

    def test_an_unsupported_bitness_never_reaches_the_network(self):
        opener = Mock(side_effect=AssertionError("network was contacted"))
        with tempfile.TemporaryDirectory() as directory, patch.object(
            archive_transport.urllib.request, "urlopen", opener
        ):
            with self.assertRaises(ValueError):
                runtime.ensure_loader(16, directory)

        opener.assert_not_called()


class CommandLineTests(unittest.TestCase):
    def _run(self, argv):
        # A command line is a fresh process: it resolves env.cache anew.
        env.reload()
        self.addCleanup(env.reload)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = runtime.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_status_reports_a_missing_runtime_with_a_failing_exit_code(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"WINSTEAM_CACHE": directory}):
                code, out, _ = self._run(["winsteam.vulkan_runtime.py",
                                          "status"])

            self.assertEqual(code, 1)
            self.assertEqual(out.strip(), "not installed")

    def test_status_reports_an_installed_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            _populate(directory)
            with patch.dict(os.environ, {"WINSTEAM_CACHE": directory}):
                code, out, _ = self._run(["winsteam.vulkan_runtime.py",
                                          "status"])

            self.assertEqual(code, 0)
            self.assertEqual(out.strip(), "ready")

    def test_status_is_the_default_command(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"WINSTEAM_CACHE": directory}):
                self.assertEqual(
                    self._run(["winsteam.vulkan_runtime.py"]),
                    self._run(["winsteam.vulkan_runtime.py", "status"]),
                )

    def test_install_prints_the_cache_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory) / "installed"
            with patch.object(
                runtime, "install_runtime", return_value=base
            ) as installer:
                code, out, _ = self._run(["winsteam.vulkan_runtime.py",
                                          "install"])

            installer.assert_called_once_with()
            self.assertEqual(code, 0)
            self.assertEqual(out.strip(), str(base))

    def test_an_unknown_command_prints_usage_to_stderr(self):
        code, out, err = self._run(["winsteam.vulkan_runtime.py", "wibble"])

        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("usage:", err)


class DurableWriteTests(unittest.TestCase):
    def test_the_bytes_are_on_the_disk_before_the_rename(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "vulkan-1.dll"
            synced = []
            real_fsync = os.fsync

            def record(fileno):
                synced.append(fileno)
                return real_fsync(fileno)

            with patch.object(archive_transport.os, "fsync", record):
                archive_transport.atomic_write(target, b"payload")

            self.assertTrue(synced)
            self.assertEqual(target.read_bytes(), b"payload")

    def test_a_staged_loader_is_readable_by_more_than_its_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "vulkan-1.dll"
            archive_transport.atomic_write(target, b"payload")

            self.assertEqual(target.stat().st_mode & 0o777, 0o644)


class ArchiveContentsTests(unittest.TestCase):
    def test_a_zip_without_the_expected_members_is_a_value_error(self):
        output = BytesIO()
        with zipfile.ZipFile(output, "w") as bundle:
            bundle.writestr("something-else.dll", b"payload")
        archive = output.getvalue()

        with tempfile.TemporaryDirectory() as directory, _served(archive):
            with self.assertRaises(ValueError):
                runtime.install_runtime(directory)

    def test_the_two_installers_describe_their_archives_the_same_way(self):
        # One module mapping member to destination and the other mapping
        # destination to member reads alike and means the opposite.
        import winsteam.renderer.dxwrapper as dxwrapper

        for table in (runtime.ARCHIVE_MEMBERS, dxwrapper.ARCHIVE_MEMBERS):
            with self.subTest(table=sorted(table)):
                installed = set(table.values())
                self.assertTrue(installed & {"x64/vulkan-1.dll", "ddraw.dll"})
                for member, destination in table.items():
                    self.assertLessEqual(destination.count("/"),
                                         member.count("/"))
        self.assertIn(f"{runtime.ARCHIVE_ROOT}/x64/vulkan-1.dll",
                      runtime.ARCHIVE_MEMBERS)
        self.assertIn("Stub/ddraw.dll", dxwrapper.ARCHIVE_MEMBERS)


if __name__ == "__main__":
    unittest.main()


class VulkanRuntimeTests(unittest.TestCase):
    def _archive(self):
        output = BytesIO()
        with zipfile.ZipFile(output, "w") as bundle:
            for member, destination in runtime.ARCHIVE_MEMBERS.items():
                bundle.writestr(member, destination.encode())
        return output.getvalue()

    def test_install_verifies_and_extracts_both_loader_architectures(self):
        archive = self._archive()
        with tempfile.TemporaryDirectory() as directory, patch(
            "winsteam.vulkan_runtime.ARCHIVE_SHA256",
            hashlib.sha256(archive).hexdigest(),
        ), patch(
            "winsteam.pinned_archive.urllib.request.urlopen",
            return_value=_Response(archive),
        ):
            runtime.install_runtime(directory)

            self.assertTrue(runtime.runtime_ready(directory))
            self.assertEqual(
                runtime.loader_path(32, directory).read_bytes(),
                b"x86/vulkan-1.dll",
            )
            self.assertEqual(
                runtime.loader_path(64, directory).read_bytes(),
                b"x64/vulkan-1.dll",
            )

    def test_install_rejects_an_unverified_archive(self):
        with tempfile.TemporaryDirectory() as directory, patch(
            "winsteam.pinned_archive.urllib.request.urlopen",
            return_value=_Response(b"not the expected archive"),
        ):
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                runtime.install_runtime(directory)
