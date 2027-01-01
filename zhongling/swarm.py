"""Fast, battle-tested ACP Swarm Manager for Zhongling (钟灵).

Directly owns `agy acp --stdio --process-per-session --dangerously-skip-permissions`
and maintains an in-memory conversation timeline (`messages: list[ChatMessage]`)
for every managed session so user input appears at 0ms and assistant chunks
stream live with zero lag.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from concurrent.futures import Future
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import psutil

from .config import (
    AGY_BRAIN_DIR,
    DATA_DIR,
    DEFAULT_AVAILABLE_MODELS,
    DEFAULT_AVAILABLE_MODES,
    get_neutral_worker_cwd,
    image_ext_for_mime,
    sniff_image_mime,
)
from .engine_base import (
    EngineCapabilities,
    build_rollback_replay_context,
    engine_capabilities_for,
    engine_spec_for,
    expand_rollback_context_messages,
    parse_rollback_context_block,
    resolve_whitelisted_cli,
    strip_rollback_context,
    validate_cli_binary,
)
from .engine_settings import EngineSecretStore
from .group_turns import GroupTurn, GroupTurnRequest, WorkerBusy
from .models import ChatMessage, DiscoveredSession, ManagedRecord, SwarmWorkerState
from .store import ManagedStore
from .uploads import format_files_prompt_block, resolve_session_files

INTERNAL_MARKER = "[ZHONGLING_INTERNAL]"
_EFFORT_CONFIG_IDS = ("thought_level", "reasoning_effort", "effort", "thinking_level")
_LEGACY_EFFORT_SUFFIXES = ("-xhigh", "-high", "-medium", "-low")


def split_legacy_model_effort(
    model_id: str | None,
    available_model_ids: set[str] | None = None,
) -> tuple[str | None, str | None]:
    """Split legacy suffixed agy model IDs (e.g. 'gemini-4-neon-high') into (base_model, effort)
    when the engine exposes base models via ACP configOptions instead of suffixed model IDs."""
    raw = str(model_id or "").strip()
    if not raw:
        return None, None
    avail = available_model_ids or set()
    if avail and raw in avail:
        return raw, None
    low = raw.lower()
    for suffix in _LEGACY_EFFORT_SUFFIXES:
        if low.endswith(suffix) and len(raw) > len(suffix):
            base = raw[: -len(suffix)]
            effort = suffix[1:]
            if not avail or base in avail:
                return base, effort
    return raw, None
_USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
_WIN_PATH_RE = re.compile(r"(?:^|[\s\"'`(\[=,:;])([A-Za-z]:[\\/][^\"'\r\n\t<>|*?]+)")
_POSIX_PATH_RE = re.compile(
    r"(?:^|[\s\"'`(\[=,:;])(/(?:Users|home|Volumes|opt|srv|workspace|workspaces|projects|mnt|data)/[^\"'\s\r\n\t<>|*?]+)"
)


def _find_candidate_paths(text: str) -> list[str]:
    if not text:
        return []
    out = _WIN_PATH_RE.findall(text)
    out.extend(_POSIX_PATH_RE.findall(text))
    return out
_SUBAGENT_CONTENT_RE = re.compile(r"content=(.+?)(?:\n</SYSTEM_MESSAGE>|$)", re.DOTALL)
_TRANSIENT_ATTEMPT_ERR_RE = re.compile(r"\bapi\s+error\s*\(\s*attempt\s+\d+\s*\)", re.IGNORECASE)
_NONFATAL_INTERNAL_ERR_MARKERS = (
    "no summary returned from generatecontent",
)
_RETRYABLE_RPC_ERR_MARKERS = (
    "session not found",
    "eof",
    "unexpected eof",
    "stream reading error",
    "connection reset",
    "broken pipe",
    "temporarily unavailable",
    "service unavailable",
    "503",
    "timed out",
    "timeout",
    "acp 进程未运行",
    "acp swarm 进程未运行",
)
_DISCONNECT_RPC_ERR_MARKERS = (
    "session not found",
    "acp 进程未运行",
    "acp swarm 进程未运行",
    "acp swarm 服务已关闭",
    "acp 进程已退出",
)


_BOOKKEEPING_TOOL_RE = re.compile(r"^(?:run\s+)?(?:update_steps|task_boundary)(?:\b|:)", re.IGNORECASE)


def _is_bookkeeping_tool(name_or_title: str) -> bool:
    """Checklist / UI-only bookkeeping tools should not demote a final report into progress_logs."""
    s = str(name_or_title or "").strip()
    return bool(s and _BOOKKEEPING_TOOL_RE.match(s))


def _is_nonfatal_internal_error(err_txt: str) -> bool:
    """Return True for internal non-fatal helper errors that must never surface as session failures."""
    low = (err_txt or "").strip().lower()
    if not low:
        return True
    return any(m in low for m in _NONFATAL_INTERNAL_ERR_MARKERS)


def _is_transient_retry_error(err_txt: str) -> bool:
    """Return True for transient network/API retry errors (e.g. attempt 1 EOF)."""
    low = (err_txt or "").strip().lower()
    if not low:
        return False
    if _TRANSIENT_ATTEMPT_ERR_RE.search(low):
        return True
    return any(
        m in low
        for m in (
            "stream reading error",
            "unexpected eof",
            ": eof",
            "connection reset",
            "broken pipe",
            "service unavailable",
            "temporarily unavailable",
        )
    )


def _is_retryable_rpc_error(exc: Exception | str) -> bool:
    low = str(exc or "").strip().lower()
    if not low:
        return False
    if _TRANSIENT_ATTEMPT_ERR_RE.search(low):
        return True
    return any(m in low for m in _RETRYABLE_RPC_ERR_MARKERS)


def _is_disconnect_rpc_error(exc: Exception | str) -> bool:
    low = str(exc or "").strip().lower()
    return any(m in low for m in _DISCONNECT_RPC_ERR_MARKERS)


def _transcript_signature(session_id: str) -> tuple[int, int]:
    tf = AGY_BRAIN_DIR / session_id / ".system_generated" / "logs" / "transcript.jsonl"
    try:
        st = tf.stat()
        return (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return (0, 0)


_TASK_ID_START_RE = re.compile(r"task id:\s*([A-Za-z0-9_-]+/task-\d+)", re.IGNORECASE)
_TASK_ID_FINISHED_RE = re.compile(
    r'Task id "([A-Za-z0-9_-]+/task-\d+)" finished',
    re.IGNORECASE,
)
_TASK_ID_CANCELLED_RE = re.compile(
    r'Task "([A-Za-z0-9_-]+/task-\d+)" cancelled',
    re.IGNORECASE,
)
_TASK_STATUS_RE = re.compile(
    r"Task:\s*([A-Za-z0-9_-]+/task-\d+)\s*\r?\n\s*Status:\s*([A-Za-z_]+)",
    re.IGNORECASE,
)
_TIMER_DESC_RE = re.compile(r"Task Description:\s*Timer:\s*([0-9hms\s]+?)(?:,|\r?\n|$)", re.IGNORECASE)
_CRON_DESC_RE = re.compile(r"Task Description:\s*(?:Cron|Recurring)\b", re.IGNORECASE)
_STILL_RUNNING_RE = re.compile(r"is still running\b", re.IGNORECASE)
_SUBAGENT_START_RE = re.compile(
    r"Created the following subagent:\s*\{.*?\"conversationId\"\s*:\s*\"([A-Za-z0-9_-]+)\"",
    re.DOTALL,
)
_SYSTEM_SENDER_RE = re.compile(r"\bsender=([A-Za-z0-9_/-]+)")
_ALL_STOPPED_MARKER = "all your subagents and background tasks have been stopped"


def _parse_timer_duration_sec(raw: str) -> float:
    """Parse agy schedule timer description like '45m', '1h30m', '90s' into seconds."""
    s = str(raw or "").strip().lower()
    if not s:
        return 0.0
    total = 0.0
    for val_s, unit in re.findall(r"(\d+(?:\.\d+)?)\s*([hms])", s):
        val = float(val_s)
        if unit == "h":
            total += val * 3600.0
        elif unit == "m":
            total += val * 60.0
        elif unit == "s":
            total += val
    if total > 0.0:
        return total
    try:
        return max(0.0, float(s))
    except ValueError:
        return 0.0


def _parse_iso_epoch(ts_str: str) -> float:
    s = str(ts_str or "").strip()
    if not s:
        return 0.0
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s).timestamp()
    except Exception:
        return 0.0


def _inspect_agy_turn_transcript(
    session_id: str,
    *,
    brain_dir: Path | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Inspect the latest user turn in agy's transcript.jsonl to distinguish active waits from stuck turns."""
    base_dir = brain_dir or AGY_BRAIN_DIR
    tf = base_dir / session_id / ".system_generated" / "logs" / "transcript.jsonl"
    empty = {
        "exists": False,
        "last_step_is_final_done": False,
        "transcript_idle_sec": 0.0,
        "current_cycle_running_tasks": [],
        "current_cycle_running_subagents": [],
        "stale_unfinished_tasks": [],
    }
    try:
        st = tf.stat()
    except OSError:
        return empty

    now = time.time() if now_ts is None else float(now_ts)
    idle_sec = max(0.0, now - float(st.st_mtime))
    try:
        raw_bytes = tf.read_bytes()
    except OSError:
        return empty

    # Read at most the tail 512 KB for speed on giant sessions
    if len(raw_bytes) > 512 * 1024:
        raw_bytes = raw_bytes[-512 * 1024 :]
        nl = raw_bytes.find(b"\n")
        if nl >= 0:
            raw_bytes = raw_bytes[nl + 1 :]

    steps: list[dict[str, Any]] = []
    for line in raw_bytes.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if isinstance(obj, dict):
            steps.append(obj)

    if not steps:
        return {**empty, "exists": True, "transcript_idle_sec": idle_sec}

    # Slice to the current user turn (from the last USER_INPUT onward)
    last_user_idx = 0
    for idx, obj in enumerate(steps):
        if obj.get("type") == "USER_INPUT" or obj.get("source") == "USER":
            last_user_idx = idx
    turn_steps = steps[last_user_idx:]

    last_step = turn_steps[-1]
    last_step_is_final_done = (
        last_step.get("type") == "PLANNER_RESPONSE"
        and str(last_step.get("status") or "").upper() == "DONE"
        and not (last_step.get("tool_calls") or [])
    )

    last_wakeup_idx = 0
    # task_id -> metadata dict: {idx, created_ts, kind, duration_sec, max_iterations, fire_count, alive_idx, alive_ts}
    started_tasks: dict[str, dict[str, Any]] = {}
    completed_tasks: dict[str, int] = {}
    started_subagents: dict[str, tuple[int, float]] = {}
    completed_subagents: dict[str, int] = {}
    # Queue of pending `schedule` tool calls from the latest PLANNER_RESPONSE to enrich GENERIC task metadata
    pending_schedules: list[dict[str, Any]] = []

    for idx, obj in enumerate(turn_steps):
        otype = str(obj.get("type") or "")
        osrc = str(obj.get("source") or "")
        ostatus = str(obj.get("status") or "").upper()
        content = str(obj.get("content") or "")
        created_ts = _parse_iso_epoch(str(obj.get("created_at") or ""))

        if otype in ("SYSTEM_MESSAGE", "USER_INPUT") or osrc in ("SYSTEM", "USER"):
            last_wakeup_idx = idx
            if content:
                if _ALL_STOPPED_MARKER in content.lower():
                    for tid in list(started_tasks.keys()):
                        completed_tasks[tid] = idx
                    for sub_id in list(started_subagents.keys()):
                        completed_subagents[sub_id] = idx
                is_still_running_msg = bool(_STILL_RUNNING_RE.search(content))
                for m in _TASK_ID_FINISHED_RE.finditer(content):
                    tid = m.group(1)
                    if tid:
                        completed_tasks[tid] = idx
                for m in _SYSTEM_SENDER_RE.finditer(content):
                    sender = m.group(1)
                    if sender in started_subagents:
                        completed_subagents[sender] = idx
                    elif sender in started_tasks:
                        tmeta = started_tasks[sender]
                        if is_still_running_msg:
                            # NotificationTimeoutSeconds heartbeat ("Background command is still running after Ns")
                            tmeta["alive_idx"] = idx
                            tmeta["alive_ts"] = created_ts or now
                        elif tmeta.get("kind") == "cron":
                            # Recurring cron job stays active across firings until MaxIterations or explicit cancel
                            tmeta["fire_count"] = int(tmeta.get("fire_count") or 0) + 1
                            tmeta["alive_idx"] = idx
                            tmeta["alive_ts"] = created_ts or now
                            max_it = int(tmeta.get("max_iterations") or 0)
                            if max_it > 0 and tmeta["fire_count"] >= max_it:
                                completed_tasks[sender] = idx
                        else:
                            completed_tasks[sender] = idx
        elif otype == "PLANNER_RESPONSE":
            pending_schedules = []
            for tc in obj.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                tname = str(tc.get("name") or "").strip()
                targs = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                if tname == "schedule":
                    cron_expr = str(_unquote_arg(targs.get("CronExpression") or "")).strip()
                    dur_raw = str(_unquote_arg(targs.get("DurationSeconds") or "")).strip()
                    max_it_raw = str(_unquote_arg(targs.get("MaxIterations") or "")).strip()
                    try:
                        dur_sec = max(0.0, float(dur_raw)) if dur_raw else 0.0
                    except ValueError:
                        dur_sec = 0.0
                    try:
                        max_it = max(0, int(float(max_it_raw))) if max_it_raw else 0
                    except ValueError:
                        max_it = 0
                    pending_schedules.append(
                        {
                            "kind": "cron" if cron_expr else "timer",
                            "duration_sec": dur_sec,
                            "max_iterations": max_it,
                        }
                    )
                elif tname == "send_message":
                    recip = str(_unquote_arg(targs.get("Recipient") or "")).strip()
                    if recip and "/" not in recip:
                        started_subagents[recip] = (idx, created_ts)
                elif tname == "manage_subagents":
                    action = str(_unquote_arg(targs.get("Action") or "")).strip().lower()
                    if action == "kill_all":
                        for sub_id in list(started_subagents.keys()):
                            completed_subagents[sub_id] = idx
                    elif action == "kill":
                        raw_ids = targs.get("ConversationIds")
                        if isinstance(raw_ids, list):
                            for cid in raw_ids:
                                cid_s = str(_unquote_arg(cid)).strip()
                                if cid_s:
                                    completed_subagents[cid_s] = idx
                        elif isinstance(raw_ids, str):
                            for cid_s in re.findall(r"[0-9a-f]{8}-[0-9a-f-]{27}", raw_ids, re.IGNORECASE):
                                completed_subagents[cid_s] = idx
        elif otype == "GENERIC" and content:
            if ostatus == "RUNNING":
                m = _TASK_ID_START_RE.search(content)
                if m:
                    tid = m.group(1)
                    kind = "command"
                    dur_sec = 0.0
                    max_it = 0
                    tm = _TIMER_DESC_RE.search(content)
                    if _CRON_DESC_RE.search(content):
                        kind = "cron"
                        for p_i, ps in enumerate(pending_schedules):
                            if ps.get("kind") == "cron":
                                max_it = int(ps.get("max_iterations") or 0)
                                pending_schedules.pop(p_i)
                                break
                    elif tm:
                        kind = "timer"
                        dur_sec = _parse_timer_duration_sec(tm.group(1))
                        for p_i, ps in enumerate(pending_schedules):
                            if ps.get("kind") == "timer":
                                if float(ps.get("duration_sec") or 0.0) > 0:
                                    dur_sec = float(ps["duration_sec"])
                                pending_schedules.pop(p_i)
                                break
                    started_tasks[tid] = {
                        "idx": idx,
                        "created_ts": created_ts,
                        "kind": kind,
                        "duration_sec": dur_sec,
                        "max_iterations": max_it,
                        "fire_count": 0,
                        "alive_idx": idx,
                        "alive_ts": created_ts,
                    }
            else:
                for cm in _TASK_ID_CANCELLED_RE.finditer(content):
                    completed_tasks[cm.group(1)] = idx
                for sm_st in _TASK_STATUS_RE.finditer(content):
                    tid_st, st_val = sm_st.group(1), sm_st.group(2).upper()
                    if st_val == "RUNNING":
                        if tid_st in started_tasks:
                            started_tasks[tid_st]["alive_idx"] = idx
                            started_tasks[tid_st]["alive_ts"] = created_ts or now
                        else:
                            started_tasks[tid_st] = {
                                "idx": idx,
                                "created_ts": created_ts,
                                "kind": "command",
                                "duration_sec": 0.0,
                                "max_iterations": 0,
                                "fire_count": 0,
                                "alive_idx": idx,
                                "alive_ts": created_ts or now,
                            }
                    elif st_val in ("DONE", "COMPLETED", "FAILED", "CANCELLED", "CANCELED", "ERROR"):
                        completed_tasks[tid_st] = idx
            # Async subagent launch returns GENERIC with status=DONE and JSON conversationId
            for sm in _SUBAGENT_START_RE.finditer(content):
                sub_id = sm.group(1)
                if sub_id:
                    started_subagents[sub_id] = (idx, created_ts)

    current_cycle: list[str] = []
    stale_tasks: list[tuple[str, float]] = []
    for tid, tmeta in started_tasks.items():
        s_idx = int(tmeta["idx"])
        created_ts = float(tmeta.get("created_ts") or 0.0)
        kind = str(tmeta.get("kind") or "command")
        if completed_tasks.get(tid, -1) >= s_idx:
            continue
        if kind == "cron":
            # Active recurring cron schedules are never stale
            current_cycle.append(tid)
            continue
        age_sec = max(0.0, now - created_ts) if created_ts > 0 else idle_sec
        if kind == "timer":
            dur_sec = float(tmeta.get("duration_sec") or 0.0)
            if s_idx > last_wakeup_idx or (dur_sec > 0.0 and age_sec < dur_sec + 180.0):
                current_cycle.append(tid)
            else:
                stale_tasks.append((tid, age_sec))
            continue

        # Background command task: check current cycle, recent manage_task/heartbeat proof, or live task log mtime
        alive_idx = int(tmeta.get("alive_idx") or s_idx)
        alive_ts = float(tmeta.get("alive_ts") or created_ts)
        task_short = tid.split("/")[-1]
        task_log = base_dir / session_id / ".system_generated" / "tasks" / f"{task_short}.log"
        log_idle_sec: float | None = None
        try:
            log_idle_sec = max(0.0, now - float(task_log.stat().st_mtime))
        except OSError:
            log_idle_sec = None

        alive_recently = alive_idx > last_wakeup_idx or (
            alive_idx >= last_wakeup_idx and (alive_ts <= 0.0 or (now - alive_ts) < 600.0)
        )
        if s_idx > last_wakeup_idx or alive_recently or (log_idle_sec is not None and log_idle_sec < 300.0):
            current_cycle.append(tid)
        else:
            effective_age = max(age_sec, log_idle_sec) if log_idle_sec is not None else age_sec
            stale_tasks.append((tid, effective_age))

    current_subagents: list[str] = []
    for sub_id, (s_idx, created_ts) in started_subagents.items():
        if completed_subagents.get(sub_id, -1) >= s_idx:
            continue
        age_sec = max(0.0, now - created_ts) if created_ts > 0 else idle_sec
        child_tf = base_dir / sub_id / ".system_generated" / "logs" / "transcript.jsonl"
        child_idle_sec: float | None = None
        try:
            child_idle_sec = max(0.0, now - float(child_tf.stat().st_mtime))
        except OSError:
            child_idle_sec = None
        # Subagents launched after the last wakeup (or still recently active / sibling fan-out) are active waits!
        if s_idx > last_wakeup_idx or (child_idle_sec is not None and child_idle_sec < 300.0) or age_sec < 300.0:
            current_subagents.append(sub_id)
        else:
            effective_age = max(age_sec, child_idle_sec) if child_idle_sec is not None else age_sec
            stale_tasks.append((f"subagent:{sub_id}", effective_age))

    return {
        "exists": True,
        "last_step_is_final_done": last_step_is_final_done,
        "transcript_idle_sec": idle_sec,
        "current_cycle_running_tasks": current_cycle,
        "current_cycle_running_subagents": current_subagents,
        "stale_unfinished_tasks": stale_tasks,
    }


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _ts_to_iso(ts: float) -> str:
    if ts <= 0:
        return ""
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _find_agy_exe() -> str:
    found = shutil.which("agy") or shutil.which("agy.exe")
    if found:
        return found
    fallback = Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe"
    if fallback.exists():
        return str(fallback)
    return "agy"


def _find_opencode_exe() -> str | None:
    for candidate in ("opencode.exe", "opencode", "opencode.cmd", "opencode.bat"):
        found = shutil.which(candidate)
        if found:
            return found
    user_home = Path.home()
    if os.name == "nt":
        local_app_data = Path(os.environ.get("LOCALAPPDATA", ""))
        app_data = Path(os.environ.get("APPDATA", ""))
        for candidate in (
            user_home / ".opencode" / "bin" / "opencode.exe",
            user_home / ".bun" / "bin" / "opencode.exe",
            local_app_data / "Programs" / "opencode" / "opencode.exe",
            app_data / "npm" / "opencode.cmd",
        ):
            if candidate.is_file():
                return str(candidate)
    else:
        for candidate in (
            user_home / ".opencode" / "bin" / "opencode",
            user_home / ".bun" / "bin" / "opencode",
            user_home / ".local" / "bin" / "opencode",
            user_home / ".npm-global" / "bin" / "opencode",
            Path("/opt/homebrew/bin/opencode"),
            Path("/usr/local/bin/opencode"),
        ):
            if candidate.is_file():
                return str(candidate)
    return None


def _build_opencode_cli_command(exe: str, *args: str, windows: bool | None = None) -> list[str]:
    use_windows = os.name == "nt" if windows is None else windows
    if use_windows and exe.lower().endswith((".cmd", ".bat")):
        comspec = os.environ.get("COMSPEC", "cmd.exe")
        # Pass exe and args as separate argv items so Python's list2cmdline never escapes inner quotes into \"...\"
        return [comspec, "/d", "/c", exe, *args]
    return [exe, *args]


def _build_opencode_acp_command(exe: str, windows: bool | None = None) -> list[str]:
    return _build_opencode_cli_command(exe, "acp", windows=windows)


def find_kiro_exe() -> str | None:
    """Locate local kiro-cli binary across PATH and common install directories."""
    for candidate in ("kiro-cli.exe", "kiro-cli", "kiro-cli.cmd", "kiro-cli.bat"):
        found = shutil.which(candidate)
        if found:
            return found
    user_home = Path.home()
    if os.name == "nt":
        local_app_data = Path(os.environ.get("LOCALAPPDATA", ""))
        app_data = Path(os.environ.get("APPDATA", ""))
        for candidate in (
            user_home / ".local" / "bin" / "kiro-cli.exe",
            user_home / ".kiro" / "bin" / "kiro-cli.exe",
            local_app_data / "Programs" / "kiro-cli" / "kiro-cli.exe",
            local_app_data / "kiro" / "bin" / "kiro-cli.exe",
            app_data / "npm" / "kiro-cli.cmd",
        ):
            if candidate.is_file():
                return str(candidate)
    else:
        for candidate in (
            user_home / ".local" / "bin" / "kiro-cli",
            user_home / ".kiro" / "bin" / "kiro-cli",
            Path("/opt/homebrew/bin/kiro-cli"),
            Path("/usr/local/bin/kiro-cli"),
        ):
            if candidate.is_file():
                return str(candidate)
    return None


_find_kiro_exe = find_kiro_exe


def _build_kiro_acp_command(exe: str, windows: bool | None = None) -> list[str]:
    return _build_opencode_cli_command(exe, "acp", windows=windows)


def _kiro_models_cache_path(cache_path: Path | None = None) -> Path:
    return cache_path if cache_path is not None else (DATA_DIR / "kiro_models_cache.json")


def load_kiro_models_cache(cache_path: Path | None = None) -> list[dict[str, str]]:
    return load_opencode_models_cache(cache_path=_kiro_models_cache_path(cache_path))


def save_kiro_models_cache(models: list[dict[str, str]], cache_path: Path | None = None) -> None:
    save_opencode_models_cache(models, cache_path=_kiro_models_cache_path(cache_path))


_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_OPENCODE_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._:@/+=-]+$")


def _opencode_models_cache_path(cache_path: Path | None = None) -> Path:
    return cache_path if cache_path is not None else (DATA_DIR / "opencode_models_cache.json")


def parse_opencode_models_output(raw: str) -> list[dict[str, str]]:
    """Parse stdout from `opencode models` into [{id, name}, ...] catalog entries."""
    if not raw:
        return []
    seen: set[str] = set()
    models: list[dict[str, str]] = []
    for line in raw.splitlines():
        cleaned = _ANSI_ESCAPE_RE.sub("", line).strip()
        if not cleaned or cleaned.startswith("#"):
            continue
        low = cleaned.lower()
        if low.startswith(("http://", "https://", "error", "warn", "info", "[")):
            continue
        parts = cleaned.split()
        if not parts:
            continue
        mid = parts[0].strip()
        if mid.startswith("/") or mid.endswith("/") or "//" in mid:
            continue
        if not _OPENCODE_MODEL_ID_RE.match(mid):
            continue
        if mid in seen:
            continue
        seen.add(mid)
        models.append({"id": mid, "name": mid})
    return models


def load_opencode_models_cache(cache_path: Path | None = None) -> list[dict[str, str]]:
    """Load persisted OpenCode model catalog from disk (returns [] on missing/corrupt file)."""
    path = _opencode_models_cache_path(cache_path)
    try:
        if not path.is_file():
            return []
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    raw_models = payload.get("models") if isinstance(payload, dict) else payload
    if not isinstance(raw_models, list):
        return []
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for item in raw_models:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id") or "").strip()
        if not mid or mid in seen:
            continue
        seen.add(mid)
        name = str(item.get("name") or mid).strip() or mid
        out.append({"id": mid, "name": name})
    return out


def save_opencode_models_cache(models: list[dict[str, str]], cache_path: Path | None = None) -> None:
    """Atomically persist OpenCode model catalog to disk."""
    if not models:
        return
    clean: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in models:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id") or "").strip()
        if not mid or mid in seen:
            continue
        seen.add(mid)
        clean.append({"id": mid, "name": str(item.get("name") or mid).strip() or mid})
    if not clean:
        return
    path = _opencode_models_cache_path(cache_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"updated_at": _utc_now_iso(), "models": clean}
        tmp = path.with_suffix(f".{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


def probe_opencode_models_cli(
    timeout: float = 8.0,
    *,
    cache_path: Path | None = None,
    write_cache: bool = True,
    existing_models: list[dict[str, str]] | None = None,
    env: dict[str, str] | None = None,
    prefer_standalone: bool = False,
) -> list[dict[str, str]]:
    """Run `opencode models` with short timeout & no console window; silently returns [] on failure.

    When custom providers are injected via `OPENCODE_CONFIG_CONTENT` (or `prefer_standalone=True`),
    tries `opencode models --standalone` first so OpenCode v2+ evaluates our child env instead of
    talking to an unrelated background service, and seamlessly falls back to `opencode models`
    for older OpenCode CLIs that do not recognize `--standalone`.
    """
    exe = _find_opencode_exe()
    if not exe:
        return []
    use_standalone = bool(prefer_standalone or (env and env.get("OPENCODE_CONFIG_CONTENT")))
    arg_sets: list[tuple[str, ...]] = [("models", "--standalone"), ("models",)] if use_standalone else [("models",)]
    eff_timeout = max(15.0, float(timeout or 8.0)) if use_standalone else max(1.0, float(timeout or 8.0))
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "cwd": str(get_neutral_worker_cwd()),
        "timeout": eff_timeout,
    }
    if env is not None:
        kwargs["env"] = env
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kwargs["start_new_session"] = True
    proc = None
    for args in arg_sets:
        cmd = _build_opencode_cli_command(exe, *args)
        try:
            attempt = subprocess.run(cmd, **kwargs)
        except Exception:
            attempt = None
        if attempt is not None and attempt.returncode == 0:
            proc = attempt
            break
    if proc is None or proc.returncode != 0:
        return []
    parsed = parse_opencode_models_output(proc.stdout or "")
    if not parsed:
        return []
    # Preserve friendlier ACP display names when available for matching model IDs
    known_names: dict[str, str] = {}
    for item in (existing_models or load_opencode_models_cache(cache_path)):
        if isinstance(item, dict):
            mid = str(item.get("id") or "").strip()
            name = str(item.get("name") or "").strip()
            if mid and name and name != mid:
                known_names[mid] = name
    if known_names:
        for item in parsed:
            friendly = known_names.get(item["id"])
            if friendly:
                item["name"] = friendly
    if write_cache:
        save_opencode_models_cache(parsed, cache_path=cache_path)
    return parsed


def _clean_user_text(raw: str) -> str:
    if not raw:
        return ""
    m = _USER_REQ_RE.search(raw)
    if m:
        return strip_rollback_context(m.group(1).strip())
    cleaned = re.sub(r"<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>", "", raw, flags=re.DOTALL)
    cleaned = re.sub(r"<USER_SETTINGS_CHANGE>.*?</USER_SETTINGS_CHANGE>", "", cleaned, flags=re.DOTALL)
    return strip_rollback_context(cleaned.strip())


def _unquote_arg(val: Any) -> Any:
    if isinstance(val, str):
        s = val.strip()
        if (s.startswith('"') and s.endswith('"')) or (s.startswith("[") and s.endswith("]")) or (s.startswith("{") and s.endswith("}")):
            try:
                return json.loads(s)
            except Exception:
                return val
    return val


def _extract_subagent_prompt(raw: str) -> str:
    """Extract readable task brief from a subagent SYSTEM_MESSAGE when no USER_INPUT exists."""
    if not raw:
        return ""
    m = _SUBAGENT_CONTENT_RE.search(raw)
    if m:
        txt = m.group(1).strip()
        # Strip noisy boilerplate prefix if present
        txt = re.sub(r"^\[Message\][^\n]*?content=", "", txt).strip()
        if txt:
            return txt
    cleaned = re.sub(r"</?SYSTEM_MESSAGE>", "", raw).strip()
    cleaned = re.sub(
        r"^The following is a\s+not actually sent by the user\.[^\n]*\n?",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    return cleaned


def _extract_workspace_from_paths(paths: list[str]) -> str:
    counts: dict[str, int] = {}
    for raw in paths:
        if not raw or "\\n" in raw or "\\r" in raw or "\\t" in raw:
            continue
        cleaned = raw.strip().rstrip("\\/.,;:)]}")
        if len(cleaned) > 200:
            continue
        low = cleaned.replace("\\", "/").lower()
        if any(
            skip in low
            for skip in (
                "/.gemini/",
                "/appdata/",
                "/windows/",
                "/program files",
                "/temp/",
                "/tmp/",
                "/.codex/",
                "/library/",
                "/var/folders/",
                "/system/",
                "/applications/",
                "/node_modules/",
            )
        ):
            continue

        root = ""
        if len(cleaned) >= 3 and cleaned[0].isalpha() and cleaned[1] == ":" and cleaned[2] in ("\\", "/"):
            norm = cleaned.replace("/", "\\")
            parts = [p for p in norm.split("\\") if p]
            if len(parts) < 2:
                continue
            if parts[1].lower() == "users":
                if len(parts) < 4:
                    continue
                root = "\\".join(parts[:4])
            else:
                root = "\\".join(parts[:2])
        elif cleaned.startswith("/"):
            parts = [p for p in cleaned.split("/") if p]
            if len(parts) < 2:
                continue
            top = parts[0].lower()
            if top in ("users", "home", "volumes"):
                if len(parts) < 3:
                    continue
                # e.g. /Users/alice/Swarmunity or /Users/alice/Projects/foo (prefer 3rd segment; if container dir, 4th)
                if len(parts) >= 4 and parts[2].lower() in ("projects", "work", "workspace", "workspaces", "code", "dev", "src", "repos", "github", "documents", "desktop"):
                    root = "/" + "/".join(parts[:4])
                else:
                    root = "/" + "/".join(parts[:3])
            else:
                root = "/" + "/".join(parts[:2])
        else:
            continue

        try:
            if not Path(root).is_dir():
                continue
        except OSError:
            continue
        counts[root] = counts.get(root, 0) + 1
    if not counts:
        return ""
    return max(counts.items(), key=lambda kv: kv[1])[0]


def preview_agy_session(session_id: str, limit: int = 30) -> dict[str, Any]:
    """Read-only inspection of ANY local agy session (managed or unmanaged) without waking or adopting it."""
    tf = AGY_BRAIN_DIR / session_id / ".system_generated" / "logs" / "transcript.jsonl"
    try:
        exists = tf.exists()
    except OSError:
        exists = False
    if not exists:
        raise FileNotFoundError(f"未找到 agy 会话记录：{session_id}")

    try:
        raw_lines = tf.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        raise RuntimeError(f"读取会话记录失败：{exc}") from exc

    msgs = load_messages_from_transcript(session_id, limit=max(limit, 80))
    paths: list[str] = []
    sys_task = ""
    has_user_input = False

    for line in raw_lines:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        st = str(obj.get("type") or "")
        c = str(obj.get("content") or "")
        if st == "USER_INPUT":
            has_user_input = True
            for m in _find_candidate_paths(_clean_user_text(c)):
                paths.append(m)
        elif st == "SYSTEM_MESSAGE" and not sys_task and not has_user_input:
            extracted = _extract_subagent_prompt(c)
            if extracted:
                sys_task = extracted
            for m in _find_candidate_paths(c):
                paths.append(m)
        elif st == "PLANNER_RESPONSE":
            for tc in obj.get("tool_calls") or []:
                for v in (tc.get("args") or {}).values():
                    for m in _find_candidate_paths(str(_unquote_arg(v))):
                        paths.append(m)

    is_subagent = (not has_user_input) and bool(sys_task)
    if is_subagent and not any(m.role == "user" for m in msgs):
        msgs.insert(
            0,
            ChatMessage(
                id="sys-task",
                role="user",
                text=f"[子Agent任务] {sys_task[:1200]}",
                created_at="",
            ),
        )

    cwd = _extract_workspace_from_paths(paths)
    project = Path(cwd).name if cwd else "未归类"
    first_u = next((m.text for m in msgs if m.role == "user" and m.text), "")
    last_a = next((m.text for m in reversed(msgs) if m.role == "assistant" and m.text), "")
    one = " ".join((first_u or last_a).splitlines()).strip()
    title = (one[:48] + "…") if len(one) > 48 else (one or f"会话 {session_id[:8]}")

    sliced = msgs[-limit:] if limit > 0 else msgs
    return {
        "session_id": session_id,
        "engine": "agy",
        "title": title,
        "project": project,
        "cwd": cwd,
        "is_subagent": is_subagent,
        "step_count": len(raw_lines),
        "message_count": len(msgs),
        "first_user": first_u[:500],
        "last_assistant": last_a[:800],
        "messages": [m.model_dump() for m in sliced],
    }


def _hydrate_truncated_contents(tf_full: Path, needed_lines: dict[int, int]) -> dict[int, str]:
    """Read ONLY the specific truncated lines from transcript_full.jsonl (streaming, zero full-file parse)."""
    if not needed_lines or not tf_full.is_file():
        return {}
    out: dict[int, str] = {}
    want_steps = {step: idx for idx, step in needed_lines.items()}
    max_idx = max(needed_lines.keys())
    try:
        with tf_full.open("r", encoding="utf-8", errors="replace") as fp:
            for idx, raw in enumerate(fp):
                if idx in needed_lines:
                    try:
                        obj = json.loads(raw)
                        if int(obj.get("step_index") or 0) == needed_lines[idx]:
                            out[idx] = str(obj.get("content") or "")
                    except json.JSONDecodeError:
                        pass
                if idx >= max_idx and len(out) == len(needed_lines):
                    break
        # Fallback if compact/full line numbers ever drifted: match remaining by step_index
        if len(out) < len(needed_lines):
            missing_steps = {step for idx, step in needed_lines.items() if idx not in out}
            with tf_full.open("r", encoding="utf-8", errors="replace") as fp:
                for raw in fp:
                    if '"content"' not in raw:
                        continue
                    try:
                        obj = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    st = int(obj.get("step_index") or 0)
                    if st in missing_steps:
                        out[want_steps[st]] = str(obj.get("content") or "")
                        missing_steps.discard(st)
                        if not missing_steps:
                            break
    except OSError:
        pass
    return out


def load_messages_from_transcript(session_id: str, limit: int = 80) -> list[ChatMessage]:
    """Load clean human/assistant conversation turns from local transcript.jsonl (hydrating truncated content from transcript_full.jsonl)."""
    logs_dir = AGY_BRAIN_DIR / session_id / ".system_generated" / "logs"
    tf = logs_dir / "transcript.jsonl"
    tf_full = logs_dir / "transcript_full.jsonl"
    try:
        if not tf.exists():
            return []
        lines = tf.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []

    parsed_rows: list[tuple[int, dict[str, Any]]] = []
    needed_full: dict[int, int] = {}
    for idx, raw_line in enumerate(lines):
        s_line = raw_line.strip()
        if not s_line:
            continue
        try:
            obj = json.loads(s_line)
        except json.JSONDecodeError:
            continue
        parsed_rows.append((idx, obj))
        stype = str(obj.get("type") or "")
        if stype in ("USER_INPUT", "PLANNER_RESPONSE"):
            tfields = obj.get("truncated_fields") or []
            raw_c = str(obj.get("content") or "")
            if ("content" in tfields) or ("<truncated " in raw_c):
                needed_full[idx] = int(obj.get("step_index") or 0)

    hydrated = _hydrate_truncated_contents(tf_full, needed_full) if needed_full else {}

    messages: list[ChatMessage] = []
    cur_assistant: ChatMessage | None = None
    cur_text_is_progress: bool = False
    pending_errors: list[ChatMessage] = []

    def _flush_pending_errors() -> None:
        nonlocal cur_assistant, cur_text_is_progress
        if not pending_errors:
            return
        # Surface only the final unrecovered error of a genuinely failed turn.
        last_err = pending_errors[-1]
        pending_errors.clear()
        cur_assistant = None
        cur_text_is_progress = False
        messages.append(last_err)

    for idx, obj in parsed_rows:
        stype = str(obj.get("type") or "")
        status = str(obj.get("status") or "").upper()
        created_at = str(obj.get("created_at") or "")
        step_idx = int(obj.get("step_index") or 0)
        raw_content = hydrated.get(idx, str(obj.get("content") or ""))

        if stype == "USER_INPUT":
            _flush_pending_errors()
            cur_assistant = None
            cur_text_is_progress = False
            m_req = _USER_REQ_RE.search(raw_content)
            inner_raw = m_req.group(1).strip() if m_req else raw_content
            if "<ROLLBACK_CONTEXT>" in inner_raw:
                restored_hist, clean_tail = parse_rollback_context_block(inner_raw)
                if restored_hist and not messages:
                    messages.extend(restored_hist)
                text = _clean_user_text(clean_tail)
            else:
                text = _clean_user_text(raw_content)
            if text:
                messages.append(
                    ChatMessage(
                        id=f"tr-{step_idx}",
                        role="user",
                        text=text,
                        created_at=created_at,
                    )
                )
        elif stype == "PLANNER_RESPONSE":
            text = raw_content.strip()
            thinking = str(obj.get("thinking") or "").strip()
            tcs = []
            has_work_tcs = False
            for tc in obj.get("tool_calls") or []:
                tname = str(tc.get("name") or "tool")
                if not _is_bookkeeping_tool(tname):
                    has_work_tcs = True
                targs = tc.get("args") or {}
                hint = ""
                for k in ("Path", "CommandLine", "toolSummary", "Description", "Action"):
                    if k in targs and targs[k]:
                        hint = str(_unquote_arg(targs[k]))[:70]
                        break
                tcs.append(
                    {
                        "id": f"tc-{step_idx}-{len(tcs)}",
                        "title": f"{tname}: {hint}" if hint else tname,
                        "status": "completed",
                    }
                )

            if status == "ERROR" and obj.get("error") and not text and not tcs:
                err_txt = str(obj.get("error") or "").strip()
                if err_txt and not _is_nonfatal_internal_error(err_txt):
                    pending_errors.append(
                        ChatMessage(
                            id=f"tr-err-{step_idx}",
                            role="error",
                            text=err_txt,
                            created_at=created_at,
                        )
                    )
                continue

            # Any subsequent successful PLANNER_RESPONSE proves earlier transient retry/EOF errors recovered.
            if text or tcs or thinking or status == "DONE":
                pending_errors.clear()

            if cur_assistant is None:
                cur_assistant = ChatMessage(
                    id=f"tr-{step_idx}",
                    role="assistant",
                    text=text,
                    thinking=thinking[:600],
                    tools=tcs,
                    created_at=created_at,
                )
                cur_text_is_progress = bool(text and has_work_tcs)
                messages.append(cur_assistant)
            else:
                if has_work_tcs:
                    # Any earlier narration followed by further real work tool calls is genuine intermediate progress.
                    if cur_assistant.text:
                        cur_assistant.progress_logs.append(cur_assistant.text)
                        cur_assistant.text = ""
                        cur_text_is_progress = False
                if tcs:
                    cur_assistant.tools.extend(tcs)
                if text:
                    if has_work_tcs:
                        cur_assistant.text = text
                        cur_text_is_progress = True
                    elif cur_assistant.text:
                        is_short_bridge_before_full_report = (
                            len(cur_assistant.text) <= 160
                            and len(text) >= max(80, int(len(cur_assistant.text) * 1.5))
                        )
                        if cur_text_is_progress or is_short_bridge_before_full_report:
                            cur_assistant.progress_logs.append(cur_assistant.text)
                            cur_assistant.text = text
                            cur_text_is_progress = False
                        else:
                            # Consecutive tool-less replies where earlier text is already a substantial report
                            # (e.g. main report + trailing short background-task/update_steps ack): keep both in final text!
                            cur_assistant.text = f"{cur_assistant.text}\n\n{text}"
                    else:
                        cur_assistant.text = text
                        cur_text_is_progress = False
                if thinking and not cur_assistant.thinking:
                    cur_assistant.thinking = thinking[:600]
                if created_at:
                    cur_assistant.created_at = created_at
        elif stype == "ERROR_MESSAGE":
            err_txt = str(obj.get("error") or raw_content).strip()
            if err_txt and not _is_nonfatal_internal_error(err_txt):
                pending_errors.append(
                    ChatMessage(
                        id=f"tr-err-{step_idx}",
                        role="error",
                        text=err_txt,
                        created_at=created_at,
                    )
                )
        # Note: GENERIC steps with obj.get("error") are tool-call / internal helper errors
        # (e.g. "file does not exist", "no edits were applied", "no summary returned from GenerateContent")
        # handled inside the agent loop, never top-level conversation errors.

    _flush_pending_errors()
    return messages[-limit:]


_IDLE_SHELL_NAMES = {"conhost.exe", "openconsole.exe", "cmd.exe", "powershell.exe", "pwsh.exe"}


def _parse_iso_ts(ts_str: str | None) -> float:
    if not ts_str:
        return 0.0
    try:
        s = ts_str.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s).timestamp()
    except Exception:
        return 0.0


def _scan_external_agy_processes(exclude_pids: set[int]) -> list[dict[str, Any]]:
    """On-demand scan of external agy.exe terminal processes (excluding Zhongling's own ACP tree)."""
    procs: list[dict[str, Any]] = []
    for p in psutil.process_iter(["pid", "name", "create_time"]):
        try:
            name = (p.info.get("name") or "").lower()
            if name not in ("agy.exe", "agy"):
                continue
            pid = int(p.info["pid"])
            if pid in exclude_pids:
                continue
            cwd = ""
            cmdline: list[str] = []
            children: list[str] = []
            try:
                cwd = p.cwd()
            except Exception:
                pass
            try:
                cmdline = p.cmdline()
            except Exception:
                pass
            # Skip internal ACP worker processes started by anything else
            if "acp" in cmdline or "--worker" in cmdline:
                continue
            try:
                for ch in p.children(recursive=True):
                    try:
                        cname = ch.name()
                        if cname and cname.lower() not in _IDLE_SHELL_NAMES and cname not in children:
                            children.append(cname)
                    except Exception:
                        continue
            except Exception:
                pass
            procs.append(
                {
                    "pid": pid,
                    "started_ts": float(p.info.get("create_time") or 0.0),
                    "cwd": cwd,
                    "cmdline": cmdline,
                    "children": children[:5],
                    "active": bool(children),
                }
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return procs


def discover_existing_sessions(
    store: ManagedStore,
    exclude_pids: set[int] | None = None,
    limit: int = 60,
) -> list[DiscoveredSession]:
    """On-demand discovery of historical local agy sessions ONLY for the 'Adopt Existing' picker."""
    if not AGY_BRAIN_DIR.exists():
        return []
    hidden = store.get_internal_ids()
    candidates: list[tuple[float, str, Path]] = []
    try:
        for entry in AGY_BRAIN_DIR.iterdir():
            if not entry.is_dir():
                continue
            sid = entry.name
            if sid in hidden:
                continue
            tf = entry / ".system_generated" / "logs" / "transcript.jsonl"
            try:
                if tf.exists():
                    candidates.append((tf.stat().st_mtime, sid, tf))
            except OSError:
                continue
    except OSError:
        return []

    candidates.sort(reverse=True)
    raw_items: list[tuple[DiscoveredSession, float]] = []
    for mtime, sid, tf in candidates[:limit]:
        try:
            raw_lines = tf.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        if not raw_lines:
            continue

        first_u = ""
        first_sys = ""
        first_ts = 0.0
        last_preview = ""
        last_user = ""
        paths: list[str] = []
        is_internal = False
        msg_count = 0

        for line in raw_lines:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if not first_ts and obj.get("created_at"):
                first_ts = _parse_iso_ts(obj.get("created_at"))
            st = obj.get("type") or ""
            c = str(obj.get("content") or "")
            if st == "USER_INPUT":
                if (
                    INTERNAL_MARKER in c
                    or "[ZHONGLING_ASSISTANT_BOOTSTRAP]" in c
                    or "[ZHONGLING_VOICE_CALL]" in c
                ):
                    is_internal = True
                    break
                clean = _clean_user_text(c)
                if clean:
                    msg_count += 1
                    last_user = clean
                    if not first_u:
                        first_u = clean
                    for m in _find_candidate_paths(clean):
                        paths.append(m)
            elif st == "SYSTEM_MESSAGE":
                if not first_sys and not first_u:
                    first_sys = _extract_subagent_prompt(c)
                for m in _find_candidate_paths(c):
                    paths.append(m)
            elif st == "PLANNER_RESPONSE":
                if c.strip():
                    msg_count += 1
                    last_preview = c.strip()
                for tc in obj.get("tool_calls") or []:
                    for v in (tc.get("args") or {}).values():
                        for m in _find_candidate_paths(str(_unquote_arg(v))):
                            paths.append(m)
        if is_internal:
            continue

        is_subagent = (not first_u) and bool(first_sys)
        if is_subagent:
            msg_count = max(msg_count, 1)
        cwd = _extract_workspace_from_paths(paths)
        proj = Path(cwd).name if cwd else ("子Agent" if is_subagent else "未归类")

        if first_u:
            one_title = " ".join(first_u.splitlines()).strip()
        elif first_sys:
            one_title = "[子Agent] " + " ".join(first_sys.splitlines()).strip()
        elif last_preview:
            one_title = " ".join(last_preview.splitlines()).strip()
        else:
            one_title = f"会话 {sid[:8]}"
        title = (one_title[:48] + "…") if len(one_title) > 48 else one_title

        preview_src = last_preview or last_user or first_sys
        preview_one = " ".join(preview_src.splitlines()).strip()

        raw_items.append(
            (
                DiscoveredSession(
                    session_id=sid,
                    engine="agy",
                    title=title,
                    project=proj,
                    cwd=cwd,
                    updated_at=_ts_to_iso(mtime),
                    message_count=msg_count,
                    step_count=len(raw_lines),
                    preview=preview_one[:180],
                    is_subagent=is_subagent,
                    already_managed=store.has_managed(sid),
                ),
                first_ts,
            )
        )

    # Detect external agy.exe terminals occupying any of these sessions
    ext_procs = _scan_external_agy_processes(exclude_pids or set())
    used_pids: set[int] = set()
    by_sid = {s.session_id: (s, fts) for s, fts in raw_items}

    # Pass 1: explicit --conversation / -r / --resume in cmdline
    for proc in ext_procs:
        cmd = proc["cmdline"]
        for i, arg in enumerate(cmd):
            if arg in ("--conversation", "-r", "--resume") and i + 1 < len(cmd):
                sid = cmd[i + 1]
                if sid in by_sid:
                    sess = by_sid[sid][0]
                    sess.external_pid = proc["pid"]
                    sess.external_active = proc["active"]
                    sess.external_children = proc["children"]
                    used_pids.add(proc["pid"])
                    break

    # Pass 2: creation timestamp proximity (within 180s)
    for proc in ext_procs:
        if proc["pid"] in used_pids:
            continue
        best_sess = None
        best_score = 180.0
        for sess, fts in raw_items:
            if sess.external_pid is not None or fts <= 0:
                continue
            diff = abs(fts - proc["started_ts"])
            bonus = -30.0 if (proc["cwd"] and sess.cwd and proc["cwd"].lower().rstrip("\\") == sess.cwd.lower().rstrip("\\")) else 0.0
            if diff <= 180.0 and (diff + bonus) < best_score:
                best_score = diff + bonus
                best_sess = sess
        if best_sess is not None:
            best_sess.external_pid = proc["pid"]
            best_sess.external_active = proc["active"]
            best_sess.external_children = proc["children"]
            used_pids.add(proc["pid"])

    # Pass 3: matching cwd -> most recently updated unlinked session
    for proc in ext_procs:
        if proc["pid"] in used_pids or not proc["cwd"]:
            continue
        pcwd = proc["cwd"].lower().rstrip("\\")
        for sess, _ in raw_items:
            if sess.external_pid is not None or not sess.cwd:
                continue
            if sess.cwd.lower().rstrip("\\") == pcwd:
                sess.external_pid = proc["pid"]
                sess.external_active = proc["active"]
                sess.external_children = proc["children"]
                used_pids.add(proc["pid"])
                break

    return [s for s, _ in raw_items]


class ACPBaseDriver:
    """Declarative & hook-based driver for standard ACP stdio engines.

    Subclasses (built-in `agy` / `opencode` / `kiro` and future Phase 2 CLIs such
    as Gemini CLI / Qwen Code) override only their genuine protocol differences,
    eliminating hardcoded `if self.engine == ...` branches in `SwarmManager`.
    """

    engine_id: str = "agy"
    acp_args: tuple[str, ...] = ("acp",)
    default_models: tuple[dict[str, str], ...] = ()
    default_modes: tuple[dict[str, str], ...] = ()
    supports_local_transcript: bool = False
    supports_stale_watchdog: bool = False
    supports_concurrent_steer: bool = False
    supports_group_turn_images: bool = False
    resolve_cwd_paths: bool = True
    accepts_live_user_message_chunks: bool = True
    prefer_models_field_over_config: bool = False
    override_model_on_init: bool = False
    override_mode_on_init: bool = False
    override_mode_from_modes_obj: bool = True

    def initial_models(self) -> list[dict[str, str]]:
        return [dict(m) for m in self.default_models]

    def initial_modes(self) -> list[dict[str, str]]:
        return [dict(m) for m in self.default_modes]

    def initial_efforts(self) -> list[dict[str, str]]:
        return []

    def allowed_external_process_names(self) -> tuple[str, ...]:
        spec = engine_spec_for(self.engine_id)
        if spec is not None and spec.process_names:
            return spec.process_names
        return (f"{self.engine_id}.exe", self.engine_id)

    def find_executable(self) -> str | None:
        return resolve_whitelisted_cli(self.engine_id)

    def is_installed(self) -> bool:
        try:
            return bool(self.find_executable())
        except Exception:
            return False

    def build_local_acp_command(self) -> list[str]:
        exe = self.find_executable()
        if not exe:
            raise RuntimeError(f"本机未检测到 {self.engine_id} CLI，请确认已安装并加入 PATH")
        safe_exe = validate_cli_binary(self.engine_id, exe)
        return _build_opencode_cli_command(safe_exe, *self.acp_args)

    def load_initial_messages(self, session_id: str) -> list[ChatMessage]:
        return []

    def transcript_signature(self, session_id: str) -> tuple[int, int]:
        return (0, 0)

    def on_models_catalog_updated(self, manager: SwarmManager, parsed_models: list[dict[str, str]]) -> None:
        return None

    def on_config_options_without_effort(self, manager: SwarmManager, w: _WorkerRuntime) -> bool:
        return False

    def on_models_field_captured(self, manager: SwarmManager, w: _WorkerRuntime, has_config_models: bool) -> None:
        return None

    def on_session_meta_extra(self, manager: SwarmManager, w: _WorkerRuntime, res: dict[str, Any]) -> None:
        return None

    def normalize_mode_for_apply(self, mode: str | None, available_mode_ids: set[str]) -> str | None:
        return mode

    def apply_mode_rpc(self, manager: SwarmManager, w: _WorkerRuntime, target_mode: str) -> None:
        try:
            manager._rpc_call("session/set_mode", {"sessionId": w.session_id, "modeId": target_mode}, timeout=5.0)
            w._applied_mode = target_mode
            w.mode = target_mode
        except Exception:
            pass

    def apply_model_rpc(
        self,
        manager: SwarmManager,
        w: _WorkerRuntime,
        target_model: str | None,
        valid_models: set[str],
    ) -> None:
        if not target_model or target_model == w._applied_model:
            return
        if valid_models and target_model not in valid_models:
            return
        try:
            res = manager._rpc_call(
                "session/set_config_option",
                {
                    "sessionId": w.session_id,
                    "configId": getattr(w, "_model_config_id", None) or "model",
                    "value": target_model,
                },
                timeout=5.0,
            )
            w._applied_model = target_model
            w.model = target_model
            if isinstance(res, dict) and res.get("configOptions"):
                manager._apply_config_update_safe(w, res.get("configOptions"))
        except Exception:
            try:
                manager._rpc_call(
                    "session/set_model",
                    {"sessionId": w.session_id, "modelId": target_model},
                    timeout=5.0,
                )
                w._applied_model = target_model
                w.model = target_model
            except Exception:
                pass

    def select_initial_model_and_effort(
        self,
        manager: SwarmManager,
        w: _WorkerRuntime,
        requested_model: str | None,
        requested_effort: str | None,
        known_avail_models: list[dict[str, str]],
        known_avail_efforts: list[dict[str, str]],
    ) -> tuple[str | None, str | None]:
        return (requested_model or w.model), (requested_effort or w.reasoning_effort)

    def load_fork_fallback_messages(self, manager: SwarmManager, parent_session_id: str) -> list[ChatMessage]:
        with manager._lock:
            parent_w = manager._workers.get(parent_session_id)
            if parent_w and parent_w.messages:
                return [m.model_copy(deep=True) for m in parent_w.messages]
        return []


class AgyACPDriver(ACPBaseDriver):
    engine_id = "agy"
    acp_args = ("acp", "--stdio", "--process-per-session", "--dangerously-skip-permissions")
    supports_local_transcript = True
    supports_stale_watchdog = True
    supports_concurrent_steer = True
    supports_group_turn_images = True
    resolve_cwd_paths = False
    accepts_live_user_message_chunks = False
    override_mode_from_modes_obj = False

    def initial_models(self) -> list[dict[str, str]]:
        return list(DEFAULT_AVAILABLE_MODELS)

    def initial_modes(self) -> list[dict[str, str]]:
        return list(DEFAULT_AVAILABLE_MODES)

    def find_executable(self) -> str | None:
        found = shutil.which("agy") or shutil.which("agy.exe")
        if found:
            return found
        fallback = Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe"
        if fallback.exists():
            return str(fallback)
        return None

    def build_local_acp_command(self) -> list[str]:
        agy = validate_cli_binary("agy", _find_agy_exe())
        return [agy, *self.acp_args]

    def load_initial_messages(self, session_id: str) -> list[ChatMessage]:
        return load_messages_from_transcript(session_id)

    def transcript_signature(self, session_id: str) -> tuple[int, int]:
        return _transcript_signature(session_id)

    def on_config_options_without_effort(self, manager: SwarmManager, w: _WorkerRuntime) -> bool:
        # Legacy agy advertising suffixed model IDs without thought_level: keep catalog empty
        if any(
            str(m.get("id") or "").lower().endswith(_LEGACY_EFFORT_SUFFIXES)
            for m in (getattr(w, "available_models", None) or [])
        ):
            if getattr(manager, "_available_efforts", None):
                manager._available_efforts = []
                return True
        return False

    def on_models_field_captured(self, manager: SwarmManager, w: _WorkerRuntime, has_config_models: bool) -> None:
        # Legacy agy (< 1.6.4) reports only models.availableModels without ACP configOptions thought_level
        if (
            not has_config_models
            and not getattr(w, "_effort_config_id", None)
            and not getattr(w, "available_efforts", None)
        ):
            w.available_efforts = []
            w._effort_config_id = None
            w._applied_effort = None
            manager._available_efforts = []

    def apply_mode_rpc(self, manager: SwarmManager, w: _WorkerRuntime, target_mode: str) -> None:
        try:
            manager._rpc_call("session/set_mode", {"sessionId": w.session_id, "modeId": target_mode}, timeout=3.0)
            w._applied_mode = target_mode
            w.mode = target_mode
        except Exception:
            pass

    def apply_model_rpc(
        self,
        manager: SwarmManager,
        w: _WorkerRuntime,
        target_model: str | None,
        valid_models: set[str],
    ) -> None:
        if not target_model or target_model == w._applied_model:
            return
        if valid_models and target_model not in valid_models:
            return
        applied_via_config = False
        model_cfg_id = getattr(w, "_model_config_id", None)
        # On agy >= 1.6.4, session/load of an older session may omit configOptions (leaving _model_config_id=None).
        # Try session/set_config_option("model") whenever _model_config_id is set OR worker metadata was empty
        # OR the manager already observed ACP thought_level support, then gracefully fall back to session/set_model.
        should_try_config_opt = bool(
            model_cfg_id
            or not valid_models
            or getattr(manager, "_available_efforts", None)
        )
        if should_try_config_opt:
            try:
                res = manager._rpc_call(
                    "session/set_config_option",
                    {"sessionId": w.session_id, "configId": model_cfg_id or "model", "value": target_model},
                    timeout=5.0,
                )
                w._applied_model = target_model
                w.model = target_model
                if not w._model_config_id:
                    w._model_config_id = model_cfg_id or "model"
                if isinstance(res, dict) and res.get("configOptions"):
                    manager._apply_config_update_safe(w, res.get("configOptions"))
                applied_via_config = True
            except Exception:
                applied_via_config = False
        if not applied_via_config:
            try:
                manager._rpc_call("session/set_model", {"sessionId": w.session_id, "modelId": target_model}, timeout=3.0)
                w._applied_model = target_model
                w.model = target_model
            except Exception:
                pass

    def select_initial_model_and_effort(
        self,
        manager: SwarmManager,
        w: _WorkerRuntime,
        requested_model: str | None,
        requested_effort: str | None,
        known_avail_models: list[dict[str, str]],
        known_avail_efforts: list[dict[str, str]],
    ) -> tuple[str | None, str | None]:
        eff_model = requested_model or w.model
        eff_effort = requested_effort or w.reasoning_effort
        if known_avail_models:
            valid_ids = {m["id"] for m in known_avail_models if isinstance(m, dict) and m.get("id")}
            if eff_model and valid_ids and eff_model not in valid_ids:
                base_m, legacy_e = split_legacy_model_effort(eff_model, valid_ids)
                if base_m and base_m in valid_ids:
                    eff_model = base_m
                    if legacy_e and not eff_effort:
                        eff_effort = legacy_e
            if not eff_model or (valid_ids and eff_model not in valid_ids):
                eff_model = (
                    "gemini-4-neon"
                    if "gemini-4-neon" in valid_ids
                    else str(known_avail_models[0].get("id") or "")
                ) or eff_model
                if not eff_effort and any(
                    isinstance(e, dict) and e.get("id") == "high" for e in known_avail_efforts
                ):
                    eff_effort = "high"
        return eff_model, eff_effort

    def load_fork_fallback_messages(self, manager: SwarmManager, parent_session_id: str) -> list[ChatMessage]:
        return load_messages_from_transcript(parent_session_id)


class OpenCodeACPDriver(ACPBaseDriver):
    engine_id = "opencode"
    acp_args = ("acp",)
    default_modes = (
        {"id": "build", "name": "Build"},
        {"id": "plan", "name": "Plan"},
    )
    override_model_on_init = True
    override_mode_on_init = True

    def find_executable(self) -> str | None:
        return _find_opencode_exe()

    def build_local_acp_command(self) -> list[str]:
        exe = _find_opencode_exe()
        if not exe:
            raise RuntimeError("本机未检测到 OpenCode CLI，请确认 opencode 已加入 PATH")
        safe_exe = validate_cli_binary("opencode", exe)
        return _build_opencode_acp_command(safe_exe)

    def on_models_catalog_updated(self, manager: SwarmManager, parsed_models: list[dict[str, str]]) -> None:
        save_opencode_models_cache(
            parsed_models,
            cache_path=getattr(manager, "_models_cache_path", None),
        )

    def normalize_mode_for_apply(self, mode: str | None, available_mode_ids: set[str]) -> str | None:
        if mode == "auto":
            return "build"
        if mode in ("read-only", "plan") and "plan" in available_mode_ids:
            return "plan"
        return mode

    def apply_model_rpc(
        self,
        manager: SwarmManager,
        w: _WorkerRuntime,
        target_model: str | None,
        valid_models: set[str],
    ) -> None:
        if not target_model or target_model == w._applied_model:
            return
        if valid_models and target_model not in valid_models:
            return
        try:
            res = manager._rpc_call(
                "session/set_config_option",
                {
                    "sessionId": w.session_id,
                    "configId": getattr(w, "_model_config_id", None) or "model",
                    "value": target_model,
                },
                timeout=5.0,
            )
            w._applied_model = target_model
            w.model = target_model
            if isinstance(res, dict) and res.get("configOptions"):
                manager._apply_config_update_safe(w, res.get("configOptions"))
        except Exception:
            pass


class KiroACPDriver(ACPBaseDriver):
    engine_id = "kiro"
    acp_args = ("acp",)
    default_modes = (
        {"id": "vibe", "name": "Default"},
        {"id": "spec", "name": "Spec"},
        {"id": "plan", "name": "Plan"},
        {"id": "autonomous", "name": "Autonomous"},
    )
    prefer_models_field_over_config = True

    def find_executable(self) -> str | None:
        return find_kiro_exe()

    def build_local_acp_command(self) -> list[str]:
        exe = find_kiro_exe()
        if not exe:
            raise RuntimeError("本机未检测到 Kiro CLI，请确认 kiro-cli 已安装并加入 PATH")
        safe_exe = validate_cli_binary("kiro", exe)
        return _build_kiro_acp_command(safe_exe)

    def on_models_catalog_updated(self, manager: SwarmManager, parsed_models: list[dict[str, str]]) -> None:
        save_kiro_models_cache(
            parsed_models,
            cache_path=getattr(manager, "_models_cache_path", None),
        )

    def on_session_meta_extra(self, manager: SwarmManager, w: _WorkerRuntime, res: dict[str, Any]) -> None:
        meta = res.get("_meta") or {}
        if isinstance(meta, dict):
            ctx_usage = meta.get("contextUsage")
            if isinstance(ctx_usage, dict):
                manager._apply_kiro_context_usage_locked(w, ctx_usage)

    def normalize_mode_for_apply(self, mode: str | None, available_mode_ids: set[str]) -> str | None:
        if mode in ("auto", "accept-edits", "default"):
            if not available_mode_ids or "vibe" in available_mode_ids:
                return "vibe"
        elif mode == "read-only" and (not available_mode_ids or "plan" in available_mode_ids):
            return "plan"
        return mode

    def apply_mode_rpc(self, manager: SwarmManager, w: _WorkerRuntime, target_mode: str) -> None:
        try:
            manager._rpc_call("session/set_mode", {"sessionId": w.session_id, "modeId": target_mode}, timeout=5.0)
            w._applied_mode = target_mode
            w.mode = target_mode
        except Exception:
            try:
                res = manager._rpc_call(
                    "session/set_config_option",
                    {
                        "sessionId": w.session_id,
                        "configId": getattr(w, "_mode_config_id", None) or "mode",
                        "value": target_mode,
                    },
                    timeout=5.0,
                )
                w._applied_mode = target_mode
                w.mode = target_mode
                if isinstance(res, dict) and res.get("configOptions"):
                    manager._apply_config_update_safe(w, res.get("configOptions"))
            except Exception:
                pass

    def apply_model_rpc(
        self,
        manager: SwarmManager,
        w: _WorkerRuntime,
        target_model: str | None,
        valid_models: set[str],
    ) -> None:
        super().apply_model_rpc(manager, w, target_model or w.model, valid_models)


class GeminiACPDriver(ACPBaseDriver):
    """Standard ACP driver for Google Gemini CLI (`@google/gemini-cli`, `gemini --acp`)."""

    engine_id = "gemini"
    acp_args = ("--acp",)
    default_modes = (
        {"id": "default", "name": "Default"},
        {"id": "autoEdit", "name": "Auto Edit"},
        {"id": "yolo", "name": "YOLO"},
        {"id": "plan", "name": "Plan"},
    )
    override_model_on_init = True
    override_mode_on_init = True

    def normalize_mode_for_apply(self, mode: str | None, available_mode_ids: set[str]) -> str | None:
        m = str(mode or "").strip()
        if m == "auto":
            if "yolo" in available_mode_ids:
                return "yolo"
            if not available_mode_ids or "default" in available_mode_ids:
                return "default"
        elif m == "read-only" and (not available_mode_ids or "plan" in available_mode_ids):
            return "plan"
        return mode


class QwenACPDriver(ACPBaseDriver):
    """Standard ACP driver for Qwen Code (`@qwen-code/qwen-code`, `qwen --acp`)."""

    engine_id = "qwen"
    acp_args = ("--acp",)
    default_modes = (
        {"id": "default", "name": "Default"},
        {"id": "auto-edit", "name": "Auto Edit"},
        {"id": "yolo", "name": "YOLO"},
        {"id": "plan", "name": "Plan"},
    )
    override_model_on_init = True
    override_mode_on_init = True

    def normalize_mode_for_apply(self, mode: str | None, available_mode_ids: set[str]) -> str | None:
        m = str(mode or "").strip()
        if m == "auto":
            if "yolo" in available_mode_ids:
                return "yolo"
            if not available_mode_ids or "default" in available_mode_ids:
                return "default"
        elif m == "read-only" and (not available_mode_ids or "plan" in available_mode_ids):
            return "plan"
        return mode


_ACP_DRIVERS: dict[str, ACPBaseDriver] = {
    "agy": AgyACPDriver(),
    "opencode": OpenCodeACPDriver(),
    "kiro": KiroACPDriver(),
    "gemini": GeminiACPDriver(),
    "qwen": QwenACPDriver(),
}


def register_acp_driver(driver: ACPBaseDriver) -> None:
    """Register an ACP driver instance (for Phase 2+ standard ACP CLIs)."""
    key = str(driver.engine_id or "").strip().lower()
    if not key:
        raise ValueError("ACP driver engine_id 不能为空")
    _ACP_DRIVERS[key] = driver


def get_acp_driver(engine: str) -> ACPBaseDriver:
    key = str(engine or "agy").strip().lower()
    return _ACP_DRIVERS.get(key) or _ACP_DRIVERS["agy"]


def all_acp_drivers() -> dict[str, ACPBaseDriver]:
    return dict(_ACP_DRIVERS)


class _WorkerRuntime:
    def __init__(self, session_id: str, cwd: str, rec: ManagedRecord, *, driver: ACPBaseDriver | None = None) -> None:
        self.session_id = session_id
        resolved_driver = driver or get_acp_driver(rec.source_type)
        self.engine = resolved_driver.engine_id
        self.cwd = cwd
        self.connected = False
        self.status: str = "hibernated"  # idle | running | waiting_permission | error | hibernated
        self.status_detail: str = "已休眠（发送消息自动秒级恢复）"
        self.auto_approve: bool = False if rec.guest_readonly else rec.auto_approve
        self.auto_queue_ideas: bool = rec.auto_queue_ideas
        self.guest_readonly: bool = bool(rec.guest_readonly)
        self.model: str | None = rec.model
        self.mode: str = rec.mode or "auto"
        self.reasoning_effort: str | None = (rec.reasoning_effort or "").strip() or None
        self.available_models: list[dict[str, str]] = []
        self.available_modes: list[dict[str, str]] = []
        self.available_efforts: list[dict[str, str]] = []
        self.auto_title: str = ""
        self.turn_count: int = 0
        self.used_tokens: int = 0
        self.context_size: int = 0
        self.last_active_at: str = rec.updated_at or rec.created_at or _utc_now_iso()
        self.last_error: str | None = None
        self.live_plan: list[dict[str, Any]] = []
        self.pending_permission: dict[str, Any] | None = None
        # Conversation messages shown like a real chat session!
        self.messages: list[ChatMessage] = resolved_driver.load_initial_messages(session_id)
        self._transcript_sig: tuple[int, int] = resolved_driver.transcript_signature(session_id)
        self.streaming_message: ChatMessage | None = None
        self._in_prompt_turn: bool = False
        self._turn_gen: int = 0
        self._pending_steer: dict[str, Any] | None = None
        self._pending_rollback_context: str = ""
        self._last_stream_mono: float = 0.0
        self._auto_reconciling: bool = False
        self._auto_reconcile_reason: str = ""
        self.group_turn: GroupTurn | None = None
        self._replaying_history: bool = False
        self._replay_messages: list[ChatMessage] = []
        self._replay_last_user_msg_id: str = ""
        # Track applied mode/model/effort so we NEVER redundantly block on set_mode/set_model/set_config_option
        self._applied_mode: str | None = None
        self._applied_model: str | None = None
        self._applied_effort: str | None = None
        self._model_config_id: str | None = None
        self._mode_config_id: str | None = None
        self._effort_config_id: str | None = None

    def to_state(self) -> SwarmWorkerState:
        return SwarmWorkerState(
            session_id=self.session_id,
            engine=self.engine,  # type: ignore[arg-type]
            cwd=self.cwd,
            connected=self.connected,
            status=self.status,  # type: ignore[arg-type]
            status_detail=self.status_detail,
            auto_approve=self.auto_approve,
            auto_queue_ideas=self.auto_queue_ideas,
            guest_readonly=self.guest_readonly,
            model=self.model,
            mode=self.mode,
            reasoning_effort=self.reasoning_effort,
            available_models=list(self.available_models),
            available_modes=list(self.available_modes),
            available_efforts=list(self.available_efforts),
            auto_title=self.auto_title,
            turn_count=self.turn_count,
            used_tokens=self.used_tokens,
            context_size=self.context_size,
            last_active_at=self.last_active_at,
            last_error=self.last_error,
            live_plan=list(self.live_plan),
            pending_permission=self.pending_permission,
            streaming_message=self.streaming_message.model_copy(deep=True) if self.streaming_message else None,
        )


class SwarmManager:
    """Persistent ACP Swarm Manager owning all Zhongling-managed sessions."""

    _ssh_host_cfg: dict[str, Any] | None = None
    _ssh_host_id: str = ""
    _ssh_label: str = ""

    def __init__(
        self,
        store: ManagedStore,
        on_update: Callable[[], None] | None = None,
        on_alert: Callable[[str, str, str, str], None] | None = None,
        engine: str = "agy",
        ssh_host_cfg: dict[str, Any] | None = None,
        driver: ACPBaseDriver | None = None,
        secret_store: EngineSecretStore | None = None,
    ) -> None:
        self._driver: ACPBaseDriver = driver or get_acp_driver(engine)
        self.engine = self._driver.engine_id
        self._secret_store: EngineSecretStore | None = secret_store
        self._ssh_host_cfg = dict(ssh_host_cfg) if isinstance(ssh_host_cfg, dict) and ssh_host_cfg.get("target") else None
        self._ssh_host_id = str(self._ssh_host_cfg.get("id") or "").strip().lower() if self._ssh_host_cfg else ""
        self._ssh_label = str(self._ssh_host_cfg.get("label") or self._ssh_host_id) if self._ssh_host_cfg else ""
        self._store = store
        self._on_update = on_update
        self._on_alert = on_alert
        self._lock = threading.RLock()
        self._start_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._next_rpc_id = 1
        self._pending_rpc: dict[int, Future[dict[str, Any]]] = {}
        self._pending_perm_rpc: dict[str, int] = {}
        self._workers: dict[str, _WorkerRuntime] = {}
        self._initialized = False
        self._available_models: list[dict[str, str]] = self._driver.initial_models()
        self._available_modes: list[dict[str, str]] = self._driver.initial_modes()
        self._available_efforts: list[dict[str, str]] = self._driver.initial_efforts()
        self._last_stderr: list[str] = []
        self._last_notify_ts = 0.0
        self._watchdog_stop = threading.Event()
        self._watchdog_thread: threading.Thread | None = None

        # Pre-populate persisted managed sessions in hibernated state (instant startup, 0 processes & 0 threads spawned!)
        for rec in self._store.list_managed():
            if rec.source_type == self.engine and str(rec.ssh_host or "").strip().lower() == self._ssh_host_id:
                self._workers[rec.work_id] = _WorkerRuntime(rec.work_id, rec.cwd, rec, driver=self._driver)

    def _get_driver(self) -> ACPBaseDriver:
        """Resolve the active ACP driver (also supports tests using `object.__new__(SwarmManager)`)."""
        drv = getattr(self, "_driver", None)
        eng = str(getattr(self, "engine", "agy") or "agy").strip().lower()
        if isinstance(drv, ACPBaseDriver) and drv.engine_id == eng:
            return drv
        drv = get_acp_driver(eng)
        self._driver = drv
        return drv

    def _ensure_watchdog_started(self) -> None:
        driver = self._get_driver()
        if not driver.supports_stale_watchdog or self._ssh_host_id:
            return
        with self._lock:
            if self._watchdog_thread is not None and self._watchdog_thread.is_alive():
                return
            self._watchdog_stop.clear()
            self._watchdog_thread = threading.Thread(
                target=self._stale_running_watchdog_loop,
                name=f"{self.engine}-stale-running-watchdog",
                daemon=True,
            )
            self._watchdog_thread.start()

    def is_available(self) -> bool:
        """Non-blocking passive probe for CLI availability."""
        return self._get_driver().is_installed()

    def prepare_enable(self) -> None:
        """Reset stop signals so the engine can lazily start again after dynamic disable."""
        self._watchdog_stop.clear()

    def running_session_ids(self) -> list[str]:
        with self._lock:
            return [
                sid
                for sid, w in self._workers.items()
                if w.status == "running" or w._in_prompt_turn
            ]

    def is_alive(self) -> bool:
        # Lock-free read so `/daemon/health` never blocks behind transcript disk reads holding `self._lock`.
        proc = self._proc
        return proc is not None and proc.poll() is None and bool(self._initialized)

    def get_acp_pid(self) -> int | None:
        proc = self._proc
        if proc is not None and proc.poll() is None:
            return proc.pid
        return None

    def get_pid(self) -> int | None:
        return self.get_acp_pid()

    def get_owned_pids(self) -> set[int]:
        """Return PIDs of our own ACP front process and all its isolated worker children."""
        with self._lock:
            proc = self._proc
        if proc is None or proc.poll() is not None:
            return set()
        pids = {proc.pid}
        try:
            parent = psutil.Process(proc.pid)
            for ch in parent.children(recursive=True):
                pids.add(ch.pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
        return pids

    def terminate_external_pid(self, pid: int) -> bool:
        """Safely terminate an external agy.exe terminal process (never touching our own ACP tree)."""
        if pid in self.get_owned_pids():
            return False
        try:
            proc = psutil.Process(pid)
            allowed_names = self._get_driver().allowed_external_process_names()
            if (proc.name() or "").lower() not in allowed_names:
                return False
            proc.terminate()
            try:
                proc.wait(timeout=3.5)
            except psutil.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)
            time.sleep(0.3)
            return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return False

    def get_catalog(self) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
        with self._lock:
            return list(self._available_models), list(self._available_modes)

    def get_efforts_catalog(self) -> list[dict[str, str]]:
        with self._lock:
            return list(self._available_efforts)

    def get_worker_state(self, session_id: str) -> SwarmWorkerState | None:
        with self._lock:
            w = self._workers.get(session_id)
            return w.to_state() if w else None

    def _sync_transcript_if_disconnected_locked(self, w: _WorkerRuntime) -> None:
        """Refresh hibernated/disconnected worker messages when transcript.jsonl advances on disk."""
        driver = self._get_driver()
        if not driver.supports_local_transcript or self._ssh_host_id:
            return
        if w.connected and self.is_alive():
            return
        if w.status == "running" or w._in_prompt_turn:
            return
        sig = driver.transcript_signature(w.session_id)
        if sig != w._transcript_sig and sig != (0, 0):
            w.messages = driver.load_initial_messages(w.session_id)
            w._transcript_sig = sig
            if w.messages and w.messages[-1].created_at:
                w.last_active_at = max(w.last_active_at, w.messages[-1].created_at)

    def get_messages(self, session_id: str) -> list[ChatMessage]:
        with self._lock:
            w = self._workers.get(session_id)
            if w is None:
                return self._get_driver().load_initial_messages(session_id) if not self._ssh_host_id else []
            self._sync_transcript_if_disconnected_locked(w)
            msgs = [m.model_copy(deep=True) for m in w.messages]
            if w.streaming_message is not None:
                msgs.append(w.streaming_message.model_copy(deep=True))
            return msgs

    def get_last_previews(self, session_id: str) -> tuple[str, str, int]:
        with self._lock:
            w = self._workers.get(session_id)
            if w is None:
                return "", "", 0
            self._sync_transcript_if_disconnected_locked(w)
            all_msgs = list(w.messages) + ([w.streaming_message] if w.streaming_message else [])
            last_u = ""
            last_a = ""
            last_err = ""
            for m in reversed(all_msgs):
                if m.role == "user" and not last_u:
                    last_u = m.text or (
                        f"[文件: {', '.join(str(f.get('name') or '附件') for f in m.files[:2])}]"
                        if m.files
                        else (f"[图片×{len(m.images)}]" if m.images else "")
                    )
                elif m.role == "assistant" and not last_a:
                    last_a = m.text or (m.tools[-1]["title"] if m.tools else "")
                elif m.role == "error" and not last_err and not last_a and not last_u:
                    last_err = m.text
                if last_u and last_a:
                    break
            preview_a = last_err if (w.status == "error" and last_err) else (last_a or last_err)
            return last_u[:200], preview_a[:320], len(all_msgs)

    def _notify(self, force: bool = False) -> None:
        if not self._on_update:
            return
        now = time.time()
        if not force and (now - self._last_notify_ts) < 0.12:
            return
        self._last_notify_ts = now
        try:
            self._on_update()
        except Exception:
            pass

    def ensure_started(self) -> None:
        with self._start_lock:
            with self._lock:
                if self._proc is not None and self._proc.poll() is None and self._initialized:
                    return
                self._start_process_locked()

            self._rpc_call(
                "initialize",
                {
                    "protocolVersion": 1,
                    "clientCapabilities": {},
                    "clientInfo": {"name": "zhongling", "version": "0.3.0"},
                },
                timeout=15.0,
            )
            with self._lock:
                self._initialized = True
        self._ensure_watchdog_started()
        self._notify(force=True)

    def _build_subprocess_env(self) -> dict[str, str] | None:
        store = getattr(self, "_secret_store", None)
        if store is None or self._ssh_host_cfg:
            return None
        if not store.has_secrets(self.engine):
            return None
        return store.build_subprocess_env(self.engine)

    def _start_process_locked(self) -> None:
        self._cleanup_process_locked()
        if self._ssh_host_cfg:
            from .ssh_hosts import build_remote_engine_command

            cmd = build_remote_engine_command(self._ssh_host_cfg, self.engine)
        else:
            cmd = self._get_driver().build_local_acp_command()
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "cwd": str(get_neutral_worker_cwd()),
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
            "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        }
        secret_env = self._build_subprocess_env()
        if secret_env is not None:
            popen_kwargs["env"] = secret_env
        self._proc = subprocess.Popen(cmd, **popen_kwargs)
        self._initialized = False
        threading.Thread(target=self._stdout_reader_loop, args=(self._proc,), daemon=True).start()
        threading.Thread(target=self._stderr_reader_loop, args=(self._proc,), daemon=True).start()

    def _cleanup_process_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._initialized = False
        if proc is not None and proc.poll() is None:
            try:
                p = psutil.Process(proc.pid)
                for ch in p.children(recursive=True):
                    try:
                        ch.terminate()
                    except Exception:
                        pass
                p.terminate()
                try:
                    p.wait(timeout=3.0)
                except psutil.TimeoutExpired:
                    p.kill()
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        for fut in list(self._pending_rpc.values()):
            if not fut.done():
                fut.set_exception(RuntimeError("ACP Swarm 服务已关闭"))
        self._pending_rpc.clear()

    def shutdown(self) -> None:
        self._watchdog_stop.set()
        with self._lock:
            self._cleanup_process_locked()
            for w in self._workers.values():
                w.connected = False
                if w.status == "running":
                    w.status = "hibernated"

    def _stale_running_watchdog_loop(self) -> None:
        while not self._watchdog_stop.wait(15.0):
            try:
                self._reconcile_stale_running_workers_once()
            except Exception:
                pass

    def _reconcile_stale_running_workers_once(
        self,
        *,
        now_mono: float | None = None,
        now_ts: float | None = None,
        brain_dir: Path | None = None,
    ) -> list[str]:
        """Detect agy turns that already finished replying but are held open by a hung RPC or zombie background task."""
        if not self._get_driver().supports_stale_watchdog:
            return []
        cur_mono = time.monotonic() if now_mono is None else float(now_mono)
        candidates: list[tuple[str, float, bool]] = []
        with self._lock:
            if not self.is_alive():
                return []
            for sid, w in self._workers.items():
                if (
                    w.status != "running"
                    or not w._in_prompt_turn
                    or not w.connected
                    or w.pending_permission is not None
                    or w.group_turn is not None
                    or w._auto_reconciling
                ):
                    continue
                sm = w.streaming_message
                if sm is None or not str(sm.text or "").strip():
                    continue
                # Do NOT skip workers with lingering `in_progress` tools: orphaned background
                # commands often never emit `tool_call_update(completed)` and are the exact
                # reason `session/prompt` stays hung after the final PLANNER_RESPONSE finishes.
                has_in_progress_tool = any(
                    str(t.get("status") or "").lower() == "in_progress" for t in (sm.tools or [])
                )
                last_m = w._last_stream_mono
                if last_m <= 0:
                    continue
                idle_mono = max(0.0, cur_mono - last_m)
                if idle_mono >= 20.0:
                    candidates.append((sid, idle_mono, has_in_progress_tool))

        reconciled: list[str] = []
        any_changed = False
        for sid, idle_mono, has_in_progress_tool in candidates:
            info = _inspect_agy_turn_transcript(sid, brain_dir=brain_dir, now_ts=now_ts)
            if not info.get("last_step_is_final_done") or float(info.get("transcript_idle_sec") or 0.0) < 20.0:
                continue

            cur_tasks = info.get("current_cycle_running_tasks") or []
            cur_subagents = info.get("current_cycle_running_subagents") or []
            stale_tasks = info.get("stale_unfinished_tasks") or []
            t_idle = float(info.get("transcript_idle_sec") or 0.0)

            should_cancel = False
            new_detail = ""
            reconcile_reason = ""
            if cur_subagents and cur_tasks:
                new_detail = f"等待子代理与后台任务完成（{len(cur_subagents)} 个子代理）…"
            elif cur_subagents:
                new_detail = (
                    f"等待子代理完成（{len(cur_subagents)} 个运行中）…"
                    if len(cur_subagents) > 1
                    else "等待子代理完成…"
                )
            elif cur_tasks:
                new_detail = "等待后台任务/定时器回调…"
            elif not stale_tasks:
                min_idle = 90.0 if has_in_progress_tool else 25.0
                if idle_mono >= min_idle and t_idle >= min_idle:
                    should_cancel = True
                    reconcile_reason = "已回复完成（自动同步结束状态）"
            else:
                new_detail = "已回复完成，等待遗留后台任务退出…"
                if idle_mono >= 90.0 and t_idle >= 90.0 and all(age >= 600.0 for _, age in stale_tasks):
                    should_cancel = True
                    reconcile_reason = "已回复完成（已自动回收遗留后台任务）"

            with self._lock:
                w = self._workers.get(sid)
                if (
                    w is None
                    or w.status != "running"
                    or not w._in_prompt_turn
                    or w._auto_reconciling
                    or w.group_turn is not None
                ):
                    continue
                if should_cancel:
                    w._auto_reconciling = True
                    w._auto_reconcile_reason = reconcile_reason
                    w.status_detail = "正在同步结束状态…"
                    any_changed = True
                elif new_detail and w.status_detail != new_detail:
                    w.status_detail = new_detail
                    any_changed = True

            if should_cancel:
                reconciled.append(sid)
                try:
                    self._store.log_journal(f"[Swarm] {sid[:8]} {reconcile_reason}")
                except Exception:
                    pass
                try:
                    self._rpc_notify("session/cancel", {"sessionId": sid})
                except Exception:
                    pass

        if any_changed:
            self._notify(force=True)
        return reconciled

    def _send_json(self, payload: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            raise RuntimeError("ACP Swarm 进程未运行")
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        with self._write_lock:
            proc.stdin.write(line)
            proc.stdin.flush()

    def _rpc_call(
        self, method: str, params: dict[str, Any], timeout: float | None = 30.0,
        *, group_turn: GroupTurn | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            rpc_id = self._next_rpc_id
            self._next_rpc_id += 1
            fut: Future[dict[str, Any]] = Future()
            self._pending_rpc[rpc_id] = fut
        try:
            payload = {"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params}
            if group_turn:
                # ACP cancellation addresses the session. Synchronize the write
                # with cancellation so it cannot arrive before the prompt.
                with self._lock:
                    worker = self._workers.get(params["sessionId"])
                    if not worker or worker.group_turn is not group_turn:
                        raise ValueError("群聊轮次已结束")
                    if group_turn.state == "cancelled":
                        return {"stopReason": "cancelled"}
                    self._send_json(payload)
                    group_turn.sent = True
            else:
                self._send_json(payload)
            return fut.result(timeout=timeout)
        finally:
            with self._lock:
                self._pending_rpc.pop(rpc_id, None)

    def _rpc_notify(self, method: str, params: dict[str, Any]) -> None:
        self._send_json({"jsonrpc": "2.0", "method": method, "params": params})

    def _stderr_reader_loop(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stderr is not None
        for raw in proc.stderr:
            line = raw.strip()
            if not line:
                continue
            with self._lock:
                self._last_stderr.append(line[:400])
                if len(self._last_stderr) > 80:
                    self._last_stderr = self._last_stderr[-80:]

    def _stdout_reader_loop(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        try:
            for raw in proc.stdout:
                line = raw.strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(msg, dict):
                    self._handle_rpc_message(msg)
        finally:
            with self._lock:
                if self._proc is proc:
                    self._initialized = False
                    for fut in list(self._pending_rpc.values()):
                        if not fut.done():
                            err_tail = self._last_stderr[-1] if self._last_stderr else "ACP 进程已退出"
                            fut.set_exception(RuntimeError(err_tail))
                    self._pending_rpc.clear()
                    for w in self._workers.values():
                        w.connected = False
                        if w.status in ("running", "waiting_permission"):
                            w.pending_permission = None
                            w._in_prompt_turn = False
                            w.status = "error"
                            w.last_error = "ACP 进程意外断开"
                            w.status_detail = "连接已断开，可重发消息自动重连"
                        elif w.status == "idle":
                            w.status = "hibernated"
                            w.status_detail = "ACP 连接已断开（发消息自动重连）"
            self._notify(force=True)

    def _handle_rpc_message(self, msg: dict[str, Any]) -> None:
        has_id = "id" in msg and msg["id"] is not None
        method = msg.get("method")

        if has_id and not method:
            rpc_id = msg["id"]
            with self._lock:
                fut = self._pending_rpc.get(rpc_id)
            if fut and not fut.done():
                if "error" in msg and msg["error"] is not None:
                    err = msg["error"]
                    emsg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                    fut.set_exception(RuntimeError(emsg))
                else:
                    fut.set_result(msg.get("result") or {})
            return

        if has_id and method:
            self._handle_server_request(msg["id"], str(method), msg.get("params") or {})
            return

        if method == "session/update":
            self._handle_session_update(msg.get("params") or {})
        elif method == "_kiro.dev/metadata":
            self._handle_kiro_metadata(msg.get("params") or {})

    def _handle_server_request(self, rpc_id: Any, method: str, params: dict[str, Any]) -> None:
        if method == "session/request_permission":
            sid = str(params.get("sessionId") or "")
            options = params.get("options") or []
            tool_call = params.get("toolCall") or {}

            with self._lock:
                w = self._workers.get(sid)
                guest_readonly = bool(w and w.guest_readonly)
                auto_approve = (w.auto_approve and not w.group_turn and not guest_readonly) if w else True

            if guest_readonly:
                from .collab import is_allowed_guest_memory_permission

                if is_allowed_guest_memory_permission(tool_call, DATA_DIR / "memory"):
                    chosen = self._pick_allow_option(options)
                else:
                    chosen = self._pick_reject_option(options)
                self._send_json(
                    {
                        "jsonrpc": "2.0",
                        "id": rpc_id,
                        "result": {"outcome": {"outcome": "selected", "optionId": chosen}},
                    }
                )
                return

            if auto_approve:
                chosen = self._pick_allow_option(options)
                self._send_json(
                    {
                        "jsonrpc": "2.0",
                        "id": rpc_id,
                        "result": {"outcome": {"outcome": "selected", "optionId": chosen}},
                    }
                )
                return

            perm_id = uuid.uuid4().hex[:10]
            with self._lock:
                self._pending_perm_rpc[perm_id] = rpc_id
                if w:
                    w.status = "waiting_permission"
                    w.status_detail = f"等待你批准：{tool_call.get('title') or tool_call.get('name') or '操作'}"
                    w.pending_permission = {
                        "perm_id": perm_id,
                        "tool_title": tool_call.get("title") or tool_call.get("name") or "工具调用",
                        "options": [
                            {
                                "option_id": str(o.get("optionId") or ""),
                                "name": str(o.get("name") or o.get("kind") or ""),
                                "kind": str(o.get("kind") or ""),
                            }
                            for o in options
                            if isinstance(o, dict)
                        ],
                    }
            self._notify(force=True)
            return

        self._send_json(
            {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {"code": -32601, "message": f"Unsupported method: {method}"},
            }
        )

    @staticmethod
    def _pick_allow_option(options: list[Any]) -> str:
        for preferred in ("allow_always", "allow_once"):
            for o in options:
                if isinstance(o, dict) and o.get("kind") == preferred and o.get("optionId"):
                    return str(o["optionId"])
        for o in options:
            if isinstance(o, dict) and o.get("optionId"):
                return str(o["optionId"])
        return "allow_once"

    @staticmethod
    def _pick_reject_option(options: list[Any]) -> str:
        for preferred in ("reject_once", "reject_always", "cancel", "deny"):
            for o in options:
                if isinstance(o, dict) and str(o.get("kind") or "").lower() == preferred and o.get("optionId"):
                    return str(o["optionId"])
        for o in options:
            if isinstance(o, dict) and o.get("optionId"):
                oid = str(o["optionId"])
                if any(k in oid.lower() for k in ("reject", "deny", "decline", "cancel")):
                    return oid
        return "reject_once"

    def resolve_permission(
        self,
        session_id: str,
        perm_id: str,
        option_id: str = "",
        answers: dict[str, list[str]] | None = None,
    ) -> bool:
        with self._lock:
            rpc_id = self._pending_perm_rpc.pop(perm_id, None)
            w = self._workers.get(session_id)
            if w and w.pending_permission and w.pending_permission.get("perm_id") == perm_id:
                w.pending_permission = None
                w.status = "running"
                w.status_detail = "已批准，继续执行中…"
        if rpc_id is None:
            return False
        self._send_json(
            {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {"outcome": {"outcome": "selected", "optionId": option_id}},
            }
        )
        self._notify(force=True)
        return True

    def _apply_kiro_context_usage_locked(self, w: _WorkerRuntime, usage: dict[str, Any]) -> bool:
        if not isinstance(usage, dict):
            return False
        changed = False
        raw_used = usage.get("usedTokens") if "usedTokens" in usage else usage.get("used")
        raw_size = usage.get("contextSize") if "contextSize" in usage else usage.get("size")
        if raw_used is not None:
            try:
                val = int(raw_used)
                if val >= 0 and val != w.used_tokens:
                    w.used_tokens = val
                    changed = True
            except (TypeError, ValueError):
                pass
        if raw_size is not None:
            try:
                val = int(raw_size)
                if val > 0 and val != w.context_size:
                    w.context_size = val
                    changed = True
            except (TypeError, ValueError):
                pass

        pct_raw = usage.get("contextUsagePercentage")
        if pct_raw is None:
            pct_raw = usage.get("usagePercentage")
        pct: float | None = None
        if pct_raw is not None:
            try:
                pct = max(0.0, min(100.0, float(pct_raw)))
            except (TypeError, ValueError):
                pct = None

        breakdown = usage.get("breakdown")
        breakdown_tokens = 0
        if isinstance(breakdown, dict):
            for part in breakdown.values():
                if isinstance(part, dict) and part.get("tokens") is not None:
                    try:
                        breakdown_tokens += max(0, int(part.get("tokens") or 0))
                    except (TypeError, ValueError):
                        pass

        if raw_used is None and breakdown_tokens > 0:
            if breakdown_tokens != w.used_tokens:
                w.used_tokens = breakdown_tokens
                changed = True
            if raw_size is None and pct and pct > 0:
                est_ctx = max(breakdown_tokens, int(round(breakdown_tokens / (pct / 100.0))))
                if est_ctx != w.context_size:
                    w.context_size = est_ctx
                    changed = True
        elif raw_used is None and pct is not None and pct > 0:
            ctx = w.context_size if w.context_size > 0 else 200_000
            used_est = int(round(ctx * pct / 100.0))
            if ctx != w.context_size:
                w.context_size = ctx
                changed = True
            if used_est != w.used_tokens:
                w.used_tokens = used_est
                changed = True
        return changed

    def _handle_kiro_metadata(self, params: dict[str, Any]) -> None:
        sid = str(params.get("sessionId") or "")
        if not sid:
            return
        changed = False
        with self._lock:
            w = self._workers.get(sid)
            if w is None:
                return
            changed = self._apply_kiro_context_usage_locked(w, params)
            nested = params.get("contextUsage")
            if isinstance(nested, dict):
                changed = self._apply_kiro_context_usage_locked(w, nested) or changed
        if changed:
            self._notify(force=False)

    def _apply_config_options_locked(
        self,
        w: _WorkerRuntime,
        config_options: Any,
        *,
        from_session_init: bool = False,
    ) -> bool:
        if not isinstance(config_options, list) or not config_options:
            return False
        driver = self._get_driver()
        changed = False
        saw_model_option = False
        saw_effort_option = False

        for config in config_options:
            if not isinstance(config, dict):
                continue
            config_id = str(config.get("id") or "")
            category = str(config.get("category") or "")
            options = config.get("options") or []
            parsed: list[dict[str, str]] = []
            for option in options:
                if not isinstance(option, dict):
                    continue
                value = str(option.get("value") or "")
                if value:
                    parsed.append({"id": value, "name": str(option.get("name") or value)})

            if (config_id == "model" or category == "model") and parsed:
                saw_model_option = True
                w._model_config_id = config_id or "model"
                if parsed != w.available_models or parsed != self._available_models:
                    changed = True
                w.available_models = parsed
                self._available_models = parsed
                driver.on_models_catalog_updated(self, parsed)
                current = config.get("currentValue")
                if current:
                    cur_s = str(current)
                    w._applied_model = cur_s
                    if not from_session_init or not w.model or driver.override_model_on_init:
                        if w.model != cur_s:
                            changed = True
                        w.model = cur_s
            elif category == "thought_level" or config_id in _EFFORT_CONFIG_IDS:
                saw_effort_option = True
                w._effort_config_id = config_id or "thought_level"
                if parsed != getattr(w, "available_efforts", None):
                    changed = True
                w.available_efforts = parsed
                if parsed:
                    cur_cat = getattr(self, "_available_efforts", None) or []
                    if not cur_cat or len(parsed) >= len(cur_cat):
                        if parsed != cur_cat:
                            changed = True
                        self._available_efforts = list(parsed)
                    current = config.get("currentValue")
                    if current:
                        cur_s = str(current)
                        w._applied_effort = cur_s
                        if not from_session_init or not getattr(w, "reasoning_effort", None):
                            if getattr(w, "reasoning_effort", None) != cur_s:
                                changed = True
                            w.reasoning_effort = cur_s
                else:
                    w._applied_effort = None
                    if not from_session_init and getattr(w, "reasoning_effort", None) is not None:
                        w.reasoning_effort = None
                        changed = True
            elif (config_id in ("mode", "agent") or category == "mode") and parsed:
                w._mode_config_id = config_id or "mode"
                if parsed != w.available_modes or parsed != self._available_modes:
                    changed = True
                w.available_modes = parsed
                self._available_modes = parsed
                current = config.get("currentValue")
                if current:
                    cur_s = str(current)
                    w._applied_mode = cur_s
                    if not from_session_init or not w.mode or w.mode == "auto" or driver.override_mode_on_init:
                        if w.mode != cur_s:
                            changed = True
                        w.mode = cur_s

        # Model switched to one without thought_level support (e.g. Orchestrator removes thought_level from configOptions)
        if saw_model_option and not saw_effort_option:
            if (
                getattr(w, "available_efforts", None)
                or getattr(w, "_effort_config_id", None)
                or getattr(w, "_applied_effort", None)
            ):
                w.available_efforts = []
                w._effort_config_id = None
                w._applied_effort = None
                if not from_session_init:
                    w.reasoning_effort = None
                changed = True
            if driver.on_config_options_without_effort(self, w):
                changed = True

        return changed

    def _capture_session_meta(self, w: _WorkerRuntime, res: dict[str, Any]) -> None:
        driver = self._get_driver()
        had_explicit_effort = bool(getattr(w, "reasoning_effort", None))
        config_options = res.get("configOptions") or []
        if config_options:
            self._apply_config_options_locked(w, config_options, from_session_init=True)

        has_config_models = bool(getattr(w, "_model_config_id", None) and getattr(w, "available_models", None))
        models = (res.get("models") or {}).get("availableModels") or []
        if models and (not has_config_models or driver.prefer_models_field_over_config):
            parsed_models = [
                {"id": str(m.get("modelId") or ""), "name": str(m.get("name") or m.get("modelId") or "")}
                for m in models
                if isinstance(m, dict) and m.get("modelId")
            ]
            if parsed_models:
                w.available_models = parsed_models
                self._available_models = parsed_models
                driver.on_models_catalog_updated(self, parsed_models)
                cur_m = (res.get("models") or {}).get("currentModelId")
                if cur_m:
                    w._applied_model = str(cur_m)
                    if not w.model:
                        w.model = str(cur_m)
                driver.on_models_field_captured(self, w, has_config_models)

        # Normalize persisted legacy suffixed model IDs (e.g. 'gemini-4-neon-high') when engine uses base models + thought_level
        if has_config_models and w.model:
            valid_ids = {m["id"] for m in (getattr(w, "available_models", None) or [])}
            base_m, legacy_eff = split_legacy_model_effort(w.model, valid_ids)
            if base_m and base_m != w.model:
                w.model = base_m
                if legacy_eff and not had_explicit_effort:
                    w.reasoning_effort = legacy_eff

        modes_obj = res.get("modes") or {}
        if isinstance(modes_obj, dict) and modes_obj.get("availableModes") and not getattr(w, "available_modes", None):
            parsed_modes = [
                {"id": str(m.get("id") or ""), "name": str(m.get("name") or m.get("id") or "")}
                for m in modes_obj["availableModes"]
                if isinstance(m, dict) and m.get("id")
            ]
            if parsed_modes:
                w.available_modes = parsed_modes
                self._available_modes = list(parsed_modes)
                if modes_obj.get("currentModeId"):
                    cur_mode = str(modes_obj["currentModeId"])
                    w._applied_mode = cur_mode
                    if driver.override_mode_from_modes_obj and (not w.mode or w.mode == "auto"):
                        w.mode = cur_mode

        driver.on_session_meta_extra(self, w, res)

    def _handle_session_update(self, params: dict[str, Any]) -> None:
        sid = str(params.get("sessionId") or "")
        upd = params.get("update") or {}
        if not sid or not isinstance(upd, dict):
            return

        utype = str(upd.get("sessionUpdate") or upd.get("type") or "")
        should_force = False

        with self._lock:
            w = self._workers.get(sid)
            if w is None:
                return
            now = _utc_now_iso()
            w.last_active_at = now
            replaying = bool(getattr(w, "_replaying_history", False))
            meta_kiro = (upd.get("_meta") or {}).get("kiro") if isinstance(upd.get("_meta"), dict) else None
            if not isinstance(meta_kiro, dict):
                meta_kiro = {}

            # Reconnect can replay old messages. Collect only live assistant
            # chunks after our prompt write and discard pre-tool commentary.
            group = w.group_turn
            if group and group.sent and group.state == "running" and not replaying and not meta_kiro.get("replay"):
                if utype == "tool_call":
                    group.text = ""
                elif utype == "agent_message_chunk":
                    content = upd.get("content")
                    if isinstance(content, dict) and isinstance(content.get("text"), str):
                        group.text = (group.text + content["text"])[:32000]

            # Receiving a live ACP session/update proves the worker is alive & connected:
            # synchronize connection & recover stale hibernated/error state immediately.
            if self.is_alive() and not replaying:
                if utype in (
                    "agent_message_chunk",
                    "agent_thought_chunk",
                    "tool_call",
                    "tool_call_update",
                    "usage_update",
                    "plan",
                ):
                    w._last_stream_mono = time.monotonic()
                if not w.connected:
                    w.connected = True
                    should_force = True
                if w.status == "hibernated":
                    w.status = "running" if w._in_prompt_turn else "idle"
                    w.last_error = None
                    w.status_detail = "正在执行中…" if w._in_prompt_turn else "已热连接，等你下一步输入"
                    should_force = True
                elif w.status == "error" and utype in (
                    "agent_message_chunk",
                    "agent_thought_chunk",
                    "tool_call",
                    "tool_call_update",
                    "plan",
                ):
                    w.status = "running" if w._in_prompt_turn else "idle"
                    w.last_error = None
                    should_force = True

            if utype == "config_option_update":
                if self._apply_config_options_locked(w, upd.get("configOptions") or []):
                    should_force = True
            elif utype == "user_message_chunk":
                content = upd.get("content") or {}
                txt = content.get("text") if isinstance(content, dict) else str(content)
                if txt and (replaying or meta_kiro.get("replay") or self._get_driver().accepts_live_user_message_chunks):
                    target_list = w._replay_messages if replaying else w.messages
                    if w.streaming_message is not None:
                        w.streaming_message.streaming = False
                        if w.streaming_message.text or w.streaming_message.tools:
                            target_list.append(w.streaming_message)
                        w.streaming_message = None
                    msg_id = str(meta_kiro.get("messageId") or "")
                    ts_val = str(meta_kiro.get("timestamp") or now)
                    if (
                        target_list
                        and target_list[-1].role == "user"
                        and msg_id
                        and msg_id == getattr(w, "_replay_last_user_msg_id", "")
                    ):
                        target_list[-1].text += txt
                    else:
                        target_list.append(
                            ChatMessage(
                                id=f"u-{msg_id[:8]}" if msg_id else f"u-{uuid.uuid4().hex[:8]}",
                                role="user",
                                text=txt,
                                created_at=ts_val,
                            )
                        )
                        w._replay_last_user_msg_id = msg_id
            elif utype == "session_info_update":
                title = str(upd.get("title") or "").strip()
                if title and title.lower() != "new session":
                    w.auto_title = title
                    rec = self._store.get(sid)
                    if rec and (not rec.title or rec.title.startswith("会话 ") or rec.title == "新会话"):
                        self._store.patch_record(sid, {"title": title})
                        should_force = True
                if meta_kiro:
                    ctx_usage = meta_kiro.get("contextUsage")
                    if isinstance(ctx_usage, dict):
                        self._apply_kiro_context_usage_locked(w, ctx_usage)
                    elif meta_kiro.get("kind") == "context_usage":
                        self._apply_kiro_context_usage_locked(w, meta_kiro)
                    if replaying and meta_kiro.get("kind") == "turn_end" and w.streaming_message is not None:
                        w.streaming_message.streaming = False
                        if w.streaming_message.text or w.streaming_message.tools:
                            w._replay_messages.append(w.streaming_message)
                        w.streaming_message = None
            elif utype == "usage_update":
                if "used" in upd:
                    w.used_tokens = int(upd.get("used") or 0)
                if "size" in upd:
                    w.context_size = int(upd.get("size") or 0)
            elif utype == "agent_message_chunk":
                if not replaying and not w._in_prompt_turn and w.status not in ("running", "waiting_permission"):
                    pass
                else:
                    content = upd.get("content") or {}
                    txt = content.get("text") if isinstance(content, dict) else str(content)
                    if txt:
                        if w.streaming_message is None:
                            w.streaming_message = ChatMessage(
                                id=f"msg-{uuid.uuid4().hex[:8]}",
                                role="assistant",
                                text="",
                                created_at=str(meta_kiro.get("timestamp") or now),
                                streaming=not replaying,
                            )
                        w.streaming_message.text += txt
                        if not replaying:
                            w.status_detail = "正在流式回复中…"
            elif utype == "agent_thought_chunk":
                if not replaying and not w._in_prompt_turn and w.status not in ("running", "waiting_permission"):
                    pass
                else:
                    content = upd.get("content") or {}
                    txt = content.get("text") if isinstance(content, dict) else str(content)
                    if txt:
                        if w.streaming_message is None:
                            w.streaming_message = ChatMessage(
                                id=f"msg-{uuid.uuid4().hex[:8]}",
                                role="assistant",
                                text="",
                                created_at=str(meta_kiro.get("timestamp") or now),
                                streaming=not replaying,
                            )
                        w.streaming_message.thinking += txt
                        if not replaying:
                            w.status_detail = "正在思考中…"
            elif utype in ("tool_call", "tool_call_update"):
                if not replaying and not w._in_prompt_turn and w.status not in ("running", "waiting_permission"):
                    pass
                else:
                    tc_id = str(upd.get("toolCallId") or upd.get("id") or uuid.uuid4().hex[:6])
                    tool_name = str(upd.get("name") or "")
                    title = str(upd.get("title") or tool_name or "")
                    status = str(upd.get("status") or ("in_progress" if utype == "tool_call" else ""))
                    is_bookkeeping = _is_bookkeeping_tool(tool_name) or _is_bookkeeping_tool(title)
                    if w.streaming_message is None:
                        w.streaming_message = ChatMessage(
                            id=f"msg-{uuid.uuid4().hex[:8]}",
                            role="assistant",
                            text="",
                            created_at=str(meta_kiro.get("timestamp") or now),
                            streaming=not replaying,
                        )
                    elif utype == "tool_call" and w.streaming_message.text.strip() and not is_bookkeeping:
                        # Move pre-tool narration into progress_logs so final report stays clean!
                        w.streaming_message.progress_logs.append(w.streaming_message.text.strip())
                        w.streaming_message.text = ""
                    existing = next((t for t in w.streaming_message.tools if t["id"] == tc_id), None)
                    if existing:
                        if title:
                            existing["title"] = title
                        if status:
                            existing["status"] = status
                    else:
                        w.streaming_message.tools.append(
                            {"id": tc_id, "title": title or "tool", "status": status or "in_progress"}
                        )
                    if not replaying:
                        w.status_detail = f"执行工具：{title or 'tool'}"
                        should_force = True
            elif utype == "plan":
                entries = upd.get("entries") or []
                if isinstance(entries, list):
                    w.live_plan = [
                        {"content": str(e.get("content") or ""), "status": str(e.get("status") or "pending")}
                        for e in entries
                        if isinstance(e, dict)
                    ]
                    should_force = True

        self._notify(force=should_force)

    def _apply_config_update_safe(self, w: _WorkerRuntime, config_options: Any) -> None:
        if not config_options:
            return
        lock = getattr(self, "_lock", None)
        if lock is not None:
            with lock:
                self._apply_config_options_locked(w, config_options)
        else:
            self._apply_config_options_locked(w, config_options)

    def _apply_effort_if_needed(self, w: _WorkerRuntime, target_effort: str | None) -> None:
        clean = (target_effort or "").strip() if isinstance(target_effort, str) else ""
        if not clean:
            return
        effort_cfg_id = getattr(w, "_effort_config_id", None)
        avail_efforts = getattr(w, "available_efforts", None) or []
        avail_models = getattr(w, "available_models", None) or []
        mgr_efforts = getattr(self, "_available_efforts", None) or []
        # Allow probing thought_level when a resumed session returned no configOptions yet (both worker lists empty)
        # while the manager already confirmed this ACP binary supports thought_level.
        if not effort_cfg_id and not avail_efforts:
            if avail_models or not mgr_efforts:
                return
            avail_efforts = mgr_efforts
        valid_efforts = {e["id"] for e in avail_efforts}
        eff_to_apply = clean
        if valid_efforts and eff_to_apply not in valid_efforts:
            # Graceful fallback when switching from a model supporting xhigh to one capping at high
            if eff_to_apply == "xhigh" and "high" in valid_efforts:
                eff_to_apply = "high"
            else:
                return
        if eff_to_apply == getattr(w, "_applied_effort", None):
            w.reasoning_effort = eff_to_apply
            return
        try:
            res = self._rpc_call(
                "session/set_config_option",
                {
                    "sessionId": w.session_id,
                    "configId": effort_cfg_id or "thought_level",
                    "value": eff_to_apply,
                },
                timeout=5.0,
            )
            w._applied_effort = eff_to_apply
            w.reasoning_effort = eff_to_apply
            if isinstance(res, dict) and res.get("configOptions"):
                self._apply_config_update_safe(w, res.get("configOptions"))
        except Exception:
            pass

    def _apply_mode_model_if_needed(
        self,
        w: _WorkerRuntime,
        mode: str | None,
        model: str | None,
        reasoning_effort: str | None = None,
    ) -> None:
        driver = self._get_driver()
        avail_models = getattr(w, "available_models", None) or []
        avail_modes = getattr(w, "available_modes", None) or []
        valid_models = {entry["id"] for entry in avail_models}
        available_mode_ids = {entry["id"] for entry in avail_modes}
        target_model = model
        target_effort = (reasoning_effort.strip() or None) if isinstance(reasoning_effort, str) else None
        if target_model:
            base_m, legacy_eff = split_legacy_model_effort(target_model, valid_models)
            if base_m and base_m != target_model:
                target_model = base_m
                if not target_effort and legacy_eff:
                    target_effort = legacy_eff

        eff_mode = driver.normalize_mode_for_apply(mode, available_mode_ids)
        if eff_mode and eff_mode != w._applied_mode and (not available_mode_ids or eff_mode in available_mode_ids):
            driver.apply_mode_rpc(self, w, eff_mode)

        driver.apply_model_rpc(self, w, target_model, valid_models)
        self._apply_effort_if_needed(w, target_effort)

    def update_worker_config(
        self,
        session_id: str,
        *,
        mode: str | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
    ) -> None:
        """Apply mode/model/reasoning_effort immediately if worker is connected & idle so configOptions stay in sync."""
        with self._lock:
            w = self._workers.get(session_id)
            if w is None:
                return
            if mode is not None:
                w.mode = mode
            if model is not None:
                w.model = model.strip() or None
            if reasoning_effort is not None:
                w.reasoning_effort = reasoning_effort.strip() or None
            can_apply_now = bool(w.connected and self.is_alive() and w.status == "idle" and not w._in_prompt_turn)
            eff_mode = mode
            eff_model = model.strip() or None if isinstance(model, str) else None
            eff_effort = reasoning_effort.strip() or None if isinstance(reasoning_effort, str) else None
        if not can_apply_now:
            return
        self._apply_mode_model_if_needed(w, eff_mode, eff_model, reasoning_effort=eff_effort)
        # Sync any server-normalized model or model-constrained effort back to the persistent store
        with self._lock:
            patch: dict[str, Any] = {}
            if eff_model is not None and w.model:
                patch["model"] = w.model
            if eff_model is not None or eff_effort is not None:
                patch["reasoning_effort"] = w.reasoning_effort or ""
        if patch:
            self._store.patch_record(session_id, patch)
        self._notify(force=True)

    @property
    def engine_name(self) -> str:
        return self.engine

    def capabilities(self) -> EngineCapabilities:
        return engine_capabilities_for(self.engine)

    def preview_session(self, session_id: str, limit: int = 30) -> dict[str, Any]:
        return preview_agy_session(session_id, limit)

    def create_managed(
        self,
        cwd: str,
        title: str = "",
        project: str = "",
        model: str | None = None,
        mode: str = "auto",
        auto_approve: bool = True,
        reasoning_effort: str | None = None,
        initial_prompt: str = "",
    ) -> ManagedRecord:
        return self.create_new_managed(
            cwd=cwd,
            title=title,
            project=project,
            model=model,
            mode=mode,
            prompt=initial_prompt or None,
            auto_approve=auto_approve,
            reasoning_effort=reasoning_effort,
        )

    # --- Public Managed Session Operations ---

    def create_new_managed(
        self,
        cwd: str = "",
        title: str = "",
        project: str = "",
        model: str | None = None,
        mode: str = "auto",
        prompt: str | None = None,
        auto_approve: bool = True,
        reasoning_effort: str | None = None,
    ) -> ManagedRecord:
        driver = self._get_driver()
        if self._ssh_host_cfg:
            run_cwd = cwd.strip() or str(self._ssh_host_cfg.get("default_cwd") or "").strip() or "."
        else:
            run_cwd = cwd.strip() if cwd.strip() else str(Path.home())
            if driver.resolve_cwd_paths and run_cwd and Path(run_cwd).is_dir():
                run_cwd = str(Path(run_cwd).resolve())
            if not Path(run_cwd).is_dir():
                raise ValueError(f"工作目录不存在：{run_cwd}")

        self.ensure_started()
        res = self._rpc_call("session/new", {"cwd": run_cwd, "mcpServers": []}, timeout=35.0 if self._ssh_host_cfg else 25.0)
        sid = str(res.get("sessionId") or "")
        if not sid:
            raise RuntimeError("ACP session/new 未返回 sessionId")

        clean_effort = (reasoning_effort or "").strip() or None
        rec = self._store.register_managed(
            work_id=sid,
            cwd=run_cwd,
            title=title or "新会话",
            project=project,
            model=model,
            mode=mode,
            reasoning_effort=clean_effort,
            auto_approve=auto_approve,
            source_type=self.engine,
            ssh_host=self._ssh_host_id,
            ssh_label=self._ssh_label,
        )
        w = _WorkerRuntime(sid, run_cwd, rec, driver=driver)
        w.connected = True
        w.status = "idle"
        w.status_detail = "已就绪，可以直接发消息"
        self._capture_session_meta(w, res)
        with self._lock:
            self._workers[sid] = w
            known_avail_models = list(w.available_models or self._available_models or [])
            known_avail_efforts = list(w.available_efforts or self._available_efforts or [])

        requested_model = (model or "").strip() or None
        eff_model, eff_effort = driver.select_initial_model_and_effort(
            self,
            w,
            requested_model,
            clean_effort,
            known_avail_models,
            known_avail_efforts,
        )

        self._apply_mode_model_if_needed(w, mode, eff_model, reasoning_effort=eff_effort)
        if hasattr(self._store, "patch_record"):
            self._store.patch_record(
                sid,
                {
                    "mode": w.mode,
                    "model": w.model,
                    "reasoning_effort": w.reasoning_effort or "",
                },
            )
        self._store.log_journal(f"[Swarm] 新建托管会话 {sid[:8]} ({run_cwd})")
        self._notify(force=True)

        if prompt and prompt.strip():
            self.send_prompt(
                sid,
                prompt.strip(),
                mode=w.mode,
                model=w.model,
                auto_approve=auto_approve,
                reasoning_effort=w.reasoning_effort,
            )
        return self._store.get(sid) or rec

    def adopt_existing_managed(
        self,
        session_id: str,
        cwd: str = "",
        title: str = "",
        project: str = "",
        auto_approve: bool = True,
        mode: str = "auto",
        release_pid: int | None = None,
    ) -> ManagedRecord:
        if release_pid:
            self.terminate_external_pid(release_pid)
            self._store.log_journal(f"[Swarm] 已关闭外部旧终端 PID {release_pid}，准备接管 {session_id[:8]}")

        driver = self._get_driver()
        run_cwd = cwd.strip() if (cwd and Path(cwd.strip()).is_dir()) else str(Path.home())
        if driver.resolve_cwd_paths:
            run_cwd = str(Path(run_cwd).resolve())
        self.ensure_started()

        res: dict[str, Any] = {}
        ok = False
        last_err: Exception | None = None
        for method in ("session/resume", "session/load"):
            try:
                res = self._rpc_call(
                    method,
                    {"sessionId": session_id, "cwd": run_cwd, "mcpServers": []},
                    timeout=45.0,
                )
                ok = True
                break
            except Exception as exc:
                last_err = exc
        if not ok:
            raise RuntimeError(f"接管历史会话失败：{last_err}")

        rec = self._store.register_managed(
            work_id=session_id,
            cwd=run_cwd,
            title=title,
            project=project,
            mode=mode,
            auto_approve=auto_approve,
            source_type=self.engine,
        )
        w = _WorkerRuntime(session_id, run_cwd, rec)
        w.connected = True
        w.status = "idle"
        w.status_detail = "已接管并热连接，可以直接继续聊"
        self._capture_session_meta(w, res)
        with self._lock:
            self._workers[session_id] = w

        self._apply_mode_model_if_needed(w, mode, rec.model or w.model, reasoning_effort=rec.reasoning_effort or w.reasoning_effort)
        self._store.log_journal(f"[Swarm] 接管历史会话 {session_id[:8]} ({run_cwd})")
        self._notify(force=True)
        return self._store.get(session_id) or rec

    def fork_existing_managed(
        self,
        session_id: str,
        cwd: str = "",
        title: str = "",
        project: str = "",
        auto_approve: bool = True,
        mode: str = "auto",
        *,
        guest_readonly: bool = False,
    ) -> ManagedRecord:
        """Fork an existing session via ACP `session/fork` without disturbing any running external terminal."""
        driver = self._get_driver()
        run_cwd = cwd.strip() if (cwd and Path(cwd.strip()).is_dir()) else str(Path.home())
        if driver.resolve_cwd_paths:
            run_cwd = str(Path(run_cwd).resolve())
        self.ensure_started()

        res = self._rpc_call(
            "session/fork",
            {"sessionId": session_id, "cwd": run_cwd, "mcpServers": []},
            timeout=45.0,
        )
        new_sid = str(res.get("sessionId") or "")
        if not new_sid:
            raise RuntimeError("ACP session/fork 未返回新的 sessionId")

        fork_title = (
            title.strip()
            if (guest_readonly and title.strip())
            else (f"{title.strip()} (Fork)" if title.strip() else f"Fork {session_id[:8]}")
        )
        eff_mode = "plan" if guest_readonly else mode
        rec = self._store.register_managed(
            work_id=new_sid,
            cwd=run_cwd,
            title=fork_title,
            project=project,
            mode=eff_mode,
            auto_approve=False if guest_readonly else auto_approve,
            guest_readonly=guest_readonly,
            source_type=self.engine,
        )
        w = _WorkerRuntime(new_sid, run_cwd, rec, driver=driver)
        if not w.messages:
            w.messages = driver.load_fork_fallback_messages(self, session_id)
        w.connected = True
        w.status = "idle"
        w.status_detail = f"已从 {session_id[:8]} 分叉独立会话，不干扰原终端"
        self._capture_session_meta(w, res)
        with self._lock:
            self._workers[new_sid] = w

        self._apply_mode_model_if_needed(w, mode, rec.model or w.model, reasoning_effort=rec.reasoning_effort or w.reasoning_effort)
        self._store.log_journal(f"[Swarm] 从 {session_id[:8]} Fork 出独立会话 {new_sid[:8]} ({run_cwd})")
        self._notify(force=True)
        return self._store.get(new_sid) or rec

    def rollback_managed(
        self,
        session_id: str,
        *,
        message_id: str = "",
        turn_id: str = "",
        mode: str = "after",
        in_place: bool = True,
        title: str = "",
    ) -> dict[str, Any]:
        """Soft-rollback an ACP session (`agy` / `opencode` / `kiro`) by opening a fresh session
        in the same workspace and lazily injecting the truncated context on the next user turn."""
        rec = self._store.get(session_id)
        if rec is None:
            raise ValueError("该会话尚未加入 Swarmunity 管理列表")
        with self._lock:
            cur_w = self._workers.get(session_id)
            if cur_w and (cur_w.status in ("running", "waiting_permission") or cur_w.group_turn or cur_w._in_prompt_turn):
                raise WorkerBusy("当前会话正在运行或等待权限确认，请先停止后再回滚")

        msgs = self.get_messages(session_id)
        clean_mode = "before" if str(mode or "").strip().lower() == "before" else "after"
        prefill_text = ""
        kept_msgs: list[ChatMessage] = [m.model_copy(deep=True) for m in msgs]
        dropped_count = 0

        if message_id:
            target_idx = next((i for i, m in enumerate(msgs) if m.id == message_id), -1)
            if target_idx < 0:
                raise ValueError("未找到目标消息，请刷新会话后重试")
            target_msg = msgs[target_idx]
            if clean_mode == "before":
                prefill_text = target_msg.text if target_msg.role == "user" else ""
                kept_msgs = [m.model_copy(deep=True) for m in msgs[:target_idx]]
                dropped_count = len(msgs) - target_idx
            else:
                kept_msgs = [m.model_copy(deep=True) for m in msgs[: target_idx + 1]]
                dropped_count = len(msgs) - (target_idx + 1)

        if self._ssh_host_cfg:
            run_cwd = rec.cwd.strip() or str(self._ssh_host_cfg.get("default_cwd") or "").strip() or "."
        else:
            run_cwd = rec.cwd.strip() if (rec.cwd and Path(rec.cwd.strip()).is_dir()) else str(Path.home())
            if self._get_driver().resolve_cwd_paths and Path(run_cwd).is_dir():
                run_cwd = str(Path(run_cwd).resolve())

        self.ensure_started()
        res = self._rpc_call("session/new", {"cwd": run_cwd, "mcpServers": []}, timeout=35.0 if self._ssh_host_cfg else 25.0)
        new_sid = str(res.get("sessionId") or "")
        if not new_sid:
            raise RuntimeError("ACP session/new 未返回新的 sessionId")

        replay_ctx = build_rollback_replay_context(kept_msgs)
        eff_mode = "read-only" if rec.guest_readonly else (rec.mode or "auto")

        if in_place:
            was_connected = bool(cur_w and cur_w.connected)
            new_rec = self._store.rebind_managed_id(
                session_id,
                new_sid,
                title=title.strip() or None,
                cwd=run_cwd,
                mode=eff_mode,
            )
            new_w = _WorkerRuntime(new_sid, run_cwd, new_rec)
            new_w.connected = True
            new_w.status = "idle"
            new_w.messages = kept_msgs
            new_w._pending_rollback_context = replay_ctx
            new_w.status_detail = (
                f"已软回滚至目标节点（新会话 {new_sid[:8]}，发送下条消息时自动注入截断上下文）"
                if replay_ctx
                else f"已回滚到开端（新会话 {new_sid[:8]}）"
            )
            self._capture_session_meta(new_w, res)
            with self._lock:
                self._workers.pop(session_id, None)
                self._workers[new_sid] = new_w
            if was_connected and new_sid != session_id and self.is_alive():
                try:
                    self._rpc_call("session/close", {"sessionId": session_id}, timeout=6.0)
                except Exception:
                    pass
        else:
            branch_title = title.strip() or f"{rec.title} (回滚分支)"
            new_rec = self._store.register_managed(
                work_id=new_sid,
                cwd=run_cwd,
                title=branch_title,
                project=rec.project,
                model=rec.model,
                mode=eff_mode,
                reasoning_effort=rec.reasoning_effort,
                auto_approve=rec.auto_approve,
                guest_readonly=rec.guest_readonly,
                source_type=self.engine,
                ssh_host=rec.ssh_host,
                ssh_label=rec.ssh_label,
            )
            new_w = _WorkerRuntime(new_sid, run_cwd, new_rec)
            new_w.connected = True
            new_w.status = "idle"
            new_w.messages = kept_msgs
            new_w._pending_rollback_context = replay_ctx
            new_w.status_detail = f"已从 {session_id[:8]} 软回滚并创建分支会话"
            self._capture_session_meta(new_w, res)
            with self._lock:
                self._workers[new_sid] = new_w

        self._apply_mode_model_if_needed(
            new_w,
            eff_mode,
            rec.model or new_w.model,
            reasoning_effort=rec.reasoning_effort or new_w.reasoning_effort,
        )
        cap = self.capabilities()
        self._store.log_journal(
            f"[Swarm:{self.engine}] 软回滚 {session_id[:8]} -> {new_sid[:8]} (mode={clean_mode}, in_place={in_place}, dropped={dropped_count})"
        )
        self._notify(force=True)
        return {
            "ok": True,
            "engine": self.engine,
            "rollback_mode": cap.rollback_mode,
            "in_place": bool(in_place),
            "old_work_id": session_id,
            "new_work_id": new_sid,
            "target_turn_id": "",
            "dropped_messages": dropped_count,
            "kept_messages": len(kept_msgs),
            "prefill_text": prefill_text,
            "record": new_rec.model_dump(),
        }

    def _resume_session_rpc(self, session_id: str, run_cwd: str) -> dict[str, Any]:
        last_err: Exception | None = None
        for method in ("session/resume", "session/load"):
            try:
                return self._rpc_call(
                    method,
                    {"sessionId": session_id, "cwd": run_cwd, "mcpServers": []},
                    timeout=45.0,
                )
            except Exception as exc:
                last_err = exc
        raise RuntimeError(f"恢复会话失败：{last_err}")

    def _ensure_worker_connected(self, session_id: str, force_reconnect: bool = False) -> _WorkerRuntime:
        rec = self._store.get(session_id)
        if rec is None:
            raise ValueError("该会话尚未加入 Swarmunity 管理列表")
        with self._lock:
            w = self._workers.get(session_id)
            if w is None:
                w = _WorkerRuntime(session_id, rec.cwd, rec)
                self._workers[session_id] = w
            if not force_reconnect and w.connected and self.is_alive():
                return w

        # Transparently reconnect hibernated worker via session/resume (with session/load fallback)
        self.ensure_started()
        if self._ssh_host_cfg:
            run_cwd = w.cwd.strip() or str(self._ssh_host_cfg.get("default_cwd") or "").strip() or "."
        else:
            run_cwd = w.cwd if (w.cwd and Path(w.cwd).is_dir()) else str(Path.home())
        try:
            res = self._resume_session_rpc(session_id, run_cwd)
        except Exception:
            # Transient resume hiccup fallback: brief backoff + ensure ACP alive, then retry once
            if self.is_alive():
                time.sleep(0.8)
            else:
                self.ensure_started()
            res = self._resume_session_rpc(session_id, run_cwd)
        with self._lock:
            self._sync_transcript_if_disconnected_locked(w)
            w.connected = True
            w.last_error = None
            if w.status != "running":
                w.status = "idle"
            self._capture_session_meta(w, res)
        return w

    def _save_uploaded_images(self, images: list[dict[str, str]]) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
        """Persist uploaded images to data/uploads/ for lightweight UI rendering and build ACP image blocks."""
        uploads_dir = DATA_DIR / "uploads"
        uploads_dir.mkdir(parents=True, exist_ok=True)
        ui_refs: list[dict[str, str]] = []
        acp_blocks: list[dict[str, Any]] = []
        for idx, img in enumerate(images):
            mime = str(img.get("mime_type") or "image/png").strip() or "image/png"
            existing_url = str(img.get("url") or "").strip()
            if existing_url.startswith("/api/uploads/"):
                fname = existing_url[len("/api/uploads/"):]
                if fname and "/" not in fname and "\\" not in fname and ".." not in fname:
                    fpath = uploads_dir / fname
                    if fpath.is_file():
                        try:
                            raw_bytes = fpath.read_bytes()
                            real_mime = sniff_image_mime(raw_bytes, mime)
                            raw_b64 = base64.b64encode(raw_bytes).decode("ascii")
                            name = str(img.get("name") or fname)
                            ui_refs.append({"url": f"/api/uploads/{fname}", "mime_type": real_mime, "name": name})
                            acp_blocks.append({"type": "image", "mimeType": real_mime, "data": raw_b64})
                            continue
                        except Exception:
                            pass
            raw_b64 = str(img.get("data") or "").strip()
            if "," in raw_b64 and raw_b64.startswith("data:"):
                raw_b64 = raw_b64.split(",", 1)[1]
            if not raw_b64:
                continue
            try:
                raw_bytes = base64.b64decode(raw_b64)
            except Exception:
                continue
            real_mime = sniff_image_mime(raw_bytes, mime)
            ext = image_ext_for_mime(real_mime)
            fname = f"img-{int(time.time() * 1000)}-{uuid.uuid4().hex[:6]}{ext}"
            try:
                (uploads_dir / fname).write_bytes(raw_bytes)
            except Exception:
                continue
            name = str(img.get("name") or f"图片{idx + 1}{ext}")
            ui_refs.append({"url": f"/api/uploads/{fname}", "mime_type": real_mime, "name": name})
            acp_blocks.append({"type": "image", "mimeType": real_mime, "data": raw_b64})
        return ui_refs, acp_blocks

    def wake_worker(self, session_id: str) -> SwarmWorkerState:
        """Explicitly wake a hibernated managed worker into a warm ACP connection."""
        already_connected_state: SwarmWorkerState | None = None
        recovered_state = False
        with self._lock:
            w = self._workers.get(session_id)
            if w is not None and w.status == "running":
                return w.to_state()
            if w is not None and w.connected and self.is_alive():
                if w.status in ("hibernated", "error"):
                    w.status = "idle"
                    w.last_error = None
                    w.status_detail = "已热连接，等你下一步输入"
                    w.last_active_at = _utc_now_iso()
                    recovered_state = True
                already_connected_state = w.to_state()
            elif w is not None:
                w.status_detail = "正在唤醒休眠 Worker…"
                w.last_error = None
        if already_connected_state is not None:
            if recovered_state:
                self._notify(force=True)
            return already_connected_state
        self._notify(force=True)
        try:
            w = self._ensure_worker_connected(session_id)
        except Exception as exc:
            with self._lock:
                cur = self._workers.get(session_id)
                if cur is not None and cur.status != "running":
                    if not (cur.connected and self.is_alive()):
                        cur.connected = False
                        cur.status = "hibernated"
                    cur.last_error = str(exc)
                    cur.status_detail = f"唤醒失败：{str(exc)[:80]}"
            self._notify(force=True)
            raise
        with self._lock:
            if w.status != "running":
                w.connected = True
                w.status = "idle"
                w.last_error = None
                w.status_detail = "已热唤醒，等你下一步输入"
                w.last_active_at = _utc_now_iso()
            st = w.to_state()
        self._notify(force=True)
        return st

    def send_prompt(
        self,
        session_id: str,
        prompt: str = "",
        mode: str | None = None,
        model: str | None = None,
        idea_id: str | None = None,
        auto_approve: bool | None = None,
        images: list[dict[str, str]] | None = None,
        files: list[dict[str, Any]] | None = None,
        *,
        group_turn: GroupTurn | None = None,
        reasoning_effort: str | None = None,
    ) -> SwarmWorkerState:
        clean_prompt = (prompt or "").strip()
        ui_images, acp_image_blocks = ([], []) if group_turn else self._save_uploaded_images(images or [])
        ui_files, resolved_files = ([], []) if group_turn else resolve_session_files(files, uploads_dir=DATA_DIR / "uploads")
        if not clean_prompt and not (acp_image_blocks or (group_turn and images)) and not ui_files:
            raise ValueError("请输入文字、粘贴图片或附带至少一个文件")

        rec = self._store.get(session_id)
        if rec is None:
            raise ValueError("该会话尚未加入 Swarmunity 管理列表")

        now = _utc_now_iso()
        prompt_blocks: list[dict[str, Any]] = []
        file_prompt_block = format_files_prompt_block(resolved_files)
        text_parts: list[str] = []
        if file_prompt_block:
            text_parts.append(file_prompt_block)
        if clean_prompt:
            text_parts.append(clean_prompt)
        elif file_prompt_block and not (acp_image_blocks or (group_turn and images)):
            text_parts.append("请查看并处理以上附带的本地文件。")
        if text_parts:
            prompt_blocks.append({"type": "text", "text": "\n\n".join(text_parts)})

        if group_turn and (group_turn.engine != self.engine or rec.source_type != group_turn.engine):
            raise ValueError("群聊授权的引擎已变更")
        with self._lock:
            w = self._workers.get(session_id)
            if w is None:
                w = _WorkerRuntime(session_id, rec.cwd, rec)
                self._workers[session_id] = w
            if w.status in ("running", "waiting_permission") or w.group_turn or (group_turn and w._in_prompt_turn):
                raise WorkerBusy("当前轮次还在执行中，请等它说完或先点「打断」")
            # Busy attempts are retried. Persist only once the worker accepts
            # this validated batch and never submit a partial visual prompt.
            if group_turn and images:
                if not self._get_driver().supports_group_turn_images or any("url" in image for image in images):
                    raise ValueError("仅 agy 可接收本轮上传的群聊图片")
                ui_images, acp_image_blocks = self._save_uploaded_images(images)
                if len(acp_image_blocks) != len(images):
                    raise ValueError("群聊图片未能完整保存")
            prompt_blocks.extend(acp_image_blocks)
            w.group_turn = group_turn
            if auto_approve is not None:
                w.auto_approve = auto_approve
            if reasoning_effort is not None:
                w.reasoning_effort = reasoning_effort.strip() or None
            eff_effort = w.reasoning_effort
            eff_model = (model or "").strip() or w.model
            needs_wake = not (w.connected and self.is_alive())
            w.status = "running"
            w.status_detail = "正在唤醒休眠 Worker…" if needs_wake else "正在思考…"
            w.last_error = None
            w.last_active_at = now
            w._last_stream_mono = time.monotonic()
            w._auto_reconciling = False
            w._auto_reconcile_reason = ""
            w._pending_steer = None
            rollback_ctx = w._pending_rollback_context
            if rollback_ctx:
                w._pending_rollback_context = ""
                if prompt_blocks and prompt_blocks[0].get("type") == "text":
                    prompt_blocks[0] = {
                        "type": "text",
                        "text": rollback_ctx + str(prompt_blocks[0].get("text") or ""),
                    }
                else:
                    prompt_blocks.insert(0, {"type": "text", "text": rollback_ctx})
            w._turn_gen += 1
            my_turn_gen = w._turn_gen
            w.messages.append(
                ChatMessage(
                    id=f"u-{uuid.uuid4().hex[:8]}",
                    role="user",
                    text=clean_prompt,
                    images=ui_images,
                    files=ui_files,
                    created_at=now,
                )
            )
            w.streaming_message = ChatMessage(
                id=f"a-{uuid.uuid4().hex[:8]}",
                role="assistant",
                text="",
                created_at=now,
                streaming=True,
            )
            st = w.to_state()

        if idea_id:
            self._store.update_idea(session_id, idea_id, status="sent")
        if not group_turn:
            self._store.patch_record(
                session_id,
                {
                    "mode": mode or w.mode,
                    "model": model or w.model,
                    "reasoning_effort": w.reasoning_effort or "",
                    "auto_approve": w.auto_approve,
                },
            )
        self._notify(force=True)

        threading.Thread(
            target=self._run_prompt_turn,
            args=(session_id, prompt_blocks, mode, eff_model, group_turn),
            daemon=True,
        ).start()
        return st

    def steer_prompt(
        self,
        session_id: str,
        prompt: str = "",
        idea_id: str | None = None,
        images: list[dict[str, str]] | None = None,
        files: list[dict[str, Any]] | None = None,
    ) -> tuple[SwarmWorkerState, str]:
        """Interject a message into an active turn (native concurrent ACP prompt for `agy`, cancel-and-resume for others).

        If the worker has already become idle by the time this runs, falls back seamlessly to `send_prompt`.
        Returns `(state, delivery_mode)` where `delivery_mode` is `"steered"`, `"queued_interrupt"`, or `"sent"`.
        """
        clean_prompt = (prompt or "").strip()
        ui_images, acp_image_blocks = self._save_uploaded_images(images or [])
        ui_files, resolved_files = resolve_session_files(files, uploads_dir=DATA_DIR / "uploads")
        if not clean_prompt and not acp_image_blocks and not ui_files:
            raise ValueError("插话内容、图片与文件不能同时为空")

        rec = self._store.get(session_id)
        if rec is None:
            raise ValueError("该会话尚未加入 Swarmunity 管理列表")

        now = _utc_now_iso()
        prompt_blocks: list[dict[str, Any]] = []
        file_prompt_block = format_files_prompt_block(resolved_files)
        text_parts: list[str] = []
        if file_prompt_block:
            text_parts.append(file_prompt_block)
        if clean_prompt:
            text_parts.append(clean_prompt)
        elif file_prompt_block and not acp_image_blocks:
            text_parts.append("请查看并处理以上附带的本地文件。")
        if text_parts:
            prompt_blocks.append({"type": "text", "text": "\n\n".join(text_parts)})
        prompt_blocks.extend(acp_image_blocks)

        need_fallback_send = False
        need_cancel_interrupt = False
        my_turn_gen = 0
        eff_mode: str | None = None
        eff_model: str | None = None
        eff_effort: str | None = None

        with self._lock:
            w = self._workers.get(session_id)
            if w is None or w.status not in ("running", "waiting_permission"):
                need_fallback_send = True
            elif w.group_turn:
                raise WorkerBusy("群聊投递进行中，暂不支持插话")
            elif w.status == "waiting_permission":
                raise WorkerBusy("当前正在等待权限确认，请先处理权限卡片")
            elif self._get_driver().supports_concurrent_steer and w.connected and self.is_alive():
                # Native agy ACP interjection: concurrent session/prompt smoothly supersedes the active turn
                w._turn_gen += 1
                my_turn_gen = w._turn_gen
                w._in_prompt_turn = True
                w._pending_steer = None
                w._last_stream_mono = time.monotonic()
                w._auto_reconciling = False
                w._auto_reconcile_reason = ""
                if w.streaming_message is not None:
                    if w.streaming_message.text or w.streaming_message.tools or w.streaming_message.thinking:
                        w.streaming_message.streaming = False
                        w.messages.append(w.streaming_message)
                w.messages.append(
                    ChatMessage(
                        id=f"u-{uuid.uuid4().hex[:8]}",
                        role="user",
                        text=clean_prompt,
                        images=ui_images,
                        files=ui_files,
                        created_at=now,
                    )
                )
                w.streaming_message = ChatMessage(
                    id=f"a-{uuid.uuid4().hex[:8]}",
                    role="assistant",
                    text="",
                    created_at=now,
                    streaming=True,
                )
                w.status = "running"
                w.status_detail = "⚡ 已插话，正在同步给 Agent…"
                w.last_error = None
                w.last_active_at = now
                eff_mode = w.mode
                eff_model = w.model
                eff_effort = w.reasoning_effort
                st = w.to_state()
            elif w.connected and self.is_alive():
                # Non-agy ACP engines (opencode / kiro): cancel current turn and immediately launch this steer message
                w._pending_steer = {
                    "prompt": clean_prompt,
                    "idea_id": idea_id,
                    "images": list(images or []),
                    "files": list(files or []),
                }
                w.status_detail = "⚡ 正在打断当前轮次并插话…"
                need_cancel_interrupt = True
                st = w.to_state()
            else:
                raise WorkerBusy("当前会话正在唤醒中，请稍候 1 秒后再点插话")

        if need_fallback_send:
            st = self.send_prompt(
                session_id,
                clean_prompt,
                idea_id=idea_id,
                images=images,
                files=files,
            )
            return st, "sent"

        if need_cancel_interrupt:
            try:
                self._rpc_notify("session/cancel", {"sessionId": session_id})
            except Exception:
                with self._lock:
                    w_c = self._workers.get(session_id)
                    if w_c:
                        w_c._pending_steer = None
                raise
            self._notify(force=True)
            return st, "queued_interrupt"

        if idea_id:
            self._store.update_idea(session_id, idea_id, status="sent")
        self._notify(force=True)

        threading.Thread(
            target=self._run_prompt_turn,
            args=(session_id, prompt_blocks, eff_mode, eff_model, None, eff_effort, my_turn_gen),
            daemon=True,
        ).start()
        return st, "steered"

    def _run_prompt_turn(
        self,
        session_id: str,
        prompt_blocks: list[dict[str, Any]],
        mode: str | None,
        model: str | None,
        group_turn: GroupTurn | None = None,
        reasoning_effort: str | None = None,
        turn_gen: int | None = None,
    ) -> None:
        with self._lock:
            w0 = self._workers.get(session_id)
            if w0 is not None:
                if turn_gen is None:
                    turn_gen = w0._turn_gen
                w0._in_prompt_turn = True
                if reasoning_effort is None:
                    reasoning_effort = getattr(w0, "reasoning_effort", None)
        try:
            with self._lock:
                w = self._workers.get(session_id)
                needs_wake = w is None or not (w.connected and self.is_alive())
            if needs_wake:
                w = self._ensure_worker_connected(session_id)
                with self._lock:
                    if w.group_turn is not group_turn:
                        return
                    w.connected = True
                    w.status = "running"
                    w.last_error = None
                    w.status_detail = "已唤醒，正在思考…"
                self._notify(force=True)
            if w is None:
                if group_turn:
                    group_turn.finish("failed")
                return
            self._apply_mode_model_if_needed(w, mode, model, reasoning_effort=reasoning_effort)
            try:
                res = self._rpc_call(
                    "session/prompt",
                    {
                        "sessionId": session_id,
                        "prompt": prompt_blocks,
                    },
                    timeout=None,
                    **({"group_turn": group_turn} if group_turn else {}),
                )
            except Exception as first_exc:
                # A disconnect may be a lost acknowledgement. Room dispatch
                # must not retry an externally assigned prompt implicitly.
                if group_turn:
                    raise
                # Auto-recover on cold-start hiccup, stale ACP session ("Session not found"),
                # or transient network/API EOF before any assistant output has been emitted.
                with self._lock:
                    cur = self._workers.get(session_id)
                    had_output = bool(
                        cur and cur.streaming_message and (cur.streaming_message.text or cur.streaming_message.tools)
                    )
                    is_cold = bool(cur and cur.turn_count == 0)
                if not had_output and (is_cold or _is_retryable_rpc_error(first_exc)):
                    reason_tag = "冷启动首轮" if is_cold else "会话瞬断/重试"
                    self._store.log_journal(
                        f"[Swarm] {session_id[:8]} {reason_tag}遇到瞬态异常，自动重连重试：{first_exc}"
                    )
                    with self._lock:
                        cur = self._workers.get(session_id)
                        if cur:
                            cur.status = "running"
                            cur.last_error = None
                            cur.status_detail = "检测到瞬时断连，正在自动重连重试…"
                    self._notify(force=True)
                    time.sleep(1.2)
                    w = self._ensure_worker_connected(session_id, force_reconnect=True)
                    with self._lock:
                        w.connected = True
                        w.status = "running"
                        w.last_error = None
                        w.status_detail = "自动重连成功，正在重新发送…"
                    self._notify(force=True)
                    self._apply_mode_model_if_needed(w, mode, model, reasoning_effort=reasoning_effort)
                    res = self._rpc_call(
                        "session/prompt",
                        {
                            "sessionId": session_id,
                            "prompt": prompt_blocks,
                        },
                        timeout=None,
                    )
                else:
                    raise
            stop_reason = str(res.get("stopReason") or ("unknown" if group_turn else "end_turn"))
            should_auto_next = False
            alert_title = ""
            alert_reason = ""
            pending_steer: dict[str, Any] | None = None

            with self._lock:
                w = self._workers.get(session_id)
                if w and turn_gen is not None and w._turn_gen != turn_gen:
                    # Superseded by a newer concurrent steer prompt; let the newer turn own completion & state.
                    return
                auto_reconcile_reason = ""
                if w and stop_reason == "cancelled" and w._auto_reconciling:
                    auto_reconcile_reason = w._auto_reconcile_reason or "已回复完成（自动同步结束状态）"
                    w._auto_reconciling = False
                    w._auto_reconcile_reason = ""
                    stop_reason = "end_turn"
                elif w:
                    w._auto_reconciling = False
                    w._auto_reconcile_reason = ""
                if group_turn:
                    if not w or w.group_turn is not group_turn:
                        group_turn.finish("unknown")
                        return
                    outcome = {"end_turn": "done", "cancelled": "cancelled"}.get(stop_reason, "failed")
                    group_turn.finish(outcome, group_turn.text)
                    w.group_turn = None
                    w.pending_permission = None
                if w:
                    pending_steer = w._pending_steer
                    w._pending_steer = None
                    w.connected = True
                    w.turn_count += 1
                    w.last_error = None
                    w.last_active_at = _utc_now_iso()
                    w._last_stream_mono = 0.0
                    if w.streaming_message is not None:
                        w.streaming_message.streaming = False
                        settled_tool_st = "cancelled" if stop_reason == "cancelled" else "completed"
                        for t in (w.streaming_message.tools or []):
                            if isinstance(t, dict) and str(t.get("status") or "").lower() == "in_progress":
                                t["status"] = settled_tool_st
                        if w.streaming_message.text or w.streaming_message.tools:
                            w.messages.append(w.streaming_message)
                        w.streaming_message = None
                    w._transcript_sig = _transcript_signature(session_id)
                    w._in_prompt_turn = False
                    w.status = "idle"
                    w.status_detail = (
                        "⚡ 正在发送插话…"
                        if pending_steer
                        else (
                            auto_reconcile_reason
                            if auto_reconcile_reason
                            else (
                                "已打断，等你下一步输入"
                                if stop_reason == "cancelled"
                                else "已回复完成，等你下一步输入"
                            )
                        )
                    )
                    should_auto_next = (stop_reason != "cancelled") and not pending_steer
                    rec = self._store.get(session_id)
                    alert_title = (rec.title if rec else "") or w.auto_title or session_id[:8]
                    alert_reason = w.status_detail

            if stop_reason == "cancelled" and not pending_steer:
                self._store.revert_ready_ideas_to_draft(session_id)

            queued_next = None
            if should_auto_next:
                rec = self._store.get(session_id)
                queued_next = next((i for i in (rec.ideas if rec else []) if i.status == "ready"), None)

            self._notify(force=True)
            if pending_steer:
                self.send_prompt(
                    session_id,
                    str(pending_steer.get("prompt") or ""),
                    idea_id=pending_steer.get("idea_id"),
                    images=list(pending_steer.get("images") or []),
                    files=list(pending_steer.get("files") or []),
                )
            elif queued_next:
                self.send_prompt(
                    session_id,
                    queued_next.text,
                    idea_id=queued_next.id,
                    images=list(queued_next.images or []),
                    files=list(queued_next.files or []),
                )
            elif self._on_alert and alert_title:
                self._on_alert(session_id, alert_title, "waiting_input", alert_reason)

        except Exception as exc:
            err_msg = str(exc).strip() or type(exc).__name__
            with self._lock:
                w_chk = self._workers.get(session_id)
                if w_chk and turn_gen is not None and w_chk._turn_gen != turn_gen:
                    return
            self._store.log_journal(f"[Swarm ERROR] {session_id[:8]}: {err_msg[:300]}")
            self._store.revert_ready_ideas_to_draft(session_id)
            with self._lock:
                w = self._workers.get(session_id)
                if group_turn:
                    if not w or w.group_turn is not group_turn:
                        group_turn.finish("unknown")
                        return
                    group_turn.finish("unknown" if group_turn.sent else "failed")
                    w.group_turn = None
                if w:
                    w._pending_steer = None
                    if w.streaming_message is not None:
                        w.streaming_message.streaming = False
                        for t in (w.streaming_message.tools or []):
                            if isinstance(t, dict) and str(t.get("status") or "").lower() == "in_progress":
                                t["status"] = "failed"
                        if w.streaming_message.text or w.streaming_message.tools:
                            w.messages.append(w.streaming_message)
                        w.streaming_message = None
                    if _is_disconnect_rpc_error(err_msg) or not self.is_alive():
                        w.connected = False
                    w.messages.append(
                        ChatMessage(
                            id=f"e-{uuid.uuid4().hex[:8]}",
                            role="error",
                            text=err_msg,
                            created_at=_utc_now_iso(),
                        )
                    )
                    w._in_prompt_turn = False
                    w.status = "error"
                    w.last_error = err_msg
                    w.status_detail = f"出错：{err_msg[:80]}"
                    w.last_active_at = _utc_now_iso()
            self._notify(force=True)
        finally:
            with self._lock:
                w_end = self._workers.get(session_id)
                if w_end is not None and (turn_gen is None or w_end._turn_gen == turn_gen):
                    w_end._in_prompt_turn = False

    def control_group_turn(self, group: GroupTurn, req: GroupTurnRequest) -> str:
        if req.op == "steer":
            return "unsupported"
        with self._lock:
            worker = self._workers.get(req.work_id)
            if not worker or worker.group_turn is not group:
                return "cancelled"
            if not group.sent:
                group.finish("cancelled")
                return "cancelled"
            try:
                self._rpc_notify("session/cancel", {"sessionId": req.work_id})
            except Exception:
                return "unknown"
            group.finish("cancelled")
            return "cancelled"

    def cancel_worker(self, session_id: str) -> bool:
        with self._lock:
            w = self._workers.get(session_id)
            if not w or not w.connected or not self.is_alive():
                return False
            w.status_detail = "正在打断…"
        self._rpc_notify("session/cancel", {"sessionId": session_id})
        self._notify(force=True)
        return True

    def hibernate_worker(self, session_id: str) -> bool:
        with self._lock:
            w = self._workers.get(session_id)
            if not w:
                return False
            if w.group_turn:
                w.group_turn.finish("unknown")
                w.group_turn = None
            was_connected = w.connected
        if was_connected and self.is_alive():
            try:
                self._rpc_call("session/close", {"sessionId": session_id}, timeout=8.0)
            except Exception:
                pass
        with self._lock:
            w = self._workers.get(session_id)
            if w:
                w.connected = False
                w.status = "hibernated"
                w.status_detail = "已休眠（发消息自动恢复）"
                w.streaming_message = None
        self._notify(force=True)
        return True

    def remove_worker(self, session_id: str) -> bool:
        """Close worker (if active) and remove from Zhongling's managed list."""
        self.hibernate_worker(session_id)
        with self._lock:
            self._workers.pop(session_id, None)
        ok = self._store.remove_managed(session_id)
        self._notify(force=True)
        return ok

    def delete_session_permanently(self, session_id: str) -> dict[str, Any]:
        """Close worker, remove from managed store, and permanently delete agy session from disk."""
        sid = session_id.strip()
        if not sid or "/" in sid or "\\" in sid or ".." in sid:
            raise ValueError("非法的 session_id")

        # 1. Close active ACP worker & remove from managed list if present
        self.remove_worker(sid)

        # 2. Run official `agy conversations clean --yes <sid>`
        cli_ok = False
        cli_err = ""
        if not sid.startswith("manual-"):
            agy = _find_agy_exe()
            try:
                proc = subprocess.run(
                    [agy, "conversations", "clean", "--yes", sid],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=20,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                )
                cli_ok = proc.returncode == 0
                if not cli_ok:
                    cli_err = (proc.stderr or proc.stdout or "").strip()[:240]
            except Exception as exc:
                cli_err = str(exc)

            # 3. Also remove leftover brain/<sid> folder if still present
            brain_dir = AGY_BRAIN_DIR / sid
            if brain_dir.exists() and brain_dir.is_dir():
                try:
                    shutil.rmtree(brain_dir, ignore_errors=False)
                except Exception as exc:
                    if not cli_ok:
                        raise RuntimeError(f"删除失败：{cli_err or exc}") from exc

        self._store.log_journal(f"永久删除会话 {sid[:8]}")
        self._notify(force=True)
        return {"deleted": True, "session_id": sid, "cli_cleaned": cli_ok}


class OpenCodeSwarmBackend(SwarmManager):
    """ACP-backed OpenCode sessions, reusing the shared worker and streaming lifecycle."""

    def __init__(
        self,
        store: ManagedStore,
        on_update: Callable[[], None] | None = None,
        on_alert: Callable[[str, str, str, str], None] | None = None,
        *,
        cache_path: Path | None = None,
        ssh_host_cfg: dict[str, Any] | None = None,
        secret_store: EngineSecretStore | None = None,
        settings_mgr: Any = None,
    ) -> None:
        super().__init__(
            store,
            on_update=on_update,
            on_alert=on_alert,
            engine="opencode",
            ssh_host_cfg=ssh_host_cfg,
            secret_store=secret_store,
        )
        self._settings_mgr = settings_mgr
        self._models_cache_path = cache_path
        self._model_probe_lock = threading.Lock()
        self._last_model_probe_ts = 0.0
        self._model_probing = False
        if not self._ssh_host_cfg:
            cached = load_opencode_models_cache(self._models_cache_path)
            if cached:
                self._available_models = cached

    def _get_provider_manager(self):
        from .opencode_providers import OpenCodeProviderManager

        return OpenCodeProviderManager(
            settings_mgr=self._settings_mgr,
            secret_store=self._secret_store,
        )

    def _build_subprocess_env(self) -> dict[str, str] | None:
        """Build child env with custom provider config + isolated secrets (never via argv)."""
        if self._ssh_host_cfg:
            return None
        try:
            env = self._get_provider_manager().build_subprocess_env()
            if env is not None:
                return env
        except Exception:
            pass
        return super()._build_subprocess_env()

    def refresh_models(self, *, force: bool = False, timeout: float = 8.0) -> list[dict[str, str]]:
        """Probe `opencode models` via CLI (non-fatal) and refresh in-memory catalog + disk cache."""
        with self._model_probe_lock:
            now = time.time()
            with self._lock:
                existing = list(self._available_models)
            cooldown = 20.0 if existing else 5.0
            if not force and self._last_model_probe_ts > 0 and (now - self._last_model_probe_ts) < cooldown:
                return existing
            self._last_model_probe_ts = now
            provider_env = self._build_subprocess_env()
            friendly_seed = list(existing)
            try:
                friendly_seed.extend(self._get_provider_manager().configured_model_entries())
            except Exception:
                pass
            probed = probe_opencode_models_cli(
                timeout=timeout,
                cache_path=self._models_cache_path,
                write_cache=True,
                existing_models=friendly_seed,
                env=provider_env,
                prefer_standalone=bool(provider_env and provider_env.get("OPENCODE_CONFIG_CONTENT")),
            )
            if probed:
                changed = probed != existing
                with self._lock:
                    self._available_models = probed
                if changed:
                    self._notify(force=True)
                return list(probed)
            return existing

    def reload_providers_if_idle(self, *, refresh_models: bool = True) -> dict[str, Any]:
        """Apply updated OpenCode provider env safely without interrupting running sessions."""
        running_ids = self.running_session_ids()
        running_count = len(running_ids)
        was_alive = self.is_alive()
        installed = self.is_available()

        if running_count > 0:
            models = self.refresh_models(force=True) if (refresh_models and installed) else list(self._available_models)
            return {
                "reloaded": False,
                "deferred": True,
                "running_sessions": running_count,
                "installed": installed,
                "models": models,
                "message": (
                    f"已保存厂商配置并刷新模型目录；当前有 {running_count} 个 OpenCode 会话正在运行，"
                    "为避免打断任务，新配置将在本轮结束后或下次启动 OpenCode 时自动生效。"
                ),
            }

        reloaded_proc = False
        if was_alive:
            try:
                self.shutdown()
                self.prepare_enable()
                reloaded_proc = True
            except Exception:
                pass

        models = self.refresh_models(force=True) if (refresh_models and installed) else list(self._available_models)
        if not installed:
            msg = "已保存厂商配置（本机尚未安装 OpenCode CLI，安装后将自动注入生效）。"
        elif reloaded_proc:
            msg = f"已保存配置、安全重载空闲 OpenCode 进程并刷新 {len(models)} 个可用模型。"
        else:
            msg = f"已保存配置并刷新 {len(models)} 个可用模型，新建 OpenCode 会话将即时生效。"
        return {
            "reloaded": True,
            "deferred": False,
            "running_sessions": 0,
            "installed": installed,
            "models": models,
            "message": msg,
        }

    def refresh_models_async(self, *, force: bool = False, timeout: float = 8.0) -> None:
        """Kick off a non-blocking background probe to warm/refresh OpenCode models."""
        with self._lock:
            if self._model_probing:
                return
            self._model_probing = True

        def _bg() -> None:
            try:
                self.refresh_models(force=force, timeout=timeout)
            except Exception:
                pass
            finally:
                with self._lock:
                    self._model_probing = False

        threading.Thread(target=_bg, name="opencode-model-probe", daemon=True).start()

    def _resume_session_rpc(self, session_id: str, run_cwd: str) -> dict[str, Any]:
        result = super()._resume_session_rpc(session_id, run_cwd)
        # OpenCode replays persisted ACP messages during session/load as update events.
        with self._lock:
            worker = self._workers.get(session_id)
            if worker:
                if worker.streaming_message:
                    worker.streaming_message.streaming = False
                    if worker.streaming_message.text or worker.streaming_message.tools:
                        worker.messages.append(worker.streaming_message)
                    worker.streaming_message = None
                worker.messages = expand_rollback_context_messages(worker.messages)
        return result

    def preview_session(self, session_id: str, limit: int = 30) -> dict[str, Any]:
        rec = self._store.get(session_id)
        temporary_worker = False
        if rec is not None and rec.source_type != "opencode":
            raise FileNotFoundError(f"OpenCode session not found: {session_id}")
        if rec is None:
            self.ensure_started()
            result = self._rpc_call("session/list", {}, timeout=20.0)
            details = next(
                (
                    item
                    for item in result.get("sessions") or []
                    if isinstance(item, dict)
                    and str(item.get("sessionId") or item.get("id") or "") == session_id
                ),
                None,
            )
            if details is None:
                raise FileNotFoundError(f"OpenCode session not found: {session_id}")
            cwd = str(details.get("cwd") or details.get("directory") or Path.home())
            cwd = str(Path(cwd).resolve())
            rec = ManagedRecord(
                work_id=session_id,
                source_type="opencode",
                title=str(details.get("title") or session_id[:8]),
                cwd=cwd,
                project=Path(cwd).name,
            )
            with self._lock:
                worker = _WorkerRuntime(session_id, cwd, rec)
                worker.connected = True
                self._workers[session_id] = worker
                temporary_worker = True
            try:
                self._rpc_call(
                    "session/load",
                    {"sessionId": session_id, "cwd": cwd, "mcpServers": []},
                    timeout=30.0,
                )
            finally:
                with self._lock:
                    worker = self._workers.pop(session_id, None)
                    if worker and worker.streaming_message:
                        worker.streaming_message.streaming = False
                        if worker.streaming_message.text or worker.streaming_message.tools:
                            worker.messages.append(worker.streaming_message)
                        worker.streaming_message = None
                messages = list(worker.messages) if worker else []
        else:
            messages = self.get_messages(session_id)
        tail = messages[-max(1, int(limit or 30)):]
        preview_data = {
            "session_id": session_id,
            "engine": "opencode",
            "title": rec.title,
            "project": rec.project,
            "cwd": rec.cwd,
            "messages": [message.model_dump() for message in tail],
            "message_count": len(messages),
            "preview": next((m.text[:240] for m in reversed(messages) if m.text), ""),
        }
        if temporary_worker:
            preview_data["already_managed"] = False
        return preview_data

    def discover_sessions(
        self,
        managed_ids: set[str] | None = None,
        limit: int = 60,
        hidden_ids: set[str] | None = None,
    ) -> list[DiscoveredSession]:
        managed = managed_ids or set()
        hidden = hidden_ids or set()
        try:
            self.ensure_started()
            result = self._rpc_call("session/list", {}, timeout=20.0)
        except Exception:
            return []

        found: list[DiscoveredSession] = []
        for raw in result.get("sessions") or []:
            if not isinstance(raw, dict):
                continue
            sid = str(raw.get("sessionId") or raw.get("id") or "").strip()
            if not sid or sid in hidden:
                continue
            cwd = str(raw.get("cwd") or raw.get("directory") or "")
            updated = raw.get("updatedAt") or raw.get("updated_at") or ""
            if isinstance(updated, (int, float)):
                updated = _ts_to_iso(float(updated) / 1000 if updated > 1e12 else float(updated))
            found.append(
                DiscoveredSession(
                    session_id=sid,
                    engine="opencode",
                    title=str(raw.get("title") or sid[:8]),
                    project=Path(cwd).name if cwd else "",
                    cwd=cwd,
                    updated_at=str(updated),
                    is_subagent=bool(raw.get("parentID") or raw.get("parentId")),
                    already_managed=sid in managed,
                )
            )
            if len(found) >= max(1, int(limit)):
                break
        return found

    def delete_session_permanently(self, session_id: str) -> dict[str, Any]:
        sid = session_id.strip()
        if not sid or "/" in sid or "\\" in sid or ".." in sid:
            raise ValueError("invalid session_id")
        self.remove_worker(sid)
        self.ensure_started()
        result = self._rpc_call("session/delete", {"sessionId": sid}, timeout=20.0)
        removed = self._store.remove_managed(sid)
        self._notify(force=True)
        return {"deleted": True, "session_id": sid, "managed_removed": removed, "result": result}


class KiroSwarmBackend(SwarmManager):
    """ACP-backed Kiro CLI sessions, reusing the shared SwarmManager worker & streaming lifecycle."""

    def __init__(
        self,
        store: ManagedStore,
        on_update: Callable[[], None] | None = None,
        on_alert: Callable[[str, str, str, str], None] | None = None,
        *,
        cache_path: Path | None = None,
        ssh_host_cfg: dict[str, Any] | None = None,
        secret_store: EngineSecretStore | None = None,
    ) -> None:
        super().__init__(
            store,
            on_update=on_update,
            on_alert=on_alert,
            engine="kiro",
            ssh_host_cfg=ssh_host_cfg,
            secret_store=secret_store,
        )
        self._models_cache_path = cache_path
        if not self._ssh_host_cfg:
            cached = load_kiro_models_cache(self._models_cache_path)
            if cached:
                self._available_models = cached

    def is_available(self) -> bool:
        """Non-blocking passive probe: returns False cleanly when kiro-cli is not installed."""
        return bool(find_kiro_exe())

    def _begin_history_replay(self, session_id: str) -> None:
        with self._lock:
            w = self._workers.get(session_id)
            if w is not None:
                w._replaying_history = True
                w._replay_messages = []
                w._replay_last_user_msg_id = ""
                w.streaming_message = None

    def _finish_history_replay(self, session_id: str) -> list[ChatMessage]:
        with self._lock:
            w = self._workers.get(session_id)
            if w is None:
                return []
            if w.streaming_message is not None:
                w.streaming_message.streaming = False
                if w.streaming_message.text or w.streaming_message.tools:
                    w._replay_messages.append(w.streaming_message)
                w.streaming_message = None
            w._replaying_history = False
            replayed = list(w._replay_messages)
            w._replay_messages = []
            w._replay_last_user_msg_id = ""
            if replayed:
                w.messages = expand_rollback_context_messages(replayed)
            return list(w.messages)

    def _resume_session_rpc(self, session_id: str, run_cwd: str) -> dict[str, Any]:
        """Kiro v3 uses standard ACP `session/load` (with history replay); falls back to `session/resume`."""
        last_err: Exception | None = None
        for method in ("session/load", "session/resume"):
            self._begin_history_replay(session_id)
            try:
                res = self._rpc_call(
                    method,
                    {"sessionId": session_id, "cwd": run_cwd, "mcpServers": []},
                    timeout=45.0,
                )
                self._finish_history_replay(session_id)
                return res
            except Exception as exc:
                self._finish_history_replay(session_id)
                last_err = exc
        raise RuntimeError(f"恢复 Kiro 会话失败：{last_err}")

    def adopt_existing_managed(
        self,
        session_id: str,
        cwd: str = "",
        title: str = "",
        project: str = "",
        auto_approve: bool = True,
        mode: str = "auto",
        release_pid: int | None = None,
    ) -> ManagedRecord:
        if release_pid:
            self.terminate_external_pid(release_pid)
            self._store.log_journal(f"[Swarm] 已关闭外部旧终端 PID {release_pid}，准备接管 {session_id[:8]}")

        run_cwd = cwd.strip() if (cwd and Path(cwd.strip()).is_dir()) else str(Path.home())
        run_cwd = str(Path(run_cwd).resolve())
        self.ensure_started()

        temp_rec = ManagedRecord(
            work_id=session_id,
            source_type="kiro",
            title=title or session_id[:8],
            cwd=run_cwd,
            project=project,
            mode=mode,
            auto_approve=auto_approve,
        )
        w = _WorkerRuntime(session_id, run_cwd, temp_rec)
        with self._lock:
            self._workers[session_id] = w

        try:
            res = self._resume_session_rpc(session_id, run_cwd)
        except Exception:
            with self._lock:
                self._workers.pop(session_id, None)
            raise

        meta = res.get("_meta") if isinstance(res, dict) else None
        meta_title = str(meta.get("title") or "").strip() if isinstance(meta, dict) else ""
        final_title = title.strip() or (meta_title if meta_title.lower() != "new session" else "") or session_id[:8]

        rec = self._store.register_managed(
            work_id=session_id,
            cwd=run_cwd,
            title=final_title,
            project=project,
            mode=mode,
            auto_approve=auto_approve,
            source_type="kiro",
        )
        with self._lock:
            w.connected = True
            w.status = "idle"
            w.status_detail = "已接管并热连接，可以直接继续聊"
            self._capture_session_meta(w, res)

        self._apply_mode_model_if_needed(w, mode, rec.model or w.model, reasoning_effort=rec.reasoning_effort or w.reasoning_effort)
        self._store.log_journal(f"[Swarm] 接管 Kiro 历史会话 {session_id[:8]} ({run_cwd})")
        self._notify(force=True)
        return self._store.get(session_id) or rec

    def discover_sessions(
        self,
        managed_ids: set[str] | None = None,
        limit: int = 60,
        hidden_ids: set[str] | None = None,
    ) -> list[DiscoveredSession]:
        if not self.is_available():
            return []
        managed = managed_ids or set()
        hidden = hidden_ids or set()
        try:
            self.ensure_started()
            result = self._rpc_call("session/list", {}, timeout=20.0)
        except Exception:
            return []

        found: list[DiscoveredSession] = []
        for raw in result.get("sessions") or []:
            if not isinstance(raw, dict):
                continue
            sid = str(raw.get("sessionId") or raw.get("id") or "").strip()
            if not sid or sid in hidden:
                continue
            cwd = str(raw.get("cwd") or raw.get("directory") or "")
            updated = raw.get("updatedAt") or raw.get("updated_at") or ""
            if isinstance(updated, (int, float)):
                updated = _ts_to_iso(float(updated) / 1000 if updated > 1e12 else float(updated))
            raw_title = str(raw.get("title") or "").strip()
            found.append(
                DiscoveredSession(
                    session_id=sid,
                    engine="kiro",
                    title=raw_title if (raw_title and raw_title.lower() != "new session") else sid[:12],
                    project=Path(cwd).name if cwd else "",
                    cwd=cwd,
                    updated_at=str(updated),
                    is_subagent=bool(raw.get("parentID") or raw.get("parentId")),
                    already_managed=sid in managed,
                )
            )
            if len(found) >= max(1, int(limit)):
                break
        return found

    list_unmanaged_sessions = discover_sessions

    def preview_session(self, session_id: str, limit: int = 30) -> dict[str, Any]:
        rec = self._store.get(session_id)
        temporary_worker = False
        if rec is not None and rec.source_type != "kiro":
            raise FileNotFoundError(f"Kiro session not found: {session_id}")
        if rec is None:
            if not self.is_available():
                raise FileNotFoundError(f"Kiro CLI not available for session: {session_id}")
            self.ensure_started()
            result = self._rpc_call("session/list", {}, timeout=20.0)
            details = next(
                (
                    item
                    for item in result.get("sessions") or []
                    if isinstance(item, dict)
                    and str(item.get("sessionId") or item.get("id") or "") == session_id
                ),
                None,
            )
            if details is None:
                raise FileNotFoundError(f"Kiro session not found: {session_id}")
            cwd = str(details.get("cwd") or details.get("directory") or Path.home())
            if Path(cwd).is_dir():
                cwd = str(Path(cwd).resolve())
            rec = ManagedRecord(
                work_id=session_id,
                source_type="kiro",
                title=str(details.get("title") or session_id[:12]),
                cwd=cwd,
                project=Path(cwd).name if cwd else "",
            )
            with self._lock:
                worker = _WorkerRuntime(session_id, cwd, rec)
                worker.connected = True
                self._workers[session_id] = worker
                temporary_worker = True
            self._begin_history_replay(session_id)
            try:
                self._rpc_call(
                    "session/load",
                    {"sessionId": session_id, "cwd": cwd, "mcpServers": []},
                    timeout=30.0,
                )
                messages = self._finish_history_replay(session_id)
            finally:
                try:
                    self._rpc_call("session/close", {"sessionId": session_id}, timeout=8.0)
                except Exception:
                    pass
                with self._lock:
                    self._workers.pop(session_id, None)
        else:
            messages = self.get_messages(session_id)
            if not messages and self.is_available():
                try:
                    self._ensure_worker_connected(session_id)
                    messages = self.get_messages(session_id)
                except Exception:
                    pass
        tail = messages[-max(1, int(limit or 30)):]
        preview_data = {
            "session_id": session_id,
            "engine": "kiro",
            "title": rec.title,
            "project": rec.project,
            "cwd": rec.cwd,
            "messages": [message.model_dump() for message in tail],
            "message_count": len(messages),
            "preview": next((m.text[:240] for m in reversed(messages) if m.text), ""),
        }
        if temporary_worker:
            preview_data["already_managed"] = False
        return preview_data

    def delete_session_permanently(self, session_id: str) -> dict[str, Any]:
        sid = session_id.strip()
        if not sid or "/" in sid or "\\" in sid or ".." in sid:
            raise ValueError("invalid session_id")
        self.remove_worker(sid)
        result: dict[str, Any] = {}
        if self.is_available():
            self.ensure_started()
            result = self._rpc_call("session/delete", {"sessionId": sid}, timeout=20.0)
        removed = self._store.remove_managed(sid)
        self._notify(force=True)
        return {"deleted": True, "session_id": sid, "managed_removed": removed, "result": result}

    delete_session = delete_session_permanently


class StandardACPSwarmBackend(SwarmManager):
    """Lightweight backend for standard ACP stdio CLIs (e.g. Gemini CLI, Qwen Code).

    Guarantees 100% passive zero-overhead behavior when the CLI is not installed:
    no background threads, no subprocess spawns, no startup errors.
    """

    def __init__(
        self,
        store: ManagedStore,
        on_update: Callable[[], None] | None = None,
        on_alert: Callable[[str, str, str, str], None] | None = None,
        *,
        engine: str,
        driver: ACPBaseDriver | None = None,
        ssh_host_cfg: dict[str, Any] | None = None,
        secret_store: EngineSecretStore | None = None,
    ) -> None:
        super().__init__(
            store,
            on_update=on_update,
            on_alert=on_alert,
            engine=engine,
            driver=driver,
            ssh_host_cfg=ssh_host_cfg,
            secret_store=secret_store,
        )

    def _resume_session_rpc(self, session_id: str, run_cwd: str) -> dict[str, Any]:
        last_err: Exception | None = None
        for method in ("session/load", "session/resume"):
            try:
                res = self._rpc_call(
                    method,
                    {"sessionId": session_id, "cwd": run_cwd, "mcpServers": []},
                    timeout=35.0,
                )
                with self._lock:
                    w = self._workers.get(session_id)
                    if w is not None:
                        if w.streaming_message is not None:
                            w.streaming_message.streaming = False
                            if w.streaming_message.text or w.streaming_message.tools:
                                w.messages.append(w.streaming_message)
                            w.streaming_message = None
                        w.messages = expand_rollback_context_messages(w.messages)
                return res
            except Exception as exc:
                last_err = exc
        raise RuntimeError(f"恢复 {self.engine} 会话失败：{last_err}")

    def discover_sessions(
        self,
        managed_ids: set[str] | None = None,
        limit: int = 60,
        hidden_ids: set[str] | None = None,
    ) -> list[DiscoveredSession]:
        if not self.is_available():
            return []
        managed = managed_ids or set()
        hidden = hidden_ids or set()
        try:
            self.ensure_started()
            result = self._rpc_call("session/list", {}, timeout=15.0)
        except Exception:
            return []

        found: list[DiscoveredSession] = []
        for raw in result.get("sessions") or []:
            if not isinstance(raw, dict):
                continue
            sid = str(raw.get("sessionId") or raw.get("id") or "").strip()
            if not sid or sid in hidden:
                continue
            cwd = str(raw.get("cwd") or raw.get("directory") or "")
            updated = raw.get("updatedAt") or raw.get("updated_at") or ""
            if isinstance(updated, (int, float)):
                updated = _ts_to_iso(float(updated) / 1000 if updated > 1e12 else float(updated))
            raw_title = str(raw.get("title") or "").strip()
            found.append(
                DiscoveredSession(
                    session_id=sid,
                    engine=self.engine,
                    title=raw_title or sid[:12],
                    project=Path(cwd).name if cwd else "",
                    cwd=cwd,
                    updated_at=str(updated),
                    is_subagent=bool(raw.get("parentID") or raw.get("parentId")),
                    already_managed=sid in managed,
                )
            )
            if len(found) >= max(1, int(limit)):
                break
        return found

    def preview_session(self, session_id: str, limit: int = 30) -> dict[str, Any]:
        rec = self._store.get(session_id)
        if rec is not None and rec.source_type != self.engine:
            raise FileNotFoundError(f"{self.engine} session not found: {session_id}")
        if rec is None:
            if not self.is_available():
                raise FileNotFoundError(f"{self.engine} CLI not installed: {session_id}")
            self.ensure_started()
            result = self._rpc_call("session/list", {}, timeout=15.0)
            details = next(
                (
                    item
                    for item in result.get("sessions") or []
                    if isinstance(item, dict)
                    and str(item.get("sessionId") or item.get("id") or "") == session_id
                ),
                None,
            )
            if details is None:
                raise FileNotFoundError(f"{self.engine} session not found: {session_id}")
            cwd = str(details.get("cwd") or details.get("directory") or Path.home())
            rec = ManagedRecord(
                work_id=session_id,
                source_type=self.engine,
                title=str(details.get("title") or session_id[:12]),
                cwd=cwd,
                project=Path(cwd).name if cwd else "",
            )
            messages: list[ChatMessage] = []
        else:
            messages = self.get_messages(session_id)
        tail = messages[-max(1, int(limit or 30)) :]
        return {
            "session_id": session_id,
            "engine": self.engine,
            "title": rec.title,
            "project": rec.project,
            "cwd": rec.cwd,
            "messages": [m.model_dump() for m in tail],
            "message_count": len(messages),
            "preview": next((m.text[:240] for m in reversed(messages) if m.text), ""),
        }

    def delete_session_permanently(self, session_id: str) -> dict[str, Any]:
        sid = session_id.strip()
        if not sid or "/" in sid or "\\" in sid or ".." in sid:
            raise ValueError("invalid session_id")
        self.remove_worker(sid)
        result: dict[str, Any] = {}
        if self.is_available() and self.is_alive():
            try:
                result = self._rpc_call("session/delete", {"sessionId": sid}, timeout=15.0)
            except Exception:
                result = {}
        removed = self._store.remove_managed(sid)
        self._notify(force=True)
        return {"deleted": True, "session_id": sid, "managed_removed": removed, "result": result}


class GeminiSwarmBackend(StandardACPSwarmBackend):
    """ACP-backed Google Gemini CLI sessions."""

    def __init__(
        self,
        store: ManagedStore,
        on_update: Callable[[], None] | None = None,
        on_alert: Callable[[str, str, str, str], None] | None = None,
        *,
        ssh_host_cfg: dict[str, Any] | None = None,
        secret_store: EngineSecretStore | None = None,
    ) -> None:
        super().__init__(
            store,
            on_update=on_update,
            on_alert=on_alert,
            engine="gemini",
            ssh_host_cfg=ssh_host_cfg,
            secret_store=secret_store,
        )


class QwenSwarmBackend(StandardACPSwarmBackend):
    """ACP-backed Qwen Code sessions."""

    def __init__(
        self,
        store: ManagedStore,
        on_update: Callable[[], None] | None = None,
        on_alert: Callable[[str, str, str, str], None] | None = None,
        *,
        ssh_host_cfg: dict[str, Any] | None = None,
        secret_store: EngineSecretStore | None = None,
    ) -> None:
        super().__init__(
            store,
            on_update=on_update,
            on_alert=on_alert,
            engine="qwen",
            ssh_host_cfg=ssh_host_cfg,
            secret_store=secret_store,
        )
