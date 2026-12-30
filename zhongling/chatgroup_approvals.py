"""Owner-issued, local-only exceptions to a member's normal approval gates.

The room ledger owns delivery versions. This node owns the grant, usage ledger,
reviewer attempt and directory pin. Losing either side leaves work for a human.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time

from fastapi import HTTPException

from .chatgroup_common import TERMINAL, field, require, uid
from .chatgroup_reviewer import accepted, review_prompt

STAGES = ("requests", "results", "development")


def _validate(rules, b, mid, state):
    policy = b.get("policy") or {}
    require(isinstance(rules, dict) and not set(rules).difference(
        STAGES, {"minutes", "limit", "sources", "project_id"}), "审批规则字段无效")
    require(all(rules.get(k) in ("manual", "auto", "assistant") for k in STAGES)
            and any(rules[k] != "manual" for k in STAGES), "请选择审批方式，撤销请使用收回审批")
    for key, ceiling in (("minutes", 1440), ("limit", 100)):
        require(type(rules.get(key)) is int and 1 <= rules[key] <= ceiling, "审批时限或次数无效")
    sources = rules.get("sources")
    allowed = {m["id"] for m in state["members"] if m["active"] and m["id"] != mid}
    require(isinstance(sources, list) and len(sources) <= 16 and all(
        isinstance(s, str) and s in allowed for s in sources) and len(set(sources)) == len(sources),
        "请选择不同的有效来源成员，不能包含本人")
    if rules["requests"] != "manual" or rules["results"] != "manual":
        require(sources, "请明确选择至少一位来源成员")
    if rules["requests"] != "manual":
        require(b["engine"] != "codex" or (b.get("assistant") and not policy.get("trust_remote")),
                "该成员已自动接收外部讨论，请先核对房间授权")
    if rules["results"] != "manual":
        require(not b["auto_publish"], "请先在房间授权中关闭自动发布")
    if rules["development"] != "manual":
        require(b["engine"] == "codex" and not b.get("assistant") and policy.get("allow_development"),
                "需先为本机托管 Codex 开放开发申请", 403)
        require(any(p["id"] == rules.get("project_id") and not p["archived"] and p["author"] == state["me"]
                    for p in state["projects"]), "请选择本机主人创建且未归档的项目")
    else:
        require("project_id" not in rules, "项目范围仅用于开发审批")


def _reason(book, b, state):
    if not book.get("rules"):
        return "审批已收回" if book else ""
    if b.get("leaving") or b.get("pending_policy") or book["policy_revision"] != b.get("policy_revision", 0):
        return "房间授权已变化，需重新设置"
    if state.get("approval_version") != 1 or state.get("frozen") or state.get("freeze_revision") != book["freeze_revision"]:
        return "派单已暂停或房间版本已变化，需重新设置"
    if time.time() >= book["expires"]:
        return "审批已到期"
    return ""


def _eligible(book, d):
    if d["id"] in book["excluded"] or any(d.get(k) for k in (
            "manual_upgrade", "attachment_count", "proactive", "dispatched_by", "round_id")):
        return False
    if d["sender"] != d["director"] or not (d["revision"] == 1 or (
            d["revision"] == 2 and d.get("initial_approval"))):
        return False
    if d.get("development"):
        return book.get("tickets", {}).get(d["id"]) == _fingerprint(d)
    return d["sender"] in book["rules"]["sources"]


def _fingerprint(d, candidate=""):
    data = [d["id"], d["target"], d["sender"], d["director"], d.get("task_id"),
            d["instruction"], d.get("task_brief", {}).get("note", ""), candidate]
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()


def _finish(book, outcome, detail):
    book.pop("pending", None)
    book["log"][0].update(outcome=outcome, detail=detail)


class Approvals:
    def __init__(self, node):
        self.node = node

    async def configure(self, cmd):
        mid = field(cmd.get("member"), 48)
        node = self.node
        async with node._seat_lock(mid):
            b = node.bindings.get(mid)
            require(b and b["room"] == cmd["room"] and not b.get("leaving"), "只能设置本机成员的审批", 403)
            old = b.get("approvals", {})
            require(type(cmd.get("revision")) is int and cmd["revision"] == old.get("revision", 0)
                    and type(cmd.get("policy_revision")) is int
                    and cmd["policy_revision"] == b.get("policy_revision", 0), "审批或授权已更新，请刷新核对", 409)
            require("rules" in cmd, "请明确设置或收回审批")
            rules = cmd["rules"]
            book = dict(revision=cmd["revision"] + 1, policy_revision=cmd["policy_revision"],
                        rules=rules, used=0, expires=0, log=old.get("log", []))
            if rules is not None:
                state = await node._v2_state(b["room"])
                member = next((m for m in state["members"] if m["id"] == mid and m["active"]
                               and m["node_id"] == state.get("node_id", node.node)), None)
                require(state.get("approval_version") == 1 and not state["frozen"], "请更新中继或解除暂停", 409)
                require(member and b["engine"] != "inbox" and not b.get("pending_policy")
                        and node._matches(b, member, b), "请先核对本机成员和房间授权", 409)
                _validate(rules, b, mid, state)
                if any(rules[k] == "assistant" for k in STAGES):
                    require(await node._assistant_available(), "本机隔离助理不可用", 409)
                if rules["development"] != "manual":
                    cwd = await node._approval_workspace(b)
                    require(cwd == cmd.get("expected_cwd"), "请重新核对工作目录", 409)
                    book.update(cwd=cwd, tickets={})
                book.update(freeze_revision=state["freeze_revision"], expires=int(time.time()) + 60 * rules["minutes"],
                            excluded=[d["id"] for d in state["deliveries"] if d["target"] == mid
                                      and d["state"] not in TERMINAL])
            pending = old.get("pending")
            if pending:
                _finish(old, "manual", "审批设置已更改，旧判断作废")
            # Revoke locally even when the relay is unavailable.
            b["approvals"] = book
            node._save()
            node.wakeup.set()
            if pending:
                await self._cancel(pending)
            return state if rules is not None else await node._v2_state(b["room"])

    @staticmethod
    def decorate(b, m, state):
        book = b.get("approvals", {})
        reason = _reason(book, b, state)
        if book.get("rules") and not reason and book["used"] >= book["rules"]["limit"] and not book.get("pending"):
            reason = "审批额度已用完"
        log = book.get("log", [])
        m["approvals"] = dict(revision=book.get("revision", 0), rules=book.get("rules"),
                              active=bool(book.get("rules") and not reason), detail=reason,
                              expires=book.get("expires", 0), used=book.get("used", 0), log=log)
        for d in state["deliveries"]:
            if d["target"] != m["id"]:
                continue
            entry = next((e for e in log if e["delivery"] == d["id"] and (
                e["revision"] == d["revision"] or (e["outcome"] == "approved" and
                e["stage"] != "results" and e["revision"] + 1 == d["revision"]))), None)
            if entry:
                d["approval_note"] = entry["detail"]

    def remember_dispatch(self, cmd, before, after):
        """Only an actual local owner dispatch may receive a development exception."""
        item = next((t for t in before["space"] if t["id"] == cmd["item"] and t["kind"] == "task"), None)
        if not item or item["execution"] or item["revision"] != cmd.get("revision"):
            return
        b = self.node.bindings.get(item["target"], {})
        book = b.get("approvals", {})
        if (b.get("room") != cmd["room"] or not book.get("cwd") or _reason(book, b, after)
                or item["project_id"] != book["rules"]["project_id"] or item["author"] != before["me"]
                or len(item["history"]) != item["revision"] or not item["history"]
                or any(e["by"] != before["me"] for e in item["history"])
                or not any(p["id"] == item["project_id"] and not p["archived"] and p["author"] == before["me"]
                           for p in before["projects"])):
            return
        task = next((t for t in after["space"] if t["id"] == item["id"]), None)
        if not task or task["revision"] != item["revision"] + 1 or not task["execution"]:
            return
        d = next((v for v in after["deliveries"] if v["id"] == task["execution"]["delivery"]), None)
        if (d and d.get("development") and d["state"] == "approval" and d["revision"] == 1
                and d["sender"] == d["director"] == before["me"] and d["target"] == item["target"]
                and d["task_id"] == item["id"] and d["instruction"] == item["text"]
                and d["task_brief"]["note"] == item["note"]):
            book["tickets"][d["id"]] = _fingerprint(d)
            self.node._save()

    @staticmethod
    def wants_result(b, d, state):
        book = b.get("approvals", {})
        return (not d.get("development") and not b["auto_publish"] and bool(book.get("rules"))
                and not _reason(book, b, state) and book["rules"]["results"] != "manual"
                and book["used"] < book["rules"]["limit"] and _eligible(book, d))

    @staticmethod
    def can_claim(b, d, state):
        book = b.get("approvals", {})
        return (book.get("rules") and not _reason(book, b, state) and _eligible(book, d)
                and book.get("permits", {}).get(d["id"]) == [d["revision"], _fingerprint(d)])

    async def _cancel(self, pending):
        if self.node.assistant:
            try:
                await self.node.assistant.turn(dict(op="cancel", **pending["turn"]))
            except Exception:
                pass  # The owner already fenced this turn locally.

    async def discard(self, b):
        book = b.get("approvals", {})
        pending = book.get("pending")
        if pending:
            _finish(book, "manual", "投递或审批授权已变更，本轮判断已作废")
            self.node._save()
            await self._cancel(pending)

    @staticmethod
    def _subject(b, d, book):
        from .chatgroup_node import publication

        if d["state"] == "approval" and d["revision"] == 1:
            return ("development" if d.get("development") else "requests"), ""
        if d["state"] != "review" or d.get("development") or b["auto_publish"]:
            return None, ""
        run = b["runs"].get(d["id"], {})
        if (run.get("approval_revision") != book["revision"] or run.get("revision") != d["revision"]
                or not run.get("draft") or not run.get("marker")):
            return None, ""
        # Never share a raw private draft with a reviewer. Reject any handoff,
        # even for a first turn. The owner can still approve one by hand.
        public = publication(run["draft"], run["marker"], {"members": []}, d)
        return "results", public["text"] if public and not public["targets"] else ""

    async def tick(self, mid, b, jobs, state):
        book = b.get("approvals", {})
        if not book.get("rules") or _reason(book, b, state):
            await self.discard(b)
            return
        pending = book.get("pending")
        if pending:
            d = jobs.get(pending["delivery"])
            if d and _eligible(book, d) and d["revision"] == pending["turn"]["revision"]:
                stage, candidate = self._subject(b, d, book)
                if stage == pending["stage"] and _fingerprint(d, candidate) == pending["subject"]:
                    await self._decide(mid, b, d, state, stage, candidate, pending)
                    return
            await self.discard(b)
            return
        if book["used"] >= book["rules"]["limit"]:
            return
        for d in jobs.values():
            if not _eligible(book, d):
                continue
            stage, candidate = self._subject(b, d, book)
            if not stage or book["rules"][stage] == "manual" or any(
                    e["delivery"] == d["id"] and e["stage"] == stage for e in book["log"]):
                continue
            await self._decide(mid, b, d, state, stage, candidate, None)
            return

    async def _decide(self, mid, b, d, state, stage, candidate, pending):
        from .chatgroup_node import grant_for

        node, book = self.node, b["approvals"]
        mode = book["rules"][stage]
        if not pending:
            book["used"] += 1
            book["log"] = [dict(at=int(time.time()), delivery=d["id"], revision=d["revision"], stage=stage,
                                mode=mode, outcome="pending", detail="助理审核中" if mode == "assistant" else "正在审批"),
                           *book["log"][:99]]
        try:
            if stage == "results" and not candidate:
                _finish(book, "manual", "未得到可直接公开的纯文字结果，请人工审核")
                return
            if mode == "assistant":
                if not await node._assistant_available():
                    _finish(book, "manual", "审批助理不可用，请人工处理")
                    return
                if pending:
                    response = await node.assistant.turn(dict(op="status", **pending["turn"]))
                else:
                    pending = book["pending"] = dict(delivery=d["id"], stage=stage, marker=secrets.token_hex(16),
                        subject=_fingerprint(d, candidate), turn=dict(work_id="review-" + mid, turn_key=uid("judge"),
                                                                    expected_engine="codex", revision=d["revision"]))
                    node._save()  # On restart query this attempt only. Never re-submit an uncertain review.
                    prompt = review_prompt(stage, d["instruction"], d.get("task_brief", {}).get("note", ""),
                                           candidate, pending["marker"])
                    response = await node.assistant.turn(dict(op="start", prompt=prompt, **pending["turn"]))
                    if response["state"] == "busy":
                        book.pop("pending")
                        book["used"] -= 1
                        book["log"].pop(0)
                        return
                if response["state"] == "running":
                    return
                if (response["state"] != "done" or response.get("revision") != d["revision"]
                        or not accepted(response.get("text"), pending["marker"])):
                    _finish(book, "manual", "助理未明确通过，保留人工审批")
                    return
            if stage == "development":
                require(await node._approval_workspace(b) == book["cwd"], "工作目录已变化", 409)
            if _reason(book, b, state) or d["expires"] <= time.time():
                _finish(book, "manual", "授权或投递已失效，请人工处理")
                return
            if stage != "results":
                book.setdefault("permits", {})[d["id"]] = [d["revision"] + 1, _fingerprint(d)]
                if stage == "development":
                    b.setdefault("grants", {})[d["id"]] = grant_for(d, book["cwd"], d["revision"] + 1)
            # Only a typed, versioned operation reaches the relay. Never include
            # the reviewer's answer, local scope, candidate wrapper or directory.
            _finish(book, "manual", "审批回执待核对，未自动重试")
            node._save()
            await node._relay(dict(op="delegate", room=b["room"], delivery=d["id"], revision=d["revision"],
                                   stage=stage, mode=mode, freeze_revision=book["freeze_revision"],
                                   policy_revision=book["policy_revision"], text=candidate))
            actor = "助理" if mode == "assistant" else "规则"
            _finish(book, "approved", actor + ("已审核发布" if stage == "results" else "已批准本次执行"))
        except Exception:
            _finish(book, "manual", "审批未确认，请核对最新状态后人工处理")
        finally:
            node._save()
