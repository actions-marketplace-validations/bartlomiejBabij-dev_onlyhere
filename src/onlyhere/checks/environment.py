"""env-undocumented: variables that only your .env or your shell provides."""

from __future__ import annotations

import os
import posixpath
import re
from collections.abc import Iterator
from typing import NamedTuple

from .. import dotenv
from ..differences import KEPT_VARS
from ..git import LOCATION_VARS, Repo
from ..ignores import is_fine
from ..model import PROBLEM, WARNING, Check, Finding, Row, is_foreign, is_test

_CODE = (
    "*.js", "*.jsx", "*.ts", "*.tsx", "*.mjs", "*.cjs", "*.mts", "*.cts", "*.vue", "*.svelte", "*.astro",
    "*.py", "*.rb", "*.php", "*.go", "*.rs", "*.java", "*.kt", "*.cs", "*.ex", "*.exs", "*.prisma",
    "*.toml", "*.yml", "*.yaml", "*.sh", "Makefile", "Dockerfile*",
)  # fmt: skip

# How code asks for a variable, and the forms that come with a fallback.
_READ = r"""(?:process\.env(?:\.|\[["'])|import\.meta\.env\.|environ(?:\.get\(|\[)\s*["']|getenv\(\s*["']|ENV(?:\.fetch\(|\[)["']|(?<!\w)env\(\s*["']|Getenv\(["']|LookupEnv\(["']|env::var\(["']|env!\(["']|\$\{?|GetEnvironmentVariable\(["'])"""
_FALLBACK = r"""["'\]]*\s*(?:,\s*[^)\s]|\)?\s*(?:\|\||\?\?|\?:|\bor\b)|:-|:=|\)\s*\.unwrap_or)"""


# Settings of tools and services. Code that looks at them nearly always copes without.
_FOR_TOOLS = re.compile(
    r"(NODE|PYTHON|GIT|GITHUB|GH|GITLAB|AWS|AZURE|GOOGLE|GCP|CLOUDSDK|CHROME|PUPPETEER|PLAYWRIGHT|CYPRESS|GO"
    r"|RUST|CARGO|RUBY|BUNDLE|JAVA|JDK|MAVEN|GRADLE|CC|CXX|LD|COREPACK|TURBO|SENTRY)_?[A-Z0-9_]*"
    r"|DEBUG|VERBOSE|PORT|HOST|ENV|LOG_LEVEL"
)


class _Use(NamedTuple):
    path: str
    line: int
    has_fallback: bool


def env_undocumented(repo: Repo) -> Iterator[Finding]:
    for path in [*repo.untracked, *repo.ignored]:
        if dotenv.is_dotenv(path) and (repo.root / path).is_file() and not is_foreign(path):
            yield from _dotenv(repo, path)
    yield from _shell(repo)


def _dotenv(repo: Repo, path: str) -> Iterator[Finding]:
    template = dotenv.nearest_template(repo, path)
    unknown = dotenv.keys(repo.read(path)) - (dotenv.keys(repo.read(template)) if template else set())
    needed = {key: use for key, use in _uses(repo, unknown).items() if not use.has_fallback}
    if not needed:
        return
    names = list(needed)
    some = names[0] if len(names) == 1 else f"{len(names)} variables"
    yield Finding(
        "env-undocumented",
        PROBLEM,
        f"{some} from {path} {'is' if len(names) == 1 else 'are'} documented nowhere",
        needed[names[0]].path,
        needed[names[0]].line,
        elsewhere=f"{names[0]} is undefined, usually with an error far away from the cause",
        fix=f"add {' and '.join(f'{name}=' for name in names[:2])}{' and so on' if len(names) > 2 else ''} "
        f"to {template or posixpath.join(posixpath.dirname(path), '.env.example')}, without the values",
        rows=_rows(needed),
    )


def _shell(repo: Repo) -> Iterator[Finding]:
    if os.environ.get("CI"):
        return
    exported = {
        name
        for name in os.environ
        if len(name) > 3
        and not KEPT_VARS.fullmatch(name)
        and not _FOR_TOOLS.fullmatch(name)
        and name not in LOCATION_VARS
    }
    for template in dotenv.templates(repo):
        exported -= dotenv.keys(repo.read(template))
    needed = {key: use for key, use in _uses(repo, exported).items() if not use.has_fallback}
    if needed:
        names = list(needed)
        some = f"${names[0]} is" if len(names) == 1 else f"{len(names)} variables are"
        yield Finding(
            "env-undocumented",
            WARNING,
            f"{some} set in your shell, and the code reads {'it' if len(names) == 1 else 'them'}",
            needed[names[0]].path,
            needed[names[0]].line,
            elsewhere=f"{names[0]} is not set",
            fix="document it in .env.example or the README, or give it a default",
            rows=_rows(needed),
        )


def _uses(repo: Repo, names: set[str]) -> dict[str, _Use]:
    """Where code reads these variables, if no other file explains them."""
    if not names:
        return {}
    either = "|".join(sorted(map(re.escape, names)))
    read = re.compile(rf"{_READ}({either})(?![A-Za-z0-9_])({_FALLBACK})?")
    found: dict[str, _Use] = {}
    for path, line, text in repo.grep(rf"({either})", *_CODE):
        if is_foreign(path) or is_test(path) or len(text) > 1000:
            continue
        for match in read.finditer(text):
            if any(is_fine(repo, "env-undocumented", *subject) for subject in ((path, line), (match[1],))):
                continue
            use = _Use(path, line, bool(match[2]))
            earlier = found.get(match[1])
            # One place without a fallback is enough to break.
            if earlier is None or (earlier.has_fallback and not use.has_fallback):
                found[match[1]] = use
    if found:
        either = "|".join(sorted(map(re.escape, found)))
        for _, _, text in repo.grep(rf"({either})", "*.md", "*.mdx", "*.rst", "*.txt", "*.adoc", "app.json"):
            for name in re.findall(rf"(?<![A-Za-z0-9_])({either})(?![A-Za-z0-9_])", text):
                found.pop(name, None)
    return dict(sorted(found.items()))


def _rows(needed: dict[str, _Use]) -> list[Row]:
    if len(needed) == 1:
        return []
    rows = [Row(name, "", f"{use.path}:{use.line}") for name, use in needed.items()]
    return rows if len(rows) < 7 else [*rows[:5], Row(f"and {len(rows) - 5} more", "")]


CHECKS = (
    Check(
        id="env-undocumented",
        summary="Code reads a variable that only your .env or your shell sets",
        symptoms=(
            "KeyError: 'STRIPE_SECRET_KEY'",
            "TypeError: Cannot read properties of undefined (reading 'split')",
            "Error: connect ECONNREFUSED 127.0.0.1:5432",
        ),
        why="Your .env grew over the months. Git ignores it, as it should, so nobody else knows about the new "
        "keys until something breaks for them. Values are never read out or printed by this check.",
        fix="Commit a .env.example with every key and no real values, or give the variable a default in the code.",
        run=env_undocumented,
    ),
)
