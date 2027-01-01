"""Comprehensive Phase 1 tests for EngineRegistry, ACPBaseDriver, lazy lifecycle,
dual-compat `/api/snapshot`, fault isolation, anti-RCE whitelist, and secret isolation.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from fastapi.testclient import TestClient
import pytest

from zhongling import daemon as daemon_mod
from zhongling import ui_server as ui_mod
from zhongling.codex_backend import CodexSwarmBackend, _CodexWorkerRuntime
from zhongling.engine_base import (
    ALL_ENGINE_NAMES,
    ASSISTANT_ENGINES,
    USAGE_MONITOR_ENGINES,
    WORK_SESSION_ENGINES,
    EngineDisabledError,
    EngineInUseError,
    EngineRegistry,
    EngineSpec,
    engine_capabilities_for,
    register_engine_spec,
    validate_cli_binary,
)
from zhongling.engine_settings import EngineSecretStore, EngineSettingsManager
from zhongling.models import ChatMessage, ManagedRecord
from zhongling.store import ManagedStore
from zhongling.swarm import (
    ACPBaseDriver,
    AgyACPDriver,
    KiroACPDriver,
    KiroSwarmBackend,
    OpenCodeACPDriver,
    OpenCodeSwarmBackend,
    SwarmManager,
    _WorkerRuntime,
    get_acp_driver,
    register_acp_driver,
)


def _make_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ManagedStore:
    import zhongling.store as store_mod

    monkeypatch.setattr(store_mod, "DATA_DIR", tmp_path)
    monkeypatch.setattr(store_mod, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(store_mod, "MANAGED_DIR", tmp_path / "managed")
    monkeypatch.setattr(store_mod, "JOURNAL_PATH", tmp_path / "journal.md")
    return ManagedStore()


def test_role_boundaries_and_codex_native_capabilities_preserved():
    assert set(WORK_SESSION_ENGINES) >= {"agy", "codex", "opencode", "kiro"}
    assert "kiro" not in ASSISTANT_ENGINES
    assert set(ASSISTANT_ENGINES) >= {"agy", "codex", "opencode"}
    assert set(USAGE_MONITOR_ENGINES) == {"agy", "codex"}

    codex_cap = engine_capabilities_for("codex")
    assert codex_cap.rollback_mode == "native_turn_fork"
    assert codex_cap.supports_goal is True
    assert codex_cap.supports_fast_mode is True
    assert codex_cap.supports_effort is True


def test_acp_base_driver_hooks_and_extensibility(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    assert isinstance(get_acp_driver("agy"), AgyACPDriver)
    assert isinstance(get_acp_driver("opencode"), OpenCodeACPDriver)
    assert isinstance(get_acp_driver("kiro"), KiroACPDriver)

    assert get_acp_driver("agy").supports_concurrent_steer is True
    assert get_acp_driver("opencode").supports_concurrent_steer is False
    assert get_acp_driver("opencode").normalize_mode_for_apply("auto", {"build", "plan"}) == "build"
    assert get_acp_driver("kiro").normalize_mode_for_apply("auto", {"vibe", "plan"}) == "vibe"

    # Verify a lightweight Phase 2-style ACPBaseDriver plugs cleanly into SwarmManager
    class _DemoPhase2Driver(ACPBaseDriver):
        engine_id = "demo-acp"
        acp_args = ("acp", "--stdio")
        default_modes = ({"id": "default", "name": "Default"}, {"id": "plan", "name": "Plan"})

        def find_executable(self) -> str | None:
            return "/usr/local/bin/demo-acp"

        def build_local_acp_command(self) -> list[str]:
            return ["/usr/local/bin/demo-acp", "acp", "--stdio"]

    store = _make_store(tmp_path, monkeypatch)
    drv = _DemoPhase2Driver()
    mgr = SwarmManager(store, engine="demo-acp", driver=drv)
    assert mgr.engine == "demo-acp"
    assert mgr.get_catalog()[1] == [{"id": "default", "name": "Default"}, {"id": "plan", "name": "Plan"}]
    assert mgr.is_available() is True
    # Zero threads or subprocesses spawned at init time (strict lazy loading)
    assert mgr._watchdog_thread is None
    assert mgr._proc is None


def test_engine_settings_persistence_mtime_reload_and_no_engines_json(tmp_path: Path):
    cfg_path = tmp_path / "engine_settings.json"
    mgr1 = EngineSettingsManager(cfg_path)
    mgr2 = EngineSettingsManager(cfg_path)

    assert mgr1.is_enabled("opencode") is True
    mgr1.set_enabled("opencode", False)
    assert cfg_path.is_file()
    assert not (tmp_path / "engines.json").exists()

    # Second manager (simulating 3722 reading 3721's write) picks up change via mtime auto-reload
    assert mgr2.is_enabled("opencode") is False
    mgr1.set_enabled("opencode", True)
    assert mgr2.is_enabled("opencode") is True


def test_anti_rce_cli_whitelist_and_settings_injection_rejection(tmp_path: Path):
    # Valid whitelisted executables (POSIX & Windows shims)
    assert validate_cli_binary("agy", "/usr/local/bin/agy") == "/usr/local/bin/agy"
    assert validate_cli_binary("codex", r"C:\Users\demo\AppData\Roaming\npm\codex.CMD").endswith("codex.CMD")
    assert validate_cli_binary("kiro", "/Users/demo/.local/bin/kiro-cli").endswith("kiro-cli")
    assert validate_cli_binary("opencode", r"C:\bin\opencode.exe").endswith("opencode.exe")

    # Arbitrary executables / shell injection MUST be blocked
    for bad in (
        "/bin/sh",
        "/usr/bin/python3",
        "bash",
        "agy; rm -rf /",
        "opencode && curl evil.example",
        "$(whoami)",
        "",
    ):
        with pytest.raises(ValueError):
            validate_cli_binary("agy", bad)

    # EngineSettingsManager MUST reject command/binary override fields in PATCH payload
    mgr = EngineSettingsManager(tmp_path / "engine_settings.json")
    for bad_key in ("command", "cmd", "binary_path", "cli_path", "args", "shell", "executable"):
        with pytest.raises(ValueError, match="安全限制"):
            mgr.update_settings({"opencode": {bad_key: "/bin/sh -c id"}})


def test_secret_store_isolation_env_only_and_no_plaintext_leak(tmp_path: Path):
    settings_file = tmp_path / "engine_settings.json"
    secrets_file = tmp_path / "engine_secrets.json"
    settings_mgr = EngineSettingsManager(settings_file)
    secret_store = EngineSecretStore(secrets_file)

    secret_store.set_secret("opencode", "DEMO_API_KEY", "sk-secret-value-12345")
    assert secrets_file.is_file()
    if os.name != "nt":
        assert (secrets_file.stat().st_mode & 0o777) == 0o600

    # Ordinary settings JSON and metadata APIs NEVER contain plaintext secret
    settings_mgr.update_settings({"opencode": {"default_mode": "plan"}})
    assert "sk-secret-value-12345" not in settings_file.read_text(encoding="utf-8")
    assert "sk-secret-value-12345" not in json.dumps(settings_mgr.get_settings())
    assert secret_store.list_secret_keys("opencode") == ["DEMO_API_KEY"]
    assert secret_store.has_secrets("opencode") is True

    # Delivered exclusively through subprocess env mapping (not argv)
    env = secret_store.build_subprocess_env("opencode", base_env={"PATH": "/usr/bin"})
    assert env["DEMO_API_KEY"] == "sk-secret-value-12345"
    assert env["PATH"] == "/usr/bin"

    # Invalid env var names rejected
    with pytest.raises(ValueError):
        secret_store.set_secret("opencode", "bad-key", "x")


def test_lazy_loading_and_dynamic_disable_enable_lifecycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store = _make_store(tmp_path, monkeypatch)
    settings_mgr = EngineSettingsManager(tmp_path / "engine_settings.json")
    settings_mgr.set_enabled("opencode", False)

    agy = SwarmManager(store, engine="agy")
    codex = CodexSwarmBackend(store)
    opencode = OpenCodeSwarmBackend(store, cache_path=tmp_path / "oc_cache.json")
    kiro = KiroSwarmBackend(store, cache_path=tmp_path / "kiro_cache.json")

    reg = EngineRegistry(
        local_backends={"agy": agy, "codex": codex, "opencode": opencode, "kiro": kiro},
        settings_mgr=settings_mgr,
    )

    # Disabled engine raises EngineDisabledError when requested with require_enabled=True
    with pytest.raises(EngineDisabledError):
        reg.get("opencode", require_enabled=True)

    # DaemonRuntime.start() must NOT call opencode.refresh_models_async() or wake disabled sessions
    rt = daemon_mod.DaemonRuntime.__new__(daemon_mod.DaemonRuntime)
    rt.store = store
    rt.engine_settings = settings_mgr
    rt.swarm = agy
    rt.codex = codex
    rt.opencode = opencode
    rt.kiro = kiro
    rt.engines = reg
    rt.shutting_down = False
    rt.awake_snapshot_path = tmp_path / "last_awake_sessions.json"
    rt._last_saved_awake = None
    rt._restoring_awake = False
    rt._restore_pending = []
    rt._restore_task = None
    rt.recent_alerts = []
    rt.subscribers = set()

    store.register_managed(work_id="oc-hist-1", cwd=str(tmp_path), title="旧 OpenCode", source_type="opencode")
    rt.awake_snapshot_path.write_text(json.dumps({"work_ids": ["oc-hist-1"]}), encoding="utf-8")

    oc_refresh = Mock()
    monkeypatch.setattr(opencode, "refresh_models_async", oc_refresh)
    asyncio.run(rt.start())
    oc_refresh.assert_not_called()
    assert rt._restore_pending == []

    # 1) Refuses disable while a Codex session is `running`
    codex_rec = store.register_managed(work_id="cx-run-1", cwd=str(tmp_path), title="运行中任务", source_type="codex")
    cw = _CodexWorkerRuntime("cx-run-1", str(tmp_path), codex_rec)
    cw.status = "running"
    cw.connected = True
    cw.messages = [ChatMessage(id="u1", role="user", text="历史消息可读")]
    codex._workers["cx-run-1"] = cw

    codex_shutdown = Mock(wraps=codex.shutdown)
    monkeypatch.setattr(codex, "shutdown", codex_shutdown)

    with pytest.raises(EngineInUseError) as exc_info:
        reg.set_engine_enabled("codex", False)
    assert "cx-run-1" in exc_info.value.running_session_ids
    codex_shutdown.assert_not_called()
    assert reg.is_enabled("codex") is True

    # 2) Once idle (no running sessions), disabling succeeds, calls shutdown() to free RAM,
    #    persists enabled=False, and keeps historical messages readable without spawning!
    cw.status = "idle"
    res = reg.set_engine_enabled("codex", False)
    assert res["enabled"] is False
    assert res["alive"] is False
    codex_shutdown.assert_called_once()
    assert settings_mgr.is_enabled("codex") is False
    assert codex._stopping is True
    # Historical messages remain readable
    assert [m.text for m in codex.get_messages("cx-run-1")] == ["历史消息可读"]

    # 3) Re-enabling clears _stopping lazily without eagerly spawning codex app-server
    popen_spy = Mock()
    monkeypatch.setattr("zhongling.codex_backend.subprocess.Popen", popen_spy)
    res_on = reg.set_engine_enabled("codex", True)
    assert res_on["enabled"] is True
    assert codex._stopping is False
    popen_spy.assert_not_called()


def test_snapshot_structured_engines_and_legacy_flat_fields_dual_compat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store = _make_store(tmp_path, monkeypatch)
    settings_mgr = EngineSettingsManager(tmp_path / "engine_settings.json")
    settings_mgr.set_enabled("opencode", False)

    rt = daemon_mod.DaemonRuntime.__new__(daemon_mod.DaemonRuntime)
    rt.store = store
    rt.engine_settings = settings_mgr
    rt.recent_alerts = []
    rt.swarm = Mock()
    rt.codex = Mock()
    rt.opencode = Mock()
    rt.kiro = Mock()

    rt.swarm.is_alive.return_value = True
    rt.swarm.get_acp_pid.return_value = 1111
    rt.swarm.is_available.return_value = True
    rt.swarm.get_catalog.return_value = ([{"id": "gemini-4-neon", "name": "Neon"}], [{"id": "auto", "name": "Auto"}])
    rt.swarm.get_efforts_catalog.return_value = [{"id": "high", "name": "High"}]
    rt.swarm.capabilities.return_value = engine_capabilities_for("agy")
    rt.swarm.get_worker_state.return_value = None
    rt.swarm.get_last_previews.return_value = ("", "", 0)

    rt.codex.is_alive.return_value = True
    rt.codex.get_pid.return_value = 2222
    rt.codex.is_available.return_value = True
    rt.codex.get_catalog.return_value = ([{"id": "gpt-6.3-astra", "name": "Astra"}], [{"id": "auto", "name": "Auto"}])
    rt.codex.get_efforts_catalog.return_value = [{"id": "medium", "name": "medium"}]
    rt.codex.capabilities.return_value = engine_capabilities_for("codex")

    rt.opencode.is_alive.return_value = False
    rt.opencode.get_acp_pid.return_value = None
    rt.opencode.is_available.return_value = True
    rt.opencode.get_catalog.return_value = ([{"id": "oc/m1", "name": "M1"}], [{"id": "build", "name": "Build"}])
    rt.opencode.get_efforts_catalog.return_value = []
    rt.opencode.capabilities.return_value = engine_capabilities_for("opencode")

    rt.kiro.is_alive.return_value = False
    rt.kiro.get_acp_pid.return_value = None
    rt.kiro.is_available.return_value = True
    rt.kiro.get_catalog.return_value = ([{"id": "auto", "name": "auto"}], [{"id": "vibe", "name": "Default"}])
    rt.kiro.get_efforts_catalog.return_value = []
    rt.kiro.capabilities.return_value = engine_capabilities_for("kiro")

    snap = rt.build_snapshot().model_dump()

    # Legacy flat fields preserved 100%
    assert snap["acp_alive"] is True
    assert snap["acp_pid"] == 1111
    assert snap["codex_alive"] is True
    assert snap["codex_pid"] == 2222
    assert snap["opencode_alive"] is False
    assert snap["kiro_alive"] is False
    assert snap["kiro_available"] is True
    assert snap["available_models"] == [{"id": "gemini-4-neon", "name": "Neon"}]
    assert snap["available_efforts"] == [{"id": "high", "name": "High"}]
    assert snap["codex_models"] == [{"id": "gpt-6.3-astra", "name": "Astra"}]
    assert snap["opencode_models"] == [{"id": "oc/m1", "name": "M1"}]
    assert snap["kiro_models"] == [{"id": "auto", "name": "auto"}]

    # New structured `engines` dictionary
    engines = snap["engines"]
    assert set(engines.keys()) == set(ALL_ENGINE_NAMES)
    assert engines["agy"]["id"] == "agy"
    assert engines["agy"]["alive"] is True
    assert engines["agy"]["pid"] == 1111
    assert engines["agy"]["enabled"] is True
    assert engines["agy"]["installed"] is True
    assert engines["agy"]["available"] is True
    assert engines["agy"]["models"] == [{"id": "gemini-4-neon", "name": "Neon"}]
    assert engines["agy"]["efforts"] == [{"id": "high", "name": "High"}]
    assert engines["agy"]["capabilities"]["steer_mode"] == "concurrent_prompt"

    # Disabled engine reports enabled=False and available=False even when CLI is installed
    assert engines["opencode"]["enabled"] is False
    assert engines["opencode"]["installed"] is True
    assert engines["opencode"]["available"] is False


def test_single_engine_fault_isolation_does_not_affect_other_engines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store = _make_store(tmp_path, monkeypatch)
    settings_mgr = EngineSettingsManager(tmp_path / "engine_settings.json")

    class _BrokenBackend:
        def is_alive(self):
            raise RuntimeError("corrupted probe")

        def get_pid(self):
            raise RuntimeError("pid crash")

        def is_available(self):
            raise RuntimeError("which crash")

        def get_catalog(self):
            raise RuntimeError("catalog crash")

        def get_efforts_catalog(self):
            raise RuntimeError("efforts crash")

        def capabilities(self):
            raise RuntimeError("cap crash")

        def shutdown(self):
            raise RuntimeError("shutdown crash")

    agy = SwarmManager(store, engine="agy")
    codex = CodexSwarmBackend(store)
    kiro = KiroSwarmBackend(store, cache_path=tmp_path / "kiro_cache.json")

    reg = EngineRegistry(
        local_backends={
            "agy": agy,
            "codex": codex,
            "opencode": _BrokenBackend(),
            "kiro": kiro,
        },
        settings_mgr=settings_mgr,
    )

    # Snapshot succeeds despite opencode throwing on every method
    snap = reg.build_engines_snapshot()
    assert snap["opencode"]["alive"] is False
    assert snap["opencode"]["pid"] is None
    assert snap["opencode"]["error"] != ""
    assert snap["agy"]["id"] == "agy"
    assert snap["codex"]["id"] == "codex"
    assert snap["codex"]["error"] == ""

    # shutdown_all catches broken backend exception and still shuts down all others
    reg.shutdown_all()


def test_daemon_and_ui_http_endpoints_for_dynamic_enable_disable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store = _make_store(tmp_path, monkeypatch)
    settings_mgr = EngineSettingsManager(tmp_path / "engine_settings.json")

    agy = SwarmManager(store, engine="agy")
    codex = CodexSwarmBackend(store)
    opencode = OpenCodeSwarmBackend(store, cache_path=tmp_path / "oc.json")
    kiro = KiroSwarmBackend(store, cache_path=tmp_path / "kiro.json")

    reg = EngineRegistry(
        local_backends={"agy": agy, "codex": codex, "opencode": opencode, "kiro": kiro},
        settings_mgr=settings_mgr,
    )

    monkeypatch.setattr(daemon_mod.daemon_runtime, "store", store)
    monkeypatch.setattr(daemon_mod.daemon_runtime, "engine_settings", settings_mgr)
    monkeypatch.setattr(daemon_mod.daemon_runtime, "engines", reg)
    monkeypatch.setattr(daemon_mod.daemon_runtime, "broadcast_now", lambda: None)

    d_client = TestClient(daemon_mod.app)

    # Put a running worker under opencode -> POST /api/engines/opencode/enabled(false) returns 409
    rec = store.register_managed(work_id="oc-live-1", cwd=str(tmp_path), title="OC Running", source_type="opencode")
    w = _WorkerRuntime("oc-live-1", str(tmp_path), rec)
    w.status = "running"
    w.connected = True
    opencode._workers["oc-live-1"] = w

    r_busy = d_client.post("/api/engines/opencode/enabled", json={"enabled": False})
    assert r_busy.status_code == 409
    assert "运行中" in r_busy.json()["detail"]
    assert settings_mgr.is_enabled("opencode") is True

    # Stop running state -> disable succeeds
    w.status = "idle"
    w.messages = [ChatMessage(id="m1", role="user", text="历史只读内容")]
    r_off = d_client.post("/api/engines/opencode/enabled", json={"enabled": False})
    assert r_off.status_code == 200
    assert r_off.json()["enabled"] is False
    assert settings_mgr.is_enabled("opencode") is False

    # Disabled engine blocks /api/managed/new & /api/managed/{id}/wake with 409 (no process spawned!)
    r_new = d_client.post("/api/managed/new", json={"engine": "opencode", "cwd": str(tmp_path)})
    assert r_new.status_code == 409
    r_wake = d_client.post("/api/managed/oc-live-1/wake")
    assert r_wake.status_code == 409

    # Read-only messages & preview still work while opencode is disabled!
    r_msgs = d_client.get("/api/managed/oc-live-1/messages")
    assert r_msgs.status_code == 200
    assert r_msgs.json()["messages"][0]["text"] == "历史只读内容"

    r_prev = d_client.get("/api/sessions/oc-live-1/preview")
    assert r_prev.status_code == 200
    assert r_prev.json()["messages"][0]["text"] == "历史只读内容"

    # UI server PATCH /api/engines/settings propagates 409 from daemon without flipping settings
    settings_mgr.set_enabled("opencode", True)
    w.status = "running"

    class _BridgeClient:
        async def post(self, url: str, json: dict | None = None, timeout: float = 10.0):
            path = "/" + url.split("/", 3)[-1]
            return d_client.post(path, json=json)

        async def get(self, url: str, timeout: float = 5.0):
            path = "/" + url.split("/", 3)[-1]
            return d_client.get(path)

        async def patch(self, url: str, json: dict | None = None, timeout: float = 5.0):
            path = "/" + url.split("/", 3)[-1]
            return d_client.patch(path, json=json)

    u_client = TestClient(ui_mod.app)
    with (
        patch.object(ui_mod, "_get_engine_settings_mgr", return_value=settings_mgr),
        patch.object(ui_mod, "http_client", _BridgeClient()),
        patch("zhongling.engine_settings._probe_single_cli", return_value={"installed": True, "binary_path": "/usr/bin/opencode", "version": "1.0"}),
    ):
        r_ui_409 = u_client.patch("/api/engines/settings", json={"opencode": {"enabled": False}})
        assert r_ui_409.status_code == 409
        assert settings_mgr.is_enabled("opencode") is True

        # Malformed PATCH mixing enabled=False + forbidden command key must fail 400 atomically
        # BEFORE calling 3722 (never disabling the engine as a side effect!)
        w.status = "idle"
        r_ui_rce = u_client.patch(
            "/api/engines/settings",
            json={"opencode": {"enabled": False, "command": "evil"}},
        )
        assert r_ui_rce.status_code == 400
        assert settings_mgr.is_enabled("opencode") is True

        # Once idle, UI PATCH disables opencode and returns refreshed diagnostics
        r_ui_ok = u_client.patch("/api/engines/settings", json={"opencode": {"enabled": False}})
        assert r_ui_ok.status_code == 200
        assert r_ui_ok.json()["engines"]["opencode"]["enabled"] is False
        assert r_ui_ok.json()["diagnostics"]["opencode"]["alive"] is False
