"""Command dispatcher for Zhongling: send prompts to existing agy sessions,
launch new sessions, or open an interactive terminal window on Windows.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .models import DispatchJob
from .store import MemoryStore


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _find_agy_exe() -> str:
    found = shutil.which("agy") or shutil.which("agy.exe")
    if found:
        return found
    fallback = Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe"
    if fallback.exists():
        return str(fallback)
    return "agy"


class CommandDispatcher:
    def __init__(self, store: MemoryStore, on_update: Callable[[], None] | None = None) -> None:
        self._store = store
        self._on_update = on_update
        self._lock = threading.RLock()
        self._jobs: dict[str, DispatchJob] = {}

    def list_jobs(self) -> list[DispatchJob]:
        with self._lock:
            return [j.model_copy(deep=True) for j in self._jobs.values()]

    def get_job(self, job_id: str) -> DispatchJob | None:
        with self._lock:
            j = self._jobs.get(job_id)
            return j.model_copy(deep=True) if j else None

    def _notify(self) -> None:
        if self._on_update:
            try:
                self._on_update()
            except Exception:
                pass

    def _append_output(self, job_id: str, line: str) -> None:
        if not line:
            return
        with self._lock:
            j = self._jobs.get(job_id)
            if j is None:
                return
            j.output_lines.append(line[:500])
            if len(j.output_lines) > 120:
                j.output_lines = j.output_lines[-120:]
        self._notify()

    def send_to_existing(
        self,
        work_id: str,
        prompt: str,
        cwd: str | None = None,
        model: str | None = None,
        idea_id: str | None = None,
        mode: str = "accept-edits",
        skip_permissions: bool = True,
    ) -> DispatchJob:
        with self._lock:
            for existing in self._jobs.values():
                if existing.work_id == work_id and existing.status in ("queued", "running"):
                    raise ValueError("该会话已有一条后台指令正在执行中，请等它完成再发")

        job_id = uuid.uuid4().hex[:10]
        job = DispatchJob(
            job_id=job_id,
            kind="send_existing",
            work_id=work_id,
            prompt=prompt,
            cwd=cwd,
            model=model,
            status="running",
            started_at=_utc_now_iso(),
            output_lines=[f"正在向会话 {work_id[:8]} 发送指令…"],
        )
        with self._lock:
            self._jobs[job_id] = job

        if idea_id:
            self._store.update_idea(work_id, idea_id, status="sent")
        self._store.log_journal(f"向会话 {work_id[:8]} 下发指令：{prompt[:90]}")
        self._notify()

        t = threading.Thread(
            target=self._run_agy_worker,
            args=(job_id, work_id, prompt, cwd, model, mode, None, None, skip_permissions),
            daemon=True,
        )
        t.start()
        return job.model_copy(deep=True)

    def create_new_session(
        self,
        prompt: str,
        cwd: str | None = None,
        model: str | None = None,
        project: str | None = None,
        title: str | None = None,
        mode: str = "accept-edits",
        skip_permissions: bool = True,
    ) -> DispatchJob:
        job_id = uuid.uuid4().hex[:10]
        job = DispatchJob(
            job_id=job_id,
            kind="create_new",
            work_id=None,
            prompt=prompt,
            cwd=cwd,
            model=model,
            status="running",
            started_at=_utc_now_iso(),
            output_lines=[f"正在工作目录 {cwd or '(默认)'} 拉起新会话…"],
        )
        with self._lock:
            self._jobs[job_id] = job

        self._store.log_journal(f"拉起新会话（{project or cwd or '默认'}）：{prompt[:90]}")
        self._notify()

        t = threading.Thread(
            target=self._run_agy_worker,
            args=(job_id, None, prompt, cwd, model, mode, project, title, skip_permissions),
            daemon=True,
        )
        t.start()
        return job.model_copy(deep=True)

    def _run_agy_worker(
        self,
        job_id: str,
        work_id: str | None,
        prompt: str,
        cwd: str | None,
        model: str | None,
        mode: str,
        project: str | None,
        title: str | None,
        skip_permissions: bool = True,
    ) -> None:
        agy = _find_agy_exe()
        cmd = [agy]
        if work_id and not work_id.startswith("proc-") and not work_id.startswith("manual-"):
            cmd.extend(["--conversation", work_id])
        cmd.extend(["--print", prompt, "--output-format", "stream-json"])
        if skip_permissions:
            cmd.append("--dangerously-skip-permissions")
        if mode in ("accept-edits", "auto", "plan"):
            cmd.extend(["--mode", mode])
        if model:
            cmd.extend(["--model", model])

        run_cwd = cwd if (cwd and Path(cwd).is_dir()) else None

        try:
            proc = subprocess.Popen(
                cmd,
                cwd=run_cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
            discovered_cid: str | None = work_id
            permission_denied_msg: str | None = None
            step_updates_seen = 0
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                if "auto-denied" in line or "no output produced" in line:
                    permission_denied_msg = line
                # Skip noisy internal glog info lines unless it's an error
                if len(line) > 6 and line[0] in ("I", "W") and line[1:5].isdigit() and "]" in line[:48]:
                    continue
                display: str | None = line
                try:
                    ev = json.loads(line)
                    if isinstance(ev, dict):
                        cid = (
                            ev.get("conversation_id")
                            or ev.get("conversationId")
                            or ev.get("session_id")
                            or ev.get("sessionId")
                        )
                        if cid and not discovered_cid:
                            discovered_cid = str(cid)
                            with self._lock:
                                self._jobs[job_id].result_conversation_id = discovered_cid
                                self._jobs[job_id].work_id = discovered_cid
                            if title or project:
                                self._store.upsert_memory(
                                    discovered_cid,
                                    {
                                        "custom_title": title or None,
                                        "project": project or None,
                                    },
                                )
                        ev_type = str(ev.get("type") or ev.get("event") or "")
                        text_piece = (
                            ev.get("text")
                            or ev.get("content")
                            or ev.get("delta")
                            or ev.get("result")
                            or ev.get("message")
                            or ""
                        )
                        if isinstance(text_piece, str) and text_piece.strip():
                            display = f"[{ev_type}] {text_piece.strip()}" if ev_type else text_piece.strip()
                        elif ev_type == "step_update":
                            step_updates_seen += 1
                            if step_updates_seen == 1 or step_updates_seen % 10 == 0:
                                display = f"Agent 正在后台推进中…（已收到 {step_updates_seen} 次状态更新）"
                            else:
                                display = None
                        elif ev_type:
                            display = f"[{ev_type}]"
                except json.JSONDecodeError:
                    pass
                if display:
                    self._append_output(job_id, display)

            rc = proc.wait()
            with self._lock:
                j = self._jobs[job_id]
                j.finished_at = _utc_now_iso()
                if permission_denied_msg:
                    j.status = "error"
                    j.error = permission_denied_msg
                    j.output_lines.append("✗ 无头模式因工具权限被自动拒绝，未产出回复；请勾选「自动放行工具权限」或在终端打开。")
                elif rc == 0:
                    j.status = "done"
                    j.output_lines.append("✓ 执行完成")
                else:
                    j.status = "error"
                    j.error = f"agy 退出码 {rc}"
                    j.output_lines.append(f"✗ 退出码 {rc}")
        except Exception as exc:
            with self._lock:
                j = self._jobs[job_id]
                j.finished_at = _utc_now_iso()
                j.status = "error"
                j.error = str(exc)
                j.output_lines.append(f"✗ 启动失败: {exc}")
        finally:
            self._notify()

    def open_in_terminal(self, work_id: str | None = None, cwd: str | None = None) -> dict[str, str]:
        """Launch an interactive agy session in Windows Terminal (or PowerShell fallback)."""
        agy = _find_agy_exe()
        target_dir = cwd if (cwd and Path(cwd).is_dir()) else str(Path.cwd())

        if work_id and not work_id.startswith("proc-") and not work_id.startswith("manual-"):
            agy_args = [agy, "--conversation", work_id]
        else:
            agy_args = [agy]

        wt = shutil.which("wt") or shutil.which("wt.exe")
        if wt:
            subprocess.Popen(
                [wt, "-d", target_dir, *agy_args],
                creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
            )
            return {"status": "opened", "terminal": "wt", "cwd": target_dir}

        ps_cmd = f'Set-Location "{target_dir}"; & "{agy}"'
        if len(agy_args) > 1:
            ps_cmd += f' --conversation "{agy_args[2]}"'
        subprocess.Popen(
            ["powershell.exe", "-NoExit", "-Command", ps_cmd],
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
        )
        return {"status": "opened", "terminal": "powershell", "cwd": target_dir}
