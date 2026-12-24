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
        self.app.get("/daemon/health")(lambda: self.health)
        self.app.get("/api/snapshot")(self.snapshot)
        self.app.post("/internal/chatgroup-turn")(self.turn)

    def snapshot(self):
        return {"items": [
            dict(work_id=self.wid, source_type=self.engine, title="PRIVATE TITLE",
                 last_agent_preview="PRIVATE HISTORY", cwd="PRIVATE PATH"),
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
    room = await a.call("create", title="Study", allowed_nodes=["beta"])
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
            assert first["messages"][-1]["author"] == "h_beta"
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
            await node.call("create", title="demo", allowed_nodes=["remote"], status=400)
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
