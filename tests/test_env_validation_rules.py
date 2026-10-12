import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from winsteam.game_env.validation import (
    CONFLICT,
    UNKNOWN,
    EnvEntry,
    EnvIssue,
    effective_environment_values,
    serialize_environment_entries,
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
        # On its own renderer the switch is redundant rather than wrong: the
        # renderer selector emits it. That is covered by its own test.
        self.assertEqual(
            _marks(_check([("PROTON_DXVK_D3D8", "1")], "d3d8")),
            {("Duplicate setting", "PROTON_DXVK_D3D8")},
        )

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
        fork = ("PROTON_VKD3D_LOWLATENCY", "1")
        for value in ("1", "8", "16"):
            self.assertEqual(
                _check(
                    [fork, ("VKD3D_SWAPCHAIN_LATENCY_FRAMES", value)], "vkd3d"
                ),
                [],
            )

        for value in ("0", "17", "two"):
            issues = _check(
                [fork, ("VKD3D_SWAPCHAIN_LATENCY_FRAMES", value)], "vkd3d"
            )

            self.assertEqual(
                _marks(issues),
                {("Invalid value", "VKD3D_SWAPCHAIN_LATENCY_FRAMES")},
            )

    def test_the_swapchain_queue_only_exists_in_the_low_latency_fork(self):
        issues = _check([("VKD3D_SWAPCHAIN_LATENCY_FRAMES", "2")], "vkd3d")

        self.assertEqual(
            _marks(issues),
            {("Missing prerequisite", "VKD3D_SWAPCHAIN_LATENCY_FRAMES")},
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
        # "none" is what Proton already sets, so it is reported as a no-op
        # rather than as a bad value; the grammar itself accepts it.
        for value in ("err", "info", "fixme", "warn", "trace"):
            self.assertEqual(_check([("VKD3D_DEBUG", value)], "vkd3d"), [])
        self.assertEqual(
            _marks(_check([("VKD3D_DEBUG", "none")], "vkd3d")),
            {("Already the default", "VKD3D_DEBUG")},
        )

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
            EnvEntry("DXVK_LOG_PATH", "/tmp/a", "global"),
            EnvEntry("DXVK_LOG_PATH", "/tmp/b", "game"),
        ]

        issues = validate_environment(entries, "dxvk", "amd")

        self.assertEqual(
            {issue.category for issue in issues}, {"Conflicting values"}
        )
        reason = issues[0].reason
        self.assertIn("global settings sets '/tmp/a'", reason)
        self.assertIn("game settings sets '/tmp/b'", reason)
        self.assertIn("last assignment from game settings wins", reason)

    def test_every_duplicate_row_is_reported_and_the_last_one_wins(self):
        entries = [
            EnvEntry("DXVK_LOG_PATH", "/tmp/a", "global"),
            EnvEntry("DXVK_LOG_PATH", "/tmp/b", "game", 0),
            EnvEntry("DXVK_LOG_PATH", "0", "game", 1),
        ]

        issues = validate_environment(entries, "dxvk", "amd")

        self.assertEqual({issue.entry for issue in issues}, set(entries))
        self.assertIn("game row 2", issues[0].reason)
        self.assertEqual(effective_environment_values(entries), {"DXVK_LOG_PATH": "0"})
        self.assertEqual(
            serialize_environment_entries(entries),
            "DXVK_LOG_PATH=/tmp/a DXVK_LOG_PATH=/tmp/b DXVK_LOG_PATH=0",
        )

    def test_aliases_that_agree_are_not_reported_as_a_conflict(self):
        for values in (("1", "1"), ("0", "off"), ("1", "enabled")):
            entries = [
                EnvEntry("PROTON_ENABLE_WAYLAND", values[0], "global"),
                EnvEntry("PROTON_USE_WAYLAND", values[1], "game", 0),
            ]

            issues = validate_environment(entries, "")

            # Both names are owned by the Display backend setting, which is a
            # separate finding. Nothing here disagrees about the mode.
            self.assertEqual(
                {issue.category for issue in issues}, {"Duplicate setting"}
            )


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
        """DXVK_ASYNC has no reader left, so it is retired rather than paired.

        It used to be reported as a Sarek conflict, which implied the name
        would have worked without Sarek. None of the four installed DXVK
        builds contains the string at all.
        """
        issues = _check(
            [("PROTON_DXVK_SAREK", "1"), ("DXVK_ASYNC", "1")], "dxvk"
        )

        self.assertEqual(
            _marks(issues), {("Unsupported option", "DXVK_ASYNC")}
        )
        self.assertIn("DXVK_DISABLE_DYASYNC", _reasons(issues, "DXVK_ASYNC")[0])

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

    def test_the_right_renderer_reports_the_switch_as_redundant(self):
        """On d3d8 the switch is not wrong, it is redundant.

        The renderer selector emits PROTON_DXVK_D3D8=1 for this renderer and
        WinSteam appends it after the game's ENV, so the copy here never
        applies. That is one finding, not the family mismatch as well.
        """
        reasons = _reasons(
            _check([("PROTON_DXVK_D3D8", "1")], renderer="d3d8"),
            "PROTON_DXVK_D3D8",
        )

        self.assertEqual(len(reasons), 1, reasons)
        self.assertIn("renderer selector", reasons[0])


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
        issues = _check([("DXVK_ENABLE_NVAPI", "1")], renderer="dxvk",
                        vendor="amd")

        self.assertIn(("GPU requirement", "DXVK_ENABLE_NVAPI"), _marks(issues))

    def test_forcing_nvapi_on_an_amd_gpu_is_the_point_of_the_switch(self):
        """Proton implements it by setting the escape hatch this rule wants.

            if "forcenvapi" in self.compat_config:
                self.env["DXVK_NVAPI_ALLOW_OTHER_DRIVERS"] = "1"
                self.env["DXVK_NVAPI_DRIVER_VERSION"] = "99999"
                self.env["WINE_HIDE_AMD_GPU"] = "1"

        Warning here told the user to add a variable the option already adds.
        """
        issues = _check([("PROTON_FORCE_NVAPI", "1")], renderer="dxvk",
                        vendor="amd")

        self.assertNotIn(("GPU requirement", "PROTON_FORCE_NVAPI"),
                         _marks(issues))

    def test_forcing_nvapi_also_settles_it_for_the_plain_switch(self):
        issues = _check([("DXVK_ENABLE_NVAPI", "1"),
                         ("PROTON_FORCE_NVAPI", "1")],
                        renderer="dxvk", vendor="amd")

        self.assertNotIn(("GPU requirement", "DXVK_ENABLE_NVAPI"),
                         _marks(issues))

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


class InstalledBuildRuleTests(unittest.TestCase):
    """Rules read off the DLLs that actually ship, not off the variable name.

    The tool carries four DXVK builds and PROTON_DXVK_SAREK or the D7VK
    renderer decides which one a game loads. They do not read the same names,
    so "this is a DXVK variable" is not enough to say it will be read.
    """

    def test_sarek_reports_the_dxvk_names_it_has_no_reader_for(self):
        issues = _check(
            [
                ("PROTON_DXVK_SAREK", "1"),
                ("DXVK_SHADER_CACHE", "0"),
                ("DXVK_HDR", "1"),
            ],
            "dxvk",
        )

        self.assertEqual(
            _marks(issues),
            {
                ("Sarek build limitation", "PROTON_DXVK_SAREK"),
                ("Sarek build limitation", "DXVK_SHADER_CACHE"),
                ("Sarek build limitation", "DXVK_HDR"),
            },
        )
        self.assertIn("DXVK_STATE_CACHE", _reasons(issues, "DXVK_HDR")[0])

    def test_the_same_names_are_accepted_without_sarek(self):
        self.assertEqual(
            _check([("DXVK_SHADER_CACHE", "0"), ("DXVK_HDR", "1")], "dxvk"),
            [],
        )

    def test_sarek_warns_when_an_anti_cheat_runtime_is_asked_for(self):
        issues = _check(
            [("PROTON_DXVK_SAREK", "1"), ("PROTON_BATTLEYE_RUNTIME", "1")],
            "dxvk",
        )

        self.assertEqual(
            _marks(issues),
            {
                ("Sarek anti-cheat warning", "PROTON_DXVK_SAREK"),
                ("Sarek anti-cheat warning", "PROTON_BATTLEYE_RUNTIME"),
            },
        )
        self.assertIn("async branch", _reasons(issues, "PROTON_DXVK_SAREK")[0])

    def test_d7vk_reports_the_dxvk_names_it_has_no_reader_for(self):
        issues = _check([("DXVK_LOG_LEVEL", "info")], "d7vk")

        self.assertEqual(_marks(issues), {("Renderer mismatch", "DXVK_LOG_LEVEL")})
        self.assertIn("D7VK_LOG_LEVEL", _reasons(issues, "DXVK_LOG_LEVEL")[0])

    def test_a_dxgi_name_on_d7vk_is_still_reported_only_once(self):
        issues = _check([("DXVK_HDR", "1")], "d7vk")

        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].category, "Renderer mismatch")


class UpgradeVersionRuleTests(unittest.TestCase):
    """The upgrade switches double as the version of the DLL to download."""

    def test_a_dotted_version_is_accepted_in_place_of_the_switch(self):
        for value in ("0", "1", "default", "310.2", "4.0.1", "1.0.1.41314"):
            with self.subTest(value=value):
                self.assertEqual(
                    _check([("PROTON_DLSS_UPGRADE", value)], "dxvk", "nvidia"),
                    [],
                )

    def test_a_word_is_rejected_because_the_fallback_is_silent(self):
        issues = _check([("PROTON_XESS_UPGRADE", "latest")], "dxvk")

        self.assertEqual(_marks(issues), {("Invalid value", "PROTON_XESS_UPGRADE")})
        self.assertIn("falls back", _reasons(issues, "PROTON_XESS_UPGRADE")[0])

    def test_frame_generation_needs_a_new_enough_pinned_fsr4(self):
        issues = _check(
            [("PROTON_FSR4_UPGRADE", "4.0.2"), ("PROTON_MLFG_UPGRADE", "1")],
            "dxvk",
            "amd",
        )

        self.assertEqual(
            _marks(issues),
            {
                ("Frame generation version", "PROTON_FSR4_UPGRADE"),
                ("Frame generation version", "PROTON_MLFG_UPGRADE"),
            },
        )

    def test_a_switch_or_a_prefix_pin_is_never_called_too_old(self):
        # "1" is the switch and "4" is a prefix Proton resolves newest-first,
        # so neither can pin an older build than the floor.
        for value in ("1", "4", "4.0", "4.0.3", "4.1.0"):
            with self.subTest(value=value):
                self.assertEqual(
                    _check(
                        [
                            ("PROTON_FSR4_UPGRADE", value),
                            ("PROTON_MLFG_UPGRADE", "1"),
                        ],
                        "dxvk",
                        "amd",
                    ),
                    [],
                )


class UpstreamRelationRuleTests(unittest.TestCase):
    """Pairs the CachyOS documentation states that the names do not show."""

    def test_the_wow64_path_silently_drops_the_nvidia_libraries(self):
        issues = _check(
            [("PROTON_USE_WOW64", "1"), ("PROTON_NVIDIA_NVCUDA", "1")],
            "dxvk",
            "nvidia",
        )

        self.assertEqual(
            _marks(issues),
            {
                ("NVIDIA library conflict", "PROTON_USE_WOW64"),
                ("NVIDIA library conflict", "PROTON_NVIDIA_NVCUDA"),
            },
        )

    def test_the_fsr4_indicator_already_sets_both_watermarks(self):
        issues = _check(
            [
                ("PROTON_FSR4_INDICATOR", "1"),
                ("FSR_WATERMARK", "1"),
                ("FSR_FG_WATERMARK", "1"),
            ],
            "dxvk",
            "amd",
        )

        self.assertEqual(
            _marks(issues),
            {
                ("Duplicate watermark setting", "PROTON_FSR4_INDICATOR"),
                ("Duplicate watermark setting", "FSR_WATERMARK"),
                ("Duplicate watermark setting", "FSR_FG_WATERMARK"),
            },
        )

    def test_the_dlss_upgrade_says_when_its_presets_are_replaced(self):
        issues = _check(
            [
                ("PROTON_DLSS_UPGRADE", "1"),
                ("DXVK_NVAPI_DRS_SETTINGS", "ngx_dlss_sr_override=on"),
            ],
            "dxvk",
            "nvidia",
        )

        self.assertEqual(
            _marks(issues),
            {
                ("DLSS preset override", "PROTON_DLSS_UPGRADE"),
                ("DLSS preset override", "DXVK_NVAPI_DRS_SETTINGS"),
            },
        )

    def test_the_local_shader_cache_says_which_of_its_names_were_taken(self):
        issues = _check(
            [
                ("PROTON_LOCAL_SHADER_CACHE", "1"),
                ("MESA_SHADER_CACHE_DIR", "/tmp/cache"),
            ],
            "dxvk",
            "amd",
        )

        self.assertEqual(
            _marks(issues),
            {
                ("Shader cache override", "PROTON_LOCAL_SHADER_CACHE"),
                ("Shader cache override", "MESA_SHADER_CACHE_DIR"),
            },
        )


class AudioRuleTests(unittest.TestCase):
    """PipeWire is on by default here, so 0 is the setting that means anything."""

    def test_the_driver_list_and_the_pipewire_switch_must_agree(self):
        issues = _check(
            [("PROTON_USE_PIPEWIRE", "0"), ("WINE_AUDIO_DRIVER", "pipewire")]
        )

        self.assertEqual(
            _marks(issues),
            {
                ("Audio driver conflict", "PROTON_USE_PIPEWIRE"),
                ("Audio driver conflict", "WINE_AUDIO_DRIVER"),
            },
        )

    def test_turning_pipewire_off_alongside_pulse_is_accepted(self):
        self.assertEqual(
            _check(
                [("PROTON_USE_PIPEWIRE", "0"), ("WINE_AUDIO_DRIVER", "pulse")]
            ),
            [],
        )

    def test_alsa_channels_need_the_alsa_driver_to_be_offered(self):
        issues = _check(
            [("WINEALSA_CHANNELS", "6"), ("WINE_AUDIO_DRIVER", "pulse,pipewire")]
        )

        self.assertEqual(
            _marks(issues), {("Audio driver conflict", "WINEALSA_CHANNELS")}
        )

    def test_alsa_channels_do_nothing_under_the_default_driver_list(self):
        """mmdevapi keeps the first driver that starts, and that is pipewire.

        The default list is pipewire,pulse,alsa, so winealsa.drv is never
        reached and the speaker count is inert unless alsa is named first.
        """
        self.assertEqual(
            _marks(_check([("WINEALSA_CHANNELS", "6")])),
            {("Audio driver conflict", "WINEALSA_CHANNELS")},
        )
        self.assertEqual(
            _check([
                ("WINEALSA_CHANNELS", "6"), ("WINE_AUDIO_DRIVER", "alsa"),
            ]),
            [],
        )

    def test_the_speaker_count_is_one_of_the_layouts_winealsa_offers(self):
        self.assertIn(
            ("Invalid value", "WINEALSA_CHANNELS"),
            _marks(_check([
                ("WINEALSA_CHANNELS", "5"), ("WINE_AUDIO_DRIVER", "alsa"),
            ])),
        )

    def test_an_audio_driver_the_build_does_not_ship_is_rejected(self):
        self.assertEqual(
            _marks(_check([("WINE_AUDIO_DRIVER", "jack")])),
            {("Invalid value", "WINE_AUDIO_DRIVER")},
        )


class OptiscalerRuleTests(unittest.TestCase):
    def test_only_the_three_supported_injection_names_are_accepted(self):
        base = [("PROTON_USE_OPTISCALER", "1")]
        for name in ("dxgi.dll", "d3d12.dll", "dbghelp.dll"):
            with self.subTest(name=name):
                self.assertEqual(
                    _check(base + [("PROTON_OPTISCALER_NAME", name)], "dxvk"),
                    [],
                )
        self.assertEqual(
            _marks(
                _check(base + [("PROTON_OPTISCALER_NAME", "winmm.dll")], "dxvk")
            ),
            {("Invalid value", "PROTON_OPTISCALER_NAME")},
        )

    def test_the_config_string_needs_section_dot_option_equals_value(self):
        base = [("PROTON_USE_OPTISCALER", "1")]
        self.assertEqual(
            _check(
                base
                + [
                    (
                        "PROTON_OPTISCALER_CONFIG",
                        "Upscalers.Dx11Upscaler=fsr31;Upscalers.Dx12Upscaler=dlss",
                    )
                ],
                "dxvk",
            ),
            [],
        )
        self.assertEqual(
            _marks(
                _check(
                    base + [("PROTON_OPTISCALER_CONFIG", "Dx11Upscaler-fsr31")],
                    "dxvk",
                )
            ),
            {("Invalid value", "PROTON_OPTISCALER_CONFIG")},
        )


class DriverValueRuleTests(unittest.TestCase):
    def test_the_mesa_present_mode_is_one_of_the_four_vulkan_modes(self):
        for mode in ("immediate", "mailbox", "fifo", "relaxed"):
            with self.subTest(mode=mode):
                self.assertEqual(
                    _check([("MESA_VK_WSI_PRESENT_MODE", mode)], "vulkan", "amd"),
                    [],
                )
        self.assertEqual(
            _marks(_check([("MESA_VK_WSI_PRESENT_MODE", "turbo")], "vulkan", "amd")),
            {("Invalid value", "MESA_VK_WSI_PRESENT_MODE")},
        )

    def test_anisotropy_is_a_power_of_two_radv_implements(self):
        self.assertEqual(_check([("RADV_TEX_ANISO", "16")], "vulkan", "amd"), [])
        self.assertEqual(
            _marks(_check([("RADV_TEX_ANISO", "12")], "vulkan", "amd")),
            {("Invalid value", "RADV_TEX_ANISO")},
        )

    def test_disabling_the_device_select_layer_fights_the_gpu_profile(self):
        issues = _check([("NODEVICE_SELECT", "1")], "vulkan", "amd")

        self.assertEqual(
            _marks(issues), {("GPU selection conflict", "NODEVICE_SELECT")}
        )

    def test_replacing_the_implicit_layer_path_hides_the_bundled_layers(self):
        issues = _check([("VK_IMPLICIT_LAYER_PATH", "/tmp/layers")], "vulkan")

        self.assertEqual(
            _marks(issues), {("Vulkan layer conflict", "VK_IMPLICIT_LAYER_PATH")}
        )

    def test_the_amd_message_separates_rdna4_from_the_rest_of_mesa(self):
        rdna4 = _reasons(
            _check([("PROTON_FSR4_UPGRADE", "1")], "dxvk", "nvidia"),
            "PROTON_FSR4_UPGRADE",
        )
        mesa = _reasons(
            _check([("RADV_PERFTEST", "gpl")], "vulkan", "nvidia"),
            "RADV_PERFTEST",
        )

        self.assertTrue(any("RDNA4" in reason for reason in rdna4))
        self.assertTrue(any("Mesa driver stack" in reason for reason in mesa))


class RedundantAssignmentTests(unittest.TestCase):
    """Assignments that are inert, and the control that actually owns them.

    Each of these looked like a setting and did nothing. Saying so is the
    point: a user who ticks a box and sees no change assumes the option is
    broken rather than already applied.
    """

    def test_restating_a_stack_default_is_reported_as_a_no_op(self):
        for key, value in (
            ("PROTON_FORCE_LARGE_ADDRESS_AWARE", "1"),
            ("PROTON_SET_GAME_DRIVE", "1"),
            ("PROTON_USE_PIPEWIRE", "1"),
            ("DXVK_SHADER_CACHE", "1"),
            ("PROTON_NVIDIA_NVML", "1"),
        ):
            with self.subTest(key=key):
                self.assertEqual(
                    _marks(_check([(key, value)], "dxvk", "nvidia")),
                    {("Already the default", key)},
                )

    def test_the_opposite_of_a_stack_default_is_accepted(self):
        for key, value in (
            ("PROTON_FORCE_LARGE_ADDRESS_AWARE", "0"),
            ("PROTON_SET_GAME_DRIVE", "0"),
            ("PROTON_USE_PIPEWIRE", "0"),
            ("DXVK_SHADER_CACHE", "0"),
        ):
            with self.subTest(key=key):
                self.assertEqual(_check([(key, value)], "dxvk", "nvidia"), [])

    def test_the_wayland_switch_points_at_the_display_backend_setting(self):
        for key in ("PROTON_ENABLE_WAYLAND", "PROTON_USE_WAYLAND"):
            for value in ("0", "1"):
                with self.subTest(key=key, value=value):
                    issues = _check([(key, value)])

                    self.assertEqual(
                        _marks(issues), {("Duplicate setting", key)}
                    )
                    self.assertIn("Display backend", _reasons(issues, key)[0])

    def test_a_silenced_wine_log_defeats_the_proton_log_it_was_asked_for(self):
        issues = _check([("PROTON_LOG", "1"), ("WINEDEBUG", "-all")])

        self.assertEqual(
            _marks(issues),
            {
                ("Logging conflict", "PROTON_LOG"),
                ("Logging conflict", "WINEDEBUG"),
            },
        )

    def test_that_pair_is_reported_once_even_though_the_value_is_the_default(self):
        """Proton picks its log channels with setdefault, so -all wins here.

        Reporting it as inert as well would contradict the conflict: in this
        combination the assignment is the thing that takes effect.
        """
        reasons = _reasons(
            _check([("PROTON_LOG", "1"), ("WINEDEBUG", "-all")]), "WINEDEBUG"
        )

        self.assertEqual(len(reasons), 1, reasons)


class DerivedRendererScopeTests(unittest.TestCase):
    """The reported bug: greyed out in the editor, silent in Warnings.

    ENABLE_VKBASALT and ENABLE_HDR_WSI were offered for one renderer, so the
    checkbox greyed out and promised a launch warning, but the validator knew
    nothing about them and the Warnings tab stayed empty. The scope is read
    from the same set the editor filters on now.
    """

    def test_the_two_layers_that_were_silent_now_report(self):
        for key in ("ENABLE_VKBASALT", "ENABLE_HDR_WSI"):
            with self.subTest(key=key):
                self.assertEqual(
                    _marks(_check([(key, "1")], "opengl")),
                    {("Renderer mismatch", key)},
                )

    def test_a_layer_that_survives_translation_is_not_flagged_for_it(self):
        """Both are GLOBAL Vulkan layers, so a DXVK game loads them too.

        The old renderer set said native Vulkan only, which would have turned
        a missing warning into a wrong one the moment the check was derived
        from it.
        """
        for renderer in ("dxvk", "vkd3d", "d3d9"):
            for key in ("ENABLE_VKBASALT", "ENABLE_HDR_WSI"):
                with self.subTest(renderer=renderer, key=key):
                    self.assertEqual(_check([(key, "1")], renderer), [])

    def test_the_message_names_the_shorter_side_of_the_split(self):
        one_renderer = _reasons(
            _check([("PROTON_VKD3D_LOWLATENCY", "1")], "dxvk"),
            "PROTON_VKD3D_LOWLATENCY",
        )[0]
        one_exception = _reasons(
            _check([("ENABLE_VKBASALT", "1")], "opengl"), "ENABLE_VKBASALT"
        )[0]

        self.assertIn("VKD3D", one_renderer)
        self.assertIn("every renderer except", one_exception)

    def test_turning_a_switch_off_where_it_was_never_read_is_not_a_finding(self):
        """It asks for nothing, so there is nothing to warn about."""
        self.assertEqual(_check([("LOW_LATENCY_LAYER", "0")], "dxvk"), [])
        self.assertEqual(_check([("ENABLE_VKBASALT", "0")], "opengl"), [])

    def test_a_switch_whose_purpose_is_the_off_state_still_reports(self):
        """DXVK_SHADER_CACHE=0 is a request, not the absence of one."""
        self.assertEqual(
            _marks(_check([("DXVK_SHADER_CACHE", "0")], "vkd3d")),
            {("Renderer mismatch", "DXVK_SHADER_CACHE")},
        )

    def test_a_specific_rule_still_wins_over_the_derived_one(self):
        """The derived check is a floor, not a replacement.

        Sarek, D7VK and Smooth Motion explain why the renderer cannot read the
        setting; the derived message only knows which renderers can. Reporting
        both would say one thing twice.
        """
        scoped = {
            "Renderer mismatch",
            "Sarek renderer mismatch",
            "Smooth Motion renderer requirement",
        }
        smooth = _check([("NVPRESENT_ENABLE_SMOOTH_MOTION", "1")], "d3d9")
        sarek = _check([("DXVK_HDR", "1"), ("PROTON_DXVK_SAREK", "1")], "dxvk")

        # One scope finding each, from the rule that can say why. The other
        # Smooth Motion entries are guidance about frame generation, which is
        # a different question and belongs alongside it.
        self.assertEqual(
            [issue.category for issue in smooth if issue.category in scoped],
            ["Smooth Motion renderer requirement"],
        )
        self.assertEqual(
            [
                issue.category for issue in sarek
                if issue.category in scoped and issue.entry.key == "DXVK_HDR"
            ],
            [],
        )
        self.assertIn(
            "Sarek build limitation", {issue.category for issue in sarek}
        )


class MissingLayerTests(unittest.TestCase):
    """A layer switch with no layer behind it changes nothing at all.

    ENABLE_VKBASALT and friends only add a directory to the Vulkan loader's
    implicit layer path. If nothing on the machine declares a layer that reads
    the variable, it reaches the game and no code acts on it, which looks
    exactly like a setting that was applied.
    """

    CATEGORY = "Layer not installed"

    def _check(self, text, installed):
        from winsteam.game_env.validation import parse_environment, validate_environment

        return validate_environment(
            parse_environment(text, "game").entries, "vulkan", "nvidia",
            installed_layers=installed,
        )

    def test_a_switch_without_its_layer_is_reported(self):
        issues = self._check("ENABLE_VKSUMI=1", frozenset())

        self.assertIn((self.CATEGORY, "ENABLE_VKSUMI"),
                      {(i.category, i.entry.key) for i in issues})

    def test_a_switch_with_its_layer_is_not(self):
        issues = self._check("ENABLE_VKSUMI=1", frozenset({"ENABLE_VKSUMI"}))

        self.assertNotIn(self.CATEGORY, {i.category for i in issues})

    def test_an_undetermined_answer_stays_quiet(self):
        """None means the caller could not tell, which is not evidence."""
        self.assertNotIn(
            self.CATEGORY,
            {i.category for i in self._check("ENABLE_VKSUMI=1", None)},
        )

    def test_a_switch_turned_off_is_not_reported(self):
        self.assertNotIn(
            self.CATEGORY,
            {i.category for i in self._check("ENABLE_VKSUMI=0", frozenset())},
        )

    def test_every_layer_switch_is_one_the_catalogue_knows(self):
        from winsteam.game_env.catalog import KNOWN_NAMES
        from winsteam.game_env.validation import LAYER_SWITCHES

        for key in LAYER_SWITCHES:
            with self.subTest(key=key):
                self.assertIn(key, KNOWN_NAMES)
