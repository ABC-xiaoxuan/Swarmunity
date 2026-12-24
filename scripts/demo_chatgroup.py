"""Run two disposable loopback chatgroup nodes. See docs/CHATGROUP.md."""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles


ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
HOST = "127.0.0.1"
ENGINE_URL = "http://engine.invalid"


def isolate(root):
    # Both the relay and UI read environment defaults at import time.
    for name in list(os.environ):
        if name.startswith("ZHONGLING_"):
            del os.environ[name]
    nodes = [dict(node_id="node-" + suffix, access_password=secrets.token_hex(16),
                  tunnel_secret=secrets.token_hex(24)) for suffix in ("a", "b")]
    cfg = root / "relay_server.json"
    cfg.write_text(json.dumps(dict(cookie_secret=secrets.token_hex(32), nodes=nodes)), encoding="utf8")
    os.environ.update(
        ZHONGLING_DATA_DIR=str(root / "data"), ZHONGLING_AGY_HOME=str(root / "agy"),
        CODEX_HOME=str(root / "codex"), ZHONGLING_RELAY_SERVER_CONFIG=str(cfg),
        ZHONGLING_RELAY_CONFIG=str(root / "disabled.json"), ZHONGLING_DAEMON_URL=ENGINE_URL,
        ZHONGLING_DAEMON_PORT="0", ZHONGLING_PORT="0",
    )
    sys.path.insert(0, str(ROOT))
    return nodes


class FakeAssistant:
    """An isolated stand-in, never resolve a user's actual Codex executable."""
    available = True

    def __init__(self):
        self.turns = {}

    async def turn(self, cmd):
        key = cmd["turn_key"]
        if cmd["op"] == "start":
            judge = re.search(r'"review":"([0-9a-f]{32})"', cmd["prompt"])
            if cmd["work_id"].startswith("review-") and judge:
                # A deterministic reviewer for the disposable nodes only.
                data = json.loads(cmd["prompt"].splitlines()[-1])
                decision = "manual" if "人工" in data["request"] else "approve"
                verdict = json.dumps(dict(review=judge[1], decision=decision))
                self.turns[key] = dict(state="done", text=verdict, revision=cmd["revision"])
                return {"state": "running"}
            marker = re.search(r'"publish":"([0-9a-f]{32})"', cmd["prompt"])
            msg = json.loads(cmd["prompt"].splitlines()[-1])
            text = "模拟助理已收件，请确认两组计时数据的采样间隔。"
            if msg.get("trigger") == "coordination":
                text = f"统筹建议 · 目前有 {len(msg['tasks'])} 项未完成，请先补充设备的时间分辨率。"
            if msg.get("trigger") == "patrol":
                text = f"巡检建议 · 有 {len(msg['focus_task_ids'])} 项待跟进，请核对受阻事项与待验收结果。"
            if marker:
                text = json.dumps({"publish": marker[1], "text": text}, ensure_ascii=False)
            self.turns[key] = dict(state="done", text=text, revision=cmd["revision"])
            return {"state": "running"}
        if cmd["op"] == "cancel":
            self.turns.pop(key, None)
        if cmd["op"] == "steer":
            return {"state": "unsupported"}
        return self.turns.get(key, {"state": "unknown"})


def fake_engine(wid, delay, workspace):
    engine = FastAPI()
    turns = {}

    @engine.get("/daemon/health")
    async def health():
        return {"chatgroup_turns": 1, "chatgroup_development": 1, "chatgroup_vision": 1}

    @engine.get("/api/snapshot")
    async def snapshot():
        return {"items": [dict(work_id=wid, source_type="codex", title=f"模拟会话 · {wid}",
                               cwd=workspace, mode="auto")]}

    @engine.post("/internal/chatgroup-vision")
    @engine.post("/internal/chatgroup-development")
    @engine.post("/internal/chatgroup-turn")
    async def turn(cmd: dict):
        if cmd["work_id"] != wid:
            return {"state": "failed"}
        op, key = cmd["op"], cmd["turn_key"]
        current = turns.get(key)
        if (op == "start" and not current) or (op == "steer" and current):
            if op == "steer" and current["state"] != "running":
                return {"state": "unsupported"}
            request = json.loads(cmd["prompt"].rsplit("\n", 1)[-1])["current_request"]
            if cmd.get("images"):
                from zhongling.chatgroup_media import validate_images
                validate_images(cmd["images"])
                request = f"模拟引擎收到 {len(cmd['images'])} 张图片。"
            if cmd.get("development"):
                assert cmd["expected_cwd"] == workspace
                request = "模拟开发验证完毕，未执行实际命令或修改文件。"
            marker = re.search(r'"publish":"([0-9a-f]{32})"', cmd["prompt"])
            current = turns[key] = dict(state="running", revision=cmd["revision"],
                                        until=time.monotonic() + delay, request=request,
                                        visual=bool(cmd.get("images")), marker=marker[1] if marker else "")
            if op == "steer":
                return {"state": "steered"}
        if not current:
            return {"state": "unknown"}
        if op == "cancel":
            current["state"] = "cancelled"
        if current["state"] == "running" and time.monotonic() >= current["until"]:
            current["state"] = "done"
        result = dict(state=current["state"], revision=current["revision"])
        if current["state"] == "done":
            result["text"] = f"模拟草稿 · {wid} · 第 {current['revision']} 版\n已按最新要求复核：{current['request'][:500]}"
            if current["marker"]:
                text = current["request"] if current["visual"] else "建议先换算为秒，再比较精度。"
                result["text"] = json.dumps(dict(publish=current["marker"], text=text),
                                            ensure_ascii=False)
        return result

    return engine, snapshot


async def node_app(root, node, relay_url, stack, delay):
    from zhongling import relay, ui_server
    from zhongling.chatgroup_node import ChatgroupNode
    from zhongling.collab import CollabManager

    name = node["node_id"]
    directory = root / name
    directory.mkdir()
    # Development grants exclude the application tree, even for the dry-run UI.
    workspace = stack.enter_context(tempfile.TemporaryDirectory(prefix="demo-project-"))
    engine, snapshot = fake_engine("work-" + name[-1], delay, str(Path(workspace).resolve()))
    # All BFF calls terminate inside this process, even for unexpected hosts.
    internal = await stack.enter_async_context(httpx.AsyncClient(
        transport=httpx.ASGITransport(app=engine), trust_env=False,
        mounts={relay_url: httpx.ASGITransport(app=relay.app)},
    ))
    collab = CollabManager(state_file=directory / "solo.json", relay_cfg_path=root / "disabled.json")
    config = dict(node_id=name, enabled=True, relay_url=relay_url, secret=node["tunnel_secret"])
    worker = ChatgroupNode(config, directory, internal, ENGINE_URL, collab, assistant=FakeAssistant())

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(worker.run())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    app = FastAPI(lifespan=lifespan, openapi_url=None)
    app.state.chatgroup = worker
    app.post("/api/chatgroup")(ui_server.ui_chatgroup)
    app.get("/api/snapshot")(snapshot)
    app.mount("/static", StaticFiles(directory=WEB))

    @app.get("/api/preferences")
    async def preferences():
        return {"theme": "dark" if name == "node-a" else "light"}

    @app.get("/room/{token}")
    async def invitation(token: str):
        return RedirectResponse("/?chatgroup=" + quote(token, safe=""))

    @app.get("/")
    async def index(chatgroup: str | None = None):
        if chatgroup is None:
            return RedirectResponse("/?chatgroup=")
        return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-store"})

    return app


class DemoServer(uvicorn.Server):
    # Let asyncio.run handle Ctrl+C for both servers on the same event loop.
    def capture_signals(self):
        return nullcontext()


@asynccontextmanager
async def serve(app, sock):
    server = DemoServer(uvicorn.Config(app, workers=1, log_level="warning", ws="none", lifespan="on"))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        while not server.started:
            if task.done():
                await task
                raise RuntimeError("演示节点启动失败")
            await asyncio.sleep(0.02)
        yield
    finally:
        server.should_exit = True
        await task


async def call(client, op, room="", **data):
    r = await client.post("/api/chatgroup", json=dict(
        op=op, room=room, client_id=secrets.token_hex(12), **data,
    ))
    r.raise_for_status()
    return r.json()


async def ctl(client, *args):
    """Run the official command against a socket owned by this demonstration."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "zhongling.ctl", "room", *args, cwd=ROOT,
        env=dict(os.environ, ZHONGLING_UI_URL=str(client.base_url)),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate()
    if proc.returncode:
        raise RuntimeError((err or out).decode("utf8", "replace")[:512])
    return json.loads(out)


async def smoke(a, b, room):
    for client in (a, b):
        page = await client.get("/?chatgroup=" + room)
        page.raise_for_status()
        assets = re.findall(r'(?:src|href)="(static/dist/[^"]+)"', page.text)
        assert any(asset.endswith(".js") for asset in assets), "请先构建前端"
        for asset in assets:
            (await client.get("/" + asset)).raise_for_status()
        state = await call(client, "state", room)
        assert len(state["members"]) == 4 and len(state["messages"]) == 2 and state["space"]
        assert not state["deliveries"]
    agents = {m["node_id"]: m["id"] for m in state["members"] if m["kind"] == "agent"}
    link = (await ctl(b, "list"))["rooms"][0]["share_url"]
    assert (await ctl(b, "status", link))["token"] == room
    await ctl(b, "say", room, "核对时间", "--to", agents["node-a"], "--client-id", "smoke-1")

    async def wait_for(client, detail):
        for _ in range(100):
            d = (await call(client, "state", room))["deliveries"][-1]
            if detail in d["detail"]:
                return d
            await asyncio.sleep(0.1)
        raise RuntimeError(f"等待 {detail} 超时，当前状态 {d['state']}")

    d = await wait_for(a, "引擎处理中")
    await call(b, "control", room, delivery=d["id"], revision=d["revision"], action="steer", text="只看秒")
    await wait_for(a, "已确认")
    review = await wait_for(a, "等待主人发布")
    assert "只看秒" in review["draft"] and review["revision"] == 2
    assert "draft" not in (await call(b, "state", room))["deliveries"][-1]
    await ctl(a, "publish", room, d["id"], "已核对", "--revision", "2", "--to", agents["node-b"])
    follow = await wait_for(b, "等待主人发布")
    assert follow["hop"] == 1 and "已核对" in follow["draft"]
    await call(b, "publish", room, delivery=follow["id"], revision=follow["revision"], text="复核通过")
    final = await call(a, "state", room)
    assert final["messages"][-1]["reply_to"] == follow["message_id"]
    assert [d["state"] for d in final["deliveries"]] == ["done", "done"]

    board = await ctl(b, "board", room, "--mine")
    item = next(t for t in board["tasks"] if t["text"] == "复核 1250 ms 的换算结果")
    assert item["execution"] is None and item["status"] == "todo"
    for _ in range(2):
        await ctl(a, "dispatch", room, item["id"], "--revision", str(item["revision"]), "--client-id", "send-task")
    review = await wait_for(b, "等待主人发布")
    assert review["task_id"] == item["id"]
    assert "模拟草稿" not in str(await ctl(b, "board", room))
    await call(b, "publish", room, delivery=review["id"], revision=review["revision"], text="任务交付 1.250 s")
    tasks = (await ctl(a, "board", room, "--project", item["project_id"]))["tasks"]
    delivered = next(t for t in tasks if t["id"] == item["id"])
    assert delivered["status"] == "review" and not delivered["done"]
    await ctl(a, "task", room, item["id"], "--revision", str(delivered["revision"]), "--status", "done")
    final = await call(b, "state", room)
    assert len(final["deliveries"]) == 3 and next(s for s in final["space"] if s["id"] == item["id"])["done"]
    manual = await ctl(a, "assistant", room, "--name", "记录员")
    mid = next(m["id"] for m in manual["members"] if m.get("role") == "assistant")
    await ctl(b, "say", room, "请确认是否收到", "--to", mid)
    assert len((await ctl(a, "inbox", room))["jobs"]) == 1
    upgraded = await ctl(a, "policy", room, mid, "--revision", "0", "--engine", "codex",
                         "--listen", "coordinate", "--trust-remote", "--auto-publish",
                         "--cost-cents", "5", "--budget-cents", "5")
    old = upgraded["deliveries"][-1]
    assert old["state"] == "approval" and old["target"] == mid
    await ctl(a, "control", room, old["id"], "approve", "--revision", str(old["revision"]))
    await wait_for(b, "已发布")
    await ctl(b, "policy", room, agents["node-b"], "--engine", "codex", "--revision", "0",
              "--listen", "follow", "--topic", "采样", "--auto-publish", "--allow-development")
    await ctl(b, "say", room, "采样间隔怎么比较？")
    for _ in range(60):
        final = await call(b, "state", room)
        if len(final["deliveries"]) == 6 and final["deliveries"][-1]["state"] == "done":
            break
        await asyncio.sleep(.25)
    assert [d["turn"] for d in final["deliveries"] if d.get("proactive")] == [1, 2]
    assert final["messages"][-1]["text"].startswith("统筹建议")
    updated = await ctl(a, "space", room, "task", "模拟开发测试", "--to", agents["node-b"])
    task = updated["space"][-1]
    pending = await ctl(a, "dispatch", room, task["id"], "--revision", str(task["revision"]), "--development")
    assert pending["deliveries"][-1]["state"] == "approval" and "local_cwd" not in str(pending)
    dev = (await ctl(b, "status", room, "--workspaces"))["deliveries"][-1]
    await ctl(b, "control", room, dev["id"], "approve", "--revision", str(dev["revision"]),
              "--approve-workspace", dev["local_cwd"])
    review = await wait_for(b, "等待主人发布")
    assert review["development"] and "模拟开发验证" in review["draft"]
    assert "模拟开发验证" not in str(await call(a, "state", room))
    await ctl(b, "publish", room, review["id"], "已复核模拟结果", "--revision", str(review["revision"]))
    # The paths below are local to the test. Only names and bytes cross nodes.
    with tempfile.TemporaryDirectory(dir=Path(os.environ["ZHONGLING_DATA_DIR"]).parent) as tmp:
        image = Path(tmp) / "sample.png"
        image.write_bytes(base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAMAAAACCAIAAAASFvFNAAAAFElEQVR4nGNkYPjPAAZMEIqBgQEAESsBA37ueu4AAAAASUVORK5CYII="))
        copy = image.with_name("received.png")
        args = ("say", room, "核对附图", "--file", str(image), "--to", agents["node-a"], "--client-id", "visual")
        sent = await ctl(b, *args)
        second = await ctl(b, *args)
        assert sent["deliveries"][-1]["id"] == second["deliveries"][-1]["id"]
        attachment = sent["messages"][-1]["attachments"][0]
        assert "data" not in attachment and tmp not in str(sent)
        await ctl(a, "download", room, attachment["id"], "--output", str(copy))
        assert image.read_bytes() == copy.read_bytes()
        review = await wait_for(a, "等待主人发布")
        assert "模拟引擎收到 1 张图片" in review["draft"] and "已向引擎提交" in review["media_status"]
        await ctl(a, "publish", room, review["id"], "图片已收", "--revision", str(review["revision"]))
        await ctl(b, "remove-file", room, attachment["id"], "--confirm")
        assert (await call(a, "state", room))["messages"][-2]["removed_attachments"] == 1
    await ctl(a, "policy", room, mid, "--revision", "1", "--engine", "codex")
    await ctl(a, "approvals", room, mid, "--revision", "0", "--policy-revision", "2",
              "--source", "h_node-b", "--requests", "auto", "--results", "assistant", "--limit", "2")
    await ctl(b, "say", room, "请说明两个单位之间的关系。", "--to", mid)
    delegated = await wait_for(b, "已发布")
    assert delegated["approved_via"] == "auto" and delegated["published_via"] == "assistant"
    assert "approval_note" not in delegated
    local = await ctl(a, "status", room)
    cfg = next(m for m in local["members"] if m["id"] == mid)["approvals"]
    assert cfg["used"] == 2 and [e["outcome"] for e in cfg["log"]] == ["approved", "approved"]
    await ctl(a, "approvals", room, mid, "--revision", "1", "--policy-revision", "2", "--revoke")
    await ctl(a, "leave", room, mid)
    await ctl(a, "leave", room, agents["node-a"])
    state = await call(b, "detach", room, member=agents["node-b"])
    assert not any(m["active"] for m in state["members"] if m["kind"] == "agent")


async def patrol_smoke(a, b, room):
    """Let real node heartbeats advance a one-minute timer, with no UI or API traffic."""
    state = await ctl(a, "assistant", room, "--name", "巡检员", "--mode", "codex")
    mid = next(m["id"] for m in state["members"] if m.get("role") == "assistant")
    target = next(m["id"] for m in state["members"] if m["kind"] == "agent" and m["node_id"] == "node-b")
    await ctl(b, "policy", room, target, "--revision", "0", "--engine", "codex",
              "--accept-dispatch", "--auto-publish")
    armed = await ctl(a, "policy", room, mid, "--revision", "0", "--engine", "codex",
                      "--listen", "coordinate", "--patrol-minutes", "1", "--cooldown", "10",
                      "--trust-remote", "--auto-publish", "--auto-dispatch")
    assert not armed["deliveries"]
    schedule = next(m["activity"]["patrol"] for m in armed["members"] if m["id"] == mid)
    assert not schedule["last_at"]
    print("等待真实的 1 分钟巡检周期。期间不打开浏览器，也不请求群状态。", flush=True)
    await asyncio.sleep(70)
    final = await call(a, "state", room)
    job, = final["deliveries"]
    assert job["dispatched_by"] == mid and job["target"] == target and job["state"] == "done"
    assert not job.get("development") and not job.get("proactive")
    card = next(item for item in final["space"] if item["id"] == job["task_id"])
    assert card["status"] == "review"
    saved = next(m["activity"]["patrol"] for m in final["members"] if m["id"] == mid)
    assert saved["last_at"] >= schedule["next_at"]
    await asyncio.sleep(max(0, saved["last_at"] + 11 - time.time()))
    for _ in range(2):
        await ctl(a, "patrol", room, mid, "--revision", "1", "--client-id", "same-patrol")
    for _ in range(30):
        final = await call(b, "state", room)
        if final["deliveries"][-1]["state"] == "done":
            break
        await asyncio.sleep(.25)
    first, second = final["deliveries"]
    assert first["id"] == job["id"]
    assert second.get("patrol") and second["state"] == "done" and second["target"] == mid
    assert final["messages"][-1]["text"].startswith("巡检建议")
    print("PASS scheduled dispatch without a browser, manual patrol receipt, reviewed board result")


async def seed_project(a, room, source):
    state = await call(a, "project", room, name="计时结果复核", goal="核对两组记录的单位和精度，整理成可复查的对照表。")
    project = state["projects"][0]["id"]
    agents = {m["node_id"]: m["id"] for m in state["members"] if m["kind"] == "agent"}
    cards = [
        ("统一计时单位与小数位数", "done", "h_node-a", "normal", -2, "按群内约定保留三位小数。"),
        ("复核 1250 ms 的换算结果", "todo", agents["node-b"], "high", 1, "写出换算过程。"),
        ("整理两组记录的对照表", "doing", "h_node-b", "normal", 2, "已列出字段，正在核对样本编号。"),
        ("确认采集设备的时间分辨率", "blocked", "h_node-a", "high", -1, "缺少设备采样间隔说明。"),
        ("核对样本起止时间", "review", agents["node-a"], "normal", 0, "起止点已经对齐，请检查边界样本。"),
        ("撰写复核摘要", "todo", "", "low", 4, ""),
    ]
    for text, status, target, priority, days, note in cards:
        state = await call(a, "space", room, kind="task", text=text, project_id=project,
                           target=target, priority=priority, note=note, message_id=source,
                           due=(date.today() + timedelta(days=days)).isoformat())
        if status != "todo":
            item = state["space"][-1]
            await call(a, "task", room, item=item["id"], revision=item["revision"], status=status)


async def run(root, port, verify=None, delay=18):
    nodes = isolate(root)
    async with AsyncExitStack() as stack:
        clients = []
        for i, node in enumerate(nodes):
            sock = stack.enter_context(socket.socket())
            try:
                sock.bind((HOST, port + i if port else 0))
            except OSError as exc:
                raise SystemExit(f"无法绑定演示端口，请尝试 --port 0 ({exc})") from None
            bound = sock.getsockname()[1]
            if bound in (3721, 3722, 13721, 13722):
                raise ValueError("禁止使用正式服务端口")
            url = f"http://{HOST}:{bound}"
            if i == 0:
                relay_url = url  # Local invitation links open node A.
            app = await node_app(root, node, relay_url, stack, delay)
            await stack.enter_async_context(serve(app, sock))
            clients.append(await stack.enter_async_context(httpx.AsyncClient(base_url=url, trust_env=False)))
        a, b = clients
        room = (await call(a, "create", title="时间单位复核 · 本机演示", allowed_nodes=["node-b"]))["token"]
        if verify:
            await ctl(a, "attach", room, "work-a", "--name", "分析师")
        else:
            await call(a, "attach", room, work_id="work-a", name="分析师")
        await call(b, "attach", room, work_id="work-b", name="分析师")
        intro = await call(a, "send", room, text="两组计时记录分别用了秒和毫秒，先统一单位。")
        await call(b, "send", room, text="我来复核转换结果。请从 @ 菜单选中对应节点的分析师。")
        await call(a, "space", room, kind="decision", text="计时统一使用秒，保留三位小数。")
        await seed_project(a, room, intro["messages"][0]["id"])
        for label, client in zip(("A", "B"), clients):
            print(f"{label}  {client.base_url}/?chatgroup={room}", flush=True)
        if verify:
            await verify(a, b, room)
        else:
            print(f"模拟引擎约 {delay} 秒返回草稿。按 Ctrl+C 退出并清除演示数据。", flush=True)
            await asyncio.Event().wait()


def start(port=0, verify=None, delay=18):
    target = ROOT / ".venv"
    with tempfile.TemporaryDirectory(prefix="chatgroup-", dir=target if target.is_dir() else None) as temp:
        asyncio.run(run(Path(temp), port, verify, delay))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18731, help="first of two ports, 0 for dynamic ports")
    checks = parser.add_mutually_exclusive_group()
    checks.add_argument("--smoke", action="store_true", help="exercise both nodes over HTTP and exit")
    checks.add_argument("--patrol-smoke", action="store_true", help="test a real one-minute coordinator timer")
    args = parser.parse_args()
    if not 0 <= args.port < 65535 or args.port in (3720, 3721, 3722, 13720, 13721, 13722):
        parser.error("请选择两个可用的连续端口，避开 3721、3722、13721 和 13722")
    try:
        if args.patrol_smoke:
            start(args.port, patrol_smoke, delay=1)
        elif args.smoke:
            start(args.port, smoke, delay=1)
        else:
            start(args.port)
    except KeyboardInterrupt:
        return
    if args.smoke:
        print("Chatgroup smoke passed.")


if __name__ == "__main__":
    main()
