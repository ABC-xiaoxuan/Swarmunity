import React, { useEffect, useMemo, useRef, useState } from "react";
import { appUrl, fmtRelative } from "../api";
import { renderMarkdown } from "../markdown";
import { mediaRenderUrl } from "./ResultViewerModal";

const RESULT_EXT_RE = /\.(exr|hdr|pfm|png|jpe?g|webp|gif|bmp|tiff?|html?|mp4|webm|svg)$/i;
const HDR_EXT_RE = /\.(exr|hdr|pfm)$/i;
const IMG_EXT_RE = /\.(exr|hdr|pfm|png|jpe?g|webp|gif|bmp|tiff?)$/i;

function normalizeExtractedPath(raw) {
  let s = String(raw || "").trim().replace(/^["'`<(]+/, "").replace(/["'`>),.;:!?]+$/, "");
  if (!s) return "";
  if (/^file:/i.test(s)) {
    try {
      const u = new URL(s);
      let p = decodeURIComponent(u.pathname || "");
      if (/^\/[a-zA-Z]:/.test(p)) p = p.slice(1);
      s = p;
    } catch (_) {
      s = s.replace(/^file:\/+/i, "");
    }
  }
  s = s.replace(/#L?\d+(?:-L?\d+)?$/i, "");
  return s.trim();
}

function extractResultPaths(rawText) {
  const src = String(rawText || "");
  if (!src) return [];
  // Strip fenced code blocks to avoid catching code template paths like `dummy.exr`
  const cleaned = src.replace(/```[\s\S]*?```/g, " ");
  const seen = new Set();
  const out = [];

  const push = (candidate) => {
    if (out.length >= 8) return;
    const p = normalizeExtractedPath(candidate);
    if (!p || p.length > 360) return;
    const isWinAbs = /^[a-zA-Z]:[\\/]/.test(p);
    const isPosixAbs = /^\/(?:Users|home|Volumes|opt|srv|workspace|workspaces|projects|tmp|var|mnt|data)\//i.test(p);
    if (!isWinAbs && !isPosixAbs) return;
    if (!RESULT_EXT_RE.test(p)) return;
    const key = p.replaceAll("\\", "/").toLowerCase();
    if (seen.has(key)) return;
    seen.add(key);
    const name = p.split(/[\\/]/).pop() || p;
    const kind = HDR_EXT_RE.test(p)
      ? "hdr"
      : IMG_EXT_RE.test(p)
      ? "image"
      : /\.html?$/i.test(p)
      ? "html"
      : /\.(mp4|webm)$/i.test(p)
      ? "video"
      : "svg";
    out.push({ path: p, name, kind });
  };

  // 1) Codex file citations
  let rest = cleaned.replace(/:codex-file-citation\{[^}\n]*path=["']([^"'\n]+)["'][^}\n]*\}/gi, (_, p) => {
    push(p);
    return " ";
  });
  // 2) file:// URLs (strip matched spans so raw drive/POSIX regexes don't re-match `e:///...` or `/Users/...`)
  rest = rest.replace(/file:\/\/\/[^\s<>"'`)\]]+/gi, (m) => {
    push(m);
    return " ";
  });
  // 3) Raw Windows drive paths ending in viewable media/report extension
  rest = rest.replace(/(?<![a-zA-Z])[a-zA-Z]:[\\/][^\s<>"'`)\]*|?,;]+\.(?:exr|hdr|pfm|png|jpe?g|webp|gif|bmp|tiff?|html?|mp4|webm|svg)/gi, (m) => {
    push(m);
    return " ";
  });
  // 4) Raw macOS/Linux POSIX absolute paths ending in viewable media/report extension
  for (const m of rest.matchAll(/(?:^|[\s"'`(\[=,:;])(\/(?:Users|home|Volumes|opt|srv|workspace|workspaces|projects|tmp|var|mnt|data)\/[^\s<>"'`)\]*|?,;]+\.(?:exr|hdr|pfm|png|jpe?g|webp|gif|bmp|tiff?|html?|mp4|webm|svg))/gi)) {
    push(m[1]);
  }
  return out;
}

function ResultStrip({ items, onPreviewMedia }) {
  const [hidden, setHidden] = useState({});
  const visible = items.filter((it) => !hidden[it.path]);
  if (visible.length === 0 || !onPreviewMedia) return null;

  const imgItems = visible.filter((it) => it.kind === "hdr" || it.kind === "image");
  const extraImgPaths = imgItems.map((it) => it.path);

  return (
    <div className="msg-results-strip">
      {visible.map((it) => {
        const isImg = it.kind === "hdr" || it.kind === "image";
        return (
          <button
            key={it.path}
            type="button"
            className="msg-res-card"
            onClick={() => onPreviewMedia(it.path, "", extraImgPaths)}
            title={`点击预览：${it.path}`}
          >
            {isImg ? (
              <div className="msg-res-thumb">
                <img
                  src={mediaRenderUrl(it.path, { maxDim: 360, tm: it.kind === "hdr" ? "aces" : "none" })}
                  alt={it.name}
                  loading="lazy"
                  onError={() => setHidden((prev) => ({ ...prev, [it.path]: true }))}
                />
                <span className={`rv-badge sm ${it.kind}`}>{it.kind === "hdr" ? "EXR" : "IMG"}</span>
              </div>
            ) : (
              <div className="msg-res-thumb is-file">
                <span className="msg-res-ico">{it.kind === "html" ? "🌐" : it.kind === "video" ? "🎬" : "🖼"}</span>
                <span className={`rv-badge sm ${it.kind}`}>{it.kind.toUpperCase()}</span>
              </div>
            )}
            <span className="msg-res-name">{it.name}</span>
          </button>
        );
      })}
      {imgItems.length >= 2 && (
        <button
          type="button"
          className="msg-res-compare-btn"
          onClick={() => onPreviewMedia(imgItems[0].path, imgItems[1].path, extraImgPaths)}
          title="打开 A/B 卷帘与误差对比"
        >
          <span>⇄</span>
          <span>A/B 对比</span>
        </button>
      )}
    </div>
  );
}

function shortToolLabel(raw, maxLen = 68) {
  const s = String(raw || "").replace(/\s+/g, " ").trim();
  if (s.length <= maxLen) return s;
  return s.slice(0, maxLen - 1) + "…";
}

function ToolRow({ tool }) {
  const [expanded, setExpanded] = useState(false);
  const full = String(tool.title || "").trim();
  const isLong = full.length > 90 || full.includes("\n");
  const ico = tool.status === "completed" ? "✓" : tool.status === "failed" ? "✗" : "⚡";
  const stCls = tool.status === "in_progress" ? "running" : tool.status === "failed" ? "failed" : "";

  return (
    <div
      className={`tool-row ${stCls} ${isLong ? "expandable" : ""} ${expanded ? "is-open" : ""}`}
      onClick={() => isLong && setExpanded((v) => !v)}
      title={isLong ? (expanded ? "点击收起完整命令" : "点击展开完整命令") : full}
    >
      <span className="tool-row-ico">{ico}</span>
      <span className="tool-row-text">{expanded ? full : shortToolLabel(full, 96)}</span>
    </div>
  );
}

function ProgressLogItem({ text, idx }) {
  const html = useMemo(() => renderMarkdown(text), [text]);
  return (
    <div className="msg-progress-item">
      <div className="msg-progress-step">步骤 #{idx + 1}</div>
      <div className="md-body msg-progress-md" dangerouslySetInnerHTML={{ __html: html }} />
    </div>
  );
}

export function SingleMessage({ msg, onCopyText, onPreviewMedia }) {
  const rawProgress = Array.isArray(msg.progress_logs) ? msg.progress_logs.filter((s) => String(s || "").trim()) : [];
  let effectiveText = String(msg.text || "");
  let effectiveProgress = rawProgress;
  // If turn finished with no separate tail text, promote the last progress entry to main text
  if (!msg.streaming && !effectiveText.trim() && rawProgress.length > 0) {
    effectiveText = rawProgress[rawProgress.length - 1];
    effectiveProgress = rawProgress.slice(0, -1);
  }

  const html = useMemo(
    () => (msg.role === "assistant" && effectiveText ? renderMarkdown(effectiveText) : ""),
    [msg.role, effectiveText]
  );
  const resultItems = useMemo(() => {
    if (msg.role !== "assistant" || msg.streaming) return [];
    const fromFinal = effectiveText ? extractResultPaths(effectiveText) : [];
    if (fromFinal.length > 0) return fromFinal;
    if (effectiveProgress.length > 0) return extractResultPaths(effectiveProgress.join("\n"));
    return [];
  }, [msg.role, effectiveText, effectiveProgress, msg.streaming]);

  if (msg.role === "user") {
    const imgs = msg.images || [];
    return (
      <div className="msg-row user">
        <div className="msg-role-head">
          <span>你 · {fmtRelative(msg.created_at)}</span>
        </div>
        <div className="msg-bubble-user">
          {imgs.length > 0 && (
            <div className="msg-images-grid">
              {imgs.map((img, idx) => {
                const src = appUrl(img.url || img.dataUrl || "");
                return (
                  <a key={idx} href={src || "#"} target="_blank" rel="noopener noreferrer" className="msg-image-link" title={img.name || "查看大图"}>
                    <img src={src} alt={img.name || "图片"} />
                  </a>
                );
              })}
            </div>
          )}
          {msg.text ? <div className="msg-user-text">{msg.text}</div> : null}
        </div>
      </div>
    );
  }

  if (msg.role === "error") {
    return (
      <div className="msg-row error">
        <div className="msg-role-head">
          <span>⚠️ 错误 · {fmtRelative(msg.created_at)}</span>
        </div>
        <div className="msg-bubble-error">{msg.text}</div>
      </div>
    );
  }

  const tools = msg.tools || [];
  const runningTool = [...tools].reverse().find((t) => t.status === "in_progress");
  const failedCount = tools.filter((t) => t.status === "failed").length;
  const doneCount = tools.filter((t) => t.status === "completed").length;
  const latestProgressPreview = effectiveProgress.length > 0 ? shortToolLabel(effectiveProgress[effectiveProgress.length - 1], 56) : "";

  return (
    <div className="msg-row assistant">
      <div className="msg-role-head">
        <span>Agent · {msg.streaming ? "实时输出中…" : fmtRelative(msg.created_at)}</span>
        {effectiveText ? (
          <button
            type="button"
            className="btn btn-xs btn-ghost"
            onClick={() => onCopyText?.(effectiveText)}
            title={effectiveProgress.length > 0 ? "复制最终报告正文" : "复制"}
          >
            {effectiveProgress.length > 0 ? "复制报告" : "复制"}
          </button>
        ) : null}
      </div>
      <div className={`msg-bubble-assistant ${msg.streaming ? "streaming" : ""}`}>
        {msg.thinking ? (
          <details className="msg-thinking">
            <summary>💭 思考过程</summary>
            <div className="msg-thinking-body">{msg.thinking}</div>
          </details>
        ) : null}
        {tools.length > 0 ? (
          <details className={`msg-tools-box ${runningTool ? "is-running" : ""}`}>
            <summary className="msg-tools-summary">
              {runningTool ? (
                <>
                  <span>⚡ 执行中（{doneCount}/{tools.length}）：</span>
                  <span className="msg-tools-preview">{shortToolLabel(runningTool.title, 64)}</span>
                </>
              ) : (
                <>
                  <span>
                    🛠 已执行 {tools.length} 步工具调用{failedCount ? `（${failedCount} 步失败）` : ""}
                  </span>
                </>
              )}
            </summary>
            <div className="msg-tools-list">
              {tools.map((t, idx) => (
                <ToolRow key={t.id || idx} tool={t} />
              ))}
            </div>
          </details>
        ) : null}
        {effectiveProgress.length > 0 ? (
          <details className="msg-progress-box">
            <summary className="msg-progress-summary">
              <span className="msg-progress-badge">📋 过程输出（{effectiveProgress.length} 段）</span>
              <span className="msg-progress-preview">{latestProgressPreview}</span>
            </summary>
            <div className="msg-progress-list">
              {effectiveProgress.map((seg, idx) => (
                <ProgressLogItem key={idx} text={seg} idx={idx} />
              ))}
            </div>
          </details>
        ) : null}
        {effectiveProgress.length > 0 && effectiveText && !msg.streaming ? (
          <div className="msg-final-divider">
            <span>📌 最终汇报</span>
          </div>
        ) : null}
        {effectiveText ? (
          <div className="md-body" dangerouslySetInnerHTML={{ __html: html }} />
        ) : msg.streaming ? (
          <div className="streaming-dots">
            {effectiveProgress.length > 0
              ? `⚡ 最新进展：${shortToolLabel(effectiveProgress[effectiveProgress.length - 1], 110)}`
              : "⚡ 正在思考并生成回复…"}
          </div>
        ) : null}
        {resultItems.length > 0 && <ResultStrip items={resultItems} onPreviewMedia={onPreviewMedia} />}
      </div>
    </div>
  );
}

export function MessageList({
  messages,
  hasMoreOlder = false,
  totalMessages = 0,
  loadingOlder = false,
  onLoadOlder,
  emptyText,
  onCopyText,
  onLocalLink,
  onPreviewMedia,
  scrollSignal,
  onNearBottomChange,
  scrollBottomTick = 0,
  bottomPadPx = null,
  extraClass = "",
}) {
  const scrollerRef = useRef(null);
  const stickToBottomRef = useRef(true);
  const nearBottomReportedRef = useRef(true);
  const didInitialScrollRef = useRef(false);
  const lastSignalRef = useRef(null);
  const lastMsgKeyRef = useRef("");
  const [showOlder, setShowOlder] = useState(false);

  // Split into older turns + latest turn (so chat stays crisp & never endlessly long)
  const { olderMsgs, latestMsgs } = useMemo(() => {
    const list = messages || [];
    let lastUserIdx = -1;
    for (let i = list.length - 1; i >= 0; i--) {
      if (list[i].role === "user") {
        lastUserIdx = i;
        break;
      }
    }
    if (lastUserIdx > 0) {
      return { olderMsgs: list.slice(0, lastUserIdx), latestMsgs: list.slice(lastUserIdx) };
    }
    return { olderMsgs: [], latestMsgs: list };
  }, [messages]);

  // Reset scroll tracking ONLY when switching to a different session
  useEffect(() => {
    if (lastSignalRef.current !== scrollSignal) {
      lastSignalRef.current = scrollSignal;
      didInitialScrollRef.current = false;
      stickToBottomRef.current = true;
      nearBottomReportedRef.current = true;
      onNearBottomChange?.(true);
      lastMsgKeyRef.current = "";
      setShowOlder(false);
    }
  }, [scrollSignal, onNearBottomChange]);

  // Imperative jump-to-bottom trigger (e.g. mobile floating "↓ 回复" pill)
  useEffect(() => {
    if (!scrollBottomTick) return;
    const el = scrollerRef.current;
    if (!el) return;
    stickToBottomRef.current = true;
    nearBottomReportedRef.current = true;
    onNearBottomChange?.(true);
    el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
  }, [scrollBottomTick, onNearBottomChange]);

  const handleScroll = () => {
    const el = scrollerRef.current;
    if (!el) return;
    const distFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    const isScrollable = el.scrollHeight > el.clientHeight + 80;
    stickToBottomRef.current = distFromBottom < 64;

    if (onNearBottomChange) {
      let nextNear = nearBottomReportedRef.current;
      if (!isScrollable || distFromBottom < 48) {
        nextNear = true;
      } else if (distFromBottom > 110) {
        nextNear = false;
      }
      if (nextNear !== nearBottomReportedRef.current) {
        nearBottomReportedRef.current = nextNear;
        onNearBottomChange(nextNear);
      }
    }
  };

  useEffect(() => {
    const el = scrollerRef.current;
    const list = messages || [];
    if (!el || list.length === 0) return;

    const last = list[list.length - 1];
    const msgKey = `${list.length}:${last?.id || ""}:${(last?.text || "").length}:${last?.streaming ? 1 : 0}`;
    const isInitialLoad = !didInitialScrollRef.current;
    const contentChanged = msgKey !== lastMsgKeyRef.current;
    lastMsgKeyRef.current = msgKey;

    if (isInitialLoad) {
      didInitialScrollRef.current = true;
      requestAnimationFrame(() => {
        if (scrollerRef.current) {
          scrollerRef.current.scrollTop = scrollerRef.current.scrollHeight;
          stickToBottomRef.current = true;
          nearBottomReportedRef.current = true;
          onNearBottomChange?.(true);
        }
      });
      return;
    }

    // Only follow new output if the user is ALREADY at the bottom; never fight upward scrolling!
    if (contentChanged && stickToBottomRef.current) {
      requestAnimationFrame(() => {
        if (scrollerRef.current && stickToBottomRef.current) {
          scrollerRef.current.scrollTop = scrollerRef.current.scrollHeight;
        }
      });
    }
  }, [messages, scrollSignal, onNearBottomChange]);

  // Keep pinned at bottom when dynamic mobile composer height changes (e.g. expanding/collapsing prediction bar)
  useEffect(() => {
    if (bottomPadPx == null) return;
    if (stickToBottomRef.current && scrollerRef.current) {
      requestAnimationFrame(() => {
        if (scrollerRef.current && stickToBottomRef.current) {
          scrollerRef.current.scrollTop = scrollerRef.current.scrollHeight;
        }
      });
    }
  }, [bottomPadPx]);

  const handleClick = (e) => {
    const copyBtn = e.target.closest("[data-copy-code]");
    if (copyBtn) {
      const pre = copyBtn.closest(".md-code-wrap")?.querySelector("pre code");
      if (pre) {
        onCopyText?.(pre.textContent || "");
        copyBtn.textContent = "已复制";
        setTimeout(() => {
          if (copyBtn.isConnected) copyBtn.textContent = "复制";
        }, 1200);
      }
      return;
    }
    const localLink = e.target.closest("a.md-local-link, a[href^='file:']");
    if (localLink) {
      e.preventDefault();
      e.stopPropagation();
      const url = localLink.dataset.localUrl || localLink.getAttribute("href") || "";
      if (url) onLocalLink?.(url, Boolean(e.shiftKey || e.altKey));
    }
  };

  return (
    <div
      className={`session-chat-scroll ${extraClass}`.trim()}
      style={bottomPadPx != null ? { paddingBottom: `${bottomPadPx}px` } : undefined}
      ref={scrollerRef}
      onScroll={handleScroll}
      onClick={handleClick}
    >
      {!messages || messages.length === 0 ? (
        <div className="empty-state">{emptyText || "新会话已就绪，直接在下方输入消息开始对话。"}</div>
      ) : (
        <div className="session-messages">
          {(olderMsgs.length > 0 || hasMoreOlder) && (
            <details
              className="older-turns-box"
              open={showOlder}
              onToggle={(e) => {
                const nextOpen = e.currentTarget.open;
                setShowOlder(nextOpen);
                if (nextOpen && hasMoreOlder && !loadingOlder) {
                  onLoadOlder?.();
                }
              }}
            >
              <summary className="older-turns-summary">
                {hasMoreOlder
                  ? `📜 展开按需加载更早的 ${Math.max(olderMsgs.length, Math.max(0, totalMessages - latestMsgs.length))} 条历史（当前仅载入最近 ${messages.length} 条）`
                  : `📜 展开查看更早的 ${Math.max(olderMsgs.length, Math.max(0, totalMessages - latestMsgs.length))} 条历史对话`}
                {loadingOlder ? " · 加载中…" : ""}
              </summary>
              <div className="older-turns-list">
                {loadingOlder && (
                  <div className="muted-sm" style={{ padding: "8px 4px", textAlign: "center" }}>
                    正在加载更早历史…
                  </div>
                )}
                {olderMsgs.map((m, idx) => (
                  <SingleMessage key={m.id || `old-${idx}`} msg={m} onCopyText={onCopyText} onPreviewMedia={onPreviewMedia} />
                ))}
              </div>
            </details>
          )}
          {latestMsgs.map((m, idx) => (
            <SingleMessage key={m.id || `cur-${idx}`} msg={m} onCopyText={onCopyText} onPreviewMedia={onPreviewMedia} />
          ))}
        </div>
      )}
    </div>
  );
}
