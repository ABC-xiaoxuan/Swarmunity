"""Unit & HTTP integration tests for interactive `ask_question` choice cards in Assistant Chat."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from zhongling import assistant_session as session, ui_server as ui


def _write_transcript(brain_dir: Path, sid: str, steps: list[dict]) -> Path:
    tf = brain_dir / sid / ".system_generated" / "logs" / "transcript.jsonl"
    tf.parent.mkdir(parents=True, exist_ok=True)
    tf.write_text("\n".join(json.dumps(s, ensure_ascii=False) for s in steps) + "\n", encoding="utf-8")
    return tf


@pytest.fixture
def ask_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    brain_dir = tmp_path / "brain"
    brain_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(session, "AGY_BRAIN_DIR", brain_dir)

    state_file = tmp_path / "assistant.json"
    mgr = session.AssistantSessionManager(lambda: "http://127.0.0.1:1", state_file=state_file)
    monkeypatch.setattr(ui, "assistant_mgr", mgr)

    async def _fake_model(_):
        return "test-model"

    monkeypatch.setattr(ui, "_resolve_agentic_model", _fake_model)
    mgr.get_effective_engine = lambda: "agy"
    mgr._ensure_session_ready = lambda: "sid-ask-001"
    mgr._apply_model_if_needed = lambda *_a, **_kw: None
    mgr._register_internal_id = lambda _: None
    mgr._build_bootstrap_prefix = lambda: ("bootstrap", 1)
    mgr._rpc_call = Mock(return_value={"stopReason": "end_turn"})

    finished = threading.Event()
    orig_run_turn = mgr._run_turn

    def _observed_run_turn(*args, **kwargs):
        try:
            orig_run_turn(*args, **kwargs)
        finally:
            finished.set()

    mgr._run_turn = _observed_run_turn
    client = TestClient(ui.app)
    try:
        yield mgr, client, brain_dir, finished
    finally:
        client.close()


def test_assistant_extracts_structured_ask_question_from_agy_transcript(ask_env):
    mgr, client, brain_dir, finished = ask_env
    sid = "sid-ask-001"
    questions_payload = [
        {
            "question": "今晚打算怎么安排？",
            "is_multi_select": False,
            "options": [
                "(Recommended) 先吃顿好的，把电脑合上喘口气",
                "继续调教多 Agent 军团",
            ],
        },
        {
            "question": "顺手带点什么？（可多选）",
            "is_multi_select": True,
            "options": ["冰美式", "烤串", "水果"],
        },
    ]
    _write_transcript(
        brain_dir,
        sid,
        [
            {"type": "USER_INPUT", "status": "DONE"},
            {
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [
                    {
                        "name": "ask_question",
                        "args": {"questions": json.dumps(questions_payload, ensure_ascii=False)},
                    }
                ],
            },
        ],
    )

    with mgr._lock:
        mgr._session_id = sid
        mgr._messages.append(
            {
                "id": "asst-ask-1",
                "role": "assistant",
                "content": "今晚打算怎么安排？\n- [1] (Recommended) 先吃顿好的\n- [2] 继续调教",
                "tools": [{"id": "tc-1", "title": "Run ask_question", "status": "pending"}],
                "created_at": "2026-12-29T08:50:00Z",
            }
        )

    # Both full /api/chat and ?stream_only=1 expose structured pending_question
    r_full = client.get("/api/chat")
    assert r_full.status_code == 200
    d_full = r_full.json()
    pq = d_full["pending_question"]
    assert pq is not None
    assert pq["message_id"] == "asst-ask-1"
    assert len(pq["questions"]) == 2
    assert pq["questions"][0]["is_multi_select"] is False
    assert pq["questions"][1]["is_multi_select"] is True
    assert pq["questions"][0]["options"][0]["label"].startswith("(Recommended)")
    assert d_full["messages"][-1]["ask_questions"] == pq["questions"]

    r_stream = client.get("/api/chat", params={"stream_only": "1"})
    assert r_stream.status_code == 200
    assert r_stream.json()["pending_question"]["message_id"] == "asst-ask-1"

    # Submitting answer via /api/chat/ask-answer clears pending_question and dispatches turn
    r_ans = client.post(
        "/api/chat/ask-answer",
        json={
            "message_id": "asst-ask-1",
            "text": "1. (Recommended) 先吃顿好的，把电脑合上喘口气",
            "answers": {"q1": ["(Recommended) 先吃顿好的，把电脑合上喘口气"]},
        },
    )
    assert r_ans.status_code == 200, r_ans.text
    assert r_ans.json()["pending_question"] is None
    assert finished.wait(5)
    assert mgr._rpc_call.called
    sent_prompt = mgr._rpc_call.call_args.args[1]["prompt"][0]["text"]
    assert "先吃顿好的" in sent_prompt


def test_assistant_ask_question_rawinput_and_markdown_fallback_and_dismiss(ask_env):
    mgr, client, _brain_dir, _finished = ask_env

    # 1) ACP rawInput capture on tool_call
    mgr._streaming_message = {
        "id": "asst-raw-1",
        "role": "assistant",
        "content": "",
        "thinking": "",
        "tools": [],
        "streaming": True,
        "created_at": "2026-12-29T08:51:00Z",
        "updated_at": "2026-12-29T08:51:00Z",
        "event_seq": 0,
    }
    mgr._handle_session_update(
        {
            "sessionId": "sid-ask-001",
            "update": {
                "sessionUpdate": "tool_call",
                "toolCallId": "tc-raw",
                "title": "Run ask_question",
                "status": "pending",
                "rawInput": {
                    "questions": [
                        {
                            "question": "选哪个部署方式？",
                            "options": ["(Recommended) 渐进灰度", "全量切换"],
                            "is_multi_select": False,
                        }
                    ]
                },
            },
        }
    )
    with mgr._lock:
        captured_tools = list(mgr._streaming_message["tools"])
        mgr._streaming_message = None
        mgr._running = False
        mgr._messages.append(
            {
                "id": "asst-raw-1",
                "role": "assistant",
                "content": "请选择部署方式",
                "tools": captured_tools,
                "created_at": "2026-12-29T08:51:01Z",
            }
        )

    st = client.get("/api/chat").json()
    assert st["pending_question"]["questions"][0]["question"] == "选哪个部署方式？"

    # 2) Dismissing via cancel=True clears pending_question and does not resurrect
    r_dis = client.post("/api/chat/ask-answer", json={"message_id": "asst-raw-1", "cancel": True})
    assert r_dis.status_code == 200
    assert r_dis.json()["pending_question"] is None
    assert client.get("/api/chat").json()["pending_question"] is None

    # 3) Markdown fallback works cleanly on non-agy engine (e.g. Codex)
    mgr.get_effective_engine = lambda: "codex"
    with mgr._lock:
        mgr._dismissed_ask_msg_id = ""
        mgr._messages.append(
            {
                "id": "asst-md-1",
                "role": "assistant",
                "content": "选择测试范围？\n- [1] (Recommended) 仅测核心模块\n- [2] 全量回归",
                "tools": [{"id": "tc-md", "title": "ask_question", "status": "pending"}],
                "created_at": "2026-12-29T08:52:00Z",
            }
        )
    st_md = client.get("/api/chat").json()
    assert st_md["pending_question"]["message_id"] == "asst-md-1"
    assert len(st_md["pending_question"]["questions"][0]["options"]) == 2

    # 4) /api/chat/cancel also dismisses lingering pending_question
    r_cancel = client.post("/api/chat/cancel")
    assert r_cancel.status_code == 200
    assert r_cancel.json()["pending_question"] is None


def test_assistant_request_permission_still_auto_allows_normal_tools(ask_env):
    mgr, _client, _brain_dir, _finished = ask_env
    sent: list[dict] = []
    mgr._send_json = lambda payload: sent.append(payload)

    mgr._handle_rpc_message(
        {
            "jsonrpc": "2.0",
            "id": 42,
            "method": "session/request_permission",
            "params": {
                "toolCall": {"title": "python -m zhongling.ctl status"},
                "options": [
                    {"optionId": "allow_once", "kind": "allow_once"},
                    {"optionId": "reject_once", "kind": "reject_once"},
                ],
            },
        }
    )
    assert len(sent) == 1
    assert sent[0]["id"] == 42
    assert sent[0]["result"]["outcome"] == {"outcome": "selected", "optionId": "allow_once"}
