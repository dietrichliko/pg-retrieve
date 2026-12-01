"""The `openai` embedding backend against a mocked endpoint (docs/spec.md 14.3)."""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from pg_retrieve import embedding
from pg_retrieve.config import Config, EmbeddingModel, EndpointConfig
from pg_retrieve.embedding import EmbeddingError, PermanentEmbeddingError
from pg_retrieve.embedding.openai import Endpoint, OpenAIEmbedder

SPEC: dict[str, Any] = {
    "backend": "openai",
    "endpoint": "gw",
    "model": "emb-model",
    "repository": "test/emb",
    "revision": "1",
    "dimension": 3,
    "max_input_tokens": 2048,
    "document_prefix": "doc: ",
}

Handler = Callable[[httpx.Request], httpx.Response]


def embedder(handler: Handler, **spec: Any) -> OpenAIEmbedder:
    cfg = EndpointConfig(base_url="http://gw.test/v1", max_concurrency=2)
    endpoint = Endpoint("gw", cfg, "sekret", transport=httpx.MockTransport(handler))
    return OpenAIEmbedder("emb", EmbeddingModel.model_validate({**SPEC, **spec}), endpoint)


def vectors_for(request: httpx.Request, dim: int = 3) -> httpx.Response:
    body = json.loads(request.content)
    data = [
        {"index": i, "embedding": ([float(i + 1), 1.0] + [0.0] * dim)[:dim]}
        for i in range(len(body["input"]))
    ]
    return httpx.Response(200, json={"data": list(reversed(data)), "usage": {}})


def models_ok(request: httpx.Request) -> httpx.Response | None:
    if request.url.path.endswith("/models"):
        return httpx.Response(200, json={"data": [{"id": "emb-model"}]})
    return None


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_embed_sends_the_request_and_orders_and_normalises() -> None:
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        return vectors_for(r)

    out = run(embedder(handler).embed(["a", "b"]))
    req = seen[0]
    assert str(req.url) == "http://gw.test/v1/embeddings"
    assert req.headers["authorization"] == "Bearer sekret"
    assert json.loads(req.content) == {
        "model": "emb-model",
        "input": ["a", "b"],
        "encoding_format": "float",
    }
    assert out[0] == pytest.approx([1 / math.sqrt(2), 1 / math.sqrt(2), 0.0])  # by index
    assert out[1] == pytest.approx([2 / math.sqrt(5), 1 / math.sqrt(5), 0.0])
    raw = run(embedder(handler, normalise=False).embed(["a"]))
    assert raw == [[1.0, 1.0, 0.0]]


@pytest.mark.parametrize(
    ("status", "permanent"), [(429, False), (503, False), (400, True), (401, True)]
)
def test_http_errors(status: int, permanent: bool) -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": {"message": "nope"}})

    with pytest.raises(EmbeddingError) as info:
        run(embedder(handler).embed(["a"]))
    assert isinstance(info.value, PermanentEmbeddingError) is permanent


def test_timeouts_and_bad_output() -> None:
    def timeout(r: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=r)

    with pytest.raises(EmbeddingError) as info:
        run(embedder(timeout).embed(["a"]))
    assert not isinstance(info.value, PermanentEmbeddingError)
    with pytest.raises(PermanentEmbeddingError, match="dimensions"):
        run(embedder(lambda r: vectors_for(r, dim=4)).embed(["a"]))
    with pytest.raises(PermanentEmbeddingError, match="shape"):
        run(embedder(lambda r: httpx.Response(200, json={"x": 1})).embed(["a"]))


def test_check() -> None:
    ok = embedder(lambda r: models_ok(r) or vectors_for(r))
    run(ok.check())
    assert (ok.status, ok.available) == ("ok", True)

    wrong_dim = embedder(lambda r: models_ok(r) or vectors_for(r, dim=4))
    run(wrong_dim.check())
    assert not wrong_dim.available
    assert "dimensions" in wrong_dim.status

    def unlisted(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "other"}]})
        return vectors_for(r)

    e = embedder(unlisted)
    run(e.check())
    assert e.status.startswith("degraded: not listed")

    def down(r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=r)

    e = embedder(down)
    run(e.check())
    assert e.available  # unreachable is a warning only
    assert "unreachable" in e.status


def test_build_reads_the_secret_and_shares_endpoints() -> None:
    config = Config.model_validate(
        {
            "models": {
                "endpoints": {"gw": {"base_url": "http://gw.test/v1", "api_key_secret": "K"}},
                "embedding": {
                    "a": SPEC,
                    "b": {**SPEC, "model": "other"},
                    "loc": {**SPEC, "backend": "local", "endpoint": None},
                },
            }
        }
    )
    built = embedding.build(config, {"K": "from-env"})
    assert sorted(built) == ["a", "b"]
    a, b = built["a"], built["b"]
    assert isinstance(a, OpenAIEmbedder)
    assert isinstance(b, OpenAIEmbedder)
    assert a.endpoint is b.endpoint
    assert a.endpoint.client.headers["authorization"] == "Bearer from-env"
    run(embedding.close(built))
    assert a.endpoint.client.is_closed
