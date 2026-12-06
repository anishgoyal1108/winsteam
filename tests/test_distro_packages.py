"""The RPM spec, the DEB control file and the script that builds both packages."""
import re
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
