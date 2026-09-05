"""Renderer-aware per-game environment controls."""

from dataclasses import replace
import re

from PyQt6.QtCore import QSignalBlocker, Qt, QStringListModel, pyqtSignal
from PyQt6.QtGui import QColor, QSyntaxHighlighter, QTextCharFormat, QTextCursor
from PyQt6.QtWidgets import (
    QCheckBox,
    QCompleter,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from winsteam_env_catalog import KNOWN_NAMES, MANAGED_GPU_NAMES
from winsteam_env_options import (
    ENV_CATEGORY_ORDER,
    OPTION_BY_PAIR,
    EnvOption,
    option_supported,
    options_for_renderer,
)
from winsteam_env_validation import (
    EnvEntry,
    EnvIssue,
    EnvParseResult,
    parse_environment,
)
from winsteam_icons import svg_icon
from winsteam_theme import UNKNOWN_YELLOW, WARN_ORANGE


class EnvironmentLineHighlighter(QSyntaxHighlighter):
    """Color custom assignments using the same severity colors as warnings."""

    def __init__(self, document):
        super().__init__(document)
        self._severities = {}
        self._rehighlighting = False

    def set_severities(self, severities: dict[int, str]) -> None:
        if severities == self._severities:
            return
        self._severities = severities
        self._rehighlighting = True
        try:
            self.rehighlight()
        finally:
            self._rehighlighting = False

    @property
    def is_rehighlighting(self) -> bool:
        return self._rehighlighting

    def highlightBlock(self, text: str) -> None:
        severity = self._severities.get(self.currentBlock().blockNumber())
        if not severity:
            return
        color = QColor(WARN_ORANGE if severity == "conflict" else UNKNOWN_YELLOW)
        color.setAlpha(64)
        formatting = QTextCharFormat()
        formatting.setBackground(color)
        self.setFormat(0, len(text), formatting)


class EnvironmentTextEdit(QPlainTextEdit):
    """One-assignment-per-line editor with known-name completion."""

    _ASSIGNMENT_BOUNDARY = re.compile(
        r"[ \t]+(?=[A-Za-z_][A-Za-z0-9_]*=)"
    )

    def __init__(self, keys, parent=None):
        super().__init__(parent)
        self._keys = tuple(sorted(set(keys)))
        self._folded_keys = frozenset(key.casefold() for key in self._keys)
        self._completion_row = -1

        self.completer = QCompleter(self)
        model = QStringListModel(self._keys, self.completer)
        self.completer.setModel(model)
        self.completer.setWidget(self)
        self.completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.completer.setFilterMode(Qt.MatchFlag.MatchStartsWith)
        self.completer.setCompletionMode(
            QCompleter.CompletionMode.PopupCompletion
        )
        self.completer.activated[str].connect(self._insert_completion)
        self.textChanged.connect(self._show_completions)

    def keyPressEvent(self, event) -> None:
        popup = self.completer.popup()
        completion_active = self._completion_is_active()
        if completion_active and event.key() in {
            Qt.Key.Key_Tab,
            Qt.Key.Key_Backtab,
        }:
            direction = -1 if event.key() == Qt.Key.Key_Backtab else 1
            self._move_completion_selection(direction)
            event.accept()
            return
        if completion_active and event.key() in {
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
        }:
            self._accept_selected_completion()
            event.accept()
            return
        if (
            event.key() == Qt.Key.Key_Space
            and "=" in self.textCursor().block().text()
        ):
            popup.hide()
            self.textCursor().insertText("\n")
            event.accept()
            return
        super().keyPressEvent(event)

    def setPlainText(self, text: str) -> None:
        super().setPlainText(self._one_assignment_per_line(text))

    def insertFromMimeData(self, source) -> None:
        if source.hasText():
            self.textCursor().insertText(
                self._one_assignment_per_line(source.text())
            )
            return
        super().insertFromMimeData(source)

    @classmethod
    def _one_assignment_per_line(cls, text: str) -> str:
        return cls._ASSIGNMENT_BOUNDARY.sub("\n", text)

    def _line_key(self) -> tuple[str, int, int]:
        cursor = self.textCursor()
        block = cursor.block()
        text = block.text()
        separator = text.find("=")
        key_end = separator if separator >= 0 else len(text)
        return text[:key_end].strip(), block.position(), key_end

    def _replace_key(self, completion: str) -> None:
        _key, block_start, key_end = self._line_key()
        cursor = self.textCursor()
        cursor.setPosition(block_start)
        cursor.setPosition(
            block_start + key_end,
            QTextCursor.MoveMode.KeepAnchor,
        )
        cursor.insertText(completion)
        self.setTextCursor(cursor)

    def _insert_completion(self, completion: str) -> None:
        self._replace_key(completion)
        self._completion_row = -1
        self.completer.popup().hide()

    def _move_completion_selection(self, direction: int) -> None:
        popup = self.completer.popup()
        model = self.completer.completionModel()
        count = model.rowCount()
        if not count:
            return
        if self._completion_row < 0:
            self._completion_row = -1 if direction > 0 else 0
        self._completion_row = (self._completion_row + direction) % count
        popup.setCurrentIndex(model.index(self._completion_row, 0))

    def _completion_is_active(self) -> bool:
        key, _start, _end = self._line_key()
        if not key or key.casefold() in self._folded_keys:
            return False
        if self.completer.completionPrefix() != key:
            self.completer.setCompletionPrefix(key)
            self._completion_row = -1
        return self.completer.completionCount() > 0

    def _accept_selected_completion(self) -> None:
        popup = self.completer.popup()
        index = popup.currentIndex()
        completion = str(index.data()) if index.isValid() else ""
        if not completion:
            completion = self.completer.currentCompletion()
        if completion:
            self._insert_completion(completion)
        else:
            popup.hide()

    def _show_completions(self) -> None:
        key, _start, _end = self._line_key()
        popup = self.completer.popup()
        if (
            not self.hasFocus()
            or not key
            or key.casefold() in self._folded_keys
        ):
            popup.hide()
            self.completer.setCompletionPrefix("")
            self._completion_row = -1
            return
        if self.completer.completionPrefix() != key:
            self.completer.setCompletionPrefix(key)
            self._completion_row = -1
        if self.completer.completionCount():
            rectangle = self.cursorRect()
            rectangle.setWidth(
                max(260, self.completer.popup().sizeHintForColumn(0) + 24)
            )
            self.completer.complete(rectangle)
            return
        popup.hide()


class GameEnvironmentPanel(QWidget):
    """Curated switches with a one-assignment-per-line custom editor."""

    changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._boxes = {}
        self._loading = False
        self._custom_entries = []
        self._hidden_entries = []
        self._global_entries = []
        self._custom_enabled = False
        self._option_rows = {}
        self._option_groups = {}
        self.renderer = ""
        self.vendor = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(7)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("Search environment variables")
        self.search.setAccessibleName("Search environment variables")
        self.search.textChanged.connect(self._filter_options)
        layout.addWidget(self.search)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.options_widget = QWidget()
        self.options_layout = QVBoxLayout(self.options_widget)
        self.options_layout.setContentsMargins(4, 4, 4, 4)
        self.scroll.setWidget(self.options_widget)
        layout.addWidget(self.scroll, 1)

        self.custom_label = QLabel("Custom environment variables")
        self.custom_label.setStyleSheet("font-weight:bold;")
        layout.addWidget(self.custom_label)
        completion_keys = KNOWN_NAMES | MANAGED_GPU_NAMES
        self.custom = EnvironmentTextEdit(completion_keys)
        self.custom.setAccessibleName("Custom environment variables, one per line")
        self.custom.setMaximumHeight(130)
        layout.addWidget(self.custom)
        self._highlighter = EnvironmentLineHighlighter(self.custom.document())
        self.custom.textChanged.connect(self._custom_text_changed)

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
        self._option_rows.clear()
        self._option_groups.clear()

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
        categorized = {
            category: [
                option for option in visible_options
                if option.category == category
            ]
            for category in ENV_CATEGORY_ORDER
        }
        for category, options in categorized.items():
            if not options:
                continue
            heading = QLabel(category)
            heading.setObjectName("section")
            self.options_layout.addWidget(heading)
            self._option_groups[category] = (heading, [])
            for option in options:
                self._add_option_row(option, global_pairs, local_pairs)
        self.options_layout.addStretch(1)
        self._filter_options(self.search.text())

        custom_text = "\n".join(
            f"{entry.key}={entry.value}" for entry in self._custom_entries
        )
        self.custom.blockSignals(True)
        self.custom.setPlainText(custom_text)
        self.custom.blockSignals(False)
        self._custom_enabled = allow_custom or bool(self._custom_entries)
        self.custom_label.setVisible(self._custom_enabled)
        self.custom.setVisible(self._custom_enabled)
        self._loading = False

    def _add_option_row(
        self,
        option: EnvOption,
        global_pairs: set[str],
        local_pairs: set[str],
    ) -> None:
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
        self._option_rows[option.pair] = row
        self._option_groups[option.category][1].append(row)

    def _filter_options(self, text: str) -> None:
        query = text.strip().casefold()
        for pair, row in self._option_rows.items():
            box = self._boxes[pair][0]
            category = OPTION_BY_PAIR[pair].category
            searchable = f"{category} {pair} {box.text()}".casefold()
            row.setVisible(not query or query in searchable)
        for heading, rows in self._option_groups.values():
            heading.setVisible(any(not row.isHidden() for row in rows))

    def _changed(self, *_args: object) -> None:
        if not self._loading:
            self.changed.emit()

    def _custom_text_changed(self) -> None:
        if not self._highlighter.is_rehighlighting:
            self._changed()

    def entries(self) -> list[EnvEntry]:
        entries = list(self._hidden_entries)
        for pair, (box, inherited, _supported) in self._boxes.items():
            if box.isChecked() and not inherited:
                key, _, value = pair.partition("=")
                entries.append(EnvEntry(key, value, "game"))
        if self._custom_enabled:
            entries.extend(self._parse_custom().entries)
        return entries

    def syntax_issues(self) -> list[EnvIssue]:
        if not self._custom_enabled:
            return []
        return list(self._parse_custom().issues)

    def _parse_custom(self) -> EnvParseResult:
        entries: list[EnvEntry] = []
        issues: list[EnvIssue] = []
        for row, line in enumerate(self.custom.toPlainText().splitlines()):
            parsed = parse_environment(line, "game")
            row_entries = [
                replace(entry, row=row) for entry in parsed.entries
            ]
            entries.extend(row_entries)
            issues.extend(
                replace(issue, entry=replace(issue.entry, row=row))
                for issue in parsed.issues
            )
            if len(row_entries) > 1:
                issues.append(EnvIssue(
                    "conflict",
                    "Multiple assignments on one line",
                    row_entries[0],
                    "Put each KEY=VALUE assignment on its own line.",
                ))
        return EnvParseResult(tuple(entries), tuple(issues))

    def set_custom_issues(self, issues: list[EnvIssue]) -> None:
        severities: dict[int, str] = {}
        for issue in issues:
            row = issue.entry.row
            if row is None:
                continue
            if issue.severity == "conflict" or row not in severities:
                severities[row] = issue.severity
        # QSyntaxHighlighter updates the document's character formats. Qt can
        # surface that as a textChanged notification even though no text was
        # edited. Keep completion and validation slots out of that internal
        # document update so they cannot rebuild widgets re-entrantly.
        with QSignalBlocker(self.custom):
            self._highlighter.set_severities(severities)
        self.custom.setToolTip("\n\n".join(dict.fromkeys(
            f"{issue.category}\n{issue.reason}" for issue in issues
        )))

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
        self._custom_enabled = True
        self.custom_label.setVisible(True)
        self.custom.setVisible(True)
        self.custom.setPlainText("\n".join(current))
