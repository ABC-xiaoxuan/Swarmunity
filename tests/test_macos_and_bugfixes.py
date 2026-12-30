"""Regression tests for A2A hardening, macOS/POSIX compatibility, and backend stability fixes."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from zhongling import a2a, brand, media_viewer, swarm, ui_server
from zhongling.a2a_proto import build_envelope


def test_a2a_inbound_fails_closed_when_secret_unconfigured(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    mgr = a2a.A2AManager(
        store_path=tmp_path / "a2a.json",
        relay_cfg_fn=lambda: {"relay_url": "", "node_id": "", "secret": ""},
        enable_bg_sync=False,
    )
    monkeypatch.setattr(ui_server, "a2a_mgr", mgr)
    monkeypatch.setattr(ui_server, "load_bridge_config", lambda: {"secret": "", "node_id": "", "relay_url": ""})

    client = TestClient(ui_server.app)
    r = client.post(
        "/api/a2a/inbound",
        json=build_envelope(from_addr="attacker", to_addr="victim", for_user="spoofed"),
    )
    assert r.status_code == 403


def test_a2a_sync_acks_poison_envelope_and_ingests_valid_ones(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    mgr = a2a.A2AManager(
        store_path=tmp_path / "a2a.json",
        relay_cfg_fn=lambda: {"relay_url": "https://relay.test", "node_id": "bob", "secret": "sec"},
        enable_bg_sync=False,
    )
    bad_env = {"id": "msg_poison_1", "proto": "sap/1", "kind": "request", "from": "", "to": "bob", "text": "no from"}
    good_env = build_envelope(from_addr="alice", to_addr="bob", for_user="hello")
    acked: list[str] = []

    class FakeResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload
            self.text = str(payload)

        def json(self):
            return self._payload

    class FakeClient:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url, **kw):
            return FakeResp(200, {"messages": [bad_env, good_env]})

        def post(self, url, json=None, **kw):
            if url.endswith("/ack"):
                acked.extend((json or {}).get("ids") or [])
            return FakeResp(200, {"ok": True})

    monkeypatch.setattr(httpx, "Client", FakeClient)
    res = mgr.sync_from_relay()
    assert res["ok"] is True
    assert res["pulled"] == 1
    assert "msg_poison_1" in acked
    assert good_env["id"] in acked


def test_a2a_self_sender_never_triggers_auto_reply_and_thread_hop_increments(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    mgr = a2a.A2AManager(
        store_path=tmp_path / "a2a.json",
        relay_cfg_fn=lambda: {"relay_url": "https://relay.test", "node_id": "bob", "secret": "sec"},
        enable_bg_sync=False,
    )
    # 1. Self-sent message must NEVER trigger auto_readonly even if contact mode is auto_readonly
    self_env1 = build_envelope(from_addr="bob@relay.test", to_addr="bob@relay.test", for_user="self1")
    mgr.handle_inbound(self_env1)
    mgr.set_contact("bob", reply_mode="auto_readonly")
    self_env2 = build_envelope(from_addr="bob@relay.test", to_addr="bob@relay.test", for_user="self2")
    res = mgr.handle_inbound(self_env2)
    assert res["auto_reply_triggered"] is False

    # 2. Continuing an existing thread WITHOUT reply_to must still increment hop & inherit max_hops
    incoming = build_envelope(
        from_addr="alice@relay.test",
        to_addr="bob@relay.test",
        thread_id="thr_hop_test",
        hop=3,
        max_hops=5,
        for_user="turn 3",
    )
    mgr.handle_inbound(incoming)

    captured_sent: list[dict] = []

    class FakeSendResp:
        status_code = 200
        text = "ok"

        def __init__(self, body):
            self._body = body

        def json(self):
            return {"ok": True, "from": "bob@relay.test", "to": "alice@relay.test", "pushed": True}

    class FakeSendClient:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, json=None, **kw):
            captured_sent.append(json)
            return FakeSendResp(json)

    monkeypatch.setattr(httpx, "Client", FakeSendClient)
    mgr.send_message(to="alice", thread_id="thr_hop_test", kind="reply", for_user="turn 4")
    assert len(captured_sent) == 1
    assert captured_sent[0]["hop"] == 4
    assert captured_sent[0]["max_hops"] == 5


def test_swarm_posix_path_extraction_and_media_url_encoding(tmp_path: Path):
    # Verify POSIX path regex matches macOS/Linux project paths
    found = swarm._find_candidate_paths("Working on /Users/alice/Projects/Swarmunity/run.py and /opt/app/main.py")
    assert "/Users/alice/Projects/Swarmunity/run.py" in found
    assert "/opt/app/main.py" in found

    # Verify register_site_root URL-encodes special characters & spaces in HTML filename
    html_file = tmp_path / "render report #1 (测试).html"
    html_file.write_text("<html>ok</html>", encoding="utf-8")
    url = media_viewer.register_site_root(html_file)
    assert "%20" in url
    assert "%23" in url
    assert "#" not in url
    token = url.split("/")[4]
    assert len(token) == 64


def test_html_media_preview_is_sandboxed_in_opaque_origin(tmp_path: Path):
    html_file = tmp_path / "untrusted report.html"
    html_file.write_text("<script>fetch('/api/admin/')</script><h1>Report</h1>", encoding="utf-8")
    preview_url = media_viewer.register_site_root(html_file)

    response = TestClient(ui_server.app).get(preview_url)
    assert response.status_code == 200
    policy = response.headers["content-security-policy"]
    assert "sandbox allow-scripts" in policy
    assert "allow-same-origin" not in policy
    assert "connect-src 'none'" in policy
    assert "form-action 'none'" in policy
    assert "object-src 'none'" in policy
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "no-store" in response.headers["cache-control"]


def test_brand_tvhead_preserves_transparent_png(tmp_path: Path):
    from PIL import Image

    src = tmp_path / "tv.png"
    img = Image.new("RGBA", (64, 64), (255, 0, 0, 0))
    img.putpixel((32, 32), (255, 0, 0, 255))
    img.save(src, format="PNG")

    dst_dir = tmp_path / "out"
    fname = brand._process_brand_image(src, dst_dir, slot="tvhead", remove_bg=False)
    assert fname.endswith(".png")
    with Image.open(dst_dir / fname) as saved:
        assert saved.mode == "RGBA"


def test_assistant_capability_delta_injects_once_for_existing_sessions():
    from zhongling.assistant_session import ASSISTANT_CAP_VERSION, AssistantSessionManager

    delta, new_ver = AssistantSessionManager._build_capability_delta_if_changed(1)
    assert new_ver == ASSISTANT_CAP_VERSION
    assert "站内信" in delta
    assert "a2a-send" in delta

    delta2, new_ver2 = AssistantSessionManager._build_capability_delta_if_changed(new_ver)
    assert delta2 == ""
    assert new_ver2 == ASSISTANT_CAP_VERSION
