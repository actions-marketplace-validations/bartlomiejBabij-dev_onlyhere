"""Assignments in a TOML file, with their table and line number.

tomllib only exists since Python 3.11 and does not report lines, so this walks
the file and hands out the raw right-hand sides. That is all the checks need.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import NamedTuple

_TABLE = re.compile(r"\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*(?:#.*)?")
_ASSIGNMENT = re.compile(
    r"""\s*((?:[\w-]+|"[^"]*"|'[^']*')(?:\s*\.\s*(?:[\w-]+|"[^"]*"|'[^']*'))*)\s*=\s*(.*)"""
)
_STRING = re.compile(r'"((?:[^"\\]|\\.)*)"|' + r"'([^']*)'")


class Entry(NamedTuple):
    table: str
    key: str
    raw: str
    line: int

    @property
    def strings(self) -> list[str]:
        return [first or second for first, second in _STRING.findall(self.raw)]

    @property
    def string(self) -> str:
        """The value if it is one string, else ""."""
        match = _STRING.fullmatch(self.raw.strip())
        return (match[1] or match[2] or "") if match else ""

    def field(self, name: str) -> str:
        """A string field of an inline table: { path = "../lib" }."""
        match = re.search(rf"""\b{re.escape(name)}\s*=\s*(?:"([^"]*)"|'([^']*)')""", self.raw)
        return (match[1] or match[2] or "") if match else ""


def entries(source: str) -> Iterator[Entry]:
    table = ""
    lines = source.splitlines()
    at = 0
    while at < len(lines):
        line, number = lines[at], at + 1
        at += 1
        header = _TABLE.fullmatch(line)
        if header:
            table = _plain_key(header[1])
            continue
        found = _ASSIGNMENT.fullmatch(line)
        if not found:
            continue
        raw = found[2]
        for quote in ('"""', "'''"):
            if raw.startswith(quote):
                while at < len(lines) and raw.count(quote) < 2:
                    raw += "\n" + lines[at]
                    at += 1
        raw = _without_comment(raw)
        while _open_brackets(raw) > 0 and at < len(lines):
            raw += "\n" + _without_comment(lines[at])
            at += 1
        yield Entry(table, _plain_key(found[1]), raw.strip(), number)


def _plain_key(key: str) -> str:
    return re.sub(r"\s*\.\s*", ".", key).replace('"', "").replace("'", "")


def _without_comment(text: str) -> str:
    return re.sub(r"""("(?:[^"\\]|\\.)*"|'[^']*')|\s*#.*""", lambda found: found[1] or "", text)


def _open_brackets(text: str) -> int:
    bare = _STRING.sub("", text)
    return sum(bare.count(c) for c in "[{") - sum(bare.count(c) for c in "]}")
