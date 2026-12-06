"""The overlay harness asks KWin over the session bus and hears its scripts answer there."""

import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "overlay_harness_kwin", ROOT / "overlay-harness.py")
harness = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(harness)

GAME = {"caption": "Outlast", "pid": 4242, "x": 1920, "y": 0,
        "w": 1920, "h": 1080}
TERMINAL = {"caption": "Steam notes : vim — Konsole", "pid": 77, "x": 0,
            "y": 0, "w": 1920, "h": 1080}

HEAD = "#!%s -SE\nimport json, os, re, sys, time\nSTATE = %r\nNAME = %r\n"
RECORD = """
def said(name, default=""):
    try:
        with open(os.path.join(STATE, name)) as f:
            return f.read()
    except OSError:
        return default

def note(name, entry):
    with open(os.path.join(STATE, name), "a") as f:
        f.write(json.dumps(entry) + "\\n")

note("calls", [NAME] + sys.argv[1:])
"""
# KWin as dbus-send reaches it: scripts are loaded by name, started, and unloaded.
KWIN = RECORD + """
args = sys.argv[1:]
method = [a for a in args if a.startswith("org.kde.kwin.Scripting.")]
if "--session" not in args or "--dest=org.kde.KWin" not in args \\
        or "/Scripting" not in args or len(method) != 1:
    sys.exit(1)
strings = [a[7:] for a in args if a.startswith("string:")]
replies = any(a.startswith("--print-reply") for a in args)
loaded = os.path.join(STATE, "loaded")
verb = method[0].rsplit(".", 1)[1]
if verb == "loadScript" and len(strings) == 2:
    ident = said("load-id", "0").strip()
    if os.path.exists(os.path.join(loaded, strings[1])):
        ident = "-1"
    if not ident.startswith("-"):
        with open(os.path.join(loaded, strings[1]), "w") as f:
            f.write(strings[0])
    if replies:
        print("   int32 " + ident)
    sys.exit(int(said("load-rc", "0")))
elif verb == "start" and not strings:
    if said("start-rc", "0").strip() != "0":
        sys.exit(1)
    answers = json.loads(said("answers", "{}"))
    # The stand-in waits for the listener, so a loaded machine cannot make the first run go unheard.
    ends = time.monotonic() + 10
    while not said("listener-misses") and not os.listdir(os.path.join(STATE, "attached")) \\
            and time.monotonic() < ends:
        time.sleep(0.01)
    for plugin in sorted(os.listdir(loaded)):
        path = said(os.path.join("loaded", plugin))
        with open(path) as f:
            js = f.read()
        kind = os.path.basename(path).rsplit("-kwin-", 1)[1][:-3]
        note("scripts", [kind, js])
        call = re.search(r"callDBus\\('([^']*)', '([^']*)', '([^']*)',"
                         r" '([^']*)', '([^']*) ' \\+ text\\)", js)
        if not call or js.count("report(") < 2 or kind not in answers:
            continue
        service, obj, interface, member, nonce = call.groups()
        # The stand-in bus carries a call to the desktop shell; one to KWin's own name never leaves KWin.
        if service != "org.kde.plasmashell":
            continue
        stray = said("stray")
        for text in ([stray] if stray else []) + [nonce + " " + answers[kind]]:
            note("bus", {"service": service, "path": obj, "interface": interface,
                         "member": member, "text": text})
elif verb == "unloadScript" and len(strings) == 1:
    try:
        os.unlink(os.path.join(loaded, strings[0]))
    except OSError:
        pass
    if replies:
        print("   boolean true")
else:
    sys.exit(1)
"""
# The bus listener: it prints the calls that match its rule, from the moment it has attached.
LISTENER = RECORD + """
with open(os.path.join(STATE, "listeners", str(os.getpid())), "w"):
    pass
rule = dict(part.split("=", 1) for part in sys.argv[-1].split(",") if "=" in part)
ends = time.monotonic() + 20
while len(said("bus").splitlines()) < int(said("listener-misses", "0")) \\
        and time.monotonic() < ends:
    time.sleep(0.01)
seen = len(said("bus").splitlines())
with open(os.path.join(STATE, "attached", str(os.getpid())), "w"):
    pass
while time.monotonic() < ends:
    lines = said("bus").splitlines()
    for line in lines[seen:]:
        call = json.loads(line)
        if rule.get("type") != "'method_call'" \\
                or rule.get("interface") != "'%s'" % call["interface"]:
            continue
        text = ("method call time=1.5 sender=:1.9 -> destination=%s serial=7 path=%s;"
                " interface=%s; member=%s\\n   string \\"%s\\"\\n"
                % (call["service"], call["path"], call["interface"], call["member"],
                   call["text"]))
        half = len(text) - 9 if said("listener-halves") else len(text)
        sys.stdout.write(text[:half])
        sys.stdout.flush()
        if half < len(text):
            time.sleep(0.25)
            sys.stdout.write(text[half:])
            sys.stdout.flush()
    seen = len(lines)
    time.sleep(0.01)
"""
QUIET = RECORD + "print('nothing of this session')\n"
CAPTURE = RECORD + """
with open(sys.argv[sys.argv.index("-o") + 1], "w") as f:
    f.write("picture")
"""


class Session(unittest.TestCase):
    """A session whose only programs are stand-ins: KWin, the bus listener, input and capture."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name) / "state"
        self.bin = Path(directory.name) / "bin"
        self.out = Path(directory.name) / "out"
        for folder in (self.state / "loaded", self.state / "listeners",
                       self.state / "attached", self.bin, self.out):
            folder.mkdir(parents=True)
        for name, body in (("dbus-send", KWIN), ("dbus-monitor", LISTENER),
                           ("journalctl", QUIET), ("qdbus-qt6", QUIET),
                           ("ydotool", RECORD), ("spectacle", CAPTURE)):
            program = self.bin / name
            program.write_text(HEAD % (sys.executable, str(self.state), name) + body)
            program.chmod(0o755)
        self.logged = []
        for patcher in (
                patch.dict(os.environ, {"PATH": str(self.bin)}),
                patch.object(harness, "OUT_DIR", self.out),
                patch.object(harness, "session_pid", lambda pid: pid == GAME["pid"]),
                patch.object(harness, "session_pids", lambda: [GAME["pid"]]),
                patch.object(harness, "log", self.logged.append)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.kwin(active=json.dumps(GAME), cursor="2880.4 540", activate="ran",
                  geometry="1920 0 1920 1080")
        self.addCleanup(self.nothing_is_left)

    def kwin(self, **answers):
        """What each of KWin's scripts reports; a script left out reports nothing."""
        (self.state / "answers").write_text(json.dumps(answers))

    def say(self, name, text):
        (self.state / name).write_text(text)

    def noted(self, name):
        try:
            lines = (self.state / name).read_text().splitlines()
        except OSError:
            return []
        return [json.loads(line) for line in lines]

    def calls(self, program):
        return [call[1:] for call in self.noted("calls") if call[0] == program]

    def asked(self, verb):
        """How often KWin's scripting interface was asked to do this."""
        return sum(f"org.kde.kwin.Scripting.{verb}" in call
                   for call in self.calls("dbus-send"))

    def nothing_is_left(self):
        alive = [pid for pid in os.listdir(self.state / "listeners")
                 if os.path.exists(f"/proc/{pid}")]
        for pid in alive:
            os.kill(int(pid), 9)
        self.assertEqual(alive, [], "a bus listener outlived its question")
        self.assertEqual(os.listdir(self.state / "loaded"), [],
                         "a script stayed loaded in KWin")


class Reading(Session):
    def test_the_focused_window_is_read(self):
        self.assertEqual(harness.kwin_active_window(), GAME)

    def test_no_focused_window_is_an_empty_answer(self):
        self.kwin(active="{}")

        self.assertEqual(harness.kwin_active_window(), {})

    def test_the_pointer_is_read(self):
        self.assertEqual(harness.kwin_cursor_pos(), (2880, 540))

    def test_a_windows_geometry_is_read(self):
        self.assertEqual(harness.kwin_geometry(["Outlast"]), (1920, 0, 1920, 1080))

    def test_no_matching_window_has_no_geometry(self):
        for answer in ("", "1920 0 1920", "1920 0 1920 1080 7"):
            with self.subTest(answer=answer):
                self.kwin(geometry=answer)

                self.assertIsNone(harness.kwin_geometry(["Outlast"]))
        self.assertEqual(self.asked("start"), 3, "an empty answer was asked for again")

    def test_activating_says_that_the_script_ran(self):
        self.assertIs(harness.kwin_activate(["Outlast"]), True)
        self.assertEqual(self.asked("start"), 1)

    def test_an_answer_that_is_not_what_was_asked_is_no_answer(self):
        for answer in ("[1, 2]", '"Outlast"', "{"):
            with self.subTest(answer=answer):
                self.kwin(active=answer, cursor=answer)

                self.assertIsNone(harness.kwin_active_window())
                self.assertIsNone(harness.kwin_cursor_pos())

    def test_a_caption_with_quotes_and_spaces_arrives_whole(self):
        window = dict(GAME, caption='The "Last" Night  —  Demo "')
        self.kwin(active=json.dumps(window))

        self.assertEqual(harness.kwin_active_window(), window)


class Asking(Session):
    def test_only_the_bus_tools_are_run(self):
        self.assertEqual(harness.kwin_active_window(), GAME)
        self.assertEqual(harness.kwin_cursor_pos(), (2880, 540))
        self.assertEqual(harness.kwin_geometry(["Outlast"]), (1920, 0, 1920, 1080))
        self.assertTrue(harness.kwin_activate(["Outlast"]))

        self.assertEqual({call[0] for call in self.noted("calls")},
                         {"dbus-send", "dbus-monitor"})

    def test_the_answer_crosses_the_bus_to_the_desktop_shell(self):
        self.assertEqual(harness.kwin_active_window(), GAME)

        call, = self.noted("bus")
        listener, = self.calls("dbus-monitor")
        self.assertEqual(call["service"], "org.kde.plasmashell")
        self.assertEqual(call["member"], "report")
        self.assertIn("--session", listener)
        self.assertEqual(listener[-1],
                         "type='method_call',interface='%s'" % call["interface"])

    def test_each_question_is_asked_under_a_name_of_its_own(self):
        self.assertEqual(harness.kwin_cursor_pos(), (2880, 540))
        self.assertEqual(harness.kwin_cursor_pos(), (2880, 540))

        first, second = (call["text"].split()[0] for call in self.noted("bus"))
        self.assertNotEqual(first, second)

    def test_another_questions_answer_is_not_taken(self):
        self.say("stray", "WSACTIVE1x1 " + json.dumps(TERMINAL))

        self.assertEqual(harness.kwin_active_window(), GAME)

    def test_a_line_still_being_written_is_not_taken(self):
        self.say("listener-halves", "1")

        self.assertEqual(harness.kwin_active_window(), GAME)
        self.assertEqual(harness.kwin_cursor_pos(), (2880, 540))
        self.assertEqual(self.asked("start"), 2, "a line that came in two parts was asked for again")

    def test_a_listener_that_attaches_late_hears_the_second_run(self):
        self.say("listener-misses", "1")

        self.assertEqual(harness.kwin_active_window(), GAME)
        self.assertEqual(self.asked("start"), 2)
        self.assertEqual(self.asked("unloadScript"), 2)

    def test_a_script_is_unloaded_once_it_has_answered(self):
        self.assertEqual(harness.kwin_active_window(), GAME)

        self.assertEqual([self.asked(verb) for verb in
                          ("loadScript", "start", "unloadScript")], [1, 1, 1])
        verbs = [arg.rsplit(".", 1)[1] for call in self.calls("dbus-send")
                 for arg in call if arg.startswith("org.kde.kwin.Scripting.")]
        self.assertEqual(verbs, ["loadScript", "start", "unloadScript"])

    def test_a_silent_kwin_is_asked_three_times_and_then_left(self):
        self.kwin()

        self.assertIsNone(harness.kwin_active_window())
        self.assertEqual([self.asked(verb) for verb in
                          ("loadScript", "start", "unloadScript")], [3, 3, 3])

    def test_a_script_kwin_refuses_is_not_started(self):
        self.say("load-id", "-1")

        self.assertIsNone(harness.kwin_active_window())
        self.assertIsNone(harness.kwin_cursor_pos())
        self.assertIs(harness.kwin_activate(["Outlast"]), False)
        self.assertEqual([self.asked(verb) for verb in ("loadScript", "start")], [3, 0])

    def test_a_load_that_fails_is_not_believed_for_the_number_it_printed(self):
        self.say("load-rc", "1")

        self.assertIsNone(harness.kwin_active_window())
        self.assertEqual([self.asked(verb) for verb in
                          ("loadScript", "start", "unloadScript")], [1, 0, 1])

    def test_the_listener_is_ended_as_soon_as_the_answer_is_in(self):
        asked = time.monotonic()

        self.assertEqual(harness.kwin_cursor_pos(), (2880, 540))
        self.assertLess(time.monotonic() - asked, 5)

    def test_a_script_that_does_not_start_is_unloaded_and_not_tried_again(self):
        self.say("start-rc", "1")

        self.assertIsNone(harness.kwin_active_window())
        self.assertEqual([self.asked(verb) for verb in
                          ("loadScript", "start", "unloadScript")], [1, 1, 1])

    def test_without_the_bus_tools_nothing_is_read(self):
        for missing in ("dbus-send", "dbus-monitor"):
            with self.subTest(missing=missing):
                (self.bin / missing).rename(self.bin / "kept")

                self.assertIsNone(harness.kwin_active_window())
                self.assertIsNone(harness.kwin_cursor_pos())
                self.assertIsNone(harness.kwin_geometry(["Outlast"]))
                self.assertIs(harness.kwin_activate(["Outlast"]), False)
                (self.bin / "kept").rename(self.bin / missing)

    def test_a_folder_that_cannot_hold_the_script_is_no_answer(self):
        with patch.object(harness, "OUT_DIR", self.out / "absent"):
            self.assertIsNone(harness.kwin_active_window())
            self.assertIs(harness.kwin_activate(["Outlast"]), False)
        self.assertEqual(self.noted("calls"), [])


class Scripts(Session):
    """What the scripts handed to KWin hold; KWin itself is a stand-in that does not run them."""

    def script(self, kind):
        found = [js for name, js in self.noted("scripts") if name == kind]
        self.assertEqual(len(found), 1)
        return found[0]

    def test_the_focus_script_reports_the_window_as_json(self):
        harness.kwin_active_window()

        js = self.script("active")
        self.assertIn("workspace.activeWindow", js)
        self.assertIn("report(JSON.stringify(w ? {caption: String(w.caption || ''),"
                      " pid: w.pid, x: g.x, y: g.y, w: g.width, h: g.height} : {}));", js)

    def test_the_pointer_script_reports_both_coordinates(self):
        harness.kwin_cursor_pos()

        self.assertIn("report(workspace.cursorPos.x + ' ' + workspace.cursorPos.y);",
                      self.script("cursor"))

    def test_the_geometry_script_matches_captions_in_lower_case_and_reports_once(self):
        harness.kwin_geometry(["OutLast", "Steam"])

        js = self.script("geometry")
        self.assertIn('var needles = ["outlast", "steam"];', js)
        self.assertIn("found = g.x + ' ' + g.y + ' ' + g.width + ' ' + g.height;", js)
        self.assertTrue(js.endswith("report(found);"))
        self.assertEqual(js.count("report("), 2)

    def test_the_activation_script_touches_the_sessions_windows_only(self):
        harness.kwin_activate(["OutLast"], pin=(1920, 0))

        js = self.script("activate")
        self.assertIn('var needles = ["outlast"];', js)
        self.assertIn("var pids = [4242];", js)
        self.assertIn("if (pids.indexOf(w.pid) === -1) continue;", js)
        self.assertIn("g.x = 1920; g.y = 0;", js)
        self.assertTrue(js.endswith("report('ran');"))


class Guarding(Session):
    """The input guard, with the focus and the pointer read through the stand-in KWin."""

    def test_a_session_window_has_the_focus(self):
        self.assertEqual(harness.input_focus(), (True, GAME["caption"], GAME))

    def test_a_key_goes_to_the_focused_game(self):
        self.assertTrue(harness.ydotool("key", "42:1", "15:1"))

        self.assertEqual(self.calls("ydotool"), [["key", "42:1", "15:1"]])

    def test_a_key_is_withheld_from_a_window_outside_the_session(self):
        self.kwin(active=json.dumps(TERMINAL), cursor="400 300")

        self.assertFalse(harness.ydotool("key", "42:1", "15:1"))
        self.assertFalse(harness.ydotool("click", "0xC0"))
        self.assertEqual(self.calls("ydotool"), [])
        self.assertEqual(len(self.logged), 2)
        for message in self.logged:
            self.assertIn(f"pid {TERMINAL['pid']}", message)
            self.assertNotIn(TERMINAL["caption"], message)

    def test_a_key_is_withheld_when_the_focus_cannot_be_read(self):
        self.kwin(active="{")

        self.assertFalse(harness.ydotool("key", "28:1", "28:0"))
        self.assertEqual(self.calls("ydotool"), [])
        self.assertEqual(self.logged, [
            "  input guard: the focused window could not be read; key not sent"])

    def test_a_click_goes_out_with_the_pointer_inside_the_game(self):
        self.assertTrue(harness.ydotool("click", "0xC0"))

        self.assertEqual(self.calls("ydotool"), [["click", "0xC0"]])

    def test_a_click_is_withheld_with_the_pointer_outside_or_unread(self):
        for cursor in ("1919 540", "3840 540", "2880 1080", ""):
            with self.subTest(cursor=cursor):
                self.kwin(active=json.dumps(GAME), cursor=cursor)

                self.assertFalse(harness.ydotool("click", "0xC0"))
        self.assertEqual(self.calls("ydotool"), [])

    def test_the_capture_is_taken_while_the_game_has_the_focus(self):
        shot = self.out / "shot.png"

        self.assertTrue(harness.screenshot(shot))
        self.assertEqual(self.calls("spectacle"), [["-b", "-n", "-a", "-o", str(shot)]])

    def test_no_capture_of_a_window_outside_the_session(self):
        self.kwin(active=json.dumps(TERMINAL))

        self.assertFalse(harness.screenshot(self.out / "shot.png"))
        self.assertEqual(self.calls("spectacle"), [])
        self.assertEqual([m for m in self.logged if TERMINAL["caption"] in m], [])


if __name__ == "__main__":
    unittest.main()
