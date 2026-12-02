"""The MCP server over Streamable HTTP (docs/spec.md 4).

A thin layer over the same core as the HTTP API, with the same access checks. The
endpoint is a plain ASGI route in the FastAPI app: a wrapper checks `Host` and `Origin`,
authenticates the bearer token and puts the caller and the service into the request
scope, where the tools find them. The transport is stateless with JSON responses, so no
MCP session lives in a replica (4.2).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from types import SimpleNamespace
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.streamable_http_manager import StreamableHTTPASGIApp, StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field, ValidationError
from starlette.datastructures import Headers
from starlette.types import Receive, Scope, Send

import pg_retrieve
from pg_retrieve.api.deps import Service, authenticate, bearer
from pg_retrieve.auth.model import Caller
from pg_retrieve.config import McpConfig
from pg_retrieve.search import pipeline
from pg_retrieve.search.scope import ScopeError

# Server instructions (4.3): each line names the tools it needs, and is left out while
# one of them is not registered.
_INSTRUCTIONS: list[tuple[tuple[str, ...], str]] = [
    (
        ("search",),
        "Start with `search` (or `list_documents`); treat hits and snippets as leads, not facts.",
    ),
    (
        ("outline", "get_document"),
        "Call `outline` before reading a long document; read sections or line ranges "
        "with `get_document`, not whole documents.",
    ),
    (
        ("search",),
        'Write separate `lex` queries (keywords, exact terms, symbols; "phrases" in '
        "double quotes, -term to exclude) and `vec` queries (a natural-language "
        "sentence); use `query` only for a plain question.",
    ),
    (
        ("search",),
        "Cite as [[<doc_id>]] with section, lines or pages, exactly as returned.",
    ),
]

_SEARCH = (
    "Find chunks of documents in the readable collections. Give `lex` and `vec` queries, "
    "or a plain `query`. Each hit has the document id, title, heading path, line and page "
    "range, a snippet and score components; the response names the index used per "
    "collection. Leave `expand`, `expand_hits`, `lex_ranker` and `explain` unset: they "
    "are switches for evaluation."
)

Str = Annotated[str, Field(min_length=1, max_length=1000)]


def instructions(tools: set[str], extra: str = "") -> str:
    lines = [f"- {text}" for needs, text in _INSTRUCTIONS if set(needs) <= tools]
    out = "pg-retrieve: hybrid search over Markdown documents.\n" + "\n".join(lines)
    return out + ("\n\n" + extra.strip() if extra.strip() else "")


def _state(ctx: Context) -> tuple[Service, Caller]:
    request = ctx.request_context.request
    state = getattr(request, "scope", {}).get("state", {})
    svc, who = state.get("pg_retrieve.service"), state.get("pg_retrieve.caller")
    if svc is None or who is None:  # never reached through the endpoint wrapper
        raise ToolError("unauthenticated: a valid bearer token is required")
    return svc, who


def _error(error: str, message: str, detail: dict[str, Any] | None = None) -> CallToolResult:
    """A tool error whose text starts with the error code of 11.1 (4.4)."""
    extra = f" {json.dumps(detail, sort_keys=True)}" if detail else ""
    text = f"{error}: {message}{extra}"
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)


TOOLS = {"search"}  # registered below; the instructions follow this set


def build(config: McpConfig) -> MCPServer:
    server: MCPServer = MCPServer(
        name="pg-retrieve",
        version=pg_retrieve.__version__,
        instructions=instructions(TOOLS, config.instructions),
    )

    @server.tool(
        description=_SEARCH,
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
        structured_output=False,  # the result below carries its structured content itself
    )
    async def search(
        ctx: Context,
        query: Annotated[Str | None, Field(description="a plain question")] = None,
        lex: Annotated[
            list[Str] | None, Field(description="lexical queries (at most 4)", max_length=4)
        ] = None,
        vec: Annotated[
            list[Str] | None, Field(description="vector queries (at most 4)", max_length=4)
        ] = None,
        hyde: Annotated[
            str | None, Field(description="a hypothetical passage for the vector leg")
        ] = None,
        collections: Annotated[
            list[str] | None,
            Field(description="collection names or prefixes such as delphi/*; default all"),
        ] = None,
        filters: Annotated[
            dict[str, Any] | None,
            Field(description="metadata filters, by the fields of list_collections"),
        ] = None,
        index: Annotated[
            str | None, Field(description="a named index; default each collection's")
        ] = None,
        mode: Literal["lex", "vec", "hybrid"] = "hybrid",
        rerank: bool | None = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 10,
        max_per_doc: Annotated[int | None, Field(ge=1)] = None,
        fields: Annotated[
            list[str] | None, Field(description="metadata fields to return with each hit")
        ] = None,
        text: Literal["snippet", "full"] = "snippet",
        expand: bool | None = None,
        expand_hits: bool = False,
        lex_ranker: Literal["ts_rank_cd", "bm25"] | None = None,
        explain: bool = False,
    ) -> CallToolResult:
        svc, who = _state(ctx)
        given = {
            "query": query, "lex": lex or [], "vec": vec or [], "hyde": hyde,
            "collections": collections, "filters": filters, "index": index, "mode": mode,
            "rerank": rerank, "limit": limit, "max_per_doc": max_per_doc,
            "fields": fields or [], "text": text, "expand": expand,
            "expand_hits": expand_hits, "lex_ranker": lex_ranker, "explain": explain,
        }  # fmt: skip
        try:
            req = pipeline.SearchRequest.model_validate(given)
        except ValidationError as exc:
            return _error("invalid", "; ".join(e["msg"] for e in exc.errors()))
        pctx = pipeline.Context(
            svc.config, svc.pool, svc.embedders, svc.query_vectors, svc.telemetry.tracer
        )
        try:
            async with svc.pool.connection() as conn:
                out = await pipeline.search(pctx, conn, who, req)
        except ScopeError as exc:
            return _error(exc.error, exc.message, exc.detail)
        return _result(out)

    return server


def _result(out: dict[str, Any]) -> CallToolResult:
    """The body as structured content, and once as compact JSON text for older clients."""
    text = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
    return CallToolResult(content=[TextContent(type="text", text=text)], structured_content=out)


class Endpoint:
    """The ASGI endpoint at `mcp.path`: host and origin checks, then the bearer token."""

    def __init__(self, server: MCPServer, config: McpConfig) -> None:
        self.config = config
        # makes the session manager; Host and Origin are checked here instead (4.2)
        off = TransportSecuritySettings(enable_dns_rebinding_protection=False)
        server.streamable_http_app(json_response=True, stateless_http=True, transport_security=off)
        self.manager: StreamableHTTPSessionManager = server.session_manager
        self.app = StreamableHTTPASGIApp(self.manager)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        scope["route"] = SimpleNamespace(path=self.config.path)  # for the access log and spans
        headers = Headers(scope=scope)
        host, origin = headers.get("host"), headers.get("origin")
        if self.config.allowed_hosts and host not in self.config.allowed_hosts:
            return await _plain(send, 421, "invalid Host header")
        if self.config.allowed_origins and origin and origin not in self.config.allowed_origins:
            return await _plain(send, 403, "invalid Origin header")
        svc: Service = scope["app"].state.service
        async with svc.pool.connection() as conn:
            who = await authenticate(svc, conn, bearer(headers))
        if who is None:
            body = {"error": "unauthenticated", "message": "a valid bearer token is required",
                    "detail": {}}  # fmt: skip
            return await _json(send, 401, body, [(b"www-authenticate", b"Bearer")])
        scope.setdefault("state", {})
        scope["state"]["pg_retrieve.service"] = svc
        scope["state"]["pg_retrieve.caller"] = who
        await self.app(scope, receive, send)


async def _json(
    send: Send, status: int, body: dict[str, Any], extra: Sequence[tuple[bytes, bytes]] = ()
) -> None:
    data = json.dumps(body).encode()
    headers = [(b"content-type", b"application/json"), *extra]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": data})


async def _plain(send: Send, status: int, text: str) -> None:
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"text/plain")]})  # fmt: skip
    await send({"type": "http.response.body", "body": text.encode()})
