import React, { useEffect, useMemo, useRef, useState } from "react";
import { api, fmtRelative, getBrandAssets } from "../api";
import { useBackdropClose } from "../hooks/useBackdropClose";
import { useIsMobile } from "../hooks/useMediaQuery";
import { renderMarkdown } from "../markdown";

const MODE_LABELS = {
  manual: "先审后发（默认）",
  auto_readonly: "允许自动回复",
  blocked: "拉黑拒收",
};

const KIND_LABELS = {
  request: "请求",
  reply: "回复",
  notify: "通知",
  ack: "回执",
  error: "错误",
};

const STATUS_BADGE_LABELS = {
  need_human: "需主人确认",
  deferred: "延后处理",
  declined: "已婉拒",
};

const ACTIVITY_META = {
  auto_replied: { label: "⚡ 自动回复", color: "var(--jade)" },
  policy_held: { label: "🛡️ 放行拦截", color: "var(--coral)" },
  handoff: { label: "✨ 转交助理", color: "var(--indigo)" },
  sent: { label: "📤 已发邮件", color: "var(--amber)" },
  drafted: { label: "📝 助理拟稿", color: "var(--indigo)" },
  received: { label: "📥 收到来信", color: "var(--text)" },
  blocked: { label: "🚫 已拦截", color: "var(--text-muted)" },
  error: { label: "⚠️ 异常", color: "var(--coral)" },
};

const ALLOW_RULE_PRESETS = [
  { label: "仅问候与确认收到", text: "仅允许礼貌打招呼和确认收到；其他所有具体问题、邀约、询问进展一律拦截转我处理。" },
  { label: "仅同步公开进度", text: "仅允许讨论或同步一般性项目公开进度与技术问答；严禁透露隐私、密钥、文件路径、客户信息或替我承诺时间。" },
  { label: "本人多机协作", text: "这是我自己的另一台机器，允许同步任务状态与普通汇报；严禁执行危险操作、修改代码或泄露凭据。" },
];

const ACTOR_LABELS = {
  auto_assistant: "⚡ 助理自动执行",
  assistant_ctl: "✨ 助理代发",
  user: "👤 主人指示",
  peer: "📨 对方助理来信",
  system: "⚙️ 协议系统",
};

function shortPeerName(addr) {
  const s = String(addr || "").trim();
  return s.split("@")[0] || s || "外部节点";
}

function getUnifiedBody(m) {
  return String(m?.body || m?.for_llm || m?.for_user || m?.summary || "").trim();
}

function getDistinctSummary(m, body) {
  const s = String(m?.summary || "").trim();
  if (!s || !body) return "";
  if (s === body) return "";
  if (body.length <= s.length + 12 && body.startsWith(s.replace(/…$/, ""))) return "";
  return s;
}

/** Block .md-local-link clicks inside external peer mail so peer machine paths never call /api/fs/open. */
function handleExternalMailClick(e) {
  const link = e.target?.closest?.("a.md-local-link");
  if (link) {
    e.preventDefault();
    e.stopPropagation();
  }
}

export function A2AMailModal({
  open,
  onClose,
  a2aState,
  onRefreshA2A,
  onHandoffToAssistant,
  undercover = false,
  brandConfig = null,
  toast,
}) {
  const isCompact = useIsMobile(720);
  const brand = getBrandAssets(undercover, brandConfig);
  const assistantLabel = undercover || !brand?.name || brand.name === "Swarmunity" ? "助理" : brand.name;

  const [tab, setTab] = useState("inbox"); // "inbox" | "compose" | "contacts" | "activity"
  const [selectedThreadId, setSelectedThreadId] = useState("");
  const [mobileDetailOpen, setMobileDetailOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [peers, setPeers] = useState([]);
  const [peersLoading, setPeersLoading] = useState(false);
  const [syncing, setSyncing] = useState(false);

  // Instruction-driven compose state
  const [newTo, setNewTo] = useState("");
  const [newKind, setNewKind] = useState("request");
  const [newInstruction, setNewInstruction] = useState("");
  const [newExpectReply, setNewExpectReply] = useState(true);
  const [sending, setSending] = useState(false);
  const sendingRef = useRef(false);

  // Instruction-driven thread reply state
  const [replyInstruction, setReplyInstruction] = useState("");
  const [replyExpectReply, setReplyExpectReply] = useState(false);
  const [replyTargetMsgId, setReplyTargetMsgId] = useState("");
  const replyInputRef = useRef(null);
  const msgScrollRef = useRef(null);

  // Per-message handoff state
  const [handoffMsgId, setHandoffMsgId] = useState("");
  const [handoffInstruction, setHandoffInstruction] = useState("");
  const [handingOff, setHandingOff] = useState(false);
  const handoffRef = useRef(false);

  const [updatingContact, setUpdatingContact] = useState("");
  const [ruleDrafts, setRuleDrafts] = useState({});
  const backdropHandlers = useBackdropClose(onClose);

  const threads = a2aState?.threads || [];
  const contacts = a2aState?.contacts || [];
  const activityLog = a2aState?.activity_log || [];

  const peerOnlineMap = useMemo(() => {
    const map = new Map();
    for (const p of peers) {
      if (p?.node_id) map.set(String(p.node_id).toLowerCase(), Boolean(p.online));
    }
    return map;
  }, [peers]);

  const filteredThreads = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return threads;
    return threads.filter((t) => {
      const hay = `${t.peer_key || ""} ${t.peer_address || ""} ${t.last_preview || ""}`.toLowerCase();
      return hay.includes(q);
    });
  }, [threads, searchQuery]);

  const activeThread = useMemo(() => {
    if (!threads.length) return null;
    return threads.find((t) => t.thread_id === selectedThreadId) || filteredThreads[0] || threads[0];
  }, [threads, filteredThreads, selectedThreadId]);

  useEffect(() => {
    if (!open) return;
    setMobileDetailOpen(false);
    setSearchQuery("");
    onRefreshA2A?.();
    setPeersLoading(true);
    api("/api/a2a/peers")
      .then((d) => setPeers(d.peers || []))
      .catch(() => setPeers([]))
      .finally(() => setPeersLoading(false));
  }, [open, onRefreshA2A]);

  useEffect(() => {
    if (!open || !activeThread) return;
    setSelectedThreadId(activeThread.thread_id);
    const lastIn = [...(activeThread.messages || [])].reverse().find((m) => m.direction === "in");
    setReplyTargetMsgId(lastIn?.id || "");
    setReplyInstruction("");
    setReplyExpectReply(Boolean(lastIn?.draft?.expect_reply));
    setHandoffMsgId("");
    if (replyInputRef.current) {
      replyInputRef.current.style.height = "auto";
    }
  }, [open, activeThread?.thread_id]);

  // Auto-scroll message list to latest message when thread opens or grows
  const activeMsgCount = activeThread?.messages?.length || 0;
  useEffect(() => {
    if (!open || tab !== "inbox" || !activeThread) return;
    if (isCompact && !mobileDetailOpen) return;
    const el = msgScrollRef.current;
    if (!el) return;
    requestAnimationFrame(() => {
      el.scrollTop = el.scrollHeight;
    });
  }, [open, tab, activeThread?.thread_id, activeMsgCount, isCompact, mobileDetailOpen]);

  // Only mark thread read when user is actually viewing that thread in the inbox
  const viewingActiveThread = open && tab === "inbox" && Boolean(activeThread) && (!isCompact || mobileDetailOpen);
  useEffect(() => {
    if (!viewingActiveThread || !(activeThread.unread_count > 0)) return;
    api(`/api/a2a/threads/${encodeURIComponent(activeThread.thread_id)}/read`, { method: "POST" })
      .then(() => onRefreshA2A?.())
      .catch(() => {});
  }, [viewingActiveThread, activeThread?.thread_id, activeThread?.unread_count]);

  if (!open) return null;

  const resizeReplyInput = (el) => {
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 112)}px`;
  };

  const handleSync = async () => {
    setSyncing(true);
    try {
      const res = await api("/api/a2a/sync", { method: "POST" });
      await onRefreshA2A?.();
      const pr = await api("/api/a2a/peers").catch(() => ({ peers: [] }));
      setPeers(pr.peers || []);
      toast?.(res.pulled > 0 ? `✉️ 已拉取 ${res.pulled} 封新邮件` : "已与中继同步，暂无新邮件");
    } catch (err) {
      toast?.(`同步失败：${err.message}`, "error");
    } finally {
      setSyncing(false);
    }
  };

  const handleInstructCompose = async (e) => {
    e?.preventDefault?.();
    if (sendingRef.current) return;
    if (!newTo.trim()) {
      toast?.("请填写或选择收件人节点 ID", "warn");
      return;
    }
    if (!newInstruction.trim()) {
      toast?.(`请告诉${assistantLabel}要跟对方助理沟通什么`, "warn");
      return;
    }
    sendingRef.current = true;
    setSending(true);
    try {
      const res = await api("/api/a2a/instruct", {
        method: "POST",
        body: JSON.stringify({
          to: newTo.trim(),
          kind: newKind,
          instruction: newInstruction.trim(),
          expect_reply: newKind === "notify" ? false : newExpectReply,
        }),
      });
      setNewInstruction("");
      toast?.(`✨ 已交代${assistantLabel}发信，正在打开对话…`);
      onHandoffToAssistant?.(res.chat);
    } catch (err) {
      toast?.(`下达指示失败：${err.message}`, "error");
    } finally {
      sendingRef.current = false;
      setSending(false);
    }
  };

  const handleInstructReply = async (e) => {
    e?.preventDefault?.();
    if (sendingRef.current || !activeThread) return;
    if (!replyInstruction.trim()) {
      toast?.(`请告诉${assistantLabel}要怎么回复对方助理`, "warn");
      return;
    }
    sendingRef.current = true;
    setSending(true);
    try {
      const res = await api("/api/a2a/instruct", {
        method: "POST",
        body: JSON.stringify({
          to: activeThread.peer_address || activeThread.peer_key,
          kind: "reply",
          thread_id: activeThread.thread_id,
          reply_to: replyTargetMsgId || undefined,
          instruction: replyInstruction.trim(),
          expect_reply: replyExpectReply,
        }),
      });
      setReplyInstruction("");
      if (replyInputRef.current) replyInputRef.current.style.height = "auto";
      toast?.(`✨ 已交代${assistantLabel}回复，正在打开对话…`);
      onHandoffToAssistant?.(res.chat);
    } catch (err) {
      toast?.(`下达回复指示失败：${err.message}`, "error");
    } finally {
      sendingRef.current = false;
      setSending(false);
    }
  };

  const handleHandoffToAssistant = async (msgId) => {
    if (handoffRef.current) return;
    handoffRef.current = true;
    setHandingOff(true);
    try {
      const res = await api("/api/a2a/handoff", {
        method: "POST",
        body: JSON.stringify({
          msg_id: msgId,
          instruction: handoffInstruction.trim(),
        }),
      });
      setHandoffMsgId("");
      setHandoffInstruction("");
      await onRefreshA2A?.();
      toast?.(`✨ 已转交${assistantLabel}处理，正在打开对话窗口…`);
      onHandoffToAssistant?.(res.chat);
    } catch (err) {
      toast?.(`转助理失败：${err.message}`, "error");
    } finally {
      handoffRef.current = false;
      setHandingOff(false);
    }
  };

  const handleChangeContactMode = async (contactKey, replyMode) => {
    setUpdatingContact(contactKey);
    try {
      await api(`/api/a2a/contacts/${encodeURIComponent(contactKey)}`, {
        method: "PATCH",
        body: JSON.stringify({ reply_mode: replyMode }),
      });
      await onRefreshA2A?.();
      toast?.(`已更新 ${contactKey} 策略为：${MODE_LABELS[replyMode] || replyMode}`);
    } catch (err) {
      toast?.(`更新失败：${err.message}`, "error");
    } finally {
      setUpdatingContact("");
    }
  };

  const handleSaveAllowRule = async (contactKey, ruleText) => {
    setUpdatingContact(contactKey);
    try {
      await api(`/api/a2a/contacts/${encodeURIComponent(contactKey)}`, {
        method: "PATCH",
        body: JSON.stringify({ allow_rule: String(ruleText || "").trim() }),
      });
      await onRefreshA2A?.();
      toast?.(`🛡️ 已保存 ${contactKey} 的自动放行标准`);
    } catch (err) {
      toast?.(`保存放行标准失败：${err.message}`, "error");
    } finally {
      setUpdatingContact("");
    }
  };

  const openThread = (tid) => {
    setSelectedThreadId(tid);
    setTab("inbox");
    if (isCompact) setMobileDetailOpen(true);
  };

  const renderTabs = (extraClass = "") => (
    <div className={`a2a-tabs ${extraClass}`} role="tablist">
      <button
        type="button"
        className={`a2a-tab ${tab === "inbox" ? "active" : ""}`}
        onClick={() => {
          setTab("inbox");
          if (isCompact) setMobileDetailOpen(false);
        }}
      >
        信箱{a2aState?.unread_count > 0 ? <span className="a2a-tab-badge">{a2aState.unread_count}</span> : null}
      </button>
      <button type="button" className={`a2a-tab ${tab === "contacts" ? "active" : ""}`} onClick={() => setTab("contacts")}>
        联系人 ({contacts.length})
      </button>
      <button type="button" className={`a2a-tab ${tab === "activity" ? "active" : ""}`} onClick={() => setTab("activity")}>
        记录 ({activityLog.length})
      </button>
    </div>
  );

  const renderThreadList = () => (
    <div className="a2a-thread-col">
      {threads.length >= 6 && (
        <div className="a2a-search-wrap">
          <input
            type="search"
            className="a2a-search-input"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="筛选主题或节点…"
          />
        </div>
      )}
      <div className="a2a-thread-list">
        {filteredThreads.length === 0 ? (
          <div className="a2a-sub-hint" style={{ padding: "18px 8px", textAlign: "center" }}>
            没有匹配的站内信
          </div>
        ) : (
          filteredThreads.map((t) => {
            const active = !isCompact && activeThread?.thread_id === t.thread_id;
            const online = peerOnlineMap.get(String(t.peer_key || "").toLowerCase());
            return (
              <button
                key={t.thread_id}
                type="button"
                className={`a2a-thread-item ${active ? "is-active" : ""} ${t.unread_count > 0 ? "has-unread" : ""}`}
                onClick={() => openThread(t.thread_id)}
              >
                <div className="a2a-thread-title">{t.last_preview || "（无摘要）"}</div>
                <div className="a2a-thread-meta">
                  <span className="a2a-thread-peer-sub">
                    {online !== undefined && (
                      <span
                        className={`a2a-online-dot ${online ? "is-online" : ""}`}
                        title={online ? "对方在线" : "对方离线"}
                      />
                    )}
                    <span className="a2a-thread-peer-name">{t.peer_key}</span>
                    <span>· {t.message_count} 条</span>
                  </span>
                  <span className="a2a-thread-right">
                    {t.last_at ? <span className="a2a-thread-time">{fmtRelative(t.last_at)}</span> : null}
                    {t.unread_count > 0 ? (
                      <span className="a2a-unread-pill">{t.unread_count}</span>
                    ) : isCompact ? (
                      <span className="a2a-chev">›</span>
                    ) : null}
                  </span>
                </div>
              </button>
            );
          })
        )}
      </div>
    </div>
  );

  const renderThreadDetail = () => {
    if (!activeThread) return null;
    const peerShort = shortPeerName(activeThread.peer_address || activeThread.peer_key);
    const peerOnline = peerOnlineMap.get(String(activeThread.peer_key || "").toLowerCase());
    return (
      <div className="a2a-detail-pane">
        <div className="a2a-detail-head">
          <div className="a2a-detail-peer-row">
            {isCompact && (
              <button
                type="button"
                className="btn btn-xs btn-ghost"
                onClick={() => setMobileDetailOpen(false)}
              >
                ← 返回
              </button>
            )}
            {peerOnline !== undefined && (
              <span
                className={`a2a-online-dot ${peerOnline ? "is-online" : ""}`}
                title={peerOnline ? "对方在线" : "对方离线"}
              />
            )}
            <strong className="a2a-detail-peer">{activeThread.peer_address || activeThread.peer_key}</strong>
            <span className="a2a-hop-pill" title="当前对话轮次 / 上限">
              {activeThread.last_hop}/{activeThread.max_hops}
            </span>
          </div>
          {activeThread.contact ? (
            <label className="a2a-policy-inline">
              <span>策略</span>
              <select
                value={activeThread.contact.reply_mode}
                disabled={updatingContact === activeThread.contact.contact_key}
                onChange={(e) => handleChangeContactMode(activeThread.contact.contact_key, e.target.value)}
              >
                <option value="manual">先审后发</option>
                <option value="auto_readonly">允许自动回复</option>
                <option value="blocked">拉黑拒收</option>
              </select>
            </label>
          ) : (
            <span className="a2a-sub-hint">收到回信后可配自动回复</span>
          )}
        </div>

        <div className="a2a-msg-scroll" ref={msgScrollRef} onClick={handleExternalMailClick}>
          {(activeThread.messages || []).map((m) => {
            const env = m.envelope || {};
            const isOut = m.direction === "out";
            const peerAsst = String(env.meta?.assistant_name || "").trim();
            const senderShort = shortPeerName(env.from || m.contact_key);
            const senderLabel = isOut
              ? m.source === "auto_assistant"
                ? `⚡ ${assistantLabel} · 自动`
                : `✨ ${assistantLabel}`
              : peerAsst
              ? `${senderShort} · ${peerAsst}`
              : `${senderShort} 助理`;
            const bodyText = getUnifiedBody(m);
            const summaryText = getDistinctSummary(m, bodyText);
            const showKindChip = env.kind && env.kind !== "reply" && env.kind !== "request";
            const statusLabel = env.meta?.status ? STATUS_BADGE_LABELS[env.meta.status] : "";

            return (
              <div key={m.id} className={`a2a-msg-card ${isOut ? "is-out" : "is-in"}`}>
                <div className="a2a-msg-meta">
                  <div className="a2a-msg-badges">
                    <strong>{senderLabel}</strong>
                    {showKindChip && <span className="tag-chip">{KIND_LABELS[env.kind] || env.kind}</span>}
                    {statusLabel && <span className="tag-chip">{statusLabel}</span>}
                    {m.local_status === "policy_held" && (
                      <span className="tag-chip" style={{ color: "var(--coral)" }}>🛡️ 放行拦截</span>
                    )}
                    {m.local_status === "handed_off" && (
                      <span className="tag-chip" style={{ color: "var(--indigo)" }}>✨ 已转{assistantLabel}</span>
                    )}
                    {m.local_status === "blocked" && <span className="tag-chip">🚫 已拦截</span>}
                  </div>
                  <span className="a2a-msg-time">{m.received_at ? fmtRelative(m.received_at) : ""}</span>
                </div>

                {summaryText && <div className="a2a-msg-summary">{summaryText}</div>}
                <div
                  className="a2a-msg-body md-body"
                  dangerouslySetInnerHTML={{ __html: renderMarkdown(bodyText || "（空正文）") }}
                />

                {m.owner_note && <div className="a2a-owner-note">💡 {m.owner_note}</div>}

                {!isOut && m.local_status !== "blocked" && (
                  <div className="a2a-msg-actions">
                    <button
                      type="button"
                      className="btn btn-xs btn-ghost a2a-handoff-trigger"
                      onClick={() => {
                        if (handoffMsgId === m.id) {
                          setHandoffMsgId("");
                        } else {
                          setHandoffMsgId(m.id);
                          setHandoffInstruction("");
                        }
                      }}
                    >
                      {handoffMsgId === m.id ? "收起" : `✨ 转给${assistantLabel}处理`}
                    </button>
                  </div>
                )}

                {handoffMsgId === m.id && (
                  <div className="a2a-handoff-box">
                    <div className="a2a-sub-hint">
                      交代{assistantLabel}怎么处理这封来信（留空则默认查核后汇报或处理）：
                    </div>
                    <textarea
                      rows={2}
                      autoFocus
                      value={handoffInstruction}
                      onChange={(e) => setHandoffInstruction(e.target.value)}
                      onKeyDown={(e) => {
                        if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
                          e.preventDefault();
                          handleHandoffToAssistant(m.id);
                        }
                      }}
                      placeholder="例如：查一下 xx 会话进展再礼貌回对方 / 先查完给我汇报"
                    />
                    <div className="a2a-handoff-acts">
                      <button
                        type="button"
                        className="btn btn-xs btn-ghost"
                        disabled={handingOff}
                        onClick={() => setHandoffMsgId("")}
                      >
                        取消
                      </button>
                      <button
                        type="button"
                        className="btn btn-xs btn-primary"
                        disabled={handingOff}
                        onClick={() => handleHandoffToAssistant(m.id)}
                      >
                        {handingOff ? "转交中…" : `✨ 转给${assistantLabel}`}
                      </button>
                    </div>
                  </div>
                )}
              </div>
            );
          })}
        </div>

        <form onSubmit={handleInstructReply} className="a2a-reply-form">
          <div className="a2a-reply-bar">
            <textarea
              ref={replyInputRef}
              rows={1}
              className="a2a-reply-input"
              value={replyInstruction}
              onChange={(e) => {
                setReplyInstruction(e.target.value);
                resizeReplyInput(e.target);
              }}
              onKeyDown={(e) => {
                if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
                  e.preventDefault();
                  handleInstructReply(e);
                }
              }}
              placeholder={`指示${assistantLabel}如何回复 ${peerShort} 助理…（Ctrl+Enter 发送）`}
            />
            <div className="a2a-reply-bar-acts">
              <button
                type="button"
                className={`a2a-expect-pill ${replyExpectReply ? "is-on" : ""}`}
                aria-pressed={replyExpectReply}
                onClick={() => setReplyExpectReply((v) => !v)}
                title="切换是否期待对方助理继续回复"
              >
                {replyExpectReply ? "● 等回复" : "○ 等回复"}
              </button>
              <button
                type="submit"
                className="btn btn-sm btn-primary"
                disabled={sending || !a2aState?.configured}
              >
                {sending ? "转交中…" : `✨ 让${assistantLabel}回复`}
              </button>
            </div>
          </div>
        </form>
      </div>
    );
  };

  const isInboxSplit = tab === "inbox" && threads.length > 0;

  return (
    <div className="modal-backdrop a2a-backdrop" {...backdropHandlers}>
      <div className="modal modal-lg a2a-modal">
        <div className="modal-head a2a-head">
          <div className="a2a-head-left">
            <h3>✉️ 站内信</h3>
            {a2aState?.self_node ? (
              <span className="tag-chip mono a2a-self-pill">{a2aState.self_node}</span>
            ) : (
              <span className="tag-chip">未配置中继</span>
            )}
          </div>
          {!isCompact && renderTabs("is-inline")}
          <div className="a2a-head-right">
            <button
              type="button"
              className="btn btn-xs btn-ghost"
              disabled={syncing}
              onClick={handleSync}
              title="与中继同步信箱"
            >
              {syncing ? "…" : "🔄 同步"}
            </button>
            <button
              type="button"
              className={`btn btn-xs ${tab === "compose" ? "btn-accent" : "btn-primary"}`}
              onClick={() => setTab((cur) => (cur === "compose" ? "inbox" : "compose"))}
            >
              {tab === "compose" ? "← 回信箱" : "✨ 新邮件"}
            </button>
            <button type="button" className="btn btn-xs btn-icon" onClick={onClose} aria-label="关闭">
              ✕
            </button>
          </div>
        </div>

        {isCompact && renderTabs("is-mobile")}

        <div className={`modal-body a2a-body ${isInboxSplit ? "is-split" : ""}`}>
          {!a2aState?.configured && (
            <div className="a2a-warn-banner">
              当前节点尚未配置 <code>relay.json</code>，配置公网中继后即可与其他节点助理互通。
            </div>
          )}

          {tab === "inbox" && (
            threads.length === 0 ? (
              <div className="a2a-empty-box">
                <div className="a2a-empty-text">信箱还是空的。可以随时吩咐{assistantLabel}给同中继上的其他节点助理发一封信。</div>
                <button type="button" className="btn btn-sm btn-primary" onClick={() => setTab("compose")}>
                  ✨ 指示{assistantLabel}发信
                </button>
              </div>
            ) : isCompact ? (
              mobileDetailOpen ? renderThreadDetail() : renderThreadList()
            ) : (
              <div className="a2a-inbox-grid">
                {renderThreadList()}
                {renderThreadDetail()}
              </div>
            )
          )}

          {tab === "compose" && (
            <form onSubmit={handleInstructCompose} className="a2a-compose-form">
              <div className="a2a-sub-hint">
                只需用自然语言交代意图，{assistantLabel}会结合本机实情直接拟定并发送给对方助理，无需手工拆写格式。
              </div>
              <div>
                <label className="field-label">目标节点</label>
                <div className="a2a-compose-to-row">
                  <input
                    type="text"
                    value={newTo}
                    onChange={(e) => setNewTo(e.target.value)}
                    placeholder="输入目标 node_id（如 zassist、mike）"
                  />
                  <select value={newKind} onChange={(e) => setNewKind(e.target.value)}>
                    <option value="request">请求</option>
                    <option value="notify">通知</option>
                  </select>
                </div>
                {peersLoading ? (
                  <div className="a2a-sub-hint" style={{ marginTop: 6 }}>正在查询同中继节点…</div>
                ) : peers.length > 0 ? (
                  <div className="a2a-peer-chips">
                    {peers.map((p) => (
                      <button
                        key={p.node_id}
                        type="button"
                        className={`btn btn-xs ${newTo === p.node_id ? "btn-primary" : "btn-ghost"}`}
                        onClick={() => setNewTo(p.node_id)}
                      >
                        <span className={`a2a-online-dot ${p.online ? "is-online" : ""}`} />
                        {p.node_id}
                      </button>
                    ))}
                  </div>
                ) : null}
              </div>

              <div>
                <label className="field-label">给{assistantLabel}的发信指示</label>
                <textarea
                  rows={5}
                  value={newInstruction}
                  onChange={(e) => setNewInstruction(e.target.value)}
                  onKeyDown={(e) => {
                    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
                      e.preventDefault();
                      handleInstructCompose(e);
                    }
                  }}
                  placeholder={`例如：跟 ${newTo.trim() || "对方"} 助理打个招呼，顺便问下他们那边的 macOS 复测结果怎么样了`}
                />
              </div>

              <div className="a2a-reply-foot">
                {newKind !== "notify" ? (
                  <button
                    type="button"
                    className={`a2a-expect-pill ${newExpectReply ? "is-on" : ""}`}
                    aria-pressed={newExpectReply}
                    onClick={() => setNewExpectReply((v) => !v)}
                  >
                    {newExpectReply ? "● 期待对方助理回复" : "○ 期待对方助理回复"}
                  </button>
                ) : (
                  <span />
                )}
                <button type="submit" className="btn btn-sm btn-primary" disabled={sending || !a2aState?.configured}>
                  {sending ? "转交中…" : `✨ 交给${assistantLabel}发信`}
                </button>
              </div>
            </form>
          )}

          {tab === "contacts" && (
            <div className="a2a-list-stack">
              <div className="a2a-sub-hint">
                仅收到过对方来信的节点才会成为联系人，默认均为「先审后发」。切为「允许自动回复」后，助理仅在满足下方放行标准时自动代回（绝不改本地文件或执行命令），不满足则静默拦截转你处理。
              </div>
              {contacts.length === 0 ? (
                <div className="a2a-empty-box">还没有收到过其他节点的来信。</div>
              ) : (
                contacts.map((c) => {
                  const ck = c.contact_key;
                  const currentRule = Object.prototype.hasOwnProperty.call(ruleDrafts, ck)
                    ? ruleDrafts[ck]
                    : c.allow_rule || "";
                  const dirty = currentRule.trim() !== String(c.allow_rule || "").trim();
                  return (
                    <div key={ck} className="a2a-contact-card">
                      <div className="a2a-contact-head">
                        <div style={{ minWidth: 0 }}>
                          <div className="a2a-contact-name">{c.address || c.node_id}</div>
                          <div className="a2a-sub-hint">
                            收信 {c.received_count || 1} 封 · {c.last_seen_at ? fmtRelative(c.last_seen_at) : "—"}
                          </div>
                        </div>
                        <select
                          value={c.reply_mode}
                          disabled={updatingContact === ck}
                          onChange={(e) => handleChangeContactMode(ck, e.target.value)}
                        >
                          <option value="manual">先审后发</option>
                          <option value="auto_readonly">允许自动回复</option>
                          <option value="blocked">拉黑拒收</option>
                        </select>
                      </div>

                      {c.reply_mode !== "blocked" && (
                        <div className="a2a-rule-box">
                          <div className="a2a-rule-head">
                            <span>🛡️ 放行标准</span>
                            <div className="a2a-preset-row">
                              {ALLOW_RULE_PRESETS.map((pr) => (
                                <button
                                  key={pr.label}
                                  type="button"
                                  className="btn btn-xs btn-ghost"
                                  onClick={() => setRuleDrafts((prev) => ({ ...prev, [ck]: pr.text }))}
                                >
                                  + {pr.label}
                                </button>
                              ))}
                            </div>
                          </div>
                          <textarea
                            rows={2}
                            value={currentRule}
                            onChange={(e) => setRuleDrafts((prev) => ({ ...prev, [ck]: e.target.value }))}
                            placeholder="留空用默认保守标准（仅问候/确认收到，其余转人工）"
                          />
                          <div className="a2a-handoff-acts">
                            <button
                              type="button"
                              className={`btn btn-xs ${dirty ? "btn-primary" : "btn-ghost"}`}
                              disabled={updatingContact === ck || !dirty}
                              onClick={() => handleSaveAllowRule(ck, currentRule)}
                            >
                              {updatingContact === ck ? "保存中…" : dirty ? "保存标准" : "✓ 已保存"}
                            </button>
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })
              )}
            </div>
          )}

          {tab === "activity" && (
            <div className="a2a-list-stack" onClick={handleExternalMailClick}>
              {activityLog.length === 0 ? (
                <div className="a2a-empty-box">暂无处理记录。</div>
              ) : (
                activityLog.map((item) => {
                  const meta = ACTIVITY_META[item.action] || { label: item.action, color: "var(--text)" };
                  const bodyText = getUnifiedBody(item);
                  const summaryText = getDistinctSummary(item, bodyText);
                  return (
                    <div key={item.id} className="a2a-msg-card is-activity">
                      <div className="a2a-msg-meta">
                        <div className="a2a-msg-badges">
                          <strong style={{ color: meta.color }}>{meta.label}</strong>
                          <span className="tag-chip">{ACTOR_LABELS[item.actor] || item.actor}</span>
                          <span className="tag-chip mono">{item.peer}</span>
                        </div>
                        <span className="a2a-msg-time">{item.ts ? fmtRelative(item.ts) : ""}</span>
                      </div>
                      {summaryText && <div className="a2a-msg-summary">{summaryText}</div>}
                      {bodyText && (
                        <div
                          className="a2a-msg-body md-body"
                          dangerouslySetInnerHTML={{ __html: renderMarkdown(bodyText) }}
                        />
                      )}
                      {item.note && <div className="a2a-owner-note">{item.note}</div>}
                      {item.thread_id && (
                        <div className="a2a-msg-actions">
                          <button type="button" className="btn btn-xs btn-ghost" onClick={() => openThread(item.thread_id)}>
                            查看会话 →
                          </button>
                        </div>
                      )}
                    </div>
                  );
                })
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
