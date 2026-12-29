"""version-drift: the same runtime in different versions."""

from __future__ import annotations

import fnmatch
import posixpath
from collections.abc import Iterator
from itertools import combinations
from typing import NamedTuple

from ..declared import CI, DEV, MACHINE, PIN, RANGE, SHIP, Declared, declared_versions
from ..git import Repo
from ..ignores import is_fine
from ..machine import installed
from ..model import PROBLEM, WARNING, Check, Finding, Row
from ..sandbox import relative_to
from ..versions import FOREVER, NAMES, overlap, parse, same

_ORDER = (MACHINE, PIN, RANGE, CI, DEV, SHIP)

# What makes a directory a project of its own, by runtime. An installed version
# only matters where the project uses it: a workflow may need Ruby for one tool.
_MANIFESTS = {
    "node": ("package.json",),
    "bun": ("package.json",),
    "deno": ("deno.json", "deno.jsonc"),
    "python": ("pyproject.toml", "setup.py", "setup.cfg", "requirements*.txt", "Pipfile"),
    "go": ("go.mod",),
    "ruby": ("Gemfile", "*.gemspec"),
    "java": ("pom.xml", "build.gradle", "build.gradle.kts"),
    "php": ("composer.json",),
    "rust": ("Cargo.toml",),
    "dotnet": ("*.csproj", "*.fsproj", "*.sln", "global.json"),
    "terraform": ("*.tf",),
}

_READ_FROM_FILE = {
    "node": "node-version-file",
    "python": "python-version-file",
    "go": "go-version-file",
    "java": "java-version-file",
}


class _Conflict(NamedTuple):
    level: str
    first: Declared
    second: Declared


def run(repo: Repo) -> Iterator[Finding]:
    everything = [
        item for item in declared_versions(repo) if not is_fine(repo, "version-drift", item.path, item.line)
    ]
    projects = _projects(repo)
    runtimes = sorted({item.runtime for item in everything}, key=list(NAMES).index)
    local = installed(repo, [runtime for runtime in runtimes if runtime in _MANIFESTS])
    for runtime in runtimes:
        items = [item for item in everything if item.runtime == runtime]
        in_ci = [item for item in items if item.role == CI]
        by_project: dict[str, list[Declared]] = {}
        for item in items:
            if item.role != CI:
                by_project.setdefault(_project_of(item.path, projects["any"]), []).append(item)
        if runtime in local:
            here = _project_of(relative_to(repo.start, repo.root) + "/.", projects[runtime])
            if here in projects[runtime]:
                version = local[runtime]
                machine = Declared(runtime, MACHINE, version, parse(version, runtime))
                by_project.setdefault(here, []).append(machine)
        conflicts = []
        for project, own in by_project.items():
            group = own + _inherited_pins(by_project, own, project)
            conflicts += [
                conflict
                for conflict in _conflicts(runtime, group, in_ci)
                if conflict.first in own or conflict.second in own
            ]
        if conflicts:
            yield _finding(
                runtime, [item for group in by_project.values() for item in group] + in_ci, conflicts
            )


def _projects(repo: Repo) -> dict[str, set[str]]:
    """Directories with a manifest, by runtime. "any" combines them and has the root."""
    found: dict[str, set[str]] = {runtime: set() for runtime in _MANIFESTS}
    for path in repo.files:
        directory, name = posixpath.split(path)
        for runtime, manifests in _MANIFESTS.items():
            if any(fnmatch.fnmatchcase(name, manifest) for manifest in manifests):
                found[runtime].add(directory)
    found["any"] = {""}.union(*found.values())
    return found


def _project_of(path: str, projects: set[str]) -> str:
    """The closest directory above `path` that is a project: docker/Dockerfile belongs to ""."""
    directory = posixpath.dirname(path)
    while directory and directory not in projects:
        directory = posixpath.dirname(directory)
    return directory


def _inherited_pins(
    by_project: dict[str, list[Declared]], own: list[Declared], project: str
) -> list[Declared]:
    """Without a pin of its own, a directory uses the one from the closest parent."""
    while project and not any(item.role == PIN for item in own):
        project = posixpath.dirname(project)
        pins = [item for item in by_project.get(project, []) if item.role == PIN]
        if pins:
            return pins
    return []


def _conflicts(runtime: str, group: list[Declared], in_ci: list[Declared]) -> Iterator[_Conflict]:
    def having(*roles: str) -> list[Declared]:
        return [item for item in group if item.role in roles and item.ranges is not None]

    def differ(first: Declared, second: Declared) -> bool:
        return not same(first.ranges or (), second.ranges or (), runtime)

    def outside(actual: Declared, wanted: Declared) -> bool:
        return not overlap(actual.ranges or (), wanted.ranges or ())

    machine, pins, shipped, dev = having(MACHINE), having(PIN), having(SHIP), having(DEV)
    # One unknown version in CI could be the one that matches, so then CI proves nothing.
    tested = [item for item in in_ci if item.ranges is not None]
    if len(tested) < len(in_ci):
        tested = []

    for wanted in having(RANGE):
        for actual in [*machine, *pins, *shipped, *dev]:
            # Go fetches the toolchain that go.mod asks for by itself.
            if outside(actual, wanted) and (runtime, actual.role) != ("go", MACHINE):
                yield _Conflict(PROBLEM, actual, wanted)
        if tested and all(outside(actual, wanted) for actual in tested):
            yield _Conflict(WARNING, tested[0], wanted)
    for first, second in combinations(pins, 2):
        if differ(first, second):
            yield _Conflict(PROBLEM, first, second)
    for first, second in [
        *((pin, other) for pin in pins for other in [*shipped, *dev]),
        *((service, image) for service in dev for image in shipped),
    ]:
        if differ(first, second):
            yield _Conflict(WARNING, first, second)
    for actual in [*pins, *shipped]:
        if tested and all(differ(actual, item) for item in tested):
            yield _Conflict(WARNING, actual, tested[0])
    if dev and tested and all(differ(actual, item) for actual in dev for item in tested):
        yield _Conflict(WARNING, dev[0], tested[0])

    for here in machine:
        for pin in pins:
            if differ(here, pin):
                yield _Conflict(PROBLEM, here, pin)
        reference = shipped or tested
        if not pins and reference and all(differ(here, item) for item in reference):
            yield _Conflict(WARNING, here, reference[0])


def _finding(runtime: str, items: list[Declared], conflicts: list[_Conflict]) -> Finding:
    involved = {item for conflict in conflicts for item in (conflict.first, conflict.second)}
    names = [_name(item) for role in _ORDER for item in items if item in involved and item.role == role]
    first = next((item for item in items if item in involved and item.path), None)
    level = PROBLEM if any(conflict.level == PROBLEM for conflict in conflicts) else WARNING
    return Finding(
        "version-drift",
        level,
        f"{NAMES[runtime]}: {_join(list(dict.fromkeys(names)))} disagree",
        first.path if first else "",
        first.line if first else 0,
        rows=_rows(items, involved),
        fix=_advice(runtime, items, {item.role for item in involved}),
    )


def _name(item: Declared) -> str:
    return {MACHINE: "your machine", CI: "CI"}.get(item.role, item.label)


def _rows(items: list[Declared], involved: set[Declared]) -> list[Row]:
    """One row per source and version. CI is a single row, because it is one matrix."""
    groups: dict[tuple, list[Declared]] = {}
    for role in _ORDER:
        for item in items:
            if item.role == role:
                version = None if role == CI else item.ranges or item.text
                groups.setdefault((role, _name(item), version), []).append(item)
    rows = []
    for (_, name, _), group in groups.items():
        ordered = sorted(group, key=lambda item: (item.ranges or ((FOREVER, FOREVER),))[0])
        values = list(dict.fromkeys(item.text for item in ordered))
        places = list(dict.fromkeys(f"{item.path}:{item.line}" for item in group if item.path))
        rows.append(
            Row(
                name,
                ", ".join(values if len(values) < 7 else [*values[:3], "…", *values[-2:]]),
                (places[0] if places else "") + (f" (+{len(places) - 1})" if len(places) > 1 else ""),
                any(item in involved for item in group),
            )
        )
    return rows


def _advice(runtime: str, items: list[Declared], sides: set[str]) -> str:
    pin = next((item for item in items if item.role == PIN), None)
    if sides == {MACHINE, PIN} and pin:
        return f"switch this machine to {pin.text}, or update {pin.path} if the project moved on"
    if pin and CI in sides and runtime in _READ_FROM_FILE:
        return f"pick one version, and let CI read it: {_READ_FROM_FILE[runtime]}: {pin.path}"
    if MACHINE in sides and not pin:
        return "pick one version, pin it in the repository, and use it on this machine too"
    return "pick one version and use it in every place above"


def _join(names: list[str]) -> str:
    return " and ".join([", ".join(names[:-1]), names[-1]]) if len(names) > 1 else names[0]


CHECK = Check(
    id="version-drift",
    summary="Your machine, .nvmrc, CI and Docker use different versions of the same runtime",
    symptoms=(
        "SyntaxError: Unexpected token '??='",
        "npm ERR! code EBADENGINE",
        "ERROR: Package requires a different Python: 3.9.18 not in '>=3.10'",
        "go: go.mod requires go >= 1.23 (running go 1.22.1)",
    ),
    why="Code that uses something new runs on the newer version and nowhere else. Or the tests "
    "pass in CI, while the container ships a version that CI never ran.",
    fix="Write the version down once (.nvmrc, .python-version, .tool-versions) and make the other "
    "places read it. actions/setup-node and setup-python can: node-version-file: .nvmrc.",
    run=run,
)
