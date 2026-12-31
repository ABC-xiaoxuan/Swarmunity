"""Unit tests for Zhongling OTA self-updater (`zhongling.updater`)."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest

from zhongling.updater import (
    NodeUpdater,
    extract_and_validate_bundle,
    read_local_release_info,
    swap_extracted_bundle,
)


def _make_tar_gz(files: dict[str, bytes]) -> tuple[bytes, str]:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in files.items():
            ti = tarfile.TarInfo(name=name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    raw = buf.getvalue()
    return raw, hashlib.sha256(raw).hexdigest()


def test_rejects_sha256_mismatch(tmp_path: Path):
    raw, _ = _make_tar_gz({
        "zhongling/ui_server.py": b"x = 1\n",
        "web/index.html": b"<html>ok</html>",
    })
    with pytest.raises(ValueError, match="SHA-256"):
        extract_and_validate_bundle(raw, "0" * 64, tmp_path / "stage")


def test_updater_refuses_unsigned_release_when_signature_policy_is_strict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SWARMUNITY_OTA_REQUIRE_SIGNATURE", "1")
    updater = NodeUpdater(base_dir=tmp_path / "node", data_dir=tmp_path / "data")
    monkeypatch.setattr(updater, "_get_relay_auth", lambda: ("https://relay.example", "alice", "secret", False, 300))
    monkeypatch.setattr(
        updater,
        "check_update",
        lambda: {
            "remote": {"available": True, "version": "2026.12.29-test", "sha256": "a" * 64},
            "update_available": True,
            "current": {"version": "old"},
        },
    )
    monkeypatch.setattr(
        "zhongling.updater.httpx.Client",
        lambda **_kwargs: pytest.fail("unsigned release must be rejected before download"),
    )
    result = updater.apply_update(force=True)
    assert result["ok"] is False
    assert "signature is required" in result["detail"]


def test_rejects_forbidden_data_and_traversal(tmp_path: Path):
    raw1, sha1 = _make_tar_gz({
        "zhongling/ui_server.py": b"x = 1\n",
        "web/index.html": b"<html>ok</html>",
        "data/managed_sessions.json": b"{}",
    })
    with pytest.raises(ValueError, match="安全拦截"):
        extract_and_validate_bundle(raw1, sha1, tmp_path / "stage1")

    raw2, sha2 = _make_tar_gz({
        "zhongling/ui_server.py": b"x = 1\n",
        "web/index.html": b"<html>ok</html>",
        "relay.json": b"{}",
    })
    with pytest.raises(ValueError, match="安全拦截"):
        extract_and_validate_bundle(raw2, sha2, tmp_path / "stage2")

    raw3, sha3 = _make_tar_gz({
        "zhongling/ui_server.py": b"x = 1\n",
        "web/index.html": b"<html>ok</html>",
        "../outside.txt": b"boom",
    })
    with pytest.raises(ValueError, match="安全拦截"):
        extract_and_validate_bundle(raw3, sha3, tmp_path / "stage3")


def test_rejects_python_syntax_error(tmp_path: Path):
    raw, sha = _make_tar_gz({
        "zhongling/ui_server.py": b"def broken(:\n    pass\n",
        "web/index.html": b"<html>ok</html>",
    })
    with pytest.raises(RuntimeError, match="语法预检失败"):
        extract_and_validate_bundle(raw, sha, tmp_path / "stage")


def test_swap_preserves_data_and_detects_frontend_vs_backend_change(tmp_path: Path):
    target = tmp_path / "node"
    (target / "zhongling").mkdir(parents=True)
    (target / "web" / "dist").mkdir(parents=True)
    (target / "data" / "brand_assets").mkdir(parents=True)

    (target / "zhongling" / "ui_server.py").write_text("VER = 1\n", encoding="utf-8")
    (target / "web" / "index.html").write_text("<html>v1</html>", encoding="utf-8")
    (target / "web" / "dist" / "old.js").write_text("old", encoding="utf-8")
    (target / "run.py").write_text("RUN = 1\n", encoding="utf-8")
    (target / "data" / "managed_sessions.json").write_text('{"keep": true}', encoding="utf-8")
    (target / "relay.json").write_text('{"node_id": "remote-node"}', encoding="utf-8")

    # 1. Frontend-only update -> backend_changed must be False
    raw1, sha1 = _make_tar_gz({
        "zhongling/ui_server.py": b"VER = 1\n",
        "web/index.html": b"<html>v2</html>",
        "web/dist/new.js": b"new",
        "run.py": b"RUN = 1\n",
    })
    stage1 = extract_and_validate_bundle(raw1, sha1, tmp_path / "stage1")
    res1 = swap_extracted_bundle(
        staging_dir=stage1,
        target_dir=target,
        backup_root=target / "data" / "update_backup",
        manifest={"version": "2026.12.20-1400", "notes": "fe only"},
        bundle_sha256=sha1,
        install_requirements=False,
    )
    assert res1["backend_changed"] is False
    assert (target / "web" / "index.html").read_text(encoding="utf-8") == "<html>v2</html>"
    assert not (target / "web" / "dist" / "old.js").exists()
    assert (target / "web" / "dist" / "new.js").exists()
    # User data & relay.json completely untouched!
    assert json.loads((target / "data" / "managed_sessions.json").read_text(encoding="utf-8")) == {"keep": True}
    assert json.loads((target / "relay.json").read_text(encoding="utf-8")) == {"node_id": "remote-node"}
    assert read_local_release_info(target)["version"] == "2026.12.20-1400"

    # 2. Backend update -> backend_changed must be True
    raw2, sha2 = _make_tar_gz({
        "zhongling/ui_server.py": b"VER = 2\n",
        "web/index.html": b"<html>v3</html>",
        "web/dist/v3.js": b"v3",
        "run.py": b"RUN = 1\n",
    })
    stage2 = extract_and_validate_bundle(raw2, sha2, tmp_path / "stage2")
    res2 = swap_extracted_bundle(
        staging_dir=stage2,
        target_dir=target,
        backup_root=target / "data" / "update_backup",
        manifest={"version": "2026.12.20-1405", "notes": "be + fe"},
        bundle_sha256=sha2,
        install_requirements=False,
    )
    assert res2["backend_changed"] is True
    assert (target / "zhongling" / "ui_server.py").read_text(encoding="utf-8") == "VER = 2\n"
    assert read_local_release_info(target)["version"] == "2026.12.20-1405"


def test_daemon_health_returns_503_immediately_when_shutting_down(monkeypatch: pytest.MonkeyPatch):
    import asyncio
    from fastapi.responses import JSONResponse

    from zhongling import daemon

    # Prevent _exit_soon from actually shutting down backends or sending SIGTERM to pytest
    killed_evt = daemon.threading.Event()
    monkeypatch.setattr(daemon.os, "kill", lambda pid, sig: killed_evt.set())
    monkeypatch.setattr(daemon.time, "sleep", lambda _s: None)
    monkeypatch.setattr(daemon.daemon_runtime.swarm, "shutdown", lambda: None)
    monkeypatch.setattr(daemon.daemon_runtime.codex, "shutdown", lambda: None)
    monkeypatch.setattr(daemon.daemon_runtime.opencode, "shutdown", lambda: None)
    daemon.daemon_runtime.shutting_down = False
    try:
        r_ok = asyncio.run(daemon.daemon_health())
        assert isinstance(r_ok, dict)
        assert r_ok["status"] == "ok"
        assert r_ok["shutting_down"] is False

        r_shut = asyncio.run(daemon.daemon_shutdown())
        assert r_shut["shutting_down"] is True

        r_after = asyncio.run(daemon.daemon_health())
        assert isinstance(r_after, JSONResponse)
        assert r_after.status_code == 503
        body = json.loads(r_after.body.decode("utf-8"))
        assert body["shutting_down"] is True
        assert body["status"] == "shutting_down"
        assert killed_evt.wait(timeout=2.0)
    finally:
        daemon.daemon_runtime.shutting_down = False


def test_run_check_daemon_rejects_shutting_down_and_waits_before_respawn(monkeypatch: pytest.MonkeyPatch):
    import run as zl_run

    # 1. _check_daemon must reject 503 AND any payload marked shutting_down
    monkeypatch.setattr(zl_run, "_probe_daemon_health", lambda _url: (503, {"pid": 111, "shutting_down": True}))
    assert zl_run._check_daemon("http://127.0.0.1:3722") is None

    monkeypatch.setattr(zl_run, "_probe_daemon_health", lambda _url: (200, {"pid": 111, "shutting_down": True}))
    assert zl_run._check_daemon("http://127.0.0.1:3722") is None

    monkeypatch.setattr(zl_run, "_probe_daemon_health", lambda _url: (200, {"pid": 222, "status": "ok", "shutting_down": False}))
    assert zl_run._check_daemon("http://127.0.0.1:3722")["pid"] == 222

    # 2. _ensure_daemon_running MUST wait for shutting-down daemon to exit BEFORE spawning fresh daemon
    events: list[str] = []
    probe_calls = {"n": 0}

    def fake_probe(_url: str):
        probe_calls["n"] += 1
        if probe_calls["n"] == 1:
            return (503, {"pid": 111, "status": "shutting_down", "shutting_down": True})
        return (200, {"pid": 333, "status": "ok", "shutting_down": False})

    def fake_wait(host: str, port: int, old_pid=None, timeout_sec: float = 10.0) -> bool:
        events.append(f"wait:{old_pid}")
        return True

    def fake_popen(*args, **kwargs):
        events.append("popen")
        return None

    monkeypatch.setattr(zl_run, "_probe_daemon_health", fake_probe)
    monkeypatch.setattr(zl_run, "_wait_for_daemon_exit", fake_wait)
    monkeypatch.setattr(zl_run, "_find_port_listener_pids", lambda _ports: set())
    monkeypatch.setattr(zl_run.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(zl_run.time, "sleep", lambda _s: None)

    info = zl_run._ensure_daemon_running("127.0.0.1", 3722)
    assert info["pid"] == 333
    assert events == ["wait:111", "popen"]


def test_ui_server_wait_for_daemon_shutdown_polls_until_gone(monkeypatch: pytest.MonkeyPatch):
    from zhongling import ui_server

    state = {"pid_polls": 0, "http_polls": 0}

    def fake_pid_running(_pid: int) -> bool:
        state["pid_polls"] += 1
        return state["pid_polls"] <= 2

    class _FakeResp:
        status_code = 503

    class _FakeClient:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, _url: str):
            state["http_polls"] += 1
            if state["http_polls"] <= 2:
                return _FakeResp()
            raise RuntimeError("connection refused")

    monkeypatch.setattr(ui_server, "_is_pid_running", fake_pid_running)
    monkeypatch.setattr(ui_server.httpx, "Client", _FakeClient)
    monkeypatch.setattr(ui_server.time, "sleep", lambda _s: None)

    ok = ui_server._wait_for_daemon_shutdown("http://127.0.0.1:3722", old_pid=99999, timeout_sec=5.0)
    assert ok is True
    assert state["pid_polls"] == 3
    assert state["http_polls"] == 3


def test_ota_never_restarts_daemon_and_flags_daemon_restart_required(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    target = tmp_path / "node"
    (target / "zhongling").mkdir(parents=True)
    (target / "web" / "dist").mkdir(parents=True)
    (target / "zhongling" / "ui_server.py").write_text("UI = 1\n", encoding="utf-8")
    (target / "zhongling" / "daemon.py").write_text("DAEMON = 1\n", encoding="utf-8")
    (target / "web" / "index.html").write_text("<html>v1</html>", encoding="utf-8")
    (target / "run.py").write_text("RUN = 1\n", encoding="utf-8")

    # Case 1: Only ui_server.py changed -> ui_changed=True, daemon_changed=False
    raw_ui, sha_ui = _make_tar_gz({
        "zhongling/ui_server.py": b"UI = 2\n",
        "zhongling/daemon.py": b"DAEMON = 1\n",
        "web/index.html": b"<html>v2</html>",
        "run.py": b"RUN = 1\n",
    })
    events: list[str] = []
    daemon_started = {"ts": "2026-12-31T00:00:00Z"}

    class _FakeResp:
        def __init__(self, payload: bytes, sha: str):
            self.status_code = 200
            self.content = payload
            self.headers = {"x-release-sha256": sha}

    cur_bundle = {"raw": raw_ui, "sha": sha_ui, "ver": "2026.12.31-1720"}

    class _FakeClient:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url: str, headers=None):
            return _FakeResp(cur_bundle["raw"], cur_bundle["sha"])

    updater = NodeUpdater(
        is_idle_fn=lambda: (True, ""),
        on_full_restart_fn=lambda: events.append("FULL_RESTART_FORBIDDEN"),
        on_ui_reload_fn=lambda: (events.append("ui_reload") or True),
        get_daemon_started_at_fn=lambda: daemon_started["ts"],
        base_dir=target,
        data_dir=tmp_path / "data",
    )
    monkeypatch.setattr(updater, "_get_relay_auth", lambda: ("https://relay.example", "n1", "sec", False, 300))
    monkeypatch.setattr("zhongling.updater.httpx.Client", _FakeClient)
    monkeypatch.setattr(
        updater,
        "check_update",
        lambda: {
            "remote": {"available": True, "version": cur_bundle["ver"], "sha256": cur_bundle["sha"]},
            "update_available": True,
            "current": read_local_release_info(target),
        },
    )

    r1 = updater.apply_update(force=False)
    assert r1["ok"] is True
    assert r1["restarting_ui"] is True
    assert r1["daemon_restart_required"] is False
    assert r1["status"]["daemon_restart_required"] is False
    assert events == ["ui_reload"]

    # Case 2: daemon.py changed -> STILL only reloads 3721 UI, NEVER triggers full daemon restart,
    # and persists daemon_restart_required=True until daemon starts after installed_at.
    raw_dm, sha_dm = _make_tar_gz({
        "zhongling/ui_server.py": b"UI = 2\n",
        "zhongling/daemon.py": b"DAEMON = 2\n",
        "web/index.html": b"<html>v3</html>",
        "run.py": b"RUN = 1\n",
    })
    cur_bundle.update({"raw": raw_dm, "sha": sha_dm, "ver": "2026.12.31-1725"})
    r2 = updater.apply_update(force=False)
    assert r2["ok"] is True
    assert r2["restarting_ui"] is True
    assert r2["daemon_restart_required"] is True
    assert r2["status"]["daemon_restart_required"] is True
    assert "FULL_RESTART_FORBIDDEN" not in events
    assert events == ["ui_reload", "ui_reload"]

    # Once user restarts 3722 daemon (newer started_at), daemon_restart_required clears automatically
    daemon_started["ts"] = "2099-01-01T00:00:00Z"
    assert updater.get_status()["daemon_restart_required"] is False
