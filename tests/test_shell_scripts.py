"""Executable tests for the shell spine, run against a throwaway HOME."""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCHSET = json.loads(
    (ROOT / "patches" / "compat-index.json").read_text())["patchset"]


def run_setup(*args, home):
    environment = dict(os.environ)
    environment.update({
        "HOME": str(home),
        "WINSTEAM_HOME": str(ROOT),
        "WINSTEAM_STATE": str(home / "state"),
        "WINSTEAM_LOG_DIR": str(home / "logs"),
        "WINSTEAM_STEAM_ROOT": str(home / "steam"),
        "WINSTEAM_PREFIX_ROOT": str(home / "prefix"),
    })
    return subprocess.run(
        ["sh", str(ROOT / "winsteam-setup.sh"), *args],
        capture_output=True, text=True, env=environment, timeout=30)


class SetupArgumentParsingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        (self.home / "state").mkdir()
        (self.home / "logs").mkdir()

    def test_an_unknown_option_is_refused_with_the_option_menu(self):
        # A typo used to fall through and run every stage with defaults.
        result = run_setup("run", "--bogus-option", home=self.home)

        self.assertEqual(result.returncode, 2)
        self.assertIn("unknown option: --bogus-option", result.stderr)
        self.assertIn("--[no-]tool", result.stderr)

    def test_the_flags_the_wizard_generates_are_all_accepted(self):
        # The wizard builds its command line from these exact spellings; any
        # of them being refused breaks the guided install.
        flags = [
            "--no-tool", "--no-patches", "--no-prefix", "--no-client",
            "--no-library", "--no-graphics", "--no-desktop",
            "--migrate-launchopts", "--migrate-saves",
            "--migrate-controllers", "--migrate-nonsteam",
            "--migrate-from=/nonexistent", "--tool-tag=some-tag",
            "--beta", "--no-beta", "--shortcuts", "--no-shortcuts",
            "--replace-entries", "--no-replace-entries",
            "--mime", "--no-mime",
        ]
        for flag in flags:
            with self.subTest(flag=flag):
                result = run_setup("verify", flag, home=self.home)
                self.assertNotIn("unknown option", result.stderr)
                self.assertNotEqual(result.returncode, 2, result.stderr)


class SetupToolDirTests(unittest.TestCase):
    """--tool-tag has to repoint the tool directory, not just the download.

    winsteam-env.sh resolves WINSTEAM_TOOL_DIR before the arguments are parsed,
    from the configured build or the newest one on disk. Setup used to keep
    that stale directory for the rest of the run, so an install of a different
    release landed in the requested directory while the patch step ran against
    the previously selected one -- and the version-pinned Wine patch refused it
    with "supports <tag>, not <other tag>" on every single first-time setup.
    """

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        (self.home / "state").mkdir()
        (self.home / "logs").mkdir()
        self.compat = self.home / "steam" / "compatibilitytools.d"
        for tag in ("wanted-tag", "stale-tag"):
            (self.compat / tag).mkdir(parents=True)
        # Only the requested build is a real tool, so "compat tool installed"
        # answers which directory the run settled on.
        (self.compat / "wanted-tag" / "proton").write_text("#!/bin/sh\n")

    def _verify(self, *args):
        environment = dict(os.environ)
        environment.update({
            "HOME": str(self.home),
            "WINSTEAM_HOME": str(ROOT),
            "WINSTEAM_STATE": str(self.home / "state"),
            "WINSTEAM_LOG_DIR": str(self.home / "logs"),
            "WINSTEAM_STEAM_ROOT": str(self.home / "steam"),
            "WINSTEAM_PREFIX_ROOT": str(self.home / "prefix"),
            # The stale selection the bug used to keep hold of.
            "WINSTEAM_TOOL": "stale-tag",
        })
        return subprocess.run(
            ["sh", str(ROOT / "winsteam-setup.sh"), "verify", *args],
            capture_output=True, text=True, env=environment, timeout=60)

    def test_a_requested_tag_overrides_the_previously_selected_build(self):
        result = self._verify("--tool-tag=wanted-tag")

        self.assertRegex(result.stdout, r"compat tool installed\s+OK")

    def test_without_a_requested_tag_the_selected_build_is_left_alone(self):
        result = self._verify()

        self.assertRegex(result.stdout, r"compat tool installed\s+MISSING")


class UpdaterCompatibilityTests(unittest.TestCase):
    """Only whitelisted builds install; everything else is refused up front.

    The verdict itself is still the patch step's, which measures the tree it
    extracted; the whitelist only saves the download when that answer was
    already recorded -- or not recorded at all, which under the whitelist
    model is equally a refusal: an unmeasured release is not shipped.
    """

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        for name in ("state", "logs", "cache"):
            (self.home / name).mkdir()

    def _update(self, tag, **extra):
        environment = dict(os.environ)
        environment.update({
            "HOME": str(self.home),
            "WINSTEAM_HOME": str(ROOT),
            "WINSTEAM_STATE": str(self.home / "state"),
            "WINSTEAM_LOG_DIR": str(self.home / "logs"),
            "WINSTEAM_CACHE": str(self.home / "cache"),
            "WINSTEAM_STEAM_ROOT": str(self.home / "steam"),
            "WINSTEAM_PREFIX_ROOT": str(self.home / "prefix"),
            # An empty directory for a release feed: the tests that get past
            # the guard used to ask GitHub itself for their made-up tags.
            "WINSTEAM_GITHUB_API": f"file://{self.home / 'feed'}",
            "WINSTEAM_GITHUB": f"file://{self.home / 'feed'}",
            # An address with nothing behind it: the copy in the cache is
            # read (it is not with the fetch turned off), and nothing
            # replaces it.
            "WINSTEAM_COMPAT_INDEX_URL": f"file://{self.home / 'feed' / 'index'}",
        })
        environment.update(extra)
        return subprocess.run(
            ["sh", str(ROOT / "winsteam-update.sh"), "update", tag],
            capture_output=True, text=True, env=environment, timeout=60)

    def _record(self, tag, status):
        """An index in the cache, which is the copy the updater reads first.

        Made-up tags on purpose: a real one would send the updater to GitHub
        for the asset, and a *supported* real one would send it on to download
        320 MB. What is under test is the guard, not the release list.
        """
        index = self.home / "cache" / "compat-index.json"
        index.write_text(json.dumps({
            "schema": 1, "patchset": PATCHSET,
            "builds": {tag: {"status": status, "fingerprint": "0" * 64}},
        }))

    def test_a_build_recorded_as_unpatchable_is_refused_without_a_download(self):
        self._record("made-up-unpatchable-tag", "incompatible")

        result = self._update("made-up-unpatchable-tag")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("measured incompatible", result.stderr)
        # Refused before the release is even looked up, so this works offline.
        self.assertNotIn("downloading", result.stdout)

    def test_the_refusal_repeats_what_was_measured(self):
        # "Incompatible" used to mean one thing (the Wine ABI). It now means a
        # required patch does not fit, and the index says which one.
        index = self.home / "cache" / "compat-index.json"
        index.write_text(json.dumps({
            "schema": 1, "patchset": PATCHSET,
            "builds": {"made-up-unpatchable-tag": {
                "status": "incompatible", "fingerprint": "0" * 64,
                "reason": "its D7VK is aaaaaaaaaa, and the overlay payload "
                          "was built from bbbbbbbbbb"}},
        }))

        result = self._update("made-up-unpatchable-tag")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("its D7VK is aaaaaaaaaa", result.stderr)

    def test_the_refusal_names_the_switch_that_overrides_it(self):
        self._record("made-up-unpatchable-tag", "incompatible")

        result = self._update("made-up-unpatchable-tag")

        self.assertIn("WINSTEAM_IGNORE_COMPAT_INDEX=1", result.stderr)

    def test_the_override_gets_past_the_recorded_verdict(self):
        # It cannot install anything the patch step would reject -- that step
        # measures the tree itself -- it only agrees to spend the bandwidth.
        # Getting as far as the (nonexistent) release is the whole assertion.
        self._record("made-up-unpatchable-tag", "incompatible")

        result = self._update("made-up-unpatchable-tag",
                              WINSTEAM_IGNORE_COMPAT_INDEX="1")

        self.assertNotIn("measured incompatible", result.stderr)
        self.assertIn("no asset", result.stderr)

    def test_a_whitelisted_build_is_not_stopped(self):
        self._record("made-up-compatible-tag", "supported")

        result = self._update("made-up-compatible-tag")

        self.assertNotIn("refusing", result.stderr)
        self.assertIn("no asset", result.stderr)

    def test_a_build_nobody_has_measured_is_refused_as_unwhitelisted(self):
        # The whitelist model ships only measured builds. An unmeasured
        # release is not an error in the index, but it is not installable
        # either -- the refusal points at the process that whitelists it.
        result = self._update("made-up-unmeasured-tag")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not on the whitelist", result.stderr)
        self.assertIn("whitelist-wineland", result.stderr)

    def test_the_override_also_gets_past_an_unmeasured_refusal(self):
        result = self._update("made-up-unmeasured-tag",
                              WINSTEAM_IGNORE_COMPAT_INDEX="1")

        self.assertNotIn("not on the whitelist", result.stderr)
        self.assertIn("no asset", result.stderr)

    def _whitelist(self, entries):
        """entries: {tag: epoch}, all supported."""
        index = self.home / "cache" / "compat-index.json"
        index.write_text(json.dumps({
            "schema": 1, "patchset": PATCHSET,
            "builds": {tag: {"status": "supported", "epoch": epoch,
                             "fingerprint": "0" * 64}
                       for tag, epoch in entries.items()},
        }))

    def _list(self, *args):
        environment = dict(os.environ)
        environment.update({
            "HOME": str(self.home),
            "WINSTEAM_HOME": str(ROOT),
            "WINSTEAM_STATE": str(self.home / "state"),
            "WINSTEAM_LOG_DIR": str(self.home / "logs"),
            "WINSTEAM_CACHE": str(self.home / "cache"),
            "WINSTEAM_STEAM_ROOT": str(self.home / "steam"),
            "WINSTEAM_PREFIX_ROOT": str(self.home / "prefix"),
            "WINSTEAM_COMPAT_INDEX_URL": f"file://{self.home / 'feed' / 'index'}",
        })
        return subprocess.run(
            ["sh", str(ROOT / "winsteam-update.sh"), "list", *args],
            capture_output=True, text=True, env=environment, timeout=60)

    def test_the_list_is_the_whitelist_ordered_by_build_epoch(self):
        # Tags do not sort chronologically -- upstream's ".beta10" predates
        # its ".1" -- so the order has to come from the recorded epochs.
        # The cache index wins over the shipped one per tag, but the shipped
        # copy's own (real) entries still merge in, so assert on order of the
        # made-up tags rather than on the exact list.
        self._whitelist({"made-up-older-tag": 100, "made-up-newer-tag": 200})

        result = self._list("--plain")

        self.assertEqual(result.returncode, 0)
        tags = result.stdout.split()
        self.assertLess(tags.index("made-up-newer-tag"),
                        tags.index("made-up-older-tag"))


class WinelandPatchTagTests(unittest.TestCase):
    """The tag files the shell half reads must be where it looks for them. A
    stray ../ once sent the cross-GPU CEF patch to a nonexistent repo-root
    copy, so the check reported the tag missing and refused every launch."""

    def test_no_file_names_a_build_for_setup_to_default_to(self):
        # patches/supported-tag did, until 2026-11-26: setup then moved every
        # install that used another whitelisted build back onto it. What a
        # fresh install gets is the newest build on the whitelist.
        self.assertFalse((ROOT / "patches" / "supported-tag").exists())
        self.assertNotIn("supported-tag", "\n".join(
            line for line in (ROOT / "winsteam-setup.sh").read_text().splitlines()
            if not line.lstrip().startswith("#")))

    def test_the_cef_payload_records_the_build_it_was_made_for(self):
        tag = ROOT / "patches" / "data" / "wine-cross-gpu-cef" / "built-against"
        self.assertTrue(tag.is_file(), f"{tag} is missing")
        self.assertTrue(tag.read_text().strip())

    def test_the_patch_check_does_not_report_its_tag_file_missing(self):
        # Run the real check against an empty tool dir. It fails later (the
        # tree cannot be measured), but must get past reading the tag.
        with tempfile.TemporaryDirectory() as tool:
            result = subprocess.run(
                ["sh", str(ROOT / "patches" / "30-wine-cross-gpu-cef.sh"),
                 "check", tool],
                capture_output=True, text=True, timeout=20)
        self.assertNotIn("built-against is missing", result.stderr)


def _shell_environment(home, **extra):
    environment = dict(os.environ)
    for name in [key for key in environment if key.startswith("WINSTEAM_")]:
        del environment[name]
    environment.update({
        "HOME": str(home),
        "WINSTEAM_HOME": str(ROOT),
        "WINSTEAM_CONFIG": str(Path(home) / "config"),
        "WINSTEAM_STATE": str(Path(home) / "state"),
        "WINSTEAM_STEAM_ROOT": str(Path(home) / "steam"),
    })
    environment.update(extra)
    return environment


# What patches/10-proton-native-steam.sh leaves in a proton script.
PATCHED_PROTON = 'log("PROTON_NATIVE_STEAM: bypassing builtin steam.exe stub")\n'
# Stock proton-salkim: it ships PROTON_NATIVE_STEAM itself, unpatched.
STOCK_SALKIM_PROTON = (
    'if os.environ.get("PROTON_NATIVE_STEAM", "0") == "1":\n'
    '    self.dlloverrides.pop("steam.exe", None)\n'
    '    self.env["PROTON_DISABLE_LSTEAMCLIENT"] = "1"\n')


class ToolAutoDetectTests(unittest.TestCase):
    """With no WINSTEAM_TOOL configured, winsteam-env.sh picks the build that
    carries the module-10 marker. Keying on the PROTON_NATIVE_STEAM string
    stopped working the day upstream shipped that variable: every stock
    build matched, and a stock build cannot run the Windows client."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.tools = self.home / "steam" / "compatibilitytools.d"
        self.tools.mkdir(parents=True)

    def _tool(self, name, proton, mtime):
        tool = self.tools / name
        tool.mkdir()
        (tool / "proton").write_text(proton)
        os.utime(tool, (mtime, mtime))

    def _resolved(self):
        result = subprocess.run(
            ["sh", "-c",
             f". {ROOT / 'winsteam-env.sh'} && printf '%s' \"$WINSTEAM_TOOL\""],
            capture_output=True, text=True, timeout=30,
            env=_shell_environment(self.home))
        return result.stdout

    def test_a_patched_build_wins_over_a_newer_stock_salkim_build(self):
        self._tool("patched-older", PATCHED_PROTON, 1_700_000_000)
        self._tool("stock-newer", STOCK_SALKIM_PROTON, 1_800_000_000)

        self.assertEqual(self._resolved(), "patched-older")

    def test_with_nothing_patched_the_newest_build_is_still_named(self):
        # So the tooling can report what is wrong with it, rather than point
        # at a directory that does not exist.
        self._tool("stock-older", STOCK_SALKIM_PROTON, 1_700_000_000)
        self._tool("stock-newer", STOCK_SALKIM_PROTON, 1_800_000_000)

        self.assertEqual(self._resolved(), "stock-newer")

    def test_the_default_repository_is_proton_salkim(self):
        result = subprocess.run(
            ["sh", "-c",
             f". {ROOT / 'winsteam-env.sh'} && printf '%s' \"$WINSTEAM_REPO\""],
            capture_output=True, text=True, timeout=30,
            env=_shell_environment(self.home))

        self.assertEqual(result.stdout, "nanomatters/proton-salkim")


class CefResolutionTests(unittest.TestCase):
    """GPU acceleration of the client UI needs a build that presents across
    GPUs: the cross-GPU CEF payload installed in it, or a winewayland that
    does it unaided. Where neither holds the resolver falls back to software
    and says why, instead of refusing to launch or pretending."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.tool = self.home / "steam" / "compatibilitytools.d" / "a-build"
        self.libraries = self.tool / "files" / "lib" / "wine" / "x86_64-unix"
        self.libraries.mkdir(parents=True)
        (self.tool / "proton").write_text(PATCHED_PROTON)
        for name in ("win32u.so", "winewayland.so"):
            (self.libraries / name).write_bytes(b"this build's own " + name.encode())

        # The scripts ask winsteam_gpu.py about this machine's GPUs and its
        # compositor. A home that is the real one except for that tool keeps
        # these tests from depending on the machine they run on.
        self.winsteam_home = self.home / "winsteam-home"
        self.winsteam_home.mkdir()
        for entry in ROOT.iterdir():
            if entry.name == "winsteam_gpu.py":
                continue
            if entry.suffix in (".sh", ".py") or entry.name in (
                    "patches", "winsteam", "VERSION"):
                (self.winsteam_home / entry.name).symlink_to(entry)
        # The real GPU command line on stand-in hardware: what the desktop
        # is shown on (STAND_IN_DRIVES_DISPLAY: 0 this GPU, 1 another, 3
        # cannot be told), whether Steam's Flatpak overrides pin rendering
        # elsewhere (STAND_IN_PINNED_ELSEWHERE=0), and every GPU but
        # "no-such-gpu" existing. STAND_IN_BROKEN=1 makes it fail outright.
        stand_in = self.winsteam_home / "winsteam_gpu.py"
        stand_in.write_text(
            "#!/usr/bin/env python3\n"
            "import os, sys\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "if os.environ.get('STAND_IN_BROKEN') == '1':\n"
            "    raise RuntimeError('a broken install')\n"
            "from winsteam import gpu\n"
            "drives = os.environ.get('STAND_IN_DRIVES_DISPLAY', '0')\n"
            "pinned = os.environ.get('STAND_IN_PINNED_ELSEWHERE', '1') == '0'\n"
            "known = lambda selector: selector not in ('', 'no-such-gpu')\n"
            "gpu.drives_display = lambda selector: (\n"
            "    None if drives == '3' else drives == '0')\n"
            "gpu.pinned_elsewhere = lambda selector: pinned\n"
            "gpu.resolve = lambda selector: object() if known(selector) else None\n"
            "gpu.env_for = lambda selector: (\n"
            "    {'STAND_IN_GPU': selector} if known(selector) else {})\n"
            "sys.exit(gpu.main(sys.argv))\n")
        stand_in.chmod(0o755)

    def _environment(self, **extra):
        return _shell_environment(self.home, WINSTEAM_TOOL="a-build",
                                  WINSTEAM_HOME=str(self.winsteam_home),
                                  **extra)

    def _install_payload(self):
        payload = ROOT / "patches" / "data" / "wine-cross-gpu-cef"
        for name in ("win32u.so", "winewayland.so"):
            (self.libraries / name).write_bytes((payload / name).read_bytes())

    def _resolve(self, **extra):
        result = subprocess.run(
            ["sh", str(ROOT / "winsteam-cef.sh")],
            capture_output=True, text=True, timeout=30,
            env=self._environment(**extra))
        return dict(line.split(":", 1) for line in result.stdout.splitlines()
                    if ":" in line)

    def test_the_shell_keeps_no_copy_of_the_rule(self):
        # winsteam/compat.py decides (cef_resolve); the scripts ask it once
        # through winsteam_cef_resolve and keep nothing of their own.
        defined = re.findall(r"^(winsteam_cef_\w+)\(\)",
                             (ROOT / "winsteam-cef.sh").read_text(), re.M)
        called = set(re.findall(r"\bwinsteam_cef_\w+",
                                (ROOT / "winsteam-game.sh").read_text()))

        self.assertEqual(defined, ["winsteam_cef_resolve"])
        self.assertEqual(called, {"winsteam_cef_resolve"})

    def test_a_check_that_cannot_run_leaves_the_interface_in_software(self):
        result = subprocess.run(
            ["sh", "-c", f". {ROOT / 'winsteam-env.sh'}; "
             f". {ROOT / 'winsteam-cef.sh'}; winsteam_cef_resolve; "
             'echo "rc=$? flag=$WINSTEAM_CEF_FLAG $WINSTEAM_CEF_RESOLVED"'],
            capture_output=True, text=True, timeout=30,
            env=self._environment(WINSTEAM_CEF_MODE="gpu",
                                  WINSTEAM_CEF_GPU="0000:01:00.0",
                                  WINSTEAM_CEF_CROSS_WHY="left from before",
                                  STAND_IN_BROKEN="1"))

        self.assertEqual(result.stdout.strip(),
                         "rc=0 flag=-cef-disable-gpu software (the GPU check "
                         "winsteam_gpu.py cef-resolve exited with status 1)")
        self.assertNotIn("left from before", result.stdout)
        script = (f". {ROOT / 'winsteam-env.sh'}; . {ROOT / 'winsteam-cef.sh'}; "
                  'winsteam_cef_resolve; echo "why=[$WINSTEAM_CEF_CROSS_WHY]"')
        result = subprocess.run(
            ["sh", "-c", script], capture_output=True, text=True, timeout=30,
            env=self._environment(WINSTEAM_CEF_MODE="gpu",
                                  WINSTEAM_CEF_GPU="0000:01:00.0",
                                  WINSTEAM_CEF_CROSS_WHY="left from before",
                                  STAND_IN_BROKEN="1"))
        self.assertIn("why=[]", result.stdout)
        self.assertIn("a broken install", result.stderr)

    def test_software_is_software_whatever_is_installed(self):
        report = self._resolve(WINSTEAM_CEF_MODE="software")

        self.assertEqual(report["flag"].strip(), "-cef-disable-gpu")
        self.assertIn("configured", report["decision"])

    def test_the_retired_spellings_resolve_as_the_modes_they_mean(self):
        # winsteam-env.sh decodes them; the script sources it when run.
        software = self._resolve(WINSTEAM_CEF_MODE="auto")
        gpu = self._resolve(WINSTEAM_CEF_MODE="unmanaged",
                            WINSTEAM_CEF_GPU="0000:01:00.0")

        self.assertEqual(software["mode"].strip(), "software")
        self.assertIn("configured", software["decision"])
        self.assertEqual(gpu["mode"].strip(), "gpu")
        self.assertIn("payload is not installed in a-build", gpu["decision"])

    def test_gpu_without_the_payload_falls_back_to_software_with_a_reason(self):
        report = self._resolve(WINSTEAM_CEF_MODE="gpu",
                               WINSTEAM_CEF_GPU="0000:01:00.0")

        self.assertEqual(report["flag"].strip(), "-cef-disable-gpu")
        self.assertEqual(report["env"].strip(), "<none>")
        self.assertIn("software", report["decision"])
        self.assertIn("payload is not installed in a-build", report["decision"])

    def test_the_fallback_does_not_need_a_valid_gpu_selection(self):
        # Without the payload nothing is accelerated, so a missing or stale
        # GPU choice is not a reason to refuse the launch.
        result = subprocess.run(
            ["sh", "-c", f". {ROOT / 'winsteam-env.sh'}; "
             f". {ROOT / 'winsteam-cef.sh'}; winsteam_cef_resolve; echo rc=$?"],
            capture_output=True, text=True, timeout=30,
            env=self._environment(WINSTEAM_CEF_MODE="gpu",
                                  WINSTEAM_CEF_GPU=""))

        self.assertIn("rc=0", result.stdout)

    def test_gpu_with_the_payload_installed_is_not_downgraded(self):
        self._install_payload()

        report = self._resolve(WINSTEAM_CEF_MODE="gpu",
                               WINSTEAM_CEF_GPU="no-such-gpu")

        # No GPU by that name on any machine, so resolution stops at the GPU
        # lookup -- which is the point: it got past the payload question.
        self.assertNotIn("payload is not installed", report["decision"])
        self.assertNotEqual(report["flag"].strip(), "-cef-disable-gpu")

    def test_gpu_on_a_build_that_needs_no_payload_is_not_downgraded(self):
        # wineland-11.0-20261124 and later: the build's own winewayland
        # identifies the compositor GPU, the string below being how that is
        # recognised (winsteam_compat.NATIVE_CROSS_GPU_MARKER).
        library = self.libraries / "winewayland.so"
        library.write_bytes(
            library.read_bytes()
            + b"\0compositor main device PCI identity unavailable\n\0")

        report = self._resolve(WINSTEAM_CEF_MODE="gpu",
                               WINSTEAM_CEF_GPU="no-such-gpu")

        self.assertNotIn("payload is not installed", report["decision"])
        self.assertNotEqual(report["flag"].strip(), "-cef-disable-gpu")

    def test_the_fallback_can_be_waived_to_measure_a_build(self):
        report = self._resolve(WINSTEAM_CEF_MODE="gpu",
                               WINSTEAM_CEF_GPU="no-such-gpu",
                               WINSTEAM_CEF_FORCE_GPU="1")

        self.assertNotIn("payload is not installed", report["decision"])

    def _make_native(self):
        library = self.libraries / "winewayland.so"
        library.write_bytes(
            library.read_bytes()
            + b"\0compositor main device PCI identity unavailable\n\0")

    def test_big_picture_is_accelerated_where_desktop_mode_is(self):
        # Big Picture on the display GPU ran clean (kwin_wayland at a
        # median of 11 %, 2026-11-27), so it has no rule of its own.
        self._make_native()

        for arguments in ("", "-gamepadui", "-bigpicture", "-tenfoot",
                          "-silent -gamepadui", "-gamepadui -silent"):
            with self.subTest(arguments=arguments):
                report = self._resolve(WINSTEAM_CEF_MODE="gpu",
                                       WINSTEAM_CEF_GPU="0000:01:00.0",
                                       STAND_IN_DRIVES_DISPLAY="0",
                                       WINSTEAM_CLIENT_ARGS=arguments)

                self.assertEqual(report["flag"].strip(), "<none>")
                self.assertEqual(report["decision"].strip(),
                                 "GPU acceleration, 0000:01:00.0")

    def test_big_picture_across_gpus_without_the_payload_is_software(self):
        # The 2888 % Big Picture cost the compositor was this case.
        self._make_native()

        report = self._resolve(WINSTEAM_CEF_MODE="gpu",
                               WINSTEAM_CEF_GPU="0000:01:00.0",
                               STAND_IN_DRIVES_DISPLAY="1",
                               WINSTEAM_CLIENT_ARGS="-gamepadui")

        self.assertEqual(report["flag"].strip(), "-cef-disable-gpu")
        self.assertIn("the desktop is shown on another GPU", report["decision"])
        self.assertNotIn("Big Picture", report["decision"])

    def test_other_client_arguments_do_not_turn_acceleration_off(self):
        self._make_native()

        for arguments in ("", "-silent", "-nogamepadui", "-gamepaduix"):
            with self.subTest(arguments=arguments):
                report = self._resolve(WINSTEAM_CEF_MODE="gpu",
                                       WINSTEAM_CEF_GPU="no-such-gpu",
                                       WINSTEAM_CLIENT_ARGS=arguments)

                self.assertNotIn("Big Picture", report["decision"])
                self.assertNotEqual(report["flag"].strip(), "-cef-disable-gpu")

    def test_big_picture_needs_a_gpu_selection_as_desktop_mode_does(self):
        self._make_native()
        codes = {}
        for arguments in ("", "-gamepadui"):
            result = subprocess.run(
                ["sh", "-c", f". {ROOT / 'winsteam-env.sh'}; "
                 f". {ROOT / 'winsteam-cef.sh'}; winsteam_cef_resolve; "
                 'echo "rc=$? $WINSTEAM_CEF_RESOLVED"'],
                capture_output=True, text=True, timeout=30,
                env=self._environment(WINSTEAM_CEF_MODE="gpu",
                                      WINSTEAM_CEF_GPU="",
                                      WINSTEAM_CLIENT_ARGS=arguments))
            codes[arguments] = result.stdout.strip()
        self.assertEqual(codes[""], codes["-gamepadui"])
        self.assertIn("rc=1 GPU acceleration needs a valid GPU selection",
                      codes["-gamepadui"])

    def test_an_interface_gpu_off_the_display_is_software_with_a_reason(self):
        # Drawn correctly across GPUs, and the compositor pays for it:
        # kwin_wayland at about 2600 % of 3200 % from the first frame of the
        # desktop-mode client (measured 2026-11-26, UI on an RTX 5090,
        # display on an RX 9060 XT).
        self._make_native()

        report = self._resolve(WINSTEAM_CEF_MODE="gpu",
                               WINSTEAM_CEF_GPU="0000:01:00.0",
                               STAND_IN_DRIVES_DISPLAY="1")

        self.assertEqual(report["flag"].strip(), "-cef-disable-gpu")
        self.assertEqual(report["env"].strip(), "<none>")
        self.assertIn("software", report["decision"])
        self.assertIn("configured on 0000:01:00.0", report["decision"])
        self.assertIn("the desktop is shown on another GPU", report["decision"])

    def test_the_payload_keeps_acceleration_on_a_gpu_off_the_display(self):
        # With the payload the frames reach the desktop's GPU through system
        # memory: kwin_wayland at 13 % (median) where it was 2600 % without
        # (measured 2026-11-26, same pair of GPUs). Not a fallback, and the
        # decision says which way the frames go.
        self._install_payload()

        report = self._resolve(WINSTEAM_CEF_MODE="gpu",
                               WINSTEAM_CEF_GPU="0000:01:00.0",
                               STAND_IN_DRIVES_DISPLAY="1")

        self.assertEqual(report["flag"].strip(), "<none>")
        self.assertIn("STAND_IN_GPU=0000:01:00.0", report["env"])
        self.assertIn("GPU acceleration, 0000:01:00.0", report["decision"])
        self.assertIn("shown through system memory", report["decision"])
        self.assertIn("the desktop is shown on another GPU", report["decision"])

    def test_the_payload_keeps_acceleration_where_the_overrides_pin_elsewhere(self):
        self._install_payload()

        report = self._resolve(WINSTEAM_CEF_MODE="gpu",
                               WINSTEAM_CEF_GPU="0000:01:00.0",
                               STAND_IN_DRIVES_DISPLAY="0",
                               STAND_IN_PINNED_ELSEWHERE="0")

        self.assertEqual(report["flag"].strip(), "<none>")
        self.assertIn("shown through system memory", report["decision"])
        self.assertIn("Flatpak overrides", report["decision"])

    def test_the_payload_says_nothing_extra_on_a_display_gpu(self):
        self._install_payload()

        report = self._resolve(WINSTEAM_CEF_MODE="gpu",
                               WINSTEAM_CEF_GPU="0000:01:00.0",
                               STAND_IN_DRIVES_DISPLAY="0")

        self.assertEqual(report["decision"].strip(),
                         "GPU acceleration, 0000:01:00.0")

    def test_the_payload_accelerates_big_picture(self):
        # 7 % of one core for kwin_wayland in Big Picture with the payload,
        # 2888 % without (same measurement).
        self._install_payload()

        report = self._resolve(WINSTEAM_CEF_MODE="gpu",
                               WINSTEAM_CEF_GPU="0000:01:00.0",
                               STAND_IN_DRIVES_DISPLAY="1",
                               WINSTEAM_CLIENT_ARGS="-gamepadui")

        self.assertEqual(report["flag"].strip(), "<none>")
        self.assertIn("GPU acceleration", report["decision"])

    def test_a_selection_the_flatpak_overrides_disagree_with_is_software(self):
        # The sandbox has the last word on the GPU variables, so the
        # interface renders on the pinned card whatever is selected: picking
        # the display GPU does not put it there.
        self._make_native()

        report = self._resolve(WINSTEAM_CEF_MODE="gpu",
                               WINSTEAM_CEF_GPU="0000:07:00.0",
                               STAND_IN_DRIVES_DISPLAY="0",
                               STAND_IN_PINNED_ELSEWHERE="0")

        self.assertEqual(report["flag"].strip(), "-cef-disable-gpu")
        self.assertEqual(report["env"].strip(), "<none>")
        self.assertIn("configured on 0000:07:00.0", report["decision"])
        self.assertIn("Flatpak overrides pin rendering to another GPU",
                      report["decision"])

    def test_an_interface_gpu_on_the_display_keeps_acceleration(self):
        self._make_native()

        report = self._resolve(WINSTEAM_CEF_MODE="gpu",
                               WINSTEAM_CEF_GPU="0000:07:00.0",
                               STAND_IN_DRIVES_DISPLAY="0")

        self.assertEqual(report["flag"].strip(), "<none>")
        self.assertEqual(report["env"].strip(), "STAND_IN_GPU=0000:07:00.0")
        self.assertIn("GPU acceleration", report["decision"])

    def test_a_display_that_cannot_be_told_keeps_acceleration(self):
        # Only a known mismatch drops it: a desktop that cannot be asked, or
        # several cards with something plugged in, is not one.
        self._make_native()

        report = self._resolve(WINSTEAM_CEF_MODE="gpu",
                               WINSTEAM_CEF_GPU="0000:01:00.0",
                               STAND_IN_DRIVES_DISPLAY="3")

        self.assertEqual(report["flag"].strip(), "<none>")
        self.assertNotIn("another GPU", report["decision"])

    def test_the_display_rule_can_be_waived_to_measure_it(self):
        self._make_native()

        report = self._resolve(WINSTEAM_CEF_MODE="gpu",
                               WINSTEAM_CEF_GPU="0000:01:00.0",
                               STAND_IN_DRIVES_DISPLAY="1",
                               WINSTEAM_CEF_FORCE_GPU="1")

        self.assertEqual(report["flag"].strip(), "<none>")
        self.assertNotIn("another GPU", report["decision"])

    # The interface's frame limit while it crosses GPUs.
    def _crossing(self, **extra):
        self._install_payload()
        return self._resolve(WINSTEAM_CEF_MODE="gpu",
                             WINSTEAM_CEF_GPU="0000:01:00.0",
                             STAND_IN_DRIVES_DISPLAY="1", **extra)

    def test_an_interface_across_gpus_is_limited_to_120_by_default(self):
        report = self._crossing()
        self.assertEqual(report["dxvk"].strip(),
                         "[steamwebhelper.exe];dxgi.maxFrameRate=120")
        self.assertTrue(report["decision"].strip().endswith(
            "(the desktop is shown on another GPU), limited to 120 frames a second"))

    def test_the_limit_is_the_configured_one(self):
        report = self._crossing(WINSTEAM_CEF_FRAME_LIMIT="60")
        self.assertEqual(report["dxvk"].strip(),
                         "[steamwebhelper.exe];dxgi.maxFrameRate=60")
        self.assertIn("limited to 60 frames a second", report["decision"])

    def test_no_limit_when_switched_off(self):
        for value in ("0", "off"):
            with self.subTest(value=value):
                report = self._crossing(WINSTEAM_CEF_FRAME_LIMIT=value)
                self.assertEqual(report["dxvk"].strip(), "<none>")
                self.assertNotIn("limited", report["decision"])
                self.assertIn("shown through system memory", report["decision"])

    def test_a_limit_that_is_not_a_number_is_said_and_not_applied(self):
        report = self._crossing(WINSTEAM_CEF_FRAME_LIMIT="fast")
        self.assertEqual(report["dxvk"].strip(), "<none>")
        self.assertIn("not limited: WINSTEAM_CEF_FRAME_LIMIT=fast is not a "
                      "number of frames", report["decision"])

    def test_an_interface_on_the_display_gpu_is_not_limited(self):
        self._install_payload()
        report = self._resolve(WINSTEAM_CEF_MODE="gpu",
                               WINSTEAM_CEF_GPU="0000:01:00.0",
                               STAND_IN_DRIVES_DISPLAY="0")
        self.assertEqual(report["dxvk"].strip(), "<none>")
        self.assertNotIn("limited", report["decision"])

    def test_a_software_interface_is_not_limited(self):
        self._make_native()
        report = self._resolve(WINSTEAM_CEF_MODE="gpu",
                               WINSTEAM_CEF_GPU="0000:01:00.0",
                               STAND_IN_DRIVES_DISPLAY="1")
        self.assertEqual(report["flag"].strip(), "-cef-disable-gpu")
        self.assertEqual(report["dxvk"].strip(), "<none>")

    def test_a_limit_from_an_earlier_resolve_does_not_linger(self):
        self._install_payload()
        result = subprocess.run(
            ["sh", "-c", f". {ROOT / 'winsteam-env.sh'}; . {ROOT / 'winsteam-cef.sh'}; "
             "winsteam_cef_resolve; first=$WINSTEAM_CEF_DXVK_CONFIG; "
             "STAND_IN_DRIVES_DISPLAY=0 winsteam_cef_resolve; "
             'echo "first=[$first] second=[$WINSTEAM_CEF_DXVK_CONFIG]"'],
            capture_output=True, text=True, timeout=30,
            env=self._environment(WINSTEAM_CEF_MODE="gpu",
                                  WINSTEAM_CEF_GPU="0000:01:00.0",
                                  STAND_IN_DRIVES_DISPLAY="1"))
        self.assertIn("first=[[steamwebhelper.exe];dxgi.maxFrameRate=120] "
                      "second=[]", result.stdout)

    def test_software_mode_is_unchanged_in_big_picture(self):
        report = self._resolve(WINSTEAM_CEF_MODE="software",
                               WINSTEAM_CLIENT_ARGS="-gamepadui")

        self.assertEqual(report["flag"].strip(), "-cef-disable-gpu")
        self.assertIn("configured", report["decision"])

    def _game_gpu_decision(self, uimode, **extra):
        """Run winsteam-game.sh's own block that decides whether the game is
        tied to the interface GPU, and report what it decided."""
        source = (ROOT / "winsteam-game.sh").read_text()
        match = re.search(
            r'^case "\$\{GAME_UIMODE:-desktop\}" in\n.*?'
            r'^CEF_EFFECTIVE=\$WINSTEAM_CEF_MODE\nif .*?\n^fi$',
            source, re.M | re.S)
        assert match, "the UI-mode and CEF_EFFECTIVE block moved"
        script = (
            f'. {ROOT / "winsteam-env.sh"}\n'
            f'DIR={ROOT}\n'
            'log() { echo "LOG $*"; }\n'
            f'GAME_UIMODE={uimode}\n'
            f'{match.group(0)}\n'
            'echo "EFFECTIVE=$CEF_EFFECTIVE"\n'
            'echo "ARGS=[$WINSTEAM_CLIENT_ARGS]"\n')
        return subprocess.run(
            ["sh", "-c", script], capture_output=True, text=True, timeout=30,
            env=self._environment(WINSTEAM_CEF_MODE="gpu",
                                  WINSTEAM_CEF_GPU="0000:01:00.0",
                                  **extra)).stdout

    def test_a_big_picture_game_follows_the_interface_gpu_too(self):
        # The game launcher reaches the resolver's verdict, which is
        # desktop mode's for Big Picture now.
        self._make_native()

        output = self._game_gpu_decision("bigpicture")

        self.assertIn("EFFECTIVE=gpu", output)
        self.assertIn("ARGS=[-gamepadui]", output)
        self.assertNotIn("Big Picture", output)

    def test_a_big_picture_game_across_gpus_keeps_its_own(self):
        self._make_native()

        output = self._game_gpu_decision("bigpicture", STAND_IN_DRIVES_DISPLAY="1")

        self.assertIn("EFFECTIVE=software", output)
        self.assertIn("the desktop is shown on another GPU", output)

    def test_a_desktop_game_still_follows_the_interface_gpu(self):
        self._make_native()

        output = self._game_gpu_decision("desktop")

        self.assertIn("EFFECTIVE=gpu", output)
        self.assertIn("ARGS=[]", output)
        self.assertNotIn("Big Picture", output)

    def test_a_game_is_not_tied_to_an_interface_gpu_off_the_display(self):
        self._make_native()

        output = self._game_gpu_decision("desktop",
                                         STAND_IN_DRIVES_DISPLAY="1")

        self.assertIn("EFFECTIVE=software", output)
        self.assertIn("software-rendered (0000:01:00.0: the desktop is shown "
                      "on another GPU)", output)
        self.assertIn("LOG gpu: interface GPU acceleration on 0000:01:00.0 "
                      "is not used", output)

    def test_a_game_keeps_its_gpu_when_the_build_cannot_accelerate(self):
        output = self._game_gpu_decision("desktop")

        self.assertIn("EFFECTIVE=software", output)
        self.assertNotIn("cef: the Steam interface", output)
        self.assertIn("LOG gpu: the Steam interface is not accelerated: "
                      "software (GPU acceleration is configured, but the "
                      "cross-GPU CEF payload is not installed in a-build", output)

    def test_a_game_follows_an_interface_the_payload_carries_across(self):
        self._install_payload()

        output = self._game_gpu_decision("desktop", STAND_IN_DRIVES_DISPLAY="1")

        self.assertIn("EFFECTIVE=gpu", output)
        self.assertIn("cef: the Steam interface is GPU-accelerated on "
                      "0000:01:00.0 and shown through system memory (the "
                      "desktop is shown on another GPU)", output)

    def test_the_game_launcher_honours_the_waiver_too(self):
        self._make_native()

        output = self._game_gpu_decision("bigpicture",
                                         WINSTEAM_CEF_FORCE_GPU="1")

        self.assertIn("EFFECTIVE=gpu", output)


class CefGateStateTableTests(unittest.TestCase):
    """Whether the Steam interface is accelerated, asked in every state the
    rule knows, of both halves: winsteam-cef.sh, which the client start
    runs, and winsteam.compat, which Settings and the launcher's Play ask.
    On a simulated machine (tests/_machines.py), with the real scripts and
    sandbox tool trees: an AMD card shows the desktop (Plasma, DP-1), an
    NVIDIA card renders and has nothing plugged in, and Steam is the
    Flatpak."""

    WHY_DISPLAY = "the desktop is shown on another GPU"
    WHY_PINNED = "Steam's Flatpak overrides pin rendering to another GPU"

    def setUp(self):
        from tests._machines import Machine

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.machine = machine = Machine(directory.name)
        self.display = machine.gpu("card0", "1002", "1111", "0000:0a:00.0",
                                   "amdgpu", boot=True)
        self.render = machine.gpu("card1", "10de", "2222", "0000:0c:00.0",
                                  "nvidia")
        machine.connector("card0", "DP-1")
        machine.connector("card1", "HDMI-A-1", connected=False)
        machine.nvidia_driver()
        machine.kde(["DP-1"])
        machine.steam_flatpak()
        machine.configure(WINSTEAM_CEF_MODE="gpu")

    def pin_rendering_to_the_render_card(self):
        self.machine.flatpak_overrides({"DRI_PRIME": "10de:2222"})

    def ask(self, selector):
        """(the shell's report, the Python half's (usable, state))."""
        self.machine.configure(WINSTEAM_CEF_GPU=selector)
        return (self.machine.interface(),
                self.machine.settings_state(selector))

    def assertSoftware(self, report, because):
        self.assertEqual(report["flag"], "-cef-disable-gpu", report["decision"])
        self.assertEqual(report["env"], "<none>")
        self.assertIn(because, report["decision"])

    def assertAccelerated(self, report, selector):
        self.assertEqual(report["flag"], "<none>", report["decision"])
        self.assertTrue(report["decision"].startswith(
            f"GPU acceleration, {selector}"), report["decision"])

    def test_no_payload_in_a_build_that_needs_it(self):
        self.machine.build(native=False, payload=False)

        report, python = self.ask(self.display)

        self.assertSoftware(report, "payload is not installed in some-build")
        self.assertEqual(python, (False, ""))

    def test_the_payload_applied(self):
        self.machine.build(payload=True)

        report, python = self.ask(self.render)

        self.assertAccelerated(report, self.render)
        self.assertIn(f"shown through system memory ({self.WHY_DISPLAY}), "
                      "limited to 120 frames a second", report["decision"])
        self.assertEqual(python, (True, "bridged"))

    def test_applied_and_then_the_trees_payload_refreshed(self):
        # The build holds the payload an earlier WinSteam installed, the
        # build's own libraries kept beside it; this tree carries another.
        # Nothing can vouch for those two libraries any more, so the
        # payload is not active (patches/30 `active`), although they are
        # not the build's own either. Being built from such a build's
        # source, they carry the marker, so acceleration is usable.
        from tests._machines import NATIVE_MARKER

        tool = self.machine.build(native=True, payload=False)
        unix = tool / "files" / "lib" / "wine" / "x86_64-unix"
        for name in ("win32u.so", "winewayland.so"):
            (unix / (name + ".winsteam-orig")).write_bytes(
                (unix / name).read_bytes())
            (unix / name).write_bytes(
                b"\x7fELF an earlier payload " + NATIVE_MARKER + b"\0")

        report, python = self.ask(self.render)

        self.assertSoftware(report, self.WHY_DISPLAY)
        self.assertEqual(python, (True, "display"))

    def test_no_interface_gpu_selected(self):
        self.machine.build(native=True)

        report, python = self.ask("")

        self.assertEqual(report["flag"], "<none>")
        self.assertEqual(report["decision"],
                         "GPU acceleration needs a valid GPU selection")
        self.assertEqual(python, (True, ""))

    def test_a_selector_that_names_no_gpu_while_the_overrides_pin_one(self):
        self.machine.build(native=True)
        self.pin_rendering_to_the_render_card()

        report, python = self.ask("0000:99:00.0")

        self.assertEqual(report["flag"], "<none>")
        self.assertEqual(report["decision"],
                         "GPU acceleration needs a valid GPU selection")
        self.assertEqual(python, (True, ""))

    def test_an_interface_gpu_off_the_display(self):
        self.machine.build(native=True)

        report, python = self.ask(self.render)

        self.assertSoftware(report, self.WHY_DISPLAY)
        self.assertEqual(python, (True, "display"))

    def test_the_overrides_pin_rendering_elsewhere(self):
        self.machine.build(native=True)
        self.pin_rendering_to_the_render_card()

        report, python = self.ask(self.display)

        self.assertSoftware(report, self.WHY_PINNED)
        self.assertEqual(python, (True, "sandbox"))

    def test_the_overrides_pin_elsewhere_and_the_desktop_cannot_be_asked(self):
        # GNOME, and a monitor on each card: which one shows the desktop
        # cannot be told. The overrides still decide where the interface is
        # drawn, so the selection says nothing about it.
        self.machine.build(native=True)
        self.machine.gnome()
        connector = self.machine.drm / "card1-HDMI-A-1"
        (connector / "status").write_text("connected\n")
        (connector / "edid").write_bytes(bytes(128))
        self.pin_rendering_to_the_render_card()

        report, python = self.ask(self.display)

        self.assertEqual(self.machine.gpu_rc("drives-display", self.display), 3)
        self.assertSoftware(report, self.WHY_PINNED)
        self.assertEqual(python, (True, "sandbox"))

    def test_the_waiver_set_only_in_the_config_file(self):
        # winsteam-env.sh exports every WINSTEAM_* line of the config file,
        # so the shell honours it there; so does the Python half.
        self.machine.build(native=False, payload=False)
        self.machine.configure(WINSTEAM_CEF_FORCE_GPU="1")

        report, python = self.ask(self.render)

        self.assertAccelerated(report, self.render)
        self.assertNotIn("another GPU", report["decision"])
        self.assertEqual(python, (True, ""))


class CheckScopeTests(unittest.TestCase):
    """reapply-wineland-patches.sh --check --tool-only asks about the build
    alone. The launch gate uses it: right after an upgrade the prefix still
    holds the previous build's DLLs, and the launch is what replaces them."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.patches = self.home / "patches"
        self.patches.mkdir()
        (self.patches / "50-prefix-probe.sh").write_text(
            '#!/bin/sh\n'
            '[ "${WINSTEAM_CHECK_TOOL_ONLY:-0}" = 1 ] && { echo "    tool only"; exit 0; }\n'
            'echo "    prefix is stale" >&2; exit 1\n')
        self.tool = self.home / "tool"
        self.tool.mkdir()
        (self.tool / "proton").write_text(PATCHED_PROTON)

    def _check(self, *flags):
        return subprocess.run(
            ["sh", str(ROOT / "reapply-wineland-patches.sh"), *flags,
             str(self.tool)],
            capture_output=True, text=True, timeout=30,
            env=_shell_environment(self.home,
                                   WINSTEAM_PATCH_DIR=str(self.patches)))

    def test_a_full_check_reports_stale_prefix_state(self):
        result = self._check("--check")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("prefix is stale", result.stderr)

    def test_a_tool_only_check_does_not(self):
        for flags in (("--check", "--tool-only"), ("--tool-only", "--check")):
            with self.subTest(flags=flags):
                result = self._check(*flags)

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("check OK", result.stdout)

    def test_the_launch_gate_asks_the_tool_only_question(self):
        gate = (ROOT / "run-winsteam-safe.sh").read_text()

        self.assertRegex(
            gate, r'reapply-wineland-patches\.sh" --check --tool-only')


class CheckEveryModuleTests(unittest.TestCase):
    """--check asks every module and fails at the end, so a tree that
    misses several patches is reported as missing each of them. Applying
    still stops at the first module that fails. Each stand-in module notes
    in the tool directory that it ran, and how."""

    MODULE = ('#!/bin/sh\n'
              'touch "$2/ran-{name}-$1"\n'
              '{body}\n')

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.patches = self.home / "patches"
        self.patches.mkdir()
        self.tool = self.home / "tool"
        self.tool.mkdir()
        (self.tool / "proton").write_text(PATCHED_PROTON)

    def module(self, name, ok):
        body = "exit 0" if ok else 'echo "    {} is missing" >&2; exit 1'.format(name)
        (self.patches / f"{name}.sh").write_text(
            self.MODULE.format(name=name, body=body))

    def run_patches(self, *flags):
        return subprocess.run(
            ["sh", str(ROOT / "reapply-wineland-patches.sh"), *flags,
             str(self.tool)],
            capture_output=True, text=True, timeout=30,
            env=_shell_environment(self.home,
                                   WINSTEAM_PATCH_DIR=str(self.patches)))

    def ran(self):
        return sorted(p.name for p in self.tool.glob("ran-*"))

    def test_a_check_asks_every_module_and_names_each_failure(self):
        self.module("10-first", ok=False)
        self.module("20-second", ok=True)
        self.module("30-third", ok=False)

        result = self.run_patches("--check")

        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.ran(), ["ran-10-first-check",
                                      "ran-20-second-check",
                                      "ran-30-third-check"])
        self.assertIn("check FAILED for: 10-first 30-third", result.stderr)
        self.assertIn("10-first is missing", result.stderr)
        self.assertIn("30-third is missing", result.stderr)
        self.assertNotIn("check OK", result.stdout)

    def test_one_failure_at_the_end_still_fails(self):
        self.module("10-first", ok=True)
        self.module("20-second", ok=False)

        result = self.run_patches("--check")

        self.assertEqual(result.returncode, 1)
        self.assertIn("check FAILED for: 20-second", result.stderr)

    def test_a_clean_check_says_so(self):
        self.module("10-first", ok=True)
        self.module("20-second", ok=True)

        result = self.run_patches("--check")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("all compatibility patches: check OK", result.stdout)
        self.assertNotIn("FAILED", result.stderr)

    def test_applying_stops_at_the_first_failure(self):
        self.module("10-first", ok=False)
        self.module("20-second", ok=True)

        result = self.run_patches()

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.ran(), ["ran-10-first-apply"])
        self.assertNotIn("apply OK", result.stdout)


class ClientRunningTests(unittest.TestCase):
    """client_running only counts a steam.exe in WinSteam's own wine prefix, so
    a Steam running in a different prefix (a plain ~/.wine install) is ignored."""

    def extract(self):
        source = (ROOT / "winsteam-env.sh").read_text()
        match = re.search(r'^client_running\(\) \{\n.*?\n\}$',
                          source, re.M | re.S)
        assert match, "the client_running helper moved or changed shape"
        return match.group(0)

    def run_against(self, prefix_root):
        script = (
            f'WINSTEAM_PREFIX_ROOT={prefix_root}\n'
            f'WINSTEAM_PREFIX={prefix_root}/pfx\n'
            f'{self.extract()}\n'
            'client_running && echo RUNNING || echo NOT-RUNNING\n')
        return subprocess.run(["sh", "-c", script], capture_output=True,
                              text=True, timeout=10).stdout.strip()

    def test_a_prefix_nothing_uses_is_never_reported_as_running(self):
        # Even if a real (foreign-prefix) steam.exe is up on the test machine,
        # a throwaway prefix must read as not running -- the exact bug where a
        # ~/.wine Steam refused every WinSteam launch.
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.run_against(Path(tmp) / "prefix-1"),
                             "NOT-RUNNING")


class SessionOwnerTests(unittest.TestCase):
    """The last launch to take the session owns the shared teardown."""

    OWNERSHIP = None

    @classmethod
    def setUpClass(cls):
        source = (ROOT / "winsteam-game.sh").read_text()
        match = re.search(
            r'^OWNER="\$WINSTEAM_STATE/session-owner"\n'
            r'i_own_session\(\) \{.*\}$',
            source, re.M)
        assert match, "the session-owner block moved"
        cls.OWNERSHIP = "\n".join([
            match.group(0), _extract_function("launch_alive"),
            'HDR_FILE="$WINSTEAM_STATE/session-hdr"',
            _extract_function("take_session")])

    def claim(self, state, then=""):
        script = (f'WINSTEAM_STATE="{state}"\ncleanup() {{ :; }}\n'
                  f'{self.OWNERSHIP}\ntake_session\n{then}')
        return subprocess.run(["sh", "-c", script],
                              capture_output=True, text=True, timeout=10)

    def test_the_latest_claim_owns_the_session(self):
        with tempfile.TemporaryDirectory() as state:
            first = self.claim(
                state,
                # A second launch claims the token while this one still runs.
                'printf "%s" 99999999 > "$OWNER"\n'
                'i_own_session && echo OWNER || echo NOT-OWNER')
            self.assertEqual(first.stdout.strip(), "NOT-OWNER")

    def test_an_uncontested_claim_keeps_ownership(self):
        with tempfile.TemporaryDirectory() as state:
            result = self.claim(
                state, "i_own_session && echo OWNER || echo NOT-OWNER")
            self.assertEqual(result.stdout.strip(), "OWNER")


class ConfigEvalSafetyTests(unittest.TestCase):
    """winsteam-env.sh evaluates config keys to test "already set?"; a crafted
    key from an untrusted (e.g. restored) config must not execute."""

    def source_with_config(self, config_body):
        with tempfile.TemporaryDirectory() as home:
            home = Path(home)
            config = home / "config"
            config.write_text(config_body)
            sentinel = home / "pwned"
            environment = dict(os.environ)
            environment.update({
                "HOME": str(home),
                "WINSTEAM_HOME": str(ROOT),
                "WINSTEAM_CONFIG": str(config),
                "WINSTEAM_STATE": str(home / "state"),
                "WINSTEAM_STEAM_ROOT": str(home / "steam"),
                "SENTINEL": str(sentinel),
            })
            subprocess.run(
                ["sh", "-c", f". {ROOT / 'winsteam-env.sh'}"],
                capture_output=True, text=True, env=environment, timeout=30)
            return sentinel

    def test_a_crafted_key_does_not_run_a_command(self):
        sentinel = self.source_with_config(
            'WINSTEAM_THEME=dark\n'
            'WINSTEAM_x:-}"$(touch "$SENTINEL")"z=1\n')
        self.assertFalse(sentinel.exists(),
                         "a config key executed a shell command")

    def test_ordinary_keys_still_apply(self):
        # The guard must not break the normal path: a plain key is still read.
        with tempfile.TemporaryDirectory() as home:
            home = Path(home)
            config = home / "config"
            config.write_text("WINSTEAM_TOOL=my-proton\n")
            environment = dict(os.environ)
            environment.update({
                "HOME": str(home),
                "WINSTEAM_HOME": str(ROOT),
                "WINSTEAM_CONFIG": str(config),
                "WINSTEAM_STATE": str(home / "state"),
                "WINSTEAM_STEAM_ROOT": str(home / "steam"),
            })
            result = subprocess.run(
                ["sh", "-c",
                 f". {ROOT / 'winsteam-env.sh'} && printf '%s' \"$WINSTEAM_TOOL\""],
                capture_output=True, text=True, env=environment, timeout=30)
            self.assertEqual(result.stdout, "my-proton")


    def test_a_last_line_without_a_line_break_is_still_read(self):
        # `read` fills the variables and then reports the end of the file,
        # so the loop used to stop one setting early.
        with tempfile.TemporaryDirectory() as home:
            home = Path(home)
            config = home / "config"
            config.write_text("WINSTEAM_LIBRARIES=\nWINSTEAM_TOOL=my-proton")
            environment = dict(os.environ)
            environment.pop("WINSTEAM_TOOL", None)
            environment.update({
                "HOME": str(home),
                "WINSTEAM_HOME": str(ROOT),
                "WINSTEAM_CONFIG": str(config),
                "WINSTEAM_STATE": str(home / "state"),
                "WINSTEAM_STEAM_ROOT": str(home / "steam"),
            })
            result = subprocess.run(
                ["sh", "-c",
                 f". {ROOT / 'winsteam-env.sh'} && printf '%s' \"$WINSTEAM_TOOL\""],
                capture_output=True, text=True, env=environment, timeout=30)
            self.assertEqual(result.stdout, "my-proton")


class ConfigReaderParityTests(unittest.TestCase):
    """winsteam-env.sh and env.load_config read one config file the same
    way: keys and values stripped, a later line beats an earlier one, the
    environment beats every line of the file, and the retired
    WINSTEAM_CEF_MODE spellings mean what read_config makes of them. The
    shell reader used to take the first of two lines, keep the spaces
    around a value, skip an indented key, and drop the "=" a value ended
    with."""

    CONFIG = ("﻿WINSTEAM_HIDRAW=28de:1142\n"
              "# WINSTEAM_TOOL=commented-out\n"
              "WINSTEAM_TOOL=first-build\n"
              "   WINSTEAM_WAYLAND=0\n"
              "WINSTEAM_GLOBAL_ENV=MANGOHUD=1   \n"
              "WINSTEAM_HIDRAW_AUTO = 0\n"
              "WINSTEAM_TOOL=second-build\n"
              "  # WINSTEAM_CEF_GPU=commented-out=\n"
              "WINSTEAM_CEF_GPU=0000:01:00.0=\n"
              "WINSTEAM_LIBRARIES\n"
              "WINSTEAM_CEF_MODE=auto\n"
              "WINSTEAM_APPID=1234567\n"
              # Only a BOM before the first line is dropped; this key
              # keeps it and matches nothing.
              "\ufeffWINSTEAM_WAYLAND=1\n"
              "WINSTEAM_APPID=2345678")
    KEYS = ("WINSTEAM_HIDRAW", "WINSTEAM_TOOL", "WINSTEAM_WAYLAND",
            "WINSTEAM_GLOBAL_ENV", "WINSTEAM_HIDRAW_AUTO",
            "WINSTEAM_CEF_GPU", "WINSTEAM_CEF_MODE", "WINSTEAM_APPID")

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.config = self.home / "config"

    def shell(self, text, **extra):
        self.config.write_text(text)
        script = (f". {ROOT / 'winsteam-env.sh'}\n"
                  + "".join(f'printf "%s=[%s]\\n" {key} "${key}"\n'
                            for key in self.KEYS))
        result = subprocess.run(
            ["sh", "-c", script], capture_output=True, text=True, timeout=30,
            env=_shell_environment(self.home, **extra))
        self.assertEqual(result.returncode, 0, result.stderr)
        return dict(re.findall(r"^(\w+)=\[(.*)\]$", result.stdout, re.M))

    def python(self, text):
        from unittest.mock import patch
        import winsteam.env

        self.config.write_text(text)
        with patch.dict(os.environ, {"WINSTEAM_CONFIG": str(self.config)}):
            raw = winsteam.env.load_config()
            values = winsteam.env.read_config()
        return raw, values

    def test_one_config_reads_the_same_in_both_readers(self):
        raw, values = self.python(self.CONFIG)
        shell = self.shell(self.CONFIG)

        self.assertEqual({key: shell[key] for key in self.KEYS},
                         {key: values[key] for key in self.KEYS})
        self.assertEqual(shell, {
            "WINSTEAM_HIDRAW": "28de:1142", "WINSTEAM_TOOL": "second-build",
            "WINSTEAM_WAYLAND": "0", "WINSTEAM_GLOBAL_ENV": "MANGOHUD=1",
            "WINSTEAM_HIDRAW_AUTO": "0", "WINSTEAM_CEF_GPU": "0000:01:00.0=",
            "WINSTEAM_CEF_MODE": "software", "WINSTEAM_APPID": "2345678"})
        # The Python reader leaves the spelling to read_config.
        self.assertEqual(raw["WINSTEAM_CEF_MODE"], "auto")
        self.assertNotIn("WINSTEAM_LIBRARIES", raw)

    def test_a_line_without_an_equals_sign_sets_nothing(self):
        # load_config skips it. Now that a later line wins, one read as
        # an empty assignment would undo the line above it.
        text = "WINSTEAM_TOOL=real-build\nWINSTEAM_TOOL\n"
        _raw, values = self.python(text)

        self.assertEqual(values["WINSTEAM_TOOL"], "real-build")
        self.assertEqual(self.shell(text)["WINSTEAM_TOOL"], "real-build")

    def test_the_environment_beats_every_line_of_the_file(self):
        from unittest.mock import patch
        from winsteam.env import Env

        shell = self.shell(self.CONFIG, WINSTEAM_APPID="7777777",
                           WINSTEAM_TOOL="from-env")
        self.config.write_text(self.CONFIG)
        with patch.dict(os.environ, {"WINSTEAM_CONFIG": str(self.config),
                                     "WINSTEAM_STEAM_ROOT":
                                         str(self.home / "steam"),
                                     "WINSTEAM_APPID": "7777777"}):
            appid = Env().appid

        self.assertEqual((shell["WINSTEAM_APPID"], appid),
                         ("7777777", "7777777"))
        self.assertEqual(shell["WINSTEAM_TOOL"], "from-env")
        # An empty variable is not set: the file's last line counts.
        self.assertEqual(self.shell(self.CONFIG, WINSTEAM_APPID="")
                         ["WINSTEAM_APPID"], "2345678")

    def test_the_retired_cef_spellings_are_decoded_once_for_every_script(self):
        for written, meant in (("auto", "software"), ("unmanaged", "gpu"),
                               ("gpu", "gpu"), ("software", "software")):
            with self.subTest(written=written):
                text = f"WINSTEAM_CEF_MODE={written}\n"
                _raw, values = self.python(text)
                self.assertEqual(values["WINSTEAM_CEF_MODE"], meant)
                self.assertEqual(self.shell(text)["WINSTEAM_CEF_MODE"], meant)
                # Given by the environment, as the launcher passes it on.
                self.assertEqual(self.shell("", WINSTEAM_CEF_MODE=written)
                                 ["WINSTEAM_CEF_MODE"], meant)

    def test_only_winsteam_env_sh_knows_the_retired_spellings(self):
        knowing = sorted(path.name for path in ROOT.glob("*.sh")
                         if "unmanaged)" in path.read_text())

        self.assertEqual(knowing, ["winsteam-env.sh"])


class RecordToolTests(unittest.TestCase):
    """winsteam_record_tool: the one writer of the WINSTEAM_TOOL line that the
    updater and setup share."""

    def record(self, before, tag="new-build"):
        with tempfile.TemporaryDirectory() as home:
            home = Path(home)
            config = home / "cfg" / "config"
            if before is not None:
                config.parent.mkdir()
                config.write_text(before)
            environment = {key: value for key, value in os.environ.items()
                           if not key.startswith("WINSTEAM_")}
            environment.update({
                "HOME": str(home),
                "WINSTEAM_HOME": str(ROOT),
                "WINSTEAM_CONFIG": str(config),
                "WINSTEAM_STATE": str(home / "state"),
                "WINSTEAM_STEAM_ROOT": str(home / "steam"),
            })
            result = subprocess.run(
                ["sh", "-c",
                 f". {ROOT / 'winsteam-env.sh'} && winsteam_record_tool {tag}"],
                capture_output=True, text=True, env=environment, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            return config.read_text()

    def test_a_missing_config_is_made_with_the_line(self):
        self.assertEqual(self.record(None), "WINSTEAM_TOOL=new-build\n")

    def test_an_existing_line_is_replaced_in_place(self):
        self.assertEqual(
            self.record("# c\nWINSTEAM_TOOL=old\nWINSTEAM_WAYLAND=1\n"),
            "# c\nWINSTEAM_TOOL=new-build\nWINSTEAM_WAYLAND=1\n")

    def test_the_line_is_added_after_the_others(self):
        self.assertEqual(
            self.record("WINSTEAM_WAYLAND=1\n"),
            "WINSTEAM_WAYLAND=1\nWINSTEAM_TOOL=new-build\n")

    def test_an_unended_last_line_is_ended_first(self):
        # Glued to it, neither setting would be read.
        self.assertEqual(
            self.record("WINSTEAM_WAYLAND=1"),
            "WINSTEAM_WAYLAND=1\nWINSTEAM_TOOL=new-build\n")


def _extract_function(name):
    """The single-line body of a `name() { ... }` helper from winsteam-game.sh.

    Sourced in isolation so the composition helpers can be exercised without
    running the launch spine around them, the way SessionOwnerTests does.
    """
    source = (ROOT / "winsteam-game.sh").read_text()
    # A one-line `name() { ...; }` or a block that closes with `}` alone on a
    # line. Try the single-line form first so it is not swallowed by the greedy
    # block form.
    single = re.search(rf'^{name}\(\) \{{.*\}}$', source, re.M)
    if single:
        return single.group(0)
    block = re.search(rf'^{name}\(\) \{{\n.*?\n\}}$', source, re.M | re.S)
    assert block, f"the {name} helper moved or changed shape"
    return block.group(0)


class ResolveGamePidTests(unittest.TestCase):
    """resolve_game_pid of winsteam-game.sh against processes the test
    starts: the cases overlay-harness.py's copy was measured with. Every
    stand-in is this Python interpreter sleeping, under an install folder
    and exe names no other process on the machine carries."""

    PYTHON = os.path.realpath(sys.executable)
    SLEEP = "import time; time.sleep(60)"

    @classmethod
    def setUpClass(cls):
        cls.FUNC = _extract_function("resolve_game_pid")

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.tag = uuid.uuid4().hex
        self.dir = f"Test Game {self.tag}"
        self.exe = f"L{self.tag[:12]}.exe"
        self.prefix = self.base / "prefix" / "pfx"
        self.prefix.mkdir(parents=True)

    def start(self, *args, program=None, cwd=None, wineprefix=None):
        """A stand-in game, once it runs as itself (not as the forked test)."""
        environment = {key: value for key, value in os.environ.items()
                       if key != "WINEPREFIX"}
        if wineprefix is not None:
            environment["WINEPREFIX"] = str(wineprefix)
        process = subprocess.Popen(
            [str(program or self.PYTHON), "-c", self.SLEEP, *args], cwd=cwd,
            env=environment, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(process.wait, 10)
        self.addCleanup(process.kill)
        cmdline = Path(f"/proc/{process.pid}/cmdline")
        deadline = time.monotonic() + 10
        while self.SLEEP.encode() not in cmdline.read_bytes():
            self.assertLess(time.monotonic(), deadline, "the stand-in never ran")
            time.sleep(0.01)
        return process

    def installed(self, folder):
        tree = self.base / "library" / "steamapps" / "common" / folder
        (tree / "Binaries").mkdir(parents=True)
        return tree / "Binaries"

    def resolve(self, exe, folder, path=None, before=""):
        script = f'{self.FUNC}\n{before}resolve_game_pid "$1" "$2"\n'
        environment = dict(os.environ, WINSTEAM_PREFIX=str(self.prefix))
        if path is not None:
            environment["PATH"] = f"{path}:{environment['PATH']}"
        result = subprocess.run(["sh", "-c", script, "_", exe, folder],
                                capture_output=True, text=True, timeout=30,
                                env=environment)
        return result.stdout.strip()

    def test_a_process_naming_the_install_folder_is_the_game(self):
        game = self.start(f"C:\\steamapps\\common\\{self.dir}\\Game.exe")

        self.assertEqual(self.resolve(self.exe, self.dir), str(game.pid))

    def test_the_shell_running_the_hunt_is_never_its_answer(self):
        # The command substitution around pgrep has the shell's own command
        # line, so a real self-match cannot be told apart: a pgrep that
        # lists 1 and then the shell stands in for one.
        stubs = self.base / "bin"
        stubs.mkdir()
        pgrep = stubs / "pgrep"
        pgrep.write_text('#!/bin/sh\necho 1\necho "$SELF"\n')
        pgrep.chmod(0o755)

        self.assertEqual(
            self.resolve("", self.dir, path=stubs,
                         before="SELF=$$; export SELF\n"),
            "1")

    def test_a_long_exe_name_is_found_by_the_15_characters_the_kernel_keeps(self):
        name = f"G{self.tag[:14]}-Win64-Shipping.exe"
        link = self.base / name
        link.symlink_to(self.PYTHON)
        game = self.start(program=link)

        self.assertEqual(self.resolve(name, ""), str(game.pid))

    def test_of_two_processes_in_the_install_folder_the_newest_wins(self):
        first = self.start(f"C:\\steamapps\\common\\{self.dir}\\Launcher.exe")
        second = self.start(f"C:\\steamapps\\common\\{self.dir}\\Game.exe")

        self.assertEqual(self.resolve(self.exe, self.dir),
                         str(max(first.pid, second.pid)))

    def test_a_game_started_by_a_relative_path_is_found_by_its_folder(self):
        # Outlast as measured: no name anywhere, argv[0] empty, and the
        # launcher gone. A process of this prefix working in the game's
        # install tree is what is left; the newest of them wins.
        tree = self.installed(self.dir)
        first = self.start(cwd=tree, wineprefix=self.prefix)
        second = self.start(cwd=tree, wineprefix=self.prefix)

        self.assertEqual(self.resolve(self.exe, self.dir),
                         str(max(first.pid, second.pid)))

    def test_a_prefix_written_with_a_trailing_slash_is_the_same_prefix(self):
        game = self.start(cwd=self.installed(self.dir),
                          wineprefix=f"{self.prefix}/")

        self.assertEqual(self.resolve(self.exe, self.dir), str(game.pid))

    def test_the_working_directory_alone_is_not_enough(self):
        # A terminal somebody opened in the game's folder is not the game.
        self.start(cwd=self.installed(self.dir))

        self.assertEqual(self.resolve(self.exe, self.dir), "")

    def test_a_longer_install_name_is_another_game(self):
        self.start(cwd=self.installed(f"{self.dir} 2"),
                   wineprefix=self.prefix)

        self.assertEqual(self.resolve(self.exe, self.dir), "")


class FlatpakPinWarningTests(unittest.TestCase):
    """Steam's Flatpak overrides beat the GPU variables chosen for a game, so
    a pin is worth a warning -- when it steers somewhere else. A pin that
    selects the card the game chose is not a conflict, and warning about it
    on every launch taught people to ignore the one that matters."""

    OVERRIDES = (
        "[Context]\n"
        "sockets=wayland;\n\n"
        "[Environment]\n"
        "MANGOHUD_CONFIG=\n"
        "__NV_PRIME_RENDER_OFFLOAD=1\n"
        "DRI_PRIME=10de:2b85\n"
        "VK_LOADER_DRIVERS_DISABLE=*radeon*,*lvp*\n"
        "VK_DRIVER_FILES=\n")

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        (self.dir / "bin").mkdir()
        flatpak = self.dir / "bin" / "flatpak"
        # --user prints the overrides; the system-wide query prints nothing.
        flatpak.write_text(
            "#!/bin/sh\n"
            'case " $* " in *" --user "*) cat "$OVERRIDES_FILE" ;; esac\n')
        flatpak.chmod(0o755)
        (self.dir / "overrides").write_text(self.OVERRIDES)
        # Stands in for winsteam_gpu.py: agrees with the pins listed in
        # AGREES (one per line), and records what it was asked.
        (self.dir / "winsteam_gpu.py").write_text(
            "import os, sys\n"
            "with open(os.environ['ASKED_FILE'], 'a') as asked:\n"
            "    asked.write(' '.join(sys.argv[1:]) + '\\n')\n"
            "agrees = os.environ.get('AGREES', '').split('\\n')\n"
            "sys.exit(0 if sys.argv[3] in agrees else 1)\n")

    def warnings(self, game_gpu, gpu_env, agrees=()):
        script = (
            f'DIR={self.dir}\n'
            'WINSTEAM_FLATPAK_APP=com.valvesoftware.Steam\n'
            'log() { echo "LOG $*"; }\n'
            f'GAME_GPU="{game_gpu}"\n'
            f'GPU_ENV="{gpu_env}"\n'
            f'{_extract_function("flatpak_pin_warnings")}\n'
            'flatpak_pin_warnings\n')
        environment = dict(os.environ)
        environment.update({
            "PATH": f"{self.dir / 'bin'}:{environment['PATH']}",
            "OVERRIDES_FILE": str(self.dir / "overrides"),
            "ASKED_FILE": str(self.dir / "asked"),
            "AGREES": "\n".join(agrees),
        })
        result = subprocess.run(["sh", "-c", script], capture_output=True,
                                text=True, timeout=30, env=environment)
        asked = self.dir / "asked"
        return result, (asked.read_text().splitlines() if asked.exists() else [])

    def test_pins_that_select_the_games_own_gpu_do_not_warn(self):
        # The case that fired twice on every launch: the game follows the
        # NVIDIA interface GPU and the overrides pin that same card.
        result, asked = self.warnings(
            "0000:01:00.0",
            "__NV_PRIME_RENDER_OFFLOAD=1 __GLX_VENDOR_LIBRARY_NAME=nvidia",
            agrees=["DRI_PRIME=10de:2b85",
                    "VK_LOADER_DRIVERS_DISABLE=*radeon*,*lvp*"])

        self.assertEqual(result.stderr, "")
        self.assertNotIn("WARNING", result.stdout)
        # A pin identical to a chosen variable needs no lookup at all.
        self.assertEqual(asked, [
            "pin-agrees 0000:01:00.0 DRI_PRIME=10de:2b85",
            "pin-agrees 0000:01:00.0 VK_LOADER_DRIVERS_DISABLE=*radeon*,*lvp*",
        ])

    def test_pins_that_steer_to_another_gpu_still_warn(self):
        # GPU=card1 (AMD) against the same overrides: the game starts on the
        # pinned NVIDIA card whatever was chosen for it.
        result, _asked = self.warnings("card1", "DRI_PRIME=pci-0000_07_00_0")

        # In the order the script asks about the variables.
        pins = ("DRI_PRIME=10de:2b85, __NV_PRIME_RENDER_OFFLOAD=1, "
                "VK_LOADER_DRIVERS_DISABLE=*radeon*,*lvp*")
        # One warning naming every pin, with one command for all of them
        # (it was a warning and a command per variable).
        self.assertEqual(result.stderr.splitlines(), [
            f"  WARNING: Steam's Flatpak overrides pin {pins}, which win "
            "over this game's GPU choice.",
            "           Remove them (flatpak override --user "
            "--unset-env=DRI_PRIME --unset-env=__NV_PRIME_RENDER_OFFLOAD "
            "--unset-env=VK_LOADER_DRIVERS_DISABLE com.valvesoftware.Steam) "
            "or set WINSTEAM_GPU_TOOL."])
        self.assertEqual(
            [l for l in result.stdout.splitlines() if l.startswith("LOG")],
            [f"LOG gpu: WARNING flatpak overrides pin {pins}; they win over "
             "'DRI_PRIME=pci-0000_07_00_0'"])

    def test_only_the_pins_that_steer_elsewhere_are_named(self):
        result, _asked = self.warnings(
            "card1", "DRI_PRIME=pci-0000_07_00_0",
            agrees=["__NV_PRIME_RENDER_OFFLOAD=1",
                    "VK_LOADER_DRIVERS_DISABLE=*radeon*,*lvp*"])

        self.assertEqual(result.stderr.count("WARNING"), 1)
        self.assertIn("overrides pin DRI_PRIME=10de:2b85, which win",
                      result.stderr)
        self.assertIn("--user --unset-env=DRI_PRIME com.valvesoftware.Steam)",
                      result.stderr)
        self.assertNotIn("__NV_PRIME", result.stderr)

    def test_an_empty_override_is_not_a_pin(self):
        result, asked = self.warnings("card1", "DRI_PRIME=pci-0000_07_00_0",
                                      agrees=["__NV_PRIME_RENDER_OFFLOAD=1",
                                              "DRI_PRIME=10de:2b85",
                                              "VK_LOADER_DRIVERS_DISABLE=*radeon*,*lvp*"])

        self.assertEqual(result.stderr, "")
        self.assertFalse([line for line in asked if "VK_DRIVER_FILES" in line])


class FlatpakRemovedVariableTests(unittest.TestCase):
    """The launch script names the variables Steam's Flatpak overrides remove."""

    USER = (
        "[Context]\n"
        "sockets=wayland;\n"
        "unset-environment=MANGOHUD_CONFIG;VK_DRIVER_FILES;\n\n"
        "[Environment]\n"
        "MANGOHUD_CONFIG=\n"
        "TZ=\n"
        "PROTON_LOG=1\n"
        "VK_DRIVER_FILES=\n")

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        (self.dir / "bin").mkdir()
        flatpak = self.dir / "bin" / "flatpak"
        # The user's overrides for --user, the system-wide ones without it.
        flatpak.write_text(
            "#!/bin/sh\n"
            'case " $* " in\n'
            '    *" --user "*) cat "$USER_FILE" ;;\n'
            '    *) cat "$SYSTEM_FILE" ;;\n'
            "esac\n")
        flatpak.chmod(0o755)

    def warnings(self, names, user=USER, system=""):
        (self.dir / "user").write_text(user)
        (self.dir / "system").write_text(system)
        script = (
            'WINSTEAM_FLATPAK_APP=com.valvesoftware.Steam\n'
            'log() { echo "LOG $*"; }\n'
            f'{_extract_function("flatpak_env_warnings")}\n'
            f'flatpak_env_warnings "{names}"\n')
        environment = dict(os.environ)
        environment.update({
            "PATH": f"{self.dir / 'bin'}:{environment['PATH']}",
            "USER_FILE": str(self.dir / "user"),
            "SYSTEM_FILE": str(self.dir / "system"),
        })
        return subprocess.run(["sh", "-c", script], capture_output=True,
                              text=True, timeout=30, env=environment)

    def test_a_variable_the_overrides_unset_is_named_once(self):
        result = self.warnings("MANGOHUD=1 MANGOHUD_CONFIG=fps,frametime")

        self.assertEqual(result.stderr.splitlines(), [
            "  WARNING: Steam's Flatpak overrides remove MANGOHUD_CONFIG on "
            "the way in: the game starts without what is set here.",
            "           Delete the name from the [Environment] and "
            "unset-environment lines of the override file (flatpak override "
            "--user --show com.valvesoftware.Steam prints it), or use "
            "Flatseal."])
        self.assertEqual(result.stdout.splitlines(),
                         ["LOG env: WARNING flatpak overrides remove "
                          "MANGOHUD_CONFIG"])

    def test_an_empty_assignment_alone_removes_it_too(self):
        # TZ is in no unset-environment line: its empty value is the removal.
        result = self.warnings("TZ=UTC")

        self.assertIn("overrides remove TZ on the way in", result.stderr)

    def test_an_unset_line_alone_removes_it_too(self):
        result = self.warnings(
            "SDL_VIDEODRIVER=x11",
            user="[Context]\nunset-environment=TZ;SDL_VIDEODRIVER;\n")

        self.assertIn("overrides remove SDL_VIDEODRIVER on the way in",
                      result.stderr)

    def test_every_removed_name_goes_into_one_warning_in_the_order_set(self):
        result = self.warnings("TZ=UTC DXVK_HUD=fps MANGOHUD_CONFIG=fps TZ=EST")

        self.assertEqual(result.stderr.count("WARNING"), 1)
        self.assertIn("overrides remove TZ, MANGOHUD_CONFIG on the way in",
                      result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         ["LOG env: WARNING flatpak overrides remove TZ, "
                          "MANGOHUD_CONFIG"])

    def test_a_variable_the_overrides_leave_alone_says_nothing(self):
        result = self.warnings("DXVK_HUD=fps MANGOHUD=1")

        self.assertEqual((result.stderr, result.stdout), ("", ""))

    def test_a_variable_the_overrides_give_a_value_is_not_a_removal(self):
        result = self.warnings("PROTON_LOG=0")

        self.assertEqual((result.stderr, result.stdout), ("", ""))

    def test_a_name_inside_a_removed_name_is_another_variable(self):
        result = self.warnings(
            "CONFIG=1 MANGOHUD_CONFIGFILE=/tmp/m.conf HUD_CONFIG=1 FILES=1")

        self.assertEqual((result.stderr, result.stdout), ("", ""))

    def test_a_word_that_sets_nothing_is_not_looked_up(self):
        result = self.warnings("TZ MANGOHUD_CONFIG")

        self.assertEqual((result.stderr, result.stdout), ("", ""))

    def test_the_system_wide_overrides_count_when_the_users_say_nothing(self):
        result = self.warnings(
            "TZ=UTC", user="[Context]\nsockets=wayland;\n",
            system="[Context]\nunset-environment=TZ;\n")

        self.assertIn("overrides remove TZ on the way in", result.stderr)

    def test_the_users_value_beats_a_system_wide_removal(self):
        result = self.warnings(
            "TZ=UTC", user="[Environment]\nTZ=Europe/Paris\n",
            system="[Environment]\nTZ=\n")

        self.assertEqual((result.stderr, result.stdout), ("", ""))

    def test_no_overrides_at_all_say_nothing(self):
        result = self.warnings("TZ=UTC MANGOHUD_CONFIG=fps", user="")

        self.assertEqual((result.stderr, result.stdout), ("", ""))


class FlatpakRemovedVariableCallTests(unittest.TestCase):
    """The launch script asks for a Flatpak Steam only, before it adds variables of its own."""

    SOURCE = (ROOT / "winsteam-game.sh").read_text()
    BLOCK = re.search(
        r'^if [^\n]*\n    flatpak_env_warnings .*?^fi$', SOURCE, re.M | re.S)

    def asked(self, **environment):
        script = ('flatpak_env_warnings() { echo "ASKED $#: $1"; }\n'
                  + self.BLOCK.group(0))
        env = {"PATH": os.environ["PATH"], "GAME_ENV": "MANGOHUD_CONFIG=fps"}
        env.update(environment)
        return subprocess.run(["sh", "-c", script], capture_output=True,
                              text=True, timeout=30, env=env).stdout

    def test_a_flatpak_steam_is_asked_about_the_games_and_the_global_names(self):
        self.assertIsNotNone(self.BLOCK)
        out = self.asked(WINSTEAM_FLATPAK="1", WINSTEAM_GLOBAL_ENV="TZ=UTC")

        self.assertEqual(out, "ASKED 1: MANGOHUD_CONFIG=fps TZ=UTC\n")

    def test_a_native_steam_is_not_asked(self):
        self.assertEqual(self.asked(WINSTEAM_FLATPAK="0"), "")
        self.assertEqual(self.asked(), "")

    def test_it_asks_before_the_script_adds_variables_of_its_own(self):
        at = self.SOURCE.index(self.BLOCK.group(0))

        self.assertGreater(at, self.SOURCE.index('GAME_ENV=$(conf_field ENV'))
        for own in ('GAME_ENV="$GAME_ENV $(gamemode_preload',
                    'GAME_ENV="$GAME_ENV $GPU_ENV"'):
            with self.subTest(added=own):
                self.assertLess(at, self.SOURCE.index(own))


class StopWaitsForOwnerTests(unittest.TestCase):
    """winsteam-stop.sh reported "stopped" up to ten seconds before the launch
    that owned the session had put HDR and the GPU profile back. It now ends
    that launch's sleep and waits for its token to go.

    Only that step is run here: the rest of the script signals every
    run-winsteam-safe.sh on the machine, which a test must never do."""

    STEP = None

    @classmethod
    def setUpClass(cls):
        source = (ROOT / "winsteam-stop.sh").read_text()
        match = re.search(
            r'^OWNER_FILE=.*?(?=^echo "Windows Steam is stopped\."$)',
            source, re.M | re.S)
        assert match, "the wait-for-owner step moved"
        cls.STEP = match.group(0)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.state = self.dir / "state"
        self.state.mkdir()
        self.token = self.state / "session-owner"
        (self.dir / "stop-step.sh").write_text(
            f'WINSTEAM_STATE="{self.state}"\n'
            'log() { echo "LOG $*"; }\n'
            # What the real script computes: itself and its ancestors.
            'ANCESTORS=" $$ $PPID "\n'
            f'{self.STEP}\n'
            'echo DONE\n')

    def owner(self, body, stderr=None):
        """A stand-in for a launch: a script named winsteam-game.sh that
        claims the token, then runs `body`."""
        script = self.dir / "winsteam-game.sh"
        script.write_text(
            f'printf "%s" "$$" > "{self.token}"\n'
            f': > "{self.dir / "claimed"}"\n'
            f'{body}\n')
        process = subprocess.Popen(["sh", str(script)],
                                   stdout=subprocess.PIPE, stderr=stderr,
                                   text=True)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        deadline = time.monotonic() + 10
        while not (self.dir / "claimed").exists():
            assert time.monotonic() < deadline, "the stand-in never started"
            time.sleep(0.05)
        return process

    def stop(self, **extra):
        environment = dict(os.environ)
        environment.pop("WINSTEAM_STOP_OWNER_WAIT", None)
        environment.update(extra)
        started = time.monotonic()
        result = subprocess.run(["sh", str(self.dir / "stop-step.sh")],
                                capture_output=True, text=True, timeout=40,
                                env=environment)
        return result.stdout, time.monotonic() - started

    def test_it_returns_once_the_owner_has_finished_its_teardown(self):
        # The owner sleeps as the real one does between looks at the client,
        # then restores things and drops its token.
        self.owner(f'sleep 30\n: > "{self.dir / "restored"}"\n'
                   f'rm -f "{self.token}"')

        output, seconds = self.stop()

        self.assertIn("restoring the display and GPU settings", output)
        self.assertIn("finished its teardown", output)
        self.assertIn("DONE", output)
        self.assertTrue((self.dir / "restored").exists())
        self.assertFalse(self.token.exists())
        # Its sleep was ended; nobody waited thirty seconds for it.
        self.assertLess(seconds, 10)

    def test_an_owner_that_does_not_finish_is_reported_not_waited_on(self):
        self.owner("while :; do sleep 30; done")

        output, seconds = self.stop(WINSTEAM_STOP_OWNER_WAIT="2")

        self.assertIn("has not finished restoring them yet", output)
        self.assertIn("DONE", output)
        self.assertLess(seconds, 10)

    def test_a_token_left_by_a_dead_launch_is_not_waited_for(self):
        finished = subprocess.Popen(["true"])
        finished.wait()
        self.token.write_text(str(finished.pid))

        output, seconds = self.stop()

        self.assertNotIn("restoring", output)
        self.assertIn("DONE", output)
        self.assertLess(seconds, 3)

    def test_a_token_whose_pid_is_some_other_program_is_not_waited_for(self):
        bystander = subprocess.Popen(["sleep", "30"])
        self.addCleanup(bystander.wait)
        self.addCleanup(bystander.kill)
        self.token.write_text(str(bystander.pid))

        output, _seconds = self.stop()

        self.assertNotIn("restoring", output)
        self.assertIsNone(bystander.poll())

    def test_no_token_means_nothing_to_wait_for(self):
        output, seconds = self.stop()

        self.assertEqual(output.strip(), "DONE")
        self.assertLess(seconds, 3)

    GAME = (ROOT / "winsteam-game.sh").read_text()

    def launch_waits(self):
        """winsteam-game.sh's own wait helper and its last loop, the one a
        launch sits in while the game runs."""
        nap = re.search(r'^nap\(\) \{.*\}$', self.GAME, re.M)
        hold = re.search(r'^while client_running; do .*; done$', self.GAME,
                         re.M)
        assert nap and hold, "the waits of winsteam-game.sh moved"
        return nap.group(0), hold.group(0)

    def test_ending_the_launchs_wait_puts_nothing_in_its_output(self):
        """The shell reports a child that died of a signal, and the launch's
        output is the launcher's Run Log: every stop ended it with
        "Terminated  sleep 10"."""
        nap, hold = self.launch_waits()
        gone = self.dir / "client-gone"
        process = self.owner(
            f'{nap}\n'
            f'client_running() {{ [ ! -e "{gone}" ]; }}\n'
            f'{hold}\n'
            f'echo "client exited"\nrm -f "{self.token}"',
            stderr=subprocess.STDOUT)
        # The stop script has just taken the client down.
        gone.touch()

        output, seconds = self.stop()
        said, _ = process.communicate(timeout=20)

        self.assertIn("finished its teardown", output)
        self.assertLess(seconds, 10)
        self.assertEqual(said, "client exited\n")

    def test_the_stand_in_would_show_the_report_without_the_helper(self):
        """The check above is only worth something if this shell does report
        a plain sleep that is ended."""
        _nap, hold = self.launch_waits()
        gone = self.dir / "client-gone"
        process = self.owner(
            f'client_running() {{ [ ! -e "{gone}" ]; }}\n'
            f'{hold.replace("nap ", "sleep ")}\n'
            f'rm -f "{self.token}"',
            stderr=subprocess.STDOUT)
        gone.touch()

        self.stop()
        said, _ = process.communicate(timeout=20)

        self.assertIn("Terminated", said)

    def test_every_wait_of_a_launch_goes_through_the_helper(self):
        """The stop script ends whichever sleep the launch is in: the one
        after the client came up as much as the last loop."""
        nap, _hold = self.launch_waits()
        spine = self.GAME.split(nap, 1)[1]
        bare = [line for line in spine.splitlines()
                if not line.lstrip().startswith("#")
                and re.search(r'(^|[;&|({]\s*|\bdo\s+|\bthen\s+)sleep\s',
                              line.strip())]

        self.assertEqual(bare, [])
        self.assertGreaterEqual(len(re.findall(r'\bnap \d', spine)), 7)
        # And nothing waits before the helper exists.
        self.assertNotRegex(self.GAME.split(nap, 1)[0], r'(?m)^[^#\n]*\bnap \d')

    def test_a_launch_stopping_the_old_session_does_not_wait_for_itself(self):
        # FORCE_RESTART: winsteam-game.sh has already claimed the token when
        # it calls the stop script, and is nowhere near its own teardown.
        process = self.owner(f'sh "{self.dir / "stop-step.sh"}"')

        output, _error = process.communicate(timeout=20)

        self.assertNotIn("restoring", output)
        self.assertIn("DONE", output)


class ConfFieldTests(unittest.TestCase):
    """conf_field reads one value out of a game's config section."""

    @classmethod
    def setUpClass(cls):
        cls.FUNC = _extract_function("conf_field")

    def field(self, key, section):
        script = f'{self.FUNC}\nconf_field {key} "$1"'
        return subprocess.run(["sh", "-c", script, "sh", section],
                              capture_output=True, text=True,
                              timeout=10).stdout

    def test_a_present_key_yields_its_value_verbatim(self):
        section = "ENV=DXVK_HDR=1 MANGOHUD=1\nNAME=Half-Life 2"
        self.assertEqual(self.field("ENV", section), "DXVK_HDR=1 MANGOHUD=1\n")

    def test_a_missing_key_yields_nothing(self):
        self.assertEqual(self.field("GPU", "ENV=x\nNAME=y"), "")

    def test_only_the_first_assignment_of_a_key_is_taken(self):
        # GamesConf takes the last write, but the section handed here is already
        # deduplicated; a stray second line must not shadow the first.
        self.assertEqual(self.field("HDR", "HDR=DP-1\nHDR=DP-2"), "DP-1\n")

    def test_a_value_is_not_matched_mid_line(self):
        # The anchor is the start of a line, so ENV= inside another value is
        # not mistaken for the ENV key.
        self.assertEqual(self.field("ENV", "NAME=game with ENV=trap"), "")


class HdrPrimaryMonitorTests(unittest.TestCase):
    """An HDR10 swapchain only comes up as HDR10 on Wine's primary monitor on
    the supported build, so the first output that was switched to HDR
    becomes the session's primary monitor unless something already chose
    one. The first one switched, not the first one ticked: an output the
    switch passes over is not one Wine can be told to open a game on."""

    SOURCE = (ROOT / "winsteam-game.sh").read_text()

    def block(self):
        """From `hdr enable` to the start of the client: the switch, then
        the choice that reads what it said."""
        start = self.SOURCE.index('\nhdr enable "$GAME_HDR"\n')
        end = self.SOURCE.index("\n# --- start the client with this game's "
                                "environment", start)
        return self.SOURCE[start:end]

    def _run(self, hdr, said="", game_env="", **environment):
        """`said` is what the HDR switch printed for this launch."""
        script = (
            "log() { :; }\n"
            + _extract_function("hdr_accepted") + "\n"
            # The switch itself, standing in: it leaves what it printed
            # where the real hdr() does.
            + "hdr() { HDR_SAID=$SAID; }\n"
            # The record of what was switched goes nowhere here.
            f"GAME_HDR='{hdr}'\nGAME_ENV='{game_env}'\nHDR_FILE=/dev/null\n"
            + self.block()
            + "\nprintf 'ENV=%s\\n' \"$GAME_ENV\"\n")
        env = {"PATH": os.environ["PATH"], "SAID": said}
        env.update(environment)
        result = subprocess.run(["sh", "-c", script], capture_output=True,
                                text=True, timeout=30, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    ON = "HDR enabled on {} (with wide colour gamut)"

    def test_the_first_output_switched_becomes_the_primary_monitor(self):
        out = self._run("DP-2,HDMI-A-1", said="\n".join(
            [self.ON.format("DP-2"), self.ON.format("HDMI-A-1")]))

        self.assertIn("ENV= WAYLANDDRV_PRIMARY_MONITOR=DP-2 DXVK_HDR=1\n", out)
        self.assertIn("hdr: DP-2 is the primary monitor for this session", out)

    def test_an_output_the_switch_passed_over_is_not_made_primary(self):
        # Ticked first, and a capture device: the game was told to open on
        # a monitor Wine may not have.
        out = self._run("HDMI-A-3,DP-2", said="\n".join([
            "WARNING: output 'HDMI-A-3' is connected, but the desktop does "
            "not use it, skipping",
            self.ON.format("DP-2")]))

        self.assertIn("ENV= WAYLANDDRV_PRIMARY_MONITOR=DP-2 DXVK_HDR=1\n", out)
        self.assertNotIn("HDMI-A-3 is the primary", out)

    def test_with_no_output_switched_the_choice_is_left_to_the_desktop(self):
        for said in (
                "WARNING: output 'HDMI-A-3' is connected, but the desktop "
                "does not use it, skipping",
                "could not enable HDR on DP-2: no KScreen backend",
                ""):
            with self.subTest(said=said):
                out = self._run("HDMI-A-3", said=said)

                self.assertIn("ENV=\n", out)
                self.assertIn("no output was switched to HDR, the primary "
                              "monitor is left to the desktop", out)

    def test_the_switch_runs_before_the_choice_is_made(self):
        block = self.block()

        self.assertTrue(block.startswith('\nhdr enable "$GAME_HDR"\n'))
        self.assertIn('hdr_accepted "${HDR_SAID:-}"', block)
        # And nowhere is the first ticked output taken unseen any more.
        self.assertNotIn("${GAME_HDR%%,*}", self.SOURCE)

    def test_no_hdr_output_changes_nothing(self):
        out = self._run("")

        self.assertEqual(out, "ENV=\n")

    def test_an_explicit_primary_monitor_wins(self):
        for kwargs in (
                {"game_env": "A=1 WAYLANDDRV_PRIMARY_MONITOR=DP-1"},
                {"WINSTEAM_GLOBAL_ENV": "WAYLANDDRV_PRIMARY_MONITOR=DP-1"},
                {"WAYLANDDRV_PRIMARY_MONITOR": "DP-1"},
                {"WAYLANDDRV_PRIMARY_MONITOR": ""}):
            with self.subTest(**kwargs):
                out = self._run("DP-2", said=self.ON.format("DP-2"), **kwargs)

                self.assertNotIn("WAYLANDDRV_PRIMARY_MONITOR=DP-2", out)
                self.assertNotIn("is the primary monitor", out)
                self.assertNotIn("left to the desktop", out)

    def test_the_real_switch_leaves_what_it_printed_for_the_choice(self):
        """hdr() itself, with a stand-in for the Python tool."""
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "winsteam_hdr.py").write_text(
                "import sys\n"
                "print('WARNING: output \\'HDMI-A-3\\' is connected, but "
                "the desktop does not use it, skipping')\n"
                "print('HDR ' + sys.argv[1] + 'd on DP-2 (with wide colour "
                "gamut)')\n")
            script = (
                "log() { :; }\n"
                f"DIR='{directory}'\nLOG=/dev/null\nGAME_HDR='HDMI-A-3,DP-2'\n"
                + _extract_function("hdr") + "\n"
                + _extract_function("hdr_accepted") + "\n"
                + 'hdr enable "$GAME_HDR" >/dev/null\nhdr_accepted "$HDR_SAID"\n')
            result = subprocess.run(["sh", "-c", script], capture_output=True,
                                    text=True, timeout=30)

        self.assertEqual(result.stdout, "DP-2\n", result.stderr)

    def test_the_line_it_reads_is_the_one_the_hdr_tool_prints(self):
        """Both ends of the sentence, so neither can change alone: the real
        tool's output for two outputs, one of them refused, read by the
        launch script's own helper."""
        import contextlib
        import io
        import json as json_module
        from unittest.mock import patch

        import winsteam.display as display
        import winsteam.gpu as gpu
        import winsteam_hdr

        def edid():
            base = bytearray(128)
            base[0:8] = bytes([0, 255, 255, 255, 255, 255, 255, 0])
            base[126] = 1
            base[127] = (-sum(base[:127])) & 0xFF
            cta = bytearray(128)
            payload = bytes([(7 << 5) | 3, 0x06, 0x0E, 0x01])
            cta[0], cta[1], cta[2] = 0x02, 0x03, 4 + len(payload)
            cta[4:4 + len(payload)] = payload
            cta[127] = (-sum(cta[:127])) & 0xFF
            return bytes(base) + bytes(cta)

        def run(cmd, **_kwargs):
            reply = json_module.dumps({"outputs": [
                {"name": "DP-2", "enabled": True, "hdr": False},
                {"name": "DP-1", "enabled": True, "hdr": False}]})
            return subprocess.CompletedProcess(
                cmd, 0, reply if list(cmd)[1:] == ["-j"] else "", "")

        with tempfile.TemporaryDirectory() as directory:
            for name in ("card1-DP-1", "card1-DP-2", "card3-HDMI-A-3"):
                connector = Path(directory, name)
                connector.mkdir()
                (connector / "status").write_text("connected\n")
                (connector / "edid").write_bytes(edid())
            said = io.StringIO()
            with patch.object(gpu, "DRM", Path(directory)), \
                    patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "KDE"},
                               clear=True), \
                    patch("shutil.which", side_effect=lambda name, *a, **k:
                          "/usr/bin/" + name), \
                    patch.object(display.subprocess, "run", side_effect=run), \
                    contextlib.redirect_stdout(said):
                code = winsteam_hdr.main(
                    ["winsteam_hdr.py", "enable", "HDMI-A-3,DP-2,DP-1"])

        self.assertEqual(code, 1)        # one of the three was refused
        self.assertIn("HDMI-A-3", said.getvalue())
        script = (_extract_function("hdr_accepted")
                  + '\nhdr_accepted "$SAID"\n')
        result = subprocess.run(
            ["sh", "-c", script], capture_output=True, text=True, timeout=30,
            env={"PATH": os.environ["PATH"], "SAID": said.getvalue()})

        self.assertEqual(result.stdout, "DP-2\n", said.getvalue())



class HdrToldToTheGameTests(unittest.TestCase):
    """A game that asks whether HDR is on is told so once an output of the launch is in HDR."""

    SOURCE = HdrPrimaryMonitorTests.SOURCE
    ON = HdrPrimaryMonitorTests.ON
    block = HdrPrimaryMonitorTests.block
    _run = HdrPrimaryMonitorTests._run
    SAYS = "hdr: DXVK_HDR=1 for this session"
    ALREADY = "HDR already on DP-2, left as it is"

    def test_an_output_in_hdr_adds_the_variable(self):
        for said in (self.ON.format("DP-2"), self.ALREADY):
            with self.subTest(said=said):
                out = self._run("DP-2", said=said)
                self.assertIn(" DXVK_HDR=1\n", out)
                self.assertIn(self.SAYS, out)

    def test_no_output_in_hdr_adds_nothing(self):
        for hdr, said in (("", ""), ("HDMI-A-3", "WARNING: output 'HDMI-A-3' is not present, skipping"),
                          ("DP-2", "could not enable HDR on DP-2: no reply")):
            with self.subTest(hdr=hdr, said=said):
                out = self._run(hdr, said=said)
                self.assertNotIn("DXVK_HDR", out)

    def test_a_choice_already_made_is_left_alone(self):
        for kwargs in ({"game_env": "A=1 DXVK_HDR=0"}, {"game_env": "DXVK_NO_HDR=1"},
                       {"WINSTEAM_GLOBAL_ENV": "DXVK_NO_HDR=1"}, {"WINSTEAM_GLOBAL_ENV": "DXVK_HDR=1 B=2"},
                       {"DXVK_HDR": "0"}, {"DXVK_NO_HDR": "1"}, {"DXVK_HDR": ""}):
            with self.subTest(**kwargs):
                out = self._run("DP-2", said=self.ON.format("DP-2"), **kwargs)
                self.assertNotIn(self.SAYS, out)
                self.assertEqual(out.count("DXVK_HDR=1"), "DXVK_HDR=1" in kwargs.get("game_env", ""))

    def test_a_name_that_only_ends_like_it_does_not_count(self):
        out = self._run("DP-2", said=self.ON.format("DP-2"), game_env="MY_DXVK_HDR=0")
        self.assertIn("ENV=MY_DXVK_HDR=0 WAYLANDDRV_PRIMARY_MONITOR=DP-2 DXVK_HDR=1\n", out)

    def test_it_is_added_when_the_primary_monitor_was_chosen_elsewhere(self):
        out = self._run("DP-2", said=self.ON.format("DP-2"), WAYLANDDRV_PRIMARY_MONITOR="DP-1")
        self.assertIn("ENV= DXVK_HDR=1\n", out)
        self.assertIn(self.SAYS, out)

class WrapperSessionStepsTests(unittest.TestCase):
    """Two things run-winsteam-safe.sh settles before every start of the
    client, cut from the script: the monitor Wine is told to open on, and
    the launch options WinSteam wrote for games whose arguments are gone."""

    SOURCE = (ROOT / "run-winsteam-safe.sh").read_text()

    def cut(self, first, last):
        start = self.SOURCE.index(first)
        end = self.SOURCE.index(last, start)
        return self.SOURCE[start:end]

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.asked = self.home / "asked"

    def tool(self, name, body):
        (self.home / name).write_text(
            "import sys\n"
            f"open({str(self.asked)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
            + body)

    def run_step(self, step, tail, **environment):
        env = {"PATH": os.environ["PATH"], "WINSTEAM_HOME": str(self.home)}
        env.update(environment)
        result = subprocess.run(["sh", "-uc", step + "\n" + tail],
                                capture_output=True, text=True, timeout=30,
                                env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        asked = self.asked.read_text().split("\n")[:-1] \
            if self.asked.exists() else []
        return result.stdout, asked

    # -- the primary monitor ------------------------------------------------
    def primary(self, **environment):
        step = self.cut('PRIMARY_WHY="left to Wine',
                        "# --- launch options WinSteam wrote")
        report = re.search(r'^echo "primary monitor: .*$', self.SOURCE, re.M)
        assert report, "the wrapper no longer says which monitor it chose"
        return self.run_step(
            step,
            report.group(0) + "\n"
            'printf "EXPORTED=%s\\n" "$(sh -c \'printf %s '
            '"${WAYLANDDRV_PRIMARY_MONITOR-unset}"\')"\n',
            **environment)

    def test_the_desktops_primary_monitor_is_passed_to_the_session(self):
        self.tool("winsteam_hdr.py", "print('DP-2')\n")

        out, asked = self.primary()

        self.assertEqual(asked, ["primary"])
        # Exported: the client is a child, in Steam's runtime.
        self.assertIn("EXPORTED=DP-2\n", out)
        self.assertIn("primary monitor: DP-2 (the desktop's primary monitor)",
                      out)

    def test_a_desktop_that_names_none_leaves_the_choice_to_wine(self):
        for body in ("sys.exit(1)\n", "pass\n", "print('DP-2'); sys.exit(1)\n",
                     "raise SystemExit('no display module')\n"):
            with self.subTest(body=body):
                self.tool("winsteam_hdr.py", body)

                out, _asked = self.primary()

                self.assertIn("EXPORTED=unset\n", out)
                self.assertIn("primary monitor: <none> (left to Wine: the "
                              "desktop names none)", out)

    def test_a_monitor_already_chosen_for_the_session_is_not_asked_about(self):
        # winsteam-game.sh puts a game's own value and the HDR output here.
        self.tool("winsteam_hdr.py", "print('DP-2')\n")
        for value in ("DP-1", ""):
            with self.subTest(value=value):
                out, asked = self.primary(WAYLANDDRV_PRIMARY_MONITOR=value)

                self.assertEqual(asked, [])
                self.assertIn(f"EXPORTED={value}\n", out)
                self.assertIn(f"primary monitor: {value} (set for this "
                              "session)", out)

    def test_one_set_in_the_global_environment_is_left_to_apply(self):
        self.tool("winsteam_hdr.py", "print('DP-2')\n")

        out, asked = self.primary(
            WINSTEAM_GLOBAL_ENV="MANGOHUD=1 WAYLANDDRV_PRIMARY_MONITOR=DP-1")

        self.assertEqual(asked, [])
        # Not exported here: the global environment is applied inside.
        self.assertIn("EXPORTED=unset\n", out)
        self.assertIn("(set in the global environment)", out)

    def test_a_global_variable_that_only_looks_alike_does_not_count(self):
        self.tool("winsteam_hdr.py", "print('DP-2')\n")

        out, asked = self.primary(
            WINSTEAM_GLOBAL_ENV="NOT_WAYLANDDRV_PRIMARY_MONITOR=DP-1")

        self.assertEqual(asked, ["primary"])
        self.assertIn("EXPORTED=DP-2\n", out)

    def test_the_monitor_is_settled_before_the_client_is_started(self):
        chosen = self.SOURCE.index('export WAYLANDDRV_PRIMARY_MONITOR="$_mon"')
        started = self.SOURCE.index("winsteam_run_shell '")

        self.assertLess(chosen, started)

    # -- launch options -----------------------------------------------------
    def reconcile(self, client_up):
        step = self.cut("if ! client_running; then\n    python3 "
                        '"$WINSTEAM_HOME/winsteam_launchopts.py" reconcile',
                        "\nwinsteam_own_appcache\n")
        return self.run_step(
            "client_running() { [ \"$CLIENT_UP\" = 1 ]; }\n" + step,
            "echo AFTER\n", CLIENT_UP="1" if client_up else "0")

    def test_written_launch_options_are_looked_over_before_a_start(self):
        self.tool("winsteam_launchopts.py",
                  "print('440: its arguments were emptied')\n")

        out, asked = self.reconcile(client_up=False)

        self.assertEqual(asked, ["reconcile"])
        self.assertEqual(out, "launch options: 440: its arguments were "
                              "emptied\nAFTER\n")

    def test_they_are_not_touched_while_a_client_is_up(self):
        # This start then only hands over to the running client, which
        # would write its own copy of the file back.
        self.tool("winsteam_launchopts.py", "print('should not run')\n")

        out, asked = self.reconcile(client_up=True)

        self.assertEqual((out, asked), ("AFTER\n", []))

    def test_a_tool_that_fails_is_shown_and_does_not_stop_the_start(self):
        self.tool("winsteam_launchopts.py",
                  "print('no \"apps\" block', file=sys.stderr)\nsys.exit(1)\n")

        out, _asked = self.reconcile(client_up=False)

        self.assertEqual(out, 'launch options: no "apps" block\nAFTER\n')

    def test_the_options_are_settled_before_the_client_is_started(self):
        settled = self.SOURCE.index("winsteam_launchopts.py\" reconcile")
        started = self.SOURCE.index("winsteam_run_shell '")

        self.assertLess(settled, started)

    def test_a_launch_writes_its_arguments_through_the_noting_command(self):
        game = (ROOT / "winsteam-game.sh").read_text()

        self.assertIn('winsteam_launchopts.py" args "$APPID" "$GAME_ARGS"',
                      game)
        self.assertNotIn('winsteam_launchopts.py" set ', game)


class GamemodePreloadTests(unittest.TestCase):
    """gamemode_preload builds the LD_PRELOAD that registers a game."""

    @classmethod
    def setUpClass(cls):
        cls.FUNC = _extract_function("gamemode_preload")

    def preload(self, current):
        script = f'{self.FUNC}\ngamemode_preload "$1"'
        return subprocess.run(["sh", "-c", script, "sh", current],
                              capture_output=True, text=True,
                              timeout=10).stdout

    def test_with_nothing_preloaded_it_sets_the_library_alone(self):
        self.assertEqual(self.preload(""), "LD_PRELOAD=libgamemodeauto.so.0")

    def test_an_existing_preload_is_kept_and_appended_to(self):
        self.assertEqual(
            self.preload("/opt/thing.so"),
            "LD_PRELOAD=/opt/thing.so:libgamemodeauto.so.0")


class GameHelperCallTests(unittest.TestCase):
    """winsteam-game.sh runs its Python helpers with python3, so a helper
    that lost its exec bit (a copied tree, an unpacked archive) still runs.
    Behind an -x guard such a helper was skipped without a word: the
    renderer was never prepared, and the overlay never came up. The
    stand-ins here are mode 644 and write down how they were called."""

    SOURCE = (ROOT / "winsteam-game.sh").read_text()

    def block(self, helper):
        match = re.search(
            rf'^if [^\n]*"\$DIR/{re.escape(helper)}" \]; then$.*?^fi$',
            self.SOURCE, re.M | re.S)
        assert match, f"the {helper} block moved or changed shape"
        return match.group(0)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.calls = self.dir / "calls"
        self.log = self.dir / "log"

    def helper(self, name, body=""):
        path = self.dir / name
        path.write_text(
            "import os, sys\n"
            f"open({str(self.calls)!r}, 'a').write("
            "' '.join(sys.argv[1:]) + '\\n')\n" + body)
        path.chmod(0o644)

    def run_block(self, helper, tail, **environment):
        env = {"PATH": os.environ["PATH"], "DIR": str(self.dir),
               "APPID": "105600", "LOG": str(self.log),
               "TMPDIR": str(self.dir)}
        env.update(environment)
        script = ('log() { echo "LOG $*" >> "$LOG"; }\n'
                  + self.block(helper) + "\n" + tail)
        result = subprocess.run(["sh", "-uc", script], capture_output=True,
                                text=True, timeout=30, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls.read_text() if self.calls.exists() else ""
        log = self.log.read_text() if self.log.exists() else ""
        return result, calls, log

    def test_a_renderer_helper_without_its_exec_bit_still_prepares(self):
        self.helper("winsteam_renderer.py",
                    "print('helper said this', file=sys.stderr)\n"
                    "print('DXVK_HUD=1')\n"
                    "print('GAME_ENV_SEEN=' + "
                    "os.environ['WINSTEAM_GAME_ENV'].replace(' ', '_'))\n")

        result, calls, log = self.run_block(
            "winsteam_renderer.py", 'printf "GAME_ENV=%s\\n" "$GAME_ENV"\n',
            GAME_ENV="A=1 B=2", GAME_RENDERER="dxvk")

        self.assertEqual(calls, "prepare 105600 dxvk\n")
        self.assertIn("GAME_ENV=A=1 B=2 DXVK_HUD=1 GAME_ENV_SEEN=A=1_B=2\n",
                      result.stdout)
        self.assertIn("helper said this\n", result.stdout)
        self.assertEqual(log, "helper said this\n")

    def test_a_missing_renderer_helper_is_said_and_logged(self):
        result, calls, log = self.run_block(
            "winsteam_renderer.py", 'printf "GAME_ENV=%s\\n" "$GAME_ENV"\n',
            GAME_ENV="A=1", GAME_RENDERER="")

        self.assertEqual(calls, "")
        self.assertEqual(result.stdout, "GAME_ENV=A=1\n")
        self.assertEqual(log,
                         "LOG renderer: winsteam_renderer.py missing, "
                         "not prepared\n")
        self.assertIn("winsteam_renderer.py is missing", result.stderr)

    def test_a_launch_options_helper_without_its_exec_bit_still_sets_them(self):
        self.helper("winsteam_launchopts.py")

        result, calls, log = self.run_block(
            "winsteam_launchopts.py", "", GAME_ARGS="-novid -high",
            running="0")

        self.assertEqual(calls, "args 105600 -novid -high\n")
        self.assertEqual(result.stdout, "  args: launch options set\n")
        self.assertIn("LOG args set: -novid -high\n", log)

    def test_no_helper_is_run_through_its_exec_bit(self):
        for helper in ("winsteam_renderer.py", "winsteam_launchopts.py",
                       "winsteam_linux_mapping.py"):
            with self.subTest(helper=helper):
                block = self.block(helper)
                self.assertNotIn(f'-x "$DIR/{helper}"', block)
                calls = re.findall(rf'^\s*(.*)"\$DIR/{re.escape(helper)}" '
                                   r'(?!\])', block, re.M)
                self.assertTrue(calls, block)
                for call in calls:
                    self.assertTrue(call.endswith("python3 "), call)


if __name__ == "__main__":
    unittest.main()
