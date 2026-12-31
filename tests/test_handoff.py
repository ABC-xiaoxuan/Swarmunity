from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

import httpx

from zhongling.handoff import (
    HANDOFF_END_MARKER,
    HANDOFF_START_MARKER,
    HandoffManager,
    build_handoff_doc_prompt,
    build_successor_prompt,
    clean_successor_title,
    extract_handoff_fallback_text,
    make_archived_title,
)


def _wait_job(mgr: HandoffManager, job_id: str, timeout: float = 5.0) -> dict[str, Any]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        j = mgr.get_job(job_id)
        if j and j.get("status") in ("done", "error"):
            return j
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish in time")


class HandoffTests(unittest.TestCase):
    def test_title_helpers_and_fallback_extraction(self) -> None:
        self.assertEqual(clean_successor_title("李跃然 (旧·交接)"), "李跃然")
        self.assertEqual(make_archived_title("李跃然 (旧·交接)"), "李跃然 (旧·交接)")
        self.assertEqual(make_archived_title("李跃然"), "李跃然 (旧·交接)")

        body = "# Handoff\n" + ("重要上下文细节与路径说明 " * 10)
        wrapped = f"前情说明\n{HANDOFF_START_MARKER}\n{body}\n{HANDOFF_END_MARKER}\n完成"
        self.assertEqual(extract_handoff_fallback_text(wrapped), body.strip())
        self.assertEqual(extract_handoff_fallback_text("太短"), "")

    def test_handoff_full_flow_with_disk_file_and_memory_migration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoffs_dir = Path(tmp) / "handoffs"
            calls: list[tuple[str, str, Any]] = []
            state = {"phase": "idle", "msg_count": 82, "written_path": None}

            def handler(request: httpx.Request) -> httpx.Response:
                path = request.url.path
                method = request.method
                payload = json.loads(request.content.decode("utf-8")) if request.content else None
                calls.append((method, path, payload))

                if method == "GET" and path == "/api/snapshot":
                    st = state["phase"]
                    if st == "running_once":
                        state["phase"] = "waiting_input"
                        state["msg_count"] = 84
                    return httpx.Response(
                        200,
                        json={
                            "items": [
                                {
                                    "work_id": "old-work-1234",
                                    "source_type": "agy",
                                    "title": "李跃然",
                                    "project": "poseman",
                                    "cwd": r"G:\poseman",
                                    "state": "running" if st == "running_once" else "waiting_input",
                                    "model": "gemini-pro",
                                    "mode": "auto",
                                    "message_count": state["msg_count"],
                                    "worker": {
                                        "status": "running" if st == "running_once" else "idle",
                                        "model": "gemini-pro",
                                        "mode": "auto",
                                    },
                                    "memory": {
                                        "auto_approve": True,
                                        "priority": "high",
                                        "auto_queue_ideas": True,
                                        "ideas": [
                                            {"id": "i1", "text": "已发过的草稿", "status": "sent"},
                                            {"id": "i2", "text": "顺带测一下 B-Boy 倒立", "status": "ready"},
                                            {"id": "i3", "text": "记得检查侧面视口", "status": "draft"},
                                        ],
                                    },
                                }
                            ]
                        },
                    )
                if method == "GET" and path == "/api/managed/old-work-1234/messages":
                    return httpx.Response(
                        200,
                        json={"total": state["msg_count"], "messages": [{"id": "m80", "role": "assistant", "text": "ok"}]},
                    )
                if method == "POST" and path == "/api/managed/old-work-1234/send":
                    # Simulate old session writing handoff.md to the requested target path
                    prompt_txt = payload["prompt"]
                    for line in prompt_txt.splitlines():
                        if "handoff_old-work" in line:
                            p_str = line.split("`")[1]
                            p = Path(p_str)
                            p.parent.mkdir(parents=True, exist_ok=True)
                            p.write_text("# 李跃然交接文档\n\n" + ("精确根因与远端路径说明\n" * 8), encoding="utf-8")
                            state["written_path"] = p
                    state["phase"] = "running_once"
                    return httpx.Response(200, json={"ok": True})
                if method == "POST" and path == "/api/managed/new":
                    return httpx.Response(200, json={"work_id": "new-work-9999", "title": payload["title"]})
                if method == "PATCH" and path.endswith("/memory"):
                    return httpx.Response(200, json={"ok": True})
                if method == "POST" and path == "/api/managed/new-work-9999/ideas":
                    return httpx.Response(200, json={"ok": True})
                if method == "POST" and path == "/api/managed/old-work-1234/hibernate":
                    return httpx.Response(200, json={"hibernated": True})
                return httpx.Response(404, json={"detail": "unexpected route"})

            transport = httpx.MockTransport(handler)
            mgr = HandoffManager(
                lambda: "http://127.0.0.1:3722",
                handoffs_dir=handoffs_dir,
                client_factory=lambda: httpx.Client(transport=transport),
                poll_interval_sec=0.05,
            )

            started = mgr.start_handoff("old-work-1234", next_focus="跟 Codex 商量防滑方案")
            done = _wait_job(mgr, started["job_id"])

            self.assertEqual(done["status"], "done")
            self.assertEqual(done["new_work_id"], "new-work-9999")
            self.assertTrue(Path(done["handoff_path"]).is_file())

            # Verify new session inherited engine/cwd/project/model/mode and referenced handoff doc
            new_call = next(p for m, u, p in calls if m == "POST" and u == "/api/managed/new")
            self.assertEqual(new_call["engine"], "agy")
            self.assertEqual(new_call["cwd"], r"G:\poseman")
            self.assertEqual(new_call["project"], "poseman")
            self.assertEqual(new_call["title"], "李跃然")
            self.assertEqual(new_call["model"], "gemini-pro")
            self.assertIn(done["handoff_path"], new_call["prompt"])
            self.assertIn("跟 Codex 商量防滑方案", new_call["prompt"])
            self.assertNotIn(HANDOFF_START_MARKER, new_call["prompt"])

            new_patch = next(p for m, u, p in calls if m == "PATCH" and u == "/api/managed/new-work-9999/memory")
            self.assertEqual(new_patch["recap_one_line"], "已接棒：跟 Codex 商量防滑方案")
            self.assertTrue(bool(new_patch.get("last_distilled_at")))

            # Verify unconsumed ideas migrated as 'draft' (not 'ready', and 'sent' skipped)
            migrated_ideas = [p for m, u, p in calls if m == "POST" and u == "/api/managed/new-work-9999/ideas"]
            self.assertEqual(len(migrated_ideas), 2)
            self.assertTrue(all(it["status"] == "draft" for it in migrated_ideas))

            # Verify old session renamed and hibernated
            old_patch = next(p for m, u, p in calls if m == "PATCH" and u == "/api/managed/old-work-1234/memory")
            self.assertEqual(old_patch["title"], "李跃然 (旧·交接)")
            self.assertTrue(any(m == "POST" and u == "/api/managed/old-work-1234/hibernate" for m, u, _ in calls))

    def test_handoff_fallback_from_inline_reply_when_sandbox_blocks_file_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoffs_dir = Path(tmp) / "handoffs"
            state = {"sent": False}
            calls: list[tuple[str, str, Any]] = []
            inline_doc = "# Codex 交接文档\n\n" + ("1. 铁律与路径说明与代码基线实测数据。\n" * 6)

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
                                    "work_id": "codex-1",
                                    "source_type": "codex",
                                    "title": "修CI",
                                    "project": "clight",
                                    "cwd": r"G:\clight",
                                    "state": "waiting_input",
                                    "message_count": 72 if state["sent"] else 70,
                                    "worker": {"status": "idle"},
                                    "memory": {"ideas": []},
                                }
                            ]
                        },
                    )
                if method == "GET" and path == "/api/managed/codex-1/messages":
                    if not state["sent"]:
                        return httpx.Response(200, json={"total": 70, "messages": [{"id": "m1", "role": "assistant", "text": "prev"}]})
                    return httpx.Response(
                        200,
                        json={
                            "total": 72,
                            "messages": [
                                {"id": "m1", "role": "assistant", "text": "prev"},
                                {
                                    "id": "m2",
                                    "role": "assistant",
                                    "text": f"沙箱限制无法写外部路径：\n{HANDOFF_START_MARKER}\n{inline_doc}\n{HANDOFF_END_MARKER}",
                                },
                            ],
                        },
                    )
                if method == "POST" and path == "/api/managed/codex-1/send":
                    state["sent"] = True
                    return httpx.Response(200, json={"ok": True})
                if method == "POST" and path == "/api/managed/new":
                    return httpx.Response(200, json={"work_id": "codex-2", "title": "修CI"})
                if method == "PATCH" and path.endswith("/memory"):
                    return httpx.Response(200, json={"ok": True})
                if method == "POST" and path.endswith("/hibernate"):
                    return httpx.Response(200, json={"hibernated": True})
                return httpx.Response(404)

            transport = httpx.MockTransport(handler)
            mgr = HandoffManager(
                lambda: "http://127.0.0.1:3722",
                handoffs_dir=handoffs_dir,
                client_factory=lambda: httpx.Client(transport=transport),
                poll_interval_sec=0.05,
            )

            started = mgr.start_handoff("codex-1")
            done = _wait_job(mgr, started["job_id"])
            self.assertEqual(done["status"], "done")
            self.assertEqual(done["new_work_id"], "codex-2")
            saved = Path(done["handoff_path"]).read_text(encoding="utf-8")
            self.assertIn("Codex 交接文档", saved)

            # Cross-workspace Codex / sandbox fallback must inline the handoff doc in successor prompt
            new_call = next(p for m, u, p in calls if m == "POST" and u == "/api/managed/new")
            self.assertIn(HANDOFF_START_MARKER, new_call["prompt"])
            self.assertIn("Codex 交接文档", new_call["prompt"])
            self.assertIn(done["handoff_path"], new_call["prompt"])

            # Neutral recap_one_line (never stuck on "正在读取交接文档")
            new_patch = next(p for m, u, p in calls if m == "PATCH" and u == "/api/managed/codex-2/memory")
            self.assertEqual(new_patch["recap_one_line"], "已接棒自「修CI」，交接文档已就绪")
            self.assertNotIn("正在读取", new_patch["recap_one_line"])

    def test_codex_cross_workspace_inlines_even_when_disk_write_succeeded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoffs_dir = Path(tmp) / "zhongling" / "handoffs"
            other_cwd = Path(tmp) / "other_repo"
            other_cwd.mkdir(parents=True, exist_ok=True)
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
                                    "work_id": "codex-disk-1",
                                    "source_type": "codex",
                                    "title": "跨仓Codex",
                                    "cwd": str(other_cwd),
                                    "state": "waiting_input",
                                    "message_count": 72 if state["sent"] else 70,
                                    "worker": {"status": "idle"},
                                    "memory": {"ideas": []},
                                }
                            ]
                        },
                    )
                if method == "GET" and path == "/api/managed/codex-disk-1/messages":
                    return httpx.Response(200, json={"total": 70, "messages": [{"id": "m1", "role": "assistant", "text": "ok"}]})
                if method == "POST" and path == "/api/managed/codex-disk-1/send":
                    for line in payload["prompt"].splitlines():
                        if "handoff_codex-disk" in line:
                            p = Path(line.split("`")[1])
                            p.parent.mkdir(parents=True, exist_ok=True)
                            p.write_text("# 跨仓交接\n\n" + ("精确路径与基线数据\n" * 8), encoding="utf-8")
                    state["sent"] = True
                    return httpx.Response(200, json={"ok": True})
                if method == "POST" and path == "/api/managed/new":
                    return httpx.Response(200, json={"work_id": "codex-disk-2", "title": "跨仓Codex"})
                if method == "PATCH" and path.endswith("/memory"):
                    return httpx.Response(200, json={"ok": True})
                if method == "POST" and path.endswith("/hibernate"):
                    return httpx.Response(200, json={"hibernated": True})
                return httpx.Response(404)

            transport = httpx.MockTransport(handler)
            mgr = HandoffManager(
                lambda: "http://127.0.0.1:3722",
                handoffs_dir=handoffs_dir,
                client_factory=lambda: httpx.Client(transport=transport),
                poll_interval_sec=0.05,
            )
            started = mgr.start_handoff("codex-disk-1")
            done = _wait_job(mgr, started["job_id"])
            self.assertEqual(done["status"], "done")
            new_call = next(p for m, u, p in calls if m == "POST" and u == "/api/managed/new")
            self.assertIn(HANDOFF_START_MARKER, new_call["prompt"])
            self.assertIn("精确路径与基线数据", new_call["prompt"])

    def test_handoff_rejects_running_and_manual_sessions(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"work_id": "m1", "source_type": "manual", "title": "备忘", "state": "idle"},
                        {"work_id": "r1", "source_type": "agy", "title": "跑着", "state": "running", "worker": {"status": "running"}},
                    ]
                },
            )

        transport = httpx.MockTransport(handler)
        mgr = HandoffManager(lambda: "http://127.0.0.1:3722", client_factory=lambda: httpx.Client(transport=transport))
        with self.assertRaises(ValueError):
            mgr.start_handoff("m1")
        with self.assertRaises(ValueError):
            mgr.start_handoff("r1")
        with self.assertRaises(KeyError):
            mgr.start_handoff("missing")

    def test_handoff_remote_to_local_strips_ssh_label_and_sets_local_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoffs_dir = Path(tmp) / "handoffs"
            local_dir = Path(tmp) / "local_paper"
            local_dir.mkdir(parents=True, exist_ok=True)
            calls: list[tuple[str, str, dict]] = []

            def handler(request: httpx.Request) -> httpx.Response:
                body = json.loads(request.content.decode("utf-8")) if request.content else {}
                calls.append((request.method, request.url.path, body))
                if request.url.path == "/api/snapshot":
                    return httpx.Response(
                        200,
                        json={
                            "items": [
                                {
                                    "work_id": "rem-1",
                                    "source_type": "codex",
                                    "title": "LightSamplerUpgrade (wuyou)",
                                    "project": "lightsampler",
                                    "cwd": "/home/wuyou/lightsampler",
                                    "ssh_host": "wuyou",
                                    "ssh_label": "wuyou",
                                    "state": "waiting_input",
                                    "message_count": 12,
                                    "worker": {"status": "idle"},
                                    "memory": {"ssh_host": "wuyou", "ssh_label": "wuyou"},
                                }
                            ]
                        },
                    )
                if request.url.path == "/api/managed/rem-1/messages":
                    return httpx.Response(
                        200,
                        json={
                            "total": 2,
                            "messages": [
                                {"id": "u1", "role": "user", "text": "编译论文 PDF"},
                                {"id": "a1", "role": "assistant", "text": "已完成 main.pdf"},
                            ],
                        },
                    )
                if request.url.path == "/api/managed/new":
                    return httpx.Response(200, json={"work_id": "loc-2"})
                if request.url.path.startswith("/api/managed/"):
                    return httpx.Response(200, json={"ok": True})
                return httpx.Response(404)

            transport = httpx.MockTransport(handler)
            mgr = HandoffManager(
                lambda: "http://127.0.0.1:3722",
                handoffs_dir=handoffs_dir,
                client_factory=lambda: httpx.Client(transport=transport),
                poll_interval_sec=0.02,
            )
            started = mgr.start_handoff(
                "rem-1",
                target_engine="agy",
                target_ssh_host="",
                target_cwd=str(local_dir),
                direct_fallback=True,
            )
            done = _wait_job(mgr, started["job_id"])
            self.assertEqual(done["status"], "done")
            new_call = next(p for m, u, p in calls if m == "POST" and u == "/api/managed/new")
            self.assertEqual(new_call["ssh_host"], "")
            self.assertEqual(new_call["cwd"], str(local_dir))
            self.assertEqual(new_call["title"], "LightSamplerUpgrade")
            self.assertEqual(new_call["engine"], "agy")
            self.assertIn("wuyou", new_call["prompt"])
            self.assertIn("/home/wuyou/lightsampler", new_call["prompt"])


if __name__ == "__main__":
    unittest.main()
