"""Semi-agentic assistant & recap distillation for Zhongling (钟灵)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import DATA_DIR, DEFAULT_AGENTIC_MODEL, ensure_data_dirs, get_neutral_worker_cwd
from .lang import is_english
from .models import ChatMessage, DashboardSnapshot, ManagedWorkSnapshot
from .store import ManagedStore
from .swarm import INTERNAL_MARKER


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _has_agy_exe() -> bool:
    if shutil.which("agy") or shutil.which("agy.exe"):
        return True
    fallback = Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe"
    return fallback.exists()


def _find_agy_exe() -> str:
    found = shutil.which("agy") or shutil.which("agy.exe")
    if found:
        return found
    fallback = Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe"
    if fallback.exists():
        return str(fallback)
    return "agy"


CHAT_SCHEMA = {
    "type": "object",
    "properties": {
        "reply": {
            "type": "string",
            "description": "助理给用户的简洁、清晰、直接的中文回复",
        },
        "actions": {
            "type": "array",
            "description": "结构化管理动作（记忆更新 + 托管/未托管 session 生命周期管理）；仅查询无需执行操作时返回空数组",
            "items": {
                "type": "object",
                "properties": {
                    "type": {
                        "type": "string",
                        "enum": [
                            "add_idea",
                            "update_status",
                            "set_stage",
                            "rename_work",
                            "create_manual_task",
                            "create_session",
                            "adopt_session",
                            "fork_session",
                            "wake_session",
                            "hibernate_session",
                            "interrupt_session",
                            "send_prompt",
                            "remove_managed",
                            "delete_session",
                            "inspect_session",
                            "add_style_rule",
                            "update_style_rule",
                            "delete_style_rule",
                            "update_style_summary",
                            "trigger_style_learn",
                            "update_persona",
                        ],
                    },
                    "work_id": {"type": "string", "description": "已托管会话的 work_id"},
                    "session_id": {"type": "string", "description": "托管或未托管会话的完整 session_id"},
                    "address_user": {"type": "string", "description": "update_persona：助理对用户的称呼习惯"},
                    "tone_rules": {"type": "array", "items": {"type": "string"}, "description": "update_persona：助理说话节奏与习惯列表"},
                    "catchphrases": {"type": "array", "items": {"type": "string"}, "description": "update_persona：助理常用口头禅/语气词列表"},
                    "avoid_rules": {"type": "array", "items": {"type": "string"}, "description": "update_persona：助理禁用腔调列表"},
                    "enabled": {"type": "boolean", "description": "update_persona：是否启用自定义说话风格"},
                    "rule_id": {"type": "string", "description": "风格记忆规则 ID（update_style_rule / delete_style_rule 必填）"},
                    "category": {
                        "type": "string",
                        "enum": ["产品与交互", "工程与实验", "沟通风格", "优先级与止损", "个人偏好"],
                        "description": "风格规则分类",
                    },
                    "trigger": {"type": "string", "description": "风格规则的触发场景"},
                    "pattern": {"type": "string", "description": "风格规则中用户的典型做法或偏好"},
                    "locked": {"type": "boolean", "description": "是否锁定为铁律（防止自动衰减或改写，用户主动要求的偏好默认 true）"},
                    "engine": {"type": "string", "enum": ["agy", "codex"], "description": "引擎类型（agy 或 codex，默认 agy）"},
                    "cwd": {"type": "string", "description": "工作目录绝对路径（create_session 必填，adopt/fork 可选）"},
                    "text": {"type": "string", "description": "想法文本、状态描述、或发给会话的 prompt/首句消息"},
                    "title": {"type": "string", "description": "会话或任务标题"},
                    "project": {"type": "string", "description": "所属项目名"},
                    "stage": {"type": "string", "enum": ["active", "paused", "done", "archived"]},
                    "priority": {"type": "string", "enum": ["high", "normal", "low"]},
                    "release_external": {
                        "type": "boolean",
                        "description": "仅在 adopt_session 且用户明确要求关闭外部终端接管时设为 true",
                    },
                },
                "required": ["type"],
            },
        },
    },
    "required": ["reply", "actions"],
}


def _try_parse_json_str(s: str) -> dict[str, Any] | None:
    s = s.strip()
    if not s:
        return None
    if s.startswith("```"):
        lines = s.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        s = "\n".join(lines).strip()
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except Exception:
        start = s.find("{")
        end = s.rfind("}")
        if start != -1 and end > start:
            try:
                obj = json.loads(s[start : end + 1])
                return obj if isinstance(obj, dict) else None
            except Exception:
                return None
    return None


_WRAPPER_KEYS = (
    "structured_output",
    "structuredOutput",
    "result",
    "response",
    "text",
    "output",
    "content",
    "message",
    "data",
)


def _unwrap_payload(obj: dict[str, Any], expected_keys: tuple[str, ...] | None = None) -> dict[str, Any] | None:
    target_keys = expected_keys or ("recap_one_line", "current_status_note", "reply", "actions")
    self_hits = sum(1 for k in target_keys if k in obj)

    best_nested: dict[str, Any] | None = None
    best_nested_hits = 0
    for key in _WRAPPER_KEYS:
        val = obj.get(key)
        candidate: dict[str, Any] | None = None
        if isinstance(val, dict):
            candidate = _unwrap_payload(val, expected_keys=expected_keys)
        elif isinstance(val, str) and val.strip():
            parsed = _try_parse_json_str(val)
            if parsed:
                candidate = _unwrap_payload(parsed, expected_keys=expected_keys)
            elif key in ("result", "response", "text", "output") and expected_keys is None and self_hits == 0:
                candidate = {"reply": val.strip()}
        if candidate is not None:
            cand_hits = sum(1 for k in target_keys if k in candidate)
            if cand_hits > best_nested_hits or (cand_hits == best_nested_hits and best_nested is None):
                best_nested = candidate
                best_nested_hits = cand_hits

    # Prefer nested payload when it matches at least as many target keys as the outer envelope,
    # preventing outer CLI wrapper keys (e.g. {"status": "success", "structured_output": {...}}) from hijacking unwrap.
    if best_nested is not None and best_nested_hits >= self_hits and (best_nested_hits > 0 or self_hits == 0):
        return best_nested
    if self_hits > 0:
        return obj
    return best_nested


def _extract_json_from_agy_output(
    raw_stdout: str,
    expected_keys: tuple[str, ...] | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    text = raw_stdout.strip()
    if not text:
        return None, None
    conv_id: str | None = None
    candidates: list[dict[str, Any]] = []
    whole = _try_parse_json_str(text)
    if whole:
        candidates.append(whole)
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        obj = _try_parse_json_str(line)
        if obj:
            candidates.append(obj)
    for cand in candidates:
        res_obj = cand.get("result") if isinstance(cand.get("result"), dict) else {}
        cid = (
            cand.get("conversation_id")
            or cand.get("conversationId")
            or cand.get("session_id")
            or cand.get("sessionId")
            or res_obj.get("conversation_id")
            or res_obj.get("conversationId")
            or res_obj.get("session_id")
        )
        if cid and not conv_id:
            conv_id = str(cid)
        unwrapped = _unwrap_payload(cand, expected_keys=expected_keys)
        if unwrapped:
            return unwrapped, conv_id
    return None, conv_id


def _run_agy_structured(
    prompt: str,
    schema: dict[str, Any],
    store: Any,
    model: str = DEFAULT_AGENTIC_MODEL,
    timeout_sec: int = 60,
    expected_keys: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    agy = _find_agy_exe()
    scratch_dir = get_neutral_worker_cwd()

    with tempfile.NamedTemporaryFile(
        mode="w",
        suffix=".json",
        prefix="zl_schema_",
        dir=str(scratch_dir),
        delete=False,
        encoding="utf-8",
    ) as sf:
        json.dump(schema, sf, ensure_ascii=False)
        schema_path = sf.name

    full_prompt = f"{INTERNAL_MARKER}\n{prompt}"
    stdin_payload = (
        json.dumps(
            {"event": "user", "message": {"role": "user", "content": full_prompt}},
            ensure_ascii=False,
        )
        + "\n"
    )

    try:
        # Pass prompt via stream-json stdin instead of CLI argv:
        # avoids Windows 32KB command-line ceiling AND agy.exe Windows argv exit-code 4294967295 crashes!
        cmd = [
            agy,
            "--print=",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--disable-slash-commands",
            "--json-schema",
            schema_path,
            "--print-timeout",
            f"{timeout_sec}s",
        ]
        if model and model.strip():
            cmd.extend(["--model", model.strip()])

        last_err = ""
        for attempt in range(2):
            proc = subprocess.run(
                cmd,
                cwd=str(scratch_dir),
                input=stdin_payload,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec + 20,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
            parsed, conv_id = _extract_json_from_agy_output(proc.stdout, expected_keys=expected_keys)
            if conv_id and store is not None and hasattr(store, "add_internal_id"):
                store.add_internal_id(conv_id)
            if parsed is not None:
                return parsed
            raw_out = (proc.stdout or "").strip()
            raw_err = (proc.stderr or "").strip()
            if proc.returncode == 0 and expected_keys is None and raw_out and not raw_out.startswith("{"):
                return {"reply": raw_out[:2000], "actions": []}
            err = (raw_err or raw_out or f"exit code {proc.returncode}").strip()
            last_err = f"agy 调用失败: {err[:300]}" if proc.returncode != 0 else (f"agy 未返回有效 JSON 结构（{err[:240]}）" if err else "agy 未返回有效 JSON 结构")
            low_err = err.lower()
            if attempt == 0 and any(m in low_err for m in ("eof", "connection reset", "503", "timeout", "timed out")):
                continue
            raise RuntimeError(last_err)
        raise RuntimeError(last_err or "agy 调用失败")
    finally:
        try:
            Path(schema_path).unlink(missing_ok=True)
        except Exception:
            pass


def _find_codex_exe() -> str | None:
    import shutil
    for cand in ("codex", "codex.cmd", "codex.exe"):
        found = shutil.which(cand)
        if found:
            return found
    return None


def _enforce_strict_json_schema(node: Any) -> Any:
    """Recursively enforce OpenAI/Codex strict JSON Schema rules (additionalProperties: false + all properties required)."""
    if isinstance(node, list):
        return [_enforce_strict_json_schema(x) for x in node]
    if not isinstance(node, dict):
        return node
    out = {k: _enforce_strict_json_schema(v) for k, v in node.items()}
    if out.get("type") == "object" and isinstance(out.get("properties"), dict):
        out["additionalProperties"] = False
        out["required"] = list(out["properties"].keys())
    return out


def _run_codex_structured(
    prompt: str,
    schema: dict[str, Any],
    model: str = "",
    timeout_sec: int = 90,
) -> dict[str, Any]:
    codex = _find_codex_exe()
    if not codex:
        raise RuntimeError("本机未检测到 agy 或 codex 可执行文件")
    ensure_data_dirs()
    scratch_dir = get_neutral_worker_cwd()

    strict_schema = _enforce_strict_json_schema(schema)
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".json", delete=False, encoding="utf-8", dir=str(scratch_dir)
    ) as sf:
        json.dump(strict_schema, sf, ensure_ascii=False)
        schema_path = sf.name
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".json", delete=False, encoding="utf-8", dir=str(scratch_dir)
    ) as of:
        out_path = of.name

    try:
        cmd = [
            codex,
            "exec",
            "--ephemeral",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            "--output-schema",
            schema_path,
            "-o",
            out_path,
        ]
        if model and model.strip():
            cmd.extend(["-m", model.strip()])
        cmd.append(prompt)

        proc = subprocess.run(
            cmd,
            cwd=str(scratch_dir),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec + 15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
        raw_out = Path(out_path).read_text(encoding="utf-8", errors="replace").strip() if Path(out_path).is_file() else ""
        if raw_out:
            parsed = _try_parse_json_str(raw_out)
            if isinstance(parsed, dict):
                return parsed
        err = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        raise RuntimeError(f"codex 结构化生成失败：{err[:280]}")
    finally:
        for p in (schema_path, out_path):
            try:
                Path(p).unlink(missing_ok=True)
            except Exception:
                pass


def run_structured_llm(
    prompt: str,
    schema: dict[str, Any],
    store: Any = None,
    model: str = DEFAULT_AGENTIC_MODEL,
    timeout_sec: int = 90,
    expected_keys: tuple[str, ...] | None = None,
    prefer_codex: bool = False,
    codex_model: str = "",
) -> dict[str, Any]:
    """Run structured JSON output via `agy` (default when installed) or `codex` (on Codex-only / Codex-preferred nodes)."""
    use_codex = bool(prefer_codex) or (not _has_agy_exe())
    if use_codex:
        return _run_codex_structured(prompt, schema, model=codex_model, timeout_sec=timeout_sec)
    return _run_agy_structured(
        prompt,
        schema,
        store,
        model=model,
        timeout_sec=timeout_sec,
        expected_keys=expected_keys,
    )


def _fetch_unmanaged_sessions(store: Any, limit: int = 35) -> list[dict[str, Any]]:
    if not hasattr(store, "discover_sessions"):
        return []
    try:
        all_disc = store.discover_sessions(limit=limit) or []
        return [s for s in all_disc if not s.get("already_managed")]
    except Exception:
        return []


def _build_snapshot_context(
    snapshot: DashboardSnapshot,
    unmanaged_sessions: list[dict[str, Any]] | None = None,
) -> str:
    lines: list[str] = ["【一、Swarmunity 已托管会话】"]
    if not snapshot.items:
        lines.append("（目前托管列表为空）")
    else:
        agent_attn = sum(1 for it in snapshot.items if it.source_type != "manual" and it.needs_attention)
        manual_cnt = sum(1 for it in snapshot.items if it.source_type == "manual" and it.memory.user_stage == "active")
        lines.append(
            f"已托管总数: {len(snapshot.items)} | 等你输入(仅Agent会话): {agent_attn} "
            f"| 运行中: {snapshot.counts.get('running', 0)} | 已休眠: {snapshot.counts.get('hibernated', 0)} "
            f"| 静态手动任务卡: {manual_cnt}（手动卡不算等待输入的对话）"
        )
        for it in snapshot.items:
            ideas = [f"({i.status}){i.text}" for i in it.memory.ideas if i.status in ("draft", "ready")]
            eff_attn = bool(it.source_type != "manual" and it.needs_attention)
            lines.append(
                f"- [{it.source_type}] work_id={it.work_id} | 标题={it.title} | 项目={it.project} | 目录={it.cwd} "
                f"| 状态={it.state} | 需管理={eff_attn} | 阶段={it.memory.user_stage} "
                f"| 一句话前情={it.memory.recap_one_line or '无'} | 待发想法={'; '.join(ideas) if ideas else '无'} "
                f"| 最后输出={it.last_agent_preview[:140]}"
            )

    lines.append("")
    lines.append("【二、本机未托管的 agy / codex 历史与外部终端会话（最近发现）】")
    unmanaged = unmanaged_sessions or []
    if not unmanaged:
        lines.append("（暂无未托管的历史会话）")
    else:
        for s in unmanaged[:30]:
            eng = s.get("engine") or "agy"
            ext_pid = s.get("external_pid")
            ext_tag = (
                f"外部终端占用中(PID={ext_pid}, {'运行中' if s.get('external_active') else '空闲'})"
                if ext_pid
                else "无外部终端占用"
            )
            sub_tag = " [子Agent]" if s.get("is_subagent") else ""
            m_cnt = int(s.get("message_count") or 0)
            st_cnt = int(s.get("step_count") or 0)
            prev = str(s.get("preview") or s.get("last_preview") or "")[:120]
            lines.append(
                f"- [{eng}]{sub_tag} session_id={s.get('session_id')} | 标题={s.get('title') or '未命名'} | 目录={s.get('cwd') or '未知'} "
                f"| 消息数={m_cnt}(步数={st_cnt}) | 更新={s.get('updated_at', '')} | {ext_tag} | 最近内容={prev or '无'}"
            )
    return "\n".join(lines)


def generate_briefing(
    snapshot: DashboardSnapshot,
    store: ManagedStore,
    model: str = DEFAULT_AGENTIC_MODEL,
    persona_mgr: Any = None,
) -> dict[str, Any]:
    unmanaged = _fetch_unmanaged_sessions(store, limit=25)
    ctx = _build_snapshot_context(snapshot, unmanaged)
    persona_block = persona_mgr.build_persona_prompt() if persona_mgr is not None else ""
    persona_section = f"\n{persona_block}\n" if persona_block else ""
    if is_english():
        prompt = f"""You are the multi-agent command assistant for Swarmunity.
User rule: every session waiting for input deserves attention.
Give a concise, direct inspection briefing in English based on all managed and unmanaged sessions below:
1. List managed sessions currently waiting for input first;
2. Then summarize running / hibernated managed sessions;
3. Mention any notable unmanaged sessions (especially active external terminals) in one line if worth adopting;
4. End with a clear recommended order of action.
Do NOT call any tools. Output strictly according to the JSON Schema (return an empty `actions` array).
{persona_section}
{ctx}
"""
    else:
        prompt = f"""你是 Swarmunity 的多 Agent 总控助理。
用户规则：所有等待输入的都该管。
请根据目前所有已托管会话以及本机未托管会话的状态，给出简短、直接的中文巡检简报：
1. 先列「等你输入」的托管会话；
2. 再列「运行中 / 已休眠」的托管会话；
3. 如有值得关注的未托管会话（特别是外部终端正在跑的），一句话顺带提一下是否需要接管；
4. 最后给出清晰的处理顺序建议。
不要调用任何工具，直接按 JSON Schema 输出（actions 返回空数组）。
{persona_section}
{ctx}
"""
    res = _run_agy_structured(prompt, CHAT_SCHEMA, store, model=model)
    reply = str(res.get("reply") or "").strip()
    store.append_chat("assistant", reply, [])
    return {"reply": reply, "actions": []}


def chat_with_zhongling(
    user_message: str,
    snapshot: DashboardSnapshot,
    store: ManagedStore,
    model: str = DEFAULT_AGENTIC_MODEL,
    style_mgr: Any = None,
    persona_mgr: Any = None,
) -> dict[str, Any]:
    store.append_chat("user", user_message)
    unmanaged = _fetch_unmanaged_sessions(store, limit=35)
    ctx = _build_snapshot_context(snapshot, unmanaged)
    recent_chat = store.get_chat_history(limit=8)[:-1]
    chat_lines = [f"{m['role']}: {m['content'][:240]}" for m in recent_chat]
    style_ctx = style_mgr.build_prompt_digest(include_ids=True) if style_mgr is not None else "（未启用）"
    persona_block = persona_mgr.build_persona_prompt() if persona_mgr is not None else ""
    persona_section = f"\n{persona_block}\n" if persona_block else ""

    en = is_english()
    if en:
        prompt = f"""You are the user's personal multi-agent command assistant with permissions to manage agy/Codex sessions, read/write the user's Style Mirror profile, and update your own speaking persona.
Do NOT call any external tools. Output strictly valid JSON matching the JSON Schema. Reply in natural, concise English (unless the user explicitly writes in another language).

[Core Boundary — Separate Casual Chat from Work]
- The session list, statuses, and style profile below are silent reference context, NOT a report to recite every turn.
- During casual chat or brainstorming, respond naturally like a sharp, relaxed companion — NEVER randomly bring up running background sessions.
- Keep casual replies crisp and human; avoid stiff AI essay templates.
- Only cite session data or emit `actions` when the user asks about progress, troubleshooting, dispatching, or managing sessions/memory/persona.
{persona_section}
[Available Actions]
1. Memory (managed work_id): `add_idea`, `update_status`, `set_stage`, `rename_work`, `create_manual_task`
2. User Style Mirror: `add_style_rule`, `update_style_rule`, `delete_style_rule`, `update_style_summary`, `trigger_style_learn`
3. Assistant Persona: `update_persona` (enabled?, text?, address_user?, tone_rules?, catchphrases?, avoid_rules?)
4. Managed sessions: `create_session`, `wake_session`, `hibernate_session`, `interrupt_session`, `send_prompt`, `remove_managed`
5. Global / unmanaged sessions (must use real session_id from below): `inspect_session` (up to 6 read-only inspections), `adopt_session`, `fork_session`, `delete_session` (STRICT SAFETY: ONLY when user explicitly asks to permanently delete specific session(s)).

Never invent IDs. For pure status questions, return `actions: []`.

[Style Mirror Profile]
{style_ctx}

{ctx}

[Recent Chat]
{chr(10).join(chat_lines) if chat_lines else '(none)'}

[User Message]
{user_message}
"""
    else:
        prompt = f"""你是用户的个人多 Agent 指挥台助理，拥有已托管与未托管 agy/Codex 会话的管理权限、用户个人办事风格档案（思维镜像）的读写权限，以及自身说话风格的读写权限。
不要调用任何外部工具，直接输出符合 JSON Schema 的 JSON。

【最重要的聊天分寸 — 区分“闲聊”和“干活”】
- 下方附带的会话列表、运行状态和思维镜像，只是给你备查的**静默背景板**，不是每轮都要汇报的作业。
- **用户只是闲聊、随口吐槽、聊想法或没问具体任务时**：像一个松弛、机灵的熟人正常聊天就行，**绝对不要主动报菜名或硬扯“现在后台正跑着 XX、XX”**，也别每句都往工作效率、成本收益上硬拽。
- **别写端着的小作文**：闲聊时说话短一点、活一点、带点真实态度和人味儿，不要写“先安抚情绪 → 分号辩证转折 → 总结人生道理”这种标准 AI 评论体。
- **只有用户明确问起任务进度、排查问题、要派活/管会话，或话题确实直接问到某个项目时**，才去引用下方会话数据或输出 `actions`。
{persona_section}
【你可执行的 actions 能力】
1. 记忆管理（针对已托管 work_id）：
   - `add_idea` (work_id, text): 记一条草稿便签
   - `update_status` (work_id, text): 更新一句话前情与现状备注
   - `set_stage` (work_id, stage): 设为 active / paused / done / archived
   - `rename_work` (work_id, title): 重命名卡片
   - `create_manual_task` (title, project?, text?, priority?): 新建纯手动任务卡
2. 个人办事风格档案 / 思维镜像管理（根据用户意图直接增删改！）：
   - `add_style_rule` (category, trigger, pattern, locked?): 只要用户表达了长期习惯、偏好、禁忌，或要求“记住我以后怎么干/不喜欢什么”，主动新增一条规则（默认 `locked=true` 锁定为铁律）。
   - `update_style_rule` (rule_id, category?, trigger?, pattern?, locked?): 修改已有风格规则（必须使用下方真实 `rule_id`）。
   - `delete_style_rule` (rule_id): 当用户纠正或要求忘掉某条习惯时，直接删掉对应 `rule_id`。
   - `update_style_summary` (text): 更新总体办事风格概括。
   - `trigger_style_learn` ({{}}): 当用户让你立刻重新分析近期 session 更新风格档案时触发。
3. 助理自身说话风格管理（与上方“用户办事风格”区分开，这里管的是助理自己的回复语气！）：
   - `update_persona` (enabled?, text?, address_user?, tone_rules?, catchphrases?, avoid_rules?): 当用户直接要求调整助理的说话语气、称呼、口头禅或禁忌腔调时调用（`text` 写入核心气场 `summary`；默认 `enabled=true`）。
4. 已托管会话操控（针对已托管 work_id）：
   - `create_session` (cwd, engine?, title?, project?, text?): 在指定目录新建全新 agy/Codex 会话并纳入托管（text 可填首句发送内容）
   - `wake_session` (work_id): 热唤醒休眠中的托管会话
   - `hibernate_session` (work_id): 让托管会话进入休眠释放进程
   - `interrupt_session` (work_id): 打断正在运行的托管会话
   - `send_prompt` (work_id, text): 直接向该托管会话发送指令/回复（休眠态会自动唤醒）
   - `remove_managed` (work_id): 仅移出 Swarmunity 面板，保留原始历史记录
4. 未托管 / 全局会话管理（必须使用下方列表中的真实 session_id）：
   - `inspect_session` (session_id, engine?): **只读查阅**任意托管或未托管会话的具体对话正文与摘要！当用户问「某个/某些 session 具体聊了啥」「先帮我查内容确认能不能删」时，请直接输出一个或多个 `inspect_session`（最多 6 个），系统会立刻读取真实正文并交给你生成最终答复。
   - `adopt_session` (session_id, engine?, cwd?, title?, project?, release_external?): 把未托管会话接管进 Swarmunity（如它被外部终端占用，仅当用户明确要求关闭原终端接管时才传 release_external=true，否则优先建议 fork_session 或先询问）
   - `fork_session` (session_id, engine?, cwd?, title?, project?): 从已有会话（即使正被外部终端占用）安全分叉出一个独立托管会话
   - `delete_session` (session_id, engine?): **永久删除**一个托管或未托管会话及其本地记录——**严格安全规则：只有用户明确要求「删除/清理」特定会话时才可输出，严禁擅自删除！**

注意：
- 必须严格使用下方提供的真实 `work_id`、`session_id` 或 `rule_id`，绝不编造 ID。
- 如果用户只是询问现状或未托管列表，直接清晰回答并在 `actions` 返回 `[]`。

【当前用户办事风格档案（思维镜像，含 rule_id）】
{style_ctx}

{ctx}

【最近对话】
{chr(10).join(chat_lines) if chat_lines else '（无）'}

【用户说】
{user_message}
"""
    res = _run_agy_structured(prompt, CHAT_SCHEMA, store, model=model)
    reply = str(res.get("reply") or ("Got it." if en else "已收到。")).strip()
    raw_actions = res.get("actions") or []
    known_managed = {it.work_id: it for it in snapshot.items}
    known_unmanaged = {str(s.get("session_id") or ""): s for s in unmanaged if s.get("session_id")}
    applied: list[dict[str, Any]] = []

    def _resolve_full_id(raw_id: str) -> str:
        rid = raw_id.strip()
        if not rid:
            return ""
        if rid in known_managed or rid in known_unmanaged:
            return rid
        # Allow short prefix match (e.g. 8-char prefix user typed)
        if len(rid) >= 6:
            matches = [k for k in (*known_managed.keys(), *known_unmanaged.keys()) if k.startswith(rid)]
            if len(matches) == 1:
                return matches[0]
        return rid

    def _resolve_sid(act_obj: dict[str, Any]) -> str:
        return _resolve_full_id(str(act_obj.get("session_id") or act_obj.get("work_id") or ""))

    # Phase 1: If the assistant asked to inspect_session(s), fetch real transcripts and synthesize grounded reply!
    inspect_acts = [a for a in raw_actions if isinstance(a, dict) and str(a.get("type") or "").strip() == "inspect_session"]
    if inspect_acts and hasattr(store, "preview_session"):
        inspected_blocks: list[str] = []
        seen_inspected: set[str] = set()
        for act in inspect_acts[:6]:
            sid = _resolve_sid(act)
            if not sid or sid in seen_inspected:
                continue
            seen_inspected.add(sid)
            eng = str(
                act.get("engine")
                or (known_managed[sid].source_type if sid in known_managed else (known_unmanaged.get(sid) or {}).get("engine"))
                or ""
            ).strip().lower()
            try:
                pv = store.preview_session(sid, engine=eng, limit=18)
                msgs_digest: list[str] = []
                for m in (pv.get("messages") or [])[-14:]:
                    role = "用户" if m.get("role") == "user" else ("报错" if m.get("role") == "error" else "Agent")
                    txt = str(m.get("text") or "").strip()
                    tools = ", ".join(t.get("title", "") for t in (m.get("tools") or [])[:4])
                    if tools and not txt:
                        msgs_digest.append(f"  [{role}/工具] {tools}")
                    elif txt:
                        msgs_digest.append(f"  [{role}] {txt[:320]}")
                inspected_blocks.append(
                    f"### [{pv.get('engine', 'agy')}] {sid} | 标题={pv.get('title')} | 目录={pv.get('cwd') or '未知'} "
                    f"| 子Agent={pv.get('is_subagent')} | 消息数={pv.get('message_count')} (步数={pv.get('step_count')})\n"
                    + ("\n".join(msgs_digest) or "  （无文本消息内容）")
                )
                applied.append({
                    "type": "inspect_session",
                    "work_id": sid,
                    "label": f"已查阅会话「{pv.get('title') or sid[:8]}」",
                    "detail": f"{pv.get('message_count', 0)} 条消息 · {pv.get('cwd') or '未知目录'}",
                })
            except Exception as exc:
                inspected_blocks.append(f"### {sid} 读取失败：{exc}")
                applied.append({
                    "type": "inspect_session_error",
                    "work_id": sid,
                    "label": f"查阅 {sid[:8]} 失败",
                    "detail": str(exc)[:90],
                })

        if inspected_blocks:
            if en:
                synth_prompt = f"""You just read the real transcripts of the sessions requested by the user.
Do **NOT** call any external tools, shell commands, or file readers — output `reply` (in concise English) and `actions` strictly matching the JSON Schema!
Answer the user's question directly and factually based on these transcripts (what each session is doing, key outcomes/blockers; if something wasn't found, say so plainly).
Do not invent facts. Do not emit `inspect_session` again; return `actions: []` unless the user explicitly asked for another action.
{persona_section}
[User Message]
{user_message}

[Inspected Session Transcripts]
{chr(10).join(inspected_blocks)}
"""
            else:
                synth_prompt = f"""你刚刚已经按用户要求读取了以下会话的真实对话记录。
**绝对不要调用任何外部工具、终端命令或文件读取工具**，直接严格按照 JSON Schema 输出 `reply` 和 `actions`！
请根据这些真实记录，直接、清晰地回答用户的问题（说明每个会话具体在干嘛、关键结论/停顿点；如果记录里没查到用户问的信息，直接如实告知即可）。
不要编造未出现的信息。不要再输出 `inspect_session` 动作；除非用户本轮明确下达了其他操作，否则 `actions` 返回 `[]`。
{persona_section}
【用户原话】
{user_message}

【已读取的会话真实内容】
{chr(10).join(inspected_blocks)}
"""
            res2 = _run_agy_structured(synth_prompt, CHAT_SCHEMA, store, model=model)
            reply = str(res2.get("reply") or reply).strip()
            # Allow non-inspect follow-up actions if user explicitly requested inspect + action
            extra_acts = [a for a in (res2.get("actions") or []) if isinstance(a, dict) and a.get("type") != "inspect_session"]
            raw_actions = [a for a in raw_actions if isinstance(a, dict) and a.get("type") != "inspect_session"] + extra_acts

    for act in raw_actions:
        if not isinstance(act, dict):
            continue
        atype = str(act.get("type") or "").strip()
        if atype == "inspect_session":
            continue
        wid = _resolve_full_id(str(act.get("work_id") or ""))
        sid = _resolve_sid(act)
        try:
            if atype == "add_idea" and wid in known_managed and act.get("text"):
                res_add = store.add_idea(wid, str(act["text"]))
                if res_add:
                    applied.append({"type": atype, "work_id": wid, "label": f"为「{known_managed[wid].title}」记下想法", "detail": str(act["text"])})
            elif atype == "update_status" and wid in known_managed and act.get("text"):
                store.patch_record(wid, {"recap_one_line": str(act["text"])[:60], "current_status_note": str(act["text"])})
                applied.append({"type": atype, "work_id": wid, "label": f"更新「{known_managed[wid].title}」状态", "detail": str(act["text"])})
            elif atype == "set_stage" and wid in known_managed and act.get("stage"):
                store.patch_record(wid, {"user_stage": str(act["stage"])})
                applied.append({"type": atype, "work_id": wid, "label": f"将「{known_managed[wid].title}」设为 {act['stage']}", "detail": ""})
            elif atype == "rename_work" and wid in known_managed and act.get("title"):
                store.patch_record(wid, {"title": str(act["title"])})
                applied.append({"type": atype, "work_id": wid, "label": f"重命名为「{act['title']}」", "detail": ""})
            elif atype == "create_manual_task" and act.get("title"):
                rec = store.create_manual_task(
                    title=str(act["title"]),
                    project=str(act.get("project") or "个人计划"),
                    first_idea=str(act.get("text") or ""),
                    priority=str(act.get("priority") or "normal"),
                )
                applied.append({"type": atype, "work_id": rec.work_id, "label": f"新建手动卡「{rec.title}」", "detail": rec.project})
            elif atype == "create_session" and act.get("cwd") and hasattr(store, "create_session"):
                eng = str(act.get("engine") or "agy").strip().lower()
                rec_d = store.create_session(
                    cwd=str(act["cwd"]).strip(),
                    title=str(act.get("title") or "").strip(),
                    project=str(act.get("project") or "").strip(),
                    initial_prompt=str(act.get("text") or "").strip(),
                    engine="codex" if eng == "codex" else "agy",
                )
                applied.append({
                    "type": atype,
                    "work_id": str(rec_d.get("work_id") or ""),
                    "label": f"新建 [{eng}] 托管会话「{rec_d.get('title') or act.get('cwd')}」",
                    "detail": str(rec_d.get("cwd") or act["cwd"]),
                })
            elif atype == "adopt_session" and sid in known_unmanaged and hasattr(store, "adopt_session"):
                meta = known_unmanaged[sid]
                eng = str(act.get("engine") or meta.get("engine") or "agy").strip().lower()
                ext_pid = meta.get("external_pid") if act.get("release_external") else None
                rec_d = store.adopt_session(
                    session_id=sid,
                    cwd=str(act.get("cwd") or meta.get("cwd") or ""),
                    title=str(act.get("title") or meta.get("title") or ""),
                    project=str(act.get("project") or ""),
                    release_pid=int(ext_pid) if ext_pid else None,
                    engine="codex" if eng == "codex" else "agy",
                )
                applied.append({
                    "type": atype,
                    "work_id": sid,
                    "label": f"接管 [{eng}] 会话「{rec_d.get('title') or meta.get('title') or sid[:8]}」",
                    "detail": str(rec_d.get("cwd") or meta.get("cwd") or ""),
                })
            elif atype == "fork_session" and (sid in known_unmanaged or sid in known_managed) and hasattr(store, "fork_session"):
                meta_cwd = known_unmanaged[sid].get("cwd", "") if sid in known_unmanaged else known_managed[sid].cwd
                meta_title = known_unmanaged[sid].get("title", "") if sid in known_unmanaged else known_managed[sid].title
                eng = str(
                    act.get("engine")
                    or (known_unmanaged[sid].get("engine") if sid in known_unmanaged else known_managed[sid].source_type)
                    or "agy"
                ).strip().lower()
                rec_d = store.fork_session(
                    session_id=sid,
                    cwd=str(act.get("cwd") or meta_cwd or ""),
                    title=str(act.get("title") or meta_title or ""),
                    project=str(act.get("project") or ""),
                    engine="codex" if eng == "codex" else "agy",
                )
                applied.append({
                    "type": atype,
                    "work_id": str(rec_d.get("work_id") or ""),
                    "label": f"分叉 [{eng}] 独立会话「{rec_d.get('title') or sid[:8]}」",
                    "detail": f"源自 {sid[:8]}",
                })
            elif atype == "wake_session" and wid in known_managed and hasattr(store, "wake_session"):
                store.wake_session(wid)
                applied.append({"type": atype, "work_id": wid, "label": f"已唤醒「{known_managed[wid].title}」", "detail": ""})
            elif atype == "hibernate_session" and wid in known_managed and hasattr(store, "hibernate_session"):
                store.hibernate_session(wid)
                applied.append({"type": atype, "work_id": wid, "label": f"已休眠「{known_managed[wid].title}」", "detail": ""})
            elif atype == "interrupt_session" and wid in known_managed and hasattr(store, "interrupt_session"):
                store.interrupt_session(wid)
                applied.append({"type": atype, "work_id": wid, "label": f"已打断「{known_managed[wid].title}」", "detail": ""})
            elif atype == "send_prompt" and wid in known_managed and act.get("text") and hasattr(store, "send_prompt"):
                store.send_prompt(wid, str(act["text"]))
                applied.append({"type": atype, "work_id": wid, "label": f"已发送给「{known_managed[wid].title}」", "detail": str(act["text"])[:80]})
            elif atype == "remove_managed" and wid in known_managed and hasattr(store, "remove_managed"):
                store.remove_managed(wid)
                applied.append({"type": atype, "work_id": wid, "label": f"已移出托管「{known_managed[wid].title}」", "detail": "保留原始历史"})
            elif atype == "delete_session" and (sid in known_unmanaged or sid in known_managed) and hasattr(store, "delete_session_permanently"):
                title_lbl = known_managed[sid].title if sid in known_managed else (known_unmanaged[sid].get("title") or sid[:8])
                eng = str(
                    act.get("engine")
                    or (known_managed[sid].source_type if sid in known_managed else known_unmanaged[sid].get("engine"))
                    or "agy"
                ).strip().lower()
                store.delete_session_permanently(sid, engine="codex" if eng == "codex" else "agy")
                applied.append({"type": atype, "work_id": sid, "label": f"已永久删除 [{eng}] 会话「{title_lbl}」", "detail": sid[:8]})
            elif atype == "add_style_rule" and style_mgr is not None and act.get("trigger") and act.get("pattern"):
                rule = style_mgr.add_rule(
                    trigger=str(act["trigger"]),
                    pattern=str(act["pattern"]),
                    category=str(act.get("category") or "个人偏好"),
                    locked=bool(act.get("locked", True)),
                    source="user",
                )
                applied.append({"type": atype, "work_id": rule["id"], "label": f"已记住风格铁律 [{rule['category']}]", "detail": f"{rule['trigger']} → {rule['pattern']}"})
            elif atype == "update_style_rule" and style_mgr is not None and act.get("rule_id"):
                updated_r = style_mgr.update_rule(str(act["rule_id"]).strip(), act)
                if updated_r:
                    applied.append({"type": atype, "work_id": updated_r["id"], "label": "已更新风格规则", "detail": f"{updated_r['trigger']} → {updated_r['pattern']}"})
            elif atype == "delete_style_rule" and style_mgr is not None and act.get("rule_id"):
                rid_del = str(act["rule_id"]).strip()
                if style_mgr.delete_rule(rid_del):
                    applied.append({"type": atype, "work_id": rid_del, "label": "已删除风格规则", "detail": rid_del})
            elif atype == "update_style_summary" and style_mgr is not None and act.get("text"):
                style_mgr.update_summary(str(act["text"]))
                applied.append({"type": atype, "work_id": "", "label": "已更新个人风格总览", "detail": str(act["text"])[:80]})
            elif atype == "trigger_style_learn" and style_mgr is not None:
                style_mgr.trigger_learn(force_full=False)
                applied.append({"type": atype, "work_id": "", "label": "已启动增量风格学习进化", "detail": "后台提炼中"})
            elif atype == "update_persona" and persona_mgr is not None:
                p_patch: dict[str, Any] = {}
                if act.get("enabled") is not None:
                    p_patch["enabled"] = bool(act["enabled"])
                else:
                    p_patch["enabled"] = True
                if act.get("text"):
                    p_patch["summary"] = str(act["text"])
                if act.get("address_user"):
                    p_patch["address_user"] = str(act["address_user"])
                if isinstance(act.get("tone_rules"), list):
                    p_patch["tone_rules"] = act["tone_rules"]
                if isinstance(act.get("catchphrases"), list):
                    p_patch["catchphrases"] = act["catchphrases"]
                if isinstance(act.get("avoid_rules"), list):
                    p_patch["avoid_rules"] = act["avoid_rules"]
                persona_mgr.update_persona(p_patch, source_label="助理对话微调")
                applied.append({"type": atype, "work_id": "", "label": "已更新助理说话风格", "detail": str(act.get("text") or "已生效")[:80]})
        except Exception as exc:
            applied.append({"type": f"{atype}_error", "work_id": wid or sid, "label": f"执行 {atype} 失败", "detail": str(exc)[:100]})

    msg = store.append_chat("assistant", reply, applied)
    return {"message": msg, "reply": reply, "applied_actions": applied}
