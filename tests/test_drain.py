"""Unit tests for DaemonDrainManager (graceful idle auto-restart of 3722)."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from zhongling.drain import DaemonDrainManager


def _snap(items: list[dict]) -> dict:
    return {"items": items}


class DaemonDrainManagerTests(unittest.TestCase):
    def test_waits_for_running_and_queued_then_restarts_after_quiet_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sf = Path(tmp) / "drain.json"
            state = {
                "snap": _snap([
                    {"work_id": "a1", "title": "RenderTask", "state": "running", "memory": {"ideas": []}},
                ])
            }
            restarted: list[str] = []

            mgr = DaemonDrainManager(
                daemon_url="http://127.0.0.1:3722",
                state_file=sf,
                quiet_window_sec=0.15,
                fetch_snapshot_fn=lambda: state["snap"],
                compile_check_fn=lambda: (True, ""),
                restart_fn=lambda url: (restarted.append(url) or (1001, 2002)),
                start_thread=False,
            )

            st = mgr.arm()
            self.assertTrue(st["armed"])
            self.assertEqual(st["phase"], "waiting")
            self.assertEqual(st["busy_count"], 1)
            self.assertEqual(st["busy_titles"], ["RenderTask"])
            self.assertEqual(restarted, [])

            # Task finishes running, but still has a queued 'ready' idea -> must still wait!
            state["snap"] = _snap([
                {
                    "work_id": "a1",
                    "title": "RenderTask",
                    "state": "waiting_input",
                    "memory": {"user_stage": "active", "ideas": [{"id": "i1", "status": "ready"}]},
                }
            ])
            st = mgr.poll_once()
            self.assertEqual(st["phase"], "waiting")
            self.assertEqual(st["queued_count"], 1)
            self.assertEqual(restarted, [])

            # All idle -> enters countdown
            state["snap"] = _snap([
                {"work_id": "a1", "title": "RenderTask", "state": "waiting_input", "memory": {"ideas": []}}
            ])
            st = mgr.poll_once()
            self.assertEqual(st["phase"], "countdown")
            self.assertEqual(restarted, [])

            # If a new task starts mid-countdown -> resets back to waiting
            state["snap"] = _snap([
                {"work_id": "a2", "title": "CI", "state": "waiting_approval", "memory": {"ideas": []}}
            ])
            st = mgr.poll_once()
            self.assertEqual(st["phase"], "waiting")
            self.assertEqual(st["busy_count"], 1)

            # Goes idle again and stays idle past quiet_window_sec -> restarts cleanly!
            state["snap"] = _snap([
                {"work_id": "a2", "title": "CI", "state": "waiting_input", "memory": {"ideas": []}}
            ])
            st = mgr.poll_once()
            self.assertEqual(st["phase"], "countdown")
            time.sleep(0.18)
            st = mgr.poll_once()
            self.assertEqual(len(restarted), 1)
            self.assertFalse(st["armed"])
            self.assertEqual(st["phase"], "idle")
            self.assertIn("PID 1001 → 2002", st["last_result"])
            self.assertEqual(st["last_error"], "")

    def test_aborts_restart_if_compile_check_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sf = Path(tmp) / "drain.json"
            restarted: list[str] = []
            mgr = DaemonDrainManager(
                state_file=sf,
                quiet_window_sec=0.0,
                fetch_snapshot_fn=lambda: _snap([]),
                compile_check_fn=lambda: (False, "swarm.py: SyntaxError"),
                restart_fn=lambda url: (restarted.append(url) or (1, 2)),
                start_thread=False,
            )
            st = mgr.arm()
            self.assertEqual(restarted, [])
            self.assertFalse(st["armed"])
            self.assertEqual(st["phase"], "idle")
            self.assertIn("语法检查未通过", st["last_error"])

    def test_cancel_and_snapshot_error_never_trigger_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sf = Path(tmp) / "drain.json"
            restarted: list[str] = []
            fail_fetch = {"fail": True}

            def _fetch():
                if fail_fetch["fail"]:
                    raise RuntimeError("connection refused")
                return _snap([])

            mgr = DaemonDrainManager(
                state_file=sf,
                quiet_window_sec=0.05,
                fetch_snapshot_fn=_fetch,
                compile_check_fn=lambda: (True, ""),
                restart_fn=lambda url: (restarted.append(url) or (1, 2)),
                start_thread=False,
            )
            st = mgr.arm()
            self.assertTrue(st["armed"])
            self.assertEqual(st["phase"], "waiting")
            self.assertIn("暂时无法读取", st["last_error"])
            self.assertEqual(restarted, [])

            st = mgr.cancel()
            self.assertFalse(st["armed"])
            self.assertEqual(st["phase"], "idle")
            fail_fetch["fail"] = False
            mgr.poll_once()
            self.assertEqual(restarted, [])


if __name__ == "__main__":
    unittest.main()
