from __future__ import annotations

import os
import threading
import time
import uuid

import run as run_mod
from zhongling import bridge


class _FakeProc:
    def __init__(self) -> None:
        self.rc: int | None = None
        self.terminated = False
        self.killed = False
        self.waited = False

    def poll(self) -> int | None:
        return self.rc

    def terminate(self) -> None:
        self.terminated = True
        self.rc = 0

    def kill(self) -> None:
        self.killed = True
        self.rc = -9

    def wait(self, timeout: float | None = None) -> int:
        self.waited = True
        if self.rc is None:
            self.rc = 0
        return self.rc


def _release_mutex(handle) -> None:
    if not handle:
        return
    if os.name == "nt":
        import ctypes

        ctypes.windll.kernel32.CloseHandle(handle)  # type: ignore[attr-defined]
    else:
        handle.close()


def test_bridge_mutex_retries_cleanly_across_restart_handoff():
    nid = f"test_handoff_{uuid.uuid4().hex[:8]}"
    h1 = bridge._acquire_single_instance_mutex(nid, wait_sec=0.5)
    assert h1 not in (None, False)

    def _delayed_release() -> None:
        time.sleep(0.35)
        _release_mutex(h1)

    t = threading.Thread(target=_delayed_release, daemon=True)
    t.start()
    h2 = bridge._acquire_single_instance_mutex(nid, wait_sec=1.5)
    t.join(timeout=2.0)
    assert h2 not in (None, False)
    _release_mutex(h2)


def test_bridge_mutex_blocks_genuinely_duplicate_instance():
    nid = f"test_dup_{uuid.uuid4().hex[:8]}"
    h1 = bridge._acquire_single_instance_mutex(nid, wait_sec=0.2)
    assert h1 not in (None, False)
    try:
        h2 = bridge._acquire_single_instance_mutex(nid, wait_sec=0.35)
        assert h2 is False
    finally:
        _release_mutex(h1)


def test_bridge_supervisor_auto_respawns_dead_bridge_and_reaps_on_stop():
    spawned: list[_FakeProc] = []
    cfg = {
        "enabled": True,
        "relay_url": "https://r1.smucloud.com",
        "node_id": "hosted-node",
        "secret": "test-secret",
    }

    def _spawn(_bcfg):
        p = _FakeProc()
        spawned.append(p)
        return p

    sup = run_mod._BridgeSupervisor(
        "http://127.0.0.1:3721",
        poll_interval_sec=0.1,
        min_backoff_sec=0.1,
        spawn_fn=_spawn,
        config_loader=lambda: cfg,
    )
    sup.start()
    try:
        assert len(spawned) == 1
        # Simulate bridge exiting unexpectedly while ui_server is still alive
        spawned[0].rc = 1
        # Wait for watchdog thread to detect exit and automatically respawn it
        deadline = time.monotonic() + 2.5
        while len(spawned) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert len(spawned) == 2
        assert spawned[1].poll() is None
    finally:
        sup.stop()

    assert spawned[-1].terminated is True
    assert spawned[-1].waited is True


def test_bridge_supervisor_auto_revives_dead_daemon_after_threshold():
    revived: list[tuple[str, int]] = []
    alive = {"ok": False}

    def _probe(_url):
        return (200, {"status": "ok"}) if alive["ok"] else (None, None)

    def _revive(h, p):
        revived.append((h, p))
        alive["ok"] = True
        return {"pid": 9999}

    sup = run_mod._BridgeSupervisor(
        "http://127.0.0.1:3721",
        daemon_host="127.0.0.1",
        daemon_port=3722,
        daemon_miss_threshold=3,
        config_loader=lambda: {"enabled": False},
        daemon_probe_fn=_probe,
        daemon_revive_fn=_revive,
    )
    assert sup.check_daemon_once() is False
    assert sup.check_daemon_once() is False
    assert len(revived) == 0
    # 3rd consecutive miss triggers self-heal revive
    assert sup.check_daemon_once() is True
    assert revived == [("127.0.0.1", 3722)]
    assert sup.check_daemon_once() is True
    assert len(revived) == 1


def test_bridge_supervisor_reuses_external_bridge_and_takes_over_when_it_exits(capsys):
    spawned: list[_FakeProc] = []
    ext_pids: list[int] = [4242]
    cfg = {
        "enabled": True,
        "relay_url": "https://r1.smucloud.com",
        "node_id": "swfly",
        "secret": "test-secret",
    }

    sup = run_mod._BridgeSupervisor(
        "http://127.0.0.1:3721",
        min_backoff_sec=0.1,
        spawn_fn=lambda _cfg: (spawned.append(_FakeProc()) or spawned[-1]),
        config_loader=lambda: cfg,
        external_bridge_finder=lambda _nid, _excl: list(ext_pids),
    )

    assert sup.ensure_once(force=True) is True
    assert sup.ensure_once(force=False) is True
    assert sup.ensure_once(force=False) is True
    assert len(spawned) == 0

    out = capsys.readouterr().out
    assert out.count("复用现有连接并持续监护") == 1
    assert "公网中转桥接已退出" not in out

    # External bridge disappears -> supervisor immediately takes over
    ext_pids.clear()
    assert sup.ensure_once(force=False) is True
    assert len(spawned) == 1
    out2 = capsys.readouterr().out
    assert "自动接管拉起" in out2


def test_bridge_supervisor_handles_already_running_exit_without_crash_loop(capsys):
    assert run_mod._BRIDGE_EXIT_ALREADY_RUNNING == bridge.EXIT_ALREADY_RUNNING
    spawned: list[_FakeProc] = []
    ext_pids: list[int] = []
    cfg = {
        "enabled": True,
        "relay_url": "https://r1.smucloud.com",
        "node_id": "swfly",
        "secret": "test-secret",
    }

    sup = run_mod._BridgeSupervisor(
        "http://127.0.0.1:3721",
        min_backoff_sec=0.05,
        spawn_fn=lambda _cfg: (spawned.append(_FakeProc()) or spawned[-1]),
        config_loader=lambda: cfg,
        external_bridge_finder=lambda _nid, _excl: list(ext_pids),
    )

    assert sup.ensure_once(force=True) is True
    assert len(spawned) == 1

    # Simulate race: another bridge grabbed the mutex and child exited with EXIT_ALREADY_RUNNING
    ext_pids.append(7777)
    spawned[0].rc = bridge.EXIT_ALREADY_RUNNING
    assert sup.ensure_once(force=False) is True
    assert sup.ensure_once(force=False) is True
    assert len(spawned) == 1

    out = capsys.readouterr().out
    assert "公网中转桥接已退出" not in out
    assert "PID 7777" in out


def test_ensure_daemon_running_never_force_kills_busy_or_recovered_live_daemon(monkeypatch):
    """Regression: watchdog must NEVER kill a live listening 3722 daemon during transient latency spikes."""
    killed: list[tuple[int, ...]] = []
    spawned: list[object] = []

    # Case 1: Watchdog call (allow_force_kill=False) when probe timed out once but port still has a live listener
    monkeypatch.setattr(run_mod, "_probe_daemon_health", lambda _url: (None, None))
    monkeypatch.setattr(run_mod, "_find_port_listener_pids", lambda _ports: {187824})
    monkeypatch.setattr(run_mod, "_kill_port_listeners", lambda ports: killed.append(ports))
    monkeypatch.setattr(run_mod.subprocess, "Popen", lambda *a, **kw: spawned.append(a))

    info = run_mod._ensure_daemon_running("127.0.0.1", 3722, allow_force_kill=False)
    assert info["pid"] == 187824
    assert killed == []
    assert spawned == []

    # Case 2: Even with allow_force_kill=True, if daemon recovers with 200 OK during exit wait,
    # MUST reuse it instead of calling _kill_port_listeners!
    probe_seq = iter([
        (None, None),  # initial probe timed out
        (200, {"pid": 187824, "status": "ok", "shutting_down": False}),  # recovered before kill!
    ])
    monkeypatch.setattr(run_mod, "_probe_daemon_health", lambda _url: next(probe_seq))
    monkeypatch.setattr(run_mod, "_wait_for_daemon_exit", lambda *a, **kw: False)

    info2 = run_mod._ensure_daemon_running("127.0.0.1", 3722, allow_force_kill=True)
    assert info2["pid"] == 187824
    assert killed == []
    assert spawned == []


