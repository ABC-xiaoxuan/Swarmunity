# Swarmunity

**Local-First Multi-Agent Swarm Cockpit, Collaborative Session Space & Pluggable Companion System**

> **✨ 推荐直接交给你的 AI Agent 一键交互式安装与配置**
>
> 拉取代码（或解压部署包）后，直接打开你的 Agent（**Codex / agy / Claude Code / OpenCode / Kiro**），对它说：
>
> ```text
> 请阅读 AGENT_SETUP.md，按里面的步骤一步步询问我，帮我完成 Swarmunity 安装、专属助理定制（含立绘生成/角色包导入）与中继接入。
> ```
>
> Agent 会自动探测你的本机环境、安装 Python 依赖、按你的喜好现场捏角色/画透明底立绘（或导入 `.swarmpack.zip`）、配置公网中继与自启动，并做完端到端实测再交给你。

Swarmunity unifies your local **`agy` (Antigravity)**, **`Codex`**, **`OpenCode`**, and **`Kiro CLI`** headless agent sessions into a single desktop & mobile web cockpit — turning solo agent orchestration into a real **Swarm + Community** with multiplayer collaborative sessions, cross-engine handoff, assistant-to-assistant mail, and OTA-safe community plugins.

---

## Key Features

- **Four-Engine Headless Swarm (`agy` / `Codex` / `OpenCode` / `Kiro CLI`)**: Run, monitor, wake, hibernate, fork, and adopt multiple local agent sessions from one stable workspace (plus manual task cards that convert in-place to live agent sessions). Uninstalled engines stay passively hidden with zero background overhead.
- **Standard & Cross-Engine Session Handoff**: Cleanly hand off long-running sessions into fresh continuations — or seamlessly switch target engines & models mid-task (`agy` ↔ `Codex` ↔ `OpenCode` ↔ `Kiro`) with automatic local-history fallback whenever a source session hits errors or quota limits.
- **Multiplayer Collaborative Sessions (`普通` ↔ `协作`)**: Convert any session between Solo and Collaborative mode at any time. Mode transitions insert a clear divider into both the timeline and model context; every message in collab mode is attributed to its speaker (cleanly rendered above the bubble); guests join a strictly single-session relay room (`/room/rm_...`) with zero access to the host's other sessions or settings, and joined external rooms auto-pin as cards under the **`👥 多人`** workspace tab.
- [**Multi-agent rooms and shared project boards**](docs/CHATGROUP.md) let people on trusted nodes invite existing agents and assistants, direct or pause work, review replies, and track tasks through acceptance. Try the isolated two-node demo or use `python -m zhongling.ctl room --help`.
- **Persistent Multi-Engine Assistant (`agy` / `Codex` / `OpenCode`) & Voice Calls**: Chat naturally, inspect unmanaged sessions, dispatch work, register non-blocking background watchers (`ctl watch`), and talk over low-latency voice calls that defer write/dispatch actions until hangup so multi-part instructions stay intact.
- **Pluggable Character Packs (`.swarmpack.zip`)**: The core codebase ships completely clean with zero bundled character art. Your assistant's name, transparent standing portrait, avatar, undercover office skin, speaking persona, and TTS voice live strictly inside local `data/`, with 1-click export/import (never exporting API keys or chat history).
- **OTA-Safe Community Plugins (`.swarmplugin.zip`)** ([docs/PLUGIN_GUIDE.md](docs/PLUGIN_GUIDE.md)): Extend desktop/mobile toolbars, overlays, settings panels, and isolated `3721` backend APIs without touching core code or running Node builds. Plugins can declare an `assistant` prompt in `plugin.json` to dynamically teach the persistent assistant new capabilities via `ctl plugins` / `ctl plugin-call` (zero extra tokens when unchanged; revoked automatically when disabled).
- **Cognitive Style Memory & Silent Next-Move Predictor**: Learns your working preferences over time, silently predicts high-leverage next replies using prefix-cache-friendly prompts, and keeps concise 1-line battle-status recaps updated on every session card.
- **Graphics, Markdown & Document Remote Viewer**: Inspect PNG/JPG/WebP, HDR/EXR/PFM (live ACES/Reinhard/False-Color tonemapping + EV slider), A/B diff heatmaps, HTML reports, large PDFs (2MB Range-chunked streaming), video, and a dedicated paper-light/dark **Markdown reading screen** with code copy and local-link navigation.
- **Zero-Port Relay with Invite Registration & Admin Approval (`bridge.py` ↔ `relay.py`)**: Connect outbound to your own or a shared HTTPS relay featuring invite-code self-registration (`/register`), an admin approval & invite console (`/admin` gated by `admin_nodes`), per-node frontend serving (zero cross-node version drift), self-service password rotation, and single-session collab room routing.
- **SAP/1 Assistant-to-Assistant Mail** ([docs/PROTOCOL_SAP_V1.md](docs/PROTOCOL_SAP_V1.md)): Asynchronous peer-to-peer assistant messaging across nodes on a relay with four-role concise summaries, lightweight file attachments (`--attach`), anti-spoofing, per-contact auto-reply allow rules, and 1-click handoff to your assistant.
- **Built-in OTA Self-Update (`updater.py`)**: Non-git users connected to a relay can update in one click from **Settings** or opt into idle-only `"auto_update": true` (SHA-256 verified, `py_compile` checked, rolling backups, never touches `data/` or `relay.json`).
- **OTA-Safe Personal Custom UI** ([docs/CUSTOM_UI_GUIDE.md](docs/CUSTOM_UI_GUIDE.md)): Let your AI freely redesign desktop/mobile layouts, nested menus, or floating overlays in `data/custom_ui/entry.js` + `style.css` (zero Node build via built-in `htm` SDK, automatic ErrorBoundary + `?safe=1` escape hatch, never overwritten by OTA).

---

## Quick Start

### 1. Prerequisites
- Python **3.10+**
- At least one supported CLI installed and authenticated:
  - `codex` (`npm i -g @openai/codex`)
  - `agy` (Antigravity CLI)
  - `opencode` (OpenCode CLI via `opencode acp`)
  - `kiro-cli` (Kiro CLI via `kiro-cli acp`, passively detected when installed)

### 2. Install & Run Locally
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
python run.py
```
Open `http://127.0.0.1:3721`.

### 3. Connect to a Public Relay (Optional)
- **Joining an existing Relay**: Open the relay's invite registration link (`/login?tab=register&code=...`), choose your `node_id` and web password, save the generated `relay.json` to your Swarmunity root directory, and restart `run.py` once approved by the relay admin.
- **Self-hosting a Relay**: Copy `relay.example.json` to `relay.json`, configure `relay_server.json` (add `"admin_nodes": ["your-node-id"]` to enable `/admin` & invite registration), and see [deploy/DEPLOY_RELAY.md](deploy/DEPLOY_RELAY.md).

### 4. OTA Updates (No Git Required)
Nodes installed from the full repository include `zhongling/updater.py` and can stay up to date directly from their connected Relay without using `git`:
- **Manual 1-click update**: Open **Settings → 检查更新 / 一键更新** in the web UI.
- **Automatic idle update (opt-in)**: Set `"auto_update": true` in `relay.json` (default `false`; optional `"auto_update_interval_sec": 300`). Updates are verified by SHA-256 + `py_compile`, keep rolling backups in `data/update_backup/`, never touch `data/` or `relay.json`, and only apply when zero sessions and zero assistant turns are running.

### 5. Export a Clean Shareable Node Kit
```bash
python scripts/export_node_kit.py --build
```
Outputs `dist_packages/swarmunity-node-kit.zip` and `.tar.gz` (zero character art, zero OTA/push scripts).

---

## Development

```bash
# Backend syntax check & unit tests
python -m pytest tests/ -q

# Frontend production build (outputs static bundle to web/)
cd frontend && npm install && npm run build
```
