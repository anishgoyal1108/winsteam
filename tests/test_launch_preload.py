"""A launch gives GameMode's preload and the game's variables to the client, not to its own helpers."""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_renderer_cli import PE32, PE64, write_pe

ROOT = Path(__file__).resolve().parents[1]
APPID = "220"
LIBRARY = "libgamemodeauto.so.0"
CLIENT_LIBRARY = "libgamemode.so.0"
# What the client is started with: the second name is the library the first one opens.
PRELOAD = f"{LIBRARY}:{CLIENT_LIBRARY}"
# A library every process can load, standing in for a preload the caller already had.
EARLIER = "libm.so.6"
# The entry point stand-in names itself with the verb it was given: this one starts the client.
CLIENT = "entry waitforexitandrun"

# Writes down who ran and with which LD_PRELOAD and FIXTURE_VALUE, then goes on as the real tool.
RECORDER = """#!/bin/sh
printf '%s\\t%s\\t%s\\n' {name} "${{LD_PRELOAD-}}" "${{FIXTURE_VALUE-}}" >> "{record}"
{then}
"""

# The client is whichever process the proton stand-in says it is, and only while that one lives.
PGREP = """[ "$*" = "-x steam.exe" ] || exit 1
pid=$(cat "{pid}" 2>/dev/null) || exit 1
kill -0 "$pid" 2>/dev/null || exit 1
echo "$pid"
"""

# Runs the shell the sandbox would run, with the variables --env names, on the host.
FLATPAK = """[ "$1" = run ] || exit 0
shift
options=""
while :; do
    case "$1" in
        --env=*) export "${{1#--env=}}"; options="$options $1"; shift ;;
        --command=sh) shift ;;
        *) break ;;
    esac
done
printf 'flatpak run%s\\n' "$options" >> "{flatpak}"
shift
exec sh "$@"
"""

ENTRY_POINT = """while [ "$1" != -- ]; do shift; done; shift
exec "$@"
"""

# The client stays up until the launch has slept once after the game was dispatched.
PROTON = """#!{python}
# PROTON_NATIVE_STEAM: bypassing builtin steam.exe stub
import json, os, sys, time
base = {base!r}
verb = sys.argv[1]
with open(base + "/record", "a") as record:
    record.write("proton %s\\t%s\\t%s\\n" % (verb, os.environ.get("LD_PRELOAD", ""),
                                         os.environ.get("FIXTURE_VALUE", "")))
with open(base + "/environment-" + verb + ".json", "w") as seen:
    json.dump(dict(os.environ), seen)
{logging}
if verb != "waitforexitandrun":
    sys.exit(0)
with open(base + "/client.pid", "w") as pid:
    pid.write(str(os.getpid()))
deadline = time.monotonic() + 30
while time.monotonic() < deadline:
    names = [line.split("\\t")[0] for line in open(base + "/record")]
    if "proton runinprefix" in names and "sleep" in names[names.index("proton runinprefix"):]:
        break
    time.sleep(0.02)
{leaving}
os.unlink(base + "/client.pid")
"""


def executable(path, text):
    path.write_text(text)
    path.chmod(0o755)


class LaunchCase(unittest.TestCase):
    """The launch scripts as they are, over stand-ins for Proton, the runtime and a few system tools."""

    PROTON_LOGGING = ""
    PROTON_LEAVING = ""
    # How long the wrapper may take to end after its client: the launch does not wait for it.
    PATIENCE = 20

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.record = self.base / "record"
        self.bin = self.base / "bin"
        self.bin.mkdir()
        for name in ("sleep", "pgrep", "grep", "flatpak"):
            real = shutil.which(name) or f"/usr/bin/{name}"
            then = {"sleep": f'exec "{real}" 0.05',
                    "pgrep": PGREP.format(pid=self.base / "client.pid"),
                    "flatpak": FLATPAK.format(flatpak=self.base / "flatpak"),
                    }.get(name, f'exec "{real}" "$@"')
            executable(self.bin / name, RECORDER.format(
                name=name, record=self.record, then=then))
        # GameMode counts as installed wherever the test runs, and nothing reaches a desktop.
        for name in ("gamemoderun", "notify-send", "kscreen-doctor"):
            executable(self.bin / name, "#!/bin/sh\nexit 1\n")
        # Not a library, so the loader gives up on the name and no process registers anywhere.
        (self.base / "lib").mkdir()
        (self.base / "lib" / LIBRARY).write_text("not a library\n")
        (self.base / "lib" / CLIENT_LIBRARY).write_text("not a library\n")
        # A system with both of GameMode's libraries, as its package installs them.
        (self.base / "root" / "usr" / "lib").mkdir(parents=True)
        for name in (LIBRARY, CLIENT_LIBRARY):
            (self.base / "root" / "usr" / "lib" / name).write_text("")
        (self.base / "run").mkdir()
        self.steam = self.base / "steam"
        tool = self.steam / "compatibilitytools.d" / "a-build"
        tool.mkdir(parents=True)
        executable(tool / "proton", PROTON.format(
            python=sys.executable, base=str(self.base),
            logging=self.PROTON_LOGGING, leaving=self.PROTON_LEAVING))
        runtime = self.base / "runtime"
        (runtime / "pressure-vessel" / "bin").mkdir(parents=True)
        executable(runtime / "pressure-vessel" / "bin" / "pressure-vessel-wrap",
                   "#!/bin/sh\n")
        (runtime / "x_platform_1" / "files").mkdir(parents=True)
        (runtime / "x_platform_1" / "files" / "a").write_text("")
        (runtime / "x_platform_1" / "usr-mtree.txt.gz").write_text("")
        executable(runtime / "_v2-entry-point", RECORDER.format(
            name='"entry ${1#--verb=}"', record=self.record, then=ENTRY_POINT))
        (self.base / "modules").mkdir()
        (self.base / "modules" / "10-fits.sh").write_text("exit 0\n")
        (self.base / "config").write_text("")
        self.game()

    def game(self, *lines):
        """The game's section: GameMode on unless a line says otherwise."""
        body = ["NAME=Fixture Game", *lines]
        if not any(line.startswith("GAMEMODE=") for line in lines):
            body.append("GAMEMODE=1")
        (self.base / "games.conf").write_text(
            f"[{APPID}]\n" + "\n".join(body) + "\n")

    def environment(self, **extra):
        dropped = ("FORCE_RESTART", "NO_LAUNCH", "LD_PRELOAD", "PROTON_LOG",
                   "PROTON_LOG_DIR", "DBUS_SESSION_BUS_ADDRESS", "DISPLAY",
                   "WAYLAND_DISPLAY", "WAYLANDDRV_PRIMARY_MONITOR",
                   "FIXTURE_VALUE", "SteamGameId")
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("WINSTEAM_") and key not in dropped}
        environment.update({
            "PATH": f"{self.bin}{os.pathsep}{environment['PATH']}",
            "HOME": str(self.base / "user"),
            "XDG_CONFIG_HOME": str(self.base / "user" / "config"),
            "XDG_RUNTIME_DIR": str(self.base / "run"),
            "LD_LIBRARY_PATH": str(self.base / "lib"),
            "WINSTEAM_HOME": str(ROOT),
            "WINSTEAM_CONFIG": str(self.base / "config"),
            "WINSTEAM_GAMES_CONF": str(self.base / "games.conf"),
            "WINSTEAM_STATE": str(self.base / "state"),
            "WINSTEAM_CACHE": str(self.base / "cache"),
            "WINSTEAM_STEAM_ROOT": str(self.steam),
            "WINSTEAM_FLATPAK": "0",
            "WINSTEAM_TOOL": "a-build",
            "WINSTEAM_RUNTIME_DIR": str(self.base / "runtime"),
            "WINSTEAM_APPID": "7777777",
            "WINSTEAM_PATCH_DIR": str(self.base / "modules"),
            "WINSTEAM_COMPAT_INDEX_URL": "off",
            "WINSTEAM_CEF_MODE": "software",
            "WINSTEAM_HIDRAW_AUTO": "0",
            "WINSTEAM_TOOLS_LIBRARY": "off",
            "WINSTEAM_GAMEMODE_ROOT": str(self.base / "root"),
            "SAFE_FORCE": "1",
            "FORCE_INSTALL_STATE": "1",
        })
        environment.update(extra)
        return environment

    def in_session(self, session):
        """A session's processes that have not ended, each with its state and its whole command line."""
        listed = subprocess.run(
            ["ps", "-ww", "-o", "state=,pid=,args=", "-s", str(session)],
            capture_output=True, text=True).stdout
        # A process that has ended stays listed, in state Z, until its parent collects it, and some never do.
        return "".join(line for line in listed.splitlines(keepends=True)
                       if line.split()[0] != "Z")

    def left_in(self, session):
        """What still runs in a session once it has had the time to empty by itself."""
        deadline = time.monotonic() + self.PATIENCE
        while True:
            left = self.in_session(session)
            if not left or time.monotonic() >= deadline:
                return left
            time.sleep(0.05)

    def run_tree(self, command, **extra):
        """Run a command in a session of its own, end whatever it left, and say what was left."""
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, start_new_session=True, env=self.environment(**extra))
        try:
            output, _ = process.communicate(timeout=90)
        finally:
            left = self.left_in(process.pid)
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
        self.assertEqual(left, "", "the run left processes behind")
        return process.returncode, output

    def launch(self, **extra):
        code, output = self.run_tree(
            ["sh", str(ROOT / "winsteam-game.sh"), APPID], **extra)
        self.assertEqual(code, 0, output)
        return output

    def recorded(self):
        """(who, LD_PRELOAD, FIXTURE_VALUE) for every recorded run, in order."""
        return [tuple(line.split("\t"))
                for line in self.record.read_text().splitlines()]

    def seen_by(self, verb):
        """The environment the proton stand-in had for one verb."""
        return json.loads(
            (self.base / f"environment-{verb}.json").read_text())

    def preloads(self, who):
        return {preload for name, preload, _value in self.recorded()
                if name == who}

    def helpers_after_the_client_started(self):
        """The recorded helpers from the client's start on, by name."""
        names = [name for name, _preload, _value in self.recorded()]
        return set(names[names.index(CLIENT):])


class LeftoverTests(LaunchCase):
    """What the check for leftover processes of a launch waits for, and what it still refuses."""

    # Writes its pid down, then starts a process that outlives it and holds no pipe of the test.
    LINGER = ("import os, subprocess, sys\n"
              "open(sys.argv[1], 'w').write(str(os.getpid()))\n"
              "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(%s)', *sys.argv[2:]],\n"
              "                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n")

    # Says "up" once it holds a child that has ended, which it never collects, and one that runs.
    FAMILY = ("import os, subprocess, sys, time; "
              "ended = subprocess.Popen([sys.executable, '-c', '']); "
              "os.waitid(os.P_PID, ended.pid, os.WEXITED | os.WNOWAIT); "
              "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', 'the-child']); "
              "print('up', flush=True); "
              "time.sleep(60)")

    def linger(self, seconds, *words):
        """Run the command that leaves a process behind; the words end that process's command line."""
        return self.run_tree(
            [sys.executable, "-c", self.LINGER % seconds, str(self.base / "pid"), *words])

    def test_a_process_that_ends_a_moment_after_the_command_is_not_a_leftover(self):
        code, _output = self.linger(0.6)

        self.assertEqual(code, 0)

    def test_a_process_that_stays_is_said_and_ended(self):
        self.PATIENCE = 0.3
        with self.assertRaises(AssertionError) as refused:
            self.linger(60)

        self.assertIn("the run left processes behind", str(refused.exception))
        self.assertIn("time.sleep(60)", str(refused.exception))
        session = (self.base / "pid").read_text()
        deadline = time.monotonic() + 10
        while self.in_session(session) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.in_session(session), "")

    def test_a_leftover_is_named_by_its_whole_command_line_in_a_narrow_terminal(self):
        self.PATIENCE = 0.3
        # A listing is cut at the width the environment names, and at 132 columns with one "w".
        with patch.dict(os.environ, {"COLUMNS": "80", "LINES": "24"}), \
                self.assertRaises(AssertionError) as refused:
            self.linger(60, "x" * 150, "the-last-word")

        self.assertIn("x" * 150 + " the-last-word\n", str(refused.exception))

    def test_a_session_lists_what_runs_a_line_each_and_not_what_has_ended(self):
        family = subprocess.Popen([sys.executable, "-c", self.FAMILY, "the-parent"],
                                  stdout=subprocess.PIPE, text=True, start_new_session=True)

        def end():
            os.killpg(family.pid, signal.SIGKILL)
            family.communicate()
        self.addCleanup(end)
        self.assertEqual(family.stdout.readline(), "up\n")
        states = subprocess.run(["ps", "-o", "state=", "-s", str(family.pid)],
                                capture_output=True, text=True).stdout.split()

        listed = self.in_session(family.pid)

        self.assertEqual((len(states), states.count("Z")), (3, 1))
        self.assertEqual(sorted(line.split()[-1] for line in listed.splitlines()),
                         ["the-child", "the-parent"])

    def test_a_leftover_that_runs_is_said_whatever_its_command_line_holds(self):
        self.PATIENCE = 0.3
        with self.assertRaises(AssertionError) as refused:
            self.linger(60, "Z", "<defunct>")

        self.assertIn("time.sleep(60) Z <defunct>\n", str(refused.exception))


class PreloadTests(LaunchCase):
    """GameMode's library is preloaded into the client's entry point and nowhere else."""

    def test_the_client_gets_the_library_and_the_helpers_do_not(self):
        self.launch()

        self.assertEqual(self.preloads(CLIENT), {PRELOAD})
        self.assertEqual(self.seen_by("waitforexitandrun")["LD_PRELOAD"],
                         PRELOAD)
        for helper in ("sleep", "pgrep", "grep", "entry runinprefix",
                       "proton runinprefix"):
            with self.subTest(helper=helper):
                self.assertEqual(self.preloads(helper), {""})
                self.assertIn(helper, self.helpers_after_the_client_started())

    def test_it_follows_a_preload_the_caller_already_had(self):
        self.launch(LD_PRELOAD=EARLIER)

        self.assertEqual(self.preloads(CLIENT), {f"{EARLIER}:{PRELOAD}"})
        for helper in ("sleep", "pgrep", "grep", "proton runinprefix"):
            with self.subTest(helper=helper):
                self.assertEqual(self.preloads(helper), {EARLIER})

    def test_it_follows_a_preload_from_the_games_own_environment(self):
        self.game(f"ENV=LD_PRELOAD={EARLIER}")

        self.launch()

        self.assertEqual(self.preloads(CLIENT), {f"{EARLIER}:{PRELOAD}"})
        self.assertEqual(self.preloads("sleep"), {""})

    def test_it_follows_a_preload_from_the_global_environment(self):
        self.launch(WINSTEAM_GLOBAL_ENV=f"LD_PRELOAD={EARLIER}")

        self.assertEqual(self.preloads(CLIENT), {f"{EARLIER}:{PRELOAD}"})
        self.assertEqual(self.preloads("sleep"), {""})

    def test_without_gamemode_nothing_is_preloaded(self):
        self.game("GAMEMODE=0")

        self.launch()

        self.assertEqual(self.preloads(CLIENT), {""})
        self.assertNotIn("LD_PRELOAD", self.seen_by("waitforexitandrun"))

    def test_without_gamemode_the_callers_preload_is_left_as_it_was(self):
        self.game("GAMEMODE=0")

        self.launch(LD_PRELOAD=EARLIER)

        self.assertEqual(self.preloads(CLIENT), {EARLIER})


# What the launch scripts run besides the stand-ins, for a PATH that holds no gamemoderun.
HOST_TOOLS = (
    "sh", "python3", "awk", "sed", "grep", "head", "tail", "tr", "cut", "ls", "wc", "cat",
    "dirname", "basename", "sort", "env", "mkdir", "rm", "mv", "cp", "date", "id", "uname",
    "readlink", "find", "stat", "touch", "sleep", "pgrep", "ps", "tee", "setsid", "kill",
    "uniq", "cmp", "true", "false", "expr", "mktemp", "ln", "chmod", "od", "xargs", "nohup",
)


class GameModeSearchTests(LaunchCase):
    """Without gamemoderun on PATH, GameMode counts as installed when its library is found."""

    FOLDERS = ("usr/lib", "usr/lib64", "usr/lib/x86_64-linux-gnu")

    def setUp(self):
        super().setUp()
        (self.bin / "gamemoderun").unlink()
        shutil.rmtree(self.base / "root")
        plain = self.base / "plain"
        plain.mkdir()
        for name in HOST_TOOLS:
            found = shutil.which(name)
            if found and not (self.bin / name).exists():
                (plain / name).symlink_to(found)
        self.path = f"{self.bin}{os.pathsep}{plain}"

    def library_in(self, folder, name=LIBRARY):
        (self.base / "root" / folder).mkdir(parents=True, exist_ok=True)
        (self.base / "root" / folder / name).write_text("")

    def test_the_library_is_found_in_every_folder_a_distribution_keeps_it_in(self):
        for folder in self.FOLDERS:
            with self.subTest(folder=folder):
                shutil.rmtree(self.base / "root", ignore_errors=True)
                self.record.unlink(missing_ok=True)
                self.library_in(folder)

                output = self.launch(PATH=self.path)

                self.assertNotIn("GameMode is not installed", output)
                self.assertIn(LIBRARY, "".join(self.preloads(CLIENT)))

    def test_with_the_library_nowhere_gamemode_is_skipped_and_the_launch_says_so(self):
        output = self.launch(PATH=self.path)

        self.assertIn("gamemode: requested but GameMode is not installed, skipping", output)
        self.assertEqual(self.preloads(CLIENT), {""})

    def test_another_library_in_those_folders_is_not_gamemode(self):
        for folder in self.FOLDERS:
            self.library_in(folder, "libgamemodeauto.so.9")

        output = self.launch(PATH=self.path)

        self.assertIn("GameMode is not installed", output)
        self.assertEqual(self.preloads(CLIENT), {""})

    def test_gamemoderun_on_the_path_is_enough(self):
        executable(self.bin / "gamemoderun", "#!/bin/sh\nexit 1\n")

        output = self.launch(PATH=self.path)

        self.assertNotIn("GameMode is not installed", output)
        self.assertIn(LIBRARY, "".join(self.preloads(CLIENT)))


class ClientLibraryTests(LaunchCase):
    """The library that talks to the daemon is preloaded beside the one that registers the game."""

    FOLDERS = ("usr/lib", "usr/lib64", "usr/lib/x86_64-linux-gnu")

    def system_with(self, folder, *names):
        """A system whose only GameMode libraries are these, in this folder."""
        shutil.rmtree(self.base / "root", ignore_errors=True)
        self.record.unlink(missing_ok=True)
        (self.base / "root" / folder).mkdir(parents=True)
        for name in names:
            (self.base / "root" / folder / name).write_text("")

    def test_both_go_to_the_client_in_the_order_the_loader_needs(self):
        output = self.launch()

        self.assertEqual(self.preloads(CLIENT), {"libgamemodeauto.so.0:libgamemode.so.0"})
        self.assertIn("  gamemode: game will register itself "
                      "(libgamemodeauto and libgamemode preloaded)\n", output)

    def test_the_log_names_what_was_preloaded(self):
        self.launch()

        log = (self.base / "state" / "logs" / "winsteam-game.log").read_text()
        self.assertIn(f"gamemode via LD_PRELOAD={PRELOAD}\n", log)

    def test_the_helpers_of_the_launch_get_neither(self):
        self.launch()

        for helper in ("sleep", "pgrep", "grep", "entry runinprefix", "proton runinprefix"):
            with self.subTest(helper=helper):
                self.assertEqual(self.preloads(helper), {""})

    def test_the_client_library_is_found_in_every_folder(self):
        for folder in self.FOLDERS:
            with self.subTest(folder=folder):
                self.system_with(folder, CLIENT_LIBRARY)

                self.launch()

                self.assertEqual(self.preloads(CLIENT), {PRELOAD})

    def test_a_system_without_the_client_library_gets_the_first_alone_and_is_told(self):
        self.system_with("usr/lib", LIBRARY)

        output = self.launch()

        self.assertEqual(self.preloads(CLIENT), {LIBRARY})
        self.assertIn(
            "  gamemode: libgamemode.so.0 was not found, so only libgamemodeauto is preloaded; "
            "inside the Steam Linux Runtime the game may not register\n", output)
        self.assertNotIn("game will register itself", output)
        log = (self.base / "state" / "logs" / "winsteam-game.log").read_text()
        self.assertIn(f"gamemode via LD_PRELOAD={LIBRARY}\n", log)

    def test_under_flatpak_both_go_in_whatever_the_host_has(self):
        self.system_with("usr/lib")

        output = self.launch(WINSTEAM_FLATPAK="1")

        self.assertEqual(self.preloads(CLIENT), {PRELOAD})
        self.assertNotIn("was not found", output)
        self.assertEqual(self.preloads("flatpak"), {""})


class WordSizeTests(LaunchCase):
    """A 32-bit game registers only where a 32-bit library is installed, and the launch says which it is."""

    PROMISE = "  gamemode: game will register itself (libgamemodeauto and libgamemode preloaded)\n"
    ALONE = ("  gamemode: this game is 32-bit and the 32-bit GameMode library is not installed, so only "
             "the client registers, not the game itself (the package: gamemode.i686 on Fedora, "
             "libgamemodeauto0:i386 on Debian and Ubuntu, lib32-gamemode on Arch)\n")
    NOTED = "gamemode: 32-bit game without a 32-bit libgamemodeauto.so.0, the game itself will not register\n"

    def system(self, *folders, link=None):
        """A system whose GameMode libraries are in these folders; /usr/lib64 is a link where one is named."""
        shutil.rmtree(self.base / "root", ignore_errors=True)
        self.record.unlink(missing_ok=True)
        for folder in folders:
            (self.base / "root" / folder).mkdir(parents=True, exist_ok=True)
            for name in (LIBRARY, CLIENT_LIBRARY):
                (self.base / "root" / folder / name).write_text("")
        if link:
            (self.base / "root" / "usr" / "lib64").symlink_to(link)

    def game_for(self, machine):
        """The game installed, its one executable built for this machine."""
        apps = self.steam / "steamapps"
        write_pe(apps / "common" / "Fixture Game" / "game.exe", machine)
        (apps / f"appmanifest_{APPID}.acf").write_text(
            '"AppState"\n{\n'
            f'\t"appid"\t\t"{APPID}"\n\t"name"\t\t"Fixture Game"\n'
            '\t"StateFlags"\t\t"4"\n\t"installdir"\t\t"Fixture Game"\n}\n')

    def said(self, output):
        """The lines of a launch about GameMode."""
        return "".join(line for line in output.splitlines(keepends=True) if "gamemode:" in line)

    def log(self):
        return (self.base / "state" / "logs" / "winsteam-game.log").read_text()

    def test_beside_the_64_bit_library_alone_a_32_bit_game_is_told_it_will_not_register(self):
        for folder in ("usr/lib64", "usr/lib/x86_64-linux-gnu"):
            with self.subTest(folder=folder):
                self.system(folder)
                self.game_for(PE32)

                output = self.launch()

                self.assertEqual(self.said(output), self.ALONE)
                self.assertIn(self.NOTED, self.log())

    def test_the_client_is_started_with_the_preload_all_the_same(self):
        self.system("usr/lib64")
        self.game_for(PE32)

        self.launch()

        self.assertEqual(self.preloads(CLIENT), {PRELOAD})
        self.assertIn(f"gamemode via LD_PRELOAD={PRELOAD}\n", self.log())

    def test_a_usr_lib_that_holds_the_64_bit_libraries_is_not_a_32_bit_folder(self):
        for name, link in (("a /usr/lib64 that is a link to it", "lib"), ("no /usr/lib64", None)):
            with self.subTest(system=name):
                self.system("usr/lib", link=link)
                self.game_for(PE32)

                self.assertEqual(self.said(self.launch()), self.ALONE)

    def test_a_64_bit_game_keeps_the_promise(self):
        self.system("usr/lib64")
        self.game_for(PE64)

        output = self.launch()

        self.assertEqual(self.said(output), self.PROMISE)
        self.assertNotIn("32-bit", self.log())

    def test_a_game_whose_word_size_is_not_known_keeps_the_promise(self):
        self.system("usr/lib64")

        self.assertEqual(self.said(self.launch()), self.PROMISE)

    def test_a_32_bit_game_keeps_the_promise_wherever_the_32_bit_library_is_installed(self):
        for folders, link in ((("usr/lib64", "usr/lib"), None),
                              (("usr/lib/x86_64-linux-gnu", "usr/lib/i386-linux-gnu"), None),
                              (("usr/lib", "usr/lib32"), "lib")):
            with self.subTest(folders=folders):
                self.system(*folders, link=link)
                self.game_for(PE32)

                output = self.launch()

                self.assertEqual(self.said(output), self.PROMISE)
                self.assertNotIn("32-bit", self.log())

    def test_only_the_library_that_registers_the_game_counts_as_the_32_bit_one(self):
        for folder in ("usr/lib32", "usr/lib/i386-linux-gnu", "usr/lib"):
            for other in (CLIENT_LIBRARY, "libgamemodeauto.so.9"):
                with self.subTest(folder=folder, other=other):
                    self.system("usr/lib64")
                    (self.base / "root" / folder).mkdir(parents=True, exist_ok=True)
                    (self.base / "root" / folder / other).write_text("")
                    self.game_for(PE32)

                    self.assertEqual(self.said(self.launch()), self.ALONE)

    def test_a_system_without_the_client_library_is_told_that_and_nothing_more(self):
        self.system()
        (self.base / "root" / "usr" / "lib64").mkdir(parents=True)
        (self.base / "root" / "usr" / "lib64" / LIBRARY).write_text("")
        self.game_for(PE32)

        said = self.said(self.launch())

        self.assertIn("libgamemode.so.0 was not found", said)
        self.assertEqual(said.count("gamemode:"), 1)

    def test_under_flatpak_the_hosts_folders_are_not_asked(self):
        self.system("usr/lib64")
        self.game_for(PE32)

        output = self.launch(WINSTEAM_FLATPAK="1")

        self.assertEqual(self.said(output), self.PROMISE)
        self.assertNotIn("32-bit", self.log())


class FlatpakPreloadTests(LaunchCase):
    """Under Flatpak the library is set inside the sandbox, on the entry point alone."""

    def options(self):
        """The --env options of each flatpak run, in order."""
        return (self.base / "flatpak").read_text().splitlines()

    def test_neither_flatpak_nor_the_sandbox_shell_gets_the_library(self):
        self.launch(WINSTEAM_FLATPAK="1")

        self.assertEqual(self.preloads(CLIENT), {PRELOAD})
        self.assertEqual(self.preloads("flatpak"), {""})
        self.assertEqual(self.preloads("proton runinprefix"), {""})
        self.assertEqual(set(self.options()), {"flatpak run"})

    def test_the_callers_preload_still_crosses_with_env(self):
        self.launch(WINSTEAM_FLATPAK="1", LD_PRELOAD=EARLIER)

        self.assertEqual(self.preloads(CLIENT), {f"{EARLIER}:{PRELOAD}"})
        self.assertNotIn("gamemode", " ".join(self.preloads("flatpak")))
        self.assertEqual(set(self.options()),
                         {f"flatpak run --env=LD_PRELOAD={EARLIER}"})


class GameEnvironmentTests(LaunchCase):
    """The game's variables go to the client's wrapper and stay out of the launch's own shell."""

    def test_the_client_gets_them_and_the_later_helpers_do_not(self):
        self.game("ENV=FIXTURE_VALUE=1 DXVK_HUD=fps")

        self.launch()

        client = self.seen_by("waitforexitandrun")
        self.assertEqual((client["FIXTURE_VALUE"], client["DXVK_HUD"]),
                         ("1", "fps"))
        values = {name: {value for who, _preload, value in self.recorded()
                         if who == name}
                  for name in (CLIENT, "sleep", "proton runinprefix")}
        self.assertEqual(values, {CLIENT: {"1"}, "sleep": {""},
                                  "proton runinprefix": {""}})
        self.assertNotIn("DXVK_HUD", self.seen_by("runinprefix"))

    def test_a_variable_named_like_one_of_the_scripts_own_changes_nothing(self):
        self.game("ENV=LOG=/nonexistent/log APPID=1 DIR=/nonexistent "
                  "GAME_PRELOAD=/nonexistent/other.so")

        output = self.launch()

        self.assertIn(f"dispatching steam://rungameid/{APPID}", output)
        log = (self.base / "state" / "logs" / "winsteam-game.log").read_text()
        self.assertIn(f"dispatched rungameid/{APPID} rc=0", log)
        self.assertIn("client exited", log)
        client = self.seen_by("waitforexitandrun")
        self.assertEqual(client["WINSTEAM_SESSION_APPID"], APPID)
        self.assertEqual(client["LD_PRELOAD"], PRELOAD)

    def test_the_wrapper_is_told_whose_session_it_is(self):
        self.launch()

        self.assertEqual(
            self.seen_by("waitforexitandrun")["WINSTEAM_SESSION_APPID"], APPID)
        self.assertNotIn("WINSTEAM_SESSION_APPID", self.seen_by("runinprefix"))


if __name__ == "__main__":
    unittest.main()
