"""Owner-scoped approvals through two BFFs; no live engines, rooms or sockets."""
import asyncio
import json
import re
from contextlib import AsyncExitStack

import pytest

from test_chatgroup_nodes import _PICTURE, group_relay, pair


def rules(requests="manual", results="manual", development="manual", **more):
    return dict(dict(sources=["h_alpha@relay.invalid"], limit=4, minutes=15, requests=requests,
                     results=results, development=development), **more)


def grant(node, config, rev=0, policy=0, **kwargs):
    return node.call("approvals", member=node.mid, rules=config, revision=rev, policy_revision=policy, **kwargs)


def own(state, node):
    return next(m for m in state["members"] if m["id"] == node.mid)


class Judge:
    available = True

    def __init__(self):
        self.verdict = "approve"
        self.starts = {}
        self.cancels = []

    async def turn(self, cmd):
        key = cmd["turn_key"]
        assert cmd["work_id"].startswith("review-")
        if cmd["op"] == "start":
            if self.verdict == "busy":
                return {"state": "busy"}
            self.starts[key] = cmd["prompt"]
            return {"state": "running"}
        if cmd["op"] == "cancel":
            self.cancels.append(key)
            return {"state": "cancelled"}
        if key not in self.starts:
            return {"state": "unknown"}
        marker = re.search(r'"review":"([0-9a-f]{32})"', self.starts[key])[1]
        return dict(state="done", revision=cmd["revision"], text=json.dumps(dict(review=marker, decision=self.verdict)))


def test_approval_owner_scope_restart_and_budget(tmp_path, group_relay):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack, "agy")
            await a.attach()
            await b.attach()
            b.worker.assistant = Judge()
            await a.call("send", client_id="old", text="Existing request", targets=[b.mid])
            cfg = rules("auto", "assistant", limit=2)
            await a.call("approvals", member=b.mid, revision=0, policy_revision=0, rules=cfg, status=403)
            await a.call("delegate", stage="requests", status=400)
            saved = await grant(b, cfg)
            assert own(saved, b)["approvals"]["active"]
            assert "approvals" not in own(await a.call(), b)
            await grant(b, cfg, status=409)
            await a.call("send", text="Public question", targets=[b.mid], client_id="new")
            await b.worker.tick()
            initial, new = (await a.call())["deliveries"]
            assert initial["state"] == "approval" and new["state"] == "queued"
            assert new["approved_via"] == "auto"
            b.restart()
            judge = b.worker.assistant = Judge()
            await b.worker.tick()
            marker = b.worker.bindings[b.mid]["runs"][new["id"]]["marker"]
            assert marker and not json.loads(b.engine.calls[0]["prompt"].splitlines()[-1])["handoff_candidates"]
            b.engine.finish(json.dumps(dict(publish=marker, text="Public answer")))
            await b.worker.tick()
            assert (await b.call())["deliveries"][-1]["draft"] == "Public answer"
            await b.worker.tick()
            prompt, = judge.starts.values()
            assert marker not in prompt and "Existing request" not in prompt
            assert json.loads(prompt.splitlines()[-1])["candidate"] == "Public answer"
            await b.worker.tick()
            await b.worker.tick()
            remote = await a.call()
            assert remote["deliveries"][-1]["published_via"] == "assistant"
            assert len([m for m in remote["messages"] if m["text"] == "Public answer"]) == 1
            assert "approval_note" not in str(remote) and marker not in str(b.wire)
            assert all('"rules"' not in msg and '"candidate"' not in msg for msg in b.wire)
            await a.call("send", text="One more", targets=[b.mid], client_id="third")
            await b.worker.tick()
            local = await b.call()
            assert local["deliveries"][-1]["state"] == "approval"
            info = own(local, b)["approvals"]
            assert not info["active"] and info["used"] == 2
            assert [e["outcome"] for e in info["log"]] == ["approved", "approved"]
    asyncio.run(scenario())


@pytest.mark.parametrize("case", ["manual", "stale", "revoke", "expired", "freeze", "policy", "restart", "busy"])
def test_approval_review_falls_back_to_owner(tmp_path, group_relay, case):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack, "agy")
            await b.attach()
            judge = b.worker.assistant = Judge()
            await grant(b, rules("assistant"))
            state = await a.call("send", text="Hello?", targets=[b.mid], client_id="test")
            d = state["deliveries"][-1]
            if case == "busy":
                judge.verdict = "busy"
            await b.worker.tick()
            if case == "manual":
                judge.verdict = "manual"
            elif case == "stale":
                await a.control(d, "steer", text="changed question")
            elif case == "revoke":
                await grant(b, None, rev=1)
            elif case == "expired":
                b.worker.bindings[b.mid]["approvals"]["expires"] = 0
            elif case == "freeze":
                await a.call("freeze", revision=0, frozen=True)
                await a.call("freeze", revision=1, frozen=False)
            elif case == "policy":
                await b.call("policy", member=b.mid, revision=0, policy={})
            elif case == "restart":
                b.restart()
                b.worker.assistant = Judge()
            for _ in range(3):
                await b.worker.tick()
            latest = await b.call()
            assert latest["deliveries"][-1]["state"] == "approval" and not b.engine.calls
            audit = own(latest, b)["approvals"]
            if case == "busy":
                assert not audit["log"] and not audit["used"]
            else:
                assert audit["log"][0]["outcome"] == "manual"
                assert len(judge.starts) == 1
                if case in ("stale", "revoke", "expired", "freeze", "policy"):
                    assert len(judge.cancels) == 1
                if case == "restart":
                    assert not b.worker.assistant.starts
    asyncio.run(scenario())


@pytest.mark.parametrize("case", ["queued", "busy", "restart"])
def test_revoke_withdraws_unstarted_approval(tmp_path, group_relay, case):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack, "agy")
            await b.attach()
            await grant(b, rules("auto"))
            await a.call("send", text="Hello", targets=[b.mid], client_id="msg")
            await b.worker.tick()
            if case == "busy":
                b.engine.busy = True
                await b.worker.tick()
                b.engine.busy = False
            await grant(b, None, rev=1)
            if case == "restart":
                b.restart()
            await b.worker.tick()
            assert not b.engine.turns
            d = (await b.call())["deliveries"][0]
            assert d["state"] == "approval" and not d.get("approved_via")
            await b.control(d, "approve")
            await b.worker.tick()
            assert len(b.engine.turns) == 1
    asyncio.run(scenario())


def test_approval_declines_media_rounds_and_unlisted_sources(tmp_path, group_relay):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack, "agy")
            await a.attach()
            await b.attach()
            await grant(b, rules("auto"))
            await a.call("media_send", text="hi", targets=[b.mid], attachments=[_PICTURE], client_id="media")
            await a.call("round", text="hi", targets=[b.mid], synthesizer=b.mid, client_id="panel")
            await b.worker.tick()
            await grant(b, rules("auto", sources=[a.mid]), rev=1)
            await a.call("send", text="hi", targets=[b.mid], client_id="unlisted")
            await b.worker.tick()
            assert all(d["state"] == "approval" for d in (await b.call())["deliveries"])
            assert not b.engine.calls
    asyncio.run(scenario())


@pytest.mark.parametrize("answer", ["raw", "sensitive", "handoff", "duplicate", "revoke"])
def test_approval_never_reviews_private_or_stale_output(tmp_path, group_relay, answer):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack)
            await a.attach()
            await b.attach()
            judge = b.worker.assistant = Judge()
            await grant(b, rules(results="assistant"))
            await a.call("send", text="question", targets=[b.mid], client_id="one")
            await b.worker.tick()
            run, = b.worker.bindings[b.mid]["runs"].values()
            data = dict(publish=run["marker"], text="PRIVATE candidate")
            if answer == "handoff":
                data.update(handoff=a.mid)
            if answer == "sensitive":
                data.update(text="password: PRIVATE")
            value = "PRIVATE raw" if answer == "raw" else json.dumps(data)
            if answer == "duplicate":
                value = value[:-1] + ', "text":"second answer"}'
            b.engine.finish(value)
            await b.worker.tick()
            await b.worker.tick()
            if answer == "revoke":
                assert len(judge.starts) == 1
                await grant(b, None, rev=1)
            else:
                assert not judge.starts
            await b.worker.tick()
            remote = await a.call()
            assert len(remote["deliveries"]) == 1 and remote["deliveries"][0]["state"] == "review"
            assert "PRIVATE" not in str(remote) and "PRIVATE" not in str(b.wire)
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["auto", "assistant", "outside", "edited", "other_project",
                                  "other_node", "moved", "revoke", "expiry_during_claim"])
def test_development_approval_bound_to_owner_project_and_workspace(tmp_path, group_relay, mode):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack)
            await b.attach()
            judge = b.worker.assistant = Judge()
            b.engine.health["chatgroup_development"] = 1
            cwd = tmp_path / "local-only-development"
            cwd.mkdir()
            b.engine.cwd = str(cwd)
            await b.call("policy", member=b.mid, revision=0, policy={"allow_development": True})
            assert own(await b.call(), b)["local_cwd"] == str(cwd)
            assert "local_cwd" not in own(await a.call(), b)
            project = (await b.call("project", name="Local", client_id="pr"))["projects"][-1]
            cfg = rules(development="assistant" if mode == "assistant" else "auto",
                        project_id=project["id"], sources=[])
            await grant(b, cfg, policy=1, expected_cwd=str(tmp_path), status=409)
            await grant(b, cfg, policy=1, expected_cwd=str(cwd))
            author = a if mode == "outside" else b
            state = await author.call("space", kind="task", target=b.mid, text="add tests", note="local only",
                                      project_id="" if mode == "other_project" else project["id"], client_id="item")
            item = state["space"][-1]
            if mode == "edited":
                item = (await a.call("task", item=item["id"], revision=item["revision"],
                                     text="changed", client_id="edit"))["space"][-1]
            sender = a if mode == "other_node" else b
            await sender.call("develop", item=item["id"], revision=item["revision"], client_id="send")
            if mode == "moved":
                b.engine.cwd = str(tmp_path)
            await b.worker.tick()
            if mode == "revoke":
                await grant(b, None, rev=1, policy=1)
            if mode == "expiry_during_claim":
                relay = b.worker._relay

                async def expire(cmd):
                    result = await relay(cmd)
                    if cmd.get("event") == "claim":
                        b.worker.bindings[b.mid]["approvals"]["expires"] = 0
                    return result
                b.worker._relay = expire
            for _ in range(3):
                await b.worker.tick()
            current = (await a.call())["deliveries"][-1]
            assert "local-only-development" not in str(a.wire + b.wire) and "local_cwd" not in current
            if mode not in ("auto", "assistant"):
                assert not b.engine.calls and current["state"] == "approval"
                return
            assert current["state"] == "running" and current["approved_via"] == mode
            start = b.engine.calls[0]
            assert start["development"] and start["expected_cwd"] == str(cwd) and not start.get("images")
            assert "local-only-development" not in str(judge.starts)
            b.engine.finish("PRIVATE development")
            for _ in range(3):
                await b.worker.tick()
            state = await a.call()
            assert state["deliveries"][-1]["state"] == "review" and "PRIVATE" not in str(state)
    asyncio.run(scenario())


def test_validation_and_legacy_assistant(tmp_path, group_relay):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack)
            b.worker.assistant = Judge()
            b.mid = (await b.call("assistant", mode="codex", name="Analyst"))["members"][-1]["id"]
            for k in ("policy", "policy_revision"):
                b.worker.bindings[b.mid].pop(k)
            for invalid in (rules(), rules("unknown"), rules("auto", sources=[]), rules("auto", sources=[b.mid]),
                            rules("auto", sources=["missing"]), rules("auto", minutes=False), rules("auto", limit=101),
                            rules("auto", limit=0), rules("auto", minutes=1441), rules("auto", typo=True)):
                await grant(b, invalid, status=400)
            await grant(b, rules("auto"))
            await a.call("send", targets=[b.mid], text="hi", client_id="a")
            await b.worker.tick()
            assert (await a.call())["deliveries"][0]["state"] == "queued"
    asyncio.run(scenario())


def test_only_explicitly_selected_agent_handoff_can_be_received(tmp_path, group_relay):
    async def scenario():
        async with AsyncExitStack() as stack:
            a, b = await pair(tmp_path, group_relay, stack, "agy")
            await a.attach()
            await b.attach()
            for i, source in enumerate(("h_alpha@relay.invalid", a.mid)):
                await grant(b, rules("auto", sources=[source]), rev=i)
                await a.call("send", text="ask", targets=[a.mid], client_id=f"request{i}")
                await a.worker.tick()
                a.engine.finish("draft")
                await a.worker.tick()
                d = (await a.call())["deliveries"][-1]
                await a.call("publish", delivery=d["id"], revision=d["revision"], text="handoff",
                             targets=[b.mid], client_id=f"result{i}")
                await b.worker.tick()
            first, second = [d for d in (await b.call())["deliveries"] if d["target"] == b.mid]
            assert first["state"] == "approval" and second["state"] == "queued"
    asyncio.run(scenario())
