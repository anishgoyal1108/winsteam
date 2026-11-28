"""The composed WinSteam settings dialog.

Operational actions live in :mod:`winsteam.settings.services`. This module
assembles small section components and owns the current save workflow.
"""
from PyQt6.QtCore import QProcess, QTimer
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox

import winsteam.compat as compat_mod
from winsteam import tools_library
from winsteam.env import config_path, env
from winsteam.gpu import display_gpu, gpus
from winsteam.settings.services import (
    GLOBAL_ENV_CHOICES, SettingsActions as SettingsActionsBase,
    config_not_saved, hid_devices, read_config, write_config,
)
from winsteam.settings.ui import (
    DisplaySection, EnvironmentSection, GameEditorSection,
    GpuAccelerationSection, HidSection, InstallationSection, LibrarySection,
    MaintenanceSection, PrefixSection, ProtonSection, ThemeSection,
)
from winsteam.ui.theme import apply_app_theme, theme_preferences
from winsteam.ui import (
    WrappingLabel, apply_screen_aware_size, configure_text_wrapping,
    setup_settings_window,
)


class SettingsDialog(SettingsActionsBase):
    """Application settings assembled from independent presentation sections."""

    def __init__(self, parent=None):
        QDialog.__init__(self, parent)
        setup_settings_window(self)
        self.setWindowTitle("WinSteam Settings")
        cfg = read_config()
        self._original_theme = theme_preferences(cfg)

        tag = env.installed_tag() or "not installed"
        client = "installed" if any(
            (env.steam_dir / name).is_file()
            for name in ("steam.exe", "Steam.exe")
        ) else "not installed"
        self.installation_section = InstallationSection([
            ("Proton build:", tag),
            ("Compat tool:", env.tool or "not installed"),
            ("Steam library:", env.steam_root or "not found"),
            ("Windows Steam:", client),
            ("Linux Steam's tools:", tools_library.summary(
                env.tools_library_dir, env.library_roots)
             if env.steam_root else "no Steam installation"),
        ])
        self.content_layout.addWidget(self.installation_section)

        self.theme_section = ThemeSection(cfg)
        self.theme_section.changed.connect(self._preview_theme)
        self.content_layout.addWidget(self.theme_section)

        self.prefix_section = PrefixSection(cfg.get(
            "WINSTEAM_PREFIX_ROOT", str(env.prefix_root)
        ))
        self.prefix_edit = self.prefix_section.edit
        self.prefix_note = self.prefix_section.note
        self.prefix_section.browseRequested.connect(self.browse_prefix)
        self.prefix_edit.textChanged.connect(self.check_prefix)
        self.prefix_edit.textChanged.connect(self._prefix_changed)
        self.content_layout.addWidget(self.prefix_section)

        self.proton_section = ProtonSection()
        self.proton_combo = self.proton_section.combo
        self.proton_note = self.proton_section.note
        self.content_layout.addWidget(self.proton_section)

        self.library_section = LibrarySection()
        self.lib_list = self.library_section.list
        self.lib_note = self.library_section.note
        self.library_section.addRequested.connect(self.add_library)
        self.library_section.removeRequested.connect(self.remove_library)
        self.content_layout.addWidget(self.library_section)
        self.load_libraries()
        self._start_proton_build_load()

        current = cfg.get("WINSTEAM_GLOBAL_ENV", "").split()
        self.environment_section = EnvironmentSection(
            GLOBAL_ENV_CHOICES,
            current,
            cfg.get("WINSTEAM_ALLOW_CUSTOM_ENV", "0") == "1",
            cfg.get("WINSTEAM_SHOW_UNSUPPORTED_ENV", "0") == "1",
        )
        self.env_boxes = self.environment_section.boxes
        self.env_extra = self.environment_section.extra
        self.allow_custom_env = self.environment_section.allow_custom
        self.show_unsupported_env = self.environment_section.show_unsupported
        self.content_layout.addWidget(self.environment_section)

        self.display_section = DisplaySection(
            cfg.get("WINSTEAM_WAYLAND", "1") == "1"
        )
        self.wayland = self.display_section.wayland
        self.content_layout.addWidget(self.display_section)

        self.game_editor_section = GameEditorSection(
            cfg.get("WINSTEAM_SHOW_GAME_BANNER", "1") == "1",
            cfg.get("WINSTEAM_SHOW_OTHER_RENDERER_OPTIONS", "0") == "1",
        )
        self.content_layout.addWidget(self.game_editor_section)

        gpu_rows = gpus()
        display = display_gpu()
        cef_mode = cfg.get("WINSTEAM_CEF_MODE", "software")
        # GPU acceleration needs a build that can present across GPUs: a
        # current one, whose own winewayland does it, or an older one with
        # the optional cross-GPU CEF payload, which does not fit every build.
        # Where neither holds the client UI renders in software whatever is
        # saved here, so say that rather than offer a switch that does
        # nothing. The saved preference is kept for a build that can.
        cef_unavailable = ""
        if not compat_mod.cef_gpu_usable():
            cef_unavailable = (
                "Unavailable with this Proton build "
                f"({env.installed_tag() or env.tool or 'none installed'}): "
                "it cannot show a GPU-rendered Steam interface on its own, "
                "and WinSteam's cross-GPU rendering patch was not built for "
                "it, so the Steam interface uses CPU rendering. Games are not "
                "affected. Your saved choice is kept and applies again on a "
                "build that supports it."
            )
        self.gpu_section = GpuAccelerationSection(
            gpu_rows,
            enabled=cef_mode == "gpu",
            selected=cfg.get("WINSTEAM_CEF_GPU", ""),
            display_card=display.card if display else None,
            unavailable=cef_unavailable,
            cross_gpu=compat_mod.cef_cross_gpu_state,
            frame_limit=cfg.get("WINSTEAM_CEF_FRAME_LIMIT", "120"),
        )
        self.content_layout.addWidget(self.gpu_section)

        chosen = {
            value.strip()
            for value in cfg.get("WINSTEAM_HIDRAW", "").split(",")
            if value.strip()
        }
        self.hid_section = HidSection(
            hid_devices(), chosen,
            auto=cfg.get("WINSTEAM_HIDRAW_AUTO", "1") != "0",
        )
        self.hid_list = self.hid_section.list
        self.hid_every = self.hid_section.every
        self.hid_manual = self.hid_section.manual
        self.content_layout.addWidget(self.hid_section)

        self.maintenance_section = MaintenanceSection()
        self.maintenance_section.logsRequested.connect(self.open_logs)
        self.maintenance_section.shortcutsRequested.connect(self.regen_shortcuts)
        self.maintenance_section.linuxMappingsRequested.connect(
            self.remove_linux_mappings)
        self.maintenance_section.winelandUpdateRequested.connect(
            self.select_wineland
        )
        self.maintenance_section.winsteamUpdateRequested.connect(
            self.check_winsteam
        )
        self.maintenance_section.resetRequested.connect(self.reset_winsteam)
        self.maintenance_section.backupRequested.connect(self.backup_winsteam)
        self.maintenance_section.restoreRequested.connect(self.restore_winsteam)
        self.maintenance_section.firstTimeSetupRequested.connect(
            self.run_first_time_setup)
        self.content_layout.addWidget(self.maintenance_section)

        self.content_layout.addWidget(WrappingLabel(
            "Changes apply when the Steam session starts. If the client is "
            "already running, close it and launch again to use the new values.",
            secondary=True,
        ))
        self.content_layout.addStretch(1)
        self.buttons.accepted.connect(self.save)
        self.buttons.rejected.connect(self.reject)
        self.check_prefix()

    def _start_proton_build_load(self):
        """Read releases without blocking Qt's event loop."""
        script = env.home / "winsteam-update.sh"
        if not script.is_file():
            self._populate_proton_builds([])
            return
        self._proton_process = QProcess(self)
        self._proton_process.setProgram("sh")
        self._proton_process.setArguments([str(script), "list", "--plain"])
        self._proton_timeout = QTimer(self)
        self._proton_timeout.setSingleShot(True)
        self._proton_timeout.setInterval(30000)
        # An unreachable network must not leave the build list empty forever.
        self._proton_timeout.timeout.connect(self._proton_build_load_timed_out)
        self._proton_timeout.start()
        self._proton_process.finished.connect(self._proton_build_load_finished)
        self._proton_process.errorOccurred.connect(
            lambda _error: self._populate_proton_builds([])
            if self.proton_combo.count() == 0 else None
        )
        self._proton_process.start()

    def _proton_build_load_timed_out(self):
        process = getattr(self, "_proton_process", None)
        if process is not None:
            process.kill()
        if self.proton_combo.count() == 0:
            self._populate_proton_builds([])

    def _proton_build_load_finished(self, _code, _status):
        timer = getattr(self, "_proton_timeout", None)
        if timer is not None:
            timer.stop()
        output = bytes(self._proton_process.readAllStandardOutput()).decode(
            "utf-8", "replace"
        )
        self._populate_proton_builds(
            [line.strip() for line in output.splitlines() if line.strip()]
        )

    def _populate_proton_builds(self, releases):
        in_use = env.installed_tag()
        local = self.local_tags()
        # Every entry is whitelisted -- a build gets listed at all only after
        # being measured against the bundled patch payload -- so nothing here
        # needs a compatibility verdict next to its name.
        self.proton_combo.clear()
        if in_use:
            self.proton_combo.addItem(f"{in_use}   (in use)", in_use)
        self.proton_note.setText(
            "Switching build downloads it and re-applies the patches."
            if in_use else "No compatibility tool is installed yet."
        )
        for tag in releases:
            if tag == in_use:
                continue
            suffix = "   (installed)" if tag in local else ""
            self.proton_combo.addItem(tag + suffix, tag)
        if not in_use and self.proton_combo.count():
            self.proton_combo.setCurrentIndex(0)
        self._proton_start = self.proton_combo.currentData() or ""

    def showEvent(self, event):
        configure_text_wrapping(self.content)
        apply_screen_aware_size(self)
        super().showEvent(event)

    def _preview_theme(self):
        apply_app_theme(QApplication.instance(), self.theme_section.values())

    def reject(self):
        apply_app_theme(QApplication.instance(), self._original_theme)
        super().reject()

    def save(self):
        """Validate the current choices, then atomically write the config."""
        pairs = [
            box.property("pair") for box in self.env_boxes if box.isChecked()
        ]
        if self.allow_custom_env.isChecked():
            lines = [line.strip()
                     for line in self.env_extra.toPlainText().splitlines()
                     if line.strip()]
            # Only assignments can be stored, and a line that is not one is
            # said out loud rather than disappearing between the editor and
            # the file.
            unusable = [line for line in lines if "=" not in line]
            if unusable:
                QMessageBox.warning(
                    self,
                    "Some entries are not assignments",
                    "These lines are not KEY=VALUE assignments, so they "
                    "cannot be saved and will be dropped:\n\n"
                    + "\n".join(unusable[:8]),
                )
            pairs.extend(line for line in lines if "=" in line)

        acceleration = self.gpu_section.acceleration.isChecked()
        cef_gpu = self.gpu_section.stored_selector()
        frame_limit = self.gpu_section.frame_limit.currentData()
        if self.gpu_section.unavailable:
            # Nothing here could be changed, so nothing here is rewritten:
            # the preference on disk survives untouched, including a GPU the
            # greyed-out picker could not show.
            saved = read_config()
            acceleration = saved.get("WINSTEAM_CEF_MODE", "software") == "gpu"
            cef_gpu = saved.get("WINSTEAM_CEF_GPU", "")
            frame_limit = saved.get("WINSTEAM_CEF_FRAME_LIMIT", "120")
        elif acceleration and not cef_gpu:
            QMessageBox.warning(
                self,
                "Choose a Steam interface GPU",
                "GPU acceleration needs a graphics processor. Choose one for "
                "the Steam interface, or turn off GPU acceleration.",
            )
            return
        updates = {
            "WINSTEAM_LIBRARIES": self.collect_libraries(),
            "WINSTEAM_GLOBAL_ENV": " ".join(dict.fromkeys(pairs)),
            "WINSTEAM_ALLOW_CUSTOM_ENV": (
                "1" if self.allow_custom_env.isChecked() else "0"
            ),
            "WINSTEAM_SHOW_UNSUPPORTED_ENV": (
                "1" if self.show_unsupported_env.isChecked() else "0"
            ),
            "WINSTEAM_SHOW_GAME_BANNER": (
                "1"
                if self.game_editor_section.show_banner.isChecked()
                else "0"
            ),
            "WINSTEAM_SHOW_OTHER_RENDERER_OPTIONS": (
                "1"
                if self.game_editor_section.show_other_renderers.isChecked()
                else "0"
            ),
            "WINSTEAM_WAYLAND": "1" if self.wayland.isChecked() else "0",
            "WINSTEAM_HIDRAW": self.hid_section.value(),
            "WINSTEAM_HIDRAW_AUTO": self.hid_section.auto_value(),
            "WINSTEAM_CEF_MODE": "gpu" if acceleration else "software",
            "WINSTEAM_CEF_GPU": cef_gpu,
            "WINSTEAM_CEF_FRAME_LIMIT": frame_limit,
        }
        updates.update(self.theme_section.values())
        prefix = self.prefix_edit.text().strip()
        if prefix:
            updates["WINSTEAM_PREFIX_ROOT"] = prefix

        if not self.review_critical_changes(updates):
            return
        try:
            write_config(updates)
        except (OSError, ValueError) as error:
            config_not_saved(self, error)
            return
        self._original_theme = theme_preferences(updates)
        kept = self.apply_proton_choice()
        QMessageBox.information(
            self,
            "Settings Saved",
            "Settings were written to\n"
            + str(config_path())
            + "\n\nThey apply to the next Steam session."
            + (f" {kept}" if kept else ""),
        )
        self.accept()
