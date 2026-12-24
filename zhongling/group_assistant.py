"""A local draft seat for chatgroups, independent of the private assistant.

Use a fresh Codex exec like agentic._run_codex_structured. Never resume a thread,
pass the owner's bootstrap/persona or reuse the assistant's auto-approving client.
Read-only Codex is not a filesystem isolation boundary. External work and
automatic publication require independent grants from the local node owner.
"""

from __future__ import annotations

import asyncio
import base64
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

import psutil

from .codex_backend import resolve_codex_runtime
from .config import image_ext_for_mime
from .group_turns import GroupTurn, GroupTurnRequest


# Do not inherit bridge, ctl, tool provider or private assistant environment.
_RUNTIME_ENV = {
    "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA", "APPDATA", "LOCALAPPDATA",
    "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "HOME", "CODEX_HOME", "LANG", "LC_ALL",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS",
}
_CONFIG = (
    "mcp_servers={}", "project_doc_max_bytes=0", 'history.persistence="none"',
    'web_search="disabled"', "features.apply_patch_freeform=false",
    "features.js_repl=false", "features.computer_use=false", "features.apps=false",
    "features.plugins=false", "features.multi_agent=false", "features.memories=false",
    "features.hooks=false",
)


def _executable() -> list[str] | None:
    # The resolver returns (Codex, optional computer-use overrides, env). Do
    # not forward those overrides, nor run an arbitrary launcher without args.
    exe = Path(resolve_codex_runtime()[0])
    if not exe.is_absolute() or not exe.is_file():
        return None
    if exe.name.lower() in ("codex", "codex.exe"):
        return [str(exe)]
    if exe.name.lower() == "codex.cmd":
        # Windows npm shim: use the known JS entry directly. Avoid cmd.exe
        # reparsing quoted configuration and paths containing metacharacters.
        entry = exe.parent / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
        node = exe.with_name("node.exe")
        if not node.is_file():
            node = Path(shutil.which("node.exe") or "")
        if entry.is_file() and node.is_absolute() and node.is_file():
            return [str(node), str(entry)]
    return None


def _spawn(cwd: Path, output: Path, executable: list[str], model: str, images: list[dict[str, str]]):
    cmd = [*executable, "-a", "never", "--disable", "shell_tool", "--disable", "unified_exec"]
    for setting in _CONFIG:
        cmd.extend(["-c", setting])
    cmd.extend(["exec", "--ephemeral", "--sandbox", "read-only", "--skip-git-repo-check",
                "--output-last-message", str(output)])
    if model:
        cmd.extend(["--model", model])
    # Treat names as display metadata only. The temp directory belongs to
    # this attempt and is removed on completion, cancellation or spawn error.
    for index, image in enumerate(images, 1):
        path = output.parent / f"input-{index}{image_ext_for_mime(image['mime_type'])}"
        path.write_bytes(base64.b64decode(image["data"], validate=True))
        cmd.extend(["--image", str(path)])
    cmd.append("-")
    return subprocess.Popen(
        cmd, cwd=str(cwd), env={k: v for k, v in os.environ.items() if k.upper() in _RUNTIME_ENV},
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _terminate(proc):
    if proc.poll() is not None:
        return
    # The Windows npm shim can have both a Node child and a Codex grandchild.
    try:
        children = psutil.Process(proc.pid).children(recursive=True)
    except psutil.Error:
        children = []
    for child in reversed(children):
        try:
            child.kill()
        except psutil.Error:
            pass
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=5)


class GroupAssistant:
    """One local slot, cancellable by exact (work_id, attempt) only."""

    def __init__(self, manager, data_dir):
        self._manager = manager
        self._data = Path(data_dir)
        self._disabled = False
        self._turns: dict[tuple[str, str], GroupTurn] = {}
        self._active: GroupTurn | None = None
        self._task: asyncio.Task | None = None
        self._proc = None

    def _settings(self) -> tuple[list[str], str] | None:
        if self._disabled or self._manager is None:
            return None
        config = self._manager.get_engine_config()
        if not config.get("available_engines", {}).get("codex"):
            return None
        model = str(config.get("codex_model") or "").strip()
        if model and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,127}", model):
            return None
        executable = _executable()
        return (executable, model) if executable else None

    @property
    def available(self) -> bool:
        return self._settings() is not None

    def failure_code(self, work_id: str, turn_key: str) -> str:
        # Keep process diagnostics out of turn snapshots and room data.
        turn = self._turns.get((work_id, turn_key))
        if turn is None:
            return "unavailable" if not self.available else "unknown"
        return getattr(turn, "failure_code", "failed")

    async def turn(self, cmd: dict) -> dict:
        req = GroupTurnRequest(**cmd)
        key = (req.work_id, req.turn_key)
        turn = self._turns.get(key)
        if turn is None:
            if req.op != "start":
                return {"state": "unknown"}
            if self._active:
                return {"state": "busy"}
            settings = self._settings()
            if not settings or not req.prompt.strip() or req.expected_engine not in ("", "codex"):
                return {"state": "failed"}
            turn = self._active = GroupTurn(req.revision, "codex", self)
            self._turns[key] = turn
            if len(self._turns) > 128:
                del self._turns[next(iter(self._turns))]
            self._task = asyncio.create_task(self._run(turn, req.prompt, *settings, req.images))
        if req.op == "cancel":
            await self._cancel(turn)
        if req.op == "steer":
            # Codex exec is single-shot. The BFF cancels and requeues the new direction.
            return {"state": "unsupported"}
        return turn.snapshot()

    async def _cancel(self, turn):
        turn.state = "cancelled"
        turn.text = ""
        if self._active is turn:
            task, proc = self._task, self._proc
            if proc is not None:
                await asyncio.to_thread(_terminate, proc)
            await asyncio.shield(task)

    async def _run(self, turn, prompt, executable, model, images):
        try:
            if turn.state != "running":
                return
            self._data.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="group-assistant-", dir=self._data) as tmp:
                cwd, output = Path(tmp) / "empty", Path(tmp) / "draft.txt"
                cwd.mkdir()
                proc = self._proc = await asyncio.to_thread(_spawn, cwd, output, executable, model, images)
                try:
                    if turn.state != "running":
                        return
                    _, err = await asyncio.to_thread(proc.communicate, prompt.encode("utf8"), timeout=180)
                    if proc.returncode:
                        error = (err or b"").lower()
                        if any(s in error for s in (b"unexpected argument", b"unknown feature",
                                                     b"unrecognized option")):
                            self._disabled = True
                            turn.failure_code = "incompatible"
                        elif any(s in error for s in (b"unauthorized", b"not logged in", b"codex login",
                                                       b"authentication failed")):
                            turn.failure_code = "login"
                        elif b"rate limit" in error or b"quota" in error:
                            turn.failure_code = "quota"
                        turn.finish("failed")
                    elif output.is_file() and output.stat().st_size <= 128000:
                        turn.finish("done", output.read_text(encoding="utf8"))
                    else:
                        turn.finish("failed")
                finally:
                    if proc.poll() is None:
                        await asyncio.to_thread(_terminate, proc)
        except FileNotFoundError:
            self._disabled = True
            turn.failure_code = "unavailable"
            turn.finish("failed")
        except subprocess.TimeoutExpired:
            turn.failure_code = "timeout"
            turn.finish("unknown")
        except Exception:
            # Never surface local paths, provider diagnostics or tool output.
            turn.finish("failed")
        finally:
            self._active = self._task = self._proc = None

    async def close(self):
        self._disabled = True
        if self._active:
            await self._cancel(self._active)
        self._turns.clear()
