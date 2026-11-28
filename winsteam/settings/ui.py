"""Composable presentation components for :mod:`winsteam.settings`.

Each class owns one coherent settings section.  The dialog remains responsible
for application services (configuration, downloads, permission review), while
these components own controls, local state, and layout.
"""
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QPalette
from PyQt6.QtWidgets import (
    QComboBox, QFormLayout, QHBoxLayout, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPushButton, QWidget,
)

from winsteam.game_env.catalog import KNOWN_NAMES, MANAGED_GPU_NAMES
from winsteam.game_env.options import (
    ENV_CATEGORY_ORDER, OPTION_BY_PAIR, VALUED_KEYS,
)
from winsteam.game_env.ui import EnvironmentTextEdit
from winsteam.game_env.validation import parse_environment
from winsteam.ui.icons import set_themed_icon
from winsteam.ui.widgets import (
    SettingsSection, WrappingCheckBox, WrappingLabel,
)
from winsteam.ui.theme import (ACCENT_CHOICES, PALETTE_CHOICES, THEME_MODES,
                            theme_preferences)


# The button that installs a Proton build. The launcher's update notice names
# it, so the two cannot drift apart.
SELECT_WINELAND = "Select Wineland version"

SAREK_WARNING = (
    "DXVK Sarek replaces DXVK for GPUs that only support Vulkan 1.1 or 1.2. "
    "It is built from the DXVK async branch, so it SHOULD NOT be used with "
    "games that run anti-cheat, or with multiplayer games in general. You "
    "have been warned.\n\n"
    "It also disables DXVK-NVAPI, which turns off DLSS and Reflex, and it "
    "reads a different set of DXVK variables from the shipped DXVK. Only "
    "turn this on for a game that needs it."
)


class ThemeSection(SettingsSection):
    """Live appearance controls backed by semantic application palettes."""

    changed = pyqtSignal()  # type: ignore[call-arg]

    def __init__(self, config, parent=None):
        super().__init__("Appearance", parent)
        self.add_description(
            "Follow your desktop colors or choose a light or dark palette. "
            "Changes preview immediately and Cancel restores the previous look."
        )
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        # One rule for what a stored value means, shared with the theme
        # engine: falling back per combo to whichever entry happens to be
        # first is a second rule, and the two disagreed about what Cancel
        # should restore.
        stored = theme_preferences(config)
        self.mode = self._combo(THEME_MODES, stored["WINSTEAM_THEME_MODE"])
        self.palette = self._combo(
            PALETTE_CHOICES, stored["WINSTEAM_THEME_PALETTE"]
        )
        self.accent = self._combo(
            ACCENT_CHOICES, stored["WINSTEAM_THEME_ACCENT"]
        )
        form.addRow("Brightness:", self.mode)
        form.addRow("Color palette:", self.palette)
        form.addRow("Accent color:", self.accent)
        self.body.addLayout(form)
        self.high_contrast = WrappingCheckBox(
            "High contrast text, controls, focus outlines, and contours"
        )
        self.high_contrast.setChecked(stored["WINSTEAM_HIGH_CONTRAST"] == "1")
        self.body.addWidget(self.high_contrast)
        self.add_description(
            "Rosé Pine adapts between Dawn and Moon. Catppuccin adapts "
            "between Latte and Mocha.",
            secondary=True,
        )
        self.mode.currentIndexChanged.connect(self.changed)
        self.palette.currentIndexChanged.connect(self.changed)
        self.accent.currentIndexChanged.connect(self.changed)
        self.high_contrast.toggled.connect(self.changed)

    @staticmethod
    def _combo(choices, selected):
        combo = QComboBox()
        for value, label in choices:
            combo.addItem(label, value)
        index = combo.findData(selected)
        combo.setCurrentIndex(max(0, index))
        return combo

    def values(self):
        return {
            "WINSTEAM_THEME_MODE": self.mode.currentData(),
            "WINSTEAM_THEME_PALETTE": self.palette.currentData(),
            "WINSTEAM_THEME_ACCENT": self.accent.currentData(),
            "WINSTEAM_HIGH_CONTRAST": "1" if self.high_contrast.isChecked() else "0",
        }


class InstallationSection(SettingsSection):
    def __init__(self, rows, parent=None):
        super().__init__("Current installation", parent)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        for name, value in rows:
            label = WrappingLabel(str(value), selectable=True)
            form.addRow(name, label)
        self.body.addLayout(form)


class PrefixSection(SettingsSection):
    browseRequested = pyqtSignal()  # type: ignore[call-arg]

    def __init__(self, value, parent=None):
        super().__init__("Wine prefix", parent)
        self.add_description(
            "The prefix holding the Windows Steam client. Change this to use "
            "an install from elsewhere. The client, its library, and its "
            "settings all live inside it."
        )
        row = QHBoxLayout()
        self.edit = QLineEdit(value)
        self.edit.setAccessibleName("Wine prefix location")
        browse = QPushButton("Browse…")
        browse.clicked.connect(self.browseRequested)
        row.addWidget(self.edit, 1)
        row.addWidget(browse)
        self.body.addLayout(row)
        self.note = WrappingLabel("")
        self.body.addWidget(self.note)

    def set_status(self, text, role=QPalette.ColorRole.PlaceholderText):
        self.note.setForegroundRole(role)
        self.note.setText(text)


class ProtonSection(SettingsSection):
    def __init__(self, parent=None):
        super().__init__("Proton build", parent)
        self.combo = QComboBox()
        self.combo.setAccessibleName("Proton build")
        self.body.addWidget(self.combo)
        self.note = WrappingLabel("Reading installed build…", secondary=True)
        self.body.addWidget(self.note)
        self.add_description(
            "Switching builds keeps your wine prefix, games, and Steam "
            "installation. Proton upgrades the prefix in place the next time "
            "it starts. Moving to an older build than the one that created the "
            "prefix is not supported and can fail."
        )


class LibrarySection(SettingsSection):
    addRequested = pyqtSignal()  # type: ignore[call-arg]
    removeRequested = pyqtSignal()  # type: ignore[call-arg]

    def __init__(self, parent=None):
        super().__init__("Steam library folders", parent)
        self.add_description(
            "These folders are symlinked as separate drives under Steam."
        )
        self.list = QListWidget()
        self.list.setAccessibleName("Steam library folders")
        self.list.setMinimumHeight(104)
        self.list.setMaximumHeight(170)
        self.body.addWidget(self.list)

        row = QHBoxLayout()
        add = QPushButton("Add folder…")
        set_themed_icon(add, "plus", 14)
        add.clicked.connect(self.addRequested)
        remove = QPushButton("Remove selected")
        set_themed_icon(remove, "minus", 14)
        remove.clicked.connect(self.removeRequested)
        row.addWidget(add)
        row.addWidget(remove)
        row.addStretch(1)
        self.body.addLayout(row)
        self.note = WrappingLabel("", secondary=True)
        self.body.addWidget(self.note)


class EnvironmentSection(SettingsSection):
    def __init__(
        self,
        choices,
        current,
        allow_custom=False,
        show_unsupported=False,
        parent=None,
    ):
        super().__init__("Environment applied to every game", parent)
        self.add_description(
            "Applied to the whole Steam session. A game's own ENV= value still "
            "wins, so this is a default rather than an override."
        )
        self.allow_custom = WrappingCheckBox(
            "Allow custom environment variables"
        )
        self.allow_custom.setChecked(allow_custom)
        self.body.addWidget(self.allow_custom)
        self.show_unsupported = WrappingCheckBox(
            "Show unsupported environment variables for the current rendering engine"
        )
        self.show_unsupported.setChecked(show_unsupported)
        self.body.addWidget(self.show_unsupported)
        self.boxes = []
        self.value_fields = {}
        self.category_labels = {}
        categorized = {category: [] for category in ENV_CATEGORY_ORDER}
        chosen_values = {}
        for assignment in current:
            key, _, value = assignment.partition("=")
            if key in VALUED_KEYS:
                chosen_values[key] = value
        for pair, blurb in choices:
            option = OPTION_BY_PAIR.get(pair)
            category = option.category if option else "Compatibility"
            categorized.setdefault(category, []).append((pair, blurb))
        for category, category_choices in categorized.items():
            if not category_choices:
                continue
            heading = WrappingLabel(category)
            heading.setObjectName("section")
            self.category_labels[category] = heading
            self.body.addWidget(heading)
            for pair, blurb in category_choices:
                option = OPTION_BY_PAIR.get(pair)
                valued = bool(option and option.value_label)
                key = pair.partition("=")[0]
                label = f"{key}=" if valued else pair
                box = WrappingCheckBox(f"{label}: {blurb}")
                box.setChecked(
                    key in chosen_values if valued else pair in current
                )
                box.setProperty("pair", pair)
                if option and option.detail:
                    box.setToolTip(option.detail)
                if pair == "PROTON_DXVK_SAREK=1":
                    box.toggled.connect(self._warn_about_sarek)
                self.boxes.append(box)
                if not valued:
                    self.body.addWidget(box)
                    continue
                self.body.addWidget(self._valued_row(box, option, chosen_values))
        self.extra_label = WrappingLabel(
            "Additional KEY=VALUE entries, one per line:"
        )
        self.body.addWidget(self.extra_label)
        known = {pair for pair, _blurb in choices}
        extras = [
            pair for pair in current
            if pair not in known and pair.partition("=")[0] not in chosen_values
        ]
        if extras:
            self.allow_custom.setChecked(True)
        self.extra = EnvironmentTextEdit(KNOWN_NAMES | MANAGED_GPU_NAMES)
        self.extra.setPlainText("\n".join(extras))
        self.extra.setAccessibleName("Additional environment variables")
        self.extra.setMaximumHeight(120)
        self.body.addWidget(self.extra)
        self.allow_custom.toggled.connect(self._sync_custom)
        self._sync_custom(self.allow_custom.isChecked())

    def _valued_row(self, box, option, chosen_values):
        """A checkbox plus the field that carries the option's own value.

        values() reads each box's "pair" property, so editing the field
        rewrites that property rather than adding a second source of truth
        the save path would have to know about.
        """
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(box, 1)
        field = QLineEdit(chosen_values.get(option.key, option.value))
        # The stored value is put on the box straight away. Waiting for
        # textChanged would save a pin that was only loaded, never edited,
        # back as the plain switch.
        box.setProperty("pair", f"{option.key}={field.text().strip() or option.value}")
        field.setPlaceholderText(option.value_label)
        field.setToolTip(option.detail)
        field.setMaximumWidth(140)
        field.setAccessibleName(f"{option.key} {option.value_label}")
        field.textChanged.connect(
            lambda text, box=box, option=option: box.setProperty(
                "pair", f"{option.key}={text.strip() or option.value}"
            )
        )
        layout.addWidget(field)
        self.value_fields[option.pair] = field
        return row

    def _custom_lines(self):
        if not self.allow_custom.isChecked():
            return []
        return [line.strip() for line in self.extra.toPlainText().splitlines()
                if line.strip()]

    def rejected_lines(self) -> list[str]:
        """The custom lines a save drops: each holds something that is not a
        KEY=VALUE assignment, such as FOO=a b, which would read back as two
        tokens."""
        return [line for line in self._custom_lines()
                if parse_environment(line, "global").issues]

    def values(self) -> dict[str, str]:
        """The checked switches, then the assignments of every custom line
        that holds nothing else, each pair once."""
        pairs = [box.property("pair") for box in self.boxes if box.isChecked()]
        for line in self._custom_lines():
            parsed = parse_environment(line, "global")
            if not parsed.issues:
                pairs.extend(f"{entry.key}={entry.value}"
                             for entry in parsed.entries)
        return {
            "WINSTEAM_GLOBAL_ENV": " ".join(dict.fromkeys(pairs)),
            "WINSTEAM_ALLOW_CUSTOM_ENV": (
                "1" if self.allow_custom.isChecked() else "0"),
            "WINSTEAM_SHOW_UNSUPPORTED_ENV": (
                "1" if self.show_unsupported.isChecked() else "0"),
        }

    def _warn_about_sarek(self, enabled):
        if enabled:
            QMessageBox.warning(self, "DXVK Sarek", SAREK_WARNING)

    def _sync_custom(self, enabled):
        if not enabled and self.extra.toPlainText().strip():
            # Asked while the entries are still on screen, so the user can
            # see what the tick box is about to throw away.
            if not self._confirm_dropping_custom():
                self.allow_custom.setChecked(True)
                return
            self.extra.clear()
        self.extra_label.setVisible(enabled)
        self.extra.setVisible(enabled)

    def _confirm_dropping_custom(self):
        entries = self.extra.toPlainText().strip()
        answer = QMessageBox.question(
            self,
            "Discard the additional variables?",
            "Turning this off discards these entries:\n\n"
            f"{entries}\n\nDiscard them?",
            QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        return answer == QMessageBox.StandardButton.Discard


class DisplaySection(SettingsSection):
    def __init__(self, config, parent=None):
        super().__init__("Display backend", parent)
        self.wayland = WrappingCheckBox("Use native Wayland (winewayland.drv)")
        self.wayland.setChecked(config.get("WINSTEAM_WAYLAND", "1") == "1")
        self.body.addWidget(self.wayland)
        self.add_description(
            "Turn this off to run the session under XWayland instead.",
            secondary=True,
        )

    def values(self) -> dict[str, str]:
        return {"WINSTEAM_WAYLAND": "1" if self.wayland.isChecked() else "0"}


class GameEditorSection(SettingsSection):
    def __init__(self, config, parent=None):
        super().__init__("Game editor", parent)
        self.show_banner = WrappingCheckBox(
            "Show game artwork above the title"
        )
        self.show_banner.setChecked(
            config.get("WINSTEAM_SHOW_GAME_BANNER", "1") == "1")
        self.body.addWidget(self.show_banner)
        self.show_other_renderers = WrappingCheckBox(
            "Show advanced options for other game renderers"
        )
        self.show_other_renderers.setChecked(
            config.get("WINSTEAM_SHOW_OTHER_RENDERER_OPTIONS", "0") == "1")
        self.body.addWidget(self.show_other_renderers)

    def values(self) -> dict[str, str]:
        return {
            "WINSTEAM_SHOW_GAME_BANNER": (
                "1" if self.show_banner.isChecked() else "0"),
            "WINSTEAM_SHOW_OTHER_RENDERER_OPTIONS": (
                "1" if self.show_other_renderers.isChecked() else "0"),
        }


class GpuAccelerationSection(SettingsSection):
    def __init__(self, devices, enabled, selected, display_card=None,
                 parent=None, unavailable="", cross_gpu=None,
                 frame_limit="120"):
        """`unavailable` is why acceleration cannot take effect in the
        configured Proton build, or empty when it can. The saved preference
        is still shown -- checked or not -- but greyed out, with the reason
        beside it, instead of being offered and silently ignored.

        `cross_gpu` answers, for a selector, how acceleration on that GPU
        relates to the display -- "display" or "sandbox" when it is dropped
        although the build can do it, "bridged" when it is used and its
        frames cross to another GPU, or "" (winsteam.compat
        .cef_cross_gpu_state). The choice stays available: it is a property
        of the selected card, not of the build, and a note says what will
        happen while such a card is selected."""
        super().__init__("Steam interface rendering", parent)
        self.unavailable = unavailable
        # What values() gives back while nothing here can be changed: the
        # preference as stored, including a GPU the picker cannot show and a
        # frame limit written as "off".
        self._stored = {
            "WINSTEAM_CEF_MODE": "gpu" if enabled else "software",
            "WINSTEAM_CEF_GPU": selected,
            "WINSTEAM_CEF_FRAME_LIMIT": frame_limit,
        }
        self._cross_gpu = cross_gpu
        self.acceleration = WrappingCheckBox("GPU acceleration")
        self.acceleration.setChecked(enabled)
        self.body.addWidget(self.acceleration)
        self.unavailable_note = None
        if unavailable:
            self.acceleration.setEnabled(False)
            self.unavailable_note = self.add_description(unavailable)
            self.unavailable_note.setAccessibleName(
                "Why GPU acceleration is unavailable")

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.gpu = QComboBox()
        self.gpu.setAccessibleName("GPU used for Steam interface acceleration")
        for device in devices:
            selector = device.pci_slot or device.pci_id or device.card
            vendor = (device.vendor or "GPU").upper()
            tags = []
            if device.card == display_card:
                tags.append("display")
            if device.boot_vga:
                tags.append("boot")
            suffix = f" ({', '.join(tags)})" if tags else ""
            self.gpu.addItem(
                f"{vendor} ({device.card}, {device.pci_id or selector}){suffix}",
                selector,
            )
        if not devices:
            self.gpu.addItem("No GPU detected", "")
        index = self._selected_index(devices, selected, display_card)
        self._absent = ""
        self._absent_index = -1
        if index < 0 and selected:
            self.gpu.addItem(f"Saved GPU is unavailable ({selected})", "")
            # Remembered rather than resolved: the card may only be unplugged
            # or its driver not loaded, and a save must not throw the choice
            # away just because it cannot be shown right now.
            self._absent = selected
            self._absent_index = self.gpu.count() - 1
            index = self.gpu.count() - 1
        self.gpu.setCurrentIndex(max(index, 0))
        form.addRow("Graphics processor:", self.gpu)
        # The frame limit applied while the interface crosses GPUs
        # (winsteam-cef.sh).
        self.frame_limit = QComboBox()
        self.frame_limit.setAccessibleName(
            "Steam interface frame limit while it crosses GPUs")
        for text, value in self.FRAME_LIMITS:
            self.frame_limit.addItem(text, value)
        chosen = (frame_limit or "120").strip()
        chosen = "0" if chosen == "off" else chosen
        at = self.frame_limit.findData(chosen)
        if at < 0:
            # A value written by hand is kept, not replaced by the default.
            self.frame_limit.addItem(f"{chosen} frames a second", chosen)
            at = self.frame_limit.count() - 1
        self.frame_limit.setCurrentIndex(at)
        form.addRow("Frame limit across GPUs:", self.frame_limit)
        self.body.addLayout(form)
        self.note = self.add_description(
            "When disabled, the Steam interface uses CPU rendering. When "
            "enabled, Steam and its games share the selected GPU. A game set "
            "to another GPU will ask you to align the two choices before it "
            "starts.",
            secondary=True,
        )
        self.cross_note = self.add_description("")
        self.cross_note.setAccessibleName(
            "How GPU acceleration works with this graphics processor")
        self.acceleration.toggled.connect(self._sync_enabled)
        self.gpu.currentIndexChanged.connect(self._sync_cross_note)
        self._sync_enabled(self.acceleration.isChecked())

    def values(self) -> dict[str, str]:
        if self.unavailable:
            return dict(self._stored)
        return {
            "WINSTEAM_CEF_MODE": (
                "gpu" if self.acceleration.isChecked() else "software"),
            "WINSTEAM_CEF_GPU": self.stored_selector(),
            "WINSTEAM_CEF_FRAME_LIMIT": self.frame_limit.currentData(),
        }

    def _sync_enabled(self, enabled):
        self.gpu.setEnabled(enabled and not self.unavailable)
        self.frame_limit.setEnabled(enabled and not self.unavailable)
        self._sync_cross_note()

    FRAME_LIMITS = (("120 frames a second", "120"),
                    ("60 frames a second", "60"),
                    ("No limit", "0"))

    CROSS_NOTES = {
        "display": (
            "Not used with {gpu}: your desktop is shown on another graphics "
            "processor, and accelerating the Steam interface from this one "
            "overloads the desktop compositor. The Steam interface uses CPU "
            "rendering while it is selected, and games keep their own GPU. "
            "Choose the graphics processor marked (display) to use "
            "acceleration."
        ),
        "sandbox": (
            "Not used with {gpu}: Steam's Flatpak overrides pin rendering to "
            "a different graphics processor, so the Steam interface would "
            "not be drawn on this one. The Steam interface uses CPU "
            "rendering while that is so, and games keep their own GPU."
        ),
        # Acceleration is in effect here; the note says what it costs.
        "bridged": (
            "Used, but not natively: your desktop is shown on another "
            "graphics processor than the one drawing the Steam interface, "
            "so every frame is handed over through system memory. This "
            "works and does not disturb the desktop, but the graphics "
            "processor that drives your monitors does more work while the "
            "Steam window is animating; the frame limit below keeps that "
            "down. Choose the graphics processor marked (display) to avoid "
            "it."
        ),
    }

    def _sync_cross_note(self, *_args):
        selector = self.stored_selector()
        reason = ""
        if (self._cross_gpu and not self.unavailable
                and self.acceleration.isChecked() and selector):
            reason = self._cross_gpu(selector) or ""
        text = self.CROSS_NOTES.get(reason, "")
        self.cross_note.setText(text.format(gpu=self.gpu.currentText()))
        self.cross_note.setVisible(bool(text))

    @staticmethod
    def _selected_index(devices, selected, display_card):
        if not selected:
            return 0 if devices else -1
        normalized = selected.strip().lower()
        matches = []
        for index, device in enumerate(devices):
            selectors = {
                device.card.lower(), device.pci_id.lower(),
                device.pci_slot.lower(),
            }
            if normalized in selectors:
                return index
            if normalized == device.vendor.lower():
                matches.append((index, device))
        for index, device in matches:
            if device.card == display_card:
                return index
        return matches[0][0] if matches else -1

    def selector(self):
        return self.gpu.currentData() or ""

    def stored_selector(self):
        """What a save should write: the picked card, or the saved one while
        the picker is still showing it as unavailable."""
        picked = self.selector()
        if picked:
            return picked
        if self._absent and self.gpu.currentIndex() == self._absent_index:
            return self._absent
        return ""


class HidSection(SettingsSection):
    """Which devices Windows gets as raw HID.

    Steam Input devices are the ones the kernel's hid-steam driver handles;
    winsteam.hid marks them, and nothing here names a product: a Steam
    controller the driver does not know yet is an ordinary row, and the
    description says to tick it. They are listed first. While the
    automatic switch is on their rows are shown ticked and locked, because
    that is what a session does with them, and the user's own tick for such
    a row is remembered underneath: switching automatic off brings it back,
    and a save never writes an automatic device into the user's list.
    """

    AUTO_HINT = "Steam Input controller, passed automatically"
    MANUAL_HINT = "Steam Input controller: tick for Steam Input"

    def __init__(self, devices, chosen, parent=None, *, auto=True):
        super().__init__("Controllers (raw HID)", parent)
        self.description = self.add_description(
            "Steam Input needs Windows Steam to read the controller itself. "
            "Controllers handled by the kernel's Steam driver (hid-steam), "
            "such as a Steam Controller on its wireless puck, are passed to "
            "it automatically, so per-game layouts, trackpads and the Steam "
            "button work with nothing ticked here. A Steam controller that "
            "driver does not know yet (a newer model on an older kernel) is "
            "not passed automatically: tick its row. Tick a row also for any "
            "other controller that needs raw HID. Enabling every device can "
            "slow games that enumerate HID hardware during startup. Update a "
            "controller's firmware from the Linux Steam client: Windows Steam "
            "offers the update but cannot finish it."
        )
        self.auto = WrappingCheckBox(
            "Pass Steam Input controllers automatically (recommended)"
        )
        self.auto.setChecked(bool(auto))
        self.body.addWidget(self.auto)
        self.list = QListWidget()
        self.list.setAccessibleName("Raw HID controllers")
        self.list.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        # Steam Input rows first: they are what this section is about, and
        # a list taller than its box shows its last rows only after a
        # scroll (seven rows of eight). The rest keep their order.
        self.devices = sorted(devices, key=lambda dev: not dev.get("steam_input"))
        self._labels = {}
        self._ticked = {}
        for dev in self.devices:
            kinds = f", {','.join(dev.get('kinds') or ())}" if dev.get("kinds") else ""
            vidpid = dev.get("vidpid", "")
            interfaces = dev.get("interfaces", 0)
            label = (f"{vidpid}   {dev.get('name', '')[:44]}   "
                     f"[{interfaces} interface"
                     f"{'s' if interfaces != 1 else ''}{kinds}]")
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, vidpid)
            self.list.addItem(item)
            if dev.get("steam_input"):
                self._labels[self.list.count() - 1] = label
                self._ticked[self.list.count() - 1] = vidpid in chosen
            else:
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(
                    Qt.CheckState.Checked if vidpid in chosen
                    else Qt.CheckState.Unchecked
                )
        self.body.addWidget(self.list)
        self.every = WrappingCheckBox(
            "Enable raw HID for every device (not recommended)"
        )
        self.every.setChecked("1" in chosen)
        self.body.addWidget(self.every)
        known = {dev.get("vidpid", "") for dev in self.devices}
        self.manual = QLineEdit(",".join(sorted(
            value for value in chosen if value != "1" and value not in known
        )))
        self.manual.setPlaceholderText(
            "Extra VID/PID entries, written 0xVVVV/0xPPPP, comma separated"
        )
        self.manual.setAccessibleName("Additional raw HID device IDs")
        self.body.addWidget(self.manual)
        self._locked = None
        self._sync_auto_rows()
        self.auto.toggled.connect(self._sync_auto_rows)

    def _sync_auto_rows(self, *_args):
        """Show the Steam Input rows as a session will treat them."""
        locked = self.auto.isChecked()
        usable = (Qt.ItemFlag.ItemIsEnabled
                  | Qt.ItemFlag.ItemIsUserCheckable)
        for index, label in self._labels.items():
            item = self.list.item(index)
            if self._locked is False:
                # Leaving the manual state: keep what the user ticked.
                self._ticked[index] = (
                    item.checkState() == Qt.CheckState.Checked)
            if locked:
                item.setText(f"{label}   ({self.AUTO_HINT})")
                item.setFlags(item.flags() & ~usable)
                item.setCheckState(Qt.CheckState.Checked)
            else:
                item.setText(f"{label}   ({self.MANUAL_HINT})")
                item.setFlags(item.flags() | usable)
                item.setCheckState(
                    Qt.CheckState.Checked if self._ticked[index]
                    else Qt.CheckState.Unchecked
                )
        self._locked = locked

    def values(self) -> dict[str, str]:
        return {
            "WINSTEAM_HIDRAW": self._hidraw(),
            "WINSTEAM_HIDRAW_AUTO": "1" if self.auto.isChecked() else "0",
        }

    def _hidraw(self) -> str:
        if self.every.isChecked():
            return "1"
        selected = []
        for index in range(self.list.count()):
            item = self.list.item(index)
            if index in self._labels and self._locked:
                ticked = self._ticked[index]
            else:
                ticked = item.checkState() == Qt.CheckState.Checked
            if ticked:
                selected.append(item.data(Qt.ItemDataRole.UserRole))
        selected.extend(
            value.strip() for value in self.manual.text().split(",")
            if value.strip()
        )
        return ",".join(dict.fromkeys(selected))


class MaintenanceSection(SettingsSection):
    logsRequested = pyqtSignal()  # type: ignore[call-arg]
    shortcutsRequested = pyqtSignal()  # type: ignore[call-arg]
    winelandUpdateRequested = pyqtSignal()  # type: ignore[call-arg]
    winsteamUpdateRequested = pyqtSignal()  # type: ignore[call-arg]
    resetRequested = pyqtSignal()  # type: ignore[call-arg]
    backupRequested = pyqtSignal()  # type: ignore[call-arg]
    restoreRequested = pyqtSignal()  # type: ignore[call-arg]
    firstTimeSetupRequested = pyqtSignal()  # type: ignore[call-arg]
    linuxMappingsRequested = pyqtSignal()  # type: ignore[call-arg]

    def __init__(self, parent=None):
        super().__init__("Maintenance", parent)
        first = QHBoxLayout()
        logs = QPushButton("View logs")
        set_themed_icon(logs, "terminal", 14)
        logs.clicked.connect(self.logsRequested)
        shortcuts = QPushButton("Regenerate desktop shortcuts")
        set_themed_icon(shortcuts, "refresh", 14)
        shortcuts.clicked.connect(self.shortcutsRequested)
        wineland = QPushButton(SELECT_WINELAND)
        set_themed_icon(wineland, "download", 14)
        wineland.clicked.connect(self.winelandUpdateRequested)
        first.addWidget(logs)
        first.addWidget(shortcuts)
        first.addWidget(wineland)
        self.body.addLayout(first)

        second = QHBoxLayout()
        winsteam = QPushButton("Check for WinSteam updates")
        set_themed_icon(winsteam, "download", 14)
        winsteam.clicked.connect(self.winsteamUpdateRequested)
        setup = QPushButton("Run first-time setup…")
        set_themed_icon(setup, "refresh", 14)
        setup.clicked.connect(self.firstTimeSetupRequested)
        # The Proton mappings written into the Linux client's config.
        mappings = QPushButton("Remove WinSteam's Proton mappings")
        set_themed_icon(mappings, "minus", 14)
        mappings.setToolTip(
            "WinSteam gives each game it starts a Proton mapping in the Linux "
            "Steam client, so that the Linux client does not switch or remove "
            "its Windows files. This takes back the ones it wrote.")
        mappings.clicked.connect(self.linuxMappingsRequested)
        second.addWidget(winsteam)
        second.addWidget(setup)
        second.addWidget(mappings)
        second.addStretch(1)
        self.body.addLayout(second)

        # Backup and restore sit next to reset: a backup is the thing a user
        # reaches for right before, or instead of, wiping their configuration.
        third = QHBoxLayout()
        backup = QPushButton("Back up WinSteam data…")
        set_themed_icon(backup, "save", 14)
        backup.clicked.connect(self.backupRequested)
        restore = QPushButton("Restore from backup…")
        set_themed_icon(restore, "folder", 14)
        restore.clicked.connect(self.restoreRequested)
        reset = QPushButton("Reset WinSteam…")
        set_themed_icon(reset, "warning", 14, "warning")
        reset.clicked.connect(self.resetRequested)
        third.addWidget(backup)
        third.addWidget(restore)
        third.addWidget(reset)
        third.addStretch(1)
        self.body.addLayout(third)
