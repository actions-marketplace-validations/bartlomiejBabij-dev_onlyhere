"""Terminal output: colours, symbols and the live "still running" line."""

from __future__ import annotations

import os
import re
import shutil
import sys
import textwrap

STYLES = {"bold": "1", "dim": "2", "red": "31", "green": "32", "yellow": "33", "cyan": "36"}

UNICODE = {"ok": "✓", "bad": "✗", "warn": "!", "dot": "·", "rule": "─", "more": "…"}
ASCII = {"ok": "v", "bad": "x", "warn": "!", "dot": "-", "rule": "-", "more": "..."}

ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")


def strip_ansi(text: str) -> str:
    return ANSI.sub("", text)


def plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


class UI:
    """Writes to one stream and adapts to what that stream can show."""

    def __init__(self, stream=None, color: bool | None = None, quiet: bool = False):
        self.stream = stream or sys.stdout
        self.quiet = quiet
        self.tty = bool(getattr(self.stream, "isatty", lambda: False)())
        self.color = self._wants_color() if color is None else color
        self.symbols = UNICODE if self._can_encode("".join(UNICODE.values())) else ASCII
        self.width = min(shutil.get_terminal_size((96, 24)).columns, 110)
        self._line_open = False
        if hasattr(self.stream, "reconfigure"):
            # A file name the console cannot encode must not crash the report.
            self.stream.reconfigure(errors="replace")
        if self.color and os.name == "nt":
            os.system("")  # switches the Windows console to ANSI mode

    def _wants_color(self) -> bool:
        if os.environ.get("NO_COLOR"):
            return False
        if os.environ.get("FORCE_COLOR") not in (None, "", "0"):
            return True
        return self.tty and os.environ.get("TERM") != "dumb"

    def _can_encode(self, text: str) -> bool:
        try:
            text.encode(getattr(self.stream, "encoding", None) or "ascii")
        except (UnicodeEncodeError, LookupError):
            return False
        return True

    def paint(self, text: str, *styles: str) -> str:
        if not self.color or not styles or not text:
            return text
        return f"\x1b[{';'.join(STYLES[style] for style in styles)}m{text}\x1b[0m"

    def symbol(self, name: str) -> str:
        style = {"ok": "green", "bad": "red", "warn": "yellow"}.get(name)
        return self.paint(self.symbols[name], style, "bold") if style else self.symbols[name]

    def print(self, text: str = "") -> None:
        if self.quiet:
            return
        self.clear_live()
        self.stream.write(text + "\n")
        self.stream.flush()

    def wrapped(self, text: str, indent: int, first: str = "") -> None:
        """Print a paragraph with a hanging indent. `first` replaces the indent of line one."""
        lines = textwrap.wrap(
            text, max(self.width - indent, 40), break_long_words=False, break_on_hyphens=False
        )
        for number, line in enumerate(lines or [""]):
            self.print((first if number == 0 and first else " " * indent) + line)

    def shorten(self, text: str, width: int) -> str:
        more = self.symbols["more"]
        return text if len(text) <= width else text[: max(width - len(more), 0)] + more

    def live(self, text: str) -> None:
        """Show a line that the next output replaces. Does nothing when output is not a terminal."""
        if self.quiet or not self.tty:
            return
        self.stream.write("\r\x1b[K" + self.shorten(text, self.width - 1))
        self.stream.flush()
        self._line_open = True

    def clear_live(self) -> None:
        if self._line_open:
            self.stream.write("\r\x1b[K")
            self._line_open = False
