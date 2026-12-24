from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from zhongling import assistant_session as asst


class VoiceDeferDispatchTests(unittest.TestCase):
    def test_voice_bootstrap_enforces_defer_write_actions_until_hangup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = asst.AssistantSessionManager(
                daemon_url_fn=lambda: "http://127.0.0.1:3722",
                state_file=Path(tmp) / "assistant.json",
            )
            guide, _ = mgr._build_voice_bootstrap_prefix()
            self.assertIn("通话中严禁抢跑派活", guide)
            self.assertIn("挂断整通电话后", guide)
            self.assertIn("只读", guide)

    def test_end_voice_call_runs_unified_post_hangup_dispatch_and_attaches_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = asst.AssistantSessionManager(
                daemon_url_fn=lambda: "http://127.0.0.1:3722",
                state_file=Path(tmp) / "assistant.json",
            )
            mgr.set_engine_config(engine="opencode", opencode_model="openai/gpt-5")
            mgr._opencode_voice_session_id = "oc-voice-1"
            mgr._voice_call_turns = [
                {"user": "第一段：准备写周报", "assistant": "记下了，继续说", "tools": [], "created_at": "2026-12-24T00:00:00Z"},
                {"user": "第二段：重点写渲染器、Agent和RadClamp", "assistant": "明白，挂完电话我统一安排", "tools": [], "created_at": "2026-12-24T00:00:10Z"},
            ]

            seen_prompts: list[str] = []
            fake_oc = mock.MagicMock()

            def fake_run_turn(sid, blocks, model=None, on_tool_update=None, **kwargs):
                seen_prompts.append(blocks[0]["text"])
                if on_tool_update:
                    on_tool_update("tc1", "python -m zhongling.ctl create --title 写周报", "completed")
                return "已合并两段要求并一次性建好「写周报」会话。", "end_turn"

            fake_oc.run_turn.side_effect = fake_run_turn
            mgr._opencode_client = fake_oc

            res = mgr.end_voice_call()
            self.assertTrue(res["ok"])
            self.assertTrue(res["summarizing"])
            self.assertEqual(res["turns"], 2)

            # Wait for background post-hangup worker to complete
            deadline = time.time() + 5.0
            while time.time() < deadline:
                st = mgr.get_state()
                if not st["voice_summarizing"]:
                    break
                time.sleep(0.05)

            st = mgr.get_state()
            self.assertFalse(st["voice_summarizing"])
            self.assertEqual(len(seen_prompts), 1)
            self.assertIn("先统一安排刚才交代的全部工作", seen_prompts[0])
            self.assertIn("python -m zhongling.ctl", seen_prompts[0])

            last_msg = st["messages"][-1]
            self.assertTrue(last_msg.get("voice_summary"))
            self.assertIn("已合并两段要求并一次性建好「写周报」会话", last_msg["content"])
            self.assertEqual(len(last_msg.get("tools") or []), 1)
            self.assertIn("写周报", last_msg["tools"][0]["title"])


if __name__ == "__main__":
    unittest.main()
