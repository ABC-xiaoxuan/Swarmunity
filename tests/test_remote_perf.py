"""Tests for remote first-paint latency optimizations (SafeGZipMiddleware, slim snapshot, relay index cache, WSS gz)."""

from __future__ import annotations

import asyncio
import base64
import gzip
import json

from fastapi import FastAPI, Response
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from zhongling.http_compress import SafeGZipMiddleware, is_compressible_content_type
from zhongling.relay import _NodeTunnel, _RelayState, _forward_http_via_tunnel, relay_state
from zhongling.ui_server import _slim_snapshot_payload


def _make_gzip_test_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(SafeGZipMiddleware, min_size=128, compresslevel=5)

    @app.get("/big-json")
    async def big_json():
        return {"items": [{"id": i, "text": "hello swarmunity " * 10} for i in range(20)]}

    @app.get("/tiny-json")
    async def tiny_json():
        return {"ok": True}

    @app.get("/sse")
    async def sse():
        async def gen():
            yield "event: snapshot\ndata: " + ("x" * 2048) + "\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.get("/partial")
    async def partial():
        return Response(content=b"A" * 2048, status_code=206, media_type="text/plain")

    return app


def test_is_compressible_content_type():
    assert is_compressible_content_type("application/json; charset=utf-8") is True
    assert is_compressible_content_type("application/javascript") is True
    assert is_compressible_content_type("text/css; charset=utf-8") is True
    assert is_compressible_content_type("text/event-stream") is False
    assert is_compressible_content_type("text/event-stream; charset=utf-8") is False
    assert is_compressible_content_type("image/png") is False
    assert is_compressible_content_type("application/pdf") is False


def test_safe_gzip_middleware_compresses_json_and_skips_sse_and_partial():
    client = TestClient(_make_gzip_test_app())

    r = client.get("/big-json", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert r.headers.get("content-encoding") == "gzip"
    assert "Accept-Encoding" in (r.headers.get("vary") or "")
    assert len(r.json()["items"]) == 20

    r_no = client.get("/big-json", headers={"Accept-Encoding": "identity"})
    assert r_no.status_code == 200
    assert not r_no.headers.get("content-encoding")

    r_q0 = client.get("/big-json", headers={"Accept-Encoding": "gzip;q=0"})
    assert r_q0.status_code == 200
    assert not r_q0.headers.get("content-encoding")

    r_tiny = client.get("/tiny-json", headers={"Accept-Encoding": "gzip"})
    assert r_tiny.status_code == 200
    assert not r_tiny.headers.get("content-encoding")

    r_sse = client.get("/sse", headers={"Accept-Encoding": "gzip"})
    assert r_sse.status_code == 200
    assert not r_sse.headers.get("content-encoding")
    assert r_sse.text.startswith("event: snapshot\n")

    r_part = client.get("/partial", headers={"Accept-Encoding": "gzip"})
    assert r_part.status_code == 206
    assert not r_part.headers.get("content-encoding")


def test_slim_snapshot_payload_strips_streaming_message_only():
    raw = {
        "generated_at": "2026-12-26T00:00:00Z",
        "items": [
            {
                "work_id": "w1",
                "title": "Demo",
                "state": "running",
                "last_preview": "working...",
                "worker": {
                    "running": True,
                    "model": "gpt-5.4",
                    "streaming_message": {"id": "m1", "text": "x" * 50000, "thinking": "y" * 50000},
                },
            },
            {"work_id": "w2", "title": "Manual", "state": "manual", "worker": None},
        ],
    }
    slim = _slim_snapshot_payload(raw)
    assert slim["slim"] is True
    assert slim["items"][0]["worker"]["streaming_message"] is None
    assert slim["items"][0]["worker"]["running"] is True
    assert slim["items"][0]["title"] == "Demo"
    assert slim["items"][1]["worker"] is None
    # Original input is not mutated
    assert raw["items"][0]["worker"]["streaming_message"] is not None


def test_relay_index_cache_lifecycle():
    st = _RelayState()
    st.put_cached_index("nodeA", "text/html; charset=utf-8", b"<html>v1</html>")
    cached = st.get_cached_index("nodeA")
    assert cached is not None
    assert cached[0] == "text/html; charset=utf-8"
    assert cached[1] == b"<html>v1</html>"
    st.clear_node_dist_cache("nodeA")
    assert st.get_cached_index("nodeA") is None


def test_forward_http_via_tunnel_decompresses_body_gz():
    class _FakeWS:
        def __init__(self, payload: bytes, use_gz: bool):
            self.payload = payload
            self.use_gz = use_gz

        async def send_text(self, raw: str) -> None:
            msg = json.loads(raw)
            req_id = msg["id"]
            fut = tunnel.pending_http.pop(req_id, None)
            if fut and not fut.done():
                data = gzip.compress(self.payload, compresslevel=5) if self.use_gz else self.payload
                resp = {
                    "type": "http_resp",
                    "id": req_id,
                    "status": 200,
                    "headers": {"content-type": "application/json"},
                    "body_b64": base64.b64encode(data).decode("ascii"),
                }
                if self.use_gz:
                    resp["body_gz"] = True
                fut.set_result(resp)

    sample = json.dumps({"hello": "swarmunity" * 200}).encode("utf-8")

    for use_gz in (True, False):
        tunnel = _NodeTunnel(node_id="test_gz_node", ws=_FakeWS(sample, use_gz), hostname="pc")
        relay_state.tunnels["test_gz_node"] = tunnel
        try:
            status, headers, body = asyncio.run(
                _forward_http_via_tunnel("test_gz_node", "GET", "/api/snapshot", query="slim=1", timeout=5.0)
            )
            assert status == 200
            assert headers["content-type"] == "application/json"
            assert body == sample
        finally:
            relay_state.tunnels.pop("test_gz_node", None)
