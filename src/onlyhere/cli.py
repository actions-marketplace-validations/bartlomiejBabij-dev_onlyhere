"""Command line entry point."""

from __future__ import annotations

import argparse
import errno
import json
import os
import signal
import sys

from . import __version__
from .command import Command, key_line
from .git import GitError, Repo
from .investigate import EVERYWHERE, NOWHERE, ONLY_HERE, Investigation, Verdict, duration
from .report import print_github, print_scan, scan_as_json
from .scan import CHECKS, scan
from .ui import UI, plural

HELP = """\
onlyhere: git bisect for "works on my machine"

  onlyhere -- <command>      run a command here and in a fresh clone, then find the difference
  onlyhere                   scan for things that only work on this machine, without running them
  onlyhere explain [check]   what a check looks for, the error others would see, and the fix
  onlyhere demo              watch it work on a small example project

Examples
  onlyhere -- npm test
  onlyhere -- pytest -x
  onlyhere "npm ci && npm run build"

Running a command (it runs several times, so give it a test or a build, not a deploy)
  --timeout SECONDS    stop a single run after this long (default 600)
  --deps MODE          node_modules, .venv and the like: link (default), copy or none
  --keep               keep the fresh clone and print where it is
  -v, --verbose        show everything the command prints

Scanning
  --strict             exit with 1 for warnings too
  --only CHECK,...     run only these checks
  --skip CHECK,...     leave out these checks

Both
  -C PATH              use the repository at PATH
  --format FORMAT      text (default), json, or github for annotations on a pull request
  --no-color           plain text, same as setting NO_COLOR
  -V, --version        print the version
  -h, --help           print this help

Exit codes: 0 works elsewhere too, 1 only works here, 2 could not tell
"""

SUBCOMMANDS = ("scan", "explain", "demo")
TAKES_VALUE = ("-C", "--timeout", "--deps", "--only", "--skip", "--format")


class UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        raise UsageError(message)


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="onlyhere", add_help=False, allow_abbrev=False)
    parser.add_argument("subcommand", nargs="?", default="scan")
    parser.add_argument("topic", nargs="?")
    parser.add_argument("-C", dest="path", default=".")
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument("--deps", choices=("auto", "link", "copy", "none"), default="auto")
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--only", type=_check_ids, default=[])
    parser.add_argument("--skip", type=_check_ids, default=[])
    parser.add_argument("--format", choices=("text", "json", "github"), default="text")
    parser.add_argument("--no-color", action="store_true")
    parser.add_argument("-V", "--version", action="store_true")
    parser.add_argument("-h", "--help", action="store_true")
    return parser


def _check_ids(text: str) -> list[str]:
    ids = [part.strip() for part in text.split(",") if part.strip()]
    unknown = [part for part in ids if part not in CHECKS]
    if unknown:
        raise argparse.ArgumentTypeError(
            f"there is no check called {', '.join(unknown)}. Checks: {', '.join(CHECKS)}"
        )
    return ids


def split_command(argv: list[str]) -> tuple[list[str], list[str] | None]:
    """Separate our own options from the command to run, with or without a "--" in between."""
    index = 0
    while index < len(argv):
        word = argv[index]
        if word == "--":
            return argv[:index], argv[index + 1 :]
        if word in TAKES_VALUE:
            index += 2
        elif word.startswith("-"):
            index += 1
        elif word in SUBCOMMANDS:
            return argv, None
        elif index == len(argv) - 1 and os.path.isdir(word):
            return [*argv[:index], "-C", word], None  # onlyhere path/to/repo
        else:
            return argv[:index], argv[index:]
    return argv, None


def main(argv: list[str] | None = None) -> int:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so temporary clones get cleaned up
    problems = UI(sys.stderr)
    try:
        return _main(sys.argv[1:] if argv is None else argv)
    except UsageError as error:
        problems.print(f"onlyhere: {error}\nTry: onlyhere --help")
    except GitError as error:
        problems.print(f"onlyhere: {error}.")
    except BrokenPipeError:
        # Output was piped into something like `head` that stopped reading.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    except OSError as error:
        problems.print(f"onlyhere: {error.strerror or error}: {error.filename or 'unknown file'}")
        if error.errno == errno.ENOSPC:
            problems.print("Set TMPDIR to a directory on a disk with more room.")
    except KeyboardInterrupt:
        problems.print("\nonlyhere: stopped, temporary clone removed")
        return 130
    return 2


def _main(argv: list[str]) -> int:
    own, command = split_command(argv)
    options = _parser().parse_args(own)
    ui = UI(color=False if options.no_color else None)
    if options.help:
        ui.print(HELP.rstrip())
        return 0
    if options.version:
        ui.print(f"onlyhere {__version__}")
        return 0
    if command is not None:
        if not command:
            raise UsageError("there is no command after --")
        return _run(options, command, ui)
    if options.subcommand == "explain":
        return _explain(options.topic, ui)
    if options.topic:
        raise UsageError(f"unexpected argument: {options.topic}")
    if options.subcommand == "demo":
        from .demo import demo

        return demo(ui)
    return _scan(options, ui)


def _run(options: argparse.Namespace, words: list[str], ui: UI) -> int:
    if os.environ.get("ONLYHERE"):
        raise UsageError("already running inside onlyhere, not starting another round")
    if options.timeout <= 0:
        raise UsageError("--timeout must be more than 0 seconds")
    as_json = options.format == "json"
    if as_json:
        ui = UI(sys.stderr, quiet=not sys.stderr.isatty())
    repo = Repo(options.path)
    command = Command(words)
    ui.print(ui.paint(f"$ {command}", "bold"))
    investigation = Investigation(
        repo, command, ui, options.timeout, options.deps, options.verbose, options.keep
    )
    verdict = investigation.go()
    if as_json:
        print(json.dumps(verdict_as_json(command, verdict), indent=2, ensure_ascii=False))
    else:
        print_verdict(ui, repo, verdict)
    return {EVERYWHERE: 0, ONLY_HERE: 1}.get(verdict.outcome, 2)


def print_verdict(ui: UI, repo: Repo, verdict: Verdict) -> None:
    ui.print()
    if verdict.outcome == EVERYWHERE:
        ui.print(ui.paint("It works in a fresh clone too.", "bold", "green"))
        if repo.commits_not_pushed:
            one = repo.commits_not_pushed == 1
            ahead = "1 commit is" if one else f"{repo.commits_not_pushed} commits are"
            ui.print(f"{ahead} not pushed yet, so nobody else has {'it' if one else 'them'}.")
        findings = scan(repo)
        if findings:
            ui.print(
                f"A clone on this computer cannot show everything: `onlyhere` found "
                f"{plural(len(findings), 'more thing')} to look at."
            )
    elif verdict.outcome == ONLY_HERE:
        count = len(verdict.causes)
        things = "1 thing" if count == 1 else f"{count} things"
        ui.wrapped(f"It only works here because of {things} a fresh clone does not have:", 0)
        for number, cause in enumerate(verdict.causes, 1):
            ui.print()
            ui.print(f"  {number}. {ui.paint(cause.name, 'bold')}")
            ui.wrapped(cause.why, 5)
            ui.wrapped(cause.fix, 10, first="     " + ui.paint("fix", "cyan") + "  ")
        ui.print()
        them = "it" if count == 1 else "them"
        ui.print(
            ui.paint(
                f"Proof: the clone fails without {them} and passes with {them} "
                f"({plural(verdict.runs, 'run')}, {duration(verdict.seconds)}).",
                "dim",
            )
        )
    elif verdict.outcome == NOWHERE:
        ui.print(ui.paint("It does not work here either, so there is nothing to compare.", "bold"))
        _print_tail(ui, verdict)
    else:
        ui.print(ui.paint("It fails in the clone even with everything this machine has.", "bold"))
        links = ", or a tool that rejects linked packages (try --deps copy)" if verdict.linked else ""
        ui.wrapped(
            "Something depends on this exact folder, or on something that cannot be copied, like a "
            f"hard-coded path or a running service{links}. The last output was:",
            0,
        )
        _print_tail(ui, verdict)
    if verdict.kept:
        ui.print(f"\nThe fresh clone is still at {verdict.kept}")


def _print_tail(ui: UI, verdict: Verdict) -> None:
    lines = verdict.failure.output.rstrip().splitlines() if verdict.failure else []
    if lines:
        ui.print()
    for line in lines[-12:]:
        ui.print(ui.paint("  | " + line, "dim"))


def verdict_as_json(command: Command, verdict: Verdict) -> dict:
    return {
        "command": str(command),
        "outcome": verdict.outcome,
        "causes": [
            {"kind": cause.kind, "name": cause.name, "why": cause.why, "fix": cause.fix}
            for cause in verdict.causes
        ],
        "error": key_line(verdict.failure.output) if verdict.failure else None,
        "runs": verdict.runs,
        "seconds": round(verdict.seconds, 2),
        "clone": verdict.kept or None,
    }


def _scan(options: argparse.Namespace, ui: UI) -> int:
    repo = Repo(options.path)
    findings = scan(repo, options.only, options.skip)
    if options.format == "json":
        ui.print(json.dumps(scan_as_json(repo, findings), indent=2, ensure_ascii=False))
    else:
        print_scan(ui, repo, findings)
        if options.format == "github":
            print_github(ui, findings)
    failing = [finding for finding in findings if options.strict or finding.is_problem]
    return 1 if failing else 0


def _explain(topic: str | None, ui: UI) -> int:
    if topic is None:
        width = max(map(len, CHECKS))
        for name, check in CHECKS.items():
            ui.wrapped(check.summary, width + 4, first=f"  {ui.paint(f'{name:<{width}}', 'bold')}  ")
        ui.print("\nMore about one of them: onlyhere explain <check>")
        return 0
    check = CHECKS.get(topic)
    if not check:
        raise UsageError(f"there is no check called {topic}. Checks: {', '.join(CHECKS)}")
    ui.print(ui.paint(check.id, "bold"))
    ui.wrapped(check.summary, 0)
    ui.print("\n" + ui.paint("What others see", "cyan"))
    for line in check.symptoms:
        ui.print(f"  {line}")
    ui.print("\n" + ui.paint("Why it works here", "cyan"))
    ui.wrapped(check.why, 2)
    ui.print("\n" + ui.paint("Fix", "cyan"))
    ui.wrapped(check.fix, 2)
    return 0
