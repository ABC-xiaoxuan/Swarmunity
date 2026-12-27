from __future__ import annotations

import ast
import contextlib
import io
import json
import sys
import unittest
from collections import Counter
from pathlib import Path
from typing import Any
from unittest import mock

from zhongling import ctl


class TestCtlMemoryCommands(unittest.TestCase):
    def _run_ctl(self, argv: list[str], fake_req: Any) -> tuple[str, list[tuple[str, str, Any, float]]]:
        calls: list[tuple[str, str, Any, float]] = []

        def _wrapped_req(method: str, path: str, body: Any = None, timeout: float = 30.0) -> Any:
            calls.append((method, path, body, timeout))
            return fake_req(method, path, body, timeout)

        buf = io.StringIO()
        with mock.patch.object(ctl, "_req", side_effect=_wrapped_req), mock.patch.object(
            sys, "argv", ["zhongling.ctl", *argv]
        ), contextlib.redirect_stdout(buf):
            ctl.main()
        return buf.getvalue(), calls

    def test_no_duplicate_top_level_handlers_in_ctl(self) -> None:
        src = Path(ctl.__file__).read_text(encoding="utf-8")
        tree = ast.parse(src)
        fns = [n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        dups = {k: v for k, v in Counter(fns).items() if v > 1}
        self.assertEqual(dups, {}, f"Duplicate top-level functions in ctl.py: {dups}")

    def test_memory_list_read_search_write_archive_hydrate_event(self) -> None:
        def fake_req(method: str, path: str, body: Any, timeout: float) -> Any:
            if method == "GET" and path == "/api/memory":
                return {
                    "version": 3,
                    "page_count": 5,
                    "archived_count": 0,
                    "last_hydrated_at": "2026-12-27T13:00:00Z",
                    "last_run_summary": "ok",
                    "pages": [{"path": "people.md", "title": "People", "summary": "contacts", "enabled": True, "scope": "assistant_only", "locked": False}],
                }
            if method == "GET" and path.startswith("/api/memory/page?"):
                return {"ok": True, "page": {"path": "people.md", "title": "People", "body": "# People\n- Alice"}}
            if method == "GET" and path.startswith("/api/memory/search?"):
                return {"ok": True, "results": [{"path": "people.md", "snippet": "Alice"}]}
            if method == "PUT" and path == "/api/memory/page":
                return {"ok": True, "page": {"path": body["path"], "body": body.get("append_text") or body.get("body")}}
            if method == "POST" and path == "/api/memory/page/archive":
                return {"ok": True, "archived": body["path"]}
            if method == "POST" and path == "/api/memory/hydrate":
                return {"ok": True, "started": not body["sync"]}
            if method == "POST" and path == "/api/memory/events":
                return {"ok": True, "event_id": "ev_1"}
            raise AssertionError(f"Unexpected request: {method} {path}")

        # 1) memory list
        out, calls = self._run_ctl(["memory"], fake_req)
        self.assertEqual(json.loads(out)["page_count"], 5)
        self.assertEqual(calls[0][1], "/api/memory")

        # 2) memory-read (must URL-encode nested paths cleanly via urllib.parse)
        out, calls = self._run_ctl(["memory-read", "people/alice.md"], fake_req)
        self.assertEqual(json.loads(out)["path"], "people.md")
        self.assertEqual(calls[0][1], "/api/memory/page?path=people%2Falice.md")

        # 3) memory-search (Chinese query + flags)
        out, calls = self._run_ctl(["memory-search", "戴玮轩", "--archive", "--limit", "5"], fake_req)
        self.assertTrue(json.loads(out)["ok"])
        self.assertIn("q=%E6%88%B4%E7%8E%AE%E8%BD%A9", calls[0][1])
        self.assertIn("archive=1", calls[0][1])
        self.assertIn("limit=5", calls[0][1])

        # 4) memory-write (--append)
        out, calls = self._run_ctl(
            ["memory-write", "people.md", "--append", "- Bob [src:owner]", "--scope", "assistant_only"],
            fake_req,
        )
        self.assertTrue(json.loads(out)["ok"])
        self.assertEqual(calls[0][2]["append_text"], "- Bob [src:owner]")

        # 5) memory-archive
        out, calls = self._run_ctl(["memory-archive", "old.md", "--reason", "done"], fake_req)
        self.assertTrue(json.loads(out)["ok"])
        self.assertEqual(calls[0][2], {"path": "old.md", "reason": "done"})

        # 6) memory-hydrate --sync (uses extended timeout)
        out, calls = self._run_ctl(["memory-hydrate", "--force", "--sync"], fake_req)
        self.assertTrue(json.loads(out)["ok"])
        self.assertEqual(calls[0][2], {"force": True, "sync": True})
        self.assertGreaterEqual(calls[0][3], 120.0)

        # 7) memory-event
        out, calls = self._run_ctl(
            ["memory-event", "--source", "calendar", "--text", "Sync at 3pm", "--entity", "Alice"],
            fake_req,
        )
        self.assertTrue(json.loads(out)["ok"])
        self.assertEqual(calls[0][2]["source"], "calendar")
        self.assertEqual(calls[0][2]["entity"], "Alice")

    def test_session_card_memory_commands_not_shadowed(self) -> None:
        """Ensure idea / stage / note / rename still route to session work-card memory handler."""
        def fake_req(method: str, path: str, body: Any, timeout: float) -> Any:
            if method == "GET" and path == "/api/snapshot":
                return {"items": [{"work_id": "w-123", "title": "Demo"}]}
            if method == "POST" and path == "/api/managed/w-123/ideas":
                return {"ok": True, "idea": body["text"]}
            if method == "PATCH" and path == "/api/managed/w-123/memory":
                return {"ok": True, "patched": body}
            raise AssertionError(f"Unexpected request: {method} {path}")

        out, calls = self._run_ctl(["idea", "w-123", "Check build"], fake_req)
        self.assertTrue(json.loads(out)["ok"])
        self.assertEqual(calls[-1][1], "/api/managed/w-123/ideas")

        out, calls = self._run_ctl(["note", "w-123", "Blocked on CI"], fake_req)
        self.assertTrue(json.loads(out)["ok"])
        self.assertEqual(calls[-1][2]["current_status_note"], "Blocked on CI")

        out, calls = self._run_ctl(["rename", "w-123", "NewTitle"], fake_req)
        self.assertTrue(json.loads(out)["ok"])
        self.assertEqual(calls[-1][2]["title"], "NewTitle")

        out, calls = self._run_ctl(["stage", "w-123", "paused"], fake_req)
        self.assertTrue(json.loads(out)["ok"])
        self.assertEqual(calls[-1][2]["user_stage"], "paused")


if __name__ == "__main__":
    unittest.main()
