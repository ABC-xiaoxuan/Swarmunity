"""Unit & API tests for general file upload, path safety, work-session files, and assistant files."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from zhongling import assistant_session as asst
from zhongling import codex_backend as cb
from zhongling import daemon
from zhongling import store as store_mod
from zhongling import swarm as swarm_mod
from zhongling import ui_server
from zhongling import uploads


class GeneralFileUploadEndpointTests(unittest.TestCase):
    def test_ui_and_daemon_upload_and_download_range(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            up_dir = data_dir / "uploads"

            samples = [
                ("季度报表.xlsx", b"PK\x03\x04fake-xlsx-content-0123456789", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                ("metrics.csv", b"col1,col2\n1,2\n3,4\n", "text/csv; charset=utf-8"),
                ("spec.pdf", b"%PDF-1.7\nfake-pdf-body\n", "application/pdf"),
            ]

            with (
                mock.patch.object(ui_server, "UPLOADS_DIR", up_dir),
                mock.patch.object(daemon, "DATA_DIR", data_dir),
            ):
                ui_client = TestClient(ui_server.app)
                daemon_client = TestClient(daemon.app)

                for fname, payload, expected_mime in samples:
                    res = ui_client.post(
                        "/api/uploads/file",
                        params={"filename": fname},
                        content=payload,
                        headers={"Content-Type": "application/octet-stream"},
                    )
                    self.assertEqual(res.status_code, 200, res.text)
                    body = res.json()
                    self.assertTrue(body["ok"])
                    fmeta = body["file"]
                    self.assertEqual(fmeta["kind"], "file")
                    self.assertEqual(fmeta["name"], fname)
                    self.assertEqual(fmeta["size"], len(payload))
                    self.assertEqual(fmeta["mime_type"], expected_mime)
                    self.assertTrue(fmeta["url"].startswith("/api/uploads/file-"))
                    self.assertNotIn("path", fmeta)

                    stored_name = fmeta["url"][len("/api/uploads/") :]
                    stored_path = up_dir / stored_name
                    self.assertTrue(stored_path.is_file())
                    self.assertEqual(stored_path.read_bytes(), payload)

                    # GET & Range & HEAD on both ui_server and daemon
                    for client in (ui_client, daemon_client):
                        g_full = client.get(fmeta["url"])
                        self.assertEqual(g_full.status_code, 200)
                        self.assertEqual(g_full.content, payload)
                        self.assertEqual(g_full.headers.get("accept-ranges"), "bytes")
                        self.assertTrue(g_full.headers.get("content-type", "").startswith(expected_mime.split(";")[0]))

                        g_range = client.get(fmeta["url"], headers={"Range": "bytes=0-3"})
                        self.assertEqual(g_range.status_code, 206)
                        self.assertEqual(g_range.content, payload[:4])
                        self.assertEqual(g_range.headers.get("content-range"), f"bytes 0-3/{len(payload)}")

                        h_resp = client.head(fmeta["url"])
                        self.assertEqual(h_resp.status_code, 200)
                        self.assertEqual(h_resp.headers.get("content-length"), str(len(payload)))

                # Daemon POST /api/uploads/file also works directly
                d_res = daemon_client.post(
                    "/api/uploads/file",
                    params={"filename": "notes.md"},
                    content=b"# Title\nhello",
                    headers={"Content-Type": "text/markdown"},
                )
                self.assertEqual(d_res.status_code, 200)
                self.assertEqual(d_res.json()["file"]["name"], "notes.md")

    def test_upload_validation_empty_oversize_and_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            up_dir = Path(tmp) / "uploads"
            with mock.patch.object(ui_server, "UPLOADS_DIR", up_dir):
                client = TestClient(ui_server.app)

                # Empty file rejected
                r_empty = client.post("/api/uploads/file", params={"filename": "empty.csv"}, content=b"")
                self.assertEqual(r_empty.status_code, 400)

                # Over 24MB rejected (test via direct helper + endpoint with monkeypatched limit)
                with mock.patch.object(uploads, "MAX_UPLOAD_BYTES", 16):
                    r_big = client.post("/api/uploads/file", params={"filename": "big.xlsx"}, content=b"0" * 17)
                    self.assertEqual(r_big.status_code, 400)
                    self.assertIn("24MB", r_big.json()["detail"])

                # Path traversal filenames sanitized cleanly into uploads_dir
                for bad_name in ("../../etc/passwd.xlsx", "..\\..\\Windows\\secret.csv", "foo/bar/../../report?.pdf"):
                    r = client.post("/api/uploads/file", params={"filename": bad_name}, content=b"safe-data")
                    self.assertEqual(r.status_code, 200, bad_name)
                    fmeta = r.json()["file"]
                    self.assertNotIn("..", fmeta["name"])
                    self.assertNotIn("/", fmeta["name"])
                    self.assertNotIn("\\", fmeta["name"])
                    stored_name = fmeta["url"][len("/api/uploads/") :]
                    self.assertTrue(stored_name.startswith("file-"))
                    self.assertEqual((up_dir / stored_name).resolve().parent, up_dir.resolve())


class WorkSessionFilesSecurityAndDispatchTests(unittest.TestCase):
    def test_resolve_session_files_rejects_forged_and_missing_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            up_dir = Path(tmp) / "uploads"
            up_dir.mkdir(parents=True, exist_ok=True)
            outside = Path(tmp) / "secret.txt"
            outside.write_text("TOP_SECRET", encoding="utf-8")

            bad_inputs = [
                [{"url": str(outside), "name": "secret.txt"}],
                [{"url": f"file://{outside}", "name": "secret.txt"}],
                [{"url": "/etc/passwd", "name": "passwd"}],
                [{"url": r"C:\Windows\win.ini", "name": "win.ini"}],
                [{"url": "/api/uploads/../secret.txt", "name": "secret.txt"}],
                [{"url": "/api/uploads/sub/file.xlsx", "name": "file.xlsx"}],
                [{"url": "/api/uploads/does-not-exist.xlsx", "name": "missing.xlsx"}],
                [{"url": "", "path": str(outside), "name": "forged.txt"}],
            ]
            for bad in bad_inputs:
                with self.assertRaises(uploads.InvalidUploadError, msg=f"Should reject {bad}"):
                    uploads.resolve_session_files(bad, uploads_dir=up_dir)

            # Valid uploaded file resolves to real uploads_dir path and ignores forged `path`
            saved = uploads.save_general_upload(b"a,b\n1,2\n", "data.csv", "text/csv", uploads_dir=up_dir)
            forged_payload = [{**saved, "path": str(outside)}]
            ui_refs, resolved = uploads.resolve_session_files(forged_payload, uploads_dir=up_dir)
            self.assertEqual(len(ui_refs), 1)
            self.assertEqual(len(resolved), 1)
            self.assertEqual(resolved[0][1].parent, up_dir.resolve())
            self.assertNotIn("path", ui_refs[0])

    def test_swarm_and_codex_send_prompt_injects_real_path_and_preserves_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            up_dir = data_dir / "uploads"
            saved = uploads.save_general_upload(b"colA,colB\n10,20\n", "报表.xlsx", "", uploads_dir=up_dir)
            expected_abs = str((up_dir / saved["url"][len("/api/uploads/") :]).resolve())

            with (
                mock.patch.object(store_mod, "DATA_DIR", data_dir),
                mock.patch.object(store_mod, "MANAGED_DIR", data_dir / "managed"),
                mock.patch.object(store_mod, "STATE_PATH", data_dir / "state.json"),
                mock.patch.object(store_mod, "JOURNAL_PATH", data_dir / "journal.md"),
                mock.patch.object(swarm_mod, "DATA_DIR", data_dir),
                mock.patch.object(cb, "DATA_DIR", data_dir),
            ):
                store = store_mod.ManagedStore()
                store.register_managed("agy-s1", cwd=tmp, title="AGY Test", source_type="agy")
                store.register_managed("oc-s1", cwd=tmp, title="OpenCode Test", source_type="opencode")
                store.register_managed("codex-s1", cwd=tmp, title="Codex Test", source_type="codex")

                # 1) SwarmManager (agy) + OpenCodeSwarmBackend (inherits SwarmManager)
                for mgr, sid in [
                    (swarm_mod.SwarmManager(store), "agy-s1"),
                    (swarm_mod.OpenCodeSwarmBackend(store), "oc-s1"),
                ]:
                    captured: list[list[dict]] = []

                    def fake_run_turn(
                        session_id, prompt_blocks, mode, model, group_turn=None,
                        reasoning_effort=None, turn_gen=None,
                    ):
                        captured.append(prompt_blocks)

                    with mock.patch.object(mgr, "_run_prompt_turn", side_effect=fake_run_turn):
                        with mock.patch("zhongling.swarm.threading.Thread") as th_cls:
                            th_cls.side_effect = lambda target, args, daemon=True: mock.Mock(
                                start=lambda: target(*args)
                            )
                            # File-only message (empty text)
                            mgr.send_prompt(sid, "", files=[saved])

                    self.assertEqual(len(captured), 1)
                    sent_text = captured[0][0]["text"]
                    self.assertIn("[用户附带本地文件（可直接读取）]", sent_text)
                    self.assertIn("报表.xlsx", sent_text)
                    self.assertIn(expected_abs, sent_text)

                    msgs = mgr.get_messages(sid)
                    user_msgs = [m for m in msgs if m.role == "user"]
                    self.assertEqual(len(user_msgs), 1)
                    self.assertEqual(user_msgs[0].text, "")
                    self.assertEqual(len(user_msgs[0].files), 1)
                    self.assertEqual(user_msgs[0].files[0]["url"], saved["url"])

                    # Forged file path rejected
                    with self.assertRaises(uploads.InvalidUploadError):
                        mgr.send_prompt(sid, "read this", files=[{"url": "/etc/passwd", "name": "passwd"}])

                # 2) CodexSwarmBackend
                cmgr = cb.CodexSwarmBackend(store)
                codex_captured: list[list[dict]] = []

                def fake_codex_turn(session_id, input_blocks, *rest):
                    codex_captured.append(input_blocks)

                with mock.patch.object(cmgr, "_run_turn_start", side_effect=fake_codex_turn):
                    with mock.patch("zhongling.codex_backend.threading.Thread") as th_cls:
                        th_cls.side_effect = lambda target, args, daemon=True: mock.Mock(
                            start=lambda: target(*args)
                        )
                        cmgr.send_prompt("codex-s1", "帮我汇总这个表", files=[saved])

                self.assertEqual(len(codex_captured), 1)
                codex_text = codex_captured[0][0]["text"]
                self.assertIn("[用户附带本地文件（可直接读取）]", codex_text)
                self.assertIn(expected_abs, codex_text)
                self.assertIn("帮我汇总这个表", codex_text)

                c_msgs = cmgr.get_messages("codex-s1")
                c_user_msgs = [m for m in c_msgs if m.role == "user"]
                self.assertEqual(len(c_user_msgs), 1)
                self.assertEqual(c_user_msgs[0].text, "帮我汇总这个表")
                self.assertEqual(len(c_user_msgs[0].files), 1)
                self.assertEqual(c_user_msgs[0].files[0]["name"], "报表.xlsx")

                with self.assertRaises(uploads.InvalidUploadError):
                    cmgr.send_prompt("codex-s1", "forged", files=[{"url": "/api/uploads/../../etc/passwd", "name": "x"}])

    def test_draft_and_queued_ideas_persist_files_and_reject_forged_urls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            up_dir = data_dir / "uploads"
            saved = uploads.save_general_upload(b"pdf-bytes", "合同.pdf", "application/pdf", uploads_dir=up_dir)

            with (
                mock.patch.object(store_mod, "DATA_DIR", data_dir),
                mock.patch.object(store_mod, "MANAGED_DIR", data_dir / "managed"),
                mock.patch.object(store_mod, "STATE_PATH", data_dir / "state.json"),
                mock.patch.object(store_mod, "JOURNAL_PATH", data_dir / "journal.md"),
                mock.patch.object(daemon, "DATA_DIR", data_dir),
            ):
                local_store = store_mod.ManagedStore()
                local_store.register_managed("work-draft-1", cwd=tmp, title="Draft Test", source_type="agy")

                with mock.patch.object(daemon.daemon_runtime, "store", local_store):
                    client = TestClient(daemon.app)

                    # File-only draft (empty text, no images) succeeds
                    r_draft = client.post(
                        "/api/managed/work-draft-1/ideas",
                        json={"text": "", "status": "draft", "files": [saved]},
                    )
                    self.assertEqual(r_draft.status_code, 200, r_draft.text)
                    idea = r_draft.json()["idea"]
                    self.assertEqual(len(idea["files"]), 1)
                    self.assertEqual(idea["files"][0]["url"], saved["url"])

                    # Queued ('ready') idea preserves files
                    r_ready = client.post(
                        "/api/managed/work-draft-1/ideas",
                        json={"text": "跑完帮我看下合同", "status": "ready", "files": [saved]},
                    )
                    self.assertEqual(r_ready.status_code, 200, r_ready.text)
                    self.assertEqual(r_ready.json()["idea"]["status"], "ready")
                    self.assertEqual(len(r_ready.json()["idea"]["files"]), 1)

                    # Reload from disk verifies persistence
                    reloaded_store = store_mod.ManagedStore()
                    reloaded_rec = reloaded_store.get("work-draft-1")
                    assert reloaded_rec is not None
                    self.assertEqual(len(reloaded_rec.ideas), 2)
                    self.assertEqual(reloaded_rec.ideas[0].files[0]["name"], "合同.pdf")
                    self.assertEqual(reloaded_rec.ideas[1].files[0]["url"], saved["url"])

                    # Forged file URL in idea is rejected with 400
                    r_bad = client.post(
                        "/api/managed/work-draft-1/ideas",
                        json={"text": "evil", "status": "draft", "files": [{"url": "/etc/passwd", "name": "passwd"}]},
                    )
                    self.assertEqual(r_bad.status_code, 400)


class AssistantGeneralFileUploadTests(unittest.TestCase):
    def test_assistant_upload_supports_documents_and_injects_path_into_prompts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            up_dir = Path(tmp) / "uploads"
            sf = Path(tmp) / "assistant.json"
            with mock.patch.object(asst, "UPLOADS_DIR", up_dir):
                xlsx = asst.save_assistant_upload(b"PK\x03\x04xlsx-bytes", "../../财务汇总.xlsx", "application/octet-stream")
                self.assertEqual(xlsx["kind"], "file")
                self.assertEqual(xlsx["name"], "财务汇总.xlsx")
                self.assertTrue(xlsx["url"].startswith("/api/uploads/file-"))
                self.assertTrue(Path(xlsx["path"]).is_file())
                self.assertEqual(Path(xlsx["path"]).resolve().parent, up_dir.resolve())

                pdf = asst.save_assistant_upload(b"%PDF-1.7\nhello", "需求文档.pdf", "application/pdf")
                self.assertEqual(pdf["kind"], "file")

                # Still rejects executables
                with self.assertRaises(ValueError):
                    asst.save_assistant_upload(b"MZ...", "virus.exe", "application/octet-stream")

                mgr = asst.AssistantSessionManager(daemon_url_fn=lambda: "http://127.0.0.1:3722", state_file=sf)

                # agy prompt blocks with text
                blocks, _ = mgr._build_prompt_blocks("帮我核对一下总计", [xlsx], include_bootstrap=False)
                self.assertEqual(len(blocks), 1)
                self.assertIn("[用户附带文件:", blocks[0]["text"])
                self.assertIn(str(Path(xlsx["path"]).resolve()), blocks[0]["text"])
                self.assertIn("财务汇总.xlsx", blocks[0]["text"])
                self.assertIn("帮我核对一下总计", blocks[0]["text"])

                # agy file-only prompt does not pretend it is audio
                blocks_only, _ = mgr._build_prompt_blocks("", [pdf], include_bootstrap=False)
                self.assertIn("[用户附带文件:", blocks_only[0]["text"])
                self.assertIn("需求文档.pdf", blocks_only[0]["text"])
                self.assertNotIn("这首歌", blocks_only[0]["text"])

                # opencode prompt blocks also inject file path
                oc_blocks, _, _ = mgr._build_opencode_prompt_blocks("解析表格", [xlsx], include_bootstrap=False)
                self.assertIn("[用户附带文件:", oc_blocks[0]["text"])
                self.assertIn(str(Path(xlsx["path"]).resolve()), oc_blocks[0]["text"])


if __name__ == "__main__":
    unittest.main()
