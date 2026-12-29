"""home-path and outside-repo: code that points to somewhere on this machine."""

from __future__ import annotations

import getpass
import json
import os
import posixpath
import re
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

from .. import tomlite
from ..declared import line_of, read_json
from ..docker import is_dockerfile
from ..git import SYMLINK, Repo
from ..ignores import is_fine
from ..model import PROBLEM, WARNING, Check, Finding, Row, is_foreign, is_test
from ..sandbox import relative_to

_HOME = re.compile(
    r"(?<![\w.:/~@}$-])(?P<path>(?P<root>/Users/|/home/|[A-Za-z]:(?:\\{1,2}|/)Users(?:\\{1,2}|/))"
    r"(?P<name>[A-Za-z0-9._-]+)(?P<rest>(?:[\\/]+[\w.@+-]+)*))"
)
# Accounts that come with a CI service or a container image. Everyone who uses it has that home directory.
_SHARED = re.compile(
    r"runner|runneradmin|circleci|travis|jenkins|gitlab-runner|vsts|containeradministrator"
    r"|vscode|codespace|gitpod|coder|node|jovyan",
    re.IGNORECASE,
)
_NOBODY = re.compile(
    r"(your|my|some)?[-_.]?(user|users|username|name|me|you|yourname|yourusername|youruser|myuser|someone|somebody|home)"
    r"|foo|bar|baz|test|testuser|tester|alice|bob|carol|john|jane|johndoe|janedoe|jdoe|doe|joe|dev|developer|admin"
    r"|public|shared|default|guest|app|appuser|ubuntu|debian|centos|fedora|ec2-user|vagrant|pi"
    r"|linuxbrew|builder|build|deploy|deployer|git|www|web|docker|container|steam|deck|postgres|sandbox|nonroot"
    rf"|x+|example|vmagent|site|wwwroot|{_SHARED.pattern}",
    re.IGNORECASE,
)
# A web page can live at /home/about, so /home/x/ only counts with something that looks like a file.
_FILE_LIKE = re.compile(
    r"[\\/](\.\w|projects?|code|work|workspace|dev|src|repos?|git|github|documents|desktop|downloads|go|bin"
    r"|miniconda3?|anaconda3?|venvs?|data|datasets)([\\/]|$)|[\\/][\w.-]+\.\w{1,5}$",
    re.IGNORECASE,
)
_NOT_CODE = (
    ".1", ".5", ".7", ".8",
    ".md", ".mdx", ".markdown", ".rst", ".txt", ".adoc", ".html", ".svg", ".po", ".pot", ".csv", ".tsv", ".ipynb",
    ".lock", ".snap", ".map", ".log", ".out", ".patch", ".diff", ".min.js", ".xml", ".cast", ".golden",
)  # fmt: skip
_SERVER_FILES = re.compile(
    r"(^|/)(\.devcontainer|\.github|ansible|k8s|kubernetes|helm|deploy\w*|docker)/|\.(service|conf|tf|ya?ml)$"
)
_CONTAINER_ROOTS = {
    "/app",
    "/src",
    "/code",
    "/repo",
    "/workspace",
    "/workspaces",
    "/work",
    "/usr/src/app",
    "/project",
}


class _Place(NamedTuple):
    path: str
    line: int
    found: str
    mine: bool


def home_path(repo: Repo) -> Iterator[Finding]:
    home, me = os.path.expanduser("~"), _user_name()
    on_ci = bool(os.environ.get("CI"))  # which is nobody's machine
    grep = r"(/Users/|/home/|:[\\/]+Users[\\/]+)[A-Za-z0-9._-]+"
    seen: dict[str, list[_Place]] = {}
    for path, line, text in repo.grep(grep):
        if path.lower().endswith(_NOT_CODE) or len(text) > 1000:
            continue
        for match in _HOME.finditer(text):
            name = match["name"].rstrip(".")
            mine = name == me or match["path"].startswith(home + "/")
            mine = mine and not on_ci and not _SHARED.fullmatch(name)
            if not mine and (
                _NOBODY.fullmatch(name)
                or is_foreign(path)
                or is_test(path)
                or not match["rest"]
                or re.match(r"\s*(#|//|\*|--|/\*|<!--|;|%|\"\"\")", text)
                or (match["root"] == "/home/" and not _FILE_LIKE.search(match["rest"]))
                or (match["root"] == "/home/" and (is_dockerfile(path) or _SERVER_FILES.search(path)))
                or name.lower() in repo.root.name.lower()  # a server runs the project as its own user
            ):
                continue
            if not is_fine(repo, "home-path", path, line):
                seen.setdefault(name, []).append(_Place(path, line, match["path"], mine))
            break
    for places in seen.values():
        yield _in_code(
            places,
            f"a path to {'your' if places[0].mine else 'a'} home directory",
            "build the path from the repository or from the home directory of whoever runs it",
        )
    if not on_ci:
        yield from _repo_path(repo, home)


def _in_code(places: list[_Place], what: str, fix: str) -> Finding:
    first, count = places[0], len(places)
    rows = [Row(f"{place.path}:{place.line}", place.found) for place in places]
    return Finding(
        "home-path",
        PROBLEM if first.mine else WARNING,
        f"{count} places contain {what}" if count > 1 else f"{first.path}:{first.line} contains {what}",
        first.path,
        first.line,
        elsewhere=f"No such file or directory: {first.found}",
        fix=fix,
        rows=[] if count == 1 else rows if count < 7 else [*rows[:5], Row(f"and {count - 5} more", "")],
    )


def _repo_path(repo: Repo, home: str) -> Iterator[Finding]:
    """The folder this repository is in, written into the repository."""
    root = str(repo.root)
    if root in _CONTAINER_ROOTS or root.startswith(home + os.sep) or len(Path(root).parts) < 3:
        return
    places = [
        _Place(path, line, root, mine=True)
        for path, line, text in repo.grep(root, flags=("-F",))
        if not path.lower().endswith(_NOT_CODE)
        and re.search(re.escape(root) + r"(?![\w.-])", text)
        and not is_fine(repo, "home-path", path, line)
    ]
    if places:
        yield _in_code(places, "the folder this repository is in", "use a path relative to the repository")


def _user_name() -> str:
    try:
        return getpass.getuser()
    except (KeyError, OSError, ImportError):
        return ""


def outside_repo(repo: Repo) -> Iterator[Finding]:
    for path, line, written, what in [
        *_npm(repo),
        *_go(repo),
        *_toml(repo),
        *_requirements(repo),
        *_ruby(repo),
        *_php(repo),
    ]:
        clean = re.sub(r"^(file|link|portal|path):(//)?", "", written)
        absolute = clean.startswith(("/", "~")) or re.match(r"[A-Za-z]:[\\/]", clean)
        target = posixpath.normpath(posixpath.join(posixpath.dirname(path), clean.replace("\\", "/")))
        if is_foreign(path) or not (absolute or target.startswith("..")):
            continue
        yield Finding(
            "outside-repo",
            PROBLEM,
            f"{what} comes from {written}, which is outside this repository",
            path,
            line,
            elsewhere=f"a clone does not have {written}",
            fix="publish it, move it into this repository or add it as a submodule",
        )
    yield from _symlinks(repo)
    yield from _linked_packages(repo)


def _npm(repo: Repo) -> Iterator[tuple[str, int, str, str]]:
    for path in repo.named("package.json"):
        data = read_json(repo.read(path))
        for section in ("dependencies", "devDependencies", "optionalDependencies", "resolutions"):
            wanted = data.get(section)
            for name, version in wanted.items() if isinstance(wanted, dict) else ():
                if isinstance(version, str) and re.match(r"(file|link|portal):|\.\.?/|/|~/", version):
                    yield path, line_of(repo.read(path), section, name), version, name


def _go(repo: Repo) -> Iterator[tuple[str, int, str, str]]:
    for path in repo.named("go.mod"):
        for number, line in enumerate(repo.read(path).splitlines(), 1):
            match = re.search(r"^\s*(?:replace\s+)?(\S+)(?:\s+v\S+)?\s+=>\s+((?:\.\.?|/|[A-Za-z]:)\S*)", line)
            if match:
                yield path, number, match[2], match[1]


def _toml(repo: Repo) -> Iterator[tuple[str, int, str, str]]:
    for path in repo.named("Cargo.toml", "pyproject.toml", "Pipfile"):
        for entry in tomlite.entries(repo.read(path)):
            if not re.search(r"dependencies|sources|patch|packages|replace", entry.table):
                continue
            target = entry.field("path")
            if not target and entry.key == "path" and re.search(r"dependencies\.|sources\.", entry.table):
                target = entry.string
            if target:
                yield (
                    path,
                    entry.line,
                    target,
                    entry.table.split(".")[-1] if entry.key == "path" else entry.key,
                )


def _requirements(repo: Repo) -> Iterator[tuple[str, int, str, str]]:
    for path in repo.files:
        if re.fullmatch(r"(.*[-_.])?requirements([-_.].*)?\.(txt|in)|.*/requirements/[^/]+\.txt", path):
            for number, line in enumerate(repo.read(path).splitlines(), 1):
                match = re.match(
                    r"\s*(?:-e\s+|--editable[ =])?(?:[\w.-]+\s*@\s*)?((?:file://)?(?:\.\./|/|~/)[^\s#;]*)",
                    line,
                )
                if match:
                    name = posixpath.basename(match[1].rstrip("/")) or match[1]
                    yield path, number, match[1], name


def _ruby(repo: Repo) -> Iterator[tuple[str, int, str, str]]:
    for path in repo.named("Gemfile"):
        for number, line in enumerate(repo.read(path).splitlines(), 1):
            match = re.match(
                r"""\s*gem\s+["']([^"']+)["'].*\bpath(?::|\s*=>)\s*["']([^"']+)["'](?!.*\bif\b)""", line
            )
            if match:
                yield path, number, match[2], match[1]


def _php(repo: Repo) -> Iterator[tuple[str, int, str, str]]:
    for path in repo.named("composer.json"):
        sources = read_json(repo.read(path)).get("repositories")
        for source in (sources.values() if isinstance(sources, dict) else sources) or ():
            if (
                isinstance(source, dict)
                and source.get("type") == "path"
                and isinstance(source.get("url"), str)
            ):
                yield (
                    path,
                    line_of(repo.read(path), "repositories", "url"),
                    source["url"],
                    "a Composer repository",
                )


def _symlinks(repo: Repo) -> Iterator[Finding]:
    for path, entry in repo.tracked.items():
        if entry.mode != SYMLINK or is_foreign(path) or is_test(path):
            continue
        target = repo.git("cat-file", "blob", entry.sha)
        absolute = target.startswith("/") or re.match(r"[A-Za-z]:", target)
        if absolute or posixpath.normpath(posixpath.join(posixpath.dirname(path), target)).startswith(".."):
            yield Finding(
                "outside-repo",
                PROBLEM,
                f"{path} is a symlink to {target}, which is outside this repository",
                path,
                elsewhere=f"a broken link: a clone does not have {target}",
                fix="commit the file itself, or link to something inside the repository",
            )


def _linked_packages(repo: Repo) -> Iterator[Finding]:
    """Leftovers of npm link and pip install -e, which nobody remembers after a week."""
    for manifest in repo.named("package.json"):
        directory = posixpath.dirname(manifest)
        modules = repo.root / directory / "node_modules"
        for name in _package_names(modules):
            if not (modules / name).is_symlink():
                continue
            real = os.path.realpath(modules / name)
            if (
                relative_to(real, repo.root)
                or "node_modules" in real
                or re.search(r"[\\/]\.?pnpm[\\/]|[\\/]\.bun[\\/]", real)
            ):
                continue
            wanted = read_json(repo.read(manifest)).get("dependencies")
            version = wanted.get(name) if isinstance(wanted, dict) else None
            if isinstance(version, str) and version.startswith(("file:", "link:", "portal:")):
                continue  # reported from package.json
            yield Finding(
                "outside-repo",
                WARNING,
                f"{name} is linked to {_shorten_home(real)} on this machine",
                manifest,
                elsewhere=f"{name} {version} from the registry, without your local changes"
                if version
                else f"Cannot find module '{name}'",
                fix=f"publish your changes, then: npm unlink --no-save {name} && npm install",
            )
    for name, source in _editable_installs(repo):
        yield Finding(
            "outside-repo",
            WARNING,
            f"{name} is installed from {_shorten_home(source)} on this machine",
            elsewhere=f"{name} from PyPI, without your local changes",
            fix=f"publish your changes, then: pip install --force-reinstall {name}",
        )


def _package_names(modules: Path) -> Iterator[str]:
    try:
        names = sorted(os.listdir(modules))
    except OSError:
        return
    for name in names:
        if name.startswith("@"):
            yield from (f"{name}/{inner}" for inner in _package_names(modules / name))
        elif not name.startswith("."):
            yield name


def _editable_installs(repo: Repo) -> Iterator[tuple[str, str]]:
    for environment in (".venv", "venv"):
        for pattern in ("lib/python*/site-packages", "Lib/site-packages"):
            for record in (repo.root / environment).glob(f"{pattern}/*.dist-info/direct_url.json"):
                try:
                    data = json.loads(record.read_text("utf-8"))
                except (OSError, ValueError):
                    continue
                url = str(data.get("url", ""))
                source = url[len("file://") :]
                editable = isinstance(data.get("dir_info"), dict) and data["dir_info"].get("editable")
                if (
                    editable
                    and url.startswith("file://")
                    and not relative_to(os.path.realpath(source), repo.root)
                ):
                    yield record.parent.name.rsplit("-", 1)[0].rsplit("-", 1)[0], source


def _shorten_home(path: str) -> str:
    home = os.path.expanduser("~")
    return "~" + path[len(home) :] if path.startswith(home + os.sep) else path


CHECKS = (
    Check(
        id="home-path",
        summary="Code contains a path into somebody's home directory",
        symptoms=(
            # onlyhere-ignore: this is an example
            "FileNotFoundError: [Errno 2] No such file or directory: '/Users/anna/data/train.csv'",
            "ENOENT: no such file or directory, open 'C:\\\\Users\\\\Anna\\\\config.json'",
        ),
        why="The path exists on the machine of the person who wrote it, and nowhere else.",
        fix="Start from the file itself (Path(__file__).parent, import.meta.url), from the repository, or from "
        "the home directory of whoever runs it (Path.home(), os.homedir(), $HOME).",
        run=home_path,
    ),
    Check(
        id="outside-repo",
        summary="A dependency or symlink points to a folder outside the repository",
        symptoms=(
            'npm error Could not install from "../design-system" as it does not contain a package.json file.',
            "go: github.com/acme/shared@v0.0.0 (replaced by ../shared): reading ../shared/go.mod: no such file",
            "error: failed to get `common` as a dependency: failed to read `../common/Cargo.toml`",
        ),
        why="The other project sits next to this one on your disk, so everything builds. A clone comes alone. "
        "npm link and pip install -e are even quieter: they swap in your local copy without any trace in git.",
        fix="Publish the dependency, move it into the repository or add it as a submodule.",
        run=outside_repo,
    ),
)
