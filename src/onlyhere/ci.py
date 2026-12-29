"""GitHub Actions workflows and other YAML files, parsed once per repository."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterator
from typing import Any, NamedTuple

from . import yamlite
from .git import Repo
from .yamlite import Text

_EXPRESSION = re.compile(r"\$\{\{\s*(.*?)\s*\}\}")


class Step(NamedTuple):
    path: str
    uses: Text | None  # actions/checkout@v4
    inputs: dict[str, Any]  # the "with" block
    run: Text | None
    directory: str  # working-directory
    values: Any  # function that resolves ${{ matrix.x }} and ${{ env.X }}


def load_yaml(repo: Repo, path: str) -> Any:
    try:
        return yamlite.load(repo.read(path))
    except yamlite.YamlError:
        return None


def workflow_paths(repo: Repo) -> list[str]:
    return [
        path
        for path in repo.files
        if path.startswith((".github/workflows/", ".gitea/workflows/", ".forgejo/workflows/"))
        and path.endswith((".yml", ".yaml"))
    ]


def jobs(repo: Repo) -> Iterator[tuple[str, dict, dict]]:
    """(path, workflow, job) for every job in every workflow."""
    for path in workflow_paths(repo):
        workflow = load_yaml(repo, path)
        if isinstance(workflow, dict) and isinstance(workflow.get("jobs"), dict):
            for job in workflow["jobs"].values():
                if isinstance(job, dict):
                    yield path, workflow, job


def steps(repo: Repo) -> Iterator[Step]:
    for path, workflow, job in jobs(repo):
        yield from _steps_of(path, workflow, job, job.get("steps"))
    for path in repo.named("action.yml", "action.yaml"):
        if path.startswith(".github/"):
            action = load_yaml(repo, path)
            runs = action.get("runs") if isinstance(action, dict) else None
            if isinstance(runs, dict):
                yield from _steps_of(path, action, runs, runs.get("steps"))


def _steps_of(path: str, document: dict, job: dict, listed: Any) -> Iterator[Step]:
    for step in listed if isinstance(listed, list) else []:
        if not isinstance(step, dict):
            continue
        inputs = step.get("with")
        yield Step(
            path,
            step.get("uses") if isinstance(step.get("uses"), Text) else None,
            inputs if isinstance(inputs, dict) else {},
            step.get("run") if isinstance(step.get("run"), Text) else None,
            str(step.get("working-directory") or ""),
            resolver(document, job, step),
        )


def resolver(workflow: dict, job: dict, step: dict):
    """A function that turns a value into the texts it can have, or None if we cannot tell."""

    def lookup(name: str) -> list[Text] | None:
        if name.startswith("env."):
            for level in (step, job, workflow):
                variables = level.get("env")
                if isinstance(variables, dict) and name[4:] in variables:
                    return resolve(variables[name[4:]])
        if name.startswith("matrix."):
            return _matrix_values(job, name[7:].split("."), resolve)
        if name.startswith("inputs."):
            return _input_defaults(workflow, name[7:])
        return None

    def resolve(value: Any) -> list[Text] | None:
        if isinstance(value, list):
            results = [resolve(item) for item in value]
            if any(result is None for result in results):
                return None
            return [text for result in results for text in result or []]
        if not isinstance(value, Text):
            return None
        expression = _EXPRESSION.search(value)
        if not expression:
            return [value]
        found = lookup(expression[1])
        if found is None:
            return None
        return [
            yamlite.text_at(value[: expression.start()] + text + value[expression.end() :], text.line)
            for text in found
        ]

    return resolve


def _matrix_values(job: dict, keys: list[str], resolve) -> list[Text] | None:
    strategy = job.get("strategy")
    matrix = strategy.get("matrix") if isinstance(strategy, dict) else None
    if not isinstance(matrix, dict):
        return None
    found: list[Text] = []
    include = matrix.get("include")
    sources = [matrix.get(keys[0])]
    if isinstance(include, list):
        sources += [[row.get(keys[0])] for row in include if isinstance(row, dict) and keys[0] in row]
    for source in sources:
        if source is None:
            continue
        for item in source if isinstance(source, list) else [source]:
            for key in keys[1:]:
                item = item.get(key) if isinstance(item, dict) else None
            values = resolve(item)
            if values is None:
                return None
            found += values
    return found or None


def _input_defaults(document: dict, name: str) -> list[Text] | None:
    """The default of an input of a composite action or a callable workflow."""
    triggers = document.get("on")
    places = [document]
    if isinstance(triggers, dict):
        places += [triggers.get("workflow_call"), triggers.get("workflow_dispatch")]
    for place in places:
        inputs = place.get("inputs") if isinstance(place, dict) else None
        found = inputs.get(name) if isinstance(inputs, dict) else None
        if isinstance(found, dict) and isinstance(found.get("default"), Text):
            return [found["default"]]
    return None


def compose_paths(repo: Repo) -> list[str]:
    pattern = re.compile(r"(docker-)?compose([._-][\w.-]+)?\.ya?ml")
    return [path for path in repo.files if pattern.fullmatch(posixpath.basename(path))]
