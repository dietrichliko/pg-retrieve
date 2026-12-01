"""Embedding backends the service can call (docs/spec.md 1.6, 14.3).

The service holds one embedder per configured `openai` model. An index's documents are
embedded by the server only when an available embedder exists for the index's model
with the fingerprint the index stored (10.3); otherwise a worker posts the vectors
(10.4). The `local` backend runs on workers only and is never built here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Protocol

from pg_retrieve.config import Config, read_secret
from pg_retrieve.embedding.errors import EmbeddingError, PermanentEmbeddingError


class Embedder(Protocol):
    fingerprint: str
    dimension: int
    batch_size: int
    document_prefix: str
    query_prefix: str
    available: bool  # False after a failed start-up check (14.3)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One vector per text, in order. The caller has added the prefixes."""
        ...


def build(config: Config, env: Mapping[str, str] | None = None) -> dict[str, Embedder]:
    """One embedder per `openai` embedding model, sharing a client per endpoint."""
    from pg_retrieve.embedding.openai import Endpoint, OpenAIEmbedder

    endpoints: dict[str, Endpoint] = {}
    out: dict[str, Embedder] = {}
    for name, spec in config.models.embedding.items():
        if spec.backend != "openai":
            continue
        assert spec.endpoint is not None  # checked by the configuration
        if spec.endpoint not in endpoints:
            cfg = config.models.endpoints[spec.endpoint]
            key = read_secret(cfg.api_key_secret, env) if cfg.api_key_secret else None
            endpoints[spec.endpoint] = Endpoint(spec.endpoint, cfg, key)
        out[name] = OpenAIEmbedder(name, spec, endpoints[spec.endpoint])
    return out


async def close(embedders: Mapping[str, Embedder]) -> None:
    """Close the HTTP clients of built embedders, each endpoint once."""
    seen = set()
    for e in embedders.values():
        endpoint = getattr(e, "endpoint", None)
        if endpoint is not None and id(endpoint) not in seen:
            seen.add(id(endpoint))
            await endpoint.aclose()


__all__ = ["Embedder", "EmbeddingError", "PermanentEmbeddingError", "build", "close"]
