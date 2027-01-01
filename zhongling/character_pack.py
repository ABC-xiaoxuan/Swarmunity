"""Swarmunity Character Pack (`.swarmpack.zip`) Export & Import Engine.

Bundles an assistant's shareable identity into a single portable archive:
- Brand display names & layout flags (`name`, `assistant_name`, `undercover_*`, `hide_portrait`, `hide_tvhead`)
- Visual assets (`avatar`, `portrait`, `undercover_avatar`, `undercover_portrait`, `tvhead`)
- Speaking persona (`summary`, `address_user`, `tone_rules`, `catchphrases`, `avoid_rules`, `sample_dialogues`)
- Safe voice prosody (`voice`, `rate`, `pitch`) — NEVER exports API keys, custom URLs, sessions, or style memory!
"""

from __future__ import annotations

from datetime import datetime, timezone
import io
import json
import re
import time
from pathlib import Path
from typing import Any
import zipfile

from .brand import BrandManager, DEFAULT_BRAND, VALID_IMAGE_SLOTS, _SLOT_FIELD_MAP
from .config import WEB_DIR, ensure_data_dirs
from .persona import PersonaManager
from .voice import VoiceManager

PACK_FORMAT = "swarmunity-character-pack"
PACK_SCHEMA_VERSION = 1
MAX_PACK_ZIP_BYTES = 25 * 1024 * 1024
MAX_SINGLE_ASSET_BYTES = 15 * 1024 * 1024
ALLOWED_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".svg"})

BRAND_TEXT_FIELDS = (
    "name",
    "assistant_name",
    "short_tab",
    "rail_tag",
    "doc_title",
    "undercover_name",
    "undercover_assistant_name",
    "undercover_short_tab",
    "undercover_rail_tag",
    "undercover_doc_title",
)

SAFE_VOICE_FIELDS = ("voice", "rate", "pitch")

# Secret / engine-credential filenames that MUST NEVER be exported into `.swarmpack.zip`
FORBIDDEN_EXPORT_FILENAMES = frozenset({"engine_secrets.json", "engine_settings.json", "relay.json", "e2ee.json"})


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _safe_filename_stem(raw: str) -> str:
    clean = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(raw or "").strip()).strip(" ._")
    return (clean or "character")[:36]


def _resolve_brand_url_file(brand_mgr: BrandManager, url: str) -> Path | None:
    u = str(url or "").strip().split("?", 1)[0].lstrip("/")
    if not u:
        return None
    if u.startswith("api/brand/assets/"):
        fname = u[len("api/brand/assets/") :]
        return brand_mgr.resolve_asset_path(fname)
    if u.startswith("static/"):
        rel = u[len("static/") :]
        try:
            base = WEB_DIR.resolve()
            target = (base / rel).resolve()
            if target.is_relative_to(base) and target.is_file():
                return target
        except Exception:
            return None
    return None


def export_character_pack(
    brand_mgr: BrandManager,
    persona_mgr: PersonaManager | None = None,
    voice_mgr: VoiceManager | None = None,
) -> tuple[bytes, str]:
    """Export the active character (brand + assets + persona + safe voice prosody) to `.swarmpack.zip` bytes."""
    bcfg = brand_mgr.get_config()
    brand_out: dict[str, Any] = {k: bcfg.get(k, DEFAULT_BRAND.get(k, "")) for k in BRAND_TEXT_FIELDS}
    brand_out["hide_portrait"] = bool(bcfg.get("hide_portrait", False))
    brand_out["hide_tvhead"] = bool(bcfg.get("hide_tvhead", False))

    assets_map: dict[str, str] = {}
    asset_blobs: dict[str, bytes] = {}

    for slot in ("avatar", "portrait", "undercover_avatar", "undercover_portrait", "tvhead"):
        field = _SLOT_FIELD_MAP[slot]
        raw_url = str(bcfg.get(field) or "").strip()
        if not raw_url:
            continue
        # Skip built-in default SVGs when nothing custom is set? Actually bundling them keeps the pack 100% self-contained!
        fpath = _resolve_brand_url_file(brand_mgr, raw_url)
        if fpath is None or not fpath.is_file():
            continue
        ext = fpath.suffix.lower()
        if ext not in ALLOWED_IMAGE_EXTS:
            continue
        data = fpath.read_bytes()
        if not data or len(data) > MAX_SINGLE_ASSET_BYTES:
            continue
        arc_path = f"assets/{slot}{ext}"
        assets_map[slot] = arc_path
        asset_blobs[arc_path] = data

    persona_out: dict[str, Any] | None = None
    if persona_mgr is not None:
        psnap = persona_mgr.get_snapshot()
        p = psnap.get("persona") if isinstance(psnap, dict) else None
        if isinstance(p, dict):
            persona_out = {
                "enabled": bool(p.get("enabled", False)),
                "source_label": str(p.get("source_label") or "").strip()[:60],
                "summary": str(p.get("summary") or "").strip(),
                "address_user": str(p.get("address_user") or "").strip(),
                "tone_rules": list(p.get("tone_rules") or []),
                "catchphrases": list(p.get("catchphrases") or []),
                "avoid_rules": list(p.get("avoid_rules") or []),
                "sample_dialogues": list(p.get("sample_dialogues") or []),
            }

    voice_out: dict[str, str] | None = None
    if voice_mgr is not None:
        vcfg = voice_mgr.get_public_config()
        if isinstance(vcfg, dict):
            voice_out = {k: str(vcfg.get(k) or "").strip() for k in SAFE_VOICE_FIELDS if str(vcfg.get(k) or "").strip()}

    manifest: dict[str, Any] = {
        "format": PACK_FORMAT,
        "schema_version": PACK_SCHEMA_VERSION,
        "exported_at": _utc_now_iso(),
        "brand": brand_out,
        "assets": assets_map,
        "persona": persona_out,
        "voice": voice_out or {},
    }

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("pack.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        for arc_path, blob in sorted(asset_blobs.items()):
            if Path(arc_path).name.lower() in FORBIDDEN_EXPORT_FILENAMES:
                continue
            zf.writestr(arc_path, blob)

    stem = _safe_filename_stem(str(brand_out.get("name") or "character"))
    return buf.getvalue(), f"{stem}.swarmpack.zip"


def _validate_zip_member_path(name: str) -> str:
    raw = str(name or "").replace("\\", "/")
    if not raw or raw.startswith("/") or ".." in raw.split("/"):
        raise ValueError(f"角色包包含非法路径：{name}")
    clean = raw
    while clean.startswith("./"):
        clean = clean[2:]
    if not clean or clean.startswith("/") or ".." in clean.split("/"):
        raise ValueError(f"角色包包含非法路径：{name}")
    return clean


def import_character_pack(
    zip_bytes: bytes,
    brand_mgr: BrandManager,
    persona_mgr: PersonaManager | None = None,
    voice_mgr: VoiceManager | None = None,
) -> dict[str, Any]:
    """Validate and install a `.swarmpack.zip` character pack cleanly into local `data/`."""
    if not zip_bytes:
        raise ValueError("角色包文件为空")
    if len(zip_bytes) > MAX_PACK_ZIP_BYTES:
        raise ValueError(f"角色包超过上限（最大 {MAX_PACK_ZIP_BYTES // (1024 * 1024)}MB）")

    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes), "r")
    except zipfile.BadZipFile as exc:
        raise ValueError("不是有效的 .swarmpack.zip 压缩包") from exc

    with zf:
        # Security scan all zip entries first (reject path traversal & symlinks)
        member_map: dict[str, zipfile.ZipInfo] = {}
        for info in zf.infolist():
            if info.is_dir():
                continue
            # Detect Unix symlink mode (0120000)
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError(f"安全拦截：角色包包含符号链接 {info.filename}")
            clean = _validate_zip_member_path(info.filename)
            member_map[clean] = info

        if "pack.json" not in member_map:
            raise ValueError("角色包缺少 pack.json 清单")

        try:
            manifest = json.loads(zf.read(member_map["pack.json"]).decode("utf-8"))
        except Exception as exc:
            raise ValueError(f"pack.json 解析失败：{exc}") from exc

        if not isinstance(manifest, dict) or manifest.get("format") != PACK_FORMAT:
            raise ValueError("无效的角色包格式（非 Swarmunity 角色包）")

        raw_brand = manifest.get("brand")
        if not isinstance(raw_brand, dict):
            raise ValueError("pack.json 缺少 brand 配置")

        raw_assets = manifest.get("assets") or {}
        if not isinstance(raw_assets, dict):
            raise ValueError("pack.json 的 assets 字段格式错误")

        # Validate & read all referenced image blobs BEFORE mutating live state
        imported_blobs: dict[str, tuple[str, bytes]] = {}
        for slot, arc_ref in raw_assets.items():
            s_clean = str(slot or "").strip().lower()
            if s_clean not in VALID_IMAGE_SLOTS:
                continue
            arc_clean = _validate_zip_member_path(str(arc_ref or ""))
            if arc_clean not in member_map:
                raise ValueError(f"角色包缺少声明的素材文件：{arc_clean}")
            ext = Path(arc_clean).suffix.lower()
            if ext not in ALLOWED_IMAGE_EXTS:
                raise ValueError(f"不支持的图片格式：{arc_clean}")
            info = member_map[arc_clean]
            if info.file_size > MAX_SINGLE_ASSET_BYTES:
                raise ValueError(f"单张素材过大：{arc_clean}")
            blob = zf.read(info)
            if not blob or len(blob) > MAX_SINGLE_ASSET_BYTES:
                raise ValueError(f"素材读取异常：{arc_clean}")
            imported_blobs[s_clean] = (ext, blob)

    # All validations passed — now write assets into brand_mgr._assets_dir & apply config
    ensure_data_dirs()
    brand_mgr._assets_dir.mkdir(parents=True, exist_ok=True)
    ts = int(time.time() * 1000)
    new_urls: dict[str, str] = {}
    for slot, (ext, blob) in imported_blobs.items():
        fname = f"{slot}-pack-{ts}{ext}"
        (brand_mgr._assets_dir / fname).write_bytes(blob)
        new_urls[_SLOT_FIELD_MAP[slot]] = f"api/brand/assets/{fname}"

    new_brand_cfg: dict[str, Any] = dict(DEFAULT_BRAND)
    for field in BRAND_TEXT_FIELDS:
        val = str(raw_brand.get(field) or "").strip()
        if val:
            new_brand_cfg[field] = val[:80]

    # Reset image URLs to imported assets (or default SVG for avatar, empty for optional portrait/tvhead)
    new_brand_cfg["avatar_url"] = new_urls.get("avatar_url") or DEFAULT_BRAND["avatar_url"]
    new_brand_cfg["undercover_avatar_url"] = (
        new_urls.get("undercover_avatar_url")
        or new_urls.get("avatar_url")
        or DEFAULT_BRAND["undercover_avatar_url"]
    )
    new_brand_cfg["portrait_url"] = new_urls.get("portrait_url", "")
    new_brand_cfg["undercover_portrait_url"] = new_urls.get("undercover_portrait_url", "")
    new_brand_cfg["tvhead_url"] = new_urls.get("tvhead_url", "")

    has_portrait = bool(new_brand_cfg["portrait_url"] or new_brand_cfg["undercover_portrait_url"])
    has_tvhead = bool(new_brand_cfg["tvhead_url"])
    new_brand_cfg["hide_portrait"] = bool(raw_brand.get("hide_portrait", not has_portrait)) if has_portrait else True
    new_brand_cfg["hide_tvhead"] = bool(raw_brand.get("hide_tvhead", not has_tvhead)) if has_tvhead else True

    applied_brand = brand_mgr.replace_config(new_brand_cfg)

    applied_persona: dict[str, Any] | None = None
    raw_persona = manifest.get("persona")
    if persona_mgr is not None and isinstance(raw_persona, dict):
        p_patch = {
            "enabled": bool(raw_persona.get("enabled", True)),
            "summary": str(raw_persona.get("summary") or "").strip(),
            "address_user": str(raw_persona.get("address_user") or "").strip(),
            "tone_rules": list(raw_persona.get("tone_rules") or []),
            "catchphrases": list(raw_persona.get("catchphrases") or []),
            "avoid_rules": list(raw_persona.get("avoid_rules") or []),
            "sample_dialogues": list(raw_persona.get("sample_dialogues") or []),
        }
        src_lbl = str(raw_persona.get("source_label") or f"导入角色包：{applied_brand.get('name', 'Swarmunity')}").strip()
        applied_persona = persona_mgr.update_persona(p_patch, source_label=src_lbl)

    applied_voice: dict[str, Any] | None = None
    raw_voice = manifest.get("voice")
    if voice_mgr is not None and isinstance(raw_voice, dict):
        v_patch = {k: str(raw_voice[k]).strip() for k in SAFE_VOICE_FIELDS if str(raw_voice.get(k) or "").strip()}
        if v_patch:
            applied_voice = voice_mgr.update_config(v_patch)

    return {
        "ok": True,
        "brand": applied_brand,
        "persona": applied_persona,
        "voice": applied_voice,
        "imported_assets": sorted(imported_blobs.keys()),
        "summary": f"已导入角色包「{applied_brand.get('name')}」（含 {len(imported_blobs)} 张素材"
        + ("、说话风格" if applied_persona else "")
        + ("、语音音色" if applied_voice else "")
        + "）",
    }
