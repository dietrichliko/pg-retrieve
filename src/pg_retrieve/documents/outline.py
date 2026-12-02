"""The heading tree of a document, stored with each version (docs/spec.md 4.9, 12.3).

Built by the chunker's structure pass with its default options, so sections and chunk
provenance agree. Stored with character offsets only; lines and pages are derived on
read from the same text.
"""

from __future__ import annotations

from typing import Any

from pg_retrieve.chunking.structure import scan


def build(text: str, body_start: int) -> list[dict[str, Any]]:
    """Nested nodes: number, title, level, start, end (with subsections), own_end."""
    heads = [b for b in scan(text, body_start) if b.kind == "heading"]
    roots: list[dict[str, Any]] = []
    first = heads[0].start if heads else len(text)
    if text[body_start:first].strip():  # text before the first heading
        roots.append(_node(None, None, 0, body_start, first, first))
    stack: list[dict[str, Any]] = []
    for i, h in enumerate(heads):
        own_end = heads[i + 1].start if i + 1 < len(heads) else len(text)
        end = next((x.start for x in heads[i + 1 :] if x.level <= h.level), len(text))
        node = _node(h.number, h.title, h.level, h.start, end, own_end)
        while stack and stack[-1]["level"] >= h.level:
            stack.pop()
        (stack[-1]["children"] if stack else roots).append(node)
        stack.append(node)
    return roots


def _node(
    number: str | None, title: str | None, level: int, start: int, end: int, own_end: int
) -> dict[str, Any]:
    return {
        "number": number,
        "title": title,
        "level": level,
        "start": start,
        "end": end,
        "own_end": own_end,
        "children": [],
    }


def walk(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every node in document order."""
    out: list[dict[str, Any]] = []
    for n in nodes:
        out.append(n)
        out += walk(n["children"])
    return out


def path_at(nodes: list[dict[str, Any]], offset: int) -> list[str]:
    """The heading titles in force at an offset, from the top."""
    path: list[str] = []
    level = nodes
    while True:
        inside = [n for n in level if n["start"] <= offset < n["end"]]
        if not inside:
            return path
        node = inside[-1]
        if node["title"] is not None:
            path.append(node["title"])
        level = node["children"]
