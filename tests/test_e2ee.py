"""End-to-End Encryption (E2EE) tests across crypto, ui_server, bridge strict guard, and relay CORS/Bearer auth."""

from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path

import pytest
from fastapi import HTTPException
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient
from starlette.requests import Request

from zhongling import bridge as bridge_mod, e2ee as e2ee_mod, relay as relay_mod, ui_server
from zhongling.e2ee import (
    E2EEManager,
    E2EE_VERSION,
    compute_totp,
    decrypt_packet,
    derive_master_key,
    derive_subkeys,
    encrypt_packet,
    invalidate_strict_cache,
    is_e2ee_strict_enabled,
    pack_inner_frame,
    unpack_inner_frame,
)


def test_e2ee_manager_crypto_roundtrip_and_anti_replay(tmp_path: Path):
    cfg = tmp_path / "e2ee.json"
    mgr = E2EEManager(config_file=cfg)
    assert mgr.get_public_status()["enabled"] is False

    # Short passphrase rejected
    with pytest.raises(ValueError):
        mgr.configure(passphrase="short")

    # Configure custom passphrase (once opted-in, defaults to strict=True)
    st = mgr.configure(passphrase="my-super-secret-passphrase!", iterations=100_000)
    assert st["enabled"] is True
    assert st["strict"] is True
    assert st["totp_enabled"] is False
    assert len(st["key_id"]) == 16
    assert st["salt_b64"]

    # Raw passphrase is NEVER written to disk
    raw_disk = cfg.read_text(encoding="utf-8")
    assert "my-super-secret-passphrase!" not in raw_disk
    assert "master_key_b64" in raw_disk

    # Browser-side equivalent derivation matches key_id & keys
    salt = base64.b64decode(st["salt_b64"])
    mk = derive_master_key("my-super-secret-passphrase!", salt, iterations=100_000)
    sub = derive_subkeys(mk)
    assert sub["key_id"] == st["key_id"]

    # Wrong passphrase produces a different key_id
    wrong_sub = derive_subkeys(derive_master_key("wrong-passphrase-123", salt, iterations=100_000))
    assert wrong_sub["key_id"] != st["key_id"]

    # Encrypt RPC request -> server decrypts -> server encrypts response -> client decrypts
    req_id = "req-001"
    inner_req = pack_inner_frame(
        {"id": req_id, "ts": int(time.time()), "method": "POST", "path": "/api/language", "query": "", "headers": {}},
        b'{"mode":"zh"}',
    )
    req_pkt = encrypt_packet(sub["c2s"], inner_req, aad=b"swarmunity-e2ee-v1:c2s")
    hdr, body = mgr.decrypt_rpc_request(req_pkt)
    assert hdr["id"] == req_id
    assert hdr["path"] == "/api/language"
    assert body == b'{"mode":"zh"}'

    # Replay of same req_id is rejected!
    with pytest.raises(PermissionError):
        mgr.decrypt_rpc_request(req_pkt)

    # Response encryption binds to req_id in AAD
    resp_pkt = mgr.encrypt_rpc_response(
        req_id=req_id,
        status=200,
        headers={"content-type": "application/json"},
        body=b'{"ok":true}',
    )
    plain_resp = decrypt_packet(sub["s2c"], resp_pkt, aad=f"swarmunity-e2ee-v1:s2c:{req_id}".encode())
    rhdr, rbody = unpack_inner_frame(plain_resp)
    assert rhdr["id"] == req_id and rhdr["status"] == 200 and rbody == b'{"ok":true}'

    # Swapped req_id AAD fails authentication
    with pytest.raises(PermissionError):
        decrypt_packet(sub["s2c"], resp_pkt, aad=b"swarmunity-e2ee-v1:s2c:other-req")

    # SSE event encryption round-trip
    enc_sse = json.loads(mgr.encrypt_sse_event("stream-9", 1, "snapshot", '{"items":[]}'))
    assert enc_sse["v"] == E2EE_VERSION and enc_sse["seq"] == 1
    sse_plain = AESGCM(sub["sse"]).decrypt(
        base64.b64decode(enc_sse["iv"]),
        base64.b64decode(enc_sse["ct"]),
        b"swarmunity-e2ee-v1:sse:stream-9:1",
    )
    assert json.loads(sse_plain.decode("utf-8")) == {"event": "snapshot", "data": '{"items":[]}'}

    # Strict toggle + cache helper
    invalidate_strict_cache()
    assert is_e2ee_strict_enabled(cfg) is True
    st2 = mgr.configure(strict=False)
    assert st2["strict"] is False
    assert is_e2ee_strict_enabled(cfg) is False
    st2b = mgr.configure(strict=True)
    assert st2b["strict"] is True
    assert is_e2ee_strict_enabled(cfg) is True

    # Disable clears strict
    st3 = mgr.disable()
    assert st3["enabled"] is False and st3["strict"] is False
    assert is_e2ee_strict_enabled(cfg) is False


def test_e2ee_replay_cache_never_evicts_live_request_ids(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    config_file = tmp_path / "e2ee-replay-capacity.json"
    mgr = E2EEManager(config_file=config_file)
    status = mgr.configure(passphrase="capacity-test-passphrase", iterations=100_000)
    salt = base64.b64decode(status["salt_b64"])
    c2s_key = derive_subkeys(
        derive_master_key("capacity-test-passphrase", salt, iterations=100_000)
    )["c2s"]
    monkeypatch.setattr(e2ee_mod, "E2EE_MAX_NONCE_CACHE", 2)

    def packet(req_id: str) -> bytes:
        frame = pack_inner_frame(
            {"id": req_id, "ts": int(time.time()), "method": "GET", "path": "/api/language", "query": "", "headers": {}}
        )
        return encrypt_packet(c2s_key, frame, aad=b"swarmunity-e2ee-v1:c2s")

    first = packet("capacity-first")
    second = packet("capacity-second")
    third = packet("capacity-third")
    mgr.decrypt_rpc_request(first)
    mgr.decrypt_rpc_request(second)
    restarted_mgr = E2EEManager(config_file=config_file)

    # At capacity, fail closed instead of evicting an unexpired ID and reopening replay.
    with pytest.raises(PermissionError, match="replay cache is full"):
        restarted_mgr.decrypt_rpc_request(third)
    with pytest.raises(PermissionError):
        restarted_mgr.decrypt_rpc_request(first)
    replay_db = config_file.with_suffix(".replay.sqlite3")
    if os.name == "posix":
        assert replay_db.stat().st_mode & 0o777 == 0o600


def test_e2ee_rpc_body_limits_stop_streaming_at_configured_cap(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(ui_server, "_E2EE_MAX_RPC_BYTES", 4)
    monkeypatch.setattr(relay_mod, "E2EE_RPC_MAX_REQUEST_BYTES", 4)

    def make_request(chunks: list[bytes], content_length: bytes | None = None):
        received = 0

        async def receive():
            nonlocal received
            if received >= len(chunks):
                return {"type": "http.request", "body": b"", "more_body": False}
            body = chunks[received]
            received += 1
            return {"type": "http.request", "body": body, "more_body": received < len(chunks)}

        headers = [(b"content-length", content_length)] if content_length is not None else []
        scope = {
            "type": "http",
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/e2ee/rpc",
            "raw_path": b"/api/e2ee/rpc",
            "query_string": b"",
            "headers": headers,
            "server": ("test", 80),
            "client": ("127.0.0.1", 12345),
        }
        return Request(scope, receive), lambda: received

    async def run_checks():
        for read_bounded in (
            ui_server._read_bounded_e2ee_rpc_body,
            relay_mod._read_bounded_e2ee_rpc_body,
        ):
            request, received = make_request([b"123", b"45", b"must-not-read"])
            with pytest.raises(HTTPException) as exc:
                await read_bounded(request)
            assert exc.value.status_code == 413
            assert received() == 2

            request, received = make_request([b"must-not-read"], b"999")
            with pytest.raises(HTTPException) as exc:
                await read_bounded(request)
            assert exc.value.status_code == 413
            assert received() == 0

            request, _ = make_request([b"12", b"34"])
            assert await read_bounded(request) == b"1234"
            request, received = make_request([b"123", b"45", b"must-not-read"], b"1")
            with pytest.raises(HTTPException) as exc:
                await read_bounded(request)
            assert exc.value.status_code == 413
            assert received() == 2
            for declared in (b"-1", b"invalid"):
                request, received = make_request([b"must-not-read"], declared)
                with pytest.raises(HTTPException) as exc:
                    await read_bounded(request)
                assert exc.value.status_code == 400
                assert received() == 0

    import asyncio

    asyncio.run(run_checks())


def test_ui_server_e2ee_rpc_and_bridge_isolation(tmp_path: Path, monkeypatch):
    mgr = E2EEManager(config_file=tmp_path / "e2ee.json")
    monkeypatch.setattr(ui_server, "e2ee_mgr", mgr)
    client = TestClient(ui_server.app)

    # Localhost (no X-Swarmunity-Via-Bridge) can configure E2EE (defaults to strict=True)
    r_cfg = client.post("/api/e2ee/config", json={"passphrase": "local-e2ee-password-99"})
    assert r_cfg.status_code == 200
    st = r_cfg.json()
    assert st["enabled"] is True and st["strict"] is True and st["totp_enabled"] is False

    # Plaintext request over bridge CANNOT read or modify /api/e2ee/config!
    assert client.get("/api/e2ee/config", headers={"X-Swarmunity-Via-Bridge": "1"}).status_code == 403
    assert (
        client.post(
            "/api/e2ee/config",
            headers={"X-Swarmunity-Via-Bridge": "1"},
            json={"disable": True},
        ).status_code
        == 403
    )

    # /api/e2ee/status IS readable over bridge (non-secret KDF params only)
    r_st = client.get("/api/e2ee/status", headers={"X-Swarmunity-Via-Bridge": "1"})
    assert r_st.status_code == 200
    assert "master_key_b64" not in r_st.text
    assert r_st.json()["key_id"] == st["key_id"]

    # Encrypted RPC over bridge succeeds AND can even manage /api/e2ee/config securely!
    salt = base64.b64decode(st["salt_b64"])
    sub = derive_subkeys(derive_master_key("local-e2ee-password-99", salt, iterations=st["iterations"]))

    req_id = "rpc-lang-1"
    pkt = encrypt_packet(
        sub["c2s"],
        pack_inner_frame(
            {"id": req_id, "ts": int(time.time()), "method": "GET", "path": "/api/language", "query": "", "headers": {}},
            b"",
        ),
        aad=b"swarmunity-e2ee-v1:c2s",
    )
    r_rpc = client.post(
        "/api/e2ee/rpc",
        headers={"X-Swarmunity-Via-Bridge": "1", "Content-Type": "application/octet-stream"},
        content=pkt,
    )
    assert r_rpc.status_code == 200
    assert r_rpc.headers.get("x-swarmunity-e2ee") == "1"
    rhdr, rbody = unpack_inner_frame(decrypt_packet(sub["s2c"], r_rpc.content, aad=f"swarmunity-e2ee-v1:s2c:{req_id}".encode()))
    assert rhdr["status"] == 200
    assert json.loads(rbody.decode("utf-8"))["ok"] is True

    # Encrypted RPC toggling strict=True works even when outer request came via bridge!
    req_id2 = "rpc-strict-1"
    pkt2 = encrypt_packet(
        sub["c2s"],
        pack_inner_frame(
            {
                "id": req_id2,
                "ts": int(time.time()),
                "method": "POST",
                "path": "/api/e2ee/config",
                "query": "",
                "headers": {"content-type": "application/json"},
            },
            b'{"strict":true}',
        ),
        aad=b"swarmunity-e2ee-v1:c2s",
    )
    r_rpc2 = client.post(
        "/api/e2ee/rpc",
        headers={"X-Swarmunity-Via-Bridge": "1", "Content-Type": "application/octet-stream"},
        content=pkt2,
    )
    assert r_rpc2.status_code == 200
    rhdr2, rbody2 = unpack_inner_frame(
        decrypt_packet(sub["s2c"], r_rpc2.content, aad=f"swarmunity-e2ee-v1:s2c:{req_id2}".encode())
    )
    assert rhdr2["status"] == 200
    assert json.loads(rbody2.decode("utf-8"))["strict"] is True

    # Bridge strict path allowlist helper
    assert bridge_mod._is_path_allowed_in_strict_e2ee("/api/e2ee/status") is True
    assert bridge_mod._is_path_allowed_in_strict_e2ee("/api/e2ee/rpc") is True
    assert bridge_mod._is_path_allowed_in_strict_e2ee("/api/collab/room/abc-123/state") is True
    assert bridge_mod._is_path_allowed_in_strict_e2ee("/api/collab/room/abc-123/send") is True
    assert bridge_mod._is_path_allowed_in_strict_e2ee("/api/collab/room/../snapshot") is False
    assert bridge_mod._is_path_allowed_in_strict_e2ee("/api/snapshot") is False
    assert bridge_mod._is_path_allowed_in_strict_e2ee("/api/e2ee/config") is False
    assert bridge_mod._is_path_allowed_in_strict_e2ee("/api/e2ee/../snapshot") is False
    bridge_src = Path(bridge_mod.__file__).read_text(encoding="utf-8")
    assert '"x-swarmunity-e2ee"' in bridge_src


def test_relay_cors_bearer_auth_and_csrf_protection(tmp_path: Path, monkeypatch):
    cfg = tmp_path / "relay_server.json"
    cfg.write_text(
        json.dumps(
            {
                "cookie_secret": "e2ee-cors-test-cookie-secret-32ch!",
                "nodes": [
                    {"node_id": "alice", "access_password": "alice-password-1", "tunnel_secret": "alice-sec"},
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ZHONGLING_RELAY_SERVER_CONFIG", str(cfg))
    monkeypatch.delenv("ZHONGLING_NODES", raising=False)
    monkeypatch.delenv("ZHONGLING_NODE_ID", raising=False)
    relay_mod.relay_state._load_config()
    relay_mod.relay_state.failed_logins.clear()
    relay_mod.relay_state.failed_node_logins.clear()

    client = TestClient(relay_mod.app)
    gh_origin = "https://swfly.github.io"

    # Preflight OPTIONS allowed for trusted HTTPS origin on /api/e2ee/rpc
    r_opt = client.options("/api/e2ee/rpc", headers={"Origin": gh_origin})
    assert r_opt.status_code == 204
    assert r_opt.headers.get("access-control-allow-origin") == gh_origin
    assert "access-control-allow-credentials" not in {k.lower() for k in r_opt.headers.keys()}

    # Cross-origin login with return_token=True yields Bearer session_token
    r_login = client.post(
        "/api/auth/login",
        headers={"Origin": gh_origin, "Sec-Fetch-Site": "cross-site"},
        json={"node_id": "alice", "password": "alice-password-1", "return_token": True},
    )
    assert r_login.status_code == 200
    assert r_login.headers.get("access-control-allow-origin") == gh_origin
    tok = r_login.json().get("session_token")
    assert tok

    # Cross-origin cookie-only POST without Bearer is STILL blocked by CSRF guard!
    r_csrf = client.post(
        "/api/e2ee/rpc",
        headers={"Origin": gh_origin, "Sec-Fetch-Site": "cross-site"},
        content=b"fake",
    )
    assert r_csrf.status_code == 403

    # Cross-origin POST to non-E2EE plaintext route is STILL blocked even with Bearer!
    r_plain = client.post(
        "/api/chat",
        headers={"Origin": gh_origin, "Sec-Fetch-Site": "cross-site", "Authorization": f"Bearer {tok}"},
        json={"message": "hi"},
    )
    assert r_plain.status_code == 403

    # Authenticated browser handoff endpoint (same-origin cookie -> passwordless GitHub Pages URL)
    r_unauth = TestClient(relay_mod.app).post("/api/e2ee/handoff")
    assert r_unauth.status_code == 401
    r_handoff = TestClient(relay_mod.app).post(
        "/api/e2ee/handoff",
        cookies={"zl_relay_session": tok},
        headers={"Host": "r1.example.com", "X-Forwarded-Proto": "https"},
    )
    assert r_handoff.status_code == 200
    hd = r_handoff.json()
    assert hd["ok"] is True
    assert hd["node_id"] == "alice"
    assert hd["relay_url"] == "https://r1.example.com"
    assert hd["session_token"]
    assert relay_mod.relay_state.verify_e2ee_handoff_token(hd["session_token"]) == "alice"
    assert relay_mod.relay_state.verify_session_token(hd["session_token"]) is None
    assert hd["url"].startswith("https://swfly.github.io/Swarmunity/#relay=https%3A%2F%2Fr1.example.com&node=alice&token=")

    # Cross-origin GET /api/e2ee/status with valid Bearer authenticates cleanly (503 since tunnel offline, NOT 401/403!)
    r_st = client.get(
        "/api/e2ee/status",
        headers={"Origin": gh_origin, "Authorization": f"Bearer {tok}"},
    )
    assert r_st.status_code == 503
    assert r_st.headers.get("access-control-allow-origin") == gh_origin

    # Passwordless handoff token mint via node tunnel credentials
    r_bad_mint = client.post(
        "/relay/e2ee/session-token",
        headers={"X-Zhongling-Node-Id": "alice", "X-Zhongling-Tunnel-Secret": "wrong"},
    )
    assert r_bad_mint.status_code == 401

    r_mint = client.post(
        "/relay/e2ee/session-token",
        headers={"X-Zhongling-Node-Id": "alice", "X-Zhongling-Tunnel-Secret": "alice-sec"},
    )
    assert r_mint.status_code == 200
    minted_tok = r_mint.json()["session_token"]
    assert r_mint.json()["ttl_sec"] == relay_mod.relay_state.e2ee_handoff_ttl_sec
    assert minted_tok
    assert relay_mod.relay_state.verify_e2ee_handoff_token(minted_tok) == "alice"
    assert relay_mod.relay_state.verify_session_token(minted_tok) is None
    r_st2 = client.get(
        "/api/e2ee/status",
        headers={"Origin": gh_origin, "Authorization": f"Bearer {minted_tok}"},
    )
    assert r_st2.status_code == 503
    # Handoff bearer only authenticates the three E2EE transport endpoints.
    r_scope_denied = client.get(
        "/relay/a2a/peers",
        headers={"Authorization": f"Bearer {minted_tok}"},
    )
    assert r_scope_denied.status_code == 401
    r_normal_session_denied = client.get(
        "/api/console/overview",
        headers={"Authorization": f"Bearer {minted_tok}"},
    )
    assert r_normal_session_denied.status_code == 401
    cred = relay_mod.relay_state.nodes["alice"]
    previous_password_updated_at = cred.password_updated_at
    cred.password_updated_at = int(time.time()) + 5
    assert relay_mod.relay_state.verify_e2ee_handoff_token(minted_tok) is None
    cred.password_updated_at = previous_password_updated_at
    original_time = relay_mod.time.time
    with monkeypatch.context() as clock_patch:
        clock_patch.setattr(relay_mod.time, "time", lambda: original_time() + relay_mod.relay_state.e2ee_handoff_ttl_sec + 2)
        assert relay_mod.relay_state.verify_e2ee_handoff_token(minted_tok) is None


def test_e2ee_optional_totp_2fa_enforcement(tmp_path: Path, monkeypatch):
    mgr = E2EEManager(config_file=tmp_path / "e2ee_totp.json")
    monkeypatch.setattr(ui_server, "e2ee_mgr", mgr)
    client = TestClient(ui_server.app)

    st = client.post("/api/e2ee/config", json={"passphrase": "totp-test-passphrase!"}).json()
    salt = base64.b64decode(st["salt_b64"])
    sub = derive_subkeys(derive_master_key("totp-test-passphrase!", salt, iterations=st["iterations"]))

    # Setup 2FA locally
    setup = client.post("/api/e2ee/totp/setup").json()
    secret_b32 = setup["secret_b32"]
    assert setup["otpauth_uri"].startswith("otpauth://totp/")

    # Wrong code cannot activate 2FA
    assert client.post("/api/e2ee/totp/confirm", json={"code": "000000"}).status_code == 400

    # Valid code activates 2FA
    now_code = compute_totp(secret_b32)
    confirmed = client.post("/api/e2ee/totp/confirm", json={"code": now_code})
    assert confirmed.status_code == 200
    assert confirmed.json()["totp_enabled"] is True

    def _rpc(req_id: str, method: str, path: str, body: bytes = b"", headers: dict | None = None):
        hdrs = dict(headers or {})
        pkt = encrypt_packet(
            sub["c2s"],
            pack_inner_frame({"id": req_id, "ts": int(time.time()), "method": method, "path": path, "query": "", "headers": hdrs}, body),
            aad=b"swarmunity-e2ee-v1:c2s",
        )
        r = client.post("/api/e2ee/rpc", headers={"X-Swarmunity-Via-Bridge": "1", "Content-Type": "application/octet-stream"}, content=pkt)
        assert r.status_code == 200
        rhdr, rbody = unpack_inner_frame(decrypt_packet(sub["s2c"], r.content, aad=f"swarmunity-e2ee-v1:s2c:{req_id}".encode()))
        return rhdr["status"], json.loads(rbody.decode("utf-8"))

    # Without unlock_token, normal encrypted RPC is blocked with inner 401 totp_required!
    s1, d1 = _rpc("no-tok-1", "GET", "/api/language")
    assert s1 == 401 and d1["totp_required"] is True

    # Replaying the exact same step code used during confirm is rejected!
    s_rep, _ = _rpc("verify-rep", "POST", "/api/e2ee/verify-totp", json.dumps({"code": now_code}).encode(), {"content-type": "application/json"})
    assert s_rep == 401

    # Next time step code succeeds and issues an unlock_token
    next_code = compute_totp(secret_b32, step_offset=1)
    s_ok, d_ok = _rpc("verify-ok", "POST", "/api/e2ee/verify-totp", json.dumps({"code": next_code}).encode(), {"content-type": "application/json"})
    assert s_ok == 200
    utok = d_ok["unlock_token"]
    assert utok

    # With unlock_token, encrypted RPC succeeds!
    s2, d2 = _rpc("with-tok-1", "GET", "/api/language", headers={"x-e2ee-unlock-token": utok})
    assert s2 == 200 and d2["ok"] is True

    # Disabling 2FA removes the unlock_token requirement
    assert client.post("/api/e2ee/totp/disable").status_code == 200
    s3, d3 = _rpc("after-disable", "GET", "/api/language")
    assert s3 == 200 and d3["ok"] is True
