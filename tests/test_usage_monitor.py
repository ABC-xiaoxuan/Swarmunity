import json
import unittest
from unittest.mock import MagicMock, patch

from zhongling import usage_monitor as um


class UsageMonitorUrlTests(unittest.TestCase):
    def test_build_codex_usage_url_avoids_duplicate_v1(self) -> None:
        self.assertEqual(
            um._build_codex_usage_url("http://127.0.0.1:3425/v1"),
            "http://127.0.0.1:3425/v1/usage",
        )
        self.assertEqual(
            um._build_codex_usage_url("http://127.0.0.1:3425/v1/"),
            "http://127.0.0.1:3425/v1/usage",
        )
        self.assertEqual(
            um._build_codex_usage_url("https://relay.example.com"),
            "https://relay.example.com/v1/usage",
        )
        self.assertEqual(
            um._build_codex_usage_url("https://relay.example.com/proxy/v1"),
            "https://relay.example.com/proxy/v1/usage",
        )
        self.assertEqual(
            um._build_codex_usage_url("https://relay.example.com/v1/usage"),
            "https://relay.example.com/v1/usage",
        )
        self.assertEqual(um._build_codex_usage_url(""), "")

    def test_fetch_codex_usage_uses_normalized_url_without_leaking_token(self) -> None:
        secret = "sk-test-secret-token-never-leak"
        fake_resp = MagicMock()
        fake_resp.status_code = 404
        fake_client = MagicMock()
        fake_client.__enter__.return_value = fake_client
        fake_client.get.return_value = fake_resp

        with (
            patch.object(
                um,
                "_read_codex_provider_creds",
                return_value=("local-gw", "http://127.0.0.1:3425/v1", secret),
            ),
            patch.object(um.httpx, "Client", return_value=fake_client),
        ):
            res = um._fetch_codex_usage()

        fake_client.get.assert_called_once_with(
            "http://127.0.0.1:3425/v1/usage",
            headers={"Authorization": f"Bearer {secret}"},
        )
        self.assertFalse(res["ok"])
        self.assertIn("404", res["error"])
        self.assertNotIn(secret, json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
