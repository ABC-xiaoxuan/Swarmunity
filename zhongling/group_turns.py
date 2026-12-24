"""Daemon-local correlation for explicitly assigned room turns.

The BFF keeps a durable attempt key. If the daemon has restarted, status returns
unknown. Never recover a result by scanning the session transcript: the owner
may already have continued the conversation privately.
"""

from __future__ import annotations

import threading
from ipaddress import ip_address
from typing import Any, Literal, Mapping

from pydantic import BaseModel, Field, model_validator


def local_turn_transport(host: str, headers: Mapping[str, str]) -> bool:
    """Internal calls are direct JSON posts from the local node, never browser requests."""
    try:
        local = ip_address(host).is_loopback
    except ValueError:
        return False
    return (local and headers.get("content-type", "").split(";", 1)[0].strip().lower() == "application/json"
            and not any(k in headers for k in ("origin", "sec-fetch-site", "forwarded", "x-forwarded-for")))


class GroupTurnRequest(BaseModel, extra="forbid"):
    op: Literal["start", "status", "steer", "cancel"]
    work_id: str = Field(min_length=1, max_length=256)
    turn_key: str = Field(min_length=1, max_length=256)
    prompt: str = Field(default="", max_length=65536)
    revision: int = Field(default=0, ge=0)
    expected_engine: str = Field(default="", max_length=32)
    # Only the node's local approval path can supply these values. Never infer
    # a capability or path from room text, or send this path to a relay.
    development: bool = Field(default=False, strict=True)
    expected_cwd: str = Field(default="", max_length=4096)
    development_timeout: int = Field(default=900, ge=1, le=3600, strict=True)
    images: list[dict[str, str]] = Field(default_factory=list, max_length=4)

    @model_validator(mode="after")
    def check_images(self):
        if "images" in self.model_fields_set:
            if (not self.images or self.op != "start" or self.development
                    or self.expected_engine not in ("codex", "agy")):
                raise ValueError("图片仅用于 Codex 或 agy 群聊讨论的首次投递")
            # The ordinary managed uploader also accepts existing local URLs.
            # Never resolve those or any path supplied by another room member.
            from .chatgroup_media import validate_images
            validate_images(self.images)
        return self


class WorkerBusy(ValueError):
    """The backend refused this prompt before accepting it."""


class GroupTurn:
    def __init__(self, revision: int, engine: str, backend: Any, *, development_cwd: str = ""):
        self.revision = revision
        self.engine = engine
        self.backend = backend
        self.development_cwd = development_cwd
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
                if req.development and (rec.source_type != "codex" or req.expected_engine != "codex"
                                        or not req.expected_cwd or req.expected_cwd != rec.cwd):
                    return {"state": "failed"}
                if rec.user_stage != "active" or any(i.status == "ready" for i in rec.ideas):
                    return {"state": "busy"}
                # Keep controls bound to the same backend even if the owner
                # changes the managed record while this attempt is running.
                turn = GroupTurn(req.revision, rec.source_type, runtime.backend_for(wid),
                                 development_cwd=req.expected_cwd if req.development else "")
                try:
                    if req.development:
                        turn.backend.start_development(req, turn)
                    elif req.images:
                        turn.backend.send_prompt(wid, req.prompt, images=req.images, group_turn=turn)
                    else:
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
            if req.op == "start" and (req.development != bool(turn.development_cwd)
                                      or (req.development and req.expected_cwd != turn.development_cwd)):
                return {"state": "failed"}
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
                # An edit grant authorizes a single approved instruction. A
                # change in direction requires a fresh attempt and approval.
                if turn.development_cwd or req.development:
                    return {"state": "unsupported"}
                if turn.last_steer == req.revision and turn.last_prompt == req.prompt:
                    return {"state": "steered"}
                if (turn.state != "running" or req.revision <= max(turn.revision, turn.rejected_revision)
                        or not req.prompt.strip()):
                    return {"state": "unsupported"}
            return {"state": turn.backend.control_group_turn(turn, req)}
