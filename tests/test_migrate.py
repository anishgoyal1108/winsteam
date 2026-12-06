import contextlib
import hashlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import winsteam_migrate as migrate

# The real one, kept before the test case replaces it.
REAL_RUN = subprocess.run


@contextlib.contextmanager
def captured():
    """Swallow the command output and hand both streams back for assertions."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        yield out, err


def snapshot(root):
    """The paths of a tree and each file's size, mtime and contents, to detect any disturbance."""
    root = Path(root)
    state = {}
    for path in sorted(root.rglob("*")):
        rel = str(path.relative_to(root))
        if path.is_dir():
            state[rel] = "dir"
        else:
            info = path.stat()
            state[rel] = (
                info.st_size,
                info.st_mtime_ns,
                hashlib.sha256(path.read_bytes()).hexdigest(),
            )
    return state


def localconfig(entries, extra_app_keys=()):
    """A localconfig.vdf as the Linux client writes one: apps five levels deep, tab separated."""
    body = []
    for appid, opts in entries:
        body.append(f'\t\t\t\t\t"{appid}"')
        body.append("\t\t\t\t\t{")
        body.append('\t\t\t\t\t\t"LastPlayed"\t\t"1700000000"')
        if opts is not None:
            body.append(f'\t\t\t\t\t\t"LaunchOptions"\t\t"{opts}"')
        for key, value in extra_app_keys:
            body.append(f'\t\t\t\t\t\t"{key}"\t\t"{value}"')
        body.append("\t\t\t\t\t}")
    return (
        '"UserLocalConfigStore"\n{\n'
        '\t"Software"\n\t{\n'
        '\t\t"Valve"\n\t\t{\n'
        '\t\t\t"Steam"\n\t\t\t{\n'
        '\t\t\t\t"apps"\n\t\t\t\t{\n'
        + "\n".join(body)
        + "\n\t\t\t\t}\n\t\t\t}\n\t\t}\n\t}\n}\n"
    )


def shortcuts_blob(names):
    """A stand-in for the binary shortcuts.vdf: null-terminated pairs behind a string type tag."""
    blob = b"\x00shortcuts\x00"
    for index, name in enumerate(names):
        blob += b"\x00" + str(index).encode() + b"\x00"
        blob += b"\x01AppName\x00" + name.encode("utf-8") + b"\x00"
        blob += b"\x01Exe\x00" + f'"/usr/bin/game{index}"'.encode() + b"\x00"
        blob += b"\x01StartDir\x00" + b'"/usr/bin/"' + b"\x00"
        blob += b"\x08\x08"
    return blob + b"\x08\x08"


class FakeProc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def recording_run(calls, pgrep_rc=1, tool_rc=0, tool_stderr=""):
    """Records argv in place of subprocess.run and spawns nothing; pgrep defaults to no match."""

    def run(argv, *args, **kwargs):
        calls.append(list(argv))
        if argv and argv[0] == "pgrep":
            return FakeProc(pgrep_rc)
        return FakeProc(tool_rc, stderr=tool_stderr)

    return run


def runs(calls, program):
    """True when a recorded call names the program, as what is run or as a whole argument."""
    return any(os.path.basename(part) == program for call in calls for part in call)


class Fixture:
    """A throwaway Steam layout: a Linux install to migrate from, a wine prefix to migrate into."""

    def __init__(self, base):
        self.base = Path(base)
        self.linux = self.base / "linux-steam"
        self.prefix_root = self.base / "prefix"
        self.prefix = self.prefix_root / "pfx"
        self.steam_dir = self.prefix / "drive_c" / "Program Files (x86)" / "Steam"
        self.tools = self.base / "tools"
        for directory in (self.linux, self.steam_dir, self.tools):
            directory.mkdir(parents=True, exist_ok=True)

    @property
    def env(self):
        return SimpleNamespace(
            steam_root=self.linux,
            steam_dir=self.steam_dir,
            prefix=self.prefix,
            home=self.tools,
        )

    def account(self, steamid):
        account = self.linux / "userdata" / str(steamid)
        (account / "config").mkdir(parents=True, exist_ok=True)
        return account

    def launch_options(self, steamid, entries, **kwargs):
        account = self.account(steamid)
        path = account / "config" / "localconfig.vdf"
        path.write_text(localconfig(entries, **kwargs))
        return path

    def windows_login(self, steamid="4242"):
        """Write the localconfig.vdf a login leaves, without which launchopts --apply refuses."""
        path = self.steam_dir / "userdata" / str(steamid) / "config" / "localconfig.vdf"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(localconfig([]))
        return path

    def dest_steamuser(self):
        path = self.prefix / "drive_c" / "users" / "steamuser"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def game_prefix(self, appid, files):
        """A per-game compatdata prefix holding the given relative files."""
        user = (
            self.linux / "steamapps" / "compatdata" / str(appid)
            / "pfx" / "drive_c" / "users" / "steamuser"
        )
        for rel, content in files.items():
            target = user / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        return user


class MigrateTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fx = Fixture(self._tmp.name)
        patcher = patch.object(migrate, "env", self.fx.env)
        patcher.start()
        self.addCleanup(patcher.stop)
        # Nothing in this suite may reach a real process.
        self.calls = []
        proc = patch.object(migrate.subprocess, "run", recording_run(self.calls))
        proc.start()
        self.addCleanup(proc.stop)
        # steam_client_running scans /proc, so it defaults to "down" here and tests override it.
        client = patch.object(migrate, "steam_client_running",
                              return_value=False)
        client.start()
        self.addCleanup(client.stop)
        # The override must not leak in from the developer's own environment.
        environ = patch.dict(os.environ, {}, clear=False)
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("WINSTEAM_MIGRATE_FROM", None)

    def assertUnchanged(self, before):
        self.assertEqual(snapshot(self._tmp.name), before)


class LinuxRootTests(MigrateTestCase):
    def test_defaults_to_the_detected_steam_root(self):
        self.assertEqual(migrate.linux_root(), self.fx.linux)

    def test_explicit_override_wins_over_detection(self):
        override = Path(self._tmp.name) / "elsewhere"
        os.environ["WINSTEAM_MIGRATE_FROM"] = str(override)
        self.assertEqual(migrate.linux_root(), override)

    def test_override_is_returned_even_when_it_does_not_exist(self):
        # The accessor returns whatever the user pointed at; validation is the caller's job.
        os.environ["WINSTEAM_MIGRATE_FROM"] = "/nonexistent/steam"
        self.assertEqual(migrate.linux_root(), Path("/nonexistent/steam"))

    def test_empty_override_falls_back_to_detection(self):
        os.environ["WINSTEAM_MIGRATE_FROM"] = ""
        self.assertEqual(migrate.linux_root(), self.fx.linux)

    def test_no_linux_steam_install_reports_nothing_to_migrate_from(self):
        with patch.object(migrate, "env", SimpleNamespace(steam_root=None)):
            self.assertIsNone(migrate.linux_root())


class AccountsTests(MigrateTestCase):
    def test_missing_userdata_directory_yields_no_accounts(self):
        self.assertEqual(migrate.accounts(self.fx.linux), [])

    def test_root_that_does_not_exist_at_all_yields_no_accounts(self):
        self.assertEqual(migrate.accounts(Path("/nonexistent/steam")), [])

    def test_several_numeric_account_ids_are_all_returned(self):
        for steamid in ("11111111", "22222222", "33333333"):
            self.fx.account(steamid)
        found = {d.name for d in migrate.accounts(self.fx.linux)}
        self.assertEqual(found, {"11111111", "22222222", "33333333"})

    def test_non_numeric_and_non_directory_entries_are_ignored(self):
        self.fx.account("12345678")
        (self.fx.linux / "userdata" / "anonymous").mkdir()
        (self.fx.linux / "userdata" / "ac").mkdir()
        (self.fx.linux / "userdata" / "99999999").write_text("not a directory")
        found = [d.name for d in migrate.accounts(self.fx.linux)]
        self.assertEqual(found, ["12345678"])

    def test_userdata_that_is_a_file_yields_no_accounts(self):
        (self.fx.linux / "userdata").write_text("junk")
        self.assertEqual(migrate.accounts(self.fx.linux), [])


class VdfLaunchOptsTests(MigrateTestCase):
    def parse(self, text):
        path = Path(self._tmp.name) / "localconfig.vdf"
        path.write_text(text, encoding="utf-8")
        return migrate.vdf_apps_launchopts(path)

    def test_missing_file_yields_an_empty_mapping(self):
        self.assertEqual(
            migrate.vdf_apps_launchopts(Path(self._tmp.name) / "absent.vdf"), {}
        )

    def test_unreadable_path_yields_an_empty_mapping(self):
        directory = Path(self._tmp.name) / "a-directory"
        directory.mkdir()
        self.assertEqual(migrate.vdf_apps_launchopts(directory), {})

    def test_reads_launch_options_for_several_apps(self):
        found = self.parse(
            localconfig([("570", "gamemoderun %command%"), ("620", "-novid")])
        )
        self.assertEqual(
            found, {"570": "gamemoderun %command%", "620": "-novid"}
        )

    def test_apps_without_launch_options_are_absent(self):
        found = self.parse(localconfig([("570", None), ("620", "-novid")]))
        self.assertEqual(found, {"620": "-novid"})

    def test_empty_and_whitespace_only_launch_options_are_not_reported(self):
        # Steam leaves an empty string when the user clears the field; there is nothing to migrate.
        found = self.parse(
            localconfig([("10", ""), ("20", "   "), ("30", " \t "), ("40", "-x")])
        )
        self.assertEqual(found, {"40": "-x"})

    def test_no_apps_section_yields_an_empty_mapping(self):
        found = self.parse(
            '"UserLocalConfigStore"\n{\n\t"friends"\n\t{\n'
            '\t\t"570"\n\t\t{\n\t\t\t"LaunchOptions"\t\t"-novid"\n\t\t}\n'
            "\t}\n}\n"
        )
        self.assertEqual(found, {})

    def test_keys_outside_the_apps_section_are_not_picked_up(self):
        text = localconfig([("570", "-novid")]).replace(
            '\t}\n}\n',
            '\t}\n\t"system"\n\t{\n\t\t"LaunchOptions"\t\t"-nope"\n\t}\n}\n',
        )
        self.assertEqual(self.parse(text), {"570": "-novid"})

    def test_apps_section_name_is_matched_case_insensitively(self):
        text = localconfig([("570", "-novid")]).replace('"apps"', '"Apps"')
        self.assertEqual(self.parse(text), {"570": "-novid"})

    def test_escaped_quotes_and_backslashes_are_decoded(self):
        found = self.parse(
            localconfig([("570", 'WINEDLLOVERRIDES=\\"d3d11=n\\" %command%')])
        )
        self.assertEqual(found["570"], 'WINEDLLOVERRIDES="d3d11=n" %command%')

    def test_unicode_launch_options_survive_the_round_trip(self):
        found = self.parse(localconfig([("570", "-name Café☕ %command%")]))
        self.assertEqual(found["570"], "-name Café☕ %command%")

    def test_percent_command_is_preserved_verbatim(self):
        found = self.parse(localconfig([("570", "mangohud %command% -w 1920")]))
        self.assertEqual(found["570"], "mangohud %command% -w 1920")

    def test_malformed_vdf_does_not_raise(self):
        self.assertEqual(self.parse("this is not a vdf at all\n{{{{\n}}}}\n"), {})

    def test_unbalanced_closing_braces_do_not_raise(self):
        self.assertEqual(self.parse("}\n}\n}\n" + localconfig([])), {})

    def test_truncated_file_keeps_the_entries_it_managed_to_read(self):
        text = localconfig([("570", "-novid"), ("620", "-console")])
        cut = text.index('"620"')
        found = self.parse(text[:cut])
        self.assertEqual(found, {"570": "-novid"})

    def test_truncated_mid_line_does_not_invent_entries(self):
        text = localconfig([("570", "-novid")])
        found = self.parse(text[: text.index("-novid")])
        self.assertEqual(found, {})

    def test_binary_garbage_is_tolerated(self):
        path = Path(self._tmp.name) / "binary.vdf"
        path.write_bytes(b"\x00\x01\xff\xfe" * 64)
        self.assertEqual(migrate.vdf_apps_launchopts(path), {})

    def test_appid_keys_are_returned_as_strings(self):
        found = self.parse(localconfig([("570", "-novid")]))
        self.assertEqual(list(found), ["570"])
        self.assertIsInstance(list(found)[0], str)


class SplitCommandTests(MigrateTestCase):
    def test_no_placeholder_means_the_whole_string_is_appended(self):
        self.assertEqual(migrate.split_command("-novid -console"),
                         ("", "-novid -console"))

    def test_empty_options_split_into_empty_halves(self):
        self.assertEqual(migrate.split_command(""), ("", ""))

    def test_whitespace_only_options_split_into_empty_halves(self):
        self.assertEqual(migrate.split_command("   \t "), ("", ""))

    def test_leading_environment_and_trailing_arguments_are_separated(self):
        self.assertEqual(
            migrate.split_command("DXVK_HUD=fps %command% -novid"),
            ("DXVK_HUD=fps", "-novid"),
        )

    def test_placeholder_at_the_end_leaves_nothing_trailing(self):
        self.assertEqual(migrate.split_command("gamemoderun %command%"),
                         ("gamemoderun", ""))

    def test_placeholder_at_the_start_leaves_nothing_leading(self):
        self.assertEqual(migrate.split_command("%command% -novid"),
                         ("", "-novid"))

    def test_both_halves_are_stripped_of_surrounding_whitespace(self):
        self.assertEqual(
            migrate.split_command("  A=1   %command%   -novid  "),
            ("A=1", "-novid"),
        )

    def test_quoted_arguments_keep_their_quotes(self):
        self.assertEqual(
            migrate.split_command('%command% --map "de dust"'),
            ("", '--map "de dust"'),
        )

    def test_halves_never_contain_the_placeholder_when_it_appears_once(self):
        # Neither half may carry a placeholder the Windows client would not understand.
        for options in (
            "%command%",
            "A=1 %command%",
            "%command% -x",
            "A=1 wrapper %command% -x -y",
        ):
            lead, trail = migrate.split_command(options)
            self.assertNotIn("%command%", lead, options)
            self.assertNotIn("%command%", trail, options)

    def test_split_is_lossless_for_options_without_a_placeholder(self):
        for options in ("-novid", "+exec autoexec", "/high", "-w 1920 -h 1080"):
            lead, trail = migrate.split_command(options)
            self.assertEqual(lead, "")
            self.assertEqual(trail, options)


class ShellNotArgsTests(MigrateTestCase):
    def test_empty_trailing_half_is_not_a_shell_command(self):
        self.assertFalse(migrate.is_shell_not_args(""))

    def test_whitespace_only_trailing_half_is_not_a_shell_command(self):
        self.assertFalse(migrate.is_shell_not_args("   "))

    def test_switch_style_arguments_are_real_arguments(self):
        for trailing in ("-novid -console", "+exec autoexec.cfg", "/high",
                         "-w 1920 -h 1080", "--fullscreen"):
            self.assertFalse(migrate.is_shell_not_args(trailing), trailing)

    def test_quoted_argument_values_are_still_arguments(self):
        self.assertFalse(migrate.is_shell_not_args('--map "de dust"'))

    def test_a_bare_word_is_a_command_rather_than_an_argument(self):
        for trailing in ("notify-send done", "gamescope", "sh"):
            self.assertTrue(migrate.is_shell_not_args(trailing), trailing)

    def test_semicolon_chained_command_is_rejected(self):
        self.assertTrue(migrate.is_shell_not_args("-novid ; kscreen-doctor hdr"))

    def test_and_chained_command_is_rejected(self):
        self.assertTrue(migrate.is_shell_not_args("-novid && notify-send done"))

    def test_or_chained_command_is_rejected(self):
        self.assertTrue(migrate.is_shell_not_args("-novid || true"))

    def test_pipeline_is_rejected(self):
        self.assertTrue(migrate.is_shell_not_args("-novid | tee /tmp/log"))

    def test_backtick_substitution_is_rejected(self):
        self.assertTrue(migrate.is_shell_not_args("-name `hostname`"))

    def test_dollar_substitution_is_rejected(self):
        self.assertTrue(migrate.is_shell_not_args("-name $(hostname)"))

    def test_output_redirection_is_rejected(self):
        self.assertTrue(migrate.is_shell_not_args("-novid > /tmp/game.log"))

    def test_input_redirection_is_rejected(self):
        self.assertTrue(migrate.is_shell_not_args("-novid < /tmp/input"))

    def test_stderr_redirection_is_rejected(self):
        self.assertTrue(migrate.is_shell_not_args("-novid 2>&1"))

    def test_leading_whitespace_does_not_hide_a_bare_command(self):
        self.assertTrue(migrate.is_shell_not_args("   kscreen-doctor hdr"))


class ClassifyLeadingTests(MigrateTestCase):
    def test_empty_leading_half_classifies_nothing(self):
        self.assertEqual(migrate.classify_leading(""), ([], []))

    def test_whitespace_only_leading_half_classifies_nothing(self):
        self.assertEqual(migrate.classify_leading("  \t "), ([], []))

    def test_environment_assignments_are_collected(self):
        envs, other = migrate.classify_leading("DXVK_HUD=fps PROTON_LOG=1")
        self.assertEqual(envs, ["DXVK_HUD=fps", "PROTON_LOG=1"])
        self.assertEqual(other, [])

    def test_leading_underscore_names_are_environment_assignments(self):
        envs, other = migrate.classify_leading("__GL_THREADED_OPTIMIZATIONS=1")
        self.assertEqual(envs, ["__GL_THREADED_OPTIMIZATIONS=1"])
        self.assertEqual(other, [])

    def test_empty_environment_values_are_still_assignments(self):
        envs, other = migrate.classify_leading("LD_PRELOAD=")
        self.assertEqual(envs, ["LD_PRELOAD="])
        self.assertEqual(other, [])

    def test_wrappers_are_reported_separately_from_environment(self):
        envs, other = migrate.classify_leading("MANGOHUD=1 gamemoderun mangohud")
        self.assertEqual(envs, ["MANGOHUD=1"])
        self.assertEqual(other, ["gamemoderun", "mangohud"])

    def test_names_that_cannot_be_shell_variables_are_not_environment(self):
        envs, other = migrate.classify_leading("2FAST=1 -x=1 =1")
        self.assertEqual(envs, [])
        self.assertEqual(other, ["2FAST=1", "-x=1", "=1"])

    def test_a_value_containing_an_equals_sign_stays_with_its_name(self):
        envs, other = migrate.classify_leading("WINEDLLOVERRIDES=d3d11=n,b")
        self.assertEqual(envs, ["WINEDLLOVERRIDES=d3d11=n,b"])
        self.assertEqual(other, [])

    def test_absolute_wrapper_paths_are_unrepresentable(self):
        envs, other = migrate.classify_leading("/usr/bin/gamemoderun")
        self.assertEqual(envs, [])
        self.assertEqual(other, ["/usr/bin/gamemoderun"])

    def test_every_token_lands_in_exactly_one_bucket(self):
        leading = "A=1 wrapper B=2 /opt/tool C=3"
        envs, other = migrate.classify_leading(leading)
        self.assertEqual(len(envs) + len(other), len(leading.split()))
        self.assertEqual(set(envs) | set(other), set(leading.split()))
        self.assertEqual(set(envs) & set(other), set())


class SteamUserDirTests(MigrateTestCase):
    def prefix(self, name):
        path = Path(self._tmp.name) / name
        path.mkdir()
        return path

    def test_prefix_without_a_users_directory_has_no_home(self):
        self.assertIsNone(migrate.steamuser_dir(self.prefix("empty")))

    def test_missing_prefix_has_no_home(self):
        self.assertIsNone(migrate.steamuser_dir(Path("/nonexistent/pfx")))

    def test_users_that_is_a_file_has_no_home(self):
        pfx = self.prefix("filey")
        (pfx / "drive_c").mkdir()
        (pfx / "drive_c" / "users").write_text("not a directory")
        self.assertIsNone(migrate.steamuser_dir(pfx))

    def test_proton_steamuser_is_found(self):
        pfx = self.prefix("proton")
        expected = pfx / "drive_c" / "users" / "steamuser"
        expected.mkdir(parents=True)
        (pfx / "drive_c" / "users" / "Public").mkdir()
        self.assertEqual(migrate.steamuser_dir(pfx), expected)

    def test_a_single_hand_made_user_is_used_when_steamuser_is_absent(self):
        pfx = self.prefix("handmade")
        users = pfx / "drive_c" / "users"
        (users / "anish").mkdir(parents=True)
        (users / "Public").mkdir()
        self.assertEqual(migrate.steamuser_dir(pfx), users / "anish")

    def test_ambiguous_prefix_with_two_users_is_refused(self):
        pfx = self.prefix("ambiguous")
        users = pfx / "drive_c" / "users"
        (users / "anish").mkdir(parents=True)
        (users / "guest").mkdir()
        self.assertIsNone(migrate.steamuser_dir(pfx))

    def test_public_only_prefix_has_no_home(self):
        pfx = self.prefix("publiconly")
        (pfx / "drive_c" / "users" / "Public").mkdir(parents=True)
        self.assertIsNone(migrate.steamuser_dir(pfx))

    def test_files_beside_the_user_directory_are_ignored(self):
        pfx = self.prefix("noise")
        users = pfx / "drive_c" / "users"
        (users / "steamuser").mkdir(parents=True)
        (users / "desktop.ini").write_text("junk")
        self.assertEqual(migrate.steamuser_dir(pfx), users / "steamuser")


class WalkFilesTests(MigrateTestCase):
    def build(self, layout):
        base = Path(self._tmp.name) / "walk"
        for rel, content in layout.items():
            target = base / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        base.mkdir(parents=True, exist_ok=True)
        return base

    def rels(self, base):
        return sorted(str(rel) for rel, _ in migrate.walk_files(base))

    def test_empty_tree_yields_nothing(self):
        base = Path(self._tmp.name) / "nothing"
        base.mkdir()
        self.assertEqual(self.rels(base), [])

    def test_directories_are_never_yielded(self):
        base = self.build({"Documents/save.dat": "x"})
        (base / "Documents" / "Empty").mkdir()
        for rel, path in migrate.walk_files(base):
            self.assertTrue(path.is_file())

    def test_paths_are_relative_to_the_walk_root(self):
        base = self.build({"Documents/My Games/Game/save.dat": "x"})
        rel, path = next(iter(migrate.walk_files(base)))
        self.assertEqual(rel, Path("Documents/My Games/Game/save.dat"))
        self.assertEqual(base / rel, path)

    def test_regenerable_cache_directories_are_skipped(self):
        base = self.build({
            "Documents/save.dat": "keep",
            "AppData/Local/Temp/tmp.bin": "drop",
            "AppData/Local/D3DSCache/shader.bin": "drop",
            "AppData/Local/NVIDIA/GLCache/x.bin": "drop",
            "AppData/LocalLow/AMD/y.bin": "drop",
            "AppData/Roaming/Game/config.ini": "keep",
        })
        self.assertEqual(
            self.rels(base),
            ["AppData/Roaming/Game/config.ini", "Documents/save.dat"],
        )

    def test_a_skipped_directory_is_skipped_at_any_depth(self):
        base = self.build({
            "a/b/c/GPUCache/data": "drop",
            "ShaderCache/x": "drop",
            "a/b/keep.dat": "keep",
        })
        self.assertEqual(self.rels(base), ["a/b/keep.dat"])

    def test_similarly_named_directories_are_not_skipped(self):
        base = self.build({
            "Caches2/x.dat": "keep",
            "MyCache/y.dat": "keep",
            "temp/z.dat": "keep",
        })
        self.assertEqual(
            self.rels(base), ["Caches2/x.dat", "MyCache/y.dat", "temp/z.dat"]
        )

    def test_unicode_names_and_spaces_are_walked(self):
        base = self.build({"Documents/My Games/Café Ünicode/sáve 1.dat": "x"})
        self.assertEqual(
            self.rels(base), ["Documents/My Games/Café Ünicode/sáve 1.dat"]
        )

    def test_walking_does_not_modify_the_tree(self):
        base = self.build({"Documents/save.dat": "x", "Temp/junk": "y"})
        before = snapshot(base)
        list(migrate.walk_files(base))
        self.assertEqual(snapshot(base), before)


class DoLaunchOptsTests(MigrateTestCase):
    def test_no_accounts_reports_nothing_to_do(self):
        with captured() as (out, _):
            rc = migrate.migrate_launchopts(False)
        self.assertEqual(rc, 0)
        self.assertIn("no launch options found", out.getvalue())

    def test_dry_run_reports_the_split_and_writes_nothing(self):
        self.fx.launch_options(
            "11111111", [("570", "DXVK_HUD=fps gamemoderun %command% -novid")]
        )
        before = snapshot(self._tmp.name)
        with captured() as (out, _):
            rc = migrate.migrate_launchopts(False)
        text = out.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn("app 570", text)
        self.assertIn("-novid", text)
        self.assertIn("DXVK_HUD=fps", text)
        self.assertIn("gamemoderun", text)
        self.assertIn("dry run", text)
        self.assertEqual(self.calls, [])
        self.assertUnchanged(before)

    def test_options_from_every_account_are_reported(self):
        self.fx.launch_options("11111111", [("570", "-novid")])
        self.fx.launch_options("22222222", [("620", "-console")])
        with captured() as (out, _):
            migrate.migrate_launchopts(False)
        text = out.getvalue()
        self.assertIn("app 570", text)
        self.assertIn("app 620", text)
        self.assertIn("2 game(s) have launch options", text)

    def test_one_game_configured_twice_is_not_resolved_in_silence(self):
        self.fx.launch_options("11111111", [("570", "%command% -novid")])
        self.fx.launch_options("22222222", [("570", "%command% -console")])
        self.fx.windows_login()

        with captured() as (out, err):
            rc = migrate.migrate_launchopts(True)

        self.assertEqual(rc, 0)
        self.assertIn("11111111", err.getvalue())
        self.assertIn("22222222", err.getvalue())
        # One write, not one per account overwriting the last.
        writes = [call for call in self.calls if "set" in call]
        self.assertEqual(len(writes), 1)
        self.assertIn("-novid", writes[0])
        self.assertIn("wrote LaunchOptions for 1 game(s)", out.getvalue())

    def test_the_same_options_under_two_accounts_are_no_disagreement(self):
        self.fx.launch_options("11111111", [("570", "%command% -novid")])
        self.fx.launch_options("22222222", [("570", "%command% -novid")])
        self.fx.windows_login()

        with captured() as (out, err):
            rc = migrate.migrate_launchopts(True)

        self.assertEqual(rc, 0)
        self.assertNotIn("!!", err.getvalue())
        self.assertEqual(
            len([call for call in self.calls if "set" in call]), 1)

    def test_two_different_games_are_both_written(self):
        self.fx.launch_options("11111111", [("570", "%command% -novid")])
        self.fx.launch_options("22222222", [("620", "%command% -console")])
        self.fx.windows_login()

        with captured() as (out, _err):
            migrate.migrate_launchopts(True)

        self.assertIn("wrote LaunchOptions for 2 game(s)", out.getvalue())

    def test_a_wrapper_is_flagged_rather_than_dropped(self):
        self.fx.launch_options("11111111", [("570", "gamemoderun %command%")])
        with captured() as (out, _):
            migrate.migrate_launchopts(False)
        text = out.getvalue()
        self.assertIn("needs attention", text)
        self.assertIn("gamemoderun", text)

    def test_a_post_launch_shell_command_never_becomes_launch_options(self):
        self.fx.launch_options(
            "11111111", [("570", "%command% ; kscreen-doctor output.1.hdr.enable")]
        )
        self.fx.windows_login()
        with captured() as (out, _):
            rc = migrate.migrate_launchopts(True)
        text = out.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn("needs attention", text)
        self.assertIn("kscreen-doctor", text)
        # Nothing was handed to the writer tool.
        self.assertEqual(self.calls, [])
        self.assertIn("wrote LaunchOptions for 0 game(s)", text)

    def test_apply_refuses_before_the_windows_client_has_logged_in(self):
        self.fx.launch_options("11111111", [("570", "%command% -novid")])
        before = snapshot(self._tmp.name)
        with captured() as (_, err):
            rc = migrate.migrate_launchopts(True)
        self.assertEqual(rc, 1)
        self.assertIn("has not logged in yet", err.getvalue())
        self.assertEqual(self.calls, [])
        self.assertUnchanged(before)

    def test_apply_refuses_while_the_windows_client_is_running(self):
        self.fx.launch_options("11111111", [("570", "%command% -novid")])
        self.fx.windows_login()
        before = snapshot(self._tmp.name)
        with patch.object(migrate, "steam_client_running", return_value=True):
            with captured() as (_, err):
                rc = migrate.migrate_launchopts(True)
        self.assertEqual(rc, 1)
        self.assertIn("steam.exe is running", err.getvalue())
        self.assertUnchanged(before)

    def test_apply_hands_the_trailing_half_to_the_writer_tool(self):
        self.fx.launch_options(
            "11111111", [("570", "DXVK_HUD=fps %command% -novid -console")]
        )
        self.fx.windows_login()
        with captured() as (out, _):
            rc = migrate.migrate_launchopts(True)
        self.assertEqual(rc, 0)
        tool = str(self.fx.tools / "winsteam_launchopts.py")
        self.assertIn(
            [sys.executable, tool, "set", "570", "-novid -console"], self.calls
        )
        self.assertIn("wrote LaunchOptions for 1 game(s)", out.getvalue())

    def test_arguments_are_passed_as_a_list_so_nothing_reaches_a_shell(self):
        self.fx.launch_options("11111111", [("570", '%command% --map "de dust"')])
        self.fx.windows_login()
        with captured():
            migrate.migrate_launchopts(True)
        writes = [c for c in self.calls if c[0] != "pgrep"]
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0][-1], '--map "de dust"')
        # The value travels as one argv element, never spliced into a string.
        self.assertTrue(all(isinstance(part, str) for part in writes[0]))

    def test_apply_skips_apps_whose_options_leave_nothing_to_append(self):
        self.fx.launch_options(
            "11111111", [("570", "gamemoderun %command%"), ("620", "%command% -novid")]
        )
        self.fx.windows_login()
        with captured():
            migrate.migrate_launchopts(True)
        writes = [c for c in self.calls if c[0] != "pgrep"]
        self.assertEqual([c[3] for c in writes], ["620"])

    def test_a_failing_write_is_reported_per_app(self):
        self.fx.launch_options("11111111", [("570", "%command% -novid")])
        self.fx.windows_login()
        with patch.object(
            migrate.subprocess,
            "run",
            recording_run(self.calls, tool_rc=1, tool_stderr="no such app\n"),
        ):
            with captured() as (out, err):
                migrate.migrate_launchopts(True)
        self.assertIn("app 570", err.getvalue())
        self.assertIn("no such app", err.getvalue())
        self.assertIn("wrote LaunchOptions for 0 game(s)", out.getvalue())

    def test_a_write_that_does_not_finish_is_reported_and_the_rest_go_on(self):
        # The writer for 570 finishes only after the migration stops waiting; 620 answers at once.
        self.fx.launch_options(
            "11111111", [("570", "%command% -novid"), ("620", "%command% -w 800")]
        )
        self.fx.windows_login()
        writer = self.fx.tools / "winsteam_launchopts.py"
        writer.write_text("import sys, time\n"
                          "time.sleep(5) if sys.argv[2] == '570' else None\n")
        real_run = REAL_RUN

        def run(argv, *args, **kwargs):
            if argv and argv[0] == "pgrep":
                return FakeProc(1)
            return real_run(argv, *args, **kwargs)

        with patch.object(migrate.subprocess, "run", run), \
                patch.object(migrate, "SET_SECONDS", 0.5):
            started = time.monotonic()
            with captured() as (out, err):
                rc = migrate.migrate_launchopts(True)
            waited = time.monotonic() - started

        self.assertEqual(rc, 1)
        self.assertIn("app 570: no answer after 0.5 s", err.getvalue())
        self.assertNotIn("app 620", err.getvalue())
        self.assertIn("wrote LaunchOptions for 1 game(s)", out.getvalue())
        self.assertLess(waited, 4)

    def test_applying_twice_asks_for_the_same_values_again(self):
        self.fx.launch_options("11111111", [("570", "%command% -novid")])
        self.fx.windows_login()
        with captured():
            migrate.migrate_launchopts(True)
        first = [c for c in self.calls if c[0] != "pgrep"]
        self.calls.clear()
        with captured():
            migrate.migrate_launchopts(True)
        second = [c for c in self.calls if c[0] != "pgrep"]
        self.assertEqual(first, second)

    def test_unicode_options_survive_all_the_way_to_the_writer_tool(self):
        self.fx.launch_options("11111111", [("570", "%command% -name Café☕")])
        self.fx.windows_login()
        with captured():
            migrate.migrate_launchopts(True)
        writes = [c for c in self.calls if c[0] != "pgrep"]
        self.assertEqual(writes[0][-1], "-name Café☕")


class DoSavesTests(MigrateTestCase):
    def test_missing_target_prefix_is_an_error(self):
        with captured() as (_, err):
            rc = migrate.migrate_saves(False)
        self.assertEqual(rc, 1)
        self.assertIn("create the prefix first", err.getvalue().replace("\n", " "))

    def test_missing_compatdata_is_not_an_error(self):
        self.fx.dest_steamuser()
        with captured() as (out, _):
            rc = migrate.migrate_saves(False)
        self.assertEqual(rc, 0)
        self.assertIn("no compatdata", out.getvalue())

    def test_dry_run_lists_the_plan_and_copies_nothing(self):
        self.fx.dest_steamuser()
        self.fx.game_prefix(570, {"Documents/My Games/Dota/save.dat": "abc"})
        before = snapshot(self._tmp.name)
        with captured() as (out, _):
            rc = migrate.migrate_saves(False)
        text = out.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn("1 game prefix(es) hold data, 1 files", text)
        self.assertIn("app 570", text)
        self.assertIn("dry run", text)
        self.assertUnchanged(before)

    def test_prefixes_without_a_steamuser_home_are_ignored(self):
        self.fx.dest_steamuser()
        empty = self.fx.linux / "steamapps" / "compatdata" / "620" / "pfx"
        empty.mkdir(parents=True)
        self.fx.game_prefix(570, {"Documents/save.dat": "abc"})
        with captured() as (out, _):
            migrate.migrate_saves(False)
        self.assertIn("1 game prefix(es)", out.getvalue())

    def test_prefixes_holding_only_cache_directories_are_ignored(self):
        self.fx.dest_steamuser()
        self.fx.game_prefix(620, {"AppData/Local/D3DSCache/shader.bin": "x"})
        with captured() as (out, _):
            migrate.migrate_saves(False)
        self.assertIn("0 game prefix(es) hold data, 0 files", out.getvalue())

    def test_apply_copies_saves_into_the_shared_prefix(self):
        dest = self.fx.dest_steamuser()
        self.fx.game_prefix(570, {
            "Documents/My Games/Dota/save.dat": "abc",
            "AppData/Roaming/Dota/config.ini": "res=1080",
        })
        with captured() as (out, _):
            rc = migrate.migrate_saves(True)
        self.assertEqual(rc, 0)
        self.assertEqual(
            (dest / "Documents/My Games/Dota/save.dat").read_text(), "abc"
        )
        self.assertEqual(
            (dest / "AppData/Roaming/Dota/config.ini").read_text(), "res=1080"
        )
        self.assertIn("copied 2 file(s)", out.getvalue())

    def test_apply_does_not_copy_regenerable_caches(self):
        dest = self.fx.dest_steamuser()
        self.fx.game_prefix(570, {
            "Documents/save.dat": "abc",
            "AppData/Local/Temp/junk.bin": "x",
            "AppData/Local/GPUCache/data": "y",
        })
        with captured():
            migrate.migrate_saves(True)
        self.assertTrue((dest / "Documents/save.dat").is_file())
        self.assertFalse((dest / "AppData/Local/Temp").exists())
        self.assertFalse((dest / "AppData/Local/GPUCache").exists())

    def test_unicode_and_spaced_paths_are_copied_faithfully(self):
        dest = self.fx.dest_steamuser()
        rel = "Documents/My Games/Café Ünicode/sáve 1.dat"
        self.fx.game_prefix(570, {rel: "ünïcode payload"})
        with captured():
            migrate.migrate_saves(True)
        self.assertEqual((dest / rel).read_text(encoding="utf-8"), "ünïcode payload")

    def test_an_existing_destination_file_is_never_clobbered(self):
        dest = self.fx.dest_steamuser()
        existing = dest / "Documents" / "save.dat"
        existing.parent.mkdir(parents=True)
        existing.write_text("newer windows save")
        self.fx.game_prefix(570, {"Documents/save.dat": "older linux save"})
        with captured() as (out, _):
            rc = migrate.migrate_saves(True)
        self.assertEqual(rc, 0)
        self.assertEqual(existing.read_text(), "newer windows save")
        alongside = dest / "Documents" / "save.dat.from-570"
        self.assertEqual(alongside.read_text(), "older linux save")
        self.assertIn("1 kept aside", out.getvalue())

    def test_conflicts_are_announced_during_the_dry_run(self):
        dest = self.fx.dest_steamuser()
        existing = dest / "Documents" / "save.dat"
        existing.parent.mkdir(parents=True)
        existing.write_text("newer")
        self.fx.game_prefix(570, {"Documents/save.dat": "older"})
        before = snapshot(self._tmp.name)
        with captured() as (out, _):
            migrate.migrate_saves(False)
        self.assertIn("1 file(s) already exist at the destination", out.getvalue())
        self.assertUnchanged(before)

    def test_two_prefixes_holding_the_same_path_both_survive(self):
        dest = self.fx.dest_steamuser()
        self.fx.game_prefix(570, {"Documents/shared.dat": "from 570"})
        self.fx.game_prefix(620, {"Documents/shared.dat": "from 620"})
        with captured():
            migrate.migrate_saves(True)
        first = (dest / "Documents" / "shared.dat").read_text()
        self.assertEqual(first, "from 570")
        self.assertEqual(
            (dest / "Documents" / "shared.dat.from-620").read_text(), "from 620"
        )

    def test_appid_filter_restricts_the_migration_to_one_game(self):
        dest = self.fx.dest_steamuser()
        self.fx.game_prefix(570, {"Documents/dota.dat": "a"})
        self.fx.game_prefix(620, {"Documents/portal.dat": "b"})
        with captured():
            migrate.migrate_saves(True, "620")
        self.assertFalse((dest / "Documents" / "dota.dat").exists())
        self.assertTrue((dest / "Documents" / "portal.dat").is_file())

    def test_appid_filter_accepts_an_integer(self):
        dest = self.fx.dest_steamuser()
        self.fx.game_prefix(570, {"Documents/dota.dat": "a"})
        self.fx.game_prefix(620, {"Documents/portal.dat": "b"})
        with captured():
            migrate.migrate_saves(True, 620)
        self.assertFalse((dest / "Documents" / "dota.dat").exists())
        self.assertTrue((dest / "Documents" / "portal.dat").is_file())

    def test_appid_filter_that_matches_nothing_copies_nothing(self):
        dest = self.fx.dest_steamuser()
        self.fx.game_prefix(570, {"Documents/dota.dat": "a"})
        with captured() as (out, _):
            rc = migrate.migrate_saves(True, "999999")
        self.assertEqual(rc, 0)
        self.assertEqual(list(dest.rglob("*")), [])
        self.assertIn("0 game prefix(es)", out.getvalue())

    def test_file_contents_and_modification_times_are_preserved(self):
        dest = self.fx.dest_steamuser()
        src_user = self.fx.game_prefix(570, {"Documents/save.dat": "payload"})
        source = src_user / "Documents" / "save.dat"
        os.utime(source, (1_600_000_000, 1_600_000_000))
        with captured():
            migrate.migrate_saves(True)
        copied = dest / "Documents" / "save.dat"
        self.assertEqual(copied.read_bytes(), source.read_bytes())
        self.assertEqual(int(copied.stat().st_mtime), 1_600_000_000)

    def test_the_source_prefix_is_left_untouched_by_apply(self):
        self.fx.dest_steamuser()
        self.fx.game_prefix(570, {"Documents/save.dat": "abc"})
        compat = self.fx.linux / "steamapps" / "compatdata"
        before = snapshot(compat)
        with captured():
            migrate.migrate_saves(True)
        self.assertEqual(snapshot(compat), before)

    def test_a_file_that_cannot_be_read_does_not_stop_the_rest(self):
        dest = self.fx.dest_steamuser()
        src_user = self.fx.game_prefix(570, {"Documents/save.dat": "abc"})
        (src_user / "Documents" / "dangling.lnk").symlink_to(
            src_user / "Documents" / "gone.dat"
        )
        with captured() as (out, err):
            rc = migrate.migrate_saves(True)
        # The failure is reported in the exit code but does not stop the rest.
        self.assertEqual(rc, 1)
        self.assertEqual((dest / "Documents" / "save.dat").read_text(), "abc")
        self.assertFalse((dest / "Documents" / "dangling.lnk").exists())
        # The unreadable entry is not counted as data waiting to move.
        self.assertIn("1 files", out.getvalue())
        self.assertIn("dangling.lnk", err.getvalue())

    def test_a_destination_that_cannot_be_written_is_reported_not_fatal(self):
        dest = self.fx.dest_steamuser()
        # Something already occupies the path the destination directory needs.
        (dest / "Documents").write_text("a file where a directory belongs")
        self.fx.game_prefix(570, {
            "Documents/save.dat": "abc",
            "AppData/Roaming/config.ini": "keep",
        })
        with captured() as (out, err):
            rc = migrate.migrate_saves(True)
        self.assertEqual(rc, 1)
        self.assertIn("could not be copied", err.getvalue())
        self.assertEqual(
            (dest / "Documents").read_text(), "a file where a directory belongs"
        )
        self.assertIn("save.dat", err.getvalue())
        self.assertEqual(
            (dest / "AppData" / "Roaming" / "config.ini").read_text(), "keep"
        )
        self.assertIn("copied 1 file(s)", out.getvalue())

    def test_an_existing_set_aside_copy_is_not_overwritten_either(self):
        dest = self.fx.dest_steamuser()
        existing = dest / "Documents" / "save.dat"
        existing.parent.mkdir(parents=True)
        existing.write_text("windows save")
        aside = dest / "Documents" / "save.dat.from-570"
        aside.write_text("previously set aside")
        self.fx.game_prefix(570, {"Documents/save.dat": "linux save"})
        with captured() as (out, _):
            rc = migrate.migrate_saves(True)
        self.assertEqual(rc, 0)
        self.assertEqual(existing.read_text(), "windows save")
        self.assertEqual(aside.read_text(), "previously set aside")
        self.assertIn("copied 0 file(s)", out.getvalue())

    def test_more_than_twenty_prefixes_are_summarised(self):
        self.fx.dest_steamuser()
        for appid in range(1000, 1025):
            self.fx.game_prefix(appid, {"Documents/save.dat": str(appid)})
        with captured() as (out, _):
            migrate.migrate_saves(False)
        text = out.getvalue()
        self.assertIn("25 game prefix(es)", text)
        self.assertIn("... and 5 more", text)


class DoControllersTests(MigrateTestCase):
    def make_configs(self, steamid="11111111"):
        account = self.fx.account(steamid)
        remote = account / "241100" / "remote"
        remote.mkdir(parents=True)
        (remote / "controller_config.vdf").write_text("per-account binding")
        shared = self.fx.linux / "config" / "controller_configs"
        (shared / "sub").mkdir(parents=True)
        (shared / "sub" / "layout.vdf").write_text("shared binding")
        return remote, shared

    def test_no_controller_configuration_is_reported(self):
        with captured() as (out, _):
            rc = migrate.migrate_controllers(False)
        self.assertEqual(rc, 0)
        self.assertIn("no controller configuration found", out.getvalue())

    def test_dry_run_lists_both_sources_and_copies_nothing(self):
        remote, shared = self.make_configs()
        before = snapshot(self._tmp.name)
        with captured() as (out, _):
            rc = migrate.migrate_controllers(False)
        text = out.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn(str(remote), text)
        self.assertIn(str(shared), text)
        self.assertIn("dry run", text)
        self.assertUnchanged(before)

    def test_apply_copies_configs_into_the_windows_steam_directory(self):
        self.make_configs("11111111")
        with captured() as (out, _):
            rc = migrate.migrate_controllers(True)
        self.assertEqual(rc, 0)
        self.assertEqual(
            (self.fx.steam_dir / "userdata" / "11111111" / "241100" / "remote"
             / "controller_config.vdf").read_text(),
            "per-account binding",
        )
        self.assertEqual(
            (self.fx.steam_dir / "config" / "controller_configs" / "sub"
             / "layout.vdf").read_text(),
            "shared binding",
        )
        self.assertIn("copied 2 controller file(s)", out.getvalue())

    def test_each_account_gets_its_own_destination(self):
        self.make_configs("11111111")
        second = self.fx.account("22222222") / "241100" / "remote"
        second.mkdir(parents=True)
        (second / "controller_config.vdf").write_text("second account")
        with captured():
            migrate.migrate_controllers(True)
        for steamid, expected in (("11111111", "per-account binding"),
                                  ("22222222", "second account")):
            path = (self.fx.steam_dir / "userdata" / steamid / "241100"
                    / "remote" / "controller_config.vdf")
            self.assertEqual(path.read_text(), expected)

    def test_only_the_shared_directory_still_migrates(self):
        shared = self.fx.linux / "config" / "controller_configs"
        shared.mkdir(parents=True)
        (shared / "layout.vdf").write_text("shared only")
        with captured() as (out, _):
            rc = migrate.migrate_controllers(True)
        self.assertEqual(rc, 0)
        self.assertEqual(
            (self.fx.steam_dir / "config" / "controller_configs"
             / "layout.vdf").read_text(),
            "shared only",
        )

    def test_unrelated_files_at_the_destination_are_left_alone(self):
        self.make_configs()
        keep = self.fx.steam_dir / "config" / "controller_configs" / "windows.vdf"
        keep.parent.mkdir(parents=True)
        keep.write_text("written by the windows client")
        with captured():
            migrate.migrate_controllers(True)
        self.assertEqual(keep.read_text(), "written by the windows client")

    def test_applying_twice_leaves_the_destination_identical(self):
        self.make_configs()
        with captured():
            migrate.migrate_controllers(True)
        after_first = snapshot(self.fx.steam_dir)
        with captured():
            migrate.migrate_controllers(True)
        self.assertEqual(snapshot(self.fx.steam_dir), after_first)

    def test_the_source_tree_is_left_untouched_by_apply(self):
        self.make_configs()
        before = snapshot(self.fx.linux)
        with captured():
            migrate.migrate_controllers(True)
        self.assertEqual(snapshot(self.fx.linux), before)

    def test_a_configs_path_that_is_a_file_is_not_treated_as_a_source(self):
        (self.fx.linux / "config").mkdir(parents=True)
        (self.fx.linux / "config" / "controller_configs").write_text("not a dir")
        with captured() as (out, _):
            rc = migrate.migrate_controllers(False)
        self.assertEqual(rc, 0)
        self.assertIn("no controller configuration found", out.getvalue())


class DoNonSteamTests(MigrateTestCase):
    def write_shortcuts(self, steamid, names):
        account = self.fx.account(steamid)
        path = account / "config" / "shortcuts.vdf"
        path.write_bytes(shortcuts_blob(names))
        return path

    def test_no_shortcuts_file_is_reported(self):
        self.fx.account("11111111")
        with captured() as (out, _):
            rc = migrate.migrate_nonsteam(False)
        self.assertEqual(rc, 0)
        self.assertIn("no non-Steam shortcuts found", out.getvalue())

    def test_dry_run_lists_the_entries_and_copies_nothing(self):
        self.write_shortcuts("11111111", ["Heroic Launcher", "Lutris"])
        before = snapshot(self._tmp.name)
        with captured() as (out, _):
            rc = migrate.migrate_nonsteam(False)
        text = out.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn("2 non-Steam entries", text)
        self.assertIn("- Heroic Launcher", text)
        self.assertIn("- Lutris", text)
        self.assertIn("dry run", text)
        self.assertUnchanged(before)

    def test_the_linux_path_caveat_is_always_stated(self):
        self.write_shortcuts("11111111", ["Heroic Launcher"])
        with captured() as (out, _):
            migrate.migrate_nonsteam(False)
        self.assertIn("a Linux path cannot resolve inside the prefix",
                      out.getvalue())

    def test_unicode_entry_names_are_decoded(self):
        self.write_shortcuts("11111111", ["Café☕ Launcher"])
        with captured() as (out, _):
            migrate.migrate_nonsteam(False)
        self.assertIn("Café☕ Launcher", out.getvalue())

    def test_undecodable_bytes_do_not_raise(self):
        account = self.fx.account("11111111")
        path = account / "config" / "shortcuts.vdf"
        path.write_bytes(b"\x01AppName\x00\xff\xfe broken\x00\x08\x08")
        with captured() as (out, _):
            rc = migrate.migrate_nonsteam(False)
        self.assertEqual(rc, 0)
        self.assertIn("1 non-Steam entries", out.getvalue())

    def test_a_file_without_entries_is_still_offered_for_copying(self):
        account = self.fx.account("11111111")
        (account / "config" / "shortcuts.vdf").write_bytes(b"\x00shortcuts\x00\x08\x08")
        with captured() as (out, _):
            rc = migrate.migrate_nonsteam(False)
        self.assertEqual(rc, 0)
        self.assertIn("0 non-Steam entries", out.getvalue())

    def test_more_than_fifteen_entries_are_summarised(self):
        self.write_shortcuts("11111111", [f"Game {i}" for i in range(20)])
        with captured() as (out, _):
            migrate.migrate_nonsteam(False)
        text = out.getvalue()
        self.assertIn("20 non-Steam entries", text)
        self.assertIn("... and 5 more", text)

    def test_every_account_with_shortcuts_is_reported(self):
        self.write_shortcuts("11111111", ["First"])
        self.write_shortcuts("22222222", ["Second"])
        with captured() as (out, _):
            migrate.migrate_nonsteam(False)
        text = out.getvalue()
        self.assertIn("- First", text)
        self.assertIn("- Second", text)

    def test_apply_copies_the_file_byte_for_byte(self):
        source = self.write_shortcuts("11111111", ["Heroic Launcher"])
        with captured() as (out, _):
            rc = migrate.migrate_nonsteam(True)
        dest = (self.fx.steam_dir / "userdata" / "11111111" / "config"
                / "shortcuts.vdf")
        self.assertEqual(rc, 0)
        self.assertEqual(dest.read_bytes(), source.read_bytes())
        self.assertIn("shortcuts.vdf copied", out.getvalue())

    def test_no_backup_is_made_when_the_destination_is_absent(self):
        self.write_shortcuts("11111111", ["Heroic Launcher"])
        with captured():
            migrate.migrate_nonsteam(True)
        dest = (self.fx.steam_dir / "userdata" / "11111111" / "config"
                / "shortcuts.vdf")
        self.assertFalse(Path(str(dest) + ".bak").exists())

    def test_an_existing_destination_is_backed_up_before_being_replaced(self):
        source = self.write_shortcuts("11111111", ["Heroic Launcher"])
        dest = (self.fx.steam_dir / "userdata" / "11111111" / "config"
                / "shortcuts.vdf")
        dest.parent.mkdir(parents=True)
        dest.write_bytes(shortcuts_blob(["Written By Windows Steam"]))
        original = dest.read_bytes()
        with captured():
            migrate.migrate_nonsteam(True)
        self.assertEqual(dest.read_bytes(), source.read_bytes())
        self.assertEqual(Path(str(dest) + ".bak").read_bytes(), original)

    def test_the_source_file_is_left_untouched_by_apply(self):
        self.write_shortcuts("11111111", ["Heroic Launcher"])
        before = snapshot(self.fx.linux)
        with captured():
            migrate.migrate_nonsteam(True)
        self.assertEqual(snapshot(self.fx.linux), before)

    def test_a_shortcuts_directory_is_not_mistaken_for_a_file(self):
        account = self.fx.account("11111111")
        (account / "config" / "shortcuts.vdf").mkdir()
        with captured() as (out, _):
            rc = migrate.migrate_nonsteam(False)
        self.assertEqual(rc, 0)
        self.assertIn("no non-Steam shortcuts found", out.getvalue())


class DoReportTests(MigrateTestCase):
    def populate(self):
        self.fx.dest_steamuser()
        self.fx.launch_options("11111111", [("570", "DXVK_HUD=fps %command% -novid")])
        self.fx.game_prefix(570, {"Documents/save.dat": "abc"})
        remote = self.fx.account("11111111") / "241100" / "remote"
        remote.mkdir(parents=True)
        (remote / "controller_config.vdf").write_text("binding")
        (self.fx.account("11111111") / "config" / "shortcuts.vdf").write_bytes(
            shortcuts_blob(["Heroic Launcher"])
        )

    def test_report_covers_all_four_sections(self):
        self.populate()
        with captured() as (out, _):
            rc = migrate.report_all()
        text = out.getvalue()
        self.assertEqual(rc, 0)
        for heading in ("LAUNCH OPTIONS", "SAVES / COMPATDATA", "CONTROLLERS",
                        "NON-STEAM GAMES"):
            self.assertIn(heading, text)
        self.assertIn(str(self.fx.linux), text)
        self.assertIn(str(self.fx.prefix), text)

    def test_report_never_writes_anything(self):
        self.populate()
        before = snapshot(self._tmp.name)
        with captured():
            migrate.report_all()
        self.assertUnchanged(before)

    def test_report_on_an_empty_install_still_succeeds(self):
        self.fx.dest_steamuser()
        before = snapshot(self._tmp.name)
        with captured() as (out, _):
            rc = migrate.report_all()
        self.assertEqual(rc, 0)
        self.assertIn("no launch options found", out.getvalue())
        self.assertUnchanged(before)


class MainTests(MigrateTestCase):
    def run_main(self, *argv):
        with patch.object(migrate.sys, "argv", ["winsteam_migrate.py", *argv]):
            with captured() as (out, err):
                rc = migrate.main(["winsteam_migrate.py", *argv])
        return rc, out.getvalue(), err.getvalue()

    def test_no_arguments_prints_usage_and_fails(self):
        with patch.object(migrate.sys, "argv", ["winsteam_migrate.py"]):
            with captured() as (out, err):
                rc = migrate.main(["winsteam_migrate.py"])
        self.assertEqual(rc, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("winsteam_migrate.py report", err.getvalue())

    def test_unknown_command_prints_usage_and_fails(self):
        rc, out, err = self.run_main("frobnicate")
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("winsteam_migrate.py report", err)

    def test_missing_linux_install_is_refused_before_any_work(self):
        with patch.object(migrate, "env", SimpleNamespace(steam_root=None)):
            rc, _, err = self.run_main("report")
        self.assertEqual(rc, 1)
        self.assertIn("WINSTEAM_MIGRATE_FROM", err)

    def test_report_command_is_dispatched(self):
        self.fx.dest_steamuser()
        before = snapshot(self._tmp.name)
        rc, out, _ = self.run_main("report")
        self.assertEqual(rc, 0)
        self.assertIn("migrating from:", out)
        self.assertUnchanged(before)

    def test_launchopts_command_defaults_to_a_dry_run(self):
        self.fx.launch_options("11111111", [("570", "%command% -novid")])
        before = snapshot(self._tmp.name)
        rc, out, _ = self.run_main("launchopts")
        self.assertEqual(rc, 0)
        self.assertIn("dry run", out)
        self.assertEqual(self.calls, [])
        self.assertUnchanged(before)

    def test_launchopts_apply_flag_reaches_the_writer(self):
        self.fx.launch_options("11111111", [("570", "%command% -novid")])
        self.fx.windows_login()
        rc, out, _ = self.run_main("launchopts", "--apply")
        self.assertEqual(rc, 0)
        writes = [c for c in self.calls if c[0] != "pgrep"]
        self.assertEqual([c[3] for c in writes], ["570"])

    def test_saves_command_defaults_to_a_dry_run(self):
        self.fx.dest_steamuser()
        self.fx.game_prefix(570, {"Documents/save.dat": "abc"})
        before = snapshot(self._tmp.name)
        rc, out, _ = self.run_main("saves")
        self.assertEqual(rc, 0)
        self.assertIn("dry run", out)
        self.assertUnchanged(before)

    def test_saves_command_forwards_the_appid_filter(self):
        dest = self.fx.dest_steamuser()
        self.fx.game_prefix(570, {"Documents/dota.dat": "a"})
        self.fx.game_prefix(620, {"Documents/portal.dat": "b"})
        rc, _, _ = self.run_main("saves", "--apply", "--appid", "620")
        self.assertEqual(rc, 0)
        self.assertFalse((dest / "Documents" / "dota.dat").exists())
        self.assertTrue((dest / "Documents" / "portal.dat").is_file())

    def test_appid_flag_without_a_value_is_rejected(self):
        dest = self.fx.dest_steamuser()
        self.fx.game_prefix(570, {"Documents/dota.dat": "a"})
        rc, _, err = self.run_main("saves", "--apply", "--appid")
        self.assertEqual(rc, 2)
        self.assertIn("--appid", err)
        self.assertFalse((dest / "Documents" / "dota.dat").exists())

    def test_appid_flag_does_not_swallow_the_following_switch(self):
        dest = self.fx.dest_steamuser()
        self.fx.game_prefix(570, {"Documents/dota.dat": "a"})
        rc, _, _ = self.run_main("saves", "--appid", "--apply")
        self.assertEqual(rc, 2)
        self.assertFalse((dest / "Documents" / "dota.dat").exists())

    def test_controllers_command_defaults_to_a_dry_run(self):
        remote = self.fx.account("11111111") / "241100" / "remote"
        remote.mkdir(parents=True)
        (remote / "controller_config.vdf").write_text("binding")
        before = snapshot(self._tmp.name)
        rc, out, _ = self.run_main("controllers")
        self.assertEqual(rc, 0)
        self.assertIn("dry run", out)
        self.assertUnchanged(before)

    def test_nonsteam_command_defaults_to_a_dry_run(self):
        account = self.fx.account("11111111")
        (account / "config" / "shortcuts.vdf").write_bytes(
            shortcuts_blob(["Heroic Launcher"])
        )
        before = snapshot(self._tmp.name)
        rc, out, _ = self.run_main("nonsteam")
        self.assertEqual(rc, 0)
        self.assertIn("dry run", out)
        self.assertUnchanged(before)

    def test_all_command_runs_every_stage_without_writing(self):
        self.fx.dest_steamuser()
        self.fx.launch_options("11111111", [("570", "%command% -novid")])
        self.fx.game_prefix(570, {"Documents/save.dat": "abc"})
        before = snapshot(self._tmp.name)
        rc, out, _ = self.run_main("all")
        self.assertEqual(rc, 0)
        self.assertIn("1 game(s) have launch options", out)
        self.assertIn("1 game prefix(es) hold data", out)
        self.assertIn("no controller configuration found", out)
        self.assertIn("no non-Steam shortcuts found", out)
        self.assertUnchanged(before)

    def test_all_command_reports_failure_when_a_stage_fails(self):
        # No target prefix, so the saves stage cannot run.
        self.fx.launch_options("11111111", [("570", "%command% -novid")])
        rc, _, err = self.run_main("all")
        self.assertEqual(rc, 1)
        self.assertIn("create the prefix first", err.replace("\n", " "))

    def test_migrate_from_override_is_honoured_end_to_end(self):
        other = Path(self._tmp.name) / "other-steam"
        account = other / "userdata" / "11111111" / "config"
        account.mkdir(parents=True)
        (account / "localconfig.vdf").write_text(
            localconfig([("999", "%command% -fromoverride")])
        )
        os.environ["WINSTEAM_MIGRATE_FROM"] = str(other)
        rc, out, _ = self.run_main("launchopts")
        self.assertEqual(rc, 0)
        self.assertIn("app 999", out)
        self.assertIn("-fromoverride", out)


class SafetyTests(MigrateTestCase):
    """Guards against a dry run turning real and against the tool reaching outside the sandbox."""

    def build_everything(self):
        self.fx.dest_steamuser()
        self.fx.launch_options(
            "11111111",
            [("570", "DXVK_HUD=fps gamemoderun %command% -novid"),
             ("620", "%command% ; kscreen-doctor output.1.hdr.enable"),
             ("630", "-console")],
        )
        self.fx.launch_options("22222222", [("640", "MANGOHUD=1 %command%")])
        self.fx.game_prefix(570, {
            "Documents/My Games/save.dat": "a",
            "AppData/Local/Temp/junk": "b",
        })
        self.fx.game_prefix(620, {"Documents/other.dat": "c"})
        remote = self.fx.account("11111111") / "241100" / "remote"
        remote.mkdir(parents=True)
        (remote / "controller_config.vdf").write_text("binding")
        shared = self.fx.linux / "config" / "controller_configs"
        shared.mkdir(parents=True)
        (shared / "layout.vdf").write_text("layout")
        (self.fx.account("11111111") / "config" / "shortcuts.vdf").write_bytes(
            shortcuts_blob(["Heroic Launcher"])
        )

    def test_every_dry_run_leaves_the_whole_tree_byte_identical(self):
        self.build_everything()
        before = snapshot(self._tmp.name)
        for action in (lambda: migrate.migrate_launchopts(False),
                       lambda: migrate.migrate_saves(False),
                       lambda: migrate.migrate_controllers(False),
                       lambda: migrate.migrate_nonsteam(False),
                       migrate.report_all):
            with captured():
                action()
            self.assertUnchanged(before)

    def test_dry_runs_never_spawn_a_process(self):
        self.build_everything()
        for action in (lambda: migrate.migrate_launchopts(False),
                       lambda: migrate.migrate_saves(False),
                       lambda: migrate.migrate_controllers(False),
                       lambda: migrate.migrate_nonsteam(False),
                       migrate.report_all):
            with captured():
                action()
        self.assertEqual(self.calls, [])

    def test_apply_writes_only_inside_the_target_prefix(self):
        self.build_everything()
        self.fx.windows_login()
        linux_before = snapshot(self.fx.linux)
        with captured():
            migrate.migrate_launchopts(True)
            migrate.migrate_saves(True)
            migrate.migrate_controllers(True)
            migrate.migrate_nonsteam(True)
        self.assertEqual(snapshot(self.fx.linux), linux_before)

    def test_only_this_python_and_pgrep_are_ever_executed(self):
        self.build_everything()
        self.fx.windows_login()
        with captured():
            migrate.migrate_launchopts(True)
        self.assertTrue(self.calls)
        for call in self.calls:
            self.assertIn(call[0], ("pgrep", sys.executable))
        for forbidden in ("sudo", "pkexec", "flatpak", "sh", "bash"):
            self.assertFalse(runs(self.calls, forbidden), forbidden)

    def test_a_program_is_recognised_by_its_name_and_not_by_letters_inside_a_path(self):
        python = [sys.executable, "/tmp/fresh-dir/bash-it/sudoku/tool.py", "set", "570", "-push -shadows"]
        self.assertEqual([name for name in ("sudo", "pkexec", "flatpak", "sh", "bash")
                          if runs([["pgrep", "-x", "steam.exe"], python], name)], [])
        for call in (["sh", "-c", "true"], ["/usr/bin/sh", "-c", "true"],
                     [sys.executable, "tool.py", "sh"], ["env", "/bin/sh"]):
            with self.subTest(call=call):
                self.assertTrue(runs([python, call], "sh"))
        self.assertTrue(runs([["/usr/bin/sudo", "true"]], "sudo"))
        self.assertFalse(runs([], "sh"))

    def test_the_skip_list_covers_the_usual_regenerable_directories(self):
        for name in ("Temp", "Cache", "Caches", "GPUCache", "ShaderCache",
                     "D3DSCache", "CrashDumps", "INetCache"):
            self.assertIn(name, migrate.SKIP_DIRS)


def localconfig_with_nested_block(appid, opts):
    """An app entry with a sub-block of its own: "cloud" sorts ahead of "LaunchOptions" there."""
    return (
        '"UserLocalConfigStore"\n{\n'
        '\t"Software"\n\t{\n'
        '\t\t"Valve"\n\t\t{\n'
        '\t\t\t"Steam"\n\t\t\t{\n'
        '\t\t\t\t"apps"\n\t\t\t\t{\n'
        f'\t\t\t\t\t"{appid}"\n'
        '\t\t\t\t\t{\n'
        '\t\t\t\t\t\t"cloud"\n'
        '\t\t\t\t\t\t{\n'
        '\t\t\t\t\t\t\t"last_sync_state"\t\t"5"\n'
        '\t\t\t\t\t\t}\n'
        f'\t\t\t\t\t\t"LaunchOptions"\t\t"{opts}"\n'
        '\t\t\t\t\t}\n'
        '\t\t\t\t}\n\t\t\t}\n\t\t}\n\t}\n}\n'
    )


class NestedAppBlockTests(MigrateTestCase):
    def test_launch_options_survive_a_nested_block_in_the_app_entry(self):
        path = self.fx.account("11111111") / "config" / "localconfig.vdf"
        path.write_text(localconfig_with_nested_block(570, "-novid -high"))
        self.assertEqual(
            migrate.vdf_apps_launchopts(path), {"570": "-novid -high"}
        )

    def test_a_nested_block_does_not_leak_into_the_next_app(self):
        body = (
            '"UserLocalConfigStore"\n{\n\t"Software"\n\t{\n\t\t"Valve"\n'
            '\t\t{\n\t\t\t"Steam"\n\t\t\t{\n\t\t\t\t"apps"\n\t\t\t\t{\n'
            '\t\t\t\t\t"570"\n\t\t\t\t\t{\n'
            '\t\t\t\t\t\t"cloud"\n\t\t\t\t\t\t{\n'
            '\t\t\t\t\t\t\t"state"\t\t"5"\n\t\t\t\t\t\t}\n'
            '\t\t\t\t\t}\n'
            '\t\t\t\t\t"620"\n\t\t\t\t\t{\n'
            '\t\t\t\t\t\t"LaunchOptions"\t\t"-windowed"\n'
            '\t\t\t\t\t}\n'
            '\t\t\t\t}\n\t\t\t}\n\t\t}\n\t}\n}\n'
        )
        path = self.fx.account("11111111") / "config" / "localconfig.vdf"
        path.write_text(body)
        # 570 has no options of its own and must not inherit 620's.
        self.assertEqual(migrate.vdf_apps_launchopts(path), {"620": "-windowed"})

    def test_a_numeric_key_inside_an_app_entry_does_not_take_its_options(self):
        body = (
            '"UserLocalConfigStore"\n{\n\t"Software"\n\t{\n\t\t"Valve"\n'
            '\t\t{\n\t\t\t"Steam"\n\t\t\t{\n\t\t\t\t"apps"\n\t\t\t\t{\n'
            '\t\t\t\t\t"570"\n\t\t\t\t\t{\n'
            '\t\t\t\t\t\t"playtime"\n\t\t\t\t\t\t{\n'
            '\t\t\t\t\t\t\t"7"\n\t\t\t\t\t\t\t{\n'
            '\t\t\t\t\t\t\t\t"minutes"\t\t"30"\n'
            '\t\t\t\t\t\t\t}\n'
            '\t\t\t\t\t\t}\n'
            '\t\t\t\t\t\t"LaunchOptions"\t\t"-novid"\n'
            '\t\t\t\t\t}\n'
            '\t\t\t\t}\n\t\t\t}\n\t\t}\n\t}\n}\n'
        )
        path = self.fx.account("11111111") / "config" / "localconfig.vdf"
        path.write_text(body)
        self.assertEqual(migrate.vdf_apps_launchopts(path), {"570": "-novid"})

    def test_a_value_outside_the_apps_map_is_not_picked_up(self):
        body = (
            '"UserLocalConfigStore"\n{\n'
            '\t"LaunchOptions"\t\t"-nope"\n'
            '}\n'
        )
        path = self.fx.account("11111111") / "config" / "localconfig.vdf"
        path.write_text(body)
        self.assertEqual(migrate.vdf_apps_launchopts(path), {})


class VdfEscapeTests(unittest.TestCase):
    def test_quotes_and_backslashes_are_resolved(self):
        self.assertEqual(migrate.vdf_unescape(r'a \"b\" c'), 'a "b" c')
        self.assertEqual(migrate.vdf_unescape(r"C:\\games"), r"C:\games")

    def test_whitespace_escapes_are_resolved(self):
        self.assertEqual(migrate.vdf_unescape(r"a\nb"), "a\nb")
        self.assertEqual(migrate.vdf_unescape(r"a\tb"), "a\tb")

    def test_an_unknown_escape_is_left_alone(self):
        self.assertEqual(migrate.vdf_unescape(r"a\qb"), r"a\qb")

    def test_a_trailing_backslash_is_kept(self):
        self.assertEqual(migrate.vdf_unescape("a\\"), "a\\")


class CommandPlaceholderTests(unittest.TestCase):
    def test_the_placeholder_is_matched_whatever_its_case(self):
        for placeholder in ("%command%", "%COMMAND%", "%Command%"):
            self.assertEqual(
                migrate.split_command(f"DXVK_HUD=1 {placeholder} -novid"),
                ("DXVK_HUD=1", "-novid"),
            )

    def test_a_repeated_placeholder_is_reported_rather_than_half_written(self):
        opts = "A=1 %command% -x %command% -y"
        leading, trailing = migrate.split_command(opts)
        # Nothing is written as LaunchOptions; the whole value reaches the caller to show the user.
        self.assertEqual(trailing, "")
        self.assertEqual(leading, opts)

    def test_a_repeated_placeholder_never_reaches_launch_options(self):
        self.assertFalse(migrate.split_command("%command% a %command%")[1])


class ShellDetectionTests(unittest.TestCase):
    def test_a_bare_ampersand_is_treated_as_shell(self):
        self.assertTrue(migrate.is_shell_not_args("-novid & notify-send done"))

    def test_a_newline_is_treated_as_shell(self):
        self.assertTrue(migrate.is_shell_not_args("-novid\nkscreen-doctor x"))
        self.assertTrue(migrate.is_shell_not_args("-novid\rkscreen-doctor x"))

    def test_plain_switches_are_still_arguments(self):
        for trailing in ("-novid -high", "+exec autoexec", "/windowed"):
            self.assertFalse(migrate.is_shell_not_args(trailing))


class QuotedEnvironmentTests(unittest.TestCase):
    def test_a_quoted_value_with_a_space_stays_one_assignment(self):
        envs, other = migrate.classify_leading('MY_OPT="a b" wrapper')
        self.assertEqual(envs, ["MY_OPT=a b"])
        self.assertEqual(other, ["wrapper"])

    def test_several_assignments_are_kept_apart(self):
        envs, other = migrate.classify_leading('A=1 B="x y" gamemoderun')
        self.assertEqual(envs, ["A=1", "B=x y"])
        self.assertEqual(other, ["gamemoderun"])

    def test_unbalanced_quotes_do_not_raise(self):
        envs, other = migrate.classify_leading('A="unterminated')
        self.assertEqual(envs + other, ['A="unterminated'])


class ClientRunningTests(unittest.TestCase):
    """steam_client_running counts only a steam.exe in WinSteam's own wine prefix."""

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

    def test_an_unscannable_proc_is_reported_as_running(self):
        # Guessing "not running" lets the migration rewrite localconfig.vdf under a live client.
        with patch.object(self.env_mod, "PROC", self.proc / "gone"):
            self.assertTrue(migrate.steam_client_running())

    def test_a_client_in_our_prefix_means_running(self):
        self.add_process(1, "steam.exe", self.env_mod.env.prefix)
        self.assertTrue(migrate.steam_client_running())

    def test_a_client_in_another_prefix_is_not_ours(self):
        self.add_process(1, "steam.exe", "/home/other/.wine")
        self.assertFalse(migrate.steam_client_running())

    def test_no_match_means_not_running(self):
        self.assertFalse(migrate.steam_client_running())


class RepeatedRunTests(MigrateTestCase):
    def test_saves_migration_is_idempotent(self):
        dest = self.fx.dest_steamuser()
        self.fx.game_prefix(570, {"Documents/save.dat": "payload"})
        with captured():
            migrate.migrate_saves(True)
        after_first = snapshot(dest)
        with captured() as (out, _):
            migrate.migrate_saves(True)
        self.assertEqual(snapshot(dest), after_first)
        self.assertEqual(
            sorted(p.name for p in (dest / "Documents").iterdir()),
            ["save.dat"],
        )
        self.assertIn("already migrated", out.getvalue())

    def test_a_genuinely_different_destination_file_is_still_kept(self):
        dest = self.fx.dest_steamuser()
        self.fx.game_prefix(570, {"Documents/save.dat": "linux"})
        target = dest / "Documents" / "save.dat"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("windows")
        with captured():
            migrate.migrate_saves(True)
        self.assertEqual(target.read_text(), "windows")
        self.assertEqual(
            (dest / "Documents" / "save.dat.from-570").read_text(), "linux"
        )

    def test_the_dry_run_does_not_count_already_migrated_files_as_conflicts(self):
        self.fx.dest_steamuser()
        self.fx.game_prefix(570, {"Documents/save.dat": "payload"})
        with captured():
            migrate.migrate_saves(True)
        with captured() as (out, _):
            migrate.migrate_saves(False)
        self.assertNotIn("already exist at the destination", out.getvalue())

    def test_the_shortcuts_backup_survives_a_second_run(self):
        account = self.fx.account("11111111")
        (account / "config" / "shortcuts.vdf").write_bytes(shortcuts_blob(["Linux"]))
        dest = (self.fx.steam_dir / "userdata" / "11111111" / "config"
                / "shortcuts.vdf")
        dest.parent.mkdir(parents=True, exist_ok=True)
        original = shortcuts_blob(["WindowsOriginal"])
        dest.write_bytes(original)
        with captured():
            migrate.migrate_nonsteam(True)
        with captured():
            migrate.migrate_nonsteam(True)
        backup = dest.with_name("shortcuts.vdf.bak")
        self.assertEqual(backup.read_bytes(), original)

    def test_controller_configs_at_the_destination_are_never_replaced(self):
        remote = self.fx.account("11111111") / "241100" / "remote"
        remote.mkdir(parents=True)
        (remote / "layout.vdf").write_text("linux layout")
        dest = (self.fx.steam_dir / "userdata" / "11111111" / "241100"
                / "remote" / "layout.vdf")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text("windows side edit")
        with captured() as (out, _):
            migrate.migrate_controllers(True)
        self.assertEqual(dest.read_text(), "windows side edit")
        self.assertIn("1 left as they were", out.getvalue())

    def test_controller_migration_is_idempotent(self):
        remote = self.fx.account("11111111") / "241100" / "remote"
        remote.mkdir(parents=True)
        (remote / "layout.vdf").write_text("linux layout")
        dest_dir = (self.fx.steam_dir / "userdata" / "11111111" / "241100"
                    / "remote")
        with captured():
            migrate.migrate_controllers(True)
        after_first = snapshot(dest_dir)
        with captured():
            migrate.migrate_controllers(True)
        self.assertEqual(snapshot(dest_dir), after_first)


class ExitCodeTests(MigrateTestCase):
    def test_launchopts_fails_when_no_write_succeeded(self):
        self.fx.launch_options("11111111", [("570", "-novid")])
        self.fx.windows_login()
        with patch.object(
            migrate.subprocess, "run",
            recording_run(self.calls, tool_rc=1, tool_stderr="denied"),
        ):
            with captured():
                rc = migrate.migrate_launchopts(True)
        self.assertEqual(rc, 1)

    def test_launchopts_succeeds_when_every_write_worked(self):
        self.fx.launch_options("11111111", [("570", "-novid")])
        self.fx.windows_login()
        with captured():
            rc = migrate.migrate_launchopts(True)
        self.assertEqual(rc, 0)

    def test_report_propagates_a_failure(self):
        # No users/ directory in the prefix, so the saves stage fails.
        self.fx.launch_options("11111111", [("570", "-novid")])
        with captured():
            rc = migrate.report_all()
        self.assertEqual(rc, 1)

    def test_report_succeeds_when_every_stage_does(self):
        self.fx.dest_steamuser()
        with captured():
            rc = migrate.report_all()
        self.assertEqual(rc, 0)


class MissingSourceInstallTests(MigrateTestCase):
    def test_every_stage_reports_a_missing_source_install(self):
        with patch.object(migrate, "linux_root", return_value=None):
            for stage in (migrate.migrate_launchopts, migrate.migrate_saves,
                          migrate.migrate_controllers, migrate.migrate_nonsteam):
                with captured() as (_, err):
                    rc = stage(False)
                self.assertEqual(rc, 1, stage.__name__)
                self.assertIn("no Linux Steam install", err.getvalue())


class SteamuserLookupTests(MigrateTestCase):
    def test_steamuser_wins_over_a_login_named_directory(self):
        users = self.fx.prefix / "drive_c" / "users"
        (users / "steamuser").mkdir(parents=True)
        (users / "anish").mkdir(parents=True)
        self.assertEqual(
            migrate.steamuser_dir(self.fx.prefix), users / "steamuser"
        )

    def test_a_single_login_named_directory_is_accepted(self):
        users = self.fx.prefix / "drive_c" / "users"
        (users / "anish").mkdir(parents=True)
        (users / "Public").mkdir(parents=True)
        self.assertEqual(migrate.steamuser_dir(self.fx.prefix), users / "anish")

    def test_an_ambiguous_prefix_is_refused(self):
        users = self.fx.prefix / "drive_c" / "users"
        (users / "anish").mkdir(parents=True)
        (users / "other").mkdir(parents=True)
        self.assertIsNone(migrate.steamuser_dir(self.fx.prefix))


class RepeatedApplyTests(MigrateTestCase):
    """A second --apply says what is already there and makes no copies of WinSteam's own copies."""

    def shortcuts(self, steamid, names):
        path = self.fx.account(steamid) / "config" / "shortcuts.vdf"
        path.write_bytes(shortcuts_blob(names))
        return path

    def dest_shortcuts(self, steamid):
        return (self.fx.steam_dir / "userdata" / str(steamid) / "config"
                / "shortcuts.vdf")

    def test_a_second_nonsteam_apply_backs_up_nothing(self):
        source = self.shortcuts("11111111", ["Heroic Launcher"])
        with captured():
            migrate.migrate_nonsteam(True)
        dest = self.dest_shortcuts("11111111")
        with captured() as (out, _):
            rc = migrate.migrate_nonsteam(True)
        self.assertEqual(rc, 0)
        self.assertFalse(dest.with_name("shortcuts.vdf.bak").exists())
        self.assertEqual(dest.read_bytes(), source.read_bytes())
        self.assertIn("shortcuts.vdf of account 11111111 was copied already",
                      out.getvalue())
        self.assertNotIn("shortcuts.vdf copied", out.getvalue())

    def test_a_file_the_client_changed_since_is_still_backed_up_once(self):
        source = self.shortcuts("11111111", ["Heroic Launcher"])
        with captured():
            migrate.migrate_nonsteam(True)
        dest = self.dest_shortcuts("11111111")
        edited = shortcuts_blob(["Added In Windows Steam"])
        dest.write_bytes(edited)
        with captured() as (out, _):
            migrate.migrate_nonsteam(True)
        self.assertEqual(dest.with_name("shortcuts.vdf.bak").read_bytes(), edited)
        self.assertEqual(dest.read_bytes(), source.read_bytes())
        self.assertIn("shortcuts.vdf copied", out.getvalue())

    def test_only_the_account_already_copied_is_skipped(self):
        self.shortcuts("11111111", ["First"])
        with captured():
            migrate.migrate_nonsteam(True)
        second = self.shortcuts("22222222", ["Second"])
        # The account already copied comes first, so a run that stopped at it would skip the second.
        first_then_second = [self.fx.linux / "userdata" / "11111111",
                             self.fx.linux / "userdata" / "22222222"]
        with patch.object(migrate, "accounts", return_value=first_then_second), \
                captured() as (out, _):
            migrate.migrate_nonsteam(True)
        self.assertEqual(self.dest_shortcuts("22222222").read_bytes(),
                         second.read_bytes())
        self.assertIn("account 11111111 was copied already", out.getvalue())
        self.assertNotIn("account 22222222 was copied already", out.getvalue())

    def test_a_save_set_aside_already_is_not_set_aside_again(self):
        dest = self.fx.dest_steamuser()
        existing = dest / "Documents" / "save.dat"
        existing.parent.mkdir(parents=True)
        existing.write_text("windows save")
        self.fx.game_prefix(570, {"Documents/save.dat": "linux save"})
        with captured() as (first, _):
            migrate.migrate_saves(True)
        self.assertIn("1 kept aside", first.getvalue())
        with captured() as (out, _):
            rc = migrate.migrate_saves(True)
        self.assertEqual(rc, 0)
        self.assertIn("copied 0 file(s); 0 kept aside", out.getvalue())
        self.assertIn("1 file(s) were already migrated", out.getvalue())
        self.assertEqual(
            (dest / "Documents" / "save.dat.from-570").read_text(), "linux save")

    def test_a_different_aside_copy_in_the_way_is_said(self):
        dest = self.fx.dest_steamuser()
        existing = dest / "Documents" / "save.dat"
        existing.parent.mkdir(parents=True)
        existing.write_text("windows save")
        aside = dest / "Documents" / "save.dat.from-570"
        aside.write_text("set aside by an older run")
        self.fx.game_prefix(570, {"Documents/save.dat": "linux save, newer"})
        with captured() as (out, _):
            migrate.migrate_saves(True)
        self.assertEqual(aside.read_text(), "set aside by an older run")
        self.assertIn("copied 0 file(s); 0 kept aside", out.getvalue())
        self.assertIn("1 file(s) not copied: a different copy set aside",
                      out.getvalue())
        self.assertNotIn("already migrated", out.getvalue())

    def test_the_account_the_files_go_under_is_said(self):
        self.shortcuts("11111111", ["Heroic Launcher"])
        remote = self.fx.account("11111111") / "241100" / "remote"
        remote.mkdir(parents=True)
        (remote / "layout.vdf").write_text("layout")
        with captured() as (shortcuts_out, _):
            migrate.migrate_nonsteam(False)
        with captured() as (controllers_out, _):
            migrate.migrate_controllers(False)
        self.assertIn("(account 11111111)", shortcuts_out.getvalue())
        for out, what in ((shortcuts_out, "non-Steam games"),
                          (controllers_out, "controller layouts")):
            self.assertIn(f"the {what} go under the same account id as on "
                          "Linux: the Windows client uses them only when that "
                          "account signs in.", out.getvalue())


if __name__ == "__main__":
    unittest.main()
