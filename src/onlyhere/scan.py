"""Runs the checks and applies .onlyhereignore."""

from __future__ import annotations

from collections.abc import Iterable

from .checks import drift, environment, imports, locks, places, repository, scripts
from .git import Repo
from .ignores import is_fine
from .model import Check, Finding

# In the order they are listed: what bites most often comes first.
CHECKS: dict[str, Check] = {
    check.id: check
    for check in (
        *imports.CHECKS,
        *environment.CHECKS,
        drift.CHECK,
        *locks.CHECKS,
        *places.CHECKS,
        *scripts.CHECKS,
        *repository.CHECKS,
    )
}


def scan(repo: Repo, only: Iterable[str] = (), skip: Iterable[str] = ()) -> list[Finding]:
    chosen = [name for name in CHECKS if (not only or name in only) and name not in skip]
    findings = [
        finding
        for name in chosen
        for finding in CHECKS[name].run(repo)
        if not is_fine(repo, name, finding.path, finding.line)
    ]
    order = list(CHECKS)
    return sorted(findings, key=lambda finding: (not finding.is_problem, order.index(finding.check)))
