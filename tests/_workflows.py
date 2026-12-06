"""The workflow files read without a YAML library: the mappings, lists, words and text blocks they use."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / ".github" / "workflows"
KEY = re.compile(r"([A-Za-z][\w-]*):(?:\s+(.*))?$")


def _depth(line):
    return len(line) - len(line.lstrip(" "))


def _tokens(text):
    """Every line but blanks and comments as (depth, words, line number); a dash is a token of its own."""
    found = []
    for number, line in enumerate(text.splitlines()):
        words = line.strip()
        if not words or words.startswith("#"):
            continue
        if words == "-" or words.startswith("- "):
            found.append((_depth(line), "-", number))
            if words[2:].strip():
                found.append((_depth(line) + 2, words[2:].strip(), number))
        else:
            found.append((_depth(line), words, number))
    return found


def _word(word):
    if len(word) >= 2 and word[0] == word[-1] and word[0] in "'\"":
        return word[1:-1]
    return {"true": True, "false": False}.get(word, word)


class _Reader:
    def __init__(self, text):
        self.lines = text.splitlines()
        self.tokens = _tokens(text)
        self.at = 0

    def block(self, depth):
        """The list or the mapping whose lines stand at this depth."""
        if self.tokens[self.at][1] == "-":
            return self.items(depth)
        found = {}
        while self.at < len(self.tokens) and self.tokens[self.at][0] == depth:
            _depth_here, words, number = self.tokens[self.at]
            match = KEY.match(words)
            if not match:
                raise ValueError(f"line {number + 1} is no key: {words}")
            self.at += 1
            found[match.group(1)] = self.value(depth, match.group(2) or "", number)
        if self.at < len(self.tokens) and self.tokens[self.at][0] > depth:
            raise ValueError(f"line {self.tokens[self.at][2] + 1} is deeper than the block it stands in")
        return found

    def items(self, depth):
        found = []
        while self.at < len(self.tokens) and self.tokens[self.at][:2] == (depth, "-"):
            self.at += 1
            _depth_here, words, _number = self.tokens[self.at]
            if KEY.match(words):
                found.append(self.block(depth + 2))
            else:
                self.at += 1
                found.append(_word(words))
        return found

    def value(self, depth, rest, number):
        """What a key holds: a block of text, a nested list or mapping, or one word."""
        if rest == "|":
            return self.text(depth, number)
        if rest:
            return _word(rest)
        if self.at >= len(self.tokens) or self.tokens[self.at][0] <= depth:
            return None
        return self.block(self.tokens[self.at][0])

    def text(self, depth, number):
        """The lines under a key that ends in a bar, less the indent they share, comments in them kept."""
        end = number + 1
        while end < len(self.lines) and (not self.lines[end].strip() or _depth(self.lines[end]) > depth):
            end += 1
        taken = self.lines[number + 1:end]
        while taken and not taken[-1].strip():
            taken.pop()
        shared = min(_depth(line) for line in taken if line.strip())
        while self.at < len(self.tokens) and self.tokens[self.at][2] < end:
            self.at += 1
        return "".join(line[shared:] + "\n" for line in taken)


def read(text):
    """A workflow's text as nested mappings, lists, words and text blocks."""
    reader = _Reader(text)
    found = reader.block(0)
    if reader.at != len(reader.tokens):
        raise ValueError(f"line {reader.tokens[reader.at][2] + 1} was not read")
    return found


def load(name):
    return read((FOLDER / name).read_text())


def steps(job):
    """A job's steps by name; one that only uses an action is named for the action."""
    return {step.get("name", step.get("uses")): step for step in job["steps"]}


def filled(text, **matrix):
    """A step's text with the entry's values in place of the expressions that name them."""
    return re.sub(r"\$\{\{ matrix\.([\w-]+) \}\}", lambda match: str(matrix.get(match.group(1), "")), text)
