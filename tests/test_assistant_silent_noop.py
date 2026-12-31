import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from zhongling.assistant_session import (
    AssistantSessionManager,
    SILENT_NOOP_MARKER,
    is_silent_noop_reply,
)


class AssistantSilentNoopTests(unittest.TestCase):
    def _wait_idle(self, mgr: AssistantSessionManager, timeout: float = 4.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            st = mgr.get_state(include_messages=False)
            if not st["running"] and st["queue_count"] == 0:
                return
            time.sleep(0.02)
        self.fail("AssistantSessionManager did not become idle in time")

    def test_idle_suppress_and_non_noop_quiet_trigger_retained(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "asst_state.json"
            events: list[dict] = []
            mgr = AssistantSessionManager(
                daemon_url_fn=lambda: "http://127.0.0.1:3722",
                state_file=state_file,
                on_state_changed=events.append,
            )
            try:
                self.assertFalse(mgr.suppress_active_turn_messages())
                self.assertTrue(is_silent_noop_reply(SILENT_NOOP_MARKER))
                self.assertTrue(is_silent_noop_reply("  [silent_noop] 凌晨继续歇着"))
                self.assertFalse(is_silent_noop_reply("我刚去逛了一圈，发现有意思的东西"))

                def fake_rpc_call(method, params, timeout=None):
                    with mgr._lock:
                        if mgr._streaming_message is not None:
                            mgr._streaming_message["content"] = "刚去翻了篇论文，很有意思。"
                    return {"stopReason": "end_turn"}

                with (
                    mock.patch.object(mgr, "get_effective_engine", return_value="agy"),
                    mock.patch.object(mgr, "_ensure_session_ready", return_value="sid-1"),
                    mock.patch.object(mgr, "_apply_model_if_needed"),
                    mock.patch.object(mgr, "_rpc_call", side_effect=fake_rpc_call),
                ):
                    mgr.send_message(
                        message="自主探索提示词",
                        display_content="🌙 [自留地 Updater · 第 1 次唤醒]",
                        quiet_trigger=True,
                    )
                    self._wait_idle(mgr)

                st = mgr.get_state()
                contents = [m["content"] for m in st["messages"]]
                self.assertEqual(
                    contents,
                    ["🌙 [自留地 Updater · 第 1 次唤醒]", "刚去翻了篇论文，很有意思。"],
                )
                self.assertEqual(events, [])
            finally:
                mgr.shutdown()

    def test_suppress_active_turn_preserves_prior_and_queued_messages_and_slim_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "asst_state.json"
            events: list[dict] = []
            mgr = AssistantSessionManager(
                daemon_url_fn=lambda: "http://127.0.0.1:3722",
                state_file=state_file,
                on_state_changed=events.append,
            )
            try:
                # Seed a real prior conversation pair
                with mgr._lock:
                    mgr._messages = [
                        {
                            "id": "u-prior",
                            "role": "user",
                            "content": "晚安，明天见",
                            "created_at": "2026-12-30T15:00:00Z",
                        },
                        {
                            "id": "a-prior",
                            "role": "assistant",
                            "content": "晚安，好梦",
                            "created_at": "2026-12-30T15:00:05Z",
                        },
                    ]
                    mgr._save_disk_locked()

                wake_entered = threading.Event()
                allow_wake_finish = threading.Event()
                call_num = {"n": 0}

                def fake_rpc_call(method, params, timeout=None):
                    call_num["n"] += 1
                    if call_num["n"] == 1:
                        wake_entered.set()
                        allow_wake_finish.wait(timeout=5.0)
                        with mgr._lock:
                            if mgr._streaming_message is not None:
                                mgr._streaming_message["tools"] = [
                                    {"id": "tc1", "title": "plugin-call assistant-life POST /tick-log", "status": "completed"}
                                ]
                                mgr._streaming_message["content"] = "凌晨两点继续歇着"
                        return {"stopReason": "end_turn"}
                    with mgr._lock:
                        if mgr._streaming_message is not None:
                            mgr._streaming_message["content"] = "都在正常运行，一切平稳。"
                    return {"stopReason": "end_turn"}

                with (
                    mock.patch.object(mgr, "get_effective_engine", return_value="agy"),
                    mock.patch.object(mgr, "_ensure_session_ready", return_value="sid-2"),
                    mock.patch.object(mgr, "_apply_model_if_needed"),
                    mock.patch.object(mgr, "_rpc_call", side_effect=fake_rpc_call),
                ):
                    r_wake = mgr.send_message(
                        message="自主唤醒详细提示词",
                        display_content="🌙 [自留地 Updater · 第 2 次唤醒]",
                        quiet_trigger=True,
                    )
                    self.assertFalse(r_wake["queued"])
                    self.assertTrue(wake_entered.wait(timeout=3.0))

                    # User sends a real message while the quiet wake is running -> gets queued
                    r_real = mgr.send_message("早上好，帮我看看后台状态")
                    self.assertTrue(r_real["queued"])

                    # Plugin records outcome="noop" and suppresses the active wake turn
                    self.assertTrue(mgr.suppress_active_turn_messages())

                    allow_wake_finish.set()
                    self._wait_idle(mgr)

                # Verify in-memory state: NOOP pair withdrawn, prior & queued real turns intact
                st = mgr.get_state()
                contents = [m["content"] for m in st["messages"]]
                self.assertEqual(
                    contents,
                    [
                        "晚安，明天见",
                        "晚安，好梦",
                        "早上好，帮我看看后台状态",
                        "都在正常运行，一切平稳。",
                    ],
                )
                self.assertTrue(any(ev.get("reason") == "silent_noop" for ev in events))

                # Verify persisted disk state has zero trace of the withdrawn NOOP pair
                disk = json.loads(state_file.read_text(encoding="utf-8"))
                disk_contents = [m["content"] for m in disk.get("messages", [])]
                self.assertEqual(disk_contents, contents)

                # Verify slim_context replay transcript does not contain the withdrawn NOOP wake
                slim_res = mgr.slim_context()
                self.assertTrue(slim_res["ok"])
                with mgr._lock:
                    replay = mgr._slim_replay_transcript
                self.assertIn("晚安，明天见", replay)
                self.assertIn("早上好，帮我看看后台状态", replay)
                self.assertNotIn("自留地 Updater", replay)
                self.assertNotIn("凌晨两点继续歇着", replay)
            finally:
                mgr.shutdown()

    def test_silent_noop_marker_auto_withdraws_across_engines_and_replay_filter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "asst_state.json"
            events: list[dict] = []
            mgr = AssistantSessionManager(
                daemon_url_fn=lambda: "http://127.0.0.1:3722",
                state_file=state_file,
                on_state_changed=events.append,
            )
            try:
                # 1) agy path: exact [SILENT_NOOP] marker
                def fake_agy_rpc(method, params, timeout=None):
                    with mgr._lock:
                        if mgr._streaming_message is not None:
                            mgr._streaming_message["content"] = "[SILENT_NOOP]"
                    return {"stopReason": "end_turn"}

                with (
                    mock.patch.object(mgr, "get_effective_engine", return_value="agy"),
                    mock.patch.object(mgr, "_ensure_session_ready", return_value="sid-agy"),
                    mock.patch.object(mgr, "_apply_model_if_needed"),
                    mock.patch.object(mgr, "_rpc_call", side_effect=fake_agy_rpc),
                ):
                    mgr.send_message("定时唤醒 agy", display_content="🌙 [自留地 · agy]")
                    self._wait_idle(mgr)
                self.assertEqual(mgr.get_state()["messages"], [])

                # 2) codex path: [SILENT_NOOP] prefix marker
                fake_codex = mock.MagicMock()
                fake_codex.ensure_thread.return_value = ("tid-codex", False)
                fake_codex.run_turn.return_value = ("[SILENT_NOOP] 没什么想折腾的", "completed")
                with (
                    mock.patch.object(mgr, "get_effective_engine", return_value="codex"),
                    mock.patch.object(mgr, "_get_codex_client", return_value=fake_codex),
                    mock.patch.object(mgr, "_register_internal_id"),
                ):
                    mgr.send_message("定时唤醒 codex", display_content="🌙 [自留地 · codex]", quiet_trigger=True)
                    self._wait_idle(mgr)
                self.assertEqual(mgr.get_state()["messages"], [])

                # 3) opencode path: suppress_active_turn_messages() during turn
                fake_oc = mock.MagicMock()
                fake_oc.ensure_session.return_value = ("sid-oc", False)

                def fake_oc_run_turn(*args, **kwargs):
                    self.assertTrue(mgr.suppress_active_turn_messages())
                    return ("继续打盹", "end_turn")

                fake_oc.run_turn.side_effect = fake_oc_run_turn
                with (
                    mock.patch.object(mgr, "get_effective_engine", return_value="opencode"),
                    mock.patch.object(mgr, "_get_opencode_client", return_value=fake_oc),
                    mock.patch.object(mgr, "_register_internal_id"),
                ):
                    mgr.send_message("定时唤醒 oc", display_content="🌙 [自留地 · oc]", quiet_trigger=True)
                    self._wait_idle(mgr)
                self.assertEqual(mgr.get_state()["messages"], [])
                self.assertEqual(len(events), 3)

                # 4) Defense-in-depth: replay formatter skips any stray [SILENT_NOOP] line
                replay = AssistantSessionManager._format_messages_for_slim_replay(
                    [
                        {"role": "user", "content": "真实聊天"},
                        {"role": "assistant", "content": "[SILENT_NOOP] 跳过我"},
                        {"role": "assistant", "content": "真实回复"},
                    ]
                )
                self.assertIn("真实聊天", replay)
                self.assertIn("真实回复", replay)
                self.assertNotIn("SILENT_NOOP", replay)
            finally:
                mgr.shutdown()


if __name__ == "__main__":
    unittest.main()
