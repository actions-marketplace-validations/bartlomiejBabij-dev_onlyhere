"""git bisect for "works on my machine".

The command passes here and fails in a fresh clone, so something in between
matters. First we follow the error messages, the way a person would: add what
they mention and run again. If they stop helping, we add everything this machine
has and search for the smallest part of it that is needed.
"""

from __future__ import annotations

import os
import re
import shutil
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Callable

from .command import Command, Run, key_line
from .differences import Difference, Edits, LocalFile, collect, is_build_output
from .git import GitError, Repo
from .sandbox import Sandbox, relative_to
from .ui import UI, plural

EVERYWHERE = "works-everywhere"
ONLY_HERE = "only-here"
NOWHERE = "fails-here-too"
UNCLEAR = "unclear"

# Tools that insist on packages being inside the project: Turbopack (Next.js) and Metro (React Native).
_REJECTS_LINKS = re.compile(
    r"files outside of the (workspace|project) root|points out of the filesystem root"
    r"|Could not find the Next\.js package|Failed to get the SHA-1 for"
)


@dataclass
class Verdict:
    outcome: str
    causes: list[Difference] = field(default_factory=list)
    failure: Run | None = None
    runs: int = 0
    seconds: float = 0.0
    kept: str = ""
    linked: bool = False  # installed packages were links until the end


def minimize(candidates: Sequence[Difference], works: Callable[[list[Difference]], bool]) -> list[Difference]:
    """The smallest part of `candidates` that is enough to make `works` true.

    Expects works([]) to be false and works(candidates) to be true. Each round
    bisects for the shortest prefix that works. The last element of that prefix
    is needed, everything after it is not, and the search goes on before it.
    """
    needed: list[Difference] = []
    pool = list(candidates)
    while True:
        low, high = 0, len(pool)  # too short, long enough
        while high - low > 1:
            middle = (low + high) // 2
            if works(needed + pool[:middle]):
                high = middle
            else:
                low = middle
        needed.append(pool[high - 1])
        pool = pool[: high - 1]
        if not pool or works(needed):
            return needed


class Investigation:
    def __init__(
        self,
        repo: Repo,
        command: Command,
        ui: UI,
        timeout: float = 600,
        deps: str = "auto",
        verbose: bool = False,
        keep: bool = False,
    ):
        if not repo.head:
            raise GitError("this repository has no commits yet, so there is nothing to clone")
        self.repo = repo
        self.command = command
        self.ui = ui
        self.timeout = timeout
        self.deps = ("none" if command.sets_up_dependencies else "link") if deps == "auto" else deps
        self.may_copy = deps == "auto"
        self.verbose = verbose
        self.keep = keep
        self.runs = 0
        self._known: dict[frozenset[int], Run] = {}

    def go(self) -> Verdict:
        start = time.monotonic()
        # Before the first run, so files that the run itself creates do not count.
        self.pool = collect(self.repo)
        here = self._run_here()
        if not here.ok:
            verdict = Verdict(NOWHERE, failure=here)
        else:
            with Sandbox(self.repo, self.deps) as self.sandbox:
                verdict = self._compare()
                verdict.linked = self.sandbox.linked
                if self.keep:
                    self.sandbox.rebuild()
                    self.sandbox.close = lambda: None
                    verdict.kept = str(self.sandbox.root)
        verdict.runs = self.runs
        verdict.seconds = time.monotonic() - start
        return verdict

    def _compare(self) -> Verdict:
        if self.sandbox.dependencies:
            names = ", ".join(self.sandbox.dependencies[:3])
            more = len(self.sandbox.dependencies) - 3
            names += f" and {more} more" if more > 0 else ""
            self.ui.print(self.ui.paint(f"    installed packages come along: {names}", "dim"))
        while True:
            fresh = self._try([], "fresh clone")
            if fresh.ok:
                return Verdict(EVERYWHERE)
            candidates, last = self._reproduce(fresh)
            if candidates is not None:
                return Verdict(ONLY_HERE, causes=self._narrow(candidates), failure=fresh)
            if not self._copy_packages():
                return Verdict(UNCLEAR, failure=last)

    def _links_rejected(self, run: Run) -> bool:
        return self.may_copy and self.sandbox.linked and bool(_REJECTS_LINKS.search(run.output))

    def _copy_packages(self) -> bool:
        """Links are fast, but some tools reject them. Then start over with copies, if there is room."""
        if not (self.may_copy and self.sandbox.linked):
            return False
        size = self.sandbox.packages_size()
        if size > shutil.disk_usage(self.sandbox.base).free * 0.8:
            self.ui.print(
                self.ui.paint(f"    links do not work here, and copies need {megabytes(size)}", "dim")
            )
            self.may_copy = False
            return False
        self.ui.print(
            self.ui.paint(f"    as copies, because links do not work here: {megabytes(size)}", "dim")
        )
        self.sandbox.copy_packages()
        self._known.clear()
        return True

    def _reproduce(self, run: Run) -> tuple[list[Difference] | None, Run]:
        """Find a set of differences that makes the clone work, small if we are lucky."""
        added: list[Difference] = []
        suspects = [difference for difference in self.pool if isinstance(difference, Edits)]
        while not run.ok:
            if self._links_rejected(run):
                return None, run
            suspects = suspects or self._suspects(run, added)
            if not suspects:
                break
            added += suspects
            run = self._try(added, "+ " + _names(suspects))
            suspects = []
        if run.ok:
            return added, run
        rest = [difference for difference in self.pool if difference not in added]
        if not rest:
            return None, run
        everything = added + rest
        run = self._try(everything, "+ everything else on this machine")
        if run.ok:
            return everything, run
        # Copied build output can carry absolute paths that only break the clone.
        lean = [d for d in everything if not (isinstance(d, LocalFile) and is_build_output(d.name))]
        if len(lean) < len(everything):
            run = self._try(lean, "  … without build output")
            if run.ok:
                return lean, run
        return None, run

    def _suspects(self, run: Run, added: list[Difference]) -> list[Difference]:
        """Differences the output mentions: in its key line if possible, else anywhere."""
        left = [difference for difference in self.pool if difference not in added]
        for text in (self._key_line(run), run.output):
            suspects = [difference for difference in left if difference.mentioned_in(text)]
            if suspects:
                return suspects
        return []

    def _key_line(self, run: Run) -> str:
        return key_line(run.output, lambda text: any(d.mentioned_in(text) for d in self.pool))

    def _narrow(self, candidates: list[Difference]) -> list[Difference]:
        before, start = self.runs, time.monotonic()

        def works(chosen: list[Difference]) -> bool:
            label = f"narrowing down {plural(len(candidates), 'difference')}, run {self.runs - before + 1}"
            return self._attempt(chosen, label).ok

        causes = minimize(candidates, works)
        extra = self.runs - before
        if extra:
            label = f"narrowed {plural(len(candidates), 'difference')} down to {len(causes)}"
            if len(causes) == len(candidates):
                label = f"checked that it needs {'both' if len(causes) == 2 else f'all {len(causes)}'}"
            self._step("ok", label, plural(extra, "run"), time.monotonic() - start)
        return sorted(causes, key=candidates.index)

    # Running

    def _run_here(self) -> Run:
        env = {**os.environ, "ONLYHERE": "1"}
        if os.path.realpath(env.get("PWD", "")) != str(self.repo.start):
            env["PWD"] = str(self.repo.start)  # started somewhere else, with -C
        run = self._execute(self.repo.start, env, "here", clean_up=False)
        self._report("here", run)
        return run

    def _try(self, chosen: list[Difference], label: str) -> Run:
        run = self._attempt(chosen, label)
        if not self._links_rejected(run):
            self._report(label, run)
        return run

    def _attempt(self, chosen: list[Difference], label: str) -> Run:
        key = frozenset(map(id, chosen))
        if key not in self._known:
            env = self.sandbox.rebuild(chosen)
            cwd = self.sandbox.root / relative_to(self.repo.start, self.repo.root)
            cwd.mkdir(parents=True, exist_ok=True)
            env["PWD"] = str(cwd)
            run = self._execute(cwd, env, label)
            output = run.output.replace(str(self.sandbox.root) + os.sep, "")
            self._known[key] = Run(run.code, run.seconds, output)
        return self._known[key]

    def _execute(self, cwd, env, label: str, clean_up: bool = True) -> Run:
        self.runs += 1
        self.ui.live(f"    {label} …")
        run = self.command.run(
            cwd,
            env,
            self.timeout,
            tick=lambda seconds: self.ui.live(f"    {label} … {seconds:.0f}s"),
            clean_up=clean_up,
        )
        self.ui.clear_live()
        if self.verbose and run.output.strip():
            for line in run.output.rstrip().splitlines():
                self.ui.print(self.ui.paint("    | " + line, "dim"))
        return run

    def _report(self, label: str, run: Run) -> None:
        self._step("ok" if run.ok else "bad", label, run.status, run.seconds)
        if not run.ok and self.runs > 1:
            line = self._key_line(run)
            if line:
                self.ui.print("      " + self.ui.paint(self.ui.shorten(line, self.ui.width - 6), "dim"))

    def _step(self, symbol: str, label: str, status: str, seconds: float) -> None:
        ui = self.ui
        width = max(min(ui.width - 26, 58), 30)
        color = {"ok": "green", "bad": "red"}[symbol]
        ui.print(
            f"  {ui.symbol(symbol)} {ui.shorten(label, width):<{width}} "
            f"{ui.paint(f'{status:<10}', color)}{ui.paint(duration(seconds).rjust(8), 'dim')}"
        )


def duration(seconds: float) -> str:
    return f"{seconds:.2f}s" if seconds < 10 else f"{seconds:.1f}s"


def megabytes(size: int) -> str:
    return f"{max(round(size / 1e6), 1):,} MB"


def _names(differences: list[Difference]) -> str:
    labels = [difference.label for difference in differences]
    return ", ".join(labels[:2]) + (f" and {len(labels) - 2} more" if len(labels) > 2 else "")
