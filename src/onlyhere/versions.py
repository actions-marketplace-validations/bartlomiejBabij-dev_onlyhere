"""Version numbers as ranges.

".nvmrc says 18", "engines wants >=18.17 <21" and "I run 24.1.0" can only be
compared once they are the same kind of thing. Here they all become a list of
half-open intervals: 18 is [18.0.0, 19.0.0), >=18.17 is [18.17.0, forever) and
24.1.0 is [24.1.0, 24.1.1).
"""

from __future__ import annotations

import re

Version = tuple[int, int, int]
Ranges = tuple[tuple[Version, Version], ...]

ZERO: Version = (0, 0, 0)
FOREVER: Version = (10**9, 0, 0)
ANYTHING: Ranges = ((ZERO, FOREVER),)

# How much of a version has to match before two of them count as the same.
# Node 20.1 and 20.9 are interchangeable, Python 3.11 and 3.12 are not.
PRECISION = {
    "node": 1, "bun": 1, "deno": 1, "npm": 1, "pnpm": 1, "yarn": 1, "java": 1, "dotnet": 1,
    "python": 2, "go": 2, "ruby": 2, "php": 2, "rust": 2, "terraform": 2,
    "postgres": 1, "mysql": 2, "mariadb": 2, "redis": 1, "mongo": 1, "elasticsearch": 1,
    "rabbitmq": 1,
}  # fmt: skip

NAMES = {
    "node": "Node.js", "bun": "Bun", "deno": "Deno", "npm": "npm", "pnpm": "pnpm", "yarn": "Yarn",
    "java": "Java", "dotnet": ".NET", "python": "Python", "go": "Go", "ruby": "Ruby", "php": "PHP",
    "rust": "Rust", "terraform": "Terraform", "postgres": "PostgreSQL", "mysql": "MySQL",
    "mariadb": "MariaDB", "redis": "Redis", "mongo": "MongoDB", "elasticsearch": "Elasticsearch",
    "rabbitmq": "RabbitMQ",
}  # fmt: skip

NODE_LTS = {
    "argon": 4, "boron": 6, "carbon": 8, "dubnium": 10, "erbium": 12, "fermium": 14,
    "gallium": 16, "hydrogen": 18, "iron": 20, "jod": 22, "krypton": 24,
}  # fmt: skip

_COMPARATOR = re.compile(
    r"(?P<op>\^|~>|~=|~|>=|<=|===|==|!=|=|>|<)?v?"
    r"(?P<major>\d+|[xX*])(?:\.(?P<minor>\d+|[xX*]))?(?:\.(?P<patch>\d+|[xX*]))?"
    r"(?:\.\d+|\.\*)*(?:[-+_]?[A-Za-z][\w.+-]*|[-+_][\w.+-]*)?"
)


def parse(text: str, runtime: str = "") -> Ranges | None:
    """The ranges `text` allows, or None if it names no version (latest, lts/*, ${VERSION})."""
    text = text.strip().strip("\"'").strip()
    if runtime == "node":
        name = text.lower().replace("lts/", "").replace("lts-", "")
        if name in NODE_LTS:
            text = str(NODE_LTS[name])
    elif runtime == "java":
        # 1.8 and 8 are the same Java. Vendors come first: temurin-17.0.6+10.
        text = re.sub(r"^[A-Za-z_-]+(?=\d)", "", text)
        text = re.sub(r"^1\.(?=\d)", "", text)
        text = re.sub(r"^(\d+)u\d.*", r"\1", text)
    elif runtime in ("go", "ruby", "python"):
        text = re.sub(rf"^c?{runtime}[-@]?(?=\d)", "", text)
    if not text:
        return None
    result: Ranges = ()
    for alternative in re.split(r"\s*\|\|?\s*", text):
        ranges = _all_of(alternative)
        if ranges is None:
            return None
        result += ranges
    return result


def _all_of(text: str) -> Ranges | None:
    hyphen = re.fullmatch(r"\s*(\S+)\s+-\s+(\S+)\s*", text)
    if hyphen:
        text = f">={hyphen[1]} <={hyphen[2]}"
    text = re.sub(r"([<>=~^!])\s+", r"\1", text)
    ranges = ANYTHING
    words = [word for word in re.split(r"[\s,]+", text) if word]
    if not words:
        return None
    for word in words:
        match = _COMPARATOR.fullmatch(word)
        if not match:
            return None
        if match["op"] != "!=":  # leaving out a single release does not matter here
            ranges = intersect(ranges, (_interval(match["op"] or "", _parts(match)),))
    return ranges


def _parts(match: re.Match) -> tuple[int, ...]:
    parts = []
    for name in ("major", "minor", "patch"):
        if match[name] is None or not match[name].isdigit():
            break
        parts.append(int(match[name]))
    return tuple(parts)


def _interval(op: str, parts: tuple[int, ...]) -> tuple[Version, Version]:
    if not parts:
        return ZERO, FOREVER
    low, after = _pad(parts), _bump(parts)
    if op == ">=":
        return low, FOREVER
    if op == ">":
        return after, FOREVER
    if op == "<":
        return ZERO, low
    if op == "<=":
        return ZERO, after
    if op == "^":
        # The leftmost number that is not zero may not change.
        fixed = next((index for index, part in enumerate(parts) if part), len(parts) - 1)
        return low, _bump(parts[: fixed + 1])
    if op == "~":
        return low, _bump(parts[:2])
    if op in ("~>", "~="):
        return low, _bump(parts[:-1] or parts)
    return low, after


def _pad(parts: tuple[int, ...]) -> Version:
    major, minor, patch = (*parts, 0, 0, 0)[:3]
    return major, minor, patch


def _bump(parts: tuple[int, ...]) -> Version:
    """The first version after everything that starts with `parts`."""
    return _pad((*parts[:-1], parts[-1] + 1))


def intersect(first: Ranges, second: Ranges) -> Ranges:
    pairs = [(max(a, c), min(b, d)) for a, b in first for c, d in second]
    return tuple((low, high) for low, high in pairs if low < high)


def overlap(first: Ranges, second: Ranges) -> bool:
    return bool(intersect(first, second))


def widen(ranges: Ranges, precision: int) -> Ranges:
    """Forget the details: at precision 1, 18.17.1 becomes all of 18."""
    wide = []
    for low, high in ranges:
        start = _pad(low[:precision])
        end = _pad(high[:precision])
        if high != FOREVER and (end <= start or end < high):
            end = _bump(high[:precision])
        wide.append((start, end if high != FOREVER else FOREVER))
    return tuple(wide)


def same(first: Ranges, second: Ranges, runtime: str) -> bool:
    precision = PRECISION.get(runtime, 1)
    return overlap(widen(first, precision), widen(second, precision))
