"""Setup's own bookkeeping, from the first progress line to the last check."""

import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests._machines import put_on_path, python_environment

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


def exec_words(path):
    """The words of an entry's Exec line, read by the desktop entry rules."""
    value = re.search(r"^Exec=(.*)$", Path(path).read_text(), re.M).group(1)
    # The line is a string value first: a backslash escapes the character after it.
    value = re.sub(r"\\(.)", r"\1", value)
    words, word, quoted, at = [], None, False, 0
    while at < len(value):
        character = value[at]
        if quoted and character == "\\":
            at += 1
            word += value[at]
        elif character == '"':
            quoted, word = not quoted, word or ""
        elif character == " " and not quoted:
            if word is not None:
                words.append(word)
            word = None
        else:
            word = (word or "") + character
        at += 1
    if word is not None:
        words.append(word)
    return [word.replace("%%", "%") for word in words]


def try_exec(path):
    """What the TryExec lines of an entry's main group name, read as desktop entry strings."""
    lines = Path(path).read_text().split("\n")
    group = []
    for line in lines[lines.index("[Desktop Entry]") + 1:]:
        if line.startswith("["):
            break
        group.append(line)
    escapes = {"s": " ", "n": "\n", "t": "\t", "r": "\r"}
    return [re.sub(r"\\(.)", lambda found: escapes.get(found.group(1), found.group(1)),
                   line[len("TryExec="):])
            for line in group if line.startswith("TryExec=")]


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
        # Mode 644, as setup runs it with python3; it records what it was asked to register.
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
        # `query default TYPE` answers what the file holds; `default ENTRY TYPE` writes it.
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
            # The hide stage reads the system's application folders, so the tests name their own.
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
            "WINSTEAM_BWRAP_ROOT": str(self.base / "no-switch"),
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
        # Run by its exec bit, a 644 copy would fail and leave the library out of the client's list.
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
            # Inside the Steam Flatpak's folder, the path alone reads like a Linux client entry.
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
                # In the [Desktop Entry] group, right under its header.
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
    """Only the [Desktop Entry] group counts for what an entry starts and where Hidden=true goes."""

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
        # Hidden=true under the last action leaves the entry in the menu.
        path = self.apps / "com.valvesoftware.Steam.desktop"
        path.parent.mkdir(parents=True)
        path.write_text(FLATPAK_STEAM + "Hidden=true\n" * 6)

        result = self.setup(*self.ARGS)

        main = path.read_text().split("[Desktop Action")[0]
        self.assertIn("Hidden=true", main.splitlines())
        self.assertIn("hid 1 Steam entries", result.stdout)
        self.assertNotIn("were hidden already", result.stdout)

    def test_an_entry_whose_action_starts_steam_is_not_a_steam_entry(self):
        # A "Steam (Windows)" entry with a "Native Linux Steam" action: its main Exec is WinSteam.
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
    """An entry outside the user's folder is hidden by a file of its name in the user's folder."""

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
# The default written for a scheme, else the WinSteam entry that claims it, else $STUB_SYSTEM_HANDLER.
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
    """A run not asked to take steam:// links over leaves them with the handler they had."""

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


class InstallFolderNameTests(SetupStagesTestCase):
    """Menu entries and game shortcuts start their program wherever the install folder is."""

    DESKTOP_ONLY = ["run", *[a for a in NO_STAGE if a != "--no-desktop"]]

    def install_in(self, name):
        """Move the install to a folder of this name, with the programs the entries start."""
        moved = self.base / name
        shutil.move(str(self.home), str(moved))
        self.home = moved
        for program in ("winsteam-url-handler.sh", "winsteam-game.sh"):
            self.script(self.home / program, "exit 0")
        (self.home / "winsteam_launcher.py").write_text("")
        (self.steam / "steamapps" / "appmanifest_70.acf").write_text(
            '"AppState"\n{\n\t"appid"\t\t"70"\n\t"name"\t\t"Half-Life"\n}\n')

    def entries(self):
        """The Exec words of the handler entry, the launcher entry and one game shortcut."""
        made = self.setup(*self.DESKTOP_ONLY, "--shortcuts")
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        return [exec_words(self.apps / f"winsteam-{name}.desktop")
                for name in ("url-handler", "launcher", "70")]

    def test_in_a_folder_with_a_space_each_entry_starts_a_program_that_exists(self):
        self.install_in("my install")

        handler, launcher, game = self.entries()

        self.assertEqual(handler, [str(self.home / "winsteam-url-handler.sh"), "%u"])
        self.assertEqual(launcher, ["python3", str(self.home / "winsteam_launcher.py")])
        self.assertEqual(game, [str(self.home / "winsteam-game.sh"), "70"])
        for words in (handler, game):
            self.assertTrue(os.access(words[0], os.X_OK), words[0])
        self.assertTrue(Path(launcher[1]).is_file())

    def test_characters_the_entry_rules_reserve_come_through(self):
        self.install_in("o$d `q` 100% \\ \"x\"")

        handler, launcher, game = self.entries()

        self.assertEqual(handler, [str(self.home / "winsteam-url-handler.sh"), "%u"])
        self.assertEqual(launcher[1], str(self.home / "winsteam_launcher.py"))
        self.assertEqual(game, [str(self.home / "winsteam-game.sh"), "70"])

    def test_a_plain_folder_is_written_without_quotes(self):
        self.install_in("plain-install_1.0")

        self.entries()

        for name, line in (("url-handler", f"Exec={self.home}/winsteam-url-handler.sh %u\n"),
                           ("70", f"Exec={self.home}/winsteam-game.sh 70\n")):
            with self.subTest(entry=name):
                self.assertIn(line, (self.apps / f"winsteam-{name}.desktop").read_text())

    @unittest.skipUnless(shutil.which("desktop-file-validate"), "desktop-file-validate is not here")
    def test_the_entries_of_a_folder_with_a_space_are_valid(self):
        self.install_in("my install")
        self.entries()

        for name in ("url-handler", "launcher", "70"):
            with self.subTest(entry=name):
                checked = subprocess.run(
                    ["desktop-file-validate", str(self.apps / f"winsteam-{name}.desktop")],
                    capture_output=True, text=True)
                self.assertEqual((checked.returncode, checked.stdout), (0, ""))


class RemovedInstallTests(SetupStagesTestCase):
    """Each entry names the program of the install it needs, so a desktop hides it once that is gone."""

    PROGRAMS = {"url-handler": "winsteam-url-handler.sh", "launcher": "winsteam_launcher.py",
                "70": "winsteam-game.sh"}

    def install_in(self, name, launcher_mode=0o755):
        """Move the install to a folder of this name, with the programs the entries start."""
        moved = self.base / name
        shutil.move(str(self.home), str(moved))
        self.home = moved
        for program in ("winsteam-url-handler.sh", "winsteam-game.sh"):
            self.script(self.home / program, "exit 0")
        (self.home / "winsteam_launcher.py").write_text("")
        (self.home / "winsteam_launcher.py").chmod(launcher_mode)
        (self.steam / "steamapps" / "appmanifest_70.acf").write_text(
            '"AppState"\n{\n\t"appid"\t\t"70"\n\t"name"\t\t"Half-Life"\n}\n')

    def entries(self):
        """The handler entry, the launcher entry and one game shortcut, as setup writes them."""
        made = self.setup(*InstallFolderNameTests.DESKTOP_ONLY, "--shortcuts")
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        return {name: self.apps / f"winsteam-{name}.desktop" for name in self.PROGRAMS}

    def test_each_entry_names_the_program_it_runs_as_what_must_be_there(self):
        self.install_in("install")

        for name, written in self.entries().items():
            with self.subTest(entry=name):
                self.assertEqual(try_exec(written), [str(self.home / self.PROGRAMS[name])])
                self.assertTrue(os.access(try_exec(written)[0], os.X_OK))

    def test_a_folder_name_is_written_as_a_string_and_not_as_a_command_word(self):
        self.install_in("my install\\1 100% $x")
        doubled = str(self.home).replace("\\", "\\\\")

        for name, written in self.entries().items():
            with self.subTest(entry=name):
                self.assertEqual(try_exec(written), [str(self.home / self.PROGRAMS[name])])
                self.assertIn(f"\nTryExec={doubled}/{self.PROGRAMS[name]}\n", written.read_text())

    def test_a_launcher_that_cannot_be_run_by_itself_stays_in_the_menu(self):
        self.install_in("install", launcher_mode=0o644)

        entries = self.entries()

        self.assertEqual(try_exec(entries["launcher"]), [])
        self.assertEqual(exec_words(entries["launcher"]),
                         ["python3", str(self.home / "winsteam_launcher.py")])
        self.assertEqual(try_exec(entries["url-handler"]),
                         [str(self.home / "winsteam-url-handler.sh")])


class TryExecLineTests(unittest.TestCase):
    """The line by which a desktop tells whether the program of an entry is still installed."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)

    def program(self, folder, mode=0o755):
        (self.base / folder).mkdir(parents=True, exist_ok=True)
        path = self.base / folder / "program"
        path.write_text("#!/bin/sh\n")
        path.chmod(mode)
        return path

    def line(self, path):
        shared = (ROOT / "winsteam-env.sh").read_text()
        function = re.search(r"^winsteam_tryexec_line\(\) \{\n.*?^\}\n", shared, re.M | re.S)
        self.assertIsNotNone(function, "winsteam-env.sh has no winsteam_tryexec_line")
        result = subprocess.run(
            ["sh", "-c", function.group(0) + 'winsteam_tryexec_line "$1"', "_", str(path)],
            capture_output=True, text=True, timeout=30)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        return result.stdout

    def test_a_program_that_can_be_run_is_named(self):
        path = self.program("plain")

        self.assertEqual(self.line(path), f"TryExec={path}\n")

    def test_spaces_quotes_and_percent_signs_stay_and_a_backslash_is_doubled(self):
        path = self.program('a b "c" 100% $d `e`\\f')

        self.assertEqual(self.line(path),
                         f"TryExec={self.base}/a b \"c\" 100% $d `e`\\\\f/program\n")

    def test_a_file_that_cannot_be_run_gets_no_line(self):
        self.assertEqual(self.line(self.program("plain", mode=0o644)), "")

    def test_a_file_that_is_not_there_gets_no_line(self):
        self.assertEqual(self.line(self.base / "nothing" / "program"), "")

    def test_a_path_with_a_line_break_gets_no_line(self):
        self.assertEqual(self.line(self.program("two\nlines")), "")


class PreflightWordsTests(SetupStagesTestCase):
    """What is missing reaches the wizard's log and status line in words, not check names."""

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
        # All three library sources get entries; the two extra paths here have a space in them.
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
        # An unmounted library folder has no steamapps, so its games would look gone.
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
        # Hiding the Linux client's entries writes per-game ones in their place, in the same folder.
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
    """With the links not taken, their entry is hidden with NoDisplay=true and still opens them."""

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


class PreflightToolTests(SetupStagesTestCase):
    """What the preflight names as missing among the programs."""

    def path_without(self, *names):
        """Every program on PATH but the named ones, as links in one folder."""
        directory = self.base / "all-but"
        directory.mkdir()
        for folder in os.environ["PATH"].split(os.pathsep):
            for program in (Path(folder).iterdir() if Path(folder).is_dir() else ()):
                if program.name not in names and not os.path.lexists(directory / program.name):
                    put_on_path(program, directory / program.name)
        return f"{self.bin}{os.pathsep}{directory}"

    def missing(self, result):
        return [line for line in result.stdout.splitlines() if "the command " in line]

    def test_a_python3_of_a_python_environment_is_still_that_one_in_the_folder(self):
        environment = python_environment(self.base / "environment")
        path = f"{environment / 'bin'}{os.pathsep}{os.environ['PATH']}"
        with patch.dict(os.environ, {"PATH": path}):
            folder = self.path_without("patch").split(os.pathsep)[1]
        said = subprocess.run([f"{folder}/python3", "-c", "import sys; print(sys.prefix)"],
                              capture_output=True, text=True, timeout=30)

        self.assertEqual(said.stdout.strip(), str(environment))
        self.assertTrue(Path(folder, "sh").is_symlink())
        self.assertFalse(Path(folder, "patch").exists())

    def test_a_host_without_the_patch_program_lacks_nothing(self):
        result = self.setup("preflight", PATH=self.path_without("patch"))

        self.assertEqual(self.missing(result), [])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_host_without_curl_or_tar_is_told_so(self):
        result = self.setup("preflight", PATH=self.path_without("curl", "tar"))

        self.assertEqual(self.missing(result), ["missing: the command curl; the command tar",
                                                "@@DONE fail missing: the command curl; the command tar"])
        self.assertNotEqual(result.returncode, 0)


class PreflightRootTests(SetupStagesTestCase):
    """What the preflight takes for a Steam installation when no setting names one."""

    def preflight(self):
        result = self.setup("preflight", WINSTEAM_STEAM_ROOT=None,
                            FLATPAK_USER_DIR=str(self.base / "no-flatpak-user"),
                            FLATPAK_SYSTEM_DIR=str(self.base / "no-flatpak-system"))
        return result.stdout + result.stderr

    def test_a_client_that_never_signed_in_is_a_steam_installation(self):
        root = self.user / ".local" / "share" / "Steam"
        (root / "config").mkdir(parents=True)
        (root / "steam.sh").write_text("")

        self.assertNotIn("a Steam installation", self.preflight())

    def test_a_home_without_a_client_is_told_that_one_is_missing(self):
        (self.user / ".local" / "share" / "Steam" / "ubuntu12_32").mkdir(parents=True)

        self.assertIn("a Steam installation (none was found; WINSTEAM_STEAM_ROOT names one)",
                      self.preflight())


class PreflightModuleTests(SetupStagesTestCase):
    """What a copy whose Python lacks pefile is told, by the route the copy came."""

    def setUp(self):
        super().setUp()
        self.python = self.base / "python-without-pefile"
        self.script(self.python, 'case "$2" in "import pefile") exit 1 ;; esac\n'
                    f'exec {shlex.quote(sys.executable)} "$@"')

    def told(self, word, python=None):
        kind = self.home / ".winsteam-install"
        kind.unlink(missing_ok=True)
        if word is not None:
            kind.write_text(word)
        result = self.setup("preflight", WINSTEAM_PYTHON=str(python or self.python))
        return [line for line in result.stdout.splitlines() if line.startswith("missing: ")]

    def test_a_package_copy_is_told_its_distributions_package(self):
        for word, package in (("pacman\n", "python-pefile"), ("rpm\n", "python3-pefile"),
                              ("deb\n", "python3-pefile")):
            with self.subTest(kind=word):
                self.assertEqual(self.told(word),
                                 [f"missing: the Python module pefile (the package {package})"])

    def test_a_copy_that_brings_its_own_python_modules_is_told_to_run_what_brought_them(self):
        self.assertEqual(self.told("installer\n"), [
            "missing: the Python module pefile (run the release's install.sh again, which brings it)"])
        self.assertEqual(self.told("appimage\n"), [
            "missing: the Python module pefile (run the AppImage again, which brings it)"])

    def test_a_copy_with_no_word_is_told_both_ways_and_no_one_distributions_name(self):
        for word in (None, "snap\n"):
            with self.subTest(kind=word):
                self.assertEqual(self.told(word), [
                    "missing: the Python module pefile (pip install pefile, or your "
                    "distribution's package of it)"])

    def test_a_python_that_has_the_module_is_told_nothing(self):
        self.assertEqual(self.told("pacman\n", python=sys.executable), [])


class AdoptedInstallCompatDirTests(SetupStagesTestCase):
    """--migrate-from a whole installation moves the derived compat folder and keeps a set one."""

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
        # Nothing under HOME is a Steam folder, so winsteam-env.sh derives no compat folder.
        result = self.setup("preflight", f"--migrate-from={self.other}",
                            WINSTEAM_STEAM_ROOT=None, WINSTEAM_TOOL=None)
        self.assertEqual(self.compat_line(result),
                         str(self.other / "compatibilitytools.d"))

    def test_with_no_build_the_adopted_installation_names_no_build_folder(self):
        # Not the adopted compat folder itself: the patch check gets the folder setup settled on.
        seen = self.base / "patch-check-arguments"
        self.script(self.home / "reapply-wineland-patches.sh",
                    f'printf "%s\\n" "$@" > "{seen}"')
        self.setup("verify", f"--migrate-from={self.other}",
                   WINSTEAM_STEAM_ROOT=None, WINSTEAM_TOOL=None)
        self.assertEqual(seen.read_text().splitlines(),
                         ["--check", "--tool-only", ""])


if __name__ == "__main__":
    unittest.main()
