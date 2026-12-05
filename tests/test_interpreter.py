"""One Python for every script and helper: how it is chosen, and the refusal of one too old."""

import ast
import importlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import winsteam
from tests import _manifest as manifest

ROOT = Path(__file__).resolve().parents[1]
ENV = (ROOT / "winsteam-env.sh").read_text()

# Answers the version question from the file beside it and records every call.
STAND_IN = """#!/bin/sh
here=$(dirname "$0")
printf '%s\\n' "$0 $*" >> "$CALLS"
case "$1" in
    -c) [ -e "$here/version" ] || exit 1; cat "$here/version" ;;
    *) echo "ran by $0: $*" ;;
esac
"""

SHELLS = [shell for shell in ("sh", "dash", "bash") if shutil.which(shell)]

# The interpreter part alone under the strictest settings a caller may have.
STRICT = 'set -eu; WINSTEAM_ENV_ONLY=python; . "$WINSTEAM_HOME/winsteam-env.sh"; '


class Tree:
    """A folder that holds winsteam-env.sh, with stand-in interpreters around it."""

    def __init__(self, base):
        self.base = Path(base)
        self.home = self.base / "lib dir"
        self.bin = self.base / "bin"
        self.calls = self.base / "calls"
        self.home.mkdir(parents=True)
        self.bin.mkdir()
        shutil.copy(ROOT / "winsteam-env.sh", self.home / "winsteam-env.sh")
        self.system = self.python(self.bin / "python3")

    def python(self, path, version="3.12", mode=0o755):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(STAND_IN)
        path.chmod(mode)
        if version is not None:
            (path.parent / "version").write_text(version + "\n")
        return path

    def shell(self, script, shell="sh", **environment):
        """Run a script that sources the file, in an environment that names nothing of the user's."""
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.base / "home"),
               "WINSTEAM_HOME": str(self.home), "WINSTEAM_CONFIG": str(self.base / "no-config"),
               "WINSTEAM_STEAM_ROOT": str(self.base / "steam"), "CALLS": str(self.calls)}
        env.update(environment)
        return subprocess.run([shell, "-c", script], capture_output=True, text=True, timeout=30,
                              env={k: v for k, v in env.items() if v is not None})

    def chosen(self, **environment):
        result = self.shell('. "$WINSTEAM_HOME/winsteam-env.sh"; printf %s "$WINSTEAM_PYTHON"',
                            **environment)
        return result.stdout

    def asked(self):
        return self.calls.read_text().splitlines() if self.calls.is_file() else []


class TreeCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tree = Tree(Path(directory.name) / "t")


class ResolutionTests(TreeCase):
    def test_with_nothing_else_it_is_the_python3_on_the_path(self):
        self.assertEqual(self.tree.chosen(), "python3")

    def test_a_bundled_interpreter_comes_before_the_systems(self):
        bundled = self.tree.python(self.tree.home / "python/bin/python3")

        self.assertEqual(self.tree.chosen(), str(bundled))

    def test_the_installs_own_environment_comes_before_a_bundled_one(self):
        self.tree.python(self.tree.home / "python/bin/python3")
        own = self.tree.python(self.tree.home / "venv/bin/python3")

        self.assertEqual(self.tree.chosen(), str(own))

    def test_the_environments_value_comes_before_all(self):
        self.tree.python(self.tree.home / "python/bin/python3")
        self.tree.python(self.tree.home / "venv/bin/python3")
        named = self.tree.python(self.tree.base / "named/python3")

        self.assertEqual(self.tree.chosen(WINSTEAM_PYTHON=str(named)), str(named))

    def test_an_empty_value_in_the_environment_counts_as_none(self):
        self.assertEqual(self.tree.chosen(WINSTEAM_PYTHON=""), "python3")

    def test_a_file_that_cannot_be_run_is_passed_over(self):
        self.tree.python(self.tree.home / "venv/bin/python3", mode=0o644)
        bundled = self.tree.python(self.tree.home / "python/bin/python3")

        self.assertEqual(self.tree.chosen(), str(bundled))
        bundled.chmod(0o644)
        self.assertEqual(self.tree.chosen(), "python3")

    def test_what_a_script_starts_inherits_the_choice(self):
        own = self.tree.python(self.tree.home / "venv/bin/python3")

        result = self.tree.shell('. "$WINSTEAM_HOME/winsteam-env.sh"; sh -c \'printf %s "$WINSTEAM_PYTHON"\'')

        self.assertEqual(result.stdout, str(own))

    def test_it_is_settled_before_the_config_file_is_read(self):
        config = self.tree.base / "config"
        config.write_text("WINSTEAM_PYTHON=/from/the/config\n")

        self.assertEqual(self.tree.chosen(WINSTEAM_CONFIG=str(config)), "python3")

    def test_every_shell_here_chooses_the_same(self):
        own = self.tree.python(self.tree.home / "venv/bin/python3")

        for shell in SHELLS:
            with self.subTest(shell):
                result = self.tree.shell(
                    STRICT + 'printf %s "$WINSTEAM_PYTHON"', shell=shell)
                self.assertEqual((result.stdout, result.stderr), (str(own), ""))


class InterpreterOnlyTests(TreeCase):
    SCRIPT = ('WINSTEAM_ENV_ONLY=python; . "$WINSTEAM_HOME/winsteam-env.sh"; '
              'printf "%s|%s|%s|%s" "$WINSTEAM_PYTHON" "${WINSTEAM_STATE-unset}" '
              '"${WINSTEAM_ENV_ONLY-unset}" "$(env | grep -c "^WINSTEAM_")"')

    def test_a_caller_that_asks_for_the_interpreter_gets_it_and_nothing_else(self):
        for shell in SHELLS:
            with self.subTest(shell):
                result = self.tree.shell(self.SCRIPT, shell=shell, WINSTEAM_CONFIG=None,
                                         WINSTEAM_STEAM_ROOT=None)
                # Exported: the folder, the interpreter, and the one that passed the check.
                self.assertEqual((result.stdout, result.stderr), ("python3|unset|unset|3", ""))

    def test_the_interpreter_is_still_checked_for_such_a_caller(self):
        (self.tree.bin / "version").write_text("3.9\n")

        result = self.tree.shell(self.SCRIPT)

        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertIn("WinSteam needs Python 3.10 or newer", result.stderr)

    def test_any_other_caller_gets_the_whole_file(self):
        result = self.tree.shell('WINSTEAM_ENV_ONLY=other; . "$WINSTEAM_HOME/winsteam-env.sh"; '
                                 'printf "%s|%s" "${WINSTEAM_STATE:+set}" "$WINSTEAM_ENV_ONLY"')

        self.assertEqual(result.stdout, "set|other")


class ShellRefusalTests(TreeCase):
    SCRIPT = '. "$WINSTEAM_HOME/winsteam-env.sh"; echo went on'

    def test_an_interpreter_older_than_the_oldest_supported_ends_the_script_with_one_line(self):
        for version in ("3.9", "2.7", "3.0"):
            for shell in SHELLS:
                with self.subTest(version=version, shell=shell):
                    (self.tree.bin / "version").write_text(version + "\n")
                    result = self.tree.shell(self.SCRIPT, shell=shell)
                    self.assertEqual((result.returncode, result.stdout), (1, ""))
                    self.assertEqual(result.stderr, "WinSteam needs Python 3.10 or newer; "
                                     f"python3 is Python {version}\n")

    def test_the_line_names_the_interpreter_that_was_chosen(self):
        own = self.tree.python(self.tree.home / "venv/bin/python3", version="3.8")

        result = self.tree.shell(self.SCRIPT)

        self.assertEqual(result.stderr,
                         f"WinSteam needs Python 3.10 or newer; {own} is Python 3.8\n")

    def test_the_oldest_supported_and_anything_newer_goes_on(self):
        for version in ("3.10", "3.14", "4.0", "10.2"):
            with self.subTest(version):
                (self.tree.bin / "version").write_text(version + "\n")
                result = self.tree.shell(self.SCRIPT)
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (0, "went on\n", ""))

    def test_it_is_asked_once_for_a_whole_tree_of_scripts(self):
        result = self.tree.shell(
            '. "$WINSTEAM_HOME/winsteam-env.sh"; '
            'sh -c \'. "$WINSTEAM_HOME/winsteam-env.sh"; '
            'sh -c ". \\"\\$WINSTEAM_HOME/winsteam-env.sh\\"; echo deep"\'')

        self.assertEqual((result.stdout, result.stderr), ("deep\n", ""))
        self.assertEqual(self.tree.asked(), [
            f'{self.tree.system} -c import sys; print("%d.%d" % sys.version_info[:2])'])

    def test_another_interpreter_further_down_is_asked_again_and_refused(self):
        old = self.tree.python(self.tree.base / "old/python3", version="3.9")

        result = self.tree.shell(
            '. "$WINSTEAM_HOME/winsteam-env.sh"; '
            f"WINSTEAM_PYTHON='{old}' sh -c '. \"$WINSTEAM_HOME/winsteam-env.sh\"; echo deep'; "
            'echo "rc=$?"')

        self.assertEqual(result.stdout, "rc=1\n")
        self.assertEqual(len(self.tree.asked()), 2)
        self.assertIn(f"{old} is Python 3.9", result.stderr)

    def test_an_interpreter_that_does_not_answer_is_not_judged_here(self):
        for answer in (None, "", "three\n", "3\n", ".\n"):
            with self.subTest(answer=answer):
                version = self.tree.bin / "version"
                version.unlink(missing_ok=True)
                if answer is not None:
                    version.write_text(answer)
                result = self.tree.shell(
                    STRICT + 'echo went on; echo "${WINSTEAM_PYTHON_CHECKED-unchecked}"')
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (0, "went on\nunchecked\n", ""))

    def test_an_answer_that_only_starts_like_a_version_makes_no_noise(self):
        for answer in ("3.x", "3_.5"):
            with self.subTest(answer):
                (self.tree.bin / "version").write_text(answer + "\n")
                result = self.tree.shell(self.SCRIPT)
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (0, "went on\n", ""))

    def test_a_missing_interpreter_does_not_end_a_strict_script(self):
        result = self.tree.shell(STRICT + "echo went on",
                                 WINSTEAM_PYTHON=str(self.tree.base / "nowhere/python3"))

        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "went on\n", ""))

    def test_the_passed_interpreter_is_exported_by_name(self):
        result = self.tree.shell('. "$WINSTEAM_HOME/winsteam-env.sh"; '
                                 'sh -c \'printf %s "$WINSTEAM_PYTHON_CHECKED"\'')

        self.assertEqual(result.stdout, "python3")


class PythonRefusalTests(unittest.TestCase):
    def reload_as(self, *version):
        with patch.object(sys, "version_info", version + (0, "final", 0)):
            return importlib.reload(winsteam)

    def tearDown(self):
        importlib.reload(winsteam)

    def test_importing_the_package_on_an_older_python_ends_with_one_line(self):
        for version in ((3, 9), (2, 7), (3, 0)):
            with self.subTest(version):
                with self.assertRaises(SystemExit) as stopped:
                    self.reload_as(*version)
                self.assertEqual(stopped.exception.code, "WinSteam needs Python 3.10 or newer; "
                                 "this is Python %d.%d" % version)

    def test_the_oldest_supported_and_anything_newer_imports(self):
        for version in ((3, 10), (3, 14), (4, 0)):
            with self.subTest(version):
                self.assertEqual(getattr(self.reload_as(*version), "MINIMUM_PYTHON", None),
                                 (3, 10))

    def test_a_process_started_on_an_older_python_prints_the_line_and_fails(self):
        result = subprocess.run(
            [sys.executable, "-B", "-c",
             "import sys; sys.version_info = (3, 9, 1, 'final', 0); import winsteam.games"],
            capture_output=True, text=True, cwd=ROOT, timeout=60)

        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertEqual(result.stderr,
                         "WinSteam needs Python 3.10 or newer; this is Python 3.9\n")

    def test_the_check_itself_reads_on_a_python_far_older(self):
        source = (ROOT / "winsteam/__init__.py").read_text()

        self.assertIn("sys.exit(", source)
        ast.parse(source, feature_version=(3, 7))
        self.assertNotIn('f"', source)

    def test_every_python_command_reaches_the_check_before_newer_syntax_can_stop_it(self):
        commands = sorted({module for module in manifest.commands().values()
                           if module.endswith(".py")})

        self.assertEqual(len(commands), 6)
        for name in commands:
            with self.subTest(name):
                tree = ast.parse((ROOT / name).read_text(), feature_version=(3, 8))
                imported = [node.module if isinstance(node, ast.ImportFrom) else node.names[0].name
                            for node in tree.body
                            if isinstance(node, (ast.Import, ast.ImportFrom))]
                self.assertTrue(any(module.split(".")[0] == "winsteam" for module in imported))

    def test_the_shell_the_installer_and_the_package_name_the_same_oldest_version(self):
        self.assertEqual(getattr(winsteam, "MINIMUM_PYTHON", None), (3, 10))
        major, minor = winsteam.MINIMUM_PYTHON
        oldest = f"{major}.{minor}"

        self.assertIn(f'"WinSteam needs Python {oldest} or newer; $WINSTEAM_PYTHON is Python', ENV)
        self.assertIn(f'-lt {major} ] 2>/dev/null', ENV)
        self.assertIn(f'-eq {major} ] && [ "${{_ws_py#*.}}" -lt {minor} ]', ENV)
        installer = (ROOT / "install.sh").read_text()
        self.assertIn(f'die "WinSteam needs Python {oldest} or newer; python3 here is', installer)
        self.assertIn(f'-eq {major} ] && [ "${{_version#*.}}" -lt {minor} ]', installer)


class NoBarePythonTests(unittest.TestCase):
    """Nothing an install holds starts a Python other than the one that was chosen."""

    CALL = re.compile(r"""(?<![\w"$/.:-])python3[ \t]+(?:-|"|\$)""")

    def scripts(self):
        return [name for name in manifest.modules() if name.endswith(".sh")]

    def test_no_installed_script_calls_python3_by_that_name(self):
        scripts = self.scripts()

        self.assertGreaterEqual(len(scripts), 17)
        for name in scripts:
            with self.subTest(name):
                self.assertEqual(self.CALL.findall((ROOT / name).read_text()), [])

    def test_the_scripts_that_need_python_run_the_chosen_one(self):
        expected = {"run-winsteam-safe.sh": 4, "winsteam-cef.sh": 1, "winsteam-game.sh": 14,
                    "winsteam-setup.sh": 15, "winsteam-update.sh": 8}

        for name, count in expected.items():
            with self.subTest(name):
                self.assertEqual((ROOT / name).read_text().count('"$WINSTEAM_PYTHON"'), count)

    def test_a_patch_module_run_alone_falls_back_to_python3(self):
        for name in self.scripts():
            if name.startswith("patches/"):
                with self.subTest(name):
                    text = (ROOT / name).read_text()
                    self.assertEqual(text.count('"${WINSTEAM_PYTHON:-python3}"'), 1)
                    self.assertNotIn('"$WINSTEAM_PYTHON"', text)

    def test_no_python_starts_another_python_by_name(self):
        files = manifest.installed_code() + [ROOT / "overlay-harness.py"]
        named = []
        for path in files:
            if path.suffix != ".py":
                continue
            for node in ast.walk(ast.parse(path.read_text())):
                if (isinstance(node, (ast.List, ast.Tuple)) and node.elts
                        and isinstance(node.elts[0], ast.Constant)
                        and node.elts[0].value in ("python3", "python")):
                    named.append(f"{path.relative_to(ROOT)}:{node.lineno}")

        self.assertGreaterEqual(len(files), 60)
        self.assertEqual(named, [])

    def test_the_setup_step_checks_and_names_the_chosen_interpreter(self):
        setup = (ROOT / "winsteam-setup.sh").read_text()
        update = (ROOT / "winsteam-update.sh").read_text()

        self.assertIn('for c in curl tar "$WINSTEAM_PYTHON"; do', setup)
        self.assertIn('"$WINSTEAM_PYTHON" -c "import pefile"', setup)
        self.assertIn('have "$WINSTEAM_PYTHON" || die "python3 is required"', update)


class LauncherEntryTests(unittest.TestCase):
    """The menu entry the setup step writes runs the launcher with the chosen interpreter."""

    SETUP = (ROOT / "winsteam-setup.sh").read_text()
    SHARED = (ROOT / "winsteam-env.sh").read_text()

    def entry_line(self, python, home):
        function = re.search(r"^winsteam_desktop_word\(\) \{\n.*?^\}\n", self.SHARED,
                             re.M | re.S)
        self.assertIsNotNone(function, "winsteam-env.sh has no winsteam_desktop_word")
        line = re.search(r"^Exec=\$\(winsteam_desktop_word .*winsteam_launcher\.py.*$",
                         self.SETUP, re.M)
        self.assertIsNotNone(line, "the launcher entry does not quote its words")
        script = function.group(0) + 'cat <<EOF\n' + line.group(0) + '\nEOF\n'
        result = subprocess.run(["sh", "-c", script], capture_output=True, text=True,
                                env={"PATH": os.environ["PATH"], "WINSTEAM_PYTHON": python,
                                     "WINSTEAM_HOME": home})
        self.assertEqual(result.stderr, "")
        return result.stdout

    def test_plain_words_stay_as_they_were(self):
        self.assertEqual(self.entry_line("python3", "/opt/winsteam"),
                         "Exec=python3 /opt/winsteam/winsteam_launcher.py\n")

    def test_the_installs_own_interpreter_is_named_by_its_path(self):
        self.assertEqual(
            self.entry_line("/opt/winsteam/venv/bin/python3", "/opt/winsteam"),
            "Exec=/opt/winsteam/venv/bin/python3 /opt/winsteam/winsteam_launcher.py\n")

    def test_a_word_with_a_reserved_character_is_quoted(self):
        self.assertEqual(
            self.entry_line("/home/a b/lib/venv/bin/python3", "/home/a b/lib"),
            'Exec="/home/a b/lib/venv/bin/python3" "/home/a b/lib/winsteam_launcher.py"\n')
        self.assertEqual(self.entry_line("python3", "/o$d/100%"),
                         'Exec=python3 "/o\\\\$d/100%%/winsteam_launcher.py"\n')
        self.assertEqual(self.entry_line("python3", '/a`b"c'),
                         'Exec=python3 "/a\\\\`b\\\\"c/winsteam_launcher.py"\n')


class StartedPythonTests(unittest.TestCase):
    def test_the_wizard_and_the_migration_start_python_with_their_own_interpreter(self):
        wizard = (ROOT / "winsteam/ui/wizard.py").read_text()
        migrate = (ROOT / "winsteam_migrate.py").read_text()

        self.assertIn('[sys.executable, str(env.home / "winsteam_migrate.py"), "launchopts",',
                      wizard)
        self.assertIn("subprocess.Popen([sys.executable, str(script)],", wizard)
        self.assertIn('[sys.executable, str(tool), "set", r["appid"], r["trailing"]],', migrate)


if __name__ == "__main__":
    unittest.main()
