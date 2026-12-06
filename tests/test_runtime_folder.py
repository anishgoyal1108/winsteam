"""The runtime is started from the home folder, whatever folder its caller stands in."""

import os
import signal
import subprocess
import sys
import unittest
from pathlib import Path

from tests import test_runtime_bwrap as stand_ins
from tests.test_runtime import make_runtime

ROOT = Path(__file__).resolve().parents[1]
APPID = stand_ins.APPID

# Writes down the folder it was started in, then runs what it was given.
ENTRY_POINT = """#!/bin/sh
pwd -P >> "{record}"
while [ "$1" != -- ]; do shift; done; shift
exec "$@"
"""

# Writes down what it was asked to run.
BUILD = """#!/bin/sh
# PROTON_NATIVE_STEAM: bypassing builtin steam.exe stub
printf '%s\\n' "$@" > "{given}"
exit 0
"""


class FolderCase(stand_ins.BwrapTestCase):
    def setUp(self):
        super().setUp()
        self.home = self.base / "user"
        self.home.mkdir()
        # Stands for an install under /usr: the runtime's container shares no such folder.
        self.install = self.base / "usr" / "lib" / "winsteam"
        self.install.mkdir(parents=True)


class StartTests(FolderCase):
    """The two ways a script starts a shell for the runtime, called by a shell that stands in the install."""

    STARTS = ("winsteam_run_shell", "winsteam_exec_shell")

    def asked(self, line, *args, **extra):
        return subprocess.run(
            ["sh", "-c", f'. "$1"; shift; {line}', "_", str(ROOT / "winsteam-env.sh"), *args],
            cwd=self.install, capture_output=True, text=True, timeout=30,
            env=self.environment(**extra))

    def test_each_start_is_made_from_the_home_folder(self):
        for start in self.STARTS:
            with self.subTest(start=start):
                result = self.asked(f'{start} "pwd -P"')

                self.assertEqual((result.stdout, result.stderr, result.returncode),
                                 (f"{self.home}\n", "", 0))

    def test_a_caller_that_goes_on_after_the_start_stays_where_it_was(self):
        result = self.asked('winsteam_run_shell "pwd -P"; pwd -P')

        self.assertEqual((result.stdout, result.stderr),
                         (f"{self.home}\n{self.install}\n", ""))

    def test_the_started_shell_is_the_callers_own_child(self):
        result = self.asked("winsteam_run_shell 'echo \"$PPID\"'; echo \"$$\"")

        started_by, caller = result.stdout.split()
        self.assertEqual(started_by, caller)

    def test_what_it_is_given_and_what_it_returns_come_through(self):
        script = 'printf "%s|%s" "$1" "$2"; echo said >&2; exit 7'

        returned = self.asked('winsteam_run_shell "$1" "a b" c; printf " then %s" "$?"', script)
        replaced = self.asked('winsteam_exec_shell "$1" "a b" c; printf " and went on"', script)

        self.assertEqual((returned.stdout, returned.stderr, returned.returncode),
                         ("a b|c then 7", "said\n", 0))
        self.assertEqual((replaced.stdout, replaced.stderr, replaced.returncode),
                         ("a b|c", "said\n", 7))

    def test_a_home_that_cannot_be_entered_leaves_the_start_where_the_caller_stands(self):
        for start in self.STARTS:
            with self.subTest(start=start):
                result = self.asked(f'{start} "pwd -P"', HOME=str(self.base / "gone"))

                self.assertEqual((result.stdout, result.stderr, result.returncode),
                                 (f"{self.install}\n", "", 0))

    def test_the_steam_flatpak_is_started_where_the_caller_stands(self):
        for start in self.STARTS:
            with self.subTest(start=start):
                result = self.asked(f'{start} "pwd -P"', WINSTEAM_FLATPAK="1")

                self.assertEqual((result.stdout, result.stderr), (f"{self.install}\n", ""))


class EntryPointTests(FolderCase):
    """Each script that starts the runtime, as it is, run from the install folder over a stand-in runtime."""

    CALLS = (("run-winsteam-safe.sh",), ("winsteam-url-handler.sh", "steam://open/games"),
             ("winsteam-run-in-prefix.sh", "notepad.exe"), ("install-prefix-graphics.sh",))

    def setUp(self):
        super().setUp()
        steam = self.base / "steam"
        runtime = make_runtime(steam / "winsteam-runtime" / "SteamLinuxRuntime_4")
        self.record = self.base / "runtime-folders"
        self.tool(runtime / "_v2-entry-point", ENTRY_POINT.format(record=self.record))
        build = steam / "compatibilitytools.d" / "a-build"
        build.mkdir(parents=True)
        self.given = self.base / "build-given"
        self.tool(build / "proton", BUILD.format(given=self.given))
        self.root = self.base / "state" / f"prefix-{APPID}"
        (self.root / "pfx" / "drive_c").mkdir(parents=True)
        (self.base / "modules").mkdir()
        (self.base / "modules" / "10-fits.sh").write_text("exit 0\n")
        self.processes = []
        self.addCleanup(self.reap)

    def reap(self):
        for process in self.processes:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()

    def script(self, name, *args, cwd=None, **extra):
        settings = dict(
            WINSTEAM_TOOL="a-build", SAFE_FORCE="1", WINSTEAM_CEF_MODE="software",
            WINSTEAM_PATCH_DIR=str(self.base / "modules"), WINSTEAM_HIDRAW_AUTO="0",
            WAYLANDDRV_PRIMARY_MONITOR="X-1")
        result = subprocess.run(
            ["sh", str(ROOT / name), *args], cwd=cwd or self.install, capture_output=True,
            text=True, timeout=60, env=self.environment(**{**settings, **extra}))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def folders(self):
        return self.record.read_text().splitlines() if self.record.exists() else []

    def handed_on(self):
        """The program the build was asked to run, and what followed it."""
        return self.given.read_text().splitlines()[1:]

    def a_client(self):
        """A process that counts as this prefix's client until the test ends."""
        process = subprocess.Popen(
            [sys.executable, "-I", "-c", "import time; time.sleep(60)"],
            env=dict(os.environ, STEAM_COMPAT_DATA_PATH=str(self.root)),
            start_new_session=True)
        self.processes.append(process)
        self.pid.write_text(f"{process.pid}\n")

    def test_each_of_them_starts_the_runtime_in_the_home_folder(self):
        self.a_client()

        for name, *args in self.CALLS:
            with self.subTest(script=name):
                self.record.unlink(missing_ok=True)

                self.script(name, *args)

                self.assertEqual(set(self.folders()), {str(self.home)})

    def test_none_of_them_moves_the_steam_flatpak(self):
        self.a_client()

        for name, *args in self.CALLS:
            with self.subTest(script=name):
                self.record.unlink(missing_ok=True)

                self.script(name, *args, WINSTEAM_FLATPAK="1")

                self.assertEqual(set(self.folders()), {str(self.install)})

    def test_a_program_named_from_the_callers_folder_is_handed_on_by_its_whole_path(self):
        downloads = self.base / "downloads"
        (downloads / "sub").mkdir(parents=True)
        for named in ("setup.exe", "./setup.exe", "sub/setup.exe"):
            (downloads / named).write_text("")
            with self.subTest(named=named):
                self.script("winsteam-run-in-prefix.sh", named, "/S", cwd=downloads)

                self.assertEqual(self.handed_on(),
                                 [str(downloads / named), "/S"])
                self.assertEqual(self.folders()[-1], str(self.home))

    def test_any_other_name_is_handed_on_as_it_was_given(self):
        elsewhere = self.base / "elsewhere" / "tool.exe"
        elsewhere.parent.mkdir()
        elsewhere.write_text("")

        for named in (r"C:\tool.exe", "notepad.exe", str(elsewhere), "sub/absent.exe"):
            with self.subTest(named=named):
                self.script("winsteam-run-in-prefix.sh", named, "notes.txt")

                self.assertEqual(self.handed_on(), [named, "notes.txt"])


if __name__ == "__main__":
    unittest.main()
