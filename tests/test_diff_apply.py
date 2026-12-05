"""winsteam_compat's unified-diff apply and reverse check, alone and beside GNU patch."""

import difflib
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import winsteam_compat as compat  # noqa: E402

COMPAT = ROOT / "winsteam_compat.py"
HEADER = b"--- proton.orig\n+++ proton\n"


def function(name):
    """A function of the module; one that is not there fails the test that asks."""
    assert hasattr(compat, name), f"winsteam_compat has no {name}"
    return getattr(compat, name)


def patched(data, diff, reverse=False):
    return function("patched")(data, diff, reverse)


def numbered(count, first=1):
    return b"".join(b"line %d\n" % number for number in range(first, first + count))


def lines_of(data):
    parts = data.split(b"\n")
    return [part + b"\n" for part in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def make_diff(old, new, context=3):
    """A unified diff of two byte strings, with the marker for a last line without a newline."""
    before, after = lines_of(old), lines_of(new)
    out = [HEADER]
    for group in difflib.SequenceMatcher(None, before, after, autojunk=False).get_grouped_opcodes(context):
        a, b = group[0][1], group[-1][2]
        c, d = group[0][3], group[-1][4]
        out.append(b"@@ -%d,%d +%d,%d @@\n" % (a + 1 if b > a else a, b - a, c + 1 if d > c else c, d - c))
        for tag, i1, i2, j1, j2 in group:
            rows = ([(b" ", line) for line in before[i1:i2]] if tag == "equal" else
                    [(b"-", line) for line in before[i1:i2]] + [(b"+", line) for line in after[j1:j2]])
            for sign, line in rows:
                out.append(sign + line if line.endswith(b"\n")
                           else sign + line + b"\n\\ No newline at end of file\n")
    return b"".join(out)


def gnu_patch(data, diff, *flags):
    """What GNU patch makes of a file in a folder of its own: (exit status, the file afterwards)."""
    with tempfile.TemporaryDirectory() as directory:
        target = Path(directory) / "file"
        target.write_bytes(data)
        result = subprocess.run(["patch", "-f", "-s", "-p0", "-r", "-", *flags, str(target)],
                                input=diff, capture_output=True, cwd=directory, timeout=60)
        return result.returncode, target.read_bytes()


class ParseTests(unittest.TestCase):
    def parse(self, text):
        return function("parse_diff")(text)

    def refused(self, text, said):
        function("parse_diff")
        with self.assertRaises(compat.CompatError) as caught:
            self.parse(text)
        self.assertIn(said, str(caught.exception))

    def test_each_hunk_is_its_two_starts_and_its_signed_lines(self):
        hunks = self.parse(HEADER + b"@@ -3,2 +3,3 @@\n a\n-b\n+c\n+d\n@@ -10,1 +11,1 @@\n-x\n+y\n")

        self.assertEqual([tuple(hunk) for hunk in hunks], [
            (3, 3, [(b" ", b"a\n"), (b"-", b"b\n"), (b"+", b"c\n"), (b"+", b"d\n")]),
            (10, 11, [(b"-", b"x\n"), (b"+", b"y\n")])])

    def test_a_count_left_out_is_one(self):
        hunks = self.parse(b"@@ -7 +9 @@\n-x\n+y\n")

        self.assertEqual([tuple(hunk) for hunk in hunks], [(7, 9, [(b"-", b"x\n"), (b"+", b"y\n")])])

    def test_whatever_stands_before_the_first_hunk_is_skipped(self):
        hunks = self.parse(b"diff --git a/x b/x\nindex 1..2 100644\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-x\n+y\n")

        self.assertEqual(len(hunks), 1)

    def test_the_marker_takes_the_newline_from_the_line_before_it_alone(self):
        hunks = self.parse(b"@@ -1,2 +1,2 @@\n a\n-b\n\\ No newline at end of file\n+c\n")

        self.assertEqual(hunks[0].body, [(b" ", b"a\n"), (b"-", b"b"), (b"+", b"c\n")])

    def test_a_marker_after_the_last_line_of_a_hunk_is_read_before_the_next_hunk(self):
        hunks = self.parse(b"@@ -1 +1 @@\n-b\n+c\n\\ No newline at end of file\n@@ -9 +9 @@\n-x\n+y\n")

        self.assertEqual([hunk.body for hunk in hunks],
                         [[(b"-", b"b\n"), (b"+", b"c")], [(b"-", b"x\n"), (b"+", b"y\n")]])

    def test_the_payload_parses_into_its_four_hunks(self):
        hunks = self.parse((ROOT / "patches/data/wineland-local-proton.patch").read_bytes())

        self.assertEqual([(hunk.old_start, hunk.new_start, len(hunk.body)) for hunk in hunks],
                         [(1105, 1105, 50), (2320, 2330, 15), (2513, 2530, 14), (2554, 2577, 16)])

    def test_a_diff_without_a_hunk_is_refused(self):
        self.refused(HEADER, "the diff has no hunk")
        self.refused(b"", "the diff has no hunk")

    def test_a_line_after_a_hunk_that_starts_no_hunk_is_refused(self):
        self.refused(b"@@ -1 +1 @@\n-x\n+y\n-- \n", "not a unified diff of one file (line 4)")
        self.refused(b"@@ -1 +1 @@\n-x\n+y\n--- other\n+++ other\n@@ -1 +1 @@\n-x\n+y\n",
                     "not a unified diff of one file (line 4)")
        self.refused(b"@@ -a +1 @@\n-x\n+y\n", "not a unified diff of one file (line 1)")

    def test_a_hunk_that_ends_early_is_refused(self):
        self.refused(b"@@ -1,2 +1,2 @@\n a\n-b\n", "a hunk of the diff ends early (line 4)")
        self.refused(b"@@ -1,2 +1,2 @@\n a\nb\n+c\n", "a hunk of the diff ends early (line 3)")
        self.refused(b"@@ -1,2 +1,2 @@\n a\n\n+c\n", "a hunk of the diff ends early (line 3)")

    def test_a_hunk_longer_than_its_header_says_is_refused(self):
        self.refused(b"@@ -1,1 +1,2 @@\n a\n b\n", "a hunk of the diff is longer than it says (line 3)")
        self.refused(b"@@ -1,2 +1,1 @@\n a\n+b\n+c\n", "a hunk of the diff is longer than it says (line 3)")

    def test_a_diff_that_makes_or_empties_a_file_is_refused(self):
        self.refused(b"@@ -0,0 +1,2 @@\n+a\n+b\n", "the diff makes or empties a file (line 1)")
        self.refused(b"@@ -1,2 +0,0 @@\n-a\n-b\n", "the diff makes or empties a file (line 1)")


class PlaceTests(unittest.TestCase):
    """Where a hunk goes, and what is written."""

    def test_a_hunk_in_the_middle_goes_at_its_line(self):
        old = numbered(20)
        diff = HEADER + b"@@ -9,5 +9,5 @@\n line 9\n line 10\n-line 11\n+changed\n line 12\n line 13\n"

        self.assertEqual(patched(old, diff), old.replace(b"line 11\n", b"changed\n"))

    def test_a_hunk_at_the_first_line(self):
        old = numbered(8)
        diff = HEADER + b"@@ -1,3 +1,4 @@\n-line 1\n+first\n+second\n line 2\n line 3\n"

        self.assertEqual(patched(old, diff), b"first\nsecond\n" + numbered(7, 2))

    def test_a_hunk_at_the_last_line(self):
        old = numbered(8)
        diff = HEADER + b"@@ -6,3 +6,3 @@\n line 6\n line 7\n-line 8\n+last\n"

        self.assertEqual(patched(old, diff), numbered(7) + b"last\n")

    def test_lines_added_after_the_last_line(self):
        old = numbered(4)
        diff = HEADER + b"@@ -3,2 +3,4 @@\n line 3\n line 4\n+five\n+six\n"

        self.assertEqual(patched(old, diff), old + b"five\nsix\n")

    def test_several_hunks_each_go_in(self):
        old = numbered(40)
        new = old.replace(b"line 5\n", b"five\n").replace(b"line 20\n", b"").replace(
            b"line 33\n", b"line 33\nmore\n")

        self.assertEqual(patched(old, make_diff(old, new)), new)

    def test_a_hunk_without_context_goes_by_its_numbers(self):
        old = numbered(9)
        new = numbered(3) + b"in\n" + numbered(2, 4) + numbered(3, 7)

        diff = make_diff(old, new, context=0)

        self.assertIn(b"@@ -3,0 +4,1 @@", diff)
        self.assertEqual(patched(old, diff), new)
        self.assertEqual(patched(new, diff, reverse=True), old)

    def test_bytes_that_are_no_text_and_carriage_returns_are_kept(self):
        old = b"\xff\xfe one\r\ntwo\r\nthree\x00\r\n"
        new = old.replace(b"two\r\n", b"2\r\n")

        self.assertEqual(patched(old, make_diff(old, new)), new)

    def test_a_context_line_that_differs_refuses_the_hunk(self):
        old = numbered(20)
        diff = make_diff(old, old.replace(b"line 11\n", b"changed\n"))
        self.assertEqual(patched(old, diff), old.replace(b"line 11\n", b"changed\n"))

        for number in (8, 9, 10, 11, 12, 13, 14):
            with self.subTest(line=number):
                other = old.replace(b"line %d\n" % number, b"line %d \n" % number)

                self.assertIsNone(patched(other, diff))

    def test_one_hunk_that_does_not_fit_refuses_them_all(self):
        old = numbered(40)
        diff = make_diff(old, old.replace(b"line 5\n", b"five\n").replace(b"line 30\n", b"thirty\n"))

        self.assertIsNone(patched(old.replace(b"line 31\n", b"moved\n"), diff))
        self.assertIsNone(patched(old.replace(b"line 4\n", b"moved\n"), diff))

    def test_a_hunk_goes_in_once(self):
        old = numbered(20)
        diff = make_diff(old, old.replace(b"line 11\n", b"changed\n"))

        once = patched(old, diff)

        self.assertIsNone(patched(once, diff))

    def test_lines_added_twice_are_refused_the_second_time(self):
        old = numbered(6)
        diff = make_diff(old, numbered(3) + b"in\n" + numbered(3, 4))

        self.assertIsNone(patched(patched(old, diff), diff))

    def test_the_reverse_gives_the_file_back_and_is_refused_on_a_file_without_the_diff(self):
        old = numbered(40)
        new = old.replace(b"line 5\n", b"five\n").replace(b"line 20\n", b"").replace(
            b"line 33\n", b"line 33\nmore\n")
        diff = make_diff(old, new)

        self.assertEqual(patched(new, diff, reverse=True), old)
        self.assertIsNone(patched(old, diff, reverse=True))
        self.assertIsNone(patched(new, diff))

    def test_the_reverse_looks_where_the_new_side_says(self):
        # Two places hold the new lines; only the one the diff names for its new side is taken out.
        old = numbered(5) + b"x\n" + numbered(30, 6) + b"keep\n" + numbered(5, 40)
        new = numbered(5) + b"keep\n" + numbered(30, 6) + b"keep\n" + numbered(5, 40)
        diff = make_diff(old, new, context=0)

        self.assertEqual(patched(new, diff, reverse=True), old)


class NewlineTests(unittest.TestCase):
    """A file whose last line has no newline."""

    def test_a_change_elsewhere_leaves_the_last_line_as_it_is(self):
        old = numbered(20) + b"end"
        diff = make_diff(old, old.replace(b"line 3\n", b"three\n"))

        self.assertEqual(patched(old, diff), old.replace(b"line 3\n", b"three\n"))

    def test_the_last_line_is_matched_only_by_a_line_with_the_marker(self):
        old = numbered(5) + b"end"
        marked = HEADER + b"@@ -4,3 +4,3 @@\n line 4\n-line 5\n+five\n end\n\\ No newline at end of file\n"
        unmarked = HEADER + b"@@ -4,3 +4,3 @@\n line 4\n-line 5\n+five\n end\n"

        self.assertEqual(patched(old, marked), numbered(4) + b"five\nend")
        self.assertIsNone(patched(old, unmarked))
        self.assertIsNone(patched(old + b"\n", marked))
        self.assertEqual(patched(old + b"\n", unmarked), numbered(4) + b"five\nend\n")

    def test_a_diff_can_give_the_last_line_its_newline_and_take_it_away(self):
        without, with_one = numbered(3) + b"end", numbered(3) + b"end\n"
        gives = make_diff(without, with_one)
        takes = make_diff(with_one, without)

        self.assertIn(b"-end\n\\ No newline at end of file\n+end\n", gives)
        self.assertEqual(patched(without, gives), with_one)
        self.assertEqual(patched(with_one, takes), without)
        self.assertEqual(patched(with_one, gives, reverse=True), without)
        self.assertEqual(patched(without, takes, reverse=True), with_one)
        self.assertIsNone(patched(with_one, gives))

    def test_a_line_without_its_newline_that_lands_above_others_is_given_one(self):
        diff = HEADER + b"@@ -3 +3 @@\n-line 3\n+end\n\\ No newline at end of file\n"

        self.assertEqual(patched(numbered(3), diff), b"line 1\nline 2\nend")
        self.assertEqual(patched(numbered(3) + b"more\n", diff), b"line 1\nline 2\nend\nmore\n")
        self.assertIsNone(patched(b"line 1\nline 2\nend\nmore\n", diff, reverse=True))

    def test_an_empty_file_takes_no_hunk_with_lines_to_find(self):
        self.assertIsNone(patched(b"", HEADER + b"@@ -1 +1 @@\n-x\n+y\n"))


class OffsetTests(unittest.TestCase):
    """A file whose lines moved: the nearest exact place, as GNU patch finds it."""

    def setUp(self):
        self.old = numbered(60)
        self.new = self.old.replace(b"line 30\n", b"thirty\n")
        self.diff = make_diff(self.old, self.new)

    def test_lines_added_above_move_the_hunk_down(self):
        moved = b"new\n" * 7 + self.old

        self.assertEqual(patched(moved, self.diff), b"new\n" * 7 + self.new)

    def test_lines_removed_above_move_the_hunk_up(self):
        self.assertEqual(patched(self.old[len(numbered(9)):], self.diff),
                         self.new[len(numbered(9)):])

    def test_the_last_place_the_hunk_fits_is_tried_and_the_first(self):
        hunk = HEADER + b"@@ -5,3 +5,3 @@\n a\n-b\n+B\n c\n"

        self.assertEqual(patched(b"x\n" * 9 + b"a\nb\nc\n", hunk), b"x\n" * 9 + b"a\nB\nc\n")
        self.assertEqual(patched(b"a\nb\nc\n" + b"x\n" * 9, hunk), b"a\nB\nc\n" + b"x\n" * 9)

    def test_the_farthest_place_above_is_still_tried(self):
        hunk = HEADER + b"@@ -9,3 +9,3 @@\n a\n-b\n+B\n c\n"

        self.assertEqual(patched(b"a\nb\nc\n" + b"x\n" * 9, hunk), b"a\nB\nc\n" + b"x\n" * 9)

    def test_a_hunk_with_as_much_context_before_as_after_that_starts_the_file_is_looked_for(self):
        hunk = HEADER + b"@@ -1,3 +1,3 @@\n a\n-b\n+B\n c\n"

        self.assertEqual(patched(b"x\na\nb\nc\n", hunk), b"x\na\nB\nc\n")

    def test_a_place_before_the_first_line_is_no_place(self):
        # The first hunk sits 29 lines higher than it says, so the second is first tried above line 1.
        diff = HEADER + b"@@ -30 +30 @@\n-p\n+P\n@@ -25,3 +25,3 @@\n a\n-b\n+B\n c\n"

        self.assertEqual(patched(b"p\n" + b"x\n" * 20 + b"a\nb\nc\ny\ny\n", diff),
                         b"P\n" + b"x\n" * 20 + b"a\nB\nc\ny\ny\n")

    def test_the_nearer_place_wins(self):
        block = b"a\nb\nc\n"
        hunk = HEADER + b"@@ -10,3 +10,3 @@\n a\n-b\n+B\n c\n"
        near_above = b"x\n" * 7 + block + b"x\n" * 4 + block + b"x\n" * 9
        near_below = b"x\n" * 4 + block + b"x\n" * 4 + block + b"x\n" * 9

        self.assertEqual(patched(near_above, hunk),
                         b"x\n" * 7 + b"a\nB\nc\n" + b"x\n" * 4 + block + b"x\n" * 9)
        self.assertEqual(patched(near_below, hunk),
                         b"x\n" * 4 + block + b"x\n" * 4 + b"a\nB\nc\n" + b"x\n" * 9)

    def test_at_the_same_distance_the_place_below_wins(self):
        block = b"a\nb\nc\n"
        hunk = HEADER + b"@@ -10,3 +10,3 @@\n a\n-b\n+B\n c\n"
        both = b"x\n" * 6 + block + b"x\n" * 3 + block + b"x\n" * 9

        self.assertEqual(patched(both, hunk),
                         b"x\n" * 6 + block + b"x\n" * 3 + b"a\nB\nc\n" + b"x\n" * 9)

    def test_the_next_hunk_starts_from_where_the_one_before_it_went(self):
        block = b"a\nb\nc\n"
        diff = (HEADER + b"@@ -3,3 +3,3 @@\n p\n-q\n+Q\n r\n"
                + b"@@ -20,3 +20,3 @@\n a\n-b\n+B\n c\n")
        # The first hunk is ten lines lower; the second is tried ten lower too, before line 18.
        moved = (b"x\n" * 12 + b"p\nq\nr\n" + b"x\n" * 2 + block + b"x\n" * 9 + block + b"x\n" * 5)

        self.assertEqual(patched(moved, diff),
                         b"x\n" * 12 + b"p\nQ\nr\n" + b"x\n" * 2 + block + b"x\n" * 9
                         + b"a\nB\nc\n" + b"x\n" * 5)

    def test_a_hunk_is_never_put_above_the_one_before_it(self):
        block = b"a\nb\nc\n"
        diff = (HEADER + b"@@ -10,3 +10,3 @@\n p\n-q\n+Q\n r\n"
                + b"@@ -20,3 +20,3 @@\n a\n-b\n+B\n c\n")

        self.assertIsNone(patched(b"x\n" * 3 + block + b"x\n" * 3 + b"p\nq\nr\n" + b"x\n" * 20, diff))

    def test_a_hunk_that_fits_only_over_a_line_the_one_before_it_took_is_refused(self):
        self.assertIsNone(patched(b"x\n" * 9 + b"p\nq\na\nb\nc\n" + b"x\n" * 20,
                                  HEADER + b"@@ -10,3 +10,3 @@\n p\n-q\n+Q\n a\n"
                                  + b"@@ -11,3 +11,3 @@\n-q\n+Q\n a\n b\n"))

    def test_a_place_above_the_hunk_before_it_is_passed_over_for_one_below(self):
        block = b"a\nb\nc\n"
        diff = (HEADER + b"@@ -10,3 +10,3 @@\n p\n-q\n+Q\n r\n"
                + b"@@ -14,3 +14,3 @@\n a\n-b\n+B\n c\n")

        self.assertEqual(patched(b"x\n" * 6 + block + b"p\nq\nr\n" + b"x\n" * 9 + block + b"x\n" * 3, diff),
                         b"x\n" * 6 + block + b"p\nQ\nr\n" + b"x\n" * 9 + b"a\nB\nc\n" + b"x\n" * 3)

    def test_the_line_the_hunk_before_it_took_is_no_place_to_start(self):
        diff = (HEADER + b"@@ -10,3 +10,3 @@\n p\n-q\n+Q\n r\n"
                + b"@@ -14,3 +14,3 @@\n q\n-r\n+R\n x\n")

        self.assertEqual(patched(b"x\n" * 9 + b"p\nq\nr\n" + b"x\n" * 6 + b"q\nr\nx\n" + b"x\n" * 3, diff),
                         b"x\n" * 9 + b"p\nQ\nr\n" + b"x\n" * 6 + b"q\nR\nx\n" + b"x\n" * 3)

    def test_the_top_of_the_file_is_asked_for_by_the_line_the_hunk_names(self):
        # The first hunk sits 29 lines higher, yet the second names line 25 and so is looked for.
        diff = HEADER + b"@@ -30 +30 @@\n-p\n+P\n@@ -25,3 +25,3 @@\n-a\n+A\n b\n c\n"

        self.assertEqual(patched(b"p\n" + b"x\n" * 20 + b"a\nb\nc\ny\ny\n", diff),
                         b"P\n" + b"x\n" * 20 + b"A\nb\nc\ny\ny\n")

    def test_the_context_after_one_hunk_may_be_the_context_before_the_next(self):
        old = numbered(12)
        diff = (HEADER + b"@@ -2,3 +2,3 @@\n line 2\n-line 3\n+three\n line 4\n"
                + b"@@ -4,3 +4,3 @@\n line 4\n-line 5\n+five\n line 6\n")

        self.assertEqual(patched(old, diff),
                         old.replace(b"line 3\n", b"three\n").replace(b"line 5\n", b"five\n"))

    def test_a_hunk_that_starts_the_file_goes_nowhere_else(self):
        hunk = HEADER + b"@@ -1,3 +1,3 @@\n-a\n+A\n b\n c\n"

        self.assertEqual(patched(b"a\nb\nc\nx\n", hunk), b"A\nb\nc\nx\n")
        self.assertIsNone(patched(b"x\na\nb\nc\nx\n", hunk))
        self.assertIsNone(patched(b"a\nb\n", hunk))

    def test_a_hunk_with_less_context_before_it_that_starts_lower_is_looked_for(self):
        hunk = HEADER + b"@@ -2,3 +2,3 @@\n-a\n+A\n b\n c\n"

        self.assertEqual(patched(b"x\nx\nx\na\nb\nc\nx\n", hunk), b"x\nx\nx\nA\nb\nc\nx\n")

    def test_a_hunk_that_ends_the_file_goes_nowhere_else(self):
        hunk = HEADER + b"@@ -3,3 +3,3 @@\n a\n b\n-c\n+C\n"

        self.assertEqual(patched(b"x\nx\na\nb\nc\n", hunk), b"x\nx\na\nb\nC\n")
        self.assertEqual(patched(b"x\n" * 9 + b"a\nb\nc\n", hunk), b"x\n" * 9 + b"a\nb\nC\n")
        self.assertIsNone(patched(b"x\nx\na\nb\nc\nx\n", hunk))

    def test_a_hunk_that_ends_the_file_does_not_go_above_the_one_before_it(self):
        diff = (HEADER + b"@@ -1,3 +1,3 @@\n a\n-b\n+B\n c\n"
                + b"@@ -5,2 +5,2 @@\n b\n-c\n+C\n")

        self.assertIsNone(patched(b"a\nb\nc\n", diff))
        self.assertEqual(patched(b"a\nb\nc\nx\nb\nc\n", diff), b"a\nB\nc\nx\nb\nC\n")

    def test_lines_without_context_that_name_a_line_past_the_end_go_at_the_end(self):
        self.assertEqual(patched(numbered(3), HEADER + b"@@ -3,0 +4 @@\n+x\n"), numbered(3) + b"x\n")
        self.assertEqual(patched(numbered(3), HEADER + b"@@ -9,0 +10 @@\n+x\n"), numbered(3) + b"x\n")
        self.assertEqual(patched(numbered(3), HEADER + b"@@ -1,0 +2 @@\n+x\n"),
                         b"line 1\nx\nline 2\nline 3\n")


@unittest.skipUnless(shutil.which("patch"), "no patch program to compare with")
class BesideGnuPatchTests(unittest.TestCase):
    """The same file and diff given to GNU patch: what one writes the other writes."""

    def compare(self, data, diff):
        function("patched")
        for reverse in (False, True):
            flags = ("-R",) if reverse else ()
            try:
                ours = patched(data, diff, reverse)
            except compat.CompatError:
                ours = None
            status, theirs = gnu_patch(data, diff, "-F0", *flags)
            with self.subTest(reverse=reverse, data=data, diff=diff):
                self.assertEqual(ours is not None, status == 0)
                if ours is not None:
                    self.assertEqual(ours, theirs)
                    self.assertEqual(gnu_patch(data, diff, "-F3", *flags), (0, ours))

    def test_the_cases_of_the_other_classes(self):
        old = numbered(60)
        new = old.replace(b"line 5\n", b"five\n").replace(b"line 30\n", b"").replace(
            b"line 51\n", b"line 51\nmore\n")
        block = b"a\nb\nc\n"
        middle = HEADER + b"@@ -10,3 +10,3 @@\n a\n-b\n+B\n c\n"
        top = HEADER + b"@@ -1,3 +1,3 @@\n-a\n+A\n b\n c\n"
        bottom = HEADER + b"@@ -3,3 +3,3 @@\n a\n b\n-c\n+C\n"
        for data, diff in (
                (old, make_diff(old, new)), (new, make_diff(old, new)),
                (b"new\n" * 7 + old, make_diff(old, new)), (old[len(numbered(9)):], make_diff(old, new)),
                (old, make_diff(old, new, context=0)), (old, make_diff(old, new, context=1)),
                (old.replace(b"line 31\n", b"moved\n"), make_diff(old, new)),
                (numbered(5) + b"end", make_diff(numbered(5) + b"end", numbered(4) + b"five\nend")),
                (numbered(5) + b"end\n", make_diff(numbered(5) + b"end", numbered(4) + b"five\nend")),
                (numbered(3) + b"end", make_diff(numbered(3) + b"end", numbered(3) + b"end\n")),
                (numbered(3) + b"end\n", make_diff(numbered(3) + b"end\n", numbered(3) + b"end")),
                (b"x\n" * 7 + block + b"x\n" * 4 + block + b"x\n" * 9, middle),
                (b"x\n" * 4 + block + b"x\n" * 4 + block + b"x\n" * 9, middle),
                (b"x\n" * 6 + block + b"x\n" * 3 + block + b"x\n" * 9, middle),
                (b"x\n" * 9 + block, middle), (block + b"x\n" * 9, middle),
                (b"a\nb\nc\nx\n", top), (b"x\na\nb\nc\nx\n", top), (b"a\nb\n", top),
                (b"x\nx\na\nb\nc\n", bottom), (b"x\n" * 9 + block, bottom),
                (b"x\nx\na\nb\nc\nx\n", bottom),
                (b"x\nx\nx\na\nb\nc\nx\n", HEADER + b"@@ -2,3 +2,3 @@\n-a\n+A\n b\n c\n"),
                (numbered(12), HEADER + b"@@ -2,3 +2,3 @@\n line 2\n-line 3\n+three\n line 4\n"
                 + b"@@ -4,3 +4,3 @@\n line 4\n-line 5\n+five\n line 6\n"),
                (b"a\nb\nc\n", HEADER + b"@@ -1,3 +1,3 @@\n a\n-b\n+B\n c\n@@ -5,2 +5,2 @@\n b\n-c\n+C\n"),
                (b"a\nb\nc\nx\nb\nc\n",
                 HEADER + b"@@ -1,3 +1,3 @@\n a\n-b\n+B\n c\n@@ -5,2 +5,2 @@\n b\n-c\n+C\n"),
                (b"x\n" * 12 + b"p\nq\nr\n" + b"x\n" * 2 + block + b"x\n" * 9 + block + b"x\n" * 5,
                 HEADER + b"@@ -3,3 +3,3 @@\n p\n-q\n+Q\n r\n@@ -20,3 +20,3 @@\n a\n-b\n+B\n c\n"),
                (b"x\n" * 3 + block + b"x\n" * 3 + b"p\nq\nr\n" + b"x\n" * 20,
                 HEADER + b"@@ -10,3 +10,3 @@\n p\n-q\n+Q\n r\n@@ -20,3 +20,3 @@\n a\n-b\n+B\n c\n"),
                (numbered(3) + b"more\n",
                 HEADER + b"@@ -3 +3 @@\n-line 3\n+end\n\\ No newline at end of file\n"),
                (b"line 1\nline 2\nend\nmore\n",
                 HEADER + b"@@ -3 +3 @@\n-line 3\n+end\n\\ No newline at end of file\n"),
                (numbered(3) + b"more\n",
                 HEADER + b"@@ -2,2 +2,2 @@\n line 2\n-line 3\n+end\n\\ No newline at end of file\n"),
                (numbered(3), HEADER + b"@@ -3,0 +4 @@\n+x\n"),
                (numbered(3), HEADER + b"@@ -9,0 +10 @@\n+x\n"),
                (b"a\nb\nc\n" + b"x\n" * 9, HEADER + b"@@ -9,3 +9,3 @@\n a\n-b\n+B\n c\n"),
                (b"x\na\nb\nc\n", HEADER + b"@@ -1,3 +1,3 @@\n a\n-b\n+B\n c\n"),
                (b"p\n" + b"x\n" * 20 + b"a\nb\nc\ny\ny\n",
                 HEADER + b"@@ -30 +30 @@\n-p\n+P\n@@ -25,3 +25,3 @@\n a\n-b\n+B\n c\n"),
                (b"x\n" * 9 + b"p\nq\na\nb\nc\n" + b"x\n" * 20,
                 HEADER + b"@@ -10,3 +10,3 @@\n p\n-q\n+Q\n a\n@@ -11,3 +11,3 @@\n-q\n+Q\n a\n b\n"),
                (b"x\n" * 6 + block + b"p\nq\nr\n" + b"x\n" * 9 + block + b"x\n" * 3,
                 HEADER + b"@@ -10,3 +10,3 @@\n p\n-q\n+Q\n r\n@@ -14,3 +14,3 @@\n a\n-b\n+B\n c\n"),
                (b"x\n" * 9 + b"p\nq\nr\n" + b"x\n" * 6 + b"q\nr\nx\n" + b"x\n" * 3,
                 HEADER + b"@@ -10,3 +10,3 @@\n p\n-q\n+Q\n r\n@@ -14,3 +14,3 @@\n q\n-r\n+R\n x\n"),
                (b"p\n" + b"x\n" * 20 + b"a\nb\nc\ny\ny\n",
                 HEADER + b"@@ -30 +30 @@\n-p\n+P\n@@ -25,3 +25,3 @@\n-a\n+A\n b\n c\n"),
                (numbered(3), HEADER + b"@@ -1,0 +2 @@\n+x\n"),
        ):
            self.compare(data, diff)

    def test_files_and_diffs_made_at_random(self):
        rng = random.Random(4)
        words = [b"a\n", b"b\n", b"c\n", b"d\n", b"e\n", b"\n", b"  f\n"]
        for _ in range(150):
            old = [rng.choice(words) for _ in range(rng.randint(8, 40))]
            new = list(old)
            for _ in range(rng.randint(1, 4)):
                at = rng.randrange(len(new) + 1)
                if rng.random() < 0.5 and at < len(new):
                    del new[at:at + rng.randint(1, 2)]
                else:
                    new[at:at] = [rng.choice(words + [b"new\n"]) for _ in range(rng.randint(1, 2))]
            if new == old or not new:
                continue
            diff = make_diff(b"".join(old), b"".join(new), context=rng.choice((0, 1, 2, 3, 3)))
            # A side at line 0 is refused here and read as a new or removed file there.
            if b"@@ -0," in diff or b" +0," in diff:
                continue
            target = list(old)
            for _ in range(rng.choice((0, 0, 1, 2))):
                at = rng.randrange(len(target) + 1)
                if rng.random() < 0.5 and at < len(target):
                    del target[at]
                else:
                    target.insert(at, rng.choice(words + [b"other\n"]))
            data = b"".join(target)
            if rng.random() < 0.15:
                data = data.removesuffix(b"\n")
            if not data:
                continue
            self.compare(data, diff)
            done = patched(data, diff)
            if done:
                self.compare(done, diff)


class FileTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.old = numbered(20)
        self.new = self.old.replace(b"line 11\n", b"changed\n")
        self.target = self.tmp / "file"
        self.target.write_bytes(self.old)
        self.diff = self.tmp / "the.diff"
        self.diff.write_bytes(make_diff(self.old, self.new))

    def names(self):
        return sorted(path.name for path in self.tmp.iterdir())

    def test_apply_writes_the_result_under_a_new_file_of_the_same_mode(self):
        for mode in (0o755, 0o640):
            with self.subTest(mode=oct(mode)):
                self.target.write_bytes(self.old)
                self.target.chmod(mode)
                kept_open = self.target.open("rb")
                self.addCleanup(kept_open.close)

                self.assertIs(function("apply_diff")(self.target, self.diff), True)

                self.assertEqual(self.target.read_bytes(), self.new)
                self.assertEqual(self.target.stat().st_mode & 0o7777, mode)
                # The file a reader had open is the old one still.
                self.assertEqual(kept_open.read(), self.old)
                self.assertEqual(self.names(), ["file", "the.diff"])

    def test_a_diff_that_does_not_fit_writes_nothing(self):
        self.target.write_bytes(self.new)
        before = self.target.stat()

        self.assertIs(function("apply_diff")(self.target, self.diff), False)

        self.assertEqual(self.target.read_bytes(), self.new)
        self.assertEqual((self.target.stat().st_ino, self.target.stat().st_mtime_ns),
                         (before.st_ino, before.st_mtime_ns))
        self.assertEqual(self.names(), ["file", "the.diff"])

    def test_the_two_questions_write_nothing_and_answer_for_each_state(self):
        fits, applied = function("diff_fits"), function("diff_applied")

        self.assertEqual((fits(self.target, self.diff), applied(self.target, self.diff)), (True, False))
        self.target.write_bytes(self.new)
        self.assertEqual((fits(self.target, self.diff), applied(self.target, self.diff)), (False, True))
        self.target.write_bytes(b"something else\n")
        self.assertEqual((fits(self.target, self.diff), applied(self.target, self.diff)), (False, False))
        self.assertEqual(self.target.read_bytes(), b"something else\n")
        self.assertEqual(self.names(), ["file", "the.diff"])

    def test_a_file_that_cannot_be_read_is_an_error_that_names_it(self):
        for name in ("apply_diff", "diff_fits", "diff_applied"):
            for target, diff, missing in ((self.tmp / "none", self.diff, "none"),
                                          (self.target, self.tmp / "no.diff", "no.diff")):
                with self.subTest(function=name, missing=missing):
                    with self.assertRaises(function("CompatError")) as caught:
                        function(name)(target, diff)
                    self.assertIn(f"cannot read {self.tmp / missing}: ", str(caught.exception))

    def test_a_rename_that_fails_is_an_error_and_leaves_no_file_behind(self):
        function("apply_diff")
        with mock.patch.object(Path, "replace", side_effect=OSError(28, "No space left")):
            with self.assertRaises(compat.CompatError) as caught:
                compat.apply_diff(self.target, self.diff)

        self.assertIn(f"cannot write {self.target}: ", str(caught.exception))
        self.assertEqual(self.target.read_bytes(), self.old)
        self.assertEqual(self.names(), ["file", "the.diff"])

    @unittest.skipIf(os.geteuid() == 0, "root writes into a read-only folder")
    def test_a_folder_that_cannot_be_written_is_an_error_and_the_file_stays(self):
        self.tmp.chmod(0o555)
        self.addCleanup(self.tmp.chmod, 0o755)

        with self.assertRaises(function("CompatError")) as caught:
            function("apply_diff")(self.target, self.diff)

        self.assertIn(f"cannot write {self.target}: ", str(caught.exception))
        self.assertEqual(self.target.read_bytes(), self.old)
        self.assertEqual(self.names(), ["file", "the.diff"])


class CommandTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.old = numbered(20)
        self.new = self.old.replace(b"line 11\n", b"changed\n")
        self.target = self.tmp / "file"
        self.target.write_bytes(self.old)
        self.diff = self.tmp / "the.diff"
        self.diff.write_bytes(make_diff(self.old, self.new))

    def run_command(self, *arguments):
        result = subprocess.run([sys.executable, "-B", str(COMPAT), *map(str, arguments)],
                                capture_output=True, text=True, timeout=60)
        return result.returncode, result.stdout, result.stderr

    def test_apply_diff_puts_it_in_and_says_nothing(self):
        self.assertEqual(self.run_command("apply-diff", self.target, self.diff), (0, "", ""))
        self.assertEqual(self.target.read_bytes(), self.new)

    def test_apply_diff_on_a_file_it_does_not_fit_ends_with_one_and_says_so(self):
        self.target.write_bytes(self.new)

        self.assertEqual(self.run_command("apply-diff", self.target, self.diff),
                         (1, "", f"the diff does not go into {self.target} without fuzz; "
                          "nothing was written\n"))
        self.assertEqual(self.target.read_bytes(), self.new)

    def test_diff_applied_answers_by_its_exit_status_alone(self):
        self.assertEqual(self.run_command("diff-applied", self.target, self.diff), (1, "", ""))
        self.target.write_bytes(self.new)
        self.assertEqual(self.run_command("diff-applied", self.target, self.diff), (0, "", ""))
        self.assertEqual(self.target.read_bytes(), self.new)

    def test_a_diff_that_cannot_be_read_as_one_ends_with_two(self):
        self.diff.write_bytes(b"not a diff\n")

        for command in ("apply-diff", "diff-applied"):
            with self.subTest(command):
                self.assertEqual(self.run_command(command, self.target, self.diff),
                                 (2, "", "ERROR: the diff has no hunk\n"))
        self.assertEqual(self.target.read_bytes(), self.old)

    def test_a_word_left_out_ends_with_two(self):
        for command in ("apply-diff", "diff-applied"):
            with self.subTest(command):
                self.assertEqual(self.run_command(command, self.target),
                                 (2, "", f"ERROR: {command} needs more arguments\n"))

    def test_the_usage_names_both(self):
        status, _out, said = self.run_command()

        self.assertEqual(status, 2)
        self.assertIn("  apply-diff FILE DIFF ", said)
        self.assertIn("  diff-applied FILE DIFF ", said)


if __name__ == "__main__":
    unittest.main()
