# AGENTS.md — Swarmunity 项目架构与开发指南

> 本文档面向所有参与 Swarmunity 开发的 Agent 与维护者，整理当前架构、核心功能、目录职责、运维铁律与构建流程。个人 VPS / 私有节点运维信息放在被 `.gitignore` 忽略的 `AGENTS.local.md` 与 `publish.local.json` 中，不入库。

---

## 1. 项目定位

**Swarmunity** 是 Local-First 的个人多 Agent 托管指挥台 + 可插拔角色包（`.swarmpack.zip`）助理系统：

- **双引擎无头托管**：统一管理本机 **`agy` (`agy acp --stdio --process-per-session`)** 与 **`Codex` (`codex app-server --stdio`)** 会话，以及纯记录用的**手动任务卡**（支持一键就地无损转为活跃 Agent 会话）。
- **可插拔角色包（Companion Packs）**：内核纯净无预设角色立绘，每个人的助理名称、透明底立绘、头像、卧底皮肤、说话风格与音色完全保存在私有 `data/` 中，支持一键导入 / 导出 `.swarmpack.zip` 分享（自动剔除密钥与聊天记录）。
- **记忆、静默预判与轻量排队**：后台静默按前缀缓存优化预判所有 `waiting_input` 会话的下一步回复，顺手生成外层卡片一句话战报；支持便签式草稿与运行中排队发。
- **双端一致 + 反向隧道远程访问**：React + Vite 编译为纯静态资源由 Python 托管（零 Node 运行时依赖），桌面端 + 手机端 (`<= 768px`) 原生感 App 壳，通过主动出站 WSS 隧道（`bridge.py` ↔ `relay.py`）安全穿透外网；登录后按节点自供前端，杜绝跨节点版本错配，大文件（PDF/视频等）自动按 2MB Range 分片流式传输。

---

## 2. 解耦进程架构

```text
[本地 PC / 远端节点]
├─ Swarm Daemon (127.0.0.1:3722)  ← zhongling/daemon.py
│    ├─ 独占管理 agy ACP 常驻进程 & 所有 agy Workers (zhongling/swarm.py)
│    ├─ 独占管理 codex app-server 常驻进程 & 所有 Codex Workers (zhongling/codex_backend.py)
│    ├─ 持久化 ManagedStore (data/managed_sessions.json, preferences, chat_history)
│    └─ 实时 SSE 快照流 (/api/events)
│
├─ Web UI & Agentic BFF (127.0.0.1:3721)  ← zhongling/ui_server.py (由 run.py 托管，支持「🔄 重新加载」安全重启)
│    ├─ 提供静态前端 web/ (Cache-Control: no-store)
│    ├─ 常驻双引擎助理 / 巡检简报 / 后台盯盘 (assistant_session.py, agentic.py, watchers.py)
│    ├─ 动态品牌与角色包导入导出 (brand.py, persona.py, character_pack.py)
│    ├─ 思维镜像与前缀缓存静默预判 (style_memory.py)
│    ├─ 图形/渲染结果只读预览器：EXR/HDR/A-B Diff/PDF/HTML/视频 (media_viewer.py)
│    └─ 透明代理其余 /api/* 与 SSE 到 3722
│
└─ Reverse Tunnel Bridge  ← zhongling/bridge.py (run.py 按 relay.json 自动拉起)
     └─ 主动出站 WSS 连接到公网中继，将外网请求转发回本地 127.0.0.1:3721

[公网 VPS 中继（可选）]
└─ zhongling/relay.py
     ├─ 节点识别码 + 访问密码 Cookie 鉴权 (web/login.html)，支持自助修改连接密码
     ├─ 登录后按节点自供各自前端（含内容哈希 dist LRU 缓存），零跨节点版本错配
     └─ 通过 WSS 隧道转发 HTTP / 大文件 Range 流式传输 & SSE
```

---

## 3. 重要运维铁律（必读）

1. **自举安全红线（严禁擅自杀 `3722` Daemon）**
   - 用户经常直接在界面里和 Agent 对话，当前会话本身可能就运行在 `3722` Swarm Daemon 内。
   - **不要主动 kill/重启 `3722`**；如修改了 `daemon.py` / `swarm.py` / `codex_backend.py` / `store.py`，做完 `py_compile` 语法检查后提醒用户方便时通过预约重启或 `restart.bat` 生效。
   - 如仅修改了 `ui_server.py` / `agentic.py` / `style_memory.py` / `brand.py` / `character_pack.py`，调用 `/api/ui/reload` 或点击页面顶部 **`🔄 重新加载`**（仅安全重启 `3721`，完全不打断 `3722`）。
   - 如仅修改了前端 `frontend/`，执行 `npm run build` 后刷新浏览器即生效（中继会自动从对应节点拉取新版前端）。
2. **相对路径子目录兼容**
   - 前端必须同时在 `/`（本地）和子路径（如 `/zl/`）正常工作：所有请求统一走 `frontend/src/api.js` 的 `appUrl(...)`；`frontend/vite.config.js` 使用 `base: "./"` + `staticSubpathPrefix` 插件，且 `emptyOutDir: false` 以保留独立静态页（`web/login.html`、`web/collab_room.html`、`web/relay_admin.html`、`web/styles.css`、`web/assets/*`、`web/pwa/*`）。**主工作台 React 样式统一写在 `frontend/src/styles.css`**，`web/styles.css` 仅保留给上述独立静态页共用基础变量与控件。
3. **Windows 平台细节**
   - 所有后台子进程必须带 `subprocess.CREATE_NO_WINDOW`（且不混用 `DETACHED_PROCESS`），杜绝弹出黑色控制台窗口。
   - Windows PowerShell 5.1 不支持 `&&` / `||`；远端 SSH 执行 bash 脚本时通过 `tr -d '\r' | bash -s` 过滤 CRLF。
4. **Markdown 渲染性能**
   - `frontend/src/markdown.js` 使用线性 $O(N)$ 链接扫描器 `replaceMarkdownLinks()`，严禁改回含嵌套量词的正则。
5. **敏感配置与个人角色严格隔离**
   - `data/`、`relay.json`、`relay_server.json`、`publish.local.json`、`AGENTS.local.md`、`dist_packages/`、`*.swarmpack.zip` 均已在 `.gitignore` 中忽略；**严禁将密码、密钥、个人服务器 IP 或私有立绘写入代码库**。
6. **大媒体与长会话上传流量隔离（`.tempmediaStorage` 盲区）**
   - `agy` 长期会话直接批量读取大 PDF / 视频 / 多张图片会让 `brain/<id>/.tempmediaStorage/` 迅速膨胀（即使 `.db` 仅十几 MB），导致每步工具调用反复重传活跃媒体并易撞 `EOF`。批量阅览大 PDF / 视频 / 渲染图时优先派临时 `invoke_subagent` 隔离提取文字结论；可用 `python -m zhongling.ctl bloated` 体检，`.tempmediaStorage ≥ 30 MB` 或 `.db ≥ 50 MB` 时走标准 Handoff 交接开新。
7. **中继可信代理边界**：中继只对 `ZHONGLING_TRUSTED_PROXY_IPS` 中配置的直接代理接受 `X-Real-IP` / `X-Forwarded-For`，默认仅回环地址。公网直连必须以 TCP peer 限流；`/tunnel/ws` 对带 Origin 的浏览器握手校验同 Host，原生 bridge 可以不带 Origin。
8. **HTML 媒体预览必须隔离**：本地 HTML 报告及其相对资源只能通过高熵 LRU token 读取；响应必须使用不带 `allow-same-origin` 的隔离 sandbox CSP，阻断网络连接、表单提交与对象嵌入，防止预览内容获得 `3721` 同源权限。
9. **E2EE handoff 与防重放**：GitHub Pages handoff 只使用 15 分钟 relay `e2ee1` bearer，限定 E2EE status/RPC/events，且 password update 后立即吊销；绝不复用 7 天通用 Relay session。请求 ID 防重放缓存必须跨进程重启持久保留完整 TTL，不得提前淘汰 TTL 内的 ID；容量满时拒绝新请求并在过期项清理后恢复。Relay 与本地 BFF 必须在流式读取时执行 32 MiB E2EE RPC 上限。细节见 `docs/E2EE_SECURITY.md`。

---

## 4. 常用开发与发布命令

### 1) 后端语法自检与单测
```powershell
python -m py_compile (Get-ChildItem zhongling\*.py).FullName run.py
python -m pytest tests\ -q
```

### 2) 编译前端静态包（输出到 `web/`）
```powershell
if (Test-Path 'web\dist') { Remove-Item -Recurse -Force 'web\dist' }
Set-Location 'frontend'
npm run build
```

### 3) 导出纯净节点分发包（无角色立绘、无推送/热更新模块）
```powershell
python scripts\export_node_kit.py --build
```

### 4) 发布公网 OTA 代码包（按 `publish.local.json` 配置）
```powershell
python scripts\publish_release.py --build --notes "本次更新说明"
```

### OTA Ed25519 签名发布
- Use only an owner-provisioned Ed25519 public trust key on portal, relays, and clients; production private keys stay on an offline publisher and must never enter this checkout.
- Set `SWARMUNITY_OTA_SIGNING_KEY_FILE` and `SWARMUNITY_OTA_SIGNING_KEY_ID` for the publisher. Keep `SWARMUNITY_OTA_TRUSTED_PUBLIC_KEYS_JSON` synchronized across verifiers, overlap keys during rotation, and publish revocations to all verifiers.
- Leave `SWARMUNITY_OTA_REQUIRE_SIGNATURE` disabled until all active clients have verifier-capable code and a signed release has been confirmed. Follow `docs/OTA_SIGNATURE_ROLLOUT.md`.

- E2EE replay admission: retain IDs for at least 240 seconds across processes/restarts; a single SQLite transaction prunes expired IDs and enforces a global 8192-ID budget across key rotations. Storage failures return 503 before dispatch. Handoff tokens bind the exact password-update epoch; see `docs/E2EE_SECURITY.md` for upgrade/rollback limits.
- Cross-relay A2A attachment downloads must enforce the protocol attachment byte maximum while streaming the S2S response; do not buffer an untrusted peer response and only check size afterwards. Oversize replies are rejected and closed.
