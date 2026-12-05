"""Query expansion by a chat model: typed `lex`, `vec` and `hyde` lines (docs/spec.md 13.3)."""

from __future__ import annotations

import asyncio
import re
from collections import OrderedDict
from dataclasses import dataclass, field

from opentelemetry import trace

from pg_retrieve.chat import Chat, ChatError
from pg_retrieve.config import ExpandConfig, Prompt

_LINE = re.compile(r"^\s*(lex|vec|hyde)\s*:\s*(.*?)\s*$", re.I)
MAX_QUERY = 1000
MAX_HYDE = 4000


class ExpansionError(RuntimeError):
    """The model failed, timed out or gave no usable line."""


@dataclass(frozen=True)
class Expansion:
    lex: list[str] = field(default_factory=list)
    vec: list[str] = field(default_factory=list)
    hyde: str | None = None


def parse(answer: str, cfg: ExpandConfig) -> Expansion:
    """The typed lines within the limits; raises ExpansionError when none is usable."""
    lex: list[str] = []
    vec: list[str] = []
    hyde: str | None = None
    for line in answer.splitlines():
        m = _LINE.match(line)
        if m is None or not m.group(2):
            continue
        kind, text = m.group(1).lower(), m.group(2)
        if kind == "hyde":
            if cfg.hyde and hyde is None and len(text) <= MAX_HYDE:
                hyde = text
            continue
        target, limit = (lex, cfg.max_lex) if kind == "lex" else (vec, cfg.max_vec)
        if len(target) < limit and len(text) <= MAX_QUERY and text not in target:
            target.append(text)
    if not lex and not vec:
        raise ExpansionError("the answer has no lex or vec line")
    return Expansion(lex, vec, hyde)


class Expander:
    """Expansions with an in-process cache of the raw answers (13.10)."""

    def __init__(self, size: int) -> None:
        self.size = size
        self.cache: OrderedDict[tuple[str, str, str, int, str], str] = OrderedDict()

    async def expand(
        self, model: Chat, prompt_name: str, prompt: Prompt, query: str, cfg: ExpandConfig
    ) -> Expansion:
        key = (cfg.backend, model.name, prompt_name, prompt.version, query)
        answer = self.cache.get(key)
        trace.get_current_span().set_attribute("pg_retrieve.cache_hit", answer is not None)
        if answer is None:
            try:
                async with asyncio.timeout(cfg.timeout_ms / 1000):
                    answer = (await model.complete(prompt.text, query)).text
            except TimeoutError as exc:
                raise ExpansionError("timed out") from exc
            except ChatError as exc:
                raise ExpansionError(str(exc)) from exc
            result = parse(answer, cfg)  # only usable answers are cached
            if self.size:
                self.cache[key] = answer
                while len(self.cache) > self.size:
                    self.cache.popitem(last=False)
            return result
        self.cache.move_to_end(key)
        return parse(answer, cfg)
