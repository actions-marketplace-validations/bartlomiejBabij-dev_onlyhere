"""import-case and not-in-git: imports that only resolve on this machine."""

from __future__ import annotations

import os
import posixpath
import re
from collections.abc import Iterator

from .. import dotenv
from ..differences import holds_source, is_build_output, is_dependency, is_junk, swallowed, unignore
from ..git import Repo, command
from ..ignores import is_fine
from ..model import PROBLEM, WARNING, Check, Finding, Row, is_foreign, is_test
from ..references import DOCS, SCRIPTS, STYLES, Reference, index, references

_DOC_SUFFIXES = tuple(pattern[1:] for pattern in DOCS)
_SCRIPT_SUFFIXES = tuple(pattern[1:] for pattern in SCRIPTS)
_LOOSE_SUFFIXES = (*_DOC_SUFFIXES, ".html", ".htm")  # links there always spell out the suffix
_STYLE_SUFFIXES = tuple(pattern[1:] for pattern in STYLES)

# Files that every machine creates for itself, so code may well mention them.
_CREATED_ON_DEMAND = re.compile(
    r"\.(sqlite3?|db|log|pid|sock|lock|cache|tmp|bak|zip|gz|tar|pdf|png|jpe?g|mp4)(-\w+)?$"
)
_WRITES = re.compile(r"""["'][wax]b?\+?["']|writ|save|dump|output|mkdir|touch|unlink|remove|delete|>""", re.I)
_CODE = (
    "*.js",
    "*.jsx",
    "*.ts",
    "*.tsx",
    "*.mjs",
    "*.cjs",
    "*.py",
    "*.rb",
    "*.php",
    "*.go",
    "*.rs",
    "*.java",
    "*.kt",
    "*.cs",
)


def import_case(repo: Repo) -> Iterator[Finding]:
    files = index(repo)
    wrong: dict[str, list[tuple[Reference, str]]] = {}
    for reference in references(repo):
        loose = reference.path.endswith(_LOOSE_SUFFIXES)
        if is_foreign(reference.path) or any(files.finds(base) for base in reference.bases):
            continue
        if loose and is_test(reference.path):
            continue
        for base in reference.bases:
            actual = files.finds_in_other_case(base)
            if actual and not (loose and actual.lower() != base.lower()):
                if not is_fine(repo, "import-case", reference.path, reference.line):
                    wrong.setdefault(actual, []).append((reference, base))
                break
    for actual, uses in wrong.items():
        reference, base = uses[0]
        only_docs = all(use.path.endswith(_DOC_SUFFIXES) for use, _ in uses)
        renamed = _new_name(repo, actual, base)
        if renamed:
            fix = f"git still has the old spelling: {command('mv', '--force', actual, renamed)}"
        else:
            fix = f"write it exactly like the file name: {posixpath.basename(actual)}"
        yield Finding(
            "import-case",
            WARNING if only_docs else PROBLEM,
            f"{reference.written} is {actual} in git",
            reference.path,
            reference.line,
            elsewhere=_not_found(reference) + ", because Linux tells upper and lower case apart",
            fix=fix,
            rows=_use_rows([use for use, _ in uses]),
        )


def _new_name(repo: Repo, actual: str, base: str) -> str:
    """The name on disk, if the file was renamed here and git did not notice."""
    if repo.exists_exactly(actual):
        return ""
    renamed = base + actual[len(base) :] if len(actual) >= len(base) else base
    return renamed if repo.exists_exactly(renamed) else ""


def not_in_git(repo: Repo) -> Iterator[Finding]:
    needed: dict[str, list[Reference]] = {}
    files = index(repo)
    for reference in [*references(repo), *_python_imports(repo)]:
        if any(files.finds(base) or files.finds_in_other_case(base) for base in reference.bases):
            continue
        local = next((found for found in map(files.finds_on_disk, reference.bases) if found), None)
        entry = _status_entry(repo, local) if local else None
        if entry and not _is_fine(repo, reference, entry):
            needed.setdefault(entry, []).append(reference)
    for entry, uses in needed.items():
        yield from _missing(repo, entry, uses)
    yield from _mentioned(repo, set(needed))


def _is_fine(repo: Repo, use: Reference, missing: str) -> bool:
    """People can mark the import as fine, or the file that is missing."""
    return is_fine(repo, "not-in-git", use.path, use.line) or is_fine(repo, "not-in-git", missing)


def _missing(repo: Repo, entry: str, uses: list[Reference]) -> Iterator[Finding]:
    rule = repo.ignore_rule(entry) if entry in repo.ignored else None
    code = holds_source(repo, entry)
    if rule and not rule.personal and is_build_output(entry) and not code:
        return  # everybody has to run the build first
    if rule is None:
        fix = command("add", entry)
    elif rule.personal:
        fix = (
            f"{command('add', '-f', entry)} "
            f"({rule.where} is your personal ignore file, so git status never showed it)"
        )
    elif swallowed(repo, rule, entry):
        fix = unignore(rule, entry)
    else:
        fix = f"{rule.where} ignores it on purpose, so make it optional, or let a setup step create it"
    count = len({use.path for use in uses})
    yield Finding(
        "not-in-git",
        PROBLEM if code or rule is None or rule.personal else WARNING,
        f"{entry} is not in git, but {uses[0].path if count == 1 else f'{count} files'} import{'s' if count == 1 else ''} it",
        uses[0].path,
        uses[0].line,
        elsewhere=_not_found(uses[0]),
        fix=fix,
        rows=_use_rows(uses),
    )


def _status_entry(repo: Repo, path: str) -> str | None:
    """How git status lists a file: by itself, or as part of a new or ignored directory."""
    local = {*repo.untracked, *repo.ignored}
    if is_dependency(repo, path) or any(is_dependency(repo, parent) for parent in _parents(path)):
        return None
    return next(
        (entry for entry in [path, *(parent + "/" for parent in _parents(path))] if entry in local), None
    )


def _parents(path: str) -> Iterator[str]:
    parent = posixpath.dirname(path)
    while parent:
        yield parent
        parent = posixpath.dirname(parent)


def _python_imports(repo: Repo) -> Iterator[Reference]:
    """Imports of local .py files. Python has many import roots, so this starts from the files."""
    modules: dict[str, str] = {}
    for path in _local_files(repo):
        if path.endswith(".py"):
            module = posixpath.dirname(path) if path.endswith("/__init__.py") else path[:-3]
            modules.setdefault(posixpath.basename(module), path)
    names = [
        name for name in modules if name.isidentifier() and name not in ("test", "tests", "setup", "conftest")
    ]
    if not names:
        return
    either = "|".join(names[:200])
    pattern = re.compile(
        rf"\s*(?:from\s+[\w.]*?\b({either})(?:\.[\w.]+)?\s+import\b|import\s+(?:\w+\.)*({either})\b"
        rf"|from\s+[\w.]+\s+import\s+(?:.*\W)?({either})\b)"
    )
    for path, line, text in repo.grep(rf"^[[:space:]]*(from|import)[[:space:]].*({either})", "*.py"):
        match = pattern.match(text)
        if match and not _is_optional(repo.read(path).splitlines(), line):
            name = next(group for group in match.groups() if group)
            yield Reference(path, line, _module(text, name), (modules[name],))


def _module(text: str, name: str) -> str:
    words = re.findall(r"[\w.]+", text)
    return next((word for word in words if word.split(".")[-1] == name), name).lstrip(".")


def _is_optional(lines: list[str], number: int) -> bool:
    """Whether the import is the first thing in a try block that handles its absence."""
    if number < 2 or lines[number - 2].strip() != "try:":
        return False
    return any(
        re.match(r"\s*except\b.*(ImportError|ModuleNotFoundError|Exception)|\s*except\s*:", line)
        for line in lines[number : number + 12]
    )


def _local_files(repo: Repo) -> Iterator[str]:
    """Files that are not in git, without dependencies, caches and build output."""
    for entry in [*repo.untracked, *repo.ignored]:
        if is_dependency(repo, entry) or is_junk(repo, entry):
            continue
        if is_build_output(entry) and not holds_source(repo, entry):
            continue
        if not entry.endswith("/"):
            yield entry
            continue
        seen = 0
        for directory, names, files in os.walk(repo.root / entry):
            relative = posixpath.relpath(
                str(directory).replace(os.sep, "/"), str(repo.root).replace(os.sep, "/")
            )
            names[:] = [
                name for name in names if not is_dependency(repo, f"{relative}/{name}") and name != ".git"
            ]
            yield from (f"{relative}/{file}" for file in files)
            seen += len(files)
            if seen > 2000:
                break


def _mentioned(repo: Repo, reported: set[str]) -> Iterator[Finding]:
    """Data and config files that code opens by name, such as open("config.local.json")."""
    names: dict[str, str] = {}
    for path in [*repo.untracked, *repo.ignored]:
        name = posixpath.basename(path)
        if (
            path in reported
            or path.endswith(("/", *_SCRIPT_SUFFIXES, ".py"))
            or "." not in name
            or _CREATED_ON_DEMAND.search(name)
            or dotenv.is_dotenv(path)
            or is_dependency(repo, path)
            or is_junk(repo, path)
            or is_build_output(path)
            or _has_example(repo, path)
        ):
            continue
        names.setdefault(name, path)
    if not names:
        return
    either = "|".join(re.escape(name) for name in list(names)[:200])
    uses: dict[str, list[Reference]] = {}
    for path, line, text in repo.grep(rf"[\"'`/]({either})[\"'`]", *_CODE):
        match = re.search(rf"[\"'`/]({either})[\"'`]", text)
        if match and not _WRITES.search(text) and not is_foreign(path):
            use = Reference(path, line, match[1], ())
            if not _is_fine(repo, use, names[match[1]]):
                uses.setdefault(names[match[1]], []).append(use)
    for path, mentions in uses.items():
        rule = repo.ignore_rule(path) if path in repo.ignored else None
        yield Finding(
            "not-in-git",
            WARNING,
            f"{path} only exists here, and the code asks for it",
            mentions[0].path,
            mentions[0].line,
            elsewhere=f"No such file or directory: {posixpath.basename(path)}",
            fix=f"commit an example next to it, or a default for when it is missing ({rule.where} ignores it)"
            if rule
            else command("add", path),
            rows=_use_rows(mentions),
        )


def _has_example(repo: Repo, path: str) -> bool:
    """config.json is documented if config.example.json or config.json.dist is in git."""
    directory, name = posixpath.split(path)
    stem = name.split(".")[0].lower()
    return any(
        posixpath.dirname(other) == directory
        and posixpath.basename(other).lower().startswith(stem)
        and re.search(r"example|sample|template|dist\b|default", posixpath.basename(other), re.I)
        for other in repo.files
    )


def _not_found(reference: Reference) -> str:
    """The error that other people get, in the words of the tool that prints it."""
    if reference.path.endswith(".py"):
        return f"ModuleNotFoundError: No module named '{reference.written}'"
    if reference.path.endswith(_SCRIPT_SUFFIXES):
        return f"Module not found: Can't resolve '{reference.written}'"
    if reference.path.endswith((*_LOOSE_SUFFIXES, *_STYLE_SUFFIXES)):
        return f"404 for {reference.written}"
    return f"{posixpath.basename(reference.written)}: No such file or directory"


def _use_rows(uses: list[Reference]) -> list[Row]:
    unique = list(dict.fromkeys((use.path, use.line, use.written) for use in uses))
    rows = [Row(f"{path}:{line}", written) for path, line, written in unique[:3]]
    if len(unique) == 1:
        return []
    return rows + ([Row(f"and {len(unique) - 3} more", "")] if len(unique) > 3 else [])


CHECKS = (
    Check(
        id="not-in-git",
        summary="Code imports a file that exists on your disk, but git ignores it or never got it",
        symptoms=(
            "Module not found: Can't resolve '@/lib/utils'",
            "ModuleNotFoundError: No module named 'app.settings_local'",
            "error TS2307: Cannot find module './config' or its corresponding type declarations.",
        ),
        why="A rule such as lib/ in .gitignore is meant for build output, but it also hides src/lib/. "
        "git status never mentions ignored files, so nothing looks wrong until somebody else builds it.",
        fix="Put a slash in front of the rule (/lib/) so it only matches at the top level, then git add the "
        "files. To see which rule hides a file: git check-ignore -v path/to/file.",
        run=not_in_git,
    ),
    Check(
        id="import-case",
        summary="An import spells a file name with other upper and lower case than git does",
        symptoms=(
            "Module not found: Error: Can't resolve './Button' in '/app/src'",
            "fatal error: Config.h: No such file or directory",
            "error TS1261: Already included file name differs from file name only in casing.",
        ),
        why="macOS and Windows find button.tsx when you ask for Button.tsx. Linux does not, and that is what "
        "CI, Docker and most servers run. Renaming only the case of a file makes it worse, because git "
        "keeps the old name by default.",
        fix="Write the import exactly like the file name. If you renamed the file, tell git: "
        "git mv --force button.tsx Button.tsx.",
        run=import_case,
    ),
)
