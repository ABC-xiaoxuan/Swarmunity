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
