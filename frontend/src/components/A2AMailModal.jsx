import React, { useEffect, useMemo, useRef, useState } from "react";
import { api, appUrl, fmtRelative, getBrandAssets } from "../api";
import { useBackdropClose } from "../hooks/useBackdropClose";
import { useIsMobile } from "../hooks/useMediaQuery";
import { tr as trStatic, useI18n } from "../i18n";
import { renderMarkdown } from "../markdown";

const MODE_LABELS = {
  manual: { zh: "先审后发（默认）", en: "Review First (Default)" },
  auto_readonly: { zh: "允许自动回复", en: "Allow Auto-Reply" },
  blocked: { zh: "拉黑拒收", en: "Blocked" },
};

const KIND_LABELS = {
  request: { zh: "请求", en: "Request" },
  reply: { zh: "回复", en: "Reply" },
  notify: { zh: "通知", en: "Notify" },
  ack: { zh: "回执", en: "Ack" },
  error: { zh: "错误", en: "Error" },
};

const STATUS_BADGE_LABELS = {
  need_human: { zh: "需主人确认", en: "Needs Approval" },
  deferred: { zh: "延后处理", en: "Deferred" },
  declined: { zh: "已婉拒", en: "Declined" },
};

const ACTIVITY_META = {
  auto_replied: { zh: "⚡ 自动回复", en: "⚡ Auto-Replied", color: "var(--jade)" },
  policy_held: { zh: "🛡️ 放行拦截", en: "🛡️ Held by Policy", color: "var(--coral)" },
  handoff: { zh: "✨ 转交助理", en: "✨ Handed Off", color: "var(--indigo)" },
  sent: { zh: "📤 已发邮件", en: "📤 Sent", color: "var(--amber)" },
  drafted: { zh: "📝 助理拟稿", en: "📝 Drafted", color: "var(--indigo)" },
  received: { zh: "📥 收到来信", en: "📥 Received", color: "var(--text)" },
  blocked: { zh: "🚫 已拦截", en: "🚫 Blocked", color: "var(--text-muted)" },
  error: { zh: "⚠️ 异常", en: "⚠️ Error", color: "var(--coral)" },
};

const ALLOW_RULE_PRESETS = [
  {
    key: "greet",
    labelZh: "仅问候与确认收到",
    labelEn: "Greetings & Ack Only",
    textZh: "仅允许礼貌打招呼和确认收到；其他所有具体问题、邀约、询问进展一律拦截转我处理。",
    textEn:
      "Only allow polite greetings and acknowledgments; hold all specific questions, invitations, or progress inquiries for my review.",
  },
  {
    key: "public",
    labelZh: "仅同步公开进度",
    labelEn: "Public Progress Only",
    textZh:
      "仅允许讨论或同步一般性项目公开进度与技术问答；严禁透露隐私、密钥、文件路径、客户信息或替我承诺时间。",
    textEn:
      "Only allow discussing general public project progress and technical Q&A; never disclose private info, keys, file paths, client data, or make schedule commitments.",
  },
  {
    key: "own_nodes",
    labelZh: "本人多机协作",
    labelEn: "My Own Nodes",
    textZh:
      "这是我自己的另一台机器，允许同步任务状态与普通汇报；严禁执行危险操作、修改代码或泄露凭据。",
    textEn:
      "This is another machine of mine; allow syncing task status and routine reports, but never run dangerous commands, edit code, or leak credentials.",
  },
];

const ACTOR_LABELS = {
  auto_assistant: { zh: "⚡ 助理自动执行", en: "⚡ Auto-Assistant" },
  assistant_ctl: { zh: "✨ 助理代发", en: "✨ Assistant Sent" },
  user: { zh: "👤 主人指示", en: "👤 Owner Instruction" },
  peer: { zh: "📨 对方助理来信", en: "📨 Peer Assistant" },
  system: { zh: "⚙️ 协议系统", en: "⚙️ Protocol System" },
};

const MAX_ATTACHMENT_BYTES = 8 * 1024 * 1024;
const MAX_ATTACHMENTS_PER_MAIL = 5;

function shortPeerName(addr) {
  const s = String(addr || "").trim();
  return s.split("@")[0] || s || trStatic("外部节点", "External Node");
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
  if (!body) return trStatic("（空内容）", "(Empty)");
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
  const { tr } = useI18n();
  const isCompact = useIsMobile(720);
  const brand = getBrandAssets(undercover, brandConfig);
  const assistantLabel = undercover || !brand?.name || brand.name === "Swarmunity" ? tr("助理", "Assistant") : brand.name;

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
  const threadListRef = useRef(null);
  const msgScrollRef = useRef(null);
  const prevOpenRef = useRef(false);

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
    const justOpened = open && !prevOpenRef.current;
    prevOpenRef.current = open;
    if (!open) return;
    if (initialThreadId) {
      setSelectedThreadId(initialThreadId);
      setTab("inbox");
      setMobileDetailOpen(Boolean(isCompact));
    } else if (justOpened) {
      // Always start on Inbox -> newest thread at the very top when opening Mail fresh
      setTab("inbox");
      setSelectedThreadId("");
      setMobileDetailOpen(false);
      requestAnimationFrame(() => {
        if (threadListRef.current) threadListRef.current.scrollTop = 0;
      });
    }
    if (justOpened) {
      setSearchQuery("");
      onRefreshA2A?.();
      setPeersLoading(true);
      api("/api/a2a/peers")
        .then((d) => setPeers(d.peers || []))
        .catch(() => setPeers([]))
        .finally(() => setPeersLoading(false));
    }
  }, [open, initialThreadId, isCompact, onRefreshA2A]);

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

  // Auto-scroll message list to the newest message cleanly (showing its top if tall, or bottom if it fits)
  const activeMsgCount = activeThread?.messages?.length || 0;
  useEffect(() => {
    if (!open || tab !== "inbox" || !activeThread) return;
    if (isCompact && !mobileDetailOpen) return;
    const el = msgScrollRef.current;
    if (!el) return;
    requestAnimationFrame(() => {
      const cards = el.querySelectorAll(".a2a-msg-card");
      const lastCard = cards.length > 0 ? cards[cards.length - 1] : null;
      if (lastCard && lastCard.offsetHeight > el.clientHeight - 24) {
        el.scrollTop = Math.max(0, lastCard.offsetTop - 12);
      } else {
        el.scrollTop = el.scrollHeight;
      }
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
      toast?.(
        res.pulled > 0
          ? tr(`✉️ 已拉取 ${res.pulled} 封新邮件`, `✉️ Pulled ${res.pulled} new message(s)`)
          : tr("已与中继同步，暂无新邮件", "Synced with relay — no new messages")
      );
    } catch (err) {
      toast?.(tr(`同步失败：${err.message}`, `Sync failed: ${err.message}`), "error");
    } finally {
      setSyncing(false);
    }
  };

  const stageSelectedFiles = async (fileList, currentList, setList) => {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    if (currentList.length + files.length > MAX_ATTACHMENTS_PER_MAIL) {
      toast?.(
        tr(
          `单封邮件最多附带 ${MAX_ATTACHMENTS_PER_MAIL} 个文件`,
          `Up to ${MAX_ATTACHMENTS_PER_MAIL} files per message`
        ),
        "warn"
      );
      return;
    }
    setUploadingAtt(true);
    try {
      const added = [];
      for (const f of files) {
        if (f.size > MAX_ATTACHMENT_BYTES) {
          toast?.(
            tr(`「${f.name}」超过 8MB 上限，已跳过`, `"${f.name}" exceeds the 8MB limit and was skipped`),
            "warn"
          );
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
          throw new Error(errData.detail || tr(`上传失败 (${res.status})`, `Upload failed (${res.status})`));
        }
        const data = await res.json();
        if (data?.attachment) added.push(data.attachment);
      }
      if (added.length) {
        setList((prev) => [...prev, ...added].slice(0, MAX_ATTACHMENTS_PER_MAIL));
        toast?.(tr(`📎 已添加 ${added.length} 个附件`, `📎 Added ${added.length} attachment(s)`));
      }
    } catch (err) {
      toast?.(tr(`添加附件失败：${err.message}`, `Failed to add attachment: ${err.message}`), "error");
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
                title={tr(`${att.name} (${fmtBytes(att.size)}) — 点击查看大图`, `${att.name} (${fmtBytes(att.size)}) — Click to view full image`)}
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
              title={tr(`下载 ${att.name} (${fmtBytes(att.size)})`, `Download ${att.name} (${fmtBytes(att.size)})`)}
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
      toast?.(tr("请填写或选择收件人节点 ID", "Please enter or select a recipient node ID"), "warn");
      return;
    }
    if (!newInstruction.trim()) {
      toast?.(
        tr(`请告诉${assistantLabel}要跟对方助理沟通什么`, `Please tell ${assistantLabel} what to communicate to the peer assistant`),
        "warn"
      );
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
      toast?.(tr(`✨ 已交代${assistantLabel}发信，正在打开对话…`, `✨ Instructed ${assistantLabel} to send — opening chat…`));
      onHandoffToAssistant?.(res.chat);
    } catch (err) {
      toast?.(tr(`下达指示失败：${err.message}`, `Failed to send instruction: ${err.message}`), "error");
    } finally {
      sendingRef.current = false;
      setSending(false);
    }
  };

  const handleInstructReply = async (e) => {
    e?.preventDefault?.();
    if (sendingRef.current || !activeThread) return;
    if (!replyInstruction.trim()) {
      toast?.(
        tr(`请告诉${assistantLabel}要怎么回复对方助理`, `Please tell ${assistantLabel} how to reply to the peer assistant`),
        "warn"
      );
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
      toast?.(tr(`✨ 已交代${assistantLabel}回复，正在打开对话…`, `✨ Instructed ${assistantLabel} to reply — opening chat…`));
      onHandoffToAssistant?.(res.chat);
    } catch (err) {
      toast?.(tr(`下达回复指示失败：${err.message}`, `Failed to send reply instruction: ${err.message}`), "error");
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
      toast?.(tr(`✨ 已转交${assistantLabel}处理，正在打开对话窗口…`, `✨ Handed off to ${assistantLabel} — opening chat…`));
      onHandoffToAssistant?.(res.chat);
    } catch (err) {
      toast?.(tr(`转助理失败：${err.message}`, `Handoff failed: ${err.message}`), "error");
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
      const modeEntry = MODE_LABELS[replyMode];
      const modeName = modeEntry ? tr(modeEntry.zh, modeEntry.en) : replyMode;
      toast?.(tr(`已更新 ${contactKey} 策略为：${modeName}`, `Updated policy for ${contactKey}: ${modeName}`));
    } catch (err) {
      toast?.(tr(`更新失败：${err.message}`, `Update failed: ${err.message}`), "error");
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
      toast?.(tr(`🛡️ 已保存 ${contactKey} 的自动放行标准`, `🛡️ Saved auto-reply rule for ${contactKey}`));
    } catch (err) {
      toast?.(tr(`保存放行标准失败：${err.message}`, `Failed to save rule: ${err.message}`), "error");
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
      toast?.(
        clean
          ? tr(`🏷️ 已将 ${contactKey} 备注为「${clean}」`, `🏷️ Set local alias for ${contactKey} to "${clean}"`)
          : tr(`已清除 ${contactKey} 的本地别名`, `Cleared local alias for ${contactKey}`)
      );
    } catch (err) {
      toast?.(tr(`保存别名失败：${err.message}`, `Failed to save alias: ${err.message}`), "error");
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
        {tr("信箱", "Inbox")}
        {a2aState?.unread_count > 0 ? <span className="a2a-tab-badge">{a2aState.unread_count}</span> : null}
      </button>
      <button type="button" className={`a2a-tab ${tab === "contacts" ? "active" : ""}`} onClick={() => setTab("contacts")}>
        {tr(`联系人 (${contacts.length})`, `Contacts (${contacts.length})`)}
      </button>
      <button type="button" className={`a2a-tab ${tab === "activity" ? "active" : ""}`} onClick={() => setTab("activity")}>
        {tr(`记录 (${activityLog.length})`, `Activity (${activityLog.length})`)}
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
            placeholder={tr("筛选主题或节点…", "Filter by topic or node…")}
          />
        </div>
      )}
      <div className="a2a-thread-list" ref={threadListRef}>
        {filteredThreads.length === 0 ? (
          <div className="a2a-sub-hint" style={{ padding: "18px 8px", textAlign: "center" }}>
            {tr("没有匹配的站内信", "No matching messages")}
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
                <div className="a2a-thread-title">{t.last_preview || tr("（无摘要）", "(No summary)")}</div>
                <div className="a2a-thread-meta">
                  <span className="a2a-thread-peer-sub">
                    {online !== undefined && (
                      <span
                        className={`a2a-online-dot ${online ? "is-online" : ""}`}
                        title={online ? tr("对方在线", "Peer online") : tr("对方离线", "Peer offline")}
                      />
                    )}
                    <span className="a2a-thread-peer-name" title={t.peer_address || t.peer_key}>
                      {t.peer_alias || t.peer_key}
                    </span>
                    <span>{tr(`· ${t.message_count} 条`, `· ${t.message_count}`)}</span>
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
                {tr("← 返回", "← Back")}
              </button>
            )}
            {peerOnline !== undefined && (
              <span
                className={`a2a-online-dot ${peerOnline ? "is-online" : ""}`}
                title={peerOnline ? tr("对方在线", "Peer online") : tr("对方离线", "Peer offline")}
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
                  placeholder={tr(`给 ${peerShort} 起个别名（留空恢复）`, `Set alias for ${peerShort} (empty to reset)`)}
                />
                <button
                  type="submit"
                  className="btn btn-xs btn-primary"
                  disabled={updatingContact === activeThread.contact.contact_key}
                >
                  {tr("保存", "Save")}
                </button>
                <button
                  type="button"
                  className="btn btn-xs btn-ghost"
                  onClick={() => setEditingHeaderAlias(false)}
                >
                  {tr("取消", "Cancel")}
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
                    title={tr("设置本地别名（仅本机展示，不发给对方）", "Set local alias (shown locally only, never sent to peer)")}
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
            <span className="a2a-hop-pill" title={tr("该线程消息总数", "Total messages in this thread")}>
              {tr(
                `共 ${activeThread.message_count || (activeThread.messages || []).length} 条`,
                `${activeThread.message_count || (activeThread.messages || []).length} msgs`
              )}
            </span>
            {activeThread.last_auto_hops > 0 && (
              <span
                className="a2a-hop-pill"
                title={tr(
                  "连续自动回复轮次 / 防循环上限（真人介入自动清零）",
                  "Consecutive auto-reply turns / loop limit (resets when a human replies)"
                )}
              >
                {tr(
                  `⚡ 自动 ${activeThread.last_auto_hops}/${activeThread.max_hops}`,
                  `⚡ Auto ${activeThread.last_auto_hops}/${activeThread.max_hops}`
                )}
              </span>
            )}
          </div>
          {activeThread.contact ? (
            <label className="a2a-policy-inline">
              <span>{tr("策略", "Policy")}</span>
              <select
                value={activeThread.contact.reply_mode}
                disabled={updatingContact === activeThread.contact.contact_key}
                onChange={(e) => handleChangeContactMode(activeThread.contact.contact_key, e.target.value)}
              >
                <option value="manual">{tr("先审后发", "Review First")}</option>
                <option value="auto_readonly">{tr("允许自动回复", "Allow Auto-Reply")}</option>
                <option value="blocked">{tr("拉黑拒收", "Blocked")}</option>
              </select>
            </label>
          ) : (
            <span className="a2a-sub-hint">{tr("收到回信后可配自动回复", "Auto-reply available once peer replies")}</span>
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
            const peerDisplay = peerAsst
              ? tr(`${peerAsst}（${peerName}）`, `${peerAsst} (${peerName})`)
              : tr(`${peerName}助理`, `${peerName}'s Assistant`);
            const senderLabel = isOut
              ? m.source === "auto_assistant"
                ? tr(`⚡ ${assistantLabel} 自动 → ${peerDisplay}`, `⚡ ${assistantLabel} (Auto) → ${peerDisplay}`)
                : `✨ ${assistantLabel} → ${peerDisplay}`
              : `📩 ${peerDisplay} → ${assistantLabel}`;
            const bodyText = getUnifiedBody(m);
            const summaryText = getPrimarySummary(m, bodyText);
            const canExpandRaw = hasExpandableRawBody(summaryText, bodyText);
            const isRawExpanded = Boolean(expandedBodyIds[m.id]);
            const showKindChip = env.kind && env.kind !== "reply" && env.kind !== "request";
            const kindEntry = KIND_LABELS[env.kind];
            const statusEntry = env.meta?.status ? STATUS_BADGE_LABELS[env.meta.status] : null;
            const statusLabel = statusEntry ? tr(statusEntry.zh, statusEntry.en) : "";

            return (
              <div key={m.id} className={`a2a-msg-card ${isOut ? "is-out" : "is-in"}`}>
                <div className="a2a-msg-meta">
                  <div className="a2a-msg-badges">
                    <strong>{senderLabel}</strong>
                    {showKindChip && <span className="tag-chip">{kindEntry ? tr(kindEntry.zh, kindEntry.en) : env.kind}</span>}
                    {statusLabel && <span className="tag-chip">{statusLabel}</span>}
                    {m.local_status === "policy_held" && (
                      <span className="tag-chip" style={{ color: "var(--coral)" }}>
                        {tr("🛡️ 放行拦截", "🛡️ Held by Policy")}
                      </span>
                    )}
                    {m.local_status === "handed_off" && (
                      <span className="tag-chip" style={{ color: "var(--indigo)" }}>
                        {tr(`✨ 已转${assistantLabel}`, `✨ Sent to ${assistantLabel}`)}
                      </span>
                    )}
                    {m.local_status === "blocked" && <span className="tag-chip">{tr("🚫 已拦截", "🚫 Blocked")}</span>}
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
                        ? tr("▾ 收起助理原始正文", "▾ Hide raw assistant body")
                        : tr(`▸ 展开助理原始正文（${bodyText.length} 字）`, `▸ Expand raw assistant body (${bodyText.length} chars)`)}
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
                      {handoffMsgId === m.id ? tr("收起", "Collapse") : tr(`✨ 转给${assistantLabel}处理`, `✨ Hand off to ${assistantLabel}`)}
                    </button>
                  </div>
                )}

                {handoffMsgId === m.id && (
                  <div className="a2a-handoff-box">
                    <div className="a2a-sub-hint">
                      {tr(
                        `交代${assistantLabel}怎么处理这封来信（留空则默认查核后汇报或处理）：`,
                        `Tell ${assistantLabel} how to handle this message (leave blank to inspect and report back):`
                      )}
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
                      placeholder={tr(
                        "例如：查一下 xx 会话进展再礼貌回对方 / 先查完给我汇报",
                        "e.g., Check session xx progress and reply politely / Inspect first and report to me"
                      )}
                    />
                    <div className="a2a-handoff-acts">
                      <button
                        type="button"
                        className="btn btn-xs btn-ghost"
                        disabled={handingOff}
                        onClick={() => setHandoffMsgId("")}
                      >
                        {tr("取消", "Cancel")}
                      </button>
                      <button
                        type="button"
                        className="btn btn-xs btn-primary"
                        disabled={handingOff}
                        onClick={() => handleHandoffToAssistant(m.id)}
                      >
                        {handingOff ? tr("转交中…", "Handing off…") : tr(`✨ 转给${assistantLabel}`, `✨ Send to ${assistantLabel}`)}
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
                    aria-label={tr("移除附件", "Remove attachment")}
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
              placeholder={tr(
                `指示${assistantLabel}如何回复 ${peerName} 助理…（Ctrl+Enter 发送）`,
                `Instruct ${assistantLabel} how to reply to ${peerName}'s assistant… (Ctrl+Enter to send)`
              )}
            />
            <div className="a2a-reply-bar-acts">
              <button
                type="button"
                className="btn btn-xs btn-ghost"
                disabled={uploadingAtt || !a2aState?.configured}
                onClick={() => replyFileRef.current?.click()}
                title={tr("附带文件（图片/patch/PDF，单文件 ≤ 8MB）", "Attach files (images/patches/PDF, ≤ 8MB each)")}
              >
                {uploadingAtt ? "…" : "📎"}
              </button>
              <button
                type="button"
                className={`a2a-expect-pill ${replyExpectReply ? "is-on" : ""}`}
                aria-pressed={replyExpectReply}
                onClick={() => setReplyExpectReply((v) => !v)}
                title={tr("切换是否期待对方助理继续回复", "Toggle whether you expect the peer assistant to reply")}
              >
                {replyExpectReply ? tr("● 等回复", "● Expect Reply") : tr("○ 等回复", "○ Expect Reply")}
              </button>
              <button
                type="submit"
                className="btn btn-sm btn-primary"
                disabled={sending || uploadingAtt || !a2aState?.configured}
              >
                {sending ? tr("转交中…", "Sending…") : tr(`✨ 让${assistantLabel}回复`, `✨ Reply via ${assistantLabel}`)}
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
            <h3>{tr("✉️ 站内信", "✉️ Agent Mail")}</h3>
            {a2aState?.self_node ? (
              <span className="tag-chip mono a2a-self-pill">{a2aState.self_node}</span>
            ) : (
              <span className="tag-chip">{tr("未配置中继", "Relay not configured")}</span>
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
                      ? tr("当前：浏览器桌面通知已开启（点击关闭）", "Desktop notifications enabled (click to disable)")
                      : tr("当前：浏览器桌面通知已关闭（点击开启）", "Desktop notifications disabled (click to enable)")
                    : browserNotifPerm === "denied"
                    ? tr("浏览器通知已被站点拦截，请在地址栏权限中放行", "Browser notifications are blocked — allow them in site permissions")
                    : tr("开启浏览器系统通知，来新邮件时弹出桌面提醒", "Enable browser desktop notifications for incoming mail")
                }
              >
                {browserNotifPerm === "granted"
                  ? browserNotifEnabled
                    ? tr("🔔 通知已开", "🔔 Notif On")
                    : tr("🔕 通知已关", "🔕 Notif Off")
                  : browserNotifPerm === "denied"
                  ? tr("🚫 通知被拒", "🚫 Blocked")
                  : tr("🔔 开启通知", "🔔 Notify")}
              </button>
            )}
            <button
              type="button"
              className="btn btn-xs btn-ghost"
              disabled={syncing}
              onClick={handleSync}
              title={tr("与中继同步信箱", "Sync mailbox with relay")}
            >
              {syncing ? "…" : tr("🔄 同步", "🔄 Sync")}
            </button>
            <button
              type="button"
              className={`btn btn-xs ${tab === "compose" ? "btn-accent" : "btn-primary"}`}
              onClick={() => setTab((cur) => (cur === "compose" ? "inbox" : "compose"))}
            >
              {tab === "compose" ? tr("← 回信箱", "← Inbox") : tr("✨ 新邮件", "✨ Compose")}
            </button>
            <button type="button" className="btn btn-xs btn-icon" onClick={onClose} aria-label={tr("关闭", "Close")}>
              ✕
            </button>
          </div>
        </div>

        {isCompact && renderTabs("is-mobile")}

        <div className={`modal-body a2a-body ${isInboxSplit ? "is-split" : ""}`}>
          {!a2aState?.configured && (
            <div className="a2a-warn-banner">
              {tr("当前节点尚未配置 ", "This node has not configured ")}
              <code>relay.json</code>
              {tr("，配置公网中继后即可与其他节点助理互通。", ". Configure a relay server to exchange messages with peer assistants.")}
            </div>
          )}

          {tab === "inbox" && (
            threads.length === 0 ? (
              <div className="a2a-empty-box">
                <div className="a2a-empty-text">
                  {tr(
                    `信箱还是空的。可以随时吩咐${assistantLabel}给同中继上的其他节点助理发一封信。`,
                    `Your mailbox is empty. Tell ${assistantLabel} to message another node's assistant on the same relay anytime.`
                  )}
                </div>
                <button type="button" className="btn btn-sm btn-primary" onClick={() => setTab("compose")}>
                  {tr(`✨ 指示${assistantLabel}发信`, `✨ Instruct ${assistantLabel} to Send`)}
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
                {tr(
                  `只需用自然语言交代意图，${assistantLabel}会结合本机实情直接拟定并发送给对方助理，无需手工拆写格式。`,
                  `Just describe your intent in plain language — ${assistantLabel} will draft and send the message using local context automatically.`
                )}
              </div>
              <div>
                <label className="field-label">{tr("目标节点", "Recipient Node")}</label>
                <div className="a2a-compose-to-row">
                  <input
                    type="text"
                    value={newTo}
                    onChange={(e) => setNewTo(e.target.value)}
                    placeholder={tr("输入目标 node_id（如 zassist、mike）", "Enter target node_id (e.g., zassist, mike)")}
                  />
                  <select value={newKind} onChange={(e) => setNewKind(e.target.value)}>
                    <option value="request">{tr("请求", "Request")}</option>
                    <option value="notify">{tr("通知", "Notify")}</option>
                  </select>
                </div>
                {peersLoading ? (
                  <div className="a2a-sub-hint" style={{ marginTop: 6 }}>
                    {tr("正在查询同中继节点…", "Checking nodes on the same relay…")}
                  </div>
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
                <label className="field-label">
                  {tr(`给${assistantLabel}的发信指示`, `Instruction for ${assistantLabel}`)}
                </label>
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
                  placeholder={tr(
                    `例如：跟 ${newTo.trim() || "对方"} 助理打个招呼，顺便问下他们那边的 macOS 复测结果怎么样了`,
                    `e.g., Say hi to ${newTo.trim() || "the peer"}'s assistant and ask how their macOS retest went`
                  )}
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
                          aria-label={tr("移除附件", "Remove attachment")}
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
                    {uploadingAtt ? tr("上传中…", "Uploading…") : tr("📎 附带文件", "📎 Attach Files")}
                  </button>
                  {newKind !== "notify" && (
                    <button
                      type="button"
                      className={`a2a-expect-pill ${newExpectReply ? "is-on" : ""}`}
                      aria-pressed={newExpectReply}
                      onClick={() => setNewExpectReply((v) => !v)}
                    >
                      {newExpectReply
                        ? tr("● 期待对方助理回复", "● Expect Peer Reply")
                        : tr("○ 期待对方助理回复", "○ Expect Peer Reply")}
                    </button>
                  )}
                </div>
                <button
                  type="submit"
                  className="btn btn-sm btn-primary"
                  disabled={sending || uploadingAtt || !a2aState?.configured}
                >
                  {sending ? tr("转交中…", "Sending…") : tr(`✨ 交给${assistantLabel}发信`, `✨ Send via ${assistantLabel}`)}
                </button>
              </div>
            </form>
          )}

          {tab === "contacts" && (
            <div className="a2a-list-stack">
              <div className="a2a-sub-hint">
                {tr(
                  "仅收到过对方来信的节点才会成为联系人，默认均为「先审后发」。切为「允许自动回复」后，助理仅在满足下方放行标准时自动代回（绝不改本地文件或执行命令），不满足则静默拦截转你处理。",
                  "Only nodes you have received mail from appear as contacts, defaulting to \"Review First\". When set to \"Allow Auto-Reply\", the assistant only auto-replies if the allow-rule below is met (never modifying local files or running commands); otherwise it holds the message for you."
                )}
              </div>
              {contacts.length === 0 ? (
                <div className="a2a-empty-box">
                  {tr("还没有收到过其他节点的来信。", "No messages received from other nodes yet.")}
                </div>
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
                            {c.assistant_name ? tr(`助理：${c.assistant_name} · `, `Assistant: ${c.assistant_name} · `) : ""}
                            {tr(`收信 ${c.received_count || 1} 封`, `${c.received_count || 1} received`)} ·{" "}
                            {c.last_seen_at ? fmtRelative(c.last_seen_at) : "—"}
                          </div>
                        </div>
                        <select
                          value={c.reply_mode}
                          disabled={updatingContact === ck}
                          onChange={(e) => handleChangeContactMode(ck, e.target.value)}
                        >
                          <option value="manual">{tr("先审后发", "Review First")}</option>
                          <option value="auto_readonly">{tr("允许自动回复", "Allow Auto-Reply")}</option>
                          <option value="blocked">{tr("拉黑拒收", "Blocked")}</option>
                        </select>
                      </div>

                      <div className="a2a-alias-row">
                        <span className="a2a-sub-hint" style={{ flexShrink: 0 }}>
                          {tr("🏷️ 本地别名", "🏷️ Local Alias")}
                        </span>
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
                          placeholder={tr(
                            `仅本机显示的称呼（如：伟轩），留空显示 ${c.node_id}`,
                            `Local display name (e.g., Alex), empty shows ${c.node_id}`
                          )}
                        />
                        <button
                          type="button"
                          className={`btn btn-xs ${aliasDirty ? "btn-primary" : "btn-ghost"}`}
                          disabled={updatingContact === ck || !aliasDirty}
                          onClick={() => handleSaveAlias(ck, currentAlias)}
                        >
                          {aliasDirty ? tr("保存", "Save") : "✓"}
                        </button>
                      </div>

                      {c.reply_mode !== "blocked" && (
                        <div className="a2a-rule-box">
                          <div className="a2a-rule-head">
                            <span>{tr("🛡️ 放行标准", "🛡️ Auto-Reply Rule")}</span>
                            <div className="a2a-preset-row">
                              {ALLOW_RULE_PRESETS.map((pr) => (
                                <button
                                  key={pr.key}
                                  type="button"
                                  className="btn btn-xs btn-ghost"
                                  onClick={() => setRuleDrafts((prev) => ({ ...prev, [ck]: tr(pr.textZh, pr.textEn) }))}
                                >
                                  + {tr(pr.labelZh, pr.labelEn)}
                                </button>
                              ))}
                            </div>
                          </div>
                          <textarea
                            rows={2}
                            value={currentRule}
                            onChange={(e) => setRuleDrafts((prev) => ({ ...prev, [ck]: e.target.value }))}
                            placeholder={tr(
                              "留空用默认保守标准（仅问候/确认收到，其余转人工）",
                              "Leave empty for strict default (greetings & acks only; escalate everything else)"
                            )}
                          />
                          <div className="a2a-handoff-acts">
                            <button
                              type="button"
                              className={`btn btn-xs ${dirty ? "btn-primary" : "btn-ghost"}`}
                              disabled={updatingContact === ck || !dirty}
                              onClick={() => handleSaveAllowRule(ck, currentRule)}
                            >
                              {updatingContact === ck
                                ? tr("保存中…", "Saving…")
                                : dirty
                                ? tr("保存标准", "Save Rule")
                                : tr("✓ 已保存", "✓ Saved")}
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
                <div className="a2a-empty-box">{tr("暂无处理记录。", "No activity logs yet.")}</div>
              ) : (
                activityLog.map((item) => {
                  const rawMeta = ACTIVITY_META[item.action];
                  const meta = rawMeta
                    ? { label: tr(rawMeta.zh, rawMeta.en), color: rawMeta.color }
                    : { label: item.action, color: "var(--text)" };
                  const actorEntry = ACTOR_LABELS[item.actor];
                  const bodyText = getUnifiedBody(item);
                  const summaryText = getPrimarySummary(item, bodyText);
                  const canExpand = hasExpandableRawBody(summaryText, bodyText);
                  const expanded = Boolean(expandedBodyIds[item.id]);
                  return (
                    <div key={item.id} className="a2a-msg-card is-activity">
                      <div className="a2a-msg-meta">
                        <div className="a2a-msg-badges">
                          <strong style={{ color: meta.color }}>{meta.label}</strong>
                          <span className="tag-chip">{actorEntry ? tr(actorEntry.zh, actorEntry.en) : item.actor}</span>
                          <span className="tag-chip mono">{item.peer}</span>
                        </div>
                        <span className="a2a-msg-time">{item.ts ? fmtRelative(item.ts) : ""}</span>
                      </div>
                      <div className="a2a-msg-brief">{summaryText}</div>
                      {canExpand && (
                        <div className="a2a-raw-wrap">
                          <button type="button" className="a2a-raw-toggle" onClick={() => toggleRawBody(item.id)}>
                            {expanded
                              ? tr("▾ 收起助理原始正文", "▾ Hide raw assistant body")
                              : tr(`▸ 展开助理原始正文（${bodyText.length} 字）`, `▸ Expand raw assistant body (${bodyText.length} chars)`)}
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
                            {tr("查看会话 →", "View Thread →")}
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
