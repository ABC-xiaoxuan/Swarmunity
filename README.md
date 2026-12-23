# Swarmunity

**Local-First Multi-Agent Swarm Cockpit & Pluggable Companion System**

> **🤖 推荐直接交给你的 AI Agent 一键交互式安装与配置**
>
> 拉取代码（或解压部署包）后，直接打开你的 Agent（**Codex / agy / Claude Code**），对它说：
>
> ```text
> 请阅读 AGENT_SETUP.md，按里面的步骤一步步询问我，帮我完成 Swarmunity 安装、专属助理定制（含立绘生成/角色包导入）与中继接入。
> ```
>
> Agent 会自动探测你的本机环境、安装 Python 依赖、按你的喜好现场捏角色/画透明底立绘（或导入 `.swarmpack.zip`）、配置公网中继与自启动，并做完端到端实测再交给你。

Swarmunity unifies your local **`Codex`** and **`agy` (Antigravity)** headless agent sessions into a single desktop & mobile web cockpit, paired with a persistent dual-engine assistant, rich rendering/document previews, and secure remote access over an outbound WebSocket relay.

---

## Key Features

- **Dual-Engine Headless Swarm**: Run, monitor, wake, hibernate, fork, and adopt multiple `agy` and `Codex` sessions from one stable workspace (plus manual task cards that convert in-place to live agent sessions).
- **Pluggable Character Packs (`.swarmpack.zip`)**: The core codebase ships completely clean with zero bundled character art. Your assistant's name, transparent standing portrait, avatar, undercover office skin, speaking persona, and TTS voice live strictly inside local `data/`, with 1-click export/import to share character packs safely (zero API keys or chat history ever exported).
- **Persistent Dual-Engine Assistant (`agy` / `Codex`)**: Chat naturally, inspect unmanaged sessions, dispatch work, and register non-blocking background watchers (`ctl watch`) that hand off work automatically when a long job finishes.
- **Cognitive Style Memory & Silent Next-Move Predictor**: Learns your working preferences over time, silently predicts high-leverage next replies using prefix-cache-friendly prompts, and updates concise 1-line battle-status recaps on your session cards.
- **Graphics & Document Remote Viewer**: Inspect PNG/JPG/WebP, HDR/EXR/PFM (live ACES/Reinhard/False-Color tonemapping + EV slider), A/B diff heatmaps, HTML reports, large PDFs (2MB Range-chunked streaming), and video directly from mobile or desktop.
- **Zero-Port Remote Access (`bridge.py` ↔ `relay.py`)**: Connect outbound to your own or a shared HTTPS relay with per-node login passwords (user-changeable in Settings), per-node frontend serving (zero cross-node version drift), and automatic session revocation on password change.
- **SAP/1 Assistant-to-Assistant Mail** ([docs/PROTOCOL_SAP_V1.md](docs/PROTOCOL_SAP_V1.md)): Asynchronous dual-audience (`for_user` / `for_llm`) messaging across nodes on a relay with relay anti-spoofing, per-contact auto-reply allow rules, and 1-click handoff to your assistant.
- **Built-in OTA Self-Update (`updater.py`)**: Non-git users connected to a relay can update in one click from **Settings** or opt into idle-only `"auto_update": true` (SHA-256 verified, `py_compile` checked, rolling backups, never touches `data/` or `relay.json`).
- **OTA-Safe Personal Custom UI** ([docs/CUSTOM_UI_GUIDE.md](docs/CUSTOM_UI_GUIDE.md)): Let your AI freely redesign desktop/mobile layouts, nested menus, or floating overlays in `data/custom_ui/entry.js` + `style.css` (zero Node build required via built-in `htm` SDK, automatic ErrorBoundary + `?safe=1` fallback, never overwritten by OTA).

---

## Quick Start

### 1. Prerequisites
- Python **3.10+**
- At least one supported CLI installed and configured:
  - `codex` (`npm i -g @openai/codex`)
  - `agy` (optional)

### 2. Install & Run Locally
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
python run.py
```
Open `http://127.0.0.1:3721`.

### Agent Engines
Swarmunity can manage `agy`, Codex, and OpenCode sessions. To use OpenCode, install and authenticate the OpenCode CLI on the node, ensure `opencode` is available on `PATH`, then select **OpenCode (ACP)** when creating a managed session. Swarmunity starts OpenCode through its `opencode acp` command and keeps the agent's provider credentials in OpenCode's own configuration.

### 3. Connect to a Public Relay (Optional)
Copy `relay.example.json` to `relay.json`, fill in your `relay_url`, `node_id`, and `tunnel_secret`, then restart `run.py`. See [deploy/DEPLOY_RELAY.md](deploy/DEPLOY_RELAY.md) if you want to self-host the relay server.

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
# Frontend build (outputs static bundle to web/)
cd frontend && npm install && npm run build

# Backend tests
python -m pytest tests/ -q
```
