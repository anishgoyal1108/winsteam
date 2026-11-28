import ast
import importlib.util
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import get_args
from unittest.mock import patch

import winsteam.renderer.detect as detection

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

import winsteam.renderer.config as c
from winsteam.renderer.config import (
    renderer_config_path,
    supported_renderer_values,
    ConfigRoots,
    write_active_renderer_config,
    read_renderer_config,
    validate_renderer_config,
    validate_renderer_environment,
    write_renderer_config,
)
from winsteam.renderer.options import (
    OPTION_BY_KEY,
    RENDERER_OPTIONS,
    SOURCE_BOOL_KEYS,
    SOURCE_FLOAT_KEYS,
    SOURCE_INT_KEYS,
    SOURCE_TEXT_KEYS,
    SOURCE_TRISTATE_KEYS,
    VKD3D_SOURCE_FLAGS,
    Renderer,
    option_available,
    options_for_renderer,
)
from winsteam.renderer.ui import RendererCompatibilityPanel, RendererContext


import winsteam_renderer as renderer_helper


def legacy_overlay_fixture(root):
    executable = root / "game.exe"
    executable.write_bytes(
        b"MZ" + b"\0" * 58 + (64).to_bytes(4, "little")
        + b"PE\0\0" + (0x14C).to_bytes(2, "little")
    )
    loader = root / "source" / "vulkan-1.dll"
    loader.parent.mkdir()
    loader.write_bytes(b"khronos loader")
    return executable, loader


class RendererConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_each_renderer_has_compatibility_options(self):
        for renderer in (
            "d7vk", "dxwrapper", "d3d8", "d3d9", "opengl", "dxvk", "vkd3d",
        ):
            self.assertTrue(options_for_renderer(renderer), renderer)
        # Native Vulkan has no renderer configuration of its own. Everything
        # the tab can offer belongs to a layer, and a layer's settings only
        # mean anything once its environment switch turns the layer on.
        self.assertEqual(options_for_renderer("vulkan"), ())
        self.assertTrue(options_for_renderer(
            "vulkan", environment={"ENABLE_VKBASALT": "1"}
        ))

    def test_detected_game_executable_exposes_pe_bitness(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable, _loader = legacy_overlay_fixture(root)
            with patch.object(
                detection, "detect", return_value=("d7vk", executable)
            ):
                detected = detection.detected_game_executable("6310")

            self.assertEqual(detected, executable)
            self.assertEqual(renderer_helper.pe_bitness(detected), 32)

    def test_dxwrapper_descriptions_explain_behavior_not_storage(self):
        options = options_for_renderer("dxwrapper")

        self.assertFalse(any(
            "dxwrapper.ini" in option.description
            or option.description.startswith("Writes ")
            for option in options
        ))
        custom_width = next(
            option for option in options
            if option.key == "dxwrapper.Dd7to9.DdrawCustomWidth"
        )
        self.assertIn("resolutions", custom_width.description)
        window_resize = next(
            option for option in options
            if option.key == "dxwrapper.FullScreen.ForceWindowResize"
        )
        self.assertIn("resize", window_resize.description)

    def test_installed_renderer_source_catalog_is_complete(self):
        dxvk_keys = (
            SOURCE_BOOL_KEYS
            | SOURCE_FLOAT_KEYS
            | SOURCE_INT_KEYS
            | SOURCE_TEXT_KEYS
            | SOURCE_TRISTATE_KEYS
        )
        self.assertTrue(dxvk_keys <= set(OPTION_BY_KEY))
        self.assertTrue({
            f"vkd3d.{flag}" for flag in VKD3D_SOURCE_FLAGS
        } <= set(OPTION_BY_KEY))

    def test_renderer_options_are_generic_and_always_visible(self):
        self.assertFalse(any(
            option.key.startswith("winsteam.")
            for option in OPTION_BY_KEY.values()
        ))
        panel = RendererCompatibilityPanel()
        panel.load(RendererContext("1", "d7vk", False, None, {}))

        self.assertEqual(len(panel._controls), len(options_for_renderer("d7vk")))
        self.assertTrue(panel.renderer_picker.isHidden())
        self.assertEqual(panel.values(), {})
        for _option, control in panel._controls.values():
            if hasattr(control.editor, "count"):
                labels = [
                    control.editor.itemText(index)
                    for index in range(control.editor.count())
                ]
                self.assertNotIn("Default", labels)

    def test_advanced_search_filters_options_and_group_headings(self):
        panel = RendererCompatibilityPanel()
        panel.load(RendererContext("search-test", "d7vk", False, None, {}))

        panel.search.setText("front buffer")

        matching_row = next(
            row for row, searchable, _group in panel._search_rows
            if "extra front buffer" in searchable
        )
        hidden_row = next(
            row for row, searchable, _group in panel._search_rows
            if "legacy presentation" in searchable
        )
        self.assertTrue(panel.form.isRowVisible(matching_row))
        self.assertFalse(panel.form.isRowVisible(hidden_row))
        self.assertFalse(panel.form.isRowVisible(panel._search_groups["DXVK"]))
        self.assertEqual(
            len(panel._search_rows), len(options_for_renderer("d7vk"))
        )

    def test_other_renderer_profiles_are_available_only_when_enabled(self):
        panel = RendererCompatibilityPanel()
        panel.load(RendererContext(
            "renderer-profile-test", "d7vk", False, None, {}, True
        ))

        self.assertTrue(panel.renderer_picker.isVisibleTo(panel))
        self.assertEqual(panel.renderer_picker.count(), 8)
        dxwrapper = panel.renderer_picker.findData("dxwrapper")
        panel.renderer_picker.setCurrentIndex(dxwrapper)

        self.assertEqual(panel._display_renderer, "dxwrapper")
        self.assertIn(
            "dxwrapper.Dd7to9.DdrawCustomWidth", panel._controls
        )

    def test_other_renderer_edits_save_to_their_own_profile(self):
        panel = RendererCompatibilityPanel()
        panel.load(RendererContext(
            "profile-save-test", "d7vk", False, None, {}, True
        ))
        panel.renderer_picker.setCurrentIndex(
            panel.renderer_picker.findData("dxwrapper")
        )
        _option, control = panel._controls[
            "dxwrapper.Dd7to9.DdrawCustomWidth"
        ]
        control.enabled.setChecked(True)
        control.editor.setText("2880")

        with patch("winsteam.renderer.ui.write_renderer_config") as write:
            panel.save()

        saved = {
            call.args[1]: call.args[2] for call in write.call_args_list
        }
        self.assertIn("d7vk", saved)
        self.assertEqual(
            saved["dxwrapper"]["dxwrapper.Dd7to9.DdrawCustomWidth"],
            "2880",
        )

    def test_renderer_config_reports_overlapping_caps_and_scalers(self):
        issues = validate_renderer_config({
            "dxvk.maxFrameRate": "60",
            "dxgi.maxFrameRate": "120",
        }, "dxvk")
        self.assertTrue(any(
            issue.category == "Frame limiter conflict" for issue in issues
        ))

        issues = validate_renderer_environment({
            "dxwrapper.Dd7to9.DdrawUseNativeResolution": "True",
        }, "dxwrapper", {"WINE_FULLSCREEN_FSR": "1"})
        self.assertTrue(any(
            issue.category == "Competing resolution scaling"
            for issue in issues
        ))

    def test_renderer_files_are_separate_and_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            write_renderer_config("6310", "d7vk", {
                "ddraw.forceLegacyPresent": "True",
            }, directory)
            write_renderer_config("6310", "dxvk", {
                "dxvk.tearFree": "True",
            }, directory)

            self.assertEqual(read_renderer_config("6310", "d7vk", directory), {
                "ddraw.forceLegacyPresent": "True",
            })
            self.assertEqual(read_renderer_config("6310", "dxvk", directory), {
                "dxvk.tearFree": "True",
            })

    def test_unrecognized_renderer_lines_survive_a_save(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "1" / "dxvk.conf"
            path.parent.mkdir()
            path.write_text("legacy text without equals\ndxvk.tearFree=True\n")

            write_renderer_config(
                "1", "dxvk", {"dxvk.tearFree": "False"}, directory
            )

            self.assertIn("legacy text without equals", path.read_text())

    def test_a_profile_that_cannot_be_read_is_neither_rewritten_nor_removed(self):
        # Read as empty, its hand-kept lines would be lost in the rewrite, and
        # a save with no values would delete the file.
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "1" / "dxvk.conf"
            path.parent.mkdir()
            path.write_text("legacy text without equals\ndxvk.tearFree=True\n")
            before = path.read_bytes()

            for values in ({"dxvk.tearFree": "False"}, {}):
                with self.subTest(values=values):
                    with patch.object(Path, "read_text", side_effect=PermissionError(
                            13, "Permission denied")):
                        with self.assertRaises(PermissionError):
                            write_renderer_config("1", "dxvk", values, directory)
                    self.assertEqual(path.read_bytes(), before)

    def test_a_dxwrapper_profile_that_cannot_be_read_is_neither_replaced_nor_removed(self):
        # The editor reads such a profile as empty, so Play saved the
        # editor's values over it, or deleted both of its files.
        saved = {"dxwrapper.d3d9.EnableVSync": "True", "dxvk.deviceFilter": "RADV"}
        with tempfile.TemporaryDirectory() as directory:
            game = Path(directory) / "1"
            for blocked in ("dxwrapper.ini", "dxwrapper-dxvk.conf"):
                for values in ({"dxwrapper.d3d9.EnableVSync": "False"}, {}):
                    with self.subTest(blocked=blocked, values=values):
                        shutil.rmtree(game, ignore_errors=True)
                        write_renderer_config("1", "dxwrapper", saved, directory)
                        (game / blocked).unlink()
                        (game / blocked).mkdir()
                        kept, = (p for p in game.iterdir() if p.name != blocked)
                        before = kept.read_bytes()

                        with self.assertRaises(IsADirectoryError):
                            write_renderer_config("1", "dxwrapper", values, directory)
                        self.assertTrue((game / blocked).is_dir())
                        self.assertEqual(kept.read_bytes(), before)

    def test_unknown_and_wrong_renderer_options_are_reported(self):
        issues = validate_renderer_config({
            "not.real": "1",
            "dxgi.syncInterval": "1",
        }, "d7vk")

        self.assertEqual(
            {issue.category for issue in issues},
            {"Unknown renderer option", "Renderer mismatch"},
        )

    def test_environment_and_conf_duplicates_are_reported(self):
        issues = validate_renderer_environment(
            {
                "dxgi.maxFrameRate": "60",
                "dxgi.enableHDR": "True",
            },
            "dxvk",
            {
                "DXVK_FRAME_RATE": "60",
                "DXVK_HDR": "1",
            },
        )

        # DXVK_HUD is deliberately absent: the Advanced tab writes that
        # variable itself, so the switch and the tab are one setting rather
        # than two copies of one.
        self.assertEqual(
            {issue.key for issue in issues},
            {"DXVK_FRAME_RATE", "DXVK_HDR"},
        )

    def test_sarek_rejects_missing_d7vk_features(self):
        issues = validate_renderer_config({
            "ddraw.colorKeyMasking": "True",
        }, "d7vk", sarek=True)

        self.assertEqual([issue.category for issue in issues], ["Sarek limitation"])

    def test_sarek_and_standard_source_options_are_filtered(self):
        standard = {
            option.key for option in options_for_renderer(
                "d7vk", sarek=False
            )
        }
        sarek = {
            option.key for option in options_for_renderer(
                "d7vk", sarek=True
            )
        }

        self.assertNotIn("ddraw.forceDCForwarding", standard)
        self.assertIn("ddraw.forceDCForwarding", sarek)
        self.assertIn("d3d9.deviceLossOnFocusLoss", standard)
        self.assertNotIn("d3d9.deviceLossOnFocusLoss", sarek)

    def test_dxvk_activation_merges_existing_game_config(self):
        with tempfile.TemporaryDirectory() as directory:
            config_root = Path(directory) / "config"
            game_root = Path(directory) / "game"
            game_root.mkdir()
            (game_root / "dxvk.conf").write_text("dxvk.hud = fps\n")
            write_renderer_config("6310", "d7vk", {
                "ddraw.forceLegacyPresent": "True",
            }, config_root)

            environment = write_active_renderer_config(
                "6310", "d7vk", ConfigRoots(game=game_root, source=config_root)
            )
            active = Path(environment["DXVK_CONFIG_FILE"])

            self.assertIn("dxvk.hud = fps", active.read_text())
            self.assertIn("ddraw.forceLegacyPresent = True", active.read_text())

    def test_non_dxvk_renderers_adapt_their_config(self):
        with tempfile.TemporaryDirectory() as directory:
            write_renderer_config("1", "vkd3d", {
                "vkd3d.single_queue": "True",
            }, directory)
            write_renderer_config("2", "opengl", {
                "wined3d.csmt": "True",
            }, directory)

            self.assertEqual(
                write_active_renderer_config("1", "vkd3d", ConfigRoots(source=directory)),
                {"VKD3D_CONFIG": "single_queue"},
            )
            self.assertEqual(
                write_active_renderer_config("2", "opengl", ConfigRoots(source=directory)),
                {"WINE_D3D_CONFIG": "csmt=0x1"},
            )

    def test_renderer_prepare_combines_d7vk_and_selected_config(self):
        with tempfile.TemporaryDirectory() as directory:
            write_renderer_config("6310", "d7vk", {
                "ddraw.emulateFrontBuffer": "True",
            }, directory)
            # Both roots, not only the saved one: the active file is written
            # under the wine prefix, and with that root left alone this test
            # wrote renderers/6310/active-dxvk.conf into the real prefix of
            # whoever ran the suite.
            active = Path(directory) / "active"
            with patch(
                "winsteam.renderer.config.config_root",
                return_value=Path(directory),
            ), patch(
                "winsteam.renderer.config.active_config_root",
                return_value=active,
            ), patch.object(
                renderer_helper,
                "detected_game_executable",
                return_value=None,
            ):
                environment = renderer_helper.prepare("6310", "d7vk")

        self.assertEqual(environment["PROTON_D7VK_DDRAW"], "1")
        self.assertEqual(environment["DXVK_CONFIG_FILE"],
                         str(active / "6310" / "active-dxvk.conf"))

    def test_d7vk_keeps_its_managed_vulkan_loader(self):
        # The D7VK overlay composites through Steam's Vulkan layer, which only
        # the real Khronos loader staged as vulkan-1.dll inserts (module 40
        # makes D7VK ask for that name first). So a loader WinSteam staged on
        # an earlier launch is exactly what a D7VK launch needs: it stays,
        # and the session is told to prefer it. An earlier seam removed it
        # here; that seam is gone.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable, _loader = legacy_overlay_fixture(root)
            staged_loader = root / "vulkan-1.dll"
            staged_loader.write_bytes(b"managed loader")
            (root / renderer_helper.MARKER).write_text("managed")
            with (
                # prepare() also activates the game's saved renderer
                # settings: read them from, and write the active file to,
                # this directory instead of the real config and prefix.
                patch(
                    "winsteam.renderer.config.config_root",
                    return_value=root / "saved",
                ),
                patch(
                    "winsteam.renderer.config.active_config_root",
                    return_value=root / "active",
                ),
                patch.object(
                    renderer_helper,
                    "detected_game_executable",
                    return_value=executable,
                ),
                patch.object(
                    renderer_helper,
                    "d7vk_components_present",
                    return_value=True,
                ),
            ):
                environment = renderer_helper.prepare("6310", "d7vk")

            self.assertEqual(environment["PROTON_D7VK_DDRAW"], "1")
            self.assertIn("vulkan-1=n,b", environment["WINEDLLOVERRIDES"])
            self.assertEqual(
                environment["ENABLE_VK_LAYER_VALVE_steam_overlay_1"], "1")
            self.assertEqual(staged_loader.read_bytes(), b"managed loader")
            self.assertTrue((root / renderer_helper.MARKER).exists())

    def test_dxwrapper_uses_only_the_hookable_system_d3d9_backend(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable, _loader = legacy_overlay_fixture(root)
            staged_loader = root / "vulkan-1.dll"
            staged_loader.write_bytes(b"old managed loader")
            (root / renderer_helper.MARKER).write_text("managed")
            with (
                patch(
                    "winsteam.renderer.config.config_root",
                    return_value=root / "saved",
                ),
                patch(
                    "winsteam.renderer.config.active_config_root",
                    return_value=root / "active",
                ),
                patch.object(
                    renderer_helper,
                    "install_dir",
                    return_value=root,
                ),
                patch.object(
                    renderer_helper,
                    "detect",
                    return_value=("d7vk", executable),
                ),
                patch.object(
                    renderer_helper,
                    "detected_game_executable",
                    return_value=executable,
                ),
                patch.object(
                    renderer_helper,
                    "prepare_dxwrapper",
                    return_value="ddraw=n,b;d3d9=n,b",
                ),
                patch.object(
                    renderer_helper,
                    "_wineland",
                    return_value=root / "wineland",
                ),
            ):
                environment = renderer_helper.prepare("6310", "dxwrapper")

            self.assertEqual(
                environment["WINEDLLOVERRIDES"],
                "ddraw=n,b;d3d9=n,b",
            )
            self.assertFalse(staged_loader.exists())
            self.assertFalse((root / renderer_helper.MARKER).exists())

    def test_prepare_merges_existing_vkd3d_flags(self):
        with tempfile.TemporaryDirectory() as directory:
            write_renderer_config("1", "vkd3d", {
                "vkd3d.single_queue": "True",
            }, directory)
            with (
                patch(
                    "winsteam.renderer.config.config_root",
                    return_value=Path(directory),
                ),
                patch.dict(
                    renderer_helper.os.environ,
                    {"WINSTEAM_GLOBAL_ENV": "VKD3D_CONFIG=nodxr"},
                    clear=False,
                ),
            ):
                environment = renderer_helper.prepare("1", "vkd3d")

        self.assertEqual(environment["VKD3D_CONFIG"], "nodxr,single_queue")

    def test_d3d8_exposes_frontend_and_selected_backend_options(self):
        keys = {option.key for option in options_for_renderer("d3d8")}

        self.assertIn("d3d8.batching", keys)
        self.assertIn("d3d9.maxFrameRate", keys)
        self.assertNotIn("dxvk.hud.fps", keys)
        self.assertIn(
            "dxvk.hud.fps",
            {
                option.key for option in options_for_renderer(
                    "d3d8", environment={"DXVK_HUD": "1"}
                )
            },
        )
        self.assertNotIn("d3d9.shaderModel", keys)
        self.assertNotIn("dxgi.enableHDR", keys)

        panel = RendererCompatibilityPanel()
        panel.load(RendererContext("1", "d3d8", False, None, {}))
        first_option, _control = next(iter(panel._controls.values()))
        self.assertTrue(first_option.key.startswith("d3d8."))

    def test_dxvk_low_latency_options_follow_the_effective_environment(self):
        standard = {option.key for option in options_for_renderer("dxvk")}
        low_latency = {
            option.key for option in options_for_renderer(
                "dxvk",
                environment={"PROTON_DXVK_LOWLATENCY": "1"},
            )
        }

        self.assertNotIn("dxvk.framePace", standard)
        self.assertIn("dxvk.framePace", low_latency)
        self.assertIn("dxvk.lowLatencyOffset", low_latency)
        self.assertIn("dxvk.lowLatencyAllowCpuFramesOverlap", low_latency)
        self.assertNotIn("dxvk.enableNvRawAccessChains", low_latency)

        d3d9 = {
            option.key for option in options_for_renderer(
                "d3d9",
                environment={"PROTON_DXVK_LOWLATENCY": "1"},
            )
        }
        self.assertIn("d3d9.ffUbershaderFS", d3d9)
        self.assertIn("d3d9.ffUbershaderVS", d3d9)

        panel = RendererCompatibilityPanel()
        panel.load(RendererContext("1", "dxvk", False, None, {}))
        self.assertNotIn("dxvk.framePace", panel._controls)
        panel.update_environment({"PROTON_DXVK_LOWLATENCY": "1"}, False)
        self.assertIn("dxvk.framePace", panel._controls)

    def test_sarek_only_shares_its_implemented_low_latency_controls(self):
        keys = {
            option.key for option in options_for_renderer(
                "dxvk", sarek=True
            )
        }

        self.assertIn("dxvk.framePace", keys)
        self.assertIn("dxvk.lowLatencyOffset", keys)
        self.assertNotIn("dxvk.lowLatencyAllowCpuFramesOverlap", keys)

    def test_the_low_latency_tuning_controls_are_environment_variables(self):
        """They moved out of the Advanced tab, which is for config files.

        VKD3D_LOW_LATENCY_OFFSET and the LOW_LATENCY_LAYER_ switches are read
        straight from the environment by the fork and the layer; neither has a
        configuration file for the tab to write. They are offered in the
        Environment section instead, with the same prerequisites.
        """
        from winsteam.game_env.options import OPTION_BY_KEY as ENV_OPTION_BY_KEY

        for key in (
            "VKD3D_SWAPCHAIN_LATENCY_FRAMES",
            "VKD3D_SWAPCHAIN_PRESENT_MODE",
            "VKD3D_SWAPCHAIN_IMAGES",
        ):
            with self.subTest(key=key):
                self.assertIn(key, ENV_OPTION_BY_KEY)
                self.assertNotIn(key, OPTION_BY_KEY)

    def test_saved_build_specific_option_warns_when_build_is_disabled(self):
        issues = validate_renderer_config(
            {"dxvk.framePace": "low-latency"}, "dxvk"
        )

        self.assertEqual(
            {issue.category for issue in issues},
            {"Renderer build mismatch"},
        )

        invalid = validate_renderer_config(
            {"dxvk.framePace": "fast"},
            "dxvk",
            environment={"PROTON_DXVK_LOWLATENCY": "1"},
        )
        self.assertEqual(
            {issue.category for issue in invalid},
            {"Invalid renderer value"},
        )

        sarek_vrr = validate_renderer_config(
            {"dxvk.framePace": "low-latency-vrr-144"},
            "dxvk",
            sarek=True,
        )
        self.assertIn(
            "Sarek limitation", {issue.category for issue in sarek_vrr}
        )

    def test_activation_uses_only_options_for_the_selected_build(self):
        with tempfile.TemporaryDirectory() as directory:
            write_renderer_config("1", "dxvk", {
                "dxvk.framePace": "low-latency",
                "dxvk.enableNvRawAccessChains": "True",
            }, directory)
            environment = write_active_renderer_config(
                "1",
                "dxvk",
                ConfigRoots(source=directory),
                selected_environment={"PROTON_DXVK_LOWLATENCY": "1"},
            )

            active = Path(environment["DXVK_CONFIG_FILE"]).read_text()
            self.assertIn("dxvk.framePace = low-latency", active)
            self.assertNotIn("dxvk.enableNvRawAccessChains", active)

    def test_dxwrapper_uses_an_ini_and_keeps_dxvk_config_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            write_renderer_config("1", "dxwrapper", {
                "dxwrapper.Dd7to9.DdrawCustomWidth": "2880",
                "dxvk.deviceFilter": "RADV",
            }, directory)
            path = Path(directory) / "1" / "dxwrapper.ini"

            self.assertIn("[Dd7to9]", path.read_text())
            self.assertEqual(read_renderer_config("1", "dxwrapper", directory), {
                "dxwrapper.Dd7to9.DdrawCustomWidth": "2880",
                "dxvk.deviceFilter": "RADV",
            })
            environment = write_active_renderer_config(
                "1", "dxwrapper", ConfigRoots(source=directory)
            )
            active = Path(environment["DXVK_CONFIG_FILE"])
            self.assertIn("dxvk.deviceFilter = RADV", active.read_text())
            self.assertNotIn("DdrawCustomWidth", active.read_text())

    def test_dxwrapper_resolution_dependencies_are_validated(self):
        issues = validate_renderer_config({
            "dxwrapper.Dd7to9.DdrawCustomWidth": "2880",
            "dxwrapper.Dd7to9.DdrawMaintainAspectRatio": "True",
        }, "dxwrapper")

        self.assertEqual(
            {issue.category for issue in issues},
            {"Incomplete resolution pair", "Missing scaling dependency"},
        )

        self.assertEqual(validate_renderer_config({
            "dxwrapper.Dd7to9.DdrawCustomWidth": "2880",
            "dxwrapper.Dd7to9.DdrawCustomHeight": "2160",
            "dxwrapper.Dd7to9.DdrawLimitDisplayModeCount": "True",
            "dxwrapper.Dd7to9.DdrawOverrideWidth": "3840",
            "dxwrapper.Dd7to9.DdrawOverrideHeight": "2160",
            "dxwrapper.Dd7to9.DdrawMaintainAspectRatio": "True",
        }, "dxwrapper"), [])


if __name__ == "__main__":
    unittest.main()


class NativeConfigAdapterTests(unittest.TestCase):
    """The Advanced tab writes configuration; the Environment section sets variables.

    Every option here now lands in a file or a config string the renderer or
    layer reads for itself. An option that was only ever an environment
    variable had no business being in a tab that calls itself configuration.
    """

    def test_no_renderer_option_is_a_bare_environment_variable(self):
        for option in RENDERER_OPTIONS:
            with self.subTest(key=option.key):
                self.assertNotEqual(option.adapter, "env")
                self.assertIn(".", option.key)

    def test_every_adapter_names_the_variable_that_carries_its_config(self):
        carriers = {
            "dxvk": "DXVK_CONFIG_FILE",
            "dxvk_hud": "DXVK_CONFIG_FILE",
            "dxwrapper": None,
            "vkd3d_flag": "VKD3D_CONFIG",
            "wined3d": "WINE_D3D_CONFIG",
            "vkbasalt": "VKBASALT_CONFIG_FILE",
            "optiscaler": "PROTON_OPTISCALER_CONFIG",
            "vksumi": "VKSUMI_CONFIG_FILE",
        }
        for option in RENDERER_OPTIONS:
            with self.subTest(key=option.key):
                self.assertIn(option.adapter, carriers)

    def test_vkbasalt_settings_need_the_layer_to_be_switched_on(self):
        """The layer is enabled by a variable, and that lives in Environment.

        Writing a vkBasalt.conf for a layer nobody loaded is the same defect
        in the other direction, so the options are gated rather than the
        switch being written from two places.
        """
        for option in RENDERER_OPTIONS:
            if option.adapter != "vkbasalt":
                continue
            with self.subTest(key=option.key):
                self.assertEqual(
                    option.requires_any_environment,
                    frozenset({"ENABLE_VKBASALT"}),
                )

    def test_optiscaler_settings_need_optiscaler_to_be_injected(self):
        for option in RENDERER_OPTIONS:
            if option.adapter != "optiscaler":
                continue
            with self.subTest(key=option.key):
                self.assertEqual(
                    option.requires_any_environment,
                    frozenset({"PROTON_USE_OPTISCALER"}),
                )

    def test_an_optiscaler_key_names_a_section_and_an_option(self):
        for option in RENDERER_OPTIONS:
            if option.adapter != "optiscaler":
                continue
            with self.subTest(key=option.key):
                section, _, name = option.key.removeprefix(
                    "optiscaler."
                ).partition(".")
                self.assertTrue(section)
                self.assertTrue(name)
                self.assertNotIn(".", name)

    def test_the_low_latency_layer_has_no_configuration_file_to_write(self):
        """Checked against the shipped layer, not assumed.

        libVkLayer_KORTHOS_LowLatency.so reads exactly three variables through
        getenv and opens no config file, so there is nothing for the Advanced
        tab to offer and all three belong in the Environment section.
        """
        from winsteam.game_env.options import OPTION_BY_KEY as ENV_OPTION_BY_KEY

        low_latency = {
            key for key in ENV_OPTION_BY_KEY
            if key.startswith("LOW_LATENCY_LAYER")
        }
        self.assertEqual(low_latency, set())
        self.assertFalse(
            [o for o in RENDERER_OPTIONS if o.key.startswith("LOW_LATENCY")]
        )


class UnsupportedNeverReachesTheGameTests(unittest.TestCase):
    """What the editor will not show, the launcher must not pass.

    Both halves matter. Filtering at activation alone leaves a stale file on
    disk that still says the old thing; dropping in the editor alone leaves a
    file written by an earlier version still being handed to the game.
    """

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config = Path(self.directory.name)

    def test_a_sarek_only_setting_is_not_written_without_sarek(self):
        write_renderer_config(
            "9", "dxvk",
            {"dxvk.deviceFilter": "RADV", "dxvk.framePace": "low-latency"},
            self.config,
        )

        without = write_active_renderer_config("9", "dxvk", ConfigRoots(source=self.config))
        text = Path(without["DXVK_CONFIG_FILE"]).read_text()

        self.assertIn("dxvk.deviceFilter = RADV", text)
        self.assertNotIn("framePace", text)

    def test_a_setting_whose_prerequisite_is_absent_is_not_written(self):
        write_renderer_config(
            "9", "vulkan", {"vkbasalt.casSharpness": "0.4"}, self.config,
        )

        without = write_active_renderer_config("9", "vulkan", ConfigRoots(source=self.config))

        self.assertEqual(without, {})

        with_layer = write_active_renderer_config(
            "9", "vulkan", ConfigRoots(source=self.config),
            selected_environment={"ENABLE_VKBASALT": "1"},
        )

        self.assertIn("VKBASALT_CONFIG_FILE", with_layer)

    def test_an_active_file_is_removed_once_nothing_supports_it(self):
        """The file is the thing the game reads, so it cannot outlive the setting.

        Leaving it behind meant a directory that still described a
        configuration the editor had stopped showing, and one hand-set
        DXVK_CONFIG_FILE away from being read again.
        """
        write_renderer_config(
            "9", "vulkan", {"vkbasalt.effects": "cas"}, self.config,
        )
        first = write_active_renderer_config(
            "9", "vulkan", ConfigRoots(source=self.config),
            selected_environment={"ENABLE_VKBASALT": "1"},
        )
        active = Path(first["VKBASALT_CONFIG_FILE"])
        self.assertTrue(active.is_file())

        again = write_active_renderer_config("9", "vulkan", ConfigRoots(source=self.config))

        self.assertEqual(again, {})
        self.assertFalse(active.exists())

    def test_the_editor_and_the_launcher_agree_on_what_is_supported(self):
        """One definition, used by both, so neither can drift from the other."""
        saved = {
            "dxvk.deviceFilter": "RADV",
            "dxvk.framePace": "low-latency",
            "wined3d.csmt": "True",
            "leftover.option": "1",
        }

        self.assertEqual(
            supported_renderer_values(saved, "dxvk"), {"dxvk.deviceFilter": "RADV"},
        )
        self.assertEqual(
            supported_renderer_values(saved, "dxvk", sarek=True),
            {"dxvk.deviceFilter": "RADV", "dxvk.framePace": "low-latency"},
        )

    def test_an_unknown_key_never_becomes_part_of_a_written_file(self):
        write_renderer_config(
            "9", "dxvk",
            {"dxvk.deviceFilter": "RADV", "leftover.option": "1"},
            self.config,
        )

        environment = write_active_renderer_config("9", "dxvk", ConfigRoots(source=self.config))
        text = Path(environment["DXVK_CONFIG_FILE"]).read_text()

        self.assertNotIn("leftover", text)


class OptionAvailableTests(unittest.TestCase):
    """The one rule for whether a renderer option is offered and written.

    Each case turns on one of its four parts with the other three holding,
    so each part has to be there for the answer to come out right.
    """

    def available(self, key, renderer, sarek=False, environment=None):
        return option_available(OPTION_BY_KEY[key], renderer, sarek, environment)

    def test_an_option_of_another_renderer_is_not_available(self):
        self.assertTrue(self.available("ddraw.forceLegacyPresent", "d7vk"))
        self.assertFalse(self.available("ddraw.forceLegacyPresent", "vkd3d"))

    def test_a_sarek_only_option_needs_sarek(self):
        self.assertTrue(OPTION_BY_KEY["d3d11.dcSingleUseMode"].sarek_only)
        self.assertTrue(self.available("d3d11.dcSingleUseMode", "dxvk", sarek=True))
        self.assertFalse(self.available("d3d11.dcSingleUseMode", "dxvk", sarek=False))

    def test_an_option_sarek_does_not_implement_is_not_available_with_sarek(self):
        self.assertTrue(self.available("d3d11.clampNegativeLodBias", "dxvk", sarek=False))
        self.assertFalse(self.available("d3d11.clampNegativeLodBias", "dxvk", sarek=True))

    def test_a_switched_on_variable_can_block_an_option(self):
        key = "d3d9.forceDrawTimeBufferUpload"
        self.assertTrue(self.available(key, "d3d9"))
        self.assertTrue(self.available(key, "d3d9", environment={"PROTON_DXVK_LOWLATENCY": "0"}))
        self.assertFalse(self.available(key, "d3d9", environment={"PROTON_DXVK_LOWLATENCY": "1"}))

    def test_an_option_can_need_a_variable_switched_on(self):
        self.assertFalse(self.available("dxvk.hud.fps", "d3d9"))
        self.assertTrue(self.available("dxvk.hud.fps", "d3d9", environment={"DXVK_HUD": "1"}))

    def test_the_editor_and_activation_keep_the_same_keys(self):
        """options_for_renderer (the editor) and supported_renderer_values
        (activation) answer from option_available alike, for every renderer,
        both DXVK builds and every environment switch an option names."""
        switches = sorted({
            name for option in RENDERER_OPTIONS
            for name in option.requires_any_environment | option.blocked_by_environment
        })
        environments = [None] + [{name: "1"} for name in switches]
        every_key = {option.key: "1" for option in RENDERER_OPTIONS}
        for renderer in get_args(Renderer):
            seen = set()
            for sarek in (False, True):
                for environment in environments:
                    with self.subTest(renderer=renderer, sarek=sarek, environment=environment):
                        offered = {o.key for o in options_for_renderer(renderer, sarek, environment)}
                        kept = set(supported_renderer_values(every_key, renderer, sarek, environment))
                        self.assertEqual(offered, kept)
                        seen |= offered
            with self.subTest(renderer=renderer):
                self.assertTrue(seen, "the table compared nothing for this renderer")


class DxvkHudTests(unittest.TestCase):
    """One output, so there is no precedence left to lose.

    DXVK reads DXVK_HUD in place of any dxvk.hud line in a configuration file,
    and both accept the same syntax. So the Advanced tab writes the variable
    rather than the file: WinSteam appends its value after the game's own
    environment, overriding the plain DXVK_HUD=1 the switch sets, and only
    when the user actually chose something.
    """

    ON = {"DXVK_HUD": "1"}

    def test_every_hud_key_the_config_module_names_is_an_option(self):
        # A filter that names a key no option has never matches anything,
        # and hides that the option it was meant for is gone.
        tree = ast.parse(Path(c.__file__).read_text())
        named = {node.value for node in ast.walk(tree)
                 if isinstance(node, ast.Constant)
                 and isinstance(node.value, str)
                 and node.value.startswith("dxvk.hud.")
                 and node.value != "dxvk.hud."}
        self.assertEqual(sorted(named - set(OPTION_BY_KEY)), [])

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config = Path(self.directory.name)

    def _activate(self, appid, values, environment=ON):
        write_renderer_config(appid, "dxvk", values, self.config)
        return write_active_renderer_config(
            appid, "dxvk", ConfigRoots(source=self.config),
            selected_environment=environment,
        )

    def test_the_switch_is_offered_in_the_environment_section(self):
        from winsteam.game_env.options import OPTION_BY_KEY as ENV_OPTION_BY_KEY

        option = ENV_OPTION_BY_KEY["DXVK_HUD"]
        self.assertEqual(option.value, "1")
        self.assertIn("comma-separated values", option.detail)

    def test_an_untouched_tab_leaves_the_switch_to_mean_what_dxvk_says(self):
        """DXVK_HUD=1 is devinfo and fps, so there is nothing to override."""
        self.assertEqual(self._activate("1", {}), {})

    def test_chosen_elements_become_the_value_of_the_variable(self):
        self.assertEqual(
            self._activate("2", {
                "dxvk.hud.devinfo": "True", "dxvk.hud.gpuload": "True",
            }),
            {"DXVK_HUD": "devinfo,gpuload"},
        )

    def test_scale_and_opacity_ride_along_as_key_value_members(self):
        self.assertEqual(
            self._activate("3", {
                "dxvk.hud.fps": "True",
                "dxvk.hud.scale": "1.5",
                "dxvk.hud.opacity": "0.8",
            }),
            {"DXVK_HUD": "fps,scale=1.5,opacity=0.8"},
        )

    def test_a_setting_with_no_elements_keeps_the_default_pair(self):
        """Opacity alone would otherwise draw an overlay with nothing on it."""
        self.assertEqual(
            self._activate("4", {"dxvk.hud.opacity": "0.8"}),
            {"DXVK_HUD": "1,opacity=0.8"},
        )

    def test_nothing_is_written_while_the_switch_is_off(self):
        """The elements are gated on the switch, so they cannot apply alone."""
        self.assertEqual(
            self._activate("5", {"dxvk.hud.fps": "True"}, environment={}), {},
        )

    def test_the_elements_only_appear_once_the_switch_is_on(self):
        hidden = {
            option.key for option in options_for_renderer("dxvk")
            if option.key.startswith("dxvk.hud.")
        }
        shown = {
            option.key for option in options_for_renderer(
                "dxvk", environment=self.ON
            )
            if option.key.startswith("dxvk.hud.")
        }

        self.assertEqual(hidden, set())
        self.assertTrue(shown)

    def test_no_hud_line_is_ever_written_into_the_config_file(self):
        environment = self._activate("6", {
            "dxvk.hud.fps": "True", "dxgi.syncInterval": "1",
        })
        written = Path(environment["DXVK_CONFIG_FILE"]).read_text()

        self.assertNotIn("dxvk.hud", written)
        self.assertEqual(environment["DXVK_HUD"], "fps")

    def test_the_element_names_are_the_ones_dxvk_documents(self):
        """Read off the upstream README for the installed version, not guessed."""
        documented = {
            "devinfo", "fps", "frametimes", "submissions", "drawcalls",
            "pipelines", "descriptors", "memory", "allocations", "gpuload",
            "version", "api", "cs", "compiler", "samplers", "swvp",
            "scale", "opacity",
        }
        offered = {
            option.key.removeprefix("dxvk.hud.")
            for option in RENDERER_OPTIONS
            if option.adapter == "dxvk_hud"
        }

        self.assertEqual(offered, documented)

    def test_the_two_direct3d_9_only_elements_are_scoped_to_it(self):
        for key in ("dxvk.hud.samplers", "dxvk.hud.swvp"):
            with self.subTest(key=key):
                self.assertNotIn("dxvk", OPTION_BY_KEY[key].renderers)
                self.assertIn("d3d9", OPTION_BY_KEY[key].renderers)


class LegacyHudStringTests(unittest.TestCase):
    """The old free-text dxvk.hud box and the new checkboxes were one setting.

    Both wrote the key dxvk.hud, and DXVK's parser uses insert_or_assign, so a
    file holding both kept only the last line. Whichever control the user
    reached for second silently erased the other. The text box is gone and
    what it saved is migrated into the checkboxes on read.
    """

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config = Path(self.directory.name)

    def _saved(self, appid, line):
        path = renderer_config_path(appid, "dxvk", self.config)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"dxvk.hud = {line}\n")
        return read_renderer_config(appid, "dxvk", self.config)

    def test_the_free_text_option_is_no_longer_offered(self):
        self.assertNotIn("dxvk.hud", OPTION_BY_KEY)
        self.assertIn("dxvk.hud.fps", OPTION_BY_KEY)

    def test_only_one_control_writes_the_hud_key(self):
        writers = {
            option.key for option in RENDERER_OPTIONS
            if option.key == "dxvk.hud" or option.adapter == "dxvk_hud"
        }
        self.assertNotIn("dxvk.hud", writers)

    def test_a_saved_element_list_becomes_the_matching_checkboxes(self):
        values = self._saved("1", "devinfo,memory,scale=1.5")

        self.assertEqual(values, {
            "dxvk.hud.devinfo": "True",
            "dxvk.hud.memory": "True",
            "dxvk.hud.scale": "1.5",
        })

    def test_the_shorthand_expands_the_way_dxvk_expands_it(self):
        """DXVK_HUD=1 inserts devinfo and fps, so the migration does too."""
        self.assertEqual(self._saved("2", "1"), {
            "dxvk.hud.devinfo": "True",
            "dxvk.hud.fps": "True",
        })

    def test_full_turns_on_every_element(self):
        values = self._saved("3", "full")
        elements = {
            option.key for option in RENDERER_OPTIONS
            if option.adapter == "dxvk_hud" and option.kind == "bool"
        }

        self.assertEqual(set(values), elements)

    def test_an_unrecognised_element_is_dropped_rather_than_invented(self):
        self.assertEqual(
            self._saved("4", "fps,notathing"), {"dxvk.hud.fps": "True"},
        )

    def test_a_migrated_file_becomes_the_variable_the_new_design_writes(self):
        self._saved("5", "devinfo,fps")

        environment = write_active_renderer_config(
            "5", "dxvk", ConfigRoots(source=self.config),
            selected_environment={"DXVK_HUD": "1"},
        )

        # The order the user saved is kept, because it is the order DXVK
        # draws the elements in.
        self.assertEqual(environment["DXVK_HUD"], "devinfo,fps")

    def test_a_file_without_a_hud_line_is_untouched(self):
        path = renderer_config_path("6", "dxvk", self.config)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("dxgi.syncInterval = 1\n")

        self.assertEqual(
            read_renderer_config("6", "dxvk", self.config),
            {"dxgi.syncInterval": "1"},
        )


class ActiveConfigReachabilityTests(unittest.TestCase):
    """The game has to be able to open what the launcher wrote.

    The launcher runs on the host and the game runs inside the Steam Flatpak.
    Reading a written file back from inside the sandbox showed that ~/.config
    is not on its filesystem list, so a DXVK_CONFIG_FILE or VKBASALT_CONFIG_FILE
    pointing at the saved-settings directory named a path the game could not
    open, and both renderers fell back to their defaults in silence. The prefix
    root is granted to the sandbox, so the active files belong under it.
    """

    def test_the_active_file_does_not_live_beside_the_saved_settings(self):
        self.assertNotEqual(
            c.active_config_root().resolve(), c.config_root().resolve()
        )

    def test_the_active_file_lives_under_the_prefix_root(self):
        from winsteam.env import env

        self.assertEqual(
            c.active_config_root(), Path(env.prefix_root) / "renderers"
        )

    def test_an_explicit_root_still_keeps_everything_together(self):
        """A caller asking for a self-contained tree gets one."""
        with tempfile.TemporaryDirectory() as tmp:
            c.write_renderer_config("7", "dxvk", {"dxgi.syncInterval": "1"}, tmp)
            env = c.write_active_renderer_config("7", "dxvk", c.ConfigRoots(source=tmp))

            self.assertTrue(
                env["DXVK_CONFIG_FILE"].startswith(tmp), env["DXVK_CONFIG_FILE"]
            )

    def test_a_stale_file_at_the_old_location_is_removed(self):
        with tempfile.TemporaryDirectory() as saved, \
                tempfile.TemporaryDirectory() as active:
            stale = c.renderer_config_path("7", "active-dxvk", saved)
            stale.parent.mkdir(parents=True, exist_ok=True)
            stale.write_text("dxgi.syncInterval = 9\n")
            c.write_renderer_config("7", "dxvk", {"dxgi.syncInterval": "1"}, saved)

            c.write_active_renderer_config(
                "7", "dxvk", c.ConfigRoots(source=saved, active=active)
            )

            self.assertFalse(stale.exists())
