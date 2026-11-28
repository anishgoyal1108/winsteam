"""Reusable Qt Widgets used by WinSteam's settings surfaces.

These small components keep layout, wrapping, palette, and confirmation
behavior in one place.  Settings pages compose them and contain no painting or
screen-geometry policy of their own.
"""
from collections.abc import Sequence

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor, QGuiApplication, QPalette
from PyQt6.QtWidgets import (
    QAbstractScrollArea, QCheckBox, QDialog, QDialogButtonBox, QFrame,
    QGroupBox, QHBoxLayout, QLabel, QLayout, QLineEdit, QListWidget,
    QListWidgetItem,
    QMessageBox, QPushButton, QScrollArea, QSizePolicy, QStyle, QVBoxLayout,
    QWidget,
)

from winsteam.ui.icons import svg_icon
from winsteam.ui.theme import color


def clear_layout(layout: QLayout) -> None:
    """Take every item out of the layout and delete its widget."""
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget() if item is not None else None
        if widget is not None:
            # Unparented first: deleteLater only queues the deletion, so
            # until the event loop runs again the old rows are still
            # painted, over whatever has replaced them.
            widget.setParent(None)  # type: ignore[call-overload]
            widget.deleteLater()


class WrappingLabel(QLabel):
    """A normal label whose height follows its available width."""

    def __init__(self, text="", parent=None, *, secondary=False,
                 selectable=False):
        super().__init__(text, parent)
        self.setWordWrap(True)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        policy = QSizePolicy(QSizePolicy.Policy.Preferred,
                             QSizePolicy.Policy.Minimum)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        if secondary:
            self.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        if selectable:
            self.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse)


class CommandRow(QWidget):
    """One shell command with a button that copies it."""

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
        self.btn.setObjectName("copy")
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


class _ToggleLabel(WrappingLabel):
    def __init__(self, owner, text):
        super().__init__(text, owner)
        self._owner = owner

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._owner.isEnabled():
            self._owner.toggle()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class WrappingCheckBox(QWidget):
    """A keyboard-accessible checkbox with a genuinely wrapping label."""

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(7)
        row.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.checkbox = QCheckBox(self)
        self.checkbox.setAccessibleName(text)
        self.label = _ToggleLabel(self, text)
        self.label.setBuddy(self.checkbox)
        row.addWidget(self.checkbox, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(self.label, 1)
        self.setSizePolicy(QSizePolicy.Policy.Preferred,
                           QSizePolicy.Policy.Minimum)

    @property
    def stateChanged(self):
        return self.checkbox.stateChanged

    @property
    def toggled(self):
        return self.checkbox.toggled

    def isChecked(self):
        return self.checkbox.isChecked()

    def setChecked(self, checked):
        self.checkbox.setChecked(checked)

    def toggle(self):
        self.checkbox.toggle()

    def setText(self, text):
        self.checkbox.setAccessibleName(text)
        self.label.setText(text)

    def text(self):
        return self.label.text()

    def setEnabled(self, enabled):
        super().setEnabled(enabled)
        self.checkbox.setEnabled(enabled)
        self.label.setEnabled(enabled)


class SettingsSection(QGroupBox):
    """A consistently spaced, composable settings section."""

    def __init__(self, title, parent=None):
        super().__init__(title, parent)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(12, 14, 12, 12)
        self.body.setSpacing(9)

    def add_description(self, text, *, secondary=False):
        label = WrappingLabel(text, secondary=secondary)
        self.body.addWidget(label)
        return label


def configure_text_wrapping(root: QWidget) -> None:
    """Make wrapping a property of the settings surface, not each call site."""
    for label in root.findChildren(QLabel):
        if not label.text() or label.property("winsteam-nowrap"):
            continue
        label.setWordWrap(True)
        policy = label.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Policy.Preferred)
        policy.setVerticalPolicy(QSizePolicy.Policy.Minimum)
        policy.setHeightForWidth(True)
        label.setSizePolicy(policy)
        label.updateGeometry()


def setup_settings_window(dialog) -> None:
    """Install the shared scroll/content/action shell on a QDialog."""
    dialog._initial_size_applied = False
    outer = QVBoxLayout(dialog)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.setSpacing(0)

    dialog.scroll = QScrollArea(dialog)
    dialog.scroll.setWidgetResizable(True)
    dialog.scroll.setFrameShape(QFrame.Shape.NoFrame)
    dialog.scroll.setHorizontalScrollBarPolicy(
        Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    dialog.scroll.setVerticalScrollBarPolicy(
        Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    dialog.scroll.setSizeAdjustPolicy(
        QAbstractScrollArea.SizeAdjustPolicy.AdjustToContentsOnFirstShow)

    dialog.content = QWidget(dialog.scroll)
    dialog.content.setObjectName("pane")
    dialog.content_layout = QVBoxLayout(dialog.content)
    dialog.content_layout.setContentsMargins(18, 16, 18, 10)
    dialog.content_layout.setSpacing(12)
    dialog.scroll.setWidget(dialog.content)
    outer.addWidget(dialog.scroll, 1)

    dialog.button_bar = QWidget(dialog)
    bar_layout = QHBoxLayout(dialog.button_bar)
    bar_layout.setContentsMargins(18, 10, 18, 14)
    dialog.buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Save
        | QDialogButtonBox.StandardButton.Cancel,
        parent=dialog.button_bar,
    )
    bar_layout.addStretch(1)
    bar_layout.addWidget(dialog.buttons)
    outer.addWidget(dialog.button_bar)


def apply_screen_aware_size(dialog) -> None:
    """Choose a useful initial size without exceeding the available desktop."""
    if dialog._initial_size_applied:
        return
    dialog._initial_size_applied = True
    parent = dialog.parentWidget()
    screen = None
    if parent is not None and parent.windowHandle() is not None:
        screen = parent.windowHandle().screen()
    screen = screen or QGuiApplication.primaryScreen()
    if screen is None:
        dialog.resize(920, 760)
        return
    available = screen.availableGeometry().size()
    # The desktop has the last word. Clamping up to a minimum after taking a
    # fraction of the available space made the dialog wider than the screen on
    # anything narrower than about 830 pixels, which is the opposite of what
    # this is for.
    width = min(980, max(680, int(available.width() * 0.82)), available.width())
    height = min(820, max(540, int(available.height() * 0.86)),
                 available.height())
    dialog.resize(width, height)


class SettingsScrollDialog(QDialog):
    """Settings window shell with fixed actions and scrollable content."""

    def __init__(self, parent=None):
        super().__init__(parent)
        setup_settings_window(self)

    def finalize_settings_ui(self):
        configure_text_wrapping(self.content)

    def _apply_initial_size(self):
        apply_screen_aware_size(self)

    def showEvent(self, event):
        self.finalize_settings_ui()
        self._apply_initial_size()
        super().showEvent(event)


class WarningConfirmationDialog(QDialog):
    """Shared acknowledgement dialog for consequential settings."""

    def __init__(self, parent, title, heading, text,
                 accept_text="I understand, save anyway"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 16)
        layout.setSpacing(12)

        top = QHBoxLayout()
        icon = QLabel(self)
        pixmap = self.style().standardIcon(
            QStyle.StandardPixmap.SP_MessageBoxWarning).pixmap(40, 40)
        icon.setPixmap(pixmap)
        icon.setProperty("winsteam-nowrap", True)
        top.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)

        copy = QVBoxLayout()
        head = WrappingLabel(heading)
        font = head.font()
        font.setBold(True)
        font.setPointSizeF(font.pointSizeF() + 1.5)
        head.setFont(font)
        copy.addWidget(head)
        copy.addWidget(WrappingLabel(text, secondary=True))
        top.addLayout(copy, 1)
        layout.addLayout(top)

        buttons = QDialogButtonBox(self)
        save = QPushButton(accept_text, self)
        buttons.addButton(save, QDialogButtonBox.ButtonRole.AcceptRole)
        cancel = buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        # Set after both are added: adding an accept-role button re-marks it
        # as the default, so doing this earlier is silently undone and Return
        # acknowledges the warning.
        save.setDefault(False)
        save.setAutoDefault(False)
        cancel.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @classmethod
    def confirmed(cls, parent, title, heading, text, accept_text=None):
        dialog = cls(parent, title, heading, text,
                     accept_text or "I understand, save anyway")
        return dialog.exec() == QDialog.DialogCode.Accepted


def choose_gpu_alignment(parent, interface_gpu, game_gpu,
                         game_gpu_pinned_away=False,
                         can_move_interface=True) -> str:
    """Choose which conflicting GPU selection should become authoritative.

    Returns "use_interface_for_game", "use_game_for_interface" or "cancel".

    game_gpu_pinned_away: Steam's Flatpak overrides send rendering to another
    GPU than the game's. Giving the interface the game's GPU would then put
    a GPU into the settings that neither the interface nor the game is drawn
    on, and the launch would warn that the overrides win. That answer is not
    offered then, and the text says why.

    can_move_interface: False where the caller cannot give the interface
    the game's GPU (winsteam-game.sh, through `winsteam_gpu.py confirm`: the
    session it starts keeps the interface GPU of the settings). The answer
    is not offered then either, and the text says where that is changed:
    a button there could only do what Cancel does.
    """
    dialog = QMessageBox(parent)
    dialog.setWindowTitle("GPU settings do not match")
    dialog.setIcon(QMessageBox.Icon.Warning)
    dialog.setText("Steam and the game need to use the same GPU")
    if game_gpu_pinned_away:
        dialog.setInformativeText(
            f"The Steam interface is set to {interface_gpu}. This game is set "
            f"to {game_gpu}, but Steam's Flatpak overrides send everything "
            "Steam starts to another GPU, so the game would not run on "
            f"{game_gpu}. WinSteam can use the Steam interface's GPU for the "
            f"game. To use {game_gpu}, change the Flatpak overrides first."
        )
    elif not can_move_interface:
        dialog.setInformativeText(
            f"The Steam interface is set to {interface_gpu}. This game is set "
            f"to {game_gpu}. WinSteam can use the Steam interface's GPU for "
            f"the game. To use {game_gpu} for both, choose it as the Steam "
            "interface's GPU in WinSteam Settings, then start the game again."
        )
    else:
        dialog.setInformativeText(
            f"The Steam interface is set to {interface_gpu}. This game is set "
            f"to {game_gpu}. Choose which GPU WinSteam should use for both. "
            "If Windows Steam is already running, changing its GPU will "
            "restart it."
        )
    use_interface_button = dialog.addButton(
        "Use Steam GPU for Game", QMessageBox.ButtonRole.AcceptRole
    )
    use_game_button = None
    if can_move_interface and not game_gpu_pinned_away:
        use_game_button = dialog.addButton(
            "Use Game GPU for Steam", QMessageBox.ButtonRole.ActionRole
        )
    cancel_button = dialog.addButton(QMessageBox.StandardButton.Cancel)
    dialog.setDefaultButton(cancel_button)
    dialog.setEscapeButton(cancel_button)
    dialog.exec()

    clicked = dialog.clickedButton()
    if clicked is use_interface_button:
        return "use_interface_for_game"
    if use_game_button is not None and clicked is use_game_button:
        return "use_game_for_interface"
    return "cancel"


def confirm_launch_anyway(parent, title: str, text: str, informative: str,
                          details: str = "") -> bool:
    """A warning that asks whether to launch anyway, with Cancel as the
    default and the escape route. True only when the launch button is
    clicked."""
    dialog = QMessageBox(parent)
    dialog.setWindowTitle(title)
    dialog.setIcon(QMessageBox.Icon.Warning)
    dialog.setText(text)
    dialog.setInformativeText(informative)
    if details:
        dialog.setDetailedText(details)
    launch_button = dialog.addButton(
        "Launch Anyway", QMessageBox.ButtonRole.AcceptRole
    )
    cancel_button = dialog.addButton(QMessageBox.StandardButton.Cancel)
    dialog.setDefaultButton(cancel_button)
    dialog.setEscapeButton(cancel_button)
    dialog.exec()
    return dialog.clickedButton() is launch_button


def confirm_hdr_outputs(parent, problems) -> bool:
    """Ask before launching with HDR ticked for an output that cannot be
    switched. True to launch anyway."""
    return confirm_launch_anyway(
        parent, "HDR will not be switched on", "\n\n".join(problems),
        "Untick it under HDR output, or launch anyway.")


def choose_close_action(parent, starting=None) -> str:
    """Ask what to do when the launcher closes before Steam.

    Returns "close", "force" or "cancel".

    starting: None while Windows Steam runs. For a launch of this window
    still coming up, with no process of the prefix there yet, the name of
    the game it starts, or "" for the client on its own: "still running
    under Proton" would be untrue then, with no client anywhere. And
    Force Kill is not offered then: winsteam-stop.sh stops the wrapper and
    the prefix, and a launch that has not started the wrapper yet goes on
    and starts the client after it (tests/test_stop_scope.py).
    """
    dialog = QMessageBox(parent)
    dialog.setIcon(QMessageBox.Icon.Warning)
    if starting is None:
        dialog.setWindowTitle("Windows Steam is still running")
        dialog.setText(
            "Windows Steam is still running under Proton. Close WinSteam "
            "anyway?"
        )
    elif starting:
        dialog.setWindowTitle("A game is still starting")
        dialog.setText(
            f"WinSteam is still starting Windows Steam for {starting}. The "
            "launch goes on without this window. Close WinSteam anyway?"
        )
    else:
        dialog.setWindowTitle("Windows Steam is still starting")
        dialog.setText(
            "WinSteam is still starting Windows Steam. The start goes on "
            "without this window. Close WinSteam anyway?"
        )
    close_button = dialog.addButton(
        "Close WinSteam Anyway", QMessageBox.ButtonRole.AcceptRole
    )
    force_button = None
    if starting is None:
        force_button = dialog.addButton(
            "Force Kill Steam", QMessageBox.ButtonRole.DestructiveRole
        )
    cancel_button = dialog.addButton(QMessageBox.StandardButton.Cancel)
    dialog.setDefaultButton(cancel_button)
    dialog.setEscapeButton(cancel_button)
    dialog.exec()

    clicked = dialog.clickedButton()
    if clicked is close_button:
        return "close"
    if force_button is not None and clicked is force_button:
        return "force"
    return "cancel"
