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

