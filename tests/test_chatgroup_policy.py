"""One isolated SQLite ledger, simulated node identities and synthetic time only."""

from concurrent.futures import ThreadPoolExecutor
from itertools import count
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from zhongling import chatgroup
from zhongling.chatgroup import ChatgroupStore


HOST, GUEST, OTHER = "room-owner@example.com", "member@example.com", "observer@example.com"
A, B, C = ("a_" + c * 24 for c in "123")


class Room:
    def __init__(self, path):
        self.store = ChatgroupStore(path)
        self.tick = 10_000
        self.seq = count()
        self.token = self.store.execute(HOST, dict(op="create", title="Discussion",
                                                  allowed_nodes=[GUEST, OTHER]))["token"]

    def call(self, node=HOST, op="state", **data):
        data.setdefault("client_id", "k" + str(next(self.seq)))
        return self.store.execute(node, dict(op=op, room=self.token, **data))

    def add(self, agent=A, node=HOST, engine="codex", role="managed", **extra):
        return self.call(node, "attach", member=agent, name="Analyst", engine=engine,
                         role=role, skills=["Light"], **extra)["members"][-1]

    def enable(self, agent=A, node=HOST, **policy):
        return self.call(node, "policy", member=agent, revision=0,
                         policy={"listen": "follow", **policy})

    def post(self, text="Light scattering?", **extra):
        return self.call(OTHER, "send", text=text, **extra)

    def act(self, d, node=HOST, op="control", **body):
        return self.call(node, op, delivery=d["id"], revision=d["revision"], **body)

    def review(self, d, node=HOST):
        for event in ("claim", "started", "review"):
            self.act(d, node, "ack", event=event, patrol_version=1)

    def dispatch(self, item, **data):
        return self.call(GUEST, "dispatch", item=item["id"], revision=item["revision"], **data)


@pytest.fixture
def room(tmp_path, monkeypatch):
    room = Room(tmp_path / "ledger.sqlite")
    monkeypatch.setattr(chatgroup, "time", SimpleNamespace(time=lambda: room.tick))
    return room


def rejected(code, fn, *args, **kwargs):
    with pytest.raises(HTTPException) as caught:
        fn(*args, **kwargs)
    assert caught.value.status_code == code, caught.value.detail


def member(state, mid):
    return next(m for m in state["members"] if m["id"] == mid)


def test_opt_in_requires_seat_owner_version_and_idempotent_receipt(room):
    old = room.add(B, GUEST)
    assert old["policy"] == {} and old["policy_revision"] == 0
    assert room.call()["autonomy_version"] == room.call(GUEST, "poll")["autonomy_version"] == 1
    assert not room.post()["deliveries"]
    change = dict(member=B, revision=0, auto_publish=True, client_id="set",
                  policy=dict(listen="follow", topics=["光谱", "光谱"], hourly_limit=2))
    rejected(403, room.call, HOST, "policy", **change)
    rejected(400, room.call, GUEST, "policy", engine="agy", **change)
    rejected(409, room.call, GUEST, "policy", **{**change, "revision": False})
    room.call(GUEST, "policy", **change)
    room.store = ChatgroupStore(room.store.path)
    m = member(room.call(GUEST, "policy", **change), B)
    assert m["policy_revision"] == 1 and m["auto_publish"]
    assert m["policy"]["topics"] == ["光谱"] and m["policy"]["hourly_limit"] == 2
    assert not room.post()["deliveries"]
    rejected(409, room.call, GUEST, "policy", **{**change, "client_id": "stale"})
    room.call(HOST, "freeze", frozen=True, revision=0)
    rejected(409, room.call, GUEST, "policy", member=B, revision=1, policy={})
    assert not room.post("光谱")["deliveries"]


def schedule(room, **changes):
    room.add(role="assistant")
    return room.enable(listen="coordinate", patrol_minutes=1, **changes)


def heartbeat(room, revision=1):
    return room.call(HOST, "poll", members=[A], patrol_member=A, patrol_revision=revision)


def patrol_now(room, **extra):
    return room.call(HOST, "patrol", member=A, revision=1, **extra)


def card(room, name="Check timing", node=HOST, **extra):
    return room.call(node, "space", kind="task", text=name, **extra)["space"][-1]


def receiver(room, **options):
    room.add(B, GUEST)
    room.enable(B, GUEST, listen="direct", accept_dispatch=True, **options)
    room.call(GUEST, "poll", members=[B])


@pytest.mark.parametrize("policy", [
    {"patrol_minutes": True}, {"patrol_minutes": -1}, {"patrol_minutes": 1441},
    {"patrol_minutes": 2, "listen": "direct"}, {"auto_dispatch": True},
    {"auto_dispatch": 1, "patrol_minutes": 2}, {"accept_dispatch": True},
])
def test_invalid_patrol_never_arms_scheduler(room, policy):
    room.add(role="assistant")
    rejected(400, room.call, HOST, "policy", member=A, revision=0,
             policy={"listen": "coordinate", **policy})
    rejected(409, room.call, HOST, "patrol", member=A, revision=0)


def test_silent_patrol_requires_live_owner_revision_and_coalesces_missing_ticks(room):
    initial = schedule(room)
    first = member(initial, A)["activity"]["patrol"]
    assert first["next_at"] == room.tick + 60 and not first["last_at"]
    room.tick += 599
    room.call(GUEST, "poll", members=[A], patrol_member=A, patrol_revision=1)
    room.call(HOST, "poll", members=[A])
    heartbeat(room, 0)
    assert member(room.call(), A)["activity"]["patrol"] == first
    rejected(403, room.call, GUEST, "patrol", member=A, revision=1)
    rejected(409, room.call, HOST, "patrol", member=A, revision=2)
    heartbeat(room)
    room.store = ChatgroupStore(room.store.path)
    last = member(room.call(), A)["activity"]
    assert not room.call()["deliveries"] and not room.call()["messages"]
    assert last["turns_last_hour"] == 0 and last["patrol"]["last_at"] == room.tick
    assert last["patrol"]["next_at"] == room.tick + 60
    assert "未调用模型" in last["patrol"]["detail"]
    assert not room.post("How do we measure light?")["deliveries"]
    room.tick += 59
    assert not heartbeat(room)["deliveries"]
    room.tick += 1
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: heartbeat(room), range(6)))
    d, = room.call()["deliveries"]
    assert d["patrol"] and d["target"] == A and d["state"] == "approval" and d["max_turns"] == 1
    assert member(room.call(), A)["activity"]["turns_last_hour"] == 1
    room.act(d, action="stop")
    room.tick += 120
    heartbeat(room)
    assert len(room.call()["deliveries"]) == 1


def test_patrol_skips_quoted_material_and_preserves_explicit_direction(room):
    schedule(room, topics=["Light"])
    for text in ("Other topic", "~~~\nLight\n~~~", "> Light", "@Light", "引用 Light"):
        room.post(text)
        room.tick += 60
        heartbeat(room)
    assert not room.call()["deliveries"]
    assigned, = room.post(text="Light", targets=[A])["deliveries"]
    assert not assigned.get("patrol") and assigned["state"] == "approval"
    room.act(assigned, action="stop")
    room.tick += 60
    heartbeat(room)
    assert len(room.call()["deliveries"]) == 1


def test_task_patrol_batches_changes_and_discards_outdated_results(room):
    schedule(room, trust_remote=True)
    one = card(room)
    two = card(room, name="Review", node=GUEST)
    assert not room.call()["deliveries"]
    state = patrol_now(room, client_id="once")
    d, = state["deliveries"]
    assert d["patrol_tasks"] == {one["id"]: one["revision"], two["id"]: two["revision"]}
    assert d["state"] == "queued" and not d.get("task_id")
    room.review(d)
    room.call(HOST, "task", item=one["id"], revision=one["revision"], status="done")
    rejected(409, room.act, d, HOST, "publish", text="too late")
    assert room.call()["deliveries"][0]["state"] == "stopped"
    room.tick += 65
    heartbeat(room)
    assert len(room.call()["deliveries"]) == 1
    room.call(GUEST, "task", item=two["id"], revision=two["revision"], status="blocked")
    assert len(patrol_now(room, client_id="once")["deliveries"]) == 1
    fresh = patrol_now(room)["deliveries"][-1]
    assert fresh["patrol_tasks"] == {two["id"]: two["revision"] + 1}


def test_dispatch_is_atomic_attributed_and_human_acceptance_still_required(room):
    schedule(room, auto_dispatch=True, cost_cents=4, budget_cents=4)
    receiver(room, allow_development=True)
    card(room, name="later", target=B, priority="low")
    task = card(room, name="first", target=B, priority="high")
    room.tick += 60
    room.call(GUEST, "poll", members=[B])
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: heartbeat(room), range(5)))
    state = room.call()
    job, = state["deliveries"]
    assert job["task_id"] == task["id"] and job["dispatched_by"] == job["sender"] == job["director"] == A
    assert state["messages"][-1]["author"] == A and job["target"] == B
    assert not job.get("development") and state["space"][-1]["history"][-1]["by"] == A
    assert member(state, A)["activity"]["spent_cents"] == 4
    assert state["space"][-1]["status"] == "doing"
    rejected(409, room.act, job, GUEST, "ack", event="claim")
    room.review(job, GUEST)
    rejected(400, room.act, job, GUEST, "publish", text="answer", targets=[A])
    answer = room.act(job, GUEST, "publish", text="answer")
    assert answer["space"][-1]["status"] == "review" and not answer["space"][-1]["done"]
    room.tick += 70
    room.call(GUEST, "poll", members=[B])
    heartbeat(room)
    assert len(room.call()["deliveries"]) == 1
    assert "余额不足" in member(room.call(), A)["activity"]["patrol"]["detail"]


@pytest.mark.parametrize("case", ["no-grant", "offline", "edited", "external", "busy", "other-project",
                                  "blocked", "suggest-only", "reviewed", "stopped"])
def test_patrol_cannot_convert_unqualified_work_to_dispatch(room, case):
    schedule(room, auto_dispatch=case != "suggest-only")
    if case == "no-grant":
        room.add(B, GUEST)
        room.call(GUEST, "poll", members=[B])
    else:
        receiver(room)
    project = ""
    if case == "other-project":
        project = room.call(GUEST, "project", name="Other")["projects"][-1]["id"]
    task = card(room, node=GUEST if case == "external" else HOST, target=B, project_id=project)
    if case == "offline":
        room.tick += 31
    if case == "busy":
        room.post(targets=[B])
    if case in ("edited", "blocked", "reviewed"):
        changes = {"text": "New content"} if case == "edited" else {
            "status": "review" if case == "reviewed" else "blocked"}
        room.call(GUEST if case == "edited" else HOST, "task", item=task["id"],
                  revision=task["revision"], **changes)
    if case == "stopped":
        job = room.dispatch(task)["deliveries"][-1]
        room.act(job, action="stop")
    final = patrol_now(room)
    assert not any(d.get("dispatched_by") for d in final["deliveries"])
    if case != "stopped":
        assert final["deliveries"][-1]["patrol"]


@pytest.mark.parametrize("change", ["sender", "recipient", "freeze", "retire"])
def test_revocation_cancels_inflight_coordinator_dispatch(room, change):
    schedule(room, auto_dispatch=True)
    receiver(room)
    card(room, target=B)
    d = patrol_now(room)["deliveries"][0]
    room.review(d, GUEST)
    if change == "retire":
        room.call(HOST, "detach", member=A)
    elif change == "freeze":
        room.call(HOST, "freeze", revision=0, frozen=True)
    else:
        room.call(HOST if change == "sender" else GUEST, "policy",
                  member=A if change == "sender" else B, revision=1, policy={})
    rejected(409, room.act, d, GUEST, "publish", text="stale")
    assert room.call()["deliveries"][0]["state"] == "stopped"
    assert room.call()["space"][0]["status"] == "blocked"


@pytest.mark.parametrize("policy", [
    {"listen": "coordinate"}, {"trust_remote": True}, {"cost_cents": 1},
    {"budget_cents": 1000}, {"ttl": 59}, {"ttl": 1801}, {"cooldown": 9},
    {"hourly_limit": 61}, {"max_turns": 7}, {"max_turns": True},
    {"topics": ["a"] * 7}, {"topics": "Light"}, {"allow_development": 1}, {"unknown": 0},
])
def test_policy_input_validation_is_atomic(room, policy):
    room.add()
    rejected(400, room.call, HOST, "policy", member=A, revision=0, policy=policy)
    assert member(room.call(), A)["policy_revision"] == 0


def test_legacy_inbox_upgrade_fences_existing_jobs_and_retains_unpublished_review(room):
    room.add(B, GUEST, "inbox", "assistant")
    one = room.post(targets=[B])["deliveries"][0]
    assert one["state"] == "inbox"
    room.act(one, GUEST, "ack", event="review")
    old = room.post(targets=[B])["deliveries"][-1]
    change = dict(member=B, revision=0, policy=dict(trust_remote=True), auto_publish=True)
    rejected(400, room.call, GUEST, "policy", **change)
    state = room.call(GUEST, "policy", engine="codex", **change)
    assert member(state, B)["engine"] == "codex"
    first, second = state["deliveries"]
    assert first["state"] == "review" and first["revision"] == one["revision"]
    assert second["state"] == "approval" and second["revision"] > old["revision"]
    rejected(409, room.act, old, GUEST, "ack", event="review")
    switch_back = dict(member=B, revision=1, policy={}, engine="inbox", auto_publish=False)
    rejected(409, room.call, GUEST, "policy", **switch_back)
    room.act(first, GUEST, "publish", text="manually reviewed")
    room.act(second, GUEST, action="stop")
    follow = room.post(targets=[B])["deliveries"][-1]
    assert follow["state"] == "queued"
    room.act(follow, GUEST, action="stop")
    member_after = member(room.call(GUEST, "policy", **switch_back), B)
    assert member_after["engine"] == "inbox" and not member_after["auto_publish"]


def test_assistant_autonomy_requires_explicit_new_protocol_and_correct_engine(room):
    params = dict(role="assistant", auto_publish=True, policy=dict(trust_remote=True))
    rejected(409, room.add, **params)
    rejected(409, room.add, autonomy_version=True, **params)
    rejected(400, room.add, autonomy_version=1, engine="inbox", **params)
    rejected(400, room.add, autonomy_version=1, role="assistant", policy={"allow_development": True})
    rejected(400, room.add, autonomy_version=1, engine="agy", policy={"listen": "follow"})
    seat = room.add(autonomy_version=1, **params)
    assert seat["policy_revision"] == 0 and seat["auto_publish"]
    assert room.add(autonomy_version=1, **params) == seat
    d = room.post(targets=[A])["deliveries"][0]
    assert d["state"] == "queued"
    room.act(d, HOST, "ack", event="claim")
    state = room.call(HOST, "policy", member=A, revision=0, policy={}, auto_publish=False)
    assert state["deliveries"][0]["state"] == "approval"
    rejected(409, room.act, d, HOST, "ack", event="review")


def test_inbox_upgrades_cannot_be_activated_by_external_resume_or_steer(room):
    room.add(B, GUEST, engine="inbox", role="assistant")
    d = room.post(targets=[B])["deliveries"][0]
    paused = room.act(d, OTHER, action="pause")["deliveries"][0]
    changed = room.call(GUEST, "policy", member=B, revision=0, engine="codex",
                        policy={"trust_remote": True})["deliveries"][0]
    assert changed["state"] == "approval"
    rejected(409, room.act, paused, OTHER, action="resume")
    steered = room.act(changed, OTHER, action="steer", text="Clarify")["deliveries"][0]
    assert steered["state"] == "approval" and not room.call(GUEST, "poll")["deliveries"]
    assert room.act(steered, GUEST, action="approve")["deliveries"][0]["state"] == "queued"


def test_human_prose_only_never_reinterprets_mentions_quotes_or_normal_agent_output(room):
    room.add()
    room.add(B, GUEST, role="assistant")
    room.enable()
    for text in ("off topic", "slightly", "＞ Light", "> Light", "~~~\nLight\n~~~", "“Light”", "@Light",
                 "引用：Light", "Light \x60code\x60", "转发：Light"):
        assert not room.post(text)["deliveries"]
    msg = room.call(GUEST, "send", as_assistant=B, text="Light")["messages"][-1]
    assert not room.post(quote=msg["id"])["deliveries"]
    human = room.post("No question")["messages"][-1]["id"]
    assert not room.post(reply_to=human)["deliveries"]
    d, = room.post("Light", targets=[B])["deliveries"]
    approved = room.act(d, GUEST, action="approve")["deliveries"][0]
    room.review(approved, GUEST)
    state = room.act(approved, GUEST, "publish", text="Light")
    assert len(state["deliveries"]) == 1 and not d.get("proactive")


def test_atomic_follow_round_robin_and_first_speaker_limits(room):
    room.add()
    room.add(B, GUEST)
    room.enable(max_turns=2, ttl=100, cost_cents=10, budget_cents=30)
    room.enable(B, GUEST, max_turns=4, ttl=120)
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda _: room.post("LIGHT", client_id="same"), range(6)))
    state = room.call()
    first, = state["deliveries"]
    assert first["proactive"] and first["target"] == A and first["turn"] == 1 and first["hop"] == 1
    assert first["root_message_id"] == state["messages"][0]["id"] and first["expires"] == room.tick + 100
    assert member(state, A)["activity"]["spent_cents"] == 10
    room.review(first)
    rejected(400, room.act, first, HOST, "publish", text="a", targets=[B])
    room.tick += 65
    response = dict(text="First reply", client_id="answer")
    room.act(first, HOST, "publish", **response)
    room.store = ChatgroupStore(room.store.path)
    result = room.act(first, HOST, "publish", **response)
    assert len(result["deliveries"]) == 2
    second = result["deliveries"][-1]
    assert second["target"] == B and second["turn"] == second["max_turns"] == 2
    assert second["expires"] == first["expires"]
    assert room.call(OTHER)["deliveries"][-1]["can_control"]
    for i in range(10):
        room.post(f"unrelated {i}")
    poll = room.call(GUEST, "poll")
    assert any(m["id"] == first["message_id"] for m in poll["messages"])
    room.review(second, GUEST)
    final = room.act(second, GUEST, "publish", text="Second reply")
    assert len(final["deliveries"]) == 2 and all(d["state"] == "done" for d in final["deliveries"])


def test_steering_closes_old_topic_instead_of_recruiting_next_specialist(room):
    room.add()
    room.add(B, GUEST)
    room.enable()
    room.enable(B, GUEST)
    first, = room.post()["deliveries"]
    changed = room.act(first, action="steer", text="Only discuss UI now")["deliveries"][0]
    assert changed["turn"] == changed["max_turns"] == 1
    room.review(changed)
    result = room.act(changed, HOST, "publish", text="Updated direction")
    assert len(result["deliveries"]) == 1 and result["deliveries"][0]["state"] == "done"


def test_copying_question_and_freeze_stop_automatic_follow_up(room):
    room.add()
    room.add(B, GUEST)
    room.enable()
    room.enable(B, GUEST)
    first = room.post("Light?")["deliveries"][0]
    room.review(first)
    state = room.act(first, HOST, "publish", text="light?")
    assert "重复" in state["messages"][-1]["follow_reason"]
    assert len(state["deliveries"]) == 1
    live = room.post()["deliveries"][-1]
    assert live["target"] == B
    room.review(live, GUEST)
    frozen = room.call(HOST, "freeze", frozen=True, revision=0)
    assert frozen["deliveries"][-1]["state"] == "stopped"
    room.call(HOST, "freeze", frozen=False, revision=1)
    rejected(409, room.act, live, GUEST, "publish", text="stale")


def test_third_turn_obeys_tightest_chain_deadline_and_quota(room):
    room.add()
    room.add(B, GUEST)
    room.enable(max_turns=5, cooldown=10, ttl=600)
    room.enable(B, GUEST, max_turns=3, cooldown=10, ttl=100)
    started = room.tick
    d = room.post("讨论Light 采样")["deliveries"][0]
    for i, node in enumerate([HOST, GUEST, HOST], 1):
        assert d["turn"] == i and d["target"] == (A if node == HOST else B)
        if i > 1:
            assert d["max_turns"] == 3 and d["expires"] == started + 100
        room.review(d, node)
        room.tick += 12
        state = room.act(d, node, "publish", text=f"Review {i}")
        d = state["deliveries"][-1]
    assert len(state["deliveries"]) == 3 and d["state"] == "done"


def test_freeze_stops_previously_paused_threads_and_acl_revokes_root_speaker(room):
    room.add()
    room.add(B, GUEST)
    room.enable()
    room.enable(B, GUEST)
    first = room.post()["deliveries"][0]
    room.act(first, action="pause")
    room.call(HOST, "freeze", frozen=True, revision=0)
    after = room.call(HOST, "freeze", frozen=False, revision=1)["deliveries"][0]
    assert after["state"] == "stopped"
    room.tick += 60
    d = room.post()["deliveries"][-1]
    assert d["target"] == B  # fewer reserved turns than A
    room.review(d, GUEST)
    following = room.act(d, GUEST, "publish", text="First review")["deliveries"][-1]
    assert following["turn"] == 2 and following["target"] == A
    state = room.call(HOST, "access", allowed_nodes=[GUEST])
    assert state["deliveries"][-1]["state"] == "stopped"
    rejected(409, room.act, following, HOST, "ack", event="claim")


def test_offline_and_full_queue_skip_automatic_turns_but_preserve_human_chat(room, monkeypatch):
    room.add()
    room.enable()
    room.call(HOST, "poll", members=[A])
    room.tick += 31
    skipped = room.post()
    assert not skipped["deliveries"] and "心跳" in skipped["messages"][-1]["follow_reason"]
    room.call(HOST, "poll", members=[A])
    monkeypatch.setattr(chatgroup, "MAX_PENDING", 0)
    full = room.post()
    assert not full["deliveries"] and "已满" in full["messages"][-1]["follow_reason"]
    assert member(full, A)["activity"]["turns_last_hour"] == 0


@pytest.mark.parametrize("limit,reason", [
    (dict(cost_cents=30, budget_cents=45), "费用"), (dict(hourly_limit=1), "次数"),
])
def test_budget_reserved_even_on_cancel_and_restored_after_one_hour(room, limit, reason):
    room.add()
    room.enable(**limit)
    first = room.post()["deliveries"][0]
    room.act(first, action="stop")
    room.tick += 3599
    limited = room.post()
    assert len(limited["deliveries"]) == 1
    assert reason in limited["messages"][-1]["follow_reason"]
    assert member(limited, A)["activity"]["turns_last_hour"] == 1
    room.tick += 1
    ready = room.post()
    assert len(ready["deliveries"]) == 2
    assert member(ready, A)["activity"]["turns_last_hour"] == 1


def test_pending_cooldown_absolute_deadline_and_policy_revocation(room):
    room.add()
    room.enable(cooldown=10, ttl=60)
    d = room.post()["deliveries"][0]
    assert "冷却" in room.post()["messages"][-1]["follow_reason"]
    room.tick += 10
    assert "未完成" in room.post()["messages"][-1]["follow_reason"]
    d = room.act(d, action="steer", text="clarification")["deliveries"][0]
    assert d["expires"] == room.tick + 50
    room.tick += 50
    state = room.post()
    assert state["deliveries"][0]["state"] == "expired"
    current = state["deliveries"][-1]
    room.review(current)
    disabled = room.call(HOST, "policy", member=A, revision=1, policy={})
    assert disabled["deliveries"][-1]["state"] == "stopped"
    rejected(409, room.act, current, HOST, "publish", text="late")
    assert len(room.post()["deliveries"]) == 2


def test_coordinator_tracks_human_board_changes_without_dispatching_card(room):
    room.add(role="assistant")
    room.add(B, GUEST)
    room.enable(listen="coordinate", trust_remote=True)
    p = room.call(GUEST, "project", name="Public", goal="Write report")["projects"][0]
    state = room.call(GUEST, "space", kind="task", text="Draft paper", project_id=p["id"],
                      target=B, note="Extra note", due="2028-01-01", priority="high")
    d, = state["deliveries"]
    assert d["target"] == A and d["coordinator"] and d["max_turns"] == 1
    assert d["state"] == "queued" and not d.get("task_id")
    task, = state["space"]
    assert not task["execution"] and task["status"] == "todo"
    active, = room.call(HOST, "poll")["deliveries"]
    assert active["projects"] == [dict(id=p["id"], name="Public", goal="Write report")]
    assert active["tasks"] == [dict(id=task["id"], text="Draft paper", target=B, priority="high",
                                   due="2028-01-01", status="todo", project_id=p["id"])]
    assert "tasks" not in room.call()["deliveries"][0]
    room.review(d)
    room.act(d, HOST, "publish", text="Recommendation")
    room.tick += 60
    blocked = room.call(GUEST, "task", item=task["id"], revision=task["revision"], status="blocked")
    assert blocked["messages"][-1]["control"] == "coordinate"
    assert len(blocked["deliveries"]) == 2
    assert blocked["space"][0]["status"] == "blocked" and not blocked["space"][0]["execution"]


def test_development_requires_task_and_explicit_confirmation_for_each_version(room):
    room.add(B, GUEST)
    item = room.call(GUEST, "space", kind="task", text="Test", target=B)["space"][0]
    rejected(403, room.dispatch, item, development=True)
    room.enable(B, GUEST, listen="direct", allow_development=True)
    ordinary = room.post(targets=[B], development=True)["deliveries"][-1]
    assert not ordinary.get("development")
    room.act(ordinary, GUEST, action="stop")
    d = room.dispatch(item, development=True)["deliveries"][-1]
    assert d["development"] and d["state"] == "approval"
    rejected(403, room.act, d, HOST, action="approve", development=True)
    rejected(409, room.act, d, GUEST, action="approve")
    rejected(409, room.act, d, GUEST, action="approve", development=1)

    def approve(d):
        d = room.act(d, GUEST, action="approve", development=True)["deliveries"][-1]
        assert d["state"] == "queued"
        rejected(409, room.act, d, GUEST, "ack", event="claim")
        room.act(d, GUEST, "ack", event="claim", development=True)
        return d

    running = approve(d)
    changed = room.act(running, HOST, action="steer", text="Change")["deliveries"][-1]
    assert changed["state"] == "approval"
    rejected(409, room.act, running, GUEST, "ack", event="review")
    paused = room.act(approve(changed), HOST, action="pause")["deliveries"][-1]
    resumed = room.act(paused, HOST, action="resume")["deliveries"][-1]
    assert resumed["state"] == "approval"
    approve(resumed)
    d = room.call(HOST, "freeze", frozen=True, revision=0)["deliveries"][-1]
    room.call(HOST, "freeze", frozen=False, revision=1)
    d = room.act(d, GUEST, action="resume")["deliveries"][-1]
    assert d["state"] == "approval"
    old = approve(d)
    changed = room.call(GUEST, "policy", member=B, revision=1,
                        policy={"allow_development": True, "ttl": 90})["deliveries"][-1]
    assert changed["state"] == "approval"
    rejected(409, room.act, old, GUEST, "ack", event="review")
    current = approve(changed)
    room.act(current, GUEST, "ack", event="review")
    withdrawn = room.call(GUEST, "policy", member=B, revision=2, policy={})
    assert withdrawn["deliveries"][-1]["state"] == "stopped" and withdrawn["space"][0]["status"] == "blocked"
    rejected(409, room.act, current, GUEST, "publish", text="late")
