"""Unified Engine Backend Contract, Capability Declarations, and Registry.

Provides a lightweight, zero-ceremony abstraction across all managed engines
(`agy`, `codex`, `opencode`, `kiro`) so:
1. `daemon.py` dispatches by `EngineRegistry` instead of ad-hoc `if/elif` chains.
2. Each engine declares its exact runtime capabilities & transparent user-facing
   behavior (e.g. native vs. handoff-replay rollback, steer mode, goal support).
3. Contract tests (`tests/test_engine_contract.py`) verify all backends stay in
   sync whenever a new method or capability is introduced.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
import threading
from typing import Any, Callable, Literal, Protocol, runtime_checkable

from .models import ChatMessage, ManagedRecord, SwarmWorkerState

SteerMode = Literal["native_rpc", "concurrent_prompt", "cancel_and_resume", "none"]
RollbackMode = Literal["native_turn_fork", "handoff_replay", "none"]

ALL_ENGINE_NAMES: tuple[str, ...] = ("agy", "codex", "opencode", "kiro")


@dataclass(frozen=True)
class EngineCapabilities:
    engine: str
    label: str
    steer_mode: SteerMode
    rollback_mode: RollbackMode
    supports_rollback: bool
    supports_fork: bool
    supports_goal: bool
    supports_effort: bool
    supports_fast_mode: bool
    supports_ssh_remote: bool
    rollback_badge_zh: str
    rollback_badge_en: str
    rollback_summary_zh: str
    rollback_summary_en: str
    rollback_details_zh: tuple[str, ...]
    rollback_details_en: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine": self.engine,
            "label": self.label,
            "steer_mode": self.steer_mode,
            "rollback_mode": self.rollback_mode,
            "supports_rollback": self.supports_rollback,
            "supports_fork": self.supports_fork,
            "supports_goal": self.supports_goal,
            "supports_effort": self.supports_effort,
            "supports_fast_mode": self.supports_fast_mode,
            "supports_ssh_remote": self.supports_ssh_remote,
            "rollback_badge_zh": self.rollback_badge_zh,
            "rollback_badge_en": self.rollback_badge_en,
            "rollback_summary_zh": self.rollback_summary_zh,
            "rollback_summary_en": self.rollback_summary_en,
            "rollback_details_zh": list(self.rollback_details_zh),
            "rollback_details_en": list(self.rollback_details_en),
        }


_ENGINE_CAPABILITIES: dict[str, EngineCapabilities] = {
    "codex": EngineCapabilities(
        engine="codex",
        label="Codex",
        steer_mode="native_rpc",
        rollback_mode="native_turn_fork",
        supports_rollback=True,
        supports_fork=True,
        supports_goal=True,
        supports_effort=True,
        supports_fast_mode=True,
        supports_ssh_remote=True,
        rollback_badge_zh="Codex 原生截断",
        rollback_badge_en="Codex Native Fork",
        rollback_summary_zh="通过 thread/fork(lastTurnId) 截断后续轮次，仅撤回对话不改本地文件，原线程保留在历史中。",
        rollback_summary_en="Truncates via native thread/fork(lastTurnId). Conversation only; local files untouched.",
        rollback_details_zh=(
            "调用 Codex 原生 thread/fork(lastTurnId) 截断后续轮次；",
            "仅撤回对话上下文，不撤销本地文件修改；",
            "原完整线程保留在本地历史中。",
        ),
        rollback_details_en=(
            "Uses Codex native thread/fork(lastTurnId) to truncate subsequent turns.",
            "Conversation context only; local file edits are not reverted.",
            "Original full thread stays in local history.",
        ),
    ),
    "agy": EngineCapabilities(
        engine="agy",
        label="agy",
        steer_mode="concurrent_prompt",
        rollback_mode="handoff_replay",
        supports_rollback=True,
        supports_fork=True,
        supports_goal=False,
        supports_effort=True,
        supports_fast_mode=False,
        supports_ssh_remote=True,
        rollback_badge_zh="上下文软回滚",
        rollback_badge_en="Context Rollback",
        rollback_summary_zh="新开 agy 会话并在下条消息时带入截断历史；仅撤回对话不改本地文件，原会话保留在历史中。",
        rollback_summary_en="Opens a fresh agy session and replays truncated history on your next message. Local files untouched.",
        rollback_details_zh=(
            "新开 agy 会话，发送下条消息时带入截断历史；",
            "仅撤回对话上下文，不撤销本地文件修改；",
            "原完整会话保留在本地历史中。",
        ),
        rollback_details_en=(
            "Opens a fresh agy session and injects truncated history on your next message.",
            "Conversation context only; local file edits are not reverted.",
            "Original session stays in local history.",
        ),
    ),
    "opencode": EngineCapabilities(
        engine="opencode",
        label="OpenCode",
        steer_mode="cancel_and_resume",
        rollback_mode="handoff_replay",
        supports_rollback=True,
        supports_fork=True,
        supports_goal=False,
        supports_effort=True,
        supports_fast_mode=False,
        supports_ssh_remote=True,
        rollback_badge_zh="上下文软回滚",
        rollback_badge_en="Context Rollback",
        rollback_summary_zh="新开 OpenCode 会话并在下条消息时带入截断历史；仅撤回对话不改本地文件，原会话保留在历史中。",
        rollback_summary_en="Opens a fresh OpenCode session and replays truncated history on your next message. Local files untouched.",
        rollback_details_zh=(
            "新开 OpenCode 会话，发送下条消息时带入截断历史；",
            "仅撤回对话上下文，不撤销本地文件修改；",
            "原完整会话保留在本地历史中。",
        ),
        rollback_details_en=(
            "Opens a fresh OpenCode session and injects truncated history on your next message.",
            "Conversation context only; local file edits are not reverted.",
            "Original session stays in local history.",
        ),
    ),
    "kiro": EngineCapabilities(
        engine="kiro",
        label="Kiro",
        steer_mode="cancel_and_resume",
        rollback_mode="handoff_replay",
        supports_rollback=True,
        supports_fork=True,
        supports_goal=False,
        supports_effort=False,
        supports_fast_mode=False,
        supports_ssh_remote=False,
        rollback_badge_zh="上下文软回滚",
        rollback_badge_en="Context Rollback",
        rollback_summary_zh="新开 Kiro 会话并在下条消息时带入截断历史；仅撤回对话不改本地文件，原会话保留在历史中。",
        rollback_summary_en="Opens a fresh Kiro session and replays truncated history on your next message. Local files untouched.",
        rollback_details_zh=(
            "新开 Kiro 会话，发送下条消息时带入截断历史；",
            "仅撤回对话上下文，不撤销本地文件修改；",
            "原完整会话保留在本地历史中。",
        ),
        rollback_details_en=(
            "Opens a fresh Kiro session and injects truncated history on your next message.",
            "Conversation context only; local file edits are not reverted.",
            "Original session stays in local history.",
        ),
    ),
}


def engine_capabilities_for(engine: str) -> EngineCapabilities:
    eng = str(engine or "agy").strip().lower()
    return _ENGINE_CAPABILITIES.get(eng, _ENGINE_CAPABILITIES["agy"])


def all_engine_capabilities_dict() -> dict[str, dict[str, Any]]:
    return {name: cap.to_dict() for name, cap in _ENGINE_CAPABILITIES.items()}


def _utf8_tail_truncate(text: str, max_bytes: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    clipped = raw[-max_bytes:]
    # Drop any leading UTF-8 continuation bytes so decoding is always valid
    while clipped and (clipped[0] & 0xC0) == 0x80:
        clipped = clipped[1:]
    return "…(更早历史已按预算截断)…\n" + clipped.decode("utf-8", errors="ignore")


_ROLLBACK_CONTEXT_RE = re.compile(
    r"<ROLLBACK_CONTEXT>\s*(.*?)\s*</ROLLBACK_CONTEXT>\s*",
    re.DOTALL,
)
_ROLLBACK_TURN_HEADER_RE = re.compile(r"(?:^|\n\n)\[(User|Assistant)\]\n")


def strip_rollback_context(text: str) -> str:
    """Remove any injected <ROLLBACK_CONTEXT>...</ROLLBACK_CONTEXT> envelope from user text."""
    if not text or "<ROLLBACK_CONTEXT>" not in text:
        return text or ""
    return _ROLLBACK_CONTEXT_RE.sub("", text).strip()


def parse_rollback_context_block(text: str) -> tuple[list[ChatMessage], str]:
    """Extract historical ChatMessages serialized inside <ROLLBACK_CONTEXT> and return (history, clean_user_text)."""
    if not text or "<ROLLBACK_CONTEXT>" not in text:
        return [], text or ""
    m = _ROLLBACK_CONTEXT_RE.search(text)
    if not m:
        return [], text
    inner = m.group(1) or ""
    clean_text = _ROLLBACK_CONTEXT_RE.sub("", text).strip()
    matches = list(_ROLLBACK_TURN_HEADER_RE.finditer(inner))
    restored: list[ChatMessage] = []
    for idx, hm in enumerate(matches):
        role = "user" if hm.group(1) == "User" else "assistant"
        start = hm.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(inner)
        body = inner[start:end].strip()
        if body:
            restored.append(
                ChatMessage(
                    id=f"rb-hist-{idx}",
                    role=role,
                    text=body,
                    created_at="",
                )
            )
    return restored, clean_text


def expand_rollback_context_messages(messages: list[ChatMessage]) -> list[ChatMessage]:
    """Expand any <ROLLBACK_CONTEXT>-prefixed user message into clean historical turns + pure user prompt."""
    if not messages:
        return []
    out: list[ChatMessage] = []
    expanded_once = False
    for m in messages:
        if m.role == "user" and "<ROLLBACK_CONTEXT>" in (m.text or ""):
            hist, clean = parse_rollback_context_block(m.text or "")
            if hist and not expanded_once and not out:
                out.extend(hist)
                expanded_once = True
            if clean:
                cloned = m.model_copy(deep=True)
                cloned.text = clean
                out.append(cloned)
        else:
            out.append(m)
    return out


def build_rollback_replay_context(
    messages: list[ChatMessage],
    *,
    max_bytes: int = 72_000,
    max_msg_chars: int = 6000,
) -> str:
    """Serialize kept messages into a clean, UTF-8 byte-bounded context block for soft rollback."""
    blocks: list[str] = []
    for m in messages:
        if m.role not in ("user", "assistant"):
            continue
        body = strip_rollback_context(m.text or "").strip()
        if not body and m.tools:
            body = f"[已执行 {len(m.tools)} 步工具调用]"
        if not body:
            continue
        if len(body) > max_msg_chars:
            body = body[:max_msg_chars] + "\n…(该条消息较长已截断)"
        who = "User" if m.role == "user" else "Assistant"
        blocks.append(f"[{who}]\n{body}")
    if not blocks:
        return ""
    transcript = "\n\n".join(blocks)
    transcript = _utf8_tail_truncate(transcript, max_bytes=max(8_000, int(max_bytes)))
    return (
        "<ROLLBACK_CONTEXT>\n"
        "以下为本会话回滚到目标节点前保留的历史对话记录；该节点之后的内容已被用户放弃。"
        "请严格基于以下上下文继续响应用户的最新输入，不要假设任何被回滚掉的后续结论。\n\n"
        f"{transcript}\n"
        "</ROLLBACK_CONTEXT>\n\n"
    )


@runtime_checkable
class EngineBackend(Protocol):
    @property
    def engine_name(self) -> str: ...

    def capabilities(self) -> EngineCapabilities: ...

    def is_alive(self) -> bool: ...

    def shutdown(self) -> None: ...

    def get_worker_state(self, session_id: str) -> SwarmWorkerState | None: ...

    def get_messages(self, session_id: str) -> list[ChatMessage]: ...

    def create_managed(
        self,
        cwd: str,
        title: str = "",
        project: str = "",
        model: str | None = None,
        mode: str = "auto",
        auto_approve: bool = True,
        reasoning_effort: str | None = None,
        initial_prompt: str = "",
    ) -> ManagedRecord: ...

    def adopt_existing_managed(
        self,
        session_id: str,
        cwd: str = "",
        title: str = "",
        project: str = "",
        auto_approve: bool = True,
        mode: str = "auto",
        release_pid: int | None = None,
    ) -> ManagedRecord: ...

    def fork_existing_managed(
        self,
        session_id: str,
        cwd: str = "",
        title: str = "",
        project: str = "",
        auto_approve: bool = True,
        mode: str = "auto",
        *,
        guest_readonly: bool = False,
    ) -> ManagedRecord: ...

    def rollback_managed(
        self,
        session_id: str,
        *,
        message_id: str = "",
        turn_id: str = "",
        mode: str = "after",
        in_place: bool = True,
        title: str = "",
    ) -> dict[str, Any]: ...

    def wake_worker(self, session_id: str) -> SwarmWorkerState: ...

    def send_prompt(
        self,
        session_id: str,
        prompt: str = "",
        auto_approve: bool | None = None,
        mode: str | None = None,
        model: str | None = None,
        idea_id: str | None = None,
        images: list[dict[str, str]] | None = None,
        files: list[dict[str, Any]] | None = None,
        reasoning_effort: str | None = None,
    ) -> SwarmWorkerState: ...

    def steer_prompt(
        self,
        session_id: str,
        prompt: str = "",
        idea_id: str | None = None,
        images: list[dict[str, str]] | None = None,
        files: list[dict[str, Any]] | None = None,
    ) -> tuple[SwarmWorkerState, str]: ...

    def cancel_worker(self, session_id: str) -> bool: ...

    def hibernate_worker(self, session_id: str) -> bool: ...

    def remove_worker(self, session_id: str) -> bool: ...

    def resolve_permission(
        self,
        session_id: str,
        perm_id: str,
        option_id: str = "",
        answers: dict[str, list[str]] | None = None,
    ) -> bool: ...

    def preview_session(self, session_id: str, limit: int = 30) -> dict[str, Any]: ...

    def delete_session_permanently(self, session_id: str) -> dict[str, Any]: ...


class EngineRegistry:
    """Centralized registry & dispatcher for local and remote SSH engine backends."""

    def __init__(
        self,
        local_backends: dict[str, Any],
        remote_factory: Callable[[str, dict[str, Any]], Any] | None = None,
    ) -> None:
        self._local: dict[str, Any] = {str(k).strip().lower(): v for k, v in local_backends.items()}
        self._remote_factory = remote_factory
        self._remote_lock = threading.RLock()
        self._remote: dict[tuple[str, str], Any] = {}

    def _resolve_local(self, eng: str) -> Any:
        entry = self._local.get(eng) or self._local["agy"]
        return entry() if callable(entry) else entry

    def get(self, engine: str, ssh_host: str = "") -> Any:
        eng = str(engine or "agy").strip().lower()
        clean_ssh = str(ssh_host or "").strip().lower()
        if not clean_ssh:
            return self._resolve_local(eng)

        from .ssh_hosts import get_ssh_hosts_manager

        host_cfg = get_ssh_hosts_manager().get_host(clean_ssh)
        if not host_cfg:
            raise ValueError(f"未找到远程 SSH 主机配置：{clean_ssh}")

        key = (clean_ssh, eng)
        with self._remote_lock:
            existing = self._remote.get(key)
            if existing is not None:
                existing._ssh_host_cfg = dict(host_cfg)
                existing._ssh_label = str(host_cfg.get("label") or clean_ssh)
                return existing
            if self._remote_factory is None:
                raise ValueError(f"未配置远程引擎工厂：{eng}@{clean_ssh}")
            backend = self._remote_factory(eng, host_cfg)
            self._remote[key] = backend
            return backend

    def local_backends(self) -> tuple[Any, ...]:
        return tuple(self._resolve_local(k) for k in self._local)

    def remote_backends(self) -> list[Any]:
        with self._remote_lock:
            return list(self._remote.values())

    def all_live_backends(self) -> list[Any]:
        return [*self.local_backends(), *self.remote_backends()]

    def capabilities_map(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for eng in self._local:
            backend = self._resolve_local(eng)
            cap_fn = getattr(backend, "capabilities", None)
            cap = cap_fn() if callable(cap_fn) else None
            if isinstance(cap, EngineCapabilities):
                out[eng] = cap.to_dict()
            else:
                out[eng] = engine_capabilities_for(eng).to_dict()
        return out

    def shutdown_remote(self) -> None:
        with self._remote_lock:
            backends = list(self._remote.values())
            self._remote.clear()
        for b in backends:
            try:
                b.shutdown()
            except Exception:
                pass
