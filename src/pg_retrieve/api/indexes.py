"""Index endpoints and chunk batches (docs/spec.md 3.5, 10.3, 10.4, 11.2).

Registered before the collection routes: `{name:path}` would otherwise swallow
`<collection>/indexes/<index>`.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Path, Response
from pydantic import BaseModel, ConfigDict, Field

from pg_retrieve.api.deps import CallerDep, ConnDep, ServiceDep
from pg_retrieve.api.errors import ApiError, not_found
from pg_retrieve.api.routes import require
from pg_retrieve.auth import store as auth_store
from pg_retrieve.auth.model import Role
from pg_retrieve.indexes import fill, stats
from pg_retrieve.indexes import store as index_store
from pg_retrieve.indexes.store import IndexingError

router = APIRouter()

INDEX = r"^[A-Za-z0-9][A-Za-z0-9._-]*$"
IndexName = Annotated[str, Path(pattern=INDEX, max_length=100)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _error(exc: IndexingError) -> ApiError:
    return ApiError(exc.status, exc.error, exc.message, exc.detail)


# indexes (3.5) -----------------------------------------------------------------------------


@router.get("/collections/{name:path}/indexes")
async def list_indexes(name: str, who: CallerDep, conn: ConnDep, svc: ServiceDep) -> dict[str, Any]:
    coll, _ = await require(svc, conn, who, name, Role.READ, "index.list")
    return {"indexes": [i.out() for i in await index_store.listing(conn, coll.id)]}


class IndexRequest(Body):
    name: str = Field(pattern=INDEX, max_length=100)
    chunker: str | None = None
    chunker_options: dict[str, Any] | None = None
    embedding: str | None = None
    normaliser: str | None = None
    lexicon: str | None = None
    lexical_backend: Literal["auto", "tsvector", "pg_textsearch"] | None = None
    fill: Literal["server", "none"] = "server"


@router.post("/collections/{name:path}/indexes", status_code=201)
async def create_index(
    name: str, body: IndexRequest, who: CallerDep, conn: ConnDep, svc: ServiceDep
) -> dict[str, Any]:
    coll, _ = await require(svc, conn, who, name, Role.ADMIN, "index.create")
    # omitted fields take index.defaults; an explicit null stays null (3.5)
    given = body.model_dump(include=set(index_store.FIELDS), exclude_unset=True)
    for key in ("chunker", "normaliser", "lexical_backend", "chunker_options"):
        if key in given and given[key] is None:
            del given[key]
    try:
        index = await index_store.create(
            conn, svc.config, coll.id, body.name, given, fill=body.fill
        )
    except IndexingError as exc:
        raise _error(exc) from exc
    await auth_store.audit(
        conn, who.principal_id, "index.create", "ok", collection=name, object_id=body.name
    )
    return {**index.out(), **await index_store.counts(conn, index.id)}


@router.post("/collections/{name:path}/indexes/{index}:retry")
async def retry_failed(
    name: str, index: IndexName, who: CallerDep, conn: ConnDep, svc: ServiceDep
) -> dict[str, Any]:
    coll, _ = await require(svc, conn, who, name, Role.WRITE, "index.retry")
    try:
        found = await index_store.get(conn, coll.id, index)
    except IndexingError as exc:
        raise _error(exc) from exc
    cur = await conn.execute(
        "UPDATE document_index_state SET queued = true, attempts = 0, lease_until = NULL"
        " WHERE index_id = %s AND state = 'failed'",
        (found.id,),
    )
    return {"queued": cur.rowcount}


@router.get("/collections/{name:path}/indexes/{index}")
async def get_index(
    name: str, index: IndexName, who: CallerDep, conn: ConnDep, svc: ServiceDep
) -> dict[str, Any]:
    coll, _ = await require(svc, conn, who, name, Role.READ, "index.get")
    try:
        found = await index_store.get(conn, coll.id, index)
    except IndexingError as exc:
        raise _error(exc) from exc
    return {
        **found.out(),
        **await index_store.counts(conn, found.id),
        "lex_stats": _stats_out(await stats.get(conn, found.id)),
    }


def _stats_out(st: stats.Stats | None) -> dict[str, Any] | None:
    if st is None:
        return None
    return {
        "n_chunks": st.n_chunks,
        "avg_len": st.avg_len,
        "refreshed_at": st.refreshed_at.isoformat(),
    }


@router.post("/collections/{name:path}/indexes/{index}:refresh-stats")
async def refresh_stats(
    name: str, index: IndexName, who: CallerDep, conn: ConnDep, svc: ServiceDep
) -> dict[str, Any]:
    """Refresh the BM25 statistics now (6.5)."""
    coll, _ = await require(svc, conn, who, name, Role.WRITE, "index.refresh_stats")
    try:
        found = await index_store.get(conn, coll.id, index)
    except IndexingError as exc:
        raise _error(exc) from exc
    if found.lexical_backend != "tsvector":
        raise ApiError(409, "no_statistics", f"index {index} does not use tsvector storage")
    if not await stats.refresh(conn, found.id, svc.config.lexical.bm25.refresh_timeout_s):
        raise ApiError(409, "busy", "the statistics of this index are being refreshed")
    return {"lex_stats": _stats_out(await stats.get(conn, found.id))}


@router.delete("/collections/{name:path}/indexes/{index}", status_code=204)
async def delete_index(
    name: str, index: IndexName, who: CallerDep, conn: ConnDep, svc: ServiceDep
) -> Response:
    coll, _ = await require(svc, conn, who, name, Role.ADMIN, "index.delete")
    try:
        await index_store.delete(conn, coll.id, index)
    except IndexingError as exc:
        raise _error(exc) from exc
    await auth_store.audit(
        conn, who.principal_id, "index.delete", "ok", collection=name, object_id=index
    )
    return Response(status_code=204)


class StatusRequest(Body):
    status: Literal["building", "ready", "retired"]


@router.put("/collections/{name:path}/indexes/{index}/status")
async def set_status(
    name: str,
    index: IndexName,
    body: StatusRequest,
    who: CallerDep,
    conn: ConnDep,
    svc: ServiceDep,
) -> dict[str, Any]:
    coll, _ = await require(svc, conn, who, name, Role.ADMIN, "index.status")
    try:
        found = await index_store.set_status(conn, coll.id, index, body.status)
    except IndexingError as exc:
        raise _error(exc) from exc
    await auth_store.audit(
        conn,
        who.principal_id,
        "index.status",
        "ok",
        collection=name,
        object_id=index,
        detail={"status": body.status},
    )
    return found.out()


class DefaultRequest(Body):
    index: str = Field(pattern=INDEX, max_length=100)


@router.put("/collections/{name:path}/default-index")
async def set_default(
    name: str, body: DefaultRequest, who: CallerDep, conn: ConnDep, svc: ServiceDep
) -> dict[str, Any]:
    coll, _ = await require(svc, conn, who, name, Role.ADMIN, "index.default")
    try:
        found = await index_store.set_default(conn, coll.id, body.index)
    except IndexingError as exc:
        raise _error(exc) from exc
    await auth_store.audit(
        conn, who.principal_id, "index.default", "ok", collection=name, object_id=body.index
    )
    return found.out()


# chunk batches (10.4) ---------------------------------------------------------------------


class ChunkIn(Body):
    seq: int = Field(ge=0)
    char_start: int = Field(ge=0)
    char_end: int = Field(ge=0)
    part: Literal["text", "table"] = "text"
    heading_path: list[str] = []
    text: str
    vector: list[float] | None = None


class BatchRequest(Body):
    doc_id: str = Field(pattern=r"^[A-Za-z0-9._:-]+$", max_length=300)
    version: str = Field(pattern=r"^[0-9a-f]{64}$")
    chunker_version: str
    embed_fingerprint: str | None
    n_chunks: int = Field(ge=0)
    chunks: list[ChunkIn] = Field(max_length=10_000)


@router.post("/collections/{name:path}/indexes/{index}/chunks")
async def post_chunks(
    name: str,
    index: IndexName,
    body: BatchRequest,
    who: CallerDep,
    conn: ConnDep,
    svc: ServiceDep,
) -> dict[str, Any]:
    coll, _ = await require(svc, conn, who, name, Role.WRITE, "index.chunks")
    try:
        found = await index_store.get(conn, coll.id, index)
    except IndexingError as exc:
        raise _error(exc) from exc
    cur = await conn.execute(
        "SELECT id FROM documents WHERE collection_id = %s AND doc_id = %s",
        (coll.id, body.doc_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise not_found("document")
    chunks = [
        fill.PostedChunk(c.seq, c.char_start, c.char_end, c.part, c.heading_path, c.text, c.vector)
        for c in body.chunks
    ]
    try:
        result = await fill.post_batch(
            conn,
            found,
            svc.embedders,
            int(row[0]),
            body.version,
            body.chunker_version,
            body.embed_fingerprint,
            body.n_chunks,
            chunks,
        )
    except IndexingError as exc:
        raise _error(exc) from exc
    return {"collection": name, "index": index, **result}
