"""Security hardening unit tests for Swarmunity Relay (`zhongling.relay`)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request
from starlette.websockets import WebSocketDisconnect

from zhongling import relay


def _body_request(chunks: list[bytes], headers: list[tuple[bytes, bytes]] | None = None):
    received = 0

    async def receive():
        nonlocal received
        if received >= len(chunks):
            return {"type": "http.request", "body": b"", "more_body": False}
        body = chunks[received]
        received += 1
        return {"type": "http.request", "body": body, "more_body": received < len(chunks)}

    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/upload",
        "raw_path": b"/upload",
        "query_string": b"",
        "headers": headers or [],
        "server": ("test", 80),
        "client": ("127.0.0.1", 12345),
    }
    return Request(scope, receive), lambda: received


def test_bounded_request_body_caps_stream_before_buffering_excess():
    async def scenario():
        request, received = _body_request([b"1234", b"5678", b"never-read"])
        with pytest.raises(HTTPException) as exc:
            await relay._read_bounded_request_body(request, 6)
        assert exc.value.status_code == 413
        assert received() == 2

        request, received = _body_request(
            [b"never-read"],
            [(b"content-length", b"999")],
        )
        with pytest.raises(HTTPException) as exc:
            await relay._read_bounded_request_body(request, 6)
        assert exc.value.status_code == 413
        assert received() == 0

        request, _ = _body_request([b"12", b"34"])
        assert await relay._read_bounded_request_body(request, 4) == b"1234"

    asyncio.run(scenario())


def test_get_client_ip_ignores_spoofed_leftmost_xff():
    # Nginx sets X-Real-IP to $remote_addr and appends $remote_addr to X-Forwarded-For
    hdrs = {
        "x-forwarded-for": "1.1.1.1, 2.2.2.2, 198.51.100.77",
        "x-real-ip": "198.51.100.77",
    }
    assert relay._get_client_ip(hdrs, SimpleNamespace(host="127.0.0.1")) == "198.51.100.77"

    # Without X-Real-IP, still takes rightmost XFF (proxy-appended), NEVER attacker-controlled leftmost!
    hdrs_no_real = {"x-forwarded-for": "9.9.9.9, 198.51.100.88"}
    assert relay._get_client_ip(hdrs_no_real, SimpleNamespace(host="127.0.0.1")) == "198.51.100.88"


def test_get_client_ip_ignores_forwarding_headers_from_untrusted_peer(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ZHONGLING_TRUSTED_PROXY_IPS", "127.0.0.1,::1")
    headers = {"x-real-ip": "198.51.100.77", "x-forwarded-for": "198.51.100.77"}
    assert relay._get_client_ip(headers, SimpleNamespace(host="203.0.113.9")) == "203.0.113.9"
    assert relay._get_client_ip(headers, SimpleNamespace(host="127.0.0.1")) == "198.51.100.77"


def test_tunnel_websocket_rejects_cross_origin_but_allows_native_no_origin():
    assert relay._check_tunnel_ws_origin({"origin": "https://evil.example", "host": "relay.example"}) is not None
    assert relay._check_tunnel_ws_origin({"origin": "https://relay.example", "host": "relay.example"}) is None
    assert relay._check_tunnel_ws_origin({"host": "relay.example"}) is None

    client = TestClient(relay.app)
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            "/tunnel/ws",
            headers={"Host": "relay.example", "Origin": "https://evil.example"},
        ):
            pass


def test_dual_rate_limit_blocks_distributed_proxy_pool_on_single_node():
    st = relay._RelayState()
    st.failed_logins.clear()
    st.failed_node_logins.clear()

    # Simulate 15 different attacker IPs brute-forcing the same node_id
    for i in range(15):
        ip = f"203.0.113.{i + 1}"
        assert st.check_rate_limit(ip, "victim-node") is True
        st.record_failed_login(ip, "victim-node")

    # 16th brand-new IP is STILL blocked on that node_id!
    assert st.check_rate_limit("203.0.113.99", "victim-node") is False
    # Other unrelated nodes remain unaffected
    assert st.check_rate_limit("203.0.113.99", "other-node") is True


def test_csrf_same_origin_and_security_headers_and_minimal_health():
    client = TestClient(relay.app)

    # 1. Unauthenticated /relay/health hides node counts & version
    r_h = client.get("/relay/health")
    assert r_h.status_code == 200
    body = r_h.json()
    assert body == {"status": "ok", "role": "relay_server"}
    assert r_h.headers.get("x-content-type-options") == "nosniff"
    assert r_h.headers.get("x-frame-options") == "SAMEORIGIN"
    assert r_h.headers.get("referrer-policy") == "no-referrer"

    # 2. Cross-site POST with evil Origin is rejected 403 BEFORE reaching route logic
    r_evil_orig = client.post(
        "/api/auth/logout",
        headers={"Host": "relay.example.com", "Origin": "https://evil.example.com"},
    )
    assert r_evil_orig.status_code == 403

    # 3. Cross-site POST with Sec-Fetch-Site: cross-site is rejected 403
    r_evil_sfs = client.post(
        "/api/auth/logout",
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert r_evil_sfs.status_code == 403

    # 4. Same-origin POST succeeds cleanly
    r_ok = client.post(
        "/api/auth/logout",
        headers={
            "Host": "relay.example.com",
            "Origin": "https://relay.example.com",
            "Sec-Fetch-Site": "same-origin",
        },
    )
    assert r_ok.status_code == 200
