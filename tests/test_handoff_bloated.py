from __future__ import annotations

import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import httpx

from zhongling.handoff import (
    HandoffManager,
    attach_session_sizes,
    classify_bloated_sessions,
    measure_session_media_bytes,
    measure_session_size_bytes,
    normalize_agy_target_model_and_effort,
)


class TestSessionSizeAndBloatClassification(unittest.TestCase):
    def test_measure_and_classify_dual_thresholds(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            agy_home = root / "agy_home"
            conv_dir = agy_home / "conversations"
            brain_dir = agy_home / "brain"
            codex_dir = root / "codex_sessions" / "2026" / "12"
            conv_dir.mkdir(parents=True)
            codex_dir.mkdir(parents=True)

            # 1) Tool-heavy agy session: only 32 msgs, but 60 MB .db -> must trigger handoff!
            big_db = conv_dir / "sess-big.db"
            with big_db.open("wb") as fh:
                fh.truncate(60 * 1024 * 1024)

            # 2) High-token agy session: 12 MB .db, 40 msgs, 320K tokens -> must trigger /compact!
            mid_db = conv_dir / "sess-high-tok.db"
            with mid_db.open("wb") as fh:
                fh.truncate(12 * 1024 * 1024)

            # 3) Classic long agy session: 5 MB .db, 130 msgs -> must trigger handoff!
            long_db = conv_dir / "sess-long-msgs.db"
            with long_db.open("wb") as fh:
                fh.truncate(5 * 1024 * 1024)

            # 4) Huge Codex session: 55 MB rollout.jsonl.zst -> must trigger handoff!
            codex_big = codex_dir / "rollout-2026-12-27-codex-big-1.jsonl.zst"
            with codex_big.open("wb") as fh:
                fh.truncate(55 * 1024 * 1024)

            # 5) Hibernated huge session: 70 MB .db -> excluded unless include_hibernated=True
            hib_db = conv_dir / "sess-hib.db"
            with hib_db.open("wb") as fh:
                fh.truncate(70 * 1024 * 1024)

            # 6) Already-archived old handoff session: 80 MB .db -> always excluded
            arch_db = conv_dir / "sess-arch.db"
            with arch_db.open("wb") as fh:
                fh.truncate(80 * 1024 * 1024)

            # 7) Small .db (17 MB) + HUGE .tempmediaStorage (120 MB) + high tokens (360K) -> MUST go to handoff (NOT compact!)
            media_db = conv_dir / "sess-media-bloat.db"
            with media_db.open("wb") as fh:
                fh.truncate(17 * 1024 * 1024)
            media_dir = brain_dir / "sess-media-bloat" / ".tempmediaStorage"
            media_dir.mkdir(parents=True)
            with (media_dir / "paper1.pdf").open("wb") as fh:
                fh.truncate(80 * 1024 * 1024)
            with (media_dir / "demo.mp4").open("wb") as fh:
                fh.truncate(40 * 1024 * 1024)

            self.assertEqual(
                measure_session_size_bytes("agy", "sess-big", agy_home=agy_home, agy_brain_dir=brain_dir),
                60 * 1024 * 1024,
            )
            self.assertEqual(
                measure_session_media_bytes("agy", "sess-media-bloat", agy_brain_dir=brain_dir),
                (120 * 1024 * 1024, 2),
            )
            self.assertEqual(
                measure_session_media_bytes("codex", "codex-big-1", agy_brain_dir=brain_dir),
                (0, 0),
            )
            self.assertEqual(
                measure_session_size_bytes("codex", "codex-big-1", codex_sessions_dir=root / "codex_sessions"),
                55 * 1024 * 1024,
            )
            self.assertEqual(measure_session_size_bytes("manual", "any-id"), 0)

            items = [
                {
                    "work_id": "sess-media-bloat",
                    "title": "RadClamp",
                    "source_type": "agy",
                    "state": "waiting_input",
                    "message_count": 62,
                    "worker": {"status": "idle", "used_tokens": 360_000},
                },
                {
                    "work_id": "sess-big",
                    "title": "修ci",
                    "source_type": "agy",
                    "state": "waiting_input",
                    "message_count": 32,
                    "worker": {"status": "idle", "used_tokens": 280_000},
                },
                {
                    "work_id": "sess-high-tok",
                    "title": "SwarmunityCloud",
                    "source_type": "agy",
                    "state": "waiting_input",
                    "message_count": 40,
                    "worker": {"status": "idle", "used_tokens": 320_000},
                },
                {
                    "work_id": "sess-long-msgs",
                    "title": "LongChat",
                    "source_type": "agy",
                    "state": "waiting_input",
                    "message_count": 130,
                    "worker": {"status": "idle", "used_tokens": 40_000},
                },
                {
                    "work_id": "codex-big-1",
                    "title": "CodexBig",
                    "source_type": "codex",
                    "state": "waiting_input",
                    "message_count": 20,
                    "worker": {"status": "idle", "used_tokens": 90_000},
                },
                {
                    "work_id": "sess-hib",
                    "title": "SleepingGiant",
                    "source_type": "agy",
                    "state": "hibernated",
                    "memory": {"hibernated": True},
                    "message_count": 80,
                    "worker": {"status": "hibernated", "used_tokens": 0},
                },
                {
                    "work_id": "sess-arch",
                    "title": "OldTask (旧·交接)",
                    "source_type": "agy",
                    "state": "waiting_input",
                    "message_count": 80,
                    "worker": {"status": "idle", "used_tokens": 0},
                },
                {
                    "work_id": "manual-1",
                    "title": "TodoCard",
                    "source_type": "manual",
                    "state": "idle",
                    "message_count": 200,
                },
            ]

            attach_session_sizes(
                items,
                agy_home=agy_home,
                agy_brain_dir=brain_dir,
                codex_sessions_dir=root / "codex_sessions",
                use_cache=False,
            )
            self.assertEqual(items[0]["session_size_mb"], 17.0)
            self.assertEqual(items[0]["media_size_mb"], 120.0)
            self.assertEqual(items[0]["media_file_count"], 2)
            self.assertEqual(items[1]["session_size_mb"], 60.0)
            self.assertEqual(items[4]["session_size_mb"], 55.0)

            res = classify_bloated_sessions(
                items, min_mb=50.0, min_media_mb=30.0, min_messages=120, compact_min_tokens=200_000
            )
            ho_ids = [c["work_id"] for c in res["handoff_candidates"]]
            cp_ids = [c["work_id"] for c in res["compact_candidates"]]

            # Sorted by max(db, media) desc: sess-media-bloat (120MB media), sess-big (60MB), codex-big-1 (55MB), sess-long-msgs (130 msgs)
            self.assertEqual(ho_ids, ["sess-media-bloat", "sess-big", "codex-big-1", "sess-long-msgs"])
            self.assertEqual(res["handoff_candidates"][0]["bloat_kind"], "media")
            self.assertIn("媒体缓存 120.0 MB", res["handoff_candidates"][0]["reason"])
            # sess-media-bloat (360K tokens) & sess-big (280K tokens) MUST stay in handoff bucket only!
            self.assertEqual(cp_ids, ["sess-high-tok"])

            # Including hibernated brings SleepingGiant (70MB) right behind sess-media-bloat (120MB)
            res_hib = classify_bloated_sessions(
                items, min_mb=50.0, min_media_mb=30.0, min_messages=120, compact_min_tokens=200_000, include_hibernated=True
            )
            self.assertEqual(
                [c["work_id"] for c in res_hib["handoff_candidates"]],
                ["sess-media-bloat", "sess-hib", "sess-big", "codex-big-1", "sess-long-msgs"],
            )
            self.assertEqual([c["work_id"] for c in res_hib["compact_candidates"]], ["sess-high-tok"])

    def test_normalize_agy_target_model_prevents_plan_model_not_specified(self) -> None:
        avail_models = [
            {"id": "gemini-4-neon", "name": "Gemini 4 Neon"},
            {"id": "gemini-4-carbon", "name": "Gemini 4 Carbon"},
            {"id": "claude-opus-5-5", "name": "Claude Opus 5.5"},
        ]
        avail_efforts = [{"id": "low"}, {"id": "medium"}, {"id": "high"}, {"id": "xhigh"}]

        # Case 1: None model (e.g. source had model=None or cross-engine handoff to agy)
        m1, e1 = normalize_agy_target_model_and_effort(None, "", avail_models, avail_efforts)
        self.assertEqual(m1, "gemini-4-neon")
        self.assertEqual(e1, "high")

        # Case 2: Legacy suffixed model ID (e.g. 'gemini-4-neon-high' or 'claude-opus-5-5-medium')
        m2, e2 = normalize_agy_target_model_and_effort("claude-opus-5-5-medium", "", avail_models, avail_efforts)
        self.assertEqual(m2, "claude-opus-5-5")
        self.assertEqual(e2, "medium")

        # Case 3: Unrecognized stale/foreign model ID falls back safely to a valid agy model
        m3, e3 = normalize_agy_target_model_and_effort("gpt-5.4", "", avail_models, avail_efforts)
        self.assertEqual(m3, "gemini-4-neon")
        self.assertEqual(e3, "high")

        # Case 4: Already valid model + explicit effort preserved verbatim
        m4, e4 = normalize_agy_target_model_and_effort("gemini-4-carbon", "xhigh", avail_models, avail_efforts)
        self.assertEqual(m4, "gemini-4-carbon")
        self.assertEqual(e4, "xhigh")


class TestBatchHandoffAndCompact(unittest.TestCase):
    def test_batch_handoff_and_compact_serial_execution(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            agy_home = root / "agy_home"
            conv_dir = agy_home / "conversations"
            brain_dir = agy_home / "brain"
            handoffs_dir = root / "handoffs"
            conv_dir.mkdir(parents=True)
            brain_dir.mkdir(parents=True)

            with (conv_dir / "w-big-idle.db").open("wb") as fh:
                fh.truncate(65 * 1024 * 1024)
            with (conv_dir / "w-big-run.db").open("wb") as fh:
                fh.truncate(75 * 1024 * 1024)
            with (conv_dir / "w-high-tok.db").open("wb") as fh:
                fh.truncate(10 * 1024 * 1024)

            state: dict[str, Any] = {
                "items": {
                    "w-big-idle": {
                        "work_id": "w-big-idle",
                        "title": "BigIdle",
                        "project": "Demo",
                        "cwd": str(root),
                        "source_type": "agy",
                        "state": "waiting_input",
                        "message_count": 40,
                        "worker": {"status": "idle", "used_tokens": 120_000},
                        "memory": {"priority": "normal"},
                    },
                    "w-big-run": {
                        "work_id": "w-big-run",
                        "title": "BigRunning",
                        "project": "Demo",
                        "cwd": str(root),
                        "source_type": "agy",
                        "state": "running",
                        "message_count": 50,
                        "worker": {"status": "running", "used_tokens": 180_000},
                    },
                    "w-high-tok": {
                        "work_id": "w-high-tok",
                        "title": "HighToken",
                        "project": "Demo",
                        "cwd": str(root),
                        "source_type": "agy",
                        "state": "waiting_input",
                        "message_count": 30,
                        "worker": {"status": "idle", "used_tokens": 350_000},
                    },
                },
                "sent_prompts": [],
            }

            def handler(req: httpx.Request) -> httpx.Response:
                path = req.url.path
                if req.method == "GET" and path == "/api/snapshot":
                    return httpx.Response(200, json={"items": list(state["items"].values())})
                if req.method == "GET" and path.endswith("/messages"):
                    return httpx.Response(
                        200,
                        json={
                            "total": 4,
                            "messages": [
                                {"id": "m1", "role": "user", "text": "Fix CI pipeline"},
                                {"id": "m2", "role": "assistant", "text": "Done, all green."},
                            ],
                        },
                    )
                if req.method == "POST" and path.endswith("/send"):
                    wid = path.split("/")[3]
                    payload = json.loads(req.content.decode("utf-8"))
                    prompt = str(payload.get("prompt") or "")
                    state["sent_prompts"].append((wid, prompt))
                    if prompt == "/compact":
                        state["items"][wid]["worker"]["used_tokens"] = 18_500
                        state["items"][wid]["message_count"] += 1
                    return httpx.Response(200, json={"ok": True})
                if req.method == "POST" and path == "/api/managed/new":
                    return httpx.Response(200, json={"work_id": "w-new-1", "record": {"work_id": "w-new-1"}})
                if req.method == "PATCH" and path.endswith("/memory"):
                    return httpx.Response(200, json={"ok": True})
                if req.method == "POST" and path.endswith("/hibernate"):
                    return httpx.Response(200, json={"ok": True})
                return httpx.Response(404, json={"detail": path})

            transport = httpx.MockTransport(handler)
            mgr = HandoffManager(
                lambda: "http://mock-daemon",
                handoffs_dir=handoffs_dir,
                client_factory=lambda: httpx.Client(transport=transport),
                poll_interval_sec=0.05,
                agy_brain_dir=brain_dir,
            )

            # 1) Batch compact: targets w-high-tok only, drops tokens 350K -> 18.5K
            cb = mgr.start_batch_compact(min_tokens=200_000, max_mb=50.0, wait_timeout=5.0)
            self.assertEqual(cb["total"], 1)
            deadline = time.time() + 5.0
            while time.time() < deadline:
                cur = mgr.get_batch_job(cb["batch_id"])
                assert cur is not None
                if cur["status"] != "running":
                    cb = cur
                    break
                time.sleep(0.05)
            self.assertEqual(cb["status"], "done")
            self.assertEqual(cb["done_count"], 1)
            self.assertEqual(cb["items"][0]["before_tokens"], 350_000)
            self.assertEqual(cb["items"][0]["after_tokens"], 18_500)
            self.assertIn(("w-high-tok", "/compact"), state["sent_prompts"])

            # 2) Batch handoff: picks w-big-idle (runs), skips w-big-run (running)
            hb = mgr.start_batch_handoff(min_mb=50.0, direct_fallback=True, wait_timeout=10.0)
            self.assertEqual(hb["total"], 1)
            self.assertEqual(len(hb["skipped"]), 1)
            self.assertEqual(hb["skipped"][0]["work_id"], "w-big-run")
            deadline = time.time() + 5.0
            while time.time() < deadline:
                cur = mgr.get_batch_job(hb["batch_id"])
                assert cur is not None
                if cur["status"] != "running":
                    hb = cur
                    break
                time.sleep(0.05)
            self.assertEqual(hb["status"], "done")
            self.assertEqual(hb["done_count"], 1)
            self.assertEqual(hb["items"][0]["new_work_id"], "w-new-1")


if __name__ == "__main__":
    unittest.main()
