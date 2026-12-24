import React, { useEffect, useState } from "react";
import htm from "htm";
import {
  IDEA_STATUS_LABELS,
  STATE_LABELS,
  api,
  appUrl,
  fmtDuration,
  fmtRelative,
  getBrandAssets,
  notifyDesktop,
  playBellChime,
} from "./api";
import { AssistantChatTimeline, AssistantMessageBubble, WatchersStrip } from "./components/AssistantChatBody";
import { DesktopApp } from "./components/DesktopApp";
import { MessageList, SingleMessage } from "./components/MessageList";
import { MobileApp } from "./components/MobileApp";
import { PredictionBar } from "./components/PredictionBar";
import { RadarBoard } from "./components/RadarBoard";
import { mediaDiffUrl, mediaRawUrl, mediaRenderUrl } from "./components/ResultViewerModal";
import { SessionMemoryPanel } from "./components/SessionMemoryPanel";
import { formatUsagePillText, formatUsagePillTitle } from "./components/UsageModal";
import { getLang, setLang, toggleLang, tr, useI18n } from "./i18n";
import { renderMarkdown } from "./markdown";

export const html = htm.bind(React.createElement);

export const CUSTOM_UI_SDK = Object.freeze({
  version: 1,
  React,
  html,
  h: React.createElement,
  Fragment: React.Fragment,
  useState: React.useState,
  useEffect: React.useEffect,
  useLayoutEffect: React.useLayoutEffect,
  useMemo: React.useMemo,
  useRef: React.useRef,
  useCallback: React.useCallback,
  // Core helpers
  api,
  appUrl,
  fmtRelative,
  fmtDuration,
  getBrandAssets,
  playBellChime,
  notifyDesktop,
  renderMarkdown,
  STATE_LABELS,
  IDEA_STATUS_LABELS,
  useI18n,
  tr,
  getLang,
  setLang,
  toggleLang,
  mediaRenderUrl,
  mediaDiffUrl,
  mediaRawUrl,
  formatUsagePillText,
  formatUsagePillTitle,
  // Reusable built-in shells & heavy components
  DefaultDesktop: DesktopApp,
  DefaultMobile: MobileApp,
  MessageList,
  SingleMessage,
  AssistantChatTimeline,
  AssistantMessageBubble,
  WatchersStrip,
  PredictionBar,
  RadarBoard,
  SessionMemoryPanel,
});

export function isCustomUiSafeMode() {
  if (typeof window === "undefined") return false;
  try {
    return new URLSearchParams(window.location.search).get("safe") === "1";
  } catch (_) {
    return false;
  }
}

export function useCustomUi() {
  const safeMode = isCustomUiSafeMode();
  const [mod, setMod] = useState(null);
  const [loadError, setLoadError] = useState("");
  const [manifest, setManifest] = useState(null);

  useEffect(() => {
    if (safeMode) return;
    let alive = true;
    let cleanupFn = null;
    let styleEl = null;

    (async () => {
      try {
        const res = await fetch(appUrl("/api/custom-ui/manifest"), { cache: "no-store" });
        if (!res.ok) return;
        const mf = await res.json();
        if (!alive || !mf || !mf.enabled) return;
        setManifest(mf);

        if (mf.has_style && mf.style_url) {
          styleEl = document.createElement("link");
          styleEl.rel = "stylesheet";
          styleEl.dataset.swarmunityCustomUi = "1";
          styleEl.href = appUrl(mf.style_url);
          document.head.appendChild(styleEl);
        }

        if (mf.has_entry && mf.entry_url) {
          window.__SWARMUNITY_SDK__ = CUSTOM_UI_SDK;
          const loaded = await import(/* @vite-ignore */ appUrl(mf.entry_url));
          if (!alive) return;
          if (typeof loaded?.init === "function") {
            const ret = await loaded.init(CUSTOM_UI_SDK);
            if (typeof ret === "function") cleanupFn = ret;
          }
          if (!alive) {
            if (cleanupFn) cleanupFn();
            return;
          }
          setMod(loaded);
          setLoadError("");
        }
      } catch (err) {
        if (!alive) return;
        const msg = String(err?.stack || err?.message || err || "加载自定义 UI 失败");
        console.error("[Swarmunity Custom UI Load Error]", err);
        setLoadError(msg);
        setMod(null);
      }
    })();

    return () => {
      alive = false;
      try {
        if (cleanupFn) cleanupFn();
      } catch (_) {}
      try {
        if (styleEl && styleEl.parentNode) styleEl.parentNode.removeChild(styleEl);
      } catch (_) {}
    };
  }, [safeMode]);

  return { mod, loadError, safeMode, manifest };
}

export class CustomUiErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error, info) {
    try {
      console.error("[Swarmunity Custom UI Render Error]", error, info?.componentStack || "");
      this.props.onError?.(String(error?.message || error || "自定义 UI 渲染异常"));
    } catch (_) {}
  }

  componentDidUpdate(prevProps) {
    if (prevProps.resetKey !== this.props.resetKey && this.state.error) {
      this.setState({ error: null });
    }
  }

  render() {
    if (this.state.error) {
      return this.props.fallback ?? null;
    }
    return this.props.children;
  }
}

export function CustomUiErrorBanner({ error, onDismiss, onCopy }) {
  if (!error) return null;
  const firstLine = String(error).split("\n")[0].slice(0, 180);
  return (
    <div className="custom-ui-err-banner" role="alert">
      <div className="custom-ui-err-text">
        <strong>⚠️ 自定义 UI（data/custom_ui）运行异常，已自动回落官方默认界面：</strong>
        <span>{firstLine}</span>
      </div>
      <div className="custom-ui-err-acts">
        <button type="button" className="btn btn-xs btn-ghost" onClick={() => onCopy?.(String(error))}>
          复制报错
        </button>
        <button type="button" className="btn btn-xs btn-ghost" onClick={() => window.location.reload()}>
          刷新重试
        </button>
        <button type="button" className="btn btn-xs btn-icon" onClick={onDismiss} aria-label="关闭提示">
          ✕
        </button>
      </div>
    </div>
  );
}
