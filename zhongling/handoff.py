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

from .config import AGY_BRAIN_DIR, DATA_DIR
from .lang import is_english

HANDOFF_START_MARKER = "---HANDOFF_START---"
HANDOFF_END_MARKER = "---HANDOFF_END---"
ARCHIVE_SUFFIX_RE = re.compile(r"\s*[（(]旧[·・]交接[^）)]*[）)]\s*$")
MAX_INLINE_HANDOFF_CHARS = 24000
MAX_FALLBACK_HANDOFF_CHARS = 18000
MAX_FALLBACK_TURNS = 24
MAX_FALLBACK_MSG_CHARS = 1200

VALID_HANDOFF_ENGINES: tuple[str, ...] = ("agy", "codex", "opencode", "kiro")
_ENGINE_DISPLAY_NAMES: dict[str, str] = {
    "agy": "agy",
    "codex": "Codex",
    "opencode": "OpenCode",
    "kiro": "Kiro",
}
_CODEX_SYSTEM_PREFIXES: tuple[str, ...] = (
    "<environment_context>",
    "<permissions",
    "<skills_instructions>",
    "<INSTRUCTIONS>",
    "# AGENTS.md",
)


def engine_display_name(engine: str) -> str:
    norm = str(engine or "").strip().lower()
    return _ENGINE_DISPLAY_NAMES.get(norm, norm or "agy")


def normalize_target_engine(target_engine: str, source_engine: str) -> str:
    src = str(source_engine or "agy").strip().lower()
    raw = str(target_engine or "").strip().lower()
    if not raw:
        return src
    if raw not in VALID_HANDOFF_ENGINES:
        raise ValueError(f"不支持的目标引擎：{target_engine}（仅支持 agy / codex / opencode / kiro）")
    return raw


def _default_mode_for_engine(engine: str) -> str:
    if engine == "opencode":
        return "build"
    if engine == "kiro":
        return "vibe"
    return "auto"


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


def clean_successor_title(old_title: str) -> str:
    base = ARCHIVE_SUFFIX_RE.sub("", str(old_title or "").strip()).strip()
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
        return (
            f"[Swarmunity Standard Session Handoff]\n"
            f"{cross_hint}"
            f"Do **NOT** edit any project code or run heavy builds/tests right now. Focus solely on writing a high-density, strictly factual Markdown handoff document:\n\n"
            f"### Output Method (prefer writing to file)\n"
            f"1. **Preferred**: Write the complete Markdown handoff document directly to: `{target_path}`\n"
            f"2. **Fallback**: If directory/sandbox permissions prevent writing to that path, include the full document in your final reply wrapped between `{HANDOFF_START_MARKER}` and `{HANDOFF_END_MARKER}`.\n\n"
            f"### Required 5 Sections (concise, factual, NEVER include plaintext passwords or API keys)\n"
            f"1. **Collaboration Rules & Constraints**: style/persona expectations, verification iron rules, safety boundaries, and off-limits paths/resources.\n"
            f"2. **Environment, Paths & Existing Assets**: local/remote working directories, shell/command caveats, cached artifacts and outputs ready to reuse.\n"
            f"3. **Current Progress & Code Baseline**: completed modules & key file paths, git branch & uncommitted changes, passing test baseline.\n"
            f"4. **Open Issues, Pain Points & Exact Metrics**: measured numbers, repro conditions, and ruled-out dead ends.\n"
            f"5. **Immediate Next Steps**: clear prioritized TODOs and exact entry points.{focus_block}\n\n"
            f"Once written, reply briefly with \"Handoff document ready\"."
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
    return (
        f"[Swarmunity 标准会话交接（Handoff）]\n"
        f"{cross_hint}"
        f"请你现在**不要修改任何业务代码、不要跑耗时构建/测试**，只专注写一份高密度、纯事实的交接文档（Markdown）：\n\n"
        f"### 输出方式（二选一，优先写文件）\n"
        f"1. **优先**：用写文件工具将完整 Markdown 交接文档直接保存到：`{target_path}`\n"
        f"2. **兜底**：如果因目录/沙箱权限无法写入上述路径，请把完整交接文档全文直接放在最终回复里，并用 `{HANDOFF_START_MARKER}` 和 `{HANDOFF_END_MARKER}` 包裹。\n\n"
        f"### 必须包含的 5 个标准章节（简洁准确、无废话、严禁写入明文密码/API Key）\n"
        f"1. **协作定位与铁律**：人设/回复风格要求、验收与自检铁律、安全红线与严禁触碰的资源/路径。\n"
        f"2. **环境、路径与现有资产**：本机/远端工作目录、环境与命令避坑、已算好/已落盘可直接复用的缓存与产物路径。\n"
        f"3. **当前进展与代码基线**：已完成的核心模块与关键文件路径、Git 分支与未提交改动概况、当前测试通过基线。\n"
        f"4. **当前痛点、未决问题与精确数据**：保留关键实测数值、复现条件、以及已经排除的死胡同（防止新会话重踩坑）。\n"
        f"5. **下一步直接行动**：清晰的优先待办与具体落手点。{focus_block}\n\n"
        f"写完后简短回复「交接文档已写好」即可。"
    )


def build_successor_prompt(
    handoff_path: Path,
    *,
    old_title: str,
    next_focus: str = "",
    inline_content: str = "",
    source_engine: str = "",
    target_engine: str = "",
    fallback_used: bool = False,
) -> str:
    src_norm = str(source_engine or "").strip().lower()
    tgt_norm = str(target_engine or "").strip().lower()
    is_cross = bool(src_norm and tgt_norm and src_norm != tgt_norm)
    if is_english():
        if is_cross:
            intro_line = (
                f"This is a successor session handed off across engines from {engine_display_name(src_norm)} session \"{old_title}\" to {engine_display_name(tgt_norm)}.\n"
            )
        else:
            intro_line = f"This is a fresh successor session handed off from the previous longer session \"{old_title}\".\n"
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
        if eng == "kiro":
            try:
                pr = client.get(
                    f"{self._base_url()}/api/sessions/{work_id}/preview?engine=kiro&limit={limit}",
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
            "new_title": new_title.strip() or clean_successor_title(old_title),
            "source_engine": source_type,
            "target_engine": resolved_target_engine,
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
        direct_fallback: bool,
    ) -> None:
        wid = str(initial_item.get("work_id") or "")
        old_title = str(initial_item.get("title") or wid[:8])
        project = str(initial_item.get("project") or "")
        cwd = str(initial_item.get("cwd") or "")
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

        source_label = engine_display_name(source_engine)
        target_label = engine_display_name(target_engine)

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
                        project=project,
                        next_focus=next_focus,
                        source_engine=source_engine,
                        target_engine=target_engine,
                    )
                    send_ok = False
                    try:
                        sr = client.post(
                            f"{self._base_url()}/api/managed/{wid}/send",
                            json={"prompt": doc_prompt, "images": []},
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

                # Phase 2: Create successor session with target_engine & safe model/mode mapping
                successor_title = requested_title or clean_successor_title(old_title)
                creating_label = (
                    f"交接文档已落盘，正在切换至 {target_label} 创建新会话「{successor_title}」…"
                    if is_cross_engine
                    else f"交接文档已落盘，正在创建新会话「{successor_title}」…"
                )
                self._update_job(
                    job_id,
                    phase="creating_new",
                    phase_label=creating_label,
                    fallback_used=fallback_used,
                    fallback_reason=fallback_reason,
                )
                need_inline_doc = used_inline_fallback or (
                    target_engine == "codex" and not _is_path_within(target_path, cwd)
                )
                starter_prompt = build_successor_prompt(
                    target_path,
                    old_title=old_title,
                    next_focus=next_focus,
                    inline_content=handoff_text if need_inline_doc else "",
                    source_engine=source_engine,
                    target_engine=target_engine,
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
                new_payload: dict[str, Any] = {
                    "engine": target_engine,
                    "cwd": cwd,
                    "title": successor_title,
                    "project": project,
                    "model": model,
                    "mode": mode,
                    "prompt": starter_prompt,
                    "auto_approve": auto_approve,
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
                    if is_cross_engine:
                        recap_line = (
                            f"已接棒（{source_label}→{target_label}）：{next_focus[:34]}"
                            if next_focus
                            else f"已接棒（{source_label}→{target_label}）自「{clean_successor_title(old_title)}」"
                        )
                        fb_tag = " · 本地历史兜底" if fallback_used else ""
                        new_status_note = (
                            f"🔀 跨引擎接棒：{source_label} → {target_label} · "
                            f"来源「{old_title}」({wid[:8]}){fb_tag} · 交接文档：{target_path}"
                        )
                    else:
                        recap_line = (
                            f"已接棒：{next_focus[:44]}"
                            if next_focus
                            else f"已接棒自「{clean_successor_title(old_title)}」，交接文档已就绪"
                        )
                        fb_tag = " · 本地历史兜底" if fallback_used else ""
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
                    f"已从 {source_label} 切换至 {target_label} 接棒：「{successor_title}」"
                    if is_cross_engine
                    else f"交接完成，已开启新会话「{successor_title}」"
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
