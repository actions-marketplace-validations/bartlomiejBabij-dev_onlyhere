"""`onlyhere demo`: a small project that only works here, taken apart live."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

from .command import Command
from .git import Repo, run_git
from .investigate import Investigation
from .sandbox import remove
from .ui import UI

# "lib/" comes from GitHub's own .gitignore template for Python. It is meant for build
# output, but it hides weather/lib/ too.
TRACKED = {
    ".gitignore": "# Python\nlib/\n__pycache__/\n.env\n",
    ".env.example": "CITY=Warsaw\n",
    "weather/__init__.py": "",
    "weather/forecast.py": """\
import os
from weather.lib.units import celsius


def load_env():
    if os.path.exists(".env"):
        for line in open(".env"):
            key, _, value = line.strip().partition("=")
            os.environ.setdefault(key, value)


def forecast(kelvin):
    load_env()
    key = os.environ["WEATHER_API_KEY"]
    return {"city": os.environ.get("CITY", "Warsaw"), "celsius": celsius(kelvin), "key": key}
""",
    "test_forecast.py": """\
from weather.forecast import forecast

assert forecast(293.15)["celsius"] == 20
print("1 test passed")
""",
}

LOCAL = {
    "weather/lib/units.py": "def celsius(kelvin):\n    return round(kelvin - 273.15, 2)\n",
    ".env": "CITY=Gdynia\nCACHE_MINUTES=30\nWEATHER_API_KEY=demo\nLOG_LEVEL=debug\n",
    "notes.txt": "call the API people about rate limits\n",
    "exports/june.csv": "day,temperature\n1,19\n",
}


def demo(ui: UI) -> int:
    base = Path(os.path.realpath(tempfile.mkdtemp(prefix="onlyhere-demo-")))
    try:
        project = base / "weather"
        create(project)
        ui.print("A small project whose test passes on this machine. Does it pass anywhere else?\n")
        # Imported here because cli imports this module.
        from .cli import print_verdict

        os.environ.pop("WEATHER_API_KEY", None)
        repo = Repo(project)
        python = "python" if os.name == "nt" else "python3"
        ui.print(ui.paint(f"$ onlyhere -- {python} test_forecast.py", "bold"))
        command = Command([sys.executable, "test_forecast.py"])
        print_verdict(ui, repo, Investigation(repo, command, ui, timeout=60).go())
        ui.print("\nNow try it on your own project: onlyhere -- <your test command>")
        return 0
    finally:
        remove(base)


def create(project: Path) -> None:
    """Write the example project to a new directory, with one commit and some local files."""
    for path, text in TRACKED.items():
        _write(project / path, text)
    identity = ["-c", "user.name=demo", "-c", "user.email=demo@example.com"]
    run_git(["init", "--quiet"], project)
    run_git(["add", "--all"], project)
    run_git([*identity, "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "weather"], project)
    for path, text in LOCAL.items():
        _write(project / path, text)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode())
