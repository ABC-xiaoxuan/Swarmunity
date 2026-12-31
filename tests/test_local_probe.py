"""Tests for same-PC zero-relay loopback discovery (`GET/OPTIONS /api/local-probe`)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from zhongling import ui_server


@pytest.fixture()
def probe_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(
        ui_server,
        "load_bridge_config",
        lambda: {
            "enabled": True,
            "relay_url": "wss://r1.smucloud.com/tunnel/ws",
            "node_id": "swfly-pc",
            "secret": "super-secret-must-never-leak",
            "local_ui_url": "http://127.0.0.1:3721",
        },
    )
    return TestClient(ui_server.app)


@pytest.mark.parametrize(
    "origin",
    [
        "https://www.smucloud.com",
        "https://v.smucloud.com",
        "https://r1.smucloud.com",
        "https://r2.smucloud.com",
        "https://r12.smucloud.com",
    ],
)
def test_local_probe_allows_whitelisted_origins_get_and_options(probe_client: TestClient, origin: str) -> None:
    r_opt = probe_client.options("/api/local-probe", headers={"Origin": origin})
    assert r_opt.status_code == 204
    assert r_opt.headers.get("access-control-allow-origin") == origin
    assert r_opt.headers.get("access-control-allow-methods") == "GET, OPTIONS"
    assert r_opt.headers.get("access-control-allow-private-network") == "true"
    assert "Origin" in (r_opt.headers.get("vary") or "")
    assert "no-store" in (r_opt.headers.get("cache-control") or "")

    r_get = probe_client.get("/api/local-probe", headers={"Origin": origin})
    assert r_get.status_code == 200
    assert r_get.headers.get("access-control-allow-origin") == origin
    assert r_get.headers.get("access-control-allow-methods") == "GET, OPTIONS"
    assert r_get.headers.get("access-control-allow-private-network") == "true"
    assert "Origin" in (r_get.headers.get("vary") or "")
    assert "no-store" in (r_get.headers.get("cache-control") or "")

    body = r_get.json()
    assert body == {
        "ok": True,
        "node_id": "swfly-pc",
        "local_ui_url": "http://127.0.0.1:3721",
    }
    assert "super-secret-must-never-leak" not in r_get.text
    assert "relay_url" not in body


@pytest.mark.parametrize(
    "origin",
    [
        "",
        "null",
        "https://evil.com",
        "http://www.smucloud.com",
        "https://www.smucloud.com.evil.com",
        "https://sub.r1.smucloud.com",
        "https://r.smucloud.com",
        "https://api.smucloud.com",
    ],
)
def test_local_probe_blocks_non_whitelisted_origins(probe_client: TestClient, origin: str) -> None:
    hdrs = {"Origin": origin} if origin else {}
    r_opt = probe_client.options("/api/local-probe", headers=hdrs)
    assert r_opt.status_code == 204
    assert "access-control-allow-origin" not in r_opt.headers
    assert "access-control-allow-private-network" not in r_opt.headers
    assert "Origin" in (r_opt.headers.get("vary") or "")
    assert "no-store" in (r_opt.headers.get("cache-control") or "")

    r_get = probe_client.get("/api/local-probe", headers=hdrs)
    assert r_get.status_code == 200
    assert "access-control-allow-origin" not in r_get.headers
    assert "access-control-allow-private-network" not in r_get.headers


def test_local_probe_sanitizes_non_loopback_url_and_blocks_bridge_forwarded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        ui_server,
        "load_bridge_config",
        lambda: {
            "enabled": True,
            "node_id": "swfly-pc",
            "secret": "top-secret",
            "local_ui_url": "https://evil.example.com:9999",
        },
    )
    client = TestClient(ui_server.app)

    r_local = client.get("/api/local-probe", headers={"Origin": "https://r1.smucloud.com"})
    assert r_local.status_code == 200
    assert r_local.json()["local_ui_url"] == "http://127.0.0.1:3721"

    # Must not be exposed across remote bridge tunnel
    r_bridge = client.get(
        "/api/local-probe",
        headers={"Origin": "https://r1.smucloud.com", "X-Swarmunity-Via-Bridge": "1"},
    )
    assert r_bridge.status_code == 403

    # Other business APIs must NOT gain CORS headers
    r_other = client.get("/api/language", headers={"Origin": "https://r1.smucloud.com"})
    assert "access-control-allow-origin" not in r_other.headers
    assert "access-control-allow-private-network" not in r_other.headers
