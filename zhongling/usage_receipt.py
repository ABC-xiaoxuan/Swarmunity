"""Local Zero-Token Cross-Engine Token Usage Receipt Aggregator for Swarmunity.

Read-only local log aggregator across all three Swarmunity engines:
- `agy`: `~/.gemini/antigravity-cli/brain/*/.system_generated/logs/transcript.jsonl`
  (honors `AGY_APP_DATA_DIR` and `ZHONGLING_AGY_HOME`, cross-platform macOS/Windows/Linux)
- `Codex`: `~/.codex/sessions/YYYY/MM/DD/*.jsonl` (deduplicates cumulative `total_token_usage`)
- `OpenCode`: `~/.local/share/opencode/opencode.db` (strict SQLite read-only URI `?mode=ro`)

Zero extra LLM tokens, zero network calls, 60s in-memory TTL cache, and graceful
per-source degradation (missing or locked files never raise HTTP 500).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import getpass
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import threading
import time
from typing import Any
import unicodedata
from urllib.parse import quote

from .config import AGY_BRAIN_DIR, BASE_DIR, DATA_DIR

RECEIPT_CACHE_TTL_SEC = 60.0

# Public API list-price estimates in USD per 1M tokens:
# (uncached_input, cache_read, output, cache_write)
_MODEL_PRICE_RULES: list[tuple[re.Pattern[str], tuple[float, float, float, float]]] = [
    # Gemini Pro / Neon / Orchestrator
    (re.compile(r"(neon|orchestrator|gemini.*pro)", re.I), (1.25, 0.3125, 10.00, 1.25)),
    # Gemini Flash / Carbon / Hydrogen / Lite
    (re.compile(r"(carbon|hydrogen|flash|gemini.*lite)", re.I), (0.30, 0.075, 2.50, 0.30)),
    # Claude Opus 4.5 / 4.6 / 5.x
    (re.compile(r"claude.*opus.*(4[._-]?[56]|5)", re.I), (5.00, 0.50, 25.00, 6.25)),
    # Claude Opus (legacy)
    (re.compile(r"claude.*opus|\bopus\b", re.I), (15.00, 1.50, 75.00, 18.75)),
    # Claude Sonnet
    (re.compile(r"claude.*sonnet|\bsonnet\b", re.I), (3.00, 0.30, 15.00, 3.75)),
    # Claude Haiku
    (re.compile(r"claude.*haiku|\bhaiku\b", re.I), (0.80, 0.08, 4.00, 1.00)),
    # OpenAI Mini / Nano / o4-mini
    (re.compile(r"(gpt-?5.*mini|gpt-?4o-?mini|o[134]-?mini|nano)", re.I), (0.25, 0.025, 2.00, 0.25)),
    # OpenAI GPT-5 / GPT-6 / Codex / o3
    (re.compile(r"(codex|gpt-?5|gpt-?6|gpt-?4\.1|gpt-?4o|\bo3\b)", re.I), (2.50, 0.25, 10.00, 2.50)),
    # DeepSeek
    (re.compile(r"deepseek.*(r1|reasoner)", re.I), (0.55, 0.14, 2.19, 0.55)),
    (re.compile(r"deepseek", re.I), (0.27, 0.07, 1.10, 0.27)),
    # GLM / Zhipu
    (re.compile(r"\bglm", re.I), (0.60, 0.12, 2.20, 0.60)),
    # Qwen / Kimi / MiniMax
    (re.compile(r"(qwen|kimi|minimax)", re.I), (0.50, 0.10, 2.00, 0.50)),
]
_DEFAULT_PRICE = (1.50, 0.30, 6.00, 1.50)

_RANGE_LABELS: dict[str, str] = {
    "today": "今日",
    "7d": "近 7 天",
    "30d": "近 30 天",
    "session": "单会话",
}


def get_model_pricing(model: str) -> tuple[float, float, float, float]:
    """Return estimated official API list pricing (in, cache_read, out, cache_write) per 1M tokens."""
    clean = str(model or "").strip()
    if clean:
        for pat, rates in _MODEL_PRICE_RULES:
            if pat.search(clean):
                return rates
    return _DEFAULT_PRICE


def estimate_token_value(
    input_tokens: int,
    cache_read_tokens: int,
    output_tokens: int,
    cache_write_tokens: int,
    model: str,
) -> tuple[float, float]:
    """Return (estimated_api_value_usd, cache_saved_usd) based on official API list prices."""
    p_in, p_cread, p_out, p_cwrite = get_model_pricing(model)
    inp = max(0, int(input_tokens))
    cread = max(0, int(cache_read_tokens))
    out = max(0, int(output_tokens))
    cwrite = max(0, int(cache_write_tokens))

    est_usd = (inp * p_in + cread * p_cread + cwrite * p_cwrite + out * p_out) / 1_000_000.0
    saved_usd = max(0.0, (cread * max(0.0, p_in - p_cread)) / 1_000_000.0)
    return est_usd, saved_usd


def format_model_label(engine: str, model: str) -> str:
    """Format a compact, readable model label for the receipt."""
    raw = str(model or "").strip()
    if not raw:
        return {"agy": "Gemini", "codex": "Codex", "opencode": "OpenCode"}.get(engine, "Unknown")
    low = raw.lower()
    if engine == "agy":
        m = re.match(r"^gemini-(\d+(?:\.\d+)?)-([a-z]+)-([a-z]+)$", low)
        if m:
            tier = m.group(2).capitalize()
            effort = m.group(3).upper() if m.group(3) == "xhigh" else m.group(3).capitalize()
            return f"Gemini {tier} ({effort})"
        m2 = re.match(r"^claude-([a-z]+)-(\d+)-(\d+)-([a-z]+)$", low)
        if m2:
            return f"Claude {m2.group(1).capitalize()} {m2.group(2)}.{m2.group(3)} ({m2.group(4).capitalize()})"
        return raw
    if engine == "codex":
        short = raw.split("/", 1)[-1] if "/" in raw else raw
        if short.lower().startswith("gpt-"):
            short = "GPT-" + short[4:]
        return f"Codex / {short}"
    if engine == "opencode":
        short = raw.split("/", 1)[-1] if "/" in raw else raw
        return f"OpenCode / {short}"
    return raw


def format_tokens_short(n: int | float) -> str:
    v = max(0.0, float(n or 0))
    if v >= 1_000_000_000:
        return f"{v / 1_000_000_000:.2f}B"
    if v >= 1_000_000:
        return f"{v / 1_000_000:.2f}M" if v < 10_000_000 else f"{v / 1_000_000:.1f}M"
    if v >= 1_000:
        return f"{v / 1_000:.1f}K"
    return str(int(round(v)))


def _parse_iso_dt(raw: Any) -> datetime | None:
    if not raw:
        return None
    if isinstance(raw, (int, float)):
        ts = float(raw)
        if ts > 1e12:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except Exception:
            return None
    s = str(raw).strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _resolve_time_window(range_key: str, now_local: datetime | None = None) -> tuple[datetime | None, datetime]:
    now = now_local or datetime.now().astimezone()
    end_utc = now.astimezone(timezone.utc)
    rk = (range_key or "today").strip().lower()
    if rk == "session":
        return None, end_utc
    if rk == "7d":
        start_local = (now - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
        return start_local.astimezone(timezone.utc), end_utc
    if rk == "30d":
        start_local = (now - timedelta(days=29)).replace(hour=0, minute=0, second=0, microsecond=0)
        return start_local.astimezone(timezone.utc), end_utc
    # default: today
    start_local = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return start_local.astimezone(timezone.utc), end_utc


def resolve_agy_brain_dir(override: Path | str | None = None) -> Path:
    if override is not None:
        return Path(override)
    app_data = os.environ.get("AGY_APP_DATA_DIR", "").strip()
    if app_data:
        p = Path(app_data).expanduser()
        return p if p.name == "brain" else (p / "brain")
    return AGY_BRAIN_DIR


def resolve_codex_sessions_dir(override: Path | str | None = None) -> Path:
    if override is not None:
        return Path(override)
    codex_home = os.environ.get("CODEX_HOME", "").strip()
    if codex_home:
        return Path(codex_home).expanduser() / "sessions"
    return Path.home() / ".codex" / "sessions"


def resolve_opencode_db_path(override: Path | str | None = None) -> Path:
    if override is not None:
        return Path(override)
    env_db = os.environ.get("OPENCODE_DB_PATH", "").strip()
    if env_db:
        return Path(env_db).expanduser()
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    if xdg:
        cand = Path(xdg).expanduser() / "opencode" / "opencode.db"
        if cand.is_file():
            return cand
    home_default = Path.home() / ".local" / "share" / "opencode" / "opencode.db"
    if home_default.is_file() or os.name != "nt":
        return home_default
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app:
        win_cand = Path(local_app) / "opencode" / "opencode.db"
        if win_cand.is_file():
            return win_cand
    return home_default


def _resolve_node_name() -> str:
    for p in (DATA_DIR / "relay.json", BASE_DIR / "relay.json"):
        if p.is_file():
            try:
                cfg = json.loads(p.read_text(encoding="utf-8", errors="replace"))
                nid = str(cfg.get("node_id") or "").strip()
                if nid:
                    return nid
            except Exception:
                pass
    try:
        user = getpass.getuser().strip()
        if user:
            return user
    except Exception:
        pass
    return socket.gethostname() or "local"


@dataclass
class _ModelBucket:
    engine: str
    model: str
    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    turns: int = 0
    tool_calls: int = 0
    files_read: int = 0
    reported_cost_usd: float = 0.0
    sessions: set[str] = field(default_factory=set)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.cache_read_tokens + self.cache_write_tokens + self.output_tokens


@dataclass
class _ScanAccum:
    buckets: dict[tuple[str, str], _ModelBucket] = field(default_factory=dict)
    sessions_seen: set[str] = field(default_factory=set)
    session_titles: dict[str, str] = field(default_factory=dict)
    session_engines: dict[str, str] = field(default_factory=dict)
    min_dt: datetime | None = None
    max_dt: datetime | None = None
    peak_context_tokens: int = 0
    peak_context_pct: int = 0
    source_status: dict[str, dict[str, Any]] = field(default_factory=dict)

    def get_bucket(self, engine: str, model: str) -> _ModelBucket:
        clean_m = str(model or "").strip() or f"{engine}-default"
        key = (engine, clean_m)
        b = self.buckets.get(key)
        if b is None:
            b = _ModelBucket(engine=engine, model=clean_m)
            self.buckets[key] = b
        return b

    def record_dt(self, dt: datetime | None) -> None:
        if dt is None:
            return
        if self.min_dt is None or dt < self.min_dt:
            self.min_dt = dt
        if self.max_dt is None or dt > self.max_dt:
            self.max_dt = dt


def _scan_agy(
    acc: _ScanAccum,
    brain_dir: Path,
    start_dt: datetime | None,
    end_dt: datetime,
    session_id: str = "",
) -> None:
    if not brain_dir.is_dir():
        acc.source_status["agy"] = {"ok": False, "reason": "未找到 agy 本地目录"}
        return

    start_ts = start_dt.timestamp() if start_dt is not None else 0.0
    target_sid = session_id.strip()
    candidates: list[tuple[str, Path]] = []

    try:
        if target_sid:
            tf = brain_dir / target_sid / ".system_generated" / "logs" / "transcript.jsonl"
            if tf.is_file():
                candidates.append((target_sid, tf))
        else:
            for entry in brain_dir.iterdir():
                if not entry.is_dir():
                    continue
                tf = entry / ".system_generated" / "logs" / "transcript.jsonl"
                try:
                    st = tf.stat()
                except OSError:
                    continue
                # Fast mtime pre-filter (with 60s safety margin)
                if start_ts > 0 and st.st_mtime < (start_ts - 60.0):
                    continue
                candidates.append((entry.name, tf))
    except Exception as exc:
        acc.source_status["agy"] = {"ok": False, "reason": f"扫描 agy 目录失败: {exc}"}
        return

    scanned_files = 0
    for sid, tf in candidates:
        scanned_files += 1
        try:
            with tf.open("r", encoding="utf-8", errors="replace") as fh:
                for raw_line in fh:
                    line = raw_line.strip()
                    if not line or not line.startswith("{"):
                        continue
                    # Quick substring pre-check before JSON parse
                    if (
                        '"input_tokens"' not in line
                        and '"output_tokens"' not in line
                        and '"cache_read_tokens"' not in line
                        and '"tool_calls"' not in line
                    ):
                        continue
                    try:
                        d = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(d, dict):
                        continue

                    dt = _parse_iso_dt(d.get("created_at") or d.get("timestamp"))
                    if start_dt is not None and dt is not None and dt < start_dt:
                        continue
                    if dt is not None and dt > end_dt:
                        continue

                    inp = int(d.get("input_tokens") or 0)
                    cread = int(d.get("cache_read_tokens") or 0)
                    cwrite = int(d.get("cache_write_tokens") or 0)
                    out = int(d.get("output_tokens") or 0)
                    tool_calls = d.get("tool_calls")
                    tc_count = len(tool_calls) if isinstance(tool_calls, list) else 0
                    files_read = 0
                    if isinstance(tool_calls, list):
                        for tc in tool_calls:
                            tname = str((tc.get("name") or tc.get("tool") or "") if isinstance(tc, dict) else tc).lower()
                            if "read" in tname or "view" in tname:
                                files_read += 1

                    if inp <= 0 and cread <= 0 and out <= 0 and cwrite <= 0 and tc_count <= 0:
                        continue

                    model = str(d.get("model") or "gemini-default").strip()
                    b = acc.get_bucket("agy", model)
                    b.input_tokens += max(0, inp)
                    b.cache_read_tokens += max(0, cread)
                    b.cache_write_tokens += max(0, cwrite)
                    b.output_tokens += max(0, out)
                    if inp > 0 or cread > 0 or out > 0:
                        b.turns += 1
                    b.tool_calls += tc_count
                    b.files_read += files_read
                    b.sessions.add(sid)
                    acc.sessions_seen.add(f"agy:{sid}")
                    acc.session_engines[sid] = "agy"
                    acc.record_dt(dt)
                    ctx_step = max(0, inp) + max(0, cread)
                    if ctx_step > acc.peak_context_tokens:
                        acc.peak_context_tokens = ctx_step
        except Exception:
            continue

    acc.source_status["agy"] = {"ok": True, "files": scanned_files}


def _iter_codex_session_files(
    sessions_dir: Path,
    start_dt: datetime | None,
    session_id: str = "",
) -> list[Path]:
    if not sessions_dir.is_dir():
        return []
    start_ts = start_dt.timestamp() if start_dt is not None else 0.0
    # Date directory floor (include 1 day earlier for UTC/local timezone boundary)
    min_date_str = ""
    if start_dt is not None and not session_id:
        min_date_str = (start_dt - timedelta(days=1)).strftime("%Y/%m/%d")

    out: list[Path] = []
    target_sid = session_id.strip()
    try:
        for year_dir in sessions_dir.iterdir():
            if not year_dir.is_dir():
                if year_dir.suffix == ".jsonl":
                    if target_sid and target_sid not in year_dir.name:
                        continue
                    try:
                        if start_ts > 0 and year_dir.stat().st_mtime < (start_ts - 60.0):
                            continue
                    except OSError:
                        continue
                    out.append(year_dir)
                continue
            if not year_dir.name.isdigit():
                continue
            for month_dir in year_dir.iterdir():
                if not month_dir.is_dir() or not month_dir.name.isdigit():
                    continue
                for day_dir in month_dir.iterdir():
                    if not day_dir.is_dir() or not day_dir.name.isdigit():
                        continue
                    day_key = f"{year_dir.name}/{month_dir.name.zfill(2)}/{day_dir.name.zfill(2)}"
                    if min_date_str and day_key < min_date_str:
                        # Still check mtime on day_dir in case a long-running session was updated today
                        try:
                            if day_dir.stat().st_mtime < (start_ts - 60.0):
                                continue
                        except OSError:
                            continue
                    for jf in day_dir.iterdir():
                        if jf.suffix != ".jsonl" or not jf.is_file():
                            continue
                        if target_sid and target_sid not in jf.name:
                            continue
                        try:
                            if start_ts > 0 and jf.stat().st_mtime < (start_ts - 60.0):
                                continue
                        except OSError:
                            continue
                        out.append(jf)
    except Exception:
        return out
    return out


def _scan_codex(
    acc: _ScanAccum,
    sessions_dir: Path,
    start_dt: datetime | None,
    end_dt: datetime,
    session_id: str = "",
) -> None:
    if not sessions_dir.is_dir():
        acc.source_status["codex"] = {"ok": False, "reason": "未找到 Codex 本地会话目录"}
        return

    files = _iter_codex_session_files(sessions_dir, start_dt, session_id=session_id)
    scanned_files = 0
    for jf in files:
        scanned_files += 1
        sid = jf.stem
        cur_model = "codex-default"
        prev_total: tuple[int, int, int, int, int] | None = None
        pending_tools = 0
        pending_reads = 0

        try:
            with jf.open("r", encoding="utf-8", errors="replace") as fh:
                for raw_line in fh:
                    line = raw_line.strip()
                    if not line or not line.startswith("{"):
                        continue
                    # Fast substring pre-check for relevant Codex event lines
                    if (
                        '"token_count"' not in line
                        and '"session_meta"' not in line
                        and '"turn_context"' not in line
                        and '"world_state"' not in line
                        and '"function_call"' not in line
                        and '"custom_tool_call"' not in line
                        and '"web_search_call"' not in line
                    ):
                        continue
                    try:
                        d = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(d, dict):
                        continue

                    etype = str(d.get("type") or "")
                    payload = d.get("payload") or {}
                    if not isinstance(payload, dict):
                        continue

                    if etype == "session_meta":
                        meta_sid = str(payload.get("session_id") or payload.get("id") or "").strip()
                        if meta_sid:
                            sid = meta_sid
                        if session_id and session_id.strip() and sid != session_id.strip():
                            break
                        continue

                    if etype == "turn_context":
                        m = str(payload.get("model") or "").strip()
                        if m:
                            cur_model = m
                        continue

                    if etype == "world_state":
                        cm = ((payload.get("state") or {}).get("collaboration_mode") or {})
                        if isinstance(cm, dict):
                            m = str(cm.get("model") or "").strip()
                            if m:
                                cur_model = m
                        continue

                    dt = _parse_iso_dt(d.get("timestamp") or payload.get("timestamp"))
                    in_window = True
                    if start_dt is not None and dt is not None and dt < start_dt:
                        in_window = False
                    if dt is not None and dt > end_dt:
                        in_window = False

                    if etype == "response_item":
                        ptype = str(payload.get("type") or "")
                        if ptype in ("function_call", "custom_tool_call", "web_search_call") and in_window:
                            pending_tools += 1
                            cname = str(payload.get("name") or "").lower()
                            if "read" in cname or "cat" in cname or "view" in cname:
                                pending_reads += 1
                        continue

                    if etype == "event_msg" and payload.get("type") == "token_count":
                        info = payload.get("info")
                        if not isinstance(info, dict):
                            continue
                        tot = info.get("total_token_usage")
                        last = info.get("last_token_usage")

                        delta_in_total = 0
                        delta_cached = 0
                        delta_cwrite = 0
                        delta_out = 0
                        delta_reason = 0

                        if isinstance(tot, dict):
                            cur_tot = (
                                int(tot.get("input_tokens") or 0),
                                int(tot.get("cached_input_tokens") or 0),
                                int(tot.get("cache_write_input_tokens") or 0),
                                int(tot.get("output_tokens") or 0),
                                int(tot.get("reasoning_output_tokens") or 0),
                            )
                            if prev_total == cur_tot:
                                # Duplicate snapshot emitted by Codex for same turn -> skip!
                                continue
                            if prev_total is not None and all(cur_tot[i] >= prev_total[i] for i in range(5)):
                                delta_in_total = cur_tot[0] - prev_total[0]
                                delta_cached = cur_tot[1] - prev_total[1]
                                delta_cwrite = cur_tot[2] - prev_total[2]
                                delta_out = cur_tot[3] - prev_total[3]
                                delta_reason = cur_tot[4] - prev_total[4]
                            elif isinstance(last, dict):
                                delta_in_total = int(last.get("input_tokens") or 0)
                                delta_cached = int(last.get("cached_input_tokens") or 0)
                                delta_cwrite = int(last.get("cache_write_input_tokens") or 0)
                                delta_out = int(last.get("output_tokens") or 0)
                                delta_reason = int(last.get("reasoning_output_tokens") or 0)
                            else:
                                delta_in_total, delta_cached, delta_cwrite, delta_out, delta_reason = cur_tot
                            prev_total = cur_tot
                        elif isinstance(last, dict):
                            delta_in_total = int(last.get("input_tokens") or 0)
                            delta_cached = int(last.get("cached_input_tokens") or 0)
                            delta_cwrite = int(last.get("cache_write_input_tokens") or 0)
                            delta_out = int(last.get("output_tokens") or 0)
                            delta_reason = int(last.get("reasoning_output_tokens") or 0)
                        else:
                            continue

                        if not in_window:
                            continue
                        if delta_in_total <= 0 and delta_cached <= 0 and delta_out <= 0 and delta_cwrite <= 0:
                            continue

                        # In Codex / OpenAI schema, `input_tokens` includes `cached_input_tokens`.
                        uncached_in = max(0, delta_in_total - delta_cached)
                        b = acc.get_bucket("codex", cur_model)
                        b.input_tokens += uncached_in
                        b.cache_read_tokens += max(0, delta_cached)
                        b.cache_write_tokens += max(0, delta_cwrite)
                        b.output_tokens += max(0, delta_out)
                        b.reasoning_tokens += max(0, delta_reason)
                        b.turns += 1
                        if pending_tools > 0:
                            b.tool_calls += pending_tools
                            b.files_read += pending_reads
                            pending_tools = 0
                            pending_reads = 0
                        b.sessions.add(sid)
                        acc.sessions_seen.add(f"codex:{sid}")
                        acc.session_engines[sid] = "codex"
                        acc.record_dt(dt)

                        step_ctx = max(0, delta_in_total)
                        if step_ctx > acc.peak_context_tokens:
                            acc.peak_context_tokens = step_ctx
                        ctx_win = int(info.get("model_context_window") or 0)
                        if ctx_win > 0 and step_ctx > 0:
                            pct = min(100, int(round((step_ctx / ctx_win) * 100)))
                            if pct > acc.peak_context_pct:
                                acc.peak_context_pct = pct

            # Attach trailing tool calls to last active codex bucket if any
            if pending_tools > 0 and f"codex:{sid}" in acc.sessions_seen:
                b = acc.get_bucket("codex", cur_model)
                b.tool_calls += pending_tools
                b.files_read += pending_reads
        except Exception:
            continue

    acc.source_status["codex"] = {"ok": True, "files": scanned_files}


def _extract_opencode_model(raw_model: Any, provider_id: str = "") -> str:
    if isinstance(raw_model, dict):
        mid = str(raw_model.get("id") or raw_model.get("modelID") or "").strip()
        pid = str(raw_model.get("providerID") or provider_id or "").strip()
        if pid and mid and "/" not in mid:
            return f"{pid}/{mid}"
        return mid or pid or "opencode-default"
    s = str(raw_model or "").strip()
    if s.startswith("{"):
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                return _extract_opencode_model(obj, provider_id=provider_id)
        except Exception:
            pass
    if provider_id and s and "/" not in s:
        return f"{provider_id}/{s}"
    return s or "opencode-default"


def _scan_opencode(
    acc: _ScanAccum,
    db_path: Path,
    start_dt: datetime | None,
    end_dt: datetime,
    session_id: str = "",
) -> None:
    if not db_path.is_file():
        acc.source_status["opencode"] = {"ok": False, "reason": "未找到 OpenCode 本地数据库"}
        return

    uri = f"file:{quote(str(db_path.resolve()), safe='/:\\')}?mode=ro"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()

        tables = {
            str(r[0])
            for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        start_ms = int(start_dt.timestamp() * 1000) if start_dt is not None else 0
        end_ms = int(end_dt.timestamp() * 1000)
        target_sid = session_id.strip()

        session_meta: dict[str, dict[str, Any]] = {}
        if "session" in tables:
            s_cols = {str(r[1]) for r in cur.execute("PRAGMA table_info(session)").fetchall()}
            sel_cols = [
                c
                for c in (
                    "id",
                    "title",
                    "model",
                    "cost",
                    "tokens_input",
                    "tokens_output",
                    "tokens_reasoning",
                    "tokens_cache_read",
                    "tokens_cache_write",
                    "time_created",
                    "time_updated",
                )
                if c in s_cols
            ]
            if "id" in sel_cols:
                q = f"SELECT {', '.join(sel_cols)} FROM session"
                params: list[Any] = []
                if target_sid:
                    q += " WHERE id = ?"
                    params.append(target_sid)
                for row in cur.execute(q, params).fetchall():
                    rd = dict(row)
                    session_meta[str(rd["id"])] = rd

        sessions_with_msg_tokens: set[str] = set()
        rows_read = 0

        if "message" in tables:
            m_cols = {str(r[1]) for r in cur.execute("PRAGMA table_info(message)").fetchall()}
            has_direct_toks = "tokens_input" in m_cols or "tokens_output" in m_cols
            sel = [
                c
                for c in (
                    "id",
                    "session_id",
                    "time_created",
                    "time_updated",
                    "data",
                    "model",
                    "cost",
                    "tokens_input",
                    "tokens_output",
                    "tokens_reasoning",
                    "tokens_cache_read",
                    "tokens_cache_write",
                )
                if c in m_cols
            ]
            if "session_id" in sel:
                conds: list[str] = []
                params2: list[Any] = []
                if target_sid:
                    conds.append("session_id = ?")
                    params2.append(target_sid)
                if start_ms > 0 and "time_created" in m_cols:
                    # Support both ms and sec timestamps gracefully
                    conds.append("(time_created >= ? OR (time_created < 100000000000 AND time_created >= ?))")
                    params2.extend([start_ms, int(start_ms // 1000)])
                where_sql = f" WHERE {' AND '.join(conds)}" if conds else ""
                q2 = f"SELECT {', '.join(sel)} FROM message{where_sql}"

                for row in cur.execute(q2, params2).fetchall():
                    rows_read += 1
                    rd = dict(row)
                    sid = str(rd.get("session_id") or "")
                    if not sid:
                        continue
                    dt = _parse_iso_dt(rd.get("time_created") or rd.get("time_updated"))
                    if start_dt is not None and dt is not None and dt < start_dt:
                        continue
                    if dt is not None and dt > end_dt:
                        continue

                    inp = cread = cwrite = out = reasoning = 0
                    cost = 0.0
                    model = ""
                    is_tool_turn = False

                    if has_direct_toks:
                        inp = int(rd.get("tokens_input") or 0)
                        out = int(rd.get("tokens_output") or 0)
                        reasoning = int(rd.get("tokens_reasoning") or 0)
                        cread = int(rd.get("tokens_cache_read") or 0)
                        cwrite = int(rd.get("tokens_cache_write") or 0)
                        cost = float(rd.get("cost") or 0.0)
                        model = _extract_opencode_model(rd.get("model"))

                    raw_data = rd.get("data")
                    if raw_data and isinstance(raw_data, str) and raw_data.startswith("{"):
                        try:
                            dj = json.loads(raw_data)
                        except json.JSONDecodeError:
                            dj = None
                        if isinstance(dj, dict):
                            toks = dj.get("tokens")
                            if isinstance(toks, dict) and (inp + out + cread + cwrite) == 0:
                                inp = int(toks.get("input") or 0)
                                out = int(toks.get("output") or 0)
                                reasoning = int(toks.get("reasoning") or 0)
                                cache = toks.get("cache")
                                if isinstance(cache, dict):
                                    cread = int(cache.get("read") or 0)
                                    cwrite = int(cache.get("write") or 0)
                            if cost == 0.0 and dj.get("cost") is not None:
                                try:
                                    cost = float(dj.get("cost") or 0.0)
                                except Exception:
                                    pass
                            if not model or model == "opencode-default":
                                model = _extract_opencode_model(
                                    dj.get("modelID") or dj.get("model"),
                                    provider_id=str(dj.get("providerID") or ""),
                                )
                            if str(dj.get("finish") or "") == "tool-calls":
                                is_tool_turn = True

                    if (inp + out + cread + cwrite) <= 0:
                        continue

                    if (not model or model == "opencode-default") and sid in session_meta:
                        model = _extract_opencode_model(session_meta[sid].get("model"))

                    b = acc.get_bucket("opencode", model)
                    b.input_tokens += max(0, inp)
                    b.cache_read_tokens += max(0, cread)
                    b.cache_write_tokens += max(0, cwrite)
                    b.output_tokens += max(0, out)
                    b.reasoning_tokens += max(0, reasoning)
                    b.reported_cost_usd += max(0.0, cost)
                    b.turns += 1
                    if is_tool_turn:
                        b.tool_calls += 1
                    b.sessions.add(sid)
                    sessions_with_msg_tokens.add(sid)
                    acc.sessions_seen.add(f"opencode:{sid}")
                    acc.session_engines[sid] = "opencode"
                    if sid in session_meta and session_meta[sid].get("title"):
                        acc.session_titles[sid] = str(session_meta[sid]["title"])
                    acc.record_dt(dt)
                    step_ctx = max(0, inp) + max(0, cread)
                    if step_ctx > acc.peak_context_tokens:
                        acc.peak_context_tokens = step_ctx

        # Fallback to `session` aggregate columns for sessions without per-message token rows
        for sid, sm in session_meta.items():
            if sid in sessions_with_msg_tokens:
                continue
            inp = int(sm.get("tokens_input") or 0)
            out = int(sm.get("tokens_output") or 0)
            reasoning = int(sm.get("tokens_reasoning") or 0)
            cread = int(sm.get("tokens_cache_read") or 0)
            cwrite = int(sm.get("tokens_cache_write") or 0)
            if (inp + out + cread + cwrite) <= 0:
                continue
            dt = _parse_iso_dt(sm.get("time_updated") or sm.get("time_created"))
            if start_dt is not None and dt is not None and dt < start_dt:
                continue
            if dt is not None and dt > end_dt:
                continue
            model = _extract_opencode_model(sm.get("model"))
            b = acc.get_bucket("opencode", model)
            b.input_tokens += max(0, inp)
            b.cache_read_tokens += max(0, cread)
            b.cache_write_tokens += max(0, cwrite)
            b.output_tokens += max(0, out)
            b.reasoning_tokens += max(0, reasoning)
            b.reported_cost_usd += max(0.0, float(sm.get("cost") or 0.0))
            b.turns += 1
            b.sessions.add(sid)
            acc.sessions_seen.add(f"opencode:{sid}")
            acc.session_engines[sid] = "opencode"
            if sm.get("title"):
                acc.session_titles[sid] = str(sm["title"])
            acc.record_dt(dt)
            step_ctx = max(0, inp) + max(0, cread)
            if step_ctx > acc.peak_context_tokens:
                acc.peak_context_tokens = step_ctx

        acc.source_status["opencode"] = {"ok": True, "rows": rows_read, "sessions": len(session_meta)}
    except Exception as exc:
        acc.source_status["opencode"] = {"ok": False, "reason": f"读取 OpenCode 数据库失败: {exc}"}
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _build_fun_comparison(total_tokens: int, est_usd: float) -> str:
    if total_tokens <= 0:
        return "暂无 Token 消耗，随时准备开工"
    cups = est_usd / 4.5
    novellas = total_tokens / 400_000.0
    parts: list[str] = []
    if cups >= 0.1:
        parts.append(f"约合 {cups:.1f} 杯美式")
    else:
        parts.append("不到 0.1 杯美式")
    if novellas >= 1.0:
        parts.append(f"相当于精读 {int(round(novellas))} 本短篇小说")
    elif total_tokens >= 1000:
        pages = max(1, int(round(total_tokens / 600.0)))
        parts.append(f"相当于翻完 {pages} 页技术文档")
    else:
        parts.append(f"共 {total_tokens} tokens")
    return " · ".join(parts)


def _extract_quota_snapshot(usage_snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(usage_snapshot, dict):
        return None
    summary = usage_snapshot.get("summary")
    if not isinstance(summary, dict):
        return None
    g5 = summary.get("gemini_5h_pct")
    gw = summary.get("gemini_weekly_pct")
    c5 = summary.get("claude_5h_pct")
    cw = summary.get("claude_weekly_pct")
    if all(v is None for v in (g5, gw, c5, cw)):
        return None
    return {
        "gemini_5h_pct": g5,
        "gemini_weekly_pct": gw,
        "claude_5h_pct": c5,
        "claude_weekly_pct": cw,
        "fetched_local": str(usage_snapshot.get("fetched_local") or ""),
    }


def _display_width(text: str) -> int:
    w = 0
    for ch in text:
        w += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return w


def render_ascii_receipt(data: dict[str, Any]) -> str:
    """Render a classic monospaced thermal-printer ASCII receipt."""
    width = 44
    hr = "-" * width
    dbl = "=" * width

    def lr(left: str, right: str) -> str:
        gap = max(1, width - _display_width(left) - _display_width(right))
        return f"{left}{' ' * gap}{right}"

    def center_cjk(text: str) -> str:
        pad = max(0, width - _display_width(text))
        left_p = pad // 2
        return f"{' ' * left_p}{text}"

    node = str(data.get("node") or "local")
    range_label = str(data.get("range_label") or data.get("range") or "今日")
    date_str = str(data.get("date_label") or datetime.now().strftime("%Y-%m-%d"))
    receipt_no = str(data.get("receipt_no") or "#SW-000000")
    sessions_cnt = int(data.get("sessions_count") or 0)
    is_single = data.get("range") == "session"

    lines: list[str] = [
        dbl,
        "SWARMUNITY".center(width),
        ("SESSION TOKEN RECEIPT" if is_single else "LOCAL AI AGENT TOKEN RECEIPT").center(width),
        dbl,
        lr(f"NODE: {node}", f"{date_str} {range_label}"),
        lr(f"RECEIPT {receipt_no}", f"SESSIONS: {sessions_cnt}"),
    ]
    if is_single and data.get("session_title"):
        lines.append(f"SESSION: {str(data['session_title'])[:34]}")
    lines.append(hr)
    lines.append(lr("ENGINE / MODEL", "LIST EST."))
    lines.append(hr)

    items = data.get("models") or []
    if not items:
        lines.append("  (当前筛选范围暂无本地 Token 记录)")
    else:
        for it in items:
            eng = str(it.get("engine") or "").upper()[:3]
            badge = {"AGY": "[AGY]", "COD": "[CDX]", "OPE": "[OPC]"}.get(eng, f"[{eng}]")
            lbl = str(it.get("label") or it.get("model") or "unknown")[:26]
            val = f"${float(it.get('estimated_api_value_usd') or 0.0):.2f}"
            lines.append(lr(f"{badge} {lbl}", val))
            sub = (
                f"  IN {format_tokens_short(it.get('input_tokens', 0))} "
                f"CACHE {format_tokens_short(it.get('cache_read_tokens', 0))} "
                f"OUT {format_tokens_short(it.get('output_tokens', 0))}"
            )
            turns = f"{int(it.get('turns_count') or 0)}x"
            lines.append(lr(sub, turns))

    lines.append(hr)
    hit = float(data.get("cache_hit_rate") or 0.0)
    saved = float(data.get("cache_saved_usd") or 0.0)
    lines.append(lr(f"* CACHE HIT {hit:.1f}%", f"SAVED ${saved:.2f}"))

    quota = data.get("quota_snapshot")
    if isinstance(quota, dict):
        lines.append(hr)
        lines.append(lr("LIVE QUOTA SNAPSHOT", "REMAINING"))
        if quota.get("gemini_5h_pct") is not None or quota.get("gemini_weekly_pct") is not None:
            g5 = f"{quota['gemini_5h_pct']}%" if quota.get("gemini_5h_pct") is not None else "--"
            gw = f"{quota['gemini_weekly_pct']}%" if quota.get("gemini_weekly_pct") is not None else "--"
            lines.append(lr("agy Gemini (5h / wk)", f"{g5} / {gw}"))
        if quota.get("claude_5h_pct") is not None or quota.get("claude_weekly_pct") is not None:
            c5 = f"{quota['claude_5h_pct']}%" if quota.get("claude_5h_pct") is not None else "--"
            cw = f"{quota['claude_weekly_pct']}%" if quota.get("claude_weekly_pct") is not None else "--"
            lines.append(lr("agy Claude/GPT (5h / wk)", f"{c5} / {cw}"))

    lines.append(dbl)
    lines.append(lr("TOTAL TOKENS", format_tokens_short(data.get("total_tokens", 0))))
    lines.append(lr("EQUIV. API VALUE (LIST)", f"${float(data.get('estimated_api_value_usd') or 0.0):.2f}"))
    lines.append(
        lr(
            f"TOOLS {int(data.get('tool_calls_count') or 0)} | TURNS {int(data.get('turns_count') or 0)}",
            "LOCAL LOGS ONLY",
        )
    )
    lines.append(hr)
    fun = str(data.get("fun_comparison") or "").strip()
    if fun:
        lines.append(center_cjk(fun))
    lines.append(center_cjk("THANK YOU FOR BUILDING WITH SWARMUNITY!"))
    barcode = str(data.get("barcode_text") or "")
    if barcode:
        lines.append(center_cjk(f"* {barcode} *"))
    lines.append(dbl)
    return "\n".join(lines)


class UsageReceiptAggregator:
    """Thread-safe local Token Usage Receipt aggregator with 60s TTL cache."""

    def __init__(
        self,
        *,
        agy_brain_dir: Path | str | None = None,
        codex_sessions_dir: Path | str | None = None,
        opencode_db_path: Path | str | None = None,
        ttl_sec: float = RECEIPT_CACHE_TTL_SEC,
        node_name: str | None = None,
    ) -> None:
        self._agy_brain_dir = agy_brain_dir
        self._codex_sessions_dir = codex_sessions_dir
        self._opencode_db_path = opencode_db_path
        self._ttl_sec = max(0.0, float(ttl_sec))
        self._node_name = node_name
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}

    def get_receipt(
        self,
        *,
        range_key: str = "today",
        engine: str = "all",
        session_id: str = "",
        session_title: str = "",
        force: bool = False,
        usage_snapshot: dict[str, Any] | None = None,
        now_local: datetime | None = None,
    ) -> dict[str, Any]:
        rk = (range_key or "today").strip().lower()
        if rk not in ("today", "7d", "30d", "session"):
            rk = "today"
        eng = (engine or "all").strip().lower()
        if eng not in ("all", "agy", "codex", "opencode"):
            eng = "all"
        sid = (session_id or "").strip()
        if sid and rk != "session":
            rk = "session"

        cache_key = (rk, eng, sid)
        now_mono = time.monotonic()
        if not force and self._ttl_sec > 0 and now_local is None:
            with self._lock:
                hit = self._cache.get(cache_key)
                if hit is not None:
                    ts, cached_data = hit
                    age = now_mono - ts
                    if age < self._ttl_sec:
                        out = {**cached_data, "cached": True, "cache_age_sec": int(age)}
                        q = _extract_quota_snapshot(usage_snapshot)
                        if q is not None:
                            out["quota_snapshot"] = q
                            out["ascii_receipt"] = render_ascii_receipt(out)
                        return out

        data = self._compute_receipt(
            range_key=rk,
            engine=eng,
            session_id=sid,
            session_title=session_title,
            usage_snapshot=usage_snapshot,
            now_local=now_local,
        )
        if self._ttl_sec > 0 and now_local is None:
            with self._lock:
                if len(self._cache) > 32:
                    self._cache.clear()
                self._cache[cache_key] = (now_mono, data)
        return {**data, "cached": False, "cache_age_sec": 0}

    def _compute_receipt(
        self,
        *,
        range_key: str,
        engine: str,
        session_id: str,
        session_title: str,
        usage_snapshot: dict[str, Any] | None,
        now_local: datetime | None,
    ) -> dict[str, Any]:
        now_l = now_local or datetime.now().astimezone()
        start_dt, end_dt = _resolve_time_window(range_key, now_local=now_l)
        acc = _ScanAccum()

        if engine in ("all", "agy"):
            _scan_agy(acc, resolve_agy_brain_dir(self._agy_brain_dir), start_dt, end_dt, session_id=session_id)
        if engine in ("all", "codex"):
            _scan_codex(acc, resolve_codex_sessions_dir(self._codex_sessions_dir), start_dt, end_dt, session_id=session_id)
        if engine in ("all", "opencode"):
            _scan_opencode(acc, resolve_opencode_db_path(self._opencode_db_path), start_dt, end_dt, session_id=session_id)

        models_out: list[dict[str, Any]] = []
        by_engine: dict[str, dict[str, Any]] = {
            e: {
                "engine": e,
                "input_tokens": 0,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
                "output_tokens": 0,
                "reasoning_tokens": 0,
                "total_tokens": 0,
                "turns_count": 0,
                "tool_calls_count": 0,
                "sessions_count": 0,
                "estimated_api_value_usd": 0.0,
                "cache_saved_usd": 0.0,
                "_sids": set(),
            }
            for e in ("agy", "codex", "opencode")
        }

        tot_in = tot_cread = tot_cwrite = tot_out = tot_reason = 0
        tot_turns = tot_tools = tot_files_read = 0
        tot_est_usd = 0.0
        tot_saved_usd = 0.0
        tot_reported_usd = 0.0

        for b in acc.buckets.values():
            est_usd, saved_usd = estimate_token_value(
                b.input_tokens,
                b.cache_read_tokens,
                b.output_tokens,
                b.cache_write_tokens,
                b.model,
            )
            hit_denom = b.input_tokens + b.cache_read_tokens
            hit_rate = round((b.cache_read_tokens / hit_denom) * 100.0, 1) if hit_denom > 0 else 0.0

            models_out.append(
                {
                    "engine": b.engine,
                    "model": b.model,
                    "label": format_model_label(b.engine, b.model),
                    "input_tokens": b.input_tokens,
                    "cache_read_tokens": b.cache_read_tokens,
                    "cache_write_tokens": b.cache_write_tokens,
                    "output_tokens": b.output_tokens,
                    "reasoning_tokens": b.reasoning_tokens,
                    "total_tokens": b.total_tokens,
                    "turns_count": b.turns,
                    "tool_calls_count": b.tool_calls,
                    "files_read_count": b.files_read,
                    "sessions_count": len(b.sessions),
                    "cache_hit_rate": hit_rate,
                    "estimated_api_value_usd": round(est_usd, 4),
                    "cache_saved_usd": round(saved_usd, 4),
                    "reported_cost_usd": round(b.reported_cost_usd, 4),
                }
            )

            eb = by_engine[b.engine]
            eb["input_tokens"] += b.input_tokens
            eb["cache_read_tokens"] += b.cache_read_tokens
            eb["cache_write_tokens"] += b.cache_write_tokens
            eb["output_tokens"] += b.output_tokens
            eb["reasoning_tokens"] += b.reasoning_tokens
            eb["total_tokens"] += b.total_tokens
            eb["turns_count"] += b.turns
            eb["tool_calls_count"] += b.tool_calls
            eb["_sids"].update(b.sessions)
            eb["estimated_api_value_usd"] += est_usd
            eb["cache_saved_usd"] += saved_usd

            tot_in += b.input_tokens
            tot_cread += b.cache_read_tokens
            tot_cwrite += b.cache_write_tokens
            tot_out += b.output_tokens
            tot_reason += b.reasoning_tokens
            tot_turns += b.turns
            tot_tools += b.tool_calls
            tot_files_read += b.files_read
            tot_est_usd += est_usd
            tot_saved_usd += saved_usd
            tot_reported_usd += b.reported_cost_usd

        models_out.sort(key=lambda x: (x["estimated_api_value_usd"], x["total_tokens"]), reverse=True)

        engines_summary: dict[str, dict[str, Any]] = {}
        active_engines_count = 0
        for ek, eb in by_engine.items():
            sids = eb.pop("_sids")
            eb["sessions_count"] = len(sids)
            eb["estimated_api_value_usd"] = round(eb["estimated_api_value_usd"], 2)
            eb["cache_saved_usd"] = round(eb["cache_saved_usd"], 2)
            denom = eb["input_tokens"] + eb["cache_read_tokens"]
            eb["cache_hit_rate"] = round((eb["cache_read_tokens"] / denom) * 100.0, 1) if denom > 0 else 0.0
            if eb["total_tokens"] > 0:
                active_engines_count += 1
            engines_summary[ek] = eb

        total_tokens = tot_in + tot_cread + tot_cwrite + tot_out
        hit_denom_all = tot_in + tot_cread
        cache_hit_rate = round((tot_cread / hit_denom_all) * 100.0, 1) if hit_denom_all > 0 else 0.0

        node = self._node_name or _resolve_node_name()
        date_ymd = now_l.strftime("%Y-%m-%d")
        date_compact = now_l.strftime("%Y%m%d")
        sessions_count = len(acc.sessions_seen)
        tok_tag = format_tokens_short(total_tokens).replace(".", "")
        clean_node_tag = re.sub(r"[^A-Za-z0-9_-]+", "", node).upper()[:14] or "LOCAL"

        if range_key == "session" and session_id:
            sid_tag = re.sub(r"[^A-Za-z0-9]+", "", session_id).upper()[:8] or "SESSION"
            receipt_no = f"#SES-{sid_tag}"
            barcode_text = f"SES-{sid_tag}-{tok_tag}"
        else:
            receipt_no = f"#SW-{now_l.strftime('%y%m%d')}-{sessions_count:02d}"
            barcode_text = f"SW-{date_compact}-{clean_node_tag}-{tok_tag}"

        duration_min = 0
        if acc.min_dt and acc.max_dt and acc.max_dt >= acc.min_dt:
            duration_min = max(1, int(round((acc.max_dt - acc.min_dt).total_seconds() / 60.0)))

        resolved_title = session_title.strip() or (acc.session_titles.get(session_id, "") if session_id else "")
        resolved_eng = acc.session_engines.get(session_id, engine) if session_id else engine

        result: dict[str, Any] = {
            "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "generated_local": now_l.strftime("%Y-%m-%d %H:%M"),
            "date_label": date_ymd,
            "node": node,
            "range": range_key,
            "range_label": _RANGE_LABELS.get(range_key, range_key),
            "engine": engine,
            "session_id": session_id,
            "session_title": resolved_title,
            "session_engine": resolved_eng,
            "duration_minutes": duration_min,
            "receipt_no": receipt_no,
            "barcode_text": barcode_text,
            "pricing_basis": "estimated_official_api_list_price",
            "pricing_note": "官方公开 API 列表价等价估算，非实际账单扣费",
            "input_tokens": tot_in,
            "cache_read_tokens": tot_cread,
            "cache_write_tokens": tot_cwrite,
            "output_tokens": tot_out,
            "reasoning_tokens": tot_reason,
            "total_tokens": total_tokens,
            "cache_hit_rate": cache_hit_rate,
            "estimated_api_value_usd": round(tot_est_usd, 2),
            "cache_saved_usd": round(tot_saved_usd, 2),
            "reported_cost_usd": round(tot_reported_usd, 2),
            "sessions_count": sessions_count,
            "turns_count": tot_turns,
            "tool_calls_count": tot_tools,
            "files_read_count": tot_files_read,
            "active_engines_count": active_engines_count,
            "peak_context_tokens": acc.peak_context_tokens,
            "peak_context_pct": acc.peak_context_pct,
            "avg_tokens_per_turn": int(round(total_tokens / tot_turns)) if tot_turns > 0 else 0,
            "fun_comparison": _build_fun_comparison(total_tokens, tot_est_usd),
            "models": models_out,
            "engines": engines_summary,
            "quota_snapshot": _extract_quota_snapshot(usage_snapshot),
            "sources": acc.source_status,
        }
        result["ascii_receipt"] = render_ascii_receipt(result)
        return result


_default_receipt_aggregator = UsageReceiptAggregator()


def build_usage_receipt(
    *,
    range_key: str = "today",
    engine: str = "all",
    session_id: str = "",
    session_title: str = "",
    force: bool = False,
    usage_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return _default_receipt_aggregator.get_receipt(
        range_key=range_key,
        engine=engine,
        session_id=session_id,
        session_title=session_title,
        force=force,
        usage_snapshot=usage_snapshot,
    )
