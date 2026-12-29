"""Unit & integration tests for chunked large-file uploads, streaming download, and RelayTransferGuard."""

from __future__ import annotations

import asyncio
import hashlib
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from zhongling import chat_attachments, relay, ui_server, uploads
from zhongling.transfer_guard import RelayTransferGuard, TransferLimitExceeded


# ---------------------------------------------------------------------------
# 1. ChunkedUploadManager unit tests
# ---------------------------------------------------------------------------


def test_chunked_upload_manager_happy_path_and_sha256(tmp_path: Path):
    mgr = uploads.ChunkedUploadManager(uploads_dir=tmp_path)
    payload = b"PK\x03\x04" + b"A" * 1024 + b"B" * 2048 + b"C" * 512
    digest = hashlib.sha256(payload).hexdigest()

    st = mgr.start("big_archive.zip", len(payload), "application/zip")
    uid = st["upload_id"]
    assert st["chunk_size"] == uploads.CHUNK_SIZE_BYTES
    assert (tmp_path / ".chunk_tmp" / f"{uid}.part").is_file()

    c1 = mgr.append_chunk(uid, payload[:1028], index=0, offset=0)
    assert c1["received_bytes"] == 1028 and c1["complete"] is False
    c2 = mgr.append_chunk(uid, payload[1028:3076], index=1, offset=1028)
    assert c2["received_bytes"] == 3076 and c2["complete"] is False
    c3 = mgr.append_chunk(uid, payload[3076:], index=2, offset=3076)
    assert c3["received_bytes"] == len(payload) and c3["complete"] is True

    meta = mgr.finish(uid, expected_sha256=digest)
    assert meta["kind"] == "file"
    assert meta["name"] == "big_archive.zip"
    assert meta["size"] == len(payload)
    assert meta["sha256"] == digest
    assert meta["url"].startswith("/api/uploads/file-") and meta["url"].endswith(".zip")

    stored = tmp_path / meta["url"].removeprefix("/api/uploads/")
    assert stored.is_file()
    assert stored.read_bytes() == payload
    assert not (tmp_path / ".chunk_tmp" / f"{uid}.part").exists()


def test_chunked_upload_manager_validation_and_abort(tmp_path: Path):
    mgr = uploads.ChunkedUploadManager(uploads_dir=tmp_path, max_bytes_fn=lambda: 1024)

    with pytest.raises(uploads.InvalidUploadError):
        mgr.start("empty.zip", 0)
    with pytest.raises(uploads.InvalidUploadError):
        mgr.start("too_big.zip", 2048)

    st = mgr.start("test.zip", 20)
    uid = st["upload_id"]

    # Wrong index / wrong offset
    with pytest.raises(uploads.InvalidUploadError):
        mgr.append_chunk(uid, b"1234567890", index=1, offset=0)
    with pytest.raises(uploads.InvalidUploadError):
        mgr.append_chunk(uid, b"1234567890", index=0, offset=5)

    mgr.append_chunk(uid, b"0123456789", index=0, offset=0)
    # Incomplete finish rejected
    with pytest.raises(uploads.InvalidUploadError):
        mgr.finish(uid)

    # Overflow rejected
    with pytest.raises(uploads.InvalidUploadError):
        mgr.append_chunk(uid, b"x" * 11, index=1, offset=10)

    # Abort cleans up part file and is idempotent
    assert mgr.abort(uid) is True
    assert not (tmp_path / ".chunk_tmp" / f"{uid}.part").exists()
    assert mgr.abort(uid) is False

    # Bad sha256 deletes part file
    st2 = mgr.start("badhash.zip", 5)
    mgr.append_chunk(st2["upload_id"], b"hello", index=0, offset=0)
    with pytest.raises(uploads.InvalidUploadError):
        mgr.finish(st2["upload_id"], expected_sha256="0" * 64)
    assert not (tmp_path / ".chunk_tmp" / f"{st2['upload_id']}.part").exists()


def test_chunked_upload_manager_ttl_cleanup(tmp_path: Path):
    mgr = uploads.ChunkedUploadManager(uploads_dir=tmp_path, ttl_sec=60)
    st = mgr.start("stale.zip", 100)
    uid = st["upload_id"]
    part = tmp_path / ".chunk_tmp" / f"{uid}.part"
    orphan = tmp_path / ".chunk_tmp" / "orphan.part"
    orphan.write_bytes(b"old")
    old_ts = time.time() - 120
    os.utime(orphan, (old_ts, old_ts))

    removed = mgr.cleanup_expired(now=time.time() + 120)
    assert removed >= 2
    assert not part.exists()
    assert not orphan.exists()


def test_max_large_upload_env_override(monkeypatch):
    monkeypatch.delenv("SWARMUNITY_MAX_UPLOAD_MB", raising=False)
    assert uploads.get_max_large_upload_bytes() == 500 * 1024 * 1024
    monkeypatch.setenv("SWARMUNITY_MAX_UPLOAD_MB", "1024")
    assert uploads.get_max_large_upload_bytes() == 1024 * 1024 * 1024
    monkeypatch.setenv("SWARMUNITY_MAX_UPLOAD_MB", "99999")
    assert uploads.get_max_large_upload_bytes() == 2048 * 1024 * 1024
    monkeypatch.setenv("SWARMUNITY_MAX_UPLOAD_MB", "5")
    assert uploads.get_max_large_upload_bytes() == 24 * 1024 * 1024


# ---------------------------------------------------------------------------
# 2. ui_server chunked upload & >24MB streaming download tests
# ---------------------------------------------------------------------------


def test_ui_chunked_upload_routes_and_large_file_download(tmp_path: Path, monkeypatch):
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ui_server, "UPLOADS_DIR", uploads_dir)
    monkeypatch.setattr(ui_server, "_chunk_upload_mgr", uploads.ChunkedUploadManager(uploads_dir=uploads_dir))

    client = TestClient(ui_server.app)
    try:
        # 1) Chunked HTTP start -> chunk x2 -> finish
        data = b"PK\x03\x04" + b"Z" * 8192
        r_start = client.post(
            "/api/chat/upload/start",
            json={"filename": "dataset.zip", "size": len(data), "mime_type": "application/zip"},
        )
        assert r_start.status_code == 200, r_start.text
        uid = r_start.json()["upload_id"]

        r_c1 = client.post(
            "/api/chat/upload/chunk",
            params={"upload_id": uid, "index": 0, "offset": 0},
            content=data[:4096],
            headers={"Content-Type": "application/octet-stream"},
        )
        assert r_c1.status_code == 200, r_c1.text
        assert r_c1.json()["complete"] is False

        r_c2 = client.post(
            "/api/chat/upload/chunk",
            params={"upload_id": uid, "index": 1, "offset": 4096},
            content=data[4096:],
            headers={"Content-Type": "application/octet-stream"},
        )
        assert r_c2.status_code == 200, r_c2.text
        assert r_c2.json()["complete"] is True

        r_fin = client.post("/api/chat/upload/finish", params={"upload_id": uid})
        assert r_fin.status_code == 200, r_fin.text
        fin_json = r_fin.json()
        assert fin_json["attachment"]["url"] == fin_json["file"]["url"]
        assert fin_json["attachment"]["size"] == len(data)

        # 2) Oversized single chunk (> 4 MiB) rejected with 413
        r_start2 = client.post("/api/chat/upload/start", json={"filename": "x.zip", "size": 10 * 1024 * 1024})
        uid2 = r_start2.json()["upload_id"]
        r_big = client.post(
            "/api/chat/upload/chunk",
            params={"upload_id": uid2, "index": 0, "offset": 0},
            content=b"a" * (uploads.MAX_CHUNK_BYTES + 1),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert r_big.status_code == 413
        r_abort = client.post("/api/chat/upload/abort", params={"upload_id": uid2})
        assert r_abort.status_code == 200 and r_abort.json()["aborted"] is True

        # 3) >24 MiB file prepares cleanly in chat_attachments and streams on GET without Range
        big_size = 25 * 1024 * 1024
        big_fname = "file-1700000000000-abcdef.zip"
        big_path = uploads_dir / big_fname
        with big_path.open("wb") as fh:
            fh.seek(big_size - 4)
            fh.write(b"END!")
        att = {
            "id": "abcdef",
            "kind": "file",
            "name": "测试大包.zip",
            "url": f"/api/uploads/{big_fname}",
            "mime_type": "application/zip",
            "size": big_size,
        }
        prepared = chat_attachments.prepare(uploads_dir, [att])
        assert len(prepared) == 1 and prepared[0]["size"] == big_size

        # Range GET -> 206
        r_rng = client.get(f"/api/uploads/{big_fname}", headers={"Range": "bytes=0-15"})
        assert r_rng.status_code == 206
        assert len(r_rng.content) == 16

        # Full GET without Range -> 200 via FileResponse (previously raised 500 > 24MB!)
        with client.stream("GET", f"/api/uploads/{big_fname}", params={"name": "测试大包.zip"}) as r_full:
            assert r_full.status_code == 200
            assert r_full.headers["x-content-type-options"] == "nosniff"
            assert "sandbox" in r_full.headers["content-security-policy"]
            assert "filename*=UTF-8''" in r_full.headers["content-disposition"]
            total_read = sum(len(chunk) for chunk in r_full.iter_bytes(chunk_size=1024 * 1024))
            assert total_read == big_size
    finally:
        client.close()


# ---------------------------------------------------------------------------
# 3. RelayTransferGuard unit tests (pacing, concurrency, hourly/daily quota)
# ---------------------------------------------------------------------------


def test_transfer_guard_rate_pacing_and_isolation():
    now = [1000.0]
    sleeps: list[float] = []

    async def fake_sleep(sec: float) -> None:
        sleeps.append(sec)
        now[0] += sec

    guard = RelayTransferGuard(clock=lambda: now[0], sleep_fn=fake_sleep)
    guard.configure({"rate_mb_per_sec": 3.0, "burst_mb": 4.0, "max_concurrent": 2, "hourly_mb": 500, "daily_mb": 2048})

    async def _run():
        # First 2 chunks (2 MiB each = 4 MiB burst) pass with 0 sleep
        w1 = await guard.pace("alice", 2 * 1024 * 1024)
        w2 = await guard.pace("alice", 2 * 1024 * 1024)
        assert w1 == 0.0 and w2 == 0.0
        # 3rd 2 MiB chunk exceeds burst -> sleeps 2/3 s (~0.667s)
        w3 = await guard.pace("alice", 2 * 1024 * 1024)
        assert abs(w3 - (2.0 / 3.0)) < 0.01
        # Different node ("bob") has independent bucket -> 0 sleep
        w_bob = await guard.pace("bob", 2 * 1024 * 1024)
        assert w_bob == 0.0

    asyncio.run(_run())
    assert len(sleeps) == 1


def test_transfer_guard_concurrency_and_sliding_quotas():
    now = [10_000.0]
    guard = RelayTransferGuard(clock=lambda: now[0])
    guard.configure(
        {
            "rate_mb_per_sec": 0,
            "max_concurrent": 2,
            "hourly_mb": 10,
            "daily_mb": 15,
            "node_overrides": {"vip": {"hourly_mb": 100, "daily_mb": 500}},
        }
    )

    # Concurrency cap
    guard.acquire_slot("alice")
    guard.acquire_slot("alice")
    with pytest.raises(TransferLimitExceeded) as exc_c:
        guard.acquire_slot("alice")
    assert exc_c.value.code == "concurrency_limit_exceeded"
    guard.release_slot("alice")
    guard.acquire_slot("alice")
    guard.release_slot("alice")
    guard.release_slot("alice")

    # Hourly quota (10 MiB)
    guard.record_bytes("alice", 8 * 1024 * 1024)
    # 2 MiB fits (8 + 2 == 10)
    guard.check_quota("alice", 2 * 1024 * 1024)
    # 3 MiB exceeds hourly limit
    with pytest.raises(TransferLimitExceeded) as exc_h:
        guard.check_quota("alice", 3 * 1024 * 1024)
    assert exc_h.value.code == "hourly_quota_exceeded"

    # VIP node override is unaffected
    guard.check_quota("vip", 50 * 1024 * 1024)

    # Advance 61 minutes -> hourly window resets, but daily still holds 8 MiB (limit 15 MiB)
    now[0] += 61 * 60
    guard.check_quota("alice", 7 * 1024 * 1024)
    with pytest.raises(TransferLimitExceeded) as exc_d:
        guard.check_quota("alice", 8 * 1024 * 1024)
    assert exc_d.value.code == "daily_quota_exceeded"

    # Advance 24 hours -> daily resets too
    now[0] += 24 * 3600 + 120
    guard.check_quota("alice", 10 * 1024 * 1024)


# ---------------------------------------------------------------------------
# 4. relay.py end-to-end HTTP proxy guard tests (429 on bulk, 200 on normal chat)
# ---------------------------------------------------------------------------


def test_relay_proxy_enforces_quota_without_blocking_chat(monkeypatch):
    guard = RelayTransferGuard()
    guard.configure({"rate_mb_per_sec": 0, "max_concurrent": 2, "hourly_mb": 4, "daily_mb": 10})
    monkeypatch.setattr(relay.relay_state, "transfer_guard", guard)
    monkeypatch.setattr(relay, "_require_authed_node", lambda _req: "test-node")

    async def fake_forward(node_id, method, path, query="", headers=None, body=b"", timeout=180.0):
        return 200, {"content-type": "application/json"}, b'{"ok":true}'

    monkeypatch.setattr(relay, "_forward_http_via_tunnel", fake_forward)

    client = TestClient(relay.app)
    try:
        # 1) Start exceeding hourly quota (5 MiB > 4 MiB) -> immediate 429
        r_over = client.post("/api/chat/upload/start", json={"filename": "a.zip", "size": 5 * 1024 * 1024})
        assert r_over.status_code == 429
        assert "Retry-After" in r_over.headers

        # 2) Two 2 MiB chunks succeed (total 4 MiB == hourly limit)
        chunk_bytes = b"X" * (2 * 1024 * 1024)
        for i in range(2):
            r_ok = client.post(
                "/api/chat/upload/chunk",
                params={"upload_id": "a" * 32, "index": i, "offset": i * len(chunk_bytes)},
                content=chunk_bytes,
                headers={"Content-Type": "application/octet-stream"},
            )
            assert r_ok.status_code == 200, r_ok.text

        # 3) Next chunk hits hourly 429
        r_429 = client.post(
            "/api/chat/upload/chunk",
            params={"upload_id": "a" * 32, "index": 2, "offset": 2 * len(chunk_bytes)},
            content=b"Y" * 1024,
            headers={"Content-Type": "application/octet-stream"},
        )
        assert r_429.status_code == 429

        # 4) Normal chat & small media are completely unaffected!
        r_chat = client.post("/api/chat", json={"message": "hello"})
        assert r_chat.status_code == 200
        r_small_img = client.get("/api/uploads/img-1700000000000-abcdef.png")
        assert r_small_img.status_code == 200
    finally:
        client.close()


def test_relay_streaming_download_guard_enforces_quota_and_releases_slot(monkeypatch):
    from types import SimpleNamespace

    guard = RelayTransferGuard()
    guard.configure({"rate_mb_per_sec": 0, "max_concurrent": 1, "hourly_mb": 3, "daily_mb": 10})
    monkeypatch.setattr(relay.relay_state, "transfer_guard", guard)
    monkeypatch.setattr(relay, "_require_authed_node", lambda _req: "stream-node")
    monkeypatch.setitem(
        relay.relay_state.tunnels,
        "stream-node",
        SimpleNamespace(capabilities={"http_stream_bin"}),
    )

    payload_2mb = b"Z" * (2 * 1024 * 1024)

    async def fake_stream_forward(
        node_id,
        method,
        path,
        query="",
        headers=None,
        *,
        request=None,
        cache_key=None,
        on_start_check=None,
        start_timeout=45.0,
        chunk_timeout=60.0,
    ):
        is_small = "img-" in path
        body = b"PNG" if is_small else payload_2mb
        resp_headers = {"content-type": "application/octet-stream", "content-length": str(len(body))}
        if on_start_check is not None:
            on_start_check(200, resp_headers)

        async def _gen():
            yield body[: len(body) // 2]
            yield body[len(body) // 2 :]

        return 200, resp_headers, _gen()

    monkeypatch.setattr(relay, "_forward_http_stream_via_tunnel", fake_stream_forward)

    client = TestClient(relay.app)
    try:
        # 1) First 2 MiB download succeeds (2 MiB <= 3 MiB hourly limit), and releases concurrency slot
        r1 = client.get("/api/uploads/file-1700000000000-aaaaaa.zip")
        assert r1.status_code == 200 and len(r1.content) == len(payload_2mb)
        stats = guard.get_node_stats("stream-node")
        assert stats["active_transfers"] == 0
        assert stats["hourly_used_bytes"] == len(payload_2mb)

        # 2) Second 2 MiB download would exceed 3 MiB hourly limit -> rejected with 429, slot stays 0
        r2 = client.get("/api/uploads/file-1700000000000-bbbbbb.zip")
        assert r2.status_code == 429
        assert guard.get_node_stats("stream-node")["active_transfers"] == 0

        # 3) Small chat image (< 1 MiB) still streams cleanly with 200!
        r_img = client.get("/api/uploads/img-1700000000000-cccccc.png")
        assert r_img.status_code == 200 and r_img.content == b"PNG"
    finally:
        client.close()
