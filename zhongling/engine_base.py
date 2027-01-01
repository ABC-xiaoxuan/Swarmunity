"""Unified Engine Backend Contract, Capability Declarations, Security Whitelist, and Registry.

Provides a lightweight, zero-ceremony abstraction across all managed engines
(`agy`, `codex`, `opencode`, `kiro`, and future Phase 2 ACP CLIs) so:
1. `daemon.py` dispatches by `EngineRegistry` instead of ad-hoc `if/elif` chains.
2. Each engine declares its exact runtime capabilities, role boundaries
   (work-session vs. persistent assistant vs. usage monitor), and transparent
   user-facing behavior without flattening Codex-native features (`thread/fork`,
   `Goal`, `Fast tier`).
3. Executable CLI binaries are strictly restricted to code-defined whitelists
   (anti-RCE), and single-engine failures are isolated from 3722 startup and
   other healthy engines.
4. Contract tests (`tests/test_engine_contract.py`, `tests/test_engine_registry_phase1.py`)
   verify all backends stay in sync whenever a new method or capability is added.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import threading
import time
from typing import Any, Callable, Literal, Protocol, runtime_checkable

from .models import ChatMessage, ManagedRecord, SwarmWorkerState

SteerMode = Literal["native_rpc", "concurrent_prompt", "cancel_and_resume", "none"]
RollbackMode = Literal["native_turn_fork", "handoff_replay", "none"]
EngineProtocol = Literal["acp", "codex_app_server", "claude_code"]

ALL_ENGINE_NAMES: tuple[str, ...] = ("agy", "codex", "opencode", "kiro", "claude", "gemini", "qwen")

# Keys that MUST NEVER be accepted via Web/JSON engine settings (anti-RCE whitelist enforcement).
FORBIDDEN_COMMAND_OVERRIDE_KEYS: frozenset[str] = frozenset(
    {
        "command",
        "cmd",
        "binary",
        "binary_path",
        "cli_path",
        "cli_command",
        "executable",
        "exec",
        "argv",
        "args",
        "shell",
        "launch_cmd",
        "launch_command",
        "spawn_cmd",
    }
)

_UNSAFE_CMD_CHARS_RE = re.compile(r"[\r\n\x00|&;`$<>]")
_WINDOWS_EXECUTABLE_EXTS = (".exe", ".cmd", ".bat")


class EngineDisabledError(ValueError):
    """Raised when attempting to run/start an engine that is currently disabled."""


class EngineInUseError(ValueError):
    """Raised when attempting to disable an engine that still has running sessions."""

    def __init__(self, message: str, *, running_session_ids: list[str] | None = None) -> None:
        super().__init__(message)
        self.running_session_ids: list[str] = list(running_session_ids or [])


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


@dataclass(frozen=True)
class EngineSpec:
    """Code-defined static specification and executable whitelist for an engine."""

    id: str
    name: str
    protocol: EngineProtocol
    cli_binaries: tuple[str, ...]
    process_names: tuple[str, ...]
    default_mode: str
    icon: str
    desc_zh: str
    desc_en: str
    supports_assistant: bool = False
    supports_usage_monitor: bool = False
    auto_discover_on_all: bool = False
    requires_installed_for_picker: bool = False

    def to_meta_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "protocol": self.protocol,
            "default_mode": self.default_mode,
            "icon": self.icon,
            "desc_zh": self.desc_zh,
            "desc_en": self.desc_en,
            "supports_work_session": True,
            "supports_assistant": self.supports_assistant,
            "supports_usage_monitor": self.supports_usage_monitor,
            "requires_installed_for_picker": self.requires_installed_for_picker,
        }


_ENGINE_SPECS: dict[str, EngineSpec] = {
    "agy": EngineSpec(
        id="agy",
        name="agy",
        protocol="acp",
        cli_binaries=("agy",),
        process_names=("agy.exe", "agy"),
        default_mode="auto",
        icon="sparkle",
        desc_zh="Antigravity ACP 常驻引擎，支持多模态与直传音频",
        desc_en="Antigravity ACP engine with native audio & multimodal support",
        supports_assistant=True,
        supports_usage_monitor=True,
        auto_discover_on_all=True,
        requires_installed_for_picker=False,
    ),
    "codex": EngineSpec(
        id="codex",
        name="Codex",
        protocol="codex_app_server",
        cli_binaries=("codex",),
        process_names=("codex.exe", "codex"),
        default_mode="auto",
        icon="bolt",
        desc_zh="OpenAI Codex app-server，支持精细推理强度、Fast、Goal 与原生 thread/fork",
        desc_en="OpenAI Codex app-server with effort, Fast tier, Goal & native thread/fork",
        supports_assistant=True,
        supports_usage_monitor=True,
        auto_discover_on_all=True,
        requires_installed_for_picker=False,
    ),
    "opencode": EngineSpec(
        id="opencode",
        name="OpenCode",
        protocol="acp",
        cli_binaries=("opencode",),
        process_names=("opencode.exe", "opencode"),
        default_mode="build",
        icon="plug",
        desc_zh="OpenCode ACP 引擎，接入多厂商模型生态",
        desc_en="OpenCode ACP engine with multi-provider model ecosystem",
        supports_assistant=True,
        supports_usage_monitor=False,
        auto_discover_on_all=False,
        requires_installed_for_picker=False,
    ),
    "kiro": EngineSpec(
        id="kiro",
        name="Kiro",
        protocol="acp",
        cli_binaries=("kiro-cli", "kiro"),
        process_names=("kiro-cli.exe", "kiro-cli", "kiro.exe", "kiro"),
        default_mode="vibe",
        icon="ghost",
        desc_zh="Kiro CLI ACP 引擎（检测到本机安装后自动启用）",
        desc_en="Kiro CLI ACP engine (auto-enabled when installed locally)",
        supports_assistant=False,
        supports_usage_monitor=False,
        auto_discover_on_all=False,
        requires_installed_for_picker=True,
    ),
    "claude": EngineSpec(
        id="claude",
        name="Claude Code",
        protocol="claude_code",
        cli_binaries=("claude",),
        process_names=("claude.exe", "claude"),
        default_mode="auto",
        icon="terminal",
        desc_zh="Anthropic Claude Code 原生 stream-json 引擎，支持思考/工具流式输出、审批交互与 --resume 多轮续聊",
        desc_en="Anthropic Claude Code native stream-json engine with tool approvals & --resume",
        supports_assistant=False,
        supports_usage_monitor=False,
        auto_discover_on_all=False,
        requires_installed_for_picker=True,
    ),
    "gemini": EngineSpec(
        id="gemini",
        name="Gemini CLI",
        protocol="acp",
        cli_binaries=("gemini",),
        process_names=("gemini.exe", "gemini"),
        default_mode="default",
        icon="orb",
        desc_zh="Google Gemini CLI 标准 ACP 引擎（检测到本机安装后自动启用）",
        desc_en="Google Gemini CLI standard ACP engine (auto-enabled when installed locally)",
        supports_assistant=False,
        supports_usage_monitor=False,
        auto_discover_on_all=False,
        requires_installed_for_picker=True,
    ),
    "qwen": EngineSpec(
        id="qwen",
        name="Qwen Code",
        protocol="acp",
        cli_binaries=("qwen",),
        process_names=("qwen.exe", "qwen"),
        default_mode="default",
        icon="layers",
        desc_zh="Qwen Code 标准 ACP 引擎（检测到本机安装后自动启用）",
        desc_en="Qwen Code standard ACP engine (auto-enabled when installed locally)",
        supports_assistant=False,
        supports_usage_monitor=False,
        auto_discover_on_all=False,
        requires_installed_for_picker=True,
    ),
}

# Explicit role-scope projections so callers never conflate work-session engines
# with persistent assistant engines or usage-monitoring engines.
WORK_SESSION_ENGINES: tuple[str, ...] = tuple(_ENGINE_SPECS.keys())
ASSISTANT_ENGINES: tuple[str, ...] = tuple(
    eid for eid, spec in _ENGINE_SPECS.items() if spec.supports_assistant
)
USAGE_MONITOR_ENGINES: tuple[str, ...] = tuple(
    eid for eid, spec in _ENGINE_SPECS.items() if spec.supports_usage_monitor
)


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
    "claude": EngineCapabilities(
        engine="claude",
        label="Claude Code",
        steer_mode="cancel_and_resume",
        rollback_mode="handoff_replay",
        supports_rollback=True,
        supports_fork=True,
        supports_goal=False,
        supports_effort=True,
        supports_fast_mode=False,
        supports_ssh_remote=False,
        rollback_badge_zh="上下文软回滚",
        rollback_badge_en="Context Rollback",
        rollback_summary_zh="新开 Claude Code 会话并在下条消息时带入截断历史；仅撤回对话不改本地文件，原会话保留在历史中。",
        rollback_summary_en="Opens a fresh Claude Code session and replays truncated history on your next message. Local files untouched.",
        rollback_details_zh=(
            "新开 Claude Code 会话，发送下条消息时带入截断历史；",
            "仅撤回对话上下文，不撤销本地文件修改；",
            "原完整会话保留在本地历史中。",
        ),
        rollback_details_en=(
            "Opens a fresh Claude Code session and injects truncated history on your next message.",
            "Conversation context only; local file edits are not reverted.",
            "Original session stays in local history.",
        ),
    ),
    "gemini": EngineCapabilities(
        engine="gemini",
        label="Gemini CLI",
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
        rollback_summary_zh="新开 Gemini CLI 会话并在下条消息时带入截断历史；仅撤回对话不改本地文件，原会话保留在历史中。",
        rollback_summary_en="Opens a fresh Gemini CLI session and replays truncated history on your next message. Local files untouched.",
        rollback_details_zh=(
            "新开 Gemini CLI 会话，发送下条消息时带入截断历史；",
            "仅撤回对话上下文，不撤销本地文件修改；",
            "原完整会话保留在本地历史中。",
        ),
        rollback_details_en=(
            "Opens a fresh Gemini CLI session and injects truncated history on your next message.",
            "Conversation context only; local file edits are not reverted.",
            "Original session stays in local history.",
        ),
    ),
    "qwen": EngineCapabilities(
        engine="qwen",
        label="Qwen Code",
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
        rollback_summary_zh="新开 Qwen Code 会话并在下条消息时带入截断历史；仅撤回对话不改本地文件，原会话保留在历史中。",
        rollback_summary_en="Opens a fresh Qwen Code session and replays truncated history on your next message. Local files untouched.",
        rollback_details_zh=(
            "新开 Qwen Code 会话，发送下条消息时带入截断历史；",
            "仅撤回对话上下文，不撤销本地文件修改；",
            "原完整会话保留在本地历史中。",
        ),
        rollback_details_en=(
            "Opens a fresh Qwen Code session and injects truncated history on your next message.",
            "Conversation context only; local file edits are not reverted.",
            "Original session stays in local history.",
        ),
    ),
}


@dataclass(frozen=True)
class EngineInstallGuide:
    """Code-defined official install manifest for a whitelisted engine (strictly anti-RCE)."""

    engine_id: str
    package_name: str
    docs_url: str
    verify_command: str
    install_commands_macos: tuple[str, ...]
    install_commands_linux: tuple[str, ...]
    install_commands_windows: tuple[str, ...]
    auth_hint_zh: str
    auth_hint_en: str
    notes_zh: str = ""
    notes_en: str = ""


_ENGINE_INSTALL_GUIDES: dict[str, EngineInstallGuide] = {
    "agy": EngineInstallGuide(
        engine_id="agy",
        package_name="Antigravity CLI (agy)",
        docs_url="https://antigravity.google/docs",
        verify_command="agy --version",
        install_commands_macos=("请按官方文档安装 Antigravity 应用/CLI，并确认 agy 已加入 PATH",),
        install_commands_linux=("请按官方文档安装 Antigravity CLI，并确认 agy 已加入 PATH",),
        install_commands_windows=("请按官方文档安装 Antigravity CLI，并确认 agy.exe 已加入 PATH",),
        auth_hint_zh="安装后执行 `agy` 完成账号登录认证。",
        auth_hint_en="Run `agy` after installation to complete account sign-in.",
        notes_zh="建议使用官方发行安装包，无需手动拼接下载脚本。",
        notes_en="Install via the official Antigravity distribution.",
    ),
    "codex": EngineInstallGuide(
        engine_id="codex",
        package_name="@openai/codex",
        docs_url="https://github.com/openai/codex",
        verify_command="codex --version",
        install_commands_macos=("npm install -g @openai/codex", "brew install --cask codex  # 可选：Homebrew"),
        install_commands_linux=("npm install -g @openai/codex",),
        install_commands_windows=("npm install -g @openai/codex",),
        auth_hint_zh="安装后在终端执行 `codex` 登录 OpenAI 账号或配置 OPENAI_API_KEY。",
        auth_hint_en="Run `codex` in a terminal to sign in or configure OPENAI_API_KEY.",
        notes_zh="需要 Node.js 18+（npm 全局安装）或官方客户端。",
        notes_en="Requires Node.js 18+ (global npm install) or official app.",
    ),
    "opencode": EngineInstallGuide(
        engine_id="opencode",
        package_name="opencode-ai",
        docs_url="https://opencode.ai/docs",
        verify_command="opencode --version",
        install_commands_macos=("brew install anomalyco/tap/opencode", "npm install -g opencode-ai"),
        install_commands_linux=("npm install -g opencode-ai",),
        install_commands_windows=("npm install -g opencode-ai",),
        auth_hint_zh="安装后执行 `opencode auth login` 或配置对应模型厂商 API Key。",
        auth_hint_en="Run `opencode auth login` or configure your provider API key after install.",
        notes_zh="支持多模型厂商，安装完成后在设置页点击「刷新模型」即可加载目录。",
        notes_en="Supports multiple providers; click Refresh Models after installation.",
    ),
    "kiro": EngineInstallGuide(
        engine_id="kiro",
        package_name="kiro-cli",
        docs_url="https://kiro.dev/docs/cli/",
        verify_command="kiro-cli --version",
        install_commands_macos=("brew install --cask kiro-cli",),
        install_commands_linux=("请参考官方文档 https://kiro.dev/docs/cli/ 安装 kiro-cli 并加入 PATH",),
        install_commands_windows=("请参考官方文档 https://kiro.dev/docs/cli/ 安装 kiro-cli 并加入 PATH",),
        auth_hint_zh="安装后执行 `kiro-cli login` 完成登录。",
        auth_hint_en="Run `kiro-cli login` after installation to sign in.",
        notes_zh="检测到本机 `kiro-cli` 后会自动在新建会话引擎列表中可用。",
        notes_en="Automatically becomes selectable once `kiro-cli` is detected on PATH.",
    ),
    "claude": EngineInstallGuide(
        engine_id="claude",
        package_name="@anthropic-ai/claude-code",
        docs_url="https://docs.anthropic.com/en/docs/claude-code/overview",
        verify_command="claude --version",
        install_commands_macos=("npm install -g @anthropic-ai/claude-code",),
        install_commands_linux=("npm install -g @anthropic-ai/claude-code",),
        install_commands_windows=("npm install -g @anthropic-ai/claude-code",),
        auth_hint_zh="安装后在终端运行一次 `claude` 完成 Anthropic 账号登录或配置 ANTHROPIC_API_KEY。",
        auth_hint_en="Run `claude` once in a terminal to sign in or configure ANTHROPIC_API_KEY.",
        notes_zh="需要 Node.js 18+（建议 npm 全局安装官方包 @anthropic-ai/claude-code）。",
        notes_en="Requires Node.js 18+ (official npm package @anthropic-ai/claude-code).",
    ),
    "gemini": EngineInstallGuide(
        engine_id="gemini",
        package_name="@google/gemini-cli",
        docs_url="https://github.com/google-gemini/gemini-cli",
        verify_command="gemini --version",
        install_commands_macos=("npm install -g @google/gemini-cli", "brew install gemini-cli  # 可选：Homebrew"),
        install_commands_linux=("npm install -g @google/gemini-cli",),
        install_commands_windows=("npm install -g @google/gemini-cli",),
        auth_hint_zh="安装后在终端运行 `gemini` 登录 Google 账号或配置 GEMINI_API_KEY。",
        auth_hint_en="Run `gemini` in a terminal to sign in with Google or configure GEMINI_API_KEY.",
        notes_zh="需要 Node.js 20+，通过标准 ACP (`gemini --acp`) 协议接入。",
        notes_en="Requires Node.js 20+; integrates via standard ACP (`gemini --acp`).",
    ),
    "qwen": EngineInstallGuide(
        engine_id="qwen",
        package_name="@qwen-code/qwen-code",
        docs_url="https://github.com/QwenLM/qwen-code",
        verify_command="qwen --version",
        install_commands_macos=("npm install -g @qwen-code/qwen-code",),
        install_commands_linux=("npm install -g @qwen-code/qwen-code",),
        install_commands_windows=("npm install -g @qwen-code/qwen-code",),
        auth_hint_zh="安装后在终端运行 `qwen` 完成 Qwen OAuth 登录或配置 API Key。",
        auth_hint_en="Run `qwen` in a terminal to complete Qwen OAuth or configure API key.",
        notes_zh="需要 Node.js 20+，通过标准 ACP (`qwen --acp`) 协议接入。",
        notes_en="Requires Node.js 20+; integrates via standard ACP (`qwen --acp`).",
    ),
}


def _detect_host_os_key(platform_name: str | None = None) -> str:
    raw = str(platform_name or "").strip().lower()
    if not raw:
        import sys

        raw = sys.platform.lower()
    if raw.startswith("darwin") or raw in ("mac", "macos", "osx"):
        return "macos"
    if raw.startswith("win") or raw == "nt":
        return "windows"
    return "linux"


def get_engine_install_guide(
    engine_id: str,
    *,
    platform_name: str | None = None,
    lang: str = "zh",
) -> dict[str, Any]:
    """Return the strictly code-whitelisted install guide & assistant prompt for `engine_id`.

    Never accepts custom commands or arbitrary parameters from callers (anti-RCE).
    """
    eng = validate_engine_id(engine_id)
    guide = _ENGINE_INSTALL_GUIDES.get(eng)
    if guide is None:
        raise ValueError(f"引擎 {eng} 暂无白名单安装指引")
    spec = _ENGINE_SPECS[eng]
    os_key = _detect_host_os_key(platform_name)
    is_en = str(lang or "zh").strip().lower().startswith("en")

    os_labels = {
        "macos": ("macOS", "macOS"),
        "windows": ("Windows", "Windows"),
        "linux": ("Linux", "Linux"),
    }
    os_label = os_labels[os_key][1 if is_en else 0]
    if os_key == "macos":
        cmds = list(guide.install_commands_macos)
    elif os_key == "windows":
        cmds = list(guide.install_commands_windows)
    else:
        cmds = list(guide.install_commands_linux)

    primary_cmd = cmds[0] if cmds else ""
    if is_en:
        cmd_lines = "\n".join(f"- `{c}`" for c in cmds)
        assistant_prompt = (
            f"Please help me install the official CLI for Swarmunity engine **{spec.name}** (`{eng}`) on {os_label}.\n\n"
            f"Strict requirements:\n"
            f"1. Use ONLY the official whitelisted package/install method below (do NOT run unverified `curl | sh` scripts):\n"
            f"   - Official package: `{guide.package_name}`\n"
            f"   - Official docs: {guide.docs_url}\n"
            f"{cmd_lines}\n"
            f"2. First check prerequisites (e.g. `node -v` / `npm -v` or `brew --version` if applicable) and whether `{spec.cli_binaries[0]}` is already on PATH.\n"
            f"3. After installation, verify with `{guide.verify_command}` and confirm the resolved executable path.\n"
            f"4. Report the installed version and any required sign-in step ({guide.auth_hint_en}). "
            f"Once done, I will click Re-probe in Settings → Engines."
        )
    else:
        cmd_lines = "\n".join(f"- `{c}`" for c in cmds)
        assistant_prompt = (
            f"请帮我在本机（{os_label}）安装 Swarmunity 引擎 **{spec.name}**（`{eng}`）的官方 CLI。\n\n"
            f"请严格按以下官方白名单步骤执行（禁止使用未经核验的 `curl | sh` 第三方脚本）：\n"
            f"1. 先检查本机环境依赖（如 `node -v` / `npm -v` 或 `brew --version`）以及 PATH 中是否已有 `{spec.cli_binaries[0]}`。\n"
            f"2. 使用官方受控渠道安装：\n"
            f"   - 官方包名：`{guide.package_name}`\n"
            f"   - 官方文档：{guide.docs_url}\n"
            f"{cmd_lines}\n"
            f"3. 安装完成后执行验证命令：`{guide.verify_command}`，确认版本号和可执行文件路径。\n"
            f"4. 汇报安装结果与后续登录步骤（{guide.auth_hint_zh}）；装完后我会在「设置 → 引擎」点击「重测本机」刷新状态。"
        )

    return {
        "engine_id": eng,
        "engine_name": spec.name,
        "protocol": spec.protocol,
        "os": os_key,
        "os_label": os_label,
        "package_name": guide.package_name,
        "docs_url": guide.docs_url,
        "verify_command": guide.verify_command,
        "install_commands": cmds,
        "primary_command": primary_cmd,
        "commands_by_os": {
            "macos": list(guide.install_commands_macos),
            "linux": list(guide.install_commands_linux),
            "windows": list(guide.install_commands_windows),
        },
        "auth_hint_zh": guide.auth_hint_zh,
        "auth_hint_en": guide.auth_hint_en,
        "notes_zh": guide.notes_zh,
        "notes_en": guide.notes_en,
        "assistant_prompt": assistant_prompt,
    }


def registered_engine_ids() -> tuple[str, ...]:
    """Return all code-registered work-session engine IDs in declaration order."""
    return tuple(_ENGINE_SPECS.keys())


def is_valid_engine_id(engine: str) -> bool:
    return str(engine or "").strip().lower() in _ENGINE_SPECS


def validate_engine_id(engine: str) -> str:
    eng = str(engine or "").strip().lower()
    if eng not in _ENGINE_SPECS:
        allowed = " / ".join(_ENGINE_SPECS.keys())
        raise ValueError(f"不支持的引擎：{engine}（仅支持 {allowed}）")
    return eng


def engine_spec_for(engine: str) -> EngineSpec | None:
    return _ENGINE_SPECS.get(str(engine or "").strip().lower())


def all_engine_specs() -> dict[str, EngineSpec]:
    return dict(_ENGINE_SPECS)


def engine_display_name(engine: str) -> str:
    eng = str(engine or "agy").strip().lower()
    spec = _ENGINE_SPECS.get(eng)
    if spec is not None:
        return spec.name
    return eng or "agy"


def default_mode_for_engine(engine: str) -> str:
    spec = engine_spec_for(engine)
    return spec.default_mode if spec is not None else "auto"


def register_engine_spec(
    spec: EngineSpec,
    capabilities: EngineCapabilities | None = None,
) -> None:
    """Register an engine spec (and optional capabilities) in code for Phase 2+ extensibility."""
    global ALL_ENGINE_NAMES, WORK_SESSION_ENGINES, ASSISTANT_ENGINES, USAGE_MONITOR_ENGINES
    eng = str(spec.id or "").strip().lower()
    if not eng or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", eng):
        raise ValueError(f"非法的引擎标识：{spec.id!r}")
    if not spec.cli_binaries:
        raise ValueError(f"引擎 {eng} 必须声明代码内白名单 cli_binaries")
    for b in spec.cli_binaries:
        if not b or "/" in b or "\\" in b or _UNSAFE_CMD_CHARS_RE.search(b):
            raise ValueError(f"引擎 {eng} 的白名单可执行名非法：{b!r}")
    _ENGINE_SPECS[eng] = spec
    if capabilities is not None:
        _ENGINE_CAPABILITIES[eng] = capabilities
    elif eng not in _ENGINE_CAPABILITIES:
        _ENGINE_CAPABILITIES[eng] = EngineCapabilities(
            engine=eng,
            label=spec.name,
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
            rollback_summary_zh=f"新开 {spec.name} 会话并在下条消息时带入截断历史；仅撤回对话不改本地文件，原会话保留在历史中。",
            rollback_summary_en=f"Opens a fresh {spec.name} session and replays truncated history on your next message. Local files untouched.",
            rollback_details_zh=(
                f"新开 {spec.name} 会话，发送下条消息时带入截断历史；",
                "仅撤回对话上下文，不撤销本地文件修改；",
                "原完整会话保留在本地历史中。",
            ),
            rollback_details_en=(
                f"Opens a fresh {spec.name} session and injects truncated history on your next message.",
                "Conversation context only; local file edits are not reverted.",
                "Original session stays in local history.",
            ),
        )
    ALL_ENGINE_NAMES = tuple(_ENGINE_SPECS.keys())
    WORK_SESSION_ENGINES = ALL_ENGINE_NAMES
    ASSISTANT_ENGINES = tuple(eid for eid, s in _ENGINE_SPECS.items() if s.supports_assistant)
    USAGE_MONITOR_ENGINES = tuple(eid for eid, s in _ENGINE_SPECS.items() if s.supports_usage_monitor)


def validate_cli_binary(engine: str, binary_path: str) -> str:
    """Validate that a resolved CLI binary belongs to the engine's code-defined whitelist (anti-RCE).

    Rejects empty strings, shell metacharacters, and any executable whose basename does not
    match `EngineSpec.cli_binaries` (allowing `.exe`/`.cmd`/`.bat` suffixes for Windows shims).
    """
    eng = validate_engine_id(engine)
    spec = _ENGINE_SPECS[eng]
    raw = str(binary_path or "").strip()
    if not raw or _UNSAFE_CMD_CHARS_RE.search(raw):
        raise ValueError(f"引擎 {eng} 的可执行路径包含非法字符，已拒绝执行")

    # Handle both POSIX and Windows separators regardless of host OS (important for cross-OS tests).
    basename = raw.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if not basename:
        raise ValueError(f"引擎 {eng} 的可执行文件名无效")

    allowed_exact: set[str] = set()
    for bin_name in spec.cli_binaries:
        bn = bin_name.strip().lower()
        allowed_exact.add(bn)
        for ext in _WINDOWS_EXECUTABLE_EXTS:
            allowed_exact.add(bn + ext)

    if basename not in allowed_exact:
        raise ValueError(
            f"安全拦截：可执行文件 {basename!r} 不在引擎 {eng} 的白名单 {list(spec.cli_binaries)} 内"
        )
    return raw


def resolve_whitelisted_cli(engine: str) -> str | None:
    """Resolve the first installed CLI binary from the code-defined whitelist for `engine`."""
    spec = engine_spec_for(engine)
    if spec is None:
        return None
    for candidate in spec.cli_binaries:
        found = shutil.which(candidate)
        if found:
            return validate_cli_binary(spec.id, found)
    return None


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


def _backend_pid(backend: Any) -> int | None:
    if backend is None:
        return None
    for attr in ("get_pid", "get_acp_pid"):
        fn = getattr(backend, attr, None)
        if callable(fn):
            try:
                val = fn()
                if isinstance(val, int) and not isinstance(val, bool):
                    return val
            except Exception:
                continue
    return None


def _backend_running_sessions(backend: Any) -> list[str]:
    """Inspect a backend for currently running sessions without spawning processes."""
    if backend is None:
        return []
    fn = getattr(backend, "running_session_ids", None)
    if callable(fn):
        try:
            return list(fn())
        except Exception:
            return []
    running: list[str] = []
    lock = getattr(backend, "_lock", None)
    workers = getattr(backend, "_workers", None)
    dev_map = getattr(backend, "_development", None)
    if lock is not None:
        with lock:
            if isinstance(workers, dict):
                for sid, w in workers.items():
                    if getattr(w, "status", "") == "running" or getattr(w, "_in_prompt_turn", False):
                        running.append(str(sid))
            if isinstance(dev_map, dict):
                for sid in dev_map:
                    if str(sid) not in running:
                        running.append(str(sid))
    elif isinstance(workers, dict):
        for sid, w in workers.items():
            if getattr(w, "status", "") == "running" or getattr(w, "_in_prompt_turn", False):
                running.append(str(sid))
    return running


class EngineRegistry:
    """Centralized, fault-isolated registry & dispatcher for local and remote SSH engine backends.

    Supports:
    - Table-driven registration & lookup (zero hardcoded if/elif dispatch in daemon.py)
    - Strict lazy loading + dynamic enable/disable without restarting 3722
    - Safety check rejecting disable while any session under that engine is `running`
    - Per-engine fault isolation (errors recorded per engine, never crashing startup/snapshot)
    - Structured `/api/snapshot` `engines` dictionary generation
    """

    _INSTALLED_CACHE_TTL_SEC = 30.0

    def __init__(
        self,
        local_backends: dict[str, Any],
        remote_factory: Callable[[str, dict[str, Any]], Any] | None = None,
        *,
        remote_factories: dict[str, Callable[[dict[str, Any]], Any]] | None = None,
        settings_mgr: Any = None,
    ) -> None:
        self._lock = threading.RLock()
        self._local: dict[str, Any] = {str(k).strip().lower(): v for k, v in local_backends.items()}
        self._remote_factory = remote_factory
        self._remote_factories: dict[str, Callable[[dict[str, Any]], Any]] = {
            str(k).strip().lower(): v for k, v in (remote_factories or {}).items()
        }
        self._settings_mgr = settings_mgr
        self._enabled_overrides: dict[str, bool] = {}
        self._errors: dict[str, str] = {}
        self._installed_cache: dict[str, tuple[float, bool]] = {}
        self._remote_lock = threading.RLock()
        self._remote: dict[tuple[str, str], Any] = {}

    def engine_ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._local.keys())

    def has_engine(self, engine: str) -> bool:
        eng = str(engine or "").strip().lower()
        with self._lock:
            return eng in self._local

    def register(
        self,
        engine_id: str,
        backend_or_factory: Any,
        *,
        remote_factory: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        eng = str(engine_id or "").strip().lower()
        if not eng:
            raise ValueError("engine_id 不能为空")
        with self._lock:
            self._local[eng] = backend_or_factory
            if remote_factory is not None:
                self._remote_factories[eng] = remote_factory

    def record_error(self, engine: str, error: Any) -> None:
        eng = str(engine or "").strip().lower()
        msg = str(error or "").strip()[:300]
        if eng:
            with self._lock:
                self._errors[eng] = msg

    def clear_error(self, engine: str) -> None:
        eng = str(engine or "").strip().lower()
        if eng:
            with self._lock:
                self._errors.pop(eng, None)

    def get_error(self, engine: str) -> str:
        eng = str(engine or "").strip().lower()
        with self._lock:
            return self._errors.get(eng, "")

    def is_enabled(self, engine: str) -> bool:
        eng = str(engine or "agy").strip().lower()
        if self._settings_mgr is not None:
            try:
                return bool(self._settings_mgr.is_enabled(eng))
            except Exception as exc:
                self.record_error(eng, f"读取引擎启用配置失败：{exc}")
        with self._lock:
            return bool(self._enabled_overrides.get(eng, True))

    def ensure_enabled(self, engine: str) -> None:
        eng = str(engine or "agy").strip().lower()
        if not self.is_enabled(eng):
            label = engine_display_name(eng)
            raise EngineDisabledError(
                f"引擎 {label} 当前已停用，请先在「设置 → 引擎」中重新启用后再执行此操作。"
            )

    def running_sessions_for(self, engine: str) -> list[str]:
        eng = str(engine or "").strip().lower()
        running: list[str] = []
        backend = self._resolve_local_safe(eng)
        if backend is not None:
            running.extend(_backend_running_sessions(backend))
        with self._remote_lock:
            remotes = [b for (_host, e), b in self._remote.items() if e == eng]
        for rb in remotes:
            for sid in _backend_running_sessions(rb):
                if sid not in running:
                    running.append(sid)
        return running

    def set_engine_enabled(
        self,
        engine: str,
        enabled: bool,
        *,
        persist: bool = True,
    ) -> dict[str, Any]:
        """Dynamically enable or disable an engine at runtime without restarting 3722.

        Disabling:
        1. Refuses with `EngineInUseError` if any session under this engine is currently `running`.
        2. Shuts down the engine's resident local & remote processes to free memory.
        3. Preserves all persisted records/history for read-only preview.

        Enabling:
        1. Marks the engine enabled and resets backend stop flags.
        2. Strictly lazy: does NOT eagerly spawn any subprocess.
        """
        eng = validate_engine_id(engine)
        target = bool(enabled)
        label = engine_display_name(eng)

        if not target:
            running_ids = self.running_sessions_for(eng)
            if running_ids:
                raise EngineInUseError(
                    f"无法停用 {label}：当前仍有 {len(running_ids)} 个运行中会话，请等待完成或先打断后再停用。",
                    running_session_ids=running_ids,
                )
            # Shut down resident processes for this engine (local + remote) to free memory
            backend = self._resolve_local_safe(eng)
            if backend is not None:
                try:
                    backend.shutdown()
                except Exception as exc:
                    self.record_error(eng, f"停用释放进程异常：{exc}")
            with self._remote_lock:
                remote_keys = [k for k in self._remote if k[1] == eng]
                remotes = [self._remote.pop(k) for k in remote_keys]
            for rb in remotes:
                try:
                    rb.shutdown()
                except Exception as exc:
                    self.record_error(eng, f"停用远程进程异常：{exc}")
        else:
            # Re-enable cleanly without eagerly launching any process (lazy on demand)
            backend = self._resolve_local_safe(eng)
            if backend is not None:
                prep = getattr(backend, "prepare_enable", None)
                if callable(prep):
                    try:
                        prep()
                    except Exception as exc:
                        self.record_error(eng, f"重新启用准备异常：{exc}")
            self.clear_error(eng)

        with self._lock:
            self._enabled_overrides[eng] = target
            self._installed_cache.pop(eng, None)

        if persist and self._settings_mgr is not None:
            try:
                self._settings_mgr.set_enabled(eng, target)
            except Exception as exc:
                self.record_error(eng, f"持久化启停状态失败：{exc}")

        return {
            "engine": eng,
            "name": label,
            "enabled": target,
            "alive": self.is_engine_alive(eng),
            "pid": self.get_engine_pid(eng),
        }

    def _resolve_local(self, eng: str) -> Any:
        with self._lock:
            entry = self._local.get(eng)
            if entry is None:
                entry = self._local.get("agy")
        if entry is None:
            raise ValueError(f"未注册引擎：{eng}")
        return entry() if callable(entry) else entry

    def _resolve_local_safe(self, eng: str) -> Any | None:
        with self._lock:
            entry = self._local.get(eng)
        if entry is None:
            return None
        try:
            return entry() if callable(entry) else entry
        except Exception as exc:
            self.record_error(eng, f"引擎初始化失败：{exc}")
            return None

    def get(self, engine: str, ssh_host: str = "", *, require_enabled: bool = False) -> Any:
        eng = str(engine or "agy").strip().lower()
        if require_enabled:
            self.ensure_enabled(eng)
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
            per_eng_factory = self._remote_factories.get(eng)
            if per_eng_factory is not None:
                backend = per_eng_factory(host_cfg)
            elif self._remote_factory is not None:
                backend = self._remote_factory(eng, host_cfg)
            else:
                raise ValueError(f"未配置远程引擎工厂：{eng}@{clean_ssh}")
            self._remote[key] = backend
            return backend

    def local_backends(self) -> tuple[Any, ...]:
        out: list[Any] = []
        for eng in self.engine_ids():
            b = self._resolve_local_safe(eng)
            if b is not None:
                out.append(b)
        return tuple(out)

    def local_items(self) -> list[tuple[str, Any]]:
        out: list[tuple[str, Any]] = []
        for eng in self.engine_ids():
            b = self._resolve_local_safe(eng)
            if b is not None:
                out.append((eng, b))
        return out

    def remote_backends(self) -> list[Any]:
        with self._remote_lock:
            return list(self._remote.values())

    def all_live_backends(self) -> list[Any]:
        return [*self.local_backends(), *self.remote_backends()]

    def is_engine_alive(self, engine: str) -> bool:
        eng = str(engine or "").strip().lower()
        b = self._resolve_local_safe(eng)
        if b is None:
            return False
        try:
            return bool(b.is_alive())
        except Exception as exc:
            self.record_error(eng, exc)
            return False

    def get_engine_pid(self, engine: str) -> int | None:
        eng = str(engine or "").strip().lower()
        b = self._resolve_local_safe(eng)
        return _backend_pid(b)

    def is_engine_installed(self, engine: str, *, force: bool = False) -> bool:
        """Non-blocking passive CLI presence check with short TTL cache (never spawns subprocesses)."""
        eng = str(engine or "").strip().lower()
        now = time.monotonic()
        if not force:
            with self._lock:
                cached = self._installed_cache.get(eng)
                if cached is not None and (now - cached[0]) < self._INSTALLED_CACHE_TTL_SEC:
                    return cached[1]
        installed = False
        b = self._resolve_local_safe(eng)
        try:
            is_avail_fn = getattr(b, "is_available", None) if b is not None else None
            if callable(is_avail_fn):
                installed = bool(is_avail_fn())
            else:
                installed = bool(resolve_whitelisted_cli(eng))
        except Exception as exc:
            self.record_error(eng, f"探测 CLI 异常：{exc}")
            installed = False
        with self._lock:
            self._installed_cache[eng] = (now, installed)
        return installed

    def get_engine_catalog(self, engine: str) -> tuple[list[dict[str, Any]], list[dict[str, str]], list[dict[str, str]]]:
        """Fault-isolated retrieval of `(models, modes, efforts)` for an engine."""
        eng = str(engine or "").strip().lower()
        b = self._resolve_local_safe(eng)
        if b is None:
            return [], [], []
        models: list[dict[str, Any]] = []
        modes: list[dict[str, str]] = []
        efforts: list[dict[str, str]] = []
        try:
            get_cat = getattr(b, "get_catalog", None)
            if callable(get_cat):
                m_list, mode_list = get_cat()
                if isinstance(m_list, list):
                    models = list(m_list)
                if isinstance(mode_list, list):
                    modes = list(mode_list)
        except Exception as exc:
            self.record_error(eng, f"读取模型目录异常：{exc}")
        try:
            get_eff = getattr(b, "get_efforts_catalog", None)
            if callable(get_eff):
                e_list = get_eff()
                if isinstance(e_list, list):
                    efforts = list(e_list)
        except Exception as exc:
            self.record_error(eng, f"读取推理强度目录异常：{exc}")
        return models, modes, efforts

    def capabilities_map(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for eng in self.engine_ids():
            backend = self._resolve_local_safe(eng)
            cap = None
            if backend is not None:
                try:
                    cap_fn = getattr(backend, "capabilities", None)
                    cap = cap_fn() if callable(cap_fn) else None
                except Exception as exc:
                    self.record_error(eng, exc)
            if isinstance(cap, EngineCapabilities):
                out[eng] = cap.to_dict()
            else:
                out[eng] = engine_capabilities_for(eng).to_dict()
        return out

    def build_engines_snapshot(
        self,
        items: list[Any] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Build the structured `/api/snapshot` `engines` dictionary with full fault isolation."""
        session_stats: dict[str, dict[str, int]] = {}
        for it in items or []:
            src = (
                getattr(it, "source_type", None)
                if not isinstance(it, dict)
                else it.get("source_type")
            )
            eng = str(src or "").strip().lower()
            if not eng or eng == "manual":
                continue
            st = session_stats.setdefault(eng, {"total": 0, "active": 0, "running": 0})
            st["total"] += 1
            state = getattr(it, "state", None) if not isinstance(it, dict) else it.get("state")
            worker = getattr(it, "worker", None) if not isinstance(it, dict) else it.get("worker")
            w_status = (
                getattr(worker, "status", None)
                if worker is not None and not isinstance(worker, dict)
                else (worker.get("status") if isinstance(worker, dict) else None)
            )
            if state != "hibernated":
                st["active"] += 1
            if state == "running" or w_status == "running":
                st["running"] += 1

        caps = self.capabilities_map()
        out: dict[str, dict[str, Any]] = {}
        for eng in self.engine_ids():
            spec = engine_spec_for(eng)
            enabled = self.is_enabled(eng)
            alive = self.is_engine_alive(eng)
            pid = self.get_engine_pid(eng)
            installed = self.is_engine_installed(eng)
            available = bool(enabled and (installed or alive))
            models, modes, efforts = self.get_engine_catalog(eng)
            err = self.get_error(eng)
            stats = session_stats.get(eng, {"total": 0, "active": 0, "running": 0})
            out[eng] = {
                "id": eng,
                "name": spec.name if spec else engine_display_name(eng),
                "protocol": spec.protocol if spec else "acp",
                "enabled": enabled,
                "installed": installed,
                "available": available,
                "alive": alive,
                "pid": pid,
                "error": err,
                "default_mode": spec.default_mode if spec else "auto",
                "icon": spec.icon if spec else "plug",
                "desc_zh": spec.desc_zh if spec else "",
                "desc_en": spec.desc_en if spec else "",
                "supports_work_session": True,
                "supports_assistant": bool(spec.supports_assistant) if spec else False,
                "supports_usage_monitor": bool(spec.supports_usage_monitor) if spec else False,
                "requires_installed_for_picker": bool(spec.requires_installed_for_picker) if spec else False,
                "models": models,
                "modes": modes,
                "efforts": efforts,
                "capabilities": caps.get(eng, engine_capabilities_for(eng).to_dict()),
                "sessions": dict(stats),
            }
        return out

    def shutdown_all(self) -> None:
        """Fault-isolated shutdown of every registered local and remote backend."""
        for eng, b in self.local_items():
            try:
                b.shutdown()
            except Exception as exc:
                self.record_error(eng, exc)
        self.shutdown_remote()

    def shutdown_remote(self) -> None:
        with self._remote_lock:
            backends = list(self._remote.values())
            self._remote.clear()
        for b in backends:
            try:
                b.shutdown()
            except Exception:
                pass
