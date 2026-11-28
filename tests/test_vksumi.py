"""Installing the one colour grading layer Proton does not carry itself.

vkBasalt, the low latency layer and Pyroveil ship inside the Proton build and
Proton adds them to the loader path when their variable asks for it. vkSumi
does not, so its enable switch means nothing until the layer is installed. The
Flatpak layer extension is the form that reaches a sandboxed game: an
org.freedesktop.Platform.VulkanLayer.* extension is mounted under
/usr/lib/extensions/vulkan inside the Steam Flatpak with no override to grant,
which is how MangoHud already gets there.
"""

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import winsteam_vksumi as v


def _result(code=0, out="", err=""):
    return SimpleNamespace(returncode=code, stdout=out, stderr=err)


def _runner(mapping, record=None):
    def run(command, **kwargs):
        if record is not None:
            record.append(command)
        for key, result in mapping.items():
            if key in " ".join(command):
                return result
        return _result(1)
    return run


INFO = "        Runtime: org.freedesktop.Platform/x86_64/25.08\n"


class RuntimeVersionTests(unittest.TestCase):
    def test_the_branch_comes_from_the_installed_app(self):
        run = _runner({"info com.valvesoftware.Steam": _result(0, INFO)})

        self.assertEqual(v.steam_runtime_version(run=run), "25.08")

    def test_an_uninstalled_app_gives_nothing_rather_than_a_guess(self):
        self.assertEqual(
            v.steam_runtime_version(run=_runner({})), ""
        )

    def test_a_missing_flatpak_binary_is_not_an_exception(self):
        def run(command, **kwargs):
            raise OSError("no flatpak")

        self.assertEqual(v.steam_runtime_version(run=run), "")


class InstallTests(unittest.TestCase):
    def test_a_native_steam_does_not_get_the_flatpak_bundle(self):
        """The extension would be mounted by nothing, so it is not fetched."""
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(v, "download_bundle") as download, \
                    patch.object(v, "install_native",
                                 return_value=(True, "")) as native:
                v.install(root=tmp, flatpak=False)

        download.assert_not_called()
        native.assert_called_once()

    def test_an_already_installed_layer_is_left_alone(self):
        run = _runner({
            "info com.valvesoftware.Steam": _result(0, INFO),
            f"info {v.EXTENSION}": _result(0),
        })

        with patch.object(v, "download_bundle") as download:
            ok, message = v.install(run=run)

        self.assertTrue(ok)
        self.assertIn("already installed", message)
        download.assert_not_called()

    def test_an_unpublished_runtime_says_so_without_downloading(self):
        run = _runner({
            "info com.valvesoftware.Steam":
                _result(0, "  Runtime: org.freedesktop.Platform/x86_64/99.99\n"),
        })

        with patch.object(v, "download_bundle") as download:
            ok, message = v.install(run=run)

        self.assertFalse(ok)
        self.assertIn("99.99", message)
        download.assert_not_called()

    def test_the_bundle_is_installed_for_the_matching_branch(self):
        calls = []
        run = _runner({"info com.valvesoftware.Steam": _result(0, INFO),
                       "install": _result(0)}, calls)

        with patch.object(v, "download_bundle", return_value="/tmp/b.flatpak"):
            ok, _ = v.install(run=run)

        self.assertTrue(ok)
        self.assertIn(["flatpak", "install", "--user", "--noninteractive",
                       "--bundle", "/tmp/b.flatpak"], calls)

    def test_a_refused_bundle_is_reported_rather_than_raised(self):
        run = _runner({"info com.valvesoftware.Steam": _result(0, INFO),
                       "install": _result(1, "", "bad bundle")})

        with patch.object(v, "download_bundle", return_value="/tmp/b.flatpak"):
            ok, message = v.install(run=run)

        self.assertFalse(ok)
        self.assertIn("bad bundle", message)

    def test_a_failed_download_is_reported_rather_than_raised(self):
        run = _runner({"info com.valvesoftware.Steam": _result(0, INFO)})

        with patch.object(v, "download_bundle",
                          side_effect=ValueError("checksum mismatch")):
            ok, message = v.install(run=run)

        self.assertFalse(ok)
        self.assertIn("checksum mismatch", message)

    def test_a_failed_native_download_is_reported_rather_than_raised(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            v, "_fetch", side_effect=OSError("offline")
        ):
            ok, message = v.install_native(tmp)

        self.assertFalse(ok)
        self.assertIn("offline", message)


class BundleTests(unittest.TestCase):
    def test_every_published_branch_is_pinned_with_a_checksum(self):
        for branch, (name, digest) in v.BUNDLES.items():
            with self.subTest(branch=branch):
                self.assertIn(branch, name)
                self.assertEqual(len(digest), 64)

    def test_an_unknown_branch_is_refused_before_any_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                v.download_bundle("1.00", tmp)

    def test_the_download_url_is_pinned_to_github_over_https(self):
        self.assertTrue(v.BASE_URL.startswith("https://github.com/"))

    def test_the_extension_is_the_layer_point_the_sandbox_mounts(self):
        """A different prefix would install something no game ever loads."""
        self.assertTrue(
            v.EXTENSION.startswith("org.freedesktop.Platform.VulkanLayer.")
        )


class DetectionAgreementTests(unittest.TestCase):
    def test_the_switch_this_installs_is_the_one_validation_checks(self):
        from winsteam.game_env.validation import LAYER_SWITCHES

        self.assertIn("ENABLE_VKSUMI", LAYER_SWITCHES)

    def test_the_switch_is_offered_in_the_editor(self):
        from winsteam.game_env.options import OPTION_BY_KEY

        self.assertIn("ENABLE_VKSUMI", OPTION_BY_KEY)


if __name__ == "__main__":
    unittest.main()


class NativeInstallTests(unittest.TestCase):
    """A machine without Flatpak still has a Vulkan loader.

    There is no extension point to mount into, so the layer is unpacked into
    $XDG_DATA_HOME/vulkan/implicit_layer.d, which the loader reads on its own.
    Verified against the real loader: a manifest there makes vulkaninfo list
    the layer, and it only produces output once ENABLE_VKSUMI is set.
    """

    def test_the_manifest_goes_where_the_loader_looks(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = v.native_manifest_path(tmp)

            self.assertEqual(path.parent.name, "implicit_layer.d")
            self.assertEqual(path.parent.parent.name, "vulkan")

    def test_the_manifest_does_not_shadow_a_distribution_file(self):
        """A packaged vksumi.json must survive alongside this one."""
        self.assertNotEqual(v.native_manifest_path().name, "vksumi.json")

    def test_the_library_is_named_by_absolute_path(self):
        """A bare name would be resolved through the linker search path."""
        with tempfile.TemporaryDirectory() as tmp:
            import json

            manifest = json.loads(v.layer_manifest(v.native_library_path(tmp)))

            self.assertTrue(
                manifest["layer"]["library_path"].startswith("/")
            )

    def test_the_manifest_carries_both_switches(self):
        import json

        layer = json.loads(v.layer_manifest(Path("/x/y.so")))["layer"]

        self.assertEqual(layer["enable_environment"], {"ENABLE_VKSUMI": "1"})
        self.assertEqual(layer["disable_environment"], {"DISABLE_VKSUMI": "1"})

    def test_a_native_install_writes_both_files(self):
        payload = b"not really a shared object"
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(v, "_fetch", return_value=b"deb"), \
                    patch.object(v, "extract_layer", return_value=payload):
                ok, _ = v.install_native(tmp)

            self.assertTrue(ok)
            self.assertEqual(v.native_library_path(tmp).read_bytes(), payload)
            self.assertTrue(v.native_manifest_path(tmp).is_file())

    def test_a_second_install_does_not_download_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(v, "_fetch", return_value=b"deb"), \
                    patch.object(v, "extract_layer", return_value=b"x"):
                v.install_native(tmp)
            with patch.object(v, "_fetch") as fetch:
                ok, message = v.install_native(tmp)

            self.assertTrue(ok)
            self.assertIn("already installed", message)
            fetch.assert_not_called()

    def test_removing_takes_both_files_away(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(v, "_fetch", return_value=b"deb"), \
                    patch.object(v, "extract_layer", return_value=b"x"):
                v.install_native(tmp)

            removed, _ = v.remove_native(tmp)
            self.assertTrue(removed)
            self.assertFalse(v.native_manifest_path(tmp).exists())
            self.assertFalse(v.native_library_path(tmp).exists())

    def test_a_native_steam_installs_rather_than_only_advising(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(v, "_fetch", return_value=b"deb"), \
                    patch.object(v, "extract_layer", return_value=b"x"):
                ok, _ = v.install(root=tmp, flatpak=False)

            self.assertTrue(ok)


class DebExtractionTests(unittest.TestCase):
    """Parsed here rather than shelled out to dpkg or ar.

    A machine without Flatpak is exactly the kind that may also not have
    Debian's tooling, so depending on it would move the problem rather than
    solve it.
    """

    def _deb(self, members):
        out = b"!<arch>\n"
        for name, body in members:
            header = (
                name.ljust(16).encode()
                + b"0".ljust(12) + b"0".ljust(6) + b"0".ljust(6)
                + b"100644".ljust(8)
                + str(len(body)).ljust(10).encode() + b"`\n"
            )
            out += header + body + (b"\n" if len(body) % 2 else b"")
        return out

    def _data_tar(self):
        import io as _io
        import tarfile
        from io import BytesIO

        buffer = BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:xz") as archive:
            info = tarfile.TarInfo(v.NATIVE_MEMBER)
            info.size = 4
            archive.addfile(info, _io.BytesIO(b"ELF!"))
        return buffer.getvalue()

    def test_the_layer_comes_out_of_the_data_member(self):
        deb = self._deb([
            ("debian-binary", b"2.0\n"),
            ("control.tar.xz", b"ignored"),
            ("data.tar.xz", self._data_tar()),
        ])

        self.assertEqual(v.extract_layer(deb), b"ELF!")

    def test_something_that_is_not_a_package_is_refused(self):
        with self.assertRaises(ValueError):
            v.extract_layer(b"this is not an ar archive")

    def test_a_package_without_the_layer_is_refused(self):
        import io as _io
        import tarfile
        from io import BytesIO

        buffer = BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:xz") as archive:
            info = tarfile.TarInfo("./usr/bin/vksumi-toggle")
            info.size = 2
            archive.addfile(info, _io.BytesIO(b"hi"))
        deb = self._deb([("data.tar.xz", buffer.getvalue())])

        with self.assertRaises(ValueError):
            v.extract_layer(deb)

    def test_the_native_package_is_pinned_with_a_checksum(self):
        self.assertEqual(len(v.NATIVE_SHA256), 64)

class _Response:
    """Stands in for the urlopen response the fetch reads."""

    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, limit):
        return self.data[:limit]


class DownloadVerificationTests(unittest.TestCase):
    """The pinned digest and origin are the whole security story."""

    PAYLOAD = b"a layer bundle"

    def digest(self, payload=PAYLOAD):
        import hashlib

        return hashlib.sha256(payload).hexdigest()

    def test_a_matching_payload_lands_with_no_part_file_left(self):
        with tempfile.TemporaryDirectory() as root, patch(
            "winsteam.pinned_archive.urllib.request.urlopen",
            return_value=_Response(self.PAYLOAD),
        ), patch.dict(
            v.BUNDLES, {"25.08": ("bundle.flatpak", self.digest())}
        ):
            target = v.download_bundle("25.08", root)

            self.assertEqual(target.read_bytes(), self.PAYLOAD)
            self.assertEqual(list(Path(root).glob("*.part")), [])

    def test_a_wrong_digest_is_refused_with_the_actual_hash(self):
        with tempfile.TemporaryDirectory() as root, patch(
            "winsteam.pinned_archive.urllib.request.urlopen",
            return_value=_Response(b"tampered"),
        ), patch.dict(
            v.BUNDLES, {"25.08": ("bundle.flatpak", self.digest())}
        ):
            with self.assertRaises(ValueError) as caught:
                v.download_bundle("25.08", root)

            self.assertIn(self.digest(b"tampered"), str(caught.exception))
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_an_oversized_payload_is_refused(self):
        oversized = b"x" * (v.MAX_BUNDLE_SIZE + 1)
        with patch(
            "winsteam.pinned_archive.urllib.request.urlopen",
            return_value=_Response(oversized),
        ), patch.dict(
            v.BUNDLES, {"25.08": ("bundle.flatpak", self.digest(oversized))}
        ):
            with self.assertRaisesRegex(ValueError, "size limit"):
                v.download_bundle("25.08")

    def test_a_foreign_host_is_refused_before_any_request(self):
        with patch.object(
            v, "BASE_URL", "https://example.com/vkSumi/"
        ), patch(
            "winsteam.pinned_archive.urllib.request.urlopen",
        ) as opened:
            with self.assertRaisesRegex(ValueError, "github.com over HTTPS"):
                v._fetch("bundle.flatpak", self.digest())

            opened.assert_not_called()


class MainDispatchTests(unittest.TestCase):
    def dispatch(self, *argv, flatpak=True):
        fake_env = SimpleNamespace(
            flatpak_app="com.valvesoftware.Steam", flatpak=flatpak)
        with patch.object(v, "env", fake_env):
            return v.main(["winsteam_vksumi.py", *argv])

    def test_main_reads_the_module_env(self):
        # The env this module bound at its top is the one main answers from:
        # a stand-in put there decides the app and the install kind.
        fake_env = SimpleNamespace(flatpak_app="org.example.Steam",
                                   flatpak=False)
        with patch.object(v, "env", fake_env), \
                patch.object(v, "install", return_value=(True, "done")) as inst:
            self.assertEqual(v.main(["winsteam_vksumi.py", "install"]), 0)
        inst.assert_called_once_with("org.example.Steam", flatpak=False)

    def test_install_reports_the_message_and_maps_ok_to_zero(self):
        with patch.object(v, "install", return_value=(True, "done")):
            self.assertEqual(self.dispatch("install"), 0)
        with patch.object(v, "install", return_value=(False, "no")):
            self.assertEqual(self.dispatch("install"), 1)

    def test_status_answers_zero_only_when_ready(self):
        with (
            patch.object(v, "steam_runtime_version", return_value="25.08"),
            patch.object(v, "installed_flatpak", return_value=True),
        ):
            self.assertEqual(self.dispatch("status"), 0)
        with (
            patch.object(v, "steam_runtime_version", return_value="25.08"),
            patch.object(v, "installed_flatpak", return_value=False),
        ):
            self.assertEqual(self.dispatch("status"), 1)

    def test_remove_maps_the_pair_to_an_exit_code(self):
        with patch.object(v, "remove", return_value=(True, "removed")):
            self.assertEqual(self.dispatch("remove"), 0)

    def test_an_unknown_command_is_a_usage_error(self):
        self.assertEqual(self.dispatch("wibble"), 2)

