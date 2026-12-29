"""onlyhere -- <command>: real runs in real clones."""

from __future__ import annotations

import os
import random
import signal
import subprocess
import time
import unittest
from pathlib import Path
from unittest import mock

import onlyhere
from onlyhere.investigate import minimize

from .helpers import PYTHON, ProjectTest

NEEDS_SYMLINKS = unittest.skipIf(os.name == "nt", "needs symlinks")


def needs(*paths: str) -> str:
    """A test script that only passes when these files exist."""
    return "import os, sys\n" + "".join(
        f"if not os.path.exists({path!r}): sys.exit('no such file: {path}')\n" for path in paths
    )


class Minimize(unittest.TestCase):
    def test_finds_exactly_what_is_needed(self):
        chance = random.Random(7)
        for _ in range(500):
            size = chance.randint(1, 60)
            needed = set(chance.sample(range(size), chance.randint(1, min(size, 5))))
            found = minimize(list(range(size)), lambda chosen, needed=needed: needed <= set(chosen))
            self.assertEqual(needed, set(found))

    def test_finds_one_of_two_alternatives(self):
        found = minimize(list("abcdef"), lambda chosen: "b" in chosen or "e" in chosen)
        self.assertEqual(["b"], found)

    def test_needs_few_runs(self):
        runs = []

        def works(chosen):
            runs.append(chosen)
            return 137 in chosen

        self.assertEqual([137], minimize(list(range(1000)), works))
        self.assertLessEqual(len(runs), 12)


class Verdicts(ProjectTest):
    def test_works_everywhere(self):
        self.commit({"test.py": "print('fine')"})
        self.assertEqual("works-everywhere", self.verdict(PYTHON, "test.py")["outcome"])
        code, output = self.onlyhere("--", PYTHON, "test.py")
        self.assertEqual(0, code)
        self.assertIn("It works in a fresh clone too.", output)

    def test_fails_here_too(self):
        self.commit({"test.py": "raise SystemExit('broken')"})
        code, output = self.onlyhere("--", PYTHON, "test.py")
        self.assertEqual(2, code)
        self.assertIn("does not work here either", output)
        self.assertIn("broken", output)

    def test_bound_to_this_folder(self):
        # Nothing that can be copied explains this one, and that is what it should say.
        self.commit({"test.py": f"import os, sys\nsys.exit(os.getcwd() != {str(self.root)!r})"})
        code, output = self.onlyhere("--", PYTHON, "test.py")
        self.assertEqual(2, code)
        self.assertIn("even with everything this machine has", output)

    def test_report_names_the_cause_and_the_fix(self):
        self.commit({"test.py": needs("local.cfg"), ".gitignore": "*.cfg\n"})
        self.write({"local.cfg": "x"})
        code, output = self.onlyhere("--", PYTHON, "test.py")
        self.assertEqual(1, code)
        self.assertIn("1. local.cfg", output)
        self.assertIn("ignored by .gitignore:1", output)
        self.assertIn("Proof: the clone fails without it and passes with it", output)

    def test_json(self):
        self.commit({"test.py": needs("local.cfg")})
        self.write({"local.cfg": "x"})
        verdict = self.verdict(PYTHON, "test.py")
        self.assertEqual("file", verdict["causes"][0]["kind"])
        self.assertEqual("git add local.cfg", verdict["causes"][0]["fix"])
        self.assertEqual("no such file: local.cfg", verdict["error"])
        self.assertGreaterEqual(verdict["runs"], 3)

    def test_command_that_does_not_exist(self):
        self.commit({"a.txt": ""})
        verdict = self.verdict("no-such-program-anywhere")
        self.assertEqual("fails-here-too", verdict["outcome"])
        self.assertIn("command not found", verdict["error"])

    def test_timeout(self):
        self.commit({"test.py": "import time\ntime.sleep(30)"})
        verdict = self.verdict(PYTHON, "test.py", options=("--timeout", "0.5"))
        self.assertEqual("fails-here-too", verdict["outcome"])
        self.assertLess(verdict["seconds"], 15)


class Causes(ProjectTest):
    def test_untracked_file(self):
        self.commit({"test.py": "import helper"})
        self.write({"helper.py": ""})
        self.assertEqual(["helper.py"], self.causes(PYTHON, "test.py"))

    def test_new_directory(self):
        self.commit({"test.py": needs("data/a/b.csv")})
        self.write({"data/a/b.csv": "1"})
        self.assertEqual(["data/"], self.causes(PYTHON, "test.py"))

    def test_uncommitted_changes(self):
        self.commit({"test.py": "import lib\nlib.new()", "lib.py": ""})
        self.write({"lib.py": "def new(): pass"})
        self.assertEqual(["your uncommitted changes"], self.causes(PYTHON, "test.py"))

    def test_deleted_file(self):
        self.commit({"test.py": "import os, sys\nsys.exit(os.path.exists('old.cfg'))", "old.cfg": ""})
        (self.root / "old.cfg").unlink()
        self.assertEqual(["your uncommitted changes"], self.causes(PYTHON, "test.py"))

    def test_shell_variable(self):
        self.commit({"test.py": "import os\nos.environ['SERVICE_URL']"})
        os.environ["SERVICE_URL"] = "x"
        self.assertEqual(["SERVICE_URL"], self.causes(PYTHON, "test.py"))

    def test_single_key_in_dotenv(self):
        script = "env = dict(l.strip().split('=') for l in open('.env'))\nenv['TOKEN']"
        self.commit({"test.py": script, ".gitignore": ".env\n", ".env.example": "PORT=\n"})
        self.write({".env": "PORT=1\nTOKEN=secret-value\nCOLOR=blue\n"})
        code, output = self.onlyhere("--", PYTHON, "test.py")
        self.assertEqual(1, code)
        self.assertIn("1. TOKEN", output)
        self.assertIn("missing from .env.example", output)
        self.assertNotIn("COLOR", output)
        self.assertNotIn("secret-value", output)

    def test_dotenv_that_only_has_to_exist(self):
        self.commit({"test.py": "open('.env')", ".gitignore": ".env\n"})
        self.write({".env": "A=1\n"})
        self.assertEqual([".env"], self.causes(PYTHON, "test.py"))

    def test_folder_next_to_the_repository(self):
        self.commit({"test.py": "open('../shared/config.txt')"})
        self.write({"../shared/config.txt": "x"})
        self.assertEqual(["../shared"], self.causes(PYTHON, "test.py"))

    def test_config_file_above_the_repository(self):
        script = "import pathlib, sys\nsys.exit(not any((p / 'pyproject.toml').exists() for p in pathlib.Path.cwd().parents))"
        self.commit({"test.py": script})
        self.write({"../pyproject.toml": ""})
        self.assertEqual(["../pyproject.toml"], self.causes(PYTHON, "test.py"))

    def test_paths_with_spaces_and_other_letters(self):
        self.commit({"my test.py": needs("lo cal/ż (1).txt")})
        self.write({"lo cal/ż (1).txt": "x"})
        verdict = self.verdict(PYTHON, "my test.py")
        self.assertEqual("git add 'lo cal/'", verdict["causes"][0]["fix"])

    def test_several_causes_among_many_differences(self):
        # The script says nothing, so there is no message to follow and only the search can help.
        self.commit(
            {"test.py": "import os, sys\nsys.exit(not (os.path.exists('f17') and 'MODE' in os.environ))"}
        )
        self.write({f"f{number}": "x" for number in range(40)})
        os.environ.update({f"UNRELATED_{number}": "x" for number in range(20)}, MODE="1")
        verdict = self.verdict(PYTHON, "test.py")
        self.assertEqual({"f17", "MODE"}, {cause["name"] for cause in verdict["causes"]})
        self.assertLess(verdict["runs"], 20)

    def test_source_code_hidden_by_a_rule_for_build_output(self):
        self.commit({"test.py": needs("web/src/lib/utils.ts"), ".gitignore": "lib/\n", "web/src/a.ts": ""})
        self.write({"web/src/lib/utils.ts": "export const a = 1"})
        cause = self.verdict(PYTHON, "test.py")["causes"][0]
        self.assertEqual("web/src/lib/", cause["name"])
        self.assertIn("change lib/ to /lib/ in .gitignore:1", cause["fix"])

    def test_secrets_are_never_suggested_for_git(self):
        self.commit({"test.py": needs("service.key"), ".gitignore": "*.key\n"})
        self.write({"service.key": "x"})
        self.assertIn("do not commit it", self.verdict(PYTHON, "test.py")["causes"][0]["fix"])

    @unittest.skipIf(os.name == "nt", "Windows keeps the real home directory")
    def test_personal_config_in_the_home_directory(self):
        (self.home / ".gitconfig").write_text("[team]\n\tname = blue\n")
        self.commit(
            {"test.py": "import subprocess\nsubprocess.run(['git', 'config', 'team.name'], check=True)"}
        )
        self.assertEqual(["~/.gitconfig"], self.causes(PYTHON, "test.py"))

    def test_hidden_edit(self):
        self.commit({"test.py": "import settings\nassert settings.DEBUG", "settings.py": "DEBUG = False"})
        self.git("update-index", "--skip-worktree", "settings.py")
        self.write({"settings.py": "DEBUG = True"})
        self.assertEqual(["settings.py"], self.causes(PYTHON, "test.py"))

    @unittest.skipIf(os.name == "nt", "Windows has no executable bit")
    def test_executable_bit_that_git_does_not_see(self):
        self.commit({"run.sh": "#!/bin/sh\nexit 0\n"})
        self.git("config", "core.fileMode", "false")
        (self.root / "run.sh").chmod(0o755)
        verdict = self.verdict("./run.sh")
        self.assertEqual("mode", verdict["causes"][0]["kind"])
        self.assertEqual("git update-index --chmod=+x run.sh", verdict["causes"][0]["fix"])

    def test_submodule(self):
        library = self.base / "library"
        library.mkdir()
        self.git("init", "--quiet", cwd=library)
        self.write({"lib.txt": "x"}, root=library)
        self.git("add", "--all", cwd=library)
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
        self.git(*identity, "commit", "--quiet", "-m", "x", cwd=library)
        allow = ("-c", "protocol.file.allow=always")
        self.git(*allow, "submodule", "--quiet", "add", str(library), "deps/library")
        self.commit({"test.py": needs("deps/library/lib.txt")})
        self.assertEqual(["deps/library"], self.causes(PYTHON, "test.py"))

    def test_command_in_a_subdirectory(self):
        self.commit({"app/test.py": needs("local.cfg"), "README": ""})
        self.write({"app/local.cfg": "x"})
        self.root = self.root / "app"
        self.assertEqual(["app/local.cfg"], self.causes(PYTHON, "test.py"))


class Repositories(ProjectTest):
    """Unusual ways to have a repository."""

    SCRIPT = "import os, sys\nsys.exit(not (os.path.exists('new.txt') and os.path.exists('local.cfg')))"

    def check(self, root: Path) -> None:
        self.root = root
        self.write({"local.cfg": ""})
        self.assertEqual(["local.cfg"], self.causes(PYTHON, "test.py"))

    def test_linked_worktree(self):
        self.commit({"old.txt": ""})
        self.git("worktree", "add", "--quiet", "-b", "feature", "../feature")
        self.root = self.root.parent / "feature"
        self.commit({"new.txt": "", "test.py": self.SCRIPT})
        self.check(self.root)

    def test_commit_that_is_on_no_branch(self):
        self.commit({"old.txt": ""})
        self.git("checkout", "--quiet", "--detach")
        self.commit({"new.txt": "", "test.py": self.SCRIPT})
        self.check(self.root)

    def test_shallow_clone(self):
        self.commit({"old.txt": ""})
        self.commit({"new.txt": "", "test.py": self.SCRIPT})
        self.git("clone", "--quiet", "--depth", "1", self.root.as_uri(), "../shallow")
        self.check(self.root.parent / "shallow")

    @NEEDS_SYMLINKS
    def test_reached_through_a_symlink(self):
        self.commit(
            {"new.txt": "", "test.py": "import os\nassert os.getcwd() == os.environ['PWD']\n" + self.SCRIPT}
        )
        link = self.base / "link"
        link.symlink_to(self.root)
        self.check(link)


class Dependencies(ProjectTest):
    def test_editable_install_leads_to_the_clone(self):
        # pip install -e adds the original folder to sys.path, no matter where the code runs.
        original = str(self.root / "src")
        self.commit(
            {
                "pyproject.toml": "",
                "src/shop/__init__.py": "",
                "test.py": f"import sys\nsys.path.append({original!r})\nimport shop.prices",
                ".gitignore": ".venv\n",
            }
        )
        site = ".venv/lib/python3.9/site-packages/"
        self.write({"src/shop/prices.py": "", site + "shop.pth": original + "\n"})
        self.assertEqual(["src/shop/prices.py"], self.causes(PYTHON, "test.py"))

    def test_paths_into_the_repository_lead_to_the_clone(self):
        script = "import os, sys\nfirst = os.environ['PATH'].split(os.pathsep)[0]\n"
        self.commit({"test.py": script + "sys.exit(not os.path.samefile(first, 'tools'))", "tools/a": ""})
        path = str(self.root / "tools") + os.pathsep + os.environ["PATH"]
        with mock.patch.dict(os.environ, PATH=path):
            self.assertEqual("works-everywhere", self.verdict(PYTHON, "test.py")["outcome"])

    def test_installed_packages_are_not_blamed(self):
        self.commit({"test.py": needs("node_modules/left-pad/index.js"), ".gitignore": "node_modules\n"})
        self.write({"node_modules/left-pad/index.js": "", "package.json": "{}"})
        self.commit()
        self.assertEqual("works-everywhere", self.verdict(PYTHON, "test.py")["outcome"])
        self.assertEqual("unclear", self.verdict(PYTHON, "test.py", options=("--deps", "none"))["outcome"])

    @NEEDS_SYMLINKS
    def test_workspace_links_point_into_the_clone(self):
        script = "import sys\nsys.exit('new' not in open('node_modules/@acme/ui/index.js').read())"
        self.commit({"test.py": script, ".gitignore": "node_modules\n", "packages/ui/index.js": "old"})
        (self.root / "node_modules/@acme").mkdir(parents=True)
        (self.root / "node_modules/@acme/ui").symlink_to("../../packages/ui")
        self.write({"packages/ui/index.js": "new"})
        self.assertEqual(["your uncommitted changes"], self.causes(PYTHON, "test.py"))

    def test_copied_dependencies(self):
        script = "import os, sys\nsys.exit(os.path.islink('node_modules/a'))"
        self.commit({"test.py": script, ".gitignore": "node_modules\n"})
        self.write({"node_modules/a/index.js": ""})
        verdict = self.verdict(PYTHON, "test.py", options=("--deps", "copy"))
        self.assertEqual("works-everywhere", verdict["outcome"])


class PackagesThatMustNotBeLinks(ProjectTest):
    """Some tools only accept packages that really are inside the project."""

    def project(self, complaint: str) -> None:
        script = "import os, sys\n"
        script += "if not os.path.realpath('node_modules/a').startswith(os.path.realpath('.') + os.sep):\n"
        script += f"    sys.exit({complaint!r})\n" + needs("local.cfg")
        self.commit({"test.py": script, ".gitignore": "node_modules\n"})
        self.write({"node_modules/a/index.js": "", "local.cfg": ""})

    @NEEDS_SYMLINKS
    def test_known_complaint_switches_to_copies_at_once(self):
        self.project("Note: files outside of the workspace root are not compiled.")
        verdict = self.verdict(PYTHON, "test.py")
        self.assertEqual(["local.cfg"], [cause["name"] for cause in verdict["causes"]])
        self.assertEqual(4, verdict["runs"])  # here, links, copies, copies + local.cfg

    @NEEDS_SYMLINKS
    def test_unknown_complaint_switches_when_nothing_else_helps(self):
        self.project("Error: that is odd")
        self.assertEqual(["local.cfg"], self.causes(PYTHON, "test.py"))

    @NEEDS_SYMLINKS
    def test_links_on_request(self):
        self.project("Error: that is odd")
        code, output = self.onlyhere("--deps", "link", "--", PYTHON, "test.py")
        self.assertEqual(2, code)
        self.assertIn("--deps copy", " ".join(output.split()))


class Safety(ProjectTest):
    def snapshot(self) -> dict[str, bytes]:
        return {
            str(path.relative_to(self.root)): path.read_bytes()
            for path in sorted(self.root.rglob("*"))
            if path.is_file() and not path.is_symlink()
        }

    def test_the_repository_is_never_changed(self):
        self.commit({"test.py": needs("a.cfg", "data/b.cfg"), "lib.py": "", ".gitignore": "data/\n.env\n"})
        self.write({"a.cfg": "x", "data/b.cfg": "x", ".env": "A=1\n", "lib.py": "changed"})
        before = self.snapshot()
        self.assertEqual({"a.cfg", "data/"}, set(self.causes(PYTHON, "test.py")))
        self.assertEqual(before, self.snapshot())

    def test_nothing_is_left_behind(self):
        self.commit({"test.py": needs("a.cfg")})
        self.write({"a.cfg": "x"})
        self.verdict(PYTHON, "test.py")
        self.assertEqual([], os.listdir(self.temp))

    @unittest.skipIf(os.name == "nt", "uses a POSIX signal")
    def test_background_processes_are_stopped(self):
        script = (
            "import subprocess, sys\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            f"open({str(self.base / 'pids')!r}, 'a').write(f'{{child.pid}}\\n')\n"
        )
        self.commit({"test.py": script})
        self.assertEqual("works-everywhere", self.verdict(PYTHON, "test.py")["outcome"])
        here, in_clone = map(int, (self.base / "pids").read_text().split())
        os.kill(here, 9)  # started in the real repository, so it is not ours to stop
        with self.assertRaises(ProcessLookupError):
            os.kill(in_clone, 0)

    @unittest.skipIf(os.name == "nt", "uses POSIX signals")
    def test_interrupting_cleans_up(self):
        marker = self.base / "pids"
        script = f"import os, time\nopen({str(marker)!r}, 'a').write(f'{{os.getpid()}}\\n')\n"
        self.commit({"test.py": script + "if 'ONLYHERE_HERE' not in os.environ: time.sleep(60)"})
        os.environ["ONLYHERE_HERE"] = "1"
        for number, expected in ((signal.SIGINT, 130), (signal.SIGTERM, 143)):
            with self.subTest(number):
                marker.write_text("")
                process = subprocess.Popen(
                    [PYTHON, "-m", "onlyhere", "--", PYTHON, "test.py"],
                    cwd=self.root,
                    env={**os.environ, "PYTHONPATH": str(Path(onlyhere.__file__).parent.parent)},
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
                )
                deadline = time.monotonic() + 20
                while len(marker.read_text().split()) < 2 and time.monotonic() < deadline:
                    time.sleep(0.05)
                process.send_signal(number)
                self.assertEqual(expected, process.wait(timeout=20))
                self.assertEqual([], os.listdir(self.temp))
                with self.assertRaises(ProcessLookupError):
                    os.kill(int(marker.read_text().split()[1]), 0)

    def test_keep_leaves_the_clone(self):
        self.commit({"test.py": ""})
        verdict = self.verdict(PYTHON, "test.py", options=("--keep",))
        self.assertTrue(os.path.isfile(os.path.join(verdict["clone"], "test.py")))

    def test_read_only_files_can_be_cleaned_up(self):
        script = "import os\nos.makedirs('cache')\nopen('cache/a', 'w').close()\nos.chmod('cache/a', 0o400)\nos.chmod('cache', 0o500)"
        self.commit(
            {
                "test.py": f"import os\nif not os.path.exists('here'):\n    {script.replace(chr(10), chr(10) + '    ')}"
            }
        )
        self.write({"here": ""})
        self.verdict(PYTHON, "test.py")
        self.assertEqual([], os.listdir(self.temp))

    def test_links_are_removed_but_not_followed(self):
        self.commit({"test.py": needs("node_modules/a/index.js", "x.cfg"), ".gitignore": "node_modules\n"})
        self.write({"node_modules/a/index.js": "keep me", "x.cfg": ""})
        self.assertEqual(["x.cfg"], self.causes(PYTHON, "test.py"))
        self.assertEqual("keep me", (self.root / "node_modules/a/index.js").read_text())

    def test_no_onlyhere_inside_onlyhere(self):
        self.commit({"a.txt": ""})
        os.environ["ONLYHERE"] = "1"
        code, output = self.onlyhere("--", PYTHON, "-c", "")
        self.assertEqual(2, code)
        self.assertIn("already running inside onlyhere", output)

    def test_git_hook_variables_do_not_leak_into_the_clone(self):
        self.commit(
            {"test.py": "import subprocess\nprint(subprocess.check_output(['git', 'status', '--short']))"}
        )
        os.environ["GIT_DIR"] = str(self.root / ".git")
        os.environ["GIT_INDEX_FILE"] = str(self.root / ".git" / "index")
        self.assertEqual("works-everywhere", self.verdict(PYTHON, "test.py")["outcome"])
