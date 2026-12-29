from __future__ import annotations

import asyncio
import json
import threading
import unittest.mock as mock
from pathlib import Path
from typing import Any

import httpx
import pytest

from zhongling import codex_backend as backend
from zhongling import daemon
from zhongling import ui_server
from zhongling.group_turns import WorkerBusy
from zhongling.plugins import PluginManager
from zhongling.store import ManagedStore


SID = "01234567-89ab-cdef-0123-456789abcdef"


def _make_codex_backend(work_ids: list[str] | None = None) -> backend.CodexSwarmBackend:
    ids = work_ids or [SID]
    records = {wid: backend.ManagedRecord(work_id=wid, source_type="codex", title=wid[:6]) for wid in ids}
    store = mock.Mock()
    store.list_managed.return_value = list(records.values())
    store.get.side_effect = lambda wid: records.get(wid)
    mgr = backend.CodexSwarmBackend(store)
    mgr.ensure_started = mock.Mock()
    mgr.is_alive = mock.Mock(return_value=True)
    mgr._rpc_call = mock.Mock()
    return mgr


# --- Item 1: On-demand tool details (never broadcast, scoped, no-store) ---


def test_tool_details_are_scoped_and_not_broadcast(monkeypatch: pytest.MonkeyPatch):
    client = _make_codex_backend(["a", "b"])
    runtime = mock.Mock(codex=client)
    runtime.is_codex.side_effect = lambda wid: wid in ("a", "b")
    monkeypatch.setattr(daemon, "daemon_runtime", runtime)

    prefix = "python " + "x" * 250 + "\n"
    base = {"threadId": "a", "turnId": "t"}
    client._handle_notification("turn/started", {"threadId": "a", "turn": {"id": "t"}})
    for call_id in ("first", "second"):
        item = {"type": "commandExecution", "id": call_id, "command": prefix + "end-" + call_id}
        client._handle_notification("item/started", dict(base, item=item))

    # Status-only completion must preserve the original command text
    client._handle_notification(
        "item/completed",
        dict(base, item={"type": "commandExecution", "id": "first"}),
    )
    state = client.get_worker_state("a")
    assert state is not None
    assert state.status_tool_id == "first"
    assert len(state.streaming_message.tools) == 2
    assert state.streaming_message.tools[0]["has_detail"] is True
    assert "end-first" not in state.model_dump_json()
    assert "tool_details" not in state.streaming_message.model_dump()

    resp = asyncio.run(daemon.get_managed_tool_detail("a", "first"))
    assert json.loads(resp.body)["text"] == "执行命令: " + prefix + "end-first"
    assert resp.headers["cache-control"] == "no-store"

    with pytest.raises(daemon.HTTPException) as err:
        asyncio.run(daemon.get_managed_tool_detail("b", "first"))
    assert err.value.status_code == 404

    # Details remain retrievable after turn/completed moves streaming_message into messages
    client._handle_notification("turn/completed", {"threadId": "a", "turn": {"id": "t", "status": "completed"}})
    assert client.get_tool_detail("a", "second").endswith("end-second")
    assert client.get_worker_state("a").status_tool_id is None
    assert "end-second" not in client.get_messages("a")[-1].model_dump_json()


def test_history_preserves_full_command_and_short_queries():
    command = "echo " + "a" * 2048 + "\n<literal>"
    items = [
        {"type": "commandExecution", "id": "long", "command": command},
        {"type": "webSearch", "id": "short", "query": "Swarmunity"},
    ]
    messages = backend._turns_to_messages([{"items": items}])
    msg = messages[0]
    assert msg.tool_details == {"long": "执行命令: " + command}
    assert msg.tools[0]["title"].endswith("…")
    assert msg.tools[0]["has_detail"] is True
    assert msg.tools[1]["title"] == "搜索: Swarmunity"
    assert not msg.tools[1].get("has_detail")
    assert "<literal>" not in msg.model_dump_json()


# --- Item 2: Default permission modes persisted in ManagedStore preferences ---


def test_preferences_default_modes_merge_and_persist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("zhongling.store.DATA_DIR", tmp_path)
    monkeypatch.setattr("zhongling.store.MANAGED_DIR", tmp_path / "managed")
    monkeypatch.setattr("zhongling.store.STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr("zhongling.store.JOURNAL_PATH", tmp_path / "journal.md")

    store = ManagedStore()
    p1 = store.update_preferences({"default_modes": {"codex": "workspace-write"}})
    assert p1["default_modes"] == {"codex": "workspace-write"}

    p2 = store.update_preferences({"default_modes": {"agy": "plan"}})
    assert p2["default_modes"] == {"codex": "workspace-write", "agy": "plan"}

    # Empty string removes override for that engine while preserving others
    p3 = store.update_preferences({"default_modes": {"agy": ""}})
    assert p3["default_modes"] == {"codex": "workspace-write"}

    store2 = ManagedStore()
    assert store2.get_preferences()["default_modes"] == {"codex": "workspace-write"}


# --- Item 6: Graceful Codex stdin EOF shutdown ---


def test_codex_shutdown_closes_stdin_and_blocks_restart():
    client = _make_codex_backend([SID])
    proc = mock.Mock()
    proc.poll.return_value = 0
    client._proc = proc
    client._workers[SID].connected = True

    client.shutdown()

    proc.stdin.close.assert_called_once()
    proc.wait.assert_called_once()
    proc.terminate.assert_not_called()
    assert not client._workers[SID].connected
    with pytest.raises(RuntimeError):
        backend.CodexSwarmBackend.ensure_started(client)


# --- Items 3/4/5: Lightweight generic extension points (default zero side effects) ---


def test_codex_wake_reloads_history_and_maps_writer_conflict_to_409(monkeypatch: pytest.MonkeyPatch):
    client = _make_codex_backend([SID])
    worker = client._workers[SID]
    worker.history_loaded = True
    worker.messages = [backend.ChatMessage(id="old", role="assistant", text="stale")]

    # Active writer conflict -> WorkerBusy -> HTTP 409 on daemon wake_managed
    runtime = mock.Mock()
    runtime.store = client._store
    runtime.backend_for.return_value = client
    monkeypatch.setattr(daemon, "daemon_runtime", runtime)
    client._rpc_call.side_effect = RuntimeError(f"Codex RPC Error: thread {SID} already has an active writer")
    with pytest.raises(daemon.HTTPException) as err:
        asyncio.run(daemon.wake_managed(SID))
    assert err.value.status_code == 409
    assert worker.status == "hibernated"

    # Successful wake reloads updated turns even if history_loaded was already True
    client._rpc_call.side_effect = None
    client._rpc_call.return_value = {
        "thread": {"id": SID, "turns": [{"items": [{"type": "agentMessage", "text": "fresh desktop turn"}]}]}
    }
    st = client.wake_worker(SID)
    assert st.connected is True
    assert worker.messages[-1].text == "fresh desktop turn"


def test_auto_wake_exclude_env_default_and_filtered(monkeypatch: pytest.MonkeyPatch):
    def _run_start(exclude_env: str | None) -> list[str]:
        if exclude_env is None:
            monkeypatch.delenv("SWARMUNITY_AUTO_WAKE_EXCLUDE", raising=False)
        else:
            monkeypatch.setenv("SWARMUNITY_AUTO_WAKE_EXCLUDE", exclude_env)
        monkeypatch.setenv("SWARMUNITY_AUTO_WAKE", "1")

        runtime = daemon.DaemonRuntime.__new__(daemon.DaemonRuntime)
        runtime.opencode = mock.Mock()
        runtime._restore_task = None
        runtime._restoring_awake = False
        runtime._restore_pending = []
        recs = {
            "agy-1": backend.ManagedRecord(work_id="agy-1", source_type="agy"),
            "cdx-1": backend.ManagedRecord(work_id="cdx-1", source_type="codex"),
        }
        runtime.store = mock.Mock()
        runtime.store.get.side_effect = lambda wid: recs.get(wid)
        runtime.load_awake_snapshot = mock.Mock(return_value=["agy-1", "cdx-1"])

        restored: list[str] = []

        async def _fake_restore(targets: list[str]) -> None:
            restored.extend(targets)

        runtime._restore_awake_sessions = _fake_restore  # type: ignore[method-assign]

        async def _go():
            await runtime.start()
            if runtime._restore_task is not None:
                await runtime._restore_task

        asyncio.run(_go())
        return restored

    # Default (unset): wakes both agy and codex (zero behavior change!)
    assert _run_start(None) == ["agy-1", "cdx-1"]
    # Opt-in exclude codex: wakes only agy
    assert _run_start("codex") == ["agy-1"]


def test_plugin_wake_conflict_and_dashboard_count_hooks_and_auto_cleanup(tmp_path: Path):
    pdir = tmp_path / "plugins" / "demo-hook"
    pdir.mkdir(parents=True)
    (pdir / "plugin.json").write_text(
        json.dumps(
            {
                "id": "demo-hook",
                "name": "Demo Hook",
                "version": "0.1.0",
                "backend": {"entry": "backend.py"},
            }
        ),
        encoding="utf-8",
    )
    (pdir / "backend.py").write_text(
        "\n".join(
            [
                "from pathlib import Path",
                "def register(router, ctx):",
                "    log_file = Path(ctx['plugin_data_dir']) / 'events.txt'",
                "    def _on_conflict(work_id, engine, detail):",
                "        return {'action': 'retry', 'max_wait_sec': 0.5, 'seen': work_id, 'cnt': ctx['get_dashboard_client_count']()}",
                "    def _on_dash(cnt):",
                "        log_file.write_text(str(cnt), encoding='utf-8')",
                "    ctx['register_wake_conflict_handler'](_on_conflict)",
                "    ctx['on_dashboard_clients_change'](_on_dash)",
            ]
        ),
        encoding="utf-8",
    )

    cur_clients = [2]
    mgr = PluginManager(
        plugins_dir=tmp_path / "plugins",
        data_dir=tmp_path / "data",
        dashboard_client_count_getter=lambda: cur_clients[0],
    )
    try:
        assert mgr.has_wake_conflict_handlers() is True
        res = mgr.run_wake_conflict_handlers(SID, engine="codex", detail="already has an active writer")
        assert res == {"action": "retry", "max_wait_sec": 0.5, "seen": SID, "cnt": 2}

        done_ev = threading.Event()
        log_file = tmp_path / "data" / "plugin_data" / "demo-hook" / "events.txt"
        mgr.notify_dashboard_clients_changed(0)
        for _ in range(40):
            if log_file.is_file() and log_file.read_text(encoding="utf-8") == "0":
                done_ev.set()
                break
            done_ev.wait(0.05)
        assert done_ev.is_set()

        # Disabling plugin automatically unregisters both hooks
        mgr.set_enabled("demo-hook", False)
        assert mgr.has_wake_conflict_handlers() is False
        assert mgr.run_wake_conflict_handlers(SID, engine="codex", detail="conflict") is None
    finally:
        mgr.shutdown()


def test_ui_server_wake_proxy_invokes_plugin_retry_and_reject(monkeypatch: pytest.MonkeyPatch):
    calls: list[str] = []

    class _FakeClient:
        def __init__(self, responses: list[httpx.Response]):
            self._responses = list(responses)

        async def post(self, url: str) -> httpx.Response:
            calls.append(url)
            return self._responses.pop(0)

    # Case 1: 409 -> plugin returns retry -> second call succeeds 200
    fake_mgr = mock.Mock()
    fake_mgr.has_wake_conflict_handlers.return_value = True
    fake_mgr.run_wake_conflict_handlers.return_value = {"action": "retry", "max_wait_sec": 1.0}
    monkeypatch.setattr(ui_server, "plugin_mgr", fake_mgr)
    monkeypatch.setattr(
        ui_server,
        "http_client",
        _FakeClient(
            [
                httpx.Response(409, json={"detail": "thread already has an active writer (Codex)"}),
                httpx.Response(200, json={"connected": True}, headers={"content-type": "application/json"}),
            ]
        ),
    )

    resp1 = asyncio.run(ui_server.wake_managed_proxy(SID))
    assert resp1.status_code == 200
    assert json.loads(resp1.body)["connected"] is True
    assert len(calls) == 2

    # Case 2: 409 -> plugin returns reject -> immediate 409 with plugin detail
    calls.clear()
    fake_mgr.run_wake_conflict_handlers.return_value = {"action": "reject", "detail": "桌面端正在执行"}
    monkeypatch.setattr(
        ui_server,
        "http_client",
        _FakeClient([httpx.Response(409, json={"detail": "active writer"})]),
    )
    resp2 = asyncio.run(ui_server.wake_managed_proxy(SID))
    assert resp2.status_code == 409
    assert json.loads(resp2.body)["detail"] == "桌面端正在执行"
    assert len(calls) == 1
