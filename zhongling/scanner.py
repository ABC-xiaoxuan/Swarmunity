"""Mechanical telemetry scanner for Zhongling.

Deterministic, zero-token discovery of:
- Running agy.exe processes via psutil (PID, start time, cwd, cmdline, real-time CPU delta)
- Local Antigravity transcripts in ~/.gemini/antigravity-cli/brain/<id>/.system_generated/logs/transcript.jsonl
- State machine where EVERY active conversation waiting for user input is flagged as needs_attention.
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import psutil

from .config import (
    ACTIVE_WINDOW_HOURS,
    AGY_BRAIN_DIR,
    RUNNING_RECENCY_SEC,
    TOOL_STALL_SEC,
)
from .models import (
    DashboardSnapshot,
    DispatchJob,
    MemoryRecord,
    ProcessInfo,
    SwarmWorkerInfo,
    TranscriptEntry,
    WorkItemSnapshot,
    WorkState,
)

INTERNAL_MARKER = "[ZHONGLING_INTERNAL]"

_USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
_WIN_PATH_RE = re.compile(r"([A-Za-z]:[\\/][^\"'\r\n\t<>|*?]+)")
_BG_TASK_START_RE = re.compile(r"Tool is running as a background task with task id:\s*([^\s\"']+)")
_BG_TASK_DESC_RE = re.compile(r"Task Description:\s*(.+)")
_TASK_DONE_RE = re.compile(r'Task id\s+"([^"]+)"|sender=([^\s]+)')
_TASK_CANCEL_RE = re.compile(r'Task\s+"([^"]+)"\s+(?:cancelled|canceled|killed)', re.IGNORECASE)
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
_IDLE_SHELL_NAMES = {"conhost.exe", "openconsole.exe", "cmd.exe", "powershell.exe", "pwsh.exe"}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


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


def _ts_to_iso(ts: float) -> str:
    if ts <= 0:
        return ""
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _clean_user_text(raw: str) -> str:
    if not raw:
        return ""
    m = _USER_REQ_RE.search(raw)
    if m:
        return m.group(1).strip()
    # Strip known XML metadata wrappers if present
    cleaned = re.sub(r"<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>", "", raw, flags=re.DOTALL)
    cleaned = re.sub(r"<USER_SETTINGS_CHANGE>.*?</USER_SETTINGS_CHANGE>", "", cleaned, flags=re.DOTALL)
    return cleaned.strip()


def _unquote_arg(val: Any) -> Any:
    if isinstance(val, str):
        s = val.strip()
        if (s.startswith('"') and s.endswith('"')) or (s.startswith("[") and s.endswith("]")) or (s.startswith("{") and s.endswith("}")):
            try:
                return json.loads(s)
            except Exception:
                return val
    return val


def _extract_workspace_from_paths(paths: list[str]) -> str | None:
    """Infer primary project root directory from file paths seen in tool calls."""
    counts: dict[str, int] = {}
    for raw in paths:
        norm = raw.replace("/", "\\").strip().rstrip("\\")
        low = norm.lower()
        # Ignore internal Antigravity / system / temp paths
        if any(
            skip in low
            for skip in (
                "\\.gemini\\",
                "\\appdata\\",
                "\\windows\\",
                "\\program files",
                "\\temp\\",
                "\\tmp\\",
            )
        ):
            continue
        parts = norm.split("\\")
        if len(parts) >= 2 and len(parts[0]) == 2 and parts[0][1] == ":":
            # Prefer Drive:\TopFolder (e.g. D:\workspace, C:\projects)
            # If Drive:\Users\<name>\..., go deeper
            if parts[1].lower() == "users" and len(parts) >= 4:
                root = "\\".join(parts[:4])
            else:
                root = "\\".join(parts[:2])
            counts[root] = counts.get(root, 0) + 1
    if not counts:
        return None
    return max(counts.items(), key=lambda kv: kv[1])[0]


def _project_name_from_path(path_str: str | None) -> str:
    if not path_str:
        return "未归类"
    norm = path_str.replace("/", "\\").rstrip("\\")
    parts = [p for p in norm.split("\\") if p]
    if not parts:
        return "未归类"
    return parts[-1]


def _extract_ask_questions_detail(tool_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for tc in tool_calls:
        if tc.get("name") != "ask_question":
            continue
        args = tc.get("args") or {}
        qs = _unquote_arg(args.get("questions"))
        if isinstance(qs, list):
            for q in qs:
                if not isinstance(q, dict):
                    continue
                qtext = str(q.get("question") or "").strip()
                opts = [str(o) for o in (q.get("options") or []) if o is not None]
                if qtext:
                    out.append(
                        {
                            "question": qtext,
                            "options": opts,
                            "is_multi_select": bool(q.get("is_multi_select", False)),
                        }
                    )
    return out


def _extract_ask_question_summary(tool_calls: list[dict[str, Any]]) -> str:
    qs = _extract_ask_questions_detail(tool_calls)
    if qs:
        return " / ".join(q["question"] for q in qs[:2])
    for tc in tool_calls:
        if tc.get("name") == "ask_question":
            return "Agent 正在等你回答交互式问题"
    return ""


def _make_title(conv_id: str, external_title: str | None, first_user_msg: str) -> str:
    if external_title and external_title.strip():
        return external_title.strip()
    if first_user_msg:
        one_line = " ".join(first_user_msg.splitlines()).strip()
        if len(one_line) > 48:
            return one_line[:47] + "…"
        return one_line
    return f"会话 {conv_id[:8]}"


class _ParsedTranscript:
    __slots__ = (
        "conv_id",
        "mtime",
        "size",
        "is_internal",
        "step_count",
        "created_at",
        "created_ts",
        "updated_at",
        "updated_ts",
        "model",
        "total_input_tokens",
        "total_output_tokens",
        "first_user_message",
        "last_user_message",
        "last_agent_message",
        "last_step_type",
        "last_step_source",
        "last_step_status",
        "last_step_ts",
        "last_tool_calls",
        "last_error",
        "pending_question",
        "pending_questions",
        "open_bg_tasks",
        "open_subagents",
        "latest_task_log_mtime",
        "workspace_path",
    )

    def __init__(self, conv_id: str, mtime: float, size: int) -> None:
        self.conv_id = conv_id
        self.mtime = mtime
        self.size = size
        self.is_internal = False
        self.step_count = 0
        self.created_at = ""
        self.created_ts = 0.0
        self.updated_at = _ts_to_iso(mtime)
        self.updated_ts = mtime
        self.model: str | None = None
        self.total_input_tokens = 0
        self.total_output_tokens = 0
        self.first_user_message = ""
        self.last_user_message = ""
        self.last_agent_message = ""
        self.last_step_type = ""
        self.last_step_source = ""
        self.last_step_status = ""
        self.last_step_ts = mtime
        self.last_tool_calls: list[dict[str, Any]] = []
        self.last_error: str | None = None
        self.pending_question = ""
        self.pending_questions: list[dict[str, Any]] = []
        self.open_bg_tasks: dict[str, str] = {}     # task_id -> description
        self.open_subagents: set[str] = set()       # subagent conversation IDs
        self.latest_task_log_mtime: float = 0.0
        self.workspace_path: str | None = None


class MechanicalScanner:
    """Scans running agy processes & local transcripts deterministically."""

    def __init__(self) -> None:
        self._transcript_cache: dict[str, tuple[int, int, _ParsedTranscript]] = {}
        self._prev_cpu: dict[int, float] = {}
        self._prev_states: dict[str, WorkState] = {}
        self._title_cache: dict[str, str] = {}
        self._last_ls_fetch: float = 0.0
        self._recent_alerts: list[dict[str, Any]] = []

    def _maybe_refresh_ls_titles(self) -> None:
        """Optionally enrich conversation titles from ConversationService if env vars are present."""
        ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS")
        csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN")
        if not ls_addr or not csrf:
            return
        now = time.time()
        if now - self._last_ls_fetch < 20.0:
            return
        self._last_ls_fetch = now
        try:
            url = f"http://{ls_addr}/product.v1.ConversationService/ListConversations"
            resp = httpx.post(
                url,
                headers={
                    "Content-Type": "application/json",
                    "Connect-Protocol-Version": "1",
                    "x-antigravity-csrf-token": csrf,
                },
                json={"pageSize": 100, "includeArchived": True},
                timeout=1.5,
            )
            if resp.status_code == 200:
                data = resp.json()
                for c in data.get("conversations", []):
                    cid = c.get("id")
                    title = (c.get("annotations") or {}).get("title")
                    if cid and title:
                        self._title_cache[cid] = title
        except Exception:
            pass

    def scan_processes(self, exclude_pids: set[int] | None = None) -> list[ProcessInfo]:
        procs: list[ProcessInfo] = []
        seen_pids: set[int] = set()
        excluded = exclude_pids or set()

        for p in psutil.process_iter(["pid", "name", "create_time", "cpu_times"]):
            try:
                name = (p.info.get("name") or "").lower()
                if name not in ("agy.exe", "agy"):
                    continue
                pid = int(p.info["pid"])
                if pid in excluded:
                    continue
                seen_pids.add(pid)
                ctime = float(p.info.get("create_time") or 0.0)
                ctimes = p.info.get("cpu_times")
                cpu_total = float((ctimes.user + ctimes.system) if ctimes else 0.0)

                # Include descendant processes (e.g. pytest / python / compiler) so child workloads count as active
                active_children: list[str] = []
                try:
                    for ch in p.children(recursive=True):
                        try:
                            ch_ct = ch.cpu_times()
                            cpu_total += float(ch_ct.user + ch_ct.system)
                            ch_name = ch.name()
                            if ch_name and ch_name.lower() not in _IDLE_SHELL_NAMES:
                                if ch_name not in active_children:
                                    active_children.append(ch_name)
                        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                            continue
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    pass

                prev = self._prev_cpu.get(pid)
                cpu_delta = max(0.0, cpu_total - prev) if prev is not None else 0.0
                self._prev_cpu[pid] = cpu_total

                cwd = None
                cmdline: list[str] = []
                try:
                    cwd = p.cwd()
                except Exception:
                    pass
                try:
                    cmdline = p.cmdline()
                except Exception:
                    pass

                procs.append(
                    ProcessInfo(
                        pid=pid,
                        name=p.info.get("name") or "agy.exe",
                        started_at=_ts_to_iso(ctime),
                        started_ts=ctime,
                        cpu_total_sec=round(cpu_total, 2),
                        cpu_delta_sec=round(cpu_delta, 3),
                        cpu_active=(cpu_delta >= 0.08) or bool(active_children),
                        active_children=active_children[:5],
                        cwd=cwd,
                        cmdline=cmdline,
                    )
                )
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue

        # Prune exited PIDs from delta cache
        for old_pid in list(self._prev_cpu.keys()):
            if old_pid not in seen_pids:
                del self._prev_cpu[old_pid]

        procs.sort(key=lambda x: x.started_ts, reverse=True)
        return procs

    def _refresh_task_log_mtime(self, parsed: _ParsedTranscript, transcript_path: Path) -> None:
        if not parsed.open_bg_tasks:
            return
        tasks_dir = transcript_path.parent.parent / "tasks"
        if not tasks_dir.exists():
            return
        latest = parsed.latest_task_log_mtime
        for tid in parsed.open_bg_tasks:
            short_tid = tid.split("/")[-1]
            log_p = tasks_dir / f"{short_tid}.log"
            try:
                if log_p.exists():
                    latest = max(latest, log_p.stat().st_mtime)
            except OSError:
                continue
        parsed.latest_task_log_mtime = latest

    def _parse_transcript_file(self, conv_id: str, path: Path) -> _ParsedTranscript | None:
        try:
            st = path.stat()
        except OSError:
            return None

        cached = self._transcript_cache.get(conv_id)
        if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            self._refresh_task_log_mtime(cached[2], path)
            return cached[2]

        parsed = _ParsedTranscript(conv_id, st.st_mtime, st.st_size)
        extracted_paths: list[str] = []

        try:
            raw_text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

        lines = raw_text.splitlines()
        last_obj: dict[str, Any] | None = None
        # Track tool calls from the latest PLANNER_RESPONSE to correlate subsequent GENERIC outputs
        recent_tool_queue: list[dict[str, Any]] = []
        daemon_task_ids: set[str] = set()

        for idx, line in enumerate(lines):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue

            parsed.step_count += 1
            last_obj = obj
            step_type = obj.get("type") or ""
            created_at = obj.get("created_at") or ""

            if not parsed.created_at and created_at:
                parsed.created_at = created_at
                parsed.created_ts = _parse_iso_ts(created_at)

            if obj.get("model"):
                parsed.model = str(obj["model"])
            parsed.total_input_tokens += int(obj.get("input_tokens") or 0)
            parsed.total_output_tokens += int(obj.get("output_tokens") or 0)

            content = obj.get("content") or ""
            if step_type == "USER_INPUT":
                recent_tool_queue = []
                if INTERNAL_MARKER in content:
                    parsed.is_internal = True
                clean = _clean_user_text(content)
                if clean:
                    if not parsed.first_user_message:
                        parsed.first_user_message = clean
                    parsed.last_user_message = clean
                    for m in _WIN_PATH_RE.findall(clean):
                        extracted_paths.append(m)
            elif step_type == "PLANNER_RESPONSE":
                if content.strip():
                    parsed.last_agent_message = content.strip()
                tcs = obj.get("tool_calls") or []
                recent_tool_queue = list(tcs)
                for tc in tcs:
                    tname = tc.get("name") or ""
                    args = tc.get("args") or {}
                    if tname == "manage_subagents":
                        act = str(_unquote_arg(args.get("Action")) or "").lower()
                        if act == "kill_all":
                            parsed.open_subagents.clear()
                        elif act == "kill":
                            cids = _unquote_arg(args.get("ConversationIds"))
                            if isinstance(cids, list):
                                for sc in cids:
                                    parsed.open_subagents.discard(str(sc))
                    for v in args.values():
                        sval = str(_unquote_arg(v))
                        for m in _WIN_PATH_RE.findall(sval):
                            extracted_paths.append(m)
            elif step_type == "GENERIC":
                matched_tc = recent_tool_queue.pop(0) if recent_tool_queue else None
                tname = (matched_tc.get("name") or "") if matched_tc else ""
                targs = (matched_tc.get("args") or {}) if matched_tc else {}
                is_daemon = str(_unquote_arg(targs.get("IsDaemon"))).lower() == "true"

                # Detect background task launched
                m_bg = _BG_TASK_START_RE.search(content)
                if m_bg:
                    tid = m_bg.group(1).strip()
                    if is_daemon:
                        daemon_task_ids.add(tid)
                    else:
                        m_desc = _BG_TASK_DESC_RE.search(content)
                        desc = m_desc.group(1).strip()[:80] if m_desc else tid.split("/")[-1]
                        parsed.open_bg_tasks[tid] = desc

                # Detect manage_task kill/cancel or completed status
                for m_can in _TASK_CANCEL_RE.finditer(content):
                    tid = m_can.group(1).strip()
                    parsed.open_bg_tasks.pop(tid, None)
                if tname == "manage_task" and str(_unquote_arg(targs.get("Action"))).lower() == "kill":
                    tid = str(_unquote_arg(targs.get("TaskId")) or "").strip()
                    if tid:
                        parsed.open_bg_tasks.pop(tid, None)

                # Detect subagent launched
                if tname == "invoke_subagent":
                    for uid in _UUID_RE.findall(content):
                        if uid != conv_id:
                            parsed.open_subagents.add(uid)
            elif step_type == "SYSTEM_MESSAGE":
                # Background task completion / cancellation or subagent reply
                for m_done in _TASK_DONE_RE.finditer(content):
                    tid = (m_done.group(1) or m_done.group(2) or "").strip()
                    if tid:
                        parsed.open_bg_tasks.pop(tid, None)
                        parsed.open_subagents.discard(tid)
                for uid in _UUID_RE.findall(content):
                    if uid in parsed.open_subagents:
                        parsed.open_subagents.discard(uid)

        # Check live task logs directory mtime (non-daemon tasks actively writing output)
        self._refresh_task_log_mtime(parsed, path)

        if last_obj is not None:
            parsed.last_step_type = str(last_obj.get("type") or "")
            parsed.last_step_source = str(last_obj.get("source") or "")
            parsed.last_step_status = str(last_obj.get("status") or "")
            last_at = last_obj.get("created_at") or ""
            last_ts = _parse_iso_ts(last_at)
            parsed.last_step_ts = max(last_ts, st.st_mtime)
            parsed.updated_ts = parsed.last_step_ts
            parsed.updated_at = _ts_to_iso(parsed.updated_ts)
            parsed.last_tool_calls = last_obj.get("tool_calls") or []
            if last_obj.get("error"):
                parsed.last_error = str(last_obj["error"])
            if parsed.last_step_type == "PLANNER_RESPONSE" and parsed.last_tool_calls:
                parsed.pending_questions = _extract_ask_questions_detail(parsed.last_tool_calls)
                parsed.pending_question = _extract_ask_question_summary(parsed.last_tool_calls)

        parsed.workspace_path = _extract_workspace_from_paths(extracted_paths)
        self._transcript_cache[conv_id] = (st.st_mtime_ns, st.st_size, parsed)
        return parsed

    def scan_transcripts(self, hidden_ids: set[str]) -> dict[str, _ParsedTranscript]:
        results: dict[str, _ParsedTranscript] = {}
        if not AGY_BRAIN_DIR.exists():
            return results

        try:
            entries = list(AGY_BRAIN_DIR.iterdir())
        except OSError:
            return results

        for entry in entries:
            try:
                if not entry.is_dir():
                    continue
                conv_id = entry.name
                if conv_id in hidden_ids:
                    continue
                tf = entry / ".system_generated" / "logs" / "transcript.jsonl"
                if not tf.exists():
                    continue
                parsed = self._parse_transcript_file(conv_id, tf)
                if parsed is None or parsed.is_internal:
                    continue
                results[conv_id] = parsed
            except OSError:
                continue

        return results

    def get_work_detail(
        self,
        conv_id: str,
        mem: MemoryRecord,
        worker: SwarmWorkerInfo | None = None,
    ) -> dict[str, Any]:
        """Return full untruncated last agent markdown + collapsed/expanded recap."""
        tf = AGY_BRAIN_DIR / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
        parsed = self._parse_transcript_file(conv_id, tf) if tf.exists() else None

        first_u = (parsed.first_user_message if parsed else "").strip()
        last_u = (parsed.last_user_message if parsed else "").strip()
        last_a = (parsed.last_agent_message if parsed else "").strip()
        if worker and worker.streaming_text.strip():
            last_a = worker.streaming_text.strip()
        if worker and worker.last_prompt and not last_u:
            last_u = worker.last_prompt
        pending_qs = parsed.pending_questions if parsed else []
        last_err = (worker.last_error if worker and worker.last_error else None) or (parsed.last_error if parsed else None)
        step_count = parsed.step_count if parsed else 0

        # Build mechanical fallbacks for 前情提要 (1-line collapsed & 1-paragraph expanded)
        if mem.recap_one_line.strip():
            recap_one_line = mem.recap_one_line.strip()
            recap_source = "memory"
        elif mem.current_status_note.strip():
            one = " ".join(mem.current_status_note.splitlines()).strip()
            recap_one_line = one[:60] + ("…" if len(one) > 60 else "")
            recap_source = "memory"
        elif first_u:
            one = " ".join(first_u.splitlines()).strip()
            recap_one_line = f"起初需求：{one[:56]}{'…' if len(one) > 56 else ''}"
            recap_source = "mechanical"
        else:
            recap_one_line = "暂无前情提要（可点右上角「✨ 提炼前情」自动生成）"
            recap_source = "mechanical"

        if mem.recap_paragraph.strip():
            recap_paragraph = mem.recap_paragraph.strip()
        else:
            parts: list[str] = []
            if mem.current_status_note.strip():
                parts.append(f"当前状态：{mem.current_status_note.strip()}")
            if first_u:
                f_clean = " ".join(first_u.splitlines()).strip()
                parts.append(f"起初目标：{f_clean[:220]}{'…' if len(f_clean) > 220 else ''}")
            if last_u and last_u != first_u:
                l_clean = " ".join(last_u.splitlines()).strip()
                parts.append(f"上一轮你的指令：{l_clean[:220]}{'…' if len(l_clean) > 220 else ''}")
            if mem.last_outcome.strip():
                parts.append(f"最近产出：{mem.last_outcome.strip()}")
            if mem.needs_decision.strip():
                parts.append(f"待拍板：{mem.needs_decision.strip()}")
            if step_count:
                parts.append(f"目前共推进了 {step_count} 步。")
            recap_paragraph = "\n".join(parts) if parts else "暂无更多上下文，点击「✨ 提炼前情」可让钟灵阅读对话日志自动生成一段话回顾。"

        recent_steps: list[dict[str, Any]] = []
        if tf.exists():
            for e in self.read_transcript_entries(conv_id, limit=12)[-8:]:
                if e.type == "PLANNER_RESPONSE" and e.tool_calls:
                    summaries = []
                    for tc in e.tool_calls:
                        tname = tc.get("name") or "tool"
                        targs = tc.get("args") or {}
                        hint = ""
                        for k in ("Path", "CommandLine", "toolSummary", "Description", "Action"):
                            if k in targs and targs[k]:
                                hint = str(_unquote_arg(targs[k]))[:70]
                                break
                        summaries.append(f"{tname}: {hint}" if hint else tname)
                    recent_steps.append(
                        {
                            "step_index": e.step_index,
                            "kind": "tool",
                            "text": " · ".join(summaries),
                            "at": e.created_at,
                        }
                    )
                elif e.type == "ERROR_MESSAGE" or e.error:
                    recent_steps.append(
                        {
                            "step_index": e.step_index,
                            "kind": "error",
                            "text": str(e.error or e.text)[:160],
                            "at": e.created_at,
                        }
                    )
                elif e.type == "USER_INPUT" and e.text:
                    recent_steps.append(
                        {
                            "step_index": e.step_index,
                            "kind": "user",
                            "text": e.text[:120],
                            "at": e.created_at,
                        }
                    )

        return {
            "work_id": conv_id,
            "recap_one_line": recap_one_line,
            "recap_paragraph": recap_paragraph,
            "recap_source": recap_source,
            "first_user_message": first_u,
            "last_user_message_full": last_u,
            "last_agent_message_full": last_a,
            "pending_questions": pending_qs,
            "last_error": last_err,
            "step_count": step_count,
            "recent_steps": recent_steps[-6:],
            "swarm_worker": worker.model_dump() if worker else None,
        }

    def read_transcript_entries(self, conv_id: str, limit: int = 50) -> list[TranscriptEntry]:
        tf = AGY_BRAIN_DIR / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
        if not tf.exists():
            return []
        try:
            lines = tf.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []

        entries: list[TranscriptEntry] = []
        for line in lines[-max(limit * 2, 80) :]:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            stype = str(obj.get("type") or "")
            raw_content = str(obj.get("content") or "")
            text = _clean_user_text(raw_content) if stype == "USER_INPUT" else raw_content.strip()
            if len(text) > 3000:
                text = text[:2999] + "…"

            tcs = []
            for tc in obj.get("tool_calls") or []:
                tcs.append({"name": tc.get("name", ""), "args": tc.get("args", {})})

            entries.append(
                TranscriptEntry(
                    step_index=int(obj.get("step_index") or 0),
                    source=str(obj.get("source") or ""),
                    type=stype,
                    status=str(obj.get("status") or ""),
                    created_at=str(obj.get("created_at") or ""),
                    model=obj.get("model"),
                    text=text,
                    thinking=str(obj.get("thinking") or "")[:600],
                    tool_calls=tcs,
                    error=obj.get("error"),
                    input_tokens=int(obj.get("input_tokens") or 0),
                    cache_read_tokens=int(obj.get("cache_read_tokens") or 0),
                    output_tokens=int(obj.get("output_tokens") or 0),
                )
            )
        return entries[-limit:]

    def _link_processes(
        self,
        procs: list[ProcessInfo],
        transcripts: dict[str, _ParsedTranscript],
    ) -> dict[str, ProcessInfo]:
        """Link running agy.exe processes to conversations cleanly."""
        conv_to_proc: dict[str, ProcessInfo] = {}
        used_pids: set[int] = set()

        # Pass 1: Explicit --conversation / -r / --resume in cmdline
        for proc in procs:
            cmd = proc.cmdline
            for i, arg in enumerate(cmd):
                if arg in ("--conversation", "-r", "--resume") and i + 1 < len(cmd):
                    cid = cmd[i + 1]
                    if cid in transcripts and cid not in conv_to_proc:
                        proc.linked_conversation_id = cid
                        proc.match_confidence = "cmdline"
                        conv_to_proc[cid] = proc
                        used_pids.add(proc.pid)
                        break

        # Pass 2: Closest creation time (within 180s) — very strong signal when user opens agy and sends first message
        unmatched_procs = [p for p in procs if p.pid not in used_pids]
        for proc in unmatched_procs:
            best_cid = None
            best_diff = 180.0
            for cid, tr in transcripts.items():
                if cid in conv_to_proc or tr.created_ts <= 0:
                    continue
                diff = abs(tr.created_ts - proc.started_ts)
                # Prefer same workspace if known
                cwd_bonus = 0.0
                if proc.cwd and tr.workspace_path:
                    if proc.cwd.lower().rstrip("\\") == tr.workspace_path.lower().rstrip("\\"):
                        cwd_bonus = -30.0
                score = diff + cwd_bonus
                if diff <= 180.0 and score < best_diff:
                    best_diff = score
                    best_cid = cid
            if best_cid:
                proc.linked_conversation_id = best_cid
                proc.match_confidence = "cwd_time" if proc.cwd else "time"
                conv_to_proc[best_cid] = proc
                used_pids.add(proc.pid)

        # Pass 3: Match remaining processes by exact workspace cwd -> most recently updated unlinked transcript
        for proc in procs:
            if proc.pid in used_pids or not proc.cwd:
                continue
            proc_cwd = proc.cwd.lower().rstrip("\\")
            candidates = [
                (tr.updated_ts, cid)
                for cid, tr in transcripts.items()
                if cid not in conv_to_proc
                and tr.workspace_path
                and tr.workspace_path.lower().rstrip("\\") == proc_cwd
            ]
            if candidates:
                candidates.sort(reverse=True)
                best_cid = candidates[0][1]
                proc.linked_conversation_id = best_cid
                proc.match_confidence = "cwd"
                conv_to_proc[best_cid] = proc
                used_pids.add(proc.pid)

        return conv_to_proc

    def _classify_state(
        self,
        tr: _ParsedTranscript,
        proc: ProcessInfo | None,
        mem: MemoryRecord,
        active_job: DispatchJob | None,
        now: float,
    ) -> tuple[WorkState, bool, str, str | None, int]:
        """Deterministic state machine.

        User requirement: EVERY active session waiting for input needs managing!
        """
        age_sec = max(0.0, now - tr.updated_ts)
        has_live_proc = proc is not None
        cpu_active = bool(proc and proc.cpu_active)
        active_tools = [str(tc.get("name") or "") for tc in tr.last_tool_calls if tc.get("name")]
        has_unsent_ideas = any(i.status in ("draft", "ready") for i in mem.ideas)
        is_within_active_window = (
            has_live_proc
            or age_sec <= ACTIVE_WINDOW_HOURS * 3600.0
            or mem.priority == "high"
            or has_unsent_ideas
        )

        # 0. Active Zhongling dispatch running right now
        if active_job and active_job.status in ("queued", "running"):
            return "running", False, "钟灵正在后台执行指令", None, 0

        # 0.5. Active non-daemon background tasks, subagents, or in-flight RUNNING step
        task_log_recent = (
            tr.latest_task_log_mtime > 0 and (now - tr.latest_task_log_mtime) < 120.0
        )
        if tr.open_bg_tasks and (has_live_proc or task_log_recent or age_sec < 600.0):
            first_desc = next(iter(tr.open_bg_tasks.values()))
            return (
                "running",
                False,
                f"后台任务运行中（{len(tr.open_bg_tasks)} 个）：{first_desc[:50]}",
                None,
                0,
            )

        if tr.open_subagents and (has_live_proc or age_sec < 900.0):
            return (
                "running",
                False,
                f"子 Agent 运行中（{len(tr.open_subagents)} 个）",
                None,
                0,
            )

        if tr.last_step_status.upper() in ("RUNNING", "IN_PROGRESS", "PENDING", "STREAMING"):
            if has_live_proc or age_sec < 300.0:
                return "running", False, "Agent 正在执行或流式输出中", None, 0

        # 1. Agent explicitly called ask_question and hasn't received an answer yet
        if tr.last_step_type == "PLANNER_RESPONSE" and "ask_question" in active_tools:
            state: WorkState = "waiting_question"
            reason = "Agent 正在提问，等你选择或回答"
            waiting_since = tr.updated_at
            waiting_sec = int(age_sec)

        # 2. Error step
        elif tr.last_step_type == "ERROR_MESSAGE" or tr.last_step_status == "ERROR":
            if is_within_active_window:
                state = "error"
                reason = "最后一步执行报错，需要你介入"
                waiting_since = tr.updated_at
                waiting_sec = int(age_sec)
            else:
                state = "dormant"
                reason = ""
                waiting_since = None
                waiting_sec = 0

        # 3. Model issued tool calls and tool output hasn't arrived yet
        elif tr.last_step_type == "PLANNER_RESPONSE" and active_tools:
            if age_sec < TOOL_STALL_SEC or cpu_active:
                state = "running"
                reason = f"正在执行工具：{', '.join(active_tools[:3])}"
                waiting_since = None
                waiting_sec = 0
            elif is_within_active_window:
                state = "waiting_approval"
                reason = f"工具 {', '.join(active_tools[:2])} 已停顿，可能在等你确认权限"
                waiting_since = tr.updated_at
                waiting_sec = int(age_sec)
            else:
                state = "dormant"
                reason = ""
                waiting_since = None
                waiting_sec = 0

        # 4. User just sent input, tool output, or system wakeup just arrived -> model is thinking
        elif tr.last_step_type in ("USER_INPUT", "GENERIC", "SYSTEM_MESSAGE"):
            if age_sec < max(RUNNING_RECENCY_SEC * 3, 90.0) or cpu_active:
                state = "running"
                reason = "Agent 正在思考或生成回复"
                waiting_since = None
                waiting_sec = 0
            elif has_live_proc:
                state = "waiting_input"
                reason = "终端进程活跃但已停顿，建议检查是否等待输入"
                waiting_since = tr.updated_at
                waiting_sec = int(age_sec)
            else:
                state = "dormant"
                reason = ""
                waiting_since = None
                waiting_sec = 0

        # 5. Model finished a reply with no pending tool calls:
        #    Still verify the linked agy process isn't actively running child commands right now!
        elif tr.last_step_type == "PLANNER_RESPONSE":
            if has_live_proc and proc and (
                proc.active_children or (cpu_active and age_sec < 90.0)
            ):
                child_hint = (
                    f"（子进程: {', '.join(proc.active_children[:3])}）"
                    if proc.active_children
                    else ""
                )
                state = "running"
                reason = f"进程持续运行中{child_hint}"
                waiting_since = None
                waiting_sec = 0
            elif is_within_active_window:
                state = "waiting_input"
                reason = "Agent 已回复完成，等你下一步输入"
                waiting_since = tr.updated_at
                waiting_sec = int(age_sec)
            else:
                state = "dormant"
                reason = ""
                waiting_since = None
                waiting_sec = 0
        else:
            if has_live_proc and cpu_active:
                state = "running"
                reason = "进程活跃运行中"
                waiting_since = None
                waiting_sec = 0
            elif has_live_proc:
                state = "waiting_input"
                reason = "等待输入"
                waiting_since = tr.updated_at
                waiting_sec = int(age_sec)
            else:
                state = "dormant"
                reason = ""
                waiting_since = None
                waiting_sec = 0

        # User rule: EVERY active session waiting for input (or question/approval/error) needs attention!
        if mem.user_stage in ("done", "archived", "paused"):
            needs_attention = False
        else:
            needs_attention = state in (
                "waiting_question",
                "waiting_input",
                "waiting_approval",
                "error",
            )

        return state, needs_attention, reason, waiting_since, waiting_sec

    def build_snapshot(
        self,
        store: Any,
        active_jobs: list[DispatchJob],
        swarm: Any | None = None,
    ) -> DashboardSnapshot:
        now = time.time()
        self._maybe_refresh_ls_titles()

        owned_pids = swarm.get_owned_pids() if swarm else set()
        workers: dict[str, SwarmWorkerInfo] = swarm.list_workers() if swarm else {}
        swarm_status = swarm.get_status() if swarm else {"alive": False, "worker_count": 0, "running_count": 0, "workers": []}

        procs = self.scan_processes(exclude_pids=owned_pids)
        hidden_ids = store.get_internal_ids()
        transcripts = self.scan_transcripts(hidden_ids)
        conv_to_proc = self._link_processes(procs, transcripts)

        jobs_by_work: dict[str, DispatchJob] = {}
        for j in active_jobs:
            if j.work_id and j.status in ("queued", "running"):
                jobs_by_work[j.work_id] = j

        items: list[WorkItemSnapshot] = []
        seen_work_ids: set[str] = set()

        def _state_from_worker(
            w: SwarmWorkerInfo,
            mem: MemoryRecord,
            fallback_updated: str,
        ) -> tuple[WorkState, bool, str, str | None, int]:
            w_ts = _parse_iso_ts(w.last_active_at or fallback_updated) or now
            wait_sec = int(max(0.0, now - w_ts))
            if w.status == "running":
                return "running", False, w.status_detail or "钟灵托管 Worker 运行中", None, 0
            if w.status == "waiting_permission":
                st: WorkState = "waiting_approval"
                reason = w.status_detail or "等待你批准工具权限"
            elif w.status == "error":
                st = "error"
                reason = w.status_detail or f"Worker 执行出错：{w.last_error or ''}"
            else:
                st = "waiting_input"
                reason = w.status_detail or "托管 Worker 待命中，等你下一步输入"
            needs = mem.user_stage == "active"
            return st, needs, reason, (w.last_active_at or fallback_updated), wait_sec

        # 1. All discovered agy conversations
        for cid, tr in transcripts.items():
            seen_work_ids.add(cid)
            mem = store.get_or_default(cid, source_type="agy")
            proc = conv_to_proc.get(cid)
            worker = workers.get(cid)
            active_job = jobs_by_work.get(cid)

            if worker is not None:
                state, needs_attention, reason, waiting_since, waiting_sec = _state_from_worker(
                    worker, mem, tr.updated_at
                )
            else:
                state, needs_attention, reason, waiting_since, waiting_sec = self._classify_state(
                    tr, proc, mem, active_job, now
                )

            # Detect state transition into needs_attention -> trigger 钟铃 alert!
            prev_state = self._prev_states.get(cid)
            if (
                prev_state == "running"
                and needs_attention
                and state in ("waiting_input", "waiting_question", "waiting_approval", "error")
            ):
                self._push_alert(
                    cid,
                    mem.custom_title or _make_title(cid, self._title_cache.get(cid), tr.first_user_message),
                    state,
                    reason,
                )
            self._prev_states[cid] = state

            workspace_path = (
                (worker.cwd if worker and worker.cwd else None)
                or (proc.cwd if proc and proc.cwd else None)
                or tr.workspace_path
            )
            project = mem.project or _project_name_from_path(workspace_path)
            title = mem.custom_title or _make_title(
                cid, self._title_cache.get(cid), tr.first_user_message
            )

            live_agent_preview = (
                worker.streaming_text[:420]
                if worker and worker.streaming_text.strip()
                else tr.last_agent_message[:420]
            )
            updated_at = max(
                [t for t in (tr.updated_at, worker.last_active_at if worker else "") if t],
                default=tr.updated_at,
            )

            items.append(
                WorkItemSnapshot(
                    work_id=cid,
                    source_type="agy",
                    title=title,
                    project=project,
                    workspace_path=workspace_path,
                    state=state,
                    needs_attention=needs_attention,
                    attention_reason=reason,
                    waiting_since=waiting_since,
                    waiting_seconds=waiting_sec,
                    created_at=tr.created_at or _ts_to_iso(tr.mtime),
                    updated_at=updated_at,
                    step_count=tr.step_count,
                    model=(worker.model if worker and worker.model else None) or tr.model,
                    total_input_tokens=tr.total_input_tokens,
                    total_output_tokens=tr.total_output_tokens,
                    last_user_message=(worker.last_prompt if worker and worker.last_prompt else tr.last_user_message)[:300],
                    last_agent_message=live_agent_preview,
                    pending_question=tr.pending_question,
                    active_tools=(
                        [str(t.get("title") or "") for t in worker.live_tools[-3:] if t.get("status") != "completed"]
                        if worker and worker.live_tools
                        else [str(tc.get("name") or "") for tc in tr.last_tool_calls if tc.get("name")]
                    ),
                    last_error=(worker.last_error if worker and worker.last_error else None) or tr.last_error,
                    process=proc,
                    swarm_worker=worker,
                    active_dispatch_id=active_job.job_id if active_job else None,
                    memory=mem,
                )
            )

        # 1.5. Brand-new Swarm workers whose transcript.jsonl hasn't hit disk yet
        for sid, worker in workers.items():
            if sid in seen_work_ids:
                continue
            seen_work_ids.add(sid)
            mem = store.get_or_default(sid, source_type="agy")
            state, needs_attention, reason, waiting_since, waiting_sec = _state_from_worker(
                worker, mem, worker.last_active_at or worker.created_at
            )
            prev_state = self._prev_states.get(sid)
            if prev_state == "running" and needs_attention:
                self._push_alert(
                    sid,
                    mem.custom_title or _make_title(sid, None, worker.last_prompt),
                    state,
                    reason,
                )
            self._prev_states[sid] = state
            items.append(
                WorkItemSnapshot(
                    work_id=sid,
                    source_type="agy",
                    title=mem.custom_title or _make_title(sid, None, worker.last_prompt),
                    project=mem.project or _project_name_from_path(worker.cwd),
                    workspace_path=worker.cwd,
                    state=state,
                    needs_attention=needs_attention,
                    attention_reason=reason,
                    waiting_since=waiting_since,
                    waiting_seconds=waiting_sec,
                    created_at=worker.created_at,
                    updated_at=worker.last_active_at or worker.created_at,
                    model=worker.model,
                    last_user_message=worker.last_prompt[:300],
                    last_agent_message=worker.streaming_text[:420],
                    last_error=worker.last_error,
                    swarm_worker=worker,
                    memory=mem,
                )
            )

        # 2. Unlinked live agy.exe processes (e.g. newly opened terminal waiting for first prompt)
        for proc in procs:
            if proc.linked_conversation_id is not None:
                continue
            wid = f"proc-{proc.pid}"
            seen_work_ids.add(wid)
            mem = store.get_or_default(wid, source_type="agy")
            proj = mem.project or _project_name_from_path(proc.cwd)
            state: WorkState = "running" if proc.cpu_active else "idle_process"
            needs_attn = (
                mem.user_stage == "active"
                and state == "idle_process"
            )
            items.append(
                WorkItemSnapshot(
                    work_id=wid,
                    source_type="agy",
                    title=mem.custom_title or f"终端 agy (PID {proc.pid})",
                    project=proj,
                    workspace_path=proc.cwd,
                    state=state,
                    needs_attention=needs_attn,
                    attention_reason="终端已启动，等待你的输入" if needs_attn else "终端进程活跃中",
                    waiting_since=proc.started_at if needs_attn else None,
                    waiting_seconds=int(max(0.0, now - proc.started_ts)) if needs_attn else 0,
                    created_at=proc.started_at,
                    updated_at=proc.started_at,
                    process=proc,
                    memory=mem,
                )
            )

        # 3. Pure manual tasks stored in MemoryStore
        for mem in store.list_manual_records():
            if mem.work_id in seen_work_ids:
                continue
            has_ideas = any(i.status in ("draft", "ready") for i in mem.ideas)
            needs_attn = mem.user_stage == "active" and (mem.priority == "high" or has_ideas)
            items.append(
                WorkItemSnapshot(
                    work_id=mem.work_id,
                    source_type="manual",
                    title=mem.custom_title or f"手动任务 {mem.work_id[:8]}",
                    project=mem.project or "个人计划",
                    state="manual",
                    needs_attention=needs_attn,
                    attention_reason="有待推进的想法/计划" if needs_attn else "",
                    created_at=mem.created_at,
                    updated_at=mem.updated_at or mem.created_at,
                    memory=mem,
                )
            )

        # Sort items: needs_attention first -> running -> active process -> recency
        priority_rank = {
            "waiting_question": 0,
            "error": 1,
            "waiting_approval": 2,
            "waiting_input": 3,
            "running": 4,
            "idle_process": 5,
            "manual": 6,
            "dormant": 7,
        }
        items.sort(
            key=lambda it: (
                0 if it.needs_attention else 1,
                0 if it.memory.user_stage == "active" else 1,
                priority_rank.get(it.state, 9),
                -_parse_iso_ts(it.updated_at),
            )
        )

        counts = {
            "total": len(items),
            "needs_attention": sum(1 for i in items if i.needs_attention),
            "waiting_input": sum(
                1
                for i in items
                if i.needs_attention
                and i.state in ("waiting_input", "waiting_question", "waiting_approval", "idle_process")
            ),
            "error": sum(1 for i in items if i.state == "error" and i.memory.user_stage == "active"),
            "running": sum(1 for i in items if i.state == "running"),
            "active_with_process": sum(1 for i in items if i.process is not None),
            "swarm_workers": len(workers),
            "swarm_running": sum(1 for w in workers.values() if w.status == "running"),
            "ideas_pending": sum(
                sum(1 for idea in i.memory.ideas if idea.status in ("draft", "ready"))
                for i in items
                if i.memory.user_stage != "archived"
            ),
            "dormant": sum(1 for i in items if i.state == "dormant"),
        }

        projects = sorted({i.project for i in items if i.project})

        return DashboardSnapshot(
            generated_at=_utc_now_iso(),
            agy_process_count=len(procs),
            processes=procs,
            counts=counts,
            items=items,
            projects=projects,
            active_jobs=active_jobs[-15:],
            swarm_status=swarm_status,
            recent_alerts=self._recent_alerts[-20:],
        )

    def _push_alert(self, work_id: str, title: str, state: str, reason: str) -> None:
        self._recent_alerts.append(
            {
                "id": f"{work_id}-{int(time.time() * 1000)}",
                "work_id": work_id,
                "title": title,
                "state": state,
                "reason": reason,
                "at": _utc_now_iso(),
            }
        )
        if len(self._recent_alerts) > 40:
            self._recent_alerts = self._recent_alerts[-40:]
