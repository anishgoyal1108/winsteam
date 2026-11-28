import contextlib
import importlib.util
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtGui import QImage

import winsteam_icon as icon

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

TINY_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8 8" '
    'width="8" height="8"><rect width="8" height="8" fill="#3366aa"/></svg>'
)


def _tools(**available):
    """A shutil.which stand-in that only knows about the named programs."""
    return lambda name: available.get(name)


def _writes_png(returncode=0, write=True):
    """A subprocess.run stand-in for a converter that produces a file."""

    def run(argv, **_kwargs):
        if write:
            for index, item in enumerate(argv):
                if item == "-o":
                    Path(argv[index + 1]).write_bytes(PNG_MAGIC)
                elif item.startswith("--export-filename="):
                    Path(item.split("=", 1)[1]).write_bytes(PNG_MAGIC)
        return subprocess.CompletedProcess(argv, returncode)

    return run


@contextlib.contextmanager
def sandbox(which=None, run=None):
    """A private XDG data home with no real converters reachable."""
    with tempfile.TemporaryDirectory() as directory:
        runner = Mock(side_effect=run) if run else Mock(
            side_effect=AssertionError("an external process was started")
        )
        with patch.dict(os.environ, {"XDG_DATA_HOME": directory}), \
                patch.object(icon.shutil, "which",
                             side_effect=which or _tools()), \
                patch.object(icon.subprocess, "run", runner):
            yield Path(directory), runner


class DataHomeTests(unittest.TestCase):
    def test_the_xdg_variable_selects_the_data_home(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"XDG_DATA_HOME": directory}):
                self.assertEqual(icon.data_home(), Path(directory))

    def test_an_unset_variable_falls_back_to_the_default_location(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"HOME": directory}, clear=False):
                os.environ.pop("XDG_DATA_HOME", None)

                self.assertEqual(
                    icon.data_home(), Path(directory) / ".local" / "share"
                )

    def test_an_empty_variable_falls_back_to_the_default_location(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(
                os.environ, {"HOME": directory, "XDG_DATA_HOME": ""}
            ):
                self.assertEqual(
                    icon.data_home(), Path(directory) / ".local" / "share"
                )

    def test_the_source_artwork_ships_beside_the_script(self):
        source = icon.source_svg()

        self.assertTrue(source.is_file())
        self.assertEqual(source.name, "winsteam-mark.svg")
        self.assertIn("<svg", source.read_text())


class RenderQtTests(unittest.TestCase):
    @contextlib.contextmanager
    def _workspace(self, svg_text=TINY_SVG):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            svg = root / "mark.svg"
            if svg_text is not None:
                svg.write_text(svg_text)
            yield svg, root / "out.png"

    def test_the_png_is_produced_at_exactly_the_requested_size(self):
        for size in (16, 24, 48, 256):
            with self.subTest(size=size), self._workspace() as (svg, png):
                self.assertTrue(icon._render_qt(svg, png, size))

                image = QImage(str(png))
                self.assertEqual((image.width(), image.height()), (size, size))
                self.assertEqual(png.read_bytes()[:8], PNG_MAGIC)

    def test_the_rendered_icon_keeps_its_transparent_background(self):
        with self._workspace() as (svg, png):
            icon._render_qt(svg, png, 32)

            self.assertTrue(QImage(str(png)).hasAlphaChannel())

    def test_a_zero_size_is_refused_without_leaving_a_file(self):
        with self._workspace() as (svg, png):
            self.assertFalse(icon._render_qt(svg, png, 0))
            self.assertFalse(png.exists())

    def test_a_negative_size_is_refused_without_leaving_a_file(self):
        with self._workspace() as (svg, png):
            self.assertFalse(icon._render_qt(svg, png, -32))
            self.assertFalse(png.exists())

    def test_a_missing_source_file_is_refused(self):
        with self._workspace(svg_text=None) as (svg, png):
            self.assertFalse(icon._render_qt(svg, png, 32))
            self.assertFalse(png.exists())

    def test_source_text_that_is_not_svg_is_refused(self):
        with self._workspace(svg_text="this is not markup at all") as (
            svg, png
        ):
            self.assertFalse(icon._render_qt(svg, png, 32))
            self.assertFalse(png.exists())

    def test_an_unwritable_destination_is_reported_rather_than_raised(self):
        with self._workspace() as (svg, png):
            self.assertFalse(
                icon._render_qt(svg, png.parent / "absent" / "out.png", 32)
            )

    def test_rendering_never_starts_a_helper_process(self):
        with self._workspace() as (svg, png):
            with patch.object(
                icon.subprocess, "run",
                side_effect=AssertionError("an external process was started"),
            ):
                self.assertTrue(icon._render_qt(svg, png, 32))


class RenderExternalTests(unittest.TestCase):
    @contextlib.contextmanager
    def _workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            svg = root / "mark.svg"
            svg.write_text(TINY_SVG)
            yield svg, root / "out.png"

    def test_no_converter_installed_means_no_process_and_no_success(self):
        runner = Mock(side_effect=AssertionError("an external process ran"))
        with self._workspace() as (svg, png), patch.object(
            icon.shutil, "which", side_effect=_tools()
        ), patch.object(icon.subprocess, "run", runner):
            self.assertFalse(icon._render_external(svg, png, 32))

        runner.assert_not_called()

    def test_rsvg_convert_is_asked_for_the_requested_square_size(self):
        runner = Mock(side_effect=_writes_png())
        with self._workspace() as (svg, png), patch.object(
            icon.shutil, "which", side_effect=_tools(**{
                "rsvg-convert": "/usr/bin/rsvg-convert"
            })
        ), patch.object(icon.subprocess, "run", runner):
            self.assertTrue(icon._render_external(svg, png, 48))

            argv = runner.call_args.args[0]
            self.assertEqual(argv[0], "rsvg-convert")
            self.assertEqual(argv[argv.index("-w") + 1], "48")
            self.assertEqual(argv[argv.index("-h") + 1], "48")
            self.assertEqual(argv[argv.index("-o") + 1], str(png))
            self.assertIn(str(svg), argv)
            self.assertTrue(png.is_file())

    def test_a_failing_rsvg_convert_is_not_reported_as_success(self):
        with self._workspace() as (svg, png), patch.object(
            icon.shutil, "which", side_effect=_tools(**{
                "rsvg-convert": "/usr/bin/rsvg-convert"
            })
        ), patch.object(
            icon.subprocess, "run",
            side_effect=_writes_png(returncode=1, write=False),
        ):
            self.assertFalse(icon._render_external(svg, png, 32))
            self.assertFalse(png.exists())

    def test_a_converter_that_writes_nothing_is_not_reported_as_success(self):
        with self._workspace() as (svg, png), patch.object(
            icon.shutil, "which", side_effect=_tools(**{
                "rsvg-convert": "/usr/bin/rsvg-convert"
            })
        ), patch.object(
            icon.subprocess, "run", side_effect=_writes_png(write=False)
        ):
            self.assertFalse(icon._render_external(svg, png, 32))

    def test_inkscape_is_used_when_rsvg_convert_is_absent(self):
        runner = Mock(side_effect=_writes_png())
        with self._workspace() as (svg, png), patch.object(
            icon.shutil, "which",
            side_effect=_tools(inkscape="/usr/bin/inkscape")
        ), patch.object(icon.subprocess, "run", runner):
            self.assertTrue(icon._render_external(svg, png, 64))

            argv = runner.call_args.args[0]
            self.assertEqual(argv[0], "inkscape")
            self.assertIn(f"--export-filename={png}", argv)
            self.assertIn("--export-width=64", argv)
            self.assertIn("--export-height=64", argv)
            self.assertTrue(png.is_file())

    def test_inkscape_takes_over_when_rsvg_convert_fails(self):
        def run(argv, **kwargs):
            if argv[0] == "rsvg-convert":
                return subprocess.CompletedProcess(argv, 1)
            return _writes_png()(argv, **kwargs)

        with self._workspace() as (svg, png), patch.object(
            icon.shutil, "which", side_effect=_tools(**{
                "rsvg-convert": "/usr/bin/rsvg-convert",
                "inkscape": "/usr/bin/inkscape",
            })
        ), patch.object(icon.subprocess, "run", side_effect=run):
            self.assertTrue(icon._render_external(svg, png, 32))
            self.assertTrue(png.is_file())

    def test_both_converters_failing_gives_up(self):
        with self._workspace() as (svg, png), patch.object(
            icon.shutil, "which", side_effect=_tools(**{
                "rsvg-convert": "/usr/bin/rsvg-convert",
                "inkscape": "/usr/bin/inkscape",
            })
        ), patch.object(
            icon.subprocess, "run",
            side_effect=_writes_png(returncode=1, write=False),
        ):
            self.assertFalse(icon._render_external(svg, png, 32))


class InstallTests(unittest.TestCase):
    def _theme(self, home):
        return home / "icons" / "hicolor"

    def test_every_advertised_size_lands_in_the_icon_theme(self):
        with sandbox() as (home, runner):
            svg_ok, made, errors = icon.install(verbose=False)

            theme = self._theme(home)
            self.assertTrue(svg_ok)
            self.assertEqual(errors, [])
            self.assertEqual(made, len(icon.SIZES))
            self.assertTrue(
                (theme / "scalable" / "apps" / "winsteam.svg").is_file()
            )
            for size in icon.SIZES:
                png = theme / f"{size}x{size}" / "apps" / "winsteam.png"
                self.assertTrue(png.is_file(), png)
                image = QImage(str(png))
                self.assertEqual(
                    (image.width(), image.height()), (size, size), png
                )
            runner.assert_not_called()

    def test_the_installed_svg_has_every_colour_token_substituted(self):
        with sandbox() as (home, _runner):
            icon.install(verbose=False)

            text = (
                self._theme(home) / "scalable" / "apps" / "winsteam.svg"
            ).read_text()

            self.assertNotIn("{{", text)
            self.assertIn("<svg", text)

    def test_nothing_is_written_outside_the_icon_theme(self):
        with sandbox() as (home, _runner):
            icon.install(verbose=False)

            self.assertEqual(
                [path.name for path in home.iterdir()], ["icons"]
            )

    def test_a_missing_source_drawing_is_reported_and_installs_nothing(self):
        with sandbox() as (home, _runner), tempfile.TemporaryDirectory() as t:
            absent = Path(t) / "winsteam-mark.svg"
            with patch.object(icon, "source_svg", return_value=absent):
                svg_ok, made, errors = icon.install(verbose=False)

            self.assertFalse(svg_ok)
            self.assertEqual(made, 0)
            self.assertEqual(len(errors), 1)
            self.assertIn(str(absent), errors[0])
            self.assertFalse((home / "icons").exists())

    def test_artwork_that_cannot_be_prepared_renders_nothing_and_says_so_once(self):
        import winsteam.ui.icons as icons
        with sandbox() as (home, runner), \
                patch.object(icons, "themed_svg_text",
                             side_effect=OSError("unreadable")):
            svg_ok, made, errors = icon.install(verbose=False)

            self.assertEqual((svg_ok, made), (False, 0))
            self.assertEqual(len(errors), 1)
            self.assertIn("could not prepare the SVG", errors[0])
            self.assertEqual(list(self._theme(home).rglob("*.png")), [])
            runner.assert_not_called()

    def test_a_failing_converter_falls_back_to_the_builtin_renderer(self):
        with sandbox(
            which=_tools(**{"rsvg-convert": "/usr/bin/rsvg-convert"}),
            run=_writes_png(returncode=1, write=False),
        ) as (home, runner):
            svg_ok, made, errors = icon.install(verbose=False)

            self.assertTrue(svg_ok)
            self.assertEqual(made, len(icon.SIZES))
            self.assertEqual(errors, [])
            self.assertEqual(runner.call_count, len(icon.SIZES))
            image = QImage(str(
                self._theme(home) / "48x48" / "apps" / "winsteam.png"
            ))
            self.assertEqual((image.width(), image.height()), (48, 48))

    def test_a_working_converter_is_preferred_over_the_builtin_renderer(self):
        with sandbox(
            which=_tools(**{"rsvg-convert": "/usr/bin/rsvg-convert"}),
            run=_writes_png(),
        ) as (home, runner):
            svg_ok, made, errors = icon.install(verbose=False)

            self.assertTrue(svg_ok)
            self.assertEqual(made, len(icon.SIZES))
            self.assertEqual(errors, [])
            requested = sorted(
                int(call.args[0][call.args[0].index("-w") + 1])
                for call in runner.call_args_list
            )
            self.assertEqual(requested, sorted(icon.SIZES))

    def test_unrenderable_artwork_is_reported_for_every_size(self):
        with sandbox() as (home, _runner), tempfile.TemporaryDirectory() as t:
            broken = Path(t) / "winsteam-mark.svg"
            broken.write_text("<svg>truncated and never closed")
            with patch.object(icon, "source_svg", return_value=broken):
                svg_ok, made, errors = icon.install(verbose=False)

            self.assertTrue(svg_ok)
            self.assertEqual(made, 0)
            self.assertEqual(len(errors), len(icon.SIZES))
            for error in errors:
                self.assertIn("could not render", error)
            self.assertEqual(
                list(self._theme(home).rglob("*.png")), []
            )

    def test_one_blocked_size_does_not_stop_the_remaining_ones(self):
        with sandbox() as (home, _runner):
            theme = self._theme(home)
            theme.mkdir(parents=True)
            (theme / "16x16").write_text("not a directory")

            svg_ok, made, errors = icon.install(verbose=False)

            self.assertTrue(svg_ok)
            self.assertEqual(made, len(icon.SIZES) - 1)
            self.assertEqual(len(errors), 1)
            self.assertIn("16x16", errors[0])
            self.assertTrue(
                (theme / "256x256" / "apps" / "winsteam.png").is_file()
            )

    @unittest.skipIf(os.geteuid() == 0, "root can write anywhere")
    def test_an_unwritable_data_home_is_reported_rather_than_raised(self):
        with sandbox() as (home, _runner):
            home.chmod(0o500)
            try:
                svg_ok, made, errors = icon.install(verbose=False)
            finally:
                home.chmod(0o700)

            self.assertFalse(svg_ok)
            self.assertEqual(made, 0)
            self.assertTrue(errors)
            self.assertTrue(
                any("could not install the SVG" in error for error in errors)
            )
            self.assertEqual(list(home.iterdir()), [])

    def test_the_theme_caches_are_refreshed_when_the_tools_exist(self):
        with sandbox(
            which=_tools(**{
                "gtk-update-icon-cache": "/usr/bin/gtk-update-icon-cache",
                "xdg-icon-resource": "/usr/bin/xdg-icon-resource",
            }),
            run=lambda argv, **_kwargs: subprocess.CompletedProcess(argv, 0),
        ) as (home, runner):
            icon.install(verbose=False)

            started = [call.args[0][0] for call in runner.call_args_list]
            self.assertIn("gtk-update-icon-cache", started)
            self.assertIn("xdg-icon-resource", started)
            cache_call = next(
                call for call in runner.call_args_list
                if call.args[0][0] == "gtk-update-icon-cache"
            )
            self.assertIn(str(self._theme(home)), cache_call.args[0])

    def test_verbose_output_names_what_was_installed(self):
        with sandbox() as (home, _runner):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                icon.install(verbose=True)

            printed = out.getvalue()
            self.assertIn("winsteam.svg", printed)
            self.assertIn(str(len(icon.SIZES)), printed)

    def test_quiet_installs_print_nothing(self):
        with sandbox() as (home, _runner):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                icon.install(verbose=False)

            self.assertEqual(out.getvalue(), "")


class MainTests(unittest.TestCase):
    def _run(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(icon.sys, "argv", argv), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = icon.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_a_successful_install_succeeds_quietly_on_stderr(self):
        with sandbox() as (home, _runner):
            code, out, err = self._run(["winsteam_icon.py"])

            self.assertEqual(code, 0)
            self.assertEqual(err, "")
            self.assertIn("installed", out)

    def test_the_quiet_flag_keeps_stdout_clear(self):
        with sandbox() as (home, _runner):
            code, out, err = self._run(["winsteam_icon.py", "--quiet"])

            self.assertEqual(code, 0)
            self.assertEqual(out, "")

    def test_a_missing_source_drawing_fails_with_an_explanation(self):
        with sandbox() as (home, _runner), tempfile.TemporaryDirectory() as t:
            absent = Path(t) / "winsteam-mark.svg"
            with patch.object(icon, "source_svg", return_value=absent):
                code, _out, err = self._run(["winsteam_icon.py", "--quiet"])

            self.assertEqual(code, 1)
            self.assertIn("is missing", err)
            self.assertIn("could not be installed", err)


class SourceOverrideTests(unittest.TestCase):
    def setUp(self):
        import winsteam.env
        self.env = winsteam.env.env
        self.addCleanup(self.env.reload)

    def test_the_drawing_can_be_pointed_somewhere_else(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"WINSTEAM_HOME": directory}):
                self.env.reload()
                self.assertEqual(icon.source_svg(),
                                 Path(directory) / "winsteam-mark.svg")

    def test_without_an_override_it_sits_beside_the_script(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WINSTEAM_HOME", None)
            self.env.reload()

            self.assertEqual(icon.source_svg(),
                             Path(icon.__file__).resolve().parent
                             / "winsteam-mark.svg")

    def test_the_tree_the_environment_resolved_is_the_source(self):
        # A WINSTEAM_HOME from the config file counts as one from the
        # environment does; source_svg reads the resolved value.
        with tempfile.TemporaryDirectory() as directory, \
                patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WINSTEAM_HOME", None)
            self.env.reload()
            with patch.object(self.env, "home", Path(directory), create=True):
                self.assertEqual(icon.source_svg(),
                                 Path(directory) / "winsteam-mark.svg")


class RenderVerificationTests(unittest.TestCase):
    @contextlib.contextmanager
    def _workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            svg = root / "mark.svg"
            svg.write_text(TINY_SVG)
            yield svg, root / "out.png"

    def test_a_file_that_is_not_a_png_does_not_count_as_rendered(self):
        def writes_rubbish(argv, **_kwargs):
            for index, item in enumerate(argv):
                if item == "-o":
                    Path(argv[index + 1]).write_bytes(b"<html>error</html>")
            return subprocess.CompletedProcess(argv, 0)

        with self._workspace() as (svg, png), patch.object(
            icon.shutil, "which", side_effect=_tools(**{
                "rsvg-convert": "/usr/bin/rsvg-convert"})
        ), patch.object(icon.subprocess, "run", side_effect=writes_rubbish):
            self.assertFalse(icon._render_external(svg, png, 32))

    def test_a_truncated_file_does_not_count_as_rendered(self):
        def writes_nothing_much(argv, **_kwargs):
            for index, item in enumerate(argv):
                if item == "-o":
                    Path(argv[index + 1]).write_bytes(b"")
            return subprocess.CompletedProcess(argv, 0)

        with self._workspace() as (svg, png), patch.object(
            icon.shutil, "which", side_effect=_tools(**{
                "rsvg-convert": "/usr/bin/rsvg-convert"})
        ), patch.object(icon.subprocess, "run",
                        side_effect=writes_nothing_much):
            self.assertFalse(icon._render_external(svg, png, 32))

    def test_a_stale_file_from_an_earlier_run_is_not_a_rendered_size(self):
        # rsvg-convert exits 0 without touching the file; the previous
        # rendering is still there and must not be counted as this one.
        with self._workspace() as (svg, png):
            png.write_bytes(b"not a png either")
            with patch.object(
                icon.shutil, "which",
                side_effect=_tools(**{"rsvg-convert": "/usr/bin/rsvg-convert"})
            ), patch.object(icon.subprocess, "run",
                            side_effect=_writes_png(write=False)):
                self.assertFalse(icon._render_external(svg, png, 32))


class ConverterTimeoutTests(unittest.TestCase):
    def test_every_external_command_is_given_a_deadline(self):
        seen = []

        def record(argv, **kwargs):
            seen.append((argv[0], kwargs.get("timeout")))
            for index, item in enumerate(argv):
                if item == "-o":
                    Path(argv[index + 1]).write_bytes(PNG_MAGIC)
            return subprocess.CompletedProcess(argv, 0)

        with sandbox(which=_tools(**{
            "rsvg-convert": "/usr/bin/rsvg-convert",
            "gtk-update-icon-cache": "/usr/bin/gtk-update-icon-cache",
            "xdg-icon-resource": "/usr/bin/xdg-icon-resource",
        }), run=record):
            icon.install(verbose=False)

        self.assertTrue(seen)
        for program, timeout in seen:
            with self.subTest(program=program):
                self.assertIsNotNone(timeout)
                self.assertGreater(timeout, 0)

    def test_a_converter_that_hangs_does_not_hang_the_installer(self):
        def hang(argv, **_kwargs):
            raise subprocess.TimeoutExpired(argv, 60)

        with sandbox(which=_tools(**{
            "rsvg-convert": "/usr/bin/rsvg-convert"}), run=hang):
            svg_ok, made, _errors = icon.install(verbose=False)

        self.assertTrue(svg_ok)
        self.assertEqual(made, len(icon.SIZES))


@unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0,
                 "permission bits do not restrict root")
class UnwritableScalableTests(unittest.TestCase):
    def test_the_png_sizes_survive_an_unwritable_scalable_folder(self):
        with sandbox() as (home, _runner):
            scalable = home / "icons" / "hicolor" / "scalable"
            scalable.mkdir(parents=True)
            scalable.chmod(0o500)
            try:
                svg_ok, made, errors = icon.install(verbose=False)
            finally:
                scalable.chmod(0o700)

            self.assertFalse(svg_ok)
            self.assertEqual(made, len(icon.SIZES))
            self.assertEqual(len(errors), 1, errors)
            for size in icon.SIZES:
                png = (home / "icons" / "hicolor" / f"{size}x{size}" / "apps"
                       / "winsteam.png")
                self.assertTrue(png.is_file(), png)


class OneApplicationTests(unittest.TestCase):
    def test_the_qt_application_is_made_once_and_kept(self):
        first = icon._qt_application()
        second = icon._qt_application()

        self.assertIs(first, second)
        self.assertIsNotNone(first)


class ExitStatusTests(unittest.TestCase):
    def run_main(self, argv=("--quiet",)):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(icon.sys, "argv", ["winsteam_icon.py", *argv]), \
                patch("sys.stdout", out), patch("sys.stderr", err):
            code = icon.main(["winsteam_icon.py", *argv])
        return code, out.getvalue() + err.getvalue()

    def test_an_svg_with_no_png_sizes_is_not_reported_as_success(self):
        with sandbox(), patch.object(icon, "_render_external",
                                     return_value=False), \
                patch.object(icon, "_render_qt", return_value=False):
            code, output = self.run_main()

        self.assertEqual(code, 1)
        self.assertIn("PNG", output)

    def test_a_complete_install_still_succeeds(self):
        with sandbox():
            code, _output = self.run_main()

        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
