import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from winsteam_env_validation import (
    CONFLICT,
    UNKNOWN,
    EnvEntry,
    EnvIssue,
    effective_env_values,
    serialize_env_entries,
    validate_environment,
)


def _entries(pairs, source="game"):
    return [
        EnvEntry(key, value, source, row)
        for row, (key, value) in enumerate(pairs)
    ]


def _check(pairs, renderer="", vendor="", bitness=None):
    return validate_environment(_entries(pairs), renderer, vendor, bitness)


def _marks(issues):
    return {(issue.category, issue.entry.key) for issue in issues}


def _reasons(issues, key):
    return [issue.reason for issue in issues if issue.entry.key == key]


class EnvironmentPolicyRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_issue_rejects_a_severity_outside_the_documented_pair(self):
        entry = EnvEntry("DXVK_HDR", "1", "game", 0)

        for severity in ("warning", "error", "", "CONFLICT"):
            with self.assertRaisesRegex(ValueError, "environment severity"):
                EnvIssue(severity, "Whatever", entry, "reason")

        self.assertEqual(EnvIssue(CONFLICT, "c", entry, "r").severity, CONFLICT)
        self.assertEqual(EnvIssue(UNKNOWN, "c", entry, "r").severity, UNKNOWN)

    def test_disabling_other_process_window_rendering_is_rejected(self):
        issues = _check([("WINE_DISABLE_VULKAN_OPWR", "1")])

        self.assertEqual(
            _marks(issues),
            {("Window rendering conflict", "WINE_DISABLE_VULKAN_OPWR")},
        )
        # The variable only removes the shared window path when it is on, so
        # leaving it explicitly off is a valid way to document the choice.
        self.assertEqual(_check([("WINE_DISABLE_VULKAN_OPWR", "0")]), [])

    def test_sdl_controller_paths_are_rejected(self):
        for key in ("PROTON_USE_SDL", "PROTON_PREFER_SDL"):
            issues = _check([(key, "1")])

            self.assertEqual(
                _marks(issues), {("Controller input conflict", key)}
            )
            self.assertIn("hidraw", issues[0].reason)
            self.assertEqual(_check([(key, "off")]), [])

    def test_unscoped_hidraw_is_rejected_but_a_scoped_id_is_kept(self):
        issues = _check([("PROTON_ENABLE_HIDRAW", "1")])

        self.assertEqual(
            _marks(issues), {("Controller input conflict", "PROTON_ENABLE_HIDRAW")}
        )
        # A vendor and product ID scopes raw HID to one device, which is the
        # form the settings screen writes.
        self.assertEqual(
            _check([("PROTON_ENABLE_HIDRAW", "0x054c/0x0ce6")]), []
        )

    def test_the_same_assignment_twice_is_reported_once(self):
        issues = _check([("PROTON_USE_SDL", "1"), ("PROTON_USE_SDL", "1")])
        repeated = [
            EnvEntry("PROTON_USE_SDL", "1", "game", 0),
            EnvEntry("PROTON_USE_SDL", "1", "game", 0),
        ]

        self.assertEqual(len(validate_environment(repeated, "")), 1)
        # Distinct rows are distinct entries, so both rows stay addressable.
        self.assertEqual(len(issues), 2)

    def test_hdr_enable_and_disable_are_reported_as_one_group(self):
        issues = _check([("DXVK_HDR", "1"), ("DXVK_NO_HDR", "1")], "dxvk", "amd")

        self.assertEqual(
            _marks(issues),
            {("HDR conflict", "DXVK_HDR"), ("HDR conflict", "DXVK_NO_HDR")},
        )
        # A single member of the group is a normal setting.
        self.assertEqual(_check([("DXVK_HDR", "1")], "dxvk", "amd"), [])


class EnvironmentRendererRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_d3d8_frontend_switch_needs_the_d3d8_renderer(self):
        self.assertEqual(_check([("PROTON_DXVK_D3D8", "1")], "d3d8"), [])

        issues = _check([("PROTON_DXVK_D3D8", "1")], "d3d9")

        self.assertEqual(
            _marks(issues), {("Renderer mismatch", "PROTON_DXVK_D3D8")}
        )
        self.assertIn("Direct3D 8", issues[0].reason)

    def test_low_latency_layer_is_only_read_by_native_vulkan_games(self):
        self.assertEqual(_check([("LOW_LATENCY_LAYER", "1")], "vulkan"), [])

        issues = _check([("LOW_LATENCY_LAYER", "1")], "dxvk")

        self.assertEqual(
            _marks(issues), {("Renderer mismatch", "LOW_LATENCY_LAYER")}
        )
        # Turning the layer off cannot affect a DirectX renderer either way.
        self.assertEqual(_check([("LOW_LATENCY_LAYER", "0")], "dxvk"), [])

    def test_nvapi_variables_need_a_directx_renderer(self):
        self.assertEqual(
            _check([("DXVK_NVAPI_LOG_LEVEL", "info")], "dxvk", "nvidia"), []
        )

        issues = _check([("DXVK_NVAPI_LOG_LEVEL", "info")], "vulkan", "nvidia")

        self.assertEqual(
            _marks(issues), {("Renderer mismatch", "DXVK_NVAPI_LOG_LEVEL")}
        )

    def test_the_reflex_layer_is_also_available_to_native_vulkan(self):
        self.assertEqual(
            _check([("DXVK_NVAPI_VKREFLEX", "1")], "vulkan", "nvidia"), []
        )

        issues = _check([("DXVK_NVAPI_VKREFLEX", "1")], "opengl", "nvidia")

        self.assertEqual(
            _marks(issues), {("Renderer mismatch", "DXVK_NVAPI_VKREFLEX")}
        )

    def test_proton_frame_rate_needs_a_directx_renderer(self):
        self.assertEqual(_check([("PROTON_FRAME_RATE", "60")], "dxvk"), [])

        issues = _check([("PROTON_FRAME_RATE", "60")], "opengl")

        self.assertEqual(
            _marks(issues), {("Renderer mismatch", "PROTON_FRAME_RATE")}
        )
        self.assertIn("protonfixes", issues[0].reason)

    def test_sarek_only_switches_need_a_dxvk_family_renderer(self):
        paired = [("PROTON_DXVK_SAREK", "1"), ("DXVK_ALL_CORES", "1")]

        self.assertEqual(_check(paired, "dxvk"), [])

        issues = _check(paired, "vkd3d")

        self.assertIn(
            ("Sarek renderer mismatch", "DXVK_ALL_CORES"), _marks(issues)
        )

    def test_amd_only_variables_flag_an_nvidia_gpu(self):
        self.assertEqual(_check([("RADV_PERFTEST", "gpl")], "vulkan", "amd"), [])

        issues = _check([("RADV_PERFTEST", "gpl")], "vulkan", "nvidia")

        self.assertEqual(_marks(issues), {("GPU requirement", "RADV_PERFTEST")})
        self.assertIn("NVIDIA", issues[0].reason)


class EnvironmentValueRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_values_containing_whitespace_are_rejected(self):
        # Launch options are stored as one space-separated line, so a value
        # carrying a space would be split into two broken tokens on reload.
        for value in ("d3d11=n, b", "a\tb", "trailing "):
            issues = validate_environment(
                [EnvEntry("WINEDLLOVERRIDES", value, "game", 0)], ""
            )

            self.assertEqual(
                _marks(issues), {("Invalid value", "WINEDLLOVERRIDES")}
            )

    def test_values_may_contain_equals_signs_and_non_ascii_text(self):
        self.assertEqual(
            validate_environment(
                [
                    EnvEntry("WINEDLLOVERRIDES", "d3d11=n,b", "game", 0),
                    EnvEntry("WINE_WMCLASS", "Café", "game", 1),
                ],
                "",
            ),
            [],
        )

    def test_cloak_occluder_modes_are_checked(self):
        for value in ("off", "cover", "fs", "always"):
            self.assertEqual(_check([("PROTON_CLOAK_OCCLUDERS", value)]), [])

        issues = _check([("PROTON_CLOAK_OCCLUDERS", "maybe")])

        self.assertEqual(
            _marks(issues), {("Invalid value", "PROTON_CLOAK_OCCLUDERS")}
        )

    def test_dxvk_frame_pace_modes_are_checked(self):
        with_fork = ("PROTON_DXVK_LOWLATENCY", "1")
        for value in ("low-latency", "min-latency", "max-frame-latency",
                      "low-latency-vrr-240"):
            self.assertEqual(
                _check([with_fork, ("DXVK_FRAME_PACE", value)], "dxvk"), []
            )

        issues = _check([with_fork, ("DXVK_FRAME_PACE", "turbo")], "dxvk")

        self.assertEqual(
            _marks(issues), {("Invalid value", "DXVK_FRAME_PACE")}
        )

    def test_frame_rate_caps_must_be_non_negative_numbers(self):
        for value in ("0", "59.94", "240"):
            self.assertEqual(_check([("DXVK_FRAME_RATE", value)]), [])

        for value in ("fast", "-1", "", "nan", "inf"):
            issues = _check([("DXVK_FRAME_RATE", value)])

            self.assertEqual(
                _marks(issues), {("Invalid value", "DXVK_FRAME_RATE")}
            )

    def test_vkd3d_low_latency_offset_range_is_enforced(self):
        fork = ("PROTON_VKD3D_LOWLATENCY", "1")
        for value in ("0", "250", "500"):
            self.assertEqual(
                _check([fork, ("VKD3D_LOW_LATENCY_OFFSET", value)], "vkd3d"), []
            )

        for value in ("501", "-1", "half", "1.5"):
            issues = _check(
                [fork, ("VKD3D_LOW_LATENCY_OFFSET", value)], "vkd3d"
            )

            self.assertIn(
                ("Invalid value", "VKD3D_LOW_LATENCY_OFFSET"), _marks(issues)
            )

    def test_vkd3d_swapchain_latency_frames_range_is_enforced(self):
        for value in ("1", "8", "16"):
            self.assertEqual(
                _check([("VKD3D_SWAPCHAIN_LATENCY_FRAMES", value)], "vkd3d"), []
            )

        for value in ("0", "17", "two"):
            issues = _check([("VKD3D_SWAPCHAIN_LATENCY_FRAMES", value)], "vkd3d")

            self.assertEqual(
                _marks(issues),
                {("Invalid value", "VKD3D_SWAPCHAIN_LATENCY_FRAMES")},
            )

    def test_low_latency_layer_switches_need_zero_or_one(self):
        layer = ("LOW_LATENCY_LAYER", "1")
        self.assertEqual(
            _check([layer, ("LOW_LATENCY_LAYER_REFLEX", "1")], "vulkan"), []
        )

        issues = _check(
            [layer, ("LOW_LATENCY_LAYER_REFLEX", "yes")], "vulkan"
        )

        self.assertEqual(
            _marks(issues), {("Invalid value", "LOW_LATENCY_LAYER_REFLEX")}
        )

    def test_sarek_switches_need_zero_or_one(self):
        sarek = ("PROTON_DXVK_SAREK", "1")
        self.assertEqual(
            _check([sarek, ("DXVK_PERF_EVENTS", "1")], "dxvk"), []
        )

        issues = _check([sarek, ("DXVK_PERF_EVENTS", "on")], "dxvk")

        self.assertEqual(
            _marks(issues), {("Invalid value", "DXVK_PERF_EVENTS")}
        )

    def test_vkd3d_debug_channels_are_checked(self):
        for value in ("none", "err", "info", "fixme", "warn", "trace"):
            self.assertEqual(_check([("VKD3D_DEBUG", value)], "vkd3d"), [])

        issues = _check([("VKD3D_DEBUG", "verbose")], "vkd3d")

        self.assertEqual(_marks(issues), {("Invalid value", "VKD3D_DEBUG")})

    def test_fullscreen_fsr_switch_and_quality_mode_are_checked(self):
        for value in ("0", "1", "lite"):
            self.assertEqual(_check([("WINE_FULLSCREEN_FSR", value)]), [])

        self.assertEqual(
            _marks(_check([("WINE_FULLSCREEN_FSR", "on")])),
            {("Invalid value", "WINE_FULLSCREEN_FSR")},
        )

        enabled = ("WINE_FULLSCREEN_FSR", "1")
        for value in ("0", "ultra", "quality", "balanced", "performance"):
            self.assertEqual(
                _check([enabled, ("WINE_FULLSCREEN_FSR_MODE", value)]), []
            )

        self.assertEqual(
            _marks(_check([enabled, ("WINE_FULLSCREEN_FSR_MODE", "cinematic")])),
            {("Invalid value", "WINE_FULLSCREEN_FSR_MODE")},
        )

    def test_fsr_sharpening_strength_stays_inside_its_documented_range(self):
        enabled = ("WINE_FULLSCREEN_FSR", "1")
        key = "WINE_FULLSCREEN_FSR_STRENGTH"
        for value in ("0", "5", "10"):
            self.assertEqual(_check([enabled, (key, value)]), [])

        for value in ("11", "-1", "sharp", "2.5"):
            self.assertEqual(
                _marks(_check([enabled, (key, value)])),
                {("Invalid value", key)},
            )

    def test_custom_fsr_resolution_rejects_malformed_geometry(self):
        enabled = ("WINE_FULLSCREEN_FSR", "1")
        key = "WINE_FULLSCREEN_FSR_CUSTOM_MODE"
        for value in ("2880x2160", "1280X720"):
            self.assertEqual(_check([enabled, (key, value)]), [])

        for value in ("2880*2160", "0x2160", "2880x", "2880x2160x1", "x"):
            self.assertEqual(
                _marks(_check([enabled, (key, value)])),
                {("Invalid value", key)},
            )


class RendererConfigValueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_dxvk_config_options_need_a_name_and_a_value(self):
        for value in ("dxgi.maxFrameRate", "dxgi.maxFrameRate=", "=60"):
            issues = _check([("DXVK_CONFIG", value)], "dxvk")

            self.assertEqual(_marks(issues), {("Invalid value", "DXVK_CONFIG")})
            self.assertIn("name=value", issues[0].reason)

    def test_dxvk_config_frame_caps_must_be_numbers(self):
        self.assertEqual(
            _check([("DXVK_CONFIG", "dxgi.maxFrameRate=0")], "dxvk"), []
        )

        issues = _check([("DXVK_CONFIG", "dxgi.maxFrameRate=fast")], "dxvk")

        self.assertEqual(_marks(issues), {("Invalid value", "DXVK_CONFIG")})
        self.assertIn("non-negative frame rate", issues[0].reason)

    def test_wined3d_config_reports_malformed_and_unknown_options(self):
        malformed = _check([("WINE_D3D_CONFIG", "csmt")], "opengl")

        self.assertEqual(_marks(malformed), {("Invalid value", "WINE_D3D_CONFIG")})
        self.assertIn("name=value", malformed[0].reason)

        unknown = _check([("WINE_D3D_CONFIG", "turbo=1")], "opengl")

        self.assertEqual(_marks(unknown), {("Invalid value", "WINE_D3D_CONFIG")})
        self.assertIn("'turbo'", unknown[0].reason)

    def test_wined3d_dword_options_accept_decimal_and_hexadecimal(self):
        self.assertEqual(
            _check(
                [("WINE_D3D_CONFIG", "csmt=0x1,MaxVersionGL=46,SampleCount=4")],
                "opengl",
            ),
            [],
        )

        issues = _check([("WINE_D3D_CONFIG", "csmt=maybe")], "opengl")

        self.assertEqual(_marks(issues), {("Invalid value", "WINE_D3D_CONFIG")})
        self.assertIn("whole number", issues[0].reason)

    def test_wined3d_pci_ids_are_range_checked(self):
        self.assertEqual(
            _check(
                [("WINE_D3D_CONFIG", "VideoPciVendorID=0x10de,VideoPciDeviceID=0")],
                "opengl",
            ),
            [],
        )

        for value in ("0x10000", "-1", "zz"):
            issues = _check(
                [("WINE_D3D_CONFIG", f"VideoPciDeviceID={value}")], "opengl"
            )

            self.assertEqual(
                _marks(issues), {("Invalid value", "WINE_D3D_CONFIG")}
            )
            self.assertIn("0 through 0xffff", issues[0].reason)

    def test_wined3d_video_memory_needs_a_positive_size(self):
        for value in ("0", "-4096", "many"):
            issues = _check(
                [("WINE_D3D_CONFIG", f"VideoMemorySize={value}")], "opengl"
            )

            self.assertEqual(
                _marks(issues), {("Invalid value", "WINE_D3D_CONFIG")}
            )
            self.assertIn("positive whole number of MiB", issues[0].reason)

    def test_case_sensitive_wined3d_enum_is_reported_by_name(self):
        self.assertEqual(
            _check([("WINE_D3D_CONFIG", "CheckFloatConstants=enabled")], "opengl"),
            [],
        )

        issues = _check(
            [("WINE_D3D_CONFIG", "CheckFloatConstants=Enabled")], "opengl"
        )

        self.assertEqual(_marks(issues), {("Invalid value", "WINE_D3D_CONFIG")})
        self.assertIn("case-sensitive", issues[0].reason)


class EnvironmentNameAndDuplicateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_invalid_variable_names_stop_further_checks(self):
        for key in ("2FAST", "DXVK-HDR", "", "DXVK HDR", "dxvk.hdr", "é"):
            issues = validate_environment(
                [EnvEntry(key, "1", "game", 0)], "dxvk", "nvidia"
            )

            self.assertEqual(
                [issue.category for issue in issues], ["Invalid assignment"]
            )
            self.assertEqual(issues[0].severity, CONFLICT)

    def test_a_lowercase_but_well_formed_name_is_merely_unknown(self):
        issues = validate_environment(
            [EnvEntry("dxvk_hdr", "1", "game", 0)], "dxvk", "nvidia"
        )

        self.assertEqual([issue.severity for issue in issues], [UNKNOWN])
        self.assertEqual(issues[0].category, "Unknown variable")

    def test_conflicting_values_name_the_game_settings_without_a_row(self):
        entries = [
            EnvEntry("DXVK_HUD", "fps", "global"),
            EnvEntry("DXVK_HUD", "devinfo", "game"),
        ]

        issues = validate_environment(entries, "dxvk", "amd")

        self.assertEqual(
            {issue.category for issue in issues}, {"Conflicting values"}
        )
        reason = issues[0].reason
        self.assertIn("global settings sets 'fps'", reason)
        self.assertIn("game settings sets 'devinfo'", reason)
        self.assertIn("last assignment from game settings wins", reason)

    def test_every_duplicate_row_is_reported_and_the_last_one_wins(self):
        entries = [
            EnvEntry("DXVK_HUD", "fps", "global"),
            EnvEntry("DXVK_HUD", "devinfo", "game", 0),
            EnvEntry("DXVK_HUD", "0", "game", 1),
        ]

        issues = validate_environment(entries, "dxvk", "amd")

        self.assertEqual({issue.entry for issue in issues}, set(entries))
        self.assertIn("game row 2", issues[0].reason)
        self.assertEqual(effective_env_values(entries), {"DXVK_HUD": "0"})
        self.assertEqual(
            serialize_env_entries(entries),
            "DXVK_HUD=fps DXVK_HUD=devinfo DXVK_HUD=0",
        )

    def test_aliases_that_agree_are_not_reported_as_a_conflict(self):
        for values in (("1", "1"), ("0", "off"), ("1", "enabled")):
            entries = [
                EnvEntry("PROTON_ENABLE_WAYLAND", values[0], "global"),
                EnvEntry("PROTON_USE_WAYLAND", values[1], "game", 0),
            ]

            self.assertEqual(validate_environment(entries, ""), [])


class EnvironmentCombinationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_disabling_nvapi_conflicts_with_an_enabled_nvapi_feature(self):
        issues = _check(
            [("PROTON_DISABLE_NVAPI", "1"), ("DXVK_ENABLE_NVAPI", "1")],
            "dxvk",
            "nvidia",
        )

        self.assertEqual(
            _marks(issues),
            {
                ("NVAPI conflict", "PROTON_DISABLE_NVAPI"),
                ("NVAPI conflict", "DXVK_ENABLE_NVAPI"),
            },
        )
        self.assertIn("turns off the NVAPI path", issues[0].reason)

    def test_hiding_the_nvidia_gpu_conflicts_with_a_dlss_feature(self):
        issues = _check(
            [("PROTON_HIDE_NVIDIA_GPU", "1"), ("PROTON_DLSS_UPGRADE", "1")],
            "dxvk",
            "nvidia",
        )

        self.assertEqual(
            _marks(issues),
            {
                ("NVAPI conflict", "PROTON_HIDE_NVIDIA_GPU"),
                ("NVAPI conflict", "PROTON_DLSS_UPGRADE"),
            },
        )
        self.assertIn("reports the GPU as AMD", issues[0].reason)

    def test_sarek_rejects_the_legacy_async_switch(self):
        issues = _check(
            [("PROTON_DXVK_SAREK", "1"), ("DXVK_ASYNC", "1")], "dxvk"
        )

        self.assertEqual(
            _marks(issues),
            {
                ("Sarek compilation conflict", "PROTON_DXVK_SAREK"),
                ("Sarek compilation conflict", "DXVK_ASYNC"),
            },
        )
        self.assertIn("DXVK_DISABLE_DYASYNC=1", issues[0].reason)

    def test_sarek_reports_both_missing_ddraw_features_at_once(self):
        issues = _check(
            [
                ("PROTON_DXVK_SAREK", "1"),
                (
                    "DXVK_CONFIG",
                    "ddraw.emulateFSAA=True;ddraw.supportR3G3B2=true;junk",
                ),
            ],
            "d7vk",
        )
        limitation = [
            issue for issue in issues
            if issue.category == "Sarek D7VK limitation"
        ]

        self.assertEqual(
            {issue.entry.key for issue in limitation},
            {"PROTON_DXVK_SAREK", "DXVK_CONFIG"},
        )
        self.assertIn("application-controlled FSAA", limitation[0].reason)
        self.assertIn("R3G3B2 8-bit surfaces", limitation[0].reason)
        # The bare token is still reported as a malformed option.
        self.assertTrue(
            any("'junk'" in reason for reason in _reasons(issues, "DXVK_CONFIG"))
        )

    def test_the_no_32_bit_nvidia_layout_needs_an_enabled_library(self):
        issues = _check([("PROTON_NVIDIA_LIBS_NO_32BIT", "1")], "", "nvidia")

        self.assertEqual(
            _marks(issues),
            {("Missing prerequisite", "PROTON_NVIDIA_LIBS_NO_32BIT")},
        )

    def test_low_latency_dxvk_rejects_async_enabled_through_the_config(self):
        issues = _check(
            [("PROTON_DXVK_LOWLATENCY", "1"), ("DXVK_CONFIG", "dxvk.enableAsync=True")],
            "dxvk",
        )

        self.assertEqual(
            {issue.entry.key for issue in issues
             if issue.category == "DXVK compilation conflict"},
            {"PROTON_DXVK_LOWLATENCY", "DXVK_CONFIG"},
        )

    def test_disabling_the_fullscreen_hack_alone_is_accepted(self):
        # Nothing else configures the virtual fullscreen path here, so turning
        # it off is a complete and consistent request.
        self.assertEqual(
            _check([("WINE_DISABLE_FULLSCREEN_HACK", "1")], "dxvk", "amd"), []
        )


class NvapiBlockerTests(unittest.TestCase):
    def test_hiding_the_nvidia_gpu_conflicts_with_forcing_nvapi(self):
        issues = _check([("PROTON_HIDE_NVIDIA_GPU", "1"),
                         ("PROTON_FORCE_NVAPI", "1")])

        self.assertIn(("NVAPI conflict", "PROTON_FORCE_NVAPI"), _marks(issues))
        self.assertIn(("NVAPI conflict", "PROTON_HIDE_NVIDIA_GPU"),
                      _marks(issues))

    def test_the_two_nvapi_predicates_agree_about_the_same_option(self):
        # The Sarek rule already treats PROTON_FORCE_NVAPI as an NVAPI
        # feature; the blocker rule used to disagree.
        sarek = _check([("PROTON_DXVK_SAREK", "1"),
                        ("PROTON_FORCE_NVAPI", "1")], renderer="dxvk")
        hidden = _check([("PROTON_HIDE_NVIDIA_GPU", "1"),
                         ("PROTON_FORCE_NVAPI", "1")], renderer="dxvk")

        self.assertTrue(_reasons(sarek, "PROTON_FORCE_NVAPI"))
        self.assertTrue(_reasons(hidden, "PROTON_FORCE_NVAPI"))

    def test_disabling_and_forcing_nvapi_is_still_reported_once(self):
        issues = _check([("PROTON_DISABLE_NVAPI", "1"),
                         ("PROTON_FORCE_NVAPI", "1")])

        self.assertEqual(len(_reasons(issues, "PROTON_FORCE_NVAPI")), 1)


class HidrawConflictTests(unittest.TestCase):
    def test_enabling_and_disabling_raw_hid_at_once_is_a_conflict(self):
        issues = _check([("PROTON_ENABLE_HIDRAW", "0x28de/0x1142"),
                         ("PROTON_DISABLE_HIDRAW", "1")])

        self.assertIn(("Controller input conflict", "PROTON_ENABLE_HIDRAW"),
                      _marks(issues))
        self.assertIn(("Controller input conflict", "PROTON_DISABLE_HIDRAW"),
                      _marks(issues))

    def test_either_one_alone_draws_no_conflict(self):
        for pairs in ([("PROTON_ENABLE_HIDRAW", "0x28de/0x1142")],
                      [("PROTON_DISABLE_HIDRAW", "1")]):
            with self.subTest(pairs=pairs):
                categories = {category for category, _key in _marks(_check(pairs))}
                self.assertNotIn("Controller input conflict", categories)


class SyncPrimitiveTests(unittest.TestCase):
    PAIRS = (("PROTON_NO_ESYNC", "WINEESYNC"),
             ("PROTON_NO_FSYNC", "WINEFSYNC"),
             ("PROTON_NO_NTSYNC", "WINENTSYNC"))

    def test_opposite_intents_for_one_switch_are_reported(self):
        for disable_key, enable_key in self.PAIRS:
            with self.subTest(pair=(disable_key, enable_key)):
                issues = _check([(disable_key, "1"), (enable_key, "1")])

                self.assertIn(("Sync primitive conflict", disable_key),
                              _marks(issues))
                self.assertIn(("Sync primitive conflict", enable_key),
                              _marks(issues))

    def test_one_of_the_pair_on_its_own_is_fine(self):
        for disable_key, enable_key in self.PAIRS:
            for pairs in ([(disable_key, "1")], [(enable_key, "1")]):
                with self.subTest(pairs=pairs):
                    categories = {c for c, _k in _marks(_check(pairs))}
                    self.assertNotIn("Sync primitive conflict", categories)


class DuplicateRendererReportTests(unittest.TestCase):
    def test_the_d3d8_frontend_is_reported_once_per_wrong_renderer(self):
        for renderer in ("opengl", "vulkan", "vkd3d", "d3d9"):
            with self.subTest(renderer=renderer):
                reasons = _reasons(
                    _check([("PROTON_DXVK_D3D8", "1")], renderer=renderer),
                    "PROTON_DXVK_D3D8")

                self.assertEqual(len(reasons), 1, reasons)

    def test_the_right_renderer_still_draws_nothing(self):
        self.assertEqual(
            _reasons(_check([("PROTON_DXVK_D3D8", "1")], renderer="d3d8"),
                     "PROTON_DXVK_D3D8"),
            [])


class WineD3dNumberTests(unittest.TestCase):
    def test_a_hexadecimal_memory_size_is_a_number_like_any_other(self):
        issues = _check([("WINE_D3D_CONFIG", "VideoMemorySize=0x400")])

        self.assertEqual(_reasons(issues, "WINE_D3D_CONFIG"), [])

    def test_a_memory_size_that_is_not_a_number_is_still_refused(self):
        for value in ("VideoMemorySize=lots", "VideoMemorySize=0",
                      "VideoMemorySize=-512"):
            with self.subTest(value=value):
                self.assertTrue(
                    _reasons(_check([("WINE_D3D_CONFIG", value)]),
                             "WINE_D3D_CONFIG"))

    def test_a_dword_option_cannot_be_negative(self):
        issues = _check([("WINE_D3D_CONFIG", "SampleCount=-1")])

        self.assertTrue(_reasons(issues, "WINE_D3D_CONFIG"))

    def test_an_ordinary_dword_option_is_accepted(self):
        for value in ("SampleCount=4", "SampleCount=0", "csmt=0x3"):
            with self.subTest(value=value):
                self.assertEqual(
                    _reasons(_check([("WINE_D3D_CONFIG", value)]),
                             "WINE_D3D_CONFIG"), [])


class NvapiOnOtherGpusTests(unittest.TestCase):
    def test_turning_nvapi_on_for_an_amd_gpu_is_worth_saying(self):
        for key in ("DXVK_ENABLE_NVAPI", "PROTON_FORCE_NVAPI"):
            with self.subTest(key=key):
                issues = _check([(key, "1")], renderer="dxvk", vendor="amd")

                self.assertIn(("GPU requirement", key), _marks(issues))

    def test_asking_for_other_drivers_explicitly_settles_it(self):
        issues = _check([("DXVK_ENABLE_NVAPI", "1"),
                         ("DXVK_NVAPI_ALLOW_OTHER_DRIVERS", "1")],
                        renderer="dxvk", vendor="amd")

        self.assertNotIn(("GPU requirement", "DXVK_ENABLE_NVAPI"),
                         _marks(issues))

    def test_an_nvidia_gpu_draws_nothing(self):
        issues = _check([("DXVK_ENABLE_NVAPI", "1")], renderer="dxvk",
                        vendor="nvidia")

        self.assertNotIn(("GPU requirement", "DXVK_ENABLE_NVAPI"),
                         _marks(issues))

    def test_an_unknown_gpu_draws_nothing(self):
        issues = _check([("DXVK_ENABLE_NVAPI", "1")], renderer="dxvk")

        self.assertNotIn(("GPU requirement", "DXVK_ENABLE_NVAPI"),
                         _marks(issues))


if __name__ == "__main__":
    unittest.main()
