from __future__ import annotations

import inspect
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from zhongling import daemon as daemon_mod
from zhongling.claude_code_backend import ClaudeCodeDriver
from zhongling.codex_backend import CodexSwarmBackend, _CodexWorkerRuntime, _turns_to_messages
from zhongling.engine_base import (
    ALL_ENGINE_NAMES,
    EngineBackend,
    EngineCapabilities,
    EngineRegistry,
    build_rollback_replay_context,
)
from zhongling.group_turns import WorkerBusy
from zhongling.models import ChatMessage
from zhongling.store import ManagedStore
from zhongling.swarm import (
    GeminiSwarmBackend,
    KiroSwarmBackend,
    OpenCodeSwarmBackend,
    QwenSwarmBackend,
    SwarmManager,
    _WorkerRuntime,
)


def _make_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ManagedStore:
    import zhongling.store as store_mod

    monkeypatch.setattr(store_mod, "DATA_DIR", tmp_path)
    monkeypatch.setattr(store_mod, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(store_mod, "MANAGED_DIR", tmp_path / "managed")
    monkeypatch.setattr(store_mod, "JOURNAL_PATH", tmp_path / "journal.md")
    return ManagedStore()


def test_all_four_backends_satisfy_engine_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store = _make_store(tmp_path, monkeypatch)
    backends = {
        "agy": SwarmManager(store, engine="agy"),
        "codex": CodexSwarmBackend(store),
        "opencode": OpenCodeSwarmBackend(store),
        "kiro": KiroSwarmBackend(store),
        "claude": ClaudeCodeDriver(store),
        "gemini": GeminiSwarmBackend(store),
        "qwen": QwenSwarmBackend(store),
    }

    required_param_subsets = {
        "create_managed": {"cwd", "title", "project", "model", "mode", "auto_approve", "reasoning_effort"},
        "adopt_existing_managed": {"session_id", "cwd", "title", "project", "auto_approve", "mode", "release_pid"},
        "fork_existing_managed": {"session_id", "cwd", "title", "project", "auto_approve", "mode", "guest_readonly"},
        "rollback_managed": {"session_id", "message_id", "turn_id", "mode", "in_place", "title"},
        "send_prompt": {"session_id", "prompt", "mode", "model", "idea_id", "auto_approve", "images", "files", "reasoning_effort"},
        "steer_prompt": {"session_id", "prompt", "idea_id", "images", "files"},
        "cancel_worker": {"session_id"},
        "preview_session": {"session_id", "limit"},
    }

    for name in ALL_ENGINE_NAMES:
        b = backends[name]
        assert isinstance(b, EngineBackend), f"{name} does not satisfy EngineBackend protocol"
        assert b.engine_name == name
        cap = b.capabilities()
        assert isinstance(cap, EngineCapabilities)
        assert cap.engine == name
        assert cap.supports_rollback is True
        assert cap.rollback_badge_zh and cap.rollback_badge_en
        assert cap.rollback_summary_zh and cap.rollback_summary_en
        assert len(cap.rollback_details_zh) >= 2 and len(cap.rollback_details_en) >= 2

        for method_name, expected_params in required_param_subsets.items():
            fn = getattr(b, method_name)
            params = set(inspect.signature(fn).parameters.keys())
            missing = expected_params - params
            assert not missing, f"{name}.{method_name} missing contract params: {missing}"

    reg = EngineRegistry(backends)
    assert reg.get("codex") is backends["codex"]
    assert reg.get("agy") is backends["agy"]
    assert reg.get("opencode") is backends["opencode"]
    assert reg.get("kiro") is backends["kiro"]
    caps_map = reg.capabilities_map()
    assert set(caps_map.keys()) == set(ALL_ENGINE_NAMES)
    assert caps_map["codex"]["rollback_mode"] == "native_turn_fork"
    assert caps_map["agy"]["rollback_mode"] == "handoff_replay"
    assert caps_map["opencode"]["rollback_mode"] == "handoff_replay"
    assert caps_map["kiro"]["rollback_mode"] == "handoff_replay"


def test_codex_native_rollback_in_place_and_branch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store = _make_store(tmp_path, monkeypatch)
    backend = CodexSwarmBackend(store)
    cwd = str(tmp_path)

    rec = store.register_managed(
        work_id="th-old-001",
        cwd=cwd,
        title="渲染器重构",
        project="proj-a",
        model="gpt-6.3-astra",
        mode="auto",
        source_type="codex",
    )
    orig_created_at = rec.created_at
    store.add_idea("th-old-001", "排队中的想法", status="ready")
    store.patch_record("th-old-001", {"recap_one_line": "旧摘要"})

    turns = [
        {
            "id": "turn-1",
            "items": [
                {"id": "u-1", "type": "userMessage", "content": [{"type": "text", "text": "第一步做什么"}]},
                {"id": "a-1", "type": "agentMessage", "text": "先建索引"},
            ],
        },
        {
            "id": "turn-2",
            "items": [
                {"id": "u-2", "type": "userMessage", "content": [{"type": "text", "text": "走错方向了"}]},
                {"id": "a-2", "type": "agentMessage", "text": "错误的后续回复"},
            ],
        },
    ]
    msgs = _turns_to_messages(turns)
    assert [m.turn_id for m in msgs] == ["turn-1", "turn-1", "turn-2", "turn-2"]

    w = _CodexWorkerRuntime("th-old-001", cwd, store.get("th-old-001"))
    w.connected = True
    w.status = "idle"
    w.messages = msgs
    w.history_loaded = True
    backend._workers["th-old-001"] = w

    # Running worker must reject rollback with WorkerBusy
    w.status = "running"
    with pytest.raises(WorkerBusy):
        backend.rollback_managed("th-old-001", message_id="a-1", mode="after", in_place=True)
    w.status = "idle"

    rpc_calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(backend, "ensure_started", lambda: None)
    monkeypatch.setattr(backend, "is_alive", lambda: True)

    def fake_rpc(method: str, params: dict, timeout: float = 30.0):
        rpc_calls.append((method, dict(params)))
        if method == "thread/fork":
            return {
                "thread": {"id": "th-rb-002", "cwd": cwd, "turns": [turns[0]]},
                "model": "gpt-6.3-astra",
            }
        if method == "thread/start":
            return {"thread": {"id": "th-empty-003", "cwd": cwd}, "model": "gpt-6.3-astra"}
        if method == "thread/unsubscribe":
            return {}
        raise AssertionError(f"Unexpected RPC: {method}")

    monkeypatch.setattr(backend, "_rpc_call", fake_rpc)

    # 1) Native in-place rollback to end of turn-1 (after assistant message a-1)
    res = backend.rollback_managed("th-old-001", message_id="a-1", mode="after", in_place=True)
    assert res["ok"] is True
    assert res["rollback_mode"] == "native_turn_fork"
    assert res["in_place"] is True
    assert res["old_work_id"] == "th-old-001"
    assert res["new_work_id"] == "th-rb-002"
    assert res["target_turn_id"] == "turn-1"
    assert res["dropped_messages"] == 2
    assert res["kept_messages"] == 2
    assert res["prefill_text"] == ""

    fork_calls = [p for m, p in rpc_calls if m == "thread/fork"]
    assert len(fork_calls) == 1
    assert fork_calls[0]["threadId"] == "th-old-001"
    assert fork_calls[0]["lastTurnId"] == "turn-1"

    assert store.get("th-old-001") is None
    new_rec = store.get("th-rb-002")
    assert new_rec is not None
    assert new_rec.created_at == orig_created_at
    assert new_rec.title == "渲染器重构"
    assert new_rec.recap_one_line == ""
    assert new_rec.ideas[0].status == "draft"
    assert [m.id for m in backend.get_messages("th-rb-002")] == ["u-1", "a-1"]

    # 2) Rollback before the very first user message (u-1) into a new branch card
    res2 = backend.rollback_managed("th-rb-002", message_id="u-1", mode="before", in_place=False)
    assert res2["ok"] is True
    assert res2["in_place"] is False
    assert res2["new_work_id"] == "th-empty-003"
    assert res2["prefill_text"] == "第一步做什么"
    assert res2["kept_messages"] == 0
    assert store.get("th-rb-002") is not None
    assert store.get("th-empty-003") is not None
    assert "(回滚分支)" in store.get("th-empty-003").title


def test_acp_soft_rollback_lazy_context_injection_and_utf8_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store = _make_store(tmp_path, monkeypatch)
    mgr = SwarmManager(store, engine="agy")
    cwd = str(tmp_path)

    rec = store.register_managed(
        work_id="agy-old-001",
        cwd=cwd,
        title="方案讨论",
        project="proj-b",
        model="gemini-4-neon",
        mode="auto",
        source_type="agy",
    )
    w = _WorkerRuntime("agy-old-001", cwd, rec)
    w.connected = True
    w.status = "idle"
    w.messages = [
        ChatMessage(id="u-1", role="user", text="请分析架构A"),
        ChatMessage(id="a-1", role="assistant", text="架构A结论如下"),
        ChatMessage(id="u-2", role="user", text="按错误的思路B展开"),
        ChatMessage(id="a-2", role="assistant", text="展开了错误思路B"),
    ]
    mgr._workers["agy-old-001"] = w

    monkeypatch.setattr(mgr, "ensure_started", lambda: None)
    monkeypatch.setattr(mgr, "is_alive", lambda: True)
    monkeypatch.setattr(mgr, "_apply_mode_model_if_needed", lambda *args, **kwargs: None)

    def fake_rpc(method: str, params: dict, timeout: float = 25.0):
        if method == "session/new":
            return {"sessionId": "agy-new-002"}
        if method == "session/close":
            return {}
        raise AssertionError(f"Unexpected ACP RPC: {method}")

    monkeypatch.setattr(mgr, "_rpc_call", fake_rpc)

    res = mgr.rollback_managed("agy-old-001", message_id="u-2", mode="before", in_place=True)
    assert res["ok"] is True
    assert res["rollback_mode"] == "handoff_replay"
    assert res["new_work_id"] == "agy-new-002"
    assert res["prefill_text"] == "按错误的思路B展开"
    assert res["kept_messages"] == 2
    assert res["dropped_messages"] == 2
    assert store.get("agy-old-001") is None
    assert store.get("agy-new-002") is not None

    new_w = mgr._workers["agy-new-002"]
    assert "<ROLLBACK_CONTEXT>" in new_w._pending_rollback_context
    assert "架构A结论如下" in new_w._pending_rollback_context
    assert "错误思路B" not in new_w._pending_rollback_context

    # Next prompt lazily injects <ROLLBACK_CONTEXT> into ACP payload while keeping UI bubble clean
    captured_blocks: list[list[dict]] = []

    def fake_run_prompt_turn(session_id, prompt_blocks, *args, **kwargs):
        captured_blocks.append(list(prompt_blocks))

    monkeypatch.setattr(mgr, "_run_prompt_turn", fake_run_prompt_turn)
    mgr.send_prompt("agy-new-002", "改按正确思路C继续")

    # Wait briefly for background thread started by send_prompt to capture args
    import time

    deadline = time.monotonic() + 2.0
    while not captured_blocks and time.monotonic() < deadline:
        time.sleep(0.02)

    assert captured_blocks, "Expected _run_prompt_turn to receive prompt blocks"
    sent_text = captured_blocks[0][0]["text"]
    assert sent_text.startswith("<ROLLBACK_CONTEXT>")
    assert "改按正确思路C继续" in sent_text
    assert new_w.messages[-1].text == "改按正确思路C继续"
    assert new_w._pending_rollback_context == ""

    # UTF-8 tail truncation stays valid UTF-8 and bounded
    huge_msgs = [
        ChatMessage(id=f"m-{i}", role="user" if i % 2 == 0 else "assistant", text="中文上下文数据" * 800)
        for i in range(12)
    ]
    ctx = build_rollback_replay_context(huge_msgs, max_bytes=9000)
    assert "<ROLLBACK_CONTEXT>" in ctx
    assert len(ctx.encode("utf-8")) < 10_000


def test_daemon_capabilities_and_rollback_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store = _make_store(tmp_path, monkeypatch)
    monkeypatch.setattr(daemon_mod.daemon_runtime, "store", store)
    monkeypatch.setattr(daemon_mod.daemon_runtime, "broadcast_now", lambda: None)

    client = TestClient(daemon_mod.app)

    r_cap = client.get("/api/engines/capabilities")
    assert r_cap.status_code == 200
    body = r_cap.json()
    assert body["ok"] is True
    assert set(body["engines"].keys()) == set(ALL_ENGINE_NAMES)
    assert body["engines"]["codex"]["rollback_mode"] == "native_turn_fork"

    # Unknown work_id -> 404
    r_404 = client.post("/api/managed/does-not-exist/rollback", json={"message_id": "m1"})
    assert r_404.status_code == 404

    # Manual task -> 400
    manual = store.create_manual_task("纯手动任务")
    r_manual = client.post(f"/api/managed/{manual.work_id}/rollback", json={"message_id": "m1"})
    assert r_manual.status_code == 400

    # Busy worker -> 409; valid worker -> 200
    rec = store.register_managed(work_id="codex-api-1", cwd=str(tmp_path), title="API Test", source_type="codex")

    class _FakeBackend:
        def rollback_managed(self, work_id, **kwargs):
            if kwargs.get("message_id") == "busy":
                raise WorkerBusy("忙碌中")
            return {"ok": True, "old_work_id": work_id, "new_work_id": "codex-api-2", "rollback_mode": "native_turn_fork"}

    monkeypatch.setattr(daemon_mod.daemon_runtime, "backend_for", lambda wid: _FakeBackend())

    r_409 = client.post(f"/api/managed/{rec.work_id}/rollback", json={"message_id": "busy"})
    assert r_409.status_code == 409

    r_200 = client.post(f"/api/managed/{rec.work_id}/rollback", json={"message_id": "a-1", "in_place": True})
    assert r_200.status_code == 200
    assert r_200.json()["new_work_id"] == "codex-api-2"


def test_rollback_context_strip_and_expand_prevents_nesting():
    from zhongling.engine_base import expand_rollback_context_messages, strip_rollback_context
    from zhongling.swarm import _clean_user_text

    hist = [
        ChatMessage(id="u-1", role="user", text="第一轮需求"),
        ChatMessage(id="a-1", role="assistant", text="第一轮回答"),
    ]
    ctx = build_rollback_replay_context(hist)
    combined = ctx + "第二轮新指令"

    assert strip_rollback_context(combined) == "第二轮新指令"
    assert _clean_user_text(f"<USER_REQUEST>\n{combined}\n</USER_REQUEST>") == "第二轮新指令"

    expanded = expand_rollback_context_messages(
        [
            ChatMessage(id="u-new", role="user", text=combined),
            ChatMessage(id="a-new", role="assistant", text="收到第二轮"),
        ]
    )
    assert [(m.role, m.text) for m in expanded] == [
        ("user", "第一轮需求"),
        ("assistant", "第一轮回答"),
        ("user", "第二轮新指令"),
        ("assistant", "收到第二轮"),
    ]

    # Re-serializing must never nest <ROLLBACK_CONTEXT>
    re_ctx = build_rollback_replay_context([ChatMessage(id="u-raw", role="user", text=combined)])
    assert re_ctx.count("<ROLLBACK_CONTEXT>") == 1
    assert "第二轮新指令" in re_ctx
