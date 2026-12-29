"""Which versions are installed on this machine."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor

from .git import Repo

_PROBES = {
    "node": (("node", "--version"),),
    "python": (("python3", "--version"), ("python", "--version")),
    "go": (("go", "version"),),
    "ruby": (("ruby", "--version"),),
    "java": (("java", "-version"),),
    "php": (("php", "--version"),),
    "rust": (("rustc", "--version"),),
    "dotnet": (("dotnet", "--version"),),
    "bun": (("bun", "--version"),),
    "deno": (("deno", "--version"),),
    "terraform": (("terraform", "version"),),
}

# At the start of the output or after a word: "Python 3.12.1", "go1.22", "v20.1", 'version "17.0.9"'.
_VERSION = re.compile(
    r"""(?:^|(?:version|Python|PHP|ruby|rustc|deno|Terraform)\s+(?:go)?["v]?|^v)(\d+(?:\.\d+)+)""",
    re.MULTILINE,
)

# Asking for a version must not download one.
_OFFLINE = {
    "GOTOOLCHAIN": "local",
    "RUSTUP_AUTO_INSTALL": "0",
    "NO_COLOR": "1",
}


def installed(repo: Repo, runtimes: Iterable[str]) -> dict[str, str]:
    """{runtime: version} for what is installed. Empty on a CI runner, which is nobody's machine."""
    if os.environ.get("CI"):
        return {}
    wanted = [runtime for runtime in runtimes if runtime in _PROBES]
    if not wanted:
        return {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        versions = pool.map(lambda runtime: _version(repo, runtime), wanted)
        return {runtime: version for runtime, version in zip(wanted, versions) if version}


def _version(repo: Repo, runtime: str) -> str:
    if runtime == "python":
        for name in (".venv", "venv"):
            config = repo.read(f"{name}/pyvenv.cfg")
            match = re.search(r"^version(?:_info)?\s*=\s*(\d+\.\d+(?:\.\d+)?)", config, re.MULTILINE)
            if match:
                return match[1]
    for program, *arguments in _PROBES[runtime]:
        path = shutil.which(program)
        if not path:
            continue
        try:
            done = subprocess.run(
                [path, *arguments],
                cwd=repo.start,
                env={**os.environ, **_OFFLINE},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        match = _VERSION.search(done.stdout.decode("utf-8", "replace"))
        if done.returncode == 0 and match:
            return match[1]
    return ""
