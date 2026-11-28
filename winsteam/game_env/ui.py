"""Renderer-aware per-game environment controls."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
import re

from PyQt6.QtCore import QSignalBlocker, Qt, QStringListModel, pyqtSignal
from PyQt6.QtGui import QColor, QSyntaxHighlighter, QTextCharFormat, QTextCursor
from PyQt6.QtWidgets import (
    QCheckBox,
    QCompleter,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from winsteam.game_env.catalog import KNOWN_NAMES, MANAGED_GPU_NAMES
from winsteam.game_env.options import (
    ENV_CATEGORY_ORDER,
    OPTION_BY_KEY,
    OPTION_BY_PAIR,
    PROTON_CONFIG_NOTE,
    VALUED_KEYS,
    EnvOption,
    is_curated,
    option_supported,
    env_options_for_renderer,
)
from winsteam.game_env.validation import (
    CONFLICT,
    UNKNOWN,
    EnvEntry,
    EnvIssue,
    EnvParseResult,
    parse_environment,
)
from winsteam.game_env.issues import EnvIssueGroup, group_environment_issues
from winsteam.ui.icons import svg_icon
from winsteam.ui.theme import color, set_tone
from winsteam.ui.widgets import WrappingLabel


class EnvironmentLineHighlighter(QSyntaxHighlighter):
    """Color custom assignments using the same severity colors as warnings."""

    def __init__(self, document):
        super().__init__(document)
        self._severities = {}

    def set_severities(self, severities: dict[int, str]) -> None:
        if severities == self._severities:
            return
        self._severities = severities
        self.rehighlight()

    def highlightBlock(self, text: str | None) -> None:
        severity = self._severities.get(self.currentBlock().blockNumber())
        if not severity:
            return
        highlight = QColor(color("warning" if severity == CONFLICT else "unknown"))
        highlight.setAlpha(64)
        formatting = QTextCharFormat()
        formatting.setBackground(highlight)
        self.setFormat(0, len(text or ""), formatting)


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

    def setPlainText(self, text: str | None) -> None:
        super().setPlainText(self._one_assignment_per_line(text or ""))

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


@dataclass(frozen=True)
class EnvironmentContext:
    """What the editor renders against, independent of the entries shown."""

    renderer: str = ""
    vendor: str = ""
    global_text: str = ""
    allow_custom: bool = False
    show_unsupported: bool = False


class GameEnvironmentPanel(QWidget):
    """Curated switches with a one-assignment-per-line custom editor."""

    changed = pyqtSignal()  # type: ignore[call-arg]

    def __init__(self, parent=None):
        super().__init__(parent)
        self._boxes = {}
        self._dropped_entries = []
        self._value_fields = {}
        self._global_values = {}
        self._local_values = {}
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
        # Proton has a store of its own for these variables that this editor
        # does not show. It is said where the list is searched and where
        # variables are typed by hand, because those are the two moments
        # someone goes looking for a setting that is in effect and not ticked.
        self.search.setToolTip(PROTON_CONFIG_NOTE)
        self.search.textChanged.connect(self._filter_options)
        layout.addWidget(self.search)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.options_widget = QWidget()
        self.options_layout = QVBoxLayout(self.options_widget)
        self.options_layout.setContentsMargins(4, 4, 4, 4)
        self.scroll.setWidget(self.options_widget)
        layout.addWidget(self.scroll, 1)

        self.dropped_note = QLabel()
        self.dropped_note.setWordWrap(True)
        self.dropped_note.setVisible(False)
        set_tone(self.dropped_note, "unknown")
        layout.addWidget(self.dropped_note)

        self.custom_label = QLabel("Custom environment variables")
        self.custom_label.setStyleSheet("font-weight:bold;")
        self.custom_label.setToolTip(PROTON_CONFIG_NOTE)
        layout.addWidget(self.custom_label)
        completion_keys = KNOWN_NAMES | MANAGED_GPU_NAMES
        self.custom = EnvironmentTextEdit(completion_keys)
        self.custom.setAccessibleName("Custom environment variables, one per line")
        self.custom.setMaximumHeight(130)
        layout.addWidget(self.custom)
        self._highlighter = EnvironmentLineHighlighter(self.custom.document())
        self.custom.textChanged.connect(self._changed)

    def load(
        self,
        context: EnvironmentContext,
        text: str | None = None,
    ) -> None:
        """Rebuild the editor for a context. A None text keeps the entries."""
        entries = (
            self.entries() if text is None
            else list(parse_environment(text, "game").entries)
        )
        self._rebuild(entries, context)

    def _clear_options(self) -> None:
        while self.options_layout.count():
            item = self.options_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._boxes.clear()
        self._value_fields.clear()
        self._option_rows.clear()
        self._option_groups.clear()

    def _rebuild(
        self,
        entries: list[EnvEntry],
        context: EnvironmentContext,
    ) -> None:
        renderer = context.renderer
        vendor = context.vendor
        allow_custom = context.allow_custom
        show_unsupported = context.show_unsupported
        self.renderer = renderer or ""
        self.vendor = vendor or ""
        self._global_entries = list(
            parse_environment(context.global_text, "global").entries
        )
        global_pairs = {
            f"{entry.key}={entry.value}" for entry in self._global_entries
        }
        local_pairs = {f"{entry.key}={entry.value}" for entry in entries}
        # An option with an editable value is identified by its key: its pair
        # changes the moment the field is edited, so matching on the pair would
        # push every edited value down into the custom box.
        self._global_values = {
            entry.key: entry.value for entry in self._global_entries
            if entry.key in VALUED_KEYS
        }
        self._local_values = {
            entry.key: entry.value for entry in entries
            if entry.key in VALUED_KEYS
        }
        self._custom_entries = [
            entry for entry in entries
            if not is_curated(entry.key, f"{entry.key}={entry.value}")
        ]

        self._clear_options()
        visible_options = env_options_for_renderer(
            self.renderer, self.vendor, show_unsupported
        )
        visible_pairs = {option.pair for option in visible_options}
        visible_keys = {option.key for option in visible_options}
        # A curated assignment the current renderer and GPU do not support has
        # no row to un-tick, so keeping it means the game is launched with a
        # setting the editor is not showing. It is dropped instead, and the
        # count is reported so the removal is not silent either. Turning on
        # "show unsupported" puts every option back on screen, ticked, where
        # it can be seen and removed deliberately.
        self._dropped_entries = [
            entry for entry in entries
            if is_curated(entry.key, f"{entry.key}={entry.value}")
            and f"{entry.key}={entry.value}" not in visible_pairs
            and not (entry.key in VALUED_KEYS and entry.key in visible_keys)
        ]
        self._hidden_entries = []
        if self._dropped_entries:
            names = ", ".join(dict.fromkeys(
                entry.key for entry in self._dropped_entries
            ))
            self.dropped_note.setText(
                f"Removed on save: {names}. These are not supported by the "
                "selected rendering engine or GPU, so they are no longer "
                "passed to the game. Turn on \u201cShow unsupported "
                "environment variables\u201d in Settings to see and manage "
                "them instead."
            )
        self.dropped_note.setVisible(bool(self._dropped_entries))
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
        # The rows belong to the game that was just loaded. Left alone, the
        # previous game's shading would stay on whatever now sits on those
        # line numbers, and a valid line would keep a stale tooltip explaining
        # a problem it does not have.
        self.set_custom_issues([])

    def _add_option_row(
        self,
        option: EnvOption,
        global_pairs: set[str],
        local_pairs: set[str],
    ) -> None:
        valued = bool(option.value_label)
        if valued:
            inherited = option.key in self._global_values
            local = option.key in self._local_values
            current = self._local_values.get(
                option.key, self._global_values.get(option.key, option.value)
            )
        else:
            inherited = option.pair in global_pairs
            local = option.pair in local_pairs
            current = option.value
        supported = option_supported(option, self.renderer, self.vendor)
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        label = f"{option.key}=" if valued else option.pair
        box = QCheckBox(f"{label}  {option.description}")
        box.setProperty("pair", option.pair)
        box.setChecked(inherited or local)
        box.setEnabled(not inherited)
        status = ""
        if inherited:
            set_tone(box, "inherited")
            status = "Inherited from global settings. Change it in Settings."
        elif not supported:
            set_tone(box, "unknown")
            status = "This variable is not supported by the selected rendering engine or GPU. Selecting it will add a launch warning."
        box.setToolTip("\n\n".join(part for part in (option.detail, status) if part))
        box.toggled.connect(self._changed)
        row_layout.addWidget(box, 1)
        if valued:
            field = QLineEdit(current)
            field.setPlaceholderText(option.value_label)
            field.setToolTip(box.toolTip())
            field.setEnabled(not inherited)
            field.setMaximumWidth(140)
            field.setAccessibleName(f"{option.key} {option.value_label}")
            field.textChanged.connect(self._changed)
            row_layout.addWidget(field)
            self._value_fields[option.pair] = field
        if not supported:
            warning = QLabel()
            warning.setPixmap(
                svg_icon("warning", 15, role="unknown").pixmap(15, 15)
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
        self.changed.emit()

    def entries(self) -> list[EnvEntry]:
        # _hidden_entries stays as the seam for assignments that are curated
        # and still supported but simply off screen. Anything unsupported is
        # dropped in _rebuild rather than parked here.
        entries = list(self._hidden_entries)
        for pair, (box, inherited, _supported) in self._boxes.items():
            if box.isChecked() and not inherited:
                key, _, value = pair.partition("=")
                field = self._value_fields.get(pair)
                if field is not None:
                    value = field.text().strip() or value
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
                    CONFLICT,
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
            if issue.severity == CONFLICT or row not in severities:
                severities[row] = issue.severity
        # QSyntaxHighlighter updates the document's character formats. Qt can
        # surface that as a textChanged notification even though no text was
        # edited, so the editor's signals are blocked around it: that block,
        # and the one around the rebuild's setPlainText, are what keep the
        # completion and validation slots out of an internal document update.
        with QSignalBlocker(self.custom):
            self._highlighter.set_severities(severities)
        self.custom.setToolTip("\n\n".join(dict.fromkeys(
            f"{issue.category}\n{issue.reason}" for issue in issues
        )))

    def set_assignment(self, key: str, value: str) -> None:
        pair = f"{key}={value}"
        if key in VALUED_KEYS and key in OPTION_BY_KEY:
            # The checkbox for one of these is registered under its default
            # pair, so the incoming value has to reach the field rather than
            # look for a checkbox that will never exist under this pair.
            offered = OPTION_BY_KEY[key].pair
            field = self._value_fields.get(offered)
            row = self._boxes.get(offered)
            if field is not None and row is not None:
                if not row[1]:
                    field.setText(value)
                    row[0].setChecked(True)
                return
        row = self._boxes.get(pair)
        if row is not None:
            if not row[1]:
                row[0].setChecked(True)
            # Inherited: the assignment is already in effect from the global
            # settings, and a per-game copy of it is dropped by the next
            # save and reload anyway.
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

def _environment_entry_label(group: EnvIssueGroup) -> str:
    labels = []
    for entry in group.entries:
        location = {
            "global": "global", "sandbox": "Flatpak",
        }.get(entry.source, "game")
        label = f"{entry.key}={entry.value} ({location})"
        if label not in labels:
            labels.append(label)
    return ", ".join(labels)


# One wording for one state: the panel says the same when it is built with
# an empty list and when its list is emptied.
NO_WARNINGS_TEXT = "No environment warnings for this game."


class EnvironmentWarningsPanel(QWidget):
    """Compact category list with a readable detail area for env findings."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.groups: list[EnvIssueGroup] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        self.summary = WrappingLabel(NO_WARNINGS_TEXT)
        layout.addWidget(self.summary)

        self.list = QListWidget()
        self.list.setAccessibleName("Environment warning categories")
        self.list.setWordWrap(True)
        # A wrapped category can be three lines tall and there can be several,
        # so the list has to be able to scroll rather than clip the last one.
        # Never sideways: the text wraps, and a horizontal bar would only hide
        # a line break that is already there.
        self.list.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.list.setMinimumHeight(72)
        self.list.currentRowChanged.connect(self._show_group)
        layout.addWidget(self.list, 1)

        self.details = WrappingLabel("", secondary=True, selectable=True)
        self.details.setAccessibleName("Selected environment warning details")
        # The reason is a paragraph, and the panel shares a tab with the
        # editor, so it is routinely taller than the room it is given. Without
        # this it is cut off at the bottom edge, which reads as the later
        # findings not being reported at all.
        self.details_scroll = QScrollArea()
        self.details_scroll.setWidget(self.details)
        self.details_scroll.setWidgetResizable(True)
        self.details_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.details_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.details_scroll.setMinimumHeight(72)
        self.details_scroll.setVisible(False)
        layout.addWidget(self.details_scroll, 1)

    def set_issues(self, issues: Sequence[EnvIssue]) -> list[EnvIssueGroup]:
        self.groups = group_environment_issues(issues)
        self.list.clear()
        if not self.groups:
            self.summary.setText(NO_WARNINGS_TEXT)
            self.list.setVisible(False)
            self.details.clear()
            self.details_scroll.setVisible(False)
            return self.groups

        count = len(self.groups)
        category_label = "category" if count == 1 else "categories"
        self.summary.setText(
            f"Review {count} environment warning {category_label}. "
            "Select one to see why it matters."
        )
        self.list.setVisible(True)
        for group in self.groups:
            conflict = group.severity == CONFLICT
            issue_color = color("warning" if conflict else "unknown")
            # Severity is spelled out and drawn differently, not only tinted.
            # Two colours that read as one -- and they are the same colour in
            # some palettes -- left the two kinds of finding identical to
            # anyone who cannot tell them apart by hue.
            label = "Conflict" if conflict else "Unrecognised"
            explanation = "\n\n".join(group.reasons)
            item = QListWidgetItem(
                svg_icon("warning" if conflict else "help", 15, issue_color),
                f"{label}: {group.category}\n"
                f"{_environment_entry_label(group)}",
            )
            item.setForeground(QColor(issue_color))
            item.setToolTip(explanation)
            item.setData(Qt.ItemDataRole.AccessibleDescriptionRole, explanation)
            self.list.addItem(item)
        self.list.setCurrentRow(0)
        return self.groups

    def _show_group(self, row: int) -> None:
        if not 0 <= row < len(self.groups):
            self.details.clear()
            self.details_scroll.setVisible(False)
            return
        self.details.setText("\n\n".join(self.groups[row].reasons))
        self.details_scroll.setVisible(True)
        # A new category starts at its own beginning, not where the last one
        # happened to be scrolled to.
        self.details_scroll.verticalScrollBar().setValue(0)


def confirm_environment_issues(
    parent: QWidget | None,
    issues: Sequence[EnvIssue],
) -> bool:
    """Let the user review every environment issue before launching."""
    groups = group_environment_issues(issues)
    if not groups:
        # Otherwise the dialog reads "WinSteam found ." over empty details.
        return True
    dialog = QMessageBox(parent)
    dialog.setWindowTitle("Environment settings need attention")
    dialog.setIcon(QMessageBox.Icon.Warning)
    conflicts = sum(group.severity == CONFLICT for group in groups)
    unknown = sum(group.severity == UNKNOWN for group in groups)
    dialog.setText("Some environment settings may not work as intended")
    counts = []
    if conflicts:
        label = "category" if conflicts == 1 else "categories"
        counts.append(f"{conflicts} conflict {label}")
    if unknown:
        label = "category" if unknown == 1 else "categories"
        counts.append(f"{unknown} unknown {label}")
    details = []
    for group in groups:
        details.append(
            f"{group.category}\n{_environment_entry_label(group)}\n"
            + "\n\n".join(group.reasons)
        )
    dialog.setInformativeText(
        f"WinSteam found {' and '.join(counts)}. "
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


def confirm_renderer_issues(parent, issues) -> bool:
    """Let the user review renderer config issues before launching."""
    groups: dict[tuple[str, str], list] = {}
    for issue in issues:
        groups.setdefault((issue.severity, issue.category), []).append(issue)
    if not groups:
        return True
    dialog = QMessageBox(parent)
    dialog.setWindowTitle("Compatibility settings need attention")
    dialog.setIcon(QMessageBox.Icon.Warning)
    dialog.setText("Some renderer compatibility settings may not work")
    conflict_count = sum(
        severity == CONFLICT for severity, _category in groups
    )
    unknown_count = len(groups) - conflict_count
    counts = []
    if conflict_count:
        label = "category" if conflict_count == 1 else "categories"
        counts.append(f"{conflict_count} conflict {label}")
    if unknown_count:
        label = "category" if unknown_count == 1 else "categories"
        counts.append(f"{unknown_count} unknown {label}")
    dialog.setInformativeText(
        f"WinSteam found {' and '.join(counts)}. Select Show Details to review "
        "every option and reason. You can still launch the game."
    )
    details = []
    # Conflicts first, as confirm_environment_issues lists them; the sort is
    # stable, so each severity keeps the order its issues came in.
    for (_severity, category), grouped in sorted(
            groups.items(), key=lambda item: item[0][0] == UNKNOWN):
        keys = ", ".join(dict.fromkeys(issue.key for issue in grouped))
        reasons = "\n\n".join(dict.fromkeys(issue.reason for issue in grouped))
        details.append(f"{category}\n{keys}\n{reasons}")
    dialog.setDetailedText("\n\n".join(details))
    launch_button = dialog.addButton(
        "Launch Anyway", QMessageBox.ButtonRole.AcceptRole
    )
    cancel_button = dialog.addButton(QMessageBox.StandardButton.Cancel)
    dialog.setDefaultButton(cancel_button)
    dialog.setEscapeButton(cancel_button)
    dialog.exec()
    return dialog.clickedButton() is launch_button
