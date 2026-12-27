import tempfile
import unittest
from pathlib import Path

from zhongling.assistant_session import (
    ASSISTANT_CAP_VERSION,
    AssistantSessionManager,
    _REANCHOR_TOKEN_JUMP,
    _REANCHOR_TURN_INTERVAL,
)


class _DummyPersona:
    def get_snapshot(self):
        return {
            "persona": {
                "enabled": True,
                "version": 4,
                "summary": "松弛、克制、不端架子",
                "address_user": "直接说话",
                "avoid_rules": ["禁止浮夸捧哏", "禁止连串感叹号"],
            }
        }

    def build_persona_prompt(self):
        return "【人设】松弛克制"


class AssistantContextHygieneTests(unittest.TestCase):
    def test_video_isolation_rule_present_in_bootstrap_and_delta(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = AssistantSessionManager(
                daemon_url_fn=lambda: "http://127.0.0.1:3722",
                persona_mgr=_DummyPersona(),
                state_file=Path(tmp) / "asst.json",
            )
            boot, _ = mgr._build_bootstrap_prefix()
            self.assertIn("invoke_subagent", boot)
            self.assertIn(".mp4", boot)

            delta, new_ver = mgr._build_capability_delta_if_changed(15)
            self.assertEqual(new_ver, ASSISTANT_CAP_VERSION)
            self.assertIn("invoke_subagent", delta)
            self.assertIn("视频", delta)
            mgr.shutdown()

    def test_periodic_reanchor_triggers_on_turns_jump_and_compact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = AssistantSessionManager(
                daemon_url_fn=lambda: "http://127.0.0.1:3722",
                persona_mgr=_DummyPersona(),
                state_file=Path(tmp) / "asst.json",
            )
            # Initially no re-anchor
            txt, reason = mgr._build_periodic_reanchor_if_needed()
            self.assertEqual(txt, "")
            self.assertEqual(reason, "")

            # 1) Turn interval trigger
            mgr._turns_since_anchor = _REANCHOR_TURN_INTERVAL
            txt, reason = mgr._build_periodic_reanchor_if_needed()
            self.assertEqual(reason, "turn_interval")
            self.assertIn("SYSTEM_INSTRUCTION_REANCHOR", txt)
            self.assertIn("禁止浮夸捧哏", txt)

            # Reset -> 2) Huge token jump (e.g. after watching a video)
            mgr._turns_since_anchor = 2
            mgr._last_anchor_tokens = 30_000
            mgr._used_tokens = 30_000 + _REANCHOR_TOKEN_JUMP + 5_000
            mgr._prev_turn_tokens = mgr._used_tokens
            txt, reason = mgr._build_periodic_reanchor_if_needed()
            self.assertEqual(reason, "token_jump")
            self.assertIn("SYSTEM_INSTRUCTION_REANCHOR", txt)

            # Reset -> 3) Auto-compact drop trigger
            mgr._turns_since_anchor = 3
            mgr._last_anchor_tokens = 400_000
            mgr._prev_turn_tokens = 450_000
            mgr._used_tokens = 80_000
            txt, reason = mgr._build_periodic_reanchor_if_needed()
            self.assertEqual(reason, "compact_detected")
            self.assertIn("SYSTEM_INSTRUCTION_REANCHOR", txt)
            mgr.shutdown()

    def test_slim_context_preserves_ui_messages_and_replays_once_on_next_turn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "asst.json"
            mgr = AssistantSessionManager(
                daemon_url_fn=lambda: "http://127.0.0.1:3722",
                persona_mgr=_DummyPersona(),
                state_file=state_path,
            )
            mgr._session_id = "old-agy-sid"
            mgr._bootstrapped = True
            mgr._used_tokens = 450_858
            mgr._messages = [
                {
                    "id": "u-1",
                    "role": "user",
                    "content": "看看 uchiage 视频",
                    "attachments": [{"kind": "file", "name": "uchiage.mp4"}],
                    "created_at": "2026-12-24T16:39:00Z",
                },
                {
                    "id": "a-1",
                    "role": "assistant",
                    "content": "看完了，排练房合奏非常动人。",
                    "created_at": "2026-12-24T16:41:00Z",
                },
            ]

            res = mgr.slim_context()
            self.assertTrue(res["ok"])
            self.assertEqual(res["old_used_tokens"], 450_858)
            self.assertEqual(res["retained_messages"], 2)
            self.assertEqual(res["used_tokens"], 0)
            self.assertTrue(res["slim_pending"])
            self.assertEqual(len(res["messages"]), 2)
            self.assertEqual(mgr._session_id, "")
            self.assertFalse(mgr._bootstrapped)

            # Next bootstrap prompt carries pure-text replay + fresh persona
            blocks, _ = mgr._build_prompt_blocks("继续聊", [], include_bootstrap=True, voice_mode=False)
            combined = blocks[0]["text"]
            self.assertIn("SLIM_CONTEXT_REPLAY", combined)
            self.assertIn("看看 uchiage 视频", combined)
            self.assertIn("排练房合奏非常动人", combined)
            self.assertIn("【人设】松弛克制", combined)

            # Persisted across restart until consumed
            mgr2 = AssistantSessionManager(
                daemon_url_fn=lambda: "http://127.0.0.1:3722",
                persona_mgr=_DummyPersona(),
                state_file=state_path,
            )
            self.assertTrue(mgr2.get_state()["slim_pending"])
            self.assertEqual(len(mgr2.get_state()["messages"]), 2)
            mgr.shutdown()
            mgr2.shutdown()

    def test_slim_context_retains_deep_history_above_120_messages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "asst_deep.json"
            mgr = AssistantSessionManager(
                daemon_url_fn=lambda: "http://127.0.0.1:3722",
                persona_mgr=_DummyPersona(),
                state_file=state_path,
            )
            mgr._messages = [
                {
                    "id": f"m-{i}",
                    "role": "user" if i % 2 == 0 else "assistant",
                    "content": f"第 {i} 条对话记录，记住约定 #{i}",
                    "created_at": "2026-12-27T12:00:00Z",
                }
                for i in range(300)
            ]
            mgr._pending_context_events = ["[PERSONAL_MEMORY_INDEX_UPDATED v2]\nstale"]
            res = mgr.slim_context()
            self.assertTrue(res["ok"])
            self.assertEqual(res["retained_messages"], 300)
            # UI slice capped cleanly at 240 while replay keeps all 300 messages (earliest included!)
            self.assertEqual(len(res["messages"]), 240)
            self.assertIn("第 0 条对话记录", mgr._slim_replay_transcript)
            self.assertIn("第 299 条对话记录", mgr._slim_replay_transcript)
            self.assertEqual(mgr._pending_context_events, [])

            # Reloading from disk preserves all 300 messages (no longer truncated at 120)
            mgr2 = AssistantSessionManager(
                daemon_url_fn=lambda: "http://127.0.0.1:3722",
                persona_mgr=_DummyPersona(),
                state_file=state_path,
            )
            self.assertEqual(len(mgr2._messages), 300)
            mgr.shutdown()
            mgr2.shutdown()

    def test_slim_context_filters_mail_and_watcher_noise_but_keeps_ui_messages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "asst_filter.json"
            mgr = AssistantSessionManager(
                daemon_url_fn=lambda: "http://127.0.0.1:3722",
                persona_mgr=_DummyPersona(),
                state_file=state_path,
            )
            mgr._messages = [
                {"id": "u1", "role": "user", "content": "咱们聊下新记忆系统", "created_at": "2026-12-27T12:00:00Z"},
                {"id": "a1", "role": "assistant", "content": "✉️ 已发站内信给对方助理 → **戴玮轩**", "created_at": "2026-12-27T12:01:00Z"},
                {"id": "u2", "role": "user", "content": "✉️ 指示回复 elevenie：收到了", "created_at": "2026-12-27T12:02:00Z"},
                {"id": "a2", "role": "assistant", "content": "⚡ **后台盯盘触发**：Swarmunity 已结束本轮", "created_at": "2026-12-27T12:03:00Z"},
                {"id": "a3", "role": "assistant", "content": "（已完成操作）", "created_at": "2026-12-27T12:04:00Z"},
                {"id": "a4", "role": "assistant", "content": "好的，先看人脉和项目两页", "created_at": "2026-12-27T12:05:00Z"},
            ]
            res = mgr.slim_context()
            self.assertTrue(res["ok"])
            # UI keeps all 6 messages intact
            self.assertEqual(len(res["messages"]), 6)
            # Replay keeps ONLY genuine conversation turns (drops mail/watcher/placeholder noise)
            replay = mgr._slim_replay_transcript
            self.assertIn("咱们聊下新记忆系统", replay)
            self.assertIn("好的，先看人脉和项目两页", replay)
            self.assertNotIn("已发站内信", replay)
            self.assertNotIn("指示回复", replay)
            self.assertNotIn("后台盯盘触发", replay)
            self.assertNotIn("已完成操作", replay)
            mgr.shutdown()


if __name__ == "__main__":
    unittest.main()
