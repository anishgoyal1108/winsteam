"""winsteam-game.sh's teardown: when it runs, what it puts back, and who
owns it.

A launch takes the session (the token in $WINSTEAM_STATE/session-owner and
the traps) where it starts to switch things, and from then on its teardown
switches HDR off again on the outputs WinSteam launches switched on, and
nothing else. The pieces run here are the script's own, cut out of it; the
client is a file that says whether it is still up, and the HDR switch is a
function that writes down what it was asked.
"""

import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "winsteam-game.sh").read_text()


def function(name):
    """A `name() { ... }` helper of winsteam-game.sh, one line or a block."""
    single = re.search(rf'^{name}\(\) \{{.*\}}$', SOURCE, re.M)
    if single:
        return single.group(0)
    block = re.search(rf'^{name}\(\) \{{\n.*?\n\}}$', SOURCE, re.M | re.S)
    assert block, f"the {name} helper moved or changed shape"
    return block.group(0)


def line(pattern):
    match = re.search(pattern, SOURCE, re.M)
    assert match, f"{pattern!r} is not in winsteam-game.sh any more"
    return match.group(0)


# Everything the teardown needs, as the script defines it.
PIECES = "\n".join([
    line(r'^OWNER="\$WINSTEAM_STATE/session-owner"$'),
    function("i_own_session"),
    function("launch_alive"),
    line(r'^HDR_FILE="\$WINSTEAM_STATE/session-hdr"$'),
    function("take_session"),
    function("nap"),
    function("cleanup"),
])


class Case(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.state = self.dir / "state"
        self.state.mkdir()
        self.owner = self.state / "session-owner"
        self.hdr_file = self.state / "session-hdr"
        self.calls = self.dir / "hdr-calls"
        self.gone = self.dir / "client-gone"

    def preamble(self):
        """Stand-ins for what the pieces call."""
        return (
            f'WINSTEAM_STATE="{self.state}"\n'
            'log() { echo "LOG $*"; }\n'
            # The HDR switch: write down the call, as hdr() would make it.
            f'hdr() {{ [ -n "$2" ] || return 0; echo "hdr $1 $2" >> "{self.calls}"; }}\n'
            f'client_running() {{ [ ! -e "{self.gone}" ]; }}\n'
            + PIECES + "\n")

    def hdr_calls(self):
        return (self.calls.read_text().splitlines()
                if self.calls.exists() else [])

    def other_launch(self):
        """A live process whose command line is a launch's, as Runner and a
        desktop entry start one: sh, then the script's path. Started in a
        session of its own and its whole group killed afterwards."""
        script = self.dir / "winsteam-game.sh"
        script.write_text("sleep 60\n")
        process = subprocess.Popen(["sh", str(script), "220"],
                                   start_new_session=True)

        def end():
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
        self.addCleanup(end)
        deadline = time.monotonic() + 10
        while "winsteam-game.sh" not in Path(
                f"/proc/{process.pid}/cmdline").read_text(errors="replace"):
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        return process.pid


def default_signals():
    """INT and HUP as a launch has them when the launcher or a desktop entry
    starts it. Under nohup, or behind `&` in a script, the test itself may
    have them ignored, and a shell cannot trap a signal it was started with
    ignored (the first background run of this file failed on that)."""
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    signal.signal(signal.SIGHUP, signal.SIG_DFL)


class SignalTests(Case):
    """A signal tears the launch down once, and the launch ends. The
    handler used to be cleanup itself, which does not exit: HDR went off and
    the launch went on waiting for a client that was still up."""

    def launch(self):
        """A launch that has taken the session and waits for the client the
        way the script does, in a process group of its own (what the desktop
        or a terminal signals)."""
        up = self.dir / "up"
        hold = line(r'^while client_running; do nap 10; done$')
        script = self.dir / "launch.sh"
        script.write_text(
            self.preamble()
            + 'take_session\n'
            # What this launch switched on.
            + f'printf "DP-2\\n" > "{self.hdr_file}"\n'
            + f': > "{up}"\n'
            + hold + '\n'
            + 'echo "client exited"\n')
        process = subprocess.Popen(["sh", str(script)], stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True,
                                   start_new_session=True,
                                   preexec_fn=default_signals)

        def end():
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
        self.addCleanup(end)
        deadline = time.monotonic() + 10
        while not up.exists():
            self.assertLess(time.monotonic(), deadline, "the launch never came up")
            time.sleep(0.02)
        time.sleep(0.2)     # into its first wait
        return process

    def test_each_signal_tears_down_once_and_ends_the_launch(self):
        for name, code in (("SIGTERM", 143), ("SIGINT", 130), ("SIGHUP", 129)):
            with self.subTest(signal=name):
                self.calls.unlink(missing_ok=True)
                process = self.launch()
                self.assertTrue(self.owner.exists())

                os.killpg(process.pid, getattr(signal, name))
                try:
                    output, _ = process.communicate(timeout=8)
                except subprocess.TimeoutExpired:
                    self.fail(f"{name}: the launch went on waiting for the "
                              "client")

                self.assertEqual(process.returncode, code, output)
                # Torn down once: HDR off on what was switched, the token
                # and the list given up.
                self.assertEqual(self.hdr_calls(), ["hdr disable DP-2"])
                self.assertFalse(self.owner.exists())
                self.assertFalse(self.hdr_file.exists())
                self.assertEqual(output.count("LOG cleanup done (owner)"), 1)
                # The client never left: the launch did not wait for it.
                self.assertFalse(self.gone.exists())
                self.assertNotIn("client exited", output)

    def test_the_client_leaving_still_tears_down_once(self):
        process = self.launch()
        self.gone.touch()
        # The stop script ends the launch's sleep so that it looks at once.
        for child in subprocess.run(
                ["pgrep", "-P", str(process.pid), "-x", "sleep"],
                capture_output=True, text=True).stdout.split():
            os.kill(int(child), signal.SIGTERM)

        output, _ = process.communicate(timeout=15)

        self.assertEqual(process.returncode, 0, output)
        self.assertIn("client exited", output)
        self.assertEqual(self.hdr_calls(), ["hdr disable DP-2"])
        self.assertEqual(output.count("LOG cleanup done (owner)"), 1)

    def test_the_traps_are_set_with_the_token_and_nowhere_else(self):
        traps = [l.strip() for l in SOURCE.splitlines()
                 if re.match(r'\s*trap\s', l)]

        self.assertEqual(traps, ["trap cleanup EXIT", "trap 'exit 143' TERM",
                                 "trap 'exit 130' INT", "trap 'exit 129' HUP"])
        self.assertIn("\n    trap cleanup EXIT\n", function("take_session"))


class TokenTests(Case):
    """The token is taken where the launch starts to change something
    shared. A launch refused with rc 3 used to write it first and exit, and
    the launch that owned the session then left HDR on at its end."""

    BLOCK = None

    @classmethod
    def setUpClass(cls):
        match = re.search(
            r'^running=0\nclient_running && running=1\n.*?\n    fi\nfi$',
            SOURCE, re.M | re.S)
        assert match, "the session check of winsteam-game.sh moved"
        cls.BLOCK = match.group(0)

    def session_check(self, previous_owner, **environment):
        """The script's session check, then the line that takes the session
        for a launch that goes on. The client runs; the URL handler records
        the token at the moment it is asked, and its environment, then the
        client leaves."""
        (self.dir / "winsteam-url-handler.sh").write_text(
            f'echo "$* owner=$(cat "{self.owner}") '
            f'no_cold_start=${{WINSTEAM_URL_NO_COLD_START:-unset}}" '
            f'>> "{self.dir / "asked"}"\n'
            f': > "{self.gone}"\n')
        (self.dir / "winsteam-stop.sh").write_text("exit 1\n")
        for name in ("winsteam-url-handler.sh", "winsteam-stop.sh"):
            (self.dir / name).chmod(0o755)
        self.owner.write_text(previous_owner)
        (self.state / "session-appid").write_text("220")
        script = (
            self.preamble()
            + f'DIR="{self.dir}"\nSTATE="{self.state / "session-appid"}"\n'
            + 'APPID=391540\nGAME_NAME=Undertale\n'
            + 'nap() { :; }\n'
            + self.BLOCK + "\n"
            + line(r'^i_own_session \|\| take_session$') + "\n"
            + 'echo "WENT ON owner=$(cat "$OWNER")"\n')
        env = dict(os.environ)
        env.pop("FORCE_RESTART", None)
        env.update(environment)
        return subprocess.run(["sh", "-c", script], capture_output=True,
                              text=True, timeout=30, env=env)

    def asked(self):
        path = self.dir / "asked"
        return path.read_text().splitlines() if path.exists() else []

    def test_a_refused_launch_leaves_the_token_to_its_owner(self):
        result = self.session_check("4242")

        self.assertEqual(result.returncode, 3)
        self.assertEqual(self.owner.read_text(), "4242")
        self.assertEqual(self.asked(), [])

    def test_a_restart_takes_the_token_before_it_asks_the_client_to_exit(self):
        result = self.session_check("4242", FORCE_RESTART="1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.asked()), 1)
        asked = self.asked()[0]
        self.assertTrue(asked.startswith("steam://exit "), asked)
        # Already this launch's when the client was asked to go, so the old
        # launch, seeing it gone, finds itself displaced.
        self.assertNotIn("owner=4242", asked)
        self.assertRegex(asked, r"owner=\d+ ")
        self.assertIn(f"WENT ON {asked.split()[1]}", result.stdout)

    def test_the_restart_asks_a_client_that_left_not_to_start(self):
        # If the client leaves between the check and the request, the
        # handler would otherwise start one.
        self.session_check("4242", FORCE_RESTART="1")

        self.assertTrue(self.asked()[0].endswith(" no_cold_start=1"),
                        self.asked())

    def test_a_launch_into_no_client_takes_the_token_where_it_goes_on(self):
        self.gone.touch()

        result = self.session_check("4242")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, r"WENT ON owner=\d+\n")
        self.assertNotIn("WENT ON owner=4242", result.stdout)

    def test_nothing_is_switched_before_the_session_is_taken(self):
        taken = SOURCE.index("\ni_own_session || take_session\n")
        session_check = SOURCE.index(self.BLOCK)

        self.assertLess(session_check, taken)
        for first_switch in ('"$WINSTEAM_GPU_TOOL" "$GAME_GPU"',
                             'hdr enable "$GAME_HDR"',
                             '"$DIR/run-winsteam-safe.sh"'):
            with self.subTest(switch=first_switch):
                self.assertLess(taken, SOURCE.index(first_switch))
        # The token is written in one place.
        self.assertEqual(SOURCE.count('> "$OWNER"'), 1)


class HdrListTests(Case):
    """The launch switches off at its end only the outputs WinSteam
    switched on. One the user keeps in HDR was switched off after every
    game."""

    ENABLED = "HDR enabled on {} (with wide colour gamut)"
    ALREADY = "HDR already on {}, left as it is"

    def launch(self, said, then="", hdr="DP-1,DP-2"):
        """Take the session, switch as the script does with the switch
        having printed `said`, then `then`, then end (the EXIT trap tears
        down)."""
        start = SOURCE.index('\nhdr enable "$GAME_HDR"\n')
        end = SOURCE.index("\nunset _o\n", start) + len("\nunset _o\n")
        script = (
            self.preamble()
            + function("hdr_switched") + "\n"
            + 'take_session\n'
            + f"GAME_HDR='{hdr}'\n"
            # The switch is the stand-in above; what it printed is given.
            + 'HDR_SAID=$SAID\n'
            + SOURCE[start:end].replace('\nhdr enable "$GAME_HDR"\n', "\n")
            + then)
        env = dict(os.environ, SAID="\n".join(said))
        result = subprocess.run(["sh", "-c", script], capture_output=True,
                                text=True, timeout=30, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_an_output_that_was_already_on_stays_on(self):
        self.launch([self.ALREADY.format("DP-2"), self.ENABLED.format("DP-1")])

        self.assertEqual(self.hdr_calls(), ["hdr disable DP-1"])
        self.assertFalse(self.hdr_file.exists())

    def test_what_the_launch_switched_is_kept_until_the_teardown(self):
        out = self.launch(
            [self.ENABLED.format("DP-1"), self.ENABLED.format("DP-2")],
            then='echo "LIST $(paste -sd, "$HDR_FILE")"\n'
                 'echo "CALLS $(cat "%s" 2>/dev/null)"\n' % self.calls)

        self.assertIn("LIST DP-1,DP-2\n", out)
        self.assertIn("CALLS \n", out)
        # And at the end, both, once.
        self.assertEqual(self.hdr_calls(), ["hdr disable DP-1,DP-2"])

    def test_nothing_switched_means_nothing_switched_back(self):
        for said in ([self.ALREADY.format("DP-1")],
                     ["WARNING: output 'DP-2' is not connected, skipping"],
                     ["could not enable HDR on DP-1: no KScreen backend"]):
            with self.subTest(said=said):
                self.launch(said, hdr="DP-1")

                self.assertEqual(self.hdr_calls(), [])

    def test_a_live_launchs_list_is_taken_over_and_put_back(self):
        # A FORCE_RESTART from another game while the first one's launch is
        # still alive: the first switched HDMI-A-1, this one finds DP-1
        # already on (the first switched it too) and switches DP-2.
        self.owner.write_text(str(self.other_launch()))
        self.hdr_file.write_text("HDMI-A-1\nDP-1\n")

        self.launch([self.ALREADY.format("DP-1"), self.ENABLED.format("DP-2")])

        self.assertEqual(self.hdr_calls(), ["hdr disable HDMI-A-1,DP-1,DP-2"])

    def test_an_output_on_the_list_is_put_there_once(self):
        # The earlier launch switched DP-1; a compositor that cannot say
        # whether HDR is on has this one switch it again.
        self.owner.write_text(str(self.other_launch()))
        self.hdr_file.write_text("DP-1\n")

        self.launch([self.ENABLED.format("DP-1")], hdr="DP-1")

        self.assertEqual(self.hdr_calls(), ["hdr disable DP-1"])

    def test_the_list_of_a_launch_that_is_gone_is_dropped(self):
        # Its launch was killed before it could put them back; what it
        # named is the user's now, like an output that was already on.
        for previous in ("999999999", "", "not-a-pid", str(os.getpid())):
            with self.subTest(previous=previous):
                self.calls.unlink(missing_ok=True)
                self.owner.write_text(previous)
                self.hdr_file.write_text("HDMI-A-1\n")

                self.launch([self.ENABLED.format("DP-2")], hdr="DP-2")

                self.assertEqual(self.hdr_calls(), ["hdr disable DP-2"])

    def test_a_launch_that_lost_the_session_puts_nothing_back(self):
        self.launch([self.ENABLED.format("DP-1")],
                    then='printf "%s" 4242 > "$OWNER"\n')

        self.assertEqual(self.hdr_calls(), [])
        # The list stays for the owner.
        self.assertEqual(self.hdr_file.read_text(), "DP-1\n")

    def test_the_real_switch_function_is_given_the_list(self):
        """hdr() with a stand-in for the Python tool: the outputs it is
        handed are the list, comma separated."""
        tool = self.dir / "winsteam_hdr.py"
        tool.write_text(
            "import os, sys\n"
            f"open({str(self.calls)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n")
        self.hdr_file.write_text("DP-1\nHDMI-A-1\n")
        script = (
            f'DIR="{self.dir}"\nLOG=/dev/null\nlog() {{ :; }}\n'
            + function("hdr") + "\n"
            + f'HDR_FILE="{self.hdr_file}"\n'
            + re.search(r'^        hdr disable .*$', function("cleanup"),
                        re.M).group(0).strip() + "\n")
        result = subprocess.run(["sh", "-c", script], capture_output=True,
                                text=True, timeout=30)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls.read_text(), "disable DP-1,HDMI-A-1\n")


class GpuReportTests(Case):
    """The GPU profile a launch switches is put back at its teardown, and
    what each step reports does not decide what happens. Written as
    `switch && report || warn`, a report that failed after the switch
    went through ran the warning too: it said the switch failed and
    forgot the profile to restore, and the restore said FAILED after
    restoring."""

    def launch(self):
        """Take the session, switch from pci-old to pci-new as the script
        does, then end (the EXIT trap tears down). Every report about the
        switch and its restore fails, as a log that cannot be written
        does; the tool writes down each call."""
        start = SOURCE.index('        if [ "$GPU_PREV" = "$GAME_GPU" ]; then\n')
        end = SOURCE.index("\n    else\n        # Native, or Flatpak", start)
        tool = self.dir / "gpu-tool"
        tool.write_text(f'#!/bin/sh\necho "$1" >> "{self.dir / "gpu-calls"}"\n')
        tool.chmod(0o755)
        script = (
            self.preamble()
            + 'log() { case "$*" in "gpu switched"*|"gpu restored"*) return 1 ;; esac; '
              'echo "LOG $*"; }\n'
            + f'WINSTEAM_GPU_TOOL="{tool}"\n'
            + 'WINSTEAM_FLATPAK_APP=an.app\n'
            + f'LOG="{self.dir / "log"}"\n'
            + "take_session\n"
            + "GAME_GPU=pci-new\nGPU_PREV=pci-old\n"
            + SOURCE[start:end] + "\n"
            + 'echo "PREV=$GPU_PREV"\n')
        result = subprocess.run(["sh", "-c", script], capture_output=True,
                                text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.dir / "gpu-calls"
        return result, (calls.read_text().splitlines() if calls.exists() else [])

    def test_the_switched_profile_is_restored(self):
        result, calls = self.launch()

        self.assertEqual(calls, ["pci-new", "pci-old"])
        self.assertIn("PREV=pci-old\n", result.stdout)

    def test_a_switch_that_went_through_is_not_reported_as_failed(self):
        result, _calls = self.launch()

        self.assertNotIn("GPU switch to pci-new failed", result.stderr)
        self.assertNotIn("gpu switch FAILED", result.stdout)
        self.assertNotIn("gpu restore FAILED", result.stdout)


class PrimaryFromAlreadyOnTests(unittest.TestCase):
    """The session's primary monitor is the first ticked output in HDR: one
    that was already on counts as much as one switched now."""

    def accepted(self, said):
        script = function("hdr_accepted") + '\nhdr_accepted "$SAID"\n'
        return subprocess.run(["sh", "-c", script], capture_output=True,
                              text=True, timeout=10,
                              env=dict(os.environ, SAID=said)).stdout

    def test_an_output_already_in_hdr_can_be_the_primary(self):
        self.assertEqual(self.accepted(
            "HDR already on DP-2, left as it is\n"
            "HDR enabled on DP-1 (with wide colour gamut)"), "DP-2\n")

    def test_the_order_is_the_one_the_switch_printed(self):
        self.assertEqual(self.accepted(
            "HDR enabled on DP-1 (with wide colour gamut)\n"
            "HDR already on DP-2, left as it is"), "DP-1\n")

    def test_a_refused_or_failed_output_is_not_taken(self):
        self.assertEqual(self.accepted(
            "WARNING: output 'DP-3' is not connected, skipping\n"
            "could not enable HDR on DP-1: no KScreen backend\n"
            "HDR already on DP-2, left as it is"), "DP-2\n")


if __name__ == "__main__":
    unittest.main()
