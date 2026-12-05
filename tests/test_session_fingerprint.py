"""A running session is reused by its own game only while the game's settings are those it started with."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PyQt6.QtWidgets import QMessageBox, QPlainTextEdit

import winsteam.games as games
import winsteam_launcher as launcher
from winsteam.env import env
from tests.test_launch_preload import APPID, LaunchCase, executable
from tests.test_launcher_widgets import (FakeRunner, LauncherWidgetTest,
                                         launcher_stand_in)
from tests.test_proton_log_kept import BesideAClientCase

ROOT = Path(__file__).resolve().parents[1]
GAME_SH = ROOT / "winsteam-game.sh"
RESTART_LINE = f"FORCE_RESTART=1 {GAME_SH} {APPID}"
NO_RECORD = "unknown (Steam was started without a record of its settings)"

# One other value for each input of the section, and what the editor calls that input.
SECTION_CHANGES = (
    ("ENV=DXVK_HUD=full", "environment"),
    ("RENDERER=d3d9", "renderer"),
    ("UIMODE=bigpicture", "client UI"),
    ("HDR=DP-1", "HDR output"),
    ("GAMEMODE=1", "GameMode"),
    ("ARGS=-novid", "arguments"),
    ("GPU=card1", "GPU profile"),
)


class SettingsCase(unittest.TestCase):
    """A config, a games file and a state directory of the test's own, read by the module in this process."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        os.environ.pop("WINSTEAM_GLOBAL_ENV", None)
        os.environ.update(
            WINSTEAM_CONFIG=str(self.base / "config"),
            WINSTEAM_GAMES_CONF=str(self.base / "games.conf"),
            WINSTEAM_STATE=str(self.base / "state"))
        env.reload()
        (self.base / "state").mkdir()
        self.record = self.base / "state" / "session-fingerprint"
        self.assertEqual(games.session_fingerprint_file(), self.record)
        self.game("ENV=DXVK_HUD=fps", "RENDERER=dxvk")

    def game(self, *lines):
        (self.base / "games.conf").write_text(
            f"[{APPID}]\n" + "".join(f"{line}\n" for line in lines))

    def shared(self, text):
        (self.base / "config").write_text(f"WINSTEAM_GLOBAL_ENV={text}\n")

    def profile(self, renderer, text):
        path = self.base / "renderers" / APPID / f"{renderer}.conf"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def start(self):
        """Leave the record a client started now would leave."""
        self.record.write_text(games.session_fingerprint(APPID) + "\n")

    def command(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = games.main(["winsteam_games.py", *argv])
        return code, out.getvalue()


class FingerprintTests(SettingsCase):
    def test_it_is_one_line_with_a_word_for_every_input(self):
        fingerprint = games.session_fingerprint(APPID)

        self.assertNotIn("\n", fingerprint)
        self.assertEqual([word.split(":")[0] for word in fingerprint.split()],
                         list(games.SESSION_INPUTS))

    def test_the_same_settings_give_the_same_one(self):
        self.start()

        self.assertEqual(games.session_fingerprint(APPID) + "\n",
                         self.record.read_text())
        self.assertEqual(games.session_changes(APPID), [])

    def test_another_games_settings_give_another(self):
        mine = games.session_fingerprint(APPID)

        self.assertNotEqual(games.session_fingerprint("440"), mine)

    def test_each_input_of_the_section_is_named_when_it_changes(self):
        for line, label in SECTION_CHANGES:
            with self.subTest(line=line):
                key = line.split("=")[0]
                self.game("ENV=DXVK_HUD=fps", "RENDERER=dxvk")
                self.start()

                self.game(*(kept for kept in ("ENV=DXVK_HUD=fps", "RENDERER=dxvk")
                            if not kept.startswith(key)), line)

                self.assertEqual(games.session_changes(APPID), [label])

    def test_several_changes_are_named_in_the_editors_order(self):
        self.start()

        self.game("GPU=card1", "ARGS=-novid", "ENV=DXVK_HUD=fps", "RENDERER=dxvk")

        self.assertEqual(games.session_changes(APPID),
                         ["arguments", "GPU profile"])

    def test_what_every_launch_reads_for_itself_is_no_change(self):
        self.start()

        self.game("ENV=DXVK_HUD=fps", "RENDERER=dxvk", "NAME=Another Name",
                  "PRELAUNCH=true", "POSTLAUNCH=true")

        self.assertEqual(games.session_changes(APPID), [])

    def test_every_key_of_a_section_is_the_sessions_or_the_launchs(self):
        session = set(games.SESSION_INPUTS) & set(games.KEYS)

        self.assertEqual(session | set(games.LAUNCH_KEYS), set(games.KEYS))
        self.assertEqual(session & set(games.LAUNCH_KEYS), set())

    def test_values_the_launch_reads_alike_are_no_change(self):
        self.game()
        self.start()

        for lines in (("GAMEMODE=0", "UIMODE=desktop", "GPU=auto",
                       "RENDERER=auto", "ENV=", "HDR=", "ARGS="),
                      ("GAMEMODE=", "UIMODE=", "GPU=", "RENDERER=")):
            with self.subTest(lines=lines):
                self.game(*lines)

                self.assertEqual(games.session_changes(APPID), [])

    def test_a_game_with_no_section_is_one_with_an_empty_section(self):
        self.game()
        self.start()

        (self.base / "games.conf").write_text("")

        self.assertEqual(games.session_changes(APPID), [])

    def test_the_spacing_of_the_environment_is_no_change(self):
        self.game("ENV=A=1 B=2")
        self.shared("C=3 D=4")
        self.start()

        self.game("ENV=A=1   B=2 ")
        self.shared("C=3    D=4")

        self.assertEqual(games.session_changes(APPID), [])

    def test_the_order_of_the_environment_is_a_change(self):
        self.game("ENV=A=1 A=2")
        self.start()

        self.game("ENV=A=2 A=1")

        self.assertEqual(games.session_changes(APPID), ["environment"])


class GlobalEnvironmentTests(SettingsCase):
    def test_the_configured_one_is_named_when_it_changes(self):
        self.shared("MANGOHUD=1")
        self.start()

        self.shared("MANGOHUD=0")

        self.assertEqual(games.session_changes(APPID), ["global environment"])

    def test_one_in_the_callers_environment_wins_over_the_configured_one(self):
        self.shared("MANGOHUD=1")
        self.start()

        os.environ["WINSTEAM_GLOBAL_ENV"] = "MANGOHUD=0"
        self.assertEqual(games.session_changes(APPID), ["global environment"])
        os.environ["WINSTEAM_GLOBAL_ENV"] = "MANGOHUD=1"
        self.assertEqual(games.session_changes(APPID), [])

    def test_an_empty_one_in_the_callers_environment_leaves_the_configured_one(self):
        self.shared("MANGOHUD=1")
        self.start()

        os.environ["WINSTEAM_GLOBAL_ENV"] = ""

        self.assertEqual(games.session_changes(APPID), [])


class RendererProfileTests(SettingsCase):
    def test_the_declared_renderers_saved_settings_are_named_when_they_change(self):
        self.profile("dxvk", "dxvk.maxFrameRate = 60\n")
        self.start()

        self.profile("dxvk", "dxvk.maxFrameRate = 120\n")

        self.assertEqual(games.session_changes(APPID), ["renderer settings"])

    def test_saving_them_for_the_first_time_is_a_change(self):
        self.start()

        self.profile("dxvk", "dxvk.maxFrameRate = 60\n")

        self.assertEqual(games.session_changes(APPID), ["renderer settings"])

    def test_a_comment_or_the_order_of_the_lines_is_no_change(self):
        self.profile("dxvk", "dxvk.maxFrameRate = 60\ndxgi.syncInterval = 1\n")
        self.start()

        self.profile("dxvk", "# rewritten\ndxgi.syncInterval = 1\n"
                             "dxvk.maxFrameRate = 60\n")

        self.assertEqual(games.session_changes(APPID), [])

    def test_another_renderers_saved_settings_are_no_change(self):
        self.start()

        self.profile("d3d9", "d3d9.maxFrameRate = 60\n")

        self.assertEqual(games.session_changes(APPID), [])

    def test_with_the_renderer_left_to_detection_any_saved_settings_count(self):
        self.game("ENV=DXVK_HUD=fps")
        self.start()

        self.profile("d3d9", "d3d9.maxFrameRate = 60\n")

        self.assertEqual(games.session_changes(APPID), ["renderer settings"])

    def test_the_same_settings_under_another_renderer_are_a_change(self):
        self.game("ENV=DXVK_HUD=fps")
        self.profile("dxvk", "dxvk.maxFrameRate = 60\n")
        self.start()

        (self.base / "renderers" / APPID / "dxvk.conf").rename(
            self.base / "renderers" / APPID / "d3d9.conf")

        self.assertEqual(games.session_changes(APPID), ["renderer settings"])


class RecordTests(SettingsCase):
    def test_no_record_is_not_the_same_as_no_change(self):
        self.assertIsNone(games.session_changes(APPID))

    def test_a_record_that_cannot_be_read_as_one_is_no_record(self):
        for text in ("", "\n", "220", "ENV GPU:1"):
            with self.subTest(text=text):
                self.record.write_text(text)

                self.assertIsNone(games.session_changes(APPID))

    def test_an_input_the_record_does_not_have_is_named(self):
        words = games.session_fingerprint(APPID).split()
        self.record.write_text(" ".join(
            word for word in words if not word.startswith("GLOBAL:")) + "\n")

        self.assertEqual(games.session_changes(APPID), ["global environment"])


class CommandTests(SettingsCase):
    def test_fingerprint_prints_the_line(self):
        code, said = self.command("fingerprint", APPID)

        self.assertEqual((code, said),
                         (0, games.session_fingerprint(APPID) + "\n"))

    def test_changed_says_nothing_of_the_settings_the_session_started_with(self):
        self.start()

        self.assertEqual(self.command("changed", APPID), (0, ""))

    def test_changed_names_what_changed_and_exits_with_the_refusals_code(self):
        self.start()
        self.game("ENV=DXVK_HUD=full", "RENDERER=dxvk", "GAMEMODE=1")

        self.assertEqual(self.command("changed", APPID),
                         (3, "environment, GameMode\n"))

    def test_changed_says_so_when_there_is_no_record(self):
        self.assertEqual(self.command("changed", APPID), (3, NO_RECORD + "\n"))

    def test_the_usage_names_both_commands(self):
        code, said = self.command("fingerprint")

        self.assertEqual(code, 2)
        self.assertIn("fingerprint APPID | changed APPID", said)

    def test_the_script_runs_them(self):
        """The entry point as winsteam-game.sh runs it, in a process of its own."""
        self.start()
        self.game("ENV=DXVK_HUD=fps", "RENDERER=dxvk", "HDR=DP-1")

        result = subprocess.run(
            [sys.executable, str(ROOT / "winsteam_games.py"), "changed", APPID],
            capture_output=True, text=True, timeout=60, env=dict(os.environ))

        self.assertEqual((result.returncode, result.stdout),
                         (3, "HDR output\n"), result.stderr)


# A client started after another one waits for its own dispatch, not for the one before it.
FRESH_RECORD = """log = None
if verb == "waitforexitandrun":
    os.replace(base + "/record", base + "/record-before")
    open(base + "/record", "a").close()
"""


class RunningSessionCase(BesideAClientCase):
    """A launch beside a client that stays up; NO_LAUNCH=1 ends it once the session is decided."""

    PROTON_LOGGING = FRESH_RECORD

    def setUp(self):
        super().setUp()
        self.state = self.base / "state"
        self.fingerprint = self.state / "session-fingerprint"

    def again(self, **extra):
        return self.run_tree(["sh", str(GAME_SH), APPID], NO_LAUNCH="1", **extra)

    def helper(self, *argv):
        """What winsteam_games.py prints in the launch's environment."""
        code, output = self.run_tree(
            [sys.executable, str(ROOT / "winsteam_games.py"), *argv])
        self.assertEqual(code, 0, output)
        return output

    def game_log(self):
        return (self.state / "logs" / "winsteam-game.log").read_text()


class RecordedAtTheStartTests(RunningSessionCase):
    def test_a_start_records_the_settings_and_hands_them_to_the_wrapper(self):
        self.launch()

        recorded = self.fingerprint.read_text()
        self.assertEqual(recorded, self.helper("fingerprint", APPID))
        client = self.seen_by("waitforexitandrun")
        self.assertEqual(client["WINSTEAM_SESSION_FINGERPRINT"] + "\n", recorded)
        self.assertNotIn("WINSTEAM_SESSION_FINGERPRINT",
                         self.seen_by("runinprefix"))

    def test_a_variable_of_the_game_cannot_stand_in_for_them(self):
        self.game("ENV=FINGERPRINT=mine WINSTEAM_SESSION_FINGERPRINT=mine "
                  "changed=mine")

        self.launch()

        recorded = self.fingerprint.read_text()
        self.assertEqual(recorded, self.helper("fingerprint", APPID))
        self.assertEqual(
            self.seen_by("waitforexitandrun")["WINSTEAM_SESSION_FINGERPRINT"]
            + "\n", recorded)

    def test_a_later_start_records_the_settings_as_they_are_then(self):
        self.launch()
        first = self.fingerprint.read_text()
        self.game("ENV=FIXTURE_VALUE=2")

        self.launch()

        self.assertNotEqual(self.fingerprint.read_text(), first)
        self.assertEqual(self.fingerprint.read_text(),
                         self.helper("fingerprint", APPID))

    def test_the_launch_leaves_the_record_itself_before_the_wrapper_runs(self):
        # A build the patches do not fit: the wrapper refuses before it records anything.
        (self.base / "modules" / "10-fits.sh").write_text("exit 1\n")

        code, output = self.run_tree(["sh", str(GAME_SH), APPID])

        self.assertEqual(code, 1, output)
        self.assertEqual((self.state / "session-appid").read_text(), APPID)
        self.assertEqual(self.fingerprint.read_text(),
                         self.helper("fingerprint", APPID))

    def test_settings_that_cannot_be_recorded_leave_no_record(self):
        self.launch()
        real = sys.executable
        executable(self.bin / "python3",
                   '#!/bin/sh\n[ "$2" = fingerprint ] && { echo half; exit 1; }\n'
                   f'exec "{real}" "$@"\n')

        self.launch()

        self.assertFalse(self.fingerprint.exists())
        self.assertIn("the session's settings could not be recorded",
                      self.game_log())


class ReuseTests(RunningSessionCase):
    def test_the_same_game_with_the_same_settings_is_reused(self):
        self.launch()
        self.client()

        code, output = self.again()

        self.assertEqual(code, 0, output)
        self.assertIn("reusing the running session (same game)", output)
        self.assertNotIn("FORCE_RESTART", output)

    def test_a_reused_big_picture_session_is_not_told_to_restart(self):
        self.game("UIMODE=bigpicture")
        started = self.launch()
        self.client()

        code, output = self.again()

        self.assertEqual(code, 0, output)
        self.assertIn("uimode: bigpicture (client starts with -gamepadui)",
                      started)
        self.assertIn("uimode: bigpicture (the running client was started "
                      "with it)", output)
        self.assertNotIn("FORCE_RESTART", output)

    def test_a_changed_client_ui_is_refused_like_any_other_input(self):
        self.launch()
        self.client()
        self.game("UIMODE=bigpicture")

        code, output = self.again()

        self.assertEqual(code, 3, output)
        self.assertIn("Changed since: client UI\n", output)
        self.assertNotIn("uimode:", output)

    def test_one_changed_key_is_refused_with_the_restart_line(self):
        self.launch()
        self.client()
        self.game("ENV=FIXTURE_VALUE=2")

        code, output = self.again()

        self.assertEqual(code, 3, output)
        self.assertIn("Changed since: environment\n", output)
        self.assertIn(RESTART_LINE, output)
        self.assertNotIn("reusing the running session", output)
        self.assertIn("refused: the session was started before these "
                      "settings changed: environment", self.game_log())

    def test_every_changed_input_is_named(self):
        self.launch()
        self.client()
        self.game("GAMEMODE=0", "ARGS=-novid")

        code, output = self.again(WINSTEAM_GLOBAL_ENV="MANGOHUD=1")

        self.assertEqual(code, 3, output)
        self.assertIn(
            "Changed since: GameMode, arguments, global environment\n", output)

    def test_a_session_started_without_a_record_is_refused_too(self):
        self.state.mkdir(exist_ok=True)
        (self.state / "session-appid").write_text(APPID)
        self.client()

        code, output = self.again()

        self.assertEqual(code, 3, output)
        self.assertIn(f"Changed since: {NO_RECORD}\n", output)
        self.assertIn(RESTART_LINE, output)

    def test_another_games_session_is_refused_as_another_games(self):
        self.launch()
        (self.state / "session-appid").write_text("440")
        self.game("ENV=FIXTURE_VALUE=2")
        self.client()

        code, output = self.again()

        self.assertEqual(code, 3, output)
        self.assertIn("Steam is already running with the environment of '440'.",
                      output)
        self.assertNotIn("Changed since", output)

    def test_a_check_that_cannot_run_uses_the_session_and_says_so(self):
        self.launch()
        self.client()
        real = sys.executable
        executable(self.bin / "python3",
                   '#!/bin/sh\n[ "$2" = changed ] && { echo half; exit 1; }\n'
                   f'exec "{real}" "$@"\n')

        code, output = self.again()

        self.assertEqual(code, 0, output)
        self.assertIn("could not be compared with the running session's "
                      "(exit 1;", output)
        self.assertIn("reusing the running session (same game)", output)


class RestartTests(RunningSessionCase):
    def test_a_forced_restart_starts_a_client_with_the_settings_as_they_are(self):
        self.launch()
        self.client()
        old = self.fingerprint.read_text()
        self.game("ENV=FIXTURE_VALUE=2")

        code, output = self.run_tree(["sh", str(GAME_SH), APPID],
                                     FORCE_RESTART="1")

        self.assertEqual(code, 0, output)
        self.assertEqual(self.seen_by("waitforexitandrun")["FIXTURE_VALUE"], "2")
        self.assertNotEqual(self.fingerprint.read_text(), old)
        self.assertEqual(self.fingerprint.read_text(),
                         self.helper("fingerprint", APPID))


class LauncherQuestionTests(LauncherWidgetTest, SettingsCase):
    """Play in the launcher beside a running session, over the real record and a stand-in runner."""

    def setUp(self):
        LauncherWidgetTest.setUp(self)
        SettingsCase.setUp(self)
        (self.base / "state" / "session-appid").write_text(APPID + "\n")

    def play(self, answer=QMessageBox.StandardButton.No, name="Half-Life 2"):
        """Start the game with a client up; the question is answered No unless the test says otherwise."""
        window = launcher_stand_in(
            current=APPID, games={APPID: (name, "")},
            out=QPlainTextEdit(), proc=None, _game_finished=Mock())
        del FakeRunner.instances[:]
        with (
            patch.object(launcher, "Runner", FakeRunner),
            patch.object(launcher, "linux_steam_running", return_value=False),
            patch.object(launcher, "steam_client_running", return_value=True),
            patch.object(launcher, "GAME_SH", self.dir / "winsteam-game.sh"),
            patch.object(launcher.QMessageBox, "question",
                         return_value=answer) as question,
        ):
            launcher.Launcher._launch(window)
        return window, question

    def test_the_settings_the_session_started_with_start_the_game_unasked(self):
        self.start()

        window, question = self.play()

        question.assert_not_called()
        self.assertEqual(window.proc.started,
                         ("sh", [str(self.dir / "winsteam-game.sh"), APPID]))
        self.assertIsNone(window.proc.env_extra)

    def test_changed_settings_ask_for_a_restart_and_name_what_changed(self):
        self.start()
        self.game("ENV=DXVK_HUD=full", "RENDERER=dxvk", "GAMEMODE=1")

        _window, question = self.play()

        question.assert_called_once()
        text = question.call_args.args[2]
        self.assertIn("<b>Half-Life 2</b>'s settings changed since Steam "
                      "started. Restart Steam with them?", text)
        self.assertIn("Changed: environment, GameMode.", text)

    def test_the_unanswered_question_starts_nothing(self):
        self.start()
        self.game("ENV=DXVK_HUD=full", "RENDERER=dxvk")

        window, _question = self.play()

        self.assertIsNone(window.proc)
        self.assertEqual(FakeRunner.instances, [])

    def test_yes_passes_the_force_flag_to_the_launch(self):
        self.start()
        self.game("ENV=DXVK_HUD=full", "RENDERER=dxvk")

        window, _question = self.play(QMessageBox.StandardButton.Yes)

        self.assertEqual(window.proc.started,
                         ("sh", [str(self.dir / "winsteam-game.sh"), APPID]))
        self.assertEqual(window.proc.env_extra, {"FORCE_RESTART": "1"})

    def test_a_session_started_without_a_record_asks_too(self):
        window, question = self.play()

        question.assert_called_once()
        text = question.call_args.args[2]
        self.assertIn("without a record of the settings", text)
        self.assertIn("<b>Half-Life 2</b>", text)
        self.assertIn("Restart Steam with them?", text)
        self.assertNotIn("Changed:", text)
        self.assertIsNone(window.proc)

    def test_yes_to_that_restarts_as_well(self):
        window, _question = self.play(QMessageBox.StandardButton.Yes)

        self.assertEqual(window.proc.env_extra, {"FORCE_RESTART": "1"})

    def test_a_game_without_a_name_is_asked_about_by_its_appid(self):
        self.start()
        self.game("ENV=DXVK_HUD=full", "RENDERER=dxvk")

        _window, question = self.play(name="")

        self.assertIn(f"<b>{APPID}</b>'s settings changed",
                      question.call_args.args[2])


if __name__ == "__main__":
    unittest.main()
