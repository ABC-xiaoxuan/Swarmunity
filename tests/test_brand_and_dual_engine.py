import tempfile
import unittest
from pathlib import Path

from PIL import Image

from zhongling.assistant_session import AssistantSessionManager
from zhongling.brand import BrandManager, DEFAULT_BRAND


class BrandAndDualEngineTests(unittest.TestCase):
    def test_brand_defaults_are_clean_swarmunity_and_allow_custom_override_and_reset(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bm = BrandManager(config_path=Path(td) / "brand.json", assets_dir=Path(td) / "assets")
            cfg0 = bm.get_config()
            self.assertEqual(cfg0["name"], "Swarmunity")
            self.assertEqual(cfg0["portrait_url"], "")
            self.assertTrue(cfg0["hide_portrait"])
            self.assertTrue(cfg0["hide_tvhead"])
            self.assertEqual(cfg0["avatar_url"], DEFAULT_BRAND["avatar_url"])

            cfg1 = bm.update_brand({"name": "小夏", "undercover_name": "办公台"})
            self.assertEqual(cfg1["name"], "小夏")
            self.assertEqual(cfg1["assistant_name"], "小夏助理")
            self.assertEqual(cfg1["undercover_name"], "办公台")

            bm2 = BrandManager(config_path=Path(td) / "brand.json", assets_dir=Path(td) / "assets")
            self.assertEqual(bm2.get_config()["name"], "小夏")

            cfg2 = bm2.reset_brand()
            self.assertEqual(cfg2["name"], "Swarmunity")
            self.assertEqual(cfg2["portrait_url"], "")
            self.assertTrue(cfg2["hide_portrait"])

    def test_brand_image_removes_solid_backdrop_and_crops_avatar(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src = tdp / "sample.png"
            # White solid backdrop with a centered dark square figure
            im = Image.new("RGB", (200, 300), (250, 250, 250))
            for y in range(60, 260):
                for x in range(60, 140):
                    im.putpixel((x, y), (40, 80, 180))
            im.save(src)

            bm = BrandManager(config_path=tdp / "brand.json", assets_dir=tdp / "assets")
            cfg = bm.set_image_from_path("portrait", str(src), remove_bg=True, auto_avatar=True)
            self.assertTrue(cfg["portrait_url"].startswith("api/brand/assets/portrait-"))
            self.assertTrue(cfg["avatar_url"].startswith("api/brand/assets/avatar-"))

            pf = bm.resolve_asset_path(cfg["portrait_url"].split("/")[-1])
            af = bm.resolve_asset_path(cfg["avatar_url"].split("/")[-1])
            self.assertIsNotNone(pf)
            self.assertIsNotNone(af)
            with Image.open(pf) as pim:
                self.assertEqual(pim.mode, "RGBA")
                # Cropped cleanly around the blue figure (width ~80, height ~200)
                self.assertLess(pim.width, 120)
            with Image.open(af) as aim:
                self.assertEqual(aim.size, (512, 512))

    def test_assistant_engine_switching_persists_without_losing_agy_state(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sf = Path(td) / "assistant_session.json"
            mgr = AssistantSessionManager(daemon_url_fn=lambda: "http://127.0.0.1:3722", state_file=sf)
            cfg0 = mgr.get_engine_config()
            self.assertEqual(cfg0["engine"], "auto")
            self.assertIn(cfg0["effective_engine"], ("agy", "codex"))

            cfg1 = mgr.set_engine_config(engine="codex", codex_model="gpt-5.4")
            self.assertEqual(cfg1["engine"], "codex")
            self.assertEqual(cfg1["effective_engine"], "codex")
            self.assertEqual(cfg1["codex_model"], "gpt-5.4")

            mgr2 = AssistantSessionManager(daemon_url_fn=lambda: "http://127.0.0.1:3722", state_file=sf)
            self.assertEqual(mgr2.get_engine_config()["engine"], "codex")
            mgr2.set_engine_config(engine="auto")
            self.assertEqual(mgr2.get_engine_config()["engine"], "auto")


if __name__ == "__main__":
    unittest.main()
