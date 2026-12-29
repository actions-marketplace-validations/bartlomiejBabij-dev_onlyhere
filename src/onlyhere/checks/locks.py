"""lockfile: when an install on another machine does not give the same packages."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterator
from typing import Any

from .. import tomlite, yamlite
from ..declared import line_of, read_json
from ..git import Repo, command
from ..model import PROBLEM, WARNING, Check, Finding, Row, is_foreign
from ..versions import overlap, parse

# lockfile: (its manifest, the command that insists on it, the tool)
_LOCKS = {
    "package-lock.json": ("package.json", "npm ci", "npm"),
    "npm-shrinkwrap.json": ("package.json", "npm ci", "npm"),
    "yarn.lock": ("package.json", "yarn install --frozen-lockfile", "Yarn"),
    "pnpm-lock.yaml": ("package.json", "pnpm install --frozen-lockfile", "pnpm"),
    "bun.lock": ("package.json", "bun install --frozen-lockfile", "Bun"),
    "bun.lockb": ("package.json", "bun install --frozen-lockfile", "Bun"),
    "poetry.lock": ("pyproject.toml", "poetry install", "Poetry"),
    "uv.lock": ("pyproject.toml", "uv sync --locked", "uv"),
    "pdm.lock": ("pyproject.toml", "pdm sync", "PDM"),
    "Pipfile.lock": ("Pipfile", "pipenv sync", "Pipenv"),
    "Gemfile.lock": ("Gemfile", "bundle install --frozen", "Bundler"),
    "composer.lock": ("composer.json", "composer install", "Composer"),
    "go.sum": ("go.mod", "go build", "Go"),
    "Cargo.lock": ("Cargo.toml", "cargo build --locked", "Cargo"),
}
_SECTIONS = ("dependencies", "devDependencies", "optionalDependencies")


def lockfile(repo: Repo) -> Iterator[Finding]:
    yield from _not_shared(repo)
    yield from _half_committed(repo)
    yield from _several(repo)
    for path in repo.named("package-lock.json", "npm-shrinkwrap.json"):
        yield from _outdated(repo, path, _npm(repo, path))
    for path in repo.named("yarn.lock"):
        yield from _outdated(repo, path, _yarn(repo, path))
    for path in repo.named("pnpm-lock.yaml"):
        yield from _outdated(repo, path, _pnpm(repo, path))
    for path in repo.named("poetry.lock", "uv.lock"):
        yield from _outdated(repo, path, _python(repo, path))


def _not_shared(repo: Repo) -> Iterator[Finding]:
    for path in [*repo.untracked, *repo.ignored]:
        directory, name = posixpath.split(path)
        if name not in _LOCKS:
            continue
        manifest, install, tool = _LOCKS[name]
        if posixpath.join(directory, manifest) not in repo.tracked or is_foreign(path):
            continue
        if name == "Cargo.lock" and posixpath.join(directory, "src/main.rs") not in repo.tracked:
            continue  # libraries may leave it out
        rule = repo.ignore_rule(path) if path in repo.ignored else None
        yield Finding(
            "lockfile",
            PROBLEM if rule is None else WARNING,
            f"{path} {f'is ignored by {rule.where}' if rule else 'was never added to git'}",
            posixpath.join(directory, manifest),
            elsewhere=f"{tool} picks the newest versions that fit, not the ones you tested. {install} fails",
            fix=f"remove {rule.pattern} from {rule.where}, then {command('add', path)}"
            if rule
            else command("add", path),
        )


def _half_committed(repo: Repo) -> Iterator[Finding]:
    for path in repo.edited:
        directory, name = posixpath.split(path)
        manifest = posixpath.join(directory, _LOCKS[name][0]) if name in _LOCKS else ""
        if manifest in repo.tracked and manifest not in repo.edited and not is_foreign(path):
            yield Finding(
                "lockfile",
                WARNING,
                f"{path} has changes that are not committed, but {manifest} has none",
                path,
                elsewhere="other versions than the ones you have here",
                fix=f"commit it, or undo it: {command('checkout', path)}",
            )


def _several(repo: Repo) -> Iterator[Finding]:
    found: dict[tuple[str, str], dict[str, str]] = {}
    for path in repo.named(*_LOCKS):
        directory, name = posixpath.split(path)
        manifest, _, tool = _LOCKS[name]
        found.setdefault((directory, manifest), {}).setdefault(tool, path)
    for (_, manifest), tools in found.items():
        paths = list(tools.values())
        if len(tools) > 1 and not is_foreign(paths[0]):
            yield Finding(
                "lockfile",
                WARNING,
                f"{' and '.join(paths)} both lock {posixpath.join(posixpath.dirname(paths[0]), manifest)}",
                paths[0],
                elsewhere=f"other versions, for everybody who uses {list(tools)[1]} instead of {next(iter(tools))}",
                fix="keep the one your team uses and delete the other",
            )


def _outdated(repo: Repo, path: str, missing: list[tuple[str, str, str]]) -> Iterator[Finding]:
    """`missing` has (manifest, package, reason) for everything the lockfile does not cover."""
    if not missing or is_foreign(path):
        return
    _, install, _ = _LOCKS[posixpath.basename(path)]
    manifest, package, reason = missing[0]
    names = package if len(missing) == 1 else f"{len(missing)} packages"
    source = repo.read(manifest)
    yield Finding(
        "lockfile",
        PROBLEM,
        f"{path} does not match {manifest}: {names} {reason if len(missing) == 1 else 'differ'}",
        manifest,
        line_of(source, package) if manifest.endswith(".json") else 0,
        elsewhere=f"{install} stops with an error, and plain installs pick other versions",
        fix=f"run the install once more and commit {path}",
        rows=[Row(name, why, file) for file, name, why in missing[:4]] if len(missing) > 1 else [],
    )


def _wanted(repo: Repo, manifest: str) -> dict[str, str]:
    """{package: version range} from a package.json, without links to local folders."""
    data = read_json(repo.read(manifest))
    wanted: dict[str, str] = {}
    for section in _SECTIONS:
        packages = data.get(section)
        for name, version in packages.items() if isinstance(packages, dict) else ():
            if isinstance(version, str) and not re.match(
                r"(file|link|portal|workspace|catalog|patch):|\.|/|~/", version
            ):
                wanted[name] = version
    return wanted


def _npm(repo: Repo, path: str) -> list[tuple[str, str, str]]:
    packages = read_json(repo.read(path)).get("packages")
    missing = []
    for place, entry in packages.items() if isinstance(packages, dict) else ():
        manifest = posixpath.normpath(posixpath.join(posixpath.dirname(path), place, "package.json"))
        if "node_modules" in place or not isinstance(entry, dict) or manifest not in repo.tracked:
            continue
        locked = {}
        for section in _SECTIONS:
            locked.update(entry.get(section) or {})
        for name, version in _wanted(repo, manifest).items():
            if name not in locked:
                missing.append((manifest, name, "is not in the lockfile"))
            elif locked[name] != version:
                here = packages.get(posixpath.join(place, "node_modules", name)) or packages.get(
                    f"node_modules/{name}"
                )
                installed = parse(str(here.get("version")), "") if isinstance(here, dict) else None
                allowed = parse(version, "")
                if installed and allowed and not overlap(installed, allowed):
                    missing.append((manifest, name, f"is locked to {here['version']}, not {version}"))
    return missing


def _yarn(repo: Repo, path: str) -> list[tuple[str, str, str]]:
    locked = set(re.findall(r'(?:^|, )"?((?:@[^@/\s"]+/)?[^@\s",]+)@', repo.read(path), re.MULTILINE))
    return _missing_names(repo, _manifests_below(repo, path), locked) if locked else []


def _pnpm(repo: Repo, path: str) -> list[tuple[str, str, str]]:
    importers: dict[str, Any] = {}
    for document in re.split(r"^---\s*$", repo.read(path), flags=re.MULTILINE):
        importers.update(_pnpm_importers(document))
    missing = []
    for place, entry in importers.items():
        manifest = posixpath.normpath(posixpath.join(posixpath.dirname(path), place, "package.json"))
        if manifest not in repo.tracked or not isinstance(entry, dict):
            continue
        locked: dict[str, Any] = {}
        for group in _SECTIONS:
            locked.update(entry.get(group) or {})
        missing += (
            []
            if not locked
            else [
                (manifest, name, "is not in the lockfile")
                for name in _wanted(repo, manifest)
                if name not in locked
            ]
        )
    return missing


def _pnpm_importers(document: str) -> dict[str, Any]:
    """The part of a pnpm lockfile that repeats package.json. The rest can be megabytes."""
    if document.lstrip().startswith("{"):
        data = read_json(document)
        found = data.get("importers") or data.get("projects")
    else:
        section = re.search(r"^importers:\n(?:[ \n].*\n?)*", document, re.MULTILINE)
        try:
            found = yamlite.load(section[0])["importers"] if section else None
        except yamlite.YamlError:
            found = None
    return found if isinstance(found, dict) else {}


def _missing_names(repo: Repo, manifests: list[str], locked: set[str]) -> list[tuple[str, str, str]]:
    return [
        (manifest, name, "is not in the lockfile")
        for manifest in manifests
        for name in _wanted(repo, manifest)
        if name not in locked
    ]


def _manifests_below(repo: Repo, path: str) -> list[str]:
    """package.json next to a lockfile, plus its workspaces."""
    directory = posixpath.dirname(path)
    root = posixpath.join(directory, "package.json")
    data = read_json(repo.read(root)) if root in repo.tracked else {}
    listed = data.get("workspaces")
    patterns = listed.get("packages") if isinstance(listed, dict) else listed
    found = [root] if root in repo.tracked else []
    for pattern in patterns if isinstance(patterns, list) else ():
        if not isinstance(pattern, str) or pattern.startswith("!"):
            continue
        glob = (
            re.escape(posixpath.normpath(posixpath.join(directory, pattern)))
            .replace(r"\*\*", ".*")
            .replace(r"\*", "[^/]*")
        )
        found += [file for file in repo.named("package.json") if re.fullmatch(glob + "/package\\.json", file)]
    return found


def _python(repo: Repo, path: str) -> list[tuple[str, str, str]]:
    manifest = posixpath.join(posixpath.dirname(path), "pyproject.toml")
    if manifest not in repo.tracked:
        return []
    locked = {_plain(name) for name in re.findall(r'^name = "([^"]+)"', repo.read(path), re.MULTILINE)}
    wanted: list[str] = []
    for entry in tomlite.entries(repo.read(manifest)):
        if (entry.table == "project" and entry.key == "dependencies") or entry.table in (
            "project.optional-dependencies",
            "dependency-groups",
        ):
            packages = entry._replace(raw=re.sub(r"\{\s*include-group.*?\}", "", entry.raw))
            wanted += [re.split(r"[\s\[<>=!~;@(]", text.strip())[0] for text in packages.strings]
        elif re.fullmatch(r"tool\.poetry(\.group\.[\w-]+)?\.(dev-)?dependencies", entry.table):
            wanted.append(entry.key.split(".")[0])
    names = dict.fromkeys(
        name for name in wanted if re.fullmatch(r"[A-Za-z0-9][\w.-]*", name) and name != "python"
    )
    own = {_plain(entry.string) for entry in tomlite.entries(repo.read(manifest)) if entry.key == "name"}
    return (
        [(manifest, name, "is not in the lockfile") for name in names if _plain(name) not in locked | own]
        if locked
        else []
    )


def _plain(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


CHECKS = (
    Check(
        id="lockfile",
        summary="The lockfile is missing from git, out of date, or there are two of them",
        symptoms=(
            "npm error `npm ci` can only install packages when your package.json and package-lock.json are in sync",
            'ERR_PNPM_OUTDATED_LOCKFILE  Cannot install with "frozen-lockfile"',
            "error Your lockfile needs to be updated, but yarn was run with `--frozen-lockfile`.",
        ),
        why="Your node_modules or .venv holds what you installed months ago. Everybody else resolves the versions "
        "today, and gets newer ones.",
        fix="Commit exactly one lockfile, and update it together with the manifest.",
        run=lockfile,
    ),
)
