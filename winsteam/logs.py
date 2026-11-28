"""Making failures visible.

WHY THIS EXISTS
---------------
A client started with stdout and stderr sent to /dev/null fails with nothing
to see: the launcher says "Starting the Windows Steam client..." and sits
there, while the real message -- a missing Proton script, a file owned by
root, a sandbox that cannot write the prefix -- is printed and thrown away.

So every entry point that starts the Windows Steam client keeps its output.
Two pieces:

  Runner     starts a command, streams its output somewhere it can be read,
             and reports a failure rather than swallowing it. It also notices
             the case that has no exit code to check: a client that exits
             almost immediately, which means it never really started. Given
             a log file, the command is one that outlives the window (see
             "A COMMAND THAT OUTLIVES THE WINDOW" at the class).

  LogViewer  the log files on disk, in the application, because the useful
             detail is usually written by the shell scripts rather than
             printed to the pipe.
"""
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


# Captured at import: a start failure emits no finished() signal, and the
# comparison must not depend on the name QProcess still pointing here.
_FAILED_TO_START = QProcess.ProcessError.FailedToStart
_CRASHED = QProcess.ProcessError.Crashed
_CRASH_EXIT = QProcess.ExitStatus.CrashExit
# The signals that mean "somebody asked this to stop": hangup, interrupt,
# kill, terminate. Anything else that ends a process (a segfault, an abort)
# is the process failing by itself.
_STOP_SIGNALS = (1, 2, 9, 15)

# How often a command that outlives the window is looked at, in milliseconds:
# what it wrote since the last look, and whether it has ended.
FOLLOW_INTERVAL_MS = 150

# The states in which `systemctl --user is-system-running` says a user
# manager is there to take a new scope. "offline" (none, or none reachable)
# and "stopping" (the session is ending) are not among them.
SCOPE_STATES = frozenset({"running", "degraded", "starting", "initializing"})

# What systemd-run runs in the scope it made: one byte on a pipe, then the
# command in its place (the same process, so the pid, the output and the exit
# code stay the command's). systemd-run that ends without that byte never ran
# the command: the scope could not be made, by a user manager that refuses
# it or one that began to stop after it was asked. Its exit code cannot say
# so, since the command's own failure gives the same. Python and not sh: the
# pipe's descriptor in a window full of them is past 9, and dash cannot name
# a descriptor past 9.
_BEGAN = b"1"
_BEGAN_SHIM = ("import os, sys; fd = int(sys.argv[1]); os.write(fd, b'1'); "
               "os.close(fd); os.execvp(sys.argv[2], sys.argv[2:])")
NO_SCOPE_NOTE = ("[systemd-run could not start it in a user scope of its own; "
                 "started without one]")


def user_scope_command(program: str, args: Sequence[str]) -> list[str]:
    """The systemd-run words that start a command in a user scope of its own,
    or [] to start it plainly.

    A command that outlives the window must outlive the desktop's hold on
    the window too. Plasma starts each application from its menu as a
    transient user service with ExitType=cgroup, so what the launcher leaves
    behind keeps running; a desktop whose services end with their main
    process (ExitType=main) signals everything still in the service's
    cgroup when the window closes, and winsteam-game.sh got SIGTERM there
    (seen with a stand-in). A scope of its own is a cgroup
    of its own. systemd-run --scope runs the command in its own process, so
    the pid, the output and the exit code are the command's.

    Only when a user manager answers; plainly otherwise. WINSTEAM_SCOPE=0
    starts it plainly too: the test suite sets it, so that its commands make
    no scopes on the machine.
    """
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


# A client that exits sooner than this never really started: the launcher
# script blocks for as long as Steam runs, so a quick return is a failure even
# when the exit code is zero.
TOO_QUICK_SECONDS = 12


def _start_time(pid: int) -> str | None:
    """The process's start time in clock ticks, which tells it from a later
    process given the same pid; None when it is gone or a zombie."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    fields = stat.rsplit(")", 1)[-1].split()
    if len(fields) < 20 or fields[0] == "Z":
        return None
    return fields[19]


def launch_writing_to(owner_file: str | Path, log_path: str | Path) -> int | None:
    """The launch that owns the session, when an earlier launcher window
    started it and it still writes to `log_path`; None otherwise.

    The owner is the pid winsteam-game.sh writes into session-owner. It
    counts when it is a live winsteam-game.sh of this user (the test the
    script itself makes, launch_alive) whose standard output is that file:
    a launch from a desktop entry or a terminal owns the session too, and
    writes nothing there.
    """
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
    """A command an earlier window started. Only whether it still runs can
    be known: its exit code went to that window."""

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
    """Start a command, keep its output, and report failure.

    Not a dialog: the caller decides where the text goes, because the launcher
    shows it in a panel it already has and the wizard shows it on the install
    page. What is fixed is that the output is kept and a failure is surfaced.

    A COMMAND THAT OUTLIVES THE WINDOW
    ----------------------------------
    A session is not the window's to end. winsteam-game.sh waits for as long
    as the client runs, and its exit trap is what turns HDR off, puts the
    Flatpak GPU profile back and gives up the session; run-winsteam-safe.sh
    is what starts the client again when Steam asks to be restarted. As
    children on a pipe, closing the window with "Close WinSteam Anyway"
    would have Qt kill them on the way out with no trap run, and the session
    would go on with HDR switched on and nobody left to switch it off.

    With log_path the command is started in a session of its own, writing to
    that file, and this follows the file; in a user scope of its own as
    well, where there is a user manager (user_scope_command). Nothing ties the command to the
    window: there is no pipe that loses its reader, and nothing that kills
    it when the window goes. While the window lives it is told the same
    things as before, the exit code and a stopping signal included.

    When systemd-run ends without having started the command (_BEGAN_SHIM
    says how that is known), the command is started plainly into the same
    file, after systemd-run's own message and NO_SCOPE_NOTE.
    """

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
        # Whatever arrived after the last newline. A read returns whatever the
        # pipe had, not whole lines, so without it a line longer than the
        # buffer would be delivered as two.
        self._partial = ""
        self._label = ""
        self._elapsed = None
        # The signal that ended the last command, or 0. See ended_by_stop.
        self.signal = 0
        # The read end of the pipe the scope's shim writes to, until the
        # command has begun or systemd-run has ended; and what to start.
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
            # A new file, not the old one emptied: a launch that was left
            # running, or replaced by this one, still holds the old file and
            # would write its last lines into this launch's output.
            self.log_path.unlink(missing_ok=True)
            with open(self.log_path, "xb") as sink:
                self._tail = open(self.log_path, "rb")
                self.proc = self._spawn(
                    user_scope_command(program, args), sink)
        except OSError as error:
            self._close_tail()
            # Reported the way a pipe start that fails is: in the output,
            # and to the listener once start() has returned.
            self._start_error = error
            # Bound now: the name is gone when the except block ends.
            QTimer.singleShot(0, lambda e=error: self._could_not_start(e))
            return
        self._begin_following()

    def _begin_following(self):
        """Decode the log as it grows, and look at it every
        FOLLOW_INTERVAL_MS: for a command this runner started into the
        file, or one an earlier window started (adopt)."""
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        timer = QTimer(self.parent)
        timer.timeout.connect(self._follow)
        timer.start(FOLLOW_INTERVAL_MS)
        self._timer = timer

    def _spawn(self, scope, sink):
        """Start the command into `sink`: in the scope systemd-run makes
        when `scope` holds its words, plainly when it is empty."""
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
        """"began" once the shim's byte came, "failed" when it never can
        (every writer of the pipe gone without it), None while that cannot
        be told. Kept once known: the pipe can close a moment before the
        process is seen to end."""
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
        """systemd-run ended without running the command. Run it as it
        runs where there is no user manager, into the same file, after
        systemd-run's own message and a line that says so."""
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
        """Follow a command an earlier window started with this log_path:
        what it writes from now on, and its end (reported with no exit
        code, which went to that window). Nothing is started, and stop()
        leaves it running."""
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
            # systemd-run ended by itself (not by a signal: nobody stopped
            # it) and never ran the command.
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
        """Stop following a command that outlives the window, and leave it
        running. For the launch that replaces it; nothing more is reported
        about the one let go. A command on a pipe is not affected."""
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
        # The last piece is whatever came after the final newline, which is
        # only a line once the rest of it has arrived.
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
            # Ended by a signal, long after it started. finished() follows
            # and says which; printing "[could not start: ...]" as well would
            # claim that a client which ran and was then stopped never
            # started.
            return
        if err == _FAILED_TO_START:
            # A process that cannot even be started reports no exit code, so
            # without this the failure would be silent.
            self._emit(f"[could not start: {err}]")
            # No finished() follows this one, so without releasing the slot
            # here the runner stays busy and every later start is refused.
            self._finished(-1)
            return
        self._emit(f"[process error: {err}]")

    @property
    def ended_by_stop(self) -> bool:
        """True when the last command was ended by a signal that asks a
        process to stop, rather than ending or failing by itself.

        For the client's wrapper that is every deliberate stop there is:
        winsteam-stop.sh signals the wrapper first, whoever ran it (Force
        Kill, the close question, a game restarting the session, the
        wizard, a terminal).
        """
        return self.signal in _STOP_SIGNALS

    def _finished(self, code, _status=None):
        self.proc = None
        self._flush()
        # QProcess reports the signal number as the exit code of a process
        # that was ended by one.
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
        # A log file means a command that outlives the window (start, adopt);
        # without one it is the QProcess start made.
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
    """The last `lines` non-blank lines of a log file, where the failure is.

    Nothing at all for a count of zero or less: [-0:] is the whole file, and a
    negative count dropped that many lines off the front instead.

    Read as UTF-8 rather than in the locale's encoding. Under LANG=C every
    non-ASCII byte of a wine or Proton message would be replaced, and showing
    that message as it was written is the point of this.
    """
    if lines <= 0:
        return ""
    try:
        data = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    kept = [l for l in data.splitlines() if l.strip()][-lines:]
    return "\n".join(kept)


def failure_message(label: str, code: int, ran_for: float, output: str, log_path: str | Path | None = None) -> tuple[str, str]:
    """A message that says what happened, with the detail that explains it.

    The log matters more than the pipe. The wrapper prints progress to stdout
    and sends the interesting output -- the runtime and Proton errors -- to its
    log file, so a report built only from stdout shows "exited" and nothing
    about why.
    """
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
    """A log's size for the Logs window's list. Below 1 KB in bytes: a file
    of 380 bytes in KB reads "(0 KB)", as if it were empty."""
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
        """Newest first: the interesting one is almost always the last written.

        Each file is stat'ed once, inside the guard. Asking whether it exists
        and then stat'ing it left a race that a log rotated while the dialog
        opened would lose, raising out of the constructor.
        """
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
