import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

import winsteam.renderer.dxwrapper as dxwrapper
from winsteam.env import env
from winsteam.severity import ConfigIssue
from winsteam.renderer.dxwrapper import (
    MARKER_NAME,
    VERSION,
    DxvkSelection,
    cleanup,
    conflicting_files,
    ensure_d3d8_backend,
    parse_ini,
    prepare,
    render_ini,
)
import winsteam.atomicfile as atomicfile
import winsteam.pinned_archive as archive_transport

ROOT = Path(__file__).resolve().parents[1]


class _Response:
    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _size):
        return self.data


def _archive_bytes():
    output = BytesIO()
    with zipfile.ZipFile(output, "w") as bundle:
        for member, destination in dxwrapper.ARCHIVE_MEMBERS.items():
            bundle.writestr(member, f"payload:{destination}".encode())
    return output.getvalue()


class RuntimeRootTests(unittest.TestCase):
    def test_explicit_root_wins_over_the_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"WINSTEAM_CACHE": "/nowhere"}):
                self.assertEqual(
                    dxwrapper.runtime_root(directory),
                    Path(directory) / "dxwrapper" / dxwrapper.VERSION,
                )

    def test_cache_environment_variable_selects_the_base(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"WINSTEAM_CACHE": directory}):
                env.reload()
                self.addCleanup(env.reload)
                self.assertEqual(
                    dxwrapper.runtime_root(),
                    Path(directory) / "dxwrapper" / dxwrapper.VERSION,
                )

    def test_falls_back_to_the_user_cache_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            environment = {"HOME": directory}
            with patch.dict(os.environ, environment, clear=False):
                os.environ.pop("WINSTEAM_CACHE", None)
                os.environ.pop("XDG_CACHE_HOME", None)
                env.reload()
                self.addCleanup(env.reload)
                self.assertEqual(
                    dxwrapper.runtime_root(),
                    Path(directory) / ".cache" / "winsteam"
                    / "dxwrapper" / dxwrapper.VERSION,
                )

    def test_every_archive_member_is_required_for_readiness(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            base = dxwrapper.runtime_root(root)
            base.mkdir(parents=True)
            names = sorted(dxwrapper.ARCHIVE_MEMBERS.values())
            for name in names:
                (base / name).write_bytes(b"x")
            self.assertTrue(dxwrapper.runtime_ready(root))

            # Readiness must not survive the loss of any single member,
            # otherwise a half-extracted cache is treated as installed.
            for name in names:
                (base / name).unlink()
                self.assertFalse(dxwrapper.runtime_ready(root), name)
                (base / name).write_bytes(b"x")

    def test_a_directory_in_place_of_a_member_is_not_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            base = dxwrapper.runtime_root(root)
            base.mkdir(parents=True)
            for name in dxwrapper.ARCHIVE_MEMBERS.values():
                (base / name).write_bytes(b"x")
            (base / "ddraw.dll").unlink()
            (base / "ddraw.dll").mkdir()

            self.assertFalse(dxwrapper.runtime_ready(root))


class InstallRuntimeTests(unittest.TestCase):
    def test_verified_archive_is_extracted_to_the_flat_layout(self):
        archive = _archive_bytes()
        with tempfile.TemporaryDirectory() as directory, patch.object(
            dxwrapper, "ARCHIVE_SHA256", hashlib.sha256(archive).hexdigest()
        ), patch.object(
            archive_transport.urllib.request, "urlopen", return_value=_Response(archive)
        ):
            base = dxwrapper.install_runtime(directory)

            self.assertTrue(dxwrapper.runtime_ready(directory))
            for member, destination in dxwrapper.ARCHIVE_MEMBERS.items():
                self.assertEqual(
                    (base / destination).read_bytes(),
                    f"payload:{destination}".encode(),
                    member,
                )
            # The stub DLLs live in a subdirectory inside the archive and must
            # be flattened, not mirrored, into the cache.
            self.assertFalse((base / "Stub").exists())

    def test_a_ready_cache_is_never_downloaded_again(self):
        with tempfile.TemporaryDirectory() as directory:
            base = dxwrapper.runtime_root(directory)
            base.mkdir(parents=True)
            for name in dxwrapper.ARCHIVE_MEMBERS.values():
                (base / name).write_bytes(b"cached")
            opener = Mock(side_effect=AssertionError("network was contacted"))
            with patch.object(archive_transport.urllib.request, "urlopen", opener):
                self.assertEqual(dxwrapper.install_runtime(directory), base)

            opener.assert_not_called()
            self.assertEqual((base / "ddraw.dll").read_bytes(), b"cached")

    def test_a_plain_http_download_is_refused_before_any_request(self):
        opener = Mock(side_effect=AssertionError("network was contacted"))
        with tempfile.TemporaryDirectory() as directory, patch.object(
            dxwrapper, "ARCHIVE_URL", "http://github.com/x/dxwrapper.zip"
        ), patch.object(archive_transport.urllib.request, "urlopen", opener):
            with self.assertRaisesRegex(ValueError, "github.com over HTTPS"):
                dxwrapper.install_runtime(directory)

        opener.assert_not_called()

    def test_a_foreign_download_host_is_refused(self):
        opener = Mock(side_effect=AssertionError("network was contacted"))
        with tempfile.TemporaryDirectory() as directory, patch.object(
            dxwrapper, "ARCHIVE_URL", "https://github.com.evil.example/a.zip"
        ), patch.object(archive_transport.urllib.request, "urlopen", opener):
            with self.assertRaisesRegex(ValueError, "github.com over HTTPS"):
                dxwrapper.install_runtime(directory)

        opener.assert_not_called()

    def test_an_oversized_response_is_rejected_without_extraction(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            dxwrapper, "MAX_ARCHIVE_SIZE", 8
        ), patch.object(
            archive_transport.urllib.request,
            "urlopen",
            return_value=_Response(b"x" * 9),
        ):
            with self.assertRaisesRegex(ValueError, "size limit"):
                dxwrapper.install_runtime(directory)

            self.assertFalse(dxwrapper.runtime_root(directory).exists())

    def test_a_tampered_archive_is_rejected_and_reports_its_digest(self):
        payload = b"not the pinned release"
        with tempfile.TemporaryDirectory() as directory, patch.object(
            archive_transport.urllib.request,
            "urlopen",
            return_value=_Response(payload),
        ):
            with self.assertRaises(ValueError) as caught:
                dxwrapper.install_runtime(directory)

            self.assertIn("checksum mismatch", str(caught.exception))
            self.assertIn(hashlib.sha256(payload).hexdigest(),
                          str(caught.exception))
            self.assertFalse(dxwrapper.runtime_root(directory).exists())


class ParseIniIssuesTests(unittest.TestCase):
    def test_it_returns_the_shared_issue_record(self):
        issues = dxwrapper.parse_ini_issues("Orphan=1\n[A]\nB=1\nB=2\n")

        self.assertEqual(len(issues), 2)
        for issue in issues:
            self.assertIs(type(issue), ConfigIssue)

    def test_a_well_formed_file_reports_nothing(self):
        text = (
            "; a comment\n"
            "# another comment\n"
            "\n"
            "[Compatibility]\n"
            "DpiAware=1\n"
            "\n"
            "[ Dd7to9 ]\n"
            "DdrawCustomWidth=2880\n"
        )
        self.assertEqual(dxwrapper.parse_ini_issues(text), [])

    def test_empty_input_reports_nothing(self):
        self.assertEqual(dxwrapper.parse_ini_issues(""), [])
        self.assertEqual(dxwrapper.parse_ini_issues(None), [])

    def test_a_repeated_setting_names_both_lines_and_both_values(self):
        text = "[Dd7to9]\nDdrawCustomWidth=1920\nDdrawCustomWidth=2880\n"

        issues = dxwrapper.parse_ini_issues(text)

        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].category, "Repeated dxwrapper setting")
        self.assertEqual(issues[0].key, "dxwrapper.Dd7to9.DdrawCustomWidth")
        self.assertIn("2", issues[0].reason)
        self.assertIn("3", issues[0].reason)
        self.assertIn("1920", issues[0].reason)
        self.assertIn("2880", issues[0].reason)

    def test_the_same_name_in_different_sections_is_not_a_repeat(self):
        text = "[A]\nWidth=1\n[B]\nWidth=2\n"

        self.assertEqual(dxwrapper.parse_ini_issues(text), [])

    def test_a_setting_before_any_section_header_is_flagged(self):
        issues = dxwrapper.parse_ini_issues("Orphan=1\n[A]\nB=2\n")

        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].category, "Unrecognized dxwrapper line")
        self.assertEqual(issues[0].key, "line 1")

    def test_a_line_without_an_assignment_is_flagged_with_its_number(self):
        issues = dxwrapper.parse_ini_issues("[A]\nB=2\nrubbish\n")

        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].category, "Unrecognized dxwrapper line")
        self.assertEqual(issues[0].key, "line 3")
        self.assertIn("Line 3", issues[0].reason)

    def test_comments_and_blank_lines_never_shift_reported_line_numbers(self):
        text = "\n; note\n\n[A]\n\nrubbish\n"

        issues = dxwrapper.parse_ini_issues(text)

        self.assertEqual([issue.key for issue in issues], ["line 6"])

    def test_a_third_occurrence_is_compared_against_the_second(self):
        text = "[A]\nB=1\nB=2\nB=3\n"

        issues = dxwrapper.parse_ini_issues(text)

        self.assertEqual(len(issues), 2)
        self.assertIn("'2'", issues[1].reason)
        self.assertIn("'3'", issues[1].reason)

    def test_rendered_output_is_always_free_of_issues(self):
        cases = (
            {},
            {"dxwrapper.Dd7to9.DdrawCustomWidth": "2880"},
            {"dxwrapper.A.B": "on", "dxwrapper.A.C": "off",
             "dxwrapper.Z.Y": "7"},
            {"dxwrapper.Compatibility.DpiAware": "yes"},
        )
        for mode in (None, "ddraw", "d3d8"):
            for values in cases:
                with self.subTest(mode=mode, values=sorted(values)):
                    text = dxwrapper.render_ini(values, mode)
                    self.assertEqual(dxwrapper.parse_ini_issues(text), [])


class RenderIniTests(unittest.TestCase):
    def test_boolean_spellings_collapse_to_one_and_zero(self):
        values = {
            f"dxwrapper.A.K{index}": word
            for index, word in enumerate(
                ("1", "true", "TRUE", "yes", "On",
                 "0", "false", "No", "OFF", " off ")
            )
        }

        text = dxwrapper.render_ini(values)

        self.assertEqual(text.count("=1"), 5)
        self.assertEqual(text.count("=0"), 5)

    def test_a_non_boolean_value_is_kept_verbatim_but_trimmed(self):
        text = dxwrapper.render_ini({"dxwrapper.A.Path": "  C:\\Games  "})

        self.assertIn("Path=C:\\Games", text)

    def test_d3d8_mode_enables_only_the_d3d8_converter(self):
        text = dxwrapper.render_ini({}, "d3d8")

        self.assertIn("D3d8to9=1", text)
        self.assertNotIn("Dd7to9", text)
        self.assertIn("EnableD3d9Wrapper=0", text)
        self.assertEqual(text.count("EnableD3d9Wrapper="), 1)

    def test_no_conversion_switches_without_a_mode(self):
        text = dxwrapper.render_ini({"dxwrapper.A.B": "1"}, None)

        self.assertNotIn("Compatibility", text)
        self.assertNotIn("Dd7to9", text)
        self.assertNotIn("D3d8to9", text)
        self.assertNotIn("EnableD3d9Wrapper", text)

    def test_the_overlay_hook_stays_disabled_whatever_the_user_asked_for(self):
        for requested in ("1", "true", "0"):
            with self.subTest(requested=requested):
                text = dxwrapper.render_ini(
                    {"dxwrapper.Compatibility.EnableD3d9Wrapper": requested},
                    "ddraw",
                )

                self.assertEqual(text.count("EnableD3d9Wrapper="), 1)
                self.assertIn("EnableD3d9Wrapper=0", text)

    def test_keys_outside_the_dxwrapper_namespace_are_dropped(self):
        values = {
            "dxvk.A.B": "1",
            "dxwrapper": "1",
            "dxwrapper.A": "1",
            "dxwrapper.A.": "1",
            "": "1",
        }

        text = dxwrapper.render_ini(values)

        self.assertEqual(
            text,
            "; per-game dxwrapper settings managed by WinSteam\n"
            "; https://github.com/elishacloud/dxwrapper\n",
        )

    def test_settings_in_one_section_are_emitted_under_one_header(self):
        values = {
            "dxwrapper.A.One": "1",
            "dxwrapper.B.Two": "2",
            "dxwrapper.A.Three": "3",
        }

        text = dxwrapper.render_ini(values)

        self.assertEqual(text.count("[A]"), 1)
        self.assertEqual(text.count("[B]"), 1)

    def test_a_rendered_file_reads_back_as_the_settings_it_was_given(self):
        cases = (
            {},
            {"dxwrapper.Dd7to9.DdrawCustomWidth": "2880"},
            {"dxwrapper.A.B": "yes", "dxwrapper.Z.Y": "text"},
            {"dxwrapper.Compatibility.DpiAware": "1",
             "dxwrapper.Dd7to9.DdrawCustomHeight": "2160"},
        )
        for mode in (None, "ddraw", "d3d8"):
            for values in cases:
                with self.subTest(mode=mode, values=sorted(values)):
                    expected = {
                        key: dxwrapper._ini_value(value)
                        for key, value in values.items()
                    }
                    parsed = dxwrapper.parse_ini(
                        dxwrapper.render_ini(values, mode)
                    )
                    self.assertEqual(parsed, expected)


class D3d8BackendTests(unittest.TestCase):
    def _tool(self, root: Path) -> Path:
        tool = root / "tool"
        for build in ("dxvk", "dxvk-sarek", "dxvk-low-latency"):
            for arch in ("i386-windows", "x86_64-windows"):
                directory = tool / "files/lib/wine" / build / arch
                directory.mkdir(parents=True)
                for name in ("d3d8.dll", "d3d9.dll"):
                    (directory / name).write_bytes(
                        f"{build}:{arch}:{name}".encode()
                    )
        return tool

    def test_each_build_flag_selects_its_own_dxvk_directory(self):
        cases = (
            (DxvkSelection("/t"), "dxvk"),
            (DxvkSelection("/t", sarek=True), "dxvk-sarek"),
            (DxvkSelection("/t", low_latency=True), "dxvk-low-latency"),
            (DxvkSelection("/t", sarek=True, low_latency=True), "dxvk-sarek"),
        )
        for selection, build in cases:
            with self.subTest(build=build):
                self.assertEqual(
                    dxwrapper.selected_dxvk_dir(selection),
                    Path("/t/files/lib/wine") / build,
                )

    def test_existing_prefix_dlls_are_left_untouched(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tool = self._tool(root)
            prefix = root / "prefix"
            system32 = prefix / "drive_c" / "windows" / "system32"
            system32.mkdir(parents=True)
            (system32 / "d3d9.dll").write_bytes(b"already here")

            installed = dxwrapper.ensure_d3d8_backend(
                DxvkSelection(tool), prefix
            )

            self.assertNotIn(system32 / "d3d9.dll", installed)
            self.assertEqual(len(installed), 3)
            self.assertEqual(
                (system32 / "d3d9.dll").read_bytes(), b"already here"
            )

    def test_nothing_is_copied_when_every_dll_is_already_present(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tool = self._tool(root)
            prefix = root / "prefix"
            for arch in ("syswow64", "system32"):
                target = prefix / "drive_c" / "windows" / arch
                target.mkdir(parents=True)
                for name in ("d3d8.dll", "d3d9.dll"):
                    (target / name).write_bytes(b"already here")

            self.assertEqual(
                dxwrapper.ensure_d3d8_backend(DxvkSelection(tool), prefix), ()
            )

    def test_a_missing_dxvk_build_is_reported_with_the_source_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tool = self._tool(root)
            missing = (
                tool / "files/lib/wine/dxvk/i386-windows/d3d8.dll"
            )
            missing.unlink()

            with self.assertRaises(FileNotFoundError) as caught:
                dxwrapper.ensure_d3d8_backend(
                    DxvkSelection(tool), root / "prefix"
                )

            self.assertEqual(Path(caught.exception.args[0]), missing)


class OwnershipTests(unittest.TestCase):
    def _write_marker(self, target: Path, payload) -> None:
        (target / dxwrapper.MARKER_NAME).write_text(payload)

    def test_a_corrupt_marker_makes_every_present_file_a_conflict(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            (target / "ddraw.dll").write_bytes(b"x")
            self._write_marker(target, "{not json")

            self.assertEqual(
                dxwrapper.conflicting_files(target), (target / "ddraw.dll",)
            )

    def test_a_marker_whose_file_map_is_not_a_mapping_is_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            (target / "ddraw.dll").write_bytes(b"x")
            self._write_marker(
                target, json.dumps({"files": ["ddraw.dll"]})
            )

            self.assertEqual(
                dxwrapper.conflicting_files(target), (target / "ddraw.dll",)
            )

    def test_a_marker_without_a_file_map_is_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            (target / "ddraw.dll").write_bytes(b"x")
            self._write_marker(target, json.dumps({"version": "old"}))

            self.assertEqual(
                dxwrapper.conflicting_files(target), (target / "ddraw.dll",)
            )

    def test_a_missing_target_directory_has_no_conflicts(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(
                dxwrapper.conflicting_files(Path(directory) / "absent"), ()
            )

    def test_d3d8_mode_ignores_a_game_owned_ddraw_dll(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            (target / "ddraw.dll").write_bytes(b"game")
            (target / "d3d8.dll").write_bytes(b"game")

            self.assertEqual(
                dxwrapper.conflicting_files(target, "d3d8"),
                (target / "d3d8.dll",),
            )

    def test_a_selection_names_a_build_and_no_cache(self):
        # The cache the dxwrapper runtime comes from is prepare's own argument.
        with self.assertRaises(TypeError):
            DxvkSelection("/t", cache_root="/cache")  # type: ignore[call-arg]

    def test_conflicts_are_reported_in_a_stable_order(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            for name in ("dxwrapper.ini", "ddraw.dll", "d3d9.dll",
                         "dxwrapper.dll"):
                (target / name).write_bytes(b"game")

            self.assertEqual(
                [path.name for path in dxwrapper.conflicting_files(target)],
                ["d3d9.dll", "ddraw.dll", "dxwrapper.dll", "dxwrapper.ini"],
            )


class PrepareTests(unittest.TestCase):
    def _runtime(self, root: Path) -> Path:
        runtime = dxwrapper.runtime_root(root)
        runtime.mkdir(parents=True)
        for name in dxwrapper.ARCHIVE_MEMBERS.values():
            (runtime / name).write_bytes(name.encode())
        return runtime

    def test_game_owned_files_abort_the_install_and_are_all_named(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / "cache"
            self._runtime(cache)
            target = root / "game"
            target.mkdir()
            (target / "ddraw.dll").write_bytes(b"game")
            (target / "d3d9.dll").write_bytes(b"game")

            with self.assertRaises(FileExistsError) as caught:
                dxwrapper.prepare(target, {}, cache_root=cache)

            message = str(caught.exception)
            self.assertIn("ddraw.dll", message)
            self.assertIn("d3d9.dll", message)
            self.assertEqual((target / "ddraw.dll").read_bytes(), b"game")
            self.assertFalse((target / dxwrapper.MARKER_NAME).exists())

    def test_a_corrupt_cache_is_reported_rather_than_staged(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            empty = root / "empty"
            empty.mkdir()
            target = root / "game"
            with patch.object(dxwrapper, "install_runtime", return_value=empty):
                with self.assertRaises(FileNotFoundError):
                    dxwrapper.prepare(target, {})

            self.assertFalse((target / dxwrapper.MARKER_NAME).exists())

    def test_the_runtime_is_taken_from_the_cache_root_it_is_given(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = self._runtime(root / "elsewhere")
            cache = root / "cache"
            with patch.object(dxwrapper, "install_runtime",
                              return_value=runtime) as installed:
                dxwrapper.prepare(root / "game", {}, cache_root=cache)

            installed.assert_called_once_with(cache)
            self.assertTrue((root / "game" / "ddraw.dll").is_file())

    def test_the_cache_root_defaults_to_the_one_env_names(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = self._runtime(root / "elsewhere")
            with patch.object(dxwrapper, "install_runtime",
                              return_value=runtime) as installed:
                dxwrapper.prepare(root / "game", {})

            installed.assert_called_once_with(None)

    def test_d3d8_mode_stages_the_d3d8_stub_and_its_override(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / "cache"
            self._runtime(cache)
            target = root / "game"

            overrides = dxwrapper.prepare(
                target,
                {"dxwrapper.Dd7to9.DdrawCustomWidth": "2880"},
                mode="d3d8",
                cache_root=cache,
            )

            self.assertEqual(overrides, "d3d8=n,b;d3d9=n,b")
            self.assertTrue((target / "d3d8.dll").is_file())
            self.assertFalse((target / "ddraw.dll").exists())
            self.assertIn("D3d8to9=1", (target / "dxwrapper.ini").read_text())

    def test_the_marker_records_the_digest_of_every_staged_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / "cache"
            self._runtime(cache)
            target = root / "game"

            dxwrapper.prepare(target, {}, cache_root=cache)

            marker = json.loads((target / dxwrapper.MARKER_NAME).read_text())
            self.assertEqual(marker["version"], dxwrapper.VERSION)
            self.assertEqual(
                sorted(marker["files"]),
                ["ddraw.dll", "dxwrapper.dll", "dxwrapper.ini"],
            )
            for name, digest in marker["files"].items():
                self.assertEqual(
                    hashlib.sha256((target / name).read_bytes()).hexdigest(),
                    digest,
                    name,
                )

    def test_a_second_prepare_over_its_own_files_succeeds(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / "cache"
            self._runtime(cache)
            target = root / "game"
            dxwrapper.prepare(target, {"dxwrapper.A.B": "1"}, cache_root=cache)
            dxwrapper.prepare(target, {"dxwrapper.A.B": "0"}, cache_root=cache)

            self.assertIn("B=0", (target / "dxwrapper.ini").read_text())

    def test_prepare_then_cleanup_leaves_the_game_directory_as_it_was(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / "cache"
            self._runtime(cache)
            target = root / "game"
            target.mkdir()
            (target / "game.exe").write_bytes(b"game")
            before = sorted(path.name for path in target.iterdir())

            dxwrapper.prepare(
                target, {"dxwrapper.A.B": "1"}, cache_root=cache,
            )
            preserved = dxwrapper.cleanup(target)

            self.assertEqual(preserved, ())
            self.assertEqual(
                sorted(path.name for path in target.iterdir()), before
            )


class CleanupTests(unittest.TestCase):
    def test_an_unreadable_marker_is_preserved_and_left_in_place(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            marker = target / dxwrapper.MARKER_NAME
            marker.write_text("{not json")
            managed = target / "ddraw.dll"
            managed.write_bytes(b"x")

            preserved = dxwrapper.cleanup(target)

            self.assertEqual(preserved, (marker,))
            self.assertTrue(marker.exists())
            self.assertTrue(managed.exists())

    def test_a_marker_with_a_non_mapping_file_list_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            marker = target / dxwrapper.MARKER_NAME
            marker.write_text(json.dumps({"files": ["ddraw.dll"]}))
            (target / "ddraw.dll").write_bytes(b"x")

            preserved = dxwrapper.cleanup(target)

            self.assertEqual(preserved, (marker,))
            self.assertTrue(marker.exists())
            self.assertTrue((target / "ddraw.dll").exists())

    def test_a_recorded_file_that_is_already_gone_is_not_an_error(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            marker = target / dxwrapper.MARKER_NAME
            marker.write_text(json.dumps({
                "version": dxwrapper.VERSION,
                "files": {"ddraw.dll": hashlib.sha256(b"x").hexdigest()},
            }))

            self.assertEqual(dxwrapper.cleanup(target), ())
            self.assertFalse(marker.exists())

    def test_markers_are_cleaned_in_every_nested_game_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("one", "two/deeper"):
                target = root / name
                target.mkdir(parents=True)
                (target / "ddraw.dll").write_bytes(b"x")
                (target / dxwrapper.MARKER_NAME).write_text(json.dumps({
                    "version": dxwrapper.VERSION,
                    "files": {"ddraw.dll": hashlib.sha256(b"x").hexdigest()},
                }))

            self.assertEqual(dxwrapper.cleanup(root), ())
            self.assertFalse((root / "one" / "ddraw.dll").exists())
            self.assertFalse((root / "two/deeper" / "ddraw.dll").exists())

    def test_cleanup_of_a_directory_without_markers_does_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "game.exe").write_bytes(b"game")

            self.assertEqual(dxwrapper.cleanup(root), ())
            self.assertTrue((root / "game.exe").exists())


class CommandLineTests(unittest.TestCase):
    def _run(self, argv):
        # A command line is a fresh process: it resolves env.cache anew.
        env.reload()
        self.addCleanup(env.reload)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = dxwrapper.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_status_reports_a_missing_runtime_with_a_failing_exit_code(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"WINSTEAM_CACHE": directory}):
                code, out, _ = self._run(["winsteam.renderer.dxwrapper.py", "status"])

            self.assertEqual(code, 1)
            self.assertEqual(out.strip(), "not installed")

    def test_status_is_the_default_command(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"WINSTEAM_CACHE": directory}):
                self.assertEqual(
                    self._run(["winsteam.renderer.dxwrapper.py"]),
                    self._run(["winsteam.renderer.dxwrapper.py", "status"]),
                )

    def test_status_reports_a_complete_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            base = dxwrapper.runtime_root(directory)
            base.mkdir(parents=True)
            for name in dxwrapper.ARCHIVE_MEMBERS.values():
                (base / name).write_bytes(b"x")
            with patch.dict(os.environ, {"WINSTEAM_CACHE": directory}):
                code, out, _ = self._run(["winsteam.renderer.dxwrapper.py", "status"])

            self.assertEqual(code, 0)
            self.assertEqual(out.strip(), "ready")

    def test_install_prints_the_cache_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory) / "installed"
            with patch.object(
                dxwrapper, "install_runtime", return_value=base
            ) as installer:
                code, out, _ = self._run(["winsteam.renderer.dxwrapper.py", "install"])

            installer.assert_called_once_with()
            self.assertEqual(code, 0)
            self.assertEqual(out.strip(), str(base))

    def test_an_unknown_command_prints_usage_to_stderr(self):
        code, out, err = self._run(["winsteam.renderer.dxwrapper.py", "frobnicate"])

        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("usage:", err)

    def test_the_usage_names_the_command_that_runs_it(self):
        """There is no winsteam_dxwrapper.py: the module runs with -m."""
        _code, _out, err = self._run(["dxwrapper", "frobnicate"])

        self.assertEqual(err.strip(), "usage: python3 -m winsteam.renderer."
                                      "dxwrapper [install|status]")
        self.assertFalse(
            (Path(__file__).parents[1] / "winsteam_dxwrapper.py").exists())


class ManagedSwitchTests(unittest.TestCase):
    """The conversion switch belongs to the mode, not to a stored setting."""

    def test_a_stored_setting_cannot_turn_the_conversion_back_off(self):
        for mode, switch in (("ddraw", "Dd7to9"), ("d3d8", "D3d8to9")):
            with self.subTest(mode=mode):
                text = dxwrapper.render_ini(
                    {f"dxwrapper.Compatibility.{switch}": "0"}, mode)

                self.assertIn(f"{switch}=1", text)
                self.assertNotIn(f"{switch}=0", text)

    def test_the_overlay_hook_setting_still_cannot_be_overridden(self):
        text = dxwrapper.render_ini(
            {"dxwrapper.Compatibility.EnableD3d9Wrapper": "1"}, "ddraw")

        self.assertIn("EnableD3d9Wrapper=0", text)
        self.assertNotIn("EnableD3d9Wrapper=1", text)

    def test_what_is_written_is_what_comes_back(self):
        for mode in (None, "ddraw", "d3d8"):
            with self.subTest(mode=mode):
                values = {"dxwrapper.Compatibility.Dd7to9": "0",
                          "dxwrapper.Compatibility.D3d8to9": "0",
                          "dxwrapper.d3d9.EnableWindowMode": "1"}
                round_tripped = dxwrapper.parse_ini(
                    dxwrapper.render_ini(values, mode))

                self.assertEqual(
                    round_tripped,
                    dxwrapper.parse_ini(dxwrapper.render_ini(round_tripped,
                                                             mode)))
                self.assertNotIn("dxwrapper.Compatibility.Dd7to9",
                                 round_tripped)


class IniSafetyTests(unittest.TestCase):
    def test_a_key_with_no_section_is_dropped_rather_than_written(self):
        text = dxwrapper.render_ini({"dxwrapper..Fullscreen": "1"})

        self.assertNotIn("[]", text)
        self.assertNotIn("Fullscreen", text)

    def test_a_value_carrying_a_section_of_its_own_is_refused(self):
        for value in ("1\nDd7to9=0", "1\r\n[Compatibility]", "[Compatibility]"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    dxwrapper.render_ini({"dxwrapper.d3d9.Fullscreen": value})

    def test_an_ordinary_value_is_still_written(self):
        text = dxwrapper.render_ini({"dxwrapper.d3d9.Fullscreen": " yes "})

        self.assertIn("Fullscreen=1", text)


class DurableWriteTests(unittest.TestCase):
    """winsteam.atomicfile, which every installer and settings writer uses
    (the Vulkan runtime's copy of these tests went with it)."""

    def test_the_bytes_are_on_the_disk_before_the_rename(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "ddraw.dll"
            synced = []
            real_fsync = os.fsync

            def record(fileno):
                synced.append(fileno)
                return real_fsync(fileno)

            with patch.object(atomicfile.os, "fsync", record):
                atomicfile.atomic_write(target, b"payload")

            self.assertTrue(synced)
            self.assertEqual(target.read_bytes(), b"payload")

    def test_a_staged_file_is_readable_by_more_than_its_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "ddraw.dll"
            atomicfile.atomic_write(target, b"payload")

            self.assertEqual(target.stat().st_mode & 0o777, 0o644)

    def test_the_archive_clients_get_the_same_function(self):
        self.assertIs(archive_transport.atomic_write, atomicfile.atomic_write)

    def test_importing_it_loads_no_downloader(self):
        # env.py writes the config through it, and must not pull the
        # download and unpack modules in with it. Asked in a process of its
        # own: this one has loaded both already. urllib.parse is not asked
        # about: pathlib loads it on older Pythons.
        result = subprocess.run(
            [sys.executable, "-B", "-c",
             "import sys, winsteam.atomicfile\n"
             "loaded = [m for m in ('urllib.request', 'zipfile')"
             " if m in sys.modules]\n"
             "assert not loaded, loaded\n"],
            cwd=ROOT, capture_output=True, text=True, timeout=30)

        self.assertEqual(result.returncode, 0, result.stderr)


class ArchiveContentsTests(unittest.TestCase):
    def test_a_zip_without_the_expected_members_is_a_value_error(self):
        output = BytesIO()
        with zipfile.ZipFile(output, "w") as bundle:
            bundle.writestr("something-else.dll", b"payload")
        archive = output.getvalue()

        with tempfile.TemporaryDirectory() as directory, patch.object(
            dxwrapper, "ARCHIVE_SHA256", hashlib.sha256(archive).hexdigest()
        ), patch.object(
            archive_transport.urllib.request, "urlopen", return_value=_Response(archive)
        ):
            with self.assertRaises(ValueError):
                dxwrapper.install_runtime(directory)


class PreservedMarkerTests(unittest.TestCase):
    def test_a_marker_that_still_names_a_kept_file_stays_put(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            managed = target / "ddraw.dll"
            managed.write_bytes(b"ours")
            digest = dxwrapper._file_digest(managed)
            other = target / "d3d8.dll"
            other.write_bytes(b"ours")
            marker = target / dxwrapper.MARKER_NAME
            marker.write_text(json.dumps({"files": {
                "ddraw.dll": digest,
                "d3d8.dll": dxwrapper._file_digest(other),
            }}))
            managed.write_bytes(b"the game replaced this")

            preserved = dxwrapper.cleanup(target)

            self.assertEqual(preserved, (managed,))
            self.assertTrue(managed.exists())
            self.assertFalse(other.exists())
            self.assertTrue(marker.exists())

    def test_a_marker_with_nothing_left_to_record_is_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            managed = target / "ddraw.dll"
            managed.write_bytes(b"ours")
            marker = target / dxwrapper.MARKER_NAME
            marker.write_text(json.dumps({
                "files": {"ddraw.dll": dxwrapper._file_digest(managed)}}))

            self.assertEqual(dxwrapper.cleanup(target), ())
            self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()


class DxwrapperTests(unittest.TestCase):
    def _runtime(self, root: Path) -> Path:
        runtime = root / "dxwrapper" / VERSION
        runtime.mkdir(parents=True)
        for name in ("dxwrapper.dll", "ddraw.dll", "d3d8.dll", "License.txt"):
            (runtime / name).write_bytes(name.encode())
        return runtime

    def _tool(self, root: Path) -> Path:
        tool = root / "tool"
        for build in ("dxvk", "dxvk-sarek", "dxvk-low-latency"):
            for arch in ("i386-windows", "x86_64-windows"):
                directory = tool / "files/lib/wine" / build / arch
                directory.mkdir(parents=True)
                for name in ("d3d8.dll", "d3d9.dll"):
                    (directory / name).write_bytes(
                        f"{build}:{arch}:{name}".encode()
                    )
        return tool

    def test_ini_round_trip_and_required_conversion_switch(self):
        values = {
            "dxwrapper.Dd7to9.DdrawCustomWidth": "2880",
            "dxwrapper.Dd7to9.DdrawMaintainAspectRatio": "True",
            "dxwrapper.Compatibility.EnableD3d9Wrapper": "1",
        }
        text = render_ini(values, "ddraw")

        self.assertIn("Dd7to9=1", text)
        self.assertIn("EnableD3d9Wrapper=0", text)
        self.assertEqual(text.count("EnableD3d9Wrapper="), 1)
        self.assertIn("DdrawCustomWidth=2880", text)
        self.assertEqual(parse_ini(text), {
            "dxwrapper.Dd7to9.DdrawCustomWidth": "2880",
            "dxwrapper.Dd7to9.DdrawMaintainAspectRatio": "1",
        })

    def test_prepare_stages_wrapper_and_uses_proton_dxvk_backend(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / "cache"
            self._runtime(cache)
            target = root / "game"

            overrides = prepare(
                target,
                {"dxwrapper.Dd7to9.DdrawCustomHeight": "2160"},
                cache_root=cache,
            )

            self.assertEqual(overrides, "ddraw=n,b;d3d9=n,b")
            self.assertFalse((target / "d3d9.dll").exists())
            self.assertTrue((target / "ddraw.dll").is_file())
            self.assertTrue((target / "dxwrapper.dll").is_file())
            self.assertIn("Dd7to9=1", (target / "dxwrapper.ini").read_text())

    def test_prepare_removes_only_an_old_managed_d3d9_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / "cache"
            self._runtime(cache)
            target = root / "game"
            target.mkdir()
            old_d3d9 = target / "d3d9.dll"
            old_d3d9.write_bytes(b"managed")
            marker = {
                "version": VERSION,
                "files": {
                    old_d3d9.name: hashlib.sha256(b"managed").hexdigest(),
                },
            }
            (target / MARKER_NAME).write_text(json.dumps(marker))

            prepare(target, {}, cache_root=cache)

            self.assertFalse(old_d3d9.exists())
            files = json.loads((target / MARKER_NAME).read_text())["files"]
            self.assertNotIn("d3d9.dll", files)

    def test_prepare_never_replaces_game_owned_files(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            (target / "ddraw.dll").write_bytes(b"game")

            self.assertEqual(
                conflicting_files(target),
                (target / "ddraw.dll",),
            )

    def test_cleanup_removes_unchanged_files_and_preserves_edits(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            unchanged = target / "dxwrapper.dll"
            changed = target / "dxwrapper.ini"
            unchanged.write_bytes(b"wrapper")
            changed.write_bytes(b"original")
            marker = {
                "version": VERSION,
                "files": {
                    unchanged.name: hashlib.sha256(b"wrapper").hexdigest(),
                    changed.name: hashlib.sha256(b"original").hexdigest(),
                },
            }
            (target / MARKER_NAME).write_text(json.dumps(marker))
            changed.write_bytes(b"user edit")

            preserved = cleanup(target)

            self.assertFalse(unchanged.exists())
            self.assertEqual(preserved, (changed,))
            self.assertEqual(changed.read_bytes(), b"user edit")

    def test_modified_managed_file_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            ini = target / "dxwrapper.ini"
            ini.write_bytes(b"managed")
            marker = {
                "version": VERSION,
                "files": {
                    ini.name: hashlib.sha256(b"managed").hexdigest(),
                },
            }
            (target / MARKER_NAME).write_text(json.dumps(marker))
            ini.write_bytes(b"user edit")

            self.assertEqual(conflicting_files(target), (ini,))

    def test_cleanup_ignores_marker_paths_outside_the_game(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "game"
            target.mkdir()
            outside = root / "outside.txt"
            outside.write_bytes(b"keep")
            marker = {
                "version": VERSION,
                "files": {
                    "../outside.txt": hashlib.sha256(b"keep").hexdigest(),
                },
            }
            (target / MARKER_NAME).write_text(json.dumps(marker))

            cleanup(target)

            self.assertEqual(outside.read_bytes(), b"keep")

    def test_d3d8_backend_fills_both_dlls_for_both_architectures(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tool = self._tool(root)
            prefix = root / "prefix"

            installed = ensure_d3d8_backend(
                DxvkSelection(tool, low_latency=True), prefix
            )

            self.assertEqual(len(installed), 4)
            for arch in ("syswow64", "system32"):
                self.assertTrue(
                    (prefix / "drive_c/windows" / arch / "d3d8.dll").is_file()
                )
                self.assertTrue(
                    (prefix / "drive_c/windows" / arch / "d3d9.dll").is_file()
                )
