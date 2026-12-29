"""Shared file upload persistence, path-safety validation, and prompt formatting helpers."""

from __future__ import annotations

import hashlib
import hmac
import mimetypes
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .config import DATA_DIR, ensure_data_dirs

MAX_UPLOAD_BYTES = 24 * 1024 * 1024
DEFAULT_MAX_LARGE_UPLOAD_MB = 500
CHUNK_SIZE_BYTES = 2 * 1024 * 1024
MAX_CHUNK_BYTES = 4 * 1024 * 1024
CHUNK_UPLOAD_TTL_SEC = 3600
MAX_ACTIVE_CHUNK_UPLOADS = 16
MAX_SESSION_FILES = 8


def get_max_large_upload_bytes() -> int:
    """Return configured max size for chunked general file uploads (default 500 MiB, clamped 24..2048 MiB)."""
    raw = str(os.environ.get("SWARMUNITY_MAX_UPLOAD_MB", "") or "").strip()
    mb = DEFAULT_MAX_LARGE_UPLOAD_MB
    if raw:
        try:
            mb = int(float(raw))
        except (TypeError, ValueError):
            mb = DEFAULT_MAX_LARGE_UPLOAD_MB
    mb = max(24, min(2048, mb))
    return mb * 1024 * 1024

# Common document, spreadsheet, data, code, and archive MIME mappings.
# Used both for accurate Content-Type serving and assistant upload allowlisting.
FILE_EXT_MIME: dict[str, str] = {
    # Spreadsheets & tabular data
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
    ".xlsm": "application/vnd.ms-excel.sheet.macroEnabled.12",
    ".ods": "application/vnd.oasis.opendocument.spreadsheet",
    ".csv": "text/csv; charset=utf-8",
    ".tsv": "text/tab-separated-values; charset=utf-8",
    # Documents & presentations
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
    ".odt": "application/vnd.oasis.opendocument.text",
    ".rtf": "application/rtf",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".ppt": "application/vnd.ms-powerpoint",
    ".odp": "application/vnd.oasis.opendocument.presentation",
    # Plain text, markup, config & structured data
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".markdown": "text/markdown; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".jsonl": "application/x-ndjson; charset=utf-8",
    ".yaml": "application/yaml; charset=utf-8",
    ".yml": "application/yaml; charset=utf-8",
    ".toml": "application/toml; charset=utf-8",
    ".ini": "text/plain; charset=utf-8",
    ".cfg": "text/plain; charset=utf-8",
    ".conf": "text/plain; charset=utf-8",
    ".xml": "application/xml; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".log": "text/plain; charset=utf-8",
    ".sql": "text/plain; charset=utf-8",
    # Source code
    ".py": "text/x-python; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".jsx": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".cjs": "text/javascript; charset=utf-8",
    ".ts": "text/typescript; charset=utf-8",
    ".tsx": "text/typescript; charset=utf-8",
    ".sh": "text/x-shellscript; charset=utf-8",
    ".bash": "text/x-shellscript; charset=utf-8",
    ".zsh": "text/x-shellscript; charset=utf-8",
    ".ps1": "text/plain; charset=utf-8",
    ".bat": "text/plain; charset=utf-8",
    ".c": "text/x-c; charset=utf-8",
    ".cc": "text/x-c++src; charset=utf-8",
    ".cpp": "text/x-c++src; charset=utf-8",
    ".h": "text/x-chdr; charset=utf-8",
    ".hpp": "text/x-c++hdr; charset=utf-8",
    ".go": "text/x-go; charset=utf-8",
    ".rs": "text/x-rust; charset=utf-8",
    ".java": "text/x-java-source; charset=utf-8",
    ".kt": "text/plain; charset=utf-8",
    ".swift": "text/plain; charset=utf-8",
    ".rb": "text/plain; charset=utf-8",
    ".php": "text/plain; charset=utf-8",
    ".vue": "text/plain; charset=utf-8",
    ".svelte": "text/plain; charset=utf-8",
    # Archives
    ".zip": "application/zip",
    ".tar": "application/x-tar",
    ".gz": "application/gzip",
    ".tgz": "application/gzip",
    ".xz": "application/x-xz",
    ".bz2": "application/x-bzip2",
    ".zst": "application/zstd",
    ".7z": "application/x-7z-compressed",
    ".rar": "application/vnd.rar",
    # Video / 3D / binary datasets
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".parquet": "application/octet-stream",
    ".glb": "model/gltf-binary",
    ".obj": "text/plain; charset=utf-8",
    ".ply": "application/octet-stream",
    ".usd": "application/octet-stream",
    ".usdz": "model/vnd.usdz+zip",
    # Vector / HDR / misc
    ".svg": "image/svg+xml",
    ".exr": "image/x-exr",
    ".hdr": "image/vnd.radiance",
}

_SAFE_EXT_RE = re.compile(r"^\.[a-z0-9]{1,12}$")
_SAFE_STORED_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_DANGEROUS_DISPLAY_RE = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]+')


class InvalidUploadError(ValueError):
    """Raised when an upload payload or attachment reference fails security/validation checks."""


def default_uploads_dir() -> Path:
    return DATA_DIR / "uploads"


def format_file_size(num_bytes: int | float | None) -> str:
    n = max(0, int(num_bytes or 0))
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        kb = n / 1024.0
        return f"{kb:.1f} KB" if kb < 10 else f"{round(kb)} KB"
    return f"{n / (1024.0 * 1024.0):.1f} MB"


def sanitize_display_filename(filename: str, fallback: str = "upload.bin") -> str:
    """Extract a safe basename for display, stripping POSIX/Windows path segments and control chars."""
    raw = str(filename or "").replace("\x00", "").replace("\\", "/").strip()
    base = Path(raw).name if raw else ""
    cleaned = _DANGEROUS_DISPLAY_RE.sub("_", base).strip().strip(".")
    if not cleaned or cleaned in (".", ".."):
        cleaned = fallback
    if len(cleaned) > 120:
        stem = Path(cleaned).stem[:100]
        ext = Path(cleaned).suffix[:16]
        cleaned = f"{stem}{ext}" or fallback
    return cleaned


def extract_safe_extension(filename: str) -> str:
    """Return a validated lowercase extension (e.g. '.xlsx') or '' if unsafe/missing."""
    clean = sanitize_display_filename(filename, fallback="")
    ext = Path(clean).suffix.lower()
    if ext and _SAFE_EXT_RE.fullmatch(ext):
        return ext
    return ""


def normalize_file_mime(filename: str, mime_type: str = "") -> str:
    """Resolve an accurate MIME type from extension mapping, client header, or mimetypes."""
    ext = extract_safe_extension(filename)
    low_mime = (mime_type or "").split(";", 1)[0].strip().lower()
    if ext in FILE_EXT_MIME:
        return FILE_EXT_MIME[ext]
    if low_mime and low_mime != "application/octet-stream":
        return low_mime
    guessed = mimetypes.guess_type(f"file{ext}")[0] if ext else None
    if guessed:
        return guessed
    return "application/octet-stream"


def save_general_upload(
    raw_bytes: bytes,
    filename: str,
    mime_type: str = "",
    *,
    uploads_dir: Path | None = None,
) -> dict[str, Any]:
    """Persist an uploaded general file into `data/uploads/` and return sanitized public metadata.

    Never exposes internal filesystem paths in the returned dict; server-side callers must
    re-resolve `/api/uploads/<fname>` via `resolve_session_files()`.
    """
    if not raw_bytes:
        raise InvalidUploadError("上传文件内容为空")
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise InvalidUploadError(f"文件过大（{len(raw_bytes) / (1024 * 1024):.1f}MB），单文件上限 24MB")

    clean_name = sanitize_display_filename(filename, fallback="upload.bin")
    ext = extract_safe_extension(clean_name)
    norm_mime = normalize_file_mime(clean_name, mime_type)
    if not ext:
        guessed_ext = mimetypes.guess_extension(norm_mime.split(";", 1)[0].strip()) or ".bin"
        ext = guessed_ext.lower() if _SAFE_EXT_RE.fullmatch(guessed_ext.lower()) else ".bin"

    target_dir = uploads_dir if uploads_dir is not None else default_uploads_dir()
    if uploads_dir is None:
        ensure_data_dirs()
    target_dir.mkdir(parents=True, exist_ok=True)

    fname = f"file-{int(time.time() * 1000)}-{uuid.uuid4().hex[:6]}{ext}"
    fpath = target_dir / fname
    resolved_dir = target_dir.resolve()
    if fpath.resolve().parent != resolved_dir:
        raise InvalidUploadError("非法文件路径")
    fpath.write_bytes(raw_bytes)

    return {
        "id": uuid.uuid4().hex[:8],
        "kind": "file",
        "name": clean_name,
        "url": f"/api/uploads/{fname}",
        "mime_type": norm_mime,
        "size": len(raw_bytes),
    }


def resolve_upload_filename(filename: str, *, uploads_dir: Path | None = None) -> Path:
    """Strictly validate a filename under `data/uploads/` and return its resolved Path."""
    raw = str(filename or "").strip()
    if (
        not raw
        or "/" in raw
        or "\\" in raw
        or ".." in raw
        or "\x00" in raw
        or not _SAFE_STORED_NAME_RE.fullmatch(raw)
    ):
        raise InvalidUploadError("非法文件名")

    target_dir = uploads_dir if uploads_dir is not None else default_uploads_dir()
    resolved_dir = target_dir.resolve()
    candidate = (target_dir / raw).resolve()
    if candidate.parent != resolved_dir:
        raise InvalidUploadError("非法文件路径")
    if not candidate.is_file():
        raise FileNotFoundError(f"文件不存在：{raw}")
    return candidate


def resolve_session_files(
    files: list[dict[str, Any]] | None,
    *,
    uploads_dir: Path | None = None,
    max_files: int = MAX_SESSION_FILES,
) -> tuple[list[dict[str, Any]], list[tuple[dict[str, Any], Path]]]:
    """Validate client-supplied session `files` refs strictly against `data/uploads/`.

    Security iron rule:
    - Never trust any client-supplied disk path (any `path` key is ignored).
    - Every item's `url` MUST strictly match `/api/uploads/<safe_filename>` with no
      path separators or `..`, and MUST resolve to an existing regular file under `uploads_dir`.
    """
    if not files:
        return [], []

    target_dir = uploads_dir if uploads_dir is not None else default_uploads_dir()
    ui_refs: list[dict[str, Any]] = []
    resolved: list[tuple[dict[str, Any], Path]] = []
    seen_urls: set[str] = set()

    for raw_item in list(files)[:max_files]:
        if not isinstance(raw_item, dict):
            raise InvalidUploadError("附件格式非法")
        url = str(raw_item.get("url") or "").strip()
        if not url.startswith("/api/uploads/"):
            raise InvalidUploadError("非法附件路径，仅允许已上传的 /api/uploads/ 文件")
        fname = url[len("/api/uploads/") :]
        try:
            fpath = resolve_upload_filename(fname, uploads_dir=target_dir)
        except FileNotFoundError as exc:
            raise InvalidUploadError(f"附件文件不存在或已被清理：{fname}") from exc

        canonical_url = f"/api/uploads/{fname}"
        if canonical_url in seen_urls:
            continue
        seen_urls.add(canonical_url)

        clean_name = sanitize_display_filename(str(raw_item.get("name") or fname), fallback=fname)
        mime = normalize_file_mime(clean_name, str(raw_item.get("mime_type") or ""))
        size = fpath.stat().st_size
        ui_ref = {
            "id": str(raw_item.get("id") or uuid.uuid4().hex[:8]),
            "kind": "file",
            "name": clean_name,
            "url": canonical_url,
            "mime_type": mime,
            "size": size,
        }
        ui_refs.append(ui_ref)
        resolved.append((ui_ref, fpath))

    return ui_refs, resolved


def format_files_prompt_block(resolved_files: list[tuple[dict[str, Any], Path]]) -> str:
    """Format validated local file paths for injection into an agent prompt."""
    if not resolved_files:
        return ""
    lines = ["[用户附带本地文件（可直接读取）]"]
    for meta, fpath in resolved_files:
        size_label = format_file_size(meta.get("size") or 0)
        lines.append(f"- {meta['name']} ({size_label}): {fpath.resolve()}")
    return "\n".join(lines)


_SAFE_UPLOAD_ID_RE = re.compile(r"^[0-9a-f]{16,64}$")


@dataclass
class _ChunkUploadSession:
    upload_id: str
    clean_name: str
    ext: str
    mime_type: str
    total_size: int
    uploads_dir: Path
    part_path: Path
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    received_bytes: int = 0
    next_index: int = 0
    hasher: Any = field(default_factory=hashlib.sha256)


class ChunkedUploadManager:
    """Thread-safe sequential chunked uploader for large general files.

    Appends chunks directly into `<uploads_dir>/.chunk_tmp/<upload_id>.part`
    (zero double disk space) and atomically `os.replace`s into `data/uploads/file-*`
    on `finish()`, with automatic TTL sweeping of abandoned partial files.
    """

    def __init__(
        self,
        uploads_dir: Path | Callable[[], Path] | None = None,
        *,
        ttl_sec: int = CHUNK_UPLOAD_TTL_SEC,
        max_active: int = MAX_ACTIVE_CHUNK_UPLOADS,
        max_bytes_fn: Callable[[], int] | None = None,
    ) -> None:
        self._uploads_dir = uploads_dir
        self._ttl_sec = max(60, int(ttl_sec))
        self._max_active = max(1, int(max_active))
        self._max_bytes_fn = max_bytes_fn or get_max_large_upload_bytes
        self._lock = threading.RLock()
        self._sessions: dict[str, _ChunkUploadSession] = {}

    def _resolve_uploads_dir(self) -> Path:
        if callable(self._uploads_dir):
            d = Path(self._uploads_dir())
        elif self._uploads_dir is not None:
            d = Path(self._uploads_dir)
        else:
            ensure_data_dirs()
            d = default_uploads_dir()
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _tmp_dir(self, uploads_dir: Path) -> Path:
        td = uploads_dir / ".chunk_tmp"
        td.mkdir(parents=True, exist_ok=True)
        return td

    def cleanup_expired(self, *, now: float | None = None) -> int:
        ts = time.time() if now is None else float(now)
        removed = 0
        with self._lock:
            expired_ids = [
                uid for uid, s in self._sessions.items() if (ts - s.updated_at) > self._ttl_sec
            ]
            for uid in expired_ids:
                sess = self._sessions.pop(uid, None)
                if sess is not None:
                    try:
                        sess.part_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    removed += 1
            active_parts = {s.part_path.name for s in self._sessions.values()}
            try:
                uploads_dir = self._resolve_uploads_dir()
                tmp_dir = uploads_dir / ".chunk_tmp"
                if tmp_dir.is_dir():
                    for p in tmp_dir.iterdir():
                        if not p.is_file() or p.name in active_parts:
                            continue
                        try:
                            if (ts - p.stat().st_mtime) > self._ttl_sec:
                                p.unlink(missing_ok=True)
                                removed += 1
                        except OSError:
                            pass
            except OSError:
                pass
        return removed

    def start(self, filename: str, total_size: int, mime_type: str = "") -> dict[str, Any]:
        self.cleanup_expired()
        try:
            size_int = int(total_size)
        except (TypeError, ValueError) as exc:
            raise InvalidUploadError("文件大小参数无效") from exc
        if size_int <= 0:
            raise InvalidUploadError("不能上传空文件")
        max_bytes = int(self._max_bytes_fn())
        if size_int > max_bytes:
            raise InvalidUploadError(
                f"文件过大（{format_file_size(size_int)}），单文件上限 {format_file_size(max_bytes)}"
            )

        clean_name = sanitize_display_filename(filename, fallback="upload.bin")
        ext = extract_safe_extension(clean_name)
        norm_mime = normalize_file_mime(clean_name, mime_type)
        if not ext:
            guessed_ext = mimetypes.guess_extension(norm_mime.split(";", 1)[0].strip()) or ".bin"
            ext = guessed_ext.lower() if _SAFE_EXT_RE.fullmatch(guessed_ext.lower()) else ".bin"

        with self._lock:
            if len(self._sessions) >= self._max_active:
                raise InvalidUploadError("同时进行中的分片上传过多，请稍后再试")
            uploads_dir = self._resolve_uploads_dir()
            tmp_dir = self._tmp_dir(uploads_dir)
            upload_id = uuid.uuid4().hex
            part_path = tmp_dir / f"{upload_id}.part"
            part_path.write_bytes(b"")
            sess = _ChunkUploadSession(
                upload_id=upload_id,
                clean_name=clean_name,
                ext=ext,
                mime_type=norm_mime,
                total_size=size_int,
                uploads_dir=uploads_dir,
                part_path=part_path,
            )
            self._sessions[upload_id] = sess

        return {
            "upload_id": upload_id,
            "filename": clean_name,
            "mime_type": norm_mime,
            "total_size": size_int,
            "chunk_size": CHUNK_SIZE_BYTES,
            "max_bytes": max_bytes,
        }

    def append_chunk(
        self,
        upload_id: str,
        data: bytes,
        *,
        index: int | None = None,
        offset: int | None = None,
    ) -> dict[str, Any]:
        uid = str(upload_id or "").strip().lower()
        if not _SAFE_UPLOAD_ID_RE.fullmatch(uid):
            raise InvalidUploadError("无效的上传会话 ID")
        if not data:
            raise InvalidUploadError("分片内容为空")
        if len(data) > MAX_CHUNK_BYTES:
            raise InvalidUploadError(f"单个分片超过上限（{MAX_CHUNK_BYTES // (1024 * 1024)}MB）")

        with self._lock:
            sess = self._sessions.get(uid)
            if sess is None:
                raise InvalidUploadError("上传会话不存在或已过期，请重新上传")
            if index is not None and int(index) != sess.next_index:
                raise InvalidUploadError(f"分片序号不匹配（期望 {sess.next_index}，收到 {index}）")
            if offset is not None and int(offset) != sess.received_bytes:
                raise InvalidUploadError(f"分片偏移不匹配（期望 {sess.received_bytes}，收到 {offset}）")
            if sess.received_bytes + len(data) > sess.total_size:
                raise InvalidUploadError("分片累计大小超出声明总大小")
            if not sess.part_path.is_file():
                self._sessions.pop(uid, None)
                raise InvalidUploadError("临时分片文件已失效，请重新上传")
            with sess.part_path.open("ab") as fh:
                fh.write(data)
            sess.received_bytes += len(data)
            sess.next_index += 1
            sess.hasher.update(data)
            sess.updated_at = time.time()
            return {
                "upload_id": uid,
                "received_bytes": sess.received_bytes,
                "total_size": sess.total_size,
                "next_index": sess.next_index,
                "complete": sess.received_bytes == sess.total_size,
            }

    def finish(self, upload_id: str, *, expected_sha256: str = "") -> dict[str, Any]:
        uid = str(upload_id or "").strip().lower()
        if not _SAFE_UPLOAD_ID_RE.fullmatch(uid):
            raise InvalidUploadError("无效的上传会话 ID")

        with self._lock:
            sess = self._sessions.get(uid)
            if sess is None:
                raise InvalidUploadError("上传会话不存在或已过期")
            if sess.received_bytes != sess.total_size:
                raise InvalidUploadError(
                    f"上传尚未完成（已收到 {sess.received_bytes} / {sess.total_size} 字节）"
                )
            if not sess.part_path.is_file() or sess.part_path.stat().st_size != sess.total_size:
                self._sessions.pop(uid, None)
                try:
                    sess.part_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise InvalidUploadError("临时文件校验失败，请重新上传")

            digest = sess.hasher.hexdigest()
            exp = str(expected_sha256 or "").strip().lower()
            if exp and not hmac.compare_digest(digest.lower(), exp):
                self._sessions.pop(uid, None)
                try:
                    sess.part_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise InvalidUploadError("文件 SHA-256 校验失败")

            fname = f"file-{int(time.time() * 1000)}-{uuid.uuid4().hex[:6]}{sess.ext}"
            fpath = sess.uploads_dir / fname
            if fpath.resolve().parent != sess.uploads_dir.resolve():
                raise InvalidUploadError("非法文件路径")
            os.replace(str(sess.part_path), str(fpath))
            self._sessions.pop(uid, None)

        return {
            "id": uuid.uuid4().hex[:8],
            "kind": "file",
            "name": sess.clean_name,
            "url": f"/api/uploads/{fname}",
            "mime_type": sess.mime_type,
            "size": sess.received_bytes,
            "sha256": digest,
            "processing_status": "stored",
        }

    def abort(self, upload_id: str) -> bool:
        uid = str(upload_id or "").strip().lower()
        if not _SAFE_UPLOAD_ID_RE.fullmatch(uid):
            return False
        existed = False
        with self._lock:
            sess = self._sessions.pop(uid, None)
            if sess is not None:
                existed = True
                try:
                    sess.part_path.unlink(missing_ok=True)
                except OSError:
                    pass
            else:
                try:
                    part = self._resolve_uploads_dir() / ".chunk_tmp" / f"{uid}.part"
                    if part.is_file():
                        part.unlink(missing_ok=True)
                        existed = True
                except OSError:
                    pass
        return existed
