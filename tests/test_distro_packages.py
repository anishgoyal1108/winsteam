"""The RPM spec, the DEB control file, the image's entry script and the script that builds release files."""
import hashlib
import http.server
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
import unittest.mock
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
            "python3 (>= 3.10)", "python3-pyqt6", "python3-pyqt6.qtsvg",
            "qt6-svg-plugins | libqt6svg6 (<< 6.7.2-5~)", "python3-pefile",
            "mawk | gawk", "procps", "curl", "xz-utils", "bzip2", "bubblewrap", "hicolor-icon-theme"])

    def test_the_bubblewrap_the_runtime_is_started_with_under_apparmor_is_a_dependency(self):
        fields = packages.control_fields()
        named = {field: [name for name in packages.names(fields.get(field, "")) if "bubblewrap" in name]
                 for field in ("Depends", "Recommends", "Suggests")}

        self.assertEqual(named, {"Depends": ["bubblewrap"], "Recommends": [], "Suggests": []})

    def test_qts_svg_plugins_are_a_dependency_a_system_that_keeps_them_in_the_library_meets_too(self):
        fields = packages.control_fields()
        named = [name for field in ("Depends", "Recommends", "Suggests")
                 for name in packages.names(fields.get(field, "")) if "svg-plugins" in name]
        ways = [way.strip() for way in "".join(named).split("|")]

        self.assertEqual(named, [name for name in packages.names(fields["Depends"]) if "svg" in name][1:])
        self.assertEqual(ways, ["qt6-svg-plugins", "libqt6svg6 (<< 6.7.2-5~)"])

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
        for name in ("build.sh", "stage.sh", "winsteam.spec", "deb", "appimage"):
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
    USAGE = "usage: build.sh rpm|deb|appimage|archive|sums OUTDIR\n"

    def refused(self, code, message, *arguments, box=None):
        box = box or self.box
        result = box.run(*arguments)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (code, "", message))
        self.assertFalse(box.out.exists())
        for tool in packages.STAND_INS:
            self.assertIsNone(box.arguments(tool))
        self.assertEqual(list(box.scratch.iterdir()), [])

    def test_a_format_and_a_folder_are_asked_for(self):
        self.refused(2, self.USAGE)
        self.refused(2, self.USAGE, "deb")
        self.refused(2, self.USAGE, "rpm", str(self.out), "more")

    def test_a_word_that_is_no_format_is_usage(self):
        for word in ("pacman", "AppImage", "", "RPM", "tar.gz", "archives", "sum", "SHA256SUMS"):
            with self.subTest(word):
                self.refused(2, self.USAGE, word, str(self.out))

    def test_without_the_converter_nothing_is_built_and_it_says_why(self):
        for kind in ("rpm", "deb", "appimage"):
            with self.subTest(kind):
                self.refused(1, "build.sh: rsvg-convert is not installed, so the package would lack "
                             "the icon's PNG sizes\n", kind, str(self.base / kind / "out"),
                             box=self.boxed(kind, rsvg=False))

    def test_without_the_tool_that_packs_it_says_which_one_is_missing(self):
        for kind, tool in (("rpm", "rpmbuild"), ("deb", "dpkg-deb"), ("appimage", "mksquashfs")):
            with self.subTest(kind):
                others = tuple(name for name in packages.STAND_INS if name != tool)
                self.refused(1, f"build.sh: {tool} is not installed\n", kind,
                             str(self.base / kind / "out"), box=self.boxed(kind, tools=others))

    def test_the_image_also_needs_the_tools_that_fetch_check_and_unpack(self):
        for tool in ("curl", "sha256sum", "tar"):
            with self.subTest(tool):
                self.refused(1, f"build.sh: {tool} is not installed\n", "appimage",
                             str(self.base / tool / "out"), box=self.boxed(tool, without=(tool,)))

    def test_the_archive_needs_the_tools_that_pack_and_compress(self):
        for tool in ("tar", "gzip"):
            with self.subTest(tool):
                self.refused(1, f"build.sh: {tool} is not installed\n", "archive",
                             str(self.base / tool / "out"), box=self.boxed(tool, without=(tool,)))

    def test_a_tree_without_a_version_is_refused(self):
        (self.source / "VERSION").write_text("")

        self.refused(1, f"build.sh: no version in {self.source}/VERSION\n", "deb", str(self.out))


class ReleaseFixture(BuildFixture):
    """The small tree with an installer in it and a manifest that lists itself, as a release needs."""

    MANIFEST = BuildFixture.MANIFEST + "data packaging/manifest\n"
    FILES = dict(BuildFixture.FILES, **{"install.sh": "echo the installer\n",
                                        "winsteam-mark.svg": "<svg>the mark</svg>\n"})

    def carried(self, top):
        """What the small tree's release unpacks to, as paths under a folder."""
        listed = manifest.installed(top, "/none", "/none", path=self.source / "packaging/manifest")
        return dict({path: mode for path, mode in listed.items() if path.startswith(top + "/")},
                    **{f"{top}/install.sh": 0o755, f"{top}/packaging/stage.sh": 0o755})


class ArchiveBuildTests(ReleaseFixture):
    NAME = "winsteam-7.8.9.tar.gz"
    TOP = "winsteam-7.8.9"

    def members(self, **extra):
        self.built("archive", **extra)
        return packages.archive_members(self.out / self.NAME)

    def test_one_folder_named_for_the_version_holds_the_installer_the_stager_and_what_the_manifest_lists(self):
        members = self.members()
        files = {"/" + name: mode for name, (kind, mode, _owner, _content) in members.items() if kind == "file"}

        self.assertEqual(files, self.carried("/" + self.TOP))
        self.assertEqual(len(files), 6)
        self.assertEqual({name.split("/")[0] for name in members}, {self.TOP})
        self.assertEqual({kind for kind, _mode, _owner, _content in members.values()}, {"file", "folder"})

    def test_every_file_in_it_is_the_trees(self):
        members = self.members()

        for name in ("install.sh", "packaging/stage.sh", "packaging/manifest", "tool.sh", "VERSION",
                     "lib/blob.so"):
            with self.subTest(name):
                self.assertEqual(members[f"{self.TOP}/{name}"][3], (self.source / name).read_bytes())

    def test_the_two_scripts_can_be_run_whatever_their_mode_in_the_tree(self):
        for name in ("install.sh", "packaging/stage.sh"):
            (self.source / name).chmod(0o644)
        members = self.members()

        self.assertEqual({name: members[f"{self.TOP}/{name}"][1] for name in ("install.sh", "packaging/stage.sh")},
                         {"install.sh": 0o755, "packaging/stage.sh": 0o755})

    def test_no_command_menu_entry_icon_or_kind_file_is_in_it(self):
        names = set(self.members())

        self.assertEqual({name for name in names if "bin/" in name or "share/" in name
                          or name.endswith((".desktop", ".png", ".svg", manifest.KIND_FILE))}, set())

    def test_every_entry_is_owned_by_root_whoever_built_it(self):
        members = self.members()

        self.assertEqual({owner for _kind, _mode, owner, _content in members.values()}, {(0, 0)})

    def test_the_path_is_the_only_line_on_stdout_and_nothing_is_said_beside_it(self):
        result = self.built("archive")

        self.assertEqual((result.stdout, result.stderr), (f"{self.out / self.NAME}\n", ""))
        self.assertEqual((self.out / self.NAME).stat().st_mode & 0o777, 0o644)
        self.assertEqual((self.out / self.NAME).read_bytes()[:2], b"\x1f\x8b")

    def test_what_the_stager_says_does_not_reach_stdout(self):
        with (self.source / "packaging/stage.sh").open("a") as script:
            script.write('echo "stage.sh: a remark"\n')

        result = self.built("archive")

        self.assertEqual((result.stdout, result.stderr),
                         (f"{self.out / self.NAME}\n", "stage.sh: a remark\n"))

    def test_no_icon_converter_is_needed_and_none_is_missed(self):
        self.box = self.boxed("bare", rsvg=False)
        result = self.box.run("archive", str(self.out))

        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (0, f"{self.out / self.NAME}\n", ""))

    def test_a_private_umask_does_not_reach_the_archive_or_what_is_in_it(self):
        members = self.members(umask=0o077)

        self.assertEqual({"/" + name: mode for name, (kind, mode, _owner, _content) in members.items()
                          if kind == "file"}, self.carried("/" + self.TOP))
        self.assertEqual({mode for kind, mode, _owner, _content in members.values() if kind == "folder"},
                         {0o755})
        self.assertEqual((self.out / self.NAME).stat().st_mode & 0o777, 0o644)

    def test_the_scratch_folder_is_gone_and_the_tree_is_as_it_was(self):
        before = manifest.tree(self.source)
        self.built("archive")

        self.assertEqual(list(self.box.scratch.iterdir()), [])
        self.assertEqual(manifest.tree(self.source), before)
        self.assertEqual([path.name for path in self.out.iterdir()], [self.NAME])

    def test_a_tool_that_fails_half_way_leaves_no_archive_and_names_none(self):
        self.box = self.boxed("failing", without=("tar",))
        tool = self.box.base / "tools/tar"
        tool.write_text('#!/bin/sh\n[ "$1" != -czf ] || echo half > "$2"\necho "tar: packing"\n'
                        'echo "tar: no space left" >&2\nexit 2\n')
        tool.chmod(0o755)

        result = self.box.run("archive", str(self.out))

        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (2, "", "tar: packing\ntar: no space left\n"))
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertEqual(list(self.box.scratch.iterdir()), [])

    def test_a_manifest_line_the_stager_cannot_read_is_not_carried_past_it(self):
        with (self.source / "packaging/manifest").open("a") as lines:
            lines.write("data not/there.txt\n")

        result = self.box.run("archive", str(self.out))

        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertEqual(result.stderr, "stage.sh: the manifest names a file that is not there: not/there.txt\n")
        self.assertEqual(list(self.out.iterdir()), [])


class SumsTests(BuildFixture):
    """The list of checksums over the files of one release, laid out in a folder as the jobs leave them."""

    FILES_OF_A_RELEASE = {"winsteam-7.8.9-1-x86_64.pkg.tar.zst": b"the pacman package\n",
                          "winsteam-7.8.9-1.x86_64.rpm": b"the rpm\n",
                          "winsteam_7.8.9-1_amd64.deb": b"the deb\n",
                          "WinSteam-7.8.9-x86_64.AppImage": b"the image\n",
                          "winsteam-7.8.9.tar.gz": b"the archive\n"}

    def setUp(self):
        super().setUp()
        self.out.mkdir()
        for name, data in self.FILES_OF_A_RELEASE.items():
            (self.out / name).write_bytes(data)
        self.sums = self.out / "SHA256SUMS"

    def lines(self):
        return [f"{hashlib.sha256(data).hexdigest()}  {name}" for name, data in self.FILES_OF_A_RELEASE.items()]

    def refused(self, message):
        result = self.box.run("sums", str(self.out))
        self.assertEqual((result.returncode, result.stdout, result.stderr), (1, "", message))
        self.assertEqual(list(self.box.scratch.iterdir()), [])

    def test_every_file_of_the_release_is_listed_by_its_bare_name_after_two_spaces(self):
        result = self.built("sums")

        self.assertEqual((result.stdout, result.stderr), (f"{self.sums}\n", ""))
        self.assertEqual(self.sums.read_text().splitlines(), self.lines())
        self.assertEqual(self.sums.stat().st_mode & 0o777, 0o644)

    def test_the_updater_finds_each_files_checksum_in_it_with_its_own_line_of_awk(self):
        program = re.search(r"""awk -v file="\$_file" '(.*?)' "\$TMP/SHA256SUMS["]""",
                            (ROOT / "winsteam-selfupdate.sh").read_text(), re.S)
        self.assertIsNotNone(program)
        self.built("sums")

        for name, data in self.FILES_OF_A_RELEASE.items():
            with self.subTest(name):
                found = subprocess.run(["awk", "-v", f"file={name}", program.group(1), str(self.sums)],
                                       capture_output=True, text=True, timeout=30)
                self.assertEqual(found.stdout, hashlib.sha256(data).hexdigest() + "\n")

    def test_the_tool_that_checks_a_download_accepts_the_list(self):
        self.built("sums")

        checked = subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=self.out, capture_output=True, text=True)

        self.assertEqual((checked.returncode, checked.stdout.splitlines()),
                         (0, [f"{name}: OK" for name in self.FILES_OF_A_RELEASE]))

    def test_anything_else_in_the_folder_is_not_listed_and_an_older_list_is_replaced(self):
        (self.out / "PKGBUILD").write_text("pkgrel=1\n")
        (self.out / "notes.rpm.txt").write_text("not a package\n")
        (self.out / "folder.deb.d").mkdir()
        self.sums.write_text("an older list\n")

        self.built("sums")

        self.assertEqual(self.sums.read_text().splitlines(), self.lines())

    def test_a_release_that_lacks_a_kind_of_file_gets_no_list(self):
        for name in self.FILES_OF_A_RELEASE:
            ending = re.search(r"\.(pkg\.tar\.zst|rpm|deb|AppImage|tar\.gz)$", name).group(0)
            with self.subTest(ending):
                kept = (self.out / name).read_bytes()
                (self.out / name).unlink()

                self.refused(f"build.sh: {self.out} holds no {ending} file\n")
                self.assertFalse(self.sums.exists())
                (self.out / name).write_bytes(kept)

    def test_a_folder_named_like_a_package_is_not_one(self):
        (self.out / "winsteam-7.8.9-1.x86_64.rpm").unlink()
        (self.out / "unpacked.rpm").mkdir()

        self.refused(f"build.sh: {self.out} holds no .rpm file\n")

    def test_two_files_of_one_kind_are_refused_whichever_kind_it_is(self):
        for name in self.FILES_OF_A_RELEASE:
            ending = re.search(r"\.(pkg\.tar\.zst|rpm|deb|AppImage|tar\.gz)$", name).group(0)
            with self.subTest(ending):
                (self.out / f"another{ending}").write_text("of an earlier build\n")

                self.refused(f"build.sh: {self.out} holds more than one {ending} file\n")
                self.assertFalse(self.sums.exists())
                (self.out / f"another{ending}").unlink()

    def test_a_refusal_leaves_an_older_list_as_it_was(self):
        self.sums.write_text("an older list\n")
        (self.out / "winsteam_7.8.9-1_amd64.deb").unlink()

        self.refused(f"build.sh: {self.out} holds no .deb file\n")
        self.assertEqual(self.sums.read_text(), "an older list\n")

    @unittest.skipIf(os.geteuid() == 0, "root reads a file without permissions")
    def test_a_file_that_cannot_be_read_leaves_an_older_list_as_it_was(self):
        self.sums.write_text("an older list\n")
        (self.out / "winsteam-7.8.9.tar.gz").chmod(0)

        result = self.box.run("sums", str(self.out))

        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertIn("winsteam-7.8.9.tar.gz", result.stderr)
        self.assertEqual(self.sums.read_text(), "an older list\n")
        self.assertEqual(list(self.box.scratch.iterdir()), [])

    def test_a_folder_that_is_not_there_is_refused_and_not_made(self):
        missing = self.base / "nowhere"
        result = self.box.run("sums", str(missing))

        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (1, "", f"build.sh: there is no folder {missing}\n"))
        self.assertFalse(missing.exists())

    def test_only_the_tool_that_sums_is_needed(self):
        self.box = self.boxed("bare", rsvg=False, tools=(), without=("tar", "gzip", "curl", "du", "ln"))

        self.assertEqual(self.built("sums").stdout, f"{self.sums}\n")

    def test_without_the_tool_that_sums_it_says_so(self):
        self.box = self.boxed("none", without=("sha256sum",))

        self.refused("build.sh: sha256sum is not installed\n")
        self.assertFalse(self.sums.exists())

    def test_a_private_umask_does_not_reach_the_list(self):
        self.built("sums", umask=0o077)

        self.assertEqual(self.sums.stat().st_mode & 0o777, 0o644)
        self.assertEqual(list(self.box.scratch.iterdir()), [])


class ImageFixture(ReleaseFixture):
    """The small tree of a release with pins of its own and the downloads they name in a folder."""

    NAME = "WinSteam-7.8.9-x86_64.AppImage"

    def setUp(self):
        super().setUp()
        self.pins = self.source / "packaging/appimage/pins"
        self.pins.parent.mkdir(exist_ok=True)
        self.image = self.box.box / "image"
        self.offer(packages.downloads())

    def offer(self, files, more=""):
        self.pins.write_text(packages.serve(self.base / "served", files) + more)

    def changed(self, kind, **replaced):
        """The downloads with the first one of a kind left out, or served under another name or content."""
        files = packages.downloads()
        index = [row[0] for row in files].index(kind)
        if replaced:
            files[index] = (kind, replaced.get("name", files[index][1]), replaced.get("data", files[index][2]))
        else:
            del files[index]
        return files

    def refused(self, message, code=1):
        result = self.box.run("appimage", str(self.out))
        self.assertEqual((result.returncode, result.stdout), (code, ""), result.stderr)
        self.assertIn(message, result.stderr)
        self.assertIsNone(self.box.arguments("mksquashfs"))
        self.assertFalse(self.out.exists() and list(self.out.iterdir()))
        self.assertEqual(list(self.box.scratch.iterdir()), [])


class ImageBuildTests(ImageFixture):
    def release(self):
        return self.carried("/release")

    def test_the_folder_that_is_packed_holds_the_entry_the_release_and_the_python(self):
        self.built("appimage")

        self.assertEqual(manifest.tree(self.image),
                         dict(self.release(), **packages.IMAGE_TOP, **packages.IMAGE_PYTHON))
        self.assertEqual(len(self.release()), 6)

    def test_the_release_in_it_is_the_installer_the_script_that_stages_and_what_the_manifest_lists(self):
        self.built("appimage")
        release = self.image / "release"

        for name in ("install.sh", "packaging/stage.sh", "packaging/manifest", "tool.sh", "lib/blob.so"):
            with self.subTest(name):
                self.assertEqual((release / name).read_bytes(), (self.source / name).read_bytes())
        self.assertFalse((release / manifest.KIND_FILE).exists())

    def test_the_wheels_are_installed_by_the_pinned_python_itself_from_the_files_alone(self):
        self.built("appimage")
        calls = (self.image / "python/calls").read_text().splitlines()
        scratch = Path(self.box.arguments("mksquashfs")[0]).parent

        self.assertEqual(calls, [
            "-m pip install --disable-pip-version-check --no-input --no-index --no-deps --no-compile "
            f"{scratch}/wheel/one-1.0-py3-none-any.whl {scratch}/wheel/two-2.0-cp314-x86_64.whl"])
        self.assertEqual((self.image / "python/lib/kept.py").read_text(), "# a module\n")

    def test_the_pins_go_with_the_python_they_built(self):
        self.built("appimage")

        self.assertEqual((self.image / "python/pins").read_text(), self.pins.read_text())

    def test_the_entry_script_is_the_trees_and_can_be_run_whatever_its_mode_there(self):
        self.assertTrue((self.source / "packaging/appimage/AppRun").is_file())
        (self.source / "packaging/appimage/AppRun").chmod(0o644)
        self.built("appimage")

        self.assertEqual((self.image / "AppRun").read_bytes(),
                         (ROOT / "packaging/appimage/AppRun").read_bytes())
        self.assertEqual((self.image / "AppRun").stat().st_mode & 0o777, 0o755)

    def test_the_desktop_file_and_the_icon_a_file_manager_shows_for_the_image(self):
        self.built("appimage")
        entry = dict(line.split("=", 1) for line
                     in (self.image / "winsteam.desktop").read_text().splitlines()[1:])

        self.assertEqual((self.image / "winsteam.desktop").read_text().splitlines()[0], "[Desktop Entry]")
        self.assertEqual(entry, {"Type": "Application", "Name": "WinSteam", "Exec": "AppRun",
                                 "Icon": "winsteam", "Terminal": "false", "Categories": "Game;",
                                 "Comment": "Per-game settings and launcher for the Windows Steam client"})
        self.assertEqual((self.image / "winsteam.svg").read_text(), "<svg>the mark</svg>\n")
        self.assertEqual(os.readlink(self.image / ".DirIcon"), "winsteam.png")
        self.assertRegex((self.image / "winsteam.png").read_text(),
                         rf"\A-w 256 -h 256 -o \S+/image/winsteam\.png {self.source}/winsteam-mark\.svg\n\Z")

    def test_the_tool_packs_that_folder_owned_by_root_in_a_compression_the_runtime_reads(self):
        result = self.built("appimage")
        arguments = self.box.arguments("mksquashfs")

        self.assertEqual(arguments[2:], ["-noappend", "-root-owned", "-no-xattrs", "-comp", "zstd"])
        self.assertEqual(Path(arguments[0]).name, "image")
        self.assertEqual(Path(arguments[0]).parent.parent, self.box.scratch)
        self.assertEqual(Path(arguments[1]).parent, Path(arguments[0]).parent)
        self.assertEqual(result.stderr, "pip: installing\nmksquashfs: packing\n")

    def test_the_image_is_the_runtime_with_the_packed_folder_behind_it_and_can_be_run(self):
        result = self.built("appimage")
        image = self.out / self.NAME

        self.assertEqual(result.stdout, f"{image}\n")
        self.assertEqual(image.read_bytes(), packages.RUNTIME + b"packed\n")
        self.assertEqual(image.stat().st_mode & 0o777, 0o755)

    def test_a_private_umask_does_not_reach_the_image(self):
        self.built("appimage", umask=0o077)

        self.assertEqual(manifest.tree(self.image),
                         dict(self.release(), **packages.IMAGE_TOP, **packages.IMAGE_PYTHON))
        self.assertEqual({path.stat().st_mode & 0o777 for path in self.image.rglob("*") if path.is_dir()},
                         {0o755})
        self.assertEqual((self.out / self.NAME).stat().st_mode & 0o777, 0o755)

    def test_the_scratch_folder_is_gone_and_the_tree_is_as_it_was(self):
        before = manifest.tree(self.source)
        self.built("appimage")

        self.assertEqual(list(self.box.scratch.iterdir()), [])
        self.assertEqual(manifest.tree(self.source), before)
        self.assertEqual([path.name for path in self.out.iterdir()], [self.NAME])

    def test_the_program_that_downloads_gets_the_environment_the_build_was_started_in(self):
        tool = self.box.base / "tools/curl"
        real = os.path.realpath(tool)
        tool.unlink()
        tool.write_text(f'#!/bin/sh\n: "${{SET_FOR_THE_DOWNLOADS:?}}"\nexec {real} "$@"\n')
        tool.chmod(0o755)

        with unittest.mock.patch.dict(os.environ, {"SET_FOR_THE_DOWNLOADS": "1"}):
            self.built("appimage")

        self.assertTrue((self.out / self.NAME).is_file())

    def test_a_download_that_does_not_have_its_pinned_checksum_ends_the_build(self):
        for kind, name, _data in packages.downloads()[:2] + packages.downloads()[3:]:
            with self.subTest(name):
                self.offer(packages.downloads())
                (self.base / "served" / name).write_bytes(b"something else\n")

                self.refused(f"build.sh: {name} does not have the checksum the pins give for it\n")

    def test_a_download_that_fails_ends_the_build(self):
        (self.base / "served/runtime-x86_64").unlink()

        self.refused("build.sh: could not download runtime-x86_64\n")

    def test_an_address_that_answers_with_an_error_is_a_failed_download_not_a_wrong_file(self):
        class NotThere(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_error(404)

            def log_message(self, *_words):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), NotThere)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        self.offer(packages.downloads()[:3],
                   more=f"runtime {'0' * 64} runtime-x86_64 http://127.0.0.1:{port}/not/there/runtime-x86_64\n")

        self.refused("build.sh: could not download runtime-x86_64\n")

    def test_a_line_of_the_pins_it_cannot_read_ends_the_build(self):
        self.offer(packages.downloads(), more="source 00 x.tar.gz file:///nowhere\n")

        self.refused("build.sh: the pins have a line this script cannot read: source\n")

    def test_pins_without_a_python_or_without_a_runtime_end_the_build(self):
        for kind, said in (("python", "build.sh: the pins name no Python\n"),
                           ("runtime", "build.sh: the pins name no runtime\n")):
            with self.subTest(kind):
                self.offer(self.changed(kind))

                self.refused(said)

    def test_a_python_that_does_not_unpack_where_the_install_looks_ends_the_build(self):
        self.offer(self.changed("python", data=packages.python_archive(top="cpython")))

        self.refused("build.sh: the pinned Python did not unpack to python/bin/python3\n")

    def test_wheels_that_do_not_install_end_the_build(self):
        failing = manifest.OWN_PYTHON.replace('"-m pip") ', '"-m pip") exit 1; ')
        self.offer(self.changed("python", data=packages.python_archive(interpreter=failing)))

        self.refused("", code=1)

    def test_the_last_line_of_the_pins_counts_without_its_newline(self):
        self.pins.write_text(self.pins.read_text().rstrip("\n"))

        self.assertEqual(self.built("appimage").stdout, f"{self.out / self.NAME}\n")

    def test_a_tool_that_fails_ends_the_build_with_no_file_named(self):
        self.box.flag("mksquashfs-fails")

        result = self.box.run("appimage", str(self.out))

        self.assertEqual((result.returncode, result.stdout), (3, ""))
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertEqual(list(self.box.scratch.iterdir()), [])


class ImagePinTests(unittest.TestCase):
    """packaging/appimage/pins as text: what a build of the image downloads."""

    def rows(self):
        return [line.split() for line in packages.text(packages.IMAGE_PINS).splitlines()
                if line and not line.startswith("#")]

    def test_every_line_is_a_kind_a_checksum_a_name_and_an_address_that_ends_in_the_name(self):
        self.assertGreaterEqual(len(self.rows()), 6)
        for row in self.rows():
            with self.subTest(row[2:3]):
                self.assertEqual(len(row), 4)
                kind, checksum, name, address = row
                self.assertIn(kind, ("python", "wheel", "runtime"))
                self.assertRegex(checksum, r"\A[0-9a-f]{64}\Z")
                self.assertRegex(name, r"\A[A-Za-z0-9._+-]+\Z")
                self.assertTrue(address.startswith("https://"))
                self.assertEqual(address.rsplit("/", 1)[1].replace("%2B", "+"), name)

    def test_one_python_one_runtime_and_no_address_that_moves(self):
        kinds = [row[0] for row in self.rows()]

        self.assertEqual((kinds.count("python"), kinds.count("runtime")), (1, 1))
        for _kind, _checksum, _name, address in self.rows():
            self.assertNotRegex(address, r"/(continuous|latest|nightly)/")

    def test_the_wheels_are_the_versions_the_installer_downloads_for_this_python(self):
        installer = (ROOT / "install.sh").read_text()
        pinned = re.search(r'^PINS="([^"]+)"$', installer, re.M).group(1).split()
        python = next(row[2] for row in self.rows() if row[0] == "python")
        tag = "cp3" + re.match(r"cpython-3\.(\d+)\.", python).group(1)
        wheels = [row[2] for row in self.rows() if row[0] == "wheel"]

        self.assertEqual(sorted(re.sub(r"[-_.]+", "-", name.split("-")[0]).lower() + "==" + name.split("-")[1]
                                for name in wheels),
                         sorted(pin.lower() for pin in pinned))
        for name in wheels:
            with self.subTest(name):
                self.assertRegex(name, rf"-({tag}-{tag}|cp3\d+-abi3|py3-none)-")
                self.assertRegex(name, r"-(any|\S*manylinux\S*x86_64)\.whl\Z")

    def test_the_python_is_a_standalone_build_for_any_x86_64_linux_and_new_enough(self):
        python = next(row[2] for row in self.rows() if row[0] == "python")
        minor = int(re.match(r"cpython-3\.(\d+)\.", python).group(1))

        self.assertGreaterEqual(minor, 10)
        self.assertTrue(python.endswith("-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"), python)


ENTRY = ROOT / "packaging" / "appimage" / "AppRun"

# Notes what it was started with and puts a launcher where the real one would be.
ENTRY_INSTALLER = """#!/bin/sh
printf '%s\\n' "$@" >> "$RECORD"
[ -z "${INSTALLER_ENDS:-}" ] || exit "$INSTALLER_ENDS"
[ "$1" != --uninstall ] || exit 0
mkdir -p "$2/bin"
cat > "$2/bin/winsteam-launcher" <<'EOF'
#!/bin/sh
{ echo "launcher $# ${APPDIR-unset} ${APPIMAGE-unset} ${ARGV0-unset} ${OWD-unset} $KEPT"; } >> "$RECORD"
exit 7
EOF
chmod 755 "$2/bin/winsteam-launcher"
"""


class EntryScriptTests(unittest.TestCase):
    """The script an image runs, in a folder shaped like the image with an installer that records."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(os.path.realpath(directory.name))
        self.image = self.base / "an image"
        self.home = self.base / "home"
        (self.image / "release").mkdir(parents=True)
        (self.image / "python").mkdir()
        self.home.mkdir()
        if ENTRY.is_file():
            shutil.copy(ENTRY, self.image / "AppRun")
        (self.image / "release/install.sh").write_text(ENTRY_INSTALLER)
        self.record = self.base / "record"

    def run_entry(self, *arguments, script=None, cwd=None, **environment):
        script = script or self.image / "AppRun"
        if not Path(script).exists():
            return subprocess.CompletedProcess([], 127, "", "no AppRun")
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home), "RECORD": str(self.record),
               "APPDIR": str(self.image), "APPIMAGE": "/somewhere/WinSteam.AppImage",
               "ARGV0": "./WinSteam.AppImage", "OWD": "/somewhere", "KEPT": "kept"}
        env.update(environment)
        return subprocess.run(["sh", str(script), *arguments], capture_output=True, text=True, cwd=cwd,
                              env={name: value for name, value in env.items() if value is not None},
                              timeout=60)

    def recorded(self):
        return self.record.read_text().splitlines() if self.record.is_file() else []

    def install_call(self, prefix):
        return ["--prefix", str(prefix), "--python", f"{self.image}/python"]

    def test_run_plainly_it_installs_with_the_images_python_and_opens_the_launcher(self):
        result = self.run_entry()

        self.assertEqual(self.recorded(), self.install_call(self.home / ".local")
                         + ["launcher 0 unset unset unset unset kept"])
        self.assertEqual((result.returncode, result.stderr), (7, ""))

    def test_asked_to_install_it_does_that_and_opens_nothing(self):
        result = self.run_entry("--install")

        self.assertEqual(self.recorded(), self.install_call(self.home / ".local"))
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_asked_to_uninstall_it_runs_the_releases_own_removal_for_that_prefix(self):
        result = self.run_entry("--uninstall")

        self.assertEqual(self.recorded(), ["--uninstall", "--prefix", str(self.home / ".local")])
        self.assertEqual(result.returncode, 0)

    def test_a_prefix_is_handed_on_whole_and_a_relative_one_is_under_the_current_folder(self):
        (self.base / "cwd").mkdir()
        for arguments, prefix in ((("--prefix", "/some where/"), "/some where"),
                                  (("--prefix=/other",), "/other"),
                                  (("--prefix", "rel"), self.base / "cwd/rel"),
                                  (("--install", "--prefix", "/a", "--prefix", "/b"), "/b")):
            with self.subTest(arguments):
                self.record.unlink(missing_ok=True)

                self.run_entry("--install", *arguments, cwd=self.base / "cwd")

                self.assertEqual(self.recorded(), self.install_call(prefix))

    def test_the_launcher_opened_is_the_one_under_the_prefix(self):
        result = self.run_entry("--prefix", str(self.base / "pre fix"))

        self.assertEqual(self.recorded()[-1:], ["launcher 0 unset unset unset unset kept"])
        self.assertTrue((self.base / "pre fix/bin/winsteam-launcher").is_file())
        self.assertEqual(result.returncode, 7)

    def test_an_installer_that_fails_ends_it_there_with_the_installers_code(self):
        result = self.run_entry(INSTALLER_ENDS="5")

        self.assertEqual(result.returncode, 5)
        self.assertEqual(self.recorded(), self.install_call(self.home / ".local"))

    def test_it_finds_its_folder_when_started_through_a_link_or_from_elsewhere(self):
        os.symlink(self.image, self.base / "link")

        self.run_entry("--install", script=self.base / "link/AppRun", cwd=self.home)

        self.assertEqual(self.recorded(), self.install_call(self.home / ".local"))

    def unpacked_image(self):
        """The image in a folder named as the runtime names the one it unpacks into."""
        self.image = self.image.rename(self.base / "appimage_extracted_0123abcd")
        return self.image

    def test_a_folder_the_runtime_unpacked_is_gone_when_the_run_ends_however_it_ends(self):
        for arguments, environment, code in (((), {}, 7), (("--install",), {}, 0), (("--uninstall",), {}, 0),
                                             (("--install",), {"INSTALLER_ENDS": "5"}, 5),
                                             (("--help",), {}, 0), (("--wibble",), {}, 2)):
            with self.subTest(arguments=arguments, **environment):
                self.setUp()
                image = self.unpacked_image()

                result = self.run_entry(*arguments, **environment)

                self.assertEqual(result.returncode, code, result.stderr)
                self.assertFalse(image.exists())

    def test_the_launcher_is_opened_after_the_unpacked_folder_is_gone(self):
        image = self.unpacked_image()
        (image / "release/install.sh").write_text(ENTRY_INSTALLER.replace(
            '{ echo "launcher', '[ ! -e "$UNPACKED" ] || echo "the folder is still there" >> "$RECORD"\n'
                                '{ echo "launcher'))

        self.run_entry(UNPACKED=str(image))

        self.assertEqual(self.recorded()[-2:], [f"{image}/python", "launcher 0 unset unset unset unset kept"])

    def test_a_folder_that_is_not_the_runtimes_or_was_not_run_by_it_stays(self):
        self.run_entry("--install")
        self.assertTrue((self.image / "AppRun").is_file())
        image = self.unpacked_image()

        for runtime in (None, ""):
            with self.subTest(runtime):
                self.run_entry("--install", APPIMAGE=runtime)

                self.assertTrue((image / "AppRun").is_file())

    def test_help_is_printed_and_a_wrong_call_is_usage(self):
        helped = self.run_entry("--help")
        self.assertEqual((helped.returncode, helped.stderr), (0, ""))
        self.assertTrue(helped.stdout.startswith(
            "usage: WinSteam.AppImage [--install | --uninstall] [--prefix DIR]\n"), helped.stdout)
        for words in ("--install ", "--uninstall ", "--prefix DIR ", "Nothing is\ndownloaded"):
            self.assertIn(words, helped.stdout)
        for arguments in (("--wibble",), ("--prefix",), ("--install", "more"), ("--install", "--prefix")):
            with self.subTest(arguments):
                wrong = self.run_entry(*arguments)

                self.assertEqual((wrong.returncode, wrong.stdout, wrong.stderr), (2, "", helped.stdout))
        self.assertEqual(self.recorded(), [])

    def test_without_a_home_the_installer_is_the_one_to_say_so(self):
        result = self.run_entry("--install", HOME=None, INSTALLER_ENDS="0")

        self.assertEqual(self.recorded(), self.install_call("/.local"))
        self.assertEqual(result.returncode, 0)

    def test_it_is_posix_shell_that_stops_on_the_first_failure(self):
        text = packages.text(ENTRY)

        self.assertTrue(text.startswith("#!/bin/sh\n"))
        self.assertIn("\nset -eu\n", text)
        self.assertEqual(ENTRY.stat().st_mode & 0o777, 0o755)
        for word in ("[[", "function ", "local ", "$'", "<<<"):
            self.assertNotIn(word, text)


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


class BuiltArchiveTests(unittest.TestCase):
    """The real tree packed with the tools of this system, read back."""

    def test_the_archive_holds_the_manifests_modules_and_data_and_the_two_scripts_as_the_tree_has_them(self):
        with tempfile.TemporaryDirectory() as directory:
            built = packages.BuildBox(directory, rsvg=False).run("archive", str(Path(directory) / "out"))
            self.assertEqual((built.returncode, built.stderr), (0, ""))
            members = packages.archive_members(built.stdout.strip())
        version = (ROOT / "VERSION").read_text().strip()
        top = f"/winsteam-{version}"
        wanted = {path: mode for path, mode in manifest.installed(top, "/none", "/none").items()
                  if path.startswith(top + "/")}
        wanted.update({f"{top}/install.sh": 0o755, f"{top}/packaging/stage.sh": 0o755})

        self.assertEqual(Path(built.stdout.strip()).name, f"winsteam-{version}.tar.gz")
        self.assertEqual({"/" + name: mode for name, (kind, mode, _owner, _content) in members.items()
                          if kind == "file"}, wanted)
        self.assertEqual([name for name, (kind, _mode, _owner, content) in members.items()
                          if kind == "file" and content != (ROOT / name.split("/", 1)[1]).read_bytes()], [])
        for asked in ("winsteam_launcher.py", "install.sh", "packaging/stage.sh", "packaging/manifest"):
            with self.subTest(asked):
                self.assertIn(f"{top[1:]}/{asked}", members)


@unittest.skipUnless(all(shutil.which(tool) for tool in ("mksquashfs", "unsquashfs", "rsvg-convert")),
                     "no mksquashfs, unsquashfs and rsvg-convert here")
class BuiltImageTests(unittest.TestCase):
    """The real tool that packs, on the real tree with downloads served from a folder."""

    def test_the_image_unpacked_again_holds_the_release_the_python_and_the_entry_owned_by_root(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(os.path.realpath(directory))
            tree = packages.tree_with_pins(base / "tree", packages.serve(base / "served", packages.downloads()))
            built = subprocess.run(["sh", str(tree / "packaging/build.sh"), "appimage", str(base / "out")],
                                   capture_output=True, text=True, timeout=300)
            self.assertEqual(built.returncode, 0, built.stderr[-2000:])
            image = Path(built.stdout.strip())
            start = image.read_bytes()[:len(packages.RUNTIME)]
            offset = ["-o", str(len(packages.RUNTIME))]
            subprocess.run(["unsquashfs", "-no-xattrs", *offset, "-d", str(base / "read"), str(image)],
                           capture_output=True, text=True, check=True)
            listed = subprocess.run(["unsquashfs", "-lls", *offset, str(image)],
                                    capture_output=True, text=True, check=True).stdout
            found = manifest.tree(base / "read")
            modes = {os.stat(base / "read" / name).st_mode & 0o777 for name in ("AppRun", "python/bin/python3")}
        release = {path: mode for path, mode in manifest.installed("/release", "/none", "/none").items()
                   if path.startswith("/release/")}
        release.update({"/release/install.sh": 0o755, "/release/packaging/stage.sh": 0o755})

        self.assertEqual(image.name, "WinSteam-{}-x86_64.AppImage".format(
            (ROOT / "VERSION").read_text().strip()))
        self.assertEqual(start, packages.RUNTIME)
        self.assertEqual(found, dict(release, **packages.IMAGE_TOP, **packages.IMAGE_PYTHON))
        self.assertEqual(modes, {0o755})
        self.assertEqual({line.split()[1] for line in listed.splitlines() if line[:1] in "-dl"},
                         {"root/root"})
