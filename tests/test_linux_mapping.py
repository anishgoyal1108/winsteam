"""The Proton mapping WinSteam writes into the Linux client's
config.vdf for a game it starts, so that the Linux client leaves the game's
Windows files alone (winsteam/linux_mapping.py, winsteam_linux_mapping.py,
winsteam-game.sh, Settings)."""

import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from winsteam import linux_mapping

ROOT = Path(__file__).resolve().parents[1]

# The shape Steam writes (his file, 2026-11-27, cut down): tabs, one key or
# brace per line, the mapping block inside Software/Valve/Steam.
CONFIG = '''"InstallConfigStore"
{
\t"Software"
\t{
\t\t"Valve"
\t\t{
\t\t\t"Steam"
\t\t\t{
\t\t\t\t"AutoUpdateWindowEnabled"\t\t"0"
\t\t\t\t"CompatToolMapping"
\t\t\t\t{
\t\t\t\t\t"0"
\t\t\t\t\t{
\t\t\t\t\t\t"name"\t\t"proton-cachyos-11.0-x86_64_v3"
\t\t\t\t\t\t"config"\t\t""
\t\t\t\t\t\t"priority"\t\t"75"
\t\t\t\t\t}
\t\t\t\t\t"1245620"
\t\t\t\t\t{
\t\t\t\t\t\t"name"\t\t"proton-cachyos-11.0-x86_64_v3"
\t\t\t\t\t\t"config"\t\t""
\t\t\t\t\t\t"priority"\t\t"250"
\t\t\t\t\t}
\t\t\t\t}
\t\t\t\t"ShaderCacheManager"
\t\t\t\t{
\t\t\t\t\t"HasCurrentBucket"\t\t"1"
\t\t\t\t}
\t\t\t}
\t\t}
\t}
\t"Music"
\t{
\t\t"CompatToolMapping"\t\t"not this one"
\t}
}
'''

ENTRY = ('\t\t\t\t\t"105600"\n\t\t\t\t\t{\n'
         '\t\t\t\t\t\t"name"\t\t"proton_experimental"\n'
         '\t\t\t\t\t\t"config"\t\t""\n'
         '\t\t\t\t\t\t"priority"\t\t"250"\n'
         '\t\t\t\t\t}\n')


class MappingCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.steam = self.base / "Steam"
        self.vdf = self.steam / "config" / "config.vdf"
        self.vdf.parent.mkdir(parents=True)
        self.vdf.write_text(CONFIG)
        self.vdf.chmod(0o600)
        self.record = self.base / "state" / "linux-mappings"

    def add(self, appid="105600", tool="proton_experimental", running=False):
        return linux_mapping.add(self.steam, self.record, appid, tool, running)

    def unreadable_config(self):
        """A directory where the Linux client's config.vdf is."""
        self.vdf.unlink()
        self.vdf.mkdir()


class ReadTests(MappingCase):
    def test_the_mappings_are_read_by_app_id(self):
        self.assertEqual(linux_mapping.mappings(CONFIG), {
            "0": "proton-cachyos-11.0-x86_64_v3",
            "1245620": "proton-cachyos-11.0-x86_64_v3"})

    def test_a_game_mapped_already_gets_no_second_entry(self):
        self.assertIsNone(linux_mapping.with_mapping(CONFIG, "1245620", "proton_9"))
        self.assertIsNone(linux_mapping.with_mapping(CONFIG, "0", "proton_9"))

    def test_a_file_without_the_block_has_none(self):
        self.assertEqual(linux_mapping.mappings('"InstallConfigStore"\n{\n}\n'), {})

    def test_a_key_that_opens_no_block_is_passed_over(self):
        stray = CONFIG.replace('\t\t\t\t\t"1245620"\n',
                               '\t\t\t\t\t"440"\n\t\t\t\t\t"1245620"\n', 1)

        self.assertEqual(linux_mapping.mappings(stray), {
            "0": "proton-cachyos-11.0-x86_64_v3",
            "1245620": "proton-cachyos-11.0-x86_64_v3"})


class AddTests(MappingCase):
    def test_a_game_without_one_gets_one_and_nothing_else_changes(self):
        said = self.add()
        self.assertIn("wrote a Proton mapping (proton_experimental) for 105600", said)
        after = self.vdf.read_text()
        anchor = '\t\t\t\t\t}\n\t\t\t\t}\n\t\t\t\t"ShaderCacheManager"'
        self.assertEqual(after, CONFIG.replace(
            anchor, '\t\t\t\t\t}\n' + ENTRY + '\t\t\t\t}\n\t\t\t\t"ShaderCacheManager"'))
        self.assertEqual(linux_mapping.mappings(after)["105600"], "proton_experimental")

    def test_a_game_with_one_of_its_own_is_left_alone(self):
        before = self.vdf.read_bytes()
        self.assertEqual(self.add(appid="1245620"), "")
        self.assertEqual(self.vdf.read_bytes(), before)
        self.assertFalse(self.record.exists())
        self.assertFalse(self.vdf.with_name("config.vdf.winsteam-backup").exists())

    def test_nothing_is_written_while_the_linux_client_runs(self):
        before = self.vdf.read_bytes()
        said = self.add(running=True)
        self.assertIn("the Linux Steam client is running", said)
        self.assertEqual(self.vdf.read_bytes(), before)
        self.assertFalse(self.record.exists())

    def test_a_game_with_one_is_quiet_even_while_it_runs(self):
        self.assertEqual(self.add(appid="1245620", running=True), "")

    def test_the_file_is_backed_up_once_before_the_first_write(self):
        self.add()
        backup = self.vdf.with_name("config.vdf.winsteam-backup")
        self.assertEqual(backup.read_text(), CONFIG)
        self.add(appid="6310")
        self.assertEqual(backup.read_text(), CONFIG)

    def test_each_write_is_recorded(self):
        self.add()
        self.add(appid="6310", tool="proton_9")
        self.assertEqual(linux_mapping.read_record(self.record),
                         [("105600", "proton_experimental"), ("6310", "proton_9")])
        self.assertEqual(linux_mapping.mappings(self.vdf.read_text())["6310"], "proton_9")

    def test_the_file_keeps_its_mode(self):
        self.add()
        self.assertEqual(stat.S_IMODE(self.vdf.stat().st_mode), 0o600)

    def test_a_file_without_a_mapping_block_gets_one_in_the_steam_section(self):
        self.vdf.write_text(re.sub(r'\t\t\t\t"CompatToolMapping"\n.*?\n\t\t\t\t}\n',
                                   "", CONFIG, flags=re.S))
        self.assertNotIn("1245620", self.vdf.read_text())
        self.add()
        after = self.vdf.read_text()
        self.assertEqual(linux_mapping.mappings(after), {"105600": "proton_experimental"})
        self.assertIn('\t\t\t{\n\t\t\t\t"CompatToolMapping"\n\t\t\t\t{\n' + ENTRY
                      + '\t\t\t\t}\n\t\t\t\t"AutoUpdateWindowEnabled"', after)

    def test_a_file_without_a_steam_section_is_left_and_said(self):
        self.vdf.write_text('"InstallConfigStore"\n{\n\t"Music"\n\t{\n\t}\n}\n')
        before = self.vdf.read_bytes()
        self.assertIn("has no Steam section", self.add())
        self.assertEqual(self.vdf.read_bytes(), before)

    def test_no_config_yet_says_nothing(self):
        self.vdf.unlink()
        self.assertEqual(self.add(), "")
        self.assertFalse(self.vdf.exists())

    def test_only_a_steam_app_id_is_mapped(self):
        before = self.vdf.read_bytes()
        self.assertEqual(self.add(appid="../70"), "")
        self.assertEqual(self.vdf.read_bytes(), before)


class RemoveTests(MappingCase):
    def test_what_was_written_is_taken_back_to_the_byte(self):
        self.add()
        self.add(appid="6310")
        removed, left = linux_mapping.remove(self.steam, self.record)
        self.assertEqual((removed, left), (["105600", "6310"], []))
        self.assertEqual(self.vdf.read_text(), CONFIG)
        self.assertEqual(linux_mapping.read_record(self.record), [])

    def test_a_mapping_the_user_changed_since_is_left(self):
        self.add()
        self.add(appid="6310")
        self.vdf.write_text(self.vdf.read_text().replace(
            '"6310"\n\t\t\t\t\t{\n\t\t\t\t\t\t"name"\t\t"proton_experimental"',
            '"6310"\n\t\t\t\t\t{\n\t\t\t\t\t\t"name"\t\t"proton_9"'))
        removed, left = linux_mapping.remove(self.steam, self.record)
        self.assertEqual((removed, left), (["105600"], ["6310"]))
        self.assertEqual(linux_mapping.mappings(self.vdf.read_text())["6310"], "proton_9")
        self.assertNotIn("105600", linux_mapping.mappings(self.vdf.read_text()))
        self.assertEqual(linux_mapping.read_record(self.record), [])

    def test_a_mapping_of_the_users_is_never_taken(self):
        self.record.parent.mkdir(parents=True)
        self.record.write_text("1245620\tproton-cachyos-11.0-x86_64_v3x\n")
        removed, left = linux_mapping.remove(self.steam, self.record)
        self.assertEqual((removed, left), ([], ["1245620"]))
        self.assertEqual(self.vdf.read_text(), CONFIG)

    def test_nothing_recorded_changes_nothing(self):
        before = self.vdf.read_bytes()
        self.assertEqual(linux_mapping.remove(self.steam, self.record), ([], []))
        self.assertEqual(self.vdf.read_bytes(), before)

    def test_a_config_that_cannot_be_read_is_not_taken_for_the_users_changes(self):
        # Every recorded mapping was reported as "changed by the user", and
        # the record kept: nothing was removed, and nothing said why.
        self.add()
        self.unreadable_config()

        with self.assertRaises(IsADirectoryError):
            linux_mapping.remove(self.steam, self.record)
        self.assertEqual(linux_mapping.read_record(self.record),
                         [("105600", "proton_experimental")])

    def test_with_no_config_there_is_no_mapping_left_to_take_back(self):
        self.add()
        self.vdf.unlink()

        self.assertEqual(linux_mapping.remove(self.steam, self.record), ([], []))
        self.assertEqual(linux_mapping.read_record(self.record), [])


class CommandTests(MappingCase):
    def run_command(self, *args, running=False, **environment):
        env = {k: v for k, v in os.environ.items() if not k.startswith("WINSTEAM_")}
        env.update({"HOME": str(self.base), "WINSTEAM_STEAM_ROOT": str(self.steam),
                    "WINSTEAM_STATE": str(self.base / "state"),
                    "WINSTEAM_CONFIG": str(self.base / "winsteam-config"),
                    "STAND_IN_LINUX_RUNNING": "1" if running else "0"})
        env.update(environment)
        # Whether the Linux client runs is the only thing stood in for.
        shim = ("import os, sys, runpy\n"
                "import winsteam.tools_library as t\n"
                "t.linux_steam_running = lambda: os.environ['STAND_IN_LINUX_RUNNING'] == '1'\n"
                f"sys.argv = ['winsteam_linux_mapping.py', *{list(args)!r}]\n"
                f"runpy.run_path({str(ROOT / 'winsteam_linux_mapping.py')!r}, run_name='__main__')\n")
        return subprocess.run([sys.executable, "-B", "-c", shim], cwd=ROOT,
                              capture_output=True, text=True, timeout=30, env=env)

    def test_add_writes_and_records(self):
        result = self.run_command("add", "105600")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("wrote a Proton mapping (proton_experimental)", result.stdout)
        self.assertEqual(linux_mapping.read_record(self.base / "state" / "linux-mappings"),
                         [("105600", "proton_experimental")])

    def test_the_tool_can_be_named_in_the_config_or_the_environment(self):
        (self.base / "winsteam-config").write_text("WINSTEAM_LINUX_MAPPING_TOOL=proton_9\n")
        self.run_command("add", "105600")
        self.run_command("add", "6310", WINSTEAM_LINUX_MAPPING_TOOL="proton_10")
        found = linux_mapping.mappings(self.vdf.read_text())
        self.assertEqual((found["105600"], found["6310"]), ("proton_9", "proton_10"))

    def resolved_add(self, tool):
        import winsteam_linux_mapping as cli
        fake = SimpleNamespace(steam_root=self.steam, state=self.base / "state",
                               cfg={}, linux_mapping_tool=tool)
        with patch.object(cli, "env", fake), \
                patch.object(cli, "linux_steam_running", return_value=False), \
                patch.object(cli.linux_mapping, "add", return_value="") as add, \
                patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WINSTEAM_LINUX_MAPPING_TOOL", None)
            self.assertEqual(cli.main(["winsteam_linux_mapping.py", "add", "105600"]), 0)
        return add.call_args.args[3]

    def test_the_resolved_tool_setting_is_the_one_named(self):
        self.assertEqual(self.resolved_add("proton_resolved"), "proton_resolved")

    def test_no_tool_setting_names_the_default(self):
        self.assertEqual(self.resolved_add(""), linux_mapping.DEFAULT_TOOL)

    def test_add_writes_nothing_while_the_linux_client_runs(self):
        result = self.run_command("add", "105600", running=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("the Linux Steam client is running", result.stdout)
        self.assertEqual(self.vdf.read_text(), CONFIG)

    def test_remove_refuses_while_the_linux_client_runs(self):
        self.run_command("add", "105600")
        result = self.run_command("remove", running=True)
        self.assertEqual(result.returncode, 3)
        self.assertIn("105600", linux_mapping.mappings(self.vdf.read_text()))
        result = self.run_command("remove")
        self.assertEqual(result.returncode, 0)
        self.assertIn("removed 1 mapping(s)", result.stdout)
        self.assertEqual(self.vdf.read_text(), CONFIG)

    def test_remove_with_a_config_it_cannot_read_says_so_and_fails(self):
        self.run_command("add", "105600")
        self.unreadable_config()

        result = self.run_command("remove")

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("not removed:", result.stdout)
        self.assertNotIn("the user changed", result.stdout)
        self.assertEqual(linux_mapping.read_record(self.base / "state" / "linux-mappings"),
                         [("105600", "proton_experimental")])

    def test_list_shows_the_record(self):
        self.run_command("add", "105600")
        self.assertEqual(self.run_command("list").stdout, "105600\tproton_experimental\n")

    def test_a_wrong_call_is_usage(self):
        self.assertEqual(self.run_command("add").returncode, 2)

    def test_the_package_installs_it_executable(self):
        text = (ROOT / "PKGBUILD").read_text()
        block = re.search(r"local _modules=\(\n(.*?)\n\s*\)", text, re.S)
        self.assertIn("winsteam_linux_mapping.py", block.group(1).split())
        self.assertTrue(os.access(ROOT / "winsteam_linux_mapping.py", os.X_OK))


class GameStartTests(unittest.TestCase):
    """The block of winsteam-game.sh that asks for the mapping."""

    SOURCE = (ROOT / "winsteam-game.sh").read_text()
    BLOCK = re.search(r'^if \[ "\$\{NO_LAUNCH:-0\}" != 1 \] && \[ -f "\$DIR/winsteam_linux_mapping.py" \]; then$.*?^fi$',
                      SOURCE, re.M | re.S)

    def run_block(self, **environment):
        with tempfile.TemporaryDirectory() as directory:
            d = Path(directory)
            # Mode 644: the block runs it with python3, not by its exec bit.
            tool = d / "winsteam_linux_mapping.py"
            tool.write_text("import os, sys\n"
                            "open(os.environ['CALLS'], 'a').write("
                            "' '.join(sys.argv[1:]) + '\\n')\n"
                            "if os.environ.get('SAY'):\n"
                            "    print(os.environ['SAY'])\n")
            tool.chmod(0o644)
            env = {"PATH": os.environ["PATH"], "CALLS": str(d / "calls"),
                   "DIR": str(d), "APPID": "105600", "LOG": str(d / "log")}
            env.update(environment)
            result = subprocess.run(
                ["sh", "-c", 'log() { echo "LOG $*" >> "$LOG"; }\n' + self.BLOCK.group(0)],
                capture_output=True, text=True, timeout=30, env=env)
            calls = (d / "calls").read_text() if (d / "calls").exists() else ""
            log = (d / "log").read_text() if (d / "log").exists() else ""
            return result.stdout, calls, log

    def test_the_block_is_there_and_before_the_client_starts(self):
        self.assertIsNotNone(self.BLOCK)
        self.assertLess(self.SOURCE.index(self.BLOCK.group(0)),
                        self.SOURCE.index('    echo "  starting Windows Steam with this game'))

    def test_each_start_asks_for_the_games_mapping_and_says_what_was_done(self):
        out, calls, log = self.run_block(SAY="wrote a Proton mapping")
        self.assertEqual(calls, "add 105600\n")
        self.assertEqual(out, "  linux client: wrote a Proton mapping\n")
        self.assertEqual(log, "LOG linux client: wrote a Proton mapping\n")

    def test_nothing_said_when_nothing_was_done(self):
        out, calls, log = self.run_block()
        self.assertEqual(calls, "add 105600\n")
        self.assertEqual((out, log), ("", ""))

    def test_a_start_that_only_opens_the_session_asks_nothing(self):
        _out, calls, _log = self.run_block(NO_LAUNCH="1")
        self.assertEqual(calls, "")


class SettingsButtonTests(MappingCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        super().setUp()
        import winsteam.settings.services as services
        self.services = services
        fake = type("E", (), {})()
        fake.state = self.base / "state"
        fake.steam_root = self.steam
        self.enterContext(patch.object(services, "env", fake))
        self.info = self.enterContext(patch.object(services.QMessageBox, "information"))
        self.warn = self.enterContext(patch.object(services.QMessageBox, "warning"))
        self.dialog = services.SettingsActions()
        self.addCleanup(self.dialog.deleteLater)

    def press(self, running=False):
        with patch("winsteam.tools_library.linux_steam_running", return_value=running):
            self.dialog.remove_linux_mappings()

    def test_the_button_takes_them_back_and_says_how_many(self):
        self.add()
        self.press()
        self.assertEqual(self.vdf.read_text(), CONFIG)
        self.assertIn("Removed 1 Proton mapping(s)", self.info.call_args.args[2])

    def test_while_the_linux_client_runs_nothing_is_changed(self):
        self.add()
        written = self.vdf.read_text()
        self.press(running=True)
        self.assertEqual(self.vdf.read_text(), written)
        self.assertIn("Quit the Linux Steam client first", self.warn.call_args.args[2])

    def test_a_config_it_cannot_read_is_reported_and_the_record_kept(self):
        self.add()
        self.unreadable_config()

        self.press()

        self.warn.assert_called_once()
        self.assertEqual(self.warn.call_args.args[1], "Not removed")
        self.info.assert_not_called()
        self.assertEqual(linux_mapping.read_record(self.record),
                         [("105600", "proton_experimental")])

    def test_with_none_written_it_says_so(self):
        self.press()
        self.assertEqual(self.info.call_args.args[1], "No Proton mappings")

    def test_changed_ones_are_named(self):
        self.add()
        self.vdf.write_text(self.vdf.read_text().replace(
            '"105600"\n\t\t\t\t\t{\n\t\t\t\t\t\t"name"\t\t"proton_experimental"',
            '"105600"\n\t\t\t\t\t{\n\t\t\t\t\t\t"name"\t\t"proton_9"'))
        self.press()
        self.assertIn("1 had been changed since and were left as they are: 105600",
                      self.info.call_args.args[2])


if __name__ == "__main__":
    unittest.main()
