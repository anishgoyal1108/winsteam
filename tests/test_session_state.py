"""Whose environment the running session carries ($STATE/session-appid).

A game inherits the environment of the client that starts it, so before a
launch into a running client the launcher and winsteam-game.sh ask which
game the session was started for. Until 2026-11-27 the file was written by
winsteam-game.sh only and never taken back, and a client started on its own
was not described at all:

  - client up through "Launch Windows Steam", then Play: the launcher asked
    nothing (no name on file) and the launch script refused with rc 3,
    which the launcher showed as "The game session failed";
  - a game's session, later the client on its own, then the same game: the
    name still on file matches, and the game goes into a session without
    its settings (read from the code; the stale name was seen).

Every client start goes through run-winsteam-safe.sh, so that is where the
file is written now. The wrapper runs here whole, with a Proton that only
prints (the stand-ins of tests/test_prefix_appcache.py).
"""

import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests.test_prefix_appcache import LaunchTests

ROOT = Path(__file__).resolve().parents[1]


class WrapperRecordsTheSessionTests(LaunchTests):
    def setUp(self):
        super().setUp()
        self.state = self.base / "state" / "session-appid"

    def start(self, **extra):
        result = subprocess.run(
            ["sh", str(ROOT / "run-winsteam-safe.sh")],
            capture_output=True, text=True, timeout=60,
            env=self.environment(
                WINSTEAM_TOOL="a-build", SAFE_FORCE="1",
                WINSTEAM_PATCH_DIR=str(self.base / "modules"),
                WINSTEAM_CEF_MODE="software", WINSTEAM_HIDRAW_AUTO="0",
                **extra))
        self.assertIn("exited", result.stdout, result.stderr)
        return result

    def test_the_client_on_its_own_leaves_no_game_on_file(self):
        self.start()

        self.assertFalse(self.state.exists())

    def test_the_client_on_its_own_takes_the_last_games_name_back(self):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text("220")

        self.start()

        self.assertFalse(self.state.exists())

    def test_a_start_for_a_game_is_recorded_as_that_games(self):
        self.start(WINSTEAM_SESSION_APPID="391540")

        self.assertEqual(self.state.read_text(), "391540")

    def test_a_start_for_a_game_replaces_another_games_name(self):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text("220")

        self.start(WINSTEAM_SESSION_APPID="391540")

        self.assertEqual(self.state.read_text(), "391540")

    def test_a_second_start_beside_a_running_client_changes_nothing(self):
        # The menu entry pressed twice, a link while a game's session is up:
        # that start only hands over to the client that is there.
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text("220")
        client = subprocess.Popen(
            [sys.executable, "-c",
             "open('/proc/self/comm', 'w').write('steam.exe'); "
             "import time; time.sleep(60)"],
            env={"WINEPREFIX": str(self.prefix / "pfx")})
        self.addCleanup(client.wait)
        self.addCleanup(client.kill)
        deadline = time.time() + 10
        while (Path(f"/proc/{client.pid}/comm").read_text().strip() != "steam.exe"
               and time.time() < deadline):
            time.sleep(0.05)

        self.start()

        self.assertEqual(self.state.read_text(), "220")

    def test_a_refused_start_does_not_touch_it(self):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text("220")
        (self.base / "modules" / "10-fits.sh").write_text("exit 1\n")

        result = subprocess.run(
            ["sh", str(ROOT / "run-winsteam-safe.sh")],
            capture_output=True, text=True, timeout=60,
            env=self.environment(
                WINSTEAM_TOOL="a-build", SAFE_FORCE="1",
                WINSTEAM_PATCH_DIR=str(self.base / "modules"),
                WINSTEAM_CEF_MODE="software", WINSTEAM_HIDRAW_AUTO="0"))

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("NOT LAUNCHING", result.stderr)
        self.assertEqual(self.state.read_text(), "220")


class OtherPrefixGuardTests(LaunchTests):
    """The wrapper refuses to start beside a Windows Steam of another Wine
    prefix, as it does beside Linux Steam (a plain-Wine
    Steam from the menu took the controller, 2026-11-26)."""

    def setUp(self):
        super().setUp()
        # pgrep answers for the clients a test starts, and only those: Linux
        # Steam or a client of the machine's own is not the subject here.
        self.pids = self.base / "steam-exe-pids"
        self.pids.write_text("")
        shim = self.base / "shim"
        shim.mkdir()
        (shim / "pgrep").write_text(
            '#!/bin/sh\n'
            'case " $* " in\n'
            f'  *" steam.exe "*) [ -s "{self.pids}" ] && cat "{self.pids}" ;;\n'
            '  *) exit 1 ;;\n'
            'esac\n')
        (shim / "pgrep").chmod(0o755)
        self.path = f"{shim}:{os.environ['PATH']}"

    def fake_client(self, prefix, *argv):
        """A process called steam.exe, with PREFIX as its WINEPREFIX (None:
        not set) and ARGV after the program, as a client's command line."""
        environment = {} if prefix is None else {"WINEPREFIX": str(prefix)}
        client = subprocess.Popen(
            [sys.executable, "-c",
             "open('/proc/self/comm', 'w').write('steam.exe'); "
             "import time; time.sleep(60)", *argv],
            env=environment)
        self.addCleanup(client.wait)
        self.addCleanup(client.kill)
        deadline = time.time() + 10
        while (Path(f"/proc/{client.pid}/comm").read_text().strip() != "steam.exe"
               and time.time() < deadline):
            time.sleep(0.05)
        with self.pids.open("a") as pids:
            pids.write(f"{client.pid}\n")
        return client

    def start(self, **extra):
        return subprocess.run(
            ["sh", str(ROOT / "run-winsteam-safe.sh")],
            capture_output=True, text=True, timeout=60,
            env=self.environment(
                WINSTEAM_TOOL="a-build", PATH=self.path,
                WINSTEAM_PATCH_DIR=str(self.base / "modules"),
                WINSTEAM_CEF_MODE="software", WINSTEAM_HIDRAW_AUTO="0",
                **extra))

    def assertStarted(self, result):
        # "exited" is the wrapper's line after the client it started.
        self.assertNotIn("NOT LAUNCHING", result.stderr)
        self.assertIn("exited", result.stdout, result.stderr)

    def assertRefused(self, result, prefix):
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("NOT LAUNCHING: Windows Steam from another Wine prefix "
                      f"({prefix}) is running", result.stderr)
        self.assertIn("SAFE_FORCE=1", result.stderr)
        self.assertNotIn("exited", result.stdout)

    def test_with_no_other_client_it_starts(self):
        self.assertStarted(self.start())

    def test_this_users_linux_steam_is_asked_about_by_owner(self):
        # A pgrep that sees a Linux Steam only when asked about this user's
        # processes: a bare `pgrep -x steam` would also see another user's.
        (self.base / "shim" / "pgrep").write_text(
            '#!/bin/sh\n'
            f'[ "$*" = "-u {os.getuid()} -x steam" ] && exit 0\n'
            'exit 1\n')

        result = self.start()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("NOT LAUNCHING: Native Linux Steam is running", result.stderr)
        self.assertNotIn("exited", result.stdout)

    def test_another_prefixs_client_is_refused(self):
        other = self.base / "other" / "pfx"
        other.mkdir(parents=True)
        self.fake_client(other, r"C:\Program Files (x86)\Steam\steam.exe")

        self.assertRefused(self.start(), other)

    def test_a_client_with_no_prefix_set_is_in_wines_default_one(self):
        self.fake_client(None, r"C:\Program Files (x86)\Steam\steam.exe")

        self.assertRefused(self.start(), self.base / "user" / ".wine")

    def test_this_prefixs_own_client_is_no_conflict(self):
        # The menu entry pressed while the client is up hands over to it.
        self.fake_client(f"{self.prefix / 'pfx'}/")

        self.assertStarted(self.start())

    def test_a_client_reaching_this_prefix_through_a_link_is_no_conflict(self):
        link = self.base / "pfx-link"
        link.symlink_to(self.prefix / "pfx")
        self.fake_client(link)

        self.assertStarted(self.start())

    def test_protons_own_steam_exe_is_no_client(self):
        # Proton starts every game of the Linux client through it.
        other = self.base / "compatdata" / "220" / "pfx"
        other.mkdir(parents=True)
        self.fake_client(other, r"c:\windows\system32\steam.exe", "hl2.exe")

        self.assertStarted(self.start())

    def test_safe_force_starts_beside_it_all_the_same(self):
        other = self.base / "other" / "pfx"
        other.mkdir(parents=True)
        self.fake_client(other)

        self.assertStarted(self.start(SAFE_FORCE="1"))


class GameScriptTests(unittest.TestCase):
    """winsteam-game.sh's side: it names its game to the wrapper, and what
    it says when it refuses a session that is not this game's."""

    SOURCE = (ROOT / "winsteam-game.sh").read_text()

    def test_the_wrapper_is_started_with_the_games_name(self):
        self.assertRegex(
            self.SOURCE,
            r'\n    WINSTEAM_SESSION_APPID="\$APPID" '
            r'"\$DIR/run-winsteam-safe\.sh" >>"\$LOG" 2>&1 &\n')
        # And nowhere without it.
        starts = re.findall(r'^.*"\$DIR/run-winsteam-safe\.sh".*$',
                            self.SOURCE, re.M)
        self.assertEqual(len(starts), 1, starts)

    def refusal(self, previous):
        match = re.search(
            r'^running=0\nclient_running && running=1\n.*?\n    fi\nfi$',
            self.SOURCE, re.M | re.S)
        assert match, "the session check of winsteam-game.sh moved"
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "session-appid"
            if previous is not None:
                state.write_text(previous)
            script = (
                'client_running() { return 0; }\n'
                'log() { echo "LOG $*"; }\n'
                f'STATE="{state}"\nAPPID=391540\nGAME_NAME=Undertale\n'
                'DIR=/nowhere\n'
                f'{match.group(0)}\n'
                'echo "WENT ON"\n')
            return subprocess.run(["sh", "-c", script], capture_output=True,
                                  text=True, timeout=10)

    def test_a_client_on_its_own_is_called_that_when_refused(self):
        for previous in (None, ""):
            with self.subTest(previous=previous):
                result = self.refusal(previous)

                self.assertEqual(result.returncode, 3)
                self.assertIn("Steam is already running on its own, "
                              "without any game's environment.", result.stderr)
                self.assertNotIn("another game", result.stderr)
                self.assertIn("the client was started on its own",
                              result.stdout)
                self.assertNotIn("WENT ON", result.stdout)

    def test_another_games_session_is_named(self):
        result = self.refusal("220")

        self.assertEqual(result.returncode, 3)
        self.assertIn("Steam is already running with the environment of "
                      "'220'.", result.stderr)
        self.assertIn("LOG refused: session env belongs to '220'",
                      result.stdout)

    def test_the_same_games_session_is_used(self):
        result = self.refusal("391540")

        self.assertEqual(result.returncode, 0)
        self.assertIn("WENT ON", result.stdout)


if __name__ == "__main__":
    unittest.main()


class WrapperPidFileTests(LaunchTests):
    """The wrapper says which prefix it serves, in a file beside the
    prefix, so that winsteam-stop.sh stops it and not the wrappers of other
    prefixes. The stand-in Proton prints what the file holds while the
    client "runs", and can put another wrapper's pid in it."""

    def setUp(self):
        super().setUp()
        environment = self.environment()
        root = environment.get("WINSTEAM_PREFIX_ROOT") or str(
            self.base / "state" / f"prefix-{environment['WINSTEAM_APPID']}")
        self.pidfile = Path(root.rstrip("/") + ".wrapper-pid")

    def proton(self, body):
        tool = self.steam / "compatibilitytools.d" / "a-build" / "proton"
        tool.write_text(
            "#!/bin/sh\n# PROTON_NATIVE_STEAM: bypassing builtin steam.exe stub\n"
            f"{body}\n")

    def start(self):
        process = subprocess.Popen(
            ["sh", str(ROOT / "run-winsteam-safe.sh")],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=self.environment(
                WINSTEAM_TOOL="a-build", SAFE_FORCE="1",
                WINSTEAM_PATCH_DIR=str(self.base / "modules"),
                WINSTEAM_CEF_MODE="software", WINSTEAM_HIDRAW_AUTO="0"))
        out, err = process.communicate(timeout=60)
        self.assertIn("exited", out, err)
        return process.pid, out

    def test_the_file_names_the_wrapper_while_the_client_runs(self):
        seen = self.base / "seen"
        self.proton(f'cat "$WINSTEAM_WRAPPER_PID_FILE" > "{seen}"\n'
                    f'echo "$WINSTEAM_WRAPPER_PID_FILE" >> "{seen}"')

        pid, _out = self.start()

        self.assertEqual(seen.read_text(), f"{pid}\n{self.pidfile}\n")

    def test_it_is_taken_away_when_the_wrapper_ends(self):
        self.proton('echo "STARTED $*"')

        self.start()

        self.assertFalse(self.pidfile.exists())

    def test_a_file_another_wrapper_has_written_since_is_left(self):
        self.proton('echo 999999 > "$WINSTEAM_WRAPPER_PID_FILE"')

        self.start()

        self.assertEqual(self.pidfile.read_text(), "999999\n")
