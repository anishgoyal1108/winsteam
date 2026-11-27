import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QProcess
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QLabel,
    QPlainTextEdit,
    QPushButton,
)

import winsteam.logs
from winsteam.logs import (
    TOO_QUICK_SECONDS,
    LogViewer,
    OutputDialog,
    Runner,
    failure_message,
    log_tail,
)


IS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0
ROOT_SKIP = "permission bits do not restrict root"


class FakeSignal:
    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def emit(self, *args):
        for slot in list(self.slots):
            slot(*args)


class FakeProcess:
    """A QProcess that never starts anything."""

    ProcessChannelMode = QProcess.ProcessChannelMode
    instances = []

    def __init__(self, parent=None):
        self.parent = parent
        self.channel_mode = None
        self.environment = None
        self.started = None
        self.pending = b""
        self.read_error = None
        self.readyRead = FakeSignal()
        self.finished = FakeSignal()
        self.errorOccurred = FakeSignal()
        FakeProcess.instances.append(self)

    def setProcessChannelMode(self, mode):
        self.channel_mode = mode

    def setProcessEnvironment(self, environment):
        self.environment = environment

    def start(self, program, args):
        self.started = (program, list(args))

    def readAll(self):
        if self.read_error is not None:
            raise self.read_error
        data, self.pending = self.pending, b""
        return data

    def feed(self, data):
        self.pending = data
        self.readyRead.emit()


def fake_processes():
    FakeProcess.instances = []
    return patch.object(winsteam.logs, "QProcess", FakeProcess)


def fixed_clock(*times):
    return patch.object(winsteam.logs, "_now", Mock(side_effect=list(times)))


def write_lines(path, count, prefix="line"):
    Path(path).write_text("\n".join(f"{prefix} {i}" for i in range(count)))


class RunnerStartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_a_new_runner_holds_no_process_and_no_output(self):
        runner = Runner(None)

        self.assertIsNone(runner.proc)
        self.assertEqual(runner.text(), "")

    def test_starting_launches_the_command_that_was_asked_for(self):
        with fake_processes():
            runner = Runner(None)
            self.assertTrue(runner.start("sh", ["/tmp/script.sh", "--flag"]))

        self.assertEqual(FakeProcess.instances[0].started,
                         ("sh", ["/tmp/script.sh", "--flag"]))

    def test_stderr_is_kept_rather_than_split_off_and_lost(self):
        with fake_processes():
            Runner(None).start("sh", [])

        self.assertEqual(FakeProcess.instances[0].channel_mode,
                         QProcess.ProcessChannelMode.MergedChannels)

    def test_a_second_command_is_refused_while_one_is_running(self):
        with fake_processes():
            runner = Runner(None)
            runner.start("sh", ["first"])

            self.assertFalse(runner.start("sh", ["second"]))

        self.assertEqual(len(FakeProcess.instances), 1)

    def test_a_command_can_be_started_again_once_the_last_one_finished(self):
        with fake_processes(), fixed_clock(0.0, 100.0, 200.0, 300.0):
            runner = Runner(None)
            runner.start("sh", ["first"])
            runner._finished(0)

            self.assertTrue(runner.start("sh", ["second"]))

        self.assertEqual(FakeProcess.instances[1].started, ("sh", ["second"]))

    def test_output_from_the_previous_run_is_not_carried_over(self):
        with fake_processes(), fixed_clock(0.0, 100.0, 200.0):
            runner = Runner(None)
            runner.start("sh", ["first"])
            FakeProcess.instances[0].feed(b"stale output\n")
            runner._finished(0)
            runner.start("sh", ["second"])

            self.assertEqual(runner.text(), "")

    def test_no_process_environment_is_imposed_when_none_was_asked_for(self):
        with fake_processes():
            Runner(None).start("sh", [], env_extra=None)

        self.assertIsNone(FakeProcess.instances[0].environment)

    def test_extra_variables_are_added_to_the_inherited_environment(self):
        with fake_processes(), patch.dict(os.environ, {"WINSTEAM_MARKER": "kept"}):
            Runner(None).start("sh", [], env_extra={"PROTON_LOG": "1"})

        environment = FakeProcess.instances[0].environment
        self.assertEqual(environment.value("PROTON_LOG"), "1")
        self.assertEqual(environment.value("WINSTEAM_MARKER"), "kept")

    def test_the_label_falls_back_to_the_program_name(self):
        with fake_processes(), fixed_clock(0.0, 100.0):
            runner = Runner(None)
            runner.start("winsteam-game.sh", [])

            self.assertEqual(runner._label, "winsteam-game.sh")

    def test_an_explicit_label_is_kept_for_the_failure_report(self):
        with fake_processes(), fixed_clock(0.0, 100.0):
            runner = Runner(None)
            runner.start("sh", [], label="The Windows Steam client")

            self.assertEqual(runner._label, "The Windows Steam client")


class RunnerOutputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def start_runner(self, **kwargs):
        runner = Runner(None, **kwargs)
        runner.start("sh", [])
        return runner, FakeProcess.instances[-1]

    def test_output_is_kept_line_by_line(self):
        with fake_processes():
            runner, proc = self.start_runner()
            proc.feed(b"first line\nsecond line\n")

        self.assertEqual(runner.buffer, ["first line", "second line"])
        self.assertEqual(runner.text(), "first line\nsecond line")

    def test_every_line_is_handed_to_the_caller_as_it_arrives(self):
        seen = []
        with fake_processes():
            runner, proc = self.start_runner(on_output=seen.append)
            proc.feed(b"one\ntwo\n")
            proc.feed(b"three\n")

        self.assertEqual(seen, ["one", "two", "three"])
        self.assertEqual(runner.buffer, ["one", "two", "three"])

    def test_output_is_kept_even_with_nowhere_to_send_it(self):
        with fake_processes():
            runner, proc = self.start_runner(on_output=None)
            proc.feed(b"orphan line\n")

        self.assertEqual(runner.buffer, ["orphan line"])

    def test_windows_line_endings_do_not_leak_into_the_text(self):
        with fake_processes():
            runner, proc = self.start_runner()
            proc.feed(b"wine reports\r\nsomething\r\n")

        self.assertEqual(runner.buffer, ["wine reports", "something"])

    def test_blank_lines_in_the_output_are_kept(self):
        with fake_processes():
            runner, proc = self.start_runner()
            proc.feed(b"one\n\ntwo\n")

        self.assertEqual(runner.buffer, ["one", "", "two"])

    def test_non_ascii_output_is_decoded(self):
        with fake_processes():
            runner, proc = self.start_runner()
            proc.feed("no se pudo iniciar: café".encode("utf-8") + b"\n")

        self.assertEqual(runner.buffer, ["no se pudo iniciar: café"])

    def test_undecodable_bytes_do_not_lose_the_rest_of_the_line(self):
        with fake_processes():
            runner, proc = self.start_runner()
            proc.feed(b"error \xff\xfe here\n")

        self.assertEqual(len(runner.buffer), 1)
        self.assertTrue(runner.buffer[0].startswith("error "))
        self.assertTrue(runner.buffer[0].endswith(" here"))

    def test_a_very_long_line_is_kept_whole(self):
        long_line = "x" * 20000
        with fake_processes():
            runner, proc = self.start_runner()
            proc.feed(long_line.encode() + b"\n")

        self.assertEqual(runner.buffer, [long_line])

    def test_a_read_that_goes_wrong_is_not_allowed_to_escape(self):
        with fake_processes():
            runner, proc = self.start_runner()
            proc.read_error = RuntimeError("the process has gone")
            proc.readyRead.emit()

        self.assertEqual(runner.buffer, [])

    def test_a_command_that_never_started_says_so_in_the_output(self):
        seen = []
        with fake_processes():
            runner, proc = self.start_runner(on_output=seen.append)
            proc.errorOccurred.emit(QProcess.ProcessError.FailedToStart)

        self.assertEqual(len(runner.buffer), 1)
        self.assertIn("could not start", runner.buffer[0])
        self.assertEqual(seen, runner.buffer)

    def test_a_start_failure_is_recorded_even_with_nowhere_to_send_it(self):
        with fake_processes():
            runner, proc = self.start_runner(on_output=None)
            proc.errorOccurred.emit(QProcess.ProcessError.FailedToStart)

        self.assertIn("could not start", runner.buffer[0])

    def test_a_command_ended_by_a_signal_is_not_one_that_could_not_start(self):
        # Qt reports a killed process as "Crashed" before it reports the
        # end. The client's wrapper is killed by every deliberate stop, long
        # after it started.
        seen = []
        with fake_processes():
            runner, proc = self.start_runner(on_output=seen.append)
            proc.errorOccurred.emit(QProcess.ProcessError.Crashed)

        self.assertEqual(runner.buffer, [])
        self.assertEqual(seen, [])
        self.assertIsNotNone(runner.proc)

    def test_any_other_process_error_is_noted_as_what_it_is(self):
        with fake_processes():
            runner, proc = self.start_runner()
            proc.errorOccurred.emit(QProcess.ProcessError.ReadError)

        self.assertEqual(len(runner.buffer), 1)
        self.assertIn("process error", runner.buffer[0])
        self.assertNotIn("could not start", runner.buffer[0])
        self.assertIsNotNone(runner.proc)


class RunnerCompletionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def run_to_completion(self, code, ran_for, output=b""):
        results = []
        with fake_processes(), fixed_clock(1000.0, 1000.0 + ran_for):
            runner = Runner(None, on_finished=lambda *a: results.append(a))
            runner.start("sh", [], label="The client")
            if output:
                FakeProcess.instances[-1].feed(output)
            runner._finished(code)
        return runner, results[0] if results else None

    def signalled(self, signal, ran_for=TOO_QUICK_SECONDS + 300):
        results = []
        with fake_processes(), fixed_clock(1000.0, 1000.0 + ran_for):
            runner = Runner(None, on_finished=lambda *a: results.append(a))
            runner.start("sh", [], label="The client")
            runner._finished(signal, QProcess.ExitStatus.CrashExit)
        return runner, results[0]

    def test_a_command_stopped_by_a_signal_says_so_and_is_no_success(self):
        runner, (ok, code, _ran_for, out) = self.signalled(15)

        self.assertFalse(ok)
        self.assertEqual(code, 15)
        self.assertEqual(runner.signal, 15)
        self.assertTrue(runner.ended_by_stop)
        self.assertIn("[ended by signal 15]", out)

    def test_every_signal_that_asks_a_process_to_stop_counts_as_a_stop(self):
        for signal in (1, 2, 9, 15):
            with self.subTest(signal=signal):
                runner, _result = self.signalled(signal)
                self.assertTrue(runner.ended_by_stop)

    def test_a_command_that_crashed_by_itself_was_not_stopped(self):
        for signal in (6, 11):
            with self.subTest(signal=signal):
                runner, (ok, _code, _ran_for, out) = self.signalled(signal)
                self.assertFalse(ok)
                self.assertEqual(runner.signal, signal)
                self.assertFalse(runner.ended_by_stop)
                self.assertIn(f"[ended by signal {signal}]", out)

    def test_an_exit_code_that_looks_like_a_signal_is_still_an_exit_code(self):
        # A script that ends with `exit 15` was not stopped by anybody.
        with fake_processes(), fixed_clock(1000.0, 1100.0):
            runner = Runner(None)
            runner.start("sh", [])
            runner._finished(15, QProcess.ExitStatus.NormalExit)

        self.assertEqual(runner.signal, 0)
        self.assertFalse(runner.ended_by_stop)
        self.assertEqual(runner.buffer, [])

    def test_a_new_command_does_not_inherit_the_last_ones_signal(self):
        runner, _result = self.signalled(15)

        with fake_processes(), fixed_clock(2000.0):
            runner.start("sh", [])

        self.assertEqual(runner.signal, 0)
        self.assertFalse(runner.ended_by_stop)

    def test_a_runner_that_never_ran_anything_was_not_stopped(self):
        self.assertFalse(Runner(None).ended_by_stop)

    def test_a_long_clean_run_is_a_success(self):
        _runner, (ok, code, ran_for, _out) = self.run_to_completion(
            0, TOO_QUICK_SECONDS + 30)

        self.assertTrue(ok)
        self.assertEqual(code, 0)
        self.assertAlmostEqual(ran_for, TOO_QUICK_SECONDS + 30)

    def test_a_clean_run_that_returned_immediately_never_really_started(self):
        _runner, (ok, code, ran_for, _out) = self.run_to_completion(0, 0.4)

        self.assertFalse(ok)
        self.assertEqual(code, 0)
        self.assertLess(ran_for, TOO_QUICK_SECONDS)

    def test_a_run_lasting_exactly_the_threshold_counts_as_a_real_run(self):
        _runner, (ok, _code, _ran, _out) = self.run_to_completion(
            0, TOO_QUICK_SECONDS)

        self.assertTrue(ok)

    def test_a_run_just_short_of_the_threshold_does_not(self):
        _runner, (ok, _code, _ran, _out) = self.run_to_completion(
            0, TOO_QUICK_SECONDS - 0.001)

        self.assertFalse(ok)

    def test_a_non_zero_exit_code_is_a_failure_however_long_it_ran(self):
        _runner, (ok, code, _ran, _out) = self.run_to_completion(
            1, TOO_QUICK_SECONDS + 600)

        self.assertFalse(ok)
        self.assertEqual(code, 1)

    def test_everything_the_command_printed_reaches_the_caller(self):
        _runner, (_ok, _code, _ran, output) = self.run_to_completion(
            1, 60, output=b"first\nsecond\n")

        self.assertEqual(output, "first\nsecond")

    def test_a_finished_command_is_no_longer_held(self):
        runner, _result = self.run_to_completion(0, 60)

        self.assertIsNone(runner.proc)

    def test_finishing_without_a_listener_is_harmless(self):
        with fake_processes(), fixed_clock(0.0, 100.0):
            runner = Runner(None, on_finished=None)
            runner.start("sh", [])
            runner._finished(0)

        self.assertIsNone(runner.proc)


class LogTailTests(unittest.TestCase):
    def test_a_missing_file_has_no_tail(self):
        self.assertEqual(log_tail("/nonexistent/winsteam/run.log"), "")

    def test_a_directory_has_no_tail(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(log_tail(d), "")

    def test_an_empty_file_has_no_tail(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "run.log"
            path.write_text("")

            self.assertEqual(log_tail(path), "")

    def test_a_file_of_nothing_but_blank_lines_has_no_tail(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "run.log"
            path.write_text("\n   \n\t\n\n")

            self.assertEqual(log_tail(path), "")

    @unittest.skipIf(IS_ROOT, ROOT_SKIP)
    def test_an_unreadable_file_has_no_tail(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "run.log"
            path.write_text("secret\n")
            path.chmod(0o000)
            try:
                self.assertEqual(log_tail(path), "")
            finally:
                path.chmod(0o600)

    def test_a_short_file_is_returned_whole(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "run.log"
            path.write_text("one\ntwo\nthree\n")

            self.assertEqual(log_tail(path), "one\ntwo\nthree")

    def test_only_the_end_of_a_long_file_is_returned(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "run.log"
            write_lines(path, 100)

            tail = log_tail(path, lines=25).splitlines()

        self.assertEqual(len(tail), 25)
        self.assertEqual(tail[0], "line 75")
        self.assertEqual(tail[-1], "line 99")

    def test_the_default_tail_is_the_last_twenty_five_lines(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "run.log"
            write_lines(path, 100)

            self.assertEqual(len(log_tail(path).splitlines()), 25)

    def test_a_tail_of_one_is_the_last_meaningful_line(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "run.log"
            path.write_text("one\ntwo\nthree\n\n")

            self.assertEqual(log_tail(path, lines=1), "three")

    def test_blank_lines_do_not_use_up_the_tail(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "run.log"
            path.write_text("one\n\n\ntwo\n\n\nthree\n")

            self.assertEqual(log_tail(path, lines=3), "one\ntwo\nthree")

    def test_a_trailing_newline_does_not_add_an_empty_line(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "run.log"
            path.write_text("only\n")

            self.assertEqual(log_tail(path), "only")

    def test_a_file_without_a_trailing_newline_still_yields_its_last_line(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "run.log"
            path.write_text("one\ntwo")

            self.assertEqual(log_tail(path), "one\ntwo")

    def test_the_path_may_be_given_as_text(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "run.log"
            path.write_text("one\n")

            self.assertEqual(log_tail(str(path)), "one")

    def test_a_line_of_binary_rubbish_does_not_stop_the_tail(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "run.log"
            path.write_bytes(b"\x00\x01\xff\xfe rubbish\nreal failure\n")

            self.assertEqual(log_tail(path).splitlines()[-1], "real failure")

    def test_the_text_of_the_log_is_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "run.log"
            path.write_text("wine: no se pudo iniciar «café»\n")

            self.assertEqual(log_tail(path), "wine: no se pudo iniciar «café»")

    def test_a_very_long_line_is_not_truncated(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "run.log"
            path.write_text("x" * 50000 + "\n")

            self.assertEqual(len(log_tail(path)), 50000)

    def test_reading_the_tail_does_not_change_the_log(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "run.log"
            path.write_text("one\ntwo\n")
            before = path.read_bytes()

            self.assertEqual(log_tail(path), log_tail(path))
            self.assertEqual(path.read_bytes(), before)


class FailureMessageTests(unittest.TestCase):
    def test_an_immediate_clean_exit_is_explained_rather_than_blamed_on_a_code(self):
        why, _detail = failure_message("The client", 0, 0.7, "")

        self.assertIn("The client", why)
        self.assertIn("0.7 seconds", why)
        self.assertIn("stopped straight away", why)
        self.assertNotIn("exited with code", why)

    def test_a_failing_exit_code_is_reported(self):
        why, _detail = failure_message("The client", 3, 90.0, "")

        self.assertEqual(why, "The client exited with code 3.")

    def test_a_clean_exit_after_a_real_session_is_not_called_premature(self):
        why, _detail = failure_message("The client", 0, TOO_QUICK_SECONDS, "")

        self.assertIn("exited with code 0", why)
        self.assertNotIn("stopped straight away", why)

    def test_an_immediate_exit_with_a_code_is_reported_as_the_code(self):
        why, _detail = failure_message("The client", 137, 0.2, "")

        self.assertEqual(why, "The client exited with code 137.")

    def test_every_kind_of_failure_gets_an_explanation(self):
        for code, ran_for in ((0, 0.0), (0, 1.5), (1, 0.5), (1, 600.0),
                              (-9, 30.0), (255, TOO_QUICK_SECONDS)):
            with self.subTest(code=code, ran_for=ran_for):
                why, detail = failure_message("The client", code, ran_for, "")

                self.assertTrue(why.startswith("The client"))
                self.assertTrue(why.endswith("."))
                self.assertTrue(detail)

    def test_nothing_to_show_is_said_plainly(self):
        _why, detail = failure_message("The client", 1, 90.0, "")

        self.assertEqual(detail, "(no output and no log)")

    def test_output_of_only_blank_lines_counts_as_no_output(self):
        _why, detail = failure_message("The client", 1, 90.0, "\n   \n\n")

        self.assertEqual(detail, "(no output and no log)")

    def test_what_the_command_printed_is_included(self):
        _why, detail = failure_message("The client", 1, 90.0,
                                       "first\nsecond\nthird\n")

        self.assertIn("What it printed:", detail)
        self.assertIn("first", detail)
        self.assertIn("third", detail)

    def test_only_the_end_of_a_flood_of_output_is_included(self):
        output = "\n".join(f"line {i}" for i in range(100))

        _why, detail = failure_message("The client", 1, 90.0, output)

        printed = detail.split("What it printed:\n", 1)[1].splitlines()
        self.assertEqual(len(printed), 14)
        self.assertEqual(printed[-1], "line 99")
        self.assertNotIn("line 85\n", detail)

    def test_blank_output_lines_are_dropped_from_the_report(self):
        _why, detail = failure_message("The client", 1, 90.0,
                                       "first\n\n   \nsecond\n")

        printed = detail.split("What it printed:\n", 1)[1].splitlines()
        self.assertEqual(printed, ["first", "second"])

    def test_the_log_is_included_because_it_holds_the_real_reason(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "winsteam-safe.log"
            path.write_text("proton: could not find the wine prefix\n")

            _why, detail = failure_message("The client", 1, 90.0, "",
                                           log_path=path)

        self.assertIn("End of winsteam-safe.log:", detail)
        self.assertIn("could not find the wine prefix", detail)

    def test_the_pipe_is_shown_before_the_log(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "winsteam-safe.log"
            path.write_text("from the log\n")

            _why, detail = failure_message("The client", 1, 90.0,
                                           "from the pipe\n", log_path=path)

        self.assertLess(detail.index("from the pipe"), detail.index("from the log"))

    def test_a_log_that_is_not_there_is_left_out_quietly(self):
        _why, detail = failure_message("The client", 1, 90.0, "printed\n",
                                       log_path="/nonexistent/winsteam.log")

        self.assertIn("printed", detail)
        self.assertNotIn("End of", detail)

    def test_an_empty_log_is_left_out(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "winsteam-safe.log"
            path.write_text("\n\n")

            _why, detail = failure_message("The client", 1, 90.0, "",
                                           log_path=path)

        self.assertEqual(detail, "(no output and no log)")

    def test_the_log_path_may_be_given_as_text(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "winsteam-safe.log"
            path.write_text("from the log\n")

            _why, detail = failure_message("The client", 1, 90.0, "",
                                           log_path=str(path))

        self.assertIn("End of winsteam-safe.log:", detail)

    def test_only_the_end_of_a_long_log_is_included(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "winsteam-safe.log"
            write_lines(path, 500)

            _why, detail = failure_message("The client", 1, 90.0, "",
                                           log_path=path)

        tail = detail.split("End of winsteam-safe.log:\n", 1)[1].splitlines()
        self.assertEqual(len(tail), 25)
        self.assertEqual(tail[-1], "line 499")

    def test_a_runner_failure_always_produces_a_report(self):
        # Whatever the runner calls a failure, this has to have something to
        # say about it: the two share one definition of "too quick".
        for code, ran_for in ((0, 0.0), (0, 5.0), (2, 1.0), (2, 3600.0)):
            ok = code == 0 and not ran_for < TOO_QUICK_SECONDS
            if ok:
                continue
            with self.subTest(code=code, ran_for=ran_for):
                why, detail = failure_message("The client", code, ran_for, "")

                self.assertIsInstance(why, str)
                self.assertIsInstance(detail, str)
                self.assertTrue(why.strip())


class OutputDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def buttons(self, dialog):
        return {b.text(): b for b in dialog.findChildren(QPushButton)}

    def test_the_summary_and_the_detail_are_both_shown(self):
        dialog = OutputDialog(None, "Title", "It stopped straight away",
                              "proton: no such file")

        labels = [w.text() for w in dialog.findChildren(QLabel)]
        box = dialog.findChild(QPlainTextEdit)
        self.assertIn("It stopped straight away", labels)
        self.assertEqual(box.toPlainText(), "proton: no such file")
        self.assertEqual(dialog.windowTitle(), "Title")

    def test_the_detail_is_shown_for_reading_not_editing(self):
        dialog = OutputDialog(None, "Title", "summary", "detail")

        self.assertTrue(dialog.findChild(QPlainTextEdit).isReadOnly())

    def test_the_summary_wraps_instead_of_running_off_the_dialog(self):
        summary = "a very long explanation " * 20
        dialog = OutputDialog(None, "Title", summary, "detail")

        head = [w for w in dialog.findChildren(QLabel) if w.text() == summary]
        self.assertTrue(head[0].wordWrap())

    def test_the_log_location_is_shown_when_there_is_one(self):
        dialog = OutputDialog(None, "Title", "summary", "detail",
                              log_path="/var/log/winsteam-safe.log")

        labels = [w.text() for w in dialog.findChildren(QLabel)]
        self.assertIn("Full log: /var/log/winsteam-safe.log", labels)

    def test_no_log_location_is_invented_when_there_is_none(self):
        dialog = OutputDialog(None, "Title", "summary", "detail")

        labels = [w.text() for w in dialog.findChildren(QLabel)]
        self.assertFalse([t for t in labels if t.startswith("Full log:")])

    def test_the_dialog_offers_copying_the_logs_and_closing(self):
        dialog = OutputDialog(None, "Title", "summary", "detail")

        self.assertEqual(set(self.buttons(dialog)),
                         {"Copy details", "Open logs", "Close"})

    def test_closing_is_the_obvious_thing_to_press(self):
        dialog = OutputDialog(None, "Title", "summary", "detail")

        self.assertTrue(self.buttons(dialog)["Close"].isDefault())

    def test_closing_accepts_the_dialog(self):
        dialog = OutputDialog(None, "Title", "summary", "detail")

        self.buttons(dialog)["Close"].click()

        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted.value)

    def test_copying_takes_the_whole_report_and_not_just_the_headline(self):
        dialog = OutputDialog(None, "Title", "summary", "detail")

        with patch.object(winsteam.logs, "QGuiApplication") as gui:
            self.buttons(dialog)["Copy details"].click()

        gui.clipboard.return_value.setText.assert_called_once_with(
            "summary\n\ndetail")

    def test_an_empty_report_still_opens(self):
        dialog = OutputDialog(None, "Title", "", "")

        self.assertEqual(dialog.findChild(QPlainTextEdit).toPlainText(), "")


class LogViewerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def viewer(self, log_dir):
        return patch.object(winsteam.logs, "env",
                            SimpleNamespace(log_dir=Path(log_dir)))

    def make_log(self, directory, name, content="entry\n", mtime=None):
        path = Path(directory) / name
        path.write_text(content)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def test_an_empty_log_folder_says_so_instead_of_looking_broken(self):
        with tempfile.TemporaryDirectory() as d, self.viewer(d):
            view = LogViewer()

            self.assertEqual(view.picker.count(), 0)
            self.assertEqual(view.view.toPlainText(),
                             "No logs have been written yet.")
            self.assertEqual(view.path_label.text(), d)

    def test_a_log_folder_that_does_not_exist_yet_is_not_an_error(self):
        with tempfile.TemporaryDirectory() as d, self.viewer(Path(d) / "logs"):
            view = LogViewer()

            self.assertEqual(view.log_files(), [])
            self.assertEqual(view.view.toPlainText(),
                             "No logs have been written yet.")

    def test_the_newest_log_is_offered_first(self):
        with tempfile.TemporaryDirectory() as d, self.viewer(d):
            self.make_log(d, "old.log", mtime=1000)
            self.make_log(d, "newest.log", mtime=3000)
            self.make_log(d, "middle.log", mtime=2000)

            view = LogViewer()

            self.assertEqual([Path(view.picker.itemData(i)).name
                              for i in range(view.picker.count())],
                             ["newest.log", "middle.log", "old.log"])

    def test_folders_inside_the_log_folder_are_not_offered_as_logs(self):
        with tempfile.TemporaryDirectory() as d, self.viewer(d):
            self.make_log(d, "run.log")
            (Path(d) / "protonlogs").mkdir()

            view = LogViewer()

            self.assertEqual([p.name for p in view.log_files()], ["run.log"])

    def test_each_entry_names_the_log_and_its_size(self):
        with tempfile.TemporaryDirectory() as d, self.viewer(d):
            self.make_log(d, "run.log", content="x" * 2048)

            view = LogViewer()

            self.assertTrue(view.picker.itemText(0).startswith("run.log"))
            self.assertIn("2 KB", view.picker.itemText(0))

    def test_the_newest_log_is_shown_without_being_asked_for(self):
        with tempfile.TemporaryDirectory() as d, self.viewer(d):
            self.make_log(d, "old.log", content="old content\n", mtime=1000)
            self.make_log(d, "new.log", content="new content\n", mtime=2000)

            view = LogViewer()

            self.assertEqual(view.view.toPlainText(), "new content")
            self.assertEqual(view.path_label.text(), str(Path(d) / "new.log"))

    def test_choosing_another_log_shows_it(self):
        with tempfile.TemporaryDirectory() as d, self.viewer(d):
            self.make_log(d, "old.log", content="old content\n", mtime=1000)
            self.make_log(d, "new.log", content="new content\n", mtime=2000)

            view = LogViewer()
            view.picker.setCurrentIndex(1)

            self.assertEqual(view.view.toPlainText(), "old content")
            self.assertEqual(view.path_label.text(), str(Path(d) / "old.log"))

    def test_a_log_is_shown_for_reading_not_editing(self):
        with tempfile.TemporaryDirectory() as d, self.viewer(d):
            self.make_log(d, "run.log")

            self.assertTrue(LogViewer().view.isReadOnly())

    def test_the_end_of_a_huge_log_is_what_gets_shown(self):
        with tempfile.TemporaryDirectory() as d, self.viewer(d):
            path = Path(d) / "run.log"
            write_lines(path, 5000)

            shown = LogViewer().view.toPlainText().splitlines()

        self.assertEqual(len(shown), 4001)
        self.assertEqual(shown[0], "... earlier lines omitted ...")
        self.assertEqual(shown[1], "line 1000")
        self.assertEqual(shown[-1], "line 4999")

    def test_a_log_that_fits_is_shown_whole(self):
        with tempfile.TemporaryDirectory() as d, self.viewer(d):
            path = Path(d) / "run.log"
            write_lines(path, 4000)

            shown = LogViewer().view.toPlainText().splitlines()

        self.assertEqual(len(shown), 4000)
        self.assertEqual(shown[0], "line 0")

    def test_an_empty_log_is_shown_as_empty(self):
        with tempfile.TemporaryDirectory() as d, self.viewer(d):
            self.make_log(d, "run.log", content="")

            self.assertEqual(LogViewer().view.toPlainText(), "")

    def test_a_log_full_of_rubbish_bytes_still_opens(self):
        with tempfile.TemporaryDirectory() as d, self.viewer(d):
            (Path(d) / "run.log").write_bytes(b"\x00\xff\xfe start\nfailed\n")

            self.assertIn("failed", LogViewer().view.toPlainText())

    @unittest.skipIf(IS_ROOT, ROOT_SKIP)
    def test_a_log_that_cannot_be_read_says_why(self):
        with tempfile.TemporaryDirectory() as d, self.viewer(d):
            path = self.make_log(d, "run.log")
            path.chmod(0o000)
            try:
                shown = LogViewer().view.toPlainText()
            finally:
                path.chmod(0o600)

        self.assertIn("Could not read", shown)
        self.assertIn("run.log", shown)

    def test_refreshing_keeps_the_log_that_was_being_read(self):
        with tempfile.TemporaryDirectory() as d, self.viewer(d):
            self.make_log(d, "old.log", content="old content\n", mtime=1000)
            self.make_log(d, "new.log", content="new content\n", mtime=2000)
            view = LogViewer()
            view.picker.setCurrentIndex(1)

            self.make_log(d, "newest.log", content="newest content\n",
                          mtime=3000)
            view.reload_list()

            self.assertEqual(view.picker.currentData(), str(Path(d) / "old.log"))
            self.assertEqual(view.view.toPlainText(), "old content")

    def test_refreshing_picks_up_a_log_written_since_the_dialog_opened(self):
        with tempfile.TemporaryDirectory() as d, self.viewer(d):
            view = LogViewer()
            self.assertEqual(view.picker.count(), 0)

            self.make_log(d, "run.log", content="fresh\n")
            view.reload_list()

            self.assertEqual(view.picker.count(), 1)
            self.assertEqual(view.view.toPlainText(), "fresh")

    def test_refreshing_after_the_logs_are_gone_says_there_are_none(self):
        with tempfile.TemporaryDirectory() as d, self.viewer(d):
            path = self.make_log(d, "run.log")
            view = LogViewer()

            path.unlink()
            view.reload_list()

            self.assertEqual(view.picker.count(), 0)
            self.assertEqual(view.view.toPlainText(),
                             "No logs have been written yet.")

    def test_refreshing_twice_over_shows_the_same_thing(self):
        with tempfile.TemporaryDirectory() as d, self.viewer(d):
            self.make_log(d, "run.log", content="entry one\n")
            view = LogViewer()
            first = view.view.toPlainText()

            view.reload_list()
            view.reload_list()

            self.assertEqual(view.view.toPlainText(), first)
            self.assertEqual(view.picker.count(), 1)

    def test_asking_to_load_with_nothing_selected_leaves_the_view_alone(self):
        with tempfile.TemporaryDirectory() as d, self.viewer(d):
            self.make_log(d, "run.log", content="entry\n")
            view = LogViewer()
            view.picker.blockSignals(True)
            view.picker.clear()
            view.picker.blockSignals(False)

            view.load()

            self.assertEqual(view.view.toPlainText(), "entry")

    def test_the_dialog_offers_refreshing_copying_and_closing(self):
        with tempfile.TemporaryDirectory() as d, self.viewer(d):
            view = LogViewer()

            self.assertEqual({b.text() for b in view.findChildren(QPushButton)},
                             {"Refresh", "Copy visible text", "Close"})
            self.assertIsNotNone(view.findChild(QComboBox))

    def test_copying_takes_what_is_on_screen(self):
        with tempfile.TemporaryDirectory() as d, self.viewer(d):
            self.make_log(d, "run.log", content="entry one\nentry two\n")
            view = LogViewer()
            copy = [b for b in view.findChildren(QPushButton)
                    if b.text() == "Copy visible text"][0]

            with patch.object(winsteam.logs, "QGuiApplication") as gui:
                copy.click()

            gui.clipboard.return_value.setText.assert_called_once_with(
                "entry one\nentry two")

    def test_closing_accepts_the_dialog(self):
        with tempfile.TemporaryDirectory() as d, self.viewer(d):
            view = LogViewer()
            close = [b for b in view.findChildren(QPushButton)
                     if b.text() == "Close"][0]

            close.click()

            self.assertEqual(view.result(), QDialog.DialogCode.Accepted.value)


class SplitLineTests(unittest.TestCase):
    """A read returns whatever the pipe had, not whole lines."""

    def start_runner(self, on_output=None, on_finished=None):
        runner = Runner(None, on_output=on_output, on_finished=on_finished)
        runner.start("prog", [])
        return runner, FakeProcess.instances[-1]

    def test_a_line_split_across_two_reads_arrives_once_and_whole(self):
        seen = []
        with fake_processes():
            runner, proc = self.start_runner(on_output=seen.append)
            proc.feed(b"wine: could not start ")
            proc.feed(b"the game\n")

        self.assertEqual(seen, ["wine: could not start the game"])
        self.assertEqual(runner.buffer, ["wine: could not start the game"])

    def test_a_line_split_three_ways_is_still_one_line(self):
        with fake_processes():
            runner, proc = self.start_runner()
            for chunk in (b"a" * 4096, b"b" * 4096, b"c" * 10 + b"\n"):
                proc.feed(chunk)

        self.assertEqual(runner.buffer, ["a" * 4096 + "b" * 4096 + "c" * 10])

    def test_a_last_line_with_no_newline_is_not_lost(self):
        with fake_processes():
            runner, proc = self.start_runner()
            proc.feed(b"one\ntruncated tail")
            self.assertEqual(runner.buffer, ["one"])

            proc.finished.emit(1)

        self.assertEqual(runner.buffer, ["one", "truncated tail"])

    def test_a_second_run_does_not_inherit_the_first_ones_tail(self):
        with fake_processes():
            runner, proc = self.start_runner()
            proc.feed(b"unfinished")
            proc.finished.emit(0)

            runner.start("prog", [])
            second = FakeProcess.instances[-1]
            second.feed(b"fresh\n")

            self.assertEqual(runner.buffer, ["fresh"])

    def test_the_count_of_printed_lines_is_not_inflated_by_a_split(self):
        # failure_message keeps the last 14 lines; a line delivered as two
        # pushes a real one off the end.
        with fake_processes():
            runner, proc = self.start_runner()
            proc.feed(b"first line\n")
            proc.feed(b"a long line that ")
            proc.feed(b"came in two pieces\n")

        self.assertEqual(len(runner.text().splitlines()), 2)


class TailCountTests(unittest.TestCase):
    def test_asking_for_no_lines_gives_no_lines(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "run.log"
            path.write_text("one\ntwo\nthree\n")

            self.assertEqual(log_tail(path, lines=0), "")

    def test_a_negative_count_does_not_drop_lines_off_the_front(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "run.log"
            path.write_text("one\ntwo\nthree\n")

            for count in (-1, -3, -100):
                with self.subTest(lines=count):
                    self.assertEqual(log_tail(path, lines=count), "")


class LogEncodingTests(unittest.TestCase):
    """A wine or Proton message is the point; the locale must not eat it."""

    def encodings_used(self, call):
        seen = []
        real = Path.read_text

        def record(self, *args, **kwargs):
            seen.append(kwargs.get("encoding"))
            return real(self, *args, **kwargs)

        with patch.object(Path, "read_text", record):
            call()
        return seen

    def test_a_tail_is_read_as_utf8_whatever_the_locale_says(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "run.log"
            path.write_bytes(
                "wine: no se pudo iniciar «café»\n".encode("utf-8"))

            used = self.encodings_used(lambda: log_tail(path))

            self.assertEqual(used, ["utf-8"])
            self.assertEqual(log_tail(path), "wine: no se pudo iniciar «café»")

    def test_the_viewer_reads_a_log_as_utf8_too(self):
        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "run.log").write_bytes("café\n".encode("utf-8"))
            with patch.object(winsteam.logs, "env",
                              SimpleNamespace(log_dir=Path(d))):
                view = LogViewer()
                used = self.encodings_used(view.load)

            self.assertEqual(used, ["utf-8"])
            self.assertIn("café", view.view.toPlainText())


class RotatedLogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_a_log_rotated_while_the_dialog_opens_is_simply_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("a.log", "b.log"):
                (Path(d) / name).write_text("entry\n")
            with patch.object(winsteam.logs, "env",
                              SimpleNamespace(log_dir=Path(d))):
                view = LogViewer()
                real_stat = Path.stat
                gone = Path(d) / "a.log"

                def rotate(self, *args, **kwargs):
                    if self == gone:
                        gone.unlink(missing_ok=True)
                        raise FileNotFoundError(2, "No such file", str(gone))
                    return real_stat(self, *args, **kwargs)

                with patch.object(Path, "stat", rotate):
                    listed = view.log_files()

            self.assertEqual([p.name for p in listed], ["b.log"])


if __name__ == "__main__":
    unittest.main()
