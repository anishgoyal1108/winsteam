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
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.show_advanced = QCheckBox("Show advanced renderer options")
        self.show_advanced.toggled.connect(self._toggle_advanced)
        layout.addWidget(self.show_advanced)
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
            self.summary.setText(
                "Choose a rendering engine to see its compatibility settings."
            )
            self.preserved_note.clear()
            self._preserved = dict(values)
            self._loading = False
            return

        options = options_for_renderer(
            context.renderer,
            sarek=context.sarek,
            advanced=self.show_advanced.isChecked(),
            appid=context.appid,
        )
        visible_keys = {option.key for option in options}
        self._preserved = {
            key: value for key, value in values.items()
            if key not in visible_keys
        }
        if context.appid == "6310" and context.renderer == "d7vk":
            self.summary.setText(
                "The Longest Journey uses Direct3D 2. Windowed mode avoids its "
                "exclusive fullscreen failures. D7VK cannot add arbitrary "
                "render resolutions, and Steam's overlay cannot render through "
                "this legacy interface even though its DLL is injected."
            )
        else:
            self.summary.setText(
                "Only settings read by this rendering engine are shown. "
                "Default leaves the renderer's own behavior unchanged."
            )

        for option in options:
            value = values.get(option.key)
            if (
                value is None
                and context.appid == "6310"
                and option.key == "winsteam.startWindowed"
            ):
                value = "True"
            control = self._make_control(option, value)
            label = QLabel(option.label)
            label.setToolTip(option.description)
            control.setToolTip(option.description)
            if option.advanced:
                label.setText(option.label + "  Advanced")
            self.form.addRow(label, control)
            self._controls[option.key] = (option, control)

        count = len(self._preserved)
        self.preserved_note.setText(
            f"{count} other saved renderer setting{'s' if count != 1 else ''} "
            "will be preserved. Check Warnings for entries WinSteam cannot verify."
            if count else ""
        )
        self._loading = False

    def _make_control(
        self, option: RendererOption, value: str | None
    ) -> QWidget:
        if option.kind in {"bool", "choice"}:
            control = QComboBox()
            control.addItem("Default", None)
            choices = ("True", "False") if option.kind == "bool" else option.choices
            for choice in choices:
                control.addItem(choice, choice)
            if value is not None:
                candidate = value
                if option.kind == "bool":
                    if value.lower() in {"1", "true", "yes", "on"}:
                        candidate = "True"
                    elif value.lower() in {"0", "false", "no", "off"}:
                        candidate = "False"
                index = next(
                    (
                        item for item in range(control.count())
                        if str(control.itemData(item)).lower()
                        == candidate.lower()
                    ),
                    -1,
                )
                control.setCurrentIndex(max(0, index))
            control.currentIndexChanged.connect(self._changed)
            return control

        wrapper = QWidget()
        row = QHBoxLayout(wrapper)
        row.setContentsMargins(0, 0, 0, 0)
        enabled = QCheckBox("Override")
        edit = QLineEdit(value or "")
        enabled.setChecked(value is not None)
        edit.setEnabled(enabled.isChecked())
        enabled.toggled.connect(edit.setEnabled)
        enabled.toggled.connect(self._changed)
        edit.textChanged.connect(self._changed)
        row.addWidget(enabled)
        row.addWidget(edit, 1)
        wrapper._enabled = enabled
        wrapper._edit = edit
        return wrapper

    def _changed(self, *_args: object) -> None:
        if not self._loading:
            self.changed.emit()

    def _toggle_advanced(self, _enabled: bool) -> None:
        if self.context.renderer and not self._loading:
            self._rebuild(self.values())
            self.changed.emit()

    def values(self) -> dict[str, str]:
        values = dict(self._preserved)
        for key, (option, control) in self._controls.items():
            if option.kind in {"bool", "choice"}:
                value = control.currentData()
                if value is not None:
                    values[key] = str(value)
            elif control._enabled.isChecked():
                values[key] = control._edit.text().strip()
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
        if context.renderer in {"d7vk", "d3d9", "dxvk"} and context.game_root:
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
