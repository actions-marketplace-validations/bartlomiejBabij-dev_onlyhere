"""Versions, YAML, TOML, .env, Dockerfiles and error messages."""

from __future__ import annotations

import unittest

from onlyhere import docker, dotenv, tomlite, yamlite
from onlyhere.command import key_line
from onlyhere.declared import line_of, read_json
from onlyhere.versions import overlap, parse, same


class Versions(unittest.TestCase):
    def test_ranges(self):
        for wanted, version, fits in (
            (">=18.17 <21", "20.1.0", True),
            (">=18.17 <21", "21.0.0", False),
            ("^20.19.0 || >=22.12.0", "21.5.0", False),
            ("^20.19.0 || >=22.12.0", "24.0.0", True),
            ("^0.2.3", "0.2.9", True),
            ("^0.2.3", "0.3.0", False),
            ("~1.2", "1.2.9", True),
            ("~1.2", "1.3.0", False),
            (">=3.9,<4.0", "3.13.1", True),
            ("~=3.9", "3.12.0", True),
            ("~> 3.2.0", "3.3.0", False),
            ("1.2 - 1.4", "1.4.9", True),
            ("20.x", "20.3.0", True),
            ("*", "7.0.0", True),
            ("!=3.9.0, >=3.8", "3.9.0", True),
        ):
            with self.subTest(f"{wanted} {version}"):
                self.assertEqual(fits, overlap(parse(wanted), parse(version)))

    def test_same(self):
        for runtime, first, second, expected in (
            ("node", "20", "v20.11.1", True),
            ("node", "lts/iron", "20", True),
            ("node", "18-alpine", "20", False),
            ("python", "3.11", "3.11.4", True),
            ("python", "3.11", "3.12", False),
            ("java", "1.8", "8", True),
            ("java", "temurin-17.0.6+10", "17", True),
            ("go", "go1.22.3", "1.22", True),
        ):
            with self.subTest(f"{runtime} {first} {second}"):
                self.assertEqual(expected, same(parse(first, runtime), parse(second, runtime), runtime))

    def test_no_fixed_version(self):
        for text in ("latest", "lts/*", "${{ matrix.node }}", "stable", ""):
            self.assertIsNone(parse(text, "node"), text)


WORKFLOW = """\
# comment
name: "CI: main"   # trailing
on: [push, 'pull_request']
env: { NODE: 20, "EMPTY": }
jobs:
  test: &base
    strategy:
      matrix:
        include:
        - os: ubuntu
          node: 22
        - { os: macos, node: 24 }
    steps:
      - uses: actions/checkout@v4
      -
        run: |
          echo "a: b"  # kept

          exit 0
      - name: folded
        run: >-
          one
          two
  copy:
    <<: *base
    url: http://example.com/#anchor
"""


class Yaml(unittest.TestCase):
    def test_everything_workflows_use(self):
        document = yamlite.load(WORKFLOW)
        self.assertEqual("CI: main", document["name"])
        self.assertEqual(["push", "pull_request"], document["on"])
        self.assertEqual("20", document["env"]["NODE"])
        job = document["jobs"]["test"]
        self.assertEqual("24", job["strategy"]["matrix"]["include"][1]["node"])
        self.assertEqual('echo "a: b"  # kept\n\nexit 0\n', job["steps"][1]["run"])
        self.assertEqual("one two", job["steps"][2]["run"])
        self.assertEqual(job["steps"], document["jobs"]["copy"]["steps"])
        self.assertEqual("http://example.com/#anchor", document["jobs"]["copy"]["url"])

    def test_line_numbers(self):
        document = yamlite.load("a:\n  b: 1\n\n  c:\n    - x\n    - y\n")
        self.assertEqual(2, document["a"]["b"].line)
        self.assertEqual(6, document["a"]["c"][1].line)

    def test_quoted_text(self):
        document = yamlite.load("a: \"tab\\t \\u00e9 \\x41\"\nb: 'it''s'\n\"c # d\": 1\n")
        self.assertEqual("tab\t é A", document["a"])
        self.assertEqual("it's", document["b"])
        self.assertEqual("1", document["c # d"])

    def test_broken_input_is_an_error(self):
        for source in ("a: [1, 2", 'a: "open', "{a: b"):
            with self.subTest(source), self.assertRaises(yamlite.YamlError):
                yamlite.load(source)


PYPROJECT = """\
[project]
name = "x" # comment
dependencies = [
    "a>=1", # with # signs
    'b',
]

[tool.poetry.dependencies]
"c" = { path = "../c", develop = true }
"""

DOCKERFILE = """\
# syntax=docker/dockerfile:1
ARG VERSION=22
FROM --platform=linux/amd64 node:${VERSION}-alpine AS build
RUN echo \\
    # comment inside
    done
COPY <<END /x
FROM fake:1
END
FROM build AS test
FROM gcr.io/distroless/nodejs20-debian12
"""


class OtherFormats(unittest.TestCase):
    def test_toml(self):
        entries = {(entry.table, entry.key): entry for entry in tomlite.entries(PYPROJECT)}
        self.assertEqual("x", entries["project", "name"].string)
        self.assertEqual(["a>=1", "b"], entries["project", "dependencies"].strings)
        self.assertEqual("../c", entries["tool.poetry.dependencies", "c"].field("path"))
        self.assertEqual(9, entries["tool.poetry.dependencies", "c"].line)

    def test_json_with_comments(self):
        source = '{\n  // comment\n  "url": "http://a//b", /* x */\n  "list": [1, 2,],\n}'
        self.assertEqual({"url": "http://a//b", "list": [1, 2]}, read_json(source))
        self.assertEqual(4, line_of(source, "list"))
        self.assertEqual({}, read_json("[1]"))
        self.assertEqual({}, read_json("{broken"))

    def test_dotenv(self):
        source = "# comment\nA=1\nexport B='two'\nC=\"line one\nline two\"\n\nnot an entry\nD: 4\n"
        self.assertEqual({"A", "B", "C", "D"}, dotenv.keys(source))
        self.assertEqual('C="line one\nline two"', dict(dotenv.parse(source))["C"])

    def test_dockerfile(self):
        images = list(docker.base_images(DOCKERFILE))
        self.assertEqual([("node:22-alpine", 3), ("gcr.io/distroless/nodejs20-debian12", 11)], images)
        self.assertEqual(("node", "22-alpine"), docker.runtime_of(images[0][0]))
        self.assertEqual(("node", "20"), docker.runtime_of(images[1][0]))
        self.assertIsNone(docker.runtime_of("nginx:1.27"))


PYTHON_ERROR = """\
Traceback (most recent call last):
  File "a.py", line 1
    import x
ModuleNotFoundError: No module named 'x'
"""

PYTEST_ERROR = """\
    def f():
>       os.environ['TOKEN']
E       KeyError: 'TOKEN'

============ 1 failed in 0.1s ============
"""

NODE_ERROR = """\
node:internal/modules/cjs/loader:1228
  throw err;
  ^

Error: Cannot find module './config'
    at Module._load (node:internal/modules/cjs/loader:1000:1)
"""


class KeyLine(unittest.TestCase):
    def test_finds_the_message(self):
        for expected, output in {
            "ModuleNotFoundError: No module named 'x'": PYTHON_ERROR,
            "KeyError: 'TOKEN'": PYTEST_ERROR,
            "Error: Cannot find module './config'": NODE_ERROR,
            "sh: 1: vitest: not found": "\n> test\n> vitest\n\nsh: 1: vitest: not found\n",
        }.items():
            with self.subTest(expected):
                self.assertEqual(expected, key_line(output))

    def test_prefers_lines_about_the_differences(self):
        output = "Error: build failed\nreading local.cfg\ncannot open local.cfg\nerror: 1 step failed\n"
        self.assertEqual("error: 1 step failed", key_line(output))
        self.assertEqual("cannot open local.cfg", key_line(output, lambda line: "local.cfg" in line))

    def test_silence(self):
        self.assertEqual("", key_line(""))
