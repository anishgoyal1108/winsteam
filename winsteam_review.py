"""Review a change to a critical setting before it is saved.

WHY THIS EXISTS
---------------
Three settings can break an installation if they are changed carelessly: where
the wine prefix lives, which Proton build runs it, and which folders are
mounted as Steam libraries. Each fails in a way that is hard to connect back to
the setting afterwards -- a prefix pointed at the wrong folder produces a wine
error at launch, a Proton downgrade can refuse to open a prefix a newer build
wrote, and a library the sandbox cannot read makes every game look uninstalled.

So a change to any of them is reviewed rather than applied silently:

  1  say plainly what is changing, and what the risk is
  2  vet the folder actually is what the user thinks it is
  3  under Flatpak, list the exact overrides needed, and refuse to accept the
     change until the sandbox has been re-checked and passes

The Flatpak part is the only difference between backends. A native install has
nothing to grant, so it gets the explanation and the folder vetting alone.
"""
from html import escape
from pathlib import Path

from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import (QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel,
                             QLineEdit, QPushButton, QScrollArea, QVBoxLayout,
                             QWidget)

import winsteam_perms as perms
from winsteam_theme import color, set_tone


# ---------------------------------------------------------------------------
# vetting a prefix folder
# ---------------------------------------------------------------------------
def vet_prefix(path):
    """(level, message) for a folder someone has named as a wine prefix.

    level is one of:
      ok       an existing prefix, or an empty folder that one can be built in
      caution  usable, but something about it is worth saying out loud
      danger   almost certainly a mistake, and would destroy or scatter data
      invalid  cannot be used at all

    The dangerous case is the one worth catching: pointing the prefix at a
    folder that already has unrelated contents, such as a home directory or a
    documents folder. Proton would scatter a wine prefix through it.
    """
    if not str(path).strip():
        return "invalid", "No location given."
    p = Path(str(path).strip()).expanduser()
    if p.exists() and not p.is_dir():
        return "invalid", f"{p} is a file, not a folder."

    marker = p / "pfx" / "drive_c"
    if marker.is_dir():
        client = p / "pfx" / "drive_c" / "Program Files (x86)" / "Steam"
        has_client = any((client / n).is_file()
                         for n in ("steam.exe", "Steam.exe"))
        if has_client:
            return "ok", ("An existing WinSteam prefix with the Windows Steam "
                          "client already installed. It will be reused as-is.")
        return "caution", ("An existing wine prefix, but with no Windows Steam "
                           "client in it. Setup will install the client into it.")

    if not p.exists():
        parent = p.parent
        if not parent.exists():
            return "caution", (f"Neither {p} nor its parent exists yet. Both "
                               "will be created.")
        return "ok", f"{p} does not exist yet and will be created."

    try:
        entries = [e for e in p.iterdir()]
    except OSError as e:
        return "invalid", f"{p} cannot be read ({e.strerror})."

    if not entries:
        return "ok", f"{p} is empty; the prefix will be created in it."

    # Something is here, and it is not a prefix.
    all_names = {e.name for e in entries}
    # Shown truncated, but decided on the whole listing: a real home has
    # dozens of dotfiles sorting ahead of the names worth spotting.
    names = sorted(all_names)[:6]
    looks_like_home = any(n in all_names for n in
                          (".bashrc", "Desktop", "Documents", ".config"))
    msg = (f"{p} already contains {len(entries)} item(s) and is not a wine "
           f"prefix: {', '.join(names)}"
           + ("..." if len(entries) > len(names) else ""))
    if looks_like_home:
        return "danger", (msg + ". This looks like a home or documents folder. "
                          "Proton would scatter a wine prefix through it.")
    return "danger", (msg + ". Choose an empty folder, or one that already "
                      "holds a wine prefix.")


def vet_library(path):
    """(level, message) for a folder named as a Steam library."""
    if not str(path).strip():
        return "invalid", "No location given."
    p = Path(path).expanduser()
    if not p.exists():
        return "invalid", f"{p} does not exist."
    if not p.is_dir():
        return "invalid", f"{p} is not a folder."
    try:
        names = {entry.name for entry in p.iterdir()}
    except OSError as e:
        # Told apart from an empty one, the way vet_prefix already tells them
        # apart: a folder nobody can read has not been shown to be missing
        # anything.
        return "invalid", f"{p} cannot be read ({e.strerror})."
    if "steamapps" not in names or not (p / "steamapps").is_dir():
        return "danger", (f"{p} has no steamapps folder, so Steam will not "
                          "recognise it as a library.")
    common = p / "steamapps" / "common"
    n = 0
    try:
        n = len([d for d in common.iterdir() if d.is_dir()])
    except OSError:
        pass
    return "ok", f"A Steam library with {n} game folder(s)."


def proton_change_note(old_tag, new_tag, releases):
    """(level, message) for switching Proton build.

    Going forward is routine; Proton upgrades a prefix in place. Going back is
    the risky direction, because a prefix written by a newer build is not
    something an older one is expected to open.
    """
    if not new_tag or new_tag == old_tag:
        return None
    if old_tag and releases and old_tag in releases and new_tag in releases:
        # The release list is newest first, so a larger index is older.
        if releases.index(new_tag) > releases.index(old_tag):
            return ("danger",
                    f"{new_tag} is OLDER than the build that made your prefix "
                    f"({old_tag}). Proton upgrades a prefix in place but does "
                    "not downgrade one, so games may fail to start and the "
                    "prefix may need rebuilding.")
    return ("caution",
            f"The prefix will be upgraded in place from {old_tag or 'none'} to "
            f"{new_tag} the next time Proton starts. Your games, saves and "
            "Steam installation are kept.")


# ---------------------------------------------------------------------------
# the dialog
# ---------------------------------------------------------------------------
class CommandRow(QWidget):
    def __init__(self, command, parent=None):
        super().__init__(parent)
        self.command = command
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        box = QLineEdit(command)
        box.setReadOnly(True)
        box.setCursorPosition(0)
        box.setStyleSheet("font-family:monospace;")
        h.addWidget(box, 1)
        self.btn = QPushButton("Copy")
        self.btn.setFixedWidth(78)
        self.btn.clicked.connect(self._copy)
        h.addWidget(self.btn)

    def _copy(self):
        QGuiApplication.clipboard().setText(self.command)
        self.btn.setText("Copied")
        # Owned by the button: a re-check deletes these rows, and a timer that
        # outlived one would call setText on a destroyed widget and abort.
        timer = QTimer(self.btn)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda: self.btn.setText("Copy"))
        timer.start(1400)


class ChangeReview(QDialog):
    """Confirm a change to prefix, Proton build or libraries.

    Returns accepted only when every note has been acknowledged and, under
    Flatpak, the sandbox has actually been verified against the new settings.
    """

    def __init__(self, parent, changes, notes, env_after, flatpak):
        super().__init__(parent)
        self.setWindowTitle("Review these changes")
        self.resize(760, 560)
        self.env_after = env_after
        self.flatpak = flatpak
        self._verified = not flatpak      # nothing to verify without a sandbox
        self._failed = []

        v = QVBoxLayout(self)

        head = QLabel("These changes affect how WinSteam runs")
        f = head.font(); f.setPointSize(14); f.setBold(True)
        head.setFont(f)
        v.addWidget(head)

        for what, before, after in changes:
            # Escaped, not interpolated. QLabel auto-detects rich text, so a
            # path with markup characters in it would be rendered rather than
            # shown - and a dialog whose whole job is to state what is about
            # to change must show the path that is actually being saved.
            row = QLabel(f"<b>{escape(str(what))}</b><br>"
                         f"<span style='color:{color('muted')}'>from</span> {escape(str(before or '(none)'))}<br>"
                         f"<span style='color:{color('muted')}'>to</span> <b>{escape(str(after or '(none)'))}</b>")
            row.setWordWrap(True)
            row.setStyleSheet("padding:6px 0;")
            v.addWidget(row)

        for level, text in notes:
            colour = color({"danger": "danger", "caution": "warning", "ok": "success"}.get(level, "muted"))
            lab = QLabel(text)
            lab.setWordWrap(True)
            style = f"color:{color('text_strong') if level == 'danger' else colour};padding:9px 12px;"
            if level == "danger":
                style += f"background:{color('danger_surface')};border-radius:5px;font-weight:bold;"
            lab.setStyleSheet(style)
            v.addWidget(lab)

        self.perm_area = QWidget()
        self.perm_layout = QVBoxLayout(self.perm_area)
        self.perm_layout.setContentsMargins(0, 0, 0, 0)
        sa = QScrollArea()
        sa.setWidget(self.perm_area)
        sa.setWidgetResizable(True)
        sa.setFrameShape(QFrame.Shape.NoFrame)
        v.addWidget(sa, 1)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        v.addWidget(self.status)

        self.ack = QCheckBox("I understand what these changes do")
        self.ack.stateChanged.connect(self._sync)
        v.addWidget(self.ack)

        row = QHBoxLayout()
        self.recheck = QPushButton("Re-check permissions")
        self.recheck.clicked.connect(self.run_check)
        self.recheck.setVisible(flatpak)
        row.addWidget(self.recheck)
        row.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)
        self.ok = QPushButton("Save changes")
        self.ok.setDefault(True)
        self.ok.clicked.connect(self.accept)
        row.addWidget(self.ok)
        v.addLayout(row)

        if flatpak:
            QTimer.singleShot(50, self.run_check)
        else:
            self.status.setText(
                "Steam is not a Flatpak here, so there are no permissions to "
                "grant.")
            set_tone(self.status, "muted")
        self._sync()

    def _clear_perms(self):
        for i in reversed(range(self.perm_layout.count())):
            item = self.perm_layout.takeAt(i)
            widget = item.widget()
            if widget is not None:
                # Unparented first: deleteLater only queues the deletion, so
                # until the event loop runs again the old labels are still
                # painted, over whatever has replaced them.
                widget.setParent(None)
                widget.deleteLater()

    def run_check(self):
        """Verify the sandbox against the NEW settings, not the saved ones."""
        self._clear_perms()
        self.status.setText("Checking what the Steam sandbox can reach...")
        set_tone(self.status, "muted")
        QGuiApplication.processEvents()
        try:
            reqs = perms.check(self.env_after)
            caps = perms.missing_capabilities(env=self.env_after)
        except Exception as e:
            self.status.setText(f"Could not check the sandbox: {e}")
            self._verified = False
            self._sync()
            return
        failed = [r for r in reqs if r.ok is False]
        unknown = [r for r in reqs if r.ok is None]
        self._failed = failed

        if not failed and not caps and unknown:
            # Nothing came back denied, but nothing came back confirmed
            # either. Calling that verified is how an unanswerable check ends
            # up looking like a check that passed.
            self._verified = False
            self.status.setText(
                f"{len(unknown)} check(s) could not be run, so these settings "
                "are not verified: "
                + (unknown[0].detail or "no answer from the sandbox"))
            set_tone(self.status, "warning")
            lab = QLabel("Press Re-check to try again.")
            set_tone(lab, "muted")
            self.perm_layout.addWidget(lab)
        elif not failed and not caps:
            self._verified = True
            self.status.setText(
                "Verified: the Steam sandbox can reach everything these "
                "settings need.")
            set_tone(self.status, "success")
            lab = QLabel("No permission changes are needed.")
            set_tone(lab, "muted")
            self.perm_layout.addWidget(lab)
        else:
            self._verified = False
            note = (
                f"{len(failed) + len(caps)} thing(s) the sandbox cannot "
                "reach. Run the commands below in a terminal, then press "
                "Re-check.")
            if unknown:
                # Surfaced alongside the failures. Held back until they were
                # cleared, a re-check would reveal a second class of problem
                # after the first was fixed.
                note += (
                    f"\n{len(unknown)} check(s) could not be run: "
                    + (unknown[0].detail or "no answer from the sandbox"))
            self.status.setText(note)
            set_tone(self.status, "warning")
            for r in failed:
                lab = QLabel(f"<b>{escape(str(r.label))}</b><br>"
                             f"<span style='color:{color('muted')}'>cannot {escape(str(r.mode))}</span> "
                             f"{escape(str(r.target))}")
                lab.setWordWrap(True)
                self.perm_layout.addWidget(lab)
            for cmd in perms.override_commands(failed,
                                                env=self.env_after):
                self.perm_layout.addWidget(CommandRow(cmd))
            for label, fix in caps:
                self.perm_layout.addWidget(
                    QLabel(f"<b>{escape(str(label))}</b> is unavailable"))
                self.perm_layout.addWidget(CommandRow(fix))
        self.perm_layout.addStretch(1)
        self._sync()

    def _sync(self):
        ready = self.ack.isChecked() and self._verified
        self.ok.setEnabled(ready)
        self.ok.setToolTip(
            "" if ready else
            ("Tick the box to confirm you understand the change."
             if self._verified else
             "The Steam sandbox cannot reach everything yet."))
