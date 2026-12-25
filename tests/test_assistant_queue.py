import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from zhongling.assistant_session import AssistantSessionManager


class AssistantQueueTests(unittest.TestCase):
    def test_send_while_busy_queues_and_drains_sequentially(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = AssistantSessionManager(
                daemon_url_fn=lambda: "http://127.0.0.1:3722",
                state_file=Path(tmp) / "asst_state.json",
            )
            gate1 = threading.Event()
            started1 = threading.Event()
            done_all = threading.Event()
            executed: list[str] = []

            def fake_run_turn(self_mgr, clean_msg, attachments, model, voice_mode=False):
                try:
                    executed.append(clean_msg)
                    if clean_msg == "first":
                        started1.set()
                        gate1.wait(timeout=5.0)
                    with self_mgr._lock:
                        self_mgr._messages.append(
                            {
                                "id": f"a-{len(executed)}",
                                "role": "assistant",
                                "content": f"reply:{clean_msg}",
                                "created_at": "2026-12-25T00:00:00Z",
                            }
                        )
                        self_mgr._streaming_message = None
                        self_mgr._running = False
                        self_mgr._status_detail = ""
                        if clean_msg == "third":
                            done_all.set()
                finally:
                    self_mgr._maybe_start_next_queued()

            with mock.patch.object(AssistantSessionManager, "_run_turn", fake_run_turn):
                r1 = mgr.send_message("first")
                self.assertFalse(r1["queued"])
                self.assertEqual(r1["queue_count"], 0)
                self.assertTrue(started1.wait(timeout=2.0))

                # Second and third messages arrive while first is running -> queued without error!
                r2 = mgr.send_message("second")
                self.assertTrue(r2["queued"])
                self.assertEqual(r2["queue_pos"], 1)
                self.assertEqual(r2["queue_count"], 1)

                r3 = mgr.send_message("third")
                self.assertTrue(r3["queued"])
                self.assertEqual(r3["queue_pos"], 2)
                self.assertEqual(r3["queue_count"], 2)

                # Remove middle queued item and verify remaining queue drains cleanly
                q_mid = r2["queued_id"]
                r_rem = mgr.remove_queued_message(q_mid)
                self.assertTrue(r_rem["removed"])
                self.assertEqual(r_rem["queue_count"], 1)
                self.assertEqual(r_rem["queued_messages"][0]["content"], "third")

                # Release first turn -> "third" should auto-run next
                gate1.set()
                self.assertTrue(done_all.wait(timeout=3.0))
                time.sleep(0.05)

                self.assertEqual(executed, ["first", "third"])
                st = mgr.get_state()
                self.assertFalse(st["running"])
                self.assertEqual(st["queue_count"], 0)
                contents = [m["content"] for m in st["messages"]]
                self.assertEqual(contents, ["first", "reply:first", "third", "reply:third"])

            mgr.shutdown()


if __name__ == "__main__":
    unittest.main()
