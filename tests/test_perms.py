import hashlib
import os
import re
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import winsteam.perms as perms


IS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0
ROOT_SKIP = "permission bits do not restrict root"


def sandbox_digest(path):
    """What `head -c N file | md5sum` would report for a file."""
    return hashlib.md5(Path(path).read_bytes()[:perms.SAMPLE_BYTES]).hexdigest()


def make_env(**kwargs):
    """A stand-in Env with every field perms reads, as a native install with
    nothing configured holds them, then KWARGS."""
    values = dict(steam_root=None, runtime_dir=None, tool_dir=None,
                  compat_dir=None, library_roots=[], prefix_root=None,
                  flatpak=False, flatpak_app="com.valvesoftware.Steam")
    values.update(kwargs)
    return SimpleNamespace(**values)


def flatpak_fake(app="com.valvesoftware.Steam", **kwargs):
    """make_env for a Steam Flatpak whose application id is APP."""
    return make_env(flatpak=True, flatpak_app=app, **kwargs)


def make_steam_root(directory, runtimes=()):
    root = Path(directory) / "Steam"
    (root / "steamapps" / "common").mkdir(parents=True)
    for name in runtimes:
        d = root / "steamapps" / "common" / name
        d.mkdir()
        (d / "_v2-entry-point").write_text("#!/bin/sh\n")
    return root


def make_tool_dir(directory, name="Proton", with_proton=True, files=None):
    tool = Path(directory) / "compatibilitytools.d" / name
    tool.mkdir(parents=True)
    if with_proton:
        (tool / "proton").write_text("#!/usr/bin/env python3\n")
    if files is not None:
        dist = tool / "files"
        dist.mkdir()
        for rel, content in files.items():
            p = dist / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
    return tool


class SandboxStub:
    """Stands in for `flatpak run --command=sh <app> -c <script>`.

    Replies are keyed by requirement index and use the same vocabulary the
    real script emits. A write reply listed in `land` also creates the probe
    file on the host, which is how a genuinely shared directory behaves; one
    that is not listed models the sandbox writing into its private home.
    """

    def __init__(self, replies=None, targets=None, land=(), stdout=None,
                 raises=None):
        self.replies = replies or {}
        self.targets = targets or {}
        self.land = set(land)
        self.stdout = stdout
        self.raises = raises
        self.calls = []
        self.script = None
        self.token = None

    def __call__(self, cmd, **kwargs):
        self.calls.append(SimpleNamespace(cmd=list(cmd), kwargs=dict(kwargs)))
        self.script = cmd[-1]
        found = re.search(r"winsteam-probe-[0-9a-f]{12}", self.script)
        self.token = found.group(0) if found else None
        if self.raises is not None:
            raise self.raises
        if self.stdout is not None:
            return SimpleNamespace(stdout=self.stdout, stderr="", returncode=0)
        lines = []
        for index in sorted(self.replies):
            reply = self.replies[index]
            if reply == "W" and index in self.land:
                probe = Path(self.targets[index]) / f".{self.token}-{index}"
                probe.parent.mkdir(parents=True, exist_ok=True)
                probe.touch()
            lines.append(f"{index} {reply}")
        return SimpleNamespace(stdout="\n".join(lines) + "\n", stderr="",
                               returncode=0)


class BackendDetectionTests(unittest.TestCase):
    """The backend and the application id are the ones the Env resolved
    (winsteam/env.py); the process environment is not read again here."""

    def test_the_backend_is_the_one_the_env_resolved(self):
        for flatpak in (True, False):
            other = {"WINSTEAM_FLATPAK": "0" if flatpak else "1"}
            with self.subTest(flatpak=flatpak), \
                    patch.dict(os.environ, other, clear=True):
                fake = make_env(flatpak=flatpak)
                self.assertIs(perms.is_flatpak_backend(fake), flatpak)

    def test_the_application_id_is_the_one_the_env_resolved(self):
        with patch.dict(os.environ, {"WINSTEAM_FLATPAK_APP": "org.other.Steam"},
                        clear=True):
            self.assertEqual(
                perms._flatpak_app(make_env(flatpak_app="org.example.Steam")),
                "org.example.Steam")


class RequirementTests(unittest.TestCase):
    def test_grant_path_defaults_to_the_target(self):
        r = perms.Requirement("Label", "/opt/steam", "read")

        self.assertEqual(r.grant_path, Path("/opt/steam"))

    def test_grant_path_can_name_a_folder_wider_than_the_tested_file(self):
        r = perms.Requirement("Label", "/opt/steam/proton", "exec",
                              grant_path="/opt/steam")

        self.assertEqual(r.target, Path("/opt/steam/proton"))
        self.assertEqual(r.grant_path, Path("/opt/steam"))

    def test_string_targets_are_normalised_to_paths(self):
        r = perms.Requirement("Label", "/opt/steam", "read")

        self.assertIsInstance(r.target, Path)
        self.assertIsInstance(r.grant_path, Path)

    def test_a_fresh_requirement_has_not_been_asked_yet(self):
        r = perms.Requirement("Label", "/opt/steam", "read")

        self.assertIsNone(r.ok)
        self.assertEqual(r.detail, "")

    def test_repr_identifies_the_check_it_stands_for(self):
        text = repr(perms.Requirement("Steam library", "/games", "write"))

        self.assertIn("Steam library", text)
        self.assertIn("write", text)
        self.assertIn("/games", text)


class RequirementDerivationTests(unittest.TestCase):
    def test_a_configuration_with_nothing_set_needs_nothing(self):
        self.assertEqual(perms.requirements(make_env()), [])

    def test_an_env_without_a_field_it_declares_is_refused(self):
        # Built by hand, not with make_env: a stand-in that lacks one field
        # must not lose that requirement without a word.
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            full = dict(steam_root=base / "Steam", runtime_dir=base / "rt",
                        tool_dir=base / "tool", compat_dir=base,
                        library_roots=[base / "Games"],
                        prefix_root=base / "prefix")
            for missing in full:
                partial = SimpleNamespace(
                    **{k: v for k, v in full.items() if k != missing})
                with self.subTest(missing=missing), \
                        self.assertRaises(AttributeError):
                    perms.requirements(partial)

    def test_winsteams_own_runtime_copy_is_required_first(self):
        # It lives beside steamapps/, where the library scan cannot see it,
        # and it is the one a launch uses.
        with tempfile.TemporaryDirectory() as d:
            root = make_steam_root(d, ["SteamLinuxRuntime_sniper"])
            own = Path(d) / "winsteam-runtime"
            own.mkdir()
            (own / "_v2-entry-point").write_text("#!/bin/sh\n")
            reqs = perms.requirements(make_env(steam_root=root, runtime_dir=own))

        self.assertEqual(len(reqs), 2)
        self.assertEqual(reqs[0].target, own / "_v2-entry-point")
        self.assertEqual(reqs[0].mode, "exec")

    def test_every_runtime_entry_point_is_required_not_just_one(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_steam_root(
                d, ["SteamLinuxRuntime_sniper", "SteamLinuxRuntime_soldier"])
            reqs = perms.requirements(make_env(steam_root=root))

        self.assertEqual(len(reqs), 2)
        self.assertEqual({r.mode for r in reqs}, {"exec"})
        self.assertEqual(
            sorted(r.target.parent.name for r in reqs),
            ["SteamLinuxRuntime_sniper", "SteamLinuxRuntime_soldier"])

    def test_the_runtime_override_names_the_whole_steam_install(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_steam_root(d, ["SteamLinuxRuntime_sniper"])
            reqs = perms.requirements(make_env(steam_root=root))

        self.assertEqual(reqs[0].grant_path, Path(root))
        self.assertNotEqual(reqs[0].target, Path(root))

    def test_a_directory_named_like_an_entry_point_is_not_one(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_steam_root(d)
            broken = root / "steamapps" / "common" / "SteamLinuxRuntime_sniper"
            (broken / "_v2-entry-point").mkdir(parents=True)

            self.assertEqual(perms._runtime_entry_points(root), [])

    def test_a_steam_install_without_a_runtime_is_still_required(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_steam_root(d)
            reqs = perms.requirements(make_env(steam_root=root))

        self.assertEqual(len(reqs), 1)
        self.assertEqual(reqs[0].mode, "read")
        self.assertEqual(reqs[0].target, Path(root))

    def test_a_steam_root_that_does_not_exist_yields_no_entry_points(self):
        self.assertEqual(
            perms._runtime_entry_points("/nonexistent/steam/root"), [])

    def test_an_installed_proton_build_must_be_executable(self):
        with tempfile.TemporaryDirectory() as d:
            tool = make_tool_dir(d)
            reqs = perms.requirements(make_env(tool_dir=tool))

        self.assertEqual(len(reqs), 1)
        self.assertEqual(reqs[0].mode, "exec")
        self.assertEqual(reqs[0].target, tool / "proton")

    def test_the_proton_override_names_the_compatibility_tools_folder(self):
        with tempfile.TemporaryDirectory() as d:
            tool = make_tool_dir(d)
            env = make_env(tool_dir=tool, compat_dir=tool.parent)
            reqs = perms.requirements(env)

        self.assertEqual(reqs[0].grant_path, tool.parent)

    def test_the_proton_override_falls_back_to_the_build_folder(self):
        with tempfile.TemporaryDirectory() as d:
            tool = make_tool_dir(d)
            reqs = perms.requirements(make_env(tool_dir=tool, compat_dir=None))

        self.assertEqual(reqs[0].grant_path, tool)

    def test_the_proton_payload_is_proven_against_a_real_file_inside_it(self):
        with tempfile.TemporaryDirectory() as d:
            tool = make_tool_dir(d, files={"lib/wine.so": "not empty"})
            reqs = perms.requirements(make_env(tool_dir=tool))

        self.assertEqual([r.mode for r in reqs], ["exec", "read"])
        self.assertEqual(reqs[1].target, tool / "files" / "lib" / "wine.so")

    def test_an_empty_payload_folder_gives_nothing_worth_reading(self):
        with tempfile.TemporaryDirectory() as d:
            tool = make_tool_dir(d, files={"placeholder": ""})
            reqs = perms.requirements(make_env(tool_dir=tool))

        self.assertEqual([r.mode for r in reqs], ["exec"])

    def test_a_proton_build_that_is_not_installed_yet_is_still_reported(self):
        with tempfile.TemporaryDirectory() as d:
            tool = make_tool_dir(d, with_proton=False)
            reqs = perms.requirements(make_env(tool_dir=tool))

        self.assertEqual(len(reqs), 1)
        self.assertEqual(reqs[0].mode, "read")
        self.assertEqual(reqs[0].target, tool)
        self.assertIn("not installed", reqs[0].why)

    def test_a_build_not_installed_yet_asks_about_the_folder_builds_go_into(self):
        with tempfile.TemporaryDirectory() as d:
            compat = Path(d) / "Steam" / "compatibilitytools.d"
            env = make_env(tool_dir=compat / "wineland-1", compat_dir=compat)
            reqs = perms.requirements(env)

        self.assertEqual([(r.mode, r.target, r.grant_path) for r in reqs],
                         [("read", compat, compat)])
        self.assertTrue(reqs[0].create)

    def test_with_no_build_named_the_question_is_the_same_folder(self):
        # No build installed and none chosen: the tool folder is the folder
        # for builds itself.
        with tempfile.TemporaryDirectory() as d:
            compat = Path(d) / "Steam" / "compatibilitytools.d"
            reqs = perms.requirements(make_env(tool_dir=compat, compat_dir=compat))

        self.assertEqual(reqs[0].target, compat)
        self.assertTrue(reqs[0].create)

    def test_an_installed_build_is_never_a_folder_the_check_may_make(self):
        with tempfile.TemporaryDirectory() as d:
            tool = make_tool_dir(d, files={"lib/wine.so": "not empty"})
            reqs = perms.requirements(make_env(tool_dir=tool, compat_dir=tool.parent))

        self.assertEqual([r.create for r in reqs], [False, False])

    def test_the_wine_prefix_must_be_writable_rather_than_readable(self):
        with tempfile.TemporaryDirectory() as d:
            prefix = Path(d) / "prefix-9999998"
            reqs = perms.requirements(make_env(prefix_root=prefix))

        self.assertEqual(len(reqs), 1)
        self.assertEqual(reqs[0].mode, "write")
        self.assertEqual(reqs[0].target, prefix)
        self.assertEqual(reqs[0].grant_path, prefix)

    def test_a_library_is_proven_readable_against_a_game_file(self):
        with tempfile.TemporaryDirectory() as d:
            lib = Path(d) / "Games"
            (lib / "steamapps").mkdir(parents=True)
            (lib / "steamapps" / "appmanifest_1.acf").write_text("x")
            reqs = perms.requirements(make_env(library_roots=[lib]))

        self.assertEqual([r.mode for r in reqs], ["read", "write"])
        self.assertEqual(reqs[0].target, lib / "steamapps" / "appmanifest_1.acf")
        self.assertTrue(all(r.grant_path == lib for r in reqs))

    def test_a_library_is_always_checked_for_writability(self):
        with tempfile.TemporaryDirectory() as d:
            lib = Path(d) / "Games"
            (lib / "steamapps").mkdir(parents=True)
            reqs = perms.requirements(make_env(library_roots=[lib]))

        self.assertEqual([r.mode for r in reqs], ["write"])
        self.assertEqual(reqs[0].target, lib / "steamapps")

    def test_a_library_without_a_steamapps_folder_falls_back_to_the_root(self):
        with tempfile.TemporaryDirectory() as d:
            lib = Path(d) / "Games"
            lib.mkdir()
            reqs = perms.requirements(make_env(library_roots=[lib]))

        self.assertEqual([r.mode for r in reqs], ["write"])
        self.assertEqual(reqs[0].target, lib)

    def test_every_library_folder_is_covered(self):
        with tempfile.TemporaryDirectory() as d:
            libs = []
            for name in ("one", "two", "three"):
                lib = Path(d) / name
                lib.mkdir()
                libs.append(lib)
            reqs = perms.requirements(make_env(library_roots=libs))

        self.assertEqual([r.target for r in reqs], libs)

    def test_a_full_configuration_covers_every_part_of_it(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_steam_root(d, ["SteamLinuxRuntime_sniper"])
            tool = make_tool_dir(d, files={"lib/wine.so": "x"})
            lib = Path(d) / "Games"
            (lib / "steamapps").mkdir(parents=True)
            prefix = Path(d) / "prefix-9999998"
            env = make_env(steam_root=root, tool_dir=tool,
                           compat_dir=tool.parent, prefix_root=prefix,
                           library_roots=[lib])
            reqs = perms.requirements(env)

        self.assertEqual([r.mode for r in reqs],
                         ["exec", "exec", "read", "write", "write"])
        covered = {r.grant_path for r in reqs}
        self.assertEqual(covered, {Path(root), tool.parent, prefix, lib})

    def test_asking_twice_gives_the_same_answer_with_a_clean_slate(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_steam_root(d, ["SteamLinuxRuntime_sniper"])
            env = make_env(steam_root=root)
            first = perms.requirements(env)
            first[0].ok = False
            second = perms.requirements(env)

        self.assertEqual([r.target for r in first], [r.target for r in second])
        self.assertIsNone(second[0].ok)


class SampleFileTests(unittest.TestCase):
    def test_a_missing_directory_has_nothing_to_sample(self):
        self.assertIsNone(perms._sample_file("/nonexistent/library"))

    def test_an_empty_directory_has_nothing_to_sample(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(perms._sample_file(d))

    def test_a_directory_of_empty_files_proves_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a").write_text("")
            (Path(d) / "b").write_text("")

            self.assertIsNone(perms._sample_file(d))

    def test_a_file_nested_below_the_top_level_still_counts(self):
        with tempfile.TemporaryDirectory() as d:
            deep = Path(d) / "a" / "b" / "c"
            deep.mkdir(parents=True)
            (deep / "game.bin").write_text("content")

            self.assertEqual(perms._sample_file(d), deep / "game.bin")

    def test_the_sample_is_a_file_and_not_a_directory(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "sub").mkdir()
            (Path(d) / "file").write_text("content")

            self.assertTrue(perms._sample_file(d).is_file())

    def test_the_search_gives_up_rather_than_walking_a_whole_library(self):
        # Only the first few directories are visited: a Steam library can hold
        # hundreds of thousands of files and any readable one answers the
        # question.
        with tempfile.TemporaryDirectory() as d:
            deep = Path(d) / "a" / "b"
            deep.mkdir(parents=True)
            (deep / "game.bin").write_text("content")

            self.assertIsNone(perms._sample_file(d, limit=0))
            self.assertEqual(perms._sample_file(d, limit=1), deep / "game.bin")

    @unittest.skipIf(IS_ROOT, ROOT_SKIP)
    def test_an_unreadable_directory_is_reported_as_empty_not_raised(self):
        with tempfile.TemporaryDirectory() as d:
            closed = Path(d) / "closed"
            closed.mkdir()
            (closed / "file").write_text("content")
            closed.chmod(0o000)
            try:
                self.assertIsNone(perms._sample_file(closed))
            finally:
                closed.chmod(0o700)


class HostDigestTests(unittest.TestCase):
    def test_a_file_that_cannot_be_read_has_no_checksum_to_compare(self):
        self.assertEqual(perms._host_digest("/nonexistent/steam/file"), "")

    def test_the_same_file_always_gives_the_same_checksum(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "file"
            path.write_bytes(b"payload")

            self.assertEqual(perms._host_digest(path), sandbox_digest(path))

    def test_only_the_first_bytes_of_a_huge_file_are_read(self):
        with tempfile.TemporaryDirectory() as d:
            short = Path(d) / "short"
            long = Path(d) / "long"
            short.write_bytes(b"a" * perms.SAMPLE_BYTES)
            long.write_bytes(b"a" * perms.SAMPLE_BYTES + b"different tail")

            self.assertEqual(perms._host_digest(short), perms._host_digest(long))


class NativeCheckTests(unittest.TestCase):
    def test_a_native_check_never_asks_a_sandbox(self):
        with tempfile.TemporaryDirectory() as d:
            env = make_env(prefix_root=Path(d) / "prefix")
            run = Mock(side_effect=AssertionError("the sandbox was consulted"))
            with patch.object(perms.subprocess, "run", run):
                perms.check(env)

        run.assert_not_called()

    def test_a_readable_file_passes(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_steam_root(d)
            reqs = perms.check(make_env(steam_root=root))

        self.assertTrue(reqs[0].ok)
        self.assertEqual(reqs[0].detail, "")

    def test_a_missing_file_is_denied_with_the_reason(self):
        with tempfile.TemporaryDirectory() as d:
            tool = make_tool_dir(d)
            (tool / "files").mkdir()
            (tool / "files" / "wine.so").write_text("payload")
            env = make_env(tool_dir=tool)
            reqs = perms.requirements(env)
            (tool / "files" / "wine.so").unlink()
            perms._check_native(reqs)

        payload = reqs[1]
        self.assertFalse(payload.ok)
        self.assertIn("cannot read", payload.detail)
        self.assertIn("wine.so", payload.detail)

    def test_a_file_without_the_execute_bit_cannot_be_executed(self):
        with tempfile.TemporaryDirectory() as d:
            tool = make_tool_dir(d)
            (tool / "proton").chmod(0o644)
            reqs = perms.check(make_env(tool_dir=tool))

        self.assertFalse(reqs[0].ok)
        self.assertIn("cannot execute", reqs[0].detail)

    def test_a_file_with_the_execute_bit_can_be_executed(self):
        with tempfile.TemporaryDirectory() as d:
            tool = make_tool_dir(d)
            (tool / "proton").chmod(0o755)
            reqs = perms.check(make_env(tool_dir=tool))

        self.assertTrue(reqs[0].ok)
        self.assertEqual(reqs[0].detail, "")

    def test_a_writable_directory_passes(self):
        with tempfile.TemporaryDirectory() as d:
            prefix = Path(d) / "prefix"
            prefix.mkdir()
            reqs = perms.check(make_env(prefix_root=prefix))

        self.assertTrue(reqs[0].ok)
        self.assertEqual(reqs[0].detail, "")

    def test_the_write_test_leaves_nothing_behind(self):
        with tempfile.TemporaryDirectory() as d:
            prefix = Path(d) / "prefix"
            prefix.mkdir()
            perms.check(make_env(prefix_root=prefix))

            self.assertEqual(list(prefix.iterdir()), [])

    def test_a_prefix_that_does_not_exist_yet_is_created_and_passes(self):
        with tempfile.TemporaryDirectory() as d:
            prefix = Path(d) / "state" / "prefix-9999998"
            reqs = perms.check(make_env(prefix_root=prefix))

            self.assertTrue(reqs[0].ok)
            self.assertTrue(prefix.is_dir())

    @unittest.skipIf(IS_ROOT, ROOT_SKIP)
    def test_a_read_only_directory_is_denied_with_the_reason(self):
        with tempfile.TemporaryDirectory() as d:
            prefix = Path(d) / "prefix"
            prefix.mkdir(mode=0o555)
            try:
                reqs = perms.check(make_env(prefix_root=prefix))
            finally:
                prefix.chmod(0o755)

        self.assertFalse(reqs[0].ok)
        self.assertIn("cannot write", reqs[0].detail)
        self.assertIn(str(prefix), reqs[0].detail)

    def test_a_prefix_blocked_by_a_file_is_denied_rather_than_crashing(self):
        with tempfile.TemporaryDirectory() as d:
            blocker = Path(d) / "prefix"
            blocker.write_text("this is a file, not a folder")
            reqs = perms.check(make_env(prefix_root=blocker / "pfx"))

        self.assertFalse(reqs[0].ok)
        self.assertIn("cannot", reqs[0].detail)

    def test_checking_twice_gives_the_same_verdicts(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_steam_root(d, ["SteamLinuxRuntime_sniper"])
            prefix = Path(d) / "prefix"
            env = make_env(steam_root=root, prefix_root=prefix)
            first = [r.ok for r in perms.check(env)]
            second = [r.ok for r in perms.check(env)]

        self.assertEqual(first, second)

    def test_nothing_to_check_produces_no_verdicts(self):
        run = Mock(side_effect=AssertionError("the sandbox was consulted"))
        with patch.object(perms.subprocess, "run", run):
            self.assertEqual(perms.check(make_env()), [])

        run.assert_not_called()

    def test_failures_lists_only_the_denied_requirements(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_steam_root(d, ["SteamLinuxRuntime_sniper"])
            entry = root / "steamapps" / "common" / \
                "SteamLinuxRuntime_sniper" / "_v2-entry-point"
            entry.chmod(0o644)
            prefix = Path(d) / "prefix"
            env = make_env(steam_root=root, prefix_root=prefix)
            failed = perms.failures(env)

        self.assertEqual([r.target for r in failed], [entry])


class ScriptBuildingTests(unittest.TestCase):
    def test_nothing_to_check_produces_an_empty_program(self):
        self.assertEqual(perms._build_script([], "token"), "")

    def test_one_line_of_shell_per_requirement(self):
        reqs = [perms.Requirement("a", "/one", "read"),
                perms.Requirement("b", "/two", "exec"),
                perms.Requirement("c", "/three", "write")]

        lines = perms._build_script(reqs, "token").splitlines()

        self.assertEqual(len(lines), 3)

    def test_each_line_reports_the_index_of_its_requirement(self):
        reqs = [perms.Requirement(str(i), f"/p{i}", "read") for i in range(4)]

        lines = perms._build_script(reqs, "token").splitlines()

        for i, line in enumerate(lines):
            self.assertIn(f'"{i} N"', line)

    def test_a_read_requirement_only_tests_readability(self):
        line = perms._build_script(
            [perms.Requirement("a", "/one", "read")], "token")

        self.assertIn("[ -r ", line)
        self.assertNotIn("[ -x ", line)

    def test_an_exec_requirement_tests_both_bits(self):
        line = perms._build_script(
            [perms.Requirement("a", "/one", "exec")], "token")

        self.assertIn("[ -x ", line)
        self.assertIn("[ -r ", line)

    def test_a_write_requirement_never_creates_the_directory_itself(self):
        line = perms._build_script(
            [perms.Requirement("a", "/one", "write")], "token")

        self.assertIn("[ -d ", line)
        self.assertNotIn("mkdir", line)

    def test_the_write_probe_is_named_for_the_token_and_the_index(self):
        reqs = [perms.Requirement("a", "/one", "write"),
                perms.Requirement("b", "/two", "write")]

        script = perms._build_script(reqs, "tok")

        self.assertIn("/one/.tok-0", script)
        self.assertIn("/two/.tok-1", script)

    def test_paths_survive_the_shell_as_single_words(self):
        awkward = "/games/A Game; rm -rf ~/'quoted'/$HOME"
        for mode in ("read", "exec", "write"):
            script = perms._build_script(
                [perms.Requirement("a", awkward, mode)], "token")

            with self.subTest(mode=mode):
                self.assertIn(awkward, shlex.split(script))

    def test_a_read_answer_carries_a_checksum_of_the_sampled_bytes(self):
        script = perms._build_script(
            [perms.Requirement("a", "/one", "read")], "token")

        self.assertIn(f"head -c {perms.SAMPLE_BYTES}", script)
        self.assertIn("md5sum", script)


class SandboxCheckTests(unittest.TestCase):
    def library_env(self, directory, **fields):
        lib = Path(directory) / "Games"
        (lib / "steamapps").mkdir(parents=True)
        (lib / "steamapps" / "appmanifest_1.acf").write_text("manifest body")
        return make_env(library_roots=[lib], flatpak=True, **fields), lib

    def test_the_check_runs_inside_the_sandbox_of_the_configured_app(self):
        with tempfile.TemporaryDirectory() as d:
            env, lib = self.library_env(d, flatpak_app="org.example.Steam")
            stub = SandboxStub(replies={0: "N", 1: "N"})
            with patch.object(perms.subprocess, "run", stub):
                perms.check(env)

        cmd = stub.calls[0].cmd
        self.assertEqual(cmd[:4],
                         ["flatpak", "run", "--command=sh", "org.example.Steam"])
        self.assertEqual(cmd[4], "-c")

    def test_an_explicit_application_id_beats_the_environment(self):
        with tempfile.TemporaryDirectory() as d:
            env, lib = self.library_env(d, flatpak_app="org.example.Steam")
            stub = SandboxStub(replies={0: "N", 1: "N"})
            with patch.object(perms.subprocess, "run", stub):
                perms.check(env, app="org.other.Steam")

        self.assertEqual(stub.calls[0].cmd[3], "org.other.Steam")

    def test_the_sandbox_is_not_allowed_to_hang_the_application(self):
        with tempfile.TemporaryDirectory() as d:
            env, lib = self.library_env(d)
            stub = SandboxStub(replies={0: "N", 1: "N"})
            with patch.object(perms.subprocess, "run", stub):
                perms.check(env)

        kwargs = stub.calls[0].kwargs
        self.assertEqual(kwargs["timeout"], perms.TIMEOUT)
        self.assertTrue(kwargs["capture_output"])
        self.assertTrue(kwargs["text"])

    def test_nothing_to_check_never_reaches_the_sandbox(self):
        stub = SandboxStub()
        with patch.object(perms.subprocess, "run", stub):
            self.assertEqual(perms.check(flatpak_fake()), [])

        self.assertEqual(stub.calls, [])

    def test_a_file_read_as_the_host_sees_it_passes(self):
        with tempfile.TemporaryDirectory() as d:
            env, lib = self.library_env(d)
            manifest = lib / "steamapps" / "appmanifest_1.acf"
            stub = SandboxStub(replies={0: f"D {sandbox_digest(manifest)}",
                                        1: "W"},
                               targets={1: lib / "steamapps"}, land=[1])
            with patch.object(perms.subprocess, "run", stub):
                reqs = perms.check(env)

        self.assertTrue(reqs[0].ok)
        self.assertEqual(reqs[0].detail, "")

    def test_reading_a_different_file_of_the_same_name_is_a_failure(self):
        with tempfile.TemporaryDirectory() as d:
            env, lib = self.library_env(d)
            decoy = Path(d) / "decoy"
            decoy.write_text("what the private home holds instead")
            stub = SandboxStub(replies={0: f"D {sandbox_digest(decoy)}",
                                        1: "N"})
            with patch.object(perms.subprocess, "run", stub):
                reqs = perms.check(env)

        self.assertFalse(reqs[0].ok)
        self.assertIn("different file", reqs[0].detail)

    def test_a_read_answer_without_a_checksum_proves_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            env, lib = self.library_env(d)
            stub = SandboxStub(replies={0: "D", 1: "N"})
            with patch.object(perms.subprocess, "run", stub):
                reqs = perms.check(env)

        self.assertFalse(reqs[0].ok)

    def test_a_refusal_is_reported_as_a_denial_naming_the_operation(self):
        with tempfile.TemporaryDirectory() as d:
            env, lib = self.library_env(d)
            stub = SandboxStub(replies={0: "N", 1: "N"})
            with patch.object(perms.subprocess, "run", stub):
                reqs = perms.check(env)

        self.assertFalse(reqs[0].ok)
        self.assertIn("cannot read", reqs[0].detail)
        self.assertFalse(reqs[1].ok)
        self.assertIn("cannot write", reqs[1].detail)

    def test_a_write_the_host_can_see_passes(self):
        with tempfile.TemporaryDirectory() as d:
            env, lib = self.library_env(d)
            stub = SandboxStub(replies={0: "N", 1: "W"},
                               targets={1: lib / "steamapps"}, land=[1])
            with patch.object(perms.subprocess, "run", stub):
                reqs = perms.check(env)

        self.assertTrue(reqs[1].ok)
        self.assertEqual(reqs[1].detail, "")

    def test_a_write_that_landed_in_the_private_home_is_a_failure(self):
        with tempfile.TemporaryDirectory() as d:
            env, lib = self.library_env(d)
            stub = SandboxStub(replies={0: "N", 1: "W"},
                               targets={1: lib / "steamapps"})
            with patch.object(perms.subprocess, "run", stub):
                reqs = perms.check(env)

        self.assertFalse(reqs[1].ok)
        self.assertIn("private home", reqs[1].detail)

    def test_a_successful_write_test_leaves_nothing_behind(self):
        with tempfile.TemporaryDirectory() as d:
            env, lib = self.library_env(d)
            apps = lib / "steamapps"
            stub = SandboxStub(replies={0: "N", 1: "W"}, targets={1: apps},
                               land=[1])
            with patch.object(perms.subprocess, "run", stub):
                perms.check(env)

            self.assertEqual([p.name for p in apps.iterdir()],
                             ["appmanifest_1.acf"])

    def test_each_run_uses_a_fresh_probe_name(self):
        with tempfile.TemporaryDirectory() as d:
            env, lib = self.library_env(d)
            stub = SandboxStub(replies={0: "N", 1: "N"})
            with patch.object(perms.subprocess, "run", stub):
                perms.check(env)
                first = stub.token
                perms.check(env)
                second = stub.token

        self.assertIsNotNone(first)
        self.assertNotEqual(first, second)

    def test_a_missing_answer_leaves_the_question_unanswered(self):
        with tempfile.TemporaryDirectory() as d:
            env, lib = self.library_env(d)
            stub = SandboxStub(replies={1: "N"})
            with patch.object(perms.subprocess, "run", stub):
                reqs = perms.check(env)

        self.assertIsNone(reqs[0].ok)
        self.assertEqual(reqs[0].detail, "no answer from the sandbox")
        self.assertFalse(reqs[1].ok)

    def test_an_answer_nobody_asked_for_is_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            env, lib = self.library_env(d)
            stub = SandboxStub(stdout="0 N\n7 N\n")
            with patch.object(perms.subprocess, "run", stub):
                reqs = perms.check(env)

        self.assertEqual(len(reqs), 2)
        self.assertFalse(reqs[0].ok)
        self.assertIsNone(reqs[1].ok)

    def test_noise_in_the_output_does_not_derail_the_parser(self):
        with tempfile.TemporaryDirectory() as d:
            env, lib = self.library_env(d)
            stub = SandboxStub(stdout="\nsh: warning\n  0 N  \nbad line\n1 N\n")
            with patch.object(perms.subprocess, "run", stub):
                reqs = perms.check(env)

        self.assertFalse(reqs[0].ok)
        self.assertFalse(reqs[1].ok)

    def test_an_answer_in_an_unknown_dialect_is_not_read_as_a_denial(self):
        with tempfile.TemporaryDirectory() as d:
            env, lib = self.library_env(d)
            stub = SandboxStub(replies={0: "Z", 1: "N"})
            with patch.object(perms.subprocess, "run", stub):
                reqs = perms.check(env)

        self.assertIsNone(reqs[0].ok)
        self.assertIn("unrecognised", reqs[0].detail)

    def test_empty_output_leaves_everything_unanswered(self):
        with tempfile.TemporaryDirectory() as d:
            env, lib = self.library_env(d)
            stub = SandboxStub(stdout="")
            with patch.object(perms.subprocess, "run", stub):
                reqs = perms.check(env)

        self.assertTrue(all(r.ok is None for r in reqs))

    def test_a_sandbox_that_cannot_be_asked_is_not_a_denial(self):
        for error in (FileNotFoundError(2, "No such file or directory"),
                      subprocess.TimeoutExpired("flatpak", perms.TIMEOUT),
                      OSError("broken pipe")):
            with tempfile.TemporaryDirectory() as d:
                env, lib = self.library_env(d)
                stub = SandboxStub(raises=error)
                with patch.object(perms.subprocess, "run", stub):
                    reqs = perms.check(env)

            with self.subTest(error=type(error).__name__):
                self.assertTrue(all(r.ok is None for r in reqs))
                self.assertTrue(all("could not ask the sandbox" in r.detail
                                    for r in reqs))

    def test_a_prefix_that_does_not_exist_yet_is_created_before_asking(self):
        with tempfile.TemporaryDirectory() as d:
            prefix = Path(d) / "state" / "prefix-9999998"
            stub = SandboxStub(replies={0: "W"}, targets={0: prefix}, land=[0])
            with patch.object(perms.subprocess, "run", stub):
                reqs = perms.check(flatpak_fake(prefix_root=prefix))

            self.assertTrue(prefix.is_dir())
            self.assertTrue(reqs[0].ok)

    def test_a_prefix_that_cannot_be_created_is_still_asked_about(self):
        with tempfile.TemporaryDirectory() as d:
            blocker = Path(d) / "prefix"
            blocker.write_text("this is a file, not a folder")
            stub = SandboxStub(replies={0: "N"})
            with patch.object(perms.subprocess, "run", stub):
                reqs = perms.check(flatpak_fake(prefix_root=blocker / "pfx"))

        self.assertEqual(len(stub.calls), 1)
        self.assertFalse(reqs[0].ok)

    def test_failures_excludes_the_questions_that_went_unanswered(self):
        with tempfile.TemporaryDirectory() as d:
            env, lib = self.library_env(d)
            stub = SandboxStub(replies={1: "N"})
            with patch.object(perms.subprocess, "run", stub):
                failed = perms.failures(env)

        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0].mode, "write")


class OverrideCommandTests(unittest.TestCase):
    def make_failure(self, grant):
        r = perms.Requirement("Label", grant + "/file", "read", grant_path=grant)
        r.ok = False
        return r

    def test_no_failures_means_no_commands(self):
        self.assertEqual(perms.override_commands([], env=flatpak_fake()), [])

    def test_one_command_per_failure(self):
        failed = [self.make_failure("/games"), self.make_failure("/media/big")]

        commands = perms.override_commands(failed, env=flatpak_fake())

        self.assertEqual(len(commands), 2)

    def test_requirements_under_one_folder_share_a_single_command(self):
        failed = [self.make_failure("/games"), self.make_failure("/games"),
                  self.make_failure("/media/big")]

        commands = perms.override_commands(failed, env=flatpak_fake())

        self.assertEqual(len(commands), 2)
        self.assertIn("/games", commands[0])
        self.assertIn("/media/big", commands[1])

    def test_the_command_shares_the_folder_with_the_named_application(self):
        failed = [self.make_failure("/games")]

        command = perms.override_commands(
            failed, env=flatpak_fake("org.example.Steam"))[0]

        self.assertEqual(
            shlex.split(command),
            ["flatpak", "override", "--user", "--filesystem=/games",
             "org.example.Steam"])

    def test_an_awkward_folder_name_stays_one_argument(self):
        failed = [self.make_failure("/media/My Games & Stuff")]

        command = perms.override_commands(
            failed, env=flatpak_fake("org.example.Steam"))[0]

        self.assertEqual(shlex.split(command)[3],
                         "--filesystem=/media/My Games & Stuff")

    def test_an_explicit_application_id_beats_the_environment(self):
        failed = [self.make_failure("/games")]

        command = perms.override_commands(
            failed, app="org.other.Steam",
            env=flatpak_fake("org.example.Steam"))[0]

        self.assertTrue(command.endswith("org.other.Steam"))

    def test_a_native_install_has_no_overrides_to_offer(self):
        failed = [self.make_failure("/games")]

        self.assertEqual(perms.override_commands(failed, env=make_env()), [])


class CapabilityTests(unittest.TestCase):
    def test_a_native_install_has_no_sandbox_capabilities_to_report(self):
        run = Mock(side_effect=AssertionError("the sandbox was consulted"))
        with patch.object(perms.subprocess, "run", run):
            self.assertEqual(perms.missing_capabilities(env=make_env()), [])

        run.assert_not_called()

    def test_every_capability_is_probed_inside_the_named_sandbox(self):
        stub = SandboxStub(stdout="Y\nY\nY\n")
        with patch.object(perms.subprocess, "run", stub):
            perms.missing_capabilities(env=flatpak_fake("org.example.Steam"))

        cmd = stub.calls[0].cmd
        self.assertEqual(cmd[:4],
                         ["flatpak", "run", "--command=sh", "org.example.Steam"])
        self.assertEqual(len(stub.script.splitlines()),
                         len(perms.CAPABILITY_PROBES))

    def test_a_fully_permitted_sandbox_is_missing_nothing(self):
        stub = SandboxStub(stdout="Y\n" * len(perms.CAPABILITY_PROBES))
        with patch.object(perms.subprocess, "run", stub):
            self.assertEqual(perms.missing_capabilities(env=flatpak_fake()), [])

    def test_every_revoked_capability_is_reported_with_its_fix(self):
        stub = SandboxStub(stdout="N\n" * len(perms.CAPABILITY_PROBES))
        with patch.object(perms.subprocess, "run", stub):
            missing = perms.missing_capabilities(
                env=flatpak_fake("org.example.Steam"))

        self.assertEqual([label for label, _fix in missing],
                         [label for label, _t, _f in perms.CAPABILITY_PROBES])
        for _label, fix in missing:
            self.assertNotIn("{app}", fix)
            self.assertTrue(fix.endswith("org.example.Steam"))
            self.assertTrue(fix.startswith("flatpak override --user"))

    def test_only_the_revoked_capabilities_are_reported(self):
        verdicts = ["Y"] * len(perms.CAPABILITY_PROBES)
        verdicts[1] = "N"
        stub = SandboxStub(stdout="\n".join(verdicts) + "\n")
        with patch.object(perms.subprocess, "run", stub):
            missing = perms.missing_capabilities(env=flatpak_fake())

        self.assertEqual([label for label, _fix in missing],
                         [perms.CAPABILITY_PROBES[1][0]])

    def test_an_explicit_application_id_beats_the_environment(self):
        stub = SandboxStub(stdout="N\n" * len(perms.CAPABILITY_PROBES))
        with patch.object(perms.subprocess, "run", stub):
            missing = perms.missing_capabilities(
                app="org.other.Steam", env=flatpak_fake("org.example.Steam"))

        self.assertEqual(stub.calls[0].cmd[3], "org.other.Steam")
        self.assertTrue(missing[0][1].endswith("org.other.Steam"))

    def test_every_probe_offers_a_command_that_would_fix_it(self):
        for label, test, fix in perms.CAPABILITY_PROBES:
            with self.subTest(label=label):
                self.assertTrue(label)
                self.assertTrue(test)
                self.assertIn("{app}", fix)


class KeywordOnlyTests(unittest.TestCase):
    """The application id and the environment are named at every call: their
    order differs between the two functions, and a positional call would pass
    one for the other."""

    def test_the_capability_probe_takes_no_positional_argument(self):
        with self.assertRaises(TypeError):
            perms.missing_capabilities("org.example.Steam")

    def test_the_override_commands_take_the_failures_only_by_position(self):
        with self.assertRaises(TypeError):
            perms.override_commands([], "org.example.Steam")

    def test_the_env_is_required_wherever_it_is_taken(self):
        # There is no fallback to the process environment, which named the
        # backend by a rule of its own.
        app = "org.example.Steam"
        for name, call in (
                ("missing_capabilities",
                 lambda: perms.missing_capabilities(app=app)),
                ("override_commands",
                 lambda: perms.override_commands([], app=app)),
                ("is_flatpak_backend", lambda: perms.is_flatpak_backend()),
                ("_flatpak_app", lambda: perms._flatpak_app())):
            with self.subTest(call=name), self.assertRaises(TypeError):
                call()


class CapabilityProbeFailureTests(unittest.TestCase):
    """A probe that never ran must not read as a probe that found nothing."""

    def test_a_sandbox_that_cannot_be_reached_is_not_a_clean_bill(self):
        stub = SandboxStub(raises=FileNotFoundError(2, "flatpak"))
        with patch.object(perms.subprocess, "run", stub):
            with self.assertRaises(perms.ProbeUnavailable):
                perms.missing_capabilities(env=flatpak_fake())

    def test_an_answer_short_of_one_line_per_probe_is_not_a_clean_bill(self):
        stub = SandboxStub(stdout="Y\n")
        with patch.object(perms.subprocess, "run", stub):
            with self.assertRaises(perms.ProbeUnavailable):
                perms.missing_capabilities(env=flatpak_fake())

    def test_the_reason_the_sandbox_gave_is_part_of_the_message(self):
        failed = SimpleNamespace(
            stdout="", stderr="error: app/org.example.Steam not installed\n",
            returncode=1)
        with patch.object(perms.subprocess, "run", return_value=failed):
            with self.assertRaises(perms.ProbeUnavailable) as caught:
                perms.missing_capabilities(env=flatpak_fake())

        self.assertIn("not installed", str(caught.exception))


class ReportTests(unittest.TestCase):
    """report() writes out the requirements a check returned; it asks
    nothing of its own."""

    def test_an_empty_configuration_reports_nothing(self):
        reqs = perms.check(make_env())

        self.assertEqual(perms.report(reqs), "")
        self.assertEqual(reqs, [])

    def test_a_passing_requirement_is_shown_as_ok_without_the_reason(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_steam_root(d)
            reqs = perms.check(make_env(steam_root=root))
            text = perms.report(reqs)

        self.assertIn("ok", text)
        self.assertIn("Steam installation", text)
        self.assertIn(str(root), text)
        self.assertNotIn("holds the Steam Linux Runtime", text)
        self.assertEqual([r.ok for r in reqs], [True])

    def test_a_denied_requirement_is_shown_with_the_reason_it_matters(self):
        with tempfile.TemporaryDirectory() as d:
            tool = make_tool_dir(d)
            (tool / "proton").chmod(0o644)
            reqs = perms.check(make_env(tool_dir=tool))
            text = perms.report(reqs)

        self.assertIn("DENIED", text)
        self.assertIn("the sandbox executes this script", text)
        self.assertEqual([r.ok for r in reqs], [False])
        self.assertEqual(reqs[0].target, tool / "proton")

    def test_a_question_that_could_not_be_asked_is_shown_as_unknown(self):
        with tempfile.TemporaryDirectory() as d:
            prefix = Path(d) / "prefix"
            stub = SandboxStub(raises=FileNotFoundError(2, "flatpak"))
            with patch.object(perms.subprocess, "run", stub):
                reqs = perms.check(flatpak_fake(prefix_root=prefix))
                text = perms.report(reqs)

        self.assertIn("unknown", text)
        self.assertNotIn("DENIED", text)
        self.assertEqual([r.ok for r in reqs], [None])

    def test_requirements_are_reported_in_the_order_they_were_derived(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_steam_root(d)
            prefix = Path(d) / "prefix"
            env = make_env(steam_root=root, prefix_root=prefix)
            text = perms.report(perms.check(env))
            labels = [r.label for r in perms.requirements(env)]

        positions = [text.index(label) for label in labels]
        self.assertEqual(positions, sorted(positions))

    def test_an_unanswered_requirement_is_reported_apart_from_the_denied(self):
        with tempfile.TemporaryDirectory() as d:
            lib = Path(d) / "Games"
            (lib / "steamapps").mkdir(parents=True)
            (lib / "steamapps" / "appmanifest_1.acf").write_text("body")
            stub = SandboxStub(replies={1: "N"})
            with patch.object(perms.subprocess, "run", stub):
                reqs = perms.check(flatpak_fake(library_roots=[lib]))
                text = perms.report(reqs)

        self.assertEqual([r.ok for r in reqs], [None, False])
        self.assertEqual([line.split()[0] for line in text.splitlines()
                          if line.split()[0] in ("ok", "DENIED", "unknown")],
                         ["unknown", "DENIED"])
        self.assertEqual(len(stub.calls), 1)


class SandboxVerdictTests(unittest.TestCase):
    """sandbox_verdict: the check and the capability probe, as the setup
    wizard, the review of a settings change and perms.main ask them."""

    def verdict(self, reqs=(), caps=(), check_error=None, probe_error=None):
        check = Mock(return_value=list(reqs), side_effect=check_error)
        probe = Mock(return_value=list(caps), side_effect=probe_error)
        with patch.object(perms, "check", check), \
                patch.object(perms, "missing_capabilities", probe):
            verdict = perms.sandbox_verdict(flatpak_fake())
        return verdict, probe

    def requirement(self, ok, detail=""):
        r = perms.Requirement("Wine prefix", "/prefix", "write")
        r.ok, r.detail = ok, detail
        return r

    def test_it_holds_the_four_answers_and_nothing_else(self):
        self.assertEqual(perms.SandboxVerdict._fields,
                         ("reqs", "failed", "caps", "notes"))

    def test_a_check_that_raised_is_a_note_that_names_the_error(self):
        verdict, probe = self.verdict(check_error=OSError("no flatpak here"))

        self.assertEqual(verdict, perms.SandboxVerdict(
            [], [], [], ["OSError: no flatpak here"]))
        probe.assert_not_called()

    def test_a_probe_the_sandbox_could_not_answer_is_a_note(self):
        ok = self.requirement(True)
        verdict, _probe = self.verdict(
            reqs=[ok], probe_error=perms.ProbeUnavailable("no answer"))

        self.assertEqual(verdict, perms.SandboxVerdict(
            [ok], [], [], ["Capabilities could not be checked: no answer"]))

    def test_an_unanswered_requirement_is_the_first_note(self):
        unknown = self.requirement(None, "the sandbox never replied")
        denied = self.requirement(False)
        verdict, _probe = self.verdict(
            reqs=[unknown, denied],
            probe_error=perms.ProbeUnavailable("no answer"))

        self.assertEqual(verdict.reqs, [unknown, denied])
        self.assertEqual(verdict.failed, [denied])
        self.assertEqual(verdict.notes, [
            "1 check(s) could not be run: the sandbox never replied",
            "Capabilities could not be checked: no answer"])

    def test_an_unanswered_requirement_without_a_detail_says_so(self):
        verdict, _probe = self.verdict(reqs=[self.requirement(None)])

        self.assertEqual(verdict.notes, [
            "1 check(s) could not be run: no answer from the sandbox"])

    def test_a_missing_capability_is_returned_with_its_fix(self):
        caps = [("GPU access", "flatpak override --user --device=dri x")]
        verdict, _probe = self.verdict(reqs=[self.requirement(True)], caps=caps)

        self.assertEqual((verdict.failed, verdict.caps, verdict.notes),
                         ([], caps, []))

    def test_any_other_error_of_the_probe_is_not_dressed_up_as_a_note(self):
        with self.assertRaises(KeyError):
            self.verdict(reqs=[self.requirement(True)],
                         probe_error=KeyError("renamed"))


class TwoSandboxQuestions:
    """The sandbox as perms.main asks it: the requirement script first, then
    the capability probe, which this answers with CAPS."""

    def __init__(self, check_stub, caps="Y\nY\nY\n"):
        self.check_stub = check_stub
        self.caps = caps
        self.calls = 0

    def __call__(self, cmd, **kwargs):
        self.calls += 1
        if self.calls == 1:
            return self.check_stub(cmd, **kwargs)
        return SimpleNamespace(stdout=self.caps, stderr="", returncode=0)


class MainTests(unittest.TestCase):
    """What `python3 winsteam_perms.py` prints and returns; winsteam-setup.sh
    reads its exit status."""

    def run_main(self, env, sandbox):
        import contextlib
        import io
        import winsteam.env as env_module
        out = io.StringIO()
        with patch.object(perms.subprocess, "run", sandbox), \
                patch.object(env_module, "env", env), \
                contextlib.redirect_stdout(out):
            rc = perms.main([])
        return rc, out.getvalue()

    def prefix_and_library(self, d):
        prefix = Path(d) / "prefix"
        lib = Path(d) / "Games"
        (lib / "steamapps").mkdir(parents=True)
        (lib / "steamapps" / "appmanifest_1.acf").write_text("body")
        env = make_env(prefix_root=prefix, library_roots=[lib], flatpak=True,
                       flatpak_app="org.example.Steam")
        index = next(i for i, r in enumerate(perms.requirements(env))
                     if r.target == prefix or prefix in Path(r.target).parents)
        return env, prefix, index

    def test_a_check_the_sandbox_never_answered_fails(self):
        with tempfile.TemporaryDirectory() as d:
            env, _prefix, _i = self.prefix_and_library(d)
            check = SandboxStub(raises=subprocess.TimeoutExpired("flatpak", 30))
            sandbox = TwoSandboxQuestions(check)
            rc, out = self.run_main(env, sandbox)
            total = len(perms.requirements(env))

        self.assertEqual(rc, 1)
        self.assertEqual(sandbox.calls, 2)
        self.assertIn(f"{total} check(s) could not be run: "
                      "could not ask the sandbox", out)
        self.assertNotIn("reachable", out)

    def test_one_unanswered_question_among_answered_ones_fails(self):
        with tempfile.TemporaryDirectory() as d:
            env, prefix, i = self.prefix_and_library(d)
            check = SandboxStub(replies={i: "W"}, targets={i: prefix}, land=[i])
            rc, out = self.run_main(env, TwoSandboxQuestions(check))
            total = len(perms.requirements(env))

        self.assertEqual(rc, 1)
        self.assertIn(f"{total - 1} check(s) could not be run", out)
        self.assertNotIn("reachable", out)

    def test_a_denied_folder_and_an_unanswered_one_are_both_named(self):
        with tempfile.TemporaryDirectory() as d:
            lib = Path(d) / "Games"
            (lib / "steamapps").mkdir(parents=True)
            (lib / "steamapps" / "appmanifest_1.acf").write_text("body")
            env = make_env(library_roots=[lib], flatpak=True,
                           flatpak_app="org.example.Steam")
            rc, out = self.run_main(env, TwoSandboxQuestions(
                SandboxStub(replies={1: "N"})))

        self.assertEqual(rc, 1)
        self.assertIn("flatpak override --user --filesystem=", out)
        self.assertIn("1 check(s) could not be run", out)
        # Each requirement is listed first, with what the sandbox said.
        states = [line.split()[0] for line in out.splitlines()
                  if line.strip() and line.split()[0] in ("ok", "DENIED",
                                                          "unknown")]
        self.assertEqual(states, ["unknown", "DENIED"])
        self.assertIn(str(lib / "steamapps"), out)

    def test_everything_answered_and_present_is_reachable(self):
        with tempfile.TemporaryDirectory() as d:
            prefix = Path(d) / "prefix"
            env = make_env(prefix_root=prefix, flatpak=True,
                           flatpak_app="org.example.Steam")
            check = SandboxStub(replies={0: "W"}, targets={0: prefix}, land=[0])
            rc, out = self.run_main(env, TwoSandboxQuestions(check))

        self.assertEqual(rc, 0)
        self.assertIn("Everything WinSteam needs is reachable.", out)
        self.assertNotIn("could not be run", out)

    def test_a_revoked_capability_with_every_folder_answered_fails(self):
        with tempfile.TemporaryDirectory() as d:
            prefix = Path(d) / "prefix"
            env = make_env(prefix_root=prefix, flatpak=True,
                           flatpak_app="org.example.Steam")
            check = SandboxStub(replies={0: "W"}, targets={0: prefix}, land=[0])
            rc, out = self.run_main(env, TwoSandboxQuestions(check, "N\nY\nY\n"))

        self.assertEqual(rc, 1)
        self.assertIn("Controllers (raw HID) is unavailable", out)
        self.assertNotIn("could not be run", out)


_REAL_RUN = subprocess.run


class LocalShellSandbox:
    """Runs the generated script for real, against the host filesystem.

    Models the case that matters most and is hardest to fake by hand: a
    sandbox that genuinely shares everything. Whatever the script asks, it
    gets the true answer, so any requirement coming back denied is the check
    disagreeing with itself rather than a permission problem.
    """

    def __init__(self):
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(SimpleNamespace(cmd=list(cmd), kwargs=dict(kwargs)))
        done = _REAL_RUN(["sh", "-c", cmd[-1]], capture_output=True, text=True)
        return SimpleNamespace(stdout=done.stdout, stderr=done.stderr,
                               returncode=done.returncode)


class DirectoryReadTests(unittest.TestCase):
    """A read requirement whose target is a folder rather than a file."""

    def check_against_a_sharing_sandbox(self, env):
        shell = LocalShellSandbox()
        env.flatpak = True
        with patch.object(perms.subprocess, "run", shell):
            return perms.check(env)

    def test_a_shared_folder_is_not_reported_as_a_different_folder(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_steam_root(d)
            reqs = self.check_against_a_sharing_sandbox(make_env(steam_root=root))

        self.assertEqual([r.mode for r in reqs], ["read"])
        self.assertIs(reqs[0].ok, True, reqs[0].detail)

    def test_a_first_install_with_no_proton_yet_is_answered(self):
        # It used to stay unanswered ("cannot tell whether the sandbox sees
        # the host's ..."), and the wizard does not start an install on an
        # unanswered check: first-time setup under Flatpak could not begin.
        with tempfile.TemporaryDirectory() as d:
            tool = Path(d) / "compatibilitytools.d" / "Proton"
            tool.mkdir(parents=True)
            reqs = self.check_against_a_sharing_sandbox(make_env(tool_dir=tool))

            self.assertIs(reqs[0].ok, True, reqs[0].detail)
            self.assertEqual(os.listdir(tool), [])

    def test_an_empty_folder_for_builds_that_is_shared_passes(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_steam_root(d)
            compat = root / "compatibilitytools.d"
            compat.mkdir()
            env = make_env(tool_dir=compat, compat_dir=compat)
            reqs = self.check_against_a_sharing_sandbox(env)

            self.assertEqual([r.label for r in reqs], ["Proton build"])
            self.assertIs(reqs[0].ok, True, reqs[0].detail)
            self.assertEqual(os.listdir(compat), [])

    def test_a_folder_for_builds_that_does_not_exist_is_made_and_passes(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_steam_root(d)
            compat = root / "compatibilitytools.d"
            env = make_env(tool_dir=compat / "wineland-1", compat_dir=compat)
            reqs = self.check_against_a_sharing_sandbox(env)

            self.assertTrue(compat.is_dir())
            self.assertFalse((compat / "wineland-1").exists())
            self.assertIs(reqs[0].ok, True, reqs[0].detail)
            self.assertEqual(os.listdir(compat), [])

    def test_an_empty_folder_the_sandbox_shows_its_own_copy_of_is_denied(self):
        # The sandbox's private home shows an empty folder of the same name.
        # Its listing is the listing of nothing.
        nothing = hashlib.md5(b"").hexdigest()
        with tempfile.TemporaryDirectory() as d:
            root = make_steam_root(d)
            compat = root / "compatibilitytools.d"
            compat.mkdir()
            stub = SandboxStub(replies={0: "L " + nothing})
            with patch.object(perms.subprocess, "run", stub):
                reqs = perms.check(
                    flatpak_fake(tool_dir=compat, compat_dir=compat))

            self.assertIs(reqs[0].ok, False)
            self.assertIn("different folder", reqs[0].detail)
            self.assertEqual(
                perms.override_commands(reqs, app="x.y.Z",
                                        env=flatpak_fake()),
                ["flatpak override --user --filesystem="
                 + shlex.quote(str(compat)) + " x.y.Z"])
            self.assertEqual(os.listdir(compat), [])

    def test_the_mark_is_in_the_folder_while_the_sandbox_is_asked(self):
        seen = {}
        with tempfile.TemporaryDirectory() as d:
            root = make_steam_root(d)
            compat = root / "compatibilitytools.d"
            compat.mkdir()

            def run(cmd, **kwargs):
                seen["during"] = os.listdir(compat)
                return SimpleNamespace(stdout="", stderr="", returncode=0)

            with patch.object(perms.subprocess, "run", run):
                perms.check(flatpak_fake(tool_dir=compat, compat_dir=compat))

            self.assertEqual(len(seen["during"]), 1)
            self.assertRegex(seen["during"][0], r"^\.winsteam-probe-[0-9a-f]{12}-0$")
            self.assertEqual(os.listdir(compat), [])

    def test_the_mark_is_removed_when_the_sandbox_cannot_be_asked(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_steam_root(d)
            compat = root / "compatibilitytools.d"
            compat.mkdir()
            stub = SandboxStub(raises=OSError("no flatpak"))
            with patch.object(perms.subprocess, "run", stub):
                reqs = perms.check(
                    flatpak_fake(tool_dir=compat, compat_dir=compat))

            self.assertIsNone(reqs[0].ok)
            self.assertEqual(os.listdir(compat), [])

    def test_a_folder_that_holds_something_gets_no_mark(self):
        seen = {}
        with tempfile.TemporaryDirectory() as d:
            root = make_steam_root(d)

            def run(cmd, **kwargs):
                seen["during"] = sorted(os.listdir(root))
                return SimpleNamespace(stdout="", stderr="", returncode=0)

            with patch.object(perms.subprocess, "run", run):
                perms.check(flatpak_fake(steam_root=root))

        self.assertEqual(seen["during"], ["steamapps"])

    def test_only_a_folder_that_is_read_is_marked(self):
        # The prefix is empty before a first install too, and is tested by
        # the sandbox writing into it, not by a mark of the host's.
        seen = {}
        with tempfile.TemporaryDirectory() as d:
            prefix = Path(d) / "prefix-1"

            def run(cmd, **kwargs):
                seen["during"] = os.listdir(prefix)
                return SimpleNamespace(stdout="", stderr="", returncode=0)

            with patch.object(perms.subprocess, "run", run):
                perms.check(flatpak_fake(prefix_root=prefix))

        self.assertEqual(seen["during"], [])

    @unittest.skipIf(IS_ROOT, ROOT_SKIP)
    def test_an_empty_folder_nothing_can_be_written_into_stays_unanswered(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_steam_root(d)
            compat = root / "compatibilitytools.d"
            compat.mkdir()
            compat.chmod(0o555)
            try:
                reqs = self.check_against_a_sharing_sandbox(
                    make_env(tool_dir=compat, compat_dir=compat))
            finally:
                compat.chmod(0o755)

        self.assertIsNone(reqs[0].ok)
        self.assertIn("cannot tell", reqs[0].detail)

    def test_a_folder_the_sandbox_cannot_see_is_still_denied(self):
        with tempfile.TemporaryDirectory() as d:
            reqs = self.check_against_a_sharing_sandbox(
                make_env(steam_root=Path(d) / "gone"))

        self.assertIs(reqs[0].ok, False)

    def test_a_folder_holding_something_else_is_denied(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_steam_root(d)
            stub = SandboxStub(replies={0: "L " + "0" * 32})
            with patch.object(perms.subprocess, "run", stub):
                reqs = perms.check(flatpak_fake(steam_root=root))

        self.assertIs(reqs[0].ok, False)
        self.assertIn(str(root), reqs[0].detail)


class CheckDoesNotCreateDirectoriesTests(unittest.TestCase):
    def test_an_unmounted_library_is_not_created_by_the_sandbox_check(self):
        with tempfile.TemporaryDirectory() as d:
            lib = Path(d) / "mnt" / "games"
            stub = SandboxStub(replies={0: "N"}, targets={0: lib})
            with patch.object(perms.subprocess, "run", stub):
                perms.check(flatpak_fake(library_roots=[lib]))

            self.assertFalse(lib.exists())

    def test_an_unmounted_library_is_not_created_by_the_native_check(self):
        with tempfile.TemporaryDirectory() as d:
            lib = Path(d) / "mnt" / "games"
            reqs = perms.check(make_env(library_roots=[lib]))

            self.assertFalse(lib.exists())
            self.assertIs(reqs[0].ok, False)

    def test_the_prefix_is_made_with_the_folders_above_it(self):
        # As setup makes it. The sandbox says no here, so nothing but the
        # check itself can have made the folder.
        with tempfile.TemporaryDirectory() as d:
            prefix = Path(d) / "state" / "winsteam" / "prefix-1"
            stub = SandboxStub(replies={0: "N"})
            with patch.object(perms.subprocess, "run", stub):
                perms.check(flatpak_fake(prefix_root=prefix))

            self.assertTrue(prefix.is_dir())

    def test_the_folder_for_builds_is_not_made_where_there_is_no_steam(self):
        # One level only: a path that names no installation must not grow one.
        with tempfile.TemporaryDirectory() as d:
            compat = Path(d) / "no-such-steam" / "compatibilitytools.d"
            stub = SandboxStub(replies={0: "N"})
            with patch.object(perms.subprocess, "run", stub):
                reqs = perms.check(
                    flatpak_fake(tool_dir=compat, compat_dir=compat))

            self.assertFalse(compat.parent.exists())
            self.assertIs(reqs[0].ok, False)

    def test_the_native_check_makes_the_folder_for_builds_too(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_steam_root(d)
            compat = root / "compatibilitytools.d"
            reqs = perms.check(make_env(tool_dir=compat, compat_dir=compat))

            self.assertTrue(compat.is_dir())
            self.assertIs(reqs[0].ok, True)

    def test_the_wine_prefix_is_still_created_so_it_can_be_tested(self):
        with tempfile.TemporaryDirectory() as d:
            prefix = Path(d) / "prefix"
            reqs = perms.check(make_env(prefix_root=prefix))

            self.assertTrue(prefix.is_dir())
            self.assertIs(reqs[0].ok, True)


class ProbeCleanupTests(unittest.TestCase):
    def test_a_writable_folder_passes_even_if_the_probe_cannot_be_removed(self):
        with tempfile.TemporaryDirectory() as d:
            prefix = Path(d) / "prefix"
            with patch.object(
                    perms.Path, "unlink",
                    side_effect=PermissionError(13, "Permission denied")):
                reqs = perms.check(make_env(prefix_root=prefix))

        self.assertIs(reqs[0].ok, True, reqs[0].detail)


class SampleFileOrderTests(unittest.TestCase):
    def test_the_same_folder_always_yields_the_same_file(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("m.bin", "a.bin", "z.bin"):
                (Path(d) / name).write_text("content")
            scrambled = [(d, [], ["z.bin", "m.bin", "a.bin"])]

            with patch.object(perms.os, "walk", return_value=iter(scrambled)):
                first = perms._sample_file(d)

            self.assertEqual(first, Path(d) / "a.bin")
            self.assertEqual(perms._sample_file(d), first)


class SandboxErrorReportingTests(unittest.TestCase):
    def test_the_reason_flatpak_gave_is_carried_into_the_detail(self):
        failed = SimpleNamespace(
            stdout="", stderr="error: app/org.example.Steam/x86_64/stable not "
                              "installed\n", returncode=1)
        with tempfile.TemporaryDirectory() as d:
            prefix = Path(d) / "prefix"
            with patch.object(perms.subprocess, "run", return_value=failed):
                reqs = perms.check(flatpak_fake(prefix_root=prefix))

        self.assertIsNone(reqs[0].ok)
        self.assertIn("not installed", reqs[0].detail)


class DuplicateRequirementTests(unittest.TestCase):
    def test_a_library_listed_twice_is_only_checked_once(self):
        with tempfile.TemporaryDirectory() as d:
            lib = Path(d) / "Games"
            (lib / "steamapps").mkdir(parents=True)
            (lib / "steamapps" / "appmanifest_1.acf").write_text("body")

            reqs = perms.requirements(make_env(library_roots=[lib, lib]))

        keys = [(r.mode, str(r.target)) for r in reqs]
        self.assertEqual(len(keys), len(set(keys)))


if __name__ == "__main__":
    unittest.main()
