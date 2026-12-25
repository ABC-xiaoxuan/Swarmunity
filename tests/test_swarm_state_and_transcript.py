"""Unit & regression tests for agy transcript parsing, transient EOF recovery, and worker state sync."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from zhongling import swarm
from zhongling.models import ChatMessage, ManagedRecord


def _write_transcript(brain_dir: Path, session_id: str, entries: list[dict]) -> Path:
    tf = brain_dir / session_id / ".system_generated" / "logs" / "transcript.jsonl"
    tf.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(e, ensure_ascii=False) for e in entries]
    tf.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return tf


class _DummyStore:
    def __init__(self, records: list[ManagedRecord] | None = None) -> None:
        self._records = {r.work_id: r for r in (records or [])}
        self.journal: list[str] = []

    def list_managed(self) -> list[ManagedRecord]:
        return list(self._records.values())

    def get(self, work_id: str) -> ManagedRecord | None:
        return self._records.get(work_id)

    def patch_record(self, work_id: str, patch: dict) -> None:
        rec = self._records.get(work_id)
        if rec:
            for k, v in patch.items():
                if hasattr(rec, k):
                    setattr(rec, k, v)

    def log_journal(self, msg: str) -> None:
        self.journal.append(msg)

    def revert_ready_ideas_to_draft(self, work_id: str) -> None:
        pass


class TranscriptParsingTests(unittest.TestCase):
    def test_mid_turn_transient_eof_cleared_on_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            brain = Path(tmp)
            sid = "sess-eof-recover"
            _write_transcript(
                brain,
                sid,
                [
                    {"step_index": 1, "type": "USER_INPUT", "content": "<USER_REQUEST>run sweep</USER_REQUEST>", "created_at": "2026-12-18T16:50:00Z"},
                    {"step_index": 2, "type": "PLANNER_RESPONSE", "status": "DONE", "tool_calls": [{"name": "run_command", "args": {"CommandLine": "cmake --build"}}], "created_at": "2026-12-18T16:51:00Z"},
                    {"step_index": 3, "type": "ERROR_MESSAGE", "status": "DONE", "error": 'API error (attempt 1): request failed: Post "https://daily-cloudcode-pa.googleapis.com/v1internal:streamGenerateContent?alt=sse": EOF', "created_at": "2026-12-18T16:52:00Z"},
                    {"step_index": 4, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "Build finished cleanly. Launching sweep.", "created_at": "2026-12-18T16:52:10Z"},
                ],
            )
            with mock.patch.object(swarm, "AGY_BRAIN_DIR", brain):
                msgs = swarm.load_messages_from_transcript(sid)
            self.assertEqual([m.role for m in msgs], ["user", "assistant"])
            self.assertIn("Build finished cleanly", msgs[-1].text)
            self.assertEqual(len(msgs[-1].tools), 1)

    def test_generic_tool_and_summary_errors_never_surface_as_chat_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            brain = Path(tmp)
            sid = "sess-generic-err"
            _write_transcript(
                brain,
                sid,
                [
                    {"step_index": 1, "type": "USER_INPUT", "content": "调研 CAD 内核", "created_at": "2026-12-18T03:59:00Z"},
                    {"step_index": 2, "type": "GENERIC", "status": "ERROR", "error": "no summary returned from GenerateContent", "created_at": "2026-12-18T03:59:56Z"},
                    {"step_index": 3, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "已核查完成，结论如下。", "created_at": "2026-12-18T04:46:24Z"},
                    {"step_index": 4, "type": "GENERIC", "status": "ERROR", "error": "no summary returned from GenerateContent", "created_at": "2026-12-18T04:46:25Z"},
                    {"step_index": 5, "type": "GENERIC", "status": "ERROR", "error": "no edits were applied; fix these", "created_at": "2026-12-18T04:46:26Z"},
                ],
            )
            with mock.patch.object(swarm, "AGY_BRAIN_DIR", brain):
                msgs = swarm.load_messages_from_transcript(sid)
            self.assertEqual([m.role for m in msgs], ["user", "assistant"])
            self.assertEqual(msgs[-1].text, "已核查完成，结论如下。")

    def test_nonfatal_summary_error_message_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            brain = Path(tmp)
            sid = "sess-summary-errmessage"
            _write_transcript(
                brain,
                sid,
                [
                    {"step_index": 1, "type": "USER_INPUT", "content": "hi", "created_at": "2026-12-18T04:00:00Z"},
                    {"step_index": 2, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "正常回复内容", "created_at": "2026-12-18T04:00:05Z"},
                    {"step_index": 3, "type": "ERROR_MESSAGE", "status": "DONE", "error": "no summary returned from GenerateContent", "created_at": "2026-12-18T04:00:06Z"},
                ],
            )
            with mock.patch.object(swarm, "AGY_BRAIN_DIR", brain):
                msgs = swarm.load_messages_from_transcript(sid)
            self.assertEqual([m.role for m in msgs], ["user", "assistant"])
            self.assertEqual(msgs[-1].text, "正常回复内容")

    def test_planner_stream_error_recovered_by_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            brain = Path(tmp)
            sid = "sess-planner-err"
            _write_transcript(
                brain,
                sid,
                [
                    {"step_index": 1, "type": "USER_INPUT", "content": "test", "created_at": "2026-12-18T05:00:00Z"},
                    {"step_index": 2, "type": "PLANNER_RESPONSE", "status": "ERROR", "error": "stream reading error: unexpected EOF", "created_at": "2026-12-18T05:00:05Z"},
                    {"step_index": 3, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "重试后恢复成功", "created_at": "2026-12-18T05:00:10Z"},
                ],
            )
            with mock.patch.object(swarm, "AGY_BRAIN_DIR", brain):
                msgs = swarm.load_messages_from_transcript(sid)
            self.assertEqual([m.role for m in msgs], ["user", "assistant"])
            self.assertEqual(msgs[-1].text, "重试后恢复成功")

    def test_unrecovered_fatal_error_preserved_in_chronological_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            brain = Path(tmp)
            sid = "sess-fatal"
            _write_transcript(
                brain,
                sid,
                [
                    {"step_index": 1, "type": "USER_INPUT", "content": "first", "created_at": "2026-12-18T05:00:00Z"},
                    {"step_index": 2, "type": "ERROR_MESSAGE", "status": "DONE", "error": "API error (attempt 1): EOF", "created_at": "2026-12-18T05:00:01Z"},
                    {"step_index": 3, "type": "ERROR_MESSAGE", "status": "DONE", "error": "API error (attempt 2): quota exceeded", "created_at": "2026-12-18T05:00:05Z"},
                    {"step_index": 4, "type": "USER_INPUT", "content": "second", "created_at": "2026-12-18T05:01:00Z"},
                    {"step_index": 5, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "ok now", "created_at": "2026-12-18T05:01:05Z"},
                ],
            )
            with mock.patch.object(swarm, "AGY_BRAIN_DIR", brain):
                msgs = swarm.load_messages_from_transcript(sid)
            self.assertEqual([m.role for m in msgs], ["user", "error", "user", "assistant"])
            self.assertIn("quota exceeded", msgs[1].text)
            self.assertEqual(msgs[-1].text, "ok now")


class SwarmRuntimeRecoveryTests(unittest.TestCase):
    def _make_manager(self, brain: Path, sid: str = "sess-1") -> tuple[swarm.SwarmManager, _DummyStore]:
        rec = ManagedRecord(work_id=sid, source_type="agy", title="Test", cwd=str(brain))
        store = _DummyStore([rec])
        with mock.patch.object(swarm, "AGY_BRAIN_DIR", brain):
            mgr = swarm.SwarmManager(store)
        return mgr, store

    def test_warm_worker_transient_eof_auto_reconnects_and_recovers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            brain = Path(tmp)
            sid = "sess-warm-eof"
            mgr, _ = self._make_manager(brain, sid)
            w = mgr._workers[sid]
            w.connected = True
            w.status = "running"
            w.turn_count = 5
            w.streaming_message = ChatMessage(id="a1", role="assistant", text="", streaming=True)

            calls = {"prompt": 0, "reconnect": 0}

            def fake_rpc(method: str, params: dict, timeout=None):
                if method == "session/prompt":
                    calls["prompt"] += 1
                    if calls["prompt"] == 1:
                        raise RuntimeError(
                            'API error (attempt 1): request failed: Post "https://daily-cloudcode-pa.googleapis.com/v1internal:streamGenerateContent?alt=sse": EOF'
                        )
                    w.streaming_message.text = "重试成功结果"
                    return {"stopReason": "end_turn"}
                return {}

            def fake_ensure(session_id: str, force_reconnect: bool = False):
                calls["reconnect"] += 1
                w.connected = True
                return w

            with (
                mock.patch.object(swarm, "AGY_BRAIN_DIR", brain),
                mock.patch.object(mgr, "is_alive", return_value=True),
                mock.patch.object(mgr, "_rpc_call", side_effect=fake_rpc),
                mock.patch.object(mgr, "_ensure_worker_connected", side_effect=fake_ensure),
                mock.patch.object(swarm.time, "sleep", return_value=None),
            ):
                mgr._run_prompt_turn(sid, [{"type": "text", "text": "go"}], None, None)

            self.assertEqual(calls["prompt"], 2)
            self.assertEqual(calls["reconnect"], 1)
            self.assertTrue(w.connected)
            self.assertEqual(w.status, "idle")
            self.assertIsNone(w.last_error)
            self.assertEqual(w.turn_count, 6)
            self.assertFalse(w._in_prompt_turn)
            _, last_a, _ = mgr.get_last_previews(sid)
            self.assertEqual(last_a, "重试成功结果")

    def test_warm_worker_session_not_found_auto_reconnects_and_recovers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            brain = Path(tmp)
            sid = "sess-warm-snf"
            mgr, _ = self._make_manager(brain, sid)
            w = mgr._workers[sid]
            w.connected = True
            w.status = "running"
            w.turn_count = 3
            w.streaming_message = ChatMessage(id="a1", role="assistant", text="", streaming=True)

            calls = {"prompt": 0, "reconnect": 0}

            def fake_rpc(method: str, params: dict, timeout=None):
                if method == "session/prompt":
                    calls["prompt"] += 1
                    if calls["prompt"] == 1:
                        raise RuntimeError(f"Session not found: {sid}")
                    w.streaming_message.text = "已重新接上会话"
                    return {"stopReason": "end_turn"}
                return {}

            def fake_ensure(session_id: str, force_reconnect: bool = False):
                calls["reconnect"] += 1
                w.connected = True
                return w

            with (
                mock.patch.object(swarm, "AGY_BRAIN_DIR", brain),
                mock.patch.object(mgr, "is_alive", return_value=True),
                mock.patch.object(mgr, "_rpc_call", side_effect=fake_rpc),
                mock.patch.object(mgr, "_ensure_worker_connected", side_effect=fake_ensure),
                mock.patch.object(swarm.time, "sleep", return_value=None),
            ):
                mgr._run_prompt_turn(sid, [{"type": "text", "text": "continue"}], None, None)

            self.assertEqual(calls["prompt"], 2)
            self.assertEqual(calls["reconnect"], 1)
            self.assertTrue(w.connected)
            self.assertEqual(w.status, "idle")
            self.assertIsNone(w.last_error)

    def test_live_session_update_recovers_stale_hibernated_and_error_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            brain = Path(tmp)
            sid = "sess-live-sync"
            mgr, _ = self._make_manager(brain, sid)
            w = mgr._workers[sid]

            # Case 1: worker mistakenly marked hibernated while ACP is alive and running a turn
            w.connected = False
            w.status = "hibernated"
            w._in_prompt_turn = True
            with mock.patch.object(mgr, "is_alive", return_value=True):
                mgr._handle_session_update(
                    {
                        "sessionId": sid,
                        "update": {"sessionUpdate": "agent_message_chunk", "content": {"text": "恢复输出"}},
                    }
                )
            self.assertTrue(w.connected)
            self.assertEqual(w.status, "running")
            self.assertIsNone(w.last_error)

            # Case 2: worker was in error outside prompt turn, then live tool_call arrives
            w.status = "error"
            w.last_error = "transient EOF"
            w._in_prompt_turn = False
            with mock.patch.object(mgr, "is_alive", return_value=True):
                mgr._handle_session_update(
                    {
                        "sessionId": sid,
                        "update": {"sessionUpdate": "tool_call", "toolCallId": "tc1", "title": "read_file"},
                    }
                )
            self.assertTrue(w.connected)
            self.assertEqual(w.status, "idle")
            self.assertIsNone(w.last_error)

    def test_mid_turn_eof_after_partial_output_keeps_connected_true_when_acp_alive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            brain = Path(tmp)
            sid = "sess-partial-eof"
            mgr, _ = self._make_manager(brain, sid)
            w = mgr._workers[sid]
            w.connected = True
            w.status = "running"
            w.turn_count = 2
            w.streaming_message = ChatMessage(id="a1", role="assistant", text="已经输出了一半", streaming=True)

            with (
                mock.patch.object(swarm, "AGY_BRAIN_DIR", brain),
                mock.patch.object(mgr, "is_alive", return_value=True),
                mock.patch.object(mgr, "_rpc_call", side_effect=RuntimeError("API error (attempt 1): EOF")),
            ):
                mgr._run_prompt_turn(sid, [{"type": "text", "text": "go"}], None, None)

            # ACP process is still alive: must NOT falsely drop connected=False (which becomes hibernated!)
            self.assertTrue(w.connected)
            self.assertEqual(w.status, "error")

    def test_wake_worker_already_connected_recovers_without_hibernating(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            brain = Path(tmp)
            sid = "sess-wake-idempotent"
            mgr, _ = self._make_manager(brain, sid)
            w = mgr._workers[sid]
            w.connected = True
            w.status = "error"
            w.last_error = "old error"

            with (
                mock.patch.object(mgr, "is_alive", return_value=True),
                mock.patch.object(mgr, "_ensure_worker_connected", side_effect=AssertionError("should not reconnect")),
            ):
                st = mgr.wake_worker(sid)

            self.assertTrue(st.connected)
            self.assertEqual(st.status, "idle")
            self.assertIsNone(st.last_error)

    def test_disconnected_worker_auto_syncs_transcript_on_disk_growth(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            brain = Path(tmp)
            sid = "sess-disk-sync"
            _write_transcript(
                brain,
                sid,
                [
                    {"step_index": 1, "type": "USER_INPUT", "content": "q1", "created_at": "2026-12-18T10:00:00Z"},
                    {"step_index": 2, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "a1", "created_at": "2026-12-18T10:00:05Z"},
                ],
            )
            mgr, _ = self._make_manager(brain, sid)
            with mock.patch.object(swarm, "AGY_BRAIN_DIR", brain):
                _, prev1, _ = mgr.get_last_previews(sid)
                self.assertEqual(prev1, "a1")

                # Transcript grows on disk with transient EOF + recovery
                time.sleep(0.02)
                _write_transcript(
                    brain,
                    sid,
                    [
                        {"step_index": 1, "type": "USER_INPUT", "content": "q1", "created_at": "2026-12-18T10:00:00Z"},
                        {"step_index": 2, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "a1", "created_at": "2026-12-18T10:00:05Z"},
                        {"step_index": 3, "type": "ERROR_MESSAGE", "status": "DONE", "error": "API error (attempt 1): EOF", "created_at": "2026-12-18T10:01:00Z"},
                        {"step_index": 4, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "a2 recovered", "created_at": "2026-12-18T10:01:10Z"},
                    ],
                )
                _, prev2, _ = mgr.get_last_previews(sid)
                self.assertIn("a2 recovered", prev2)
                self.assertNotIn("API error", prev2)

    def test_worker_processes_spawn_with_neutral_cwd_outside_repo(self) -> None:
        from zhongling import codex_backend
        from zhongling.config import BASE_DIR, get_neutral_worker_cwd

        neutral = get_neutral_worker_cwd().resolve()
        base = BASE_DIR.resolve()
        self.assertTrue(neutral.is_dir())
        self.assertNotEqual(neutral, base)
        self.assertNotIn(base, neutral.parents)

        # Verify agy ACP and codex app-server both pass neutral cwd to Popen
        fake_proc = mock.MagicMock()
        fake_proc.poll.return_value = None
        fake_proc.stdout = iter([])
        fake_proc.stderr = iter([])

        store = _DummyStore([])
        with mock.patch.object(swarm, "AGY_BRAIN_DIR", neutral):
            agy_mgr = swarm.SwarmManager(store)
        with (
            mock.patch.object(swarm, "_find_agy_exe", return_value="agy"),
            mock.patch.object(swarm.subprocess, "Popen", return_value=fake_proc) as mock_agy_popen,
        ):
            agy_mgr._start_process_locked()
            self.assertEqual(mock_agy_popen.call_args.kwargs.get("cwd"), str(get_neutral_worker_cwd()))

        codex_mgr = codex_backend.CodexSwarmBackend(store)
        with (
            mock.patch.object(codex_backend, "resolve_codex_runtime", return_value=("codex", [], {})),
            mock.patch.object(codex_backend.subprocess, "Popen", return_value=fake_proc) as mock_codex_popen,
        ):
            codex_mgr._start_process_locked()
            self.assertEqual(mock_codex_popen.call_args.kwargs.get("cwd"), str(get_neutral_worker_cwd()))

    def test_late_thought_or_chunk_after_cancel_never_leaves_zombie_streaming_message(self) -> None:
        from zhongling import codex_backend

        with tempfile.TemporaryDirectory() as tmp:
            brain = Path(tmp)
            sid = "sess-cancel-late-chunk"
            mgr, _ = self._make_manager(brain, sid)
            w = mgr._workers[sid]
            w.connected = True
            w.status = "running"
            w._in_prompt_turn = True
            w.streaming_message = ChatMessage(id="s1", role="assistant", text="", thinking="thinking...", streaming=True)

            # Simulate cancelled turn completion
            with (
                mock.patch.object(swarm, "AGY_BRAIN_DIR", brain),
                mock.patch.object(mgr, "is_alive", return_value=True),
                mock.patch.object(mgr, "_rpc_call", return_value={"stopReason": "cancelled"}),
            ):
                mgr._run_prompt_turn(sid, [{"type": "text", "text": "hi"}], "auto", None)

            self.assertEqual(w.status, "idle")
            self.assertFalse(w._in_prompt_turn)
            self.assertIsNone(w.streaming_message)
            self.assertEqual(w.status_detail, "已打断，等你下一步输入")

            # Late trailing chunks after cancel must NOT spawn a zombie streaming_message or "正在思考中…"
            with mock.patch.object(mgr, "is_alive", return_value=True):
                mgr._handle_session_update(
                    {"sessionId": sid, "update": {"sessionUpdate": "agent_thought_chunk", "content": {"text": "late thought"}}}
                )
                mgr._handle_session_update(
                    {"sessionId": sid, "update": {"sessionUpdate": "agent_message_chunk", "content": {"text": "late text"}}}
                )
                mgr._handle_session_update(
                    {"sessionId": sid, "update": {"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "late tool"}}
                )
            self.assertIsNone(w.streaming_message)
            self.assertEqual(w.status, "idle")
            self.assertEqual(w.status_detail, "已打断，等你下一步输入")

        # Same check for Codex after turn/completed (interrupted)
        store = _DummyStore([])
        codex_mgr = codex_backend.CodexSwarmBackend(store)
        rec = ManagedRecord(
            work_id="cx-cancel-1",
            source_type="codex",
            cwd=".",
            title="Codex cancel",
            project="",
            created_at="2026-01-01T00:00:00Z",
        )
        cw = codex_backend._CodexWorkerRuntime("cx-cancel-1", ".", rec)
        cw.connected = True
        cw.status = "running"
        cw.active_turn_id = "turn-1"
        cw.streaming_message = ChatMessage(id="a1", role="assistant", text="", streaming=True)
        codex_mgr._workers["cx-cancel-1"] = cw

        codex_mgr._handle_notification(
            "turn/completed",
            {"threadId": "cx-cancel-1", "turn": {"id": "turn-1", "status": "interrupted"}},
        )
        self.assertEqual(cw.status, "idle")
        self.assertIsNone(cw.active_turn_id)
        self.assertIsNone(cw.streaming_message)

        codex_mgr._handle_notification(
            "item/reasoning/summaryTextDelta",
            {"threadId": "cx-cancel-1", "turnId": "turn-1", "delta": "late reasoning"},
        )
        codex_mgr._handle_notification(
            "item/agentMessage/delta",
            {"threadId": "cx-cancel-1", "turnId": "turn-1", "delta": "late delta"},
        )
        self.assertIsNone(cw.streaming_message)
        self.assertEqual(cw.status, "idle")
        self.assertEqual(cw.status_detail, "已打断，等你下一步输入")


if __name__ == "__main__":
    unittest.main()
