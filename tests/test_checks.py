"""Every check: what it must find, and what it must leave alone."""

from __future__ import annotations

import json
import os
import unittest
from unittest import mock

from onlyhere.differences import swallowed
from onlyhere.git import IgnoreRule, Repo
from onlyhere.scan import CHECKS

from .helpers import ProjectTest

NEEDS_SYMLINKS = unittest.skipIf(os.name == "nt", "needs symlinks")
BUTTON = {"src/components/button.tsx": "export const Button = 1", "package.json": "{}"}


class NotInGit(ProjectTest):
    def test_rule_for_build_output_hides_source_code(self):
        self.commit(
            {
                ".gitignore": "# Python\nlib/\n",
                "tsconfig.json": '{ "compilerOptions": { "paths": { "@/*": ["./src/*"], } } } // comment',
                "src/app.ts": 'import { cn } from "@/lib/utils"',
            }
        )
        self.write({"src/lib/utils.ts": "export const cn = 1"})
        (finding,) = self.scan("not-in-git")
        self.assertTrue(finding.is_problem)
        self.assertEqual("src/app.ts:1", finding.where)
        self.assertEqual("src/lib/ is not in git, but src/app.ts imports it", finding.title)
        self.assertEqual("Module not found: Can't resolve '@/lib/utils'", finding.elsewhere)
        self.assertIn("change lib/ to /lib/ in .gitignore:2", finding.fix)

    def test_alias_without_tsconfig(self):
        self.commit({"package.json": "{}", "src/app.ts": 'import a from "@/a"'})
        self.write({"src/a.ts": ""})
        self.assertEqual(1, len(self.scan("not-in-git")))

    def test_forgotten_git_add(self):
        self.commit({"src/app.js": "const helper = require('./helper')"})
        self.write({"src/helper.js": ""})
        (finding,) = self.scan("not-in-git")
        self.assertEqual("git add src/helper.js", finding.fix)

    def test_python_module(self):
        self.commit(
            {"app/main.py": "from app.local_settings import KEY", ".gitignore": "local_settings.py\n"}
        )
        self.write({"app/local_settings.py": "KEY = 1"})
        (finding,) = self.scan("not-in-git")
        self.assertEqual("ModuleNotFoundError: No module named 'app.local_settings'", finding.elsewhere)
        self.assertIn("on purpose", finding.fix)

    def test_rules_that_hide_code_by_accident(self):
        for pattern, path, accident in (
            ("lib/", "src/lib/", True),
            ("lib", "src/lib/", True),
            ("*.sh", "scripts/deploy.sh", True),
            ("log*", "src/login.ts", True),
            ("dist/*", "dist/a.ts", True),
            ("log*", "log.py", False),
            ("*_local.py", "settings_local.py", False),
            ("config.*.ts", "config.dev.ts", False),
            ("/conf/local_*", "conf/local_dev.py", False),
        ):
            with self.subTest(pattern=pattern, path=path):
                self.write({path + "x.ts" if path.endswith("/") else path: "code"})
                rule = IgnoreRule(".gitignore:1", pattern, personal=False)
                self.assertEqual(accident, swallowed(Repo(self.root), rule, path))

    def test_personal_ignore_file(self):
        self.commit({"src/app.js": "import './helper'"})
        self.write({"src/helper.js": "", ".git/info/exclude": "helper.js\n"})
        (finding,) = self.scan("not-in-git")
        self.assertIn("personal ignore file", finding.fix)

    def test_config_file_that_code_opens(self):
        self.commit({"app.py": "load(open('config/local.json'))", ".gitignore": "local.json\n"})
        self.write({"config/local.json": "{}"})
        (finding,) = self.scan("not-in-git")
        self.assertFalse(finding.is_problem)

    def test_leaves_alone(self):
        self.commit(
            {
                ".gitignore": "dist/\nnode_modules/\n*.local.json\nextra.py\n",
                "package.json": "{}",
                "src/app.ts": 'import a from "../dist/a.js"\nimport b from "left-pad"\n// import c from "./c"',
                "app.py": "try:\n    import extra\nexcept ImportError:\n    extra = None\nopen('x.local.json')",
                "x.example.json": "{}",
            }
        )
        self.write(
            {
                "dist/a.js": "",
                "node_modules/left-pad/index.js": "",
                "src/c.ts": "",
                "extra.py": "",
                "x.local.json": "{}",
            }
        )
        self.assertClean("not-in-git")


class ImportCase(ProjectTest):
    def test_wrong_case_in_an_import(self):
        self.commit({**BUTTON, "src/app.tsx": "import { Button } from './components/Button'"})
        (finding,) = self.scan("import-case")
        self.assertTrue(finding.is_problem)
        self.assertEqual("./components/Button is src/components/button.tsx in git", finding.title)

    def test_wrong_case_in_a_directory(self):
        self.commit({**BUTTON, "src/app.tsx": "import { Button } from './Components/button'"})
        self.assertEqual(1, len(self.scan("import-case")))

    def test_file_renamed_only_in_case(self):
        self.commit({**BUTTON, "src/app.tsx": "import { Button } from './components/Button'"})
        self.git("config", "core.ignorecase", "true")  # the default on macOS and Windows
        old = self.root / "src/components/button.tsx"
        old.rename(old.with_name("Button.tsx"))
        (finding,) = self.scan("import-case")
        self.assertIn("git mv --force src/components/button.tsx src/components/Button.tsx", finding.fix)

    def test_other_languages(self):
        for name, text in {
            "style.css": "a { background: url('img/Logo.png') }",
            "index.html": '<img src="img/Logo.png">',
            "main.c": '#include "IMG/util.h"',
            "README.md": "![logo](img/Logo.png)",
        }.items():
            with self.subTest(name):
                self.commit({"img/logo.png": "x", "img/util.h": "", name: text})
                (finding,) = self.scan("import-case")
                self.assertEqual(name, finding.path)
                self.assertEqual(name != "README.md", finding.is_problem)
                self.git("rm", "--quiet", name)

    def test_leaves_alone(self):
        self.commit(
            {
                **BUTTON,
                "src/app.tsx": "import a from './components/button'\nimport b from './components/button.js'\n"
                "import React from 'react'\n// from './components/Button'\nimport c from './components'",
                "src/components/index.ts": "",
                "src/a.scss": "@use 'mixins'\n@import '~pkg/Mixins'",
                "src/_mixins.scss": "",
                "include/core/thing.h": "",
                "main.cpp": '#include "core/thing.h"\n#include "Python.h"',
                "examples/a.js": "import '../src/components/BUTTON'",
            }
        )
        self.assertClean("import-case")


class EnvUndocumented(ProjectTest):
    def test_key_that_only_the_dotenv_has(self):
        self.commit(
            {
                ".gitignore": ".env\n",
                ".env.example": "PORT=\n",
                "app.js": "listen(process.env.PORT)\ncharge(process.env.STRIPE_KEY)",
                "job.py": "import os\nos.environ['QUEUE_URL']",
            }
        )
        self.write({".env": "PORT=1\nSTRIPE_KEY=hidden-value\nQUEUE_URL=x\nNOBODY_READS_THIS=1\n"})
        (finding,) = self.scan("env-undocumented")
        self.assertEqual(["QUEUE_URL", "STRIPE_KEY"], [row.name for row in finding.rows])
        self.assertIn(".env.example", finding.fix)
        self.assertNotIn("hidden-value", repr(finding))

    def test_variable_from_the_shell(self):
        self.commit({"app.py": "import os\nos.environ['BILLING_URL']"})
        os.environ["BILLING_URL"] = "x"
        (finding,) = self.scan("env-undocumented")
        self.assertIn("$BILLING_URL is set in your shell", finding.title)

    def test_leaves_alone(self):
        self.commit(
            {
                ".gitignore": ".env\n",
                "README.md": "Set `API_KEY` before you start.",
                "app.js": "f(process.env.API_KEY, process.env.THEME ?? 'dark', process.env.MODE || 'x')",
                "app.py": "import os\nos.environ.get('LEVEL', 'info')\nos.getenv('REGION') or 'eu'",
                "run.sh": "echo ${COLOR:-red}",
                "tests/test_app.py": "import os\nos.environ['ONLY_IN_TESTS']",
            }
        )
        keys = ("API_KEY", "THEME", "MODE", "LEVEL", "REGION", "COLOR", "ONLY_IN_TESTS", "UNUSED")
        self.write({".env": "".join(f"{key}=1\n" for key in keys)})
        self.assertClean("env-undocumented")


class VersionDrift(ProjectTest):
    def setUp(self):
        super().setUp()
        self.machine = mock.patch("onlyhere.checks.drift.installed", return_value={}).start()
        self.addCleanup(mock.patch.stopall)

    @staticmethod
    def workflow(version: str, extra: str = "") -> str:
        return (
            "on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
            f"{extra}    steps:\n      - uses: actions/setup-node@v4\n        with:\n"
            f"          node-version: {version}\n"
        )

    def test_machine_against_nvmrc(self):
        self.machine.return_value = {"node": "24.1.0"}
        self.commit({".nvmrc": "20\n", "package.json": "{}"})
        (finding,) = self.scan("version-drift")
        self.assertEqual("Node.js: your machine and .nvmrc disagree", finding.title)
        self.assertTrue(finding.is_problem)
        self.assertEqual("switch this machine to 20, or update .nvmrc if the project moved on", finding.fix)

    def test_docker_ships_what_ci_never_tested(self):
        matrix = "    strategy:\n      matrix:\n        node: [20, 22]\n"
        self.commit(
            {
                "package.json": "{}",
                "Dockerfile": "ARG NODE=18\nFROM node:${NODE}-alpine AS build\nFROM build\n",
                ".github/workflows/ci.yml": self.workflow("${{ matrix.node }}", matrix),
            }
        )
        (finding,) = self.scan("version-drift")
        self.assertEqual("Node.js: CI and Docker disagree", finding.title)
        self.assertEqual(
            {"CI": "20, 22", "Docker": "18-alpine"}, {row.name: row.value for row in finding.rows}
        )

    def test_each_project_in_a_monorepo_counts_on_its_own(self):
        self.commit({f"{name}/.nvmrc": version for name, version in (("old", "18"), ("new", "24"))})
        self.commit({"old/package.json": "{}", "new/package.json": "{}"})
        self.assertClean("version-drift")

    def test_python(self):
        self.machine.return_value = {"python": "3.9.1"}
        self.commit({"pyproject.toml": '[project]\nname = "x"\nrequires-python = ">=3.10"\n'})
        (finding,) = self.scan("version-drift")
        self.assertEqual("Python: your machine and pyproject.toml disagree", finding.title)

    def test_leaves_alone(self):
        self.machine.return_value = {"node": "20.19.1", "go": "1.21.0"}
        self.commit(
            {
                "package.json": '{"engines": {"node": ">=18.17 <21 || >=22"}}',
                ".nvmrc": "v20",
                "Dockerfile": "FROM node:20.1-bookworm\n",
                ".github/workflows/ci.yml": self.workflow("lts/iron"),
                "go.mod": "module x\n\ngo 1.23\n",  # go downloads the right toolchain itself
                "vendor/x/.nvmrc": "8",
            }
        )
        self.assertClean("version-drift")


class Lockfile(ProjectTest):
    def package(self, **dependencies: str) -> str:
        return json.dumps({"private": True, "dependencies": dependencies}, indent=2)

    def npm_lock(self, wanted: dict[str, str], installed: dict[str, str]) -> str:
        packages = {"": {"dependencies": wanted}}
        packages.update({f"node_modules/{name}": {"version": version} for name, version in installed.items()})
        return json.dumps({"lockfileVersion": 3, "packages": packages})

    def test_npm(self):
        self.commit(
            {
                "package.json": self.package(zod="^4.0.0", clsx="^2.1.0", ok="^1.2.0"),
                "package-lock.json": self.npm_lock(
                    {"clsx": "^2.0.0", "ok": "^1.0.0"}, {"clsx": "2.0.0", "ok": "1.9.0"}
                ),
            }
        )
        (finding,) = self.scan("lockfile")
        self.assertEqual({"zod", "clsx"}, {row.name for row in finding.rows})

    def test_missing_from_other_lockfiles(self):
        manifest = self.package(zod="^4.0.0", clsx="^2.1.0")
        pyproject = '[project]\nname = "me"\ndependencies = ["requests>=2", "Flask-Login"]\n'
        for lock, text, files in (
            ("yarn.lock", '"clsx@^2.1.0":\n  version "2.1.0"\n', {"package.json": manifest}),
            (
                "pnpm-lock.yaml",
                "lockfileVersion: '9.0'\nimporters:\n  .:\n    dependencies:\n      clsx:\n"
                "        specifier: ^2.1.0\n        version: 2.1.0\npackages: {}\n",
                {"package.json": manifest},
            ),
            ("uv.lock", '[[package]]\nname = "flask-login"\n', {"pyproject.toml": pyproject}),
        ):
            with self.subTest(lock):
                self.commit({lock: text, **files})
                (finding,) = self.scan("lockfile")
                self.assertRegex(finding.title, f"^{lock} does not match .*: (zod|requests) is not")
                self.git("rm", "--quiet", lock, *files)

    def test_not_shared(self):
        self.commit({"package.json": self.package(), ".gitignore": "package-lock.json\n"})
        self.write({"package-lock.json": self.npm_lock({}, {})})
        (finding,) = self.scan("lockfile")
        self.assertEqual("package-lock.json is ignored by .gitignore:1", finding.title)

    def test_two_package_managers(self):
        self.commit({"package.json": self.package(), "yarn.lock": "", "package-lock.json": "{}"})
        (finding,) = self.scan("lockfile")
        self.assertIn("package-lock.json and yarn.lock both lock package.json", finding.title)

    def test_leaves_alone(self):
        self.commit(
            {
                "package.json": self.package(zod="^4.0.0", mine="workspace:*", other="file:./other"),
                "package-lock.json": self.npm_lock({"zod": "^4.0.0"}, {"zod": "4.1.0"}),
                "pyproject.toml": '[project]\nname = "me"\ndependencies = []\n'
                '[dependency-groups]\ntest = ["pytest"]\ndev = [{ include-group = "test" }]\n',
                "uv.lock": '[[package]]\nname = "pytest"\n',
            }
        )
        self.assertClean("lockfile")


class Places(ProjectTest):
    def test_home_path(self):
        self.commit({"train.py": "data = '/Users/anna/data/train.csv'"})
        (finding,) = self.scan("home-path")
        self.assertFalse(finding.is_problem)
        self.assertEqual("No such file or directory: /Users/anna/data/train.csv", finding.elsewhere)

    def test_my_own_home_path_is_worse(self):
        with mock.patch("onlyhere.checks.places._user_name", return_value="anna"):
            self.commit({"tests/test_a.py": r"path = 'C:\\Users\\anna\\x.txt'"})
            (finding,) = self.scan("home-path")
        self.assertTrue(finding.is_problem)

    def test_home_directories_that_everyone_has(self):
        self.commit({"setup.sh": "cp a.csv /home/vscode/data/a.csv\ncd /home/runner/work/shop\n"})
        for name in ("vscode", "runner"):
            with self.subTest(name), mock.patch.dict(os.environ, LOGNAME=name):
                self.assertClean("home-path")

    def test_ci_is_nobodys_machine(self):
        self.commit(
            {
                "train.py": "data = '/Users/anna/data/train.csv'",
                "run.sh": f"cd {self.root.as_posix()}/scripts\n",
            }
        )
        with mock.patch.dict(os.environ, CI="true", LOGNAME="anna"):
            (finding,) = self.scan("home-path")
        self.assertFalse(finding.is_problem)

    def test_the_folder_of_this_repository(self):
        self.commit({"run.sh": f"cd {self.root.as_posix()}/scripts\n"})
        if self.root.as_posix() == str(self.root):
            (finding,) = self.scan("home-path")
            self.assertIn("contains the folder this repository is in", finding.title)

    def test_home_path_leaves_alone(self):
        self.commit(
            {
                "README.md": "/Users/anna/project",
                "routes.js": "go('/home/settings/profile'); get('https://x.com/Users/anna/a.txt')",
                "a.py": "x = '/Users/yourname/data.csv'\n# /Users/anna/data.csv\ny = '/home/runner/work/a.txt'",
                "Dockerfile": "WORKDIR /home/anna/app.d\n",
            }
        )
        self.assertClean("home-path")

    def test_dependencies_outside_the_repository(self):
        for name, text in {
            "package.json": '{"dependencies": {"ui": "file:../ui"}}',
            "go.mod": "module a\n\nreplace example.com/b => ../b\n",
            "Cargo.toml": '[dependencies]\ncommon = { path = "../common" }\n',
            "requirements.txt": "requests\n-e ../library\n",
            "Gemfile": "gem 'engine', path: '../engine'\n",
        }.items():
            with self.subTest(name):
                self.commit({name: text})
                (finding,) = self.scan("outside-repo")
                self.assertEqual(name, finding.path)
                self.git("rm", "--quiet", name)

    def test_dependencies_inside_are_fine(self):
        self.commit(
            {
                "apps/web/package.json": '{"dependencies": {"ui": "file:../../packages/ui"}}',
                "crates/a/Cargo.toml": '[dependencies]\nb = { path = "../b" }\n',
                "requirements.txt": "-e .\n./local\n",
                "Gemfile": "gem 'docs', path: '../docs' if Dir.exist?('../docs')\n",
            }
        )
        self.assertClean("outside-repo")

    @NEEDS_SYMLINKS
    def test_symlink_and_linked_package(self):
        (self.root / "shared").symlink_to("/opt/shared")
        self.commit({"package.json": '{"dependencies": {"ui": "^1.0.0"}}', ".gitignore": "node_modules\n"})
        self.write({"../ui/package.json": "{}"})
        (self.root / "node_modules").mkdir()
        (self.root / "node_modules/ui").symlink_to("../../ui")
        titles = [finding.title for finding in self.scan("outside-repo")]
        self.assertEqual("shared is a symlink to /opt/shared, which is outside this repository", titles[0])
        self.assertIn("ui is linked to", titles[1])


class Scripts(ProjectTest):
    SCRIPT = "#!/bin/sh\necho hi\n"

    def test_script_without_executable_bit(self):
        self.commit({"scripts/a.sh": self.SCRIPT})
        for name, text in {
            "package.json": '{"scripts": {"build": "tsc && ./scripts/a.sh"}}',
            "Makefile": "all:\n\t./scripts/a.sh --fast\n",
            ".github/workflows/ci.yml": "jobs:\n  a:\n    steps:\n      - run: |\n          echo\n          ./scripts/a.sh\n",
            "Dockerfile": 'FROM alpine\nCOPY scripts/a.sh /usr/bin/\nENTRYPOINT ["/usr/bin/a.sh"]\n',
        }.items():
            with self.subTest(name):
                self.commit({name: text})
                (finding,) = self.scan("exec-bit")
                self.assertEqual(name, finding.path)
                self.assertEqual("git update-index --chmod=+x scripts/a.sh", finding.fix)
                self.git("rm", "--quiet", name)

    def test_exec_bit_leaves_alone(self):
        self.commit({"scripts/ok.sh": self.SCRIPT, "scripts/no.sh": self.SCRIPT})
        self.git("update-index", "--chmod=+x", "scripts/ok.sh")
        self.commit(
            {
                "package.json": '{"scripts": {"a": "./scripts/ok.sh", "b": "sh scripts/no.sh"}}',
                "Makefile": "all:\n\tchmod +x scripts/no.sh\n\t./scripts/no.sh\n\tX=$(sh scripts/no.sh)\n",
                "Dockerfile": 'FROM alpine\nCOPY --chmod=755 scripts/no.sh /\nENTRYPOINT ["/no.sh"]\n',
            }
        )
        self.git("update-index", "--chmod=+x", "scripts/ok.sh")
        self.assertClean("exec-bit")

    def test_windows_line_endings(self):
        self.commit({"a.sh": "#!/bin/bash\r\necho\r\n", "b.sh": self.SCRIPT, "c.bat": "echo\r\n"})
        (finding,) = self.scan("crlf-script")
        self.assertEqual("a.sh", finding.path)
        self.assertIn("/bin/bash^M: bad interpreter", finding.elsewhere)

    def test_mac_only_options(self):
        self.commit(
            {
                "a.sh": "sed -i '' 's/a/b/' x\n",
                "b.sh": "date -v+1d\n",
                "ok.sh": "sed -i.bak 's/a/b/' x\ndate -d tomorrow\n# sed -i '' x\n",
                "aware.sh": "if [ $(uname) = Darwin ]; then sed -i '' 's/a/b/' x; fi\n",
            }
        )
        self.assertEqual(["a.sh", "b.sh"], [finding.path for finding in self.scan("mac-only-shell")])


class Repository(ProjectTest):
    def test_hidden_edit(self):
        self.commit({"a.cfg": "1", "b.cfg": "1"})
        self.git("update-index", "--skip-worktree", "a.cfg")
        self.git("update-index", "--assume-unchanged", "b.cfg")
        self.write({"a.cfg": "2"})
        (finding,) = self.scan("hidden-edits")
        self.assertEqual("a.cfg is changed here, but git was told not to look", finding.title)

    def test_paths_that_collide(self):
        # Straight into the index, because a disk that ignores case cannot hold both.
        blob = self.git("hash-object", "-w", "--stdin").strip()
        allow = ("-c", "core.protectNTFS=false")  # on Windows, git would refuse the last one
        for path in ("docs/Guide.md", "docs/guide.md", "aux.txt"):
            self.git(*allow, "update-index", "--add", "--cacheinfo", f"100644,{blob},{path}")
        titles = [finding.title for finding in self.scan("path-collision")]
        self.assertEqual(
            [
                "docs/Guide.md and docs/guide.md are the same path on macOS and Windows",
                "Windows cannot create aux.txt",
            ],
            titles,
        )

    def test_docker_context(self):
        self.commit({"package.json": "{}", "Dockerfile": "FROM node:22\nCOPY . .\n"})
        (finding,) = self.scan("docker-context")
        self.assertIn("copies node_modules from your machine", finding.title)
        self.commit({".dockerignore": "**/node_modules\n"})
        self.assertClean("docker-context")


class Ignoring(ProjectTest):
    def setUp(self):
        super().setUp()
        self.commit(
            {"a.py": "x = '/Users/anna/a.csv'", "b/c.py": "x = '/Users/anna/a.csv'\ny = '/Users/bella/b.csv'"}
        )

    def paths(self) -> set[str]:
        return {finding.path for finding in self.scan("home-path")}

    def test_ignore_file(self):
        self.assertEqual({"a.py", "b/c.py"}, self.paths())
        for rule, left in (
            ("home-path", set()),
            ("home-path: a.py", {"b/c.py"}),
            ("b/", {"a.py"}),
            ("# just a comment\n*.py", set()),
            ("lockfile", {"a.py", "b/c.py"}),
        ):
            with self.subTest(rule):
                self.write({".onlyhereignore": rule})
                self.assertEqual(left, self.paths())

    def test_comment_in_the_file(self):
        self.commit({"a.py": "# onlyhere-ignore: only used on my machine\nx = '/Users/carla/a.csv'"})
        self.assertEqual({"b/c.py"}, self.paths())

    def test_one_of_several_places(self):
        self.commit({"d.py": "x = '/Users/anna/a.csv'"})
        titles = [finding.title for finding in self.scan("home-path")]
        self.assertIn("3 places contain a path to a home directory", titles)
        self.write({".onlyhereignore": "home-path: a.py\nb/\n"})
        (finding,) = self.scan("home-path")
        self.assertEqual("d.py:1 contains a path to a home directory", finding.title)

    def test_every_check_knows_what_it_is_about(self):
        self.commit(
            {
                "app.js": "import './Header'\nimport './secret'\nuse(process.env.SHOP_KEY)",
                "header.js": "",
                "package.json": '{ "scripts": { "start": "./start.sh" }, "engines": { "node": ">=99" } }',
                "start.sh": "#!/bin/sh",
                ".nvmrc": "20",
            }
        )
        self.write({"secret.js": "", ".env": "SHOP_KEY=1"})
        os.environ["CI"] = "1"  # whatever Node.js this machine has does not matter here
        for rule in (
            "import-case: app.js",
            "not-in-git: secret.js",
            "env-undocumented: SHOP_*",
            "exec-bit: start.sh",
            "version-drift: .nvmrc",
        ):
            with self.subTest(rule):
                check = rule.split(":")[0]
                self.write({".onlyhereignore": ""})
                self.assertEqual(1, len(self.scan(check)))
                self.write({".onlyhereignore": rule})
                self.assertEqual([], self.scan(check))


class Documentation(unittest.TestCase):
    def test_every_check_explains_itself(self):
        for name, check in CHECKS.items():
            with self.subTest(name):
                self.assertEqual(name, check.id)
                self.assertTrue(check.summary and check.symptoms and check.why and check.fix)
                self.assertLess(len(check.summary), 100)
