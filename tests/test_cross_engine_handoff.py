from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import httpx

from zhongling import ctl, ui_server
from zhongling.handoff import (
    HANDOFF_START_MARKER,
    HandoffManager,
    build_local_fallback_handoff_doc,
    normalize_target_engine,
    read_agy_transcript_messages,
    read_codex_jsonl_messages,
    read_opencode_sqlite_messages,
    resolve_handoff_model_and_mode,
)


def _wait_job(mgr: HandoffManager, job_id: str, timeout: float = 5.0) -> dict[str, Any]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        j = mgr.get_job(job_id)
        if j and j.get("status") in ("done", "error"):
            return j
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish in time")


def _create_opencode_v2_db(db_path: Path, session_id: str) -> None:
    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE session_message (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            type TEXT NOT NULL,
            seq INTEGER NOT NULL,
            time_created INTEGER NOT NULL,
            time_updated INTEGER NOT NULL,
            data TEXT NOT NULL
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE session_part (
            message_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            ordinal INTEGER NOT NULL,
            type TEXT NOT NULL,
            call_id TEXT,
            time_created INTEGER NOT NULL,
            time_updated INTEGER NOT NULL,
            data TEXT NOT NULL,
            PRIMARY KEY (message_id, ordinal)
        )
        """
    )
    cur.execute(
        "INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            "msg_u1",
            session_id,
            "user",
            0,
            1000,
            1000,
            json.dumps({"text": "请帮我修复支付回调幂等校验，并补单元测试"}),
        ),
    )
    cur.execute(
        "INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            "msg_a1",
            session_id,
            "assistant",
            1,
            1010,
            1010,
            json.dumps(
                {
                    "content": [
                        {"type": "text", "text": "已定位到 pay_callback.py 第 88 行缺少订单锁。"},
                        {"type": "tool", "name": "read"},
                    ]
                }
            ),
        ),
    )
    cur.execute(
        "INSERT INTO session_part VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "msg_a1",
            session_id,
            0,
            "reasoning",
            None,
            1011,
            1011,
            json.dumps({"type": "reasoning", "text": "internal thought should be ignored"}),
        ),
    )
    cur.execute(
        "INSERT INTO session_part VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "msg_a1",
            session_id,
            1,
            "text",
            None,
            1012,
            1012,
            json.dumps({"type": "text", "text": "下一步只需给 webhook_handler 加上唯一事务键并跑 pytest。"}),
        ),
    )
    conn.commit()
    conn.close()


def _create_opencode_legacy_db(db_path: Path, session_id: str) -> None:
    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE message (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            time_created INTEGER NOT NULL,
            time_updated INTEGER NOT NULL,
            data TEXT NOT NULL
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE part (
            id TEXT PRIMARY KEY,
            message_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            time_created INTEGER NOT NULL,
            time_updated INTEGER NOT NULL,
            data TEXT NOT NULL
        )
        """
    )
    cur.execute(
        "INSERT INTO message VALUES (?, ?, ?, ?, ?)",
        ("m1", session_id, 100, 100, json.dumps({"role": "user"})),
    )
    cur.execute(
        "INSERT INTO message VALUES (?, ?, ?, ?, ?)",
        ("m2", session_id, 200, 200, json.dumps({"role": "assistant"})),
    )
    cur.execute(
        "INSERT INTO part VALUES (?, ?, ?, ?, ?, ?)",
        ("p1", "m1", session_id, 101, 101, json.dumps({"type": "text", "text": "旧版 schema 用户问题"})),
    )
    cur.execute(
        "INSERT INTO part VALUES (?, ?, ?, ?, ?, ?)",
        ("p2", "m2", session_id, 201, 201, json.dumps({"type": "text", "text": "旧版 schema 助手结论"})),
    )
    conn.commit()
    conn.close()


class CrossEngineHandoffTests(unittest.TestCase):
    def test_engine_normalization_and_model_mode_mapping(self) -> None:
        self.assertEqual(normalize_target_engine("", "opencode"), "opencode")
        self.assertEqual(normalize_target_engine("AGY", "opencode"), "agy")
        with self.assertRaises(ValueError):
            normalize_target_engine("unknown", "agy")

        # Same engine keeps source model & mode unless overridden
        m, mode = resolve_handoff_model_and_mode(
            source_engine="agy",
            target_engine="agy",
            source_model="gemini-4-neon-high",
            source_mode="plan",
            target_model="",
        )
        self.assertEqual(m, "gemini-4-neon-high")
        self.assertEqual(mode, "plan")

        # Cross engine: opencode -> agy strips incompatible opencode model & sets mode=auto
        m2, mode2 = resolve_handoff_model_and_mode(
            source_engine="opencode",
            target_engine="agy",
            source_model="opencode-go/glm-5.2",
            source_mode="build",
            target_model="",
        )
        self.assertIsNone(m2)
        self.assertEqual(mode2, "auto")

        # Cross engine with explicit target_model uses it
        m3, mode3 = resolve_handoff_model_and_mode(
            source_engine="agy",
            target_engine="opencode",
            source_model="gemini-4-neon-high",
            source_mode="auto",
            target_model="opencode-go/glm-5.2",
        )
        self.assertEqual(m3, "opencode-go/glm-5.2")
        self.assertEqual(mode3, "build")

        # Cross engine: agy -> codex strips model & sets mode=auto
        m4, mode4 = resolve_handoff_model_and_mode(
            source_engine="agy",
            target_engine="codex",
            source_model="gemini-4-neon-high",
            source_mode="accept-edits",
            target_model="",
        )
        self.assertIsNone(m4)
        self.assertEqual(mode4, "auto")

    def test_cross_engine_opencode_to_agy_normal_handoff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoffs_dir = Path(tmp) / "handoffs"
            calls: list[tuple[str, str, Any]] = []
            state = {"sent": False}

            def handler(request: httpx.Request) -> httpx.Response:
                path = request.url.path
                method = request.method
                payload = json.loads(request.content.decode("utf-8")) if request.content else None
                calls.append((method, path, payload))

                if method == "GET" and path == "/api/snapshot":
                    return httpx.Response(
                        200,
                        json={
                            "items": [
                                {
                                    "work_id": "ses_oc_1001",
                                    "source_type": "opencode",
                                    "title": "重构支付网关",
                                    "project": "billing",
                                    "cwd": "/tmp/billing",
                                    "state": "waiting_input",
                                    "model": "opencode-go/glm-5.2",
                                    "mode": "build",
                                    "message_count": 22 if state["sent"] else 20,
                                    "worker": {
                                        "status": "idle",
                                        "model": "opencode-go/glm-5.2",
                                        "mode": "build",
                                    },
                                    "memory": {"ideas": []},
                                }
                            ]
                        },
                    )
                if method == "GET" and path == "/api/managed/ses_oc_1001/messages":
                    return httpx.Response(200, json={"total": 20, "messages": [{"id": "m1", "role": "assistant", "text": "ok"}]})
                if method == "POST" and path == "/api/managed/ses_oc_1001/send":
                    for line in payload["prompt"].splitlines():
                        if "handoff_ses_oc_1001" in line:
                            p = Path(line.split("`")[1])
                            p.parent.mkdir(parents=True, exist_ok=True)
                            p.write_text("# 跨引擎交接文档\n\n" + ("1. 铁律与当前代码基线详情说明\n" * 8), encoding="utf-8")
                    state["sent"] = True
                    return httpx.Response(200, json={"ok": True})
                if method == "POST" and path == "/api/managed/new":
                    return httpx.Response(200, json={"work_id": "agy-new-2002", "title": payload["title"]})
                if method == "PATCH" and path.endswith("/memory"):
                    return httpx.Response(200, json={"ok": True})
                if method == "POST" and path.endswith("/hibernate"):
                    return httpx.Response(200, json={"hibernated": True})
                return httpx.Response(404)

            mgr = HandoffManager(
                lambda: "http://127.0.0.1:3722",
                handoffs_dir=handoffs_dir,
                client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)),
                poll_interval_sec=0.05,
            )

            started = mgr.start_handoff(
                "ses_oc_1001",
                target_engine="agy",
                next_focus="跑完支付网关全量测试",
            )
            done = _wait_job(mgr, started["job_id"])

            self.assertEqual(done["status"], "done")
            self.assertEqual(done["source_engine"], "opencode")
            self.assertEqual(done["target_engine"], "agy")
            self.assertEqual(done["target_model"], "")
            self.assertFalse(done["fallback_used"])
            self.assertEqual(done["new_work_id"], "agy-new-2002")

            new_call = next(p for m, u, p in calls if m == "POST" and u == "/api/managed/new")
            self.assertEqual(new_call["engine"], "agy")
            self.assertIsNone(new_call["model"])
            self.assertEqual(new_call["mode"], "auto")
            self.assertIn("OpenCode", new_call["prompt"])
            self.assertIn("agy", new_call["prompt"])

            new_patch = next(p for m, u, p in calls if m == "PATCH" and u == "/api/managed/agy-new-2002/memory")
            self.assertTrue(new_patch["recap_one_line"].startswith("已接棒"))
            self.assertIn("OpenCode → agy", new_patch["current_status_note"])

            old_patch = next(p for m, u, p in calls if m == "PATCH" and u == "/api/managed/ses_oc_1001/memory")
            self.assertIn("OpenCode → agy", old_patch["current_status_note"])

    def test_error_opencode_session_falls_back_to_readonly_sqlite_v2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoffs_dir = Path(tmp) / "handoffs"
            db_path = Path(tmp) / "opencode.db"
            sid = "ses_v2_quota_dead"
            _create_opencode_v2_db(db_path, sid)

            calls: list[tuple[str, str, Any]] = []

            def handler(request: httpx.Request) -> httpx.Response:
                path = request.url.path
                method = request.method
                payload = json.loads(request.content.decode("utf-8")) if request.content else None
                calls.append((method, path, payload))

                if method == "GET" and path == "/api/snapshot":
                    return httpx.Response(
                        200,
                        json={
                            "items": [
                                {
                                    "work_id": sid,
                                    "source_type": "opencode",
                                    "title": "支付回调幂等",
                                    "project": "pay",
                                    "cwd": "/tmp/pay",
                                    "state": "error",
                                    "model": "opencode-go/glm-5.2",
                                    "mode": "build",
                                    "message_count": 0,
                                    "worker": {
                                        "status": "error",
                                        "last_error": "429 monthly quota exhausted",
                                        "model": "opencode-go/glm-5.2",
                                    },
                                    "memory": {
                                        "recap_one_line": "已定位 pay_callback 缺锁问题",
                                        "recap_paragraph": "已完成日志排查并确定在 webhook_handler 补幂等事务键。",
                                        "current_status_note": "OpenCode 第三方额度耗尽",
                                        "ideas": [
                                            {"id": "d1", "text": "补并发重放单测", "status": "draft"},
                                        ],
                                    },
                                }
                            ]
                        },
                    )
                if method == "GET" and path == f"/api/managed/{sid}/messages":
                    # Simulate unloaded session_v2 returning empty from in-memory endpoint
                    return httpx.Response(200, json={"total": 0, "messages": []})
                if method == "POST" and path == f"/api/managed/{sid}/send":
                    raise AssertionError("Should not call /send when source session is already in error state")
                if method == "POST" and path == "/api/managed/new":
                    return httpx.Response(200, json={"work_id": "agy-rescued-1", "title": payload["title"]})
                if method == "PATCH" and path.endswith("/memory"):
                    return httpx.Response(200, json={"ok": True})
                if method == "POST" and path.endswith("/ideas"):
                    return httpx.Response(200, json={"ok": True})
                if method == "POST" and path.endswith("/hibernate"):
                    return httpx.Response(200, json={"hibernated": True})
                return httpx.Response(404)

            mgr = HandoffManager(
                lambda: "http://127.0.0.1:3722",
                handoffs_dir=handoffs_dir,
                client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)),
                poll_interval_sec=0.05,
                opencode_db_path=db_path,
            )

            started = mgr.start_handoff(
                sid,
                target_engine="agy",
                target_model="gemini-4-neon-high",
                next_focus="完成幂等锁并跑 pytest",
            )
            done = _wait_job(mgr, started["job_id"])

            self.assertEqual(done["status"], "done")
            self.assertTrue(done["fallback_used"])
            self.assertEqual(done["fallback_reason"], "source_error_state")
            self.assertEqual(done["source_engine"], "opencode")
            self.assertEqual(done["target_engine"], "agy")
            self.assertEqual(done["target_model"], "gemini-4-neon-high")
            self.assertFalse(any(m == "POST" and u == f"/api/managed/{sid}/send" for m, u, _ in calls))

            saved_doc = Path(done["handoff_path"]).read_text(encoding="utf-8")
            self.assertIn("## 1. 协作定位与铁律", saved_doc)
            self.assertIn("## 5. 下一步直接行动", saved_doc)
            self.assertIn("支付回调幂等校验", saved_doc)
            self.assertIn("pay_callback.py 第 88 行", saved_doc)
            self.assertIn("webhook_handler 加上唯一事务键", saved_doc)
            self.assertNotIn("internal thought should be ignored", saved_doc)
            self.assertIn("429 monthly quota exhausted", saved_doc)
            self.assertIn("补并发重放单测", saved_doc)

            new_call = next(p for m, u, p in calls if m == "POST" and u == "/api/managed/new")
            self.assertEqual(new_call["engine"], "agy")
            self.assertEqual(new_call["model"], "gemini-4-neon-high")
            self.assertEqual(new_call["mode"], "auto")

    def test_send_failure_agy_to_codex_triggers_messages_fallback_and_inlines_doc(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoffs_dir = Path(tmp) / "zhongling" / "handoffs"
            other_cwd = Path(tmp) / "repo_a"
            other_cwd.mkdir(parents=True, exist_ok=True)
            calls: list[tuple[str, str, Any]] = []

            def handler(request: httpx.Request) -> httpx.Response:
                path = request.url.path
                method = request.method
                payload = json.loads(request.content.decode("utf-8")) if request.content else None
                calls.append((method, path, payload))

                if method == "GET" and path == "/api/snapshot":
                    return httpx.Response(
                        200,
                        json={
                            "items": [
                                {
                                    "work_id": "agy-src-77",
                                    "source_type": "agy",
                                    "title": "修模型导出",
                                    "project": "cad",
                                    "cwd": str(other_cwd),
                                    "state": "waiting_input",
                                    "model": "gemini-4-neon-high",
                                    "mode": "accept-edits",
                                    "message_count": 6,
                                    "worker": {"status": "idle", "model": "gemini-4-neon-high"},
                                    "memory": {"recap_one_line": "正在修 STEP 导出法线翻转", "ideas": []},
                                }
                            ]
                        },
                    )
                if method == "GET" and path == "/api/managed/agy-src-77/messages":
                    return httpx.Response(
                        200,
                        json={
                            "total": 2,
                            "messages": [
                                {"id": "m1", "role": "user", "text": "修复 export_step.py 的法线方向问题"},
                                {"id": "m2", "role": "assistant", "text": "已确认面片绕序反了，只剩导出后校验脚本未补。"},
                            ],
                        },
                    )
                if method == "POST" and path == "/api/managed/agy-src-77/send":
                    # Simulate sudden API / quota failure when sending handoff prompt
                    return httpx.Response(503, json={"detail": "upstream quota exceeded"})
                if method == "POST" and path == "/api/managed/new":
                    return httpx.Response(200, json={"work_id": "codex-dst-88", "title": payload["title"]})
                if method == "PATCH" and path.endswith("/memory"):
                    return httpx.Response(200, json={"ok": True})
                if method == "POST" and path.endswith("/hibernate"):
                    return httpx.Response(200, json={"hibernated": True})
                return httpx.Response(404)

            mgr = HandoffManager(
                lambda: "http://127.0.0.1:3722",
                handoffs_dir=handoffs_dir,
                client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)),
                poll_interval_sec=0.05,
            )

            started = mgr.start_handoff("agy-src-77", target_engine="codex")
            done = _wait_job(mgr, started["job_id"])

            self.assertEqual(done["status"], "done")
            self.assertTrue(done["fallback_used"])
            self.assertEqual(done["fallback_reason"], "send_failed")
            self.assertEqual(done["target_engine"], "codex")

            new_call = next(p for m, u, p in calls if m == "POST" and u == "/api/managed/new")
            self.assertEqual(new_call["engine"], "codex")
            self.assertIsNone(new_call["model"])
            self.assertEqual(new_call["mode"], "auto")
            # Cross-workspace Codex target must inline the generated handoff document
            self.assertIn(HANDOFF_START_MARKER, new_call["prompt"])
            self.assertIn("export_step.py", new_call["prompt"])
            self.assertIn("面片绕序反了", new_call["prompt"])

    def test_readonly_disk_readers_and_length_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1) Legacy OpenCode SQLite reader
            legacy_db = root / "legacy.db"
            _create_opencode_legacy_db(legacy_db, "ses_legacy_1")
            legacy_msgs = read_opencode_sqlite_messages("ses_legacy_1", db_path=legacy_db)
            self.assertEqual(len(legacy_msgs), 2)
            self.assertEqual(legacy_msgs[0]["role"], "user")
            self.assertIn("旧版 schema 用户问题", legacy_msgs[0]["text"])

            # 2) Codex rollout JSONL reader (filters <environment_context> wrapper)
            codex_dir = root / "codex_sessions" / "2026" / "12" / "24"
            codex_dir.mkdir(parents=True, exist_ok=True)
            rollout = codex_dir / "rollout-2026-12-24-codex-uuid-999.jsonl"
            rollout.write_text(
                "\n".join(
                    [
                        json.dumps({"type": "session_meta", "payload": {"session_id": "codex-uuid-999"}}),
                        json.dumps(
                            {
                                "type": "response_item",
                                "payload": {
                                    "type": "message",
                                    "role": "user",
                                    "content": [{"type": "input_text", "text": "<environment_context><cwd>/tmp</cwd></environment_context>"}],
                                },
                            }
                        ),
                        json.dumps(
                            {
                                "type": "response_item",
                                "payload": {
                                    "type": "message",
                                    "role": "user",
                                    "content": [{"type": "input_text", "text": "帮我排查登录接口 500"}],
                                },
                            }
                        ),
                        json.dumps(
                            {
                                "type": "response_item",
                                "payload": {
                                    "type": "message",
                                    "role": "assistant",
                                    "content": [{"type": "output_text", "text": "根因是 JWT secret 未配置默认回退"}],
                                },
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            codex_msgs = read_codex_jsonl_messages("codex-uuid-999", sessions_dir=root / "codex_sessions")
            self.assertEqual(len(codex_msgs), 2)
            self.assertEqual(codex_msgs[0]["text"], "帮我排查登录接口 500")
            self.assertEqual(codex_msgs[1]["text"], "根因是 JWT secret 未配置默认回退")

            # 3) agy transcript.jsonl reader
            brain = root / "brain"
            logs = brain / "agy-uuid-555" / ".system_generated" / "logs"
            logs.mkdir(parents=True, exist_ok=True)
            (logs / "transcript.jsonl").write_text(
                json.dumps({"type": "USER_INPUT", "content": "优化前端构建速度"})
                + "\n"
                + json.dumps({"type": "PLANNER_RESPONSE", "content": "已拆分 vendor chunk，构建耗时减半"})
                + "\n",
                encoding="utf-8",
            )
            agy_msgs = read_agy_transcript_messages("agy-uuid-555", brain_dir=brain)
            self.assertEqual(len(agy_msgs), 2)
            self.assertIn("优化前端构建速度", agy_msgs[0]["text"])

            # 4) Length-bounded fallback markdown builder
            huge_msgs = [
                {"role": "user", "text": "最初核心目标：完成跨引擎交接"},
                *[
                    {"role": "assistant" if i % 2 else "user", "text": f"轮次 {i}：" + ("长内容详情" * 200)}
                    for i in range(40)
                ],
            ]
            doc = build_local_fallback_handoff_doc(
                item={"work_id": "w1", "title": "超长会话", "cwd": "/tmp/app"},
                messages=huge_msgs,
                source_engine="opencode",
                target_engine="agy",
                max_total_chars=6000,
            )
            self.assertLessEqual(len(doc), 6000)
            self.assertIn("最初核心目标：完成跨引擎交接", doc)
            self.assertIn("## 1. 协作定位与铁律", doc)
            self.assertIn("## 5. 下一步直接行动", doc)

    def test_ui_route_and_ctl_cli_passthrough(self) -> None:
        # 1) FastAPI route /api/managed/{work_id}/handoff
        fake_mgr = mock.MagicMock()
        fake_mgr.start_handoff.return_value = {
            "job_id": "ho_test123",
            "status": "running",
            "source_engine": "opencode",
            "target_engine": "agy",
            "target_model": "gemini-4-neon-high",
            "fallback_used": False,
        }
        old_mgr = ui_server.handoff_mgr
        ui_server.handoff_mgr = fake_mgr
        try:
            async def _invoke() -> httpx.Response:
                transport = httpx.ASGITransport(app=ui_server.app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
                    return await ac.post(
                        "/api/managed/ses_oc_1/handoff",
                        json={
                            "next_focus": "接手修 bug",
                            "new_title": "新接棒",
                            "hibernate_old": False,
                            "target_engine": "agy",
                            "target_model": "gemini-4-neon-high",
                            "direct_fallback": True,
                        },
                    )

            resp = asyncio.run(_invoke())
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertTrue(body["ok"])
            self.assertEqual(body["job"]["target_engine"], "agy")
            fake_mgr.start_handoff.assert_called_once_with(
                "ses_oc_1",
                next_focus="接手修 bug",
                new_title="新接棒",
                hibernate_old=False,
                target_engine="agy",
                target_model="gemini-4-neon-high",
                direct_fallback=True,
            )
        finally:
            ui_server.handoff_mgr = old_mgr

        # 2) ctl handoff --engine --model --direct-fallback
        captured: list[tuple[str, str, Any]] = []

        def fake_req(method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 30.0) -> Any:
            captured.append((method, path, body))
            if method == "GET" and path == "/api/snapshot":
                return {"items": [{"work_id": "ses_oc_abc12345", "title": "测试卡片"}]}
            if method == "POST" and path == "/api/managed/ses_oc_abc12345/handoff":
                return {"ok": True, "job": {"job_id": "ho_cli1", "status": "done", "target_engine": "codex"}}
            return {}

        with mock.patch.object(ctl, "_req", side_effect=fake_req), mock.patch("builtins.print"):
            with mock.patch(
                "sys.argv",
                [
                    "ctl",
                    "handoff",
                    "ses_oc_abc",
                    "--engine",
                    "codex",
                    "--model",
                    "gpt-5.4",
                    "--direct-fallback",
                    "--next",
                    "继续收尾",
                    "--no-hibernate",
                ],
            ):
                ctl.main()

        post_call = next(b for m, p, b in captured if m == "POST" and p == "/api/managed/ses_oc_abc12345/handoff")
        self.assertEqual(post_call["target_engine"], "codex")
        self.assertEqual(post_call["target_model"], "gpt-5.4")
        self.assertTrue(post_call["direct_fallback"])
        self.assertFalse(post_call["hibernate_old"])
        self.assertEqual(post_call["next_focus"], "继续收尾")


if __name__ == "__main__":
    unittest.main()
