import json
import tempfile
import unittest
from pathlib import Path

from zhongling.assistant_session import (
    ASSISTANT_CAP_VERSION,
    AssistantSessionManager,
    _AGY_USER_REQUEST_HARD_LIMIT_BYTES,
    _REANCHOR_TOKEN_JUMP,
    _REANCHOR_TURN_INTERVAL,
    _SLIM_CODEX_FIRST_TURN_MAX_BYTES,
    _SLIM_FIRST_TURN_MAX_BYTES,
    _SLIM_REPLAY_MAX_BYTES,
)
from zhongling.plugins import PluginManager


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

    def test_slim_replay_enforces_utf8_byte_budget_for_chinese_history(self) -> None:
        # Each Chinese character is 3 UTF-8 bytes: 200 msgs * ~350 Chinese chars ~= 210 KB UTF-8 (> 192 KB agy hard limit)
        msgs = [
            {
                "id": f"m-{i}",
                "role": "user" if i % 2 == 0 else "assistant",
                "content": f"记录编号{i:04d}：" + ("测试中文对话记忆内容" * 35),
                "created_at": "2026-12-30T10:00:00Z",
            }
            for i in range(250)
        ]
        replay = AssistantSessionManager._format_messages_for_slim_replay(
            msgs,
            keep_messages=800,
            max_chars=120_000,
            max_bytes=_SLIM_REPLAY_MAX_BYTES,
        )
        self.assertLessEqual(len(replay.encode("utf-8")), _SLIM_REPLAY_MAX_BYTES)
        # Newest messages must be kept while oldest messages are trimmed from the head
        self.assertIn("记录编号0249", replay)
        self.assertIn("记录编号0248", replay)
        self.assertNotIn("记录编号0000", replay)

    def test_first_turn_dynamic_deduction_preserves_user_message_and_latest_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            plugins_dir = tmp_path / "plugins"
            pdir = plugins_dir / "life-digest"
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / "plugin.json").write_text(
                json.dumps(
                    {
                        "id": "life-digest",
                        "name": "Life Digest",
                        "version": "1.0.0",
                        "backend": "backend.py",
                    }
                ),
                encoding="utf-8",
            )
            (pdir / "backend.py").write_text(
                "def register(router, ctx):\n"
                "    ctx['register_bootstrap_digest'](lambda max_chars=1200: '当前生活状态：刚完成音乐混音，状态很好。')\n",
                encoding="utf-8",
            )
            pmgr = PluginManager(plugins_dir=plugins_dir, data_dir=tmp_path / "data")
            mgr = AssistantSessionManager(
                daemon_url_fn=lambda: "http://127.0.0.1:3722",
                persona_mgr=_DummyPersona(),
                plugin_mgr=pmgr,
                state_file=tmp_path / "asst_utf8.json",
            )
            # Simulate an oversized 235 KB legacy replay persisted on disk (exact production incident!)
            old_lines = [
                f"[12-30 10:00] 用户: 第{i:04d}条历史对话：" + ("很长的中文历史聊天记录内容" * 28)
                for i in range(260)
            ]
            mgr._slim_replay_transcript = "\n".join(old_lines)
            self.assertGreater(len(mgr._slim_replay_transcript.encode("utf-8")), _AGY_USER_REQUEST_HARD_LIMIT_BYTES)

            user_live_msg = "这是用户瘦身后刚发出的最新问题：" + ("请完整看到我这句话" * 120)
            blocks, _ = mgr._build_prompt_blocks(user_live_msg, [], include_bootstrap=True, voice_mode=False)
            combined = blocks[0]["text"]
            combined_bytes = len(combined.encode("utf-8"))

            self.assertLessEqual(combined_bytes, _SLIM_FIRST_TURN_MAX_BYTES)
            self.assertLess(combined_bytes, _AGY_USER_REQUEST_HARD_LIMIT_BYTES)
            # Bootstrap, plugin cross-slim digest, newest history, and full live user message MUST all arrive intact
            self.assertIn("[ZHONGLING_ASSISTANT_BOOTSTRAP]", combined)
            self.assertIn("[插件跨瘦身状态摘要]", combined)
            self.assertIn("当前生活状态：刚完成音乐混音，状态很好。", combined)
            self.assertIn("第0259条历史对话", combined)
            self.assertNotIn("第0000条历史对话", combined)
            self.assertTrue(combined.endswith(user_live_msg))

            # OpenCode and Codex first-turn builders also obey their UTF-8 byte caps and keep user message intact
            oc_blocks, _, _ = mgr._build_opencode_prompt_blocks(user_live_msg, [], include_bootstrap=True)
            oc_text = oc_blocks[0]["text"]
            self.assertLessEqual(len(oc_text.encode("utf-8")), _SLIM_FIRST_TURN_MAX_BYTES)
            self.assertTrue(oc_text.endswith(user_live_msg))

            boot_txt, _ = mgr._build_bootstrap_prefix()
            codex_text = mgr._assemble_first_turn_text(
                boot_txt=boot_txt,
                tail_parts=[user_live_msg],
                include_slim_replay=True,
                max_total_bytes=_SLIM_CODEX_FIRST_TURN_MAX_BYTES,
            )
            self.assertLessEqual(len(codex_text.encode("utf-8")), _SLIM_CODEX_FIRST_TURN_MAX_BYTES)
            self.assertTrue(codex_text.endswith(user_live_msg))

            # Extreme case: user message + bootstrap alone exceeds cap -> replay dropped cleanly, user message still 100% preserved
            huge_user = "超大消息" + ("甲" * 60_000)
            blocks_huge, _ = mgr._build_prompt_blocks(huge_user, [], include_bootstrap=True, voice_mode=False)
            combined_huge = blocks_huge[0]["text"]
            self.assertNotIn("[SLIM_CONTEXT_REPLAY", combined_huge)
            self.assertTrue(combined_huge.endswith(huge_user))

            mgr.shutdown()
            pmgr.shutdown()

    def test_plugin_register_bootstrap_digest_lifecycle_isolation_and_caps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            plugins_dir = tmp_path / "plugins"

            # Plugin 1: accepts max_chars kwarg and returns text longer than per-plugin limit
            p1 = plugins_dir / "alpha-digest"
            p1.mkdir(parents=True, exist_ok=True)
            (p1 / "plugin.json").write_text(
                json.dumps({"id": "alpha-digest", "name": "Alpha", "version": "1.0.0", "backend": "backend.py"}),
                encoding="utf-8",
            )
            (p1 / "backend.py").write_text(
                "def register(router, ctx):\n"
                "    ctx['register_bootstrap_digest'](lambda max_chars=1200: 'A' * (max_chars + 300))\n",
                encoding="utf-8",
            )

            # Plugin 2: zero-arg provider
            p2 = plugins_dir / "beta-digest"
            p2.mkdir(parents=True, exist_ok=True)
            (p2 / "plugin.json").write_text(
                json.dumps({"id": "beta-digest", "name": "Beta", "version": "1.0.0", "backend": "backend.py"}),
                encoding="utf-8",
            )
            (p2 / "backend.py").write_text(
                "def register(router, ctx):\n"
                "    ctx['register_bootstrap_digest'](lambda: 'B' * 900)\n",
                encoding="utf-8",
            )

            # Plugin 3: broken provider that raises (must be isolated fail-open)
            p3 = plugins_dir / "broken-digest"
            p3.mkdir(parents=True, exist_ok=True)
            (p3 / "plugin.json").write_text(
                json.dumps({"id": "broken-digest", "name": "Broken", "version": "1.0.0", "backend": "backend.py"}),
                encoding="utf-8",
            )
            (p3 / "backend.py").write_text(
                "def register(router, ctx):\n"
                "    def _boom(max_chars=1200):\n"
                "        raise RuntimeError('boom')\n"
                "    ctx['register_bootstrap_digest'](_boom)\n",
                encoding="utf-8",
            )

            pmgr = PluginManager(plugins_dir=plugins_dir, data_dir=tmp_path / "data")

            # Verify per-plugin cap, zero-arg compatibility, fail-open isolation, and total cap
            digest = pmgr.build_assistant_bootstrap_digests(max_per_plugin=600, max_total_chars=1000)
            self.assertIn("[alpha-digest]", digest)
            self.assertIn("[beta-digest]", digest)
            self.assertNotIn("broken-digest", digest)
            self.assertLessEqual(len(digest), 1000)

            # Reload must NOT duplicate providers (old hooks cleaned by _run_unload_hooks_locked)
            pmgr.reload()
            digest_reloaded = pmgr.build_assistant_bootstrap_digests(max_per_plugin=600, max_total_chars=1000)
            self.assertEqual(digest_reloaded.count("[alpha-digest]"), 1)
            self.assertEqual(digest_reloaded.count("[beta-digest]"), 1)

            # Disabling plugins clears their providers cleanly -> empty digest returns ""
            pmgr.set_enabled("alpha-digest", False)
            pmgr.set_enabled("beta-digest", False)
            pmgr.set_enabled("broken-digest", False)
            self.assertEqual(pmgr.build_assistant_bootstrap_digests(), "")
            pmgr.shutdown()


if __name__ == "__main__":
    unittest.main()
