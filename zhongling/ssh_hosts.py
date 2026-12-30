"""Remote SSH host management, engine probing, and stdio command builders for Swarmunity.

Persists user-configured SSH hosts in `data/ssh_hosts.json` (gitignored, shared between
3721 UI server and 3722 Daemon with mtime auto-reload) and builds safe non-interactive
`ssh -T` commands to launch remote `agy`, `codex`, `opencode`, or `kiro` stdio servers.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import shlex
import shutil
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import DATA_DIR, ensure_data_dirs

SSH_HOSTS_FILE = DATA_DIR / "ssh_hosts.json"
_HOST_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_SAFE_TARGET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@:\-\[\]]{0,190}$")
_ENGINE_IDS = ("agy", "codex", "opencode", "kiro")
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

_REMOTE_PATH_PREFIX = (
    'export PATH="$HOME/.local/bin:$HOME/.opencode/bin:$HOME/.bun/bin:'
    '$HOME/.npm-global/bin:$HOME/.cargo/bin:$HOME/node/bin:$HOME/.volta/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"; '
    'for _d in "$HOME/.nvm/versions/node"/*/bin "$HOME/.fnm/node-versions"/*/installation/bin; do '
    '[ -d "$_d" ] && PATH="$_d:$PATH"; '
    'done'
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _clean_single_line(val: Any, max_len: int = 256) -> str:
    s = str(val or "").replace("\r", "").replace("\n", "").strip()
    return s[:max_len]


def _slugify_host_id(raw: str) -> str:
    s = re.sub(r"[^a-z0-9_-]+", "-", str(raw or "").strip().lower()).strip("-_")
    if not s:
        s = "remote"
    if not s[0].isalnum():
        s = "r-" + s
    return s[:32]


def normalize_ssh_host_entry(raw: dict[str, Any], *, fallback_id: str = "") -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("SSH 主机配置必须是对象")
    target = _clean_single_line(raw.get("target") or raw.get("host"), 192)
    if not target:
        raise ValueError("请填写 SSH 目标（如 user@192.168.1.50 或 ~/.ssh/config 别名）")
    if target.startswith("-") or not _SAFE_TARGET_RE.fullmatch(target):
        raise ValueError("SSH 目标格式无效（不能包含空格或以 '-' 开头）")

    raw_id = _clean_single_line(raw.get("id") or fallback_id, 32).lower()
    host_id = raw_id if _HOST_ID_RE.fullmatch(raw_id) else _slugify_host_id(raw_id or raw.get("label") or target.split("@")[-1])
    if not _HOST_ID_RE.fullmatch(host_id):
        raise ValueError("主机 ID 仅支持小写字母、数字、- 和 _")

    label = _clean_single_line(raw.get("label"), 48) or host_id
    port_raw = raw.get("port", 22)
    try:
        port = int(port_raw) if str(port_raw).strip() else 22
    except (TypeError, ValueError) as exc:
        raise ValueError("SSH 端口必须是 1~65535 的整数") from exc
    if not (1 <= port <= 65535):
        raise ValueError("SSH 端口必须在 1~65535 之间")

    identity_file = _clean_single_line(raw.get("identity_file"), 320)
    if identity_file.startswith("-"):
        raise ValueError("私钥路径格式无效")

    proxy_jump = _clean_single_line(raw.get("proxy_jump"), 192)
    if proxy_jump and (proxy_jump.startswith("-") or any(ch.isspace() for ch in proxy_jump)):
        raise ValueError("ProxyJump 格式无效")

    default_cwd = _clean_single_line(raw.get("default_cwd"), 400)
    raw_engines = raw.get("engines") if isinstance(raw.get("engines"), dict) else {}
    engines: dict[str, str] = {}
    for eng in _ENGINE_IDS:
        val = _clean_single_line(raw_engines.get(eng), 240)
        if val.startswith("-"):
            val = ""
        engines[eng] = val

    return {
        "id": host_id,
        "label": label,
        "target": target,
        "port": port,
        "identity_file": identity_file,
        "proxy_jump": proxy_jump,
        "default_cwd": default_cwd,
        "engines": engines,
    }


def find_ssh_exe() -> str:
    found = shutil.which("ssh")
    if found:
        return found
    if os.name == "nt":
        win_ssh = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "OpenSSH" / "ssh.exe"
        if win_ssh.is_file():
            return str(win_ssh)
    return "ssh"


def build_ssh_base_args(host_cfg: dict[str, Any], *, connect_timeout: int = 12) -> list[str]:
    target = str(host_cfg.get("target") or "").strip()
    if not target or target.startswith("-") or not _SAFE_TARGET_RE.fullmatch(target):
        raise ValueError("无效的 SSH 目标")
    cmd = [
        find_ssh_exe(),
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "ServerAliveInterval=20",
        "-o",
        "ServerAliveCountMax=3",
        "-o",
        f"ConnectTimeout={max(3, int(connect_timeout))}",
        "-o",
        "StrictHostKeyChecking=accept-new",
    ]
    port = int(host_cfg.get("port") or 22)
    if port != 22:
        cmd.extend(["-p", str(port)])
    identity = str(host_cfg.get("identity_file") or "").strip()
    if identity:
        cmd.extend(["-i", os.path.expanduser(identity)])
    proxy_jump = str(host_cfg.get("proxy_jump") or "").strip()
    if proxy_jump:
        cmd.extend(["-J", proxy_jump])
    cmd.extend(["--", target])
    return cmd


def build_remote_engine_command(host_cfg: dict[str, Any], engine: str) -> list[str]:
    """Build an `ssh -T ...` command that executes the remote engine's stdio server cleanly."""
    eng = str(engine or "agy").strip().lower()
    if eng not in _ENGINE_IDS:
        raise ValueError(f"不支持的远程引擎：{engine}")
    custom_bin = str((host_cfg.get("engines") or {}).get(eng) or "").strip()

    if eng == "codex":
        bin_name = custom_bin or "codex"
        remote_args = [bin_name, "app-server", "--stdio"]
    elif eng == "opencode":
        bin_name = custom_bin or "opencode"
        remote_args = [bin_name, "acp"]
    elif eng == "kiro":
        bin_name = custom_bin or "kiro-cli"
        remote_args = [bin_name, "acp"]
    else:
        bin_name = custom_bin or "agy"
        remote_args = [bin_name, "acp", "--stdio", "--process-per-session", "--dangerously-skip-permissions"]

    quoted = " ".join(shlex.quote(a) for a in remote_args)
    remote_script = f"{_REMOTE_PATH_PREFIX}; exec {quoted}"
    return [*build_ssh_base_args(host_cfg), f"sh -lc {shlex.quote(remote_script)}"]


def parse_ssh_config_aliases(config_path: Path | None = None) -> list[dict[str, Any]]:
    """Read non-wildcard Host aliases from `~/.ssh/config` for quick one-click import."""
    cfg_file = config_path or (Path.home() / ".ssh" / "config")
    if not cfg_file.is_file():
        return []
    try:
        lines = cfg_file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []

    results: list[dict[str, Any]] = []
    cur_aliases: list[str] = []
    cur_meta: dict[str, str] = {}

    def _flush() -> None:
        for alias in cur_aliases:
            if not alias or "*" in alias or "?" in alias or alias.startswith("!"):
                continue
            if not _SAFE_TARGET_RE.fullmatch(alias) or alias.startswith("-"):
                continue
            port_s = cur_meta.get("port", "")
            try:
                port_val = int(port_s) if port_s else 22
            except ValueError:
                port_val = 22
            results.append(
                {
                    "alias": alias,
                    "hostname": cur_meta.get("hostname", ""),
                    "user": cur_meta.get("user", ""),
                    "port": port_val,
                    "identity_file": cur_meta.get("identityfile", ""),
                    "proxy_jump": cur_meta.get("proxyjump", ""),
                }
            )

    for raw in lines:
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) < 2:
            continue
        key = parts[0].strip().lower()
        val = parts[1].strip().strip('"')
        if key == "host":
            _flush()
            cur_aliases = [tok.strip() for tok in val.split() if tok.strip()]
            cur_meta = {}
        elif cur_aliases and key in ("hostname", "user", "port", "identityfile", "proxyjump"):
            cur_meta.setdefault(key, val)
    _flush()

    seen: set[str] = set()
    deduped: list[dict[str, Any]] = []
    for item in results:
        k = item["alias"].lower()
        if k in seen:
            continue
        seen.add(k)
        deduped.append(item)
    return deduped[:40]


def probe_ssh_host(host_cfg: dict[str, Any], timeout: float = 12.0) -> dict[str, Any]:
    """Test non-interactive SSH connectivity and detect available AI CLIs on the remote host."""
    probe_script = (
        f"{_REMOTE_PATH_PREFIX}; "
        'echo "__SMU_HOME__=$HOME"; '
        'echo "__SMU_OS__=$(uname -s 2>/dev/null || echo unknown)"; '
        'for e in agy codex opencode kiro-cli; do '
        'p=$(command -v "$e" 2>/dev/null || true); '
        'echo "__SMU_BIN_${e}__=$p"; '
        "done"
    )
    cmd = [*build_ssh_base_args(host_cfg, connect_timeout=10), f"sh -lc {shlex.quote(probe_script)}"]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "SSH 连接超时（请检查网络或免密密钥配置）"}
    except Exception as exc:
        return {"ok": False, "error": f"启动 ssh 失败：{exc}"}

    if res.returncode != 0:
        err = (res.stderr or res.stdout or "").strip().splitlines()
        msg = err[-1].strip() if err else f"SSH 退出码 {res.returncode}"
        return {"ok": False, "error": msg[:240]}

    kv: dict[str, str] = {}
    for line in (res.stdout or "").splitlines():
        if "=" in line and line.startswith("__SMU_"):
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip()

    engines = {
        "agy": kv.get("__SMU_BIN_agy__", ""),
        "codex": kv.get("__SMU_BIN_codex__", ""),
        "opencode": kv.get("__SMU_BIN_opencode__", ""),
        "kiro": kv.get("__SMU_BIN_kiro-cli__", ""),
    }
    return {
        "ok": True,
        "home_dir": kv.get("__SMU_HOME__", ""),
        "os_name": kv.get("__SMU_OS__", ""),
        "engines": engines,
        "error": "",
    }


def list_remote_dirs(host_cfg: dict[str, Any], path: str = "", timeout: float = 10.0) -> dict[str, Any]:
    """Browse directories on a remote POSIX host over SSH in the same shape as `/api/fs/dirs`."""
    req_path = _clean_single_line(path or host_cfg.get("default_cwd") or "", 400)
    sh_script = (
        'H="$HOME"; '
        f"T={shlex.quote(req_path)}; "
        'if [ -z "$T" ] || [ "$T" = "~" ]; then T="$H"; '
        'elif [ "${T#~/}" != "$T" ]; then T="$H/${T#~/}"; fi; '
        'if [ ! -d "$T" ]; then T="$H"; fi; '
        'C=$(cd "$T" 2>/dev/null && pwd) || exit 2; '
        'echo "__SMU_HOME__=$H"; '
        'echo "__SMU_CUR__=$C"; '
        'for d in "$C"/*/; do '
        '[ -d "$d" ] || continue; '
        'n=$(basename "$d"); '
        'case "$n" in .*) continue;; esac; '
        'echo "__SMU_DIR__=$C/$n"; '
        "done | head -n 120"
    )
    cmd = [*build_ssh_base_args(host_cfg, connect_timeout=8), f"sh -c {shlex.quote(sh_script)}"]
    res = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=_CREATE_NO_WINDOW,
    )
    if res.returncode != 0:
        err = (res.stderr or res.stdout or "").strip()
        raise RuntimeError(err[:200] or f"无法读取远程目录 (SSH {res.returncode})")

    home = ""
    current = ""
    entries: list[str] = []
    for line in (res.stdout or "").splitlines():
        if line.startswith("__SMU_HOME__="):
            home = line.split("=", 1)[1].strip()
        elif line.startswith("__SMU_CUR__="):
            current = line.split("=", 1)[1].strip()
        elif line.startswith("__SMU_DIR__="):
            p = line.split("=", 1)[1].strip().replace("//", "/")
            if p:
                entries.append(p)
    entries.sort(key=lambda s: s.lower())
    if not current:
        current = req_path or home or "/"
    parent = posixpath.dirname(current.rstrip("/")) if current and current != "/" else ""
    if parent == current:
        parent = ""
    return {
        "current": current,
        "parent": parent,
        "home": home,
        "can_go_up": bool(parent and parent != current),
        "entries": entries,
        "recent": [host_cfg["default_cwd"]] if host_cfg.get("default_cwd") else [],
        "remote_host": host_cfg.get("id", ""),
    }


class SshHostsManager:
    """Thread-safe persistent store for remote SSH hosts with cross-process mtime sync."""

    def __init__(self, hosts_file: Path | None = None) -> None:
        self._file = hosts_file or SSH_HOSTS_FILE
        self._lock = threading.RLock()
        self._hosts: dict[str, dict[str, Any]] = {}
        self._mtime: float = -1.0
        self._updated_at: str = ""
        self._load_if_changed_locked()

    def _load_if_changed_locked(self) -> None:
        if not self._file.is_file():
            if self._mtime != -1.0:
                self._hosts = {}
                self._mtime = -1.0
            return
        try:
            st_mtime = self._file.stat().st_mtime
        except OSError:
            return
        if st_mtime == self._mtime:
            return
        try:
            raw = json.loads(self._file.read_text(encoding="utf-8"))
        except Exception:
            return
        loaded: dict[str, dict[str, Any]] = {}
        items = raw.get("hosts") if isinstance(raw, dict) else []
        if isinstance(items, list):
            for entry in items:
                if not isinstance(entry, dict):
                    continue
                try:
                    norm = normalize_ssh_host_entry(entry)
                    loaded[norm["id"]] = norm
                except Exception:
                    continue
        self._hosts = loaded
        self._updated_at = str(raw.get("updated_at") or "") if isinstance(raw, dict) else ""
        self._mtime = st_mtime

    def _save_locked(self) -> None:
        ensure_data_dirs()
        self._file.parent.mkdir(parents=True, exist_ok=True)
        self._updated_at = _utc_now_iso()
        payload = {
            "version": 1,
            "hosts": list(self._hosts.values()),
            "updated_at": self._updated_at,
        }
        tmp = self._file.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self._file)
        try:
            self._mtime = self._file.stat().st_mtime
        except OSError:
            pass

    def list_hosts(self) -> list[dict[str, Any]]:
        with self._lock:
            self._load_if_changed_locked()
            return [dict(h, engines=dict(h.get("engines") or {})) for h in self._hosts.values()]

    def get_host(self, host_id: str) -> dict[str, Any] | None:
        key = str(host_id or "").strip().lower()
        if not key:
            return None
        with self._lock:
            self._load_if_changed_locked()
            h = self._hosts.get(key)
            return dict(h, engines=dict(h.get("engines") or {})) if h else None

    def upsert_host(self, raw: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._load_if_changed_locked()
            norm = normalize_ssh_host_entry(raw)
            self._hosts[norm["id"]] = norm
            self._save_locked()
            return dict(norm, engines=dict(norm.get("engines") or {}))

    def delete_host(self, host_id: str) -> bool:
        key = str(host_id or "").strip().lower()
        with self._lock:
            self._load_if_changed_locked()
            if key not in self._hosts:
                return False
            del self._hosts[key]
            self._save_locked()
            return True


_default_mgr: SshHostsManager | None = None


def get_ssh_hosts_manager() -> SshHostsManager:
    global _default_mgr
    if _default_mgr is None:
        _default_mgr = SshHostsManager()
    return _default_mgr
