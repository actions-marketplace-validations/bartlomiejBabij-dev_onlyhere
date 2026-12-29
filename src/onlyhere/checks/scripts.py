"""exec-bit, crlf-script and mac-only-shell: scripts that other machines refuse to run."""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Iterator
from typing import NamedTuple

from .. import ci, docker
from ..declared import line_of, read_json
from ..git import REGULAR, Repo, command
from ..ignores import is_fine
from ..model import PROBLEM, WARNING, Check, Finding, is_foreign

_SHELL_FILES = (
    "*.sh",
    "*.bash",
    "*.zsh",
    "*.ksh",
    "Makefile",
    "GNUmakefile",
    "makefile",
    "*.mk",
    "Justfile",
    "justfile",
)

# A program at the start of a command: after a separator, or after a word that runs another command.
_PROGRAM = re.compile(
    r"(?:^|[;&|(!`]|\b(?:then|do|else|exec|sudo|time|xargs|nohup|command|npx --|cross-env)\s)\s*"
    r"(?:[A-Za-z_]\w*=(?:\"[^\"]*\"|'[^']*'|[^\s\"'`();&|]*)\s+)*[@-]?(?P<program>(?:\.{1,2}/)?[\w.@-]+(?:/[\w.@-]+)+)(?=[\s;&|)`]|$)",
    re.MULTILINE,
)


class _Usage(NamedTuple):
    path: str
    line: int
    program: str
    target: str  # the tracked file it runs


def exec_bit(repo: Repo) -> Iterator[Finding]:
    reported: dict[str, _Usage] = {}
    for usage in [*_from_workflows(repo), *_from_package_json(repo), *_from_shell(repo), *_from_docker(repo)]:
        if usage.target in reported or is_foreign(usage.path) or is_foreign(usage.target):
            continue
        if not is_fine(repo, "exec-bit", usage.path, usage.line) and not is_fine(
            repo, "exec-bit", usage.target
        ):
            reported[usage.target] = usage
    for target, usage in reported.items():
        yield Finding(
            "exec-bit",
            PROBLEM,
            f"{target} is run as a program, but git stores it as not executable",
            usage.path,
            usage.line,
            elsewhere=f"{usage.program}: Permission denied",
            fix=command("update-index", "--chmod=+x", target),
        )


def _not_executable(repo: Repo, program: str, directories: list[str]) -> str | None:
    """The script that `program` means, if git would check it out without the executable bit."""
    for directory in directories:
        target = posixpath.normpath(posixpath.join(directory, program))
        entry = repo.tracked.get(target)
        if entry:
            is_script = entry.mode == REGULAR and (
                target.endswith(".sh") or repo.read(target).startswith("#!")
            )
            return target if is_script else None
    return None


def _made_executable(text: str, name: str) -> bool:
    """Whether the same file runs chmod on the script, by name or on a whole directory."""
    return any(
        posixpath.basename(name) in line or re.search(r"-R|\*|\$|find |\{\}|/\s*($|&&|;)", line)
        for line in text.splitlines()
        if "chmod" in line
    )


def _programs(text: str) -> Iterator[tuple[int, str]]:
    for match in _PROGRAM.finditer(text):
        yield text.count("\n", 0, match.start("program")), match["program"]


def _from_workflows(repo: Repo) -> Iterator[_Usage]:
    for step in ci.steps(repo):
        if not step.run:
            continue
        for offset, program in _programs(step.run):
            target = _not_executable(repo, program, [step.directory, ""])
            if target and not _made_executable(repo.read(step.path), target):
                yield _Usage(step.path, step.run.line + offset, program, target)


def _from_package_json(repo: Repo) -> Iterator[_Usage]:
    for path in repo.named("package.json"):
        source = repo.read(path)
        scripts = read_json(source).get("scripts")
        for name, script in scripts.items() if isinstance(scripts, dict) else ():
            for _, program in _programs(script) if isinstance(script, str) else ():
                target = _not_executable(repo, program, [posixpath.dirname(path)])
                if target and not _made_executable(source, target):
                    yield _Usage(path, line_of(source, "scripts", name), program, target)


def _from_shell(repo: Repo) -> Iterator[_Usage]:
    for path, line, text in repo.grep(
        r"(^|[[:space:];&|(@])\.{0,2}/?[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+", *_SHELL_FILES
    ):
        if text.lstrip().startswith("#"):
            continue
        for _, program in _programs(text.strip()):
            target = _not_executable(
                repo, program, [posixpath.dirname(path)] if program.startswith(".") else [""]
            )
            if target and not _made_executable(repo.read(path), target):
                yield _Usage(path, line, program, target)


def _from_docker(repo: Repo) -> Iterator[_Usage]:
    for path in docker.dockerfiles(repo):
        source = repo.read(path)
        copied: dict[str, str] = {}
        for name, text, line in docker.instructions(source):
            if name == "FROM":
                copied = {}
            elif name in ("COPY", "ADD") and "--chmod" not in text and "--from" not in text:
                words = [word for word in re.sub(r'[\[\]",]', " ", text).split() if not word.startswith("--")]
                for word in words[:-1]:
                    copied[posixpath.basename(word)] = word
                    copied[posixpath.basename(words[-1])] = word
            elif name in ("ENTRYPOINT", "CMD"):
                program = _first_word(text)
                written = copied.get(posixpath.basename(program)) if "/" in program else None
                if (
                    written
                    and not _made_executable(source, program)
                    and not _made_executable(source, written)
                ):
                    target = _not_executable(repo, written, [posixpath.dirname(path), ""])
                    if target:
                        yield _Usage(path, line, program, target)


def _first_word(text: str) -> str:
    try:
        words = json.loads(text)
    except ValueError:
        words = text.split()
    return str(words[0]) if isinstance(words, list) and words else ""


def crlf_script(repo: Repo) -> Iterator[Finding]:
    listing = repo.git(
        "ls-files", "--eol", "-z", "--", *_SHELL_FILES, "*Dockerfile*", "gradlew", "mvnw", ".husky/*", "bin/*"
    )
    for record in listing.split("\0"):
        match = re.match(r"i/(\S*)\s+w/(\S*)\s+attr/(.*?)\s*\t(.*)", record, re.DOTALL)
        if not match or is_foreign(match[4]):
            continue
        in_git, on_disk, _, path = match.groups()
        source = repo.read(path)
        if path.endswith((".bat", ".cmd", ".ps1")) or not (source.startswith("#!") or path.endswith(".sh")):
            continue
        program = (
            source[2:].split("\n")[0].split("\r")[0].split(" ")[0] if source.startswith("#!") else "bash"
        )
        if in_git in ("crlf", "mixed"):
            yield Finding(
                "crlf-script",
                PROBLEM,
                f"{path} has Windows line endings in git",
                path,
                1,
                elsewhere=f"{program}^M: bad interpreter: No such file or directory",
                fix="add *.sh text eol=lf to .gitattributes, then: git add --renormalize .",
            )
        elif on_disk in ("crlf", "mixed") and docker.dockerfiles(repo):
            yield Finding(
                "crlf-script",
                WARNING,
                f"{path} has Windows line endings on this machine",
                path,
                1,
                elsewhere=f"copied into a container: exec {posixpath.basename(path)}: no such file or directory",
                fix="add *.sh text eol=lf to .gitattributes, then check the file out again",
            )


_MAC_ONLY = (
    (
        r"\bsed\s+(-[A-Za-z]+\s+)*-i\s+(''|\"\")",
        "sed -i ''",
        "sed: can't read s/…: No such file or directory",
        "sed -i.bak works in both",
    ),
    (
        r"\bdate\s+(-[ju]+\s+)*-v\s*[+-]?\d",
        "date -v",
        "date: invalid option -- 'v'",
        "date -d on Linux, or compute it in a script",
    ),
    (
        r"\bstat\s+(-[A-Za-z]+\s+)*-f\s*['\"]?%",
        "stat -f",
        "stat: cannot read file system information for '%…'",
        "stat -c on Linux",
    ),
    (r"\bbase64\s+-D\b", "base64 -D", "base64: invalid option -- 'D'", "base64 --decode works in both"),
    (r"(^|[\s|;&(])md5\s+-q\b", "md5 -q", "md5: command not found", "openssl md5 or md5sum"),
    (
        r"(^|[|;&(]\s*)(pbcopy|pbpaste)\b",
        "pbcopy",
        "pbcopy: command not found",
        "make the clipboard step optional",
    ),
    (r"\breadlink\s+-f\b.*\bgreadlink\b", "greadlink", "greadlink: command not found", "readlink -f"),
    (
        r"(^|[\s|;&(])(gsed|gdate|gtar|greadlink|gfind|gxargs)\s",
        "the g… tools from Homebrew",
        "gsed: command not found",
        "look for the plain name first",
    ),
)
_KNOWS_PLATFORMS = re.compile(r"uname|darwin|OSTYPE|macos|osx|\bbrew\b|command -v|which ", re.IGNORECASE)


def mac_only_shell(repo: Repo) -> Iterator[Finding]:
    grep = "|".join(
        [
            r"sed .*-i +(''|\"\")",
            r"date .*-v",
            r"stat .*-f",
            r"base64 -D",
            r"md5 -q",
            r"pbcopy|pbpaste",
            r"(^|[^A-Za-z0-9_])g(sed|date|tar|readlink|find|xargs) ",
        ]
    )
    seen = set()
    for path, line, text in repo.grep(grep, *_SHELL_FILES, "package.json", ".husky/*", ".github/workflows/*"):
        if text.lstrip().startswith("#") or is_foreign(path) or _KNOWS_PLATFORMS.search(repo.read(path)):
            continue
        for pattern, name, error, instead in _MAC_ONLY:
            if (path, name) not in seen and re.search(pattern, text.replace('\\"', '"')):
                seen.add((path, name))
                yield Finding(
                    "mac-only-shell",
                    WARNING,
                    f"{path}:{line} uses {name}, which only works on macOS",
                    path,
                    line,
                    elsewhere=error,
                    fix=instead,
                )


CHECKS = (
    Check(
        id="exec-bit",
        summary="A script is run as ./script, but git stores it without the executable bit",
        symptoms=(
            "/bin/sh: ./scripts/build.sh: Permission denied",
            'exec: "/entrypoint.sh": permission denied: unknown',
        ),
        why="You ran chmod +x once, on this machine. On Windows, or with core.fileMode off, git never notices, "
        "so everybody else gets a file that cannot be executed.",
        fix="git update-index --chmod=+x path/to/script, then commit.",
        run=exec_bit,
    ),
    Check(
        id="crlf-script",
        summary="A shell script has Windows line endings",
        symptoms=(
            "/bin/bash^M: bad interpreter: No such file or directory",
            "exec /entrypoint.sh: no such file or directory",
            "$'\\r': command not found",
        ),
        why="Windows tools do not mind the extra carriage return. Linux reads it as part of the program name.",
        fix="Add *.sh text eol=lf to .gitattributes and run git add --renormalize .",
        run=crlf_script,
    ),
    Check(
        id="mac-only-shell",
        summary="A script uses options that only the macOS versions of sed, date or stat know",
        symptoms=(
            "sed: can't read s/foo/bar/: No such file or directory",
            "date: invalid option -- 'v'",
        ),
        why="macOS ships the BSD tools, Linux the GNU ones. They share names, but not all options.",
        fix="Use a form that both understand, such as sed -i.bak, or check uname first.",
        run=mac_only_shell,
    ),
)
