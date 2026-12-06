"""The workflow files as text: where the suite runs, what each job installs and what it runs."""

import fnmatch
import importlib.util
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests import _packages as packages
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



class BuildJobTests(unittest.TestCase):
    """build-package.yml: one job per file of a release, then the job that gathers them."""

    WORKFLOW = workflows.load("build-package.yml")
    JOBS = WORKFLOW["jobs"]
    BUILDS = ("pacman", "rpm", "deb", "appimage")

    def script(self, job, name):
        return workflows.steps(self.JOBS.get(job, {"steps": []})).get(name, {}).get("run", "")

    def lines(self, job):
        """Every line the steps of a job run, without their indent."""
        return [line.strip() for step in self.JOBS.get(job, {}).get("steps", [])
                for line in step.get("run", "").splitlines()]

    def uploaded(self, job):
        step = [step for step in self.JOBS.get(job, {}).get("steps", [])
                if step.get("uses", "").startswith("actions/upload-artifact@")]
        return step[0]["with"] if len(step) == 1 else {}

    def test_it_starts_when_a_release_branch_is_pushed_and_by_hand(self):
        started = self.WORKFLOW["on"]

        self.assertEqual(sorted(started), ["push", "workflow_dispatch"])
        self.assertEqual(started["push"], {"branches": ["rc-*"]})
        self.assertEqual(list(started["workflow_dispatch"]["inputs"]), ["pkgrel"])

    def test_no_file_is_built_from_a_tree_whose_tests_fail(self):
        self.assertEqual(self.JOBS.get("test"), {"uses": "./.github/workflows/tests.yml"})
        self.assertEqual({job: self.JOBS.get(job, {}).get("needs") for job in self.BUILDS},
                         dict.fromkeys(self.BUILDS, "test"))

    def test_the_jobs_are_the_test_one_per_file_and_the_one_that_gathers(self):
        self.assertEqual(list(self.JOBS), ["test", *self.BUILDS, "release"])

    def test_no_job_is_switched_off_and_only_the_release_number_step_has_a_condition(self):
        self.assertEqual({name: job["if"] for name, job in self.JOBS.items() if "if" in job}, {})
        self.assertEqual({step.get("name"): step["if"] for job in self.JOBS.values()
                          for step in job.get("steps", []) if "if" in step},
                         {"Set pkgrel": "${{ inputs.pkgrel != '' }}"})

    def test_each_file_is_built_in_a_container_of_its_own_distribution(self):
        self.assertEqual({job: self.JOBS.get(job, {}).get("container", {}).get("image") for job in self.BUILDS},
                         {"pacman": "archlinux:base-devel", "rpm": "fedora:latest", "deb": "debian:13",
                          "appimage": "fedora:latest"})
        self.assertNotIn("container", self.JOBS.get("release", {}))

    def test_every_file_but_the_pacman_package_is_built_by_the_one_script(self):
        called = {job: [line for line in self.lines(job) if "build.sh" in line] for job in self.JOBS}

        self.assertEqual(called, {
            "test": [], "pacman": [], "rpm": ["sh packaging/build.sh rpm dist"],
            "deb": ["sh packaging/build.sh deb dist"], "appimage": ["sh packaging/build.sh appimage dist"],
            "release": ["sh packaging/build.sh archive dist", "sh packaging/build.sh sums dist"]})
        self.assertEqual(self.script("pacman", "Build"), "sudo -u builder makepkg -f --nodeps --noconfirm")
        for tool in ("rpmbuild", "dpkg-deb -", "mksquashfs", "tar -c"):
            with self.subTest(tool):
                self.assertEqual([line for job in self.JOBS for line in self.lines(job) if tool in line
                                  and "dpkg-deb -c" not in line and "dpkg-deb -x" not in line], [])

    def test_each_job_installs_the_tools_its_build_and_its_checks_call(self):
        for job, wanted in (("pacman", ["git", "librsvg", "desktop-file-utils", "namcap"]),
                            ("rpm", ["rpm-build", "librsvg2-tools", "rpmlint", "cpio", "diffutils",
                                     "desktop-file-utils"]),
                            ("deb", ["librsvg2-bin", "lintian", "desktop-file-utils"]),
                            ("appimage", ["squashfs-tools", "librsvg2-tools", "diffutils", "desktop-file-utils"])):
            with self.subTest(job):
                installed = self.script(job, "Install build tools").split()
                self.assertEqual([word for word in wanted if word not in installed], [])

    def test_each_package_is_compared_with_the_manifests_list_before_it_is_handed_on(self):
        for job, kind, own in (
                ("pacman", "pacman", ["/usr/share/licenses/winsteam/LICENSE", "/usr/share/licenses/winsteam/LICENSE.d7vk"]),
                ("rpm", "rpm", ["/usr/share/licenses/winsteam/LICENSE", "/usr/share/licenses/winsteam/LICENSE.d7vk"]),
                ("deb", "deb", ["/usr/share/doc/winsteam/copyright", "/usr/share/lintian/overrides/winsteam"])):
            with self.subTest(job):
                lines = self.script(job, "Check the package").splitlines()
                names = [step.get("name", step.get("uses")) for step in self.JOBS.get(job, {}).get("steps", [])]
                self.assertIn(f'{{ sh packaging/stage.sh --kind {kind} --list "" /usr/lib/winsteam /usr/bin', lines)
                self.assertEqual([line for line in lines if line.strip().startswith("echo /")],
                                 [f"  echo {own[0]}", f"  echo {own[1]}; }} | sort > expected.txt"])
                self.assertIn("diff expected.txt listing.txt", lines)
                self.assertLess(names.index("Check the package"), names.index("Upload package"))
                self.assertLess(names.index("Validate desktop entries"), names.index("Upload package"))

    def test_each_package_goes_through_its_formats_linter(self):
        self.assertEqual(self.script("pacman", "Check the package").splitlines()[-2:],
                         ['namcap "$pkg" | tee namcap.txt', "if grep ' E: ' namcap.txt; then exit 1; fi"])
        self.assertEqual(self.script("rpm", "Check the package").splitlines()[-1],
                         'rpmlint -r packaging/winsteam.rpmlintrc "$pkg"')
        self.assertEqual(self.script("deb", "Check the package").splitlines()[-1], 'lintian "$pkg"')

    def test_the_image_is_unpacked_and_its_release_compared_with_the_manifests_list(self):
        lines = self.script("appimage", "Check the image").splitlines()

        for wanted in ('"$image" --appimage-extract > /dev/null',
                       """{ sh packaging/stage.sh --list "" /release /none | grep '^/release/'""",
                       "  echo /release/install.sh", "  echo /release/packaging/stage.sh; } | sort > expected.txt",
                       "diff expected.txt listing.txt", "desktop-file-validate squashfs-root/winsteam.desktop"):
            with self.subTest(wanted):
                self.assertIn(wanted, lines)
        self.assertIn("squashfs-root/python/bin/python3 -c 'import sys, pefile, PyQt6;", "\n".join(lines))

    def test_each_build_job_hands_on_one_file_and_fails_when_it_has_none(self):
        version = (ROOT / "VERSION").read_text().strip()
        for job, name, built in (("pacman", "part-pacman", f"winsteam-{version}-1-x86_64.pkg.tar.zst"),
                                 ("rpm", "part-rpm", f"dist/winsteam-{version}-1.x86_64.rpm"),
                                 ("deb", "part-deb", f"dist/winsteam_{version}-1_amd64.deb"),
                                 ("appimage", "part-appimage", f"dist/WinSteam-{version}-x86_64.AppImage")):
            with self.subTest(job):
                given = self.uploaded(job)
                self.assertEqual((given.get("name"), given.get("if-no-files-found")), (name, "error"))
                self.assertTrue(fnmatch.fnmatchcase(built, given.get("path", "")), given.get("path"))
                others = [*os.listdir(ROOT), "dist/x.rpm", "dist/x.deb", "dist/x.AppImage", "dist/SHA256SUMS"]
                self.assertEqual([other for other in others if fnmatch.fnmatchcase(other, given.get("path", ""))
                                  and not other.endswith(built.rsplit(".", 1)[1])], [])

    def test_the_last_job_waits_for_every_build_and_takes_all_their_files(self):
        release = self.JOBS.get("release", {})
        fetch = workflows.steps(release if release else {"steps": []}).get("Fetch the packages and the image", {})

        self.assertEqual(release.get("needs"), list(self.BUILDS))
        self.assertRegex(fetch.get("uses", ""), r"\Aactions/download-artifact@v\d+\Z")
        self.assertEqual(fetch.get("with"), {"pattern": "part-*", "path": "dist", "merge-multiple": True})
        self.assertEqual([job for job in self.BUILDS
                          if not fnmatch.fnmatchcase(self.uploaded(job).get("name", ""), "part-*")], [])
        self.assertFalse(fnmatch.fnmatchcase(self.uploaded("release").get("name", ""), "part-*"))

    def test_the_last_job_builds_the_archive_writes_the_checksums_checks_them_and_counts_six_files(self):
        names = [step.get("name", step.get("uses")) for step in self.JOBS.get("release", {}).get("steps", [])]

        self.assertEqual(names, ["actions/checkout@v5", "Build the archive", "Fetch the packages and the image",
                                 "Write and check the checksums", "Upload the release files"])
        self.assertEqual(self.script("release", "Build the archive"), "sh packaging/build.sh archive dist")
        self.assertEqual(self.script("release", "Write and check the checksums").splitlines(), [
            "sh packaging/build.sh sums dist", "cd dist", "sha256sum -c SHA256SUMS", "ls -l",
            '[ "$(ls | wc -l)" -eq 6 ]'])
        self.assertEqual(self.uploaded("release"),
                         {"name": "winsteam-release", "path": "dist/*", "if-no-files-found": "error"})

    def gathered(self, **changed):
        """The last job's two scripts run in a copy of the tree, with stand-ins for the four built files."""
        with tempfile.TemporaryDirectory() as directory:
            tree = packages.tree_at_version(Path(directory) / "tree", "7.8.9")
            build = packages.BuildBox(Path(directory) / "box", script=tree / "packaging/build.sh", rsvg=False)
            environment = dict(os.environ, PATH=f"{build.path}{os.pathsep}{os.environ['PATH']}")
            first = subprocess.run(["sh", "-e", "-c", self.script("release", "Build the archive")], cwd=tree,
                                   capture_output=True, text=True, timeout=120, env=environment)
            files = {"winsteam-7.8.9-1-x86_64.pkg.tar.zst": "a", "winsteam-7.8.9-1.x86_64.rpm": "b",
                     "winsteam_7.8.9-1_amd64.deb": "c", "WinSteam-7.8.9-x86_64.AppImage": "d"}
            files.update(changed)
            (tree / "dist").mkdir(exist_ok=True)
            for name, text in files.items():
                if text is not None:
                    (tree / "dist" / name).write_text(text)
            second = subprocess.run(["sh", "-e", "-c", self.script("release", "Write and check the checksums")],
                                    cwd=tree, capture_output=True, text=True, timeout=120, env=environment)
            return first, second, sorted(path.name for path in (tree / "dist").iterdir())

    def test_the_last_jobs_scripts_leave_six_files_whose_checksums_hold(self):
        first, second, left = self.gathered()

        self.assertEqual((first.returncode, second.returncode), (0, 0), first.stderr + second.stderr)
        self.assertEqual(left, sorted(["SHA256SUMS", "winsteam-7.8.9.tar.gz", "winsteam-7.8.9-1-x86_64.pkg.tar.zst",
                                       "winsteam-7.8.9-1.x86_64.rpm", "winsteam_7.8.9-1_amd64.deb",
                                       "WinSteam-7.8.9-x86_64.AppImage"]))
        self.assertEqual(second.stdout.count(": OK\n"), 5)

    def test_the_last_jobs_scripts_fail_on_a_missing_file_and_on_one_too_many(self):
        for changed in ({"winsteam-7.8.9-1.x86_64.rpm": None}, {"PKGBUILD": "pkgrel=1\n"}):
            with self.subTest(changed=sorted(changed)):
                first, second, _left = self.gathered(**changed)
                self.assertEqual(first.returncode, 0, first.stderr)
                self.assertNotEqual(second.returncode, 0)


if __name__ == "__main__":
    unittest.main()
