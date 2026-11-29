"""The PKGBUILD's fields against what the package holds and what its scripts call."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKGBUILD = (ROOT / "PKGBUILD").read_text()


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

    def test_the_readme_names_the_file_makepkg_writes(self):
        name = "winsteam-{}-{}-{}.pkg.tar.zst".format(
            field("pkgver"), field("pkgrel"), array("arch")[0])

        self.assertIn(name, (ROOT / "README.md").read_text())


class PatchSourceTests(unittest.TestCase):
    def test_no_shipped_patch_file_carries_a_co_author_line(self):
        patches = sorted((ROOT / "patches").rglob("*.patch"))
        carrying = [str(p.relative_to(ROOT)) for p in patches
                    if re.search(r"^co-authored-by:", p.read_text(errors="replace"), re.I | re.M)]

        self.assertGreaterEqual(len(patches), 7)
        self.assertEqual(carrying, [])


class ReadmePictureTests(unittest.TestCase):
    def test_every_local_picture_exists_and_is_no_theme_template(self):
        readme = (ROOT / "README.md").read_text()
        local = [src for src in re.findall(r'(?:src|srcset)="([^"]+)"', readme) if "://" not in src]

        self.assertGreaterEqual(len(local), 4)
        for src in local:
            with self.subTest(picture=src):
                self.assertTrue((ROOT / src).is_file())
                if src.endswith(".svg"):
                    self.assertNotIn("{{", (ROOT / src).read_text())


if __name__ == "__main__":
    unittest.main()
