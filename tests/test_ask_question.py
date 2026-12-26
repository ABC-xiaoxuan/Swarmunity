"""Tests for interactive ask_question (agy transcript hydration) and Codex requestUserInput support."""

from __future__ import annotations

import json
from pathlib import Path

from zhongling.codex_backend import CodexSwarmBackend, _CodexWorkerRuntime
from zhongling.models import ManagedRecord
from zhongling.ui_server import _extract_pending_ask_questions


def test_extract_pending_ask_questions_unanswered_and_answered(tmp_path: Path):
    wid = "ask-test-session"
    tpath = tmp_path / wid / ".system_generated" / "logs" / "transcript.jsonl"
    tpath.parent.mkdir(parents=True, exist_ok=True)

    q_payload = [
        {
            "question": "希望采用哪种方案？",
            "is_multi_select": False,
            "options": ["(Recommended) 方案 A：极简版", "方案 B：全功能版"],
        },
        {
            "question": "需要顺便开启哪些模块？",
            "is_multi_select": True,
            "options": ["缓存", "压缩", "监控"],
        },
    ]
    step_ask = {
        "step_index": 10,
        "source": "MODEL",
        "type": "PLANNER_RESPONSE",
        "status": "DONE",
        "tool_calls": [{"name": "ask_question", "args": {"questions": json.dumps(q_payload, ensure_ascii=False)}}],
    }
    tpath.write_text(json.dumps(step_ask, ensure_ascii=False) + "\n", encoding="utf-8")

    qs = _extract_pending_ask_questions(wid, brain_dir=tmp_path)
    assert len(qs) == 2
    assert qs[0]["question"] == "希望采用哪种方案？"
    assert qs[0]["is_multi_select"] is False
    assert [o["label"] for o in qs[0]["options"]] == ["(Recommended) 方案 A：极简版", "方案 B：全功能版"]
    assert qs[1]["is_multi_select"] is True
    assert len(qs[1]["options"]) == 3

    # Once answered (GENERIC DONE follows), it must no longer surface as pending
    step_done = {"step_index": 11, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": "A1: 方案 A"}
    tpath.write_text(
        json.dumps(step_ask, ensure_ascii=False) + "\n" + json.dumps(step_done, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    assert _extract_pending_ask_questions(wid, brain_dir=tmp_path) == []


def test_codex_request_user_input_and_resolve(tmp_path: Path):
    class _DummyStore:
        def list_managed(self):
            return []

        def get(self, _sid: str):
            return None

    alerts: list[tuple] = []
    sent: list[dict] = []
    backend = CodexSwarmBackend(
        store=_DummyStore(),  # type: ignore[arg-type]
        on_alert=lambda *a: alerts.append(a),
    )
    backend._send_json = lambda payload: sent.append(payload)  # type: ignore[method-assign]

    tid = "codex-tid-1"
    rec = ManagedRecord(work_id=tid, title="Codex Q&A", cwd=str(tmp_path), source_type="codex")
    w = _CodexWorkerRuntime(tid, str(tmp_path), rec)
    w.connected = True
    w.status = "running"
    backend._workers[tid] = w

    backend._handle_server_request(
        rpc_id=77,
        method="item/tool/requestUserInput",
        params={
            "threadId": tid,
            "questions": [
                {
                    "id": "approach",
                    "header": "Architecture",
                    "question": "Which approach should we take?",
                    "isOther": True,
                    "options": [
                        {"label": "Incremental (Recommended)", "description": "Safer rollout"},
                        {"label": "Rewrite", "description": "Clean slate"},
                    ],
                }
            ],
        },
    )

    assert w.status == "waiting_permission"
    assert w.pending_permission is not None
    assert w.pending_permission["kind"] == "user_input"
    assert len(w.pending_permission["questions"]) == 1
    assert w.pending_permission["questions"][0]["id"] == "approach"
    assert len(alerts) == 1

    perm_id = w.pending_permission["perm_id"]
    ok = backend.resolve_permission(tid, perm_id, "", answers={"approach": ["Incremental (Recommended)"]})
    assert ok is True
    assert w.pending_permission is None
    assert w.status == "running"
    assert sent == [
        {
            "jsonrpc": "2.0",
            "id": 77,
            "result": {"answers": {"approach": {"answers": ["Incremental (Recommended)"]}}},
        }
    ]
