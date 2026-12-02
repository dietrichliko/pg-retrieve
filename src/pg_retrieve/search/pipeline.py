"""A search request from scope to results (docs/spec.md 11.3, 13).

Stages built so far: scope (13.2), query plan without expansion (13.3), the lexical and
vector legs (13.4, 13.5), fusion and the cut (13.6), and results (13.9). Expansion, hit
expansion and rerank report `unavailable` when asked for.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from opentelemetry import trace
from psycopg import AsyncConnection
from psycopg.errors import QueryCanceled
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, ConfigDict, Field, model_validator

from pg_retrieve.auth.model import Caller
from pg_retrieve.config import Config
from pg_retrieve.embedding import Embedder
from pg_retrieve.embedding.errors import EmbeddingError
from pg_retrieve.indexes.store import Index, normaliser_for
from pg_retrieve.search import fusion, legs, lexquery
from pg_retrieve.search import scope as scope_mod
from pg_retrieve.search.fusion import Fused, RankedList
from pg_retrieve.search.scope import ScopeError, Target

QueryText = Annotated[str, Field(min_length=1, max_length=1000)]
Status = Literal["off", "ok", "partial", "failed", "unavailable"]


class SearchError(ScopeError):
    """A request the pipeline cannot answer; carries the HTTP status."""


class SearchRequest(BaseModel):
    """The body of `POST /search` and the MCP `search` tool (4.4, 11.3, 13.1)."""

    model_config = ConfigDict(extra="forbid")

    query: QueryText | None = None
    lex: list[QueryText] = Field(default_factory=list, max_length=4)
    vec: list[QueryText] = Field(default_factory=list, max_length=4)
    hyde: str | None = Field(None, min_length=1, max_length=4000)
    collections: list[str] | None = None
    filters: dict[str, Any] | None = None
    index: str | None = None
    mode: Literal["lex", "vec", "hybrid"] = "hybrid"
    expand: bool | None = None
    rerank: bool | None = None
    expand_hits: bool = False
    lex_ranker: Literal["ts_rank_cd", "bm25"] | None = None
    explain: bool = False
    limit: int = Field(10, ge=1)
    max_per_doc: int | None = Field(None, ge=1)
    fields: list[str] = Field(default_factory=list)
    text: Literal["snippet", "full"] = "snippet"

    @model_validator(mode="after")
    def _some_query(self) -> SearchRequest:
        if not (self.query or self.lex or self.vec):
            raise ValueError("at least one of query, lex, vec is required")
        return self


@dataclass(frozen=True)
class Context:
    """What the pipeline needs from the service, built once per process."""

    config: Config
    pool: AsyncConnectionPool
    embedders: Mapping[str, Embedder]
    vectors: legs.QueryVectors
    tracer: trace.Tracer


# query plan (13.3) --------------------------------------------------------------------------


@dataclass(frozen=True)
class Planned:
    text: str
    weight: float
    source: Literal["original", "lex", "vec", "hyde"]

    def out(self) -> dict[str, Any]:
        return {"text": self.text, "weight": self.weight, "source": self.source}


def plan(req: SearchRequest, config: Config) -> tuple[list[Planned], list[Planned]]:
    """The lexical and the vector queries, with their fusion weights."""
    lex: list[Planned] = []
    vec: list[Planned] = []
    if req.query:
        w = config.search.original_weight
        lex.append(Planned(req.query, w, "original"))
        vec.append(Planned(req.query, w, "original"))
    lex += [Planned(t, 1.0, "lex") for t in req.lex]
    vec += [Planned(t, 1.0, "vec") for t in req.vec]
    if req.hyde:
        vec.append(Planned(req.hyde, 1.0, "hyde"))
    if req.mode == "lex":
        vec = []
    elif req.mode == "vec":
        lex = []
    if not lex and not vec:
        raise SearchError(422, "nothing_to_search", f"no query goes to the legs of mode {req.mode}")
    return _dedupe(lex), _dedupe(vec)


def _dedupe(queries: list[Planned]) -> list[Planned]:
    """One query per text (a hyde passage apart), with the larger weight."""
    best: dict[tuple[str, bool], Planned] = {}
    for q in queries:
        key = (q.text, q.source == "hyde")
        if key not in best or q.weight > best[key].weight:
            best[key] = q
    return list(best.values())


# the search ---------------------------------------------------------------------------------


_Job = Callable[[AsyncConnection[Any]], Awaitable[legs.LegResult]]


@dataclass
class _VecState:
    vectors: dict[str, dict[Planned, list[float]]]  # fingerprint -> query -> vector
    unavailable: dict[str, str]  # collection -> reason


async def search(
    ctx: Context, conn: AsyncConnection[Any], who: Caller, req: SearchRequest
) -> dict[str, Any]:
    cfg = ctx.config.search
    if req.limit > cfg.limit_max:
        raise SearchError(422, "invalid", f"limit is at most {cfg.limit_max}")
    with ctx.tracer.start_as_current_span("search") as span:
        try:
            async with asyncio.timeout(cfg.timeout_ms / 1000):
                out = await _search(ctx, conn, who, req)
        except TimeoutError as exc:
            raise SearchError(503, "search_timeout", "the search took too long") from exc
        span.set_attribute("pg_retrieve.search.mode", req.mode)
        span.set_attribute("pg_retrieve.search.lex_queries", len(out["queries"]["lex"]))
        span.set_attribute("pg_retrieve.search.vec_queries", len(out["queries"]["vec"]))
        span.set_attribute("pg_retrieve.search.hits", [h["chunk_id"] for h in out["hits"]])
        ctx_span = span.get_span_context()
        out["trace_id"] = format(ctx_span.trace_id, "032x") if ctx_span.is_valid else None
    return out


async def _search(
    ctx: Context, conn: AsyncConnection[Any], who: Caller, req: SearchRequest
) -> dict[str, Any]:
    config = ctx.config
    cfg = config.search
    timings: dict[str, float] = {}
    clock = time.perf_counter()

    def lap(name: str) -> None:
        nonlocal clock
        now = time.perf_counter()
        timings[name] = round((now - clock) * 1000, 1)
        clock = now

    sc = await scope_mod.resolve(conn, who, req.collections, req.index, req.filters)
    _check_fields(req.fields, sc.targets)
    lex_q, vec_q = plan(req, config)
    ranker = req.lex_ranker or config.lexical.ranker
    lap("scope")

    vs = await _embed(ctx, sc.targets, vec_q)
    lap("embed")

    jobs: list[tuple[fusion.Leg, Planned, Target, _Job]] = []
    for t in sc.targets:
        if lex_q:
            norm = await normaliser_for(conn, t.index)
            for q in lex_q:
                lq = lexquery.build(norm, q.text)
                jobs.append(("lex", q, t, _lex_job(config, t.index, lq, sc.filter, ranker)))
        fp = t.index.fingerprint
        if vec_q and t.collection not in vs.unavailable and fp is not None:
            for q in vec_q:
                qv = vs.vectors[fp][q]
                jobs.append(("vec", q, t, _vec_job(config, t.index, qv, sc.filter)))
    results = await _run(ctx, jobs)
    lap("legs")

    lists: list[RankedList] = []
    cut_short: list[dict[str, str]] = []
    notes: list[str] = []
    for (leg, q, t, _), res in zip(jobs, results, strict=True):
        lists.append(RankedList(leg, q.text, t.collection, q.weight, res.hits))
        if res.cut_short:
            cut_short.append({"collection": t.collection, "query": q.text})
        notes += [n for n in res.notes if n not in notes]
    if not lists and vs.unavailable:
        raise SearchError(503, "model_unavailable", "no list could run", problems=vs.unavailable)
    max_per_doc = req.max_per_doc or cfg.max_per_doc
    candidates = fusion.cut(
        fusion.fuse(lists, cfg.rrf.k, cfg.rrf.top_bonus), max_per_doc, max(cfg.fuse_k, req.limit)
    )
    lap("fuse")

    final = candidates[: req.limit]  # rerank and hit expansion go between (13.7, 13.8)
    hits = await _hits(conn, final, req, ranker if lex_q else None, lex_q, cfg.snippet_chars)
    lap("results")
    timings["total"] = round(sum(timings.values()), 1)

    vec_status: Status = "off"
    if vec_q and sc.targets:
        ran = len(sc.targets) - len(vs.unavailable)
        vec_status = "ok" if not vs.unavailable else ("partial" if ran else "failed")
    expanding = req.expand if req.expand is not None else cfg.expand.enabled
    agent = bool(req.lex or req.vec)
    reranking = req.rerank if req.rerank is not None else cfg.rerank.enabled
    return {
        "hits": hits,
        "indexes": {
            t.collection: {"index": t.index.name, "fingerprint": t.index.fingerprint}
            for t in sc.targets
        },
        "queries": {"lex": [q.out() for q in lex_q], "vec": [q.out() for q in vec_q]},
        "legs": {"lex": "ok" if lex_q and sc.targets else "off", "vec": vec_status},
        "vector_unavailable": vs.unavailable,
        "cut_short": cut_short,
        "lex_ranker": ranker if lex_q else None,
        "lex_stats_at": None,  # BM25 statistics (6.5) are not built yet
        "stages": {
            "expansion": "unavailable" if expanding and not agent else "off",
            "hit_expansion": "unavailable" if req.expand_hits else "off",
            "rerank": "unavailable" if reranking else "off",
        },
        "notes": notes,
        "timings_ms": timings,
    }


def _check_fields(names: list[str], targets: list[Target]) -> None:
    declared = {f for t in targets for f in t.profile.get("fields", {})} | {"source"}
    unknown = [n for n in names if n not in declared]
    if unknown:
        raise SearchError(
            422, "invalid_field", f"not declared in the collections searched: {', '.join(unknown)}"
        )


async def _embed(ctx: Context, targets: list[Target], queries: list[Planned]) -> _VecState:
    """The query vectors per fingerprint; collections whose model cannot embed are noted."""
    state = _VecState({}, {})
    if not queries:
        return state
    models: dict[str, Embedder] = {}
    for t in targets:
        reason, embedder = _model(ctx, t.index)
        if embedder is None:
            state.unavailable[t.collection] = reason
        else:
            models[embedder.fingerprint] = embedder

    async def one(fp: str, e: Embedder) -> tuple[str, dict[Planned, list[float]] | str]:
        try:
            got = await asyncio.gather(
                *(ctx.vectors.get(e, q.text, passage=q.source == "hyde") for q in queries)
            )
        except EmbeddingError as exc:
            return fp, f"embedding failed: {exc}"
        return fp, dict(zip(queries, got, strict=True))

    for fp, got in await asyncio.gather(*(one(fp, e) for fp, e in models.items())):
        if isinstance(got, str):
            for t in targets:
                if t.index.fingerprint == fp:
                    state.unavailable[t.collection] = got
        else:
            state.vectors[fp] = got
    return state


def _model(ctx: Context, index: Index) -> tuple[str, Embedder | None]:
    if index.embed_model is None or index.fingerprint is None:
        return f"index {index.name} has no embedding", None
    e = ctx.embedders.get(index.embed_model)
    if e is None or not e.available:
        return f"model {index.embed_model} is not available", None
    if e.fingerprint != index.fingerprint:
        return (
            f"model {index.embed_model} no longer has the fingerprint of index {index.name}",
            None,
        )
    return "", e


def _lex_job(
    config: Config, index: Index, q: lexquery.LexQuery, predicate: Any, ranker: str
) -> _Job:
    k = config.search.lex_k

    async def run(c: AsyncConnection[Any]) -> legs.LegResult:
        return await legs.lexical(c, config, index, q, predicate, k, ranker)

    return run


def _vec_job(config: Config, index: Index, qv: list[float], predicate: Any) -> _Job:
    k = config.search.vec_k

    async def run(c: AsyncConnection[Any]) -> legs.LegResult:
        return await legs.vector(c, config, index, qv, predicate, k)

    return run


async def _run(
    ctx: Context, jobs: list[tuple[fusion.Leg, Planned, Target, _Job]]
) -> list[legs.LegResult]:
    """Every list on its own pooled connection, `search.leg_concurrency` at a time (13.10)."""
    gate = asyncio.Semaphore(ctx.config.search.leg_concurrency)

    async def one(fn: _Job) -> legs.LegResult | None:
        async with gate, ctx.pool.connection() as c:
            try:
                return await fn(c)
            except QueryCanceled:
                return None

    results = await asyncio.gather(*(one(fn) for *_, fn in jobs))
    done = [r for r in results if r is not None]
    if len(done) < len(results):
        raise SearchError(503, "search_timeout", "a search leg exceeded the database timeout")
    return done


# results (13.9) -----------------------------------------------------------------------------

_HIT = (
    "SELECT c.id, c.chunk_id, c.part, c.heading_path, c.line_start, c.line_end,"
    " c.page_start, c.page_end, c.doc_version,"
    " CASE WHEN c.doc_version = d.version"
    " THEN substr(d.text, c.char_start + 1, c.char_end - c.char_start) ELSE c.text END,"
    " d.doc_id, d.title, d.origin, d.fields, d.source, i.name"
    " FROM chunks c JOIN documents d ON d.id = c.document_id JOIN indexes i ON i.id = c.index_id"
    " WHERE c.id = ANY(%s)"
)


async def _hits(
    conn: AsyncConnection[Any],
    final: list[Fused],
    req: SearchRequest,
    ranker: str | None,
    lex_q: list[Planned],
    width: int,
) -> list[dict[str, Any]]:
    cur = await conn.execute(_HIT, ([f.row_id for f in final],))
    rows = {int(r[0]): r for r in await cur.fetchall()}
    phrases, terms = _snippet_terms([q.text for q in lex_q] + ([req.query] if req.query else []))
    out: list[dict[str, Any]] = []
    for f in final:
        r = rows[f.row_id]
        raw = str(r[9])
        hit: dict[str, Any] = {
            "chunk_id": f.chunk_id,
            "collection": f.collection,
            "doc_id": r[10],
            "title": r[11],
            "version": r[8],
            "index": r[15],
            "part": r[2],
            "heading_path": list(r[3]),
            "lines": [r[4], r[5]],
            "pages": None if r[6] is None else [r[6], r[7]],
            "origin": r[12],
        }
        if req.text == "full":
            hit["text"] = raw
        else:
            text, lines = snippet(raw, int(r[4]), phrases, terms, width)
            hit["snippet"] = {"text": text, "lines": lines}
        hit["scores"] = {
            "lex": f.lex,
            "lex_ranker": ranker if f.lex is not None else None,
            "vector": f.vector,
            "rrf": f.rrf,
            "rerank": None,
            "final": f.rrf,
        }
        if req.explain:
            hit["ranks"] = [
                {"leg": x.leg, "query": x.query, "collection": x.collection, "rank": x.rank,
                 "score": x.score}
                for x in f.ranks
            ]  # fmt: skip
        if req.fields:
            fields: dict[str, Any] = r[13] or {}
            hit["fields"] = {n: r[14] if n == "source" else fields.get(n) for n in req.fields}
        out.append(hit)
    return out


def _snippet_terms(queries: list[str]) -> tuple[list[str], list[str]]:
    phrases: list[str] = []
    terms: list[str] = []
    for text in queries:
        p = lexquery.parse(text)
        phrases += [
            x.strip() for x in p.phrases if len(x.strip()) >= 3 and x.strip() not in phrases
        ]
        terms += [t for t in p.terms if len(t) >= 3 and t not in terms]
    return phrases, terms


def snippet(
    text: str, line_start: int, phrases: list[str], terms: list[str], width: int
) -> tuple[str, list[int]]:
    """Up to `width` characters around the first phrase, else the first term (13.9)."""
    low = text.lower()
    at, size = -1, 0
    for group in (phrases, terms):
        found = [(i, len(w)) for w in group if (i := low.find(w.lower())) >= 0]
        if found:
            at, size = min(found)
            break
    if len(text) <= width:
        start, end = 0, len(text)
    else:
        start = 0 if at < 0 else max(0, at + size // 2 - width // 2)
        end = min(len(text), start + width)
        start = max(0, end - width)
        if start > 0 and not text[start - 1].isspace():  # cut at word boundaries
            nxt = min((i for i in (text.find(" ", start, end), text.find("\n", start, end))
                       if i >= 0), default=-1)  # fmt: skip
            start = nxt + 1 if nxt >= 0 else start
        if end < len(text) and not text[end].isspace():
            prev = max(text.rfind(" ", start, end), text.rfind("\n", start, end))
            end = prev if prev > start else end
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    first = line_start + text.count("\n", 0, start)
    return text[start:end], [first, first + text.count("\n", start, end)]
