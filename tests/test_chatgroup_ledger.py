"""Relay ledger semantics with a temporary database and no network, workers or credentials."""
from concurrent.futures import ThreadPoolExecutor
from itertools import count
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from zhongling import chatgroup
from zhongling.chatgroup import ChatgroupStore


HOST, GUEST, OBSERVER = "alpha@example.com", "beta@example.com", "observer@example.com"
A, B = "a_" + "1" * 24, "a_" + "2" * 24


class Group:
    def __init__(self, path):
        self.store = ChatgroupStore(path)
        self.serial = count()
        self.token = self.store.execute(HOST, {
            "op": "create", "title": "Study", "allowed_nodes": [GUEST, OBSERVER],
        })["token"]

    def call(self, node, op="state", **body):
        if op in ("send", "publish", "space", "toggle", "round") and "client_id" not in body:
            body["client_id"] = f"req-{next(self.serial)}"
        return self.store.execute(node, {"op": op, "room": self.token, **body})

    def act(self, node, op, delivery, **body):
        state = self.call(node, op, delivery=delivery["id"], revision=delivery["revision"], **body)
        return next(d for d in state["deliveries"] if d["id"] == delivery["id"])

    def assign(self, node=HOST, target=B, text="Review the proposal"):
        return self.call(node, "send", targets=[target], text=text)["deliveries"][-1]


@pytest.fixture
def group(tmp_path):
    group = Group(tmp_path / "rooms.sqlite")
    for node, key in ((HOST, A), (GUEST, B)):
        group.call(node, "attach", member=key, name="Reviewer", engine="codex", work_id="private")
    return group


def denied(status, fn, *args, **kwargs):
    with pytest.raises(HTTPException) as caught:
        fn(*args, **kwargs)
    assert caught.value.status_code == status


def test_identity_access_and_revocation(group):
    assert group.store.execute("unknown@example.com", {"op": "list"})["rooms"] == []
    denied(403, group.call, "unknown@example.com")
    denied(403, group.call, GUEST, "access", allowed_nodes=["unknown@example.com"])
    denied(403, group.call, HOST, "detach", member=B)
    denied(409, group.call, HOST, "attach", member=B, name="Reviewer", engine="codex")
    state = group.call(GUEST, "send", author=A, text="hello", work_id="secret", history=["private"])
    assert not state["allowed_nodes"]
    assert state["messages"][0]["author"] == state["me"] == "h_" + GUEST
    assert "private" not in str(state) and "secret" not in str(state)
    agents = [m for m in state["members"] if m["kind"] == "agent"]
    assert {(m["id"], m["node_id"], m["name"]) for m in agents} == {
        (A, HOST, "Reviewer"), (B, GUEST, "Reviewer"),
    }
    d = group.assign()
    denied(403, group.act, HOST, "ack", d, event="claim")
    denied(403, group.act, OBSERVER, "control", d, action="stop")
    assert group.act(GUEST, "ack", d, event="claim")["state"] == "running"
    assert group.act(GUEST, "ack", d, event="review")["state"] == "review"
    denied(403, group.act, HOST, "publish", d, text="impersonation")
    revoked = group.call(HOST, "access", allowed_nodes=[])
    assert revoked["deliveries"][-1]["state"] == "stopped"
    assert not any(m["active"] for m in revoked["members"] if m["node_id"] == GUEST)
    assert group.store.execute(GUEST, {"op": "list"})["rooms"] == []
    denied(403, group.act, GUEST, "publish", d, text="stale", targets=[A])
    group.call(HOST, "access", allowed_nodes=[GUEST])
    denied(409, group.call, GUEST, "attach", member=B, name="Reviewer", engine="codex")
    denied(409, group.act, GUEST, "publish", d, text="stale", targets=[A])
    denied(409, group.assign)


def test_room_isolation_and_opaque_ids(group):
    first = group.call(HOST, "send", text="only in room 1", targets=[A], client_id="r")
    create = {"op": "create", "title": "room 2", "client_id": "create-1"}
    second = group.store.execute(HOST, create)
    assert ChatgroupStore(group.store.path).execute(HOST, create)["token"] == second["token"]
    assert group.store.execute(GUEST, create)["token"] != second["token"]
    assert not second["messages"] and not second["deliveries"]
    other = {"op": "send", "room": second["token"], "text": "other", "client_id": "r"}
    denied(403, group.store.execute, GUEST, other)
    denied(409, group.store.execute, HOST, {**other, "targets": [A]})
    denied(409, group.store.execute, HOST, {**other, "quote": first["messages"][0]["id"]})
    assert len(group.store.execute(HOST, other)["messages"]) == 1
    assert len(group.call(HOST)["messages"]) == 1


def test_reject_untyped_requests_without_mutating_state(group):
    d = group.assign()
    for value in (True, 1.0, "1", None):
        denied(409, group.call, HOST, "control", delivery=d["id"], action="stop", revision=value)
    denied(400, group.call, GUEST, "attach", member=B, name="fake", engine=[])
    denied(400, group.call, GUEST, "detach", member={})
    denied(400, group.call, HOST, "send", text="bad", targets=B)
    assert group.call(HOST)["deliveries"] == [d]


def test_concurrent_retries_and_restart_share_receipts(group):
    def send(_):
        state = group.call(HOST, "send", text="one", client_id="cli:sample.1", targets=[A, A, B, "h_" + GUEST])
        return state["messages"][-1]["id"]

    with ThreadPoolExecutor(max_workers=4) as threads:
        ids = list(threads.map(send, range(8)))
    assert len(set(ids)) == 1
    group.store = ChatgroupStore(group.store.path)
    assert send(None) == ids[0]
    state = group.call(GUEST, "send", text="two", client_id="cli:sample.1")
    assert [m["text"] for m in state["messages"]] == ["one", "two"]
    assert [d["target"] for d in state["deliveries"]] == [A, B]
    assert all(d["message_id"] == ids[0] and d["state"] == "queued" for d in state["deliveries"])
    denied(400, group.call, HOST, "send", text="missing id", client_id="")


def test_active_assignment_keeps_its_quote_when_timeline_rotates(group):
    original = group.call(HOST, "send", text="constraints")["messages"][0]
    state = group.call(HOST, "send", targets=[B], text="summarize", quote=original["id"])
    task = state["deliveries"][0]
    # Exercise compaction without requiring hundreds of extra SQLite transactions.
    state["messages"].extend(dict(id=str(i), quote="", reply_to="") for i in range(500))
    chatgroup._trim(state)
    kept = {message["id"] for message in state["messages"]}
    assert {task["message_id"], original["id"], "499"} <= kept
    assert "0" not in kept


def test_worker_poll_only_includes_context_for_local_pending_prompts(group):
    denied(403, group.call, "outside@example.com", "poll")
    quote = group.call(HOST, "send", text="constraints")["messages"][0]
    group.call(HOST, "space", kind="decision", text="public goal")
    group.call(HOST, "space", kind="task", text="check", target=B)
    group.assign(target=A)
    d = group.call(HOST, "send", targets=[B], text="verify", quote=quote["id"])["deliveries"][-1]
    for i in range(10):
        group.call(HOST, "send", text=f"line {i}")
    state = group.call(GUEST, "poll")
    assert [job["id"] for job in state["deliveries"]] == [d["id"]]
    assert [item["text"] for item in state["space"]] == ["public goal"]
    texts = [m["text"] for m in state["messages"]]
    assert texts[:2] == ["constraints", "verify"] and texts[-1] == "line 9" and "line 0" not in texts
    group.act(GUEST, "ack", d, event="claim")
    working = group.call(GUEST, "poll")
    assert "messages" not in working and "space" not in working
    group.act(HOST, "control", d, action="pause")
    assert not group.call(GUEST, "poll")["deliveries"]


def test_directed_reply_and_single_hop_handoff(group):
    text = f"> @{B}\n```\n@{A}\n```"
    assert not group.call(HOST, "send", text=text)["deliveries"]
    d = group.assign(target=A)
    group.act(HOST, "ack", d, event="claim")
    group.act(HOST, "ack", d, event="review")
    for targets in ([A], ["h_" + GUEST], [A, B]):
        denied(400, group.act, HOST, "publish", d, targets=targets, text=text)
    assert len(group.call(HOST)["messages"]) == 2
    handoff = dict(text="please verify", targets=[B], client_id="pub-1")
    assert group.act(HOST, "publish", d, **handoff)["state"] == "done"
    group.store = ChatgroupStore(group.store.path)
    assert group.act(HOST, "publish", d, **handoff)["state"] == "done"
    state = group.call(GUEST)
    assert len(state["deliveries"]) == 2
    result, follow = state["messages"][-1], state["deliveries"][-1]
    assert result["author"] == A and result["reply_to"] == d["message_id"]
    assert follow["sender"] == A and follow["target"] == B and follow["hop"] == 1
    group.act(GUEST, "ack", follow, event="claim")
    group.act(GUEST, "ack", follow, event="review")
    denied(400, group.act, GUEST, "publish", follow, text="echo", targets=[A])
    group.act(GUEST, "publish", follow, text=text)
    state = group.call(HOST)
    final = state["messages"][-1]
    assert final["author"] == B and final["reply_to"] == result["id"] and not final["targets"]
    assert len(group.call(HOST, "send", text=text, quote=final["id"])["deliveries"]) == 2
    state = group.call(HOST, "send", text="reply", reply_to=final["id"])
    assert state["messages"][-1]["targets"] == [B]
    assert len(state["deliveries"]) == 3 and state["deliveries"][-1]["hop"] == 0


def test_fifo_busy_resume_and_detach(group):
    first, second = group.assign(), group.assign()
    denied(409, group.act, GUEST, "ack", second, event="claim")
    group.act(GUEST, "ack", first, event="claim")
    assert group.act(GUEST, "ack", first, event="busy")["state"] == "queued"
    denied(409, group.act, GUEST, "ack", second, event="claim")
    paused = group.act(HOST, "control", first, action="pause")
    assert paused["state"] == "paused"
    group.act(GUEST, "ack", second, event="claim")
    resumed = group.act(HOST, "control", paused, action="resume")
    assert resumed["state"] == "queued"
    denied(409, group.act, GUEST, "ack", resumed, event="claim")
    group.act(GUEST, "ack", second, event="failed")
    group.act(GUEST, "ack", resumed, event="claim")
    state = group.call(GUEST, "detach", member=B)
    assert [d["state"] for d in state["deliveries"]] == ["stopped", "failed"]
    denied(409, group.act, GUEST, "ack", resumed, event="review")


def test_revision_fences_steer_stop_and_stale_results(group):
    old = group.assign()
    group.act(GUEST, "ack", old, event="claim")
    group.act(GUEST, "ack", old, event="started")
    new = group.act(HOST, "control", old, action="steer", text="change course")
    assert new["revision"] > old["revision"] and new["state"] == "steering"
    assert new["instruction"] == "change course"
    denied(409, group.act, GUEST, "ack", old, event="review")
    denied(409, group.act, HOST, "control", old, action="pause")
    assert group.act(GUEST, "ack", new, event="steered")["state"] == "running"
    rerun = group.act(HOST, "control", new, action="steer", text="try again")
    assert group.act(GUEST, "ack", rerun, event="requeue")["state"] == "queued"
    group.act(GUEST, "ack", rerun, event="claim")
    group.act(GUEST, "ack", rerun, event="review")
    denied(409, group.act, GUEST, "publish", old, text="stale", targets=[A])
    stopped = group.act(HOST, "control", rerun, action="stop")
    assert stopped["state"] == "stopped"
    denied(409, group.act, GUEST, "publish", rerun, text="stale", targets=[A])
    denied(409, group.act, GUEST, "control", stopped, action="resume")
    assert len(group.call(HOST)["deliveries"]) == 1


@pytest.mark.parametrize("engine", ["agy", "opencode", "kiro"])
def test_external_acp_requires_approval_on_each_direction(group, engine):
    target = "a_" + "3" * 24
    group.call(GUEST, "attach", member=target, name="Agent", engine=engine)
    d = group.assign(target=target)
    assert d["state"] == "approval" and not d["can_approve"]
    assert group.call(GUEST)["deliveries"][-1]["can_approve"]
    denied(403, group.act, HOST, "control", d, action="approve")
    denied(409, group.act, HOST, "control", d, action="pause")
    denied(409, group.act, GUEST, "ack", d, event="claim")
    approved = group.act(GUEST, "control", d, action="approve")
    group.act(GUEST, "ack", approved, event="claim")
    changed = group.act(HOST, "control", approved, action="steer", text="new request")
    assert changed["state"] == "approval"
    denied(409, group.act, GUEST, "ack", approved, event="review")
    denied(409, group.act, GUEST, "ack", changed, event="claim")
    assert group.act(GUEST, "control", changed, action="approve")["state"] == "queued"
    assert group.assign(node=GUEST, target=target)["state"] == "queued"


def test_agent_handoff_to_same_node_acp_still_requires_owner_approval(group):
    source, target = "a_" + "3" * 24, "a_" + "4" * 24
    group.call(HOST, "attach", member=source, name="Assistant", engine="codex", auto_publish=True)
    group.call(HOST, "attach", member=target, name="Reviewer", engine="agy")
    d = group.assign(node=GUEST, target=source)
    group.act(HOST, "ack", d, event="claim")
    group.act(HOST, "ack", d, event="review")
    group.act(HOST, "publish", d, text="check the plan", targets=[target])
    follow = group.call(HOST)["deliveries"][-1]
    assert follow["state"] == "approval" and follow["can_approve"]
    denied(409, group.act, HOST, "ack", follow, event="claim")
    assert group.act(HOST, "control", follow, action="approve")["state"] == "queued"


def test_expiry_bounds_and_late_callback(group, monkeypatch):
    monkeypatch.setattr(chatgroup, "MAX_PENDING", 1)
    d = group.assign()
    group.act(GUEST, "ack", d, event="claim")
    denied(409, group.assign)
    monkeypatch.setattr(chatgroup, "time", SimpleNamespace(time=lambda: d["expires"]))
    denied(409, group.act, GUEST, "ack", d, event="review")
    assert group.call(HOST)["deliveries"][-1]["state"] == "expired"
    assert group.assign()["state"] == "queued"


def test_space_is_public_to_members_and_does_not_dispatch(group):
    message = group.call(HOST, "send", text="meeting notes")["messages"][0]
    task = dict(kind="task", text="Review", target=A, message_id=message["id"], client_id="task-1")
    group.call(GUEST, "space", **task)
    group.store = ChatgroupStore(group.store.path)
    group.call(GUEST, "space", **task)
    for kind in ("pin", "decision", "note", "link"):
        group.call(HOST, "space", kind=kind, message_id=message["id"], text="https://example.invalid/")
    state = group.call(OBSERVER)
    assert not state["deliveries"] and len(state["space"]) == 5
    first = state["space"][0]
    assert first["target"] == A and first["author"] == "h_" + GUEST and not first["done"]
    for _ in range(2):
        assert group.call(HOST, "toggle", item=first["id"], client_id="toggle-1")["space"][0]["done"]
    denied(404, group.call, GUEST, "toggle", item=state["space"][1]["id"])
    denied(403, group.call, "unknown@example.com", "toggle", item=first["id"])


def test_presence_is_scoped_and_expires_without_detach(group, monkeypatch):
    monkeypatch.setattr(chatgroup, "time", SimpleNamespace(time=lambda: 100))
    group.call(HOST, "poll", members=[A, B])

    def agents():
        return {m["id"]: m["availability"] for m in group.call(OBSERVER)["members"] if m["kind"] == "agent"}

    assert agents() == {A: "online", B: "unknown"}
    monkeypatch.setattr(chatgroup, "time", SimpleNamespace(time=lambda: 131))
    assert agents()[A] == "away"
    d = group.assign(target=A)
    assert d["state"] == "queued"
    group.call(HOST, "poll", members=[A])
    assert agents()[A] == "online"
    assert len(group.call(HOST)["deliveries"]) == 1


def test_freeze_fences_every_attempt_but_keeps_human_discussion(group):
    acp = chatgroup.uid("a")
    group.call(GUEST, "attach", engine="agy", name="A", member=acp)
    approved = group.assign()
    mark_review(group, GUEST, approved)
    group.assign(target=acp)
    group.assign(target=A)
    denied(403, group.call, GUEST, "freeze", revision=0, frozen=True)
    state = group.call(HOST, "freeze", revision=0, frozen=True)
    assert state["frozen"] and state["freeze_revision"] == 1
    paused, approval, queued = state["deliveries"]
    assert [paused["state"], approval["state"], queued["state"]] == ["paused", "approval", "paused"]
    denied(409, group.act, GUEST, "publish", approved, text="late")
    denied(409, group.act, HOST, "control", paused, action="resume")
    denied(409, group.act, GUEST, "control", approval, action="approve")
    denied(409, group.assign)
    denied(409, start_review, group)
    group.act(HOST, "control", queued, action="stop")
    group.call(GUEST, "send", text="@A discuss", targets=["h_" + HOST])
    group.call(HOST, "space", text="pending decision", kind="note")
    denied(409, group.call, HOST, "freeze", revision=0, frozen=False)
    state = group.call(HOST, "freeze", revision=1, frozen=False)
    assert not state["frozen"] and state["deliveries"][0]["state"] == "paused"
    denied(409, group.act, GUEST, "control", approval, action="resume")
    assert group.act(GUEST, "control", approval, action="approve")["state"] == "queued"
    assert group.act(HOST, "control", paused, action="resume")["state"] == "queued"


def test_assistant_identity_and_single_seat(group):
    seat = chatgroup.uid("a")
    fields = dict(engine="inbox", member=seat, name="Local", role="assistant", skills=["汇总", "汇总"])
    denied(400, group.call, HOST, "attach", **fields, auto_publish=True)
    denied(400, group.call, HOST, "attach", **{**fields, "skills": ["x" * 19]})
    state = group.call(HOST, "attach", **fields)
    assert state["members"][-1]["skills"] == ["汇总"]
    denied(409, group.call, HOST, "attach", **{**fields, "member": chatgroup.uid("a")})
    denied(403, group.call, GUEST, "send", text="forged", as_assistant=seat)
    denied(403, group.call, HOST, "send", text="forged", as_assistant=A)
    denied(400, group.call, HOST, "send", text="loop", as_assistant=seat, targets=[B])
    result = group.call(HOST, "send", text="@Reviewer", as_assistant=seat)
    assert result["messages"][-1]["author"] == seat and not result["deliveries"]
    denied(400, group.call, HOST, "send", text="loop", as_assistant=seat,
           reply_to=result["messages"][-1]["id"])
    group.call(HOST, "detach", member=seat)
    denied(409, group.call, HOST, "send", text="revoked", as_assistant=seat)


def start_review(group):
    return group.call(HOST, "round", text="compare", targets=[A, B], synthesizer=A, ttl=60, client_id="once")


def mark_review(group, node, d):
    group.act(node, "ack", d, event="claim")
    group.act(node, "ack", d, event="review")


def test_round_racing_responses_only_synthesize_once(group):
    start_review(group)
    state = start_review(group)
    assert len(state["rounds"]) == 1
    a, b = state["deliveries"]
    mark_review(group, HOST, a)
    mark_review(group, GUEST, b)
    denied(400, group.act, HOST, "publish", a, text="bad handoff", targets=[B])

    def respond(pair):
        node, job = pair
        group.act(node, "publish", job, text="answer from " + node, client_id="retry")

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(respond, [(HOST, a), (GUEST, b)] * 2))
    state = group.call(OBSERVER)
    r = state["rounds"][0]
    assert len(state["deliveries"]) == 3 and len(state["messages"]) == 3
    assert r["state"] == "synthesizing" and not r["can_stop"] and not r["can_collect"]
    summary = state["deliveries"][-1]
    assert r["summary"]["delivery"] == summary["id"] and summary["phase"] == "summary"
    assert summary["expires"] == a["expires"] == r["deadline"]
    mark_review(group, HOST, summary)
    denied(400, group.act, HOST, "publish", summary, text="repeat", targets=[B])
    group.act(HOST, "publish", summary, text="report")
    r = group.call(OBSERVER)["rounds"][0]
    assert r["state"] == "done" and r["summary"]["message_id"]
    denied(409, group.call, HOST, "round_control", round_id=r["id"], action="collect")


def test_collect_fences_late_participant_and_stop_fences_summary(group):
    state = start_review(group)
    rid = state["rounds"][0]["id"]
    a, b = state["deliveries"]
    denied(409, group.call, HOST, "round_control", round_id=rid, action="collect")
    mark_review(group, HOST, a)
    mark_review(group, GUEST, b)
    group.act(HOST, "publish", a, text="first")
    denied(403, group.call, GUEST, "round_control", round_id=rid, action="collect")
    state = group.call(HOST, "round_control", round_id=rid, action="collect")
    assert state["rounds"][0]["responses"][1]["state"] == "stopped"
    denied(409, group.act, GUEST, "publish", b, text="too late")
    summary = state["deliveries"][-1]
    mark_review(group, HOST, summary)
    group.call(HOST, "round_control", round_id=rid, action="stop")
    denied(409, group.act, HOST, "publish", summary, text="late summary")
    assert group.call(HOST)["rounds"][0]["state"] == "stopped"


def test_round_deadline_cannot_be_extended_or_skip_failed_members(group, monkeypatch):
    state = start_review(group)
    a, b = state["deliveries"]
    group.act(GUEST, "control", b, action="stop")
    monkeypatch.setattr(chatgroup, "time", SimpleNamespace(time=lambda: a["expires"] - 1))
    a = group.act(HOST, "control", a, action="steer", text="change")
    mark_review(group, HOST, a)
    group.act(HOST, "publish", a, text="first")
    r = group.call(HOST)["rounds"][0]
    assert r["state"] == "blocked" and r["can_collect"] and not r["summary"]
    monkeypatch.setattr(chatgroup, "time", SimpleNamespace(time=lambda: r["deadline"]))
    denied(409, group.call, HOST, "round_control", round_id=r["id"], action="collect")
    assert group.call(HOST)["rounds"][0]["state"] == "expired"


def test_round_revoke_synthesizer_stops_all_and_invalid_rosters_are_atomic(group):
    for params in (dict(ttl=1), dict(targets=[]), dict(targets=["h_" + HOST]), dict(synthesizer="h_" + GUEST)):
        denied(400, group.call, HOST, "round", **dict(dict(text="t", targets=[A], synthesizer=B), **params))
    assert not group.call(HOST)["messages"]
    group.call(HOST, "round", text="gather", targets=[A], synthesizer=B)
    state = group.call(HOST, "access", allowed_nodes=[])
    assert state["rounds"][0]["state"] == "stopped"
    assert state["deliveries"][0]["state"] == "stopped"
