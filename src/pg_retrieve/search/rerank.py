"""Rerank of the fused candidates by a chat model's yes/no logprobs (docs/spec.md 13.8)."""

from __future__ import annotations

import asyncio
import math
import re
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from opentelemetry import trace

from pg_retrieve.chat import Chat, ChatError
from pg_retrieve.config import Prompt, RerankConfig

TOP_LOGPROBS = 5
_SENTENCE_END = re.compile(r"[.!?](?=\s)|\n\n")


@dataclass(frozen=True)
class Candidate:
    chunk_id: str
    context: str  # title and heading path (12.8)
    text: str


@dataclass(frozen=True)
class Outcome:
    status: Literal["ok", "partial", "failed"]
    scores: list[float | None]  # per candidate, in the given order


def yes_probability(top: Sequence[tuple[str, float]] | None) -> float | None:
    """p(yes) / (p(yes) + p(no)) over the spellings of each answer; None when neither."""
    if not top:
        return None
    yes = sum(math.exp(lp) for t, lp in top if t.strip().lower() == "yes")
    no = sum(math.exp(lp) for t, lp in top if t.strip().lower() == "no")
    if yes + no == 0:
        return None
    return yes / (yes + no)


def cut_text(text: str, limit: int) -> str:
    """At most `limit` characters, back to a sentence end in the second half if any."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    ends = [m.end() for m in _SENTENCE_END.finditer(head) if m.end() >= limit // 2]
    if ends:
        return head[: ends[-1]].rstrip()
    space = head.rfind(" ")
    return head[:space] if space > 0 else head


def user_message(query: str, c: Candidate, max_chars: int) -> str:
    return f"Query: {query}\n\nPassage:\n{c.context}\n{cut_text(c.text, max_chars)}"


class Reranker:
    """Scores with an in-process cache (13.10)."""

    def __init__(self, size: int) -> None:
        self.size = size
        self.cache: OrderedDict[tuple[str, str, str, int, str, str], float] = OrderedDict()

    async def score(
        self,
        model: Chat,
        prompt_name: str,
        prompt: Prompt,
        query: str,
        candidates: Sequence[Candidate],
        cfg: RerankConfig,
    ) -> Outcome:
        scores: list[float | None] = [None] * len(candidates)
        todo: list[int] = []
        for i, c in enumerate(candidates):
            key = (cfg.backend, model.name, prompt_name, prompt.version, query, c.chunk_id)
            if key in self.cache:
                self.cache.move_to_end(key)
                scores[i] = self.cache[key]
            else:
                todo.append(i)
        trace.get_current_span().set_attribute(
            "pg_retrieve.cache_hits", len(candidates) - len(todo)
        )
        gate = asyncio.Semaphore(cfg.concurrency)

        async def one(i: int) -> None:
            c = candidates[i]
            async with gate:
                try:
                    answer = await model.complete(
                        prompt.text,
                        user_message(query, c, cfg.max_chars),
                        max_tokens=1,
                        temperature=0.0,
                        top_logprobs=TOP_LOGPROBS,
                    )
                except ChatError:
                    return
            p = yes_probability(answer.top_logprobs)
            if p is None:
                return
            scores[i] = p
            if self.size:
                key = (cfg.backend, model.name, prompt_name, prompt.version, query, c.chunk_id)
                self.cache[key] = p
                while len(self.cache) > self.size:
                    self.cache.popitem(last=False)

        tasks = [asyncio.create_task(one(i)) for i in todo]
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=cfg.timeout_ms / 1000)
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        n = sum(s is not None for s in scores)
        status: Literal["ok", "partial", "failed"] = (
            "ok" if n == len(scores) else ("partial" if n else "failed")
        )
        return Outcome(status, scores)


def blend(rrf: Sequence[float], rerank: Sequence[float], cfg: RerankConfig) -> list[float]:
    """The final score per candidate, in candidate order (13.8)."""
    if cfg.blend == "replace":
        return list(rerank)
    top = max(rrf, default=0.0) or 1.0
    out: list[float] = []
    for pos, (r, s) in enumerate(zip(rrf, rerank, strict=True), start=1):
        beta = next(w for limit, w in cfg.position_weights if limit is None or pos <= limit)
        out.append((1 - beta) * s + beta * r / top)
    return out
