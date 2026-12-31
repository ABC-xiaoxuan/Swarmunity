"""Tests for Collab A2A invite notifications, structured collab_room view metadata, and relay hint forwarding."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from zhongling import ui_server
from zhongling.a2a import A2AManager, _extract_collab_room_info
from zhongling.collab import CollabManager


def test_extract_collab_room_info_structured_and_fallback():
    env_structured = {
        "from": "alice@r1.example.com",
        "meta": {
            "collab_room": {
                "token": "rm_0123456789abcdef",
                "title": "架构评审",
                "share_url": "https://example.com/room/rm_0123456789abcdef",
                "host_name": "Alice",
                "host_node": "alice@r1.example.com",
                "host_relay": "example.com",
                "guest_mirror": False,
            }
        },
    }
    info = _extract_collab_room_info(env_structured, "邀请加入", "正文")
    assert info is not None
    assert info["token"] == "rm_0123456789abcdef"
    assert info["title"] == "架构评审"
    assert info["host_node"] == "alice@example.com"
    assert info["host_relay"] == "example.com"

    # Fallback extraction from plain link in body (preserves exact shard host when no explicit ?relay=)
    env_plain = {"from": "bob@studio.org", "meta": {}}
    info2 = _extract_collab_room_info(
        env_plain,
        "发个链接",
        "进来聊：https://r2.studio.org/room/rm_abcdef0123456789?relay=studio.org",
    )
    assert info2 is not None
    assert info2["token"] == "rm_abcdef0123456789"
    assert info2["host_node"] == "bob@studio.org"
    assert info2["host_relay"] == "r2.studio.org"

    # Fallback extraction from ?collab_room=... query link and trailing slash + multi-param query
    info3 = _extract_collab_room_info(
        env_plain,
        "直达链接",
        "入口：https://r1.smucloud.com/?foo=1&collab_room=rm_1234567890abcdef&relay=r2.smucloud.com",
    )
    assert info3 is not None
    assert info3["token"] == "rm_1234567890abcdef"
    assert info3["host_relay"] == "r2.smucloud.com"

    info4 = _extract_collab_room_info(
        env_plain,
        "斜杠链接",
        "入口：https://r1.smucloud.com/room/rm_1234567890abcdef/?foo=1",
    )
    assert info4 is not None
    assert info4["token"] == "rm_1234567890abcdef"
    assert info4["host_relay"] == "r1.smucloud.com"

    # Legacy structured invite with apex host_relay upgrades to specific shard host from share_url
    env_legacy = {
        "from": "alice@smucloud.com",
        "meta": {
            "collab_room": {
                "token": "rm_0123456789abcdef",
                "title": "旧版邀请",
                "share_url": "https://r1.smucloud.com/room/rm_0123456789abcdef",
                "host_relay": "smucloud.com",
            }
        },
    }
    info_legacy = _extract_collab_room_info(env_legacy, "邀请", "正文")
    assert info_legacy is not None
    assert info_legacy["host_relay"] == "r1.smucloud.com"

    # Unrelated message returns None
    assert _extract_collab_room_info({"from": "bob@studio.org", "meta": {}}, "普通问候", "hello") is None


def test_a2a_enrich_message_exposes_collab_room(tmp_path: Path):
    mgr = A2AManager(store_path=tmp_path / "a2a.json", enable_bg_sync=False)
    raw_msg = {
        "id": "msg_1",
        "direction": "in",
        "source": "peer",
        "envelope": {
            "id": "msg_1",
            "from": "alice@example.com",
            "to": "bob@example.com",
            "kind": "notify",
            "summary": "Alice 邀请你加入协作对话",
            "body": "来一起看方案",
            "meta": {
                "collab_room": {
                    "token": "rm_aabbccddeeff0011",
                    "title": "方案联调",
                    "host_name": "Alice",
                    "host_node": "alice@example.com",
                    "host_relay": "example.com",
                }
            },
        },
    }
    enriched = mgr._enrich_message_for_view(raw_msg)
    assert enriched["collab_room"]["token"] == "rm_aabbccddeeff0011"
    assert enriched["collab_room"]["title"] == "方案联调"


def test_send_collab_a2a_invites_skips_self_and_handles_partial_failure(monkeypatch):
    sent_calls: list[dict] = []

    class FakeA2A:
        def send_message(self, **kwargs):
            if kwargs["to"] == "fail@lab.org":
                raise RuntimeError("offline")
            sent_calls.append(kwargs)
            return {"ok": True}

    monkeypatch.setattr(ui_server, "a2a_mgr", FakeA2A())
    monkeypatch.setattr(
        ui_server,
        "load_bridge_config",
        lambda: {"node_id": "alice", "relay_url": "wss://r1.example.com/tunnel/ws"},
    )

    res = ui_server._send_collab_a2a_invites(
        collab_rec={
            "room_token": "rm_1122334455667788",
            "share_url": "https://r1.example.com/room/rm_1122334455667788",
            "host_name": "Alice",
            "guest_mirror": False,
        },
        room_title="渲染联调",
        targets=["alice@r1.example.com", "bob@r2.example.com", "fail@lab.org"],
        note="请看一下第二张图",
    )
    assert res["sent"] == ["bob@example.com"]
    assert len(res["failed"]) == 1
    assert res["failed"][0]["to"] == "fail@lab.org"

    assert len(sent_calls) == 1
    call = sent_calls[0]
    assert call["to"] == "bob@example.com"
    assert call["kind"] == "notify"
    assert call["expect_reply"] is False
    assert call["source"] == "user"
    assert "请看一下第二张图" in call["body"]
    cr = call["meta"]["collab_room"]
    assert cr["token"] == "rm_1122334455667788"
    assert cr["title"] == "渲染联调"
    assert cr["host_node"] == "alice@example.com"
    assert cr["host_relay"] == "r1.example.com"


def test_collab_external_room_forwards_relay_hint(tmp_path: Path, monkeypatch):
    rc_path = tmp_path / "relay.json"
    rc_path.write_text(
        '{"enabled": true, "relay_url": "wss://r1.example.com/tunnel/ws", "node_id": "bob", "tunnel_secret": "sec"}',
        encoding="utf-8",
    )
    mgr = CollabManager(state_file=tmp_path / "collab.json", relay_cfg_path=rc_path)

    captured: list[tuple[str, str, dict]] = []

    class FakeResp:
        status_code = 200
        text = "{}"

        def json(self):
            return {"ok": True}

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url, params=None, headers=None):
            captured.append(("GET", url, dict(params or {})))
            return FakeResp()

        def post(self, url, params=None, headers=None, json=None):
            captured.append(("POST", url, dict(params or {})))
            return FakeResp()

    monkeypatch.setattr("zhongling.collab.httpx.Client", FakeClient)

    st, _ = mgr.fetch_external_room_state("rm_1122334455667788", limit=80, relay_hint="studio.org")
    assert st == 200
    assert captured[-1] == ("GET", "https://r1.example.com/api/room/rm_1122334455667788/state", {"limit": 80, "relay": "studio.org"})

    st2, _ = mgr.send_external_room_message("rm_1122334455667788", "hi", sender="Bob", relay_hint="studio.org")
    assert st2 == 200
    assert captured[-1] == ("POST", "https://r1.example.com/api/room/rm_1122334455667788/send", {"relay": "studio.org"})

    # Full URL relay hints should normalize cleanly to host[:port]
    st3, _ = mgr.fetch_external_room_state(
        "rm_1122334455667788", limit=80, relay_hint="https://r1.studio.org/room/rm_1122334455667788"
    )
    assert st3 == 200
    assert captured[-1] == ("GET", "https://r1.example.com/api/room/rm_1122334455667788/state", {"limit": 80, "relay": "r1.studio.org"})

    st4, _ = mgr.send_external_room_message(
        "rm_1122334455667788", "hi", sender="Bob", relay_hint="https://r1.studio.org:8443/room/rm_1122334455667788"
    )
    assert st4 == 200
    assert captured[-1] == ("POST", "https://r1.example.com/api/room/rm_1122334455667788/send", {"relay": "r1.studio.org:8443"})


def test_collab_load_local_relay_config_supports_env_and_legacy_password(tmp_path: Path, monkeypatch):
    from zhongling.collab import _load_local_relay_config

    legacy_cfg = tmp_path / "legacy_relay.json"
    legacy_cfg.write_text(
        '{"relay_url": "wss://r1.smucloud.com/tunnel/ws", "node_id": "swfly", "access_password": "legacy-pw"}',
        encoding="utf-8",
    )
    loaded = _load_local_relay_config(legacy_cfg)
    assert loaded == {
        "relay_url": "https://r1.smucloud.com",
        "node_id": "swfly",
        "tunnel_secret": "legacy-pw",
    }

    monkeypatch.setenv("ZHONGLING_RELAY_CONFIG", str(tmp_path / "missing.json"))
    monkeypatch.setenv("ZHONGLING_RELAY_URL", "https://v.smucloud.com/")
    monkeypatch.setenv("ZHONGLING_NODE_ID", "cloudnode")
    monkeypatch.setenv("ZHONGLING_TUNNEL_SECRET", "env-sec")
    env_loaded = _load_local_relay_config()
    assert env_loaded == {
        "relay_url": "https://v.smucloud.com",
        "node_id": "cloudnode",
        "tunnel_secret": "env-sec",
    }


def test_strict_e2ee_rpc_dispatches_external_room_state_and_send(tmp_path: Path, monkeypatch):
    import base64
    import json
    import time
    from fastapi.testclient import TestClient
    from zhongling.e2ee import (
        E2EEManager,
        decrypt_packet,
        derive_master_key,
        derive_subkeys,
        encrypt_packet,
        pack_inner_frame,
        unpack_inner_frame,
    )

    mgr = E2EEManager(config_file=tmp_path / "e2ee.json")
    st = mgr.configure(passphrase="strict-collab-e2ee-pass", iterations=100_000, strict=True)
    salt = base64.b64decode(st["salt_b64"])
    sub = derive_subkeys(derive_master_key("strict-collab-e2ee-pass", salt, iterations=100_000))
    monkeypatch.setattr(ui_server, "e2ee_mgr", mgr)

    calls: list[tuple] = []

    class FakeCollab:
        def fetch_external_room_state(self, token, limit=120, relay_hint=""):
            calls.append(("state", token, limit, relay_hint))
            return 200, {"ok": True, "title": "E2EE 协作", "messages": []}

        def send_external_room_message(self, token, prompt, sender="", relay_hint=""):
            calls.append(("send", token, prompt, sender, relay_hint))
            return 200, {"ok": True, "speaker": sender}

    monkeypatch.setattr(ui_server, "collab_mgr", FakeCollab())
    client = TestClient(ui_server.app)

    # 1) Encrypted GET /api/room/{tok}/state?limit=120&relay=r1.smucloud.com
    req_id = "e2ee-room-state-1"
    pkt = encrypt_packet(
        sub["c2s"],
        pack_inner_frame(
            {
                "id": req_id,
                "ts": int(time.time()),
                "method": "GET",
                "path": "/api/room/rm_0123456789abcdef/state",
                "query": "limit=120&relay=r1.smucloud.com",
                "headers": {},
            },
            b"",
        ),
        aad=b"swarmunity-e2ee-v1:c2s",
    )
    r1 = client.post("/api/e2ee/rpc", content=pkt, headers={"Content-Type": "application/octet-stream"})
    assert r1.status_code == 200
    rhdr, rbody = unpack_inner_frame(
        decrypt_packet(sub["s2c"], r1.content, aad=f"swarmunity-e2ee-v1:s2c:{req_id}".encode())
    )
    assert rhdr["status"] == 200
    assert json.loads(rbody.decode("utf-8"))["title"] == "E2EE 协作"
    assert calls[-1] == ("state", "rm_0123456789abcdef", 120, "r1.smucloud.com")

    # 2) Encrypted POST /api/room/{tok}/send?relay=r1.smucloud.com
    req_id2 = "e2ee-room-send-2"
    pkt2 = encrypt_packet(
        sub["c2s"],
        pack_inner_frame(
            {
                "id": req_id2,
                "ts": int(time.time()),
                "method": "POST",
                "path": "/api/room/rm_0123456789abcdef/send",
                "query": "relay=r1.smucloud.com",
                "headers": {"content-type": "application/json"},
            },
            json.dumps({"prompt": "你好", "sender": "swfly"}).encode("utf-8"),
        ),
        aad=b"swarmunity-e2ee-v1:c2s",
    )
    r2 = client.post("/api/e2ee/rpc", content=pkt2, headers={"Content-Type": "application/octet-stream"})
    assert r2.status_code == 200
    rhdr2, rbody2 = unpack_inner_frame(
        decrypt_packet(sub["s2c"], r2.content, aad=f"swarmunity-e2ee-v1:s2c:{req_id2}".encode())
    )
    assert rhdr2["status"] == 200
    assert json.loads(rbody2.decode("utf-8"))["ok"] is True
    assert calls[-1] == ("send", "rm_0123456789abcdef", "你好", "swfly", "r1.smucloud.com")
