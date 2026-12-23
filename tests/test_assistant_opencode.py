"""Unit tests for OpenCode engine support in Zhongling persistent Assistant."""

from __future__ import annotations

import asyncio
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from zhongling import assistant_opencode as oc_mod
from zhongling import assistant_session as asst
from zhongling import ctl, ui_server
from zhongling.config import get_neutral_worker_cwd


class AssistantOpenCodeConfigTests(unittest.TestCase):
    def test_auto_priority_agy_then_codex_then_opencode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sf = Path(tmp) / "assistant.json"
            mgr = asst.AssistantSessionManager(daemon_url_fn=lambda: "http://127.0.0.1:3722", state_file=sf)

            with mock.patch.object(
                asst,
                "_detect_available_engines",
                return_value={"agy": True, "codex": True, "opencode": True},
            ):
                self.assertEqual(mgr.get_effective_engine(), "agy")

            with mock.patch.object(
                asst,
                "_detect_available_engines",
                return_value={"agy": False, "codex": True, "opencode": True},
            ):
                self.assertEqual(mgr.get_effective_engine(), "codex")

            with mock.patch.object(
                asst,
                "_detect_available_engines",
                return_value={"agy": False, "codex": False, "opencode": True},
            ):
                self.assertEqual(mgr.get_effective_engine(), "opencode")

            with mock.patch.object(
                asst,
                "_detect_available_engines",
                return_value={"agy": False, "codex": False, "opencode": False},
            ):
                self.assertEqual(mgr.get_effective_engine(), "agy")

    def test_detect_available_engines_includes_opencode(self) -> None:
        with (
            mock.patch.object(asst, "_find_opencode_exe", return_value="/usr/local/bin/opencode"),
            mock.patch.object(asst, "resolve_codex_runtime", return_value=("", [], {})),
            mock.patch.object(asst.shutil, "which", return_value=None),
        ):
            avail = asst._detect_available_engines()
            self.assertTrue(avail["opencode"])

        with (
            mock.patch.object(asst, "_find_opencode_exe", return_value=None),
            mock.patch.object(asst, "resolve_codex_runtime", return_value=("", [], {})),
            mock.patch.object(asst.shutil, "which", return_value=None),
        ):
            avail = asst._detect_available_engines()
            self.assertFalse(avail["opencode"])

    def test_switch_and_persist_opencode_engine_and_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sf = Path(tmp) / "assistant.json"
            mgr = asst.AssistantSessionManager(daemon_url_fn=lambda: "http://127.0.0.1:3722", state_file=sf)

            cfg = mgr.set_engine_config(engine="opencode", opencode_model="openai/gpt-5")
            self.assertEqual(cfg["engine"], "opencode")
            self.assertEqual(cfg["effective_engine"], "opencode")
            self.assertEqual(cfg["opencode_model"], "openai/gpt-5")
            self.assertIn("opencode", cfg["available_engines"])

            st = mgr.get_state()
            self.assertEqual(st["engine"], "opencode")
            self.assertEqual(st["effective_engine"], "opencode")
            self.assertEqual(st["opencode_model"], "openai/gpt-5")

            # Reload from disk and verify persistence
            mgr2 = asst.AssistantSessionManager(daemon_url_fn=lambda: "http://127.0.0.1:3722", state_file=sf)
            cfg2 = mgr2.get_engine_config()
            self.assertEqual(cfg2["engine"], "opencode")
            self.assertEqual(cfg2["opencode_model"], "openai/gpt-5")

            with self.assertRaises(ValueError):
                mgr2.set_engine_config(engine="unknown_engine")

    def test_bootstrap_guide_documents_opencode_assistant_engine_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sf = Path(tmp) / "assistant.json"
            mgr = asst.AssistantSessionManager(daemon_url_fn=lambda: "http://127.0.0.1:3722", state_file=sf)
            guide, _ = mgr._build_bootstrap_prefix()
            self.assertIn("assistant-engine [auto|agy|codex|opencode]", guide)
            self.assertIn("--opencode-model", guide)


class AssistantOpenCodeClientTests(unittest.TestCase):
    def test_ensure_started_uses_neutral_cwd_and_windows_flag(self) -> None:
        client = oc_mod.AssistantOpenCodeClient()
        stop_evt = threading.Event()

        def _blocking_lines():
            stop_evt.wait(timeout=2.0)
            if False:
                yield ""

        fake_proc = mock.MagicMock()
        fake_proc.poll.return_value = None
        fake_proc.stdout = _blocking_lines()
        fake_proc.stderr = iter([])

        with (
            mock.patch.object(oc_mod, "_find_opencode_exe", return_value="opencode"),
            mock.patch.object(oc_mod.subprocess, "Popen", return_value=fake_proc) as mock_popen,
            mock.patch.object(client, "_rpc_call", return_value={}) as mock_rpc,
        ):
            try:
                client.ensure_started()
                self.assertEqual(mock_popen.call_args.kwargs.get("cwd"), str(get_neutral_worker_cwd()))
                if os.name == "nt":
                    self.assertEqual(
                        mock_popen.call_args.kwargs.get("creationflags"),
                        getattr(oc_mod.subprocess, "CREATE_NO_WINDOW", 0),
                    )
                mock_rpc.assert_called_once()
                self.assertEqual(mock_rpc.call_args.args[0], "initialize")
                self.assertTrue(client.is_alive())
            finally:
                stop_evt.set()
                client.shutdown()

    def test_session_load_replayed_updates_are_suppressed_and_no_duplicates(self) -> None:
        client = oc_mod.AssistantOpenCodeClient()
        client.ensure_started = mock.Mock()
        client.is_alive = mock.Mock(return_value=True)

        deltas: list[str] = []

        def fake_rpc(method: str, params: dict, timeout=30.0):
            if method == "session/resume":
                raise RuntimeError("unsupported")
            if method == "session/load":
                # Simulate OpenCode replaying prior history events during session/load
                client._handle_session_update(
                    {
                        "sessionId": "oc-hist-1",
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"text": "历史旧消息不应重复"},
                        },
                    }
                )
                return {
                    "configOptions": [
                        {
                            "id": "model",
                            "currentValue": "openai/gpt-5",
                            "options": [{"value": "openai/gpt-5", "name": "GPT-5"}],
                        }
                    ]
                }
            if method == "session/prompt":
                client._handle_session_update(
                    {
                        "sessionId": "oc-hist-1",
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"text": "本轮真实回复"},
                        },
                    }
                )
                return {"stopReason": "end_turn"}
            return {}

        with (
            mock.patch.object(client, "_rpc_call", side_effect=fake_rpc) as mock_rpc,
            mock.patch.object(oc_mod, "save_opencode_models_cache"),
        ):
            sid, is_new = client.ensure_session(existing_sid="oc-hist-1", model="openai/gpt-5")
            self.assertEqual(sid, "oc-hist-1")
            self.assertFalse(is_new)

            # Second ensure_session reuses loaded session without re-calling session/load
            sid2, is_new2 = client.ensure_session(existing_sid="oc-hist-1", model="openai/gpt-5")
            self.assertEqual(sid2, "oc-hist-1")
            self.assertFalse(is_new2)
            load_calls = [c for c in mock_rpc.call_args_list if c.args[0] == "session/load"]
            self.assertEqual(len(load_calls), 1)

            text, stop_reason = client.run_turn(
                sid,
                [{"type": "text", "text": "你好"}],
                model="openai/gpt-5",
                on_text_delta=deltas.append,
            )
            self.assertEqual(text, "本轮真实回复")
            self.assertEqual(stop_reason, "end_turn")
            self.assertEqual(deltas, ["本轮真实回复"])

    def test_apply_model_uses_set_config_option_and_streams_tools_and_usage(self) -> None:
        client = oc_mod.AssistantOpenCodeClient()
        client.ensure_started = mock.Mock()
        client.is_alive = mock.Mock(return_value=True)

        tool_events: list[tuple[str, str, str]] = []
        usage_events: list[tuple[int | None, int | None]] = []

        def fake_rpc(method: str, params: dict, timeout=30.0):
            if method == "session/new":
                return {"sessionId": "oc-new-1"}
            if method == "session/prompt":
                client._handle_session_update(
                    {
                        "sessionId": "oc-new-1",
                        "update": {
                            "sessionUpdate": "tool_call",
                            "toolCallId": "tc1",
                            "title": "python -m zhongling.ctl status",
                            "status": "in_progress",
                        },
                    }
                )
                client._handle_session_update(
                    {
                        "sessionId": "oc-new-1",
                        "update": {"sessionUpdate": "usage_update", "used": 1200, "size": 128000},
                    }
                )
                client._handle_session_update(
                    {
                        "sessionId": "oc-new-1",
                        "update": {"sessionUpdate": "agent_message_chunk", "content": {"text": "状态正常"}},
                    }
                )
                return {"stopReason": "end_turn"}
            return {}

        with mock.patch.object(client, "_rpc_call", side_effect=fake_rpc) as mock_rpc:
            sid, is_new = client.ensure_session(model="anthropic/claude-sonnet-4")
            self.assertEqual(sid, "oc-new-1")
            self.assertTrue(is_new)
            set_calls = [c for c in mock_rpc.call_args_list if c.args[0] == "session/set_config_option"]
            self.assertEqual(len(set_calls), 1)
            self.assertEqual(
                set_calls[0].args[1],
                {"sessionId": "oc-new-1", "configId": "model", "value": "anthropic/claude-sonnet-4"},
            )

            text, _ = client.run_turn(
                sid,
                [{"type": "text", "text": "查状态"}],
                model="anthropic/claude-sonnet-4",
                on_tool_update=lambda tid, title, st: tool_events.append((tid, title, st)),
                on_usage_update=lambda u, s: usage_events.append((u, s)),
            )
            self.assertEqual(text, "状态正常")
            self.assertEqual(tool_events, [("tc1", "python -m zhongling.ctl status", "in_progress")])
            self.assertEqual(usage_events, [(1200, 128000)])


class AssistantOpenCodeRuntimeTests(unittest.TestCase):
    def test_opencode_turn_handles_image_fallback_and_audio_degradation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            up_dir = Path(tmp) / "uploads"
            sf = Path(tmp) / "assistant.json"
            with mock.patch.object(asst, "UPLOADS_DIR", up_dir):
                img = asst.save_assistant_upload(b"\x89PNG\r\n\x1a\nfake", "pic.png", "image/png")
                aud = asst.save_assistant_upload(b"ID3fake-mp3", "demo.mp3", "audio/mpeg")
                mgr = asst.AssistantSessionManager(daemon_url_fn=lambda: "http://127.0.0.1:3722", state_file=sf)
                mgr.set_engine_config(engine="opencode", opencode_model="openai/gpt-5")

                fake_oc = mock.MagicMock()
                fake_oc.is_alive.return_value = True
                fake_oc.ensure_session.return_value = ("oc-asst-1", True)
                seen_blocks: list[list[dict]] = []

                def fake_run_turn(sid, blocks, model=None, on_text_delta=None, **kwargs):
                    seen_blocks.append(blocks)
                    if any(b.get("type") == "image" for b in blocks):
                        raise RuntimeError("model does not support image input")
                    if on_text_delta:
                        on_text_delta("已收到文本降级说明")
                    return "已收到文本降级说明", "end_turn"

                fake_oc.run_turn.side_effect = fake_run_turn
                mgr._opencode_client = fake_oc
                mgr._register_internal_id = mock.Mock()
                mgr._streaming_message = {
                    "id": "asst-1",
                    "role": "assistant",
                    "content": "",
                    "tools": [],
                    "streaming": True,
                    "created_at": asst._utc_now_iso(),
                }
                mgr._running = True

                mgr._run_opencode_turn("帮我看看图听听歌", [img, aud])

                # First attempt sent ACP image block (never raw audio block); second attempt fell back to text-only
                self.assertEqual(len(seen_blocks), 2)
                self.assertTrue(any(b.get("type") == "image" for b in seen_blocks[0]))
                self.assertFalse(any(b.get("type") == "audio" for b in seen_blocks[0]))
                self.assertIn("当前 OpenCode 引擎不支持直接听音频", seen_blocks[0][0]["text"])
                self.assertFalse(any(b.get("type") == "image" for b in seen_blocks[1]))

                st = mgr.get_state()
                self.assertEqual(st["session_id"], "oc-asst-1")
                self.assertEqual(st["messages"][-1]["content"], "已收到文本降级说明")
                self.assertIn("oc-asst-1", mgr.get_known_internal_ids())

                # Cancel & clear lifecycle
                mgr._running = True
                mgr._active_turn_engine = "opencode"
                mgr._active_turn_sid = "oc-asst-1"
                mgr.cancel()
                fake_oc.cancel.assert_called_with("oc-asst-1")

                st_cleared = mgr.clear()
                fake_oc.close_session.assert_called_with("oc-asst-1")
                self.assertEqual(st_cleared["messages"], [])
                self.assertEqual(st_cleared["session_id"], "")

    def test_opencode_raw_voice_audio_degrades_with_friendly_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sf = Path(tmp) / "assistant.json"
            mgr = asst.AssistantSessionManager(daemon_url_fn=lambda: "http://127.0.0.1:3722", state_file=sf)
            mgr.set_engine_config(engine="opencode")
            mgr._voice_running = True
            mgr._voice_streaming_message = {
                "id": "vasst-1",
                "role": "assistant",
                "content": "",
                "tools": [],
                "streaming": True,
                "created_at": asst._utc_now_iso(),
            }
            mgr._run_voice_turn_worker("", b"RIFFfakewav", "audio/wav", None, 1)
            vst = mgr.get_voice_state()
            self.assertFalse(vst["running"])
            self.assertIn("OpenCode", vst["last_error"])
            self.assertIn("Whisper STT", vst["last_error"])


class AssistantOpenCodeApiAndCliTests(unittest.TestCase):
    def test_chat_config_api_supports_opencode_and_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sf = Path(tmp) / "assistant.json"
            mgr = asst.AssistantSessionManager(daemon_url_fn=lambda: "http://127.0.0.1:3722", state_file=sf)
            with mock.patch.object(ui_server, "assistant_mgr", mgr):
                res = ui_server.app.router.routes
                self.assertTrue(any(getattr(r, "path", "") == "/api/chat/config" for r in res))

                got = asyncio.run(ui_server.ui_get_chat_config())
                self.assertIn("opencode_model", got)
                self.assertIn("opencode", got["available_engines"])

                patched = asyncio.run(
                    ui_server.ui_patch_chat_config(
                        ui_server.ChatConfigPatchReq(engine="opencode", opencode_model="google/gemini-2.5-pro")
                    )
                )
                self.assertEqual(patched["engine"], "opencode")
                self.assertEqual(patched["effective_engine"], "opencode")
                self.assertEqual(patched["opencode_model"], "google/gemini-2.5-pro")

    def test_ctl_assistant_engine_parses_opencode_and_model(self) -> None:
        with mock.patch.object(ctl, "_req", return_value={"engine": "opencode", "opencode_model": "openai/gpt-5"}) as mock_req:
            with mock.patch("sys.argv", ["ctl", "assistant-engine", "opencode", "--opencode-model", "openai/gpt-5"]):
                ctl.main()
            mock_req.assert_called_once_with(
                "PATCH",
                "/api/chat/config",
                {"engine": "opencode", "opencode_model": "openai/gpt-5"},
            )


if __name__ == "__main__":
    unittest.main()
