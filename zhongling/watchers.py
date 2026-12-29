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


class WatcherManager:
    """Watches managed session completion in the background and dispatches handoff prompts."""

    def __init__(
        self,
        daemon_url_fn: Callable[[], str],
        notify_cb: Callable[[str], None] | None = None,
        store_path: Path | None = None,
        poll_interval_sec: float = 5.0,
    ) -> None:
        self._daemon_url_fn = daemon_url_fn
        self._notify_cb = notify_cb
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

    def list_watchers(self, include_done: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            items = [dict(w) for w in self._watchers]
        if not include_done:
            items = [w for w in items if w.get("status") == "watching"]
        return items

    def add_watcher(
        self,
        source_work_id: str,
        target_work_id: str = "",
        prompt: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        src_id = str(source_work_id or "").strip()
        tgt_id = str(target_work_id or "").strip()
        clean_prompt = str(prompt or "").strip()
        if not src_id:
            raise ValueError("必须指定要盯盘的源会话 source_work_id")
        if tgt_id and not clean_prompt:
            raise ValueError("指定了目标会话时必须提供触发后要发送的 prompt")

        base = self._daemon_url_fn().rstrip("/")
        src_title = src_id[:8]
        tgt_title = tgt_id[:8] if tgt_id else ""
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
        src_title = str(w.get("source_title") or w.get("source_work_id", "")[:8])
        tgt_id = str(w.get("target_work_id") or "")
        tgt_title = str(w.get("target_title") or tgt_id[:8])
        prompt = str(w.get("prompt") or "").strip()
        src_item = by_id.get(str(w.get("source_work_id") or "")) or {}
        src_preview = str(src_item.get("last_agent_preview") or "").strip()[:160]
        src_state = str(src_item.get("state") or "waiting_input")

        en = is_english()
        detail = ""
        ok = True
        if tgt_id and prompt:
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

        if self._notify_cb:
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
