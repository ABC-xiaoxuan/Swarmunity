"""Unit tests for A2A sender profile cards (`meta.sender_card`) and local avatar caching."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from zhongling import a2a as a2a_mod
from zhongling import ui_server
from zhongling.a2a import (
    CARD_AVATAR_SIZE,
    MAX_CARD_AVATAR_BYTES,
    MAX_CARD_BIO_CHARS,
    MAX_CARD_JSON_BYTES,
    A2AManager,
    _encode_static_webp_avatar,
    _sanitize_inbound_sender_card,
)
from zhongling.a2a_proto import build_envelope


def _make_png(w: int = 160, h: int = 120, color: tuple[int, int, int] = (40, 140, 220)) -> bytes:
    im = Image.new("RGB", (w, h), color)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _make_gif(animated: bool = True) -> bytes:
    f1 = Image.new("RGB", (32, 32), (255, 0, 0))
    f2 = Image.new("RGB", (32, 32), (0, 255, 0))
    buf = io.BytesIO()
    if animated:
        f1.save(buf, format="GIF", save_all=True, append_images=[f2], duration=100, loop=0)
    else:
        f1.save(buf, format="GIF")
    return buf.getvalue()


def _make_mgr(tmp_path: Path, brand_mgr=None) -> A2AManager:
    return A2AManager(
        store_path=tmp_path / "a2a_mail.json",
        relay_cfg_fn=lambda: {
            "relay_url": "https://r1.smucloud.com",
            "node_id": "swfly",
            "secret": "sec_test_123",
        },
        brand_mgr=brand_mgr,
        enable_bg_sync=False,
    )


def test_avatar_encoding_and_forbidden_formats():
    webp = _encode_static_webp_avatar(_make_png(240, 180))
    assert len(webp) <= MAX_CARD_AVATAR_BYTES
    with Image.open(io.BytesIO(webp)) as im:
        assert im.format == "WEBP"
        assert im.size == (CARD_AVATAR_SIZE, CARD_AVATAR_SIZE)
        assert not getattr(im, "is_animated", False)

    # Reject SVG, XML, animated GIF, static GIF, and garbage
    with pytest.raises(ValueError, match="SVG"):
        _encode_static_webp_avatar(b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>')
    with pytest.raises(ValueError, match="GIF"):
        _encode_static_webp_avatar(_make_gif(animated=True))
    with pytest.raises(ValueError, match="GIF"):
        _encode_static_webp_avatar(_make_gif(animated=False))
    with pytest.raises(ValueError):
        _encode_static_webp_avatar(b"not an image")


def test_sanitize_inbound_card_limits_and_blocks_external_urls():
    webp = _encode_static_webp_avatar(_make_png(128, 128, (10, 200, 100)))
    b64 = base64.b64encode(webp).decode("ascii")

    ok = _sanitize_inbound_sender_card(
        {
            "v": 1,
            "display_name": "  钟老师  ",
            "bio": "A" * 200,
            "avatar_b64": b64,
            "avatar_url": "https://evil.example/tracker.png",
        }
    )
    assert ok is not None
    assert ok["display_name"] == "钟老师"
    assert len(ok["bio"]) == MAX_CARD_BIO_CHARS
    assert len(ok["avatar_bytes"]) <= MAX_CARD_AVATAR_BYTES
    assert "avatar_url" not in ok

    # External URL in avatar_b64 must be rejected cleanly
    no_url = _sanitize_inbound_sender_card({"display_name": "Bob", "avatar_b64": "https://evil.example/x.webp"})
    assert no_url is not None and no_url["avatar_bytes"] == b""

    # Oversize card (> 8.5 KB JSON) must be rejected
    too_big = _sanitize_inbound_sender_card({"display_name": "Big", "avatar_b64": "A" * 9500})
    assert too_big is None

    # Non-WebP bytes (e.g. PNG) in inbound card must be rejected
    png_b64 = base64.b64encode(_make_png(32, 32)).decode("ascii")
    non_webp = _sanitize_inbound_sender_card({"display_name": "PngPeer", "avatar_b64": png_b64})
    assert non_webp is not None and non_webp["avatar_bytes"] == b""


def test_profile_persistence_payload_size_and_assistant_reuse(tmp_path):
    # Create a mock brand manager with a real PNG assistant avatar
    brand_dir = tmp_path / "brand_assets"
    brand_dir.mkdir(parents=True, exist_ok=True)
    asst_png = brand_dir / "avatar_1.png"
    asst_png.write_bytes(_make_png(200, 200, (220, 120, 40)))

    brand_mgr = MagicMock()
    # BrandManager persists relative "api/brand/assets/..." (no leading slash)
    brand_mgr.get_config.return_value = {"name": "钟灵", "avatar_url": "api/brand/assets/avatar_1.png?v=3"}
    brand_mgr.resolve_asset_path.return_value = asst_png

    mgr = _make_mgr(tmp_path, brand_mgr=brand_mgr)
    mgr.update_my_profile(display_name="飞哥", bio="图形学与多 Agent 架构")
    prof = mgr.use_assistant_avatar_for_profile()
    brand_mgr.resolve_asset_path.assert_called_with("avatar_1.png")
    assert prof["has_avatar"] is True
    assert prof["avatar_size"] <= MAX_CARD_AVATAR_BYTES
    assert (tmp_path / "a2a_profile.json").is_file()

    # Leading slash and "./" variants also work, while external URLs are rejected
    brand_mgr.get_config.return_value = {"name": "钟灵", "avatar_url": "/api/brand/assets/avatar_1.png"}
    assert mgr.use_assistant_avatar_for_profile()["has_avatar"] is True
    brand_mgr.get_config.return_value = {"name": "钟灵", "avatar_url": "https://evil.example/api/brand/assets/avatar_1.png"}
    with pytest.raises(ValueError):
        mgr.use_assistant_avatar_for_profile()

    card = mgr.build_sender_card_payload()
    assert card is not None
    encoded = json.dumps(card, ensure_ascii=False).encode("utf-8")
    assert len(encoded) < MAX_CARD_JSON_BYTES
    assert card["display_name"] == "飞哥"
    assert card["bio"] == "图形学与多 Agent 架构"

    # Reload from disk and verify persistence
    mgr2 = _make_mgr(tmp_path, brand_mgr=brand_mgr)
    prof2 = mgr2.get_my_profile()
    assert prof2["display_name"] == "飞哥"
    assert prof2["has_avatar"] is True


def test_outbound_send_opt_in_sender_card(tmp_path, monkeypatch):
    mgr = _make_mgr(tmp_path)
    mgr.update_my_profile(display_name="飞哥", bio="测试简介")
    mgr.set_my_profile_avatar(_make_png(120, 120))

    sent_payloads: list[dict] = []

    class _FakeResp:
        status_code = 200

        def json(self):
            return {"ok": True, "pushed": True, "recipient_online": True, "from": "swfly@smucloud.com", "to": "alice@smucloud.com"}

    class _FakeClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, headers=None, json=None):
            sent_payloads.append(dict(json or {}))
            if isinstance(json, dict) and isinstance(json.get("meta"), dict):
                sent_payloads[-1]["meta"] = dict(json["meta"])
            return _FakeResp()

    monkeypatch.setattr(a2a_mod.httpx, "Client", _FakeClient)

    # Default include_card=False -> NO sender_card attached
    mgr.send_message(to="alice@smucloud.com", summary="hi", body="hello")
    assert "sender_card" not in (sent_payloads[-1].get("meta") or {})

    # Explicit include_card=True -> attaches sender_card (<8.5KB) over wire, strips b64 locally
    res = mgr.send_message(to="alice@smucloud.com", summary="hi2", body="hello2", include_card=True)
    wire_card = (sent_payloads[-1].get("meta") or {}).get("sender_card")
    assert isinstance(wire_card, dict) and wire_card.get("avatar_b64")
    assert len(json.dumps(wire_card, ensure_ascii=False).encode("utf-8")) < MAX_CARD_JSON_BYTES
    stored_card = (res["message"]["envelope"]["meta"] or {}).get("sender_card")
    assert stored_card == {"v": 1, "display_name": "飞哥", "bio": "测试简介", "has_avatar": True}

    # Compose instruction prompt includes --with-card ONLY when opted in
    p_off = mgr.build_compose_instruction_prompt(to="alice@smucloud.com", instruction="问候", include_card=False)
    assert "--with-card" not in p_off["prompt"]
    p_on = mgr.build_compose_instruction_prompt(to="alice@smucloud.com", instruction="问候", include_card=True)
    assert "--with-card" in p_on["prompt"]


def test_inbound_stranger_pending_existing_update_no_overwrite_and_blocked_drop(tmp_path):
    mgr = _make_mgr(tmp_path)
    webp1 = _encode_static_webp_avatar(_make_png(120, 120, (30, 100, 200)))
    webp2 = _encode_static_webp_avatar(_make_png(120, 120, (200, 80, 30)))
    card1 = {"v": 1, "display_name": "陌生来客", "bio": "初次见面", "avatar_b64": base64.b64encode(webp1).decode("ascii")}
    card2 = {"v": 1, "display_name": "更新昵称", "bio": "新简介", "avatar_b64": base64.b64encode(webp2).decode("ascii")}

    # 1. Stranger sends mail with card -> stays pending, avatar NOT active until accepted
    env_stranger = build_envelope(
        from_addr="stranger@smucloud.com",
        to_addr="swfly@smucloud.com",
        summary="你好",
        body="初次联系",
        meta={"sender_card": card1},
    )
    mgr.handle_inbound(env_stranger)
    st = mgr.get_state()
    c_str = next(c for c in st["contacts"] if c["contact_key"] == "stranger")
    assert c_str["avatar_url"] == ""
    assert c_str["card_display_name"] == ""
    assert c_str["pending_card"] is not None
    assert c_str["pending_card"]["display_name"] == "陌生来客"
    assert c_str["pending_card"]["has_avatar"] is True

    # Accept stranger card -> avatar & bio become visible
    accepted = mgr.accept_contact_card("stranger")
    assert accepted["pending_card"] is None
    assert accepted["card_display_name"] == "陌生来客"
    assert accepted["card_bio"] == "初次见面"
    assert accepted["avatar_url"].startswith("/api/a2a/contacts/stranger/avatar")
    assert mgr.get_contact_avatar_path("stranger").is_file()

    # 2. Existing contact with manual alias & custom avatar -> peer card updates bio/card_avatar, NEVER overwrites manual alias or custom avatar
    mgr.set_contact("stranger", alias="老朋友备注")
    custom_webp = _make_png(100, 100, (0, 255, 128))
    mgr.set_contact_avatar("stranger", custom_webp)
    before_custom = mgr.get_contact_avatar_path("stranger").read_bytes()

    env_update = build_envelope(
        from_addr="stranger@smucloud.com",
        to_addr="swfly@smucloud.com",
        summary="更新了名片",
        body="换了新头像",
        meta={"sender_card": card2},
    )
    mgr.handle_inbound(env_update)
    st2 = mgr.get_state()
    c_upd = next(c for c in st2["contacts"] if c["contact_key"] == "stranger")
    assert c_upd["alias"] == "老朋友备注"  # manual alias preserved!
    assert c_upd["card_bio"] == "新简介"  # peer bio updated
    assert c_upd["has_custom_avatar"] is True
    assert c_upd["avatar_source"] == "custom"
    assert mgr.get_contact_avatar_path("stranger").read_bytes() == before_custom  # custom avatar preserved!

    # Clear avatar removes both custom & card avatar
    cleared = mgr.clear_contact_avatar("stranger")
    assert cleared["avatar_url"] == ""
    with pytest.raises(FileNotFoundError):
        mgr.get_contact_avatar_path("stranger")

    # 3. Blocked contact -> card completely dropped, zero files created
    mgr.add_contact("spammer@smucloud.com", reply_mode="blocked")
    env_spam = build_envelope(
        from_addr="spammer@smucloud.com",
        to_addr="swfly@smucloud.com",
        summary="广告",
        body="垃圾信息",
        meta={"sender_card": card1},
    )
    mgr.handle_inbound(env_spam)
    st3 = mgr.get_state()
    c_spam = next(c for c in st3["contacts"] if c["contact_key"] == "spammer")
    assert c_spam["avatar_url"] == ""
    assert c_spam["pending_card"] is None
    assert c_spam["card_display_name"] == ""
    assert not (tmp_path / "a2a_avatars" / "peer_spammer.webp").exists()
    assert not (tmp_path / "a2a_avatars" / "pending_spammer.webp").exists()


def test_http_profile_and_contact_card_endpoints(tmp_path, monkeypatch):
    mgr = _make_mgr(tmp_path)
    monkeypatch.setattr(ui_server, "a2a_mgr", mgr)
    client = TestClient(ui_server.app)

    r = client.patch("/api/a2a/profile", json={"display_name": "钟灵用户", "bio": "本地优先"})
    assert r.status_code == 200 and r.json()["profile"]["display_name"] == "钟灵用户"

    # Upload SVG -> 400
    r_svg = client.post("/api/a2a/profile/avatar", content=b"<svg></svg>", headers={"Content-Type": "image/svg+xml"})
    assert r_svg.status_code == 400

    # Upload PNG -> 200 & serve WebP with nosniff
    r_up = client.post("/api/a2a/profile/avatar", content=_make_png(120, 120), headers={"Content-Type": "image/png"})
    assert r_up.status_code == 200 and r_up.json()["profile"]["has_avatar"] is True

    r_get = client.get("/api/a2a/profile/avatar")
    assert r_get.status_code == 200
    assert r_get.headers["content-type"] == "image/webp"
    assert r_get.headers["x-content-type-options"] == "nosniff"
