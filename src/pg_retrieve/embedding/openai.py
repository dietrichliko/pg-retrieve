"""The `openai` embedding backend: any OpenAI-compatible `/embeddings` route (14.3).

One HTTP client and one concurrency limit per endpoint, shared by its models. The
client adds no prefixes; callers do (CLAUDE.md "Task prompts").
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Sequence
from typing import Any

import httpx

from pg_retrieve.config import EmbeddingModel, EndpointConfig
from pg_retrieve.embedding.errors import EmbeddingError, PermanentEmbeddingError

CHECK_TEXT = "pg-retrieve start-up check"
USER_AGENT = "pg-retrieve"


class Endpoint:
    """An HTTP client for one endpoint, with its limit on requests in flight."""

    def __init__(
        self,
        name: str,
        cfg: EndpointConfig,
        api_key: str | None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        headers = {"User-Agent": USER_AGENT}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self.name = name
        self.client = httpx.AsyncClient(
            base_url=cfg.base_url.rstrip("/") + "/",
            headers=headers,
            timeout=cfg.timeout_ms / 1000,
            transport=transport,
        )
        self.limit = asyncio.Semaphore(cfg.max_concurrency)

    async def post(self, path: str, body: dict[str, Any]) -> Any:
        return await self._send("POST", path, body)

    async def get(self, path: str) -> Any:
        return await self._send("GET", path, None)

    async def _send(self, method: str, path: str, body: dict[str, Any] | None) -> Any:
        async with self.limit:
            try:
                r = await self.client.request(method, path, json=body)
            except httpx.TimeoutException as exc:
                raise EmbeddingError(f"{self.name}: timed out") from exc
            except httpx.HTTPError as exc:
                raise EmbeddingError(f"{self.name}: {type(exc).__name__}") from exc
        if r.status_code == 429 or r.status_code >= 500:
            raise EmbeddingError(f"{self.name}: HTTP {r.status_code}")
        if r.status_code >= 400:
            # the request itself is wrong (unknown model, input too long): no retry helps
            raise PermanentEmbeddingError(f"{self.name}: HTTP {r.status_code}: {_brief(r)}")
        try:
            return r.json()
        except ValueError as exc:
            raise EmbeddingError(f"{self.name}: the response is not JSON") from exc

    async def aclose(self) -> None:
        await self.client.aclose()


def _brief(r: httpx.Response) -> str:
    """The endpoint's error message, short; never the request, which holds content."""
    try:
        err = r.json().get("error")
        msg = err.get("message") if isinstance(err, dict) else err
        return str(msg)[:200]
    except (ValueError, AttributeError):
        return r.text[:200]


class OpenAIEmbedder:
    def __init__(self, name: str, spec: EmbeddingModel, endpoint: Endpoint) -> None:
        self.name = name
        self.spec = spec
        self.endpoint = endpoint
        self.fingerprint = spec.fingerprint
        self.dimension = spec.dimension
        self.batch_size = spec.batch_size
        self.document_prefix = spec.document_prefix
        self.query_prefix = spec.query_prefix
        self.available = True
        self.status = "unchecked"

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        out = await self.endpoint.post(
            "embeddings",
            {"model": self.spec.model, "input": list(texts), "encoding_format": "float"},
        )
        try:
            data = sorted(out["data"], key=lambda d: d["index"])
            vectors = [[float(x) for x in d["embedding"]] for d in data]
        except (KeyError, TypeError, ValueError) as exc:
            raise PermanentEmbeddingError(f"{self.name}: unexpected response shape") from exc
        if len(vectors) != len(texts):
            raise PermanentEmbeddingError(
                f"{self.name}: {len(vectors)} vectors for {len(texts)} inputs"
            )
        for v in vectors:
            if len(v) != self.dimension:
                raise PermanentEmbeddingError(
                    f"{self.name}: a vector of {len(v)} dimensions, configured {self.dimension}"
                )
        return [_unit(v) for v in vectors] if self.spec.normalise else vectors

    async def check(self) -> None:
        """The start-up checks of 14.3: listed by the endpoint, and the dimension."""
        try:
            listed = await self.endpoint.get("models")
            ids = {m.get("id") for m in listed.get("data", []) if isinstance(m, dict)}
        except (EmbeddingError, AttributeError):
            ids = None
        try:
            await self.embed([CHECK_TEXT])
        except PermanentEmbeddingError as exc:
            self.available = False
            self.status = f"degraded: {exc}"
            return
        except EmbeddingError as exc:
            self.status = f"degraded: unreachable ({exc})"  # a warning only (14.3)
            return
        if ids is not None and self.spec.model not in ids:
            self.status = "degraded: not listed by GET /models"
            return
        self.status = "ok"


def _unit(v: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in v))
    return v if norm == 0 else [x / norm for x in v]
