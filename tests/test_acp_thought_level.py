from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from zhongling.handoff import HandoffManager
from zhongling.models import ManagedRecord
from zhongling.store import ManagedStore
from zhongling.swarm import (
    OpenCodeSwarmBackend,
    SwarmManager,
    _WorkerRuntime,
    split_legacy_model_effort,
)


def _make_store(tmp_path: Path, monkeypatch) -> ManagedStore:
    import zhongling.store as store_mod

    monkeypatch.setattr(store_mod, "MANAGED_DIR", tmp_path / "managed")
    monkeypatch.setattr(store_mod, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(store_mod, "JOURNAL_PATH", tmp_path / "journal.log")
    (tmp_path / "managed").mkdir(parents=True, exist_ok=True)
    return ManagedStore()


def _agy_v164_config_options(
    model: str = "gemini-4-neon",
    thought_level: str | None = "high",
    efforts: list[dict[str, str]] | None = None,
    mode: str = "default",
) -> list[dict[str, Any]]:
    opts: list[dict[str, Any]] = [
        {
            "id": "model",
            "name": "Model",
            "category": "model",
            "type": "select",
            "currentValue": model,
            "options": [
                {"value": "gemini-4-neon", "name": "Gemini Neon"},
                {"value": "gemini-4-carbon", "name": "Gemini Carbon"},
                {"value": "gemini-pro-orchestrator-neon", "name": "Orchestrator (Neon)"},
                {"value": "claude-opus-5-5", "name": "Claude Opus 5.5"},
            ],
        }
    ]
    if thought_level is not None:
        eff_list = efforts if efforts is not None else [
            {"value": "low", "name": "Low"},
            {"value": "medium", "name": "Medium"},
            {"value": "high", "name": "High"},
            {"value": "xhigh", "name": "Extra"},
        ]
        opts.append(
            {
                "id": "thought_level",
                "name": "Thinking Level",
                "category": "thought_level",
                "type": "select",
                "currentValue": thought_level,
                "options": eff_list,
            }
        )
    opts.append(
        {
            "id": "mode",
            "name": "Mode",
            "category": "mode",
            "type": "select",
            "currentValue": mode,
            "options": [
                {"value": "default", "name": "Default"},
                {"value": "auto", "name": "Auto"},
                {"value": "plan", "name": "Plan"},
            ],
        }
    )
    return opts


def test_split_legacy_model_effort_compat():
    base_catalog = {"gemini-4-neon", "claude-opus-5-5", "gemini-pro-orchestrator-neon"}
    assert split_legacy_model_effort("gemini-4-neon-high", base_catalog) == ("gemini-4-neon", "high")
    assert split_legacy_model_effort("gemini-4-neon-xhigh", base_catalog) == ("gemini-4-neon", "xhigh")
    assert split_legacy_model_effort("claude-opus-5-5-medium", base_catalog) == ("claude-opus-5-5", "medium")
    # Non-effort suffix model stays untouched
    assert split_legacy_model_effort("gemini-pro-orchestrator-neon", base_catalog) == (
        "gemini-pro-orchestrator-neon",
        None,
    )
    # Legacy agy (< 1.6.4) where suffixed IDs ARE in available_models: must NOT split
    legacy_catalog = {"gemini-4-neon-high", "gemini-4-neon-low"}
    assert split_legacy_model_effort("gemini-4-neon-high", legacy_catalog) == ("gemini-4-neon-high", None)


def test_agy_v164_capture_session_meta_parses_config_options_and_thought_level(tmp_path: Path, monkeypatch):
    store = _make_store(tmp_path, monkeypatch)
    mgr = SwarmManager(store, engine="agy")

    rec = store.register_managed(
        work_id="s-agy-1",
        cwd=str(tmp_path),
        title="AGY v1.6.4",
        source_type="agy",
    )
    w = _WorkerRuntime("s-agy-1", str(tmp_path), rec)

    session_new_res = {
        "sessionId": "s-agy-1",
        "models": {
            "currentModelId": "gemini-4-neon-high",
            "availableModels": [
                {"modelId": "gemini-4-neon-high", "name": "Gemini Neon (High)"},
                {"modelId": "gemini-4-neon-xhigh", "name": "Gemini Neon (XHigh)"},
                {"modelId": "claude-opus-5-5-medium", "name": "Claude Opus 5.5 (Medium)"},
            ],
        },
        "configOptions": _agy_v164_config_options(model="gemini-4-neon", thought_level="high"),
    }

    mgr._capture_session_meta(w, session_new_res)

    # Must use the 4 base models from configOptions (NOT overwritten by legacy suffixed models)
    assert [m["id"] for m in w.available_models] == [
        "gemini-4-neon",
        "gemini-4-carbon",
        "gemini-pro-orchestrator-neon",
        "claude-opus-5-5",
    ]
    assert [e["id"] for e in w.available_efforts] == ["low", "medium", "high", "xhigh"]
    assert w.model == "gemini-4-neon"
    assert w.reasoning_effort == "high"
    assert w._effort_config_id == "thought_level"
    assert w._applied_effort == "high"

    state = w.to_state()
    assert state.reasoning_effort == "high"
    assert [e["id"] for e in state.available_efforts] == ["low", "medium", "high", "xhigh"]


def test_model_switch_dynamically_updates_and_clears_thought_level(tmp_path: Path, monkeypatch):
    store = _make_store(tmp_path, monkeypatch)
    mgr = SwarmManager(store, engine="agy")
    mgr.is_alive = lambda: True  # type: ignore[method-assign]

    rec = store.register_managed(work_id="s-switch", cwd=str(tmp_path), title="Switch Test", source_type="agy")
    w = _WorkerRuntime("s-switch", str(tmp_path), rec)
    w.connected = True
    w.status = "idle"
    mgr._workers["s-switch"] = w

    mgr._capture_session_meta(w, {"configOptions": _agy_v164_config_options("gemini-4-neon", "xhigh")})
    assert [e["id"] for e in w.available_efforts] == ["low", "medium", "high", "xhigh"]
    assert len(mgr.get_efforts_catalog()) == 4

    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_rpc(method: str, params: dict[str, Any], timeout: float | None = 30.0, **kwargs):
        calls.append((method, dict(params)))
        if method == "session/set_config_option" and params["configId"] == "model":
            val = params["value"]
            if val == "claude-opus-5-5":
                return {
                    "configOptions": _agy_v164_config_options(
                        model="claude-opus-5-5",
                        thought_level="medium",
                        efforts=[
                            {"value": "low", "name": "Low"},
                            {"value": "medium", "name": "Medium"},
                            {"value": "high", "name": "High"},
                        ],
                    )
                }
            if val == "gemini-pro-orchestrator-neon":
                return {
                    "configOptions": _agy_v164_config_options(
                        model="gemini-pro-orchestrator-neon",
                        thought_level=None,
                    )
                }
        if method == "session/set_config_option" and params["configId"] == "thought_level":
            return {
                "configOptions": _agy_v164_config_options(
                    model=w._applied_model or "claude-opus-5-5",
                    thought_level=params["value"],
                    efforts=[
                        {"value": "low", "name": "Low"},
                        {"value": "medium", "name": "Medium"},
                        {"value": "high", "name": "High"},
                    ],
                )
            }
        return {}

    mgr._rpc_call = fake_rpc  # type: ignore[method-assign]

    # 1) Switch to Claude with previous xhigh request -> gracefully downgrades xhigh -> high
    mgr._apply_mode_model_if_needed(w, "default", "claude-opus-5-5", reasoning_effort="xhigh")
    assert ("session/set_config_option", {"sessionId": "s-switch", "configId": "model", "value": "claude-opus-5-5"}) in calls
    assert ("session/set_config_option", {"sessionId": "s-switch", "configId": "thought_level", "value": "high"}) in calls
    assert [e["id"] for e in w.available_efforts] == ["low", "medium", "high"]
    assert w.reasoning_effort == "high"
    # Manager catalog preserves full 4-option list so new sessions still see xhigh
    assert [e["id"] for e in mgr.get_efforts_catalog()] == ["low", "medium", "high", "xhigh"]

    # 2) Switch to Orchestrator -> thought_level removed from configOptions -> efforts cleared
    calls.clear()
    mgr._apply_mode_model_if_needed(w, "default", "gemini-pro-orchestrator-neon", reasoning_effort="high")
    assert w.model == "gemini-pro-orchestrator-neon"
    assert w.available_efforts == []
    assert w._effort_config_id is None
    assert w.reasoning_effort is None
    # Must NOT send thought_level RPC when model removed thought_level
    assert not any(p.get("configId") == "thought_level" for _, p in calls)


def test_legacy_persisted_suffixed_model_resumes_cleanly_on_agy_v164(tmp_path: Path, monkeypatch):
    store = _make_store(tmp_path, monkeypatch)
    mgr = SwarmManager(store, engine="agy")

    # Old persisted record had suffixed model and no reasoning_effort field
    rec = store.register_managed(
        work_id="s-legacy",
        cwd=str(tmp_path),
        title="Legacy Session",
        model="claude-opus-5-5-low",
        source_type="agy",
    )
    w = _WorkerRuntime("s-legacy", str(tmp_path), rec)
    mgr._capture_session_meta(w, {"configOptions": _agy_v164_config_options("gemini-4-neon", "high")})

    # Automatically normalized to base model + inferred effort
    assert w.model == "claude-opus-5-5"
    assert w.reasoning_effort == "low"

    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_rpc(method: str, params: dict[str, Any], timeout: float | None = 30.0, **kwargs):
        calls.append((method, dict(params)))
        if method == "session/set_config_option" and params["configId"] == "model":
            return {
                "configOptions": _agy_v164_config_options(
                    model=params["value"],
                    thought_level="medium",
                    efforts=[
                        {"value": "low", "name": "Low"},
                        {"value": "medium", "name": "Medium"},
                        {"value": "high", "name": "High"},
                    ],
                )
            }
        return {}

    mgr._rpc_call = fake_rpc  # type: ignore[method-assign]
    mgr._apply_mode_model_if_needed(w, "default", "claude-opus-5-5-low", reasoning_effort=None)

    assert calls[0] == (
        "session/set_config_option",
        {"sessionId": "s-legacy", "configId": "model", "value": "claude-opus-5-5"},
    )
    assert calls[1] == (
        "session/set_config_option",
        {"sessionId": "s-legacy", "configId": "thought_level", "value": "low"},
    )
    assert w.model == "claude-opus-5-5"
    assert w.reasoning_effort == "low"


def test_opencode_acp_supports_thought_level_when_advertised(tmp_path: Path, monkeypatch):
    store = _make_store(tmp_path, monkeypatch)
    backend = OpenCodeSwarmBackend(store, cache_path=tmp_path / "oc_cache.json")
    rec = store.register_managed(work_id="oc-1", cwd=str(tmp_path), title="OC", source_type="opencode")
    w = _WorkerRuntime("oc-1", str(tmp_path), rec)

    backend._capture_session_meta(
        w,
        {
            "configOptions": [
                {
                    "id": "model",
                    "category": "model",
                    "currentValue": "anthropic/claude-sonnet-5",
                    "options": [{"value": "anthropic/claude-sonnet-5", "name": "Claude Sonnet 5"}],
                },
                {
                    "id": "reasoning_effort",
                    "category": "thought_level",
                    "currentValue": "medium",
                    "options": [
                        {"value": "low", "name": "Low"},
                        {"value": "medium", "name": "Medium"},
                        {"value": "high", "name": "High"},
                    ],
                },
            ]
        },
    )
    assert [e["id"] for e in w.available_efforts] == ["low", "medium", "high"]
    assert w._effort_config_id == "reasoning_effort"

    calls: list[dict[str, Any]] = []

    def fake_rpc(method: str, params: dict[str, Any], timeout: float | None = 30.0, **kwargs):
        calls.append({"method": method, "params": dict(params)})
        return {}

    backend._rpc_call = fake_rpc  # type: ignore[method-assign]
    backend._apply_mode_model_if_needed(w, "build", "anthropic/claude-sonnet-5", reasoning_effort="high")
    assert calls[-1] == {
        "method": "session/set_config_option",
        "params": {"sessionId": "oc-1", "configId": "reasoning_effort", "value": "high"},
    }


def test_daemon_memory_patch_and_snapshot_propagate_acp_thought_level(tmp_path: Path, monkeypatch):
    import zhongling.daemon as daemon_mod

    store = _make_store(tmp_path, monkeypatch)
    rt = daemon_mod.DaemonRuntime()
    rt.store = store
    rt.swarm = SwarmManager(store, engine="agy")
    rt.swarm.is_alive = lambda: True  # type: ignore[method-assign]

    rec = store.register_managed(work_id="agy-live", cwd=str(tmp_path), title="Live AGY", source_type="agy")
    w = _WorkerRuntime("agy-live", str(tmp_path), rec)
    w.connected = True
    w.status = "idle"
    rt.swarm._workers["agy-live"] = w
    rt.swarm._capture_session_meta(w, {"configOptions": _agy_v164_config_options("gemini-4-neon", "high")})

    rpc_calls: list[tuple[str, dict[str, Any]]] = []

    def fake_rpc(method: str, params: dict[str, Any], timeout: float | None = 30.0, **kwargs):
        rpc_calls.append((method, dict(params)))
        if method == "session/set_config_option" and params["configId"] == "thought_level":
            return {"configOptions": _agy_v164_config_options("gemini-4-neon", params["value"])}
        if method == "session/set_config_option" and params["configId"] == "model":
            if params["value"] == "gemini-pro-orchestrator-neon":
                return {"configOptions": _agy_v164_config_options("gemini-pro-orchestrator-neon", None)}
        return {}

    rt.swarm._rpc_call = fake_rpc  # type: ignore[method-assign]
    monkeypatch.setattr(daemon_mod, "daemon_runtime", rt)

    client = TestClient(daemon_mod.app)

    # 1) Snapshot exposes available_efforts & worker.available_efforts
    snap = client.get("/api/snapshot").json()
    assert [e["id"] for e in snap["available_efforts"]] == ["low", "medium", "high", "xhigh"]
    item = next(i for i in snap["items"] if i["work_id"] == "agy-live")
    assert item["reasoning_effort"] == "high"
    assert [e["id"] for e in item["worker"]["available_efforts"]] == ["low", "medium", "high", "xhigh"]

    # 2) PATCH /memory updates reasoning_effort live via session/set_config_option
    r_patch = client.patch("/api/managed/agy-live/memory", json={"reasoning_effort": "xhigh"})
    assert r_patch.status_code == 200
    assert r_patch.json()["reasoning_effort"] == "xhigh"
    assert (
        "session/set_config_option",
        {"sessionId": "agy-live", "configId": "thought_level", "value": "xhigh"},
    ) in rpc_calls

    # 3) PATCH /memory switching model to Orchestrator clears available_efforts & persisted effort
    r_orch = client.patch("/api/managed/agy-live/memory", json={"model": "gemini-pro-orchestrator-neon"})
    assert r_orch.status_code == 200
    assert r_orch.json()["reasoning_effort"] is None
    snap2 = client.get("/api/snapshot").json()
    item2 = next(i for i in snap2["items"] if i["work_id"] == "agy-live")
    assert item2["worker"]["available_efforts"] == []


def test_handoff_effort_inheritance_and_cross_engine_override(tmp_path: Path):
    created_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/snapshot":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "work_id": "agy-old",
                            "source_type": "agy",
                            "title": "Old AGY",
                            "project": "Demo",
                            "cwd": str(tmp_path),
                            "state": "waiting_input",
                            "model": "gemini-4-neon",
                            "mode": "auto",
                            "reasoning_effort": "xhigh",
                            "message_count": 4,
                            "worker": {"status": "idle", "model": "gemini-4-neon", "mode": "auto", "reasoning_effort": "xhigh"},
                            "memory": {"auto_approve": True, "priority": "normal", "ideas": [], "reasoning_effort": "xhigh"},
                        }
                    ]
                },
            )
        if path.endswith("/messages"):
            return httpx.Response(
                200,
                json={"messages": [{"id": "m1", "role": "user", "text": "hello"}], "total": 1},
            )
        if path == "/api/managed/new":
            import json as _json

            payload = _json.loads(request.content.decode("utf-8"))
            created_payloads.append(payload)
            return httpx.Response(200, json={"work_id": f"new-{len(created_payloads)}"})
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(handler)
    mgr = HandoffManager(
        lambda: "http://mock.local",
        handoffs_dir=tmp_path / "handoffs",
        poll_interval_sec=0.05,
        client_factory=lambda: httpx.Client(transport=transport),
    )

    # Case 1: Same-engine agy -> agy without target_effort inherits xhigh
    j1 = mgr.start_handoff("agy-old", direct_fallback=True, wait_timeout=2.0)
    for _ in range(100):
        cur = mgr.get_job(j1["job_id"])
        if cur and cur["status"] in ("done", "error"):
            break
        time.sleep(0.02)
    assert mgr.get_job(j1["job_id"])["status"] == "done"
    assert created_payloads[-1]["engine"] == "agy"
    assert created_payloads[-1]["reasoning_effort"] == "xhigh"

    # Case 2: Cross-engine agy -> codex without target_effort does NOT leak agy effort
    j2 = mgr.start_handoff("agy-old", target_engine="codex", direct_fallback=True, wait_timeout=2.0)
    for _ in range(100):
        cur = mgr.get_job(j2["job_id"])
        if cur and cur["status"] in ("done", "error"):
            break
        time.sleep(0.02)
    assert mgr.get_job(j2["job_id"])["status"] == "done"
    assert created_payloads[-1]["engine"] == "codex"
    assert "reasoning_effort" not in created_payloads[-1]

    # Case 3: Cross-engine agy -> codex WITH explicit target_effort="medium" passes it through
    j3 = mgr.start_handoff("agy-old", target_engine="codex", target_effort="medium", direct_fallback=True, wait_timeout=2.0)
    for _ in range(100):
        cur = mgr.get_job(j3["job_id"])
        if cur and cur["status"] in ("done", "error"):
            break
        time.sleep(0.02)
    assert mgr.get_job(j3["job_id"])["status"] == "done"
    assert created_payloads[-1]["engine"] == "codex"
    assert created_payloads[-1]["reasoning_effort"] == "medium"

    # Case 4: Same-engine agy -> agy WITH explicit target_effort="low" overrides inherited xhigh
    j4 = mgr.start_handoff("agy-old", target_engine="agy", target_effort="low", direct_fallback=True, wait_timeout=2.0)
    for _ in range(100):
        cur = mgr.get_job(j4["job_id"])
        if cur and cur["status"] in ("done", "error"):
            break
        time.sleep(0.02)
    assert mgr.get_job(j4["job_id"])["status"] == "done"
    assert created_payloads[-1]["engine"] == "agy"
    assert created_payloads[-1]["reasoning_effort"] == "low"


def test_legacy_agy_adaptive_efforts_hidden_until_acp_advertises_thought_level(tmp_path: Path, monkeypatch):
    """Legacy agy (< 1.6.4) with suffixed models and no thought_level must never expose bogus effort options,
    while agy 1.6.4 populates available_efforts automatically as soon as ACP returns configOptions."""
    store = _make_store(tmp_path, monkeypatch)
    mgr = SwarmManager(store, engine="agy")

    # 1) Fresh manager before ACP connects starts with empty efforts catalog (no bogus dropdown on legacy agy)
    assert mgr.get_efforts_catalog() == []

    # 2) Legacy agy returning suffixed models without configOptions keeps efforts empty
    rec_legacy = store.register_managed(
        work_id="agy-legacy-1",
        cwd=str(tmp_path),
        title="Legacy AGY",
        source_type="agy",
    )
    w_legacy = _WorkerRuntime("agy-legacy-1", str(tmp_path), rec_legacy)
    mgr._capture_session_meta(
        w_legacy,
        {
            "sessionId": "agy-legacy-1",
            "models": {
                "currentModelId": "gemini-4-neon-high",
                "availableModels": [
                    {"modelId": "gemini-4-neon-high", "name": "Gemini Neon (High)"},
                    {"modelId": "gemini-4-neon-low", "name": "Gemini Neon (Low)"},
                    {"modelId": "claude-opus-5-5-medium", "name": "Claude Opus 5.5 (Medium)"},
                ],
            },
        },
    )
    assert mgr.get_efforts_catalog() == []
    assert w_legacy.available_efforts == []
    assert w_legacy.model == "gemini-4-neon-high"
    assert w_legacy.reasoning_effort is None

    # 3) Legacy agy returning configOptions with suffixed models and NO thought_level also clears catalog
    mgr._available_efforts = [{"id": "high", "name": "High"}]
    mgr._capture_session_meta(
        w_legacy,
        {
            "sessionId": "agy-legacy-1",
            "configOptions": [
                {
                    "id": "model",
                    "category": "model",
                    "currentValue": "gemini-4-neon-high",
                    "options": [
                        {"value": "gemini-4-neon-high", "name": "Gemini Neon (High)"},
                        {"value": "gemini-4-neon-low", "name": "Gemini Neon (Low)"},
                    ],
                }
            ],
        },
    )
    assert mgr.get_efforts_catalog() == []
    assert w_legacy.available_efforts == []

    # 4) Modern agy 1.6.4 returning base models + thought_level immediately populates both worker & catalog
    rec_new = store.register_managed(
        work_id="agy-v164-1",
        cwd=str(tmp_path),
        title="Modern AGY",
        source_type="agy",
    )
    w_new = _WorkerRuntime("agy-v164-1", str(tmp_path), rec_new)
    mgr._capture_session_meta(w_new, {"configOptions": _agy_v164_config_options("gemini-4-neon", "high")})
    assert [e["id"] for e in w_new.available_efforts] == ["low", "medium", "high", "xhigh"]
    assert [e["id"] for e in mgr.get_efforts_catalog()] == ["low", "medium", "high", "xhigh"]


def test_resumed_agy_worker_without_config_options_still_switches_model_via_set_config_option(
    tmp_path: Path, monkeypatch
):
    """Regression test: when session/load of an older session with an expired model omits configOptions
    (leaving w._model_config_id=None and w.available_models=[]), switching models must still try
    session/set_config_option('model') first so agy >= 1.6.4 recovers and hydrates configOptions."""
    store = _make_store(tmp_path, monkeypatch)
    mgr = SwarmManager(store, engine="agy")
    mgr.is_alive = lambda: True  # type: ignore[method-assign]

    rec = store.register_managed(
        work_id="agy-resumed-old",
        cwd=str(tmp_path),
        title="Old Resumed",
        source_type="agy",
    )
    w = _WorkerRuntime("agy-resumed-old", str(tmp_path), rec)
    w.connected = True
    w.status = "idle"
    mgr._workers["agy-resumed-old"] = w
    # Simulate session/load returning only modes (no configOptions, no models)
    mgr._capture_session_meta(
        w,
        {
            "modes": {
                "currentModeId": "default",
                "availableModes": [{"id": "default", "name": "Default"}],
            }
        },
    )
    assert w._model_config_id is None
    assert w.available_models == []

    rpc_calls: list[tuple[str, dict[str, Any]]] = []

    def fake_rpc(method: str, params: dict[str, Any], timeout: float | None = 30.0, **kwargs):
        rpc_calls.append((method, dict(params)))
        if method == "session/set_config_option" and params["configId"] == "model":
            return {"configOptions": _agy_v164_config_options(params["value"], "high")}
        if method == "session/set_config_option" and params["configId"] == "thought_level":
            return {"configOptions": _agy_v164_config_options(w.model or "gemini-4-neon", params["value"])}
        raise RuntimeError(f"Unexpected RPC {method}")

    mgr._rpc_call = fake_rpc  # type: ignore[method-assign]
    mgr.update_worker_config("agy-resumed-old", model="gemini-4-neon", reasoning_effort="xhigh")

    assert (
        "session/set_config_option",
        {"sessionId": "agy-resumed-old", "configId": "model", "value": "gemini-4-neon"},
    ) in rpc_calls
    assert (
        "session/set_config_option",
        {"sessionId": "agy-resumed-old", "configId": "thought_level", "value": "xhigh"},
    ) in rpc_calls
    assert w.model == "gemini-4-neon"
    assert w._model_config_id == "model"
    assert len(w.available_models) == 4
    assert w.reasoning_effort == "xhigh"

    # Resetting model to "" clears persisted model to None cleanly
    cleared = store.patch_record("agy-resumed-old", {"model": ""})
    assert cleared is not None and cleared.model is None


