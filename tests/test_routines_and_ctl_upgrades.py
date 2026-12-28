"""Unit & API tests for RoutineManager, progressive plugin-help CLI, and ctl preview short-ID resolution."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient
import pytest

from zhongling import ctl, routines as routines_mod, ui_server
from zhongling.routines import RoutineManager


TZ_UTC8 = timezone(timedelta(hours=8))


def _make_clock(start_utc: datetime):
    box = {"now": start_utc}
    return box, (lambda: box["now"])


def test_one_shot_reminder_fire_late_grace_and_expiration(tmp_path: Path) -> None:
    start = datetime(2026, 12, 29, 2, 0, 0, tzinfo=timezone.utc)  # 10:00 +08:00
    clock, now_fn = _make_clock(start)
    notices: list[str] = []
    prompts: list[tuple[str, str]] = []

    mgr = RoutineManager(
        notify_cb=notices.append,
        prompt_cb=lambda w, d: prompts.append((w, d)),
        store_path=tmp_path / "routines.json",
        now_fn=now_fn,
        tz=TZ_UTC8,
        start_thread=False,
    )

    # 1) Relative delay 30m -> due at 10:30 +08:00
    r1 = mgr.add_routine(kind="once", delay="30m", text="喝水站起来走走", action_mode="notify")
    assert r1["next_run_local"] == "2026-12-29 10:30"
    assert r1["action_mode"] == "notify"

    # 2) Absolute time 11:00 +08:00 -> will fire late inside 24h grace window
    r2 = mgr.add_routine(kind="once", run_at="2026-12-29 11:00", text="跟进渲染实验", action_mode="notify")
    assert r2["next_run_local"] == "2026-12-29 11:00"

    # 3) Third reminder at 11:30 -> will expire (>24h late)
    r3 = mgr.add_routine(kind="once", run_at="2026-12-29 11:30", text="旧提醒", action_mode="notify")

    # Advance to 10:30:10 -> only r1 fires on time (0 tokens, no prompts!)
    clock["now"] = datetime(2026, 12, 29, 2, 30, 10, tzinfo=timezone.utc)
    with mock.patch("zhongling.routines.is_english", return_value=False):
        fired1 = mgr.tick_once()
    assert len(fired1) == 1
    assert fired1[0]["routine_id"] == r1["id"]
    assert len(notices) == 1
    assert "喝水站起来走走" in notices[0]
    assert "原定" not in notices[0]
    assert prompts == []

    # Simulate laptop sleep until 13:15 (+08:00) -> r2 is 2h15m late (within 24h grace -> fires once with 原定 11:00)
    # Remove r3 temporarily so we test r2 grace first, then add an old one for expiry
    mgr.delete_routine(r3["id"])
    clock["now"] = datetime(2026, 12, 29, 5, 15, 0, tzinfo=timezone.utc)  # 13:15 +08:00
    with mock.patch("zhongling.routines.is_english", return_value=False):
        fired2 = mgr.tick_once()
    assert len(fired2) == 1
    assert "原定 11:00" in notices[-1]
    assert "跟进渲染实验" in notices[-1]

    # Next tick must NEVER re-fire r1 or r2
    assert mgr.tick_once() == []

    # Test >24h expiration: create at 14:00, jump 48h forward
    r_exp = mgr.add_routine(kind="once", delay="30m", text="过期任务")
    clock["now"] = clock["now"] + timedelta(hours=48)
    assert mgr.tick_once() == []
    st = mgr.get_state()
    rec_exp = next(x for x in st["routines"] if x["id"] == r_exp["id"])
    assert rec_exp["status"] == "expired"
    assert rec_exp["enabled"] is False


def test_recurring_routines_weekdays_interval_floor_coalesce_and_pause_all(tmp_path: Path) -> None:
    # Friday 2026-12-25 08:50 +08:00 (00:50 UTC)
    start = datetime(2026, 12, 25, 0, 50, 0, tzinfo=timezone.utc)
    clock, now_fn = _make_clock(start)
    notices: list[str] = []
    prompts: list[tuple[str, str]] = []

    mgr = RoutineManager(
        notify_cb=notices.append,
        prompt_cb=lambda w, d: prompts.append((w, d)),
        store_path=tmp_path / "routines.json",
        now_fn=now_fn,
        tz=TZ_UTC8,
        start_thread=False,
    )

    # Interval floor enforced (>= 15 min)
    with pytest.raises(ValueError):
        mgr.add_routine(kind="recurring", schedule_type="interval", interval_minutes=5, text="太频繁")

    # Weekdays 09:00 assistant_prompt routine
    wd = mgr.add_routine(
        kind="recurring",
        schedule_type="weekdays",
        time_of_day="09:00",
        title="早会汇总",
        text="巡检所有待我处理的会话",
        action_mode="assistant_prompt",
    )
    assert wd["next_run_local"] == "2026-12-25 09:00"

    # Interval 30m notify routine
    iv = mgr.add_routine(
        kind="recurring",
        schedule_type="interval",
        interval_minutes=30,
        title="站立提醒",
        text="起来活动",
        action_mode="notify",
    )
    assert iv["next_run_local"] == "2026-12-25 09:20"

    # At Friday 09:00:15 -> weekdays routine fires with read-only safety guard, next skips Sat/Sun -> Monday 2026-12-28 09:00!
    clock["now"] = datetime(2026, 12, 25, 1, 0, 15, tzinfo=timezone.utc)
    with mock.patch("zhongling.routines.is_english", return_value=False):
        fired = mgr.tick_once()
    assert len(fired) == 1
    assert len(prompts) == 1
    assert "默认只读安全约束" in prompts[0][0]
    assert "巡检所有待我处理的会话" in prompts[0][0]
    wd_after = next(r for r in mgr.get_state()["routines"] if r["id"] == wd["id"])
    assert wd_after["next_run_local"] == "2026-12-28 09:00"

    # Simulate 3 days of laptop sleep (until Tuesday 2026-12-29 14:00 +08:00):
    # BOTH overdue recurring routines MUST coalesce without bursting!
    clock["now"] = datetime(2026, 12, 29, 6, 0, 0, tzinfo=timezone.utc)
    fired_after_sleep = mgr.tick_once()
    assert fired_after_sleep == []
    assert len(notices) == 0
    assert len(prompts) == 1
    st = mgr.get_state()
    wd_s = next(r for r in st["routines"] if r["id"] == wd["id"])
    iv_s = next(r for r in st["routines"] if r["id"] == iv["id"])
    assert wd_s["last_status"] == "missed_coalesced"
    assert wd_s["next_run_local"] == "2026-12-30 09:00"
    assert iv_s["last_status"] == "missed_coalesced"
    assert iv_s["next_run_local"] == "2026-12-29 14:30"

    # Global pause-all prevents firing even right on schedule, and resuming coalesces overdue slots
    mgr.set_paused_all(True)
    clock["now"] = datetime(2026, 12, 29, 6, 30, 10, tzinfo=timezone.utc)  # 14:30:10
    assert mgr.tick_once() == []
    assert len(notices) == 0

    clock["now"] = datetime(2026, 12, 29, 7, 5, 0, tzinfo=timezone.utc)  # 15:05:00
    st_resumed = mgr.set_paused_all(False)
    assert st_resumed["paused_all"] is False
    iv_r = next(r for r in st_resumed["routines"] if r["id"] == iv["id"])
    assert iv_r["next_run_local"] == "2026-12-29 15:35"

    # Manual run-now works even before next_run_at
    run_res = mgr.run_now(iv["id"])
    assert run_res["ok"] is True
    assert len(notices) == 1


def test_routines_rest_api_endpoints(tmp_path: Path) -> None:
    start = datetime(2026, 12, 29, 2, 0, 0, tzinfo=timezone.utc)
    _, now_fn = _make_clock(start)
    notices: list[str] = []
    mgr = RoutineManager(
        notify_cb=notices.append,
        store_path=tmp_path / "routines.json",
        now_fn=now_fn,
        tz=TZ_UTC8,
        start_thread=False,
    )
    with mock.patch.object(ui_server, "routine_mgr", mgr):
        client = TestClient(ui_server.app, raise_server_exceptions=False)
        r0 = client.get("/api/routines")
        assert r0.status_code == 200
        assert r0.json()["routines"] == []

        r_add = client.post("/api/routines", json={"kind": "once", "delay": "45m", "text": "查一下构建"})
        assert r_add.status_code == 200
        rid = r_add.json()["routine"]["id"]

        r_patch = client.patch(f"/api/routines/{rid}", json={"enabled": False})
        assert r_patch.status_code == 200
        assert r_patch.json()["routine"]["enabled"] is False

        r_pause = client.post("/api/routines/pause-all", json={"paused": True})
        assert r_pause.status_code == 200
        assert r_pause.json()["paused_all"] is True

        r_run = client.post(f"/api/routines/{rid}/run-now")
        assert r_run.status_code == 200
        assert r_run.json()["ok"] is True
        assert len(notices) == 1

        r_del = client.delete(f"/api/routines/{rid}")
        assert r_del.status_code == 200
        assert client.get("/api/routines").json()["routines"] == []


def test_ctl_preview_resolves_short_id_title_and_unmanaged_fallback(capsys) -> None:
    calls: list[tuple[str, str]] = []
    fake_snap = {
        "items": [
            {
                "work_id": "2f126318-e031-4e32-8f6e-d525744b367b",
                "source_type": "agy",
                "title": "Swarmunity",
            },
            {
                "work_id": "019d0000-1111-2222-3333-444444444444",
                "source_type": "codex",
                "title": "PGG3D",
            },
        ]
    }

    def fake_req(method: str, path: str, body=None, timeout=15.0):
        calls.append((method, path))
        if path == "/api/snapshot":
            return fake_snap
        return {
            "session_id": path.split("/")[3],
            "engine": "agy",
            "title": "Swarmunity",
            "cwd": "G:\\Zhongling",
            "message_count": 1,
            "messages": [{"role": "assistant", "text": "ok", "tools": []}],
        }

    with mock.patch.object(ctl, "_req", side_effect=fake_req):
        # 1) 8-char short ID -> resolves to full work_id AND inferred engine=agy!
        ctl._cmd_preview(argparse.Namespace(session_id="2f126318", engine="", limit=10))
        assert calls[-1] == ("GET", "/api/sessions/2f126318-e031-4e32-8f6e-d525744b367b/preview?limit=10&engine=agy")

        # 2) Title keyword -> resolves to full work_id AND inferred engine=codex!
        ctl._cmd_preview(argparse.Namespace(session_id="pgg3d", engine="", limit=5))
        assert calls[-1] == ("GET", "/api/sessions/019d0000-1111-2222-3333-444444444444/preview?limit=5&engine=codex")

        # 3) Explicit --engine overrides inferred engine
        ctl._cmd_preview(argparse.Namespace(session_id="2f126318", engine="codex", limit=5))
        assert calls[-1] == ("GET", "/api/sessions/2f126318-e031-4e32-8f6e-d525744b367b/preview?limit=5&engine=codex")

        # 4) Unmanaged raw session ID passes through intact
        ctl._cmd_preview(argparse.Namespace(session_id="unmanaged-raw-uuid-999", engine="", limit=8))
        assert calls[-1] == ("GET", "/api/sessions/unmanaged-raw-uuid-999/preview?limit=8")

    out = capsys.readouterr().out
    assert "Swarmunity" in out


def test_ctl_plugin_help_and_remind_commands(capsys) -> None:
    calls: list[tuple[str, str, dict | None]] = []

    def fake_req(method: str, path: str, body=None, timeout=15.0):
        calls.append((method, path, body))
        if path.endswith("/assistant-guide"):
            return {"ok": True, "plugin_id": "demo", "assistant_prompt": "FULL GUIDE"}
        if path == "/api/routines" and method == "POST":
            return {"ok": True, "routine": {"id": "rt-123", **(body or {})}}
        return {"ok": True, "routines": [{"id": "rt-123", "enabled": True}], "paused_all": False}

    with mock.patch.object(ctl, "_req", side_effect=fake_req):
        ctl._cmd_plugins(argparse.Namespace(cmd="plugin-help", plugin_id="demo"))
        assert calls[-1][:2] == ("GET", "/api/plugins/demo/assistant-guide")

        ctl._cmd_routines(argparse.Namespace(cmd="remind", at="", delay="30m", text="开会", title="", mode="notify"))
        assert calls[-1] == (
            "POST",
            "/api/routines",
            {"kind": "once", "title": "", "text": "开会", "action_mode": "notify", "run_at": "", "delay": "30m"},
        )

        ctl._cmd_routines(argparse.Namespace(cmd="routine-toggle", routine_id="rt-123", on=False, off=False))
        assert calls[-1] == ("PATCH", "/api/routines/rt-123", {"enabled": False})

        ctl._cmd_routines(argparse.Namespace(cmd="routine-pause-all", state="on"))
        assert calls[-1] == ("POST", "/api/routines/pause-all", {"paused": True})

    out = capsys.readouterr().out
    assert "FULL GUIDE" in out
