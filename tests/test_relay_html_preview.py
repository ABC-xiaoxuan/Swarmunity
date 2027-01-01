from __future__ import annotations

import json
import time

from fastapi.testclient import TestClient
import pytest

from zhongling import relay


def _setup_relay_node(monkeypatch: pytest.MonkeyPatch, node_id: str = "alice") -> relay.NodeCredential:
    cred = relay.NodeCredential(
        node_id=node_id,
        access_password="pw-1",
        tunnel_secret="sec-1",
        password_updated_at=100,
    )
    monkeypatch.setattr(relay.relay_state, "nodes", {node_id: cred})
    monkeypatch.setattr(relay.relay_state, "tunnels", {})
    monkeypatch.setattr(relay.relay_state, "cookie_secret", b"test-relay-cookie-secret-32bytes!")
    return cred


def test_media_site_cap_signing_verification_binding_and_revocation(monkeypatch: pytest.MonkeyPatch) -> None:
    cred = _setup_relay_node(monkeypatch, "alice")
    site_tok = "a" * 64
    now = int(time.time())

    cap = relay.relay_state.sign_media_site_cap("alice", site_tok, ttl_sec=600, issued_at=now)
    assert relay.relay_state.verify_media_site_cap(cap, site_tok) == "alice"

    # Binding check: cannot reuse cap with a different site_token directory
    assert relay.relay_state.verify_media_site_cap(cap, "b" * 64) is None

    # Expiry check
    expired = relay.relay_state.sign_media_site_cap("alice", site_tok, ttl_sec=60, issued_at=now - 120)
    assert relay.relay_state.verify_media_site_cap(expired, site_tok) is None

    # Password update epoch revocation
    cred.password_updated_at = 101
    assert relay.relay_state.verify_media_site_cap(cap, site_tok) is None

    # Reject short/malformed site tokens
    with pytest.raises(ValueError):
        relay.relay_state.sign_media_site_cap("alice", "../evil")


def test_ensure_site_preview_headers_blocks_allow_same_origin_and_missing_csp() -> None:
    safe_in = {
        "Content-Security-Policy": (
            "sandbox allow-scripts; default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'none'"
        ),
        "Cache-Control": "public, max-age=999",
    }
    safe_out = relay._ensure_site_preview_headers(safe_in)
    assert "sandbox allow-scripts" in safe_out["content-security-policy"]
    assert "allow-same-origin" not in safe_out["content-security-policy"]
    assert safe_out["x-content-type-options"] == "nosniff"
    assert safe_out["cache-control"] == "private, no-store"
    assert "Cache-Control" not in safe_out

    # Missing CSP or unsafe allow-same-origin gets replaced with strict fallback
    for bad in ({}, {"content-security-policy": "sandbox allow-scripts allow-same-origin"}):
        fixed = relay._ensure_site_preview_headers(bad)
        csp = fixed["content-security-policy"]
        assert "sandbox allow-scripts" in csp
        assert "allow-same-origin" not in csp
        assert "connect-src 'none'" in csp


def test_relay_inspect_rewrites_site_url_and_serves_cookie_free_sandboxed_assets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_relay_node(monkeypatch, "alice")
    site_tok = "0123456789abcdef" * 4
    forwarded: list[tuple[str, str, str]] = []

    async def fake_forward(
        *,
        node_id: str,
        method: str,
        path: str,
        query: str = "",
        headers: dict | None = None,
        body: bytes = b"",
        timeout: float = 60.0,
    ):
        forwarded.append((node_id, method, path))
        if path == "/api/media/inspect":
            payload = {
                "path": "G:/vnpg/viewer/index.html",
                "kind": "html",
                "site_url": f"/api/media/site/{site_tok}/index.html",
            }
            return 200, {"content-type": "application/json"}, json.dumps(payload).encode("utf-8")
        if path == f"/api/media/site/{site_tok}/index.html":
            return (
                200,
                {"content-type": "text/html; charset=utf-8"},  # deliberately omit CSP to test relay fallback!
                b"<link rel='stylesheet' href='css/style.css'><h1>ok</h1>",
            )
        if path == f"/api/media/site/{site_tok}/css/style.css":
            return (
                200,
                {
                    "content-type": "text/css; charset=utf-8",
                    "content-security-policy": relay._MEDIA_SITE_FALLBACK_CSP,
                    "x-content-type-options": "nosniff",
                },
                b"body { background: #111; }",
            )
        return 404, {"content-type": "text/plain"}, b"not found"

    monkeypatch.setattr(relay, "_forward_http_via_tunnel", fake_forward)

    client = TestClient(relay.app)
    session_cookie = relay.relay_state.sign_session_token("alice")

    # 1. Authenticated /api/media/inspect returns signed /api/media/site-cap/... URL
    client.cookies.set(relay.COOKIE_NAME, session_cookie)
    r_ins = client.get("/api/media/inspect?path=G:/vnpg/viewer/index.html")
    assert r_ins.status_code == 200
    site_url = r_ins.json()["site_url"]
    assert site_url.startswith("/api/media/site-cap/")
    assert site_url.endswith(f"/{site_tok}/index.html")

    # 2. Cookie-less GET (as sent by an opaque null-origin sandbox!) loads HTML + relative CSS with strict CSP
    anon = TestClient(relay.app)
    r_html = anon.get(site_url)
    assert r_html.status_code == 200
    assert "sandbox allow-scripts" in r_html.headers["content-security-policy"]
    assert "allow-same-origin" not in r_html.headers["content-security-policy"]
    assert r_html.headers["x-content-type-options"] == "nosniff"
    assert "no-store" in r_html.headers["cache-control"]

    css_url = site_url.rsplit("/", 1)[0] + "/css/style.css"
    r_css = anon.get(css_url)
    assert r_css.status_code == 200
    assert b"background: #111" in r_css.content
    assert "sandbox allow-scripts" in r_css.headers["content-security-policy"]
    assert ("alice", "GET", f"/api/media/site/{site_tok}/css/style.css") in forwarded

    # 3. Read-only: POST to site-cap is rejected (405), tampered token is 401
    assert anon.post(site_url).status_code == 405
    bad_tok_url = site_url.replace(site_tok, "f" * 64)
    assert anon.get(bad_tok_url).status_code == 401

    # 4. Direct cookie-authed /api/media/site/ ALSO gets fallback sandbox CSP enforced (no unsandboxed new-tab!)
    r_direct = client.get(f"/api/media/site/{site_tok}/index.html")
    assert r_direct.status_code == 200
    assert "sandbox allow-scripts" in r_direct.headers["content-security-policy"]
    assert "allow-same-origin" not in r_direct.headers["content-security-policy"]
    assert r_direct.headers["x-content-type-options"] == "nosniff"
