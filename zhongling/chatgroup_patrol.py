"""Clock-driven coordination, inside the same transaction as the room ledger.

The owning node supplies its locally authorized member and policy revision on
poll. Neither reading the room nor a timer in somebody else's browser can start
a patrol. A missed interval is coalesced, never replayed.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from .chatgroup_common import TERMINAL, require, uid
from .chatgroup_policy import _discussion, _matches

if TYPE_CHECKING:
    from .chatgroup import Room


def _priority(task):
    return ({"high": 0, "normal": 1, "low": 2}[task["priority"]],
            task["due"] or "9999-12-31", task["updated_at"], task["id"])


class Patrol:
    def __init__(self, room: Room):
        self.room = room
        self.data = room.room
        self.now = room.now

    def configure(self, member):
        mid = member["id"]
        minutes = member["policy"].get("patrol_minutes")
        if not minutes:
            self.data.get("patrol_schedule", {}).pop(mid, None)
            return
        self.data.setdefault("patrol_schedule", {})[mid] = dict(
            last_at=0, next_at=self.now + minutes * 60, detail="等待首次巡检", since=self.now,
            prior_message=self.data["messages"][-1]["id"] if self.data["messages"] else "")

    def status(self, mid):
        schedule = self.data["patrol_schedule"][mid]
        return {k: schedule[k] for k in ("last_at", "next_at", "detail")}

    def due(self, mid, revision):
        """Ignore stale heartbeats rather than failing other members' synchronization."""
        if self.room.frozen or not isinstance(mid, str):
            return False
        member = self.room.members.get(mid)
        return bool(member and member["active"] and member["node_id"] == self.room.node
                    and type(revision) is int and member.get("policy_revision") == revision
                    and member.get("policy", {}).get("patrol_minutes")
                    and self.status(mid)["next_at"] <= self.now)

    def _dispatch_blocker(self, item):
        # The complete edit history must be attributable to this human. Any
        # missing revision (old/truncated history or changed project) is a veto.
        history = item["history"]
        if (item["status"] != "todo" or item["execution"] or item["author"] != self.room.me
                or len(history) != item["revision"] or not history
                or any(e["by"] != self.room.me for e in history)):
            return "任务来源或修改记录不符合派单范围"
        if item["project_id"]:
            project = self.room.board.by_id.get(item["project_id"])
            if not project or project["archived"] or project["author"] != self.room.me:
                return "仅可在自己的项目内派单"
        target = self.room.members.get(item["target"])
        if not (target and target["active"] and target.get("engine") == "codex"
                and target.get("role") != "assistant" and target.get("policy", {}).get("accept_dispatch")):
            return "负责人未授权接收统筹派单"
        seen = self.room.seen.get(target["id"])
        if seen is None or self.now - seen > 30:
            return "负责人暂无心跳"
        if any(d["target"] == target["id"] and d["state"] not in TERMINAL for d in self.data["deliveries"]):
            return "负责人有未完成投递"
        return ""

    def _unanswered(self, member, schedule, cutoff):
        # Consider only the latest open human turn. A reply, directed message,
        # quote, previous assignment or control event closes this opportunity.
        if not self.data["messages"]:
            return None
        msg = self.data["messages"][-1]
        if (msg["ts"] > cutoff or msg["ts"] < schedule["since"] or msg["id"] == schedule["prior_message"]
                or msg.get("control") or "attachments" in msg or msg["targets"] or msg["quote"] or msg["reply_to"]
                or self.room.members[msg["author"]]["kind"] != "human"
                or not self.room.members[msg["author"]]["active"]
                or any(d["message_id"] == msg["id"] for d in self.data["deliveries"])):
            return None
        topic = _discussion(msg["text"])
        return msg if topic and _matches(member, topic, False) else None

    def _suggest(self, member, items, question):
        mid = member["id"]
        focus = {t["id"]: t["revision"] for t in items}
        text = (f"巡检发现 {len(items)} 项任务需要跟进" if items else "巡检发现一条未回应的讨论")
        msg = dict(id=uid("m"), text=text, author=mid, ts=self.now, targets=[],
                   quote=question["id"] if question else "", reply_to="", control="patrol")
        self.data["messages"].append(msg)
        d = self.room.assign(msg, mid, hop=1)
        d.update(patrol=True, coordinator=True, proactive=True, turn=1, max_turns=1,
                 patrol_tasks=focus, patrol_message=msg["quote"], root_message_id=msg["id"],
                 root_author=question["author"] if question else mid,
                 expires=self.now + member["policy"]["ttl"],
                 instruction=("请针对巡检清单中的任务，结合进展、阻塞和待验收状态，给出一项具体的下一步建议。"
                              if items else "请就引用的未回应讨论补充一个可操作的下一步或追问。"))
        # Fingerprint by public task revision, shared across all coordinators.
        # A failed or rejected suggestion must not be resubmitted every cycle.
        self.data.setdefault("patrol_seen", {}).update(focus)
        return text + "，已创建建议投递"

    def _check(self, member, schedule, manual):
        policy = member["policy"]
        reason = self.room.discussion.activity(member)["reason"]
        if reason or self.room.queue_full():
            return "本次跳过 · " + (reason or "群待办已满")
        cutoff = self.now if manual else self.now - policy["patrol_minutes"] * 60
        tasks = sorted((t for t in self.room.board.tasks.values()
                        if not t["done"] and t["updated_at"] <= cutoff
                        and (not t["execution"] or t["execution"]["state"] in TERMINAL)
                        and not self.room.board.by_id.get(t["project_id"], {}).get("archived")), key=_priority)
        skipped = ""
        if policy.get("auto_dispatch"):
            for item in tasks:
                if item["status"] != "todo" or item["execution"] or not item["target"]:
                    continue
                reason = self._dispatch_blocker(item)
                if reason:
                    if not skipped:
                        skipped = "未派单 · " + reason + "。"
                    continue
                target = self.room.members[item["target"]]
                self.room.board.change_task("dispatch", dict(item=item["id"], revision=item["revision"]),
                                            coordinator=member)
                self.room.discussion.reserve(member)
                return f"已向 {target['name']} 派发 1 项讨论任务"
        seen = self.data.get("patrol_seen", {})
        focus = [t for t in tasks if seen.get(t["id"]) != t["revision"]
                 and (t["execution"] or {}).get("state") != "stopped"][:8]
        question = None if focus else self._unanswered(member, schedule, cutoff)
        if not focus and not question:
            return skipped + "没有新的待跟进事项，未调用模型"
        self.room.discussion.reserve(member)
        return skipped + self._suggest(member, focus, question)

    def run(self, mid, revision, *, manual):
        member = self.room.member(mid)
        require(member["node_id"] == self.room.node, "仅所属节点可发起巡检", 403)
        require(not self.room.frozen and member.get("policy", {}).get("patrol_minutes")
                and type(revision) is int and revision == member.get("policy_revision"),
                "巡检未启用或授权已变更，请刷新后核对", 409)
        schedule = self.data["patrol_schedule"][mid]
        detail = self._check(member, schedule, manual)
        schedule.update(last_at=self.now, next_at=self.now + member["policy"]["patrol_minutes"] * 60,
                        detail=detail)

    def cancel_obsolete(self):
        """A draft about a superseded task must never be auto-published."""
        for d in self.data["deliveries"]:
            if not d.get("patrol") or d["state"] in TERMINAL:
                continue
            changed = any(self.room.board.tasks.get(tid, {}).get("revision") != version
                          for tid, version in d["patrol_tasks"].items())
            answered = d["patrol_message"] and any(
                m["reply_to"] == d["patrol_message"] for m in self.data["messages"])
            if changed or answered:
                d.update(state="stopped", revision=d["revision"] + 1, detail="事项已有进展，旧巡检建议已作废")
