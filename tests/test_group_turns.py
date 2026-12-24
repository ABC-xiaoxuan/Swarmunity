"""Exercise the managed backends with fake RPC transports, never real agents."""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from zhongling import codex_backend, swarm
from zhongling.group_turns import GroupTurn, GroupTurnRequest, GroupTurns, WorkerBusy
from zhongling.models import ChatMessage, ManagedRecord


class Harness:
    def __init__(self, monkeypatch, engine="codex"):
        self.record = ManagedRecord(work_id="work", source_type=engine)
        self.store = Mock()
        self.store.list_managed.return_value = [self.record]
        self.store.get.side_effect = lambda wid: self.record if wid == "work" else None
        monkeypatch.setattr(swarm, "load_messages_from_transcript", lambda _: [])
        monkeypatch.setattr(swarm, "_transcript_signature", lambda _: (0, 0))
        if engine == "codex":
            module = codex_backend
            self.backend = module.CodexSwarmBackend(self.store)
            self.backend._rpc_call = Mock(return_value={"turn": {"id": "native"}})
        else:
            module = swarm
            self.backend = module.SwarmManager(self.store, engine=engine)
        self.backend_for = lambda wid: self.backend
        self.worker = self.backend._workers["work"]
        self.worker.connected = True
        self.worker.status = "idle"
        self.worker.messages.append(ChatMessage(id="old", role="assistant", text="private history"))
        self.backend.is_alive = lambda: True
        self.backend._send_json = Mock()
        self.backend.ensure_started = Mock(side_effect=AssertionError("must not launch agents"))
        self.turns = GroupTurns()
        self.jobs = []

        # Run background work deterministically, including the window between
        # accepting the request and the engine reporting its native turn ID.
        def enqueue(*, target, args, daemon):
            return SimpleNamespace(start=lambda: self.jobs.append(lambda: target(*args)))

        monkeypatch.setattr(module, "threading", SimpleNamespace(Thread=enqueue))

    def call(self, op, key="attempt", prompt="task", revision=1, wid="work", expected_engine="", **extra):
        return self.turns.request(self, GroupTurnRequest(
            work_id=wid, op=op, turn_key=key, prompt=prompt, revision=revision, expected_engine=expected_engine, **extra,
        ))

    def run(self):
        self.jobs.pop(0)()

    def notify(self, method, tid="native", **data):
        self.backend._handle_notification(method, {
            "threadId": "work", "turnId": tid, "turn": {"id": tid, "status": "completed"}, **data,
        })


PNG = dict(name="room.png", mime_type="image/png",
           data="iVBORw0KGgoAAAANSUhEUgAAAAMAAAACCAIAAAASFvFNAAAAFElEQVR4nGNkYPjPAAZMEIqBgQEAESsBA37ueu4AAAAASUVORK5CYII=")


@pytest.mark.parametrize("changes", [
    {"op": "steer"}, {"op": "status"}, {"op": "cancel"}, {"development": True},
    {"expected_engine": ""}, {"expected_engine": "kiro"}, {"expected_engine": "opencode"},
    {"images": []}, {"images": [PNG] * 5}, {"images": [dict(PNG, url="/api/uploads/private.png")]},
    {"images": [dict(PNG, path="private.png")]}, {"images": [dict(PNG, data="https://example.invalid/file")]},
    {"images": [dict(PNG, mime_type="image/gif")]},
    {"url": "/api/uploads/private.png"},
])
def test_vision_only_accepts_inline_images_on_supported_discussion_starts(changes):
    params = dict(work_id="work", op="start", turn_key="k", expected_engine="codex", images=[PNG])
    with pytest.raises(ValidationError):
        GroupTurnRequest(**{**params, **changes})


def test_vision_start_requires_dedicated_internal_route(monkeypatch):
    from zhongling import daemon

    calls = Mock(return_value={"state": "running"})
    monkeypatch.setattr(daemon, "daemon_runtime", SimpleNamespace(
        shutting_down=False, group_turns=SimpleNamespace(request=calls),
    ))

    def post(route, **fields):
        req = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"), headers={"content-type": "application/json"},
                              url=SimpleNamespace(path="/internal/chatgroup-" + route))
        body = GroupTurnRequest(work_id="work", op="start", turn_key="k", expected_engine="codex", **fields)
        return asyncio.run(daemon.chatgroup_turn(body, req))

    for route, fields in (("vision", {}), ("turn", {"images": [PNG]}), ("development", {"images": [PNG]})):
        with pytest.raises(HTTPException) as exc:
            post(route, **fields)
        assert exc.value.status_code == 409
    calls.assert_not_called()
    assert post("vision", images=[PNG]) == {"state": "running"}
    calls.assert_called_once()


@pytest.mark.parametrize("engine,module", [("codex", codex_backend), ("agy", swarm)])
def test_vision_persist_once_only_after_acceptance_and_deliver_native_blocks(monkeypatch, tmp_path, engine, module):
    monkeypatch.setattr(module, "DATA_DIR", tmp_path)
    h = Harness(monkeypatch, engine)
    images = [PNG, dict(PNG, name="second.png")]
    upload = tmp_path / "uploads"

    def start():
        return h.call("start", expected_engine=engine, images=images)["state"]

    h.worker.status = "running"
    assert start() == start() == "busy" and not upload.exists()
    h.worker.status = "idle"
    assert start() == start() == "running" and len(h.jobs) == 1
    files = set(upload.iterdir())
    assert len(files) == 2 and all(p.read_bytes() == base64.b64decode(PNG["data"]) for p in files)
    rpc = h.backend._rpc_call = Mock(side_effect=TimeoutError())
    h.run()
    rpc.assert_called_once()
    params = rpc.call_args.args[1]
    if engine == "codex":
        assert {Path(b["path"]) for b in params["input"] if b["type"] == "localImage"} == files
    else:
        assert params["prompt"][1:] == [{"type": "image", "mimeType": "image/png", "data": PNG["data"]}] * 2
    assert start() in ("failed", "unknown") and not h.jobs
    assert set(upload.iterdir()) == files


@pytest.mark.parametrize("engine", ["codex", "agy"])
def test_managed_group_prompt_never_resolves_an_existing_private_image(monkeypatch, engine):
    h = Harness(monkeypatch, engine)
    save = h.backend._save_uploaded_images = Mock(side_effect=AssertionError("private uploads must not be read"))
    with pytest.raises(ValueError):
        h.backend.send_prompt("work", "task", images=[{"url": "/api/uploads/private.png"}],
                              group_turn=GroupTurn(1, engine, h.backend))
    save.assert_not_called()
    assert not h.jobs and h.worker.status == "idle"


@pytest.mark.parametrize("engine", ["codex", "agy"])
def test_vision_partial_upload_does_not_submit_text_only_or_retry(monkeypatch, engine):
    h = Harness(monkeypatch, engine)
    save = h.backend._save_uploaded_images = Mock(return_value=([], []))
    for _ in range(2):
        assert h.call("start", expected_engine=engine, images=[PNG])["state"] == "failed"
    save.assert_called_once()
    assert not h.jobs and h.worker.status == "idle"


def test_claim_once_and_never_correlate_by_last_message(monkeypatch):
    h = Harness(monkeypatch)
    h.worker.status = "waiting_permission"
    assert h.call("start") == {"state": "busy"}
    h.worker.status = "idle"
    h.record.user_stage = "paused"
    assert h.call("start") == {"state": "busy"}
    h.record.user_stage = "active"
    assert h.call("start")["state"] == "running"
    assert h.call("start")["state"] == "running"
    assert h.call("start", key="different") == {"state": "busy"}
    assert len(h.jobs) == 1
    assert h.call("steer", revision=2)["state"] == "running"
    assert h.call("cancel", wid="other")["state"] == "unknown"
    h.run()
    start = h.backend._rpc_call.call_args.args[1]
    assert start["sandboxPolicy"] == {"type": "readOnly"}
    assert start["approvalPolicy"] == "never"
    assert h.worker.auto_approve  # owner's non-room setting is unchanged
    h.notify("item/completed", item={"type": "agentMessage", "phase": "commentary", "text": "private"})
    h.notify("item/completed", item={"type": "commandExecution", "text": "tool data"})
    h.notify("item/completed", item={"type": "agentMessage", "text": "shareable"})
    h.notify("item/completed", tid="other", item={"type": "agentMessage", "text": "wrong turn"})
    h.notify("turn/completed", tid="other")
    assert h.call("status") == {"state": "running", "revision": 1}
    h.notify("turn/completed")
    h.backend.send_prompt("work", "owner's private task")
    assert h.call("status") == {"state": "done", "revision": 1, "text": "shareable"}
    assert h.call("start", key="next") == {"state": "busy"}
    assert h.call("cancel") == {"state": "cancelled"}
    assert h.call("status") == {"state": "cancelled", "revision": 1}
    h.backend._rpc_call.assert_called_once()
    h.turns = GroupTurns()  # daemon restart
    assert h.call("status") == {"state": "unknown"}


def test_engine_binding_and_cancel_survive_remapping(monkeypatch):
    h = Harness(monkeypatch)
    assert h.call("start", expected_engine="agy") == {"state": "failed"}
    assert not h.jobs
    assert h.call("start", expected_engine="codex")["state"] == "running"
    h.run()
    h.record.source_type = "agy"
    h.backend_for = Mock(side_effect=AssertionError("must not target a replacement engine"))
    assert h.call("cancel") == {"state": "cancelled"}
    h.backend._rpc_call.assert_called_with(
        "turn/interrupt", {"threadId": "work", "turnId": "native"}, timeout=10.0,
    )


def test_native_steer_requires_ack_and_exact_active_id(monkeypatch):
    h = Harness(monkeypatch)
    h.call("start")
    h.run()
    rpc = h.backend._rpc_call
    rpc.return_value = {"turnId": "native"}
    h.notify("item/completed", item={"type": "agentMessage", "text": "obsolete"})
    for _ in range(2):
        assert h.call("steer", revision=2, prompt="new")["state"] == "steered"
    assert h.call("steer", revision=2, prompt="conflict")["state"] == "unsupported"
    assert rpc.call_count == 2
    rpc.assert_called_with("turn/steer", {
        "threadId": "work", "expectedTurnId": "native", "input": [{"type": "text", "text": "new"}],
    }, timeout=10.0)
    h.notify("item/completed", item={"type": "agentMessage", "text": "updated"})
    h.notify("turn/completed")
    assert h.call("status") == {"state": "done", "revision": 2, "text": "updated"}
    assert h.call("steer", revision=3)["state"] == "unsupported"


def test_steer_timeout_cancellation_and_late_completion(monkeypatch):
    h = Harness(monkeypatch)
    h.call("start")
    h.run()
    rpc = h.backend._rpc_call
    rpc.side_effect = TimeoutError()
    for _ in range(2):
        assert h.call("steer", revision=2)["state"] == "unsupported"
    assert rpc.call_count == 2
    rpc.side_effect = None
    assert h.call("cancel")["state"] == "cancelled"
    rpc.assert_called_with("turn/interrupt", {"threadId": "work", "turnId": "native"}, timeout=10.0)
    assert h.call("start", key="new") == {"state": "busy"}
    h.notify("item/completed", item={"type": "agentMessage", "text": "obsolete"})
    h.notify("turn/completed")
    assert h.call("status") == {"state": "cancelled", "revision": 1}
    assert h.call("start", key="new")["state"] == "running"
    h.call("cancel")  # old attempt must not interrupt the replacement
    assert rpc.call_count == 3


def test_steer_rejects_answer_from_before_ack(monkeypatch):
    h = Harness(monkeypatch)
    h.call("start")
    h.run()

    def ack(*args, **kwargs):
        h.notify("item/completed", item={"type": "agentMessage", "text": "old answer"})
        return {"turnId": "native"}

    h.backend._rpc_call.side_effect = ack
    assert h.call("steer", revision=2)["state"] == "steered"
    h.notify("item/completed", item={"type": "agentMessage", "phase": "commentary", "text": "thinking"})
    h.notify("turn/completed")
    assert h.call("status") == {"state": "failed", "revision": 2}


@pytest.mark.parametrize("engine", ["agy", "codex"])
def test_ambiguous_transport_failure_never_auto_retries(monkeypatch, engine):
    h = Harness(monkeypatch, engine)
    if engine == "codex":
        h.backend._rpc_call.side_effect = TimeoutError()
    else:
        def disconnect(*args, group_turn, **kwargs):
            group_turn.sent = True
            raise RuntimeError("unexpected EOF")

        h.backend._rpc_call = Mock(side_effect=disconnect)
    h.call("start")
    h.run()
    assert h.call("status") == {"state": "unknown", "revision": 1}
    assert h.call("start") == {"state": "unknown", "revision": 1}
    assert not h.jobs
    h.backend._rpc_call.assert_called_once()


@pytest.mark.parametrize("native_id, expected", [("native", "done"), ("mismatch", "failed")])
def test_completion_racing_start_is_verified(monkeypatch, native_id, expected):
    h = Harness(monkeypatch)

    def race(*args, **kwargs):
        h.notify("turn/started")
        h.notify("item/completed", item={"type": "agentMessage", "text": "draft"})
        h.notify("turn/completed")
        assert h.call("status")["state"] == "running"
        return {"turn": {"id": native_id}}

    h.backend._rpc_call.side_effect = race
    h.call("start")
    h.run()
    result = h.call("status")
    assert result["state"] == expected
    assert ("text" in result) == (expected == "done")


@pytest.mark.parametrize("engine", ["agy", "kiro", "opencode"])
def test_acp_scoped_capture_and_explicit_steer_fallback(monkeypatch, engine):
    h = Harness(monkeypatch, engine)
    h.call("start")

    def update(kind, text, replay=False):
        h.backend._handle_session_update({"sessionId": "work", "update": {
            "sessionUpdate": kind, "content": {"text": text}, "_meta": {"kiro": {"replay": replay}},
        }})

    def transport(payload):
        assert payload["method"] == "session/prompt"
        h.backend._handle_rpc_message({"id": payload["id"], "result": {"stopReason": "end_turn"}})

    update("agent_message_chunk", "old replay")
    h.backend._send_json.side_effect = transport
    real_rpc = h.backend._rpc_call

    def exchange(method, params, timeout, **kw):
        result = real_rpc(method, params, timeout, **kw)
        assert h.call("steer", revision=2) == {"state": "unsupported"}
        update("agent_message_chunk", "progress")
        update("tool_call", "private")
        update("agent_message_chunk", "history", replay=True)
        update("agent_thought_chunk", "private")
        update("agent_message_chunk", "answer")
        return result

    h.backend._rpc_call = exchange
    h.run()
    assert h.call("status") == {"state": "done", "revision": 1, "text": "answer"}


def test_acp_cancel_does_not_follow_session_into_private_turn(monkeypatch):
    h = Harness(monkeypatch, "agy")
    h.call("start")

    def simulate(method, params, timeout, group_turn):
        group_turn.sent = True
        assert h.call("cancel")["state"] == "cancelled"
        with pytest.raises(WorkerBusy):
            h.backend.send_prompt("work", "private")
        return {"stopReason": "cancelled"}

    h.backend._rpc_call = simulate
    h.run()
    h.backend.send_prompt("work", "private")
    h.call("cancel")
    h.backend._send_json.assert_called_once_with({
        "jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "work"},
    })


@pytest.mark.parametrize("engine", ["agy", "codex"])
def test_cancel_during_warmup_prevents_engine_submission(monkeypatch, engine):
    h = Harness(monkeypatch, engine)
    h.call("start")
    assert h.call("cancel") == {"state": "cancelled"}
    h.run()
    h.backend._send_json.assert_not_called()
    if engine == "codex":
        h.backend._rpc_call.assert_not_called()
    assert h.worker.status == "idle"
    assert h.worker.group_turn is None
    h.store.patch_record.assert_not_called()
