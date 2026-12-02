"""`POST /search` (docs/spec.md 11.3, 13)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from pg_retrieve.api.deps import CallerDep, ConnDep, ServiceDep
from pg_retrieve.api.errors import ApiError
from pg_retrieve.search import pipeline
from pg_retrieve.search.pipeline import SearchRequest
from pg_retrieve.search.scope import ScopeError

router = APIRouter()


@router.post("/search")
async def search(
    body: SearchRequest, who: CallerDep, conn: ConnDep, svc: ServiceDep
) -> dict[str, Any]:
    ctx = pipeline.Context(
        svc.config, svc.pool, svc.embedders, svc.query_vectors, svc.telemetry.tracer
    )
    try:
        return await pipeline.search(ctx, conn, who, body)
    except ScopeError as exc:
        raise ApiError(exc.status, exc.error, exc.message, exc.detail) from exc
