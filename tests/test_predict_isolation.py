"""Regression tests for isolated per-work_id ACP prediction pool, neon-low default, and cadence guards."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from zhongling.assistant_session import ASSISTANT_CAP_VERSION, AssistantSessionManager, is_assistant_internal_text
from zhongling.style_memory import (
    AUTO_LEARN_MIN_FEEDBACK,
    AUTO_MILESTONE_EVERY_REVIEWS,
    DEFAULT_PREDICT_MODEL,
    StyleMemoryManager,
)


def _make_mock_assistant(tmp_path: Path):
    mgr = AssistantSessionManager(
        daemon_url_fn=lambda: "http://127.0.0.1:1",
        state_file=tmp_path / "assistant_session.json",
    )
    calls: list[tuple[str, dict]] = []
    counter = {"n": 0}

    def fake_rpc(method: str, params: dict, timeout=None):
        calls.append((method, params))
        if method == "session/new":
            counter["n"] += 1
            return {"sessionId": f"pred-sid-{counter['n']}"}
        if method == "session/prompt":
            sid = params["sessionId"]
            mgr._handle_session_update(
                {
                    "sessionId": sid,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": f'{{"decision":"reply","suggestions":[{{"text":"ok-{sid}","confidence":0.9}}]}}'},
                    },
                }
            )
            return {"stopReason": "end_turn"}
        return {}

    mgr._ensure_acp_started = lambda: None  # type: ignore[method-assign]
    mgr._is_acp_alive = lambda: True  # type: ignore[method-assign]
    mgr._register_internal_id = lambda sid: None  # type: ignore[method-assign]
    mgr._rpc_call = fake_rpc  # type: ignore[method-assign]
    mgr._rpc_notify = lambda method, params: calls.append((f"notify:{method}", params))  # type: ignore[method-assign]
    return mgr, calls


def test_per_work_id_isolation_and_prefix_cache_reuse(tmp_path: Path) -> None:
    mgr, calls = _make_mock_assistant(tmp_path)

    # Turn 1 for Project A -> creates sid-1, sends bootstrap + turn
    out_a1 = mgr.run_isolated_predict_turn(
        "work-A", "BOOT_A", "TURN_A1", model="gemini-4-neon-low", profile_version=5
    )
    assert "ok-pred-sid-1" in out_a1
    assert mgr._streaming_message is None  # zero bleed into main chat

    # Turn 1 for Project B -> creates SEPARATE sid-2 (zero cross-project bleed!)
    out_b1 = mgr.run_isolated_predict_turn(
        "work-B", "BOOT_B", "TURN_B1", model="gemini-4-neon-low", profile_version=5
    )
    assert "ok-pred-sid-2" in out_b1

    # Turn 2 for Project A -> REUSES sid-1 and sends ONLY TURN_A2 (no BOOT_A!)
    out_a2 = mgr.run_isolated_predict_turn(
        "work-A", "BOOT_A", "TURN_A2", model="gemini-4-neon-low", profile_version=5
    )
    assert "ok-pred-sid-1" in out_a2

    prompt_calls = [p for m, p in calls if m == "session/prompt"]
    assert len(prompt_calls) == 3
    assert prompt_calls[0]["sessionId"] == "pred-sid-1"
    assert "BOOT_A" in prompt_calls[0]["prompt"][0]["text"]
    assert prompt_calls[1]["sessionId"] == "pred-sid-2"
    assert "BOOT_B" in prompt_calls[1]["prompt"][0]["text"]
    assert prompt_calls[2]["sessionId"] == "pred-sid-1"
    assert prompt_calls[2]["prompt"][0]["text"] == "TURN_A2"
    assert "BOOT_A" not in prompt_calls[2]["prompt"][0]["text"]

    # Profile version bump keeps warm session alive & appends compact profile_delta incrementally (zero cold recreate!)
    mgr.run_isolated_predict_turn(
        "work-A",
        "BOOT_A_V6",
        "TURN_A3",
        model="gemini-4-neon-low",
        profile_version=6,
        profile_delta="NEW_STYLE_V6",
    )
    close_calls = [p["sessionId"] for m, p in calls if m == "session/close"]
    assert "pred-sid-1" not in close_calls
    assert mgr._predict_sessions["work-A"]["sid"] == "pred-sid-1"
    assert mgr._predict_sessions["work-A"]["profile_ver"] == 6
    prompt_calls = [p for m, p in calls if m == "session/prompt"]
    assert prompt_calls[3]["sessionId"] == "pred-sid-1"
    assert "NEW_STYLE_V6" in prompt_calls[3]["prompt"][0]["text"]
    assert "TURN_A3" in prompt_calls[3]["prompt"][0]["text"]
    assert "BOOT_A_V6" not in prompt_calls[3]["prompt"][0]["text"]

    # Next turn at same v6 sends ONLY TURN_A4 without resending delta
    mgr.run_isolated_predict_turn(
        "work-A",
        "BOOT_A_V6",
        "TURN_A4",
        model="gemini-4-neon-low",
        profile_version=6,
        profile_delta="NEW_STYLE_V6",
    )
    prompt_calls = [p for m, p in calls if m == "session/prompt"]
    assert prompt_calls[4]["prompt"][0]["text"] == "TURN_A4"


def test_predict_lru_eviction_and_internal_marker(tmp_path: Path) -> None:
    mgr, calls = _make_mock_assistant(tmp_path)
    for i in range(13):
        mgr.run_isolated_predict_turn(
            f"w-{i}", f"BOOT_{i}", f"TURN_{i}", model="gemini-4-neon-low", profile_version=1
        )
    assert len(mgr._predict_sessions) == 12
    assert "w-0" not in mgr._predict_sessions
    close_calls = [p["sessionId"] for m, p in calls if m == "session/close"]
    assert "pred-sid-1" in close_calls
    assert is_assistant_internal_text("[ZHONGLING_PREDICT_BOOTSTRAP]\nhello")


def test_predict_defaults_to_neon_low_and_cadence_guards(tmp_path: Path) -> None:
    assert DEFAULT_PREDICT_MODEL == "gemini-4-neon-low"
    assert AUTO_LEARN_MIN_FEEDBACK >= 20
    assert AUTO_MILESTONE_EVERY_REVIEWS >= 10
    assert ASSISTANT_CAP_VERSION >= 3

    delta, ver = AssistantSessionManager._build_capability_delta_if_changed(2)
    assert ver == ASSISTANT_CAP_VERSION
    assert "schedule" in delta and "ctl watch" in delta

    # Construct StyleMemoryManager without running background loop
    with patch.object(StyleMemoryManager, "_background_loop", lambda self: None):
        sm = StyleMemoryManager(daemon_url_fn=lambda: "http://127.0.0.1:1")
        try:
            sm._profile["config"]["predict_model"] = ""
            assert sm._resolve_model(for_predict=True) == "gemini-4-neon-low"
            assert sm._resolve_model(for_predict=False) != "gemini-4-neon-low"

            # Consecutive dismiss streak guard
            sm._read_feedback_lines = lambda: [  # type: ignore[method-assign]
                {"work_id": "w1", "outcome": "dismissed"},
                {"work_id": "w1", "outcome": "dismissed"},
                {"work_id": "w2", "outcome": "accepted_direct"},
                {"work_id": "w2", "outcome": "dismissed"},
            ]
            assert sm._has_dismiss_streak("w1") is True
            assert sm._has_dismiss_streak("w2") is False
        finally:
            sm.shutdown()


def test_voice_summary_and_system_notice_sync_into_main_chat_context(tmp_path: Path) -> None:
    mgr, _ = _make_mock_assistant(tmp_path)
    mgr.append_system_notice("📞 **语音通话小结**（共 2 轮）\n\n建议用贝叶斯方法总结风格。")
    assert len(mgr._pending_context_events) == 1

    # Persisted to disk so even a 3721 hot-reload preserves unsynced context
    mgr2 = AssistantSessionManager(
        daemon_url_fn=lambda: "http://127.0.0.1:1",
        state_file=tmp_path / "assistant_session.json",
    )
    assert len(mgr2._pending_context_events) == 1
    assert "贝叶斯方法" in mgr2._pending_context_events[0]

    blocks, _ = mgr2._build_prompt_blocks(
        "现在就让助理session改",
        attachments=[],
        include_bootstrap=False,
        voice_mode=False,
        context_events=list(mgr2._pending_context_events),
    )
    prompt_text = blocks[0]["text"]
    assert "贝叶斯方法" in prompt_text
    assert "现在就让助理session改" in prompt_text
    assert prompt_text.index("贝叶斯方法") < prompt_text.index("现在就让助理session改")


def test_a2a_delegation_cap_v4_and_compact_handoff_display(tmp_path: Path) -> None:
    assert ASSISTANT_CAP_VERSION >= 4
    delta, ver = AssistantSessionManager._build_capability_delta_if_changed(3)
    assert ver == ASSISTANT_CAP_VERSION
    assert "a2a-send" in delta and "PYTHONPATH" in delta

    mgr, _ = _make_mock_assistant(tmp_path)
    sent_to_llm: list[str] = []
    mgr._run_turn = lambda msg, *a, **kw: sent_to_llm.append(msg)  # type: ignore[method-assign]

    snap = mgr.send_message(
        message="【转交处理外联邮件（SAP/1）】\n<EXTERNAL_PEER_MAIL>\n超长邮件正文...",
        display_content="✉️ 转交来自 daiweixuan 的站内信\n交代：开个 session 修好并回复",
        handoff_meta={"kind": "a2a_mail", "peer_short": "daiweixuan", "instruction": "开个 session 修好并回复", "preview": "发来一份清单"},
    )
    # Wait briefly for background thread stub
    import time
    for _ in range(20):
        if sent_to_llm:
            break
        time.sleep(0.02)
    assert sent_to_llm and "<EXTERNAL_PEER_MAIL>" in sent_to_llm[0]
    ui_msg = snap["messages"][-1]
    assert ui_msg["content"] == "✉️ 转交来自 daiweixuan 的站内信\n交代：开个 session 修好并回复"
    assert ui_msg["handoff"]["peer_short"] == "daiweixuan"


