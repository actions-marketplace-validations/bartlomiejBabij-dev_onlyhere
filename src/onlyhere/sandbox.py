"""A throwaway fresh clone, rebuilt from scratch before every run.

The clone always gets the same path, so tools that key their caches on paths
stay fast. Everything lives in one temporary directory; the original repository
is only ever read.
"""

from __future__ import annotations

import errno
import json
import os
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Collection, Iterable, Iterator
from pathlib import Path
from urllib.parse import unquote, urlparse

from .differences import DEPENDENCIES, JUNK, KEPT_VARS, PERSONAL_CONFIG, Difference, dependencies
from .git import LOCATION_VARS, Repo, run_git

# Bigger directories (datasets, model weights) are linked instead of copied.
COPY_LIMIT = 300_000_000

# Compiler caches worth carrying from one clone to the next: {directory: file beside it}.
CARRIED_CACHES = {"target": "Cargo.toml"}

NODE_CACHES = {".cache", ".vite", ".vitest", ".vite-temp"}


class Sandbox:
    def __init__(self, repo: Repo, deps: str = "link"):
        self.repo = repo
        self.deps = deps
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix="onlyhere-")))
        self.root = self.base / "work" / (repo.root.name or "repo")
        self.dependencies = [] if deps == "none" else dependencies(repo)
        self._python_roots = [] if deps == "none" else editable_roots(repo)
        self._reset()

    def __enter__(self) -> Sandbox:
        return self

    def __exit__(self, *_error) -> None:
        self.close()

    def close(self) -> None:
        remove(self.base)

    @property
    def linked(self) -> bool:
        """Whether installed packages are links into the original repository."""
        return self.deps == "link" and bool(self.dependencies)

    def copy_packages(self) -> None:
        """Use copies from now on. The links in the current clone must not be carried over as one."""
        for path in self.dependencies:
            self.discard(path)
        self.deps = "copy"

    def packages_size(self) -> int:
        return sum(size_of(self.repo.root / path) for path in self.dependencies)

    def _reset(self) -> None:
        # Filled in by Difference.apply().
        self.variables: dict[str, str] = {}
        self.dotenv: dict[str, list[str]] = {}
        self.home_config: set[str] = set()

    def rebuild(self, differences: Iterable[Difference] = ()) -> dict[str, str]:
        """Make a fresh clone, add `differences` to it, and return the environment to use."""
        self._reset()
        self._stash()
        remove(self.base / "work")
        remove(self.base / "home")
        self.root.parent.mkdir(parents=True)
        self._clone()
        for difference in differences:
            difference.apply(self)
        for path, blocks in self.dotenv.items():
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("".join(f"{block}\n" for block in blocks), encoding="utf-8")
        self._unstash()
        for path in self.dependencies:
            self._add_dependency(path)
        return self._environment()

    # Called by differences

    def copy(self, path: str) -> None:
        """Copy one file or directory from the original working tree."""
        source, target = self.repo.root / path, self.root / path
        self.discard(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir() and not source.is_symlink():
            if size_of(source, COPY_LIMIT) > COPY_LIMIT:
                link(source, target)
            else:
                copy_tree(source, target, skip=DEPENDENCIES | JUNK | {".git"})
        elif source.is_symlink() or source.is_file():
            shutil.copy2(source, target, follow_symlinks=False)

    def discard(self, path: str) -> None:
        target = self.root / path
        if target.is_dir() and not target.is_symlink():
            remove(target)
        elif target.is_symlink() or target.exists():
            target.unlink()

    def make_executable(self, path: str) -> None:
        target = self.root / path
        target.chmod(target.stat().st_mode | 0o111)

    def link_outside(self, name: str, target: str) -> None:
        place = self.root.parent / name
        if not place.exists() and not place.is_symlink():
            link(Path(target), place)

    # Building the clone

    def _clone(self) -> None:
        env = {name: value for name, value in os.environ.items() if name not in LOCATION_VARS}
        env["GIT_LFS_SKIP_SMUDGE"] = "1"
        # No hooks, no advice, and all processor cores for writing the files.
        settings = [f"core.hooksPath={os.devnull}", "advice.detachedHead=false", "checkout.workers=0"]
        options = [word for setting in settings for word in ("-c", setting)]
        source, target = str(self.repo.root), str(self.root)
        run_git([*options, "clone", "--quiet", "--shared", "--", source, target], self.base, env=env)
        if run_git(["rev-parse", "HEAD"], self.root, env=env).strip() != self.repo.head:
            run_git([*options, "checkout", "--quiet", "--detach", self.repo.head], self.root, env=env)
        origin = self.repo.git("config", "remote.origin.url", ok=(0, 1)).strip()
        if origin:
            run_git(["config", "remote.origin.url", origin], self.root, env=env)
        for path in self.repo.git("ls-files", "-z", "--", ":(attr:filter=lfs)").split("\0"):
            if path and (self.repo.root / path).is_file():
                self.copy(path)

    def _add_dependency(self, path: str) -> None:
        source, target = self.repo.root / path, self.root / path
        if target.exists() or target.is_symlink() or not source.exists():
            return
        if not target.parent.is_dir():
            if not any(path.endswith(known) for known in DEPENDENCIES if "/" in known):
                return  # belongs to a directory that is itself missing from the clone
            target.parent.mkdir(parents=True)
        if source.is_file():
            shutil.copy2(source, target)
        elif self.deps == "copy" or source.name == "vendor":
            # Composer resolves the project root from the real path of vendor/.
            copy_tree(source, target, skip=NODE_CACHES if source.name == "node_modules" else ())
        elif source.name == "node_modules":
            self._link_node_modules(source, target)
        else:
            link(source, target)

    def _link_node_modules(self, source: Path, target: Path) -> None:
        """Link every package on its own, so workspace links can point into the clone."""
        target.mkdir()
        for entry in os.scandir(source):
            place = target / entry.name
            if entry.name in NODE_CACHES:
                continue
            if entry.is_symlink():
                real = os.path.realpath(entry.path)
                inside = relative_to(real, self.repo.root)
                if inside and "node_modules" not in inside.split("/"):
                    link(self.root / inside, place)
                    continue
            if entry.name.startswith("@") and entry.is_dir(follow_symlinks=False):
                self._link_node_modules(Path(entry.path), place)
            else:
                link(Path(entry.path), place)

    def _stash(self) -> None:
        """Move slow-to-rebuild directories out of the old clone before it is deleted."""
        store = self.base / "store"
        for path in self._carried():
            old = self.root / path
            if old.is_dir() and not old.is_symlink():
                kept = store / path
                remove(kept)
                kept.parent.mkdir(parents=True, exist_ok=True)
                os.replace(old, kept)

    def _unstash(self) -> None:
        for path in self._carried():
            kept, new = self.base / "store" / path, self.root / path
            if kept.is_dir() and not new.exists() and new.parent.is_dir():
                os.replace(kept, new)

    def _carried(self) -> Iterator[str]:
        for name, beside in CARRIED_CACHES.items():
            for manifest in self.repo.named(beside):
                yield posixpath.join(posixpath.dirname(manifest), name)
        if self.deps == "copy":
            yield from self.dependencies

    # The environment

    def _environment(self) -> dict[str, str]:
        env = {
            name: self._relocate(value)
            for name, value in os.environ.items()
            if KEPT_VARS.fullmatch(name) and name not in LOCATION_VARS
        }
        self._use_clean_home(env)
        env.update({name: self._relocate(value) for name, value in self.variables.items()})
        if self._python_roots:
            roots = [str(self.root / root) for root in self._python_roots]
            env["PYTHONPATH"] = os.pathsep.join([*roots, *filter(None, [env.get("PYTHONPATH")])])
        env["MISE_TRUSTED_CONFIG_PATHS"] = str(self.base)
        env["ONLYHERE"] = "1"
        return env

    def _relocate(self, value: str) -> str:
        """Point paths into the original repository at the clone instead."""
        return re.sub(re.escape(str(self.repo.root)) + r"(?=[/\\:;]|$)", lambda _: str(self.root), value)

    def _use_clean_home(self, env: dict[str, str]) -> None:
        """Hide personal config such as ~/.gitconfig, and keep toolchains and caches."""
        real = os.path.expanduser("~")
        if os.name == "nt" or not os.path.isdir(real):
            return
        hidden = {
            path
            for path in PERSONAL_CONFIG
            if path not in self.home_config and os.path.exists(os.path.join(real, path))
        }
        if not hidden:
            return
        home = self.base / "home"
        _mirror(Path(real), home, hidden)
        env["HOME"] = str(home)
        for name, value in env.items():
            if name.startswith("XDG_") and value.startswith(real + os.sep):
                env[name] = str(home) + value[len(real) :]


def _mirror(source: Path, target: Path, hidden: set[str]) -> None:
    target.mkdir()
    for entry in os.scandir(source):
        if entry.name in hidden:
            continue
        below = {path.split("/", 1)[1] for path in hidden if path.startswith(entry.name + "/")}
        if below:
            _mirror(Path(entry.path), target / entry.name, below)
        else:
            link(Path(entry.path), target / entry.name)


def editable_roots(repo: Repo) -> list[str]:
    """Import roots of packages installed from this repository with `pip install -e`.

    Such an install makes Python import from the original folder no matter where
    the code runs. The sandbox puts its own copies first, or tests in the clone
    would quietly use the original files.
    """
    if not repo.named("pyproject.toml", "setup.py", "setup.cfg"):
        return []
    roots: list[str] = []
    for site in _site_packages(repo):
        for file in site.glob("*.pth"):
            for line in _lines(file):
                if line and not line.startswith(("import ", "import\t", "#")):
                    roots.append(relative_to(os.path.realpath(line), repo.root))
        for file in site.glob("*.dist-info/direct_url.json"):
            try:
                record = json.loads("\n".join(_lines(file)))
            except ValueError:
                continue
            if record.get("dir_info", {}).get("editable"):
                project = Path(unquote(urlparse(record.get("url", "")).path))
                source = project / "src" if (project / "src").is_dir() else project
                roots.append(relative_to(os.path.realpath(source), repo.root))
    return [root for root in dict.fromkeys(roots) if root]


def _site_packages(repo: Repo) -> set[Path]:
    prefixes = [repo.root / path for path in dependencies(repo)]
    prefixes += [Path(os.environ[name]) for name in ("VIRTUAL_ENV", "CONDA_PREFIX") if os.environ.get(name)]
    found = set()
    for prefix in prefixes:
        found.update(prefix.glob("lib/python*/site-packages"))
        found.update(prefix.glob("Lib/site-packages"))
    code = "import site; print(*site.getsitepackages(), site.getusersitepackages(), sep='\\n')"
    python = shutil.which("python3") or shutil.which("python")
    if python:
        try:
            done = subprocess.run([python, "-c", code], capture_output=True, text=True, timeout=10)
            found.update(Path(line) for line in done.stdout.splitlines() if line)
        except (OSError, subprocess.SubprocessError):
            pass
    return {path for path in found if path.is_dir()}


# File helpers


def _lines(file: Path) -> list[str]:
    try:
        return [line.strip() for line in file.read_text("utf-8", "replace").splitlines()]
    except OSError:
        return []


def relative_to(path: str | os.PathLike, root: Path) -> str:
    """`path` relative to `root` with forward slashes, "." for the root itself, "" if outside."""
    try:
        return Path(path).relative_to(root).as_posix()
    except ValueError:
        return ""


def link(source: Path, target: Path) -> None:
    try:
        os.symlink(source, target, target_is_directory=source.is_dir())
    except OSError:
        # Windows only allows symlinks in developer mode.
        if source.is_dir():
            copy_tree(source, target)
        elif source.is_file():
            shutil.copy2(source, target)


def copy_tree(source: Path, target: Path, skip: Collection[str] = ()) -> None:
    """Copy a directory, leaving out sockets, unreadable files and names in `skip`."""

    def ignore(directory: str, names: list[str]) -> list[str]:
        return [name for name in names if name in skip or not _copyable(os.path.join(directory, name))]

    try:
        shutil.copytree(source, target, symlinks=True, ignore=ignore)
    except shutil.Error as error:
        # A list of single files that vanished or cannot be read. The rest is copied.
        if any(f"Errno {errno.ENOSPC}]" in str(reason) for *_, reason in error.args[0]):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(target)) from None


def _copyable(path: str) -> bool:
    try:
        mode = os.lstat(path).st_mode
    except OSError:
        return False
    return stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode)


def size_of(directory: Path, limit: float = float("inf")) -> int:
    """Bytes in all files below a directory. Stops counting once it is more than `limit`."""
    total = 0
    for parent, _, names in os.walk(directory):
        for name in names:
            try:
                total += os.lstat(os.path.join(parent, name)).st_size
            except OSError:
                continue
        if total > limit:
            break
    return total


def remove(path: Path) -> None:
    """Delete a directory tree, including read-only parts. Links are removed, not followed."""

    def make_writable(function, name, _error):
        try:
            os.chmod(os.path.dirname(name), 0o700)
            if not os.path.islink(name):
                os.chmod(name, 0o700)
            function(name)
        except OSError:
            pass

    if path.is_symlink() or not path.exists():
        return
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=make_writable)
    else:
        shutil.rmtree(path, onerror=make_writable)
