"""Reusable Qt Widgets used by WinSteam's settings surfaces.

These small components keep layout, wrapping, palette, and confirmation
behavior in one place.  Settings pages compose them and contain no painting or
screen-geometry policy of their own.
"""
from collections.abc import Sequence

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QGuiApplication, QPalette
from PyQt6.QtWidgets import (
    QAbstractScrollArea, QCheckBox, QDialog, QDialogButtonBox, QFrame,
    QGroupBox, QHBoxLayout, QLabel, QMessageBox, QPushButton, QScrollArea,
    QSizePolicy, QStyle, QVBoxLayout, QWidget,
)

from winsteam_env_validation import CONFLICT, UNKNOWN, EnvIssue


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


def configure_text_wrapping(root):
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


def setup_settings_window(dialog):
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


def apply_screen_aware_size(dialog):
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
    width = min(980, max(680, int(available.width() * 0.82)))
    height = min(820, max(540, int(available.height() * 0.86)))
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
        save.setDefault(False)
        buttons.addButton(save, QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @classmethod
    def confirmed(cls, parent, title, heading, text, accept_text=None):
        dialog = cls(parent, title, heading, text,
                     accept_text or "I understand, save anyway")
        return dialog.exec() == QDialog.DialogCode.Accepted


def confirm_gpu_alignment(parent, interface_gpu, game_gpu):
    """Choose which conflicting GPU selection should become authoritative."""
    dialog = QMessageBox(parent)
    dialog.setWindowTitle("GPU settings do not match")
    dialog.setIcon(QMessageBox.Icon.Warning)
    dialog.setText("Steam and the game need to use the same GPU")
    dialog.setInformativeText(
        f"The Steam interface is set to {interface_gpu}. This game is set to "
        f"{game_gpu}. Choose which GPU WinSteam should use for both. If "
        "Windows Steam is already running, changing its GPU will restart it."
    )
    use_interface_button = dialog.addButton(
        "Use Steam GPU for Game", QMessageBox.ButtonRole.AcceptRole
    )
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
    if clicked is use_game_button:
        return "use_game_for_interface"
    return "cancel"


def confirm_environment_issues(
    parent: QWidget | None,
    issues: Sequence[EnvIssue],
) -> bool:
    """Let the user review every environment issue before launching."""
    dialog = QMessageBox(parent)
    dialog.setWindowTitle("Environment settings need attention")
    dialog.setIcon(QMessageBox.Icon.Warning)
    conflicts = sum(issue.severity == CONFLICT for issue in issues)
    unknown = sum(issue.severity == UNKNOWN for issue in issues)
    dialog.setText("Some environment settings may not work as intended")
    counts = []
    if conflicts:
        counts.append(f"{conflicts} conflicting or unsupported")
    if unknown:
        counts.append(f"{unknown} unknown")
    details = []
    for issue in issues:
        location = "global settings" if issue.entry.source == "global" else "this game"
        details.append(
            f"{issue.entry.key}={issue.entry.value} ({location})\n{issue.reason}"
        )
    dialog.setInformativeText(
        f"WinSteam found {' and '.join(counts)} environment findings. "
        "Select Show Details to review every variable and reason. You can "
        "still launch the game."
    )
    dialog.setDetailedText("\n\n".join(details))
    launch_button = dialog.addButton(
        "Launch Anyway", QMessageBox.ButtonRole.AcceptRole
    )
    cancel_button = dialog.addButton(QMessageBox.StandardButton.Cancel)
    dialog.setDefaultButton(cancel_button)
    dialog.setEscapeButton(cancel_button)
    dialog.exec()
    return dialog.clickedButton() is launch_button


def confirm_close_with_running_steam(parent):
    """Return the requested action when the launcher closes before Steam."""
    dialog = QMessageBox(parent)
    dialog.setWindowTitle("Windows Steam is still running")
    dialog.setIcon(QMessageBox.Icon.Warning)
    dialog.setText(
        "Windows Steam is still running under Proton. Close WinSteam anyway?"
    )
    close_button = dialog.addButton(
        "Close WinSteam Anyway", QMessageBox.ButtonRole.AcceptRole
    )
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
    if clicked is force_button:
        return "force"
    return "cancel"
