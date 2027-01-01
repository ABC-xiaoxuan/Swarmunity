from __future__ import annotations

from collections import deque
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import httpx

from .config import AGY_BRAIN_DIR, AGY_HOME, DATA_DIR
from .lang import is_english

HANDOFF_START_MARKER = "---HANDOFF_START---"
HANDOFF_END_MARKER = "---HANDOFF_END---"
ARCHIVE_SUFFIX_RE = re.compile(r"\s*[（(]旧[·・]交接[^）)]*[）)]\s*$")
MAX_INLINE_HANDOFF_CHARS = 24000
MAX_FALLBACK_HANDOFF_CHARS = 18000
MAX_FALLBACK_TURNS = 24
MAX_FALLBACK_MSG_CHARS = 1200

# Dual-threshold bloat detection defaults:
# - Heavy / ultra-long sessions (>= 50 MB .db/jsonl OR >= 30 MB .tempmediaStorage media cache OR >= 120 msgs)
#   -> recommend clean Handoff (/compact cannot shrink append-only .db or flush .tempmediaStorage upload bloat)
# - Pure high live-context sessions (>= 200K tokens, with both .db < 50 MB and media < 30 MB)
#   -> recommend in-place /compact
HANDOFF_SUGGEST_MIN_MB = 50.0
HANDOFF_SUGGEST_MIN_BYTES = int(HANDOFF_SUGGEST_MIN_MB * 1024 * 1024)
HANDOFF_SUGGEST_MIN_MEDIA_MB = 30.0
HANDOFF_SUGGEST_MIN_MEDIA_BYTES = int(HANDOFF_SUGGEST_MIN_MEDIA_MB * 1024 * 1024)
HANDOFF_SUGGEST_MIN_MESSAGES = 120
COMPACT_SUGGEST_MIN_TOKENS = 200_000

_SIZE_CACHE_TTL_SEC = 10.0
_MEDIA_CACHE_TTL_SEC = 15.0
_CODEX_INDEX_TTL_SEC = 20.0
_size_cache_lock = threading.Lock()
_size_cache: dict[tuple[str, str], tuple[float, int]] = {}
_media_cache: dict[str, tuple[float, int, int]] = {}
_codex_index_cache: dict[str, Any] = {"ts": 0.0, "root": "", "files": []}


def _get_codex_file_index(sessions_dir: Path | None = None) -> list[tuple[str, int]]:
    root = sessions_dir if sessions_dir is not None else _default_codex_sessions_dir()
    root_str = str(root)
    now = time.monotonic()
    with _size_cache_lock:
        if (
            _codex_index_cache["root"] == root_str
            and (now - float(_codex_index_cache["ts"])) < _CODEX_INDEX_TTL_SEC
        ):
            return list(_codex_index_cache["files"])

    files: list[tuple[str, int]] = []
    if root.is_dir():
        try:
            for p in root.rglob("rollout-*"):
                if p.is_file():
                    try:
                        files.append((p.name, int(p.stat().st_size)))
                    except OSError:
                        continue
        except Exception:
            pass

    with _size_cache_lock:
        _codex_index_cache["ts"] = now
        _codex_index_cache["root"] = root_str
        _codex_index_cache["files"] = files
    return files


def measure_session_size_bytes(
    source_type: str,
    session_id: str,
    *,
    agy_home: Path | None = None,
    agy_brain_dir: Path | None = None,
    codex_sessions_dir: Path | None = None,
    use_cache: bool = True,
) -> int:
    """Measure local storage footprint (bytes) of an agy/Codex session with lightweight TTL caching."""
    src = str(source_type or "").strip().lower()
    sid = str(session_id or "").strip()
    if not sid or src == "manual":
        return 0

    custom_paths = agy_home is not None or agy_brain_dir is not None or codex_sessions_dir is not None
    cache_key = (src, sid)
    now = time.monotonic()
    if use_cache and not custom_paths:
        with _size_cache_lock:
            hit = _size_cache.get(cache_key)
            if hit is not None and (now - hit[0]) < _SIZE_CACHE_TTL_SEC:
                return hit[1]

    size_bytes = 0
    if src == "agy":
        brain_root = agy_brain_dir if agy_brain_dir is not None else AGY_BRAIN_DIR
        home_root = agy_home if agy_home is not None else (
            brain_root.parent if agy_brain_dir is not None else AGY_HOME
        )
        candidates = (
            home_root / "conversations" / f"{sid}.db",
            brain_root / sid / ".system_generated" / "logs" / "transcript_full.jsonl",
            brain_root / sid / ".system_generated" / "logs" / "transcript.jsonl",
        )
        for cand in candidates:
            try:
                if cand.is_file():
                    sz = int(cand.stat().st_size)
                    if sz > size_bytes:
                        size_bytes = sz
            except OSError:
                continue
    elif src == "codex":
        idx = _get_codex_file_index(codex_sessions_dir)
        for fname, sz in idx:
            if sid in fname and sz > size_bytes:
                size_bytes = sz

    if use_cache and not custom_paths:
        with _size_cache_lock:
            if len(_size_cache) > 512:
                _size_cache.clear()
            _size_cache[cache_key] = (now, size_bytes)
    return size_bytes


def measure_session_media_bytes(
    source_type: str,
    session_id: str,
    *,
    agy_brain_dir: Path | None = None,
    use_cache: bool = True,
) -> tuple[int, int]:
    """Measure agy `.tempmediaStorage` media cache footprint `(total_bytes, file_count)` with TTL cache."""
    src = str(source_type or "").strip().lower()
    sid = str(session_id or "").strip()
    if src != "agy" or not sid:
        return 0, 0

    custom_paths = agy_brain_dir is not None
    now = time.monotonic()
    if use_cache and not custom_paths:
        with _size_cache_lock:
            hit = _media_cache.get(sid)
            if hit is not None and (now - hit[0]) < _MEDIA_CACHE_TTL_SEC:
                return hit[1], hit[2]

    brain_root = agy_brain_dir if agy_brain_dir is not None else AGY_BRAIN_DIR
    media_dir = brain_root / sid / ".tempmediaStorage"
    total_bytes = 0
    file_count = 0
    if media_dir.is_dir():
        stack = [media_dir]
        while stack:
            cur_dir = stack.pop()
            try:
                with os.scandir(cur_dir) as it:
                    for entry in it:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(Path(entry.path))
                            elif entry.is_file(follow_symlinks=False):
                                total_bytes += int(entry.stat(follow_symlinks=False).st_size)
                                file_count += 1
                        except OSError:
                            continue
            except OSError:
                continue

    if use_cache and not custom_paths:
        with _size_cache_lock:
            if len(_media_cache) > 512:
                _media_cache.clear()
            _media_cache[sid] = (now, total_bytes, file_count)
    return total_bytes, file_count


def attach_session_sizes(
    items: list[Any],
    *,
    agy_home: Path | None = None,
    agy_brain_dir: Path | None = None,
    codex_sessions_dir: Path | None = None,
    use_cache: bool = True,
) -> list[Any]:
    """Attach `session_size_bytes`/`session_size_mb` (.db/jsonl) and `media_size_bytes`/`media_size_mb`/`media_file_count` (.tempmediaStorage)."""
    for item in items:
        if not isinstance(item, dict):
            continue
        src = str(item.get("source_type") or "agy").strip().lower()
        wid = str(item.get("work_id") or "").strip()
        worker = item.get("worker") if isinstance(item.get("worker"), dict) else {}
        sid = str(worker.get("session_id") or item.get("session_id") or wid).strip()
        sz = measure_session_size_bytes(
            src,
            sid,
            agy_home=agy_home,
            agy_brain_dir=agy_brain_dir,
            codex_sessions_dir=codex_sessions_dir,
            use_cache=use_cache,
        )
        if sz == 0 and wid and wid != sid:
            sz = measure_session_size_bytes(
                src,
                wid,
                agy_home=agy_home,
                agy_brain_dir=agy_brain_dir,
                codex_sessions_dir=codex_sessions_dir,
                use_cache=use_cache,
            )
        media_sz, media_cnt = measure_session_media_bytes(
            src,
            sid,
            agy_brain_dir=agy_brain_dir,
            use_cache=use_cache,
        )
        if media_sz == 0 and wid and wid != sid:
            media_sz, media_cnt = measure_session_media_bytes(
                src,
                wid,
                agy_brain_dir=agy_brain_dir,
                use_cache=use_cache,
            )
        item["session_size_bytes"] = sz
        item["session_size_mb"] = round(sz / (1024 * 1024), 1) if sz > 0 else 0.0
        item["media_size_bytes"] = media_sz
        item["media_size_mb"] = round(media_sz / (1024 * 1024), 1) if media_sz > 0 else 0.0
        item["media_file_count"] = media_cnt
    return items


def _is_item_hibernated(item: dict[str, Any]) -> bool:
    mem = item.get("memory") if isinstance(item.get("memory"), dict) else {}
    if mem.get("hibernated"):
        return True
    if str(item.get("state") or "").strip().lower() == "hibernated":
        return True
    worker = item.get("worker") if isinstance(item.get("worker"), dict) else {}
    if str(worker.get("status") or "").strip().lower() == "hibernated":
        return True
    return False


def _is_item_running(item: dict[str, Any]) -> bool:
    if str(item.get("state") or "").strip().lower() == "running":
        return True
    worker = item.get("worker") if isinstance(item.get("worker"), dict) else {}
    return str(worker.get("status") or "").strip().lower() == "running"


def classify_bloated_sessions(
    items: list[dict[str, Any]],
    *,
    min_mb: float = HANDOFF_SUGGEST_MIN_MB,
    min_media_mb: float = HANDOFF_SUGGEST_MIN_MEDIA_MB,
    min_messages: int = HANDOFF_SUGGEST_MIN_MESSAGES,
    compact_min_tokens: int = COMPACT_SUGGEST_MIN_TOKENS,
    include_hibernated: bool = False,
    agy_home: Path | None = None,
    agy_brain_dir: Path | None = None,
    codex_sessions_dir: Path | None = None,
) -> dict[str, Any]:
    """Classify sessions into two actionable tiers:

    1) `handoff_candidates`: storage >= `min_mb` MB OR `.tempmediaStorage` >= `min_media_mb` MB
       OR messages >= `min_messages`
       (/compact cannot shrink append-only .db/.jsonl files or flush large media caches).
    2) `compact_candidates`: not oversized on disk or media cache, but live context
       `used_tokens >= compact_min_tokens` (in-place `/compact` slashes per-step API upload traffic).
    """
    min_mb_val = max(1.0, float(min_mb))
    min_bytes = int(min_mb_val * 1024 * 1024)
    min_media_mb_val = max(1.0, float(min_media_mb))
    min_media_bytes = int(min_media_mb_val * 1024 * 1024)
    min_msgs_val = max(10, int(min_messages))
    min_toks_val = max(10_000, int(compact_min_tokens))

    handoff_candidates: list[dict[str, Any]] = []
    compact_candidates: list[dict[str, Any]] = []
    scanned = 0

    for raw in items:
        if not isinstance(raw, dict):
            continue
        src = str(raw.get("source_type") or "agy").strip().lower()
        if src == "manual":
            continue
        title = str(raw.get("title") or "")
        if ARCHIVE_SUFFIX_RE.search(title):
            continue
        hibernated = _is_item_hibernated(raw)
        if hibernated and not include_hibernated:
            continue

        scanned += 1
        wid = str(raw.get("work_id") or "").strip()
        worker = raw.get("worker") if isinstance(raw.get("worker"), dict) else {}
        sid = str(worker.get("session_id") or raw.get("session_id") or wid).strip()
        size_bytes = raw.get("session_size_bytes")
        if size_bytes is None:
            size_bytes = measure_session_size_bytes(
                src,
                sid,
                agy_home=agy_home,
                agy_brain_dir=agy_brain_dir,
                codex_sessions_dir=codex_sessions_dir,
            )
            if size_bytes == 0 and wid and wid != sid:
                size_bytes = measure_session_size_bytes(
                    src,
                    wid,
                    agy_home=agy_home,
                    agy_brain_dir=agy_brain_dir,
                    codex_sessions_dir=codex_sessions_dir,
                )
        size_bytes = int(size_bytes or 0)
        size_mb = round(size_bytes / (1024 * 1024), 1)

        media_bytes = raw.get("media_size_bytes")
        media_files = raw.get("media_file_count")
        if media_bytes is None:
            media_bytes, media_files = measure_session_media_bytes(
                src,
                sid,
                agy_brain_dir=agy_brain_dir,
            )
            if media_bytes == 0 and wid and wid != sid:
                media_bytes, media_files = measure_session_media_bytes(
                    src,
                    wid,
                    agy_brain_dir=agy_brain_dir,
                )
        media_bytes = int(media_bytes or 0)
        media_mb = round(media_bytes / (1024 * 1024), 1)
        media_files = int(media_files or 0)

        msg_count = int(raw.get("message_count") or 0)
        used_tokens = int(worker.get("used_tokens") or 0)
        running = _is_item_running(raw)

        over_size = size_bytes >= min_bytes
        over_media = media_bytes >= min_media_bytes
        over_msgs = msg_count >= min_msgs_val

        if over_size or over_media or over_msgs:
            reasons: list[str] = []
            if over_media:
                file_part = f", {media_files} 个文件" if media_files > 0 else ""
                reasons.append(f"媒体缓存 {media_mb:.1f} MB (≥ {min_media_mb_val:g} MB{file_part})")
            if over_size:
                reasons.append(f"底层体积 {size_mb:.1f} MB (≥ {min_mb_val:g} MB)")
            if over_msgs:
                reasons.append(f"{msg_count} 条消息 (≥ {min_msgs_val})")
            if over_media and (not over_size or media_bytes >= size_bytes):
                bloat_kind = "media"
            elif over_size:
                bloat_kind = "size"
            else:
                bloat_kind = "messages"
            handoff_candidates.append(
                {
                    "work_id": wid,
                    "title": title or wid[:8],
                    "project": str(raw.get("project") or ""),
                    "source_type": src,
                    "state": str(raw.get("state") or ""),
                    "hibernated": hibernated,
                    "running": running,
                    "session_size_bytes": size_bytes,
                    "session_size_mb": size_mb,
                    "media_size_bytes": media_bytes,
                    "media_size_mb": media_mb,
                    "media_file_count": media_files,
                    "message_count": msg_count,
                    "used_tokens": used_tokens,
                    "bloat_kind": bloat_kind,
                    "action": "handoff",
                    "reason": " · ".join(reasons),
                }
            )
        elif src == "agy" and not hibernated and used_tokens >= min_toks_val:
            compact_candidates.append(
                {
                    "work_id": wid,
                    "title": title or wid[:8],
                    "project": str(raw.get("project") or ""),
                    "source_type": src,
                    "state": str(raw.get("state") or ""),
                    "hibernated": False,
                    "running": running,
                    "session_size_bytes": size_bytes,
                    "session_size_mb": size_mb,
                    "media_size_bytes": media_bytes,
                    "media_size_mb": media_mb,
                    "media_file_count": media_files,
                    "message_count": msg_count,
                    "used_tokens": used_tokens,
                    "bloat_kind": "tokens",
                    "action": "compact",
                    "reason": f"上下文 {round(used_tokens / 1000)}K tokens (≥ {round(min_toks_val / 1000)}K)",
                }
            )

    handoff_candidates.sort(
        key=lambda x: (
            max(x["session_size_bytes"], x["media_size_bytes"]),
            x["session_size_bytes"] + x["media_size_bytes"],
            x["message_count"],
        ),
        reverse=True,
    )
    compact_candidates.sort(key=lambda x: x["used_tokens"], reverse=True)

    return {
        "thresholds": {
            "min_mb": min_mb_val,
            "min_media_mb": min_media_mb_val,
            "min_messages": min_msgs_val,
            "compact_min_tokens": min_toks_val,
            "include_hibernated": bool(include_hibernated),
        },
        "total_scanned": scanned,
        "handoff_candidates": handoff_candidates,
        "compact_candidates": compact_candidates,
        "handoff_count": len(handoff_candidates),
        "compact_count": len(compact_candidates),
    }

from .engine_base import (
    ALL_ENGINE_NAMES,
    default_mode_for_engine as _base_default_mode_for_engine,
    engine_capabilities_for,
    engine_display_name as _base_engine_display_name,
    is_valid_engine_id,
    registered_engine_ids,
)

VALID_HANDOFF_ENGINES: tuple[str, ...] = ALL_ENGINE_NAMES
_CODEX_SYSTEM_PREFIXES: tuple[str, ...] = (
    "<environment_context>",
    "<permissions",
    "<skills_instructions>",
    "<INSTRUCTIONS>",
    "# AGENTS.md",
)


def engine_display_name(engine: str) -> str:
    return _base_engine_display_name(engine)


def normalize_target_engine(target_engine: str, source_engine: str) -> str:
    src = str(source_engine or "agy").strip().lower()
    raw = str(target_engine or "").strip().lower()
    if not raw:
        return src
    if not is_valid_engine_id(raw):
        allowed = " / ".join(registered_engine_ids())
        raise ValueError(f"不支持的目标引擎：{target_engine}（仅支持 {allowed}）")
    return raw


def _default_mode_for_engine(engine: str) -> str:
    return _base_default_mode_for_engine(engine)


_LEGACY_EFFORT_SUFFIXES: tuple[str, ...] = ("-xhigh", "-high", "-medium", "-low")


def normalize_agy_target_model_and_effort(
    model: str | None,
    effort: str | None,
    available_models: list[dict[str, Any]] | None,
    available_efforts: list[dict[str, Any]] | None = None,
) -> tuple[str | None, str]:
    """Ensure agy handoffs always specify a valid live model ID (never None / stale suffixed ID).

    Recent `agy acp` rejects prompts with `failed to construct executor: plan model not specified`
    when `session/new` has no valid default model (e.g. legacy display name in settings.json) and
    the caller sends `model=None` or a retired suffixed ID like `gemini-4-neon-high`.
    """
    avail_ids = [
        str(m.get("id") or "").strip()
        for m in (available_models or [])
        if isinstance(m, dict) and str(m.get("id") or "").strip()
    ]
    avail_set = set(avail_ids)
    eff_ids = {
        str(e.get("id") or "").strip().lower()
        for e in (available_efforts or [])
        if isinstance(e, dict) and str(e.get("id") or "").strip()
    }

    raw_model = str(model or "").strip()
    resolved_effort = str(effort or "").strip()

    if raw_model and avail_set and raw_model not in avail_set:
        low = raw_model.lower()
        for suffix in _LEGACY_EFFORT_SUFFIXES:
            if low.endswith(suffix) and len(raw_model) > len(suffix):
                base = raw_model[: -len(suffix)]
                if base in avail_set:
                    raw_model = base
                    if not resolved_effort:
                        cand_eff = suffix[1:]
                        if not eff_ids or cand_eff in eff_ids:
                            resolved_effort = cand_eff
                    break

    if (not raw_model or (avail_set and raw_model not in avail_set)) and avail_ids:
        raw_model = "gemini-4-neon" if "gemini-4-neon" in avail_set else avail_ids[0]
        if not resolved_effort and "high" in eff_ids:
            resolved_effort = "high"

    return (raw_model or None), resolved_effort


def resolve_handoff_model_and_mode(
    *,
    source_engine: str,
    target_engine: str,
    source_model: str | None,
    source_mode: str | None,
    target_model: str = "",
) -> tuple[str | None, str]:
    """Safely map model & mode across engines without leaking incompatible model IDs."""
    src = str(source_engine or "agy").strip().lower()
    tgt = str(target_engine or src).strip().lower()
    req_model = str(target_model or "").strip()

    if tgt == src:
        model: str | None = req_model or (str(source_model).strip() if source_model else None) or None
        mode = str(source_mode or "").strip() or _default_mode_for_engine(tgt)
        return model, mode

    # Cross-engine handoff: NEVER inherit source_model unless user explicitly provided target_model
    model = req_model or None
    mode = _default_mode_for_engine(tgt)
    return model, mode


def _is_path_within(path: Path, root: str) -> bool:
    root_str = str(root or "").strip()
    if not root_str:
        return False
    try:
        p_norm = os.path.normcase(os.path.abspath(str(path)))
        r_norm = os.path.normcase(os.path.abspath(root_str))
        return os.path.commonpath([p_norm, r_norm]) == r_norm
    except (ValueError, OSError):
        return False


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _safe_slug(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", str(text or "").strip())
    return s[:24] or "session"


def clean_successor_title(
    old_title: str,
    *,
    strip_ssh_label: str = "",
) -> str:
    base = ARCHIVE_SUFFIX_RE.sub("", str(old_title or "").strip()).strip()
    lbl = str(strip_ssh_label or "").strip()
    if lbl:
        suffix = f"({lbl})"
        if base.endswith(suffix):
            base = base[: -len(suffix)].rstrip()
    return base or "接棒对话"


def make_archived_title(old_title: str) -> str:
    base = clean_successor_title(old_title)
    return f"{base} (旧·交接)"


def _default_opencode_db_path() -> Path:
    xdg = str(os.environ.get("XDG_DATA_HOME") or "").strip()
    if xdg:
        cand = Path(xdg) / "opencode" / "opencode.db"
        if cand.is_file():
            return cand
    home_cand = Path.home() / ".local" / "share" / "opencode" / "opencode.db"
    if home_cand.is_file():
        return home_cand
    local_app = str(os.environ.get("LOCALAPPDATA") or "").strip()
    if local_app:
        win_cand = Path(local_app) / "opencode" / "opencode.db"
        if win_cand.is_file():
            return win_cand
    return home_cand


def _default_codex_sessions_dir() -> Path:
    codex_home = str(os.environ.get("CODEX_HOME") or "").strip()
    base = Path(codex_home) if codex_home else (Path.home() / ".codex")
    return base / "sessions"


def _extract_opencode_text_from_payload(data_obj: Any) -> str:
    if not isinstance(data_obj, dict):
        return ""
    chunks: list[str] = []
    direct_text = data_obj.get("text")
    if isinstance(direct_text, str) and direct_text.strip():
        chunks.append(direct_text.strip())
    content = data_obj.get("content")
    if isinstance(content, str) and content.strip():
        if content.strip() not in chunks:
            chunks.append(content.strip())
    elif isinstance(content, list):
        for blk in content:
            if isinstance(blk, str) and blk.strip():
                chunks.append(blk.strip())
            elif isinstance(blk, dict):
                btype = str(blk.get("type") or "").strip().lower()
                if btype in ("text", "input_text", "output_text", ""):
                    btxt = str(blk.get("text") or "").strip()
                    if btxt and btxt not in chunks:
                        chunks.append(btxt)
    return "\n".join(chunks).strip()


def read_opencode_sqlite_messages(
    session_id: str,
    *,
    db_path: Path | None = None,
    limit: int = 80,
) -> list[dict[str, str]]:
    """Read-only fallback reader for OpenCode SQLite (supports both session_v2 and legacy tables)."""
    sid = str(session_id or "").strip()
    if not sid:
        return []
    path = db_path if db_path is not None else _default_opencode_db_path()
    if not path.is_file():
        return []

    conn: sqlite3.Connection | None = None
    try:
        uri = f"{path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = {str(row[0]) for row in cur.fetchall()}

        out: list[dict[str, str]] = []

        # 1) Prefer OpenCode session_v2 schema: session_message + session_part
        if "session_message" in tables:
            cur.execute(
                "SELECT id, type, data FROM session_message WHERE session_id = ? ORDER BY seq ASC, time_created ASC",
                (sid,),
            )
            msg_rows = cur.fetchall()
            if msg_rows:
                parts_by_msg: dict[str, list[str]] = {}
                if "session_part" in tables:
                    cur.execute(
                        "SELECT message_id, type, data FROM session_part WHERE session_id = ? ORDER BY message_id, ordinal ASC",
                        (sid,),
                    )
                    for mid, ptype, pdata_raw in cur.fetchall():
                        pt = str(ptype or "").strip().lower()
                        if pt not in ("text", ""):
                            continue
                        try:
                            pdata = json.loads(pdata_raw) if isinstance(pdata_raw, str) else {}
                        except Exception:
                            pdata = {}
                        txt = _extract_opencode_text_from_payload(pdata)
                        if txt:
                            parts_by_msg.setdefault(str(mid), []).append(txt)

                for mid, mtype, mdata_raw in msg_rows:
                    try:
                        mdata = json.loads(mdata_raw) if isinstance(mdata_raw, str) else {}
                    except Exception:
                        mdata = {}
                    role = str(mtype or mdata.get("role") or "").strip().lower()
                    if role not in ("user", "assistant"):
                        continue
                    chunks: list[str] = []
                    base_txt = _extract_opencode_text_from_payload(mdata)
                    if base_txt:
                        chunks.append(base_txt)
                    for ptxt in parts_by_msg.get(str(mid), []):
                        if ptxt not in chunks:
                            chunks.append(ptxt)
                    merged = "\n".join(chunks).strip()
                    if merged:
                        out.append({"role": role, "text": merged})

        # 2) Fallback to legacy OpenCode schema: message + part
        if not out and "message" in tables:
            cur.execute(
                "SELECT id, data FROM message WHERE session_id = ? ORDER BY time_created ASC",
                (sid,),
            )
            msg_rows = cur.fetchall()
            if msg_rows:
                parts_by_msg = {}
                if "part" in tables:
                    cur.execute(
                        "SELECT message_id, data FROM part WHERE session_id = ? ORDER BY time_created ASC",
                        (sid,),
                    )
                    for mid, pdata_raw in cur.fetchall():
                        try:
                            pdata = json.loads(pdata_raw) if isinstance(pdata_raw, str) else {}
                        except Exception:
                            pdata = {}
                        if str(pdata.get("type") or "").strip().lower() not in ("text", ""):
                            continue
                        txt = _extract_opencode_text_from_payload(pdata)
                        if txt:
                            parts_by_msg.setdefault(str(mid), []).append(txt)

                for mid, mdata_raw in msg_rows:
                    try:
                        mdata = json.loads(mdata_raw) if isinstance(mdata_raw, str) else {}
                    except Exception:
                        mdata = {}
                    role = str(mdata.get("role") or "").strip().lower()
                    if role not in ("user", "assistant"):
                        continue
                    chunks = []
                    base_txt = _extract_opencode_text_from_payload(mdata)
                    if base_txt:
                        chunks.append(base_txt)
                    for ptxt in parts_by_msg.get(str(mid), []):
                        if ptxt not in chunks:
                            chunks.append(ptxt)
                    merged = "\n".join(chunks).strip()
                    if merged:
                        out.append({"role": role, "text": merged})

        return out[-max(1, int(limit)) :]
    except Exception:
        return []
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def read_codex_jsonl_messages(
    session_id: str,
    *,
    sessions_dir: Path | None = None,
    limit: int = 80,
) -> list[dict[str, str]]:
    """Read-only fallback reader for local Codex rollout JSONL logs."""
    sid = str(session_id or "").strip()
    if not sid:
        return []
    root = sessions_dir if sessions_dir is not None else _default_codex_sessions_dir()
    if not root.is_dir():
        return []

    target_file: Path | None = None
    try:
        # Fast path: rollout filenames usually end with the session UUID
        direct_matches = sorted(
            root.rglob(f"*{sid}*.jsonl"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if direct_matches:
            target_file = direct_matches[0]
        else:
            # Secondary scan over the most recent JSONL files checking session_meta
            recent = sorted(
                root.rglob("*.jsonl"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )[:40]
            for cand in recent:
                try:
                    with cand.open("r", encoding="utf-8", errors="replace") as fh:
                        first_line = fh.readline().strip()
                    if not first_line:
                        continue
                    obj = json.loads(first_line)
                    payload = obj.get("payload") or {}
                    meta_sid = str(payload.get("session_id") or payload.get("id") or "")
                    if meta_sid == sid:
                        target_file = cand
                        break
                except Exception:
                    continue
    except Exception:
        return []

    if target_file is None or not target_file.is_file():
        return []

    out: list[dict[str, str]] = []
    event_fallback: list[dict[str, str]] = []
    try:
        with target_file.open("r", encoding="utf-8", errors="replace") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                rec_type = str(obj.get("type") or "")
                payload = obj.get("payload") or {}
                if not isinstance(payload, dict):
                    continue

                if rec_type == "response_item" and payload.get("type") == "message":
                    role = str(payload.get("role") or "").strip().lower()
                    if role not in ("user", "assistant"):
                        continue
                    content = payload.get("content") or []
                    parts: list[str] = []
                    if isinstance(content, str) and content.strip():
                        parts.append(content.strip())
                    elif isinstance(content, list):
                        for blk in content:
                            if not isinstance(blk, dict):
                                continue
                            btype = str(blk.get("type") or "")
                            if btype in ("input_text", "output_text", "text"):
                                txt = str(blk.get("text") or "").strip()
                                if txt:
                                    parts.append(txt)
                    merged = "\n".join(parts).strip()
                    if not merged:
                        continue
                    if role == "user" and merged.startswith(_CODEX_SYSTEM_PREFIXES):
                        continue
                    out.append({"role": role, "text": merged})
                elif rec_type == "event_msg":
                    ev_type = str(payload.get("type") or "")
                    if ev_type == "user_message":
                        txt = str(payload.get("message") or payload.get("text") or "").strip()
                        if txt and not txt.startswith(_CODEX_SYSTEM_PREFIXES):
                            event_fallback.append({"role": "user", "text": txt})
                    elif ev_type == "agent_message":
                        txt = str(payload.get("message") or payload.get("text") or "").strip()
                        if txt:
                            event_fallback.append({"role": "assistant", "text": txt})
    except Exception:
        return []

    chosen = out if out else event_fallback
    return chosen[-max(1, int(limit)) :]


def read_agy_transcript_messages(
    session_id: str,
    *,
    brain_dir: Path | None = None,
    limit: int = 80,
) -> list[dict[str, str]]:
    """Read-only fallback reader for local agy transcript.jsonl."""
    sid = str(session_id or "").strip()
    if not sid:
        return []
    if brain_dir is None:
        try:
            from .swarm import load_messages_from_transcript

            msgs = load_messages_from_transcript(sid, limit=limit)
            return [
                {"role": str(m.role or ""), "text": str(m.text or "").strip()}
                for m in msgs
                if str(m.role or "") in ("user", "assistant", "error") and str(m.text or "").strip()
            ]
        except Exception:
            pass

    root = brain_dir if brain_dir is not None else AGY_BRAIN_DIR
    tf = root / sid / ".system_generated" / "logs" / "transcript.jsonl"
    if not tf.is_file():
        return []
    out: deque[dict[str, str]] = deque(maxlen=max(1, int(limit)))
    try:
        with tf.open("r", encoding="utf-8", errors="replace") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                stype = str(obj.get("type") or "")
                content = str(obj.get("content") or "").strip()
                if not content:
                    continue
                if stype == "USER_INPUT":
                    out.append({"role": "user", "text": content})
                elif stype == "PLANNER_RESPONSE":
                    out.append({"role": "assistant", "text": content})
    except Exception:
        return []
    return list(out)


_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._\-]{16,}"), r"\1***REDACTED***"),
    (re.compile(r"\b(sk-[A-Za-z0-9_\-]{16,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"), "***REDACTED***"),
)


def _redact_secrets(text: str) -> str:
    s = str(text or "")
    for pat, repl in _SECRET_PATTERNS:
        s = pat.sub(repl, s)
    return s


def _clip_text(text: str, max_chars: int) -> str:
    s = _redact_secrets(str(text or "").strip())
    if len(s) <= max_chars:
        return s
    return s[: max(0, max_chars - 24)].rstrip() + "\n…（已按长度上限截断）"


def build_local_fallback_handoff_doc(
    *,
    item: dict[str, Any],
    messages: list[dict[str, Any]],
    source_engine: str,
    target_engine: str,
    next_focus: str = "",
    fallback_reason: str = "",
    max_total_chars: int = MAX_FALLBACK_HANDOFF_CHARS,
) -> str:
    """Assemble a clean 5-section handoff Markdown doc from local history & card metadata."""
    wid = str(item.get("work_id") or "")
    title = str(item.get("title") or wid[:8] or "未命名会话")
    project = str(item.get("project") or "")
    cwd = str(item.get("cwd") or "")
    worker = item.get("worker") or {}
    memory = item.get("memory") or {}
    src_model = str(item.get("model") or worker.get("model") or "")
    last_error = str(worker.get("last_error") or item.get("last_error") or "").strip()
    recap_one_line = str(memory.get("recap_one_line") or item.get("recap_one_line") or "").strip()
    recap_paragraph = str(memory.get("recap_paragraph") or item.get("recap_paragraph") or "").strip()
    status_note = str(memory.get("current_status_note") or "").strip()
    ideas = [
        it
        for it in (memory.get("ideas") or [])
        if isinstance(it, dict) and str(it.get("status") or "") != "sent" and str(it.get("text") or "").strip()
    ]

    src_label = engine_display_name(source_engine)
    tgt_label = engine_display_name(target_engine)
    is_cross = source_engine != target_engine

    reason_map = {
        "direct_fallback": "用户指定直接基于本地历史交接（跳过旧会话总结）",
        "source_error_state": "原会话处于异常/报错状态（例如额度耗尽或连接中断），已自动走本地历史兜底",
        "send_failed": "向原会话发送交接总结指令失败，已自动改用本地历史兜底",
        "poll_error": "原会话整理交接文档时报错，已自动改用本地历史兜底",
        "timeout": "等待原会话整理交接文档超时，已自动改用本地历史兜底",
        "empty_handoff_doc": "原会话未产出有效交接文档，已自动改用本地历史兜底",
    }
    reason_desc = reason_map.get(fallback_reason, fallback_reason or "本地历史兜底交接")

    clean_turns: list[dict[str, str]] = []
    error_turns: list[str] = []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "").strip().lower()
        txt = str(m.get("text") or "").strip()
        if not txt:
            continue
        if role == "error":
            error_turns.append(_clip_text(txt, 400))
        elif role in ("user", "assistant"):
            clean_turns.append({"role": role, "text": txt})

    # Keep the very first user turn (original objective) + most recent turns
    selected_turns: list[dict[str, str]] = []
    if clean_turns:
        first_user = next((t for t in clean_turns if t["role"] == "user"), None)
        tail = clean_turns[-MAX_FALLBACK_TURNS:]
        if first_user is not None and first_user not in tail:
            selected_turns.append(first_user)
            selected_turns.append({"role": "note", "text": f"（中间省略 {max(0, len(clean_turns) - len(tail) - 1)} 条较早消息）"})
        selected_turns.extend(tail)

    sec1_lines = [
        f"- **交接模式**：{'跨引擎切换接力' if is_cross else '同引擎交接开新'}（{src_label} → {tgt_label}）",
        f"- **交接方式**：{reason_desc}",
        "- **协作要求**：直接承接原会话上下文与代码基线继续推进，严禁输出或泄露任何明文密码 / API Key；不要重复做已完成的工作。",
    ]
    if status_note:
        sec1_lines.append(f"- **原会话现状备注**：{status_note}")

    sec2_lines = [
        f"- **会话标题**：{title}",
        f"- **原会话 ID**：`{wid}`",
        f"- **原引擎 / 模型**：{src_label}" + (f" / `{src_model}`" if src_model else ""),
        f"- **目标引擎**：{tgt_label}",
        f"- **关联项目**：{project or '未指定'}",
        f"- **工作目录（cwd）**：`{cwd or '默认工作目录'}`",
    ]

    sec3_header_lines: list[str] = []
    if recap_one_line:
        sec3_header_lines.append(f"- **一句话进展**：{recap_one_line}")
    if recap_paragraph:
        sec3_header_lines.append(f"- **前情提要**：{recap_paragraph}")
    if not sec3_header_lines and not selected_turns:
        preview = str(item.get("last_message_preview") or "").strip()
        if preview:
            sec3_header_lines.append(f"- **最近摘要**：{_clip_text(preview, 600)}")
        else:
            sec3_header_lines.append("- （未读取到旧会话详细消息，请先检查当前工作目录的 `git status` 与最新改动后继续。）")

    sec4_lines: list[str] = []
    if last_error:
        sec4_lines.append(f"- **原会话最后报错**：`{_clip_text(last_error, 500)}`")
    for et in error_turns[-3:]:
        sec4_lines.append(f"- **历史错误记录**：{et}")
    if not sec4_lines:
        sec4_lines.append("- 暂无明确报错记录；请结合第 3 节最近对话核对当前遗留问题。")

    sec5_lines: list[str] = []
    if next_focus.strip():
        sec5_lines.append(f"- **用户指定下一步重点**：{next_focus.strip()}")
    if ideas:
        sec5_lines.append("- **原会话未发送的草稿 / 待办**：")
        for idx, idea in enumerate(ideas[:10], start=1):
            sec5_lines.append(f"  {idx}. {_clip_text(str(idea.get('text') or ''), 300)}")
    sec5_lines.append("- **起手建议**：请先核对当前工作目录状态与第 3 节最后几轮对话进展，直接延续原目标推进或简短确认下一步方案。")

    static_head = (
        f"# 会话交接文档（{title}）\n\n"
        f"> 生成时间：{_utc_now_iso()} · 来源：{src_label} → {tgt_label} · 本地历史自动提取\n\n"
        f"## 1. 协作定位与铁律\n"
        + "\n".join(sec1_lines)
        + "\n\n## 2. 环境、路径与现有资产\n"
        + "\n".join(sec2_lines)
        + "\n\n## 3. 当前进展与代码基线\n"
        + ("\n".join(sec3_header_lines) + "\n" if sec3_header_lines else "")
    )
    static_tail = (
        "\n\n## 4. 当前痛点、未决问题与精确数据\n"
        + "\n".join(sec4_lines)
        + "\n\n## 5. 下一步直接行动\n"
        + "\n".join(sec5_lines)
        + "\n"
    )

    budget = max(1200, int(max_total_chars) - len(static_head) - len(static_tail) - 200)
    transcript_blocks: list[str] = []
    if selected_turns:
        used = 0
        # Build from newest backwards so the freshest context is always preserved if budget is tight
        reversed_rendered: list[str] = []
        # Always reserve room for the first user turn if present
        pinned_first = selected_turns[0] if (selected_turns and selected_turns[0]["role"] == "user" and len(selected_turns) > 1) else None
        pinned_block = ""
        if pinned_first is not None:
            pinned_block = f"### [初始需求 / 用户]\n{_clip_text(pinned_first['text'], min(MAX_FALLBACK_MSG_CHARS, 800))}"
            budget = max(600, budget - len(pinned_block) - 32)
            tail_turns = selected_turns[1:]
        else:
            tail_turns = selected_turns

        for turn in reversed(tail_turns):
            role = turn["role"]
            if role == "note":
                block = f"_{turn['text']}_"
            else:
                rlabel = "用户" if role == "user" else f"助手 ({src_label})"
                block = f"### [{rlabel}]\n{_clip_text(turn['text'], MAX_FALLBACK_MSG_CHARS)}"
            if used + len(block) + 2 > budget and reversed_rendered:
                break
            reversed_rendered.append(block)
            used += len(block) + 2

        if pinned_block:
            transcript_blocks.append(pinned_block)
        transcript_blocks.extend(reversed(reversed_rendered))

    transcript_section = ""
    if transcript_blocks:
        transcript_section = "\n### 最近对话记录摘录\n\n" + "\n\n".join(transcript_blocks)

    doc = (static_head + transcript_section + static_tail).strip()
    if len(doc) > max_total_chars:
        doc = doc[: max_total_chars - 32].rstrip() + "\n\n（注：已按长度上限截断）"
    return doc


def build_handoff_doc_prompt(
    target_path: Path,
    *,
    title: str,
    project: str = "",
    next_focus: str = "",
    source_engine: str = "",
    target_engine: str = "",
    inline_only: bool = False,
) -> str:
    src_norm = str(source_engine or "").strip().lower()
    tgt_norm = str(target_engine or "").strip().lower()
    if is_english():
        focus_block = (
            f"\n- **User-specified next focus** (highlight in Section 5 with an immediately actionable opening step): {next_focus.strip()}"
            if next_focus.strip()
            else ""
        )
        proj_hint = f" (Project: {project})" if project else ""
        cross_hint = (
            f"The current session \"{title}\"{proj_hint} is being handed off across engines from {engine_display_name(src_norm)} to a fresh {engine_display_name(tgt_norm)} session (make all paths, branches, commands, and pitfalls completely self-contained).\n"
            if src_norm and tgt_norm and src_norm != tgt_norm
            else f"The current session \"{title}\"{proj_hint} has a long context and is being handed off to a clean successor session.\n"
        )
        output_section = (
            f"### Output Method (Remote SSH Session)\n"
            f"Do NOT try to write to local host paths. Output the complete Markdown handoff document directly in your reply wrapped between `{HANDOFF_START_MARKER}` and `{HANDOFF_END_MARKER}`.\n\n"
            if inline_only
            else (
                f"### Output Method (prefer writing to file)\n"
                f"1. **Preferred**: Write the complete Markdown handoff document directly to: `{target_path}`\n"
                f"2. **Fallback**: If directory/sandbox permissions prevent writing to that path, include the full document in your final reply wrapped between `{HANDOFF_START_MARKER}` and `{HANDOFF_END_MARKER}`.\n\n"
            )
        )
        return (
            f"[Swarmunity Standard Session Handoff]\n"
            f"{cross_hint}"
            f"Do **NOT** edit any project code or run heavy builds/tests right now. Focus solely on writing a high-density, strictly factual Markdown handoff document:\n\n"
            f"{output_section}"
            f"### Required 5 Sections (concise, factual, NEVER include plaintext passwords or API keys)\n"
            f"1. **Collaboration Rules & Constraints**: style/persona expectations, verification iron rules, safety boundaries, and off-limits paths/resources.\n"
            f"2. **Environment, Paths & Existing Assets**: local/remote working directories, shell/command caveats, cached artifacts and outputs ready to reuse.\n"
            f"3. **Current Progress & Code Baseline**: completed modules & key file paths, git branch & uncommitted changes, passing test baseline.\n"
            f"4. **Open Issues, Pain Points & Exact Metrics**: measured numbers, repro conditions, and ruled-out dead ends.\n"
            f"5. **Immediate Next Steps**: clear prioritized TODOs and exact entry points.{focus_block}\n\n"
            + ("" if inline_only else "Once written, reply briefly with \"Handoff document ready\".")
        )
    focus_block = (
        f"\n- **用户指定的下一步重点**（请重点写入第 5 节并给出直接可执行的起手方案）：{next_focus.strip()}"
        if next_focus.strip()
        else ""
    )
    proj_hint = f"（项目：{project}）" if project else ""
    cross_hint = (
        f"当前会话「{title}」{proj_hint}准备从 {engine_display_name(src_norm)} 跨引擎交接给 {engine_display_name(tgt_norm)} 新会话无缝接棒（请确保路径、分支、命令与避坑点完全自包含，方便新引擎直接上手）。\n"
        if src_norm and tgt_norm and src_norm != tgt_norm
        else f"当前会话「{title}」{proj_hint}上下文已较长，用户准备开一个干净的新会话无缝接棒。\n"
    )
    output_section_zh = (
        f"### 输出方式（远程 SSH 会话）\n"
        f"请不要尝试写文件到本机路径，直接把完整 Markdown 交接文档全文放在你的最终回复里，并用 `{HANDOFF_START_MARKER}` 和 `{HANDOFF_END_MARKER}` 包裹。\n\n"
        if inline_only
        else (
            f"### 输出方式（二选一，优先写文件）\n"
            f"1. **优先**：用写文件工具将完整 Markdown 交接文档直接保存到：`{target_path}`\n"
            f"2. **兜底**：如果因目录/沙箱权限无法写入上述路径，请把完整交接文档全文直接放在最终回复里，并用 `{HANDOFF_START_MARKER}` 和 `{HANDOFF_END_MARKER}` 包裹。\n\n"
        )
    )
    return (
        f"[Swarmunity 标准会话交接（Handoff）]\n"
        f"{cross_hint}"
        f"请你现在**不要修改任何业务代码、不要跑耗时构建/测试**，只专注写一份高密度、纯事实的交接文档（Markdown）：\n\n"
        f"{output_section_zh}"
        f"### 必须包含的 5 个标准章节（简洁准确、无废话、严禁写入明文密码/API Key）\n"
        f"1. **协作定位与铁律**：人设/回复风格要求、验收与自检铁律、安全红线与严禁触碰的资源/路径。\n"
        f"2. **环境、路径与现有资产**：本机/远端工作目录、环境与命令避坑、已算好/已落盘可直接复用的缓存与产物路径。\n"
        f"3. **当前进展与代码基线**：已完成的核心模块与关键文件路径、Git 分支与未提交改动概况、当前测试通过基线。\n"
        f"4. **当前痛点、未决问题与精确数据**：保留关键实测数值、复现条件、以及已经排除的死胡同（防止新会话重踩坑）。\n"
        f"5. **下一步直接行动**：清晰的优先待办与具体落手点。{focus_block}\n\n"
        + ("" if inline_only else "写完后简短回复「交接文档已写好」即可。")
    )


def build_successor_prompt(
    handoff_path: Path,
    *,
    old_title: str,
    next_focus: str = "",
    inline_content: str = "",
    source_engine: str = "",
    target_engine: str = "",
    source_ssh_host: str = "",
    target_ssh_host: str = "",
    source_cwd: str = "",
    target_cwd: str = "",
    fallback_used: bool = False,
) -> str:
    src_norm = str(source_engine or "").strip().lower()
    tgt_norm = str(target_engine or "").strip().lower()
    is_cross = bool(src_norm and tgt_norm and src_norm != tgt_norm)
    src_host = str(source_ssh_host or "").strip()
    tgt_host = str(target_ssh_host or "").strip()
    is_cross_host = src_host != tgt_host
    src_cwd_s = str(source_cwd or "").strip()
    tgt_cwd_s = str(target_cwd or "").strip()
    if is_english():
        if is_cross:
            intro_line = (
                f"This is a successor session handed off across engines from {engine_display_name(src_norm)} session \"{old_title}\" to {engine_display_name(tgt_norm)}.\n"
            )
        else:
            intro_line = f"This is a fresh successor session handed off from the previous longer session \"{old_title}\".\n"
        if is_cross_host:
            src_env = f"remote SSH host `{src_host}` (`{src_cwd_s or '~'}`)" if src_host else f"local machine (`{src_cwd_s or '~'}`)"
            tgt_env = f"remote SSH host `{tgt_host}` (`{tgt_cwd_s or '~'}`)" if tgt_host else f"local machine (`{tgt_cwd_s or '~'}`)"
            intro_line += (
                f"(Environment shift: handed off from {src_env} to {tgt_env}. "
                "Do NOT assume paths from the previous host exist locally on the new host; fetch/sync files explicitly when needed.)\n"
            )
        if fallback_used:
            intro_line += "(Note: Because the previous session encountered an error/quota limit or direct-fallback mode was chosen, this handoff document was synthesized automatically from local history and memos.)\n"
        inline = str(inline_content or "").strip()
        if inline:
            truncated_note = ""
            if len(inline) > MAX_INLINE_HANDOFF_CHARS:
                inline = inline[:MAX_INLINE_HANDOFF_CHARS].rstrip()
                truncated_note = f"\n\n(Note: Truncated to inline limit; full archive saved at `{handoff_path}`.)"
            base = (
                intro_line
                + f"The handoff document is saved at `{handoff_path}`. Included inline below for convenience — please absorb all rules, environment details, cached assets, code baseline, and verified metrics (do not redo already verified/cached work):\n\n"
                + f"{HANDOFF_START_MARKER}\n{inline}\n{HANDOFF_END_MARKER}{truncated_note}\n\n"
            )
        else:
            base = (
                intro_line
                + f"Please read the full handoff document at `{handoff_path}` and absorb its rules, environment, cached assets, code baseline, and verified metrics (do not redo already verified/cached work).\n\n"
            )
        if next_focus.strip():
            return base + f"Once absorbed, focus immediately on the user's next priority:\n{next_focus.strip()}"
        return base + "Once absorbed, confirm your understanding of the current baseline and Section 5 next steps in 3-5 concise sentences, and wait for my go-ahead or proceed as agreed."
    if is_cross:
        intro_line = (
            f"这是从 {engine_display_name(src_norm)} 会话「{old_title}」跨引擎交接至 {engine_display_name(tgt_norm)} 接棒的新会话。\n"
        )
    else:
        intro_line = f"这是从上一个较长会话「{old_title}」交接过来的新会话。\n"
    if is_cross_host:
        src_env = f"远程 SSH 主机 `{src_host}`（目录 `{src_cwd_s or '~'}`）" if src_host else f"本机（目录 `{src_cwd_s or '~'}`）"
        tgt_env = f"远程 SSH 主机 `{tgt_host}`（目录 `{tgt_cwd_s or '~'}`）" if tgt_host else f"本机（目录 `{tgt_cwd_s or '~'}`）"
        intro_line += (
            f"（运行环境切换：本次交接从 {src_env} 迁移至 {tgt_env} 继续。"
            "原主机上的文件与路径不会自动出现在新环境中，切勿把旧主机路径直接当成当前环境路径，如需原主机文件请显式同步或拉取。）\n"
        )
    if fallback_used:
        intro_line += "（注：因原会话异常/额度受限或选择了本地历史直出模式，交接文档已由系统从本地历史记录与备忘自动整理落盘。）\n"

    inline = str(inline_content or "").strip()
    if inline:
        truncated_note = ""
        if len(inline) > MAX_INLINE_HANDOFF_CHARS:
            inline = inline[:MAX_INLINE_HANDOFF_CHARS].rstrip()
            truncated_note = f"\n\n（注：交接文档较长已按上限截断，完整存档位于 `{handoff_path}`。）"
        base = (
            intro_line
            + f"交接文档已存档于 `{handoff_path}`；考虑到跨目录/沙箱可能无法直接读取外部路径，以下直接附上交接文档全文，请完整吸收其中的协作铁律、环境与已缓存资产、当前代码基线以及实测数据（不要重复做已缓存/已验证的工作）：\n\n"
            + f"{HANDOFF_START_MARKER}\n{inline}\n{HANDOFF_END_MARKER}{truncated_note}\n\n"
        )
    else:
        base = (
            intro_line
            + f"请先完整阅读交接文档：`{handoff_path}`，吸收其中的协作铁律、环境与已缓存资产、当前代码基线以及实测数据（不要重复做已缓存/已验证的工作）。\n\n"
        )
    if next_focus.strip():
        return (
            base
            + f"读完后，请直接聚焦推进用户交代的下一步重点：\n{next_focus.strip()}"
        )
    return (
        base
        + "读完后，请用 3~5 句话向我简明确认你已掌握的当前基线与第 5 节的下一步计划，等我拍板或直接按约定推进。"
    )


def extract_handoff_fallback_text(assistant_text: str) -> str:
    """Extract handoff markdown from inline assistant output if the file was not written to disk."""
    raw = str(assistant_text or "").strip()
    if not raw:
        return ""
    s_idx = raw.find(HANDOFF_START_MARKER)
    e_idx = raw.find(HANDOFF_END_MARKER)
    if s_idx != -1 and e_idx != -1 and e_idx > s_idx:
        inner = raw[s_idx + len(HANDOFF_START_MARKER) : e_idx].strip()
        if len(inner) >= 60:
            return inner
    if len(raw) >= 120:
        return raw
    return ""


class HandoffManager:
    """Orchestrates standardized & cross-engine session handoffs via the 3722 Swarm Daemon HTTP API."""

    def __init__(
        self,
        daemon_url_getter: Callable[[], str],
        *,
        handoffs_dir: Path | None = None,
        client_factory: Callable[[], httpx.Client] | None = None,
        poll_interval_sec: float = 1.2,
        opencode_db_path: Path | None = None,
        codex_sessions_dir: Path | None = None,
        agy_brain_dir: Path | None = None,
    ) -> None:
        self._daemon_url_getter = daemon_url_getter
        self._handoffs_dir = handoffs_dir
        self._client_factory = client_factory
        self._poll_interval_sec = max(0.05, float(poll_interval_sec))
        self._opencode_db_path = opencode_db_path
        self._codex_sessions_dir = codex_sessions_dir
        self._agy_brain_dir = agy_brain_dir
        self._lock = threading.RLock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._active_by_work: dict[str, str] = {}
        self._batch_jobs: dict[str, dict[str, Any]] = {}

    def _get_handoffs_dir(self) -> Path:
        return self._handoffs_dir if self._handoffs_dir is not None else (DATA_DIR / "handoffs")

    def _make_client(self, timeout: float = 30.0) -> httpx.Client:
        if self._client_factory is not None:
            return self._client_factory()
        return httpx.Client(trust_env=False, timeout=timeout)

    def _base_url(self) -> str:
        return str(self._daemon_url_getter()).rstrip("/")

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            j = self._jobs.get(job_id)
            return dict(j) if j else None

    def list_jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            vals = sorted(self._jobs.values(), key=lambda x: x.get("started_at") or "", reverse=True)
            return [dict(v) for v in vals[: max(1, int(limit))]]

    def get_active_for_work(self, work_id: str) -> dict[str, Any] | None:
        with self._lock:
            jid = self._active_by_work.get(work_id)
            if not jid:
                return None
            j = self._jobs.get(jid)
            return dict(j) if j else None

    def _update_job(self, job_id: str, **fields: Any) -> None:
        with self._lock:
            j = self._jobs.get(job_id)
            if j is not None:
                j.update(fields)

    def _fetch_snapshot_item(self, client: httpx.Client, work_id: str) -> dict[str, Any] | None:
        r = client.get(f"{self._base_url()}/api/snapshot", timeout=15.0)
        r.raise_for_status()
        snap = r.json()
        for it in snap.get("items") or []:
            if isinstance(it, dict) and str(it.get("work_id") or "") == work_id:
                return it
        return None

    def _collect_local_history_messages(
        self,
        client: httpx.Client,
        work_id: str,
        source_engine: str,
        limit: int = 80,
    ) -> list[dict[str, str]]:
        """Collect conversation messages via daemon API first, then read-only local disk fallback."""
        api_msgs: list[dict[str, str]] = []
        try:
            r = client.get(f"{self._base_url()}/api/managed/{work_id}/messages?limit={limit}", timeout=15.0)
            if r.status_code == 200:
                for m in r.json().get("messages") or []:
                    if not isinstance(m, dict):
                        continue
                    role = str(m.get("role") or "").strip().lower()
                    text = str(m.get("text") or "").strip()
                    if role in ("user", "assistant", "error") and text:
                        api_msgs.append({"role": role, "text": text})
        except Exception:
            pass

        if api_msgs:
            return api_msgs

        eng = str(source_engine or "agy").strip().lower()
        if eng not in ("agy", "codex", "opencode"):
            try:
                pr = client.get(
                    f"{self._base_url()}/api/sessions/{work_id}/preview?engine={eng}&limit={limit}",
                    timeout=20.0,
                )
                if pr.status_code == 200:
                    pv_msgs: list[dict[str, str]] = []
                    for m in pr.json().get("messages") or []:
                        if not isinstance(m, dict):
                            continue
                        role = str(m.get("role") or "").strip().lower()
                        text = str(m.get("text") or "").strip()
                        if role in ("user", "assistant", "error") and text:
                            pv_msgs.append({"role": role, "text": text})
                    if pv_msgs:
                        return pv_msgs
            except Exception:
                pass
            return []
        if eng == "opencode":
            return read_opencode_sqlite_messages(work_id, db_path=self._opencode_db_path, limit=limit)
        if eng == "codex":
            return read_codex_jsonl_messages(work_id, sessions_dir=self._codex_sessions_dir, limit=limit)
        return read_agy_transcript_messages(work_id, brain_dir=self._agy_brain_dir, limit=limit)

    def _write_handoff_doc_atomic(self, target_path: Path, content: str) -> None:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = target_path.with_suffix(".tmp")
        tmp.write_text(content.rstrip() + "\n", encoding="utf-8")
        os.replace(tmp, target_path)

    def start_handoff(
        self,
        work_id: str,
        *,
        next_focus: str = "",
        new_title: str = "",
        hibernate_old: bool = True,
        wait_timeout: float = 300.0,
        target_engine: str = "",
        target_model: str = "",
        target_effort: str = "",
        target_ssh_host: str | None = None,
        target_cwd: str = "",
        direct_fallback: bool = False,
    ) -> dict[str, Any]:
        wid = str(work_id or "").strip()
        if not wid:
            raise ValueError("缺少 work_id")

        with self._lock:
            existing_jid = self._active_by_work.get(wid)
            if existing_jid:
                existing = self._jobs.get(existing_jid)
                if existing and existing.get("status") == "running":
                    raise ValueError("该会话正在执行交接中，请稍候")

        with self._make_client(timeout=15.0) as client:
            item = self._fetch_snapshot_item(client, wid)
        if item is None:
            raise KeyError(f"未找到会话 {wid}")

        source_type = str(item.get("source_type") or "agy").strip().lower()
        if source_type == "manual":
            raise ValueError("手动任务卡无需交接，可直接转为 AI 对话")

        resolved_target_engine = normalize_target_engine(target_engine, source_type)

        worker_status = str((item.get("worker") or {}).get("status") or "")
        item_state = str(item.get("state") or "")
        if worker_status == "running" or item_state == "running":
            raise ValueError("该会话当前正在运行中，请等本轮完成后再交接")

        memory_meta = item.get("memory") or {}
        source_ssh_host = str(item.get("ssh_host") or memory_meta.get("ssh_host") or "").strip()
        source_ssh_label = str(item.get("ssh_label") or memory_meta.get("ssh_label") or source_ssh_host).strip()
        if target_ssh_host is None:
            resolved_target_ssh_host = source_ssh_host
        else:
            resolved_target_ssh_host = str(target_ssh_host).strip()

        if resolved_target_ssh_host and not engine_capabilities_for(resolved_target_engine).supports_ssh_remote:
            eng_name = _base_engine_display_name(resolved_target_engine)
            raise ValueError(f"{eng_name} 暂不支持在远程 SSH 主机上运行，请改用 Codex / OpenCode / agy 或切回本机")

        source_cwd = str(item.get("cwd") or "").strip()
        req_cwd = str(target_cwd or "").strip()
        if resolved_target_ssh_host != source_ssh_host:
            if req_cwd:
                resolved_target_cwd = req_cwd
            elif resolved_target_ssh_host:
                default_remote_cwd = ""
                try:
                    from .ssh_hosts import get_ssh_hosts_manager

                    host_cfg = get_ssh_hosts_manager().get_host(resolved_target_ssh_host)
                    if host_cfg is None:
                        raise ValueError(f"未找到远程 SSH 主机配置：{resolved_target_ssh_host}")
                    default_remote_cwd = str(host_cfg.get("default_cwd") or "").strip()
                except ValueError:
                    raise
                except Exception:
                    default_remote_cwd = ""
                resolved_target_cwd = default_remote_cwd
            else:
                # Remote -> Local without explicit local dir: NEVER inherit remote POSIX path
                resolved_target_cwd = str(Path.home())
        else:
            resolved_target_cwd = req_cwd or source_cwd
            if resolved_target_ssh_host:
                try:
                    from .ssh_hosts import get_ssh_hosts_manager

                    if get_ssh_hosts_manager().get_host(resolved_target_ssh_host) is None:
                        raise ValueError(f"未找到远程 SSH 主机配置：{resolved_target_ssh_host}")
                except ValueError:
                    raise
                except Exception:
                    pass

        worker_meta = item.get("worker") or {}
        resolved_model, _ = resolve_handoff_model_and_mode(
            source_engine=source_type,
            target_engine=resolved_target_engine,
            source_model=item.get("model") or worker_meta.get("model"),
            source_mode=item.get("mode") or worker_meta.get("mode"),
            target_model=target_model,
        )

        handoffs_dir = self._get_handoffs_dir()
        handoffs_dir.mkdir(parents=True, exist_ok=True)
        ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
        target_path = (handoffs_dir / f"handoff_{_safe_slug(wid[:12])}_{ts_tag}.md").resolve()

        will_skip_llm = bool(direct_fallback) or worker_status == "error" or item_state == "error"
        job_id = f"ho_{uuid.uuid4().hex[:10]}"
        old_title = str(item.get("title") or wid[:8])
        default_successor_title = clean_successor_title(
            old_title,
            strip_ssh_label=source_ssh_label if resolved_target_ssh_host != source_ssh_host else "",
        )
        job: dict[str, Any] = {
            "job_id": job_id,
            "status": "running",
            "phase": "extracting_history" if will_skip_llm else "writing_doc",
            "phase_label": (
                "正在从本地历史提取上下文生成交接文档…"
                if will_skip_llm
                else "正在请旧会话整理交接文档…"
            ),
            "old_work_id": wid,
            "old_title": old_title,
            "new_work_id": "",
            "new_title": new_title.strip() or default_successor_title,
            "source_engine": source_type,
            "target_engine": resolved_target_engine,
            "source_ssh_host": source_ssh_host,
            "target_ssh_host": resolved_target_ssh_host,
            "target_cwd": resolved_target_cwd,
            "target_model": resolved_model or "",
            "target_effort": str(target_effort or "").strip(),
            "direct_fallback": bool(direct_fallback),
            "fallback_used": False,
            "fallback_reason": "",
            "handoff_path": str(target_path),
            "next_focus": next_focus.strip(),
            "hibernate_old": bool(hibernate_old),
            "error": "",
            "started_at": _utc_now_iso(),
            "finished_at": "",
        }
        with self._lock:
            self._jobs[job_id] = job
            self._active_by_work[wid] = job_id
            # Prune old completed jobs beyond 50
            if len(self._jobs) > 50:
                ordered = sorted(self._jobs.values(), key=lambda x: x.get("started_at") or "")
                for old_j in ordered[:-50]:
                    if old_j.get("status") != "running":
                        self._jobs.pop(old_j["job_id"], None)

        threading.Thread(
            target=self._run_handoff_job,
            args=(
                job_id,
                item,
                target_path,
                next_focus.strip(),
                new_title.strip(),
                bool(hibernate_old),
                float(wait_timeout),
                resolved_target_engine,
                str(target_model or "").strip(),
                str(target_effort or "").strip(),
                resolved_target_ssh_host,
                resolved_target_cwd,
                bool(direct_fallback),
            ),
            name=f"handoff-{job_id}",
            daemon=True,
        ).start()
        return dict(job)

    def _run_handoff_job(
        self,
        job_id: str,
        initial_item: dict[str, Any],
        target_path: Path,
        next_focus: str,
        requested_title: str,
        hibernate_old: bool,
        wait_timeout: float,
        target_engine: str,
        requested_target_model: str,
        requested_target_effort: str,
        target_ssh_host: str,
        target_cwd: str,
        direct_fallback: bool,
    ) -> None:
        wid = str(initial_item.get("work_id") or "")
        old_title = str(initial_item.get("title") or wid[:8])
        source_project = str(initial_item.get("project") or "")
        source_cwd = str(initial_item.get("cwd") or "").strip()
        source_engine = str(initial_item.get("source_type") or "agy").strip().lower()
        is_cross_engine = target_engine != source_engine
        worker_meta = initial_item.get("worker") or {}
        memory_meta = initial_item.get("memory") or {}
        model, mode = resolve_handoff_model_and_mode(
            source_engine=source_engine,
            target_engine=target_engine,
            source_model=initial_item.get("model") or worker_meta.get("model"),
            source_mode=initial_item.get("mode") or worker_meta.get("mode"),
            target_model=requested_target_model,
        )
        auto_approve = bool(memory_meta.get("auto_approve", True))
        priority = str(memory_meta.get("priority") or "normal")
        auto_queue_ideas = bool(memory_meta.get("auto_queue_ideas", False))
        old_ideas = list(memory_meta.get("ideas") or [])
        source_ssh_host = str(initial_item.get("ssh_host") or memory_meta.get("ssh_host") or "").strip()
        source_ssh_label = str(initial_item.get("ssh_label") or memory_meta.get("ssh_label") or source_ssh_host).strip()
        resolved_target_ssh_host = str(target_ssh_host or "").strip()
        resolved_target_cwd = str(target_cwd or "").strip() or ("" if resolved_target_ssh_host != source_ssh_host else source_cwd)
        is_cross_host = resolved_target_ssh_host != source_ssh_host
        if resolved_target_cwd and resolved_target_cwd != source_cwd:
            cleaned_tail = resolved_target_cwd.rstrip("/\\")
            project = cleaned_tail.replace("\\", "/").rsplit("/", 1)[-1] or source_project
        else:
            project = source_project

        source_label = engine_display_name(source_engine)
        target_label = engine_display_name(target_engine)
        env_shift_label = f"{source_ssh_label or '本机'}→{resolved_target_ssh_host or '本机'}" if is_cross_host else ""

        try:
            with self._make_client(timeout=45.0) as client:
                file_ok = False
                used_inline_fallback = False
                fallback_used = False
                fallback_reason = ""
                handoff_text = ""
                latest_item = initial_item

                init_worker_status = str(worker_meta.get("status") or "")
                init_state = str(initial_item.get("state") or "")
                skip_reason = ""
                if direct_fallback:
                    skip_reason = "direct_fallback"
                elif init_worker_status == "error" or init_state == "error":
                    skip_reason = "source_error_state"

                if not skip_reason:
                    # Baseline message count & last assistant msg id
                    base_msg_count = int(initial_item.get("message_count") or 0)
                    base_last_asst_id = ""
                    try:
                        mr = client.get(f"{self._base_url()}/api/managed/{wid}/messages?limit=4", timeout=15.0)
                        if mr.status_code == 200:
                            mdata = mr.json()
                            base_msg_count = max(base_msg_count, int(mdata.get("total") or 0))
                            for m in reversed(mdata.get("messages") or []):
                                if m.get("role") == "assistant":
                                    base_last_asst_id = str(m.get("id") or "")
                                    break
                    except Exception:
                        pass

                    # Phase 1: Ask the old session itself to write the high-fidelity handoff document
                    doc_prompt = build_handoff_doc_prompt(
                        target_path,
                        title=old_title,
                        project=source_project,
                        next_focus=next_focus,
                        source_engine=source_engine,
                        target_engine=target_engine,
                        inline_only=bool(source_ssh_host),
                    )
                    send_ok = False
                    try:
                        sr = client.post(
                            f"{self._base_url()}/api/managed/{wid}/send",
                            json={"prompt": doc_prompt, "images": [], "origin": "handoff"},
                            timeout=30.0,
                        )
                        if sr.status_code < 400:
                            send_ok = True
                        else:
                            skip_reason = "send_failed"
                    except Exception:
                        skip_reason = "send_failed"

                    if send_ok:
                        deadline = time.time() + max(0.5, wait_timeout)
                        saw_running = False
                        poll_ok = False
                        while time.time() < deadline:
                            time.sleep(self._poll_interval_sec)
                            cur = self._fetch_snapshot_item(client, wid)
                            if cur is None:
                                raise RuntimeError("旧会话在交接期间被移出列表")
                            latest_item = cur
                            st = str((cur.get("worker") or {}).get("status") or cur.get("state") or "")
                            cur_count = int(cur.get("message_count") or 0)
                            if st == "running":
                                saw_running = True
                                continue
                            if st == "error":
                                skip_reason = "poll_error"
                                break
                            if saw_running or cur_count >= base_msg_count + 2 or target_path.is_file():
                                poll_ok = True
                                break
                        else:
                            skip_reason = "timeout"

                        if poll_ok:
                            if target_path.is_file():
                                try:
                                    content = target_path.read_text(encoding="utf-8", errors="replace").strip()
                                    if len(content) >= 80:
                                        file_ok = True
                                        handoff_text = content
                                except Exception:
                                    file_ok = False

                            if not file_ok:
                                latest_asst_text = ""
                                try:
                                    mr2 = client.get(f"{self._base_url()}/api/managed/{wid}/messages?limit=6", timeout=15.0)
                                    if mr2.status_code == 200:
                                        for m in reversed(mr2.json().get("messages") or []):
                                            if m.get("role") == "assistant" and str(m.get("id") or "") != base_last_asst_id:
                                                latest_asst_text = str(m.get("text") or "")
                                                break
                                except Exception:
                                    pass
                                extracted = extract_handoff_fallback_text(latest_asst_text)
                                if extracted:
                                    self._write_handoff_doc_atomic(target_path, extracted)
                                    file_ok = True
                                    used_inline_fallback = True
                                    handoff_text = extracted

                            if not file_ok:
                                skip_reason = "empty_handoff_doc"

                # Local history extraction fallback whenever old session couldn't produce the handoff doc
                if not file_ok:
                    fallback_used = True
                    fallback_reason = skip_reason or "direct_fallback"
                    self._update_job(
                        job_id,
                        phase="extracting_history",
                        phase_label="旧会话无法自总结，正在从本地历史提取上下文兜底…",
                        fallback_used=True,
                        fallback_reason=fallback_reason,
                    )
                    history_msgs = self._collect_local_history_messages(client, wid, source_engine, limit=80)
                    handoff_text = build_local_fallback_handoff_doc(
                        item=latest_item,
                        messages=history_msgs,
                        source_engine=source_engine,
                        target_engine=target_engine,
                        next_focus=next_focus,
                        fallback_reason=fallback_reason,
                    )
                    self._write_handoff_doc_atomic(target_path, handoff_text)
                    file_ok = True

                # Phase 2: Create successor session with target_engine, target_ssh_host & safe model/mode mapping
                successor_title = requested_title or clean_successor_title(
                    old_title,
                    strip_ssh_label=source_ssh_label if is_cross_host else "",
                )
                if is_cross_host:
                    creating_label = f"交接文档已落盘，正在跨环境（{env_shift_label}）创建新会话「{successor_title}」…"
                elif is_cross_engine:
                    creating_label = f"交接文档已落盘，正在切换至 {target_label} 创建新会话「{successor_title}」…"
                else:
                    creating_label = f"交接文档已落盘，正在创建新会话「{successor_title}」…"
                self._update_job(
                    job_id,
                    phase="creating_new",
                    phase_label=creating_label,
                    fallback_used=fallback_used,
                    fallback_reason=fallback_reason,
                )
                need_inline_doc = bool(resolved_target_ssh_host) or used_inline_fallback or (
                    target_engine == "codex" and not _is_path_within(target_path, resolved_target_cwd)
                )
                starter_prompt = build_successor_prompt(
                    target_path,
                    old_title=old_title,
                    next_focus=next_focus,
                    inline_content=handoff_text if need_inline_doc else "",
                    source_engine=source_engine,
                    target_engine=target_engine,
                    source_ssh_host=source_ssh_host,
                    target_ssh_host=resolved_target_ssh_host,
                    source_cwd=source_cwd,
                    target_cwd=resolved_target_cwd,
                    fallback_used=fallback_used,
                )
                resolved_effort = requested_target_effort
                if not resolved_effort and target_engine == source_engine:
                    resolved_effort = str(
                        initial_item.get("reasoning_effort")
                        or worker_meta.get("reasoning_effort")
                        or memory_meta.get("reasoning_effort")
                        or ""
                    ).strip()
                if target_engine == "agy":
                    try:
                        snap_r = client.get(f"{self._base_url()}/api/snapshot", timeout=10.0)
                        if snap_r.status_code == 200:
                            snap_d = snap_r.json()
                            model, resolved_effort = normalize_agy_target_model_and_effort(
                                model,
                                resolved_effort,
                                snap_d.get("available_models"),
                                snap_d.get("available_efforts"),
                            )
                    except Exception:
                        pass
                new_payload: dict[str, Any] = {
                    "engine": target_engine,
                    "ssh_host": resolved_target_ssh_host,
                    "cwd": resolved_target_cwd,
                    "title": successor_title,
                    "project": project,
                    "model": model,
                    "mode": mode,
                    "prompt": starter_prompt,
                    "auto_approve": auto_approve,
                    "origin": "handoff",
                }
                if resolved_effort:
                    new_payload["reasoning_effort"] = resolved_effort
                nr = client.post(
                    f"{self._base_url()}/api/managed/new",
                    json=new_payload,
                    timeout=60.0,
                )
                if nr.status_code >= 400:
                    raise RuntimeError(f"创建新会话失败 ({nr.status_code}): {nr.text[:200]}")
                new_rec = nr.json()
                new_work_id = str(new_rec.get("work_id") or "")
                if not new_work_id:
                    raise RuntimeError("创建新会话未返回 work_id")

                # Phase 3: Migrate memory metadata & unconsumed drafts/ideas to successor
                self._update_job(
                    job_id,
                    new_work_id=new_work_id,
                    new_title=successor_title,
                    phase="migrating_memory",
                    phase_label="正在迁移备忘与未发草稿…",
                )
                try:
                    fb_tag = " · 本地历史兜底" if fallback_used else ""
                    env_tag = f" · {env_shift_label}" if is_cross_host else ""
                    if is_cross_engine:
                        recap_line = (
                            f"已接棒（{source_label}→{target_label}{env_tag}）：{next_focus[:30]}"
                            if next_focus
                            else f"已接棒（{source_label}→{target_label}{env_tag}）自「{clean_successor_title(old_title)}」"
                        )
                        new_status_note = (
                            f"🔀 跨引擎接棒：{source_label} → {target_label}{env_tag} · "
                            f"来源「{old_title}」({wid[:8]}){fb_tag} · 交接文档：{target_path}"
                        )
                    elif is_cross_host:
                        recap_line = (
                            f"已跨环境接棒（{env_shift_label}）：{next_focus[:30]}"
                            if next_focus
                            else f"已跨环境接棒（{env_shift_label}）自「{clean_successor_title(old_title)}」"
                        )
                        new_status_note = (
                            f"🌐 跨环境接棒：{env_shift_label} · "
                            f"来源「{old_title}」({wid[:8]}){fb_tag} · 交接文档：{target_path}"
                        )
                    else:
                        recap_line = (
                            f"已接棒：{next_focus[:44]}"
                            if next_focus
                            else f"已接棒自「{clean_successor_title(old_title)}」，交接文档已就绪"
                        )
                        new_status_note = f"🔁 接棒自「{old_title}」({wid[:8]}){fb_tag} · 交接文档：{target_path}"
                    client.patch(
                        f"{self._base_url()}/api/managed/{new_work_id}/memory",
                        json={
                            "priority": priority,
                            "auto_queue_ideas": auto_queue_ideas,
                            "recap_one_line": recap_line,
                            "last_distilled_at": _utc_now_iso(),
                            "current_status_note": new_status_note,
                        },
                        timeout=15.0,
                    )
                except Exception:
                    pass

                for idea in old_ideas:
                    if not isinstance(idea, dict):
                        continue
                    if str(idea.get("status") or "") == "sent":
                        continue
                    txt = str(idea.get("text") or "").strip()
                    imgs = idea.get("images") or []
                    if not txt and not imgs:
                        continue
                    try:
                        # Carry queued/draft items over as 'draft' so they never auto-fire mid-bootstrap
                        client.post(
                            f"{self._base_url()}/api/managed/{new_work_id}/ideas",
                            json={"text": txt, "status": "draft", "images": imgs},
                            timeout=15.0,
                        )
                    except Exception:
                        pass

                # Phase 4: Mark & hibernate old session cleanly
                self._update_job(
                    job_id,
                    phase="archiving_old",
                    phase_label="正在归档并休眠旧会话…",
                )
                try:
                    fb_tag = " · 本地历史兜底" if fallback_used else ""
                    if is_cross_engine:
                        old_status_note = (
                            f"🔀 已跨引擎交接：{source_label} → {target_label} · "
                            f"新会话「{successor_title}」({new_work_id[:8]}){fb_tag} · 文档：{target_path}"
                        )
                    else:
                        old_status_note = (
                            f"🔁 已交接至新会话「{successor_title}」({new_work_id[:8]}){fb_tag} · 文档：{target_path}"
                        )
                    client.patch(
                        f"{self._base_url()}/api/managed/{wid}/memory",
                        json={
                            "title": make_archived_title(old_title),
                            "current_status_note": old_status_note,
                        },
                        timeout=15.0,
                    )
                except Exception:
                    pass
                if hibernate_old:
                    try:
                        client.post(f"{self._base_url()}/api/managed/{wid}/hibernate", timeout=20.0)
                    except Exception:
                        pass

                done_label = (
                    f"已跨环境（{env_shift_label}）交接至新会话「{successor_title}」"
                    if is_cross_host
                    else (
                        f"已从 {source_label} 切换至 {target_label} 接棒：「{successor_title}」"
                        if is_cross_engine
                        else f"交接完成，已开启新会话「{successor_title}」"
                    )
                )
                self._update_job(
                    job_id,
                    status="done",
                    phase="done",
                    phase_label=done_label,
                    new_work_id=new_work_id,
                    new_title=successor_title,
                    source_engine=source_engine,
                    target_engine=target_engine,
                    target_model=model or "",
                    fallback_used=fallback_used,
                    fallback_reason=fallback_reason,
                    finished_at=_utc_now_iso(),
                )
        except Exception as exc:
            self._update_job(
                job_id,
                status="error",
                phase="error",
                phase_label="交接失败",
                error=str(exc),
                finished_at=_utc_now_iso(),
            )
        finally:
            with self._lock:
                if self._active_by_work.get(wid) == job_id:
                    self._active_by_work.pop(wid, None)

    def get_batch_job(self, batch_id: str) -> dict[str, Any] | None:
        with self._lock:
            bj = self._batch_jobs.get(batch_id)
            if bj is None:
                return None
            return json.loads(json.dumps(bj, ensure_ascii=False))

    def list_batch_jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            vals = sorted(self._batch_jobs.values(), key=lambda x: x.get("started_at") or "", reverse=True)
            return [json.loads(json.dumps(v, ensure_ascii=False)) for v in vals[: max(1, int(limit))]]

    def _prune_batch_jobs_locked(self) -> None:
        if len(self._batch_jobs) <= 30:
            return
        ordered = sorted(self._batch_jobs.values(), key=lambda x: x.get("started_at") or "")
        for old_b in ordered[:-30]:
            if old_b.get("status") != "running":
                self._batch_jobs.pop(old_b["batch_id"], None)

    def _fetch_all_snapshot_items(self) -> list[dict[str, Any]]:
        with self._make_client(timeout=15.0) as client:
            r = client.get(f"{self._base_url()}/api/snapshot", timeout=15.0)
            if r.status_code != 200:
                raise RuntimeError(f"读取快照失败：HTTP {r.status_code}")
            data = r.json()
        raw_items = [it for it in (data.get("items") or []) if isinstance(it, dict)]
        attach_session_sizes(
            raw_items,
            agy_brain_dir=self._agy_brain_dir,
            codex_sessions_dir=self._codex_sessions_dir,
            use_cache=False,
        )
        return raw_items

    def scan_bloated(
        self,
        *,
        min_mb: float = HANDOFF_SUGGEST_MIN_MB,
        min_media_mb: float = HANDOFF_SUGGEST_MIN_MEDIA_MB,
        min_messages: int = HANDOFF_SUGGEST_MIN_MESSAGES,
        compact_min_tokens: int = COMPACT_SUGGEST_MIN_TOKENS,
        include_hibernated: bool = False,
    ) -> dict[str, Any]:
        items = self._fetch_all_snapshot_items()
        return classify_bloated_sessions(
            items,
            min_mb=min_mb,
            min_media_mb=min_media_mb,
            min_messages=min_messages,
            compact_min_tokens=compact_min_tokens,
            include_hibernated=include_hibernated,
            agy_brain_dir=self._agy_brain_dir,
            codex_sessions_dir=self._codex_sessions_dir,
        )

    def start_batch_handoff(
        self,
        *,
        work_ids: list[str] | None = None,
        min_mb: float = HANDOFF_SUGGEST_MIN_MB,
        min_media_mb: float = HANDOFF_SUGGEST_MIN_MEDIA_MB,
        min_messages: int = HANDOFF_SUGGEST_MIN_MESSAGES,
        next_focus: str = "",
        hibernate_old: bool = True,
        include_hibernated: bool = False,
        direct_fallback: bool = False,
        wait_timeout: float = 300.0,
    ) -> dict[str, Any]:
        """Queue oversized/ultra-long/media-bloated sessions for serial standardized Handoff (1 at a time)."""
        all_items = self._fetch_all_snapshot_items()
        by_id = {str(it.get("work_id") or ""): it for it in all_items if it.get("work_id")}

        targets: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []

        if work_ids:
            seen: set[str] = set()
            for raw_id in work_ids:
                wid = str(raw_id or "").strip()
                if not wid or wid in seen:
                    continue
                seen.add(wid)
                it = by_id.get(wid)
                if it is None:
                    skipped.append({"work_id": wid, "title": wid[:8], "reason": "未找到会话"})
                    continue
                targets.append(it)
        else:
            scan = classify_bloated_sessions(
                all_items,
                min_mb=min_mb,
                min_media_mb=min_media_mb,
                min_messages=min_messages,
                include_hibernated=include_hibernated,
                agy_brain_dir=self._agy_brain_dir,
                codex_sessions_dir=self._codex_sessions_dir,
            )
            for cand in scan["handoff_candidates"]:
                it = by_id.get(cand["work_id"])
                if it is not None:
                    targets.append(it)

        queued: list[dict[str, Any]] = []
        for it in targets:
            wid = str(it.get("work_id") or "")
            title = str(it.get("title") or wid[:8])
            src = str(it.get("source_type") or "agy").strip().lower()
            size_mb = float(it.get("session_size_mb") or 0.0)
            media_mb = float(it.get("media_size_mb") or 0.0)
            if src == "manual":
                skipped.append({"work_id": wid, "title": title, "size_mb": size_mb, "media_mb": media_mb, "reason": "手动任务卡无需交接"})
                continue
            if _is_item_running(it):
                skipped.append({"work_id": wid, "title": title, "size_mb": size_mb, "media_mb": media_mb, "reason": "会话正在运行中，已跳过"})
                continue
            with self._lock:
                existing_jid = self._active_by_work.get(wid)
                if existing_jid and (self._jobs.get(existing_jid) or {}).get("status") == "running":
                    skipped.append({"work_id": wid, "title": title, "size_mb": size_mb, "media_mb": media_mb, "reason": "该会话已有交接任务运行中"})
                    continue
            queued.append(
                {
                    "work_id": wid,
                    "title": title,
                    "source_type": src,
                    "old_size_mb": size_mb,
                    "old_media_mb": media_mb,
                    "message_count": int(it.get("message_count") or 0),
                    "status": "pending",
                    "job_id": "",
                    "new_work_id": "",
                    "new_title": "",
                    "error": "",
                }
            )

        batch_id = f"hb_{uuid.uuid4().hex[:10]}"
        batch: dict[str, Any] = {
            "batch_id": batch_id,
            "kind": "handoff_batch",
            "status": "done" if not queued else "running",
            "total": len(queued),
            "done_count": 0,
            "error_count": 0,
            "skipped": skipped,
            "items": queued,
            "started_at": _utc_now_iso(),
            "finished_at": _utc_now_iso() if not queued else "",
        }
        with self._lock:
            self._batch_jobs[batch_id] = batch
            self._prune_batch_jobs_locked()

        if queued:
            threading.Thread(
                target=self._run_batch_handoff,
                args=(
                    batch_id,
                    next_focus.strip(),
                    bool(hibernate_old),
                    bool(direct_fallback),
                    float(wait_timeout),
                ),
                name=f"handoff-batch-{batch_id}",
                daemon=True,
            ).start()

        return self.get_batch_job(batch_id) or batch

    def _run_batch_handoff(
        self,
        batch_id: str,
        next_focus: str,
        hibernate_old: bool,
        direct_fallback: bool,
        wait_timeout: float,
    ) -> None:
        try:
            with self._lock:
                batch = self._batch_jobs.get(batch_id)
                if batch is None:
                    return
                total = len(batch["items"])

            for idx in range(total):
                with self._lock:
                    batch = self._batch_jobs.get(batch_id)
                    if batch is None:
                        return
                    entry = batch["items"][idx]
                    wid = entry["work_id"]
                    entry["status"] = "running"

                try:
                    job = self.start_handoff(
                        wid,
                        next_focus=next_focus,
                        hibernate_old=hibernate_old,
                        wait_timeout=wait_timeout,
                        direct_fallback=direct_fallback,
                    )
                    jid = job["job_id"]
                    with self._lock:
                        batch["items"][idx]["job_id"] = jid

                    deadline = time.time() + max(15.0, wait_timeout + 30.0)
                    final_job = job
                    while time.time() < deadline:
                        cur_j = self.get_job(jid)
                        if cur_j is not None:
                            final_job = cur_j
                            if cur_j.get("status") in ("done", "error"):
                                break
                        time.sleep(self._poll_interval_sec)

                    with self._lock:
                        if final_job.get("status") == "done":
                            batch["items"][idx]["status"] = "done"
                            batch["items"][idx]["new_work_id"] = str(final_job.get("new_work_id") or "")
                            batch["items"][idx]["new_title"] = str(final_job.get("new_title") or "")
                            batch["done_count"] += 1
                        else:
                            batch["items"][idx]["status"] = "error"
                            batch["items"][idx]["error"] = str(final_job.get("error") or "交接超时或失败")
                            batch["error_count"] += 1
                except Exception as exc:
                    with self._lock:
                        batch["items"][idx]["status"] = "error"
                        batch["items"][idx]["error"] = str(exc)
                        batch["error_count"] += 1
        finally:
            with self._lock:
                batch = self._batch_jobs.get(batch_id)
                if batch is not None:
                    batch["status"] = "done"
                    batch["finished_at"] = _utc_now_iso()

    def start_batch_compact(
        self,
        *,
        work_ids: list[str] | None = None,
        min_tokens: int = COMPACT_SUGGEST_MIN_TOKENS,
        max_mb: float = HANDOFF_SUGGEST_MIN_MB,
        max_media_mb: float = HANDOFF_SUGGEST_MIN_MEDIA_MB,
        wait_timeout: float = 120.0,
    ) -> dict[str, Any]:
        """Queue high-token agy sessions (< max_mb .db and < max_media_mb media cache) for serial `/compact`."""
        all_items = self._fetch_all_snapshot_items()
        by_id = {str(it.get("work_id") or ""): it for it in all_items if it.get("work_id")}

        targets: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []

        if work_ids:
            seen: set[str] = set()
            for raw_id in work_ids:
                wid = str(raw_id or "").strip()
                if not wid or wid in seen:
                    continue
                seen.add(wid)
                it = by_id.get(wid)
                if it is None:
                    skipped.append({"work_id": wid, "title": wid[:8], "reason": "未找到会话"})
                    continue
                targets.append(it)
        else:
            scan = classify_bloated_sessions(
                all_items,
                min_mb=max_mb,
                min_media_mb=max_media_mb,
                compact_min_tokens=min_tokens,
                include_hibernated=False,
                agy_brain_dir=self._agy_brain_dir,
                codex_sessions_dir=self._codex_sessions_dir,
            )
            for cand in scan["compact_candidates"]:
                it = by_id.get(cand["work_id"])
                if it is not None:
                    targets.append(it)

        queued: list[dict[str, Any]] = []
        for it in targets:
            wid = str(it.get("work_id") or "")
            title = str(it.get("title") or wid[:8])
            src = str(it.get("source_type") or "agy").strip().lower()
            worker = it.get("worker") if isinstance(it.get("worker"), dict) else {}
            used_tokens = int(worker.get("used_tokens") or 0)
            if src != "agy":
                skipped.append({"work_id": wid, "title": title, "reason": f"引擎 {src} 暂不支持批量 /compact，建议走 handoff"})
                continue
            if _is_item_hibernated(it):
                skipped.append({"work_id": wid, "title": title, "reason": "会话已休眠，已跳过"})
                continue
            if _is_item_running(it):
                skipped.append({"work_id": wid, "title": title, "reason": "会话正在运行中，已跳过"})
                continue
            queued.append(
                {
                    "work_id": wid,
                    "title": title,
                    "before_tokens": used_tokens,
                    "after_tokens": used_tokens,
                    "size_mb": float(it.get("session_size_mb") or 0.0),
                    "status": "pending",
                    "error": "",
                }
            )

        batch_id = f"cb_{uuid.uuid4().hex[:10]}"
        batch: dict[str, Any] = {
            "batch_id": batch_id,
            "kind": "compact_batch",
            "status": "done" if not queued else "running",
            "total": len(queued),
            "done_count": 0,
            "error_count": 0,
            "skipped": skipped,
            "items": queued,
            "started_at": _utc_now_iso(),
            "finished_at": _utc_now_iso() if not queued else "",
        }
        with self._lock:
            self._batch_jobs[batch_id] = batch
            self._prune_batch_jobs_locked()

        if queued:
            threading.Thread(
                target=self._run_batch_compact,
                args=(batch_id, float(wait_timeout)),
                name=f"compact-batch-{batch_id}",
                daemon=True,
            ).start()

        return self.get_batch_job(batch_id) or batch

    def _run_batch_compact(self, batch_id: str, wait_timeout: float) -> None:
        try:
            with self._lock:
                batch = self._batch_jobs.get(batch_id)
                if batch is None:
                    return
                total = len(batch["items"])

            with self._make_client(timeout=30.0) as client:
                for idx in range(total):
                    with self._lock:
                        batch = self._batch_jobs.get(batch_id)
                        if batch is None:
                            return
                        entry = batch["items"][idx]
                        wid = entry["work_id"]
                        entry["status"] = "running"

                    try:
                        before_item = self._fetch_snapshot_item(client, wid)
                        base_msg_count = int((before_item or {}).get("message_count") or 0)
                        sr = client.post(
                            f"{self._base_url()}/api/managed/{wid}/send",
                            json={"prompt": "/compact", "images": [], "origin": "system"},
                            timeout=30.0,
                        )
                        if sr.status_code >= 400:
                            raise RuntimeError(f"发送 /compact 失败：HTTP {sr.status_code}")

                        deadline = time.time() + max(5.0, wait_timeout)
                        saw_running = False
                        after_tokens = entry["before_tokens"]
                        ok_done = False
                        while time.time() < deadline:
                            time.sleep(self._poll_interval_sec)
                            cur = self._fetch_snapshot_item(client, wid)
                            if cur is None:
                                break
                            w = cur.get("worker") if isinstance(cur.get("worker"), dict) else {}
                            st = str(w.get("status") or cur.get("state") or "")
                            cur_tok = int(w.get("used_tokens") or 0)
                            if cur_tok > 0:
                                after_tokens = cur_tok
                            if st == "running":
                                saw_running = True
                                continue
                            if st == "error":
                                raise RuntimeError(str(w.get("last_error") or "压缩期间会话报错"))
                            cur_mc = int(cur.get("message_count") or 0)
                            if saw_running or cur_mc > base_msg_count or (entry["before_tokens"] > 0 and cur_tok > 0 and cur_tok < entry["before_tokens"]):
                                ok_done = True
                                break

                        with self._lock:
                            batch["items"][idx]["after_tokens"] = after_tokens
                            if ok_done:
                                batch["items"][idx]["status"] = "done"
                                batch["done_count"] += 1
                            else:
                                batch["items"][idx]["status"] = "error"
                                batch["items"][idx]["error"] = "等待 /compact 完成超时"
                                batch["error_count"] += 1
                    except Exception as exc:
                        with self._lock:
                            batch["items"][idx]["status"] = "error"
                            batch["items"][idx]["error"] = str(exc)
                            batch["error_count"] += 1
        finally:
            with self._lock:
                batch = self._batch_jobs.get(batch_id)
                if batch is not None:
                    batch["status"] = "done"
                    batch["finished_at"] = _utc_now_iso()
