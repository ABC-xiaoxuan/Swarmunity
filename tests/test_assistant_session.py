"""Unit tests for Zhongling's dedicated persistent multimodal AssistantSessionManager & uploads."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from zhongling import assistant_session as asst


class AssistantUploadAndPromptTests(unittest.TestCase):
    def test_audio_and_image_upload_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            up_dir = Path(tmp) / "uploads"
            with mock.patch.object(asst, "UPLOADS_DIR", up_dir):
                aud = asst.save_assistant_upload(b"ID3fake-mp3-data", "my_demo.mp3", "audio/mpeg")
                self.assertEqual(aud["kind"], "audio")
                self.assertEqual(aud["mime_type"], "audio/mpeg")
                self.assertTrue(aud["url"].startswith("/api/uploads/aud-"))
                self.assertTrue(Path(aud["path"]).is_file())

                img = asst.save_assistant_upload(b"\x89PNG\r\n\x1a\nfake", "cover.png", "image/png")
                self.assertEqual(img["kind"], "image")
                self.assertTrue(img["url"].startswith("/api/uploads/img-"))

                with self.assertRaises(ValueError):
                    asst.save_assistant_upload(b"hello", "malware.exe", "application/octet-stream")

    def test_prompt_blocks_include_audio_read_instruction_and_native_image_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            up_dir = Path(tmp) / "uploads"
            sf = Path(tmp) / "assistant.json"
            with mock.patch.object(asst, "UPLOADS_DIR", up_dir):
                aud = asst.save_assistant_upload(b"fake-wav", "song_v2.wav", "audio/wav")
                img = asst.save_assistant_upload(b"\x89PNGfake", "pic.png", "image/png")
                mgr = asst.AssistantSessionManager(daemon_url_fn=lambda: "http://127.0.0.1:3722", state_file=sf)

                blocks, _ = mgr._build_prompt_blocks("帮我听听副歌人声", [aud, img], include_bootstrap=True)
                self.assertEqual(len(blocks), 2)
                self.assertEqual(blocks[0]["type"], "text")
                self.assertIn("ZHONGLING_ASSISTANT_BOOTSTRAP", blocks[0]["text"])
                self.assertIn("read_file", blocks[0]["text"])
                self.assertIn("song_v2.wav", blocks[0]["text"])
                self.assertIn("帮我听听副歌人声", blocks[0]["text"])
                self.assertEqual(blocks[1]["type"], "image")
                self.assertEqual(blocks[1]["mimeType"], "image/png")

    def test_streaming_update_and_clear_reset_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sf = Path(tmp) / "assistant.json"
            mgr = asst.AssistantSessionManager(daemon_url_fn=lambda: "http://127.0.0.1:3722", state_file=sf)

            mgr._handle_session_update(
                {"update": {"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "read_file: aud-123.mp3"}}
            )
            st = mgr.get_state()
            self.assertIn("音频", st["status_detail"])

            mgr._handle_session_update(
                {"update": {"sessionUpdate": "agent_message_chunk", "content": {"text": "副歌挺抓耳的"}}}
            )
            st = mgr.get_state()
            self.assertEqual(st["streaming_message"]["content"], "副歌挺抓耳的")

            st_after = mgr.clear()
            self.assertEqual(st_after["messages"], [])
            self.assertEqual(st_after["session_id"], "")
            self.assertIsNone(st_after["streaming_message"])


if __name__ == "__main__":
    unittest.main()
