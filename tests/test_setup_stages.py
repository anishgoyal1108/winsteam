"""Setup's own bookkeeping, from the first progress line to the last check.

Seen wrong on 2026-11-26, in the first first-time setup that was ever run
from nothing through the wizard:

- the progress lines counted two steps the total did not, so the wizard read
  "Step 12 of 10", and the bar went back from 82 to 78;
- the last stage failed the whole run unless WinSteam was the steam://
  handler, which the wizard's default does not ask for;
- "Hide the existing Steam menu entries" added its line again at every run,
  backed the already hidden file up as if it were the original, and never
  looked below the top of the folder, where Wine puts the entry of a Windows
  Steam installed in another prefix;
- the per-game entries went to ~/.local/share/applications whatever
  XDG_DATA_HOME said, a folder setup itself was not looking in.

Nothing is installed here. winsteam-setup.sh, winsteam-env.sh and
gen-game-shortcuts.sh are the real ones, in a copy; every other script they
call is a stand-in, and so are xdg-mime and update-desktop-database.
"""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

WIZARD_DEFAULTS = ["--no-migrate-launchopts", "--no-migrate-saves",
                   "--no-migrate-controllers", "--no-migrate-nonsteam",
                   "--no-beta", "--no-shortcuts", "--no-replace-entries",
                   "--no-mime"]
EVERYTHING = ["--migrate-launchopts", "--migrate-saves",
              "--migrate-controllers", "--migrate-nonsteam", "--beta",
              "--shortcuts", "--replace-entries", "--mime"]
NO_STAGE = ["--no-tool", "--no-patches", "--no-prefix", "--no-client",
            "--no-library", "--no-graphics", "--no-desktop"]

WINE_STEAM = ('env "WINEPREFIX=/home/u/.wine" wine "C:\\\\\\\\ProgramData'
              '\\\\\\\\Microsoft\\\\\\\\Windows\\\\\\\\Start Menu\\\\\\\\Programs'
              '\\\\\\\\Steam\\\\\\\\Steam.lnk"')
WINE_OTHER = ('env "WINEPREFIX=/home/u/.wine" wine "C:\\\\\\\\ProgramData'
              '\\\\\\\\Microsoft\\\\\\\\Windows\\\\\\\\Start Menu\\\\\\\\Programs'
              '\\\\\\\\7-Zip\\\\\\\\7-Zip File Manager.lnk"')
WINE_STEAMCMD = 'env "WINEPREFIX=/home/u/.wine" wine "C:\\\\\\\\tools\\\\\\\\steamcmd.exe"'


def entry(exec_line, extra=""):
    return ("[Desktop Entry]\nType=Application\nName=Something\n"
            f"Exec={exec_line}\n{extra}")


class SetupStagesTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.home = self.base / "winsteam"
        (self.home / "patches").mkdir(parents=True)
        for name in ("winsteam-setup.sh", "winsteam-env.sh",
                     "gen-game-shortcuts.sh"):
            shutil.copy2(ROOT / name, self.home / name)
        shutil.copy2(ROOT / "patches" / "steam-runtimes.tsv",
                     self.home / "patches" / "steam-runtimes.tsv")
        for name in ("winsteam-update.sh", "reapply-wineland-patches.sh",
                     "winsteam-runtime.sh", "winsteam-run-in-prefix.sh",
                     "install-prefix-graphics.sh"):
            self.script(self.home / name, "exit 0")
        for name, body in (("winsteam_migrate.py",
                            "import sys; print('migrate', *sys.argv[1:])"),
                           ("winsteam_perms.py", "raise SystemExit(0)"),
                           ("winsteam_vksumi.py", "print('stand-in')"),
                           ("winsteam_icon.py", "print('icon stand-in')")):
            (self.home / name).write_text(body + "\n")
        # Mode 644, as the other Python stand-ins: setup runs it with
        # python3. It writes down what it was asked to register.
        self.registered = self.base / "registered"
        (self.home / "winsteam_library.py").write_text(
            f"import sys\nopen({str(self.registered)!r}, 'a').write("
            "' '.join(sys.argv[1:]) + '\\n')\n")

        # An install that is all there: every stage finds its work done.
        self.steam = self.base / "steam"
        (self.steam / "steamapps").mkdir(parents=True)
        tool = self.steam / "compatibilitytools.d" / "build-1"
        tool.mkdir(parents=True)
        (tool / "proton").write_text("#!/bin/sh\n")
        (tool / "version").write_text("1 build-1\n")
        self.state = self.base / "state"
        self.client = (self.state / "prefix-7777777" / "pfx" / "drive_c"
                       / "Program Files (x86)" / "Steam")
        self.client.mkdir(parents=True)
        (self.client / "Steam.exe").write_bytes(b"MZ")

        self.user = self.base / "user"
        self.data = self.user / "share"
        self.apps = self.data / "applications"
        self.handler = self.base / "handler"
        self.system = self.base / "system-share"
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.script(self.bin / "sleep", "exit 0")
        self.script(self.bin / "update-desktop-database", "exit 0")
        # `query default TYPE` answers what the file holds; `default ENTRY
        # TYPE` writes it, unless the test says setting does nothing.
        self.script(self.bin / "xdg-mime", """\
if [ "$1" = query ]; then cat "$STUB_HANDLER" 2>/dev/null; exit 0; fi
if [ "$1" = default ] && [ "$3" = x-scheme-handler/steam ] \\
   && [ "${STUB_MIME_SETS:-1}" = 1 ]; then
    printf '%s\\n' "$2" > "$STUB_HANDLER"
fi
exit 0""")

    def script(self, path, body):
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755)

    def environment(self, **extra):
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith(("WINSTEAM_", "XDG_"))}
        environment.update({
            "HOME": str(self.user),
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "XDG_DATA_HOME": str(self.data),
            # The system's application folders: the hide stage reads them
            # and the machine's own are not the tests' business.
            "XDG_DATA_DIRS": str(self.system),
            "WINSTEAM_HOME": str(self.home),
            "WINSTEAM_CONFIG": str(self.base / "config"),
            "WINSTEAM_GAMES_CONF": str(self.base / "games.conf"),
            "WINSTEAM_STATE": str(self.state),
            "WINSTEAM_CACHE": str(self.base / "cache"),
            "WINSTEAM_STEAM_ROOT": str(self.steam),
            "WINSTEAM_FLATPAK": "0",
            "WINSTEAM_TOOL": "build-1",
            "WINSTEAM_APPID": "7777777",
            "STUB_HANDLER": str(self.handler),
        })
        for key, value in extra.items():
            if value is None:
                environment.pop(key, None)
            else:
                environment[key] = value
        return environment

    def setup(self, *args, **extra):
        return subprocess.run(
            ["sh", str(self.home / "winsteam-setup.sh"), *args],
            capture_output=True, text=True, timeout=60,
            env=self.environment(**extra))

    def handled_by(self, name):
        self.handler.write_text(name + "\n")

    def handler_line(self, result):
        # The verification's table line, not what the handler stage said.
        lines = [line for line in result.stdout.splitlines()
                 if re.match(r"  steam:// handler {3,}\S", line)]
        self.assertEqual(len(lines), 1, result.stdout)
        return lines[0]


class ProgressLineTests(SetupStagesTestCase):
    RUNS = {
        "nothing said": ([], 10),
        "the wizard's defaults": (WIZARD_DEFAULTS, 12),
        "everything the wizard offers": (EVERYTHING, 18),
        "no stage at all": (NO_STAGE, 3),
        "the library stage alone, as the wizard runs it after sign-in":
            (["--library"] + [a for a in NO_STAGE if a != "--no-library"], 4),
    }

    def steps(self, result):
        found = re.findall(r"^@@STEP (\d+) (\d+) (.*)$", result.stdout, re.M)
        return [(int(n), int(total), title) for n, total, title in found]

    def test_the_steps_count_up_to_the_total_they_announce(self):
        for name, (args, expected) in self.RUNS.items():
            with self.subTest(run=name):
                result = self.setup("run", *args)
                steps = self.steps(result)

                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertEqual([n for n, _total, _title in steps],
                                 list(range(1, len(steps) + 1)))
                self.assertEqual({total for _n, total, _title in steps},
                                 {len(steps)})
                self.assertEqual(len(steps), expected,
                                 [title for _n, _total, title in steps])
                self.assertEqual(steps[-1][2], "Verifying")

    def test_the_runtime_and_the_client_branch_are_steps_that_are_counted(self):
        # The two the total left out.
        titles = [title for _n, _total, title
                  in self.steps(self.setup("run", *WIZARD_DEFAULTS))]

        self.assertIn("Installing the Steam Linux Runtime", titles)
        self.assertIn("Selecting the client branch", titles)

    def test_the_bar_never_goes_back(self):
        for name, (args, _expected) in self.RUNS.items():
            with self.subTest(run=name):
                result = self.setup("run", *args)
                shown = [int(p) for p
                         in re.findall(r"^@@PCT (\d+)$", result.stdout, re.M)]

                self.assertEqual(shown, sorted(shown))
                self.assertEqual((shown[0], shown[-1]), (0, 100))


class LibraryStageTests(SetupStagesTestCase):
    def test_a_library_helper_without_its_exec_bit_still_registers(self):
        # Run by its exec bit, a 644 copy failed with "permission denied"
        # and the library was left out of the client's list.
        self.assertFalse(os.access(self.home / "winsteam_library.py", os.X_OK))

        result = self.setup("run", "--library",
                            *[a for a in NO_STAGE if a != "--no-library"])

        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("  registered D:\\steam\n", result.stdout)
        self.assertNotIn("could not register", result.stdout)
        self.assertEqual(self.registered.read_text(), "add D:\\steam\n")


class VerificationTests(SetupStagesTestCase):
    def test_a_run_that_left_the_links_alone_passes_with_another_handler(self):
        self.handled_by("steam.desktop")

        result = self.setup("run", *WIZARD_DEFAULTS)

        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("@@DONE ok setup complete", result.stdout)
        self.assertNotIn("@@DONE fail", result.stdout)
        self.assertIn("steam.desktop (not WinSteam, left as it is)",
                      self.handler_line(result))
        self.assertEqual(self.handler.read_text(), "steam.desktop\n")

    def test_a_run_that_said_nothing_about_the_links_passes_too(self):
        self.handled_by("steam.desktop")

        result = self.setup("run")

        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("left as it is", self.handler_line(result))

    def test_no_handler_at_all_is_said_and_is_no_failure(self):
        result = self.setup("run", *WIZARD_DEFAULTS)

        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("none (not WinSteam, left as it is)",
                      self.handler_line(result))

    def test_winsteam_as_the_handler_reads_ok(self):
        self.handled_by("winsteam-url-handler.desktop")

        result = self.setup("run", *WIZARD_DEFAULTS)

        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertTrue(self.handler_line(result).rstrip().endswith(" OK"))

    def test_taking_the_links_over_is_checked_and_passes(self):
        self.handled_by("steam.desktop")

        result = self.setup("run", "--mime")

        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.handler.read_text(),
                         "winsteam-url-handler.desktop\n")
        self.assertTrue(self.handler_line(result).rstrip().endswith(" OK"))

    def test_a_take_over_that_did_not_happen_fails_the_run(self):
        self.handled_by("steam.desktop")

        result = self.setup("run", "--mime", STUB_MIME_SETS="0")

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("@@DONE fail verification failed", result.stdout)
        self.assertNotIn("@@DONE ok", result.stdout)
        self.assertIn("steam.desktop (WinSteam was asked for)",
                      self.handler_line(result))

    def test_a_take_over_with_no_handler_afterwards_fails_the_run(self):
        result = self.setup("run", "--mime", STUB_MIME_SETS="0")

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("none (WinSteam was asked for)",
                      self.handler_line(result))

    def test_verify_on_its_own_reports_the_handler_and_passes(self):
        self.handled_by("steam.desktop")

        result = self.setup("verify")

        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("left as it is", self.handler_line(result))

    def test_what_is_really_missing_still_fails(self):
        self.handled_by("winsteam-url-handler.desktop")
        (self.client / "Steam.exe").unlink()

        result = self.setup("verify")

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertRegex(result.stdout, r"Windows Steam client\s+MISSING")


class HideEntriesTests(SetupStagesTestCase):
    ARGS = ["run", *NO_STAGE, "--replace-entries"]

    def setUp(self):
        super().setUp()
        self.entries = {
            "steam.desktop": entry("/usr/bin/steam %U"),
            "Half-Life.desktop": entry("steam steam://rungameid/70"),
            "flatpak-steam.desktop": entry(
                "/usr/bin/flatpak run --branch=stable --command=/app/bin/steam "
                "com.valvesoftware.Steam"),
            "notes.desktop": entry(
                "kate %U", "Comment=about steam and steam://rungameid/70\n"),
            "wine/Programs/Steam/Steam.desktop": entry(WINE_STEAM),
            "wine/Programs/7-Zip/7-Zip File Manager.desktop": entry(WINE_OTHER),
            "wine/Programs/tools/steamcmd.desktop": entry(WINE_STEAMCMD),
            "winsteam-launcher.desktop": entry(
                "python3 /opt/winsteam/winsteam_launcher.py"),
            "winsteam-70.desktop": entry(
                "/opt/winsteam/winsteam-game.sh 70",
                "X-WinSteam-Generated=true\n"),
            # WinSteam kept inside the Steam Flatpak's own folder: the path
            # alone reads like an entry that starts the Linux client.
            "winsteam-440.desktop": entry(
                "/home/u/.var/app/com.valvesoftware.Steam/winsteam/"
                "winsteam-game.sh 440", "X-WinSteam-Generated=true\n"),
        }
        for rel, text in self.entries.items():
            path = self.apps / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    LINUX = ("steam.desktop", "Half-Life.desktop", "flatpak-steam.desktop")
    WINE = ("wine/Programs/Steam/Steam.desktop",)
    LEFT = ("notes.desktop", "wine/Programs/7-Zip/7-Zip File Manager.desktop",
            "wine/Programs/tools/steamcmd.desktop",
            "winsteam-launcher.desktop", "winsteam-70.desktop",
            "winsteam-440.desktop")

    def hidden_lines(self, rel):
        return (self.apps / rel).read_text().splitlines().count("Hidden=true")

    def backups(self):
        return sorted(self.state.glob("desktop-backup-*"))

    def test_entries_that_start_linux_steam_are_hidden(self):
        result = self.setup(*self.ARGS)

        self.assertEqual(result.returncode, 0, result.stdout)
        for rel in self.LINUX:
            with self.subTest(entry=rel):
                self.assertEqual(self.hidden_lines(rel), 1)
                # In the [Desktop Entry] group, right under its header: at
                # the end of the file it was in the last group.
                self.assertEqual(
                    (self.apps / rel).read_text(),
                    self.entries[rel].replace(
                        "[Desktop Entry]\n", "[Desktop Entry]\nHidden=true\n"))

    def test_the_entry_wine_made_for_another_windows_steam_is_hidden(self):
        result = self.setup(*self.ARGS)

        self.assertEqual(self.hidden_lines(self.WINE[0]), 1)
        self.assertIn("hid 4 Steam entries", result.stdout)
        self.assertIn("1 of them start a Windows Steam installed in another "
                      "Wine prefix", result.stdout)

    def test_everything_else_is_left_byte_for_byte(self):
        self.setup(*self.ARGS)

        for rel in self.LEFT:
            with self.subTest(entry=rel):
                self.assertEqual((self.apps / rel).read_text(),
                                 self.entries[rel])

    def test_the_originals_are_kept_under_the_path_they_had(self):
        self.setup(*self.ARGS)

        (backup,) = self.backups()
        kept = sorted(str(p.relative_to(backup))
                      for p in backup.rglob("*") if p.is_file())
        self.assertEqual(kept, sorted(self.LINUX + self.WINE))
        for rel in self.LINUX + self.WINE:
            self.assertEqual((backup / rel).read_text(), self.entries[rel])

    def test_a_second_run_hides_nothing_a_second_time(self):
        self.setup(*self.ARGS)
        after_first = {rel: (self.apps / rel).read_text()
                       for rel in self.entries}

        result = self.setup(*self.ARGS)

        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual({rel: (self.apps / rel).read_text()
                          for rel in self.entries}, after_first)
        self.assertIn("hid no Steam entries", result.stdout)
        self.assertIn("4 were hidden already", result.stdout)
        # No backup holds a file that was hidden when it was copied.
        for backup in self.backups():
            for path in backup.rglob("*.desktop"):
                self.assertNotIn("Hidden=true", path.read_text())

    def test_a_run_that_hides_nothing_leaves_no_empty_backup(self):
        for rel in self.LINUX + self.WINE:
            (self.apps / rel).unlink()

        result = self.setup(*self.ARGS)

        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.backups(), [])
        self.assertIn("hid no Steam entries", result.stdout)

    def test_an_entry_already_carrying_the_line_six_times_is_not_given_a_seventh(self):
        # As found in a real applications folder after six runs.
        text = entry("steam steam://rungameid/714010") + "Hidden=true\n" * 6
        (self.apps / "Aimlabs.desktop").write_text(text)

        result = self.setup(*self.ARGS)

        self.assertEqual((self.apps / "Aimlabs.desktop").read_text(), text)
        self.assertIn("1 were hidden already", result.stdout)

    def test_two_entries_of_one_name_in_two_folders_are_both_given_back(self):
        other = self.apps / "wine" / "Programs" / "Steam (old)" / "Steam.desktop"
        other.parent.mkdir(parents=True)
        other.write_text(entry(WINE_STEAM, "Comment=the old one\n"))

        self.setup(*self.ARGS)

        (backup,) = self.backups()
        self.assertEqual(
            (backup / "wine/Programs/Steam (old)/Steam.desktop").read_text(),
            entry(WINE_STEAM, "Comment=the old one\n"))
        self.assertEqual(
            (backup / "wine/Programs/Steam/Steam.desktop").read_text(),
            self.entries["wine/Programs/Steam/Steam.desktop"])


FLATPAK_STEAM = (
    "[Desktop Entry]\nName=Steam\nType=Application\n"
    "Exec=/usr/bin/flatpak run --branch=stable --arch=x86_64 "
    "--command=/app/bin/steam --file-forwarding com.valvesoftware.Steam @@u %U @@\n"
    "Actions=Store;\n\n[Desktop Action Store]\nName=Store\n"
    "Exec=/usr/bin/flatpak run --command=/app/bin/steam com.valvesoftware.Steam "
    "steam://store\n")


class HideEntryGroupTests(SetupStagesTestCase):
    """Only the [Desktop Entry] group counts, for what an entry starts and
    for where Hidden=true goes."""

    ARGS = ["run", *NO_STAGE, "--replace-entries"]

    def test_an_entry_with_actions_is_hidden_in_its_main_group(self):
        path = self.apps / "com.valvesoftware.Steam.desktop"
        path.parent.mkdir(parents=True)
        path.write_text(FLATPAK_STEAM)

        result = self.setup(*self.ARGS)

        self.assertEqual(result.returncode, 0, result.stdout)
        text = path.read_text()
        main = text.split("[Desktop Action")[0]
        self.assertIn("Hidden=true", main.splitlines())
        self.assertEqual(text.count("Hidden=true"), 1)

    def test_a_line_left_in_an_action_group_does_not_count_as_hidden(self):
        # What the old code left behind: the line six times, under the last
        # action, and the entry still in the menu.
        path = self.apps / "com.valvesoftware.Steam.desktop"
        path.parent.mkdir(parents=True)
        path.write_text(FLATPAK_STEAM + "Hidden=true\n" * 6)

        result = self.setup(*self.ARGS)

        main = path.read_text().split("[Desktop Action")[0]
        self.assertIn("Hidden=true", main.splitlines())
        self.assertIn("hid 1 Steam entries", result.stdout)
        self.assertNotIn("were hidden already", result.stdout)

    def test_an_entry_whose_action_starts_steam_is_not_a_steam_entry(self):
        # The user's own "Steam (Windows)" entry has a "Native Linux Steam"
        # action: its main Exec is WinSteam's wrapper.
        text = ("[Desktop Entry]\nType=Application\nName=Steam (Windows)\n"
                "Exec=/home/u/WinSteam/run-winsteam-safe.sh\n"
                "Actions=NativeLinux;\n\n[Desktop Action NativeLinux]\n"
                "Name=Native Linux Steam (flatpak)\n"
                "Exec=/usr/bin/flatpak run --command=/app/bin/steam "
                "com.valvesoftware.Steam\n")
        path = self.apps / "com.valvesoftware.Steam.desktop"
        path.parent.mkdir(parents=True)
        path.write_text(text)

        result = self.setup(*self.ARGS)

        self.assertEqual(path.read_text(), text)
        self.assertIn("hid no Steam entries", result.stdout)

    def test_hiding_keeps_the_files_mode(self):
        path = self.apps / "wine" / "Programs" / "Steam" / "Steam.desktop"
        path.parent.mkdir(parents=True)
        path.write_text(entry(WINE_STEAM))
        path.chmod(0o755)

        self.setup(*self.ARGS)

        self.assertEqual(path.stat().st_mode & 0o777, 0o755)
        self.assertIn("Hidden=true", path.read_text())


class SystemEntryTests(SetupStagesTestCase):
    """An entry outside the user's folder (a package's, a system-wide
    Flatpak's) is hidden by a file of its name in the user's folder."""

    ARGS = ["run", *NO_STAGE, "--replace-entries"]

    def system_entry(self, rel, text, share=None):
        path = (share or self.system) / "applications" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def made_list(self):
        (backup,) = sorted(self.state.glob("desktop-backup-*"))
        return (backup / "made-by-winsteam.txt").read_text().splitlines()

    def test_the_linux_clients_system_entry_is_hidden_from_the_users_folder(self):
        original = self.system_entry("com.valvesoftware.Steam.desktop",
                                     FLATPAK_STEAM)

        result = self.setup(*self.ARGS)

        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(original.read_text(), FLATPAK_STEAM)
        made = self.apps / "com.valvesoftware.Steam.desktop"
        lines = made.read_text().splitlines()
        self.assertEqual(lines[lines.index("[Desktop Entry]"):],
                         ["[Desktop Entry]", "Type=Application",
                          "Name=Steam", "Hidden=true"])
        self.assertEqual(self.made_list(), [str(made)])
        self.assertIn("hid 1 Steam entries", result.stdout)
        self.assertIn("1 of them are system entries", result.stdout)
        self.assertIn("delete that file", result.stdout)
        self.assertNotIn("restore the .desktop files", result.stdout)

    def test_an_entry_under_a_sub_folder_keeps_its_name(self):
        self.system_entry("wine/Programs/Steam/Steam.desktop", entry(WINE_STEAM))

        result = self.setup(*self.ARGS)

        self.assertIn("Hidden=true", (self.apps / "wine/Programs/Steam/"
                                      "Steam.desktop").read_text())
        self.assertIn("1 of them start a Windows Steam", result.stdout)

    def test_a_name_the_users_folder_has_is_left_to_that_file(self):
        self.system_entry("steam.desktop", entry("/usr/bin/steam %U"))
        mine = self.apps / "steam.desktop"
        mine.parent.mkdir(parents=True)
        mine.write_text(entry("kate %U"))

        self.setup(*self.ARGS)

        self.assertEqual(mine.read_text(), entry("kate %U"))

    def test_other_system_entries_are_left_alone(self):
        self.system_entry("org.kde.kate.desktop", entry("kate %U"))

        result = self.setup(*self.ARGS)

        self.assertFalse((self.apps / "org.kde.kate.desktop").exists())
        self.assertIn("hid no Steam entries", result.stdout)

    def test_the_first_folder_with_a_name_decides_it(self):
        first = self.base / "share-first"
        self.system_entry("steam.desktop", entry("kate %U"), share=first)
        self.system_entry("steam.desktop", entry("/usr/bin/steam %U"))

        self.setup(*self.ARGS,
                   XDG_DATA_DIRS=f"{first}:{self.system}")

        self.assertFalse((self.apps / "steam.desktop").exists())

    def test_every_system_folder_is_looked_through(self):
        later = self.base / "share-later"
        self.system_entry("steam.desktop", entry("/usr/bin/steam %U"),
                          share=later)

        self.setup(*self.ARGS, XDG_DATA_DIRS=f"{self.system}:{later}")

        self.assertIn("Hidden=true", (self.apps / "steam.desktop").read_text())

    def test_a_second_run_makes_nothing_more(self):
        self.system_entry("steam.desktop", entry("/usr/bin/steam %U"))
        self.setup(*self.ARGS)
        made = (self.apps / "steam.desktop").read_text()

        result = self.setup(*self.ARGS)

        self.assertEqual((self.apps / "steam.desktop").read_text(), made)
        self.assertIn("hid no Steam entries", result.stdout)

    def test_deleting_the_file_is_the_undo(self):
        original = self.system_entry("steam.desktop", entry("/usr/bin/steam %U"))
        self.setup(*self.ARGS)

        for listed in self.made_list():
            Path(listed).unlink()

        self.assertEqual(list(self.apps.rglob("steam.desktop")), [])
        self.assertEqual(original.read_text(), entry("/usr/bin/steam %U"))


HANDLER_STUB = r"""
# A desktop's answer: the default written for
# a scheme, else WinSteam's entry when the user's folder has it claiming the
# scheme, else the system's handler ($STUB_SYSTEM_HANDLER).
s=${3#x-scheme-handler/}
case "$1" in
query)
    v=$(sed -n "s/^$s=//p" "$STUB_MIMEAPPS" 2>/dev/null)
    if [ -n "$v" ]; then echo "$v"
    elif grep -q "x-scheme-handler/$s;" \
            "$XDG_DATA_HOME/applications/winsteam-url-handler.desktop" 2>/dev/null; then
        echo winsteam-url-handler.desktop
    elif [ -n "${STUB_SYSTEM_HANDLER:-}" ]; then echo "$STUB_SYSTEM_HANDLER"
    fi ;;
default)
    [ "${STUB_MIME_SETS:-1}" = 1 ] || exit 0
    { grep -v "^$s=" "$STUB_MIMEAPPS" 2>/dev/null; echo "$s=$2"; } > "$STUB_MIMEAPPS.new"
    mv "$STUB_MIMEAPPS.new" "$STUB_MIMEAPPS" ;;
esac
exit 0"""


class HandlerKeptTests(SetupStagesTestCase):
    """A run not asked to take steam:// links over leaves them with the
    handler that answered before WinSteam's entry was written."""

    DESKTOP_ONLY = ["run", *[a for a in NO_STAGE if a != "--no-desktop"]]

    def setUp(self):
        super().setUp()
        self.mimeapps = self.base / "mimeapps"
        self.script(self.bin / "xdg-mime", HANDLER_STUB)

    def run_setup(self, *args, **extra):
        extra.setdefault("STUB_SYSTEM_HANDLER", "steam.desktop")
        return self.setup(*self.DESKTOP_ONLY, *args,
                          STUB_MIMEAPPS=str(self.mimeapps), **extra)

    def answer(self, scheme, **extra):
        return subprocess.run(
            ["xdg-mime", "query", "default", f"x-scheme-handler/{scheme}"],
            capture_output=True, text=True,
            env=self.environment(STUB_MIMEAPPS=str(self.mimeapps),
                                 STUB_SYSTEM_HANDLER="steam.desktop",
                                 **extra)).stdout.strip()

    def test_unticked_the_links_stay_with_the_handler_from_before(self):
        result = self.run_setup("--no-mime")

        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.answer("steam"), "steam.desktop")
        self.assertEqual(self.answer("steamlink"), "steam.desktop")
        self.assertIn("steam:// links left with steam.desktop (written down",
                      result.stdout)
        self.assertIn("steamlink:// links left with steam.desktop",
                      result.stdout)

    def test_saying_nothing_about_the_links_keeps_them_too(self):
        result = self.run_setup()

        self.assertEqual(self.answer("steam"), "steam.desktop")
        self.assertIn("neither --mime nor --no-mime", result.stdout)

    def test_the_entry_still_claims_the_links(self):
        # So that taking them over later is one `xdg-mime default`.
        self.run_setup("--no-mime")

        text = (self.apps / "winsteam-url-handler.desktop").read_text()
        self.assertIn("MimeType=x-scheme-handler/steam;x-scheme-handler/steamlink;",
                      text)

    def test_with_no_handler_before_nothing_is_written_and_it_is_said(self):
        result = self.run_setup("--no-mime", STUB_SYSTEM_HANDLER="")

        self.assertFalse(self.mimeapps.exists())
        self.assertIn("no handler was set before, so WinSteam's entry answers",
                      result.stdout)

    def test_ticked_the_links_go_to_winsteam(self):
        result = self.run_setup("--mime")

        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.answer("steam"), "winsteam-url-handler.desktop")

    def test_winsteam_from_an_earlier_run_is_left_as_it_is(self):
        self.mimeapps.write_text("steam=winsteam-url-handler.desktop\n"
                                 "steamlink=winsteam-url-handler.desktop\n")

        result = self.run_setup("--no-mime")

        self.assertEqual(self.mimeapps.read_text(),
                         "steam=winsteam-url-handler.desktop\n"
                         "steamlink=winsteam-url-handler.desktop\n")
        self.assertIn("WinSteam answered them before this run already",
                      result.stdout)

    def test_a_default_that_did_not_take_is_a_warning(self):
        result = self.run_setup("--no-mime", STUB_MIME_SETS="0")

        self.assertIn("WARNING: steam:// links: steam.desktop could not be "
                      "written down as the default", result.stdout)


class PreflightWordsTests(SetupStagesTestCase):
    """What is missing reaches the wizard's log and the line under its bar
    in words, not as the names of the checks."""

    def test_no_steam_installation_is_said_in_words(self):
        result = self.setup("run", WINSTEAM_STEAM_ROOT="")

        self.assertEqual(result.returncode, 1, result.stdout)
        last = [l for l in result.stdout.splitlines() if l.startswith("@@DONE")][-1]
        self.assertEqual(
            last, "@@DONE fail missing: a Steam installation (none was found; "
                  "WINSTEAM_STEAM_ROOT names one)")
        self.assertNotIn("steam-library", result.stdout)
        self.assertNotIn("dependencies missing", result.stdout)

    def test_a_missing_flatpak_app_is_named_as_the_steam_flatpak(self):
        self.script(self.bin / "flatpak", "exit 1")

        result = self.setup("run", WINSTEAM_FLATPAK="1")

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("@@DONE fail missing: the Steam Flatpak "
                      "(com.valvesoftware.Steam is not installed)",
                      result.stdout)
        self.assertNotIn("flatpak:com.valvesoftware.Steam", result.stdout)

    def test_two_missing_things_are_both_named(self):
        self.script(self.bin / "flatpak", "exit 1")

        result = self.setup("run", WINSTEAM_FLATPAK="1", WINSTEAM_STEAM_ROOT="")

        last = [l for l in result.stdout.splitlines() if l.startswith("@@DONE")][-1]
        self.assertIn("a Steam installation", last)
        self.assertIn("; the Steam Flatpak", last)


class EntryFolderTests(SetupStagesTestCase):
    """gen-game-shortcuts.sh, the real one, and the folder it writes to."""

    def setUp(self):
        super().setUp()
        for appid, name in (("70", "Half-Life"),
                            ("228980", "Steamworks Common Redistributables")):
            (self.steam / "steamapps" / f"appmanifest_{appid}.acf").write_text(
                f'"AppState"\n{{\n\t"appid"\t\t"{appid}"\n\t"name"\t\t"{name}"\n}}\n')

    def generate(self, **extra):
        return subprocess.run(
            ["sh", str(self.home / "gen-game-shortcuts.sh")],
            capture_output=True, text=True, timeout=60,
            env=self.environment(**extra))

    def manifest(self, steamapps, appid, name):
        steamapps.mkdir(parents=True, exist_ok=True)
        (steamapps / f"appmanifest_{appid}.acf").write_text(
            f'"AppState"\n{{\n\t"appid"\t\t"{appid}"\n\t"name"\t\t"{name}"\n}}\n')

    def test_an_entry_names_the_games_file_by_its_name(self):
        result = self.generate()

        self.assertEqual(result.returncode, 0, result.stderr)
        entry = (self.apps / "winsteam-70.desktop").read_text()
        comment = [line for line in entry.splitlines()
                   if line.startswith("Comment=")]
        self.assertEqual(len(comment), 1, entry)
        self.assertIn("games.conf", comment[0])
        self.assertNotIn("winsteam-games.conf", comment[0])

    def test_every_library_the_launcher_lists_gets_entries(self):
        # The launcher lists games from the detected install, the folders
        # added in Settings and the prefix's own library. Only the first got
        # entries: 60 for 69 listed games on the machine this was seen on.
        # Both other paths have a space in them, as the prefix's always has.
        added = self.base / "more games" / "SteamLibrary"
        self.manifest(self.client / "steamapps", "38400", "Fallout")
        self.manifest(added / "steamapps", "620", "Portal 2")

        result = self.generate(WINSTEAM_LIBRARIES=str(added))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(p.name for p in self.apps.iterdir()),
                         ["winsteam-38400.desktop", "winsteam-620.desktop",
                          "winsteam-70.desktop"])
        self.assertIn("entries created: 3", result.stdout)
        self.assertIn("skipped (runtimes/redistributables): 1", result.stdout)
        self.assertIn(
            "Name=Fallout\n",
            (self.apps / "winsteam-38400.desktop").read_text())

    def test_a_game_in_two_libraries_gets_one_entry(self):
        self.manifest(self.client / "steamapps", "70", "Half-Life")
        self.manifest(self.client / "steamapps", "228980",
                      "Steamworks Common Redistributables")

        result = self.generate()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(p.name for p in self.apps.iterdir()),
                         ["winsteam-70.desktop"])
        self.assertIn("entries created: 1", result.stdout)
        self.assertIn("skipped (runtimes/redistributables): 1", result.stdout)

    def test_a_dry_run_names_the_other_libraries_games_and_writes_nothing(self):
        self.manifest(self.client / "steamapps", "38400", "Fallout")

        result = self.generate(DRY_RUN="1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("would write 38400", result.stdout)
        self.assertIn("entries that would be created: 2", result.stdout)
        self.assertEqual(list(self.apps.iterdir()), [])

    def test_the_entries_go_where_xdg_data_home_says(self):
        result = self.generate()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(p.name for p in self.apps.iterdir()),
                         ["winsteam-70.desktop"])
        self.assertFalse((self.user / ".local").exists())

    def test_without_the_variable_they_go_under_the_home_folder(self):
        result = self.generate(XDG_DATA_HOME=None)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.user / ".local" / "share" / "applications"
                         / "winsteam-70.desktop").is_file())
        self.assertFalse(self.apps.exists())

    def test_cleaning_looks_in_the_same_folder(self):
        self.generate()

        result = self.generate(CLEAN="1")

        self.assertIn("removed 1 generated entries", result.stdout)
        self.assertEqual(list(self.apps.iterdir()), [])

    # Regenerating removes the generated entries of games that are gone.
    def generated(self, appid, name, with_id=True):
        self.apps.mkdir(parents=True, exist_ok=True)
        path = self.apps / f"winsteam-{appid}.desktop"
        path.write_text(
            f"[Desktop Entry]\nType=Application\nName={name}\n"
            f"Exec={self.home}/winsteam-game.sh {appid}\n"
            "X-WinSteam-Generated=true\n"
            + (f"X-WinSteam-AppID={appid}\n" if with_id else ""))
        return path

    def test_entries_of_games_no_library_has_are_removed_and_counted(self):
        added = self.base / "more games" / "SteamLibrary"
        self.manifest(added / "steamapps", "620", "Portal 2")
        gone = self.generated("400", "Portal")
        old_style = self.generated("500", "Left 4 Dead", with_id=False)
        kept = self.generated("620", "Portal 2")
        hand_made = self.apps / "winsteam-777.desktop"
        hand_made.write_text("[Desktop Entry]\nType=Application\nName=Mine\n"
                             "Exec=/bin/true\n")
        others = self.apps / "winsteam-launcher.desktop"
        others.write_text("[Desktop Entry]\nType=Application\nName=WinSteam\n"
                          "Exec=/bin/true\nX-WinSteam-Generated=true\n")

        result = self.generate(WINSTEAM_LIBRARIES=str(added), PRUNE="1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(gone.exists())
        self.assertFalse(old_style.exists())
        self.assertTrue(kept.exists())
        self.assertTrue(hand_made.exists())
        self.assertTrue(others.exists())
        self.assertEqual(sorted(p.name for p in self.apps.iterdir()), [
            "winsteam-620.desktop", "winsteam-70.desktop",
            "winsteam-777.desktop", "winsteam-launcher.desktop"])
        self.assertIn("entries removed (games no longer in any library): 2",
                      result.stdout)

    def test_a_runtime_still_installed_is_not_gone(self):
        # In a library, though no entry is made for it.
        kept = self.generated("228980", "Steamworks Common Redistributables")

        result = self.generate(PRUNE="1")

        self.assertTrue(kept.exists())
        self.assertIn("entries removed (games no longer in any library): 0",
                      result.stdout)

    def test_a_dry_run_names_what_it_would_remove_and_removes_nothing(self):
        gone = self.generated("400", "Portal")

        result = self.generate(DRY_RUN="1", PRUNE="1")

        self.assertTrue(gone.exists())
        self.assertIn("would remove 400", result.stdout)
        self.assertIn("Portal", result.stdout)
        self.assertIn("entries that would be removed (games no longer in "
                      "any library): 1", result.stdout)

    def test_nothing_is_removed_while_a_library_cannot_be_read(self):
        # A library folder on a drive that is not mounted has no steamapps:
        # its games would look gone.
        missing = self.base / "unmounted" / "SteamLibrary"
        gone = self.generated("400", "Portal")

        result = self.generate(WINSTEAM_LIBRARIES=str(missing), PRUNE="1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(gone.exists())
        self.assertIn("none removed, because a library cannot be read: "
                      f"{missing}", result.stdout)
        self.assertTrue((self.apps / "winsteam-70.desktop").exists())

    def test_without_prune_it_only_adds_as_setup_runs_it(self):
        gone = self.generated("400", "Portal")

        result = self.generate()

        self.assertTrue(gone.exists())
        self.assertNotIn("removed", result.stdout)
        self.assertTrue((self.apps / "winsteam-70.desktop").exists())

    def test_setup_hides_and_generates_in_one_folder(self):
        # Hiding the Linux client's entries writes the per-game ones in their
        # place. Both have to mean the same folder.
        self.apps.mkdir(parents=True)
        (self.apps / "Half-Life.desktop").write_text(
            entry("steam steam://rungameid/70"))

        result = self.setup("run", *NO_STAGE, "--replace-entries")

        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("Hidden=true",
                      (self.apps / "Half-Life.desktop").read_text())
        self.assertTrue((self.apps / "winsteam-70.desktop").is_file())
        self.assertFalse((self.user / ".local").exists())


class HandlerEntryHideTests(SetupStagesTestCase):
    """With the links not taken, the entry they stay with is taken out
    of the menu with NoDisplay=true, which leaves it an application that
    opens them; Hidden=true made it not exist."""

    ARGS = ["run", *NO_STAGE, "--replace-entries"]

    def setUp(self):
        super().setUp()
        self.write("steam.desktop", entry("/usr/bin/steam %U",
                                          "NoDisplay=false\n"
                                          "MimeType=x-scheme-handler/steam;\n"))
        self.write("Half-Life.desktop", entry("steam steam://rungameid/70"))

    def write(self, rel, text, share=None):
        path = (share or self.data) / "applications" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def text(self, rel):
        return (self.apps / rel).read_text()

    def test_the_entry_the_links_stay_with_leaves_the_menu_only(self):
        self.handled_by("steam.desktop")
        result = self.setup(*self.ARGS, "--no-mime")
        self.assertEqual(result.returncode, 0, result.stdout)
        lines = self.text("steam.desktop").splitlines()
        self.assertNotIn("Hidden=true", lines)
        self.assertEqual(lines.count("NoDisplay=true"), 1)
        self.assertNotIn("NoDisplay=false", lines)
        self.assertEqual(lines[:2], ["[Desktop Entry]", "NoDisplay=true"])
        self.assertIn("MimeType=x-scheme-handler/steam;", lines)
        self.assertIn("Hidden=true", self.text("Half-Life.desktop").splitlines())
        self.assertIn("1 of them still open steam:// links", result.stdout)
        self.assertEqual(self.handler.read_text(), "steam.desktop\n")

    def test_saying_nothing_about_the_links_keeps_them_too(self):
        self.handled_by("steam.desktop")
        self.setup(*self.ARGS)
        self.assertIn("NoDisplay=true", self.text("steam.desktop").splitlines())
        self.assertNotIn("Hidden=true", self.text("steam.desktop").splitlines())

    def test_links_taken_by_winsteam_hide_it_as_before(self):
        self.handled_by("steam.desktop")
        result = self.setup(*self.ARGS, "--mime")
        self.assertIn("Hidden=true", self.text("steam.desktop").splitlines())
        self.assertNotIn("still open steam:// links", result.stdout)

    def test_an_entry_that_is_not_the_handler_is_hidden(self):
        self.handled_by("org.kde.kate.desktop")
        self.setup(*self.ARGS, "--no-mime")
        self.assertIn("Hidden=true", self.text("steam.desktop").splitlines())
        self.assertNotIn("NoDisplay=true", self.text("steam.desktop").splitlines())

    def test_a_second_run_counts_it_as_done(self):
        self.handled_by("steam.desktop")
        self.setup(*self.ARGS, "--no-mime")
        first = self.text("steam.desktop")
        result = self.setup(*self.ARGS, "--no-mime")
        self.assertEqual(self.text("steam.desktop"), first)
        self.assertIn("2 were hidden already", result.stdout)

    def test_an_entry_in_a_sub_folder_is_named_by_its_desktop_id(self):
        self.write("wine/Programs/Steam/Steam.desktop", entry(WINE_STEAM))
        self.handled_by("wine-Programs-Steam-Steam.desktop")
        self.setup(*self.ARGS, "--no-mime")
        lines = self.text("wine/Programs/Steam/Steam.desktop").splitlines()
        self.assertIn("NoDisplay=true", lines)
        self.assertNotIn("Hidden=true", lines)

    def test_a_system_entry_the_links_stay_with_is_written_whole(self):
        (self.apps / "steam.desktop").unlink()
        system = self.system / "applications" / "steam.desktop"
        system.parent.mkdir(parents=True, exist_ok=True)
        original = entry("/usr/bin/flatpak run com.valvesoftware.Steam %U",
                         "MimeType=x-scheme-handler/steam;\n"
                         "\n[Desktop Action BigPicture]\nName=Big Picture\n"
                         "Exec=steam steam://open/bigpicture\n")
        system.write_text(original)
        self.handled_by("steam.desktop")
        result = self.setup(*self.ARGS, "--no-mime")
        lines = self.text("steam.desktop").splitlines()
        self.assertTrue(lines[0].startswith("# Written by WinSteam setup"))
        self.assertIn("still opens the steam:// links", lines[1])
        self.assertEqual(lines[2:], original.replace(
            "[Desktop Entry]\n", "[Desktop Entry]\nNoDisplay=true\n").splitlines())
        self.assertNotIn("Hidden=true", lines)
        self.assertEqual(system.read_text(), original)
        self.assertIn("1 of them still open steam:// links", result.stdout)
        (backup,) = sorted(self.state.glob("desktop-backup-*"))
        self.assertIn(str(self.apps / "steam.desktop"),
                      (backup / "made-by-winsteam.txt").read_text().splitlines())

    def test_a_system_entry_that_is_not_the_handler_gets_the_short_file(self):
        (self.apps / "steam.desktop").unlink()
        system = self.system / "applications" / "steam.desktop"
        system.parent.mkdir(parents=True, exist_ok=True)
        system.write_text(entry("/usr/bin/steam %U"))
        self.handled_by("winsteam-url-handler.desktop")
        self.setup(*self.ARGS, "--no-mime")
        self.assertIn("Hidden=true", self.text("steam.desktop").splitlines())
        self.assertNotIn("Exec=/usr/bin/steam %U",
                         self.text("steam.desktop").splitlines())


class AdoptedInstallCompatDirTests(SetupStagesTestCase):
    """--migrate-from naming a whole installation moves the derived
    compat folder with it and keeps one the user set."""

    def setUp(self):
        super().setUp()
        self.other = self.base / "other-steam"
        (self.other / "steamapps").mkdir(parents=True)
        # Detection answers "a whole installation" for whatever it is asked.
        (self.home / "winsteam_detect.py").write_text(
            'print(\'{"full_install": true}\')\n')

    def compat_line(self, result):
        lines = [l for l in result.stdout.splitlines() if "compat tools  :" in l]
        self.assertEqual(len(lines), 1, result.stdout)
        return lines[0].split(":", 1)[1].strip()

    def test_the_derived_folder_follows_the_adopted_installation(self):
        result = self.setup("preflight", f"--migrate-from={self.other}")
        self.assertEqual(self.compat_line(result),
                         str(self.other / "compatibilitytools.d"))

    def test_a_folder_the_user_set_is_kept(self):
        mine = self.base / "my-tools"
        result = self.setup("preflight", f"--migrate-from={self.other}",
                            WINSTEAM_COMPAT_DIR=str(mine))
        self.assertEqual(self.compat_line(result), str(mine))

    def test_with_no_steam_found_the_adopted_installation_gives_the_folder(self):
        # Nothing under HOME is a Steam folder, so winsteam-env.sh derived
        # no compat folder at all (test_shell_without_steam).
        result = self.setup("preflight", f"--migrate-from={self.other}",
                            WINSTEAM_STEAM_ROOT=None, WINSTEAM_TOOL=None)
        self.assertEqual(self.compat_line(result),
                         str(self.other / "compatibilitytools.d"))

    def test_with_no_build_the_adopted_installation_names_no_build_folder(self):
        # Not the adopted compat folder itself: the patch check is handed
        # the folder setup settled on.
        seen = self.base / "patch-check-arguments"
        self.script(self.home / "reapply-wineland-patches.sh",
                    f'printf "%s\\n" "$@" > "{seen}"')
        self.setup("verify", f"--migrate-from={self.other}",
                   WINSTEAM_STEAM_ROOT=None, WINSTEAM_TOOL=None)
        self.assertEqual(seen.read_text().splitlines(),
                         ["--check", "--tool-only", ""])


if __name__ == "__main__":
    unittest.main()
