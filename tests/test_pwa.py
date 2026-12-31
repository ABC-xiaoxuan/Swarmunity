from __future__ import annotations

import importlib.util
from pathlib import Path

from fastapi.testclient import TestClient

from zhongling import relay as relay_mod
from zhongling import ui_server
from zhongling.pwa_assets import PWA_DISK_FILES, PWA_STRICT_CSP, normalize_url_prefix

ROOT = Path(__file__).resolve().parent.parent


def _load_script_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_relay_pwa_routes_mime_headers_csp_and_subpath():
    client = TestClient(relay_mod.app)

    # /pwa -> 302 /pwa/ without auth
    r_redir = client.get("/pwa", follow_redirects=False)
    assert r_redir.status_code == 302
    assert r_redir.headers["location"] == "/pwa/"
    assert r_redir.headers.get("content-security-policy") == PWA_STRICT_CSP
    assert r_redir.headers.get("referrer-policy") == "no-referrer"
    assert "service-worker-allowed" not in {k.lower() for k in r_redir.headers}

    # Subpath prefix (/zl) preserved cleanly
    r_zl = client.get("/pwa", headers={"X-Forwarded-Prefix": "/zl"}, follow_redirects=False)
    assert r_zl.status_code == 302
    assert r_zl.headers["location"] == "/zl/pwa/"

    # /pwa/ shell HTML
    r_home = client.get("/pwa/", headers={"Host": "r1.smucloud.com"})
    assert r_home.status_code == 200
    assert r_home.headers["content-type"].startswith("text/html")
    assert r_home.headers.get("cache-control") == "no-cache"
    assert r_home.headers.get("content-security-policy") == PWA_STRICT_CSP
    assert r_home.headers.get("referrer-policy") == "no-referrer"
    assert r_home.headers.get("x-frame-options") == "DENY"
    assert r_home.headers.get("x-content-type-options") == "nosniff"
    assert "service-worker-allowed" not in {k.lower() for k in r_home.headers}
    assert 'href="./manifest.webmanifest"' in r_home.text
    assert 'href="./icons/apple-touch-icon.png"' in r_home.text
    assert 'href="/"' in r_home.text
    assert "r1.smucloud.com" in r_home.text

    # manifest.webmanifest at root and subpath
    r_man = client.get("/pwa/manifest.webmanifest")
    assert r_man.status_code == 200
    assert r_man.headers["content-type"].startswith("application/manifest+json")
    assert r_man.headers.get("cache-control") == "no-cache"
    assert r_man.headers.get("content-security-policy") == PWA_STRICT_CSP
    assert "service-worker-allowed" not in {k.lower() for k in r_man.headers}
    manifest = r_man.json()
    assert manifest["id"] == "/pwa/"
    assert manifest["start_url"] == "/"
    assert manifest["scope"] == "/"
    assert manifest["display"] == "standalone"
    assert {ic["src"] for ic in manifest["icons"]} == {
        "./icons/icon-192.png",
        "./icons/icon-512.png",
        "./icons/maskable-512.png",
    }

    r_man_zl = client.get("/pwa/manifest.webmanifest", headers={"X-Forwarded-Prefix": "/zl"})
    assert r_man_zl.status_code == 200
    man_zl = r_man_zl.json()
    assert man_zl["id"] == "/zl/pwa/"
    assert man_zl["start_url"] == "/zl/"
    assert man_zl["scope"] == "/zl/"

    # sw.js, register.js, app.js, app.css, and 4 PNG icons
    for rel, expected_mime in PWA_DISK_FILES.items():
        r = client.get(f"/pwa/{rel}")
        assert r.status_code == 200, rel
        assert r.headers["content-type"].startswith(expected_mime.split(";")[0]), rel
        assert r.headers.get("cache-control") == "no-cache"
        assert r.headers.get("content-security-policy") == PWA_STRICT_CSP
        assert r.headers.get("referrer-policy") == "no-referrer"
        assert "service-worker-allowed" not in {k.lower() for k in r.headers}
        if rel.endswith(".png"):
            assert r.content.startswith(b"\x89PNG\r\n\x1a\n")

    # HEAD support
    r_head = client.head("/pwa/sw.js")
    assert r_head.status_code == 200
    assert r_head.content == b""
    assert r_head.headers["content-type"].startswith("text/javascript")
    assert r_head.headers.get("cache-control") == "no-cache"
    assert "service-worker-allowed" not in {k.lower() for k in r_head.headers}

    # Verify sw.js strictly caches only the fixed /pwa/ allowlist (no auth/range/query/nav caching)
    sw_text = client.get("/pwa/sw.js").text
    assert "req.headers.has('authorization')" in sw_text
    assert "req.headers.has('range')" in sw_text
    assert "if (!files.has(url)) return;" in sw_text


def test_relay_pwa_path_traversal_and_csp_isolation():
    client = TestClient(relay_mod.app)

    # Path traversal and non-allowlisted paths must fail closed with 404
    bad_paths = [
        "/pwa/unknown.txt",
        "/pwa/icons/evil.png",
        "/pwa/..%2Flogin.html",
        "/pwa/..%2F..%2Frelay_server.json",
        "/pwa/icons/..%2Fsw.js",
        "/pwa/..\\login.html",
    ]
    for path in bad_paths:
        r = client.get(path, follow_redirects=False)
        assert r.status_code == 404, f"{path} -> {r.status_code}"
        assert "service-worker-allowed" not in {k.lower() for k in r.headers}

    # CSP isolation: /login, /, /relay/health, /api/e2ee/status must NEVER inherit PWA_STRICT_CSP
    r_login = client.get("/login")
    assert r_login.status_code == 200
    assert r_login.headers.get("content-security-policy") != PWA_STRICT_CSP
    assert "service-worker-allowed" not in {k.lower() for k in r_login.headers}
    assert 'href="pwa/manifest.webmanifest"' in r_login.text
    assert 'href="pwa/icons/apple-touch-icon.png"' in r_login.text

    r_root = client.get("/", follow_redirects=False)
    assert r_root.status_code == 302
    assert r_root.headers.get("content-security-policy") != PWA_STRICT_CSP
    assert "service-worker-allowed" not in {k.lower() for k in r_root.headers}

    r_health = client.get("/relay/health")
    assert r_health.status_code == 200
    assert r_health.headers.get("content-security-policy") != PWA_STRICT_CSP

    r_e2ee = client.get("/api/e2ee/status")
    assert r_e2ee.status_code == 401
    assert r_e2ee.headers.get("content-security-policy") != PWA_STRICT_CSP


def test_local_ui_server_pwa_routes_and_workbench_index():
    client = TestClient(ui_server.app)

    r_redir = client.get("/pwa", follow_redirects=False)
    assert r_redir.status_code == 302
    assert r_redir.headers["location"] == "/pwa/"

    r_man = client.get("/pwa/manifest.webmanifest")
    assert r_man.status_code == 200
    assert r_man.headers["content-type"].startswith("application/manifest+json")
    assert r_man.headers.get("cache-control") == "no-cache"
    assert r_man.headers.get("content-security-policy") == PWA_STRICT_CSP
    assert "service-worker-allowed" not in {k.lower() for k in r_man.headers}
    assert r_man.json()["start_url"] == "/"
    assert r_man.json()["scope"] == "/"
    assert r_man.json()["display"] == "standalone"

    r_sw = client.get("/pwa/sw.js")
    assert r_sw.status_code == 200
    assert r_sw.headers["content-type"].startswith("text/javascript")
    assert r_sw.headers.get("cache-control") == "no-cache"
    assert r_sw.headers.get("content-security-policy") == PWA_STRICT_CSP
    assert "service-worker-allowed" not in {k.lower() for k in r_sw.headers}

    r_html = client.get("/pwa/index.html")
    assert r_html.status_code == 200
    assert r_html.headers.get("cache-control") == "no-cache"
    assert r_html.headers.get("content-security-policy") == PWA_STRICT_CSP

    r_icon = client.get("/pwa/icons/apple-touch-icon.png")
    assert r_icon.status_code == 200
    assert r_icon.headers["content-type"].startswith("image/png")
    assert r_icon.content.startswith(b"\x89PNG\r\n\x1a\n")

    r_bad = client.get("/pwa/..%2Findex.html")
    assert r_bad.status_code == 404

    r_idx = client.get("/?safe=1")
    assert r_idx.status_code == 200
    assert r_idx.headers.get("content-security-policy") != PWA_STRICT_CSP
    assert 'href="pwa/manifest.webmanifest"' in r_idx.text
    assert 'href="pwa/icons/apple-touch-icon.png"' in r_idx.text


def test_pwa_prefix_normalization_and_packaging_manifests():
    assert normalize_url_prefix("") == ""
    assert normalize_url_prefix("/") == ""
    assert normalize_url_prefix("/zl/") == "/zl"
    assert normalize_url_prefix("zl") == "/zl"
    assert normalize_url_prefix("/../etc") == ""
    assert normalize_url_prefix("https://evil.example") == ""

    pub = _load_script_module("publish_release_mod", ROOT / "scripts" / "publish_release.py")
    assert "zhongling/pwa_assets.py" in pub.RELAY_SYNC_FILES
    for rel in PWA_DISK_FILES:
        assert f"web/pwa/{rel}" in pub.RELAY_SYNC_FILES

    kit = _load_script_module("export_node_kit_mod", ROOT / "scripts" / "export_node_kit.py")
    files = kit.collect_kit_files()
    assert "zhongling/pwa_assets.py" in files
    for rel in PWA_DISK_FILES:
        assert f"web/pwa/{rel}" in files
