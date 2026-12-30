"""Per-engine settings and CLI diagnostics for Swarmunity (3721-side).

Persists rich per-engine defaults (`agy`, `codex`, `opencode`, `kiro`) in
`data/engine_settings.json` without requiring a 3722 Daemon restart, and probes
installed CLI paths / versions with short non-blocking caching.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import DATA_DIR, ensure_data_dirs

ENGINE_IDS = ("agy", "codex", "opencode", "kiro")
ENGINE_SETTINGS_FILE = DATA_DIR / "engine_settings.json"

_CLI_BINARIES: dict[str, tuple[str, ...]] = {
    "agy": ("agy",),
    "codex": ("codex",),
    "opencode": ("opencode",),
    "kiro": ("kiro-cli", "kiro"),
}

_DEFAULT_MODES: dict[str, str] = {
    "agy": "auto",
    "codex": "auto",
    "opencode": "build",
    "kiro": "vibe",
}

_PROBE_TTL_SEC = 300.0
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _default_engine_entry(eng: str) -> dict[str, Any]:
    return {
        "enabled": True,
        "default_model": "",
        "default_mode": _DEFAULT_MODES.get(eng, "auto"),
        "default_effort": "",
        "default_fast": False,
        "default_auto_approve": True,
        "default_cwd": "",
    }


def _probe_single_cli(eng: str) -> dict[str, Any]:
    bins = _CLI_BINARIES.get(eng, ())
    resolved = ""
    for candidate in bins:
        found = shutil.which(candidate)
        if found:
            resolved = found
            break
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


class EngineSettingsManager:
    """Stores per-engine defaults in `data/engine_settings.json` and caches CLI diagnostics."""

    def __init__(self, settings_file: Path | None = None) -> None:
        self._file = settings_file or ENGINE_SETTINGS_FILE
        self._lock = threading.RLock()
        self._engines: dict[str, dict[str, Any]] = {e: _default_engine_entry(e) for e in ENGINE_IDS}
        self._updated_at: str = ""
        self._probe_cache: dict[str, dict[str, Any]] = {}
        self._probe_ts: float = 0.0
        self._load()

    def _load(self) -> None:
        with self._lock:
            self._engines = {e: _default_engine_entry(e) for e in ENGINE_IDS}
            if not self._file.is_file():
                return
            try:
                raw = json.loads(self._file.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    return
                raw_engs = raw.get("engines") if isinstance(raw.get("engines"), dict) else {}
                for e in ENGINE_IDS:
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
                self._updated_at = str(raw.get("updated_at") or "")
            except Exception:
                pass

    def _save_locked(self) -> None:
        ensure_data_dirs()
        self._file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "engines": self._engines,
            "updated_at": self._updated_at,
        }
        tmp = self._file.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self._file)

    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            return {
                "engines": {e: dict(self._engines[e]) for e in ENGINE_IDS},
                "updated_at": self._updated_at,
            }

    def update_settings(self, patch: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
        """Update per-engine settings. Returns `(settings_dict, changed_default_modes)`."""
        if not isinstance(patch, dict):
            raise ValueError("配置格式无效")
        raw_engines = patch.get("engines") if isinstance(patch.get("engines"), dict) else patch
        changed_modes: dict[str, str] = {}
        with self._lock:
            for eng, updates in raw_engines.items():
                key = str(eng or "").strip().lower()
                if key not in ENGINE_IDS or not isinstance(updates, dict):
                    continue
                cur = dict(self._engines[key])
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
        with self._lock:
            changed = False
            for eng, mval in modes.items():
                key = str(eng or "").strip().lower()
                ms = str(mval or "").strip()[:48]
                if key in ENGINE_IDS and ms and self._engines[key].get("default_mode") != ms:
                    self._engines[key]["default_mode"] = ms
                    changed = True
            if changed:
                self._updated_at = _utc_now_iso()
                self._save_locked()

    def get_diagnostics(self, *, snapshot: dict[str, Any] | None = None, force_probe: bool = False) -> dict[str, dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            need_probe = force_probe or not self._probe_cache or (now - self._probe_ts) > _PROBE_TTL_SEC
        if need_probe:
            probed = {e: _probe_single_cli(e) for e in ENGINE_IDS}
            with self._lock:
                self._probe_cache = probed
                self._probe_ts = time.monotonic()
        with self._lock:
            base = {e: dict(self._probe_cache.get(e) or {"installed": False, "binary_path": "", "version": ""}) for e in ENGINE_IDS}

        snap = snapshot if isinstance(snapshot, dict) else {}
        items = snap.get("items") if isinstance(snap.get("items"), list) else []

        alive_map = {
            "agy": bool(snap.get("acp_alive")),
            "codex": bool(snap.get("codex_alive")),
            "opencode": bool(snap.get("opencode_alive")),
            "kiro": bool(snap.get("kiro_alive")),
        }
        pid_map = {
            "agy": snap.get("acp_pid"),
            "codex": snap.get("codex_pid"),
            "opencode": snap.get("opencode_pid"),
            "kiro": snap.get("kiro_pid"),
        }
        models_count_map = {
            "agy": len(snap.get("available_models") or []),
            "codex": len(snap.get("codex_models") or []),
            "opencode": len(snap.get("opencode_models") or []),
            "kiro": len(snap.get("kiro_models") or []),
        }

        for e in ENGINE_IDS:
            eng_items = [it for it in items if isinstance(it, dict) and str(it.get("source_type") or "").lower() == e]
            running_cnt = sum(
                1 for it in eng_items if it.get("state") == "running" or (it.get("worker") or {}).get("status") == "running"
            )
            active_cnt = sum(1 for it in eng_items if it.get("state") != "hibernated")
            base[e].update(
                {
                    "alive": alive_map[e],
                    "pid": pid_map[e],
                    "total_sessions": len(eng_items),
                    "active_sessions": active_cnt,
                    "running_sessions": running_cnt,
                    "models_count": models_count_map[e],
                }
            )
        return base
