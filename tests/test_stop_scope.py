"""winsteam-stop.sh, run whole against stand-in wrappers, clients and URL handler."""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests.test_runtime import make_runtime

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
def interrupted(*_):
    note("INT")
    if "stays" not in sys.argv[3:]:
        sys.exit(0)
signal.signal(signal.SIGTERM, term)
signal.signal(signal.SIGINT, interrupted)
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
        """Kill every stand-in's whole process group, grandchildren included."""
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
    """A stop during a launch still coming up finds nothing to stop, and the launch goes on."""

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
    """The client is asked through steam://exit, never with a start; TERM only if it stays."""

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


# A wineserver of the build that cannot run here, as on a system with an older C library.
UNUSABLE = """#!/bin/sh
echo run >> "{ran}"
echo "wineserver: /lib/libc.so.6: version GLIBC_2.38 not found" >&2
exit 1
"""


class WineServerTests(StopTestCase):
    """The wine server of this prefix is asked to shut down by signal, from the script itself."""

    def setUp(self):
        super().setUp()
        self.ran = self.base / "build-wineserver-ran"
        tool = self.base / "steam" / "compatibilitytools.d" / "a-build"
        (tool / "files" / "bin").mkdir(parents=True)
        (tool / "proton").write_text("")
        server = tool / "files" / "bin" / "wineserver"
        server.write_text(UNUSABLE.format(ran=self.ran))
        server.chmod(0o755)

    def stop(self, *args, **extra):
        extra.setdefault("WINSTEAM_TOOL", "a-build")
        extra.setdefault("WINSTEAM_STOP_SERVER_WAIT", "3")
        return super().stop(*args, **extra)

    def test_it_gets_the_signal_its_own_command_would_send(self):
        record = self.base / "server.rec"
        server = self.client("wineserver", self.prefix, record)

        result = self.stop("--force")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(record.read_text(), "up\nINT\n")
        self.assertEqual(server.wait(timeout=10), 0)
        self.assertIn("shutting down the wine prefix...\n", result.stdout)
        self.assertIn(f"INT -> wine server pid {server.pid}\n", self.log())
        self.assertNotIn("KILL", self.log())
        self.assertNotIn("did not shut down", result.stdout)

    def test_a_clean_stop_asks_it_too(self):
        record = self.base / "server.rec"
        server = self.client("wineserver", self.prefix, record)

        result = self.stop()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(record.read_text(), "up\nINT\n")
        self.assertEqual(server.wait(timeout=10), 0)

    def test_no_program_of_the_build_is_run(self):
        self.client("wineserver", self.prefix, self.base / "server.rec")

        result = self.stop("--force")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.ran.exists())
        self.assertNotIn("GLIBC", result.stdout + result.stderr + self.log())

    def test_without_a_build_it_is_asked_all_the_same(self):
        record = self.base / "server.rec"
        self.client("wineserver", self.prefix, record)

        result = self.stop("--force", WINSTEAM_TOOL="",
                           WINSTEAM_COMPAT_DIR=str(self.base / "no-builds"))

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(record.read_text(), "up\nINT\n")

    def test_the_wine_server_of_another_prefix_is_left_alone(self):
        record = self.base / "server.rec"
        server = self.client("wineserver", self.other, record)

        result = self.stop("--force")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(record.read_text(), "up\n")
        self.assertIsNone(server.poll())
        self.assertNotIn("shutting down the wine prefix", result.stdout)
        self.assertNotIn("wine server", self.log())

    def test_another_program_of_this_prefix_is_not_sent_the_request(self):
        record = self.base / "device.rec"
        device = self.client("winedevice.exe", self.prefix, record)

        result = self.stop("--force")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(record.read_text(), "up\n")
        self.assertEqual(device.wait(timeout=10), -signal.SIGKILL)
        self.assertNotIn("shutting down the wine prefix", result.stdout)

    def test_one_that_stays_is_named_and_then_stopped_with_the_rest(self):
        record = self.base / "server.rec"
        server = self.client("wineserver", self.prefix, record, "stays")

        result = self.stop("--force", WINSTEAM_STOP_SERVER_WAIT="1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"  the wine server (pid {server.pid}) did not shut down in 1s; "
                      "stopping what is left directly\n", result.stdout)
        self.assertEqual(record.read_text(), "up\nINT\n")
        self.assertEqual(server.wait(timeout=10), -signal.SIGKILL)
        self.assertIn(f"wine server still up after 1s: {server.pid} \n", self.log())
        self.assertIn(f"KILL -> leftover pid {server.pid}\n", self.log())

    def test_it_is_waited_for_as_long_as_the_setting_says(self):
        record = self.base / "server.rec"
        self.client("wineserver", self.prefix, record, "stays")

        started = time.monotonic()
        result = self.stop("--force", WINSTEAM_STOP_SERVER_WAIT="2")
        took = time.monotonic() - started

        self.assertIn("did not shut down in 2s", result.stdout)
        self.assertGreaterEqual(took, 2)

    def test_unless_told_otherwise_it_is_given_five_seconds(self):
        self.client("wineserver", self.prefix, self.base / "server.rec", "stays")

        result = super().stop("--force", WINSTEAM_TOOL="a-build")

        self.assertIn("did not shut down in 5s", result.stdout)

    def test_a_program_that_outlives_the_server_is_not_blamed_on_it(self):
        server = self.client("wineserver", self.prefix, self.base / "server.rec")
        device = self.client("winedevice.exe", self.prefix, self.base / "device.rec")

        result = self.stop("--force")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("did not shut down", result.stdout)
        self.assertEqual(server.wait(timeout=10), 0)
        self.assertEqual(device.wait(timeout=10), -signal.SIGKILL)
        self.assertEqual((self.base / "device.rec").read_text(), "up\n")

    def test_with_no_wine_server_nothing_is_said_about_one(self):
        result = self.stop("--force")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "Windows Steam is stopped.\n")
        self.assertNotIn("wine", self.log())


class UnreadableTests(StopTestCase):
    """A Steam process whose environment cannot be read may be this prefix's: not called stopped."""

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

    def test_the_settings_on_record_stay_with_the_name(self):
        self.client("steam.exe", self.prefix, self.base / "hidden.rec",
                    "undumpable")
        (self.state / "session-fingerprint").write_text("ENV:1 GPU:2\n")

        result = self.stop()

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual((self.state / "session-fingerprint").read_text(),
                         "ENV:1 GPU:2\n")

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
    """Whose environment the session carried is nobody's once it is stopped."""

    def test_a_stop_takes_the_name_away(self):
        (self.state / "session-appid").write_text("105600")

        result = self.stop()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Windows Steam is stopped.", result.stdout)
        self.assertFalse((self.state / "session-appid").exists())

    def test_a_stop_takes_the_settings_on_record_away_with_it(self):
        (self.state / "session-appid").write_text("105600")
        (self.state / "session-fingerprint").write_text("ENV:1 GPU:2\n")

        result = self.stop()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.state / "session-fingerprint").exists())
        self.assertFalse((self.state / "session-appid").exists())

    def test_status_leaves_it(self):
        (self.state / "session-appid").write_text("105600")
        (self.state / "session-fingerprint").write_text("ENV:1 GPU:2\n")

        self.stop("--status")

        self.assertEqual((self.state / "session-appid").read_text(), "105600")
        self.assertEqual((self.state / "session-fingerprint").read_text(),
                         "ENV:1 GPU:2\n")


# A client that leaves with the code for "start me again" once the stop has asked it to exit.
RESTARTING = r"""
import ctypes, os, sys, time
record, asked = sys.argv[1], sys.argv[2]
ctypes.CDLL(None).prctl(15, b"steam.exe", 0, 0, 0)          # PR_SET_NAME
with open(record, "a") as f:
    f.write("up\n")
while not os.path.exists(asked):
    time.sleep(0.05)
sys.exit(42)
"""

BUILD = """#!/bin/sh
# PROTON_NATIVE_STEAM: bypassing builtin steam.exe stub
{body}
"""

# Runs on the host what the sandbox's shell would run.
SANDBOX = """#!/bin/sh
[ "$1" = run ] || exit 0
shift
while :; do
    case "$1" in
        --env=*) export "${{1#--env=}}"; shift ;;
        --command=sh) shift ;;
        *) break ;;
    esac
done
echo "$1" >> "{calls}"
shift
exec sh "$@"
"""


class RestartLoopTests(StopTestCase):
    """The real wrapper under a real stop: a client that asks to be started again is not."""

    def setUp(self):
        super().setUp()
        steam = self.base / "steam"
        runtime = steam / "winsteam-runtime" / "SteamLinuxRuntime_4"
        make_runtime(runtime)
        (runtime / "_v2-entry-point").write_text(
            '#!/bin/sh\nwhile [ "$1" != -- ]; do shift; done; shift\nexec "$@"\n')
        self.build = steam / "compatibilitytools.d" / "a-build" / "proton"
        self.build.parent.mkdir(parents=True)
        (self.prefix / "drive_c").mkdir()
        (self.base / "modules").mkdir()
        (self.base / "modules" / "10-fits.sh").write_text("exit 0\n")
        (self.base / "restarting.py").write_text(RESTARTING)
        self.record = self.base / "client.rec"
        self.asked = self.base / "asked"
        self.mark = self.root / "winsteam-stopping"
        self.safe_log = self.base / "logs" / "winsteam-safe.log"

    def proton(self, body):
        self.build.write_text(BUILD.format(body=body))
        self.build.chmod(0o755)

    def restarting_client(self):
        self.proton(f'exec "{sys.executable}" -I "{self.base / "restarting.py"}" '
                    f'"{self.record}" "{self.asked}"')

    def wrapper_environment(self, **extra):
        settings = dict(
            WINSTEAM_HOME=str(ROOT), WINSTEAM_TOOL="a-build", SAFE_FORCE="1",
            WINSTEAM_PATCH_DIR=str(self.base / "modules"), WINSTEAM_CEF_MODE="software",
            WINSTEAM_HIDRAW_AUTO="0", WINSTEAM_FLATPAK="0", WINSTEAM_COMPAT_INDEX_URL="off",
            WAYLANDDRV_PRIMARY_MONITOR="X-1", XDG_DATA_HOME=str(self.base / "user" / "share"))
        return self.environment(**{**settings, **extra})

    def start(self, **extra):
        """The wrapper in a session of its own, once its client is up."""
        process = subprocess.Popen(
            ["sh", str(ROOT / "run-winsteam-safe.sh")], stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, env=self.wrapper_environment(**extra),
            start_new_session=True)
        self.processes.append(process)
        self.wait_for(self.record)
        return process

    def iterations(self):
        return [line for line in self.safe_log.read_text().splitlines()
                if line.startswith("ITER=")]

    def gone(self, process):
        """Whether nothing of the wrapper's process group is left within five seconds."""
        deadline = time.monotonic() + 5
        while self.group_alive(process.pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        return not self.group_alive(process.pid)

    def assertStartedOnce(self, wrapper, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.record.read_text(), "up\n")
        self.assertTrue(self.gone(wrapper))
        self.assertEqual(self.iterations(), ["ITER=1 RC=42"])
        self.assertNotIn("leftover", self.log())

    def test_a_client_that_exits_to_be_restarted_during_a_stop_is_not_started_again(self):
        self.restarting_client()
        wrapper = self.start()
        self.assertEqual(self.stop("--status").returncode, 0)
        self.assertFalse(self.mark.exists())

        result = self.stop(HANDLER_EXITS=str(self.asked))

        self.assertStartedOnce(wrapper, result)
        self.assertTrue(self.mark.is_file())
        self.assertIn("steam://exit 1", self.calls.read_text())

    def test_the_same_when_the_loop_runs_in_the_sandbox(self):
        self.restarting_client()
        tools = self.base / "bin"
        tools.mkdir()
        (tools / "flatpak").write_text(SANDBOX.format(calls=self.base / "sandbox-calls"))
        (tools / "flatpak").chmod(0o755)
        wrapper = self.start(WINSTEAM_FLATPAK="1",
                             PATH=f"{tools}{os.pathsep}{os.environ['PATH']}")
        self.assertIn("com.valvesoftware.Steam", (self.base / "sandbox-calls").read_text())

        result = self.stop(HANDLER_EXITS=str(self.asked))

        self.assertStartedOnce(wrapper, result)

    def test_a_mark_an_earlier_stop_left_does_not_keep_the_next_start_from_restarting(self):
        count = self.base / "count"
        self.proton(f'echo start >> "{count}"\n'
                    f'[ "$(grep -c start "{count}")" -ge 2 ] || exit 42\nexit 0')
        self.mark.write_text("")

        result = subprocess.run(
            ["sh", str(ROOT / "run-winsteam-safe.sh")], capture_output=True, text=True,
            timeout=60, env=self.wrapper_environment())

        self.assertIn("exited", result.stdout, result.stderr)
        self.assertEqual(self.iterations(), ["ITER=1 RC=42", "ITER=2 RC=0"])
        self.assertFalse(self.mark.exists())

    def test_a_stop_with_no_prefix_folder_makes_none_and_a_later_one_leaves_its_mark(self):
        shutil.rmtree(self.root)

        result = self.stop()

        self.assertEqual((result.returncode, result.stderr), (0, ""), result.stdout)
        self.assertFalse(self.root.exists())
        self.root.mkdir()
        self.assertEqual(self.stop().returncode, 0)
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), ["winsteam-stopping"])


class NoColdStartTests(unittest.TestCase):
    """The real URL handler, asked not to start a client, does not."""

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
