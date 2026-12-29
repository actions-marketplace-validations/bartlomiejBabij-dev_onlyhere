"""What a check is and what it reports."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Callable, NamedTuple

from .git import Repo

PROBLEM = "problem"  # breaks somewhere else
WARNING = "warning"  # may behave differently somewhere else


class Row(NamedTuple):
    """One line of the small table under a finding."""

    name: str
    value: str
    where: str = ""
    stands_out: bool = False


@dataclass
class Finding:
    check: str
    level: str
    title: str
    path: str = ""
    line: int = 0
    elsewhere: str = ""  # what other people see
    fix: str = ""
    rows: list[Row] = field(default_factory=list)

    @property
    def is_problem(self) -> bool:
        return self.level == PROBLEM

    @property
    def where(self) -> str:
        return f"{self.path}:{self.line}" if self.line else self.path


@dataclass(frozen=True)
class Check:
    id: str
    summary: str
    symptoms: tuple[str, ...]  # error messages people paste into a search engine
    why: str
    fix: str
    run: Callable[[Repo], Iterable[Finding]]


# Directories with other people's code, sample data or deliberately broken input.
_NOT_OURS = {
    "node_modules", "vendor", "vendored", "_vendor", "third_party", "third-party", "thirdparty",
    "external", "fixtures", "fixture", "__fixtures__", "testdata", "test-data", "test_data",
    "test-fixtures", "__testfixtures__", "testcases", "baselines", "snapshots", "__snapshots__",
    "templates", "template", "examples", "example", "samples", "sample", "demo", "demos",
    "playground", "playgrounds", "sandbox", "sandboxes", "benchmarks", "benchmark",
}  # fmt: skip
_TESTS = {"test", "tests", "__tests__", "spec", "specs", "e2e", "testing", "integration-tests"}


def is_foreign(path: str) -> bool:
    """Vendored code, fixtures and examples: not a sign of how this project runs."""
    return any(part.lower() in _NOT_OURS for part in path.split("/")[:-1])


def is_test(path: str) -> bool:
    parts = path.lower().split("/")
    return any(part in _TESTS for part in parts[:-1]) or any(
        mark in parts[-1] for mark in (".test.", ".spec.", "_test.", "test_")
    )
