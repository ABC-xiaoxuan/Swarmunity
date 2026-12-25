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


if __name__ == "__main__":
    unittest.main()
