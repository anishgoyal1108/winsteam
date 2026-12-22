"""The PKGBUILD's fields, the install manifest, and the file set every install route stages."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests import _manifest as manifest
from tests import _packages as packages

ROOT = Path(__file__).resolve().parent.parent
PKGBUILD = (ROOT / "PKGBUILD").read_text()
STAGE = ROOT / "packaging" / "stage.sh"


def field(name):
    match = re.search(rf"^{name}=(\(.*?\)|.*?)$", PKGBUILD, re.M | re.S)
    assert match, f"PKGBUILD has no {name}"
    return match.group(1)


def array(name):
    return re.findall(r"'([^':]+)(?::[^']*)?'", field(name))


class PackageFieldTests(unittest.TestCase):
    def test_a_package_that_ships_elf_libraries_is_not_arch_any(self):
        shipped = [p for p in (ROOT / "patches").rglob("*")
                   if p.is_file() and "source" not in p.parts
                   and p.read_bytes()[:4] == b"\x7fELF"]

        self.assertTrue(shipped)
        self.assertEqual(array("arch"), ["x86_64"])

    def test_the_license_field_covers_the_prebuilt_payloads(self):
        self.assertEqual(field("license"),
                         "('MIT AND LGPL-2.1-or-later AND Zlib')")

    def test_the_zlib_text_ships_beside_the_payload_and_is_installed(self):
        text = ROOT / "patches/data/d7vk-steam-overlay/LICENSE"

        self.assertIn("zlib/libpng license", text.read_text())
        self.assertIn(
            'install -Dm644 patches/data/d7vk-steam-overlay/LICENSE \\\n'
            '        "$pkgdir/usr/share/licenses/$pkgname/LICENSE.d7vk"',
            PKGBUILD)

    def test_every_program_the_scripts_call_has_its_package(self):
        depends = array("depends")

        for package in ("findutils", "xz", "gzip", "bzip2", "tar", "curl",
                        "hicolor-icon-theme", "qt6-svg", "python-pefile"):
            with self.subTest(package):
                self.assertIn(package, depends)

    def test_optional_tools_are_named_by_the_package_that_holds_them(self):
        optional = array("optdepends")

        self.assertNotIn("kscreen", optional)
        for package in ("libkscreen", "xdg-utils", "desktop-file-utils",
                        "libnotify", "flatpak", "gamemode", "mangohud"):
            with self.subTest(package):
                self.assertIn(package, optional)

    def test_the_description_fits_the_package_list(self):
        description = field("pkgdesc").strip('"')

        self.assertLessEqual(len(description), 80)
        self.assertNotIn("winsteam", description.lower())

    def test_package_declares_every_variable_it_assigns_local(self):
        body = PKGBUILD[PKGBUILD.index("package() {"):]
        declared = set()
        for words, single in re.findall(
                r"^\s+local ([^=\n]+)$|^\s+local (\w+)=", body, re.M):
            declared.update(f"{words} {single}".split())
        assigned = set(re.findall(r"^\s+(?:\*\)\s+|\*\.py\)\s+)?([a-z]\w*)=",
                                  body, re.M))

        self.assertEqual(assigned - declared, set())

    def test_the_package_carries_the_version_of_the_release(self):
        self.assertEqual(field("pkgver"), (ROOT / "VERSION").read_text().strip())

    def test_the_readme_names_the_file_makepkg_writes(self):
        name = "winsteam-{}-{}-{}.pkg.tar.zst".format(
            field("pkgver"), field("pkgrel"), array("arch")[0])

        self.assertIn(name, (ROOT / "README.md").read_text())

    def test_the_readme_installs_each_release_file_of_this_version(self):
        version = (ROOT / "VERSION").read_text().strip()
        readme = (ROOT / "README.md").read_text()

        for command in (f"tar -xf winsteam-{version}.tar.gz && sh winsteam-{version}/install.sh",
                        f"chmod +x WinSteam-{version}-x86_64.AppImage",
                        f"./WinSteam-{version}-x86_64.AppImage --uninstall",
                        f"sudo dnf install ./winsteam-{version}-1.x86_64.rpm",
                        f"sudo apt install ./winsteam_{version}-1_amd64.deb",
                        f"sudo pacman -U ./winsteam-{version}-1-x86_64.pkg.tar.zst",
                        "sha256sum -c --ignore-missing SHA256SUMS"):
            with self.subTest(command):
                self.assertEqual(readme.count(f"`{command}`"), 1)


def stage(*arguments, path=None, script=STAGE, **extra):
    """Run a stage.sh; one that is not there answers like a missing command."""
    if not Path(script).is_file():
        return subprocess.CompletedProcess([], 127, "", "no stage.sh")
    environment = dict(os.environ, PATH=path or os.environ["PATH"])
    return subprocess.run(["sh", str(script), *arguments], capture_output=True,
                          text=True, env=environment, timeout=60, **extra)


def unquoted(word):
    """One quoted Exec= argument read back by the desktop entry rules."""
    assert word.startswith('"') and word.endswith('"'), word
    as_string = re.sub(r"\\(.)", r"\1", word[1:-1].replace("%%", "%"))
    return re.sub(r"\\(.)", r"\1", as_string)


def staged_text(path):
    """What a route wrote at a path; a file that is not there fails the test that asks."""
    assert Path(path).is_file(), f"{path} was not written"
    return Path(path).read_text()


def exec_line(entry):
    return re.search(r"^Exec=(.*)$", staged_text(entry), re.M).group(1)


class ManifestTests(unittest.TestCase):
    """packaging/manifest against the tree it describes."""

    WORDS = {"module": (2,), "data": (2, 3), "command": (3,), "desktop": (2,), "icon": (3,)}
    # Tracked beside the modules and not installed: developer tools and the installer itself.
    NOT_INSTALLED = {"vet-launch-args.sh", "overlay-harness.py", "install.sh"}

    def listed(self, *kinds):
        return {words[1] for words in manifest.entries() if words[0] in kinds}

    def test_every_line_is_a_kind_with_its_words(self):
        entries = manifest.entries()

        self.assertGreaterEqual(len(entries), 140)
        for words in entries:
            with self.subTest(line=" ".join(words)):
                self.assertIn(len(words), self.WORDS.get(words[0], ()))

    def test_no_path_is_listed_twice(self):
        placed = [(words[0] in ("module", "data"), words[0], words[1])
                  for words in manifest.entries()]
        files = [name for in_lib, _kind, name in placed if in_lib]
        others = [(kind, name) for in_lib, kind, name in placed if not in_lib]

        self.assertEqual(sorted(files), sorted(set(files)))
        self.assertEqual(sorted(others), sorted(set(others)))

    def test_every_listed_file_is_there(self):
        listed = self.listed("module", "data")

        self.assertTrue(listed)
        self.assertEqual({name for name in listed if not (ROOT / name).is_file()}, set())

    def test_every_script_and_entry_point_at_the_top_is_a_module_or_named_as_left_out(self):
        top = {path.name for pattern in ("*.sh", "*.py") for path in ROOT.glob(pattern)}

        self.assertEqual(top - self.NOT_INSTALLED,
                         {name for name in self.listed("module") if "/" not in name})
        self.assertEqual(self.NOT_INSTALLED & self.listed("module", "data"), set())

    def test_the_whole_python_package_is_listed(self):
        package = {str(path.relative_to(ROOT)) for path in (ROOT / "winsteam").rglob("*.py")
                   if "__pycache__" not in path.parts}

        self.assertGreaterEqual(len(package), 40)
        self.assertEqual({name for name in self.listed("data") if name.startswith("winsteam/")},
                         package)

    def test_every_patch_module_and_payload_is_listed_and_no_source_or_document(self):
        shipped = {str(path.relative_to(ROOT)) for path in (ROOT / "patches").rglob("*")
                   if path.is_file() and "source" not in path.parts
                   and "__pycache__" not in path.parts and path.suffix != ".md"}

        self.assertEqual({name for name in self.listed("module", "data")
                          if name.startswith("patches/")}, shipped)
        self.assertEqual({name for name in self.listed("module") if name.startswith("patches/")},
                         {name for name in shipped if name.endswith(".sh")})

    def test_the_prebuilt_libraries_keep_their_exec_bit(self):
        modes = {words[0]: words[1] for words in manifest.of_kind("data") if len(words) > 1}

        self.assertEqual(modes, {
            "patches/data/d7vk-steam-overlay/ddraw.dll": "755",
            "patches/data/wine-cross-gpu-cef/win32u.so": "755",
            "patches/data/wine-cross-gpu-cef/winewayland.so": "755"})

    def test_only_a_file_installed_to_be_run_starts_with_an_interpreter_line(self):
        plain = [words[0] for words in manifest.of_kind("data") if len(words) == 1]

        self.assertGreaterEqual(len(plain), 80)
        self.assertEqual([name for name in plain if (ROOT / name).read_bytes()[:2] == b"#!"], [])
        self.assertEqual([name for name in manifest.modules()
                          if (ROOT / name).read_bytes()[:2] != b"#!"], [])

    def test_the_interface_icons_the_marks_the_version_the_licence_and_the_list_are_data(self):
        data = self.listed("data")
        icons = {f"icons/{path.name}" for path in (ROOT / "icons").glob("*.svg")}

        self.assertGreaterEqual(len(icons), 20)
        self.assertEqual({name for name in data if name.startswith("icons/")}, icons)
        for name in ("VERSION", "LICENSE", "packaging/manifest", "winsteam-mark.svg",
                     "winsteam-logo.svg"):
            with self.subTest(name):
                self.assertIn(name, data)

    def test_every_command_runs_a_module_and_every_menu_entry_a_command(self):
        commands = manifest.commands()

        self.assertEqual(len(commands), 13)
        self.assertEqual(set(commands.values()) - set(manifest.modules()), set())
        self.assertEqual({words[0] for words in manifest.of_kind("desktop")},
                         {"winsteam-launcher", "winsteam-url-handler"})
        self.assertEqual({words[0] for words in manifest.of_kind("desktop")} - set(commands),
                         set())

    def test_the_icon_is_the_mark_in_every_size_a_desktop_asks_for(self):
        self.assertEqual(manifest.of_kind("icon"),
                         [[size, "winsteam-mark.svg"] for size in
                          ("scalable", "16", "22", "24", "32", "48", "64", "128", "256")])


class StagedTreeTests(unittest.TestCase):
    """stage.sh run on the real manifest into a temporary tree."""

    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.base = Path(cls.directory.name)
        cls.path = manifest.staging_path(cls.base / "bin")
        cls.dest = cls.base / "dest"
        cls.result = stage(str(cls.dest), "/usr/lib/winsteam", "/usr/bin", path=cls.path)

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_it_ends_well_and_says_nothing(self):
        self.assertEqual((self.result.returncode, self.result.stdout, self.result.stderr),
                         (0, "", ""))

    def test_every_file_has_the_mode_the_manifest_gives_it(self):
        expected = manifest.installed("/usr/lib/winsteam", "/usr/bin", "/usr/share")

        self.assertGreaterEqual(len(expected), 140)
        self.assertEqual(manifest.tree(self.dest), expected)

    def test_every_folder_can_be_read_by_all(self):
        folders = [path for path in self.dest.rglob("*") if path.is_dir()]

        self.assertTrue(folders)
        self.assertEqual({path.stat().st_mode & 0o777 for path in folders}, {0o755})

    def test_modules_and_data_are_copies(self):
        lib = self.dest / "usr/lib/winsteam"
        names = [words[1] for words in manifest.entries() if words[0] in ("module", "data")]

        self.assertTrue(names)
        for name in names:
            with self.subTest(name):
                self.assertTrue((lib / name).is_file())
                self.assertEqual((lib / name).read_bytes(), (ROOT / name).read_bytes())

    def test_a_shell_command_is_a_wrapper_that_names_the_folder(self):
        self.assertEqual(staged_text(self.dest / "usr/bin/winsteam-game"),
                         "#!/bin/sh\n"
                         "WINSTEAM_HOME='/usr/lib/winsteam'\n"
                         "export WINSTEAM_HOME\n"
                         'exec sh "$WINSTEAM_HOME/winsteam-game.sh" "$@"\n')

    def test_a_python_command_takes_its_interpreter_from_the_environment_file(self):
        self.assertEqual(staged_text(self.dest / "usr/bin/winsteam-launcher"),
                         "#!/bin/sh\n"
                         "WINSTEAM_HOME='/usr/lib/winsteam'\n"
                         "export WINSTEAM_HOME\n"
                         "WINSTEAM_ENV_ONLY=python\n"
                         '. "$WINSTEAM_HOME/winsteam-env.sh"\n'
                         'exec "$WINSTEAM_PYTHON" "$WINSTEAM_HOME/winsteam_launcher.py" "$@"\n')

    def test_the_menu_entries_run_the_commands_by_name(self):
        apps = self.dest / "usr/share/applications"

        self.assertEqual(exec_line(apps / "winsteam-launcher.desktop"), "winsteam-launcher")
        self.assertEqual(exec_line(apps / "winsteam-url-handler.desktop"),
                         "winsteam-url-handler %u")

    def test_the_entries_keep_the_names_and_keys_the_package_had(self):
        apps = self.dest / "usr/share/applications"
        launcher = staged_text(apps / "winsteam-launcher.desktop")
        handler = staged_text(apps / "winsteam-url-handler.desktop")

        for line in ("[Desktop Entry]", "Type=Application", "Name=WinSteam", "Icon=winsteam",
                     "StartupWMClass=WinSteam", "Categories=Game;", "Terminal=false"):
            with self.subTest(line):
                self.assertIn(line + "\n", launcher)
        for line in ("[Desktop Entry]", "NoDisplay=true", "Icon=winsteam", "Categories=Network;"):
            with self.subTest(line):
                self.assertIn(line + "\n", handler)

    def test_a_package_offers_its_link_handler_for_no_link(self):
        for kind in ([], ["--kind", "pacman"], ["--kind", "rpm"], ["--kind", "deb"]):
            with self.subTest(kind=kind):
                dest = self.base / "-".join(["offer", *kind])
                staged = stage(*kind, str(dest), "/usr/lib/winsteam", "/usr/bin", path=self.path)
                self.assertEqual((staged.returncode, staged.stderr), (0, ""))
                handler = staged_text(dest / "usr/share/applications/winsteam-url-handler.desktop")

                self.assertNotIn("MimeType", handler)
                self.assertNotIn("x-scheme-handler", handler)
                self.assertTrue(handler.endswith("Categories=Network;\n"), handler)

    def test_an_install_that_keeps_the_users_handler_itself_offers_it_for_both_links(self):
        for kind in ("installer", "appimage"):
            with self.subTest(kind=kind):
                dest = self.base / f"offer-{kind}"
                staged = stage("--kind", kind, str(dest), "/usr/lib/winsteam", "/usr/bin",
                               path=self.path)
                self.assertEqual((staged.returncode, staged.stderr), (0, ""))
                apps = dest / "usr/share/applications"
                handler = staged_text(apps / "winsteam-url-handler.desktop").splitlines()

                self.assertEqual(
                    [line for line in handler if "x-scheme-handler" in line],
                    ["MimeType=x-scheme-handler/steam;x-scheme-handler/steamlink;"])
                self.assertEqual([line for line in handler if line.startswith("[")],
                                 ["[Desktop Entry]"])
                self.assertNotIn("MimeType", staged_text(apps / "winsteam-launcher.desktop"))

    @unittest.skipUnless(shutil.which("desktop-file-validate"), "no desktop-file-validate")
    def test_the_entries_pass_the_validator(self):
        for entry in sorted((self.dest / "usr/share/applications").glob("*.desktop")):
            with self.subTest(entry.name):
                checked = subprocess.run(["desktop-file-validate", str(entry)],
                                         capture_output=True, text=True)
                self.assertEqual((checked.returncode, checked.stdout), (0, ""))

    def test_the_scalable_icon_is_the_mark_and_each_size_is_rendered_from_it(self):
        icons = self.dest / "usr/share/icons/hicolor"

        self.assertEqual(staged_text(icons / "scalable/apps/winsteam.svg"),
                         (ROOT / "winsteam-mark.svg").read_text())
        for size in (16, 22, 24, 32, 48, 64, 128, 256):
            with self.subTest(size):
                png = icons / f"{size}x{size}/apps/winsteam.png"
                self.assertEqual(staged_text(png),
                                 f"-w {size} -h {size} -o {png} {ROOT}/winsteam-mark.svg\n")

    def test_the_list_names_the_same_paths_and_copies_nothing(self):
        other = self.base / "listed"
        listed = stage("--list", str(other), "/usr/lib/winsteam", "/usr/bin", path=self.path)

        self.assertEqual(listed.returncode, 0)
        self.assertEqual(sorted(listed.stdout.splitlines()),
                         sorted(f"{other}{path}" for path in manifest.installed(
                             "/usr/lib/winsteam", "/usr/bin", "/usr/share")))
        self.assertFalse(other.exists())


class StageFixture(unittest.TestCase):
    """A small source tree with a stage.sh copy and a manifest of its own."""

    MANIFEST = ("# a comment\n"
                "\n"
                "module tool.sh\n"
                "module tool.py\n"
                "module winsteam-env.sh\n"
                "data notes.txt\n"
                "data lib/blob.so 755\n"
                "command tool tool.sh\n"
                "command tool-py tool.py\n"
                "desktop winsteam-launcher\n"
                "desktop winsteam-url-handler\n"
                "icon scalable mark.svg\n"
                "icon 16 mark.svg\n")
    FILES = {"tool.sh": 'printf \'%s|\' "$WINSTEAM_HOME" "$@"\n',
             "tool.py": "import os, sys\nprint(os.environ['WINSTEAM_HOME'], *sys.argv[1:], sep='|')\n",
             "notes.txt": "notes\n", "lib/blob.so": "blob\n", "mark.svg": "<svg/>\n"}

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.source = self.base / "source tree"
        (self.source / "packaging").mkdir(parents=True)
        self.script = self.source / "packaging/stage.sh"
        if STAGE.is_file():
            shutil.copy(STAGE, self.script)
        self.write_manifest(self.MANIFEST)
        for name, text in self.FILES.items():
            (self.source / name).parent.mkdir(parents=True, exist_ok=True)
            (self.source / name).write_text(text)
            (self.source / name).chmod(0o600)
        shutil.copy(ROOT / "winsteam-env.sh", self.source / "winsteam-env.sh")
        self.path = manifest.staging_path(self.base / "bin")
        self.dest = self.base / "dest"

    def write_manifest(self, text):
        (self.source / "packaging/manifest").write_text(text)

    def stage(self, *arguments, **extra):
        extra.setdefault("path", self.path)
        return stage(*arguments, script=self.script, **extra)

    def staged(self, *arguments, **extra):
        result = self.stage(*arguments, **extra)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        return result


class StageTests(StageFixture):
    def test_modes_come_from_the_manifest_and_not_from_the_source(self):
        self.staged(str(self.dest), "/lib/x", "/usr/bin")

        self.assertEqual(manifest.tree(self.dest), {
            "/lib/x/tool.sh": 0o755, "/lib/x/tool.py": 0o755, "/lib/x/notes.txt": 0o644,
            "/lib/x/winsteam-env.sh": 0o755,
            "/lib/x/lib/blob.so": 0o755, "/usr/bin/tool": 0o755, "/usr/bin/tool-py": 0o755,
            "/usr/share/applications/winsteam-launcher.desktop": 0o644,
            "/usr/share/applications/winsteam-url-handler.desktop": 0o644,
            "/usr/share/icons/hicolor/scalable/apps/winsteam.svg": 0o644,
            "/usr/share/icons/hicolor/16x16/apps/winsteam.png": 0o644})

    def test_a_private_umask_does_not_reach_the_tree(self):
        result = subprocess.run(
            ["sh", "-c", 'umask 077; exec sh "$@"', "_", str(self.script), str(self.dest),
             "/lib/x", "/usr/bin"], capture_output=True, text=True,
            env=dict(os.environ, PATH=self.path))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual({path.stat().st_mode & 0o777
                          for path in self.dest.rglob("*") if path.is_dir()}, {0o755})
        self.assertEqual((self.dest / "lib/x/notes.txt").stat().st_mode & 0o777, 0o644)
        self.assertEqual((self.dest / "usr/bin/tool").stat().st_mode & 0o777, 0o755)

    def test_an_empty_destination_installs_in_place(self):
        lib, binaries = self.base / "in place/lib", self.base / "in place/bin"
        self.staged("", str(lib), str(binaries))

        self.assertEqual(staged_text(lib / "notes.txt"), "notes\n")
        self.assertTrue((binaries / "tool").is_file())
        self.assertTrue((self.base / "in place/share/applications").is_dir())

    def test_the_data_folder_is_the_share_beside_the_commands_unless_named(self):
        self.staged(str(self.dest), "/opt/w", "/opt/w/bin")
        self.staged(str(self.dest), "/opt/v", "/opt/v/bin", "/home/u/data")
        self.staged(str(self.dest), "/top", "/bin")

        self.assertTrue((self.dest / "opt/w/share/icons/hicolor/scalable/apps/winsteam.svg").is_file())
        self.assertTrue((self.dest / "home/u/data/applications/winsteam-launcher.desktop").is_file())
        self.assertFalse((self.dest / "opt/v/share").exists())
        self.assertTrue((self.dest / "share/applications/winsteam-launcher.desktop").is_file())
        self.assertIn("\n/share/applications/winsteam-launcher.desktop\n",
                      self.staged("--list", "", "/top", "/bin").stdout)

    def test_a_wrapper_hands_the_folder_and_the_arguments_to_its_module(self):
        lib = self.base / "it's a $HOME/lib"
        binaries = self.base / "b in"
        self.staged("", str(lib), str(binaries))

        shell = subprocess.run([str(binaries / "tool"), "a b", "c"], capture_output=True, text=True)
        python = subprocess.run([str(binaries / "tool-py"), "a b", "c"],
                                capture_output=True, text=True)

        self.assertEqual(shell.stdout, f"{lib}|a b|c|")
        self.assertEqual(python.stdout, f"{lib}|a b|c\n")

    def test_a_python_wrapper_runs_the_installs_own_interpreter_when_there_is_one(self):
        lib = self.base / "own lib"
        self.staged("", str(lib), str(self.base / "own bin"))
        own = lib / "venv/bin/python3"
        own.parent.mkdir(parents=True)
        own.write_text('#!/bin/sh\ncase "$1" in -c) echo 3.12 ;; *) printf \'own|%s|\' "$@" ;; esac\n')
        own.chmod(0o755)

        result = subprocess.run([str(self.base / "own bin/tool-py"), "a b"],
                                capture_output=True, text=True)

        self.assertEqual((result.stdout, result.stderr), (f"own|{lib}/tool.py|own|a b|", ""))

    def test_a_python_wrapper_gives_its_module_the_interpreter_and_no_other_setting(self):
        (self.source / "tool.py").write_text(
            "import os\nprint(sorted(k for k in os.environ if k.startswith('WINSTEAM_')))\n")
        self.staged("", str(self.base / "lib"), str(self.base / "bin4"))

        result = subprocess.run([str(self.base / "bin4/tool-py")], capture_output=True, text=True,
                                env={"PATH": os.environ["PATH"], "HOME": str(self.base)})

        self.assertEqual(result.stdout,
                         "['WINSTEAM_HOME', 'WINSTEAM_PYTHON', 'WINSTEAM_PYTHON_CHECKED']\n")

    def test_a_python_wrapper_refuses_an_interpreter_too_old_before_the_module_runs(self):
        lib = self.base / "old lib"
        self.staged("", str(lib), str(self.base / "old bin"))
        own = lib / "venv/bin/python3"
        own.parent.mkdir(parents=True)
        own.write_text('#!/bin/sh\ncase "$1" in -c) echo 3.9 ;; *) echo ran ;; esac\n')
        own.chmod(0o755)

        result = subprocess.run([str(self.base / "old bin/tool-py")], capture_output=True, text=True)

        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertEqual(result.stderr,
                         f"WinSteam needs Python 3.10 or newer; {own} is Python 3.9\n")

    def test_a_wrapper_exports_the_folder_to_what_its_module_starts(self):
        (self.source / "tool.sh").write_text('sh -c \'printf %s "$WINSTEAM_HOME"\'\n')
        self.staged("", str(self.base / "lib"), str(self.base / "bin2"))

        result = subprocess.run([str(self.base / "bin2/tool")], capture_output=True, text=True,
                                env={"PATH": os.environ["PATH"]})

        self.assertEqual(result.stdout, str(self.base / "lib"))

    def test_an_entry_outside_the_system_folders_runs_the_wrapper_by_its_quoted_path(self):
        for folder in ("plain/bin", "with space/bin", 'odd $x `y` "z" \\ 100%/bin'):
            with self.subTest(folder):
                binaries = self.base / folder
                self.staged("", str(self.base / "lib"), str(binaries), str(self.base / "data"))
                apps = self.base / "data/applications"

                launcher = exec_line(apps / "winsteam-launcher.desktop")
                handler = exec_line(apps / "winsteam-url-handler.desktop")

                self.assertEqual(unquoted(launcher), f"{binaries}/winsteam-launcher")
                self.assertTrue(handler.endswith('" %u'), handler)
                self.assertEqual(unquoted(handler[:-3]), f"{binaries}/winsteam-url-handler")

    def test_a_quoted_path_escapes_what_the_entry_rules_reserve(self):
        binaries = self.base / 'a$b`c"d\\e%f'
        self.staged("", str(self.base / "lib"), str(binaries), str(self.base / "data"))

        line = exec_line(self.base / "data/applications/winsteam-launcher.desktop")

        self.assertEqual(line, '"' + str(self.base) + '/a\\\\$b\\\\`c\\\\"d\\\\\\\\e%%f'
                         '/winsteam-launcher"')

    def test_each_system_folder_gets_the_bare_name(self):
        for binaries in ("/usr/bin", "/usr/local/bin", "/bin"):
            with self.subTest(binaries):
                self.staged(str(self.dest), "/lib/x", binaries)
                share = "/share" if binaries == "/bin" else binaries[:-4] + "/share"

                self.assertEqual(exec_line(
                    f"{self.dest}{share}/applications/winsteam-url-handler.desktop"),
                    "winsteam-url-handler %u")

    def test_without_a_converter_the_icon_is_the_svg_alone_and_it_says_so(self):
        result = self.stage(str(self.dest), "/lib/x", "/usr/bin",
                            path=manifest.staging_path(self.base / "bare", rsvg=False))

        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "stage.sh: no rsvg-convert, so the icon is installed "
                         "as SVG only (sizes left out: 16)\n")
        self.assertTrue((self.dest / "usr/share/icons/hicolor/scalable/apps/winsteam.svg").is_file())
        self.assertFalse((self.dest / "usr/share/icons/hicolor/16x16").exists())

    def test_a_file_in_the_way_is_replaced_and_a_link_is_not_written_through(self):
        lib = self.base / "lib"
        (lib / "lib").mkdir(parents=True)
        victim = self.base / "victim"
        victim.write_text("not ours\n")
        os.symlink(victim, lib / "notes.txt")
        (lib / "tool.sh").write_text("old\n")
        (lib / "tool.sh").chmod(0o444)
        for linked in ("bin3/tool", "share/applications/winsteam-launcher.desktop",
                       "share/icons/hicolor/16x16/apps/winsteam.png"):
            (self.base / linked).parent.mkdir(parents=True, exist_ok=True)
            os.symlink(victim, self.base / linked)
        self.staged("", str(lib), str(self.base / "bin3"))
        self.staged("", str(lib), str(self.base / "bin3"))

        self.assertEqual(victim.read_text(), "not ours\n")
        self.assertEqual(victim.stat().st_mode & 0o777, 0o644)
        self.assertFalse((lib / "notes.txt").is_symlink())
        self.assertFalse((self.base / "bin3/tool").is_symlink())
        self.assertEqual(staged_text(lib / "tool.sh"), self.FILES["tool.sh"])

    def test_without_a_kind_no_word_is_left(self):
        self.staged(str(self.dest), "/lib/x", "/usr/bin")

        self.assertFalse((self.dest / "lib/x" / manifest.KIND_FILE).exists())
        self.assertNotIn(manifest.KIND_FILE, self.staged("--list", "", "/lib/x", "/usr/bin").stdout)

    def test_each_kind_is_left_as_one_word_all_can_read(self):
        for kind in manifest.KINDS:
            with self.subTest(kind):
                dest = self.base / kind
                result = subprocess.run(
                    ["sh", "-c", 'umask 077; exec sh "$@"', "_", str(self.script), "--kind", kind,
                     str(dest), "/lib/x", "/usr/bin"], capture_output=True, text=True,
                    env=dict(os.environ, PATH=self.path))

                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
                self.assertEqual(staged_text(dest / "lib/x" / manifest.KIND_FILE), kind + "\n")
                self.assertEqual((dest / "lib/x" / manifest.KIND_FILE).stat().st_mode & 0o777, 0o644)

    def test_a_kind_is_the_only_thing_it_adds_and_the_list_names_it_last(self):
        self.staged("--kind", "rpm", str(self.dest), "/lib/x", "/usr/bin")
        self.staged(str(self.base / "plain"), "/lib/x", "/usr/bin")
        plain = self.staged("--list", "", "/lib/x", "/usr/bin").stdout

        self.assertEqual(manifest.tree(self.dest),
                         dict(manifest.tree(self.base / "plain"), **{"/lib/x/.winsteam-install": 0o644}))
        self.assertEqual(self.staged("--kind", "rpm", "--list", str(self.dest), "/lib/x", "/usr/bin").stdout,
                         "".join(f"{self.dest}{line}\n" for line in plain.split())
                         + f"{self.dest}/lib/x/.winsteam-install\n")

    def test_a_kind_is_noted_also_where_the_list_puts_nothing_into_the_folder(self):
        self.write_manifest("command tool tool.sh\n")

        self.staged("--kind", "pacman", str(self.dest), "/lib/x", "/usr/bin")

        self.assertEqual(manifest.tree(self.dest),
                         {"/usr/bin/tool": 0o755, "/lib/x/.winsteam-install": 0o644})

    def test_a_second_staging_writes_the_word_again_and_never_through_a_link(self):
        victim = self.base / "victim"
        victim.write_text("not ours\n")
        (self.dest / "lib/x").mkdir(parents=True)
        os.symlink(victim, self.dest / "lib/x" / manifest.KIND_FILE)

        self.staged("--kind", "deb", str(self.dest), "/lib/x", "/usr/bin")
        self.assertEqual(staged_text(self.dest / "lib/x" / manifest.KIND_FILE), "deb\n")
        self.staged("--kind", "appimage", str(self.dest), "/lib/x", "/usr/bin")

        self.assertEqual(staged_text(self.dest / "lib/x" / manifest.KIND_FILE), "appimage\n")
        self.assertFalse((self.dest / "lib/x" / manifest.KIND_FILE).is_symlink())
        self.assertEqual(victim.read_text(), "not ours\n")

    def test_another_manifest_can_be_named(self):
        other = self.base / "other-manifest"
        other.write_text("data notes.txt\nfuture thing\n")

        listed = self.staged("--list", "--manifest", str(other), "", "/lib/x", "/usr/bin")

        self.assertEqual(listed.stdout, "/lib/x/notes.txt\n")

    def test_the_last_line_counts_without_a_newline(self):
        self.write_manifest("data notes.txt\nmodule tool.sh")

        self.assertEqual(self.staged("--list", "", "/l", "/usr/bin").stdout,
                         "/l/notes.txt\n/l/tool.sh\n")


class StageRefusalTests(StageFixture):
    def refused(self, code, message, *arguments):
        result = self.stage(*arguments)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertIn(message, result.stderr)
        self.assertEqual(result.stdout, "")
        return result

    def test_too_few_or_too_many_folders_is_usage(self):
        self.refused(2, "usage: stage.sh [--list] [--manifest FILE] [--kind WORD] "
                     "DESTDIR LIBDIR BINDIR [DATADIR]", str(self.dest), "/lib/x")
        self.refused(2, "usage: stage.sh", "--kind")
        self.refused(2, "usage: stage.sh", str(self.dest), "/a", "/b", "/c", "/d")
        self.refused(2, "usage: stage.sh", "--what", str(self.dest), "/a", "/b")
        self.refused(2, "usage: stage.sh", "--manifest")
        self.assertFalse(self.dest.exists())

    def test_a_word_that_is_no_kind_is_refused_before_anything_is_staged(self):
        for word in ("snap", "", "Pacman", "rpm deb"):
            with self.subTest(word):
                self.refused(2, f"stage.sh: not an install kind: {word}\n",
                             "--kind", word, str(self.dest), "/lib/x", "/usr/bin")
        self.assertFalse(self.dest.exists())

    def test_a_folder_that_is_not_absolute_is_refused(self):
        for folders in (("lib/x", "/usr/bin"), ("/lib/x", "usr/bin"), ("/lib/x", "/usr/bin", "share")):
            with self.subTest(folders):
                relative = next(folder for folder in folders if not folder.startswith("/"))
                self.refused(2, f"stage.sh: not an absolute path: {relative}\n",
                             str(self.dest), *folders)
        self.assertFalse(self.dest.exists())

    def test_a_missing_manifest_is_said(self):
        self.refused(1, f"stage.sh: no manifest at {self.base}/none\n",
                     "--manifest", str(self.base / "none"), str(self.dest), "/lib/x", "/usr/bin")

    def test_a_line_it_cannot_read_ends_the_staging(self):
        self.write_manifest("data notes.txt\nfuture thing\nmodule tool.sh\n")

        self.refused(1, "stage.sh: the manifest has a line this script cannot read: future thing\n",
                     str(self.dest), "/lib/x", "/usr/bin")
        self.assertFalse((self.dest / "lib/x/tool.sh").exists())

    def test_a_listed_file_that_is_missing_ends_the_staging(self):
        for line in ("module gone.sh", "data gone.txt", "icon scalable gone.svg", "icon 16 gone.svg"):
            with self.subTest(line):
                self.write_manifest(line + "\n")
                self.refused(1, "stage.sh: the manifest names a file that is not there: gone.",
                             str(self.dest), "/lib/x", "/usr/bin")

    def test_a_mode_other_than_the_two_is_refused(self):
        self.write_manifest("data notes.txt 4755\n")

        self.refused(1, "stage.sh: the manifest names a mode that is not 644 or 755: notes.txt 4755\n",
                     str(self.dest), "/lib/x", "/usr/bin")
        self.assertFalse((self.dest / "lib/x/notes.txt").exists())

    def test_an_unknown_menu_entry_and_an_icon_size_that_is_no_number_are_refused(self):
        self.write_manifest("desktop other\n")
        self.refused(1, "stage.sh: the manifest names a menu entry this script cannot write: other\n",
                     str(self.dest), "/lib/x", "/usr/bin")
        self.write_manifest("icon huge mark.svg\n")
        self.refused(1, "stage.sh: the manifest names an icon size that is no number: huge\n",
                     str(self.dest), "/lib/x", "/usr/bin")


def package_route(base):
    """The PKGBUILD's package() as makepkg calls it, run by bash on a temporary pkgdir."""
    result = subprocess.run(
        ["bash", "-euc", 'startdir=$1; pkgdir=$2; . "$startdir/PKGBUILD"; package',
         "_", str(ROOT), str(base / "pkg")], capture_output=True, text=True,
        env=dict(os.environ, PATH=manifest.staging_path(base / "bin")), timeout=60)
    licences = {"/usr/share/licenses/winsteam/LICENSE": 0o644,
                "/usr/share/licenses/winsteam/LICENSE.d7vk": 0o644}
    return result, base / "pkg", ("/usr/lib/winsteam", "/usr/bin", "/usr/share"), licences


def installer_route(base):
    """install.sh for one user, with the home, the data folder and the prefix in the folder."""
    box = manifest.InstallerBox(base / "box")
    return box.run(), box.base, (box.lib, box.bin, box.data), {
        path: mode for path, mode in manifest.tree(box.base).items()
        if path.startswith(("/box/", "/tools/"))}


# Each install route builds its tree in a folder and names where things went and what it adds.
ROUTES = {"pacman": package_route, "installer": installer_route,
          "rpm": packages.rpm_route, "deb": packages.deb_route, "appimage": packages.image_route}


class EveryRouteTests(unittest.TestCase):
    def test_every_route_installs_the_manifests_file_set_and_no_more(self):
        for name, build in ROUTES.items():
            with self.subTest(route=name), tempfile.TemporaryDirectory() as directory:
                result, root, folders, added = build(Path(directory))
                expected = dict({str(path).removeprefix(str(root)): mode for path, mode
                                 in manifest.installed(*folders, kind=True).items()}, **added)

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertGreaterEqual(len(expected), 140)
                self.assertEqual(manifest.tree(root), expected)

    def test_every_route_leaves_its_own_word_in_the_folder_and_there_is_a_route_for_each(self):
        self.assertEqual(sorted(ROUTES), sorted(manifest.KINDS))
        for name, build in ROUTES.items():
            with self.subTest(route=name), tempfile.TemporaryDirectory() as directory:
                _result, root, folders, _added = build(Path(directory))
                at_root = name in ("installer", "appimage")
                lib = Path(folders[0]) if at_root else Path(str(root) + str(folders[0]))

                self.assertEqual(staged_text(lib / manifest.KIND_FILE), name + "\n")

    def test_the_package_stages_through_the_one_script_and_keeps_no_list_of_its_own(self):
        body = PKGBUILD[PKGBUILD.index("package() {"):]

        self.assertIn('    sh packaging/stage.sh --kind pacman "$pkgdir" "$_libdir" /usr/bin\n', body)
        self.assertNotIn("_modules", PKGBUILD)
        self.assertNotIn("_commands", PKGBUILD)
        self.assertNotIn("winsteam_launcher.py", PKGBUILD)

    def test_the_package_still_brings_the_icon_converter_to_its_build(self):
        self.assertEqual(array("makedepends"), ["librsvg"])


class PatchSourceTests(unittest.TestCase):
    def test_no_shipped_patch_file_carries_a_co_author_line(self):
        patches = sorted((ROOT / "patches").rglob("*.patch"))
        carrying = [str(p.relative_to(ROOT)) for p in patches
                    if re.search(r"^co-authored-by:", p.read_text(errors="replace"), re.I | re.M)]

        self.assertGreaterEqual(len(patches), 7)
        self.assertEqual(carrying, [])


def local_pictures(page):
    """The files of this repository a page shows, by HTML src and srcset or by a markdown image."""
    named = re.findall(r'(?:src|srcset)="([^"]+)"|!\[[^\]]*\]\(([^)\s]+)', page)
    return [html or image for html, image in named if "://" not in html + image]


class ReadmePictureTests(unittest.TestCase):
    def test_a_page_names_its_local_pictures_in_html_and_in_markdown(self):
        page = ('<source srcset="a/dark.svg"><img src="a/light.svg" width="9">\n'
                '<img src="https://example.org/far.png"> ![Far](https://example.org/far.jpg)\n'
                '[![A window](a/window.png)](https://example.org) ![](a/plain.png "A title") [a page](a/page.md)\n')

        self.assertEqual(local_pictures(page), ["a/dark.svg", "a/light.svg", "a/window.png", "a/plain.png"])

    def test_every_local_picture_exists_and_is_no_theme_template(self):
        pictures = local_pictures((ROOT / "README.md").read_text())

        self.assertLessEqual({"assets/logo-dark.svg", "assets/logo-light.svg"}, set(pictures))
        for src in pictures:
            with self.subTest(picture=src):
                self.assertTrue((ROOT / src).is_file())
                if src.endswith(".svg"):
                    self.assertNotIn("{{", (ROOT / src).read_text())


if __name__ == "__main__":
    unittest.main()
