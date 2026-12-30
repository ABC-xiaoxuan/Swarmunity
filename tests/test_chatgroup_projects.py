"""Project board, task delivery and legacy room regression tests. SQLite only."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from itertools import count
import json
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from zhongling import chatgroup
from zhongling.chatgroup import ChatgroupStore


HOST, LEAD, AUTHOR, OWNER, OBSERVER = (
    "host@example.com",
    "lead@example.com",
    "writer@example.com",
    "operator@example.com",
    "observer@example.com",
)
AGENT, OTHER = "a_" + "1" * 24, "a_" + "2" * 24


def reject(code, fn, *args, **kwargs):
    with pytest.raises(HTTPException) as error:
        fn(*args, **kwargs)
    assert error.value.status_code == code, error.value.detail


def task(state):
    return next(item for item in state["space"] if item["kind"] == "task")


class Board:
    def __init__(self, path):
        self.store = ChatgroupStore(path)
        self.serial = count()
        self.room = self.store.execute(HOST, dict(
            op="create", title="Units", allowed_nodes=[LEAD, AUTHOR, OWNER, OBSERVER],
        ))["token"]
        for node, mid in ((HOST, OTHER), (OWNER, AGENT)):
            self.call(node, "attach", member=mid, name="Reviewer", engine="codex")
        self.call(OBSERVER)
        self.project = self.call(LEAD, "project", name="Timing", goal="Normalize units")["projects"][0]

    def call(self, node=HOST, op="state", **data):
        if op != "state":
            data.setdefault("client_id", f"request-{next(self.serial)}")
        return self.store.execute(node, dict(op=op, room=self.room, **data))

    def create(self, **data):
        fields = dict(kind="task", text="Check seconds", target=AGENT, project_id=self.project["id"])
        return task(self.call(AUTHOR, "space", **{**fields, **data}))

    def edit(self, node, item, **fields):
        return task(self.call(node, "task", item=item["id"], revision=item["revision"], **fields))

    def dispatch(self, item, **fields):
        return self.call(AUTHOR, "dispatch", item=item["id"], revision=item["revision"], **fields)

    def act(self, node, op, delivery, **data):
        return self.call(node, op, delivery=delivery["id"], revision=delivery["revision"], **data)


@pytest.fixture
def board(tmp_path):
    return Board(tmp_path / "group.sqlite3")


def test_project_authority_version_and_archiving(board):
    p = board.project
    assert p["author"] == "h_" + LEAD and p["revision"] == 1 and not p["archived"]
    assert p["can_edit"] and board.call()["projects"][0]["can_edit"]
    assert not board.call(AUTHOR)["projects"][0]["can_edit"]
    key = dict(project_id=p["id"], revision=1)
    reject(403, board.call, AUTHOR, "project_edit", **key, goal="overwrite")
    reject(400, board.call, HOST, "project_edit", **key, name="a" * 49)
    reject(400, board.call, LEAD, "project_edit", **key, goal="x" * 501)
    p = board.call(HOST, "project_edit", **key, goal="Measure in seconds")["projects"][0]
    assert p["revision"] == 2 and p["name"] == "Timing" and p["author"] == "h_" + LEAD
    reject(409, board.call, LEAD, "project_edit", **key, name="stale")
    item = board.create()
    key["revision"] = p["revision"]
    reject(409, board.call, LEAD, "project_edit", **key, archived=True)
    board.edit(AUTHOR, item, status="done")
    p = board.call(LEAD, "project_edit", **key, archived=True)["projects"][0]
    assert p["archived"]
    reject(409, board.create)
    state = board.call(HOST, "project_edit", project_id=p["id"], revision=p["revision"], archived=False)
    assert not state["projects"][0]["archived"] and len(state["space"]) == 1


def test_task_permissions_are_node_scoped_and_rejected_patches_are_atomic(board):
    item = board.create(priority="high", due="2028-02-29", note="Round once")
    assert item["revision"] == 1 and item["status"] == "todo" and not item["done"]
    assert item["execution"] is None and item["target"] == AGENT
    for node in (HOST, LEAD, AUTHOR, OWNER):
        assert task(board.call(node))["can_edit"]
    outsider = task(board.call(OBSERVER))
    assert not any(outsider[flag] for flag in ("can_edit", "can_claim", "can_dispatch"))
    reject(403, board.edit, OBSERVER, item, text="overwrite")
    reject(403, board.call, OBSERVER, "toggle", item=item["id"])
    reject(403, board.call, OBSERVER, "dispatch", item=item["id"], revision=1)
    reject(403, board.call, "not-in-room@example.com", "state")
    for patch in (dict(due="2027-02-29"), dict(priority="now"), dict(status="lost"), dict(note="x" * 501)):
        reject(400, board.edit, LEAD, item, text="partial write", **patch)
    for revision in (True, "1", 0, 1.0):
        reject(409, board.call, AUTHOR, "task", item=item["id"], revision=revision, status="doing")
    assert task(board.call(AUTHOR)) == item
    changed = board.edit(OWNER, item, status="doing", note="Checking")
    assert changed["revision"] == 2 and changed["history"][-1]["by"] == "h_" + OWNER
    reject(409, board.edit, HOST, item, status="done")
    moved = board.edit(LEAD, changed, target=OTHER, due="", priority="low")
    assert not task(board.call(OWNER))["can_edit"]
    reject(403, board.edit, OWNER, moved, status="done")
    assert not board.call()["deliveries"]  # Assigning the card is not an instruction.


def test_departed_assignee_no_longer_delegates_edit_rights_to_node(board):
    item = board.create()
    assert task(board.call(OWNER))["can_edit"]
    board.call(OWNER, "detach", member=AGENT)
    # Reattaching under the same alias must not inherit the old identity.
    state = board.call(OWNER, "attach", member="a_" + "3" * 24, name="Reviewer", engine="codex")
    retired = task(state)
    assert retired["target"] == item["target"] and not retired["can_edit"]
    reject(403, board.edit, OWNER, retired, status="done")
    assert not task(board.call(HOST))["can_dispatch"]


def test_project_scope_change_invalidates_pending_dispatch_and_retry(board):
    item = board.create(priority="high", due="2028-01-02", note="Background only")
    edit = dict(project_id=board.project["id"], revision=1, client_id="update-goal", goal="Use milliseconds")
    changed = board.call(LEAD, "project_edit", **edit)
    current = task(changed)
    assert current["revision"] > item["revision"]
    board.store = ChatgroupStore(board.store.path)
    assert task(board.call(LEAD, "project_edit", **edit)) == current
    reject(409, board.dispatch, item, client_id="dispatch")
    result = board.dispatch(current, client_id="dispatch")
    assert len(result["deliveries"]) == 1
    d = result["deliveries"][0]
    assert d["task_id"] == current["id"]
    assert d["instruction"] == item["text"]
    assert d["task_brief"] == dict(project="Timing", goal="Use milliseconds", priority="high",
                                   due="2028-01-02", note="Background only")


def test_project_and_task_references_are_scoped_to_one_room(board):
    card = board.create()
    other = Board(board.store.path)
    reject(409, other.create, project_id=board.project["id"])
    reject(409, other.call, HOST, "project_edit", project_id=board.project["id"], revision=1, name="wrong")
    reject(409, other.dispatch, card)
    assert not other.call()["space"] and not board.call()["deliveries"]
    assert task(board.call(AUTHOR)) == card


def test_concurrent_claim_has_one_winner_and_only_allows_self_assignment(board):
    item = board.create(target="", project_id="")
    assert task(board.call(OBSERVER))["can_claim"]
    reject(403, board.edit, OBSERVER, item, target="h_" + HOST)
    reject(403, board.edit, OBSERVER, item, target="h_" + OBSERVER, text="rewrite")

    def claim(node):
        try:
            return board.edit(node, item, target="h_" + node)["target"]
        except HTTPException as exc:
            return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(claim, (OWNER, OBSERVER)))
    final = task(board.call())
    assert final["revision"] == 2 and final["text"] == item["text"]
    assert final["target"] in ("h_" + OWNER, "h_" + OBSERVER)
    assert outcomes.count(final["target"]) == outcomes.count(409) == 1
    reject(409, board.dispatch, final)


def test_dispatch_is_durable_single_target_and_review_fences_stale_results(board):
    source = board.call(AUTHOR, "send", text="Sample 1250 ms")["messages"][0]
    item = board.create(message_id=source["id"], client_id="task")
    assert board.create(message_id=source["id"], client_id="task")["id"] == item["id"]
    assert item["can_dispatch"]

    def send(_):
        return board.dispatch(item, client_id="one-dispatch")["deliveries"][-1]["id"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(send, range(8)))
    board.store = ChatgroupStore(board.store.path)
    assert set(ids) == {send(None)}
    state = board.call()
    assert len(state["space"]) == len(state["deliveries"]) == 1
    d, active = state["deliveries"][0], task(state)
    assert d["target"] == AGENT and d["state"] == "queued"
    assert state["messages"][-1]["targets"] == [AGENT]
    assert active["execution"]["delivery"] == d["id"]
    assert active["execution"]["message_id"] == d["message_id"]
    assert not active["can_edit"] and not active["can_dispatch"]
    reject(409, board.edit, HOST, active, target=OTHER)
    reject(409, board.call, HOST, "toggle", item=item["id"])
    reject(409, board.dispatch, active)
    board.act(OWNER, "ack", d, event="claim")
    steered = board.act(AUTHOR, "control", d, action="steer", text="Report seconds only")
    current = steered["deliveries"][0]
    assert task(steered)["execution"]["state"] == current["state"] == "steering"
    reject(409, board.act, OWNER, "ack", d, event="review")
    board.act(OWNER, "ack", current, event="steered")
    board.act(OWNER, "ack", current, event="review")
    reject(409, board.act, OWNER, "publish", d, text="late")
    reject(403, board.act, AUTHOR, "publish", current, text="forged")
    reject(400, board.act, OWNER, "publish", current, text="chain", targets=[OTHER])
    for _ in range(2):
        result = board.act(OWNER, "publish", current, text="1.25 s", client_id="answer")
    final = task(result)
    assert final["status"] == "review" and not final["done"] and final["can_edit"]
    assert final["execution"]["state"] == "done"
    assert final["execution"]["result_id"] == result["messages"][-1]["id"]
    assert result["messages"][-1]["reply_to"] == d["message_id"]
    assert len(result["messages"]) == 4 and len(result["deliveries"]) == 1
    assert board.edit(AUTHOR, final, status="done")["done"]
    # Simulate timeline rotation after acceptance. The card must retain both
    # public messages even when its old delivery has fallen out of the queue.
    state = board.call()
    state["deliveries"].extend(dict(state="done", message_id=f"m{i}") for i in range(181))
    state["messages"].extend(dict(id=f"m{i}", quote="", reply_to="") for i in range(260))
    chatgroup._trim(state)
    assert not any(entry.get("id") == d["id"] for entry in state["deliveries"])
    assert {source["id"], d["message_id"], final["execution"]["result_id"]} <= {
        msg["id"] for msg in state["messages"]
    }


def test_external_assistant_task_requires_approval_again_on_steer(board):
    assistant = "a_" + "4" * 24
    board.call(OWNER, "attach", member=assistant, name="Reviewer", engine="codex", role="assistant")
    state = board.dispatch(board.create(target=assistant))
    d = state["deliveries"][0]
    assert task(state)["execution"]["state"] == d["state"] == "approval"
    reject(403, board.act, HOST, "control", d, action="approve")
    approved = board.act(OWNER, "control", d, action="approve")["deliveries"][0]
    board.act(OWNER, "ack", approved, event="claim")
    changed = board.act(AUTHOR, "control", approved, action="steer", text="Change units")
    assert task(changed)["execution"]["state"] == "approval"
    assert not board.call(OWNER, "poll")["deliveries"]
    reject(409, board.act, OWNER, "ack", approved, event="review")


@pytest.mark.parametrize("outcome", ["failed", "stopped", "expired", "revoked"])
def test_unsuccessful_execution_blocks_card_without_automatic_redispatch(board, monkeypatch, outcome):
    d = board.dispatch(board.create())["deliveries"][0]
    board.act(OWNER, "ack", d, event="claim")
    if outcome == "failed":
        board.act(OWNER, "ack", d, event="failed")
    elif outcome == "stopped":
        board.act(AUTHOR, "control", d, action="stop")
    elif outcome == "revoked":
        board.call(HOST, "access", allowed_nodes=[LEAD, AUTHOR, OBSERVER])
    else:
        monkeypatch.setattr(chatgroup, "time", SimpleNamespace(time=lambda: d["expires"]))
    state = board.call(AUTHOR)
    blocked = task(state)
    assert blocked["status"] == "blocked" and not blocked["done"] and blocked["can_edit"]
    expected = "stopped" if outcome == "revoked" else outcome
    assert blocked["execution"]["state"] == expected
    assert not blocked["execution"]["result_id"]
    reject(403 if outcome == "revoked" else 409, board.act, OWNER, "publish", d, text="obsolete")
    updated = board.edit(AUTHOR, blocked, target=OTHER, status="todo")
    assert len(board.call()["deliveries"]) == 1
    replacement = board.dispatch(updated)["deliveries"][-1]
    assert replacement["id"] != d["id"] and replacement["target"] == OTHER


def test_frozen_room_allows_organizing_but_requires_manual_resume(board):
    d = board.dispatch(board.create())["deliveries"][0]
    board.act(OWNER, "ack", d, event="claim")
    state = board.call(HOST, "freeze", frozen=True, revision=0)
    paused = state["deliveries"][0]
    assert task(state)["execution"]["state"] == paused["state"] == "paused"
    assert not task(state)["can_dispatch"]
    reject(409, board.act, OWNER, "ack", d, event="review")
    second = board.call(LEAD, "space", kind="task", target=OTHER, text="Other")["space"][-1]
    changed = board.call(LEAD, "task", item=second["id"], revision=1, priority="high")["space"][-1]
    assert changed["priority"] == "high" and not changed["can_dispatch"]
    reject(409, board.call, LEAD, "dispatch", item=changed["id"], revision=changed["revision"])
    state = board.call(HOST, "freeze", frozen=False, revision=1)
    assert state["deliveries"][0]["state"] == "paused" and len(state["deliveries"]) == 1
    resumed = board.act(AUTHOR, "control", paused, action="resume")
    assert task(resumed)["execution"]["state"] == "queued"


def test_legacy_sqlite_task_and_toggle_survive_restart(board):
    item = board.create(project_id="")
    board.call(AUTHOR, "space", kind="note", text="Keep this note")
    # Simulate the pre-project persisted room, including an already completed task.
    with closing(sqlite3.connect(board.store.path)) as db, db:
        data = json.loads(db.execute("SELECT data FROM rooms WHERE token=?", (board.room,)).fetchone()[0])
        data.pop("projects", None)
        old = {k: item[k] for k in ("id", "kind", "author", "text", "message_id", "target", "ts")}
        data["space"][0] = dict(old, done=True)
        db.execute("UPDATE rooms SET data=? WHERE token=?", (json.dumps(data), board.room))
    board.store = ChatgroupStore(board.store.path)
    legacy = board.call(AUTHOR)
    migrated = task(legacy)
    assert not legacy["projects"] and migrated["project_id"] == ""
    assert migrated["status"] == "done" and migrated["done"] and migrated["revision"] == 1
    for _ in range(2):
        state = board.call(AUTHOR, "toggle", item=item["id"], client_id="toggle-once")
    assert not task(state)["done"] and task(state)["status"] == "todo"
    assert task(state)["revision"] == 2 and state["space"][1]["text"] == "Keep this note"
