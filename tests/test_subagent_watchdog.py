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


def test_watchdog_protects_long_schedule_timer_after_sibling_command_finishes(tmp_path: Path):
    """Exact RadClamp 0ca80b5a regression: parallel run_command + 45m schedule timer.
    When the short command finishes 17s later and bumps last_wakeup_idx, the 45m timer
    must remain in current_cycle_running_tasks (never classified as stale and cancelled at 600s)."""
    sid = "sess-radclamp-timer"
    # Created at 2026-12-29T02:55:43Z -> epoch 1798512943
    created_iso = "2026-12-29T02:55:43Z"
    created_epoch = 1798512943.0
    now_20m_later = created_epoch + 1200.0  # 20 minutes into a 45-minute timer (> 600s stale cutoff!)

    _write_transcript(
        tmp_path,
        sid,
        [
            {"step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "created_at": created_iso, "content": "如何"},
            {
                "step_index": 2,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": created_iso,
                "tool_calls": [
                    {"name": "run_command", "args": {"CommandLine": '"check"'}},
                    {"name": "schedule", "args": {"DurationSeconds": "2700", "Prompt": '"Check benchmark"'}},
                ],
                "content": "",
            },
            {
                "step_index": 3,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "RUNNING",
                "created_at": created_iso,
                "content": f"Tool is running as a background task with task id: {sid}/task-10\nTask Description: check",
            },
            {
                "step_index": 4,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "RUNNING",
                "created_at": created_iso,
                "content": f"Tool is running as a background task with task id: {sid}/task-11\nTask Description: Timer: 45m, Prompt: Check benchmark",
            },
            {
                "step_index": 5,
                "source": "SYSTEM",
                "type": "SYSTEM_MESSAGE",
                "status": "DONE",
                "created_at": "2026-12-29T02:56:00Z",
                "content": f'[Message] sender={sid}/task-10 content=Task id "{sid}/task-10" finished with result: ok',
            },
            {
                "step_index": 6,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": "2026-12-29T02:56:16Z",
                "tool_calls": [],
                "content": "短命令结果已拉回，45 分钟定时巡检进行中。",
            },
        ],
        mtime=now_20m_later - 1100.0,
    )

    info = _inspect_agy_turn_transcript(sid, brain_dir=tmp_path, now_ts=now_20m_later)
    assert info["current_cycle_running_tasks"] == [f"{sid}/task-11"]
    assert info["stale_unfinished_tasks"] == []

    # Verify watchdog does NOT cancel at 20 minutes
    mgr = SwarmManager(store=_DummyStore(), engine="agy")  # type: ignore[arg-type]
    try:
        mgr._initialized = True
        cancelled: list[str] = []
        mgr.is_alive = lambda: True  # type: ignore[method-assign]
        mgr._rpc_notify = lambda m, p: cancelled.append(p["sessionId"]) if m == "session/cancel" else None  # type: ignore[method-assign]
        mgr._workers[sid] = _make_running_worker(sid, tmp_path, last_stream_mono=5000.0 - 1100.0)

        assert mgr._reconcile_stale_running_workers_once(now_mono=5000.0, now_ts=now_20m_later, brain_dir=tmp_path) == []
        assert cancelled == []
        assert mgr._workers[sid].status == "running"
    finally:
        mgr.shutdown()

    # If timer is genuinely 5+ minutes overdue (50m > 45m + 3m grace) without firing, it becomes stale
    info_overdue = _inspect_agy_turn_transcript(sid, brain_dir=tmp_path, now_ts=created_epoch + 3000.0)
    assert info_overdue["current_cycle_running_tasks"] == []
    assert len(info_overdue["stale_unfinished_tasks"]) == 1


def test_watchdog_protects_recurring_cron_across_multiple_ticks(tmp_path: Path):
    """Recurring schedule(CronExpression=...) must NOT be marked completed on its first tick;
    it only completes when cancelled via manage_task or MaxIterations is reached."""
    sid = "sess-cron-patrol"
    t0 = 1_800_000_000.0
    steps = [
        {"step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "content": "每10分钟巡检一次"},
        {
            "step_index": 2,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "tool_calls": [{"name": "schedule", "args": {"CronExpression": '"*/10 * * * *"', "Prompt": '"巡检状态"', "MaxIterations": "3"}}],
            "content": "",
        },
        {
            "step_index": 3,
            "source": "MODEL",
            "type": "GENERIC",
            "status": "RUNNING",
            "content": f"Tool is running as a background task with task id: {sid}/task-3\nTask Description: Cron: */10 * * * *, Prompt: 巡检状态",
        },
        {"step_index": 4, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "tool_calls": [], "content": "已启动每10分钟巡检。"},
        # Tick #1 fires
        {"step_index": 5, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "status": "DONE", "content": f"[Message] sender={sid}/task-3 content=巡检状态"},
        {"step_index": 6, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "tool_calls": [], "content": "第1次巡检正常。"},
        # Tick #2 fires
        {"step_index": 7, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "status": "DONE", "content": f"[Message] sender={sid}/task-3 content=巡检状态"},
        {"step_index": 8, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "tool_calls": [], "content": "第2次巡检正常。"},
    ]
    _write_transcript(tmp_path, sid, steps, mtime=t0 - 120.0)
    info = _inspect_agy_turn_transcript(sid, brain_dir=tmp_path, now_ts=t0)
    assert info["current_cycle_running_tasks"] == [f"{sid}/task-3"]
    assert info["stale_unfinished_tasks"] == []

    # Tick #3 reaches MaxIterations=3 -> now completes cleanly
    steps_done = steps + [
        {"step_index": 9, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "status": "DONE", "content": f"[Message] sender={sid}/task-3 content=巡检状态"},
        {"step_index": 10, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "tool_calls": [], "content": "第3次巡检完成，巡检结束。"},
    ]
    _write_transcript(tmp_path, sid, steps_done, mtime=t0 - 120.0)
    info_done = _inspect_agy_turn_transcript(sid, brain_dir=tmp_path, now_ts=t0)
    assert info_done["current_cycle_running_tasks"] == []
    assert info_done["stale_unfinished_tasks"] == []

    # Explicit cancel also clears recurring cron immediately
    steps_cancelled = steps + [
        {"step_index": 9, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": f'Task "{sid}/task-3" cancelled.'},
        {"step_index": 10, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "tool_calls": [], "content": "已取消巡检。"},
    ]
    _write_transcript(tmp_path, sid, steps_cancelled, mtime=t0 - 120.0)
    info_cancelled = _inspect_agy_turn_transcript(sid, brain_dir=tmp_path, now_ts=t0)
    assert info_cancelled["current_cycle_running_tasks"] == []


def test_watchdog_does_not_complete_task_on_still_running_heartbeat_or_live_log(tmp_path: Path):
    """Exact PGG3D 5e7b9a05 + b0af0352 regression:
    1) NotificationTimeoutSeconds ('Background command is still running after 600s') must NOT mark task completed.
    2) manage_task(status) returning 'Status: RUNNING' keeps task active.
    3) Sibling command whose task log was updated recently stays protected even after another task's wakeup."""
    sid = "sess-long-build"
    t0 = 1_800_000_000.0
    task_log_b = tmp_path / sid / ".system_generated" / "tasks" / "task-20.log"
    task_log_b.parent.mkdir(parents=True, exist_ok=True)
    task_log_b.write_text("[58/99] Building...\n", encoding="utf-8")
    os.utime(task_log_b, (t0 - 30.0, t0 - 30.0))

    _write_transcript(
        tmp_path,
        sid,
        [
            {"step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "content": "compile"},
            {
                "step_index": 2,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "RUNNING",
                "created_at": "2026-12-29T02:30:00Z",
                "content": f"Tool is running as a background task with task id: {sid}/task-10\nTask Description: codex exec",
            },
            {
                "step_index": 3,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "RUNNING",
                "created_at": "2026-12-29T02:30:05Z",
                "content": f"Tool is running as a background task with task id: {sid}/task-20\nTask Description: cmake --build",
            },
            {
                "step_index": 4,
                "source": "SYSTEM",
                "type": "SYSTEM_MESSAGE",
                "status": "DONE",
                "content": f"[Message] sender={sid}/task-10 content=Background command is still running after 600s: codex exec",
            },
            {
                "step_index": 5,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "content": f"Task: {sid}/task-10\nStatus: RUNNING\nLog: file:///tmp/task-10.log",
            },
            {
                "step_index": 6,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [],
                "content": "两个长任务都在正常推进，继续等待。",
            },
        ],
        mtime=t0 - 45.0,
    )

    info = _inspect_agy_turn_transcript(sid, brain_dir=tmp_path, now_ts=t0)
    assert set(info["current_cycle_running_tasks"]) == {f"{sid}/task-10", f"{sid}/task-20"}
    assert info["stale_unfinished_tasks"] == []

