from __future__ import annotations

import asyncio
import contextvars
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

import zhongling.relay as relay_mod
from zhongling.relay import NodeCredential, _NodeTunnel, _RelayState
from zhongling.relay_mesh import RelayMesh, sign_s2s_headers


_ACTIVE_STATE: contextvars.ContextVar[_RelayState] = contextvars.ContextVar("active_relay_state")


def test_s2s_request_can_enforce_response_stream_cap():
    async def _run() -> None:
        read_chunks: list[bytes] = []

        class _OversizedStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                for chunk in (b"1234", b"5", b"must-not-be-read"):
                    read_chunks.append(chunk)
                    yield chunk

        transport = httpx.MockTransport(
            lambda req: httpx.Response(200, stream=_OversizedStream(), request=req)
        )
        mesh = RelayMesh(http_client_factory=lambda timeout: httpx.AsyncClient(transport=transport, timeout=timeout))
        mesh.relay_id = "local"
        mesh.advertise_url = "https://local.example"
        peer = relay_mod.PeerRecord(
            relay_id="peer", url="https://peer.example", secret="test-secret", trust_scope="peer",
        )
        response = await mesh.send_s2s_request(
            peer, "GET", "/s2s/a2a/attachments/test", max_response_bytes=4,
        )
        assert response.status_code == 413
        assert response.content == b"S2S response exceeds configured limit"
        assert read_chunks == [b"1234", b"5"]

    asyncio.run(_run())


class _ContextRelayStateProxy:
    """Routes all attribute reads/writes on `relay.relay_state` to the per-coroutine relay instance."""

    def __getattr__(self, name: str) -> Any:
        return getattr(_ACTIVE_STATE.get(), name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(_ACTIVE_STATE.get(), name, value)


class _MultiRelayTransport(httpx.AsyncBaseTransport):
    """In-process ASGI router connecting N independent FastAPI Relay instances by base URL."""

    def __init__(self, states_by_url: dict[str, _RelayState]) -> None:
        self._states = {k.rstrip("/"): v for k, v in states_by_url.items()}
        self._asgi = httpx.ASGITransport(app=relay_mod.app)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        netloc = request.url.netloc.decode("ascii") if isinstance(request.url.netloc, bytes) else str(request.url.netloc)
        base = f"{request.url.scheme}://{netloc}".rstrip("/")
        target = self._states.get(base)
        if target is None:
            raise httpx.ConnectError(f"Unknown test relay host: {base}")
        token = _ACTIVE_STATE.set(target)
        try:
            return await self._asgi.handle_async_request(request)
        finally:
            _ACTIVE_STATE.reset(token)


class _FakeWebSocket:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_text(self, text: str) -> None:
        self.sent.append(json.loads(text))


def _make_relay_state(
    tmp_path: Path,
    *,
    relay_id: str,
    url: str,
    nodes: dict[str, str],
    mesh_cfg: dict[str, Any],
    a2a_cfg: dict[str, Any] | None = None,
    transport_ref: list[httpx.AsyncBaseTransport],
) -> _RelayState:
    cfg_dir = tmp_path / relay_id
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = cfg_dir / "relay_server.json"
    cfg_obj: dict[str, Any] = {
        "nodes": {nid: {"access_password": pw, "tunnel_secret": pw} for nid, pw in nodes.items()},
        "admin_nodes": [next(iter(nodes.keys()))] if nodes else [],
        "a2a": a2a_cfg or {"policy": "open"},
        "mesh": {"id": relay_id, "advertise_url": url, **mesh_cfg},
    }
    cfg_path.write_text(json.dumps(cfg_obj, ensure_ascii=False), encoding="utf-8")

    st = _RelayState.__new__(_RelayState)
    st.nodes = {}
    st.admin_nodes = set()
    st.registration_enabled_cfg = None
    st.registration_path = cfg_dir / "relay_registration.json"
    st.invite_codes = []
    st.registration_requests = []
    st.collab_rooms_path = cfg_dir / "relay_collab_rooms.json"
    st.collab_rooms = {}
    st.joined_collab_rooms = {}
    st.tunnels = {}
    st.config_path = cfg_path
    st._config_lock = relay_mod.threading.Lock()
    st.cookie_secret = b""
    st.cookie_ttl_sec = 7 * 24 * 3600
    st.failed_logins = {}
    st.failed_node_logins = {}
    st.pending_ws_handshakes = 0
    st.dist_cache = relay_mod.OrderedDict()
    st.dist_cache_max_entries = 64
    st.a2a_policy = "open"
    st.a2a_allowlist = set()
    st.a2a_allow_peer_discovery = True
    st.a2a_max_queued_per_node = 100
    st.a2a_rate_limit_per_min = 30
    st.a2a_pair_rate_limit_per_min = 15
    st.a2a_relay_host = ""
    st.a2a_send_times = {}
    st.a2a_pair_send_times = {}
    st._a2a_lock = relay_mod.threading.Lock()
    st.a2a_mailbox = {}
    st.a2a_mailbox_path = cfg_dir / "relay_a2a_mailbox.json"
    st.a2a_attachments_dir = cfg_dir / "relay_a2a_attachments"
    st.a2a_attachments_index = {}
    st.a2a_remote_attachments = {}
    st.a2a_attachments_max_total_bytes = 64 * 1024 * 1024
    st.a2a_upload_times = {}
    st.mesh = RelayMesh(
        local_snapshot_fn=st._build_mesh_local_snapshot,
        http_client_factory=lambda timeout: httpx.AsyncClient(transport=transport_ref[0], timeout=timeout),
    )

    # Load from this relay's isolated config path without touching env vars
    prev_env = relay_mod.os.environ.get("ZHONGLING_RELAY_SERVER_CONFIG")
    relay_mod.os.environ["ZHONGLING_RELAY_SERVER_CONFIG"] = str(cfg_path)
    try:
        st._load_config()
    finally:
        if prev_env is None:
            relay_mod.os.environ.pop("ZHONGLING_RELAY_SERVER_CONFIG", None)
        else:
            relay_mod.os.environ["ZHONGLING_RELAY_SERVER_CONFIG"] = prev_env
    return st


def _build_3_relay_cluster(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Build 3 pure P2P LAN relays: A seeds B, C seeds B -> A and C discover each other via gossip."""
    secret = "lan-cluster-shared-secret-32chars"
    transport_ref: list[httpx.AsyncBaseTransport] = []

    st_a = _make_relay_state(
        tmp_path,
        relay_id="relay-a",
        url="http://relay-a.local",
        nodes={"alice": "pw-alice"},
        mesh_cfg={"cluster_secret": secret, "seeds": ["http://relay-b.local"]},
        transport_ref=transport_ref,
    )
    st_b = _make_relay_state(
        tmp_path,
        relay_id="relay-b",
        url="http://relay-b.local",
        nodes={"bob": "pw-bob", "dup": "pw-dupb"},
        mesh_cfg={"cluster_secret": secret},
        transport_ref=transport_ref,
    )
    st_c = _make_relay_state(
        tmp_path,
        relay_id="relay-c",
        url="http://relay-c.local",
        nodes={"carol": "pw-carol", "dup": "pw-dupc"},
        mesh_cfg={"cluster_secret": secret, "seeds": ["http://relay-b.local"]},
        transport_ref=transport_ref,
    )

    transport = _MultiRelayTransport(
        {
            "http://relay-a.local": st_a,
            "http://relay-b.local": st_b,
            "http://relay-c.local": st_c,
        }
    )
    transport_ref.append(transport)
    monkeypatch.setattr(relay_mod, "relay_state", _ContextRelayStateProxy())
    return st_a, st_b, st_c, transport


def test_p2p_transitive_gossip_a2a_routing_and_attachments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    st_a, st_b, st_c, transport = _build_3_relay_cluster(tmp_path, monkeypatch)

    # Mark carol online on relay-c to test live tunnel push
    carol_ws = _FakeWebSocket()
    st_c.tunnels["carol"] = _NodeTunnel(node_id="carol", ws=carol_ws, hostname="carol-pc")  # type: ignore[arg-type]

    async def scenario():
        # Round 1: A <-> B and C <-> B
        await st_a.mesh.sync_once()
        await st_c.mesh.sync_once()
        # Round 2: A learns C from B and gossips directly with C (pure P2P, no coordinator!)
        await st_a.mesh.sync_once()
        await st_a.mesh.sync_once()
        await st_c.mesh.sync_once()

        async with httpx.AsyncClient(transport=transport) as client:
            # 1) Peer discovery across all 3 relays
            r_peers = await client.get(
                "http://relay-a.local/relay/a2a/peers",
                headers={"X-Swarmunity-Node": "alice", "X-Swarmunity-Secret": "pw-alice"},
            )
            assert r_peers.status_code == 200
            addrs = {p["address"]: p for p in r_peers.json()["peers"]}
            assert "bob@relay-b" in addrs
            assert "carol@relay-c" in addrs
            assert addrs["carol@relay-c"]["online"] is True
            assert addrs["carol@relay-c"]["remote"] is True

            # 2) LAN short-name auto-routing: alice sends to "carol" (without @relay-c!) -> delivered to relay-c!
            r_send = await client.post(
                "http://relay-a.local/relay/a2a/send",
                headers={"X-Swarmunity-Node": "alice", "X-Swarmunity-Secret": "pw-alice"},
                json={"to": "carol", "kind": "request", "summary": "跨中继问好", "body": "Hello from relay-a!"},
            )
            assert r_send.status_code == 200, r_send.text
            body = r_send.json()
            assert body["ok"] is True
            assert body["relayed_to"] == "relay-c"
            assert body["from"] == "alice@relay-a"
            assert body["to"] == "carol@relay-c"
            assert body["recipient_online"] is True
            assert body["pushed"] is True
            # Carol received real-time WS push AND mailbox copy!
            assert any(m.get("type") == "a2a_deliver" for m in carol_ws.sent)

            r_inbox = await client.get(
                "http://relay-c.local/relay/a2a/inbox",
                headers={"X-Swarmunity-Node": "carol", "X-Swarmunity-Secret": "pw-carol"},
            )
            assert r_inbox.status_code == 200
            msgs = r_inbox.json()["messages"]
            assert len(msgs) == 1
            assert msgs[0]["from"] == "alice@relay-a"
            assert msgs[0]["meta"]["via"] == ["relay-a"]

            # 3) Ambiguous short name "dup" exists on both relay-b and relay-c -> 409 with full candidates
            r_amb = await client.post(
                "http://relay-a.local/relay/a2a/send",
                headers={"X-Swarmunity-Node": "alice", "X-Swarmunity-Secret": "pw-alice"},
                json={"to": "dup", "kind": "request", "summary": "歧义测试", "body": "which dup?"},
            )
            assert r_amb.status_code == 409
            assert r_amb.json()["code"] == "ambiguous_recipient"
            assert sorted(r_amb.json()["candidates"]) == ["dup@relay-b", "dup@relay-c"]

            # Disambiguated full address succeeds directly to relay-b
            r_disamb = await client.post(
                "http://relay-a.local/relay/a2a/send",
                headers={"X-Swarmunity-Node": "alice", "X-Swarmunity-Secret": "pw-alice"},
                json={"to": "dup@relay-b", "kind": "request", "summary": "精确投递", "body": "hello dup@b"},
            )
            assert r_disamb.status_code == 200
            assert r_disamb.json()["relayed_to"] == "relay-b"

            # 4) Cross-relay A2A attachment upload & download (stored on recipient relay-b, downloadable by both!)
            att_bytes = b"cross-relay-attachment-payload-12345"
            r_up = await client.post(
                "http://relay-a.local/relay/a2a/attachments/upload?to=bob@relay-b&name=report.txt&mime=text/plain",
                headers={"X-Swarmunity-Node": "alice", "X-Swarmunity-Secret": "pw-alice"},
                content=att_bytes,
            )
            assert r_up.status_code == 200, r_up.text
            att_id = r_up.json()["attachment"]["id"]

            # Recipient bob downloads locally from relay-b
            r_dl_bob = await client.get(
                f"http://relay-b.local/relay/a2a/attachments/{att_id}",
                headers={"X-Swarmunity-Node": "bob", "X-Swarmunity-Secret": "pw-bob"},
            )
            assert r_dl_bob.status_code == 200
            assert r_dl_bob.content == att_bytes

            # Sender alice can also fetch back via relay-a S2S proxy
            r_dl_alice = await client.get(
                f"http://relay-a.local/relay/a2a/attachments/{att_id}",
                headers={"X-Swarmunity-Node": "alice", "X-Swarmunity-Secret": "pw-alice"},
            )
            assert r_dl_alice.status_code == 200
            assert r_dl_alice.content == att_bytes

            # 5) Mesh status & health endpoints
            r_st = await client.get(
                "http://relay-a.local/relay/mesh/status",
                headers={"X-Swarmunity-Node": "alice", "X-Swarmunity-Secret": "pw-alice"},
            )
            assert r_st.status_code == 200
            mesh_st = r_st.json()["mesh"]
            assert mesh_st["enabled"] is True
            assert mesh_st["relay_id"] == "relay-a"
            assert mesh_st["peers_online"] == 2

    asyncio.run(scenario())


def test_p2p_cross_relay_collab_room_proxy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    st_a, st_b, _st_c, transport = _build_3_relay_cluster(tmp_path, monkeypatch)

    # Register collab room on relay-a hosted by alice (allowing bob@relay-b)
    st_a.upsert_collab_room(
        "alice",
        token="rm_aabbccddeeff1122",
        work_id="work-xyz",
        title="跨中继渲染联调",
        allowed_nodes=["bob@relay-b"],
    )
    st_a.tunnels["alice"] = _NodeTunnel(node_id="alice", ws=_FakeWebSocket(), hostname="alice-pc")  # type: ignore[arg-type]

    captured_sends: list[dict[str, Any]] = []

    async def fake_forward_tunnel(
        node_id: str,
        method: str,
        path: str,
        query: str = "",
        headers: dict[str, str] | None = None,
        body: bytes = b"",
        timeout: float = 30.0,
    ):
        assert node_id == "alice"
        if method == "GET" and path == "/api/collab/room/work-xyz/state":
            return 200, {}, json.dumps({"work_id": "work-xyz", "title": "跨中继渲染联调", "messages": []}).encode("utf-8")
        if method == "POST" and path == "/api/collab/room/work-xyz/send":
            payload = json.loads(body.decode("utf-8"))
            captured_sends.append(payload)
            return 200, {}, json.dumps({"ok": True, "echo_sender": payload["sender_node"]}).encode("utf-8")
        return 404, {}, b'{"detail":"not found"}'

    monkeypatch.setattr(relay_mod, "_forward_http_via_tunnel", fake_forward_tunnel)

    async def scenario():
        await st_a.mesh.sync_once()
        await st_b.mesh.sync_once()

        async with httpx.AsyncClient(transport=transport) as client:
            # Bob (logged in on relay-b) reads state & sends message to Alice's room on relay-a!
            bob_headers = {"X-Zhongling-Node-Id": "bob", "X-Zhongling-Tunnel-Secret": "pw-bob"}
            r_state = await client.get(
                "http://relay-b.local/api/room/rm_aabbccddeeff1122/state",
                headers=bob_headers,
            )
            assert r_state.status_code == 200, r_state.text
            st_data = r_state.json()
            assert st_data["title"] == "跨中继渲染联调"
            assert st_data["host_node"] == "alice@relay-a"
            assert st_data["host_relay_id"] == "relay-a"
            assert st_data["visitor_node"] == "bob@relay-b"

            r_send = await client.post(
                "http://relay-b.local/api/room/rm_aabbccddeeff1122/send",
                headers=bob_headers,
                json={"prompt": "我从 relay-b 进来一起调参了", "sender": "Bob"},
            )
            assert r_send.status_code == 200, r_send.text
            assert captured_sends[-1]["sender_node"] == "bob@relay-b"
            assert captured_sends[-1]["prompt"] == "我从 relay-b 进来一起调参了"

            # Unauthorized user dup on relay-b is rejected by relay-a's allowed_nodes!
            dup_headers = {"X-Zhongling-Node-Id": "dup", "X-Zhongling-Tunnel-Secret": "pw-dupb"}
            r_denied = await client.get(
                "http://relay-b.local/api/room/rm_aabbccddeeff1122/state",
                headers=dup_headers,
            )
            assert r_denied.status_code == 403

            # Joined collab rooms on relay-b remembers the remote room & shows active + host_online!
            joined = st_b.list_joined_collab_rooms("bob")
            assert len(joined) == 1
            assert joined[0]["host_relay_id"] == "relay-a"
            assert joined[0]["active"] is True
            assert joined[0]["host_online"] is True

            # Visiting /room/{token} while bob's node is online preserves &relay= in the 302 redirect!
            st_b.tunnels["bob"] = _NodeTunnel(node_id="bob", ws=_FakeWebSocket(), hostname="bob-pc")  # type: ignore[arg-type]
            bob_cookie = st_b.sign_session_token("bob")
            r_page = await client.get(
                "http://relay-b.local/room/rm_aabbccddeeff1122?relay=relay-a",
                headers={"Cookie": f"{relay_mod.COOKIE_NAME}={bob_cookie}"},
                follow_redirects=False,
            )
            assert r_page.status_code == 302
            assert r_page.headers["location"] == "/?collab_room=rm_aabbccddeeff1122&relay=relay-a"

            # Unauthorized user dup still receives 403 on /room/{token}
            dup_cookie = st_b.sign_session_token("dup")
            r_page_denied = await client.get(
                "http://relay-b.local/room/rm_aabbccddeeff1122?relay=relay-a",
                headers={"Cookie": f"{relay_mod.COOKIE_NAME}={dup_cookie}"},
                follow_redirects=False,
            )
            assert r_page_denied.status_code == 403

    asyncio.run(scenario())


def test_resolve_collab_room_peer_url_and_apex_hint():
    from zhongling.relay_mesh import PeerRecord, RelayMesh

    mesh = RelayMesh()
    mesh.enabled = True
    mesh.relay_id = "r2.other.org"
    peer_r1 = PeerRecord(
        relay_id="r1-shard",
        url="https://r1.smucloud.com",
        trust_scope="peer",
        last_seen=time.time(),
    )
    mesh._peers["r1-shard"] = peer_r1

    # Full URL hint resolves via hostname extraction
    assert mesh.get_peer("https://r1.smucloud.com/room/rm_0123456789abcdef") is peer_r1
    assert mesh.resolve_collab_room_peer("rm_0123456789abcdef", hint_relay="https://r1.smucloud.com") is peer_r1

    # Apex domain hint resolves unique shard peer before gossip arrives
    assert mesh.resolve_collab_room_peer("rm_0123456789abcdef", hint_relay="smucloud.com") is peer_r1

    # When multiple shards exist under the same apex domain, confirmed gossip beats ambiguous apex hint
    peer_r2 = PeerRecord(
        relay_id="r2-shard",
        url="https://r2.smucloud.com",
        trust_scope="peer",
        collab_rooms={"rm_fedcba9876543210"},
        last_seen=time.time(),
    )
    mesh._peers["r2-shard"] = peer_r2
    assert mesh.resolve_collab_room_peer("rm_fedcba9876543210", hint_relay="smucloud.com") is peer_r2
    # Unconfirmed token with ambiguous multi-shard apex hint stays None (no wrong routing)
    assert mesh.resolve_collab_room_peer("rm_9999999999999999", hint_relay="smucloud.com") is None

    # Candidate resolution handles multi-shard apex/gateway hints and returns bounded ordered peers
    cands_apex = mesh.resolve_collab_room_candidates("rm_9999999999999999", hint_relay="smucloud.com")
    assert [p.relay_id for p in cands_apex] == ["r1-shard", "r2-shard"]
    cands_gw = mesh.resolve_collab_room_candidates("rm_9999999999999999", hint_relay="v.smucloud.com")
    assert [p.relay_id for p in cands_gw] == ["r1-shard", "r2-shard"]


def test_cluster_collab_room_probe_without_gossip_and_login_hint_preserve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    st_a, st_b, st_c, transport = _build_3_relay_cluster(tmp_path, monkeypatch)

    # Host alice creates a brand-new room on relay-c; gossip has NOT synced yet!
    st_c.upsert_collab_room(
        "carol",
        token="rm_0011223344556677",
        work_id="work-c",
        title="未同步房间",
        allowed_nodes=["bob@relay-b"],
    )
    st_c.tunnels["carol"] = _NodeTunnel(node_id="carol", ws=_FakeWebSocket(), hostname="carol-pc")  # type: ignore[arg-type]

    async def fake_forward_tunnel(
        node_id: str,
        method: str,
        path: str,
        query: str = "",
        headers: dict[str, str] | None = None,
        body: bytes = b"",
        timeout: float = 30.0,
    ):
        if node_id == "carol" and method == "GET" and path == "/api/collab/room/work-c/state":
            return 200, {}, json.dumps({"work_id": "work-c", "title": "未同步房间", "messages": []}).encode("utf-8")
        if node_id == "carol" and method == "POST" and path == "/api/collab/room/work-c/send":
            return 200, {}, json.dumps({"ok": True}).encode("utf-8")
        if node_id == "bob" and method == "GET" and path == "/":
            return 426, {"content-type": "application/json"}, b'{"detail":"strict e2ee","e2ee_required":true}'
        return 404, {}, b'{"detail":"not found"}'

    monkeypatch.setattr(relay_mod, "_forward_http_via_tunnel", fake_forward_tunnel)

    async def scenario():
        # Ensure relay-b knows both relay-a and relay-c as cluster peers, WITHOUT relay-c's room in gossip!
        await st_a.mesh.sync_once()
        await st_b.mesh.sync_once()
        await st_c.mesh.sync_once()
        await st_b.mesh.sync_once()
        st_b.mesh._peers["relay-c"].collab_rooms.clear()

        async with httpx.AsyncClient(transport=transport) as client:
            # 1) Unauthenticated visit to /room/{tok} on relay-c preserves host relay hint in /login?next=...
            r_unauth = await client.get("http://relay-c.local/room/rm_0011223344556677", follow_redirects=False)
            assert r_unauth.status_code == 302
            assert "/login?next=" in r_unauth.headers["location"]
            assert "rm_0011223344556677" in r_unauth.headers["location"]
            assert "relay%3D" in r_unauth.headers["location"]

            # 2) Unauthenticated visit to /?collab_room=... preserves query in /login?next=...
            r_root_unauth = await client.get(
                "http://relay-b.local/?collab_room=rm_0011223344556677&relay=relay-c",
                follow_redirects=False,
            )
            assert r_root_unauth.status_code == 302
            assert "collab_room%3Drm_0011223344556677" in r_root_unauth.headers["location"]

            # 3) Bob on relay-b opens room with NO hint before gossip: probes cluster shards past 410 -> finds relay-c!
            bob_headers = {"X-Zhongling-Node-Id": "bob", "X-Zhongling-Tunnel-Secret": "pw-bob"}
            r_state = await client.get(
                "http://relay-b.local/api/room/rm_0011223344556677/state",
                headers=bob_headers,
            )
            assert r_state.status_code == 200, r_state.text
            assert r_state.json()["title"] == "未同步房间"
            # Learned peer cache on relay-b now records this room token on relay-c
            assert "rm_0011223344556677" in st_b.mesh._peers["relay-c"].collab_rooms

            r_send = await client.post(
                "http://relay-b.local/api/room/rm_0011223344556677/send",
                headers=bob_headers,
                json={"prompt": "hi carol", "sender": "Bob"},
            )
            assert r_send.status_code == 200, r_send.text

            # 4) Unauthorized user dup on relay-b still gets 403
            dup_headers = {"X-Zhongling-Node-Id": "dup", "X-Zhongling-Tunnel-Secret": "pw-dupb"}
            r_denied = await client.get(
                "http://relay-b.local/api/room/rm_0011223344556677/state",
                headers=dup_headers,
            )
            assert r_denied.status_code == 403

            # 5) Strict-E2EE visitor hitting /?collab_room=... clears stale cached index, marks strict E2EE,
            #    and serves relay-fallback + relay-local /static/* without redundant 426 tunnel hits!
            st_b.tunnels["bob"] = _NodeTunnel(node_id="bob", ws=_FakeWebSocket(), hostname="bob-pc")  # type: ignore[arg-type]
            st_b.dist_cache = {}
            st_b.index_cache = {}
            st_b.strict_e2ee_nodes = {}
            st_b.put_cached_index("bob", "text/html", b"<html>stale</html>")
            bob_cookie = st_b.sign_session_token("bob")
            r_idx = await client.get(
                "http://relay-b.local/?collab_room=rm_0011223344556677&fresh=1",
                headers={"Cookie": f"{relay_mod.COOKIE_NAME}={bob_cookie}"},
            )
            assert r_idx.status_code == 200
            assert r_idx.headers.get("x-zhongling-frontend-source") == "relay-fallback"
            assert st_b.get_cached_index("bob") is None
            assert st_b.is_strict_e2ee_node("bob") is True

            # Subsequent /static/styles.css skips tunnel (0 extra 426 hits) and serves relay-local directly
            r_css = await client.get(
                "http://relay-b.local/static/styles.css",
                headers={"Cookie": f"{relay_mod.COOKIE_NAME}={bob_cookie}"},
            )
            assert r_css.status_code == 200
            assert r_css.headers.get("x-zhongling-frontend-source") == "relay-local"

            # 6) Legacy Strict-E2EE host returning 426 on /api/collab/room/... gets rewritten with clear host message
            async def fake_legacy_host_426(*args, **kwargs):
                return 426, {"content-type": "application/json"}, b'{"detail":"plain blocked","e2ee_required":true}'

            monkeypatch.setattr(relay_mod, "_forward_http_via_tunnel", fake_legacy_host_426)
            r_426 = await client.get(
                "http://relay-b.local/api/room/rm_0011223344556677/state",
                headers=bob_headers,
            )
            assert r_426.status_code == 426
            assert "房主节点已开启强制全加密模式" in r_426.json()["detail"]

    asyncio.run(scenario())


def test_p2p_s2s_security_replay_skew_loop_and_pairwise_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    st_a, st_b, _st_c, transport = _build_3_relay_cluster(tmp_path, monkeypatch)

    # Also add an explicit cross-org pairwise peer on relay-a with a separate secret:
    # relay-a must NEVER leak this pairwise peer to cluster peer relay-b!
    st_a.mesh.configure(
        {
            "mesh": {
                "id": "relay-a",
                "advertise_url": "http://relay-a.local",
                "cluster_secret": "lan-cluster-shared-secret-32chars",
                "seeds": ["http://relay-b.local"],
                "peers": [
                    {"id": "partner-org", "url": "https://partner.example.com", "secret": "pairwise-only-secret"}
                ],
            }
        }
    )

    gossip_for_cluster = st_a.mesh.build_gossip_payload(include_cluster_peers=True)
    assert all(p["id"] != "partner-org" for p in gossip_for_cluster["known_peers"])

    async def scenario():
        async with httpx.AsyncClient(transport=transport) as client:
            # 1) Tampered HMAC signature -> 401
            body = json.dumps({"relay_id": "relay-a", "nodes": []}).encode("utf-8")
            bad_hdrs = sign_s2s_headers(
                relay_id="relay-a",
                advertise_url="http://relay-a.local",
                secret="wrong-secret",
                method="POST",
                path_and_query="/s2s/gossip",
                body=body,
            )
            r_bad = await client.post("http://relay-b.local/s2s/gossip", content=body, headers=bad_hdrs)
            assert r_bad.status_code == 401

            # 2) Valid request works, replaying exact same nonce -> 401
            good_hdrs = sign_s2s_headers(
                relay_id="relay-a",
                advertise_url="http://relay-a.local",
                secret="lan-cluster-shared-secret-32chars",
                method="POST",
                path_and_query="/s2s/gossip",
                body=body,
            )
            r_ok = await client.post("http://relay-b.local/s2s/gossip", content=body, headers=good_hdrs)
            assert r_ok.status_code == 200
            r_replay = await client.post("http://relay-b.local/s2s/gossip", content=body, headers=good_hdrs)
            assert r_replay.status_code == 401

            # 3) Expired timestamp (> 120s skew) -> 401
            old_hdrs = sign_s2s_headers(
                relay_id="relay-a",
                advertise_url="http://relay-a.local",
                secret="lan-cluster-shared-secret-32chars",
                method="POST",
                path_and_query="/s2s/gossip",
                body=body,
                ts=int(time.time()) - 300,
            )
            r_old = await client.post("http://relay-b.local/s2s/gossip", content=body, headers=old_hdrs)
            assert r_old.status_code == 401

            # 4) Anti-loop guard: envelope whose meta.via already contains relay-b -> 400 routing_loop
            loop_env = json.dumps(
                {
                    "from": "alice@relay-a",
                    "to": "bob@relay-b",
                    "kind": "notify",
                    "summary": "loop test",
                    "body": "should be rejected",
                    "meta": {"via": ["relay-b", "relay-a"]},
                }
            ).encode("utf-8")
            loop_hdrs = sign_s2s_headers(
                relay_id="relay-a",
                advertise_url="http://relay-a.local",
                secret="lan-cluster-shared-secret-32chars",
                method="POST",
                path_and_query="/s2s/a2a/deliver",
                body=loop_env,
            )
            r_loop = await client.post("http://relay-b.local/s2s/a2a/deliver", content=loop_env, headers=loop_hdrs)
            assert r_loop.status_code == 400
            assert r_loop.json()["code"] == "routing_loop"

    asyncio.run(scenario())


def test_lan_udp_beacon_authentication():
    mesh_a = RelayMesh()
    mesh_a.configure(
        {
            "mesh": {
                "id": "lan-a",
                "advertise_url": "http://192.168.1.10:8721",
                "cluster_secret": "same-lan-secret",
                "lan_discovery": True,
            }
        }
    )
    mesh_b = RelayMesh()
    mesh_b.configure(
        {
            "mesh": {
                "id": "lan-b",
                "advertise_url": "http://192.168.1.11:8721",
                "cluster_secret": "same-lan-secret",
                "lan_discovery": True,
            }
        }
    )
    mesh_intruder = RelayMesh()
    mesh_intruder.configure(
        {
            "mesh": {
                "id": "intruder",
                "advertise_url": "http://192.168.1.99:8721",
                "cluster_secret": "wrong-secret",
                "lan_discovery": True,
            }
        }
    )

    # Valid beacon from lan-a accepted by lan-b
    assert mesh_b.ingest_lan_beacon(mesh_a._build_lan_beacon()) is True
    peer = mesh_b.get_peer("lan-a")
    assert peer is not None
    assert peer.url == "http://192.168.1.10:8721"
    assert peer.source == "lan"

    # Wrong-secret beacon rejected
    assert mesh_b.ingest_lan_beacon(mesh_intruder._build_lan_beacon()) is False
    assert mesh_b.get_peer("intruder") is None

    # Self-beacon ignored
    assert mesh_a.ingest_lan_beacon(mesh_a._build_lan_beacon()) is False


def test_public_host_sharded_cluster_and_apex_gateway_federation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Sharded cloud relays (r1, r2) share `public_host: smucloud.com` behind an apex gateway that raw-proxies /s2s/*."""
    cluster_sec = "smucloud-internal-cluster-secret"
    fed_sec = "pairwise-smucloud-pupla-secret"
    transport_ref: list[httpx.AsyncBaseTransport] = []

    st_r1 = _make_relay_state(
        tmp_path,
        relay_id="r1",
        url="http://r1.internal",
        nodes={"alice": "pw-alice"},
        mesh_cfg={
            "public_host": "smucloud.com",
            "cluster_secret": cluster_sec,
            "seeds": ["http://r2.internal"],
            "peers": [{"id": "pupla.fun", "url": "http://pupla.fun", "secret": fed_sec, "scope": "peer"}],
        },
        transport_ref=transport_ref,
    )
    st_r2 = _make_relay_state(
        tmp_path,
        relay_id="r2",
        url="http://r2.internal",
        nodes={"bob": "pw-bob"},
        mesh_cfg={
            "public_host": "smucloud.com",
            "cluster_secret": cluster_sec,
            "peers": [{"id": "pupla.fun", "url": "http://pupla.fun", "secret": fed_sec, "scope": "peer"}],
        },
        transport_ref=transport_ref,
    )
    st_ext = _make_relay_state(
        tmp_path,
        relay_id="pupla.fun",
        url="http://pupla.fun",
        nodes={"dai": "pw-dai"},
        mesh_cfg={
            "peers": [{"id": "smucloud.com", "url": "https://smucloud.com", "secret": fed_sec, "scope": "peer"}],
        },
        transport_ref=transport_ref,
    )

    class _ApexGatewayTransport(httpx.AsyncBaseTransport):
        """Simulates top-level gateway at https://smucloud.com doing zero-re-sign raw byte routing."""

        def __init__(self) -> None:
            self._direct = {
                "http://r1.internal": st_r1,
                "http://r2.internal": st_r2,
                "http://pupla.fun": st_ext,
            }
            self._node_to_relay = {"alice": st_r1, "bob": st_r2}
            self._asgi = httpx.ASGITransport(app=relay_mod.app)

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            netloc = request.url.netloc.decode("ascii") if isinstance(request.url.netloc, bytes) else str(request.url.netloc)
            base = f"{request.url.scheme}://{netloc}".rstrip("/")
            target = self._direct.get(base)
            if target is None and base == "https://smucloud.com":
                path = request.url.path
                if path == "/s2s/a2a/deliver":
                    obj = json.loads(request.content.decode("utf-8"))
                    to_node = str(obj.get("to") or "").split("@", 1)[0].strip().lower()
                    target = self._node_to_relay.get(to_node, st_r1)
                elif path == "/s2s/a2a/attachments/upload":
                    to_node = str(request.url.params.get("to") or "").split("@", 1)[0].strip().lower()
                    target = self._node_to_relay.get(to_node, st_r1)
                elif path.startswith("/s2s/a2a/attachments/"):
                    # Try shards in order until one doesn't 404 (no HMAC touched!)
                    for cand in (st_r1, st_r2):
                        tok = _ACTIVE_STATE.set(cand)
                        try:
                            resp = await self._asgi.handle_async_request(request)
                        finally:
                            _ACTIVE_STATE.reset(tok)
                        if resp.status_code != 404:
                            return resp
                    return resp
                else:
                    target = st_r1
            if target is None:
                raise httpx.ConnectError(f"Unknown test host: {base}")
            tok = _ACTIVE_STATE.set(target)
            try:
                return await self._asgi.handle_async_request(request)
            finally:
                _ACTIVE_STATE.reset(tok)

    transport = _ApexGatewayTransport()
    transport_ref.append(transport)
    monkeypatch.setattr(relay_mod, "relay_state", _ContextRelayStateProxy())

    async def scenario():
        await st_r1.mesh.sync_once()
        await st_r2.mesh.sync_once()
        await st_ext.mesh.sync_once()

        assert st_r1.mesh.get_status()["public_host"] == "smucloud.com"

        async with httpx.AsyncClient(transport=transport) as client:
            # 1) Peer list hides internal r1/r2 shards behind smucloud.com
            r_peers = await client.get(
                "http://r1.internal/relay/a2a/peers",
                headers={"X-Swarmunity-Node": "alice", "X-Swarmunity-Secret": "pw-alice"},
            )
            assert r_peers.status_code == 200
            addrs = {p["address"] for p in r_peers.json()["peers"]}
            assert "bob@smucloud.com" in addrs
            assert "bob@r2" not in addrs

            # 2) Intra-cloud mail across shards using shared apex domain: alice@r1 -> bob@smucloud.com -> reply to alice@smucloud.com
            r_intra = await client.post(
                "http://r1.internal/relay/a2a/send",
                headers={"X-Swarmunity-Node": "alice", "X-Swarmunity-Secret": "pw-alice"},
                json={"to": "bob@smucloud.com", "kind": "request", "summary": "云内跨分片", "body": "Hi Bob on r2"},
            )
            assert r_intra.status_code == 200, r_intra.text
            assert r_intra.json()["from"] == "alice@smucloud.com"
            assert r_intra.json()["to"] == "bob@smucloud.com"

            r_reply_intra = await client.post(
                "http://r2.internal/relay/a2a/send",
                headers={"X-Swarmunity-Node": "bob", "X-Swarmunity-Secret": "pw-bob"},
                json={"to": "alice@smucloud.com", "kind": "reply", "summary": "云内回复", "body": "Hi Alice on r1"},
            )
            assert r_reply_intra.status_code == 200, r_reply_intra.text
            assert r_reply_intra.json()["from"] == "bob@smucloud.com"
            assert r_reply_intra.json()["to"] == "alice@smucloud.com"

            # 3) Cloud shard (r1) -> External (pupla.fun): outbound stamps alice@smucloud.com, zero r1 leak!
            r_out = await client.post(
                "http://r1.internal/relay/a2a/send",
                headers={"X-Swarmunity-Node": "alice", "X-Swarmunity-Secret": "pw-alice"},
                json={"to": "dai@pupla.fun", "kind": "request", "summary": "外发测试", "body": "Hello Dai!"},
            )
            assert r_out.status_code == 200, r_out.text
            assert r_out.json()["from"] == "alice@smucloud.com"
            assert r_out.json()["to"] == "dai@pupla.fun"

            r_ext_in = await client.get(
                "http://pupla.fun/relay/a2a/inbox",
                headers={"X-Swarmunity-Node": "dai", "X-Swarmunity-Secret": "pw-dai"},
            )
            assert r_ext_in.status_code == 200
            ext_msgs = r_ext_in.json()["messages"]
            assert len(ext_msgs) == 1
            assert ext_msgs[0]["from"] == "alice@smucloud.com"
            assert ext_msgs[0]["meta"]["via"] == ["smucloud.com"]

            # 4) External (pupla.fun) -> bob@smucloud.com (on r2) via apex gateway raw-proxy + attachment!
            r_up = await client.post(
                "http://pupla.fun/relay/a2a/attachments/upload?to=bob@smucloud.com&name=spec.txt&mime=text/plain",
                headers={"X-Swarmunity-Node": "dai", "X-Swarmunity-Secret": "pw-dai"},
                content=b"hello-bob-attachment",
            )
            assert r_up.status_code == 200, r_up.text
            att_id = r_up.json()["attachment"]["id"]

            r_in = await client.post(
                "http://pupla.fun/relay/a2a/send",
                headers={"X-Swarmunity-Node": "dai", "X-Swarmunity-Secret": "pw-dai"},
                json={
                    "to": "bob@smucloud.com",
                    "kind": "request",
                    "summary": "跨云投递给r2",
                    "body": "Delivered through apex gateway!",
                },
            )
            assert r_in.status_code == 200, r_in.text
            assert r_in.json()["from"] == "dai@pupla.fun"
            assert r_in.json()["to"] == "bob@smucloud.com"

            # Sender (dai on pupla.fun) downloads back attachment through apex gateway -> hits r2 transparently
            r_dl_sender = await client.get(
                f"http://pupla.fun/relay/a2a/attachments/{att_id}",
                headers={"X-Swarmunity-Node": "dai", "X-Swarmunity-Secret": "pw-dai"},
            )
            assert r_dl_sender.status_code == 200, r_dl_sender.text
            assert r_dl_sender.content == b"hello-bob-attachment"

            # Recipient (bob on r2) downloads attachment locally
            r_dl_bob = await client.get(
                f"http://r2.internal/relay/a2a/attachments/{att_id}",
                headers={"X-Swarmunity-Node": "bob", "X-Swarmunity-Secret": "pw-bob"},
            )
            assert r_dl_bob.status_code == 200, r_dl_bob.text
            assert r_dl_bob.content == b"hello-bob-attachment"

    asyncio.run(scenario())


def test_single_relay_public_host_and_local_a2a_apex_convergence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Single relay (mesh disabled) with a2a.public_host accepts legacy shard subdomains and stamps apex addresses."""
    from zhongling.a2a import A2AManager
    from zhongling.a2a_proto import format_apex_address, to_apex_domain

    assert to_apex_domain("r1.smucloud.com") == "smucloud.com"
    assert to_apex_domain("v.smucloud.com") == "smucloud.com"
    assert to_apex_domain("a.b.com.cn:8721") == "b.com.cn"
    assert to_apex_domain("192.168.1.10:8721") == "192.168.1.10"
    assert to_apex_domain("relay-a") == "relay-a"
    assert format_apex_address("dongwangxing@r1.smucloud.com") == "dongwangxing@smucloud.com"

    transport_ref: list[httpx.AsyncBaseTransport] = []
    st_r1 = _make_relay_state(
        tmp_path,
        relay_id="r1.smucloud.com",
        url="https://r1.smucloud.com",
        nodes={"swfly": "pw-swfly", "dongwangxing": "pw-dwx"},
        mesh_cfg={},
        a2a_cfg={"policy": "open", "public_host": "smucloud.com"},
        transport_ref=transport_ref,
    )
    assert st_r1.mesh.enabled is False
    assert st_r1.mesh.public_host == "smucloud.com"

    transport = _MultiRelayTransport({"https://r1.smucloud.com": st_r1})
    transport_ref.append(transport)
    monkeypatch.setattr(relay_mod, "relay_state", _ContextRelayStateProxy())

    async def scenario():
        async with httpx.AsyncClient(transport=transport) as client:
            # Replying to a legacy shard address dongwangxing@r1.smucloud.com succeeds and stamps smucloud.com!
            r_send = await client.post(
                "https://r1.smucloud.com/relay/a2a/send",
                headers={"X-Swarmunity-Node": "swfly", "X-Swarmunity-Secret": "pw-swfly"},
                json={
                    "from": "swfly@r1.smucloud.com",
                    "to": "dongwangxing@r1.smucloud.com",
                    "kind": "request",
                    "summary": "旧线程兼容",
                    "body": "Testing legacy shard address convergence",
                },
            )
            assert r_send.status_code == 200, r_send.text
            assert r_send.json()["from"] == "swfly@smucloud.com"
            assert r_send.json()["to"] == "dongwangxing@smucloud.com"

            r_in = await client.get(
                "https://r1.smucloud.com/relay/a2a/inbox",
                headers={"X-Swarmunity-Node": "dongwangxing", "X-Swarmunity-Secret": "pw-dwx"},
            )
            assert r_in.status_code == 200
            assert r_in.json()["relay_host"] == "smucloud.com"
            assert r_in.json()["messages"][0]["from"] == "swfly@smucloud.com"
            assert r_in.json()["messages"][0]["to"] == "dongwangxing@smucloud.com"

            r_peers = await client.get(
                "https://r1.smucloud.com/relay/a2a/peers",
                headers={"X-Swarmunity-Node": "swfly", "X-Swarmunity-Secret": "pw-swfly"},
            )
            assert r_peers.status_code == 200
            assert r_peers.json()["relay_host"] == "smucloud.com"
            assert r_peers.json()["peers"][0]["address"] == "dongwangxing@smucloud.com"

    asyncio.run(scenario())

    # Verify local A2AManager exposes self_node as swfly@smucloud.com and converges legacy @r1.smucloud.com contacts
    mgr = A2AManager(
        store_path=tmp_path / "a2a_local.json",
        relay_cfg_fn=lambda: {
            "relay_url": "https://r1.smucloud.com",
            "node_id": "swfly",
            "secret": "pw-swfly",
        },
        enable_bg_sync=False,
    )
    mgr.add_contact("dongwangxing@r1.smucloud.com", alias="戴玮轩")
    st = mgr.get_state()
    assert st["self_node"] == "swfly@smucloud.com"
    assert st["contacts"][0]["address"] == "dongwangxing@smucloud.com"
    assert mgr._converge_address("dongwangxing@r1.smucloud.com", "https://r1.smucloud.com") == "dongwangxing@smucloud.com"
    assert mgr._converge_address("bob@pupla.fun", "https://r1.smucloud.com") == "bob@pupla.fun"
    mgr.shutdown()
