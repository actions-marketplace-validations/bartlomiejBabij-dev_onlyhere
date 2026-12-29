"""hidden-edits, path-collision and docker-context: what git and Docker do not tell you."""

from __future__ import annotations

import posixpath
import re
import unicodedata
from collections.abc import Iterator

from .. import docker
from ..git import Repo, command
from ..model import PROBLEM, WARNING, Check, Finding, is_foreign

_WINDOWS_CANNOT = re.compile(
    r'[<>:"|?*\\\x00-\x1f]|[ .]$|^(con|prn|aux|nul|com\d|lpt\d)(\..*)?$', re.IGNORECASE
)


def hidden_edits(repo: Repo) -> Iterator[Finding]:
    for path, flag in repo.hidden_edits.items():
        yield Finding(
            "hidden-edits",
            PROBLEM,
            f"{path} is changed here, but git was told not to look",
            path,
            elsewhere="the version in git, without your change. git status does not show it",
            fix=f"{command('update-index', f'--no-{flag}', path)}, then commit the change or undo it",
        )


def path_collision(repo: Repo) -> Iterator[Finding]:
    seen: dict[str, str] = {}
    for path in [*sorted(repo.tracked_dirs), *repo.tracked]:
        key = unicodedata.normalize("NFC", path).lower()
        other = seen.setdefault(key, path)
        parent = posixpath.dirname(path)
        if other != path and seen.get(unicodedata.normalize("NFC", parent).lower(), parent) == parent:
            yield Finding(
                "path-collision",
                PROBLEM,
                f"{other} and {path} are the same path on macOS and Windows",
                path if path in repo.tracked else "",
                elsewhere="only one of them exists after a clone, and git status is never clean",
                fix=f"rename one of them: {command('mv', path)} <new name>",
            )
    bad = [path for path in repo.tracked if any(_WINDOWS_CANNOT.search(part) for part in path.split("/"))]
    if bad:
        yield Finding(
            "path-collision",
            WARNING,
            f"Windows cannot create {bad[0]}" + (f" and {len(bad) - 1} more" if len(bad) > 1 else ""),
            bad[0],
            elsewhere=f"error: invalid path '{bad[0]}', and the clone stops",
            fix="rename it without special characters, reserved names or a dot at the end",
        )


def docker_context(repo: Repo) -> Iterator[Finding]:
    for path in docker.dockerfiles(repo):
        directory = posixpath.dirname(path)
        if is_foreign(path):
            continue
        for name, text, line in docker.instructions(repo.read(path)):
            words = [word for word in re.sub(r'[\[\]",]', " ", text).split() if not word.startswith("--")]
            if name not in ("COPY", "ADD") or "--from" in text or not words or words[0] not in (".", "./"):
                continue
            # Without the build command there is no telling which one is the context.
            contexts = [context for context in dict.fromkeys((directory, "")) if _installed(repo, context)]
            if contexts and not any(
                _ignores(repo, path, context) for context in dict.fromkeys((directory, ""))
            ):
                installed = _installed(repo, contexts[0])
                yield Finding(
                    "docker-context",
                    WARNING,
                    f"{path}:{line} copies {installed} from your machine into the image",
                    path,
                    line,
                    elsewhere="invalid ELF header: packages built for your system, not for the one in the container",
                    fix=f"add {posixpath.basename(installed)} and .env to {posixpath.join(contexts[0], '.dockerignore')}",
                )
            break


def _installed(repo: Repo, context: str) -> str:
    """The folder that would end up in the image by accident, or ""."""
    for manifests, folder in (
        (("package.json",), "node_modules"),
        (("pyproject.toml", "requirements.txt"), ".venv"),
    ):
        full = posixpath.join(context, folder)
        used = any(posixpath.join(context, manifest) in repo.tracked for manifest in manifests)
        if used and (folder == "node_modules" or (repo.root / full).is_dir()):
            return full
    return ""


def _ignores(repo: Repo, dockerfile: str, context: str) -> bool:
    for name in (dockerfile + ".dockerignore", posixpath.join(context, ".dockerignore")):
        rules = [line.strip() for line in repo.read(name).splitlines()]
        if any(
            re.search(r"node_modules|venv|^\*+$|^\*\*?/\*$", rule)
            for rule in rules
            if not rule.startswith(("#", "!"))
        ):
            return True
    return False


CHECKS = (
    Check(
        id="hidden-edits",
        summary="A file is changed on your machine, but git was told to ignore the change",
        symptoms=("(nothing at all: git status is clean, and still it behaves differently elsewhere)",),
        why="git update-index --skip-worktree and --assume-unchanged are popular for local tweaks to a config "
        "file. Months later nobody remembers, and git status stays silent.",
        fix="List them with git ls-files -v | grep '^[Sh]'. Undo with git update-index --no-skip-worktree <file>.",
        run=hidden_edits,
    ),
    Check(
        id="path-collision",
        summary="Two paths differ only in upper and lower case, or Windows cannot create a file name",
        symptoms=(
            "warning: the following paths have collided",
            "error: invalid path 'docs/what?.md'",
        ),
        why="On Linux, README.md and Readme.md are two files. macOS and Windows keep only one of them.",
        fix="Rename one of the files.",
        run=path_collision,
    ),
    Check(
        id="docker-context",
        summary="COPY . . takes node_modules or .venv from your machine into the image",
        symptoms=(
            "Error: /app/node_modules/bcrypt/lib/binding/napi-v3/bcrypt_lib.node: invalid ELF header",
            'Error: Cannot find module "@rollup/rollup-linux-x64-gnu"',
        ),
        why="Packages with native code are built for the system they were installed on. The image works or "
        "breaks depending on whose laptop built it.",
        fix="Add node_modules, .venv and .env to .dockerignore.",
        run=docker_context,
    ),
)
