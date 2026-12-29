"""Every place in a repository that names a version."""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Iterator
from typing import Any, NamedTuple

from . import ci, docker, tomlite, versions
from .git import Repo
from .model import is_foreign
from .versions import Ranges
from .yamlite import Text, walk

MACHINE = "machine"
PIN = "pin"  # the version the team agreed on: .nvmrc
RANGE = "range"  # the versions that are supposed to work: engines
CI = "ci"
SHIP = "ship"  # what runs in production: Dockerfile
DEV = "dev"  # containers for development: compose.yml, devcontainer.json


class Declared(NamedTuple):
    runtime: str
    role: str
    text: str
    ranges: Ranges | None  # None: no fixed version, such as "latest"
    path: str = ""
    line: int = 0
    label: str = ""


_VERSION_FILES = {
    ".nvmrc": "node", ".node-version": "node", ".python-version": "python",
    ".ruby-version": "ruby", ".java-version": "java", ".go-version": "go",
    ".terraform-version": "terraform", ".bun-version": "bun",
}  # fmt: skip

_TOOL_NAMES = {
    "nodejs": "node", "node": "node", "python": "python", "golang": "go", "go": "go",
    "ruby": "ruby", "java": "java", "rust": "rust", "php": "php", "terraform": "terraform",
    "bun": "bun", "deno": "deno", "pnpm": "pnpm", "yarn": "yarn", "dotnet": "dotnet",
    "dotnet-core": "dotnet",
}  # fmt: skip

_SETUP_INPUTS = {
    "node-version": "node", "python-version": "python", "go-version": "go", "ruby-version": "ruby",
    "java-version": "java", "php-version": "php", "dotnet-version": "dotnet", "bun-version": "bun",
    "deno-version": "deno", "terraform_version": "terraform", "toolchain": "rust",
}  # fmt: skip


def declared_versions(repo: Repo) -> list[Declared]:
    found: list[Declared] = []
    for source in (_version_files, _tool_files, _package_json, _python, _go, _rust, _ruby, _php):
        found += source(repo)
    for source in (_devcontainers, _dockerfiles, _compose, _platforms):
        found += source(repo)
    found += _github(repo, found)
    found += _other_ci(repo)
    return [item for item in found if not is_foreign(item.path)]


def _make(
    runtime: str, role: str, text: str, path: str, line: int = 0, label: str = "", version: str = ""
) -> Declared:
    label = label or posixpath.basename(path)
    return Declared(runtime, role, text, versions.parse(version or text, runtime), path, line, label)


# Files that pin a version for developers


def _version_files(repo: Repo) -> Iterator[Declared]:
    for path in repo.named(*_VERSION_FILES):
        lines = [line.split("#")[0].strip() for line in repo.read(path).splitlines()]
        first = next((line for line in lines if line), "")
        if first:
            yield _make(_VERSION_FILES[posixpath.basename(path)], PIN, first, path, 1)


def _tool_files(repo: Repo) -> Iterator[Declared]:
    for path in repo.named(".tool-versions"):
        for number, line in enumerate(repo.read(path).splitlines(), 1):
            words = line.split("#")[0].split()
            if len(words) > 1 and words[0] in _TOOL_NAMES:
                yield _make(_TOOL_NAMES[words[0]], PIN, words[1], path, number)
    for path in repo.named("mise.toml", ".mise.toml"):
        for entry in tomlite.entries(repo.read(path)):
            text = entry.string or entry.field("version") or next(iter(entry.strings), "")
            if entry.table == "tools" and entry.key in _TOOL_NAMES and text:
                yield _make(_TOOL_NAMES[entry.key], PIN, text, path, entry.line)
    for path in repo.named("global.json"):
        sdk = _json(repo, path).get("sdk")
        if isinstance(sdk, dict) and isinstance(sdk.get("version"), str):
            yield _make("dotnet", PIN, sdk["version"], path, line_of(repo.read(path), "version"))


def _package_json(repo: Repo) -> Iterator[Declared]:
    for path in repo.named("package.json"):
        text = repo.read(path)
        data = _json(repo, path)
        for section, role in (("engines", RANGE), ("volta", PIN)):
            wanted = data.get(section)
            for tool, version in wanted.items() if isinstance(wanted, dict) else ():
                if tool in ("node", "npm", "pnpm", "yarn", "bun") and isinstance(version, str):
                    line = line_of(text, section, tool)
                    yield _make(tool, role, version, path, line, f"package.json ({section})")
        manager = data.get("packageManager")
        if isinstance(manager, str) and "@" in manager:
            tool, version = manager.split("+")[0].rsplit("@", 1)
            if tool in ("npm", "pnpm", "yarn", "bun"):
                yield _make(tool, PIN, version, path, line_of(text, "packageManager"))


def _python(repo: Repo) -> Iterator[Declared]:
    for path in repo.named("pyproject.toml"):
        for entry in tomlite.entries(repo.read(path)):
            if (entry.table, entry.key) in (
                ("project", "requires-python"),
                ("tool.poetry.dependencies", "python"),
            ):
                version = entry.string or entry.field("version")
                if version:
                    yield _make("python", RANGE, version, path, entry.line)
    for path in repo.named("setup.cfg", "setup.py"):
        for number, line in enumerate(repo.read(path).splitlines(), 1):
            match = re.match(r"""\s*python_requires\s*=\s*["']?([^"'#]+)""", line)
            if match:
                yield _make("python", RANGE, match[1].strip().rstrip(","), path, number)
    for path in repo.named("Pipfile"):
        for entry in tomlite.entries(repo.read(path)):
            if entry.table == "requires" and entry.key in ("python_version", "python_full_version"):
                yield _make("python", PIN, entry.string, path, entry.line)


def _go(repo: Repo) -> Iterator[Declared]:
    for path in repo.named("go.mod"):
        for number, line in enumerate(repo.read(path).splitlines(), 1):
            match = re.match(r"go\s+(\d[\w.]*)", line)
            if match:
                yield _make("go", RANGE, match[1], path, number, version=f">={match[1]}")


def _rust(repo: Repo) -> Iterator[Declared]:
    for path in repo.named("rust-toolchain.toml", "rust-toolchain"):
        source = repo.read(path)
        channel = [entry for entry in tomlite.entries(source) if entry.key == "channel"]
        if channel:
            yield _make("rust", PIN, channel[0].string, path, channel[0].line)
        elif re.fullmatch(r"\s*[\w.-]+\s*", source):
            yield _make("rust", PIN, source.strip(), path, 1)
    for path in repo.named("Cargo.toml"):
        for entry in tomlite.entries(repo.read(path)):
            in_package = entry.table in ("package", "workspace.package")
            if in_package and entry.key == "rust-version" and entry.string:
                version = f">={entry.string}"
                yield _make("rust", RANGE, entry.string, path, entry.line, version=version)


def _ruby(repo: Repo) -> Iterator[Declared]:
    for path in repo.named("Gemfile"):
        for number, line in enumerate(repo.read(path).splitlines(), 1):
            match = re.match(r"""\s*ruby[\s(]+((?:["'][^"']+["'][\s,]*)+)""", line)
            if match:
                text = ", ".join(re.findall(r"""["']([^"']+)["']""", match[1]))
                yield _make("ruby", PIN if text[0].isdigit() else RANGE, text, path, number)


def _php(repo: Repo) -> Iterator[Declared]:
    for path in repo.named("composer.json"):
        required = _json(repo, path).get("require")
        if isinstance(required, dict) and isinstance(required.get("php"), str):
            line = line_of(repo.read(path), "require", "php")
            yield _make("php", RANGE, required["php"], path, line)


# Containers and platforms


def _devcontainers(repo: Repo) -> Iterator[Declared]:
    for path in repo.named("devcontainer.json", ".devcontainer.json"):
        data = _json(repo, path)
        source = repo.read(path)
        if isinstance(data.get("image"), str):
            yield from _image(data["image"], DEV, path, line_of(source, "image"), "devcontainer")
        features = data.get("features")
        for name, options in features.items() if isinstance(features, dict) else ():
            match = re.search(r"/features/([\w-]+)", name)
            version = options.get("version") if isinstance(options, dict) else options
            if match and match[1] in _TOOL_NAMES and isinstance(version, str):
                yield _make(_TOOL_NAMES[match[1]], DEV, version, path, line_of(source, name), "devcontainer")


def _dockerfiles(repo: Repo) -> Iterator[Declared]:
    for path in docker.dockerfiles(repo):
        role = DEV if ".devcontainer" in path else SHIP
        label = "devcontainer" if role == DEV else "Docker"
        for image, line in docker.base_images(repo.read(path)):
            yield from _image(image, role, path, line, label)


def _compose(repo: Repo) -> Iterator[Declared]:
    for path in ci.compose_paths(repo):
        document = ci.load_yaml(repo, path)
        services = document.get("services") if isinstance(document, dict) else None
        for service in services.values() if isinstance(services, dict) else ():
            # With "build", the image name is only the name of the result.
            if isinstance(service, dict) and "build" not in service:
                image = service.get("image")
                if isinstance(image, Text):
                    yield from _image(docker.fill_in(image, {}), DEV, path, image.line, "compose")


def _platforms(repo: Repo) -> Iterator[Declared]:
    for path in repo.named("runtime.txt"):
        text = repo.read(path).strip()
        if re.fullmatch(r"python-[\d.]+", text):
            yield _make("python", SHIP, text, path, 1)
    for path in repo.named("netlify.toml"):
        for entry in tomlite.entries(repo.read(path)):
            if entry.table == "build.environment" and entry.key == "NODE_VERSION":
                yield _make("node", SHIP, entry.string, path, entry.line)
    for path in repo.named("serverless.yml", "serverless.yaml"):
        for key, value in walk(ci.load_yaml(repo, path)):
            match = re.fullmatch(r"(nodejs|python|ruby|java|dotnet)(\d[\d.x]*)", str(value))
            if key == "runtime" and match and isinstance(value, Text):
                runtime = {"nodejs": "node"}.get(match[1], match[1])
                yield _make(runtime, SHIP, value, path, value.line, version=match[2])


def _image(image: str, role: str, path: str, line: int, label: str) -> Iterator[Declared]:
    known = docker.runtime_of(image)
    if known:
        runtime, tag = known
        yield _make(runtime, role, tag or "latest", path, line, label, docker.tag_version(tag) or "latest")


# CI


def _github(repo: Repo, known: list[Declared]) -> Iterator[Declared]:
    for step in ci.steps(repo):
        for name, value in step.inputs.items():
            if name in _SETUP_INPUTS:
                yield from _ci_values(_SETUP_INPUTS[name], step.values(value), step.path, value)
            elif name.endswith("-version-file") and name[:-5] in _SETUP_INPUTS and value not in ("", "false"):
                yield _from_file(_SETUP_INPUTS[name[:-5]], str(value), step.path, value, known)
            elif name == "version" and step.uses and step.uses.startswith("pnpm/action-setup"):
                yield from _ci_values("pnpm", step.values(value), step.path, value)
        action, _, ref = (step.uses or "").partition("@")
        if step.uses and action == "dtolnay/rust-toolchain" and "toolchain" not in step.inputs:
            yield _make("rust", CI, ref, step.path, step.uses.line, "CI")
    for path, _, job in ci.jobs(repo):
        services = job.get("services")
        for part in [job.get("container"), *(services.values() if isinstance(services, dict) else ())]:
            image = part.get("image") if isinstance(part, dict) else part
            if isinstance(image, Text) and image:
                # Without a definite value, take every image the expression spells out.
                known_images = ci.resolver({}, job, {})(image) or re.findall(r"'([^']+)'", image)
                for text in known_images:
                    yield from _image(text, CI, path, image.line, "CI")


def _ci_values(runtime: str, values: list[Text] | None, path: str, raw: Any) -> Iterator[Declared]:
    if values is None:
        yield Declared(runtime, CI, str(raw), None, path, getattr(raw, "line", 0), "CI")
        return
    for value in values:
        for line in value.splitlines() or [""]:
            if line.strip():
                yield _make(runtime, CI, line.strip(), path, value.line, "CI")


def _from_file(runtime: str, name: str, path: str, raw: Any, known: list[Declared]) -> Declared:
    """node-version-file: .nvmrc can never disagree with .nvmrc."""
    target = posixpath.normpath(name)
    same = [item for item in known if item.path == target and item.runtime == runtime]
    ranges = same[0].ranges if same else None
    return Declared(runtime, CI, f"from {name}", ranges, path, getattr(raw, "line", 0), "CI")


def _other_ci(repo: Repo) -> Iterator[Declared]:
    for path in (".gitlab-ci.yml", ".circleci/config.yml", "bitbucket-pipelines.yml"):
        document = ci.load_yaml(repo, path) if path in repo.tracked else None
        variables = document.get("variables") if isinstance(document, dict) else None
        values = {key: str(value) for key, value in variables.items()} if isinstance(variables, dict) else {}
        for key, value in walk(document):
            images = [value] if key == "image" else value if key == "services" else []
            for image in images if isinstance(images, list) else []:
                name = image.get("name") if isinstance(image, dict) else image
                if isinstance(name, Text):
                    yield from _image(docker.fill_in(name, values), CI, path, name.line, "CI")
    for path in repo.named("azure-pipelines.yml", "azure-pipelines.yaml"):
        for step in _azure_steps(ci.load_yaml(repo, path)):
            tool = {"NodeTool": "node", "UseNode": "node", "UsePythonVersion": "python"}.get(
                str(step.get("task")).split("@")[0]
            )
            inputs = step.get("inputs")
            version = inputs.get("versionSpec") or inputs.get("version") if isinstance(inputs, dict) else None
            if tool and isinstance(version, Text):
                yield _make(tool, CI, version, path, version.line, "CI")


def _azure_steps(document: Any) -> Iterator[dict]:
    for key, value in walk(document):
        if key == "steps" and isinstance(value, list):
            yield from (step for step in value if isinstance(step, dict) and "task" in step)


# Helpers


def _json(repo: Repo, path: str) -> dict:
    """A JSON object, with comments and trailing commas allowed. {} if it is something else."""
    return read_json(repo.read(path))


_JSON_TOKENS = re.compile(r'("(?:[^"\\]|\\.)*")|//[^\n]*|/\*.*?\*/|,(?=\s*[}\]])', re.DOTALL)


def _drop_comments(found: re.Match) -> str:
    return found[1] or ""


def read_json(source: str) -> dict:
    for text in (source, _JSON_TOKENS.sub(_drop_comments, _JSON_TOKENS.sub(_drop_comments, source))):
        try:
            data = json.loads(text)
        except ValueError:
            continue
        return data if isinstance(data, dict) else {}
    return {}


def line_of(source: str, *keys: str) -> int:
    """The line of a JSON key, given the keys that lead to it. 0 if it is not there."""
    at = 0
    for key in keys:
        match = re.compile(rf'"{re.escape(key)}"\s*:').search(source, at)
        if not match:
            return 0
        at = match.end()
    return source.count("\n", 0, at) + 1
