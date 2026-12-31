"""Unit tests for StyleMemory training improvements:
1. Separating assistant/watcher/handoff/guest-injected prompts from genuine user speech.
2. Accurately handling manual-typed replies that agree with or partially overlap predictions.
"""

from __future__ import annotations

import json
import unittest.mock as mock
from pathlib import Path

import pytest

from zhongling import style_memory as sm


@pytest.fixture
def isolated_style_mgr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    style_dir = tmp_path / "style_memory"
    monkeypatch.setattr(sm, "STYLE_DIR", style_dir)
    monkeypatch.setattr(sm, "PROFILE_FILE", style_dir / "profile.json")
    monkeypatch.setattr(sm, "FEEDBACK_FILE", style_dir / "feedback.jsonl")
    monkeypatch.setattr(sm, "REVIEWS_FILE", style_dir / "reviews.jsonl")
    monkeypatch.setattr(sm, "SESSION_DIGESTS_FILE", style_dir / "session_digests.json")
    monkeypatch.setattr(sm, "PREDICTIONS_FILE", style_dir / "predictions.json")
    monkeypatch.setattr(sm, "INJECTED_TURNS_FILE", style_dir / "injected_turns.json")
    monkeypatch.setattr(sm, "SNAPSHOTS_DIR", style_dir / "snapshots")
    monkeypatch.setattr(sm, "ensure_data_dirs", lambda: None)

    # Disable background thread during tests
    with mock.patch.object(sm.StyleMemoryManager, "_background_loop", lambda self: None):
        mgr = sm.StyleMemoryManager(daemon_url_fn=lambda: "http://127.0.0.1:1")
        yield mgr


def test_turn_origin_detection_and_registry(isolated_style_mgr):
    mgr = isolated_style_mgr

    # 1) Explicit registry catches assistant-injected text even without template markers
    mgr.record_injected_turn("w1", "帮我查一下今天的日志并总结", origin="assistant")
    assert (
        sm.classify_turn_origin(
            "w1",
            {"role": "user", "text": "帮我查一下今天的日志并总结"},
            {"memory": {}},
            mgr._injected_turns,
        )
        == "assistant"
    )
    # Same text in another session (not registered) stays "user"
    assert (
        sm.classify_turn_origin(
            "w2",
            {"role": "user", "text": "帮我查一下今天的日志并总结"},
            {"memory": {}},
            mgr._injected_turns,
        )
        == "user"
    )

    # 2) Historical heuristic catches assistant relays, handoff prompts, and /compact
    assert (
        sm.detect_non_user_turn_origin(
            "这是从上一个较长会话「Swarmunity」交接过来的新会话。\n请先完整阅读交接文档。"
        )
        == "handoff"
    )
    assert (
        sm.detect_non_user_turn_origin(
            "项老师的助理 Nova 刚发来一份补丁。用户交代：先转给你分析。\n### 严格边界\n1. 只读分析"
        )
        == "assistant"
    )
    assert sm.detect_non_user_turn_origin("/compact") == "system"
    assert sm.detect_non_user_turn_origin("现在开工啊。") is None
    assert sm.detect_non_user_turn_origin("克制一点吧，太花哨了") is None

    # 3) Guest mirror session & collab guest speaker are separated
    assert (
        sm.classify_turn_origin(
            "w3",
            {"role": "user", "text": "你好"},
            {"memory": {"guest_mirror": True}},
        )
        == "collab_guest"
    )
    assert (
        sm.classify_turn_origin(
            "w4",
            {"role": "user", "text": "我觉得可以", "speaker": "alice"},
            {"memory": {"collab_host_name": "swfly"}},
        )
        == "collab_guest"
    )

    # 4) record_feedback rejects non-user origin and detected injected prompts
    r_skip1 = mgr.record_feedback("w1", "ignored_overridden", actual_user_text="正常消息", origin="assistant")
    assert r_skip1.get("skipped") is True
    r_skip2 = mgr.record_feedback(
        "w1",
        "ignored_overridden",
        actual_user_text="这是从上一个较长会话「X」交接过来的新会话。",
    )
    assert r_skip2.get("skipped") is True
    assert len(mgr._read_feedback_lines()) == 0


def test_manual_alignment_scoring_and_false_positive_guards():
    # 1) Single-digit "3" must NOT falsely match "3090"!
    score, tier, _ = sm._analyze_manual_alignment(
        "3",
        ["测 character_sh.sms，3090 默认按需 Wavefront 跑一遍，报耗时。"],
    )
    assert tier == "diverged" and score == 0.0

    # 2) Explicit option "B" matches "选方案B"
    score, tier, _ = sm._analyze_manual_alignment(
        "B",
        ["方案A，先打样前两章。", "选方案B，该合并的注水章直接并掉。"],
    )
    assert tier == "aligned" and score >= 0.8

    # 3) Short affirmative matches matching-action prediction
    score, tier, _ = sm._analyze_manual_alignment(
        "好",
        ["好，按你说的做，跑一遍验证没问题直接提交推送。"],
    )
    assert tier == "aligned" and score >= 0.75

    # 4) Concise manual version of longer prediction -> aligned (asymmetric coverage)
    score, tier, _ = sm._analyze_manual_alignment(
        "修掉那4个小问题，测完直接推送发新版OTA",
        ["合入并修掉那4个小问题，跑完测试直接推送发新版OTA，然后给Nova回信。"],
    )
    assert tier == "aligned" and score >= 0.62

    # 5) Partial agreement + extra requirement -> partial (NOT full miss, NOT full aligned)
    score, tier, _ = sm._analyze_manual_alignment(
        "修掉那4个小问题，另外顺手把手机端字体也调大一点再测",
        ["修掉那4个小问题，测完直接推送发新版OTA，然后给Nova回信。"],
    )
    assert tier == "partial"

    # 6) Negation flip ("别推送" vs "直接推送") must NEVER be marked aligned!
    score, tier, _ = sm._analyze_manual_alignment(
        "别推送，只修掉那4个小问题就行",
        ["修掉那4个小问题，测完直接推送发新版OTA。"],
    )
    assert tier != "aligned" and score <= 0.35


def test_learn_worker_separates_injections_and_applies_semantic_calibration(isolated_style_mgr, monkeypatch):
    mgr = isolated_style_mgr

    # Seed one existing rule & one manual-typed feedback that uses totally different wording (paraphrase)
    mgr._profile["rules"] = [
        {
            "id": "r-keep",
            "category": "产品与交互",
            "trigger": "界面视觉过于复杂",
            "pattern": "要求精简克制，去掉花哨动效",
            "confidence": 0.70,
            "alpha": 4.2,
            "beta": 1.8,
            "evidence_count": 4,
            "locked": False,
        }
    ]
    mgr._predictions["w-test"] = {
        "turn_key": "1:abc",
        "suggestions": [
            {"text": "把助理流式气泡的花哨光晕和波浪动画砍掉，保持安静简洁"},
            {"text": "保留所有特效并把颜色调亮一点"},
        ],
        "status": "ready",
    }
    fb_entry = mgr.record_feedback(
        work_id="w-test",
        outcome="ignored_overridden",
        actual_user_text="UI太浮夸了，收素一点",
        title="Swarmunity",
        project="Zhongling",
    )
    fb_id = fb_entry["id"]

    # Mock delta collection: 1 assistant-only session (should be skipped) + 1 session with assistant context + real user turn
    fake_sessions = [
        {
            "work_id": "w-only-asst",
            "title": "OnlyAssistant",
            "project": "P",
            "engine": "agy",
            "note": "",
            "pairs": [
                {"origin": "assistant", "prev_agent": "", "text": "用户交代：帮我查一下日志### 严格边界"},
                {"origin": "handoff", "prev_agent": "", "text": "这是从上一个较长会话交接过来的新会话"},
            ],
        },
        {
            "work_id": "w-mix",
            "title": "Swarmunity",
            "project": "Zhongling",
            "engine": "agy",
            "note": "",
            "pairs": [
                {"origin": "assistant", "prev_agent": "", "text": "项老师的助理发来补丁，用户交代先分析"},
                {"origin": "user", "prev_agent": "已分析完毕，有4处小隐患", "text": "合入并修掉那4处小问题，测完推送发OTA"},
            ],
        },
    ]
    monkeypatch.setattr(mgr, "_collect_delta_batches", lambda force_full: (fake_sessions, {"w-mix": 2}, 1))

    captured_prompts: list[str] = []

    def fake_llm(prompt, schema, *args, **kwargs):
        captured_prompts.append(prompt)
        return {
            "identity_summary": "",
            "learn_summary": "语义校准完成：手打改写实际认同精简方向",
            "hits_analysis": "精简克制方向猜中",
            "misses_analysis": "无实质偏差",
            "session_updates": [],
            "upsert_rules": [],
            "merge_rules": [],
            "weaken_rule_ids": [],
            "new_exemplars": [
                # Attempted quote of an assistant-injected brief -> must be rejected by guard!
                {
                    "context": "转交",
                    "user_quote": "用户交代：先转给你分析。### 严格边界",
                    "takeaway": "不应收录",
                },
                {
                    "context": "UI 验收",
                    "user_quote": "UI太浮夸了，收素一点",
                    "takeaway": "追求极度克制",
                },
            ],
            "manual_alignments": [{"fb_id": fb_id, "alignment": "aligned"}],
        }

    monkeypatch.setattr(sm, "run_structured_llm", fake_llm)
    mgr._learn_worker(force_full=True)

    assert len(captured_prompts) == 1
    prompt_txt = captured_prompts[0]
    # Prompt must NOT contain the old hostile label and MUST separate assistant background
    assert "✗高意外覆盖" not in prompt_txt
    assert "助理代发·非用户原话，仅作背景" in prompt_txt
    assert "用户亲口说：「合入并修掉那4处小问题" in prompt_txt
    assert "OnlyAssistant" not in prompt_txt

    # Assistant-injected exemplar was blocked; real user quote kept
    quotes = [e["user_quote"] for e in mgr._profile["exemplars"]]
    assert "UI太浮夸了，收素一点" in quotes
    assert not any("严格边界" in q for q in quotes)

    # LLM semantic calibration persisted and reflected in metrics + list_feedback
    assert mgr._profile["feedback_alignments"].get(fb_id) == "aligned"
    snap = mgr.get_snapshot()
    assert snap["metrics"]["manual_aligned"] == 1
    assert snap["metrics"]["intent_hit_rate"] == 100.0
    listed = mgr.list_feedback(outcome="manual_aligned")
    assert listed["total"] == 1 and listed["items"][0]["effective_alignment"] == "aligned"


def test_progressive_auto_learn_thresholds_and_noop_version_stability(isolated_style_mgr, monkeypatch):
    # 1) Progressive XP curve: higher version & fuller rulebook -> higher surprise threshold and longer cooldown
    b0, c0 = sm.compute_auto_learn_thresholds(0, 0)
    assert (b0, c0) == (0.0, 0.0)
    b1, c1 = sm.compute_auto_learn_thresholds(1, 5)
    b25, c25 = sm.compute_auto_learn_thresholds(25, 30)
    b200, c200 = sm.compute_auto_learn_thresholds(200, 55)
    assert b1 < b25 < b200 <= sm.AUTO_LEARN_MAX_SURPRISE_BITS
    assert c1 < c25 < c200 == sm.AUTO_LEARN_MAX_COOLDOWN_SEC

    # 2) No-op learn review must NOT bump version (preserves KV prefix cache) and records kind="noop"
    mgr = isolated_style_mgr
    mgr._profile["version"] = 207
    mgr._profile["identity_summary"] = "已有画像"
    mgr._profile["rules"] = [
        {
            "id": "r-1",
            "category": "沟通",
            "trigger": "日常汇报",
            "pattern": "直给结论",
            "confidence": 0.8,
            "alpha": 8.0,
            "beta": 2.0,
            "evidence_count": 6,
            "locked": False,
        }
    ]
    fake_sessions = [
        {
            "work_id": "w-noop",
            "title": "Routine",
            "project": "P",
            "engine": "agy",
            "note": "",
            "pairs": [{"origin": "user", "prev_agent": "汇报", "text": "继续推进"}],
        }
    ]
    monkeypatch.setattr(mgr, "_collect_delta_batches", lambda force_full: (fake_sessions, {"w-noop": 1}, 1))
    monkeypatch.setattr(
        sm,
        "run_structured_llm",
        lambda *a, **kw: {
            "identity_summary": "",
            "learn_summary": "现有画像已覆盖，无需升版",
            "hits_analysis": "符合已有规律",
            "misses_analysis": "无",
            "session_updates": [],
            "upsert_rules": [],
            "merge_rules": [],
            "weaken_rule_ids": [],
            "new_exemplars": [],
            "manual_alignments": [],
        },
    )
    mgr._learn_worker(force_full=False)
    assert mgr._profile["version"] == 207
    assert "保持 v207" in mgr._learn_status
    revs = mgr._read_review_lines()
    assert revs and revs[-1]["kind"] == "noop" and revs[-1]["version"] == 207
