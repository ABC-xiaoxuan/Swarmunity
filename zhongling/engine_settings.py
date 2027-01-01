"""Per-engine settings, CLI diagnostics, and isolated secret storage for Swarmunity.

Persists per-engine defaults and runtime enable/disable state (`agy`, `codex`,
`opencode`, `kiro`, and future Phase 2 engines) in `data/engine_settings.json`
without requiring a 3722 Daemon restart, with mtime auto-reload so 3721 UI
Server and 3722 Swarm Daemon stay continuously synchronized.

Security guarantees:
- Anti-RCE: executable commands are strictly defined in `engine_base.py` code
  whitelists; `engine_settings.json` and PATCH payloads cannot override binaries
  or inject shell commands.
- Secret isolation: optional API-key/env secrets are stored separately in
  `data/engine_secrets.json` (POSIX 0o600), never returned in plaintext via
  settings/snapshot APIs, never exported in `.swarmpack.zip`, and passed to
  child processes exclusively via `env` (never `argv`).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import DATA_DIR, ensure_data_dirs
from .engine_base import (
    ALL_ENGINE_NAMES,
    FORBIDDEN_COMMAND_OVERRIDE_KEYS,
    default_mode_for_engine,
    engine_spec_for,
    get_engine_install_guide,
    registered_engine_ids,
    validate_cli_binary,
    validate_engine_id,
)

ENGINE_IDS = ALL_ENGINE_NAMES
ENGINE_SETTINGS_FILE = DATA_DIR / "engine_settings.json"
ENGINE_SECRETS_FILE = DATA_DIR / "engine_secrets.json"

_PROBE_TTL_SEC = 300.0
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_ENV_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def mask_secret_value(value: str | None) -> str:
    """Return a safe masked tail representation (e.g. `****abcd`), never the full secret."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    if len(raw) >= 8:
        return f"****{raw[-4:]}"
    if len(raw) >= 4:
        return f"****{raw[-2:]}"
    return "****"


def _active_engine_ids() -> tuple[str, ...]:
    return registered_engine_ids()


def _default_engine_entry(eng: str) -> dict[str, Any]:
    return {
        "enabled": True,
        "default_model": "",
        "default_mode": default_mode_for_engine(eng),
        "default_effort": "",
        "default_fast": False,
        "default_auto_approve": True,
        "default_cwd": "",
    }


def _probe_single_cli(eng: str) -> dict[str, Any]:
    spec = engine_spec_for(eng)
    bins = spec.cli_binaries if spec is not None else ()
    resolved = ""
    for candidate in bins:
        found = shutil.which(candidate)
        if found:
            try:
                resolved = validate_cli_binary(eng, found)
                break
            except ValueError:
                continue
    if not resolved:
        return {"installed": False, "binary_path": "", "version": ""}

    version = ""
    try:
        r = subprocess.run(
            [resolved, "--version"],
            capture_output=True,
            text=True,
            timeout=2.5,
            creationflags=_CREATE_NO_WINDOW,
        )
        raw = (r.stdout or r.stderr or "").strip()
        if raw:
            version = raw.splitlines()[0].strip()[:80]
    except Exception:
        version = ""
    return {"installed": True, "binary_path": resolved, "version": version}


class EngineSecretStore:
    """Isolated per-engine secret store (`data/engine_secrets.json`).

    Reserved interface for API-key/token engines:
    - Completely separate from `data/engine_settings.json` and character packs.
    - Never returns plaintext values from metadata/status methods.
    - Delivers secrets to engine subprocesses strictly through `env` (never `argv`).
    """

    def __init__(self, secrets_file: Path | None = None) -> None:
        self._file = secrets_file or ENGINE_SECRETS_FILE
        self._lock = threading.RLock()
        self._secrets: dict[str, dict[str, str]] = {}
        self._mtime: float = -1.0
        self._load_locked()

    def _file_mtime(self) -> float:
        try:
            return self._file.stat().st_mtime if self._file.is_file() else -1.0
        except OSError:
            return -1.0

    def _load_locked(self) -> None:
        self._secrets = {}
        mtime = self._file_mtime()
        self._mtime = mtime
        if mtime < 0:
            return
        try:
            raw = json.loads(self._file.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return
            raw_engs = raw.get("engines") if isinstance(raw.get("engines"), dict) else {}
            for eng, kv in raw_engs.items():
                key = str(eng or "").strip().lower()
                if not isinstance(kv, dict) or engine_spec_for(key) is None:
                    continue
                clean: dict[str, str] = {}
                for k, v in kv.items():
                    ek = str(k or "").strip()
                    ev = str(v or "")
                    if _ENV_KEY_RE.fullmatch(ek) and ev:
                        clean[ek] = ev
                if clean:
                    self._secrets[key] = clean
        except Exception:
            self._secrets = {}

    def _reload_if_changed_locked(self) -> None:
        if self._file_mtime() != self._mtime:
            self._load_locked()

    def _save_locked(self) -> None:
        ensure_data_dirs()
        self._file.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "engines": self._secrets, "updated_at": _utc_now_iso()}
        tmp = self._file.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if os.name != "nt":
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
        os.replace(tmp, self._file)
        if os.name != "nt":
            try:
                os.chmod(self._file, 0o600)
            except OSError:
                pass
        self._mtime = self._file_mtime()

    def set_secret(self, engine: str, env_var: str, value: str) -> None:
        eng = validate_engine_id(engine)
        key = str(env_var or "").strip()
        if not _ENV_KEY_RE.fullmatch(key):
            raise ValueError("密钥环境变量名必须为大写字母/数字/下划线（例如 GEMINI_API_KEY）")
        val = str(value or "").strip()
        with self._lock:
            self._reload_if_changed_locked()
            bucket = dict(self._secrets.get(eng) or {})
            if val:
                bucket[key] = val
                self._secrets[eng] = bucket
            else:
                bucket.pop(key, None)
                if bucket:
                    self._secrets[eng] = bucket
                else:
                    self._secrets.pop(eng, None)
            self._save_locked()

    def delete_secret(self, engine: str, env_var: str) -> bool:
        eng = validate_engine_id(engine)
        key = str(env_var or "").strip()
        with self._lock:
            self._reload_if_changed_locked()
            bucket = self._secrets.get(eng)
            if not bucket or key not in bucket:
                return False
            bucket.pop(key, None)
            if not bucket:
                self._secrets.pop(eng, None)
            self._save_locked()
            return True

    def list_secret_keys(self, engine: str) -> list[str]:
        """Return configured secret variable names ONLY (never plaintext values)."""
        eng = str(engine or "").strip().lower()
        with self._lock:
            self._reload_if_changed_locked()
            return sorted((self._secrets.get(eng) or {}).keys())

    def has_secrets(self, engine: str) -> bool:
        return bool(self.list_secret_keys(engine))

    def get_secret_status(self, engine: str, env_var: str) -> dict[str, Any]:
        """Return ONLY non-sensitive key presence and masked tail (never plaintext)."""
        eng = str(engine or "").strip().lower()
        key = str(env_var or "").strip()
        with self._lock:
            self._reload_if_changed_locked()
            val = (self._secrets.get(eng) or {}).get(key, "")
            return {
                "has_key": bool(val),
                "masked_key": mask_secret_value(val),
            }

    def get_secret_value(self, engine: str, env_var: str) -> str | None:
        """Internal backend-only accessor for outbound auth / env injection.

        Callers MUST NEVER serialize the returned value into HTTP responses,
        snapshots, SSE payloads, logs, or exported packs.
        """
        eng = str(engine or "").strip().lower()
        key = str(env_var or "").strip()
        with self._lock:
            self._reload_if_changed_locked()
            val = (self._secrets.get(eng) or {}).get(key, "")
            return val if val else None

    def build_subprocess_env(
        self,
        engine: str,
        base_env: dict[str, str] | None = None,
    ) -> dict[str, str]:
        """Return a subprocess `env` mapping with stored secrets injected strictly via environment."""
        eng = str(engine or "").strip().lower()
        env = dict(os.environ if base_env is None else base_env)
        with self._lock:
            self._reload_if_changed_locked()
            for k, v in (self._secrets.get(eng) or {}).items():
                if _ENV_KEY_RE.fullmatch(k) and v:
                    env[k] = v
        return env


class EngineSettingsManager:
    """Stores per-engine defaults & enable/disable state in `data/engine_settings.json`."""

    def __init__(self, settings_file: Path | None = None) -> None:
        self._file = settings_file or ENGINE_SETTINGS_FILE
        self._lock = threading.RLock()
        self._engines: dict[str, dict[str, Any]] = {e: _default_engine_entry(e) for e in _active_engine_ids()}
        self._opencode_providers: dict[str, dict[str, Any]] = {}
        self._updated_at: str = ""
        self._file_mtime: float = -1.0
        self._probe_cache: dict[str, dict[str, Any]] = {}
        self._probe_ts: float = 0.0
        self._load()

    def _current_mtime(self) -> float:
        try:
            return self._file.stat().st_mtime if self._file.is_file() else -1.0
        except OSError:
            return -1.0

    def _ensure_all_engines_locked(self) -> None:
        for e in _active_engine_ids():
            if e not in self._engines:
                self._engines[e] = _default_engine_entry(e)

    def _reload_if_changed_locked(self) -> None:
        mtime = self._current_mtime()
        if mtime != self._file_mtime:
            self._load_locked()
        else:
            self._ensure_all_engines_locked()

    def _load(self) -> None:
        with self._lock:
            self._load_locked()

    def _load_locked(self) -> None:
        eids = _active_engine_ids()
        self._engines = {e: _default_engine_entry(e) for e in eids}
        self._opencode_providers = {}
        self._file_mtime = self._current_mtime()
        if self._file_mtime < 0:
            return
        try:
            raw = json.loads(self._file.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return
            raw_engs = raw.get("engines") if isinstance(raw.get("engines"), dict) else {}
            for e in eids:
                src = raw_engs.get(e)
                if not isinstance(src, dict):
                    continue
                base = _default_engine_entry(e)
                if "enabled" in src:
                    base["enabled"] = bool(src["enabled"])
                if "default_model" in src:
                    base["default_model"] = str(src["default_model"] or "").strip()[:160]
                if "default_mode" in src and str(src["default_mode"] or "").strip():
                    base["default_mode"] = str(src["default_mode"]).strip()[:48]
                if "default_effort" in src:
                    base["default_effort"] = str(src["default_effort"] or "").strip()[:48]
                if "default_fast" in src:
                    base["default_fast"] = bool(src["default_fast"])
                if "default_auto_approve" in src:
                    base["default_auto_approve"] = bool(src["default_auto_approve"])
                if "default_cwd" in src:
                    base["default_cwd"] = str(src["default_cwd"] or "").strip()[:512]
                self._engines[e] = base
            raw_provs = raw.get("opencode_providers")
            if isinstance(raw_provs, dict):
                clean_provs: dict[str, dict[str, Any]] = {}
                for pid, pdata in raw_provs.items():
                    if not isinstance(pdata, dict):
                        continue
                    key = str(pid or "").strip().lower()
                    if not key:
                        continue
                    # Defensive secret-stripping: never retain plaintext secret fields in settings JSON
                    clean_entry = {
                        str(k): v
                        for k, v in pdata.items()
                        if str(k or "").strip().lower() not in ("api_key", "apikey", "secret", "token")
                    }
                    clean_provs[key] = clean_entry
                self._opencode_providers = clean_provs
            self._updated_at = str(raw.get("updated_at") or "")
        except Exception:
            pass

    def _save_locked(self) -> None:
        ensure_data_dirs()
        self._file.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "version": 1,
            "engines": self._engines,
            "updated_at": self._updated_at,
        }
        if self._opencode_providers:
            payload["opencode_providers"] = self._opencode_providers
        tmp = self._file.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self._file)
        self._file_mtime = self._current_mtime()

    def get_opencode_providers_raw(self) -> tuple[dict[str, dict[str, Any]], str]:
        """Return stored non-secret OpenCode provider metadata and updated_at timestamp."""
        with self._lock:
            self._reload_if_changed_locked()
            return (
                {k: dict(v) for k, v in self._opencode_providers.items()},
                self._updated_at,
            )

    def save_opencode_providers_raw(self, providers: dict[str, dict[str, Any]]) -> str:
        """Atomically persist non-secret OpenCode provider metadata in `engine_settings.json`."""
        clean_provs: dict[str, dict[str, Any]] = {}
        for pid, pdata in (providers or {}).items():
            if not isinstance(pdata, dict):
                continue
            key = str(pid or "").strip().lower()
            if not key:
                continue
            clean_provs[key] = {
                str(k): v
                for k, v in pdata.items()
                if str(k or "").strip().lower() not in ("api_key", "apikey", "secret", "token")
            }
        with self._lock:
            self._reload_if_changed_locked()
            self._opencode_providers = clean_provs
            self._updated_at = _utc_now_iso()
            self._save_locked()
            return self._updated_at

    def is_enabled(self, eng: str) -> bool:
        key = str(eng or "agy").strip().lower()
        with self._lock:
            self._reload_if_changed_locked()
            cfg = self._engines.get(key)
            return True if cfg is None else bool(cfg.get("enabled", True))

    def set_enabled(self, eng: str, enabled: bool) -> dict[str, Any]:
        key = validate_engine_id(eng)
        st, _ = self.update_settings({key: {"enabled": bool(enabled)}})
        return st

    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            self._reload_if_changed_locked()
            eids = _active_engine_ids()
            return {
                "engines": {e: dict(self._engines.get(e) or _default_engine_entry(e)) for e in eids},
                "updated_at": self._updated_at,
            }

    def update_settings(self, patch: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
        """Update per-engine settings. Returns `(settings_dict, changed_default_modes)`."""
        if not isinstance(patch, dict):
            raise ValueError("配置格式无效")
        raw_engines = patch.get("engines") if isinstance(patch.get("engines"), dict) else patch
        eids = _active_engine_ids()
        changed_modes: dict[str, str] = {}
        with self._lock:
            self._reload_if_changed_locked()
            for eng, updates in raw_engines.items():
                key = str(eng or "").strip().lower()
                if key not in eids or not isinstance(updates, dict):
                    continue
                # Anti-RCE guard: reject any attempt to inject custom CLI commands/binaries via settings.
                bad_keys = [
                    str(k) for k in updates.keys() if str(k or "").strip().lower() in FORBIDDEN_COMMAND_OVERRIDE_KEYS
                ]
                if bad_keys:
                    raise ValueError(
                        f"安全限制：不允许通过配置覆盖引擎可执行命令字段（{', '.join(bad_keys)}）"
                    )
                cur = dict(self._engines.get(key) or _default_engine_entry(key))
                if "enabled" in updates and updates["enabled"] is not None:
                    cur["enabled"] = bool(updates["enabled"])
                if "default_model" in updates and updates["default_model"] is not None:
                    cur["default_model"] = str(updates["default_model"]).strip()[:160]
                if "default_mode" in updates and updates["default_mode"] is not None:
                    mode_s = str(updates["default_mode"]).strip()[:48]
                    if mode_s:
                        cur["default_mode"] = mode_s
                        changed_modes[key] = mode_s
                if "default_effort" in updates and updates["default_effort"] is not None:
                    cur["default_effort"] = str(updates["default_effort"]).strip()[:48]
                if "default_fast" in updates and updates["default_fast"] is not None:
                    cur["default_fast"] = bool(updates["default_fast"])
                if "default_auto_approve" in updates and updates["default_auto_approve"] is not None:
                    cur["default_auto_approve"] = bool(updates["default_auto_approve"])
                if "default_cwd" in updates and updates["default_cwd"] is not None:
                    cur["default_cwd"] = str(updates["default_cwd"]).strip()[:512]
                self._engines[key] = cur
            self._updated_at = _utc_now_iso()
            self._save_locked()
            return self.get_settings(), changed_modes

    def sync_default_modes(self, modes: dict[str, str] | None) -> None:
        """Keep `default_mode` aligned when updated via legacy `/api/preferences`."""
        if not isinstance(modes, dict):
            return
        eids = _active_engine_ids()
        with self._lock:
            self._reload_if_changed_locked()
            changed = False
            for eng, mval in modes.items():
                key = str(eng or "").strip().lower()
                ms = str(mval or "").strip()[:48]
                if key in eids and ms and self._engines[key].get("default_mode") != ms:
                    self._engines[key]["default_mode"] = ms
                    changed = True
            if changed:
                self._updated_at = _utc_now_iso()
                self._save_locked()

    def get_diagnostics(
        self,
        *,
        snapshot: dict[str, Any] | None = None,
        force_probe: bool = False,
    ) -> dict[str, dict[str, Any]]:
        eids = _active_engine_ids()
        now = time.monotonic()
        with self._lock:
            need_probe = force_probe or not self._probe_cache or (now - self._probe_ts) > _PROBE_TTL_SEC
        if need_probe:
            probed: dict[str, dict[str, Any]] = {}
            for e in eids:
                try:
                    probed[e] = _probe_single_cli(e)
                except Exception as exc:
                    probed[e] = {"installed": False, "binary_path": "", "version": "", "error": str(exc)[:200]}
            with self._lock:
                self._probe_cache = probed
                self._probe_ts = time.monotonic()
        with self._lock:
            self._reload_if_changed_locked()
            base = {
                e: dict(self._probe_cache.get(e) or {"installed": False, "binary_path": "", "version": ""})
                for e in eids
            }

        snap = snapshot if isinstance(snapshot, dict) else {}
        snap_engines = snap.get("engines") if isinstance(snap.get("engines"), dict) else {}
        items = snap.get("items") if isinstance(snap.get("items"), list) else []

        # Backward-compatible flat-field fallback for legacy snapshots
        legacy_alive = {
            "agy": bool(snap.get("acp_alive")),
            "codex": bool(snap.get("codex_alive")),
            "opencode": bool(snap.get("opencode_alive")),
            "kiro": bool(snap.get("kiro_alive")),
        }
        legacy_pid = {
            "agy": snap.get("acp_pid"),
            "codex": snap.get("codex_pid"),
            "opencode": snap.get("opencode_pid"),
            "kiro": snap.get("kiro_pid"),
        }
        legacy_models_cnt = {
            "agy": len(snap.get("available_models") or []),
            "codex": len(snap.get("codex_models") or []),
            "opencode": len(snap.get("opencode_models") or []),
            "kiro": len(snap.get("kiro_models") or []),
        }

        for e in eids:
            se = snap_engines.get(e) if isinstance(snap_engines.get(e), dict) else None
            eng_items = [it for it in items if isinstance(it, dict) and str(it.get("source_type") or "").lower() == e]
            running_cnt = sum(
                1 for it in eng_items if it.get("state") == "running" or (it.get("worker") or {}).get("status") == "running"
            )
            active_cnt = sum(1 for it in eng_items if it.get("state") != "hibernated")
            alive = bool(se.get("alive")) if se is not None else bool(legacy_alive.get(e, False))
            pid = se.get("pid") if se is not None else legacy_pid.get(e)
            models_cnt = (
                len(se.get("models") or [])
                if se is not None
                else int(legacy_models_cnt.get(e, 0))
            )
            err = str(se.get("error") or base[e].get("error") or "") if se is not None else str(base[e].get("error") or "")
            spec = engine_spec_for(e)
            base[e].update(
                {
                    "protocol": spec.protocol if spec else "acp",
                    "enabled": self.is_enabled(e),
                    "alive": alive,
                    "pid": pid,
                    "error": err,
                    "total_sessions": len(eng_items),
                    "active_sessions": active_cnt,
                    "running_sessions": running_cnt,
                    "models_count": models_cnt,
                }
            )
        return base

    def get_install_guide(self, engine_id: str, *, lang: str = "zh") -> dict[str, Any]:
        """Return the code-whitelisted official install guide for `engine_id`."""
        return get_engine_install_guide(engine_id, lang=lang)
