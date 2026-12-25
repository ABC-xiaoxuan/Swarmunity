"""Read-only Graphics & Media Preview Engine for Zhongling (钟灵).

Powers mobile & remote inspection of local rendering outputs through the
authenticated Zhongling Web UI / reverse tunnel:
- Standard images (PNG/JPG/WebP/BMP/GIF/TIFF) with optional resize & 1:1 pixel mode
- HDR / EXR / PFM live tonemapping (ACES / Reinhard / Linear / False-Color / NaN-Inf)
  with real-time Exposure (EV) slider and cached float32 buffers
- A/B Diff heatmaps (abs / rel / signed) + linear PSNR / RMSE / MAE metrics
- Directory thumbnail gallery browsing
- Read-only scoped HTML report static proxy (preserves relative images/JS/CSS)
"""

from __future__ import annotations

import io
import mimetypes
import os
import re
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlparse

from .config import sniff_image_mime
from .uploads import FILE_EXT_MIME

os.environ.setdefault("OPENCV_IO_ENABLE_OPENEXR", "1")

import numpy as np
from PIL import Image

try:
    import cv2  # type: ignore[import-not-found]
except Exception:
    cv2 = None  # type: ignore[assignment]


HDR_SUFFIXES = {".exr", ".hdr", ".pfm"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
HTML_SUFFIXES = {".html", ".htm"}
VIDEO_SUFFIXES = {".mp4", ".webm", ".mov", ".m4v"}
PDF_SUFFIXES = {".pdf"}
SVG_SUFFIXES = {".svg"}
TEXT_SUFFIXES = {
    ".txt", ".log", ".md", ".markdown", ".json", ".jsonl", ".csv", ".tsv",
    ".yaml", ".yml", ".toml", ".ini", ".cfg", ".py", ".js", ".jsx", ".ts",
    ".tsx", ".css", ".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".cu", ".cuh",
    ".glsl", ".hlsl", ".wgsl", ".slang", ".sh", ".ps1", ".bat", ".xml",
}

VIEWABLE_GALLERY_SUFFIXES = HDR_SUFFIXES | IMAGE_SUFFIXES | HTML_SUFFIXES | VIDEO_SUFFIXES | SVG_SUFFIXES | PDF_SUFFIXES

# Max raw file transfer over 32MB base64 WebSocket frame (~22MB raw -> ~29MB b64)
MAX_RAW_BYTES = 22 * 1024 * 1024
MAX_RANGE_CHUNK_BYTES = 2 * 1024 * 1024


class RangeNotSatisfiableError(Exception):
    def __init__(self, total_size: int) -> None:
        super().__init__(f"Requested range not satisfiable (size={total_size})")
        self.total_size = total_size

# LRU cache of decoded float32 RGB arrays: key=(str(resolved), mtime_ns, size)
_HDR_CACHE_LOCK = threading.Lock()
_HDR_CACHE: OrderedDict[tuple[str, int, int], tuple[np.ndarray, dict[str, Any]]] = OrderedDict()
_HDR_CACHE_MAX = 8

# Scoped read-only directory tokens for relative HTML report serving
_SITE_LOCK = threading.Lock()
_SITE_TOKENS: OrderedDict[str, Path] = OrderedDict()
_SITE_MAX = 64


def parse_media_path(raw: str) -> Path:
    """Parse a local Windows/POSIX path or file:// URI into a Path."""
    s = (raw or "").strip().strip('"').strip("'")
    if not s:
        raise ValueError("路径不能为空")
    if s.lower().startswith("file:"):
        parsed = urlparse(s)
        path_part = unquote(parsed.path or "")
        if os.name == "nt" and len(path_part) >= 3 and path_part[0] == "/" and path_part[2] == ":":
            path_part = path_part[1:]
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            if os.name == "nt":
                win_tail = path_part.replace("/", "\\")
                path_part = f"\\\\{parsed.netloc}{win_tail}"
            else:
                path_part = f"//{parsed.netloc}{path_part}"
        s = path_part
    else:
        # Strip trailing #L123 or :123 line suffixes
        m_frag = re.search(r"#L?\d+(?:-L?\d+)?$", s, re.IGNORECASE)
        if m_frag:
            s = s[: m_frag.start()]
        else:
            m_colon = re.search(r":\d+(?::\d+)?$", s)
            if m_colon and not (len(s) == 2 and s[1] == ":"):
                s = s[: m_colon.start()]
        s = unquote(s)
    p = Path(s)
    if not p.exists():
        raise FileNotFoundError(f"路径不存在：{p}")
    return p.resolve()


def classify_path(p: Path) -> str:
    if p.is_dir():
        return "dir"
    suf = p.suffix.lower()
    if suf in HDR_SUFFIXES:
        return "hdr"
    if suf in IMAGE_SUFFIXES:
        return "image"
    if suf in HTML_SUFFIXES:
        return "html"
    if suf in VIDEO_SUFFIXES:
        return "video"
    if suf in PDF_SUFFIXES:
        return "pdf"
    if suf in SVG_SUFFIXES:
        return "svg"
    if suf in TEXT_SUFFIXES:
        return "text"
    return "other"


def _natural_sort_key(name: str) -> list[Any]:
    return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", name)]


def _srgb_to_linear(img01: np.ndarray) -> np.ndarray:
    return np.where(img01 <= 0.04045, img01 / 12.92, np.power(np.clip((img01 + 0.055) / 1.055, 0.0, None), 2.4))


def _linear_to_srgb(lin: np.ndarray) -> np.ndarray:
    x = np.clip(lin, 0.0, 1.0)
    return np.where(x <= 0.0031308, x * 12.92, 1.055 * np.power(x, 1.0 / 2.4) - 0.055)


def _compute_hdr_stats(rgb: np.ndarray) -> dict[str, Any]:
    nan_mask = np.isnan(rgb)
    inf_mask = np.isinf(rgb)
    nan_count = int(nan_mask.any(axis=2).sum())
    inf_count = int(inf_mask.any(axis=2).sum())
    finite = np.where(nan_mask | inf_mask, 0.0, rgb)
    luma = 0.2126 * finite[:, :, 0] + 0.7152 * finite[:, :, 1] + 0.0722 * finite[:, :, 2]
    flat = luma.reshape(-1)
    # Subsample huge images for fast percentile stats
    if flat.size > 250_000:
        step = max(1, flat.size // 250_000)
        sample = flat[::step]
    else:
        sample = flat
    pos = sample[sample >= 0]
    if pos.size == 0:
        pos = np.array([0.0], dtype=np.float32)
    return {
        "min": round(float(np.min(sample)), 5),
        "mean": round(float(np.mean(pos)), 5),
        "p50": round(float(np.percentile(pos, 50)), 5),
        "p95": round(float(np.percentile(pos, 95)), 5),
        "p99": round(float(np.percentile(pos, 99)), 5),
        "max": round(float(np.max(pos)), 4),
        "nan_count": nan_count,
        "inf_count": inf_count,
    }


def load_linear_rgb(p: Path) -> tuple[np.ndarray, dict[str, Any]]:
    """Load an HDR or LDR image into float32 linear RGB [H, W, 3] with LRU cache."""
    st = p.stat()
    key = (str(p), st.st_mtime_ns, st.st_size)
    with _HDR_CACHE_LOCK:
        hit = _HDR_CACHE.get(key)
        if hit is not None:
            _HDR_CACHE.move_to_end(key)
            return hit

    kind = classify_path(p)
    if kind == "hdr":
        if cv2 is None:
            raise RuntimeError("本机未安装 OpenCV，无法解码 EXR/HDR")
        raw = cv2.imread(str(p), cv2.IMREAD_UNCHANGED)
        if raw is None:
            raise RuntimeError(f"OpenCV 无法读取文件：{p.name}")
        arr = raw.astype(np.float32)
        if arr.ndim == 2:
            rgb = np.stack([arr, arr, arr], axis=-1)
        elif arr.shape[2] == 1:
            rgb = np.repeat(arr, 3, axis=2)
        else:
            # OpenCV loads BGR / BGRA
            rgb = arr[:, :, :3][:, :, ::-1].copy()
        stats = _compute_hdr_stats(rgb)
    else:
        with Image.open(p) as im:
            im_rgb = im.convert("RGB")
            arr01 = np.asarray(im_rgb, dtype=np.float32) / 255.0
        rgb = _srgb_to_linear(arr01).astype(np.float32)
        stats = _compute_hdr_stats(rgb)

    meta = {
        "width": int(rgb.shape[1]),
        "height": int(rgb.shape[0]),
        "channels": 3,
        "stats": stats,
        "is_hdr": kind == "hdr",
    }
    with _HDR_CACHE_LOCK:
        _HDR_CACHE[key] = (rgb, meta)
        _HDR_CACHE.move_to_end(key)
        while len(_HDR_CACHE) > _HDR_CACHE_MAX:
            _HDR_CACHE.popitem(last=False)
    return rgb, meta


def _apply_turbo_colormap(t01: np.ndarray) -> np.ndarray:
    """Map normalized [0, 1] float array to uint8 RGB using OpenCV Turbo or fallback heatmap."""
    u8 = np.clip(t01 * 255.0 + 0.5, 0, 255).astype(np.uint8)
    if cv2 is not None:
        cm = getattr(cv2, "COLORMAP_TURBO", cv2.COLORMAP_INFERNO)
        bgr = cv2.applyColorMap(u8, cm)
        return bgr[:, :, ::-1]
    # Pure numpy fallback inferno-like ramp
    r = np.clip(1.5 * t01, 0, 1)
    g = np.clip(1.8 * (t01 - 0.35), 0, 1)
    b = np.clip(1.0 - 2.2 * np.abs(t01 - 0.25), 0, 1)
    return np.clip(np.stack([r, g, b], axis=-1) * 255.0 + 0.5, 0, 255).astype(np.uint8)


def _tonemap_to_u8(rgb: np.ndarray, ev: float = 0.0, tm: str = "aces") -> np.ndarray:
    tm_mode = (tm or "aces").strip().lower()
    nan_mask = np.isnan(rgb).any(axis=2)
    inf_mask = np.isinf(rgb).any(axis=2)
    clean = np.where(np.isnan(rgb) | np.isinf(rgb), 0.0, rgb)
    scale = float(2.0 ** float(np.clip(ev, -12.0, 12.0)))
    x = np.maximum(clean, 0.0) * scale

    if tm_mode == "falsecolor":
        luma = 0.2126 * x[:, :, 0] + 0.7152 * x[:, :, 1] + 0.0722 * x[:, :, 2]
        # Map log2(luma) from [-6, +6] EV -> [0, 1]
        log_v = np.log2(np.maximum(luma, 1e-5))
        t01 = np.clip((log_v + 6.0) / 12.0, 0.0, 1.0)
        return _apply_turbo_colormap(t01)

    if tm_mode == "reinhard":
        mapped = x / (1.0 + x)
    elif tm_mode == "linear":
        mapped = np.clip(x, 0.0, 1.0)
    elif tm_mode == "nan":
        mapped = (x / (1.0 + x)) * 0.45
    else:
        # ACES Filmic (Narkowicz 2015)
        mapped = np.clip((x * (2.51 * x + 0.03)) / (x * (2.43 * x + 0.59) + 0.14), 0.0, 1.0)

    srgb = _linear_to_srgb(mapped)
    out = np.clip(srgb * 255.0 + 0.5, 0, 255).astype(np.uint8)
    if tm_mode == "nan":
        if nan_mask.any():
            out[nan_mask] = np.array([255, 0, 255], dtype=np.uint8)
        if inf_mask.any():
            out[inf_mask] = np.array([0, 255, 255], dtype=np.uint8)
    return out


def _resize_u8(img_u8: np.ndarray, max_dim: int) -> np.ndarray:
    if max_dim <= 0:
        return img_u8
    h, w = img_u8.shape[:2]
    longest = max(h, w)
    if longest <= max_dim:
        return img_u8
    ratio = max_dim / float(longest)
    nw = max(1, int(round(w * ratio)))
    nh = max(1, int(round(h * ratio)))
    if cv2 is not None:
        return cv2.resize(img_u8, (nw, nh), interpolation=cv2.INTER_AREA)
    return np.asarray(Image.fromarray(img_u8).resize((nw, nh), Image.Resampling.LANCZOS))


def _encode_image_bytes(img_u8: np.ndarray, fmt: str = "webp") -> tuple[bytes, str]:
    f = (fmt or "webp").strip().lower()
    pil = Image.fromarray(img_u8)
    buf = io.BytesIO()
    if f == "png":
        pil.save(buf, format="PNG", compress_level=3)
        return buf.getvalue(), "image/png"
    if f in ("jpg", "jpeg"):
        pil.save(buf, format="JPEG", quality=90)
        return buf.getvalue(), "image/jpeg"
    pil.save(buf, format="WEBP", quality=88, method=4)
    return buf.getvalue(), "image/webp"


def render_media_image(
    raw_path: str,
    ev: float = 0.0,
    tm: str = "aces",
    max_dim: int = 1600,
    fmt: str = "webp",
) -> tuple[bytes, str]:
    p = parse_media_path(raw_path)
    kind = classify_path(p)
    if kind not in ("hdr", "image"):
        raise ValueError(f"不支持作为图像渲染的文件类型：{p.suffix}")

    # Fast-path for standard LDR images when no EV/tonemap/resize needed
    if kind == "image" and abs(ev) < 1e-4 and tm in ("none", "aces", "auto", ""):
        if max_dim <= 0 and p.stat().st_size <= MAX_RAW_BYTES and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
            raw = p.read_bytes()
            mime = sniff_image_mime(raw, mimetypes.guess_type(str(p))[0] or "image/png")
            return raw, mime
        with Image.open(p) as im:
            im_rgb = im.convert("RGB")
            arr = np.asarray(im_rgb, dtype=np.uint8)
        arr = _resize_u8(arr, max_dim)
        return _encode_image_bytes(arr, fmt="png" if max_dim <= 0 else fmt)

    rgb, _ = load_linear_rgb(p)
    effective_tm = "linear" if (kind == "image" and tm in ("none", "auto", "")) else (tm or "aces")
    u8 = _tonemap_to_u8(rgb, ev=ev, tm=effective_tm)
    u8 = _resize_u8(u8, max_dim)
    return _encode_image_bytes(u8, fmt="png" if max_dim <= 0 else fmt)


def _align_pair(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    if a.shape[:2] == b.shape[:2]:
        return a, b
    th, tw = a.shape[:2]
    if cv2 is not None:
        b_res = cv2.resize(b, (tw, th), interpolation=cv2.INTER_AREA)
    else:
        b_res = np.asarray(Image.fromarray(np.clip(b * 255, 0, 255).astype(np.uint8)).resize((tw, th)), dtype=np.float32) / 255.0
    return a, b_res


def compute_diff_stats(raw_path_a: str, raw_path_b: str, ev: float = 0.0) -> dict[str, Any]:
    pa = parse_media_path(raw_path_a)
    pb = parse_media_path(raw_path_b)
    a, ma = load_linear_rgb(pa)
    b, mb = load_linear_rgb(pb)
    a, b = _align_pair(a, b)

    scale = float(2.0 ** float(np.clip(ev, -12.0, 12.0)))
    ac = np.where(np.isnan(a) | np.isinf(a), 0.0, a) * scale
    bc = np.where(np.isnan(b) | np.isinf(b), 0.0, b) * scale
    diff = np.abs(ac - bc)

    mae = float(np.mean(diff))
    mse = float(np.mean((ac - bc) ** 2))
    rmse = float(np.sqrt(mse))
    rel_mae = float(np.mean(diff / (np.abs(ac) + 0.01)))
    # PSNR in sRGB-clamped [0, 1] domain (standard perceptual reference)
    sa = _linear_to_srgb(np.clip(ac / (1.0 + np.maximum(ac, 0.0)) if ma["is_hdr"] else ac, 0.0, 1.0))
    sb = _linear_to_srgb(np.clip(bc / (1.0 + np.maximum(bc, 0.0)) if mb["is_hdr"] else bc, 0.0, 1.0))
    smse = float(np.mean((sa - sb) ** 2))
    psnr = float(99.99 if smse < 1e-10 else 10.0 * np.log10(1.0 / smse))

    return {
        "a": {"path": str(pa), "name": pa.name, "width": ma["width"], "height": ma["height"], "is_hdr": ma["is_hdr"]},
        "b": {"path": str(pb), "name": pb.name, "width": mb["width"], "height": mb["height"], "is_hdr": mb["is_hdr"]},
        "mae": round(mae, 6),
        "rmse": round(rmse, 6),
        "rel_mae": round(rel_mae, 5),
        "psnr": round(psnr, 2),
    }


def render_diff_image(
    raw_path_a: str,
    raw_path_b: str,
    ev: float = 0.0,
    gain: float = 4.0,
    mode: str = "abs",
    max_dim: int = 1600,
    fmt: str = "webp",
) -> tuple[bytes, str]:
    pa = parse_media_path(raw_path_a)
    pb = parse_media_path(raw_path_b)
    a, _ = load_linear_rgb(pa)
    b, _ = load_linear_rgb(pb)
    a, b = _align_pair(a, b)

    scale = float(2.0 ** float(np.clip(ev, -12.0, 12.0)))
    g = float(np.clip(gain, 0.25, 256.0))
    ac = np.where(np.isnan(a) | np.isinf(a), 0.0, a) * scale
    bc = np.where(np.isnan(b) | np.isinf(b), 0.0, b) * scale
    m = (mode or "abs").strip().lower()

    if m == "signed":
        # Signed luminance difference: red = A > B, blue = B > A
        la = 0.2126 * ac[:, :, 0] + 0.7152 * ac[:, :, 1] + 0.0722 * ac[:, :, 2]
        lb = 0.2126 * bc[:, :, 0] + 0.7152 * bc[:, :, 1] + 0.0722 * bc[:, :, 2]
        d = (la - lb) * g
        pos = np.clip(d, 0.0, 1.0)
        neg = np.clip(-d, 0.0, 1.0)
        base = np.full_like(pos, 0.08)
        r = np.clip(base + pos * 0.92, 0.0, 1.0)
        gr = np.clip(base + (pos + neg) * 0.18, 0.0, 1.0)
        bl = np.clip(base + neg * 0.92, 0.0, 1.0)
        u8 = np.clip(np.stack([r, gr, bl], axis=-1) * 255.0 + 0.5, 0, 255).astype(np.uint8)
    elif m == "rel":
        err = np.mean(np.abs(ac - bc) / (np.abs(ac) + 0.01), axis=2)
        t01 = np.clip(err * (g * 0.25), 0.0, 1.0)
        u8 = _apply_turbo_colormap(t01)
    else:
        err = np.mean(np.abs(ac - bc), axis=2)
        t01 = np.clip(err * g, 0.0, 1.0)
        u8 = _apply_turbo_colormap(t01)

    u8 = _resize_u8(u8, max_dim)
    return _encode_image_bytes(u8, fmt="png" if max_dim <= 0 else fmt)


def list_directory_media(raw_path: str) -> dict[str, Any]:
    p = parse_media_path(raw_path)
    if not p.is_dir():
        p = p.parent
    dirs: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    try:
        entries = list(p.iterdir())
    except OSError as exc:
        raise RuntimeError(f"无法读取目录：{exc}") from exc

    for entry in entries:
        if entry.name.startswith("."):
            continue
        try:
            st = entry.stat()
        except OSError:
            continue
        if entry.is_dir():
            dirs.append({"path": str(entry), "name": entry.name, "mtime": st.st_mtime})
        elif entry.is_file():
            kind = classify_path(entry)
            if kind in ("hdr", "image", "html", "video", "svg", "pdf"):
                files.append(
                    {
                        "path": str(entry),
                        "name": entry.name,
                        "kind": kind,
                        "size": st.st_size,
                        "mtime": st.st_mtime,
                    }
                )

    dirs.sort(key=lambda d: _natural_sort_key(d["name"]))
    files.sort(key=lambda f: _natural_sort_key(f["name"]))
    parent = str(p.parent) if p.parent != p else ""
    return {
        "path": str(p),
        "name": p.name or str(p),
        "parent": parent,
        "dirs": dirs[:80],
        "files": files[:160],
    }


def inspect_media(raw_path: str) -> dict[str, Any]:
    p = parse_media_path(raw_path)
    kind = classify_path(p)
    st = p.stat()
    info: dict[str, Any] = {
        "path": str(p),
        "name": p.name or str(p),
        "parent": str(p.parent) if p.parent != p else "",
        "kind": kind,
        "size": st.st_size,
        "mtime": st.st_mtime,
    }
    if kind == "dir":
        info["listing"] = list_directory_media(str(p))
        return info

    if kind in ("hdr", "image"):
        try:
            _, meta = load_linear_rgb(p)
            info.update(meta)
        except Exception as exc:
            info["meta_error"] = str(exc)

    if kind == "html":
        info["site_url"] = register_site_root(p)

    # Collect viewable siblings in the same folder for quick Prev/Next & A/B Compare
    siblings: list[dict[str, Any]] = []
    try:
        for child in p.parent.iterdir():
            if not child.is_file():
                continue
            ck = classify_path(child)
            if ck in ("hdr", "image", "html", "video", "svg", "pdf"):
                siblings.append({"path": str(child.resolve()), "name": child.name, "kind": ck})
    except OSError:
        pass
    siblings.sort(key=lambda s: _natural_sort_key(s["name"]))
    info["siblings"] = siblings[:80]
    return info


def register_site_root(html_file: Path) -> str:
    """Register parent directory of an HTML file and return scoped relative URL."""
    base_dir = html_file.parent.resolve()
    encoded_name = quote(html_file.name, safe="")
    with _SITE_LOCK:
        # Reuse existing token for same directory if present
        for tok, d in _SITE_TOKENS.items():
            if d == base_dir:
                _SITE_TOKENS.move_to_end(tok)
                return f"/api/media/site/{tok}/{encoded_name}"
        tok = uuid.uuid4().hex[:12]
        _SITE_TOKENS[tok] = base_dir
        while len(_SITE_TOKENS) > _SITE_MAX:
            _SITE_TOKENS.popitem(last=False)
    return f"/api/media/site/{tok}/{encoded_name}"


def resolve_site_asset(token: str, rel_path: str) -> Path:
    with _SITE_LOCK:
        base_dir = _SITE_TOKENS.get(token)
    if base_dir is None:
        raise FileNotFoundError("预览会话已过期，请重新打开该 HTML 报告")
    clean_rel = unquote(rel_path or "").lstrip("/\\")
    if not clean_rel or ".." in Path(clean_rel).parts:
        raise ValueError("非法相对路径")
    target = (base_dir / clean_rel).resolve()
    try:
        target.relative_to(base_dir)
    except ValueError as exc:
        raise ValueError("禁止越界访问目录外文件") from exc
    if not target.is_file():
        raise FileNotFoundError(f"资源不存在：{clean_rel}")
    return target


def read_raw_media(raw_path: str) -> tuple[bytes, str, str]:
    p = parse_media_path(raw_path)
    if not p.is_file():
        raise ValueError("目标不是文件")
    size = p.stat().st_size
    if size > MAX_RAW_BYTES:
        raise ValueError(f"文件过大（{size / (1024 * 1024):.1f}MB），超过单次传输上限 22MB")
    mime = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
    if p.suffix.lower() in TEXT_SUFFIXES and mime == "application/octet-stream":
        mime = "text/plain; charset=utf-8"
    return p.read_bytes(), mime, p.name


def read_raw_media_range(
    raw_path: str,
    range_header: str | None = None,
    head_only: bool = False,
    max_chunk_bytes: int = MAX_RANGE_CHUNK_BYTES,
    max_raw_bytes: int = MAX_RAW_BYTES,
) -> tuple[int, bytes, str, dict[str, str]]:
    """Serve raw media with RFC 7233 HTTP Byte-Range (206 Partial Content) & bounded chunk size.

    Bounding open-ended `Range: bytes=start-` slices to `max_chunk_bytes` (default 2MB)
    ensures mobile `<video>` playback over the reverse WebSocket tunnel never blocks other
    API requests or triggers WebSocket ping timeouts, and enables seeking & iOS Safari playback.
    """
    p = parse_media_path(raw_path)
    if not p.is_file():
        raise ValueError("目标不是文件")
    total_size = p.stat().st_size
    ext = p.suffix.lower()
    mime = FILE_EXT_MIME.get(ext) or mimetypes.guess_type(str(p))[0] or "application/octet-stream"
    if ext in TEXT_SUFFIXES and mime == "application/octet-stream":
        mime = "text/plain; charset=utf-8"

    base_headers: dict[str, str] = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, max-age=60",
    }
    if head_only:
        base_headers["Content-Length"] = str(total_size)
        return 200, b"", mime, base_headers

    raw_range = (range_header or "").strip()
    if raw_range and raw_range.lower().startswith("bytes="):
        if total_size <= 0:
            raise RangeNotSatisfiableError(0)
        first_spec = raw_range[6:].split(",", 1)[0].strip()
        if "-" not in first_spec:
            raise RangeNotSatisfiableError(total_size)
        start_s, end_s = first_spec.split("-", 1)
        start_s = start_s.strip()
        end_s = end_s.strip()
        try:
            if not start_s:
                # Suffix range: bytes=-N
                suffix_len = int(end_s)
                if suffix_len <= 0:
                    raise RangeNotSatisfiableError(total_size)
                start = max(0, total_size - suffix_len)
                end = total_size - 1
            else:
                start = int(start_s)
                end = int(end_s) if end_s else (total_size - 1)
        except ValueError as exc:
            raise RangeNotSatisfiableError(total_size) from exc

        if start < 0 or start >= total_size or end < start:
            raise RangeNotSatisfiableError(total_size)
        end = min(end, total_size - 1)
        if max_chunk_bytes > 0 and (end - start + 1) > max_chunk_bytes:
            end = start + max_chunk_bytes - 1

        length = end - start + 1
        with p.open("rb") as f:
            f.seek(start)
            chunk = f.read(length)
        actual_end = start + len(chunk) - 1
        headers = {
            **base_headers,
            "Content-Range": f"bytes {start}-{actual_end}/{total_size}",
            "Content-Length": str(len(chunk)),
        }
        return 206, chunk, mime, headers

    if total_size > max_raw_bytes:
        raise ValueError(f"文件过大（{total_size / (1024 * 1024):.1f}MB），请使用 Range 分段加载")
    data = p.read_bytes()
    base_headers["Content-Length"] = str(len(data))
    return 200, data, mime, base_headers
