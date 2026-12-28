"""Launch Zhongling (钟灵) with decoupled Swarm Daemon (3722) + hot-reloadable UI Server (3721)."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import threading
import time
from typing import Any
import webbrowser

import httpx
import psutil
import uvicorn

from zhongling.config import (
    BASE_DIR,
    DAEMON_HOST,
    DAEMON_PORT,
    DATA_DIR,
    DEFAULT_HOST,
    DEFAULT_PORT,
    ensure_data_dirs,
)


def _probe_daemon_health(daemon_url: str, timeout: float = 4.0) -> tuple[int | None, dict | None]:
    try:
        with httpx.Client(trust_env=False, timeout=timeout) as c:
            r = c.get(f"{daemon_url}/daemon/health")
            try:
                data = r.json()
            except Exception:
                data = None
            return r.status_code, data if isinstance(data, dict) else None
    except Exception:
        return None, None


def _is_healthy_daemon_payload(status: int | None, data: dict | None) -> bool:
    return bool(
        status == 200
        and isinstance(data, dict)
        and not data.get("shutting_down")
        and str(data.get("status") or "").lower() != "shutting_down"
    )


def _check_daemon(daemon_url: str) -> dict | None:
    status, data = _probe_daemon_health(daemon_url)
    if _is_healthy_daemon_payload(status, data):
        return data
    return None


def _is_pid_running(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        proc = psutil.Process(int(pid))
        return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
    except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
        return False


def _wait_for_daemon_exit(host: str, port: int, old_pid: int | None = None, timeout_sec: float = 10.0) -> bool:
    """Wait until any shutting-down/old daemon on `port` has fully exited and released its listening socket."""
    url = f"http://{host}:{port}"
    deadline = time.monotonic() + max(0.5, float(timeout_sec))
    while time.monotonic() < deadline:
        pid_alive = _is_pid_running(old_pid)
        status, _ = _probe_daemon_health(url)
        listeners = _find_port_listener_pids((port,))
        if not pid_alive and status is None and not listeners:
            return True
        time.sleep(0.2)
    return False


def _ensure_daemon_running(host: str, port: int, *, allow_force_kill: bool = True) -> dict:
    url = f"http://{host}:{port}"
    status, data = _probe_daemon_health(url)
    if _is_healthy_daemon_payload(status, data):
        print(f"  ✓ 复用底层 Swarm Daemon (PID {data.get('pid')}) -> {url}")
        return data

    # Distinguish a genuinely shutting-down daemon (503 / shutting_down) from a live busy daemon!
    is_shutting_down = bool(
        isinstance(data, dict)
        and (data.get("shutting_down") or str(data.get("status") or "").lower() == "shutting_down")
    )
    old_pid = int(data.get("pid") or 0) or None if isinstance(data, dict) else None
    listeners = _find_port_listener_pids((port,))

    # Watchdog self-heal (allow_force_kill=False) MUST NEVER kill a live listening daemon!
    # A transient latency spike while 10+ workers run must NOT wipe out all active tasks.
    if not allow_force_kill and listeners and not is_shutting_down:
        status2, data2 = _probe_daemon_health(url)
        if _is_healthy_daemon_payload(status2, data2):
            return data2
        print(
            f"  ⚠️ [Supervisor] 端口 {port} 仍有存活进程 (PID {sorted(listeners)})，"
            "疑似瞬时繁忙而非崩溃，跳过强杀以保护正在运行的任务。",
            flush=True,
        )
        return {"pid": sorted(listeners)[0], "status": "busy_alive"}

    # If an old daemon is mid-shutdown (503 / shutting_down) or still releasing the port,
    # wait for it to fully exit before spawning a new daemon so we don't hit EADDRINUSE.
    if status is not None or listeners:
        print(f"  ⏳ 检测到旧 Swarm Daemon 正在退出（端口 {port}），等待释放后拉起新进程...", flush=True)
        if not _wait_for_daemon_exit(host, port, old_pid=old_pid, timeout_sec=10.0):
            # Final safety guard: re-probe BEFORE ever force-killing!
            # If the daemon recovered and answers 200 OK (not shutting_down), reuse it instead of killing it!
            re_status, re_data = _probe_daemon_health(url)
            if _is_healthy_daemon_payload(re_status, re_data):
                print(
                    f"  ✓ 底层 Swarm Daemon 已恢复响应 (PID {re_data.get('pid')})，取消清理并直接复用。",
                    flush=True,
                )
                return re_data
            if not allow_force_kill:
                print(
                    f"  ⚠️ [Supervisor] 端口 {port} 仍被占用且禁止强杀，跳过重启以免误杀运行中任务。",
                    flush=True,
                )
                return {"pid": old_pid or 0, "status": "busy_alive"}
            print(f"  ⚠️ 旧 Swarm Daemon 超时未退出，清理端口 {port} 残留监听...", flush=True)
            _kill_port_listeners((port,))
            _wait_for_daemon_exit(host, port, old_pid=old_pid, timeout_sec=3.0)

    ensure_data_dirs()
    log_path = DATA_DIR / "daemon.log"
    print(f"  🐝 正在后台拉起独立 Swarm Daemon -> {url} ...")

    creationflags = 0
    if os.name == "nt":
        # Note: Do NOT combine DETACHED_PROCESS with CREATE_NO_WINDOW!
        # DETACHED_PROCESS strips the console completely, causing Windows to pop up a visible black
        # console window for every grandchild `agy.exe` session spawned by `agy acp --process-per-session`.
        # CREATE_NO_WINDOW allocates a hidden console that all descendant agy workers inherit invisibly.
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

    for _ in range(40):
        time.sleep(0.25)
        info = _check_daemon(url)
        if info:
            print(f"  ✓ Swarm Daemon 已就绪 (PID {info.get('pid')}) -> {url}")
            return info

    raise RuntimeError(f"Swarm Daemon 启动超时，请检查日志：{log_path}")


def _stop_daemon(host: str, port: int) -> None:
    url = f"http://{host}:{port}"
    info = _check_daemon(url)
    if not info:
        print("  ℹ️ 底层 Swarm Daemon 当前未运行。")
        return
    try:
        with httpx.Client(trust_env=False, timeout=3.0) as c:
            c.post(f"{url}/daemon/shutdown")
        print(f"  ✓ 已通知 Swarm Daemon (PID {info.get('pid')}) 优雅关闭。")
    except Exception as exc:
        print(f"  ✗ 关闭 Swarm Daemon 失败：{exc}")


def _find_port_listener_pids(ports: tuple[int, ...]) -> set[int]:
    """Find listening PIDs for given TCP ports with macOS/POSIX AccessDenied fallbacks."""
    port_set = set(ports)
    pids: set[int] = set()
    used_global = False
    try:
        for conn in psutil.net_connections(kind="inet"):
            if conn.status == psutil.CONN_LISTEN and conn.laddr and conn.laddr.port in port_set:
                if conn.pid:
                    pids.add(int(conn.pid))
        used_global = True
    except Exception:
        used_global = False

    if not used_global:
        # Fallback 1: per-process net_connections (works for current user's processes on macOS)
        for proc in psutil.process_iter(["pid"]):
            try:
                conns = proc.net_connections(kind="inet")
            except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess, AttributeError):
                continue
            for conn in conns:
                if conn.status == psutil.CONN_LISTEN and conn.laddr and conn.laddr.port in port_set:
                    pids.add(int(proc.pid))
        # Fallback 2: lsof on macOS / Linux
        if os.name != "nt":
            for port in sorted(port_set):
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
                    continue
    return pids


def _kill_port_listeners(ports: tuple[int, ...]) -> None:
    my_pid = os.getpid()
    my_ppid = os.getppid()
    pids = {pid for pid in _find_port_listener_pids(ports) if pid not in (my_pid, my_ppid)}

    # If a listener is a uvicorn --reload worker, also include its parent reloader so it doesn't respawn!
    for pid in list(pids):
        try:
            parent = psutil.Process(pid).parent()
            if parent and parent.pid not in (my_pid, my_ppid):
                pcmd = " ".join(parent.cmdline()).lower()
                if "run.py" in pcmd or "uvicorn" in pcmd or "zhongling" in pcmd:
                    pids.add(parent.pid)
        except Exception:
            pass

    for pid in sorted(pids):
        try:
            proc = psutil.Process(pid)
            print(f"  - 清理占用端口进程 PID {pid} ({proc.name()})")
            # Also clean up child reloader / worker processes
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


_BRIDGE_EXIT_ALREADY_RUNNING = 78


def _find_external_bridge_pids(node_id: str = "", exclude_pids: set[int] | None = None) -> list[int]:
    """Find live external `zhongling.bridge` processes (matching node_id if specified on cmdline)."""
    skip = {os.getpid(), os.getppid()}
    if exclude_pids:
        skip.update(exclude_pids)
    target_nid = str(node_id or "").strip()
    found: list[int] = []
    for proc in psutil.process_iter(["pid", "cmdline"]):
        try:
            pid = int(proc.info["pid"])
            if pid in skip:
                continue
            raw_cmd = proc.info.get("cmdline") or []
            if not any("zhongling.bridge" in str(arg).lower() for arg in raw_cmd):
                continue
            if target_nid:
                explicit_nid = ""
                for idx, arg in enumerate(raw_cmd):
                    if arg == "--node-id" and idx + 1 < len(raw_cmd):
                        explicit_nid = str(raw_cmd[idx + 1]).strip()
                        break
                    if str(arg).startswith("--node-id="):
                        explicit_nid = str(arg).split("=", 1)[1].strip()
                        break
                if explicit_nid and explicit_nid != target_nid:
                    continue
            found.append(pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
            continue
    return sorted(found)


def _kill_existing_bridges() -> None:
    """Clean up any leftover `zhongling.bridge` processes (they don't listen on ports)."""
    my_pid = os.getpid()
    my_ppid = os.getppid()
    for proc in psutil.process_iter(["pid", "cmdline"]):
        try:
            pid = proc.info["pid"]
            if pid in (my_pid, my_ppid):
                continue
            cmd = " ".join(proc.info.get("cmdline") or []).lower()
            if "zhongling.bridge" in cmd:
                print(f"  - 清理残留反向隧道进程 PID {pid}")
                proc.terminate()
                try:
                    proc.wait(timeout=2.5)
                except psutil.TimeoutExpired:
                    proc.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue


def _restart_all(ui_port: int, daemon_host: str, daemon_port: int) -> None:
    print("\n  [1/3] 正在优雅关闭底层 Swarm Daemon...")
    _stop_daemon(daemon_host, daemon_port)
    time.sleep(1.2)
    print(f"  [2/3] 正在清理残留端口 ({ui_port} / {daemon_port}) 与旧隧道...")
    _kill_port_listeners((ui_port, daemon_port))
    _kill_existing_bridges()
    # Wait up to 4s for ports to release
    for _ in range(16):
        if not _find_port_listener_pids((ui_port, daemon_port)):
            break
        time.sleep(0.25)
    print("  [3/3] 正在拉起新版钟灵服务...\n")


class _BridgeSupervisor:
    """Keeps `zhongling.bridge` alive continuously while `run.py` is running.

    Even if the bridge process exits unexpectedly (crash, OOM, transient startup race)
    while `ui_server` remains healthy, this background watchdog respawns it within
    seconds with exponential backoff, and reaps the child cleanly on shutdown/OTA.
    """

    def __init__(
        self,
        local_ui_url: str,
        *,
        daemon_host: str = "",
        daemon_port: int = 0,
        poll_interval_sec: float = 5.0,
        min_backoff_sec: float = 2.0,
        daemon_miss_threshold: int = 6,
        spawn_fn: Any = None,
        config_loader: Any = None,
        daemon_probe_fn: Any = None,
        daemon_revive_fn: Any = None,
        external_bridge_finder: Any = None,
    ) -> None:
        self._local_ui_url = local_ui_url
        self._daemon_host = daemon_host
        self._daemon_port = int(daemon_port or 0)
        self._poll_interval = max(0.05, float(poll_interval_sec))
        self._min_backoff = max(0.05, float(min_backoff_sec))
        self._daemon_miss_threshold = max(1, int(daemon_miss_threshold))
        self._spawn_fn = spawn_fn or self._default_spawn
        self._config_loader = config_loader or self._default_load_cfg
        self._daemon_probe_fn = daemon_probe_fn or _probe_daemon_health
        self._daemon_revive_fn = daemon_revive_fn or (
            lambda h, p: _ensure_daemon_running(h, p, allow_force_kill=False)
        )
        if external_bridge_finder is not None:
            self._external_bridge_finder = external_bridge_finder
        elif spawn_fn is not None:
            # Avoid scanning real host bridge processes in unit tests that inject a custom spawn_fn
            self._external_bridge_finder = lambda _nid="", _excl=None: []
        else:
            self._external_bridge_finder = _find_external_bridge_pids
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._proc: Any = None
        self._external_pid: int | None = None
        self._already_running_logged: bool = False
        self._started_at: float = 0.0
        self._backoff_sec: float = self._min_backoff
        self._next_retry_at: float = 0.0
        self._daemon_misses: int = 0
        self._pause_daemon_watch: bool = False
        self._thread: threading.Thread | None = None

    def set_daemon_watch_paused(self, paused: bool) -> None:
        with self._lock:
            self._pause_daemon_watch = bool(paused)
            if paused:
                self._daemon_misses = 0

    def check_daemon_once(self) -> bool:
        """Self-heal 3722 Daemon if it stays completely unreachable for N consecutive polls."""
        if not (self._daemon_host and self._daemon_port):
            return True
        with self._lock:
            if self._stop.is_set() or self._pause_daemon_watch:
                return True
        url = f"http://{self._daemon_host}:{self._daemon_port}"
        status, _ = self._daemon_probe_fn(url)
        if status is not None:
            with self._lock:
                self._daemon_misses = 0
            return True
        with self._lock:
            if self._stop.is_set() or self._pause_daemon_watch:
                return True
            self._daemon_misses += 1
            misses = self._daemon_misses
        if misses < self._daemon_miss_threshold:
            return False
        print(
            f"  ⚠️ [Supervisor] 检测到 Swarm Daemon ({url}) 连续 {misses} 次失联，正在自动拉起自愈…",
            flush=True,
        )
        try:
            self._daemon_revive_fn(self._daemon_host, self._daemon_port)
            with self._lock:
                self._daemon_misses = 0
            return True
        except Exception as exc:
            print(f"  ⚠️ [Supervisor] 自动拉起 Swarm Daemon 失败：{exc}", flush=True)
            return False

    @staticmethod
    def _default_load_cfg() -> dict:
        from zhongling.bridge import load_bridge_config

        return load_bridge_config()

    def _default_spawn(self, _bcfg: dict) -> subprocess.Popen:
        return subprocess.Popen(
            [sys.executable, "-m", "zhongling.bridge", "--local-ui", self._local_ui_url],
            cwd=str(BASE_DIR),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )

    def _is_enabled(self, bcfg: dict | None) -> bool:
        return bool(
            isinstance(bcfg, dict)
            and bcfg.get("enabled")
            and bcfg.get("relay_url")
            and bcfg.get("node_id")
            and bcfg.get("secret")
        )

    def _find_external_bridges(self, node_id: str = "", exclude_pids: set[int] | None = None) -> list[int]:
        try:
            res = self._external_bridge_finder(node_id, exclude_pids)
            return [int(p) for p in (res or []) if p]
        except Exception:
            return []

    def ensure_once(self, *, force: bool = False) -> bool:
        now = time.monotonic()
        with self._lock:
            if self._stop.is_set():
                return False
            if self._proc is not None:
                rc = self._proc.poll()
                if rc is None:
                    self._already_running_logged = False
                    if (now - self._started_at) >= 30.0:
                        self._backoff_sec = self._min_backoff
                    return True
                # Previous bridge process exited
                uptime = now - self._started_at
                old_pid = getattr(self._proc, "pid", None)
                self._proc = None

                # Check whether the exit was simply the single-instance mutex yielding to an existing bridge
                try:
                    cur_cfg = self._config_loader()
                except Exception:
                    cur_cfg = {}
                cur_nid = str((cur_cfg or {}).get("node_id") or "")
                ext_pids = self._find_external_bridges(cur_nid, {int(old_pid)} if old_pid else None)
                if rc == _BRIDGE_EXIT_ALREADY_RUNNING or (rc == 0 and ext_pids):
                    self._backoff_sec = self._min_backoff
                    if ext_pids:
                        self._external_pid = ext_pids[0]
                        self._next_retry_at = 0.0
                        self._already_running_logged = False
                        print(
                            f"  🌐 检测到已有公网中转桥接在运行 (PID {ext_pids[0]}, node_id={cur_nid or 'default'})，复用现有连接并持续监护",
                            flush=True,
                        )
                    else:
                        self._next_retry_at = now + 30.0
                        if not self._already_running_logged:
                            self._already_running_logged = True
                            print(
                                f"  🌐 检测到公网中转桥接已在后台运行中 (node_id={cur_nid or 'default'})，静默待命（原进程退出后将自动接管）",
                                flush=True,
                            )
                    return True

                self._already_running_logged = False
                if uptime >= 30.0:
                    self._backoff_sec = self._min_backoff
                else:
                    self._backoff_sec = min(30.0, max(self._min_backoff, self._backoff_sec * 2.0))
                if not force:
                    self._next_retry_at = now + self._backoff_sec
                    print(
                        f"  ⚠️ [Supervisor] 公网中转桥接已退出 (rc={rc}, uptime={uptime:.1f}s)，"
                        f"{self._backoff_sec:.0f}s 后自动拉起…",
                        flush=True,
                    )
                    return False

            try:
                bcfg = self._config_loader()
            except Exception as exc:
                self._next_retry_at = now + 10.0
                print(f"  ⚠️ 公网中转桥接配置读取跳过：{exc}", flush=True)
                return False

            if not self._is_enabled(bcfg):
                self._external_pid = None
                self._already_running_logged = False
                return False

            ext_pids = self._find_external_bridges(str(bcfg.get("node_id") or ""), None)
            if ext_pids:
                if self._external_pid not in ext_pids:
                    self._external_pid = ext_pids[0]
                    self._backoff_sec = self._min_backoff
                    self._next_retry_at = 0.0
                    self._already_running_logged = False
                    print(
                        f"  🌐 检测到已有公网中转桥接在运行 (PID {ext_pids[0]}, node_id={bcfg['node_id']})，复用现有连接并持续监护",
                        flush=True,
                    )
                return True

            if self._external_pid is not None:
                old_ext = self._external_pid
                self._external_pid = None
                self._backoff_sec = self._min_backoff
                self._next_retry_at = 0.0
                self._already_running_logged = False
                print(
                    f"  ⚠️ [Supervisor] 原外部公网中转桥接 (PID {old_ext}) 已退出，正在自动接管拉起…",
                    flush=True,
                )

            if not force and now < self._next_retry_at:
                return False

            try:
                self._proc = self._spawn_fn(bcfg)
                self._started_at = now
                self._next_retry_at = 0.0
                print(
                    f"  🌐 已拉起公网中转桥接 (node_id={bcfg['node_id']}) -> {bcfg['relay_url']}",
                    flush=True,
                )
                return True
            except Exception as exc:
                self._next_retry_at = now + self._backoff_sec
                self._backoff_sec = min(30.0, self._backoff_sec * 2.0)
                print(f"  ⚠️ 公网中转桥接启动失败：{exc}", flush=True)
                return False

    def start(self) -> None:
        self.ensure_once(force=True)
        if self._thread is not None and self._thread.is_alive():
            return

        def _loop() -> None:
            while not self._stop.wait(self._poll_interval):
                try:
                    self.ensure_once(force=False)
                except Exception:
                    pass
                try:
                    self.check_daemon_once()
                except Exception:
                    pass

        self._thread = threading.Thread(target=_loop, name="zl-bridge-watchdog", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except Exception:
                    pass


def main() -> None:
    parser = argparse.ArgumentParser(description="钟灵 (Zhongling) — 解耦式 Swarm Daemon + 热更 Web UI")
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"UI bind host (default: {DEFAULT_HOST})")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"UI bind port (default: {DEFAULT_PORT})")
    parser.add_argument("--daemon-host", default=DAEMON_HOST, help=f"Daemon host (default: {DAEMON_HOST})")
    parser.add_argument("--daemon-port", type=int, default=DAEMON_PORT, help=f"Daemon port (default: {DAEMON_PORT})")
    parser.add_argument("--no-browser", action="store_true", help="Do not automatically open browser")
    parser.add_argument("--no-reload", action="store_true", help="Disable auto-reload (now the default)")
    parser.add_argument("--watch-reload", action="store_true", help="Opt-in: enable aggressive uvicorn file-watch auto-reload")
    parser.add_argument("--stop-daemon", action="store_true", help="Stop the background Swarm Daemon and exit")
    parser.add_argument("--restart", action="store_true", help="Cleanly stop Daemon + UI and start fresh")
    args = parser.parse_args()

    if args.stop_daemon:
        _stop_daemon(args.daemon_host, args.daemon_port)
        return

    if args.restart:
        _restart_all(args.port, args.daemon_host, args.daemon_port)

    daemon_url = f"http://{args.daemon_host}:{args.daemon_port}"
    os.environ["ZHONGLING_DAEMON_URL"] = daemon_url

    _ensure_daemon_running(args.daemon_host, args.daemon_port)

    ui_url = f"http://{args.host}:{args.port}"
    # Launch & continuously supervise outbound Relay Bridge + 3722 Daemon self-heal
    bridge_sup = _BridgeSupervisor(
        ui_url,
        daemon_host=args.daemon_host,
        daemon_port=args.daemon_port,
        poll_interval_sec=5.0,
    )
    bridge_sup.start()

    print(f"\n  🔔 Swarmunity Web UI 已启动 -> {ui_url}")
    print("  🔄 手动重载模式：编辑文件不会自动重启，点页面顶部「🔄 重新加载」按钮即可安全重启 UI（先做语法校验）")
    print("  🛡️  Ctrl+C 仅退出 UI 服务，底层 Swarm Daemon 及运行中的 agy 不会中断（彻底停机用 python run.py --stop-daemon）\n")

    if not args.no_browser:
        def _open() -> None:
            time.sleep(1.0)
            webbrowser.open(ui_url)

        threading.Thread(target=_open, daemon=True).start()

    if args.watch_reload and not args.no_reload:
        try:
            uvicorn.run(
                "zhongling.ui_server:app",
                host=args.host,
                port=args.port,
                reload=True,
                reload_dirs=[str(BASE_DIR / "zhongling")],
                reload_includes=["ui_server.py", "agentic.py"],
                reload_excludes=["daemon.py", "swarm.py", "store.py", "scanner.py"],
                timeout_graceful_shutdown=1,
                log_level="info",
            )
        finally:
            bridge_sup.stop()
        return

    # Calm supervisor loop: NEVER auto-restarts on file save; only restarts when /api/ui/reload passes syntax check (exit 75)
    # Exit code 76 = OTA full restart (daemon already shut down by updater; respawn fresh process tree)
    ui_reload_code = 75
    ota_full_restart_code = 76
    child_env = os.environ.copy()
    child_env["ZHONGLING_UI_SUPERVISED"] = "1"
    cmd = [sys.executable, "-m", "zhongling.ui_server", "--host", args.host, "--port", str(args.port)]
    should_reexec = False
    try:
        while True:
            proc = subprocess.Popen(cmd, cwd=str(BASE_DIR), env=child_env)
            try:
                rc = proc.wait()
            except KeyboardInterrupt:
                try:
                    proc.terminate()
                    proc.wait(timeout=3.0)
                except Exception:
                    proc.kill()
                break
            if rc == ui_reload_code:
                print("\n  🔄 正在安全重启 Web UI 服务（底层 Swarm Daemon 保持在线）...\n")
                bridge_sup.ensure_once(force=True)
                time.sleep(0.25)
                continue
            if rc == ota_full_restart_code:
                bridge_sup.set_daemon_watch_paused(True)
                print("\n  🚀 OTA 更新完成，正在等待旧 Swarm Daemon 完全退出后拉起新版服务...\n", flush=True)
                if not _wait_for_daemon_exit(args.daemon_host, args.daemon_port, timeout_sec=10.0):
                    print(f"  ⚠️ 旧 Swarm Daemon 超过 10s 未退出，清理端口 {args.daemon_port} 后重启...", flush=True)
                    _kill_port_listeners((args.daemon_port,))
                    _wait_for_daemon_exit(args.daemon_host, args.daemon_port, timeout_sec=3.0)
                _kill_existing_bridges()
                should_reexec = not bool(os.environ.get("INVOCATION_ID"))
                break
            break
    finally:
        bridge_sup.stop()

    if should_reexec:
        time.sleep(0.6)
        os.execv(sys.executable, [sys.executable, *sys.argv])


if __name__ == "__main__":
    main()
