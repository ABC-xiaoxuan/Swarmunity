"""Lightweight Persistent Codex `app-server --stdio` Client for Zhongling Assistant.

Enables Zhongling Assistant to run natively on Codex (dual-engine alongside `agy`),
lazily spawned ONLY when the user selects Codex (or when `agy` is not installed).
Supports multi-turn persistent threads, streaming text deltas, live tool badges,
native `localImage` inputs, turn interruption, and `python -m zhongling.ctl` execution.
"""

from __future__ import annotations

from concurrent.futures import Future
import json
import os
import subprocess
import threading
import time
from typing import Any, Callable
import uuid

import psutil

from .codex_backend import _item_to_tool_title, resolve_codex_runtime
from .config import BASE_DIR


class AssistantCodexClient:
    """Self-contained stdio JSON-RPC client for a Codex assistant thread."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._initialized = False
        self._next_rpc_id = 1
        self._pending_rpc: dict[int, Future[dict[str, Any]]] = {}
        # Active turn callbacks keyed by thread_id
        self._active_turns: dict[str, dict[str, Any]] = {}

    def is_alive(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None and self._initialized

    def ensure_started(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None and self._initialized:
                return
            self._cleanup_locked()
            codex_exe, extra_args, extra_env = resolve_codex_runtime()
            cmd = [codex_exe, *extra_args, "app-server", "--stdio"]
            env = dict(os.environ)
            env.update(extra_env)
            no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                cwd=str(BASE_DIR),
                env=env,
                creationflags=no_win,
            )
            self._proc = proc
            self._initialized = False
            threading.Thread(target=self._stdout_loop, args=(proc,), name="zl-asst-codex-out", daemon=True).start()
            threading.Thread(target=self._stderr_loop, args=(proc,), name="zl-asst-codex-err", daemon=True).start()

        self._rpc_call(
            "initialize",
            {"clientInfo": {"name": "zhongling-assistant", "version": "1.0"}, "capabilities": {}},
            timeout=20.0,
        )
        self._rpc_notify("initialized", {})
        with self._lock:
            self._initialized = True

    def _cleanup_locked(self) -> None:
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
                fut.set_exception(RuntimeError("Codex 助理进程已关闭"))
        self._pending_rpc.clear()
        for tinfo in list(self._active_turns.values()):
            tinfo["error"] = "Codex 助理进程已关闭"
            tinfo["done_evt"].set()
        self._active_turns.clear()

    def shutdown(self) -> None:
        with self._lock:
            self._cleanup_locked()

    def _send_json(self, payload: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            raise RuntimeError("Codex 助理进程未运行")
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        with self._write_lock:
            proc.stdin.write(line)
            proc.stdin.flush()

    def _rpc_call(self, method: str, params: dict[str, Any], timeout: float = 30.0) -> dict[str, Any]:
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
        for _ in proc.stderr:
            pass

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
                self._dispatch(msg)
        finally:
            with self._lock:
                if self._proc is proc:
                    self._cleanup_locked()

    def _dispatch(self, msg: dict[str, Any]) -> None:
        has_id = "id" in msg and msg["id"] is not None
        method = msg.get("method")

        if has_id and method is None:
            rid = msg["id"]
            with self._lock:
                fut = self._pending_rpc.pop(rid, None)
            if fut and not fut.done():
                if msg.get("error"):
                    err = msg["error"]
                    emsg = err.get("message") if isinstance(err, dict) else str(err)
                    fut.set_exception(RuntimeError(f"Codex RPC Error: {emsg}"))
                else:
                    fut.set_result(msg.get("result") or {})
            return

        if has_id and method:
            # Auto-approve tool execution so assistant can run `python -m zhongling.ctl` seamlessly
            if method in (
                "item/commandExecution/requestApproval",
                "item/fileChange/requestApproval",
                "execCommandApproval",
                "applyPatchApproval",
            ):
                self._send_json({"jsonrpc": "2.0", "id": msg["id"], "result": {"decision": "accept"}})
            else:
                self._send_json(
                    {
                        "jsonrpc": "2.0",
                        "id": msg["id"],
                        "error": {"code": -32601, "message": f"Unsupported method: {method}"},
                    }
                )
            return

        if method:
            self._handle_notification(str(method), msg.get("params") or {})

    def _handle_notification(self, method: str, params: dict[str, Any]) -> None:
        tid = str(params.get("threadId") or params.get("conversationId") or "")
        with self._lock:
            tinfo = self._active_turns.get(tid)
        if tinfo is None:
            return

        if method == "turn/started":
            turn = params.get("turn") or {}
            if turn.get("id"):
                tinfo["turn_id"] = str(turn["id"])
        elif method == "item/agentMessage/delta":
            delta = str(params.get("delta") or "")
            if delta:
                tinfo["chunks"].append(delta)
                cb = tinfo.get("on_text_delta")
                if cb:
                    try:
                        cb(delta)
                    except Exception:
                        pass
        elif method in ("item/started", "item/completed"):
            it = params.get("item") or {}
            itype = str(it.get("type") or "")
            if itype == "agentMessage" and method == "item/completed":
                full = str(it.get("text") or "").strip()
                if full and not "".join(tinfo["chunks"]).strip():
                    tinfo["chunks"].append(full)
                    cb = tinfo.get("on_text_delta")
                    if cb:
                        try:
                            cb(full)
                        except Exception:
                            pass
            elif itype in ("commandExecution", "fileChange", "mcpToolCall", "webSearch", "collabAgentToolCall"):
                tc_id = str(it.get("id") or uuid.uuid4().hex[:6])
                title = _item_to_tool_title(it)
                raw_st = str(it.get("status") or ("in_progress" if method == "item/started" else "completed")).lower()
                st = (
                    "completed"
                    if raw_st in ("completed", "succeeded", "ok")
                    else ("failed" if raw_st in ("failed", "declined", "error") else "in_progress")
                )
                tcb = tinfo.get("on_tool_update")
                if tcb:
                    try:
                        tcb(tc_id, title, st)
                    except Exception:
                        pass
        elif method == "error":
            if not params.get("willRetry"):
                err_obj = params.get("error") or {}
                tinfo["error"] = str(err_obj.get("message") if isinstance(err_obj, dict) else err_obj or "Codex 出错")
                tinfo["done_evt"].set()
        elif method == "turn/completed":
            turn = params.get("turn") or {}
            status = str(turn.get("status") or "completed").lower()
            tinfo["stop_reason"] = "cancelled" if status == "interrupted" else "end_turn"
            if status == "failed":
                err_obj = turn.get("error") or {}
                tinfo["error"] = str(err_obj.get("message") if isinstance(err_obj, dict) else err_obj or "执行失败")
            tinfo["done_evt"].set()

    def ensure_thread(self, existing_tid: str = "", model: str | None = None, force_new: bool = False) -> tuple[str, bool]:
        """Return (thread_id, is_new_thread)."""
        self.ensure_started()
        if existing_tid and not force_new:
            try:
                self._rpc_call(
                    "thread/resume",
                    {
                        "threadId": existing_tid,
                        "cwd": str(BASE_DIR),
                        "sandbox": "danger-full-access",
                        "approvalPolicy": "never",
                    },
                    timeout=20.0,
                )
                return existing_tid, False
            except Exception:
                pass

        params: dict[str, Any] = {
            "cwd": str(BASE_DIR),
            "sandbox": "danger-full-access",
            "approvalPolicy": "never",
        }
        if model and model.strip():
            params["model"] = model.strip()
        if reasoning_effort and reasoning_effort.strip():
            params["effort"] = reasoning_effort.strip()
        res = self._rpc_call("thread/start", params, timeout=25.0)
        th = res.get("thread") or {}
        tid = str(th.get("id") or res.get("threadId") or "")
        if not tid:
            raise RuntimeError("Codex 助理 thread/start 未返回 threadId")
        return tid, True

    def run_turn(
        self,
        thread_id: str,
        prompt_text: str,
        image_paths: list[str] | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
        on_text_delta: Callable[[str], None] | None = None,
        on_tool_update: Callable[[str, str, str], None] | None = None,
    ) -> tuple[str, str]:
        """Execute a turn and return (full_text, stop_reason)."""
        done_evt = threading.Event()
        tinfo: dict[str, Any] = {
            "done_evt": done_evt,
            "turn_id": "",
            "chunks": [],
            "error": "",
            "stop_reason": "end_turn",
            "on_text_delta": on_text_delta,
            "on_tool_update": on_tool_update,
        }
        with self._lock:
            self._active_turns[thread_id] = tinfo

        input_items: list[dict[str, Any]] = []
        if prompt_text:
            input_items.append({"type": "text", "text": prompt_text})
        for img_p in image_paths or []:
            if img_p:
                input_items.append({"type": "localImage", "path": img_p})

        params: dict[str, Any] = {
            "threadId": thread_id,
            "input": input_items,
            "cwd": str(BASE_DIR),
            "sandbox": "danger-full-access",
            "approvalPolicy": "never",
        }
        if model and model.strip():
            params["model"] = model.strip()
        if reasoning_effort and reasoning_effort.strip():
            params["effort"] = reasoning_effort.strip()

        try:
            res = self._rpc_call("turn/start", params, timeout=30.0)
            turn = res.get("turn") or {}
            if turn.get("id"):
                tinfo["turn_id"] = str(turn["id"])
            done_evt.wait()
            if tinfo["error"]:
                raise RuntimeError(tinfo["error"])
            return "".join(tinfo["chunks"]).strip(), str(tinfo["stop_reason"] or "end_turn")
        finally:
            with self._lock:
                self._active_turns.pop(thread_id, None)

    def steer_turn(
        self,
        thread_id: str,
        prompt_text: str,
        image_paths: list[str] | None = None,
    ) -> bool:
        """Interject a message into an active Codex assistant turn via `turn/steer`."""
        if not thread_id or not self.is_alive():
            return False
        with self._lock:
            tinfo = self._active_turns.get(thread_id)
            turn_id = str((tinfo or {}).get("turn_id") or "")
        if not turn_id:
            return False
        input_items: list[dict[str, Any]] = []
        if prompt_text:
            input_items.append({"type": "text", "text": prompt_text})
        for img_p in image_paths or []:
            if img_p:
                input_items.append({"type": "localImage", "path": img_p})
        if not input_items:
            return False
        try:
            res = self._rpc_call(
                "turn/steer",
                {
                    "threadId": thread_id,
                    "expectedTurnId": turn_id,
                    "input": input_items,
                },
                timeout=10.0,
            )
            if res.get("turnId") and str(res.get("turnId")) != turn_id:
                return False
            with self._lock:
                tinfo2 = self._active_turns.get(thread_id)
                if tinfo2 is not None and str(tinfo2.get("turn_id") or "") == turn_id:
                    tinfo2["chunks"] = []
            return True
        except Exception:
            return False

    def interrupt(self, thread_id: str) -> None:
        if not thread_id or not self.is_alive():
            return
        with self._lock:
            tinfo = self._active_turns.get(thread_id)
            turn_id = str((tinfo or {}).get("turn_id") or "")
        params: dict[str, Any] = {"threadId": thread_id}
        if turn_id:
            params["turnId"] = turn_id
        try:
            self._rpc_call("turn/interrupt", params, timeout=5.0)
        except Exception:
            pass

    def close_thread(self, thread_id: str) -> None:
        if not thread_id or not self.is_alive():
            return
        try:
            self._rpc_call("thread/unsubscribe", {"threadId": thread_id}, timeout=5.0)
        except Exception:
            pass
