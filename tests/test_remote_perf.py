"""Tests for remote first-paint latency optimizations (SafeGZipMiddleware, slim snapshot, relay index cache, WSS gz)."""

from __future__ import annotations

import asyncio
import base64
import gzip
import json
import os
import time
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI, Response
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from zhongling.http_compress import SafeGZipMiddleware, is_compressible_content_type
from zhongling.models import ChatMessage, ManagedRecord
from zhongling.relay import _NodeTunnel, _RelayState, _forward_http_via_tunnel, relay_state
from zhongling.swarm import SwarmManager, _WorkerRuntime, _inspect_agy_turn_transcript
from zhongling.ui_server import (
    _cap_streaming_message_for_sse,
    _compute_snapshot_delta,
    _enrich_step_text_timestamps,
    _get_cached_agy_transcript_msgs,
    _slim_snapshot_for_sse,
    _slim_snapshot_payload,
    _step_text_tracker,
)


def _make_gzip_test_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(SafeGZipMiddleware, min_size=128, compresslevel=5)

    @app.get("/big-json")
    async def big_json():
        return {"items": [{"id": i, "text": "hello swarmunity " * 10} for i in range(20)]}

    @app.get("/tiny-json")
    async def tiny_json():
        return {"ok": True}

    @app.get("/sse")
    async def sse():
        async def gen():
            yield "event: snapshot\ndata: " + ("x" * 2048) + "\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.get("/partial")
    async def partial():
        return Response(content=b"A" * 2048, status_code=206, media_type="text/plain")

    return app


def test_is_compressible_content_type():
    assert is_compressible_content_type("application/json; charset=utf-8") is True
    assert is_compressible_content_type("application/javascript") is True
    assert is_compressible_content_type("text/css; charset=utf-8") is True
    assert is_compressible_content_type("text/event-stream") is False
    assert is_compressible_content_type("text/event-stream; charset=utf-8") is False
    assert is_compressible_content_type("image/png") is False
    assert is_compressible_content_type("application/pdf") is False


def test_safe_gzip_middleware_compresses_json_and_skips_sse_and_partial():
    client = TestClient(_make_gzip_test_app())

    r = client.get("/big-json", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert r.headers.get("content-encoding") == "gzip"
    assert "Accept-Encoding" in (r.headers.get("vary") or "")
    assert len(r.json()["items"]) == 20

    r_no = client.get("/big-json", headers={"Accept-Encoding": "identity"})
    assert r_no.status_code == 200
    assert not r_no.headers.get("content-encoding")

    r_q0 = client.get("/big-json", headers={"Accept-Encoding": "gzip;q=0"})
    assert r_q0.status_code == 200
    assert not r_q0.headers.get("content-encoding")

    r_tiny = client.get("/tiny-json", headers={"Accept-Encoding": "gzip"})
    assert r_tiny.status_code == 200
    assert not r_tiny.headers.get("content-encoding")

    r_sse = client.get("/sse", headers={"Accept-Encoding": "gzip"})
    assert r_sse.status_code == 200
    assert not r_sse.headers.get("content-encoding")
    assert r_sse.text.startswith("event: snapshot\n")

    r_part = client.get("/partial", headers={"Accept-Encoding": "gzip"})
    assert r_part.status_code == 206
    assert not r_part.headers.get("content-encoding")


def test_slim_snapshot_payload_strips_streaming_message_only():
    raw = {
        "generated_at": "2026-12-26T00:00:00Z",
        "items": [
            {
                "work_id": "w1",
                "title": "Demo",
                "state": "running",
                "last_preview": "working...",
                "worker": {
                    "running": True,
                    "model": "gpt-5.4",
                    "streaming_message": {"id": "m1", "text": "x" * 50000, "thinking": "y" * 50000},
                },
            },
            {"work_id": "w2", "title": "Manual", "state": "manual", "worker": None},
        ],
    }
    slim = _slim_snapshot_payload(raw)
    assert slim["slim"] is True
    assert slim["items"][0]["worker"]["streaming_message"] is None
    assert slim["items"][0]["worker"]["running"] is True
    assert slim["items"][0]["title"] == "Demo"
    assert slim["items"][1]["worker"] is None
    # Original input is not mutated
    assert raw["items"][0]["worker"]["streaming_message"] is not None


def test_relay_index_cache_lifecycle():
    st = _RelayState()
    st.put_cached_index("nodeA", "text/html; charset=utf-8", b"<html>v1</html>")
    cached = st.get_cached_index("nodeA")
    assert cached is not None
    assert cached[0] == "text/html; charset=utf-8"
    assert cached[1] == b"<html>v1</html>"
    st.clear_node_dist_cache("nodeA")
    assert st.get_cached_index("nodeA") is None


def test_forward_http_via_tunnel_decompresses_body_gz():
    class _FakeWS:
        def __init__(self, payload: bytes, use_gz: bool):
            self.payload = payload
            self.use_gz = use_gz

        async def send_text(self, raw: str) -> None:
            msg = json.loads(raw)
            req_id = msg["id"]
            fut = tunnel.pending_http.pop(req_id, None)
            if fut and not fut.done():
                data = gzip.compress(self.payload, compresslevel=5) if self.use_gz else self.payload
                resp = {
                    "type": "http_resp",
                    "id": req_id,
                    "status": 200,
                    "headers": {"content-type": "application/json"},
                    "body_b64": base64.b64encode(data).decode("ascii"),
                }
                if self.use_gz:
                    resp["body_gz"] = True
                fut.set_result(resp)

    sample = json.dumps({"hello": "swarmunity" * 200}).encode("utf-8")

    for use_gz in (True, False):
        tunnel = _NodeTunnel(node_id="test_gz_node", ws=_FakeWS(sample, use_gz), hostname="pc")
        relay_state.tunnels["test_gz_node"] = tunnel
        try:
            status, headers, body = asyncio.run(
                _forward_http_via_tunnel("test_gz_node", "GET", "/api/snapshot", query="slim=1", timeout=5.0)
            )
            assert status == 200
            assert headers["content-type"] == "application/json"
            assert body == sample
        finally:
            relay_state.tunnels.pop("test_gz_node", None)


def _write_transcript(brain_dir: Path, sid: str, steps: list[dict], mtime: float) -> Path:
    tpath = brain_dir / sid / ".system_generated" / "logs" / "transcript.jsonl"
    tpath.parent.mkdir(parents=True, exist_ok=True)
    tpath.write_text("\n".join(json.dumps(s, ensure_ascii=False) for s in steps) + "\n", encoding="utf-8")
    os.utime(tpath, (mtime, mtime))
    return tpath


def test_inspect_agy_turn_transcript_and_watchdog(tmp_path):
    now_ts = 1_800_000_000.0
    sid_active = "sid-active-wait"
    sid_zombie = "sid-zombie-task"
    sid_pure = "sid-pure-hang"

    # 1) Legitimate current-cycle background task (like Maya render / active schedule timer)
    _write_transcript(
        tmp_path,
        sid_active,
        [
            {"step_index": 1, "source": "USER", "type": "USER_INPUT", "status": "DONE", "created_at": "2026-12-26T06:00:00Z", "content": "render it"},
            {"step_index": 2, "source": "MODEL", "type": "GENERIC", "status": "RUNNING", "created_at": "2026-12-26T06:01:00Z", "content": f"Tool is running as a background task with task id: {sid_active}/task-2"},
            {"step_index": 3, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": "2026-12-26T06:01:05Z", "tool_calls": [], "content": "Rendering in background..."},
        ],
        mtime=now_ts - 120.0,
    )

    # 2) Forgotten zombie background task from an earlier cycle (exact 修ci task-210 bug!)
    _write_transcript(
        tmp_path,
        sid_zombie,
        [
            {"step_index": 1, "source": "USER", "type": "USER_INPUT", "status": "DONE", "created_at": "2026-12-26T04:00:00Z", "content": "monitor CI"},
            {"step_index": 2, "source": "MODEL", "type": "GENERIC", "status": "RUNNING", "created_at": "2020-01-01T00:00:00Z", "content": f"Tool is running as a background task with task id: {sid_zombie}/task-210"},
            {"step_index": 3, "source": "MODEL", "type": "GENERIC", "status": "RUNNING", "created_at": "2026-12-26T04:49:46Z", "content": f"Tool is running as a background task with task id: {sid_zombie}/task-231"},
            {"step_index": 4, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "status": "DONE", "created_at": "2026-12-26T05:01:46Z", "content": f"sender={sid_zombie}/task-231 finished"},
            {"step_index": 5, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": "2026-12-26T05:02:11Z", "tool_calls": [], "content": "Final CI report done!"},
        ],
        mtime=now_ts - 150.0,
    )

    # 3) Pure ACP end-of-turn hang (zero unfinished tasks)
    _write_transcript(
        tmp_path,
        sid_pure,
        [
            {"step_index": 1, "source": "USER", "type": "USER_INPUT", "status": "DONE", "created_at": "2026-12-26T06:00:00Z", "content": "hello"},
            {"step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": "2026-12-26T06:00:05Z", "tool_calls": [], "content": "All done."},
        ],
        mtime=now_ts - 40.0,
    )

    info_active = _inspect_agy_turn_transcript(sid_active, brain_dir=tmp_path, now_ts=now_ts)
    assert info_active["last_step_is_final_done"] is True
    assert info_active["current_cycle_running_tasks"] == [f"{sid_active}/task-2"]
    assert info_active["stale_unfinished_tasks"] == []

    info_zombie = _inspect_agy_turn_transcript(sid_zombie, brain_dir=tmp_path, now_ts=now_ts)
    assert info_zombie["last_step_is_final_done"] is True
    assert info_zombie["current_cycle_running_tasks"] == []
    assert len(info_zombie["stale_unfinished_tasks"]) == 1
    assert info_zombie["stale_unfinished_tasks"][0][0] == f"{sid_zombie}/task-210"

    info_pure = _inspect_agy_turn_transcript(sid_pure, brain_dir=tmp_path, now_ts=now_ts)
    assert info_pure["last_step_is_final_done"] is True
    assert info_pure["current_cycle_running_tasks"] == []
    assert info_pure["stale_unfinished_tasks"] == []

    # Verify SwarmManager watchdog cancels ONLY zombie & pure-hang, NEVER active wait!
    class _DummyStore:
        def list_managed(self):
            return []

        def log_journal(self, _msg: str):
            pass

        def get(self, _sid: str):
            return None

    mgr = SwarmManager(store=_DummyStore(), engine="agy")  # type: ignore[arg-type]
    try:
        mgr._initialized = True
        cancelled_sids: list[str] = []
        mgr.is_alive = lambda: True  # type: ignore[method-assign]
        mgr._rpc_notify = lambda method, params: cancelled_sids.append(params["sessionId"]) if method == "session/cancel" else None  # type: ignore[method-assign]

        now_mono = 5000.0
        for sid, idle in ((sid_active, 120.0), (sid_zombie, 150.0), (sid_pure, 40.0)):
            rec = ManagedRecord(work_id=sid, title=sid, cwd=str(tmp_path), source_type="agy")
            w = _WorkerRuntime(sid, str(tmp_path), rec)
            w.connected = True
            w.status = "running"
            w.status_detail = "正在流式回复中…"
            w._in_prompt_turn = True
            w._last_stream_mono = now_mono - idle
            # Simulate an orphaned background tool left `in_progress` on sid_zombie & sid_active
            tools = (
                [{"id": "t-bg", "title": "ssh remote", "status": "in_progress"}]
                if sid in (sid_active, sid_zombie)
                else []
            )
            w.streaming_message = ChatMessage(id="a1", role="assistant", text="Done", tools=tools, streaming=True)
            mgr._workers[sid] = w

        reconciled = mgr._reconcile_stale_running_workers_once(now_mono=now_mono, now_ts=now_ts, brain_dir=tmp_path)
        assert set(reconciled) == {sid_zombie, sid_pure}
        assert set(cancelled_sids) == {sid_zombie, sid_pure}
        assert mgr._workers[sid_active]._auto_reconciling is False
        assert "等待后台任务" in mgr._workers[sid_active].status_detail
        assert mgr._workers[sid_zombie]._auto_reconciling is True
        assert mgr._workers[sid_pure]._auto_reconciling is True
    finally:
        mgr.shutdown()


def test_ui_server_agy_transcript_cache_hits_and_invalidates():
    calls = 0

    def fake_load(work_id: str, limit: int = 200):
        nonlocal calls
        calls += 1
        return [ChatMessage(id=f"m-{calls}", role="assistant", text="hi")]

    with (
        patch("zhongling.ui_server._transcript_signature", side_effect=[(100, 500), (100, 500), (200, 600)]),
        patch("zhongling.ui_server.load_messages_from_transcript", side_effect=fake_load),
    ):
        r1 = _get_cached_agy_transcript_msgs("cache-test-wid")
        r2 = _get_cached_agy_transcript_msgs("cache-test-wid")
        r3 = _get_cached_agy_transcript_msgs("cache-test-wid")
        assert calls == 2
        assert r1[0].id == "m-1"
        assert r2[0].id == "m-1"
        assert r3[0].id == "m-2"


def test_sse_slim_cap_and_incremental_snapshot_delta():
    huge_sm = {
        "id": "a1",
        "role": "assistant",
        "text": "hello world",
        "thinking": "T" * 20000,
        "progress_logs": [f"log {i}" for i in range(25)],
        "tools": [{"id": f"t{i}", "title": "cmd " + ("X" * 300), "status": "completed"} for i in range(40)],
        "streaming": True,
    }
    snap1 = {
        "generated_at": "2026-12-26T09:00:01Z",
        "counts": {"running": 1, "waiting": 1},
        "items": [
            {
                "work_id": "w-run",
                "title": "Runner",
                "state": "running",
                "waiting_seconds": 0,
                "updated_at": "2026-12-26T09:00:01.100Z",
                "worker": {"status": "running", "last_active_at": "2026-12-26T09:00:01.100Z", "streaming_message": huge_sm},
            },
            {
                "work_id": "w-wait",
                "title": "Waiter",
                "state": "waiting_input",
                "waiting_seconds": 65,
                "updated_at": "2026-12-26T08:50:00Z",
                "worker": {"status": "idle", "streaming_message": None},
            },
        ],
    }

    # 1) Unwatched: strips streaming_message completely
    slim_unwatched = _slim_snapshot_for_sse(snap1, set())
    assert slim_unwatched["items"][0]["worker"]["streaming_message"] is None

    # 2) Watched: keeps text, caps thinking tail (<=6050) & tools (<=28, title <=160)
    slim_watched = _slim_snapshot_for_sse(snap1, {"w-run"})
    wsm = slim_watched["items"][0]["worker"]["streaming_message"]
    assert wsm is not None
    assert wsm["text"] == "hello world"
    assert len(wsm["thinking"]) <= 6050
    assert len(wsm["tools"]) == 28
    assert len(wsm["tools"][0]["title"]) <= 160
    assert len(wsm["progress_logs"]) == 12

    # 3) Jitter-only tick (waiting_seconds 65 -> 72, same 10s bucket updated_at, unwatched thinking growth) -> None (0 bytes!)
    snap2 = json.loads(json.dumps(snap1))
    snap2["generated_at"] = "2026-12-26T09:00:04Z"
    snap2["items"][0]["updated_at"] = "2026-12-26T09:00:04.500Z"
    snap2["items"][0]["worker"]["last_active_at"] = "2026-12-26T09:00:04.500Z"
    snap2["items"][0]["worker"]["streaming_message"]["thinking"] += "MORE THINKING" * 100
    snap2["items"][1]["waiting_seconds"] = 72
    slim2 = _slim_snapshot_for_sse(snap2, set())
    diff_none, urgent_none = _compute_snapshot_delta(slim_unwatched, slim2, set())
    assert diff_none is None
    assert urgent_none is False

    # 4) Real state change on 1 card -> delta upserts ONLY that 1 card and marks urgent=True!
    snap3 = json.loads(json.dumps(snap2))
    snap3["counts"] = {"running": 0, "waiting": 2}
    snap3["items"][0]["state"] = "waiting_input"
    snap3["items"][0]["worker"]["status"] = "idle"
    snap3["items"][0]["worker"]["streaming_message"] = None
    slim3 = _slim_snapshot_for_sse(snap3, set())
    diff3, urgent3 = _compute_snapshot_delta(slim_unwatched, slim3, set())
    assert diff3 is not None
    assert urgent3 is True
    assert diff3["patch"] == {"counts": {"running": 0, "waiting": 2}}
    assert len(diff3["upsert"]) == 1
    assert diff3["upsert"][0]["work_id"] == "w-run"
    assert "order" not in diff3
    assert "removed" not in diff3


def test_step_text_updated_at_ignores_thinking_and_tools_and_moves_only_on_text():
    _step_text_tracker.clear()
    try:
        base_snap = {
            "generated_at": "2026-12-26T12:00:00Z",
            "items": [
                {
                    "work_id": "w-silent",
                    "state": "running",
                    "created_at": "2026-12-26T10:00:00Z",
                    "updated_at": "2026-12-26T12:00:05Z",
                    "memory": {"updated_at": "2026-12-26T11:30:00Z"},
                    "worker": {
                        "status": "running",
                        "last_active_at": "2026-12-26T12:00:05Z",
                        "streaming_message": {
                            "id": "m-1",
                            "created_at": "2026-12-26T11:30:00Z",
                            "text": "",
                            "thinking": "thinking step 1...",
                            "progress_logs": [],
                            "tools": [{"id": "t1", "title": "run_cmd"}],
                        },
                    },
                }
            ],
        }

        # Initial seed with no step text uses sm.created_at, NOT last_active_at
        out1 = _enrich_step_text_timestamps(base_snap, now_mono=100.0, now_iso="2026-12-26T12:00:05Z")
        assert out1["items"][0]["step_text_updated_at"] == "2026-12-26T11:30:00Z"

        # More thinking & tool calls -> timestamp stays completely frozen!
        snap2 = json.loads(json.dumps(base_snap))
        snap2["items"][0]["updated_at"] = "2026-12-26T12:01:00Z"
        snap2["items"][0]["worker"]["last_active_at"] = "2026-12-26T12:01:00Z"
        snap2["items"][0]["worker"]["streaming_message"]["thinking"] += " more thinking..."
        snap2["items"][0]["worker"]["streaming_message"]["tools"].append({"id": "t2", "title": "grep"})
        out2 = _enrich_step_text_timestamps(snap2, now_mono=155.0, now_iso="2026-12-26T12:01:00Z")
        assert out2["items"][0]["step_text_updated_at"] == "2026-12-26T11:30:00Z"

        # Visible step text appears -> bumps immediately!
        snap3 = json.loads(json.dumps(snap2))
        snap3["items"][0]["worker"]["streaming_message"]["text"] = "已完成编译"
        out3 = _enrich_step_text_timestamps(snap3, now_mono=160.0, now_iso="2026-12-26T12:01:05Z")
        assert out3["items"][0]["step_text_updated_at"] == "2026-12-26T12:01:05Z"

        # Mid-sentence streaming continuation within 15s debounce -> does NOT re-bump
        snap4 = json.loads(json.dumps(snap3))
        snap4["items"][0]["worker"]["streaming_message"]["text"] = "已完成编译，接下来开始跑单测。"
        out4 = _enrich_step_text_timestamps(snap4, now_mono=162.0, now_iso="2026-12-26T12:01:07Z")
        assert out4["items"][0]["step_text_updated_at"] == "2026-12-26T12:01:05Z"

        # Tool call moves text -> progress_logs (same canonical content) -> ZERO false bump!
        snap5 = json.loads(json.dumps(snap4))
        snap5["items"][0]["worker"]["streaming_message"]["progress_logs"] = ["已完成编译，接下来开始跑单测。"]
        snap5["items"][0]["worker"]["streaming_message"]["text"] = ""
        snap5["items"][0]["worker"]["streaming_message"]["tools"].append({"id": "t3", "title": "pytest"})
        out5 = _enrich_step_text_timestamps(snap5, now_mono=190.0, now_iso="2026-12-26T12:01:35Z")
        assert out5["items"][0]["step_text_updated_at"] == "2026-12-26T12:01:05Z"

        # Next genuine step narration arrives -> bumps immediately!
        snap6 = json.loads(json.dumps(snap5))
        snap6["items"][0]["worker"]["streaming_message"]["text"] = "单测全绿，开始收尾。"
        out6 = _enrich_step_text_timestamps(snap6, now_mono=195.0, now_iso="2026-12-26T12:01:40Z")
        assert out6["items"][0]["step_text_updated_at"] == "2026-12-26T12:01:40Z"

        # Session completes -> tracker cleans up and falls back to last_active_at
        snap7 = json.loads(json.dumps(snap6))
        snap7["items"][0]["state"] = "waiting_input"
        snap7["items"][0]["worker"]["status"] = "idle"
        snap7["items"][0]["worker"]["last_active_at"] = "2026-12-26T12:02:00Z"
        snap7["items"][0]["worker"]["streaming_message"] = None
        out7 = _enrich_step_text_timestamps(snap7, now_mono=215.0, now_iso="2026-12-26T12:02:00Z")
        assert out7["items"][0]["step_text_updated_at"] == "2026-12-26T12:02:00Z"
        assert "w-silent" not in _step_text_tracker
    finally:
        _step_text_tracker.clear()
