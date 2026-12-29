"""Per-node bulk file transfer rate limiter, concurrency cap, and sliding-window quota for Relay.

Protects shared relay bandwidth so one node continuously transferring large files
cannot starve other users' interactive chat, SSE streams, or small media previews.

Defaults (all configurable via `relay_server.json -> transfer_limits` or env vars):
- Per-node sustained bandwidth cap: 3 MiB/s (token bucket with 4 MiB burst)
- Per-node concurrent bulk transfers: 2
- Per-node hourly bulk quota: 500 MiB
- Per-node daily (24h) bulk quota: 2048 MiB (2 GiB)
- Bulk threshold: 1 MiB (small messages, SSE, thumbnails, and UI assets are exempt)
"""

from __future__ import annotations

import asyncio
import math
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

DEFAULT_RATE_MB_PER_SEC = 3.0
DEFAULT_MAX_CONCURRENT = 2
DEFAULT_HOURLY_MB = 500.0
DEFAULT_DAILY_MB = 2048.0
DEFAULT_LARGE_THRESHOLD_BYTES = 1 * 1024 * 1024
MIN_BURST_BYTES = 4 * 1024 * 1024


class TransferLimitExceeded(Exception):
    """Raised when a node hits its concurrency or sliding-window traffic quota."""

    def __init__(self, detail: str, *, retry_after: int = 5, code: str = "transfer_limit") -> None:
        super().__init__(detail)
        self.detail = detail
        self.retry_after = max(1, int(retry_after))
        self.code = code


@dataclass(frozen=True)
class TransferPolicy:
    rate_bytes_per_sec: float = DEFAULT_RATE_MB_PER_SEC * 1024 * 1024
    burst_bytes: float = MIN_BURST_BYTES
    max_concurrent: int = DEFAULT_MAX_CONCURRENT
    hourly_bytes: int = int(DEFAULT_HOURLY_MB * 1024 * 1024)
    daily_bytes: int = int(DEFAULT_DAILY_MB * 1024 * 1024)
    large_threshold_bytes: int = DEFAULT_LARGE_THRESHOLD_BYTES


def _fmt_mb(num_bytes: int) -> str:
    mb = max(0.0, float(num_bytes)) / (1024.0 * 1024.0)
    if mb >= 1024.0:
        return f"{mb / 1024.0:.1f} GB"
    return f"{mb:.0f} MB" if mb >= 100 or abs(mb - round(mb)) < 0.05 else f"{mb:.1f} MB"


def _parse_float(raw: Any, default: float) -> float:
    if raw is None or raw == "":
        return default
    try:
        val = float(raw)
        return val if math.isfinite(val) and val >= 0 else default
    except (TypeError, ValueError):
        return default


def _parse_int(raw: Any, default: int) -> int:
    if raw is None or raw == "":
        return default
    try:
        val = int(float(raw))
        return val if val >= 0 else default
    except (TypeError, ValueError):
        return default


def _build_policy(raw: dict[str, Any] | None, base: TransferPolicy | None = None) -> TransferPolicy:
    b = base or TransferPolicy()
    cfg = raw if isinstance(raw, dict) else {}

    rate_mb = _parse_float(cfg.get("rate_mb_per_sec"), b.rate_bytes_per_sec / (1024.0 * 1024.0))
    rate_bps = rate_mb * 1024.0 * 1024.0 if rate_mb > 0 else 0.0
    burst = max(rate_bps, float(MIN_BURST_BYTES)) if rate_bps > 0 else 0.0
    if cfg.get("burst_mb") is not None:
        b_mb = _parse_float(cfg.get("burst_mb"), 0.0)
        if b_mb > 0:
            burst = b_mb * 1024.0 * 1024.0

    max_conc = _parse_int(cfg.get("max_concurrent"), b.max_concurrent)
    hourly_mb = _parse_float(cfg.get("hourly_mb"), b.hourly_bytes / (1024.0 * 1024.0))
    daily_mb = _parse_float(cfg.get("daily_mb"), b.daily_bytes / (1024.0 * 1024.0))
    thresh_kb = _parse_float(cfg.get("large_threshold_kb"), b.large_threshold_bytes / 1024.0)

    return TransferPolicy(
        rate_bytes_per_sec=rate_bps,
        burst_bytes=burst,
        max_concurrent=max_conc,
        hourly_bytes=int(hourly_mb * 1024 * 1024) if hourly_mb > 0 else 0,
        daily_bytes=int(daily_mb * 1024 * 1024) if daily_mb > 0 else 0,
        large_threshold_bytes=max(0, int(thresh_kb * 1024)),
    )


class _NodeTransferState:
    __slots__ = ("active", "tokens", "last_token_ts", "minute_buckets")

    def __init__(self, initial_tokens: float, now: float) -> None:
        self.active: int = 0
        self.tokens: float = initial_tokens
        self.last_token_ts: float = now
        # deque of [minute_epoch_int, bytes_int], bounded to last 24h (<= 1441 entries)
        self.minute_buckets: deque[list[int]] = deque()


class RelayTransferGuard:
    """In-memory per-node bandwidth pacer, concurrency limiter, and hourly/daily quota guard."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._clock = clock or time.time
        self._sleep = sleep_fn or asyncio.sleep
        self._lock = threading.Lock()
        self._default_policy = TransferPolicy()
        self._node_overrides: dict[str, TransferPolicy] = {}
        self._states: dict[str, _NodeTransferState] = {}

    def configure(self, cfg: dict[str, Any] | None = None) -> None:
        """Load limits from `relay_server.json -> transfer_limits` with env-var overrides."""
        raw_cfg = dict(cfg) if isinstance(cfg, dict) else {}
        env_map = {
            "ZHONGLING_RELAY_TRANSFER_RATE_MBPS": "rate_mb_per_sec",
            "ZHONGLING_RELAY_TRANSFER_MAX_CONCURRENT": "max_concurrent",
            "ZHONGLING_RELAY_TRANSFER_HOURLY_MB": "hourly_mb",
            "ZHONGLING_RELAY_TRANSFER_DAILY_MB": "daily_mb",
        }
        for env_key, cfg_key in env_map.items():
            val = str(os.environ.get(env_key, "") or "").strip()
            if val != "":
                raw_cfg[cfg_key] = val

        default_pol = _build_policy(raw_cfg, TransferPolicy())
        overrides: dict[str, TransferPolicy] = {}
        raw_ov = raw_cfg.get("node_overrides")
        if isinstance(raw_ov, dict):
            for nid, ov in raw_ov.items():
                clean_nid = str(nid or "").strip()
                if clean_nid and isinstance(ov, dict):
                    overrides[clean_nid] = _build_policy(ov, default_pol)

        with self._lock:
            self._default_policy = default_pol
            self._node_overrides = overrides

    def policy_for(self, node_id: str) -> TransferPolicy:
        with self._lock:
            return self._node_overrides.get(node_id, self._default_policy)

    @property
    def large_threshold_bytes(self) -> int:
        with self._lock:
            return self._default_policy.large_threshold_bytes

    def _get_state_locked(self, node_id: str, pol: TransferPolicy, now: float) -> _NodeTransferState:
        st = self._states.get(node_id)
        if st is None:
            st = _NodeTransferState(initial_tokens=pol.burst_bytes, now=now)
            self._states[node_id] = st
        return st

    def _prune_buckets_locked(self, st: _NodeTransferState, now_min: int) -> tuple[int, int, int, int]:
        """Prune buckets older than 24h and return (hourly_used, daily_used, oldest_hour_min, oldest_day_min)."""
        day_cutoff = now_min - 1440
        while st.minute_buckets and st.minute_buckets[0][0] <= day_cutoff:
            st.minute_buckets.popleft()

        hour_cutoff = now_min - 60
        hourly_used = 0
        daily_used = 0
        oldest_hour_min = 0
        oldest_day_min = st.minute_buckets[0][0] if st.minute_buckets else 0

        for b_min, b_bytes in st.minute_buckets:
            daily_used += b_bytes
            if b_min > hour_cutoff:
                if oldest_hour_min == 0:
                    oldest_hour_min = b_min
                hourly_used += b_bytes
        return hourly_used, daily_used, oldest_hour_min, oldest_day_min

    def check_quota(self, node_id: str, incoming_bytes: int = 0) -> None:
        """Raise TransferLimitExceeded (HTTP 429) if hourly or daily bulk quota would be exceeded."""
        inc = max(0, int(incoming_bytes or 0))
        now = float(self._clock())
        now_min = int(now // 60)

        with self._lock:
            pol = self._node_overrides.get(node_id, self._default_policy)
            st = self._get_state_locked(node_id, pol, now)
            hourly_used, daily_used, oldest_hour_min, oldest_day_min = self._prune_buckets_locked(st, now_min)

            if pol.hourly_bytes > 0 and (
                hourly_used >= pol.hourly_bytes
                or (inc > 0 and hourly_used + inc > pol.hourly_bytes)
            ):
                retry_sec = 60
                if oldest_hour_min > 0:
                    retry_sec = max(10, min(3600, (oldest_hour_min + 60) * 60 - int(now)))
                rem = max(0, pol.hourly_bytes - hourly_used)
                if inc > 0 and rem > 0:
                    msg = (
                        f"本小时大文件传输剩余额度约 {_fmt_mb(rem)}（上限 {_fmt_mb(pol.hourly_bytes)}），"
                        f"本次文件超出剩余额度，请稍后再试（不影响正常文字聊天）"
                    )
                else:
                    msg = (
                        f"本小时大文件传输流量已达上限（{_fmt_mb(pol.hourly_bytes)}），"
                        f"请稍后再试（不影响正常文字聊天）"
                    )
                raise TransferLimitExceeded(msg, retry_after=retry_sec, code="hourly_quota_exceeded")

            if pol.daily_bytes > 0 and (
                daily_used >= pol.daily_bytes
                or (inc > 0 and daily_used + inc > pol.daily_bytes)
            ):
                retry_sec = 300
                if oldest_day_min > 0:
                    retry_sec = max(30, min(3600, (oldest_day_min + 1440) * 60 - int(now)))
                rem = max(0, pol.daily_bytes - daily_used)
                if inc > 0 and rem > 0:
                    msg = (
                        f"今日大文件传输剩余额度约 {_fmt_mb(rem)}（上限 {_fmt_mb(pol.daily_bytes)}），"
                        f"本次文件超出剩余额度，请明天再试（不影响正常文字聊天）"
                    )
                else:
                    msg = (
                        f"今日大文件传输流量已达上限（{_fmt_mb(pol.daily_bytes)}），"
                        f"请明天再试（不影响正常文字聊天）"
                    )
                raise TransferLimitExceeded(msg, retry_after=retry_sec, code="daily_quota_exceeded")

    def acquire_slot(self, node_id: str) -> None:
        """Reserve one concurrent bulk-transfer slot for `node_id` or raise TransferLimitExceeded."""
        now = float(self._clock())
        with self._lock:
            pol = self._node_overrides.get(node_id, self._default_policy)
            st = self._get_state_locked(node_id, pol, now)
            if pol.max_concurrent > 0 and st.active >= pol.max_concurrent:
                raise TransferLimitExceeded(
                    f"当前同时传输的大文件过多（上限 {pol.max_concurrent} 个），请等现有传输完成后再试",
                    retry_after=5,
                    code="concurrency_limit_exceeded",
                )
            st.active += 1

    def release_slot(self, node_id: str) -> None:
        with self._lock:
            st = self._states.get(node_id)
            if st is not None and st.active > 0:
                st.active -= 1

    def record_bytes(self, node_id: str, nbytes: int) -> None:
        amt = int(nbytes or 0)
        if amt <= 0:
            return
        now = float(self._clock())
        now_min = int(now // 60)
        with self._lock:
            pol = self._node_overrides.get(node_id, self._default_policy)
            st = self._get_state_locked(node_id, pol, now)
            self._prune_buckets_locked(st, now_min)
            if st.minute_buckets and st.minute_buckets[-1][0] == now_min:
                st.minute_buckets[-1][1] += amt
            else:
                st.minute_buckets.append([now_min, amt])

    async def pace(self, node_id: str, nbytes: int) -> float:
        """Throttle bulk transfer throughput to the node's token-bucket rate limit.

        Returns the seconds slept (0.0 if within burst). Lock is released before sleeping.
        """
        amt = float(max(0, int(nbytes or 0)))
        if amt <= 0:
            return 0.0
        now = float(self._clock())
        wait_sec = 0.0
        with self._lock:
            pol = self._node_overrides.get(node_id, self._default_policy)
            if pol.rate_bytes_per_sec <= 0:
                return 0.0
            st = self._get_state_locked(node_id, pol, now)
            elapsed = max(0.0, now - st.last_token_ts)
            st.last_token_ts = now
            st.tokens = min(pol.burst_bytes, st.tokens + elapsed * pol.rate_bytes_per_sec)
            st.tokens -= amt
            if st.tokens < 0.0:
                wait_sec = -st.tokens / pol.rate_bytes_per_sec
        if wait_sec > 0.0:
            await self._sleep(wait_sec)
        return wait_sec

    def get_node_stats(self, node_id: str) -> dict[str, Any]:
        now = float(self._clock())
        now_min = int(now // 60)
        with self._lock:
            pol = self._node_overrides.get(node_id, self._default_policy)
            st = self._states.get(node_id)
            if st is None:
                hourly_used, daily_used, active = 0, 0, 0
            else:
                hourly_used, daily_used, _, _ = self._prune_buckets_locked(st, now_min)
                active = st.active
            return {
                "active_transfers": active,
                "max_concurrent": pol.max_concurrent,
                "rate_bytes_per_sec": int(pol.rate_bytes_per_sec),
                "hourly_used_bytes": hourly_used,
                "hourly_limit_bytes": pol.hourly_bytes,
                "daily_used_bytes": daily_used,
                "daily_limit_bytes": pol.daily_bytes,
            }

    def get_policy_summary(self) -> dict[str, Any]:
        with self._lock:
            p = self._default_policy
            return {
                "rate_mb_per_sec": round(p.rate_bytes_per_sec / (1024.0 * 1024.0), 2),
                "max_concurrent": p.max_concurrent,
                "hourly_mb": round(p.hourly_bytes / (1024.0 * 1024.0), 1),
                "daily_mb": round(p.daily_bytes / (1024.0 * 1024.0), 1),
                "large_threshold_bytes": p.large_threshold_bytes,
            }
