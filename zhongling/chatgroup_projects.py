"""Shared project and task records, committed with the room's delivery receipts.

A board is another view over space items. Only an explicit dispatch makes an
assignment. Publishing a result leaves a separate acceptance step for a human.
"""
from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

from fastapi import HTTPException

from .chatgroup_common import TERMINAL, field, require, uid

if TYPE_CHECKING:
    from .chatgroup import Room


TASK_FIELDS = {"text", "project_id", "target", "priority", "due", "note", "status"}
STATUSES = ("todo", "doing", "blocked", "review", "done")


def _optional(value, limit, label):
    return "" if value == "" else field(value, limit, label)


def _check_revision(record, body):
    version = body.get("revision")
    require(type(version) is int and version == record["revision"],
            "其他成员已更新此记录，请刷新核对后再提交", 409)


def _day(value):
    if value == "":
        return ""
    try:
        if isinstance(value, str) and date.fromisoformat(value).isoformat() == value:
            return value
    except ValueError:
        pass
    raise HTTPException(400, "截止日期需为有效的 YYYY-MM-DD 日期")


def _entry(item, by, now, event):
    """Keep a short public progress log, never engine output or private drafts."""
    item["updated_at"] = now
    item["done"] = item["status"] == "done"
    item["revision"] += 1
    entry = dict(by=by, ts=now, status=item["status"], target=item["target"],
                 note=item["note"], event=event)
    item["history"] = [*item["history"][-7:], entry]


def _upgrade(item):
    # Version 1 space tasks had only a boolean and no project association.
    if "revision" not in item:
        item.update(project_id="", due="", priority="normal", note="", history=[], revision=0,
                    status="done" if item["done"] else "todo", execution=None)
        _entry(item, item["author"], item["ts"], "created")


class ProjectBoard:
    def __init__(self, room: Room):
        self.room = room
        self.projects = room.room.setdefault("projects", [])
        self.by_id = {p["id"]: p for p in self.projects}
        self.tasks = {s["id"]: s for s in room.room["space"] if s["kind"] == "task"}
        for task in self.tasks.values():
            _upgrade(task)

    def project_view(self, p):
        return {**p, "can_edit": self.room.host or p["author"] == self.room.me}

    def task_view(self, item):
        if item["kind"] != "task":
            return item
        project = self.by_id.get(item["project_id"], {})
        person = self.room.members.get(item["target"], {})
        authorized = (self.room.host or item["author"] == self.room.me
                      or project.get("author") == self.room.me
                      or (person.get("active", False) and person["node_id"] == self.room.node))
        locked = project.get("archived") or (item["execution"] and item["execution"]["state"] not in TERMINAL)
        editable = authorized and not locked
        actionable = item["status"] not in ("done", "review")
        return {
            **item, "can_edit": editable, "can_claim": not item["target"] and not locked and actionable,
            "can_dispatch": editable and actionable and not self.room.frozen
                            and person.get("kind") == "agent" and person["active"],
        }

    def project(self, body, creating):
        if creating:
            require(len(self.projects) < 64, "房间项目已达上限", 409)
            p = dict(id=uid("p"), author=self.room.me, ts=self.room.now,
                     goal="", archived=False, revision=0)
        else:
            p = self.by_id.get(field(body.get("project_id"), 48, "项目 ID"))
            require(p, "找不到本群项目", 409)
            require(self.project_view(p)["can_edit"], "仅房主或项目创建者能修改项目", 403)
            _check_revision(p, body)
            require(any(k in body for k in ("name", "goal", "archived")), "请选择要修改的字段")
            if "archived" in body:
                require(type(body["archived"]) is bool, "归档标记无效")
                if body["archived"]:
                    require(not any(t["project_id"] == p["id"] and not t["done"] for t in self.tasks.values()),
                            "项目仍有未完成任务，请先完成或移出", 409)
                p["archived"] = body["archived"]
        if creating or "name" in body:
            name = field(body.get("name"), 48, "项目名称")
            require(not any(old is not p and old["name"].casefold() == name.casefold() for old in self.projects),
                    "项目名称已存在", 409)
            p["name"] = name
        if "goal" in body:
            p["goal"] = _optional(body["goal"], 500, "项目目标")
        p["revision"] += 1
        p["updated_at"] = self.room.now
        if creating:
            self.projects.append(p)
            self.by_id[p["id"]] = p
        else:
            # The dispatch confirmation covers the project brief too. A client
            # viewing an older goal must refresh before it can send a task.
            for item in self.tasks.values():
                if item["project_id"] == p["id"]:
                    item["revision"] += 1

    def _set_fields(self, item, body):
        if "project_id" in body:
            pid = _optional(body["project_id"], 48, "项目 ID")
            if pid:
                require(pid in self.by_id and not self.by_id[pid]["archived"], "项目不存在或已归档", 409)
            item["project_id"] = pid
        if "target" in body:
            target = _optional(body["target"], 80, "负责人")
            if target and target != item["target"]:
                self.room.member(target)
            item["target"] = target
        if "priority" in body:
            require(body["priority"] in ("high", "normal", "low"), "优先级无效")
            item["priority"] = body["priority"]
        if "due" in body:
            item["due"] = _day(body["due"])
        if "text" in body:
            item["text"] = field(body["text"], 2000, "任务内容")
        if "note" in body:
            item["note"] = _optional(body["note"], 500, "进展说明")
        if "status" in body:
            require(body["status"] in STATUSES, "任务状态无效")
            item["status"] = body["status"]

    def create_task(self, item, body):
        item.update(project_id="", priority="normal", due="", note="", status="todo",
                    execution=None, revision=0, history=[])
        self._set_fields(item, body)
        _entry(item, self.room.me, self.room.now, "created")
        self.tasks[item["id"]] = item

    def change_task(self, op, body, *, coordinator=None):
        item = self.tasks.get(field(body.get("item"), 48, "任务 ID"))
        require(item, "找不到本群任务", 404 if op == "toggle" else 409)
        # Old clients may still send an idempotent toggle without a revision.
        if op != "toggle" or "revision" in body:
            _check_revision(item, body)
        view = self.task_view(item)
        edits = TASK_FIELDS.intersection(body)
        claiming = (op == "task" and view["can_claim"] and edits == {"target"}
                    and body["target"] == self.room.me)
        if not view["can_edit"]:
            require(not self.by_id.get(item["project_id"], {}).get("archived"), "项目已归档", 409)
            require(not item["execution"] or item["execution"]["state"] in TERMINAL,
                    "任务正在执行，请先在讨论中控制该投递", 409)
            require(claiming, "仅房主、项目或任务创建者及负责节点可修改", 403)
        was_blocked = item["status"] == "blocked"
        if op == "dispatch":
            require(view["can_dispatch"], "请选择有效的 Agent，且任务尚未完成或待验收", 409)
            development = body.get("development", False)
            require(type(development) is bool, "开发标志须为布尔值")
            if development:
                target = self.room.member(item["target"])
                require(target["engine"] == "codex" and target.get("role") != "assistant" and
                        target.get("policy", {}).get("allow_development"), "负责人未开放开发申请", 403)
            self._dispatch(item, development, coordinator)
        elif op == "toggle":
            item["status"] = "todo" if item["done"] else "done"
        else:
            require(edits, "请选择要修改的任务字段")
            self._set_fields(item, body)
        actor = coordinator["id"] if coordinator else self.room.me
        _entry(item, actor, self.room.now, "claim" if claiming else op)
        if not was_blocked and item["status"] == "blocked":
            self.room.discussion.task_event(item)

    def _dispatch(self, item, development, coordinator):
        project = self.by_id.get(item["project_id"], {})
        text = item["text"] + ("\n\n进展说明\n" + item["note"] if item["note"] else "")
        # Reuse normal delivery checks, ACL, approval, queue, expiry and steering.
        self.room.post(dict(text=text, targets=[item["target"]], quote=item["message_id"]),
                       result=False, coordinator=coordinator)
        d = self.room.room["deliveries"][-1]
        d["task_id"] = item["id"]
        d["instruction"] = item["text"]
        d["task_brief"] = dict(project=project.get("name", ""), goal=project.get("goal", ""),
                               priority=item["priority"], due=item["due"], note=item["note"])
        if development:
            d["development"] = True
            self.room.enqueue(d)
        item["status"] = "doing"
        item["execution"] = dict(delivery=d["id"], message_id=d["message_id"], result_id="",
                                 state=d["state"], detail=d["detail"], development=development)
        if coordinator:
            d.update(dispatched_by=coordinator["id"], expires=self.room.now + coordinator["policy"]["ttl"])
            item["execution"]["dispatched_by"] = coordinator["id"]

    def reconcile(self):
        """Close a dispatch exactly once, including when a member is revoked or a turn expires."""
        deliveries = {d["id"]: d for d in self.room.room["deliveries"] if d.get("task_id")}
        for item in self.tasks.values():
            active = item["execution"]
            if not active or active["state"] in TERMINAL:
                continue
            d = deliveries[active["delivery"]]
            active.update(state=d["state"], detail=d["detail"], result_id=d.get("result_id", ""))
            if d["state"] in TERMINAL:
                item["status"] = "review" if d["state"] == "done" else "blocked"
                _entry(item, d["target"] if d["state"] == "done" else "system", self.room.now, d["state"])
