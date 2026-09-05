import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from winsteam_renderer_config import (
    activation_environment,
    read_renderer_config,
    validate_renderer_config,
    validate_renderer_environment,
    write_renderer_config,
)
from winsteam_renderer_options import (
    OPTION_BY_KEY,
    SOURCE_BOOL_KEYS,
    SOURCE_FLOAT_KEYS,
    SOURCE_INT_KEYS,
    SOURCE_TEXT_KEYS,
    SOURCE_TRISTATE_KEYS,
    VKD3D_SOURCE_FLAGS,
    options_for_renderer,
)
from winsteam_renderer_ui import RendererCompatibilityPanel, RendererContext


RENDERER_SPEC = importlib.util.spec_from_file_location(
    "winsteam_renderer_config_test",
    Path(__file__).parents[1] / "winsteam-renderer.py",
)
renderer_helper = importlib.util.module_from_spec(RENDERER_SPEC)
RENDERER_SPEC.loader.exec_module(renderer_helper)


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
            "d7vk", "dxwrapper", "d3d8", "d3d9", "opengl", "dxvk",
            "vkd3d", "vulkan",
        ):
            self.assertTrue(options_for_renderer(renderer), renderer)

    def test_detected_game_executable_exposes_pe_bitness(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable, _loader = legacy_overlay_fixture(root)
            with patch.object(
                renderer_helper, "detect", return_value=("d7vk", executable)
            ):
                detected = renderer_helper.detected_game_executable("6310")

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

        with patch("winsteam_renderer_ui.write_renderer_config") as write:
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
                "dxvk.hud": "fps",
            },
            "dxvk",
            {
                "DXVK_FRAME_RATE": "60",
                "DXVK_HDR": "1",
                "DXVK_HUD": "fps",
            },
        )

        self.assertEqual(
            {issue.key for issue in issues},
            {"DXVK_FRAME_RATE", "DXVK_HDR", "DXVK_HUD"},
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

            environment = activation_environment(
                "6310", "d7vk", game_root, config_root
            )
            active = Path(environment["DXVK_CONFIG_FILE"])

            self.assertIn("dxvk.hud = fps", active.read_text())
            self.assertIn("ddraw.forceLegacyPresent = True", active.read_text())

    def test_non_dxvk_renderers_adapt_their_config(self):
        with tempfile.TemporaryDirectory() as directory:
            write_renderer_config("1", "vkd3d", {
                "vkd3d.single_queue": "True",
                "VKD3D_SWAPCHAIN_PRESENT_MODE": "MAILBOX",
            }, directory)
            write_renderer_config("2", "opengl", {
                "wined3d.csmt": "True",
            }, directory)

            self.assertEqual(
                activation_environment("1", "vkd3d", root=directory),
                {
                    "VKD3D_CONFIG": "single_queue",
                    "VKD3D_SWAPCHAIN_PRESENT_MODE": "MAILBOX",
                },
            )
            self.assertEqual(
                activation_environment("2", "opengl", root=directory),
                {"WINE_D3D_CONFIG": "csmt=0x1"},
            )

    def test_renderer_prepare_combines_d7vk_and_selected_config(self):
        with tempfile.TemporaryDirectory() as directory:
            write_renderer_config("6310", "d7vk", {
                "ddraw.emulateFrontBuffer": "True",
            }, directory)
            with patch(
                "winsteam_renderer_config.config_root",
                return_value=Path(directory),
            ), patch.object(
                renderer_helper,
                "legacy_vulkan_exe",
                return_value=None,
            ):
                environment = renderer_helper.prepare("6310", "d7vk")

        self.assertEqual(environment["PROTON_D7VK_DDRAW"], "1")
        self.assertIn("DXVK_CONFIG_FILE", environment)

    def test_d7vk_removes_its_obsolete_managed_vulkan_loader(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable, _loader = legacy_overlay_fixture(root)
            staged_loader = root / "vulkan-1.dll"
            staged_loader.write_bytes(b"old managed loader")
            (root / renderer_helper.MARKER).write_text("managed")
            with (
                patch.object(
                    renderer_helper,
                    "legacy_vulkan_exe",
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
            self.assertNotIn("WINEDLLOVERRIDES", environment)
            self.assertFalse(staged_loader.exists())
            self.assertFalse((root / renderer_helper.MARKER).exists())

    def test_dxwrapper_uses_only_the_hookable_system_d3d9_backend(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable, _loader = legacy_overlay_fixture(root)
            staged_loader = root / "vulkan-1.dll"
            staged_loader.write_bytes(b"old managed loader")
            (root / renderer_helper.MARKER).write_text("managed")
            with (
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
                    "legacy_vulkan_exe",
                    return_value=executable,
                ),
                patch.object(
                    renderer_helper,
                    "prepare_dxwrapper",
                    return_value="ddraw=n,b;d3d9=n,b",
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
                    "winsteam_renderer_config.config_root",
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
        self.assertIn("dxvk.hud", keys)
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

    def test_other_low_latency_builds_expose_their_tuning_controls(self):
        vkd3d = {
            option.key for option in options_for_renderer(
                "vkd3d",
                environment={"PROTON_VKD3D_LOWLATENCY": "1"},
            )
        }
        vulkan = {
            option.key for option in options_for_renderer(
                "vulkan", environment={"LOW_LATENCY_LAYER": "1"}
            )
        }

        self.assertIn("VKD3D_LOW_LATENCY_OFFSET", vkd3d)
        self.assertIn("VKD3D_SWAPCHAIN_LATENCY_FRAMES", vkd3d)
        self.assertIn("LOW_LATENCY_LAYER_REFLEX", vulkan)
        self.assertIn("LOW_LATENCY_LAYER_FORCE_DECOUPLED", vulkan)
        self.assertIn("LOW_LATENCY_LAYER_SPOOF_NVIDIA", vulkan)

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
            environment = activation_environment(
                "1",
                "dxvk",
                root=directory,
                selected_environment={"PROTON_DXVK_LOWLATENCY": "1"},
            )

            active = Path(environment["DXVK_CONFIG_FILE"]).read_text()
            self.assertIn("dxvk.framePace = low-latency", active)
            self.assertNotIn("dxvk.enableNvRawAccessChains", active)

    def test_dxwrapper_uses_an_ini_and_keeps_dxvk_config_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            write_renderer_config("1", "dxwrapper", {
                "dxwrapper.Dd7to9.DdrawCustomWidth": "2880",
                "dxvk.hud": "fps",
            }, directory)
            path = Path(directory) / "1" / "dxwrapper.ini"

            self.assertIn("[Dd7to9]", path.read_text())
            self.assertEqual(read_renderer_config("1", "dxwrapper", directory), {
                "dxwrapper.Dd7to9.DdrawCustomWidth": "2880",
                "dxvk.hud": "fps",
            })
            environment = activation_environment(
                "1", "dxwrapper", root=directory
            )
            active = Path(environment["DXVK_CONFIG_FILE"])
            self.assertIn("dxvk.hud = fps", active.read_text())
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
