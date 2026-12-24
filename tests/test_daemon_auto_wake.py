from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from zhongling.daemon import DaemonRuntime
from zhongling.models import ManagedRecord, SwarmWorkerState


class _FakeStore:
    def __init__(self, records: list[ManagedRecord]):
        self._records = {r.work_id: r for r in records}

    def list_managed(self) -> list[ManagedRecord]:
        return list(self._records.values())

    def get(self, work_id: str) -> ManagedRecord | None:
        return self._records.get(work_id)


class _FakeBackend:
    def __init__(self, states: dict[str, SwarmWorkerState | None] | None = None, fail_ids: set[str] | None = None):
        self.states: dict[str, SwarmWorkerState | None] = dict(states or {})
        self.fail_ids: set[str] = set(fail_ids or set())
        self.woken: list[str] = []

    def get_worker_state(self, work_id: str) -> SwarmWorkerState | None:
        return self.states.get(work_id)

    def wake_worker(self, work_id: str) -> SwarmWorkerState:
        self.woken.append(work_id)
        if work_id in self.fail_ids:
            raise RuntimeError("boom")
        st = SwarmWorkerState(session_id=work_id, cwd=".", status="idle", connected=True)
        self.states[work_id] = st
        return st

    def shutdown(self) -> None:
        pass

    def refresh_models_async(self) -> None:
        pass


def _make_runtime(tmp_path: Path, records: list[ManagedRecord], agy_backend: _FakeBackend, codex_backend: _FakeBackend) -> DaemonRuntime:
    rt = DaemonRuntime.__new__(DaemonRuntime)
    rt.started_at = "2026-12-24T00:00:00Z"
    rt.shutting_down = False
    rt._shutdown_lock = SimpleNamespace(__enter__=lambda s: None, __exit__=lambda s, *a: None)
    rt.awake_snapshot_path = tmp_path / "last_awake_sessions.json"
    rt._last_saved_awake = None
    rt._restoring_awake = False
    rt._restore_pending = []
    rt._restore_task = None
    rt.store = _FakeStore(records)
    rt.loop = None
    rt.subscribers = set()
    rt.recent_alerts = []
    rt.swarm = agy_backend
    rt.codex = codex_backend
    rt.opencode = _FakeBackend()
    rt.kiro = _FakeBackend()
    rt.broadcast_now = lambda: None  # type: ignore[method-assign]
    return rt


def test_save_and_load_awake_snapshot_filters_properly(tmp_path: Path):
    records = [
        ManagedRecord(work_id="agy-old", source_type="agy", title="A1", user_stage="active", updated_at="2026-12-24T01:00:00Z"),
        ManagedRecord(work_id="codex-new", source_type="codex", title="C1", user_stage="active", updated_at="2026-12-24T03:00:00Z"),
        ManagedRecord(work_id="agy-hib", source_type="agy", title="A-hib", user_stage="active", updated_at="2026-12-24T04:00:00Z"),
        ManagedRecord(work_id="agy-paused", source_type="agy", title="A-paused", user_stage="paused", updated_at="2026-12-24T05:00:00Z"),
        ManagedRecord(work_id="manual-1", source_type="manual", title="M1", user_stage="active", updated_at="2026-12-24T06:00:00Z"),
    ]
    agy = _FakeBackend(
        {
            "agy-old": SwarmWorkerState(session_id="agy-old", cwd=".", status="idle", connected=True),
            "agy-hib": SwarmWorkerState(session_id="agy-hib", cwd=".", status="hibernated", connected=False),
            "agy-paused": SwarmWorkerState(session_id="agy-paused", cwd=".", status="idle", connected=True),
        }
    )
    codex = _FakeBackend(
        {
            "codex-new": SwarmWorkerState(session_id="codex-new", cwd=".", status="running", connected=True),
        }
    )
    rt = _make_runtime(tmp_path, records, agy, codex)

    saved = rt.save_awake_snapshot(force=True)
    # Most recently updated awake active non-manual session comes first
    assert saved == ["codex-new", "agy-old"]
    assert rt.awake_snapshot_path.is_file()

    # Load filters out records that were deleted or paused later
    rt.store._records["agy-old"].user_stage = "paused"
    assert rt.load_awake_snapshot() == ["codex-new"]


def test_restore_awake_sessions_wakes_sequentially_and_isolates_failures(tmp_path: Path):
    records = [
        ManagedRecord(work_id="agy-fail", source_type="agy", title="Fail", user_stage="active"),
        ManagedRecord(work_id="codex-ok", source_type="codex", title="OK", user_stage="active"),
        ManagedRecord(work_id="agy-ok", source_type="agy", title="OK2", user_stage="active"),
    ]
    agy = _FakeBackend(fail_ids={"agy-fail"})
    codex = _FakeBackend()
    rt = _make_runtime(tmp_path, records, agy, codex)
    rt._restoring_awake = True

    asyncio.run(rt._restore_awake_sessions(["agy-fail", "codex-ok", "agy-ok"], initial_delay=0.0, stagger_sec=0.0))

    assert agy.woken == ["agy-fail", "agy-ok"]
    assert codex.woken == ["codex-ok"]
    assert rt._restoring_awake is False
    assert rt._restore_pending == []

    # Final saved snapshot contains the sessions that succeeded
    saved = json.loads(rt.awake_snapshot_path.read_text(encoding="utf-8"))
    assert set(saved["work_ids"]) == {"codex-ok", "agy-ok"}


def test_rapid_shutdown_preserves_unrestored_pending_sessions(tmp_path: Path):
    records = [
        ManagedRecord(work_id="agy-1", source_type="agy", title="A1", user_stage="active"),
        ManagedRecord(work_id="codex-2", source_type="codex", title="C2", user_stage="active"),
    ]
    agy = _FakeBackend({"agy-1": SwarmWorkerState(session_id="agy-1", cwd=".", status="idle", connected=True)})
    codex = _FakeBackend()
    rt = _make_runtime(tmp_path, records, agy, codex)
    rt._restoring_awake = True
    rt._restore_pending = ["codex-2"]

    saved = rt.save_awake_snapshot(force=True, include_pending=True)
    assert saved == ["agy-1", "codex-2"]
