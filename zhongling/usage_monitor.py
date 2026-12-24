"""Cached Usage & Quota Monitor for Zhongling (钟灵).

Zero-token, low-frequency, strictly sanitized usage aggregator:
- `agy`: queries official `agy usage --json` (5h + weekly remaining % and reset times)
- `Codex`: queries configured API provider `/v1/usage` (from `~/.codex/config.toml`
  in memory only — NEVER logs, returns, or persists any bearer token or API key!)

Caching policy:
- Default TTL: 600s (10 minutes) — never polls aggressively in background.
- Manual refresh cooldown: 15s to avoid hammering upstream endpoints.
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
from urllib.parse import urlsplit

import httpx

try:
    import tomllib  # type: ignore[import-not-found]
except Exception:
    tomllib = None  # type: ignore[assignment]


CACHE_TTL_SEC = 600.0
MANUAL_COOLDOWN_SEC = 15.0


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _local_now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _format_reset_in(iso_str: str | None) -> str:
    if not iso_str:
        return ""
    try:
        s = iso_str.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        sec = int((dt - datetime.now(timezone.utc)).total_seconds())
        if sec <= 0:
            return "即将重置"
        days, rem = divmod(sec, 86400)
        hours, rem = divmod(rem, 3600)
        mins = rem // 60
        if days > 0:
            return f"{days}天{hours}小时后"
        if hours > 0:
            return f"{hours}小时{mins}分后"
        return f"{max(1, mins)}分钟后"
    except Exception:
        return ""


def _cache_hit_pct(input_tokens: int, cache_read_tokens: int) -> float:
    denom = max(0, input_tokens) + max(0, cache_read_tokens)
    if denom <= 0:
        return 0.0
    return round((max(0, cache_read_tokens) / denom) * 100.0, 1)


def _fetch_agy_usage() -> dict[str, Any]:
    agy_bin = shutil.which("agy") or shutil.which("agy.exe") or "agy"
    no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            [agy_bin, "usage", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            creationflags=no_win,
        )
    except Exception as exc:
        return {"ok": False, "error": f"调用 agy usage 失败：{exc}", "groups": []}

    raw_out = (proc.stdout or "").strip()
    if proc.returncode != 0 or not raw_out:
        err = (proc.stderr or raw_out or f"exit {proc.returncode}").strip()[:180]
        return {"ok": False, "error": f"agy usage 返回异常：{err}", "groups": []}

    try:
        payload = json.loads(raw_out)
    except Exception as exc:
        return {"ok": False, "error": f"解析 agy usage JSON 失败：{exc}", "groups": []}

    cmd_data = ((payload.get("command") or {}).get("data") or {})
    raw_groups = cmd_data.get("groups") or []
    groups: list[dict[str, Any]] = []
    for g in raw_groups:
        if not isinstance(g, dict):
            continue
        gname = str(g.get("name") or "").strip()
        short_name = "Gemini" if "gemini" in gname.lower() else ("Claude / GPT" if "claude" in gname.lower() else gname)
        buckets: list[dict[str, Any]] = []
        for b in g.get("buckets") or []:
            if not isinstance(b, dict):
                continue
            win = str(b.get("window") or "").strip().lower()
            frac = float(b.get("remaining_fraction") if b.get("remaining_fraction") is not None else 1.0)
            pct = round(max(0.0, min(100.0, frac * 100.0)), 1)
            reset_time = str(b.get("reset_time") or "").strip()
            buckets.append(
                {
                    "id": str(b.get("id") or f"{short_name}-{win}"),
                    "label": "5 小时" if win == "5h" else ("周额度" if win == "weekly" else str(b.get("name") or win)),
                    "window": win,
                    "remaining_pct": pct,
                    "reset_time": reset_time,
                    "reset_in": _format_reset_in(reset_time),
                }
            )
        # Put 5h before weekly for consistent visual reading
        buckets.sort(key=lambda x: 0 if x["window"] == "5h" else 1)
        groups.append(
            {
                "name": gname,
                "short_name": short_name,
                "description": str(g.get("description") or "").strip(),
                "buckets": buckets,
            }
        )

    return {"ok": True, "error": "", "groups": groups}


def _read_codex_provider_creds() -> tuple[str, str, str]:
    """Read (provider_display_name, base_url, bearer_token) strictly in memory."""
    codex_dir = Path.home() / ".codex"
    cfg_path = codex_dir / "config.toml"
    base_url = ""
    token = ""
    provider_name = ""

    if cfg_path.is_file():
        raw_toml = cfg_path.read_text(encoding="utf-8", errors="replace")
        if tomllib is not None:
            try:
                cfg = tomllib.loads(raw_toml)
                mp_key = str(cfg.get("model_provider") or "").strip()
                providers = cfg.get("model_providers") or {}
                mp = providers.get(mp_key) if (mp_key and isinstance(providers, dict)) else None
                if isinstance(mp, dict):
                    base_url = str(mp.get("base_url") or "").strip().rstrip("/")
                    token = str(mp.get("experimental_bearer_token") or "").strip()
                    provider_name = str(mp.get("name") or mp_key or "").strip()
            except Exception:
                pass
        else:
            # Zero-dependency section parser for Python 3.10
            m_mp = re.search(r'(?m)^\s*model_provider\s*=\s*["\']([^"\']+)["\']', raw_toml)
            mp_key = m_mp.group(1).strip() if m_mp else ""
            if mp_key:
                sec_header = f"[model_providers.{mp_key}]"
                in_sec = False
                sec_kv: dict[str, str] = {}
                for line in raw_toml.splitlines():
                    s = line.strip()
                    if not s or s.startswith("#"):
                        continue
                    if s.startswith("["):
                        in_sec = s == sec_header
                        continue
                    if in_sec and "=" in s:
                        k, v = s.split("=", 1)
                        v = v.strip()
                        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                            v = v[1:-1]
                        sec_kv[k.strip()] = v
                base_url = sec_kv.get("base_url", "").strip().rstrip("/")
                token = sec_kv.get("experimental_bearer_token", "").strip()
                provider_name = sec_kv.get("name", mp_key).strip()

    if not token:
        auth_path = codex_dir / "auth.json"
        if auth_path.is_file():
            try:
                auth = json.loads(auth_path.read_text(encoding="utf-8", errors="replace"))
                token = str(auth.get("OPENAI_API_KEY") or "").strip()
            except Exception:
                pass

    return provider_name, base_url, token


def _build_codex_usage_url(base_url: str) -> str:
    """Normalize Codex provider base_url to a single `/v1/usage` URL."""
    clean = str(base_url or "").strip().rstrip("/")
    if not clean:
        return ""
    path_low = urlsplit(clean).path.rstrip("/").lower()
    if path_low.endswith("/v1/usage"):
        return clean
    if path_low.endswith("/v1"):
        return f"{clean}/usage"
    return f"{clean}/v1/usage"


def _fetch_codex_usage() -> dict[str, Any]:
    provider_name, base_url, token = _read_codex_provider_creds()
    if not base_url or not token:
        return {
            "ok": False,
            "error": "未检测到 Codex 自定义 API Provider（仅支持带 /v1/usage 的中转或官方订阅）",
            "provider": provider_name,
        }

    usage_url = _build_codex_usage_url(base_url)
    try:
        with httpx.Client(trust_env=False, timeout=10.0, follow_redirects=True) as client:
            r = client.get(usage_url, headers={"Authorization": f"Bearer {token}"})
        if r.status_code != 200:
            return {
                "ok": False,
                "error": f"{provider_name or 'Codex API'} /v1/usage 返回 HTTP {r.status_code}",
                "provider": provider_name,
            }
        data = r.json()
    except Exception as exc:
        return {"ok": False, "error": f"查询 Codex 余额失败：{exc}", "provider": provider_name}

    grp = data.get("group") if isinstance(data.get("group"), dict) else {}
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    today_raw = usage.get("today") if isinstance(usage.get("today"), dict) else {}
    total_raw = usage.get("total") if isinstance(usage.get("total"), dict) else {}

    def _norm_bucket(raw: dict[str, Any]) -> dict[str, Any]:
        inp = int(raw.get("input_tokens") or 0)
        cread = int(raw.get("cache_read_tokens") or 0)
        out = int(raw.get("output_tokens") or 0)
        tot = int(raw.get("total_tokens") or (inp + cread + out))
        return {
            "actual_cost": round(float(raw.get("actual_cost") or 0.0), 4),
            "cost": round(float(raw.get("cost") or 0.0), 4),
            "requests": int(raw.get("requests") or 0),
            "input_tokens": inp,
            "output_tokens": out,
            "cache_read_tokens": cread,
            "total_tokens": tot,
            "cache_hit_pct": _cache_hit_pct(inp, cread),
        }

    daily_out: list[dict[str, Any]] = []
    for d in (data.get("daily_usage") or [])[-14:]:
        if not isinstance(d, dict):
            continue
        nb = _norm_bucket(d)
        nb["date"] = str(d.get("date") or "")
        daily_out.append(nb)

    models_out: list[dict[str, Any]] = []
    for m in (data.get("model_stats") or [])[:12]:
        if not isinstance(m, dict):
            continue
        nb = _norm_bucket(m)
        nb["model"] = str(m.get("model") or "unknown")
        models_out.append(nb)
    models_out.sort(key=lambda x: x["actual_cost"], reverse=True)

    bal = data.get("remaining")
    if bal is None:
        bal = data.get("balance")
    balance_val = round(float(bal or 0.0), 4) if bal is not None else None

    return {
        "ok": True,
        "error": "",
        "provider": provider_name or base_url.replace("https://", "").replace("http://", ""),
        "group_name": str(grp.get("name") or "").strip(),
        "plan_name": str(data.get("planName") or "钱包余额").strip(),
        "rate_multiplier": grp.get("effective_rate_multiplier") or grp.get("rate_multiplier"),
        "balance": balance_val,
        "unit": str(data.get("unit") or "USD").strip(),
        "today": _norm_bucket(today_raw),
        "total": _norm_bucket(total_raw),
        "daily": daily_out,
        "models": models_out,
    }


def _build_summary(agy: dict[str, Any], codex: dict[str, Any]) -> dict[str, Any]:
    gem_5h: int | None = None
    gem_wk: int | None = None
    cl_5h: int | None = None
    cl_wk: int | None = None
    low_reasons: list[str] = []

    if agy.get("ok"):
        for g in agy.get("groups") or []:
            sname = str(g.get("short_name") or "").lower()
            for b in g.get("buckets") or []:
                pct = float(b.get("remaining_pct") if b.get("remaining_pct") is not None else 100.0)
                pct_i = int(round(pct))
                win = b.get("window")
                if "gemini" in sname:
                    if win == "5h":
                        gem_5h = pct_i
                    elif win == "weekly":
                        gem_wk = pct_i
                elif "claude" in sname:
                    if win == "5h":
                        cl_5h = pct_i
                    elif win == "weekly":
                        cl_wk = pct_i
                if pct < 20.0:
                    low_reasons.append(f"{g.get('short_name')} {b.get('label')} 仅剩 {pct_i}%")

    codex_bal = codex.get("balance") if codex.get("ok") else None
    codex_today = (codex.get("today") or {}).get("actual_cost") if codex.get("ok") else None
    if codex_bal is not None and float(codex_bal) < 5.0:
        low_reasons.append(f"Codex 余额仅剩 ${float(codex_bal):.2f}")

    return {
        "gemini_5h_pct": gem_5h,
        "gemini_weekly_pct": gem_wk,
        "claude_5h_pct": cl_5h,
        "claude_weekly_pct": cl_wk,
        "codex_balance": round(float(codex_bal), 2) if codex_bal is not None else None,
        "codex_today_cost": round(float(codex_today), 2) if codex_today is not None else None,
        "low_alert": bool(low_reasons),
        "low_reason": "；".join(low_reasons),
    }


class UsageMonitor:
    def __init__(self, ttl_sec: float = CACHE_TTL_SEC, cooldown_sec: float = MANUAL_COOLDOWN_SEC) -> None:
        self._ttl_sec = ttl_sec
        self._cooldown_sec = cooldown_sec
        self._lock = threading.Lock()
        self._cache: dict[str, Any] | None = None
        self._last_fetch_mono: float = 0.0
        self._inflight_evt: threading.Event | None = None

    def get_usage(self, force: bool = False) -> dict[str, Any]:
        now_m = time.monotonic()
        with self._lock:
            age = now_m - self._last_fetch_mono if self._cache is not None else 999999.0
            # Respect cache TTL on normal GET, and respect cooldown even on force refresh
            if self._cache is not None:
                if not force and age < self._ttl_sec:
                    return {**self._cache, "cached": True, "cache_age_sec": int(age)}
                if force and age < self._cooldown_sec:
                    return {
                        **self._cache,
                        "cached": True,
                        "cache_age_sec": int(age),
                        "cooldown_remaining_sec": int(self._cooldown_sec - age) + 1,
                    }
            if self._inflight_evt is not None:
                evt = self._inflight_evt
                waiter = True
            else:
                evt = threading.Event()
                self._inflight_evt = evt
                waiter = False

        if waiter:
            evt.wait(timeout=18.0)
            with self._lock:
                if self._cache is not None:
                    age2 = time.monotonic() - self._last_fetch_mono
                    return {**self._cache, "cached": True, "cache_age_sec": int(age2)}

        try:
            # Fetch agy and Codex in parallel threads so total latency is max(t1, t2)
            res_holder: dict[str, Any] = {}
            t1 = threading.Thread(target=lambda: res_holder.__setitem__("agy", _fetch_agy_usage()), daemon=True)
            t2 = threading.Thread(target=lambda: res_holder.__setitem__("codex", _fetch_codex_usage()), daemon=True)
            t1.start()
            t2.start()
            t1.join(timeout=16.0)
            t2.join(timeout=12.0)

            agy = res_holder.get("agy") or {"ok": False, "error": "查询超时", "groups": []}
            codex = res_holder.get("codex") or {"ok": False, "error": "查询超时"}

            snap = {
                "fetched_at": _utc_now_iso(),
                "fetched_local": _local_now_str(),
                "cache_ttl_sec": int(self._ttl_sec),
                "agy": agy,
                "codex": codex,
                "summary": _build_summary(agy, codex),
            }
            with self._lock:
                self._cache = snap
                self._last_fetch_mono = time.monotonic()
            return {**snap, "cached": False, "cache_age_sec": 0}
        finally:
            with self._lock:
                if self._inflight_evt is not None:
                    self._inflight_evt.set()
                    self._inflight_evt = None
