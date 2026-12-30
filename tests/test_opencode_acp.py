import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from zhongling.models import ManagedRecord
from zhongling.swarm import OpenCodeSwarmBackend, SwarmManager, _build_opencode_acp_command


class OpenCodeACPTests(unittest.TestCase):
    def test_opencode_is_a_supported_managed_engine(self) -> None:
        rec = ManagedRecord(work_id="opencode-session", source_type="opencode", cwd=".")
        self.assertEqual(rec.source_type, "opencode")

    def test_captures_models_and_modes_from_acp_config_options(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            manager = object.__new__(SwarmManager)
            manager.engine = "opencode"
            manager._available_models = []
            manager._available_modes = []
            manager._models_cache_path = Path(tmp) / "opencode_models_cache.json"
            worker = SimpleNamespace(
                available_models=[],
                available_modes=[],
                model=None,
                mode="auto",
                _applied_model=None,
                _applied_mode=None,
            )

            manager._capture_session_meta(
                worker,
                {
                    "configOptions": [
                        {
                            "id": "model",
                            "currentValue": "openai/gpt-5",
                            "options": [{"value": "openai/gpt-5", "name": "GPT-5"}],
                        },
                    ],
                    "modes": {
                        "currentModeId": "build",
                        "availableModes": [{"id": "build", "name": "Build"}, {"id": "plan", "name": "Plan"}],
                    },
                },
            )

            self.assertEqual(worker.available_models, [{"id": "openai/gpt-5", "name": "GPT-5"}])
            self.assertEqual(worker.model, "openai/gpt-5")
            self.assertEqual(worker.available_modes[0]["id"], "build")
            self.assertEqual(worker._applied_mode, "build")

    def test_model_and_mode_are_selected_through_acp_config_options(self) -> None:
        manager = object.__new__(SwarmManager)
        manager.engine = "opencode"
        manager._rpc_call = Mock(return_value={})
        worker = SimpleNamespace(
            session_id="opencode-session",
            _applied_mode=None,
            _applied_model=None,
            available_modes=[{"id": "build"}, {"id": "plan"}],
            mode="auto",
            model=None,
        )

        manager._apply_mode_model_if_needed(worker, "plan", "openai/gpt-5")

        self.assertEqual(
            [call.args[0] for call in manager._rpc_call.call_args_list],
            ["session/set_mode", "session/set_config_option"],
        )
        self.assertEqual(worker.mode, "plan")
        self.assertEqual(worker.model, "openai/gpt-5")

    def test_windows_npm_shim_runs_through_cmd(self) -> None:
        self.assertEqual(
            _build_opencode_acp_command(r"C:\Users\demo\AppData\Roaming\npm\opencode.cmd", windows=True),
            [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", r"C:\Users\demo\AppData\Roaming\npm\opencode.cmd", "acp"],
        )

    def test_new_session_is_saved_as_opencode(self) -> None:
        class FakeStore:
            record = None

            def list_managed(self):
                return []

            def register_managed(self, **kwargs):
                self.record = ManagedRecord(**kwargs)
                return self.record

            def get(self, _work_id):
                return self.record

            def log_journal(self, _message):
                return None

        store = FakeStore()
        backend = OpenCodeSwarmBackend(store)
        backend.ensure_started = Mock()
        backend._rpc_call = Mock(return_value={"sessionId": "oc-1"})
        backend._notify = Mock()

        rec = backend.create_new_managed(".", title="OpenCode task")

        self.assertEqual(rec.source_type, "opencode")
        self.assertEqual(rec.work_id, "oc-1")
        self.assertIn("session/new", [call.args[0] for call in backend._rpc_call.call_args_list])
        backend.shutdown()

    def test_new_opencode_session_applies_explicit_model_over_server_default(self) -> None:
        class FakeStore:
            record = None

            def list_managed(self):
                return []

            def register_managed(self, **kwargs):
                self.record = ManagedRecord(**kwargs)
                return self.record

            def patch_record(self, _work_id, patch):
                if self.record is not None:
                    for k, v in patch.items():
                        setattr(self.record, k, v)
                return self.record

            def get(self, _work_id):
                return self.record

            def log_journal(self, _message):
                return None

        store = FakeStore()
        backend = OpenCodeSwarmBackend(store)
        backend.ensure_started = Mock()
        backend._notify = Mock()

        calls: list[tuple[str, dict]] = []

        def fake_rpc(method: str, params: dict, timeout=None, **_kwargs):
            calls.append((method, dict(params)))
            if method == "session/new":
                return {
                    "sessionId": "oc-chosen-1",
                    "configOptions": [
                        {
                            "id": "model",
                            "category": "model",
                            "currentValue": "dogapi/claude-opus-4-6",
                            "options": [
                                {"value": "dogapi/claude-opus-4-6", "name": "dogapi / claude-opus-4-6"},
                                {"value": "dogapi/claude-opus-5-5-thinking", "name": "dogapi / claude-opus-5-5-thinking"},
                            ],
                        },
                        {
                            "id": "mode",
                            "category": "mode",
                            "currentValue": "build",
                            "options": [
                                {"value": "build", "name": "Build"},
                                {"value": "plan", "name": "Plan"},
                            ],
                        },
                    ],
                }
            if method == "session/set_config_option":
                return {
                    "configOptions": [
                        {
                            "id": "model",
                            "category": "model",
                            "currentValue": params["value"],
                            "options": [
                                {"value": "dogapi/claude-opus-4-6", "name": "dogapi / claude-opus-4-6"},
                                {"value": "dogapi/claude-opus-5-5-thinking", "name": "dogapi / claude-opus-5-5-thinking"},
                            ],
                        }
                    ]
                }
            return {}

        backend._rpc_call = fake_rpc
        backend.send_prompt = Mock()

        rec = backend.create_new_managed(
            ".",
            title="审稿2",
            model="dogapi/claude-opus-5-5-thinking",
            mode="build",
            prompt="审这个论文",
        )

        self.assertEqual(rec.model, "dogapi/claude-opus-5-5-thinking")
        set_model_calls = [
            p for m, p in calls if m == "session/set_config_option" and p.get("configId") == "model"
        ]
        self.assertEqual(
            set_model_calls,
            [{"sessionId": "oc-chosen-1", "configId": "model", "value": "dogapi/claude-opus-5-5-thinking"}],
        )
        backend.send_prompt.assert_called_once()
        self.assertEqual(backend.send_prompt.call_args.kwargs.get("model"), "dogapi/claude-opus-5-5-thinking")
        backend.shutdown()

    def test_discovers_unmanaged_opencode_sessions_from_acp_list(self) -> None:
        backend = object.__new__(OpenCodeSwarmBackend)
        backend.ensure_started = Mock()
        backend._rpc_call = Mock(
            return_value={
                "sessions": [
                    {"sessionId": "oc-old", "cwd": r"D:\work\demo", "title": "Old task", "updatedAt": 1700000000}
                ]
            }
        )

        sessions = backend.discover_sessions(set(), 10, set())

        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0].engine, "opencode")
        self.assertFalse(sessions[0].already_managed)
        self.assertEqual(sessions[0].cwd, r"D:\work\demo")

    def test_opencode_initial_catalog_does_not_leak_agy_models_and_uses_neutral_cwd(self) -> None:
        import tempfile
        from pathlib import Path
        from unittest.mock import MagicMock, patch
        from zhongling import swarm
        from zhongling.config import get_neutral_worker_cwd

        class EmptyStore:
            def list_managed(self):
                return []

        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "opencode_models_cache.json"
            backend = OpenCodeSwarmBackend(EmptyStore(), cache_path=cache_file)
            models, modes = backend.get_catalog()
            self.assertEqual(models, [])
            self.assertEqual([m["id"] for m in modes], ["build", "plan"])

            fake_proc = MagicMock()
            fake_proc.poll.return_value = None
            fake_proc.stdout = iter([])
            fake_proc.stderr = iter([])
            with (
                patch.object(swarm, "_find_opencode_exe", return_value="opencode"),
                patch.object(swarm.subprocess, "Popen", return_value=fake_proc) as mock_popen,
            ):
                backend._start_process_locked()
                self.assertEqual(mock_popen.call_args.kwargs.get("cwd"), str(get_neutral_worker_cwd()))

    def test_parse_opencode_models_output_handles_ansi_noise_and_dedup(self) -> None:
        from zhongling.swarm import parse_opencode_models_output

        raw = "\n".join(
            [
                "",
                "# comment line",
                "[INFO] loading providers...",
                "https://example.com/docs",
                "\x1b[32mdogapi/claude-opus-4-6\x1b[0m",
                "opencode/big-pickle",
                "dogapi/claude-opus-4-6",
                "google/gemini-2.5-pro",
                "/abs/path/ignored",
                "plain-text-without-slash",
            ]
        )
        parsed = parse_opencode_models_output(raw)
        self.assertEqual(
            parsed,
            [
                {"id": "dogapi/claude-opus-4-6", "name": "dogapi/claude-opus-4-6"},
                {"id": "opencode/big-pickle", "name": "opencode/big-pickle"},
                {"id": "google/gemini-2.5-pro", "name": "google/gemini-2.5-pro"},
            ],
        )

    def test_opencode_models_cache_roundtrip_and_startup_load(self) -> None:
        import tempfile
        from pathlib import Path
        from zhongling.swarm import load_opencode_models_cache, save_opencode_models_cache

        class EmptyStore:
            def list_managed(self):
                return []

        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "opencode_models_cache.json"
            sample = [
                {"id": "dogapi/claude-opus-4-6", "name": "Claude Opus 4.6"},
                {"id": "opencode/big-pickle", "name": "Big Pickle"},
            ]
            save_opencode_models_cache(sample, cache_path=cache_file)
            self.assertEqual(load_opencode_models_cache(cache_path=cache_file), sample)

            backend = OpenCodeSwarmBackend(EmptyStore(), cache_path=cache_file)
            models, _ = backend.get_catalog()
            self.assertEqual(models, sample)

    def test_opencode_probe_cli_missing_exe_degrades_gracefully(self) -> None:
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from zhongling import swarm

        class EmptyStore:
            def list_managed(self):
                return []

        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "opencode_models_cache.json"
            with patch.object(swarm, "_find_opencode_exe", return_value=None):
                self.assertEqual(swarm.probe_opencode_models_cli(cache_path=cache_file), [])
                backend = OpenCodeSwarmBackend(EmptyStore(), cache_path=cache_file)
                self.assertEqual(backend.refresh_models(force=True), [])
                self.assertFalse(cache_file.exists())

    def test_opencode_probe_cli_refreshes_catalog_and_preserves_friendly_names(self) -> None:
        import subprocess
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from zhongling import swarm
        from zhongling.config import get_neutral_worker_cwd

        class EmptyStore:
            def list_managed(self):
                return []

        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "opencode_models_cache.json"
            swarm.save_opencode_models_cache(
                [
                    {"id": "openai/gpt-5", "name": "GPT-5"},
                    {"id": "legacy/removed", "name": "Removed"},
                ],
                cache_path=cache_file,
            )
            on_update = Mock()
            backend = OpenCodeSwarmBackend(EmptyStore(), on_update=on_update, cache_path=cache_file)

            fake_res = subprocess.CompletedProcess(
                args=["opencode", "models"],
                returncode=0,
                stdout="openai/gpt-5\nopencode/big-pickle\n",
                stderr="",
            )
            with (
                patch.object(swarm, "_find_opencode_exe", return_value="opencode"),
                patch.object(swarm.subprocess, "run", return_value=fake_res) as mock_run,
            ):
                models = backend.refresh_models(force=True)

            self.assertEqual(
                models,
                [
                    {"id": "openai/gpt-5", "name": "GPT-5"},
                    {"id": "opencode/big-pickle", "name": "opencode/big-pickle"},
                ],
            )
            self.assertEqual(backend.get_catalog()[0], models)
            self.assertEqual(swarm.load_opencode_models_cache(cache_path=cache_file), models)
            self.assertEqual(mock_run.call_args.kwargs.get("cwd"), str(get_neutral_worker_cwd()))
            if os.name == "nt":
                self.assertEqual(
                    mock_run.call_args.kwargs.get("creationflags"),
                    getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            on_update.assert_called()

    def test_acp_capture_session_meta_persists_models_cache(self) -> None:
        import tempfile
        from pathlib import Path
        from zhongling.swarm import load_opencode_models_cache

        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "opencode_models_cache.json"
            manager = object.__new__(SwarmManager)
            manager.engine = "opencode"
            manager._available_models = []
            manager._available_modes = []
            manager._models_cache_path = cache_file
            worker = SimpleNamespace(
                available_models=[],
                available_modes=[],
                model=None,
                mode="build",
                _applied_model=None,
                _applied_mode=None,
            )

            manager._capture_session_meta(
                worker,
                {
                    "configOptions": [
                        {
                            "id": "model",
                            "currentValue": "dogapi/claude-opus-4-6",
                            "options": [{"value": "dogapi/claude-opus-4-6", "name": "Claude Opus 4.6"}],
                        }
                    ]
                },
            )

            self.assertEqual(
                load_opencode_models_cache(cache_path=cache_file),
                [{"id": "dogapi/claude-opus-4-6", "name": "Claude Opus 4.6"}],
            )


if __name__ == "__main__":
    unittest.main()
