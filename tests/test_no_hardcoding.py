"""Nothing shipped depends on a version or a piece of hardware by name.

WinSteam was written, measured and debugged on one desktop, and its code kept
picking up that desktop's particulars: a release tag in a message, a runtime
name in four files, a USB product id deciding who is told about Steam Input.
Each of those works here and is wrong somewhere else, or on the next release.

So every literal of the shapes below, in the code the package installs, is
one of three things:

    read from the machine     nothing to write down, and nothing here
    a pin in a data file      patches/supported-tag, patches/compat-index.json,
                              patches/steam-runtimes.tsv, a payload's
                              provenance: not code, and not searched
    a literal in code         has to be in ALLOWED below, with its reason

ALLOWED is therefore the whole classification of what is left in code. A hit
that is not listed fails, and so does a listed literal that is no longer
there, so the list cannot drift into fiction.

Comments and docstrings are not searched: they may, and should, say which
release or which machine something was measured on.
"""

import io
import re
import tokenize
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# (file, literal) -> why it is in code. Literals are compared in lower case.
ALLOWED = {
    ("winsteam/gpu.py", "0x1002"):
        "PCI-SIG vendor id (AMD) in the one table that names a vendor; a "
        "vendor that is not listed is still enumerated, under its hex id",
    ("winsteam/gpu.py", "0x1022"):
        "PCI-SIG vendor id (AMD, as some integrated parts report it); same "
        "table",
    ("winsteam/gpu.py", "0x10de"):
        "PCI-SIG vendor id (NVIDIA); same table",
    ("winsteam/gpu.py", "0x8086"):
        "PCI-SIG vendor id (Intel); same table",
    ("winsteam/settings/ui.py", "0x28de/0x1304"):
        "the one device measured to need raw HID for Steam Input (a Steam "
        "Controller on its puck). It only adds a hint to that device's row "
        "and selects nothing; detection through the driver is to replace it",
}

SHAPES = {
    "release tag": re.compile(
        r"(?:cachyos-)?wineland-\d[\w.\-]*"
        r"|proton-(?:cachyos|salkim)-\d[\w.\-]*"
        r"|\b20[2-9]\d(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\b"),
    "runtime name": re.compile(r"SteamLinuxRuntime_\w+|steamrt\d+"),
    "connector": re.compile(
        r"\b(?:e?DP|HDMI(?:-[A-Z])?|DVI(?:-[A-Z])?|VGA|LVDS|DSI)-\d+\b"),
    "card number": re.compile(r"\bcard\d+\b|\brenderD\d+\b"),
    "PCI address or id": re.compile(
        r"\b[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]\b"
        r"|\b0x(?:10de|1002|1022|8086)\b"
        r"|\b(?:10de|1002|1022|8086):[0-9a-f]{4}\b", re.I),
    "USB id": re.compile(
        r"\b0x[0-9a-f]{4}/0x[0-9a-f]{4}\b|\b[0-9a-f]{4}:[0-9a-f]{4}\b"
        r"|\b(?:0x)?28de\b", re.I),
    # Not a version or a device, and here for the same reason: which of two
    # routes the cross-GPU payload takes depends on whether the machine lets
    # the user open /dev/udmabuf, so nothing WinSteam says may promise one.
    "payload route": re.compile(r"udmabuf|zero[- ]copy", re.I),
}


def shipped_files():
    """The code the package installs, read from the PKGBUILD's own list."""
    text = (ROOT / "PKGBUILD").read_text()
    block = re.search(r"local _modules=\(\n(.*?)\n\s*\)", text, re.S)
    assert block, "PKGBUILD no longer lists its modules the way this reads"
    files = [ROOT / name for name in block.group(1).split()]
    files += sorted((ROOT / "winsteam").rglob("*.py"))
    files += sorted((ROOT / "patches").glob("*.sh"))
    return [path for path in files if "__pycache__" not in path.parts]


def python_code(text):
    """The source with comments and docstrings blanked, line for line."""
    blank = []
    previous = None
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type == tokenize.COMMENT:
            blank.append((token.start, token.end))
        elif token.type == tokenize.STRING and (
                previous is None or previous.type in (
                    tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT,
                    tokenize.ENCODING)):
            # A string that is a statement by itself: a docstring.
            blank.append((token.start, token.end))
        if token.type not in (tokenize.NL, tokenize.COMMENT):
            previous = token
    lines = [list(line) for line in text.splitlines()]
    for (first_row, first_col), (last_row, last_col) in blank:
        for row in range(first_row, last_row + 1):
            if row > len(lines):
                break
            line = lines[row - 1]
            start = first_col if row == first_row else 0
            end = last_col if row == last_row else len(line)
            line[start:end] = " " * (min(end, len(line)) - start)
    return ["".join(line) for line in lines]


def shell_code(text):
    """The script with comment lines and trailing comments blanked."""
    lines = []
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            lines.append("")
            continue
        kept, quote, index = [], "", 0
        while index < len(line):
            char = line[index]
            if quote:
                if char == "\\" and quote == '"' and index + 1 < len(line):
                    kept.append(line[index:index + 2])
                    index += 2
                    continue
                if char == quote:
                    quote = ""
            elif char in "'\"":
                quote = char
            elif char == "#" and (index == 0 or line[index - 1] in " \t;"):
                break
            kept.append(char)
            index += 1
        lines.append("".join(kept))
    return lines


def hits():
    """Every (file, shape, literal, line number, line) found."""
    found = []
    for path in shipped_files():
        text = path.read_text(encoding="utf-8")
        lines = (python_code(text) if path.suffix == ".py"
                 else shell_code(text))
        relative = path.relative_to(ROOT).as_posix()
        for number, line in enumerate(lines, 1):
            for shape, pattern in SHAPES.items():
                for match in pattern.finditer(line):
                    found.append((relative, shape, match.group(0).lower(),
                                  number, line.strip()))
    return found


class StripperTests(unittest.TestCase):
    """The search is only as good as what it leaves in."""

    def test_python_comments_and_docstrings_go_and_strings_stay(self):
        code = python_code(
            '"""measured on wineland-11.0-20261124"""\n'
            'import os  # card7 on this machine\n'
            'def f():\n'
            '    """DP-2 here."""\n'
            '    return "DP-9"  # not DP-2\n')

        joined = "\n".join(code)
        self.assertNotIn("20261124", joined)
        self.assertNotIn("card7", joined)
        self.assertNotIn("DP-2", joined)
        self.assertIn('"DP-9"', joined)

    def test_shell_comments_go_and_quoted_hashes_stay(self):
        code = shell_code(
            '# wineland-11.0-20261124\n'
            'echo "card7 #not a comment"   # DP-2\n'
            'x=${y#prefix}; z=HDMI-A-1\n')

        joined = "\n".join(code)
        self.assertNotIn("20261124", joined)
        self.assertNotIn("DP-2", joined)
        self.assertIn("card7 #not a comment", joined)
        self.assertIn("${y#prefix}", joined)
        self.assertIn("HDMI-A-1", joined)

    def test_every_shape_matches_what_it_is_for(self):
        samples = {
            "release tag": ("wineland-11.0-20261124",
                            "cachyos-wineland-11.0-20260713.2rc-slr",
                            "nightly-20260906"),
            "runtime name": ("SteamLinuxRuntime_4", "steamrt4_platform_"),
            "connector": ("DP-2", "HDMI-A-1", "eDP-1"),
            "card number": ("card7", "renderD128"),
            "PCI address or id": ("0000:0c:00.0", "0x10de", "10de:1a2b"),
            "USB id": ("0x28DE/0x1304", "28de:1304"),
            "payload route": ("/dev/udmabuf", "zero-copy"),
        }
        for shape, texts in samples.items():
            for text in texts:
                with self.subTest(shape=shape, text=text):
                    self.assertTrue(SHAPES[shape].search(text))

    def test_what_the_code_legitimately_says_is_not_matched(self):
        for text in ('glob("SteamLinuxRuntime*")', 'glob("card[0-9]*-*")',
                     '"*_platform_*"', "x86_64_v3", "1700000000",
                     "#232136", "output.{n}.hdr.enable", "0xVVVV/0xPPPP"):
            with self.subTest(text=text):
                self.assertFalse(any(pattern.search(text)
                                     for pattern in SHAPES.values()))


class NoHardcodingTests(unittest.TestCase):
    def test_the_package_ships_what_is_searched(self):
        files = shipped_files()

        self.assertGreater(len(files), 60)
        for path in files:
            with self.subTest(path=path.name):
                self.assertTrue(path.is_file(), path)

    def test_no_unlisted_version_or_hardware_literal_is_in_shipped_code(self):
        unlisted = [
            f"{file}:{number}: {shape} {literal!r} in: {line}"
            for file, shape, literal, number, line in hits()
            if (file, literal) not in ALLOWED]

        self.assertEqual(
            unlisted, [],
            "\nRead it from the machine, move it to a data file, or list it "
            "in ALLOWED with the reason it has to be in code:\n  "
            + "\n  ".join(unlisted))

    def test_every_allowed_literal_is_still_there(self):
        present = {(file, literal) for file, _, literal, _, _ in hits()}

        self.assertEqual(sorted(set(ALLOWED) - present), [])

    def test_every_allowed_literal_has_a_reason(self):
        for key, reason in ALLOWED.items():
            with self.subTest(literal=key):
                self.assertGreater(len(reason.split()), 5)

    def test_the_prefix_app_id_is_never_spelled_out_where_it_is_exported(self):
        # WINSTEAM_APPID names the prefix, and a second installation has
        # another one. Two scripts exported the default as a number, so a
        # link or a registry edit for that installation ran as the first.
        for path in shipped_files():
            if path.suffix != ".sh":
                continue
            for number, line in enumerate(shell_code(path.read_text()), 1):
                if "SteamGameId=" in line or "SteamAppId=" in line:
                    with self.subTest(script=path.name, line=number):
                        self.assertIsNone(
                            re.search(r"Steam(?:Game|App)Id=\"?\d", line),
                            line.strip())

    def test_the_settings_note_promises_no_route_for_the_payload(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from winsteam.settings.ui import GpuAccelerationSection

        note = GpuAccelerationSection.CROSS_NOTES["bridged"]

        self.assertIn("system memory", note)
        self.assertIsNone(SHAPES["payload route"].search(note))

    def test_the_pins_are_in_data_files_that_exist(self):
        for name in ("supported-tag", "compat-index.json",
                     "compat-fingerprint", "steam-runtimes.tsv",
                     "data/wine-cross-gpu-cef/provenance",
                     "data/wine-cross-gpu-cef/built-against",
                     "data/d7vk-steam-overlay/provenance"):
            with self.subTest(name=name):
                self.assertTrue((ROOT / "patches" / name).is_file())


if __name__ == "__main__":
    unittest.main()
