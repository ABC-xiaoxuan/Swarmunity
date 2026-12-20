"""Unit tests for Prefix-Cache-friendly style predictor, piggyback recap, and Codex strict schema."""

from __future__ import annotations

from zhongling.agentic import _enforce_strict_json_schema
from zhongling.style_memory import (
    DEEP_ROLLUP_SCHEMA,
    LEARN_SCHEMA,
    PREDICT_SCHEMA,
    _turn_key_for_item,
)


def _assert_openai_strict(node, path="root"):
    if isinstance(node, list):
        for idx, item in enumerate(node):
            _assert_openai_strict(item, f"{path}[{idx}]")
    elif isinstance(node, dict):
        if node.get("type") == "object" and isinstance(node.get("properties"), dict):
            assert node.get("additionalProperties") is False, f"Missing additionalProperties:false at {path}"
            assert set(node.get("required") or []) == set(node["properties"].keys()), f"Incomplete required at {path}"
        for k, v in node.items():
            _assert_openai_strict(v, f"{path}.{k}")


def test_all_style_schemas_strict_for_codex():
    for name, schema in (
        ("PREDICT_SCHEMA", PREDICT_SCHEMA),
        ("LEARN_SCHEMA", LEARN_SCHEMA),
        ("DEEP_ROLLUP_SCHEMA", DEEP_ROLLUP_SCHEMA),
    ):
        strict = _enforce_strict_json_schema(schema)
        _assert_openai_strict(strict, name)
    assert "recap_one_line" in PREDICT_SCHEMA["properties"]
    assert "recap_paragraph" in PREDICT_SCHEMA["properties"]


def test_turn_key_ignores_auto_recap_to_prevent_loop():
    base_item = {
        "message_count": 5,
        "last_agent_preview": "CI 测试通过，结果已输出。",
        "memory": {
            "recap_one_line": "",
            "current_status_note": "",
            "suggested_next": "",
            "ideas": [],
        },
    }
    updated_recap = {
        **base_item,
        "memory": {
            **base_item["memory"],
            "recap_one_line": "CI 已通过，等你确认合并",
        },
    }
    # Auto-writing recap_one_line MUST NOT change turn_key!
    assert _turn_key_for_item(base_item) == _turn_key_for_item(updated_recap)

    # Adding a user draft or new agent turn MUST change turn_key!
    with_draft = {
        **base_item,
        "memory": {
            **base_item["memory"],
            "ideas": [{"status": "draft", "text": "顺手测下 benchmark 场景"}],
        },
    }
    assert _turn_key_for_item(base_item) != _turn_key_for_item(with_draft)
