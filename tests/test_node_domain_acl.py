"""Strict node@domain whitelist & identity tests across chatgroup, collab, relay, and CLI."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from zhongling import ctl, relay as relay_mod
from zhongling.a2a_proto import normalize_node_address, normalize_node_address_list
from zhongling.chatgroup import ChatgroupStore
from zhongling.collab import CollabManager


def test_normalize_node_address_and_list_rules():
    assert normalize_node_address("alice@example.com") == "alice@example.com"
    assert normalize_node_address("alice@r1.Example.COM") == "alice@example.com"
    assert normalize_node_address("bob@relay-b") == "bob@relay-b"
    assert normalize_node_address("carol@sub.lab.edu.cn") == "carol@lab.edu.cn"
    assert normalize_node_address("dev@127.0.0.1") == "dev@127.0.0.1"

    assert normalize_node_address_list(
        ["alice@r1.example.com", "alice@example.com", "bob@lab.org"]
    ) == ["alice@example.com", "bob@lab.org"]

    for bad in ("", "alice", "alice@", "@example.com", "a@b@c", "alice@a..b", "bad name@example.com", 123):
        with pytest.raises(ValueError):
            normalize_node_address(bad)


def test_chatgroup_strict_node_domain_acl_and_cross_domain_isolation(tmp_path: Path):
    store = ChatgroupStore(tmp_path / "cg.sqlite3")

    # Rejects bare node IDs for actor and allowed_nodes
    with pytest.raises(HTTPException) as e1:
        store.execute("alice", {"op": "create", "title": "Bad"})
    assert e1.value.status_code == 400

    with pytest.raises(HTTPException) as e2:
        store.execute("alice@example.com", {"op": "create", "title": "Bad", "allowed_nodes": ["bob"]})
    assert e2.value.status_code == 400

    # Shard subdomain normalizes to apex; same node name on another domain is denied!
    room = store.execute(
        "alice@r1.example.com",
        {"op": "create", "title": "Federated", "allowed_nodes": ["bob@r2.example.com", "carol@lab.org"]},
    )
    assert room["host_node_id"] == "alice@example.com"
    assert room["allowed_nodes"] == ["bob@example.com", "carol@lab.org"]

    bob_state = store.execute("bob@example.com", {"op": "state", "room": room["token"]})
    assert bob_state["me"] == "h_bob@example.com"

    carol_state = store.execute("carol@lab.org", {"op": "state", "room": room["token"]})
    assert carol_state["me"] == "h_carol@lab.org"

    with pytest.raises(HTTPException) as e3:
        store.execute("bob@lab.org", {"op": "state", "room": room["token"]})
    assert e3.value.status_code == 403

    # access op also rejects bare node IDs
    with pytest.raises(HTTPException) as e4:
        store.execute("alice@example.com", {"op": "access", "room": room["token"], "allowed_nodes": ["carol"]})
    assert e4.value.status_code == 400


def test_collab_manager_and_relay_strict_node_domain_acl(tmp_path: Path, monkeypatch):
    mgr = CollabManager(state_file=tmp_path / "collab.json", relay_cfg_path=tmp_path / "no_relay.json")

    with pytest.raises(ValueError):
        mgr.set_mode("w1", mode="collab", allowed_nodes=["bob"], sync_relay=False)

    rec = mgr.set_mode("w1", mode="collab", allowed_nodes=["bob@r1.example.com"], sync_relay=False)
    assert rec["allowed_nodes"] == ["bob@example.com"]

    cfg = tmp_path / "relay_server.json"
    cfg.write_text(
        json.dumps(
            {
                "cookie_secret": "strict-acl-relay-secret-key-32ch!",
                "a2a": {"relay_host": "example.com"},
                "nodes": [
                    {"node_id": "alice", "access_password": "alice-password-1", "tunnel_secret": "alice-sec"},
                    {"node_id": "bob", "access_password": "bob-password-1", "tunnel_secret": "bob-sec"},
                    {"node_id": "eve", "access_password": "eve-password-1", "tunnel_secret": "eve-sec"},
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
    host_headers = {"X-Zhongling-Node-Id": "alice", "X-Zhongling-Tunnel-Secret": "alice-sec"}
    tok = "rm_1122334455667788"

    # Reject bare node ID in relay upsert
    r_bad = client.post(
        "/api/relay-collab/rooms",
        headers=host_headers,
        json={"token": tok, "work_id": "w1", "title": "ACL", "allowed_nodes": ["bob"]},
    )
    assert r_bad.status_code == 400

    # Accept canonical node@domain (collapsing shard subdomain)
    r_ok = client.post(
        "/api/relay-collab/rooms",
        headers=host_headers,
        json={"token": tok, "work_id": "w1", "title": "ACL", "allowed_nodes": ["bob@r2.example.com"]},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["room"]["allowed_nodes"] == ["bob@example.com"]

    captured: list[dict] = []

    async def fake_forward(nid: str, method: str, path: str, **kwargs):
        if method == "POST":
            captured.append(json.loads((kwargs.get("body") or b"{}").decode("utf-8")))
            return 200, {}, json.dumps({"ok": True}).encode("utf-8")
        return 200, {}, json.dumps({"ok": True, "work_id": "w1", "title": "ACL", "messages": []}).encode("utf-8")

    monkeypatch.setitem(relay_mod.relay_state.tunnels, "alice", object())
    monkeypatch.setattr(relay_mod, "_forward_http_via_tunnel", fake_forward)

    bob = TestClient(relay_mod.app)
    assert bob.post("/api/auth/login", json={"node_id": "bob", "password": "bob-password-1"}).status_code == 200
    r_state = bob.get(f"/api/room/{tok}/state")
    assert r_state.status_code == 200
    assert r_state.json()["visitor_node"] == "bob@example.com"
    assert r_state.json()["host_node"] == "alice@example.com"

    assert bob.post(f"/api/room/{tok}/send", json={"prompt": "hi", "sender": "Bob"}).status_code == 200
    assert captured[-1]["sender_node"] == "bob@example.com"

    # Non-public room with empty allowed_nodes rejects non-host visitors
    r_empty = client.post(
        "/api/relay-collab/rooms",
        headers=host_headers,
        json={"token": tok, "work_id": "w1", "title": "HostOnly", "allowed_nodes": [], "is_public": False},
    )
    assert r_empty.status_code == 200
    assert bob.get(f"/api/room/{tok}/state").status_code == 403

    # Relay chatgroup endpoint qualifies caller to node@domain
    r_cg = client.post(
        "/relay/chatgroup",
        headers=host_headers,
        json={"op": "create", "title": "Team", "allowed_nodes": ["bob@r1.example.com"]},
    )
    assert r_cg.status_code == 200
    cg_data = r_cg.json()
    assert cg_data["host_node_id"] == "alice@example.com"
    assert cg_data["allowed_nodes"] == ["bob@example.com"]


def test_ctl_room_allow_rejects_bare_node_id(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["ctl", "room", "create", "Demo", "--allow", "bare_node"])
    with pytest.raises(SystemExit) as exc:
        ctl.main()
    assert exc.value.code == 2
