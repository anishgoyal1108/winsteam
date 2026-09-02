"""Qt controls for per-game renderer compatibility settings."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from winsteam_renderer_config import (
    ConfigIssue,
    read_renderer_config,
    parse_config,
    parse_config_issues,
    read_config_text,
    renderer_file_issues,
    validate_renderer_config,
    validate_renderer_environment,
    write_renderer_config,
)
from winsteam_renderer_options import RendererOption, options_for_renderer


@dataclass(frozen=True)
class RendererContext:
    """The game and renderer inputs used to build one compatibility panel."""

    appid: str
    renderer: str
    sarek: bool
    game_root: Path | None
    environment: Mapping[str, str]


class OverrideControl(QWidget):
    """Keep renderer defaults untouched until the user enables an override."""

    changed = pyqtSignal()

    def __init__(self, option: RendererOption, value: str | None, parent=None):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.enabled = QCheckBox("Use")
        self.editor = self._make_editor(option, value)
        self.enabled.setChecked(value is not None)
        self.editor.setEnabled(self.enabled.isChecked())
        self.enabled.toggled.connect(self.editor.setEnabled)
        self.enabled.toggled.connect(self.changed.emit)
        if isinstance(self.editor, QComboBox):
            self.editor.currentIndexChanged.connect(self.changed.emit)
        else:
            self.editor.textChanged.connect(self.changed.emit)
        row.addWidget(self.enabled)
        row.addWidget(self.editor, 1)

    @staticmethod
    def _make_editor(
        option: RendererOption, value: str | None
    ) -> QComboBox | QLineEdit:
        if option.kind not in {"bool", "choice"}:
            return QLineEdit(value or "")
        editor = QComboBox()
        choices = ("False", "True") if option.kind == "bool" else option.choices
        for choice in choices:
            editor.addItem(choice, choice)
        if value is None:
            return editor
        candidate = value
        if option.kind == "bool":
            if value.lower() in {"1", "true", "yes", "on"}:
                candidate = "True"
            elif value.lower() in {"0", "false", "no", "off"}:
                candidate = "False"
        index = next(
            (
                item for item in range(editor.count())
                if str(editor.itemData(item)).lower() == candidate.lower()
            ),
            -1,
        )
        if index < 0:
            editor.addItem(candidate, candidate)
            index = editor.count() - 1
        editor.setCurrentIndex(index)
        return editor

    def value(self) -> str | None:
        if not self.enabled.isChecked():
            return None
        if isinstance(self.editor, QComboBox):
            return str(self.editor.currentData())
        return self.editor.text().strip()


class RendererCompatibilityPanel(QWidget):
    """Renderer-aware controls backed by separate per-renderer files."""

    changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.context = RendererContext("", "", False, None, {})
        self._controls = {}
        self._preserved = {}
        self._drafts = {}
        self._loading = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.content = QWidget()
        self.form = QFormLayout(self.content)
        self.form.setFieldGrowthPolicy(
            QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow
        )
        self.scroll.setWidget(self.content)
        layout.addWidget(self.scroll)
        self.preserved_note = QLabel()
        self.preserved_note.setWordWrap(True)
        self.preserved_note.setStyleSheet("color:#8f98a0;")
        layout.addWidget(self.preserved_note)

    def load(
        self,
        context: RendererContext,
        reset: bool = False,
    ) -> None:
        previous = self.context
        if previous.appid and previous.renderer and not self._loading:
            self._drafts[(previous.appid, previous.renderer)] = self.values()
        self.context = context
        key = (context.appid, context.renderer)
        if reset:
            self._drafts.pop(key, None)
        values = self._drafts.get(key)
        if values is None:
            values = (
                read_renderer_config(context.appid, context.renderer)
                if context.appid and context.renderer else {}
            )
        self._rebuild(values)

    def _clear_form(self) -> None:
        while self.form.rowCount():
            self.form.removeRow(0)
        self._controls.clear()

    def _rebuild(self, values: Mapping[str, str]) -> None:
        self._loading = True
        self._clear_form()
        context = self.context
        if not context.renderer:
            self.preserved_note.clear()
            self._preserved = dict(values)
            self._loading = False
            return

        options = self._ordered_options(options_for_renderer(
            context.renderer,
            sarek=context.sarek,
        ), context.renderer)
        visible_keys = {option.key for option in options}
        self._preserved = {
            key: value for key, value in values.items()
            if key not in visible_keys
        }
        previous_group = ""
        for option in options:
            value = values.get(option.key)
            group = self._option_group(option)
            if group != previous_group:
                heading = QLabel(group)
                heading.setStyleSheet("font-weight:bold;padding-top:8px;")
                self.form.addRow(heading)
                previous_group = group
            control = self._make_control(option, value)
            label = QLabel(option.label)
            label.setToolTip(option.description)
            control.setToolTip(option.description)
            self.form.addRow(label, control)
            self._controls[option.key] = (option, control)

        count = len(self._preserved)
        self.preserved_note.setText(
            f"{count} other saved renderer setting{'s' if count != 1 else ''} "
            "will be preserved. Check Warnings for entries WinSteam cannot verify."
            if count else ""
        )
        self._loading = False

    @staticmethod
    def _option_group(option: RendererOption) -> str:
        parts = option.key.split(".")
        if parts[0] == "dxwrapper" and len(parts) > 2:
            section = {
                "Dd7to9": "DirectDraw to Direct3D 9",
                "d3d9": "Direct3D 9",
                "ddraw": "DirectDraw",
            }.get(parts[1], parts[1])
            return f"dxwrapper [{section}]"
        return parts[0].upper()

    @staticmethod
    def _ordered_options(
        options: Sequence[RendererOption], renderer: str
    ) -> tuple[RendererOption, ...]:
        preferred = {
            "d7vk": ("ddraw", "d3d9", "dxvk"),
            "dxwrapper": ("dxwrapper", "d3d9", "dxvk"),
            "d3d8": ("d3d8", "d3d9", "dxvk"),
            "d3d9": ("d3d9", "dxvk"),
            "dxvk": ("d3d11", "dxgi", "dxvk"),
        }.get(renderer, ())
        rank = {prefix: index for index, prefix in enumerate(preferred)}
        return tuple(sorted(
            options,
            key=lambda option: rank.get(option.key.partition(".")[0], 99),
        ))

    def _make_control(
        self, option: RendererOption, value: str | None
    ) -> OverrideControl:
        control = OverrideControl(option, value)
        control.changed.connect(self._changed)
        return control

    def _changed(self, *_args: object) -> None:
        if not self._loading:
            self.changed.emit()

    def values(self) -> dict[str, str]:
        values = dict(self._preserved)
        for key, (_option, control) in self._controls.items():
            value = control.value()
            if value is not None:
                values[key] = value
        return values

    def issues(self) -> list[ConfigIssue]:
        context = self.context
        if not context.renderer:
            return []
        values = self.values()
        issues = validate_renderer_config(
            values, context.renderer, sarek=context.sarek
        )
        issues.extend(renderer_file_issues(context.appid, context.renderer))
        external = {}
        if context.renderer in {
            "d7vk", "dxwrapper", "d3d8", "d3d9", "dxvk"
        } and context.game_root:
            path = context.game_root / "dxvk.conf"
            external_text = read_config_text(path)
            if external_text:
                external = parse_config(external_text)
                issues.extend(parse_config_issues(external_text))
            issues.extend(validate_renderer_config(
                external, context.renderer, sarek=context.sarek
            ))
        issues.extend(validate_renderer_environment(
            values, context.renderer, context.environment, external
        ))
        return issues

    def save(self) -> Path | None:
        context = self.context
        if not context.appid or not context.renderer:
            return None
        values = self.values()
        self._drafts[(context.appid, context.renderer)] = values
        return write_renderer_config(context.appid, context.renderer, values)


class RendererWarningsPanel(QWidget):
    """Compact categorized renderer warnings for the shared Warnings tab."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)

    def set_issues(
        self, issues: Sequence[ConfigIssue]
    ) -> dict[tuple[str, str], list[ConfigIssue]]:
        while self.layout.count():
            item = self.layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        groups: dict[tuple[str, str], list[ConfigIssue]] = {}
        for issue in issues:
            groups.setdefault((issue.severity, issue.category), []).append(issue)
        for (severity, category), grouped in groups.items():
            heading = QLabel(category)
            heading.setToolTip("\n\n".join(issue.reason for issue in grouped))
            heading.setStyleSheet(
                "font-weight:bold;color:#ff8c1a;"
                if severity == "conflict" else
                "font-weight:bold;color:#e5c07b;"
            )
            self.layout.addWidget(heading)
            keys = QLabel("\n".join(dict.fromkeys(issue.key for issue in grouped)))
            keys.setWordWrap(True)
            keys.setToolTip(heading.toolTip())
            self.layout.addWidget(keys)
        self.layout.addStretch(1)
        return groups
