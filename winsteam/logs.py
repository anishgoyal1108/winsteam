"""Keep the output of started commands, report their failures, and show the log files."""
import codecs
import io
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import cast

from PyQt6.QtCore import QProcess, QProcessEnvironment, Qt, QTimer
from PyQt6.QtGui import QFont, QGuiApplication
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton,
    QVBoxLayout,
)

from winsteam.env import env


# Captured at import: the comparison must not depend on the name QProcess still pointing here.
_FAILED_TO_START = QProcess.ProcessError.FailedToStart
_CRASHED = QProcess.ProcessError.Crashed
_CRASH_EXIT = QProcess.ExitStatus.CrashExit
# Signals that mean somebody asked this to stop: hangup, interrupt, kill, terminate.
_STOP_SIGNALS = (1, 2, 9, 15)

# How often a command that outlives the window is looked at, in milliseconds.
FOLLOW_INTERVAL_MS = 150

# States of systemctl --user is-system-running in which a user manager can take a new scope.
SCOPE_STATES = frozenset({"running", "degraded", "starting", "initializing"})

# The scope runs this: one byte on a pipe, then exec; Python, as dash cannot name fds past 9.
_BEGAN = b"1"
_BEGAN_SHIM = ("import os, sys; fd = int(sys.argv[1]); os.write(fd, b'1'); "
               "os.close(fd); os.execvp(sys.argv[2], sys.argv[2:])")
NO_SCOPE_NOTE = ("[systemd-run could not start it in a user scope of its own; "
                 "started without one]")


def user_scope_command(program: str, args: Sequence[str]) -> list[str]:
    """The systemd-run words that put a command in its own user scope, or [] to start it plainly."""
    if os.environ.get("WINSTEAM_SCOPE", "") in ("0", "off", "no"):
        return []
    if not shutil.which("systemd-run"):
        return []
    try:
        state = subprocess.run(
            ["systemctl", "--user", "is-system-running"],
            capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return []
    if state not in SCOPE_STATES:
        return []
    name = " ".join(Path(str(a)).name for a in args) or Path(program).name
    return ["systemd-run", "--user", "--scope", "--collect", "--quiet",
            f"--description=WinSteam: {name}"]


# A client that exits sooner than this never started: the launcher script blocks while Steam runs.
TOO_QUICK_SECONDS = 12


def _start_time(pid: int) -> str | None:
    """The process's start time in clock ticks; None when it is gone or a zombie."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    fields = stat.rsplit(")", 1)[-1].split()
    if len(fields) < 20 or fields[0] == "Z":
        return None
    return fields[19]


def launch_writing_to(owner_file: str | Path, log_path: str | Path) -> int | None:
    """The pid of an earlier window's launch that still writes to `log_path`, or None."""
    try:
        text = Path(owner_file).read_text().strip()
    except OSError:
        return None
    if not text.isdigit():
        return None
    proc = Path("/proc") / text
    try:
        if proc.stat().st_uid != os.getuid():
            return None
        words = (proc / "cmdline").read_bytes().split(b"\0")[:3]
        output = os.readlink(proc / "fd" / "1")
    except OSError:
        return None
    if not any(w.endswith(b"winsteam-game.sh") for w in words):
        return None
    if output != os.path.realpath(log_path):
        return None
    return int(text)


class _Adopted:
    """A command an earlier window started; only whether it still runs can be known."""

    adopted = True

    def __init__(self, pid: int):
        self.pid = pid
        self._start = _start_time(pid)

    def poll(self):
        alive = self._start is not None and _start_time(self.pid) == self._start
        return None if alive else 0

    def kill(self):
        pass  # not this window's to end

    def wait(self, timeout=None):
        return None


class Runner:
    """Start a command, keep its output, report failure; with log_path it outlives the window."""

    def __init__(self, parent, on_output=None, on_finished=None,
                 log_path: str | Path | None = None):
        self.parent = parent
        self.on_output = on_output
        self.on_finished = on_finished
        self.log_path = Path(log_path) if log_path is not None else None
        self._tail: io.BufferedReader | None = None
        self._decoder: codecs.IncrementalDecoder | None = None
        self._timer: QTimer | None = None
        self._started_at = 0.0
        self._start_error = None
        self.proc: QProcess | subprocess.Popen[bytes] | _Adopted | None = None
        self.buffer: list[str] = []
        # Whatever arrived after the last newline: a read returns what the pipe had, not lines.
        self._partial = ""
        self._label = ""
        # The signal that ended the last command, or 0. See ended_by_stop.
        self.signal = 0
        # The read end of the pipe the scope's shim writes to, and what to start.
        self._began = None
        self._verdict = None
        self._command = None

    def start(self, program: str, args: Sequence[str], label: str = "", env_extra: dict[str, str] | None = None) -> bool:
        if self.proc is not None:
            return False
        self._label = label or program
        self.buffer = []
        self._partial = ""
        self.signal = 0
        if self.log_path is not None:
            self._start_error = None
            self._started_at = _now()
            self._start_outliving(program, args, env_extra)
            return True
        proc = QProcess(self.parent)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        if env_extra:
            pe: QProcessEnvironment = QProcessEnvironment.systemEnvironment()
            for k, v in env_extra.items():
                pe.insert(k, v)
            proc.setProcessEnvironment(pe)
        proc.readyRead.connect(self._read)
        proc.finished.connect(self._finished)
        proc.errorOccurred.connect(self._error)
        self.proc = proc
        self._started_at = _now()
        proc.start(program, args)
        return True

    def _start_outliving(self, program, args, env_extra):
        """Start the command in a session of its own, writing to log_path."""
        environment = None
        if env_extra:
            environment = dict(os.environ)
            environment.update(env_extra)
        self._command = ([program, *(str(a) for a in args)], environment)
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            # A new file, not the old one emptied: an earlier launch may still hold the old file.
            self.log_path.unlink(missing_ok=True)
            with open(self.log_path, "xb") as sink:
                self._tail = open(self.log_path, "rb")
                self.proc = self._spawn(
                    user_scope_command(program, args), sink)
        except OSError as error:
            self._close_tail()
            # Reported in the output, and to the listener once start() has returned.
            self._start_error = error
            # Bound now: the name is gone when the except block ends.
            QTimer.singleShot(0, lambda e=error: self._could_not_start(e))
            return
        self._begin_following()

    def _begin_following(self):
        """Decode the log as it grows, and look at it every FOLLOW_INTERVAL_MS."""
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        timer = QTimer(self.parent)
        timer.timeout.connect(self._follow)
        timer.start(FOLLOW_INTERVAL_MS)
        self._timer = timer

    def _spawn(self, scope, sink):
        """Start the command into `sink`, through systemd-run when `scope` holds its words."""
        command, environment = self._command
        options = dict(stdin=subprocess.DEVNULL, stdout=sink,
                       stderr=subprocess.STDOUT, env=environment,
                       start_new_session=True)
        if not scope:
            self._close_began()
            self._verdict = "began"
            return subprocess.Popen(command, **options)
        read_end, write_end = os.pipe()
        try:
            proc = subprocess.Popen(
                [*scope, sys.executable, "-I", "-S", "-c", _BEGAN_SHIM,
                 str(write_end), *command],
                pass_fds=(write_end,), **options)
        except OSError:
            os.close(read_end)
            raise
        finally:
            os.close(write_end)
        os.set_blocking(read_end, False)
        self._began = read_end
        self._verdict = None
        return proc

    def _scope_verdict(self) -> str | None:
        """Whether the shim's byte came: "began", "failed" when it never can, None while unknown."""
        if self._began is None:
            return self._verdict
        try:
            got = os.read(self._began, 1)
        except BlockingIOError:
            return None
        except OSError:
            got = _BEGAN      # not known to have failed: never start it twice
        self._close_began()
        self._verdict = "began" if got == _BEGAN else "failed"
        return self._verdict

    def _close_began(self):
        fd, self._began = self._began, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass  # closed either way

    def _start_plainly(self):
        """Run the command without a scope, into the same file, when systemd-run did not run it."""
        try:
            with open(self.log_path, "ab") as sink:
                sink.write(NO_SCOPE_NOTE.encode() + b"\n")
                sink.flush()
                self.proc = self._spawn([], sink)
        except OSError as error:
            self._stop_following()
            self._emit(f"[could not start: {error.strerror or error}]")
            self._finished(-1)

    def adopt(self, pid: int) -> bool:
        """Follow a command an earlier window started into this log_path; nothing is started."""
        if self.proc is not None or self.log_path is None:
            return False
        try:
            tail = open(self.log_path, "rb")
        except OSError:
            return False
        tail.seek(0, os.SEEK_END)
        self._tail = tail
        self.buffer = []
        self._partial = ""
        self.signal = 0
        self._started_at = _now()
        self.proc = _Adopted(pid)
        self._begin_following()
        return True

    def _could_not_start(self, error):
        if self._start_error is not error:
            return      # released, or started again since
        self._start_error = None
        self._emit(f"[could not start: {error.strerror or error}]")
        self._finished(-1)

    def _follow(self):
        """One look at a command that outlives the window."""
        proc = self.proc
        if proc is None or self._tail is None:
            return
        # Asked before reading, so that what it wrote last is not missed.
        code = proc.poll()
        try:
            data = self._tail.read()
        except OSError:
            data = b""
        if data or code is not None:
            self._take(self._decoder.decode(data, code is not None))
        if code is None:
            self._scope_verdict()       # the byte, as soon as it is there
            return
        if code >= 0 and self._scope_verdict() == "failed":
            # systemd-run ended by itself, not by a signal, and never ran the command.
            self._start_plainly()
            return
        self._stop_following()
        if getattr(proc, "adopted", False):
            self.proc = None
            self._flush()
            if self.on_finished:
                self.on_finished(None, None, _now() - self._started_at,
                                 "\n".join(self.buffer))
            return
        if code < 0:
            self._finished(-code, _CRASH_EXIT)
        else:
            self._finished(code)

    def _stop_following(self):
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        self._close_tail()
        self._close_began()

    def _close_tail(self):
        if self._tail is not None:
            try:
                self._tail.close()
            except OSError:
                pass  # nothing more to read from it either way
            self._tail = None

    @property
    def outliving(self) -> bool:
        """True while a command that outlives the window is running."""
        return self.log_path is not None and self.proc is not None

    def release(self):
        """Stop following a command that outlives the window, and leave it running."""
        if self.log_path is None:
            return
        self._stop_following()
        self._start_error = None
        self.proc = None

    def _read(self):
        try:
            text = bytes(self.proc.readAll()).decode("utf-8", "replace")
        except Exception:
            return
        self._take(text)

    def _take(self, text):
        parts = (self._partial + text).split("\n")
        # The last piece has no newline yet, so it is only a line once the rest arrives.
        self._partial = parts.pop()
        for line in parts:
            self._emit(line.rstrip("\r"))

    def _emit(self, line):
        self.buffer.append(line)
        if self.on_output:
            self.on_output(line)

    def _flush(self):
        """Whatever was left without a newline of its own."""
        if self._partial:
            leftover, self._partial = self._partial, ""
            self._emit(leftover.rstrip("\r"))

    def _error(self, err):
        if err == _CRASHED:
            # Ended by a signal after it started; finished() follows and says which.
            return
        if err == _FAILED_TO_START:
            # A process that cannot be started reports no exit code.
            self._emit(f"[could not start: {err}]")
            # No finished() follows this one, so the slot is released here.
            self._finished(-1)
            return
        self._emit(f"[process error: {err}]")

    @property
    def ended_by_stop(self) -> bool:
        """True when the last command was ended by a signal that asks a process to stop."""
        return self.signal in _STOP_SIGNALS

    def _finished(self, code, _status=None):
        self.proc = None
        self._flush()
        # QProcess reports the signal number as the exit code of a process ended by one.
        self.signal = code if _status == _CRASH_EXIT else 0
        if self.signal:
            self._emit(f"[ended by signal {self.signal}]")
        ran_for = _now() - self._started_at
        quick = ran_for < TOO_QUICK_SECONDS
        ok = code == 0 and not quick
        if self.on_finished:
            self.on_finished(ok, code, ran_for, "\n".join(self.buffer))

    def stop(self, timeout_ms: int = 3000) -> None:
        """Kill the child and free the slot without waiting for its signals."""
        proc, self.proc = self.proc, None
        if proc is None:
            return
        # A log file means a command that outlives the window; without one it is a QProcess.
        if self.log_path is not None:
            outliving = cast("subprocess.Popen[bytes] | _Adopted", proc)
            self._stop_following()
            outliving.kill()
            try:
                outliving.wait(timeout_ms / 1000)
            except subprocess.TimeoutExpired:
                pass  # killed; whoever reaps it is not this window's wait
            return
        child = cast(QProcess, proc)
        child.kill()
        child.waitForFinished(timeout_ms)

    def text(self):
        return "\n".join(self.buffer)


def _now():
    return time.monotonic()


def log_tail(path: str | Path, lines: int = 25) -> str:
    """The last `lines` non-blank lines of a log file, read as UTF-8; "" for a count below 1."""
    if lines <= 0:
        return ""
    try:
        data = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    kept = [l for l in data.splitlines() if l.strip()][-lines:]
    return "\n".join(kept)


def failure_message(label: str, code: int, ran_for: float, output: str, log_path: str | Path | None = None) -> tuple[str, str]:
    """(what happened, the detail that explains it); the detail includes the end of the log."""
    if ran_for < TOO_QUICK_SECONDS and code == 0:
        why = (f"{label} exited after {ran_for:.1f} seconds without an error "
               "code. It normally keeps running for as long as Steam is open, "
               "so this means it stopped straight away.")
    else:
        why = f"{label} exited with code {code}."

    parts = []
    printed = [l for l in output.splitlines() if l.strip()][-14:]
    if printed:
        parts.append("What it printed:\n" + "\n".join(printed))
    if log_path:
        tail = log_tail(log_path)
        if tail:
            parts.append(f"End of {Path(log_path).name}:\n" + tail)
    return why, ("\n\n".join(parts) or "(no output and no log)")


class OutputDialog(QDialog):
    """Shows what a failed command printed, with its log alongside."""

    def __init__(self, parent, title, summary, detail, log_path=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(820, 520)
        v = QVBoxLayout(self)
        head = QLabel(summary)
        head.setWordWrap(True)
        f = head.font(); f.setBold(True)
        head.setFont(f)
        v.addWidget(head)

        box = QPlainTextEdit()
        box.setReadOnly(True)
        box.setPlainText(detail)
        mono = QFont("monospace"); mono.setStyleHint(QFont.StyleHint.Monospace)
        box.setFont(mono)
        v.addWidget(box, 1)

        if log_path:
            lab = QLabel(f"Full log: {log_path}")
            lab.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse)
            v.addWidget(lab)

        row = QHBoxLayout()
        copy = QPushButton("Copy details")
        copy.clicked.connect(
            lambda: QGuiApplication.clipboard().setText(summary + "\n\n" + detail))
        row.addWidget(copy)
        logs = QPushButton("Open logs")
        logs.clicked.connect(lambda: LogViewer(self).exec())
        row.addWidget(logs)
        row.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        close.setDefault(True)
        row.addWidget(close)
        v.addLayout(row)


def size_text(size: int) -> str:
    """A log's size for the Logs window's list, in bytes below 1 KB."""
    if size < 1024:
        return "1 byte" if size == 1 else f"{size} bytes"
    return f"{size / 1024:.0f} KB"


class LogViewer(QDialog):
    """The log files on disk, readable without leaving the application."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("WinSteam logs")
        self.resize(900, 600)
        v = QVBoxLayout(self)

        row = QHBoxLayout()
        row.addWidget(QLabel("Log:"))
        self.picker = QComboBox()
        self.picker.currentIndexChanged.connect(self.load)
        row.addWidget(self.picker, 1)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.reload_list)
        row.addWidget(refresh)
        v.addLayout(row)

        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        mono = QFont("monospace"); mono.setStyleHint(QFont.StyleHint.Monospace)
        self.view.setFont(mono)
        v.addWidget(self.view, 1)

        self.path_label = QLabel("")
        self.path_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addWidget(self.path_label)

        row2 = QHBoxLayout()
        copy = QPushButton("Copy visible text")
        copy.clicked.connect(
            lambda: QGuiApplication.clipboard().setText(self.view.toPlainText()))
        row2.addWidget(copy)
        row2.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        row2.addWidget(close)
        v.addLayout(row2)

        self.reload_list()

    def log_files(self) -> list[Path]:
        """The log files, newest first; each is stat'ed once, inside the guard."""
        out: list[tuple[float, Path]] = []
        try:
            entries = list(env.log_dir.iterdir())
        except OSError:
            return []
        for p in entries:
            try:
                if p.is_file():
                    out.append((p.stat().st_mtime, p))
            except OSError:
                continue
        out.sort(key=lambda item: item[0], reverse=True)
        return [p for _mtime, p in out]

    def reload_list(self) -> None:
        current = self.picker.currentData()
        self.picker.blockSignals(True)
        self.picker.clear()
        for p in self.log_files():
            try:
                size = p.stat().st_size
            except OSError:
                size = 0
            self.picker.addItem(f"{p.name}   ({size_text(size)})", str(p))
        self.picker.blockSignals(False)
        if current:
            i = self.picker.findData(current)
            if i >= 0:
                self.picker.setCurrentIndex(i)
        if self.picker.count():
            self.load()
        else:
            self.view.setPlainText("No logs have been written yet.")
            self.path_label.setText(str(env.log_dir))

    def load(self, _i: int | None = None) -> None:
        path = self.picker.currentData()
        if not path:
            return
        p = Path(path)
        try:
            data = p.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            data = f"Could not read {p}: {e.strerror}"
        # Long logs are read from the end: the failure is at the bottom.
        lines = data.splitlines()
        if len(lines) > 4000:
            lines = ["... earlier lines omitted ..."] + lines[-4000:]
        self.view.setPlainText("\n".join(lines))
        self.view.verticalScrollBar().setValue(
            self.view.verticalScrollBar().maximum())
        self.path_label.setText(str(p))
