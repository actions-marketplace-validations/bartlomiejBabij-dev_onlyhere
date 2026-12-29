"""Dockerfiles and image names."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterator
from typing import NamedTuple

from .git import Repo

_VARIABLE = re.compile(r"\$\{?(\w+)(?::?-([^}]*))?\}?")

# Image name (without registry and organisation) -> what runs in it.
_RUNTIMES = {
    "node": "node", "javascript-node": "node", "typescript-node": "node",
    "python": "python", "golang": "go", "go": "go", "ruby": "ruby", "php": "php", "rust": "rust",
    "openjdk": "java", "eclipse-temurin": "java", "amazoncorretto": "java", "java": "java",
    "bun": "bun", "deno": "deno", "terraform": "terraform",
    "postgres": "postgres", "postgresql": "postgres", "postgis": "postgres",
    "pgvector": "postgres", "timescaledb": "postgres",
    "mysql": "mysql", "mariadb": "mariadb", "redis": "redis", "mongo": "mongo",
    "elasticsearch": "elasticsearch", "rabbitmq": "rabbitmq",
}  # fmt: skip


class Instruction(NamedTuple):
    name: str
    text: str
    line: int


def is_dockerfile(path: str) -> bool:
    name = posixpath.basename(path).lower()
    return bool(
        re.fullmatch(r"(dockerfile|containerfile)([._-][\w.-]+)?|[\w.-]+\.dockerfile", name)
    ) and not (name.endswith((".md", ".dockerignore", ".sh", ".py", ".j2", ".erb", ".tmpl", ".template")))


def dockerfiles(repo: Repo) -> list[str]:
    """Dockerfiles of the project itself, so not .codesandbox/Dockerfile."""
    return [path for path in repo.files if is_dockerfile(path) and not _for_a_service(path)]


def _for_a_service(path: str) -> bool:
    hidden = [part for part in path.split("/")[:-1] if part.startswith(".")]
    return bool(hidden) and hidden[0] not in (".devcontainer", ".docker")


def instructions(source: str) -> list[Instruction]:
    """Instructions with continuation lines joined. Heredoc bodies are left out."""
    found = []
    lines = source.splitlines()
    at = 0
    while at < len(lines):
        number, line = at + 1, lines[at].strip()
        at += 1
        if not line or line.startswith("#"):
            continue
        while line.endswith("\\") and at < len(lines):
            following = lines[at].strip()
            at += 1
            if not following.startswith("#"):
                line = line[:-1] + " " + following
        for word in re.findall(r"<<-?[\"']?(\w+)[\"']?", line):
            while at < len(lines) and lines[at].strip() != word:
                at += 1
            at += 1
        name, _, text = line.partition(" ")
        found.append(Instruction(name.upper(), text.strip(), number))
    return found


def base_images(source: str) -> Iterator[tuple[str, int]]:
    """Every image in a FROM line that is not an earlier stage, with ARG defaults filled in."""
    defaults: dict[str, str] = {}
    stages = {"scratch"}
    for name, text, line in instructions(source):
        if name == "ARG" and "=" in text:
            key, _, value = text.partition("=")
            defaults.setdefault(key.strip(), value.strip().strip("\"'"))
        elif name == "FROM":
            words = [word for word in text.split() if not word.startswith("--")]
            if not words:
                continue
            image = fill_in(words[0], defaults)
            if len(words) > 2 and words[1].lower() == "as":
                stage = words[2].lower()
            else:
                stage = None
            if image.lower() not in stages:
                yield image, line
            if stage:
                stages.add(stage)


def fill_in(text: str, values: dict[str, str]) -> str:
    """Replace $X, ${X} and ${X:-default}. Unknown variables stay as they are."""
    return _VARIABLE.sub(lambda found: values.get(found[1]) or found[2] or found[0], text)


def runtime_of(image: str) -> tuple[str, str] | None:
    """("node", "20-alpine") for docker.io/library/node:20-alpine, or None for other images."""
    image = image.split("@", 1)[0]
    path, tag = image, ""
    if ":" in image.rsplit("/", 1)[-1]:
        path, tag = image.rsplit(":", 1)
    parts = path.lower().split("/")
    distroless = re.fullmatch(r"(nodejs|python|java)(\d+)-debian\d+", parts[-1])
    if distroless:
        return {"nodejs": "node"}.get(distroless[1], distroless[1]), distroless[2]
    if "dotnet" in parts[:-1] and parts[-1] in ("sdk", "aspnet", "runtime"):
        return "dotnet", tag
    runtime = _RUNTIMES.get(parts[-1])
    if not runtime:
        return None
    if "devcontainers" in parts:
        # The tag starts with the version of the dev container: 1-20-bookworm.
        found = re.match(r"(?:(?:dev|\d+(?:\.\d+)*)-)?(\d+(?:\.\d+)*)", tag)
        return runtime, found[1] if found else tag
    inside = re.search(r"pg(\d+)", tag) if parts[-1] in ("pgvector", "timescaledb") else None
    return runtime, inside[1] if inside else tag


def tag_version(tag: str) -> str:
    """ "20.1" for 20.1-alpine3.19, or "" for alpine and latest."""
    match = re.match(r"v?(\d+(?:\.\d+){0,2})(?![\w])", tag)
    return match[1] if match else ""
