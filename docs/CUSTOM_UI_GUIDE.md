# Swarmunity 个人定制 UI 指南（面向 AI 助手与维护者）

> 本文档面向用户的 AI 助手与个人维护者，说明如何在**不修改核心代码、不被 OTA 更新覆盖、零 Node 构建依赖**的前提下，自由定制属于自己的 Swarmunity 桌面端 / 手机端界面、功能菜单嵌套逻辑与交互布局。

---

## 1. 核心机制（为什么不会跟 OTA 冲突）

Swarmunity 把**数据/业务逻辑**与**界面壳层**彻底拆开：

- **核心业务内核**（`frontend/src/App.jsx`）：统一管理 SSE 实时流、会话列表、消息拉取、站内信、提示板、浏览器通知、所有内置弹窗（新建会话、站内信、画廊/EXR/视频预览器、语音通话、设置、镜像等），并把全部状态与操作收口为一个 `props` 对象。
- **个人 UI 覆盖层**（`data/custom_ui/`）：位于受 `.gitignore` 与 OTA 永久保护的 `data/` 目录下。
  - `data/custom_ui/entry.js`：原生 ES Module（浏览器直接加载，**不需要安装 Node / npm**，写完刷新浏览器立刻生效）。
  - `data/custom_ui/style.css`：可选附加样式表，自动加载、无缓存。
  - 支持相对路径拆分模块（例如在 `entry.js` 中 `import { Sidebar } from "./sidebar.js"`，都会自动从 `/api/custom-ui/files/...` 加载，本地 `/` 与公网中继 `/zl/` 双端一致）。
- **防砖安全网**：
  - 自定义 UI 加载失败或渲染抛出异常时，Swarmunity 会**自动捕获并瞬间回落到官方默认界面**，顶部仅弹一条带报错内容的提示条，绝不白屏锁死。
  - 随时在网址末尾加 **`?safe=1`**（如 `http://127.0.0.1:3721/?safe=1` 或 `https://你的域名/zl/?safe=1`）可强制跳过自定义 UI 进入官方默认界面。

---

## 2. `data/custom_ui/entry.js` 可导出接口

`entry.js` 只需按需导出以下任意一项，**未导出的部分自动沿用官方默认实现**：

| 导出名 | 签名 | 作用 |
| :--- | :--- | :--- |
| `DesktopShell` | `export function DesktopShell(props)` | 接管桌面端主界面（`> 768px`）。所有核心弹窗与 Toast 仍由 `App.jsx` 托管，你只需专心排菜单、侧栏、卡片与工作区。 |
| `MobileShell` | `export function MobileShell(props)` | 接管手机端主界面（`<= 768px`），自由定义底部导航 Tab、嵌套抽屉与快捷入口。 |
| `Overlay` | `export function Overlay(props)` | 保留官方默认界面不动，仅在上方叠加一层你自己的悬浮导航栏、命令面板或自定义侧边工具条。 |
| `init` | `export function init(sdk)` | 可选初始化钩子（可返回清理函数），适合注册全局快捷键或一次性副作用。 |

> **零编译写 JSX 风格模板**：`props.sdk.html` 是已绑定 `React.createElement` 的 `htm` 标签函数，可直接写：
> ```js
> const { html, useState, MessageList } = props.sdk;
> return html`<div className="my-wrap"><${MessageList} messages=${msgs} /></div>`;
> ```
> 顶层代码也可从 `window.__SWARMUNITY_SDK__` 读取同一个 `sdk` 对象。

---

## 3. `props.sdk` 提供的能力与内置重组件

不要重复造轮子！直接从 `props.sdk` 复用以下全部官方能力：

### React 与模板工具
- `React`, `html` (`htm.bind(React.createElement)`), `h` (`React.createElement`), `Fragment`
- `useState`, `useEffect`, `useLayoutEffect`, `useMemo`, `useRef`, `useCallback`

### 工具与 API（自动兼容 `/` 与 `/zl/` 子路径）
- `api(path, options)`：封装好的 JSON 请求（401 自动跳登录）
- `appUrl(path)`：将 `/api/...` 或静态路径转为子路径安全 URL（**任何 `fetch` / `<img src>` / `<a href>` 务必包裹 `appUrl(...)`**）
- `renderMarkdown(md)`：内置 $O(N)$ Markdown + KaTeX 数学公式渲染器
- `fmtRelative(iso)`、`fmtDuration(sec)`、`getBrandAssets(undercover, brandConfig)`
- `playBellChime(enabled)`、`notifyDesktop(enabled, title, body, opts)`
- `STATE_LABELS`、`IDEA_STATUS_LABELS`
- `mediaRenderUrl(path, opts)`、`mediaDiffUrl(a, b, opts)`、`mediaRawUrl(path)`
- `formatUsagePillText(usage, compact)`、`formatUsagePillTitle(usage)`

### 可直接复用的官方重组件
- `DefaultDesktop` / `DefaultMobile`：官方原版桌面/手机壳（可以直接包一层再改造！）
- `MessageList` / `SingleMessage`：官方会话消息流（自带上滑自动加载更早历史、像素锚定、Markdown/KaTeX、结果预览条、代码复制）
- `AssistantChatTimeline` / `AssistantMessageBubble` / `WatchersStrip`：助理对话流与跨会话盯盘条
- `PredictionBar`：思维镜像下一步预判条
- `RadarBoard`：提示板 / 巡检面板
- `SessionMemoryPanel`：会话备忘与草稿箱面板

---

## 4. `props` 常用状态与动作速查

所有传递给 `DesktopShell` / `MobileShell` / `Overlay` 的核心字段（均为 `App.jsx` 的 `sharedProps`）：

### 实时状态
- `snapshot`：`{ items, counts, projects, acp_alive, codex_alive, opencode_alive, ... }`
- `connected` / `remoteMode` / `syncText` / `theme` / `undercover` / `brandConfig`
- `selectedWorkId`、`sessionDetail`（含 `messages`, `has_more`, `total_messages`, `memory`, `worker`）、`loadingOlderMessages`
- `chatOpen`、`chatMessages`、`chatStreaming`、`chatBusy`、`chatStatusDetail`、`assistantEngineCfg`
- `a2aUnreadCount`、`watchers`、`predictionsState`、`radar`、`usageData`、`drainState`、`soundEnabled`、`browserNotifPerm`

### 常用动作回调（直接绑定按钮即可拉起对应功能或官方弹窗）
- **会话操作**：
  - `onSelectWork(workId)` / `onCloseWork()` / `onLoadOlderMessages(limit)`
  - `onSendPrompt(workId, text, images)` / `onWake(workId)` / `onCancel(workId)` / `onHibernate(workId)`
  - `onForkManaged(workId)` / `onRemoveManaged(workId)` / `onDeletePermanent(sessionId, engine)`
  - `onResolvePermission(workId, reqId, optionId)` / `onPatchMemory(workId, patch)`
  - `onQueuePrompt(workId, text, images)` / `onAddIdea(...)` / `onConvertManualToAgent(item)`
- **弹窗与全局功能入口**：
  - `onOpenNewModal("fresh" | "adopt")`：新建/接管会话弹窗
  - `onOpenManualModal()`：新建手动计划卡
  - `onOpenA2A()`：打开站内信（外联）弹窗
  - `onOpenSettings()`：打开设置弹窗（含 OTA 更新、模型、改密码）
  - `onOpenStyleMirror()`：打开思维镜像弹窗
  - `onOpenPersona()`：打开说话风格设置
  - `onOpenUsage()`：打开用量统计弹窗
  - `onOpenVoiceCall()`：打开语音通话层
  - `onPreviewMedia(path, comparePath, extraPaths)`：打开内置媒体/EXR/HTML/视频预览器
  - `onLocalLink(url, reveal)`：本地打开或外网预览
  - `onCopyText(text)`、`toast(msg, kind)`
- **助理与系统操作**：
  - `onOpenChatTab()` / `onSendChat(text, attachments)` / `onInterruptChat()` / `onClearChat()` / `onRunBriefing()`
  - `onToggleTheme()` / `onToggleUndercover()` / `onToggleSound()` / `onRequestBrowserNotif()` / `onReloadUi()` / `onLogout()`
  - `onArmDrain()` / `onCancelDrain()`

---

## 5. 实用范例

### 范例 A：保留官方界面，额外叠加一个自定义快捷菜单（`Overlay`）

将以下内容保存为 `data/custom_ui/entry.js`，刷新页面即生效：

```js
export function Overlay({ sdk, snapshot, a2aUnreadCount, onOpenA2A, onOpenNewModal, onOpenSettings, onToggleTheme }) {
  const { html, useState } = sdk;
  const [open, setOpen] = useState(false);
  const running = snapshot?.counts?.running || 0;

  return html`
    <div style=${{ position: "fixed", right: 16, bottom: 16, zIndex: 1200, display: "flex", flexDirection: "column", alignItems: "flex-end", gap: 8 }}>
      ${open && html`
        <div style=${{ background: "var(--bg-elev)", border: "1px solid var(--border-strong)", borderRadius: 12, padding: 8, display: "flex", flexDirection: "column", gap: 6, boxShadow: "var(--shadow)" }}>
          <button className="btn btn-xs btn-primary" onClick=${() => { setOpen(false); onOpenNewModal("fresh"); }}>➕ 新建会话</button>
          <button className="btn btn-xs btn-ghost" onClick=${() => { setOpen(false); onOpenA2A(); }}>✉️ 站内信 (${a2aUnreadCount})</button>
          <button className="btn btn-xs btn-ghost" onClick=${() => { setOpen(false); onOpenSettings(); }}>⚙️ 系统设置</button>
          <button className="btn btn-xs btn-ghost" onClick=${onToggleTheme}>🌗 切换深浅色</button>
        </div>
      `}
      <button className="btn btn-sm btn-primary" onClick=${() => setOpen((v) => !v)}>
        ⚡ 快捷菜单${running > 0 ? ` (${running})` : ""}
      </button>
    </div>
  `;
}
```

### 范例 B：彻底重写桌面端菜单嵌套逻辑（`DesktopShell` + 复用 `MessageList`）

```js
export function DesktopShell(props) {
  const { sdk, snapshot, selectedWorkId, sessionDetail, loadingOlderMessages } = props;
  const { html, useState, useMemo, MessageList } = sdk;
  const [group, setGroup] = useState("active"); // 一级导航：active | mail | tools
  const [draft, setDraft] = useState("");

  const items = snapshot?.items || [];
  const activeItems = useMemo(() => items.filter((i) => i.state !== "hibernated"), [items]);
  const selected = useMemo(() => items.find((i) => i.work_id === selectedWorkId) || null, [items, selectedWorkId]);

  const send = () => {
    if (!selected || !draft.trim()) return;
    props.onSendPrompt(selected.work_id, draft.trim(), []);
    setDraft("");
  };

  return html`
    <div style=${{ display: "grid", gridTemplateColumns: "240px 1fr", height: "100dvh", background: "var(--bg)", color: "var(--text)" }}>
      <aside style=${{ borderRight: "1px solid var(--border)", padding: 12, display: "flex", flexDirection: "column", gap: 8, overflowY: "auto" }}>
        <div style=${{ display: "flex", gap: 6 }}>
          <button className=${`btn btn-xs ${group === "active" ? "btn-primary" : "btn-ghost"}`} onClick=${() => setGroup("active")}>会话</button>
          <button className="btn btn-xs btn-ghost" onClick=${props.onOpenA2A}>外联 ${props.a2aUnreadCount || ""}</button>
          <button className="btn btn-xs btn-ghost" onClick=${props.onOpenSettings}>设置</button>
        </div>
        <button className="btn btn-sm btn-primary" onClick=${() => props.onOpenNewModal("fresh")}>➕ 新对话</button>
        ${activeItems.map((it) => html`
          <button
            key=${it.work_id}
            className=${`btn btn-xs ${it.work_id === selectedWorkId ? "btn-accent" : "btn-ghost"}`}
            style=${{ justifyContent: "flex-start", textAlign: "left" }}
            onClick=${() => props.onSelectWork(it.work_id)}
          >
            ${it.title}
          </button>
        `)}
      </aside>
      <main style=${{ display: "flex", flexDirection: "column", minHeight: 0 }}>
        ${selected ? html`
          <div style=${{ padding: "10px 16px", borderBottom: "1px solid var(--border)", fontWeight: 600 }}>${selected.title}</div>
          <${MessageList}
            messages=${sessionDetail?.messages || []}
            hasMoreOlder=${Boolean(sessionDetail?.has_more)}
            totalMessages=${Number(sessionDetail?.total_messages || 0)}
            loadingOlder=${loadingOlderMessages}
            onLoadOlder=${props.onLoadOlderMessages}
            onCopyText=${props.onCopyText}
            onLocalLink=${props.onLocalLink}
            onPreviewMedia=${props.onPreviewMedia}
            scrollSignal=${selected.work_id}
          />
          <div style=${{ display: "flex", gap: 8, padding: 12, borderTop: "1px solid var(--border)" }}>
            <input style=${{ flex: 1 }} value=${draft} onInput=${(e) => setDraft(e.target.value)} onKeyDown=${(e) => e.key === "Enter" && send()} placeholder="输入消息回车发送…" />
            <button className="btn btn-sm btn-primary" onClick=${send}>发送</button>
          </div>
        ` : html`<div style=${{ margin: "auto", color: "var(--text-muted)" }}>选择左侧会话，或点「➕ 新对话」开始</div>`}
      </main>
    </div>
  `;
}
```

---

## 6. 进阶：整站前端接管（`data/custom_web/`）

如果你希望彻底抛开 React / `App.jsx`，用任意前端技术栈（Vue / Svelte / 纯 HTML）重写整个网站、只消费 Swarmunity 后端的 `/api/*` 与 `/api/events`：

1. 将入口放到 `data/custom_web/index.html`（其余静态资源放进 `data/custom_web/` 并通过 `./api/custom-web/<相对路径>` 引用，确保同时兼容 `/` 与 `/zl/`）。
2. 本地访问 `http://127.0.0.1:3721/?safe=1` 可随时跳过 `custom_web` 回退官方界面；删除或重命名 `data/custom_web/index.html` 即可彻底恢复官方默认前端。
