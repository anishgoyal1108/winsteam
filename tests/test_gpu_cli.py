import contextlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import winsteam.gpu as gpu

# The CLI face lives in the same module as the enumeration it fronts.
cli = gpu


AMD = "0x1002"
NVIDIA = "0x10de"
INTEL = "0x8086"

FLATPAK_APP = "com.valvesoftware.Steam"


def completed(stdout="", stderr="", returncode=0):
    return subprocess.CompletedProcess(args=[], returncode=returncode,
                                       stdout=stdout, stderr=stderr)


def override_output(*environment_lines):
    """The INI-shaped report that flatpak override --show prints."""
    body = ["[Context]", "sockets=!wayland;", "", "[Environment]"]
    body.extend(environment_lines)
    return "\n".join(body) + "\n"


class GpuCliTestCase(unittest.TestCase):
    """Drives the script against a fake /sys/class/drm and a fake flatpak."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.base = Path(self.dir.name)
        self.drm = self.base / "drm"
        self.devices = self.base / "devices"
        self.sysroot = self.base / "sysroot"
        for path in (self.drm, self.devices, self.sysroot):
            path.mkdir(parents=True)
        drm_patch = patch.object(gpu, "DRM", self.drm)
        drm_patch.start()
        self.addCleanup(drm_patch.stop)
        # Keeps the Vulkan ICD search inside the fixture.
        path_patch = patch.object(
            gpu, "Path", lambda p: self.sysroot / str(p).lstrip("/"))
        path_patch.start()
        self.addCleanup(path_patch.stop)
        self.calls = []
        self.flatpak_result = completed()
        self.env = {}

    def card(self, name, vendor, device, slot, driver):
        node = self.devices / slot
        node.mkdir(exist_ok=True)
        (node / "vendor").write_text(vendor + "\n")
        (node / "device").write_text(device + "\n")
        (node / "boot_vga").write_text("0\n")
        module = self.base / "drivers" / driver
        module.mkdir(parents=True, exist_ok=True)
        if not (node / "driver").exists():
            os.symlink(module, node / "driver")
        card = self.drm / name
        card.mkdir(exist_ok=True)
        if not (card / "device").exists():
            os.symlink(node, card / "device")

    def connector(self, name, status="connected"):
        path = self.drm / name
        path.mkdir(exist_ok=True)
        (path / "status").write_text(status + "\n")

    def three_gpu_machine(self):
        self.card("card0", AMD, "0x1111", "0000:01:00.0", "amdgpu")
        self.card("card1", NVIDIA, "0x2222", "0000:02:00.0", "nvidia")
        self.card("card2", INTEL, "0x3333", "0000:00:02.0", "i915")
        self.connector("card0-DP-1", "connected")

    def run_command(self, *args):
        def run(cmd, **kwargs):
            self.calls.append((list(cmd), kwargs))
            outcome = self.flatpak_result
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        buffer, errors = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, self.env, clear=True), \
                patch.object(cli.subprocess, "run", side_effect=run), \
                patch.object(sys, "argv", ["winsteam_gpu.py", *args]), \
                contextlib.redirect_stdout(buffer), \
                contextlib.redirect_stderr(errors):
            code = cli.main(["winsteam_gpu.py", *args])
        self.err = errors.getvalue()
        return code, buffer.getvalue()

    def profile(self):
        def run(cmd, **kwargs):
            self.calls.append((list(cmd), kwargs))
            outcome = self.flatpak_result
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        import winsteam.env
        self.addCleanup(winsteam.env.env.reload)
        environ = {"HOME": str(self.base / "home"), **self.env}
        with patch.dict(os.environ, environ, clear=True), \
                patch.object(cli.subprocess, "run", side_effect=run):
            winsteam.env.env.reload()
            return cli.current_profile()


class ConfirmAlignmentTests(GpuCliTestCase):
    def confirm(self, choice, pinned=False, seen=None):
        class _App:
            def __init__(self, _argv):
                pass

            def setApplicationName(self, _name):
                pass

        def chooser(*args, **kwargs):
            if seen is not None:
                seen.append(args)
                seen.append(kwargs)
            return choice

        asked = []

        def pinned_elsewhere(selector):
            asked.append(selector)
            return pinned

        with (
            patch.object(cli, "resolve",
                         side_effect=[gpu.Gpu(card="card0", vendor="amd"),
                                      gpu.Gpu(card="card1", vendor="nvidia")]),
            patch.object(cli, "pinned_elsewhere", pinned_elsewhere),
            patch.dict(sys.modules, {
                "PyQt6.QtWidgets": _stub_module(QApplication=_App),
                "winsteam.ui.theme": _stub_module(apply_app_theme=lambda app: None),
                "winsteam.ui.widgets": _stub_module(choose_gpu_alignment=chooser),
            }),
        ):
            code = cli.confirm_alignment("card0", "card1")
        if seen is not None:
            seen.append(asked)
        return code

    def test_the_prompt_is_told_whether_the_overrides_beat_the_game_gpu(self):
        # Asked about the game's selector (the second); the answer is the prompt's fourth argument.
        for pinned in (True, False):
            with self.subTest(pinned=pinned):
                seen = []
                self.assertEqual(self.confirm("cancel", pinned, seen), 1)
                (args, kwargs, asked) = seen
                self.assertEqual(asked, ["card1"])
                self.assertEqual(len(args), 4)
                self.assertIsNone(args[0])
                self.assertIs(args[3], pinned)
                # The answer it cannot carry out is not offered.
                self.assertEqual(kwargs, {"can_move_interface": False})

    def test_only_forcing_the_interface_gpu_counts_as_consent(self):
        self.assertEqual(self.confirm("use_interface_for_game"), 0)

    def test_a_cancelled_dialog_does_not_read_as_consent(self):
        self.assertEqual(self.confirm("cancel"), 1)

    def test_the_unsupported_direction_does_not_read_as_consent(self):
        self.assertEqual(self.confirm("use_game_for_interface"), 1)

    def test_an_unresolvable_selector_is_a_usage_error(self):
        with patch.object(cli, "resolve", return_value=None):
            self.assertEqual(cli.confirm_alignment("missing", "card1"), 2)


def _stub_module(**attrs):
    import types

    module = types.ModuleType("stub")
    for name, value in attrs.items():
        setattr(module, name, value)
    return module


class ListTests(GpuCliTestCase):
    def test_listing_is_the_default_command(self):
        self.three_gpu_machine()
        default_code, default_out = self.run_command()
        explicit_code, explicit_out = self.run_command("list")
        self.assertEqual(default_code, 0)
        self.assertEqual(default_out, explicit_out)

    def test_every_gpu_is_listed_with_its_selectors(self):
        self.three_gpu_machine()
        code, out = self.run_command("list")
        self.assertEqual(code, 0)
        self.assertEqual(len(out.strip().splitlines()), 3)
        for token in ("card0", "card1", "card2", "amd", "nvidia", "intel",
                      "1002:1111", "0000:02:00.0", "i915"):
            with self.subTest(token=token):
                self.assertIn(token, out)

    def test_listing_a_machine_with_no_gpus_still_succeeds(self):
        code, out = self.run_command("list")
        self.assertEqual(code, 0)
        self.assertIn("no GPUs found", out)

    def test_listing_never_runs_an_external_command(self):
        self.three_gpu_machine()
        self.run_command("list")
        self.assertEqual(self.calls, [])


class EnvTests(GpuCliTestCase):
    def setUp(self):
        super().setUp()
        self.three_gpu_machine()

    def test_a_missing_selector_is_a_usage_error(self):
        code, out = self.run_command("env")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")

    def test_nothing_to_change_exits_non_zero_and_prints_nothing(self):
        # The shell wrappers export only on exit code 0, so "no change" must not look like success.
        for selector in ("auto", "default", ""):
            with self.subTest(selector=selector):
                code, out = self.run_command("env", selector)
                self.assertEqual(code, 1)
                self.assertEqual(out, "")

    def test_an_unknown_selector_exits_non_zero(self):
        for selector in ("card9", "0000:99:00.0", "nosuchvendor"):
            with self.subTest(selector=selector):
                code, out = self.run_command("env", selector)
                self.assertEqual(code, 1)
                self.assertEqual(out, "")

    def test_a_mesa_gpu_is_printed_as_a_dri_prime_assignment(self):
        code, out = self.run_command("env", "card0")
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "DRI_PRIME=pci-0000_01_00_0")

    def test_an_nvidia_gpu_is_printed_as_its_offload_variables(self):
        code, out = self.run_command("env", "card1")
        self.assertEqual(code, 0)
        self.assertIn("__NV_PRIME_RENDER_OFFLOAD=1", out)
        self.assertIn("__GLX_VENDOR_LIBRARY_NAME=nvidia", out)
        self.assertNotIn("DRI_PRIME=", out)

    def test_the_printed_text_parses_back_into_the_same_assignments(self):
        # The output feeds `export $(winsteam_gpu.py env ...)` and must survive a whitespace split.
        for selector in ("card0", "card1", "card2", "0", "1", "2",
                         "amd", "nvidia", "0000:01:00.0"):
            with self.subTest(selector=selector):
                code, out = self.run_command("env", selector)
                self.assertEqual(code, 0)
                pairs = dict(token.split("=", 1) for token in out.split())
                self.assertEqual(pairs, gpu.env_for(selector))
                for value in pairs.values():
                    self.assertNotIn(" ", value)

    def test_env_never_runs_an_external_command(self):
        self.run_command("env", "card1")
        self.assertEqual(self.calls, [])


class SameTests(GpuCliTestCase):
    def setUp(self):
        super().setUp()
        self.three_gpu_machine()

    def test_too_few_arguments_is_a_usage_error(self):
        self.assertEqual(self.run_command("same")[0], 2)
        self.assertEqual(self.run_command("same", "card0")[0], 2)

    def test_two_names_for_one_gpu_agree(self):
        for first, second in (("card0", "card0"),
                              ("card0", "0000:01:00.0"),
                              ("card0", "1002:1111"),
                              ("card0", "0"),
                              ("0000:02:00.0", "nvidia"),
                              ("CARD1", "card1")):
            with self.subTest(first=first, second=second):
                self.assertEqual(self.run_command("same", first, second)[0], 0)

    def test_two_different_gpus_disagree(self):
        for first, second in (("card0", "card1"),
                              ("card1", "card2"),
                              ("amd", "nvidia"),
                              ("0", "2")):
            with self.subTest(first=first, second=second):
                self.assertEqual(self.run_command("same", first, second)[0], 1)

    def test_an_unresolvable_selector_never_agrees(self):
        for first, second in (("card9", "card0"), ("card0", "card9"),
                              ("card9", "card9")):
            with self.subTest(first=first, second=second):
                self.assertEqual(self.run_command("same", first, second)[0], 1)

    def test_the_comparison_prints_nothing_and_speaks_through_its_exit_code(self):
        code, out = self.run_command("same", "card0", "card0")
        self.assertEqual(code, 0)
        self.assertEqual(out, "")


class ConfirmTests(GpuCliTestCase):
    def setUp(self):
        super().setUp()
        self.three_gpu_machine()

    def test_too_few_arguments_is_a_usage_error(self):
        self.assertEqual(self.run_command("confirm")[0], 2)
        self.assertEqual(self.run_command("confirm", "card0")[0], 2)

    def test_a_selector_that_names_no_gpu_is_reported_without_a_dialog(self):
        # With either side unresolved there is nothing to confirm, and the toolkit is never reached.
        for first, second in (("card9", "card0"), ("card0", "card9"),
                              ("auto", "card0"), ("card0", "auto")):
            with self.subTest(first=first, second=second):
                self.assertEqual(
                    self.run_command("confirm", first, second)[0], 2)


class UsageTests(GpuCliTestCase):
    def test_an_unknown_command_prints_usage_and_fails(self):
        for command in ("status", "help", "--help", "set", ""):
            with self.subTest(command=command):
                code, out = self.run_command(command)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertIn("winsteam-gpu list", self.err)

    def test_the_usage_text_lists_every_command_it_accepts(self):
        self.run_command("nonsense")
        for command in ("list", "env", "current", "same", "confirm",
                        "cef-resolve"):
            with self.subTest(command=command):
                self.assertIn(command, self.err)

    def test_the_exit_code_is_always_a_small_integer(self):
        self.three_gpu_machine()
        for args in ((), ("list",), ("current",), ("env",), ("env", "card0"),
                      ("env", "auto"), ("same", "card0", "card1"),
                      ("confirm", "card9", "card0"), ("nonsense",)):
            with self.subTest(args=args):
                code, _ = self.run_command(*args)
                self.assertIsInstance(code, int)
                self.assertIn(code, (0, 1, 2))


class CefResolveTests(GpuCliTestCase):
    """cef-resolve prints winsteam.compat's rendering decision as shell assignments to eval."""

    NAMES = ["WINSTEAM_CEF_FLAG", "WINSTEAM_CEF_ENV", "WINSTEAM_CEF_RESOLVED",
             "WINSTEAM_CEF_DXVK_CONFIG", "WINSTEAM_CEF_CROSS_WHY"]

    def resolve(self, **settings):
        import winsteam.env

        self.env = {"WINSTEAM_CONFIG": str(self.base / "no-config"),
                    "WINSTEAM_TOOL_DIR": str(self.base / "tool"), **settings}
        self.addCleanup(winsteam.env.env.reload)
        winsteam.env.env.reload()
        return self.run_command("cef-resolve")

    def evaluated(self, out):
        """What sh makes of the printed assignments."""
        result = subprocess.run(
            ["sh", "-c", 'eval "$1"; shift; for name; do eval "printf \'%s\\n\' \\"\\$$name\\""; done',
             "_", out, *self.NAMES],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return dict(zip(self.NAMES, result.stdout.split("\n")))

    def test_it_prints_the_five_assignments_and_nothing_else(self):
        code, out = self.resolve(WINSTEAM_CEF_MODE="software")

        self.assertEqual(code, 0)
        self.assertEqual([line.split("=", 1)[0] for line in out.splitlines()],
                         self.NAMES)
        self.assertEqual(self.evaluated(out), {
            "WINSTEAM_CEF_FLAG": "-cef-disable-gpu",
            "WINSTEAM_CEF_ENV": "",
            "WINSTEAM_CEF_RESOLVED": "software (configured)",
            "WINSTEAM_CEF_DXVK_CONFIG": "",
            "WINSTEAM_CEF_CROSS_WHY": ""})

    def test_an_unset_mode_is_software(self):
        code, out = self.resolve()

        self.assertEqual(code, 0)
        self.assertEqual(self.evaluated(out)["WINSTEAM_CEF_RESOLVED"],
                         "software (configured)")

    def test_a_value_reaches_the_shell_as_it_was_written(self):
        from winsteam import compat

        tool = "it's a build; $(echo not run) `echo nor this` \\ \"x\""
        with patch.object(compat, "cef_gpu_usable", return_value=False):
            code, out = self.resolve(WINSTEAM_CEF_MODE="gpu",
                                     WINSTEAM_CEF_GPU="card0",
                                     WINSTEAM_TOOL=tool)

        self.assertEqual(code, 0)
        values = self.evaluated(out)
        self.assertEqual(values["WINSTEAM_CEF_FLAG"], "-cef-disable-gpu")
        self.assertEqual(
            values["WINSTEAM_CEF_RESOLVED"],
            "software (GPU acceleration is configured, but the cross-GPU CEF "
            f"payload is not installed in {tool} and that build cannot do "
            "without it)")

    def test_no_gpu_by_that_name_is_exit_status_1(self):
        from winsteam import compat

        self.three_gpu_machine()
        with patch.object(compat, "cef_gpu_usable", return_value=True):
            code, out = self.resolve(WINSTEAM_CEF_MODE="gpu",
                                     WINSTEAM_CEF_GPU="card9")

        self.assertEqual(code, 1)
        self.assertEqual(self.evaluated(out)["WINSTEAM_CEF_RESOLVED"],
                         "GPU acceleration needs a valid GPU selection")

    def test_an_unknown_mode_is_software_and_says_which(self):
        code, out = self.resolve(WINSTEAM_CEF_MODE="fast")

        self.assertEqual(code, 0)
        self.assertEqual(self.evaluated(out), {
            "WINSTEAM_CEF_FLAG": "-cef-disable-gpu",
            "WINSTEAM_CEF_ENV": "",
            "WINSTEAM_CEF_RESOLVED": "software (invalid mode 'fast')",
            "WINSTEAM_CEF_DXVK_CONFIG": "",
            "WINSTEAM_CEF_CROSS_WHY": ""})

    def test_the_gpu_module_loads_the_rule_only_for_this_verb(self):
        # The other verbs run on every client start, so they must not load winsteam.compat.
        result = subprocess.run(
            [sys.executable, "-B", "-c",
             "import sys, winsteam.gpu\n"
             "print('winsteam.compat' in sys.modules)"],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True, text=True, timeout=60)

        self.assertEqual(result.stdout.strip(), "False", result.stderr)


class CurrentProfileTests(GpuCliTestCase):
    def setUp(self):
        super().setUp()
        self.three_gpu_machine()

    def test_a_native_install_has_no_persistent_override_to_read(self):
        self.assertEqual(self.profile(), "auto")
        self.assertEqual(self.calls, [])

    def test_an_app_id_alone_is_not_enough_to_look_anything_up(self):
        self.env = {"WINSTEAM_FLATPAK_APP": FLATPAK_APP}
        self.assertEqual(self.profile(), "auto")
        self.assertEqual(self.calls, [])

    def test_the_flatpak_flag_alone_reads_the_default_apps_override(self):
        # The application id defaults as it does everywhere else.
        self.env = {"WINSTEAM_FLATPAK": "1"}
        self.flatpak_result = completed(override_output("DRI_PRIME=0000:01:00.0"))
        self.assertEqual(self.profile(), "amd")
        self.assertEqual(self.calls[0][0][-1], FLATPAK_APP)

    def test_a_steam_root_in_the_flatpak_data_is_read_as_flatpak(self):
        # /usr/bin/winsteam-gpu sets only WINSTEAM_HOME, so the backend comes from the Steam root.
        root = (self.base / "home" / ".var/app/com.valvesoftware.Steam"
                / ".local/share/Steam")
        (root / "steamapps").mkdir(parents=True)
        # Flatpak has the Steam app, and its command is there.
        (self.base / "flatpak" / "app" / FLATPAK_APP / "current").mkdir(parents=True)
        (self.base / "bin").mkdir()
        (self.base / "bin" / "flatpak").write_text("#!/bin/sh\n")
        (self.base / "bin" / "flatpak").chmod(0o755)
        self.env = {"WINSTEAM_HOME": str(self.base), "PATH": str(self.base / "bin"),
                    "FLATPAK_USER_DIR": str(self.base / "flatpak"),
                    "FLATPAK_SYSTEM_DIR": str(self.base / "none")}
        self.flatpak_result = completed(override_output("DRI_PRIME=8086:3333"))
        self.assertEqual(self.profile(), "intel")
        self.assertEqual(
            self.calls[0][0],
            ["flatpak", "override", "--user", "--show", FLATPAK_APP])

    def test_the_application_named_in_the_config_file_is_asked_about(self):
        config = self.base / "config"
        config.write_text("WINSTEAM_FLATPAK=1\nWINSTEAM_FLATPAK_APP=org.example.Steam\n")
        self.env = {"WINSTEAM_CONFIG": str(config)}
        self.profile()
        self.assertEqual(self.calls[0][0][-1], "org.example.Steam")

    def flatpak_session(self):
        self.env = {"WINSTEAM_FLATPAK_APP": FLATPAK_APP,
                    "WINSTEAM_FLATPAK": "1"}

    def test_the_user_scoped_override_for_the_app_is_what_gets_read(self):
        self.flatpak_session()
        self.flatpak_result = completed(override_output())
        self.profile()
        command, kwargs = self.calls[0]
        self.assertEqual(
            command,
            ["flatpak", "override", "--user", "--show", FLATPAK_APP])
        self.assertIsInstance(kwargs.get("timeout"), (int, float))

    def test_a_slot_style_override_is_matched_back_to_its_vendor(self):
        self.flatpak_session()
        self.flatpak_result = completed(
            override_output("DRI_PRIME=pci-0000_02_00_0"))
        self.assertEqual(self.profile(), "nvidia")

    def test_a_bare_slot_override_is_matched_too(self):
        self.flatpak_session()
        self.flatpak_result = completed(override_output("DRI_PRIME=0000:01:00.0"))
        self.assertEqual(self.profile(), "amd")

    def test_a_pci_id_override_is_matched_too(self):
        self.flatpak_session()
        self.flatpak_result = completed(override_output("DRI_PRIME=8086:3333"))
        self.assertEqual(self.profile(), "intel")

    def test_an_override_pointing_at_no_installed_gpu_reads_as_unset(self):
        self.flatpak_session()
        for value in ("1", "0", "pci-0000_09_00_0", "dead:beef", ""):
            with self.subTest(value=value):
                self.flatpak_result = completed(
                    override_output("DRI_PRIME=" + value))
                self.assertEqual(self.profile(), "auto")

    def test_an_override_with_no_gpu_selection_reads_as_unset(self):
        self.flatpak_session()
        self.flatpak_result = completed(
            override_output("MANGOHUD=1", "PROTON_LOG=1"))
        self.assertEqual(self.profile(), "auto")

    def test_a_similarly_named_variable_is_not_mistaken_for_the_override(self):
        self.flatpak_session()
        self.flatpak_result = completed(
            override_output("DRI_PRIME_FALLBACK=pci-0000_02_00_0"))
        self.assertEqual(self.profile(), "auto")

    def test_an_empty_report_reads_as_unset(self):
        self.flatpak_session()
        for stdout in ("", "\n", "[Context]\n"):
            with self.subTest(stdout=stdout):
                self.flatpak_result = completed(stdout)
                self.assertEqual(self.profile(), "auto")

    def test_a_failing_or_absent_flatpak_reads_as_unset(self):
        self.flatpak_session()
        for outcome in (FileNotFoundError(2, "No such file or directory"),
                        subprocess.TimeoutExpired("flatpak", 20),
                        completed("", "error: app not installed", 1),
                        PermissionError(13, "Permission denied")):
            with self.subTest(outcome=type(outcome).__name__):
                self.flatpak_result = outcome
                self.assertEqual(self.profile(), "auto")

    def test_the_reported_profile_is_always_a_usable_selector(self):
        self.flatpak_session()
        for value, expected in (("pci-0000_01_00_0", "amd"),
                                ("pci-0000_02_00_0", "nvidia"),
                                ("pci-0000_00_02_0", "intel")):
            with self.subTest(value=value):
                self.flatpak_result = completed(
                    override_output("DRI_PRIME=" + value))
                profile = self.profile()
                self.assertEqual(profile, expected)
                with patch.dict(os.environ, {}, clear=True):
                    self.assertIsNotNone(gpu.resolve(profile))

    def test_the_command_prints_the_profile_and_succeeds(self):
        self.flatpak_session()
        self.flatpak_result = completed(
            override_output("DRI_PRIME=pci-0000_02_00_0"))
        code, out = self.run_command("current")
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "nvidia")

    def test_the_command_succeeds_on_a_native_install_too(self):
        code, out = self.run_command("current")
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "auto")


if __name__ == "__main__":
    unittest.main()
