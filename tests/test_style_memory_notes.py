"""Regression tests for StyleMemoryManager `based_on_notes` detection."""

from __future__ import annotations

from zhongling.engine_base import ALL_ENGINE_NAMES
from zhongling.style_memory import (
    PREDICT_INTENTS,
    PREDICT_SCHEMA,
    _has_user_notes,
    _is_style_memory_engine,
    _normalize_predict_intent,
)


def test_has_user_notes_ignores_auto_recaps_and_handoff_banners() -> None:
    # Auto-generated recap_one_line / recap_paragraph should NOT trigger "含笔记"
    assert _has_user_notes({
        "recap_one_line": "V3硬伤已清空，冷审V4偏正向3分待批冲4",
        "recap_paragraph": "详细战报内容",
        "current_status_note": "",
        "suggested_next": "",
        "ideas": [],
    }) is False

    # Auto-populated Handoff banners in current_status_note should NOT trigger "含笔记"
    assert _has_user_notes({
        "recap_one_line": "前情摘要",
        "current_status_note": "🔁 接棒自「PGG3D」(774a6cac) · 交接文档：G:\\Zhongling\\data\\handoffs\\handoff_x.md",
        "ideas": [],
    }) is False
    assert _has_user_notes({
        "current_status_note": "🔁 已交接至新会话「PGG3D」(5e7b9a05)",
        "ideas": [{"text": "已发出的旧消息", "status": "sent"}],
    }) is False
    assert _has_user_notes({
        "current_status_note": "🔀 跨引擎接棒：Codex → agy · wuyou→本机 · 来源「LightSamplerUpgrade」(01a2c5f8)",
        "ideas": [],
    }) is False
    assert _has_user_notes({
        "current_status_note": "🔀 已跨引擎交接：Codex → agy · 新会话「LightSamplerUpgrade」(aebdc52d)",
        "ideas": [],
    }) is False
    assert _has_user_notes({
        "current_status_note": "🌐 跨环境接棒：wuyou→本机 · 来源「LightSamplerUpgrade」(01a2c5f8)",
        "ideas": [],
    }) is False


def test_has_user_notes_detects_real_user_notes_and_drafts() -> None:
    assert _has_user_notes({"ideas": [{"text": "记得补收敛曲线", "status": "draft"}]}) is True
    assert _has_user_notes({"suggested_next": "先跑16k GT"}) is True
    assert _has_user_notes({"current_status_note": "今天优先把表4修完"}) is True


def test_style_memory_supports_all_registered_engines() -> None:
    for engine in ALL_ENGINE_NAMES:
        assert _is_style_memory_engine(engine) is True
        assert _is_style_memory_engine(engine.upper()) is True
    assert _is_style_memory_engine("opencode") is True
    assert _is_style_memory_engine("kiro") is True
    assert _is_style_memory_engine("manual") is False
    assert _is_style_memory_engine("") is False
    assert _is_style_memory_engine(None) is False


def test_predict_intent_schema_and_normalization() -> None:
    sug_item = PREDICT_SCHEMA["properties"]["suggestions"]["items"]
    assert tuple(sug_item["properties"]["intent"]["enum"]) == PREDICT_INTENTS
    assert "intent" in sug_item["required"]
    assert _normalize_predict_intent("push") == "push"
    assert _normalize_predict_intent("推进") == "push"
    assert _normalize_predict_intent("pivot") == "pivot"
    assert _normalize_predict_intent("换招") == "pivot"
    assert _normalize_predict_intent("clarify") == "clarify"
    assert _normalize_predict_intent("问清") == "clarify"
    assert _normalize_predict_intent("verify") == "verify"
    assert _normalize_predict_intent("核查") == "verify"
    assert _normalize_predict_intent("unknown") == ""
    assert _normalize_predict_intent(None) == ""
