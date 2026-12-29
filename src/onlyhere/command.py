"""Running the user's command and making sense of what it printed."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Callable

from .ui import strip_ansi

KEEP_OUTPUT = 400_000

_SHELL_SYNTAX = re.compile(r"[\s|&;<>()$`]")
# Programs that install packages, at the start of a command and not somewhere in a path.
_SETS_UP_DEPENDENCIES = re.compile(
    r"""(?:^|[;&|(]\s*|\b(?:then|do|exec|sudo|time|env|npx)\s+|\s-m\s+)(?:\w+=\S*\s+)*(?:[^\s;&|()]*/)?
    (?: (npm|pnpm|yarn|bun)\s+(ci|install|i|add|--frozen-lockfile|--immutable)
      | yarn(?=\s*[;&|]|\s*$)
      | uv | uvx | poetry | pdm | hatch | pipenv | tox | nox | rye | pixi
      | pip3?\s+install | (bundle|composer)\s+install
    )(?![^\s;&|)])""",
    re.VERBOSE,
)

_ERROR_LINES = (
    # From telling to vague. The first pattern that matches anything wins.
    re.compile(r"^\s*(E\s+)?([\w.]*(Error|Exception|Failure|NotFound)\b|panic|fatal|error(\[\w+\])?):?\s*\S"),
    re.compile(
        r"cannot|can't|could ?n[o']t|no such file|not found|does ?n[o']t exist|not set|missing|denied"
        r"|undefined|unable to|refused|required|is not defined|unexpected|invalid|no rule to make",
        re.IGNORECASE,
    ),
    re.compile(r"error|fail|fatal", re.IGNORECASE),
    re.compile(r"\S"),
)
_NOISE = re.compile(r"^\s*(at |npm (ERR!|error) |File \"|=+|-+|\^+|~+)|^\W*$|\b\d+ (failed|errors?)\b.* in ")


@dataclass(frozen=True)
class Run:
    code: int | None  # None: stopped by the timeout
    seconds: float
    output: str

    @property
    def ok(self) -> bool:
        return self.code == 0

    @property
    def status(self) -> str:
        if self.code is None:
            return "timed out"
        if self.code == 0:
            return "passes"
        if self.code < 0:
            try:
                return signal.Signals(-self.code).name
            except ValueError:
                pass
        return f"exit {self.code}"


class Command:
    """A command line. A single argument with spaces or shell syntax goes through the shell."""

    def __init__(self, words: Sequence[str]):
        self.words = list(words)
        self.shell = len(self.words) == 1 and bool(_SHELL_SYNTAX.search(self.words[0]))

    def __str__(self) -> str:
        return self.words[0] if self.shell else shlex.join(self.words)

    @property
    def sets_up_dependencies(self) -> bool:
        """Whether the command installs packages itself, so the clone should start without them."""
        return bool(_SETS_UP_DEPENDENCIES.search(str(self)))

    def run(
        self,
        cwd: str | os.PathLike,
        env: Mapping[str, str],
        timeout: float,
        tick: Callable[[float], None] = lambda seconds: None,
        clean_up: bool = True,
    ) -> Run:
        """Run to completion. `clean_up` also stops background processes the command left behind."""
        start = time.monotonic()
        # A file instead of a pipe: a leftover background process would keep a pipe open forever.
        with tempfile.TemporaryFile() as output:
            try:
                process = subprocess.Popen(
                    self._arguments(cwd, env),
                    shell=self.shell,
                    cwd=cwd,
                    env=dict(env),
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    **_own_group(),
                )
            except OSError as error:
                missing = isinstance(error, FileNotFoundError)
                reason = "command not found" if missing else error.strerror
                return Run(127 if missing else 126, 0.0, f"{self.words[0]}: {reason}")
            try:
                code = self._wait(process, start + timeout, tick)
            except BaseException:
                _stop(process)
                raise
            if code is None or clean_up:
                _stop(process)
            return Run(code, time.monotonic() - start, _tail(output))

    def _arguments(self, cwd: str | os.PathLike, env: Mapping[str, str]) -> str | list[str]:
        if self.shell:
            return self.words[0]
        if os.name == "nt":
            # CreateProcess does not know npm.cmd, and it resolves ./x against the wrong directory.
            local = os.path.join(cwd, self.words[0])
            found = shutil.which(local) or shutil.which(self.words[0], path=env.get("PATH"))
            return [found or self.words[0], *self.words[1:]]
        return self.words

    @staticmethod
    def _wait(process: subprocess.Popen, deadline: float, tick: Callable[[float], None]) -> int | None:
        start = time.monotonic()
        while True:
            try:
                return process.wait(timeout=0.1)
            except subprocess.TimeoutExpired:
                now = time.monotonic()
                if now > deadline:
                    return None
                tick(now - start)


def _own_group() -> dict:
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _stop(process: subprocess.Popen) -> None:
    """Stop the command and everything it started."""
    if os.name == "nt":
        if process.poll() is None:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(process.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            process.wait()
        return
    for sig, patience in ((signal.SIGTERM, 2.0), (signal.SIGKILL, 2.0)):
        try:
            os.killpg(process.pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        end = time.monotonic() + patience
        while time.monotonic() < end:
            process.poll()
            try:
                os.killpg(process.pid, 0)
            except (ProcessLookupError, PermissionError):
                return
            time.sleep(0.02)


def _tail(output) -> str:
    size = output.seek(0, os.SEEK_END)
    output.seek(max(0, size - KEEP_OUTPUT))
    return strip_ansi(output.read().decode("utf-8", "replace")).replace("\r\n", "\n")


def key_line(output: str, interesting: Callable[[str], bool] = lambda line: False) -> str:
    """The one line that best says what went wrong, `interesting` ones first."""
    lines = [line for line in output.splitlines() if not _NOISE.search(line)]
    best = ""
    for pattern in _ERROR_LINES:
        matching = [line for line in lines if pattern.search(line)]
        telling = [line for line in matching if interesting(line)]
        if telling and pattern is not _ERROR_LINES[-1]:
            best = telling[-1]
            break
        best = best or (matching[-1] if matching else "")
    return re.sub(r"^\s*E\s+", "", best).strip()
