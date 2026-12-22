from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from fastapi.testclient import TestClient

from zhongling import ui_server


def test_clamp_local_proxy_range():
    chunk = ui_server.LOCAL_PROXY_MAX_RANGE_BYTES
    assert ui_server._clamp_local_proxy_range("bytes=0-") == f"bytes=0-{chunk - 1}"
    assert ui_server._clamp_local_proxy_range("bytes=100-") == f"bytes=100-{100 + chunk - 1}"
    assert ui_server._clamp_local_proxy_range("bytes=0-1023") == "bytes=0-1023"
    assert ui_server._clamp_local_proxy_range(f"bytes=0-{chunk * 3}") == f"bytes=0-{chunk - 1}"
    assert ui_server._clamp_local_proxy_range("items=0-5") == "items=0-5"


def test_rewrite_local_proxy_html_and_css():
    html = (
        '<!doctype html><html><head><link rel="stylesheet" href="/static/app.css">'
        '<script src="/static/app.js"></script></head>'
        '<body><a href="/">Home</a><img src="//cdn.example.com/a.png">'
        '<script>const x = "<img src=\\"/untouched\\">"; fetch("/api/ping");</script>'
        '<style>body{background:url("/img/bg.png")}</style></body></html>'
    )
    out0 = ui_server._rewrite_local_proxy_html(html, 8790, "review", has_trailing_slash_prefix=True)
    assert 'data-swarmunity-local-proxy="1"' in out0
    assert 'href="./static/app.css"' in out0
    assert 'src="./static/app.js"' in out0
    assert 'href="./"' in out0
    assert 'src="//cdn.example.com/a.png"' in out0
    assert 'fetch("/api/ping")' in out0  # script body untouched; handled by runtime shim
    assert 'url("./img/bg.png")' in out0

    out1 = ui_server._rewrite_local_proxy_html(html, 8790, "sub/page", has_trailing_slash_prefix=True)
    assert 'href="../static/app.css"' in out1
    assert 'src="../static/app.js"' in out1
    assert 'url("../img/bg.png")' in out1

    out_noslash = ui_server._rewrite_local_proxy_html(html, 8790, "", has_trailing_slash_prefix=False)
    assert 'href="./8790/static/app.css"' in out_noslash

    css = "body { background: url('/fonts/a.woff2'); border-image: url(//cdn.x/b.png); }"
    css_out = ui_server._rewrite_local_proxy_css(css, 8790, "static/app.css", has_trailing_slash_prefix=True)
    assert "url('../fonts/a.woff2')" in css_out
    assert "url(//cdn.x/b.png)" in css_out


def test_local_proxy_security_and_end_to_end():
    payload = b"0123456789abcdef" * 2048  # 32 KB

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def do_GET(self):  # noqa: N802
            if self.path.startswith("/review"):
                body = b'<html><head></head><body><a href="/next">next</a><script>fetch("/api/ping")</script></body></html>'
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/redir-same":
                self.send_response(302)
                self.send_header("Location", "/review")
                self.end_headers()
                return
            if self.path == "/redir-evil":
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:3722/api/health")
                self.end_headers()
                return
            if self.path == "/video":
                rng = self.headers.get("Range")
                if rng and rng.startswith("bytes="):
                    s_part, e_part = rng[6:].split("-", 1)
                    start = int(s_part)
                    end = min(int(e_part) if e_part else len(payload) - 1, len(payload) - 1)
                    chunk = payload[start : end + 1]
                    self.send_response(206)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                    self.wfile.write(chunk)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            self.send_response(404)
            self.end_headers()

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        client = TestClient(ui_server.app)

        # Blocked ports
        for bad_port in (80, 443, 3721, 3722, 70000):
            r = client.get(f"/api/local-proxy/{bad_port}/")
            assert r.status_code == 403

        # HTML proxy + shim injection
        r_html = client.get(f"/api/local-proxy/{port}/review?v=demo.mp4")
        assert r_html.status_code == 200
        assert 'data-swarmunity-local-proxy="1"' in r_html.text
        assert 'href="./next"' in r_html.text

        # Same-port redirect works
        r_redir = client.get(f"/api/local-proxy/{port}/redir-same")
        assert r_redir.status_code == 200
        assert 'data-swarmunity-local-proxy="1"' in r_redir.text

        # Cross-port redirect blocked (SSRF guard)
        r_evil = client.get(f"/api/local-proxy/{port}/redir-evil")
        assert r_evil.status_code == 403

        # Range video request works
        r_vid = client.get(f"/api/local-proxy/{port}/video", headers={"Range": "bytes=0-1023"})
        assert r_vid.status_code == 206
        assert r_vid.headers.get("content-range") == f"bytes 0-1023/{len(payload)}"
        assert len(r_vid.content) == 1024
    finally:
        srv.shutdown()
        srv.server_close()
