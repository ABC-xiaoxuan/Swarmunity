"""Tests for Codex Goal mode RPCs, notifications, and daemon endpoints."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from unittest import mock

import pytest
from fastapi import HTTPException

from zhongling.codex_backend import CodexSwarmBackend, _CodexWorkerRuntime, _normalize_thread_goal
from zhongling.models import ManagedRecord


def test_codex_goal_rpc_and_notifications(tmp_path: Path):
    backend = CodexSwarmBackend.__new__(CodexSwarmBackend)
    backend._lock = threading.RLock()
    backend._available_models = []
    backend._available_modes = []
    backend._notify = lambda force=False: None  # type: ignore[method-assign]
    backend._ensure_worker_connected = lambda sid: backend._workers[sid]  # type: ignore[method-assign]

    rec = ManagedRecord(work_id="th-1", source_type="codex", cwd=str(tmp_path))
    w = _CodexWorkerRuntime("th-1", str(tmp_path), rec)
    w.connected = True
    backend._workers = {"th-1": w}

    seen: list[tuple[str, dict]] = []

    def _fake_rpc(method: str, params: dict, timeout: float = 15.0):
        seen.append((method, dict(params)))
        if method == "thread/goal/set":
            return {
                "goal": {
                    "threadId": "th-1",
                    "objective": params.get("objective", "ship goal"),
                    "status": params.get("status", "active"),
                    "tokenBudget": params.get("tokenBudget"),
                    "tokensUsed": 1200,
                    "timeUsedSeconds": 45,
                    "createdAt": 100,
                    "updatedAt": 145,
                }
            }
        if method == "thread/goal/get":
            return {"goal": None}
        return {}

    backend._rpc_call = _fake_rpc  # type: ignore[method-assign]

    g = backend.set_goal("th-1", objective="Finish refactor", status="active", token_budget=500000)
    assert g is not None
    assert g["objective"] == "Finish refactor"
    assert g["token_budget"] == 500000
    assert seen[-1] == (
        "thread/goal/set",
        {
            "threadId": "th-1",
            "origin": "user",
            "objective": "Finish refactor",
            "status": "active",
            "tokenBudget": 500000,
        },
    )
    assert w.to_state([], []).goal == g

    # Live notification with threadId nested inside params["goal"]
    backend._handle_notification(
        "thread/goal/updated",
        {
            "goal": {
                "threadId": "th-1",
                "objective": "Finish refactor",
                "status": "paused",
                "tokenBudget": 500000,
                "tokensUsed": 8800,
                "timeUsedSeconds": 120,
                "createdAt": 100,
                "updatedAt": 220,
            }
        },
    )
    assert w.goal is not None and w.goal["status"] == "paused" and w.goal["tokens_used"] == 8800

    backend._handle_notification("thread/goal/cleared", {"threadId": "th-1"})
    assert w.goal is None

    backend.clear_goal("th-1")
    assert seen[-1] == ("thread/goal/clear", {"threadId": "th-1", "origin": "user"})
    assert _normalize_thread_goal(None) is None


def test_daemon_goal_routes_reject_non_codex(monkeypatch, tmp_path: Path):
    import zhongling.daemon as daemon

    runtime = mock.Mock()
    runtime.store.get.return_value = ManagedRecord(work_id="agy-1", source_type="agy", cwd=str(tmp_path))
    monkeypatch.setattr(daemon, "daemon_runtime", runtime)

    with pytest.raises(HTTPException) as ei:
        asyncio.run(daemon.set_managed_goal("agy-1", daemon.CodexGoalSetReq(objective="test")))
    assert ei.value.status_code == 400
