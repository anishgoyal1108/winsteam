import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from winsteam_renderer_config import (
    activation_environment,
    read_renderer_config,
    validate_renderer_config,
    write_renderer_config,
)
from winsteam_renderer_options import options_for_renderer


RENDERER_SPEC = importlib.util.spec_from_file_location(
    "winsteam_renderer_config_test",
    Path(__file__).parents[1] / "winsteam-renderer.py",
)
renderer_helper = importlib.util.module_from_spec(RENDERER_SPEC)
RENDERER_SPEC.loader.exec_module(renderer_helper)


class RendererConfigTests(unittest.TestCase):
    def test_each_renderer_has_compatibility_options(self):
        for renderer in ("d7vk", "d3d9", "opengl", "dxvk", "vkd3d", "vulkan"):
            self.assertTrue(options_for_renderer(renderer), renderer)

    def test_renderer_files_are_separate_and_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            write_renderer_config("6310", "d7vk", {
                "ddraw.forceLegacyPresent": "True",
            }, directory)
            write_renderer_config("6310", "dxvk", {
                "dxvk.tearFree": "True",
            }, directory)

            self.assertEqual(read_renderer_config("6310", "d7vk", directory), {
                "ddraw.forceLegacyPresent": "True",
            })
            self.assertEqual(read_renderer_config("6310", "dxvk", directory), {
                "dxvk.tearFree": "True",
            })

    def test_unknown_and_wrong_renderer_options_are_reported(self):
        issues = validate_renderer_config({
            "not.real": "1",
            "dxgi.syncInterval": "1",
        }, "d7vk")

        self.assertEqual(
            {issue.category for issue in issues},
            {"Unknown renderer option", "Renderer mismatch"},
        )

    def test_sarek_rejects_missing_d7vk_features(self):
        issues = validate_renderer_config({
            "ddraw.colorKeyMasking": "True",
        }, "d7vk", sarek=True)

        self.assertEqual([issue.category for issue in issues], ["Sarek limitation"])

    def test_dxvk_activation_merges_existing_game_config(self):
        with tempfile.TemporaryDirectory() as directory:
            config_root = Path(directory) / "config"
            game_root = Path(directory) / "game"
            game_root.mkdir()
            (game_root / "dxvk.conf").write_text("dxvk.hud = fps\n")
            write_renderer_config("6310", "d7vk", {
                "ddraw.forceLegacyPresent": "True",
            }, config_root)

            environment = activation_environment(
                "6310", "d7vk", game_root, config_root
            )
            active = Path(environment["DXVK_CONFIG_FILE"])

            self.assertIn("dxvk.hud = fps", active.read_text())
            self.assertIn("ddraw.forceLegacyPresent = True", active.read_text())

    def test_non_dxvk_renderers_adapt_their_config(self):
        with tempfile.TemporaryDirectory() as directory:
            write_renderer_config("1", "vkd3d", {
                "vkd3d.single_queue": "True",
                "VKD3D_SWAPCHAIN_PRESENT_MODE": "MAILBOX",
            }, directory)
            write_renderer_config("2", "opengl", {
                "wined3d.csmt": "True",
            }, directory)

            self.assertEqual(
                activation_environment("1", "vkd3d", root=directory),
                {
                    "VKD3D_CONFIG": "single_queue",
                    "VKD3D_SWAPCHAIN_PRESENT_MODE": "MAILBOX",
                },
            )
            self.assertEqual(
                activation_environment("2", "opengl", root=directory),
                {"WINE_D3D_CONFIG": "csmt=0x1"},
            )

    def test_renderer_prepare_combines_d7vk_and_selected_config(self):
        with tempfile.TemporaryDirectory() as directory:
            write_renderer_config("6310", "d7vk", {
                "ddraw.emulateFrontBuffer": "True",
            }, directory)
            with patch(
                "winsteam_renderer_config.config_root",
                return_value=Path(directory),
            ):
                environment = renderer_helper.prepare("6310", "d7vk")

        self.assertEqual(environment["PROTON_D7VK_DDRAW"], "1")
        self.assertIn("DXVK_CONFIG_FILE", environment)

    def test_prepare_merges_existing_vkd3d_flags(self):
        with tempfile.TemporaryDirectory() as directory:
            write_renderer_config("1", "vkd3d", {
                "vkd3d.single_queue": "True",
            }, directory)
            with (
                patch(
                    "winsteam_renderer_config.config_root",
                    return_value=Path(directory),
                ),
                patch.dict(
                    renderer_helper.os.environ,
                    {"WINSTEAM_GLOBAL_ENV": "VKD3D_CONFIG=nodxr"},
                    clear=False,
                ),
            ):
                environment = renderer_helper.prepare("1", "vkd3d")

        self.assertEqual(environment["VKD3D_CONFIG"], "nodxr,single_queue")


if __name__ == "__main__":
    unittest.main()
