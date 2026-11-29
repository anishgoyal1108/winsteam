"""Controller path conflicts: what selecting SDL input or switching Steam Input off overrides."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from winsteam.game_env.catalog import KNOWN_NAMES
from winsteam.game_env.validation import parse_environment, validate_environment


def _check(text):
    return validate_environment(
        parse_environment(text, "game").entries, "dxvk", "nvidia",
    )


def _marks(issues):
    return {(issue.category, issue.entry.key) for issue in issues}


def _categories(issues):
    return {issue.category for issue in issues}


def _reason(issues, category):
    return next(i.reason for i in issues if i.category == category)


class ControllerCatalogueTests(unittest.TestCase):
    """winebus reads these, so the editor has to recognise them."""

    def test_every_variable_winebus_reads_is_known(self):
        for name in (
            "PROTON_ENABLE_HIDRAW", "PROTON_DISABLE_HIDRAW",
            "PROTON_NO_STEAMINPUT", "PROTON_EMULATE_STEAMINPUT",
            "PROTON_SPOOF_STEAMINPUT_VIDPID",
            "SDL_GAMECONTROLLER_IGNORE_DEVICES",
            "SDL_GAMECONTROLLER_IGNORE_DEVICES_EXCEPT",
            "SDL_GAMECONTROLLER_ALLOW_STEAM_VIRTUAL_GAMEPAD",
            "SDL_GAMECONTROLLERCONFIG", "SDL_JOYSTICK_HIDAPI",
            "SteamVirtualGamepadInfo",
        ):
            with self.subTest(name=name):
                self.assertIn(name, KNOWN_NAMES)


class SdlDefeatsPassthroughTests(unittest.TestCase):
    """PROTON_DISABLE_HIDRAW is assigned on this path, not defaulted."""

    DEVICE = "PROTON_ENABLE_HIDRAW=0x054C/0x0CE6"

    def test_sdl_input_discards_a_request_to_keep_raw_hid(self):
        for switch in ("PROTON_USE_SDL", "PROTON_PREFER_SDL"):
            with self.subTest(switch=switch):
                issues = _check(f"{switch}=1 PROTON_DISABLE_HIDRAW=0")

                self.assertIn(
                    ("Controller passthrough conflict", "PROTON_DISABLE_HIDRAW"),
                    _marks(issues),
                )
                self.assertIn(
                    ("Controller passthrough conflict", switch), _marks(issues)
                )

    def test_the_reason_names_the_variable_proton_assigns(self):
        issues = _check("PROTON_USE_SDL=1 PROTON_DISABLE_HIDRAW=0")

        reason = _reason(issues, "Controller passthrough conflict")
        self.assertIn("PROTON_DISABLE_HIDRAW=1", reason)
        self.assertIn("assign", reason)

    def test_a_passed_through_device_is_not_reported_against_sdl(self):
        """A passed-through device stays raw HID with and without PROTON_USE_SDL, so no warning."""
        self.assertNotIn(
            "Controller passthrough conflict",
            _categories(_check(f"PROTON_USE_SDL=1 {self.DEVICE}")),
        )

    def test_the_device_list_alone_is_not_a_passthrough_conflict(self):
        self.assertNotIn(
            "Controller passthrough conflict", _categories(_check(self.DEVICE))
        )

    def test_sdl_input_switched_off_leaves_raw_hid_alone(self):
        self.assertNotIn(
            "Controller passthrough conflict",
            _categories(_check("PROTON_USE_SDL=0 PROTON_DISABLE_HIDRAW=0")),
        )


class SdlVersusSteamInputTests(unittest.TestCase):
    def test_asking_for_steam_input_under_sdl_input_is_reported(self):
        issues = _check("PROTON_USE_SDL=1 PROTON_NO_STEAMINPUT=0")

        self.assertIn(
            ("Steam Input conflict", "PROTON_NO_STEAMINPUT"), _marks(issues)
        )
        self.assertIn(
            "only one of them runs",
            _reason(issues, "Steam Input conflict"),
        )

    def test_sdl_input_removes_the_steam_virtual_gamepad(self):
        issues = _check(
            "PROTON_PREFER_SDL=1 SDL_GAMECONTROLLER_ALLOW_STEAM_VIRTUAL_GAMEPAD=1"
        )

        self.assertIn(
            ("Steam virtual gamepad conflict",
             "SDL_GAMECONTROLLER_ALLOW_STEAM_VIRTUAL_GAMEPAD"),
            _marks(issues),
        )
        self.assertIn(
            "PROTON_EMULATE_STEAMINPUT",
            _reason(issues, "Steam virtual gamepad conflict"),
        )

    def test_emulating_steam_input_is_what_keeps_the_virtual_gamepad(self):
        """The one branch in proton that spares those two variables."""
        issues = _check(
            "PROTON_PREFER_SDL=1 PROTON_EMULATE_STEAMINPUT=1 "
            "SDL_GAMECONTROLLER_ALLOW_STEAM_VIRTUAL_GAMEPAD=1"
        )

        self.assertNotIn("Steam virtual gamepad conflict", _categories(issues))

    def test_the_virtual_gamepad_info_path_is_covered_too(self):
        issues = _check("PROTON_USE_SDL=1 SteamVirtualGamepadInfo=/tmp/pad")

        self.assertIn(
            ("Steam virtual gamepad conflict", "SteamVirtualGamepadInfo"),
            _marks(issues),
        )

    def test_sdl_input_drops_the_controller_ignore_list(self):
        issues = _check(
            "PROTON_USE_SDL=1 SDL_GAMECONTROLLER_IGNORE_DEVICES=0x28de/0x1205"
        )

        self.assertIn(
            ("Controller filter conflict", "SDL_GAMECONTROLLER_IGNORE_DEVICES"),
            _marks(issues),
        )
        self.assertIn(
            "come back", _reason(issues, "Controller filter conflict")
        )


class SteamInputDependencyTests(unittest.TestCase):
    """Settings that only configure a feature that is switched off."""

    def test_spoofing_needs_steam_input_to_be_on(self):
        issues = _check(
            "PROTON_NO_STEAMINPUT=1 PROTON_SPOOF_STEAMINPUT_VIDPID=0x28DE/0x11FF"
        )

        self.assertIn(
            ("Steam Input conflict", "PROTON_SPOOF_STEAMINPUT_VIDPID"),
            _marks(issues),
        )

    def test_the_virtual_gamepad_settings_need_it_too(self):
        issues = _check(
            "PROTON_NO_STEAMINPUT=1 "
            "SDL_GAMECONTROLLER_ALLOW_STEAM_VIRTUAL_GAMEPAD=1"
        )

        self.assertIn(
            ("Steam Input conflict",
             "SDL_GAMECONTROLLER_ALLOW_STEAM_VIRTUAL_GAMEPAD"),
            _marks(issues),
        )

    def test_leaving_steam_input_on_reports_nothing(self):
        self.assertEqual(
            _check("PROTON_SPOOF_STEAMINPUT_VIDPID=0x28DE/0x11FF"), []
        )

    def test_turning_steam_input_off_on_its_own_is_fine(self):
        self.assertEqual(_check("PROTON_NO_STEAMINPUT=1"), [])

    def test_emulate_is_not_reported_against_the_switch_it_pairs_with(self):
        """PROTON_EMULATE_STEAMINPUT is what SDL input checks for, not a Steam Input consumer."""
        issues = _check("PROTON_NO_STEAMINPUT=1 PROTON_EMULATE_STEAMINPUT=1")

        self.assertNotIn(
            ("Steam Input conflict", "PROTON_EMULATE_STEAMINPUT"), _marks(issues)
        )


class WaylandKeepsSteamInputOnTests(unittest.TestCase):
    """Wayland keeps Steam Input on by default, so nothing is said about it."""

    STEAM_INPUT_SETTINGS = (
        ("SDL_GAMECONTROLLER_IGNORE_DEVICES", "0x28DE/0x1304"),
        ("SDL_GAMECONTROLLER_ALLOW_STEAM_VIRTUAL_GAMEPAD", "1"),
        ("SteamVirtualGamepadInfo", "/tmp/pad"),
    )
    RETIRED_CATEGORY = "Steam Input off by default on Wayland"

    def test_the_steam_input_settings_are_accepted(self):
        for name, value in self.STEAM_INPUT_SETTINGS:
            with self.subTest(name=name):
                self.assertEqual(_check(f"{name}={value}"), [])

    def test_the_retired_warning_is_never_raised(self):
        """Not for one setting and not for all of them."""
        everything = " ".join(
            f"{name}={value}" for name, value in self.STEAM_INPUT_SETTINGS
        )
        for text in (
            everything,
            f"PROTON_EMULATE_STEAMINPUT=1 {everything}",
            f"PROTON_NO_STEAMINPUT=0 {everything}",
            f"PROTON_NO_STEAMINPUT=1 {everything}",
            "PROTON_SPOOF_STEAMINPUT_VIDPID=0x28DE/0x11FF",
        ):
            with self.subTest(text=text):
                self.assertNotIn(
                    self.RETIRED_CATEGORY,
                    _categories(_check(text)),
                )

    def test_nothing_tells_the_user_to_add_the_old_escape_hatch(self):
        """PROTON_NO_STEAMINPUT=0 is the default, not something to add."""
        issues = _check(
            "SDL_GAMECONTROLLER_ALLOW_STEAM_VIRTUAL_GAMEPAD=1 "
            "SteamVirtualGamepadInfo=/tmp/pad",
        )

        self.assertEqual(
            [i.reason for i in issues if "PROTON_NO_STEAMINPUT=0" in i.reason],
            [],
        )

    def test_emulate_on_its_own_is_not_reported(self):
        self.assertEqual(_check("PROTON_EMULATE_STEAMINPUT=1"), [])

    def test_switching_steam_input_off_on_purpose_is_still_reported(self):
        """The dependency rule covers a deliberate off switch; no Wayland rule is needed."""
        issues = _check(
            "PROTON_NO_STEAMINPUT=1 SteamVirtualGamepadInfo=/tmp/pad"
        )

        self.assertIn(
            ("Steam Input conflict", "SteamVirtualGamepadInfo"), _marks(issues)
        )
        self.assertNotIn(self.RETIRED_CATEGORY, _categories(issues))

    def test_the_offered_switch_is_the_one_that_turns_steam_input_off(self):
        """0 is the default on both backends, so 1 is the setting worth a box."""
        from winsteam.game_env.options import OPTION_BY_KEY

        option = OPTION_BY_KEY["PROTON_NO_STEAMINPUT"]

        self.assertEqual(option.pair, "PROTON_NO_STEAMINPUT=1")
        self.assertNotIn("defaults this to 1", option.detail)

    def test_the_display_backend_is_not_an_input_of_the_check(self):
        import inspect

        self.assertNotIn("wayland",
                         inspect.signature(validate_environment).parameters)

    def test_an_unrelated_setting_reports_nothing(self):
        self.assertEqual(_check("MANGOHUD=1"), [])


class HidrawScopeTests(unittest.TestCase):
    def test_enabling_raw_hid_for_everything_is_still_called_out(self):
        issues = _check("PROTON_ENABLE_HIDRAW=1")

        self.assertIn(
            ("Controller input conflict", "PROTON_ENABLE_HIDRAW"), _marks(issues)
        )

    def test_a_scoped_device_list_is_accepted(self):
        self.assertEqual(_check("PROTON_ENABLE_HIDRAW=0x054C/0x0CE6"), [])

    def test_enabling_and_disabling_raw_hid_at_once_is_a_conflict(self):
        issues = _check("PROTON_ENABLE_HIDRAW=0x1/0x2 PROTON_DISABLE_HIDRAW=1")

        self.assertIn(
            ("Controller input conflict", "PROTON_DISABLE_HIDRAW"), _marks(issues)
        )
