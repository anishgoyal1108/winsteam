"""Making failures visible.

WHY THIS EXISTS
---------------
Every entry point that starts the Windows Steam client used to spawn it with
stdout and stderr sent to /dev/null. When it failed there was nothing to see:
the launcher said "Starting the Windows Steam client..." and then sat there. The
real message -- a missing Proton script, a file owned by root, a sandbox that
cannot write the prefix -- was printed and thrown away.

So nothing is discarded any more. Two pieces:

  Runner     starts a command, streams its output somewhere it can be read,
             and reports a failure rather than swallowing it. It also notices
             the case that has no exit code to check: a client that exits
             almost immediately, which means it never really started.

  LogViewer  the log files on disk, in the application, because the useful
             detail is usually written by the shell scripts rather than
             printed to the pipe.
"""
from collections.abc import Sequence
from pathlib import Path

from PyQt6.QtCore import QProcess, Qt, QTimer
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

# A client that exits sooner than this never really started: the launcher
# script blocks for as long as Steam runs, so a quick return is a failure even
# when the exit code is zero.
TOO_QUICK_SECONDS = 12


class Runner:
    """Start a command, keep its output, and report failure.

    Not a dialog: the caller decides where the text goes, because the launcher
    shows it in a panel it already has and the wizard shows it on the install
    page. What is fixed is that the output is kept and a failure is surfaced.
    """

    def __init__(self, parent, on_output=None, on_finished=None):
        self.parent = parent
        self.on_output = on_output
        self.on_finished = on_finished
        self.proc = None
        self.buffer = []
        # Whatever arrived after the last newline. A read returns whatever the
        # pipe had, not whole lines, so a line longer than the buffer used to
        # be delivered as two.
        self._partial = ""
        self._label = ""
        self._elapsed = None
        # The signal that ended the last command, or 0. See ended_by_stop.
        self.signal = 0

    def start(self, program: str, args: Sequence[str], label: str = "", env_extra: dict[str, str] | None = None) -> bool:
        if self.proc is not None:
            return False
        self._label = label or program
        self.buffer = []
        self._partial = ""
        self.signal = 0
        self.proc = QProcess(self.parent)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        if env_extra:
            from PyQt6.QtCore import QProcessEnvironment
            pe = QProcessEnvironment.systemEnvironment()
            for k, v in env_extra.items():
                pe.insert(k, v)
            self.proc.setProcessEnvironment(pe)
        self.proc.readyRead.connect(self._read)
        self.proc.finished.connect(self._finished)
        self.proc.errorOccurred.connect(self._error)
        self._started_at = _now()
        self.proc.start(program, args)
        return True

    def _read(self):
        try:
            text = bytes(self.proc.readAll()).decode("utf-8", "replace")
        except Exception:
            return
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
            # and says which. This used to print "[could not start: ...]"
            # too, under a client that had been running and was then stopped
            # (seen 2026-11-27 in the wizard's log and in the launcher's Run
            # Log).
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

    def stop(self, timeout_ms=3000):
        """Kill the child and free the slot without waiting for its signals."""
        proc, self.proc = self.proc, None
        if proc is None:
            return
        proc.kill()
        proc.waitForFinished(timeout_ms)

    def text(self):
        return "\n".join(self.buffer)


def _now():
    import time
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
            self.picker.addItem(f"{p.name}   ({size/1024:.0f} KB)", str(p))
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
