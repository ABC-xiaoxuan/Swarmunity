import React from "react";
import { Icon } from "./Icons";
import { tr } from "../i18n";

export class AppErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false, error: null };
  }

  static getDerivedStateFromError(error) {
    return { hasError: true, error };
  }

  componentDidCatch(error, info) {
    try {
      console.error("[Swarmunity UI Error]", error, info?.componentStack || "");
    } catch (_) {}
    const msg = String(error?.message || error || "");
    if (
      /Failed to fetch dynamically imported module|Importing a module script failed|error loading dynamically imported module|ChunkLoadError|Loading chunk/i.test(
        msg
      )
    ) {
      try {
        const key = "zl_chunk_reload_at";
        const last = Number(sessionStorage.getItem(key) || 0);
        const now = Date.now();
        if (now - last > 15000) {
          sessionStorage.setItem(key, String(now));
          window.location.reload();
        }
      } catch (_) {}
    }
  }

  render() {
    if (!this.state.hasError) {
      return this.props.children;
    }
    const msg = String(this.state.error?.message || this.state.error || tr("未知界面异常", "Unknown UI error"));
    return (
      <div
        style={{
          minHeight: "100dvh",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          padding: 24,
          background: "var(--bg, #0b0e13)",
          color: "var(--text, #eef1f6)",
        }}
      >
        <div
          style={{
            maxWidth: 480,
            width: "100%",
            padding: 24,
            borderRadius: 14,
            border: "1px solid var(--border-strong, rgba(255,255,255,0.16))",
            background: "var(--bg-elev, #121721)",
            boxShadow: "var(--shadow, 0 12px 32px rgba(0,0,0,0.4))",
          }}
        >
          <h3 style={{ margin: "0 0 10px" }}><Icon name="alert" size={14} /> {tr("界面渲染出现异常", " UI Rendering Error")}</h3>
          <p style={{ margin: "0 0 12px", fontSize: 13, color: "var(--text-soft, #b2bccb)", lineHeight: 1.6 }}>
            {tr(
              "底层后台任务未受影响，点击下方按钮即可恢复界面：",
              "Background tasks are unaffected. Click a button below to recover the interface:"
            )}
          </p>
          <pre
            style={{
              margin: "0 0 16px",
              padding: "10px 12px",
              borderRadius: 8,
              background: "var(--bg-subtle, #0f131b)",
              fontSize: 12,
              whiteSpace: "pre-wrap",
              wordBreak: "break-word",
              color: "var(--coral, #f87171)",
            }}
          >
            {msg}
          </pre>
          <div style={{ display: "flex", gap: 10, justifyContent: "flex-end" }}>
            <button
              type="button"
              className="btn btn-ghost"
              onClick={() => this.setState({ hasError: false, error: null })}
            >
              {tr("尝试继续", "Try to Continue")}
            </button>
            <button type="button" className="btn btn-primary" onClick={() => window.location.reload()}>
              <Icon name="refresh" size={14} /> {tr("刷新页面", " Reload Page")}
            </button>
          </div>
        </div>
      </div>
    );
  }
}
