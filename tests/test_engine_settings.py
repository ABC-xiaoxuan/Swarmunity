from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from zhongling.engine_settings import ENGINE_IDS, EngineSettingsManager


class TestEngineSettingsManager(unittest.TestCase):
    def test_defaults_and_persistence(self) -> None:
        with TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "engine_settings.json"
            mgr = EngineSettingsManager(cfg_file)
            init = mgr.get_settings()
            self.assertEqual(set(init["engines"].keys()), set(ENGINE_IDS))
            self.assertEqual(init["engines"]["agy"]["default_mode"], "auto")
            self.assertEqual(init["engines"]["opencode"]["default_mode"], "build")
            self.assertEqual(init["engines"]["kiro"]["default_mode"], "vibe")
            self.assertTrue(init["engines"]["codex"]["enabled"])

            updated, changed_modes = mgr.update_settings(
                {
                    "codex": {
                        "default_model": "gpt-5.3-codex",
                        "default_mode": "persistent",
                        "default_effort": "high",
                        "default_fast": True,
                        "default_auto_approve": False,
                        "default_cwd": "G:\\projects\\demo",
                    },
                    "kiro": {"enabled": False},
                }
            )
            self.assertEqual(changed_modes, {"codex": "persistent"})
            self.assertTrue(updated["engines"]["codex"]["default_fast"])
            self.assertFalse(updated["engines"]["codex"]["default_auto_approve"])
            self.assertFalse(updated["engines"]["kiro"]["enabled"])
            self.assertTrue(cfg_file.is_file())

            # Reload from disk and verify exact persistence
            mgr2 = EngineSettingsManager(cfg_file)
            reloaded = mgr2.get_settings()
            self.assertEqual(reloaded["engines"]["codex"]["default_model"], "gpt-5.3-codex")
            self.assertEqual(reloaded["engines"]["codex"]["default_mode"], "persistent")
            self.assertEqual(reloaded["engines"]["codex"]["default_effort"], "high")
            self.assertTrue(reloaded["engines"]["codex"]["default_fast"])
            self.assertFalse(reloaded["engines"]["codex"]["default_auto_approve"])
            self.assertEqual(reloaded["engines"]["codex"]["default_cwd"], "G:\\projects\\demo")
            self.assertFalse(reloaded["engines"]["kiro"]["enabled"])

    def test_sync_default_modes_only_when_empty(self) -> None:
        with TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "engine_settings.json"
            mgr = EngineSettingsManager(cfg_file)
            mgr.sync_default_modes({"agy": "plan", "codex": "readonly"})
            st = mgr.get_settings()
            self.assertEqual(st["engines"]["agy"]["default_mode"], "plan")
            self.assertEqual(st["engines"]["codex"]["default_mode"], "readonly")

    def test_diagnostics_merges_cli_probe_and_snapshot(self) -> None:
        with TemporaryDirectory() as tmp:
            mgr = EngineSettingsManager(Path(tmp) / "engine_settings.json")
            fake_probes = {
                "agy": {"installed": True, "binary_path": "C:\\bin\\agy.exe", "version": "agy 1.2.3"},
                "codex": {"installed": True, "binary_path": "C:\\bin\\codex.cmd", "version": "codex 0.50.0"},
                "opencode": {"installed": False, "binary_path": "", "version": ""},
                "kiro": {"installed": False, "binary_path": "", "version": ""},
            }
            snapshot = {
                "acp_alive": True,
                "acp_pid": 1001,
                "codex_alive": True,
                "codex_pid": 2002,
                "opencode_alive": False,
                "kiro_alive": False,
                "available_models": [{"id": "m1"}, {"id": "m2"}],
                "codex_models": [{"id": "gpt-5.3-codex"}],
                "opencode_models": [],
                "kiro_models": [],
                "items": [
                    {"source_type": "agy", "state": "running"},
                    {"source_type": "agy", "state": "hibernated"},
                    {"source_type": "codex", "state": "waiting_input"},
                ],
            }
            with patch("zhongling.engine_settings._probe_single_cli", side_effect=lambda e: fake_probes[e]):
                diag = mgr.get_diagnostics(snapshot=snapshot, force_probe=True)
            self.assertTrue(diag["agy"]["alive"])
            self.assertEqual(diag["agy"]["pid"], 1001)
            self.assertEqual(diag["agy"]["total_sessions"], 2)
            self.assertEqual(diag["agy"]["active_sessions"], 1)
            self.assertEqual(diag["agy"]["running_sessions"], 1)
            self.assertEqual(diag["agy"]["models_count"], 2)
            self.assertTrue(diag["codex"]["installed"])
            self.assertEqual(diag["codex"]["version"], "codex 0.50.0")
            self.assertEqual(diag["codex"]["active_sessions"], 1)
            self.assertFalse(diag["opencode"]["installed"])


class TestEngineSettingsApi(unittest.TestCase):
    def test_get_and_patch_endpoints(self) -> None:
        from zhongling import ui_server

        with TemporaryDirectory() as tmp:
            mgr = EngineSettingsManager(Path(tmp) / "engine_settings.json")
            fake_snap = {
                "acp_alive": True,
                "acp_pid": 4321,
                "available_models": [{"id": "gemini"}],
                "codex_models": [],
                "opencode_models": [],
                "kiro_models": [],
                "items": [],
            }
            fake_probe = {"installed": True, "binary_path": "/usr/bin/fake", "version": "1.0"}
            patched_prefs = []

            class _FakeResp:
                def __init__(self, status_code: int, data: dict) -> None:
                    self.status_code = status_code
                    self._data = data

                def json(self) -> dict:
                    return self._data

            class _FakeHttpClient:
                async def get(self, url: str, timeout: float = 5.0):
                    if url.endswith("/api/snapshot"):
                        return _FakeResp(200, fake_snap)
                    return _FakeResp(200, {})

                async def patch(self, url: str, json: dict | None = None, timeout: float = 5.0):
                    if url.endswith("/api/preferences"):
                        patched_prefs.append(json)
                    return _FakeResp(200, {"ok": True})

            client = TestClient(ui_server.app)
            with (
                patch.object(ui_server, "_get_engine_settings_mgr", return_value=mgr),
                patch.object(ui_server, "http_client", _FakeHttpClient()),
                patch("zhongling.engine_settings._probe_single_cli", return_value=fake_probe),
            ):
                r1 = client.get("/api/engines/settings?probe=0")
                self.assertEqual(r1.status_code, 200)
                body1 = r1.json()
                self.assertIn("engines", body1)
                self.assertIn("diagnostics", body1)
                self.assertEqual(body1["diagnostics"]["agy"]["pid"], 4321)

                r2 = client.patch(
                    "/api/engines/settings",
                    json={"codex": {"default_mode": "readonly", "default_fast": True, "default_effort": "medium"}},
                )
                self.assertEqual(r2.status_code, 200)
                body2 = r2.json()
                self.assertTrue(body2["ok"])
                self.assertEqual(body2["engines"]["codex"]["default_mode"], "readonly")
                self.assertTrue(body2["engines"]["codex"]["default_fast"])
                self.assertEqual(patched_prefs, [{"default_modes": {"codex": "readonly"}}])


if __name__ == "__main__":
    unittest.main()
