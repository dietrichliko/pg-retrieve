"""Request dependencies: the service, a database connection and the caller (1.5)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from typing import Annotated, Any

from fastapi import Depends, Request
from opentelemetry import trace
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from pg_retrieve.api.errors import unauthenticated
from pg_retrieve.auth import store
from pg_retrieve.auth.model import Caller
from pg_retrieve.config import Config
from pg_retrieve.embedding import Embedder
from pg_retrieve.search.legs import QueryVectors
from pg_retrieve.telemetry import Telemetry


@dataclass
class Service:
    """What a request needs, built once per process."""

    config: Config
    telemetry: Telemetry
    pool: AsyncConnectionPool
    static_groups: store.StaticSource | None
    embedders: Mapping[str, Embedder] = field(default_factory=dict)
    query_vectors: QueryVectors = field(default_factory=lambda: QueryVectors(0))


def service(request: Request) -> Service:
    svc: Service = request.app.state.service
    return svc


ServiceDep = Annotated[Service, Depends(service)]


async def connection(svc: ServiceDep) -> AsyncIterator[AsyncConnection[Any]]:
    """One transaction per request: committed when the handler succeeds."""
    async with svc.pool.connection() as conn:
        yield conn


ConnDep = Annotated[AsyncConnection[Any], Depends(connection)]


def bearer(headers: Mapping[str, str]) -> str | None:
    value = headers.get("authorization", "")
    scheme, _, token = value.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


async def authenticate(
    svc: Service, conn: AsyncConnection[Any], token: str | None
) -> Caller | None:
    """The caller a bearer token identifies; providers are tried in order (1.3)."""
    if token is None:
        return None
    for provider in svc.config.auth.providers:
        found = None
        if provider == "token":
            found = await store.authenticate(conn, token, svc.config.auth, svc.static_groups)
        if found is not None:
            return found
    return None


async def caller(request: Request, svc: ServiceDep, conn: ConnDep) -> Caller:
    """The authenticated caller; 401 otherwise."""
    found = await authenticate(svc, conn, bearer(request.headers))
    if found is None:
        raise unauthenticated()
    span = trace.get_current_span()
    span.set_attribute("enduser.id", str(found.principal_id))
    span.set_attribute("pg_retrieve.token.label", found.token_label)
    return found


CallerDep = Annotated[Caller, Depends(caller)]


async def audit_denied(
    svc: Service, who: Caller, action: str, collection: str | None = None
) -> None:
    """Denied writes are audited in their own transaction, which the request rolls back."""
    async with svc.pool.connection() as conn:
        await store.audit(conn, who.principal_id, action, "denied", collection=collection)
