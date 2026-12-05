"""Chat models for query expansion and rerank (docs/spec.md 13.3, 13.8, 14.3).

The `openai` backend calls `chat/completions` through the endpoint client the embedding
models use. `local` chat models are never built on the service; a stage whose model is
missing here reports itself `unavailable`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from pg_retrieve.config import ChatModel, Config
from pg_retrieve.embedding import EmbeddingError, endpoint
from pg_retrieve.embedding.openai import record_usage

if TYPE_CHECKING:
    from pg_retrieve.embedding.openai import Endpoint


class ChatError(RuntimeError):
    """The call failed or its answer has the wrong shape."""


@dataclass(frozen=True)
class Answer:
    text: str
    top_logprobs: list[tuple[str, float]] | None  # of the first token, when asked for


class Chat(Protocol):
    name: str

    async def complete(
        self,
        system: str,
        user: str,
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
        top_logprobs: int | None = None,
    ) -> Answer:
        """One answer; `None` takes the model entry's value."""
        ...


class OpenAIChat:
    def __init__(self, name: str, spec: ChatModel, ep: Endpoint) -> None:
        self.name = name
        self.spec = spec
        self.endpoint = ep

    async def complete(
        self,
        system: str,
        user: str,
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
        top_logprobs: int | None = None,
    ) -> Answer:
        body: dict[str, Any] = {
            **self.spec.extra_body,
            "model": self.spec.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "max_tokens": max_tokens or self.spec.max_tokens,
            "temperature": self.spec.temperature if temperature is None else temperature,
        }
        if top_logprobs:
            body["logprobs"] = True
            body["top_logprobs"] = top_logprobs
        with self.endpoint.model_span("chat", self.spec.model) as span:
            span.set_attribute("gen_ai.request.max_tokens", body["max_tokens"])
            span.set_attribute("gen_ai.request.temperature", body["temperature"])
            if self.endpoint.capture:  # content capture is opt-in (15.5)
                span.set_attribute("gen_ai.input.messages", json.dumps(body["messages"]))
            try:
                out = await self.endpoint.post("chat/completions", body)
            except EmbeddingError as exc:  # the endpoint client's errors
                raise ChatError(str(exc)) from exc
            record_usage(span, out)
            try:
                choice = out["choices"][0]
                text = choice["message"].get("content") or ""
                if not isinstance(text, str):
                    raise TypeError("content is not text")
            except (KeyError, IndexError, TypeError, AttributeError) as exc:
                raise ChatError(f"{self.name}: unexpected response shape") from exc
            if self.endpoint.capture:
                answer = [{"role": "assistant", "content": text}]
                span.set_attribute("gen_ai.output.messages", json.dumps(answer))
            return Answer(text, _first_top_logprobs(choice) if top_logprobs else None)


def _first_top_logprobs(choice: Any) -> list[tuple[str, float]] | None:
    try:
        first = choice["logprobs"]["content"][0]
        return [(str(t["token"]), float(t["logprob"])) for t in first["top_logprobs"]]
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def build(
    config: Config,
    env: Mapping[str, str] | None = None,
    endpoints: dict[str, Endpoint] | None = None,
) -> dict[str, Chat]:
    """One client per `openai` chat model, on the shared endpoint clients."""
    shared = endpoints if endpoints is not None else {}
    out: dict[str, Chat] = {}
    for name, spec in config.models.chat.items():
        if spec.backend != "openai":
            continue
        assert spec.endpoint is not None  # checked by the configuration
        out[name] = OpenAIChat(name, spec, endpoint(config, spec.endpoint, shared, env))
    return out
