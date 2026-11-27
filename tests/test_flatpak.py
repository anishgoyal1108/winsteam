import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from winsteam.flatpak import (
    SandboxEnvironment,
    override_paths,
    parse_layer,
    read_metadata,
    sandbox_environment,
)
from winsteam.game_env.validation import (EnvEntry, GameGpu,
                                          validate_environment)


class ParseLayerTests(unittest.TestCase):
    """Flatpak override files are key files, and empty means remove.

    Measured against the installed Steam Flatpak: a host value for a name the
    manifest sets to nothing does not arrive in the sandbox as an empty
    string, it does not arrive at all.
    """

    def test_an_environment_section_is_read_as_assignments(self):
        assigned, cleared = parse_layer(
            "[Environment]\nMANGOHUD=1\nPROTON_LOG=1\n"
        )

        self.assertEqual(assigned, {"MANGOHUD": "1", "PROTON_LOG": "1"})
        self.assertEqual(cleared, set())

    def test_an_empty_value_removes_rather_than_blanks(self):
        assigned, cleared = parse_layer("[Environment]\nMESA_GLSL_CACHE_DIR=\n")

        self.assertEqual(assigned, {})
        self.assertEqual(cleared, {"MESA_GLSL_CACHE_DIR"})

    def test_unset_environment_is_a_semicolon_list(self):
        assigned, cleared = parse_layer(
            "[Context]\nunset-environment=VK_DRIVER_FILES;MESA_VK_DEVICE_SELECT;\n"
        )

        self.assertEqual(assigned, {})
        self.assertEqual(cleared, {"VK_DRIVER_FILES", "MESA_VK_DEVICE_SELECT"})

    def test_unset_wins_over_an_assignment_in_the_same_file(self):
        """Flatseal writes both halves for one removal."""
        assigned, cleared = parse_layer(
            "[Context]\nunset-environment=MANGOHUD_CONFIG;\n"
            "[Environment]\nMANGOHUD_CONFIG=\n"
        )

        self.assertNotIn("MANGOHUD_CONFIG", assigned)
        self.assertIn("MANGOHUD_CONFIG", cleared)

    def test_other_sections_are_left_alone(self):
        assigned, cleared = parse_layer(
            "[Context]\nfilesystems=/home/me/games;\n"
            "[Session Bus Policy]\norg.freedesktop.Flatpak=talk\n"
            "[Environment]\nDRI_PRIME=1\n"
        )

        self.assertEqual(assigned, {"DRI_PRIME": "1"})
        self.assertEqual(cleared, set())

    def test_comments_and_blank_lines_are_ignored(self):
        assigned, _cleared = parse_layer(
            "# a note\n\n[Environment]\n; another\nMANGOHUD=1\n"
        )

        self.assertEqual(assigned, {"MANGOHUD": "1"})


class LayerOrderTests(unittest.TestCase):
    """Later files win, and the manifest is the base every override sits on."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.home = self.root / "home"
        self.system = self.root / "system"

    def _write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def _read(self, metadata=""):
        return sandbox_environment(
            "com.valvesoftware.Steam",
            metadata=metadata, home=self.home, system=self.system,
        )

    def test_nothing_installed_means_nothing_decided(self):
        sandbox = self._read()

        self.assertFalse(sandbox)
        self.assertFalse(sandbox.decides("MANGOHUD"))

    def test_the_paths_are_the_four_flatpak_applies_in_order(self):
        labels = [
            str(path) for _label, path in override_paths(
                "com.valvesoftware.Steam", home=self.home, system=self.system
            )
        ]

        self.assertEqual(len(labels), 4)
        self.assertTrue(labels[0].endswith("overrides/global"))
        self.assertTrue(labels[1].endswith("com.valvesoftware.Steam"))
        self.assertTrue(labels[2].endswith("overrides/global"))
        self.assertTrue(labels[3].endswith("com.valvesoftware.Steam"))
        self.assertIn("home", labels[2])

    def test_the_installations_are_found_the_way_flatpak_finds_them(self):
        # FLATPAK_SYSTEM_DIR and FLATPAK_USER_DIR are flatpak's own, and the
        # user installation otherwise follows XDG_DATA_HOME. Reading fixed
        # paths instead missed the overrides of anyone who had moved either.
        def paths(**environment):
            cleared = {"FLATPAK_SYSTEM_DIR": "", "FLATPAK_USER_DIR": "",
                       "XDG_DATA_HOME": "", "HOME": "/home/someone"}
            with patch.dict(os.environ, {**cleared, **environment}):
                return [str(path) for _label, path in override_paths("an.App")]

        self.assertEqual(paths(), [
            "/var/lib/flatpak/overrides/global",
            "/var/lib/flatpak/overrides/an.App",
            "/home/someone/.local/share/flatpak/overrides/global",
            "/home/someone/.local/share/flatpak/overrides/an.App"])
        self.assertEqual(
            paths(FLATPAK_SYSTEM_DIR="/srv/flatpak")[:2],
            ["/srv/flatpak/overrides/global", "/srv/flatpak/overrides/an.App"])
        self.assertEqual(
            paths(XDG_DATA_HOME="/data")[2:],
            ["/data/flatpak/overrides/global", "/data/flatpak/overrides/an.App"])
        self.assertEqual(
            paths(XDG_DATA_HOME="/data", FLATPAK_USER_DIR="/mine")[2:],
            ["/mine/overrides/global", "/mine/overrides/an.App"])

    def test_an_explicit_home_or_system_wins_over_the_environment(self):
        with patch.dict(os.environ, {"FLATPAK_SYSTEM_DIR": "/srv/flatpak",
                                     "FLATPAK_USER_DIR": "/mine"}):
            listed = [str(path) for _label, path in override_paths(
                "an.App", home=self.home, system=self.system)]

        self.assertTrue(all(path.startswith(str(self.home.parent))
                            for path in listed), listed)

    def test_a_user_override_beats_the_manifest(self):
        self._write(
            "home/.local/share/flatpak/overrides/com.valvesoftware.Steam",
            "[Environment]\nPROTON_LOG=1\n",
        )

        sandbox = self._read(metadata="[Environment]\nPROTON_LOG=0\n")

        self.assertEqual(sandbox.assigned["PROTON_LOG"], "1")
        self.assertIn("your override", sandbox.origin["PROTON_LOG"])

    def test_an_app_override_beats_the_global_one(self):
        self._write("home/.local/share/flatpak/overrides/global",
                    "[Environment]\nMANGOHUD=0\n")
        self._write(
            "home/.local/share/flatpak/overrides/com.valvesoftware.Steam",
            "[Environment]\nMANGOHUD=1\n",
        )

        self.assertEqual(self._read().assigned["MANGOHUD"], "1")

    def test_a_user_override_beats_the_system_one(self):
        self._write("system/overrides/com.valvesoftware.Steam",
                    "[Environment]\nDRI_PRIME=0\n")
        self._write(
            "home/.local/share/flatpak/overrides/com.valvesoftware.Steam",
            "[Environment]\nDRI_PRIME=1\n",
        )

        sandbox = self._read()

        self.assertEqual(sandbox.assigned["DRI_PRIME"], "1")
        self.assertIn("your override", sandbox.origin["DRI_PRIME"])

    def test_a_later_removal_undoes_an_earlier_assignment(self):
        self._write("system/overrides/com.valvesoftware.Steam",
                    "[Environment]\nVK_DRIVER_FILES=/a.json\n")
        self._write(
            "home/.local/share/flatpak/overrides/com.valvesoftware.Steam",
            "[Context]\nunset-environment=VK_DRIVER_FILES;\n",
        )

        sandbox = self._read()

        self.assertNotIn("VK_DRIVER_FILES", sandbox.assigned)
        self.assertIn("VK_DRIVER_FILES", sandbox.cleared)

    def test_a_later_assignment_undoes_an_earlier_removal(self):
        self._write("system/overrides/com.valvesoftware.Steam",
                    "[Context]\nunset-environment=MANGOHUD;\n")
        self._write(
            "home/.local/share/flatpak/overrides/com.valvesoftware.Steam",
            "[Environment]\nMANGOHUD=1\n",
        )

        sandbox = self._read()

        self.assertEqual(sandbox.assigned["MANGOHUD"], "1")
        self.assertNotIn("MANGOHUD", sandbox.cleared)

    def test_an_unreadable_override_is_skipped_not_fatal(self):
        self._write("home/.local/share/flatpak/overrides/global",
                    "[Environment]\nMANGOHUD=1\n")

        sandbox = sandbox_environment(
            "com.valvesoftware.Steam",
            home=self.home, system=Path("/nonexistent-root"),
        )

        self.assertEqual(sandbox.assigned["MANGOHUD"], "1")


class MetadataTests(unittest.TestCase):
    def test_a_failed_flatpak_call_reads_as_no_manifest(self):
        class Result:
            returncode = 1
            stdout = "nonsense"

        self.assertEqual(read_metadata(run=lambda *a, **k: Result()), "")

    def test_a_missing_flatpak_binary_reads_as_no_manifest(self):
        def missing(*_args, **_kwargs):
            raise OSError(2, "No such file or directory")

        self.assertEqual(read_metadata(run=missing), "")


class SandboxWarningTests(unittest.TestCase):
    """The sandbox decides after WinSteam does, so the editor has to say so.

    winsteam-game.sh exports on the host and lets flatpak run carry the value
    across. Anything the sandbox assigns or unsets replaces that silently, and
    nothing in the editor would otherwise show it.
    """

    def _check(self, text, sandbox):
        from winsteam.game_env.validation import parse_environment

        return validate_environment(
            parse_environment(text, "game").entries, "dxvk", "nvidia",
            sandbox=sandbox,
        )

    def _marks(self, issues):
        return {(issue.category, issue.entry.key) for issue in issues}

    def test_no_sandbox_means_no_sandbox_findings(self):
        self.assertEqual(self._check("PROTON_LOG=0", None), [])
        self.assertEqual(self._check("PROTON_LOG=0", SandboxEnvironment()), [])

    def test_an_overridden_value_names_the_value_that_wins(self):
        sandbox = SandboxEnvironment(
            {"PROTON_LOG": "1"}, frozenset(), {"PROTON_LOG": "your override"},
            {"PROTON_LOG": "/home/me/overrides/steam"},
        )

        issues = self._check("PROTON_LOG=0", sandbox)

        self.assertEqual(
            self._marks(issues),
            {("Overridden by the Flatpak sandbox", "PROTON_LOG")},
        )
        reason = issues[0].reason
        self.assertIn("PROTON_LOG=1", reason)
        self.assertIn("Flatseal", reason)

    def test_a_value_the_sandbox_already_agrees_with_is_not_a_finding(self):
        sandbox = SandboxEnvironment({"PROTON_LOG": "1"}, frozenset(), {})

        self.assertEqual(self._check("PROTON_LOG=1", sandbox), [])

    def test_a_removed_value_says_the_game_starts_without_it(self):
        sandbox = SandboxEnvironment(
            {}, frozenset({"DXVK_HUD"}), {"DXVK_HUD": "your override"}
        )

        issues = self._check("DXVK_HUD=1", sandbox)

        self.assertEqual(
            self._marks(issues),
            {("Removed by the Flatpak sandbox", "DXVK_HUD")},
        )

    def test_a_variable_nobody_here_set_is_still_reported(self):
        """MANGOHUD=1 on every game reads as WinSteam doing it."""
        sandbox = SandboxEnvironment(
            {"MANGOHUD": "1"}, frozenset(), {"MANGOHUD": "your override"}
        )

        issues = self._check("", sandbox)

        self.assertEqual(
            self._marks(issues),
            {("Forced by the Flatpak sandbox", "MANGOHUD")},
        )
        self.assertEqual(issues[0].entry.source, "sandbox")

    def test_a_variable_winsteam_does_not_know_is_left_alone(self):
        """PATH and XDG_DATA_DIRS are the sandbox's business, not a warning."""
        sandbox = SandboxEnvironment(
            {"PATH": "/app/bin", "XDG_DATA_DIRS": "/app/share"}, frozenset(), {}
        )

        self.assertEqual(self._check("", sandbox), [])

    def test_a_forced_variable_is_reported_once_not_twice(self):
        sandbox = SandboxEnvironment({"MANGOHUD": "1"}, frozenset(), {})

        issues = self._check("MANGOHUD=1", sandbox)

        self.assertEqual(issues, [])

    def test_a_group_carries_one_reason_however_many_variables(self):
        """The panel prints every reason a group has, one after another.

        A paragraph per variable pushed the later ones off the bottom of the
        details box: seven findings reported, three of them readable.
        """
        names = ["MANGOHUD", "PROTON_LOG", "PROTON_ENABLE_WAYLAND", "WINEESYNC"]
        sandbox = SandboxEnvironment(
            {name: "1" for name in names}, frozenset(),
            {name: "your override" for name in names},
        )

        issues = [i for i in self._check("", sandbox) if "Flatpak" in i.category]

        self.assertEqual(len(issues), len(names))
        self.assertEqual(len({issue.reason for issue in issues}), 1)

    def test_the_advice_never_suggests_unset_env(self):
        """It is not an undo. It is a stronger override.

        --unset-env adds the name to unset-environment, so a variable the
        sandbox merely forced becomes one the sandbox erases, and WinSteam can
        no longer set it at all. Suggesting it turned three forced variables on
        this machine into six erased ones.
        """
        names = ["MANGOHUD", "PROTON_LOG", "WINEESYNC"]
        sandbox = SandboxEnvironment(
            {name: "1" for name in names}, frozenset(),
            {name: "your override" for name in names},
            {name: "/home/me/overrides/steam" for name in names},
        )

        for issues in (
            self._check("", sandbox),
            self._check("MANGOHUD=0", sandbox),
        ):
            for issue in issues:
                with self.subTest(key=issue.entry.key):
                    self.assertNotIn("--unset-env", issue.reason)
                    self.assertNotIn("flatpak override", issue.reason)

    def test_the_advice_names_the_file_that_can_be_edited(self):
        sandbox = SandboxEnvironment(
            {"MANGOHUD": "1"}, frozenset(), {"MANGOHUD": "your override"},
            {"MANGOHUD": "/home/me/overrides/steam"},
        )

        reason = self._check("", sandbox)[0].reason

        self.assertIn("/home/me/overrides/steam", reason)
        self.assertIn("Flatseal", reason)

    def test_a_manifest_entry_is_not_pointed_at_a_file_to_edit(self):
        """The app's own manifest has no override file behind it."""
        sandbox = SandboxEnvironment(
            {"MANGOHUD": "1"}, frozenset(),
            {"MANGOHUD": "the Steam Flatpak's own manifest"}, {"MANGOHUD": ""},
        )

        reason = self._check("", sandbox)[0].reason

        self.assertIn("cannot", reason)
        self.assertNotIn("Flatseal", reason)

    def test_mixed_origins_do_not_claim_one_file(self):
        sandbox = SandboxEnvironment(
            {"MANGOHUD": "1", "PROTON_LOG": "1"}, frozenset(),
            {"MANGOHUD": "your override for X",
             "PROTON_LOG": "the system-wide override"},
        )

        reason = self._check("", sandbox)[0].reason

        self.assertIn("your Flatpak overrides", reason)

    def test_a_sandbox_entry_is_not_labelled_as_a_game_setting(self):
        """It came from neither the game nor global settings."""
        from winsteam.game_env.issues import group_environment_issues
        from winsteam.game_env.ui import _environment_entry_label

        sandbox = SandboxEnvironment({"MANGOHUD": "1"}, frozenset(), {})
        groups = group_environment_issues(self._check("", sandbox))

        self.assertIn("(Flatpak)", _environment_entry_label(groups[0]))


class ManagedVariableBlindSpotTests(unittest.TestCase):
    """The variables WinSteam sets for itself, not through the editor.

    The first three checks compare the sandbox against what is in the editor,
    so they can only see a name the user typed. MANGOHUD and PROTON_LOG were
    caught because they were in global settings; MESA_VK_DEVICE_SELECT and
    VK_DRIVER_FILES come from the GPU profile, never appear in that list, and
    were erased in silence.
    """

    GPU = ("MESA_VK_DEVICE_SELECT", "VK_DRIVER_FILES")

    def _check(self, text, sandbox):
        from winsteam.game_env.validation import parse_environment

        return validate_environment(
            parse_environment(text, "game").entries, "dxvk", "nvidia",
            sandbox=sandbox,
        )

    def _cleared(self, names):
        return SandboxEnvironment(
            {}, frozenset(names),
            {name: "your override" for name in names},
            {name: "/home/me/overrides/steam" for name in names},
        )

    def test_a_cleared_gpu_variable_is_reported_without_being_in_the_editor(self):
        issues = self._check("", self._cleared(self.GPU))

        self.assertEqual(
            {issue.entry.key for issue in issues}, set(self.GPU)
        )
        self.assertEqual(
            {issue.category for issue in issues},
            {"Removed by the Flatpak sandbox"},
        )

    def test_that_finding_says_the_gpu_profile_is_what_stops_working(self):
        reason = self._check("", self._cleared(self.GPU))[0].reason

        self.assertIn("GPU profile", reason)
        self.assertIn("game GPU is not applied", reason)

    def test_a_forced_gpu_variable_says_the_sandbox_picks_the_gpu(self):
        sandbox = SandboxEnvironment(
            {"DRI_PRIME": "10de:2b85"}, frozenset(),
            {"DRI_PRIME": "your override"},
            {"DRI_PRIME": "/home/me/overrides/steam"},
        )

        issues = self._check("", sandbox)

        self.assertEqual(
            [issue.category for issue in issues],
            ["Overridden by the Flatpak sandbox"],
        )
        self.assertIn("GPU profile", issues[0].reason)

    def test_a_gpu_variable_is_not_reported_twice(self):
        """It must not land in the plain forced bucket as well."""
        sandbox = SandboxEnvironment(
            {"DRI_PRIME": "1", "MANGOHUD": "1"}, frozenset(),
            {}, {"DRI_PRIME": "/f", "MANGOHUD": "/f"},
        )

        issues = self._check("", sandbox)

        for key in ("DRI_PRIME", "MANGOHUD"):
            with self.subTest(key=key):
                self.assertEqual(
                    len([i for i in issues if i.entry.key == key]), 1
                )

    def test_a_name_the_user_did_set_keeps_the_editor_wording(self):
        """Already covered by the first checks, so it must not double up."""
        issues = self._check(
            "MESA_VK_DEVICE_SELECT=x", self._cleared(self.GPU)
        )
        removed = [
            i for i in issues if i.category == "Removed by the Flatpak sandbox"
        ]

        self.assertEqual(len(removed), 2)
        self.assertEqual(
            len({i.reason for i in removed}), 2,
            "the typed one and the profile one are different problems",
        )

    def test_a_stock_manifest_default_is_not_turned_into_noise(self):
        """MESA_GLSL_CACHE_DIR is cleared by the Steam Flatpak on every machine.

        It only matters alongside PROTON_LOCAL_SHADER_CACHE, and warning about
        it on every install would bury the findings that need acting on.
        """
        sandbox = SandboxEnvironment(
            {}, frozenset({"MESA_GLSL_CACHE_DIR"}),
            {"MESA_GLSL_CACHE_DIR": "the Steam Flatpak's own manifest"},
            {"MESA_GLSL_CACHE_DIR": ""},
        )

        self.assertEqual(self._check("", sandbox), [])



class GameGpuToldTests(unittest.TestCase):
    """Told which GPU the game uses, the check reports the overrides that
    beat that choice and not the ones that agree with it.

    Untold, it reported every GPU variable in the overrides. A game set to
    the card the overrides pin then raised "Environment settings need
    attention" at every Play, for five pins that named its own card and two
    cleared names WinSteam exports for no card (2026-11-27).
    """

    PINS = {
        "DRI_PRIME": "10de:2222",
        "__NV_PRIME_RENDER_OFFLOAD": "1",
        "__GLX_VENDOR_LIBRARY_NAME": "nvidia",
        "__VK_LAYER_NV_optimus": "NVIDIA_only",
        "VK_LOADER_DRIVERS_DISABLE": "*radeon*,*lvp*",
    }
    CLEARED = ("MESA_VK_DEVICE_SELECT", "VK_DRIVER_FILES")
    NVIDIA_EXPORTS = {
        "__NV_PRIME_RENDER_OFFLOAD": "1",
        "__GLX_VENDOR_LIBRARY_NAME": "nvidia",
        "__VK_LAYER_NV_optimus": "NVIDIA_only",
        "VK_ICD_FILENAMES": "/icd/nvidia_icd.json",
    }

    def sandbox(self, assigned=None, cleared=()):
        names = list(assigned or {}) + list(cleared)
        return SandboxEnvironment(
            dict(assigned or {}), frozenset(cleared),
            {name: "your override" for name in names},
            {name: "/home/me/overrides/steam" for name in names},
        )

    def _check(self, sandbox, game_gpu, text=""):
        from winsteam.game_env.validation import parse_environment

        return validate_environment(
            parse_environment(text, "game").entries, "dxvk", "nvidia",
            sandbox=sandbox, game_gpu=game_gpu,
        )

    def _marks(self, issues):
        return {(issue.category, issue.entry.key) for issue in issues}

    def test_overrides_that_pin_the_games_own_card_are_not_findings(self):
        game_gpu = GameGpu(self.NVIDIA_EXPORTS, lambda key, value: True)

        issues = self._check(self.sandbox(self.PINS, self.CLEARED), game_gpu)

        self.assertEqual(issues, [])

    def test_overrides_that_pin_another_card_are_all_named(self):
        game_gpu = GameGpu({"DRI_PRIME": "pci-0000_0b_00_0"},
                           lambda key, value: False)

        issues = self._check(self.sandbox(self.PINS, self.CLEARED), game_gpu)

        self.assertEqual(self._marks(issues), {
            ("Overridden by the Flatpak sandbox", key) for key in self.PINS})
        for key, value in self.PINS.items():
            with self.subTest(key=key):
                self.assertIn(f"{key}={value}", issues[0].reason)

    def test_only_a_pin_that_steers_elsewhere_is_named(self):
        asked = []

        def agrees(key, value):
            asked.append((key, value))
            return key != "DRI_PRIME"

        issues = self._check(self.sandbox(self.PINS),
                             GameGpu(self.NVIDIA_EXPORTS, agrees))

        self.assertEqual(
            self._marks(issues),
            {("Overridden by the Flatpak sandbox", "DRI_PRIME")})
        # It is asked about the value the sandbox sets, for every pin.
        self.assertEqual(sorted(asked), sorted(self.PINS.items()))
        self.assertNotIn("__NV_PRIME_RENDER_OFFLOAD", issues[0].reason)

    def test_a_cleared_name_winsteam_exports_for_that_card_is_a_finding(self):
        sandbox = self.sandbox(
            cleared=("VK_ICD_FILENAMES", "MESA_VK_DEVICE_SELECT"))

        issues = self._check(
            sandbox, GameGpu(self.NVIDIA_EXPORTS, lambda key, value: True))

        self.assertEqual(
            self._marks(issues),
            {("Removed by the Flatpak sandbox", "VK_ICD_FILENAMES")})
        self.assertNotIn("MESA_VK_DEVICE_SELECT", issues[0].reason)

    def test_a_check_that_is_not_told_the_gpu_reports_every_gpu_override(self):
        issues = self._check(self.sandbox(self.PINS, self.CLEARED), None)

        self.assertEqual(
            {issue.entry.key for issue in issues},
            set(self.PINS) | set(self.CLEARED))

    def test_a_profile_nothing_was_filled_into_agrees_with_no_pin(self):
        issues = self._check(self.sandbox(self.PINS, self.CLEARED), GameGpu())

        self.assertEqual(self._marks(issues), {
            ("Overridden by the Flatpak sandbox", key) for key in self.PINS})

    def test_with_a_profile_script_the_gpu_overrides_are_no_finding(self):
        """The script rewrites the GPU variables of the overrides for
        each game at launch. Every pin here steers elsewhere and every name
        is one WinSteam exports, so only the flag can silence them; a
        variable that is not the GPU's is still reported."""
        assigned = dict(self.PINS, MANGOHUD="1")
        game_gpu = GameGpu({key: "x" for key in self.CLEARED},
                           lambda key, value: False, scripted=True)

        issues = self._check(self.sandbox(assigned, self.CLEARED), game_gpu)

        self.assertEqual({issue.entry.key for issue in issues}, {"MANGOHUD"})

    def test_without_the_script_the_same_overrides_are_findings(self):
        assigned = dict(self.PINS, MANGOHUD="1")
        game_gpu = GameGpu({key: "x" for key in self.CLEARED},
                           lambda key, value: False)

        issues = self._check(self.sandbox(assigned, self.CLEARED), game_gpu)

        self.assertEqual({issue.entry.key for issue in issues},
                         set(self.PINS) | set(self.CLEARED) | {"MANGOHUD"})

    def test_the_nvidia_layer_switch_is_known_by_the_name_the_driver_reads(self):
        """It was catalogued in capitals, which no driver reads and no
        override file holds, so the pin was never listed."""
        sandbox = self.sandbox({"__VK_LAYER_NV_optimus": "NVIDIA_only"})

        issues = self._check(sandbox, None)

        self.assertEqual(
            self._marks(issues),
            {("Overridden by the Flatpak sandbox", "__VK_LAYER_NV_optimus")})
        self.assertIn("GPU profile", issues[0].reason)

    def test_a_name_typed_into_the_editor_is_reported_whatever_agrees(self):
        issues = self._check(
            self.sandbox(self.PINS),
            GameGpu(self.NVIDIA_EXPORTS, lambda key, value: True),
            "DRI_PRIME=1")

        self.assertIn(("Overridden by the Flatpak sandbox", "DRI_PRIME"),
                      self._marks(issues))
