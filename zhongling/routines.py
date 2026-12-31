"""Single-User Scheduled Reminders & Lightweight Recurring Routines Engine (3721).

Cross-platform (Windows / macOS / Linux / smucloud) clock-driven reminders &
recurring routines using only the Python standard library — zero OS cron/Task
Scheduler dependency and zero token spend for default `notify` reminders.

Safety invariants (inspired by chatgroup_patrol.py):
  - Coalesce missed recurring runs: PC sleep or server downtime NEVER replays a
    burst of missed cycles; overdue recurring items jump directly to the next
    strictly-future slot.
  - One-shot grace window (24h): a missed one-shot reminder within 24h fires
    once with its original scheduled time noted; older ones expire cleanly.
  - Interval floor (>= 15 min) prevents misconfigured spam loops.
  - Global pause-all kill switch (`paused_all`), per-item toggle/delete, and
    safe read-only preamble for `assistant_prompt` routines.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import threading
import uuid
from typing import Any, Callable

from .config import DATA_DIR, ensure_data_dirs
from .lang import is_english


ROUTINES_FILE = DATA_DIR / "routines.json"
MIN_INTERVAL_MINUTES = 15
MAX_INTERVAL_MINUTES = 10080  # 7 days
ONCE_GRACE_SECONDS = 24 * 3600
RECURRING_FIRE_WINDOW_SECONDS = 120
MAX_HISTORY_ITEMS = 60

_DELAY_TOKEN_RE = re.compile(r"(\d+)\s*(d|day|days|h|hr|hrs|hour|hours|m|min|mins|minute|minutes|s|sec|secs|天|小时|时|分钟|分|秒)", re.IGNORECASE)
_HHMM_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def _local_tz():
    return datetime.now().astimezone().tzinfo or timezone.utc


def _utc_now(now_fn: Callable[[], datetime] | None = None) -> datetime:
    if now_fn is not None:
        dt = now_fn()
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


def _to_iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_iso_utc(raw: str | None) -> datetime | None:
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _fmt_local_dt(dt_utc: datetime | None, tz=None) -> str:
    if dt_utc is None:
        return ""
    loc = dt_utc.astimezone(tz or _local_tz())
    return loc.strftime("%Y-%m-%d %H:%M")


def _fmt_local_hhmm(dt_utc: datetime | None, tz=None) -> str:
    if dt_utc is None:
        return ""
    loc = dt_utc.astimezone(tz or _local_tz())
    return loc.strftime("%H:%M")


def parse_delay_seconds(spec: str) -> int:
    """Parse relative delay like '45m', '2h', '1h30m', '90s', or plain integer minutes."""
    raw = str(spec or "").strip()
    if not raw:
        raise ValueError("延迟时间不能为空（如 30m、2h、1h30m）")
    if raw.isdigit():
        secs = int(raw) * 60
    else:
        matches = list(_DELAY_TOKEN_RE.finditer(raw))
        if not matches:
            raise ValueError(f"无法解析延迟时间「{raw}」，请用如 30m、2h、1h30m 的格式")
        consumed = "".join(m.group(0) for m in matches).replace(" ", "")
        if len(consumed) != len(raw.replace(" ", "")):
            raise ValueError(f"延迟时间格式无效「{raw}」，请用如 30m、2h、1h30m 的格式")
        secs = 0
        for m in matches:
            val = int(m.group(1))
            unit = m.group(2).lower()
            if unit in ("d", "day", "days", "天"):
                secs += val * 86400
            elif unit in ("h", "hr", "hrs", "hour", "hours", "小时", "时"):
                secs += val * 3600
            elif unit in ("m", "min", "mins", "minute", "minutes", "分钟", "分"):
                secs += val * 60
            else:
                secs += val
    if secs < 10:
        raise ValueError("延迟时间至少为 10 秒")
    if secs > 365 * 86400:
        raise ValueError("延迟时间不能超过 365 天")
    return secs


def parse_time_of_day(raw: str) -> str:
    """Validate and normalize 'HH:MM' wall-clock time."""
    s = str(raw or "").strip()
    m = _HHMM_RE.match(s)
    if not m:
        raise ValueError(f"时间格式无效「{raw}」，请使用 24 小时制 HH:MM（如 09:00、14:30）")
    return f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"


def parse_run_at(spec: str, now_utc: datetime, tz=None) -> datetime:
    """Parse absolute time ('2026-12-29 11:00', ISO-8601, '11:00', 'tomorrow 09:00') into UTC datetime."""
    raw = str(spec or "").strip()
    if not raw:
        raise ValueError("提醒时间不能为空")
    local_tz = tz or _local_tz()
    now_local = now_utc.astimezone(local_tz)

    # 1) Short wall-clock 'HH:MM' -> today (or tomorrow if already passed)
    m_hm = _HHMM_RE.match(raw)
    if m_hm:
        h, mi = int(m_hm.group(1)), int(m_hm.group(2))
        cand = now_local.replace(hour=h, minute=mi, second=0, microsecond=0)
        if cand <= now_local:
            cand += timedelta(days=1)
        return cand.astimezone(timezone.utc)

    # 2) 'tomorrow HH:MM' / '明天 HH:MM'
    m_tmr = re.match(r"^(?:tomorrow|明天)\s+([01]?\d|2[0-3]):([0-5]\d)$", raw, re.IGNORECASE)
    if m_tmr:
        h, mi = int(m_tmr.group(1)), int(m_tmr.group(2))
        cand = (now_local + timedelta(days=1)).replace(hour=h, minute=mi, second=0, microsecond=0)
        return cand.astimezone(timezone.utc)

    # 3) Full date/time string or ISO-8601
    norm = raw.replace("/", "-")
    if norm.endswith("Z"):
        norm = norm[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(norm)
    except ValueError as exc:
        raise ValueError(
            f"无法解析时间「{raw}」，支持格式如 2026-12-29 11:00、11:00 或 ISO-8601"
        ) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=local_tz)
    return dt.astimezone(timezone.utc)


def compute_next_recurring_run(
    schedule_type: str,
    *,
    time_of_day: str = "",
    interval_minutes: int = 0,
    after_utc: datetime,
    tz=None,
) -> datetime:
    """Compute the next strictly-future UTC run time for a recurring routine."""
    stype = str(schedule_type or "").strip().lower()
    if stype == "interval":
        mins = int(interval_minutes or 0)
        if mins < MIN_INTERVAL_MINUTES or mins > MAX_INTERVAL_MINUTES:
            raise ValueError(f"间隔分钟数需在 {MIN_INTERVAL_MINUTES}~{MAX_INTERVAL_MINUTES} 分钟之间")
        return after_utc + timedelta(minutes=mins)

    if stype in ("daily", "weekdays"):
        hhmm = parse_time_of_day(time_of_day)
        h, mi = (int(x) for x in hhmm.split(":"))
        local_tz = tz or _local_tz()
        now_local = after_utc.astimezone(local_tz)
        cand = now_local.replace(hour=h, minute=mi, second=0, microsecond=0)
        if cand <= now_local:
            cand += timedelta(days=1)
        if stype == "weekdays":
            while cand.weekday() >= 5:  # Sat=5, Sun=6
                cand += timedelta(days=1)
        return cand.astimezone(timezone.utc)

    raise ValueError(f"不支持的周期频率：{schedule_type}（仅支持 daily / weekdays / interval）")


def _wrap_routine_assistant_prompt(title: str, prompt_text: str, en: bool) -> str:
    if en:
        return (
            f"[Scheduled Routine Trigger · Read-Only Safety Guard]\n"
            f"Routine: {title}\n"
            f"Safety rule: This turn was triggered automatically by a background routine. "
            f"Perform read-only inspection, summaries, or reminders ONLY. NEVER send A2A mail (`a2a-send`), "
            f"delete sessions, edit source code, or execute destructive writes without explicit live owner confirmation.\n\n"
            f"Task:\n{prompt_text}"
        )
    return (
        f"[定时例程自动触发 · 默认只读安全约束]\n"
        f"例程名称：{title}\n"
        f"安全红线：本轮由后台定时例程自动触发，仅允许执行只读状态巡检、汇总或提醒；"
        f"严禁未经用户当面确认擅自发送站内信（a2a-send）、删除会话、修改源码或执行破坏性写操作。\n\n"
        f"预设任务：\n{prompt_text}"
    )


class RoutineManager:
    """Manages one-shot reminders & lightweight recurring routines on 3721."""

    def __init__(
        self,
        *,
        notify_cb: Callable[[str], None] | None = None,
        prompt_cb: Callable[[str, str], None] | None = None,
        store_path: Path | None = None,
        poll_interval_sec: float = 5.0,
        now_fn: Callable[[], datetime] | None = None,
        tz=None,
        start_thread: bool = True,
    ) -> None:
        self._notify_cb = notify_cb
        self._prompt_cb = prompt_cb
        self._path = store_path or ROUTINES_FILE
        self._poll_sec = max(1.0, float(poll_interval_sec))
        self._now_fn = now_fn
        self._tz = tz
        self._lock = threading.RLock()
        self._stop_evt = threading.Event()
        self._paused_all: bool = False
        self._routines: list[dict[str, Any]] = []
        self._history: list[dict[str, Any]] = []
        self._load()
        self._thread: threading.Thread | None = None
        if start_thread:
            self._thread = threading.Thread(target=self._loop, name="zl-routines", daemon=True)
            self._thread.start()

    def _now(self) -> datetime:
        return _utc_now(self._now_fn)

    def _tz_obj(self):
        return self._tz or _local_tz()

    def _load(self) -> None:
        with self._lock:
            self._paused_all = False
            self._routines = []
            self._history = []
            if not self._path.exists():
                return
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._paused_all = bool(raw.get("paused_all", False))
                    if isinstance(raw.get("routines"), list):
                        self._routines = [r for r in raw["routines"] if isinstance(r, dict)]
                    if isinstance(raw.get("history"), list):
                        self._history = [h for h in raw["history"] if isinstance(h, dict)][-MAX_HISTORY_ITEMS:]
            except Exception:
                self._paused_all = False
                self._routines = []
                self._history = []

    def _save_locked(self) -> None:
        ensure_data_dirs()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._history = self._history[-MAX_HISTORY_ITEMS:]
        payload = {
            "paused_all": self._paused_all,
            "routines": self._routines,
            "history": self._history,
            "updated_at": _to_iso_utc(self._now()),
        }
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self._path)

    def shutdown(self) -> None:
        self._stop_evt.set()

    def _decorate(self, r: dict[str, Any]) -> dict[str, Any]:
        out = dict(r)
        nxt = _parse_iso_utc(out.get("next_run_at"))
        last = _parse_iso_utc(out.get("last_run_at"))
        out["next_run_local"] = _fmt_local_dt(nxt, self._tz_obj())
        out["last_run_local"] = _fmt_local_dt(last, self._tz_obj())
        return out

    def get_state(self, *, include_done: bool = True) -> dict[str, Any]:
        with self._lock:
            items = [self._decorate(r) for r in self._routines]
            if not include_done:
                items = [r for r in items if r.get("status") not in ("completed", "expired")]
            # Sort: active scheduled first by next_run_at, then paused, then completed/expired
            def _sort_key(it: dict[str, Any]) -> tuple[int, str]:
                st = str(it.get("status") or "")
                rank = 0 if (it.get("enabled") and st == "scheduled") else (1 if st == "paused" else 2)
                return (rank, str(it.get("next_run_at") or "9999"))

            items.sort(key=_sort_key)
            history = [
                {
                    **h,
                    "triggered_local": _fmt_local_dt(_parse_iso_utc(h.get("triggered_at")), self._tz_obj()),
                }
                for h in reversed(self._history[-30:])
            ]
            active_count = sum(1 for r in self._routines if r.get("enabled") and r.get("status") == "scheduled")
            return {
                "paused_all": self._paused_all,
                "active_count": active_count,
                "routines": items,
                "history": history,
            }

    def add_routine(
        self,
        *,
        kind: str = "once",
        text: str,
        title: str = "",
        action_mode: str = "notify",
        run_at: str = "",
        delay: str = "",
        schedule_type: str = "",
        time_of_day: str = "",
        interval_minutes: int = 0,
        enabled: bool = True,
    ) -> dict[str, Any]:
        clean_text = str(text or "").strip()
        if not clean_text:
            raise ValueError("提醒内容或提示词不能为空")
        clean_kind = str(kind or "once").strip().lower()
        if clean_kind not in ("once", "recurring"):
            raise ValueError("kind 仅支持 once（一次性提醒）或 recurring（周期例程）")
        clean_mode = str(action_mode or "notify").strip().lower()
        if clean_mode == "prompt":
            clean_mode = "assistant_prompt"
        if clean_mode not in ("notify", "assistant_prompt"):
            raise ValueError("action_mode 仅支持 notify（零消耗提醒）或 assistant_prompt（触发助理）")

        now = self._now()
        tz = self._tz_obj()
        norm_schedule = "once"
        norm_tod = ""
        norm_interval = 0
        run_at_iso = ""

        if clean_kind == "once":
            if delay and str(delay).strip():
                secs = parse_delay_seconds(delay)
                target_utc = now + timedelta(seconds=secs)
            elif run_at and str(run_at).strip():
                target_utc = parse_run_at(run_at, now, tz=tz)
                if target_utc <= now - timedelta(seconds=5):
                    raise ValueError("指定的提醒时间已经过去，请设置未来的时间")
            else:
                raise ValueError("一次性提醒需要提供 run_at（如 11:00 / 2026-12-29 11:00）或 delay（如 45m / 2h）")
            run_at_iso = _to_iso_utc(target_utc)
            next_utc = target_utc
        else:
            norm_schedule = str(schedule_type or "").strip().lower()
            if norm_schedule not in ("daily", "weekdays", "interval"):
                raise ValueError("周期例程 schedule_type 仅支持 daily、weekdays 或 interval")
            if norm_schedule in ("daily", "weekdays"):
                norm_tod = parse_time_of_day(time_of_day)
            else:
                norm_interval = int(interval_minutes or 0)
                if norm_interval < MIN_INTERVAL_MINUTES or norm_interval > MAX_INTERVAL_MINUTES:
                    raise ValueError(f"周期时间间隔需在 {MIN_INTERVAL_MINUTES}~{MAX_INTERVAL_MINUTES} 分钟之间")
            next_utc = compute_next_recurring_run(
                norm_schedule,
                time_of_day=norm_tod,
                interval_minutes=norm_interval,
                after_utc=now,
                tz=tz,
            )

        clean_title = str(title or "").strip()[:80] or clean_text.splitlines()[0].strip()[:48]
        entry: dict[str, Any] = {
            "id": f"rt-{uuid.uuid4().hex[:8]}",
            "kind": clean_kind,
            "title": clean_title,
            "text": clean_text[:4000],
            "action_mode": clean_mode,
            "schedule_type": norm_schedule,
            "run_at": run_at_iso,
            "time_of_day": norm_tod,
            "interval_minutes": norm_interval,
            "enabled": bool(enabled),
            "status": "scheduled" if enabled else "paused",
            "next_run_at": _to_iso_utc(next_utc) if enabled else "",
            "last_run_at": "",
            "last_status": "",
            "last_detail": "",
            "run_count": 0,
            "created_at": _to_iso_utc(now),
        }
        with self._lock:
            self._routines.append(entry)
            self._save_locked()
        return self._decorate(entry)

    def update_routine(self, routine_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        rid = str(routine_id or "").strip()
        now = self._now()
        tz = self._tz_obj()
        with self._lock:
            target = next((r for r in self._routines if r.get("id") == rid), None)
            if target is None:
                return None

            if "title" in patch and patch["title"] is not None:
                t = str(patch["title"]).strip()[:80]
                if t:
                    target["title"] = t
            if "text" in patch and patch["text"] is not None:
                tx = str(patch["text"]).strip()
                if not tx:
                    raise ValueError("提醒内容不能为空")
                target["text"] = tx[:4000]
            if "action_mode" in patch and patch["action_mode"] is not None:
                am = str(patch["action_mode"]).strip().lower()
                if am == "prompt":
                    am = "assistant_prompt"
                if am not in ("notify", "assistant_prompt"):
                    raise ValueError("action_mode 仅支持 notify 或 assistant_prompt")
                target["action_mode"] = am

            recalc = False
            if target.get("kind") == "recurring":
                if "schedule_type" in patch and patch["schedule_type"] is not None:
                    st = str(patch["schedule_type"]).strip().lower()
                    if st not in ("daily", "weekdays", "interval"):
                        raise ValueError("schedule_type 仅支持 daily / weekdays / interval")
                    target["schedule_type"] = st
                    recalc = True
                if "time_of_day" in patch and patch["time_of_day"] is not None and target["schedule_type"] in ("daily", "weekdays"):
                    target["time_of_day"] = parse_time_of_day(str(patch["time_of_day"]))
                    recalc = True
                if "interval_minutes" in patch and patch["interval_minutes"] is not None and target["schedule_type"] == "interval":
                    iv = int(patch["interval_minutes"])
                    if iv < MIN_INTERVAL_MINUTES or iv > MAX_INTERVAL_MINUTES:
                        raise ValueError(f"间隔分钟数需在 {MIN_INTERVAL_MINUTES}~{MAX_INTERVAL_MINUTES} 分钟之间")
                    target["interval_minutes"] = iv
                    recalc = True
            else:
                if patch.get("delay"):
                    target_utc = now + timedelta(seconds=parse_delay_seconds(str(patch["delay"])))
                    target["run_at"] = _to_iso_utc(target_utc)
                    target["next_run_at"] = target["run_at"]
                    target["status"] = "scheduled"
                    target["enabled"] = True
                elif patch.get("run_at"):
                    target_utc = parse_run_at(str(patch["run_at"]), now, tz=tz)
                    if target_utc <= now - timedelta(seconds=5):
                        raise ValueError("指定的提醒时间已经过去")
                    target["run_at"] = _to_iso_utc(target_utc)
                    target["next_run_at"] = target["run_at"]
                    target["status"] = "scheduled"
                    target["enabled"] = True

            if "enabled" in patch and patch["enabled"] is not None:
                en_flag = bool(patch["enabled"])
                target["enabled"] = en_flag
                if not en_flag:
                    if target.get("status") == "scheduled":
                        target["status"] = "paused"
                else:
                    if target.get("kind") == "recurring":
                        target["status"] = "scheduled"
                        recalc = True
                    else:
                        due = _parse_iso_utc(target.get("run_at"))
                        if due is None or due <= now:
                            raise ValueError("一次性提醒原定时间已过，请重新设置时间")
                        target["status"] = "scheduled"
                        target["next_run_at"] = _to_iso_utc(due)

            if recalc and target.get("kind") == "recurring" and target.get("enabled"):
                nxt = compute_next_recurring_run(
                    target["schedule_type"],
                    time_of_day=target.get("time_of_day") or "",
                    interval_minutes=int(target.get("interval_minutes") or 0),
                    after_utc=now,
                    tz=tz,
                )
                target["next_run_at"] = _to_iso_utc(nxt)
                target["status"] = "scheduled"

            self._save_locked()
            return self._decorate(target)

    def delete_routine(self, routine_id: str) -> bool:
        rid = str(routine_id or "").strip()
        with self._lock:
            before = len(self._routines)
            self._routines = [r for r in self._routines if r.get("id") != rid]
            if len(self._routines) < before:
                self._save_locked()
                return True
        return False

    def set_paused_all(self, paused: bool) -> dict[str, Any]:
        now = self._now()
        tz = self._tz_obj()
        with self._lock:
            was_paused = self._paused_all
            self._paused_all = bool(paused)
            # When resuming from global pause, coalesce overdue recurring items to strictly future slots!
            if was_paused and not self._paused_all:
                for r in self._routines:
                    if r.get("kind") == "recurring" and r.get("enabled") and r.get("status") == "scheduled":
                        due = _parse_iso_utc(r.get("next_run_at"))
                        if due is None or due <= now:
                            nxt = compute_next_recurring_run(
                                r["schedule_type"],
                                time_of_day=r.get("time_of_day") or "",
                                interval_minutes=int(r.get("interval_minutes") or 0),
                                after_utc=now,
                                tz=tz,
                            )
                            r["next_run_at"] = _to_iso_utc(nxt)
                            r["last_status"] = "missed_coalesced"
                            r["last_detail"] = "全局暂停恢复，已跳过暂停期间逾期周期"
            self._save_locked()
        return self.get_state()

    def run_now(self, routine_id: str) -> dict[str, Any]:
        rid = str(routine_id or "").strip()
        with self._lock:
            target = next((dict(r) for r in self._routines if r.get("id") == rid), None)
        if target is None:
            raise KeyError(f"未找到定时提醒/例程：{rid}")
        now = self._now()
        hist = self._execute_item(target, scheduled_for=now, now=now, manual=True)
        return {"ok": hist["status"] == "ok", "history": hist, "state": self.get_state()}

    def _loop(self) -> None:
        while not self._stop_evt.wait(self._poll_sec):
            try:
                self.tick_once()
            except Exception:
                pass

    def tick_once(self) -> list[dict[str, Any]]:
        """Evaluate due routines once (safe to call directly in tests)."""
        now = self._now()
        tz = self._tz_obj()
        to_fire: list[tuple[dict[str, Any], datetime]] = []

        with self._lock:
            if self._paused_all:
                return []
            dirty = False
            for r in self._routines:
                if not r.get("enabled") or r.get("status") != "scheduled":
                    continue
                due = _parse_iso_utc(r.get("next_run_at"))
                if due is None or due > now:
                    continue

                overdue_sec = (now - due).total_seconds()
                if r.get("kind") == "recurring":
                    # Always advance to next strictly-future slot first (anti-double-fire & coalesce!)
                    nxt = compute_next_recurring_run(
                        r["schedule_type"],
                        time_of_day=r.get("time_of_day") or "",
                        interval_minutes=int(r.get("interval_minutes") or 0),
                        after_utc=now,
                        tz=tz,
                    )
                    r["next_run_at"] = _to_iso_utc(nxt)
                    dirty = True
                    if overdue_sec > RECURRING_FIRE_WINDOW_SECONDS:
                        # Missed during PC sleep / downtime -> coalesce without replaying stale cycles!
                        r["last_status"] = "missed_coalesced"
                        r["last_detail"] = f"离线/休眠跳过原定 {_fmt_local_dt(due, tz)} 周期，已顺延至下次触发"
                        self._history.append(
                            {
                                "id": f"rh-{uuid.uuid4().hex[:8]}",
                                "routine_id": r["id"],
                                "title": r.get("title") or "",
                                "action_mode": r.get("action_mode") or "notify",
                                "triggered_at": _to_iso_utc(now),
                                "scheduled_for": _to_iso_utc(due),
                                "manual": False,
                                "late_minutes": int(overdue_sec // 60),
                                "status": "missed_coalesced",
                                "detail": r["last_detail"],
                            }
                        )
                        continue
                    to_fire.append((dict(r), due))
                else:
                    # One-shot reminder: mark completed/expired immediately before executing
                    r["enabled"] = False
                    r["next_run_at"] = ""
                    dirty = True
                    if overdue_sec > ONCE_GRACE_SECONDS:
                        r["status"] = "expired"
                        r["last_status"] = "expired"
                        r["last_detail"] = f"原定 {_fmt_local_dt(due, tz)} 已超过 24 小时宽限期，未补发"
                        self._history.append(
                            {
                                "id": f"rh-{uuid.uuid4().hex[:8]}",
                                "routine_id": r["id"],
                                "title": r.get("title") or "",
                                "action_mode": r.get("action_mode") or "notify",
                                "triggered_at": _to_iso_utc(now),
                                "scheduled_for": _to_iso_utc(due),
                                "manual": False,
                                "late_minutes": int(overdue_sec // 60),
                                "status": "expired",
                                "detail": r["last_detail"],
                            }
                        )
                        continue
                    r["status"] = "completed"
                    to_fire.append((dict(r), due))
            if dirty:
                self._save_locked()

        fired_histories: list[dict[str, Any]] = []
        for item, due in to_fire:
            fired_histories.append(self._execute_item(item, scheduled_for=due, now=now, manual=False))
        return fired_histories

    def _execute_item(
        self,
        item: dict[str, Any],
        *,
        scheduled_for: datetime,
        now: datetime,
        manual: bool,
    ) -> dict[str, Any]:
        tz = self._tz_obj()
        en = is_english()
        title = str(item.get("title") or "提醒").strip()
        text = str(item.get("text") or title).strip()
        mode = str(item.get("action_mode") or "notify")
        late_sec = max(0.0, (now - scheduled_for).total_seconds())
        late_min = int(late_sec // 60)
        orig_hhmm = _fmt_local_hhmm(scheduled_for, tz)
        late_suffix = ""
        if not manual and late_sec > RECURRING_FIRE_WINDOW_SECONDS:
            late_suffix = f" (scheduled for {orig_hhmm})" if en else f"（原定 {orig_hhmm}）"

        ok = True
        detail = ""
        try:
            if mode == "assistant_prompt":
                if self._prompt_cb is None:
                    raise RuntimeError("主助理未就绪，无法触发助理提示词例程")
                wrapped = _wrap_routine_assistant_prompt(title, text, en)
                disp = (
                    f"⏰ [Routine: {title}]{late_suffix} {text[:160]}"
                    if en
                    else f"⏰ [定时例程：{title}]{late_suffix} {text[:160]}"
                )
                self._prompt_cb(wrapped, disp)
                detail = "已触发主助理执行" if not en else "Dispatched to main assistant"
            else:
                if self._notify_cb is None:
                    raise RuntimeError("提醒通知通道未就绪")
                tag = (
                    f"⏰ **Scheduled Reminder**{late_suffix}"
                    if en
                    else f"⏰ **定时提醒**{late_suffix}"
                )
                if item.get("kind") == "recurring":
                    tag = (
                        f"🔁 **Recurring Reminder · {title}**{late_suffix}"
                        if en
                        else f"🔁 **周期提醒 · {title}**{late_suffix}"
                    )
                    notice = f"{tag}\n{text}" if text != title else tag
                else:
                    notice = f"{tag}：{text}"
                self._notify_cb(notice)
                detail = "已发送零消耗系统提醒" if not en else "Sent zero-token reminder notice"
        except Exception as exc:
            ok = False
            detail = str(exc)[:240]

        hist = {
            "id": f"rh-{uuid.uuid4().hex[:8]}",
            "routine_id": item["id"],
            "title": title,
            "action_mode": mode,
            "triggered_at": _to_iso_utc(now),
            "scheduled_for": _to_iso_utc(scheduled_for),
            "manual": bool(manual),
            "late_minutes": late_min,
            "status": "ok" if ok else "error",
            "detail": detail,
        }

        with self._lock:
            for r in self._routines:
                if r.get("id") == item["id"]:
                    r["last_run_at"] = _to_iso_utc(now)
                    r["last_status"] = ("manual_ok" if manual else "ok") if ok else "error"
                    r["last_detail"] = detail
                    r["run_count"] = int(r.get("run_count") or 0) + 1
                    break
            self._history.append(hist)
            self._save_locked()
        return hist
