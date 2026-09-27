"""Public settings API for WinSteam.

The dialog presentation is composed in :mod:`winsteam_settings_dialog`, while
the long-lived configuration and setup helpers remain in
:mod:`winsteam_settings_services`. Re-exporting them here preserves the original
import surface for launchers and third-party callers.
"""
from winsteam_settings_services import (
    CONFIG, GLOBAL_ENV_CHOICES, hid_devices, normalize_prefix_root,
    prefix_registered, read_config, register_prefix, write_config,
)
from winsteam_settings_dialog import SettingsDialog
from winsteam_wizard import SetupWizard

__all__ = [
    "CONFIG",
    "GLOBAL_ENV_CHOICES",
    "SettingsDialog",
    "SetupWizard",
    "hid_devices",
    "normalize_prefix_root",
    "prefix_registered",
    "read_config",
    "register_prefix",
    "write_config",
]
