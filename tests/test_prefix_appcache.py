"""A prefix's Steam/appcache is the prefix's own, never the Linux client's.

Proton links <prefix>/drive_c/Program Files (x86)/Steam/appcache to the
appcache of the Steam install it is told about whenever it creates a prefix.
WinSteam then runs Valve's installer in that prefix, and the installer
removes the appcache it finds. Measured 2026-11-26 in a sandbox, and on the
developer's own Steam before that was understood: after `SteamSetup.exe /S`
the LINUX client's appcache directory was gone and the link dangled.

Nothing is installed here. The scripts run from a copy in which
winsteam-run-in-prefix.sh is a stand-in that behaves as the two programs
were seen to: wineboot leaves the link, the installer deletes through it.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_runtime import make_runtime

ROOT = Path(__file__).resolve().parents[1]
STEAM = Path("pfx") / "drive_c" / "Program Files (x86)" / "Steam"
# wineboot: the prefix, and Proton's link. Anything else is the installer:
# it removes whatever "appcache" leads to, then leaves a client behind.
STAND_IN = """#!/bin/sh
linux="$WINSTEAM_STEAM_ROOT/appcache"
if [ "$1" = wineboot ]; then
    mkdir -p "$WINSTEAM_STEAM_DIR" "$WINSTEAM_PREFIX/drive_c"
    ln -s "$linux" "$WINSTEAM_STEAM_DIR/appcache"
    exit 0
fi
if [ -L "$WINSTEAM_STEAM_DIR/appcache" ]; then
    rm -rf "$(readlink "$WINSTEAM_STEAM_DIR/appcache")"
else
    rm -rf "$WINSTEAM_STEAM_DIR/appcache"
fi
mkdir -p "$WINSTEAM_STEAM_DIR" && : > "$WINSTEAM_STEAM_DIR/Steam.exe"
"""


class AppcacheTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.steam = self.base / "steam"
        self.linux = self.steam / "appcache"
        (self.linux / "librarycache").mkdir(parents=True)
        (self.linux / "appinfo.vdf").write_text("the Linux client's\n")
        make_runtime(self.steam / "winsteam-runtime" / "SteamLinuxRuntime_4")
        self.prefix = self.base / "state" / "prefix-7777777"
        self.own = self.prefix / STEAM / "appcache"

    def environment(self, home=ROOT, **extra):
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("WINSTEAM_")}
        environment.update({
            "HOME": str(self.base / "user"),
            "XDG_DATA_HOME": str(self.base / "user" / "share"),
            "WINSTEAM_HOME": str(home),
            "WINSTEAM_CONFIG": str(self.base / "config"),
            "WINSTEAM_STATE": str(self.base / "state"),
            "WINSTEAM_CACHE": str(self.base / "cache"),
            "WINSTEAM_STEAM_ROOT": str(self.steam),
            "WINSTEAM_FLATPAK": "0",
            "WINSTEAM_APPID": "7777777",
            "WINSTEAM_COMPAT_INDEX_URL": "off",
        })
        environment.update(extra)
        return environment

    def link(self, target=None):
        self.own.parent.mkdir(parents=True, exist_ok=True)
        (self.prefix / "pfx" / "drive_c").mkdir(parents=True, exist_ok=True)
        self.own.symlink_to(target or self.linux)

    def assertLinuxCacheIntact(self):
        self.assertEqual((self.linux / "appinfo.vdf").read_text(),
                         "the Linux client's\n")
        self.assertTrue((self.linux / "librarycache").is_dir())


class OwnAppcacheTests(AppcacheTestCase):
    """winsteam_own_appcache, the one function everything calls."""

    def own_appcache(self):
        return subprocess.run(
            ["sh", "-c", f'. "{ROOT}/winsteam-env.sh" && winsteam_own_appcache'],
            capture_output=True, text=True, timeout=30,
            env=self.environment())

    def test_the_link_becomes_a_directory_and_its_target_is_not_touched(self):
        self.link()

        result = self.own_appcache()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.own.is_symlink())
        self.assertTrue(self.own.is_dir())
        self.assertEqual(list(self.own.iterdir()), [])
        self.assertLinuxCacheIntact()

    def test_a_link_to_nothing_becomes_a_directory_too(self):
        # What the installer leaves: the Windows client would create the
        # Linux client's appcache through it and move in.
        self.link(self.base / "gone")

        self.own_appcache()

        self.assertFalse(self.own.is_symlink())
        self.assertTrue(self.own.is_dir())
        self.assertFalse((self.base / "gone").exists())

    def test_a_directory_of_the_prefixs_own_is_left_alone(self):
        self.own.mkdir(parents=True)
        (self.own / "appinfo.vdf").write_text("the Windows client's\n")

        self.own_appcache()

        self.assertEqual((self.own / "appinfo.vdf").read_text(),
                         "the Windows client's\n")

    def test_nothing_is_created_where_there_is_no_client_folder(self):
        self.assertEqual(self.own_appcache().returncode, 0)
        self.assertFalse(self.prefix.exists())

    def test_a_prefix_without_the_clients_folder_gets_nothing_either(self):
        (self.prefix / "pfx" / "drive_c").mkdir(parents=True)

        self.assertEqual(self.own_appcache().returncode, 0)
        self.assertFalse((self.prefix / STEAM).exists())

    def test_a_client_folder_with_no_appcache_gets_an_empty_one(self):
        # What the installer leaves. With nothing there, Proton makes its
        # link at the next start.
        (self.prefix / STEAM).mkdir(parents=True)
        (self.prefix / STEAM / "Steam.exe").write_bytes(b"MZ")

        result = self.own_appcache()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.own.is_dir())
        self.assertFalse(self.own.is_symlink())
        self.assertEqual(list(self.own.iterdir()), [])
        self.assertLinuxCacheIntact()


class SetupTests(AppcacheTestCase):
    def setUp(self):
        super().setUp()
        self.home = self.base / "winsteam"
        (self.home / "patches").mkdir(parents=True)
        for name in ("winsteam-setup.sh", "winsteam-env.sh",
                     "winsteam-runtime.sh"):
            shutil.copy2(ROOT / name, self.home / name)
        shutil.copy2(ROOT / "patches" / "steam-runtimes.tsv",
                     self.home / "patches" / "steam-runtimes.tsv")
        stand_in = self.home / "winsteam-run-in-prefix.sh"
        stand_in.write_text(STAND_IN)
        stand_in.chmod(0o755)
        (self.home / "SteamSetup.exe").write_bytes(b"MZ" + bytes(4000))
        # The client stage polls with `sleep 2`.
        self.bin = self.base / "bin"
        self.bin.mkdir()
        (self.bin / "sleep").write_text("#!/bin/sh\nexit 0\n")
        (self.bin / "sleep").chmod(0o755)

    def setup(self, *stages):
        args = ["run", "--no-tool", "--no-patches", "--no-library",
                "--no-graphics", "--no-desktop", *stages]
        return subprocess.run(
            ["sh", str(self.home / "winsteam-setup.sh"), *args],
            capture_output=True, text=True, timeout=60,
            env=self.environment(
                home=self.home,
                PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}"))

    def test_a_new_prefix_and_the_installer_leave_the_linux_cache_alone(self):
        result = self.setup("--prefix", "--client")

        self.assertIn("running the installer silently", result.stdout)
        self.assertTrue((self.prefix / STEAM / "Steam.exe").is_file(),
                        result.stdout)
        self.assertLinuxCacheIntact()
        self.assertFalse(self.own.is_symlink())
        # The installer took the directory away. It is back, or the first
        # start is where Proton links it.
        self.assertTrue(self.own.is_dir())
        self.assertEqual(list(self.own.iterdir()), [])

    def test_the_link_is_gone_as_soon_as_the_prefix_exists(self):
        self.setup("--prefix", "--no-client")

        self.assertTrue((self.prefix / "pfx" / "drive_c").is_dir())
        self.assertFalse(self.own.is_symlink())
        self.assertTrue(self.own.is_dir())
        self.assertLinuxCacheIntact()

    def test_the_installer_alone_on_a_prefix_that_still_has_the_link(self):
        self.link()

        result = self.setup("--no-prefix", "--client")

        self.assertIn("running the installer silently", result.stdout)
        self.assertLinuxCacheIntact()


class LaunchTests(AppcacheTestCase):
    """A prefix set up before the fix still holds the link."""

    def setUp(self):
        super().setUp()
        tool = self.steam / "compatibilitytools.d" / "a-build"
        tool.mkdir(parents=True)
        (tool / "proton").write_text(
            "#!/bin/sh\n# PROTON_NATIVE_STEAM: bypassing builtin steam.exe stub\n"
            'echo "STARTED $*"\n')
        (tool / "proton").chmod(0o755)
        runtime = self.steam / "winsteam-runtime" / "SteamLinuxRuntime_4"
        (runtime / "_v2-entry-point").write_text(
            '#!/bin/sh\nwhile [ "$1" != -- ]; do shift; done; shift\nexec "$@"\n')
        (runtime / "_v2-entry-point").chmod(0o755)
        (self.base / "modules").mkdir()
        (self.base / "modules" / "10-fits.sh").write_text("exit 0\n")
        self.link()

    def run_script(self, name, *args):
        return subprocess.run(
            ["sh", str(ROOT / name), *args],
            capture_output=True, text=True, timeout=60,
            env=self.environment(
                WINSTEAM_TOOL="a-build", SAFE_FORCE="1",
                WINSTEAM_PATCH_DIR=str(self.base / "modules"),
                WINSTEAM_CEF_MODE="software", WINSTEAM_HIDRAW_AUTO="0"))

    def test_the_client_never_starts_with_the_link_in_place(self):
        result = self.run_script("run-winsteam-safe.sh")

        self.assertIn("exited", result.stdout, result.stderr)
        self.assertFalse(self.own.is_symlink())
        self.assertTrue(self.own.is_dir())
        self.assertLinuxCacheIntact()

    def test_neither_does_a_program_run_in_the_prefix(self):
        result = self.run_script("winsteam-run-in-prefix.sh", r"C:\tool.exe")

        self.assertIn(r"STARTED run C:\tool.exe", result.stdout, result.stderr)
        self.assertFalse(self.own.is_symlink())
        self.assertLinuxCacheIntact()


# What Proton's own script does at every start (create_symlink): a link where
# nothing is in the way, a link made again where one was, a real directory
# left alone. Then the "client" writes its cache.
PROTON_AS_MEASURED = """#!/bin/sh
# PROTON_NATIVE_STEAM: bypassing builtin steam.exe stub
a="$STEAM_COMPAT_DATA_PATH/pfx/drive_c/Program Files (x86)/Steam/appcache"
linux="$STEAM_COMPAT_CLIENT_INSTALL_PATH/appcache"
if [ -L "$a" ]; then rm -f "$a"; ln -s "$linux" "$a"
elif [ ! -e "$a" ]; then ln -s "$linux" "$a"
fi
echo "the Windows client's" > "$a/appinfo.vdf"
echo "STARTED $*"
"""


class FirstStartTests(LaunchTests):
    """A prefix as first-time setup's installer leaves it: no appcache."""

    def setUp(self):
        super().setUp()
        self.own.unlink()
        (self.prefix / STEAM / "Steam.exe").write_bytes(b"MZ")
        proton = self.steam / "compatibilitytools.d" / "a-build" / "proton"
        proton.write_text(PROTON_AS_MEASURED)

    def assertOwnCache(self):
        self.assertFalse(self.own.is_symlink())
        self.assertEqual((self.own / "appinfo.vdf").read_text(),
                         "the Windows client's\n")
        self.assertLinuxCacheIntact()

    def test_the_first_start_keeps_its_cache_in_the_prefix(self):
        result = self.run_script("run-winsteam-safe.sh")

        self.assertIn("exited", result.stdout, result.stderr)
        self.assertOwnCache()

    def test_so_does_the_first_program_run_in_the_prefix(self):
        result = self.run_script("winsteam-run-in-prefix.sh", r"C:\tool.exe")

        self.assertIn("STARTED run", result.stdout, result.stderr)
        self.assertOwnCache()

    def test_the_stand_in_links_as_proton_does_when_nothing_owns_the_place(self):
        # The stand-in on its own, so the two tests above cannot pass
        # because it never links.
        proton = self.steam / "compatibilitytools.d" / "a-build" / "proton"
        subprocess.run(
            ["sh", str(proton)], check=True, capture_output=True,
            env={**os.environ,
                 "STEAM_COMPAT_DATA_PATH": str(self.prefix),
                 "STEAM_COMPAT_CLIENT_INSTALL_PATH": str(self.steam)})

        self.assertTrue(self.own.is_symlink())
        self.assertEqual((self.linux / "appinfo.vdf").read_text(),
                         "the Windows client's\n")


if __name__ == "__main__":
    unittest.main()
