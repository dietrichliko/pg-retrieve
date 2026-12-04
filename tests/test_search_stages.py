"""Expansion, protection, leg weights and rerank through `POST /search` (13.3, 13.6, 13.8)."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_search_legs import MODEL, corpus, embedders, search  # noqa: F401

from pg_retrieve.chat import Answer, ChatError

pytestmark = pytest.mark.db

EXPANSION = "lex: charm lifetime\nvec: how long does the charm quark live\nhyde: Charm lives."


class FakeChat:
    """Expands with fixed lines; judges passages about `relevant` words as relevant."""

    name = "small"

    def __init__(self) -> None:
        self.expansion = EXPANSION
        self.relevant = ("charm",)
        self.no_logprobs: tuple[str, ...] = ()  # passages with these words get none
        self.fail = False
        self.calls: list[str] = []

    async def complete(self, system: str, user: str, **kw: Any) -> Answer:
        self.calls.append("rerank" if kw.get("top_logprobs") else "expand")
        if self.fail:
            raise ChatError("down")
        if not kw.get("top_logprobs"):
            return Answer(self.expansion, None)
        passage = user.split("Passage:", 1)[1].lower()
        if any(w in passage for w in self.no_logprobs):
            return Answer("yes", None)
        if any(w in passage for w in self.relevant):
            return Answer("Yes", [("Yes", -0.01), ("no", -5.0)])
        return Answer("no", [("no", -0.01), ("Yes", -5.0)])


@pytest.fixture
def fake() -> FakeChat:
    return FakeChat()


@pytest.fixture
def chats(fake: FakeChat) -> dict[str, Any]:
    return {"small": fake}


@pytest.fixture
def config_overrides() -> dict[str, Any]:
    chat = {"backend": "openai", "endpoint": "gw", "model": "gemma"}
    return {
        "models": {
            "endpoints": {"gw": {"base_url": "http://unused"}},
            "embedding": {"bow": MODEL},
            "chat": {"small": chat},
        },
        "index": {
            "defaults": {"embedding": "bow", "normaliser": "physics", "lexicon": "physics@latest"}
        },
        "search": {"expand": {"model": "small"}, "rerank": {"model": "small"}},
    }


def test_expansion(client: TestClient, corpus: str, fake: FakeChat) -> None:  # noqa: F811
    body = search(client, corpus, query="lifetime", expand=True).json()
    assert body["stages"]["expansion"] == "ok"
    assert body["expansion_prompt"] == {"name": "expand_default", "version": 1}
    lex = {(q["text"], q["source"], q["expanded"]) for q in body["queries"]["lex"]}
    assert lex == {("lifetime", "original", False), ("charm lifetime", "lex", True)}
    vec = [q["text"] for q in body["queries"]["vec"]]
    assert vec == ["lifetime", "how long does the charm quark live"]  # hyde is off
    assert body["protect"] == 0
    search(client, corpus, query="lifetime", expand=True)
    assert fake.calls == ["expand"]  # the second search used the cache

    fake.fail = True
    body = search(client, corpus, query="charm", expand=True).json()
    assert body["stages"]["expansion"] == "failed"
    assert [q["text"] for q in body["queries"]["lex"]] == ["charm"]
    assert body["hits"]
    body = search(client, corpus, query="charm", lex=["charm"], expand=True).json()
    assert body["stages"]["expansion"] == "off"
    assert search(client, corpus, query="charm").json()["stages"]["expansion"] == "off"


def test_protect_and_leg_weights(client: TestClient, corpus: str) -> None:  # noqa: F811
    fused = search(client, corpus, query="lifetime", expand=True, limit=3).json()
    plain = search(client, corpus, query="lifetime", limit=3).json()
    body = search(client, corpus, query="lifetime", expand=True, protect=1, limit=3).json()
    assert body["protect"] == 1
    top = body["hits"][0]
    assert top["scores"]["protected"] is True
    assert top["chunk_id"] == plain["hits"][0]["chunk_id"]
    assert sum("protected" in h["scores"] for h in body["hits"]) == 1
    assert {h["chunk_id"] for h in body["hits"]} <= {h["chunk_id"] for h in fused["hits"]} | {
        top["chunk_id"]
    }
    assert search(client, corpus, query="lifetime", protect=1).json()["protect"] == 0

    body = search(client, corpus, query="lifetime", leg_weights={"lex": 3}).json()
    assert body["leg_weights"] == {"lex": 3, "vec": 1}
    for bad in ({"lex": 0}, {"vec": 11}, {"other": 1}):
        r = search(client, corpus, query="lifetime", leg_weights=bad)
        assert r.status_code == 422, bad
    assert search(client, corpus, query="x", protect=51).status_code == 422


def test_rerank(client: TestClient, corpus: str, fake: FakeChat) -> None:  # noqa: F811
    off = search(client, corpus, query="lifetime quark").json()
    body = search(client, corpus, query="lifetime quark", rerank=True).json()
    assert body["stages"]["rerank"] == "ok"
    assert body["hits"][0]["doc_id"] == "charm"
    finals = [h["scores"]["final"] for h in body["hits"]]
    assert finals == sorted(finals, reverse=True)
    assert all(h["scores"]["rerank"] is not None for h in body["hits"])
    assert {h["chunk_id"] for h in body["hits"]} == {h["chunk_id"] for h in off["hits"]}

    fake.no_logprobs = ("strong",)
    body = search(client, corpus, query="quark coupling", rerank=True).json()
    plain = search(client, corpus, query="quark coupling").json()
    assert body["stages"]["rerank"] == "partial"
    assert [h["chunk_id"] for h in body["hits"]] == [h["chunk_id"] for h in plain["hits"]]
    assert all(h["scores"]["final"] == h["scores"]["rrf"] for h in body["hits"])
    scored = {h["doc_id"]: h["scores"]["rerank"] for h in body["hits"]}
    assert scored["alphas"] is None
    assert any(v is not None for v in scored.values())

    fake.fail = True
    body = search(client, corpus, query="charm lifetime", rerank=True).json()
    assert body["stages"]["rerank"] == "failed"
    assert body["hits"]
