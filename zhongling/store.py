"""Persistent store for Zhongling's managed sessions, memory, ideas & chat history.

Managed-only philosophy: Zhongling ONLY tracks sessions explicitly created or
adopted by the user in `data/managed/<id>.json`. Starts completely empty!
"""

from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import DATA_DIR, JOURNAL_PATH, STATE_PATH, ensure_data_dirs
from .engine_base import is_valid_engine_id
from .models import IdeaItem, ManagedRecord

MANAGED_DIR = DATA_DIR / "managed"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _safe_filename(work_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", work_id)


def _project_from_cwd(cwd: str) -> str:
    if not cwd:
        return "未归类"
    parts = [p for p in cwd.replace("/", "\\").rstrip("\\").split("\\") if p]
    return parts[-1] if parts else "未归类"


class ManagedStore:
    def __init__(self) -> None:
        ensure_data_dirs()
        MANAGED_DIR.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._records: dict[str, ManagedRecord] = {}
        self._state: dict[str, Any] = {
            "internal_ids": [],
            "chat_history": [],
            "recent_cwds": [],
            "preferences": {
                "sound_enabled": True,
                "notifications_enabled": True,
                "theme": "dark",
                "agentic_model": "",
                "default_modes": {},
            },
        }
        self._load_all()

    def _load_all(self) -> None:
        with self._lock:
            if STATE_PATH.exists():
                try:
                    loaded = json.loads(STATE_PATH.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        self._state.update(loaded)
                except Exception:
                    pass

            for p in MANAGED_DIR.glob("*.json"):
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    rec = ManagedRecord.model_validate(data)
                    self._records[rec.work_id] = rec
                except Exception:
                    continue

    def _save_state(self) -> None:
        ensure_data_dirs()
        tmp = STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATE_PATH)

    def _save_record(self, rec: ManagedRecord) -> None:
        MANAGED_DIR.mkdir(parents=True, exist_ok=True)
        path = MANAGED_DIR / f"{_safe_filename(rec.work_id)}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    def log_journal(self, entry: str) -> None:
        with self._lock:
            ensure_data_dirs()
            ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            with JOURNAL_PATH.open("a", encoding="utf-8") as f:
                f.write(f"- [{ts}] {entry.strip()}\n")

    def remember_cwd(self, cwd: str) -> None:
        cwd = cwd.strip()
        if not cwd:
            return
        with self._lock:
            cwds = [c for c in (self._state.get("recent_cwds") or []) if c.lower() != cwd.lower()]
            cwds.insert(0, cwd)
            self._state["recent_cwds"] = cwds[:15]
            self._save_state()

    def get_recent_cwds(self) -> list[str]:
        with self._lock:
            return list(self._state.get("recent_cwds") or [])

    def get_internal_ids(self) -> set[str]:
        with self._lock:
            return set(self._state.get("internal_ids") or [])

    def add_internal_id(self, conv_id: str) -> None:
        if not conv_id:
            return
        with self._lock:
            ids = list(self._state.get("internal_ids") or [])
            if conv_id not in ids:
                ids.append(conv_id)
                self._state["internal_ids"] = ids[-500:]
                self._save_state()

    def get_preferences(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state.get("preferences") or {})

    def update_preferences(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            prefs = dict(self._state.get("preferences") or {})
            for k, v in patch.items():
                if v is None:
                    continue
                if k == "default_modes" and isinstance(v, dict):
                    merged = dict(prefs.get("default_modes") or {})
                    for eng, mode_val in v.items():
                        eng_k = str(eng or "").strip().lower()
                        if not eng_k:
                            continue
                        mode_s = str(mode_val or "").strip()
                        if mode_s:
                            merged[eng_k] = mode_s
                        else:
                            merged.pop(eng_k, None)
                    prefs["default_modes"] = merged
                else:
                    prefs[k] = v
            self._state["preferences"] = prefs
            self._save_state()
            return prefs

    def get_chat_history(self, limit: int = 40) -> list[dict[str, Any]]:
        with self._lock:
            return list((self._state.get("chat_history") or [])[-limit:])

    def append_chat(
        self,
        role: str,
        content: str,
        actions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            msg = {
                "id": uuid.uuid4().hex[:10],
                "role": role,
                "content": content,
                "actions": actions or [],
                "at": _utc_now_iso(),
            }
            hist = list(self._state.get("chat_history") or [])
            hist.append(msg)
            self._state["chat_history"] = hist[-120:]
            self._save_state()
            return msg

    def clear_chat(self) -> None:
        with self._lock:
            self._state["chat_history"] = []
            self._save_state()

    # --- Managed Sessions CRUD ---

    def list_managed(self) -> list[ManagedRecord]:
        with self._lock:
            return [r.model_copy(deep=True) for r in self._records.values()]

    def has_managed(self, work_id: str) -> bool:
        with self._lock:
            return work_id in self._records

    def get(self, work_id: str) -> ManagedRecord | None:
        with self._lock:
            r = self._records.get(work_id)
            return r.model_copy(deep=True) if r else None

    def register_managed(
        self,
        work_id: str,
        cwd: str = "",
        title: str = "",
        project: str = "",
        model: str | None = None,
        mode: str = "auto",
        reasoning_effort: str | None = None,
        auto_approve: bool = True,
        guest_readonly: bool = False,
        source_type: str = "agy",
        service_tier: str = '',
        ssh_host: str = "",
        ssh_label: str = "",
    ) -> ManagedRecord:
        with self._lock:
            now = _utc_now_iso()
            existing = self._records.get(work_id)
            if existing is not None:
                if cwd and not existing.cwd:
                    existing.cwd = cwd
                if title and not existing.title:
                    existing.title = title
                if project and not existing.project:
                    existing.project = project
                if model:
                    existing.model = model
                if mode:
                    existing.mode = mode
                if reasoning_effort is not None:
                    existing.reasoning_effort = reasoning_effort.strip() or None
                if ssh_host and not existing.ssh_host:
                    existing.ssh_host = ssh_host.strip().lower()
                if ssh_label and not existing.ssh_label:
                    existing.ssh_label = ssh_label.strip()
                existing.updated_at = now
                self._save_record(existing)
                if cwd and not existing.ssh_host:
                    self.remember_cwd(cwd)
                return existing.model_copy(deep=True)

            clean_ssh = ssh_host.strip().lower()
            clean_src = str(source_type or "agy").strip().lower()
            rec = ManagedRecord(
                work_id=work_id,
                source_type=clean_src if (clean_src == "manual" or is_valid_engine_id(clean_src)) else "agy",
                title=title.strip() or f"会话 {work_id[:8]}",
                project=project.strip() or _project_from_cwd(cwd),
                cwd=cwd.strip(),
                ssh_host=clean_ssh,
                ssh_label=(ssh_label.strip() or clean_ssh) if clean_ssh else "",
                model=model,
                service_tier=service_tier,
                mode=mode or "auto",
                reasoning_effort=(reasoning_effort.strip() or None) if isinstance(reasoning_effort, str) else None,
                auto_approve=False if guest_readonly else auto_approve,
                guest_readonly=bool(guest_readonly),
                created_at=now,
                updated_at=now,
            )
            self._records[work_id] = rec
            self._save_record(rec)
            if cwd and not clean_ssh:
                self.remember_cwd(cwd)
            return rec.model_copy(deep=True)

    def remove_managed(self, work_id: str) -> bool:
        with self._lock:
            if work_id not in self._records:
                return False
            del self._records[work_id]
            path = MANAGED_DIR / f"{_safe_filename(work_id)}.json"
            if path.exists():
                path.unlink()
            return True

    def rebind_managed_id(
        self,
        old_work_id: str,
        new_work_id: str,
        *,
        title: str | None = None,
        cwd: str | None = None,
        model: str | None = None,
        mode: str | None = None,
    ) -> ManagedRecord:
        """Atomically migrate an existing ManagedRecord to a new session/thread ID in place.

        Preserves `created_at` (stable card ordering), `project`, `priority`, `ideas`
        (demoting any queued 'ready' items to 'draft' safely), and SSH host metadata.
        """
        with self._lock:
            old_rec = self._records.get(old_work_id)
            if old_rec is None:
                raise ValueError(f"未找到原托管项：{old_work_id}")
            if not new_work_id or not new_work_id.strip():
                raise ValueError("新的会话 ID 不能为空")
            new_id = new_work_id.strip()
            now = _utc_now_iso()
            data = old_rec.model_dump()
            data["work_id"] = new_id
            if title is not None and title.strip():
                data["title"] = title.strip()
            if cwd is not None and cwd.strip():
                data["cwd"] = cwd.strip()
            if model is not None and model.strip():
                data["model"] = model.strip()
            if mode is not None and mode.strip():
                data["mode"] = mode.strip()
            # Clear stale recap/suggestion fields that belonged to rolled-back turns
            data["recap_one_line"] = ""
            data["recap_paragraph"] = ""
            data["current_status_note"] = ""
            data["last_outcome"] = ""
            data["needs_decision"] = ""
            data["suggested_next"] = ""
            data["updated_at"] = now
            # Safely demote any 'ready' queued ideas back to 'draft'
            for idea in data.get("ideas") or []:
                if isinstance(idea, dict) and idea.get("status") == "ready":
                    idea["status"] = "draft"
                    idea["updated_at"] = now
            new_rec = ManagedRecord.model_validate(data)
            self._records[new_id] = new_rec
            self._save_record(new_rec)
            if new_id != old_work_id:
                self._records.pop(old_work_id, None)
                old_path = MANAGED_DIR / f"{_safe_filename(old_work_id)}.json"
                if old_path.exists():
                    old_path.unlink()
            return new_rec.model_copy(deep=True)

    def patch_record(self, work_id: str, patch: dict[str, Any]) -> ManagedRecord | None:
        with self._lock:
            existing = self._records.get(work_id)
            if existing is None:
                return None

            # Never carry a model-specific override to another model.
            data = existing.model_dump()
            model = patch.get('model', existing.model) or None
            if existing.source_type == 'codex' and model != existing.model:
                data.update(reasoning_effort=None, service_tier='')

            allowed = {
                "title",
                "project",
                "cwd",
                "model",
                'service_tier',
                "mode",
                "reasoning_effort",
                "user_stage",
                "priority",
                "auto_approve",
                "auto_queue_ideas",
                "recap_one_line",
                "recap_paragraph",
                "current_status_note",
                "last_outcome",
                "needs_decision",
                "suggested_next",
                "last_distilled_at",
            }
            for k, v in patch.items():
                if k in allowed and v is not None:
                    if k in ("reasoning_effort", "model") and isinstance(v, str):
                        data[k] = v.strip() or None
                    else:
                        data[k] = v
            data["updated_at"] = _utc_now_iso()
            updated = ManagedRecord.model_validate(data)
            self._records[work_id] = updated
            self._save_record(updated)
            return updated.model_copy(deep=True)

    def create_manual_task(
        self,
        title: str,
        project: str = "个人计划",
        current_status_note: str = "",
        first_idea: str = "",
        priority: str = "normal",
    ) -> ManagedRecord:
        with self._lock:
            now = _utc_now_iso()
            wid = f"manual-{uuid.uuid4().hex[:10]}"
            ideas: list[IdeaItem] = []
            if first_idea.strip():
                ideas.append(
                    IdeaItem(
                        id=uuid.uuid4().hex[:8],
                        text=first_idea.strip(),
                        status="draft",
                        created_at=now,
                        updated_at=now,
                    )
                )
            rec = ManagedRecord(
                work_id=wid,
                source_type="manual",
                title=title.strip(),
                project=project.strip() or "个人计划",
                priority=priority if priority in ("high", "normal", "low") else "normal",
                recap_one_line=current_status_note.strip()[:50],
                recap_paragraph=current_status_note.strip(),
                current_status_note=current_status_note.strip(),
                ideas=ideas,
                created_at=now,
                updated_at=now,
            )
            self._records[wid] = rec
            self._save_record(rec)
            return rec.model_copy(deep=True)

    def add_idea(
        self,
        work_id: str,
        text: str = "",
        status: str = "draft",
        images: list[dict[str, str]] | None = None,
        files: list[dict[str, Any]] | None = None,
    ) -> tuple[ManagedRecord, IdeaItem] | None:
        with self._lock:
            rec = self._records.get(work_id)
            if rec is None:
                return None
            now = _utc_now_iso()
            idea = IdeaItem(
                id=uuid.uuid4().hex[:8],
                text=(text or "").strip(),
                images=list(images or []),
                files=list(files or []),
                status=status if status in ("draft", "ready", "sent", "done") else "draft",
                created_at=now,
                updated_at=now,
            )
            rec.ideas.append(idea)
            rec.updated_at = now
            self._save_record(rec)
            return rec.model_copy(deep=True), idea

    def update_idea(
        self,
        work_id: str,
        idea_id: str,
        text: str | None = None,
        status: str | None = None,
        images: list[dict[str, str]] | None = None,
        files: list[dict[str, Any]] | None = None,
    ) -> ManagedRecord | None:
        with self._lock:
            rec = self._records.get(work_id)
            if rec is None:
                return None
            now = _utc_now_iso()
            for idea in rec.ideas:
                if idea.id == idea_id:
                    if text is not None:
                        idea.text = text.strip()
                    if images is not None:
                        idea.images = list(images)
                    if files is not None:
                        idea.files = list(files)
                    if status is not None and status in ("draft", "ready", "sent", "done"):
                        idea.status = status
                        if status == "sent":
                            idea.sent_at = now
                    idea.updated_at = now
                    rec.updated_at = now
                    self._save_record(rec)
                    return rec.model_copy(deep=True)
            return None

    def delete_idea(self, work_id: str, idea_id: str) -> ManagedRecord | None:
        with self._lock:
            rec = self._records.get(work_id)
            if rec is None:
                return None
            before = len(rec.ideas)
            rec.ideas = [i for i in rec.ideas if i.id != idea_id]
            if len(rec.ideas) == before:
                return None
            rec.updated_at = _utc_now_iso()
            self._save_record(rec)
            return rec.model_copy(deep=True)

    def revert_ready_ideas_to_draft(self, work_id: str) -> int:
        """Safety rail: demote queued ('ready') items back to 'draft' on error/cancel."""
        with self._lock:
            rec = self._records.get(work_id)
            if rec is None:
                return 0
            now = _utc_now_iso()
            changed = 0
            for idea in rec.ideas:
                if idea.status == "ready":
                    idea.status = "draft"
                    idea.updated_at = now
                    changed += 1
            if changed:
                rec.updated_at = now
                self._save_record(rec)
            return changed


# Backwards-compatible alias
MemoryStore = ManagedStore
