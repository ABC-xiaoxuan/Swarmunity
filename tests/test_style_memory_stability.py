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


if __name__ == "__main__":
    unittest.main()
