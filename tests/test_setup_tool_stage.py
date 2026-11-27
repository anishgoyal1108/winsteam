"""Setup's "Installing the Proton build" stage: which build it asks for.

Until 2026-11-26 a run that named no build asked for the one in
patches/supported-tag. With two builds on the whitelist that became visible:
a re-run of setup on an install that used the other one called the updater
for the file's build ("installing requested release", which nobody had
requested), and with the network down the re-run failed at "could not
install the compat tool" although a working build was installed.

The scripts run from a copy in which winsteam-update.sh is a stub that
records how it was called and leaves behind what a real install would.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_runtime import make_runtime

ROOT = Path(__file__).resolve().parents[1]
STAGE = ["run", "--tool", "--no-patches", "--no-prefix", "--no-client",
         "--no-library", "--no-graphics", "--no-desktop"]
PROTON = "# PROTON_NATIVE_STEAM: bypassing builtin steam.exe stub\n"
UPDATER = """#!/bin/sh
printf '%s\\n' "$*" >> "{record}"
[ "$1" = update ] || exit 0
tag=${{2:-newest-on-the-whitelist}}
mkdir -p "$WINSTEAM_COMPAT_DIR/$tag"
printf '%s' '{proton}' > "$WINSTEAM_COMPAT_DIR/$tag/proton"
echo "1700000000 $tag" > "$WINSTEAM_COMPAT_DIR/$tag/version"
echo "WINSTEAM_TOOL=$tag" > "$WINSTEAM_CONFIG"
"""


class ToolStageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.home = self.base / "winsteam"
        (self.home / "patches").mkdir(parents=True)
        for name in ("winsteam-setup.sh", "winsteam-env.sh",
                     "winsteam-runtime.sh"):
            shutil.copy2(ROOT / name, self.home / name)
        shutil.copy2(ROOT / "patches" / "steam-runtimes.tsv",
                     self.home / "patches" / "steam-runtimes.tsv")
        self.record = self.base / "updater-calls"
        stub = self.home / "winsteam-update.sh"
        stub.write_text(UPDATER.format(record=self.record,
                                       proton=PROTON.strip()))
        stub.chmod(0o755)
        self.steam = self.base / "steam"
        self.compat = self.steam / "compatibilitytools.d"
        self.compat.mkdir(parents=True)
        make_runtime(self.steam / "winsteam-runtime" / "SteamLinuxRuntime_4")
        self.config = self.base / "config"

    def install(self, tag):
        (self.compat / tag).mkdir()
        (self.compat / tag / "proton").write_text(PROTON)
        (self.compat / tag / "version").write_text(f"1700000000 {tag}\n")
        self.config.write_text(f"WINSTEAM_TOOL={tag}\n")

    def setup(self, *args):
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("WINSTEAM_")}
        environment.update({
            "HOME": str(self.base / "user"),
            "XDG_DATA_HOME": str(self.base / "user" / "share"),
            "WINSTEAM_HOME": str(self.home),
            "WINSTEAM_CONFIG": str(self.config),
            "WINSTEAM_STATE": str(self.base / "state"),
            "WINSTEAM_CACHE": str(self.base / "cache"),
            "WINSTEAM_STEAM_ROOT": str(self.steam),
            "WINSTEAM_APPID": "7777777",
            "WINSTEAM_COMPAT_INDEX_URL": "off",
        })
        return subprocess.run(
            ["sh", str(self.home / "winsteam-setup.sh"), *STAGE, *args],
            capture_output=True, text=True, timeout=60, env=environment)

    def calls(self):
        if not self.record.exists():
            return []
        return [line for line in self.record.read_text().splitlines()
                if line.split()[:1] == ["update"]]

    def configured(self):
        return self.config.read_text().strip()

    def test_a_run_that_names_no_build_keeps_the_one_in_use(self):
        self.install("the-older-whitelisted-build")

        result = self.setup()

        self.assertEqual(self.calls(), [], result.stdout)
        self.assertIn("already installed", result.stdout)
        self.assertNotIn("installing requested release", result.stdout)
        self.assertEqual(self.configured(),
                         "WINSTEAM_TOOL=the-older-whitelisted-build")

    def test_a_build_found_installed_is_written_down_when_no_build_is_named(self):
        # After a reset the config is gone and the build is still on disk.
        self.install("found-on-disk")
        self.config.unlink()

        result = self.setup()

        self.assertEqual(self.calls(), [], result.stdout)
        self.assertIn("already installed", result.stdout)
        self.assertIn("recorded WINSTEAM_TOOL=found-on-disk", result.stdout)
        self.assertEqual(self.configured(), "WINSTEAM_TOOL=found-on-disk")

    def test_the_line_is_added_below_what_the_config_already_holds(self):
        # The wizard writes the prefix and the libraries before setup runs,
        # and a file written by hand may not end its last line.
        self.install("found-on-disk")
        self.config.write_text("# mine\nWINSTEAM_LIBRARIES=")

        result = self.setup("--tool-tag=found-on-disk")

        self.assertEqual(self.calls(), [], result.stdout)
        self.assertEqual(
            self.config.read_text(),
            "# mine\nWINSTEAM_LIBRARIES=\nWINSTEAM_TOOL=found-on-disk\n")

    def test_a_config_that_names_the_build_is_left_as_it_is(self):
        self.install("in-use")
        self.config.write_text("WINSTEAM_TOOL=in-use\nWINSTEAM_WAYLAND=1\n")

        result = self.setup()

        self.assertNotIn("recorded WINSTEAM_TOOL", result.stdout)
        self.assertEqual(self.config.read_text(),
                         "WINSTEAM_TOOL=in-use\nWINSTEAM_WAYLAND=1\n")

    def test_with_nothing_installed_the_updater_is_left_to_choose(self):
        result = self.setup()

        self.assertEqual(self.calls(), ["update"], result.stdout)
        self.assertNotIn("installing requested release", result.stdout)
        self.assertEqual(self.configured(),
                         "WINSTEAM_TOOL=newest-on-the-whitelist")

    def test_a_named_build_replaces_the_one_in_use(self):
        self.install("in-use")

        result = self.setup("--tool-tag=asked-for")

        self.assertEqual(self.calls(), ["update asked-for"], result.stdout)
        self.assertIn("installing requested release: asked-for", result.stdout)
        self.assertEqual(self.configured(), "WINSTEAM_TOOL=asked-for")

    def test_naming_the_build_in_use_installs_nothing(self):
        self.install("in-use")

        result = self.setup("--tool-tag=in-use")

        self.assertEqual(self.calls(), [], result.stdout)
        self.assertIn("already installed", result.stdout)


if __name__ == "__main__":
    unittest.main()
