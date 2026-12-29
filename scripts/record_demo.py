"""Run onlyhere on the demo project and turn what it prints into docs/demo.svg.

The output is real. Only the pauses between the lines are made up, because the
whole run takes less than half a second.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from onlyhere.demo import create  # noqa: E402

COMMAND = ["python3", "test_forecast.py"]
COLUMNS, CELL, LINE, LEFT, TOP = 96, 8.4, 20, 22, 72  # characters and pixels
WIDTH = round(COLUMNS * CELL + 2 * LEFT)

STYLE = """
text { font: 14px ui-monospace, SFMono-Regular, Menlo, Consolas, 'DejaVu Sans Mono', monospace;
       fill: #c9d1d9; white-space: pre }
.title { font-size: 12px; fill: #8b949e; text-anchor: middle }
.s1 { font-weight: 700; fill: #f0f6fc } .s2 { fill: #8b949e } .s31 { fill: #ff7b72 }
.s32 { fill: #3fb950 } .s33 { fill: #d29922 } .s36 { fill: #39c5cf }
.line { animation: show .01s both }
.typing { transform: translateX(var(--width)); animation: type 1.4s steps(var(--keys)) .5s both }
@keyframes show { from { opacity: 0 } }
@keyframes type { from { transform: none } }
@media (prefers-reduced-motion: reduce) { * { animation: none !important } }
"""


def record() -> list[str]:
    with tempfile.TemporaryDirectory() as directory:
        project = Path(directory) / "weather"
        create(project)
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "FORCE_COLOR": "1", "COLUMNS": str(COLUMNS)}
        env.pop("NO_COLOR", None)
        command = [sys.executable, "-m", "onlyhere", "--", *COMMAND]
        done = subprocess.run(command, cwd=project, env=env, stdout=subprocess.PIPE, encoding="utf-8")
    if done.returncode != 1:
        sys.exit(f"expected exit code 1, got {done.returncode}:\n{done.stdout}")
    return done.stdout.rstrip().splitlines()[1:]  # without the "$ command" line


def spans(line: str) -> Iterator[tuple[int, str, str]]:
    """(column, css classes, text) for every styled stretch, split where there are several spaces."""
    column, classes = 0, ""
    for part in re.split(r"(\x1b\[[\d;]*m)", line):
        if part.startswith("\x1b"):
            codes = part[2:-1].split(";")
            classes = "" if codes == ["0"] else " ".join(f"s{code}" for code in codes)
            continue
        for match in re.finditer(r"\S+(?: \S+)*", part):
            yield column + match.start(), classes, match[0]
        column += len(part)


def text(row: int, column: int, classes: str, content: str) -> str:
    # The fixed length keeps columns straight in every font.
    return (
        f'<text x="{LEFT + column * CELL:.1f}" y="{TOP + row * LINE}" class="{classes}" '
        f'textLength="{len(content) * CELL:.1f}" lengthAdjust="spacingAndGlyphs">{escape(content)}</text>'
    )


def pause_before(line: str) -> float:
    """Seconds until the next line appears. Steps take a moment, the verdict comes at once."""
    plain = re.sub(r"\x1b\[[\d;]*m", "", line)
    if re.match(r"  [✓✗]", plain):
        return 0.9
    return 0.6 if plain.startswith("It only") else 0.04


def draw(lines: list[str]) -> str:
    typed = "onlyhere -- " + " ".join(COMMAND)
    height = TOP + len(lines) * LINE + 22
    width = len(typed) * CELL
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {height}" role="img">',
        "<title>onlyhere finds the two reasons why a test only passes on this machine</title>",
        f"<style>{STYLE}</style>",
        f'<rect width="{WIDTH}" height="{height}" rx="10" fill="#0d1117"/>',
        *(f'<circle cx="{22 + 20 * i}" cy="20" r="6" fill="#30363d"/>' for i in range(3)),
        f'<text x="{WIDTH / 2:.0f}" y="24" class="title">~/code/weather</text>',
        text(0, 0, "s32", "$"),
        text(0, 2, "s1", typed),
        f'<rect class="typing" style="--width: {width:.0f}px; --keys: {len(typed)}" '
        f'x="{LEFT + 2 * CELL:.1f}" y="{TOP - 15}" width="{width:.0f}" height="{LINE}" fill="#0d1117"/>',
    ]
    clock = 1.6
    for row, line in enumerate(lines, 1):
        clock += pause_before(line)
        drawn = "".join(text(row, *span) for span in spans(line))
        if drawn:
            out.append(f'<g class="line" style="animation-delay: {clock:.2f}s">{drawn}</g>')
    return "\n".join([*out, "</svg>", ""])


if __name__ == "__main__":
    target = ROOT / "docs" / "demo.svg"
    target.write_text(draw(record()), encoding="utf-8")
    print(f"{target.relative_to(ROOT)}: {target.stat().st_size / 1000:.0f} kB")
