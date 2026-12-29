"""Build dist/onlyhere.pyz: the whole program in one file that any Python 3.9+ can run."""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Has to be readable for every old Python, or people see a SyntaxError instead of this message.
MAIN = """\
import sys

if sys.version_info < (3, 9):
    sys.exit("onlyhere needs Python 3.9 or newer, but this is Python %d.%d." % sys.version_info[:2])

from onlyhere.cli import main

sys.exit(main())
"""


def build(target: Path) -> None:
    files = {"__main__.py": MAIN.encode()}
    for source in sorted((ROOT / "src").rglob("*.py")):
        files[source.relative_to(ROOT / "src").as_posix()] = source.read_bytes()
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as file:
        file.write(b"#!/usr/bin/env python3\n")
        with zipfile.ZipFile(file, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, content in files.items():
                # A fixed date, so that the same sources give the same file.
                archive.writestr(zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0)), content, zipfile.ZIP_DEFLATED)
    target.chmod(0o755)
    print(f"{target.relative_to(ROOT)}: {len(files)} files, {target.stat().st_size / 1000:.0f} kB")


if __name__ == "__main__":
    build(ROOT / "dist" / "onlyhere.pyz")
    sys.exit(0)
