"""Embedding backends the service can call (docs/spec.md 1.6, 14.3).

The service holds one embedder per configured model it can call. An index's documents
are embedded by the server only when an embedder exists for the index's model with the
fingerprint the index stored (10.3); otherwise a worker posts the vectors (10.4).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from pg_retrieve.config import Config


class EmbeddingError(RuntimeError):
    """The endpoint refused, timed out or returned something unusable."""


class Embedder(Protocol):
    fingerprint: str
    dimension: int
    batch_size: int
    document_prefix: str

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One vector per text, in order. The caller has added the prefixes."""
        ...


def build(config: Config) -> dict[str, Embedder]:
    """Embedders for the configured models; the `openai` backend is not built yet."""
    return {}
