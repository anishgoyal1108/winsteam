"""The launch scripts start the build WinSteam is configured for, from where
it is installed.

WINSTEAM_COMPAT_DIR is a setting of its own: the updater installs into it and
the launch gate checks the build there. The four scripts that start Proton
spelled the path out as <Steam root>/compatibilitytools.d/<name> instead, so
with the two apart they started whatever build of that name was under the
Steam root, or nothing. Found 2026-11-26 when a sandbox client was about to
run the user's own build.
"""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ("run-winsteam-safe.sh", "winsteam-run-in-prefix.sh",
           "winsteam-url-handler.sh", "install-prefix-graphics.sh")
# What patches/10-proton-native-steam.sh leaves in a proton script, in a
# stand-in that says which copy of itself was started and with what.
PROTON = ('#!/bin/sh\n'
          '# PROTON_NATIVE_STEAM: bypassing builtin steam.exe stub\n'
          'echo "STARTED {where} $*"\n')


class LaunchUsesTheConfiguredToolDirectoryTests(unittest.TestCase):

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        # A build of the same name in both places: the one under the Steam
        # root is the one that must not be started.
        for where, parent in (("steam-root", self.home / "steam"
                               / "compatibilitytools.d"),
                              ("compat-dir", self.home / "elsewhere")):
            tool = parent / "a-build"
            tool.mkdir(parents=True)
            proton = tool / "proton"
            proton.write_text(PROTON.format(where=where))
            proton.chmod(0o755)
        # A runtime winsteam_runtime_healthy() accepts, whose entry point
        # runs what follows "--".
        runtime = self.home / "runtime"
        (runtime / "pressure-vessel" / "bin").mkdir(parents=True)
        wrap = runtime / "pressure-vessel" / "bin" / "pressure-vessel-wrap"
        wrap.write_text("#!/bin/sh\n")
        wrap.chmod(0o755)
        platform = runtime / "x_platform_1"
        (platform / "files").mkdir(parents=True)
        (platform / "files" / "a").write_text("")
        (platform / "usr-mtree.txt.gz").write_text("")
        entry = runtime / "_v2-entry-point"
        entry.write_text('#!/bin/sh\n'
                         'while [ "$1" != -- ]; do shift; done; shift\n'
                         'exec "$@"\n')
        entry.chmod(0o755)
        (self.home / "state" / "prefix-1" / "pfx").mkdir(parents=True)
        # One module that fits everything, so the launch gate has an answer.
        (self.home / "modules").mkdir()
        (self.home / "modules" / "10-fits.sh").write_text("exit 0\n")

    def _run(self, script, *args, **extra):
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("WINSTEAM_")}
        environment.update({
            "HOME": str(self.home),
            "WINSTEAM_HOME": str(ROOT),
            "WINSTEAM_CONFIG": str(self.home / "config"),
            "WINSTEAM_STATE": str(self.home / "state"),
            "WINSTEAM_CACHE": str(self.home / "cache"),
            "WINSTEAM_STEAM_ROOT": str(self.home / "steam"),
            "WINSTEAM_FLATPAK": "0",
            "WINSTEAM_COMPAT_DIR": str(self.home / "elsewhere"),
            "WINSTEAM_TOOL": "a-build",
            "WINSTEAM_RUNTIME_DIR": str(self.home / "runtime"),
            "WINSTEAM_APPID": "1",
            "WINSTEAM_PATCH_DIR": str(self.home / "modules"),
            "WINSTEAM_COMPAT_INDEX_URL": "off",
            "WINSTEAM_CEF_MODE": "software",
            "WINSTEAM_HIDRAW_AUTO": "0",
            "SAFE_FORCE": "1",
        })
        environment.update(extra)
        return subprocess.run(["sh", str(ROOT / script), *args],
                              capture_output=True, text=True, timeout=60,
                              env=environment)

    def _log(self, name):
        return (self.home / "state" / "logs" / name).read_text()

    def test_a_program_in_the_prefix_runs_on_the_build_in_the_compat_dir(self):
        result = self._run("winsteam-run-in-prefix.sh", r"C:\tool.exe", "/S")

        self.assertEqual(result.stdout.strip(),
                         r"STARTED compat-dir run C:\tool.exe /S",
                         result.stderr)

    def test_the_client_starts_on_the_build_in_the_compat_dir(self):
        result = self._run("run-winsteam-safe.sh")

        self.assertIn("exited", result.stdout, result.stderr)
        log = self._log("winsteam-safe.log")
        self.assertIn("STARTED compat-dir waitforexitandrun", log)
        self.assertIn("steam.exe -cef-disable-gpu", log)
        self.assertNotIn("steam-root", log)

    def test_the_renderer_overrides_are_set_through_the_build_in_the_compat_dir(self):
        self._run("install-prefix-graphics.sh")

        log = self._log("install-prefix-graphics.log")
        self.assertIn("STARTED compat-dir runinprefix reg.exe add", log)
        self.assertNotIn("steam-root", log)

    def test_the_default_place_is_still_under_the_steam_root(self):
        result = self._run("winsteam-run-in-prefix.sh", r"C:\tool.exe",
                           WINSTEAM_COMPAT_DIR="")

        self.assertEqual(result.stdout.strip(),
                         r"STARTED steam-root run C:\tool.exe", result.stderr)

    def test_no_launch_script_spells_the_directory_out(self):
        # The link handler only starts Proton when a client is already up,
        # which a test cannot arrange; this is what guards its line.
        for name in SCRIPTS:
            with self.subTest(script=name):
                text = (ROOT / name).read_text()
                code = "\n".join(line for line in text.splitlines()
                                 if not line.lstrip().startswith("#"))
                self.assertNotIn("compatibilitytools.d", code)
                self.assertIn('TOOL="$WINSTEAM_TOOL_DIR"', code)
                self.assertIn('"$TOOL/proton" ', code)


if __name__ == "__main__":
    unittest.main()
