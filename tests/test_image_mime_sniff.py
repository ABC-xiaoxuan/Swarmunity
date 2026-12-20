"""Tests for image magic-byte MIME sniffing across frontend/backend image upload paths."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from zhongling import assistant_session, config, daemon, swarm
from zhongling.config import image_ext_for_mime, sniff_image_mime


PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
JPG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
WEBP_BYTES = b"RIFF\x1a\x00\x00\x00WEBPVP8 \x0e\x00\x00\x00"
GIF_BYTES = b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"


def test_sniff_image_mime_overrides_wrong_declared_type():
    assert sniff_image_mime(PNG_BYTES, "image/jpeg") == "image/png"
    assert sniff_image_mime(JPG_BYTES, "image/png") == "image/jpeg"
    assert sniff_image_mime(WEBP_BYTES, "image/jpeg") == "image/webp"
    assert sniff_image_mime(GIF_BYTES, "image/jpeg") == "image/gif"
    assert sniff_image_mime(b"unknown", "image/jpg") == "image/jpeg"
    assert image_ext_for_mime("image/jpeg") == ".jpg"
    assert image_ext_for_mime("image/png") == ".png"


def test_swarm_save_uploaded_images_fixes_png_labeled_as_jpeg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(swarm, "DATA_DIR", tmp_path)
    mgr = swarm.SwarmManager.__new__(swarm.SwarmManager)

    ui_refs, acp_blocks = mgr._save_uploaded_images(
        [
            {
                "name": "wechat_screenshot.jpg",
                "mime_type": "image/jpeg",
                "data": base64.b64encode(PNG_BYTES).decode("ascii"),
            }
        ]
    )

    assert len(ui_refs) == 1
    assert ui_refs[0]["mime_type"] == "image/png"
    assert ui_refs[0]["url"].endswith(".png")
    assert len(acp_blocks) == 1
    assert acp_blocks[0]["type"] == "image"
    assert acp_blocks[0]["mimeType"] == "image/png"


def test_swarm_save_uploaded_images_heals_legacy_misnamed_upload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(swarm, "DATA_DIR", tmp_path)
    uploads = tmp_path / "uploads"
    uploads.mkdir(parents=True)
    (uploads / "legacy.jpg").write_bytes(PNG_BYTES)

    mgr = swarm.SwarmManager.__new__(swarm.SwarmManager)
    ui_refs, acp_blocks = mgr._save_uploaded_images(
        [{"url": "/api/uploads/legacy.jpg", "mime_type": "image/jpeg", "name": "legacy.jpg"}]
    )

    assert ui_refs[0]["mime_type"] == "image/png"
    assert acp_blocks[0]["mimeType"] == "image/png"


def test_assistant_save_upload_and_acp_blocks_sniff_real_mime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(assistant_session, "DATA_DIR", tmp_path)
    monkeypatch.setattr(assistant_session, "UPLOADS_DIR", tmp_path / "uploads")

    att = assistant_session.save_assistant_upload(PNG_BYTES, "shot.jpg", "image/jpeg")
    assert att["kind"] == "image"
    assert att["mime_type"] == "image/png"
    assert att["url"].endswith(".png")
    assert Path(att["path"]).suffix == ".png"

    # Even if a previously saved file on disk has .jpg + stale mime_type, _build_prompt_blocks fixes it
    bad_file = tmp_path / "uploads" / "old.jpg"
    bad_file.write_bytes(PNG_BYTES)
    sess = assistant_session.AssistantSessionManager.__new__(assistant_session.AssistantSessionManager)
    sess._injected_persona_ver = 1
    sess._voice_persona_ver = 1
    sess._build_persona_delta_if_changed = lambda **_: ("", 1)
    blocks, _ = sess._build_prompt_blocks(
        "look",
        [{"kind": "image", "url": "/api/uploads/old.jpg", "name": "old.jpg", "mime_type": "image/jpeg"}],
        include_bootstrap=False,
    )
    img_blocks = [b for b in blocks if b.get("type") == "image"]
    assert len(img_blocks) == 1
    assert img_blocks[0]["mimeType"] == "image/png"


def test_daemon_persist_idea_images_sniffs_real_mime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(daemon, "DATA_DIR", tmp_path)
    refs = daemon._persist_idea_images(
        [
            daemon.ImageInput(
                name="fake.jpg",
                mime_type="image/jpeg",
                data=base64.b64encode(PNG_BYTES).decode("ascii"),
            )
        ]
    )
    assert len(refs) == 1
    assert refs[0]["mime_type"] == "image/png"
    assert refs[0]["url"].endswith(".png")
