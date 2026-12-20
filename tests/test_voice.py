import tempfile
import unittest
from pathlib import Path

from zhongling.voice import VoiceManager, clean_text_for_tts, pick_fast_voice_model


class VoiceModuleTests(unittest.TestCase):
    def test_clean_text_for_tts_strips_markdown_code_and_paths(self) -> None:
        raw = (
            "### 状态汇报\n"
            "- 我帮你看了 [daemon.py](file:///C:/workspace/app/zhongling/daemon.py#L10) 和 `C:\\workspace\\app\\data\\x.json`\n"
            "```python\nprint('hello')\n```\n"
            "一切正常，放心开吧！"
        )
        cleaned = clean_text_for_tts(raw)
        self.assertNotIn("```", cleaned)
        self.assertNotIn("###", cleaned)
        self.assertNotIn("C:\\workspace\\app", cleaned)
        self.assertIn("具体代码我发在屏幕上了", cleaned)
        self.assertIn("一切正常，放心开吧", cleaned)

    def test_pick_fast_voice_model_prefers_low_thinking_gemini(self) -> None:
        models = [
            {"id": "gemini-4-neon-high", "name": "Neon High"},
            {"id": "gemini-4-carbon-low", "name": "Carbon Low"},
            {"id": "gemini-helium-low", "name": "Helium Low"},
            {"id": "gemini-4-hydrogen-low", "name": "Hydrogen Low"},
        ]
        self.assertEqual(pick_fast_voice_model(models), "gemini-helium-low")
        self.assertEqual(pick_fast_voice_model(models, configured="gemini-4-hydrogen-low"), "gemini-4-hydrogen-low")

    def test_voice_manager_masks_secrets_and_persists(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "voice_config.json"
            vm = VoiceManager(config_path=cfg_path)
            pub0 = vm.get_public_config()
            self.assertEqual(pub0["voice"], "zh-TW-HsiaoYuNeural")
            self.assertFalse(pub0["has_stt_key"])
            self.assertNotIn("stt_api_key", pub0)

            vm.update_config({"voice": "zh-CN-XiaoyiNeural", "rate": "+8%", "stt_api_key": "secret-test-key"})
            vm2 = VoiceManager(config_path=cfg_path)
            pub1 = vm2.get_public_config()
            self.assertEqual(pub1["voice"], "zh-CN-XiaoyiNeural")
            self.assertEqual(pub1["rate"], "+8%")
            self.assertTrue(pub1["has_stt_key"])
            self.assertNotIn("stt_api_key", pub1)


if __name__ == "__main__":
    unittest.main()
