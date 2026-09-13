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
from pathlib import Path

from PyQt6.QtCore import QProcess, Qt, QTimer
from PyQt6.QtGui import QFont, QGuiApplication
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton,
    QVBoxLayout,
)

from winsteam_env import env


# Captured at import: a start failure emits no finished() signal, and the
# comparison must not depend on the name QProcess still pointing here.
_FAILED_TO_START = QProcess.ProcessError.FailedToStart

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
        self._label = ""
        self._elapsed = None

    def start(self, program, args, label="", env_extra=None):
        if self.proc is not None:
            return False
        self._label = label or program
        self.buffer = []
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
        for line in text.splitlines():
            self.buffer.append(line)
            if self.on_output:
                self.on_output(line)

    def _error(self, err):
        # A process that cannot even be started reports no exit code, so
        # without this the failure would be silent.
        self.buffer.append(f"[could not start: {err}]")
        if self.on_output:
            self.on_output(self.buffer[-1])
        if err == _FAILED_TO_START:
            # No finished() follows this one, so without releasing the slot
            # here the runner stays busy and every later start is refused.
            self._finished(-1)

    def _finished(self, code, _status=None):
        self.proc = None
        ran_for = _now() - self._started_at
        quick = ran_for < TOO_QUICK_SECONDS
        ok = code == 0 and not quick
        if self.on_finished:
            self.on_finished(ok, code, ran_for, "\n".join(self.buffer))

    def text(self):
        return "\n".join(self.buffer)


def _now():
    import time
    return time.monotonic()


def log_tail(path, lines=25):
    """The end of a log file, which is where the failure is."""
    try:
        data = Path(path).read_text(errors="replace")
    except OSError:
        return ""
    kept = [l for l in data.splitlines() if l.strip()][-lines:]
    return "\n".join(kept)


def failure_message(label, code, ran_for, output, log_path=None):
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

    def log_files(self):
        """Newest first: the interesting one is almost always the last written."""
        out = []
        try:
            for p in env.log_dir.iterdir():
                if p.is_file():
                    out.append(p)
        except OSError:
            pass
        out.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0,
                 reverse=True)
        return out

    def reload_list(self):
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

    def load(self, _i=None):
        path = self.picker.currentData()
        if not path:
            return
        p = Path(path)
        try:
            data = p.read_text(errors="replace")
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
