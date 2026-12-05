"""The `/ui/me` page and its configuration (docs/spec.md 1.7, 1.12).

One static page with its script and style, no framework and no external scripts. The
page signs in with the authorization-code flow and PKCE as a public client, keeps the
access token in `sessionStorage`, and calls `/me` and `/me/tokens` with it. A pasted
pg-retrieve token works too, so a deployment without OIDC can use it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter
from fastapi.responses import Response

from pg_retrieve.api.deps import ServiceDep

router = APIRouter()

STATIC = Path(__file__).resolve().parent.parent / "ui"
_TYPES = {
    "me.html": "text/html; charset=utf-8",
    "me.js": "text/javascript; charset=utf-8",
    "me.css": "text/css; charset=utf-8",
}


def _origin(url: str | None) -> str | None:
    if not url:
        return None
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else None


async def _issuers(svc: Any) -> list[Any]:
    return await svc.verifier.ui_issuers() if svc.verifier is not None else []


@router.get("/ui/config")
async def ui_config(svc: ServiceDep) -> dict[str, Any]:
    """The issuers the page can sign in with; public, as their discovery documents are."""
    return {
        "issuers": [
            {
                "name": i.name,
                "authorization_endpoint": i.authorization_endpoint,
                "token_endpoint": i.token_endpoint,
                "end_session_endpoint": i.end_session_endpoint,
                "client_id": i.config.ui_client_id,
                "scopes": i.config.ui_scopes,
            }
            for i in await _issuers(svc)
        ]
    }


async def _csp(svc: Any) -> str:
    """Scripts and styles from the service only; requests to the service and the
    issuers' token endpoints; no framing."""
    connect = {"'self'"}
    for i in await _issuers(svc):
        connect.update(o for o in (_origin(i.token_endpoint),) if o)
    return "; ".join(
        [
            "default-src 'none'",
            "script-src 'self'",
            "style-src 'self'",
            "img-src 'self'",
            f"connect-src {' '.join(sorted(connect))}",
            "base-uri 'none'",
            "form-action 'none'",
            "frame-ancestors 'none'",
        ]
    )


def _file(name: str, csp: str | None = None) -> Response:
    headers = {
        "Cache-Control": "no-cache",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    }
    if csp:
        headers["Content-Security-Policy"] = csp
    return Response((STATIC / name).read_bytes(), media_type=_TYPES[name], headers=headers)


@router.get("/ui/me")
async def ui_me(svc: ServiceDep) -> Response:
    return _file("me.html", await _csp(svc))


@router.get("/ui/me.js")
async def ui_script() -> Response:
    return _file("me.js")


@router.get("/ui/me.css")
async def ui_style() -> Response:
    return _file("me.css")
