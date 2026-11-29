import importlib.util
import io
import os
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


import winsteam_launchopts as launchopts


def config_text(apps):
    """A localconfig.vdf shaped the way the Windows client writes one."""
    body = []
    for appid, keys in apps:
        body.append(f'\t\t\t\t\t"{appid}"')
        body.append("\t\t\t\t\t{")
        for key, value in keys:
            body.append(f'\t\t\t\t\t\t"{key}"\t\t"{value}"')
        body.append("\t\t\t\t\t}")
    return (
        '"UserLocalConfigStore"\n{\n'
        '\t"Software"\n\t{\n'
        '\t\t"Valve"\n\t\t{\n'
        '\t\t\t"Steam"\n\t\t\t{\n'
        '\t\t\t\t"apps"\n\t\t\t\t{\n'
        + "\n".join(body)
        + ("\n" if body else "")
        + "\t\t\t\t}\n\t\t\t}\n\t\t}\n\t}\n}\n"
    )


DEFAULT_APPS = [
    ("620", [("LaunchOptions", "-novid"), ("cloud", "1")]),
    ("440", [("Hidden", "0")]),
    ("1091500", [("LaunchOptions", "")]),
]


class LaunchOptsCase(unittest.TestCase):
    """Every test gets its own throwaway Steam directory."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.steam = Path(self._tmp.name) / "Steam"
        self.enterContext(patch.object(launchopts, "_steam",
                                        lambda: self.steam))
        # Nothing in these tests may look for, or wait on, a real client.
        self.enterContext(patch.object(launchopts, "steam_client_running",
                                       return_value=False))
        # Nor may any of them reach the notes of the install they run on:
        # a broken `set` that noted what it wrote left a file in the real
        # state directory (2026-11-27, from a mutation run).
        self.record = Path(self._tmp.name) / "state" / "launch-options.json"
        self.enterContext(patch.object(launchopts, "_record_path",
                                       lambda: self.record))

    def write_config(self, apps=None, user="123", text=None):
        directory = self.steam / "userdata" / user / "config"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "localconfig.vdf"
        path.write_text(config_text(apps if apps is not None else DEFAULT_APPS)
                        if text is None else text)
        return path


class ConfigPathTests(LaunchOptsCase):
    def test_the_single_user_config_is_found(self):
        path = self.write_config()

        self.assertEqual(launchopts.config_path(), path)

    def test_no_config_at_all_is_a_clear_refusal_rather_than_a_traceback(self):
        with self.assertRaises(launchopts.LaunchOptsError) as raised:
            launchopts.config_path()

        self.assertIn("no localconfig.vdf", str(raised.exception))
        self.assertIn(str(self.steam), str(raised.exception))

    def test_several_accounts_pick_one_deterministically_and_say_which(self):
        for user in ("300", "100", "200"):
            self.write_config(user=user)
        stderr = io.StringIO()

        with patch.object(launchopts.sys, "stderr", stderr):
            first = launchopts.config_path()
            second = launchopts.config_path()

        self.assertEqual(first, second)
        self.assertIn("3 user configs", stderr.getvalue())
        self.assertIn(str(first), stderr.getvalue())

    def test_a_stray_file_that_is_not_a_user_config_is_ignored(self):
        path = self.write_config()
        (self.steam / "userdata" / "localconfig.vdf").write_text("x")

        self.assertEqual(launchopts.config_path(), path)


class FindBlockTests(LaunchOptsCase):
    def test_a_block_is_reported_as_key_open_and_close(self):
        lines = ['"apps"', "{", '\t"620"', "\t{", "\t}", "}"]

        self.assertEqual(launchopts.find_block(lines, 0, "apps"), (0, 1, 5))

    def test_the_close_brace_is_the_matching_one_not_the_first(self):
        lines = ['"apps"', "{", '\t"620"', "\t{", '\t\t"k"\t"v"', "\t}", "}"]
        _key, _open, close = launchopts.find_block(lines, 0, "apps")

        self.assertEqual(lines[close].strip(), "}")
        self.assertEqual(close, 6)

    def test_a_blank_line_between_the_key_and_its_brace_is_tolerated(self):
        lines = ['"apps"', "", "   ", "{", "}"]

        self.assertEqual(launchopts.find_block(lines, 0, "apps"), (0, 3, 4))

    def test_an_absent_key_is_reported_as_nothing_found(self):
        lines = ['"apps"', "{", "}"]

        self.assertIsNone(launchopts.find_block(lines, 0, "shortcuts"))

    def test_a_key_with_a_value_on_the_line_is_not_a_block(self):
        lines = ['"apps"\t"3"', "{", "}"]

        self.assertIsNone(launchopts.find_block(lines, 0, "apps"))

    def test_the_search_starts_where_it_is_told_to(self):
        lines = ['"620"', "{", "}", '"620"', "{", "}"]

        self.assertEqual(launchopts.find_block(lines, 0, "620")[0], 0)
        self.assertEqual(launchopts.find_block(lines, 1, "620")[0], 3)

    def test_a_key_holding_regex_metacharacters_is_matched_literally(self):
        lines = ['"a.c"', "{", "}"]

        self.assertIsNotNone(launchopts.find_block(lines, 0, "a.c"))
        self.assertIsNone(launchopts.find_block(lines, 0, "abc"))


class GetTests(LaunchOptsCase):
    def test_a_stored_value_comes_back_as_written(self):
        self.write_config()

        self.assertEqual(launchopts.launch_options("620"), "-novid")

    def test_an_app_with_no_launch_options_key_reads_as_empty(self):
        self.write_config()

        # Distinct from "no app block": the app is configured, the box is not.
        self.assertEqual(launchopts.launch_options("440"), "")

    def test_an_empty_launch_options_value_reads_as_empty(self):
        self.write_config()

        self.assertEqual(launchopts.launch_options("1091500"), "")

    def test_an_app_that_was_never_configured_reads_as_nothing(self):
        self.write_config()

        self.assertIsNone(launchopts.launch_options("999999"))

    def test_an_appid_appearing_outside_the_apps_block_is_not_picked_up(self):
        text = config_text([("620", [("LaunchOptions", "-novid")])])
        text += '"AnotherSection"\n{\n\t"999"\n\t{\n\t\t"LaunchOptions"\t\t"-bad"\n\t}\n}\n'
        self.write_config(text=text)

        self.assertIsNone(launchopts.launch_options("999"))

    def test_a_file_with_no_apps_block_is_a_clear_refusal(self):
        self.write_config(text='"UserLocalConfigStore"\n{\n}\n')

        with self.assertRaises(launchopts.LaunchOptsError) as raised:
            launchopts.launch_options("620")

        self.assertIn("apps", str(raised.exception))

    def test_undecodable_bytes_do_not_stop_the_rest_being_read(self):
        path = self.write_config()
        path.write_bytes(config_text(DEFAULT_APPS).encode()
                         .replace(b"-novid", b"-novid \xff\xfe"))

        self.assertTrue(launchopts.launch_options("620").startswith("-novid"))


class SetTests(LaunchOptsCase):
    def other_lines(self, path, appid):
        """Everything in the file that is not the app's own block."""
        lines = path.read_text().splitlines()
        _key, opened, closed = launchopts.find_block(
            lines, 0, appid
        ) or (0, 0, 0)
        return lines[:opened - 1] + lines[closed + 1:]

    def test_an_existing_value_is_replaced(self):
        path = self.write_config()

        with patch("sys.stdout", io.StringIO()):
            launchopts.set_launch_options("620", "-novid -w 1920 -h 1080")

        self.assertEqual(launchopts.launch_options("620"), "-novid -w 1920 -h 1080")
        self.assertIn('"cloud"', path.read_text())

    def test_a_value_survives_the_round_trip_unchanged(self):
        # Anything written must read back identically, or the next component to
        # ask what a game's launch options are gets a different answer from the
        # one that was set.
        values = [
            "-novid",
            "-w 1920 -h 1080",
            "  leading and trailing  ",
            "--flag=value with spaces",
            "-lang=français ☃",
            "a;b && c | d",
            "$(whoami) `id` ${HOME}",
            "'single quoted'",
            "%command% -extra",
            "-x" * 400,
            "",
        ]
        self.write_config()
        for value in values:
            with self.subTest(value=value):
                with patch("sys.stdout", io.StringIO()):
                    launchopts.set_launch_options("620", value)
                self.assertEqual(launchopts.launch_options("620"), value)

    def test_writing_the_same_value_twice_changes_nothing_the_second_time(self):
        path = self.write_config()

        with patch("sys.stdout", io.StringIO()):
            launchopts.set_launch_options("620", "-novid -fullscreen")
            once = path.read_text()
            launchopts.set_launch_options("620", "-novid -fullscreen")

        self.assertEqual(path.read_text(), once)

    def test_other_apps_are_left_alone(self):
        path = self.write_config()
        before = self.other_lines(path, "620")

        with patch("sys.stdout", io.StringIO()):
            launchopts.set_launch_options("620", "-changed")

        self.assertEqual(self.other_lines(path, "620"), before)
        self.assertEqual(launchopts.launch_options("440"), "")
        self.assertEqual(launchopts.launch_options("1091500"), "")

    def test_an_app_with_no_launch_options_key_gains_one(self):
        self.write_config()

        with patch("sys.stdout", io.StringIO()):
            launchopts.set_launch_options("440", "-console")

        self.assertEqual(launchopts.launch_options("440"), "-console")
        self.assertEqual(launchopts.launch_options("620"), "-novid")

    def test_an_unconfigured_app_gets_a_new_block(self):
        self.write_config()
        stdout = io.StringIO()

        with patch("sys.stdout", stdout):
            launchopts.set_launch_options("70", "-oldschool")

        self.assertEqual(launchopts.launch_options("70"), "-oldschool")
        self.assertIn("created app block", stdout.getvalue())

    def test_a_block_created_for_one_app_is_visible_to_the_listing(self):
        self.write_config()
        stdout = io.StringIO()

        with patch("sys.stdout", stdout):
            launchopts.set_launch_options("70", "-oldschool")
            stdout.truncate(0)
            stdout.seek(0)
            launchopts.list_all()

        self.assertIn("70: -oldschool", stdout.getvalue())

    def test_clearing_a_value_leaves_the_app_configured_but_empty(self):
        self.write_config()

        with patch("sys.stdout", io.StringIO()):
            launchopts.set_launch_options("620", "")

        self.assertEqual(launchopts.launch_options("620"), "")

    def test_the_file_stays_parseable_after_a_write(self):
        path = self.write_config()

        with patch("sys.stdout", io.StringIO()):
            launchopts.set_launch_options("620", "-a")
            launchopts.set_launch_options("70", "-b")
            launchopts.set_launch_options("440", "-c")

        lines = path.read_text().splitlines()
        self.assertIsNotNone(launchopts.find_block(lines, 0, "apps"))
        self.assertEqual(
            path.read_text().count("{"), path.read_text().count("}")
        )
        for appid, expected in (("620", "-a"), ("70", "-b"), ("440", "-c")):
            self.assertEqual(launchopts.launch_options(appid), expected)

    def test_a_running_client_blocks_the_edit_and_the_file_is_untouched(self):
        # The client rewrites this file on exit, so an edit made now would be
        # thrown away silently.
        path = self.write_config()
        before = path.read_bytes()

        with patch.object(launchopts, "steam_client_running", return_value=True):
            with self.assertRaises(launchopts.LaunchOptsError) as raised:
                launchopts.set_launch_options("620", "-lost")

        self.assertIn("steam.exe is running", str(raised.exception))
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse((Path(str(path) + ".bak")).exists())

    def test_a_backup_is_left_beside_the_config(self):
        path = self.write_config()
        before = path.read_text()

        with patch("sys.stdout", io.StringIO()):
            launchopts.set_launch_options("620", "-changed")

        backup = Path(str(path) + ".bak")
        self.assertTrue(backup.is_file())
        self.assertEqual(backup.read_text(), before)

    def test_a_backup_that_cannot_be_written_does_not_block_the_edit(self):
        # A .bak left behind by another user must not make the tool refuse.
        self.write_config()
        stderr = io.StringIO()

        with (
            patch.object(launchopts.shutil, "copy2",
                         side_effect=PermissionError(13, "Permission denied")),
            patch("sys.stdout", io.StringIO()),
            patch.object(launchopts.sys, "stderr", stderr),
        ):
            launchopts.set_launch_options("620", "-still-written")

        self.assertEqual(launchopts.launch_options("620"), "-still-written")
        self.assertIn("could not write backup", stderr.getvalue())


class ListAllTests(LaunchOptsCase):
    def run_list(self):
        stdout = io.StringIO()
        with patch("sys.stdout", stdout):
            launchopts.list_all()
        return stdout.getvalue()

    def test_each_configured_app_is_listed_against_its_value(self):
        self.write_config([
            ("620", [("LaunchOptions", "-novid")]),
            ("400", [("LaunchOptions", "-windowed")]),
        ])
        output = self.run_list()

        self.assertIn("620: -novid", output)
        self.assertIn("400: -windowed", output)

    def test_apps_with_nothing_set_are_not_listed(self):
        self.write_config()
        output = self.run_list()

        self.assertIn("620", output)
        self.assertNotIn("440", output)
        self.assertNotIn("1091500", output)

    def test_an_empty_apps_block_lists_nothing(self):
        self.write_config([])

        self.assertEqual(self.run_list(), "")


class ClientRunningTests(unittest.TestCase):
    """steam_client_running is scoped to WinSteam's own prefix, so a Steam
    running in another wine prefix is not mistaken for ours."""

    def setUp(self):
        import winsteam.env as env_mod
        self.env_mod = env_mod
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.proc = Path(directory.name)
        self.enterContext(patch.object(env_mod, "PROC", self.proc))

    def add_process(self, pid, comm, wineprefix):
        d = self.proc / str(pid)
        d.mkdir()
        (d / "comm").write_text(comm + "\n")
        (d / "environ").write_bytes(f"WINEPREFIX={wineprefix}\0".encode())

    def test_a_client_in_our_prefix_is_running(self):
        self.add_process(101, "steam.exe", self.env_mod.env.prefix)
        self.assertTrue(launchopts.steam_client_running())

    def test_a_client_in_a_different_prefix_is_not_ours(self):
        self.add_process(102, "steam.exe", "/home/someone/.wine")
        self.assertFalse(launchopts.steam_client_running())

    def test_a_non_client_process_in_our_prefix_does_not_count(self):
        self.add_process(103, "wineserver", self.env_mod.env.prefix)
        self.assertFalse(launchopts.steam_client_running())

    def test_nothing_running_reads_as_down(self):
        self.assertFalse(launchopts.steam_client_running())

    def test_an_unscannable_proc_is_assumed_running(self):
        # Fail safe: refusing to write is recoverable, clobbering a live
        # config is not.
        with patch.object(self.env_mod, "PROC", self.proc / "gone"):
            self.assertTrue(launchopts.steam_client_running())


class MainTests(LaunchOptsCase):
    def run_main(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("sys.stdout", stdout), patch("sys.stderr", stderr):
            code = launchopts.main(["winsteam_launchopts.py"] + argv)
        self.err = stderr.getvalue()
        return code, stdout.getvalue()

    def test_get_prints_the_value(self):
        self.write_config()

        self.assertEqual(self.run_main(["get", "620"]), (0, "-novid\n"))

    def test_get_distinguishes_an_unconfigured_app_from_an_empty_value(self):
        self.write_config()
        missing = self.run_main(["get", "999999"])
        empty = self.run_main(["get", "440"])

        self.assertEqual(missing, (0, "(no app block)\n"))
        self.assertEqual(empty, (0, "\n"))

    def test_set_writes_the_value_given(self):
        self.write_config()
        code, _output = self.run_main(["set", "620", "-w 800"])

        self.assertEqual(code, 0)
        self.assertEqual(launchopts.launch_options("620"), "-w 800")

    def test_list_needs_no_appid(self):
        self.write_config()
        code, output = self.run_main(["list"])

        self.assertEqual(code, 0)
        self.assertIn("620: -novid", output)

    def test_usage_is_shown_and_refused_when_nothing_is_asked_for(self):
        code, output = self.run_main([])

        self.assertEqual(code, 2)
        self.assertEqual(output, "")
        self.assertIn("winsteam_launchopts.py", self.err)

    def test_a_command_needing_an_appid_without_one_is_refused(self):
        for argv in (["get"], ["set"]):
            with self.subTest(argv=argv):
                code, output = self.run_main(argv)
                self.assertEqual(code, 2)
                self.assertEqual(output, "")
                self.assertIn("usage: winsteam_launchopts.py", self.err)

    def test_an_unknown_command_is_refused(self):
        code, output = self.run_main(["frobnicate", "620"])

        self.assertEqual(code, 2)
        self.assertEqual(output, "")
        self.assertIn("usage: winsteam_launchopts.py", self.err)


class EscapeRoundTripTests(LaunchOptsCase):
    def test_backslashes_and_quotes_survive_the_round_trip(self):
        self.write_config()
        values = [
            r"-path C:\\games\\hl2",
            'say "hi"',
            r'mixed "quoted" and C:\\path',
            "\\",
            '"',
            r"trailing\\",
        ]
        for value in values:
            with self.subTest(value=value):
                with patch("sys.stdout", io.StringIO()):
                    launchopts.set_launch_options("620", value)
                self.assertEqual(launchopts.launch_options("620"), value)

    def test_repeated_writes_do_not_accumulate_escaping(self):
        # winsteam-game.sh writes on every launch, so a value that grows a
        # backslash each time becomes unusable after a few starts.
        self.write_config()
        value = r"-path C:\\games"
        for _ in range(5):
            with patch("sys.stdout", io.StringIO()):
                launchopts.set_launch_options(
                    "620", launchopts.launch_options("620") if _ else value
                )
        self.assertEqual(launchopts.launch_options("620"), value)

    def test_a_line_break_is_refused_rather_than_written(self):
        path = self.write_config()
        before = path.read_text()
        with patch("sys.stdout", io.StringIO()):
            with self.assertRaises(launchopts.LaunchOptsError):
                launchopts.set_launch_options("620", 'x"\n\t"999"')
        self.assertEqual(path.read_text(), before)

    def test_a_carriage_return_is_refused_too(self):
        path = self.write_config()
        before = path.read_text()
        with patch("sys.stdout", io.StringIO()):
            with self.assertRaises(launchopts.LaunchOptsError):
                launchopts.set_launch_options("620", "a\rb")
        self.assertEqual(path.read_text(), before)


def config_text_with(apps, indent="\t\t\t\t\t", eol="\n"):
    """The same config, written with the indentation and line ending given."""
    text = config_text(apps)
    out = []
    for line in text.split("\n"):
        stripped = line.lstrip("\t")
        depth = len(line) - len(stripped)
        if depth == 5:
            line = indent + stripped
        out.append(line)
    return eol.join(out)


class SignedInAccountTests(LaunchOptsCase):
    def registry(self, active, before=""):
        """A prefix whose user.reg holds BEFORE and then the client's own key
        with ActiveUser=ACTIVE, for both modules that read it."""
        import contextlib
        import winsteam.login as login
        prefix = Path(self._tmp.name) / "prefix"
        prefix.mkdir(parents=True, exist_ok=True)
        (prefix / "user.reg").write_text(
            'WINE REGISTRY Version 2\n\n' + before +
            '[Software\\\\Valve\\\\Steam]\n'
            f'"ActiveUser"=dword:{active:08x}\n')
        stack = contextlib.ExitStack()
        for module in (launchopts, login):
            stack.enter_context(patch.object(module, "env",
                                             SimpleNamespace(prefix=prefix)))
        return stack

    def test_an_old_clients_copy_of_the_key_does_not_sign_anyone_in(self):
        # The plain key is the one the current client writes; a nonzero
        # leftover under Wow6432Node is an older client's.
        stale = ('[Software\\\\Wow6432Node\\\\Valve\\\\Steam]\n'
                 '"ActiveUser"=dword:0000012c\n\n')
        with self.registry(0, before=stale):
            self.assertIsNone(launchopts._active_account_id())

    def test_the_plain_key_wins_over_an_old_clients_copy(self):
        stale = ('[Software\\\\Wow6432Node\\\\Valve\\\\Steam]\n'
                 '"ActiveUser"=dword:0000012c\n\n')
        with self.registry(200, before=stale):
            self.assertEqual(launchopts._active_account_id(), "200")

    def test_the_account_the_client_is_signed_in_to_is_the_one_written_to(self):
        for user in ("300", "100", "200"):
            self.write_config(user=user)

        with self.registry(300), patch.object(launchopts.sys, "stderr",
                                              io.StringIO()):
            chosen = launchopts.config_path()

        self.assertEqual(chosen.parent.parent.name, "300")

    def test_a_signed_out_registry_falls_back_and_says_it_could_not_tell(self):
        for user in ("300", "100"):
            self.write_config(user=user)
        stderr = io.StringIO()

        with self.registry(0), patch.object(launchopts.sys, "stderr", stderr):
            chosen = launchopts.config_path()

        self.assertEqual(chosen.parent.parent.name, "100")
        self.assertIn("no signed-in account", stderr.getvalue())

    def test_one_account_is_used_without_consulting_the_registry(self):
        path = self.write_config(user="100")

        with patch.object(launchopts, "_active_account_id",
                          side_effect=AssertionError("asked anyway")):
            self.assertEqual(launchopts.config_path(), path)


class IndentationTests(LaunchOptsCase):
    """A config the client indented some other way is still read and written."""

    def test_a_listing_never_attributes_one_apps_options_to_another(self):
        self.write_config(text=config_text_with(
            [("620", [("LaunchOptions", "-novid")]),
             ("440", [("LaunchOptions", "-console")])],
            indent="\t\t\t\t"))
        stdout = io.StringIO()

        with patch("sys.stdout", stdout):
            launchopts.list_all()

        self.assertIn("620: -novid", stdout.getvalue())
        self.assertIn("440: -console", stdout.getvalue())
        self.assertNotIn("None:", stdout.getvalue())

    def test_a_new_block_is_written_with_the_indentation_the_file_uses(self):
        path = self.write_config(text=config_text_with(
            [("620", [("LaunchOptions", "-novid")])], indent="\t\t\t\t"))

        with patch("sys.stdout", io.StringIO()):
            launchopts.set_launch_options("70", "-oldschool")

        lines = path.read_text().split("\n")
        indents = [re.match(r"^(\t*)", line).group(1)
                   for line in lines if re.match(r'^\t*"\d+"$', line)]
        self.assertEqual(set(indents), {"\t\t\t\t"})

    def test_an_app_written_into_an_oddly_indented_file_is_read_back(self):
        self.write_config(text=config_text_with(
            [("620", [("LaunchOptions", "-novid")])], indent="\t\t\t\t"))
        stdout = io.StringIO()

        with patch("sys.stdout", stdout):
            launchopts.set_launch_options("70", "-oldschool")
            stdout.truncate(0)
            stdout.seek(0)
            launchopts.list_all()

        self.assertIn("70: -oldschool", stdout.getvalue())


    def test_a_rewritten_option_keeps_the_indentation_of_its_line(self):
        text = config_text([("620", [("LaunchOptions", "-novid")])])
        path = self.write_config(text=re.sub(
            r'^\t+"LaunchOptions"', '   "LaunchOptions"', text, flags=re.M))

        with patch("sys.stdout", io.StringIO()):
            launchopts.set_launch_options("620", "-oldschool")

        self.assertIn('   "LaunchOptions"\t\t"-oldschool"',
                      path.read_text().split("\n"))

    def test_an_added_option_takes_the_indentation_of_the_apps_first_line(self):
        text = config_text([("620", [("cloud", "1")])])
        path = self.write_config(text=re.sub(
            r'^\t+"cloud"', '  "cloud"', text, flags=re.M))

        with patch("sys.stdout", io.StringIO()):
            launchopts.set_launch_options("620", "-oldschool")

        self.assertIn('  "LaunchOptions"\t\t"-oldschool"',
                      path.read_text().split("\n"))


class UntouchedBytesTests(LaunchOptsCase):
    def test_carriage_returns_elsewhere_in_the_file_are_left_alone(self):
        path = self.write_config()
        path.write_bytes(config_text_with(DEFAULT_APPS, eol="\r\n")
                         .encode("utf-8"))
        before = path.read_bytes()

        with patch("sys.stdout", io.StringIO()):
            launchopts.set_launch_options("620", "-w 800")

        after = path.read_bytes()
        self.assertEqual(after.count(b"\r\n"), before.count(b"\r\n"))
        self.assertIn(b'"LaunchOptions"\t\t"-w 800"\r\n', after)
        self.assertEqual(launchopts.launch_options("620"), "-w 800")

    def test_no_stray_newline_is_added_to_a_file_that_had_none(self):
        path = self.write_config()
        path.write_bytes(config_text(DEFAULT_APPS).encode("utf-8").rstrip(b"\n"))

        with patch("sys.stdout", io.StringIO()):
            launchopts.set_launch_options("620", "-w 800")

        self.assertFalse(path.read_bytes().endswith(b"\n\n"))
        self.assertFalse(path.read_bytes().endswith(b"\n"))

    def test_bytes_that_are_not_valid_text_survive_an_edit(self):
        path = self.write_config()
        path.write_bytes(config_text(DEFAULT_APPS).encode("utf-8")
                         .replace(b'"440"', b'"440\xff"'))

        with patch("sys.stdout", io.StringIO()):
            launchopts.set_launch_options("620", "-w 800")

        self.assertIn(b'"440\xff"', path.read_bytes())


class BackupTests(LaunchOptsCase):
    def test_the_backup_keeps_what_the_client_wrote_across_repeated_edits(self):
        path = self.write_config()
        original = path.read_bytes()

        with patch("sys.stdout", io.StringIO()):
            launchopts.set_launch_options("620", "-first")
            launchopts.set_launch_options("620", "-second")

        self.assertEqual(path.with_name(path.name + ".bak").read_bytes(),
                         original)


class ClearingTests(LaunchOptsCase):
    def run_main(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(launchopts.sys, "stderr", stderr), \
                patch("sys.stdout", stdout):
            code = launchopts.main(["winsteam_launchopts.py"] + argv)
        return code, stdout.getvalue() + stderr.getvalue()

    def test_set_with_no_value_at_all_does_not_quietly_empty_the_options(self):
        self.write_config()

        code, output = self.run_main(["set", "620"])

        self.assertEqual(code, 2)
        self.assertEqual(launchopts.launch_options("620"), "-novid")
        self.assertIn("--clear", output)

    def test_clearing_is_still_possible_when_asked_for_plainly(self):
        self.write_config()

        for argv in (["set", "620", "--clear"], ["set", "440", ""]):
            with self.subTest(argv=argv):
                self.assertEqual(self.run_main(argv)[0], 0)
        self.assertEqual(launchopts.launch_options("620"), "")
        self.assertEqual(launchopts.launch_options("440"), "")


class WhatWinSteamWroteTests(LaunchOptsCase):
    """Emptying a game's ARGS= wrote nothing at all, so the launch option
    from before stayed in Steam for good (Sekiro kept a test's argument).
    The tool now notes what it wrote from ARGS= and takes back exactly
    that; what the user typed into Steam is not in its notes."""

    # The real function, kept before the base class replaces it.
    REAL_RECORD_PATH = staticmethod(launchopts._record_path)

    def setUp(self):
        super().setUp()
        self.state = self.record.parent
        self.conf = Path(self._tmp.name) / "games.conf"
        self.conf.write_text("")
        self.enterContext(patch.object(launchopts, "env", SimpleNamespace(
            state=self.state, games_conf=self.conf,
            prefix=Path(self._tmp.name) / "pfx")))

    def games(self, **args):
        """The games file: appid -> its ARGS= (a block each)."""
        self.conf.write_text("".join(
            f"[{appid[1:]}]\nNAME=game {appid[1:]}\nARGS={value}\n\n"
            for appid, value in args.items()))

    def notes(self):
        import json
        return json.loads(self.record.read_text())

    def run_main(self, *argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(launchopts.sys, "stderr", stderr), \
                patch("sys.stdout", stdout):
            code = launchopts.main(["winsteam_launchopts.py", *argv])
        return code, stdout.getvalue(), stderr.getvalue()

    # -- noting ---------------------------------------------------------
    def test_arguments_written_for_a_game_are_noted(self):
        self.write_config()
        self.games(_440="-console")

        code, _out, _err = self.run_main("args", "440", "-console")

        self.assertEqual(code, 0)
        self.assertEqual(launchopts.launch_options("440"), "-console")
        self.assertEqual(self.notes(), {"440": "-console"})

    def test_a_later_value_replaces_the_note(self):
        self.write_config()
        self.games(_440="-b")

        self.run_main("args", "440", "-a")
        self.run_main("args", "440", "-b")

        self.assertEqual(self.notes(), {"440": "-b"})

    def test_a_plain_set_notes_nothing(self):
        # The migration writes the Linux client's launch options this way.
        # No ARGS= stands behind them, so a note would have them emptied at
        # the next start of the client.
        self.write_config()
        self.run_main("reconcile")

        self.run_main("set", "440", "-from-linux")
        code, out, _err = self.run_main("reconcile")

        self.assertEqual(self.notes(), {})
        self.assertEqual(out, "")
        self.assertEqual(launchopts.launch_options("440"), "-from-linux")

    def test_args_refuses_an_empty_value_instead_of_noting_it(self):
        self.write_config()

        for argv in (("args", "620"), ("args", "620", "")):
            with self.subTest(argv=argv):
                code, _out, err = self.run_main(*argv)

                self.assertEqual(code, 2)
                self.assertIn("reconcile", err)
        self.assertEqual(launchopts.launch_options("620"), "-novid")
        self.assertFalse(self.record.exists())

    def test_a_write_that_is_refused_is_not_noted(self):
        self.write_config()
        self.games(_620="-novid")
        self.run_main("reconcile")

        with patch.object(launchopts, "steam_client_running",
                          return_value=True):
            code, _out, _err = self.run_main("args", "440", "-lost")

        self.assertEqual(code, 1)
        self.assertEqual(self.notes(), {"620": "-novid"})

    # -- taking back ----------------------------------------------------
    def test_emptied_arguments_take_the_written_option_back(self):
        self.write_config()
        self.games(_440="-console")
        self.run_main("args", "440", "-console")
        self.games(_440="")

        code, out, _err = self.run_main("reconcile")

        self.assertEqual(code, 0)
        self.assertEqual(launchopts.launch_options("440"), "")
        self.assertIn("440: its arguments were emptied", out)
        self.assertIn("(-console)", out)
        self.assertEqual(self.notes(), {})

    def test_taking_back_leaves_the_file_as_it_was_before_the_write(self):
        """The block had no LaunchOptions line (440's in the fixture);
        taking the option back left `"LaunchOptions" ""` in it, and printed
        "set LaunchOptions for 440: (cleared)" before the sentence."""
        path = self.write_config()
        before = path.read_bytes()
        self.games(_440="-console")
        self.run_main("args", "440", "-console")
        self.assertNotEqual(path.read_bytes(), before)
        self.games(_440="")

        code, out, _err = self.run_main("reconcile")

        self.assertEqual(code, 0)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(out, "440: its arguments were emptied, so the "
                         "launch option WinSteam wrote was removed "
                         "(-console)\n")

    def test_taking_back_an_option_written_over_another_removes_the_line(self):
        # 620 had "-novid" before; what WinSteam wrote replaced it, and
        # nothing remembers the old text: the line goes, the block stays.
        path = self.write_config()
        self.games(_620="-console")
        self.run_main("args", "620", "-console")
        self.games(_620="")

        self.run_main("reconcile")

        text = path.read_text()
        self.assertEqual(launchopts.launch_options("620"), "")
        self.assertIn('\t\t\t\t\t"620"\n\t\t\t\t\t{\n\t\t\t\t\t\t"cloud"\t\t"1"\n'
                      "\t\t\t\t\t}\n", text)
        self.assertEqual(text.count("LaunchOptions"), 1)   # 1091500's own

    def test_removing_from_a_block_with_no_line_writes_nothing(self):
        path = self.write_config()
        before = path.stat().st_mtime_ns, path.read_bytes()

        for appid in ("440", "999"):            # no line; no block at all
            with self.subTest(appid=appid):
                self.assertFalse(launchopts.remove_launch_options(appid))
        self.assertTrue(launchopts.remove_launch_options("620"))

        self.assertNotEqual(path.read_bytes(), before[1])
        backup = path.with_name("localconfig.vdf.bak")
        self.assertEqual(backup.read_bytes(), before[1])
        backup.unlink()
        written = path.stat().st_mtime_ns, path.read_bytes()
        self.assertFalse(launchopts.remove_launch_options("620"))
        self.assertEqual((path.stat().st_mtime_ns, path.read_bytes()), written)
        self.assertFalse(backup.exists())

    def test_a_game_whose_block_is_gone_is_taken_back_too(self):
        self.write_config()
        self.games(_440="-console")
        self.run_main("args", "440", "-console")
        self.games()

        self.run_main("reconcile")

        self.assertEqual(launchopts.launch_options("440"), "")

    def test_arguments_of_spaces_only_count_as_emptied(self):
        self.write_config()
        self.games(_440="-console")
        self.run_main("args", "440", "-console")
        self.games(_440="   ")

        self.run_main("reconcile")

        self.assertEqual(launchopts.launch_options("440"), "")

    def test_an_option_the_user_changed_in_steam_is_left_alone(self):
        self.write_config()
        self.games(_440="-console")
        self.run_main("args", "440", "-console")
        self.games(_440="")
        launchopts.set_launch_options("440", "-console -typed-in-steam")

        _code, out, _err = self.run_main("reconcile")

        self.assertEqual(launchopts.launch_options("440"),
                         "-console -typed-in-steam")
        self.assertIn("440: its launch option was changed in Steam", out)
        # And it is not looked at again: it is the user's now.
        self.assertEqual(self.notes(), {})

    def test_an_option_the_user_typed_for_another_game_is_never_touched(self):
        self.write_config()             # 620 holds -novid, typed in Steam
        self.games(_440="-console")
        self.run_main("args", "440", "-console")
        self.games(_440="")
        before = launchopts.launch_options("620")

        self.run_main("reconcile")

        self.assertEqual(launchopts.launch_options("620"), before)
        self.assertEqual(launchopts.launch_options("1091500"), "")

    def test_a_game_that_still_has_arguments_keeps_its_option(self):
        self.write_config()
        self.games(_440="-console", _620="-w 800")
        self.run_main("args", "440", "-console")
        self.run_main("args", "620", "-w 800")
        self.games(_440="-console", _620="")

        _code, out, _err = self.run_main("reconcile")

        self.assertEqual(launchopts.launch_options("440"), "-console")
        self.assertEqual(launchopts.launch_options("620"), "")
        self.assertEqual(self.notes(), {"440": "-console"})
        self.assertNotIn("440:", out)

    def test_nothing_to_take_back_leaves_the_config_untouched(self):
        path = self.write_config()
        self.games(_440="-console")
        self.run_main("args", "440", "-console")
        before = path.read_bytes()

        code, out, _err = self.run_main("reconcile")

        self.assertEqual((code, out), (0, ""))
        self.assertEqual(path.read_bytes(), before)

    def test_nothing_is_taken_back_while_the_client_runs(self):
        # It would write its own copy of the file back on exit.
        path = self.write_config()
        self.games(_440="-console")
        self.run_main("args", "440", "-console")
        self.games(_440="")
        before = path.read_bytes()

        with patch.object(launchopts, "steam_client_running",
                          return_value=True):
            code, out, _err = self.run_main("reconcile")

        self.assertEqual((code, out), (0, ""))
        self.assertEqual(path.read_bytes(), before)
        # Kept for the next start, when the client is down.
        self.assertEqual(self.notes(), {"440": "-console"})

    # -- an install from before the notes ---------------------------------
    def test_the_first_use_notes_what_an_earlier_version_wrote(self):
        """Every game whose launch option is its ARGS= word for word."""
        path = self.write_config()      # 620: -novid; 1091500: empty
        self.games(_620="-novid", _440="-never-launched", _70="",
                   _1091500="")
        before = path.read_bytes()

        code, out, _err = self.run_main("reconcile")

        self.assertEqual((code, out), (0, ""))
        self.assertEqual(self.notes(), {"620": "-novid"})
        self.assertEqual(path.read_bytes(), before)

    def test_what_an_earlier_version_wrote_can_then_be_taken_back(self):
        self.write_config()
        self.games(_620="-novid")
        self.run_main("reconcile")
        self.games(_620="")

        self.run_main("reconcile")

        self.assertEqual(launchopts.launch_options("620"), "")

    def test_the_first_write_keeps_what_an_earlier_version_wrote(self):
        self.write_config()
        self.games(_620="-novid", _440="-console")

        self.run_main("args", "440", "-console")

        self.assertEqual(self.notes(), {"440": "-console", "620": "-novid"})

    def test_an_option_typed_in_steam_is_not_taken_for_an_earlier_write(self):
        self.write_config()             # 620: -novid, and no ARGS= for it
        self.games(_440="")

        self.run_main("reconcile")

        self.assertEqual(self.notes(), {})
        self.assertEqual(launchopts.launch_options("620"), "-novid")

    def test_an_emptied_note_file_is_not_seeded_again(self):
        self.write_config()
        self.games(_440="")
        self.run_main("reconcile")
        self.assertEqual(self.notes(), {})
        # Typed into Steam and into the games file alike, afterwards.
        self.games(_620="-novid")

        self.run_main("reconcile")

        self.assertEqual(self.notes(), {})

    # -- things that are not there ----------------------------------------
    def test_before_the_client_ever_signed_in_there_is_nothing_to_do(self):
        self.games(_440="-console")

        code, out, err = self.run_main("reconcile")

        self.assertEqual((code, out, err), (0, "", ""))
        self.assertFalse(self.record.exists())

    def test_without_a_games_file_nothing_is_taken_back_or_noted_wrongly(self):
        self.write_config()
        self.conf.unlink()

        code, out, _err = self.run_main("reconcile")

        self.assertEqual((code, out), (0, ""))
        self.assertEqual(self.notes(), {})
        self.assertEqual(launchopts.launch_options("620"), "-novid")

    def test_a_games_file_that_cannot_be_read_takes_nothing_back(self):
        # Read as a file with no games, every option WinSteam wrote would
        # count as emptied and be removed from Steam.
        path = self.write_config()
        self.state.mkdir(parents=True)
        self.record.write_text('{"620": "-novid"}\n')
        self.conf.unlink()
        self.conf.mkdir()
        config_before, notes_before = path.read_bytes(), self.record.read_bytes()

        with self.assertRaises(launchopts.LaunchOptsError):
            launchopts.reconcile()
        code, out, err = self.run_main("reconcile")

        self.assertEqual((code, out), (1, ""))
        self.assertIn(f"cannot read {self.conf}", err)
        self.assertEqual(path.read_bytes(), config_before)
        self.assertEqual(self.record.read_bytes(), notes_before)

    def test_no_notes_are_seeded_from_a_games_file_that_cannot_be_read(self):
        self.write_config()
        self.conf.unlink()
        self.conf.mkdir()

        code, out, _err = self.run_main("reconcile")

        self.assertEqual((code, out), (0, ""))
        self.assertFalse(self.record.exists())
        self.assertEqual(launchopts.launch_options("620"), "-novid")

    def test_notes_that_cannot_be_read_take_nothing_back(self):
        path = self.write_config()
        self.games(_620="")
        self.state.mkdir(parents=True)
        before = path.read_bytes()
        for rubbish in ("{not json", '["620"]', '{"620": 5}'):
            with self.subTest(rubbish=rubbish):
                self.record.write_text(rubbish)

                code, out, _err = self.run_main("reconcile")

                self.assertEqual((code, out), (0, ""))
                self.assertEqual(path.read_bytes(), before)

    def test_the_notes_live_in_the_state_directory(self):
        with patch.object(launchopts, "env",
                          SimpleNamespace(state=Path("/somewhere/state"))):
            path = WhatWinSteamWroteTests.REAL_RECORD_PATH()

        self.assertEqual(path, Path("/somewhere/state/launch-options.json"))

    def test_usage_names_the_two_new_commands(self):
        _code, out, err = self.run_main()

        self.assertEqual(out, "")
        self.assertIn("winsteam_launchopts.py args APPID", err)
        self.assertIn("reconcile", err)


class WholeFileWriteTests(LaunchOptsCase):
    """localconfig.vdf holds the client's state for every game, and the notes
    are what reconcile trusts: a write cut short (a full disk, the process
    killed) must leave either file as it was, never half of it."""

    def no_space(self):
        import winsteam.atomicfile
        return patch.object(winsteam.atomicfile.os, "fsync",
                            side_effect=OSError(28, "No space left on device"))

    def test_set_puts_a_new_file_in_place_of_the_old_one(self):
        path = self.write_config()
        before = path.stat().st_ino

        with patch("sys.stdout", io.StringIO()):
            launchopts.set_launch_options("620", "-changed")

        self.assertNotEqual(path.stat().st_ino, before)
        self.assertEqual(launchopts.launch_options("620"), "-changed")
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()),
                         ["localconfig.vdf", "localconfig.vdf.bak"])

    def test_a_set_cut_short_leaves_the_config_as_it_was(self):
        path = self.write_config()
        before = path.read_bytes()

        with patch("sys.stdout", io.StringIO()), self.no_space(), \
                self.assertRaises(OSError):
            launchopts.set_launch_options("620", "-changed")

        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()),
                         ["localconfig.vdf", "localconfig.vdf.bak"])

    def test_a_removal_cut_short_leaves_the_config_as_it_was(self):
        path = self.write_config()
        before = path.read_bytes()

        with self.no_space(), self.assertRaises(OSError):
            launchopts.remove_launch_options("620")

        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(launchopts.launch_options("620"), "-novid")

    def test_a_note_cut_short_leaves_the_notes_as_they_were(self):
        self.record.parent.mkdir(parents=True)
        self.record.write_text('{"620": "-novid"}\n')
        before = self.record.stat().st_ino

        with self.no_space(), self.assertRaises(OSError):
            launchopts.note_written("440", "-w 1920")

        self.assertEqual(self.record.read_text(), '{"620": "-novid"}\n')
        self.assertEqual([p.name for p in self.record.parent.iterdir()],
                         ["launch-options.json"])
        launchopts.note_written("440", "-w 1920")
        self.assertNotEqual(self.record.stat().st_ino, before)
        self.assertEqual(launchopts._load_record(),
                         {"620": "-novid", "440": "-w 1920"})


if __name__ == "__main__":
    unittest.main()
