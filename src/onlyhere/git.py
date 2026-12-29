"""Read-only facts about a git repository.

Every command here only reads. onlyhere never writes to your repository: fresh
clones live in a temporary directory (see sandbox.py).
"""

from __future__ import annotations

import os
import posixpath
import re
import shlex
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import NamedTuple

MAX_TEXT = 2_000_000

# git sets these for hooks. They pin commands to one repository, so they must
# not leak into anything that is meant to work on the fresh clone.
LOCATION_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_NAMESPACE",
    "GIT_PREFIX",
)

REGULAR = "100644"
EXECUTABLE = "100755"
SYMLINK = "120000"
SUBMODULE = "160000"


class GitError(Exception):
    """git is missing, or the folder is not a repository we can work with."""


@dataclass(frozen=True)
class Tracked:
    mode: str
    sha: str


class IgnoreRule(NamedTuple):
    where: str  # .gitignore:12
    pattern: str
    personal: bool  # from .git/info/exclude or the global excludes file, so not shared


def command(*words: str) -> str:
    """A git command to copy and paste, with quotes around paths that need them."""
    return shlex.join(["git", *words])


def run_git(
    args: list[str], cwd: str | os.PathLike, ok: tuple[int, ...] = (0,), env: dict | None = None
) -> str:
    settings = {**(os.environ if env is None else env), "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}
    try:
        done = subprocess.run(
            ["git", "-c", "core.quotepath=off", *args],
            cwd=cwd,
            env=settings,
            stdin=subprocess.DEVNULL,
            capture_output=True,
        )
    except FileNotFoundError:
        raise GitError("git is not installed, or it is not on your PATH") from None
    if done.returncode not in ok:
        message = done.stderr.decode("utf-8", "replace").strip() or f"git {args[0]} failed"
        raise GitError(message.replace("fatal: ", "", 1))
    return done.stdout.decode("utf-8", "surrogateescape")


class Repo:
    def __init__(self, start: str | os.PathLike = "."):
        self.start = Path(os.path.realpath(start))
        if not self.start.is_dir():
            raise GitError(f"{start} is not a directory")
        try:
            top = run_git(["rev-parse", "--show-toplevel"], self.start).rstrip("\r\n")
        except GitError as error:
            if "not a git repository" in str(error):
                raise GitError(
                    f"{self.start} is not a git repository. onlyhere compares what is on your "
                    "disk with what git would give to everyone else, so it needs one"
                ) from None
            raise
        self.root = Path(os.path.realpath(top))
        self._listings: dict[str, frozenset[str]] = {}
        self._texts: dict[str, str] = {}

    def git(self, *args: str, ok: tuple[int, ...] = (0,)) -> str:
        return run_git(list(args), self.root, ok)

    def _records(self, *args: str) -> list[str]:
        return [record for record in self.git(*args).split("\0") if record]

    # What git has

    @cached_property
    def head(self) -> str | None:
        return self.git("rev-parse", "--verify", "--quiet", "HEAD", ok=(0, 1)).strip() or None

    @cached_property
    def tracked(self) -> dict[str, Tracked]:
        entries = {}
        for record in self._records("ls-files", "-s", "-z"):
            meta, path = record.split("\t", 1)
            mode, sha, _stage = meta.split()
            entries[path] = Tracked(mode, sha)
        return entries

    @cached_property
    def files(self) -> list[str]:
        """Tracked regular files, without symlinks and submodules."""
        return [path for path, entry in self.tracked.items() if entry.mode.startswith("100")]

    @cached_property
    def tracked_dirs(self) -> set[str]:
        dirs = {""}
        for path in self.tracked:
            parent = posixpath.dirname(path)
            while parent not in dirs:
                dirs.add(parent)
                parent = posixpath.dirname(parent)
        return dirs

    @cached_property
    def tracked_lower(self) -> dict[str, str]:
        """Every tracked path and directory, findable without knowing upper and lower case."""
        return {path.lower(): path for path in [*self.tracked_dirs, *self.tracked]}

    @cached_property
    def commits_not_pushed(self) -> int | None:
        """How far HEAD is ahead of its upstream branch, or None without an upstream."""
        try:
            return int(self.git("rev-list", "--count", "@{upstream}..HEAD"))
        except (GitError, ValueError):
            return None

    # What only this machine has

    @cached_property
    def _status(self) -> list[str]:
        return self._records(
            "status",
            "--porcelain",
            "-z",
            "--no-renames",
            "--ignore-submodules=all",
            "--untracked-files=normal",
            "--ignored=matching",
        )

    @cached_property
    def untracked(self) -> list[str]:
        """New files git would add. A completely new directory is one entry ending in "/"."""
        return [record[3:] for record in self._status if record.startswith("?? ")]

    @cached_property
    def ignored(self) -> list[str]:
        """Files git ignores. A directory with a rule of its own is one entry ending in "/"."""
        return [record[3:] for record in self._status if record.startswith("!! ")]

    def new_files_in(self, directory: str) -> list[str]:
        """The files git would add from a new directory, so without the ignored ones."""
        return self._records("ls-files", "--others", "--exclude-standard", "-z", "--", directory)

    @cached_property
    def edited(self) -> dict[str, str]:
        """Tracked files that differ from HEAD, as {path: status letter}."""
        if not self.head:
            return {}
        parts = self._records("diff", "--name-status", "--no-renames", "-z", "HEAD")
        return dict(zip(parts[1::2], parts[::2]))

    @cached_property
    def hidden_edits(self) -> dict[str, str]:
        """Changed files that git was told not to look at, as {path: name of the flag}."""
        hidden = {}
        for record in self._records("ls-files", "-v", "-z"):
            tag, path = record[0], record[2:]
            if tag not in "Sh" or not os.path.isfile(self.root / path):
                continue
            entry = self.tracked.get(path)
            if entry and entry.mode.startswith("100"):
                current = self.git("hash-object", f"--path={path}", "--", path).strip()
                if current != entry.sha:
                    hidden[path] = "skip-worktree" if tag == "S" else "assume-unchanged"
        return hidden

    def ignore_rule(self, path: str) -> IgnoreRule | None:
        output = self.git("check-ignore", "-v", "--", path.rstrip("/"), ok=(0, 1))
        match = re.match(r"(.+?):(\d+):(.*)\t", output)
        if not match:
            return None
        source, line, pattern = match.groups()
        personal = os.path.isabs(source) or source.startswith((".git/", "~"))
        return IgnoreRule(f"{source}:{line}", pattern, personal)

    # Reading files

    def read(self, path: str) -> str:
        """The text of a file in the working tree, or "" if it is missing, binary or huge."""
        if path not in self._texts:
            self._texts[path] = self._read(path)
        return self._texts[path]

    def _read(self, path: str) -> str:
        full = self.root / path
        try:
            if os.path.getsize(full) > MAX_TEXT:
                return ""
            data = full.read_bytes()
        except OSError:
            return ""
        return "" if b"\0" in data[:8000] else data.decode("utf-8-sig", "replace")

    def exists_exactly(self, path: str) -> bool:
        """True if `path` is on disk with this exact spelling, even on case-insensitive disks."""
        if not path:
            return True
        parent, name = posixpath.split(path)
        return name in self.listing(parent) and self.exists_exactly(parent)

    def listing(self, directory: str) -> frozenset[str]:
        """The names in a directory of the working tree."""
        if directory not in self._listings:
            try:
                names = frozenset(os.listdir(self.root / directory))
            except OSError:
                names = frozenset()
            self._listings[directory] = names
        return self._listings[directory]

    def grep(
        self, pattern: str, *pathspecs: str, flags: tuple[str, ...] = ("-E",)
    ) -> Iterator[tuple[str, int, str]]:
        """Search tracked files. Yields (path, line number, line)."""
        yield from self.grep_any([pattern], *pathspecs, flags=flags)

    def grep_any(
        self, patterns: list[str], *pathspecs: str, flags: tuple[str, ...] = ("-E",)
    ) -> Iterator[tuple[str, int, str]]:
        layout = ("--no-color", "--no-column", "--no-heading", "--no-break", "--full-name")
        wanted = [argument for pattern in patterns for argument in ("-e", pattern)]
        output = self.git("grep", "-n", "-z", "-I", *layout, *flags, *wanted, "--", *pathspecs, ok=(0, 1))
        for record in output.split("\n"):
            match = re.match(r"([^\0]+)\0(\d+)[\0:](.*)", record, re.DOTALL)
            if match:
                yield match[1], int(match[2]), match[3]

    def named(self, *names: str) -> list[str]:
        """Tracked files with one of these base names, anywhere in the repository."""
        return [path for path in self.files if posixpath.basename(path) in names]
