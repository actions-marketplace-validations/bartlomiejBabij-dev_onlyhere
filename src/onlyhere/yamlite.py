"""A small YAML reader that remembers line numbers.

Python has no YAML parser in its standard library, and onlyhere has no
dependencies. This reads the part of YAML that CI configs and compose files are
written in: block and flow collections, plain and quoted scalars, block scalars,
comments, anchors, aliases and merge keys.

Every scalar stays text, so 3.10 does not turn into 3.1, and it knows its line,
so a finding can point at it. Anything outside this subset raises YamlError;
callers skip the file instead of guessing.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any, NamedTuple


class YamlError(ValueError):
    pass


class Text(str):
    line: int = 0


def text_at(value: str, line: int) -> Text:
    text = Text(value)
    text.line = line
    return text


class _Line(NamedTuple):
    indent: int
    content: str


_KEY = re.compile(
    r"""(?P<key>"(?:[^"\\]|\\.)*" | '(?:[^']|'')*' | [^\s"'#\[\]{},&*!|>%@`][^\n]*?)\s*:(?=\s|$)""",
    re.VERBOSE,
)
_PROPERTY = re.compile(r"([&!][^\s\[\]{},]*)(?:\s+|$)")
_BLOCK_HEADER = re.compile(r"([|>])([+-]?\d?[+-]?)\s*(?:#.*)?$")
_ESCAPE = re.compile(r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|U([0-9a-fA-F]{8})|(.))", re.DOTALL)
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", '"': '"', "\\": "\\", "/": "/", " ": " "}


def load(source: str) -> Any:
    """Read the first document: dicts, lists, Text and None."""
    return _Reader(source).document()


def walk(node: Any) -> Iterator[tuple[str, Any]]:
    """Every (key, value) pair in a document, at any depth."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield key, value
            yield from walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk(value)


class _Reader:
    def __init__(self, source: str):
        self.lines = source.replace("\r\n", "\n").split("\n")
        self.at = 0
        self.anchors: dict[str, Any] = {}

    def document(self) -> Any:
        while self.at < len(self.lines) and self.lines[self.at].startswith(("%", "---")):
            rest = self.lines[self.at][3:].strip() if self.lines[self.at].startswith("---") else ""
            if rest and not rest.startswith("#"):
                raise YamlError("content on the document marker line")
            self.at += 1
        first = self.peek()
        if not first:
            return None
        node = self.node(first.indent)
        if self.peek():
            raise YamlError(f"line {self.at + 1}: unexpected indentation")
        return node

    def peek(self) -> _Line | None:
        """The next line with content, or None at the end of the document."""
        while self.at < len(self.lines):
            line = self.lines[self.at]
            content = line.lstrip(" ")
            if line.startswith(("---", "...")) and len(line.rstrip()) == 3:
                return None
            if content.strip() and not content.startswith("#"):
                if content.startswith("\t"):
                    raise YamlError(f"line {self.at + 1}: tab in indentation")
                return _Line(len(line) - len(content), content.rstrip())
            self.at += 1
        return None

    def node(self, indent: int) -> Any:
        line = self.peek()
        assert line is not None
        if _is_item(line.content):
            return self.sequence(indent)
        if _key(line.content):
            return self.mapping(indent)
        number = self.at
        self.at += 1
        return self.value(line.content, indent - 1, number)

    def sequence(self, indent: int) -> list:
        items = []
        while True:
            line = self.peek()
            if not line or line.indent != indent or not _is_item(line.content):
                break
            rest = line.content[1:].lstrip(" ")
            if rest and not rest.startswith("#") and (_is_item(rest) or _key(rest)):
                # "- a: 1" starts a nested block right after the dash.
                column = indent + len(line.content) - len(rest)
                self.lines[self.at] = " " * column + rest
                items.append(self.node(column))
            else:
                number = self.at
                self.at += 1
                items.append(self.value(rest, indent, number))
        self.check_dedent(indent)
        return items

    def mapping(self, indent: int) -> dict:
        result: dict[str, Any] = {}
        while True:
            line = self.peek()
            if not line or line.indent != indent or _is_item(line.content):
                break
            match = _key(line.content)
            if not match:
                raise YamlError(f"line {self.at + 1}: expected a key")
            number = self.at
            self.at += 1
            rest = line.content[match.end() :].strip()
            value = self.value(rest, indent, number, in_mapping=True)
            key = match["key"]
            if key == "<<":
                for merged in value if isinstance(value, list) else [value]:
                    if isinstance(merged, dict):
                        result = {**merged, **result}
            else:
                result[_unquote(key)] = value
        self.check_dedent(indent)
        return result

    def check_dedent(self, indent: int) -> None:
        line = self.peek()
        if line and line.indent > indent:
            raise YamlError(f"line {self.at + 1}: unexpected indentation")

    def value(self, rest: str, parent: int, number: int, in_mapping: bool = False) -> Any:
        """What follows "key:" or "-". `parent` is the indentation of that line."""
        anchor = None
        while True:
            found = _PROPERTY.match(rest)
            if not found:
                break
            if found[1].startswith("&"):
                anchor = found[1][1:]
            rest = rest[found.end() :]
        value = self.bare_value(rest, parent, number, in_mapping)
        if anchor:
            self.anchors[anchor] = value
        return value

    def bare_value(self, rest: str, parent: int, number: int, in_mapping: bool) -> Any:
        if not rest or rest.startswith("#"):
            line = self.peek()
            if line and (
                line.indent > parent or (in_mapping and line.indent == parent and _is_item(line.content))
            ):
                return self.node(line.indent)
            return None
        if rest[0] in "|>":
            return self.block_scalar(rest, parent, number)
        if rest[0] in "[{":
            return self.flow(rest, number)
        if rest[0] in "\"'":
            return self.quoted(rest, number)
        if rest[0] == "*":
            name = rest[1:].split()[0]
            if name not in self.anchors:
                raise YamlError(f"line {number + 1}: unknown alias {name}")
            return self.anchors[name]
        return self.plain(rest, parent, number)

    def plain(self, rest: str, parent: int, number: int) -> Text | None:
        parts = [_without_comment(rest)]
        while parts[-1] == rest or len(parts) > 1:  # a comment ends the scalar
            line = self.peek()
            if not line or line.indent <= parent or self.has_gap():
                break
            if _key(line.content):
                raise YamlError(f"line {self.at + 1}: unexpected key")
            parts.append(_without_comment(line.content))
            self.at += 1
        text = " ".join(parts)
        return None if text in ("~", "null", "Null", "NULL") else text_at(text, number + 1)

    def has_gap(self) -> bool:
        return self.at > 0 and self.lines[self.at - 1].lstrip().startswith("#")

    def quoted(self, rest: str, number: int) -> Text:
        source, end = rest, _closing_quote(rest)
        while end is None:
            if self.at >= len(self.lines):
                raise YamlError(f"line {number + 1}: quote is never closed")
            following = self.lines[self.at].strip()
            if re.search(r"(?<!\\)(?:\\\\)*\\$", source) and rest[0] == '"':
                source = source[:-1] + following  # an escaped line break
            else:
                source = source.rstrip() + " " + following
            self.at += 1
            end = _closing_quote(source)
        tail = source[end + 1 :].strip()
        if tail and not tail.startswith("#"):
            raise YamlError(f"line {number + 1}: text after a quoted value")
        return text_at(_unquote(source[: end + 1]), number + 1)

    def block_scalar(self, header: str, parent: int, number: int) -> Text:
        match = _BLOCK_HEADER.match(header)
        if not match:
            raise YamlError(f"line {number + 1}: bad block scalar")
        explicit = re.sub(r"\D", "", match[2])
        indent = parent + int(explicit) if explicit else None
        body = []
        while self.at < len(self.lines):
            line = self.lines[self.at]
            stripped = line.lstrip(" ")
            depth = len(line) - len(stripped)
            if stripped.strip():
                if indent is None:
                    if depth <= parent:
                        break
                    indent = depth
                if depth < indent:
                    break
            body.append(line[indent or 0 :])
            self.at += 1
        while body and not body[-1].strip():
            body.pop()
        joined = "\n".join(body)
        if match[1] == ">":
            joined = re.sub(r"(?<=\S)\n(?=\S)", " ", joined)
        ending = "" if not body or "-" in match[2] else "\n"
        return text_at(joined + ending, number + 2)

    def flow(self, rest: str, number: int) -> Any:
        source = rest
        while True:
            try:
                value, end = _Flow(source, number + 1, self.anchors).parse()
                break
            except _Incomplete:
                if self.at >= len(self.lines):
                    raise YamlError(f"line {number + 1}: bracket is never closed") from None
                source += "\n" + self.lines[self.at]
                self.at += 1
        tail = source[end:].strip()
        if tail and not tail.startswith("#"):
            raise YamlError(f"line {number + 1}: text after a bracket")
        return value


class _Incomplete(Exception):
    pass


class _Flow:
    """[a, b] and {a: 1}. Raises _Incomplete when the text ends too early."""

    def __init__(self, source: str, line: int, anchors: dict[str, Any]):
        self.source = source
        self.first_line = line
        self.anchors = anchors
        self.at = 0

    def parse(self) -> tuple[Any, int]:
        return self.value(), self.at

    def skip(self) -> str:
        """Move to the next significant character and return it."""
        while True:
            gap = re.compile(r"(?:\s+|(?:(?<=\s)|^)#[^\n]*)*").match(self.source, self.at)
            self.at = gap.end() if gap else self.at
            if self.at >= len(self.source):
                raise _Incomplete
            return self.source[self.at]

    def value(self) -> Any:
        start = self.skip()
        while start in "&!":
            found = _PROPERTY.match(self.source, self.at)
            if not found:
                raise YamlError("unsupported tag")
            self.at = found.end()
            start = self.skip()
        if start == "[":
            return self.items()
        if start == "{":
            return self.pairs()
        return self.scalar()

    def items(self) -> list:
        self.at += 1
        items = []
        while self.skip() != "]":
            value = self.value()
            if self.skip() == ":" and isinstance(value, Text):
                self.at += 1
                value = {str(value): self.value()}
            items.append(value)
            self.separator("]")
        self.at += 1
        return items

    def pairs(self) -> dict:
        self.at += 1
        pairs: dict[str, Any] = {}
        while self.skip() != "}":
            key = self.scalar()
            value = None
            if self.skip() == ":":
                self.at += 1
                if self.skip() not in ",}":
                    value = self.value()
            pairs[str(key)] = value
            self.separator("}")
        self.at += 1
        return pairs

    def separator(self, closing: str) -> None:
        character = self.skip()
        if character == ",":
            self.at += 1
        elif character != closing:
            raise YamlError(f"line {self.line()}: expected , or {closing}")

    def scalar(self) -> Any:
        line = self.line()
        start = self.source[self.at]
        if start in "\"'":
            end = _closing_quote(self.source[self.at :])
            if end is None:
                raise _Incomplete
            raw = self.source[self.at : self.at + end + 1]
            self.at += end + 1
            return text_at(_unquote(re.sub(r"\s*\n\s*", " ", raw)), line)
        match = re.compile(r"(?:[^,\[\]{}:#]|:(?![\s,\[\]{}]|$)|(?<!\s)#)+").match(self.source, self.at)
        if not match:
            raise YamlError(f"line {line}: unexpected {start!r}")
        self.at = match.end()
        if self.at >= len(self.source):
            raise _Incomplete
        text = re.sub(r"\s*\n\s*", " ", match[0].strip())
        if text.startswith("*") and text[1:] in self.anchors:
            return self.anchors[text[1:]]
        return text_at(text, line)

    def line(self) -> int:
        return self.first_line + self.source.count("\n", 0, self.at)


def _is_item(content: str) -> bool:
    return content == "-" or content.startswith("- ")


def _key(content: str) -> re.Match | None:
    match = _KEY.match(content)
    if match and match["key"][0] not in "\"'" and " #" in match["key"]:
        return None  # the colon is part of a comment
    return match


def _without_comment(text: str) -> str:
    return re.split(r"\s#", text, maxsplit=1)[0].rstrip()


def _closing_quote(text: str) -> int | None:
    """Where the quote that `text` starts with ends."""
    pattern = r'"(?:[^"\\]|\\.)*"' if text[0] == '"' else r"'(?:[^']|'')*'(?!')"
    match = re.match(pattern, text, re.DOTALL)
    return match.end() - 1 if match else None


def _unescape(found: re.Match) -> str:
    code = found[1] or found[2] or found[3]
    return chr(int(code, 16)) if code else _ESCAPES.get(found[4], found[0])


def _unquote(text: str) -> str:
    if text[:1] == '"' and text[-1:] == '"' and len(text) > 1:
        return _ESCAPE.sub(_unescape, text[1:-1])
    if text[:1] == "'" and text[-1:] == "'" and len(text) > 1:
        return text[1:-1].replace("''", "'")
    return text
