"""Options, help texts, error messages and output formats."""

from __future__ import annotations

import io
import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import onlyhere
from onlyhere import cli
from onlyhere.command import Command
from onlyhere.scan import CHECKS
from onlyhere.ui import UI

from .helpers import PYTHON, ProjectTest

SOURCE = Path(onlyhere.__file__).resolve().parent.parent


class SplitCommand(unittest.TestCase):
    def test_own_options_and_command(self):
        for argv, own, command in (
            ("", "", None),
            ("--strict --only home-path", "--strict --only home-path", None),
            ("-- npm test", "", "npm test"),
            ("npm test", "", "npm test"),
            ("-v --timeout 5 -- npm test -- --watch", "-v --timeout 5", "npm test -- --watch"),
            ("--timeout 5 npm run -v", "--timeout 5", "npm run -v"),
            ("explain home-path", "explain home-path", None),
            ("-C some/dir pytest -x", "-C some/dir", "pytest -x"),
        ):
            with self.subTest(argv):
                expected = (own.split(), command.split() if command is not None else None)
                self.assertEqual(expected, cli.split_command(argv.split()))

    def test_a_folder_is_not_a_command(self):
        self.assertEqual((["-C", os.curdir], None), cli.split_command([os.curdir]))


class Commands(unittest.TestCase):
    def test_shell_only_when_needed(self):
        self.assertFalse(Command(["npm", "test"]).shell)
        self.assertFalse(Command(["pytest"]).shell)
        self.assertTrue(Command(["npm ci && npm test"]).shell)

    def test_knows_commands_that_install(self):
        for words, installs in (
            (["npm ci && npm test"], True),
            (["pip", "install", "-r", "requirements.txt"], True),
            (["uv", "run", "pytest"], True),
            (["~/.local/bin/uv run pytest"], True),
            (["python3", "-m", "tox"], True),
            (["cd web && CI=1 pnpm install"], True),
            (["yarn && yarn test"], True),
            (["npm", "test"], False),
            (["yarn", "test"], False),
            (["pytest", "tests/test_install.py", "tests/test_tox.py"], False),
            (["/home/anna/.local/share/uv/python/bin/python3", "test.py"], False),
        ):
            with self.subTest(words):
                self.assertEqual(installs, Command(words).sets_up_dependencies)


class CommandLine(ProjectTest):
    def test_scan_exit_codes(self):
        self.commit({"a.py": ""})
        self.assertEqual(0, self.onlyhere()[0])
        self.commit({"a.py": "x = '/Users/anna/a.csv'"})
        self.assertEqual(0, self.onlyhere()[0])  # only a warning
        self.assertEqual(1, self.onlyhere("--strict")[0])
        self.assertEqual(0, self.onlyhere("--strict", "--skip", "home-path")[0])
        self.commit({"b.js": "import './A'", "a.js": ""})
        self.assertEqual(1, self.onlyhere()[0])

    def test_scan_text(self):
        self.commit({"b.js": "import './A'", "a.js": ""})
        output = self.onlyhere()[1]
        self.assertIn("import-case", output)
        self.assertIn("b.js:1", output)
        self.assertIn("It works here. 1 problem says it may not work anywhere else.", output)

    def test_scan_json(self):
        self.commit({"b.js": "import './A'", "a.js": ""})
        result = json.loads(self.onlyhere("--format", "json")[1])
        self.assertEqual(1, result["problems"])
        self.assertEqual("import-case", result["findings"][0]["check"])

    def test_scan_github(self):
        self.commit({"100%,x/b.js": "import './A'", "100%,x/a.js": ""})
        output = self.onlyhere("--format", "github")[1]
        annotation = "::error file=100%25%2Cx/b.js,line=1,title=onlyhere%3A import-case::"
        self.assertIn(annotation + "./A is 100%25,x/a.js in git%0AElsewhere: ", output)

    def test_scan_changes_nothing(self):
        self.commit({"a.js": "import './b'"})
        self.write({"b.js": ""})
        before = self.git("status", "--porcelain")
        index = (self.root / ".git/index").read_bytes()
        self.onlyhere()
        self.assertEqual(before, self.git("status", "--porcelain"))
        self.assertEqual(index, (self.root / ".git/index").read_bytes())

    def test_mistakes(self):
        self.commit({"a": ""})
        for arguments, message in (
            (("--only", "nope"), "there is no check called nope"),
            (("explain", "nope"), "there is no check called nope"),
            (("--",), "there is no command after --"),
            (("--timeout", "0", "--", "true"), "--timeout must be more than 0"),
            (("--colour",), "unrecognized arguments: --colour"),
        ):
            with self.subTest(arguments):
                code, output = self.onlyhere(*arguments)
                self.assertEqual(2, code)
                self.assertIn(message, output)
                self.assertNotIn("Traceback", output)

    def test_not_a_repository(self):
        self.root = self.base
        code, output = self.onlyhere()
        self.assertEqual(2, code)
        self.assertIn("is not a git repository", output)

    def test_no_commits_yet(self):
        code, output = self.onlyhere("--", PYTHON, "-c", "")
        self.assertEqual(2, code)
        self.assertIn("no commits yet", output)
        self.assertEqual(0, self.onlyhere()[0])

    def test_git_is_missing(self):
        self.commit({"a": ""})
        os.environ["PATH"] = str(self.home)
        code, output = self.onlyhere()
        self.assertEqual(2, code)
        self.assertIn("git is not installed", output)

    def test_unusual_file_names(self):
        names = ["with space.js", "ünïcode.js", "quote'.js"]
        names += [] if os.name == "nt" else ['"double".js', "tab\t.js"]
        for name in names:
            with self.subTest(name):
                self.commit({"a.js": "", name: "import './A'"})
                (finding,) = self.scan("import-case")
                self.assertEqual(name, finding.path)
                self.git("rm", "--quiet", "--", name)

    def test_help_version_and_explain(self):
        self.assertIn("onlyhere -- <command>", self.onlyhere("--help")[1])
        self.assertEqual(f"onlyhere {onlyhere.__version__}\n", self.onlyhere("--version")[1])
        overview = self.onlyhere("explain")[1]
        for name in CHECKS:
            self.assertIn(name, overview)
            self.assertIn("What others see", self.onlyhere("explain", name)[1])

    def test_help_mentions_every_option(self):
        for action in cli._parser()._actions:
            for option in action.option_strings:
                self.assertIn(option, cli.HELP)

    def test_demo(self):
        code, output = self.onlyhere("demo")
        self.assertEqual(0, code)
        self.assertIn("1. weather/lib/", output)
        self.assertIn("2. WEATHER_API_KEY", output)
        self.assertEqual([], os.listdir(self.temp))

    def test_as_a_program_with_a_plain_terminal(self):
        self.commit({"a.py": ""})
        environment = {**os.environ, "PYTHONPATH": str(SOURCE), "PYTHONIOENCODING": "ascii"}
        done = subprocess.run(
            [PYTHON, "-m", "onlyhere", "--", PYTHON, "a.py"],
            cwd=self.root,
            env=environment,
            capture_output=True,
            text=True,
        )
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertIn("It works in a fresh clone too.", done.stdout)
        self.assertTrue(done.stdout.isascii())


class Terminal(unittest.TestCase):
    def output(self, **options) -> str:
        stream = io.StringIO()
        ui = UI(stream, **options)
        ui.print(ui.paint("text", "bold", "red"))
        return stream.getvalue()

    def test_colors(self):
        with mock.patch.dict(os.environ, {"FORCE_COLOR": "", "NO_COLOR": ""}):
            self.assertEqual("text\n", self.output())
            self.assertEqual("\x1b[1;31mtext\x1b[0m\n", self.output(color=True))
        with mock.patch.dict(os.environ, {"FORCE_COLOR": "1", "NO_COLOR": ""}):
            self.assertIn("\x1b[", self.output())
        with mock.patch.dict(os.environ, {"FORCE_COLOR": "1", "NO_COLOR": "1"}):
            self.assertEqual("text\n", self.output())

    def test_text_wraps_with_a_hanging_indent(self):
        stream = io.StringIO()
        ui = UI(stream)
        ui.width = 70
        ui.wrapped("word " * 40, 15, first="    fix        ")
        first, *rest = stream.getvalue().splitlines()
        self.assertTrue(first.startswith("    fix        word"))
        self.assertTrue(rest and all(line.startswith(" " * 15 + "word") for line in rest))
        self.assertTrue(all(len(line) <= 70 for line in [first, *rest]))
