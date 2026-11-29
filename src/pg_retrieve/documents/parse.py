"""Frontmatter, title and line counts of a stored Markdown text (docs/spec.md 9.2, 10.2)."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Any

import yaml

_H1 = re.compile(r"^#[ \t]+(.+?)[ \t]*#*[ \t]*$", re.M)


@dataclass(frozen=True)
class Parsed:
    frontmatter: dict[str, Any]
    body_start: int  # character offset where the body begins
    warnings: list[str] = field(default_factory=list)


def _plain(value: Any) -> Any:
    """YAML dates and timestamps as ISO strings, so the result is plain JSON."""
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, dt.datetime | dt.date):
        return value.isoformat()
    return value


def split_frontmatter(text: str) -> Parsed:
    """The YAML mapping between `---` and `---` (or `...`) at the start, if any."""
    if not text.startswith("---\n"):
        return Parsed({}, 0)
    pos = 4
    while True:
        end = text.find("\n", pos)
        line = text[pos:] if end < 0 else text[pos:end]
        if line.rstrip() in ("---", "..."):
            header = text[4:pos]
            body_start = len(text) if end < 0 else end + 1
            break
        if end < 0:
            return Parsed({}, 0, ["frontmatter is not closed; read as body"])
        pos = end + 1
    try:
        data = yaml.safe_load(header)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 2}" if mark is not None else ""
        return Parsed({}, body_start, [f"frontmatter does not parse{where}; ignored"])
    if data is None:
        return Parsed({}, body_start)
    if not isinstance(data, dict):
        return Parsed({}, body_start, ["frontmatter is not a mapping; ignored"])
    return Parsed(_plain(data), body_start)


def title_of(metadata: dict[str, Any], text: str, body_start: int, doc_id: str) -> str:
    title = metadata.get("title")
    if isinstance(title, str) and title.strip():
        return title.strip()
    m = _H1.search(text, body_start)
    if m:
        return m.group(1).strip()
    return doc_id


def count_lines(text: str) -> int:
    """Lines as an editor shows them; a final newline does not start a new line."""
    if not text:
        return 0
    return text.count("\n") + (0 if text.endswith("\n") else 1)
