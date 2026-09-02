"""Renderer-aware per-game environment controls."""

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from winsteam_env_options import (
    OPTION_BY_PAIR,
    option_supported,
    options_for_renderer,
)
from winsteam_env_validation import EnvEntry, EnvIssue, parse_environment
from winsteam_icons import svg_icon
from winsteam_theme import WARN_ORANGE


class GameEnvironmentPanel(QWidget):
    """Curated switches with an opt-in one-assignment-per-line editor."""

    changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._boxes = {}
        self._loading = False
        self._custom_entries = []
        self._hidden_entries = []
        self._global_entries = []
        self.renderer = ""
        self.vendor = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(7)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.options_widget = QWidget()
        self.options_layout = QVBoxLayout(self.options_widget)
        self.options_layout.setContentsMargins(4, 4, 4, 4)
        self.scroll.setWidget(self.options_widget)
        self.scroll.setMaximumHeight(230)
        layout.addWidget(self.scroll)

        self.custom_toggle = QCheckBox("Custom environment variables")
        self.custom_toggle.toggled.connect(self._toggle_custom)
        layout.addWidget(self.custom_toggle)
        self.custom = QPlainTextEdit()
        self.custom.setAccessibleName("Custom environment variables, one per line")
        self.custom.setMaximumHeight(130)
        self.custom.textChanged.connect(self._changed)
        layout.addWidget(self.custom)

    def load(
        self,
        text: str,
        renderer: str,
        vendor: str,
        global_text: str,
        allow_custom: bool = False,
        show_unsupported: bool = False,
    ) -> None:
        entries = list(parse_environment(text, "game").entries)
        self._rebuild(
            entries,
            renderer,
            vendor,
            global_text,
            allow_custom,
            show_unsupported,
        )

    def refresh(
        self,
        renderer: str,
        vendor: str,
        global_text: str,
        allow_custom: bool = False,
        show_unsupported: bool = False,
    ) -> None:
        self._rebuild(
            self.entries(),
            renderer,
            vendor,
            global_text,
            allow_custom,
            show_unsupported,
        )

    def _clear_options(self) -> None:
        while self.options_layout.count():
            item = self.options_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._boxes.clear()

    def _rebuild(
        self,
        entries: list[EnvEntry],
        renderer: str,
        vendor: str,
        global_text: str,
        allow_custom: bool,
        show_unsupported: bool,
    ) -> None:
        self._loading = True
        self.renderer = renderer or ""
        self.vendor = vendor or ""
        self._global_entries = list(
            parse_environment(global_text, "global").entries
        )
        global_pairs = {
            f"{entry.key}={entry.value}" for entry in self._global_entries
        }
        local_pairs = {f"{entry.key}={entry.value}" for entry in entries}
        curated_pairs = set(OPTION_BY_PAIR)
        self._custom_entries = [
            entry for entry in entries
            if f"{entry.key}={entry.value}" not in curated_pairs
        ]

        self._clear_options()
        visible_options = options_for_renderer(
            self.renderer, self.vendor, show_unsupported
        )
        visible_pairs = {option.pair for option in visible_options}
        self._hidden_entries = [
            entry for entry in entries
            if f"{entry.key}={entry.value}" in curated_pairs
            and f"{entry.key}={entry.value}" not in visible_pairs
        ]
        for option in visible_options:
            inherited = option.pair in global_pairs
            local = option.pair in local_pairs
            supported = option_supported(option, self.renderer, self.vendor)
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            box = QCheckBox(f"{option.pair}  {option.description}")
            box.setProperty("pair", option.pair)
            box.setChecked(inherited or local)
            box.setEnabled(not inherited)
            if inherited:
                box.setStyleSheet(
                    f"QCheckBox {{ color:{WARN_ORANGE}; }}"
                    f"QCheckBox::indicator:checked {{ background:{WARN_ORANGE}; }}"
                )
                box.setToolTip(
                    "Inherited from global settings. Change it in Settings."
                )
            elif not supported:
                box.setStyleSheet("color:#e5c07b;")
                box.setToolTip(
                    "This variable is not supported by the selected rendering engine or GPU. Selecting it will add a launch warning."
                )
            box.toggled.connect(self._changed)
            row_layout.addWidget(box, 1)
            if not supported:
                warning = QLabel()
                warning.setPixmap(
                    svg_icon("warning", 15, "#e5c07b").pixmap(15, 15)
                )
                warning.setToolTip(box.toolTip())
                row_layout.addWidget(warning)
            self.options_layout.addWidget(row)
            self._boxes[option.pair] = (box, inherited, supported)
        self.options_layout.addStretch(1)

        custom_text = "\n".join(
            f"{entry.key}={entry.value}" for entry in self._custom_entries
        )
        self.custom.blockSignals(True)
        self.custom.setPlainText(custom_text)
        self.custom.blockSignals(False)
        custom_available = allow_custom or bool(self._custom_entries)
        self.custom_toggle.setVisible(custom_available)
        self.custom_toggle.setChecked(bool(self._custom_entries))
        self.custom.setVisible(
            custom_available and self.custom_toggle.isChecked()
        )
        self._loading = False

    def _toggle_custom(self, enabled: bool) -> None:
        self.custom.setVisible(enabled)
        self._changed()

    def _changed(self, *_args: object) -> None:
        if not self._loading:
            self.changed.emit()

    def entries(self) -> list[EnvEntry]:
        entries = list(self._hidden_entries)
        for pair, (box, inherited, _supported) in self._boxes.items():
            if box.isChecked() and not inherited:
                key, _, value = pair.partition("=")
                entries.append(EnvEntry(key, value, "game"))
        if self.custom_toggle.isVisible() and self.custom_toggle.isChecked():
            entries.extend(
                parse_environment(self.custom.toPlainText(), "game").entries
            )
        return entries

    def syntax_issues(self) -> list[EnvIssue]:
        if not self.custom_toggle.isVisible() or not self.custom_toggle.isChecked():
            return []
        return list(parse_environment(self.custom.toPlainText(), "game").issues)

    def set_assignment(self, key: str, value: str) -> None:
        pair = f"{key}={value}"
        row = self._boxes.get(pair)
        if row and not row[1]:
            row[0].setChecked(True)
            return
        current = self.custom.toPlainText().splitlines()
        replacement = pair
        replaced = False
        for index, line in enumerate(current):
            if line.partition("=")[0].strip() == key:
                current[index] = replacement
                replaced = True
                break
        if not replaced:
            current.append(replacement)
        self.custom_toggle.setVisible(True)
        self.custom_toggle.setChecked(True)
        self.custom.setPlainText("\n".join(current))
