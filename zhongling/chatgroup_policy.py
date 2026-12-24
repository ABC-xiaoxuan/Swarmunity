"""Opt-in, bounded discussion for one chatgroup, evaluated in the relay transaction.

These limits reserve *estimated* costs when scheduling an unsolicited turn. They
never infer commands or recipients from the model's text and do not claim to
measure provider usage. Explicit assignments use the regular delivery pathway.
"""
from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING

from .chatgroup_common import TERMINAL, field, require, uid

if TYPE_CHECKING:
    from .chatgroup import Room


LIMITS = {
    "max_turns": (1, 6, 2),
    "ttl": (60, 1800, 300),
    "cooldown": (10, 3600, 60),
    "hourly_limit": (1, 60, 6),
    "cost_cents": (0, 100_000, 0),
    "budget_cents": (0, 1_000_000, 0),
}


def normalize_policy(policy, engine, assistant: bool):
    require(isinstance(policy, dict) and not set(policy).difference(
        LIMITS, {"listen", "topics", "trust_remote", "allow_development",
                 "patrol_minutes", "auto_dispatch", "accept_dispatch"}), "成员策略字段无效")
    listen = policy.get("listen", "direct")
    require(listen in ("direct", "follow", "coordinate"), "未知的关注方式")
    require(listen == "direct" or engine == "codex", "仅 Codex 支持主动跟进")
    require(listen != "coordinate" or assistant, "仅本机助理可担当统筹")
    topics = policy.get("topics", [])
    require(isinstance(topics, list) and len(topics) <= 6, "最多关注六个话题")
    result = dict(listen=listen, topics=list(dict.fromkeys(field(t, 18, "话题") for t in topics)))
    for key in ("trust_remote", "allow_development"):
        result[key] = policy.get(key, False)
        require(type(result[key]) is bool, "授权标志须为布尔值")
    require(not result["trust_remote"] or (assistant and engine == "codex"),
            "仅隔离 Codex 助理可自动接收外部请求")
    require(not result["allow_development"] or (not assistant and engine == "codex"),
            "仅托管 Codex 可申请开发权限")
    minutes = policy.get("patrol_minutes", 0)
    require(type(minutes) is int and 0 <= minutes <= 1440, "巡检间隔须为 0–1440 分钟的整数")
    require(not minutes or listen == "coordinate", "只有统筹助理能开启周期巡检")
    for flag in ("auto_dispatch", "accept_dispatch"):
        require(type(policy.get(flag, False)) is bool, "巡检授权须为布尔值")
    require(not policy.get("auto_dispatch") or minutes, "请先开启周期巡检")
    require(not policy.get("accept_dispatch") or (not assistant and engine == "codex"),
            "只有托管 Codex 可接收统筹自动派单")
    # Omit unused fields so existing grants and older relays still compare equal.
    if minutes:
        result.update(patrol_minutes=minutes, auto_dispatch=policy.get("auto_dispatch", False))
    if policy.get("accept_dispatch"):
        result["accept_dispatch"] = True
    for key, (low, high, default) in LIMITS.items():
        v = policy.get(key, default)
        require(type(v) is int and low <= v <= high, f"{key} 须为 {low}–{high} 的整数")
        result[key] = v
    require(bool(result["cost_cents"]) == bool(result["budget_cents"]), "请同时设置预估单价和每小时费用上限")
    return result


def _normalize(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _discussion(text):
    # Only standalone human prose may start a chain. Be conservative around
    # quotations, mentions, forwarded excerpts and markup, even if tags match.
    text = unicodedata.normalize("NFKC", text)
    if (not any(c.isalnum() for c in text) or re.search(
            r'[@\x60“”「」『』"]|~~~|(?m:^\s*(?:>|转发|引用|转述|FW:|Fwd:))', text, re.I)):
        return ""
    return _normalize(text)


def _matches(member, topic, task_event):
    policy = member.get("policy", {})
    if policy.get("listen") == "coordinate":
        tags = policy["topics"]
        if task_event or not tags:
            return True
    elif policy.get("listen") == "follow" and not task_event:
        tags = policy["topics"] or member.get("skills", [])
    else:
        return False
    # Keep short Latin tags like "AI" from matching "mail". CJK text and
    # product names such as C++ still work without space delimiters.
    for tag in tags:
        tag = _normalize(tag)
        if tag.isascii() and tag.isalnum():
            if re.search(r"(?<![a-z0-9])" + re.escape(tag) + r"(?![a-z0-9])", topic):
                return True
        elif tag in topic:
            return True
    return False


class Discussion:
    def __init__(self, room: Room):
        self.room = room
        self.data = room.room
        self.now = room.now

    def _reservations(self, mid):
        return [r for r in self.data.get("reservations", {}).get(mid, []) if r[0] > self.now - 3600]

    def reserve(self, member):
        mid = member["id"]
        self.data.setdefault("reservations", {})[mid] = [
            *self._reservations(mid), (self.now, member["policy"]["cost_cents"])]

    def activity(self, member):
        mid = member["id"]
        p = member.get("policy", {})
        entries = self._reservations(mid)
        spent = sum(cost for _, cost in entries)
        until = entries[-1][0] + p.get("cooldown", 60) if entries else 0
        reason = ""
        if not member["active"]:
            reason = "已退出"
        elif self.room.frozen:
            reason = "房主暂停派单"
        elif member["engine"] == "inbox":
            reason = "手动收件，需本机通过 ctl 取件"
        elif p.get("listen", "direct") == "direct":
            reason = "仅接受指定任务"
        elif p["listen"] == "follow" and not (p["topics"] or member.get("skills")):
            reason = "请设置关注话题或专长"
        elif mid in self.room.seen and self.now - self.room.seen[mid] > 30:
            reason = "节点心跳已过期"
        elif len(entries) >= p["hourly_limit"]:
            reason = "已达每小时主动跟进次数上限"
        elif p["budget_cents"] and spent + p["cost_cents"] > p["budget_cents"]:
            reason = "本小时预估费用余额不足"
        elif until > self.now:
            reason = "主动跟进冷却中"
        elif any(d["target"] == mid and d["state"] not in TERMINAL for d in self.data["deliveries"]):
            reason = "已有未完成投递"
        view = dict(turns_last_hour=len(entries), spent_cents=spent,
                    cooldown_until=until if until > self.now else 0, reason=reason)
        if p.get("patrol_minutes") and member["active"]:
            view["patrol"] = self.room.patrol.status(mid)
        return view

    def task_event(self, item):
        """Only human task creation or an explicit block can trigger a coordinator."""
        status = "任务阻塞" if item["status"] == "blocked" else "新增任务"
        msg = dict(id=uid("m"), text=f"{status} · {item['text']}", author=self.room.me,
                   ts=self.now, targets=[], quote="", reply_to="", control="coordinate", item=item["id"])
        self.follow(msg, task_event=True)

    def follow(self, msg, previous=None, *, task_event=False):
        """Choose one participant per new human topic or accepted proactive reply."""
        if self.room.frozen:
            return
        turn = 1
        root = msg
        if previous:
            msg["thread"] = previous["root_message_id"]
            turn += previous["turn"]
            if turn > previous["max_turns"] or previous["expires"] <= self.now:
                return
            root = self.room._message(previous["root_message_id"])
            if root.get("control") == "coordinate":
                return
            # A copied reply terminates the exchange. A new topic must always
            # originate in a human turn, even if the model mentions another tag.
            current = _normalize(msg["text"])
            if any(_normalize(m["text"]) == current
                   for m in self.data["messages"] if m.get("thread") == root["id"] and m is not msg):
                msg["follow_reason"] = "重复内容，本轮讨论已结束"
                return
        topic = _normalize(root["text"]) if task_event else _discussion(root["text"])
        if not topic:
            return
        candidates, reasons = [], []
        for m in self.room.members.values():
            if not m["active"] or m["id"] == msg["author"] or not _matches(m, topic, task_event):
                continue
            p = m["policy"]
            if p.get("patrol_minutes"):
                # A scheduled coordinator batches activity instead of replying to every event.
                continue
            if turn > p["max_turns"] or root["ts"] + p["ttl"] <= self.now:
                continue
            activity = self.activity(m)
            if activity["reason"]:
                reasons.append(activity["reason"])
                continue
            # Give a specialist the first opportunity; balance equivalent
            # candidates by the number of turns reserved within this hour.
            candidates.append((p["listen"] == "coordinate", activity["turns_last_hour"], m))
        if not candidates:
            if reasons:
                msg["follow_reason"] = "未主动跟进 · " + reasons[0]
            return
        if self.room.queue_full():
            msg["follow_reason"] = "未主动跟进 · 群待办已满"
            return
        chosen = min(candidates, key=lambda row: row[:2])[2]
        key, p = chosen["id"], chosen["policy"]
        if task_event:
            self.data["messages"].append(msg)
        self.reserve(chosen)
        max_turns, deadline = p["max_turns"], root["ts"] + p["ttl"]
        if previous:
            max_turns = min(max_turns, previous["max_turns"])
            deadline = min(deadline, previous["expires"])
        if task_event:
            max_turns = 1
        msg.update(thread=root["id"], follow_reason=f"{chosen['name']} 主动跟进 · {turn}/{max_turns}")
        d = self.room.assign(msg, key, hop=turn)
        d.update(proactive=True, turn=turn, max_turns=max_turns, coordinator=p["listen"] == "coordinate",
                 expires=deadline, root_message_id=root["id"], root_author=root["author"])

    def brief(self, focus=()):
        # Public metadata only, bounded independently of room size.
        # Several changes can share a timestamp; favor later insertions on ties.
        projects = sorted((p for p in reversed(self.room.board.projects) if not p["archived"]),
                          key=lambda p: p["updated_at"], reverse=True)
        tasks = sorted((t for t in reversed(self.room.board.tasks.values()) if not t["done"]),
                       key=lambda t: (t["id"] in focus, t["updated_at"]), reverse=True)
        return {
            "projects": [dict(id=p["id"], name=p["name"], goal=p["goal"][:240]) for p in projects[:8]],
            "tasks": [dict(id=t["id"], text=t["text"][:240], status=t["status"], target=t["target"],
                           due=t["due"], priority=t["priority"], project_id=t["project_id"])
                      for t in tasks[:16]],
        }
