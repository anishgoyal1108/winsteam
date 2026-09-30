import hashlib
from io import BytesIO
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import winsteam_vulkan_runtime as runtime


class _Response:
    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _size):
        return self.data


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
            "winsteam_vulkan_runtime.ARCHIVE_SHA256",
            hashlib.sha256(archive).hexdigest(),
        ), patch(
            "winsteam_pinned_archive.urllib.request.urlopen",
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
            "winsteam_pinned_archive.urllib.request.urlopen",
            return_value=_Response(b"not the expected archive"),
        ):
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                runtime.install_runtime(directory)


if __name__ == "__main__":
    unittest.main()
