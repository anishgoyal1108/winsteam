import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QMimeData, Qt, QTimer
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (
    QApplication,
)

from winsteam.game_env.validation import (
    CONFLICT,
    UNKNOWN,
    EnvEntry,
    EnvIssue,
    effective_environment_values,
    parse_environment,
    serialize_environment_entries,
    validate_environment,
)
from winsteam.game_env.issues import group_environment_issues
from winsteam.settings.ui import SAREK_WARNING, EnvironmentSection
from winsteam.settings.services import GLOBAL_ENV_CHOICES
from winsteam.game_env.ui import (
    EnvironmentContext, EnvironmentTextEdit, EnvironmentWarningsPanel,
    GameEnvironmentPanel, confirm_launch_issues,
)
from winsteam.game_env.options import ENV_CATEGORY_ORDER, ENV_OPTIONS


import winsteam.games as games_mod
import winsteam_launcher as launcher


class EnvironmentValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_parser_only_returns_variables_that_are_present(self):
        entries = parse_environment("DXVK_HDR=1", "global").entries

        self.assertEqual(entries, (EnvEntry("DXVK_HDR", "1", "global"),))
        self.assertNotIn("PROTON_NO_ESYNC", {entry.key for entry in entries})

    def test_curated_catalog_has_at_least_forty_options(self):
        self.assertGreaterEqual(len(ENV_OPTIONS), 40)

    def test_environment_options_have_ordered_categories_with_logging_last(self):
        categories = {option.category for option in ENV_OPTIONS}

        self.assertTrue(categories <= set(ENV_CATEGORY_ORDER))
        self.assertEqual(ENV_CATEGORY_ORDER[-1], "Logging")

    def test_opengl_renderer_offers_wined3d_without_controller_conflict(self):
        pairs = {option.pair for option in ENV_OPTIONS}

        self.assertIn("PROTON_USE_WINED3D=1", pairs)
        self.assertNotIn("PROTON_PREFER_SDL=1", pairs)

    def test_environment_helpers_preserve_and_resolve_assignment_order(self):
        entries = [
            EnvEntry("DXVK_HDR", "1", "global"),
            EnvEntry("DXVK_HDR", "0", "game", 0),
        ]

        self.assertEqual(
            serialize_environment_entries(entries), "DXVK_HDR=1 DXVK_HDR=0"
        )
        self.assertEqual(effective_environment_values(entries), {"DXVK_HDR": "0"})

    def test_launcher_detects_and_caches_game_bitness(self):
        games_mod._GAME_BITNESS_CACHE.clear()
        exe = Path("game.exe")

        with (
            patch.object(launcher.renderer_detect, "detected_game_executable",
                         return_value=exe) as detected,
            patch.object(launcher.renderer_detect, "pe_bitness",
                         return_value=32),
        ):
            self.assertEqual(launcher.detect_game_bitness("6310"), 32)
            self.assertEqual(launcher.detect_game_bitness("6310"), 32)

        detected.assert_called_once_with("6310")

    def test_steam_style_parser_accepts_command_and_reports_bad_tokens(self):
        result = parse_environment(
            "DXVK_HDR=1 BAD_TOKEN\nMANGOHUD=1 %command%", "game"
        )

        self.assertEqual(
            result.entries,
            (
                EnvEntry("DXVK_HDR", "1", "game"),
                EnvEntry("MANGOHUD", "1", "game"),
            ),
        )
        self.assertEqual(len(result.issues), 1)
        self.assertEqual(result.issues[0].category, "Invalid assignment")

    def test_text_editor_entries_are_saved_in_the_existing_format(self):
        panel = GameEnvironmentPanel()
        panel.load(
            EnvironmentContext("dxvk", "amd", allow_custom=True),
            "DXVK_HDR=1\nMANGOHUD=1 %command%",
        )

        self.assertEqual(
            serialize_environment_entries(panel.entries()),
            "MANGOHUD=1 DXVK_HDR=1",
        )

    def test_custom_environment_editor_is_opt_in(self):
        default_section = EnvironmentSection([], [])
        enabled_section = EnvironmentSection([], [], True)

        self.assertFalse(default_section.allow_custom.isChecked())
        self.assertTrue(enabled_section.allow_custom.isChecked())
        self.assertFalse(default_section.extra.isVisible())

    def test_environment_search_filters_curated_rows_without_changing_values(self):
        panel = GameEnvironmentPanel()
        panel.load(EnvironmentContext("dxvk", "amd"), "DXVK_HDR=1")

        panel.search.setText("hdr")

        self.assertTrue(panel._option_rows["MANGOHUD=1"].isHidden())
        self.assertFalse(panel._option_rows["DXVK_HDR=1"].isHidden())
        self.assertEqual(
            serialize_environment_entries(panel.entries()),
            "DXVK_HDR=1",
        )

    def test_per_game_environment_groups_hide_when_search_has_no_match(self):
        panel = GameEnvironmentPanel()
        panel.load(EnvironmentContext("dxvk", "nvidia", ""), "")

        self.assertIn("Logging", panel._option_groups)
        panel.search.setText("smooth motion")

        self.assertFalse(panel._option_groups["NVIDIA features"][0].isHidden())
        self.assertTrue(panel._option_groups["Logging"][0].isHidden())

    def test_global_environment_uses_the_same_category_order(self):
        section = EnvironmentSection(GLOBAL_ENV_CHOICES, [])

        categories = list(section.category_labels)
        expected = [
            category for category in ENV_CATEGORY_ORDER
            if any(option.category == category for option in ENV_OPTIONS)
        ]
        self.assertEqual(categories, expected)
        self.assertEqual(categories[-1], "Logging")

    def test_environment_option_list_can_expand_with_its_tab(self):
        panel = GameEnvironmentPanel()
        layout = panel.layout()
        scroll_index = layout.indexOf(panel.scroll)

        self.assertGreater(panel.scroll.maximumHeight(), 230)
        self.assertEqual(layout.stretch(scroll_index), 1)

    def test_text_editor_displays_saved_assignments_one_per_line(self):
        entries = parse_environment(
            "DXVK_HDR=1 MANGOHUD=1", "game"
        ).entries

        displayed = "\n".join(
            f"{entry.key}={entry.value}" for entry in entries
        )

        self.assertEqual(displayed, "DXVK_HDR=1\nMANGOHUD=1")

    def test_d7vk_renderer_enables_the_supported_proton_switch(self):
        import winsteam_renderer as renderer

        self.assertEqual(
            renderer.prepare("123", "d7vk", apply=False),
            {"PROTON_D7VK_DDRAW": "1"},
        )

    def test_d3d8_renderer_enables_the_supported_proton_switch(self):
        import winsteam_renderer as renderer

        self.assertEqual(
            renderer.prepare("123", "d3d8", apply=False),
            {"PROTON_DXVK_D3D8": "1"},
        )

    def test_ddraw_import_and_legacy_api_metadata_select_d7vk(self):
        import winsteam.renderer.detect as detection

        self.assertEqual(detection.engine_from_apis({"d3d": "7"}), "d7vk")
        self.assertEqual(detection.engine_from_apis({"d3d": "8"}), "d3d8")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "legacy.exe").write_bytes(b"MZ\0ddraw.dll\0d3d9.dll\0")
            with patch.object(detection, "install_dir", return_value=root):
                self.assertEqual(detection.detect("123")[0], "d7vk")

    def test_local_ddraw_dll_is_legacy_renderer_evidence(self):
        import winsteam.renderer.detect as detection

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "game.exe").write_bytes(b"MZ\0kernel32.dll\0")
            (root / "ddraw.dll").write_bytes(b"legacy renderer")
            with patch.object(detection, "install_dir", return_value=root):
                self.assertEqual(detection.detect("123")[0], "d7vk")

    def test_d3d8_import_has_its_own_renderer_profile(self):
        import winsteam.renderer.detect as detection

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable = root / "game.exe"
            executable.write_bytes(b"MZ\0d3d8.dll\0d3d9.dll\0")
            with patch.object(detection, "install_dir", return_value=root):
                self.assertEqual(detection.detect("123"), ("d3d8", executable))

    def test_global_sarek_choice_warns_when_enabled(self):
        self.assertIn(
            (
                "PROTON_DXVK_SAREK=1",
                "Use the Sarek DXVK fork for GPUs without Vulkan 1.3",
            ),
            GLOBAL_ENV_CHOICES,
        )
        section = EnvironmentSection(GLOBAL_ENV_CHOICES, [])
        sarek = next(
            box for box in section.boxes
            if box.property("pair") == "PROTON_DXVK_SAREK=1"
        )
        with patch("winsteam.settings.ui.QMessageBox.warning") as show_warning:
            sarek.setChecked(True)
        show_warning.assert_called_once_with(
            section, "DXVK Sarek", SAREK_WARNING
        )
        # The async branch is the reason the warning exists at all, so the
        # anti-cheat sentence is what the dialog has to carry.
        self.assertIn("async branch", SAREK_WARNING)
        self.assertIn("anti-cheat", SAREK_WARNING)

    def test_closed_environment_protocols_reject_invalid_values(self):
        with self.assertRaisesRegex(ValueError, "environment source"):
            EnvEntry("DXVK_HDR", "1", "other")
        with self.assertRaisesRegex(ValueError, "unsupported renderer"):
            validate_environment([], "directx13", "nvidia")

    def test_unknown_variable_is_yellow_severity(self):
        entry = EnvEntry("PROTON_NOT_A_REAL_OPTION", "1", "game", 0)

        issues = validate_environment([entry], "dxvk", "nvidia")

        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].severity, UNKNOWN)
        self.assertIn("could not find", issues[0].reason)

    def test_global_and_game_values_are_compared_before_override(self):
        global_entry = EnvEntry("DXVK_HDR", "1", "global")
        game_entry = EnvEntry("DXVK_HDR", "0", "game", 0)

        issues = validate_environment(
            [global_entry, game_entry], "dxvk", "nvidia"
        )

        duplicate_issues = [i for i in issues if "different values" in i.reason]
        self.assertEqual({i.entry for i in duplicate_issues}, {global_entry, game_entry})
        self.assertTrue(all(i.severity == CONFLICT for i in duplicate_issues))
        self.assertIn("game row 1 wins with '0'", duplicate_issues[0].reason)

    def test_current_global_environment_is_valid_for_vkd3d(self):
        entries = parse_environment(
            "DXVK_HDR=1 PROTON_UPSCALER_UPGRADE=1 "
            "VKD3D_SWAPCHAIN_LATENCY_FRAMES=2",
            "global",
        ).entries

        self.assertEqual(validate_environment(entries, "vkd3d", "nvidia"), [])

    def test_the_previous_global_environment_names_two_removed_settings(self):
        """What was valid on cachyos-wineland-11.0-20260713.2rc is not now.

        Neither name has a reader in wineland-11.0-20261124, and DXVK_HDR,
        which sat beside them, is still fine.
        """
        entries = parse_environment(
            "DXVK_HDR=1 PROTON_CLOAK_OCCLUDERS=cover "
            "PROTON_VKD3D_LOWLATENCY=1",
            "global",
        ).entries

        issues = validate_environment(entries, "vkd3d", "nvidia")

        self.assertEqual(
            {(issue.category, issue.entry.key) for issue in issues},
            {
                ("Unsupported option", "PROTON_CLOAK_OCCLUDERS"),
                ("Unsupported option", "PROTON_VKD3D_LOWLATENCY"),
            },
        )

    def test_renderer_specific_global_is_checked_for_each_game(self):
        entry = EnvEntry("VKD3D_SWAPCHAIN_LATENCY_FRAMES", "2", "global")

        issues = validate_environment([entry], "dxvk", "nvidia")

        self.assertTrue(any(i.severity == CONFLICT for i in issues))
        self.assertIn("read by VKD3D", issues[0].reason)

    def test_gpu_selection_environment_conflicts_with_profile(self):
        entry = EnvEntry("DRI_PRIME", "1", "game", 0)

        issues = validate_environment([entry], "vulkan", "amd")

        self.assertEqual(issues[0].severity, CONFLICT)
        self.assertIn("GPU profile", issues[0].reason)

    def test_vendor_mismatch_names_selected_gpu(self):
        entry = EnvEntry("NVPRESENT_ENABLE_SMOOTH_MOTION", "1", "game", 0)

        issues = validate_environment([entry], "vulkan", "amd")

        self.assertTrue(any("requires an NVIDIA" in issue.reason for issue in issues))

    def test_smooth_motion_and_queue_family_are_global_options(self):
        options = {option.pair: option for option in ENV_OPTIONS}

        self.assertIn("NVPRESENT_QUEUE_FAMILY=1", options)
        self.assertIn(
            (
                "NVPRESENT_QUEUE_FAMILY=1",
                options["NVPRESENT_QUEUE_FAMILY=1"].description,
            ),
            GLOBAL_ENV_CHOICES,
        )
        self.assertEqual(
            options["NVPRESENT_QUEUE_FAMILY=1"].renderers,
            frozenset({"dxvk", "vkd3d", "vulkan"}),
        )

    def test_smooth_motion_warns_when_queue_family_is_missing(self):
        smooth = EnvEntry(
            "NVPRESENT_ENABLE_SMOOTH_MOTION", "1", "game", 0
        )

        issues = validate_environment([smooth], "dxvk", "nvidia", 64)

        categories = {issue.category for issue in issues}
        self.assertIn("Smooth Motion guidance", categories)
        self.assertIn("Smooth Motion overlay setup", categories)
        self.assertTrue(any(
            "probably enable both options" in issue.reason
            for issue in issues
        ))

    def test_queue_family_warns_when_smooth_motion_is_missing(self):
        queue = EnvEntry("NVPRESENT_QUEUE_FAMILY", "1", "global")

        issues = validate_environment([queue], "vkd3d", "nvidia", 64)

        self.assertTrue(any(
            issue.category == "Smooth Motion overlay setup"
            and "Enable NVPRESENT_ENABLE_SMOOTH_MOTION=1" in issue.reason
            for issue in issues
        ))

    def test_smooth_motion_pair_has_no_overlay_setup_warning(self):
        entries = [
            EnvEntry("NVPRESENT_ENABLE_SMOOTH_MOTION", "1", "global"),
            EnvEntry("NVPRESENT_QUEUE_FAMILY", "1", "game", 0),
        ]

        issues = validate_environment(entries, "vulkan", "nvidia", 64)

        self.assertFalse(any(
            issue.category == "Smooth Motion overlay setup"
            for issue in issues
        ))
        self.assertTrue(any(
            issue.category == "Smooth Motion guidance" for issue in issues
        ))

    def test_smooth_motion_warns_for_detected_32_bit_game(self):
        smooth = EnvEntry(
            "NVPRESENT_ENABLE_SMOOTH_MOTION", "1", "game", 0
        )

        issues = validate_environment([smooth], "dxvk", "nvidia", 32)

        self.assertTrue(any(
            issue.category == "Smooth Motion architecture"
            and "32-bit" in issue.reason
            for issue in issues
        ))

    def test_smooth_motion_rejects_unsupported_renderer(self):
        smooth = EnvEntry(
            "NVPRESENT_ENABLE_SMOOTH_MOTION", "1", "game", 0
        )

        issues = validate_environment([smooth], "d3d9", "nvidia", 64)

        self.assertTrue(any(
            issue.category == "Smooth Motion renderer requirement"
            for issue in issues
        ))

    def test_smooth_motion_and_queue_family_require_boolean_values(self):
        entries = [
            EnvEntry("NVPRESENT_ENABLE_SMOOTH_MOTION", "auto", "game", 0),
            EnvEntry("NVPRESENT_QUEUE_FAMILY", "2", "game", 1),
        ]

        issues = validate_environment(entries, "dxvk", "nvidia", 64)

        invalid = {
            issue.entry.key for issue in issues
            if issue.category == "Invalid value"
        }
        self.assertEqual(
            invalid,
            {"NVPRESENT_ENABLE_SMOOTH_MOTION", "NVPRESENT_QUEUE_FAMILY"},
        )

    def test_smooth_motion_and_dlss_frame_generation_conflict(self):
        entries = [
            EnvEntry("NVPRESENT_ENABLE_SMOOTH_MOTION", "1", "game", 0),
            EnvEntry(
                "DXVK_NVAPI_DRS_NGX_DLSS_FG_OVERRIDE", "on", "game", 1
            ),
        ]

        issues = validate_environment(entries, "dxvk", "nvidia", 64)

        frame_generation = [
            issue for issue in issues
            if issue.category == "Frame generation conflict"
        ]
        self.assertEqual(
            {issue.entry for issue in frame_generation}, set(entries)
        )
        self.assertTrue(all(
            "game's settings" in issue.reason for issue in frame_generation
        ))

    def test_low_latency_dxvk_options_require_the_fork(self):
        entry = EnvEntry("DXVK_FRAME_PACE", "low-latency-vrr-240", "game", 0)

        issues = validate_environment([entry], "dxvk", "nvidia")

        self.assertTrue(any("Add PROTON_DXVK_LOWLATENCY=1" in i.reason for i in issues))

    def test_dxvk_frame_rate_uses_the_installed_protonfix_on_stock_dxvk(self):
        entry = EnvEntry("DXVK_FRAME_RATE", "226", "game", 0)

        self.assertEqual(validate_environment([entry], "dxvk", "nvidia"), [])

    def test_no_32_bit_nvidia_layout_can_refine_enabled_libraries(self):
        entries = [
            EnvEntry("PROTON_NVIDIA_LIBS", "1", "game", 0),
            EnvEntry("PROTON_NVIDIA_LIBS_NO_32BIT", "1", "game", 1),
        ]

        self.assertEqual(validate_environment(entries, "vkd3d", "nvidia"), [])

    def test_mangohud_and_renderer_caps_conflict(self):
        mango = EnvEntry("MANGOHUD_CONFIG", "fps_limit=226", "game", 0)
        cap = EnvEntry("VKD3D_FRAME_RATE", "226", "game", 1)

        issues = validate_environment([mango, cap], "vkd3d", "nvidia")

        self.assertEqual(
            {i.entry for i in issues if "both limit frame rate" in i.reason},
            {mango, cap},
        )

    def test_wayland_aliases_with_opposite_values_conflict(self):
        enabled = EnvEntry("PROTON_ENABLE_WAYLAND", "1", "global")
        disabled = EnvEntry("PROTON_USE_WAYLAND", "0", "game", 0)

        issues = validate_environment([enabled, disabled], "dxvk", "nvidia")

        self.assertEqual(
            {i.entry for i in issues if "same Wine Wayland mode" in i.reason},
            {enabled, disabled},
        )

    def test_low_latency_dxvk_rejects_async_override(self):
        low_latency = EnvEntry("PROTON_DXVK_LOWLATENCY", "1", "game", 0)
        config = EnvEntry("DXVK_CONFIG", "dxvk.enableAsync=True", "game", 1)

        issues = validate_environment(
            [low_latency, config], "dxvk", "nvidia"
        )

        self.assertEqual(
            {i.entry for i in issues if "forces DXVK async" in i.reason},
            {low_latency, config},
        )

    def test_dxvk_async_is_reported_as_retired_rather_than_as_a_conflict(self):
        """No installed DXVK build reads it, so it is one finding, not two."""
        entry = EnvEntry("DXVK_ASYNC", "1", "game", 0)

        issues = validate_environment(
            [EnvEntry("PROTON_DXVK_SAREK", "1", "game", 1), entry],
            "dxvk",
            "nvidia",
        )

        async_issues = [i for i in issues if i.entry.key == "DXVK_ASYNC"]
        self.assertEqual([i.category for i in async_issues], ["Unsupported option"])
        self.assertIn("graphics pipeline libraries", async_issues[0].reason)
        # The Sarek off switch it used to point at is gone from the build too.
        self.assertNotIn("DXVK_DISABLE_DYASYNC", async_issues[0].reason)

    def test_dxvk_hud_is_known_in_the_installed_build(self):
        entry = EnvEntry("DXVK_HUD", "1", "game", 0)

        for renderer in ("dxvk", "d7vk", "dxwrapper", "d3d8", "d3d9"):
            self.assertEqual(
                validate_environment([entry], renderer, "amd"), [], renderer
            )
        for renderer in ("opengl", "vkd3d", "vulkan"):
            self.assertIn(
                "Renderer mismatch",
                {
                    issue.category
                    for issue in validate_environment([entry], renderer, "amd")
                },
                renderer,
            )

    def test_d7vk_options_are_valid_only_for_d7vk(self):
        entries = [
            EnvEntry("D7VK_LOG_LEVEL", "none", "game", 0),
            EnvEntry("DXVK_FORCE_WINDOWED", "1", "game", 1),
        ]

        self.assertEqual(validate_environment(entries, "d7vk", "amd"), [])
        issues = validate_environment(entries, "dxvk", "amd")
        self.assertTrue(any("read by D7VK" in issue.reason for issue in issues))

    def test_the_d7vk_switch_belongs_to_the_renderer_selector(self):
        """Choosing the DirectX 3-7 renderer already emits PROTON_D7VK_DDRAW.

        winsteam-game.sh appends the renderer's output after the game's own
        ENV, so a hand-written copy is overwritten rather than honoured.
        """
        entry = EnvEntry("PROTON_D7VK_DDRAW", "1", "game", 0)

        issues = validate_environment([entry], "d7vk", "amd")

        self.assertEqual([i.category for i in issues], ["Duplicate setting"])
        self.assertIn("renderer selector", issues[0].reason)

    def test_sarek_supports_d7vk_but_rejects_other_renderer_families(self):
        sarek = EnvEntry("PROTON_DXVK_SAREK", "1", "game", 0)

        self.assertEqual(validate_environment([sarek], "d7vk", "amd"), [])
        issues = validate_environment([sarek], "opengl", "amd")
        self.assertTrue(any(
            issue.category == "Sarek renderer mismatch"
            and "does not replace OpenGL" in issue.reason
            for issue in issues
        ))

    def test_sarek_specific_options_require_sarek(self):
        option = EnvEntry("DXVK_ALL_CORES", "1", "game", 0)

        issues = validate_environment([option], "dxvk", "amd")
        self.assertTrue(any(issue.category == "Missing Sarek" for issue in issues))
        self.assertEqual(validate_environment([
            EnvEntry("PROTON_DXVK_SAREK", "1", "game", 0),
            option,
        ], "dxvk", "amd"), [])

    def test_sarek_documented_environment_names_are_known(self):
        entries = [
            EnvEntry("DXVK_STATE_CACHE", "0", "game", 0),
            EnvEntry("VK_INSTANCE_LAYERS", "VK_LAYER_KHRONOS_validation", "game", 1),
        ]

        issues = validate_environment([
            EnvEntry("PROTON_DXVK_SAREK", "1", "game", 0),
            *entries,
        ], "dxvk", "amd")

        self.assertFalse(any(issue.severity == UNKNOWN for issue in issues))

    def test_sarek_rejects_nvapi_and_unsupported_pacing(self):
        sarek = EnvEntry("PROTON_DXVK_SAREK", "1", "game", 0)
        nvapi = EnvEntry("DXVK_ENABLE_NVAPI", "1", "game", 1)
        pacing = EnvEntry("DXVK_FRAME_PACE", "low-latency-vrr-120", "game", 2)

        issues = validate_environment([sarek, nvapi, pacing], "dxvk", "nvidia")

        self.assertTrue(any(issue.category == "Sarek NVAPI conflict" for issue in issues))
        self.assertTrue(any(issue.category == "Sarek pacing limitation" for issue in issues))

    def test_sarek_d7vk_reports_only_features_the_backport_lacks(self):
        sarek = EnvEntry("PROTON_DXVK_SAREK", "1", "game", 0)
        dynamic_fsaa = EnvEntry(
            "DXVK_CONFIG", "ddraw.emulateFSAA=True", "game", 1
        )

        issues = validate_environment([sarek, dynamic_fsaa], "d7vk", "amd")
        self.assertTrue(any(
            issue.category == "Sarek D7VK limitation" for issue in issues
        ))
        self.assertEqual(validate_environment([
            sarek,
            EnvEntry("DXVK_CONFIG", "ddraw.emulateFSAA=Forced", "game", 1),
        ], "d7vk", "amd"), [])

    def test_retired_d7vk_alias_explains_the_supported_setting(self):
        issues = validate_environment(
            [EnvEntry("PROTON_USE_D7VK", "1", "game", 0)], "d7vk", "amd"
        )

        self.assertTrue(any("PROTON_D7VK_DDRAW=1" in issue.reason for issue in issues))

    def test_custom_resolution_checks_format_and_fsr_prerequisite(self):
        custom = EnvEntry(
            "WINE_FULLSCREEN_FSR_CUSTOM_MODE", "2880x2160", "game", 0
        )

        issues = validate_environment([custom], "opengl", "amd")
        self.assertTrue(any("only added" in issue.reason for issue in issues))
        self.assertEqual(
            validate_environment([
                EnvEntry("WINE_FULLSCREEN_FSR", "1", "game", 0),
                custom,
            ], "opengl", "amd"),
            [],
        )

    def test_disabling_fullscreen_hack_rejects_scaling_controls(self):
        issues = validate_environment([
            EnvEntry("WINE_DISABLE_FULLSCREEN_HACK", "1", "game", 0),
            EnvEntry("WINE_FULLSCREEN_FSR", "1", "game", 1),
            EnvEntry("WINE_FULLSCREEN_INTEGER_SCALING", "1", "game", 2),
        ], "dxvk", "amd")

        self.assertEqual(
            {issue.category for issue in issues},
            {"Fullscreen handling conflict"},
        )

    def test_hdr_switch_is_limited_to_dxgi_renderers(self):
        entry = EnvEntry("DXVK_HDR", "1", "game", 0)

        self.assertEqual(validate_environment([entry], "dxvk", "amd"), [])
        self.assertEqual(validate_environment([entry], "vkd3d", "amd"), [])
        self.assertTrue(validate_environment([entry], "d3d9", "amd"))

    def test_per_game_custom_editor_uses_global_opt_in_directly(self):
        panel = GameEnvironmentPanel()
        panel.load(EnvironmentContext("dxvk", "amd", "", allow_custom=True), "")

        self.assertTrue(panel.custom.isVisibleTo(panel))
        self.assertTrue(panel.custom_label.isVisibleTo(panel))
        self.assertFalse(hasattr(panel, "custom_toggle"))

    def test_custom_editor_tracks_rows_and_commits_selected_completion(self):
        panel = GameEnvironmentPanel()
        panel.load(EnvironmentContext("dxvk", "amd", "", allow_custom=True), "")
        panel.show()
        panel.custom.setFocus()
        panel.custom.setPlainText("DXVK_F")
        cursor = panel.custom.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        panel.custom.setTextCursor(cursor)
        QApplication.processEvents()

        before = panel.custom.toPlainText()
        QTest.keyClick(panel.custom, Qt.Key.Key_Tab)
        first_selection = panel.custom.completer.popup().currentIndex().data()
        QTest.keyClick(panel.custom, Qt.Key.Key_Tab)
        second_selection = panel.custom.completer.popup().currentIndex().data()

        self.assertEqual(panel.custom.toPlainText(), before)
        self.assertNotEqual(first_selection, second_selection)
        QTest.keyClick(panel.custom, Qt.Key.Key_Return)
        self.assertEqual(panel.custom.toPlainText(), second_selection)
        self.assertFalse(panel.custom.completer.popup().isVisible())
        panel.custom.setPlainText("UNKNOWN_TEST=1\nDXVK_HDR=1")
        entries = panel.entries()
        self.assertEqual([entry.row for entry in entries], [0, 1])
        panel.set_custom_issues([
            EnvIssue(UNKNOWN, "Unknown variable", entries[0], "Unknown name"),
            EnvIssue(CONFLICT, "Renderer mismatch", entries[1], "Wrong renderer"),
        ])
        self.assertEqual(panel._highlighter._severities, {
            0: UNKNOWN,
            1: CONFLICT,
        })
        panel.close()

    def test_environment_editor_splits_assignments_onto_lines(self):
        editor = EnvironmentTextEdit({"DXVK_HDR", "MANGOHUD", "PROTON_LOG"})
        editor.setPlainText("DXVK_HDR=1 MANGOHUD=1")

        self.assertEqual(editor.toPlainText(), "DXVK_HDR=1\nMANGOHUD=1")

        editor.moveCursor(editor.textCursor().MoveOperation.End)
        QTest.keyClick(editor, Qt.Key.Key_Space)
        QTest.keyClicks(editor, "PROTON_LOG=1")
        self.assertEqual(
            editor.toPlainText(),
            "DXVK_HDR=1\nMANGOHUD=1\nPROTON_LOG=1",
        )

        mime = QMimeData()
        mime.setText(" DXVK_HDR=0 MANGOHUD=0")
        editor.insertFromMimeData(mime)
        self.assertTrue(editor.toPlainText().endswith(
            "\nDXVK_HDR=0\nMANGOHUD=0"
        ))

    def test_exact_environment_name_closes_completion_popup(self):
        editor = EnvironmentTextEdit({"DXVK_HDR", "DXVK_HUD"})
        editor.show()
        editor.setFocus()
        QTest.keyClicks(editor, "DXVK_H")
        QApplication.processEvents()
        self.assertGreater(editor.completer.completionCount(), 0)

        QTest.keyClicks(editor, "DR")
        QApplication.processEvents()
        self.assertEqual(editor.toPlainText(), "DXVK_HDR")
        self.assertEqual(editor.completer.completionPrefix(), "")
        self.assertFalse(editor.completer.popup().isVisible())
        editor.close()

    def test_global_custom_environment_uses_the_shared_editor(self):
        section = EnvironmentSection([], [], allow_custom=True)

        self.assertIsInstance(section.extra, EnvironmentTextEdit)
        section.extra.setPlainText("DXVK_HDR=1 MANGOHUD=1")
        self.assertEqual(section.extra.toPlainText(), "DXVK_HDR=1\nMANGOHUD=1")

    def test_highlighter_formatting_does_not_emit_an_environment_edit(self):
        panel = GameEnvironmentPanel()
        panel.load(EnvironmentContext("dxvk", "amd", "", allow_custom=True), "UNKNOWN_TEST=1")
        changes = []
        document_changes = []
        panel.changed.connect(lambda: changes.append(True))
        panel.custom.textChanged.connect(lambda: document_changes.append(True))
        entry = panel.entries()[0]

        panel.set_custom_issues([
            EnvIssue(UNKNOWN, "Unknown variable", entry, "Unknown name"),
        ])
        panel.set_custom_issues([
            EnvIssue(UNKNOWN, "Unknown variable", entry, "Unknown name"),
        ])

        self.assertEqual(changes, [])
        self.assertEqual(document_changes, [])

    def test_known_values_are_checked_against_installed_source(self):
        entries = [
            EnvEntry("D7VK_LOG_LEVEL", "quiet", "game", 0),
            EnvEntry("DXVK_WSI_DRIVER", "win32", "game", 1),
            EnvEntry("WINE_FULLSCREEN_FSR_STRENGTH", "sharp", "game", 2),
        ]

        issues = validate_environment(entries, "d7vk", "amd")

        self.assertEqual(
            {issue.entry.key for issue in issues if issue.category == "Invalid value"},
            {"D7VK_LOG_LEVEL", "DXVK_WSI_DRIVER", "WINE_FULLSCREEN_FSR_STRENGTH"},
        )

    def test_api_specific_config_values_are_checked(self):
        entries = [
            EnvEntry("DXVK_CONFIG", "ddraw.emulateFSAA=automatic", "game", 0),
            EnvEntry("WINE_D3D_CONFIG", "renderer=opengl", "game", 1),
        ]

        issues = validate_environment(entries, "d7vk", "amd")

        self.assertTrue(any("False, True, or Forced" in issue.reason for issue in issues))
        self.assertTrue(any("vulkan, gl, gdi, or no3d" in issue.reason for issue in issues))

    def test_dxvk_config_warns_when_suboptions_target_another_api(self):
        entry = EnvEntry(
            "DXVK_CONFIG", "d3d9.maxFrameRate=60", "game", 0
        )

        issues = validate_environment([entry], "dxvk", "amd")

        self.assertTrue(any("DXVK D3D9 backend" in issue.reason for issue in issues))

    def test_wined3d_config_accepts_installed_opengl_options(self):
        entry = EnvEntry(
            "WINE_D3D_CONFIG",
            "renderer=gl,shader_backend=glsl,VideoMemorySize=8192",
            "game",
            0,
        )

        self.assertEqual(validate_environment([entry], "opengl", "amd"), [])

    def test_inherited_and_unsupported_switches_are_visually_distinct(self):
        panel = GameEnvironmentPanel()
        panel.load(
            EnvironmentContext("dxvk", "amd", "DXVK_HDR=1",
                               show_unsupported=True),
            "VKD3D_SWAPCHAIN_IMAGES=3",
        )

        inherited = panel._boxes["DXVK_HDR=1"][0]
        unsupported = panel._boxes["VKD3D_SWAPCHAIN_IMAGES=3"][0]
        self.assertEqual(inherited.property("tone"), "inherited")
        self.assertEqual(unsupported.property("tone"), "unknown")
        self.assertFalse(inherited.isEnabled())

    def test_conflicts_are_grouped_by_type_without_repeated_reasons(self):
        first = EnvEntry("PROTON_DXVK_LOWLATENCY", "1", "global")
        second = EnvEntry("PROTON_VKD3D_LOWLATENCY", "1", "game", 0)
        reason = "Choose one low latency renderer."

        groups = group_environment_issues([
            EnvIssue(CONFLICT, "Low latency renderer conflict", first, reason),
            EnvIssue(CONFLICT, "Low latency renderer conflict", second, reason),
        ])

        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].entries, (first, second))
        self.assertEqual(groups[0].reasons, (reason,))

    def test_warning_panel_lists_categories_and_keeps_details_available(self):
        panel = EnvironmentWarningsPanel()
        issues = [
            EnvIssue(
                CONFLICT,
                "Low latency renderer conflict",
                EnvEntry("PROTON_DXVK_LOWLATENCY", "1", "global"),
                "Choose the low latency path for this renderer.",
            ),
            EnvIssue(
                CONFLICT,
                "Low latency renderer conflict",
                EnvEntry("PROTON_VKD3D_LOWLATENCY", "1", "game", 0),
                "Choose the low latency path for this renderer.",
            ),
        ]

        groups = panel.set_issues(issues)

        self.assertEqual(len(groups), 1)
        self.assertEqual(panel.list.count(), 1)
        self.assertIn("PROTON_DXVK_LOWLATENCY", panel.list.item(0).text())
        self.assertIn("PROTON_VKD3D_LOWLATENCY", panel.list.item(0).text())
        self.assertEqual(
            panel.list.item(0).toolTip(),
            "Choose the low latency path for this renderer.",
        )
        self.assertEqual(
            panel.details.text(),
            "Choose the low latency path for this renderer.",
        )

    def choose_dialog_button(self, label, issues):
        def click_button():
            dialog = QApplication.activeModalWidget()
            self.assertIn("FIRST_UNKNOWN", dialog.detailedText())
            self.assertIn("SECOND_CONFLICT", dialog.detailedText())
            button = next(b for b in dialog.buttons() if b.text() == label)
            button.click()

        QTimer.singleShot(0, click_button)
        return confirm_launch_issues(None, issues, [])

    def test_launch_warning_lists_every_issue_and_allows_override(self):
        issues = [
            EnvIssue(
                UNKNOWN,
                "Unknown variable",
                EnvEntry("FIRST_UNKNOWN", "1", "game", 0),
                "first reason",
            ),
            EnvIssue(
                CONFLICT,
                "Renderer mismatch",
                EnvEntry("SECOND_CONFLICT", "1", "global"),
                "second reason",
            ),
        ]

        self.assertTrue(self.choose_dialog_button("Launch Anyway", issues))
        self.assertFalse(self.choose_dialog_button("Cancel", issues))


class ValidationModuleShapeTests(unittest.TestCase):
    def test_the_valid_sources_are_the_literal_type_s_values(self):
        from typing import get_args

        import winsteam.game_env.validation as validation

        self.assertEqual(validation.VALID_SOURCES,
                         frozenset(get_args(validation.EnvSource)))
        self.assertEqual(validation.VALID_SOURCES,
                         {"global", "game", "sandbox"})

    def test_every_rule_helper_is_named_validate(self):
        import winsteam.game_env.validation as validation

        self.assertEqual(
            [name for name in vars(validation) if name.startswith("_check_")],
            [],
        )


class LayerDetectionTests(unittest.TestCase):
    """Finding installed implicit Vulkan layers without walking whole Flatpak
    runtime trees (which stalled the game panel for seconds)."""

    def setUp(self):
        import winsteam.vulkan_layers as layers
        self.V = layers
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        # No real system, Flatpak or Proton layers reached during the test.
        self.enter(patch.object(layers, "LAYER_DIRS", ()))
        self.enter(patch.object(layers, "FLATPAK_RUNTIME_ROOTS", ()))
        self.enter(patch.object(layers, "_tool_layer_roots", lambda: ()))

    def enter(self, ctx):
        ctx.start()
        self.addCleanup(ctx.stop)

    def manifest(self, path, enable_variable):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"layer": {"enable_environment": {"'
                        + enable_variable + '": "1"}}}')

    def test_a_layer_in_a_plain_directory_is_found(self):
        layers = self.tmp / "implicit_layer.d"
        self.manifest(layers / "vkbasalt.json", "ENABLE_VKBASALT")
        self.enter(patch.object(self.V, "LAYER_DIRS", (layers,)))
        self.assertTrue(self.V.layer_installed("ENABLE_VKBASALT"))
        self.assertFalse(self.V.layer_installed("ENABLE_VKSUMI"))

    def test_all_switches_are_answered_in_one_pass(self):
        layers = self.tmp / "implicit_layer.d"
        self.manifest(layers / "a.json", "ENABLE_VKBASALT")
        self.manifest(layers / "b.json", "PYROVEIL")
        self.enter(patch.object(self.V, "LAYER_DIRS", (layers,)))
        found = self.V.installed_layers(
            ("ENABLE_VKBASALT", "PYROVEIL", "ENABLE_VKSUMI"))
        self.assertEqual(found, {"ENABLE_VKBASALT", "PYROVEIL"})

    def test_one_manifest_can_declare_several_layers(self):
        """The manifest format allows a "layers" list in one file."""
        layers = self.tmp / "implicit_layer.d"
        layers.mkdir()
        (layers / "wsi.json").write_text(
            '{"layers": ['
            '{"enable_environment": {"ENABLE_HDR_WSI": "1"}}, '
            '{"enable_environment": {"ENABLE_GAMESCOPE_WSI": "1"}}]}')
        self.enter(patch.object(self.V, "LAYER_DIRS", (layers,)))
        found = self.V.installed_layers(
            ("ENABLE_HDR_WSI", "ENABLE_GAMESCOPE_WSI", "ENABLE_VKSUMI"))
        self.assertEqual(found, {"ENABLE_HDR_WSI", "ENABLE_GAMESCOPE_WSI"})

    def test_a_flatpak_runtime_layer_is_found_at_its_active_deploy(self):
        runtime = self.tmp / "runtime"
        good = (runtime / "org.test.Platform" / "x86_64" / "1.0" / "active"
                / "files" / "share" / "vulkan" / "implicit_layer.d" / "g.json")
        self.manifest(good, "ENABLE_GAMESCOPE_WSI")
        self.enter(patch.object(self.V, "FLATPAK_RUNTIME_ROOTS", (runtime,)))
        self.assertTrue(self.V.layer_installed("ENABLE_GAMESCOPE_WSI"))

    def test_a_manifest_outside_the_layer_path_is_not_walked_into(self):
        # Guards the performance fix: only the known implicit_layer.d shape is
        # read, not every JSON buried anywhere in the runtime tree.
        runtime = self.tmp / "runtime"
        decoy = (runtime / "org.test.Platform" / "x86_64" / "1.0" / "active"
                 / "files" / "lib" / "some" / "deep" / "tree" / "decoy.json")
        self.manifest(decoy, "ENABLE_VKBASALT")
        self.enter(patch.object(self.V, "FLATPAK_RUNTIME_ROOTS", (runtime,)))
        self.assertFalse(self.V.layer_installed("ENABLE_VKBASALT"))


if __name__ == "__main__":
    unittest.main()
