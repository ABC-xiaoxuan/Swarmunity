import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import httpx

from zhongling import swarm
from zhongling.config import get_neutral_worker_cwd
from zhongling.handoff import (
    HandoffManager,
    engine_display_name,
    normalize_target_engine,
    resolve_handoff_model_and_mode,
)
from zhongling.models import DashboardSnapshot, ManagedRecord
from zhongling.swarm import (
    KiroSwarmBackend,
    SwarmManager,
    _WorkerRuntime,
    _build_kiro_acp_command,
    find_kiro_exe,
    load_kiro_models_cache,
    save_kiro_models_cache,
)


class _FakeStore:
    def __init__(self) -> None:
        self.records: dict[str, ManagedRecord] = {}
        self.journals: list[str] = []

    def list_managed(self) -> list[ManagedRecord]:
        return list(self.records.values())

    def get(self, work_id: str) -> ManagedRecord | None:
        return self.records.get(work_id)

    def register_managed(self, **kwargs) -> ManagedRecord:
        rec = ManagedRecord(**kwargs)
        self.records[rec.work_id] = rec
        return rec

    def patch_record(self, work_id: str, patch_dict: dict) -> ManagedRecord | None:
        rec = self.records.get(work_id)
        if rec is None:
            return None
        data = rec.model_dump()
        data.update(patch_dict)
        updated = ManagedRecord.model_validate(data)
        self.records[work_id] = updated
        return updated

    def remove_managed(self, work_id: str) -> bool:
        return self.records.pop(work_id, None) is not None

    def log_journal(self, message: str) -> None:
        self.journals.append(message)

    def revert_ready_ideas_to_draft(self, _work_id: str) -> int:
        return 0


class KiroBackendTests(unittest.TestCase):
    def test_kiro_is_supported_managed_record_and_snapshot_fields(self) -> None:
        rec = ManagedRecord(work_id="sess_kiro_1", source_type="kiro", cwd=".")
        self.assertEqual(rec.source_type, "kiro")
        snap = DashboardSnapshot(
            generated_at="2026-12-24T00:00:00Z",
            acp_alive=False,
            kiro_alive=True,
            kiro_pid=4242,
            kiro_available=True,
            kiro_models=[{"id": "auto", "name": "auto"}],
            kiro_modes=[{"id": "vibe", "name": "Default"}],
            counts={},
            items=[],
            projects=[],
        )
        self.assertTrue(snap.kiro_available)
        self.assertEqual(snap.kiro_pid, 4242)
        self.assertEqual(snap.kiro_models[0]["id"], "auto")

    def test_windows_cmd_shim_and_missing_binary_graceful_degradation(self) -> None:
        self.assertEqual(
            _build_kiro_acp_command(r"C:\Users\demo\AppData\Roaming\npm\kiro-cli.cmd", windows=True),
            [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", r"C:\Users\demo\AppData\Roaming\npm\kiro-cli.cmd", "acp"],
        )
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "kiro_models_cache.json"
            backend = KiroSwarmBackend(_FakeStore(), cache_path=cache_file)
            with patch.object(swarm, "find_kiro_exe", return_value=None):
                self.assertFalse(backend.is_available())
                self.assertEqual(backend.discover_sessions(set(), 20, set()), [])
                with self.assertRaises(FileNotFoundError):
                    backend.preview_session("sess_missing")
                with self.assertRaises(RuntimeError):
                    backend._start_process_locked()

    def test_find_kiro_exe_falls_back_to_local_bin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            bin_name = "kiro-cli.exe" if os.name == "nt" else "kiro-cli"
            fake_bin = fake_home / ".local" / "bin" / bin_name
            fake_bin.parent.mkdir(parents=True, exist_ok=True)
            fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            with (
                patch.object(swarm.shutil, "which", return_value=None),
                patch.object(swarm.Path, "home", return_value=fake_home),
            ):
                self.assertEqual(find_kiro_exe(), str(fake_bin))

    def test_initial_catalog_uses_neutral_cwd_and_no_window_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "kiro_models_cache.json"
            backend = KiroSwarmBackend(_FakeStore(), cache_path=cache_file)
            models, modes = backend.get_catalog()
            self.assertEqual(models, [])
            self.assertIn("vibe", [m["id"] for m in modes])
            self.assertIn("plan", [m["id"] for m in modes])

            fake_proc = MagicMock()
            fake_proc.poll.return_value = None
            fake_proc.stdout = iter([])
            fake_proc.stderr = iter([])
            with (
                patch.object(swarm, "find_kiro_exe", return_value="/usr/local/bin/kiro-cli"),
                patch.object(swarm.subprocess, "Popen", return_value=fake_proc) as mock_popen,
            ):
                backend._start_process_locked()
                self.assertEqual(mock_popen.call_args.args[0], ["/usr/local/bin/kiro-cli", "acp"])
                self.assertEqual(mock_popen.call_args.kwargs.get("cwd"), str(get_neutral_worker_cwd()))
                if os.name == "nt":
                    self.assertEqual(
                        mock_popen.call_args.kwargs.get("creationflags"),
                        getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )

    def test_async_config_option_update_captures_models_and_persists_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "kiro_models_cache.json"
            store = _FakeStore()
            on_update = Mock()
            backend = KiroSwarmBackend(store, on_update=on_update, cache_path=cache_file)
            rec = store.register_managed(work_id="sess_k1", source_type="kiro", cwd=tmp, title="Kiro task")
            worker = _WorkerRuntime("sess_k1", tmp, rec)
            worker.connected = True
            worker.status = "idle"
            backend._workers["sess_k1"] = worker

            backend._handle_session_update(
                {
                    "sessionId": "sess_k1",
                    "update": {
                        "sessionUpdate": "config_option_update",
                        "configOptions": [
                            {
                                "id": "mode",
                                "category": "mode",
                                "currentValue": "vibe",
                                "options": [{"value": "vibe", "name": "Default"}, {"value": "plan", "name": "Plan"}],
                            },
                            {
                                "id": "model",
                                "category": "model",
                                "currentValue": "auto",
                                "options": [
                                    {"value": "auto", "name": "auto"},
                                    {"value": "claude-sonnet-4.6", "name": "claude-sonnet-4.6"},
                                ],
                            },
                        ],
                    },
                }
            )

            self.assertEqual(
                backend.get_catalog()[0],
                [
                    {"id": "auto", "name": "auto"},
                    {"id": "claude-sonnet-4.6", "name": "claude-sonnet-4.6"},
                ],
            )
            self.assertEqual(worker.model, "auto")
            self.assertEqual(
                load_kiro_models_cache(cache_path=cache_file),
                [
                    {"id": "auto", "name": "auto"},
                    {"id": "claude-sonnet-4.6", "name": "claude-sonnet-4.6"},
                ],
            )
            on_update.assert_called()

            # New backend instance loads cached models passively with zero process spawns
            backend2 = KiroSwarmBackend(_FakeStore(), cache_path=cache_file)
            self.assertEqual(len(backend2.get_catalog()[0]), 2)

    def test_model_and_mode_switch_prefers_config_option_with_v2_fallback(self) -> None:
        manager = object.__new__(SwarmManager)
        manager.engine = "kiro"
        manager._rpc_call = Mock(return_value={})
        worker = SimpleNamespace(
            session_id="sess_k2",
            _applied_mode="vibe",
            _applied_model="auto",
            available_modes=[{"id": "vibe"}, {"id": "plan"}],
            available_models=[{"id": "auto"}, {"id": "claude-sonnet-4.6"}],
            mode="vibe",
            model="auto",
        )

        manager._apply_mode_model_if_needed(worker, "read-only", "claude-sonnet-4.6")
        self.assertEqual(
            [c.args[0] for c in manager._rpc_call.call_args_list],
            ["session/set_mode", "session/set_config_option"],
        )
        self.assertEqual(manager._rpc_call.call_args_list[0].args[1]["modeId"], "plan")
        self.assertEqual(manager._rpc_call.call_args_list[1].args[1]["configId"], "model")
        self.assertEqual(manager._rpc_call.call_args_list[1].args[1]["value"], "claude-sonnet-4.6")
        self.assertEqual(worker.mode, "plan")
        self.assertEqual(worker.model, "claude-sonnet-4.6")

        # Fallback to session/set_model if session/set_config_option raises (v2 compatibility)
        calls: list[str] = []

        def fake_rpc(method: str, _params: dict, timeout: float = 5.0):
            calls.append(method)
            if method == "session/set_config_option":
                raise RuntimeError("Method not found")
            return {}

        manager._rpc_call = fake_rpc  # type: ignore[assignment]
        worker._applied_model = "auto"
        worker.model = "auto"
        manager._apply_mode_model_if_needed(worker, None, "claude-sonnet-4.6")
        self.assertEqual(calls, ["session/set_config_option", "session/set_model"])
        self.assertEqual(worker._applied_model, "claude-sonnet-4.6")

    def test_kiro_metadata_and_v3_context_usage_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = _FakeStore()
            backend = KiroSwarmBackend(store, cache_path=Path(tmp) / "cache.json")
            rec = store.register_managed(work_id="sess_meta", source_type="kiro", cwd=tmp)
            w = _WorkerRuntime("sess_meta", tmp, rec)
            backend._workers["sess_meta"] = w

            # 1) Legacy v2 `_kiro.dev/metadata` percentage notification
            backend._handle_rpc_message(
                {
                    "jsonrpc": "2.0",
                    "method": "_kiro.dev/metadata",
                    "params": {"sessionId": "sess_meta", "contextUsagePercentage": 25.0},
                }
            )
            self.assertEqual(w.context_size, 200_000)
            self.assertEqual(w.used_tokens, 50_000)

            # 2) v3 `session_info_update` with breakdown tokens + usagePercentage
            backend._handle_session_update(
                {
                    "sessionId": "sess_meta",
                    "update": {
                        "sessionUpdate": "session_info_update",
                        "_meta": {
                            "kiro": {
                                "kind": "context_usage",
                                "contextUsage": {
                                    "usagePercentage": 10.0,
                                    "breakdown": {
                                        "history": {"tokens": 12000},
                                        "tools": {"tokens": 8000},
                                    },
                                },
                            }
                        },
                    },
                }
            )
            self.assertEqual(w.used_tokens, 20_000)
            self.assertEqual(w.context_size, 200_000)

    def test_session_load_history_replay_is_lossless_and_non_duplicating(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = _FakeStore()
            backend = KiroSwarmBackend(store, cache_path=Path(tmp) / "cache.json")
            backend.ensure_started = Mock()
            backend._notify = Mock()

            def fake_rpc(method: str, params: dict, timeout: float = 45.0):
                if method == "session/load":
                    sid = params["sessionId"]
                    backend._handle_session_update(
                        {
                            "sessionId": sid,
                            "update": {
                                "sessionUpdate": "user_message_chunk",
                                "content": {"type": "text", "text": "你好"},
                                "_meta": {"kiro": {"messageId": "m-u1", "replay": True}},
                            },
                        }
                    )
                    backend._handle_session_update(
                        {
                            "sessionId": sid,
                            "update": {
                                "sessionUpdate": "user_message_chunk",
                                "content": {"type": "text", "text": " Kiro"},
                                "_meta": {"kiro": {"messageId": "m-u1", "replay": True}},
                            },
                        }
                    )
                    backend._handle_session_update(
                        {
                            "sessionId": sid,
                            "update": {
                                "sessionUpdate": "agent_message_chunk",
                                "content": {"type": "text", "text": "收到！"},
                                "_meta": {"kiro": {"messageId": "m-a1", "replay": True}},
                            },
                        }
                    )
                    backend._handle_session_update(
                        {
                            "sessionId": sid,
                            "update": {
                                "sessionUpdate": "session_info_update",
                                "_meta": {"kiro": {"kind": "turn_end", "replay": True}},
                            },
                        }
                    )
                    return {"_meta": {"title": "历史会话标题", "contextUsage": {"usagePercentage": 5.0}}}
                return {}

            backend._rpc_call = fake_rpc  # type: ignore[assignment]

            rec = backend.adopt_existing_managed("sess_hist", cwd=tmp, title="")
            self.assertEqual(rec.source_type, "kiro")
            self.assertEqual(rec.title, "历史会话标题")
            msgs = backend.get_messages("sess_hist")
            self.assertEqual([(m.role, m.text) for m in msgs], [("user", "你好 Kiro"), ("assistant", "收到！")])

            # Re-loading the same session must NOT duplicate replayed messages
            backend._resume_session_rpc("sess_hist", tmp)
            msgs_after = backend.get_messages("sess_hist")
            self.assertEqual([(m.role, m.text) for m in msgs_after], [("user", "你好 Kiro"), ("assistant", "收到！")])

    def test_discover_preview_and_delete_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = _FakeStore()
            backend = KiroSwarmBackend(store, cache_path=Path(tmp) / "cache.json")
            backend.ensure_started = Mock()
            backend._notify = Mock()

            def fake_rpc(method: str, params: dict, timeout: float = 20.0):
                if method == "session/list":
                    return {
                        "sessions": [
                            {
                                "sessionId": "sess_u1",
                                "cwd": tmp,
                                "title": "Fix bug",
                                "updatedAt": "2026-12-24T07:00:00Z",
                            }
                        ]
                    }
                if method == "session/load":
                    sid = params["sessionId"]
                    backend._handle_session_update(
                        {
                            "sessionId": sid,
                            "update": {
                                "sessionUpdate": "user_message_chunk",
                                "content": {"type": "text", "text": "hello"},
                                "_meta": {"kiro": {"messageId": "u1", "replay": True}},
                            },
                        }
                    )
                    backend._handle_session_update(
                        {
                            "sessionId": sid,
                            "update": {
                                "sessionUpdate": "agent_message_chunk",
                                "content": {"type": "text", "text": "world"},
                                "_meta": {"kiro": {"messageId": "a1", "replay": True}},
                            },
                        }
                    )
                    return {}
                if method in ("session/close", "session/delete"):
                    return {}
                return {}

            backend._rpc_call = fake_rpc  # type: ignore[assignment]
            with patch.object(swarm, "find_kiro_exe", return_value="/usr/local/bin/kiro-cli"):
                found = backend.discover_sessions(set(), 20, set())
                self.assertEqual(len(found), 1)
                self.assertEqual(found[0].engine, "kiro")
                self.assertEqual(found[0].session_id, "sess_u1")

                pv = backend.preview_session("sess_u1", limit=10)
                self.assertEqual(pv["engine"], "kiro")
                self.assertEqual(pv["message_count"], 2)
                self.assertEqual(pv["messages"][0]["text"], "hello")
                self.assertEqual(pv["messages"][1]["text"], "world")
                self.assertNotIn("sess_u1", backend._workers)

                deleted = backend.delete_session_permanently("sess_u1")
                self.assertTrue(deleted["deleted"])

    def test_daemon_routing_and_snapshot_integration(self) -> None:
        from zhongling import daemon

        rt = daemon.DaemonRuntime.__new__(daemon.DaemonRuntime)
        rt.store = _FakeStore()
        rt.swarm = Mock()
        rt.codex = Mock()
        rt.opencode = Mock()
        rt.kiro = Mock()
        rt.recent_alerts = []
        rt.swarm.get_catalog.return_value = ([], [])
        rt.codex.get_catalog.return_value = ([], [])
        rt.opencode.get_catalog.return_value = ([], [])
        rt.kiro.get_catalog.return_value = ([{"id": "auto", "name": "auto"}], [{"id": "vibe", "name": "Default"}])
        rt.swarm.is_alive.return_value = False
        rt.swarm.get_acp_pid.return_value = None
        rt.codex.is_alive.return_value = False
        rt.codex.get_pid.return_value = None
        rt.opencode.is_alive.return_value = False
        rt.opencode.get_acp_pid.return_value = None
        rt.kiro.is_alive.return_value = True
        rt.kiro.get_acp_pid.return_value = 9876
        rt.kiro.is_available.return_value = True
        rt.kiro.get_worker_state.return_value = None
        rt.kiro.get_last_previews.return_value = ("u", "a", 2)

        rt.store.register_managed(work_id="sess_d1", source_type="kiro", cwd=".", title="Daemon Kiro")
        self.assertIs(rt.backend_for("sess_d1"), rt.kiro)

        snap = rt.build_snapshot()
        self.assertTrue(snap.kiro_alive)
        self.assertEqual(snap.kiro_pid, 9876)
        self.assertTrue(snap.kiro_available)
        self.assertEqual(snap.kiro_models, [{"id": "auto", "name": "auto"}])
        self.assertEqual(len(snap.items), 1)
        self.assertEqual(snap.items[0].source_type, "kiro")

    def test_handoff_cross_engine_into_and_out_of_kiro(self) -> None:
        self.assertEqual(normalize_target_engine("kiro", "agy"), "kiro")
        self.assertEqual(engine_display_name("kiro"), "Kiro")

        # Cross-engine: agy -> kiro strips agy model & maps mode to vibe
        m1, mode1 = resolve_handoff_model_and_mode(
            source_engine="agy",
            target_engine="kiro",
            source_model="gemini-2.5-pro",
            source_mode="auto",
        )
        self.assertIsNone(m1)
        self.assertEqual(mode1, "vibe")

        # Cross-engine: kiro -> agy strips kiro model & maps mode to auto
        m2, mode2 = resolve_handoff_model_and_mode(
            source_engine="kiro",
            target_engine="agy",
            source_model="claude-sonnet-4.6",
            source_mode="vibe",
        )
        self.assertIsNone(m2)
        self.assertEqual(mode2, "auto")

        # Explicit target_model is honored
        m3, mode3 = resolve_handoff_model_and_mode(
            source_engine="codex",
            target_engine="kiro",
            source_model="gpt-5",
            source_mode="auto",
            target_model="claude-opus-4.6",
        )
        self.assertEqual(m3, "claude-opus-4.6")
        self.assertEqual(mode3, "vibe")

        # Error Kiro session falls back to preview API when /messages is empty
        created_payloads: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/api/snapshot":
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "work_id": "sess_kiro_err",
                                "source_type": "kiro",
                                "title": "Kiro 排查任务",
                                "project": "demo",
                                "cwd": "/tmp",
                                "state": "error",
                                "model": "claude-sonnet-4.6",
                                "mode": "vibe",
                                "worker": {"status": "error", "last_error": "quota exceeded"},
                                "memory": {"ideas": [], "auto_approve": True, "priority": "normal"},
                            }
                        ]
                    },
                )
            if path == "/api/managed/sess_kiro_err/messages":
                return httpx.Response(200, json={"messages": []})
            if path == "/api/sessions/sess_kiro_err/preview":
                return httpx.Response(
                    200,
                    json={
                        "messages": [
                            {"role": "user", "text": "修复登录超时"},
                            {"role": "assistant", "text": "已定位在 auth.py 第 42 行"},
                        ]
                    },
                )
            if path == "/api/managed/new":
                body = json.loads(request.content.decode("utf-8"))
                created_payloads.append(body)
                return httpx.Response(200, json={"work_id": "agy_new_1"})
            return httpx.Response(200, json={"ok": True})

        with tempfile.TemporaryDirectory() as tmp:
            transport = httpx.MockTransport(handler)
            mgr = HandoffManager(
                lambda: "http://127.0.0.1:3722",
                handoffs_dir=Path(tmp) / "handoffs",
                client_factory=lambda: httpx.Client(transport=transport),
                poll_interval_sec=0.05,
            )
            job = mgr.start_handoff("sess_kiro_err", target_engine="agy", wait_timeout=5.0)
            deadline = time.time() + 5.0
            cur = job
            while time.time() < deadline:
                cur = mgr.get_job(job["job_id"]) or cur
                if cur["status"] in ("done", "error"):
                    break
                time.sleep(0.05)

            self.assertEqual(cur["status"], "done", cur.get("error"))
            self.assertTrue(cur["fallback_used"])
            self.assertEqual(cur["source_engine"], "kiro")
            self.assertEqual(cur["target_engine"], "agy")
            self.assertEqual(len(created_payloads), 1)
            self.assertEqual(created_payloads[0]["engine"], "agy")
            self.assertIsNone(created_payloads[0]["model"])
            self.assertEqual(created_payloads[0]["mode"], "auto")
            doc_text = Path(cur["handoff_path"]).read_text(encoding="utf-8")
            self.assertIn("修复登录超时", doc_text)
            self.assertIn("auth.py 第 42 行", doc_text)

    def test_ctl_accepts_kiro_engine_across_commands(self) -> None:
        from zhongling import ctl

        recorded: list[tuple[str, str, dict | None]] = []

        def fake_req(method: str, path: str, body=None, timeout: float = 30.0):
            recorded.append((method, path, body))
            if path == "/api/snapshot":
                return {"items": [{"work_id": "sess_1", "title": "T"}]}
            if path.startswith("/api/discover/sessions"):
                return {"sessions": []}
            if "/preview" in path:
                return {"session_id": "sess_1", "engine": "kiro", "messages": []}
            return {"ok": True, "job": {"job_id": "ho_1", "status": "running"}}

        cases = [
            ["create", "--cwd", ".", "--engine", "kiro", "--title", "K"],
            ["adopt", "sess_1", "--engine", "kiro"],
            ["fork", "sess_1", "--engine", "kiro"],
            ["preview", "sess_1", "--engine", "kiro"],
            ["delete", "sess_1", "--engine", "kiro"],
            ["handoff", "sess_1", "--engine", "kiro"],
            ["unmanaged", "--engine", "kiro"],
        ]
        with patch.object(ctl, "_req", side_effect=fake_req):
            for argv in cases:
                with patch("sys.argv", ["ctl", *argv]):
                    ctl.main()

        paths = [p for _, p, _ in recorded]
        self.assertIn("/api/managed/new", paths)
        self.assertIn("/api/managed/adopt", paths)
        self.assertIn("/api/managed/fork", paths)
        self.assertIn("/api/sessions/sess_1/preview?limit=20&engine=kiro", paths)
        self.assertIn("/api/sessions/sess_1?engine=kiro", paths)
        self.assertIn("/api/managed/sess_1/handoff", paths)
        self.assertIn("/api/discover/sessions?limit=25&engine=kiro", paths)


if __name__ == "__main__":
    unittest.main()
