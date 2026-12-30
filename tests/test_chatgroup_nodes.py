"""Two real BFF handlers and the relay over in-process HTTP. No live ports or LLMs."""
import asyncio
import json
from contextlib import AsyncExitStack
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from zhongling import relay, ui_server
from zhongling.chatgroup_node import ChatgroupNode, publication
from zhongling.collab import CollabManager


class TestEngine:
    __test__ = False

    def __init__(self, wid, engine="codex"):
        self.wid, self.engine = wid, engine
        self.calls = []
        self.busy = self.lose_start = self.unsupported = False
        self.turns = {}
        self.app = FastAPI()
        self.health = {"chatgroup_turns": 1}
        self.cwd = "PRIVATE PATH"
        self.app.get("/daemon/health")(lambda: self.health)
        self.app.get("/api/snapshot")(self.snapshot)
        self.app.post("/internal/chatgroup-turn")(self.turn)
        self.app.post("/internal/chatgroup-development")(self.turn)
        self.app.post("/internal/chatgroup-vision")(self.turn)

    def snapshot(self):
        return {"items": [
            dict(work_id=self.wid, source_type=self.engine, title="PRIVATE TITLE",
                 last_agent_preview="PRIVATE HISTORY", cwd=self.cwd, mode="auto"),
            dict(work_id="manual-card", source_type="manual"),
        ]}

    def turn(self, cmd: dict):
        self.calls.append(cmd)
        assert cmd["work_id"] == self.wid
        assert cmd["expected_engine"] == self.engine
        op, key = cmd["op"], cmd["turn_key"]
        if op == "start":
            if self.busy:
                return {"state": "busy"}
            assert key not in self.turns
            self.turns[key] = dict(state="running", revision=cmd["revision"])
            if self.lose_start:
                self.lose_start = False
                raise httpx.ReadTimeout("lost response after engine accepted")
        if key not in self.turns:
            return {"state": "unknown"}
        if op == "steer":
            if self.unsupported or self.turns[key]["state"] != "running":
                return {"state": "unsupported"}
            self.turns[key]["revision"] = cmd["revision"]
            return {"state": "steered"}
        if op == "cancel":
            self.turns[key]["state"] = "cancelled"
        return self.turns[key]

    def finish(self, text):
        self.turns[next(reversed(self.turns))].update(state="done", text=text)


class Node:
    def __init__(self, node, root, engine, stack, relay_app, *, local=False):
        self.name = node
        self.engine = engine
        self.root = root / node
        self.collab = CollabManager(state_file=self.root / "solo.json", relay_cfg_path=self.root / "none")
        self.config = dict(node_id=node, secret=node + "-tunnel", enabled=not local,
                           relay_url="https://relay.invalid")
        self.app = FastAPI()
        self.app.post("/api/chatgroup")(ui_server.ui_chatgroup)
        self.wire = []

        async def observe(request):
            if request.url.host == "relay.invalid":
                self.wire.append(request.content.decode())

        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=engine.app), trust_env=False,
            mounts={"https://relay.invalid": httpx.ASGITransport(app=relay_app)},
            event_hooks={"request": [observe]},
        )
        self.browser = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://node.invalid")
        stack.push_async_callback(self.client.aclose)
        stack.push_async_callback(self.browser.aclose)
        self.restart()
        self.token = ""

    def restart(self):
        self.worker = ChatgroupNode(self.config, self.root, self.client, "http://engine.invalid", self.collab)
        self.app.state.chatgroup = self.worker

    async def call(self, op="state", status=200, **kwargs):
        r = await self.browser.post("/api/chatgroup", json={"op": op, "room": self.token, **kwargs})
        assert r.status_code == status, r.text
        if status == 200:
            assert "no-store" in r.headers["cache-control"]
        return r.json()

    async def attach(self, auto=False):
        state = await self.call("attach", name="Review", work_id=self.engine.wid, auto_publish=auto)
        self.mid = next(m["id"] for m in state["members"] if m.get("work_id") == self.engine.wid)
        return state

    async def control(self, d, action, **kwargs):
        state = await self.call("control", delivery=d["id"], revision=d["revision"], action=action, **kwargs)
        return next(it for it in state["deliveries"] if it["id"] == d["id"])


@pytest.fixture
def group_relay(tmp_path, monkeypatch):
    cfg = tmp_path / "relay_server.json"
    cfg.write_text(json.dumps({
        "cookie_secret": "temporary-group-integration-cookie",
        "nodes": [dict(node_id=n, access_password=n + "-password", tunnel_secret=n + "-tunnel")
                  for n in ("alpha", "beta", "outside")],
    }), encoding="utf8")
    monkeypatch.setenv("ZHONGLING_RELAY_SERVER_CONFIG", str(cfg))
    monkeypatch.delenv("ZHONGLING_NODES", raising=False)
    monkeypatch.delenv("ZHONGLING_NODE_ID", raising=False)
    monkeypatch.setattr(relay, "relay_state", relay._RelayState())
    return relay.app


async def pair(path: Path, relay_app, stack, engine="codex"):
    a = Node("alpha", path, TestEngine("private-wid-A"), stack, relay_app)
    b = Node("beta", path, TestEngine("private-wid-B", engine), stack, relay_app)
    room = await a.call("create", title="Study", allowed_nodes=["beta@relay.invalid"])
    a.token = b.token = room["token"]
    assert (await b.call("list"))["rooms"][0]["share_url"] == room["share_url"]
    await b.call(room="https://other.invalid/room/" + a.token, status=400)
    await b.call(room=room["share_url"])
    return a, b


def test_two_nodes_private_review_and_handoff(tmp_path, group_relay):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack)
            await a.attach()
            await b.attach()
            await a.call("attach", name="bad", work_id=b.engine.wid, status=400)
            await b.call("attach", name="bad", work_id="manual-card", status=400)
            await a.call("detach", member=b.mid, status=403)
            await b.call("ack", status=400)
            await a.call("space", kind="decision", client_id="s", text="public goal")
            gossip = await b.call("send", client_id="g", text="@Review\n> @Review\n~~~\n@Review\n~~~")
            assert not gossip["deliveries"]
            await a.worker.tick()
            assert not a.engine.calls
            send = dict(client_id="s1", text="check constraints", targets=[a.mid],
                        quote=gossip["messages"][0]["id"], work_id="PRIVATE INVALID",
                        author=b.mid, history="PRIVATE HISTORY")
            first = await b.call("send", **send)
            assert first["messages"][-1]["author"] == "h_beta@relay.invalid"
            assert len((await b.call("send", **send))["deliveries"]) == 1
            a.engine.busy = True
            await a.worker.tick()
            assert (await a.call())["deliveries"][0]["state"] == "queued"
            a.engine.busy = False
            a.engine.lose_start = True
            await a.worker.tick()
            assert len(a.engine.turns) == 1
            a.restart()
            await a.worker.tick()
            assert a.engine.calls[-1]["op"] == "status" and not b.engine.calls
            prompt = a.engine.calls[1]["prompt"]
            assert "public goal" in prompt and "constraints" in prompt and "PRIVATE" not in prompt
            d = (await b.call())["deliveries"][0]
            update = await b.control(d, "steer", text="only check units")
            assert update["state"] == "steering"
            await a.worker.tick()
            assert a.engine.calls[-1]["op"] == "steer"
            assert "only check units" in a.engine.calls[-1]["prompt"]
            assert "已确认" in (await b.call())["deliveries"][0]["detail"]
            a.engine.finish("PRIVATE draft and tool trace")
            await a.worker.tick()
            a.restart()
            r = (await a.call())["deliveries"][0]
            assert r["state"] == "review" and "PRIVATE" in r["draft"]
            assert "PRIVATE" not in str(await b.call())
            await a.call("publish", delivery=d["id"], revision=d["revision"], client_id="old",
                         text="stale", targets=[b.mid], status=409)
            publish = dict(delivery=d["id"], revision=r["revision"], client_id="new",
                           text="verified. please review", targets=[b.mid])
            await a.call("publish", **publish)
            result = await a.call("publish", **publish)
            assert len(result["deliveries"]) == 2 and result["messages"][-1]["author"] == a.mid
            assert result["messages"][-1]["reply_to"] == d["message_id"]
            await b.worker.tick()
            follow = result["deliveries"][-1]
            assert follow["target"] == b.mid and follow["hop"] == 1
            assert '"sender_kind": "agent"' in b.engine.calls[0]["prompt"]
            b.engine.finish("ok")
            await b.worker.tick()
            await b.call("publish", delivery=follow["id"], revision=1, client_id="bad",
                         text="loop", targets=[a.mid], status=400)
            await b.call("publish", delivery=follow["id"], revision=1, client_id="final", text="@Review ok")
            await asyncio.gather(a.worker.tick(), b.worker.tick())
            final = await a.call()
            assert final["messages"][-1]["author"] == b.mid and len(final["deliveries"]) == 2
            assert all(d["state"] == "done" for d in final["deliveries"])
            assert len(a.engine.turns) == len(b.engine.turns) == 1
            for payload in a.wire + b.wire:
                assert all(word not in payload for word in ("PRIVATE", "private-wid", "turn_key", "draft"))
            return a.token

    tok = asyncio.run(scenario())
    with TestClient(group_relay, base_url="https://relay.invalid", follow_redirects=False) as client:
        path = f"/room/{tok}"
        assert client.get(path).headers["location"] == "/login?next=room/" + tok
        for who in ("outside", "beta"):
            assert client.post("/api/auth/login", json={"node_id": who, "password": who + "-password"}).is_success
            r = client.get(path, headers={"X-Forwarded-Prefix": "/zl"})
            if who == "outside":
                assert r.status_code == 403
            else:
                assert r.headers["location"] == "/zl/?chatgroup=" + tok
        # A login cookie cannot impersonate the node BFF or retrieve private drafts.
        assert client.post("/relay/chatgroup", json={"op": "state", "room": tok}).status_code == 401
        assert client.get(f"/api/room/{tok}/state").status_code == 410


def test_steer_pause_and_revoke_fence_late_turns(tmp_path, group_relay):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack)
            await b.attach(auto=True)
            d = (await a.call("send", text="do", targets=[b.mid], client_id="a"))["deliveries"][0]
            await b.worker.tick()
            old = next(iter(b.engine.turns))
            b.engine.unsupported = True
            changed = await a.control(d, "steer", text="start over")
            await b.worker.tick()
            assert [c["op"] for c in b.engine.calls] == ["start", "steer", "cancel"]
            assert (await a.call())["deliveries"][0]["state"] == "queued"
            await b.worker.tick()
            b.engine.turns[old].update(state="done", text="stale")
            assert "start over" in b.engine.calls[-1]["prompt"]
            paused = await a.control(changed, "pause")
            await b.worker.tick()
            assert b.engine.calls[-1]["op"] == "cancel"
            await a.control(paused, "resume")
            await b.worker.tick()
            assert len(b.engine.turns) == 3
            await a.call("access", allowed_nodes=[])
            await b.worker.tick()
            assert not b.worker.bindings and b.engine.calls[-1]["op"] == "cancel"
            await b.call(status=403)
            end = await a.call()
            assert end["deliveries"][0]["state"] == "stopped" and "stale" not in str(end)
    asyncio.run(scenario())


def test_structured_auto_publish_and_approval(tmp_path, group_relay):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack, "agy")
            await a.attach(auto=True)
            await b.attach()
            await a.call("send", targets=[a.mid], client_id="go", text="ask B")
            await a.worker.tick()
            run = next(iter(a.worker.bindings[a.mid]["runs"].values()))
            assert run["marker"] in a.engine.calls[0]["prompt"]
            a.engine.finish(json.dumps({"publish": run["marker"], "text": "verify please", "handoff": b.mid}))
            await a.worker.tick()
            assert not any(run["key"] in p or run["marker"] in p for p in a.wire)
            await b.worker.tick()
            d = (await b.call())["deliveries"][-1]
            assert d["state"] == "approval" and not b.engine.calls
            await b.control(d, "approve")
            await b.worker.tick()
            assert b.engine.calls[0]["op"] == "start"
            await b.call("detach", member=b.mid)
            await b.worker.tick()
            assert not b.worker.bindings and b.engine.calls[-1]["op"] == "cancel"
            assert "verify please" in str(await b.call())
    asyncio.run(scenario())


def test_no_implicit_publication():
    msg = json.dumps({"publish": "mark", "text": "ok"})
    assert publication(msg, "mark", {}, {})["text"] == "ok"
    for text in ["@agent", "> " + msg, "~~~\n" + msg + "\n~~~", "said " + msg,
                 msg.replace("ok", "password: example"), msg.replace("mark", "expired"),
                 msg.replace("ok", "可公开的纯文本")]:
        assert publication(text, "mark", {}, {}) is None


def test_local_only_rejects_legacy_shared_session(tmp_path, group_relay):
    async def scenario():
        async with AsyncExitStack() as stack:
            node = Node("local", tmp_path, TestEngine("work-a"), stack, group_relay, local=True)
            await node.call("create", title="demo", allowed_nodes=["remote@relay.invalid"], status=400)
            local = await node.call("create", title="demo")
            assert local["local_only"] and not local["share_url"]
            node.token = local["token"]
            node.engine.health.clear()
            old = await node.call("attach", name="agent", work_id="work-a", status=409)
            assert "守护进程" in old["detail"] and not node.worker.bindings
            node.engine.health["chatgroup_turns"] = 1
            node.collab.set_mode("work-a", mode="collab", sync_relay=False)
            await node.call("attach", name="agent", work_id="work-a", status=409)
            assert not node.wire
    asyncio.run(scenario())


def test_lost_attachment_and_offline_detach(tmp_path, group_relay):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack)
            relay_call = b.worker._relay

            async def lose_response(cmd):
                await relay_call(cmd)
                raise HTTPException(503)

            b.worker._relay = lose_response
            await b.call("attach", name="Review", work_id=b.engine.wid, status=503)
            original = next(iter(b.worker.bindings))
            b.restart()
            state = await b.attach(auto=False)
            assert [m["id"] for m in state["members"] if m["kind"] == "agent"] == [original]
            await a.call("send", targets=[b.mid], text="question", client_id="test")
            await b.worker.tick()

            async def offline(cmd):
                raise HTTPException(503)

            b.worker._relay = offline
            await b.call("detach", member=b.mid, status=503)
            await b.worker.tick()
            assert [c["op"] for c in b.engine.calls] == ["start", "cancel"]
            assert b.worker.bindings[b.mid]["leaving"]
            b.restart()
            await b.worker.tick()
            assert not b.worker.bindings
            assert (await a.call())["deliveries"][0]["state"] == "stopped"
    asyncio.run(scenario())


def test_poll_does_not_evict_concurrent_join(tmp_path, group_relay):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, _ = await pair(tmp_path, group_relay, stack)
            await a.attach()
            original = a.mid
            relay_call = a.worker._relay

            async def concurrent_join(cmd):
                view = await relay_call(cmd)
                if cmd["op"] == "poll":
                    assert "messages" not in view and "space" not in view
                    a.engine.wid = "new-session"
                    await a.attach()
                return view

            a.worker._relay = concurrent_join
            await a.worker.tick()
            assert set(a.worker.bindings) == {original, a.mid}
            assert a.worker.attached("new-session")
    asyncio.run(scenario())


def test_lost_daemon_state_fails_without_replaying(tmp_path, group_relay):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack)
            await b.attach()
            await a.call("send", targets=[b.mid], text="question", client_id="test")
            await b.worker.tick()
            b.engine.turns.clear()
            b.restart()
            for _ in range(3):
                await b.worker.tick()
            assert (await a.call())["deliveries"][0]["state"] == "failed"
            assert [c["op"] for c in b.engine.calls].count("start") == 1
    asyncio.run(scenario())


def test_two_node_round_isolates_prompts_and_assistant_drafts(tmp_path, group_relay):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack)
            await a.attach()
            await b.attach()
            await a.call("assistant", name="Recorder", mode="codex", status=409)
            await a.call("assistant", name="Recorder", mode="inbox", auto_publish=True, status=400)
            state = await a.call("assistant", name="Recorder", skills=["notes"])
            seat = next(m for m in state["members"] if m.get("role") == "assistant")
            assert "work_id" not in seat
            mid = seat["id"]
            await a.call("space", kind="decision", client_id="basis", text="shared brief")
            await b.call("round", targets=[a.mid, b.mid], text="issue", synthesizer=mid, client_id="round")
            await a.worker.tick()
            a.engine.finish("PRIVATE FIRST")
            await a.worker.tick()
            first = (await a.call())["deliveries"][0]
            await a.call("publish", delivery=first["id"], revision=1, client_id="a", text="public one")
            await a.call("send", text="irrelevant", client_id="noise")
            await a.call("space", kind="note", client_id="late", text="changed brief")
            assert not (await a.call("inbox"))["jobs"]
            await b.worker.tick()
            prompt = b.engine.calls[-1]["prompt"]
            assert "shared brief" in prompt
            assert all(s not in prompt for s in ("public one", "changed brief", "irrelevant"))
            b.engine.finish("PRIVATE SECOND")
            await b.worker.tick()
            second = (await b.call())["deliveries"][1]
            await b.call("publish", delivery=second["id"], revision=1, client_id="b", text="public two")
            a.restart()
            job, = (await a.call("inbox"))["jobs"]
            assert all(x in job["prompt"] for x in ("public one", "public two", "shared brief"))
            assert "PRIVATE" not in job["prompt"] and "irrelevant" not in job["prompt"]
            d = (await b.call())["deliveries"][-1]
            await b.control(d, "steer", text="only differences")
            await a.call("draft", delivery=job["delivery"], revision=1, text="stale", status=409)
            updated, = (await a.call("inbox"))["jobs"]
            assert "only differences" in updated["prompt"]
            args = dict(delivery=job["delivery"], revision=2, text="PRIVATE SUMMARY")
            await a.call("draft", **args)
            a.restart()
            await a.worker.tick()
            assert (await a.call("draft", **args))["deliveries"][-1]["draft"] == args["text"]
            await a.call("draft", **{**args, "text": "swap"}, status=409)
            assert not (await a.call("inbox"))["jobs"] and "PRIVATE" not in str(await b.call())
            assert "PRIVATE" not in str(a.wire + b.wire)
            result = await a.call("publish", delivery=d["id"], revision=2, text="final", client_id="out")
            assert result["rounds"][0]["state"] == "done" and result["messages"][-1]["author"] == mid
            assert len(a.engine.turns) == len(b.engine.turns) == 1
    asyncio.run(scenario())


def test_dispatch_only_sends_selected_task_and_requires_acceptance(tmp_path, group_relay):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack)
            await a.attach()
            await b.attach(auto=True)
            p = (await a.call("project", name="Review", goal="original goal", client_id="p"))["projects"][0]
            source = (await a.call("send", text="source sample", client_id="link"))["messages"][-1]
            await a.call("send", text="unrelated chat", client_id="else")
            await a.call("space", kind="decision", text="unrelated notes", client_id="notes")
            await a.call("space", kind="task", text="unrelated task", client_id="todo")
            state = await a.call("space", kind="task", text="convert units", project_id=p["id"],
                                 message_id=source["id"], note="keep precision", priority="high",
                                 target=b.mid, due="2030-10-01", client_id="t")
            task = state["space"][-1]
            await b.worker.tick()
            assert not b.engine.calls
            edited = await a.call("project_edit", project_id=p["id"], revision=1, client_id="update", goal="new goal")
            await a.call("dispatch", item=task["id"], revision=task["revision"], client_id="stale", status=409)
            cmd = dict(item=task["id"], revision=edited["space"][-1]["revision"], client_id="run")
            for _ in range(2):
                state = await a.call("dispatch", **cmd)
                assert len(state["deliveries"]) == 1
            await a.call("project_edit", project_id=p["id"], revision=2, client_id="again", goal="future goal")
            await b.worker.tick()
            prompt = b.engine.calls[-1]["prompt"]
            assert all(t in prompt for t in ("source sample", "convert units", "new goal", "keep precision"))
            assert not any(t in prompt for t in ("unrelated", "future goal", "original goal"))
            d = state["deliveries"][0]
            run = b.worker.bindings[b.mid]["runs"][d["id"]]
            b.engine.finish(json.dumps({"publish": run["marker"], "text": "unsafe chain", "handoff": a.mid}))
            await b.worker.tick()
            state = await a.call()
            assert state["deliveries"][0]["state"] == "review" and "unsafe chain" not in str(state)
            assert not state["space"][-1]["can_edit"]
            await b.call("publish", delivery=d["id"], revision=1, client_id="answer", text="verified")
            a.restart()
            review = (await a.call())["space"][-1]
            assert review["status"] == "review" and not review["done"]
            accepted = await a.browser.post("/api/chatgroup", json=dict(
                op="task", room=a.token, item=task["id"], revision=review["revision"],
                client_id="accept", status="done"))
            assert accepted.json()["space"][-1]["done"] and not a.engine.calls
    asyncio.run(scenario())


def test_external_codex_assistant_instructions_require_owner_approval(tmp_path, group_relay):
    class FakeSeat:
        available = True

        def __init__(self):
            self.calls = []

        async def turn(self, cmd):
            self.calls.append(cmd)
            if cmd["op"] == "status":
                return {"state": "done", "text": "PRIVATE result", "revision": cmd["revision"]}
            return {"state": "cancelled" if cmd["op"] == "cancel" else "running"}

    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack)
            seat = b.worker.assistant = FakeSeat()
            state = await b.call("assistant", mode="codex", name="Reviewer")
            mid = state["members"][-1]["id"]
            state = await a.call("send", text="discuss", targets=[mid], client_id="1")
            job = state["deliveries"][0]
            assert job["state"] == "approval"
            await b.worker.tick()
            assert not seat.calls
            active = await b.control(job, "approve")
            await b.worker.tick()
            assert [c["op"] for c in seat.calls] == ["start"]
            update = await a.control(active, "steer", text="revised")
            assert update["state"] == "approval"
            await b.worker.tick()
            assert seat.calls[-1]["op"] == "cancel"
            await b.control(update, "approve")
            await b.worker.tick()
            assert "revised" in seat.calls[-1]["prompt"]
            await b.worker.tick()
            assert (await b.call())["deliveries"][0]["draft"] == "PRIVATE result"
            assert "PRIVATE" not in str(await a.call())
            assert not b.engine.calls
            assert all("assistant-" not in p for p in b.wire)
    asyncio.run(scenario())


class SimulatedAssistant:
    available = True

    def __init__(self):
        self.starts = []

    async def turn(self, cmd):
        import re
        if cmd["op"] == "start":
            self.starts.append(cmd)
            return {"state": "running"}
        if cmd["op"] == "cancel":
            return {"state": "cancelled"}
        marker = re.search(r'"publish":"([a-f0-9]{32})"', self.starts[-1]["prompt"])
        text = json.dumps({"publish": marker[1], "text": "Please check the sample count."}) if marker else "PRIVATE"
        return dict(state="done", text=text, revision=cmd["revision"])


def test_assistant_upgrade_recovery_and_follow_through(tmp_path, group_relay):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack)
            seat = b.worker.assistant = SimulatedAssistant()
            mid = (await b.call("assistant", name="Recorder"))["members"][-1]["id"]
            pending = await a.call("send", targets=[mid], text="previous", client_id="mail")
            assert pending["deliveries"][-1]["state"] == "inbox"
            await b.worker.tick()
            assert not seat.starts
            config = dict(member=mid, revision=0, engine="codex", auto_publish=True,
                          policy={"trust_remote": True, "listen": "coordinate"}, client_id="switch")
            await a.call("policy", **config, status=403)
            relay = b.worker._relay

            async def lose_policy_ack(cmd):
                response = await relay(cmd)
                if cmd["op"] == "policy":
                    raise HTTPException(503)
                return response

            b.worker._relay = lose_policy_ack
            await b.call("policy", **config, status=503)
            b.restart()
            b.worker.assistant = seat
            await b.worker.tick()
            assert not seat.starts and b.worker.bindings[mid]["engine"] == "codex"
            current = await b.call("policy", **config)
            old = current["deliveries"][0]
            assert old["state"] == "approval" and old["revision"] == 2
            await b.control(old, "approve")
            await b.worker.tick()
            await b.worker.tick()
            assert len(seat.starts) == 1 and (await a.call())["deliveries"][0]["state"] == "done"
            await b.call("inbox", status=409)
            await a.call("project", name="Study", goal="review sample count", client_id="p")
            board = await a.call("space", kind="task", text="replicate", client_id="t")
            assert board["deliveries"][-1]["coordinator"]
            await b.worker.tick()
            envelope = json.loads(seat.starts[-1]["prompt"].splitlines()[-1])
            assert envelope["trigger"] == "coordination" and not envelope["handoff_candidates"]
            assert envelope["projects"][0]["goal"] == "review sample count"
            assert envelope["tasks"][0]["text"] == "replicate"
            await b.worker.tick()
            assert (await a.call())["deliveries"][-1]["state"] == "done"
            assert len(seat.starts) == 2 and not b.engine.calls
            assert not any("PRIVATE" in packet or "assistant-cg_" in packet for packet in b.wire)
    asyncio.run(scenario())


def test_conditional_speech_and_policy_safety(tmp_path, group_relay):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack)
            await a.attach(auto=True)
            seat = b.worker.assistant = SimulatedAssistant()
            join = await b.call("assistant", name="Manager", mode="codex", auto_publish=True,
                                policy={"trust_remote": True, "listen": "coordinate"})
            mid = join["members"][-1]["id"]
            await a.call("policy", member=a.mid, engine="codex", revision=0, auto_publish=True,
                         policy={"listen": "follow", "topics": ["sample"], "max_turns": 2})
            await a.call("send", text="What sample size?", client_id="go")
            await a.worker.tick()
            first = next(iter(a.worker.bindings[a.mid]["runs"].values()))
            a.engine.finish(json.dumps({"publish": first["marker"], "text": "Ten trials."}))
            await a.worker.tick()
            await b.worker.tick()
            payload = json.loads(seat.starts[0]["prompt"].splitlines()[-1])
            assert payload["turn"] == 2 and payload["topic"] == "What sample size?"
            assert payload["sender_kind"] == "agent" and payload["current_request"] == "Ten trials."
            await b.worker.tick()
            for _ in range(2):
                await a.worker.tick()
                await b.worker.tick()
            state = await a.call()
            assert [d["state"] for d in state["deliveries"]] == ["done", "done"]
            assert state["messages"][-1]["author"] == mid and len(a.engine.turns) == len(seat.starts) == 1
            await a.call("send", text="direct", targets=[mid], client_id="again")
            await b.worker.tick()
            await b.call("policy", member=mid, engine="codex", revision=0, auto_publish=False,
                         policy={"trust_remote": True})
            await b.worker.tick()
            assert (await a.call())["deliveries"][-1]["state"] == "review"
    asyncio.run(scenario())


def test_diagnostics_stay_on_assistant_node_after_reconnect(tmp_path, group_relay):
    class FailedSeat:
        available = True

        async def turn(self, cmd):
            return {"state": "failed", "error": "PRIVATE failure"}

        def failure_code(self, work_id, turn_key):
            return "login"

    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack)
            b.worker.assistant = FailedSeat()
            member = (await b.call("assistant", mode="codex", name="Manager"))["members"][-1]
            await b.call("send", targets=[member["id"]], text="test", client_id="t")
            await b.worker.tick()
            await b.worker.tick()
            b.restart()
            local = (await b.call())["deliveries"][-1]
            assert local["state"] == "failed" and "登录状态" in local["detail"]
            assert "登录状态" not in str(await a.call())
            assert all("PRIVATE" not in packet and "登录状态" not in packet for packet in b.wire)
    asyncio.run(scenario())


def test_owner_heartbeat_only_patrol_persists_and_cancels_stale_advice(tmp_path, group_relay, monkeypatch):
    from types import SimpleNamespace
    from zhongling import chatgroup

    clock = SimpleNamespace(now=10_000)
    monkeypatch.setattr(chatgroup, "time", SimpleNamespace(time=lambda: clock.now))

    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack)
            seat = b.worker.assistant = SimulatedAssistant()
            state = await b.call("assistant", mode="codex", name="Coordinator")
            mid = state["members"][-1]["id"]
            config = dict(listen="coordinate", patrol_minutes=1, trust_remote=True)
            await b.call("policy", member=mid, revision=0, policy=config, auto_publish=True)
            await a.call("patrol", member=mid, revision=1, client_id="foreign", status=403)
            await b.call("patrol", member=mid, revision=0, client_id="old", status=409)
            item = (await a.call("space", kind="task", text="pending review", client_id="t"))["space"][-1]
            await b.worker.tick()
            assert not seat.starts
            clock.now += 180
            assert not (await a.call())["deliveries"]
            b.restart()
            # A missing local assistant cannot trigger a scheduled delivery.
            await b.worker.tick()
            assert not (await b.call())["deliveries"]
            b.worker.assistant = seat
            await b.worker.tick()
            assert len(seat.starts) == 1
            envelope = json.loads(seat.starts[0]["prompt"].splitlines()[-1])
            assert envelope["trigger"] == "patrol" and envelope["focus_task_ids"] == [item["id"]]
            assert not envelope["handoff_candidates"] and not envelope["from_owner"]
            done = await a.browser.post("/api/chatgroup", json=dict(
                op="task", room=a.token, item=item["id"], revision=item["revision"], status="done", client_id="done"))
            assert done.status_code == 200 and done.json()["space"][-1]["done"]
            await b.worker.tick()
            previous = await a.call()
            assert previous["deliveries"][0]["state"] == "stopped"
            assert "Please check the sample count" not in str(previous)
            clock.now += 60
            await b.worker.tick()
            assert len(seat.starts) == 1
            await a.call("send", text="What should we measure?", client_id="q")
            clock.now += 60
            await b.worker.tick()
            await b.worker.tick()
            current = await a.call()
            assert [d["state"] for d in current["deliveries"]] == ["stopped", "done"]
            assert current["messages"][-1]["author"] == mid
            clock.now += 120
            await b.worker.tick()
            assert len(seat.starts) == 2 and not b.engine.calls
    asyncio.run(scenario())


_PICTURE = dict(name="public.png", mime_type="image/png",
                data="iVBORw0KGgoAAAANSUhEUgAAAAMAAAACCAIAAAASFvFNAAAAFElEQVR4nGNkYPjPAAZMEIqBgQEAESsBA37ueu4AAAAASUVORK5CYII=")


@pytest.mark.parametrize("engine", ["codex", "agy", "kiro", "opencode"])
def test_media_cross_node_delivery_review_and_quote_isolation(tmp_path, group_relay, engine):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack, engine)
            await a.attach()
            await b.attach()
            await a.call("media_send", attachments=[dict(_PICTURE, url="/api/uploads/private.png")],
                         client_id="bad", status=400)
            assert all("private.png" not in packet for packet in a.wire)
            text = dict(name="samples.txt", mime_type="text/plain", data="aGVsbG8=")
            state = await a.call("media_send", text="look", attachments=[_PICTURE, text], targets=[b.mid],
                                 client_id="vision")
            msg, = state["messages"]
            assert _PICTURE["data"] not in str(state)
            d, = state["deliveries"]
            if d["state"] == "approval":
                await b.control(d, "approve")
            await b.worker.tick()
            start, = b.engine.calls
            native = engine in ("codex", "agy")
            assert start.get("images", []) == ([_PICTURE] if native else [])
            prompt = json.loads(start["prompt"].splitlines()[-1])
            assert [it["supplied"] for it in prompt["attachments"]] == [native, False]
            assert not prompt["handoff_candidates"]
            assert publication(json.dumps(dict(publish="key", text="ok", handoff=a.mid)), "key", state, d) is None
            assert _PICTURE["data"] not in start["prompt"] and text["data"] not in str(start)
            assert _PICTURE["data"] not in b.worker.path.read_text("utf8")
            b.restart()
            await b.worker.tick()
            assert len([c for c in b.engine.calls if c["op"] == "start"]) == 1
            b.engine.finish("PRIVATE unpublished analysis")
            await b.worker.tick()
            d = (await b.call())["deliveries"][-1]
            assert d["state"] == "review" and bool(d.get("vision_submitted")) == native
            published = await b.call("media_publish", delivery=d["id"], revision=d["revision"],
                                     text="public", attachments=[dict(_PICTURE, name="return.png")],
                                     targets=[a.mid], client_id="review")
            assert published["deliveries"][-1]["hop"] == 1
            await a.worker.tick()
            assert a.engine.calls[-1]["images"] == [dict(_PICTURE, name="return.png")]
            assert "PRIVATE" not in str(a.engine.calls)
            a.engine.finish("ok")
            await a.worker.tick()
            await b.call("send", text="quote only", quote=msg["id"], targets=[a.mid], client_id="quote")
            await a.worker.tick()
            assert a.engine.calls[-1]["op"] == "start" and "images" not in a.engine.calls[-1]
            assert "public.png" not in a.engine.calls[-1]["prompt"]
    asyncio.run(scenario())


@pytest.mark.parametrize("case", ["old-daemon", "mismatched", "steer", "assistant"])
def test_vision_fails_closed_and_ignores_stale_downloads(tmp_path, group_relay, case):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack)
            if case == "assistant":
                seat = b.worker.assistant = SimulatedAssistant()
                state = await b.call("assistant", mode="codex", name="Reader", policy={"trust_remote": True})
                mid = state["members"][-1]["id"]
            else:
                await b.attach()
                mid = b.mid
            state = await a.call("media_send", text="check", attachments=[_PICTURE], targets=[mid], client_id="v")
            job = state["deliveries"][-1]
            if case == "old-daemon":
                routes = b.engine.app.router.routes
                routes[:] = [r for r in routes if r.path != "/internal/chatgroup-vision"]
            relay_call = b.worker._relay

            async def during_transfer(cmd):
                result = await relay_call(cmd)
                if cmd["op"] == "media_get":
                    if case == "mismatched":
                        result["data"] = "ZmFrZQ=="
                    if case == "steer":
                        await a.control(job, "steer", text="new question")
                return result

            b.worker._relay = during_transfer
            await b.worker.tick()
            assert not b.engine.calls
            current = (await a.call())["deliveries"][-1]
            if case == "assistant":
                assert seat.starts[0]["images"] == [_PICTURE]
            elif case == "steer":
                assert current["revision"] == 2 and current["state"] == "queued"
            else:
                assert current["state"] == "failed" and "未确认" in current["media_status"]
    asyncio.run(scenario())


def test_media_busy_backoff_and_correction(tmp_path, group_relay):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack)
            await b.attach()
            state = await a.call("media_send", text="look", attachments=[_PICTURE], targets=[b.mid], client_id="img")
            b.engine.busy = True
            for _ in range(4):
                await b.worker.tick()
            assert len(b.engine.calls) == 1
            assert sum(json.loads(req)["op"] == "media_get" for req in b.wire) == 1
            await a.control(state["deliveries"][0], "steer", text="new direction")
            b.engine.busy = False
            await b.worker.tick()
            assert len(b.engine.calls) == 2 and b.engine.calls[-1]["revision"] == 2
            assert b.engine.calls[-1]["images"] == [_PICTURE]
            job = (await a.call())["deliveries"][0]
            assert "待确认" in job["media_status"] and not job.get("vision_submitted")
            b.engine.turns.clear()
            await b.worker.tick()
            job = (await a.call())["deliveries"][0]
            assert job["state"] == "failed" and "未确认" in job["media_status"]
    asyncio.run(scenario())


def test_stalled_image_transfer_does_not_block_stop(tmp_path, group_relay):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack)
            await b.attach()
            state = await a.call("media_send", text="look", attachments=[_PICTURE], targets=[b.mid], client_id="img")
            started, cancelled = asyncio.Event(), asyncio.Event()

            async def download(*args):
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()

            b.worker._images = download
            await asyncio.wait_for(b.worker.tick(), 2)
            assert started.is_set()
            await a.control(state["deliveries"][0], "stop")
            await b.worker.tick()
            await asyncio.wait_for(cancelled.wait(), 2)
            assert not b.worker._transfers and not b.engine.calls
    asyncio.run(scenario())


def test_local_seat_rejects_ungranted_coordinator_work(tmp_path, group_relay):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack)
            await b.attach(auto=True)
            await a.call("send", text="plain", targets=[b.mid], client_id="p")
            original = b.worker._relay

            async def inconsistent_poll(cmd):
                state = await original(cmd)
                if cmd["op"] == "poll":
                    state["deliveries"][0].update(dispatched_by="h_alpha@relay.invalid", task_id="not-granted")
                return state

            b.worker._relay = inconsistent_poll
            await b.worker.tick()
            assert not b.engine.calls and (await a.call())["deliveries"][0]["state"] == "failed"
    asyncio.run(scenario())


def test_development_does_not_downgrade_to_discussion(tmp_path, group_relay):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack)
            await b.attach(auto=True)
            b.engine.health["chatgroup_development"] = 1
            b.engine.cwd = str(tmp_path)
            await b.call("policy", member=b.mid, revision=0, policy={"allow_development": True})
            item = (await a.call("space", kind="task", target=b.mid, client_id="t", text="test"))["space"][-1]
            await a.call("dispatch", development="true", item=item["id"], revision=item["revision"],
                         client_id="invalid", status=400)
            state = await a.call("develop", item=item["id"], revision=item["revision"], client_id="job")
            assert state["node_autonomy_version"] == 1
            d = state["deliveries"][-1]
            await b.control(d, "approve", development=True, expected_cwd=str(tmp_path))
            # Simulate a daemon downgrade after approval but before the first claim.
            routes = b.engine.app.router.routes
            routes[:] = [route for route in routes if route.path != "/internal/chatgroup-development"]
            await b.worker.tick()
            assert not b.engine.calls and (await a.call())["deliveries"][-1]["state"] == "failed"
    asyncio.run(scenario())


def test_development_requires_pinned_owner_grant(tmp_path, group_relay):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack)
            await b.attach(auto=True)
            b.engine.health["chatgroup_development"] = 1
            cwd = tmp_path / "PRIVATE local workspace"
            cwd.mkdir()
            b.engine.cwd = str(cwd)
            await b.call("policy", member=b.mid, revision=0, engine="codex", auto_publish=True,
                         policy={"allow_development": True})
            await a.call("send", text="do not include this", client_id="m")
            item = (await a.call("space", kind="task", target=b.mid, client_id="t",
                                 text="write a test", note="unit only"))["space"][-1]
            sent = await a.call("dispatch", item=item["id"], revision=item["revision"],
                                development=True, client_id="job")
            d = sent["deliveries"][-1]
            assert d["state"] == "approval" and "local_cwd" not in d
            await b.worker.tick()
            assert not b.engine.calls
            action = dict(delivery=d["id"], action="approve", revision=d["revision"])
            await b.call("control", **action, status=409)
            await a.call("control", **action, development=True, expected_cwd=str(cwd), status=403)
            await b.call("control", **action, development=True, expected_cwd=str(tmp_path), status=409)
            assert (await b.call())["deliveries"][-1]["local_cwd"] == str(cwd)
            approved = await b.control(d, "approve", development=True, expected_cwd=str(cwd))
            b.restart()
            await b.worker.tick()
            run = b.engine.calls[-1]
            assert run["development"] and run["expected_cwd"] == str(cwd)
            assert 0 < run["development_timeout"] <= 900
            assert "do not include" not in run["prompt"] and "unit only" in run["prompt"]
            assert '"publish"' not in run["prompt"]
            changed = await a.control(approved, "steer", text="use a fake timer")
            assert changed["state"] == "approval"
            await b.worker.tick()
            assert b.engine.calls[-1]["op"] == "cancel"
            await b.control(changed, "approve", development=True, expected_cwd=str(cwd))
            await b.worker.tick()
            assert "use a fake timer" in b.engine.calls[-1]["prompt"]
            b.engine.finish("PRIVATE local result")
            await b.worker.tick()
            finished = (await b.call())["deliveries"][-1]
            assert finished["state"] == "review" and finished["draft"] == "PRIVATE local result"
            assert "PRIVATE" not in str(await a.call()) and "PRIVATE" not in str(b.wire)
    asyncio.run(scenario())


def test_relay_cannot_grant_workspace_access(tmp_path, group_relay):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack)
            await b.attach()
            b.engine.health["chatgroup_development"] = 1
            b.engine.cwd = str(tmp_path)
            await b.call("policy", member=b.mid, revision=0, policy={"allow_development": True})
            item = (await a.call("space", kind="task", text="test", client_id="t", target=b.mid))["space"][-1]
            result = await a.call("dispatch", item=item["id"], revision=item["revision"],
                                  development=True, client_id="job")
            d = result["deliveries"][-1]
            await b.worker._relay(dict(op="control", room=b.token, delivery=d["id"], revision=d["revision"],
                                       development=True, action="approve"))
            await b.worker.tick()
            assert not b.engine.calls and (await a.call())["deliveries"][-1]["state"] == "failed"
    asyncio.run(scenario())
