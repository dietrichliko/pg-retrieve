"""Chunkers, shared by the server and the workers (docs/spec.md 12).

There is no second implementation: a worker chunks with this module, and a batch whose
`chunker_version` differs from the index's is rejected (10.4).
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Any, Protocol

from pg_retrieve.chunking import markdown
from pg_retrieve.chunking.types import Chunk, ChunkerError, Document
from pg_retrieve.client.hashing import canonical_json


class Chunker(Protocol):
    name: str
    version: str

    def chunk(
        self, doc: Document, options: Mapping[str, Any], embed: Any = None
    ) -> list[Chunk]: ...


CHUNKERS: dict[str, Chunker] = {markdown.NAME: markdown.MarkdownChunker()}


def get(name: str) -> Chunker:
    try:
        return CHUNKERS[name]
    except KeyError:
        raise ChunkerError(f"unknown chunker {name!r}") from None


def effective_options(name: str, options: Mapping[str, Any]) -> dict[str, Any]:
    if name == markdown.NAME:
        return markdown.effective_options(options)
    return dict(options)


def chunker_version(name: str, options: Mapping[str, Any]) -> str:
    """`<name>/<version>/<8 hex of the options>` with defaults filled in (12.2)."""
    effective = effective_options(name, options)
    digest = hashlib.sha256(canonical_json(effective).encode()).hexdigest()[:8]
    return f"{name}/{get(name).version}/{digest}"


__all__ = [
    "CHUNKERS",
    "Chunk",
    "Chunker",
    "ChunkerError",
    "Document",
    "chunker_version",
    "effective_options",
    "get",
]
