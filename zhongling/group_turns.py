"""Daemon-local correlation for explicitly assigned room turns.

The BFF keeps a durable attempt key. If the daemon has restarted, status returns
unknown. Never recover a result by scanning the session transcript: the owner
may already have continued the conversation privately.
"""

from __future__ import annotations

import threading
from typing import Any, Literal

from pydantic import BaseModel, Field


class GroupTurnRequest(BaseModel):
    op: Literal["start", "status", "steer", "cancel"]
    work_id: str = Field(min_length=1, max_length=256)
    turn_key: str = Field(min_length=1, max_length=256)
    prompt: str = Field(default="", max_length=65536)
    revision: int = Field(default=0, ge=0)
    expected_engine: str = Field(default="", max_length=32)


class WorkerBusy(ValueError):
    """The backend refused this prompt before accepting it."""


class GroupTurn:
    def __init__(self, revision: int, engine: str, backend: Any):
        self.revision = revision
        self.engine = engine
        self.backend = backend
        self.state = "running"
        self.text = ""
        self.native_id = ""
        self.early_completion: tuple[str, str] | None = None
        self.sent = False
        self.controls = threading.Lock()
        self.last_steer: int | None = None
        self.last_prompt = ""
        self.rejected_revision = -1

    def finish(self, state: str, text: str = "") -> None:
        # Called under the backend's worker lock. A cancelled result stays
        # cancelled even if the engine sends a late successful completion.
        if self.state == "running":
            self.text = text.strip()[:32000] if state == "done" else ""
            self.state = "failed" if state == "done" and not self.text else state

    def snapshot(self) -> dict[str, Any]:
        state = self.state
        result = {"state": state, "revision": self.revision}
        if state == "done":
            result["text"] = self.text
        return result


class GroupTurns:
    """Track accepted attempts across BFF reconnects, independent of private turns."""

    def __init__(self):
        self._lock = threading.Lock()
        self._turns: dict[tuple[str, str], GroupTurn] = {}

    def request(self, runtime: Any, req: GroupTurnRequest) -> dict[str, Any]:
        wid = req.work_id
        key = (wid, req.turn_key)
        with self._lock:
            turn = self._turns.get(key)
            if turn is None:
                if req.op != "start":
                    return {"state": "unknown"}
                rec = runtime.store.get(wid)
                if not rec or rec.source_type == "manual" or not req.prompt.strip():
                    return {"state": "failed"}
                if req.expected_engine and req.expected_engine != rec.source_type:
                    return {"state": "failed"}
                if rec.user_stage != "active" or any(i.status == "ready" for i in rec.ideas):
                    return {"state": "busy"}
                # Keep controls bound to the same backend even if the owner
                # changes the managed record while this attempt is running.
                turn = GroupTurn(req.revision, rec.source_type, runtime.backend_for(wid))
                try:
                    turn.backend.send_prompt(wid, req.prompt, group_turn=turn)
                except WorkerBusy:
                    return {"state": "busy"}
                except Exception:
                    turn.finish("failed")
                self._turns[key] = turn
                # Bound private drafts held in RAM, without evicting live work.
                if len(self._turns) > 512:
                    oldest = next((k for k, t in self._turns.items()
                                   if k != key and t.state != "running"), None)
                    if oldest:
                        self._turns.pop(oldest)

        with turn.controls:
            if req.op in ("start", "status"):
                return turn.snapshot()
            if req.op == "cancel":
                if turn.state == "running":
                    outcome = turn.backend.control_group_turn(turn, req)
                    if outcome != "cancelled":
                        return {"state": outcome}
                # Completion may have raced a successful cancellation. Never
                # serve that old draft or acknowledge a stale steer again.
                turn.state = "cancelled"
                turn.text = turn.last_prompt = ""
                turn.last_steer = None
                return {"state": "cancelled"}
            if req.op == "steer":
                if turn.last_steer == req.revision and turn.last_prompt == req.prompt:
                    return {"state": "steered"}
                if (turn.state != "running" or req.revision <= max(turn.revision, turn.rejected_revision)
                        or not req.prompt.strip()):
                    return {"state": "unsupported"}
            return {"state": turn.backend.control_group_turn(turn, req)}
