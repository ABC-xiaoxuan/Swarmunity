"""Offline browser smoke test against built assets and a disposable ChatgroupStore.

With project requirements and Playwright installed in a local virtualenv, run
    python scripts/check_chatgroup_ui.py --channel chrome --screenshots .venv/ui
Omit --channel to use Playwright's Chromium. To check a separate Vite build,
pass --assets pointing to the folder containing index.html and dist/.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from zhongling.chatgroup import ChatgroupStore, uid  # noqa: E402

ORIGIN = "https://chatgroup.invalid"
# 64x64 black canvas, no audio track. Recorded once with Chrome MediaRecorder
# to keep the drop/preview test independent of headless rendering and timing.
WEBM = (
    "GkXfo59ChoEBQveBAULygQRC84EIQoKEd2VibUKHgQRChYECGFOAZwEAAAAAAAGZEU2bdLlNu4tTq4QVSalmU6yB"
    "bk27i1OrhBZUrmtTrIGTTbuLU6uEH0O2dVOsgdRNu4xTq4QcU7trU6yCAYfsrgAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAVSalmoCrXsYMPQkBEiYREQuAATYCGQ2hyb21lV0GGQ2hyb21lFlSu"
    "a7yuuteBAXPFhxIrCXtvd3aDgQFV7oEBhoVWX1ZQOOCdsIFAuoFAU8CBAVWwkFWxgQFVuYEBVbqBAVW7gQEfQ7Z1"
    "AQAAAAAAAKfngQCjqoEAAIDwAgCdASpAAEAAAAcIhYWImYSIASQQADOB4hMAVZEHuYD+/6tQgKOWgQClANEBAAAQ"
    "CSAAwADCwX+gAER0AKOWgQE+ANEBAAAQCSAAwADCwX+gAER0AKOWgQHZANEBAAAQCSAAwADCwX+gAER0AKOWgQJy"
    "ANEBAAAQCSAAwADCwX+gAER0AKOWgQMLANEBAAAQCSAAwADCwX+gAER0ABxTu2uNu4uzgQC3hveBAfGB1A=="
)


def check(browser, assets, screenshots, mobile):
    prefix, width, height = ("/zl/", 390, 844) if mobile else ("/", 1366, 840)
    page = browser.new_page(viewport={"width": width, "height": height}, is_mobile=mobile,
                            has_touch=mobile, service_workers="block")
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    with tempfile.TemporaryDirectory() as tmp:
        store = ChatgroupStore(Path(tmp) / "test.sqlite3")
        title = "光照与噪点研究"
        token = store.execute("node-a", dict(op="create", title=title, allowed_nodes=["node-b"]))["token"]
        local, peer = uid("a"), uid("a")
        requests = []

        def event(op, node="node-a", **fields):
            return store.execute(node, dict(op=op, room=token, client_id=uid("test"), **fields))

        event("attach", member=local, name="分析师", engine="codex")
        event("attach", "node-b", member=peer, name="分析师", engine="agy")
        event("send", "node-b", text="周五同步进展，先讨论验证方案。")
        state = event("send", text="先对比三组样本，列出待复核的现象。", targets=[local])
        first = state["deliveries"][-1]["id"]
        for action in ("claim", "started", "review"):
            event("ack", event=action, delivery=first, revision=1)
        event("publish", delivery=first, revision=1, text="暗部有明显的亮度偏差，请确认异常采样。", targets=[peer])
        state = event("send", "node-b", text="请整理复核顺序，先看局部高光。", targets=[local])
        current = state["deliveries"][-1]["id"]
        for action in ("claim", "started"):
            event("ack", event=action, delivery=current, revision=1)
        event("space", kind="note", text="今天收集三组固定采样图。")

        def route_only_fixture(route):
            url = urlsplit(route.request.url)
            assert url.netloc == "chatgroup.invalid" and url.path.startswith(prefix), url
            path = url.path[len(prefix):]
            if not path:
                return route.fulfill(path=assets / "index.html")
            if path.startswith("static/dist/"):
                return route.fulfill(path=assets / "dist" / Path(path).name)
            if path == "api/preferences":
                return route.fulfill(json={"theme": "light" if mobile else "dark"})
            if path == "api/snapshot":
                return route.fulfill(json={"items": [
                    dict(work_id="manual", title="手动任务", source_type="manual"),
                    dict(work_id="test", title="私有标题", source_type="codex"),
                ]})
            if path != "api/chatgroup":
                return route.fulfill(status=404, body="")
            cmd = route.request.post_data_json
            requests.append(cmd.copy())
            if cmd["op"] == "attach":
                assert cmd.pop("work_id") == "test"
                cmd.update(member=uid("a"), engine="codex")
            data = store.execute("node-a", cmd)
            if "token" in data:
                data.update(node_autonomy_version=1, node_patrol_version=1, node_media_version=1)
                data["share_url"] = ORIGIN + prefix + "room/" + token
                for d in data["deliveries"]:
                    if d["state"] == "review" and d["target"] == local:
                        d["draft"] = "模拟私有草稿"
            return route.fulfill(json=data)

        def shot(name):
            if screenshots:
                screenshots.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=screenshots / f"{width}-{name}.png")
            for selector in ("body", ".cg-room", ".cg-conversation", ".cg-feed", ".cg-detail", ".cg-directory"):
                el = page.locator(selector)
                if el.is_visible():
                    assert el.evaluate("(el) => el.scrollWidth <= el.clientWidth + 1"), selector

        def click(name):
            page.get_by_role("button", name=name, exact=True).last.click()

        def last(op):
            return next(cmd for cmd in reversed(requests) if cmd["op"] == op)

        page.route("**/*", route_only_fixture)
        page.goto(ORIGIN + prefix + "?chatgroup=")
        page.get_by_label("房间链接或 ID").wait_for()
        shot("directory")
        page.get_by_role("button", name=title).click()
        composer = page.get_by_label("群消息")
        composer.wait_for()
        expect(page).to_have_url(ORIGIN + prefix + "?chatgroup=" + token)
        shot("chat")
        click("纠偏")
        page.get_by_label("纠偏指令").fill("只看高光")
        click("提交纠偏")
        expect(page.locator(".cg-delivery.is-steering")).to_be_visible()
        assert last("control")["revision"] == 1
        for action in ("steered", "review"):
            event("ack", event=action, delivery=current, revision=2)
        click("审核并交接")
        page.get_by_label("公开结果").fill("复核完成，请比对后续图像。")
        page.get_by_label("选择发布附件").set_input_files(dict(
            name="review.txt", mimeType="text/plain", buffer=b"public answer"))
        page.get_by_label("交接对象").select_option(peer)
        click("发布并交接一次")
        expect(page.locator(".cg-delivery.is-review")).to_have_count(0)
        assert last("media_publish")["targets"] == [peer]
        assert last("media_publish")["attachments"][0]["name"] == "review.txt"
        click("预览 review.txt")
        expect(page.get_by_role("dialog", name="附件预览")).to_contain_text("public answer")
        click("关闭预览")
        page.get_by_label("选择群聊附件").set_input_files(dict(
            name="only.txt", mimeType="text/plain", buffer=b"sample"))
        click("发送")
        expect(page.get_by_role("button", name="下载 only.txt")).to_be_visible()
        assert last("media_send")["text"] == "" and last("media_send")["targets"] == []
        page.once("dialog", lambda dialog: dialog.accept())
        click("移除附件 only.txt")
        expect(page.get_by_text("已移除 1 个附件")).to_be_visible()
        # Exercise clipboard and drop handlers with files created entirely in
        # this disposable fixture. Do not access the system clipboard or camera.
        screenshot = page.locator(".cg-compose").screenshot()
        composer.evaluate("""(el, data) => {
            const files = new DataTransfer();
            files.items.add(new File([Uint8Array.from(atob(data), c => c.charCodeAt(0))],
                                     "pasted.png", {type:"image/png"}));
            el.dispatchEvent(new ClipboardEvent("paste", {clipboardData:files, bubbles:true, cancelable:true}));
        }""", base64.b64encode(screenshot).decode())
        expect(page.get_by_text("仅在群内分享，@ 选中 Agent 才会指派")).to_be_visible()
        click("移除 pasted.png")
        composer.evaluate("""(el, data) => {
            const files = new DataTransfer();
            files.items.add(new File([Uint8Array.from(atob(data), c => c.charCodeAt(0))],
                                     "sample.webm", {type:"video/webm"}));
            el.dispatchEvent(new DragEvent("drop", {dataTransfer:files, bubbles:true, cancelable:true}));
        }""", WEBM)
        expect(page.get_by_role("button", name="移除 sample.webm")).to_be_visible()
        pdf = page.pdf()
        page.get_by_label("选择群聊附件").set_input_files(dict(
            name="note.pdf", mimeType="application/pdf", buffer=pdf))
        click("发送")
        click("播放 sample.webm")
        page.wait_for_function("document.querySelector('dialog video')?.videoWidth === 64", timeout=5000)
        click("关闭预览")
        with page.expect_download() as download:
            click("下载 note.pdf")
        assert download.value.path().read_bytes() == pdf
        composer.fill("@分析师 普通文本")
        click("发送")
        expect(composer).to_have_value("")
        assert last("send")["targets"] == []
        click("引用")
        composer.fill("只引用")
        click("发送")
        expect(composer).to_have_value("")
        assert last("send")["quote"] and last("send")["targets"] == []
        page.locator(".cg-message").filter(has_text="复核完成，请比对").first.get_by_text("回复", exact=True).click()
        composer.fill("定向回复")
        click("发送并指派")
        expect(composer).to_have_value("")
        assert last("send")["reply_to"] and last("send")["targets"] == [local]
        for node in ("node-b", "node-a"):
            composer.fill("@分析")
            shot("mentions")
            page.get_by_role("option", name=node).click()
        composer.fill("定向给两位同名成员")
        click("发送并指派")
        expect(composer).to_have_value("")
        assert last("send")["targets"] == [peer, local]
        click("暂停")
        click("恢复并重派")
        expect(page.locator(".cg-delivery.is-paused")).to_have_count(0)
        click("停止")
        expect(page.locator(".cg-delivery.is-stopped")).to_have_count(1)
        click("置顶")
        expect(page.get_by_text("已置顶", exact=True)).to_be_visible()
        click("转任务")
        page.get_by_label("任务负责人").select_option(peer)
        click("保存到群空间")
        click("标为完成")
        expect(page.get_by_text("重新打开", exact=True)).to_be_visible()
        shot("space")
        click("成员 4")
        click("＋ 接入本机 Agent")
        page.get_by_label("选择托管会话").select_option("test")
        page.get_by_label("群内公开名称").fill("新同事")
        click("授权接入此房间")
        expect(page.get_by_text("新同事", exact=True)).to_be_visible()
        assert "私有标题" not in str(requests) and "模拟私有草稿" not in str(requests)
        click("退出")
        click("确认退出此群")
        expect(page.get_by_text("新同事", exact=True)).to_have_count(0)
        click("邀请")
        click("暂停全群派单")
        click("确认暂停派单")
        expect(page.get_by_text("全群派单已暂停", exact=True)).to_be_visible()
        assert last("freeze")["revision"] == 0
        if mobile:
            click("讨论")
        composer.fill("请先讨论，稍后恢复")
        click("发送")
        expect(composer).to_have_value("")
        assert not last("send")["targets"]
        shot("frozen")
        if mobile:
            click("邀请")
        click("解除暂停")
        expect(page.get_by_text("全群派单已暂停", exact=True)).to_have_count(0)
        assert last("freeze")["revision"] == 1
        assert any(d["state"] == "paused" for d in event("state")["deliveries"])
        click("项目")
        click("新建项目")
        page.get_by_label("项目名称").fill("采样复核")
        page.get_by_label("项目目标").fill("确认样本差异")
        click("创建项目")
        project = event("state")["projects"][-1]
        expect(page.get_by_label("项目筛选")).to_have_value(project["id"])
        click("新增任务")
        page.get_by_label("任务内容", exact=True).fill("补充样本")
        page.get_by_label("优先级", exact=True).select_option("high")
        page.get_by_label("截止日期").fill("2025-01-01")
        click("创建任务")
        click("认领")
        click("我负责")
        expect(page.locator(".cg-work-card")).to_have_count(1)
        click("查看详情")
        page.get_by_role("dialog").get_by_label("任务内容").fill("补充三组样本")
        item = event("state")["space"][-1]
        event("task", item=item["id"], revision=item["revision"], note="另一端已提供参数")
        click("基于最新版本继续编辑")
        expect(page.get_by_role("dialog").get_by_label("任务内容")).to_have_value("补充三组样本")
        expect(page.get_by_label("进展或阻塞说明")).to_have_value("另一端已提供参数")
        click("保存更改")
        click("补充三组样本")
        page.get_by_role("dialog").get_by_label("任务状态").select_option("done")
        click("保存更改")
        expect(page.get_by_text("完成 1 / 1", exact=True)).to_be_visible()
        click("项目设置")
        click("归档项目")
        expect(page.get_by_label("快速添加待办")).to_have_count(0)
        click("项目设置")
        click("取消归档")
        expect(page.get_by_label("快速添加待办")).to_be_visible()
        assert not errors, errors
        page.close()
        print(f"PASS {prefix} {width}x{height}")


def check_pair(browser, urls, room, peer, local_ctl, screenshots):
    """Two real UI clients, both constrained to this run's disposable sockets."""
    pages, errors = [], []
    for i, url in enumerate(urls):
        page = browser.new_page(viewport={"width": 390 if i else 1366, "height": 844 if i else 840},
                                is_mobile=bool(i), has_touch=bool(i), service_workers="block")
        page.set_default_timeout(20000)
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.route("**/*", lambda route: route.continue_() if any(
            route.request.url.startswith(u + "/") for u in urls
        ) else route.abort())
        page.goto(url + "/?chatgroup=" + room)
        page.get_by_label("群消息").wait_for()
        pages.append(page)
    desktop, phone = pages

    def click(page, label):
        page.get_by_role("button", name=label, exact=True).last.click()

    def shot(page, name):
        if screenshots:
            screenshots.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=screenshots / f"live-{name}.png")

    composer = phone.get_by_label("群消息")
    composer.fill("@分析")
    phone.get_by_role("option", name="node-a").click()
    composer.fill("请检查计时单位")
    click(phone, "发送并指派")
    phone.get_by_text("引擎处理中", exact=True).wait_for()
    click(phone, "纠偏")
    phone.get_by_label("纠偏指令").fill("仅核对秒")
    click(phone, "提交纠偏")
    desktop.get_by_text("引擎已确认接收纠偏", exact=True).wait_for()
    shot(desktop, "steer")
    click(desktop, "审核并交接")
    assert "仅核对秒" in desktop.get_by_label("公开结果").input_value()
    assert phone.get_by_label("公开结果").count() == 0
    desktop.get_by_label("公开结果").fill("换算值 1.250 秒，麻烦复核。")
    desktop.get_by_label("交接对象").select_option(peer)
    click(desktop, "发布并交接一次")
    click(phone, "审核草稿")
    assert phone.get_by_label("交接对象").count() == 0
    assert "1.250 秒" in phone.get_by_label("公开结果").input_value()
    phone.get_by_label("公开结果").fill("复核通过。")
    click(phone, "发布到群聊")
    desktop.get_by_text("复核通过。", exact=True).wait_for()
    shot(desktop, "result")
    shot(phone, "mobile")

    # Add a third, pull-only participant without giving it a private work_id.
    click(desktop, "＋ 接入本机 Agent")
    click(desktop, "本机助理（隔离 Codex）")
    desktop.get_by_label("允许外部请求自动执行").wait_for()
    click(desktop, "本机助理（ctl 认领）")
    desktop.get_by_label("群内公开名称").fill("记录员")
    desktop.get_by_label("公开专长").fill("归纳, 单位核验")
    click(desktop, "授权接入此房间")
    desktop.get_by_text("记录员", exact=True).wait_for()
    shot(desktop, "members")
    seat = local_ctl("inbox", room)["member"]
    phone.get_by_role("button", name="成员 5").wait_for()
    composer.fill("@归纳")
    phone.get_by_role("option", name="记录员").wait_for()
    composer.fill("")
    click(phone, "会审")
    phone.get_by_label("会审问题").fill("两组原始计时能否直接比较？请指出风险。")
    group = phone.get_by_role("group", name="独立答复")
    for name in ("node-a", "node-b"):
        group.get_by_role("checkbox", name=f"分析师 · {name}").check()
    phone.get_by_label("汇总成员").select_option(seat)
    shot(phone, "round")
    click(phone, "发起会审")
    phone.locator(".cg-round").wait_for()
    click(phone, "讨论")
    for page, text in ((desktop, "先统一单位。"), (phone, "还要核对精度。")):
        click(page, "审核会审草稿")
        assert page.get_by_label("交接对象").count() == 0
        page.get_by_label("公开结果").fill(text)
        click(page, "发布到群聊")
        page.get_by_text(text, exact=True).first.wait_for()
    job, = local_ctl("inbox", room)["jobs"]
    assert all(text in job["prompt"] for text in ("先统一单位。", "还要核对精度。"))
    local_ctl("draft", room, job["delivery"], "本机待审内容", "--revision", str(job["revision"]))
    click(desktop, "审核会审草稿")
    assert desktop.get_by_label("公开结果").input_value() == "本机待审内容"
    desktop.get_by_label("公开结果").fill("先统一单位，并记录两组数据的测量精度。")
    click(desktop, "发布到群聊")
    phone.get_by_role("button", name="会审结论").click()
    phone.locator(".cg-round").get_by_text("已完成", exact=True).wait_for()
    shot(phone, "summary")
    desktop.get_by_role("button", name="会审结论").click()
    desktop.locator(".cg-round").scroll_into_view_if_needed()
    shot(desktop, "summary-desktop")

    # Exercise the board through both BFFs. Storing an owner does not send
    # anything until the task and its public brief have been confirmed.
    for page in (desktop, phone):
        click(page, "项目")
        page.get_by_label("项目筛选").select_option(label="计时结果复核")
        page.get_by_text("完成 1 / 6", exact=True).wait_for()
        assert page.locator(".cg-projects").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    shot(desktop, "board")
    shot(phone, "board-mobile")
    # Capture only this synthetic demo board as an image-sharing fixture.
    board_png = phone.locator(".cg-projects").screenshot()
    click(phone, "我负责")
    assert phone.locator(".cg-work-card").count() == 2
    click(phone, "讨论")
    click(desktop, "复核 1250 ms 的换算结果")
    click(desktop, "派发给 Agent")
    shot(desktop, "dispatch")
    click(desktop, "确认派发")
    desktop.get_by_role("button", name="查看派发消息", exact=False).wait_for()
    click(phone, "审核任务草稿")
    assert phone.get_by_label("交接对象").count() == 0
    phone.get_by_label("公开结果").fill("1250 ÷ 1000 = 1.250 s。")
    click(phone, "发布到群聊")
    desktop.get_by_role("dialog").get_by_text("1250 ÷ 1000 = 1.250 s。", exact=True).wait_for()
    shot(desktop, "accept")
    click(desktop, "验收完成")
    desktop.get_by_text("完成 2 / 6", exact=True).wait_for()
    click(phone, "项目")
    phone.get_by_text("完成 2 / 6", exact=True).wait_for()
    assert not any(t["status"] == "review" for t in local_ctl("board", room)["tasks"] if t["target"] == peer)

    # Give the existing pull-only seat explicit permission. Set the automatic
    # budget to a single estimated turn so the next task cannot start a chain.
    click(desktop, "成员 5")
    click(desktop, "开启自动收件")
    editor = desktop.get_by_role("dialog", name="房间授权")
    editor.get_by_label("讨论模式").select_option("coordinate")
    editor.get_by_label("每次预估费用（分）").fill("5")
    editor.get_by_label("每小时预算（分）").fill("5")
    editor.get_by_label("允许外部请求自动执行").check()
    editor.get_by_label("自动发布结构化结果").check()
    shot(desktop, "coordinator")
    click(desktop, "保存授权")
    editor.wait_for(state="hidden")
    click(phone, "成员 5")
    click(phone, "房间授权")
    editor = phone.get_by_role("dialog", name="房间授权")
    editor.get_by_label("讨论模式").select_option("follow")
    editor.get_by_label("关注关键词").fill("采样")
    editor.get_by_label("自动发布结构化结果").check()
    editor.get_by_label("接收统筹自动派单").check()
    editor.get_by_label("允许申请开发任务").check()
    assert editor.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    shot(phone, "permissions-mobile")
    click(phone, "保存授权")
    editor.wait_for(state="hidden")
    click(phone, "讨论")
    composer.fill("采样间隔应该如何比较？")
    click(phone, "发送")
    for page in (phone, desktop):
        page.get_by_text("统筹建议 ·", exact=False).first.wait_for()
    shot(desktop, "follow")
    shot(phone, "follow-mobile")
    state = local_ctl("space", room, "task", "模拟开发验证", "--to", peer)
    assert len(state["deliveries"]) == 8 and state["deliveries"][-1]["target"] == seat
    click(desktop, "项目")
    desktop.get_by_label("项目筛选").select_option(label="未归类")
    click(desktop, "模拟开发验证")
    click(desktop, "派发给 Agent")
    desktop.get_by_label("申请开发任务", exact=True).check()
    click(desktop, "确认申请开发")
    click(phone, "检查开发请求")
    approve = phone.get_by_role("button", name="批准本次开发")
    expect(approve).to_be_enabled()
    approve.scroll_into_view_if_needed()
    assert "demo-project-" not in desktop.locator("body").inner_text()
    shot(phone, "approval-mobile")
    approve.click()
    click(phone, "审核任务草稿")
    assert "模拟开发验证完毕" in phone.get_by_label("公开结果").input_value()
    phone.get_by_label("公开结果").fill("已核对开发草稿。")
    click(phone, "发布到群聊")
    desktop.get_by_role("dialog").get_by_text("已核对开发草稿。", exact=True).wait_for()
    click(desktop, "验收完成")
    desktop.get_by_text("完成 1 / 1", exact=True).wait_for()
    click(desktop, "成员 5")
    click(desktop, "房间授权")
    editor = desktop.get_by_role("dialog", name="房间授权")
    editor.get_by_label("开启周期巡检").check()
    expect(editor.get_by_label("巡检间隔（分钟）")).to_have_value("15")
    editor.get_by_label("允许统筹自动派单").check()
    editor.get_by_label("发言间隔（秒）").fill("10")
    editor.get_by_label("每小时预算（分）").fill("10")
    shot(desktop, "patrol-policy")
    click(desktop, "保存授权")
    editor.wait_for(state="hidden")
    local_ctl("space", room, "task", "检查下一组计时样本", "--to", peer)
    click(desktop, "立即巡检")
    expect(desktop.locator(".cg-patrol [role=status]")).to_contain_text("派发 1 项讨论任务")
    for page in (phone, desktop):
        page.get_by_text("统筹派单 · 记录员", exact=True).last.wait_for()
    shot(desktop, "patrol")
    shot(phone, "patrol-mobile")
    click(desktop, "立即巡检")
    expect(desktop.locator(".cg-patrol [role=status]")).to_contain_text("余额不足")
    expect(desktop.locator(".cg-delivery").filter(has_text="统筹派单 · 记录员")).to_contain_text("已发布", timeout=18000)
    # Send a board screenshot and a CSV together. Only the image may reach the engine.
    composer.fill("@分析")
    phone.get_by_role("option", name="node-b").click()
    composer.fill("请核对看板上的计时任务。")
    phone.get_by_label("选择群聊附件").set_input_files([
        dict(name="计时看板.png", mimeType="image/png", buffer=board_png),
        dict(name="样本.csv", mimeType="text/csv", buffer=b"sample,ms\nA,1250\n"),
    ])
    shot(phone, "attachments")
    click(phone, "发送并指派")
    for page in (desktop, phone):
        page.locator(".cg-media-thumbnail img").last.wait_for()
        page.get_by_text("已向引擎提交 1 张图片", exact=False).wait_for()
        assert page.locator(".cg-feed").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    click(desktop, "查看原图 计时看板.png")
    expect(desktop.get_by_role("dialog", name="附件预览").locator("img")).to_be_visible()
    shot(desktop, "photo")
    click(desktop, "关闭预览")
    click(desktop, "预览 样本.csv")
    expect(desktop.get_by_role("dialog", name="附件预览")).to_contain_text("A,1250")
    click(desktop, "关闭预览")
    with desktop.expect_download() as download:
        click(desktop, "下载 计时看板.png")
    assert download.value.path().read_bytes() == board_png
    desktop.get_by_text("模拟引擎收到 1 张图片。", exact=True).last.wait_for()
    shot(desktop, "media")
    shot(phone, "media-mobile")
    # The node-a managed agent still uses manual review. Allow a separate
    # isolated reviewer to release just one new answer requested by node-b.
    account = desktop.locator(".cg-person").filter(has_text="分析师").filter(has_text="node-a")
    account.get_by_role("button", name="审批设置").click()
    modal = desktop.get_by_role("dialog", name="审批设置")
    modal.get_by_label("公开结果", exact=True).select_option("assistant")
    modal.get_by_label("允许来源 node-b", exact=True).check()
    modal.get_by_label("审批额度（次）").fill("1")
    click(desktop, "保存审批设置")
    modal.wait_for(state="hidden")
    composer.fill("@分析")
    phone.get_by_role("option", name="node-a").click()
    composer.fill("请给出统一计时单位的建议")
    click(phone, "发送并指派")
    desktop.get_by_text("本机审批 · 助理已审核发布", exact=True).wait_for(timeout=30000)
    expect(phone.locator(".cg-delivery").last).to_contain_text("已发布")
    assert "本机审批" not in phone.locator(".cg-delivery").last.inner_text()
    account.get_by_role("button", name="审批设置").click()
    modal.locator("summary").click()
    expect(modal).to_contain_text("审批额度已用完")
    shot(desktop, "approvals")
    click(desktop, "收回审批")
    modal.wait_for(state="hidden")
    assert not errors, errors


def run_browser(args, pair=None):
    with sync_playwright() as pw:
        chrome = pw.chromium.launch(channel=args.channel)
        try:
            if pair:
                check_pair(chrome, *pair, args.screenshots)
            else:
                for phone in (False, True):
                    check(chrome, args.assets, args.screenshots, phone)
        finally:
            chrome.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, default=ROOT / "web")
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--channel")
    parser.add_argument("--pair", action="store_true", help="drive two loopback demo nodes using web/ and verify ctl")
    args = parser.parse_args()
    if args.pair:
        from scripts import demo_chatgroup

        async def verify(a, b, token):
            state = await demo_chatgroup.call(b, "state", token)
            peer = next(m["id"] for m in state["members"] if m.get("work_id") == "work-b")
            urls = [str(c.base_url).rstrip("/") for c in (a, b)]
            loop = asyncio.get_running_loop()

            def local_ctl(*command):
                task = asyncio.run_coroutine_threadsafe(demo_chatgroup.ctl(a, *command), loop)
                return task.result(timeout=15)

            await asyncio.to_thread(run_browser, args, (urls, token, peer, local_ctl))
            final = await demo_chatgroup.ctl(a, "status", token)
            assert [d["state"] for d in final["deliveries"]] == ["done"] * 12
            assert [d["turn"] for d in final["deliveries"] if d.get("proactive")] == [1, 2]
            assert final["deliveries"][-4]["development"]
            assert final["deliveries"][-3]["dispatched_by"] and final["deliveries"][-3]["target"] == peer
            assert final["deliveries"][-2]["vision_submitted"] and final["deliveries"][-2]["attachment_count"] == 2
            assert final["deliveries"][-1]["published_via"] == "assistant"
            assert final["rounds"][0]["state"] == "done"
            assert "本机待审内容" not in str(final)
            print("PASS desktop/mobile, inbox upgrade, review, development, patrol, budget, media and delegated approval")

        demo_chatgroup.start(verify=verify, delay=6)
    else:
        run_browser(args)
