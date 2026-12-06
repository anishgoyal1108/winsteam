"""A Proton start beside a running client leaves the client's Proton log alone."""

import importlib.util
import os
import signal
import subprocess
import unittest
from pathlib import Path

from tests.test_launch_preload import LaunchCase, executable

ROOT = Path(__file__).resolve().parents[1]

# What Proton does with its log: settings apply unless the environment has the name; remove, then reopen.
LOGGING = """settings = base + "/user-settings"
if "PROTON_LOG" not in os.environ and os.path.exists(settings):
    os.environ["PROTON_LOG"] = open(settings).read().strip()
log = None
if os.environ.get("PROTON_LOG", "") not in ("", "0") and "SteamGameId" in os.environ:
    path = (os.environ.get("PROTON_LOG_DIR", os.environ["HOME"])
            + "/steam-" + os.environ["SteamGameId"] + ".log")
    if os.path.lexists(path):
        os.remove(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    log = open(path, "a")
    log.write("Command: %s\\n" % verb)
    log.flush()
"""

# On its way out the client writes once more and says what its open log is called by then.
LEAVING = """if log:
    log.write("the client is leaving\\n")
    log.flush()
    with open(base + "/client-log-name", "w") as name:
        name.write(os.readlink("/proc/self/fd/%d" % log.fileno()))
"""


class LogCase(LaunchCase):
    PROTON_LOGGING = LOGGING
    PROTON_LEAVING = LEAVING

    def setUp(self):
        super().setUp()
        self.log = self.base / "user" / "steam-7777777.log"

    def settings_ask_for_a_log(self):
        """The stand-in for a build whose user settings turn the log on."""
        (self.base / "user-settings").write_text("1\n")


class DispatchTests(LogCase):
    """The game's dispatch is a second Proton start in a session whose client may be logging."""

    def assertClientKeptItsLog(self):
        self.assertEqual(self.seen_by("runinprefix").get("PROTON_LOG"), "0")
        lines = self.log.read_text().splitlines()
        self.assertEqual((lines[0], lines[-1]),
                         ("Command: waitforexitandrun", "the client is leaving"))
        self.assertEqual((self.base / "client-log-name").read_text(),
                         str(self.log))

    def test_a_log_the_callers_environment_asked_for_is_kept(self):
        self.launch(PROTON_LOG="1")

        self.assertClientKeptItsLog()

    def test_a_log_the_builds_settings_asked_for_is_kept(self):
        self.settings_ask_for_a_log()

        self.launch()

        self.assertNotIn("PROTON_LOG", self.seen_by("waitforexitandrun"))
        self.assertClientKeptItsLog()

    def test_a_log_the_game_asked_for_is_kept(self):
        self.game("ENV=PROTON_LOG=1")

        self.launch()

        self.assertEqual(self.seen_by("waitforexitandrun")["PROTON_LOG"], "1")
        self.assertClientKeptItsLog()

    def test_under_flatpak_it_is_set_inside_the_sandbox(self):
        self.launch(WINSTEAM_FLATPAK="1", PROTON_LOG="1")

        self.assertClientKeptItsLog()
        self.assertNotIn("PROTON_LOG", (self.base / "flatpak").read_text())

    def test_under_flatpak_an_override_cannot_turn_it_back_on(self):
        plain = self.bin / "flatpak-plain"
        (self.bin / "flatpak").rename(plain)
        # An override's variables replace the inherited ones on the way into the sandbox.
        executable(self.bin / "flatpak",
                   f'#!/bin/sh\nexport PROTON_LOG=1\nexec "{plain}" "$@"\n')

        self.launch(WINSTEAM_FLATPAK="1")

        self.assertEqual(self.seen_by("waitforexitandrun")["PROTON_LOG"], "1")
        self.assertClientKeptItsLog()

    def test_the_dispatch_still_runs_as_the_clients_app(self):
        self.launch()

        self.assertEqual(self.seen_by("runinprefix")["SteamGameId"],
                         self.seen_by("waitforexitandrun")["SteamGameId"])


class BesideAClientCase(LogCase):
    """A script run on its own, with or without something that counts as this prefix's client."""

    def setUp(self):
        super().setUp()
        (self.base / "state" / "prefix-7777777" / "pfx").mkdir(parents=True)
        self.log.parent.mkdir(parents=True)

    def client(self):
        """A live process whose environment names the prefix, holding a log of its own."""
        self.log.write_text("the client's log\n")
        environment = dict(
            os.environ,
            STEAM_COMPAT_DATA_PATH=str(self.base / "state" / "prefix-7777777"))
        process = subprocess.Popen(["sleep", "60"], env=environment,
                                   start_new_session=True)

        def end():
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
        self.addCleanup(end)
        (self.base / "client.pid").write_text(str(process.pid))

    def script(self, name, *args, **extra):
        code, output = self.run_tree(["sh", str(ROOT / name), *args], **extra)
        self.assertEqual(code, 0, output)
        return output


class LinkHandlerTests(BesideAClientCase):
    """A steam:// link forwarded to the running client."""

    def test_forwarding_a_link_never_logs(self):
        for asked in ("environment", "settings"):
            with self.subTest(asked=asked):
                self.client()
                extra = {"PROTON_LOG": "1"} if asked == "environment" else {}
                if asked == "settings":
                    self.settings_ask_for_a_log()

                self.script("winsteam-url-handler.sh", "steam://open/games",
                            **extra)

                self.assertEqual(self.seen_by("runinprefix")["PROTON_LOG"], "0")
                self.assertEqual(self.log.read_text(), "the client's log\n")


class RunInPrefixTests(BesideAClientCase):
    """A program run in the prefix: beside a client it must not log, on its own it may."""

    def test_beside_a_client_it_does_not_log(self):
        self.client()

        self.script("winsteam-run-in-prefix.sh", r"C:\tool.exe", PROTON_LOG="1")

        self.assertEqual(self.seen_by("run")["PROTON_LOG"], "0")
        self.assertEqual(self.log.read_text(), "the client's log\n")

    def test_beside_a_client_the_builds_settings_do_not_log_either(self):
        self.client()
        self.settings_ask_for_a_log()

        self.script("winsteam-run-in-prefix.sh", r"C:\tool.exe")

        self.assertEqual(self.log.read_text(), "the client's log\n")

    def test_with_no_client_the_callers_log_is_written(self):
        self.script("winsteam-run-in-prefix.sh", r"C:\tool.exe", PROTON_LOG="1")

        self.assertEqual(self.seen_by("run")["PROTON_LOG"], "1")
        self.assertEqual(self.log.read_text(), "Command: run\n")

    def test_with_no_client_and_nothing_asked_the_name_is_not_set(self):
        self.script("winsteam-run-in-prefix.sh", r"C:\tool.exe")

        self.assertNotIn("PROTON_LOG", self.seen_by("run"))

    def test_the_program_and_its_arguments_are_passed_on_as_before(self):
        self.client()
        executable = self.steam / "compatibilitytools.d" / "a-build" / "proton"
        executable.write_text(
            "#!/bin/sh\n# PROTON_NATIVE_STEAM: bypassing builtin steam.exe stub\n"
            'printf \'STARTED %s\\n\' "$*"\n')

        output = self.script("winsteam-run-in-prefix.sh", r"C:\tool.exe",
                             "/S", "two words")

        self.assertIn(r"STARTED run C:\tool.exe /S two words", output)


class PrefixGraphicsTests(BesideAClientCase):
    """The registry overrides are written through Proton, one start per library."""

    def test_beside_a_client_it_does_not_log(self):
        self.client()

        self.script("install-prefix-graphics.sh", PROTON_LOG="1")

        self.assertEqual(self.seen_by("runinprefix")["PROTON_LOG"], "0")
        self.assertEqual(self.log.read_text(), "the client's log\n")

    def test_beside_a_client_the_builds_settings_do_not_log_either(self):
        self.client()
        self.settings_ask_for_a_log()

        self.script("install-prefix-graphics.sh")

        self.assertEqual(self.log.read_text(), "the client's log\n")

    def test_with_no_client_the_callers_log_is_written(self):
        self.script("install-prefix-graphics.sh", PROTON_LOG="1")

        self.assertEqual(self.seen_by("runinprefix")["PROTON_LOG"], "1")
        self.assertEqual(self.log.read_text(), "Command: runinprefix\n")


class HarnessTests(BesideAClientCase):
    """The overlay harness runs its helper programs beside the client it is testing."""

    def test_its_helper_programs_never_log(self):
        spec = importlib.util.spec_from_file_location(
            "overlay_harness_log", ROOT / "overlay-harness.py")
        harness = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(harness)
        command = [
            "sh", "-c",
            f'. "{ROOT}/winsteam-env.sh"; script="$1"; shift; '
            'winsteam_run_shell "$script" "$@"',
            "_", harness._INPREFIX_SCRIPT, str(self.steam),
            str(self.base / "state" / "prefix-7777777"),
            str(self.steam / "compatibilitytools.d" / "a-build"), "1",
            "7777777", str(self.base / "runtime"), r"C:\helper.exe"]
        for asked in ("environment", "settings"):
            with self.subTest(asked=asked):
                self.client()
                extra = {"PROTON_LOG": "1"} if asked == "environment" else {}
                if asked == "settings":
                    self.settings_ask_for_a_log()

                code, output = self.run_tree(command, **extra)

                self.assertEqual(code, 0, output)
                self.assertEqual(self.seen_by("runinprefix")["PROTON_LOG"], "0")
                self.assertEqual(self.log.read_text(), "the client's log\n")


if __name__ == "__main__":
    unittest.main()
