"""Regression tests for OTA-safe personal Custom UI override endpoints (`data/custom_ui/` & `data/custom_web/`)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from zhongling import ui_server


def test_custom_ui_manifest_files_and_traversal_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    custom_ui_dir = tmp_path / "custom_ui"
    monkeypatch.setattr(ui_server, "CUSTOM_UI_DIR", custom_ui_dir)

    client = TestClient(ui_server.app)

    # 1. Disabled when directory/files do not exist
    r0 = client.get("/api/custom-ui/manifest")
    assert r0.status_code == 200
    d0 = r0.json()
    assert d0["enabled"] is False
    assert d0["has_entry"] is False
    assert d0["has_style"] is False

    # 2. Enabled once entry.js & style.css are added
    custom_ui_dir.mkdir(parents=True)
    (custom_ui_dir / "entry.js").write_text("export function Overlay() { return null; }\n", encoding="utf-8")
    (custom_ui_dir / "style.css").write_text("body { --custom: 1; }\n", encoding="utf-8")
    (custom_ui_dir / "sub").mkdir()
    (custom_ui_dir / "sub" / "helper.js").write_text("export const x = 42;\n", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("TOP_SECRET", encoding="utf-8")

    r1 = client.get("/api/custom-ui/manifest")
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["enabled"] is True
    assert d1["has_entry"] is True
    assert d1["has_style"] is True
    assert d1["entry_url"].startswith("/api/custom-ui/files/entry.js?v=")
    assert d1["style_url"].startswith("/api/custom-ui/files/style.css?v=")

    # 3. Serve JS & CSS with proper MIME types and no-store cache control
    r_js = client.get("/api/custom-ui/files/entry.js")
    assert r_js.status_code == 200
    assert "javascript" in r_js.headers.get("content-type", "")
    assert "no-store" in r_js.headers.get("cache-control", "")
    assert "export function Overlay" in r_js.text

    r_sub = client.get("/api/custom-ui/files/sub/helper.js")
    assert r_sub.status_code == 200
    assert "export const x = 42;" in r_sub.text

    r_css = client.get("/api/custom-ui/files/style.css")
    assert r_css.status_code == 200
    assert "text/css" in r_css.headers.get("content-type", "")

    # 4. Path traversal MUST be blocked
    r_trav = client.get("/api/custom-ui/files/%2e%2e/secret.txt")
    assert r_trav.status_code in (400, 403, 404)
    assert "TOP_SECRET" not in r_trav.text


def test_custom_web_takeover_and_safe_mode_escape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    custom_web_dir = tmp_path / "custom_web"
    default_web_dir = tmp_path / "default_web"
    custom_web_dir.mkdir(parents=True)
    default_web_dir.mkdir(parents=True)

    (default_web_dir / "index.html").write_text("<html>OFFICIAL_UI</html>", encoding="utf-8")
    (custom_web_dir / "index.html").write_text("<html>CUSTOM_WEB_UI</html>", encoding="utf-8")
    (custom_web_dir / "app.js").write_text("console.log('custom');", encoding="utf-8")

    monkeypatch.setattr(ui_server, "WEB_DIR", default_web_dir)
    monkeypatch.setattr(ui_server, "CUSTOM_WEB_DIR", custom_web_dir)

    client = TestClient(ui_server.app)

    # Normal request serves custom_web/index.html
    r_custom = client.get("/")
    assert r_custom.status_code == 200
    assert "CUSTOM_WEB_UI" in r_custom.text

    # ?safe=1 bypasses custom_web and restores official UI immediately
    r_safe = client.get("/?safe=1")
    assert r_safe.status_code == 200
    assert "OFFICIAL_UI" in r_safe.text

    # Scoped assets under /api/custom-web/*
    r_asset = client.get("/api/custom-web/app.js")
    assert r_asset.status_code == 200
    assert "javascript" in r_asset.headers.get("content-type", "")
