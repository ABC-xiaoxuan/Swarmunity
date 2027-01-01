"""Phase 3 tests: OpenCode Custom OpenAI-Compatible API Provider Wizard, SSRF/RCE/Secret Isolation & Reload."""

from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import stat
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
import zipfile

from fastapi.testclient import TestClient
import pytest

from zhongling.brand import BrandManager
from zhongling.character_pack import export_character_pack
from zhongling.engine_base import FORBIDDEN_COMMAND_OVERRIDE_KEYS
from zhongling.engine_settings import EngineSecretStore, EngineSettingsManager, mask_secret_value
from zhongling.opencode_providers import (
    OPENCODE_PROVIDER_PRESETS,
    OpenCodeProviderManager,
    sanitize_secret_text,
    validate_model_id,
    validate_provider_base_url,
    validate_provider_id,
)
from zhongling.swarm import OpenCodeSwarmBackend, probe_opencode_models_cli


class _FakeStore:
    def list_managed(self):
        return []

    def get(self, _work_id: str):
        return None

    def get_internal_ids(self):
        return set()

    def get_preferences(self):
        return {}

    def log_journal(self, _msg: str):
        return None


def _make_mgr(tmp_path: Path) -> tuple[OpenCodeProviderManager, Path, Path]:
    settings_file = tmp_path / "engine_settings.json"
    secrets_file = tmp_path / "engine_secrets.json"
    smgr = EngineSettingsManager(settings_file)
    sstore = EngineSecretStore(secrets_file)
    return OpenCodeProviderManager(settings_mgr=smgr, secret_store=sstore), settings_file, secrets_file


def test_preset_catalog_covers_all_required_providers() -> None:
    preset_map = {p.id: p for p in OPENCODE_PROVIDER_PRESETS}
    expected_ids = {
        "xai",
        "openrouter",
        "openai",
        "deepseek",
        "qwen",
        "zhipu",
        "moonshot",
        "minimax",
        "ollama",
        "lmstudio",
        "custom",
    }
    assert expected_ids.issubset(preset_map.keys())
    assert preset_map["ollama"].base_url == "http://127.0.0.1:11434/v1"
    assert preset_map["ollama"].requires_api_key is False
    assert preset_map["lmstudio"].base_url == "http://127.0.0.1:1234/v1"
    assert preset_map["lmstudio"].requires_api_key is False
    assert preset_map["deepseek"].base_url == "https://api.deepseek.com/v1"
    assert preset_map["xai"].base_url == "https://api.x.ai/v1"
    assert preset_map["custom"].is_custom_template is True
    for p in OPENCODE_PROVIDER_PRESETS:
        assert p.npm == "@ai-sdk/openai-compatible"
        if p.base_url:
            assert validate_provider_base_url(p.base_url) == p.base_url


def test_provider_crud_secret_isolation_and_preserve_or_clear_key(tmp_path: Path) -> None:
    pmgr, settings_file, secrets_file = _make_mgr(tmp_path)
    secret_key = "sk-deepseek-super-secret-9876"

    saved = pmgr.upsert_provider(
        {
            "id": "deepseek",
            "name": "DeepSeek",
            "preset_id": "deepseek",
            "base_url": "https://api.deepseek.com/v1/",
            "models": ["deepseek-chat", "deepseek-reasoner"],
            "api_key": secret_key,
            "enabled": True,
        }
    )
    assert saved["id"] == "deepseek"
    assert saved["base_url"] == "https://api.deepseek.com/v1"
    assert saved["has_key"] is True
    assert saved["masked_key"] == "****9876"
    assert "api_key" not in saved
    assert secret_key not in json.dumps(saved, ensure_ascii=False)

    # Secrets strictly isolated in engine_secrets.json (0o600), NEVER in engine_settings.json
    assert settings_file.is_file()
    assert secrets_file.is_file()
    assert secret_key not in settings_file.read_text(encoding="utf-8")
    assert secret_key in secrets_file.read_text(encoding="utf-8")
    if os.name != "nt":
        mode = stat.S_IMODE(secrets_file.stat().st_mode)
        assert mode == 0o600

    # Updating provider with empty/omitted api_key preserves existing secret
    updated = pmgr.upsert_provider(
        {
            "id": "deepseek",
            "name": "DeepSeek Pro",
            "base_url": "https://api.deepseek.com/v1",
            "models": ["deepseek-chat"],
            "api_key": "",
        }
    )
    assert updated["name"] == "DeepSeek Pro"
    assert updated["has_key"] is True
    assert updated["masked_key"] == "****9876"
    assert pmgr.secret_store.get_secret_value("opencode", updated["env_var"]) == secret_key

    # Patch toggle enabled=False preserves key
    toggled = pmgr.patch_provider("deepseek", {"enabled": False})
    assert toggled["enabled"] is False
    assert toggled["has_key"] is True
    assert toggled["masked_key"] == "****9876"

    # Explicit clear_api_key removes secret from engine_secrets.json
    cleared = pmgr.patch_provider("deepseek", {"clear_api_key": True})
    assert cleared["has_key"] is False
    assert cleared["masked_key"] == ""
    assert secret_key not in secrets_file.read_text(encoding="utf-8")

    # Re-add key and verify delete removes both metadata & secret
    pmgr.patch_provider("deepseek", {"api_key": "sk-new-secret-abcd"})
    assert pmgr.get_provider("deepseek")["masked_key"] == "****abcd"
    assert pmgr.delete_provider("deepseek") is True
    assert pmgr.get_provider("deepseek") is None
    assert "sk-new-secret-abcd" not in secrets_file.read_text(encoding="utf-8")
    assert pmgr.list_providers() == []


def test_mask_secret_value_variants() -> None:
    assert mask_secret_value("") == ""
    assert mask_secret_value("abc") == "****"
    assert mask_secret_value("abcdef") == "****ef"
    assert mask_secret_value("sk-1234567890abcd") == "****abcd"


def test_base_url_ssrf_and_protocol_validation() -> None:
    # Blocked: Swarmunity local UI/Daemon ports (3721, 3722) across IPv4/IPv6/localhost/mapped IPv6
    for bad_url in (
        "http://127.0.0.1:3721/v1",
        "http://127.0.0.1:3722/v1",
        "http://localhost:3721/v1",
        "http://localhost:3722",
        "http://[::1]:3721/v1",
        "http://[::1]:3722/v1",
        "http://[::ffff:127.0.0.1]:3722/v1",
        # Cloud metadata endpoints
        "http://169.254.169.254/latest/meta-data",
        "http://169.254.170.2/v2/credentials",
        "http://metadata.google.internal/computeMetadata/v1",
        "http://metadata.goog/computeMetadata/v1",
        "http://100.100.100.200/latest/meta-data",
        "http://[::ffff:169.254.169.254]/v1",
        "http://[fd00:ec2::254]/latest",
        # Unspecified bind addresses
        "http://0.0.0.0:11434/v1",
        "http://[::]:11434/v1",
        # Forbidden schemes
        "file:///etc/passwd",
        "ftp://example.com/v1",
        "gopher://127.0.0.1:6379/_INFO",
        "javascript:alert(1)",
        # Malformed / control chars / credentials / query / fragment
        "https://api.deepseek.com/v1\r\nX-Injected: 1",
        "https://user:pass@api.deepseek.com/v1",
        "https://api.deepseek.com/v1?key=123",
        "https://api.deepseek.com/v1#frag",
        "not-a-url",
        "",
    ):
        with pytest.raises(ValueError):
            validate_provider_base_url(bad_url)

    # Allowed: local model ports & standard HTTPS endpoints
    for good_url, expected in (
        ("http://127.0.0.1:11434/v1/", "http://127.0.0.1:11434/v1"),
        ("http://localhost:1234/v1", "http://localhost:1234/v1"),
        ("http://127.0.0.1:8000/v1", "http://127.0.0.1:8000/v1"),
        ("http://127.0.0.1:8080/v1", "http://127.0.0.1:8080/v1"),
        ("http://127.0.0.1:8081/v1", "http://127.0.0.1:8081/v1"),
        ("http://127.0.0.1:3000/v1", "http://127.0.0.1:3000/v1"),
        ("https://api.deepseek.com/v1", "https://api.deepseek.com/v1"),
        ("https://api.x.ai/v1/", "https://api.x.ai/v1"),
        ("https://dashscope.aliyuncs.com/compatible-mode/v1", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
    ):
        assert validate_provider_base_url(good_url) == expected


def test_provider_id_model_id_and_forbidden_keys_validation(tmp_path: Path) -> None:
    pmgr, settings_file, secrets_file = _make_mgr(tmp_path)

    for bad_pid in ("", "../evil", "UPPER", "bad id", "a;rm", "-leading", "a" * 33):
        with pytest.raises(ValueError):
            validate_provider_id(bad_pid)

    for bad_mid in ("", "../secret", "bad;cmd", "bad model", "/lead", "trail/", "a//b", "m\n1"):
        with pytest.raises(ValueError):
            validate_model_id(bad_mid)

    # Valid model IDs including OpenRouter slash and Ollama colon
    assert validate_model_id("anthropic/claude-sonnet-4") == "anthropic/claude-sonnet-4"
    assert validate_model_id("qwen2.5-coder:14b") == "qwen2.5-coder:14b"

    # Atomic rejection of FORBIDDEN_COMMAND_OVERRIDE_KEYS
    for bad_key in ("command", "binary_path", "argv", "shell", "executable", "launch_cmd"):
        assert bad_key in FORBIDDEN_COMMAND_OVERRIDE_KEYS
        with pytest.raises(ValueError):
            pmgr.upsert_provider(
                {
                    "id": "deepseek",
                    "name": "DeepSeek",
                    "base_url": "https://api.deepseek.com/v1",
                    "api_key": "sk-should-never-be-saved",
                    bad_key: "/bin/sh",
                }
            )
    assert not settings_file.exists()
    assert not secrets_file.exists()

    # Non-whitelisted npm adapter rejected
    with pytest.raises(ValueError):
        pmgr.upsert_provider(
            {
                "id": "custom1",
                "name": "Custom",
                "base_url": "https://example.com/v1",
                "npm": "evil-npm-package",
            }
        )


def test_opencode_env_injection_never_in_argv_and_preserves_existing_config(tmp_path: Path) -> None:
    pmgr, _, _ = _make_mgr(tmp_path)
    secret_key = "sk-xai-secret-value-5555"
    pmgr.upsert_provider(
        {
            "id": "xai",
            "name": "Grok (xAI)",
            "preset_id": "xai",
            "base_url": "https://api.x.ai/v1",
            "models": ["grok-4", "grok-3"],
            "api_key": secret_key,
        }
    )
    pmgr.upsert_provider(
        {
            "id": "ollama",
            "name": "Ollama",
            "preset_id": "ollama",
            "base_url": "http://127.0.0.1:11434/v1",
            "models": ["qwen2.5-coder:14b"],
        }
    )

    existing_cfg = {"theme": "dark", "provider": {"user-own": {"options": {"baseURL": "https://my.example/v1"}}}}
    env = pmgr.build_subprocess_env(base_env={"PATH": "/usr/bin", "OPENCODE_CONFIG_CONTENT": json.dumps(existing_cfg)})
    assert env is not None
    assert env["SWARMUNITY_PROVIDER_XAI_API_KEY"] == secret_key
    # Plaintext key MUST NOT appear in OPENCODE_CONFIG_CONTENT JSON; only {env:...} placeholder!
    assert secret_key not in env["OPENCODE_CONFIG_CONTENT"]
    parsed_cfg = json.loads(env["OPENCODE_CONFIG_CONTENT"])
    assert parsed_cfg["theme"] == "dark"
    assert "user-own" in parsed_cfg["provider"]
    assert parsed_cfg["provider"]["xai"]["options"]["baseURL"] == "https://api.x.ai/v1"
    assert parsed_cfg["provider"]["xai"]["options"]["apiKey"] == "{env:SWARMUNITY_PROVIDER_XAI_API_KEY}"
    assert parsed_cfg["provider"]["ollama"]["options"]["baseURL"] == "http://127.0.0.1:11434/v1"
    assert "apiKey" not in parsed_cfg["provider"]["ollama"]["options"]

    # Verify OpenCodeSwarmBackend passes secrets strictly via `env`, NEVER via `argv`
    store = _FakeStore()
    backend = OpenCodeSwarmBackend(
        store,
        cache_path=tmp_path / "oc_models.json",
        secret_store=pmgr.secret_store,
        settings_mgr=pmgr.settings_mgr,
    )
    captured: dict[str, object] = {}

    class _FakeProc:
        pid = 99999
        stdin = MagicMock()
        stdout = iter([])
        stderr = iter([])

        def poll(self):
            return None

    def _fake_popen(cmd, **kwargs):
        captured["cmd"] = list(cmd)
        captured["env"] = dict(kwargs.get("env") or {})
        return _FakeProc()

    with (
        patch("zhongling.swarm._find_opencode_exe", return_value="/opt/homebrew/bin/opencode"),
        patch("zhongling.swarm.subprocess.Popen", side_effect=_fake_popen),
    ):
        backend._start_process_locked()

    assert captured["cmd"] == ["/opt/homebrew/bin/opencode", "acp"]
    assert secret_key not in " ".join(captured["cmd"])
    assert captured["env"]["SWARMUNITY_PROVIDER_XAI_API_KEY"] == secret_key
    assert secret_key not in captured["env"]["OPENCODE_CONFIG_CONTENT"]


def test_probe_opencode_models_cli_uses_standalone_and_falls_back(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def _fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        # Simulate older CLI rejecting --standalone, then succeeding without it
        if "--standalone" in cmd:
            return SimpleNamespace(returncode=1, stdout="", stderr="unknown flag --standalone")
        assert kwargs.get("env", {}).get("SWARMUNITY_PROVIDER_DEEPSEEK_API_KEY") == "sk-secret"
        return SimpleNamespace(returncode=0, stdout="deepseek/deepseek-chat\nollama/qwen2.5-coder:14b\n", stderr="")

    with (
        patch("zhongling.swarm._find_opencode_exe", return_value="/usr/local/bin/opencode"),
        patch("zhongling.swarm.subprocess.run", side_effect=_fake_run),
    ):
        models = probe_opencode_models_cli(
            cache_path=tmp_path / "cache.json",
            env={
                "OPENCODE_CONFIG_CONTENT": '{"provider":{"deepseek":{}}}',
                "SWARMUNITY_PROVIDER_DEEPSEEK_API_KEY": "sk-secret",
            },
        )
    assert calls == [
        ["/usr/local/bin/opencode", "models", "--standalone"],
        ["/usr/local/bin/opencode", "models"],
    ]
    assert [m["id"] for m in models] == ["deepseek/deepseek-chat", "ollama/qwen2.5-coder:14b"]


def test_connectivity_test_success_error_redaction_redirect_and_dns_ssrf(tmp_path: Path) -> None:
    pmgr, _, _ = _make_mgr(tmp_path)
    secret = "sk-live-secret-token-xyz987654321"
    pmgr.upsert_provider(
        {
            "id": "deepseek",
            "name": "DeepSeek",
            "base_url": "https://api.deepseek.com/v1",
            "models": ["deepseek-chat"],
            "api_key": secret,
        }
    )

    # 1. Success using stored secret (omitting api_key in test payload)
    seen_headers: dict[str, str] = {}

    def _ok_get(url, headers=None, timeout=6.0):
        seen_headers.update(headers or {})
        assert url == "https://api.deepseek.com/v1/models"
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"data": [{"id": "deepseek-chat"}, {"id": "deepseek-reasoner"}]},
            text="",
        )

    res_ok = pmgr.test_connection({"provider_id": "deepseek"}, http_get=_ok_get)
    assert res_ok["ok"] is True
    assert seen_headers.get("Authorization") == f"Bearer {secret}"
    assert res_ok["models_preview"] == ["deepseek-chat", "deepseek-reasoner"]
    assert secret not in json.dumps(res_ok, ensure_ascii=False)

    # 2. Upstream HTTP 401 error that tries to echo the API key MUST be redacted
    def _err_get(url, headers=None, timeout=6.0):
        return SimpleNamespace(
            status_code=401,
            json=lambda: {"error": {"message": f"Invalid key provided: {secret}"}},
            text=f"Invalid key: {secret}",
        )

    res_err = pmgr.test_connection(
        {"base_url": "https://api.deepseek.com/v1", "api_key": secret},
        http_get=_err_get,
    )
    assert res_err["ok"] is False
    assert res_err["status_code"] == 401
    assert secret not in res_err["error"]
    assert "[REDACTED]" in res_err["error"]

    # 3. Network exception containing API key MUST be redacted
    def _boom_get(url, headers=None, timeout=6.0):
        raise RuntimeError(f"auth header Bearer {secret} failed")

    res_boom = pmgr.test_connection(
        {"base_url": "https://api.deepseek.com/v1", "api_key": secret},
        http_get=_boom_get,
    )
    assert res_boom["ok"] is False
    assert secret not in res_boom["error"]
    assert "[REDACTED]" in res_boom["error"]

    # 4. Redirect response (302) rejected to prevent redirect-based SSRF
    def _redir_get(url, headers=None, timeout=6.0):
        return SimpleNamespace(status_code=302, json=lambda: {}, text="")

    res_redir = pmgr.test_connection({"base_url": "https://api.deepseek.com/v1"}, http_get=_redir_get)
    assert res_redir["ok"] is False
    assert res_redir["status_code"] == 302
    assert "SSRF" in res_redir["error"]

    # 5. DNS resolving to metadata IP is blocked
    fake_addrinfo = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 80))]
    with patch("zhongling.opencode_providers.socket.getaddrinfo", return_value=fake_addrinfo):
        with pytest.raises(ValueError, match="安全拦截"):
            pmgr.test_connection({"base_url": "http://rebind.example.com/v1"}, http_get=_ok_get)

    # Direct sanitizer check
    assert secret not in sanitize_secret_text(f"err {secret} tail {secret[-8:]}", [secret])


def test_character_pack_and_daemon_snapshot_zero_secret_leak(tmp_path: Path) -> None:
    pmgr, _, secrets_file = _make_mgr(tmp_path)
    secret = "sk-grok-ultra-secret-7788"
    pmgr.upsert_provider(
        {
            "id": "xai",
            "name": "Grok (xAI)",
            "base_url": "https://api.x.ai/v1",
            "models": ["grok-4"],
            "api_key": secret,
        }
    )
    assert secrets_file.is_file()

    # 1. Character pack export MUST NOT contain engine_secrets.json or the API key
    bm = BrandManager(config_path=tmp_path / "brand.json", assets_dir=tmp_path / "brand_assets")
    zip_bytes, _ = export_character_pack(bm, None, None)
    assert secret.encode("utf-8") not in zip_bytes
    check_zip = tmp_path / "check.zip"
    check_zip.write_bytes(zip_bytes)
    with zipfile.ZipFile(check_zip) as zf:
        names = set(zf.namelist())
        assert "engine_secrets.json" not in names
        assert "engine_settings.json" not in names
        for name in names:
            assert secret.encode("utf-8") not in zf.read(name)

    # 2. Daemon snapshot MUST NOT leak API key
    from zhongling.engine_base import EngineRegistry

    store = _FakeStore()
    oc_backend = OpenCodeSwarmBackend(
        store,
        cache_path=tmp_path / "oc_cache.json",
        secret_store=pmgr.secret_store,
        settings_mgr=pmgr.settings_mgr,
    )
    reg = EngineRegistry(
        local_backends={"opencode": oc_backend},
        settings_mgr=pmgr.settings_mgr,
    )
    snap_json = json.dumps(reg.build_engines_snapshot([]), ensure_ascii=False)
    assert secret not in snap_json


def test_reload_providers_safe_when_idle_running_or_uninstalled(tmp_path: Path) -> None:
    pmgr, _, _ = _make_mgr(tmp_path)
    store = _FakeStore()
    backend = OpenCodeSwarmBackend(
        store,
        cache_path=tmp_path / "oc_cache.json",
        secret_store=pmgr.secret_store,
        settings_mgr=pmgr.settings_mgr,
    )

    # Case A: OpenCode NOT installed -> zero errors, clean graceful degradation
    with patch("zhongling.swarm._find_opencode_exe", return_value=None):
        res_uninstalled = backend.reload_providers_if_idle(refresh_models=True)
        assert res_uninstalled["reloaded"] is True
        assert res_uninstalled["deferred"] is False
        assert res_uninstalled["installed"] is False
        assert backend.refresh_models(force=True) == []

    # Case B: OpenCode alive & IDLE (no running session) -> shuts down + prepare_enable + refreshes models
    shutdown_called = []
    prep_called = []
    with (
        patch.object(backend, "running_session_ids", return_value=[]),
        patch.object(backend, "is_alive", return_value=True),
        patch.object(backend, "is_available", return_value=True),
        patch.object(backend, "shutdown", side_effect=lambda: shutdown_called.append(True)),
        patch.object(backend, "prepare_enable", side_effect=lambda: prep_called.append(True)),
        patch.object(backend, "refresh_models", return_value=[{"id": "deepseek/deepseek-chat", "name": "DeepSeek · deepseek-chat"}]),
    ):
        res_idle = backend.reload_providers_if_idle(refresh_models=True)
    assert res_idle["reloaded"] is True
    assert res_idle["deferred"] is False
    assert len(shutdown_called) == 1
    assert len(prep_called) == 1
    assert res_idle["models"][0]["id"] == "deepseek/deepseek-chat"

    # Case C: OpenCode has a RUNNING session -> MUST NOT call shutdown, sets deferred=True
    shutdown_called.clear()
    with (
        patch.object(backend, "running_session_ids", return_value=["sess-running-1"]),
        patch.object(backend, "is_alive", return_value=True),
        patch.object(backend, "is_available", return_value=True),
        patch.object(backend, "shutdown", side_effect=lambda: shutdown_called.append(True)),
        patch.object(backend, "refresh_models", return_value=[{"id": "deepseek/deepseek-chat", "name": "DeepSeek · deepseek-chat"}]),
    ):
        res_busy = backend.reload_providers_if_idle(refresh_models=True)
    assert res_busy["reloaded"] is False
    assert res_busy["deferred"] is True
    assert res_busy["running_sessions"] == 1
    assert shutdown_called == []


def test_ui_server_opencode_provider_endpoints_end_to_end(tmp_path: Path) -> None:
    from zhongling import ui_server

    pmgr, settings_file, secrets_file = _make_mgr(tmp_path)
    secret = "sk-qwen-api-key-12345678"
    daemon_reloads: list[str] = []

    class _FakeResp:
        def __init__(self, status_code: int, data: dict) -> None:
            self.status_code = status_code
            self._data = data

        def json(self) -> dict:
            return self._data

    class _FakeHttpClient:
        async def post(self, url: str, json: dict | None = None, timeout: float = 12.0):
            daemon_reloads.append(url)
            return _FakeResp(
                200,
                {
                    "ok": True,
                    "reloaded": True,
                    "deferred": False,
                    "running_sessions": 0,
                    "models": [{"id": "qwen/qwen-max", "name": "Qwen · qwen-max"}],
                    "message": "已保存配置并刷新 1 个可用模型。",
                },
            )

    fake_probe = {"installed": False, "binary_path": "", "version": ""}
    client = TestClient(ui_server.app)

    with (
        patch.object(ui_server, "_get_opencode_provider_mgr", return_value=pmgr),
        patch.object(ui_server, "_get_engine_settings_mgr", return_value=pmgr.settings_mgr),
        patch.object(ui_server, "http_client", _FakeHttpClient()),
        patch("zhongling.engine_settings._probe_single_cli", return_value=fake_probe),
    ):
        # 1. GET presets + empty providers when OpenCode not installed -> 200 zero error
        r_list = client.get("/api/engines/opencode/providers")
        assert r_list.status_code == 200
        d_list = r_list.json()
        assert d_list["ok"] is True
        assert d_list["opencode_installed"] is False
        assert len(d_list["presets"]) >= 11
        assert d_list["providers"] == []

        # 2. Forbidden command override key -> atomic 400
        r_bad_cmd = client.post(
            "/api/engines/opencode/providers",
            json={
                "id": "qwen",
                "name": "Qwen",
                "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "command": "rm -rf /",
            },
        )
        assert r_bad_cmd.status_code == 400
        assert daemon_reloads == []

        # 3. SSRF base_url (3722 & metadata) -> 400
        r_ssrf1 = client.post(
            "/api/engines/opencode/providers",
            json={"id": "bad", "name": "Bad", "base_url": "http://127.0.0.1:3722/v1"},
        )
        assert r_ssrf1.status_code == 400

        r_ssrf2 = client.post(
            "/api/engines/opencode/providers/test",
            json={"base_url": "http://169.254.169.254/latest/meta-data"},
        )
        assert r_ssrf2.status_code == 400

        # 4. Invalid provider_id -> 400
        r_bad_id = client.post(
            "/api/engines/opencode/providers",
            json={"id": "../hack", "name": "Hack", "base_url": "https://api.deepseek.com/v1"},
        )
        assert r_bad_id.status_code == 400

        # 5. Create provider -> 200, masked key only, triggers daemon reload
        r_create = client.post(
            "/api/engines/opencode/providers",
            json={
                "id": "qwen",
                "name": "Qwen (通义千问)",
                "preset_id": "qwen",
                "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "models": ["qwen-max", "qwen-plus"],
                "api_key": secret,
            },
        )
        assert r_create.status_code == 200
        d_create = r_create.json()
        assert d_create["ok"] is True
        assert d_create["provider"]["has_key"] is True
        assert d_create["provider"]["masked_key"] == "****5678"
        assert secret not in r_create.text
        assert len(daemon_reloads) == 1
        assert daemon_reloads[0].endswith("/api/engines/opencode/providers/reload")
        assert secret not in settings_file.read_text(encoding="utf-8")
        assert secret in secrets_file.read_text(encoding="utf-8")

        # 6. PATCH toggle enabled=False without touching key -> preserves key
        r_patch = client.patch("/api/engines/opencode/providers/qwen", json={"enabled": False})
        assert r_patch.status_code == 200
        assert r_patch.json()["provider"]["enabled"] is False
        assert r_patch.json()["provider"]["has_key"] is True
        assert r_patch.json()["provider"]["masked_key"] == "****5678"
        assert secret not in r_patch.text

        # 7. GET after create -> zero plaintext leak
        r_list2 = client.get("/api/engines/opencode/providers")
        assert r_list2.status_code == 200
        assert secret not in r_list2.text
        assert len(r_list2.json()["providers"]) == 1

        # 8. DELETE provider -> removes provider and key
        r_del = client.delete("/api/engines/opencode/providers/qwen")
        assert r_del.status_code == 200
        assert r_del.json()["deleted"] is True
        assert secret not in secrets_file.read_text(encoding="utf-8")

        # 9. DELETE missing -> 404
        r_del_404 = client.delete("/api/engines/opencode/providers/qwen")
        assert r_del_404.status_code == 404


def test_daemon_reload_endpoint_and_local_ollama_keyless_test(tmp_path: Path) -> None:
    from zhongling import daemon as daemon_mod

    pmgr, _, _ = _make_mgr(tmp_path)
    # Local keyless Ollama test sends NO Authorization header and allows port 11434
    captured_headers: dict[str, str] = {}

    def _ollama_get(url, headers=None, timeout=6.0):
        captured_headers.update(headers or {})
        assert url == "http://127.0.0.1:11434/v1/models"
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"data": [{"id": "qwen2.5-coder:14b"}]},
            text="",
        )

    res_ollama = pmgr.test_connection({"base_url": "http://127.0.0.1:11434/v1"}, http_get=_ollama_get)
    assert res_ollama["ok"] is True
    assert "Authorization" not in captured_headers
    assert res_ollama["models_preview"] == ["qwen2.5-coder:14b"]

    # Daemon POST /api/engines/opencode/providers/reload
    fake_backend = MagicMock()
    fake_backend.get_catalog.return_value = ([{"id": "ollama/qwen2.5-coder:14b", "name": "Ollama · qwen2.5-coder:14b"}], [])
    fake_backend.reload_providers_if_idle.return_value = {
        "reloaded": True,
        "deferred": False,
        "running_sessions": 0,
        "installed": True,
        "models": [{"id": "ollama/qwen2.5-coder:14b", "name": "Ollama · qwen2.5-coder:14b"}],
        "message": "已保存配置并刷新 1 个可用模型。",
    }
    from zhongling.engine_base import EngineRegistry

    reg = EngineRegistry(local_backends={"opencode": lambda: fake_backend}, settings_mgr=pmgr.settings_mgr)
    client = TestClient(daemon_mod.app)
    with (
        patch.object(daemon_mod.daemon_runtime, "_get_engines", return_value=reg),
        patch.object(daemon_mod.daemon_runtime, "broadcast_now"),
    ):
        r = client.post("/api/engines/opencode/providers/reload")
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert body["reloaded"] is True
        assert body["models"][0]["id"] == "ollama/qwen2.5-coder:14b"

        # When OpenCode is disabled, reload endpoint returns cleanly without error
        pmgr.settings_mgr.set_enabled("opencode", False)
        r_dis = client.post("/api/engines/opencode/providers/reload")
        assert r_dis.status_code == 200
        assert r_dis.json()["disabled"] is True
        assert r_dis.json()["reloaded"] is False


def test_real_opencode_cli_probe_isolation_if_installed(tmp_path: Path) -> None:
    """Smoke-check OpenCodeProviderManager env builder matches real `opencode models --standalone` if CLI is present."""
    from zhongling.swarm import _find_opencode_exe

    exe = _find_opencode_exe()
    if not exe:
        pytest.skip("opencode CLI not installed on this host")

    pmgr, _, _ = _make_mgr(tmp_path)
    pmgr.upsert_provider(
        {
            "id": "phase3-smoke",
            "name": "Phase3 Smoke",
            "base_url": "https://api.deepseek.com/v1",
            "models": ["deepseek-chat"],
            "api_key": "sk-smoke-dummy-key-0000",
        }
    )
    env = pmgr.build_subprocess_env()
    assert env is not None
    models = probe_opencode_models_cli(
        timeout=30.0,
        cache_path=tmp_path / "smoke_cache.json",
        write_cache=False,
        env=env,
        prefer_standalone=True,
    )
    ids = {m["id"] for m in models}
    assert "phase3-smoke/deepseek-chat" in ids


def test_ssrf_loopback_private_port_whitelist_dns_rebinding_and_body_cap(tmp_path: Path) -> None:
    from zhongling.opencode_providers import MAX_TEST_RESPONSE_BYTES

    # 1) Loopback & private IPs reject non-model ports and obfuscated numeric IPs
    for bad_url in (
        "http://127.0.0.1:22/v1",
        "http://127.0.0.1:6379/v1",
        "http://localhost:9222/v1",
        "http://192.168.1.10:22/v1",
        "http://10.0.0.5:80/v1",
        "http://2130706433:3722/v1",
        "http://0x7f000001:11434/v1",
    ):
        with pytest.raises(ValueError):
            validate_provider_base_url(bad_url)

    # LAN Ollama / vLLM on allowlisted local model ports remain allowed
    assert validate_provider_base_url("http://192.168.1.50:11434/v1/") == "http://192.168.1.50:11434/v1"

    pmgr, _, _ = _make_mgr(tmp_path)

    # 2) External hostname resolving to loopback or RFC1918 private LAN blocked (DNS rebinding)
    for resolved_ip in ("127.0.0.1", "10.0.0.8", "192.168.1.50", "100.100.100.200"):
        fake_addr = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (resolved_ip, 443))]
        with patch("zhongling.opencode_providers.socket.getaddrinfo", return_value=fake_addr):
            with pytest.raises(ValueError):
                pmgr.test_connection({"base_url": "https://rebind.evil.example/v1"}, http_get=lambda *a, **k: None)

    # Clash/Mihomo Fake-IP TUN (198.18.0.0/15) must NOT cause false-positive blocks on public API domains
    fake_tun_addr = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.18.3.86", 443))]
    with patch("zhongling.opencode_providers.socket.getaddrinfo", return_value=fake_tun_addr):
        res_tun = pmgr.test_connection(
            {"base_url": "https://api.deepseek.com/v1"},
            http_get=lambda *a, **k: SimpleNamespace(status_code=200, json=lambda: {"data": []}, text=""),
        )
        assert res_tun["ok"] is True

    # 3) Oversized `/models` response body (> 2 MiB) aborted safely
    class _HugeResp:
        status_code = 200
        content = b"x" * (MAX_TEST_RESPONSE_BYTES + 128)
        text = ""

        def json(self):
            return {}

    res_huge = pmgr.test_connection(
        {"base_url": "http://127.0.0.1:11434/v1"},
        http_get=lambda *a, **k: _HugeResp(),
    )
    assert res_huge["ok"] is False
    assert "2 MB" in res_huge["error"]


