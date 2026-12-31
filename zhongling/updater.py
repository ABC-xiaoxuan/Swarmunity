"""OTA Self-Updater for Zhongling (钟灵) Nodes.

Allows any remote Swarmunity node (e.g. `remote-node`) to check, verify, download,
and safely apply release bundles published to the public Relay Server
(`/relay/release/latest` & `/relay/release/download`):

Safety guarantees:
1. Authenticated via the node's existing `relay.json` (`node_id` + `tunnel_secret`).
2. Strict SHA-256 verification before extraction.
3. Strict allowlist extraction — ONLY updates `zhongling/`, `web/`, `run.py`,
   `requirements.txt`, and `release_info.json`. NEVER touches `data/`,
   `relay.json`, `.venv/`, user personas, portraits, or session history.
4. Pre-flight `py_compile` check on extracted Python files before swapping.
5. Rolling backup in `data/update_backup/` (keeps last 3 versions).
6. Auto-update defaults to OFF (safe for local dev machines); when
   enabled (`"auto_update": true` in `relay.json`), it ONLY triggers while
   zero sessions and zero assistant turns are running.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import httpx

from . import __version__
from .bridge import load_bridge_config
from .config import BASE_DIR, DATA_DIR, ensure_data_dirs
from .ota_signing import verify_ota_signature

RELEASE_INFO_FILE = BASE_DIR / "release_info.json"
OTA_FULL_RESTART_CODE = 76
UI_RELOAD_EXIT_CODE = 75

ALLOWED_TOP_LEVEL = {"zhongling", "web", "run.py", "requirements.txt", "release_info.json"}
FORBIDDEN_PARTS = {"data", ".venv", ".git", "__pycache__", "node_modules"}

# Transitive files loaded by 3722 Swarm Daemon (`zhongling/daemon.py`) or process supervisor.
# Changes to any of these set `daemon_changed=True` so the UI prompts the user to restart 3722
# when convenient — OTA NEVER kills or restarts the 3722 Daemon automatically.
DAEMON_CODE_FILES: set[str] = {
    "zhongling/__init__.py",
    "zhongling/a2a_proto.py",
    "zhongling/chatgroup_common.py",
    "zhongling/chatgroup_media.py",
    "zhongling/codex_backend.py",
    "zhongling/collab.py",
    "zhongling/config.py",
    "zhongling/daemon.py",
    "zhongling/engine_base.py",
    "zhongling/group_assistant.py",
    "zhongling/group_turns.py",
    "zhongling/lang.py",
    "zhongling/media_viewer.py",
    "zhongling/models.py",
    "zhongling/ssh_hosts.py",
    "zhongling/store.py",
    "zhongling/swarm.py",
    "zhongling/uploads.py",
    "run.py",
    "requirements.txt",
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def read_local_release_info(base_dir: Path | None = None) -> dict[str, Any]:
    root = base_dir or BASE_DIR
    f = root / "release_info.json"
    if f.is_file():
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {
                    "version": str(data.get("version") or __version__),
                    "bundle_sha256": str(data.get("bundle_sha256") or data.get("sha256") or ""),
                    "published_at": str(data.get("published_at") or ""),
                    "notes": str(data.get("notes") or ""),
                    "installed_at": str(data.get("installed_at") or ""),
                    "daemon_changed_at": str(data.get("daemon_changed_at") or ""),
                }
        except Exception:
            pass
    return {
        "version": __version__,
        "bundle_sha256": "",
        "published_at": "",
        "notes": "",
        "installed_at": "",
        "daemon_changed_at": "",
    }


def _read_relay_raw_config(config_path: Path | None = None) -> dict[str, Any]:
    cfg_file = config_path or Path(os.environ.get("ZHONGLING_RELAY_CONFIG", str(BASE_DIR / "relay.json")))
    if cfg_file.is_file():
        try:
            raw = json.loads(cfg_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
        except Exception:
            pass
    return {}


def _is_safe_archive_member(name: str) -> bool:
    clean = name.replace("\\", "/").lstrip("./")
    if not clean or clean.startswith("/") or clean.endswith("/"):
        return False
    parts = [p for p in clean.split("/") if p]
    if not parts:
        return False
    if any(p in ("..", ".") for p in parts):
        return False
    if parts[0] not in ALLOWED_TOP_LEVEL:
        return False
    if any(p in FORBIDDEN_PARTS for p in parts):
        return False
    if clean.endswith(".pyc") or clean.endswith(".pyo"):
        return False
    if parts[0] in ("run.py", "requirements.txt", "release_info.json") and len(parts) != 1:
        return False
    return True


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _dir_py_fingerprint(root: Path) -> dict[str, str]:
    fp: dict[str, str] = {}
    for rel in ("run.py", "requirements.txt"):
        p = root / rel
        if p.is_file():
            fp[rel] = _sha256_bytes(p.read_bytes().replace(b"\r\n", b"\n"))
    zdir = root / "zhongling"
    if zdir.is_dir():
        for p in sorted(zdir.rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            rel = p.relative_to(root).as_posix()
            fp[rel] = _sha256_bytes(p.read_bytes().replace(b"\r\n", b"\n"))
    return fp


def _prune_old_backups(backup_root: Path, keep: int = 3) -> None:
    if not backup_root.is_dir():
        return
    entries = sorted([p for p in backup_root.iterdir() if p.is_dir()], key=lambda p: p.name, reverse=True)
    for old in entries[keep:]:
        try:
            shutil.rmtree(old, ignore_errors=True)
        except Exception:
            pass


def extract_and_validate_bundle(
    tar_bytes: bytes,
    expected_sha256: str,
    staging_dir: Path,
) -> Path:
    """Verify SHA-256, safely extract allowlisted files, and py_compile all Python files."""
    actual_sha = _sha256_bytes(tar_bytes)
    if expected_sha256 and actual_sha.lower() != expected_sha256.strip().lower():
        raise ValueError(f"代码包 SHA-256 校验失败（期望 {expected_sha256[:12]}，实际 {actual_sha[:12]}）")

    if staging_dir.exists():
        shutil.rmtree(staging_dir, ignore_errors=True)
    staging_dir.mkdir(parents=True, exist_ok=True)

    extracted_count = 0
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
        for member in tf.getmembers():
            if member.isdir():
                continue
            if member.issym() or member.islnk():
                raise ValueError(f"安全拦截：代码包包含符号链接 {member.name}")
            if not member.isfile():
                continue
            clean = member.name.replace("\\", "/").lstrip("./")
            if not _is_safe_archive_member(clean):
                raise ValueError(f"安全拦截：代码包包含白名单之外的路径 {member.name}")
            dest = (staging_dir / clean).resolve()
            if not dest.is_relative_to(staging_dir.resolve()):
                raise ValueError(f"安全拦截：非法路径遍历 {member.name}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            fobj = tf.extractfile(member)
            if fobj is None:
                continue
            dest.write_bytes(fobj.read())
            extracted_count += 1

    if extracted_count == 0:
        raise ValueError("代码包为空")
    if not (staging_dir / "zhongling" / "ui_server.py").is_file() or not (staging_dir / "web" / "index.html").is_file():
        raise ValueError("代码包不完整：缺少 zhongling/ui_server.py 或 web/index.html")

    py_files = [str(p) for p in sorted((staging_dir / "zhongling").rglob("*.py"))]
    if (staging_dir / "run.py").is_file():
        py_files.append(str(staging_dir / "run.py"))

    proc = subprocess.run(
        [sys.executable, "-m", "py_compile", *py_files],
        capture_output=True,
        text=True,
        timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()[:500]
        raise RuntimeError(f"新代码包语法预检失败：{err}")

    return staging_dir


def swap_extracted_bundle(
    staging_dir: Path,
    target_dir: Path,
    backup_root: Path,
    manifest: dict[str, Any],
    bundle_sha256: str,
    install_requirements: bool = True,
) -> dict[str, Any]:
    """Backup current code and swap in validated files from staging_dir.

    Returns {backend_changed, ui_changed, daemon_changed, requirements_changed, backup_dir, new_version}.
    """
    before_fp = _dir_py_fingerprint(target_dir)
    after_fp = _dir_py_fingerprint(staging_dir)
    changed_py_files = {
        rel
        for rel in (set(before_fp.keys()) | set(after_fp.keys()))
        if before_fp.get(rel) != after_fp.get(rel)
    }
    backend_changed = bool(changed_py_files)
    req_changed = before_fp.get("requirements.txt") != after_fp.get("requirements.txt")
    daemon_changed = any(rel in DAEMON_CODE_FILES for rel in changed_py_files)
    # Any Python/requirements change warrants safe 3721 UI hot-reload so shared modules stay consistent
    ui_changed = backend_changed or req_changed
    prev_release = read_local_release_info(target_dir)

    # Install new Python requirements before swapping live code
    if install_requirements and req_changed and (staging_dir / "requirements.txt").is_file():
        proc = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--quiet", "-r", str(staging_dir / "requirements.txt")],
            capture_output=True,
            text=True,
            timeout=180,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()[-400:]
            raise RuntimeError(f"安装新依赖失败：{err}")

    # Backup current code (never touches data/ or relay.json)
    backup_root.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    bdir = backup_root / f"backup-{ts}"
    bdir.mkdir(parents=True, exist_ok=True)
    for item in ("zhongling", "web", "run.py", "requirements.txt", "release_info.json"):
        src = target_dir / item
        dst = bdir / item
        if src.is_dir():
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"), dirs_exist_ok=True)
        elif src.is_file():
            shutil.copy2(src, dst)
    _prune_old_backups(backup_root, keep=3)

    # Swap `web/dist` cleanly (avoid leaving stale hashed bundles), then copy other web files
    new_web = staging_dir / "web"
    dst_web = target_dir / "web"
    if new_web.is_dir():
        dst_web.mkdir(parents=True, exist_ok=True)
        if (new_web / "dist").is_dir():
            if (dst_web / "dist").exists():
                shutil.rmtree(dst_web / "dist", ignore_errors=True)
            shutil.copytree(new_web / "dist", dst_web / "dist")
        for p in new_web.rglob("*"):
            if p.is_dir():
                continue
            rel = p.relative_to(new_web)
            if rel.parts and rel.parts[0] == "dist":
                continue
            out_p = dst_web / rel
            out_p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, out_p)

    # Swap `zhongling/*.py` (remove deleted .py files too, keep __pycache__ clean)
    new_pkg = staging_dir / "zhongling"
    dst_pkg = target_dir / "zhongling"
    if new_pkg.is_dir():
        dst_pkg.mkdir(parents=True, exist_ok=True)
        new_rel_set = {p.relative_to(new_pkg).as_posix() for p in new_pkg.rglob("*.py")}
        for old_p in list(dst_pkg.rglob("*.py")):
            if "__pycache__" in old_p.parts:
                continue
            if old_p.relative_to(dst_pkg).as_posix() not in new_rel_set:
                try:
                    old_p.unlink()
                except Exception:
                    pass
        for p in new_pkg.rglob("*.py"):
            rel = p.relative_to(new_pkg)
            out_p = dst_pkg / rel
            out_p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, out_p)

    for fname in ("run.py", "requirements.txt"):
        src = staging_dir / fname
        if src.is_file():
            shutil.copy2(src, target_dir / fname)

    # Write local release_info.json
    installed_at = _utc_now_iso()
    daemon_changed_at = installed_at if daemon_changed else str(prev_release.get("daemon_changed_at") or "")
    new_info = {
        "version": str(manifest.get("version") or __version__),
        "bundle_sha256": bundle_sha256,
        "published_at": str(manifest.get("published_at") or ""),
        "notes": str(manifest.get("notes") or ""),
        "installed_at": installed_at,
        "daemon_changed_at": daemon_changed_at,
    }
    (target_dir / "release_info.json").write_text(
        json.dumps(new_info, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    return {
        "backend_changed": backend_changed,
        "ui_changed": ui_changed,
        "daemon_changed": daemon_changed,
        "requirements_changed": req_changed,
        "backup_dir": str(bdir),
        "new_version": new_info["version"],
    }


class NodeUpdater:
    """Manages release checking, manual update, and optional idle auto-update.

    Safety policy: OTA NEVER kills or restarts the 3722 Swarm Daemon automatically.
    It hot-updates `web/` and safely reloads only the 3721 UI process when needed;
    if 3722 Daemon code changed, it flags `daemon_restart_required=True` so the user
    can restart 3722 on their own schedule (or via Graceful Drain Restart).
    """

    def __init__(
        self,
        is_idle_fn: Callable[[], tuple[bool, str]] | None = None,
        on_full_restart_fn: Callable[[], None] | None = None,
        on_ui_reload_fn: Callable[[], bool] | None = None,
        get_daemon_started_at_fn: Callable[[], str] | None = None,
        base_dir: Path | None = None,
        data_dir: Path | None = None,
    ) -> None:
        self._base_dir = base_dir or BASE_DIR
        self._data_dir = data_dir or DATA_DIR
        self._is_idle_fn = is_idle_fn
        # Kept only for constructor backwards-compatibility; never invoked to kill daemon.
        self._on_full_restart_fn = on_full_restart_fn
        self._on_ui_reload_fn = on_ui_reload_fn
        self._get_daemon_started_at_fn = get_daemon_started_at_fn
        self._lock = threading.RLock()
        self._updating = False
        self._last_checked_at = ""
        self._last_error = ""
        self._last_result = ""
        self._remote_manifest: dict[str, Any] | None = None
        self._stop_event = threading.Event()
        self._bg_thread: threading.Thread | None = None

    def _get_relay_auth(self) -> tuple[str, str, str, bool, int]:
        bcfg = load_bridge_config()
        raw = _read_relay_raw_config()
        relay_url = str(bcfg.get("relay_url") or "").strip().rstrip("/")
        if relay_url.startswith("wss://"):
            relay_url = "https://" + relay_url[len("wss://") :]
        elif relay_url.startswith("ws://"):
            relay_url = "http://" + relay_url[len("ws://") :]
        if relay_url.endswith("/tunnel/ws"):
            relay_url = relay_url[: -len("/tunnel/ws")].rstrip("/")
        node_id = str(bcfg.get("node_id") or "").strip()
        secret = str(bcfg.get("secret") or "").strip()
        auto_update = bool(raw.get("auto_update", False))
        try:
            interval = max(60, int(raw.get("auto_update_interval_sec") or 300))
        except Exception:
            interval = 300
        return relay_url, node_id, secret, auto_update, interval

    def _auth_headers(self, node_id: str, secret: str) -> dict[str, str]:
        return {
            "X-Zhongling-Node-Id": node_id,
            "X-Zhongling-Tunnel-Secret": secret,
        }

    def get_status(self) -> dict[str, Any]:
        relay_url, node_id, secret, auto_update, interval = self._get_relay_auth()
        local = read_local_release_info(self._base_dir)
        with self._lock:
            remote = dict(self._remote_manifest) if self._remote_manifest else None
            updating = self._updating
            last_checked = self._last_checked_at
            last_err = self._last_error
            last_res = self._last_result

        configured = bool(relay_url and node_id and secret)
        update_available = False
        if remote and remote.get("available", True) and remote.get("version"):
            rver = str(remote.get("version") or "")
            rsha = str(remote.get("sha256") or "")
            if rsha and local.get("bundle_sha256"):
                update_available = (rsha.lower() != str(local["bundle_sha256"]).lower())
            else:
                update_available = (rver != str(local.get("version") or ""))

        daemon_changed_at = str(local.get("daemon_changed_at") or "").strip()
        daemon_restart_required = False
        if daemon_changed_at:
            daemon_started_at = ""
            if self._get_daemon_started_at_fn is not None:
                try:
                    daemon_started_at = str(self._get_daemon_started_at_fn() or "").strip()
                except Exception:
                    daemon_started_at = ""
            # ISO-8601 UTC timestamps compare lexicographically; if daemon started before the update,
            # or its start time is unknown, remind the user that 3722 still runs older code.
            daemon_restart_required = (not daemon_started_at) or (daemon_started_at < daemon_changed_at)

        return {
            "configured": configured,
            "relay_url": relay_url,
            "node_id": node_id,
            "auto_update": auto_update,
            "auto_update_interval_sec": interval,
            "current": local,
            "remote": remote,
            "update_available": update_available,
            "updating": updating,
            "ui_pid": os.getpid(),
            "ui_supervised": os.environ.get("ZHONGLING_UI_SUPERVISED") == "1",
            "daemon_restart_required": daemon_restart_required,
            "last_checked_at": last_checked,
            "last_error": last_err,
            "last_result": last_res,
        }

    def check_update(self) -> dict[str, Any]:
        relay_url, node_id, secret, _, _ = self._get_relay_auth()
        if not (relay_url and node_id and secret):
            with self._lock:
                self._last_error = "未配置 relay.json（无法连接公网发包源）"
                self._last_checked_at = _utc_now_iso()
            return self.get_status()

        url = f"{relay_url}/relay/release/latest"
        try:
            with httpx.Client(timeout=15.0, trust_env=False) as client:
                r = client.get(url, headers=self._auth_headers(node_id, secret))
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
            data = r.json()
            with self._lock:
                self._remote_manifest = data if isinstance(data, dict) else None
                self._last_checked_at = _utc_now_iso()
                self._last_error = ""
        except Exception as exc:
            with self._lock:
                self._last_checked_at = _utc_now_iso()
                self._last_error = str(exc)
        return self.get_status()

    def apply_update(self, force: bool = False) -> dict[str, Any]:
        with self._lock:
            if self._updating:
                return {"ok": False, "busy": True, "detail": "正在执行更新，请稍候…", "status": self.get_status()}
            self._updating = True
            self._last_error = ""

        try:
            st = self.check_update()
            if st.get("last_error"):
                raise RuntimeError(f"检查公网代码包失败：{st['last_error']}")
            remote = st.get("remote") or {}
            if not remote.get("available", True) or not remote.get("version"):
                return {"ok": False, "detail": "公网中继尚未发布代码包", "status": self.get_status()}
            verify_ota_signature(remote)
            if not force and not st.get("update_available"):
                with self._lock:
                    self._last_result = f"已是最新版本 ({st['current'].get('version')})"
                return {"ok": True, "up_to_date": True, "detail": "当前已是最新版本", "status": self.get_status()}

            if not force and self._is_idle_fn is not None:
                idle, reason = self._is_idle_fn()
                if not idle:
                    with self._lock:
                        self._last_result = f"暂缓更新：{reason}"
                    return {"ok": False, "deferred": True, "detail": reason, "status": self.get_status()}

            relay_url, node_id, secret, _, _ = self._get_relay_auth()
            dl_url = f"{relay_url}/relay/release/download"
            with httpx.Client(timeout=90.0, trust_env=False) as client:
                r = client.get(dl_url, headers=self._auth_headers(node_id, secret))
            if r.status_code != 200:
                raise RuntimeError(f"下载代码包失败 HTTP {r.status_code}: {r.text[:200]}")
            tar_bytes = r.content
            expected_sha = str(remote.get("sha256") or r.headers.get("x-release-sha256") or "")
            actual_sha = _sha256_bytes(tar_bytes)

            ensure_data_dirs()
            staging_dir = self._data_dir / "update_staging" / "extracted"
            backup_root = self._data_dir / "update_backup"

            extract_and_validate_bundle(tar_bytes, expected_sha, staging_dir)
            res = swap_extracted_bundle(
                staging_dir=staging_dir,
                target_dir=self._base_dir,
                backup_root=backup_root,
                manifest=remote,
                bundle_sha256=actual_sha,
                install_requirements=True,
            )
            shutil.rmtree(self._data_dir / "update_staging", ignore_errors=True)

            backend_changed = bool(res.get("backend_changed"))
            ui_changed = bool(res.get("ui_changed"))
            daemon_changed = bool(res.get("daemon_changed"))
            new_ver = str(res.get("new_version") or remote.get("version"))

            restarting_ui = False
            if ui_changed and self._on_ui_reload_fn is not None:
                try:
                    restarting_ui = bool(self._on_ui_reload_fn())
                except Exception:
                    restarting_ui = False

            manual_ui_restart_required = bool(ui_changed and not restarting_ui)
            if daemon_changed:
                if restarting_ui:
                    msg = (
                        f"已升级到 {new_ver}，正在安全重载 Web UI（3721）；"
                        "底层 Daemon（3722）含代码更新且不会自动重启，请在方便时手动或预约重启 3722。"
                    )
                elif manual_ui_restart_required:
                    msg = (
                        f"已升级到 {new_ver}，请手动重启 Web UI 与底层 Daemon（3722）以使后端更新生效。"
                    )
                else:
                    msg = (
                        f"已升级到 {new_ver}；底层 Daemon（3722）含代码更新且不会自动重启，"
                        "请在方便时手动或预约重启 3722。"
                    )
            elif restarting_ui:
                msg = f"已升级到 {new_ver}，正在安全重载 Web UI（3721，不中断运行中的任务）…"
            elif manual_ui_restart_required:
                msg = f"已升级到 {new_ver}，请手动重启 Web UI（3721）以加载后端更新。"
            else:
                msg = f"已热更新前端到 {new_ver}，正在刷新页面…"

            with self._lock:
                self._last_result = msg
                self._last_error = ""

            return {
                "ok": True,
                "restarting": restarting_ui,
                "restarting_ui": restarting_ui,
                "manual_restart_required": manual_ui_restart_required,
                "daemon_restart_required": daemon_changed,
                "reload_browser": not manual_ui_restart_required,
                "new_version": new_ver,
                "detail": msg,
                "status": self.get_status(),
            }
        except Exception as exc:
            err = str(exc)
            with self._lock:
                self._last_error = err
            return {"ok": False, "detail": err, "status": self.get_status()}
        finally:
            with self._lock:
                self._updating = False

    def start_background_loop(self) -> None:
        relay_url, node_id, secret, auto_update, _ = self._get_relay_auth()
        if not (relay_url and node_id and secret and auto_update):
            return
        if self._bg_thread is not None and self._bg_thread.is_alive():
            return
        self._stop_event.clear()

        def _loop() -> None:
            # Give the node 30s after startup before first check
            if self._stop_event.wait(30.0):
                return
            while not self._stop_event.is_set():
                _, _, _, still_auto, interval = self._get_relay_auth()
                if still_auto:
                    try:
                        st = self.check_update()
                        if st.get("update_available") and not st.get("last_error"):
                            res = self.apply_update(force=False)
                            if res.get("restarting"):
                                return
                    except Exception:
                        pass
                if self._stop_event.wait(float(interval)):
                    return

        self._bg_thread = threading.Thread(target=_loop, name="zl-auto-updater", daemon=True)
        self._bg_thread.start()

    def stop_background_loop(self) -> None:
        self._stop_event.set()
