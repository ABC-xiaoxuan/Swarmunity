"""Launch Zhongling (钟灵) with decoupled Swarm Daemon (3722) + hot-reloadable UI Server (3721)."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import threading
import time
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


def _probe_daemon_health(daemon_url: str) -> tuple[int | None, dict | None]:
    try:
        with httpx.Client(trust_env=False, timeout=1.2) as c:
            r = c.get(f"{daemon_url}/daemon/health")
            try:
                data = r.json()
            except Exception:
                data = None
            return r.status_code, data if isinstance(data, dict) else None
    except Exception:
        return None, None


def _check_daemon(daemon_url: str) -> dict | None:
    status, data = _probe_daemon_health(daemon_url)
    if status == 200 and isinstance(data, dict):
        if data.get("shutting_down") or str(data.get("status") or "").lower() == "shutting_down":
            return None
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


def _ensure_daemon_running(host: str, port: int) -> dict:
    url = f"http://{host}:{port}"
    status, data = _probe_daemon_health(url)
    if status == 200 and isinstance(data, dict) and not data.get("shutting_down") and str(data.get("status") or "").lower() != "shutting_down":
        print(f"  ✓ 复用底层 Swarm Daemon (PID {data.get('pid')}) -> {url}")
        return data

    # If an old daemon is mid-shutdown (503 / shutting_down) or still releasing the port,
    # wait for it to fully exit before spawning a new daemon so we don't hit EADDRINUSE.
    old_pid = int(data.get("pid") or 0) or None if isinstance(data, dict) else None
    if status is not None or _find_port_listener_pids((port,)):
        print(f"  ⏳ 检测到旧 Swarm Daemon 正在退出（端口 {port}），等待释放后拉起新进程...", flush=True)
        if not _wait_for_daemon_exit(host, port, old_pid=old_pid, timeout_sec=10.0):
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

    # Optionally launch outbound Relay Bridge if relay.json exists and enabled=true
    bridge_proc: subprocess.Popen | None = None
    try:
        from zhongling.bridge import load_bridge_config

        bcfg = load_bridge_config()
        if bcfg.get("enabled") and bcfg.get("relay_url") and bcfg.get("node_id") and bcfg.get("secret"):
            bridge_cmd = [
                sys.executable,
                "-m",
                "zhongling.bridge",
                "--local-ui",
                f"http://{args.host}:{args.port}",
            ]
            bridge_proc = subprocess.Popen(
                bridge_cmd,
                cwd=str(BASE_DIR),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
            print(f"  🌐 已自动拉起公网中转桥接 (node_id={bcfg['node_id']}) -> {bcfg['relay_url']}")
    except Exception as exc:
        print(f"  ⚠️ 公网中转桥接启动跳过：{exc}")

    ui_url = f"http://{args.host}:{args.port}"
    print(f"\n  🔔 Swarmunity Web UI 已启动 -> {ui_url}")
    print("  🔄 手动重载模式：编辑文件不会自动重启，点页面顶部「🔄 重新加载」按钮即可安全重启 UI（先做语法校验）")
    print("  🛡️  Ctrl+C 仅退出 UI 服务，底层 Swarm Daemon 及运行中的 agy 不会中断（彻底停机用 python run.py --stop-daemon）\n")

    if not args.no_browser:
        def _open() -> None:
            time.sleep(1.0)
            webbrowser.open(ui_url)

        threading.Thread(target=_open, daemon=True).start()

    if args.watch_reload and not args.no_reload:
        uvicorn.run(
            "zhongling.ui_server:app",
            host=args.host,
            port=args.port,
            reload=True,
            reload_dirs=[str(BASE_DIR / "zhongling")] ,
            reload_includes=["ui_server.py", "agentic.py"],
            reload_excludes=["daemon.py", "swarm.py", "store.py", "scanner.py"],
            timeout_graceful_shutdown=1,
            log_level="info",
        )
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
                # Self-heal bridge if it exited unexpectedly
                if bridge_proc is not None and bridge_proc.poll() is not None:
                    try:
                        from zhongling.bridge import load_bridge_config

                        bcfg = load_bridge_config()
                        if bcfg.get("enabled") and bcfg.get("relay_url") and bcfg.get("node_id") and bcfg.get("secret"):
                            bridge_proc = subprocess.Popen(
                                [sys.executable, "-m", "zhongling.bridge", "--local-ui", f"http://{args.host}:{args.port}"],
                                cwd=str(BASE_DIR),
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                            )
                            print(f"  🌐 已重新拉起公网中转桥接 (node_id={bcfg['node_id']})")
                    except Exception:
                        pass
                time.sleep(0.25)
                continue
            if rc == ota_full_restart_code:
                print("\n  🚀 OTA 更新完成，正在等待旧 Swarm Daemon 完全退出后拉起新版服务...\n", flush=True)
                if not _wait_for_daemon_exit(args.daemon_host, args.daemon_port, timeout_sec=10.0):
                    print(f"  ⚠️ 旧 Swarm Daemon 超过 10s 未退出，清理端口 {args.daemon_port} 后重启...", flush=True)
                    _kill_port_listeners((args.daemon_port,))
                    _wait_for_daemon_exit(args.daemon_host, args.daemon_port, timeout_sec=3.0)
                should_reexec = not bool(os.environ.get("INVOCATION_ID"))
                break
            break
    finally:
        if bridge_proc is not None and bridge_proc.poll() is None:
            try:
                bridge_proc.terminate()
                bridge_proc.wait(timeout=2.0)
            except Exception:
                bridge_proc.kill()

    if should_reexec:
        time.sleep(0.6)
        os.execv(sys.executable, [sys.executable, *sys.argv])


if __name__ == "__main__":
    main()
