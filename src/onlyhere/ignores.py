"""What people marked as fine: lines in .onlyhereignore, and comments next to the code."""

from __future__ import annotations

import fnmatch

from .git import Repo

FILE = ".onlyhereignore"
COMMENT = "onlyhere-ignore"


def is_fine(repo: Repo, check: str, subject: str, line: int = 0) -> bool:
    """Whether a finding of `check` about a path, or about a variable, was marked as fine.

    Checks that combine several places in one finding ask for every place.
    """
    for rule in repo.read(FILE).splitlines():
        rule = rule.split("#")[0].strip()
        wanted, colon, pattern = map(str.strip, rule.partition(":"))
        if colon and wanted == check and _matches(subject, pattern):
            return True
        if rule and not colon and (rule == check or _matches(subject, rule)):
            return True
    if not line:
        return False
    # The comment can be on the line itself or on the one above.
    return any(COMMENT in text for text in repo.read(subject).splitlines()[max(line - 2, 0) : line])


def _matches(subject: str, pattern: str) -> bool:
    return fnmatch.fnmatchcase(subject, pattern) or subject.startswith(pattern.rstrip("/") + "/")
