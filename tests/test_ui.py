"""The /ui/me page, its configuration and its script (docs/spec.md 1.7, 1.12)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from oidc_issuer import ISSUER, TestIssuer, issuer_config

UI = Path(__file__).resolve().parent.parent / "src" / "pg_retrieve" / "ui"
SCRIPT = UI / "me.js"


@pytest.fixture
def idp() -> TestIssuer:
    return TestIssuer()


@pytest.fixture
def oidc_transport(idp: TestIssuer) -> Any:
    return idp.transport


@pytest.fixture
def config_overrides() -> dict[str, Any]:
    return {
        "auth": {
            "providers": ["token", "oidc"],
            "issuers": {
                "test": issuer_config(ui_client_id="pgr-ui"),
                "hidden": issuer_config(),  # no ui_client_id: not offered
            },
        }
    }


@pytest.mark.db
def test_config_is_public_and_lists_ui_issuers(client: TestClient) -> None:
    r = client.get("/ui/config")
    assert r.status_code == 200
    assert r.json() == {
        "issuers": [
            {
                "name": "test",
                "authorization_endpoint": f"{ISSUER}/auth",
                "token_endpoint": f"{ISSUER}/token",
                "end_session_endpoint": f"{ISSUER}/logout",
                "client_id": "pgr-ui",
                "scopes": "openid profile email",
            }
        ]
    }


@pytest.mark.db
def test_unavailable_issuer_is_left_out(client: TestClient, idp: TestIssuer) -> None:
    svc = client.app.state.service  # type: ignore[attr-defined]
    idp.down = True
    for issuer in svc.verifier.issuers.values():
        issuer.loaded = False
        issuer.last_fetch = -1e9
    assert client.get("/ui/config").json() == {"issuers": []}


@pytest.mark.db
def test_page_is_served_with_a_strict_policy(client: TestClient) -> None:
    r = client.get("/ui/me")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert '<script type="module" src="me.js">' in r.text
    csp = dict(p.split(" ", 1) for p in r.headers["content-security-policy"].split("; "))
    assert csp["script-src"] == "'self'"
    assert csp["default-src"] == "'none'"
    assert csp["frame-ancestors"] == "'none'"
    assert csp["connect-src"].split() == ["'self'", "https://sso.test"]
    for name, kind in (("me.js", "text/javascript"), ("me.css", "text/css")):
        r = client.get(f"/ui/{name}")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith(kind)
        assert r.headers["x-content-type-options"] == "nosniff"


def test_page_has_no_inline_code() -> None:
    html = (UI / "me.html").read_text(encoding="utf-8")
    assert "<script>" not in html
    assert "<style" not in html
    assert not any(f" on{e}=" in html for e in ("click", "load", "submit", "error"))
    assert "innerHTML" not in SCRIPT.read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_pkce_helpers(tmp_path: Path) -> None:
    module = tmp_path / "me.mjs"  # an ES module whatever the node version
    module.write_text(SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")
    program = f"""
    if (!globalThis.crypto?.subtle) {{  // node < 19
      const {{ webcrypto }} = await import("node:crypto");
      Object.defineProperty(globalThis, "crypto", {{ value: webcrypto, configurable: true }});
    }}
    const m = await import({json.dumps(module.as_uri())});
    const out = {{
      // RFC 7636 appendix B
      challenge: await m.challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"),
      b64: m.base64url(new Uint8Array([251, 255, 191])),
      random: m.randomString(32).length,
      payload: m.jwtPayload(
        "x." + m.base64url(new TextEncoder().encode('{{"nonce":"n1"}}')) + ".y"
      ),
    }};
    console.log(JSON.stringify(out));
    """
    r = subprocess.run(
        ["node", "--input-type=module", "-e", program],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    out = json.loads(r.stdout)
    assert out["challenge"] == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    assert out["b64"] == "-_-_"
    assert out["random"] == 43
    assert out["payload"] == {"nonce": "n1"}
