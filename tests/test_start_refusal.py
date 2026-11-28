"""A start from outside the launcher asks the install state first.

The launcher refuses Play for a game that is installed and cannot start yet.
A desktop entry and `winsteam-game.sh APPID` did not ask: they started the
session and handed the game to a client that could not run it. Now the
launch script asks winsteam_games.py before it starts anything, and refuses
with the launcher's text, rc 5.

Every fixture holds a Windows executable in the game's tree, so the tree
alone would call the game ready: only the manifest (or the app cache) can
give a refusal.
"""

import os
import pty
import re
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import PropertyMock, patch

import winsteam.games as games
from winsteam.env import Env

ROOT = Path(__file__).resolve().parents[1]
APPID = "4815162"


def write_game(library, flags="4", build="7", target="7", depots=(),
               tree=True, appid=APPID, installdir="Fixture Game",
               name="Fixture Game"):
    steamapps = library / "steamapps"
    steamapps.mkdir(parents=True, exist_ok=True)
    if tree:
        game = steamapps / "common" / installdir
        game.mkdir(parents=True, exist_ok=True)
        (game / "game.exe").write_bytes(b"MZ")
    installed = "".join(
        f'\t\t"{d}"\n\t\t{{\n\t\t\t"manifest"\t\t"1"\n\t\t}}\n' for d in depots)
    (steamapps / f"appmanifest_{appid}.acf").write_text(
        '"AppState"\n{\n'
        f'\t"appid"\t\t"{appid}"\n\t"name"\t\t"{name}"\n'
        f'\t"StateFlags"\t\t"{flags}"\n\t"installdir"\t\t"{installdir}"\n'
        f'\t"SizeOnDisk"\t\t"2"\n\t"buildid"\t\t"{build}"\n'
        f'\t"TargetBuildID"\t\t"{target}"\n'
        f'\t"InstalledDepots"\n\t{{\n{installed}\t}}\n'
        '}\n')
    return steamapps


class StartRefusalTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.library = self.dir / "library"

    def refusal(self, metadata=None, libraries=None):
        with patch.object(Env, "libraries", new_callable=PropertyMock,
                          return_value=libraries or [self.library / "steamapps"]), \
                patch.object(games, "steam_game_metadata",
                             return_value=metadata or {}):
            return games.start_refusal(APPID)

    def test_an_unfinished_install_is_refused(self):
        write_game(self.library, flags="2")

        self.assertEqual(self.refusal(), (
            "Steam has not finished installing this game.\n\n"
            "Open Windows Steam, let the download finish, then start the "
            "game again."))

    def test_a_pending_newer_build_is_refused(self):
        write_game(self.library, flags="6", build="7", target="8")

        self.assertEqual(self.refusal(), games.update_refusal(
            games.REASON_NEW_BUILD, "then start the game again"))
        self.assertIn("newer build", self.refusal())

    def test_another_platforms_files_are_refused(self):
        # Fully installed, an .exe in the tree: only the app cache's word on
        # the depot says these are the Linux build's files.
        write_game(self.library, flags="4", depots=["9001"])
        metadata = {APPID: {"depots": {"9001": ("linux",)}}}

        self.assertIn("still has its Linux files", self.refusal(metadata))
        self.assertEqual(self.refusal({APPID: {"depots": {"9001": ("windows",)}}}),
                         "")

    def test_a_ready_install_is_not_refused(self):
        write_game(self.library, flags="4")

        self.assertEqual(self.refusal(), "")

    def test_a_game_with_no_files_or_no_manifest_goes_on(self):
        # Windows Steam offers to install it; that is not the launch's to stop.
        write_game(self.library, flags="2", tree=False)
        self.assertEqual(self.refusal(), "")
        (self.library / "steamapps" / f"appmanifest_{APPID}.acf").unlink()
        self.assertEqual(self.refusal(), "")

    def test_the_manifest_is_found_in_any_library(self):
        # Another game, ready, in the first library.
        write_game(self.library, flags="4", appid="1", installdir="Other")
        other = self.dir / "other"
        write_game(other, flags="2")

        self.assertIn("not finished installing", self.refusal(
            libraries=[self.library / "steamapps", other / "steamapps"]))


class TextTests(unittest.TestCase):
    # The launcher's dialogs as they read before the texts moved to
    # winsteam.games: Play says exactly what it said.
    DIALOGS = {
        games.REASON_LINUX_FILES:
            "This game still has its Linux files, so Windows Steam cannot "
            "start it yet.\n\nOpen Windows Steam, let it update the game, "
            "then press Refresh here.",
        games.REASON_MAC_FILES:
            "This game still has its macOS files, so Windows Steam cannot "
            "start it yet.\n\nOpen Windows Steam, let it update the game, "
            "then press Refresh here.",
        games.REASON_NEW_BUILD:
            "Steam has a newer build of this game than the one installed, "
            "and Windows Steam has not installed it yet.\n\nOpen Windows "
            "Steam, let it update the game, then press Refresh here.",
        games.REASON_UNFINISHED:
            "Steam has not finished installing this game.\n\nOpen Windows "
            "Steam, let the download finish, then press Refresh here.",
        games.REASON_NO_FILES:
            "This game's files are not in the library any more: another "
            "Steam client removed them.\n\nOpen Windows Steam, let it "
            "download the game again, then press Refresh here.",
    }

    def test_the_launchers_dialogs_are_unchanged(self):
        import winsteam_launcher as launcher

        for reason, dialog in self.DIALOGS.items():
            with self.subTest(reason=reason):
                self.assertEqual(launcher.update_texts(reason)[1], dialog)
                self.assertEqual(games.update_refusal(reason), dialog)

    def test_a_start_elsewhere_says_the_same_with_its_own_last_step(self):
        for reason, dialog in self.DIALOGS.items():
            with self.subTest(reason=reason):
                self.assertEqual(
                    games.update_refusal(reason, "then start the game again"),
                    dialog.replace("then press Refresh here",
                                   "then start the game again"))


class CommandTests(unittest.TestCase):
    def run_main(self, argv, refusal=""):
        import contextlib
        import io

        out = io.StringIO()
        with patch.object(games, "start_refusal", return_value=refusal) as asked, \
                contextlib.redirect_stdout(out):
            code = games.main(argv)
        return code, out.getvalue(), asked

    def test_a_refusal_is_printed_with_exit_code_5(self):
        code, out, asked = self.run_main(
            ["winsteam_games.py", "refusal", APPID], "Not yet.\n\nWait.")

        self.assertEqual((code, out), (5, "Not yet.\n\nWait.\n"))
        asked.assert_called_once_with(APPID)

    def test_a_game_that_can_start_prints_nothing(self):
        self.assertEqual(
            self.run_main(["winsteam_games.py", "refusal", APPID])[:2], (0, ""))

    def test_a_name_is_printed_and_none_is_exit_code_1(self):
        import contextlib
        import io

        for name, expected in (("Half-Life 2", (0, "Half-Life 2\n")),
                               ("", (1, ""))):
            with self.subTest(name=name):
                out = io.StringIO()
                with patch.object(games, "game_name", return_value=name) as asked, \
                        contextlib.redirect_stdout(out):
                    code = games.main(["winsteam_games.py", "name", APPID])
                self.assertEqual((code, out.getvalue()), expected)
                asked.assert_called_once_with(APPID)

    def test_anything_else_is_a_usage_error(self):
        for argv in (["x"], ["x", "refusal"], ["x", "refusal", "abc"],
                     ["x", "name"], ["x", "name", "abc"],
                     ["x", "state", APPID], ["x", "refusal", APPID, "more"]):
            with self.subTest(argv=argv):
                code, out, asked = self.run_main(argv)
                self.assertEqual(code, 2)
                asked.assert_not_called()


class GameNameTests(unittest.TestCase):
    """The name Steam has for a game, for a launch with no NAME=."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.library = Path(directory.name) / "library"

    def name(self, metadata=None):
        with patch.object(Env, "libraries", new_callable=PropertyMock,
                          return_value=[self.library / "steamapps"]), \
                patch.object(games, "steam_game_metadata",
                             return_value=metadata or {}):
            return games.game_name(APPID)

    def test_the_manifest_names_an_installed_game(self):
        write_game(self.library, name="Half-Life 2")

        self.assertEqual(self.name({APPID: {"name": "Cached"}}), "Half-Life 2")

    def test_the_app_cache_names_one_whose_manifest_has_the_placeholder(self):
        write_game(self.library, name=f"appid_{APPID}")

        self.assertEqual(self.name({APPID: {"name": "Half-Life 2"}}),
                         "Half-Life 2")
        self.assertEqual(self.name(), "")

    def test_the_app_cache_names_one_that_is_not_installed(self):
        self.library.mkdir()

        self.assertEqual(self.name({APPID: {"name": "Half-Life 2"}}),
                         "Half-Life 2")
        self.assertEqual(self.name(), "")


class LaunchScriptTests(unittest.TestCase):
    """The whole of winsteam-game.sh, with WINSTEAM_HOME a directory of
    stand-ins: the real winsteam-env.sh and winsteam_games.py, and helpers
    that only write down that they were called. A launch the gate lets
    through reaches the stand-in wrapper, which ends it with rc 1.
    winsteam_compat.py is there because winsteam.env reads build tags with
    it."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.home = self.base / "home"
        self.home.mkdir()
        for name in ("winsteam-env.sh", "winsteam_games.py"):
            (self.home / name).write_bytes((ROOT / name).read_bytes())
        (self.home / "winsteam").symlink_to(ROOT / "winsteam")
        (self.home / "winsteam_compat.py").symlink_to(ROOT / "winsteam_compat.py")
        self.called = self.base / "called"
        for name in ("run-winsteam-safe.sh", "winsteam_hdr.py",
                     "winsteam-url-handler.sh", "winsteam-stop.sh"):
            stub = self.home / name
            stub.write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.called}"\n'
                            + ("exit 1\n" if name != "winsteam_hdr.py" else ""))
            stub.chmod(0o755)
        (self.home / "winsteam_hdr.py").write_text(
            f"import sys\nopen({str(self.called)!r}, 'a').write("
            "'winsteam_hdr.py ' + ' '.join(sys.argv[1:]) + '\\n')\n")
        self.bin = self.base / "bin"
        self.bin.mkdir()
        notify = self.bin / "notify-send"
        notify.write_text(
            "#!/usr/bin/python3\nimport sys\n"
            f"open({str(self.base / 'notified')!r}, 'a').write("
            "repr(sys.argv[1:]) + '\\n')\n")
        notify.chmod(0o755)
        self.steam = self.base / "steam"
        self.state = self.base / "state"
        (self.base / "games.conf").write_text(
            f"[{APPID}]\nNAME=Fixture Game\nHDR=DP-2\n")
        (self.base / "config").write_text("")

    def launch(self, tty=False, appid=APPID, **extra):
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("WINSTEAM_")
                       and key not in ("FORCE_RESTART", "NO_LAUNCH",
                                       "FORCE_INSTALL_STATE")}
        environment.update({
            "PATH": f"{self.bin}:{environment['PATH']}",
            "HOME": str(self.base / "user"),
            "XDG_CONFIG_HOME": str(self.base / "user" / "config"),
            "WINSTEAM_HOME": str(self.home),
            "WINSTEAM_CONFIG": str(self.base / "config"),
            "WINSTEAM_GAMES_CONF": str(self.base / "games.conf"),
            "WINSTEAM_STATE": str(self.state),
            "WINSTEAM_CACHE": str(self.base / "cache"),
            "WINSTEAM_STEAM_ROOT": str(self.steam),
            "WINSTEAM_FLATPAK": "0",
            "WINSTEAM_APPID": "7777777",
            "WINSTEAM_CEF_MODE": "software",
            "WINSTEAM_COMPAT_INDEX_URL": "off",
        })
        environment.update(extra)
        stderr = subprocess.PIPE
        if tty:
            leader, follower = pty.openpty()
            self.addCleanup(os.close, leader)
            stderr = follower
        result = subprocess.run(
            ["sh", str(ROOT / "winsteam-game.sh"), appid],
            stdout=subprocess.PIPE, stderr=stderr, text=True, timeout=60,
            env=environment)
        if tty:
            os.close(follower)
        return result

    def calls(self):
        return (self.called.read_text().splitlines()
                if self.called.exists() else [])

    def log(self):
        return (self.state / "logs" / "winsteam-game.log").read_text()

    TEXT = ("Steam has not finished installing this game.\n\nOpen Windows "
            "Steam, let the download finish, then start the game again.")

    def test_an_unfinished_install_is_refused_before_anything_starts(self):
        write_game(self.steam, flags="2")

        result = self.launch()

        self.assertEqual(result.returncode, 5, result.stderr)
        self.assertEqual(result.stderr, (
            f"Fixture Game cannot start yet.\n\n{self.TEXT}\n\n"
            "To start it all the same: FORCE_INSTALL_STATE=1 "
            f"{ROOT / 'winsteam-game.sh'} {APPID}\n"))
        self.assertIn("[game] refused: the install cannot start yet: "
                      "Steam has not finished installing this game.\n",
                      self.log())
        # Nobody at a terminal (a desktop entry): a notification too.
        self.assertEqual(
            (self.base / "notified").read_text(),
            repr(["-a", "WinSteam", "-i", "dialog-warning",
                  "Fixture Game cannot start yet", self.TEXT]) + "\n")
        # Nothing was switched or started, and the session is nobody's.
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.state / "session-owner").exists())

    def test_at_a_terminal_there_is_no_notification(self):
        write_game(self.steam, flags="2")

        result = self.launch(tty=True)

        self.assertEqual(result.returncode, 5)
        self.assertFalse((self.base / "notified").exists())
        self.assertIn("refused: the install cannot start yet", self.log())

    def test_an_appid_that_is_not_a_number_is_a_usage_error(self):
        # winsteam_games.py refuses it too, but by then the script would
        # have taken its usage line for the game's name and gone on.
        write_game(self.steam, flags="4")

        result = self.launch(appid="abc")

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("usage:", result.stderr)
        self.assertNotIn("launching:", result.stdout)
        self.assertEqual(self.calls(), [])

    def test_an_empty_appid_is_a_usage_error(self):
        write_game(self.steam, flags="4")

        result = self.launch(appid="")

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("usage:", result.stderr)
        self.assertNotIn("launching:", result.stdout)
        self.assertEqual(self.calls(), [])

    def test_a_started_client_gets_the_game_and_postlaunch_its_pid(self):
        # The launch tail: PRELAUNCH, the rungameid dispatch, the pid hunt
        # in the client's log and POSTLAUNCH. The wrapper stub becomes a
        # stand-in client: this interpreter named steam.exe in the
        # fixture's prefix, alive for four seconds; sleep is an instant exit.
        installdir = f"Fixture Game {uuid.uuid4().hex}"
        write_game(self.steam, flags="4", installdir=installdir)
        python = os.path.realpath(sys.executable)
        client = self.base / "client" / "steam.exe"
        client.parent.mkdir()
        client.symlink_to(python)
        wrapper = self.home / "run-winsteam-safe.sh"
        wrapper.write_text(
            "#!/bin/sh\n"
            f'echo "run-winsteam-safe.sh $*" >> "{self.called}"\n'
            'WINEPREFIX="$WINSTEAM_PREFIX"; export WINEPREFIX\n'
            f'exec "{client}" -c "import time; time.sleep(4)"\n')
        (self.bin / "sleep").write_text("#!/bin/sh\nexit 0\n")
        (self.bin / "sleep").chmod(0o755)
        marker, post = self.base / "prelaunched", self.base / "postlaunch"
        (self.base / "games.conf").write_text(
            f"[{APPID}]\nNAME=Fixture Game\n"
            f"PRELAUNCH=touch '{marker}'\n"
            f"POSTLAUNCH=printf '%s %s' \"$GAMEPID\" \"$GAMEEXE\" > '{post}'\n")
        root = self.base / f"prefix-{os.getpid()}"
        steam_dir = root / "pfx" / "drive_c" / "Program Files (x86)" / "Steam"
        (steam_dir / "logs").mkdir(parents=True)
        exe = f"C:\\Program Files (x86)\\Steam\\steamapps\\common\\{installdir}\\Game.exe"
        (steam_dir / "logs" / "console_log.txt").write_text(
            f'[2026-11-28 12:00:00] Game process updated : AppID {APPID} '
            f'""{exe}"", ProcID 1234\n')
        game = subprocess.Popen(
            [python, "-c", "import time; time.sleep(60)", exe],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
        self.addCleanup(game.wait, 10)
        self.addCleanup(game.kill)
        cmdline = Path(f"/proc/{game.pid}/cmdline")
        deadline = time.monotonic() + 10
        while installdir.encode() not in cmdline.read_bytes():
            self.assertLess(time.monotonic(), deadline, "the game never ran")
            time.sleep(0.01)

        result = self.launch(WINSTEAM_PREFIX_ROOT=str(root))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"winsteam-url-handler.sh steam://rungameid/{APPID}",
                      self.calls())
        out = result.stdout
        self.assertLess(out.index("  prelaunch: "),
                        out.index(f"  dispatching steam://rungameid/{APPID}"))
        self.assertIn(f"(pid {game.pid})", out)
        deadline = time.monotonic() + 10
        while not (marker.exists() and post.exists() and post.read_text()):
            self.assertLess(time.monotonic(), deadline,
                            "PRELAUNCH or POSTLAUNCH never ran")
            time.sleep(0.05)
        self.assertEqual(post.read_text(), f"{game.pid} Game.exe")

    def test_a_ready_install_goes_on(self):
        write_game(self.steam, flags="4")

        result = self.launch()

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("run-winsteam-safe.sh ", self.calls())
        self.assertNotIn("cannot start yet", result.stderr)
        self.assertNotIn("install check", result.stderr + self.log())
        self.assertFalse((self.base / "notified").exists())

    # The check itself failing says nothing about the game. It happened
    # where winsteam_games.py could not import and an unfinished
    # install started without a word. The start goes on, and says so.
    WARNING = ("WARNING: the install check for Fixture Game could not run "
               "(exit {rc}; see {log}). The game starts without it.\n")

    def test_a_check_that_cannot_run_is_said_and_the_start_goes_on(self):
        write_game(self.steam, flags="2")
        (self.home / "winsteam_games.py").write_text(
            "import winsteam_no_such_module\n")

        result = self.launch()

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("run-winsteam-safe.sh ", self.calls())
        self.assertIn(self.WARNING.format(
            rc=1, log=self.state / "logs" / "winsteam-game.log"),
            result.stderr)
        self.assertNotIn("cannot start yet", result.stderr)
        self.assertIn("[game] install check could not run (exit 1); the "
                      "game starts without it\n", self.log())
        self.assertIn("ModuleNotFoundError", self.log())
        self.assertFalse((self.base / "notified").exists())

    def test_a_refusal_without_a_reason_is_a_check_that_did_not_run(self):
        write_game(self.steam, flags="2")
        (self.home / "winsteam_games.py").write_text("raise SystemExit(5)\n")

        result = self.launch()

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("run-winsteam-safe.sh ", self.calls())
        self.assertIn(self.WARNING.format(
            rc=5, log=self.state / "logs" / "winsteam-game.log"),
            result.stderr)
        self.assertIn("[game] install check could not run (exit 5)",
                      self.log())

    def test_forced_or_session_only_starts_go_on(self):
        write_game(self.steam, flags="2")
        for variable in ("FORCE_INSTALL_STATE", "NO_LAUNCH"):
            with self.subTest(variable=variable):
                self.called.unlink(missing_ok=True)

                result = self.launch(**{variable: "1"})

                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("run-winsteam-safe.sh ", self.calls())
                self.assertNotIn("cannot start yet", result.stderr)

    # No NAME= in the games file, and the messages name the game as
    # Steam does. The manifest's name differs from the games file's here,
    # so each message shows which one it took.
    def test_a_game_with_no_section_is_named_as_steam_names_it(self):
        (self.base / "games.conf").write_text("")
        write_game(self.steam, flags="2", name="Half-Life 2")

        result = self.launch()

        self.assertEqual(result.returncode, 5, result.stderr)
        self.assertIn("launching: Half-Life 2 (4815162)\n", result.stdout)
        self.assertTrue(result.stderr.startswith(
            "No config for appid 4815162 in "))
        self.assertIn("\nHalf-Life 2 cannot start yet.\n", result.stderr)
        self.assertIn("'Half-Life 2 cannot start yet'",
                      (self.base / "notified").read_text())
        self.assertIn("[game] === Half-Life 2 (4815162)", self.log())

    def test_a_section_with_no_name_is_named_as_steam_names_it_too(self):
        (self.base / "games.conf").write_text(f"[{APPID}]\nHDR=DP-2\n")
        write_game(self.steam, flags="2", name="Half-Life 2")

        result = self.launch()

        self.assertIn("launching: Half-Life 2 (4815162)\n", result.stdout)
        self.assertIn("Half-Life 2 cannot start yet.", result.stderr)

    def test_the_games_files_name_wins(self):
        write_game(self.steam, flags="2", name="Half-Life 2")

        result = self.launch()

        self.assertIn("launching: Fixture Game (4815162)\n", result.stdout)
        self.assertNotIn("Half-Life 2", result.stdout + result.stderr)

    def test_a_game_steam_does_not_know_is_still_appid_n(self):
        (self.base / "games.conf").write_text("")

        result = self.launch(FORCE_INSTALL_STATE="1")

        self.assertIn("launching: appid 4815162 (4815162)\n", result.stdout)

    def test_the_refusal_is_asked_for_before_any_switch(self):
        source = (ROOT / "winsteam-game.sh").read_text()
        asked = source.index('"$DIR/winsteam_games.py" refusal "$APPID"')

        for later in ("\nrunning=0\n", "\ni_own_session || take_session\n",
                      'hdr enable "$GAME_HDR"', '"$DIR/run-winsteam-safe.sh"'):
            with self.subTest(later=later):
                self.assertLess(asked, source.index(later))


if __name__ == "__main__":
    unittest.main()
