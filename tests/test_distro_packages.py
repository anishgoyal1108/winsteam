"""The RPM spec, the DEB control file and the script that builds both packages."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests import _manifest as manifest
from tests import _packages as packages
from tests.test_package import array, field

ROOT = manifest.ROOT


class RpmSpecTests(unittest.TestCase):
    """packaging/winsteam.spec: its preamble as text, its install section run on a temporary root."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)

    def expected(self):
        return dict(manifest.installed(*packages.FOLDERS, kind=True), **packages.RPM_LICENCES)

    def test_the_package_is_named_and_described_as_the_other_one_is(self):
        self.assertEqual(packages.spec_fields("Name"), ["winsteam"])
        self.assertEqual(packages.spec_fields("Summary"), [field("pkgdesc").strip('"')])
        self.assertEqual(packages.spec_fields("URL"), [field("url").strip('"')])
        self.assertEqual(packages.spec_fields("License"), [field("license")[2:-2]])
        self.assertEqual(packages.spec_fields("ExclusiveArch"), array("arch"))

    def test_the_version_is_the_builds_and_the_release_carries_no_distribution(self):
        self.assertEqual(packages.spec_fields("Version"), ["%{winsteam_version}"])
        self.assertEqual(packages.spec_fields("Release"), ["1"])

    def test_it_refuses_a_build_that_names_no_tree_or_no_version(self):
        spec = packages.text(packages.SPEC)

        for macro in ("winsteam_src", "winsteam_version"):
            with self.subTest(macro):
                self.assertRegex(spec, rf"(?m)^%\{{!\?{macro}:%\{{error:[^}}]+\}}\}}$")

    def test_every_dependency_is_written_out_in_the_distributions_names(self):
        self.assertEqual(packages.spec_fields("AutoReqProv"), ["no"])
        self.assertEqual(packages.spec_fields("Requires"), [
            "python3 >= 3.10", "python3-pyqt6", "qt6-qtsvg", "python3-pefile", "/usr/bin/sh",
            "coreutils", "diffutils", "grep", "sed", "gawk", "procps-ng", "curl", "tar",
            "findutils", "xz", "gzip", "bzip2", "hicolor-icon-theme"])

    def test_what_some_users_want_is_a_weak_dependency(self):
        self.assertEqual(packages.spec_fields("Recommends"),
                         ["xdg-utils", "desktop-file-utils", "libnotify"])
        self.assertEqual(packages.spec_fields("Suggests"),
                         ["flatpak", "gamemode", "mangohud", "libkscreen", "steam-devices"])

    def test_the_build_brings_the_icon_converter(self):
        self.assertEqual(packages.spec_fields("BuildRequires"), ["librsvg2-tools"])

    def test_the_prebuilt_libraries_are_packed_as_they_are(self):
        made = packages.spec_globals()

        self.assertEqual(made.get("debug_package"), "%{nil}")
        self.assertEqual(made.get("__os_install_post"), "%{nil}")
        self.assertEqual(made.get("winsteam_lib"), "/usr/lib/winsteam")

    def test_the_install_section_puts_each_licence_text_where_the_format_keeps_it(self):
        result, root, _folders, _added = packages.rpm_route(self.base)
        licences = root / "usr/share/licenses/winsteam"

        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual((licences / "LICENSE").read_bytes(), (ROOT / "LICENSE").read_bytes())
        self.assertEqual((licences / "LICENSE.d7vk").read_bytes(),
                         (ROOT / "patches/data/d7vk-steam-overlay/LICENSE").read_bytes())

    def test_the_files_section_names_what_was_staged_and_keeps_no_list_of_its_own(self):
        result, root, _folders, _added = packages.rpm_route(self.base)
        files, folders, licences = packages.rpm_file_list(self.base)
        lib = root / "usr/lib/winsteam"

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("\n%files -f %{_builddir}/winsteam.files\n", packages.text(packages.SPEC))
        self.assertEqual(licences, set(packages.RPM_LICENCES))
        self.assertEqual(files | licences, set(self.expected()))
        self.assertEqual(files & licences, set())
        self.assertEqual(folders, {"/usr/share/licenses/winsteam", "/usr/lib/winsteam"} | {
            "/" + str(path.relative_to(root)) for path in lib.rglob("*") if path.is_dir()})
        self.assertNotIn("winsteam_launcher.py", packages.text(packages.SPEC))

    def test_the_files_come_out_owned_by_root_with_the_modes_they_were_staged_with(self):
        section = packages.text(packages.SPEC).partition("\n%files")[2]

        self.assertIn("\n%defattr(-,root,root,-)\n", section)
        self.assertEqual(re.findall(r"%attr|%defattr\((?!-,root,root,-\))", section), [])

    def test_without_the_converter_the_listed_sizes_are_missing_so_the_build_cannot_pass(self):
        bare = manifest.staging_path(self.base / "bare", rsvg=False)
        result, root, _folders, _added = packages.rpm_route(self.base, path=bare)
        files, _dirs, _licences = packages.rpm_file_list(self.base)

        self.assertEqual(result.returncode, 0)
        self.assertEqual(sorted(path for path in files if not Path(str(root) + path).is_file()),
                         sorted(f"/usr/share/icons/hicolor/{size}x{size}/apps/winsteam.png"
                                for size in (16, 22, 24, 32, 48, 64, 128, 256)))

    def test_nothing_is_fetched_unpacked_or_compiled(self):
        spec = packages.text(packages.SPEC)

        self.assertEqual(re.findall(r"(?m)^(?:Source\d*|Patch\d*):|^%(?:prep|build|check)\b", spec), [])

    def test_the_description_is_plain_lines_a_checker_reads_without_a_complaint(self):
        lines = packages.spec_section("description").strip().splitlines()

        self.assertGreaterEqual(len(lines), 3)
        self.assertEqual([line for line in lines if len(line) > 79 or not line.strip()], [])


class RpmLintFilterTests(unittest.TestCase):
    def test_the_filters_are_the_two_checks_the_package_fails_by_design(self):
        filters = packages.text(ROOT / "packaging/winsteam.rpmlintrc")

        self.assertEqual(re.findall(r'(?m)^addFilter\("([^"]+)"\)$', filters),
                         ["env-script-interpreter", "no-changelogname-tag"])
        self.assertEqual([line for line in filters.splitlines()
                          if not line.startswith(("#", "addFilter("))], [])


class DebControlTests(unittest.TestCase):
    """packaging/deb: the control file the build completes, and what goes beside it."""

    def test_the_package_is_named_and_placed(self):
        fields = packages.control_fields()

        self.assertEqual(fields.get("Package"), "winsteam")
        self.assertEqual(fields.get("Architecture"), "amd64")
        self.assertEqual(fields.get("Section"), "otherosfs")
        self.assertEqual(fields.get("Priority"), "optional")
        self.assertEqual(fields.get("Homepage"), field("url").strip('"'))
        self.assertRegex(fields.get("Maintainer", ""), r"^[A-Za-z ]+ <[^<>@ ]+@[^<>@ ]+>$")

    def test_the_build_adds_the_version_and_the_size(self):
        fields = packages.control_fields()

        self.assertNotIn("Version", fields)
        self.assertNotIn("Installed-Size", fields)
        self.assertTrue(packages.text(packages.DEB / "control").endswith("\n"))

    def test_every_dependency_is_in_the_distributions_names_and_none_is_an_essential_package(self):
        depends = packages.names(packages.control_fields().get("Depends", ""))

        self.assertEqual(depends, [
            "python3 (>= 3.10)", "python3-pyqt6", "python3-pyqt6.qtsvg", "python3-pefile",
            "mawk | gawk", "procps", "curl", "xz-utils", "bzip2", "hicolor-icon-theme"])

    def test_what_some_users_want_is_recommended_or_suggested(self):
        fields = packages.control_fields()

        self.assertEqual(packages.names(fields.get("Recommends", "")),
                         ["xdg-utils", "desktop-file-utils", "libnotify-bin"])
        self.assertEqual(packages.names(fields.get("Suggests", "")), [
            "flatpak", "gamemode", "mangohud", "libkscreen-bin | libkf5screen-bin", "steam-devices"])

    def test_the_description_is_a_short_line_and_a_paragraph_under_it(self):
        control = packages.text(packages.DEB / "control")
        first = packages.control_fields(control).get("Description", "")
        rest = control.partition("\nDescription: ")[2].splitlines()[1:]

        self.assertTrue(0 < len(first) <= 60, first)
        self.assertFalse(first.lower().startswith(("winsteam", "a ", "an ", "the ")))
        self.assertGreaterEqual(len(rest), 3)
        self.assertEqual([line for line in rest
                          if not line.startswith(" ") or len(line) > 80 or not line.strip()], [])

    def test_the_two_packages_say_the_same_about_themselves(self):
        rest = packages.text(packages.DEB / "control").partition("\nDescription: ")[2].splitlines()[1:]

        self.assertEqual([line[1:] for line in rest],
                         packages.spec_section("description").strip().splitlines())

    def test_the_head_of_the_copyright_file_says_which_part_is_under_which_licence(self):
        head = packages.text(packages.DEB / "copyright")

        for words in ("MIT licence", "GNU Lesser General Public License, version 2.1 or any later",
                      "/usr/share/common-licenses/LGPL-2.1", "zlib/libpng licence",
                      "win32u.so and winewayland.so", "ddraw.dll", field("url").strip('"')):
            with self.subTest(words):
                self.assertIn(words, head)
        self.assertTrue(head.endswith("below.\n\n"))

    def test_the_overrides_are_the_four_checks_the_package_fails_by_design(self):
        overrides = packages.text(packages.DEB / "lintian-overrides")

        self.assertEqual(re.findall(r"(?m)^winsteam: (\S+)$", overrides), [
            "missing-dependency-on-libc", "shared-library-is-executable",
            "unstripped-binary-or-object", "no-changelog"])
        self.assertEqual([line for line in overrides.splitlines()
                          if not line.startswith(("# ", "winsteam: "))], [])


class BuildFixture(unittest.TestCase):
    """A small source tree with copies of the packaging files, and stand-ins for the tools that pack."""

    MANIFEST = ("module tool.sh\n"
                "data VERSION\n"
                "data lib/blob.so 755\n"
                "command tool tool.sh\n"
                "desktop winsteam-launcher\n"
                "icon scalable mark.svg\n"
                "icon 16 mark.svg\n")
    FILES = {"tool.sh": "echo tool\n", "VERSION": "7.8.9\n", "lib/blob.so": "blob\n",
             "mark.svg": "<svg/>\n", "LICENSE": "the first text\n",
             "patches/data/d7vk-steam-overlay/LICENSE": "the second text\n"}

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(os.path.realpath(directory.name))
        self.source = self.base / "source tree"
        (self.source / "packaging").mkdir(parents=True)
        for name in ("build.sh", "stage.sh", "winsteam.spec", "deb"):
            real = ROOT / "packaging" / name
            if real.is_dir():
                shutil.copytree(real, self.source / "packaging" / name)
            elif real.is_file():
                shutil.copy(real, self.source / "packaging" / name)
        (self.source / "packaging/manifest").write_text(self.MANIFEST)
        for name, text in self.FILES.items():
            (self.source / name).parent.mkdir(parents=True, exist_ok=True)
            (self.source / name).write_text(text)
        self.box = self.boxed()
        self.out = self.box.out

    def boxed(self, name="one", **settings):
        return packages.BuildBox(self.base / name, script=self.source / "packaging/build.sh", **settings)

    def built(self, kind, **extra):
        result = self.box.run(kind, str(self.out), **extra)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def expected(self):
        return dict(manifest.installed(*packages.FOLDERS, path=self.source / "packaging/manifest",
                                       kind=True), **packages.DEB_ADDED)


class DebBuildTests(BuildFixture):
    def test_the_root_is_the_staged_tree_with_the_three_files_of_the_format(self):
        self.built("deb")

        self.assertEqual(manifest.tree(self.box.box / "root"), self.expected())
        self.assertEqual((self.box.box / "root/usr/lib/winsteam" / manifest.KIND_FILE).read_text(),
                         "deb\n")

    def test_the_tool_packs_that_root_with_root_as_owner_in_a_compression_every_system_reads(self):
        result = self.built("deb")
        package = f"{self.out}/winsteam_7.8.9-1_amd64.deb"
        arguments = self.box.arguments("dpkg-deb")

        self.assertEqual(arguments[:3], ["-Zxz", "--root-owner-group", "--build"])
        self.assertEqual(arguments[4:], [package])
        self.assertEqual(Path(arguments[3]).parent.parent, self.box.scratch)
        self.assertEqual(result.stdout, package + "\n")
        self.assertEqual(result.stderr, "dpkg-deb: building package\n")
        self.assertEqual(Path(package).read_text(), "packed\n")

    def test_the_control_file_is_the_trees_with_the_version_and_the_size(self):
        self.built("deb")
        control = (self.box.box / "root/DEBIAN/control").read_text()
        ours = (self.source / "packaging/deb/control").read_text()

        self.assertTrue(control.startswith(ours))
        self.assertRegex(control[len(ours):], r"\AVersion: 7\.8\.9-1\nInstalled-Size: [1-9][0-9]*\n\Z")
        self.assertEqual(packages.control_fields(control)["Package"], "winsteam")

    def test_the_copyright_file_is_the_head_and_the_two_licence_texts(self):
        self.built("deb")

        self.assertEqual((self.box.box / "root/usr/share/doc/winsteam/copyright").read_text(),
                         (self.source / "packaging/deb/copyright").read_text()
                         + "the first text\nthe second text\n")

    def test_the_overrides_go_where_the_checker_looks_for_this_package(self):
        self.built("deb")

        self.assertEqual((self.box.box / "root/usr/share/lintian/overrides/winsteam").read_text(),
                         (self.source / "packaging/deb/lintian-overrides").read_text())

    def test_a_private_umask_does_not_reach_the_package(self):
        self.built("deb", umask=0o077)
        root = self.box.box / "root"

        self.assertEqual(manifest.tree(root), self.expected())
        self.assertEqual({path.stat().st_mode & 0o777 for path in root.rglob("*") if path.is_dir()},
                         {0o755})

    def test_the_scratch_folder_is_gone_and_the_tree_is_as_it_was(self):
        before = manifest.tree(self.source)
        self.built("deb")

        self.assertEqual(list(self.box.scratch.iterdir()), [])
        self.assertEqual(manifest.tree(self.source), before)
        self.assertEqual([path.name for path in self.out.iterdir()], ["winsteam_7.8.9-1_amd64.deb"])

    def test_a_folder_named_from_where_the_build_stands_is_made_and_printed_whole(self):
        result = self.box.run("deb", "dist/deep", cwd=self.base)

        self.assertEqual((result.returncode, result.stdout),
                         (0, f"{self.base}/dist/deep/winsteam_7.8.9-1_amd64.deb\n"))
        self.assertTrue((self.base / "dist/deep/winsteam_7.8.9-1_amd64.deb").is_file())

    def test_a_tool_that_fails_ends_the_build_with_no_file_named(self):
        self.box.flag("dpkg-deb-fails")

        result = self.box.run("deb", str(self.out))

        self.assertEqual((result.returncode, result.stdout), (3, ""))
        self.assertEqual(list(self.box.scratch.iterdir()), [])

    def test_a_staging_that_fails_ends_the_build_before_anything_is_packed(self):
        (self.source / "tool.sh").unlink()

        result = self.box.run("deb", str(self.out))

        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertIn("stage.sh: the manifest names a file that is not there: tool.sh\n", result.stderr)
        self.assertIsNone(self.box.arguments("dpkg-deb"))


class RpmBuildTests(BuildFixture):
    def test_the_tool_is_given_the_spec_the_tree_the_version_and_a_scratch_top(self):
        result = self.built("rpm")
        arguments = self.box.arguments("rpmbuild")
        top = arguments[2].removeprefix("_topdir ")

        self.assertEqual(arguments, [
            "-bb", "--define", f"_topdir {top}", "--define", f"winsteam_src {self.source}",
            "--define", "winsteam_version 7.8.9", f"{self.source}/packaging/winsteam.spec"])
        self.assertEqual(Path(top).parent, self.box.scratch)
        self.assertEqual(result.stderr, "rpmbuild: building\n")

    def test_the_package_is_moved_to_the_folder_and_its_path_is_all_that_is_printed(self):
        result = self.built("rpm")

        self.assertEqual(result.stdout, f"{self.out}/winsteam-test-1.x86_64.rpm\n")
        self.assertEqual((self.out / "winsteam-test-1.x86_64.rpm").read_text(), "packed\n")
        self.assertEqual(list(self.box.scratch.iterdir()), [])
        self.assertIsNone(self.box.arguments("dpkg-deb"))

    def test_a_tool_that_writes_no_package_is_said(self):
        self.box.flag("rpmbuild-writes-nothing")

        result = self.box.run("rpm", str(self.out))

        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertEqual(result.stderr, "rpmbuild: building\nbuild.sh: rpmbuild wrote no package\n")

    def test_a_tool_that_fails_ends_the_build_with_no_file_named(self):
        self.box.flag("rpmbuild-fails")

        result = self.box.run("rpm", str(self.out))

        self.assertEqual((result.returncode, result.stdout), (3, ""))
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertEqual(list(self.box.scratch.iterdir()), [])


class BuildRefusalTests(BuildFixture):
    USAGE = "usage: build.sh rpm|deb OUTDIR\n"

    def refused(self, code, message, *arguments, box=None):
        box = box or self.box
        result = box.run(*arguments)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (code, "", message))
        self.assertFalse(box.out.exists())
        self.assertIsNone(box.arguments("rpmbuild"))
        self.assertIsNone(box.arguments("dpkg-deb"))
        self.assertEqual(list(box.scratch.iterdir()), [])

    def test_a_format_and_a_folder_are_asked_for(self):
        self.refused(2, self.USAGE)
        self.refused(2, self.USAGE, "deb")
        self.refused(2, self.USAGE, "rpm", str(self.out), "more")

    def test_a_word_that_is_no_format_is_usage(self):
        for word in ("pacman", "appimage", "", "RPM"):
            with self.subTest(word):
                self.refused(2, self.USAGE, word, str(self.out))

    def test_without_the_converter_nothing_is_built_and_it_says_why(self):
        for kind in ("rpm", "deb"):
            with self.subTest(kind):
                self.refused(1, "build.sh: rsvg-convert is not installed, so the package would lack "
                             "the icon's PNG sizes\n", kind, str(self.base / kind / "out"),
                             box=self.boxed(kind, rsvg=False))

    def test_without_the_tool_that_packs_it_says_which_one_is_missing(self):
        for kind, tool, other in (("rpm", "rpmbuild", "dpkg-deb"), ("deb", "dpkg-deb", "rpmbuild")):
            with self.subTest(kind):
                self.refused(1, f"build.sh: {tool} is not installed\n", kind,
                             str(self.base / kind / "out"), box=self.boxed(kind, tools=(other,)))

    def test_a_tree_without_a_version_is_refused(self):
        (self.source / "VERSION").write_text("")

        self.refused(1, f"build.sh: no version in {self.source}/VERSION\n", "deb", str(self.out))


@unittest.skipUnless(all(shutil.which(tool) for tool in ("rpmbuild", "rpm", "rsvg-convert")),
                     "no rpmbuild, rpm and rsvg-convert here")
class BuiltRpmTests(unittest.TestCase):
    """The real tools on the real tree, where a system has them."""

    def test_the_package_read_back_holds_the_manifests_file_set_and_the_licence_files(self):
        with tempfile.TemporaryDirectory() as directory:
            built = subprocess.run(["sh", str(packages.BUILD), "rpm", directory],
                                   capture_output=True, text=True, timeout=300)
            self.assertEqual(built.returncode, 0, built.stderr[-2000:])
            package = built.stdout.strip()
            listed = subprocess.run(
                ["rpm", "-qp", "--qf", "[%{FILEMODES:octal} %{FILEUSERNAME}/%{FILEGROUPNAME} %{FILENAMES}\\n]",
                 package], capture_output=True, text=True, check=True).stdout
            version = subprocess.run(["rpm", "-qp", "--qf", "%{VERSION}-%{RELEASE}.%{ARCH}", package],
                                     capture_output=True, text=True, check=True).stdout
        rows = [line.split(" ", 2) for line in listed.splitlines()]

        self.assertEqual({name: int(mode, 8) & 0o777 for mode, _owner, name in rows
                          if not mode.startswith("40")},
                         dict(manifest.installed(*packages.FOLDERS, kind=True), **packages.RPM_LICENCES))
        self.assertEqual({owner for _mode, owner, _name in rows}, {"root/root"})
        self.assertEqual(version, (ROOT / "VERSION").read_text().strip() + "-1.x86_64")


@unittest.skipUnless(all(shutil.which(tool) for tool in ("dpkg-deb", "rsvg-convert")),
                     "no dpkg-deb and rsvg-convert here")
class BuiltDebTests(unittest.TestCase):
    """The real tools on the real tree, where a system has them."""

    def test_the_package_read_back_holds_the_manifests_file_set_and_the_formats_files(self):
        with tempfile.TemporaryDirectory() as directory:
            built = subprocess.run(["sh", str(packages.BUILD), "deb", directory],
                                   capture_output=True, text=True, timeout=300)
            self.assertEqual(built.returncode, 0, built.stderr[-2000:])
            package = built.stdout.strip()
            listed = subprocess.run(["dpkg-deb", "-c", package],
                                    capture_output=True, text=True, check=True).stdout
            version = subprocess.run(["dpkg-deb", "-f", package, "Version", "Architecture"],
                                     capture_output=True, text=True, check=True).stdout
        rows = [line.split(None, 5) for line in listed.splitlines()]
        added = {path: mode for path, mode in packages.DEB_ADDED.items() if path.startswith("/usr/")}

        self.assertEqual({row[5][1:]: packages.listed_mode(row[0]) for row in rows
                          if not row[0].startswith("d")},
                         dict(manifest.installed(*packages.FOLDERS, kind=True), **added))
        self.assertEqual({row[1] for row in rows}, {"root/root"})
        self.assertEqual(version, "Version: {}-1\nArchitecture: amd64\n".format(
            (ROOT / "VERSION").read_text().strip()))
