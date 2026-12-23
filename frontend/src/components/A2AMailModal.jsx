import React, { useEffect, useMemo, useRef, useState } from "react";
import { api, appUrl, fmtRelative, getBrandAssets } from "../api";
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

const MAX_ATTACHMENT_BYTES = 8 * 1024 * 1024;
const MAX_ATTACHMENTS_PER_MAIL = 5;

function shortPeerName(addr) {
  const s = String(addr || "").trim();
  return s.split("@")[0] || s || "外部节点";
}

function fmtBytes(n) {
  const num = Number(n || 0);
  if (num < 1024) return `${num} B`;
  if (num < 1024 * 1024) return `${(num / 1024).toFixed(1)} KB`;
  return `${(num / (1024 * 1024)).toFixed(1)} MB`;
}

function isImageMime(mime) {
  return /^image\/(png|jpeg|jpg|webp|gif)$/i.test(String(mime || ""));
}

function getUnifiedBody(m) {
  return String(m?.body || m?.for_llm || m?.for_user || m?.summary || "").trim();
}

function getPrimarySummary(m, body) {
  const disp = String(m?.display_summary || m?.summary || "").trim();
  if (disp) return disp;
  if (!body) return "（空内容）";
  const flat = body.replace(/\s+/g, " ").trim();
  return flat.length > 180 ? `${flat.slice(0, 179)}…` : flat;
}

function hasExpandableRawBody(summary, body) {
  const b = String(body || "").trim();
  if (!b) return false;
  const s = String(summary || "").trim();
  if (!s) return false;
  if (b === s) return false;
  const sNorm = s.replace(/…$/, "").trim();
  if (b.length <= sNorm.length + 16 && b.startsWith(sNorm)) return false;
  return true;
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
  initialThreadId = "",
  a2aState,
  onRefreshA2A,
  onHandoffToAssistant,
  browserNotifPerm = "unsupported",
  browserNotifEnabled = true,
  onRequestBrowserNotif,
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
  const [newAttachments, setNewAttachments] = useState([]);
  const [uploadingAtt, setUploadingAtt] = useState(false);
  const [sending, setSending] = useState(false);
  const sendingRef = useRef(false);
  const composeFileRef = useRef(null);

  // Instruction-driven thread reply state
  const [replyInstruction, setReplyInstruction] = useState("");
  const [replyExpectReply, setReplyExpectReply] = useState(false);
  const [replyTargetMsgId, setReplyTargetMsgId] = useState("");
  const [replyAttachments, setReplyAttachments] = useState([]);
  const replyInputRef = useRef(null);
  const replyFileRef = useRef(null);
  const msgScrollRef = useRef(null);

  // Per-message expanded raw body state (raw assistant body is collapsed by default)
  const [expandedBodyIds, setExpandedBodyIds] = useState({});

  // Per-message handoff state
  const [handoffMsgId, setHandoffMsgId] = useState("");
  const [handoffInstruction, setHandoffInstruction] = useState("");
  const [handingOff, setHandingOff] = useState(false);
  const handoffRef = useRef(false);

  const [updatingContact, setUpdatingContact] = useState("");
  const [ruleDrafts, setRuleDrafts] = useState({});
  const [aliasDrafts, setAliasDrafts] = useState({});
  const [editingHeaderAlias, setEditingHeaderAlias] = useState(false);
  const [headerAliasDraft, setHeaderAliasDraft] = useState("");
  const backdropHandlers = useBackdropClose(onClose);

  const threads = a2aState?.threads || [];
  const contacts = a2aState?.contacts || [];
  const activityLog = a2aState?.activity_log || [];

  const contactAliasMap = useMemo(() => {
    const map = new Map();
    for (const c of contacts) {
      if (c?.contact_key && c?.alias) map.set(String(c.contact_key).toLowerCase(), String(c.alias).trim());
    }
    return map;
  }, [contacts]);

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
      const hay = `${t.peer_alias || ""} ${t.peer_key || ""} ${t.peer_address || ""} ${t.last_preview || ""}`.toLowerCase();
      return hay.includes(q);
    });
  }, [threads, searchQuery]);

  const activeThread = useMemo(() => {
    if (!threads.length) return null;
    return threads.find((t) => t.thread_id === selectedThreadId) || filteredThreads[0] || threads[0];
  }, [threads, filteredThreads, selectedThreadId]);

  useEffect(() => {
    if (!open) return;
    if (initialThreadId) {
      setSelectedThreadId(initialThreadId);
      setTab("inbox");
      setMobileDetailOpen(Boolean(isCompact));
    } else {
      setMobileDetailOpen(false);
    }
    setSearchQuery("");
    onRefreshA2A?.();
    setPeersLoading(true);
    api("/api/a2a/peers")
      .then((d) => setPeers(d.peers || []))
      .catch(() => setPeers([]))
      .finally(() => setPeersLoading(false));
  }, [open, initialThreadId, onRefreshA2A]);

  useEffect(() => {
    if (!open || !activeThread) return;
    setSelectedThreadId(activeThread.thread_id);
    const lastIn = [...(activeThread.messages || [])].reverse().find((m) => m.direction === "in");
    setReplyTargetMsgId(lastIn?.id || "");
    setReplyInstruction("");
    setReplyAttachments([]);
    setReplyExpectReply(Boolean(lastIn?.draft?.expect_reply));
    setHandoffMsgId("");
    setExpandedBodyIds({});
    setEditingHeaderAlias(false);
    setHeaderAliasDraft(String(activeThread.peer_alias || ""));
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

  const stageSelectedFiles = async (fileList, currentList, setList) => {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    if (currentList.length + files.length > MAX_ATTACHMENTS_PER_MAIL) {
      toast?.(`单封邮件最多附带 ${MAX_ATTACHMENTS_PER_MAIL} 个文件`, "warn");
      return;
    }
    setUploadingAtt(true);
    try {
      const added = [];
      for (const f of files) {
        if (f.size > MAX_ATTACHMENT_BYTES) {
          toast?.(`「${f.name}」超过 8MB 上限，已跳过`, "warn");
          continue;
        }
        const res = await fetch(
          appUrl(`/api/a2a/attachments/stage?name=${encodeURIComponent(f.name || "attachment.bin")}`),
          {
            method: "POST",
            headers: { "Content-Type": f.type || "application/octet-stream" },
            body: f,
          }
        );
        if (!res.ok) {
          const errData = await res.json().catch(() => ({}));
          throw new Error(errData.detail || `上传失败 (${res.status})`);
        }
        const data = await res.json();
        if (data?.attachment) added.push(data.attachment);
      }
      if (added.length) {
        setList((prev) => [...prev, ...added].slice(0, MAX_ATTACHMENTS_PER_MAIL));
        toast?.(`📎 已添加 ${added.length} 个附件`);
      }
    } catch (err) {
      toast?.(`添加附件失败：${err.message}`, "error");
    } finally {
      setUploadingAtt(false);
    }
  };

  const toggleRawBody = (msgId) => {
    setExpandedBodyIds((prev) => ({ ...prev, [msgId]: !prev[msgId] }));
  };

  const renderAttachmentStrip = (attachments) => {
    if (!Array.isArray(attachments) || attachments.length === 0) return null;
    return (
      <div className="a2a-att-strip">
        {attachments.map((att) => {
          const url = appUrl(att.url || "");
          if (isImageMime(att.mime)) {
            return (
              <a
                key={att.id}
                href={url}
                target="_blank"
                rel="noopener noreferrer"
                className="a2a-att-img-card"
                title={`${att.name} (${fmtBytes(att.size)}) — 点击查看大图`}
              >
                <img src={url} alt={att.name} loading="lazy" />
                <span className="a2a-att-img-cap">{att.name}</span>
              </a>
            );
          }
          return (
            <a
              key={att.id}
              href={`${url}?download=1`}
              target="_blank"
              rel="noopener noreferrer"
              className="a2a-att-file-chip"
              title={`下载 ${att.name} (${fmtBytes(att.size)})`}
            >
              <span>📎 {att.name}</span>
              <span className="a2a-att-size">{fmtBytes(att.size)}</span>
            </a>
          );
        })}
      </div>
    );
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
          attachments: newAttachments.map((a) => a.path).filter(Boolean),
        }),
      });
      setNewInstruction("");
      setNewAttachments([]);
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
          attachments: replyAttachments.map((a) => a.path).filter(Boolean),
        }),
      });
      setReplyInstruction("");
      setReplyAttachments([]);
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

  const handleSaveAlias = async (contactKey, aliasText) => {
    setUpdatingContact(contactKey);
    const clean = String(aliasText || "").trim();
    try {
      await api(`/api/a2a/contacts/${encodeURIComponent(contactKey)}`, {
        method: "PATCH",
        body: JSON.stringify({ alias: clean }),
      });
      setEditingHeaderAlias(false);
      await onRefreshA2A?.();
      toast?.(clean ? `🏷️ 已将 ${contactKey} 备注为「${clean}」` : `已清除 ${contactKey} 的本地别名`);
    } catch (err) {
      toast?.(`保存别名失败：${err.message}`, "error");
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
                    <span className="a2a-thread-peer-name" title={t.peer_address || t.peer_key}>
                      {t.peer_alias || t.peer_key}
                    </span>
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
    const peerName = String(activeThread.peer_alias || "").trim() || peerShort;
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
            {editingHeaderAlias && activeThread.contact ? (
              <form
                className="a2a-alias-inline-form"
                onSubmit={(e) => {
                  e.preventDefault();
                  handleSaveAlias(activeThread.contact.contact_key, headerAliasDraft);
                }}
              >
                <input
                  type="text"
                  autoFocus
                  maxLength={48}
                  className="a2a-alias-inline-input"
                  value={headerAliasDraft}
                  onChange={(e) => setHeaderAliasDraft(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Escape") {
                      e.stopPropagation();
                      setEditingHeaderAlias(false);
                    }
                  }}
                  placeholder={`给 ${peerShort} 起个别名（留空恢复）`}
                />
                <button
                  type="submit"
                  className="btn btn-xs btn-primary"
                  disabled={updatingContact === activeThread.contact.contact_key}
                >
                  保存
                </button>
                <button
                  type="button"
                  className="btn btn-xs btn-ghost"
                  onClick={() => setEditingHeaderAlias(false)}
                >
                  取消
                </button>
              </form>
            ) : (
              <>
                <strong className="a2a-detail-peer" title={activeThread.peer_address || activeThread.peer_key}>
                  {activeThread.peer_alias ? activeThread.peer_alias : activeThread.peer_address || activeThread.peer_key}
                </strong>
                {activeThread.peer_alias && (
                  <span className="a2a-sub-hint mono">{peerShort}</span>
                )}
                {activeThread.contact && (
                  <button
                    type="button"
                    className="btn btn-xs btn-ghost a2a-alias-edit-btn"
                    title="设置本地别名（仅本机展示，不发给对方）"
                    onClick={() => {
                      setHeaderAliasDraft(String(activeThread.peer_alias || ""));
                      setEditingHeaderAlias(true);
                    }}
                  >
                    ✎
                  </button>
                )}
              </>
            )}
            <span className="a2a-hop-pill" title="该线程消息总数">
              共 {activeThread.message_count || (activeThread.messages || []).length} 条
            </span>
            {activeThread.last_auto_hops > 0 && (
              <span className="a2a-hop-pill" title="连续自动回复轮次 / 防循环上限（真人介入自动清零）">
                ⚡ 自动 {activeThread.last_auto_hops}/{activeThread.max_hops}
              </span>
            )}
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
            const peerAsst = String(
              (isOut ? env.meta?.recipient_assistant_name : env.meta?.assistant_name) ||
                activeThread.peer_assistant_name ||
                ""
            ).trim();
            const peerDisplay = peerAsst ? `${peerAsst}（${peerName}）` : `${peerName}助理`;
            const senderLabel = isOut
              ? m.source === "auto_assistant"
                ? `⚡ ${assistantLabel} 自动 → ${peerDisplay}`
                : `✨ ${assistantLabel} → ${peerDisplay}`
              : `📩 ${peerDisplay} → ${assistantLabel}`;
            const bodyText = getUnifiedBody(m);
            const summaryText = getPrimarySummary(m, bodyText);
            const canExpandRaw = hasExpandableRawBody(summaryText, bodyText);
            const isRawExpanded = Boolean(expandedBodyIds[m.id]);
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

                <div className="a2a-msg-brief">{summaryText}</div>

                {renderAttachmentStrip(m.attachments)}

                {canExpandRaw && (
                  <div className="a2a-raw-wrap">
                    <button
                      type="button"
                      className="a2a-raw-toggle"
                      onClick={() => toggleRawBody(m.id)}
                    >
                      {isRawExpanded
                        ? "▾ 收起助理原始正文"
                        : `▸ 展开助理原始正文（${bodyText.length} 字）`}
                    </button>
                    {isRawExpanded && (
                      <div
                        className="a2a-msg-body a2a-raw-body md-body"
                        dangerouslySetInnerHTML={{ __html: renderMarkdown(bodyText) }}
                      />
                    )}
                  </div>
                )}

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
          {replyAttachments.length > 0 && (
            <div className="a2a-staged-row">
              {replyAttachments.map((a) => (
                <span key={a.id} className="a2a-staged-chip">
                  <span>📎 {a.name} ({fmtBytes(a.size)})</span>
                  <button
                    type="button"
                    className="a2a-staged-rm"
                    onClick={() => setReplyAttachments((prev) => prev.filter((x) => x.id !== a.id))}
                    aria-label="移除附件"
                  >
                    ✕
                  </button>
                </span>
              ))}
            </div>
          )}
          <div className="a2a-reply-bar">
            <input
              ref={replyFileRef}
              type="file"
              multiple
              style={{ display: "none" }}
              onChange={(e) => {
                stageSelectedFiles(e.target.files, replyAttachments, setReplyAttachments);
                e.target.value = "";
              }}
            />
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
              placeholder={`指示${assistantLabel}如何回复 ${peerName} 助理…（Ctrl+Enter 发送）`}
            />
            <div className="a2a-reply-bar-acts">
              <button
                type="button"
                className="btn btn-xs btn-ghost"
                disabled={uploadingAtt || !a2aState?.configured}
                onClick={() => replyFileRef.current?.click()}
                title="附带文件（图片/patch/PDF，单文件 ≤ 8MB）"
              >
                {uploadingAtt ? "…" : "📎"}
              </button>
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
                disabled={sending || uploadingAtt || !a2aState?.configured}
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
            {browserNotifPerm !== "unsupported" && onRequestBrowserNotif && (
              <button
                type="button"
                className={`a2a-expect-pill ${
                  browserNotifPerm === "granted" && browserNotifEnabled ? "is-on" : ""
                }`}
                onClick={onRequestBrowserNotif}
                title={
                  browserNotifPerm === "granted"
                    ? browserNotifEnabled
                      ? "当前：浏览器桌面通知已开启（点击关闭）"
                      : "当前：浏览器桌面通知已关闭（点击开启）"
                    : browserNotifPerm === "denied"
                    ? "浏览器通知已被站点拦截，请在地址栏权限中放行"
                    : "开启浏览器系统通知，来新邮件时弹出桌面提醒"
                }
              >
                {browserNotifPerm === "granted"
                  ? browserNotifEnabled
                    ? "🔔 通知已开"
                    : "🔕 通知已关"
                  : browserNotifPerm === "denied"
                  ? "🚫 通知被拒"
                  : "🔔 开启通知"}
              </button>
            )}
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
                    {peers.map((p) => {
                      const palias = contactAliasMap.get(String(p.node_id || "").toLowerCase());
                      return (
                        <button
                          key={p.node_id}
                          type="button"
                          className={`btn btn-xs ${newTo === p.node_id ? "btn-primary" : "btn-ghost"}`}
                          onClick={() => setNewTo(p.node_id)}
                          title={p.address || p.node_id}
                        >
                          <span className={`a2a-online-dot ${p.online ? "is-online" : ""}`} />
                          {palias ? `${palias} (${p.node_id})` : p.node_id}
                        </button>
                      );
                    })}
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

              <div>
                <input
                  ref={composeFileRef}
                  type="file"
                  multiple
                  style={{ display: "none" }}
                  onChange={(e) => {
                    stageSelectedFiles(e.target.files, newAttachments, setNewAttachments);
                    e.target.value = "";
                  }}
                />
                {newAttachments.length > 0 && (
                  <div className="a2a-staged-row" style={{ marginBottom: 8 }}>
                    {newAttachments.map((a) => (
                      <span key={a.id} className="a2a-staged-chip">
                        <span>📎 {a.name} ({fmtBytes(a.size)})</span>
                        <button
                          type="button"
                          className="a2a-staged-rm"
                          onClick={() => setNewAttachments((prev) => prev.filter((x) => x.id !== a.id))}
                          aria-label="移除附件"
                        >
                          ✕
                        </button>
                      </span>
                    ))}
                  </div>
                )}
              </div>

              <div className="a2a-reply-foot">
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <button
                    type="button"
                    className="btn btn-xs btn-ghost"
                    disabled={uploadingAtt || !a2aState?.configured}
                    onClick={() => composeFileRef.current?.click()}
                  >
                    {uploadingAtt ? "上传中…" : "📎 附带文件"}
                  </button>
                  {newKind !== "notify" && (
                    <button
                      type="button"
                      className={`a2a-expect-pill ${newExpectReply ? "is-on" : ""}`}
                      aria-pressed={newExpectReply}
                      onClick={() => setNewExpectReply((v) => !v)}
                    >
                      {newExpectReply ? "● 期待对方助理回复" : "○ 期待对方助理回复"}
                    </button>
                  )}
                </div>
                <button
                  type="submit"
                  className="btn btn-sm btn-primary"
                  disabled={sending || uploadingAtt || !a2aState?.configured}
                >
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
                  const currentAlias = Object.prototype.hasOwnProperty.call(aliasDrafts, ck)
                    ? aliasDrafts[ck]
                    : c.alias || "";
                  const aliasDirty = currentAlias.trim() !== String(c.alias || "").trim();
                  return (
                    <div key={ck} className="a2a-contact-card">
                      <div className="a2a-contact-head">
                        <div style={{ minWidth: 0 }}>
                          <div className="a2a-contact-name">
                            {c.alias ? (
                              <>
                                {c.alias} <span className="a2a-sub-hint mono">({c.address || c.node_id})</span>
                              </>
                            ) : (
                              c.address || c.node_id
                            )}
                          </div>
                          <div className="a2a-sub-hint">
                            {c.assistant_name ? `助理：${c.assistant_name} · ` : ""}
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

                      <div className="a2a-alias-row">
                        <span className="a2a-sub-hint" style={{ flexShrink: 0 }}>🏷️ 本地别名</span>
                        <input
                          type="text"
                          maxLength={48}
                          value={currentAlias}
                          onChange={(e) => setAliasDrafts((prev) => ({ ...prev, [ck]: e.target.value }))}
                          onKeyDown={(e) => {
                            if (e.key === "Enter" && aliasDirty) {
                              e.preventDefault();
                              handleSaveAlias(ck, currentAlias);
                            }
                          }}
                          placeholder={`仅本机显示的称呼（如：伟轩），留空显示 ${c.node_id}`}
                        />
                        <button
                          type="button"
                          className={`btn btn-xs ${aliasDirty ? "btn-primary" : "btn-ghost"}`}
                          disabled={updatingContact === ck || !aliasDirty}
                          onClick={() => handleSaveAlias(ck, currentAlias)}
                        >
                          {aliasDirty ? "保存" : "✓"}
                        </button>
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
                  const summaryText = getPrimarySummary(item, bodyText);
                  const canExpand = hasExpandableRawBody(summaryText, bodyText);
                  const expanded = Boolean(expandedBodyIds[item.id]);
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
                      <div className="a2a-msg-brief">{summaryText}</div>
                      {canExpand && (
                        <div className="a2a-raw-wrap">
                          <button type="button" className="a2a-raw-toggle" onClick={() => toggleRawBody(item.id)}>
                            {expanded ? "▾ 收起助理原始正文" : `▸ 展开助理原始正文（${bodyText.length} 字）`}
                          </button>
                          {expanded && (
                            <div
                              className="a2a-msg-body a2a-raw-body md-body"
                              dangerouslySetInnerHTML={{ __html: renderMarkdown(bodyText) }}
                            />
                          )}
                        </div>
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
