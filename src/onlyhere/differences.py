"""What this machine has and a fresh clone does not.

Every Difference can add itself to a sandbox, knows what an error message would
call it, and says how to make it exist for everyone.
"""

from __future__ import annotations

import os
import posixpath
import re
import stat
from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING

from . import dotenv
from .git import LOCATION_VARS, REGULAR, SUBMODULE, IgnoreRule, Repo, command

if TYPE_CHECKING:
    from .sandbox import Sandbox

# Installed from a lockfile, so everybody can get them. They are linked into the
# clone and never blamed.
DEPENDENCIES = {
    "node_modules", "bower_components", "jspm_packages", ".venv", "venv", "virtualenv",
    ".tox", ".nox", "Pods", "elm-stuff", ".dart_tool", ".terraform", ".bundle", ".yarn",
    ".pnp.cjs", ".pnp.loader.mjs", ".pnpm-store", "vendor/bundle", "vendor/cache",
}  # fmt: skip

# Caches and editor files. Nothing depends on them, so they are left out.
JUNK = {
    "__pycache__", ".DS_Store", "Thumbs.db", "desktop.ini", ".idea", ".vscode", ".vs", ".fleet",
    ".zed", ".history", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".hypothesis",
    ".ipynb_checkpoints", ".eslintcache", ".stylelintcache", ".parcel-cache", ".turbo", ".nx",
    ".sass-cache", ".nyc_output", "coverage", ".coverage", "htmlcov", ".gradle", ".direnv",
    "DerivedData", ".angular",
}  # fmt: skip
JUNK_SUFFIXES = (".pyc", ".pyo", ".log", ".swp", ".swo", ".tsbuildinfo", "~", ".orig", ".rej", ".iml")

BUILD_OUTPUT = {
    "dist", "build", "out", "lib", "es", "esm", "cjs", "umd", ".next", ".nuxt", ".output",
    ".svelte-kit", ".astro", ".docusaurus", ".expo", "generated", "__generated__", "gen",
    "_build", "bin", "obj", "release", "debug", "target", "storybook-static", ".cache",
}  # fmt: skip
_GENERATED = {"generated", "__generated__", "gen", "autogen", "storybook-static"}
_OUTPUT_AT_TOP = {
    "dist",
    "build",
    "out",
    "es",
    "esm",
    "cjs",
    "umd",
    "_build",
    "obj",
    "release",
    "debug",
    "target",
}
_MANIFESTS = (
    "package.json",
    "pyproject.toml",
    "setup.py",
    "Cargo.toml",
    "go.mod",
    "pom.xml",
    "Makefile",
    "CMakeLists.txt",
)
_GENERATED_MARK = re.compile(
    r"generated (by|from|file|code)|auto-?generated|@generated|do not (edit|modify)", re.I
)
_SOURCE_SUFFIXES = (
    ".ts", ".tsx", ".mts", ".cts", ".jsx", ".vue", ".svelte", ".astro", ".scss", ".sass", ".less", ".py",
    ".go", ".rs", ".rb", ".php", ".java", ".kt", ".swift", ".cs", ".c", ".cc", ".cpp", ".h", ".hpp", ".ex",
    ".exs", ".dart", ".scala", ".sh",
)  # fmt: skip
BUILD_SUFFIXES = (".so", ".pyd", ".dylib", ".dll", ".o", ".a", ".class", ".jar", ".wasm", ".node")

# Variables that describe the person's shell and toolchain rather than the
# project. A colleague has their own, so the clone keeps them.
KEPT_VARS = re.compile(
    r"""
    PATH | HOME | USER | LOGNAME | SHELL | TERM | COLORTERM | LANG | LANGUAGE | LC_\w+ | PWD | OLDPWD
    | SHLVL | _ | TMPDIR | TEMP | TMP | DISPLAY | WAYLAND_DISPLAY | XAUTHORITY | XDG_\w+ | MAIL
    | HOSTNAME | HOSTTYPE | OSTYPE | MACHTYPE | CI | DBUS_\w+ | SSH_\w+ | GPG_\w+
    | COLUMNS | LINES | LS_?COLORS | CLICOLOR\w* | NO_COLOR | FORCE_COLOR | LESS\w* | PAGER | EDITOR
    | VISUAL | PS\d | MANPATH | INFOPATH | TMUX\w* | STY | WINDOWID | VTE_VERSION
    | (TERM|ITERM|KITTY|ALACRITTY|WEZTERM|WT|VSCODE|CURSOR|JETBRAINS|WARP|GHOSTTY)_\w+
    | (PROMPT|ZSH|BASH|HIST|STARSHIP|P9K|POWERLEVEL|FZF|SYSTEMD|GNOME|KDE|GTK|QT|GDM|XPC|WSL)\w*
    | __CF\w+ | COMMAND_MODE | SECURITYSESSIONID | DESKTOP_SESSION | SESSION_MANAGER
    | INVOCATION_ID | JOURNAL_STREAM | MANAGERPID
    | (NVM|FNM|VOLTA|PYENV|CONDA|_CONDA|MAMBA|UV|PIPX|POETRY|RBENV|SDKMAN|ASDF|MISE|__MISE)_\w+
    | (rvm|npm|HOMEBREW|RUSTUP|DIRENV|NIX|__NIX|MSYS|MINGW|ANDROID)_\w+ | INIT_CWD
    | VIRTUAL_ENV\w* | N_PREFIX | PNPM_HOME | BUN_INSTALL | DENO_(DIR|INSTALL) | GEM_(HOME|PATH)
    | (JAVA|JDK|MAVEN|M2|GRADLE|GRADLE_USER|CARGO)_HOME | GO(PATH|ROOT|BIN|MODCACHE|CACHE)
    | DOTNET_ROOT | LOCALE_ARCHIVE | (SSL|REQUESTS|CURL|NODE|PIP)_\w*C(A|ERT)\w*
    | (HTTPS?|ALL|NO|FTP)_PROXY | (https?|all|no|ftp)_proxy | DOCKER_\w+
    | SYSTEMROOT | SYSTEMDRIVE | WINDIR | COMSPEC | PATHEXT | (LOCAL)?APPDATA | USERPROFILE
    | (COMMON)?PROGRAM(FILES|DATA|W6432)\w*(\(X86\))? | HOME(DRIVE|PATH) | NUMBER_OF_PROCESSORS
    | PROCESSOR_\w+ | PUBLIC | ALLUSERSPROFILE | OS | COMPUTERNAME | USERDOMAIN\w* | USERNAME
    | LOGONSERVER | SESSIONNAME | DRIVERDATA | PSMODULEPATH | ONEDRIVE\w* | ONLYHERE
    """,
    re.VERBOSE | (re.IGNORECASE if os.name == "nt" else 0),
)

# Personal configuration in the home directory, and what a failing tool says
# when it is missing.
_NO_IDENTITY = ("tell me who you are", "auto-detect email", "empty ident", "user.email")
PERSONAL_CONFIG: dict[str, tuple[str, ...]] = {
    ".gitconfig": _NO_IDENTITY,
    ".config/git": _NO_IDENTITY,
    ".npmrc": ("ENEEDAUTH", "E401", "E403", "npm.pkg.github.com", "authentication token"),
    ".yarnrc": (),
    ".yarnrc.yml": (),
    ".bunfig.toml": (),
    ".netrc": ("could not read Username", "Authentication failed"),
    ".pypirc": (),
    ".pip": (),
    ".config/pip": (),
    ".condarc": (),
    ".aws": ("NoCredentials", "locate credentials", "load credentials", "CredentialsProvider"),
    ".boto": (),
    ".s3cfg": (),
    ".azure": (),
    ".config/gcloud": ("default credentials", "DefaultCredentials"),
    ".kube": ("kubeconfig", "KUBECONFIG", "localhost:8080"),
    ".config/gh": ("gh auth login",),
    ".pgpass": ("no password supplied",),
    ".my.cnf": ("Access denied for user",),
    ".terraformrc": (),
    ".kaggle": ("kaggle.json",),
    ".m2/settings.xml": (),
    ".cargo/config.toml": (),
    ".cargo/credentials.toml": (),
    ".bundle/config": (),
    ".composer/auth.json": (),
    ".config/composer/auth.json": (),
}
_HOME_ADVICE = {
    ".gitconfig": "give the command its own identity: git -c user.name=ci -c user.email=ci@example.com …",
    ".config/git": "give the command its own identity: git -c user.name=ci -c user.email=ci@example.com …",
    ".npmrc": "commit a project .npmrc that reads the token from ${NODE_AUTH_TOKEN}, and set that in CI",
    ".aws": "it talks to a real AWS account: mock it, or set dummy AWS_* variables for the tests",
}

# Tools look for these in every parent directory, so one that lies around above
# the repository quietly takes effect.
FOUND_IN_PARENTS = {
    "node_modules", "package.json", ".npmrc", ".yarnrc", ".yarnrc.yml", ".pnp.cjs",
    "pnpm-workspace.yaml", "tsconfig.json", ".babelrc", "babel.config.js", "babel.config.json",
    ".eslintrc", ".eslintrc.js", ".eslintrc.cjs", ".eslintrc.json", ".eslintrc.yml",
    "eslint.config.js", "eslint.config.mjs", ".prettierrc", ".prettierrc.json", ".editorconfig",
    ".browserslistrc", ".env", "pyproject.toml", "pytest.ini", "tox.ini", "setup.cfg", "conftest.py",
    "ruff.toml", "mypy.ini", "go.work", "Cargo.toml", ".cargo", "rust-toolchain.toml", "global.json",
    "Directory.Build.props", "nuget.config", "settings.gradle", "pom.xml",
}  # fmt: skip

_SECRET = re.compile(
    r"\.(key|pem|p12|pfx|jks|keystore|kdbx)$|secret|credential|service.?account|^id_(rsa|ed25519)|token",
    re.IGNORECASE,
)

# Words too common to count as a mention unless they are quoted: 'config'.
_COMMON_WORDS = {
    "index", "main", "config", "test", "tests", "data", "utils", "app", "src", "lib", "local",
    "settings", "types", "package", "server", "client", "common", "core", "base", "setup", "tmp",
    "temp", "notes", "log", "logs", "env", "todo", "output", "input", "run", "build", "file",
}  # fmt: skip


class Difference:
    """One thing that exists only here."""

    kind = ""

    def __init__(self, name: str, says: Iterable[str] = (), why: str = "", fix: str = ""):
        self.name = name
        self.why = why
        self.fix = fix
        patterns = list(says)
        self._says = re.compile("|".join(patterns)) if patterns else None

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.name}>"

    @property
    def label(self) -> str:
        """How the difference reads in a list of steps."""
        return self.name

    def mentioned_in(self, output: str) -> bool:
        return bool(self._says and self._says.search(output))

    def apply(self, sandbox: Sandbox) -> None:
        raise NotImplementedError


class Edits(Difference):
    """Uncommitted changes to tracked files. They belong together, so they count as one."""

    kind = "uncommitted"

    def __init__(self, edited: dict[str, str]):
        self.edited = edited
        paths = sorted(edited)
        shown = ", ".join(paths[:3]) + (f" and {len(paths) - 3} more" if len(paths) > 3 else "")
        super().__init__(
            "your uncommitted changes",
            says=[_path_pattern(path) for path in paths],
            why=f"in {shown}",
            fix="commit them: git commit -a",
        )

    def apply(self, sandbox: Sandbox) -> None:
        for path, status in self.edited.items():
            if status == "D":
                sandbox.discard(path)
            else:
                sandbox.copy(path)


class LocalFile(Difference):
    kind = "file"

    def __init__(self, path: str, why: str, fix: str, ignored: bool):
        super().__init__(path, says=[_path_pattern(path)], why=why, fix=fix)
        self.ignored = ignored

    def apply(self, sandbox: Sandbox) -> None:
        if self.name.endswith("/") and not self.ignored:
            # Ignored files inside a new directory are differences of their own.
            for path in sandbox.repo.new_files_in(self.name):
                sandbox.copy(path.rstrip("/"))
        else:
            sandbox.copy(self.name.rstrip("/"))


class DotenvFile(Difference):
    """The file itself, without any keys: some tools only insist that it exists."""

    kind = "file"

    def apply(self, sandbox: Sandbox) -> None:
        sandbox.dotenv.setdefault(self.name, [])


class DotenvKey(Difference):
    kind = "variable"

    def __init__(self, key: str, block: str, path: str, why: str, fix: str):
        super().__init__(key, says=[_word(key)], why=why, fix=fix)
        self.block = block
        self.path = path

    @property
    def label(self) -> str:
        return f"{self.name} from {self.path}"

    def apply(self, sandbox: Sandbox) -> None:
        sandbox.dotenv.setdefault(self.path, []).append(self.block)


class ShellVariable(Difference):
    kind = "variable"

    def __init__(self, name: str, value: str):
        super().__init__(
            name,
            says=[_word(name)],
            why="set in your shell",
            fix="give it a default in the code, or document it and set it in CI",
        )
        self.value = value

    @property
    def label(self) -> str:
        return f"${self.name}"

    def apply(self, sandbox: Sandbox) -> None:
        sandbox.variables[self.name] = self.value


class HomeConfig(Difference):
    kind = "home"

    def __init__(self, path: str):
        super().__init__(
            f"~/{path}",
            says=[re.escape(f"~/{path}"), *map(re.escape, PERSONAL_CONFIG[path])],
            why="in your home directory",
            fix=_HOME_ADVICE.get(path, "make the command work without it, or document it"),
        )
        self.path = path

    def apply(self, sandbox: Sandbox) -> None:
        sandbox.home_config.add(self.path)


class Outside(Difference):
    """Something next to or above the repository."""

    kind = "outside"

    def __init__(self, name: str, target: str, fix: str):
        super().__init__(
            name,
            says=[_path_pattern(posixpath.basename(name))],
            why=f"outside this repository: {target}",
            fix=fix,
        )
        self.target = target

    def apply(self, sandbox: Sandbox) -> None:
        sandbox.link_outside(posixpath.basename(self.name), self.target)


class Submodule(Difference):
    kind = "submodule"

    def __init__(self, path: str):
        super().__init__(
            path,
            says=[_path_pattern(path)],
            why="a submodule: a plain git clone leaves it empty",
            fix="clone with --recurse-submodules, and set submodules: true in actions/checkout",
        )

    def apply(self, sandbox: Sandbox) -> None:
        sandbox.copy(self.name)


class HiddenEdit(Difference):
    kind = "hidden"

    def __init__(self, path: str, flag: str):
        super().__init__(
            path,
            says=[_path_pattern(path)],
            why=f"changed here, but git was told not to look ({flag})",
            fix=f"{command('update-index', f'--no-{flag}', path)}, then commit or undo the change",
        )

    def apply(self, sandbox: Sandbox) -> None:
        sandbox.copy(self.name)


class ExecutableBit(Difference):
    kind = "mode"

    def __init__(self, path: str):
        super().__init__(
            path,
            says=[_path_pattern(path)],
            why="executable here, but not in git",
            fix=command("update-index", "--chmod=+x", path),
        )

    def apply(self, sandbox: Sandbox) -> None:
        sandbox.make_executable(self.name)


def _word(name: str) -> str:
    return rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])"


def _path_pattern(path: str) -> str:
    """Matches a path the way error messages write it: ./a/b.ts, a/b.ts, b.ts, 'pkg.b'."""
    name = posixpath.basename(path.rstrip("/"))
    stem = posixpath.splitext(name)[0]
    options = [rf"{re.escape(name)}(?![\w-])"]
    if stem != name and len(stem) > 2:
        closing = r"""(?=['"`])""" if stem.lower() in _COMMON_WORDS else r"(?![\w-])"
        options.append(re.escape(stem) + closing)
    return rf"(?<![\w-])(?:{'|'.join(options)})"


# Sorting local files


def is_dependency(repo: Repo, path: str) -> bool:
    path = path.rstrip("/")
    name = posixpath.basename(path)
    parent = posixpath.dirname(path)
    if name in DEPENDENCIES or name.endswith(".egg-info"):
        return True
    if any(path == known or path.endswith("/" + known) for known in DEPENDENCIES if "/" in known):
        return True
    if (repo.root / path / "pyvenv.cfg").is_file():
        return True
    return name == "vendor" and (repo.root / parent / "composer.json").is_file()


def is_junk(repo: Repo, path: str) -> bool:
    path = path.rstrip("/")
    name = posixpath.basename(path)
    if name in JUNK or name.endswith(JUNK_SUFFIXES):
        return True
    beside = repo.root / posixpath.dirname(path)
    if name == "target" and any((beside / file).is_file() for file in ("Cargo.toml", "pom.xml")):
        return True
    return (repo.root / path / "CMakeCache.txt").is_file()


def is_build_output(path: str) -> bool:
    parts = path.rstrip("/").split("/")
    return any(part in BUILD_OUTPUT for part in parts) or path.endswith(BUILD_SUFFIXES)


def swallowed(repo: Repo, rule: IgnoreRule, path: str) -> bool:
    """Whether a rule hides code by accident: "lib/" is meant for build output, but it hides src/lib/ too."""
    return not _names_file(rule.pattern.strip(), path) and holds_source(repo, path)


def _names_file(pattern: str, path: str) -> bool:
    """Whether a rule is about files like this one: "*_local.py" is, "*.sh" and "log*" (login.ts) are not."""
    name, last = posixpath.basename(path), posixpath.basename(pattern)
    if not name or not last:
        return False  # a directory
    if "." in last:
        return bool(last.rpartition(".")[0].strip("*"))
    word = re.escape(last.strip("*_-"))
    return bool(word) and bool(re.search(rf"(?<![^\W_]){word}(?![^\W_])", name))


def holds_source(repo: Repo, path: str) -> bool:
    """Whether a path that git ignores is code that somebody wrote."""
    path = path.rstrip("/")
    parts = path.split("/")
    if any(part.startswith(".") or part in _GENERATED for part in parts[:-1]):
        return False
    for depth, part in enumerate(parts):
        parent = repo.root.joinpath(*parts[:depth])
        if part in _OUTPUT_AT_TOP and any((parent / name).is_file() for name in _MANIFESTS):
            return False
    if parts[-1].startswith(".") or parts[-1] in _GENERATED:
        return False
    written = []
    full = repo.root / path
    for directory, names, files in os.walk(full) if full.is_dir() else [(str(full.parent), [], [full.name])]:
        names[:] = [name for name in names if name not in DEPENDENCIES | JUNK]
        written += [os.path.join(directory, file) for file in files if _is_source(file)]
        if len(written) > 100:
            break
    return bool(written) and not any(_GENERATED_MARK.search(_head(file)) for file in written[:10])


def _is_source(name: str) -> bool:
    return name.endswith(_SOURCE_SUFFIXES) and not re.search(
        r"\.d\.[cm]?ts$|\.(generated|gen|g|pb)\.|_pb2", name
    )


def _head(file: str) -> str:
    try:
        with open(file, encoding="utf-8", errors="replace") as opened:
            return opened.read(1000)
    except OSError:
        return ""


def unignore(rule: IgnoreRule, path: str) -> str:
    """How to get `path` past an ignore rule that was meant for another directory."""
    pattern = rule.pattern.strip()
    if "/" in pattern.rstrip("/") or "*" in pattern or pattern.startswith("!"):
        return command("add", "-f", path)
    return (
        f"change {pattern} to /{pattern} in {rule.where}, so it only matches at the top, "
        f"then {command('add', path)}"
    )


def dependencies(repo: Repo) -> list[str]:
    return [path.rstrip("/") for path in _local(repo) if is_dependency(repo, path)]


def _local(repo: Repo) -> Iterator[str]:
    yield from repo.untracked
    yield from repo.ignored


# Finding differences


def collect(repo: Repo) -> list[Difference]:
    """Everything that could explain why it only works here, most likely first."""
    found: list[Difference] = []
    if repo.edited:
        found.append(Edits(repo.edited))
    found += [HiddenEdit(path, flag) for path, flag in repo.hidden_edits.items()]
    found += [ExecutableBit(path) for path in _lost_executable_bits(repo)]
    found += _local_files(repo)
    found += [
        Submodule(path)
        for path, entry in repo.tracked.items()
        if entry.mode == SUBMODULE and _has_content(repo.root / path)
    ]
    found += _outside(repo)
    found += [
        ShellVariable(name, value)
        for name, value in sorted(os.environ.items())
        if not KEPT_VARS.fullmatch(name) and name not in LOCATION_VARS
    ]
    found += _home_config()
    return found


def _local_files(repo: Repo) -> Iterator[Difference]:
    small, large = [], []
    ignored = set(repo.ignored)
    for path in _local(repo):
        if is_dependency(repo, path) or is_junk(repo, path):
            continue
        if dotenv.is_dotenv(path) and (repo.root / path).is_file():
            small += _dotenv(repo, path)
            continue
        difference = _local_file(repo, path, path in ignored)
        (large if is_build_output(path) else small).append(difference)
    yield from small
    yield from large


def _local_file(repo: Repo, path: str, ignored: bool) -> LocalFile:
    rule = repo.ignore_rule(path) if ignored else None
    where = f"{rule.where} ({rule.pattern.strip()})" if rule else "a git exclude rule"
    if not ignored:
        why, fix = "never added to git", command("add", path)
    elif rule and rule.personal:
        why = f"ignored by your personal git settings ({where}), so git status never shows it"
        fix = command("add", "-f", path)
    elif rule and swallowed(repo, rule, path):
        why, fix = f"ignored by {where}, which probably means something else", unignore(rule, path)
    elif is_build_output(path):
        why = f"ignored by {where}"
        fix = "it is build output: run the build step first, also in CI and in the README"
    elif _SECRET.search(posixpath.basename(path)):
        why = f"ignored by {where}"
        fix = "it looks like a secret, so do not commit it: pass it in as a variable or fake it in tests"
    else:
        why = f"ignored by {where}"
        fix = "commit it, or commit an example and fall back to it when the real one is missing"
    return LocalFile(path, why, fix, ignored)


def _dotenv(repo: Repo, path: str) -> Iterator[Difference]:
    rule = repo.ignore_rule(path)
    template = dotenv.nearest_template(repo, path)
    documented = dotenv.keys(repo.read(template)) if template else set()
    yield DotenvFile(
        path,
        says=[rf"(?<![\w.-]){re.escape(posixpath.basename(path))}(?![\w.-])"],
        why=(f"ignored by {rule.where}" if rule else "never added to git") + "; an empty file is enough",
        fix="make the command work without the file, or create it in the setup step",
    )
    for key, block in dotenv.parse(repo.read(path)):
        if key in documented:
            why = f"set in {path} and documented in {template}"
            fix = "set it in CI too: a new clone starts without a .env"
        elif template:
            why = f"set in {path}, missing from {template}"
            fix = f"add {key}= to {template}, and set it in CI"
        else:
            why = f"set in {path}, and no .env.example mentions it"
            fix = f"commit a .env.example with {key}=, and set it in CI"
        yield DotenvKey(key, block, path, why, fix)


def _lost_executable_bits(repo: Repo) -> Iterator[str]:
    """With core.fileMode off, git does not notice that a script became executable."""
    if os.name == "nt" or repo.git("config", "--type=bool", "core.fileMode", ok=(0, 1)).strip() != "false":
        return
    for path in repo.files:
        if repo.tracked[path].mode != REGULAR:
            continue
        try:
            mode = os.lstat(repo.root / path).st_mode
            with open(repo.root / path, "rb") as file:
                script = file.read(2) == b"#!"
        except OSError:
            continue
        if script and mode & stat.S_IXUSR:
            yield path


def _has_content(directory: os.PathLike) -> bool:
    try:
        return any(name != ".git" for name in os.listdir(directory))
    except OSError:
        return False


def _outside(repo: Repo) -> Iterator[Difference]:
    above = repo.root.parent
    seen = set()
    for path, _, line in repo.grep(r"\.\./"):
        for match in re.finditer(r"(?:\.\./)+[\w.@-]+", line):
            for base in {posixpath.dirname(path), ""}:
                target = posixpath.normpath(posixpath.join(base, match[0]))
                name = target[3:]
                if not target.startswith("../") or "/" in name or name in seen | {"..", repo.root.name}:
                    continue
                if (above / name).exists():
                    seen.add(name)
                    yield Outside(
                        target,
                        str(above / name),
                        fix=f"publish it, vendor it or add it as a submodule ({path} points to it)",
                    )
    for level, directory in enumerate(repo.root.parents, 1):
        for name in sorted(FOUND_IN_PARENTS - seen):
            if (directory / name).exists():
                seen.add(name)
                yield Outside(
                    "../" * level + name,
                    str(directory / name),
                    fix="move what the project needs from it into this repository",
                )


def _home_config() -> Iterator[Difference]:
    home = os.path.expanduser("~")
    if os.name == "nt" or not os.path.isdir(home):
        return
    for path in PERSONAL_CONFIG:
        if os.path.exists(os.path.join(home, path)):
            yield HomeConfig(path)
