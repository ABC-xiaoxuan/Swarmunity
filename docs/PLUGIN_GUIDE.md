# Swarmunity 社区插件开发指南（`.swarmplugin.zip`）

> 本文档面向希望为 Swarmunity 开发趣味小工具、专属面板、仪表盘或轻量扩展的开发者与 AI 助手。插件与核心代码完全解耦，存放于被 `.gitignore` 和 OTA 永久保护的 `data/plugins/<plugin_id>/` 中，**无需修改主仓库、零 Node 构建依赖、支持一键导入/导出 `.swarmplugin.zip` 分享**。

---

## 1. 为什么用插件而不是直接改主内核？

- **内核保持克制纯净**：趣味视觉（如 Token 用量小票、个人仪表盘、定制按钮）按需安装，不想用的用户界面保持零干扰。
- **OTA 永不冲突**：主程序热更新不会覆盖 `data/plugins/`；单个插件异常会被独立 `ErrorBoundary` / 后端异常拦截隔离，绝不拖垮主界面或 `3721`/`3722`。
- **逃生通道**：任何时候在网址末尾加 **`?safe=1`** 即可临时跳过所有前端插件与自定义 UI，回到纯净官方界面。
- **热生效**：在 **「⚙ 设置 → 🧩 社区插件」** 中导入、启用、停用或卸载插件（含可选后端 API）均**即时生效**，无需重启 `3721` 或 `3722`。

---

## 2. 插件目录结构

一个最小插件只需 `plugin.json` + `frontend/entry.js`（共 2 个文件）：

```text
token-receipt/                 # 打包成 token-receipt-1.0.0.swarmplugin.zip
├── plugin.json                # 必填：插件清单
├── frontend/
│   ├── entry.js               # 可选：原生 ES Module（浏览器直接加载，无需 npm/vite）
│   └── style.css              # 可选：自动注入样式表
└── backend.py                 # 可选：仅加载在 3721 的轻量后端路由，绝不碰 3722
```

### `plugin.json` 字段说明

```json
{
  "id": "token-receipt",
  "name": "Token 用量小票",
  "version": "1.0.0",
  "author": "your-name",
  "description": "把近期 Token 用量渲染成一张可保存/分享的热敏小票",
  "frontend": {
    "entry": "frontend/entry.js",
    "style": "frontend/style.css"
  },
  "backend": {
    "entry": "backend.py"
  },
  "assistant": {
    "summary": "一句话概述本插件赋予常驻助理的能力",
    "prompt": "当用户提出相关需求时，运行 python -m zhongling.ctl plugin-call token-receipt GET /summary ..."
  }
}
```

- `id`：必填，全局唯一标识符，仅允许小写字母、数字、`-`、`_`（1~48 字符，以字母或数字开头）。
- `frontend` / `backend` / `assistant` 均为可选：
  - 纯前端插件无需写 `backend`；省略入口路径时也会自动探测 `frontend/entry.js`、`entry.js`、`frontend/style.css`、`style.css`、`backend.py`。
  - 若声明 `assistant.prompt`（最多 1600 字），插件启用后系统会**自动把该段能力说明增量同步给常驻助理**（无需重启、不清空记忆；停用或卸载后也会自动撤销），助理可直接通过通用命令 `python -m zhongling.ctl plugins` 与 `python -m zhongling.ctl plugin-call <plugin_id> <METHOD> <path> [--json '<JSON>']` 调用插件后端。

---

## 3. 前端插件接口（`frontend/entry.js`）

`entry.js` 为原生浏览器 ES Module，支持按需导出以下任意组合：

| 导出名 | 签名 | 用途 |
| :--- | :--- | :--- |
| `toolbarItems` | `Array \| (props) => Array` | 在桌面顶栏 / 手机顶栏注册快捷入口按钮（单按钮直接展示，多插件自动收纳为 `🧩 插件` 下拉菜单）。每项格式：`{ id, icon, label, title, badge?, onClick(props) }`。 |
| `DesktopShell` / `MobileShell` | `function DesktopShell(props)` | 可选：接管桌面端或手机端主界面壳层（独立 `PluginErrorBoundary` 兜底，异常自动回落官方界面；个人 `data/custom_ui/` 优先级高于插件壳层）。 |
| `Overlay` | `function Overlay(props)` | 挂载在主界面之上的弹窗、抽屉或悬浮小组件（如「用量小票」弹窗）。每个插件拥有独立 `ErrorBoundary`。 |
| `SettingsPanel` | `function SettingsPanel(props)` | 嵌入在「⚙ 设置 → 🧩 社区插件」该插件卡片下方的专属配置区。 |
| `init` | `function init(sdk)` | 可选初始化钩子（可返回清理函数），适合注册全局事件/快捷键。 |

### `props.sdk` 提供的能力

插件的 `sdk` 继承了 `CUSTOM_UI_SDK` 的全部官方能力（见 [CUSTOM_UI_GUIDE.md](CUSTOM_UI_GUIDE.md)），并额外提供：

- `sdk.html`：绑定 `React.createElement` 的 `htm` 模板函数，零构建写 JSX 风格组件；
- `sdk.useState` / `sdk.useEffect` / `sdk.useMemo` / `sdk.useRef` / `sdk.useCallback`；
- `sdk.api(path, opts)` & `sdk.appUrl(path)`：自动兼容本地 `/` 与公网中继 `/zl/` 子路径；
- `sdk.renderMarkdown(md)`、`sdk.mediaRenderUrl(...)`、`sdk.fmtRelative(...)`；
- **`sdk.pluginId`**：当前插件 ID；
- **`sdk.pluginApi(path, opts)`**：直接请求本插件的后端接口 `/api/plugin-api/<plugin_id><path>`（自动兼容 `/zl/` 子路径）；
- **`sdk.pluginAssetUrl(relPath)`**：获取插件目录内静态资源（图片、字体等）的 URL。

`props` 同时包含当前实时状态（`snapshot`、`selectedWorkId`、`chatOpen`、`chatEpoch`、`usageData`、`theme`、`remoteMode`、`toast`、`onCopyText`、`onPreviewMedia` 等）。

### 通用聊天 DOM 标注与输入框事件钩子

官方主界面为社区聊天插件预留了无侵入的通用扩展点（无需改动主仓）：

- **语义属性**：消息列表容器带有 `data-chat-scope="assistant"` 或 `data-chat-scope="work:<work_id>"`，消息正文带有 `data-chat-body="user"` 或 `data-chat-body="assistant"`。
- **插入草稿到光标处**：派发 `window.dispatchEvent(new CustomEvent("zl:insert-draft", { cancelable: true, detail: { scope, text, quote: true } }))`（`quote: true` 时自动按 Markdown 引用块插入并保留原草稿与附件）。
- **拦截自定义斜杠命令**：监听 `window.addEventListener("zl:composer-submit", (ev) => { ... })`，`ev.detail` 为 `{ scope, text, clear }`；调用 `ev.preventDefault()` 即可拦截并由插件自行处理（例如 `/side ...`），不影响预测建议与提问卡提交。

---

## 4. 可选后端接口（`backend.py`，仅运行于 `3721`）

如果插件需要在本机读取数据或做聚合计算，可提供 `backend.py` 并导出 `register(router, ctx)`：

```python
from fastapi import APIRouter


def register(router: APIRouter, ctx: dict) -> None:
    """挂载到 /api/plugin-api/<plugin_id>/*（仅在 3721 进程内隔离运行）"""

    @router.get("/summary")
    async def get_summary():
        return {
            "plugin_id": ctx["plugin_id"],
            "note": "hello from 3721 plugin backend",
        }
```

- `ctx` 字段：
  - `plugin_id: str`
  - `plugin_dir: Path`（插件所在只读目录）
  - `plugin_data_dir: Path`（插件专属持久化数据目录 `data/plugin_data/<plugin_id>/`，卸载插件时保留用户数据）
  - `data_dir: Path`（Swarmunity `data/` 根目录）
  - `daemon_url: Callable[[], str]`（获取本地 `3722` Daemon 地址）
- 安全约束：
  - `backend.py` 源码绝不通过 `/api/plugins/files/*` 静态暴露；
  - 后端插件严禁 kill/重启 `3722`，也不要将密钥写入插件包。

---

## 5. 完整最小范例：Token 用量小票插件

### `plugin.json`
```json
{
  "id": "token-receipt",
  "name": "Token 用量小票",
  "version": "1.0.0",
  "author": "community",
  "description": "把当前用量渲染成一张极简热敏小票弹窗",
  "frontend": {
    "entry": "frontend/entry.js",
    "style": "frontend/style.css"
  }
}
```

### `frontend/entry.js`
```js
let openReceipt = null;

export const toolbarItems = [
  {
    id: "open-receipt",
    icon: "🧾",
    label: "小票",
    title: "打开 Token 用量小票",
    onClick: () => openReceipt?.(),
  },
];

export function Overlay({ sdk, usageData }) {
  const { html, useState, useEffect } = sdk;
  const [open, setOpen] = useState(false);

  useEffect(() => {
    openReceipt = () => setOpen(true);
    return () => {
      openReceipt = null;
    };
  }, []);

  if (!open) return null;
  const summary = usageData?.summary || {};
  return html`
    <div className="modal-backdrop" onClick=${() => setOpen(false)}>
      <div className="modal" style=${{ maxWidth: 360 }} onClick=${(e) => e.stopPropagation()}>
        <div className="modal-head">
          <h3>🧾 Token 用量小票</h3>
          <button type="button" className="btn btn-sm btn-icon" onClick=${() => setOpen(false)}>✕</button>
        </div>
        <div className="modal-body" style=${{ fontFamily: "monospace", fontSize: 13 }}>
          <div>--------------------------------</div>
          <div>SWARMUNITY RECEIPT</div>
          <div>状态：${summary.label || "正常"}</div>
          <div>--------------------------------</div>
        </div>
      </div>
    </div>
  `;
}
```

### 打包与安装
1. 将插件目录打成标准 zip（根目录直接放 `plugin.json`，或包一层同名文件夹均可），命名为 `token-receipt-1.0.0.swarmplugin.zip`；
2. 打开 Swarmunity **「⚙ 设置 → 🧩 社区插件 → 📦 导入插件」** 选择压缩包即可即时生效；
3. 本地调试时可直接把文件夹放在 `data/plugins/<plugin_id>/`，改完代码点设置里的 **「↻ 扫描」** 或刷新浏览器即可热重载。
