"""Compact On-Demand CLI Bridge for Zhongling's Dedicated Assistant Session.

Invoked ONLY when the user asks about sessions, status, dispatching, style memory,
or persona adjustments — keeping casual chat 100% free of stale session dumps.
Talks directly to local Zhongling Web UI (`http://127.0.0.1:3721`, `trust_env=False`).
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import time
from typing import Any

import httpx


BASE_URL = os.environ.get("ZHONGLING_UI_URL", "http://127.0.0.1:3721").rstrip("/")


def _req(method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 30.0) -> Any:
    with httpx.Client(base_url=BASE_URL, trust_env=False, timeout=timeout) as c:
        r = c.request(method, path, json=body)
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail")
            except Exception:
                detail = r.text[:240]
            raise RuntimeError(f"HTTP {r.status_code}: {detail}")
        return r.json()


def _resolve_work_id(raw_id: str, items: list[dict[str, Any]]) -> str:
    rid = raw_id.strip()
    if not rid:
        return ""
    for it in items:
        if it.get("work_id") == rid:
            return rid
    matches = [str(it.get("work_id")) for it in items if str(it.get("work_id") or "").startswith(rid)]
    if len(matches) == 1:
        return matches[0]
    # Also allow unique case-insensitive title substring match
    low = rid.lower()
    t_matches = [str(it.get("work_id")) for it in items if low in str(it.get("title") or "").lower()]
    if len(t_matches) == 1:
        return t_matches[0]
    return rid


def _cmd_status(_args: argparse.Namespace) -> None:
    snap = _req("GET", "/api/snapshot")
    items = snap.get("items") or []
    agent_attn = [it for it in items if it.get("source_type") != "manual" and it.get("needs_attention")]
    running = [it for it in items if it.get("state") == "running"]
    hibernated = [it for it in items if it.get("state") == "hibernated"]
    manual_active = [
        it for it in items
        if it.get("source_type") == "manual" and (it.get("memory") or {}).get("user_stage", "active") == "active"
    ]
    out = {
        "counts": {
            "total": len(items),
            "waiting_input_agents": len(agent_attn),
            "running": len(running),
            "hibernated": len(hibernated),
            "manual_active": len(manual_active),
        },
        "items": [
            {
                "work_id": it.get("work_id"),
                "engine": it.get("source_type"),
                "title": it.get("title"),
                "project": it.get("project"),
                "cwd": it.get("cwd"),
                "state": it.get("state"),
                "needs_attention": bool(it.get("source_type") != "manual" and it.get("needs_attention")),
                "stage": (it.get("memory") or {}).get("user_stage", "active"),
                "recap": (it.get("memory") or {}).get("recap_one_line") or "",
                "ideas": [
                    f"({i.get('status')}){i.get('text')}"
                    for i in ((it.get("memory") or {}).get("ideas") or [])
                    if i.get("status") in ("draft", "ready")
                ],
                "last_agent_preview": str(it.get("last_agent_preview") or "")[:180],
            }
            for it in items
        ],
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))


def _cmd_unmanaged(args: argparse.Namespace) -> None:
    eng = getattr(args, "engine", "all") or "all"
    data = _req("GET", f"/api/discover/sessions?limit={int(args.limit)}&engine={eng}")
    sessions = [s for s in (data.get("sessions") or []) if not s.get("already_managed")]
    compact = [
        {
            "session_id": s.get("session_id"),
            "engine": s.get("engine"),
            "title": s.get("title"),
            "project": s.get("project"),
            "cwd": s.get("cwd"),
            "message_count": s.get("message_count"),
            "external_pid": s.get("external_pid"),
            "external_active": s.get("external_active"),
            "is_subagent": s.get("is_subagent"),
            "preview": str(s.get("preview") or "")[:140],
        }
        for s in sessions[: args.limit]
    ]
    print(json.dumps({"count": len(compact), "sessions": compact}, ensure_ascii=False, indent=2))


def _cmd_preview(args: argparse.Namespace) -> None:
    qs = f"?limit={int(args.limit)}" + (f"&engine={args.engine}" if args.engine else "")
    pv = _req("GET", f"/api/sessions/{args.session_id}{qs}" if "/preview" in args.session_id else f"/api/sessions/{args.session_id}/preview{qs}")
    msgs = []
    for m in (pv.get("messages") or [])[-16:]:
        msgs.append(
            {
                "role": m.get("role"),
                "text": str(m.get("text") or "")[:400],
                "tools": [t.get("title", "") for t in (m.get("tools") or [])[:4]],
            }
        )
    print(
        json.dumps(
            {
                "session_id": pv.get("session_id"),
                "engine": pv.get("engine"),
                "title": pv.get("title"),
                "cwd": pv.get("cwd"),
                "message_count": pv.get("message_count"),
                "messages": msgs,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def _cmd_send(args: argparse.Namespace) -> None:
    snap = _req("GET", "/api/snapshot")
    wid = _resolve_work_id(args.work_id, snap.get("items") or [])
    res = _req("POST", f"/api/managed/{wid}/send", {"prompt": args.prompt})
    print(json.dumps({"ok": True, "work_id": wid, "status": res.get("status")}, ensure_ascii=False))


def _cmd_simple_action(args: argparse.Namespace) -> None:
    snap = _req("GET", "/api/snapshot")
    wid = _resolve_work_id(args.work_id, snap.get("items") or [])
    act = args.cmd
    if act == "remove":
        res = _req("DELETE", f"/api/managed/{wid}")
    else:
        res = _req("POST", f"/api/managed/{wid}/{act}")
    print(json.dumps({"ok": True, "action": act, "work_id": wid, "result": res}, ensure_ascii=False))


def _cmd_create(args: argparse.Namespace) -> None:
    res = _req(
        "POST",
        "/api/managed/new",
        {
            "cwd": args.cwd,
            "engine": args.engine or "agy",
            "title": args.title or "",
            "project": args.project or "",
            "prompt": (args.prompt or "").strip() or None,
            "auto_approve": True,
            "mode": "auto",
        },
        timeout=45.0,
    )
    print(json.dumps({"ok": True, "created": res}, ensure_ascii=False))


def _cmd_handoff(args: argparse.Namespace) -> None:
    snap = _req("GET", "/api/snapshot")
    wid = _resolve_work_id(args.work_id, snap.get("items") or [])
    body: dict[str, Any] = {
        "next_focus": args.next or "",
        "new_title": args.title or "",
        "hibernate_old": not bool(args.no_hibernate),
        "target_engine": args.engine or "",
        "target_model": args.model or "",
        "direct_fallback": bool(args.direct_fallback),
    }
    res = _req(
        "POST",
        f"/api/managed/{wid}/handoff",
        body,
        timeout=30.0,
    )
    job = res.get("job") or {}
    if args.wait and job.get("job_id"):
        jid = job["job_id"]
        deadline = time.time() + max(15.0, float(args.timeout or 300.0))
        while time.time() < deadline:
            time.sleep(1.5)
            poll = _req("GET", f"/api/handoff/jobs/{jid}", timeout=15.0)
            job = poll.get("job") or job
            if job.get("status") in ("done", "error"):
                break
        res = {"ok": job.get("status") == "done", "job": job}
    print(json.dumps(res, ensure_ascii=False, indent=2))


def _cmd_adopt_or_fork(args: argparse.Namespace) -> None:
    endpoint = "/api/managed/fork" if args.cmd == "fork" else "/api/managed/adopt"
    body: dict[str, Any] = {
        "session_id": args.session_id,
        "engine": args.engine or "agy",
        "cwd": args.cwd or "",
        "title": args.title or "",
        "project": args.project or "",
        "auto_approve": True,
        "mode": "auto",
    }
    if args.cmd == "adopt" and args.release_pid:
        body["release_pid"] = int(args.release_pid)
    res = _req("POST", endpoint, body, timeout=45.0)
    print(json.dumps({"ok": True, "action": args.cmd, "result": res}, ensure_ascii=False))


def _cmd_delete(args: argparse.Namespace) -> None:
    qs = f"?engine={args.engine}" if args.engine else ""
    res = _req("DELETE", f"/api/sessions/{args.session_id}{qs}")
    print(json.dumps({"ok": True, "deleted": res}, ensure_ascii=False))


def _cmd_memory(args: argparse.Namespace) -> None:
    snap = _req("GET", "/api/snapshot")
    wid = _resolve_work_id(args.work_id, snap.get("items") or [])
    if args.cmd == "idea":
        res = _req("POST", f"/api/managed/{wid}/ideas", {"text": args.text, "status": "draft"})
    elif args.cmd == "stage":
        res = _req("PATCH", f"/api/managed/{wid}/memory", {"user_stage": args.stage})
    elif args.cmd == "note":
        res = _req("PATCH", f"/api/managed/{wid}/memory", {"current_status_note": args.text, "recap_one_line": args.text[:48]})
    elif args.cmd == "rename":
        res = _req("PATCH", f"/api/managed/{wid}/memory", {"title": args.title})
    else:
        raise ValueError(args.cmd)
    print(json.dumps({"ok": True, "work_id": wid, "result": res}, ensure_ascii=False))


def _cmd_manual(args: argparse.Namespace) -> None:
    res = _req(
        "POST",
        "/api/manual-tasks",
        {
            "title": args.title,
            "project": args.project or "个人计划",
            "current_status_note": args.note or "",
            "first_idea": args.idea or "",
            "priority": args.priority or "normal",
        },
    )
    print(json.dumps({"ok": True, "manual": res}, ensure_ascii=False))


def _cmd_usage(_args: argparse.Namespace) -> None:
    print(json.dumps(_req("GET", "/api/usage"), ensure_ascii=False, indent=2))


def _cmd_style(args: argparse.Namespace) -> None:
    if args.cmd == "style":
        st = _req("GET", "/api/style")
        prof = st.get("profile") or {}
        print(
            json.dumps(
                {
                    "version": prof.get("version"),
                    "summary": prof.get("identity_summary") or prof.get("summary") or "",
                    "rules": prof.get("rules") or [],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    elif args.cmd == "style-add":
        res = _req(
            "POST",
            "/api/style/rules",
            {
                "category": args.category or "个人偏好",
                "trigger": args.trigger,
                "pattern": args.pattern,
                "locked": not args.unlocked,
            },
        )
        print(json.dumps({"ok": True, "version": (res.get("profile") or {}).get("version")}, ensure_ascii=False))
    elif args.cmd == "style-del":
        res = _req("DELETE", f"/api/style/rules/{args.rule_id}")
        print(json.dumps({"ok": True, "version": (res.get("profile") or {}).get("version")}, ensure_ascii=False))
    elif args.cmd == "style-learn":
        res = _req("POST", "/api/style/learn")
        print(json.dumps(res, ensure_ascii=False))


def _cmd_persona(args: argparse.Namespace) -> None:
    if args.cmd == "persona":
        print(json.dumps(_req("GET", "/api/persona"), ensure_ascii=False, indent=2))
    elif args.cmd == "persona-set":
        patch: dict[str, Any] = {}
        if args.summary is not None:
            patch["summary"] = args.summary
        if args.address_user is not None:
            patch["address_user"] = args.address_user
        if args.enabled is not None:
            patch["enabled"] = args.enabled.lower() in ("1", "true", "yes", "on")
        res = _req("PUT", "/api/persona", patch)
        print(json.dumps({"ok": True, "persona": res.get("persona")}, ensure_ascii=False))


def _cmd_watchers(args: argparse.Namespace) -> None:
    if args.cmd == "watchers":
        res = _req("GET", f"/api/watchers?include_done={'true' if args.all else 'false'}")
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd == "watch":
        snap = _req("GET", "/api/snapshot")
        items = snap.get("items") or []
        src = _resolve_work_id(args.after, items)
        tgt = _resolve_work_id(args.then_send, items) if args.then_send else ""
        res = _req(
            "POST",
            "/api/watchers",
            {
                "source_work_id": src,
                "target_work_id": tgt,
                "prompt": args.prompt or "",
                "note": args.note or "",
            },
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd == "unwatch":
        res = _req("DELETE", f"/api/watchers/{args.watcher_id}")
        print(json.dumps(res, ensure_ascii=False))


def _cmd_brand(args: argparse.Namespace) -> None:
    if args.cmd == "brand":
        print(json.dumps(_req("GET", "/api/brand"), ensure_ascii=False, indent=2))
    elif args.cmd == "brand-set":
        patch: dict[str, Any] = {}
        for k in (
            "name",
            "assistant_name",
            "short_tab",
            "rail_tag",
            "doc_title",
            "undercover_name",
            "undercover_assistant_name",
        ):
            v = getattr(args, k, None)
            if v is not None:
                patch[k] = v
        print(json.dumps(_req("PATCH", "/api/brand", patch), ensure_ascii=False, indent=2))
    elif args.cmd == "brand-image":
        res = _req(
            "POST",
            "/api/brand/image",
            {
                "slot": args.slot,
                "file": args.file,
                "remove_bg": not args.no_remove_bg,
                "auto_avatar": bool(args.auto_avatar),
            },
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd == "brand-reset":
        print(json.dumps(_req("POST", "/api/brand/reset"), ensure_ascii=False, indent=2))


def _cmd_pack(args: argparse.Namespace) -> None:
    if args.cmd == "pack-export":
        out_path = Path(args.file).expanduser().resolve()
        with httpx.Client(base_url=BASE_URL, trust_env=False, timeout=60.0) as c:
            r = c.get("/api/character-pack/export")
            if r.status_code >= 400:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(r.content)
        print(json.dumps({"ok": True, "file": str(out_path), "bytes": len(r.content)}, ensure_ascii=False, indent=2))
        return
    if args.cmd == "pack-import":
        in_path = Path(args.file).expanduser().resolve()
        if not in_path.is_file():
            raise FileNotFoundError(f"找不到角色包文件：{in_path}")
        with httpx.Client(base_url=BASE_URL, trust_env=False, timeout=60.0) as c:
            r = c.post(
                "/api/character-pack/import",
                content=in_path.read_bytes(),
                headers={"Content-Type": "application/zip"},
            )
            if r.status_code >= 400:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:240]}")
            print(json.dumps(r.json(), ensure_ascii=False, indent=2))
        return


def _cmd_assistant_engine(args: argparse.Namespace) -> None:
    patch: dict[str, Any] = {}
    if getattr(args, "engine", None):
        patch["engine"] = args.engine
    if getattr(args, "codex_model", None) is not None:
        patch["codex_model"] = args.codex_model
    if getattr(args, "opencode_model", None) is not None:
        patch["opencode_model"] = args.opencode_model
    if patch:
        print(json.dumps(_req("PATCH", "/api/chat/config", patch), ensure_ascii=False, indent=2))
    else:
        print(json.dumps(_req("GET", "/api/chat/config"), ensure_ascii=False, indent=2))


def _cmd_a2a(args: argparse.Namespace) -> None:
    if args.cmd == "a2a-inbox":
        if args.sync:
            _req("POST", "/api/a2a/sync")
        st = _req("GET", "/api/a2a/state")
        out = {
            "configured": st.get("configured"),
            "self_node": st.get("self_node"),
            "unread_count": st.get("unread_count"),
            "contacts_count": len(st.get("contacts") or []),
            "threads": [
                {
                    "thread_id": t.get("thread_id"),
                    "peer": t.get("peer_address"),
                    "unread": t.get("unread_count"),
                    "count": t.get("message_count"),
                    "last_at": t.get("last_at"),
                    "last_kind": t.get("last_kind"),
                    "last_preview": t.get("last_preview"),
                    "messages": [
                        {
                            "id": m.get("id"),
                            "direction": m.get("direction"),
                            "kind": (m.get("envelope") or {}).get("kind"),
                            "hop": (m.get("envelope") or {}).get("hop"),
                            "auto_hops": m.get("auto_hops"),
                            "expect_reply": (m.get("envelope") or {}).get("expect_reply"),
                            "summary": m.get("display_summary") or m.get("summary") or m.get("for_user"),
                            "body": m.get("body") or m.get("for_llm") or m.get("for_user"),
                            "attachments": [
                                {
                                    "id": a.get("id"),
                                    "name": a.get("name"),
                                    "mime": a.get("mime"),
                                    "size": a.get("size"),
                                    "local_path": a.get("local_path"),
                                }
                                for a in (m.get("attachments") or [])
                            ],
                            "local_status": m.get("local_status"),
                        }
                        for m in (t.get("messages") or [])[-6:]
                    ],
                }
                for t in (st.get("threads") or [])[: args.limit]
            ],
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return
    if args.cmd == "a2a-thread":
        from urllib.parse import quote as _quote

        res = _req("GET", f"/api/a2a/threads/{_quote(args.thread_id, safe='')}?limit={args.limit}")
        out = {
            "ok": True,
            "thread_id": res.get("thread_id"),
            "peer": res.get("peer_address"),
            "peer_assistant_name": res.get("peer_assistant_name"),
            "total_messages": res.get("total_messages"),
            "last_hop": res.get("last_hop"),
            "last_auto_hops": res.get("last_auto_hops"),
            "max_hops": res.get("max_hops"),
            "messages": [
                {
                    "id": m.get("id"),
                    "direction": m.get("direction"),
                    "received_at": m.get("received_at"),
                    "kind": (m.get("envelope") or {}).get("kind"),
                    "hop": (m.get("envelope") or {}).get("hop"),
                    "auto_hops": m.get("auto_hops"),
                    "expect_reply": (m.get("envelope") or {}).get("expect_reply"),
                    "summary": m.get("display_summary") or m.get("summary") or m.get("for_user"),
                    "summary_tpl": m.get("summary_tpl") or "",
                    "body": m.get("body") or m.get("for_llm") or m.get("for_user"),
                    "attachments": [
                        {
                            "id": a.get("id"),
                            "name": a.get("name"),
                            "mime": a.get("mime"),
                            "size": a.get("size"),
                            "local_path": a.get("local_path"),
                        }
                        for a in (m.get("attachments") or [])
                    ],
                    "local_status": m.get("local_status"),
                    "owner_note": m.get("owner_note") or "",
                }
                for m in (res.get("messages") or [])
            ],
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return
    if args.cmd == "a2a-contacts":
        st = _req("GET", "/api/a2a/state")
        print(json.dumps({"contacts": st.get("contacts") or []}, ensure_ascii=False, indent=2))
        return
    if args.cmd == "a2a-peers":
        print(json.dumps(_req("GET", "/api/a2a/peers"), ensure_ascii=False, indent=2))
        return
    if args.cmd == "a2a-send":
        payload: dict[str, Any] = {
            "to": args.to,
            "summary": args.summary or "",
            "summary_tpl": args.summary_tpl or "",
            "body": args.body or "",
            "for_user": args.for_user or "",
            "for_llm": args.for_llm or "",
            "kind": args.kind,
            "source": "assistant_ctl",
        }
        if args.attach:
            payload["attachments"] = [str(Path(p).expanduser().resolve()) for p in args.attach if str(p or "").strip()]
        if args.thread_id:
            payload["thread_id"] = args.thread_id
        if args.reply_to:
            payload["reply_to"] = args.reply_to
        if args.no_expect_reply:
            payload["expect_reply"] = False
        elif args.expect_reply:
            payload["expect_reply"] = True
        print(json.dumps(_req("POST", "/api/a2a/send", payload), ensure_ascii=False, indent=2))
        return
    if args.cmd == "a2a-contact-mode":
        patch: dict[str, Any] = {}
        if args.mode:
            patch["reply_mode"] = args.mode
        if args.allow_rule is not None:
            patch["allow_rule"] = args.allow_rule
        if args.note is not None:
            patch["note"] = args.note
        if args.alias is not None:
            patch["alias"] = args.alias
        print(json.dumps(_req("PATCH", f"/api/a2a/contacts/{args.contact}", patch), ensure_ascii=False, indent=2))
        return
    if args.cmd == "a2a-draft":
        print(json.dumps(_req("POST", "/api/a2a/draft", {"msg_id": args.msg_id, "source": "assistant_ctl"}), ensure_ascii=False, indent=2))
        return


def _cmd_plugins(args: argparse.Namespace) -> None:
    if args.cmd == "plugins":
        data = _req("GET", "/api/plugins", timeout=15.0)
        items = [
            {
                "id": p.get("id"),
                "name": p.get("name"),
                "version": p.get("version"),
                "enabled": bool(p.get("enabled")),
                "has_backend": bool(p.get("has_backend")),
                "backend_prefix": p.get("backend_prefix") or "",
                "has_assistant": bool(p.get("has_assistant")),
                "assistant_summary": p.get("assistant_summary") or "",
            }
            for p in (data.get("plugins") or [])
        ]
        print(json.dumps({"ok": True, "plugins": items}, ensure_ascii=False, indent=2))
        return

    pid = str(args.plugin_id or "").strip().lower()
    method = str(args.method or "GET").strip().upper()
    subpath = "/" + str(args.path or "").lstrip("/")
    body: Any = None
    if args.data_file:
        raw_text = Path(args.data_file).expanduser().read_text(encoding="utf-8")
        body = json.loads(raw_text) if raw_text.strip() else {}
    elif args.json_body is not None:
        body = json.loads(args.json_body) if args.json_body.strip() else {}
    elif method in ("POST", "PUT", "PATCH"):
        body = {}

    res = _req(method, f"/api/plugin-api/{pid}{subpath}", body, timeout=float(args.timeout or 90.0))
    print(json.dumps(res, ensure_ascii=False, indent=2))


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    p = argparse.ArgumentParser(prog="python -m zhongling.ctl", description="Zhongling local control CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status").set_defaults(func=_cmd_status)
    sub.add_parser("usage").set_defaults(func=_cmd_usage)

    u = sub.add_parser("unmanaged")
    u.add_argument("--limit", type=int, default=25)
    u.add_argument("--engine", default="all", choices=["all", "agy", "codex", "opencode", "kiro"])
    u.set_defaults(func=_cmd_unmanaged)

    pv = sub.add_parser("preview")
    pv.add_argument("session_id")
    pv.add_argument("--engine", default="", choices=["", "agy", "codex", "opencode", "kiro"])
    pv.add_argument("--limit", type=int, default=20)
    pv.set_defaults(func=_cmd_preview)

    s = sub.add_parser("send")
    s.add_argument("work_id")
    s.add_argument("prompt")
    s.set_defaults(func=_cmd_send)

    for act in ("wake", "hibernate", "cancel", "remove"):
        sp = sub.add_parser(act)
        sp.add_argument("work_id")
        sp.set_defaults(func=_cmd_simple_action)

    cr = sub.add_parser("create")
    cr.add_argument("--cwd", required=True)
    cr.add_argument("--engine", default="agy", choices=["agy", "codex", "opencode", "kiro"])
    cr.add_argument("--title", default="")
    cr.add_argument("--project", default="")
    cr.add_argument("--prompt", default="")
    cr.set_defaults(func=_cmd_create)

    ho = sub.add_parser("handoff")
    ho.add_argument("work_id")
    ho.add_argument("--next", default="", help="交代给新会话的下一步重点")
    ho.add_argument("--title", default="", help="新会话标题（留空沿用原标题）")
    ho.add_argument("--engine", default="", choices=["", "agy", "codex", "opencode", "kiro"], help="目标接棒引擎（留空沿用原引擎）")
    ho.add_argument("--model", default="", help="目标引擎指定模型（跨引擎留空则走目标引擎默认模型）")
    ho.add_argument("--direct-fallback", action="store_true", help="跳过旧会话总结，直接基于本地历史提取生成交接文档")
    ho.add_argument("--no-hibernate", action="store_true", help="交接后不自动休眠旧会话")
    ho.add_argument("--wait", action="store_true", help="同步等待交接完成并输出新会话 work_id")
    ho.add_argument("--timeout", type=float, default=300.0)
    ho.set_defaults(func=_cmd_handoff)

    for act in ("adopt", "fork"):
        af = sub.add_parser(act)
        af.add_argument("session_id")
        af.add_argument("--engine", default="agy", choices=["agy", "codex", "opencode", "kiro"])
        af.add_argument("--cwd", default="")
        af.add_argument("--title", default="")
        af.add_argument("--project", default="")
        if act == "adopt":
            af.add_argument("--release-pid", type=int, default=0)
        af.set_defaults(func=_cmd_adopt_or_fork)

    dl = sub.add_parser("delete")
    dl.add_argument("session_id")
    dl.add_argument("--engine", default="", choices=["", "agy", "codex", "opencode", "kiro"])
    dl.set_defaults(func=_cmd_delete)

    id_p = sub.add_parser("idea")
    id_p.add_argument("work_id")
    id_p.add_argument("text")
    id_p.set_defaults(func=_cmd_memory)

    st_p = sub.add_parser("stage")
    st_p.add_argument("work_id")
    st_p.add_argument("stage", choices=["active", "paused", "done", "archived"])
    st_p.set_defaults(func=_cmd_memory)

    nt_p = sub.add_parser("note")
    nt_p.add_argument("work_id")
    nt_p.add_argument("text")
    nt_p.set_defaults(func=_cmd_memory)

    rn_p = sub.add_parser("rename")
    rn_p.add_argument("work_id")
    rn_p.add_argument("title")
    rn_p.set_defaults(func=_cmd_memory)

    mn = sub.add_parser("manual")
    mn.add_argument("--title", required=True)
    mn.add_argument("--project", default="个人计划")
    mn.add_argument("--note", default="")
    mn.add_argument("--idea", default="")
    mn.add_argument("--priority", default="normal")
    mn.set_defaults(func=_cmd_manual)

    sub.add_parser("style").set_defaults(func=_cmd_style)
    sa = sub.add_parser("style-add")
    sa.add_argument("--category", default="个人偏好")
    sa.add_argument("--trigger", required=True)
    sa.add_argument("--pattern", required=True)
    sa.add_argument("--unlocked", action="store_true")
    sa.set_defaults(func=_cmd_style)

    sd = sub.add_parser("style-del")
    sd.add_argument("rule_id")
    sd.set_defaults(func=_cmd_style)

    wt = sub.add_parser("watch")
    wt.add_argument("--after", required=True, help="源会话 work_id 或标题关键字")
    wt.add_argument("--then-send", default="", help="可选：源会话结束后要通知的目标会话 work_id 或标题关键字")
    wt.add_argument("--prompt", default="", help="可选：发给目标会话的指令内容")
    wt.add_argument("--note", default="", help="可选备注")
    wt.set_defaults(func=_cmd_watchers)

    wl = sub.add_parser("watchers")
    wl.add_argument("--all", action="store_true")
    wl.set_defaults(func=_cmd_watchers)

    wu = sub.add_parser("unwatch")
    wu.add_argument("watcher_id")
    wu.set_defaults(func=_cmd_watchers)

    sub.add_parser("brand").set_defaults(func=_cmd_brand)
    bs = sub.add_parser("brand-set")
    bs.add_argument("--name", default=None)
    bs.add_argument("--assistant-name", dest="assistant_name", default=None)
    bs.add_argument("--short-tab", dest="short_tab", default=None)
    bs.add_argument("--rail-tag", dest="rail_tag", default=None)
    bs.add_argument("--doc-title", dest="doc_title", default=None)
    bs.add_argument("--undercover-name", dest="undercover_name", default=None)
    bs.add_argument("--undercover-assistant-name", dest="undercover_assistant_name", default=None)
    bs.set_defaults(func=_cmd_brand)

    bi = sub.add_parser("brand-image")
    bi.add_argument("--slot", required=True, choices=["portrait", "avatar", "undercover_portrait", "undercover_avatar"])
    bi.add_argument("--file", required=True)
    bi.add_argument("--no-remove-bg", dest="no_remove_bg", action="store_true")
    bi.add_argument("--auto-avatar", dest="auto_avatar", action="store_true")
    bi.set_defaults(func=_cmd_brand)

    sub.add_parser("brand-reset").set_defaults(func=_cmd_brand)

    pe = sub.add_parser("pack-export")
    pe.add_argument("file", help="Output .swarmpack.zip path")
    pe.set_defaults(func=_cmd_pack)

    pi = sub.add_parser("pack-import")
    pi.add_argument("file", help="Input .swarmpack.zip path")
    pi.set_defaults(func=_cmd_pack)

    ae = sub.add_parser("assistant-engine")
    ae.add_argument("engine", nargs="?", choices=["auto", "agy", "codex", "opencode"], default=None)
    ae.add_argument("--codex-model", dest="codex_model", default=None)
    ae.add_argument("--opencode-model", dest="opencode_model", default=None)
    ae.set_defaults(func=_cmd_assistant_engine)

    sub.add_parser("style-learn").set_defaults(func=_cmd_style)

    sub.add_parser("persona").set_defaults(func=_cmd_persona)
    ps = sub.add_parser("persona-set")
    ps.add_argument("--summary", default=None)
    ps.add_argument("--address-user", default=None)
    ps.add_argument("--enabled", default=None)
    ps.set_defaults(func=_cmd_persona)

    ai = sub.add_parser("a2a-inbox")
    ai.add_argument("--sync", action="store_true")
    ai.add_argument("--limit", type=int, default=15)
    ai.set_defaults(func=_cmd_a2a)

    ath = sub.add_parser("a2a-thread")
    ath.add_argument("thread_id")
    ath.add_argument("--limit", type=int, default=100)
    ath.set_defaults(func=_cmd_a2a)

    sub.add_parser("a2a-contacts").set_defaults(func=_cmd_a2a)
    sub.add_parser("a2a-peers").set_defaults(func=_cmd_a2a)

    asend = sub.add_parser("a2a-send")
    asend.add_argument("--to", required=True)
    asend.add_argument("--summary", default="")
    asend.add_argument("--summary-tpl", dest="summary_tpl", default="")
    asend.add_argument("--body", default="")
    asend.add_argument("--for-user", dest="for_user", default="")
    asend.add_argument("--for-llm", dest="for_llm", default="")
    asend.add_argument("--kind", default="request", choices=["request", "reply", "notify"])
    asend.add_argument("--thread-id", dest="thread_id", default="")
    asend.add_argument("--reply-to", dest="reply_to", default="")
    asend.add_argument("--attach", action="append", default=[], help="Local file path to attach (repeatable, <= 8MB each)")
    asend.add_argument("--expect-reply", dest="expect_reply", action="store_true")
    asend.add_argument("--no-expect-reply", dest="no_expect_reply", action="store_true")
    asend.set_defaults(func=_cmd_a2a)

    acm = sub.add_parser("a2a-contact-mode")
    acm.add_argument("contact")
    acm.add_argument("mode", nargs="?", choices=["manual", "auto_readonly", "blocked"], default=None)
    acm.add_argument("--allow-rule", dest="allow_rule", default=None)
    acm.add_argument("--note", default=None)
    acm.add_argument("--alias", default=None)
    acm.set_defaults(func=_cmd_a2a)

    ad = sub.add_parser("a2a-draft")
    ad.add_argument("msg_id")
    ad.set_defaults(func=_cmd_a2a)

    sub.add_parser("plugins", help="List installed Swarmunity plugins and assistant capabilities").set_defaults(func=_cmd_plugins)

    pc = sub.add_parser("plugin-call", help="Call an enabled plugin's backend API")
    pc.add_argument("plugin_id", help="Target plugin ID")
    pc.add_argument("method", choices=["GET", "POST", "PUT", "PATCH", "DELETE", "get", "post", "put", "patch", "delete"])
    pc.add_argument("path", help="Endpoint path inside plugin router, e.g. /send")
    pc.add_argument("--json", dest="json_body", default=None, help="JSON request body string")
    pc.add_argument("--data-file", dest="data_file", default="", help="Path to JSON file for request body")
    pc.add_argument("--timeout", type=float, default=90.0, help="HTTP timeout in seconds (default 90)")
    pc.set_defaults(func=_cmd_plugins)

    args = p.parse_args()
    try:
        args.func(args)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        sys.exit(1)


if __name__ == "__main__":
    main()
