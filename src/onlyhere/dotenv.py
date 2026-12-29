"""Just enough .env parsing to talk about keys. Values are never printed."""

from __future__ import annotations

import posixpath
import re

from .git import Repo

_ENTRY = re.compile(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.-]*)\s*[=:]\s*(.*)")
_LIVE = re.compile(r"\.env(\..+)?|.+\.env|\.dev\.vars")
_TEMPLATE_WORDS = r"(example|sample|template|dist|defaults?|schema|tpl)"
_DOCUMENTATION = re.compile(
    rf"\.env([._-].+)?|.+\.env([._-]{_TEMPLATE_WORDS})?|env[._-]{_TEMPLATE_WORDS}|\.dev\.vars.*",
    re.IGNORECASE,
)


def parse(text: str) -> list[tuple[str, str]]:
    """(key, raw text) for every assignment. Quoted values may span several lines."""
    entries = []
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        match = _ENTRY.fullmatch(lines[index])
        index += 1
        if not match:
            continue
        block = [lines[index - 1]]
        quote = match[2][:1]
        if quote and quote in "\"'`" and quote not in match[2][1:]:
            closing = next((n for n in range(index, len(lines)) if quote in lines[n]), None)
            if closing is not None:
                block += lines[index : closing + 1]
                index = closing + 1
        entries.append((match[1], "\n".join(block)))
    return entries


def keys(text: str) -> set[str]:
    return {key for key, _ in parse(text)}


def is_dotenv(path: str) -> bool:
    return bool(_LIVE.fullmatch(posixpath.basename(path)))


def templates(repo: Repo) -> list[str]:
    """Tracked files that document variables, such as .env.example."""
    return [path for path in repo.files if _DOCUMENTATION.fullmatch(posixpath.basename(path))]


def nearest_template(repo: Repo, path: str) -> str | None:
    """The template that belongs to a .env file: same directory first, then the root."""
    directory = posixpath.dirname(path)
    found = {posixpath.dirname(template): template for template in reversed(templates(repo))}
    return found.get(directory) or found.get("")
