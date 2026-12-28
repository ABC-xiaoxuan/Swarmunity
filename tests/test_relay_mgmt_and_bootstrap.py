from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from zhongling import bridge as bridge_mod
from zhongling import relay as relay_mod


def _setup_relay_with_cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cfg: dict[str, Any]) -> Path:
    cfg_path = tmp_path / "relay_server.json"
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    monkeypatch.setenv("ZHONGLING_RELAY_SERVER_CONFIG", str(cfg_path))
    monkeypatch.delenv("RELAY_MGMT_TOKEN", raising=False)
    monkeypatch.delenv("RELAY_BOOTSTRAP_URL", raising=False)
    monkeypatch.delenv("ZHONGLING_NODES", raising=False)
    monkeypatch.delenv("ZHONGLING_NODE_ID", raising=False)
    monkeypatch.delenv("ZHONGLING_ACCESS_PASSWORD", raising=False)
    monkeypatch.delenv("ZHONGLING_TUNNEL_SECRET", raising=False)
    relay_mod.relay_state.tunnels.clear()
    relay_mod.relay_state._load_config()
    return cfg_path


class _FakeWS:
    def __init__(self) -> None:
        self.closed = False
        self.close_code: int | None = None
        self.close_reason: str = ""

    async def send_text(self, _text: str) -> None:
        pass

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed = True
        self.close_code = code
        self.close_reason = reason


def test_mgmt_routes_return_404_when_token_unconfigured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _setup_relay_with_cfg(
        tmp_path,
        monkeypatch,
        {"nodes": [{"node_id": "alice", "access_password": "pw1", "tunnel_secret": "sec1"}]},
    )
    client = TestClient(relay_mod.app)
    assert client.get("/internal/mgmt/nodes").status_code == 404
    assert client.put("/internal/mgmt/nodes/bob", json={"access_password": "pw2"}).status_code == 404
    assert client.delete("/internal/mgmt/nodes/alice").status_code == 404
    assert client.post("/internal/mgmt/nodes/alice/kick", json={"reason": "test"}).status_code == 404


def test_mgmt_auth_crud_secret_preservation_and_kick(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg_path = _setup_relay_with_cfg(
        tmp_path,
        monkeypatch,
        {
            "mgmt_token": "super-secret-mgmt-token",
            "nodes": [
                {
                    "node_id": "alice",
                    "access_password": "pw1",
                    "tunnel_secret": "keep-this-secret-verbatim",
                    "password_updated_at": 1700000000,
                }
            ],
        },
    )
    fake_ws = _FakeWS()
    relay_mod.relay_state.tunnels["alice"] = relay_mod._NodeTunnel(
        node_id="alice",
        ws=fake_ws,  # type: ignore[arg-type]
        hostname="alice-pc",
        supports_bootstrap=True,
        connected_at=1735365000.0,
    )

    client = TestClient(relay_mod.app)
    hdrs = {"Authorization": "Bearer super-secret-mgmt-token"}

    # Auth enforcement: missing -> 401, wrong -> 403
    assert client.get("/internal/mgmt/nodes").status_code == 401
    assert client.get("/internal/mgmt/nodes", headers={"Authorization": "Bearer wrong-token"}).status_code == 403

    # GET /internal/mgmt/nodes contract check
    r_list = client.get("/internal/mgmt/nodes", headers=hdrs)
    assert r_list.status_code == 200
    body = r_list.json()
    assert body["ok"] is True
    assert body["version"]
    assert body["configured_nodes"] == 1
    assert body["online_nodes"] == 1
    assert body["nodes"] == [
        {
            "node_id": "alice",
            "online": True,
            "hostname": "alice-pc",
            "connected_at": 1735365000,
            "password_updated_at": 1700000000,
            "supports_bootstrap": True,
        }
    ]

    # PUT new node WITH explicit tunnel_secret -> MUST preserve verbatim (never regenerate!)
    r_new = client.put(
        "/internal/mgmt/nodes/bob",
        headers=hdrs,
        json={"access_password": "bob-pw", "tunnel_secret": "exact-portal-secret-123"},
    )
    assert r_new.status_code == 200
    d_new = r_new.json()
    assert d_new["ok"] is True
    assert d_new["node_id"] == "bob"
    assert d_new["tunnel_secret"] == "exact-portal-secret-123"
    assert d_new["password_updated_at"] > 0
    assert relay_mod.relay_state.nodes["bob"].tunnel_secret == "exact-portal-secret-123"

    # PUT new node WITHOUT tunnel_secret -> generates random secret
    r_gen = client.put(
        "/internal/mgmt/nodes/carol",
        headers=hdrs,
        json={"access_password": "carol-pw"},
    )
    assert r_gen.status_code == 200
    assert len(r_gen.json()["tunnel_secret"]) >= 16

    # PUT existing node password only -> keeps tunnel_secret & does NOT kick online tunnel
    r_pw = client.put(
        "/internal/mgmt/nodes/alice",
        headers=hdrs,
        json={"access_password": "alice-new-pw", "disconnect_on_secret_change": True},
    )
    assert r_pw.status_code == 200
    assert r_pw.json()["tunnel_secret"] == "keep-this-secret-verbatim"
    assert fake_ws.closed is False
    assert "alice" in relay_mod.relay_state.tunnels

    # PUT existing node with changed tunnel_secret & disconnect_on_secret_change=True -> kicks tunnel
    r_rot = client.put(
        "/internal/mgmt/nodes/alice",
        headers=hdrs,
        json={"tunnel_secret": "rotated-secret-456", "disconnect_on_secret_change": True},
    )
    assert r_rot.status_code == 200
    assert r_rot.json()["tunnel_secret"] == "rotated-secret-456"
    assert fake_ws.closed is True
    assert "alice" not in relay_mod.relay_state.tunnels

    # Re-attach online tunnel for alice, test POST /kick keeps config intact
    fake_ws2 = _FakeWS()
    relay_mod.relay_state.tunnels["alice"] = relay_mod._NodeTunnel(
        node_id="alice",
        ws=fake_ws2,  # type: ignore[arg-type]
        hostname="alice-pc",
    )
    r_kick = client.post("/internal/mgmt/nodes/alice/kick", headers=hdrs, json={"reason": "evacuate"})
    assert r_kick.status_code == 200
    assert r_kick.json()["was_online"] is True
    assert fake_ws2.closed is True
    assert "alice" in relay_mod.relay_state.nodes

    # DELETE /internal/mgmt/nodes/alice?disconnect=1 removes config + disconnects
    fake_ws3 = _FakeWS()
    relay_mod.relay_state.tunnels["alice"] = relay_mod._NodeTunnel(
        node_id="alice",
        ws=fake_ws3,  # type: ignore[arg-type]
    )
    r_del = client.delete("/internal/mgmt/nodes/alice?disconnect=1", headers=hdrs)
    assert r_del.status_code == 200
    assert r_del.json()["disconnected"] is True
    assert fake_ws3.closed is True
    assert "alice" not in relay_mod.relay_state.nodes
    # Deleting non-existent node -> 404
    assert client.delete("/internal/mgmt/nodes/alice?disconnect=1", headers=hdrs).status_code == 404

    # Verify persistence on disk
    persisted = json.loads(cfg_path.read_text(encoding="utf-8"))
    saved_ids = {n["node_id"]: n for n in persisted["nodes"]}
    assert "alice" not in saved_ids
    assert saved_ids["bob"]["tunnel_secret"] == "exact-portal-secret-123"


def test_relay_ws_handshake_records_supports_bootstrap_and_sends_bootstrap_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _setup_relay_with_cfg(
        tmp_path,
        monkeypatch,
        {
            "mgmt_token": "tok-ws",
            "bootstrap_url": "https://www.example.com/api/relay/bootstrap",
            "nodes": [{"node_id": "alice", "access_password": "pw1", "tunnel_secret": "sec1"}],
        },
    )
    client = TestClient(relay_mod.app)
    with client.websocket_connect("/tunnel/ws") as ws:
        ws.send_text(
            json.dumps(
                {
                    "type": "auth",
                    "node_id": "alice",
                    "secret": "sec1",
                    "hostname": "alice-win",
                    "supports_bootstrap": True,
                }
            )
        )
        ack = json.loads(ws.receive_text())
        assert ack["type"] == "auth_ok"
        assert ack["bootstrap_url"] == "https://www.example.com/api/relay/bootstrap"

        r_nodes = client.get("/internal/mgmt/nodes", headers={"Authorization": "Bearer tok-ws"})
        assert r_nodes.status_code == 200
        node_entry = r_nodes.json()["nodes"][0]
        assert node_entry["online"] is True
        assert node_entry["supports_bootstrap"] is True


def test_bridge_bootstrap_domain_validation_and_readonly_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Same-root-domain & strict https:// validation
    assert bridge_mod.is_valid_bootstrap_url(
        "https://www.example.com/api/relay/bootstrap",
        "wss://r1.example.com/tunnel/ws",
    )
    assert bridge_mod.is_valid_bootstrap_url(
        "https://portal.sub.example.co.uk/bootstrap",
        "wss://r1.example.co.uk/tunnel/ws",
    )
    # Reject non-https, cross-domain, spoofing suffix, userinfo
    assert not bridge_mod.is_valid_bootstrap_url(
        "http://www.example.com/api/relay/bootstrap",
        "wss://r1.example.com/tunnel/ws",
    )
    assert not bridge_mod.is_valid_bootstrap_url(
        "https://evil.org/api/relay/bootstrap",
        "wss://r1.example.com/tunnel/ws",
    )
    assert not bridge_mod.is_valid_bootstrap_url(
        "https://example.com.evil.org/api/relay/bootstrap",
        "wss://r1.example.com/tunnel/ws",
    )
    assert not bridge_mod.is_valid_bootstrap_url(
        "https://user:pass@www.example.com/api/relay/bootstrap",
        "wss://r1.example.com/tunnel/ws",
    )

    # Discovered relay_url validation: strict wss:// + same root domain as bootstrap_url
    assert bridge_mod.is_valid_discovered_relay_url(
        "wss://r2.example.com/tunnel/ws",
        "https://www.example.com/api/relay/bootstrap",
    )
    assert not bridge_mod.is_valid_discovered_relay_url(
        "ws://r2.example.com/tunnel/ws",
        "https://www.example.com/api/relay/bootstrap",
    )
    assert not bridge_mod.is_valid_discovered_relay_url(
        "wss://r2.evil.org/tunnel/ws",
        "https://www.example.com/api/relay/bootstrap",
    )

    # Read-only (:ro) relay.json writeback MUST NOT raise
    cfg_file = tmp_path / "relay.json"
    cfg_file.write_text(json.dumps({"relay_url": "wss://r1.example.com", "node_id": "alice", "tunnel_secret": "s1"}), encoding="utf-8")

    def _boom_write(*_a, **_kw):
        raise OSError("Read-only file system")

    monkeypatch.setattr(Path, "write_text", _boom_write)
    ok = bridge_mod.safe_persist_bridge_config(cfg_file, {"bootstrap_url": "https://www.example.com/bootstrap"})
    assert ok is False


def test_bridge_bootstrap_hmac_signing_switch_and_timeout_fallback():
    captured: list[dict[str, Any]] = []

    def _handler_ok(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        captured.append(body)
        expected_sig = hmac.new(
            b"my-tunnel-secret",
            f"{body['node_id']}:{body['ts']}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        assert body["sig"] == expected_sig
        return httpx.Response(200, json={"relay_url": "wss://r2.example.com/tunnel/ws"})

    async def _run_cases():
        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler_ok)) as cli:
            res = await bridge_mod.discover_relay_url_via_bootstrap(
                "https://www.example.com/api/relay/bootstrap",
                "alice",
                "my-tunnel-secret",
                timeout_sec=3.0,
                client=cli,
            )
            assert res == "wss://r2.example.com/tunnel/ws"
            assert len(captured) == 1

        # Timeout -> silent None fallback (never raises!)
        def _handler_timeout(_req: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("portal timeout")

        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler_timeout)) as cli:
            res_to = await bridge_mod.discover_relay_url_via_bootstrap(
                "https://www.example.com/api/relay/bootstrap",
                "alice",
                "my-tunnel-secret",
                timeout_sec=3.0,
                client=cli,
            )
            assert res_to is None

        # Non-200 or cross-domain hijack -> silent None fallback
        def _handler_bad(req: httpx.Request) -> httpx.Response:
            if "hijack" in str(req.url):
                return httpx.Response(200, json={"relay_url": "wss://evil.org/tunnel/ws"})
            return httpx.Response(503, text="portal restarting")

        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler_bad)) as cli:
            assert (
                await bridge_mod.discover_relay_url_via_bootstrap(
                    "https://www.example.com/api/relay/bootstrap",
                    "alice",
                    "my-tunnel-secret",
                    client=cli,
                )
                is None
            )
            assert (
                await bridge_mod.discover_relay_url_via_bootstrap(
                    "https://www.example.com/api/relay/hijack",
                    "alice",
                    "my-tunnel-secret",
                    client=cli,
                )
                is None
            )

    asyncio.run(_run_cases())


def test_run_bridge_forever_learns_bootstrap_and_switches_relay_on_reconnect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cfg_file = tmp_path / "relay.json"
    cfg_file.write_text(
        json.dumps(
            {
                "enabled": True,
                "relay_url": "wss://r1.example.com",
                "node_id": "alice",
                "tunnel_secret": "sec-1",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    connected_urls: list[str] = []
    sent_auth_frames: list[dict[str, Any]] = []
    stop_evt = asyncio.Event()

    class _FakeConn:
        def __init__(self, url: str) -> None:
            self.url = url
            self._recv_count = 0

        async def __aenter__(self):
            connected_urls.append(self.url)
            return self

        async def __aexit__(self, *_a):
            return False

        async def send(self, raw: str | bytes) -> None:
            if isinstance(raw, str):
                obj = json.loads(raw)
                if obj.get("type") == "auth":
                    sent_auth_frames.append(obj)

        async def recv(self) -> str:
            self._recv_count += 1
            if self._recv_count == 1:
                if "r1.example.com" in self.url:
                    return json.dumps(
                        {
                            "type": "auth_ok",
                            "node_id": "alice",
                            "bootstrap_url": "https://www.example.com/api/relay/bootstrap",
                            "capabilities": [],
                        }
                    )
                # Second connection (r2) succeeds -> stop test cleanly
                stop_evt.set()
                return json.dumps({"type": "auth_ok", "node_id": "alice", "capabilities": []})
            # Kick first connection immediately to trigger reconnect + bootstrap discovery
            raise RuntimeError("kicked by r1")

    monkeypatch.setattr(bridge_mod.websockets, "connect", lambda url, **_kw: _FakeConn(url))
    monkeypatch.setattr(bridge_mod, "BOOTSTRAP_JITTER_MIN_SEC", 0.01)
    monkeypatch.setattr(bridge_mod, "BOOTSTRAP_JITTER_MAX_SEC", 0.02)

    async def _fake_discover(boot_url: str, nid: str, sec: str, **_kw) -> str | None:
        assert boot_url == "https://www.example.com/api/relay/bootstrap"
        assert nid == "alice" and sec == "sec-1"
        return "wss://r2.example.com/tunnel/ws"

    monkeypatch.setattr(bridge_mod, "discover_relay_url_via_bootstrap", _fake_discover)

    async def _run():
        # Speed up reconnect sleep
        orig_sleep = asyncio.sleep
        monkeypatch.setattr(bridge_mod.asyncio, "sleep", lambda _s: orig_sleep(0.01))
        await bridge_mod.run_bridge_forever(
            "wss://r1.example.com",
            "alice",
            "sec-1",
            stop_event=stop_evt,
            config_path=cfg_file,
            reload_from_config=True,
        )

    asyncio.run(_run())

    assert connected_urls == ["wss://r1.example.com/tunnel/ws", "wss://r2.example.com/tunnel/ws"]
    assert all(f.get("supports_bootstrap") is True for f in sent_auth_frames)
    persisted = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert persisted["bootstrap_url"] == "https://www.example.com/api/relay/bootstrap"
    assert persisted["relay_url"] == "wss://r2.example.com/tunnel/ws"
