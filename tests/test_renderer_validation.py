import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QComboBox, QLineEdit

import winsteam.renderer.config
from winsteam.severity import ConfigIssue
from winsteam.renderer.config import (
    ConfigRoots,
    write_active_renderer_config,
    dxwrapper_backend_path,
    parse_config,
    parse_config_issues,
    read_config_text,
    read_renderer_config,
    renderer_config_path,
    renderer_file_issues,
    validate_renderer_config,
    validate_renderer_environment,
    write_renderer_config,
)
from winsteam.renderer.options import OPTION_BY_KEY
from winsteam.renderer.ui import (
    OverrideControl,
    RendererCompatibilityPanel,
    RendererContext,
    RendererWarningsPanel,
)


def categories(issues, category):
    return [issue for issue in issues if issue.category == category]


def keys_for(issues, category):
    return sorted(issue.key for issue in categories(issues, category))


class TemporaryConfigTestCase(unittest.TestCase):
    """Every renderer profile lives in a throwaway directory, never in $HOME."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.workspace = tempfile.TemporaryDirectory()
        self.addCleanup(self.workspace.cleanup)
        self.root = Path(self.workspace.name)
        self.config = self.root / "renderers"
        self.config.mkdir()
        patcher = patch.object(
            winsteam.renderer.config, "config_root", return_value=self.config
        )
        patcher.start()
        self.addCleanup(patcher.stop)


class ConfigParsingTests(TemporaryConfigTestCase):
    def test_comments_and_blank_lines_carry_no_settings(self):
        values = parse_config(
            "# a hash comment\n"
            "; a semicolon comment\n"
            "\n"
            "   \n"
            "  # indented comment\n"
            "dxvk.allowFse = True\n"
        )

        self.assertEqual(values, {"dxvk.allowFse": "True"})

    def test_padding_around_the_separator_is_not_part_of_the_value(self):
        values = parse_config(
            "  dxvk.deviceFilter   =   RADV   \n"
            "dxgi.syncInterval=1\n"
        )

        self.assertEqual(
            values,
            {"dxvk.deviceFilter": "RADV", "dxgi.syncInterval": "1"},
        )

    def test_only_the_first_separator_splits_a_line(self):
        values = parse_config("dxvk.hud = fps=on,version\n")

        self.assertEqual(values, {"dxvk.hud": "fps=on,version"})

    def test_a_repeated_key_keeps_the_last_value(self):
        values = parse_config("dxvk.hud = fps\ndxvk.hud = full\n")

        self.assertEqual(values, {"dxvk.hud": "full"})

    def test_a_key_with_no_value_is_kept_as_an_empty_override(self):
        self.assertEqual(parse_config("dxvk.hud =\n"), {"dxvk.hud": ""})

    def test_lines_that_are_not_settings_are_not_invented_into_values(self):
        self.assertEqual(parse_config("[section]\nnot a setting\n"), {})
        self.assertEqual(parse_config(""), {})
        self.assertEqual(parse_config(None), {})

    def test_unicode_and_very_long_values_survive_parsing(self):
        long_value = "x" * 5000
        values = parse_config(
            f"d3d9.customDeviceDesc = Grafikkarte — über\n"
            f"dxvk.hud = {long_value}\n"
        )

        self.assertEqual(
            values["d3d9.customDeviceDesc"], "Grafikkarte — über"
        )
        self.assertEqual(values["dxvk.hud"], long_value)

    def test_text_that_cannot_be_read_is_treated_as_empty(self):
        self.assertEqual(read_config_text(self.root / "missing.conf"), "")
        self.assertEqual(read_config_text(self.root), "")

    def test_a_repeated_key_is_reported_with_both_lines_and_values(self):
        issues = parse_config_issues(
            "# managed by winsteam\n"
            "dxvk.deviceFilter = RADV\n"
            "dxgi.syncInterval = 1\n"
            "dxvk.deviceFilter = OTHER\n"
        )

        self.assertEqual(len(issues), 1)
        issue = issues[0]
        self.assertEqual(issue.severity, "conflict")
        self.assertEqual(issue.category, "Repeated renderer setting")
        self.assertEqual(issue.key, "dxvk.deviceFilter")
        self.assertIn("lines 2 and 4", issue.reason)
        self.assertIn("'RADV'", issue.reason)
        self.assertIn("'OTHER'", issue.reason)

    def test_a_line_that_is_not_a_setting_is_reported_by_its_number(self):
        issues = parse_config_issues("dxvk.allowFse = True\n[dxvk]\n= orphan\n")

        self.assertEqual([issue.key for issue in issues],
                         ["line 2", "line 3"])
        for issue in issues:
            self.assertEqual(issue.severity, "unknown")
            self.assertIn("preserved", issue.reason)

    def test_a_clean_file_reports_nothing(self):
        self.assertEqual(parse_config_issues("dxvk.allowFse = True\n"), [])
        self.assertEqual(parse_config_issues(""), [])

    def test_values_round_trip_through_a_saved_profile(self):
        values = {
            "dxvk.deviceFilter": "RADV",
            "d3d9.customDeviceDesc": "Ge—Force",
            "dxgi.syncInterval": "0",
            "dxvk.allowFse": "True",
        }

        write_renderer_config("42", "dxvk", values, self.config)
        restored = read_renderer_config("42", "dxvk", self.config)

        self.assertEqual(restored, values)

        write_renderer_config("42", "dxvk", restored, self.config)
        self.assertEqual(read_renderer_config("42", "dxvk", self.config),
                         values)

    def test_an_absent_profile_reads_as_no_overrides(self):
        self.assertEqual(read_renderer_config("42", "dxvk", self.config), {})
        self.assertEqual(renderer_file_issues("42", "dxvk", self.config), [])


class RendererFileIssueTests(TemporaryConfigTestCase):
    def test_a_plain_profile_reports_its_own_parse_problems(self):
        path = renderer_config_path("42", "dxvk", self.config)
        path.parent.mkdir(parents=True)
        path.write_text("dxvk.hud = fps\nnonsense\ndxvk.hud = full\n")

        issues = renderer_file_issues("42", "dxvk", self.config)

        self.assertEqual(
            {issue.category for issue in issues},
            {"Unrecognized renderer line", "Repeated renderer setting"},
        )

    def test_a_dxwrapper_profile_also_reports_its_backend_file(self):
        write_renderer_config(
            "42", "dxwrapper",
            {"dxwrapper.d3d9.EnableVSync": "True", "dxvk.deviceFilter": "RADV"},
            self.config,
        )
        backend = dxwrapper_backend_path("42", self.config)
        backend.write_text(backend.read_text() + "dxvk.deviceFilter = OTHER\n")

        issues = renderer_file_issues("42", "dxwrapper", self.config)

        self.assertEqual(keys_for(issues, "Repeated renderer setting"),
                         ["dxvk.deviceFilter"])

    def test_dxwrapper_ini_problems_keep_their_own_severity(self):
        path = renderer_config_path("42", "dxwrapper", self.config)
        path.parent.mkdir(parents=True)
        path.write_text("[Dd7to9]\nDdrawEmulateSurface = True\nstray line\n")

        issues = renderer_file_issues("42", "dxwrapper", self.config)

        self.assertTrue(issues)
        for issue in issues:
            self.assertIn(issue.severity, {"conflict", "unknown"})


class ValueValidationTests(TemporaryConfigTestCase):
    def test_a_boolean_only_accepts_the_documented_words(self):
        for value in ("true", "TRUE", "1", "yes", "on", "false", "0", "no",
                      "off"):
            with self.subTest(value=value):
                self.assertEqual(
                    keys_for(
                        validate_renderer_config(
                            {"dxvk.allowFse": value}, "dxvk"
                        ),
                        "Invalid renderer value",
                    ),
                    [],
                )

        issues = validate_renderer_config({"dxvk.allowFse": "maybe"}, "dxvk")

        self.assertEqual(keys_for(issues, "Invalid renderer value"),
                         ["dxvk.allowFse"])
        self.assertIn("true or false",
                      categories(issues, "Invalid renderer value")[0].reason)

    def test_a_choice_is_matched_without_regard_to_case(self):
        self.assertEqual(
            keys_for(
                validate_renderer_config(
                    {"vkbasalt.smaaEdgeDetection": "LUMA"}, "vulkan"
                ),
                "Invalid renderer value",
            ),
            [],
        )

        issues = validate_renderer_config(
            {"vkbasalt.smaaEdgeDetection": "depth"}, "vulkan"
        )

        self.assertEqual(keys_for(issues, "Invalid renderer value"),
                         ["vkbasalt.smaaEdgeDetection"])
        self.assertIn(
            "luma", categories(issues, "Invalid renderer value")[0].reason
        )

    def test_a_whole_number_is_required_and_bounded(self):
        for value, fragment in (
            ("many", "whole number"),
            ("0", "minimum value is 1"),
            ("17", "maximum value is 16"),
            ("2.5", "whole number"),
        ):
            with self.subTest(value=value):
                issues = categories(
                    validate_renderer_config(
                        {"dxgi.maxFrameLatency": value}, "dxvk"
                    ),
                    "Invalid renderer value",
                )
                self.assertEqual(len(issues), 1)
                self.assertIn(fragment, issues[0].reason)

        self.assertEqual(
            categories(
                validate_renderer_config(
                    {"dxgi.maxFrameLatency": "16"}, "dxvk"
                ),
                "Invalid renderer value",
            ),
            [],
        )

    def test_a_fractional_value_is_required_and_bounded(self):
        for value, fragment in (
            ("sideways", "Enter a number"),
            ("-2", "minimum value is -1"),
            ("1.5", "maximum value is 1"),
        ):
            with self.subTest(value=value):
                issues = categories(
                    validate_renderer_config(
                        {"ddraw.vertexOffset": value}, "d7vk"
                    ),
                    "Invalid renderer value",
                )
                self.assertEqual(len(issues), 1)
                self.assertIn(fragment, issues[0].reason)

        self.assertEqual(
            categories(
                validate_renderer_config(
                    {"ddraw.vertexOffset": "0.25"}, "d7vk"
                ),
                "Invalid renderer value",
            ),
            [],
        )

    def test_an_open_ended_bound_only_checks_the_side_it_has(self):
        option = OPTION_BY_KEY["wined3d.VideoMemorySize"]
        self.assertIsNone(option.maximum)

        self.assertEqual(
            categories(
                validate_renderer_config(
                    {"wined3d.VideoMemorySize": "65536"}, "opengl"
                ),
                "Invalid renderer value",
            ),
            [],
        )
        self.assertEqual(
            keys_for(
                validate_renderer_config(
                    {"wined3d.VideoMemorySize": "0"}, "opengl"
                ),
                "Invalid renderer value",
            ),
            ["wined3d.VideoMemorySize"],
        )

    def test_free_text_options_are_never_rejected_on_their_value(self):
        self.assertEqual(
            categories(
                validate_renderer_config(
                    {"dxvk.deviceFilter": "RADV"}, "dxvk"
                ),
                "Invalid renderer value",
            ),
            [],
        )

    def test_the_frame_pacing_mode_is_checked_against_its_own_grammar(self):
        environment = {"PROTON_DXVK_LOWLATENCY": "1"}
        for value in ("max-frame-latency", "min-latency", "low-latency",
                      "low-latency-vrr-240"):
            with self.subTest(value=value):
                self.assertEqual(
                    categories(
                        validate_renderer_config(
                            {"dxvk.framePace": value}, "dxvk",
                            environment=environment,
                        ),
                        "Invalid renderer value",
                    ),
                    [],
                )

        for value in ("low-latency-vrr", "low-latency-vrr-0", "LOW-LATENCY",
                      "vrr-240", ""):
            with self.subTest(value=value):
                self.assertEqual(
                    keys_for(
                        validate_renderer_config(
                            {"dxvk.framePace": value}, "dxvk",
                            environment=environment,
                        ),
                        "Invalid renderer value",
                    ),
                    ["dxvk.framePace"],
                )

    def test_sarek_has_no_vrr_aware_frame_pacing(self):
        issues = validate_renderer_config(
            {"dxvk.framePace": "low-latency-vrr-120"}, "dxvk", sarek=True
        )

        self.assertEqual(keys_for(issues, "Sarek limitation"),
                         ["dxvk.framePace"])
        self.assertEqual(
            categories(
                validate_renderer_config(
                    {"dxvk.framePace": "min-latency"}, "dxvk", sarek=True
                ),
                "Sarek limitation",
            ),
            [],
        )

    def test_a_sarek_only_option_is_flagged_on_a_standard_build(self):
        issues = validate_renderer_config({"dxgi.tearFree": "True"}, "dxvk")

        self.assertEqual(keys_for(issues, "Sarek-only option"),
                         ["dxgi.tearFree"])
        self.assertEqual(
            categories(
                validate_renderer_config(
                    {"dxgi.tearFree": "True"}, "dxvk", sarek=True
                ),
                "Sarek-only option",
            ),
            [],
        )

    def test_a_name_the_installed_sources_do_not_read_is_flagged_as_unknown(
        self,
    ):
        issues = validate_renderer_config({"dxvk.notAThing": "1"}, "dxvk")

        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].severity, "unknown")
        self.assertIn("preserved", issues[0].reason)

    def test_an_option_that_needs_an_environment_switch_says_which_one(self):
        issues = validate_renderer_config(
            {"dxvk.lowLatencyOffset": "100"}, "dxvk"
        )

        reasons = [
            issue.reason
            for issue in categories(issues, "Renderer build mismatch")
        ]
        self.assertEqual(len(reasons), 1)
        self.assertIn("PROTON_DXVK_LOWLATENCY", reasons[0])

        self.assertEqual(
            categories(
                validate_renderer_config(
                    {"dxvk.lowLatencyOffset": "100"}, "dxvk",
                    environment={"PROTON_DXVK_LOWLATENCY": "1"},
                ),
                "Renderer build mismatch",
            ),
            [],
        )

    def test_an_option_the_selected_build_removed_names_that_build(self):
        issues = categories(
            validate_renderer_config(
                {"dxvk.maxFrameRate": "60"}, "dxvk",
                environment={"PROTON_DXVK_LOWLATENCY": "1"},
            ),
            "Renderer build mismatch",
        )

        self.assertEqual(len(issues), 1)
        self.assertIn("PROTON_DXVK_LOWLATENCY", issues[0].reason)
        self.assertIn("not implemented", issues[0].reason)


class CombinationValidationTests(TemporaryConfigTestCase):
    def test_two_active_frame_limiters_are_both_reported(self):
        issues = validate_renderer_config(
            {"dxvk.maxFrameRate": "60", "dxgi.maxFrameRate": "120"}, "dxvk"
        )

        self.assertEqual(
            keys_for(issues, "Frame limiter conflict"),
            ["dxgi.maxFrameRate", "dxvk.maxFrameRate"],
        )

    def test_a_disabled_limiter_does_not_conflict_with_an_active_one(self):
        for inactive in ("0", "0.0", "not a number"):
            with self.subTest(value=inactive):
                issues = validate_renderer_config(
                    {"dxvk.maxFrameRate": "60", "dxgi.maxFrameRate": inactive},
                    "dxvk",
                )
                self.assertEqual(
                    categories(issues, "Frame limiter conflict"), []
                )

    def test_one_limiter_on_its_own_is_fine(self):
        self.assertEqual(
            categories(
                validate_renderer_config({"dxvk.maxFrameRate": "60"}, "dxvk"),
                "Frame limiter conflict",
            ),
            [],
        )

    def test_disagreeing_tear_free_requests_are_reported(self):
        issues = validate_renderer_config(
            {"dxvk.tearFree": "True", "dxgi.tearFree": "False"},
            "dxvk", sarek=True,
        )

        self.assertEqual(
            keys_for(issues, "Presentation conflict"),
            ["dxgi.tearFree", "dxvk.tearFree"],
        )

    def test_matching_or_automatic_tear_free_requests_are_not_a_conflict(self):
        for values in (
            {"dxvk.tearFree": "True", "dxgi.tearFree": "true"},
            {"dxvk.tearFree": "Auto", "dxgi.tearFree": "False"},
            {"dxvk.tearFree": " auto ", "dxgi.tearFree": "AUTO"},
        ):
            with self.subTest(values=values):
                self.assertEqual(
                    categories(
                        validate_renderer_config(values, "dxvk", sarek=True),
                        "Presentation conflict",
                    ),
                    [],
                )

    def test_a_resolution_needs_both_of_its_halves(self):
        issues = validate_renderer_config(
            {"dxwrapper.Dd7to9.DdrawCustomWidth": "800"}, "dxwrapper"
        )

        found = categories(issues, "Incomplete resolution pair")
        self.assertEqual(len(found), 1)
        self.assertIn("DdrawCustomHeight", found[0].reason)

        both = validate_renderer_config(
            {
                "dxwrapper.Dd7to9.DdrawCustomWidth": "800",
                "dxwrapper.Dd7to9.DdrawCustomHeight": "600",
                "dxwrapper.Dd7to9.DdrawLimitDisplayModeCount": "True",
            },
            "dxwrapper",
        )
        self.assertEqual(categories(both, "Incomplete resolution pair"), [])

    def test_a_custom_resolution_needs_the_display_mode_limit(self):
        issues = validate_renderer_config(
            {
                "dxwrapper.Dd7to9.DdrawCustomWidth": "800",
                "dxwrapper.Dd7to9.DdrawCustomHeight": "600",
            },
            "dxwrapper",
        )

        self.assertEqual(
            keys_for(issues, "Missing resolution dependency"),
            ["dxwrapper.Dd7to9.DdrawLimitDisplayModeCount"],
        )

    def test_native_and_overridden_output_resolutions_are_exclusive(self):
        issues = validate_renderer_config(
            {
                "dxwrapper.Dd7to9.DdrawUseNativeResolution": "True",
                "dxwrapper.Dd7to9.DdrawOverrideWidth": "1920",
                "dxwrapper.Dd7to9.DdrawOverrideHeight": "1080",
            },
            "dxwrapper",
        )

        self.assertEqual(
            keys_for(issues, "Conflicting output resolutions"),
            ["dxwrapper.Dd7to9.DdrawUseNativeResolution"],
        )

    def test_scaling_tweaks_need_something_to_scale(self):
        issues = validate_renderer_config(
            {
                "dxwrapper.Dd7to9.DdrawIntegerScalingClamp": "True",
                "dxwrapper.Dd7to9.DdrawMaintainAspectRatio": "True",
            },
            "dxwrapper",
        )

        self.assertEqual(
            keys_for(issues, "Missing scaling dependency"),
            [
                "dxwrapper.Dd7to9.DdrawIntegerScalingClamp",
                "dxwrapper.Dd7to9.DdrawMaintainAspectRatio",
            ],
        )

        with_output = validate_renderer_config(
            {
                "dxwrapper.Dd7to9.DdrawIntegerScalingClamp": "True",
                "dxwrapper.Dd7to9.DdrawUseNativeResolution": "True",
            },
            "dxwrapper",
        )
        self.assertEqual(categories(with_output, "Missing scaling dependency"),
                         [])

    def test_exclusive_fullscreen_cannot_be_combined_with_a_window_mode(self):
        for window_mode in (
            "dxwrapper.d3d9.EnableWindowMode",
            "dxwrapper.d3d9.FullscreenWindowMode",
        ):
            with self.subTest(window_mode=window_mode):
                issues = validate_renderer_config(
                    {
                        window_mode: "True",
                        "dxwrapper.d3d9.ForceExclusiveFullscreen": "True",
                    },
                    "dxwrapper",
                )
                self.assertEqual(
                    keys_for(issues, "Conflicting presentation modes"),
                    ["dxwrapper.d3d9.ForceExclusiveFullscreen"],
                )

        self.assertEqual(
            categories(
                validate_renderer_config(
                    {"dxwrapper.d3d9.ForceExclusiveFullscreen": "True"},
                    "dxwrapper",
                ),
                "Conflicting presentation modes",
            ),
            [],
        )

    def test_dxwrapper_only_checks_apply_to_dxwrapper(self):
        values = {"dxwrapper.Dd7to9.DdrawCustomWidth": "800"}

        self.assertEqual(
            categories(
                validate_renderer_config(values, "dxvk"),
                "Incomplete resolution pair",
            ),
            [],
        )


class EnvironmentValidationTests(TemporaryConfigTestCase):
    def test_a_custom_dxvk_config_file_replaces_the_one_winsteam_writes(self):
        issues = validate_renderer_environment(
            {"dxvk.allowFse": "True"}, "dxvk",
            {"DXVK_CONFIG_FILE": "/games/dxvk.conf"},
        )

        self.assertEqual(keys_for(issues, "Competing renderer config files"),
                         ["DXVK_CONFIG_FILE"])

    def test_inline_dxvk_configuration_duplicates_the_advanced_tab(self):
        issues = validate_renderer_environment(
            {"dxvk.allowFse": "True"}, "dxvk",
            {"DXVK_CONFIG": "dxvk.hud=fps"},
        )

        self.assertEqual(
            keys_for(issues, "Duplicate renderer configuration"),
            ["DXVK_CONFIG"],
        )

    def test_config_variables_are_ignored_when_nothing_uses_that_backend(self):
        issues = validate_renderer_environment(
            {}, "vkd3d", {"DXVK_CONFIG_FILE": "/games/dxvk.conf",
                          "DXVK_CONFIG": "dxvk.hud=fps"},
        )

        self.assertEqual(issues, [])

    def test_a_setting_present_in_the_games_own_file_is_reported_once(self):
        issues = validate_renderer_environment(
            {"dxvk.deviceFilter": "RADV", "dxvk.allowFse": "True"}, "dxvk", {},
            external_values={
                "dxvk.deviceFilter": "OTHER", "dxgi.syncInterval": "1",
            },
        )

        self.assertEqual(keys_for(issues, "Duplicate renderer setting"),
                         ["dxvk.deviceFilter"])
        self.assertIn("WinSteam value currently wins", issues[0].reason)

    def test_an_environment_switch_that_covers_the_same_ground_is_reported(
        self,
    ):
        for variable, key in (
            ("DXVK_FRAME_RATE", "dxvk.maxFrameRate"),
            ("DXVK_HDR", "dxgi.enableHDR"),
        ):
            with self.subTest(variable=variable):
                issues = validate_renderer_environment(
                    {key: "1"}, "dxvk", {variable: "1"}
                )
                found = categories(issues, "Duplicate renderer setting")
                self.assertEqual([issue.key for issue in found], [variable])
                self.assertIn(key, found[0].reason)

    def test_the_hud_switch_and_the_hud_tab_are_not_a_duplicate(self):
        """They are one setting: the tab writes the variable the switch sets.

        Turning the switch on is what reveals the elements, and choosing one
        overrides the switch's value at launch. Reporting that as a clash
        would flag the intended way to use it.
        """
        issues = validate_renderer_environment(
            {"dxvk.hud.fps": "True"}, "dxvk", {"DXVK_HUD": "1"},
        )

        self.assertEqual(categories(issues, "Duplicate renderer setting"), [])

    def test_an_unrelated_environment_switch_is_not_a_duplicate(self):
        issues = validate_renderer_environment(
            {"dxvk.allowFse": "True"}, "dxvk", {"DXVK_HUD": "fps"}
        )

        self.assertEqual(categories(issues, "Duplicate renderer setting"), [])

    def test_a_config_variable_the_tab_writes_is_reported_once(self):
        """The tab composes these variables, so a hand-set copy is discarded.

        vkBasalt reads a file named by VKBASALT_CONFIG_FILE and OptiScaler is
        configured through PROTON_OPTISCALER_CONFIG; in both cases the tab
        writes the variable itself when any of its options are set.
        """
        for renderer, key, variable in (
            ("vulkan", "vkbasalt.casSharpness", "VKBASALT_CONFIG_FILE"),
            (
                "dxvk",
                "optiscaler.Sharpness.Sharpness",
                "PROTON_OPTISCALER_CONFIG",
            ),
        ):
            with self.subTest(renderer=renderer):
                issues = validate_renderer_environment(
                    {key: "0.4"}, renderer, {variable: "/tmp/mine"},
                )

                self.assertEqual(
                    keys_for(issues, "Duplicate renderer configuration"),
                    [variable],
                )

    def test_a_renderer_family_variable_competes_with_the_whole_tab(self):
        for renderer, variable, key in (
            ("vkd3d", "VKD3D_CONFIG", "vkd3d.nodxr"),
            ("opengl", "WINE_D3D_CONFIG", "wined3d.csmt"),
        ):
            with self.subTest(renderer=renderer):
                issues = validate_renderer_environment(
                    {key: "True"}, renderer, {variable: "something"}
                )
                self.assertEqual(
                    keys_for(issues, "Duplicate renderer configuration"),
                    [variable],
                )

                self.assertEqual(
                    validate_renderer_environment(
                        {}, renderer, {variable: "something"}
                    ),
                    [],
                )

    def test_wine_and_dxwrapper_must_not_both_scale_the_image(self):
        issues = validate_renderer_environment(
            {"dxwrapper.Dd7to9.DdrawIntegerScalingClamp": "True"},
            "dxwrapper",
            {"WINE_FULLSCREEN_INTEGER_SCALING": "1"},
        )

        self.assertEqual(keys_for(issues, "Duplicate scaling setting"),
                         ["WINE_FULLSCREEN_INTEGER_SCALING"])

    def test_fullscreen_fsr_competes_with_dxwrapper_output_scaling(self):
        for values in (
            {"dxwrapper.Dd7to9.DdrawUseNativeResolution": "True"},
            {"dxwrapper.Dd7to9.DdrawOverrideWidth": "1920"},
        ):
            with self.subTest(values=values):
                issues = validate_renderer_environment(
                    values, "dxwrapper", {"WINE_FULLSCREEN_FSR": "1"}
                )
                self.assertEqual(
                    keys_for(issues, "Competing resolution scaling"),
                    ["WINE_FULLSCREEN_FSR"],
                )

    def test_a_switch_turned_off_does_not_compete_with_anything(self):
        for value in ("0", "false", "off", "disabled", "none", "", " no "):
            with self.subTest(value=value):
                issues = validate_renderer_environment(
                    {"dxwrapper.Dd7to9.DdrawUseNativeResolution": "True"},
                    "dxwrapper",
                    {"WINE_FULLSCREEN_FSR": value},
                )
                self.assertEqual(
                    categories(issues, "Competing resolution scaling"), []
                )

    def test_dxwrapper_scaling_checks_do_not_run_for_other_renderers(self):
        self.assertEqual(
            validate_renderer_environment(
                {"dxvk.allowFse": "True"}, "dxvk",
                {"WINE_FULLSCREEN_FSR": "1"},
            ),
            [],
        )


class ActivationTests(TemporaryConfigTestCase):
    def test_dxvk_options_become_a_config_file_the_renderer_can_read(self):
        write_renderer_config(
            "7", "dxvk", {"dxvk.deviceFilter": "RADV", "dxgi.syncInterval": "1"},
            self.config,
        )

        environment = write_active_renderer_config("7", "dxvk", ConfigRoots(source=self.config))

        active = Path(environment["DXVK_CONFIG_FILE"])
        self.assertEqual(
            parse_config(active.read_text()),
            {"dxvk.deviceFilter": "RADV", "dxgi.syncInterval": "1"},
        )

    def test_the_games_own_dxvk_conf_is_kept_underneath_our_overrides(self):
        game = self.root / "Game"
        game.mkdir()
        (game / "dxvk.conf").write_text("dxvk.enableAsync = True\n")
        write_renderer_config("7", "d3d9", {"dxvk.deviceFilter": "RADV"}, self.config)

        environment = write_active_renderer_config(
            "7", "d3d9", ConfigRoots(game=game, source=self.config)
        )

        lines = Path(environment["DXVK_CONFIG_FILE"]).read_text().splitlines()
        self.assertEqual(lines[0], "dxvk.enableAsync = True")
        self.assertEqual(lines[-1], "dxvk.deviceFilter = RADV")

    def test_a_renderer_without_a_dxvk_backend_ignores_the_games_dxvk_conf(
        self,
    ):
        game = self.root / "Game"
        game.mkdir()
        (game / "dxvk.conf").write_text("dxvk.enableAsync = True\n")
        write_renderer_config(
            "7", "vkd3d", {"vkd3d.nodxr": "True"}, self.config
        )

        environment = write_active_renderer_config(
            "7", "vkd3d", ConfigRoots(game=game, source=self.config)
        )

        self.assertNotIn("DXVK_CONFIG_FILE", environment)
        self.assertEqual(environment, {"VKD3D_CONFIG": "nodxr"})

    def test_only_enabled_vkd3d_flags_reach_the_flag_list(self):
        write_renderer_config(
            "7", "vkd3d",
            {"vkd3d.nodxr": "True", "vkd3d.single_queue": "False"},
            self.config,
        )

        environment = write_active_renderer_config("7", "vkd3d", ConfigRoots(source=self.config))

        self.assertEqual(environment["VKD3D_CONFIG"], "nodxr")

    def test_wined3d_booleans_are_written_as_the_hex_values_wine_reads(self):
        write_renderer_config(
            "7", "opengl",
            {
                "wined3d.csmt": "True",
                "wined3d.strict_shader_math": "False",
                "wined3d.SampleCount": "4",
            },
            self.config,
        )

        environment = write_active_renderer_config("7", "opengl", ConfigRoots(source=self.config))

        self.assertEqual(
            sorted(environment["WINE_D3D_CONFIG"].split(",")),
            ["SampleCount=4", "csmt=0x1", "strict_shader_math=0x0"],
        )

    def test_vkbasalt_settings_become_a_config_file_the_layer_can_read(self):
        write_renderer_config(
            "7", "vulkan",
            {
                "vkbasalt.effects": "cas",
                "vkbasalt.casSharpness": "0.4",
                "vkbasalt.enableOnLaunch": "True",
            },
            self.config,
        )

        environment = write_active_renderer_config(
            "7", "vulkan", ConfigRoots(source=self.config),
            selected_environment={"ENABLE_VKBASALT": "1"},
        )

        written = Path(environment["VKBASALT_CONFIG_FILE"]).read_text()
        self.assertEqual(set(environment), {"VKBASALT_CONFIG_FILE"})
        self.assertIn("effects = cas", written)
        self.assertIn("casSharpness = 0.4", written)
        self.assertIn("enableOnLaunch = true", written)

    def test_optiscaler_settings_become_the_config_string_protonfixes_reads(self):
        write_renderer_config(
            "8", "dxvk",
            {
                "optiscaler.Upscalers.Dx11Upscaler": "fsr31",
                "optiscaler.Sharpness.OverrideSharpness": "True",
            },
            self.config,
        )

        environment = write_active_renderer_config(
            "8", "dxvk", ConfigRoots(source=self.config),
            selected_environment={"PROTON_USE_OPTISCALER": "1"},
        )

        self.assertEqual(
            environment["PROTON_OPTISCALER_CONFIG"].split(";"),
            ["Upscalers.Dx11Upscaler=fsr31", "Sharpness.OverrideSharpness=true"],
        )

    def test_settings_saved_for_another_renderer_are_left_alone(self):
        write_renderer_config(
            "7", "dxvk",
            {"dxgi.syncInterval": "1", "wined3d.csmt": "True",
             "not.a.real.option": "1"},
            self.config,
        )

        environment = write_active_renderer_config("7", "dxvk", ConfigRoots(source=self.config))

        self.assertEqual(
            parse_config(Path(environment["DXVK_CONFIG_FILE"]).read_text()),
            {"dxgi.syncInterval": "1"},
        )
        self.assertNotIn("WINE_D3D_CONFIG", environment)

    def test_an_option_the_selected_build_lacks_is_not_activated(self):
        write_renderer_config(
            "7", "dxvk",
            {"dxvk.lowLatencyOffset": "50", "dxgi.syncInterval": "1"},
            self.config,
        )

        without = write_active_renderer_config("7", "dxvk", ConfigRoots(source=self.config))
        stock = Path(without["DXVK_CONFIG_FILE"]).read_text()
        with_fork = write_active_renderer_config(
            "7", "dxvk", ConfigRoots(source=self.config),
            selected_environment={"PROTON_DXVK_LOWLATENCY": "1"},
        )
        forked = Path(with_fork["DXVK_CONFIG_FILE"]).read_text()

        self.assertNotIn("dxvk.lowLatencyOffset", stock)
        self.assertIn("dxgi.syncInterval", stock)
        self.assertIn("dxvk.lowLatencyOffset", forked)

    def test_each_build_activates_only_the_options_it_implements(self):
        values = {
            "dxgi.tearFree": "True",
            "d3d11.samplerLodBias": "-0.5",
            "dxgi.syncInterval": "1",
        }
        write_renderer_config("7", "dxvk", values, self.config)

        standard = Path(
            write_active_renderer_config(
                "7", "dxvk", ConfigRoots(source=self.config)
            )["DXVK_CONFIG_FILE"]
        ).read_text()
        write_renderer_config("8", "dxvk", values, self.config)
        sarek = Path(
            write_active_renderer_config(
                "8", "dxvk", ConfigRoots(source=self.config), sarek=True
            )["DXVK_CONFIG_FILE"]
        ).read_text()

        self.assertNotIn("dxgi.tearFree", standard)
        self.assertIn("d3d11.samplerLodBias", standard)
        self.assertIn("dxgi.tearFree", sarek)
        self.assertNotIn("d3d11.samplerLodBias", sarek)
        for text in (standard, sarek):
            self.assertIn("dxgi.syncInterval", text)

    def test_an_empty_profile_activates_nothing(self):
        self.assertEqual(write_active_renderer_config("7", "dxvk", ConfigRoots(source=self.config)),
                         {})


class WriteConfigTests(TemporaryConfigTestCase):
    def test_a_saved_profile_records_the_renderer_it_belongs_to(self):
        path = write_renderer_config(
            "7", "dxvk", {"dxvk.deviceFilter": "RADV"}, self.config
        )

        text = path.read_text()
        self.assertIn("# renderer: dxvk", text)
        self.assertTrue(text.endswith("\n"))

    def test_lines_winsteam_cannot_parse_are_carried_forward(self):
        path = renderer_config_path("7", "dxvk", self.config)
        path.parent.mkdir(parents=True)
        path.write_text(
            "# an old comment\n"
            "dxvk.deviceFilter = RADV\n"
            "somethingUnparseable\n"
        )

        write_renderer_config("7", "dxvk", {"dxvk.allowFse": "True"},
                              self.config)

        text = path.read_text()
        self.assertIn("somethingUnparseable", text)
        self.assertIn("dxvk.allowFse = True", text)
        self.assertNotIn("an old comment", text)

    def test_dxwrapper_keeps_its_ini_and_its_backend_file_apart(self):
        path = write_renderer_config(
            "7", "dxwrapper",
            {"dxwrapper.d3d9.EnableVSync": "True", "dxvk.deviceFilter": "RADV"},
            self.config,
        )
        backend = dxwrapper_backend_path("7", self.config)

        self.assertEqual(path.suffix, ".ini")
        self.assertIn("EnableVSync", path.read_text())
        self.assertNotIn("dxvk.deviceFilter", path.read_text())
        self.assertIn("dxvk.deviceFilter = RADV", backend.read_text())
        # dxwrapper reads numeric booleans, so True is stored as 1 and the
        # meaning, not the spelling, is what has to survive the trip.
        restored = read_renderer_config("7", "dxwrapper", self.config)
        self.assertEqual(
            restored, {"dxwrapper.d3d9.EnableVSync": "1", "dxvk.deviceFilter": "RADV"}
        )

        write_renderer_config("7", "dxwrapper", restored, self.config)
        self.assertEqual(
            read_renderer_config("7", "dxwrapper", self.config), restored
        )

    def test_saving_leaves_no_temporary_files_behind(self):
        write_renderer_config("7", "dxwrapper",
                              {"dxwrapper.d3d9.EnableVSync": "True",
                               "dxvk.deviceFilter": "RADV"}, self.config)
        write_active_renderer_config("7", "dxwrapper", ConfigRoots(source=self.config))

        names = sorted(path.name for path in (self.config / "7").iterdir())

        self.assertEqual(
            names,
            ["active-dxvk.conf", "dxwrapper-dxvk.conf", "dxwrapper.ini"],
        )

    def test_an_empty_profile_has_no_file_and_reads_back_as_empty(self):
        """Every Play saves. Two header lines per game that was ever started
        left a directory for each of them that said nothing."""
        path = write_renderer_config("7", "dxvk", {}, self.config)

        self.assertEqual(path, self.config / "7" / "dxvk.conf")
        self.assertFalse(path.exists())
        self.assertEqual(list(self.config.iterdir()), [])
        self.assertEqual(read_renderer_config("7", "dxvk", self.config), {})

    def test_removing_the_last_setting_removes_the_file_and_its_directory(self):
        path = write_renderer_config(
            "7", "dxvk", {"dxvk.deviceFilter": "RADV"}, self.config)
        self.assertTrue(path.is_file())

        write_renderer_config("7", "dxvk", {}, self.config)

        self.assertFalse(path.exists())
        self.assertFalse(path.parent.exists())
        self.assertEqual(read_renderer_config("7", "dxvk", self.config), {})

    def test_an_emptied_profile_leaves_the_games_other_profiles_alone(self):
        kept = write_renderer_config(
            "7", "vkd3d", {"vkd3d.nodxr": "True"}, self.config)
        write_renderer_config(
            "7", "dxvk", {"dxvk.deviceFilter": "RADV"}, self.config)

        write_renderer_config("7", "dxvk", {}, self.config)

        self.assertEqual([path.name for path in (self.config / "7").iterdir()],
                         [kept.name])
        self.assertEqual(read_renderer_config("7", "vkd3d", self.config),
                         {"vkd3d.nodxr": "True"})

    def test_a_line_written_by_hand_keeps_an_otherwise_empty_file(self):
        path = self.config / "7" / "dxvk.conf"
        path.parent.mkdir(parents=True)
        path.write_text("# mine\nnot an assignment\n")

        write_renderer_config("7", "dxvk", {}, self.config)

        self.assertIn("not an assignment", path.read_text())

    def test_an_empty_dxwrapper_profile_has_neither_of_its_files(self):
        write_renderer_config("7", "dxwrapper", {}, self.config)
        self.assertEqual(list(self.config.iterdir()), [])

        write_renderer_config("7", "dxwrapper",
                              {"dxwrapper.d3d9.EnableVSync": "True",
                               "dxvk.deviceFilter": "RADV"}, self.config)
        self.assertEqual(
            sorted(path.name for path in (self.config / "7").iterdir()),
            ["dxwrapper-dxvk.conf", "dxwrapper.ini"])

        write_renderer_config("7", "dxwrapper", {}, self.config)
        self.assertEqual(list(self.config.iterdir()), [])
        self.assertEqual(read_renderer_config("7", "dxwrapper", self.config),
                         {})

    def test_dxwrapper_backend_settings_alone_still_get_both_files(self):
        # The backend file is only read beside the wrapper's own.
        write_renderer_config("7", "dxwrapper",
                              {"dxvk.deviceFilter": "RADV"}, self.config)

        self.assertEqual(read_renderer_config("7", "dxwrapper", self.config),
                         {"dxvk.deviceFilter": "RADV"})


class OverrideControlTests(TemporaryConfigTestCase):
    def test_an_unset_option_is_offered_but_not_applied(self):
        control = OverrideControl(OPTION_BY_KEY["dxvk.allowFse"], None)

        self.assertFalse(control.enabled.isChecked())
        self.assertFalse(control.editor.isEnabled())
        self.assertIsNone(control.value())

    def test_enabling_an_override_makes_its_editor_usable(self):
        control = OverrideControl(OPTION_BY_KEY["dxvk.allowFse"], None)

        control.enabled.setChecked(True)

        self.assertTrue(control.editor.isEnabled())
        self.assertEqual(control.value(), "False")

    def test_a_boolean_is_shown_with_words_whatever_was_saved(self):
        for saved, shown in (
            ("1", "True"), ("true", "True"), ("YES", "True"), ("on", "True"),
            ("0", "False"), ("false", "False"), ("no", "False"),
            ("off", "False"),
        ):
            with self.subTest(saved=saved):
                control = OverrideControl(
                    OPTION_BY_KEY["dxvk.allowFse"], saved
                )
                self.assertIsInstance(control.editor, QComboBox)
                self.assertTrue(control.enabled.isChecked())
                self.assertEqual(control.value(), shown)

    def test_a_saved_value_outside_the_known_choices_is_still_offered(self):
        control = OverrideControl(
            OPTION_BY_KEY["vkbasalt.smaaEdgeDetection"], "depth"
        )

        self.assertEqual(control.value(), "depth")
        self.assertEqual(control.editor.count(), 3)

    def test_a_choice_is_matched_regardless_of_the_case_that_was_saved(self):
        control = OverrideControl(
            OPTION_BY_KEY["vkbasalt.smaaEdgeDetection"], "LUMA"
        )

        self.assertEqual(control.value(), "luma")
        self.assertEqual(control.editor.count(), 2)

    def test_a_free_text_option_uses_a_text_box_and_is_trimmed(self):
        control = OverrideControl(OPTION_BY_KEY["dxvk.deviceFilter"], "  RADV  ")

        self.assertIsInstance(control.editor, QLineEdit)
        self.assertEqual(control.value(), "RADV")

    def test_editing_announces_a_change_exactly_once(self):
        control = OverrideControl(OPTION_BY_KEY["dxvk.deviceFilter"], "RADV")
        seen = []
        control.changed.connect(lambda: seen.append(True))

        control.editor.setText("full")

        self.assertEqual(len(seen), 1)

    def test_toggling_a_choice_announces_a_change(self):
        control = OverrideControl(OPTION_BY_KEY["dxgi.syncInterval"], "0")
        seen = []
        control.changed.connect(lambda: seen.append(True))

        control.editor.setCurrentIndex(2)

        self.assertEqual(len(seen), 1)


class CompatibilityPanelTests(TemporaryConfigTestCase):
    def panel(self, appid="7", renderer="dxvk", **fields):
        panel = RendererCompatibilityPanel()
        panel.load(RendererContext(
            appid,
            renderer,
            fields.get("sarek", False),
            fields.get("game_root"),
            fields.get("environment", {}),
            fields.get("show_other_renderers", False),
        ))
        return panel

    def test_no_renderer_means_no_controls_and_nothing_lost(self):
        panel = RendererCompatibilityPanel()
        panel.load(RendererContext("7", "", False, None, {}))

        self.assertEqual(panel._controls, {})
        self.assertEqual(panel.preserved_note.text(), "")
        self.assertIsNone(panel.save())

    def test_settings_the_current_renderer_cannot_show_are_preserved(self):
        write_renderer_config(
            "7", "dxvk", {"dxvk.deviceFilter": "RADV", "leftover.option": "1"},
            self.config,
        )

        panel = self.panel(show_other_renderers=True)

        self.assertEqual(panel._preserved, {"leftover.option": "1"})
        self.assertIn("1 other saved renderer setting ", panel.preserved_note.text())
        self.assertIn("leftover.option", panel.values())

    def test_settings_that_cannot_be_shown_are_dropped_by_default(self):
        """A setting nobody can see is a setting nobody can un-tick.

        It was written back into the renderer's file on every save and came
        back as soon as its prerequisite was satisfied again, so the game
        could be launched with a setting the panel never displayed.
        """
        write_renderer_config(
            "7", "dxvk", {"dxvk.deviceFilter": "RADV", "leftover.option": "1"},
            self.config,
        )

        panel = self.panel()

        self.assertEqual(panel._preserved, {})
        self.assertNotIn("leftover.option", panel.values())
        self.assertIn("leftover.option", panel.preserved_note.text())
        self.assertIn("will be removed when you save",
                      panel.preserved_note.text())

    def test_what_saving_removes_is_named_in_the_warnings(self):
        write_renderer_config(
            "7", "dxvk", {"leftover.option": "1"}, self.config,
        )

        panel = self.panel()

        self.assertEqual(keys_for(panel.issues(), "Removed on save"),
                         ["leftover.option"])
        # Advisory: it must not colour the Warnings tab as a conflict.
        self.assertEqual({issue.severity for issue in panel.issues()
                          if issue.category == "Removed on save"}, {"unknown"})

    def test_the_preserved_note_is_worded_for_more_than_one_setting(self):
        write_renderer_config(
            "7", "dxvk", {"leftover.one": "1", "leftover.two": "2"},
            self.config,
        )

        panel = self.panel(show_other_renderers=True)

        self.assertIn("2 other saved renderer settings",
                      panel.preserved_note.text())

    def test_unsaved_edits_survive_switching_between_games(self):
        panel = self.panel()
        panel._controls["dxvk.deviceFilter"][1].enabled.setChecked(True)
        panel._controls["dxvk.deviceFilter"][1].editor.setText("full")

        panel.load(RendererContext("8", "dxvk", False, None, {}))
        self.assertIsNone(panel._controls["dxvk.deviceFilter"][1].value())

        panel.load(RendererContext("7", "dxvk", False, None, {}))
        self.assertEqual(panel._controls["dxvk.deviceFilter"][1].value(), "full")

    def test_a_reset_throws_the_unsaved_edits_away(self):
        panel = self.panel()
        panel._controls["dxvk.deviceFilter"][1].enabled.setChecked(True)
        panel._controls["dxvk.deviceFilter"][1].editor.setText("full")

        panel.load(RendererContext("7", "dxvk", False, None, {}), reset=True)

        self.assertIsNone(panel._controls["dxvk.deviceFilter"][1].value())

    def test_an_environment_change_that_adds_options_rebuilds_the_form(self):
        panel = self.panel()
        self.assertNotIn("dxvk.framePace", panel._controls)

        panel.update_environment({"PROTON_DXVK_LOWLATENCY": "1"}, False)

        self.assertIn("dxvk.framePace", panel._controls)

    def test_an_environment_change_that_changes_nothing_keeps_the_form(self):
        panel = self.panel()
        before = list(panel._controls)

        panel.update_environment({"MANGOHUD": "1"}, False)

        self.assertEqual(list(panel._controls), before)

    def test_an_environment_change_before_any_profile_is_harmless(self):
        panel = RendererCompatibilityPanel()

        panel.update_environment({"PROTON_DXVK_LOWLATENCY": "1"}, False)

        self.assertEqual(panel._controls, {})

    def test_dxwrapper_controls_are_grouped_by_their_ini_section(self):
        panel = self.panel(renderer="dxwrapper")

        groups = set(panel._search_groups)

        self.assertIn("dxwrapper [DirectDraw to Direct3D 9]", groups)
        self.assertIn("dxwrapper [Direct3D 9]", groups)
        self.assertIn("dxwrapper [General]", groups)
        self.assertIn("DXVK", groups)

    def test_a_profile_that_is_not_on_screen_is_read_from_disk(self):
        write_renderer_config("7", "vkd3d", {"vkd3d.nodxr": "True"},
                              self.config)
        panel = self.panel(renderer="dxvk", show_other_renderers=True)

        self.assertEqual(panel._profile_values("vkd3d"),
                         {"vkd3d.nodxr": "True"})

    def test_a_profile_for_no_game_at_all_has_no_values(self):
        panel = RendererCompatibilityPanel()
        panel.load(RendererContext("", "dxvk", False, None, {}))

        self.assertEqual(panel._profile_values("vkd3d"), {})

    def test_saving_a_game_with_no_settings_writes_nothing(self):
        """What Play does for a game nobody has configured."""
        panel = self.panel()

        path = panel.save()

        self.assertEqual(path, self.config / "7" / "dxvk.conf")
        self.assertEqual(list(self.config.iterdir()), [])

    def test_saving_without_a_game_or_renderer_writes_nothing(self):
        panel = RendererCompatibilityPanel()
        panel.load(RendererContext("", "dxvk", False, None, {}))

        self.assertIsNone(panel.save())
        self.assertEqual(list(self.config.iterdir()), [])

    def test_issues_cover_the_form_the_saved_file_and_the_environment(self):
        path = renderer_config_path("7", "dxvk", self.config)
        path.parent.mkdir(parents=True)
        path.write_text(
            "dxgi.enableHDR = True\n"
            "dxgi.enableHDR = False\n"
            "leftover.option = 1\n"
        )
        panel = self.panel(
            environment={"DXVK_HDR": "1"}, show_other_renderers=True
        )

        found = panel.issues()

        self.assertIn("Repeated renderer setting",
                      {issue.category for issue in found})
        self.assertIn("Unknown renderer option",
                      {issue.category for issue in found})
        self.assertEqual(keys_for(found, "Duplicate renderer setting"),
                         ["DXVK_HDR"])

    def test_issues_include_the_games_own_dxvk_conf(self):
        game = self.root / "Game"
        game.mkdir()
        (game / "dxvk.conf").write_text(
            "dxvk.deviceFilter = RADV\n"
            "dxvk.notAThing = 1\n"
            "stray line\n"
        )
        write_renderer_config("7", "dxvk", {"dxvk.deviceFilter": "RADV"}, self.config)
        panel = self.panel(game_root=game)

        found = panel.issues()

        self.assertEqual(keys_for(found, "Duplicate renderer setting"),
                         ["dxvk.deviceFilter"])
        self.assertIn("Unrecognized renderer line",
                      {issue.category for issue in found})
        self.assertIn("dxvk.notAThing",
                      keys_for(found, "Unknown renderer option"))

    def test_a_renderer_without_a_dxvk_backend_ignores_the_games_conf(self):
        game = self.root / "Game"
        game.mkdir()
        (game / "dxvk.conf").write_text("dxvk.notAThing = 1\n")
        panel = self.panel(renderer="vkd3d", game_root=game)

        self.assertEqual(panel.issues(), [])

    def test_no_renderer_means_nothing_to_warn_about(self):
        panel = RendererCompatibilityPanel()
        panel.load(RendererContext("7", "", False, None, {}))

        self.assertEqual(panel.issues(), [])

    def test_edits_to_another_profile_are_saved_with_the_active_one(self):
        panel = self.panel(renderer="dxvk", show_other_renderers=True)
        index = panel.renderer_picker.findData("vkd3d")
        panel.renderer_picker.setCurrentIndex(index)
        panel._controls["vkd3d.nodxr"][1].enabled.setChecked(True)

        panel.save()

        self.assertEqual(read_renderer_config("7", "vkd3d", self.config),
                         {"vkd3d.nodxr": "False"})
        # The active profile was saved too, and with nothing in it that
        # means no file.
        self.assertEqual(
            [path.name for path in (self.config / "7").iterdir()],
            ["vkd3d.conf"])


class WarningsPanelTests(TemporaryConfigTestCase):
    def test_findings_are_grouped_by_severity_and_category(self):
        panel = RendererWarningsPanel()
        issues = [
            ConfigIssue("conflict", "Frame limiter conflict",
                        "dxvk.maxFrameRate", "Two limiters."),
            ConfigIssue("conflict", "Frame limiter conflict",
                        "dxgi.maxFrameRate", "Two limiters."),
            ConfigIssue("unknown", "Unknown renderer option",
                        "dxvk.notAThing", "Not read."),
        ]

        groups = panel.set_issues(issues)

        self.assertEqual(
            sorted(groups),
            [("conflict", "Frame limiter conflict"),
             ("unknown", "Unknown renderer option")],
        )
        self.assertEqual(len(groups[("conflict", "Frame limiter conflict")]), 2)

    def test_a_repeated_key_is_listed_once_but_every_reason_is_kept(self):
        panel = RendererWarningsPanel()

        panel.set_issues([
            ConfigIssue("conflict", "Invalid renderer value", "dxvk.framePace",
                        "Use a supported mode."),
            ConfigIssue("conflict", "Invalid renderer value", "dxvk.framePace",
                        "Sarek has no VRR pacing."),
        ])

        labels = [
            panel.box.itemAt(index).widget()
            for index in range(panel.box.count())
            if panel.box.itemAt(index).widget()
        ]
        self.assertEqual(labels[1].text(), "dxvk.framePace")
        self.assertIn("Use a supported mode.", labels[0].toolTip())
        self.assertIn("Sarek has no VRR pacing.", labels[0].toolTip())

    def test_severity_selects_the_visual_tone(self):
        panel = RendererWarningsPanel()

        panel.set_issues([
            ConfigIssue("conflict", "Renderer mismatch", "a", "One."),
            ConfigIssue("unknown", "Unknown renderer option", "b", "Two."),
        ])

        tones = [
            panel.box.itemAt(index).widget().property("tone")
            for index in range(panel.box.count())
            if panel.box.itemAt(index).widget()
        ]
        self.assertEqual(tones[0], "warning")
        self.assertEqual(tones[2], "unknown")

    def test_a_second_update_deletes_the_labels_of_the_first(self):
        from PyQt6 import sip
        from PyQt6.QtCore import QCoreApplication, QEvent
        panel = RendererWarningsPanel()
        panel.set_issues([
            ConfigIssue("conflict", "Renderer mismatch", "a", "One."),
        ])
        first = [panel.box.itemAt(index).widget()
                 for index in range(panel.box.count())
                 if panel.box.itemAt(index).widget()]

        panel.set_issues([])
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)

        self.assertEqual(len(first), 2)
        self.assertTrue(all(sip.isdeleted(label) for label in first))

    def test_conflicts_come_first_and_each_heading_names_its_severity(self):
        from PyQt6.QtCore import Qt
        panel = RendererWarningsPanel()

        groups = panel.set_issues([
            ConfigIssue("unknown", "Unknown renderer option", "<b>odd</b>", "Not read."),
            ConfigIssue("conflict", "Frame limiter conflict", "dxvk.maxFrameRate", "Two."),
        ])

        labels = [panel.box.itemAt(index).widget()
                  for index in range(panel.box.count())
                  if panel.box.itemAt(index).widget()]
        self.assertEqual(
            [label.text() for label in labels],
            ["Conflict: Frame limiter conflict", "dxvk.maxFrameRate",
             "Unrecognised: Unknown renderer option", "<b>odd</b>"],
        )
        self.assertEqual(list(groups), [("conflict", "Frame limiter conflict"),
                                        ("unknown", "Unknown renderer option")])
        for label in labels:
            self.assertEqual(label.textFormat(), Qt.TextFormat.PlainText)

    def test_a_second_update_unparents_the_labels_of_the_first_at_once(self):
        """Before the deletion runs, an old label that still has its parent
        is painted over the new ones."""
        panel = RendererWarningsPanel()
        panel.set_issues([
            ConfigIssue("conflict", "Renderer mismatch", "a", "One."),
        ])
        first = [panel.box.itemAt(index).widget()
                 for index in range(panel.box.count())
                 if panel.box.itemAt(index).widget()]

        panel.set_issues([
            ConfigIssue("unknown", "Unknown renderer option", "b", "Two."),
        ])

        self.assertEqual(len(first), 2)
        self.assertEqual([label for label in first if label.parent() is not None], [])

    def test_a_second_update_replaces_the_previous_warnings(self):
        panel = RendererWarningsPanel()
        panel.set_issues([
            ConfigIssue("conflict", "Renderer mismatch", "a", "One."),
        ])

        panel.set_issues([])

        widgets = [
            panel.box.itemAt(index).widget()
            for index in range(panel.box.count())
        ]
        self.assertEqual([widget for widget in widgets if widget], [])


if __name__ == "__main__":
    unittest.main()


class AdapterGroupingTests(TemporaryConfigTestCase):
    """A heading per thing that reads the settings, not per key prefix.

    dxvk.hud.* shares its first word with the rest of DXVK but is a separate
    overlay with its own output, and under one "DXVK" heading there was no way
    to tell which rows belonged to which.
    """

    def _groups(self, renderer, environment=None):
        panel = RendererCompatibilityPanel()
        self.addCleanup(panel.deleteLater)
        panel.load(RendererContext(
            "7", renderer, False, None, environment or {}, False,
        ))
        seen = []
        for _row, _searchable, group in panel._search_rows:
            if not seen or seen[-1] != group:
                seen.append(group)
        return seen

    def test_the_hud_gets_a_heading_of_its_own(self):
        groups = self._groups("dxvk", {"DXVK_HUD": "1"})

        self.assertIn("DXVK HUD", groups)
        self.assertIn("DXVK", groups)
        self.assertNotEqual(groups.index("DXVK"), groups.index("DXVK HUD"))

    def test_each_heading_covers_one_contiguous_run_of_rows(self):
        for renderer, environment in (
            ("dxvk", {"DXVK_HUD": "1"}),
            ("vulkan", {"ENABLE_VKBASALT": "1"}),
            ("d3d9", {"DXVK_HUD": "1"}),
        ):
            with self.subTest(renderer=renderer):
                groups = self._groups(renderer, environment)

                self.assertEqual(len(groups), len(set(groups)), groups)

    def test_the_layer_adapters_are_named_after_the_layer(self):
        self.assertIn("vkBasalt", self._groups(
            "vulkan", {"ENABLE_VKBASALT": "1"}
        ))
        self.assertIn("OptiScaler", self._groups(
            "dxvk", {"PROTON_USE_OPTISCALER": "1"}
        ))
