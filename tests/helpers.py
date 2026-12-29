"""Temporary git repositories to run onlyhere on."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from onlyhere import cli
from onlyhere.git import Repo
from onlyhere.model import Finding
from onlyhere.sandbox import remove
from onlyhere.scan import scan

PYTHON = sys.executable

# Without these, programs do not even start.
_ESSENTIAL = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LD_LIBRARY_PATH")


class ProjectTest(unittest.TestCase):
    """Every test gets an empty home directory, a clean environment and a repository."""

    def setUp(self) -> None:
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix="onlyhere-test-")))
        self.addCleanup(remove, self.base)
        self.home = self.base / "home"
        self.temp = self.base / "tmp"
        self.root = self.base / "code" / "project"
        for directory in (self.home, self.temp, self.root):
            directory.mkdir(parents=True)
        environment = {name: os.environ[name] for name in _ESSENTIAL if name in os.environ}
        environment.update(
            HOME=str(self.home),
            USERPROFILE=str(self.home),
            TMPDIR=str(self.temp),
            TEMP=str(self.temp),
            TMP=str(self.temp),
            LOGNAME="tester",  # not the name of whoever runs the tests
            GIT_CONFIG_NOSYSTEM="1",
            PYTHONDONTWRITEBYTECODE="1",
        )
        for patch in (
            mock.patch.dict(os.environ, environment, clear=True),
            mock.patch.object(tempfile, "tempdir", str(self.temp)),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.git("init", "--quiet")
        # Committing must not depend on the machine that runs the tests.
        for name, value in (
            ("user.name", "test"),
            ("user.email", "test@example.com"),
            ("commit.gpgsign", "false"),
            ("core.autocrlf", "false"),
        ):
            self.git("config", name, value)

    def git(self, *args: str, cwd: Path | None = None) -> str:
        done = subprocess.run(
            ["git", *args], cwd=cwd or self.root, stdin=subprocess.DEVNULL, capture_output=True, text=True
        )
        if done.returncode:
            raise AssertionError(f"git {' '.join(args)}: {done.stderr}")
        return done.stdout

    def write(self, files: dict[str, str], root: Path | None = None) -> None:
        for name, text in files.items():
            path = (root or self.root) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode())

    def commit(self, files: dict[str, str] | None = None) -> None:
        self.write(files or {})
        self.git("add", "--all")
        self.git("commit", "--quiet", "--allow-empty", "-m", "test")

    def onlyhere(self, *args: str) -> tuple[int, str]:
        """Run the command line program. Returns the exit code and everything it printed."""
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = cli.main(["-C", str(self.root), *args])
        return code, output.getvalue()

    def verdict(self, *command: str, options: tuple[str, ...] = ()) -> dict:
        """Run a command through onlyhere and return the JSON result."""
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            cli.main(["-C", str(self.root), "--format", "json", *options, "--", *command])
        return json.loads(output.getvalue())

    def causes(self, *command: str, options: tuple[str, ...] = ()) -> list[str]:
        """The names of what onlyhere blames, after checking that it blames something."""
        verdict = self.verdict(*command, options=options)
        self.assertEqual("only-here", verdict["outcome"], verdict)
        return [cause["name"] for cause in verdict["causes"]]

    def scan(self, check: str) -> list[Finding]:
        return scan(Repo(self.root), only=[check])

    def assertClean(self, check: str) -> None:
        self.assertEqual([], [finding.title for finding in self.scan(check)])
