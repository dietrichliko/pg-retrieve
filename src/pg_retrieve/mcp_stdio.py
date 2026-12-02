"""`pg-retrieve mcp`: the MCP server on stdio, as a proxy of the service (docs/spec.md 4.2, 4.9).

It never opens the database. It connects to the service's MCP endpoint with the bearer
token, takes over the server's instructions and forwards the tool and resource requests
unchanged, so it always offers exactly what the service offers. Nothing but MCP messages
goes to stdout.
"""

from __future__ import annotations

import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import anyio
import httpx2
from mcp import Client, types
from mcp.client.streamable_http import streamable_http_client
from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel.server import Server
from mcp.server.stdio import stdio_server

import pg_retrieve

TIMEOUT_S = 60.0  # a search with expansion and rerank stays well inside


class StdioError(Exception):
    """A setting the proxy cannot start without."""


def settings(url: str | None, environ: dict[str, str] | os._Environ[str]) -> tuple[str, str]:
    """The service URL (argument, else PG_RETRIEVE_URL) and the token (PG_RETRIEVE_TOKEN only)."""
    base = url or environ.get("PG_RETRIEVE_URL", "")
    token = environ.get("PG_RETRIEVE_TOKEN", "")
    if not base:
        raise StdioError("set PG_RETRIEVE_URL or --url to the service URL")
    if not token:
        raise StdioError("set PG_RETRIEVE_TOKEN to a pg-retrieve token")
    return base.rstrip("/"), token


@asynccontextmanager
async def remote(
    url: str, token: str, http: httpx2.AsyncClient | None = None
) -> AsyncIterator[Client]:
    """A client session with the service's MCP endpoint, authenticated by the token."""
    own = http is None
    client = http or httpx2.AsyncClient(timeout=TIMEOUT_S)
    client.headers["authorization"] = f"Bearer {token}"
    try:
        async with Client(streamable_http_client(url, http_client=client)) as session:
            yield session
    finally:
        if own:
            await client.aclose()


def proxy(service: Client) -> Server[Any]:
    """A stdio-side server whose every answer comes from the service."""
    s = service.session

    async def list_tools(
        _: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        return await s.list_tools(params=params)

    async def call_tool(
        _: ServerRequestContext[Any], params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        result = await s.call_tool(params.name, params.arguments or {})
        if not isinstance(result, types.CallToolResult):  # the core never asks for input
            raise RuntimeError(f"unexpected result for {params.name}")
        return result

    async def list_resources(
        _: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
    ) -> types.ListResourcesResult:
        return await s.list_resources(params=params)

    async def list_templates(
        _: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
    ) -> types.ListResourceTemplatesResult:
        return await s.list_resource_templates(params=params)

    async def read_resource(
        _: ServerRequestContext[Any], params: types.ReadResourceRequestParams
    ) -> types.ReadResourceResult:
        return await s.read_resource(str(params.uri))

    return Server(
        "pg-retrieve",
        version=pg_retrieve.__version__,
        instructions=service.instructions,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
        on_list_resources=list_resources,
        on_list_resource_templates=list_templates,
        on_read_resource=read_resource,
    )


async def serve(url: str, token: str) -> None:
    async with remote(url, token) as service, stdio_server() as (read, write):
        server = proxy(service)
        await server.run(read, write, server.create_initialization_options())


def main(url: str | None, path: str) -> int:
    try:
        base, token = settings(url, os.environ)
    except StdioError as exc:
        print(f"pg-retrieve mcp: {exc}", file=sys.stderr)
        return 2
    try:
        anyio.run(serve, base + path, token)
    except KeyboardInterrupt:
        return 0
    except Exception as exc:  # reported on stderr; stdout belongs to the protocol
        leaf = _leaf(exc)
        print(f"pg-retrieve mcp: {base + path}: {type(leaf).__name__}: {leaf}", file=sys.stderr)
        return 1
    return 0


def _leaf(exc: BaseException) -> BaseException:
    """The first underlying error of nested task-group errors."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc
