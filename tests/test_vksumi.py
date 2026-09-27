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
    def test_a_native_steam_is_told_what_to_install_instead(self):
        ok, message = v.install(flatpak=False)

        self.assertFalse(ok)
        self.assertIn("distribution", message)

    def test_nothing_is_downloaded_for_a_native_steam(self):
        with patch.object(v, "download_bundle") as download:
            v.install(flatpak=False)

        download.assert_not_called()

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
        from winsteam_env_validation import LAYER_SWITCHES

        self.assertIn("ENABLE_VKSUMI", LAYER_SWITCHES)

    def test_the_switch_is_offered_in_the_editor(self):
        from winsteam_env_options import OPTION_BY_KEY

        self.assertIn("ENABLE_VKSUMI", OPTION_BY_KEY)


if __name__ == "__main__":
    unittest.main()
