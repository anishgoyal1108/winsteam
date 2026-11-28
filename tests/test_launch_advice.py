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
            uimode=FakeGpuCombo("desktop"),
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
            patch.object(launcher, "cef_cross_gpu", return_value=False),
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
            uimode=FakeGpuCombo("desktop"),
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

    def test_big_picture_ties_the_game_gpu_as_desktop_mode_does(self):
        # Big Picture follows desktop mode's rules (winsteam-cef.sh), so
        # a game on another GPU is asked about in both, and with no payload.
        def align(mode, **environment):
            window = SimpleNamespace(
                _restart_for_gpu_alignment=False,
                gpu=FakeGpuCombo("card1"),
                uimode=FakeGpuCombo(mode),
            )
            chooser = Mock(return_value="cancel")
            with (
                patch.object(
                    launcher,
                    "read_config",
                    return_value={
                        "WINSTEAM_CEF_MODE": "gpu",
                        "WINSTEAM_CEF_GPU": "0000:01:00.0",
                    },
                ),
                patch.object(launcher, "write_config", Mock()),
                patch.object(launcher, "choose_gpu_alignment", chooser),
                patch.object(gpu, "gpus", return_value=DEVICES),
                patch.object(gpu, "pinned_elsewhere", return_value=False),
                patch.object(launcher, "cef_gpu_usable", return_value=True),
                patch.object(launcher, "cef_cross_gpu", return_value=False),
                patch("winsteam.compat.cef_payload_active",
                      return_value=False),
                patch.dict(os.environ),
            ):
                os.environ.pop("WINSTEAM_CEF_FORCE_GPU", None)
                os.environ.update(environment)
                result = launcher.Launcher.ensure_gpu_alignment(window)
            return result, chooser

        for mode in ("desktop", "bigpicture"):
            with self.subTest(mode=mode):
                result, chooser = align(mode)
                self.assertFalse(result)
                chooser.assert_called_once()

    def test_an_interface_gpu_off_the_display_does_not_tie_the_game_gpu(self):
        # The interface is software-rendered when its GPU is not one the
        # desktop is shown on, so a game on another GPU is no conflict.
        window = SimpleNamespace(
            _restart_for_gpu_alignment=False,
            gpu=FakeGpuCombo("card1"),
            uimode=FakeGpuCombo("desktop"),
        )
        write_config = Mock()
        chooser = Mock()
        crossed = Mock(return_value=True)
        with (
            patch.object(
                launcher,
                "read_config",
                return_value={
                    "WINSTEAM_CEF_MODE": "gpu",
                    "WINSTEAM_CEF_GPU": " 0000:01:00.0 ",
                },
            ),
            patch.object(launcher, "write_config", write_config),
            patch.object(launcher, "choose_gpu_alignment", chooser),
            patch.object(gpu, "gpus", return_value=DEVICES),
            patch.object(launcher, "cef_gpu_usable", return_value=True),
            patch.object(launcher, "cef_cross_gpu", crossed),
        ):
            self.assertTrue(launcher.Launcher.ensure_gpu_alignment(window))

        crossed.assert_called_once_with("0000:01:00.0")
        write_config.assert_not_called()
        chooser.assert_not_called()

    def test_a_default_interface_gpu_off_the_display_ties_nothing_either(self):
        # No interface GPU saved: the launcher picks the first one. The
        # cross-GPU guard used to run on the empty selector before that, so
        # it never fired, and a game on another GPU was asked about although
        # the interface would render in software. The default is still
        # saved: winsteam-game.sh refuses gpu mode without one (exit 4).
        window = SimpleNamespace(
            _restart_for_gpu_alignment=False,
            gpu=FakeGpuCombo("card1"),
            uimode=FakeGpuCombo("desktop"),
        )
        write_config = Mock()
        chooser = Mock(return_value="cancel")
        crossed = Mock(side_effect=lambda selector: selector == "0000:01:00.0")
        with (
            patch.object(launcher, "read_config", return_value={
                "WINSTEAM_CEF_MODE": "gpu", "WINSTEAM_CEF_GPU": ""}),
            patch.object(launcher, "write_config", write_config),
            patch.object(launcher, "choose_gpu_alignment", chooser),
            patch.object(gpu, "gpus", return_value=DEVICES),
            patch.object(gpu, "pinned_elsewhere", return_value=False),
            patch.object(launcher, "cef_gpu_usable", return_value=True),
            patch.object(launcher, "cef_cross_gpu", crossed),
        ):
            self.assertTrue(launcher.Launcher.ensure_gpu_alignment(window))

        crossed.assert_called_once_with("0000:01:00.0")
        write_config.assert_called_once_with(
            {"WINSTEAM_CEF_GPU": "0000:01:00.0"})
        chooser.assert_not_called()
        self.assertIsNone(window.gpu.changed_to)
        self.assertFalse(window._restart_for_gpu_alignment)

    def test_game_gpu_can_replace_interface_gpu_and_request_restart(self):
        window = SimpleNamespace(
            _restart_for_gpu_alignment=False,
            gpu=FakeGpuCombo("card1"),
            uimode=FakeGpuCombo("desktop"),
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
            patch.object(gpu, "pinned_elsewhere", return_value=False),
            patch.object(launcher, "cef_gpu_usable", return_value=True),
            patch.object(launcher, "cef_cross_gpu", return_value=False),
        ):
            self.assertTrue(launcher.Launcher.ensure_gpu_alignment(window))

        write_config.assert_called_once_with(
            {"WINSTEAM_CEF_GPU": "0000:02:00.0"}
        )
        self.assertTrue(window._restart_for_gpu_alignment)

    def test_a_first_interface_gpu_that_cannot_be_saved_stops_the_launch(self):
        window = SimpleNamespace(
            _restart_for_gpu_alignment=False,
            gpu=FakeGpuCombo("card1"),
            uimode=FakeGpuCombo("desktop"),
        )
        choose = Mock()
        with (
            patch.object(launcher, "read_config", return_value={
                "WINSTEAM_CEF_MODE": "gpu", "WINSTEAM_CEF_GPU": ""}),
            patch.object(launcher, "write_config",
                         side_effect=OSError(28, "No space left")),
            patch.object(launcher, "choose_gpu_alignment", choose),
            patch.object(gpu, "gpus", return_value=DEVICES),
            patch.object(launcher, "cef_gpu_usable", return_value=True),
            patch.object(launcher, "cef_cross_gpu", return_value=False),
            patch.object(launcher.QMessageBox, "warning") as warned,
        ):
            self.assertFalse(launcher.Launcher.ensure_gpu_alignment(window))

        self.assertEqual(warned.call_args.args[1], "Could not save settings")
        choose.assert_not_called()

    def test_an_interface_gpu_that_cannot_be_saved_stops_the_launch(self):
        window = SimpleNamespace(
            _restart_for_gpu_alignment=False,
            gpu=FakeGpuCombo("card1"),
            uimode=FakeGpuCombo("desktop"),
        )
        with (
            patch.object(launcher, "read_config", return_value={
                "WINSTEAM_CEF_MODE": "gpu",
                "WINSTEAM_CEF_GPU": "0000:01:00.0"}),
            patch.object(launcher, "write_config",
                         side_effect=OSError(28, "No space left")),
            patch.object(launcher, "choose_gpu_alignment",
                         return_value="use_game_for_interface"),
            patch.object(launcher, "steam_client_running", return_value=True),
            patch.object(gpu, "gpus", return_value=DEVICES),
            patch.object(gpu, "pinned_elsewhere", return_value=False),
            patch.object(launcher, "cef_gpu_usable", return_value=True),
            patch.object(launcher, "cef_cross_gpu", return_value=False),
            patch.object(launcher.QMessageBox, "warning") as warned,
        ):
            self.assertFalse(launcher.Launcher.ensure_gpu_alignment(window))

        self.assertEqual(warned.call_args.args[1], "Could not save settings")
        self.assertFalse(window._restart_for_gpu_alignment)

    def aligned_twice(self, first_answer_cancelled_later):
        """Play once (the game's GPU taken for the interface, the client
        up), then Play again. What the second Play is told to restart."""
        config = {"WINSTEAM_CEF_MODE": "gpu",
                  "WINSTEAM_CEF_GPU": "0000:01:00.0"}
        window = SimpleNamespace(
            _restart_for_gpu_alignment=False,
            gpu=FakeGpuCombo("card1"),
            uimode=FakeGpuCombo("desktop"),
        )
        chooser = Mock(return_value="use_game_for_interface")
        started = []
        window.ensure_gpu_alignment = (
            lambda: launcher.Launcher.ensure_gpu_alignment(window))
        window.current = "220"
        window._not_installed = window._needs_update = False
        window._renderer_resolved = lambda: True
        # The first Play stops at a later question (HDR advice declined).
        window.confirm_hdr_launch = Mock(side_effect=[not first_answer_cancelled_later,
                                              True])
        window.validate_environment_rows = Mock(return_value=[])
        window.compatibility = SimpleNamespace(issues=lambda: [])
        window.save = Mock(return_value=True)

        def launch_now():
            # What _launch does with the flag: it carries it, then clears it.
            started.append(window._restart_for_gpu_alignment)
            window._restart_for_gpu_alignment = False

        window._launch = Mock(side_effect=launch_now)
        with (
            patch.object(launcher, "read_config", side_effect=lambda: dict(config)),
            patch.object(launcher, "write_config", side_effect=config.update),
            patch.object(launcher, "choose_gpu_alignment", chooser),
            patch.object(launcher, "steam_client_running", return_value=True),
            patch.object(gpu, "gpus", return_value=DEVICES),
            patch.object(gpu, "pinned_elsewhere", return_value=False),
            patch.object(launcher, "cef_gpu_usable", return_value=True),
            patch.object(launcher, "cef_cross_gpu", return_value=False),
            patch.object(launcher.QMessageBox, "warning"),
        ):
            launcher.Launcher.launch(window)
            launcher.Launcher.launch(window)
        return config, chooser, started

    def test_a_restart_still_owed_survives_a_cancelled_play(self):
        # The interface GPU was changed for a client that is running; that
        # Play stopped at a later question. The next Play finds the config
        # aligned already and must still restart the client, or the change
        # never reaches it.
        config, chooser, started = self.aligned_twice(True)

        self.assertEqual(config["WINSTEAM_CEF_GPU"], "0000:02:00.0")
        chooser.assert_called_once()
        self.assertEqual(started, [True])

    def test_a_restart_is_asked_for_once_per_change(self):
        # Both Plays went through: the first carried the restart, the
        # second owes none.
        _config, chooser, started = self.aligned_twice(False)

        chooser.assert_called_once()
        self.assertEqual(started, [True, False])

    def test_interface_gpu_can_replace_game_gpu(self):
        window = SimpleNamespace(
            _restart_for_gpu_alignment=False,
            gpu=FakeGpuCombo("card1"),
            uimode=FakeGpuCombo("desktop"),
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
            patch.object(gpu, "pinned_elsewhere", return_value=False),
            patch.object(launcher, "cef_gpu_usable", return_value=True),
            patch.object(launcher, "cef_cross_gpu", return_value=False),
        ):
            self.assertTrue(launcher.Launcher.ensure_gpu_alignment(window))

        self.assertEqual(window.gpu.changed_to, 0)

    def test_the_prompt_is_told_whether_the_overrides_beat_the_game_gpu(self):
        # The launcher asks about the GAME's selector, and passes the
        # answer on as it is: with it the prompt leaves out "Use Game GPU
        # for Steam" (tests/test_gpu_ui.py). Nothing is written when the
        # answer is to cancel.
        for pinned in (True, False):
            with self.subTest(pinned=pinned):
                window = SimpleNamespace(
                    _restart_for_gpu_alignment=False,
                    gpu=FakeGpuCombo("card1"),
                    uimode=FakeGpuCombo("desktop"),
                )
                write_config = Mock()
                chooser = Mock(return_value="cancel")
                asked = Mock(return_value=pinned)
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
                    patch.object(gpu, "pinned_elsewhere", asked),
                    patch.object(launcher, "cef_gpu_usable",
                                 return_value=True),
                    patch.object(launcher, "cef_cross_gpu",
                                 return_value=False),
                ):
                    self.assertFalse(
                        launcher.Launcher.ensure_gpu_alignment(window))

                asked.assert_called_once_with("card1")
                chooser.assert_called_once_with(
                    window,
                    gpu.device_label(DEVICES[0]),
                    gpu.device_label(DEVICES[1]),
                    pinned,
                )
                write_config.assert_not_called()
                self.assertFalse(window._restart_for_gpu_alignment)

    def test_a_game_on_the_interface_gpu_never_asks_about_the_overrides(self):
        # Same device, no prompt: the override files are not even read.
        window = SimpleNamespace(
            _restart_for_gpu_alignment=False,
            gpu=FakeGpuCombo("card0"),
            uimode=FakeGpuCombo("desktop"),
        )
        chooser = Mock()
        asked = Mock(return_value=True)
        with (
            patch.object(
                launcher,
                "read_config",
                return_value={
                    "WINSTEAM_CEF_MODE": "gpu",
                    "WINSTEAM_CEF_GPU": "0000:01:00.0",
                },
            ),
            patch.object(launcher, "write_config", Mock()),
            patch.object(launcher, "choose_gpu_alignment", chooser),
            patch.object(gpu, "gpus", return_value=DEVICES),
            patch.object(gpu, "pinned_elsewhere", asked),
            patch.object(launcher, "cef_gpu_usable", return_value=True),
            patch.object(launcher, "cef_cross_gpu", return_value=False),
        ):
            self.assertTrue(launcher.Launcher.ensure_gpu_alignment(window))

        chooser.assert_not_called()
        asked.assert_not_called()


if __name__ == "__main__":
    unittest.main()
