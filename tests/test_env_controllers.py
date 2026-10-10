"""Controller path conflicts, measured against the installed Proton and prefix.

Two mechanisms, and they are not the same shape. Selecting SDL input assigns
over the other controller settings:

    if "sdlinput" in self.compat_config:
        self.env["PROTON_DISABLE_HIDRAW"] = "1"
        self.env["PROTON_NO_STEAMINPUT"] = "1"
        del SDL_GAMECONTROLLER_IGNORE_DEVICES
        if not PROTON_EMULATE_STEAMINPUT:
            del SteamVirtualGamepadInfo
            del SDL_GAMECONTROLLER_ALLOW_STEAM_VIRTUAL_GAMEPAD

The Wayland path only defaults, whatever the comment above it says:

    # Steam input does not work on wayland
    self.env.setdefault("PROTON_NO_STEAMINPUT", "1")
    if nonzero(self.env["PROTON_NO_STEAMINPUT"]):
        del SDL_GAMECONTROLLER_IGNORE_DEVICES
        del SteamVirtualGamepadInfo
        del SDL_GAMECONTROLLER_ALLOW_STEAM_VIRTUAL_GAMEPAD

Read back out of a live prefix under Wayland, with `cmd /c set`:

    nothing set                     -> NO_STEAMINPUT=1, the three names deleted
    NO_STEAMINPUT=0                 -> all three arrive intact
    USE_SDL=1 EMULATE=1             -> deleted anyway; the Wayland block runs first
    USE_SDL=1 EMULATE=1 NO_STEAM=0  -> kept, but NO_STEAMINPUT forced back to 1

So Wayland turns Steam Input off by *default*, and PROTON_NO_STEAMINPUT=0 is a
working escape hatch. PROTON_ENABLE_HIDRAW is not tested against the SDL path:
tracing a real Steam Controller through the prefix with WINEDEBUG=+hid showed
all five of its interfaces created as is_hidraw 1 either way, so there is no
measured breakage to report.
"""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from winsteam_game_env_catalog import KNOWN_NAMES
from winsteam_game_env_validation import parse_environment, validate_environment


def _check(text, wayland=None):
    return validate_environment(
        parse_environment(text, "game").entries, "dxvk", "nvidia",
        wayland=wayland,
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
        """Measured: the device stays is_hidraw 1 on both paths.

        Tracing a real Steam Controller through the prefix with WINEDEBUG=+hid
        created all five of its interfaces as is_hidraw 1 with and without
        PROTON_USE_SDL. Warning about it would be inventing a failure.
        """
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
        """PROTON_EMULATE_STEAMINPUT is what SDL input checks for, not a
        Steam Input consumer, so it must not be flagged as depending on it."""
        issues = _check("PROTON_NO_STEAMINPUT=1 PROTON_EMULATE_STEAMINPUT=1")

        self.assertNotIn(
            ("Steam Input conflict", "PROTON_EMULATE_STEAMINPUT"), _marks(issues)
        )


class WaylandDefaultsSteamInputOffTests(unittest.TestCase):
    """Wayland defaults Steam Input off. It does not make it unavailable.

    Proton's own comment says "Steam input does not work on wayland", but the
    line under it is a setdefault guarded by nonzero(), so PROTON_NO_STEAMINPUT=0
    survives and none of the deletions run. Confirmed by reading the environment
    back out of a live prefix under Wayland rather than from the comment.
    """

    DELETED = (
        ("SDL_GAMECONTROLLER_IGNORE_DEVICES", "0x28DE/0x1304"),
        ("SDL_GAMECONTROLLER_ALLOW_STEAM_VIRTUAL_GAMEPAD", "1"),
        ("SteamVirtualGamepadInfo", "/tmp/pad"),
    )
    CATEGORY = "Steam Input off by default on Wayland"

    def test_the_deleted_settings_are_reported_under_wayland(self):
        for name, value in self.DELETED:
            with self.subTest(name=name):
                issues = _check(f"{name}={value}", wayland=True)

                self.assertIn((self.CATEGORY, name), _marks(issues))

    def test_setting_steam_input_on_explicitly_keeps_them(self):
        """The escape hatch, measured: all three arrive intact."""
        for name, value in self.DELETED:
            with self.subTest(name=name):
                issues = _check(
                    f"PROTON_NO_STEAMINPUT=0 {name}={value}", wayland=True
                )

                self.assertNotIn(self.CATEGORY, _categories(issues))

    def test_the_reason_offers_the_escape_hatch(self):
        issues = _check(
            "SDL_GAMECONTROLLER_ALLOW_STEAM_VIRTUAL_GAMEPAD=1", wayland=True
        )

        reason = _reason(issues, self.CATEGORY)
        self.assertIn("PROTON_NO_STEAMINPUT=0", reason)

    def test_the_reason_does_not_send_the_user_to_xwayland(self):
        """Switching the display backend is not the fix, and never was."""
        issues = _check("SteamVirtualGamepadInfo=/tmp/pad", wayland=True)

        self.assertNotIn("XWayland", _reason(issues, self.CATEGORY))

    def test_emulating_steam_input_does_not_rescue_them_here(self):
        """Measured: the Wayland deletions run before Proton reads it.

        On the SDL path PROTON_EMULATE_STEAMINPUT=1 keeps the virtual gamepad
        settings. Under Wayland it does not, because the block that deletes them
        runs earlier and never consults it.
        """
        issues = _check(
            "PROTON_EMULATE_STEAMINPUT=1 SteamVirtualGamepadInfo=/tmp/pad",
            wayland=True,
        )

        self.assertIn((self.CATEGORY, "SteamVirtualGamepadInfo"), _marks(issues))
        self.assertIn("EMULATE_STEAMINPUT", _reason(issues, self.CATEGORY))

    def test_settings_proton_never_deletes_are_left_alone(self):
        """PROTON_SPOOF_STEAMINPUT_VIDPID is not in either del block."""
        issues = _check(
            "PROTON_SPOOF_STEAMINPUT_VIDPID=0x28DE/0x11FF", wayland=True
        )

        self.assertNotIn(self.CATEGORY, _categories(issues))

    def test_emulate_on_its_own_is_not_reported(self):
        """It is not deleted under Wayland, so there is nothing to say."""
        self.assertEqual(_check("PROTON_EMULATE_STEAMINPUT=1", wayland=True), [])

    def test_xwayland_leaves_steam_input_alone(self):
        self.assertEqual(
            _check("SteamVirtualGamepadInfo=/tmp/pad", wayland=False), []
        )

    def test_an_unknown_display_backend_says_nothing(self):
        """A caller that does not know must not get a guess."""
        self.assertEqual(_check("SteamVirtualGamepadInfo=/tmp/pad"), [])

    def test_steam_input_already_off_is_not_reported_twice(self):
        """The dependency rule already covers it, and says more."""
        issues = _check(
            "PROTON_NO_STEAMINPUT=1 SteamVirtualGamepadInfo=/tmp/pad",
            wayland=True,
        )

        self.assertNotIn(self.CATEGORY, _categories(issues))

    def test_wayland_alone_reports_nothing(self):
        self.assertEqual(_check("MANGOHUD=1", wayland=True), [])


class HidrawScopeTests(unittest.TestCase):
    """The pre-existing rules, kept honest alongside the new ones."""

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
