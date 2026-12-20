"""Unit tests for Swarmunity Character Pack (`.swarmpack.zip`) export & import."""

from __future__ import annotations

import io
import json
from pathlib import Path
import zipfile

from PIL import Image
import pytest

from zhongling.brand import BrandManager
from zhongling.character_pack import PACK_FORMAT, export_character_pack, import_character_pack
from zhongling.persona import PersonaManager
from zhongling.voice import VoiceManager


class _FakePersonaMgr:
    def __init__(self, init_persona: dict | None = None) -> None:
        self.persona = dict(init_persona or {
            "enabled": False,
            "version": 0,
            "source_label": "默认助理",
            "summary": "",
            "address_user": "",
            "tone_rules": [],
            "catchphrases": [],
            "avoid_rules": [],
            "sample_dialogues": [],
        })

    def get_snapshot(self) -> dict:
        return {"persona": dict(self.persona)}

    def update_persona(self, patch: dict, source_label: str = "") -> dict:
        self.persona.update(patch)
        self.persona["version"] = int(self.persona.get("version") or 0) + 1
        if source_label:
            self.persona["source_label"] = source_label
        return {"persona": dict(self.persona)}


class _FakeVoiceMgr:
    def __init__(self, cfg: dict | None = None) -> None:
        self.cfg = dict(cfg or {
            "tts_provider": "edge",
            "voice": "zh-CN-YunxiNeural",
            "rate": "+4%",
            "pitch": "-1Hz",
            "tts_api_key": "SUPER-SECRET-TTS-KEY",
            "stt_api_key": "SUPER-SECRET-STT-KEY",
            "tts_api_url": "https://private.example/tts",
            "stt_api_url": "https://private.example/stt",
        })

    def get_public_config(self) -> dict:
        return {k: v for k, v in self.cfg.items() if "key" not in k}

    def update_config(self, patch: dict) -> dict:
        self.cfg.update(patch)
        return self.get_public_config()


def _make_png_bytes(color: tuple[int, int, int, int]) -> bytes:
    im = Image.new("RGBA", (64, 64), color)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def test_export_and_import_roundtrip_without_leaking_secrets(tmp_path: Path):
    # Source node with custom character + secret voice keys
    src_bm = BrandManager(config_path=tmp_path / "src" / "brand.json", assets_dir=tmp_path / "src" / "assets")
    src_bm.update_brand({"name": "星野", "undercover_name": "工程台"})
    src_bm.set_image_from_bytes("portrait", _make_png_bytes((40, 120, 220, 255)), "p.png", remove_bg=False, auto_avatar=True)
    src_bm.set_image_from_bytes("tvhead", _make_png_bytes((220, 160, 40, 255)), "tv.png", remove_bg=False)
    src_pm = _FakePersonaMgr({
        "enabled": True,
        "version": 3,
        "source_label": "星野设定",
        "summary": "干脆利落的硬核架构师搭档",
        "address_user": "直接开口",
        "tone_rules": ["结论先行"],
        "catchphrases": ["稳了"],
        "avoid_rules": ["客服腔"],
        "sample_dialogues": [{"context": "修完bug", "reply": "修好了，单测全绿。"}],
    })
    src_vm = _FakeVoiceMgr()

    zip_bytes, fname = export_character_pack(src_bm, src_pm, src_vm)
    assert fname == "星野.swarmpack.zip"

    # Audit zip contents: zero API keys or private URLs!
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        raw_json = zf.read("pack.json").decode("utf-8")
        assert "SUPER-SECRET" not in raw_json
        assert "private.example" not in raw_json
        manifest = json.loads(raw_json)
        assert manifest["format"] == PACK_FORMAT
        assert manifest["brand"]["name"] == "星野"
        assert "portrait" in manifest["assets"]
        assert "tvhead" in manifest["assets"]
        assert manifest["voice"] == {"voice": "zh-CN-YunxiNeural", "rate": "+4%", "pitch": "-1Hz"}

    # Import into a clean Swarmunity destination node (which has its own secret keys)
    dst_bm = BrandManager(config_path=tmp_path / "dst" / "brand.json", assets_dir=tmp_path / "dst" / "assets")
    assert dst_bm.get_config()["name"] == "Swarmunity"
    assert dst_bm.get_config()["hide_portrait"] is True
    dst_pm = _FakePersonaMgr()
    dst_vm = _FakeVoiceMgr({
        "tts_provider": "openai_compat",
        "voice": "zh-CN-XiaoyiNeural",
        "rate": "+0%",
        "pitch": "+0Hz",
        "tts_api_key": "RECEIVER-OWN-KEY",
        "stt_api_key": "RECEIVER-OWN-STT",
    })

    res = import_character_pack(zip_bytes, dst_bm, dst_pm, dst_vm)
    assert res["ok"] is True
    new_b = dst_bm.get_config()
    assert new_b["name"] == "星野"
    assert new_b["hide_portrait"] is False
    assert new_b["hide_tvhead"] is False
    assert dst_bm.resolve_asset_path(new_b["portrait_url"].split("/")[-1]) is not None
    assert dst_bm.resolve_asset_path(new_b["tvhead_url"].split("/")[-1]) is not None
    assert dst_pm.persona["enabled"] is True
    assert dst_pm.persona["summary"] == "干脆利落的硬核架构师搭档"
    # Voice prosody applied, receiver's own keys 100% preserved!
    assert dst_vm.cfg["voice"] == "zh-CN-YunxiNeural"
    assert dst_vm.cfg["tts_api_key"] == "RECEIVER-OWN-KEY"
    assert dst_vm.cfg["stt_api_key"] == "RECEIVER-OWN-STT"


def test_import_rejects_traversal_and_non_image_assets(tmp_path: Path):
    dst_bm = BrandManager(config_path=tmp_path / "brand.json", assets_dir=tmp_path / "assets")

    # 1. Path traversal in zip entry
    b1 = io.BytesIO()
    with zipfile.ZipFile(b1, "w") as zf:
        zf.writestr("pack.json", json.dumps({"format": PACK_FORMAT, "brand": {"name": "Bad"}, "assets": {}}))
        zf.writestr("../escape.png", b"nope")
    with pytest.raises(ValueError, match="非法路径"):
        import_character_pack(b1.getvalue(), dst_bm)

    # 2. Non-image asset extension
    b2 = io.BytesIO()
    with zipfile.ZipFile(b2, "w") as zf:
        zf.writestr("pack.json", json.dumps({"format": PACK_FORMAT, "brand": {"name": "Bad"}, "assets": {"avatar": "assets/evil.py"}}))
        zf.writestr("assets/evil.py", b"print(1)")
    with pytest.raises(ValueError, match="不支持的图片格式"):
        import_character_pack(b2.getvalue(), dst_bm)
