"""Public room ledger. Only typed room events belong here, never a managed transcript.

Each operation is a single transaction. A receipt and its message commit together.
The relay knows opaque participant ids; only their owning node can resolve work ids.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from fastapi import HTTPException

from . import chatgroup_media as media
from .a2a_proto import normalize_node_address, normalize_node_address_list
from .chatgroup_common import TERMINAL, field, require, uid
from .chatgroup_patrol import Patrol
from .chatgroup_policy import Discussion, normalize_policy
from .chatgroup_projects import ProjectBoard

TOKEN = re.compile(r"cg_[0-9a-f]{24}")
ENGINES = {"codex", "agy", "kiro", "opencode"}
LIVE = {"running", "steering"}
QUEUED = "排队中，等待所属节点接收"
PENDING = "外部请求，等待 Agent 所有者确认"
DEVELOPMENT = "开发任务，等待所属节点所有者确认本次工作区写入"
UPGRADED = "旧收件箱任务，等待用户逐条确认是否运行"
DEFAULT_TTL = 3600
MAX_PENDING = 80
ROUND_END = {"done", "stopped", "expired"}


def identifiers(values, limit=16):
    require(isinstance(values, list) and len(values) <= limit and all(
        isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_.@-]{1,160}", v) for v in values
    ), "成员或节点列表无效")
    return list(dict.fromkeys(values))


def node_address(value):
    try:
        return normalize_node_address(value)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


def node_addresses(values, limit=64):
    try:
        return normalize_node_address_list(values, limit=limit)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


def skills(values):
    require(isinstance(values, list) and len(values) <= 6, "最多填写六项公开专长")
    return list(dict.fromkeys(field(v, 18, "专长") for v in values))


def _public(room):
    return {key: room[key] for key in ("token", "host_node_id", "title")}


def _change(d, state, detail):
    if state not in ("review", "done"):
        d.pop("vision_submitted", None)
    d.update(state=state, detail=detail)


def _retire(room, member_id):
    room["members"][member_id]["active"] = False
    room.get("patrol_schedule", {}).pop(member_id, None)
    for d in room["deliveries"]:
        if d["state"] not in TERMINAL and member_id in (
                d["target"], d["sender"], d["director"], d.get("root_author")):
            d["revision"] += 1
            _change(d, "stopped", "成员退出或授权已撤销，投递已作废")


def _expire(room, now):
    changed = False
    for d in room["deliveries"]:
        if d["state"] not in TERMINAL and d["expires"] <= now:
            d["revision"] += 1
            _change(d, "expired", "已过期，请重新指派")
            changed = True
    return changed


def _trim(room):
    # Keep referenced prompts while their deliveries are live.
    rounds = room.get("rounds", [])
    room.setdefault("rounds", [])[:] = [r for i, r in enumerate(rounds)
                                        if i >= len(rounds) - 24 or r["state"] not in ROUND_END]
    retained = {r["id"] for r in room["rounds"]}
    deliveries = room["deliveries"]
    room["deliveries"] = [d for i, d in enumerate(deliveries)
                          if i >= len(deliveries) - 180 or d["state"] not in TERMINAL or d.get("round_id") in retained]
    needed = {d["message_id"] for d in room["deliveries"]}
    needed.update(d["root_message_id"] for d in room["deliveries"] if d.get("proactive"))
    needed.update(d["result_id"] for d in room["deliveries"] if d.get("result_id"))
    needed.update(s["message_id"] for s in room["space"] if s["message_id"])
    for item in room["space"]:
        if item.get("execution"):
            needed.update((item["execution"]["message_id"], item["execution"]["result_id"]))
    messages = room["messages"]
    needed.update(ref for m in messages if m["id"] in needed for ref in (m["quote"], m["reply_to"]))
    room["messages"] = [msg for i, msg in enumerate(messages)
                        if i >= len(messages) - 240 or msg["id"] in needed]


class Room:
    """An authenticated node's view of one isolated room."""

    def __init__(self, room, node, now):
        self.room, self.node, self.now = room, node, now
        self.me = "h_" + node
        self.host = node == room["host_node_id"]
        require(self.host or node in room["allowed_nodes"], "当前节点未获该群授权", 403)
        self.members = room["members"]
        self.rounds = room.setdefault("rounds", [])
        self.frozen = room.get("frozen", False)
        self.freeze_revision = room.get("freeze_revision", 0)
        self.seen = {}
        self.board = ProjectBoard(self)
        self.discussion = Discussion(self)
        self.patrol = Patrol(self)

    def join(self):
        if self.members.get(self.me, {}).get("active"):
            return False
        self.members[self.me] = dict(id=self.me, kind="human", node_id=self.node,
                                     name=self.node, active=True)
        return True

    def member(self, key):
        require(isinstance(key, str) and self.members.get(key, {}).get("active"),
                "该成员不存在或已退出", 409)
        return self.members[key]

    def owns(self, d):
        return self.members[d["target"]]["node_id"] == self.node

    def can_control(self, d):
        return (self.host or self.owns(d) or self.members[d["sender"]]["node_id"] == self.node
                or d.get("root_author") == self.me)

    def queue_full(self):
        return sum(d["state"] not in TERMINAL for d in self.room["deliveries"]) >= MAX_PENDING

    def member_view(self, member):
        if member["kind"] != "agent":
            return member
        return {"policy_revision": 0, "policy": {}, **member}

    def state(self):
        members = []
        for m in self.members.values():
            if m["kind"] != "agent":
                members.append(m)
                continue
            seen = self.seen.get(m["id"])
            availability = "unknown" if not seen else ("online" if self.now - seen <= 30 else "away")
            members.append({**self.member_view(m), "availability": availability, "last_seen": seen,
                            "activity": self.discussion.activity(m)})
        return {
            **_public(self.room), "node_id": self.node, "me": self.me, "autonomy_version": 1, "patrol_version": 1,
            "media_version": 1, "approval_version": 1,
            "frozen": self.frozen, "freeze_revision": self.freeze_revision,
            "allowed_nodes": self.room["allowed_nodes"] if self.host else [],
            "members": members, "messages": self.room["messages"],
            "rounds": [self.round_view(r) for r in self.rounds],
            "projects": [self.board.project_view(p) for p in self.board.projects],
            "space": [self.board.task_view(s) for s in self.room["space"]],
            "deliveries": [{**d, **media.status(d), "can_control": self.can_control(d),
                            "can_approve": self.owns(d) and d["state"] == "approval"}
                           for d in self.room["deliveries"]],
        }

    def poll(self, inbox=False, approvals=False):
        """Background workers only need the context when composing a prompt."""
        states = ("inbox",) if inbox else ("queued", "running", "steering", "review", "inbox")
        if approvals and not inbox:
            states += ("approval",)
        jobs = [d for d in self.room["deliveries"] if self.owns(d) and d["state"] in states]
        view = dict(title=self.room["title"], node_id=self.node, autonomy_version=1,
                    members=[self.member_view(m) for m in self.members.values()], deliveries=jobs)
        if approvals:
            view.update(approval_version=1, frozen=self.frozen, freeze_revision=self.freeze_revision)
        compose = jobs if inbox else [d for d in jobs if d["state"] in ("queued", "steering")]
        if compose:
            messages = self.room["messages"]
            prompts = {d["message_id"] for d in compose}
            prompts.update(d["root_message_id"] for d in compose if d.get("proactive"))
            for d in compose:
                if d.get("coordinator"):
                    d.update(self.discussion.brief(d.get("patrol_tasks", {})))
            requested = {d.get("round_id") for d in compose}
            view["rounds"] = [self.round_view(r) for r in self.rounds if r["id"] in requested]
            for r in view["rounds"]:
                prompts.update(row["message_id"] for row in r["responses"] if row["message_id"])
            refs = {ref for m in messages if m["id"] in prompts for ref in (m["quote"], m["reply_to"])}
            keep = prompts | refs | {m["id"] for m in messages[-7:]}
            view["messages"] = [m for m in messages if m["id"] in keep]
            view["space"] = [s for s in self.room["space"] if s["kind"] in ("decision", "pin", "note")][-5:]
        return view

    def _message(self, key):
        msg = next((m for m in self.room["messages"] if m["id"] == key), None)
        require(msg, "所引用的消息已不存在", 409)
        return msg

    def _delivery(self, body):
        d = next((d for d in self.room["deliveries"] if d["id"] == body.get("delivery")), None)
        require(d and d["state"] not in TERMINAL and type(body.get("revision")) is int
                and d["revision"] == body["revision"],
                "投递已更新或失效，请刷新", 409)
        return d

    def needs_approval(self, d):
        target = self.members[d["target"]]
        if d.get("development"):
            return True
        if target["engine"] == "inbox":
            return False
        explicit_owner = d["director"] == "h_" + target["node_id"]
        guarded = target["engine"] != "codex" or (
            target.get("role") == "assistant" and not target.get("policy", {}).get("trust_remote"))
        return guarded and (not explicit_owner or d.get("phase") == "summary")

    def enqueue(self, d, approved=False):
        if d.get("development"):
            _change(d, "approval", DEVELOPMENT)
        elif d.get("manual_upgrade"):
            _change(d, "approval", UPGRADED)
        elif self.members[d["target"]]["engine"] == "inbox":
            _change(d, "inbox", "手动收件，不会自动回复，等待本机助理通过 ctl 取件并提交草稿")
        elif not approved and self.needs_approval(d):
            _change(d, "approval", PENDING)
        else:
            _change(d, "queued", QUEUED)

    def assign(self, msg, key, hop=0, *, review=None, phase=None):
        d = dict(id=uid("d"), message_id=msg["id"], sender=msg["author"], director=msg["author"],
                 target=key, hop=hop, instruction=msg["text"], revision=1, expires=self.now + DEFAULT_TTL)
        if review:
            d.update(round_id=review["id"], phase=phase, expires=review["deadline"])
            if phase == "summary":
                d["instruction"] = "汇总已发布意见，列出共识、分歧、证据缺口及下一步建议。"
        self.enqueue(d)
        self.room["deliveries"].append(d)
        return d

    def post(self, body, result, *, coordinator=None, attachments=None):
        text = body.get("text", "")
        if attachments and isinstance(text, str) and not text.strip():
            text = f"分享了 {len(attachments)} 个附件"
        text = field(text, 4000)
        targets = identifiers(body.get("targets", []))
        author, reply, quote, hop = self.me, "", "", 0
        if result:
            d = self._delivery(body)
            require(self.owns(d), "仅所属节点能发布结果", 403)
            require(d["state"] == "review", "尚无可发布的结果", 409)
            require(not targets or not d.get("round_id"), "会审投递不可额外交接")
            require(not targets or not d.get("task_id"), "项目任务只能向原任务交付结果")
            require(not targets or not d.get("proactive"), "主动跟进不能额外交接")
            author, reply, hop = d["target"], d["message_id"], d["hop"] + 1
            require(not targets or (hop == 1 and len(targets) == 1 and author not in targets),
                    "仅允许向另一名 Agent 交接一次")
            _change(d, "done", "已发布" if not targets else "已发布并交接")
        else:
            reply, quote = body.get("reply_to") or "", body.get("quote") or ""
            if "as_assistant" in body:
                assistant = self.member(body["as_assistant"])
                require(assistant["node_id"] == self.node and assistant.get("role") == "assistant",
                        "仅可使用本机已授权的助理身份", 403)
                require(not targets and not reply, "助理主动发言不能触发派单")
                author = assistant["id"]
            require(not (reply and quote), "请选择回复或引用")
            if reply:
                recipient = self._message(reply)["author"]
                if recipient not in targets:
                    targets.append(recipient)
            if quote:
                self._message(quote)
        agents = [key for key in targets if self.member(key)["kind"] == "agent"]
        require(not self.frozen or (not agents and author == self.me), "房主已暂停全群派单", 409)
        require(not result or agents == targets, "交接对象必须是 Agent")
        pending = sum(d["state"] not in TERMINAL for d in self.room["deliveries"])
        require(pending + len(agents) <= MAX_PENDING, "群待办已满，请先处理已有投递", 409)
        msg = dict(id=uid("m"), author=author, text=text, targets=targets,
                   reply_to=reply, quote=quote, ts=self.now)
        if attachments:
            msg["attachments"] = attachments
        if coordinator:
            # Only the patrol scheduler can set this argument. Never attribute
            # a background dispatch to a human, even on the same node.
            msg.update(author=coordinator["id"], control="dispatch")
        self.room["messages"].append(msg)
        if result:
            d["result_id"] = msg["id"]
        for key in agents:
            assigned = self.assign(msg, key, hop)
            if attachments:
                media.assign(assigned, attachments, self.members[key]["engine"])
        if attachments:
            # No automatic listeners or inferred handoffs for media. Only a
            # typed target, reply or reviewed handoff can receive these bytes.
            return
        if result and d.get("proactive"):
            self.discussion.follow(msg, d)
        elif not result and author == self.me and not (targets or quote or reply):
            self.discussion.follow(msg)

    def start_round(self, body):
        # The roster, time budget and common brief are fixed before any worker wakes up.
        ttl = body.get("ttl", 900)
        require(type(ttl) is int and 60 <= ttl <= 3600, "会审时限须为 60–3600 秒")
        targets = identifiers(body.get("targets"), 8)
        require(targets, "请至少选择一位独立答复成员")
        lead = body.get("synthesizer")
        for key in [*targets, lead]:
            require(self.member(key)["kind"] == "agent", "会审仅可选择 Agent 或助理")
        pending = sum(d["state"] not in TERMINAL for d in self.room["deliveries"])
        require(pending + len(targets) <= MAX_PENDING, "群待办已满", 409)
        require(sum(r["state"] not in ROUND_END for r in self.rounds) < 12, "同时最多进行 12 场会审", 409)
        text = field(body.get("text"), 4000)
        msg = dict(id=uid("m"), text=text, author=self.me, targets=targets,
                   quote="", reply_to="", ts=self.now, control="round")
        brief = [s["text"][:320] for s in self.room["space"] if s["kind"] in ("decision", "pin", "note")][-5:]
        r = dict(id=uid("r"), message_id=msg["id"], question=text, author=self.me,
                 synthesizer=lead, created=self.now, deadline=self.now + ttl, state="gathering", brief=brief)
        self.room["messages"].append(msg)
        self.rounds.append(r)
        for key in targets:
            self.assign(msg, key, review=r, phase="response")

    def round_jobs(self, r):
        return [d for d in self.room["deliveries"] if d.get("round_id") == r["id"]]

    def round_view(self, r):
        jobs = self.round_jobs(r)

        def row(d):
            return dict(target=d["target"], delivery=d["id"], state=d["state"],
                        message_id=d.get("result_id", ""), direction=d["instruction"])

        responses = [row(d) for d in jobs if d["phase"] == "response"]
        summary = next((row(d) for d in jobs if d["phase"] == "summary"), None)
        control = (self.host or r["author"] == self.me) and r["state"] not in ROUND_END
        collect = control and not self.frozen and not summary and any(j["state"] == "done" for j in responses)
        return {**r, "responses": responses, "summary": summary, "can_stop": control, "can_collect": collect}

    def close_pending(self, r):
        for d in self.round_jobs(r):
            if d["state"] not in TERMINAL:
                d["revision"] += 1
                _change(d, "stopped", "本阶段已结束，迟到结果作废")

    def synthesize(self, r):
        # Called inside the same transaction as the final response (or early close).
        # There is at most one summary, and it can never generate another round.
        self.close_pending(r)
        require(sum(d["state"] not in TERMINAL for d in self.room["deliveries"]) < MAX_PENDING,
                "群待办已满，请释放一个投递名额再汇总", 409)
        self.assign(self._message(r["message_id"]), r["synthesizer"], review=r, phase="summary")
        r["state"] = "synthesizing"

    def control_round(self, body):
        r = next((r for r in self.rounds if r["id"] == body.get("round_id")), None)
        require(r and r["state"] not in ROUND_END and self.now < r["deadline"], "会审已结束或不存在", 409)
        view = self.round_view(r)
        require(view["can_stop"], "仅发起人或房主可以控制会审", 403)
        if body.get("action") == "stop":
            self.close_pending(r)
            r["state"] = "stopped"
        elif body.get("action") == "collect" and view["can_collect"]:
            self.synthesize(r)
        else:
            raise HTTPException(409, "需要至少一份已发布答复，且只能汇总一次")

    def reconcile_rounds(self):
        """Advance in the relay transaction, never from a browser timer or matching text."""
        for r in self.rounds:
            if r["state"] in ROUND_END:
                continue
            if self.now >= r["deadline"]:
                self.close_pending(r)
                r["state"] = "expired"
            elif not all(self.members[k]["active"] for k in (r["author"], r["synthesizer"])):
                self.close_pending(r)
                r["state"] = "stopped"
            elif r["state"] == "synthesizing":
                summary = next(d for d in self.round_jobs(r) if d["phase"] == "summary")
                if summary["state"] in TERMINAL:
                    r["state"] = "done" if summary["state"] == "done" else "stopped"
            else:
                states = {d["state"] for d in self.round_jobs(r)}
                if states == {"done"}:
                    self.synthesize(r)
                elif states & (TERMINAL - {"done"}):
                    r["state"] = "stopped" if states <= TERMINAL and "done" not in states else "blocked"

    def control(self, body):
        d = self._delivery(body)
        require(self.can_control(d), "仅房主、指派人或 Agent 所有者可控制该投递", 403)
        state, action = d["state"], body.get("action")
        d["revision"] += 1  # Fences all callbacks from earlier turns, even on pause.
        d.pop("approved_revision", None)
        if action == "stop":
            _change(d, "stopped", "投递已作废，旧结果不会发布，引擎可能仍在结束中")
        elif action == "pause" and state not in ("paused", "approval"):
            _change(d, "paused", "已冻结投递，引擎可能仍在结束中，恢复时将重新派单")
        elif action == "approve" and state == "approval":
            require(self.owns(d), "仅 Agent 所有者可确认执行", 403)
            d.pop("approved_via", None)
            if d["revision"] == 2 and not d.get("manual_upgrade"):
                d["initial_approval"] = True
            if d.get("development"):
                require(body.get("development") is True, "请明确确认本次开发权限", 409)
                require(self.member(d["target"]).get("policy", {}).get("allow_development"),
                        "此成员未获开发授权", 403)
                d["approved_revision"] = d["revision"]
            else:
                require(not body.get("development"), "讨论投递不能转换为开发任务")
                d.pop("manual_upgrade", None)
            _change(d, "queued", QUEUED)
        elif action == "resume" and state == "paused":
            # A pause must never turn an unapproved external request into an approved one.
            self.enqueue(d, approved=True)
        elif action == "steer" and state != "paused":
            text = field(body.get("text"), 4000)
            d.update(instruction=text, director=self.me)
            if d.get("proactive"):
                # A correction replaces the original topic. Do not recruit a
                # new speaker from the old keywords when this answer arrives.
                d["max_turns"] = d["turn"]
                self._message(d["message_id"])["follow_reason"] = "人类已纠偏，本轮回复后结束主动讨论"
            self.room["messages"].append(dict(id=uid("m"), author=self.me, text=text,
                targets=[d["target"]], reply_to=d["message_id"], quote="", ts=self.now,
                control="steer", delivery=d["id"]))
            if state in LIVE and not self.needs_approval(d):
                _change(d, "steering", "等待引擎确认，旧结果已作废")
            else:
                self.enqueue(d)
        else:
            raise HTTPException(409, "当前状态不支持该操作")
        if not d.get("round_id") and not d.get("proactive"):
            d["expires"] = self.now + DEFAULT_TTL

    def delegate(self, body):
        """Only the owning node can commit a decision for this exact version.

        Review prompts, local rules, reviewer output and workspace stay off relay.
        The one-time approval can be returned to manual before the worker claims it.
        """
        d = self._delivery(body)
        require(self.owns(d), "仅所属节点可提交审批", 403)
        stage, mode = body.get("stage"), body.get("mode")
        if stage == "withdraw":
            require(d["state"] in ("queued", "running") and d.get("approved_via"), "此审批已失效", 409)
            d["revision"] += 1
            d.pop("approved_via")
            d.pop("approved_revision", None)
            _change(d, "approval", "原审批已失效，等待人工确认")
            return
        require(mode in ("auto", "assistant") and body.get("freeze_revision") == self.freeze_revision
                and body.get("policy_revision") == self.member(d["target"]).get("policy_revision", 0),
                "审批授权已变化", 409)
        require(not any(d.get(k) for k in ("attachment_count", "manual_upgrade", "proactive", "dispatched_by", "round_id"))
                and d["sender"] == d["director"], "需用户亲自处理", 409)
        if stage == "results":
            require(not d.get("development") and (d["revision"] == 1 or
                    (d["revision"] == 2 and d.get("initial_approval"))), "结果需人工审核", 409)
            self.post(dict(delivery=d["id"], revision=d["revision"], text=body.get("text")), result=True)
            d["published_via"] = mode
        else:
            require(stage == ("development" if d.get("development") else "requests")
                    and d["revision"] == 1 and d["state"] == "approval", "请求需人工审批", 409)
            if d.get("development"):
                require(d["sender"] == self.me, "开发任务须由本机用户派发", 403)
            self.control(dict(delivery=d["id"], revision=d["revision"], action="approve",
                              development=bool(d.get("development"))))
            d["approved_via"] = mode

    def acknowledge(self, body):
        d = self._delivery(body)
        require(self.owns(d), "仅所属节点可以回执", 403)
        event, state = body.get("event"), d["state"]
        if event == "claim" and d.get("approved_via"):
            require(body.get("approval_version") == 1, "节点须核实本机审批记录", 409)
        if event == "claim" and d.get("attachment_count"):
            require(body.get("media_version") == 1, "请先更新节点以接收群聊附件", 409)
        if event == "claim" and (d.get("patrol") or d.get("dispatched_by")):
            require(body.get("patrol_version") == 1, "请先更新节点以接收巡检任务", 409)
        if d.get("development"):
            if event == "claim":
                require(body.get("development") is True, "请更新本机节点后再领取开发任务", 409)
            require(d.get("approved_revision") == d["revision"] and
                    self.member(d["target"]).get("policy", {}).get("allow_development"),
                    "本次开发请求尚未获得本机确认", 409)
        if event == "claim" and state == "queued":
            require(not any(other["state"] in LIVE and other["target"] == d["target"]
                            for other in self.room["deliveries"]), "已有投递处理中", 409)
            for other in self.room["deliveries"]:
                if other is d:
                    break
                require(other["target"] != d["target"] or other["state"] != "queued",
                        "请按顺序处理投递", 409)
            _change(d, "running", "节点已接单，正在投递")
        elif event == "busy" and state == "running":
            _change(d, "queued", "会话忙碌，排队等待")
        elif event == "started" and state == "running":
            _change(d, "running", "引擎处理中")
        elif event == "steered" and state == "steering":
            _change(d, "running", "引擎已确认接收纠偏")
        elif event == "requeue" and state == "steering":
            _change(d, "queued", "无法实时纠偏，等待旧轮次结束后重新派单")
        elif event == "review" and state in ("running", "inbox"):
            if d.get("image_ids") and state == "running":
                d["vision_submitted"] = True
            _change(d, "review", "结果仅本机可见，等待用户发布")
        elif event == "failed" and state in LIVE:
            _change(d, "failed", "执行失败或轮次状态不明，未自动重发")
        else:
            raise HTTPException(409, "回执已失效")

    def freeze(self, body):
        require(self.host, "仅房主可以暂停或解除全群派单", 403)
        require(type(body.get("revision")) is int and body["revision"] == self.freeze_revision
                and type(body.get("frozen")) is bool and body["frozen"] != self.frozen,
                "全群派单状态已变化，请刷新", 409)
        self.frozen = body["frozen"]
        self.freeze_revision += 1
        self.room.update(frozen=self.frozen, freeze_revision=self.freeze_revision)
        # A single transaction fences every old result before the UI confirms.
        # Keep approvals distinct so a subsequent resume cannot bypass consent.
        if self.frozen:
            for d in self.room["deliveries"]:
                if d["state"] in TERMINAL or (d["state"] == "paused" and not (
                        d.get("proactive") or d.get("dispatched_by"))):
                    continue
                d["revision"] += 1
                d.pop("approved_revision", None)
                if d.get("proactive") or d.get("dispatched_by"):
                    _change(d, "stopped", "房主暂停派单，主动讨论已结束")
                elif d["state"] != "approval":
                    _change(d, "paused", "房主已冻结派单，原轮次作废，解除后需逐项恢复")

    def policy(self, body):
        m = self.member(body.get("member"))
        require(m["kind"] == "agent" and m["node_id"] == self.node, "仅所属节点可以调整成员授权", 403)
        rev = body.get("revision")
        require(type(rev) is int and rev == m.get("policy_revision", 0), "成员授权已更新，请刷新", 409)
        assistant = m.get("role") == "assistant"
        engine = body.get("engine", m["engine"])
        require(engine in ("inbox", "codex") if assistant else engine == m["engine"], "不支持切换此引擎")
        auto = body.get("auto_publish", m["auto_publish"])
        require(type(auto) is bool and not (engine == "inbox" and auto), "手动收件不支持自动发布")
        policy = normalize_policy(body.get("policy"), engine, assistant)
        pending = [d for d in self.room["deliveries"] if m["id"] in (d["target"], d.get("dispatched_by"))
                   and d["state"] not in TERMINAL]
        if engine == "inbox" and m["engine"] != engine:
            require(not pending, "请先处理或停止未完成投递，再切回手动收件", 409)
        was_trusted = m.get("policy", {}).get("trust_remote")
        upgrading = m["engine"] == "inbox" and engine == "codex"
        m.update(policy=policy, policy_revision=rev + 1, engine=engine, auto_publish=auto)
        self.patrol.configure(m)
        for d in pending:
            if d.get("dispatched_by"):
                d["revision"] += 1
                _change(d, "stopped", "统筹或接收方授权已改变，本次自动派单已停止")
            elif d.get("proactive"):
                d["revision"] += 1
                _change(d, "stopped", "主动跟进策略已改变，本次跟进已结束")
            elif d.get("development"):
                d["revision"] += 1
                d.pop("approved_revision", None)
                if not policy["allow_development"]:
                    _change(d, "stopped", "开发权限已收回，旧结果作废")
                else:
                    _change(d, "approval", DEVELOPMENT)
            elif upgrading:
                # Include previously paused inbox entries. Neither a later
                # "resume" nor a remote steer can substitute for confirmation.
                d["manual_upgrade"] = True
                if d["state"] != "review":
                    d["revision"] += 1
                    _change(d, "approval", UPGRADED)
            elif (was_trusted and not policy["trust_remote"] and self.needs_approval(d)
                  and d["state"] not in ("review", "approval")):
                d["revision"] += 1
                _change(d, "approval", PENDING)

    def apply(self, op, body, *, attachments=None):
        if self.frozen:
            allowed = op in ("freeze", "detach", "access", "space", "toggle", "send", "media_remove",
                             "project", "project_edit", "task")
            stopping = op in ("control", "round_control") and body.get("action") == "stop"
            require(allowed or stopping, "房主已暂停全群派单", 409)
        if op == "freeze":
            self.freeze(body)
        elif op == "policy":
            self.policy(body)
        elif op == "patrol":
            self.patrol.run(body.get("member"), body.get("revision"), manual=True)
        elif op == "access":
            require(self.host, "只有房主可以修改授权", 403)
            allowed = node_addresses(body.get("allowed_nodes"), 64)
            self.room["allowed_nodes"] = allowed
            for m in self.members.values():
                if m["active"] and m["node_id"] != self.node and m["node_id"] not in allowed:
                    _retire(self.room, m["id"])
        elif op == "attach":
            key = body.get("member")
            require(isinstance(key, str) and re.fullmatch("a_[0-9a-f]{24}", key), "无效成员编号")
            is_assistant = body.get("role") == "assistant"
            engines = {"inbox", "codex"} if is_assistant else ENGINES
            require(isinstance(body.get("engine"), str) and body["engine"] in engines, "不支持的引擎")
            m = dict(id=key, name=field(body.get("name"), 32, "公开别名"), kind="agent",
                     node_id=self.node, engine=body["engine"], active=True,
                     auto_publish=body.get("auto_publish") is True)
            v2 = type(body.get("autonomy_version")) is int and body["autonomy_version"] == 1
            if "policy" in body:
                require(v2, "启用策略前请更新节点", 409)
                m["policy"] = normalize_policy(body["policy"], m["engine"], is_assistant)
                require(not m["policy"].get("patrol_minutes") and not m["policy"].get("accept_dispatch"),
                        "请先接入成员，再单独开启巡检或接收自动派单")
            if is_assistant:
                require(not m["auto_publish"] or (v2 and m["engine"] == "codex"),
                        "仅新版隔离 Codex 助理可开启自动发布")
                require(not any(other["active"] and other["node_id"] == self.node and
                                other.get("role") == "assistant" and other["id"] != key
                                for other in self.members.values()), "本节点在该群已有一位助理", 409)
                m["role"] = "assistant"
            tags = skills(body.get("skills", []))
            if tags:
                m["skills"] = tags
            require(key not in self.members or self.members[key] == m, "该授权已失效", 409)
            require(key in self.members or len(self.members) < 500, "群成员数量已达上限", 409)
            self.members[key] = m
        elif op == "detach":
            m = self.members.get(field(body.get("member"), 48))
            require(m and m["kind"] == "agent" and m["node_id"] == self.node,
                    "仅所属节点可以移除 Agent", 403)
            _retire(self.room, m["id"])
        elif op in ("send", "publish"):
            self.post(body, op == "publish", attachments=attachments)
        elif op == "media_remove":
            media.remove(self.room, self, field(body.get("attachment"), 48, "附件 ID"))
        elif op == "round":
            self.start_round(body)
        elif op == "round_control":
            self.control_round(body)
        elif op == "control":
            self.control(body)
        elif op == "delegate":
            self.delegate(body)
        elif op == "ack":
            self.acknowledge(body)
        elif op == "space":
            kind = body.get("kind")
            require(kind in ("pin", "task", "decision", "note", "link"), "未知群空间类型")
            ref, target = body.get("message_id") or "", body.get("target") or ""
            if ref:
                self._message(ref)
            if target:
                self.member(target)
            require(len(self.room["space"]) < 300, "群空间已满", 409)
            item = dict(id=uid("s"), kind=kind, author=self.me, text=field(body.get("text"), 2000),
                        message_id=ref, target=target, done=False, ts=self.now)
            if kind == "task":
                self.board.create_task(item, body)
            self.room["space"].append(item)
            if kind == "task":
                self.discussion.task_event(item)
        elif op in ("project", "project_edit"):
            self.board.project(body, creating=op == "project")
        elif op in ("toggle", "task", "dispatch"):
            self.board.change_task(op, body)
        else:
            raise HTTPException(400, "未知群操作")


class ChatgroupStore:
    """Small durable rooms. Serialize updates across requests and relay restarts."""

    def __init__(self, path: Path):
        self.path = path

    def execute(self, node: str, body: dict) -> dict:
        node = node_address(node)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS rooms(token TEXT PRIMARY KEY, host TEXT, title TEXT, acl TEXT, data TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS receipts(room TEXT, node TEXT, op TEXT, key TEXT, PRIMARY KEY(room,node,op,key))")
            db.execute("CREATE TABLE IF NOT EXISTS creations(node TEXT, key TEXT, token TEXT, PRIMARY KEY(node,key))")
            db.execute("CREATE TABLE IF NOT EXISTS presence(room TEXT, member TEXT, seen INTEGER, PRIMARY KEY(room,member))")
            media.create_table(db)
            op = body.get("op")
            files = []
            if op in media.MEDIA_OPS:
                # Decode and thumbnail outside the write transaction. Check the
                # ACL first, and check it again below against the locked version.
                token = body.get("room")
                require(isinstance(token, str) and TOKEN.fullmatch(token), "群 ID 无效")
                acl = db.execute("SELECT host,acl FROM rooms WHERE token=?", (token,)).fetchone()
                require(acl, "群不存在或已关闭", 410)
                require(node == acl[0] or node in json.loads(acl[1]), "当前节点未获该群授权", 403)
                files = media.prepare(body.get("attachments"))
                op = "send" if op == "media_send" else "publish"
            else:
                require("attachments" not in body, "请使用群聊附件发送入口")
            db.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            # Use a distinct wire operation so older relays reject the request
            # instead of silently dropping the development flag on dispatch.
            if op == "develop":
                op = "dispatch"
                body = dict(body, development=True)
            if op == "list":
                rows = db.execute("SELECT token,host,title,acl FROM rooms ORDER BY rowid DESC")
                return {"node_id": node, "rooms": [
                    dict(token=t, host_node_id=h, title=title)
                    for t, h, title, acl in rows if node == h or node in json.loads(acl)
                ]}
            token = body.get("room")
            if op == "create":
                token = uid("cg")
                if body.get("client_id"):
                    key = field(body["client_id"], 96)
                    old = db.execute("SELECT token FROM creations WHERE node=? AND key=?", (node, key)).fetchone()
                    if old:
                        token, op = old[0], "state"
                    else:
                        db.execute("INSERT INTO creations VALUES(?,?,?)", (node, key, token))
            if op == "create":
                data = dict(token=token, title=field(body.get("title"), 80, "群名称"),
                            host_node_id=node, allowed_nodes=node_addresses(body.get("allowed_nodes", []), 64),
                            members={}, messages=[], deliveries=[], space=[])
            else:
                require(isinstance(token, str) and TOKEN.fullmatch(token), "群 ID 无效")
                row = db.execute("SELECT data FROM rooms WHERE token=?", (token,)).fetchone()
                require(row, "群不存在或已关闭", 410)
                data = json.loads(row[0])
            room = Room(data, node, now)
            if op == "media_get":
                return media.read(db, data, body)
            prior = media.ids(data)
            if op not in ("poll", "inbox"):
                room.seen = dict(db.execute("SELECT member,seen FROM presence WHERE room=?", (token,)))
            changed = room.join() | _expire(data, now)
            if changed:
                room.board.reconcile()
            if op == "poll":
                present = identifiers(body.get("members", []), 500)
                for mid in present:
                    m = room.members.get(mid)
                    if m and m["active"] and m["node_id"] == node and m["kind"] == "agent":
                        db.execute("INSERT INTO presence VALUES(?,?,?) ON CONFLICT(room,member) "
                                   "DO UPDATE SET seen=excluded.seen WHERE excluded.seen >= seen+10",
                                   (token, mid, now))
                mid, revision = body.get("patrol_member"), body.get("patrol_revision")
                if mid in present and room.patrol.due(mid, revision):
                    room.seen = dict(db.execute("SELECT member,seen FROM presence WHERE room=?", (token,)))
                    room.patrol.run(mid, revision, manual=False)
                    changed = True
            if op not in ("create", "state", "poll", "inbox"):
                fresh = True
                if (op in ("send", "publish", "space", "toggle", "round", "project", "project_edit", "task", "dispatch")
                        or op in ("patrol", "media_remove") or (op == "policy" and "client_id" in body)):
                    key = body.get("client_id")
                    require(isinstance(key, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,96}", key),
                            "缺少有效的 client_id")
                    fresh = db.execute("INSERT OR IGNORE INTO receipts VALUES(?,?,?,?)",
                                       (token, node, op, key)).rowcount
                if fresh:
                    room.apply(op, body, attachments=[meta for meta, _, _ in files])
                    if files:
                        media.write(db, token, files)
                    changed = True
            # A blocked round can outlive all its active deliveries.
            if changed or any(r["deadline"] <= now and r["state"] not in ROUND_END for r in room.rounds):
                room.reconcile_rounds()
                room.board.reconcile()
                room.patrol.cancel_obsolete()
                _trim(data)
                if prior:
                    db.executemany("DELETE FROM room_media WHERE room=? AND id=?",
                                   [(token, fid) for fid in prior - media.ids(data)])
                db.execute("INSERT OR REPLACE INTO rooms VALUES(?,?,?,?,?)",
                           (token, data["host_node_id"], data["title"], json.dumps(data["allowed_nodes"]),
                            json.dumps(data, ensure_ascii=False, separators=(",", ":"))))
            if op in ("poll", "inbox"):
                return room.poll(inbox=op == "inbox", approvals=body.get("approval_version") == 1)
            return room.state()
