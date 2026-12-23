from __future__ import annotations

import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import httpx

from .config import DATA_DIR

HANDOFF_START_MARKER = "---HANDOFF_START---"
HANDOFF_END_MARKER = "---HANDOFF_END---"
ARCHIVE_SUFFIX_RE = re.compile(r"\s*[（(]旧[·・]交接[^）)]*[）)]\s*$")
MAX_INLINE_HANDOFF_CHARS = 24000


def _is_path_within(path: Path, root: str) -> bool:
    root_str = str(root or "").strip()
    if not root_str:
        return False
    try:
        p_norm = os.path.normcase(os.path.abspath(str(path)))
        r_norm = os.path.normcase(os.path.abspath(root_str))
        return os.path.commonpath([p_norm, r_norm]) == r_norm
    except (ValueError, OSError):
        return False


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _safe_slug(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", str(text or "").strip())
    return s[:24] or "session"


def clean_successor_title(old_title: str) -> str:
    base = ARCHIVE_SUFFIX_RE.sub("", str(old_title or "").strip()).strip()
    return base or "接棒对话"


def make_archived_title(old_title: str) -> str:
    base = clean_successor_title(old_title)
    return f"{base} (旧·交接)"


def build_handoff_doc_prompt(
    target_path: Path,
    *,
    title: str,
    project: str = "",
    next_focus: str = "",
) -> str:
    focus_block = (
        f"\n- **用户指定的下一步重点**（请重点写入第 5 节并给出直接可执行的起手方案）：{next_focus.strip()}"
        if next_focus.strip()
        else ""
    )
    proj_hint = f"（项目：{project}）" if project else ""
    return (
        f"[Swarmunity 标准会话交接（Handoff）]\n"
        f"当前会话「{title}」{proj_hint}上下文已较长，用户准备开一个干净的新会话无缝接棒。\n"
        f"请你现在**不要修改任何业务代码、不要跑耗时构建/测试**，只专注写一份高密度、纯事实的交接文档（Markdown）：\n\n"
        f"### 输出方式（二选一，优先写文件）\n"
        f"1. **优先**：用写文件工具将完整 Markdown 交接文档直接保存到：`{target_path}`\n"
        f"2. **兜底**：如果因目录/沙箱权限无法写入上述路径，请把完整交接文档全文直接放在最终回复里，并用 `{HANDOFF_START_MARKER}` 和 `{HANDOFF_END_MARKER}` 包裹。\n\n"
        f"### 必须包含的 5 个标准章节（简洁准确、无废话、严禁写入明文密码/API Key）\n"
        f"1. **协作定位与铁律**：人设/回复风格要求、验收与自检铁律、安全红线与严禁触碰的资源/路径。\n"
        f"2. **环境、路径与现有资产**：本机/远端工作目录、环境与命令避坑、已算好/已落盘可直接复用的缓存与产物路径。\n"
        f"3. **当前进展与代码基线**：已完成的核心模块与关键文件路径、Git 分支与未提交改动概况、当前测试通过基线。\n"
        f"4. **当前痛点、未决问题与精确数据**：保留关键实测数值、复现条件、以及已经排除的死胡同（防止新会话重踩坑）。\n"
        f"5. **下一步直接行动**：清晰的优先待办与具体落手点。{focus_block}\n\n"
        f"写完后简短回复「交接文档已写好」即可。"
    )


def build_successor_prompt(
    handoff_path: Path,
    *,
    old_title: str,
    next_focus: str = "",
    inline_content: str = "",
) -> str:
    inline = str(inline_content or "").strip()
    if inline:
        truncated_note = ""
        if len(inline) > MAX_INLINE_HANDOFF_CHARS:
            inline = inline[:MAX_INLINE_HANDOFF_CHARS].rstrip()
            truncated_note = f"\n\n（注：交接文档较长已按上限截断，完整存档位于 `{handoff_path}`。）"
        base = (
            f"这是从上一个较长会话「{old_title}」交接过来的新会话。\n"
            f"交接文档已存档于 `{handoff_path}`；考虑到跨目录/沙箱可能无法直接读取外部路径，以下直接附上交接文档全文，请完整吸收其中的协作铁律、环境与已缓存资产、当前代码基线以及实测数据（不要重复做已缓存/已验证的工作）：\n\n"
            f"{HANDOFF_START_MARKER}\n{inline}\n{HANDOFF_END_MARKER}{truncated_note}\n\n"
        )
    else:
        base = (
            f"这是从上一个较长会话「{old_title}」交接过来的新会话。\n"
            f"请先完整阅读交接文档：`{handoff_path}`，吸收其中的协作铁律、环境与已缓存资产、当前代码基线以及实测数据（不要重复做已缓存/已验证的工作）。\n\n"
        )
    if next_focus.strip():
        return (
            base
            + f"读完后，请直接聚焦推进用户交代的下一步重点：\n{next_focus.strip()}"
        )
    return (
        base
        + "读完后，请用 3~5 句话向我简明确认你已掌握的当前基线与第 5 节的下一步计划，等我拍板或直接按约定推进。"
    )


def extract_handoff_fallback_text(assistant_text: str) -> str:
    """Extract handoff markdown from inline assistant output if the file was not written to disk."""
    raw = str(assistant_text or "").strip()
    if not raw:
        return ""
    s_idx = raw.find(HANDOFF_START_MARKER)
    e_idx = raw.find(HANDOFF_END_MARKER)
    if s_idx != -1 and e_idx != -1 and e_idx > s_idx:
        inner = raw[s_idx + len(HANDOFF_START_MARKER) : e_idx].strip()
        if len(inner) >= 60:
            return inner
    if len(raw) >= 120:
        return raw
    return ""


class HandoffManager:
    """Orchestrates standardized session handoffs via the 3722 Swarm Daemon HTTP API."""

    def __init__(
        self,
        daemon_url_getter: Callable[[], str],
        *,
        handoffs_dir: Path | None = None,
        client_factory: Callable[[], httpx.Client] | None = None,
        poll_interval_sec: float = 1.2,
    ) -> None:
        self._daemon_url_getter = daemon_url_getter
        self._handoffs_dir = handoffs_dir
        self._client_factory = client_factory
        self._poll_interval_sec = max(0.05, float(poll_interval_sec))
        self._lock = threading.RLock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._active_by_work: dict[str, str] = {}

    def _get_handoffs_dir(self) -> Path:
        return self._handoffs_dir if self._handoffs_dir is not None else (DATA_DIR / "handoffs")

    def _make_client(self, timeout: float = 30.0) -> httpx.Client:
        if self._client_factory is not None:
            return self._client_factory()
        return httpx.Client(trust_env=False, timeout=timeout)

    def _base_url(self) -> str:
        return str(self._daemon_url_getter()).rstrip("/")

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            j = self._jobs.get(job_id)
            return dict(j) if j else None

    def list_jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            vals = sorted(self._jobs.values(), key=lambda x: x.get("started_at") or "", reverse=True)
            return [dict(v) for v in vals[: max(1, int(limit))]]

    def get_active_for_work(self, work_id: str) -> dict[str, Any] | None:
        with self._lock:
            jid = self._active_by_work.get(work_id)
            if not jid:
                return None
            j = self._jobs.get(jid)
            return dict(j) if j else None

    def _update_job(self, job_id: str, **fields: Any) -> None:
        with self._lock:
            j = self._jobs.get(job_id)
            if j is not None:
                j.update(fields)

    def _fetch_snapshot_item(self, client: httpx.Client, work_id: str) -> dict[str, Any] | None:
        r = client.get(f"{self._base_url()}/api/snapshot", timeout=15.0)
        r.raise_for_status()
        snap = r.json()
        for it in snap.get("items") or []:
            if isinstance(it, dict) and str(it.get("work_id") or "") == work_id:
                return it
        return None

    def start_handoff(
        self,
        work_id: str,
        *,
        next_focus: str = "",
        new_title: str = "",
        hibernate_old: bool = True,
        wait_timeout: float = 300.0,
    ) -> dict[str, Any]:
        wid = str(work_id or "").strip()
        if not wid:
            raise ValueError("缺少 work_id")

        with self._lock:
            existing_jid = self._active_by_work.get(wid)
            if existing_jid:
                existing = self._jobs.get(existing_jid)
                if existing and existing.get("status") == "running":
                    raise ValueError("该会话正在执行交接中，请稍候")

        with self._make_client(timeout=15.0) as client:
            item = self._fetch_snapshot_item(client, wid)
        if item is None:
            raise KeyError(f"未找到会话 {wid}")

        source_type = str(item.get("source_type") or "agy")
        if source_type == "manual":
            raise ValueError("手动任务卡无需交接，可直接转为 AI 对话")

        worker_status = str((item.get("worker") or {}).get("status") or "")
        item_state = str(item.get("state") or "")
        if worker_status == "running" or item_state == "running":
            raise ValueError("该会话当前正在运行中，请等本轮完成后再交接")

        handoffs_dir = self._get_handoffs_dir()
        handoffs_dir.mkdir(parents=True, exist_ok=True)
        ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
        target_path = (handoffs_dir / f"handoff_{_safe_slug(wid[:12])}_{ts_tag}.md").resolve()

        job_id = f"ho_{uuid.uuid4().hex[:10]}"
        old_title = str(item.get("title") or wid[:8])
        job: dict[str, Any] = {
            "job_id": job_id,
            "status": "running",
            "phase": "writing_doc",
            "phase_label": "正在请旧会话整理交接文档…",
            "old_work_id": wid,
            "old_title": old_title,
            "new_work_id": "",
            "new_title": new_title.strip() or clean_successor_title(old_title),
            "handoff_path": str(target_path),
            "next_focus": next_focus.strip(),
            "hibernate_old": bool(hibernate_old),
            "error": "",
            "started_at": _utc_now_iso(),
            "finished_at": "",
        }
        with self._lock:
            self._jobs[job_id] = job
            self._active_by_work[wid] = job_id
            # Prune old completed jobs beyond 50
            if len(self._jobs) > 50:
                ordered = sorted(self._jobs.values(), key=lambda x: x.get("started_at") or "")
                for old_j in ordered[:-50]:
                    if old_j.get("status") != "running":
                        self._jobs.pop(old_j["job_id"], None)

        threading.Thread(
            target=self._run_handoff_job,
            args=(job_id, item, target_path, next_focus.strip(), new_title.strip(), bool(hibernate_old), float(wait_timeout)),
            name=f"handoff-{job_id}",
            daemon=True,
        ).start()
        return dict(job)

    def _run_handoff_job(
        self,
        job_id: str,
        initial_item: dict[str, Any],
        target_path: Path,
        next_focus: str,
        requested_title: str,
        hibernate_old: bool,
        wait_timeout: float,
    ) -> None:
        wid = str(initial_item.get("work_id") or "")
        old_title = str(initial_item.get("title") or wid[:8])
        project = str(initial_item.get("project") or "")
        cwd = str(initial_item.get("cwd") or "")
        engine = str(initial_item.get("source_type") or "agy")
        worker_meta = initial_item.get("worker") or {}
        memory_meta = initial_item.get("memory") or {}
        model = initial_item.get("model") or worker_meta.get("model") or None
        mode = initial_item.get("mode") or worker_meta.get("mode") or ("build" if engine == "opencode" else "auto")
        auto_approve = bool(memory_meta.get("auto_approve", True))
        priority = str(memory_meta.get("priority") or "normal")
        auto_queue_ideas = bool(memory_meta.get("auto_queue_ideas", False))
        old_ideas = list(memory_meta.get("ideas") or [])

        try:
            with self._make_client(timeout=45.0) as client:
                # Baseline message count & last assistant msg id
                base_msg_count = int(initial_item.get("message_count") or 0)
                base_last_asst_id = ""
                try:
                    mr = client.get(f"{self._base_url()}/api/managed/{wid}/messages?limit=4", timeout=15.0)
                    if mr.status_code == 200:
                        mdata = mr.json()
                        base_msg_count = max(base_msg_count, int(mdata.get("total") or 0))
                        for m in reversed(mdata.get("messages") or []):
                            if m.get("role") == "assistant":
                                base_last_asst_id = str(m.get("id") or "")
                                break
                except Exception:
                    pass

                # Phase 1: Ask the old session itself to write the high-fidelity handoff document
                doc_prompt = build_handoff_doc_prompt(
                    target_path,
                    title=old_title,
                    project=project,
                    next_focus=next_focus,
                )
                sr = client.post(
                    f"{self._base_url()}/api/managed/{wid}/send",
                    json={"prompt": doc_prompt, "images": []},
                    timeout=30.0,
                )
                if sr.status_code >= 400:
                    raise RuntimeError(f"向旧会话发送交接指令失败 ({sr.status_code}): {sr.text[:200]}")

                deadline = time.time() + max(10.0, wait_timeout)
                saw_running = False
                last_item = initial_item
                while time.time() < deadline:
                    time.sleep(self._poll_interval_sec)
                    cur = self._fetch_snapshot_item(client, wid)
                    if cur is None:
                        raise RuntimeError("旧会话在交接期间被移出列表")
                    last_item = cur
                    st = str((cur.get("worker") or {}).get("status") or cur.get("state") or "")
                    cur_count = int(cur.get("message_count") or 0)
                    if st == "running":
                        saw_running = True
                        continue
                    if st == "error":
                        err_txt = str((cur.get("worker") or {}).get("last_error") or "旧会话执行出错")
                        raise RuntimeError(f"旧会话整理交接文档时出错：{err_txt}")
                    # Done once we either saw it run or message count advanced (or file already appeared)
                    if saw_running or cur_count >= base_msg_count + 2 or target_path.is_file():
                        break
                else:
                    raise RuntimeError("等待旧会话写完交接文档超时，已保留原会话不变")

                # Verify handoff file on disk; fallback to inline assistant reply if sandbox blocked file write
                file_ok = False
                used_inline_fallback = False
                handoff_text = ""
                if target_path.is_file():
                    try:
                        content = target_path.read_text(encoding="utf-8", errors="replace").strip()
                        if len(content) >= 80:
                            file_ok = True
                            handoff_text = content
                    except Exception:
                        file_ok = False

                if not file_ok:
                    latest_asst_text = ""
                    try:
                        mr2 = client.get(f"{self._base_url()}/api/managed/{wid}/messages?limit=6", timeout=15.0)
                        if mr2.status_code == 200:
                            for m in reversed(mr2.json().get("messages") or []):
                                if m.get("role") == "assistant" and str(m.get("id") or "") != base_last_asst_id:
                                    latest_asst_text = str(m.get("text") or "")
                                    break
                    except Exception:
                        pass
                    extracted = extract_handoff_fallback_text(latest_asst_text)
                    if extracted:
                        target_path.parent.mkdir(parents=True, exist_ok=True)
                        tmp = target_path.with_suffix(".tmp")
                        tmp.write_text(extracted + "\n", encoding="utf-8")
                        os.replace(tmp, target_path)
                        file_ok = True
                        used_inline_fallback = True
                        handoff_text = extracted

                if not file_ok:
                    raise RuntimeError("旧会话未生成有效的交接文档，已中止交接，原会话保持不变")

                # Phase 2: Create successor session inheriting engine/cwd/project/model/mode
                successor_title = requested_title or clean_successor_title(old_title)
                self._update_job(
                    job_id,
                    phase="creating_new",
                    phase_label=f"交接文档已落盘，正在创建新会话「{successor_title}」…",
                )
                need_inline_doc = used_inline_fallback or (
                    engine == "codex" and not _is_path_within(target_path, cwd)
                )
                starter_prompt = build_successor_prompt(
                    target_path,
                    old_title=old_title,
                    next_focus=next_focus,
                    inline_content=handoff_text if need_inline_doc else "",
                )
                nr = client.post(
                    f"{self._base_url()}/api/managed/new",
                    json={
                        "engine": engine,
                        "cwd": cwd,
                        "title": successor_title,
                        "project": project,
                        "model": model,
                        "mode": mode,
                        "prompt": starter_prompt,
                        "auto_approve": auto_approve,
                    },
                    timeout=60.0,
                )
                if nr.status_code >= 400:
                    raise RuntimeError(f"创建新会话失败 ({nr.status_code}): {nr.text[:200]}")
                new_rec = nr.json()
                new_work_id = str(new_rec.get("work_id") or "")
                if not new_work_id:
                    raise RuntimeError("创建新会话未返回 work_id")

                # Phase 3: Migrate memory metadata & unconsumed drafts/ideas to successor
                self._update_job(
                    job_id,
                    new_work_id=new_work_id,
                    new_title=successor_title,
                    phase="migrating_memory",
                    phase_label="正在迁移备忘与未发草稿…",
                )
                try:
                    recap_line = (
                        f"已接棒：{next_focus[:44]}"
                        if next_focus
                        else f"已接棒自「{clean_successor_title(old_title)}」，交接文档已就绪"
                    )
                    client.patch(
                        f"{self._base_url()}/api/managed/{new_work_id}/memory",
                        json={
                            "priority": priority,
                            "auto_queue_ideas": auto_queue_ideas,
                            "recap_one_line": recap_line,
                            "last_distilled_at": _utc_now_iso(),
                            "current_status_note": f"🔁 接棒自「{old_title}」({wid[:8]}) · 交接文档：{target_path}",
                        },
                        timeout=15.0,
                    )
                except Exception:
                    pass

                for idea in old_ideas:
                    if not isinstance(idea, dict):
                        continue
                    if str(idea.get("status") or "") == "sent":
                        continue
                    txt = str(idea.get("text") or "").strip()
                    imgs = idea.get("images") or []
                    if not txt and not imgs:
                        continue
                    try:
                        # Carry queued/draft items over as 'draft' so they never auto-fire mid-bootstrap
                        client.post(
                            f"{self._base_url()}/api/managed/{new_work_id}/ideas",
                            json={"text": txt, "status": "draft", "images": imgs},
                            timeout=15.0,
                        )
                    except Exception:
                        pass

                # Phase 4: Mark & hibernate old session cleanly
                self._update_job(
                    job_id,
                    phase="archiving_old",
                    phase_label="正在归档并休眠旧会话…",
                )
                try:
                    client.patch(
                        f"{self._base_url()}/api/managed/{wid}/memory",
                        json={
                            "title": make_archived_title(old_title),
                            "current_status_note": f"🔁 已交接至新会话「{successor_title}」({new_work_id[:8]}) · 文档：{target_path}",
                        },
                        timeout=15.0,
                    )
                except Exception:
                    pass
                if hibernate_old:
                    try:
                        client.post(f"{self._base_url()}/api/managed/{wid}/hibernate", timeout=20.0)
                    except Exception:
                        pass

                self._update_job(
                    job_id,
                    status="done",
                    phase="done",
                    phase_label=f"交接完成，已开启新会话「{successor_title}」",
                    new_work_id=new_work_id,
                    new_title=successor_title,
                    finished_at=_utc_now_iso(),
                )
        except Exception as exc:
            self._update_job(
                job_id,
                status="error",
                phase="error",
                phase_label="交接失败",
                error=str(exc),
                finished_at=_utc_now_iso(),
            )
        finally:
            with self._lock:
                if self._active_by_work.get(wid) == job_id:
                    self._active_by_work.pop(wid, None)
