import importlib.util
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QDialog

import winsteam.gpu as gpu
from winsteam.game_env.validation import EnvEntry
from winsteam.gpu import Gpu


import winsteam_launcher as launcher


DEVICES = [
    Gpu(
        card= "card0",
        vendor= "amd",
        pci_id= "1002:1111",
        pci_slot= "0000:01:00.0",
        boot_vga= False,
        driver= "amdgpu",
    ),
    Gpu(
        card= "card1",
        vendor= "nvidia",
        pci_id= "10de:2222",
        pci_slot= "0000:02:00.0",
        boot_vga= True,
        driver= "nvidia",
    ),
]


class FakeGpuCombo:
    def __init__(self, selected):
        self.selected = selected
        self.changed_to = None

    def currentData(self):
        return self.selected

    def findData(self, selector):
        for index, device in enumerate(DEVICES):
            if selector == device.card:
                return index
        return -1

    def setCurrentIndex(self, index):
        self.changed_to = index


class LaunchAdviceTests(unittest.TestCase):
    def test_game_load_guard_is_active_and_always_cleared(self):
        states = []
        window = SimpleNamespace(_loading_game=False)
        window._load_current = lambda: states.append(window._loading_game)

        launcher.Launcher.load_current(window)

        self.assertEqual(states, [True])
        self.assertFalse(window._loading_game)

    def test_game_load_guard_is_cleared_after_an_error(self):
        window = SimpleNamespace(
            _loading_game=False,
            _load_current=Mock(side_effect=RuntimeError("load failed")),
        )

        with self.assertRaisesRegex(RuntimeError, "load failed"):
            launcher.Launcher.load_current(window)

        self.assertFalse(window._loading_game)

    def test_legacy_renderer_alternatives_do_not_prompt(self):
        window = SimpleNamespace(
            _loading_renderer=False,
            _auto_renderer="d7vk",
            renderer=SimpleNamespace(currentData=lambda: "dxwrapper"),
            renderer_hint=Mock(),
        )

        with patch.object(launcher.QTimer, "singleShot") as schedule:
            launcher.Launcher.renderer_changed(window)

        schedule.assert_not_called()
        window.renderer_hint.assert_called_once_with()
        self.assertFalse(
            launcher.renderer_overrides_detection("d7vk", "dxwrapper")
        )

    def test_renderer_list_contains_only_real_values(self):
        self.assertNotIn("default", {
            label.lower() for _key, label, _description in launcher.RENDERERS
        })
        self.assertNotIn("auto", {
            key.lower() for key, _label, _description in launcher.RENDERERS
        })

    def test_hidden_game_banner_is_not_loaded(self):
        banner = Mock()
        window = SimpleNamespace(banner=banner)

        with patch.object(
            launcher,
            "read_config",
            return_value={"WINSTEAM_SHOW_GAME_BANNER": "0"},
        ):
            launcher.Launcher.show_banner(window, "123")

        banner.setVisible.assert_called_once_with(False)
        banner.clear.assert_called_once_with()

    def test_saved_global_settings_refresh_current_environment_warnings(self):
        window = SimpleNamespace(
            current="123",
            reload_env=Mock(),
            _refresh_environment_panel=Mock(),
        )
        dialog = Mock()
        dialog.exec.return_value = QDialog.DialogCode.Accepted

        with patch.object(launcher, "SettingsDialog", return_value=dialog):
            launcher.Launcher.open_settings(window)

        window.reload_env.assert_called_once_with()
        window._refresh_environment_panel.assert_called_once_with()

    def test_cancelled_global_settings_do_not_refresh_warnings(self):
        window = SimpleNamespace(
            current="123",
            reload_env=Mock(),
            _refresh_environment_panel=Mock(),
        )
        dialog = Mock()
        dialog.exec.return_value = QDialog.DialogCode.Rejected

        with patch.object(launcher, "SettingsDialog", return_value=dialog):
            launcher.Launcher.open_settings(window)

        window.reload_env.assert_not_called()
        window._refresh_environment_panel.assert_not_called()

    def test_effective_environment_includes_global_hdr(self):
        window = SimpleNamespace(
            _environment_entries=lambda: [
                EnvEntry("DXVK_HDR", "1", "global"),
                EnvEntry("MANGOHUD", "1", "global"),
            ]
        )

        effective = launcher.Launcher._effective_env_pairs(window)

        self.assertEqual(effective["DXVK_HDR"], "1")

    def test_per_game_environment_overrides_global_hdr(self):
        window = SimpleNamespace(
            _environment_entries=lambda: [
                EnvEntry("DXVK_HDR", "1", "global"),
                EnvEntry("DXVK_HDR", "0", "game", 0),
            ]
        )

        effective = launcher.Launcher._effective_env_pairs(window)

        self.assertEqual(effective["DXVK_HDR"], "0")

    def test_blank_cef_selector_is_persisted_from_visible_default(self):
        window = SimpleNamespace(
            _restart_for_gpu_alignment=False,
            gpu=FakeGpuCombo("card0"),
        )
        write_config = Mock()
        with (
            patch.object(
                launcher,
                "read_config",
                return_value={"WINSTEAM_CEF_MODE": "gpu", "WINSTEAM_CEF_GPU": ""},
            ),
            patch.object(launcher, "write_config", write_config),
            patch.object(gpu, "gpus", return_value=DEVICES),
            patch.object(launcher, "cef_gpu_usable", return_value=True),
        ):
            self.assertTrue(launcher.Launcher.ensure_gpu_alignment(window))

        write_config.assert_called_once_with(
            {"WINSTEAM_CEF_GPU": "0000:01:00.0"}
        )

    def test_unusable_interface_acceleration_does_not_tie_the_game_gpu(self):
        # On a Proton build the cross-GPU CEF payload does not fit, the
        # interface renders in software whatever the config says, so a game
        # on another GPU is not a conflict: no prompt, no config write.
        window = SimpleNamespace(
            _restart_for_gpu_alignment=False,
            gpu=FakeGpuCombo("card1"),
        )
        write_config = Mock()
        chooser = Mock()
        with (
            patch.object(
                launcher,
                "read_config",
                return_value={
                    "WINSTEAM_CEF_MODE": "gpu",
                    "WINSTEAM_CEF_GPU": "0000:01:00.0",
                },
            ),
            patch.object(launcher, "write_config", write_config),
            patch.object(launcher, "choose_gpu_alignment", chooser),
            patch.object(gpu, "gpus", return_value=DEVICES),
            patch.object(launcher, "cef_gpu_usable", return_value=False),
        ):
            self.assertTrue(launcher.Launcher.ensure_gpu_alignment(window))

        write_config.assert_not_called()
        chooser.assert_not_called()
        self.assertFalse(window._restart_for_gpu_alignment)

    def test_game_gpu_can_replace_interface_gpu_and_request_restart(self):
        window = SimpleNamespace(
            _restart_for_gpu_alignment=False,
            gpu=FakeGpuCombo("card1"),
        )
        write_config = Mock()
        with (
            patch.object(
                launcher,
                "read_config",
                return_value={
                    "WINSTEAM_CEF_MODE": "gpu",
                    "WINSTEAM_CEF_GPU": "0000:01:00.0",
                },
            ),
            patch.object(launcher, "write_config", write_config),
            patch.object(
                launcher,
                "choose_gpu_alignment",
                return_value="use_game_for_interface",
            ),
            patch.object(launcher, "steam_client_running", return_value=True),
            patch.object(gpu, "gpus", return_value=DEVICES),
            patch.object(launcher, "cef_gpu_usable", return_value=True),
        ):
            self.assertTrue(launcher.Launcher.ensure_gpu_alignment(window))

        write_config.assert_called_once_with(
            {"WINSTEAM_CEF_GPU": "0000:02:00.0"}
        )
        self.assertTrue(window._restart_for_gpu_alignment)

    def test_interface_gpu_can_replace_game_gpu(self):
        window = SimpleNamespace(
            _restart_for_gpu_alignment=False,
            gpu=FakeGpuCombo("card1"),
        )
        with (
            patch.object(
                launcher,
                "read_config",
                return_value={
                    "WINSTEAM_CEF_MODE": "gpu",
                    "WINSTEAM_CEF_GPU": "0000:01:00.0",
                },
            ),
            patch.object(
                launcher,
                "choose_gpu_alignment",
                return_value="use_interface_for_game",
            ),
            patch.object(gpu, "gpus", return_value=DEVICES),
            patch.object(launcher, "cef_gpu_usable", return_value=True),
        ):
            self.assertTrue(launcher.Launcher.ensure_gpu_alignment(window))

        self.assertEqual(window.gpu.changed_to, 0)


if __name__ == "__main__":
    unittest.main()
