"""Shared file upload persistence, path-safety validation, and prompt formatting helpers."""

from __future__ import annotations

import mimetypes
import re
import time
import uuid
from pathlib import Path
from typing import Any

from .config import DATA_DIR, ensure_data_dirs

MAX_UPLOAD_BYTES = 24 * 1024 * 1024
MAX_SESSION_FILES = 8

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
    ".7z": "application/x-7z-compressed",
    ".rar": "application/vnd.rar",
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
