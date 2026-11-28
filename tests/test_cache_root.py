"""Every downloaded runtime and every cached answer lives in the one cache.

The cache is env.cache: WINSTEAM_CACHE from the environment, then from the
config file, then $XDG_CACHE_HOME/winsteam, then ~/.cache/winsteam, as in
winsteam-env.sh. The launcher starts without winsteam-env.sh, so a helper
that read only the environment put its files in ~/.cache/winsteam while the
config named somewhere else.
"""

import os
import tempfile
import unittest
from pathlib import Path

import winsteam.renderer.detect as renderer_detect
import winsteam.renderer.dxwrapper as dxwrapper
import winsteam.vulkan_runtime as vulkan_runtime
import winsteam_vksumi
from winsteam.env import env


class CacheRootTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        # A decoy home: a helper that falls back to ~/.cache lands here.
        self.home = self.root / "home"
        self.home.mkdir()
        self.config = self.root / "config"
        self.config.write_text("")
        os.environ["HOME"] = str(self.home)
        os.environ["WINSTEAM_CONFIG"] = str(self.config)
        os.environ.pop("WINSTEAM_CACHE", None)
        os.environ.pop("XDG_CACHE_HOME", None)
        self.addCleanup(env.reload)

    def configure(self, text):
        self.config.write_text(text)
        env.reload()

    def assert_every_helper_uses(self, cache):
        self.assertEqual(env.cache, cache)
        self.assertEqual(dxwrapper.runtime_root(),
                         cache / "dxwrapper" / dxwrapper.VERSION)
        self.assertEqual(vulkan_runtime.runtime_root(),
                         cache / "vulkan-runtime" / vulkan_runtime.VERSION)
        self.assertEqual(winsteam_vksumi.cache_root(), cache)
        self.assertEqual(renderer_detect._cache_file("620"),
                         cache / "renderer" / "620.json")
        # What the detector stores: the directory it made is the cache's,
        # and nothing was made in the decoy home.
        self.assertTrue((cache / "renderer").is_dir())
        self.assertFalse((self.home / ".cache").exists())

    def test_the_config_file_names_the_cache(self):
        cache = self.root / "from-config"
        self.configure(f"WINSTEAM_CACHE={cache}\n")

        self.assert_every_helper_uses(cache)

    def test_the_environment_outranks_the_config_file(self):
        cache = self.root / "from-environment"
        os.environ["WINSTEAM_CACHE"] = str(cache)
        self.configure(f"WINSTEAM_CACHE={self.root / 'from-config'}\n")

        self.assert_every_helper_uses(cache)

    def test_xdg_cache_home_is_honoured(self):
        os.environ["XDG_CACHE_HOME"] = str(self.root / "xdg")
        self.configure("")

        self.assert_every_helper_uses(self.root / "xdg" / "winsteam")

    def test_an_explicit_root_still_wins(self):
        other = self.root / "explicit"
        self.configure(f"WINSTEAM_CACHE={self.root / 'from-config'}\n")

        self.assertEqual(dxwrapper.runtime_root(other),
                         other / "dxwrapper" / dxwrapper.VERSION)
        self.assertEqual(vulkan_runtime.runtime_root(other),
                         other / "vulkan-runtime" / vulkan_runtime.VERSION)
        self.assertEqual(winsteam_vksumi.cache_root(other), other)


if __name__ == "__main__":
    unittest.main()
