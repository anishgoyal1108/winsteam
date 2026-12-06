"""Where AppArmor refuses user namespaces to the runtime's own bubblewrap, the distribution's is used."""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_runtime import make_runtime
from tests.test_setup_stages import SetupStagesTestCase

ROOT = Path(__file__).resolve().parents[1]
APPID = "7777772"
SWITCH = Path("proc/sys/kernel/apparmor_restrict_unprivileged_userns")
BWRAP = Path("usr/bin/bwrap")
UNSET = "<unset>"
# Prints the bubblewrap a runtime started here would be told to use.
SAYS = "printf %s \"${PRESSURE_VESSEL_BWRAP-<unset>}\""

# Writes down its verb and the bubblewrap it was told to use, then runs what it was given.
ENTRY_POINT = """#!/bin/sh
printf '%s %s\\n' "${{1#--verb=}}" "${{PRESSURE_VESSEL_BWRAP-<unset>}}" >> "{record}"
while [ "$1" != -- ]; do shift; done; shift
exec "$@"
"""

BUILD = """#!/bin/sh
# PROTON_NATIVE_STEAM: bypassing builtin steam.exe stub
exit 0
"""

# Writes down its options and the bubblewrap in its own environment, then runs the sandbox's shell here.
SANDBOX = """#!/bin/sh
[ "$1" = run ] || exit 0
shift
options=""
while :; do
    case "$1" in
        --env=*) export "${{1#--env=}}"; options="$options $1"; shift ;;
        --command=sh) shift ;;
        *) break ;;
    esac
done
printf '%s|%s|%s\\n' "$1" "$options" "${{PRESSURE_VESSEL_BWRAP-<unset>}}" >> "{calls}"
shift
exec sh "$@"
"""

# The one client there is, while the test keeps it.
PGREP = """#!/bin/sh
[ "$*" = "-x steam.exe" ] || exit 1
cat "{pid}" 2>/dev/null || exit 1
"""


def restrict(system, value="1", end="\n"):
    """A system whose AppArmor switch for unprivileged user namespaces reads value."""
    (system / SWITCH).parent.mkdir(parents=True, exist_ok=True)
    (system / SWITCH).write_text(value + end)


def shells():
    """Every shell of this system a script of the tree may be run by."""
    return [shell for shell in ("sh", "bash", "dash") if shutil.which(shell)]


def reads_one(path):
    """Whether the kernel serves the single digit 1 there."""
    try:
        return path.is_file() and path.read_bytes() == b"1\n"
    except OSError:
        return False


def give_bwrap(system, mode=0o755):
    """The distribution's bubblewrap, where its package puts it."""
    (system / BWRAP).parent.mkdir(parents=True, exist_ok=True)
    (system / BWRAP).write_text("#!/bin/sh\n")
    (system / BWRAP).chmod(mode)
    return str(system / BWRAP)


class BwrapTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.system = self.base / "system"
        self.system.mkdir()
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.calls = self.base / "sandbox-calls"
        self.tool(self.bin / "flatpak", SANDBOX.format(calls=self.calls))
        self.pid = self.base / "client.pid"
        self.tool(self.bin / "pgrep", PGREP.format(pid=self.pid))

    def tool(self, path, text):
        path.write_text(text)
        path.chmod(0o755)

    def environment(self, **extra):
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("WINSTEAM_") and key != "PRESSURE_VESSEL_BWRAP"}
        environment.update({
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(self.base / "user"),
            "XDG_CONFIG_HOME": str(self.base / "user" / "config"),
            "XDG_DATA_HOME": str(self.base / "user" / "share"),
            "WINSTEAM_HOME": str(ROOT),
            "WINSTEAM_CONFIG": str(self.base / "config"),
            "WINSTEAM_STATE": str(self.base / "state"),
            "WINSTEAM_CACHE": str(self.base / "cache"),
            "WINSTEAM_LOG_DIR": str(self.base / "logs"),
            "WINSTEAM_STEAM_ROOT": str(self.base / "steam"),
            "WINSTEAM_APPID": APPID,
            "WINSTEAM_FLATPAK": "0",
            "WINSTEAM_COMPAT_INDEX_URL": "off",
            "WINSTEAM_TOOLS_LIBRARY": "off",
            "WINSTEAM_BWRAP_ROOT": str(self.system),
        })
        for key, value in extra.items():
            if value is None:
                environment.pop(key, None)
            else:
                environment[key] = value
        return environment


class RuntimeShellTests(BwrapTestCase):
    """The two ways a script starts a shell for the runtime, sourced from the environment file."""

    STARTS = ("winsteam_run_shell", "winsteam_exec_shell")

    def told(self, start, **extra):
        result = subprocess.run(
            ["sh", "-c", f'. "$1"; {start} "$2"', "_", str(ROOT / "winsteam-env.sh"), SAYS],
            capture_output=True, text=True, timeout=30, env=self.environment(**extra))
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        return result.stdout

    def answers(self, shell, asks="winsteam_userns_restricted; printf %s $?"):
        """What a shell that refuses unset names prints after asking whether the system restricts."""
        result = subprocess.run(
            [shell, "-u", "-c", f'. "$1"; {asks}', "_", str(ROOT / "winsteam-env.sh"),
             str(self.system / SWITCH)],
            capture_output=True, text=True, timeout=30, env=self.environment())
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        return result.stdout

    def test_a_switch_that_ends_without_a_newline_restricts_all_the_same(self):
        restrict(self.system, end="")
        bwrap = give_bwrap(self.system)

        for start in self.STARTS:
            with self.subTest(start=start):
                self.assertEqual(self.told(start), bwrap)

    def test_every_shell_reads_a_switch_without_a_newline(self):
        restrict(self.system, end="")

        for shell in shells():
            with self.subTest(shell=shell):
                self.assertEqual(self.answers(shell), "0")

    def test_a_value_the_kernel_serves_is_read_like_one_in_a_file(self):
        served = next((path for folder in ("kernel", "fs")
                       for path in sorted(Path("/proc/sys", folder).glob("*"))
                       if reads_one(path)), None)
        if served is None:
            self.skipTest("no kernel setting here reads 1")
        (self.system / SWITCH).parent.mkdir(parents=True)
        (self.system / SWITCH).symlink_to(served)

        for shell in shells():
            with self.subTest(shell=shell, served=str(served)):
                self.assertEqual(self.answers(shell), "0")

    def test_a_switch_without_a_newline_that_reads_anything_else_is_left_alone(self):
        give_bwrap(self.system)

        for value in ("0", "10", "11", ""):
            restrict(self.system, value, end="")
            for start in self.STARTS:
                with self.subTest(switch=value, start=start):
                    self.assertEqual(self.told(start), UNSET)

    def test_no_switch_is_no_restriction_in_any_shell(self):
        for shell in shells():
            with self.subTest(shell=shell):
                self.assertEqual(self.answers(shell), "1")

    def test_a_switch_that_goes_away_restricts_no_longer(self):
        twice = ('winsteam_userns_restricted; printf %s $?; rm "$2"; '
                 "winsteam_userns_restricted; printf %s $?")

        for shell in shells():
            with self.subTest(shell=shell):
                restrict(self.system)
                self.assertEqual(self.answers(shell, twice), "01")

    def test_a_restricted_system_with_the_distributions_bubblewrap_uses_it(self):
        restrict(self.system)
        bwrap = give_bwrap(self.system)

        for start in self.STARTS:
            with self.subTest(start=start):
                self.assertEqual(self.told(start), bwrap)

    def test_a_restricted_system_without_it_is_left_to_the_runtime(self):
        restrict(self.system)

        for start in self.STARTS:
            with self.subTest(start=start):
                self.assertEqual(self.told(start), UNSET)

    def test_a_file_there_that_cannot_be_run_is_not_named(self):
        restrict(self.system)
        give_bwrap(self.system, mode=0o644)

        for start in self.STARTS:
            with self.subTest(start=start):
                self.assertEqual(self.told(start), UNSET)

    def test_a_system_that_does_not_restrict_is_left_alone(self):
        give_bwrap(self.system)

        for value in (None, "0", "", "10"):
            if value is not None:
                restrict(self.system, value)
            for start in self.STARTS:
                with self.subTest(switch=value, start=start):
                    self.assertEqual(self.told(start), UNSET)

    def test_a_bubblewrap_the_user_named_is_kept(self):
        restrict(self.system)
        give_bwrap(self.system)

        for start in self.STARTS:
            with self.subTest(start=start):
                self.assertEqual(self.told(start, PRESSURE_VESSEL_BWRAP="/opt/their/bwrap"),
                                 "/opt/their/bwrap")

    def test_an_empty_one_counts_as_none(self):
        restrict(self.system)
        bwrap = give_bwrap(self.system)

        for start in self.STARTS:
            with self.subTest(start=start):
                self.assertEqual(self.told(start, PRESSURE_VESSEL_BWRAP=""), bwrap)

    def test_the_steam_flatpak_is_started_without_it(self):
        restrict(self.system)
        give_bwrap(self.system)

        for start in self.STARTS:
            with self.subTest(start=start):
                self.calls.unlink(missing_ok=True)

                self.assertEqual(self.told(start, WINSTEAM_FLATPAK="1"), UNSET)
                self.assertEqual(self.calls.read_text(),
                                 f"com.valvesoftware.Steam||{UNSET}\n")

    def test_sourcing_the_file_names_none(self):
        restrict(self.system)
        give_bwrap(self.system)

        result = subprocess.run(
            ["sh", "-c", f'. "$1"; {SAYS}', "_", str(ROOT / "winsteam-env.sh")],
            capture_output=True, text=True, timeout=30, env=self.environment())

        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, UNSET, ""))

    def test_with_no_other_root_named_the_kernels_switch_and_the_systems_bubblewrap_are_read(self):
        result = subprocess.run(
            ["sh", "-c", '. "$1"; printf "%s\n%s" "$WINSTEAM_USERNS_SWITCH" "$WINSTEAM_HOST_BWRAP"',
             "_", str(ROOT / "winsteam-env.sh")],
            capture_output=True, text=True, timeout=30,
            env=self.environment(WINSTEAM_BWRAP_ROOT=None))

        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(result.stdout, f"/{SWITCH}\n/{BWRAP}")

    def test_with_no_other_root_named_this_machine_decides(self):
        try:
            restricted = Path("/", SWITCH).read_text().strip() == "1"
        except OSError:
            restricted = False
        there = restricted and os.access(Path("/", BWRAP), os.X_OK)

        for start in self.STARTS:
            with self.subTest(start=start):
                self.assertEqual(self.told(start, WINSTEAM_BWRAP_ROOT=None),
                                 str(Path("/", BWRAP)) if there else UNSET)


class EntryPointTests(BwrapTestCase):
    """Each script that starts the runtime, as it is, over a runtime and a build that only take notes."""

    CALLS = (("run-winsteam-safe.sh",), ("winsteam-url-handler.sh", "steam://open/games"),
             ("winsteam-run-in-prefix.sh", "notepad.exe"), ("install-prefix-graphics.sh",))

    def setUp(self):
        super().setUp()
        steam = self.base / "steam"
        runtime = make_runtime(steam / "winsteam-runtime" / "SteamLinuxRuntime_4")
        self.record = self.base / "runtime-starts"
        self.tool(runtime / "_v2-entry-point", ENTRY_POINT.format(record=self.record))
        build = steam / "compatibilitytools.d" / "a-build"
        build.mkdir(parents=True)
        self.tool(build / "proton", BUILD)
        self.root = self.base / "state" / f"prefix-{APPID}"
        (self.root / "pfx" / "drive_c").mkdir(parents=True)
        (self.base / "modules").mkdir()
        (self.base / "modules" / "10-fits.sh").write_text("exit 0\n")
        restrict(self.system)
        self.bwrap = give_bwrap(self.system)
        self.processes = []
        self.addCleanup(self.reap)

    def reap(self):
        for process in self.processes:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()

    def script(self, name, *args, **extra):
        settings = dict(
            WINSTEAM_TOOL="a-build", SAFE_FORCE="1", WINSTEAM_CEF_MODE="software",
            WINSTEAM_PATCH_DIR=str(self.base / "modules"), WINSTEAM_HIDRAW_AUTO="0",
            WAYLANDDRV_PRIMARY_MONITOR="X-1")
        result = subprocess.run(
            ["sh", str(ROOT / name), *args], capture_output=True, text=True, timeout=60,
            env=self.environment(**{**settings, **extra}))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def starts(self):
        return self.record.read_text().splitlines() if self.record.exists() else []

    def a_client(self):
        """A process that counts as this prefix's client until the test ends."""
        process = subprocess.Popen(
            [sys.executable, "-I", "-c", "import time; time.sleep(60)"],
            env=dict(os.environ, STEAM_COMPAT_DATA_PATH=str(self.root)),
            start_new_session=True)
        self.processes.append(process)
        self.pid.write_text(f"{process.pid}\n")

    def test_the_client(self):
        result = self.script("run-winsteam-safe.sh")

        self.assertIn("exited", result.stdout)
        self.assertEqual(self.starts(), [f"waitforexitandrun {self.bwrap}"])

    def test_a_link_sent_to_the_running_client(self):
        self.a_client()

        self.script("winsteam-url-handler.sh", "steam://open/games")

        self.assertEqual(self.starts(), [f"runinprefix {self.bwrap}"])

    def test_a_program_run_in_the_prefix(self):
        self.script("winsteam-run-in-prefix.sh", "notepad.exe")

        self.assertEqual(self.starts(), [f"run {self.bwrap}"])

    def test_the_prefix_graphics_step(self):
        result = self.script("install-prefix-graphics.sh")

        self.assertIn("overrides set: 9", result.stdout)
        self.assertEqual(self.starts(), [f"runinprefix {self.bwrap}"] * 9)

    def test_each_of_them_names_it_where_the_switch_ends_without_a_newline(self):
        restrict(self.system, end="")
        self.a_client()

        for name, *args in self.CALLS:
            with self.subTest(script=name):
                self.record.unlink(missing_ok=True)

                self.script(name, *args)

                self.assertEqual({line.split(" ", 1)[1] for line in self.starts()}, {self.bwrap})

    def test_none_of_them_names_it_to_the_steam_flatpak(self):
        self.a_client()

        for name, *args in self.CALLS:
            with self.subTest(script=name):
                self.record.unlink(missing_ok=True)
                self.calls.unlink(missing_ok=True)

                self.script(name, *args, WINSTEAM_FLATPAK="1")

                self.assertEqual({line.split(" ", 1)[1] for line in self.starts()}, {UNSET})
                self.assertEqual(self.calls.read_text(),
                                 f"com.valvesoftware.Steam||{UNSET}\n")


class PreflightTests(SetupStagesTestCase):
    """What setup's dependency check says about bubblewrap on a system that restricts user namespaces."""

    def setUp(self):
        super().setUp()
        self.root = self.base / "root"
        self.root.mkdir()

    def preflight(self, **extra):
        return self.setup("preflight", WINSTEAM_BWRAP_ROOT=str(self.root), **extra)

    def about(self, result):
        return [line for line in result.stdout.splitlines() if "bubblewrap" in line]

    def test_a_restricted_system_without_it_is_told_the_package(self):
        restrict(self.root)

        result = self.preflight()

        said = (f"the package bubblewrap ({self.root / BWRAP} is not there, and AppArmor on "
                "this system refuses user namespaces to the Steam Linux Runtime's own copy)")
        self.assertEqual(self.about(result), [f"missing: {said}", f"@@DONE fail missing: {said}"])
        self.assertNotEqual(result.returncode, 0)

    def test_a_file_there_that_cannot_be_run_is_missing_all_the_same(self):
        restrict(self.root)
        give_bwrap(self.root, mode=0o644)

        result = self.preflight()

        self.assertEqual(len(self.about(result)), 2, result.stdout)
        self.assertNotEqual(result.returncode, 0)

    def test_a_restricted_system_with_it_is_told_which_one_the_runtime_gets(self):
        restrict(self.root)
        bwrap = give_bwrap(self.root)

        result = self.preflight()

        self.assertEqual(self.about(result), [
            f"  bubblewrap    : {bwrap} (AppArmor restricts user namespaces here)"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_switch_that_ends_without_a_newline_is_read_all_the_same(self):
        restrict(self.root, end="")
        bwrap = give_bwrap(self.root)

        result = self.preflight()

        self.assertEqual(self.about(result), [
            f"  bubblewrap    : {bwrap} (AppArmor restricts user namespaces here)"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_and_names_the_package_where_it_is_missing(self):
        restrict(self.root, end="")

        result = self.preflight()

        self.assertEqual(len(self.about(result)), 2, result.stdout)
        self.assertNotEqual(result.returncode, 0)

    def test_a_system_that_does_not_restrict_is_told_nothing(self):
        for value in (None, "0"):
            if value is not None:
                restrict(self.root, value)
            with self.subTest(switch=value):
                result = self.preflight()

                self.assertEqual(self.about(result), [])
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_bubblewrap_the_user_named_is_not_looked_for(self):
        restrict(self.root)

        result = self.preflight(PRESSURE_VESSEL_BWRAP="/opt/their/bwrap")

        self.assertEqual(self.about(result), [
            "  bubblewrap    : /opt/their/bwrap (AppArmor restricts user namespaces here)"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_steam_flatpak_does_not_need_it(self):
        restrict(self.root)
        self.script(self.bin / "flatpak", "exit 0")

        result = self.preflight(WINSTEAM_FLATPAK="1")

        self.assertEqual(self.about(result), [])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
