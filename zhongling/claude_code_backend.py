"""First-class native Claude Code CLI backend (`ClaudeCodeDriver`) for Swarmunity.

Drives Anthropic's official `claude` CLI directly via bidirectional NDJSON
(`claude -p --verbose --output-format stream-json --input-format stream-json --include-partial-messages`):
- Real-time streaming of thinking, assistant text, and tool use / tool results
- Interactive tool permission approval (`control_request` / `control_response`) aligned with
  Swarmunity's `auto_approve` switch and manual approve/deny UI (zero deadlock on cancel/shutdown)
- Multi-turn continuity via `--session-id <uuid>` on turn 1 and `--resume <claude_session_id>` thereafter
- Passive read-only history scanning & preview of `~/.claude/projects/*/*.jsonl`
- Cross-platform cancellation (`CREATE_NO_WINDOW` on Windows, process-group terminate on POSIX)
- Strict lazy loading (zero subprocesses/threads until first prompt), dynamic disable/enable,
  per-engine fault isolation, anti-RCE binary whitelist, and env-only secret injection.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .config import get_neutral_worker_cwd
from .engine_base import (
    EngineCapabilities,
    build_rollback_replay_context,
    engine_capabilities_for,
    expand_rollback_context_messages,
    resolve_whitelisted_cli,
    strip_rollback_context,
    validate_cli_binary,
)
from .engine_settings import EngineSecretStore
from .group_turns import WorkerBusy
from .models import ChatMessage, DiscoveredSession, ManagedRecord, SwarmWorkerState
from .store import ManagedStore
from .uploads import format_files_prompt_block, resolve_session_files

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

DEFAULT_CLAUDE_EFFORTS: list[dict[str, str]] = [
    {"id": "low", "name": "Low"},
    {"id": "medium", "name": "Medium"},
    {"id": "high", "name": "High"},
    {"id": "xhigh", "name": "Extra High"},
    {"id": "max", "name": "Max"},
]

DEFAULT_CLAUDE_MODELS: list[dict[str, Any]] = [
    {"id": "sonnet", "name": "Claude Sonnet (Default)"},
    {"id": "opus", "name": "Claude Opus"},
    {"id": "haiku", "name": "Claude Haiku"},
]

DEFAULT_CLAUDE_MODES: list[dict[str, str]] = [
    {"id": "auto", "name": "全自动执行 (Bypass Permissions)"},
    {"id": "acceptEdits", "name": "自动允许编辑 (Accept Edits)"},
    {"id": "manual", "name": "逐步审批 (Manual Approval)"},
    {"id": "plan", "name": "只读规划 (Plan)"},
]

_VALID_EFFORT_IDS: frozenset[str] = frozenset(e["id"] for e in DEFAULT_CLAUDE_EFFORTS)
_READ_ONLY_TOOLS: frozenset[str] = frozenset(
    {"read", "glob", "grep", "ls", "websearch", "webfetch", "todoread", "taskget", "tasklist"}
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _ts_to_iso(ts: float) -> str:
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat().replace("+00:00", "Z")
    except Exception:
        return _utc_now_iso()


def _is_valid_uuid(raw: str) -> bool:
    try:
        uuid.UUID(str(raw or "").strip())
        return True
    except Exception:
        return False


def find_claude_exe() -> str | None:
    """Passive, whitelisted lookup for the official `claude` CLI binary."""
    return resolve_whitelisted_cli("claude")


def _build_claude_cli_command(exe: str, *args: str, windows: bool | None = None) -> list[str]:
    """Build a Windows-shim-safe command list for `claude` without spawning a console window."""
    is_win = (os.name == "nt") if windows is None else bool(windows)
    safe_exe = validate_cli_binary("claude", exe)
    if is_win and safe_exe.lower().endswith((".cmd", ".bat")):
        comspec = os.environ.get("ComSpec") or "cmd.exe"
        return [comspec, "/d", "/s", "/c", safe_exe, *args]
    return [safe_exe, *args]


def decode_ndjson_line(raw_line: str) -> dict[str, Any] | None:
    """Parse a single NDJSON line safely, ignoring non-JSON noise lines."""
    s = str(raw_line or "").strip()
    if not s or not s.startswith("{"):
        return None
    try:
        obj = json.loads(s)
    except Exception:
        return None
    return obj if isinstance(obj, dict) else None


def _terminate_subprocess_tree(proc: subprocess.Popen[Any] | None, *, grace_sec: float = 1.5) -> None:
    """Cross-platform safe termination of a running Claude turn subprocess."""
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
    except Exception:
        return

    try:
        if proc.stdin is not None and not proc.stdin.closed:
            proc.stdin.close()
    except Exception:
        pass

    try:
        if os.name != "nt":
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except Exception:
                proc.terminate()
        else:
            proc.terminate()
    except Exception:
        pass

    deadline = time.monotonic() + max(0.1, grace_sec)
    while time.monotonic() < deadline:
        try:
            if proc.poll() is not None:
                return
        except Exception:
            return
        time.sleep(0.05)

    try:
        if os.name != "nt":
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except Exception:
                proc.kill()
        else:
            # On Windows, npm-installed `claude.cmd` runs under `cmd.exe /c ...`;
            # `proc.kill()` only terminates `cmd.exe` and can orphan the child `node.exe`.
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(int(proc.pid))],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3.0,
                    check=False,
                    creationflags=_CREATE_NO_WINDOW,
                )
            except Exception:
                pass
            if proc.poll() is None:
                proc.kill()
    except Exception:
        pass


def _summarize_tool_input(tool_name: str, raw_input: Any) -> str:
    if isinstance(raw_input, dict):
        for key in ("command", "file_path", "path", "pattern", "query", "url", "description"):
            val = raw_input.get(key)
            if isinstance(val, str) and val.strip():
                one_line = " ".join(val.strip().split())
                return one_line[:160]
        try:
            compact = json.dumps(raw_input, ensure_ascii=False)
            return compact[:160]
        except Exception:
            return ""
    if isinstance(raw_input, str):
        return " ".join(raw_input.strip().split())[:160]
    return ""


def _tool_kind_for_name(name: str) -> str:
    low = str(name or "").strip().lower()
    if low in ("bash", "shell", "powershell", "terminal"):
        return "execute"
    if low in ("edit", "write", "multiedit", "notebookedit"):
        return "edit"
    if low in ("read", "glob", "grep", "ls"):
        return "read"
    if "search" in low or "fetch" in low:
        return "search"
    return "tool"


def _extract_text_from_content(content: Any) -> tuple[str, str, list[dict[str, Any]]]:
    """Extract `(text, thinking, tool_uses)` from Claude message content (str or block list)."""
    if isinstance(content, str):
        return content, "", []
    if not isinstance(content, list):
        return "", "", []
    text_parts: list[str] = []
    think_parts: list[str] = []
    tools: list[dict[str, Any]] = []
    for block in content:
        if isinstance(block, str):
            text_parts.append(block)
            continue
        if not isinstance(block, dict):
            continue
        btype = str(block.get("type") or "").strip().lower()
        if btype == "text":
            t = str(block.get("text") or "")
            if t:
                text_parts.append(t)
        elif btype == "thinking":
            th = str(block.get("thinking") or block.get("text") or "")
            if th:
                think_parts.append(th)
        elif btype == "tool_use":
            tid = str(block.get("id") or f"tool-{len(tools) + 1}")
            tname = str(block.get("name") or "Tool")
            tinput = block.get("input")
            summary = _summarize_tool_input(tname, tinput)
            title = f"{tname}: {summary}" if summary else tname
            tools.append(
                {
                    "id": tid,
                    "name": tname,
                    "title": title,
                    "kind": _tool_kind_for_name(tname),
                    "status": "completed",
                }
            )
    return "\n".join(text_parts).strip(), "\n".join(think_parts).strip(), tools


def _claude_projects_dir() -> Path:
    return Path.home() / ".claude" / "projects"


_DEFAULT_TRANSCRIPT_MAX_BYTES = 16 * 1024 * 1024
_DISCOVER_TRANSCRIPT_MAX_BYTES = 2 * 1024 * 1024


def parse_claude_transcript_file(
    jsonl_path: Path,
    *,
    max_bytes: int = _DEFAULT_TRANSCRIPT_MAX_BYTES,
) -> tuple[list[ChatMessage], dict[str, Any]]:
    """Read-only parser for a Claude Code `~/.claude/projects/*/<session>.jsonl` transcript."""
    messages: list[ChatMessage] = []
    meta: dict[str, Any] = {
        "session_id": jsonl_path.stem,
        "cwd": "",
        "updated_at": "",
        "title": "",
    }
    try:
        st = jsonl_path.stat()
        meta["updated_at"] = _ts_to_iso(st.st_mtime)
        file_size = int(st.st_size)
    except OSError:
        return [], meta

    try:
        cap = max(64 * 1024, int(max_bytes or _DEFAULT_TRANSCRIPT_MAX_BYTES))
        with jsonl_path.open("rb") as fh:
            if file_size > cap:
                # Capture the first few KB for cwd/title metadata, then tail-read the latest `cap` bytes.
                head_chunk = fh.read(min(16 * 1024, file_size)).decode("utf-8", errors="replace")
                for hline in head_chunk.splitlines()[:20]:
                    hobj = decode_ndjson_line(hline)
                    if not hobj:
                        continue
                    if hobj.get("sessionId") and not meta.get("session_id"):
                        meta["session_id"] = str(hobj["sessionId"]).strip()
                    if hobj.get("cwd") and not meta.get("cwd"):
                        meta["cwd"] = str(hobj["cwd"]).strip()
                fh.seek(file_size - cap)
                tail_bytes = fh.read(cap)
                nl_pos = tail_bytes.find(b"\n")
                if nl_pos >= 0:
                    tail_bytes = tail_bytes[nl_pos + 1 :]
                raw_text = tail_bytes.decode("utf-8", errors="replace")
            else:
                raw_text = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return [], meta

    tool_index: dict[str, dict[str, Any]] = {}
    for idx, line in enumerate(raw_text.splitlines()):
        obj = decode_ndjson_line(line)
        if not obj:
            continue
        if obj.get("isSidechain"):
            continue
        if obj.get("sessionId") and not meta.get("session_id"):
            meta["session_id"] = str(obj["sessionId"]).strip()
        if obj.get("cwd") and not meta.get("cwd"):
            meta["cwd"] = str(obj["cwd"]).strip()
        ts = str(obj.get("timestamp") or "")
        if ts:
            meta["updated_at"] = ts

        etype = str(obj.get("type") or "").strip().lower()
        msg_obj = obj.get("message")
        if etype not in ("user", "assistant") or not isinstance(msg_obj, dict):
            continue

        role = str(msg_obj.get("role") or etype).strip().lower()
        content = msg_obj.get("content")
        if role == "user":
            # User entries in Claude JSONL can be pure tool_result feedback blocks; update tool status instead of
            # cluttering the user chat timeline.
            if isinstance(content, list) and all(
                isinstance(b, dict) and str(b.get("type") or "") == "tool_result" for b in content
            ):
                for b in content:
                    tid = str(b.get("tool_use_id") or "")
                    if tid and tid in tool_index:
                        tool_index[tid]["status"] = "failed" if b.get("is_error") else "completed"
                continue
            text, _, _ = _extract_text_from_content(content)
            clean_text = strip_rollback_context(text).strip()
            if not clean_text:
                continue
            if not meta["title"]:
                meta["title"] = clean_text.splitlines()[0].strip()[:60]
            messages.append(
                ChatMessage(
                    id=str(obj.get("uuid") or f"u-{idx}"),
                    role="user",
                    text=text,
                    created_at=ts or meta["updated_at"],
                )
            )
        elif role == "assistant":
            text, thinking, tools = _extract_text_from_content(content)
            if not text and not thinking and not tools:
                continue
            for t in tools:
                tool_index[t["id"]] = t
            messages.append(
                ChatMessage(
                    id=str(obj.get("uuid") or f"a-{idx}"),
                    role="assistant",
                    text=text,
                    thinking=thinking,
                    tools=tools,
                    created_at=ts or meta["updated_at"],
                )
            )

    return expand_rollback_context_messages(messages), meta


class _PendingPermission:
    def __init__(self, perm_id: str, request_id: str, tool_name: str, tool_input: Any) -> None:
        self.perm_id = perm_id
        self.request_id = request_id
        self.tool_name = tool_name
        self.tool_input = tool_input
        self.event = threading.Event()
        self.decision: str = "deny"  # allow | allow_always | deny | cancel


class _ClaudeWorkerRuntime:
    def __init__(self, session_id: str, cwd: str, rec: ManagedRecord) -> None:
        self.session_id = session_id
        self.engine = "claude"
        self.cwd = cwd
        self.connected = False
        self.status: str = "hibernated"  # idle | running | waiting_permission | error | hibernated
        self.status_detail: str = "已休眠（发消息自动续聊）"
        self.auto_approve: bool = False if rec.guest_readonly else bool(rec.auto_approve)
        self.auto_queue_ideas: bool = bool(rec.auto_queue_ideas)
        self.guest_readonly: bool = bool(rec.guest_readonly)
        self.model: str | None = rec.model
        self.mode: str = rec.mode or "auto"
        self.reasoning_effort: str | None = (rec.reasoning_effort or "").strip() or None
        self.available_models: list[dict[str, Any]] = [dict(m) for m in DEFAULT_CLAUDE_MODELS]
        self.available_modes: list[dict[str, str]] = [dict(m) for m in DEFAULT_CLAUDE_MODES]
        self.available_efforts: list[dict[str, str]] = [dict(e) for e in DEFAULT_CLAUDE_EFFORTS]
        self.auto_title: str = ""
        self.turn_count: int = 0
        self.used_tokens: int = 0
        self.context_size: int = 200_000
        self.last_active_at: str = rec.updated_at or rec.created_at or _utc_now_iso()
        self.last_error: str | None = None
        self.live_plan: list[dict[str, Any]] = []
        self.pending_permission: dict[str, Any] | None = None
        self.messages: list[ChatMessage] = []
        self.streaming_message: ChatMessage | None = None

        # Claude-specific runtime fields
        self._claude_session_id: str = ""
        self._has_completed_turn: bool = False
        self._in_prompt_turn: bool = False
        self._cancel_requested: bool = False
        self._active_proc: subprocess.Popen[Any] | None = None
        self._pending_perm_waiter: _PendingPermission | None = None
        self._pending_rollback_context: str = ""
        self._history_loaded: bool = False

    def to_state(self) -> SwarmWorkerState:
        return SwarmWorkerState(
            session_id=self.session_id,
            engine="claude",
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
            available_models=[dict(m) for m in self.available_models],
            available_modes=[dict(m) for m in self.available_modes],
            available_efforts=[dict(e) for e in self.available_efforts],
            auto_title=self.auto_title,
            turn_count=self.turn_count,
            used_tokens=self.used_tokens,
            context_size=self.context_size,
            last_active_at=self.last_active_at,
            last_error=self.last_error,
            live_plan=list(self.live_plan),
            pending_permission=dict(self.pending_permission) if self.pending_permission else None,
            streaming_message=self.streaming_message.model_copy(deep=True) if self.streaming_message else None,
        )


class ClaudeCodeDriver:
    """First-class EngineBackend for Anthropic's `claude` CLI (`stream-json` + `--resume`)."""

    def __init__(
        self,
        store: ManagedStore,
        on_update: Callable[[], None] | None = None,
        on_alert: Callable[[str, str, str, str], None] | None = None,
        *,
        secret_store: EngineSecretStore | None = None,
        projects_dir: Path | None = None,
    ) -> None:
        self._store = store
        self._on_update = on_update
        self._on_alert = on_alert
        self._secret_store = secret_store
        self._projects_dir = projects_dir
        self._lock = threading.RLock()
        self._workers: dict[str, _ClaudeWorkerRuntime] = {}
        self._stopping: bool = False
        self._last_notify_mono: float = 0.0

    @property
    def engine_name(self) -> str:
        return "claude"

    def capabilities(self) -> EngineCapabilities:
        return engine_capabilities_for("claude")

    def is_available(self) -> bool:
        """Passive non-blocking CLI check (zero subprocesses)."""
        try:
            return bool(find_claude_exe())
        except Exception:
            return False

    def is_alive(self) -> bool:
        """Return True if any Claude Code turn subprocess is actively running."""
        with self._lock:
            for w in self._workers.values():
                proc = w._active_proc
                if proc is not None:
                    try:
                        if proc.poll() is None:
                            return True
                    except Exception:
                        continue
        return False

    def get_pid(self) -> int | None:
        with self._lock:
            for w in self._workers.values():
                proc = w._active_proc
                if proc is not None:
                    try:
                        if proc.poll() is None:
                            return int(proc.pid)
                    except Exception:
                        continue
        return None

    def running_session_ids(self) -> list[str]:
        with self._lock:
            return [
                sid
                for sid, w in self._workers.items()
                if w.status in ("running", "waiting_permission") or w._in_prompt_turn
            ]

    def get_catalog(self) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        return [dict(m) for m in DEFAULT_CLAUDE_MODELS], [dict(m) for m in DEFAULT_CLAUDE_MODES]

    def get_efforts_catalog(self) -> list[dict[str, str]]:
        return [dict(e) for e in DEFAULT_CLAUDE_EFFORTS]

    def prepare_enable(self) -> None:
        with self._lock:
            self._stopping = False

    def shutdown(self) -> None:
        """Stop all active Claude turn subprocesses cleanly while preserving readable history."""
        with self._lock:
            self._stopping = True
            workers = list(self._workers.values())
        for w in workers:
            self._abort_worker_turn(w, hibernate=True)

    def _notify(self, *, force: bool = False) -> None:
        if not self._on_update:
            return
        now = time.monotonic()
        if not force and (now - self._last_notify_mono) < 0.12:
            return
        self._last_notify_mono = now
        try:
            self._on_update()
        except Exception:
            pass

    def _emit_alert(self, session_id: str, title: str, state: str, reason: str) -> None:
        if not self._on_alert:
            return
        try:
            self._on_alert(session_id, title, state, reason)
        except Exception:
            pass

    def _find_transcript_file(self, session_id: str) -> Path | None:
        base = self._projects_dir or _claude_projects_dir()
        if not base.is_dir():
            return None
        target = f"{session_id}.jsonl"
        try:
            for proj in base.iterdir():
                if not proj.is_dir():
                    continue
                cand = proj / target
                if cand.is_file():
                    return cand
        except OSError:
            return None
        return None

    def _ensure_worker(self, session_id: str) -> _ClaudeWorkerRuntime:
        with self._lock:
            w = self._workers.get(session_id)
            if w is not None:
                return w
        rec = self._store.get(session_id)
        if rec is None:
            raise ValueError(f"未找到 Claude Code 会话：{session_id}")
        w = _ClaudeWorkerRuntime(session_id, rec.cwd or str(get_neutral_worker_cwd()), rec)
        # Try loading local transcript passively if present on disk
        tf = self._find_transcript_file(session_id)
        if tf is not None:
            msgs, _ = parse_claude_transcript_file(tf)
            if msgs:
                w.messages = msgs
                w._claude_session_id = session_id
                w._has_completed_turn = True
                w._history_loaded = True
        with self._lock:
            existing = self._workers.get(session_id)
            if existing is not None:
                return existing
            self._workers[session_id] = w
            return w

    def get_worker_state(self, session_id: str) -> SwarmWorkerState | None:
        with self._lock:
            w = self._workers.get(session_id)
            return w.to_state() if w is not None else None

    def get_messages(self, session_id: str) -> list[ChatMessage]:
        with self._lock:
            w = self._workers.get(session_id)
            if w is not None and w.messages:
                return [m.model_copy(deep=True) for m in w.messages]
        # Passive read-only fallback from ~/.claude/projects/*/<sid>.jsonl
        tf = self._find_transcript_file(session_id)
        if tf is not None:
            msgs, _ = parse_claude_transcript_file(tf)
            if msgs:
                with self._lock:
                    w = self._workers.get(session_id)
                    if w is not None and not w.messages:
                        w.messages = list(msgs)
                        w._history_loaded = True
                return msgs
        return []

    def get_last_previews(self, session_id: str) -> tuple[str, str, int]:
        msgs = self.get_messages(session_id)
        last_u = ""
        last_a = ""
        for m in reversed(msgs):
            if not last_a and m.role == "assistant" and (m.text or "").strip():
                last_a = m.text.strip()[:220]
            if not last_u and m.role == "user" and (m.text or "").strip():
                last_u = strip_rollback_context(m.text).strip()[:220]
            if last_u and last_a:
                break
        return last_u, last_a, len(msgs)

    def update_worker_config(
        self,
        session_id: str,
        *,
        mode: str | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
    ) -> None:
        with self._lock:
            w = self._workers.get(session_id)
            if w is None:
                return
            if mode is not None and str(mode).strip():
                w.mode = str(mode).strip()
            if model is not None:
                w.model = str(model).strip() or None
            if reasoning_effort is not None:
                w.reasoning_effort = str(reasoning_effort).strip() or None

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
        if not self.is_available():
            raise RuntimeError(
                "本机未检测到 Claude Code CLI（claude）。请在「设置 → 引擎」查看官方白名单安装指引并安装后重测。"
            )
        run_cwd = str(Path(cwd.strip()).resolve()) if (cwd and Path(cwd.strip()).is_dir()) else str(Path.home())
        sid = str(uuid.uuid4())
        clean_mode = (mode or "auto").strip() or "auto"
        clean_model = (model or "").strip() or None
        clean_effort = (reasoning_effort or "").strip() or None
        rec = self._store.register_managed(
            work_id=sid,
            cwd=run_cwd,
            title=title.strip() or f"Claude · {Path(run_cwd).name or sid[:8]}",
            project=project.strip() or Path(run_cwd).name,
            model=clean_model,
            mode=clean_mode,
            reasoning_effort=clean_effort,
            auto_approve=auto_approve,
            source_type="claude",
        )
        w = _ClaudeWorkerRuntime(sid, run_cwd, rec)
        w.connected = True
        w.status = "idle"
        w.status_detail = "已就绪，输入你的指令开始 Claude Code 对话"
        with self._lock:
            self._workers[sid] = w
        self._store.log_journal(f"[Claude] 新建 Claude Code 会话 {sid[:8]} ({run_cwd})")
        self._notify(force=True)
        if initial_prompt and initial_prompt.strip():
            self.send_prompt(
                sid,
                prompt=initial_prompt.strip(),
                auto_approve=auto_approve,
                mode=clean_mode,
                model=clean_model,
                reasoning_effort=clean_effort,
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
        sid = str(session_id or "").strip()
        if not sid or "/" in sid or "\\" in sid or ".." in sid:
            raise ValueError("非法的 session_id")
        tf = self._find_transcript_file(sid)
        msgs: list[ChatMessage] = []
        meta: dict[str, Any] = {}
        if tf is not None:
            msgs, meta = parse_claude_transcript_file(tf)
        run_cwd = cwd.strip() or str(meta.get("cwd") or "")
        run_cwd = str(Path(run_cwd).resolve()) if (run_cwd and Path(run_cwd).is_dir()) else str(Path.home())
        final_title = title.strip() or str(meta.get("title") or "") or f"Claude · {sid[:8]}"
        rec = self._store.register_managed(
            work_id=sid,
            cwd=run_cwd,
            title=final_title,
            project=project.strip() or Path(run_cwd).name,
            mode=(mode or "auto").strip() or "auto",
            auto_approve=auto_approve,
            source_type="claude",
        )
        w = _ClaudeWorkerRuntime(sid, run_cwd, rec)
        w.connected = True
        w.status = "idle"
        w.status_detail = "已接管历史会话，下条消息将通过 --resume 续聊"
        w.messages = msgs
        w._claude_session_id = sid
        w._has_completed_turn = True
        w._history_loaded = True
        with self._lock:
            self._workers[sid] = w
        self._store.log_journal(f"[Claude] 接管历史会话 {sid[:8]} ({run_cwd})")
        self._notify(force=True)
        return self._store.get(sid) or rec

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
        parent_rec = self._store.get(session_id)
        parent_msgs = self.get_messages(session_id)
        run_cwd = cwd.strip() or (parent_rec.cwd if parent_rec else "") or str(Path.home())
        if Path(run_cwd).is_dir():
            run_cwd = str(Path(run_cwd).resolve())
        base_title = title.strip() or (f"{parent_rec.title}（分支）" if parent_rec and parent_rec.title else f"Claude 分支 · {session_id[:8]}")
        new_sid = str(uuid.uuid4())
        rec = self._store.register_managed(
            work_id=new_sid,
            cwd=run_cwd,
            title=base_title,
            project=project.strip() or (parent_rec.project if parent_rec else Path(run_cwd).name),
            model=parent_rec.model if parent_rec else None,
            mode="plan" if guest_readonly else ((mode or (parent_rec.mode if parent_rec else "auto")) or "auto"),
            reasoning_effort=parent_rec.reasoning_effort if parent_rec else None,
            auto_approve=False if guest_readonly else auto_approve,
            guest_readonly=guest_readonly,
            source_type="claude",
        )
        w = _ClaudeWorkerRuntime(new_sid, run_cwd, rec)
        w.connected = True
        w.status = "idle"
        w.status_detail = "已从历史会话分叉，下条消息自动带入上下文"
        w.messages = [m.model_copy(deep=True) for m in parent_msgs]
        if parent_msgs:
            w._pending_rollback_context = build_rollback_replay_context(parent_msgs)
        with self._lock:
            self._workers[new_sid] = w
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
        rec = self._store.get(session_id)
        if rec is None:
            raise ValueError(f"未找到会话：{session_id}")
        w = self._ensure_worker(session_id)
        with self._lock:
            if w.status == "running" or w._in_prompt_turn:
                raise WorkerBusy("当前会话正在运行中，请先打断或等待本轮完成后再回滚。")
            msgs = [m.model_copy(deep=True) for m in (w.messages or self.get_messages(session_id))]

        target_idx = -1
        mid = str(message_id or "").strip()
        if mid:
            for idx, m in enumerate(msgs):
                if m.id == mid:
                    target_idx = idx
                    break
        if target_idx < 0:
            raise ValueError(f"未找到目标消息：{message_id}")

        kept = msgs[: target_idx + 1] if mode == "after" else msgs[:target_idx]
        dropped_count = max(0, len(msgs) - len(kept))
        replay_ctx = build_rollback_replay_context(kept) if kept else ""

        new_sid = str(uuid.uuid4())
        new_title = title.strip() or (rec.title if in_place else f"{rec.title}（回滚分支）")
        new_rec = self._store.register_managed(
            work_id=new_sid,
            cwd=rec.cwd or str(Path.home()),
            title=new_title,
            project=rec.project,
            model=rec.model,
            mode=rec.mode,
            reasoning_effort=rec.reasoning_effort,
            auto_approve=rec.auto_approve,
            guest_readonly=rec.guest_readonly,
            source_type="claude",
        )
        if in_place:
            self._store.patch_record(
                new_sid,
                {
                    "ideas": [i.model_dump() for i in rec.ideas],
                    "priority": rec.priority,
                    "user_stage": rec.user_stage,
                    "auto_queue_ideas": rec.auto_queue_ideas,
                },
            )
            self._store.remove_managed(session_id)
            with self._lock:
                self._workers.pop(session_id, None)

        nw = _ClaudeWorkerRuntime(new_sid, new_rec.cwd or str(Path.home()), self._store.get(new_sid) or new_rec)
        nw.connected = True
        nw.status = "idle"
        nw.status_detail = "已软回滚，发送下条消息时自动注入截断上下文"
        nw.messages = kept
        nw._pending_rollback_context = replay_ctx
        with self._lock:
            self._workers[new_sid] = nw
        self._notify(force=True)
        final_rec = self._store.get(new_sid) or new_rec
        return {
            "ok": True,
            "rollback_mode": "handoff_replay",
            "in_place": bool(in_place),
            "old_work_id": session_id,
            "new_work_id": new_sid,
            "kept_count": len(kept),
            "dropped_count": dropped_count,
            "record": final_rec.model_dump(),
        }

    def wake_worker(self, session_id: str) -> SwarmWorkerState:
        w = self._ensure_worker(session_id)
        with self._lock:
            if w.status == "hibernated":
                w.status = "idle"
                w.status_detail = "已唤醒，等待你的下一条指令"
            w.connected = True
            st = w.to_state()
        self._notify(force=True)
        return st

    def build_turn_command(
        self,
        worker: _ClaudeWorkerRuntime,
        *,
        exe: str | None = None,
    ) -> list[str]:
        """Build the whitelisted `claude` CLI argv for a streaming turn."""
        binary = exe or find_claude_exe()
        if not binary:
            raise RuntimeError(
                "本机未检测到 Claude Code CLI（claude），请先安装并确保其在 PATH 中。"
            )
        args: list[str] = [
            "-p",
            "--verbose",
            "--output-format",
            "stream-json",
            "--input-format",
            "stream-json",
            "--include-partial-messages",
        ]

        if worker.guest_readonly:
            args.extend(["--permission-mode", "plan", "--permission-prompt-tool", "stdio"])
        else:
            mode = str(worker.mode or "auto").strip()
            if mode in ("plan", "read-only"):
                args.extend(["--permission-mode", "plan", "--permission-prompt-tool", "stdio"])
            elif worker.auto_approve and mode in ("auto", "bypassPermissions", ""):
                args.extend(["--permission-mode", "bypassPermissions", "--allow-dangerously-skip-permissions"])
            elif mode == "acceptEdits":
                args.extend(["--permission-mode", "acceptEdits", "--permission-prompt-tool", "stdio"])
            else:
                args.extend(["--permission-mode", "default", "--permission-prompt-tool", "stdio"])

        if worker._claude_session_id:
            args.extend(["--resume", worker._claude_session_id])
        elif _is_valid_uuid(worker.session_id):
            args.extend(["--session-id", worker.session_id])

        if worker.model and str(worker.model).strip():
            args.extend(["--model", str(worker.model).strip()])
        effort = str(worker.reasoning_effort or "").strip().lower()
        if effort and effort in _VALID_EFFORT_IDS:
            args.extend(["--effort", effort])

        return _build_claude_cli_command(binary, *args)

    def _build_subprocess_env(self) -> dict[str, str]:
        if self._secret_store is not None:
            return self._secret_store.build_subprocess_env("claude")
        return dict(os.environ)

    def send_prompt(
        self,
        session_id: str,
        prompt: str = "",
        auto_approve: bool | None = None,
        mode: str | None = None,
        model: str | None = None,
        idea_id: str | None = None,
        images: list[dict[str, str]] | None = None,
        files: list[dict[str, Any]] | None = None,
        reasoning_effort: str | None = None,
    ) -> SwarmWorkerState:
        with self._lock:
            if self._stopping:
                raise RuntimeError("Claude Code 引擎已停用，请重新启用后再发送消息。")
        if not self.is_available():
            raise RuntimeError("本机未检测到 Claude Code CLI（claude），请先安装后重试。")

        w = self._ensure_worker(session_id)
        rec = self._store.get(session_id)
        clean_prompt = str(prompt or "").strip()
        resolved_files: list[dict[str, Any]] = []
        if files:
            try:
                resolved_files = resolve_session_files(session_id, files)
            except Exception:
                resolved_files = list(files)

        if not clean_prompt and not images and not resolved_files:
            raise ValueError("消息内容不能为空")

        with self._lock:
            if w._in_prompt_turn or w.status in ("running", "waiting_permission"):
                raise WorkerBusy("当前会话仍在执行中，请等待完成或先打断。")

            if auto_approve is not None and not w.guest_readonly:
                w.auto_approve = bool(auto_approve)
            if mode is not None and str(mode).strip() and not w.guest_readonly:
                w.mode = str(mode).strip()
            if model is not None:
                w.model = str(model).strip() or None
            if reasoning_effort is not None:
                w.reasoning_effort = str(reasoning_effort).strip() or None

            patch_fields: dict[str, Any] = {}
            if rec is not None:
                if w.model != rec.model:
                    patch_fields["model"] = w.model
                if w.mode != rec.mode:
                    patch_fields["mode"] = w.mode
                if w.reasoning_effort != rec.reasoning_effort:
                    patch_fields["reasoning_effort"] = w.reasoning_effort
                if w.auto_approve != rec.auto_approve:
                    patch_fields["auto_approve"] = w.auto_approve
            if patch_fields:
                self._store.patch_record(session_id, patch_fields)

            now_iso = _utc_now_iso()
            user_msg = ChatMessage(
                id=f"u-{uuid.uuid4().hex[:10]}",
                role="user",
                text=clean_prompt,
                images=list(images or []),
                files=resolved_files,
                created_at=now_iso,
            )
            w.messages.append(user_msg)
            w.streaming_message = ChatMessage(
                id=f"a-{uuid.uuid4().hex[:10]}",
                role="assistant",
                text="",
                thinking="",
                tools=[],
                created_at=now_iso,
                streaming=True,
            )
            w.connected = True
            w.status = "running"
            w.status_detail = "Claude Code 正在思考…"
            w.last_error = None
            w.pending_permission = None
            w.last_active_at = now_iso
            w._in_prompt_turn = True
            w._cancel_requested = False
            w.turn_count += 1

            wire_prompt = clean_prompt
            if resolved_files:
                file_block = format_files_prompt_block(resolved_files)
                if file_block:
                    wire_prompt = f"{file_block}\n\n{wire_prompt}" if wire_prompt else file_block
            if w._pending_rollback_context:
                wire_prompt = w._pending_rollback_context + wire_prompt
                w._pending_rollback_context = ""

            st = w.to_state()

        if idea_id:
            try:
                self._store.mark_idea_sent(session_id, idea_id)
            except Exception:
                pass

        self._notify(force=True)
        t = threading.Thread(
            target=self._run_turn_thread,
            args=(session_id, wire_prompt),
            name=f"claude-turn-{session_id[:8]}",
            daemon=True,
        )
        t.start()
        return st

    def _spawn_turn_process(self, cmd: list[str], cwd: str) -> subprocess.Popen[Any]:
        kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
            "cwd": cwd if (cwd and Path(cwd).is_dir()) else str(get_neutral_worker_cwd()),
            "env": self._build_subprocess_env(),
        }
        if os.name == "nt":
            kwargs["creationflags"] = _CREATE_NO_WINDOW
        else:
            kwargs["start_new_session"] = True
        return subprocess.Popen(cmd, **kwargs)

    def _write_stdin_json(self, proc: subprocess.Popen[Any], payload: dict[str, Any]) -> bool:
        try:
            if proc.stdin is None or proc.stdin.closed:
                return False
            proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            proc.stdin.flush()
            return True
        except Exception:
            return False

    def _handle_control_request(
        self,
        w: _ClaudeWorkerRuntime,
        proc: subprocess.Popen[Any],
        event: dict[str, Any],
    ) -> None:
        req_id = str(event.get("request_id") or (event.get("request") or {}).get("request_id") or "").strip()
        req = event.get("request") if isinstance(event.get("request"), dict) else event
        subtype = str(req.get("subtype") or "").strip().lower()
        tool_name = str(req.get("tool_name") or req.get("toolName") or req.get("name") or "Tool").strip()
        tool_input = req.get("input") if isinstance(req.get("input"), dict) else {}

        if subtype and subtype != "can_use_tool":
            # Gracefully acknowledge unknown control probes without hanging the stream
            if req_id:
                self._write_stdin_json(
                    proc,
                    {
                        "type": "control_response",
                        "response": {"subtype": "success", "request_id": req_id, "response": {}},
                    },
                )
            return

        is_readonly_tool = tool_name.lower() in _READ_ONLY_TOOLS
        with self._lock:
            auto_ok = bool(w.auto_approve and not w.guest_readonly)
            if w.guest_readonly and is_readonly_tool:
                auto_ok = True

        if auto_ok:
            if req_id:
                self._write_stdin_json(
                    proc,
                    {
                        "type": "control_response",
                        "response": {
                            "subtype": "success",
                            "request_id": req_id,
                            "response": {"behavior": "allow", "updatedInput": tool_input},
                        },
                    },
                )
            return

        perm_id = f"claude-perm-{uuid.uuid4().hex[:10]}"
        waiter = _PendingPermission(perm_id, req_id, tool_name, tool_input)
        summary = _summarize_tool_input(tool_name, tool_input)
        title = f"{tool_name}: {summary}" if summary else tool_name
        options: list[dict[str, str]] = [
            {"optionId": "allow", "name": "允许执行", "kind": "allow_once"},
        ]
        if not w.guest_readonly:
            options.append({"optionId": "allow_always", "name": "本会话自动批准", "kind": "allow_always"})
        options.append({"optionId": "deny", "name": "拒绝", "kind": "reject_once"})

        rec = self._store.get(w.session_id)
        rec_title = rec.title if rec else w.session_id[:8]
        with self._lock:
            if w._cancel_requested or self._stopping:
                waiter.decision = "cancel"
                waiter.event.set()
            else:
                w._pending_perm_waiter = waiter
                w.status = "waiting_permission"
                w.status_detail = f"等待批准：{title[:80]}"
                w.pending_permission = {
                    "perm_id": perm_id,
                    "request_id": req_id,
                    "tool_name": tool_name,
                    "tool_title": title,
                    "tool_kind": _tool_kind_for_name(tool_name),
                    "raw_input": tool_input,
                    "options": options,
                }
        self._emit_alert(w.session_id, rec_title, "waiting_approval", f"Claude Code 请求执行 {title[:60]}")
        self._notify(force=True)

        # Wait until user resolves permission, worker is cancelled, or subprocess exits
        while not waiter.event.wait(timeout=0.25):
            if proc.poll() is not None:
                waiter.decision = "cancel"
                break
            with self._lock:
                if w._cancel_requested or self._stopping:
                    waiter.decision = "cancel"
                    break

        with self._lock:
            if w._pending_perm_waiter is waiter:
                w._pending_perm_waiter = None
            w.pending_permission = None
            if waiter.decision in ("allow", "allow_always") and not w._cancel_requested:
                w.status = "running"
                w.status_detail = f"已批准：{tool_name}，继续执行…"
        self._notify(force=True)

        if not req_id:
            return
        if waiter.decision in ("allow", "allow_always"):
            resp_body: dict[str, Any] = {"behavior": "allow", "updatedInput": tool_input}
        else:
            resp_body = {
                "behavior": "deny",
                "message": "用户已取消或拒绝本次工具调用",
            }
        self._write_stdin_json(
            proc,
            {
                "type": "control_response",
                "response": {
                    "subtype": "success",
                    "request_id": req_id,
                    "response": resp_body,
                },
            },
        )

    def _apply_stream_event(
        self,
        w: _ClaudeWorkerRuntime,
        event: dict[str, Any],
        turn_state: dict[str, Any],
    ) -> bool:
        """Process one Claude Code NDJSON event. Returns True when a terminal `result` frame arrives."""
        etype = str(event.get("type") or "").strip().lower()
        sid_val = str(event.get("session_id") or "").strip()
        if sid_val:
            with self._lock:
                w._claude_session_id = sid_val

        if etype == "system":
            model_val = str(event.get("model") or "").strip()
            if model_val:
                with self._lock:
                    if not w.model:
                        w.model = model_val
            return False

        if etype == "stream_event":
            inner = event.get("event")
            if not isinstance(inner, dict):
                return False
            itype = str(inner.get("type") or "").strip().lower()
            with self._lock:
                sm = w.streaming_message
                if sm is None:
                    return False
                if itype == "content_block_start":
                    cb = inner.get("content_block") if isinstance(inner.get("content_block"), dict) else {}
                    btype = str(cb.get("type") or "").lower()
                    bidx = int(inner.get("index", 0) or 0)
                    if btype == "tool_use":
                        tid = str(cb.get("id") or f"tool-{len(sm.tools) + 1}")
                        tname = str(cb.get("name") or "Tool")
                        tool_entry = {
                            "id": tid,
                            "name": tname,
                            "title": tname,
                            "kind": _tool_kind_for_name(tname),
                            "status": "in_progress",
                        }
                        sm.tools.append(tool_entry)
                        turn_state["active_tools"][bidx] = (tool_entry, [])
                        w.status_detail = f"正在调用 {tname}…"
                        turn_state["streamed_this_msg"] = True
                elif itype == "content_block_delta":
                    delta = inner.get("delta") if isinstance(inner.get("delta"), dict) else {}
                    dtype = str(delta.get("type") or "").lower()
                    bidx = int(inner.get("index", 0) or 0)
                    if dtype == "text_delta":
                        chunk = str(delta.get("text") or "")
                        if chunk:
                            sm.text += chunk
                            w.status_detail = "正在生成回复…"
                            turn_state["streamed_this_msg"] = True
                    elif dtype == "thinking_delta":
                        chunk = str(delta.get("thinking") or delta.get("text") or "")
                        if chunk:
                            sm.thinking += chunk
                            w.status_detail = "正在深度思考…"
                            turn_state["streamed_this_msg"] = True
                    elif dtype == "input_json_delta":
                        part = str(delta.get("partial_json") or "")
                        if part and bidx in turn_state["active_tools"]:
                            turn_state["active_tools"][bidx][1].append(part)
                elif itype == "content_block_stop":
                    bidx = int(inner.get("index", 0) or 0)
                    entry_pair = turn_state["active_tools"].pop(bidx, None)
                    if entry_pair:
                        tool_entry, parts = entry_pair
                        raw_json = "".join(parts).strip()
                        if raw_json:
                            try:
                                parsed_in = json.loads(raw_json)
                                summary = _summarize_tool_input(tool_entry["name"], parsed_in)
                                if summary:
                                    tool_entry["title"] = f"{tool_entry['name']}: {summary}"
                            except Exception:
                                pass
                w.last_active_at = _utc_now_iso()
            self._notify(force=False)
            return False

        if etype == "assistant":
            msg = event.get("message") if isinstance(event.get("message"), dict) else {}
            content = msg.get("content")
            usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
            text, thinking, tools = _extract_text_from_content(content)
            with self._lock:
                sm = w.streaming_message
                if sm is not None:
                    if turn_state.get("streamed_this_msg"):
                        # Partial deltas already accumulated text/thinking; keep longer/more complete version
                        if text and len(text) > len(sm.text):
                            sm.text = text
                        if thinking and len(thinking) > len(sm.thinking):
                            sm.thinking = thinking
                        existing_ids = {t.get("id") for t in sm.tools}
                        for t in tools:
                            if t["id"] not in existing_ids:
                                t["status"] = "in_progress"
                                sm.tools.append(t)
                                existing_ids.add(t["id"])
                    else:
                        if text:
                            sm.text = (sm.text + "\n" + text).strip() if sm.text else text
                        if thinking:
                            sm.thinking = (sm.thinking + "\n" + thinking).strip() if sm.thinking else thinking
                        existing_ids = {t.get("id") for t in sm.tools}
                        for t in tools:
                            if t["id"] not in existing_ids:
                                t["status"] = "in_progress"
                                sm.tools.append(t)
                                existing_ids.add(t["id"])
                    turn_state["streamed_this_msg"] = False
                if usage:
                    total_in = (
                        int(usage.get("input_tokens") or 0)
                        + int(usage.get("cache_read_input_tokens") or 0)
                        + int(usage.get("cache_creation_input_tokens") or 0)
                    )
                    total_out = int(usage.get("output_tokens") or 0)
                    if total_in + total_out > 0:
                        w.used_tokens = total_in + total_out
                w.last_active_at = _utc_now_iso()
            self._notify(force=False)
            return False

        if etype == "user":
            msg = event.get("message") if isinstance(event.get("message"), dict) else {}
            content = msg.get("content")
            if isinstance(content, list):
                with self._lock:
                    sm = w.streaming_message
                    if sm is not None:
                        by_id = {str(t.get("id") or ""): t for t in sm.tools}
                        for block in content:
                            if not isinstance(block, dict) or block.get("type") != "tool_result":
                                continue
                            tid = str(block.get("tool_use_id") or "")
                            t_entry = by_id.get(tid)
                            if t_entry is not None:
                                t_entry["status"] = "failed" if block.get("is_error") else "completed"
                self._notify(force=False)
            return False

        if etype == "result":
            is_err = bool(event.get("is_error")) or str(event.get("subtype") or "").startswith("error")
            result_text = str(event.get("result") or "").strip()
            usage = event.get("usage") if isinstance(event.get("usage"), dict) else {}
            with self._lock:
                sm = w.streaming_message
                if sm is not None:
                    for t in sm.tools:
                        if t.get("status") == "in_progress":
                            t["status"] = "completed"
                    if not sm.text.strip() and result_text:
                        sm.text = result_text
                if usage:
                    total_in = (
                        int(usage.get("input_tokens") or 0)
                        + int(usage.get("cache_read_input_tokens") or 0)
                        + int(usage.get("cache_creation_input_tokens") or 0)
                    )
                    total_out = int(usage.get("output_tokens") or 0)
                    if total_in + total_out > 0:
                        w.used_tokens = total_in + total_out
                if is_err:
                    turn_state["result_error"] = result_text or str(event.get("subtype") or "Claude Code 执行出错")
                w._has_completed_turn = True
                if not w._claude_session_id and _is_valid_uuid(w.session_id):
                    w._claude_session_id = w.session_id
            return True

        return False

    def _run_turn_thread(self, session_id: str, wire_prompt: str) -> None:
        w = self._ensure_worker(session_id)
        rec = self._store.get(session_id)
        rec_title = rec.title if rec else session_id[:8]
        proc: subprocess.Popen[Any] | None = None
        stderr_lines: list[str] = []
        turn_state: dict[str, Any] = {
            "active_tools": {},
            "streamed_this_msg": False,
            "result_error": "",
        }
        saw_result = False

        try:
            cmd = self.build_turn_command(w)
            proc = self._spawn_turn_process(cmd, w.cwd)
            with self._lock:
                w._active_proc = proc
            self._notify(force=True)

            # Drain stderr on a tiny daemon reader so pipe buffer never stalls the child process
            def _drain_stderr() -> None:
                try:
                    if proc and proc.stderr:
                        for line in proc.stderr:
                            s = line.strip()
                            if s and len(stderr_lines) < 40:
                                stderr_lines.append(s[:300])
                except Exception:
                    pass

            err_t = threading.Thread(target=_drain_stderr, name=f"claude-err-{session_id[:8]}", daemon=True)
            err_t.start()

            user_frame = {
                "type": "user",
                "message": {"role": "user", "content": wire_prompt},
            }
            if not self._write_stdin_json(proc, user_frame):
                raise RuntimeError("向 Claude Code 子进程写入消息失败")

            assert proc.stdout is not None
            for raw_line in proc.stdout:
                with self._lock:
                    if w._cancel_requested or self._stopping:
                        break
                event = decode_ndjson_line(raw_line)
                if not event:
                    continue
                if str(event.get("type") or "").strip().lower() == "control_request":
                    self._handle_control_request(w, proc, event)
                    continue
                if self._apply_stream_event(w, event, turn_state):
                    saw_result = True
                    # Close stdin so claude exits cleanly after emitting `result`
                    try:
                        if proc.stdin and not proc.stdin.closed:
                            proc.stdin.close()
                    except Exception:
                        pass
                    break

            try:
                proc.wait(timeout=5.0)
            except Exception:
                _terminate_subprocess_tree(proc, grace_sec=0.5)
            err_t.join(timeout=1.0)

            rc = proc.returncode
            with self._lock:
                cancelled = bool(w._cancel_requested or self._stopping)
                sm = w.streaming_message
                w.streaming_message = None
                w._active_proc = None
                w._in_prompt_turn = False
                w.pending_permission = None
                w._pending_perm_waiter = None

                if sm is not None:
                    sm.streaming = False
                    if sm.text.strip() or sm.thinking.strip() or sm.tools:
                        w.messages.append(sm)

                if cancelled:
                    w.status = "hibernated" if self._stopping else "idle"
                    w.status_detail = "已休眠" if self._stopping else "已打断，等待你的下一条指令"
                elif turn_state.get("result_error"):
                    err_msg = str(turn_state["result_error"])[:300]
                    w.status = "error"
                    w.last_error = err_msg
                    w.status_detail = f"执行报错：{err_msg[:80]}"
                    w.messages.append(ChatMessage(id=f"err-{uuid.uuid4().hex[:8]}", role="error", text=err_msg, created_at=_utc_now_iso()))
                    self._emit_alert(session_id, rec_title, "error", err_msg[:120])
                elif not saw_result and rc not in (0, None):
                    err_tail = stderr_lines[-1] if stderr_lines else f"Claude Code 进程异常退出（code={rc}）"
                    w.status = "error"
                    w.last_error = err_tail
                    w.status_detail = f"执行报错：{err_tail[:80]}"
                    w.messages.append(ChatMessage(id=f"err-{uuid.uuid4().hex[:8]}", role="error", text=err_tail, created_at=_utc_now_iso()))
                    self._emit_alert(session_id, rec_title, "error", err_tail[:120])
                else:
                    w.status = "idle"
                    w.status_detail = "等待你的下一条指令"
                    w._has_completed_turn = True
                    if not w._claude_session_id and _is_valid_uuid(w.session_id):
                        w._claude_session_id = w.session_id
                    self._emit_alert(session_id, rec_title, "waiting_input", "Claude Code 已回复")
                w.last_active_at = _utc_now_iso()

            try:
                self._store.patch_record(session_id, {"updated_at": _utc_now_iso()})
            except Exception:
                pass
            self._notify(force=True)
        except Exception as exc:
            err_msg = str(exc)[:300]
            _terminate_subprocess_tree(proc, grace_sec=0.3)
            with self._lock:
                sm = w.streaming_message
                w.streaming_message = None
                if sm is not None and (sm.text.strip() or sm.thinking.strip() or sm.tools):
                    sm.streaming = False
                    w.messages.append(sm)
                w._active_proc = None
                w._in_prompt_turn = False
                w.pending_permission = None
                w._pending_perm_waiter = None
                w.status = "error"
                w.last_error = err_msg
                w.status_detail = f"执行异常：{err_msg[:80]}"
                w.messages.append(ChatMessage(id=f"err-{uuid.uuid4().hex[:8]}", role="error", text=err_msg, created_at=_utc_now_iso()))
                w.last_active_at = _utc_now_iso()
            self._emit_alert(session_id, rec_title, "error", err_msg[:120])
            self._notify(force=True)

    def _abort_worker_turn(self, w: _ClaudeWorkerRuntime, *, hibernate: bool = False) -> bool:
        with self._lock:
            proc = w._active_proc
            waiter = w._pending_perm_waiter
            was_running = bool(w._in_prompt_turn or proc is not None or w.status in ("running", "waiting_permission"))
            w._cancel_requested = True
            if waiter is not None:
                waiter.decision = "cancel"
                waiter.event.set()
                w._pending_perm_waiter = None
            w.pending_permission = None
            if hibernate:
                w.connected = False
                w.status = "hibernated"
                w.status_detail = "已休眠（发消息自动续聊）"
            elif was_running:
                sm = w.streaming_message
                w.streaming_message = None
                if sm is not None and (sm.text.strip() or sm.thinking.strip() or sm.tools):
                    sm.streaming = False
                    w.messages.append(sm)
                w.status = "idle"
                w.status_detail = "已打断，等待你的下一条指令"
                w._in_prompt_turn = False
        if proc is not None:
            _terminate_subprocess_tree(proc, grace_sec=1.0)
            with self._lock:
                if w._active_proc is proc:
                    w._active_proc = None
        return was_running

    def steer_prompt(
        self,
        session_id: str,
        prompt: str = "",
        idea_id: str | None = None,
        images: list[dict[str, str]] | None = None,
        files: list[dict[str, Any]] | None = None,
    ) -> tuple[SwarmWorkerState, str]:
        self.cancel_worker(session_id)
        st = self.send_prompt(
            session_id,
            prompt=prompt,
            idea_id=idea_id,
            images=images,
            files=files,
        )
        return st, "cancel_and_resume"

    def cancel_worker(self, session_id: str) -> bool:
        with self._lock:
            w = self._workers.get(session_id)
        if w is None:
            return False
        cancelled = self._abort_worker_turn(w, hibernate=False)
        self._notify(force=True)
        return cancelled

    def hibernate_worker(self, session_id: str) -> bool:
        with self._lock:
            w = self._workers.get(session_id)
        if w is None:
            return False
        self._abort_worker_turn(w, hibernate=True)
        self._notify(force=True)
        return True

    def remove_worker(self, session_id: str) -> bool:
        self.hibernate_worker(session_id)
        with self._lock:
            self._workers.pop(session_id, None)
        ok = self._store.remove_managed(session_id)
        self._notify(force=True)
        return ok

    def resolve_permission(
        self,
        session_id: str,
        perm_id: str,
        option_id: str = "",
        answers: dict[str, list[str]] | None = None,
    ) -> bool:
        with self._lock:
            w = self._workers.get(session_id)
            if w is None:
                return False
            waiter = w._pending_perm_waiter
            if waiter is None or (perm_id and waiter.perm_id != perm_id):
                return False
            opt = str(option_id or "").strip().lower()
            if opt in ("allow_always", "always") and not w.guest_readonly:
                waiter.decision = "allow_always"
                w.auto_approve = True
                self._store.patch_record(session_id, {"auto_approve": True})
            elif opt in ("allow", "approve", "allow_once", "yes", "ok"):
                waiter.decision = "allow"
            else:
                waiter.decision = "deny"
            waiter.event.set()
            return True

    def discover_sessions(
        self,
        managed_ids: set[str] | None = None,
        limit: int = 60,
        hidden_ids: set[str] | None = None,
    ) -> list[DiscoveredSession]:
        """Passive read-only scan of `~/.claude/projects/*/*.jsonl` (never spawns `claude`)."""
        base = self._projects_dir or _claude_projects_dir()
        if not base.is_dir():
            return []
        managed = managed_ids or set()
        hidden = hidden_ids or set()
        candidates: list[tuple[float, Path]] = []
        try:
            for proj in base.iterdir():
                if not proj.is_dir():
                    continue
                for jf in proj.glob("*.jsonl"):
                    sid = jf.stem
                    if not sid or sid in hidden or sid.startswith("agent-"):
                        continue
                    try:
                        candidates.append((jf.stat().st_mtime, jf))
                    except OSError:
                        continue
        except OSError:
            return []

        candidates.sort(key=lambda p: p[0], reverse=True)
        found: list[DiscoveredSession] = []
        for _, jf in candidates[: max(1, int(limit or 60))]:
            msgs, meta = parse_claude_transcript_file(jf, max_bytes=_DISCOVER_TRANSCRIPT_MAX_BYTES)
            sid = str(meta.get("session_id") or jf.stem).strip()
            if not sid or sid in hidden:
                continue
            cwd = str(meta.get("cwd") or "")
            preview = next((m.text[:200] for m in reversed(msgs) if (m.text or "").strip()), "")
            title = str(meta.get("title") or "").strip() or (
                strip_rollback_context(msgs[0].text).splitlines()[0][:60] if msgs and msgs[0].text else sid[:12]
            )
            found.append(
                DiscoveredSession(
                    session_id=sid,
                    engine="claude",
                    title=title,
                    project=Path(cwd).name if cwd else "",
                    cwd=cwd,
                    updated_at=str(meta.get("updated_at") or ""),
                    message_count=len(msgs),
                    preview=preview,
                    already_managed=sid in managed,
                )
            )
        return found

    def preview_session(self, session_id: str, limit: int = 30) -> dict[str, Any]:
        sid = str(session_id or "").strip()
        rec = self._store.get(sid)
        if rec is not None and rec.source_type != "claude":
            raise FileNotFoundError(f"Claude Code session not found: {sid}")
        msgs = self.get_messages(sid)
        meta: dict[str, Any] = {}
        if rec is None:
            tf = self._find_transcript_file(sid)
            if tf is None:
                raise FileNotFoundError(f"Claude Code session not found: {sid}")
            msgs, meta = parse_claude_transcript_file(tf)
        tail = msgs[-max(1, int(limit or 30)) :]
        cwd = rec.cwd if rec else str(meta.get("cwd") or "")
        return {
            "session_id": sid,
            "engine": "claude",
            "title": (rec.title if rec else str(meta.get("title") or "")) or sid[:12],
            "project": (rec.project if rec else (Path(cwd).name if cwd else "")),
            "cwd": cwd,
            "messages": [m.model_dump() for m in tail],
            "message_count": len(msgs),
            "preview": next((m.text[:240] for m in reversed(msgs) if (m.text or "").strip()), ""),
            "already_managed": rec is not None,
        }

    def delete_session_permanently(self, session_id: str) -> dict[str, Any]:
        sid = str(session_id or "").strip()
        if not sid or "/" in sid or "\\" in sid or ".." in sid:
            raise ValueError("非法的 session_id")
        self.remove_worker(sid)
        disk_removed = False
        tf = self._find_transcript_file(sid)
        if tf is not None:
            try:
                tf.unlink()
                disk_removed = True
            except OSError:
                disk_removed = False
        self._store.log_journal(f"[Claude] 永久删除会话 {sid[:8]}")
        self._notify(force=True)
        return {"deleted": True, "session_id": sid, "disk_removed": disk_removed}


# Friendly alias matching OpenCodeSwarmBackend / KiroSwarmBackend / CodexSwarmBackend naming
ClaudeCodeSwarmBackend = ClaudeCodeDriver
