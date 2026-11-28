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

    def test_the_low_latency_layer_is_retired_on_every_renderer(self):
        """salkim stopped bundling it, so no renderer has a reader for it.

        It used to be a native Vulkan switch that only drew a renderer
        mismatch elsewhere. One finding now, and the same one everywhere.
        """
        for renderer in ("vulkan", "dxvk", "vkd3d", ""):
            with self.subTest(renderer=renderer):
                issues = _check([("LOW_LATENCY_LAYER", "1")], renderer)

                self.assertEqual(
                    _marks(issues),
                    {("Unsupported option", "LOW_LATENCY_LAYER")},
                )
                self.assertIn("installed build", issues[0].reason)
                self.assertNotIn("wineland-", issues[0].reason)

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

    def test_the_cloak_occluder_switch_is_retired_whatever_its_value(self):
        """Nothing reads it any more, so its old grammar is not checked."""
        for value in ("off", "cover", "fs", "always", "maybe"):
            with self.subTest(value=value):
                self.assertEqual(
                    _marks(_check([("PROTON_CLOAK_OCCLUDERS", value)])),
                    {("Unsupported option", "PROTON_CLOAK_OCCLUDERS")},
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

    def test_the_low_latency_vkd3d_fork_and_its_offset_are_retired(self):
        """The fork went in wineland-11.0-20261022 and took the offset along.

        Each name is one finding. The offset used to be range checked and to
        ask for the fork as a prerequisite; neither means anything for a name
        nothing reads.
        """
        for value in ("0", "250", "501", "half"):
            with self.subTest(value=value):
                issues = _check(
                    [
                        ("PROTON_VKD3D_LOWLATENCY", "1"),
                        ("VKD3D_LOW_LATENCY_OFFSET", value),
                    ],
                    "vkd3d",
                )

                self.assertEqual(
                    _marks(issues),
                    {
                        ("Unsupported option", "PROTON_VKD3D_LOWLATENCY"),
                        ("Unsupported option", "VKD3D_LOW_LATENCY_OFFSET"),
                    },
                )

    def test_vkd3d_swapchain_latency_frames_range_is_enforced(self):
        for value in ("1", "8", "16"):
            self.assertEqual(
                _check([("VKD3D_SWAPCHAIN_LATENCY_FRAMES", value)], "vkd3d"),
                [],
            )

        for value in ("0", "17", "two"):
            issues = _check(
                [("VKD3D_SWAPCHAIN_LATENCY_FRAMES", value)], "vkd3d"
            )

            self.assertEqual(
                _marks(issues),
                {("Invalid value", "VKD3D_SWAPCHAIN_LATENCY_FRAMES")},
            )

    def test_the_swapchain_queue_no_longer_needs_a_separate_fork(self):
        """The installed VKD3D reads it, so there is no prerequisite to ask for."""
        self.assertEqual(
            _check([("VKD3D_SWAPCHAIN_LATENCY_FRAMES", "2")], "vkd3d"), []
        )

    def test_the_low_latency_layer_switches_are_retired_with_the_layer(self):
        for key in (
            "LOW_LATENCY_LAYER_REFLEX",
            "LOW_LATENCY_LAYER_FORCE_DECOUPLED",
            "LOW_LATENCY_LAYER_SPOOF_NVIDIA",
            "DISABLE_LOW_LATENCY_LAYER",
        ):
            for value in ("1", "yes"):
                with self.subTest(key=key, value=value):
                    self.assertEqual(
                        _marks(_check([(key, value)], "vulkan")),
                        {("Unsupported option", key)},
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
            [
                ("PROTON_HIDE_NVIDIA_GPU", "1"),
                ("DXVK_NVAPI_DRS_NGX_DLSS_SR_OVERRIDE", "on"),
            ],
            "dxvk",
            "nvidia",
        )

        self.assertEqual(
            _marks(issues),
            {
                ("NVAPI conflict", "PROTON_HIDE_NVIDIA_GPU"),
                ("NVAPI conflict", "DXVK_NVAPI_DRS_NGX_DLSS_SR_OVERRIDE"),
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
        self.assertIn(
            "graphics pipeline libraries", _reasons(issues, "DXVK_ASYNC")[0]
        )

    def test_the_sarek_async_off_switch_is_retired_too(self):
        """The Sarek build shipped with wineland-11.0-20261124 dropped it."""
        issues = _check(
            [("PROTON_DXVK_SAREK", "1"), ("DXVK_DISABLE_DYASYNC", "1")], "dxvk"
        )

        self.assertEqual(
            _marks(issues), {("Unsupported option", "DXVK_DISABLE_DYASYNC")}
        )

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

    def test_both_written_off_is_reported_as_well(self):
        # PROTON_NO_ESYNC=0 asks for esync and WINEESYNC=0 asks for none:
        # opposite intents, though neither value is on.
        for disable_key, enable_key in self.PAIRS:
            with self.subTest(pair=(disable_key, enable_key)):
                issues = _check([(disable_key, "0"), (enable_key, "0")])

                self.assertIn(("Sync primitive conflict", disable_key),
                              _marks(issues))
                self.assertIn(("Sync primitive conflict", enable_key),
                              _marks(issues))

    def test_values_that_agree_or_are_blank_are_not_reported(self):
        for disable_key, enable_key in self.PAIRS:
            for disable, enable in (("1", "0"), ("0", "1"), ("", "0"),
                                    ("0", ""), ("", "")):
                with self.subTest(pair=(disable_key, enable_key),
                                  values=(disable, enable)):
                    issues = _check([(disable_key, disable),
                                     (enable_key, enable)])
                    categories = {c for c, _k in _marks(issues)}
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
    """OptiScaler's switch doubles as the release to download.

    It is the only one left: the upscaler libraries are pinned by the build,
    and PROTON_UPSCALER_UPGRADE is a plain switch.
    """

    def test_a_dotted_version_is_accepted_in_place_of_the_switch(self):
        for value in ("0", "1", "default", "0.9.4", "0.7.7.1"):
            with self.subTest(value=value):
                self.assertEqual(
                    _check([("PROTON_USE_OPTISCALER", value)], "dxvk", "nvidia"),
                    [],
                )

    def test_a_nightly_is_accepted_by_name_or_by_date(self):
        for value in ("nightly", "nightly-20260906"):
            with self.subTest(value=value):
                self.assertEqual(
                    _check([("PROTON_USE_OPTISCALER", value)], "dxvk"), []
                )

    def test_a_word_is_rejected_because_the_fallback_is_silent(self):
        for value in ("latest", "newest", "stable", "nightlies"):
            with self.subTest(value=value):
                issues = _check([("PROTON_USE_OPTISCALER", value)], "dxvk")

                self.assertEqual(
                    _marks(issues), {("Invalid value", "PROTON_USE_OPTISCALER")}
                )
                self.assertIn(
                    "falls back", _reasons(issues, "PROTON_USE_OPTISCALER")[0]
                )

    def test_a_malformed_nightly_tag_is_refused_rather_than_replaced(self):
        """optiscaler_nightly.resolve() raises on these; nothing falls back."""
        for value in ("nightly-2026", "nightly-", "nightly-latest"):
            with self.subTest(value=value):
                issues = _check([("PROTON_USE_OPTISCALER", value)], "dxvk")

                self.assertEqual(
                    _marks(issues), {("Invalid value", "PROTON_USE_OPTISCALER")}
                )
                reason = _reasons(issues, "PROTON_USE_OPTISCALER")[0]
                self.assertIn("nightly-YYYYMMDD", reason)
                self.assertNotIn("falls back", reason)

    def test_the_upscaler_upgrade_is_a_switch_and_not_a_version(self):
        """upscalers/__init__.py:75 compares against the string "1"."""
        for value in ("0", "1"):
            with self.subTest(value=value):
                self.assertEqual(
                    _check([("PROTON_UPSCALER_UPGRADE", value)], "dxvk"), []
                )
        for value in ("310.2", "true", "default", "4.0.1"):
            with self.subTest(value=value):
                issues = _check([("PROTON_UPSCALER_UPGRADE", value)], "dxvk")

                self.assertEqual(
                    _marks(issues),
                    {("Invalid value", "PROTON_UPSCALER_UPGRADE")},
                )
                self.assertIn("exact value 1", issues[0].reason)

    def test_frame_generation_needs_something_to_supply_the_fsr_provider(self):
        issues = _check([("PROTON_MLFG_UPGRADE", "1")], "dxvk", "amd")

        self.assertEqual(
            _marks(issues), {("Missing prerequisite", "PROTON_MLFG_UPGRADE")}
        )
        self.assertIn("PROTON_UPSCALER_UPGRADE=1", issues[0].reason)

    def test_any_of_the_three_provider_sources_settles_it(self):
        for source in (
            ("PROTON_UPSCALER_UPGRADE", "1"),
            ("PROTON_USE_OPTISCALER", "1"),
            ("WINE_FSR4_PROVIDER", "/opt/fsr/amdxcffx64.dll"),
        ):
            with self.subTest(source=source[0]):
                issues = _check(
                    [source, ("PROTON_MLFG_UPGRADE", "1")], "dxvk", "amd"
                )

                self.assertEqual(issues, [])

    def test_a_retired_fsr4_pin_is_not_what_frame_generation_asks_for(self):
        """The old prerequisite was PROTON_FSR4_UPGRADE, with a version floor.

        That name is retired, so it neither satisfies the prerequisite nor
        gets its version compared against anything.
        """
        issues = _check(
            [("PROTON_FSR4_UPGRADE", "4.0.2"), ("PROTON_MLFG_UPGRADE", "1")],
            "dxvk",
            "amd",
        )

        self.assertEqual(
            _marks(issues),
            {
                ("Unsupported option", "PROTON_FSR4_UPGRADE"),
                ("Missing prerequisite", "PROTON_MLFG_UPGRADE"),
            },
        )


class RetiredSalkimNameTests(unittest.TestCase):
    """A retired name is one finding, and the finding says where to go."""

    def test_the_per_vendor_upgrades_point_at_the_unified_switch(self):
        for key in (
            "PROTON_DLSS_UPGRADE", "PROTON_FSR3_UPGRADE", "PROTON_FSR4_UPGRADE",
            "PROTON_XESS_UPGRADE", "PROTON_FFX3_UPGRADE", "PROTON_FFX4_UPGRADE",
        ):
            for value in ("1", "310.2"):
                with self.subTest(key=key, value=value):
                    issues = _check([(key, value)], "dxvk")

                    self.assertEqual(
                        _marks(issues), {("Unsupported option", key)}
                    )
                    self.assertEqual(issues[0].severity, CONFLICT)
                    self.assertIn("PROTON_UPSCALER_UPGRADE=1", issues[0].reason)

    def test_the_per_vendor_indicators_point_at_the_unified_one(self):
        for key in ("PROTON_DLSS_INDICATOR", "PROTON_FSR4_INDICATOR"):
            with self.subTest(key=key):
                issues = _check([(key, "1")], "dxvk")

                self.assertEqual(_marks(issues), {("Unsupported option", key)})
                self.assertIn("PROTON_UPSCALER_INFO=1", issues[0].reason)

    def test_a_retired_upgrade_is_not_also_blamed_on_the_gpu_vendor(self):
        """The old names were NVIDIA-only and AMD-only. A name with no reader
        does not have a GPU requirement to miss."""
        for key, vendor in (
            ("PROTON_DLSS_UPGRADE", "amd"),
            ("PROTON_DLSS_INDICATOR", "amd"),
            ("PROTON_FSR4_UPGRADE", "nvidia"),
            ("PROTON_FSR4_INDICATOR", "nvidia"),
        ):
            with self.subTest(key=key, vendor=vendor):
                self.assertEqual(
                    _marks(_check([(key, "1")], "dxvk", vendor)),
                    {("Unsupported option", key)},
                )

    def test_the_move_hack_is_retired(self):
        issues = _check([("WINE_MOVE_HACK", "1")], "dxvk")

        self.assertEqual(_marks(issues), {("Unsupported option", "WINE_MOVE_HACK")})
        self.assertIn("no reader in the installed build", issues[0].reason)

    def test_the_replacements_are_accepted_where_the_old_names_were_used(self):
        self.assertEqual(
            _check(
                [("PROTON_UPSCALER_UPGRADE", "1"), ("PROTON_UPSCALER_INFO", "1")],
                "vkd3d",
                "nvidia",
            ),
            [],
        )


class NativeSteamOverlayTests(unittest.TestCase):
    """The Wayland overlay bridge does nothing in a WinSteam session.

    WinSteam always exports PROTON_NATIVE_STEAM=1, and wineland-11.0-20261124
    answers that with an assignment (proton:1677-1680):

        self.env["PROTON_WAYLAND_STEAM_OVERLAY"] = "0"

    so neither value set in the editor survives, and the two names that are
    only read while the bridge is on never are.
    """

    CATEGORY = "No effect with the Windows Steam client"

    def _check(self, pairs, renderer="dxvk"):
        return validate_environment(_entries(pairs), renderer, "nvidia")

    def test_the_overlay_switch_is_inert_whichever_way_it_is_set(self):
        for value in ("0", "1"):
            with self.subTest(value=value):
                issues = self._check([("PROTON_WAYLAND_STEAM_OVERLAY", value)])

                self.assertEqual(
                    _marks(issues),
                    {(self.CATEGORY, "PROTON_WAYLAND_STEAM_OVERLAY")},
                )
                self.assertEqual(issues[0].severity, CONFLICT)

    def test_the_reason_names_the_switch_that_overrides_it(self):
        reason = self._check([("PROTON_WAYLAND_STEAM_OVERLAY", "1")])[0].reason

        self.assertIn("PROTON_NATIVE_STEAM=1", reason)
        self.assertIn("PROTON_WAYLAND_STEAM_OVERLAY=0", reason)
        self.assertIn("no effect", reason)
        self.assertIn("Windows client draws its own overlay", reason)

    def test_it_is_inert_under_any_renderer(self):
        """Under XWayland the bridge is not even looked at, so it is no less
        inert there: the finding does not depend on the display backend."""
        for renderer in ("dxvk", "vkd3d", "vulkan", "opengl", ""):
            with self.subTest(renderer=renderer):
                issues = self._check(
                    [("PROTON_WAYLAND_STEAM_OVERLAY", "1")], renderer
                )

                self.assertEqual(
                    _marks(issues),
                    {(self.CATEGORY, "PROTON_WAYLAND_STEAM_OVERLAY")},
                )

    def test_the_opengl_half_of_the_bridge_is_inert_too(self):
        issues = self._check(
            [("PROTON_WAYLAND_OPENGL_OVERLAY", "1")], "opengl"
        )

        self.assertEqual(
            _marks(issues), {(self.CATEGORY, "PROTON_WAYLAND_OPENGL_OVERLAY")}
        )
        self.assertIn("never loaded", issues[0].reason)

    def test_the_layer_order_marker_is_proton_s_own(self):
        issues = self._check([("PROTON_WAYLAND_VULKAN_LAYER_ORDER", "1")])

        self.assertEqual(
            _marks(issues),
            {(self.CATEGORY, "PROTON_WAYLAND_VULKAN_LAYER_ORDER")},
        )

    def test_the_whole_bridge_set_together_is_one_category(self):
        issues = self._check([
            ("PROTON_WAYLAND_STEAM_OVERLAY", "1"),
            ("PROTON_WAYLAND_OPENGL_OVERLAY", "1"),
        ])

        self.assertEqual({issue.category for issue in issues}, {self.CATEGORY})

    def test_the_steam_overlay_layer_switches_are_known_and_left_alone(self):
        """Both clients ship a layer keyed on these, and WinSteam's renderer
        staging sets the enable half for the Windows one."""
        for key in (
            "ENABLE_VK_LAYER_VALVE_steam_overlay_1",
            "DISABLE_VK_LAYER_VALVE_steam_overlay_1",
        ):
            with self.subTest(key=key):
                self.assertEqual(self._check([(key, "1")], "vulkan"), [])

    def test_the_other_wayland_switches_are_not_caught_by_it(self):
        self.assertEqual(
            self._check([("PROTON_WAYLAND_CURSOR_SCALE", "2")]),
            [],
        )


class SalkimSwitchRuleTests(unittest.TestCase):
    """Values and pairings of the switches salkim added."""

    def test_the_hud_level_is_one_of_the_five_presets(self):
        for value in ("1", "5", "3,hide", "3,scale=1.25,-gpu.temp", "0"):
            with self.subTest(value=value):
                self.assertEqual(_check([("PROTON_HUD", value)], "dxvk"), [])
        for value in ("6", "high", "fps", ",hide", "10"):
            with self.subTest(value=value):
                issues = _check([("PROTON_HUD", value)], "dxvk")

                self.assertEqual(_marks(issues), {("Invalid value", "PROTON_HUD")})

    def test_the_hud_reaches_directx_12_and_not_native_vulkan(self):
        self.assertEqual(_check([("PROTON_HUD", "3")], "vkd3d"), [])
        self.assertEqual(_check([("PROTON_HUD", "3")], "d7vk"), [])
        self.assertEqual(
            _marks(_check([("PROTON_HUD", "3")], "vulkan")),
            {("Renderer mismatch", "PROTON_HUD")},
        )

    def test_an_explicit_dxvk_hud_wins_over_the_preset(self):
        """proton:1988 only writes DXVK_HUD when it is not in the environment."""
        for hud in ("fps,frametimes", "0"):
            with self.subTest(hud=hud):
                issues = _check(
                    [("PROTON_HUD", "3"), ("DXVK_HUD", hud)], "dxvk"
                )

                self.assertEqual(
                    _marks(issues),
                    {
                        ("HUD preset override", "PROTON_HUD"),
                        ("HUD preset override", "DXVK_HUD"),
                    },
                )
        self.assertEqual(_check([("PROTON_HUD", "3")], "dxvk"), [])
        self.assertEqual(_check([("DXVK_HUD", "fps")], "dxvk"), [])

    def test_the_cursor_scale_is_a_factor_the_wayland_driver_accepts(self):
        for value in ("0.25", "1", "1.5", "2", "8"):
            with self.subTest(value=value):
                self.assertEqual(
                    _check([("PROTON_WAYLAND_CURSOR_SCALE", value)], "dxvk"), []
                )
        for value in ("0.1", "8.5", "big", "nan", "inf", "2x", "-1"):
            with self.subTest(value=value):
                issues = _check([("PROTON_WAYLAND_CURSOR_SCALE", value)], "dxvk")

                self.assertEqual(
                    _marks(issues),
                    {("Invalid value", "PROTON_WAYLAND_CURSOR_SCALE")},
                )

    def test_the_bundled_radv_is_an_exact_switch_for_an_amd_gpu(self):
        self.assertEqual(_check([("PROTON_RADV", "1")], "vkd3d", "amd"), [])
        self.assertEqual(
            _marks(_check([("PROTON_RADV", "true")], "vkd3d", "amd")),
            {("Invalid value", "PROTON_RADV")},
        )
        self.assertEqual(
            _marks(_check([("PROTON_RADV", "1")], "vkd3d", "nvidia")),
            {("GPU requirement", "PROTON_RADV")},
        )

    def test_user_queues_are_an_amd_setting_with_either_value(self):
        for value in ("0", "1"):
            with self.subTest(value=value):
                self.assertEqual(
                    _check([("AMD_USERQ", value)], "vulkan", "amd"), []
                )
        self.assertEqual(
            _marks(_check([("AMD_USERQ", "1")], "vulkan", "nvidia")),
            {("GPU requirement", "AMD_USERQ")},
        )

    def test_an_added_driver_keeps_the_bundled_radv_from_being_selected(self):
        """mesa.py:139 refuses rather than merge the two."""
        issues = _check(
            [("PROTON_RADV", "1"), ("VK_ADD_DRIVER_FILES", "/opt/icd.json")],
            "vkd3d",
            "amd",
        )

        self.assertEqual(
            _marks(issues),
            {
                ("Bundled RADV conflict", "PROTON_RADV"),
                ("Bundled RADV conflict", "VK_ADD_DRIVER_FILES"),
            },
        )
        self.assertEqual(
            _check([("VK_ADD_DRIVER_FILES", "/opt/icd.json")], "vkd3d", "amd"),
            [],
        )

    def test_hiding_the_amd_cpu_is_an_exact_switch(self):
        self.assertEqual(_check([("WINE_HIDE_AMD_CPU", "1")], "dxvk"), [])
        self.assertEqual(
            _marks(_check([("WINE_HIDE_AMD_CPU", "yes")], "dxvk")),
            {("Invalid value", "WINE_HIDE_AMD_CPU")},
        )

    def test_the_graphics_driver_is_the_display_backend_setting_s_to_choose(self):
        for value in ("wayland", "x11"):
            with self.subTest(value=value):
                issues = _check([("WINE_GRAPHICS_DRIVER", value)], "dxvk")

                self.assertEqual(
                    _marks(issues),
                    {("Duplicate setting", "WINE_GRAPHICS_DRIVER")},
                )
                self.assertIn("Display backend", issues[0].reason)

    def test_names_proton_fills_in_itself_are_accepted_when_set_by_hand(self):
        for pair in (
            ("PROTON_BUILD_NAME", "my-build"),
            ("WINE_FSR4_LITE", "1"),
            ("WINE_FSR4_PROVIDER", "/opt/fsr/amdxcffx64.dll"),
            ("WINE_FFX_PROVIDER", "/opt/ffx"),
            ("WINE_XESS_PROVIDER", "/opt/xess"),
            ("PROTON_WAYLAND_SLICING", "0"),
        ):
            with self.subTest(key=pair[0]):
                self.assertEqual(_check([pair], "vkd3d", "amd"), [])


class HdrOverrideTests(unittest.TestCase):
    """HDR is automatic; the two DXVK names are what is left to set by hand."""

    def test_the_retired_proton_switch_points_at_the_hdr_setting(self):
        issues = _check([("PROTON_ENABLE_HDR", "1")], "dxvk")

        self.assertEqual(
            _marks(issues), {("Unsupported option", "PROTON_ENABLE_HDR")}
        )
        self.assertIn("Tick the monitor under HDR in the launcher", issues[0].reason)
        self.assertIn("sets DXVK_HDR=1 for the game", issues[0].reason)

    def test_either_override_alone_is_accepted_for_dxgi_renderers(self):
        for key in ("DXVK_HDR", "DXVK_NO_HDR"):
            for renderer in ("dxvk", "vkd3d"):
                with self.subTest(key=key, renderer=renderer):
                    self.assertEqual(_check([(key, "1")], renderer), [])

    def test_asking_for_both_overrides_at_once_is_still_a_conflict(self):
        issues = _check([("DXVK_HDR", "1"), ("DXVK_NO_HDR", "1")], "dxvk")

        self.assertEqual(
            _marks(issues),
            {("HDR conflict", "DXVK_HDR"), ("HDR conflict", "DXVK_NO_HDR")},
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

    def test_the_upscaler_indicator_already_sets_both_watermarks(self):
        issues = _check(
            [
                ("PROTON_UPSCALER_INFO", "1"),
                ("FSR_WATERMARK", "1"),
                ("FSR_FG_WATERMARK", "1"),
            ],
            "dxvk",
            "amd",
        )

        self.assertEqual(
            _marks(issues),
            {
                ("Duplicate watermark setting", "PROTON_UPSCALER_INFO"),
                ("Duplicate watermark setting", "FSR_WATERMARK"),
                ("Duplicate watermark setting", "FSR_FG_WATERMARK"),
            },
        )

    def test_the_indicator_is_not_tied_to_one_gpu_vendor(self):
        """It replaced an AMD-only and an NVIDIA-only switch with one."""
        for vendor in ("amd", "nvidia", "intel"):
            with self.subTest(vendor=vendor):
                self.assertEqual(
                    _check([("PROTON_UPSCALER_INFO", "1")], "dxvk", vendor), []
                )

    def test_dlss_presets_are_no_longer_tied_to_an_upgrade_switch(self):
        """Nothing in the build writes DXVK_NVAPI_DRS_SETTINGS for you now.

        The old DLSS upgrade filled it in unless it was set, which was worth a
        word. The switch is retired and its replacement leaves the presets
        alone, so setting them is not a finding beside either one.
        """
        presets = ("DXVK_NVAPI_DRS_SETTINGS", "ngx_dlss_sr_override=on")

        self.assertEqual(
            _check([("PROTON_UPSCALER_UPGRADE", "1"), presets], "dxvk", "nvidia"),
            [],
        )
        self.assertEqual(
            _marks(_check(
                [("PROTON_DLSS_UPGRADE", "1"), presets], "dxvk", "nvidia"
            )),
            {("Unsupported option", "PROTON_DLSS_UPGRADE")},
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
            _check([("PROTON_MLFG_UPGRADE", "1")], "dxvk", "nvidia"),
            "PROTON_MLFG_UPGRADE",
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
            _check([("ENABLE_LAYER_MESA_ANTI_LAG", "1")], "dxvk"),
            "ENABLE_LAYER_MESA_ANTI_LAG",
        )[0]
        one_exception = _reasons(
            _check([("ENABLE_VKBASALT", "1")], "opengl"), "ENABLE_VKBASALT"
        )[0]

        self.assertIn("only read by native Vulkan", one_renderer)
        self.assertIn("every renderer except", one_exception)

    def test_turning_a_switch_off_where_it_was_never_read_is_not_a_finding(self):
        """It asks for nothing, so there is nothing to warn about."""
        self.assertEqual(
            _check([("ENABLE_LAYER_MESA_ANTI_LAG", "0")], "dxvk"), []
        )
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
