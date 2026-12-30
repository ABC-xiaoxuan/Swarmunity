"""Unit & API tests for solo/collab session mode switching, speaker prefixing, and relay rooms."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from zhongling import relay as relay_mod
from zhongling.collab import CollabManager, MODE_TO_COLLAB_TITLE, MODE_TO_SOLO_TITLE


def test_collab_mode_transitions_prefix_and_timeline(tmp_path: Path):
    mgr = CollabManager(state_file=tmp_path / "collab_sessions.json")
    wid = "work-abc-123"

    # Default is solo -> prompt passes through untouched
    assert mgr.get_session(wid)["mode"] == "solo"
    fmt, pending = mgr.prepare_outbound_prompt(wid, "你好", is_host=True)
    assert fmt == "你好"
    assert pending == []

    # Switch to collab after message m2
    rec = mgr.set_mode(
        wid,
        mode="collab",
        title="联调项目",
        host_name="swfly",
        allowed_nodes=["daiweixuan@r1.example.com"],
        after_msg_id="m2",
        after_msg_count=2,
        sync_relay=False,
    )
    assert rec["mode"] == "collab"
    assert rec["room_token"].startswith("rm_")
    assert rec["allowed_nodes"] == ["daiweixuan@example.com"]

    # First outbound prompt in collab mode includes one-time transition preamble + speaker prefix
    with patch("zhongling.collab.is_english", return_value=False):
        fmt1, ids1 = mgr.prepare_outbound_prompt(wid, "先看一下接口", sender_name="戴玮轩", is_host=False)
    assert "本会话已转换为「协作 Session」" in fmt1
    assert fmt1.endswith("戴玮轩：先看一下接口")
    assert len(ids1) == 1
    mgr.mark_transitions_injected(wid, ids1)

    # Subsequent prompt in collab mode only has speaker prefix (no duplicate transition preamble!)
    with patch("zhongling.collab.is_english", return_value=False):
        fmt2, ids2 = mgr.prepare_outbound_prompt(wid, "我来补测试", is_host=True)
    assert "模式切换通知" not in fmt2
    assert fmt2 == "swfly：我来补测试"
    assert ids2 == []

    # Timeline splicing inserts mode_switch divider right after m2, moves speaker to header field, and preserves solo text
    raw_msgs = [
        {"id": "m1", "role": "user", "text": "注意：初始任务"},
        {"id": "m2", "role": "assistant", "text": "好的"},
        {"id": "m3", "role": "user", "text": fmt1},
        {"id": "m4", "role": "assistant", "text": "收到戴玮轩的建议"},
    ]
    spliced = mgr.inject_transitions_into_messages(wid, raw_msgs)
    assert [m["role"] for m in spliced] == ["user", "assistant", "mode_switch", "user", "assistant"]
    assert "speaker" not in spliced[0]
    assert spliced[0]["text"] == "注意：初始任务"
    assert spliced[2]["title"] == MODE_TO_COLLAB_TITLE
    assert spliced[3]["speaker"] == "戴玮轩"
    assert spliced[3]["text"] == "先看一下接口"

    # Switch back to solo -> clears room token, appends solo transition, next prompt has no speaker prefix
    rec2 = mgr.set_mode(
        wid,
        mode="solo",
        after_msg_id="m4",
        after_msg_count=4,
        sync_relay=False,
    )
    assert rec2["mode"] == "solo"
    assert rec2["room_token"] == ""
    with patch("zhongling.collab.is_english", return_value=False):
        fmt3, ids3 = mgr.prepare_outbound_prompt(wid, "继续独自收尾", is_host=True)
    assert "本会话已转换为「普通 Session」" in fmt3
    assert fmt3.endswith("继续独自收尾")
    assert "swfly：" not in fmt3
    assert len(ids3) == 1

    spliced2 = mgr.inject_transitions_into_messages(wid, raw_msgs)
    assert spliced2[-1]["role"] == "mode_switch"
    assert spliced2[-1]["title"] == MODE_TO_SOLO_TITLE


def test_paginated_slice_does_not_teleport_old_mode_switches_and_preserves_collab_speaker(tmp_path: Path):
    """Regression test: when `/messages?limit=16` returns only the tail of a 40-message session,
    older mode_switch records (whose anchor messages scrolled off the top) must NOT teleport into
    the middle or bottom of the visible slice, while still carrying forward `in_collab` state."""
    mgr = CollabManager(state_file=tmp_path / "collab_paginated.json", relay_cfg_path=tmp_path / "no_relay.json")
    wid = "sess-paginated-1"

    # Historical transitions at msg #6 (->collab), #22 (->solo), #22 (->collab), #38 (->solo)
    mgr.set_mode(wid, mode="collab", after_msg_id="m6", after_msg_count=6, sync_relay=False)
    mgr.set_mode(wid, mode="solo", after_msg_id="m22", after_msg_count=22, sync_relay=False)
    mgr.set_mode(wid, mode="collab", after_msg_id="m22", after_msg_count=22, sync_relay=False)
    mgr.set_mode(wid, mode="solo", after_msg_id="m38", after_msg_count=38, sync_relay=False)

    # Simulate paginated tail slice (last 16 of 40 messages: m25..m40)
    tail_msgs = []
    for i in range(25, 41):
        role = "user" if i % 2 == 1 else "assistant"
        text = f"swfly：消息 {i}" if (role == "user" and i <= 37) else f"消息 {i}"
        tail_msgs.append({"id": f"m{i}", "role": role, "text": text})

    spliced = mgr.inject_transitions_into_messages(wid, tail_msgs, total_messages=40)
    switches = [m for m in spliced if m.get("role") == "mode_switch"]
    # ONLY the transition anchored on m38 belongs inside m25..m40!
    assert len(switches) == 1
    assert switches[0]["to_mode"] == "solo"
    # Must NOT appear at the very bottom after m40!
    assert spliced[-1]["id"] == "m40"
    # Pre-window state was collab -> m25 speaker prefix must be cleanly extracted!
    assert spliced[0]["id"] == "m25"
    assert spliced[0]["speaker"] == "swfly"
    assert spliced[0]["text"] == "消息 25"
    # After m38 -> solo -> m39 stays normal user message without speaker extraction
    m39 = next(m for m in spliced if m.get("id") == "m39")
    assert "speaker" not in m39


def test_relay_collab_room_lifecycle_and_access_control(tmp_path: Path, monkeypatch):
    cfg = tmp_path / "relay_server.json"
    cfg.write_text(
        json.dumps(
            {
                "cookie_secret": "collab-test-cookie-secret-32chars!",
                "nodes": [
                    {"node_id": "host-pc", "access_password": "host-password-1", "tunnel_secret": "host-sec"},
                    {"node_id": "friend-a", "access_password": "friend-a-pass1", "tunnel_secret": "fa-sec"},
                    {"node_id": "stranger", "access_password": "stranger-pass1", "tunnel_secret": "st-sec"},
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
    tok = "rm_0123456789abcdef"

    # Host registers room via tunnel credentials (matching 3721 CollabManager sync!)
    r_up = client.post(
        "/api/relay-collab/rooms",
        headers={"X-Zhongling-Node-Id": "host-pc", "X-Zhongling-Tunnel-Secret": "host-sec"},
        json={"token": tok, "work_id": "work-99", "title": "协作测试", "allowed_nodes": ["friend-a@testserver"]},
    )
    assert r_up.status_code == 200

    # Unauthenticated visit redirects to login?next=room/<tok>
    r_anon = client.get(f"/room/{tok}", follow_redirects=False)
    assert r_anon.status_code == 302
    assert r_anon.headers["location"].endswith(f"/login?next=room/{tok}")

    # Stranger logged in -> 403 Forbidden
    stranger = TestClient(relay_mod.app)
    assert stranger.post("/api/auth/login", json={"node_id": "stranger", "password": "stranger-pass1"}).status_code == 200
    assert stranger.get(f"/room/{tok}").status_code == 403
    assert stranger.get(f"/api/room/{tok}/state").status_code == 403

    # Allowed friend-a logged in -> gets room HTML (200) and automatically records in joined workspace list
    friend = TestClient(relay_mod.app)
    assert friend.post("/api/auth/login", json={"node_id": "friend-a", "password": "friend-a-pass1"}).status_code == 200
    r_page = friend.get(f"/room/{tok}")
    assert r_page.status_code == 200
    assert "协作 Session" in r_page.text

    # An online visitor uses the native UI. Both kinds of link must still
    # select their own view, including behind a relay path prefix.
    monkeypatch.setitem(relay_mod.relay_state.tunnels, "friend-a", object())
    group = relay_mod.relay_state.chatgroups.execute(
        "host-pc@testserver", dict(op="create", title="Group", allowed_nodes=["friend-a@testserver"]))
    for token, view in ((tok, "collab_room"), (group["token"], "chatgroup")):
        path = f"/room/{token}"
        redirect = friend.get(path, headers={"X-Forwarded-Prefix": "/zl"}, follow_redirects=False)
        assert redirect.status_code == 302
        assert redirect.headers["location"] == f"/zl/?{view}={token}"
        assert stranger.get(path, follow_redirects=False).status_code == 403

    r_joined = friend.get("/api/relay-collab/joined")
    assert r_joined.status_code == 200
    rooms = r_joined.json()["rooms"]
    assert len(rooms) == 1
    assert rooms[0]["token"] == tok
    assert rooms[0]["host_node_id"] == "host-pc"
    assert rooms[0]["active"] is True

    # Host closes room (switches back to solo) -> room immediately returns 410 Gone and joined shows active=False
    r_del = client.delete(
        f"/api/relay-collab/rooms/{tok}",
        headers={"X-Zhongling-Node-Id": "host-pc", "X-Zhongling-Tunnel-Secret": "host-sec"},
    )
    assert r_del.status_code == 200
    assert friend.get(f"/room/{tok}").status_code == 410
    assert friend.get(f"/api/room/{tok}/state").status_code == 410
    assert friend.get("/api/relay-collab/joined").json()["rooms"][0]["active"] is False

    # Friend can remove the ended room card from their workspace
    assert friend.delete(f"/api/relay-collab/joined/{tok}").status_code == 200
    assert friend.get("/api/relay-collab/joined").json()["rooms"] == []
