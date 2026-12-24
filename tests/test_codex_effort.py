from __future__ import annotations

import threading
from pathlib import Path

from zhongling.assistant_codex import AssistantCodexClient
from zhongling.codex_backend import CodexSwarmBackend, _CodexWorkerRuntime
from zhongling.models import ManagedRecord
from zhongling.store import ManagedStore


def test_store_persists_and_clears_reasoning_effort(tmp_path: Path, monkeypatch):
    import zhongling.store as store_mod

    monkeypatch.setattr(store_mod, "MANAGED_DIR", tmp_path / "managed")
    monkeypatch.setattr(store_mod, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(store_mod, "JOURNAL_PATH", tmp_path / "journal.log")
    (tmp_path / "managed").mkdir(parents=True, exist_ok=True)

    st = ManagedStore()
    rec = st.register_managed(
        work_id="codex-1",
        cwd=str(tmp_path),
        title="Test Codex",
        model="gpt-6.3-astra",
        mode="auto",
        reasoning_effort="xhigh",
        source_type="codex",
    )
    assert rec.reasoning_effort == "xhigh"

    updated = st.patch_record("codex-1", {"reasoning_effort": "high"})
    assert updated is not None and updated.reasoning_effort == "high"

    cleared = st.patch_record("codex-1", {"reasoning_effort": ""})
    assert cleared is not None and cleared.reasoning_effort is None


def test_codex_turn_start_forwards_effort_and_omits_when_empty(tmp_path: Path):
    backend = CodexSwarmBackend.__new__(CodexSwarmBackend)
    backend._lock = threading.RLock()
    backend._available_models = []
    backend._available_modes = []
    backend._notify = lambda force=False: None  # type: ignore[method-assign]
    backend.is_alive = lambda: True  # type: ignore[method-assign]

    rec = ManagedRecord(work_id="t1", source_type="codex", cwd=str(tmp_path), model="gpt-6.3-astra", reasoning_effort="max")
    w = _CodexWorkerRuntime("t1", str(tmp_path), rec)
    w.connected = True
    backend._workers = {"t1": w}

    seen_calls: list[dict] = []

    def _fake_rpc(method: str, params: dict, timeout: float = 30.0):
        seen_calls.append({"method": method, "params": dict(params)})
        return {"turn": {"id": "turn-1"}}

    backend._rpc_call = _fake_rpc  # type: ignore[method-assign]

    backend._run_turn_start("t1", [{"type": "text", "text": "hello"}], "auto", "gpt-6.3-astra", True, None, "max")
    assert seen_calls[-1]["method"] == "turn/start"
    assert seen_calls[-1]["params"]["effort"] == "max"

    backend._run_turn_start("t1", [{"type": "text", "text": "hello"}], "auto", "gpt-6.3-astra", True, None, None)
    assert "effort" not in seen_calls[-1]["params"]


def test_assistant_codex_client_passes_effort_in_turn_start():
    client = AssistantCodexClient.__new__(AssistantCodexClient)
    client._lock = threading.RLock()
    client._active_turns = {}

    captured: list[dict] = []

    def _fake_rpc(method: str, params: dict, timeout: float = 30.0):
        captured.append({"method": method, "params": dict(params)})
        with client._lock:
            tinfo = client._active_turns[params["threadId"]]
            tinfo["chunks"].append("ok")
            tinfo["done_evt"].set()
        return {"turn": {"id": "t-1"}}

    client._rpc_call = _fake_rpc  # type: ignore[method-assign]

    txt, _ = client.run_turn("th-1", "hi", model="gpt-6.3-astra", reasoning_effort="high")
    assert txt == "ok"
    assert captured[-1]["params"]["effort"] == "high"
