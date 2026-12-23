"""Unit tests for local cross-engine Token Usage Receipt aggregation, API, and CLI."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

from zhongling import ctl, ui_server
from zhongling import usage_receipt as ur


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")


def _build_fixture_dirs(root: Path, now_utc: datetime) -> tuple[Path, Path, Path]:
    agy_brain = root / "agy_brain"
    codex_dir = root / "codex_sessions"
    oc_db = root / "opencode.db"

    today_iso = now_utc.isoformat().replace("+00:00", "Z")
    old_iso = (now_utc - timedelta(days=3)).isoformat().replace("+00:00", "Z")

    # 1. agy fixture: 1 today session + 1 older (3d ago) session
    _write_jsonl(
        agy_brain / "agy-s1" / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {
                "type": "PLANNER_RESPONSE",
                "created_at": today_iso,
                "model": "gemini-4-neon-high",
                "input_tokens": 100_000,
                "cache_read_tokens": 400_000,
                "output_tokens": 10_000,
                "tool_calls": [{"name": "read_file"}, {"name": "run_command"}],
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": today_iso,
                "model": "gemini-4-neon-high",
                "input_tokens": 50_000,
                "cache_read_tokens": 500_000,
                "output_tokens": 5_000,
                "tool_calls": [{"name": "read_file"}],
            },
        ],
    )
    old_agy_path = agy_brain / "agy-old" / ".system_generated" / "logs" / "transcript.jsonl"
    _write_jsonl(
        old_agy_path,
        [
            {
                "type": "PLANNER_RESPONSE",
                "created_at": old_iso,
                "model": "gemini-4-carbon-low",
                "input_tokens": 200_000,
                "cache_read_tokens": 100_000,
                "output_tokens": 20_000,
            }
        ],
    )

    # 2. Codex fixture: includes cumulative total_token_usage + duplicate event + cross-day event
    day_dir = codex_dir / now_utc.strftime("%Y") / now_utc.strftime("%m") / now_utc.strftime("%d")
    _write_jsonl(
        day_dir / "rollout-2026-12-23-cdx-s1.jsonl",
        [
            {"timestamp": old_iso, "type": "session_meta", "payload": {"session_id": "cdx-s1"}},
            {"timestamp": old_iso, "type": "turn_context", "payload": {"model": "codex/gpt-5.4"}},
            # Step 1 (3 days ago): total_in=30k (cached=10k -> uncached=20k), out=1k
            {
                "timestamp": old_iso,
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {
                            "input_tokens": 30_000,
                            "cached_input_tokens": 10_000,
                            "output_tokens": 1_000,
                            "reasoning_output_tokens": 200,
                        },
                        "last_token_usage": {
                            "input_tokens": 30_000,
                            "cached_input_tokens": 10_000,
                            "output_tokens": 1_000,
                            "reasoning_output_tokens": 200,
                        },
                        "model_context_window": 200_000,
                    },
                },
            },
            # Tool call today
            {
                "timestamp": today_iso,
                "type": "response_item",
                "payload": {"type": "function_call", "name": "exec_command"},
            },
            # Step 2 (today): cumulative total increases by in=+50k (cached=+40k -> uncached=+10k), out=+2k
            {
                "timestamp": today_iso,
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {
                            "input_tokens": 80_000,
                            "cached_input_tokens": 50_000,
                            "output_tokens": 3_000,
                            "reasoning_output_tokens": 500,
                        },
                        "last_token_usage": {
                            "input_tokens": 50_000,
                            "cached_input_tokens": 40_000,
                            "output_tokens": 2_000,
                            "reasoning_output_tokens": 300,
                        },
                        "model_context_window": 200_000,
                    },
                },
            },
            # Duplicate snapshot emitted right after with identical total_token_usage -> MUST BE IGNORED
            {
                "timestamp": today_iso,
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {
                            "input_tokens": 80_000,
                            "cached_input_tokens": 50_000,
                            "output_tokens": 3_000,
                            "reasoning_output_tokens": 500,
                        },
                        "last_token_usage": {
                            "input_tokens": 50_000,
                            "cached_input_tokens": 40_000,
                            "output_tokens": 2_000,
                            "reasoning_output_tokens": 300,
                        },
                    },
                },
            },
        ],
    )

    # 3. OpenCode SQLite fixture: 1 session with message JSON tokens + 1 session with session-level fallback
    conn = sqlite3.connect(str(oc_db))
    conn.executescript(
        """
        CREATE TABLE session (
            id TEXT PRIMARY KEY,
            title TEXT,
            model TEXT,
            cost REAL DEFAULT 0,
            tokens_input INTEGER DEFAULT 0,
            tokens_output INTEGER DEFAULT 0,
            tokens_reasoning INTEGER DEFAULT 0,
            tokens_cache_read INTEGER DEFAULT 0,
            tokens_cache_write INTEGER DEFAULT 0,
            time_created INTEGER NOT NULL,
            time_updated INTEGER NOT NULL
        );
        CREATE TABLE message (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            time_created INTEGER NOT NULL,
            time_updated INTEGER NOT NULL,
            data TEXT NOT NULL
        );
        """
    )
    now_ms = int(now_utc.timestamp() * 1000)
    old_ms = int((now_utc - timedelta(days=3)).timestamp() * 1000)
    conn.execute(
        "INSERT INTO session VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("oc-s1", "OpenCode Refactor", '{"id":"claude-sonnet-4","providerID":"anthropic"}', 0.5, 0, 0, 0, 0, 0, now_ms, now_ms),
    )
    conn.execute(
        "INSERT INTO message VALUES (?, ?, ?, ?, ?)",
        (
            "m1",
            "oc-s1",
            now_ms,
            now_ms,
            json.dumps(
                {
                    "role": "assistant",
                    "cost": 0.42,
                    "modelID": "claude-sonnet-4",
                    "providerID": "anthropic",
                    "finish": "tool-calls",
                    "tokens": {
                        "input": 20_000,
                        "output": 4_000,
                        "reasoning": 500,
                        "cache": {"read": 80_000, "write": 0},
                    },
                }
            ),
        ),
    )
    # Older session with only session-level aggregate columns (no message rows)
    conn.execute(
        "INSERT INTO session VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("oc-old", "Old OpenCode", "deepseek/deepseek-r1", 0.2, 40_000, 5_000, 1_000, 60_000, 0, old_ms, old_ms),
    )
    conn.commit()
    conn.close()

    return agy_brain, codex_dir, oc_db


class UsageReceiptTests(unittest.TestCase):
    def test_three_engine_aggregation_dedup_cache_savings_and_range_filter(self) -> None:
        now_local = datetime(2026, 12, 23, 15, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        now_utc = now_local.astimezone(timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            agy_brain, codex_dir, oc_db = _build_fixture_dirs(Path(tmp), now_utc)
            agg = ur.UsageReceiptAggregator(
                agy_brain_dir=agy_brain,
                codex_sessions_dir=codex_dir,
                opencode_db_path=oc_db,
                node_name="test-node",
            )

            today = agg.get_receipt(range_key="today", engine="all", now_local=now_local)
            # agy today: in=150k, cread=900k, out=15k (tools=3, reads=2)
            # codex today (deduped!): in=10k, cread=40k, out=2k (tools=1)
            # opencode today: in=20k, cread=80k, out=4k (tools=1)
            self.assertEqual(today["sessions_count"], 3)
            self.assertEqual(today["active_engines_count"], 3)
            self.assertEqual(today["input_tokens"], 180_000)
            self.assertEqual(today["cache_read_tokens"], 1_020_000)
            self.assertEqual(today["output_tokens"], 21_000)
            self.assertEqual(today["total_tokens"], 1_221_000)
            self.assertEqual(today["tool_calls_count"], 5)
            self.assertEqual(today["files_read_count"], 2)
            self.assertEqual(today["turns_count"], 4)
            self.assertEqual(today["cache_hit_rate"], 85.0)
            self.assertGreater(today["estimated_api_value_usd"], 0.0)
            self.assertGreater(today["cache_saved_usd"], 0.0)
            self.assertEqual(today["node"], "test-node")

            # 7d includes the 3-day-old records from all three engines
            week = agg.get_receipt(range_key="7d", engine="all", now_local=now_local)
            # +agy-old(200k/100k/20k) +codex-old(20k/10k/1k) +oc-old(40k/60k/5k)
            self.assertEqual(week["sessions_count"], 5)
            self.assertEqual(week["input_tokens"], 180_000 + 260_000)
            self.assertEqual(week["cache_read_tokens"], 1_020_000 + 170_000)
            self.assertEqual(week["output_tokens"], 21_000 + 26_000)

            # Engine filtering
            only_codex = agg.get_receipt(range_key="today", engine="codex", now_local=now_local)
            self.assertEqual(only_codex["input_tokens"], 10_000)
            self.assertEqual(only_codex["cache_read_tokens"], 40_000)
            self.assertEqual(only_codex["output_tokens"], 2_000)
            self.assertEqual(only_codex["sessions_count"], 1)

            only_oc = agg.get_receipt(range_key="7d", engine="opencode", now_local=now_local)
            self.assertEqual(only_oc["sessions_count"], 2)
            self.assertEqual(only_oc["input_tokens"], 60_000)
            self.assertEqual(only_oc["cache_read_tokens"], 140_000)

            # Single-session filtering (ignores today window, returns full session)
            single_cdx = agg.get_receipt(
                range_key="session",
                engine="all",
                session_id="cdx-s1",
                session_title="My Codex Task",
                now_local=now_local,
            )
            self.assertEqual(single_cdx["range"], "session")
            self.assertEqual(single_cdx["session_title"], "My Codex Task")
            # Both old + today steps of cdx-s1 (deduped): total_in=80k, cached=50k -> uncached=30k, out=3k
            self.assertEqual(single_cdx["input_tokens"], 30_000)
            self.assertEqual(single_cdx["cache_read_tokens"], 50_000)
            self.assertEqual(single_cdx["output_tokens"], 3_000)
            self.assertTrue(single_cdx["receipt_no"].startswith("#SES-"))

    def test_missing_sources_degrade_gracefully_and_cache_ttl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            agg = ur.UsageReceiptAggregator(
                agy_brain_dir=base / "missing_agy",
                codex_sessions_dir=base / "missing_codex",
                opencode_db_path=base / "missing_opencode.db",
                ttl_sec=60.0,
                node_name="empty-node",
            )
            r1 = agg.get_receipt(range_key="today", engine="all")
            self.assertEqual(r1["total_tokens"], 0)
            self.assertEqual(r1["estimated_api_value_usd"], 0.0)
            self.assertFalse(r1["cached"])
            self.assertFalse(r1["sources"]["agy"]["ok"])
            self.assertFalse(r1["sources"]["codex"]["ok"])
            self.assertFalse(r1["sources"]["opencode"]["ok"])

            r2 = agg.get_receipt(range_key="today", engine="all")
            self.assertTrue(r2["cached"])

            r3 = agg.get_receipt(range_key="today", engine="all", force=True)
            self.assertFalse(r3["cached"])

    def test_ascii_receipt_rendering_and_quota_snapshot(self) -> None:
        now_local = datetime(2026, 12, 23, 15, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        with tempfile.TemporaryDirectory() as tmp:
            agy_brain, codex_dir, oc_db = _build_fixture_dirs(Path(tmp), now_local.astimezone(timezone.utc))
            agg = ur.UsageReceiptAggregator(
                agy_brain_dir=agy_brain,
                codex_sessions_dir=codex_dir,
                opencode_db_path=oc_db,
                node_name="daiweixuan",
            )
            fake_usage = {
                "fetched_local": "2026-12-23 15:00",
                "summary": {
                    "gemini_5h_pct": 99,
                    "gemini_weekly_pct": 100,
                    "claude_5h_pct": 95,
                    "claude_weekly_pct": 100,
                },
            }
            data = agg.get_receipt(range_key="today", usage_snapshot=fake_usage, now_local=now_local)
            txt = ur.render_ascii_receipt(data)
            self.assertIn("SWARMUNITY", txt)
            self.assertIn("NODE: daiweixuan", txt)
            self.assertIn("CACHE HIT 85.0%", txt)
            self.assertIn("LIVE QUOTA SNAPSHOT", txt)
            self.assertIn("99% / 100%", txt)
            self.assertIn("EQUIV. API VALUE (LIST)", txt)
            self.assertIn(data["barcode_text"], txt)

    def test_agy_app_data_dir_env_resolution(self) -> None:
        with mock.patch.dict(os.environ, {"AGY_APP_DATA_DIR": "/tmp/custom-agy-dir"}):
            self.assertEqual(ur.resolve_agy_brain_dir(), Path("/tmp/custom-agy-dir/brain"))

    def test_api_route_and_ctl_cli_usage_receipt(self) -> None:
        now_local = datetime(2026, 12, 23, 15, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        with tempfile.TemporaryDirectory() as tmp:
            agy_brain, codex_dir, oc_db = _build_fixture_dirs(Path(tmp), now_local.astimezone(timezone.utc))
            test_agg = ur.UsageReceiptAggregator(
                agy_brain_dir=agy_brain,
                codex_sessions_dir=codex_dir,
                opencode_db_path=oc_db,
                node_name="api-node",
            )
            self.assertTrue(any(getattr(r, "path", "") == "/api/usage/receipt" for r in ui_server.app.router.routes))
            with mock.patch.object(ui_server, "_receipt_aggregator", test_agg), mock.patch.object(
                ui_server, "usage_mgr", None
            ):
                res = asyncio.run(
                    ui_server.api_get_usage_receipt(range="7d", engine="all", session_id="", force=True)
                )
                self.assertEqual(res["node"], "api-node")
                self.assertEqual(res["range"], "7d")
                self.assertIn("ascii_receipt", res)

        # CLI --receipt & --ascii
        with mock.patch.object(
            ctl, "_req", return_value={"total_tokens": 1234, "ascii_receipt": "=== MOCK RECEIPT ==="}
        ) as mock_req:
            with mock.patch("sys.argv", ["ctl", "usage", "--receipt", "--range", "7d", "--engine", "opencode"]):
                ctl.main()
            self.assertEqual(mock_req.call_args.args[0], "GET")
            self.assertIn("/api/usage/receipt?", mock_req.call_args.args[1])
            self.assertIn("range=7d", mock_req.call_args.args[1])
            self.assertIn("engine=opencode", mock_req.call_args.args[1])

            mock_req.reset_mock()
            with mock.patch("sys.argv", ["ctl", "usage", "--ascii", "--range", "today"]):
                ctl.main()
            self.assertIn("range=today", mock_req.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
