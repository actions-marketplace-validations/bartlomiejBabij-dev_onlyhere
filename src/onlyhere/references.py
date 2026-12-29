"""Which file points to which: imports, includes, stylesheets, images and links."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterator
from functools import lru_cache
from typing import NamedTuple

from .declared import read_json
from .git import SUBMODULE, SYMLINK, Repo

SCRIPTS = (
    "*.js",
    "*.jsx",
    "*.ts",
    "*.tsx",
    "*.mjs",
    "*.cjs",
    "*.mts",
    "*.cts",
    "*.vue",
    "*.svelte",
    "*.astro",
)
STYLES = ("*.css", "*.scss", "*.sass", "*.less", "*.styl")
PAGES = ("*.html", "*.htm")
DOCS = ("*.md", "*.markdown")
NATIVE = ("*.c", "*.h", "*.cc", "*.cpp", "*.cxx", "*.hh", "*.hpp", "*.m", "*.mm", "*.ino")

_QUOTED = r"""["'`]([^"'`$\n]+)["'`]"""
_IMPORT = re.compile(
    r"(?:\bfrom|\bimport|\b(?:require|import|requireActual|importActual|(?:jest|vi)\.(?:do)?[mM]ock)\s*\(|"
    r"\bnew URL\()\s*" + _QUOTED
)
_STYLE = re.compile(
    r"""@(?:import|use|forward)\s+(?:url\()?["']([^"']+)["']|\burl\(\s*["']?([^"')\s]+)["']?\s*\)"""
)
_PAGE = re.compile(r"""\b(?:src|href|poster)\s*=\s*["']([^"'\s]+)["']""")
_LINK = re.compile(r"\]\(\s*<?([^)\s>]+)")
_INCLUDE = re.compile(r'^\s*#\s*(?:include|import)\s*"([^"]+)"')
_COMMENT = re.compile(r"\s*(?://|\*|/\*|<!--|#(?!\s*(?:include|import)\b))")
_NOT_A_FILE = re.compile(r"[a-zA-Z][\w+.-]*:|//|/|#|\?|.*[{}<>$|%*\[\]]")

_SCRIPT_SUFFIX = re.compile(r"\.[cm]?jsx?$")


class Reference(NamedTuple):
    path: str
    line: int
    written: str  # exactly as in the file: ./Button
    bases: tuple[str, ...]  # what it can mean, relative to the repository


class Index:
    """Finds files the way a bundler does: src/Button also means src/Button.tsx."""

    def __init__(self, repo: Repo):
        self.repo = repo
        self.exact: dict[str, str] = {directory: directory for directory in repo.tracked_dirs}
        for path in repo.tracked:
            for name in _spellings(path):
                self.exact.setdefault(name, path)
        self.folded: dict[str, str] = {}
        for name, path in self.exact.items():
            self.folded.setdefault(name.lower(), path)
        self._elsewhere = tuple(
            path + "/" for path, entry in repo.tracked.items() if entry.mode in (SYMLINK, SUBMODULE)
        )

    def finds(self, base: str) -> bool:
        return any(name in self.exact for name in _without_suffix(base)) or base.startswith(self._elsewhere)

    def finds_in_other_case(self, base: str) -> str | None:
        """The tracked path that `base` would find if upper and lower case did not matter."""
        return next(
            (self.folded[name.lower()] for name in _without_suffix(base) if name.lower() in self.folded), None
        )

    def finds_on_disk(self, base: str) -> str | None:
        """The file on this machine that makes `base` work here."""
        for name in _without_suffix(base):
            directory, stem = posixpath.split(name)
            if (self.repo.root / name).is_file():
                return name
            for entry in sorted(self.repo.listing(directory)):
                path = posixpath.join(directory, entry)
                if entry.startswith(stem + ".") and (self.repo.root / path).is_file():
                    return path
            for entry in sorted(self.repo.listing(name)):
                if entry.startswith("index."):
                    return f"{name}/{entry}"
        return None


def _spellings(path: str) -> Iterator[str]:
    """a/b.test.ts, a/b.test, a/b and the Sass way to leave out an underscore."""
    directory, name = posixpath.split(path)
    while name:
        yield posixpath.join(directory, name)
        if name.startswith("_"):
            yield posixpath.join(directory, name[1:])
        name = name.rpartition(".")[0]


def _without_suffix(base: str) -> tuple[str, ...]:
    """TypeScript writes ./button.js for a file called button.ts."""
    shorter = _SCRIPT_SUFFIX.sub("", base)
    return (base,) if shorter == base else (base, shorter)


@lru_cache(maxsize=4)
def index(repo: Repo) -> Index:
    return Index(repo)


@lru_cache(maxsize=4)
def references(repo: Repo) -> tuple[Reference, ...]:
    return tuple(
        reference
        for source in (_scripts, _styles, _pages, _docs, _includes)
        for reference in source(repo)
        if reference.bases
    )


def _matches(repo: Repo, pattern: re.Pattern, grep: str, pathspecs: tuple[str, ...]) -> Iterator[tuple]:
    for path, line, text in repo.grep(grep, *pathspecs):
        if len(text) > 2000 or _COMMENT.match(text):
            continue  # minified, or not code
        for match in pattern.finditer(text):
            written = next((group for group in match.groups() if group), "").strip()
            if written:
                yield path, line, written


def _beside(path: str, written: str) -> tuple[str, ...]:
    """Resolve a relative path. Empty if it leaves the repository."""
    clean = re.split(r"[?#]", written.rsplit("!", 1)[-1])[0]
    target = posixpath.normpath(posixpath.join(posixpath.dirname(path), clean))
    return () if not clean or target.startswith(("..", "/")) else ("" if target == "." else target,)


def _scripts(repo: Repo) -> Iterator[Reference]:
    aliases = _Aliases(repo)
    grep = r"(from|import|require|requireActual|importActual|[mM]ock|URL)[[:space:]]*\(?[[:space:]]*[\"'`]"
    for path, line, written in _matches(repo, _IMPORT, grep, SCRIPTS):
        if written.startswith("."):
            yield Reference(path, line, written, _beside(path, written))
        elif not written.startswith("/"):
            yield Reference(path, line, written, aliases.expand(path, written))


def _styles(repo: Repo) -> Iterator[Reference]:
    grep = r"@(import|use|forward)[[:space:]]|url\("
    for path, line, written in _matches(repo, _STYLE, grep, STYLES):
        if not _NOT_A_FILE.match(written) and not written.startswith(("~", "@")):
            yield Reference(path, line, written, _beside(path, written))


def _pages(repo: Repo) -> Iterator[Reference]:
    for path, line, written in _matches(repo, _PAGE, r"(src|href|poster)[[:space:]]*=", PAGES):
        if not _NOT_A_FILE.match(written):
            yield Reference(path, line, written, _beside(path, written))


def _docs(repo: Repo) -> Iterator[Reference]:
    for path, line, written in _matches(repo, _LINK, r"\]\(", DOCS):
        if not _NOT_A_FILE.match(written):
            yield Reference(path, line, written, _beside(path, written.replace("%20", " ")))


def _includes(repo: Repo) -> Iterator[Reference]:
    by_name: dict[str, list[str]] = {}
    for path, line, written in _matches(
        repo, _INCLUDE, r'^[[:space:]]*#[[:space:]]*(include|import)[[:space:]]*"', NATIVE
    ):
        if not by_name:
            for file in repo.files:
                by_name.setdefault(posixpath.basename(file).lower(), []).append(file)
        # Compilers search many directories, so every file whose path ends like this will do.
        ending = "/" + posixpath.normpath(written).lstrip("./")
        similar = [
            file
            for file in by_name.get(posixpath.basename(written).lower(), [])
            if ("/" + file).lower().endswith(ending.lower())
        ]
        if not any(("/" + file).endswith(ending) for file in similar):
            found = tuple(file[: len(file) + 1 - len(ending)] + ending[1:] for file in similar)
            yield Reference(path, line, written, found or _beside(path, written))


class _Aliases:
    """@/lib/utils, by the "paths" in tsconfig.json or by the convention that @ means src."""

    def __init__(self, repo: Repo):
        self._rules: dict[str, list[tuple[str, str, bool]]] = {}  # directory: (prefix, target, wildcard)
        self._packages = {posixpath.dirname(path) for path in repo.named("package.json")}
        for path in repo.files:
            if re.fullmatch(r"(tsconfig|jsconfig)(\.[\w-]+)?\.json", posixpath.basename(path)):
                self._read(path, read_json(repo.read(path)).get("compilerOptions"))

    def _read(self, path: str, options: object) -> None:
        paths = options.get("paths") if isinstance(options, dict) else None
        if not isinstance(options, dict) or not isinstance(paths, dict):
            return
        directory = posixpath.dirname(path)
        base = posixpath.join(directory, str(options.get("baseUrl") or "."))
        for name, targets in paths.items():
            for target in targets if isinstance(targets, list) else ():
                full = posixpath.normpath(posixpath.join(base, str(target).rstrip("*") or "."))
                if not full.startswith(".."):
                    rule = (name.rstrip("*"), "" if full == "." else full, name.endswith("*"))
                    self._rules.setdefault(directory, []).append(rule)

    def expand(self, path: str, written: str) -> tuple[str, ...]:
        found = []
        written = re.split(r"[?#]", written)[0] if not written.startswith("#") else written
        for directory in _parents(path):
            for prefix, target, wildcard in self._rules.get(directory, ()):
                if written == prefix or (wildcard and written.startswith(prefix)):
                    found.append(posixpath.normpath(posixpath.join(target, written[len(prefix) :])))
            if directory in self._packages:
                if not found and written.startswith(("@/", "~/")):
                    found += [
                        posixpath.join(directory, "src", written[2:]),
                        posixpath.join(directory, written[2:]),
                    ]
                break
        return tuple(found)


def _parents(path: str) -> Iterator[str]:
    while path:
        path = posixpath.dirname(path)
        yield path
