"""Exercise local room approvals in an offline browser against the built UI.

    python scripts/check_chatgroup_approvals_ui.py --channel chrome --screenshots .venv/ui-v2

No Swarmunity processes or data are used. The fixture serves only in-memory
room states, index.html and the compiled frontend under a reserved hostname.
"""
from __future__ import annotations

import argparse
from pathlib import Path
from time import time
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://chatgroup.invalid"
TOKEN = "g_" + "1" * 24
DIRECTORY = "/demo/projects/materials"
ME, PEER = "h_alpha", "h_beta"
WRITER, DEVELOPER = "a_writer", "a_developer"


def room_fixture():
    def local(member, name, engine, **kwargs):
        return dict(id=member, name=name, kind="agent", engine=engine, node_id="alpha",
                    availability="online", policy_revision=7, auto_publish=False,
                    approvals=dict(revision=2, active=False, detail="按原有方式审批",
                                   rules=None, expires=0, used=0, log=[]), **kwargs)

    now = int(time())
    return dict(
        title="材料实验室", node_id="alpha", host_node_id="alpha", me=ME, token=TOKEN,
        autonomy_version=1, node_autonomy_version=1, approval_version=1,
        node_approval_version=1, assistant_available=True, space=[], rounds=[],
        members=[
            dict(id=ME, kind="human", name="林舟", node_id="alpha"),
            dict(id=PEER, kind="human", name="小夏", node_id="beta"),
            local(WRITER, "实验记录员", "agy"),
            local(DEVELOPER, "开发助手", "codex", policy={"allow_development": True},
                  local_cwd=DIRECTORY),
            dict(id="a_mail", name="待认领助理", kind="agent", role="assistant",
                 node_id="alpha", engine="inbox"),
            dict(id="a_peer", name="数据复核", kind="agent", node_id="beta", engine="codex"),
        ],
        projects=[
            dict(id="p_sample", name="样本整理", author=ME),
            dict(id="p_other", name="其他节点项目", author=PEER),
            dict(id="p_archive", name="历史项目", author=ME, archived=True),
        ],
        messages=[dict(id="m_one", ts=now, text="请核对表格中的三组数据。", author=PEER,
                       targets=[WRITER])],
        deliveries=[dict(id="d_one", target=WRITER, director=PEER, message_id="m_one",
                         state="approval", revision=1, detail="等待节点所有者批准", can_approve=True,
                         approval_note="已有投递仍需手动确认")],
    )


def check(browser, assets, screenshots, mobile):
    prefix, width, height, device = ("/zl/", 390, 844, "mobile") if mobile else ("/", 1366, 840, "desktop")
    context = browser.new_context(viewport={"width": width, "height": height},
                                  is_mobile=mobile, has_touch=mobile, service_workers="block",
                                  offline=True, locale="zh-CN")
    errors, requests = [], []
    room = room_fixture()

    def route_fixture(route):
        req = route.request
        url = urlsplit(req.url)
        if url.scheme != "https" or url.netloc != "chatgroup.invalid" or not url.path.startswith(prefix):
            errors.append("Unexpected request outside the offline fixture")
            return route.abort()
        path = url.path[len(prefix):]
        if path == "":
            return route.fulfill(path=assets / "index.html")
        if path.startswith("static/dist/"):
            return route.fulfill(path=assets / "dist" / Path(path).name)
        if path == "api/preferences":
            return route.fulfill(json={"theme": "light" if mobile else "dark"})
        if path != "api/chatgroup":
            return route.fulfill(status=404, body="")
        data = req.post_data_json
        assert data["room"] == TOKEN
        if data["op"] == "approvals":
            requests.append(data)
            member = next(m for m in room["members"] if m["id"] == data["member"])
            value = member["approvals"]
            assert data["revision"] == value["revision"] and data["policy_revision"] == member["policy_revision"]
            rules = data["rules"]
            value.update(rules=rules, revision=value["revision"] + 1, active=bool(rules),
                         detail="已收回审批" if not rules else "仅处理新投递",
                         used=0, expires=int(time()) + rules["minutes"] * 60 if rules else 0)
        else:
            assert data["op"] == "state", data["op"]
        return route.fulfill(json=room)

    context.route("**/*", route_fixture)
    page = context.new_page()
    page.set_default_timeout(6000)
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    dialog = page.get_by_role("dialog", name="审批设置")
    save = dialog.get_by_role("button", name="保存审批设置")

    def members():
        if mobile:
            page.get_by_role("button", name="成员 6").click()
        expect(page.locator(".cg-person")).to_have_count(6)

    def card(name):
        return page.locator(".cg-person").filter(has_text=name)

    def edit(name):
        card(name).get_by_role("button", name="审批设置", exact=True).click()
        expect(dialog).to_be_visible()

    def fit():
        for selector in ("body", ".cg-room", ".cg-detail", ".cg-approval", ".cg-approval form",
                         ".cg-approval .cg-fields", ".cg-approval .cg-candidates", ".cg-approval footer"):
            element = page.locator(selector)
            if element.is_visible():
                assert element.evaluate("(el) => el.scrollWidth <= el.clientWidth + 1"), (device, selector)

    try:
        page.goto(ORIGIN + prefix + "?chatgroup=" + TOKEN)
        expect(page.get_by_text("本机审批 · 已有投递仍需手动确认")).to_be_visible()
        members()
        expect(page.get_by_role("button", name="审批设置", exact=True)).to_have_count(2)
        for name in ("待认领助理", "数据复核"):
            expect(card(name).get_by_role("button", name="审批设置")).to_have_count(0)

        edit("实验记录员")
        expect(save).to_be_disabled()
        dialog.get_by_label("外部讨论请求").select_option("assistant")
        dialog.get_by_label("公开结果").select_option("auto")
        expect(dialog.get_by_label("开发请求")).to_be_disabled()
        expect(save).to_be_disabled()
        sources = dialog.get_by_role("group", name="允许来源")
        expect(sources.get_by_role("checkbox")).to_have_count(5)
        expect(sources.get_by_text("实验记录员")).to_have_count(0)
        sources.get_by_label("允许来源 小夏").check()
        sources.get_by_label("允许来源 林舟").check()
        sources.get_by_label("允许来源 数据复核").check()
        minutes = dialog.get_by_label("有效期（分钟）")
        limit = dialog.get_by_label("审批额度（次）")
        for field, bad, good in ((minutes, "1441", "45"), (limit, "101", "6")):
            field.fill(bad)
            save.click()
            assert not field.evaluate("el => el.checkValidity()") and not requests
            field.fill(good)
        fit()
        if screenshots:
            screenshots.mkdir(parents=True, exist_ok=True)
            dialog.evaluate("el => el.scrollTop = 0")
            page.screenshot(path=screenshots / f"approvals-{device}.png")
        save.click()
        expect(dialog).to_have_count(0)
        assert requests[-1] == dict(op="approvals", room=TOKEN, member=WRITER, revision=2, policy_revision=7,
                                    rules=dict(requests="assistant", results="auto", development="manual",
                                               minutes=45, limit=6, sources=[PEER, ME, "a_peer"]))
        expect(card("实验记录员")).to_contain_text("已用 0 / 6 次")

        # Simulate a local audit entry from a later poll, independent of the service.
        status = next(m for m in room["members"] if m["id"] == WRITER)["approvals"]
        status.update(used=1, log=[dict(at=int(time()), delivery="d_one", revision=1,
                                        stage="requests", mode="assistant", outcome="manual",
                                        detail="请人工核对来源")])
        page.reload()
        members()
        expect(card("实验记录员")).to_contain_text("已用 1 / 6 次")
        edit("实验记录员")
        expect(sources.get_by_label("允许来源 小夏")).to_be_checked()
        dialog.get_by_text("审批记录", exact=False).click()
        expect(dialog.get_by_text("请人工核对来源", exact=False)).to_be_visible()
        dialog.get_by_role("button", name="查看投递 ↗").click()
        expect(page.locator("#delivery-d_one")).to_be_visible()
        if mobile:
            members()

        edit("开发助手")
        expect(dialog.get_by_label("外部讨论请求")).to_be_disabled()
        dialog.get_by_label("开发请求").select_option("auto")
        project = dialog.get_by_label("开发项目")
        expect(project.locator("option")).to_have_count(2)
        project.select_option("p_sample")
        expect(save).to_be_disabled()
        expect(dialog.locator("code")).to_have_text(DIRECTORY)
        confirmation = dialog.get_by_label("我已核对工作目录并接受写入风险")
        confirmation.check()
        expect(save).to_be_enabled()
        fit()
        save.click()
        expect(dialog).to_have_count(0)
        assert requests[-1]["member"] == DEVELOPER and requests[-1]["expected_cwd"] == DIRECTORY
        assert requests[-1]["rules"]["project_id"] == "p_sample"
        assert requests[-1]["rules"]["sources"] == [] and requests[-1]["rules"]["development"] == "auto"

        # Existing approval of one path must never carry over to a changed workspace.
        edit("开发助手")
        expect(confirmation).not_to_be_checked()
        confirmation.check()
        expect(save).to_be_enabled()
        developer = next(m for m in room["members"] if m["id"] == DEVELOPER)
        developer["local_cwd"] = "/demo/projects/replacement"
        expect(confirmation).to_be_disabled()
        expect(save).to_be_disabled()
        expect(dialog.locator("code")).to_have_text(DIRECTORY)
        dialog.get_by_role("button", name="关闭", exact=True).click()

        room["frozen"] = True
        page.reload()
        members()
        edit("实验记录员")
        expect(save).to_be_disabled()
        dialog.get_by_role("button", name="收回审批").click()
        expect(dialog).to_have_count(0)
        assert requests[-1] == dict(op="approvals", room=TOKEN, member=WRITER, revision=3, policy_revision=7,
                                    rules=None)
        expect(card("实验记录员")).to_contain_text("已收回审批")
        fit()

        room.update(frozen=False, assistant_available=False)
        page.reload()
        members()
        edit("实验记录员")
        for field in ("外部讨论请求", "公开结果"):
            options = dialog.get_by_label(field)
            expect(options.locator('option[value="assistant"]')).to_be_disabled()
            expect(options.locator('option[value="auto"]')).to_be_enabled()
        dialog.get_by_role("button", name="关闭", exact=True).click()

        for key in ("approval_version", "node_approval_version"):
            room[key] = 0
            page.reload()
            members()
            expect(page.get_by_role("button", name="审批设置", exact=True)).to_have_count(0)
            expect(page.get_by_text("本机审批 · 已有投递仍需手动确认")).to_have_count(0)
            room[key] = 1
        assert len(requests) == 3 and not errors, errors
        print("PASS", device, prefix, "sources, limits, local log, workspace consent, frozen revoke, compatibility")
    finally:
        context.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, default=ROOT / "web")
    parser.add_argument("--channel")
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.channel, args=["--disable-background-networking"])
        try:
            for phone in (False, True):
                check(browser, args.assets, args.screenshots, phone)
        finally:
            browser.close()
