"""Room-only media. No URL, managed upload id or local path can be attached.

Raw bytes and thumbnails stay outside the room snapshot, in the same SQLite
transaction as the message and receipt. A fetch must re-check room membership.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import re
import unicodedata

from fastapi import HTTPException

from .chatgroup_common import TERMINAL, require, uid


MIME_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
    ".txt": "text/plain", ".md": "text/markdown", ".csv": "text/csv", ".pdf": "application/pdf",
    ".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".ogg": "audio/ogg",
    ".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm",
}
MAX_BYTES = 8 * 1024 * 1024
MAX_ROOM_BYTES = 128 * 1024 * 1024
MAX_PIXELS = 24_000_000
MEDIA_OPS = ("media_send", "media_publish")


def _picture(raw, mime, thumbnail):
    # Keep the lightweight relay usable for text rooms without Pillow.
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise ValueError("处理群聊图片需要 Pillow，请更新节点和中继依赖") from None
    try:
        with Image.open(io.BytesIO(raw), formats=["JPEG", "PNG", "WEBP"]) as pic:
            if (Image.MIME.get(pic.format) != mime or max(pic.size) > 16384
                    or pic.width * pic.height > MAX_PIXELS or getattr(pic, "is_animated", False)):
                raise ValueError
            dims = dict(width=pic.width, height=pic.height)
            if not thumbnail:
                pic.verify()
                return dims, None
            pic.load()
            pic.thumbnail((512, 512))
            preview = ImageOps.exif_transpose(pic).convert("RGBA")
            preview.info.clear()
            out = io.BytesIO()
            preview.save(out, format="PNG")
            return dims, out.getvalue()
    except Exception:
        raise ValueError("请使用有效的静态 PNG、JPEG 或 WebP 图片，最多 2400 万像素、单边 16384 像素") from None


def _matches(raw, ext, kind):
    # A format check for shared downloads, never execute or extract their contents.
    if kind == "text":
        try:
            return b"\0" not in raw and bool(raw.decode("utf-8-sig"))
        except UnicodeError:
            return False
    if ext == ".pdf":
        return raw.startswith(b"%PDF-") and b"%%EOF" in raw[-2048:]
    if ext == ".wav":
        return len(raw) >= 44 and raw[:4] == b"RIFF" and raw[8:12] == b"WAVE"
    if ext == ".mp3":
        return len(raw) > 10 and (raw.startswith(b"ID3") or (raw[0] == 255 and raw[1] & 0xe0 == 0xe0))
    if ext == ".ogg":
        return len(raw) > 27 and raw.startswith(b"OggS")
    if ext == ".webm":
        return raw.startswith(b"\x1a\x45\xdf\xa3") and b"webm" in raw[:512]
    return ext in (".m4a", ".mov", ".mp4") and len(raw) >= 16 and raw[4:8] == b"ftyp"


def _decode(files, *, vision=False):
    if not isinstance(files, list) or not 1 <= len(files) <= 4:
        raise ValueError("每条消息可附 1–4 个文件")
    remaining = MAX_BYTES
    for f in files:
        if not isinstance(f, dict) or set(f) != {"name", "mime_type", "data"}:
            raise ValueError("只能上传明确选中的附件内容")
        name, mime, encoded = f["name"], f["mime_type"], f["data"]
        if (not isinstance(name, str) or not 1 <= len(name) <= 160 or name != name.strip()
                or any(unicodedata.category(c).startswith("C") or c in '/\\:*?"<>|' for c in name)):
            raise ValueError("请使用简短文件名，不能包含路径或控制字符")
        ext = "." + name.rsplit(".", 1)[-1].lower()
        canonical = MIME_TYPES.get(ext)
        if "." not in name or not canonical or not isinstance(mime, str):
            raise ValueError("不支持这种附件类型")
        kind = "pdf" if ext == ".pdf" else canonical.split("/")[0]
        if vision and (kind != "image" or mime != canonical):
            raise ValueError("视觉输入只接受匹配的图片")
        aliases = {".md": ("text/plain",), ".csv": ("text/plain", "application/vnd.ms-excel"),
                   ".wav": ("audio/x-wav",), ".mp3": ("audio/mp3",), ".m4a": ("audio/x-m4a",),
                   ".webm": ("audio/webm",), ".jpg": ("image/pjpeg",), ".jpeg": ("image/pjpeg",)}
        if mime not in ("", "application/octet-stream", canonical, *aliases.get(ext, ())):
            raise ValueError("附件类型与扩展名不匹配")
        if not isinstance(encoded, str) or not encoded or len(encoded) > ((remaining + 2) // 3) * 4:
            raise ValueError("文件不能为空，合计最多 8 MiB")
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError("附件编码无效") from None
        remaining -= len(raw)
        if not raw or remaining < 0:
            raise ValueError("文件不能为空，合计最多 8 MiB")
        meta = dict(name=name, mime_type=canonical, size=len(raw), kind=kind)
        preview = None
        if kind == "image":
            dims, preview = _picture(raw, canonical, not vision)
            meta.update(dims)
        elif not _matches(raw, ext, kind):
            raise ValueError("附件内容与格式不符，文本请使用 UTF-8")
        yield meta, raw, preview


def validate_images(images):
    for _ in _decode(images, vision=True):
        pass
    return images


def prepare(files):
    try:
        return [(dict(meta, id=uid("f"), sha256=hashlib.sha256(raw).hexdigest()), raw, thumb)
                for meta, raw, thumb in _decode(files)]
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


def create_table(db):
    db.execute("CREATE TABLE IF NOT EXISTS room_media (room TEXT, id TEXT, content BLOB,"
               " preview BLOB, PRIMARY KEY(room,id))")


def write(db, token, files):
    used = db.execute("SELECT COALESCE(SUM(length(content)),0) FROM room_media WHERE room=?", (token,)).fetchone()[0]
    require(used + sum(len(raw) for _, raw, _ in files) <= MAX_ROOM_BYTES,
            "该群附件已达容量上限，请先移除不再需要的附件", 409)
    db.executemany("INSERT INTO room_media VALUES(?,?,?,?)",
                   [(token, meta["id"], raw, thumb) for meta, raw, thumb in files])


def read(db, data, body):
    fid = body.get("attachment")
    thumbnail = body.get("thumbnail", False)
    require(isinstance(fid, str) and re.fullmatch("f_[a-f0-9]{24}", fid)
            and type(thumbnail) is bool, "无效附件请求")
    meta = next((m for msg in data["messages"] for m in msg.get("attachments", []) if m["id"] == fid), None)
    require(meta, "群附件不存在或已移除", 410)
    require(not thumbnail or meta["kind"] == "image", "仅图片支持缩略图")
    column = "preview" if thumbnail else "content"
    row = db.execute(f"SELECT {column} FROM room_media WHERE room=? AND id=?", (data["token"], fid)).fetchone()
    require(row and row[0], "群附件不存在或已移除", 410)
    raw = row[0]
    result = dict(meta, data=base64.b64encode(raw).decode("ascii"))
    if thumbnail:
        result.update(mime_type="image/png", size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        result.pop("width", None)
        result.pop("height", None)
    return result


def ids(data):
    return {m["id"] for msg in data["messages"] for m in msg.get("attachments", [])}


def assign(delivery, attachments, engine):
    images = [file["id"] for file in attachments if file["kind"] == "image" and engine in ("codex", "agy")]
    delivery.update(image_ids=images, attachment_count=len(attachments))
    if engine == "inbox" and any(file["kind"] == "image" for file in attachments):
        delivery["inbox_images"] = True


def status(d):
    if not d.get("attachment_count"):
        return {}
    count = len(d["image_ids"])
    if not count:
        if d.get("inbox_images"):
            return {"media_status": "仅投递文字 · 切换为自动收件后，需重新发图并指派才能传图"}
        return {"media_status": "仅投递文字 · 附件供群成员查阅"}
    if d["state"] in ("review", "done") and d.get("vision_submitted"):
        info = f"已向引擎提交 {count} 张图片，本轮已有回复"
    elif d["state"] in ("running", "steering"):
        info = f"节点已接单 · {count} 张图片待确认"
    elif d["state"] in TERMINAL:
        info = "未确认图片处理结果"
    else:
        info = f"待提交 {count} 张图片"
    if count != d["attachment_count"]:
        info += " · 其他附件仅供成员查阅"
    return {"media_status": info}


def remove(data, room, fid):
    msg = next((msg for msg in data["messages"] if any(
        m["id"] == fid for m in msg.get("attachments", []))), None)
    require(msg, "群附件不存在或已移除", 410)
    require(room.host or room.members[msg["author"]]["node_id"] == room.node, "仅发布节点或房主可移除附件", 403)
    require(not any(d["message_id"] == msg["id"] and d["state"] not in TERMINAL
                    for d in data["deliveries"]), "请先停止或完成该消息的所有投递", 409)
    msg["attachments"] = [m for m in msg["attachments"] if m["id"] != fid]
    msg["removed_attachments"] = msg.get("removed_attachments", 0) + 1
