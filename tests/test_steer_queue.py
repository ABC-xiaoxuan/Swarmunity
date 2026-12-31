import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from zhongling.assistant_session import AssistantSessionManager
from zhongling.codex_backend import CodexSwarmBackend, _CodexWorkerRuntime
from zhongling.models import ChatMessage
from zhongling import store as store_mod
from zhongling.store import ManagedStore
from zhongling.swarm import SwarmManager, _WorkerRuntime


class SteerQueueTests(unittest.TestCase):
    def _make_store(self, tmp: str):
        base = Path(tmp)
        patcher = mock.patch.multiple(
            store_mod,
            MANAGED_DIR=base / "managed",
            STATE_PATH=base / "state.json",
            JOURNAL_PATH=base / "journal.log",
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        return ManagedStore()

    def test_codex_worker_steer_uses_native_turn_steer_and_keeps_other_queued_ideas(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._make_store(tmp)
            rec = store.register_managed("cx-1", cwd=tmp, source_type="codex", title="CodexTask")
            _, idea1 = store.add_idea(rec.work_id, "插话：先别跑全量，只跑单测", status="ready")
            _, idea2 = store.add_idea(rec.work_id, "后续：跑完顺手看下 diff", status="ready")

            backend = CodexSwarmBackend(store)
            w = _CodexWorkerRuntime("cx-1", tmp, store.get("cx-1"))
            w.connected = True
            w.status = "running"
            w.active_turn_id = "turn-42"
            w.streaming_message = ChatMessage(
                id="a-partial",
                role="assistant",
                text="正在准备执行全量回归…",
                streaming=True,
            )
            backend._workers["cx-1"] = w

            rpc_calls: list[tuple[str, dict]] = []

            def fake_rpc(method, params, timeout=None):
                rpc_calls.append((method, params))
                return {"turnId": "turn-42"}

            with (
                mock.patch.object(backend, "is_alive", return_value=True),
                mock.patch.object(backend, "_rpc_call", side_effect=fake_rpc),
            ):
                st, mode = backend.steer_prompt("cx-1", idea1.text, idea_id=idea1.id)

            self.assertEqual(mode, "steered")
            self.assertEqual(st.status, "running")
            self.assertEqual(len(rpc_calls), 1)
            self.assertEqual(rpc_calls[0][0], "turn/steer")
            self.assertEqual(rpc_calls[0][1]["threadId"], "cx-1")
            self.assertEqual(rpc_calls[0][1]["expectedTurnId"], "turn-42")
            self.assertEqual(rpc_calls[0][1]["input"][0]["text"], idea1.text)

            # Previous partial assistant text archived + steer user message appended + fresh streaming message opened
            self.assertEqual([m.role for m in w.messages], ["assistant", "user"])
            self.assertIn("全量回归", w.messages[0].text)
            self.assertEqual(w.messages[1].text, idea1.text)
            self.assertIsNotNone(w.streaming_message)
            self.assertEqual(w.streaming_message.text, "")

            # Target idea marked sent; other queued idea stays ready!
            updated_ideas = {i.id: i.status for i in store.get("cx-1").ideas}
            self.assertEqual(updated_ideas[idea1.id], "sent")
            self.assertEqual(updated_ideas[idea2.id], "ready")

            # Fallback to normal send_prompt if worker already became idle
            w.status = "idle"
            w.active_turn_id = None
            with mock.patch.object(backend, "send_prompt", return_value=st) as mock_send:
                _, mode2 = backend.steer_prompt("cx-1", idea2.text, idea_id=idea2.id)
            self.assertEqual(mode2, "sent")
            mock_send.assert_called_once()

    def test_agy_worker_steer_supersedes_turn_generation_and_preserves_remaining_queue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._make_store(tmp)
            rec = store.register_managed("agy-1", cwd=tmp, source_type="agy", title="AgyTask")
            _, steer_idea = store.add_idea(rec.work_id, "插话：改用方案 B", status="ready")
            _, next_idea = store.add_idea(rec.work_id, "最后一步：汇报结果", status="ready")

            mgr = SwarmManager(store)
            w = _WorkerRuntime("agy-1", tmp, store.get("agy-1"))
            w.connected = True
            mgr._workers["agy-1"] = w

            turn1_started = threading.Event()
            turn1_release = threading.Event()
            turn2_release = threading.Event()
            all_done = threading.Event()
            seen_prompts: list[str] = []

            def fake_rpc(method, params, timeout=None, **kwargs):
                if method == "session/prompt":
                    txt = params["prompt"][0]["text"]
                    seen_prompts.append(txt)
                    if txt == "初始任务":
                        turn1_started.set()
                        turn1_release.wait(timeout=5.0)
                        return {"stopReason": "end_turn"}
                    if txt == "插话：改用方案 B":
                        # Mirror real agy ACP behavior: turn 1 returns immediately upon concurrent turn 2
                        turn1_release.set()
                        turn2_release.wait(timeout=5.0)
                        with mgr._lock:
                            if w.streaming_message is not None:
                                w.streaming_message.text = "已切到方案 B 完成。"
                        return {"stopReason": "end_turn"}
                    with mgr._lock:
                        if w.streaming_message is not None:
                            w.streaming_message.text = "全部汇报完毕。"
                    all_done.set()
                    return {"stopReason": "end_turn"}
                return {}

            with (
                mock.patch.object(mgr, "is_alive", return_value=True),
                mock.patch.object(mgr, "_apply_mode_model_if_needed"),
                mock.patch.object(mgr, "_rpc_call", side_effect=fake_rpc),
            ):
                mgr.send_prompt("agy-1", "初始任务")
                self.assertTrue(turn1_started.wait(timeout=3.0))

                # Steer with the queued idea while turn 1 is running
                st, mode = mgr.steer_prompt("agy-1", steer_idea.text, idea_id=steer_idea.id)
                self.assertEqual(mode, "steered")
                self.assertEqual(st.status, "running")

                # Give turn 1 thread a moment to exit early and confirm it does NOT flip worker to idle!
                time.sleep(0.15)
                with mgr._lock:
                    self.assertEqual(w.status, "running")
                    self.assertTrue(w._in_prompt_turn)

                # Release turn 2 -> should finish cleanly and auto-run `next_idea`
                turn2_release.set()
                self.assertTrue(all_done.wait(timeout=4.0))
                time.sleep(0.1)

                self.assertEqual(seen_prompts, ["初始任务", "插话：改用方案 B", "最后一步：汇报结果"])
                with mgr._lock:
                    self.assertEqual(w.status, "idle")
                statuses = {i.id: i.status for i in store.get("agy-1").ideas}
                self.assertEqual(statuses[steer_idea.id], "sent")
                self.assertEqual(statuses[next_idea.id], "sent")

    def test_assistant_steer_queued_message_agy_and_codex(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = AssistantSessionManager(
                daemon_url_fn=lambda: "http://127.0.0.1:3722",
                state_file=Path(tmp) / "asst_state.json",
            )
            try:
                # 1) agy concurrent steer preserves remaining queued message
                t1_started = threading.Event()
                t1_release = threading.Event()
                t2_release = threading.Event()
                t3_done = threading.Event()
                seen: list[str] = []

                def fake_rpc(method, params, timeout=None):
                    txt = params["prompt"][0]["text"]
                    seen.append(txt)
                    if "第一轮任务" in txt:
                        t1_started.set()
                        t1_release.wait(timeout=5.0)
                        return {"stopReason": "end_turn"}
                    if "插话改方向" in txt:
                        t1_release.set()
                        t2_release.wait(timeout=5.0)
                        with mgr._lock:
                            if mgr._streaming_message is not None:
                                mgr._streaming_message["content"] = "收到插话，已按新方向处理。"
                        return {"stopReason": "end_turn"}
                    with mgr._lock:
                        if mgr._streaming_message is not None:
                            mgr._streaming_message["content"] = "顺延消息也处理好了。"
                    t3_done.set()
                    return {"stopReason": "end_turn"}

                with (
                    mock.patch.object(mgr, "get_effective_engine", return_value="agy"),
                    mock.patch.object(mgr, "_is_acp_alive", return_value=True),
                    mock.patch.object(mgr, "_ensure_session_ready", return_value="sid-steer"),
                    mock.patch.object(mgr, "_apply_model_if_needed"),
                    mock.patch.object(mgr, "_rpc_call", side_effect=fake_rpc),
                ):
                    mgr.send_message("第一轮任务")
                    self.assertTrue(t1_started.wait(timeout=3.0))
                    # Wait until _active_turn_sid is set
                    time.sleep(0.05)

                    q1 = mgr.send_message("插话改方向")
                    q2 = mgr.send_message("等会再顺延做这个")
                    self.assertTrue(q1["queued"] and q2["queued"])

                    res = mgr.steer_queued_message(q1["queued_id"])
                    self.assertTrue(res["steered"])
                    self.assertEqual(res["delivery_mode"], "steered")
                    self.assertEqual(res["queue_count"], 1)
                    self.assertEqual(res["queued_messages"][0]["id"], q2["queued_id"])

                    time.sleep(0.15)
                    self.assertTrue(mgr.get_state(include_messages=False)["running"])

                    t2_release.set()
                    self.assertTrue(t3_done.wait(timeout=4.0))
                    time.sleep(0.1)

                self.assertEqual(len(seen), 3)
                st = mgr.get_state()
                self.assertFalse(st["running"])
                self.assertEqual(st["queue_count"], 0)
                contents = [m["content"] for m in st["messages"]]
                self.assertIn("插话改方向", contents)
                self.assertIn("收到插话，已按新方向处理。", contents)
                self.assertIn("顺延消息也处理好了。", contents)

                # 2) Codex native turn/steer path
                fake_cc = mock.MagicMock()
                fake_cc.is_alive.return_value = True
                fake_cc.steer_turn.return_value = True
                with mgr._lock:
                    mgr._running = True
                    mgr._active_turn_engine = "codex"
                    mgr._active_turn_sid = "tid-cx"
                    mgr._codex_client = fake_cc
                    mgr._streaming_message = {
                        "id": "asst-mid",
                        "role": "assistant",
                        "content": "半截输出",
                        "tools": [],
                        "streaming": True,
                    }
                    mgr._queued_messages = [
                        {"id": "q-cx1", "message": "Codex插话", "prompt": "Codex插话", "display_content": "Codex插话", "attachments": []},
                        {"id": "q-cx2", "message": "Codex留队", "prompt": "Codex留队", "display_content": "Codex留队", "attachments": []},
                    ]
                res_cx = mgr.steer_queued_message("q-cx1")
                self.assertEqual(res_cx["delivery_mode"], "steered")
                self.assertEqual(res_cx["queue_count"], 1)
                self.assertEqual(res_cx["queued_messages"][0]["id"], "q-cx2")
                fake_cc.steer_turn.assert_called_once_with("tid-cx", "Codex插话", image_paths=[])
                with mgr._lock:
                    mgr._running = False
                    mgr._streaming_message = None
                    mgr._queued_messages = []
            finally:
                mgr.shutdown()


if __name__ == "__main__":
    unittest.main()
