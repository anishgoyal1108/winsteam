"""The workflow files as text: where the suite runs, what each job installs and what it runs."""

import importlib.util
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests import _workflows as workflows

ROOT = workflows.ROOT
FILES = ("tests.yml", "build-package.yml")

SAMPLE = """\
name: A sample

# A comment between two keys.
on:
  push:
    branches:
      - 'rc-*'
  pull_request:
jobs:
  one:
    needs:
      - other
    flag: true
    steps:
      - uses: actions/checkout@v5

      - name: Two lines
        if: ${{ inputs.word != '' }}
        run: |
          first "line: kept"
            # a comment of the script

          last
      - name: One line
        run: echo "a: b"
"""


class ReaderTests(unittest.TestCase):
    def test_mappings_lists_words_and_text_blocks_are_read(self):
        self.assertEqual(workflows.read(SAMPLE), {
            "name": "A sample",
            "on": {"push": {"branches": ["rc-*"]}, "pull_request": None},
            "jobs": {"one": {"needs": ["other"], "flag": True, "steps": [
                {"uses": "actions/checkout@v5"},
                {"name": "Two lines", "if": "${{ inputs.word != '' }}",
                 "run": 'first "line: kept"\n  # a comment of the script\n\nlast\n'},
                {"name": "One line", "run": 'echo "a: b"'}]}}})

    def test_a_line_that_fits_nowhere_is_an_error_not_a_gap(self):
        for text in ("name: x\n    deeper: y\n", "jobs:\n  one: 1\n just words\n", "- a\nkey: b\n"):
            with self.subTest(text):
                with self.assertRaises(ValueError):
                    workflows.read(text)

    @unittest.skipUnless(importlib.util.find_spec("yaml"), "no YAML library here")
    def test_a_yaml_library_reads_both_files_as_the_reader_here_does(self):
        import yaml

        for name in FILES:
            with self.subTest(name):
                real = yaml.safe_load((workflows.FOLDER / name).read_text())
                # The library reads the bare word on as a truth value.
                real["on"] = real.pop(True)
                self.assertEqual(workflows.read((workflows.FOLDER / name).read_text()), real)


class PinnedActionTests(unittest.TestCase):
    def test_every_action_is_one_of_githubs_own_at_a_major_version(self):
        for name in FILES:
            for job_name, job in workflows.load(name)["jobs"].items():
                used = [step["uses"] for step in job.get("steps", []) if "uses" in step]
                with self.subTest(file=name, job=job_name):
                    self.assertEqual([word for word in used if not re.fullmatch(
                        r"actions/(checkout|upload-artifact|download-artifact)@v\d+", word)], [])


class TestJobTests(unittest.TestCase):
    """tests.yml: one job, run once for every entry of its list of images."""

    WORKFLOW = workflows.load("tests.yml")
    JOB = WORKFLOW["jobs"]["unit"]
    LISTED = JOB.get("strategy", {}).get("matrix", {}).get("include", [])
    ENTRIES = {entry["name"]: entry for entry in LISTED}
    STEPS = workflows.steps(JOB)

    def installed(self, name):
        return self.ENTRIES.get(name, {}).get("install", "").split()

    def script(self, name):
        return self.STEPS.get(name, {}).get("run", "")

    def test_the_suite_runs_on_arch_fedora_debian_ubuntu_and_the_oldest_python(self):
        self.assertEqual({name: entry.get("image") for name, entry in self.ENTRIES.items()}, {
            "arch": "archlinux:base-devel", "fedora": "fedora:latest", "debian": "debian:13",
            "ubuntu": "ubuntu:24.04", "python-3.10": "python:3.10"})
        self.assertEqual(len(self.LISTED), 5)
        self.assertEqual(self.JOB["container"], {"image": "${{ matrix.image }}"})
        self.assertEqual(list(self.WORKFLOW["jobs"]), ["unit"])

    def test_one_entry_that_fails_does_not_end_the_others(self):
        self.assertIs(self.JOB.get("strategy", {}).get("fail-fast"), False)

    def test_every_entry_installs_what_it_names_in_its_first_step(self):
        self.assertEqual(self.JOB["steps"][0],
                         {"name": "Install the runtime and test dependencies", "run": "${{ matrix.install }}"})

    def test_every_entry_installs_the_modules_the_suite_imports_under_its_systems_names(self):
        for name, wanted in (
                ("arch", ["python", "python-pyqt6", "qt6-svg", "python-pefile", "python-pytest"]),
                ("fedora", ["python3-pyqt6", "qt6-qtsvg", "python3-pefile", "python3-pytest"]),
                ("debian", ["python3-pyqt6", "python3-pyqt6.qtsvg", "python3-pefile", "python3-pytest",
                            "python3-pytest-subtests"]),
                ("ubuntu", ["python3-pyqt6", "python3-pyqt6.qtsvg", "python3-pefile", "python3-pytest",
                            "python3-pytest-subtests"]),
                ("python-3.10", ["pytest"])):
            with self.subTest(name):
                self.assertEqual([word for word in wanted if word not in self.installed(name)], [])

    def test_the_programs_the_scripts_call_are_installed_where_the_bare_image_lacks_them(self):
        for name, wanted in (("fedora", ["util-linux", "diffutils", "procps-ng", "xz", "bzip2", "patch"]),
                             ("debian", ["curl", "procps", "xz-utils", "bzip2", "patch", "qt6-svg-plugins"]),
                             ("ubuntu", ["curl", "procps", "xz-utils", "bzip2", "patch"])):
            with self.subTest(name):
                self.assertEqual([word for word in wanted if word not in self.installed(name)], [])

    def test_the_oldest_python_gets_the_versions_the_installer_puts_in_a_private_environment(self):
        pins = re.search(r'^PINS="([^"]+)"$', (ROOT / "install.sh").read_text(), re.M).group(1).split()
        installed = self.installed("python-3.10")

        self.assertEqual(len(pins), 4)
        self.assertEqual([word for word in installed if re.fullmatch(r"[\w-]+==[\w.]+", word)], pins)
        self.assertIn("python3 -c 'import sys; assert sys.version_info[:2] == (3, 10), sys.version'\n",
                      self.ENTRIES.get("python-3.10", {}).get("install", ""))

    def test_the_tools_of_every_test_that_skips_without_them_are_installed_in_some_entry(self):
        for name, wanted in (("arch", ["desktop-file-utils", "xdg-utils", "python-yaml"]),
                             ("fedora", ["rpm-build", "librsvg2-tools", "squashfs-tools"]),
                             ("debian", ["librsvg2-bin", "squashfs-tools"]),
                             ("ubuntu", ["librsvg2-bin"])):
            with self.subTest(name):
                self.assertEqual([word for word in wanted if word not in self.installed(name)], [])

    def test_sh_is_dash_on_debian_and_ubuntu_and_bash_on_arch_and_fedora(self):
        self.assertEqual({name: entry.get("sh") for name, entry in self.ENTRIES.items()}, {
            "arch": "bash", "fedora": "bash", "debian": "dash", "ubuntu": "dash", "python-3.10": "dash"})

    def shown(self, real, word):
        """The step that shows the shell, run where sh is a link to a program of the given name."""
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(os.path.realpath(directory))
            (folder / real).write_text("#!/bin/sh\n")
            (folder / real).chmod(0o755)
            os.symlink(real, folder / "sh")
            text = workflows.filled(self.script("Show which shell sh is"), sh=word)
            result = subprocess.run(["/bin/sh", "-e", "-c", text], capture_output=True, text=True, timeout=30,
                                    env=dict(os.environ, PATH=f"{folder}{os.pathsep}{os.environ['PATH']}"))
            return result.returncode, result.stdout.replace(str(folder), "FOLDER")

    def test_the_step_that_shows_the_shell_passes_only_where_sh_is_the_entrys_shell(self):
        code, said = self.shown("dash", "dash")
        self.assertEqual(code, 0, said)
        self.assertRegex(said, r"\Ash is FOLDER/dash; python3 is Python 3\.\d+\.\S+\n\Z")
        for real, word in (("dash", "bash"), ("bash", "dash"), ("ash", "dash"), ("dash", "")):
            with self.subTest(real=real, word=word):
                self.assertEqual(self.shown(real, word)[0], 1)

    def test_every_entry_shows_its_shell_parses_the_sources_probes_the_runner_and_runs_the_suite(self):
        names = [step.get("name", step.get("uses")) for step in self.JOB["steps"]]

        self.assertEqual(names, [
            "Install the runtime and test dependencies", "actions/checkout@v5",
            "Make an unprivileged user for the tests", "Show which shell sh is", "Check the sources parse",
            "Type-check the modules mypy.ini lists", "Check the runner reports subtest failures",
            "Run the unit suite", "Check how much of the shipped code is covered"])
        self.assertEqual({name: step["if"] for name, step in self.STEPS.items() if "if" in step}, {
            "Type-check the modules mypy.ini lists": "matrix.mypy",
            "Check how much of the shipped code is covered": "matrix.cover"})

    def test_the_scripts_of_every_folder_are_parsed_by_the_entrys_sh(self):
        self.assertIn("for f in *.sh patches/*.sh packaging/*.sh; do sh -n \"$f\"; done\n",
                      self.script("Check the sources parse"))

    def test_types_are_checked_and_coverage_is_measured_on_arch_alone(self):
        self.assertEqual({name: (entry.get("mypy"), entry.get("cover")) for name, entry in self.ENTRIES.items()
                          if "mypy" in entry or "cover" in entry},
                         {"arch": (True, "--cov=. --cov=patches --cov-report=")})
        self.assertIn("python-pytest-cov", self.installed("arch"))
        self.assertIn("mypy", self.installed("arch"))
        self.assertEqual(self.script("Type-check the modules mypy.ini lists"), "mypy")

    def test_the_suite_line_takes_the_entrys_coverage_flags_and_lists_what_it_skipped(self):
        self.assertEqual(self.script("Run the unit suite"),
                         "runuser -u tester -- env QT_QPA_PLATFORM=offscreen python3 -m pytest tests -q -rs "
                         "${{ matrix.cover }}\n")

    def test_less_than_ninety_percent_of_the_shipped_code_covered_fails_the_job(self):
        self.assertEqual(self.script("Check how much of the shipped code is covered").split(), [
            "runuser", "-u", "tester", "--", "python3", "-m", "coverage", "report", "--omit='tests/*'",
            "--show-missing", "\\", "--fail-under=90"])

    def test_a_release_branch_is_left_to_the_workflow_that_builds_which_calls_this_one(self):
        self.assertEqual(self.WORKFLOW["on"], {"push": {"branches-ignore": ["rc-*"]},
                                               "pull_request": None, "workflow_call": None})


if __name__ == "__main__":
    unittest.main()
