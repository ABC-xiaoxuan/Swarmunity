from __future__ import annotations

import json
import os
from pathlib import Path

from zhongling.models import ChatMessage, ManagedRecord
from zhongling.swarm import SwarmManager, _WorkerRuntime, _inspect_agy_turn_transcript


def _write_transcript(brain_dir: Path, sid: str, steps: list[dict], *, mtime: float) -> Path:
    tpath = brain_dir / sid / ".system_generated" / "logs" / "transcript.jsonl"
    tpath.parent.mkdir(parents=True, exist_ok=True)
    tpath.write_text("\n".join(json.dumps(s, ensure_ascii=False) for s in steps) + "\n", encoding="utf-8")
    os.utime(tpath, (mtime, mtime))
    return tpath


class _DummyStore:
    def list_managed(self):
        return []

    def log_journal(self, _msg: str):
        pass

    def get(self, _sid: str):
        return None


def _make_running_worker(sid: str, cwd: Path, *, last_stream_mono: float) -> _WorkerRuntime:
    rec = ManagedRecord(work_id=sid, title=sid, cwd=str(cwd), source_type="agy")
    w = _WorkerRuntime(sid, str(cwd), rec)
    w.connected = True
    w.status = "running"
    w._in_prompt_turn = True
    w._last_stream_mono = last_stream_mono
    w.streaming_message = ChatMessage(id="a1", role="assistant", text="Subagent launched.", streaming=True)
    return w


def test_watchdog_never_cancels_parent_waiting_for_active_subagent(tmp_path: Path):
    """Regression test for RadClamp / logo-gen bug: invoke_subagent returns GENERIC status=DONE
    and parent ends its turn waiting for subagent reply; watchdog must keep it running."""
    now_ts = 1_800_000_000.0
    parent_sid = "parent-radclamp"
    sub_id = "946b357d-f0fa-40bd-a632-ca52b6094cd8"

    _write_transcript(
        tmp_path,
        parent_sid,
        [
            {"step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "created_at": "2026-12-27T06:49:41Z", "content": "开个 subagent 审稿"},
            {
                "step_index": 2,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "created_at": "2026-12-27T06:50:53Z",
                "content": (
                    "Created At: 2026-12-27T14:50:53+08:00\n"
                    "Created the following subagent:\n"
                    "{\n"
                    f'  "conversationId":  "{sub_id}",\n'
                    '  "logAbsoluteUri":  "file:///tmp/sub.jsonl"\n'
                    "}"
                ),
            },
            {
                "step_index": 3,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": "2026-12-27T06:50:54Z",
                "tool_calls": [],
                "content": "已启动子代理，审完后会自动回传。",
            },
        ],
        mtime=now_ts - 210.0,
    )

    info = _inspect_agy_turn_transcript(parent_sid, brain_dir=tmp_path, now_ts=now_ts)
    assert info["last_step_is_final_done"] is True
    assert info["current_cycle_running_subagents"] == [sub_id]
    assert info["stale_unfinished_tasks"] == []

    mgr = SwarmManager(store=_DummyStore(), engine="agy")  # type: ignore[arg-type]
    try:
        mgr._initialized = True
        cancelled: list[str] = []
        mgr.is_alive = lambda: True  # type: ignore[method-assign]
        mgr._rpc_notify = lambda m, p: cancelled.append(p["sessionId"]) if m == "session/cancel" else None  # type: ignore[method-assign]
        mgr._workers[parent_sid] = _make_running_worker(parent_sid, tmp_path, last_stream_mono=5000.0 - 210.0)

        reconciled = mgr._reconcile_stale_running_workers_once(now_mono=5000.0, now_ts=now_ts, brain_dir=tmp_path)
        assert reconciled == []
        assert cancelled == []
        assert mgr._workers[parent_sid]._auto_reconciling is False
        assert mgr._workers[parent_sid].status == "running"
        assert "等待子代理完成" in mgr._workers[parent_sid].status_detail
    finally:
        mgr.shutdown()


def test_parallel_subagents_sibling_reply_still_protects_running_peer(tmp_path: Path):
    """When subagent A replies and triggers a SYSTEM_MESSAGE wakeup while sibling B is still active,
    B must stay protected until B replies."""
    now_ts = 1_800_000_000.0
    parent_sid = "parent-fanout"
    sub_a = "aaaaaaaa-1111-2222-3333-444444444444"
    sub_b = "bbbbbbbb-1111-2222-3333-444444444444"

    # Child B is actively writing to its transcript 15 seconds ago
    _write_transcript(
        tmp_path,
        sub_b,
        [{"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "working"}],
        mtime=now_ts - 15.0,
    )

    _write_transcript(
        tmp_path,
        parent_sid,
        [
            {"step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "created_at": "2020-01-01T00:00:00Z", "content": "run 2 subagents"},
            {"step_index": 2, "source": "MODEL", "type": "GENERIC", "status": "DONE", "created_at": "2020-01-01T00:00:01Z", "content": f'Created the following subagent:\n{{"conversationId": "{sub_a}"}}'},
            {"step_index": 3, "source": "MODEL", "type": "GENERIC", "status": "DONE", "created_at": "2020-01-01T00:00:02Z", "content": f'Created the following subagent:\n{{"conversationId": "{sub_b}"}}'},
            {"step_index": 4, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "tool_calls": [], "content": "Launched both."},
            {"step_index": 5, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "status": "DONE", "content": f"<SYSTEM_MESSAGE>\n[Message] sender={sub_a} content=A done\n</SYSTEM_MESSAGE>"},
            {"step_index": 6, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "tool_calls": [], "content": "Got A, waiting for B."},
        ],
        mtime=now_ts - 60.0,
    )

    info = _inspect_agy_turn_transcript(parent_sid, brain_dir=tmp_path, now_ts=now_ts)
    assert info["current_cycle_running_subagents"] == [sub_b]
    assert info["stale_unfinished_tasks"] == []


def test_subagent_completion_re_enables_hung_rpc_reconcile_and_send_message_re_arms(tmp_path: Path):
    """After subagent replies via sender=<id>, a genuinely hung parent RPC can be reconciled;
    sending a follow-up send_message to that subagent re-arms protection."""
    now_ts = 1_800_000_000.0
    parent_sid = "parent-pingpong"
    sub_id = "cccccccc-1111-2222-3333-444444444444"

    # Case 1: Subagent replied, parent gave final answer, RPC genuinely hung
    _write_transcript(
        tmp_path,
        parent_sid,
        [
            {"step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "content": "review"},
            {"step_index": 2, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": f'Created the following subagent:\n{{"conversationId": "{sub_id}"}}'},
            {"step_index": 3, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "tool_calls": [], "content": "waiting"},
            {"step_index": 4, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "status": "DONE", "content": f"[Message] sender={sub_id} content=done"},
            {"step_index": 5, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "tool_calls": [], "content": "All done!"},
        ],
        mtime=now_ts - 40.0,
    )
    info1 = _inspect_agy_turn_transcript(parent_sid, brain_dir=tmp_path, now_ts=now_ts)
    assert info1["current_cycle_running_subagents"] == []
    assert info1["stale_unfinished_tasks"] == []

    # Case 2: Parent sends follow-up send_message to the same subagent and waits again
    _write_transcript(
        tmp_path,
        parent_sid,
        [
            {"step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "content": "review"},
            {"step_index": 2, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": f'Created the following subagent:\n{{"conversationId": "{sub_id}"}}'},
            {"step_index": 3, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "status": "DONE", "content": f"[Message] sender={sub_id} content=round 1"},
            {
                "step_index": 4,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [{"name": "send_message", "args": {"Recipient": f'"{sub_id}"', "Message": '"check appendix"'}}],
                "content": "",
            },
            {"step_index": 5, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "tool_calls": [], "content": "Asked subagent to check appendix."},
        ],
        mtime=now_ts - 60.0,
    )
    info2 = _inspect_agy_turn_transcript(parent_sid, brain_dir=tmp_path, now_ts=now_ts)
    assert info2["current_cycle_running_subagents"] == [sub_id]

    # Case 3: manage_subagents kill clears protection
    _write_transcript(
        tmp_path,
        parent_sid,
        [
            {"step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "content": "review"},
            {"step_index": 2, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": f'Created the following subagent:\n{{"conversationId": "{sub_id}"}}'},
            {
                "step_index": 3,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [{"name": "manage_subagents", "args": {"Action": '"kill_all"'}}],
                "content": "",
            },
            {"step_index": 4, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "tool_calls": [], "content": "Stopped."},
        ],
        mtime=now_ts - 40.0,
    )
    info3 = _inspect_agy_turn_transcript(parent_sid, brain_dir=tmp_path, now_ts=now_ts)
    assert info3["current_cycle_running_subagents"] == []
