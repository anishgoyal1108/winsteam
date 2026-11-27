"""winsteam-stop.sh, run whole against stand-ins.


The stop once signalled every run-winsteam-safe.sh on the machine,
which is why the tests of tests/test_shell_scripts.py only ever ran one step
of it. It now stops the wrapper that serves its own prefix, so the whole
script runs here: every process it may touch is a stand-in started by the
test, named like the real one, and placed in this test's prefix or in
another one by its WINEPREFIX.

- Stand-in wrappers are shell scripts named run-winsteam-safe.sh; they note
  a TERM in a file and can start a child in a prefix.
- Stand-in clients are Python processes that rename themselves (prctl
  PR_SET_NAME) to steam.exe or wineserver, note a TERM, and leave when a
  file appears. One can make itself undumpable, which makes its environment
  unreadable to the same user.
- WINSTEAM_HOME points at a directory with a stand-in URL handler, which
  notes what it was asked and, when told to, has the client leave the way
  steam://exit makes it leave.
"""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APPID = "7777771"

CLIENT = r'''
import ctypes, os, signal, sys, time
name, record = sys.argv[1], sys.argv[2]
libc = ctypes.CDLL(None)
libc.prctl(15, name.encode(), 0, 0, 0)          # PR_SET_NAME
if "undumpable" in sys.argv[3:]:
    libc.prctl(4, 0, 0, 0, 0)                   # PR_SET_DUMPABLE 0
def note(word):
    with open(record, "a") as f:
        f.write(word + "\n")
def term(*_):
    note("TERM")
    sys.exit(0)
signal.signal(signal.SIGTERM, term)
note("up")
while True:
    if os.path.exists(record + ".exit"):
        note("EXIT")
        sys.exit(0)
    time.sleep(0.05)
'''

WRAPPER = '''#!/bin/sh
# $1: the prefix its child carries ("" for no child), $2: a pid file to
# write ("" for none), $3: where to note a TERM.
[ -n "$2" ] && printf '%s\\n' "$$" > "$2"
trap 'echo TERM >> "$3"; exit 0' TERM
# The child is a grandchild, as the real client is (the wrapper reaches
# it through flatpak, bwrap and Proton): a shell in between that stays.
if [ -n "$1" ]; then
    # The prefix is the grandchild's alone: the shell between them does not
    # carry it, so only a walk below the children finds it.
    sh -c 'WINEPREFIX="$1" "$PYTHON" "$CLIENT_PY" steam.exe "$0"; :' \
        "$3.child" "$1" &
fi
echo up >> "$3"
while :; do sleep 0.1; done
'''

HANDLER = '''#!/bin/sh
echo "$1 ${WINSTEAM_URL_NO_COLD_START:-}" >> "$HANDLER_CALLS"
[ -n "${HANDLER_EXITS:-}" ] && : > "$HANDLER_EXITS"
exit 0
'''


class StopTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.state = self.base / "state"
        self.state.mkdir()
        self.root = self.state / f"prefix-{APPID}"
        self.prefix = self.root / "pfx"
        self.prefix.mkdir(parents=True)
        self.other = self.base / "other" / "pfx"
        self.other.mkdir(parents=True)
        self.pidfile = Path(f"{self.root}.wrapper-pid")
        self.home = self.base / "home"
        (self.home / "patches").mkdir(parents=True)
        shutil.copy2(ROOT / "patches" / "steam-runtimes.tsv",
                     self.home / "patches")
        handler = self.home / "winsteam-url-handler.sh"
        handler.write_text(HANDLER)
        handler.chmod(0o755)
        self.calls = self.base / "handler-calls"
        (self.base / "client.py").write_text(CLIENT)
        self.processes = []
        self.addCleanup(self.reap)

    def reap(self):
        """Every stand-in started in a session of its own, so its whole
        group goes, grandchildren included: a wrapper's child outlived the
        wrapper once and was a steam.exe left running on the machine."""
        for process in self.processes:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
        for process in self.processes:
            deadline = time.monotonic() + 5
            while self.group_alive(process.pid):
                assert time.monotonic() < deadline, f"group {process.pid} survived"
                time.sleep(0.05)

    @staticmethod
    def group_alive(pgid):
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
            except OSError:
                continue
            if int(fields[2]) == pgid and fields[0] != "Z":
                return True
        return False

    def wait_for(self, path, word="up"):
        deadline = time.monotonic() + 10
        while not (path.exists() and word in path.read_text()):
            assert time.monotonic() < deadline, f"{path} never said {word}"
            time.sleep(0.05)

    def client(self, name, prefix, record, *flags):
        environment = dict(os.environ)
        if prefix is not None:
            environment["WINEPREFIX"] = str(prefix)
        process = subprocess.Popen(
            [sys.executable, "-I", str(self.base / "client.py"), name,
             str(record), *flags], env=environment, start_new_session=True)
        self.processes.append(process)
        self.wait_for(record)
        return process

    def wrapper(self, label, child_prefix=None, pidfile=None):
        directory = self.base / label
        directory.mkdir()
        script = directory / "run-winsteam-safe.sh"
        script.write_text(WRAPPER)
        record = self.base / f"{label}.rec"
        environment = dict(os.environ, PYTHON=sys.executable,
                           CLIENT_PY=str(self.base / "client.py"))
        process = subprocess.Popen(
            ["sh", str(script), str(child_prefix or ""), str(pidfile or ""),
             str(record)], env=environment, start_new_session=True)
        self.processes.append(process)
        self.wait_for(record)
        if child_prefix:
            self.wait_for(Path(f"{record}.child"))
        return process, record

    def environment(self, **extra):
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("WINSTEAM_")}
        environment.update({
            "HOME": str(self.base / "user"),
            "WINSTEAM_HOME": str(self.home),
            "WINSTEAM_CONFIG": str(self.base / "config"),
            "WINSTEAM_STATE": str(self.state),
            "WINSTEAM_CACHE": str(self.base / "cache"),
            "WINSTEAM_STEAM_ROOT": str(self.base / "steam"),
            "WINSTEAM_APPID": APPID,
            "WINSTEAM_LOG_DIR": str(self.base / "logs"),
            "WINSTEAM_STOP_EXIT_WAIT": "2",
            "WINSTEAM_STOP_OWNER_WAIT": "1",
            "HANDLER_CALLS": str(self.calls),
        })
        environment.update(extra)
        return environment

    def stop(self, *args, **extra):
        return subprocess.run(
            ["sh", str(ROOT / "winsteam-stop.sh"), *args],
            capture_output=True, text=True, timeout=60,
            env=self.environment(**extra))

    def log(self):
        path = self.base / "logs" / "winsteam-stop.log"
        return path.read_text() if path.exists() else ""


class WrapperScopeTests(StopTestCase):
    """The wrappers of other prefixes are left alone."""

    def test_only_the_wrapper_the_pid_file_names_is_stopped(self):
        mine, my_record = self.wrapper("mine", pidfile=self.pidfile)
        theirs, their_record = self.wrapper("theirs", child_prefix=self.other)

        result = self.stop()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("TERM", my_record.read_text())
        mine.wait(timeout=10)
        self.assertNotIn("TERM", their_record.read_text())
        self.assertIsNone(theirs.poll())
        self.assertNotIn("TERM", Path(f"{their_record}.child").read_text())

    def test_a_wrapper_with_no_file_is_ours_when_its_child_carries_the_prefix(self):
        older, record = self.wrapper("older", child_prefix=self.prefix)
        stranger, stranger_record = self.wrapper("stranger")

        result = self.stop()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("TERM", record.read_text())
        older.wait(timeout=10)
        self.assertNotIn("TERM", stranger_record.read_text())
        self.assertIsNone(stranger.poll())

    def test_status_counts_only_this_prefixs_wrapper(self):
        mine, _ = self.wrapper("mine", pidfile=self.pidfile)
        theirs, _ = self.wrapper("theirs", child_prefix=self.other)

        result = self.stop("--status")

        self.assertEqual(result.returncode, 0)
        line = next(l for l in result.stdout.splitlines()
                    if l.startswith("wrapper:"))
        self.assertEqual(line.split(":", 1)[1].split(), [str(mine.pid)])

    def test_with_no_wrapper_of_this_prefix_status_says_none(self):
        self.wrapper("theirs", child_prefix=self.other)
        self.wrapper("stranger")

        result = self.stop("--status")

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("wrapper: none", result.stdout)


LAUNCH = '''#!/bin/sh
# A winsteam-game.sh that has not started the wrapper yet (switching HDR,
# the GPU profile, the Linux client's mapping): no process of the prefix
# exists. $1: where to note a TERM; $2: the session-owner file to take, or "".
trap 'echo TERM >> "$1"; exit 0' TERM
[ -n "$2" ] && printf '%s\\n' "$$" > "$2"
echo up >> "$1"
while :; do sleep 0.1; done
'''


class ComingLaunchTests(StopTestCase):
    """What Force Kill would do for a launch still coming up, before
    any process of the prefix exists. The stop finds nothing to stop and
    says so, and the launch goes on to start the client after it; that is
    why the close question does not offer Force Kill then."""

    def launch(self, take_session):
        directory = self.base / "launch"
        directory.mkdir()
        script = directory / "winsteam-game.sh"
        script.write_text(LAUNCH)
        record = self.base / "launch.rec"
        owner = self.state / "session-owner" if take_session else ""
        process = subprocess.Popen(["sh", str(script), str(record), str(owner)],
                                   start_new_session=True)
        self.processes.append(process)
        self.wait_for(record)
        return process, record

    def test_a_launch_before_its_wrapper_survives_a_forced_stop(self):
        for take_session in (False, True):
            with self.subTest(take_session=take_session):
                self.setUp()
                process, record = self.launch(take_session)

                result = self.stop("--force")

                self.assertEqual(result.returncode, 0,
                                 result.stdout + result.stderr)
                self.assertIn("Windows Steam is stopped.", result.stdout)
                self.assertIsNone(process.poll())
                self.assertNotIn("TERM", record.read_text())
                self.reap()
                self.processes.clear()


class AskToExitTests(StopTestCase):
    """The client is asked through steam://exit, never with a start,
    and only a client that has not gone after that gets TERM."""

    def test_a_client_that_leaves_when_asked_gets_no_signal(self):
        record = self.base / "client.rec"
        client = self.client("steam.exe", self.prefix, record)

        result = self.stop(HANDLER_EXITS=f"{record}.exit")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("asking Steam to exit", result.stdout)
        self.assertEqual(self.calls.read_text(), "steam://exit 1\n")
        client.wait(timeout=10)
        self.assertIn("EXIT", record.read_text())
        self.assertNotIn("TERM", record.read_text())
        self.assertIn("the client exited after", self.log())

    def test_a_client_that_stays_gets_term_after_the_wait(self):
        record = self.base / "client.rec"
        client = self.client("steam.exe", self.prefix, record)

        result = self.stop()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls.read_text(), "steam://exit 1\n")
        client.wait(timeout=10)
        self.assertIn("TERM", record.read_text())
        self.assertIn("still up after 2s", self.log())

    def test_force_does_not_ask(self):
        record = self.base / "client.rec"
        client = self.client("steam.exe", self.prefix, record)

        result = self.stop("--force")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.calls.exists())
        client.wait(timeout=10)

    def test_another_prefixs_client_is_not_asked_or_stopped(self):
        record = self.base / "client.rec"
        client = self.client("steam.exe", self.other, record)

        result = self.stop()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.calls.exists())
        self.assertIsNone(client.poll())
        self.assertEqual(record.read_text(), "up\n")


class UnreadableTests(StopTestCase):
    """A Windows Steam process of this user whose environment cannot be
    read may be this prefix's, so the stop does not say it is stopped."""

    def test_the_stop_says_it_cannot_tell(self):
        record = self.base / "hidden.rec"
        hidden = self.client("steam.exe", self.prefix, record, "undumpable")
        (self.state / "session-appid").write_text("105600")

        result = self.stop()

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("could not tell whether Windows Steam is stopped",
                      result.stdout)
        self.assertIn(str(hidden.pid), result.stdout)
        self.assertNotIn("Windows Steam is stopped.", result.stdout)
        self.assertIn(f"UNKNOWN: unreadable environment of pid(s) {hidden.pid}",
                      self.log())
        self.assertIsNone(hidden.poll())
        self.assertEqual((self.state / "session-appid").read_text(), "105600")

    def test_status_names_it(self):
        hidden = self.client("wineserver", None, self.base / "hidden.rec",
                             "undumpable")

        result = self.stop("--status")

        self.assertIn(f"unknown: {hidden.pid} (environment not readable",
                      result.stdout)

    def test_a_readable_process_of_no_prefix_is_not_unknown(self):
        bystander = self.client("wineserver", None, self.base / "by.rec")

        result = self.stop()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("could not tell", result.stdout)
        self.assertIsNone(bystander.poll())


class SessionNameTests(StopTestCase):
    """Whose environment the session carried is nobody's once it is
    stopped."""

    def test_a_stop_takes_the_name_away(self):
        (self.state / "session-appid").write_text("105600")

        result = self.stop()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Windows Steam is stopped.", result.stdout)
        self.assertFalse((self.state / "session-appid").exists())

    def test_status_leaves_it(self):
        (self.state / "session-appid").write_text("105600")

        self.stop("--status")

        self.assertEqual((self.state / "session-appid").read_text(), "105600")


class NoColdStartTests(unittest.TestCase):
    """The real URL handler, asked not to start a client, does not.
    Its directory is a copy with a stand-in wrapper that notes a start."""

    def test_nothing_is_started_and_it_says_so(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            home = base / "home"
            (home / "patches").mkdir(parents=True)
            for name in ("winsteam-url-handler.sh", "winsteam-env.sh"):
                shutil.copy2(ROOT / name, home / name)
            shutil.copy2(ROOT / "patches" / "steam-runtimes.tsv",
                         home / "patches")
            started = base / "started"
            wrapper = home / "run-winsteam-safe.sh"
            wrapper.write_text(f'#!/bin/sh\n: > "{started}"\n')
            wrapper.chmod(0o755)
            environment = {key: value for key, value in os.environ.items()
                           if not key.startswith("WINSTEAM_")}
            environment.update({
                "HOME": str(base / "user"), "WINSTEAM_HOME": str(home),
                "WINSTEAM_STATE": str(base / "state"),
                "WINSTEAM_CONFIG": str(base / "config"),
                "WINSTEAM_STEAM_ROOT": str(base / "steam"),
                "WINSTEAM_APPID": APPID,
                "WINSTEAM_LOG_DIR": str(base / "logs"),
                "WINSTEAM_URL_NO_COLD_START": "1"})

            result = subprocess.run(
                ["sh", str(home / "winsteam-url-handler.sh"), "steam://exit"],
                capture_output=True, text=True, timeout=20, env=environment)

            self.assertEqual(result.returncode, 3)
            time.sleep(0.5)
            self.assertFalse(started.exists())
            self.assertIn("asked not to start it: steam://exit",
                          (base / "logs" / "winsteam-url.log").read_text())


if __name__ == "__main__":
    unittest.main()
