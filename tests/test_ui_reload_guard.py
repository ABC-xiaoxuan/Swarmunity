from __future__ import annotations

from types import SimpleNamespace

from fastapi.testclient import TestClient

from zhongling import ui_server as ui


def test_ui_reload_guards_active_assistant_turn(monkeypatch):
    fake_state = {"running": True, "voice_summarizing": False}
    monkeypatch.setattr(ui, "assistant_mgr", SimpleNamespace(get_state=lambda: dict(fake_state)))
    monkeypatch.delenv("ZHONGLING_UI_SUPERVISED", raising=False)

    client = TestClient(ui.app)

    # Blocked while assistant is actively replying
    r_busy = client.post("/api/ui/reload")
    assert r_busy.status_code == 409
    assert "助理正在回复中" in r_busy.json()["detail"]

    # Blocked while voice call wrap-up is summarizing
    fake_state.update(running=False, voice_summarizing=True)
    r_voice = client.post("/api/ui/reload")
    assert r_voice.status_code == 409

    # Explicit force=true bypasses guard
    r_force = client.post("/api/ui/reload", params={"force": "true"})
    assert r_force.status_code == 200
    assert r_force.json()["ok"] is True

    # Allowed normally once idle
    fake_state.update(running=False, voice_summarizing=False)
    r_idle = client.post("/api/ui/reload")
    assert r_idle.status_code == 200
    assert r_idle.json()["ok"] is True
