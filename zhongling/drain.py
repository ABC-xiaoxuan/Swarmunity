"""Graceful Drain & Idle Auto-Restart Coordinator for Zhongling Swarm Daemon (3722).

Runs inside the hot-reloadable Web UI server (`zhongling.ui_server`, port 3721) so it
works immediately without requiring a prior restart of `3722`, and restarts ONLY the
`3722` Swarm Daemon once all running / waiting-approval / queued tasks finish cleanly
for a quiet debounce window — keeping `3721`, `run.py`, and the public `bridge` online!
"""

from __future__ import annotations

import json
import os
import py_compile
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import httpx
import psutil

from .config import BASE_DIR, DAEMON_HOST, DAEMON_PORT, DAEMON_URL, DATA_DIR, ensure_data_dirs


DRAIN_STATE_FILE = DATA_DIR / "drain_state.json"
DEFAULT_QUIET_WINDOW_SEC = 12.0
DEFAULT_POLL_INTERVAL_SEC = 3.0


def _local_now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _parse_daemon_host_port(daemon_url: str) -> tuple[str, int]:
    try:
        u = urlparse(daemon_url)
        host = u.hostname or DAEMON_HOST
        port = u.port or DAEMON_PORT
        return host, int(port)
    except Exception:
        return DAEMON_HOST, DAEMON_PORT


def _compile_check_backend() -> tuple[bool, str]:
    """Compile-check all zhongling/*.py files before touching the live 3722 Daemon."""
    pkg_dir = BASE_DIR / "zhongling"
    for py_file in sorted(pkg_dir.glob("*.py")):
        try:
            py_compile.compile(str(py_file), doraise=True)
        except py_compile.PyCompileError as exc:
            return False, f"{py_file.name}: {exc.msg}"
        except Exception as exc:
            return False, f"{py_file.name}: {exc}"
    return True, ""


def _find_port_listener_pids(port: int) -> set[int]:
    """Find listening PIDs for a TCP port with macOS/POSIX AccessDenied fallbacks."""
    pids: set[int] = set()
    used_global = False
    try:
        for conn in psutil.net_connections(kind="inet"):
            if conn.status == psutil.CONN_LISTEN and conn.laddr and conn.laddr.port == port:
                if conn.pid:
                    pids.add(int(conn.pid))
        used_global = True
    except Exception:
        used_global = False

    if not used_global:
        for proc in psutil.process_iter(["pid"]):
            try:
                conns = proc.net_connections(kind="inet")
            except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess, AttributeError):
                continue
            for conn in conns:
                if conn.status == psutil.CONN_LISTEN and conn.laddr and conn.laddr.port == port:
                    pids.add(int(proc.pid))
        if os.name != "nt":
            try:
                res = subprocess.run(
                    ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
                    capture_output=True,
                    text=True,
                    timeout=3.0,
                )
                if res.returncode == 0:
                    for line in res.stdout.splitlines():
                        s = line.strip()
                        if s.isdigit():
                            pids.add(int(s))
            except Exception:
                pass
    return pids


def _default_restart_daemon(daemon_url: str) -> tuple[int | None, int]:
    """Gracefully stop ONLY the 3722 Swarm Daemon and launch a fresh instance."""
    host, port = _parse_daemon_host_port(daemon_url)
    old_pid: int | None = None

    with httpx.Client(trust_env=False, timeout=3.0) as client:
        try:
            hr = client.get(f"{daemon_url}/daemon/health")
            if hr.status_code == 200:
                old_pid = int(hr.json().get("pid") or 0) or None
        except Exception:
            pass

        if old_pid is not None:
            try:
                client.post(f"{daemon_url}/daemon/shutdown")
            except Exception:
                pass

    # Wait up to 5s for graceful exit; force-clean ONLY old_pid / port-3722 listener if stuck
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        alive = False
        if old_pid is not None:
            try:
                p = psutil.Process(old_pid)
                alive = p.is_running() and p.status() != psutil.STATUS_ZOMBIE
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                alive = False
        if not alive:
            break
        time.sleep(0.25)

    # Terminate ONLY the specific old daemon PID (or 3722 listener), never touching 3721/run.py/bridge
    target_pids: set[int] = set()
    if old_pid is not None:
        try:
            p = psutil.Process(old_pid)
            if p.is_running() and p.status() != psutil.STATUS_ZOMBIE:
                target_pids.add(old_pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    my_pid = os.getpid()
    for pid in _find_port_listener_pids(port):
        if pid != my_pid:
            target_pids.add(pid)

    for pid in sorted(target_pids):
        try:
            proc = psutil.Process(pid)
            for ch in proc.children(recursive=True):
                try:
                    ch.terminate()
                except Exception:
                    pass
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except psutil.TimeoutExpired:
                proc.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    # Wait briefly for port release
    for _ in range(16):
        if not _find_port_listener_pids(port):
            break
        time.sleep(0.25)

    # Launch fresh Swarm Daemon (identical flags to run.py:_ensure_daemon_running)
    ensure_data_dirs()
    log_path = DATA_DIR / "daemon.log"
    creationflags = 0
    if os.name == "nt":
        creationflags = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    with log_path.open("a", encoding="utf-8") as lf:
        subprocess.Popen(
            [sys.executable, "-m", "zhongling.daemon", "--host", host, "--port", str(port)],
            cwd=str(BASE_DIR),
            stdin=subprocess.DEVNULL,
            stdout=lf,
            stderr=lf,
            creationflags=creationflags,
            start_new_session=(os.name != "nt"),
            close_fds=(os.name != "nt"),
        )

    # Wait up to 12s for fresh 3722 health
    restarted_pair: tuple[int | None, int] | None = None
    with httpx.Client(trust_env=False, timeout=2.0) as client:
        for _ in range(48):
            time.sleep(0.25)
            try:
                hr = client.get(f"{daemon_url}/daemon/health")
                if hr.status_code == 200:
                    hdata = hr.json()
                    if hdata.get("shutting_down") or str(hdata.get("status") or "").lower() == "shutting_down":
                        continue
                    new_pid = int(hdata.get("pid") or 0)
                    if new_pid and new_pid != old_pid:
                        restarted_pair = (old_pid, new_pid)
                        break
            except Exception:
                continue

    if restarted_pair is None:
        raise RuntimeError(f"新 Swarm Daemon 启动超时（端口 {port}），请检查 {log_path}")

    # Safety net: if public relay bridge is configured & enabled but no bridge process is alive, restore it.
    _ensure_bridge_running_if_enabled()
    return restarted_pair


def _ensure_bridge_running_if_enabled() -> None:
    """If relay.json has enabled=true and no `zhongling.bridge` process is alive, launch one."""
    try:
        from .bridge import load_bridge_config

        bcfg = load_bridge_config()
        if not (bcfg.get("enabled") and bcfg.get("relay_url") and bcfg.get("node_id") and bcfg.get("secret")):
            return
        for proc in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                cmd = proc.info.get("cmdline") or []
                if "zhongling.bridge" in cmd:
                    return
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        creationflags = 0
        if os.name == "nt":
            creationflags = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
        subprocess.Popen(
            [sys.executable, "-m", "zhongling.bridge", "--local-ui", bcfg.get("local_ui_url") or "http://127.0.0.1:3721"],
            cwd=str(BASE_DIR),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            start_new_session=(os.name != "nt"),
            close_fds=(os.name != "nt"),
        )
    except Exception:
        pass


class DaemonDrainManager:
    """Watches 3722 snapshot when armed and restarts 3722 cleanly once all tasks finish."""

    def __init__(
        self,
        daemon_url: str | None = None,
        state_file: Path | None = None,
        poll_interval_sec: float = DEFAULT_POLL_INTERVAL_SEC,
        quiet_window_sec: float = DEFAULT_QUIET_WINDOW_SEC,
        fetch_snapshot_fn: Callable[[], dict[str, Any]] | None = None,
        compile_check_fn: Callable[[], tuple[bool, str]] | None = None,
        restart_fn: Callable[[str], tuple[int | None, int]] | None = None,
        start_thread: bool = True,
    ) -> None:
        ensure_data_dirs()
        self._daemon_url = (daemon_url or os.environ.get("ZHONGLING_DAEMON_URL", DAEMON_URL)).rstrip("/")
        self._state_file = state_file or DRAIN_STATE_FILE
        self._poll_interval_sec = max(0.05, float(poll_interval_sec))
        self._default_quiet_sec = max(0.0, float(quiet_window_sec))
        self._fetch_snapshot_fn = fetch_snapshot_fn or self._default_fetch_snapshot
        self._compile_check_fn = compile_check_fn or _compile_check_backend
        self._restart_fn = restart_fn or _default_restart_daemon

        self._lock = threading.RLock()
        self._stop_evt = threading.Event()
        self._wake_evt = threading.Event()

        self._armed: bool = False
        self._phase: str = "idle"  # idle | waiting | countdown | restarting
        self._quiet_window_sec: float = self._default_quiet_sec
        self._armed_at: str = ""
        self._idle_since_mono: float | None = None
        self._busy_count: int = 0
        self._busy_titles: list[str] = []
        self._queued_count: int = 0
        self._last_completed_at: str = ""
        self._last_result: str = ""
        self._last_error: str = ""

        self._load_disk()
        self._thread: threading.Thread | None = None
        if start_thread:
            self._thread = threading.Thread(target=self._watch_loop, name="zl-drain-watcher", daemon=True)
            self._thread.start()

    def _load_disk(self) -> None:
        if not self._state_file.is_file():
            return
        try:
            raw = json.loads(self._state_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._armed = bool(raw.get("armed", False))
                self._phase = "waiting" if self._armed else "idle"
                self._quiet_window_sec = float(raw.get("quiet_window_sec") or self._default_quiet_sec)
                self._armed_at = str(raw.get("armed_at") or "")
                self._last_completed_at = str(raw.get("last_completed_at") or "")
                self._last_result = str(raw.get("last_result") or "")
                self._last_error = str(raw.get("last_error") or "")
        except Exception:
            pass

    def _save_disk_locked(self) -> None:
        try:
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "armed": self._armed,
                "quiet_window_sec": self._quiet_window_sec,
                "armed_at": self._armed_at,
                "last_completed_at": self._last_completed_at,
                "last_result": self._last_result,
                "last_error": self._last_error,
            }
            tmp = self._state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._state_file)
        except Exception:
            pass

    def _default_fetch_snapshot(self) -> dict[str, Any]:
        with httpx.Client(trust_env=False, timeout=4.0) as client:
            r = client.get(f"{self._daemon_url}/api/snapshot")
            r.raise_for_status()
            return r.json()

    @staticmethod
    def _inspect_busy_and_queued(snap: dict[str, Any]) -> tuple[list[str], int]:
        busy_titles: list[str] = []
        queued_count = 0
        for it in snap.get("items") or []:
            if not isinstance(it, dict):
                continue
            st = str(it.get("state") or "")
            w_st = str(((it.get("worker") or {}).get("status")) or "")
            if st in ("running", "waiting_approval") or w_st in ("running", "waiting_permission"):
                title = str(it.get("title") or it.get("work_id") or "")[:36]
                if title:
                    busy_titles.append(title)
            mem = it.get("memory") or {}
            if (mem.get("user_stage") or "active") != "archived":
                for idea in mem.get("ideas") or []:
                    if isinstance(idea, dict) and idea.get("status") == "ready":
                        queued_count += 1
        return busy_titles, queued_count

    def arm(self, quiet_window_sec: float | None = None) -> dict[str, Any]:
        with self._lock:
            if self._phase == "restarting":
                return self.get_status()
            self._armed = True
            self._phase = "waiting"
            self._quiet_window_sec = max(
                0.0,
                float(quiet_window_sec) if quiet_window_sec is not None else self._default_quiet_sec,
            )
            self._armed_at = _local_now_str()
            self._idle_since_mono = None
            self._last_error = ""
            self._save_disk_locked()
        # Eagerly evaluate once so immediate UI status reflects exact running titles
        try:
            self.poll_once()
        except Exception:
            pass
        self._wake_evt.set()
        return self.get_status()

    def cancel(self) -> dict[str, Any]:
        with self._lock:
            if self._phase == "restarting":
                return self.get_status()
            self._armed = False
            self._phase = "idle"
            self._idle_since_mono = None
            self._busy_count = 0
            self._busy_titles = []
            self._queued_count = 0
            self._save_disk_locked()
        self._wake_evt.set()
        return self.get_status()

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            idle_elapsed = 0.0
            if self._armed and self._phase == "countdown" and self._idle_since_mono is not None:
                idle_elapsed = max(0.0, time.monotonic() - self._idle_since_mono)
            return {
                "armed": self._armed,
                "phase": self._phase,
                "quiet_window_sec": int(round(self._quiet_window_sec)),
                "idle_elapsed_sec": int(min(self._quiet_window_sec, round(idle_elapsed))),
                "busy_count": self._busy_count,
                "busy_titles": list(self._busy_titles[:6]),
                "queued_count": self._queued_count,
                "armed_at": self._armed_at,
                "last_completed_at": self._last_completed_at,
                "last_result": self._last_result,
                "last_error": self._last_error,
            }

    def shutdown(self) -> None:
        self._stop_evt.set()
        self._wake_evt.set()

    def poll_once(self) -> dict[str, Any]:
        """Single state-machine step (exposed directly for deterministic unit testing)."""
        with self._lock:
            if not self._armed or self._phase == "restarting":
                return self.get_status()

        try:
            snap = self._fetch_snapshot_fn()
        except Exception as exc:
            with self._lock:
                # Never trigger restart when 3722 snapshot is temporarily unreachable
                self._idle_since_mono = None
                if self._armed and self._phase != "restarting":
                    self._phase = "waiting"
                self._last_error = f"暂时无法读取 3722 状态：{str(exc)[:100]}"
            return self.get_status()

        busy_titles, queued_count = self._inspect_busy_and_queued(snap)
        now_m = time.monotonic()
        should_restart = False

        with self._lock:
            if not self._armed or self._phase == "restarting":
                return self.get_status()
            self._last_error = ""
            self._busy_count = len(busy_titles)
            self._busy_titles = busy_titles
            self._queued_count = queued_count

            if busy_titles or queued_count > 0:
                self._idle_since_mono = None
                self._phase = "waiting"
            else:
                if self._idle_since_mono is None:
                    self._idle_since_mono = now_m
                elapsed = now_m - self._idle_since_mono
                if elapsed >= self._quiet_window_sec:
                    self._phase = "restarting"
                    should_restart = True
                else:
                    self._phase = "countdown"

        if should_restart:
            self._execute_restart()
        return self.get_status()

    def _execute_restart(self) -> None:
        ok, err = self._compile_check_fn()
        if not ok:
            with self._lock:
                self._armed = False
                self._phase = "idle"
                self._idle_since_mono = None
                self._last_error = f"重启前语法检查未通过，已自动取消：{err[:160]}"
                self._save_disk_locked()
            return

        try:
            old_pid, new_pid = self._restart_fn(self._daemon_url)
            now_s = _local_now_str()
            pid_note = f"PID {old_pid} → {new_pid}" if old_pid else f"PID {new_pid}"
            with self._lock:
                self._armed = False
                self._phase = "idle"
                self._idle_since_mono = None
                self._busy_count = 0
                self._busy_titles = []
                self._queued_count = 0
                self._last_completed_at = now_s
                self._last_result = f"已于 {now_s} 自动重启 3722（{pid_note}）"
                self._last_error = ""
                self._save_disk_locked()
        except Exception as exc:
            with self._lock:
                self._armed = False
                self._phase = "idle"
                self._idle_since_mono = None
                self._last_error = f"自动重启 3722 失败：{str(exc)[:180]}"
                self._save_disk_locked()

    def _watch_loop(self) -> None:
        while not self._stop_evt.is_set():
            with self._lock:
                armed = self._armed
                phase = self._phase
            if armed and phase != "restarting":
                try:
                    self.poll_once()
                except Exception:
                    pass
                wait_sec = 1.0 if phase == "countdown" else self._poll_interval_sec
            else:
                wait_sec = 5.0
            self._wake_evt.wait(timeout=wait_sec)
            self._wake_evt.clear()
