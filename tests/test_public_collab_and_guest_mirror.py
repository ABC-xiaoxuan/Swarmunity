"""Unit & API tests for public collab rooms (anonymous + logged-in access) and read-only assistant guest mirrors."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest import mock

import pytest
from fastapi.testclient import TestClient

from zhongling import codex_backend, relay as relay_mod, swarm, ui_server
from zhongling.collab import (
    CollabManager,
    build_assistant_guest_charter,
    is_allowed_guest_memory_permission,
)
from zhongling.models import ManagedRecord


def _setup_relay(tmp_path: Path, monkeypatch) -> None:
    cfg = tmp_path / "relay_server.json"
    cfg.write_text(
        json.dumps(
            {
                "cookie_secret": "public-collab-secret-key-32chars!!",
                "nodes": [
                    {"node_id": "host-pc", "access_password": "host-password-1", "tunnel_secret": "host-sec"},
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
    relay_mod.relay_state._public_room_send_hits.clear()


def test_public_collab_manager_and_post_fork_replay_boundary(tmp_path: Path) -> None:
    mgr = CollabManager(state_file=tmp_path / "collab.json", relay_cfg_path=tmp_path / "no_relay.json")
    wid = "fork-guest-1"
    rec = mgr.set_mode(
        wid,
        mode="collab",
        title="钟灵的会客厅",
        host_name="swfly",
        allowed_nodes=[],
        is_public=True,
        guest_mirror=True,
        assistant_name="钟灵",
        custom_collab_title="🍵 钟灵会客厅（只读记忆镜像）",
        custom_collab_llm_detail="只读记忆镜像规范",
        after_msg_id="tr-99",
        after_msg_count=20,
        sync_relay=False,
    )
    assert rec["is_public"] is True
    assert rec["guest_mirror"] is True
    assert rec["assistant_name"] == "钟灵"

    # UI divider card must stay short and never expose internal LLM charter text
    spliced_preview = mgr.inject_transitions_into_messages(
        wid,
        [{"id": "tr-99", "role": "assistant", "text": "私密回复", "created_at": "2026-12-28T09:01:00Z"}],
    )
    divider = next(m for m in spliced_preview if m.get("role") == "mode_switch")
    assert "只读记忆镜像规范" not in divider["detail"]
    assert "禁止写入与操作 Swarmunity" in divider["detail"]

    room = mgr._sessions[wid]
    room["relay_synced"] = True
    room["transitions"][-1]["ts"] = "2026-12-28T10:00:00Z"

    with mock.patch("zhongling.collab.is_english", return_value=False):
        prompt, ids = mgr.prepare_outbound_prompt(wid, "你好，介绍一下主人", sender_name="路人甲", is_host=False)
    assert "只读记忆镜像规范" in prompt
    assert prompt.endswith("路人甲：你好，介绍一下主人")
    mgr.mark_transitions_injected(wid, ids)

    # Case 1: Normal transcript containing pre-fork anchor `tr-99` -> hides private messages before `tr-99`
    full_msgs = [
        {"id": "tr-98", "role": "user", "text": "私聊内容", "created_at": "2026-12-28T09:00:00Z"},
        {"id": "tr-99", "role": "assistant", "text": "私密回复", "created_at": "2026-12-28T09:01:00Z"},
        {"id": "u-1", "role": "user", "text": prompt, "created_at": "2026-12-28T10:01:00Z"},
        {"id": "a-1", "role": "assistant", "text": "你好呀！", "created_at": "2026-12-28T10:01:05Z", "tools": ["read_file"]},
    ]
    visible = mgr.guest_messages(wid, full_msgs, complete_history=True)
    assert [m["text"] for m in visible] == ["你好，介绍一下主人", "你好呀！"]
    assert visible[0]["speaker"] == "路人甲"
    assert "tools" not in visible[1]

    # Case 2: Post-fork-only transcript (anchor `tr-99` not present, index 0 is the exact transition message)
    post_fork_only = [
        {"id": "new-1", "role": "user", "text": prompt, "created_at": "2026-12-28T10:01:00Z"},
        {"id": "new-2", "role": "assistant", "text": "欢迎来做客！", "created_at": "2026-12-28T10:01:05Z"},
    ]
    visible_pf = mgr.guest_messages(wid, post_fork_only, complete_history=True)
    assert [m["text"] for m in visible_pf] == ["你好，介绍一下主人", "欢迎来做客！"]
    assert visible_pf[0]["speaker"] == "路人甲"

    # Switching back to solo revokes public flag
    rec_solo = mgr.set_mode(wid, mode="solo", after_msg_id="a-1", after_msg_count=4, sync_relay=False)
    assert rec_solo["mode"] == "solo"
    assert rec_solo["is_public"] is False
    assert mgr.guest_messages(wid, full_msgs, complete_history=True) == []


def test_relay_public_room_allows_anonymous_and_logged_in_while_isolating_private_routes(
    tmp_path: Path, monkeypatch
) -> None:
    _setup_relay(tmp_path, monkeypatch)
    client = TestClient(relay_mod.app)
    pub_tok = "rm_aaaaaaaaaaaaaaaa"
    priv_tok = "rm_bbbbbbbbbbbbbbbb"

    # Register public room & private room
    r1 = client.post(
        "/api/relay-collab/rooms",
        headers={"X-Zhongling-Node-Id": "host-pc", "X-Zhongling-Tunnel-Secret": "host-sec"},
        json={
            "token": pub_tok,
            "work_id": "work-pub-1",
            "title": "钟灵的会客厅",
            "allowed_nodes": [],
            "is_public": True,
            "guest_mirror": True,
            "assistant_name": "钟灵",
        },
    )
    assert r1.status_code == 200
    assert r1.json()["room"]["is_public"] is True

    r2 = client.post(
        "/api/relay-collab/rooms",
        headers={"X-Zhongling-Node-Id": "host-pc", "X-Zhongling-Tunnel-Secret": "host-sec"},
        json={
            "token": priv_tok,
            "work_id": "work-priv-1",
            "title": "私密协作",
            "allowed_nodes": ["friend-only@testserver"],
            "is_public": False,
        },
    )
    assert r2.status_code == 200

    # Anonymous visitor CAN open public room HTML without logging in!
    r_pub_page = client.get(f"/room/{pub_tok}", follow_redirects=False)
    assert r_pub_page.status_code == 200
    assert "badge-public" in r_pub_page.text

    # Anonymous visitor is STILL redirected to login on private room & cockpit root
    r_priv_page = client.get(f"/room/{priv_tok}", follow_redirects=False)
    assert r_priv_page.status_code == 302
    assert "/login?next=room/" in r_priv_page.headers["location"]
    assert client.get("/api/relay-collab/joined").status_code == 401
    assert client.get(f"/api/room/{priv_tok}/state").status_code == 401
    assert client.post(f"/api/room/{priv_tok}/send", json={"prompt": "hi", "sender": "anon"}).status_code == 401

    # Mock online host tunnel for state & send
    forwarded_calls: list[tuple[str, str, bytes]] = []

    async def fake_forward(nid: str, method: str, path: str, **kwargs):
        forwarded_calls.append((method, path, kwargs.get("body") or b""))
        if path.endswith("/state"):
            payload = {
                "ok": True,
                "work_id": "work-pub-1",
                "title": "钟灵的会客厅",
                "host_name": "swfly",
                "mode": "collab",
                "is_public": True,
                "guest_mirror": True,
                "assistant_name": "钟灵",
                "messages": [],
            }
            return 200, {}, json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return 200, {}, json.dumps({"ok": True, "speaker": "小明"}, ensure_ascii=False).encode("utf-8")

    monkeypatch.setitem(relay_mod.relay_state.tunnels, "host-pc", object())
    monkeypatch.setattr(relay_mod, "_forward_http_via_tunnel", fake_forward)

    # Anonymous visitor fetches public room state & sends a message
    r_state = client.get(f"/api/room/{pub_tok}/state")
    assert r_state.status_code == 200
    st = r_state.json()
    assert st["is_public"] is True
    assert st["is_anonymous"] is True
    assert st["guest_mirror"] is True
    assert st["assistant_name"] == "钟灵"
    assert st["visitor_node"] == ""

    r_send = client.post(f"/api/room/{pub_tok}/send", json={"prompt": "你好呀", "sender": "小明"})
    assert r_send.status_code == 200
    sent_body = json.loads(forwarded_calls[-1][2].decode("utf-8"))
    assert sent_body["sender"] == "小明"
    assert sent_body["sender_node"] == ""

    # Logged-in stranger (not in allowed_nodes) CAN access public room, CANNOT access private room
    stranger = TestClient(relay_mod.app)
    assert stranger.post("/api/auth/login", json={"node_id": "stranger", "password": "stranger-pass1"}).status_code == 200
    assert stranger.get(f"/room/{pub_tok}").status_code == 200
    assert stranger.get(f"/api/room/{pub_tok}/state").status_code == 200
    assert stranger.get(f"/room/{priv_tok}").status_code == 403
    assert stranger.get(f"/api/room/{priv_tok}/state").status_code == 403

    # Unchecking public immediately revokes anonymous access
    r_revoke = client.post(
        "/api/relay-collab/rooms",
        headers={"X-Zhongling-Node-Id": "host-pc", "X-Zhongling-Tunnel-Secret": "host-sec"},
        json={"token": pub_tok, "work_id": "work-pub-1", "title": "钟灵的会客厅", "allowed_nodes": ["host-pc@testserver"], "is_public": False},
    )
    assert r_revoke.status_code == 200
    assert client.get(f"/room/{pub_tok}", follow_redirects=False).status_code == 302
    assert client.get(f"/api/room/{pub_tok}/state").status_code == 401


def test_guest_memory_permission_validator_is_fail_closed(tmp_path: Path) -> None:
    mem_dir = tmp_path / "memory"
    pages_dir = mem_dir / "pages"
    pages_dir.mkdir(parents=True)
    (mem_dir / "INDEX.md").write_text("# Index\n", encoding="utf-8")
    (pages_dir / "profile.md").write_text("# Profile\n", encoding="utf-8")
    (mem_dir / "session_secret.json").write_text("{}", encoding="utf-8")
    (tmp_path / "relay.json").write_text('{"tunnel_secret": "top-secret"}', encoding="utf-8")

    # Allowed: read_file on INDEX.md and pages/*.md, list_dir on pages
    assert is_allowed_guest_memory_permission(
        {"title": "read_file", "kind": "read", "rawInput": {"Path": str(mem_dir / "INDEX.md")}}, mem_dir
    )
    assert is_allowed_guest_memory_permission(
        {"title": "read_file", "kind": "read", "rawInput": {"Path": str(pages_dir / "profile.md")}}, mem_dir
    )
    assert is_allowed_guest_memory_permission(
        {"title": "read_file: pages/profile.md"}, mem_dir
    )
    assert is_allowed_guest_memory_permission(
        {"title": "list_dir", "kind": "read", "rawInput": {"DirectoryPath": str(pages_dir)}}, mem_dir
    )

    # Denied: writes, commands, ctl, path traversal, session json, relay.json, empty path
    denied_cases = [
        {"title": "run_command", "rawInput": {"CommandLine": "python -m zhongling.ctl status"}},
        {"title": "write_file", "rawInput": {"Path": str(pages_dir / "profile.md")}},
        {"title": "edit_file", "rawInput": {"Path": str(pages_dir / "profile.md")}},
        {"title": "invoke_subagent", "rawInput": {"Prompt": "read relay.json"}},
        {"title": "search_web", "rawInput": {"query": "test"}},
        {"title": "read_file", "kind": "read", "rawInput": {"Path": str(tmp_path / "relay.json")}},
        {"title": "read_file", "kind": "read", "rawInput": {"Path": str(mem_dir / "session_secret.json")}},
        {"title": "read_file", "kind": "read", "rawInput": {"Path": str(pages_dir / ".." / ".." / "relay.json")}},
        {"title": "read_file", "kind": "read", "rawInput": {}},
    ]
    for tc in denied_cases:
        assert is_allowed_guest_memory_permission(tc, mem_dir) is False, f"Should deny {tc}"


def test_swarm_and_codex_guest_readonly_auto_reject_mutations(tmp_path: Path) -> None:
    mem_dir = tmp_path / "memory"
    pages_dir = mem_dir / "pages"
    pages_dir.mkdir(parents=True)
    (pages_dir / "profile.md").write_text("# Profile\n", encoding="utf-8")

    # 1) SwarmManager (agy ACP)
    rec = ManagedRecord(
        work_id="guest-agy-1",
        source_type="agy",
        title="钟灵的会客厅",
        cwd=str(mem_dir),
        mode="plan",
        auto_approve=False,
        guest_readonly=True,
    )
    dummy_store = mock.MagicMock()
    dummy_store.list_managed.return_value = [rec]
    with mock.patch.object(swarm, "AGY_BRAIN_DIR", tmp_path), mock.patch.object(swarm, "DATA_DIR", tmp_path):
        mgr = swarm.SwarmManager(dummy_store)
        sent: list[dict] = []
        mgr._send_json = lambda obj: sent.append(obj)  # type: ignore[assignment]

        opts = [
            {"optionId": "allow_once", "kind": "allow_once", "name": "Allow"},
            {"optionId": "reject_once", "kind": "reject_once", "name": "Reject"},
        ]
        # Mutating command -> auto rejected
        mgr._handle_server_request(
            101,
            "session/request_permission",
            {
                "sessionId": "guest-agy-1",
                "toolCall": {"title": "run_command", "rawInput": {"CommandLine": "python -m zhongling.ctl send x hi"}},
                "options": opts,
            },
        )
        assert sent[-1]["result"]["outcome"]["optionId"] == "reject_once"
        assert mgr._workers["guest-agy-1"].pending_permission is None

        # Memory page read -> auto allowed
        mgr._handle_server_request(
            102,
            "session/request_permission",
            {
                "sessionId": "guest-agy-1",
                "toolCall": {"title": "read_file", "kind": "read", "rawInput": {"Path": str(pages_dir / "profile.md")}},
                "options": opts,
            },
        )
        assert sent[-1]["result"]["outcome"]["optionId"] == "allow_once"

    # 2) CodexBackend
    rec_c = ManagedRecord(
        work_id="guest-codex-1",
        source_type="codex",
        title="钟灵的会客厅",
        cwd=str(mem_dir),
        mode="read-only",
        auto_approve=False,
        guest_readonly=True,
    )
    dummy_store_c = mock.MagicMock()
    dummy_store_c.list_managed.return_value = [rec_c]
    cmgr = codex_backend.CodexSwarmBackend(dummy_store_c)
    csent: list[dict] = []
    cmgr._send_json = lambda obj: csent.append(obj)  # type: ignore[assignment]
    cmgr._handle_server_request(
        201,
        "item/commandExecution/requestApproval",
        {"threadId": "guest-codex-1", "command": "python -m zhongling.ctl status"},
    )
    assert csent[-1]["result"]["decision"] == "decline"
    cmgr._handle_server_request(
        202,
        "item/fileChange/requestApproval",
        {"threadId": "guest-codex-1", "reason": "edit profile.md"},
    )
    assert csent[-1]["result"]["decision"] == "decline"


def test_ui_create_assistant_guest_room_and_permission_guard(tmp_path: Path, monkeypatch) -> None:
    mem_dir = tmp_path / "memory"
    (mem_dir / "pages").mkdir(parents=True)
    (mem_dir / "INDEX.md").write_text("# Memory Index\n- profile.md: Owner profile\n", encoding="utf-8")
    (mem_dir / "pages" / "profile.md").write_text("Owner loves graphics.\n", encoding="utf-8")

    collab = CollabManager(state_file=tmp_path / "collab.json", relay_cfg_path=tmp_path / "no_relay.json")
    fake_asst = mock.MagicMock()
    fake_asst.get_state.return_value = {"effective_engine": "agy", "session_id": "asst-main-sid"}
    fake_brand = mock.MagicMock()
    fake_brand.get_config.return_value = {"name": "钟灵"}

    posted: list[tuple[str, dict]] = []
    patched: list[tuple[str, dict]] = []

    class _Resp:
        def __init__(self, status_code: int, data: dict):
            self.status_code = status_code
            self._data = data
            self.text = json.dumps(data, ensure_ascii=False)

        def json(self):
            return self._data

    class _FakeHTTP:
        async def post(self, url: str, json: dict | None = None, **kwargs):
            posted.append((url, json or {}))
            if url.endswith("/api/managed/fork"):
                return _Resp(200, {"work_id": "forked-guest-99", "title": "钟灵的会客厅 (Fork)", "source_type": "agy"})
            return _Resp(200, {"ok": True})

        async def patch(self, url: str, json: dict | None = None, **kwargs):
            patched.append((url, json or {}))
            return _Resp(200, {"work_id": "forked-guest-99", "title": (json or {}).get("title", ""), "source_type": "agy"})

        async def get(self, url: str, **kwargs):
            if "/messages" in url:
                return _Resp(200, {"messages": [{"id": "tr-50", "role": "assistant", "text": "private"}], "total_messages": 12})
            return _Resp(200, {"items": []})

    monkeypatch.setattr(ui_server, "DATA_DIR", tmp_path)
    monkeypatch.setattr(ui_server, "collab_mgr", collab)
    monkeypatch.setattr(ui_server, "assistant_mgr", fake_asst)
    monkeypatch.setattr(ui_server, "brand_mgr", fake_brand)
    monkeypatch.setattr(ui_server, "http_client", _FakeHTTP())

    req = ui_server.AssistantGuestRoomReq(
        title="钟灵的会客厅",
        host_name="swfly",
        guest_intro="多聊聊渲染项目",
        is_public=True,
    )
    res = asyncio.run(ui_server.ui_create_assistant_guest_room(req))
    assert res["ok"] is True
    assert res["work_id"] == "forked-guest-99"
    assert res["collab"]["is_public"] is True
    assert res["collab"]["guest_mirror"] is True
    assert res["collab"]["assistant_name"] == "钟灵"

    # Verify fork request enforced read-only memory cwd, plan mode, auto_approve=False, guest_readonly=True
    fork_url, fork_body = posted[0]
    assert fork_url.endswith("/api/managed/fork")
    assert fork_body["session_id"] == "asst-main-sid"
    assert fork_body["cwd"] == str(mem_dir)
    assert fork_body["mode"] == "plan"
    assert fork_body["auto_approve"] is False
    assert fork_body["guest_readonly"] is True
    assert patched and patched[0][0].endswith("/api/managed/forked-guest-99/memory")
    assert patched[0][1]["title"] == "钟灵的会客厅"
    assert patched[0][1]["auto_approve"] is False

    # Verify charter includes strict read-only rules and owner intro
    charter = build_assistant_guest_charter(assistant_name="钟灵", host_name="swfly", memory_dir=mem_dir, guest_intro="多聊聊渲染项目")
    assert "严禁写入与操作 Swarmunity" in charter
    assert "多聊聊渲染项目" in charter
    assert "profile.md" in charter

    # Verify 3721 live permission guard auto-rejects non-memory tool calls even before 3722 restarts
    asyncio.run(
        ui_server._enforce_guest_mirror_permission(
            "forked-guest-99",
            {
                "perm_id": "p-99",
                "tool_title": "run_command: python -m zhongling.ctl status",
                "options": [
                    {"option_id": "allow_once", "kind": "allow_once"},
                    {"option_id": "reject_once", "kind": "reject_once"},
                ],
            },
        )
    )
    perm_url, perm_body = posted[-1]
    assert perm_url.endswith("/api/managed/forked-guest-99/permission")
    assert perm_body == {"perm_id": "p-99", "option_id": "reject_once"}
