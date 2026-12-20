"""Ephemeral Codex Computer-Use Radar Patrol & Notice Board for Zhongling (钟灵).

Periodically (when Windows is idle) or on manual click (local or from phone),
spawns a strictly READ-ONLY, `--ephemeral` Codex session with `computer_use`
to scan selected IM apps (default: 微信, QQ), extract actionable work items
newer than per-chat watermarks, save them to the persistent Radar Board, and
leave ZERO Codex session files behind.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .codex_backend import resolve_codex_runtime
from .config import DATA_DIR, ensure_data_dirs

RADAR_FILE = DATA_DIR / "radar_board.json"
RADAR_SCRATCH_DIR = DATA_DIR / "radar_scratch"

DEFAULT_CONFIG: dict[str, Any] = {
    "targets": ["微信", "QQ"],
    "auto_enabled": False,
    "interval_minutes": 30,
    "idle_minutes": 3,
    "filter_rules": "只关注工作安排、同事/老板/客户找我处理的事项、Bug/评审/交付/待确认问题；跳过纯闲聊、表情包、广告、公众号推送、快递和无关水群。",
    "model": "",
}

OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["scan_summary", "watermarks", "items"],
    "properties": {
        "scan_summary": {
            "type": "string",
            "description": "一句话总结本次扫描了哪些窗口、发现了什么（例如：已扫微信和QQ，发现 2 条工作安排，其余为闲聊已忽略）。",
        },
        "watermarks": {
            "type": "array",
            "description": "本次检查过的每个聊天窗口的最新消息时间与摘要，用于下次去重。",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["source", "chat_name", "last_msg_time", "last_excerpt"],
                "properties": {
                    "source": {"type": "string"},
                    "chat_name": {"type": "string"},
                    "last_msg_time": {"type": "string"},
                    "last_excerpt": {"type": "string"},
                },
            },
        },
        "items": {
            "type": "array",
            "description": "新发现的需要用户安排或处理的工作事项列表；如果没有则返回空数组。",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "source",
                    "chat_name",
                    "sender",
                    "msg_time",
                    "title",
                    "summary",
                    "suggested_prompt",
                    "raw_excerpt",
                    "priority",
                ],
                "properties": {
                    "source": {"type": "string", "description": "来源软件名，如 微信 / QQ"},
                    "chat_name": {"type": "string", "description": "群名或联系人备注名"},
                    "sender": {"type": "string", "description": "具体发消息的人（私聊可与 chat_name 相同）"},
                    "msg_time": {"type": "string", "description": "消息显示时间，如 11:08 或 昨天 18:30"},
                    "title": {"type": "string", "description": "15~28字以内的精炼待办标题"},
                    "summary": {"type": "string", "description": "1~3句话说清楚要做什么、背景、截止时间或对方诉求"},
                    "suggested_prompt": {
                        "type": "string",
                        "description": "如果交给 AI Agent 处理，可直接作为首条消息发出的清晰任务描述",
                    },
                    "raw_excerpt": {"type": "string", "description": "最关键的原话摘录（120字以内）"},
                    "priority": {"type": "string", "enum": ["high", "normal", "low"]},
                },
            },
        },
    },
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _local_now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def get_windows_idle_seconds() -> float:
    """Return seconds since last keyboard/mouse input (Windows GetLastInputInfo + macOS ioreg)."""
    if os.name == "nt":
        try:
            class LASTINPUTINFO(ctypes.Structure):
                _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

            lii = LASTINPUTINFO()
            lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
            if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):  # type: ignore[attr-defined]
                return 0.0
            tick_now = ctypes.windll.kernel32.GetTickCount()  # type: ignore[attr-defined]
            elapsed_ms = (tick_now - lii.dwTime) & 0xFFFFFFFF
            return elapsed_ms / 1000.0
        except Exception:
            return 0.0
    if sys.platform == "darwin":
        try:
            res = subprocess.run(
                ["ioreg", "-c", "IOHIDSystem"],
                capture_output=True,
                text=True,
                timeout=3.0,
            )
            if res.returncode == 0:
                m = re.search(r'"HIDIdleTime"\s*=\s*(\d+)', res.stdout)
                if m:
                    return int(m.group(1)) / 1_000_000_000.0
        except Exception:
            return 0.0
    return 0.0


def _resolve_codex_bin() -> str:
    return resolve_codex_runtime()[0]


def _make_dedup_key(source: str, chat_name: str, msg_time: str, title: str, raw_excerpt: str) -> str:
    basis = "|".join(
        [
            (source or "").strip().lower(),
            (chat_name or "").strip().lower(),
            (msg_time or "").strip().lower(),
            (raw_excerpt or title or "").strip().lower()[:80],
        ]
    )
    return hashlib.sha1(basis.encode("utf-8", errors="ignore")).hexdigest()[:16]


class RadarManager:
    def __init__(self) -> None:
        ensure_data_dirs()
        RADAR_SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._state: dict[str, Any] = self._load_disk()
        self._scanning: bool = False
        self._status_text: str = ""
        self._started_at: str = ""
        self._last_error: str = ""
        self._proc: subprocess.Popen[str] | None = None
        self._cancel_requested: bool = False
        self._stop_evt = threading.Event()
        self._sched_thread = threading.Thread(target=self._scheduler_loop, name="zl-radar-sched", daemon=True)
        self._sched_thread.start()

    def _default_state(self) -> dict[str, Any]:
        return {
            "config": dict(DEFAULT_CONFIG),
            "last_scan_at": "",
            "last_scan_local": "",
            "last_summary": "",
            "watermarks": {},
            "items": [],
            "seen_keys": [],
            "scan_history": [],
        }

    def _load_disk(self) -> dict[str, Any]:
        base = self._default_state()
        if not RADAR_FILE.is_file():
            return base
        try:
            raw = json.loads(RADAR_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg = dict(DEFAULT_CONFIG)
                if isinstance(raw.get("config"), dict):
                    cfg.update(raw["config"])
                base.update(raw)
                base["config"] = cfg
        except Exception:
            pass
        return base

    def _save_disk(self) -> None:
        tmp = RADAR_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(RADAR_FILE)

    def shutdown(self) -> None:
        self._stop_evt.set()
        self.cancel_scan()

    def get_snapshot(self) -> dict[str, Any]:
        with self._lock:
            items = list(self._state.get("items") or [])
            pending = [i for i in items if i.get("status") == "pending"]
            scheduled = [i for i in items if i.get("status") == "scheduled"]
            dismissed = [i for i in items if i.get("status") == "dismissed"]
            return {
                "config": dict(self._state.get("config") or DEFAULT_CONFIG),
                "scanning": self._scanning,
                "status_text": self._status_text,
                "started_at": self._started_at,
                "last_scan_at": self._state.get("last_scan_at") or "",
                "last_scan_local": self._state.get("last_scan_local") or "",
                "last_summary": self._state.get("last_summary") or "",
                "last_error": self._last_error,
                "watermarks_count": len(self._state.get("watermarks") or {}),
                "counts": {
                    "pending": len(pending),
                    "scheduled": len(scheduled),
                    "dismissed": len(dismissed),
                    "total": len(items),
                },
                "items": items,
                "scan_history": list((self._state.get("scan_history") or [])[-12:]),
            }

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            cfg = dict(self._state.get("config") or DEFAULT_CONFIG)
            if "targets" in patch and isinstance(patch["targets"], list):
                cleaned = [str(x).strip() for x in patch["targets"] if str(x).strip()]
                if cleaned:
                    cfg["targets"] = cleaned
            if "auto_enabled" in patch and patch["auto_enabled"] is not None:
                cfg["auto_enabled"] = bool(patch["auto_enabled"])
            if "interval_minutes" in patch and patch["interval_minutes"] is not None:
                cfg["interval_minutes"] = max(5, min(240, int(patch["interval_minutes"])))
            if "idle_minutes" in patch and patch["idle_minutes"] is not None:
                cfg["idle_minutes"] = max(0, min(60, int(patch["idle_minutes"])))
            if "filter_rules" in patch and patch["filter_rules"] is not None:
                cfg["filter_rules"] = str(patch["filter_rules"]).strip()
            if "model" in patch and patch["model"] is not None:
                cfg["model"] = str(patch["model"]).strip()
            self._state["config"] = cfg
            self._save_disk()
        return self.get_snapshot()

    def update_item(self, item_id: str, status: str | None = None, linked_work_id: str | None = None) -> dict[str, Any] | None:
        with self._lock:
            for it in self._state.get("items") or []:
                if it.get("id") == item_id:
                    if status in ("pending", "scheduled", "dismissed"):
                        it["status"] = status
                    if linked_work_id is not None:
                        it["linked_work_id"] = linked_work_id
                    it["updated_at"] = _utc_now_iso()
                    self._save_disk()
                    return dict(it)
        return None

    def delete_item(self, item_id: str) -> bool:
        with self._lock:
            items = list(self._state.get("items") or [])
            after = [i for i in items if i.get("id") != item_id]
            if len(after) == len(items):
                return False
            self._state["items"] = after
            self._save_disk()
            return True

    def clear_watermarks(self) -> dict[str, Any]:
        with self._lock:
            self._state["watermarks"] = {}
            self._state["last_scan_at"] = ""
            self._state["last_scan_local"] = ""
            self._state["seen_keys"] = []
            self._save_disk()
        return self.get_snapshot()

    def trigger_scan(self, targets_override: list[str] | None = None, trigger: str = "manual") -> dict[str, Any]:
        with self._lock:
            if self._scanning:
                return self.get_snapshot()
            cfg = dict(self._state.get("config") or DEFAULT_CONFIG)
            targets = [str(x).strip() for x in (targets_override or cfg.get("targets") or ["微信", "QQ"]) if str(x).strip()]
            if not targets:
                targets = ["微信", "QQ"]
            self._scanning = True
            self._cancel_requested = False
            self._last_error = ""
            self._started_at = _utc_now_iso()
            self._status_text = f"正在启动临时 Codex 巡逻工（{' / '.join(targets)}）…"
            t = threading.Thread(
                target=self._run_scan_worker,
                args=(targets, cfg, trigger),
                name="zl-radar-scan",
                daemon=True,
            )
            t.start()
        return self.get_snapshot()

    def cancel_scan(self) -> bool:
        with self._lock:
            if not self._scanning:
                return False
            self._cancel_requested = True
            self._status_text = "正在中止本次巡检…"
            proc = self._proc
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
        return True

    def _scheduler_loop(self) -> None:
        while not self._stop_evt.wait(30.0):
            try:
                with self._lock:
                    if self._scanning:
                        continue
                    cfg = dict(self._state.get("config") or DEFAULT_CONFIG)
                    if not cfg.get("auto_enabled"):
                        continue
                    interval_sec = max(5, int(cfg.get("interval_minutes") or 30)) * 60
                    idle_req_sec = max(0, int(cfg.get("idle_minutes") or 3)) * 60
                    last_iso = str(self._state.get("last_scan_at") or "")

                elapsed = 999999.0
                if last_iso:
                    try:
                        s = last_iso[:-1] + "+00:00" if last_iso.endswith("Z") else last_iso
                        elapsed = max(0.0, time.time() - datetime.fromisoformat(s).timestamp())
                    except Exception:
                        elapsed = 999999.0

                if elapsed < interval_sec:
                    continue
                if idle_req_sec > 0 and get_windows_idle_seconds() < idle_req_sec:
                    continue
                self.trigger_scan(trigger="auto")
            except Exception:
                pass

    def _build_prompt(self, targets: list[str], cfg: dict[str, Any]) -> str:
        with self._lock:
            last_local = self._state.get("last_scan_local") or "（首次扫描，优先关注最近 24 小时内的未读红点与最新工作消息）"
            watermarks = list((self._state.get("watermarks") or {}).values())[-40:]
            existing_pending = [
                f"- [{i.get('source')}] {i.get('chat_name')} ({i.get('msg_time')}): {i.get('title')}"
                for i in (self._state.get("items") or [])
                if i.get("status") == "pending"
            ][:20]

        wm_lines = "\n".join(
            f"- [{w.get('source')}] {w.get('chat_name')} | 上次看到时间={w.get('last_msg_time')} | 摘要={str(w.get('last_excerpt') or '')[:60]}"
            for w in watermarks
        ) or "（暂无历史水位线）"
        pending_lines = "\n".join(existing_pending) or "（当前提示板为空）"
        filter_rules = cfg.get("filter_rules") or DEFAULT_CONFIG["filter_rules"]
        target_str = "、".join(targets)

        return f"""你是 Swarmunity 的一次性桌面雷达巡逻 Agent。你拥有 computer_use 能力。
当前本地时间：{_local_now_str()}
上次成功扫描时间：{last_local}
本次只需检查的聊天软件：{target_str}（不要去翻其他无关软件！）

【绝对安全红线 — 严禁违反】
1. 全程 **100% 只读巡检**！绝对禁止向任何聊天输入框打字、禁止发送消息、禁止点赞/撤回/删除、禁止点击转账/红包/支付/加好友/外部链接。
2. 只检查当前已打开或最小化在任务栏/托盘的 {target_str} 窗口；如果某个软件没运行或被锁屏，直接跳过并在 scan_summary 说明。
3. 你可以用 computer_use 查看窗口列表、截图、点击左侧**有未读红点或有新消息**的会话查看上下文，但动作克制高效，控制在 2 分钟内完成，不要点进明显无关的公众号/订阅号/文件传输助手/纯广告群。
4. 巡检结束后，尽量不要让光标停留在聊天输入框内。

【防重复水位线（已看过的内容不要重复上报）】
{wm_lines}

【提示板上已经存在的待办（不要重复提报）】
{pending_lines}

【筛选规则】
{filter_rules}

【执行步骤】
1. 依次检查 {target_str}：先看左侧会话列表的未读红点、置顶工作群与最新消息时间。
2. 只针对「有未读红点」或「最新时间晚于上次扫描时间 / 水位线时间」的疑似工作会话，查看其新消息内容。
3. 把每个你检查过的近期活跃会话最新时间记入 `watermarks`，方便下次彻底去重。
4. 把真正需要用户安排的工作事项提炼进 `items`（没有新工作事项就返回空数组 `[]`，千万不要硬凑！）。
5. 严格按照 JSON Schema 输出最终结果（全部用简洁中文）。"""

    def _run_scan_worker(self, targets: list[str], cfg: dict[str, Any], trigger: str) -> None:
        t0 = time.monotonic()
        schema_path: Path | None = None
        out_path: Path | None = None
        try:
            codex_bin, extra_args, extra_env = resolve_codex_runtime()
            prompt = self._build_prompt(targets, cfg)

            with tempfile.NamedTemporaryFile("w", suffix=".schema.json", delete=False, encoding="utf-8", dir=RADAR_SCRATCH_DIR) as sf:
                json.dump(OUTPUT_SCHEMA, sf, ensure_ascii=False)
                schema_path = Path(sf.name)
            with tempfile.NamedTemporaryFile("w", suffix=".out.json", delete=False, encoding="utf-8", dir=RADAR_SCRATCH_DIR) as of:
                out_path = Path(of.name)

            cmd = [
                codex_bin,
                *extra_args,
                "exec",
                "--ephemeral",
                "--enable",
                "computer_use",
                "--dangerously-bypass-approvals-and-sandbox",
                "--skip-git-repo-check",
                "--json",
                "--output-schema",
                str(schema_path),
                "-o",
                str(out_path),
                "-C",
                str(RADAR_SCRATCH_DIR),
            ]
            model = str(cfg.get("model") or "").strip()
            if model:
                cmd.extend(["-m", model])
            cmd.append("-")

            env = os.environ.copy()
            env.update(extra_env)
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
            )
            with self._lock:
                self._proc = proc

            assert proc.stdin is not None
            proc.stdin.write(prompt)
            proc.stdin.close()

            stderr_buf: list[str] = []

            def _drain_err() -> None:
                assert proc.stderr is not None
                for ln in proc.stderr:
                    if len(stderr_buf) < 40:
                        stderr_buf.append(ln.rstrip())

            err_t = threading.Thread(target=_drain_err, daemon=True)
            err_t.start()

            last_agent_text = ""
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                etype = str(ev.get("type") or "")
                item = ev.get("item") if isinstance(ev.get("item"), dict) else {}
                itype = str(item.get("type") or "")
                if etype in ("item.started", "item.updated"):
                    if itype == "command_execution":
                        cmd_txt = str(item.get("command") or "")[:45]
                        with self._lock:
                            self._status_text = f"⚡ 执行检查：{cmd_txt}"
                    elif "computer" in itype or itype == "mcp_tool_call":
                        tool_name = str(item.get("tool") or item.get("name") or itype)
                        with self._lock:
                            self._status_text = f"🖥 正在看屏巡检（{tool_name}）…"
                    elif itype == "reasoning":
                        with self._lock:
                            self._status_text = "🧠 Codex 正在分析聊天内容…"
                elif etype == "item.completed" and itype == "agent_message":
                    txt = str(item.get("text") or "").strip()
                    if txt:
                        last_agent_text = txt

            rc = proc.wait(timeout=300)
            err_t.join(timeout=2.0)

            with self._lock:
                was_cancelled = self._cancel_requested

            if was_cancelled:
                raise RuntimeError("已手动中止巡检")

            raw_result = ""
            if out_path.is_file():
                raw_result = out_path.read_text(encoding="utf-8", errors="replace").strip()
            if not raw_result:
                raw_result = last_agent_text

            if rc != 0 and not raw_result:
                err_tail = " | ".join(stderr_buf[-4:]) or f"codex exec 退出码 {rc}"
                raise RuntimeError(err_tail[:260])

            parsed = self._parse_json_result(raw_result)
            added = self._merge_result(parsed, trigger=trigger, duration_s=round(time.monotonic() - t0, 1))
            with self._lock:
                self._status_text = f"✓ 巡检完成，新增 {added} 条待办"
        except Exception as exc:
            err_msg = str(exc)
            with self._lock:
                self._last_error = err_msg
                self._status_text = f"✗ {err_msg[:90]}"
                hist = list(self._state.get("scan_history") or [])
                hist.append(
                    {
                        "at": _utc_now_iso(),
                        "local": _local_now_str(),
                        "trigger": trigger,
                        "ok": False,
                        "duration_s": round(time.monotonic() - t0, 1),
                        "found": 0,
                        "summary": "",
                        "error": err_msg[:220],
                    }
                )
                self._state["scan_history"] = hist[-20:]
                self._save_disk()
        finally:
            with self._lock:
                self._proc = None
                self._scanning = False
                self._cancel_requested = False
            for p in (schema_path, out_path):
                if p and p.is_file():
                    try:
                        p.unlink()
                    except Exception:
                        pass

    def _parse_json_result(self, text: str) -> dict[str, Any]:
        s = (text or "").strip()
        if not s:
            raise RuntimeError("Codex 未返回巡检结果")
        if s.startswith("```"):
            lines = s.splitlines()
            s = "\n".join(lines[1:-1] if len(lines) >= 3 and lines[-1].strip() == "```" else lines[1:]).strip()
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
        start = s.find("{")
        end = s.rfind("}")
        if start >= 0 and end > start:
            obj = json.loads(s[start : end + 1])
            if isinstance(obj, dict):
                return obj
        raise RuntimeError(f"巡检输出不是有效 JSON：{s[:160]}")

    def _merge_result(self, parsed: dict[str, Any], trigger: str, duration_s: float) -> int:
        now_iso = _utc_now_iso()
        now_local = _local_now_str()
        added_count = 0

        with self._lock:
            wm_map = dict(self._state.get("watermarks") or {})
            for w in parsed.get("watermarks") or []:
                if not isinstance(w, dict):
                    continue
                src = str(w.get("source") or "").strip()
                cname = str(w.get("chat_name") or "").strip()
                if not src or not cname:
                    continue
                wm_map[f"{src}::{cname}"] = {
                    "source": src,
                    "chat_name": cname,
                    "last_msg_time": str(w.get("last_msg_time") or "").strip(),
                    "last_excerpt": str(w.get("last_excerpt") or "").strip()[:160],
                    "updated_at": now_iso,
                }
            # Cap stored watermarks to 120 most recent
            if len(wm_map) > 120:
                sorted_keys = sorted(wm_map.keys(), key=lambda k: wm_map[k].get("updated_at") or "", reverse=True)[:120]
                wm_map = {k: wm_map[k] for k in sorted_keys}
            self._state["watermarks"] = wm_map

            seen_list = list(self._state.get("seen_keys") or [])
            seen_set = set(seen_list)
            items = list(self._state.get("items") or [])

            for raw_it in parsed.get("items") or []:
                if not isinstance(raw_it, dict):
                    continue
                source = str(raw_it.get("source") or "微信").strip()
                chat_name = str(raw_it.get("chat_name") or "").strip()
                title = str(raw_it.get("title") or "").strip()
                if not title:
                    continue
                sender = str(raw_it.get("sender") or chat_name).strip()
                msg_time = str(raw_it.get("msg_time") or "").strip()
                summary = str(raw_it.get("summary") or "").strip()
                suggested_prompt = str(raw_it.get("suggested_prompt") or summary or title).strip()
                raw_excerpt = str(raw_it.get("raw_excerpt") or "").strip()
                priority = str(raw_it.get("priority") or "normal").strip().lower()
                if priority not in ("high", "normal", "low"):
                    priority = "normal"

                dkey = _make_dedup_key(source, chat_name, msg_time, title, raw_excerpt)
                if dkey in seen_set:
                    continue
                seen_set.add(dkey)
                seen_list.append(dkey)

                items.insert(
                    0,
                    {
                        "id": f"rd-{uuid.uuid4().hex[:8]}",
                        "source": source,
                        "chat_name": chat_name or sender or "未知会话",
                        "sender": sender or chat_name or "未知",
                        "msg_time": msg_time or now_local.split(" ")[-1],
                        "title": title,
                        "summary": summary,
                        "suggested_prompt": suggested_prompt,
                        "raw_excerpt": raw_excerpt,
                        "priority": priority,
                        "dedup_key": dkey,
                        "status": "pending",
                        "linked_work_id": "",
                        "created_at": now_iso,
                        "updated_at": now_iso,
                    },
                )
                added_count += 1

            self._state["items"] = items[:150]
            self._state["seen_keys"] = seen_list[-500:]
            self._state["last_scan_at"] = now_iso
            self._state["last_scan_local"] = now_local
            self._state["last_summary"] = str(parsed.get("scan_summary") or f"扫描完成，新增 {added_count} 条").strip()

            hist = list(self._state.get("scan_history") or [])
            hist.append(
                {
                    "at": now_iso,
                    "local": now_local,
                    "trigger": trigger,
                    "ok": True,
                    "duration_s": duration_s,
                    "found": added_count,
                    "summary": self._state["last_summary"][:200],
                    "error": "",
                }
            )
            self._state["scan_history"] = hist[-20:]
            self._save_disk()

        return added_count
