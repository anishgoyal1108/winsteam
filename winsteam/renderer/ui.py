"""Qt controls for per-game renderer compatibility settings."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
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

from winsteam.severity import CONFLICT, UNKNOWN, ConfigIssue, group_by_severity
from winsteam.renderer.config import (
    read_renderer_config,
    parse_config,
    parse_config_issues,
    read_config_text,
    renderer_file_issues,
    validate_renderer_config,
    validate_renderer_environment,
    write_renderer_config,
)
from winsteam.renderer.dxwrapper import FALSE_VALUES, TRUE_VALUES
from winsteam.renderer.options import (
    RENDERER_LABELS,
    RendererOption,
    options_for_renderer,
)
from winsteam.ui.theme import set_tone
from winsteam.ui.widgets import WrappingLabel


@dataclass(frozen=True)
class RendererContext:
    """The game and renderer inputs used to build one compatibility panel."""

    appid: str
    renderer: str
    sarek: bool
    game_root: Path | None
    environment: Mapping[str, str]
    show_other_renderers: bool = False


class OverrideControl(QWidget):
    """Keep renderer defaults untouched until the user enables an override."""

    changed = pyqtSignal()  # type: ignore[call-arg]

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
            if value.lower() in TRUE_VALUES:
                candidate = "True"
            elif value.lower() in FALSE_VALUES:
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

    changed = pyqtSignal()  # type: ignore[call-arg]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.context = RendererContext("", "", False, None, {})
        self._controls = {}
        self._preserved = {}
        self._dropped = {}
        self._drafts = {}
        self._dirty_profiles = set()
        self._display_renderer = ""
        self._loading = False
        self._search_rows = []
        self._search_groups = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 0)
        picker_row = QHBoxLayout()
        self.renderer_picker_label = QLabel("Renderer options")
        self.renderer_picker = QComboBox()
        self.renderer_picker.currentIndexChanged.connect(
            self._renderer_selected
        )
        picker_row.addWidget(self.renderer_picker_label)
        picker_row.addWidget(self.renderer_picker, 1)
        layout.addLayout(picker_row)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("Search advanced renderer options")
        self.search.setAccessibleName("Search advanced renderer options")
        self.search.textChanged.connect(self._filter_options)
        layout.addWidget(self.search)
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
        set_tone(self.preserved_note, "muted")
        layout.addWidget(self.preserved_note)

    def load(
        self,
        context: RendererContext,
        reset: bool = False,
    ) -> None:
        previous = self.context
        if previous.appid and self._display_renderer and not self._loading:
            previous_key = (previous.appid, self._display_renderer)
            self._drafts[previous_key] = self.values()
        self.context = context
        self._configure_renderer_picker(context)
        key = (context.appid, context.renderer)
        if reset:
            self._drafts.pop(key, None)
            self._dirty_profiles.discard(key)
        self._display_renderer = context.renderer
        values = self._drafts.get(key)
        if values is None:
            values = (
                read_renderer_config(context.appid, context.renderer)
                if context.appid and context.renderer else {}
            )
        self._rebuild(values)

    def update_environment(
        self,
        environment: Mapping[str, str],
        sarek: bool,
    ) -> None:
        """Refresh build-dependent controls without reloading the profile."""
        previous_options = self._context_options(self.context)
        self.context = replace(
            self.context,
            environment=environment,
            sarek=sarek,
        )
        current_options = self._context_options(self.context)
        if previous_options != current_options:
            self._rebuild(self.values())

    def _context_options(
        self, context: RendererContext
    ) -> tuple[RendererOption, ...]:
        if not self._display_renderer:
            return ()
        return options_for_renderer(
            self._display_renderer,
            sarek=context.sarek,
            environment=context.environment,
        )

    def _configure_renderer_picker(self, context: RendererContext) -> None:
        self.renderer_picker.blockSignals(True)
        self.renderer_picker.clear()
        if context.renderer:
            label = RENDERER_LABELS.get(context.renderer, context.renderer)
            self.renderer_picker.addItem(
                f"{label} (selected)",
                context.renderer,
            )
        if context.show_other_renderers:
            for renderer, label in RENDERER_LABELS.items():
                if renderer != context.renderer:
                    self.renderer_picker.addItem(label, renderer)
        index = 0 if self.renderer_picker.count() else -1
        self.renderer_picker.setCurrentIndex(index)
        visible = (
            context.show_other_renderers
            and self.renderer_picker.count() > 1
        )
        self.renderer_picker_label.setVisible(visible)
        self.renderer_picker.setVisible(visible)
        self.renderer_picker.blockSignals(False)

    def _renderer_selected(self, _index: int) -> None:
        if self._loading:
            return
        appid = self.context.appid
        if appid and self._display_renderer:
            self._drafts[(appid, self._display_renderer)] = self.values()
        renderer = self.renderer_picker.currentData() or ""
        self._display_renderer = renderer
        key = (appid, renderer)
        values = self._drafts.get(key)
        if values is None:
            values = read_renderer_config(appid, renderer) if appid else {}
        self._rebuild(values)

    def _clear_form(self) -> None:
        while self.form.rowCount():
            self.form.removeRow(0)
        self._controls.clear()
        self._search_rows.clear()
        self._search_groups.clear()

    def _rebuild(self, values: Mapping[str, str]) -> None:
        self._loading = True
        self._clear_form()
        context = self.context
        renderer = self._display_renderer
        if not renderer:
            # No renderer chosen means nothing has been filtered yet, so this
            # is a pass-through rather than a decision to keep the unshowable.
            self.preserved_note.clear()
            self._preserved = dict(values)
            self._loading = False
            return

        options = self._ordered_options(options_for_renderer(
            renderer,
            sarek=context.sarek,
            environment=context.environment,
        ), renderer)
        visible_keys = {option.key for option in options}
        # Settings this panel cannot show are only carried forward when the
        # user has asked to see the wider set. Otherwise they are dropped on
        # the next save: a setting nobody can see is a setting nobody can
        # check, and kept in the renderer's file it would come back the
        # moment its prerequisite is satisfied again.
        self._preserved = {
            key: value for key, value in values.items()
            if key not in visible_keys
        } if context.show_other_renderers else {}
        self._dropped = {} if context.show_other_renderers else {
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
                heading_row = self.form.rowCount()
                self.form.addRow(heading)
                self._search_groups[group] = heading_row
                previous_group = group
            control = self._make_control(option, value)
            label = QLabel(option.label)
            label.setToolTip(option.description)
            control.setToolTip(option.description)
            option_row = self.form.rowCount()
            self.form.addRow(label, control)
            self._controls[option.key] = (option, control)
            searchable = " ".join(
                (option.key, option.label, option.description, group)
            ).casefold()
            self._search_rows.append((option_row, searchable, group))

        self._filter_options(self.search.text())

        count = len(self._preserved)
        dropped = len(self._dropped)
        if count:
            note = (
                f"{count} other saved renderer setting"
                f"{'s' if count != 1 else ''} will be preserved. Check "
                "Warnings for entries WinSteam cannot verify."
            )
        elif dropped:
            names = ", ".join(sorted(self._dropped))
            note = (
                f"{dropped} saved setting{'s' if dropped != 1 else ''} cannot "
                f"be shown here and will be removed when you save: {names}. "
                "Turn on \u201cShow advanced options for other game "
                "renderers\u201d in Settings to see and keep them."
            )
        else:
            note = ""
        self.preserved_note.setText(note)
        self._loading = False

    def _filter_options(self, text: str) -> None:
        query = text.strip().casefold()
        visible_groups = set()
        for row, searchable, group in self._search_rows:
            visible = not query or query in searchable
            self.form.setRowVisible(row, visible)
            if visible:
                visible_groups.add(group)
        for group, row in self._search_groups.items():
            self.form.setRowVisible(row, not query or group in visible_groups)

    # An option's heading follows what reads it, not the first word of its key.
    # dxvk.hud.* share a prefix with the rest of DXVK but are a separate
    # overlay with its own output, and under one "DXVK" heading there is no
    # way to tell the two apart.
    ADAPTER_GROUPS = {
        "dxvk_hud": "DXVK HUD",
        "vkbasalt": "vkBasalt",
        "optiscaler": "OptiScaler",
    }

    @staticmethod
    def _option_group(option: RendererOption) -> str:
        named = RendererCompatibilityPanel.ADAPTER_GROUPS.get(option.adapter)
        if named:
            return named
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

        def order(option: RendererOption) -> tuple[int, int]:
            # The separately grouped adapters sort after the renderer's own
            # settings, so each heading covers one contiguous run of rows.
            named = RendererCompatibilityPanel.ADAPTER_GROUPS
            if option.adapter in named:
                return (100, sorted(named).index(option.adapter))
            return (rank.get(option.key.partition(".")[0], 99), 0)

        return tuple(sorted(options, key=order))

    def _make_control(
        self, option: RendererOption, value: str | None
    ) -> OverrideControl:
        control = OverrideControl(option, value)
        control.changed.connect(self._changed)
        return control

    def _changed(self, *_args: object) -> None:
        if not self._loading:
            if self.context.appid and self._display_renderer:
                self._dirty_profiles.add(
                    (self.context.appid, self._display_renderer)
                )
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
        values = self._profile_values(context.renderer)
        issues = validate_renderer_config(
            values,
            context.renderer,
            sarek=context.sarek,
            environment=context.environment,
        )
        issues.extend(renderer_file_issues(context.appid, context.renderer))
        issues.extend(self._dropped_issues())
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
                external,
                context.renderer,
                sarek=context.sarek,
                environment=context.environment,
            ))
        issues.extend(validate_renderer_environment(
            values, context.renderer, context.environment, external
        ))
        return issues

    def _dropped_issues(self) -> list[ConfigIssue]:
        """Name what saving will remove, rather than removing it quietly.

        Saving drops these, so the one thing that must not also disappear is
        the fact that they were there.
        """
        return [
            ConfigIssue(
                UNKNOWN,
                "Removed on save",
                key,
                f"{key} is saved for this game but the selected renderer, "
                "DXVK build and environment cannot use it, so it is not "
                "shown and will not be passed to the game. Saving removes it. "
                "Turn on \u201cShow advanced options for other game "
                "renderers\u201d in Settings to keep it instead.",
            )
            for key in sorted(self._dropped)
        ]

    def _profile_values(self, renderer: str) -> dict[str, str]:
        if renderer == self._display_renderer:
            return self.values()
        key = (self.context.appid, renderer)
        values = self._drafts.get(key)
        if values is not None:
            return dict(values)
        if self.context.appid:
            return read_renderer_config(self.context.appid, renderer)
        return {}

    def save(self) -> Path | None:
        context = self.context
        if not context.appid or not context.renderer:
            return None
        if self._display_renderer:
            display_key = (context.appid, self._display_renderer)
            self._drafts[display_key] = self.values()
        active_key = (context.appid, context.renderer)
        self._drafts[active_key] = self._profile_values(context.renderer)
        keys = {
            key for key in self._dirty_profiles if key[0] == context.appid
        } | {active_key}
        active_path = None
        for appid, renderer in keys:
            path = write_renderer_config(
                appid, renderer, self._drafts[(appid, renderer)]
            )
            if renderer == context.renderer:
                active_path = path
            self._dirty_profiles.discard((appid, renderer))
        return active_path


class RendererWarningsPanel(QWidget):
    """Compact categorized renderer warnings for the shared Warnings tab."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(0, 0, 0, 0)

    def set_issues(
        self, issues: Sequence[ConfigIssue]
    ) -> dict[tuple[str, str], list[ConfigIssue]]:
        while self.box.count():
            item = self.box.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        groups: dict[tuple[str, str], list[ConfigIssue]] = dict(
            group_by_severity(issues))
        for (severity, category), grouped in groups.items():
            conflict = severity == CONFLICT
            # Severity is spelled out, as the environment panel does: warning
            # and unknown are the same colour in some palettes.
            heading = WrappingLabel(
                f"{'Conflict' if conflict else 'Unrecognised'}: {category}")
            heading.setToolTip("\n\n".join(issue.reason for issue in grouped))
            set_tone(heading, "warning" if conflict else "unknown")
            self.box.addWidget(heading)
            keys = WrappingLabel(
                "\n".join(dict.fromkeys(issue.key for issue in grouped)))
            keys.setToolTip(heading.toolTip())
            self.box.addWidget(keys)
        self.box.addStretch(1)
        return groups
