"""Lightweight Persistent OpenCode `opencode acp` Client for Zhongling Assistant.

Enables Zhongling Assistant to run natively on OpenCode (alongside `agy` and `Codex`),
lazily spawned ONLY when the user selects OpenCode (or when `agy` and `Codex` are unavailable).
Supports multi-turn persistent ACP sessions, isolated neutral CWD (avoiding `AGENTS.md` leakage),
model selection via `session/set_config_option`, streaming text/tool/usage updates,
safe `session/load` replay suppression (no duplicate messages), turn cancellation,
and Windows `CREATE_NO_WINDOW` / `.cmd` shim compatibility.
"""

from __future__ import annotations

from concurrent.futures import Future
import json
import os
import subprocess
import threading
import uuid
from typing import Any, Callable

import psutil

from .config import get_neutral_worker_cwd
from .swarm import (
    _build_opencode_acp_command,
    _find_opencode_exe,
    save_opencode_models_cache,
)


class AssistantOpenCodeClient:
    """Self-contained stdio ACP JSON-RPC client for an OpenCode assistant session."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._initialized = False
        self._next_rpc_id = 1
        self._pending_rpc: dict[int, Future[dict[str, Any]]] = {}
        self._last_stderr: list[str] = []
        # Active turn callbacks keyed by session_id
        self._active_turns: dict[str, dict[str, Any]] = {}
        # Sessions currently replaying persisted history inside `session/load`
        self._suppress_replay_sids: set[str] = set()
        # Last applied model per session_id to avoid redundant RPC calls
        self._applied_models: dict[str, str] = {}
        # Sessions already created or loaded in the current live ACP process
        self._loaded_sids: set[str] = set()

    def is_alive(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None and self._initialized

    def ensure_started(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None and self._initialized:
                return
            self._cleanup_locked()
            exe = _find_opencode_exe()
            if not exe:
                raise RuntimeError("本机未检测到 OpenCode CLI，请确认 opencode 已加入 PATH")
            cmd = _build_opencode_acp_command(exe)
            no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            popen_kwargs: dict[str, Any] = {
                "stdin": subprocess.PIPE,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
                "bufsize": 1,
                "cwd": str(get_neutral_worker_cwd()),
                "creationflags": no_win,
            }
            try:
                from .opencode_providers import OpenCodeProviderManager

                provider_env = OpenCodeProviderManager().build_subprocess_env()
                if provider_env is not None:
                    popen_kwargs["env"] = provider_env
            except Exception:
                pass
            proc = subprocess.Popen(cmd, **popen_kwargs)
            self._proc = proc
            self._initialized = False
            threading.Thread(
                target=self._stdout_loop,
                args=(proc,),
                name="zl-asst-opencode-out",
                daemon=True,
            ).start()
            threading.Thread(
                target=self._stderr_loop,
                args=(proc,),
                name="zl-asst-opencode-err",
                daemon=True,
            ).start()

        self._rpc_call(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {},
                "clientInfo": {"name": "zhongling-assistant", "version": "1.0.0"},
            },
            timeout=20.0,
        )
        with self._lock:
            self._initialized = True

    def _cleanup_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._initialized = False
        self._applied_models.clear()
        self._suppress_replay_sids.clear()
        self._loaded_sids.clear()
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
        tail = self._last_stderr[-1] if self._last_stderr else "OpenCode 助理 ACP 连接已关闭"
        for fut in list(self._pending_rpc.values()):
            if not fut.done():
                fut.set_exception(RuntimeError(tail))
        self._pending_rpc.clear()
        self._active_turns.clear()

    def shutdown(self) -> None:
        with self._lock:
            self._cleanup_locked()

    def _send_json(self, payload: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            raise RuntimeError("OpenCode 助理 ACP 进程未运行")
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        with self._write_lock:
            proc.stdin.write(line)
            proc.stdin.flush()

    def _rpc_call(self, method: str, params: dict[str, Any], timeout: float | None = 30.0) -> dict[str, Any]:
        with self._lock:
            rid = self._next_rpc_id
            self._next_rpc_id += 1
            fut: Future[dict[str, Any]] = Future()
            self._pending_rpc[rid] = fut
        try:
            self._send_json({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            return fut.result(timeout=timeout)
        finally:
            with self._lock:
                self._pending_rpc.pop(rid, None)

    def _rpc_notify(self, method: str, params: dict[str, Any]) -> None:
        self._send_json({"jsonrpc": "2.0", "method": method, "params": params})

    def _stderr_loop(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stderr is not None
        for raw in proc.stderr:
            line = raw.strip()
            if not line:
                continue
            with self._lock:
                self._last_stderr.append(line[:300])
                if len(self._last_stderr) > 60:
                    self._last_stderr = self._last_stderr[-60:]

    def _stdout_loop(self, proc: subprocess.Popen[str]) -> None:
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
                    self._dispatch(msg)
        finally:
            with self._lock:
                if self._proc is proc:
                    self._cleanup_locked()

    def _dispatch(self, msg: dict[str, Any]) -> None:
        has_id = "id" in msg and msg["id"] is not None
        method = msg.get("method")

        if has_id and not method:
            rid = msg["id"]
            with self._lock:
                fut = self._pending_rpc.pop(rid, None)
            if fut and not fut.done():
                if msg.get("error") is not None:
                    err = msg["error"]
                    emsg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                    fut.set_exception(RuntimeError(f"OpenCode RPC Error: {emsg}"))
                else:
                    fut.set_result(msg.get("result") or {})
            return

        if has_id and method:
            # Auto-approve tool execution so assistant can run `python -m zhongling.ctl` seamlessly
            if method == "session/request_permission":
                options = (msg.get("params") or {}).get("options") or []
                chosen = ""
                for pref in ("allow_always", "allow_once"):
                    for o in options:
                        if isinstance(o, dict) and o.get("kind") == pref and o.get("optionId"):
                            chosen = str(o["optionId"])
                            break
                    if chosen:
                        break
                if not chosen and options and isinstance(options[0], dict):
                    chosen = str(options[0].get("optionId") or "allow")
                if not chosen:
                    chosen = "allow"
                self._send_json(
                    {
                        "jsonrpc": "2.0",
                        "id": msg["id"],
                        "result": {"outcome": {"outcome": "selected", "optionId": chosen}},
                    }
                )
            else:
                self._send_json(
                    {
                        "jsonrpc": "2.0",
                        "id": msg["id"],
                        "error": {"code": -32601, "message": f"Unsupported method: {method}"},
                    }
                )
            return

        if method == "session/update":
            self._handle_session_update(msg.get("params") or {})

    def _handle_session_update(self, params: dict[str, Any]) -> None:
        sid = str(params.get("sessionId") or "")
        upd = params.get("update") or {}
        if not sid or not isinstance(upd, dict):
            return
        with self._lock:
            # Ignore replayed history events emitted by OpenCode during `session/load`,
            # as well as any out-of-turn notifications when no prompt turn is active.
            if sid in self._suppress_replay_sids:
                return
            tinfo = self._active_turns.get(sid)
        if tinfo is None:
            return

        utype = str(upd.get("sessionUpdate") or upd.get("type") or "")
        if utype == "usage_update":
            ucb = tinfo.get("on_usage_update")
            if ucb:
                try:
                    used = int(upd.get("used")) if "used" in upd and upd.get("used") is not None else None
                    size = int(upd.get("size")) if "size" in upd and upd.get("size") is not None else None
                    ucb(used, size)
                except Exception:
                    pass
        elif utype == "agent_message_chunk":
            content = upd.get("content") or {}
            txt = content.get("text") if isinstance(content, dict) else str(content)
            if txt:
                tinfo["chunks"].append(txt)
                cb = tinfo.get("on_text_delta")
                if cb:
                    try:
                        cb(txt)
                    except Exception:
                        pass
        elif utype == "agent_thought_chunk":
            cb = tinfo.get("on_thought")
            if cb:
                try:
                    cb()
                except Exception:
                    pass
        elif utype in ("tool_call", "tool_call_update"):
            tc_id = str(upd.get("toolCallId") or upd.get("id") or uuid.uuid4().hex[:6])
            title = str(upd.get("title") or upd.get("name") or "")
            status = str(upd.get("status") or ("in_progress" if utype == "tool_call" else ""))
            tcb = tinfo.get("on_tool_update")
            if tcb:
                try:
                    tcb(tc_id, title, status)
                except Exception:
                    pass

    def _capture_session_meta(self, sid: str, res: dict[str, Any]) -> None:
        config_options = res.get("configOptions") or []
        if not isinstance(config_options, list):
            return
        for config in config_options:
            if not isinstance(config, dict):
                continue
            if str(config.get("id") or "") != "model":
                continue
            parsed: list[dict[str, str]] = []
            for option in config.get("options") or []:
                if not isinstance(option, dict):
                    continue
                val = str(option.get("value") or "").strip()
                if val:
                    parsed.append({"id": val, "name": str(option.get("name") or val).strip() or val})
            if parsed:
                save_opencode_models_cache(parsed)
            cur = str(config.get("currentValue") or "").strip()
            if cur:
                with self._lock:
                    self._applied_models[sid] = cur

    def apply_model(self, session_id: str, model: str | None) -> None:
        clean_m = (model or "").strip()
        if not session_id or not clean_m:
            return
        with self._lock:
            if self._applied_models.get(session_id) == clean_m:
                return
        try:
            self._rpc_call(
                "session/set_config_option",
                {"sessionId": session_id, "configId": "model", "value": clean_m},
                timeout=5.0,
            )
            with self._lock:
                self._applied_models[session_id] = clean_m
        except Exception:
            pass

    def ensure_session(
        self,
        existing_sid: str = "",
        model: str | None = None,
        force_new: bool = False,
        force_reconnect: bool = False,
    ) -> tuple[str, bool]:
        """Return (session_id, is_new_session), suppressing `session/load` history replays."""
        self.ensure_started()
        with self._lock:
            already_loaded = bool(
                existing_sid
                and not force_new
                and not force_reconnect
                and existing_sid in self._loaded_sids
                and self.is_alive()
            )
        if already_loaded:
            self.apply_model(existing_sid, model)
            return existing_sid, False

        run_cwd = str(get_neutral_worker_cwd().resolve())

        if existing_sid and not force_new:
            for method in ("session/resume", "session/load"):
                with self._lock:
                    self._suppress_replay_sids.add(existing_sid)
                try:
                    res = self._rpc_call(
                        method,
                        {"sessionId": existing_sid, "cwd": run_cwd, "mcpServers": []},
                        timeout=35.0,
                    )
                    with self._lock:
                        self._loaded_sids.add(existing_sid)
                    self._capture_session_meta(existing_sid, res)
                    self.apply_model(existing_sid, model)
                    return existing_sid, False
                except Exception:
                    continue
                finally:
                    with self._lock:
                        self._suppress_replay_sids.discard(existing_sid)

        res = self._rpc_call("session/new", {"cwd": run_cwd, "mcpServers": []}, timeout=25.0)
        new_sid = str(res.get("sessionId") or "")
        if not new_sid:
            raise RuntimeError("OpenCode 助理 session/new 未返回 sessionId")
        with self._lock:
            self._loaded_sids.add(new_sid)
        self._capture_session_meta(new_sid, res)
        self.apply_model(new_sid, model)
        return new_sid, True

    def run_turn(
        self,
        session_id: str,
        prompt_blocks: list[dict[str, Any]],
        model: str | None = None,
        on_text_delta: Callable[[str], None] | None = None,
        on_thought: Callable[[], None] | None = None,
        on_tool_update: Callable[[str, str, str], None] | None = None,
        on_usage_update: Callable[[int | None, int | None], None] | None = None,
    ) -> tuple[str, str]:
        """Execute a prompt turn and return (full_text, stop_reason)."""
        self.apply_model(session_id, model)
        tinfo: dict[str, Any] = {
            "chunks": [],
            "on_text_delta": on_text_delta,
            "on_thought": on_thought,
            "on_tool_update": on_tool_update,
            "on_usage_update": on_usage_update,
        }
        with self._lock:
            self._active_turns[session_id] = tinfo
        try:
            res = self._rpc_call(
                "session/prompt",
                {"sessionId": session_id, "prompt": prompt_blocks},
                timeout=None,
            )
            stop_reason = str((res or {}).get("stopReason") or "end_turn")
            return "".join(tinfo["chunks"]).strip(), stop_reason
        finally:
            with self._lock:
                self._active_turns.pop(session_id, None)

    def cancel(self, session_id: str) -> None:
        if not session_id or not self.is_alive():
            return
        try:
            self._rpc_notify("session/cancel", {"sessionId": session_id})
        except Exception:
            pass

    def close_session(self, session_id: str) -> None:
        if not session_id:
            return
        with self._lock:
            self._applied_models.pop(session_id, None)
            self._loaded_sids.discard(session_id)
        if not self.is_alive():
            return
        try:
            self._rpc_call("session/close", {"sessionId": session_id}, timeout=5.0)
        except Exception:
            pass
