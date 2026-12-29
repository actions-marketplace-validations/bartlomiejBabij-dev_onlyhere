"""Shows findings: for people, for pull requests and for other programs."""

from __future__ import annotations

from collections import Counter

from .git import Repo
from .model import Finding, Row
from .ui import UI, plural


def print_scan(ui: UI, repo: Repo, findings: list[Finding]) -> None:
    for finding in findings:
        _print_finding(ui, finding)
    if not findings:
        ui.print(ui.paint("Nothing here looks tied to this machine.", "bold", "green"))
        ui.print("To prove it, run your tests in a fresh clone: onlyhere -- <your test command>")
        return
    ui.print(ui.paint(f"It works here. {_count(findings)} it may not work anywhere else.", "bold"))
    ui.print(ui.paint(f"More about a check: onlyhere explain {findings[0].check}", "dim"))


def _count(findings: list[Finding]) -> str:
    problems = sum(finding.is_problem for finding in findings)
    warnings = len(findings) - problems
    parts = [
        plural(number, noun) for number, noun in ((problems, "problem"), (warnings, "warning")) if number
    ]
    return f"{' and '.join(parts)} {'says' if len(findings) == 1 else 'say'}"


def _print_finding(ui: UI, finding: Finding) -> None:
    symbol = ui.symbol("bad" if finding.is_problem else "warn")
    room = ui.width - 4 - len(finding.title)
    if room > len(finding.check) + 1:
        title = ui.paint(finding.title, "bold")
        ui.print(f"  {symbol} {title}{ui.paint(finding.check.rjust(room), 'dim')}")
    else:
        ui.wrapped(finding.title, 4, first=f"  {symbol} ")
        ui.print(ui.paint(f"    {finding.check}", "dim"))
    if finding.rows:
        _print_rows(ui, finding.rows)
    elif finding.where and finding.where not in finding.title:
        ui.print(ui.paint(f"    {finding.where}", "dim"))
    if finding.elsewhere:
        ui.wrapped(finding.elsewhere, 15, first="    " + ui.paint("elsewhere", "red") + "  ")
    if finding.fix:
        ui.wrapped(finding.fix, 15, first="    " + ui.paint("fix", "cyan") + "        ")
    ui.print()


def _print_rows(ui: UI, rows: list[Row]) -> None:
    names = max(len(row.name) for row in rows)
    values = min(max(len(row.value) for row in rows), 40)
    marked = any(row.stands_out for row in rows) and not all(row.stands_out for row in rows)
    for row in rows:
        value = ui.shorten(row.value, 40).ljust(values)
        if marked and row.stands_out:
            value = ui.paint(value, "yellow")
        elif marked:
            value = ui.paint(value, "dim")
        ui.print(f"    {row.name:<{names}}  {value}  {ui.paint(row.where, 'dim')}".rstrip())


def print_github(ui: UI, findings: list[Finding]) -> None:
    """Workflow commands that GitHub turns into annotations on the changed files."""
    for finding in findings:
        level = "error" if finding.is_problem else "warning"
        where = f"file={_escape(finding.path, True)},line={finding.line or 1}," if finding.path else ""
        details = [
            *(f"{row.name}: {row.value} {row.where}".rstrip(": ") for row in finding.rows),
            f"Elsewhere: {finding.elsewhere}" if finding.elsewhere else "",
            f"Fix: {finding.fix}" if finding.fix else "",
        ]
        message = "\n".join([finding.title, *filter(None, details)])
        ui.print(f"::{level} {where}title={_escape(f'onlyhere: {finding.check}', True)}::{_escape(message)}")


def _escape(text: str, is_property: bool = False) -> str:
    text = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return text.replace(":", "%3A").replace(",", "%2C") if is_property else text


def scan_as_json(repo: Repo, findings: list[Finding]) -> dict:
    levels = Counter(finding.level for finding in findings)
    return {
        "repository": str(repo.root),
        "problems": levels["problem"],
        "warnings": levels["warning"],
        "findings": [
            {
                "check": finding.check,
                "level": finding.level,
                "title": finding.title,
                "path": finding.path or None,
                "line": finding.line or None,
                "elsewhere": finding.elsewhere or None,
                "fix": finding.fix or None,
                "details": [
                    {"name": row.name, "value": row.value, "where": row.where or None} for row in finding.rows
                ],
            }
            for finding in findings
        ],
    }
