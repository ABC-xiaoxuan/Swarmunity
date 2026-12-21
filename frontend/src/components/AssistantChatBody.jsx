import React, { useState } from "react";
import { appUrl, getBrandAssets } from "../api";
import { renderInlineMd, renderMarkdown } from "../markdown";

function fmtSize(bytes) {
  const n = Number(bytes || 0);
  if (!n) return "";
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function summarizeTools(tools) {
  if (!tools || tools.length === 0) return "";
  const hasAudio = tools.some((t) => {
    const s = String(t.title || "").toLowerCase();
    return /\.(mp3|wav|m4a|flac|ogg|aac|opus)\b/.test(s) || s.includes("aud-");
  });
  const hasCtl = tools.some((t) => String(t.title || "").toLowerCase().includes("zhongling.ctl"));
  if (hasAudio && hasCtl) return `🎧 已听音频并查询了实时状态（${tools.length} 步）`;
  if (hasAudio) return "🎧 已聆听音频";
  if (hasCtl) return `⚡ 已查询/操作实时状态（${tools.length} 步）`;
  return `🛠 已执行 ${tools.length} 步工具`;
}

export function AssistantAttachmentsPreview({ attachments, onRemove }) {
  if (!attachments || attachments.length === 0) return null;
  return (
    <div className="chat-att-pending">
      {attachments.map((att) => (
        <div key={att.id || att.url} className={`chat-att-chip ${att.kind === "audio" ? "is-audio" : "is-img"}`}>
          {att.kind === "image" ? (
            <img src={appUrl(att.url)} alt={att.name} className="chat-att-thumb" />
          ) : (
            <span className="chat-att-ico">🎵</span>
          )}
          <span className="chat-att-name" title={att.name}>
            {att.name}
            {att.size ? ` (${fmtSize(att.size)})` : ""}
          </span>
          {onRemove && (
            <button type="button" className="chat-att-rm" onClick={() => onRemove(att.id || att.url)} aria-label="移除">
              ×
            </button>
          )}
        </div>
      ))}
    </div>
  );
}

function parseLegacyA2AHandoff(content) {
  const s = String(content || "");
  if (s.startsWith("【主人指示：代发站内信")) {
    const peerM = s.match(/^- 目标节点：(.+)$/m);
    const instM = s.match(/^- 主人指示：(.+)$/m);
    const actM = s.match(/^- 动作类型：(.+)$/m);
    const peerRaw = (peerM?.[1] || "").trim();
    const peerShort = peerRaw.split("@")[0] || peerRaw || "外部节点";
    return {
      kind: "a2a_instruct",
      action: (actM?.[1] || "").includes("回复") ? "reply" : "compose",
      peer_short: peerShort,
      peer: peerRaw,
      instruction: (instM?.[1] || "").trim(),
      preview: "",
    };
  }
  if (!s.startsWith("【转交处理外联邮件")) return null;
  const peerM = s.match(/^- 来信(?:节点|人)：(.+)$/m);
  const instM = s.match(/^- 我的交代事项：(.+)$/m);
  const bodyM = s.match(/【最新来信[^\n]*】\n([\s\S]*?)(?:\n【最新来信|\n<\/EXTERNAL_PEER_MAIL>)/);
  const peerRaw = (peerM?.[1] || "").trim();
  const peerShort = peerRaw.split("@")[0] || peerRaw || "外部节点";
  const inst = (instM?.[1] || "").trim();
  const isDefaultInst = inst.startsWith("请结合本机实际情况帮我处理这封外联来信");
  const preview = (bodyM?.[1] || "").replace(/\s+/g, " ").trim().slice(0, 110);
  return {
    kind: "a2a_mail",
    peer_short: peerShort,
    peer: peerRaw,
    instruction: isDefaultInst ? "" : inst,
    preview,
  };
}

export function AssistantMessageBubble({ msg }) {
  const atts = msg.attachments || [];
  const tools = msg.tools || [];
  const toolSummary = summarizeTools(tools);
  const handoff =
    msg.role === "user"
      ? msg.handoff && (msg.handoff.kind === "a2a_mail" || msg.handoff.kind === "a2a_instruct")
        ? msg.handoff
        : parseLegacyA2AHandoff(msg.content)
      : null;
  const handoffTitle =
    handoff?.kind === "a2a_instruct"
      ? handoff.action === "reply"
        ? "✉️ 指示回复"
        : "✉️ 指示发信"
      : "✉️ 转交站内信";

  return (
    <div className={`chat-bubble ${msg.role} ${msg.error ? "is-error" : ""} ${msg.streaming ? "is-streaming" : ""}`}>
      {atts.length > 0 && (
        <div className="chat-bubble-atts">
          {atts.map((att, ai) =>
            att.kind === "audio" ? (
              <div key={att.id || ai} className="chat-audio-card">
                <div className="chat-audio-meta">
                  <span>🎵 {att.name || "音频"}</span>
                  {att.size ? <span className="muted-sm">{fmtSize(att.size)}</span> : null}
                </div>
                <audio controls preload="metadata" src={appUrl(att.url)} className="chat-audio-player" />
              </div>
            ) : (
              <a
                key={att.id || ai}
                href={appUrl(att.url)}
                target="_blank"
                rel="noopener noreferrer"
                className="chat-img-att-link"
              >
                <img src={appUrl(att.url)} alt={att.name || "图片"} className="chat-img-att" />
              </a>
            )
          )}
        </div>
      )}

      {msg.role === "assistant" && tools.length > 0 && (
        <details className="chat-tools-mini">
          <summary>{toolSummary}</summary>
          <div className="chat-tools-mini-list">
            {tools.map((t, ti) => (
              <div key={t.id || ti} className="chat-tools-mini-row">
                {t.status === "completed" ? "✓" : "⚡"} {String(t.title || "tool").slice(0, 120)}
              </div>
            ))}
          </div>
        </details>
      )}

      {handoff ? (
        <div className="chat-handoff-card">
          <div className="chat-handoff-head">
            <span>{handoffTitle}</span>
            <span className="chat-handoff-peer">{handoff.peer_short || handoff.peer}</span>
          </div>
          {handoff.preview ? <div className="chat-handoff-preview">“{handoff.preview}”</div> : null}
          {handoff.instruction ? (
            <div className="chat-handoff-inst">{handoff.instruction}</div>
          ) : (
            <div className="chat-handoff-inst muted-sm">请查核后处理或汇报建议</div>
          )}
        </div>
      ) : msg.content ? (
        msg.role === "assistant" ? (
          <div className="md-body" dangerouslySetInnerHTML={{ __html: renderMarkdown(msg.content) }} />
        ) : (
          <div dangerouslySetInnerHTML={{ __html: renderInlineMd(msg.content) }} />
        )
      ) : null}

      {(msg.actions || []).length > 0 && (
        <div className="chat-actions-applied">
          {msg.actions.map((a, ai) => {
            const isErr = String(a.type || "").endsWith("_error");
            return (
              <div key={ai} className={`action-pill ${isErr ? "error" : ""}`}>
                {isErr ? "✗" : "✓"} {a.label}
                {a.detail ? `：${a.detail.slice(0, 70)}` : ""}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

export function WatchersStrip({ watchers = [], onCancelWatcher, compact = false }) {
  const [expanded, setExpanded] = useState(false);
  const list = Array.isArray(watchers) ? watchers : [];
  if (list.length === 0) return null;

  const first = list[0];
  const summary =
    list.length === 1
      ? `${first.source_title || first.source_work_id?.slice(0, 8)}${first.target_title ? ` → ${first.target_title}` : "（完成后提醒）"}`
      : `${first.source_title || ""} 等 ${list.length} 条联动`;

  return (
    <div className={`watchers-strip ${compact ? "compact" : ""}`}>
      <div className="watchers-strip-head">
        <button type="button" className="watchers-strip-toggle" onClick={() => setExpanded((v) => !v)}>
          <span className="watchers-badge">👁 盯盘中 ({list.length})</span>
          <span className="watchers-summary">{summary}</span>
          <span className="watchers-chev">{expanded ? "▴" : "▾"}</span>
        </button>
        {!expanded && list.length === 1 && onCancelWatcher && (
          <button
            type="button"
            className="btn btn-xs btn-ghost"
            onClick={() => onCancelWatcher(first.id)}
            title="取消这条后台盯盘"
          >
            取消
          </button>
        )}
      </div>
      {expanded && (
        <div className="watchers-list">
          {list.map((w) => (
            <div key={w.id} className="watcher-row">
              <div className="watcher-row-main">
                <div className="watcher-row-title">
                  <strong>{w.source_title || w.source_work_id?.slice(0, 8)}</strong>
                  {w.target_title ? (
                    <>
                      <span className="muted-sm"> 结束后通知 → </span>
                      <strong>{w.target_title}</strong>
                    </>
                  ) : (
                    <span className="muted-sm"> 结束后提醒我</span>
                  )}
                </div>
                {w.prompt && <div className="watcher-row-prompt">{w.prompt}</div>}
              </div>
              {onCancelWatcher && (
                <button
                  type="button"
                  className="btn btn-xs btn-ghost"
                  onClick={() => onCancelWatcher(w.id)}
                  title="取消这条后台盯盘"
                >
                  取消
                </button>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function AssistantChatTimeline({
  messages,
  streamingMessage,
  running,
  statusDetail,
  emptyHint,
  undercover = false,
}) {
  const brand = getBrandAssets(undercover);
  const hasAny = (messages && messages.length > 0) || Boolean(streamingMessage) || running;
  if (!hasAny) {
    return (
      <div className="chat-bubble assistant">
        {emptyHint ||
          (undercover
            ? "系统助理已就绪。可发送文本、音频或图片进行分析讨论，或直接查询与调度后台的 agy / Codex 会话。"
            : `嗨，我是${brand.name}。平时可以随便找我聊天、发音频或图片给我；想查或管后台的 agy / Codex 会话时，直接开口吩咐就行。`)}
      </div>
    );
  }

  const list = messages || [];
  const streamTs = streamingMessage?.created_at ? Date.parse(streamingMessage.created_at) : NaN;
  const beforeStream = [];
  const afterStream = [];
  if ((running || streamingMessage) && !Number.isNaN(streamTs)) {
    for (const m of list) {
      const mt = m?.created_at ? Date.parse(m.created_at) : NaN;
      if (!Number.isNaN(mt) && mt > streamTs) {
        afterStream.push(m);
      } else {
        beforeStream.push(m);
      }
    }
  } else {
    beforeStream.push(...list);
  }

  return (
    <>
      {beforeStream.map((m, idx) => (
        <AssistantMessageBubble key={m.id || idx} msg={m} />
      ))}
      {(running || streamingMessage) && (
        <div className="chat-bubble assistant is-streaming">
          {streamingMessage?.content ? (
            <>
              {streamingMessage?.tools?.length > 0 && (
                <div className="chat-streaming-status">
                  {undercover
                    ? String(statusDetail || summarizeTools(streamingMessage.tools)).replaceAll(brand.name, "系统")
                    : statusDetail || summarizeTools(streamingMessage.tools)}
                </div>
              )}
              <div className="md-body" dangerouslySetInnerHTML={{ __html: renderMarkdown(streamingMessage.content) }} />
            </>
          ) : (
            <div className="chat-streaming-status">
              {undercover
                ? String(statusDetail || "系统正在处理…").replaceAll(brand.name, "系统")
                : statusDetail || `${brand.name}正在思考…`}
            </div>
          )}
        </div>
      )}
      {afterStream.map((m, idx) => (
        <AssistantMessageBubble key={m.id || `after-${idx}`} msg={m} />
      ))}
    </>
  );
}
