"""The markdown chunker: golden files and the rules of docs/spec.md 12.6.

Golden files fix the output of `length` and `section` on the fixtures of 12.9. When
the chunker's output changes on purpose, bump `markdown.VERSION` and regenerate with
`PGR_UPDATE_GOLDEN=1 pytest tests/test_chunker.py`; a change without a version bump fails.
"""

from __future__ import annotations

import itertools
import json
import os
from pathlib import Path
from typing import Any

import pytest

from pg_retrieve.chunking import ChunkerError, chunker_version, get
from pg_retrieve.chunking.markdown import VERSION
from pg_retrieve.chunking.structure import scan
from pg_retrieve.chunking.types import Chunk, Document
from pg_retrieve.documents.parse import split_frontmatter

GOLDEN = Path(__file__).parent / "golden" / "chunker"
FIXTURES = sorted(p.name for p in GOLDEN.glob("*.md"))
SMALL = {"target_chars": 600, "max_chars": 800, "min_chars": 100, "table_inline_max": 300}
STRATEGIES = ("length", "section")


def document(name: str) -> Document:
    text = (GOLDEN / name).read_text(encoding="utf-8")
    return Document(text, name, split_frontmatter(text).body_start)


def run(doc: Document, strategy: str) -> list[Chunk]:
    return get("markdown").chunk(doc, {**SMALL, "strategy": strategy})


def as_json(chunks: list[Chunk]) -> list[dict[str, Any]]:
    return [
        {
            "seq": c.seq,
            "span": [c.char_start, c.char_end],
            "part": c.part,
            "path": list(c.heading_path),
            "text": c.text,
        }
        for c in chunks
    ]


@pytest.mark.parametrize("name", FIXTURES)
def test_golden(name: str) -> None:
    doc = document(name)
    got = {
        "chunker_version": VERSION,
        **{s: as_json(run(doc, s)) for s in STRATEGIES},
    }
    path = GOLDEN / (name[:-3] + ".json")
    if os.environ.get("PGR_UPDATE_GOLDEN"):
        path.write_text(json.dumps(got, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    expected = json.loads(path.read_text(encoding="utf-8"))
    assert expected["chunker_version"] == VERSION, "regenerate the golden files"
    assert got == expected, "the output changed: bump markdown.VERSION and regenerate"


@pytest.mark.parametrize("strategy", STRATEGIES)
@pytest.mark.parametrize("name", FIXTURES)
def test_common_rules(name: str, strategy: str) -> None:
    doc = document(name)
    chunks = run(doc, strategy)
    blocks = scan(doc.text, doc.body_start)
    assert [c.seq for c in chunks] == list(range(len(chunks)))
    for first, second in itertools.pairwise(chunks):
        assert first.char_start < second.char_start, "chunks are in document order"
    for c in chunks:
        assert c.text.strip()
        if c.part == "text":
            assert c.char_end - c.char_start <= SMALL["max_chars"] or _single_block(blocks, c)
        for b in blocks:
            if b.kind in ("code", "math", "heading") and b.end - b.start <= SMALL["max_chars"]:
                assert not (b.start < c.char_start < b.end), f"a chunk starts inside a {b.kind}"
    for b in blocks:  # every block that is not removed is in some chunk (coverage)
        if b.kind in ("image",):
            continue
        covered = any(c.char_start <= b.start < c.char_end for c in chunks) or any(
            c.char_start < b.end and b.start < c.char_end for c in chunks
        )
        assert covered or b.kind == "table", f"{b.kind} at {b.start} is in no chunk"


def _single_block(blocks: Any, c: Chunk) -> bool:
    return any(b.start <= c.char_start and c.char_end <= b.end for b in blocks)


def test_sections_start_without_overlap() -> None:
    chunks = run(document("headings.md"), "length")
    for c in chunks[1:]:
        if c.text.startswith("#"):
            prev = chunks[c.seq - 1]
            assert prev.char_end == c.char_start


def test_heading_path_and_numbers() -> None:
    doc = document("headings.md")
    headings = [b for b in scan(doc.text, doc.body_start) if b.kind == "heading"]
    assert [(h.level, h.number) for h in headings][:3] == [(1, "1"), (2, "1.1"), (3, "A.1")]
    assert ("Setext title", 1) in [(h.title, h.level) for h in headings]
    assert ("Setext section", 2) in [(h.title, h.level) for h in headings]
    assert "# not a heading" not in [h.title for h in headings]
    assert any(h.number == "IV." for h in headings)


def test_tables() -> None:
    chunks = run(document("tables.md"), "length")
    tables = [c for c in chunks if c.part == "table"]
    assert tables, "the large table becomes table chunks"
    for t in tables:
        assert t.text.startswith("Table 1: Cross sections at LEP.\n| Energy | Sigma | Error |")
    text = "".join(c.text for c in chunks if c.part == "text")
    assert "| mass | 91.2 |" in text  # the small table stays inline
    assert "| ~ |" not in text  # the broken table is not indexed


def test_oversized_code_is_split_with_its_fence() -> None:
    chunks = run(document("code_math.md"), "length")
    pieces = [c for c in chunks if "value_" in c.text]
    assert len(pieces) >= 2
    assert all(p.text.startswith("```python\n") for p in pieces)
    assert not any("Intro" in p.text for p in pieces)


def test_images_are_removed() -> None:
    text = "".join(c.text for c in run(document("images.md"), "length"))
    assert "![" not in text
    assert "fig1.png" not in text
    assert "detector layout" in text  # alt text that is not a file name stays
    assert "x.png" not in text


def test_frontmatter_only_gives_nothing() -> None:
    assert run(document("frontmatter_only.md"), "length") == []


def test_version_follows_the_options() -> None:
    assert chunker_version("markdown", {}) == chunker_version(
        "markdown", {"strategy": "length", "target_chars": 3000}
    )
    assert chunker_version("markdown", {}) != chunker_version("markdown", {"overlap": 0.1})
    assert chunker_version("markdown", {}).startswith(f"markdown/{VERSION}/")


@pytest.mark.parametrize(
    "options",
    [{"nope": 1}, {"strategy": "semantic"}, {"min_chars": 5000}, {"overlap": 0.6}],
)
def test_bad_options(options: dict[str, Any]) -> None:
    with pytest.raises(ChunkerError):
        chunker_version("markdown", options)


def test_deterministic() -> None:
    doc = document("tables.md")
    assert run(doc, "length") == run(doc, "length")
