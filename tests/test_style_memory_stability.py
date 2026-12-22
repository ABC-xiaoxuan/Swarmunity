"""Unit tests ensuring incremental style learning never overwrites identity_summary (no goldfish memory)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from zhongling import style_memory as sm


class StyleMemoryStabilityTests(unittest.TestCase):
    def test_incremental_learn_preserves_existing_identity_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (
                mock.patch.object(sm, "STYLE_DIR", root),
                mock.patch.object(sm, "PROFILE_FILE", root / "profile.json"),
                mock.patch.object(sm, "FEEDBACK_FILE", root / "feedback.jsonl"),
                mock.patch.object(sm, "REVIEWS_FILE", root / "reviews.jsonl"),
                mock.patch.object(sm, "SESSION_DIGESTS_FILE", root / "session_digests.json"),
                mock.patch.object(sm, "PREDICTIONS_FILE", root / "predictions.json"),
                mock.patch.object(sm, "SNAPSHOTS_DIR", root / "snapshots"),
                mock.patch.object(sm.StyleMemoryManager, "_background_loop", lambda self: None),
            ):
                mgr = sm.StyleMemoryManager(daemon_url_fn=lambda: "http://127.0.0.1:3722")
                stable_summary = "跨项目稳定的原始总体办事风格画像。"
                mgr.update_summary(stable_summary)

                fake_batches = (
                    [{"work_id": "w1", "title": "Paper", "project": "Research", "engine": "agy", "note": "", "pairs": ["用户：检查一下"]}],
                    {"w1": 1},
                    1,
                )
                fake_res = {
                    "identity_summary": "某次局部SIGGRAPH临时事件重写的新风格（不该覆盖！）",
                    "learn_summary": "学到一条局部规则",
                    "hits_analysis": "ok",
                    "misses_analysis": "ok",
                    "session_updates": [{"work_id": "w1", "key_decisions": ["先看图"], "lessons": []}],
                    "upsert_rules": [],
                    "merge_rules": [],
                    "weaken_rule_ids": [],
                    "new_exemplars": [],
                }
                with (
                    mock.patch.object(mgr, "_collect_delta_batches", return_value=fake_batches),
                    mock.patch.object(mgr, "_resolve_model", return_value=""),
                    mock.patch.object(sm, "run_structured_llm", return_value=fake_res),
                ):
                    mgr._learn_worker(force_full=False)

                # Existing identity_summary MUST remain completely untouched!
                self.assertEqual(mgr._profile["identity_summary"], stable_summary)
                self.assertIn("w1", mgr._session_digests)

    def test_deep_rollup_updates_identity_summary_and_chronicle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (
                mock.patch.object(sm, "STYLE_DIR", root),
                mock.patch.object(sm, "PROFILE_FILE", root / "profile.json"),
                mock.patch.object(sm, "FEEDBACK_FILE", root / "feedback.jsonl"),
                mock.patch.object(sm, "REVIEWS_FILE", root / "reviews.jsonl"),
                mock.patch.object(sm, "SESSION_DIGESTS_FILE", root / "session_digests.json"),
                mock.patch.object(sm, "PREDICTIONS_FILE", root / "predictions.json"),
                mock.patch.object(sm, "SNAPSHOTS_DIR", root / "snapshots"),
                mock.patch.object(sm.StyleMemoryManager, "_background_loop", lambda self: None),
            ):
                mgr = sm.StyleMemoryManager(daemon_url_fn=lambda: "http://127.0.0.1:3722")
                fake_rollup = {
                    "milestone_title": "全周期认知整合 #1",
                    "long_term_chronicle": "跨越全部项目沉淀出的长期演进年鉴。",
                    "identity_summary": "跨项目稳定去事件化的全新总体办事风格。",
                    "core_insights": ["验收只认实看实听", "有效优先于安全"],
                    "anti_patterns": ["顺着Agent菜单全选"],
                    "project_patterns": [{"project": "Zhongling", "pattern": "自举快速迭代"}],
                    "merge_rules": [],
                    "archive_rule_ids": [],
                }
                with (
                    mock.patch.object(mgr, "_resolve_model", return_value=""),
                    mock.patch.object(sm, "run_structured_llm", return_value=fake_rollup),
                ):
                    title = mgr._run_deep_rollup_core()

                self.assertEqual(title, "全周期认知整合 #1")
                self.assertEqual(mgr._profile["identity_summary"], "跨项目稳定去事件化的全新总体办事风格。")
                self.assertEqual(mgr._profile["long_term_chronicle"], "跨越全部项目沉淀出的长期演进年鉴。")
                self.assertEqual(len(mgr._profile["milestone_reviews"]), 1)

    def test_extract_stream_json_result_and_nested_conversation_id(self) -> None:
        from zhongling.agentic import _extract_json_from_agy_output

        ndjson = "\n".join(
            [
                json.dumps({"event": "step_update", "step_update": {"conversation_id": "conv-abc", "state": "DONE"}}),
                json.dumps(
                    {
                        "event": "result",
                        "result": {
                            "conversation_id": "conv-abc",
                            "status": "SUCCESS",
                            "structured_output": {"learn_summary": "ok", "upsert_rules": []},
                        },
                    }
                ),
            ]
        )
        parsed, cid = _extract_json_from_agy_output(ndjson, expected_keys=("learn_summary", "upsert_rules"))
        self.assertEqual(cid, "conv-abc")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["learn_summary"], "ok")

    def test_bayesian_surprise_scoring_and_beta_posterior_diminishing_returns(self) -> None:
        rules = [
            {
                "id": "r-1",
                "trigger": "提交推送前",
                "pattern": "先跑单测并打包提交推送",
                "confidence": 0.7,
                "evidence_count": 3,
            }
        ]
        hit_bits, _, hit_rid = sm._feedback_surprise_bits(
            {"outcome": "accepted_direct", "similarity": 1.0, "actual_user_text": "先跑单测并打包提交推送"},
            rules,
            [],
        )
        miss_bits, _, _ = sm._feedback_surprise_bits(
            {"outcome": "ignored_overridden", "similarity": 0.05, "actual_user_text": "不要用常规计数，改用贝叶斯信息增益过滤"},
            rules,
            [],
        )
        ack_bits, _ = sm._turn_surprise_bits("好的", rules, [])
        pivot_bits, _ = sm._turn_surprise_bits("先别改底层架构，换个更轻的方案直接测", rules, [])

        self.assertEqual(hit_rid, "r-1")
        self.assertLess(hit_bits, 0.5)
        self.assertGreater(miss_bits, 3.0)
        self.assertLess(ack_bits, 0.25)
        self.assertGreater(pivot_bits, 2.0)

        # Beta posterior diminishing returns & soft forgetting cap
        r_low = {"id": "r-a", "confidence": 0.6, "evidence_count": 1}
        r_high = {"id": "r-b", "confidence": 0.85, "evidence_count": 20}
        sm._ensure_rule_beta(r_low)
        sm._ensure_rule_beta(r_high)
        d_low = sm._bayesian_update_rule(r_low, pos_weight=1.0) - 0.6
        d_high = sm._bayesian_update_rule(r_high, pos_weight=1.0) - 0.85
        self.assertGreater(d_low, d_high)
        for _ in range(50):
            sm._bayesian_update_rule(r_high, pos_weight=1.0)
        self.assertLessEqual(r_high["alpha"] + r_high["beta"], sm.BETA_MAX_EFFECTIVE_N + 0.05)

    def test_bayesian_routine_hits_skip_llm_call_and_update_posterior(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (
                mock.patch.object(sm, "STYLE_DIR", root),
                mock.patch.object(sm, "PROFILE_FILE", root / "profile.json"),
                mock.patch.object(sm, "FEEDBACK_FILE", root / "feedback.jsonl"),
                mock.patch.object(sm, "REVIEWS_FILE", root / "reviews.jsonl"),
                mock.patch.object(sm, "SESSION_DIGESTS_FILE", root / "session_digests.json"),
                mock.patch.object(sm, "PREDICTIONS_FILE", root / "predictions.json"),
                mock.patch.object(sm, "SNAPSHOTS_DIR", root / "snapshots"),
                mock.patch.object(sm.StyleMemoryManager, "_background_loop", lambda self: None),
            ):
                mgr = sm.StyleMemoryManager(daemon_url_fn=lambda: "http://127.0.0.1:3722")
                mgr.add_rule("提交推送", "跑通测试后直接提交推送", locked=False, confidence=0.72)
                for _ in range(4):
                    mgr._append_feedback(
                        {
                            "id": "fb-hit",
                            "work_id": "w1",
                            "title": "修ci",
                            "outcome": "accepted_direct",
                            "similarity": 1.0,
                            "chosen_text": "跑通测试后直接提交推送",
                            "actual_user_text": "跑通测试后直接提交推送",
                        }
                    )
                fake_batches = (
                    [{"work_id": "w1", "title": "修ci", "project": "P", "engine": "agy", "note": "", "pairs": ["  - 用户：「好的」"]}],
                    {"w1": 5},
                    1,
                )
                with (
                    mock.patch.object(mgr, "_collect_delta_batches", return_value=fake_batches),
                    mock.patch.object(sm, "run_structured_llm") as mock_llm,
                ):
                    mgr._learn_worker(force_full=False)
                    mock_llm.assert_not_called()
                self.assertEqual(mgr._profile["learned_feedback_cursor"], 4)
                self.assertGreater(mgr._profile["rules"][0]["confidence"], 0.72)

    def test_stratified_sample_and_locked_identity_summary_prevent_drift(self) -> None:
        # 1. Stratified sampling covers start, middle, and end evenly instead of tail-only slicing
        items = [f"item-{i}" for i in range(100)]
        sampled = sm._stratified_sample(items, 10)
        self.assertEqual(len(sampled), 10)
        self.assertEqual(sampled[0], "item-0")
        self.assertEqual(sampled[-1], "item-99")
        self.assertTrue(any("item-4" in x or "item-5" in x for x in sampled))

        # 2. Manual update_summary auto-locks identity_summary and run_deep_rollup refuses to overwrite it
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (
                mock.patch.object(sm, "STYLE_DIR", root),
                mock.patch.object(sm, "PROFILE_FILE", root / "profile.json"),
                mock.patch.object(sm, "FEEDBACK_FILE", root / "feedback.jsonl"),
                mock.patch.object(sm, "REVIEWS_FILE", root / "reviews.jsonl"),
                mock.patch.object(sm, "SESSION_DIGESTS_FILE", root / "session_digests.json"),
                mock.patch.object(sm, "PREDICTIONS_FILE", root / "predictions.json"),
                mock.patch.object(sm, "SNAPSHOTS_DIR", root / "snapshots"),
                mock.patch.object(sm.StyleMemoryManager, "_background_loop", lambda self: None),
            ):
                mgr = sm.StyleMemoryManager(daemon_url_fn=lambda: "http://127.0.0.1:3722")
                snap = mgr.update_summary("手动定稿的稳定总体风格")
                self.assertTrue(snap["profile"]["identity_summary_locked"])
                self.assertEqual(snap["profile"]["identity_summary"], "手动定稿的稳定总体风格")

                fake_rollup = {
                    "milestone_title": "阶段总复盘",
                    "long_term_chronicle": "长期演进记录",
                    "identity_summary": "试图覆写的新短窗口风格",
                    "core_insights": ["洞察1"],
                    "anti_patterns": [],
                }
                with mock.patch.object(sm, "run_structured_llm", return_value=fake_rollup):
                    mgr._run_deep_rollup_core()
                # Locked summary MUST remain untouched!
                self.assertEqual(mgr._profile["identity_summary"], "手动定稿的稳定总体风格")

                # When unlocked and LLM returns empty string "", existing summary STILL stays untouched
                mgr.update_summary(locked=False)
                self.assertFalse(mgr._profile["identity_summary_locked"])
                fake_rollup_empty = dict(fake_rollup, identity_summary="")
                with mock.patch.object(sm, "run_structured_llm", return_value=fake_rollup_empty):
                    mgr._run_deep_rollup_core()
                self.assertEqual(mgr._profile["identity_summary"], "手动定稿的稳定总体风格")


if __name__ == "__main__":
    unittest.main()
