"""Types shared by chunkers (docs/spec.md 12.2)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


class ChunkerError(ValueError):
    """Options or input a chunker cannot work with."""


@dataclass(frozen=True)
class Document:
    text: str  # the stored text, frontmatter included
    title: str
    body_start: int  # where the text after the frontmatter begins


@dataclass(frozen=True)
class Chunk:
    seq: int  # 0, 1, 2 ... in document order
    char_start: int  # span in the stored text, end exclusive
    char_end: int
    part: Literal["text", "table"]
    heading_path: tuple[str, ...]  # heading titles from the top, at char_start
    text: str  # the text to index (12.7), not always the raw slice
