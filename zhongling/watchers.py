"""Non-blocking Background Session Watcher / Handoff Engine for Zhongling (3721).

Solves the common Swarm workflow ("When session A finishes running, automatically
send a follow-up prompt to session B and notify me") WITHOUT holding the assistant's
ACP `session/prompt` turn open with `schedule` / `sleep` loops.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import threading
import time
import uuid
from typing import Any, Callable

import httpx

from .config import DATA_DIR, ensure_data_dirs
from .lang import is_english


WATCHERS_FILE = DATA_DIR / "watchers.json"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


_MD_CODE_FENCE_LINE_RE = re.compile(r"^\s*(?:`{3,}|~{3,})[^\n]*$")
_MD_INLINE_FENCE_RE = re.compile(r"(?:`{3,}|~{3,})[A-Za-z0-9_+-]*")
_MD_HEADING_PREFIX_RE = re.compile(r"^#{1,6}\s+")
_MD_LIST_PREFIX_RE = re.compile(r"^(?:[-*+•]\s+(?:\[[ xX]\]\s+)?)")
_MD_BLOCKQUOTE_PREFIX_RE = re.compile(r"^(?:>\s*)+")
_MD_LINK_RE = re.compile(r"!?\[([^\[\]]*)\]\((?:[^()\s]|\([^()\s]*\))+(?:\s+\"[^\"]*\")?\)")
_MD_UNCLOSED_LINK_TAIL_RE = re.compile(r"!?\[([^\[\]]+)\]\([^)]*$")
_CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_SPACE_RE = re.compile(r"[ \t]+")

_TRAILING_DANGLING_CHARS = " \t\n.,;:，、：；。…-–—([{（【「《\"'“‘/|\\"


def _is_horizontal_rule(line: str) -> bool:
    compact = line.replace(" ", "").replace("\t", "")
    return len(compact) >= 3 and len(set(compact)) == 1 and compact[0] in "-*_"


def _normalize_watcher_preview(raw_preview: str) -> str:
    """Collapse multi-line Markdown previews into a compact, readable single line."""
    raw = str(raw_preview or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return ""

    in_fence = False
    items: list[tuple[str, bool]] = []
    for line in raw.split("\n"):
        stripped = line.strip()
        if _MD_CODE_FENCE_LINE_RE.match(stripped):
            in_fence = not in_fence
            continue
        if not stripped:
            continue
        if not in_fence and _is_horizontal_rule(stripped):
            continue

        structured = False
        if not in_fence:
            stripped = _MD_BLOCKQUOTE_PREFIX_RE.sub("", stripped).strip()
            if _MD_HEADING_PREFIX_RE.match(stripped):
                stripped = _MD_HEADING_PREFIX_RE.sub("", stripped).strip()
                structured = True
            elif _MD_LIST_PREFIX_RE.match(stripped):
                stripped = _MD_LIST_PREFIX_RE.sub("", stripped).strip()
                structured = True

        stripped = _MD_INLINE_FENCE_RE.sub("", stripped)
        stripped = _MD_LINK_RE.sub(r"\1", stripped)
        stripped = _MD_UNCLOSED_LINK_TAIL_RE.sub(r"\1", stripped)
        stripped = _SPACE_RE.sub(" ", stripped).strip()
        if stripped:
            items.append((stripped, structured))

    if not items:
        return ""

    parts = [items[0][0]]
    prev_text, prev_structured = items[0]
    for cur_text, cur_structured in items[1:]:
        last_ch = prev_text[-1]
        if last_ch in "。！？；：，、":
            sep = ""
        elif last_ch in ".!?;:,":
            sep = " "
        elif prev_structured or cur_structured:
            use_cjk = bool(_CJK_RE.search(prev_text) or _CJK_RE.search(cur_text))
            sep = "；" if use_cjk else "; "
        else:
            sep = " "
        parts.append(sep + cur_text)
        prev_text, prev_structured = cur_text, cur_structured

    return "".join(parts).strip()


def _find_preview_cut_index(text: str, budget: int) -> int:
    """Choose a natural truncation index within [60%, 100%] of budget when possible."""
    min_cut = max(1, int(budget * 0.6))

    # 1. Prefer sentence-ending punctuation (avoiding dots inside filenames/versions).
    for i in range(budget - 1, min_cut - 2, -1):
        ch = text[i]
        if ch in "。！？；":
            return i + 1
        if ch in ".!?;":
            next_ch = text[i + 1] if i + 1 < len(text) else ""
            if not next_ch or next_ch.isspace() or next_ch in "\"'\u201d\u2019)）】》」" or bool(_CJK_RE.match(next_ch)):
                return i + 1

    # 2. Fall back to clause punctuation or closing brackets/quotes.
    for i in range(budget - 1, min_cut - 2, -1):
        ch = text[i]
        if ch in "，、：）)】》」":
            return i + 1
        if ch in ",:":
            next_ch = text[i + 1] if i + 1 < len(text) else ""
            if not next_ch or next_ch.isspace() or bool(_CJK_RE.match(next_ch)):
                return i + 1

    # 3. Fall back to whitespace boundary (prevents splitting English words).
    if budget < len(text) and (text[budget].isspace() or text[budget] in "。！？；，、：.,!?;:"):
        return budget
    for i in range(budget - 1, min_cut - 1, -1):
        if text[i].isspace():
            return i

    # 4. Safe fallback for ultra-long unbroken strings.
    return budget


def _cleanup_unbalanced_markdown(text: str, min_keep: int) -> str:
    """Remove dangling/unclosed inline Markdown tokens left behind by truncation."""
    s = text.rstrip()
    if not s:
        return ""

    # Incomplete Markdown link tails like "[label](https://..." or "](..."
    s = _MD_UNCLOSED_LINK_TAIL_RE.sub(r"\1", s)
    s = re.sub(r"\]\([^)]*$", "", s)

    # Unclosed inline code backtick (`)
    if s.count("`") % 2 == 1:
        idx = s.rfind("`")
        if idx >= min_keep:
            s = s[:idx].rstrip()
        else:
            s = (s[:idx] + s[idx + 1 :]).rstrip()

    # Half-cut closing double markers at the very end (e.g. "**bold*" or "~~strike~")
    if s.endswith("*") and not s.endswith("**") and s.count("**") % 2 == 1:
        s = s[:-1].rstrip()
    if s.endswith("~") and not s.endswith("~~") and s.count("~~") % 2 == 1:
        s = s[:-1].rstrip()
    if s.endswith("_") and not s.endswith("__") and s.count("__") % 2 == 1:
        s = s[:-1].rstrip()

    # Unclosed paired markers (** / __ / ~~)
    for marker in ("**", "__", "~~"):
        if s.count(marker) % 2 == 1:
            idx = s.rfind(marker)
            s = (s[:idx] + s[idx + len(marker) :]).rstrip()

    # Unclosed '[' (or image prefix '![')
    while s.count("[") > s.count("]"):
        idx = s.rfind("[")
        if idx == -1:
            break
        start = idx - 1 if idx > 0 and s[idx - 1] == "!" else idx
        if start >= min_keep:
            s = s[:start].rstrip()
        else:
            s = (s[:start] + s[idx + 1 :]).rstrip()

    return s


def _format_watcher_preview(raw_preview: str, max_chars: int = 200) -> str:
    """Normalize and gracefully truncate a watcher's latest agent preview."""
    if max_chars <= 0:
        return ""
    normalized = _normalize_watcher_preview(raw_preview)
    if not normalized:
        return ""
    if len(normalized) <= max_chars:
        cleaned = _cleanup_unbalanced_markdown(normalized, min_keep=len(normalized))
        return cleaned or normalized
    if max_chars == 1:
        return "…"

    budget = max_chars - 1
    cut = _find_preview_cut_index(normalized, budget)
    candidate = normalized[:cut]
    min_keep = max(1, int(budget * 0.4))
    candidate = _cleanup_unbalanced_markdown(candidate, min_keep=min_keep)
    candidate = candidate.rstrip(_TRAILING_DANGLING_CHARS)
    # Re-check once in case stripping trailing chars exposed a stray marker.
    candidate = _cleanup_unbalanced_markdown(candidate, min_keep=min_keep)
    candidate = candidate.rstrip(_TRAILING_DANGLING_CHARS)

    if not candidate:
        candidate = normalized[:budget].rstrip() or normalized[:budget]
    return f"{candidate}…"


def _wrap_watcher_assistant_prompt(
    *,
    src_title: str,
    src_work_id: str,
    src_state: str,
    src_preview: str,
    instruction: str,
    en: bool,
) -> tuple[str, str]:
    """Build (engine_prompt, display_content) when a watcher wakes the resident assistant."""
    clean_instr = str(instruction or "").strip()
    if en:
        effective_instr = clean_instr or (
            "Review the latest outcome of this session and concisely report back to the user."
        )
        preview_block = f"\n- Latest output summary: {src_preview}" if src_preview else ""
        wrapped = (
            "[BACKGROUND WATCHER WAKEUP — Single-shot Local Trigger]\n"
            f"- Source session: `{src_title}` (`{src_work_id}`)\n"
            f"- Current state: `{src_state}`{preview_block}\n"
            f"- Follow-up instruction: {effective_instr}\n"
            "- Note: This is a one-shot local watcher trigger. Inspect details via "
            "`python -m zhongling.ctl preview` or `status` if needed, execute the follow-up cleanly, "
            "and report concisely to the user."
        )
        disp = f"⚡ [Watcher Wakeup: {src_title}] {effective_instr[:160]}"
    else:
        effective_instr = clean_instr or (
            "请查收该会话的最新结果并简明向用户汇报，如有约定好的后续动作请直接推进。"
        )
        preview_block = f"\n- 最新收尾摘要：{src_preview}" if src_preview else ""
        wrapped = (
            "[后台盯盘自动唤醒 — 本机单次触发]\n"
            f"- 源会话：`{src_title}`（`{src_work_id}`）\n"
            f"- 当前状态：`{src_state}`{preview_block}\n"
            f"- 预设后续指令：{effective_instr}\n"
            "- 说明：本次为单次后台盯盘触发（已自动置为 triggered，不会重复循环）。"
            "如需查看源会话完整输出可用 `python -m zhongling.ctl preview` 或 `status`，"
            "请按预设指令继续复核、处理或向用户汇报。"
        )
        disp = f"⚡ [盯盘唤醒 · {src_title}] {effective_instr[:160]}"
    return wrapped, disp


class WatcherManager:
    """Watches managed session completion in the background and dispatches handoff prompts."""

    def __init__(
        self,
        daemon_url_fn: Callable[[], str],
        notify_cb: Callable[[str], None] | None = None,
        store_path: Path | None = None,
        poll_interval_sec: float = 5.0,
        assistant_prompt_cb: Callable[[str, str], Any] | None = None,
    ) -> None:
        self._daemon_url_fn = daemon_url_fn
        self._notify_cb = notify_cb
        self._assistant_prompt_cb = assistant_prompt_cb
        self._path = store_path or WATCHERS_FILE
        self._poll_sec = max(1.0, float(poll_interval_sec))
        self._lock = threading.RLock()
        self._stop_evt = threading.Event()
        self._watchers: list[dict[str, Any]] = []
        self._load()
        self._thread = threading.Thread(target=self._loop, name="zl-watchers", daemon=True)
        self._thread.start()

    def _load(self) -> None:
        try:
            if self._path.exists():
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    self._watchers = [w for w in raw if isinstance(w, dict)]
        except Exception:
            self._watchers = []

    def _save_locked(self) -> None:
        ensure_data_dirs()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        # Keep recent 50 history entries + all active watchers
        active = [w for w in self._watchers if w.get("status") == "watching"]
        inactive = [w for w in self._watchers if w.get("status") != "watching"][-40:]
        self._watchers = inactive + active
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._watchers, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self._path)

    def shutdown(self) -> None:
        self._stop_evt.set()

    @staticmethod
    def _normalize_entry(w: dict[str, Any]) -> dict[str, Any]:
        item = dict(w)
        notify_asst = bool(item.get("notify_assistant") or item.get("target_kind") == "assistant")
        tgt_id = str(item.get("target_work_id") or "").strip()
        item["notify_assistant"] = notify_asst
        if notify_asst:
            item["target_kind"] = "assistant"
        elif tgt_id:
            item["target_kind"] = "session"
        else:
            item["target_kind"] = "notice"
        return item

    def list_watchers(self, include_done: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            items = [self._normalize_entry(w) for w in self._watchers]
        if not include_done:
            items = [w for w in items if w.get("status") == "watching"]
        return items

    def add_watcher(
        self,
        source_work_id: str,
        target_work_id: str = "",
        prompt: str = "",
        note: str = "",
        notify_assistant: bool = False,
    ) -> dict[str, Any]:
        src_id = str(source_work_id or "").strip()
        tgt_id = str(target_work_id or "").strip()
        clean_prompt = str(prompt or "").strip()
        wake_asst = bool(notify_assistant)
        if not src_id:
            raise ValueError("必须指定要盯盘的源会话 source_work_id")
        if tgt_id and wake_asst:
            raise ValueError("不能同时指定目标工作会话（--then-send）与唤醒主助理（--then-assistant）")
        if tgt_id and not clean_prompt:
            raise ValueError("指定了目标会话时必须提供触发后要发送的 prompt")

        base = self._daemon_url_fn().rstrip("/")
        src_title = src_id[:8]
        tgt_title = "assistant" if wake_asst else (tgt_id[:8] if tgt_id else "")
        src_running_now = False
        try:
            with httpx.Client(base_url=base, timeout=5.0, trust_env=False) as c:
                r = c.get("/api/snapshot")
                if r.status_code == 200:
                    items = r.json().get("items") or []
                    for it in items:
                        wid = str(it.get("work_id") or "")
                        if wid == src_id:
                            src_title = str(it.get("title") or src_title)
                            src_running_now = bool(
                                it.get("state") == "running" or (it.get("worker") or {}).get("status") == "running"
                            )
                        if tgt_id and wid == tgt_id:
                            tgt_title = str(it.get("title") or tgt_title)
        except Exception:
            pass

        entry = {
            "id": f"w-{uuid.uuid4().hex[:8]}",
            "source_work_id": src_id,
            "source_title": src_title,
            "target_kind": "assistant" if wake_asst else ("session" if tgt_id else "notice"),
            "notify_assistant": wake_asst,
            "target_work_id": tgt_id,
            "target_title": tgt_title,
            "prompt": clean_prompt,
            "note": str(note or "").strip(),
            "status": "watching",
            "seen_running": src_running_now,
            "idle_streak": 0,
            "created_at": _utc_now_iso(),
            "triggered_at": "",
            "result_detail": "",
        }
        with self._lock:
            self._watchers.append(entry)
            self._save_locked()
        return dict(entry)

    def cancel_watcher(self, watcher_id: str) -> bool:
        wid = str(watcher_id or "").strip()
        with self._lock:
            for w in self._watchers:
                if w.get("id") == wid and w.get("status") == "watching":
                    w["status"] = "cancelled"
                    w["triggered_at"] = _utc_now_iso()
                    self._save_locked()
                    return True
        return False

    def _loop(self) -> None:
        while not self._stop_evt.wait(self._poll_sec):
            try:
                self._tick_once()
            except Exception:
                pass

    def _tick_once(self) -> None:
        with self._lock:
            active = [w for w in self._watchers if w.get("status") == "watching"]
        if not active:
            return

        base = self._daemon_url_fn().rstrip("/")
        try:
            with httpx.Client(base_url=base, timeout=6.0, trust_env=False) as c:
                r = c.get("/api/snapshot")
                if r.status_code != 200:
                    return
                snap = r.json()
        except Exception:
            return

        by_id = {str(it.get("work_id") or ""): it for it in (snap.get("items") or [])}
        to_fire: list[dict[str, Any]] = []

        with self._lock:
            dirty = False
            for w in self._watchers:
                if w.get("status") != "watching":
                    continue
                src = by_id.get(str(w.get("source_work_id") or ""))
                if src is None:
                    w["status"] = "cancelled"
                    w["result_detail"] = "源会话已不在托管列表中"
                    w["triggered_at"] = _utc_now_iso()
                    dirty = True
                    continue
                is_run = bool(
                    src.get("state") == "running" or (src.get("worker") or {}).get("status") == "running"
                )
                if is_run:
                    if not w.get("seen_running") or w.get("idle_streak", 0) != 0:
                        w["seen_running"] = True
                        w["idle_streak"] = 0
                        dirty = True
                else:
                    w["idle_streak"] = int(w.get("idle_streak") or 0) + 1
                    dirty = True
                    # Require 2 consecutive idle checks (~10s) so brief tool transitions never misfire
                    if w["idle_streak"] >= 2:
                        w["status"] = "triggering"
                        to_fire.append(dict(w))
            if dirty:
                self._save_locked()

        for w in to_fire:
            self._execute_trigger(w, by_id)

    def _execute_trigger(self, w: dict[str, Any], by_id: dict[str, Any]) -> None:
        base = self._daemon_url_fn().rstrip("/")
        src_work_id = str(w.get("source_work_id") or "")
        src_title = str(w.get("source_title") or src_work_id[:8])
        tgt_id = str(w.get("target_work_id") or "")
        tgt_title = str(w.get("target_title") or tgt_id[:8])
        notify_assistant = bool(w.get("notify_assistant") or w.get("target_kind") == "assistant")
        prompt = str(w.get("prompt") or "").strip()
        src_item = by_id.get(src_work_id) or {}
        raw_preview = str(src_item.get("last_agent_preview") or "")
        src_preview = _format_watcher_preview(raw_preview)
        src_state = str(src_item.get("state") or "waiting_input")

        en = is_english()
        detail = ""
        ok = True
        notified_already = False

        if notify_assistant:
            # Emit a concise top notice first so the wakeup stays transparent in chat history
            if self._notify_cb:
                if en:
                    pre_lines = [f"⚡ **Background Watcher Triggered**: **`{src_title}`** finished its turn (`{src_state}`)."]
                    pre_lines.append("- Waking main assistant for follow-up…")
                    if src_preview:
                        pre_lines.append(f"- Latest summary: {src_preview}")
                else:
                    pre_lines = [f"⚡ **后台盯盘触发**：**`{src_title}`** 已结束本轮（`{src_state}`）。"]
                    pre_lines.append("- 正在自动唤醒主助理继续处理…")
                    if src_preview:
                        pre_lines.append(f"- 最新收尾摘要：{src_preview}")
                try:
                    self._notify_cb("\n".join(pre_lines))
                    notified_already = True
                except Exception:
                    pass

            if self._assistant_prompt_cb is None:
                ok = False
                detail = (
                    "Main assistant wakeup callback is unavailable"
                    if en
                    else "主助理唤醒回调未就绪，无法自动唤醒"
                )
            else:
                try:
                    rich_preview = _format_watcher_preview(raw_preview, max_chars=600)
                    wrapped, disp = _wrap_watcher_assistant_prompt(
                        src_title=src_title,
                        src_work_id=src_work_id,
                        src_state=src_state,
                        src_preview=rich_preview,
                        instruction=prompt,
                        en=en,
                    )
                    res = self._assistant_prompt_cb(wrapped, disp)
                    if isinstance(res, dict) and res.get("queued"):
                        qpos = int(res.get("queue_pos") or res.get("queue_position") or 1)
                        detail = (
                            f"Queued wakeup for main assistant (queue #{qpos})"
                            if en
                            else f"已排队唤醒主助理（当前忙，排在第 {qpos} 位）"
                        )
                    else:
                        detail = (
                            "Woke main assistant for follow-up"
                            if en
                            else "已自动唤醒主助理继续处理"
                        )
                except Exception as exc:
                    ok = False
                    detail = (
                        f"Failed to wake main assistant: {exc}"
                        if en
                        else f"自动唤醒主助理失败：{exc}"
                    )
        elif tgt_id and prompt:
            tgt_item = by_id.get(tgt_id) or {}
            tgt_running = bool(
                tgt_item.get("state") == "running" or (tgt_item.get("worker") or {}).get("status") == "running"
            )
            try:
                with httpx.Client(base_url=base, timeout=20.0, trust_env=False) as c:
                    if tgt_running:
                        rr = c.post(
                            f"/api/managed/{tgt_id}/ideas",
                            json={"text": prompt, "status": "ready"},
                        )
                        if rr.status_code >= 400:
                            raise RuntimeError(f"HTTP {rr.status_code}: {rr.text[:160]}")
                        detail = (
                            f"Queued for \"{tgt_title}\" (currently running; will send automatically when idle)"
                            if en
                            else f"已排队发给「{tgt_title}」（对方当前运行中，跑完自动接上）"
                        )
                    else:
                        rr = c.post(
                            f"/api/managed/{tgt_id}/send",
                            json={"prompt": prompt, "auto_approve": True, "origin": "watcher"},
                        )
                        if rr.status_code >= 400:
                            raise RuntimeError(f"HTTP {rr.status_code}: {rr.text[:160]}")
                        detail = (
                            f"Sent automatically to \"{tgt_title}\""
                            if en
                            else f"已自动发给「{tgt_title}」执行"
                        )
            except Exception as exc:
                ok = False
                detail = (
                    f"Failed to notify \"{tgt_title}\": {exc}"
                    if en
                    else f"自动通知「{tgt_title}」失败：{exc}"
                )
        else:
            detail = (
                f"\"{src_title}\" finished its turn (state: {src_state})"
                if en
                else f"「{src_title}」已完成本轮（当前状态：{src_state}）"
            )

        with self._lock:
            for item in self._watchers:
                if item.get("id") == w.get("id"):
                    item["status"] = "triggered" if ok else "failed"
                    item["triggered_at"] = _utc_now_iso()
                    item["result_detail"] = detail
                    break
            self._save_locked()

        if self._notify_cb and (not notified_already or not ok):
            if notified_already and not ok:
                fail_msg = (
                    f"⚠️ **Background Watcher Wakeup Failed** (`{src_title}`): {detail}"
                    if en
                    else f"⚠️ **后台盯盘唤醒失败**（`{src_title}`）：{detail}"
                )
                try:
                    self._notify_cb(fail_msg)
                except Exception:
                    pass
                return
            if en:
                lines = [f"⚡ **Background Watcher Triggered**: **`{src_title}`** finished its turn (`{src_state}`)."]
                if detail:
                    lines.append(f"- {detail}")
                if src_preview:
                    lines.append(f"- Latest summary: {src_preview}")
            else:
                lines = [f"⚡ **后台盯盘触发**：**`{src_title}`** 已结束本轮（`{src_state}`）。"]
                if detail:
                    lines.append(f"- {detail}")
                if src_preview:
                    lines.append(f"- 最新收尾摘要：{src_preview}")
            try:
                self._notify_cb("\n".join(lines))
            except Exception:
                pass
