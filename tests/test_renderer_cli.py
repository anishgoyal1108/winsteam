import contextlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import winsteam.renderer.config
from winsteam.env import env


import winsteam_renderer as renderer

import winsteam.renderer.detect as detection


def _patched_libraries(paths):
    """Patch the live env.libraries property for the with-block."""
    from unittest.mock import PropertyMock

    from winsteam.env import Env

    return patch.object(Env, "libraries", new_callable=PropertyMock,
                        return_value=list(paths))


PE64 = 0x8664
PE32 = 0x14C


def write_pe(path, machine=PE64, imports=(), padding=0):
    """A file with just enough of a PE header for the local detectors."""
    path.parent.mkdir(parents=True, exist_ok=True)
    body = b"".join(name.encode() for name in imports)
    path.write_bytes(
        b"MZ" + b"\0" * 58 + (64).to_bytes(4, "little")
        + b"PE\0\0" + machine.to_bytes(2, "little")
        + body + b"\0" * padding
    )
    return path


def write_large_dll(path, imports=(), size=3 << 20):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        handle.truncate(size)
        handle.seek(0)
        handle.write(b"".join(name.encode() for name in imports))
    return path


def install_library(root, appid, install_name):
    """A steamapps folder holding one installed game."""
    library = Path(root) / "steamapps"
    (library / "common" / install_name).mkdir(parents=True)
    (library / f"appmanifest_{appid}.acf").write_text(
        '"AppState"\n{\n\t"appid"\t"%s"\n\t"installdir"\t"%s"\n}\n'
        % (appid, install_name)
    )
    return library / "common" / install_name


class RendererTestCase(unittest.TestCase):
    """Nothing here may reach the network, a real prefix, or a real process."""

    def setUp(self):
        self.workspace = tempfile.TemporaryDirectory()
        self.addCleanup(self.workspace.cleanup)
        self.root = Path(self.workspace.name)
        self.cache = self.root / "cache"
        self.config = self.root / "config"
        self.config.mkdir()

        environment = patch.dict(
            os.environ,
            {
                "WINSTEAM_CACHE": str(self.cache),
                "WINSTEAM_GLOBAL_ENV": "",
                "WINSTEAM_GAME_ENV": "",
            },
            clear=False,
        )
        environment.start()
        self.addCleanup(environment.stop)
        # env.cache is resolved once; the cache named above has to be the
        # one it resolves to, and the next test must not inherit it.
        env.reload()
        self.addCleanup(env.reload)

        offline = patch.object(
            detection.urllib.request, "urlopen", side_effect=OSError("offline")
        )
        offline.start()
        self.addCleanup(offline.stop)

        config_root = patch.object(
            winsteam.renderer.config,
            "config_root",
            return_value=self.config,
        )
        config_root.start()
        self.addCleanup(config_root.stop)

    def set_environment(self, **values):
        patcher = patch.dict(os.environ, values, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    @contextlib.contextmanager
    def captured():
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            yield out, err


class PeBitnessTests(RendererTestCase):
    def test_the_coff_machine_field_decides_the_bitness(self):
        self.assertEqual(detection.pe_bitness(
            write_pe(self.root / "x64.exe", PE64)), 64)
        self.assertEqual(detection.pe_bitness(
            write_pe(self.root / "x86.exe", PE32)), 32)

    def test_an_unsupported_machine_is_not_guessed(self):
        arm = write_pe(self.root / "arm.exe", 0xAA64)

        self.assertIsNone(detection.pe_bitness(arm))

    def test_files_that_are_not_portable_executables_are_rejected(self):
        script = self.root / "run.sh"
        script.write_bytes(b"#!/bin/sh\necho hello\n")
        truncated = self.root / "stub.exe"
        truncated.write_bytes(b"MZ")
        headerless = self.root / "nope.exe"
        headerless.write_bytes(b"MZ" + b"\0" * 58 + (64).to_bytes(4, "little")
                               + b"NOPE")

        self.assertIsNone(detection.pe_bitness(script))
        self.assertIsNone(detection.pe_bitness(truncated))
        self.assertIsNone(detection.pe_bitness(headerless))

    def test_an_unreadable_path_is_reported_as_unknown(self):
        self.assertIsNone(detection.pe_bitness(self.root / "missing.exe"))
        self.assertIsNone(detection.pe_bitness(self.root))


class ExeImportsTests(RendererTestCase):
    def test_only_the_names_actually_present_come_back(self):
        binary = write_pe(self.root / "game.exe", imports=("d3d11.dll",))

        found = detection.exe_imports(binary, ("d3d11.dll", "vulkan-1.dll"))

        self.assertEqual(found, {"d3d11.dll"})

    def test_the_case_used_inside_the_binary_does_not_matter(self):
        binary = write_pe(self.root / "game.exe", imports=("VULKAN-1.DLL",))

        self.assertEqual(
            detection.exe_imports(binary, ("vulkan-1.dll",)), {"vulkan-1.dll"}
        )

    def test_a_file_that_cannot_be_read_imports_nothing(self):
        self.assertEqual(
            detection.exe_imports(self.root / "missing.exe", ("d3d9.dll",)),
            set(),
        )


class CandidateExeTests(RendererTestCase):
    def test_a_name_matching_the_install_folder_outranks_a_bigger_binary(self):
        game = self.root / "Deadlock"
        write_pe(game / "game" / "bin" / "deadlock.exe", padding=1024)
        write_pe(game / "bin" / "huge_engine_tool.exe", padding=200_000)

        ordered = detection.candidate_exes(game)

        self.assertEqual(ordered[0].name, "deadlock.exe")

    def test_engine_and_installer_tools_are_never_candidates(self):
        game = self.root / "Game"
        write_pe(game / "game.exe", padding=10)
        for name in (
            "vconsole2.exe", "hammer.exe", "vcredist_x64.exe",
            "UnityCrashHandler64.exe", "steamerrorreporter.exe",
            "EasyAntiCheat_Setup.exe", "uninstall.exe", "BattlEye_Setup.exe",
            "dotnetfx45.exe", "DXSETUP.exe", "launcher_patcher.exe",
        ):
            write_pe(game / name, padding=500_000)

        self.assertEqual(
            [path.name for path in detection.candidate_exes(game)], ["game.exe"]
        )

    def test_unrelated_binaries_are_ranked_biggest_first(self):
        game = self.root / "Game"
        write_pe(game / "small.exe", padding=10)
        write_pe(game / "medium.exe", padding=5_000)
        write_pe(game / "large.exe", padding=50_000)

        self.assertEqual(
            [path.name for path in detection.candidate_exes(game)],
            ["large.exe", "medium.exe", "small.exe"],
        )

    def test_the_candidate_list_stays_short_enough_to_scan(self):
        game = self.root / "Game"
        for index in range(20):
            write_pe(game / f"tool{index:02d}.exe", padding=index * 100)

        self.assertEqual(len(detection.candidate_exes(game)), 12)


class RuntimeDllTests(RendererTestCase):
    def test_only_large_engine_runtimes_are_inspected(self):
        game = self.root / "Game"
        engine = write_large_dll(game / "UnityPlayer.dll")
        write_large_dll(game / "tiny.dll", size=1 << 20)

        self.assertEqual(detection._runtime_dlls(detection._dlls(game)), [engine])

    def test_translation_layers_and_browser_runtimes_are_skipped(self):
        game = self.root / "Game"
        engine = write_large_dll(game / "GameAssembly.dll")
        for name in (
            "dxgi.dll", "d3d11.dll", "d3d12core.dll", "vulkan-1.dll",
            "libcef.dll", "steamwebhelper.dll", "openvr_api.dll",
        ):
            write_large_dll(game / name)

        self.assertEqual(detection._runtime_dlls(detection._dlls(game)), [engine])

    def test_the_largest_runtimes_come_first_and_the_list_is_capped(self):
        game = self.root / "Game"
        for index in range(8):
            write_large_dll(game / f"engine{index}.dll",
                            size=(3 << 20) + index)

        found = detection._runtime_dlls(detection._dlls(game))

        self.assertEqual(len(found), 6)
        self.assertEqual(found[0].name, "engine7.dll")
        self.assertEqual(found[-1].name, "engine2.dll")


class EngineFromApisTests(unittest.TestCase):
    """The wiki's API table maps onto exactly one of our renderer paths."""

    def test_the_highest_direct3d_version_selects_the_path(self):
        for versions, expected in (
            ("12", "vkd3d"),
            ("12 (Ultimate)", "vkd3d"),
            ("11", "dxvk"),
            ("10.1", "dxvk"),
            ("9.0c", "d3d9"),
            ("8.1", "d3d8"),
            ("7", "d7vk"),
            ("3", "d7vk"),
        ):
            with self.subTest(versions=versions):
                self.assertEqual(
                    detection.engine_from_apis({"d3d": versions}), expected
                )

    def test_a_listed_direct3d_version_wins_over_opengl_and_vulkan(self):
        apis = {"d3d": "9.0c", "gl": "2.1", "vk": "1.1"}

        self.assertEqual(detection.engine_from_apis(apis), "d3d9")

    def test_several_listed_versions_resolve_to_the_newest(self):
        self.assertEqual(
            detection.engine_from_apis({"d3d": "9, 10, 11"}), "dxvk"
        )
        self.assertEqual(
            detection.engine_from_apis({"d3d": "11, 12"}), "vkd3d"
        )

    def test_opengl_and_vulkan_are_used_only_without_direct3d(self):
        self.assertEqual(
            detection.engine_from_apis({"d3d": "", "gl": "4.6"}), "opengl"
        )
        self.assertEqual(
            detection.engine_from_apis({"gl": "3.3", "vk": "1.2"}), "opengl"
        )
        self.assertEqual(detection.engine_from_apis({"vk": "1.2"}), "vulkan")

    def test_an_empty_or_missing_answer_decides_nothing(self):
        self.assertIsNone(detection.engine_from_apis(None))
        self.assertIsNone(detection.engine_from_apis({}))
        self.assertIsNone(
            detection.engine_from_apis({"d3d": "", "gl": "", "vk": ""})
        )


class PcgwLookupTests(RendererTestCase):
    def wiki_response(self, **fields):
        payload = {"cargoquery": [{"title": {"page": "Game", **fields}}]}
        response = Mock()
        response.read.return_value = json.dumps(payload).encode()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        return response

    def test_the_query_is_keyed_by_steam_appid(self):
        with patch.object(
            detection.urllib.request, "urlopen",
            return_value=self.wiki_response(d3d="11", gl="", vk=""),
        ) as opened:
            apis = detection.pcgw_apis("620")

        self.assertEqual(apis["d3d"], "11")
        url = opened.call_args.args[0].full_url
        self.assertIn("620", url)
        self.assertIn("cargoquery", url)
        self.assertIn("Steam_AppID", urllib_unquote(url))

    def test_a_successful_lookup_is_cached_and_not_repeated(self):
        with patch.object(
            detection.urllib.request, "urlopen",
            return_value=self.wiki_response(d3d="12", gl="", vk=""),
        ) as opened:
            first = detection.pcgw_apis("1")
        with patch.object(detection.urllib.request, "urlopen") as never:
            second = detection.pcgw_apis("1")

        self.assertEqual(opened.call_count, 1)
        never.assert_not_called()
        self.assertEqual(first, second)
        self.assertEqual(second["d3d"], "12")

    def test_a_failed_lookup_answers_nothing_and_caches_nothing(self):
        self.assertIsNone(detection.pcgw_apis("404"))
        self.assertFalse((self.cache / "renderer" / "404.json").exists())

    def test_a_corrupt_cache_entry_is_ignored(self):
        cached = self.cache / "renderer" / "5.json"
        cached.parent.mkdir(parents=True)
        cached.write_text("{not json")

        with patch.object(
            detection.urllib.request, "urlopen",
            return_value=self.wiki_response(d3d="9.0c", gl="", vk=""),
        ):
            apis = detection.pcgw_apis("5")

        self.assertEqual(apis["d3d"], "9.0c")
        self.assertEqual(json.loads(cached.read_text())["d3d"], "9.0c")

    def answered(self, payload):
        response = Mock()
        response.read.return_value = json.dumps(payload).encode()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        return response

    def test_an_answer_of_an_unexpected_shape_is_no_answer_and_not_cached(self):
        for appid, payload in (("21", [1, 2]),
                               ("22", {"cargoquery": [{"row": {}}]}),
                               ("23", {"cargoquery": "text"}),
                               ("24", {"cargoquery": [{"title": "text"}]})):
            with self.subTest(payload=payload):
                with patch.object(detection.urllib.request, "urlopen",
                                  return_value=self.answered(payload)):
                    self.assertIsNone(detection.pcgw_apis(appid))
                self.assertFalse(
                    (self.cache / "renderer" / f"{appid}.json").exists())

    def test_a_cache_entry_that_is_not_a_table_is_asked_again(self):
        for appid, cached_text in (("31", "[1, 2]"), ("32", '"text"'),
                                   ("33", "null")):
            with self.subTest(cached=cached_text):
                cached = self.cache / "renderer" / f"{appid}.json"
                cached.parent.mkdir(parents=True, exist_ok=True)
                cached.write_text(cached_text)
                with patch.object(
                        detection.urllib.request, "urlopen",
                        return_value=self.wiki_response(d3d="11", gl="", vk="")):
                    apis = detection.pcgw_apis(appid)

                self.assertEqual(apis["d3d"], "11")
                self.assertEqual(json.loads(cached.read_text())["d3d"], "11")

    def test_an_answer_that_cannot_be_cached_is_still_returned(self):
        # A regular file where the renderer cache folder belongs.
        self.cache.mkdir(parents=True, exist_ok=True)
        (self.cache / "renderer").write_text("not a folder")

        with patch.object(
            detection.urllib.request, "urlopen",
            return_value=self.wiki_response(d3d="11", gl="", vk=""),
        ):
            apis = detection.pcgw_apis("8")

        self.assertEqual(apis, {"page": "Game", "d3d": "11", "gl": "", "vk": ""})

    def sized_response(self, size):
        """A well-formed wiki answer padded to SIZE bytes; read(n) returns at
        most n of them, as a real response does, and an unbounded read is
        refused: the body is read only up to the cap."""
        text = json.dumps({"cargoquery": [{"title": {"page": "Big", "d3d": "11"}}]})
        body = (text + " " * (size - len(text))).encode()

        def read(n=-1):
            if n is None or n < 0:
                raise AssertionError("the wiki response was read without a bound")
            return body[:n]

        response = Mock()
        response.read.side_effect = read
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        return response

    def test_an_answer_over_the_size_cap_is_no_answer_and_not_cached(self):
        with patch.object(detection.urllib.request, "urlopen",
                          return_value=self.sized_response((1 << 20) + 1)):
            self.assertIsNone(detection.pcgw_apis("9"))
        self.assertFalse((self.cache / "renderer" / "9.json").exists())

    def test_an_answer_at_the_size_cap_is_read(self):
        with patch.object(detection.urllib.request, "urlopen",
                          return_value=self.sized_response(1 << 20)):
            apis = detection.pcgw_apis("10")
        self.assertEqual(apis["d3d"], "11")

    def test_missing_api_columns_become_empty_strings(self):
        with patch.object(
            detection.urllib.request, "urlopen",
            return_value=self.wiki_response(d3d=None),
        ):
            apis = detection.pcgw_apis("7")

        self.assertEqual(apis, {"page": "Game", "d3d": "", "gl": "", "vk": ""})
        self.assertIsNone(detection.engine_from_apis(apis))


def urllib_unquote(url):
    import urllib.parse

    return urllib.parse.unquote_plus(url)


class InstallDirTests(RendererTestCase):
    def test_the_manifest_names_the_folder_inside_common(self):
        game = install_library(self.root, "440", "Team Fortress 2")

        with _patched_libraries([self.root / "steamapps"]):
            self.assertEqual(detection.install_dir("440"), game)

    def test_a_manifest_pointing_at_a_missing_folder_is_skipped(self):
        first = self.root / "one"
        second = self.root / "two"
        install_library(first, "440", "Removed")
        (first / "steamapps" / "common" / "Removed").rmdir()
        game = install_library(second, "440", "Present")

        with _patched_libraries(
            [first / "steamapps", second / "steamapps"]
        ):
            self.assertEqual(detection.install_dir("440"), game)

    def test_a_manifest_without_an_installdir_is_skipped(self):
        library = self.root / "steamapps"
        library.mkdir()
        (library / "appmanifest_440.acf").write_text('"AppState"\n{\n}\n')

        with _patched_libraries([library]):
            self.assertIsNone(detection.install_dir("440"))

    def test_an_uninstalled_game_has_no_directory(self):
        with _patched_libraries([self.root / "steamapps"]):
            self.assertIsNone(detection.install_dir("999999"))


class DetectTests(RendererTestCase):
    def detect(self, root, wiki=None):
        with patch.object(detection, "install_dir", return_value=root), \
                patch.object(detection, "pcgw_apis", return_value=wiki):
            return detection.detect("1")

    def test_an_uninstalled_game_is_answered_by_the_wiki(self):
        self.assertEqual(self.detect(None, {"d3d": "11"}), ("dxvk", None))
        self.assertEqual(self.detect(None, None), (None, None))

    def test_a_native_linux_install_is_reported_as_such(self):
        game = self.root / "Game"
        game.mkdir()
        (game / "game_x64").write_bytes(b"\x7fELF")

        self.assertEqual(
            self.detect(game, None), (detection.NO_WINDOWS_BUILD, None)
        )

    def test_the_wiki_answers_for_the_windows_depot_that_is_not_installed_yet(
        self,
    ):
        game = self.root / "Game"
        game.mkdir()

        self.assertEqual(self.detect(game, {"d3d": "12"}), ("vkd3d", None))

    def test_source_2_render_system_modules_decide_the_backend(self):
        vulkan_only = self.root / "VulkanOnly"
        write_pe(vulkan_only / "game" / "bin" / "win64" / "launcher.exe")
        (vulkan_only / "game" / "bin" / "win64"
         / "rendersystemvulkan.dll").write_bytes(b"\0")

        self.assertEqual(self.detect(vulkan_only), ("vulkan", None))

        both = self.root / "Both"
        write_pe(both / "bin" / "launcher.exe")
        for name in ("rendersystemvulkan.dll", "rendersystemdx11.dll"):
            (both / "bin" / name).write_bytes(b"\0")

        self.assertEqual(self.detect(both), ("dxvk", None))

    def test_source_1_shader_api_modules_decide_the_backend(self):
        for module, expected in (
            ("shaderapidx10.dll", "dxvk"),
            ("shaderapidx9.dll", "d3d9"),
            ("shaderapivk.dll", "vulkan"),
        ):
            with self.subTest(module=module):
                game = self.root / module
                write_pe(game / "bin" / "hl2.exe")
                (game / "bin" / module).write_bytes(b"\0")

                self.assertEqual(self.detect(game), (expected, None))

    def test_a_bundled_fna_runtime_means_direct3d_11(self):
        game = self.root / "Terraria"
        write_pe(game / "Terraria.exe")
        (game / "FNA3D.dll").write_bytes(b"\0")

        self.assertEqual(self.detect(game, {"d3d": "9.0c"}), ("dxvk", None))

    def test_an_xna_title_is_vulkan_under_wine_mono_whatever_the_wiki_says(self):
        # A real XNA game ships no renderer; it references
        # Microsoft.Xna.Framework and Proton satisfies that with wine-mono's
        # FNA, whose FNA3D presents through Vulkan on Wine's builtin loader.
        # Detected as "d3d9" (the wiki's answer for Windows) nothing was
        # staged and the overlay never drew -- measured on Terraria. The
        # executable is returned because that is where the loader goes.
        game = self.root / "Terraria"
        exe = write_pe(game / "Terraria.exe",
                       imports=("Microsoft.Xna.Framework",))

        self.assertEqual(self.detect(game, {"d3d": "9.0c"}), ("vulkan", exe))

    def test_an_xna_title_that_bundles_fna_keeps_fnas_own_default(self):
        # With its own FNA3D.dll beside it the game does not use wine-mono's,
        # and FNA3D's default on Windows is Direct3D 11.
        game = self.root / "Celeste"
        write_pe(game / "Celeste.exe", imports=("Microsoft.Xna.Framework",))
        (game / "FNA3D.dll").write_bytes(b"\0")

        self.assertEqual(self.detect(game), ("dxvk", None))

    def test_a_game_naming_vulkan_outranks_its_dxgi_use(self):
        game = self.root / "NMS"
        exe = write_pe(game / "NMS.exe",
                       imports=("vulkan-1.dll", "dxgi.dll"))

        self.assertEqual(self.detect(game), ("vulkan", exe))

    def test_direct3d_imports_are_ranked_from_newest_to_oldest(self):
        for imports, expected in (
            (("d3d12.dll", "dxgi.dll"), "vkd3d"),
            (("dxgi.dll",), "dxvk"),
            (("d3d11.dll",), "dxvk"),
            (("d3d8.dll", "ddraw.dll", "d3d9.dll"), "d3d8"),
            (("ddraw.dll", "d3d9.dll"), "d7vk"),
            (("d3d9.dll", "opengl32.dll"), "d3d9"),
            (("opengl32.dll",), "opengl"),
        ):
            with self.subTest(imports=imports):
                game = self.root / "-".join(imports)
                exe = write_pe(game / "game.exe", imports=imports)

                self.assertEqual(self.detect(game), (expected, exe))

    def test_a_bundled_directdraw_library_is_local_evidence(self):
        game = self.root / "Legacy"
        write_pe(game / "launcher.exe")
        wrapper = game / "ddraw.dll"
        wrapper.write_bytes(b"\0")

        self.assertEqual(self.detect(game), ("d7vk", wrapper))

    def test_an_engine_runtime_answers_when_the_executable_does_not(self):
        game = self.root / "Unity"
        write_pe(game / "Unity.exe")
        engine = write_large_dll(game / "UnityPlayer.dll",
                                 imports=("d3d11.dll", "d3d12.dll"))

        self.assertEqual(self.detect(game), ("dxvk", engine))

    def test_an_engine_runtime_is_ranked_from_direct3d_11_downwards(self):
        # A runtime DLL lists every backend it can compile against, so its
        # mention of Vulkan proves nothing about what the game actually runs.
        for imports, expected in (
            (("d3d12.dll", "vulkan-1.dll"), "vkd3d"),
            (("d3d8.dll",), "d3d8"),
            (("ddraw.dll",), "d7vk"),
            (("d3d9.dll",), "d3d9"),
            (("opengl32.dll",), "opengl"),
        ):
            with self.subTest(imports=imports):
                game = self.root / ("runtime-" + "-".join(imports))
                write_pe(game / "game.exe")
                engine = write_large_dll(game / "Engine.dll", imports=imports)

                self.assertEqual(self.detect(game), (expected, engine))

    def test_an_install_spelled_in_capitals_is_inspected_like_any_other(self):
        # Older installs ship GAME.EXE and DDRAW.DLL. A lower-case glob saw no
        # Windows build in such a tree, while the library calls it installed,
        # and every DLL lookup below missed its file the same way.
        only_exe = self.root / "OnlyExe"
        write_pe(only_exe / "GAME.EXE")
        self.assertEqual(self.detect(only_exe), (None, None))

        for module, expected in (
            ("DDRAW.DLL", "d7vk"),
            ("RENDERSYSTEMDX11.DLL", "dxvk"),
            ("RENDERSYSTEMVULKAN.DLL", "vulkan"),
            ("SHADERAPIDX9.DLL", "d3d9"),
            ("FNA3D.DLL", "dxvk"),
            ("FNA.DLL", "dxvk"),
        ):
            with self.subTest(module=module):
                game = self.root / ("caps-" + module)
                write_pe(game / "GAME.EXE")
                (game / module).write_bytes(b"\0")

                found = game / module if expected == "d7vk" else None
                self.assertEqual(self.detect(game), (expected, found))

        with self.subTest(module="UNITYPLAYER.DLL"):
            game = self.root / "caps-runtime"
            write_pe(game / "GAME.EXE")
            engine = write_large_dll(game / "UNITYPLAYER.DLL",
                                     imports=("d3d11.dll",))
            self.assertEqual(self.detect(game), ("dxvk", engine))

    def test_the_wiki_is_the_last_resort_for_a_silent_install(self):
        game = self.root / "Stub"
        write_pe(game / "stub.exe")

        self.assertEqual(self.detect(game, {"d3d": "12"}), ("vkd3d", None))
        self.assertEqual(self.detect(game, None), (None, None))


class VulkanExecutableTests(RendererTestCase):
    def test_a_source_game_finds_its_executable_beside_the_render_module(self):
        """detect() names no file for a Source game: the render module
        decided it, so the executable is found beside that module."""
        game = self.root / "Deadlock"
        exe = write_pe(game / "game" / "bin" / "deadlock.exe")
        (game / "game" / "bin" / "rendersystemvulkan.dll").write_bytes(b"\0")

        with patch.object(detection, "install_dir", return_value=game), \
                patch.object(detection, "pcgw_apis", return_value=None):
            self.assertEqual(detection.detect("1"), ("vulkan", None))
            self.assertEqual(detection.vulkan_exe("1"), exe)

    def test_a_detected_vulkan_executable_is_used_directly(self):
        game = self.root / "NMS"
        exe = write_pe(game / "NMS.exe", imports=("vulkan-1.dll",))

        with patch.object(detection, "detect", return_value=("vulkan", exe)):
            self.assertEqual(detection.vulkan_exe("1"), exe)

    def test_an_executable_naming_vulkan_is_preferred_over_the_engine_module(
        self,
    ):
        game = self.root / "Game"
        exe = write_pe(game / "game.exe", imports=("vulkan-1.dll",))

        with patch.object(detection, "detect", return_value=("dxvk", None)), \
                patch.object(detection, "install_dir", return_value=game):
            self.assertEqual(detection.vulkan_exe("1"), exe)

    def test_a_renderer_module_places_the_loader_beside_its_own_executable(
        self,
    ):
        game = self.root / "Game"
        write_pe(game / "tools" / "editor.exe", padding=500_000)
        expected = write_pe(game / "bin" / "game.exe")
        (game / "bin" / "shaderapivk.dll").write_bytes(b"\0")

        self.assertEqual(detection.dynamic_vulkan_exe(game), expected)

    def test_a_renderer_module_spelled_in_capitals_is_found(self):
        for module in ("RENDERSYSTEMVULKAN.DLL", "SHADERAPIVK.DLL"):
            with self.subTest(module=module):
                game = self.root / ("caps-" + module)
                expected = write_pe(game / "bin" / "GAME.EXE")
                (game / "bin" / module).write_bytes(b"\0")

                self.assertEqual(detection.dynamic_vulkan_exe(game), expected)

    def test_a_renderer_module_without_a_neighbouring_executable_is_useless(
        self,
    ):
        game = self.root / "Game"
        write_pe(game / "bin" / "game.exe")
        (game / "renderer" / "shaderapivk.dll").parent.mkdir(parents=True)
        (game / "renderer" / "shaderapivk.dll").write_bytes(b"\0")

        self.assertIsNone(detection.dynamic_vulkan_exe(game))

    def test_the_executable_of_another_engine_is_not_the_vulkan_one(self):
        """A Direct3D game's own executable is not where a Vulkan loader
        goes: the one that imports vulkan-1.dll is."""
        game = self.root / "Game"
        direct3d = write_pe(game / "game.exe", imports=("d3d11.dll",))
        vulkan = write_pe(game / "bin" / "vk.exe", imports=("vulkan-1.dll",))

        with patch.object(detection, "detect", return_value=("dxvk", direct3d)), \
                patch.object(detection, "install_dir", return_value=game):
            self.assertEqual(detection.vulkan_exe("1"), vulkan)

    def test_an_uninstalled_game_has_no_vulkan_executable(self):
        with patch.object(detection, "detect", return_value=(None, None)), \
                patch.object(detection, "install_dir", return_value=None):
            self.assertIsNone(detection.vulkan_exe("1"))


class DetectedExecutableTests(RendererTestCase):
    def test_a_detected_executable_is_used_as_the_process_image(self):
        exe = write_pe(self.root / "game.exe")

        with patch.object(detection, "detect", return_value=("dxvk", exe)):
            self.assertEqual(detection.detected_game_executable("1"), exe)

    def test_a_detected_library_falls_back_to_the_best_candidate(self):
        """An engine runtime DLL or a bundled ddraw.dll can decide the
        engine; it is not the process image."""
        game = self.root / "Game"
        exe = write_pe(game / "game.exe", padding=1000)
        write_pe(game / "other.exe", padding=10)
        runtime = game / "UnityPlayer.dll"
        runtime.write_bytes(b"MZ")

        with patch.object(detection, "detect", return_value=("dxvk", runtime)), \
                patch.object(detection, "install_dir", return_value=game):
            self.assertEqual(detection.detected_game_executable("1"), exe)

    def test_an_uninstalled_game_has_no_process_image(self):
        with patch.object(detection, "detect", return_value=(None, None)), \
                patch.object(detection, "install_dir", return_value=None):
            self.assertIsNone(detection.detected_game_executable("1"))

    def test_dxwrapper_targets_the_folder_holding_the_executable(self):
        game = self.root / "Game"
        write_pe(game / "bin" / "game.exe")

        with patch.object(renderer, "install_dir", return_value=game):
            self.assertEqual(renderer.dxwrapper_target("1"), game / "bin")

        empty = self.root / "Empty"
        empty.mkdir()
        with patch.object(renderer, "install_dir", return_value=empty):
            self.assertEqual(renderer.dxwrapper_target("1"), empty)

        with patch.object(renderer, "install_dir", return_value=None):
            self.assertIsNone(renderer.dxwrapper_target("1"))


class EffectiveEnvironmentTests(RendererTestCase):
    def test_a_per_game_value_overrides_the_global_one(self):
        self.set_environment(
            WINSTEAM_GLOBAL_ENV="MANGOHUD=1 PROTON_LOG=1",
            WINSTEAM_GAME_ENV="MANGOHUD=0",
        )

        self.assertFalse(renderer.effective_option_enabled("MANGOHUD"))
        self.assertTrue(renderer.effective_option_enabled("PROTON_LOG"))
        self.assertEqual(
            renderer.effective_environment_options(),
            {"MANGOHUD": "0", "PROTON_LOG": "1"},
        )

    def test_the_last_assignment_of_a_repeated_name_wins(self):
        self.set_environment(WINSTEAM_GLOBAL_ENV="DXVK_HUD=fps DXVK_HUD=full")

        self.assertEqual(
            renderer.effective_option_value("DXVK_HUD"), "full"
        )

    def test_every_documented_off_value_disables_a_switch(self):
        for value in (
            "0", "false", "FALSE", "no", "off", "disable", "disabled",
            "none", "", "  ", " Off ",
        ):
            with self.subTest(value=value):
                self.set_environment(
                    WINSTEAM_GLOBAL_ENV=f"PROTON_DXVK_SAREK={value}"
                )
                self.assertFalse(
                    renderer.effective_option_enabled("PROTON_DXVK_SAREK")
                )

    def test_any_other_value_enables_a_switch(self):
        for value in ("1", "2", "true", "YES", "on", "enabled", "fps"):
            with self.subTest(value=value):
                self.set_environment(
                    WINSTEAM_GLOBAL_ENV=f"PROTON_DXVK_SAREK={value}"
                )
                self.assertTrue(
                    renderer.effective_option_enabled("PROTON_DXVK_SAREK")
                )

    def test_the_on_off_rule_is_the_renderer_packages_own(self):
        # One spelling of "off" for the CLI and the renderer gating alike.
        from winsteam.renderer import options

        self.assertIs(renderer.environment_enabled, options.environment_enabled)
        self.assertFalse(hasattr(options, "_environment_enabled"))
        self.set_environment(WINSTEAM_GLOBAL_ENV="PROTON_DXVK_SAREK=1",
                             WINSTEAM_GAME_ENV="PROTON_DXVK_SAREK=never")
        with patch.object(renderer, "environment_enabled",
                          return_value=False) as rule:
            self.assertFalse(
                renderer.effective_option_enabled("PROTON_DXVK_SAREK"))
        rule.assert_called_once_with("never")

    def test_the_rule_reads_a_value_as_a_person_wrote_it(self):
        # Values from a game's settings reach it unsplit, spaces and all.
        from winsteam.renderer.options import environment_enabled

        for value in (None, "", " ", " Off ", "\tNONE\n", "Disabled"):
            with self.subTest(value=value):
                self.assertFalse(environment_enabled(value))
        for value in (" 1 ", "never", "On"):
            with self.subTest(value=value):
                self.assertTrue(environment_enabled(value))

    def test_a_value_may_contain_further_equals_signs(self):
        self.set_environment(WINSTEAM_GAME_ENV="WINEDLLOVERRIDES=dsound=n,b")

        self.assertEqual(
            renderer.effective_option_value("WINEDLLOVERRIDES"), "dsound=n,b"
        )
        self.assertEqual(
            renderer.effective_environment_options(),
            {"WINEDLLOVERRIDES": "dsound=n,b"},
        )

    def test_a_token_without_an_assignment_is_ignored(self):
        self.set_environment(WINSTEAM_GLOBAL_ENV="MANGOHUD PROTON_LOG=1")

        self.assertIsNone(renderer.effective_option_value("MANGOHUD"))
        self.assertFalse(renderer.effective_option_enabled("MANGOHUD"))
        self.assertEqual(
            renderer.effective_environment_options(), {"PROTON_LOG": "1"}
        )

    def test_an_empty_assignment_is_kept_but_counts_as_off(self):
        self.set_environment(WINSTEAM_GLOBAL_ENV="DXVK_HUD=")

        self.assertEqual(renderer.effective_option_value("DXVK_HUD"), "")
        self.assertFalse(renderer.effective_option_enabled("DXVK_HUD"))
        self.assertEqual(
            renderer.effective_environment_options(), {"DXVK_HUD": ""}
        )

    def test_an_unset_name_has_no_value(self):
        self.assertIsNone(renderer.effective_option_value("NOT_SET_ANYWHERE"))
        self.assertFalse(
            renderer.effective_option_enabled("NOT_SET_ANYWHERE")
        )
        self.assertEqual(renderer.effective_environment_options(), {})

    def test_switch_names_are_matched_exactly(self):
        self.set_environment(WINSTEAM_GLOBAL_ENV="DXVK_HUD_EXTRA=1")

        self.assertFalse(renderer.effective_option_enabled("DXVK_HUD"))
        self.assertIsNone(renderer.effective_option_value("DXVK_HUD"))


class MergeTests(RendererTestCase):
    def test_flag_lists_merge_without_reordering_or_repeating(self):
        self.assertEqual(
            renderer.merge_list_option("nodxr,single_queue", "single_queue"),
            "nodxr,single_queue",
        )
        self.assertEqual(
            renderer.merge_list_option("nodxr", "single_queue"),
            "nodxr,single_queue",
        )

    def test_semicolons_and_padding_are_accepted_as_separators(self):
        self.assertEqual(
            renderer.merge_list_option("a; b", " c , a"), "a,b,c"
        )

    def test_merging_is_stable_when_repeated(self):
        once = renderer.merge_list_option("csmt=0x1", "strict_shader_math=0x1")

        self.assertEqual(renderer.merge_list_option(once, ""), once)
        self.assertEqual(renderer.merge_list_option(once, once), once)

    def test_absent_and_empty_inputs_produce_an_empty_list(self):
        self.assertEqual(renderer.merge_list_option(None, None), "")
        self.assertEqual(renderer.merge_list_option("", " , ; "), "")
        self.assertEqual(renderer.merge_list_option(None, "single_queue"),
                         "single_queue")

    def test_unrelated_dll_overrides_from_a_game_are_preserved(self):
        self.set_environment(
            WINSTEAM_GAME_ENV="WINEDLLOVERRIDES=dsound=n,b;xaudio2_7=n"
        )

        merged = renderer.merge_dlloverrides("vulkan-1=n,b")

        self.assertEqual(merged, "dsound=n,b;xaudio2_7=n;vulkan-1=n,b")

    def test_an_override_for_a_renderer_dll_is_replaced_not_duplicated(self):
        self.set_environment(
            WINSTEAM_GAME_ENV="WINEDLLOVERRIDES=D3D9=b;dsound=n"
        )

        merged = renderer.merge_dlloverrides("ddraw=n,b;d3d9=n,b")

        self.assertEqual(merged, "dsound=n;ddraw=n,b;d3d9=n,b")

    def test_nothing_configured_leaves_only_our_own_clauses(self):
        self.assertEqual(
            renderer.merge_dlloverrides("vulkan-1=n,b"), "vulkan-1=n,b"
        )

    def test_blank_clauses_are_dropped_from_both_sides(self):
        self.set_environment(WINSTEAM_GAME_ENV="WINEDLLOVERRIDES=;;dsound=n;")

        self.assertEqual(
            renderer.merge_dlloverrides("vulkan-1=n,b;;"),
            "dsound=n;vulkan-1=n,b",
        )


class D7vkComponentTests(RendererTestCase):
    def stage(self, build, ddraw=True, layer=True, overlay=True):
        # What the Vulkan-layer seam needs: D7VK's ddraw.dll in the tool, and
        # Steam's 32-bit Vulkan overlay layer plus the 32-bit overlay renderer
        # it calls into, both in the client install. No D7VK d3d9.dll: the
        # split D3D9 backend went away with the old seam (module 40).
        base = (self.root / "wineland" / "files" / "lib" / "wine" / build
                / "i386-windows")
        base.mkdir(parents=True)
        if ddraw:
            (base / "ddraw.dll").write_bytes(b"\0")
        steam = self.root / "pfx-steam"
        steam.mkdir(exist_ok=True)
        if layer:
            (steam / "SteamOverlayVulkanLayer.dll").write_bytes(b"\0")
        if overlay:
            (steam / "GameOverlayRenderer.dll").write_bytes(b"\0")
        return steam

    def test_the_library_the_vulkan_layer_and_the_32_bit_overlay_are_all_required(self):
        for missing in ("ddraw", "layer", "overlay"):
            with self.subTest(missing=missing):
                workspace = tempfile.TemporaryDirectory()
                self.addCleanup(workspace.cleanup)
                previous, self.root = self.root, Path(workspace.name)
                steam = self.stage("d7vk", **{missing: False})
                with patch.object(renderer, "_wineland",
                                  lambda: self.root / "wineland"), \
                        patch.object(renderer, "_pfx_steam", lambda: steam):
                    self.assertFalse(renderer.d7vk_components_present())
                self.root = previous

    def test_a_complete_installation_is_reported_as_present(self):
        steam = self.stage("d7vk")

        with patch.object(renderer, "_wineland", lambda: self.root / "wineland"), \
                patch.object(renderer, "_pfx_steam", lambda: steam):
            self.assertTrue(renderer.d7vk_components_present())

    def test_sarek_supplies_the_legacy_libraries_from_its_own_build(self):
        steam = self.stage("dxvk-sarek")
        self.set_environment(WINSTEAM_GLOBAL_ENV="PROTON_DXVK_SAREK=1")

        with patch.object(renderer, "_wineland", lambda: self.root / "wineland"), \
                patch.object(renderer, "_pfx_steam", lambda: steam):
            self.assertTrue(renderer.d7vk_components_present())

        self.set_environment(WINSTEAM_GLOBAL_ENV="")
        with patch.object(renderer, "_wineland", lambda: self.root / "wineland"), \
                patch.object(renderer, "_pfx_steam", lambda: steam):
            self.assertFalse(renderer.d7vk_components_present())


class NoBuildTests(RendererTestCase):
    """With no Proton build configured the renderer says so and goes on,
    instead of handing Path(None) to the DXVK staging."""

    def test_a_compat_folder_without_a_build_is_no_build(self):
        # Not patched out: the build comes from env, over a compat folder that
        # holds nothing. The folder itself is not a build to stage from.
        compat = self.root / "compatibilitytools.d"
        compat.mkdir()
        self.set_environment(WINSTEAM_COMPAT_DIR=str(compat), WINSTEAM_TOOL="")
        env.reload()
        with patch.object(renderer, "ensure_d3d8_backend",
                          side_effect=AssertionError("staged")), \
                patch.object(renderer, "log") as log:
            environment = renderer._prepare_d3d8(True)

        self.assertIsNone(renderer._wineland())
        self.assertEqual(environment, {"PROTON_DXVK_D3D8": "1"})
        self.assertTrue(any("no Proton build is configured" in c.args[0]
                            for c in log.call_args_list))

    def test_no_build_has_no_d7vk_components(self):
        with patch.object(renderer, "_wineland", lambda: None):
            self.assertFalse(renderer.d7vk_components_present())

    def test_the_d3d8_backend_is_not_staged_from_no_build(self):
        with patch.object(renderer, "_wineland", lambda: None), \
                patch.object(renderer, "ensure_d3d8_backend",
                             side_effect=AssertionError("staged")), \
                patch.object(renderer, "log") as log:
            environment = renderer._prepare_d3d8(True)

        self.assertEqual(environment, {"PROTON_DXVK_D3D8": "1"})
        self.assertTrue(any("no Proton build is configured" in c.args[0]
                            for c in log.call_args_list))

    def test_dxwrapper_is_not_prepared_from_no_build(self):
        game = self.root / "game" / "game.exe"
        game.parent.mkdir(parents=True)
        game.write_bytes(b"MZ")
        with patch.object(renderer, "_wineland", lambda: None), \
                patch.object(renderer, "detect", return_value=("ddraw", game)), \
                patch.object(renderer, "prepare_dxwrapper",
                             side_effect=AssertionError("prepared")), \
                patch.object(renderer, "log") as log:
            environment = renderer.prepare_dxwrapper_renderer("220", apply=True)

        self.assertEqual(environment, {})
        self.assertTrue(any("no Proton build is configured" in c.args[0]
                            for c in log.call_args_list))


class KhronosLoaderTests(RendererTestCase):
    def test_steams_own_loader_is_used_when_it_is_present(self):
        shipped = self.root / "cef" / "vulkan-1.dll"
        shipped.parent.mkdir(parents=True)
        shipped.write_bytes(b"khronos")

        with patch.object(renderer, "_steam_khronos_loader", lambda: {64: shipped}), \
                patch.object(renderer, "ensure_loader") as download:
            self.assertEqual(renderer._khronos_loader(64, apply=True), shipped)

        download.assert_not_called()

    def test_a_previously_downloaded_loader_is_reused(self):
        cached = self.root / "runtime" / "vulkan-1.dll"
        cached.parent.mkdir(parents=True)
        cached.write_bytes(b"khronos")

        with patch.object(renderer, "_steam_khronos_loader", lambda: {}), \
                patch.object(renderer, "loader_path", return_value=cached), \
                patch.object(renderer, "ensure_loader") as download:
            self.assertEqual(renderer._khronos_loader(32, apply=True), cached)

        download.assert_not_called()

    def test_a_dry_run_never_downloads_a_loader(self):
        missing = self.root / "runtime" / "vulkan-1.dll"

        with patch.object(renderer, "_steam_khronos_loader", lambda: {}), \
                patch.object(renderer, "loader_path", return_value=missing), \
                patch.object(renderer, "ensure_loader") as download:
            self.assertEqual(renderer._khronos_loader(64, apply=False), missing)

        download.assert_not_called()

    def test_applying_downloads_the_pinned_runtime_when_nothing_is_local(self):
        missing = self.root / "runtime" / "vulkan-1.dll"
        fetched = self.root / "fetched.dll"

        with patch.object(renderer, "_steam_khronos_loader", lambda: {}), \
                patch.object(renderer, "loader_path", return_value=missing), \
                patch.object(renderer, "ensure_loader",
                             return_value=fetched) as download:
            self.assertEqual(renderer._khronos_loader(64, apply=True), fetched)

        download.assert_called_once_with(64)


class VulkanOverlayStagingTests(RendererTestCase):
    OVERLAY_ENVIRONMENT = {
        "WINEDLLOVERRIDES": "vulkan-1=n,b",
        "ENABLE_VK_LAYER_VALVE_steam_overlay_1": "1",
    }

    def setUp(self):
        super().setUp()
        self.game = self.root / "Game"
        self.exe = write_pe(self.game / "game.exe", PE64)
        self.source = self.root / "khronos" / "vulkan-1.dll"
        self.source.parent.mkdir(parents=True)
        self.source.write_bytes(b"khronos loader")

    def stage(self, apply=True):
        with patch.object(renderer, "_khronos_loader",
                          return_value=self.source), self.captured():
            return renderer.prepare_vulkan_overlay(self.exe, apply)

    def test_the_loader_and_its_marker_are_written_beside_the_executable(self):
        environment = self.stage()

        self.assertEqual(environment, self.OVERLAY_ENVIRONMENT)
        self.assertEqual(
            (self.game / "vulkan-1.dll").read_bytes(), b"khronos loader"
        )
        self.assertTrue((self.game / renderer.MARKER).is_file())

    def test_a_dry_run_reports_the_environment_without_writing_anything(self):
        environment = self.stage(apply=False)

        self.assertEqual(environment, self.OVERLAY_ENVIRONMENT)
        self.assertFalse((self.game / "vulkan-1.dll").exists())
        self.assertFalse((self.game / renderer.MARKER).exists())

    def test_a_loader_the_game_already_ships_is_left_alone(self):
        existing = self.game / "vulkan-1.dll"
        existing.write_bytes(b"game's own loader")

        with self.captured() as (_out, err):
            environment = renderer.prepare_vulkan_overlay(self.exe)

        self.assertEqual(environment, self.OVERLAY_ENVIRONMENT)
        self.assertEqual(existing.read_bytes(), b"game's own loader")
        self.assertIn("the game", err.getvalue())

    def test_a_loader_winsteam_staged_earlier_is_recognised_as_ours(self):
        (self.game / "vulkan-1.dll").write_bytes(b"khronos loader")
        (self.game / renderer.MARKER).write_text("staged")

        with self.captured() as (_out, err):
            renderer.prepare_vulkan_overlay(self.exe)

        self.assertIn("WinSteam", err.getvalue())

    def test_wines_builtin_loader_cannot_carry_the_overlay_layer(self):
        (self.game / "vulkan-1.dll").write_bytes(
            b"\x00\x01Wine builtin DLL\x00"
        )

        with self.captured() as (_out, err):
            environment = renderer.prepare_vulkan_overlay(self.exe)

        self.assertEqual(environment, {})
        self.assertIn("Wine Vulkan loader", err.getvalue())

    def test_nothing_is_staged_without_a_target_executable(self):
        with self.captured():
            self.assertEqual(renderer.prepare_vulkan_overlay(None), {})

    def test_an_executable_of_unknown_bitness_is_refused(self):
        stub = self.root / "unknown.exe"
        stub.write_bytes(b"not a portable executable")

        with self.captured() as (_out, err):
            self.assertEqual(renderer.prepare_vulkan_overlay(stub), {})

        self.assertIn("bitness", err.getvalue())

    def test_a_loader_that_cannot_be_obtained_disables_the_overlay(self):
        for error in (
            OSError("network down"),
            ValueError("checksum mismatch"),
            zipfile.BadZipFile("truncated archive"),
        ):
            with self.subTest(error=type(error).__name__):
                with patch.object(renderer, "_khronos_loader",
                                  side_effect=error), self.captured():
                    self.assertEqual(
                        renderer.prepare_vulkan_overlay(self.exe), {}
                    )

    def test_a_loader_that_was_never_installed_disables_the_overlay(self):
        with patch.object(renderer, "_khronos_loader",
                          return_value=self.root / "absent.dll"), \
                self.captured() as (_out, err):
            self.assertEqual(renderer.prepare_vulkan_overlay(self.exe), {})

        self.assertIn("not installed", err.getvalue())

    def test_a_failed_copy_leaves_no_half_configured_overlay(self):
        with patch.object(renderer, "_khronos_loader",
                          return_value=self.source), \
                patch.object(renderer, "copy_loader",
                             side_effect=OSError("read-only game folder")), \
                self.captured() as (_out, err):
            self.assertEqual(renderer.prepare_vulkan_overlay(self.exe), {})

        self.assertFalse((self.game / renderer.MARKER).exists())
        self.assertIn("could not install", err.getvalue())

    def test_the_staged_override_merges_with_the_games_own_overrides(self):
        self.set_environment(WINSTEAM_GAME_ENV="WINEDLLOVERRIDES=dsound=n,b")

        with patch.object(renderer, "vulkan_exe", return_value=self.exe), \
                patch.object(renderer, "_khronos_loader",
                             return_value=self.source), self.captured():
            environment = renderer.prepare_vulkan("1")

        self.assertEqual(
            environment["WINEDLLOVERRIDES"], "dsound=n,b;vulkan-1=n,b"
        )

    def test_no_executable_means_no_vulkan_environment_at_all(self):
        with patch.object(renderer, "vulkan_exe", return_value=None), \
                self.captured():
            self.assertEqual(renderer.prepare_vulkan("1"), {})


class ManagedLoaderRemovalTests(RendererTestCase):
    def setUp(self):
        super().setUp()
        self.game = self.root / "Game"
        self.exe = write_pe(self.game / "game.exe")
        self.loader = self.game / "vulkan-1.dll"
        self.loader.write_bytes(b"loader")
        self.marker = self.game / renderer.MARKER

    def test_only_a_loader_winsteam_staged_is_removed(self):
        with self.captured():
            renderer.remove_managed_vulkan_loader(self.exe)

        self.assertTrue(self.loader.is_file())

    def test_a_staged_loader_and_its_marker_are_both_removed(self):
        self.marker.write_text("staged")

        with self.captured() as (_out, err):
            renderer.remove_managed_vulkan_loader(self.exe, label="d7vk")

        self.assertFalse(self.loader.exists())
        self.assertFalse(self.marker.exists())
        self.assertIn("d7vk", err.getvalue())

    def test_a_dry_run_only_reports_what_it_would_remove(self):
        self.marker.write_text("staged")

        with self.captured() as (_out, err):
            renderer.remove_managed_vulkan_loader(self.exe, apply=False)

        self.assertTrue(self.loader.is_file())
        self.assertTrue(self.marker.is_file())
        self.assertIn("would be removed", err.getvalue())

    def test_a_marker_left_without_its_loader_is_still_cleaned_up(self):
        self.loader.unlink()
        self.marker.write_text("staged")

        with self.captured():
            renderer.remove_managed_vulkan_loader(self.exe)

        self.assertFalse(self.marker.exists())

    def test_there_is_nothing_to_remove_without_an_executable(self):
        with self.captured():
            renderer.remove_managed_vulkan_loader(None)

        self.assertTrue(self.loader.is_file())


class PrepareEngineTests(RendererTestCase):
    def prepare(self, engine, apply=True, **patches):
        defaults = {
            "install_dir": self.root / "Game",
            "prepare_renderer_config": {},
            "cleanup_dxwrapper": (),
        }
        defaults.update(patches)
        with contextlib.ExitStack() as stack:
            for name, value in defaults.items():
                stack.enter_context(
                    patch.object(renderer, name, return_value=value)
                )
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            return renderer.prepare("1", engine, apply)

    def test_direct3d_9_and_opengl_need_no_setup_of_their_own(self):
        self.assertEqual(self.prepare("d3d9"), {})
        self.assertEqual(self.prepare("opengl"), {})

    def test_an_unknown_engine_applies_nothing(self):
        self.assertEqual(self.prepare("glide"), {})
        self.assertEqual(self.prepare(None, detect=(None, None)), {})

    def test_direct3d_8_enables_the_dxvk_frontend_and_restores_its_backend(
        self,
    ):
        with patch.object(renderer, "ensure_d3d8_backend",
                          return_value=True) as restore:
            environment = self.prepare("d3d8",
                                       _wineland=self.root / "wineland")

        self.assertEqual(environment, {"PROTON_DXVK_D3D8": "1"})
        restore.assert_called_once()

    def test_a_broken_d3d8_backend_is_reported_but_still_enabled(self):
        with patch.object(renderer, "ensure_d3d8_backend",
                          side_effect=OSError("dist is read-only")), \
                contextlib.redirect_stderr(io.StringIO()) as err, \
                patch.object(renderer, "install_dir", return_value=None), \
                patch.object(renderer, "prepare_renderer_config",
                             return_value={}):
            environment = renderer.prepare("1", "d3d8")

        self.assertEqual(environment, {"PROTON_DXVK_D3D8": "1"})
        self.assertIn("WARNING", err.getvalue())

    def test_a_dry_run_never_touches_the_d3d8_backend(self):
        with patch.object(renderer, "ensure_d3d8_backend") as restore:
            self.assertEqual(
                self.prepare("d3d8", apply=False), {"PROTON_DXVK_D3D8": "1"}
            )

        restore.assert_not_called()

    def test_the_dxgi_renderers_need_nothing_set_up(self):
        # DXVK 3.1+ ships hot-patchable DXGI entry points, so there is no
        # per-build hookfix left to verify: no environment, no subprocess.
        for engine in ("dxvk", "vkd3d"):
            with self.subTest(engine=engine):
                with patch.object(renderer, "install_dir",
                                  return_value=None), \
                        patch.object(renderer, "prepare_renderer_config",
                                     return_value={}), \
                        patch.object(subprocess, "run") as run, \
                        contextlib.redirect_stderr(io.StringIO()) as err:
                    environment = renderer.prepare("1", engine)

                self.assertEqual(environment, {})
                self.assertIn("DXGI needs nothing", err.getvalue())
                run.assert_not_called()

    def test_leaving_dxwrapper_behind_cleans_up_its_staged_files(self):
        with patch.object(renderer, "install_dir",
                          return_value=self.root / "Game"), \
                patch.object(renderer, "prepare_renderer_config",
                             return_value={}), \
                patch.object(renderer, "cleanup_dxwrapper",
                             return_value=()) as cleanup, \
                contextlib.redirect_stderr(io.StringIO()):
            renderer.prepare("1", "d3d9")

        cleanup.assert_called_once_with(self.root / "Game")

    def test_preparing_dxwrapper_itself_does_not_clean_up_its_own_files(self):
        with patch.object(renderer, "install_dir",
                          return_value=self.root / "Game"), \
                patch.object(renderer, "prepare_renderer_config",
                             return_value={}), \
                patch.object(renderer, "detect",
                             return_value=("dxwrapper", None)), \
                patch.object(renderer, "dxwrapper_target", return_value=None), \
                patch.object(renderer, "cleanup_dxwrapper") as cleanup, \
                contextlib.redirect_stderr(io.StringIO()):
            renderer.prepare("1", "dxwrapper")

        cleanup.assert_not_called()

    def test_a_declared_engine_is_used_instead_of_detection(self):
        with patch.object(renderer, "detect") as detect, \
                patch.object(renderer, "install_dir", return_value=None), \
                patch.object(renderer, "prepare_renderer_config",
                             return_value={}), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            renderer.prepare("1", "d3d9")

        detect.assert_not_called()
        self.assertIn("declared 'd3d9'", err.getvalue())

    def test_the_auto_keyword_asks_the_detector(self):
        with patch.object(renderer, "detect",
                          return_value=("opengl", None)) as detect, \
                patch.object(renderer, "install_dir", return_value=None), \
                patch.object(renderer, "prepare_renderer_config",
                             return_value={}), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            renderer.prepare("1", "auto")

        detect.assert_called_once_with("1")
        self.assertIn("detected 'opengl'", err.getvalue())

    def test_a_dxwrapper_dry_run_declares_the_overrides_without_staging(self):
        target = self.root / "Game"
        target.mkdir()

        with patch.object(renderer, "detect", return_value=("d3d8", None)), \
                patch.object(renderer, "install_dir", return_value=target), \
                patch.object(renderer, "prepare_renderer_config",
                             return_value={}), \
                patch.object(renderer, "dxwrapper_target",
                             return_value=target), \
                patch.object(renderer, "dxwrapper_conflicting_files",
                             return_value=(target / "d3d8.dll",)), \
                patch.object(renderer, "dxwrapper_runtime_ready",
                             return_value=False), \
                patch.object(renderer, "prepare_dxwrapper") as staged, \
                patch.object(renderer, "detected_game_executable",
                             return_value=None), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            environment = renderer.prepare("1", "dxwrapper", apply=False)

        staged.assert_not_called()
        self.assertEqual(
            environment, {"WINEDLLOVERRIDES": "d3d8=n,b;d3d9=n,b"}
        )
        self.assertIn("downloads on first use", err.getvalue())
        self.assertIn("game-owned files block dxwrapper", err.getvalue())

    def test_a_dxwrapper_target_that_cannot_be_found_changes_nothing(self):
        with patch.object(renderer, "detect", return_value=("d7vk", None)), \
                patch.object(renderer, "install_dir", return_value=None), \
                patch.object(renderer, "prepare_renderer_config",
                             return_value={"DXVK_CONFIG_FILE": "/tmp/x"}), \
                patch.object(renderer, "dxwrapper_target", return_value=None), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            environment = renderer.prepare("1", "dxwrapper")

        self.assertEqual(environment, {"DXVK_CONFIG_FILE": "/tmp/x"})
        self.assertIn("no game executable directory", err.getvalue())

    def test_a_failed_dxwrapper_staging_keeps_the_renderer_config(self):
        target = self.root / "Game"
        target.mkdir()

        with patch.object(renderer, "detect", return_value=("d7vk", None)), \
                patch.object(renderer, "install_dir", return_value=target), \
                patch.object(renderer, "prepare_renderer_config",
                             return_value={"DXVK_CONFIG_FILE": "/tmp/x"}), \
                patch.object(renderer, "dxwrapper_target",
                             return_value=target), \
                patch.object(renderer, "prepare_dxwrapper",
                             side_effect=ValueError("bad ini")), \
                patch.object(renderer, "cleanup_dxwrapper", return_value=()), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            environment = renderer.prepare("1", "dxwrapper")

        self.assertEqual(environment, {"DXVK_CONFIG_FILE": "/tmp/x"})
        self.assertIn("could not be prepared", err.getvalue())

    def test_a_missing_d7vk_installation_is_reported(self):
        with patch.object(renderer, "d7vk_components_present",
                          return_value=False), \
                patch.object(renderer, "detected_game_executable",
                             return_value=None), \
                patch.object(renderer, "install_dir", return_value=None), \
                patch.object(renderer, "prepare_renderer_config",
                             return_value={}), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            environment = renderer.prepare("1", "d7vk")

        self.assertEqual(environment, {"PROTON_D7VK_DDRAW": "1"})
        self.assertIn("WARNING", err.getvalue())

    def test_the_bundled_d7vk_path_is_used_when_sarek_is_not_selected(self):
        with patch.object(renderer, "d7vk_components_present",
                          return_value=True), \
                patch.object(renderer, "detected_game_executable",
                             return_value=None), \
                patch.object(renderer, "install_dir", return_value=None), \
                patch.object(renderer, "prepare_renderer_config",
                             return_value={}), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            environment = renderer.prepare("1", "d7vk")

        self.assertEqual(environment, {"PROTON_D7VK_DDRAW": "1"})
        self.assertIn("bundled D7VK", err.getvalue())
        self.assertNotIn("WARNING", err.getvalue())

    def test_native_vulkan_combines_the_overlay_and_the_renderer_config(self):
        with patch.object(renderer, "prepare_vulkan",
                          return_value={"ENABLE_VK_LAYER_VALVE_steam_overlay_1":
                                        "1"}), \
                patch.object(renderer, "prepare_renderer_config",
                             return_value={"LOW_LATENCY_LAYER": "1"}), \
                patch.object(renderer, "install_dir", return_value=None), \
                contextlib.redirect_stderr(io.StringIO()):
            environment = renderer.prepare("1", "vulkan")

        self.assertEqual(environment, {
            "LOW_LATENCY_LAYER": "1",
            "ENABLE_VK_LAYER_VALVE_steam_overlay_1": "1",
        })

    def test_edited_dxwrapper_files_are_announced_when_the_renderer_changes(
        self,
    ):
        game = self.root / "Game"
        game.mkdir()

        with patch.object(renderer, "install_dir", return_value=game), \
                patch.object(renderer, "prepare_renderer_config",
                             return_value={}), \
                patch.object(renderer, "cleanup_dxwrapper",
                             return_value=(game / "dxwrapper.ini",)), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            renderer.prepare("1", "d3d9")

        self.assertIn("preserved modified files", err.getvalue())

    def test_a_staged_dxwrapper_merges_its_overrides_with_the_games_own(self):
        target = self.root / "Game"
        target.mkdir()
        self.set_environment(WINSTEAM_GAME_ENV="WINEDLLOVERRIDES=dsound=n,b")

        with patch.object(renderer, "detect", return_value=("d7vk", None)), \
                patch.object(renderer, "_wineland",
                             return_value=self.root / "wineland"), \
                patch.object(renderer, "install_dir", return_value=target), \
                patch.object(renderer, "prepare_renderer_config",
                             return_value={}), \
                patch.object(renderer, "dxwrapper_target",
                             return_value=target), \
                patch.object(renderer, "prepare_dxwrapper",
                             return_value="ddraw=n,b;d3d9=n,b") as staged, \
                patch.object(renderer, "detected_game_executable",
                             return_value=None), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            environment = renderer.prepare("1", "dxwrapper")

        self.assertEqual(
            environment["WINEDLLOVERRIDES"], "dsound=n,b;ddraw=n,b;d3d9=n,b"
        )
        self.assertEqual(staged.call_args.kwargs["mode"], "ddraw")
        self.assertIn("ddraw conversion", err.getvalue())

    def test_a_staged_dxwrapper_takes_the_games_saved_dxwrapper_settings(self):
        target = self.root / "Game"
        target.mkdir()
        saved = {"EnableD3d9Wrapper": "1"}

        with patch.object(renderer, "detect", return_value=("d7vk", None)), \
                patch.object(renderer, "_wineland",
                             return_value=self.root / "wineland"), \
                patch.object(renderer, "install_dir", return_value=target), \
                patch.object(renderer, "prepare_renderer_config",
                             return_value={}), \
                patch.object(renderer, "dxwrapper_target",
                             return_value=target), \
                patch.object(winsteam.renderer.config, "read_renderer_config",
                             return_value=saved) as read, \
                patch.object(renderer, "prepare_dxwrapper",
                             return_value="ddraw=n,b;d3d9=n,b") as staged, \
                patch.object(renderer, "detected_game_executable",
                             return_value=None), \
                contextlib.redirect_stderr(io.StringIO()):
            renderer.prepare("1", "dxwrapper")

        read.assert_called_once_with("1", "dxwrapper")
        self.assertEqual(staged.call_args.args, (target, saved))

    def test_the_d7vk_preparer_returns_only_its_own_variables(self):
        overlay = {"WINEDLLOVERRIDES": "vulkan-1=n,b",
                   "ENABLE_VK_LAYER_VALVE_steam_overlay_1": "1"}
        with patch.object(renderer, "d7vk_components_present",
                          return_value=True), \
                patch.object(renderer, "detected_game_executable",
                             return_value=None), \
                patch.object(renderer, "prepare_vulkan_overlay",
                             return_value=dict(overlay)) as staged, \
                contextlib.redirect_stderr(io.StringIO()):
            environment = renderer.prepare_d7vk("1", apply=False)

        self.assertEqual(environment, overlay | {"PROTON_D7VK_DDRAW": "1"})
        self.assertEqual(staged.call_args.args, (None, False, "d7vk overlay"))

    def test_the_dxwrapper_preparer_returns_only_its_own_overrides(self):
        target = self.root / "Game"
        target.mkdir()
        with patch.object(renderer, "detect", return_value=("d3d8", None)), \
                patch.object(renderer, "dxwrapper_target", return_value=target), \
                patch.object(renderer, "detected_game_executable",
                             return_value=None), \
                contextlib.redirect_stderr(io.StringIO()):
            environment = renderer.prepare_dxwrapper_renderer("1", apply=False)

        self.assertEqual(environment, {"WINEDLLOVERRIDES": "d3d8=n,b;d3d9=n,b"})

    def test_d7vk_keeps_the_renderer_config_beside_its_own_variables(self):
        with patch.object(renderer, "d7vk_components_present",
                          return_value=True), \
                patch.object(renderer, "detected_game_executable",
                             return_value=None), \
                patch.object(renderer, "install_dir", return_value=None), \
                patch.object(renderer, "prepare_renderer_config",
                             return_value={"DXVK_CONFIG_FILE": "/tmp/x"}), \
                contextlib.redirect_stderr(io.StringIO()):
            environment = renderer.prepare("1", "d7vk")

        self.assertEqual(environment, {"DXVK_CONFIG_FILE": "/tmp/x",
                                       "PROTON_D7VK_DDRAW": "1"})

    def test_a_staged_dxwrapper_keeps_the_renderer_config_too(self):
        target = self.root / "Game"
        target.mkdir()
        with patch.object(renderer, "detect", return_value=("ddraw", None)), \
                patch.object(renderer, "_wineland",
                             return_value=self.root / "wineland"), \
                patch.object(renderer, "install_dir", return_value=target), \
                patch.object(renderer, "prepare_renderer_config",
                             return_value={"DXVK_CONFIG_FILE": "/tmp/x"}), \
                patch.object(renderer, "dxwrapper_target", return_value=target), \
                patch.object(renderer, "prepare_dxwrapper",
                             return_value="ddraw=n,b;d3d9=n,b") as staged, \
                patch.object(renderer, "cleanup_dxwrapper", return_value=()), \
                patch.object(renderer, "detected_game_executable",
                             return_value=None), \
                contextlib.redirect_stderr(io.StringIO()):
            environment = renderer.prepare("1", "dxwrapper")

        self.assertEqual(environment, {"DXVK_CONFIG_FILE": "/tmp/x",
                                       "WINEDLLOVERRIDES": "ddraw=n,b;d3d9=n,b"})
        # The DXVK build comes from Proton at run time: dxwrapper is handed
        # its target, its values and its mode, and no build selection.
        self.assertEqual(len(staged.call_args.args), 2)
        self.assertEqual(staged.call_args.args[0], target)
        self.assertEqual(staged.call_args.kwargs, {"mode": "ddraw"})

    def test_sarek_supplies_the_d7vk_path_when_it_is_selected(self):
        self.set_environment(WINSTEAM_GLOBAL_ENV="PROTON_DXVK_SAREK=1")

        with patch.object(renderer, "d7vk_components_present",
                          return_value=True), \
                patch.object(renderer, "detected_game_executable",
                             return_value=None), \
                patch.object(renderer, "install_dir", return_value=None), \
                patch.object(renderer, "prepare_renderer_config",
                             return_value={}), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            renderer.prepare("1", "d7vk")

        self.assertIn("Sarek", err.getvalue())


class PrepareRendererConfigTests(RendererTestCase):
    def test_an_engine_outside_the_supported_list_activates_nothing(self):
        self.assertEqual(renderer.prepare_renderer_config("1", "glide"), {})
        self.assertEqual(renderer.prepare_renderer_config("1", None), {})

    def test_verification_never_writes_an_active_config(self):
        winsteam.renderer.config.write_renderer_config(
            "1", "vkd3d", {"vkd3d.nodxr": "True"}, self.config
        )

        self.assertEqual(
            renderer.prepare_renderer_config("1", "vkd3d", apply=False), {}
        )
        self.assertFalse((self.config / "1" / "active-dxvk.conf").exists())

    def test_an_activation_failure_is_reported_rather_than_raised(self):
        with patch.object(winsteam.renderer.config, "write_active_renderer_config",
                          side_effect=OSError("read-only config")), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(renderer.prepare_renderer_config("1", "dxvk"), {})

        self.assertIn("could not activate settings", err.getvalue())

    def test_list_valued_variables_merge_with_what_the_user_already_set(self):
        winsteam.renderer.config.write_renderer_config(
            "1", "vkd3d", {"vkd3d.nodxr": "True"}, self.config
        )
        self.set_environment(WINSTEAM_GLOBAL_ENV="VKD3D_CONFIG=single_queue")

        with contextlib.redirect_stderr(io.StringIO()):
            environment = renderer.prepare_renderer_config("1", "vkd3d")

        self.assertEqual(environment["VKD3D_CONFIG"], "single_queue,nodxr")

    def test_an_empty_profile_activates_nothing_and_says_nothing(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(renderer.prepare_renderer_config("1", "dxvk"), {})

        self.assertNotIn("activated", err.getvalue())


class RevertTests(RendererTestCase):
    def test_every_staged_loader_under_the_install_is_removed(self):
        game = self.root / "Game"
        for part in ("bin", "tools"):
            (game / part).mkdir(parents=True)
            (game / part / "vulkan-1.dll").write_bytes(b"loader")
            (game / part / renderer.MARKER).write_text("staged")
        keep = game / "third-party"
        keep.mkdir()
        (keep / "vulkan-1.dll").write_bytes(b"game's own")

        with patch.object(renderer, "install_dir", return_value=game), \
                patch.object(renderer, "cleanup_dxwrapper", return_value=()), \
                self.captured() as (_out, err):
            self.assertEqual(renderer.revert("1"), 2)

        self.assertFalse((game / "bin" / "vulkan-1.dll").exists())
        self.assertFalse((game / "tools" / renderer.MARKER).exists())
        self.assertTrue((keep / "vulkan-1.dll").is_file())
        self.assertIn("reverted 2 file(s)", err.getvalue())

    def test_a_marker_without_a_loader_is_removed_without_counting(self):
        game = self.root / "Game"
        game.mkdir()
        (game / renderer.MARKER).write_text("staged")

        with patch.object(renderer, "install_dir", return_value=game), \
                patch.object(renderer, "cleanup_dxwrapper", return_value=()), \
                self.captured() as (_out, err):
            renderer.revert("1")

        self.assertFalse((game / renderer.MARKER).exists())
        self.assertIn("reverted 0 file(s)", err.getvalue())

    def test_modified_dxwrapper_files_are_named_rather_than_deleted(self):
        game = self.root / "Game"
        game.mkdir()
        edited = game / "dxwrapper.ini"

        with patch.object(renderer, "install_dir", return_value=game), \
                patch.object(renderer, "cleanup_dxwrapper",
                             return_value=(edited,)), \
                self.captured() as (_out, err):
            renderer.revert("1")

        self.assertIn(str(edited), err.getvalue())

    def test_reverting_a_game_that_is_not_installed_fails(self):
        with patch.object(renderer, "install_dir", return_value=None), \
                self.captured() as (_out, err):
            self.assertIsNone(renderer.revert("1"))

        self.assertIn("no install dir", err.getvalue())


class CommandLineTests(RendererTestCase):
    def run_main(self, *argv):
        with patch.object(renderer.sys, "argv", ["winsteam_renderer.py", *argv]), \
                self.captured() as (out, err):
            code = renderer.main(["winsteam_renderer.py", *argv])
        return code, out.getvalue(), err.getvalue()

    def test_too_few_arguments_print_the_usage_text(self):
        code, out, err = self.run_main()

        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("winsteam_renderer.py detect", err)

        code, out, err = self.run_main("detect")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("winsteam_renderer.py detect", err)

    def test_an_unknown_command_is_refused(self):
        code, _out, err = self.run_main("frobnicate", "1")

        self.assertEqual(code, 2)
        self.assertIn("unknown command", err)

    def test_an_unknown_engine_is_refused_and_the_valid_ones_are_listed(self):
        code, _out, err = self.run_main("prepare", "1", "glide")

        self.assertEqual(code, 2)
        for engine in renderer.ENGINES:
            self.assertIn(engine, err)
        self.assertIn("auto", err)

    def test_detect_prints_the_engine_and_where_it_came_from(self):
        exe = write_pe(self.root / "game.exe")

        with patch.object(renderer, "detect", return_value=("dxvk", exe)):
            code, out, err = self.run_main("detect", "1")

        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "dxvk")
        self.assertIn(str(exe), err)

    def test_detect_prints_unknown_when_nothing_could_be_determined(self):
        with patch.object(renderer, "detect", return_value=(None, None)):
            code, out, _err = self.run_main("detect", "1")

        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "unknown")

    def test_bitness_prints_the_word_unknown_rather_than_none(self):
        with patch.object(renderer, "detected_game_executable",
                          return_value=None):
            code, out, _err = self.run_main("bitness", "1")

        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "unknown")

    def test_bitness_prints_the_architecture_of_the_detected_executable(self):
        exe = write_pe(self.root / "game.exe", PE32)

        with patch.object(renderer, "detected_game_executable",
                          return_value=exe):
            code, out, _err = self.run_main("bitness", "1")

        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "32")

    def test_prepare_writes_shell_assignments_to_stdout(self):
        with patch.object(renderer, "prepare", return_value={
            "PROTON_D7VK_DDRAW": "1",
            "WINEDLLOVERRIDES": "ddraw=n,b;d3d9=n,b",
        }) as prepared:
            code, out, _err = self.run_main("prepare", "1", "d7vk")

        self.assertEqual(code, 0)
        self.assertEqual(
            out.splitlines(),
            ["PROTON_D7VK_DDRAW=1", "WINEDLLOVERRIDES=ddraw=n,b;d3d9=n,b"],
        )
        prepared.assert_called_once_with("1", "d7vk", apply=True)

    def test_status_reports_without_applying_anything(self):
        with patch.object(renderer, "prepare", return_value={"A": "1"}) as run:
            code, out, _err = self.run_main("status", "1", "vulkan")

        self.assertEqual(code, 0)
        self.assertEqual(out, "")
        run.assert_called_once_with("1", "vulkan", apply=False)

    def test_an_engine_may_be_omitted_or_given_as_auto(self):
        with patch.object(renderer, "prepare", return_value={}) as run:
            self.run_main("prepare", "1")
            self.run_main("prepare", "1", "auto")

        self.assertEqual(
            [call.args for call in run.call_args_list],
            [("1", None), ("1", "auto")],
        )

    def test_revert_speaks_in_counts_and_main_in_exit_codes(self):
        with patch.object(renderer, "revert", return_value=None) as reverted:
            code, _out, _err = self.run_main("revert", "1")

        self.assertEqual(code, 1)
        reverted.assert_called_once_with("1")

        with patch.object(renderer, "revert", return_value=0):
            code, _out, _err = self.run_main("revert", "1")

        self.assertEqual(code, 0)


class DirectDrawEraTests(unittest.TestCase):
    """The titles that need d7vk are exactly the ones below Direct3D 8."""

    def test_an_early_direct3d_version_still_selects_the_directdraw_path(self):
        for versions in ("2.0", "1", "2", "0.9"):
            with self.subTest(versions=versions):
                self.assertEqual(
                    detection.engine_from_apis({"d3d": versions}), "d7vk")

    def test_opengl_listed_alongside_it_does_not_win(self):
        self.assertEqual(
            detection.engine_from_apis({"d3d": "2.0", "gl": "1.1"}), "d7vk")

    def test_a_direct3d_column_with_no_version_in_it_decides_nothing(self):
        self.assertEqual(
            detection.engine_from_apis({"d3d": "yes", "gl": "1.1"}), "opengl")
        self.assertIsNone(detection.engine_from_apis({"d3d": "unknown"}))


class ImportNameCaseTests(RendererTestCase):
    def test_the_case_of_the_name_asked_about_does_not_matter_either(self):
        binary = write_pe(self.root / "game.exe", imports=("vulkan-1.dll",))

        self.assertEqual(
            detection.exe_imports(binary, ("Vulkan-1.dll",)), {"Vulkan-1.dll"})


class InstallerSkipTests(RendererTestCase):
    def test_an_inno_setup_uninstaller_is_not_taken_for_the_game(self):
        root = self.root / "Some Game"
        root.mkdir()
        write_pe(root / "unins000.exe", imports=("d3d9.dll",),
                 padding=1 << 20)
        wanted = write_pe(root / "Some Game.exe", imports=("d3d9.dll",))

        found = detection.candidate_exes(root)

        self.assertIn(wanted, found)
        self.assertNotIn(root / "unins000.exe", found)


if __name__ == "__main__":
    unittest.main()
