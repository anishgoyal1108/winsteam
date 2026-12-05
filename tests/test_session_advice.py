"""What the launcher is told to say in a session that is not a Wayland desktop."""
import os
import unittest
from unittest.mock import patch

from winsteam import display

GAMESCOPE = (
    "This is a gamescope session (Game Mode). WinSteam is made for the desktop session and "
    "is not tested here: switch to the desktop to play through it.")
X11 = (
    "This is an X11 session. WinSteam is made for a Wayland session: with native Wayland on "
    "(Settings, Display backend) the client and games do not appear here, and with it off "
    "X11 is not tested.")
WAYLAND_DESKTOP = {"WAYLAND_DISPLAY": "wayland-0", "XDG_SESSION_TYPE": "wayland",
                   "XDG_CURRENT_DESKTOP": "KDE", "DISPLAY": ":1"}


def advice(environ=None):
    """display.session_advice(), or None from a version that has no such function."""
    asked = getattr(display, "session_advice", None)
    if asked is None:
        return None
    return asked() if environ is None else asked(environ)


class SessionAdviceTests(unittest.TestCase):

    def test_a_wayland_desktop_needs_no_word(self):
        self.assertEqual(advice(WAYLAND_DESKTOP), "")
        self.assertEqual(advice({"WAYLAND_DISPLAY": "wayland-1"}), "")

    def test_a_gamescope_session_is_named_by_its_desktop(self):
        for desktop in ("gamescope", "Gamescope", "gamescope:KDE"):
            with self.subTest(desktop=desktop):
                self.assertEqual(
                    advice({**WAYLAND_DESKTOP, "XDG_CURRENT_DESKTOP": desktop}), GAMESCOPE)

    def test_a_gamescope_session_is_known_by_the_display_it_gives_its_programs(self):
        self.assertEqual(
            advice({**WAYLAND_DESKTOP, "GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"}), GAMESCOPE)
        self.assertEqual(advice({**WAYLAND_DESKTOP, "GAMESCOPE_WAYLAND_DISPLAY": ""}), "")

    def test_gamescope_is_said_before_x11(self):
        self.assertEqual(advice({"XDG_CURRENT_DESKTOP": "gamescope", "XDG_SESSION_TYPE": "x11",
                                 "DISPLAY": ":0"}), GAMESCOPE)

    def test_an_x11_session_is_known_by_its_type(self):
        for kind in ("x11", "X11"):
            with self.subTest(kind=kind):
                self.assertEqual(advice({"XDG_SESSION_TYPE": kind}), X11)

    def test_an_x_server_started_by_hand_is_an_x11_session_too(self):
        self.assertEqual(advice({"XDG_SESSION_TYPE": "tty", "DISPLAY": ":0"}), X11)
        self.assertEqual(advice({"DISPLAY": ":0"}), X11)

    def test_with_a_wayland_display_an_x_display_beside_it_changes_nothing(self):
        self.assertEqual(
            advice({"WAYLAND_DISPLAY": "wayland-0", "XDG_SESSION_TYPE": "x11", "DISPLAY": ":0"}),
            "")

    def test_with_no_display_at_all_nothing_is_claimed(self):
        self.assertEqual(advice({}), "")
        self.assertEqual(advice({"XDG_SESSION_TYPE": "tty"}), "")
        self.assertEqual(advice({"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": ""}), "")

    def test_the_session_of_the_running_program_is_read_unless_another_is_given(self):
        with patch.dict(os.environ, {"XDG_SESSION_TYPE": "x11"}, clear=True):
            self.assertEqual(advice(), X11)
        with patch.dict(os.environ, WAYLAND_DESKTOP, clear=True):
            self.assertEqual(advice(), "")


if __name__ == "__main__":
    unittest.main()
