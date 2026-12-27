"""Node-wide Language Preference & System Locale Detection for Swarmunity.

Supports three modes persisted in `data/language_config.json`:
- `"auto"` (default): follows the user's system/browser language.
  When a browser client reports its `navigator.language`, that value is used
  (important for headless Linux cloud hosts whose OS locale is `C.UTF-8` / `en_US.UTF-8`
  even when accessed by a Chinese user); otherwise falls back to OS locale detection.
- `"zh"`: force Simplified Chinese UI + Chinese backend system/assistant prompts.
- `"en"`: force English UI + English backend system/assistant prompts.
"""

from __future__ import annotations

import json
import locale
import os
import sys
import threading
from pathlib import Path
from typing import Any

from .config import DATA_DIR, ensure_data_dirs

LANG_CONFIG_FILE = DATA_DIR / "language_config.json"
VALID_MODES = ("auto", "zh", "en")
VALID_LANGS = ("zh", "en")

_lock = threading.RLock()
_cached_cfg: dict[str, str] | None = None
_cached_mtime: float = -1.0


def normalize_lang_code(raw: Any) -> str:
    """Normalize a locale tag (e.g. 'en-US', 'zh-CN', 'zh_TW') into 'zh' or 'en', or '' if unknown."""
    s = str(raw or "").strip().lower().replace("_", "-")
    if not s or s in ("c", "posix", "c.utf-8", "c.utf8"):
        return ""
    if s.startswith("zh"):
        return "zh"
    if s.startswith("en"):
        return "en"
    # Any non-Chinese concrete locale defaults to English for international users
    return "en"


def normalize_mode(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    if s in VALID_MODES:
        return s
    if s.startswith("zh"):
        return "zh"
    if s.startswith("en"):
        return "en"
    return "auto"


def detect_os_lang() -> str:
    """Detect OS UI language ('zh' or 'en') without spawning subprocesses."""
    # 1. Windows native UI language API (most reliable on Windows desktops)
    if sys.platform == "win32":
        try:
            import ctypes

            lang_id = int(ctypes.windll.kernel32.GetUserDefaultUILanguage())
            # Primary language ID 0x04 = LANG_CHINESE (zh-CN, zh-TW, zh-HK, zh-SG, zh-MO)
            return "zh" if (lang_id & 0x3FF) == 0x04 else "en"
        except Exception:
            pass

    # 2. POSIX / macOS environment variables
    for env_key in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        val = (os.environ.get(env_key) or "").strip()
        if not val:
            continue
        # LANGUAGE can be colon-separated (e.g. "zh_CN:en_US")
        first = val.split(":", 1)[0].split(".", 1)[0]
        norm = normalize_lang_code(first)
        if norm:
            return norm

    # 3. Python locale fallback
    try:
        loc, _ = locale.getlocale()
        norm = normalize_lang_code(loc)
        if norm:
            return norm
    except Exception:
        pass

    return "en"


def _read_config_locked(config_file: Path | None = None) -> dict[str, str]:
    global _cached_cfg, _cached_mtime
    target = config_file or LANG_CONFIG_FILE
    use_cache = target == LANG_CONFIG_FILE
    try:
        st_mtime = target.stat().st_mtime if target.exists() else -1.0
    except OSError:
        st_mtime = -1.0

    if use_cache and _cached_cfg is not None and st_mtime == _cached_mtime:
        return dict(_cached_cfg)

    cfg = {"mode": "auto", "browser_lang": ""}
    if target.exists():
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg["mode"] = normalize_mode(raw.get("mode"))
                bl = normalize_lang_code(raw.get("browser_lang"))
                cfg["browser_lang"] = bl
        except Exception:
            pass

    if use_cache:
        _cached_cfg = dict(cfg)
        _cached_mtime = st_mtime
    return cfg


def get_language_config(config_file: Path | None = None) -> dict[str, str]:
    with _lock:
        cfg = _read_config_locked(config_file)
    os_lang = detect_os_lang()
    mode = cfg["mode"]
    browser_lang = cfg["browser_lang"]
    if mode in VALID_LANGS:
        effective = mode
    elif browser_lang in VALID_LANGS:
        effective = browser_lang
    else:
        effective = os_lang
    return {
        "mode": mode,
        "browser_lang": browser_lang,
        "os_lang": os_lang,
        "effective_lang": effective,
    }


def get_effective_lang(config_file: Path | None = None) -> str:
    return get_language_config(config_file)["effective_lang"]


def is_english(config_file: Path | None = None) -> bool:
    return get_effective_lang(config_file) == "en"


def update_language_config(
    *,
    mode: str | None = None,
    browser_lang: str | None = None,
    config_file: Path | None = None,
) -> dict[str, str]:
    global _cached_cfg, _cached_mtime
    target = config_file or LANG_CONFIG_FILE
    with _lock:
        cfg = _read_config_locked(target)
        if mode is not None:
            cfg["mode"] = normalize_mode(mode)
        if browser_lang is not None:
            raw_bl = str(browser_lang).strip()
            cfg["browser_lang"] = normalize_lang_code(raw_bl) if raw_bl else ""
        if target == LANG_CONFIG_FILE:
            ensure_data_dirs()
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, target)
        if target == LANG_CONFIG_FILE:
            _cached_cfg = dict(cfg)
            try:
                _cached_mtime = target.stat().st_mtime
            except OSError:
                _cached_mtime = -1.0
    return get_language_config(target)
