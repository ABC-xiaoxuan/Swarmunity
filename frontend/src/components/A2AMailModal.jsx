import React, { useEffect, useMemo, useRef, useState } from "react";
import { api, fmtRelative, getBrandAssets } from "../api";
import { useBackdropClose } from "../hooks/useBackdropClose";
import { useIsMobile } from "../hooks/useMediaQuery";

const MODE_LABELS = {
  manual: "先审后发（默认）",
  auto_readonly: "自动只读回复",
  blocked: "拉黑拒收",
};

const KIND_LABELS = {
  request: "请求",
  reply: "回复",
  notify: "通知",
  ack: "回执",
  error: "错误",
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
  assistant_ctl: "💬 助理按要求执行",
  user: "👤 主人手动操作",
  peer: "📨 对端来信",
  system: "⚙️ 协议系统",
};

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
  const [expandedLlmIds, setExpandedLlmIds] = useState({});
  const [peers, setPeers] = useState([]);
  const [peersLoading, setPeersLoading] = useState(false);
  const [syncing, setSyncing] = useState(false);

  // Compose new mail state
  const [newTo, setNewTo] = useState("");
  const [newKind, setNewKind] = useState("request");
  const [newForUser, setNewForUser] = useState("");
  const [newForLlm, setNewForLlm] = useState("");
  const [newExpectReply, setNewExpectReply] = useState(true);
  const [sending, setSending] = useState(false);
  const sendingRef = useRef(false);

  // Thread reply state
  const [replyForUser, setReplyForUser] = useState("");
  const [replyForLlm, setReplyForLlm] = useState("");
  const [replyExpectReply, setReplyExpectReply] = useState(false);
  const [replyTargetMsgId, setReplyTargetMsgId] = useState("");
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

  const activeThread = useMemo(() => {
    if (!threads.length) return null;
    return threads.find((t) => t.thread_id === selectedThreadId) || threads[0];
  }, [threads, selectedThreadId]);

  useEffect(() => {
    if (!open) return;
    setMobileDetailOpen(false);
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
    if (lastIn?.draft) {
      setReplyForUser(lastIn.draft.for_user || "");
      setReplyForLlm(lastIn.draft.for_llm || "");
      setReplyExpectReply(Boolean(lastIn.draft.expect_reply));
    } else {
      setReplyForUser("");
      setReplyForLlm("");
      setReplyExpectReply(false);
    }
  }, [open, activeThread?.thread_id]);

  // Only mark thread read when user is actually viewing that thread in the inbox
  const viewingActiveThread = open && tab === "inbox" && Boolean(activeThread) && (!isCompact || mobileDetailOpen);
  useEffect(() => {
    if (!viewingActiveThread || !(activeThread.unread_count > 0)) return;
    api(`/api/a2a/threads/${encodeURIComponent(activeThread.thread_id)}/read`, { method: "POST" })
      .then(() => onRefreshA2A?.())
      .catch(() => {});
  }, [viewingActiveThread, activeThread?.thread_id, activeThread?.unread_count]);

  if (!open) return null;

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

  const handleSendNew = async (e) => {
    e.preventDefault();
    if (sendingRef.current) return;
    if (!newTo.trim()) {
      toast?.("请填写或选择收件人节点 ID", "warn");
      return;
    }
    if (!newForUser.trim() && !newForLlm.trim()) {
      toast?.("请至少填写「给用户看」或「给助理看」内容之一", "warn");
      return;
    }
    sendingRef.current = true;
    setSending(true);
    try {
      const res = await api("/api/a2a/send", {
        method: "POST",
        body: JSON.stringify({
          to: newTo.trim(),
          kind: newKind,
          for_user: newForUser.trim(),
          for_llm: newForLlm.trim(),
          expect_reply: newKind === "notify" ? false : newExpectReply,
          source: "user",
        }),
      });
      setNewForUser("");
      setNewForLlm("");
      await onRefreshA2A?.();
      setSelectedThreadId(res.thread_id || "");
      setTab("inbox");
      if (isCompact) setMobileDetailOpen(true);
      toast?.(res.pushed ? `✉️ 已实时送达 ${newTo.trim()}` : `✉️ 已存入中继离线信箱（等待 ${newTo.trim()} 上线）`);
    } catch (err) {
      toast?.(`发送失败：${err.message}`, "error");
    } finally {
      sendingRef.current = false;
      setSending(false);
    }
  };

  const handleSendReply = async (e) => {
    e.preventDefault();
    if (sendingRef.current || !activeThread) return;
    if (!replyForUser.trim() && !replyForLlm.trim()) {
      toast?.("请输入回复内容", "warn");
      return;
    }
    sendingRef.current = true;
    setSending(true);
    try {
      const res = await api("/api/a2a/send", {
        method: "POST",
        body: JSON.stringify({
          to: activeThread.peer_address || activeThread.peer_key,
          kind: "reply",
          thread_id: activeThread.thread_id,
          reply_to: replyTargetMsgId || undefined,
          for_user: replyForUser.trim(),
          for_llm: replyForLlm.trim(),
          expect_reply: replyExpectReply,
          source: "user",
        }),
      });
      setReplyForUser("");
      setReplyForLlm("");
      await onRefreshA2A?.();
      toast?.(res.pushed ? "✉️ 回复已实时送达" : "✉️ 回复已入中继信箱");
    } catch (err) {
      toast?.(`回复失败：${err.message}`, "error");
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

  const toggleLlm = (id) => {
    setExpandedLlmIds((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  const openThread = (tid) => {
    setSelectedThreadId(tid);
    setTab("inbox");
    if (isCompact) setMobileDetailOpen(true);
  };

  const renderThreadList = () => (
    <div className="a2a-thread-list">
      {threads.map((t) => {
        const active = !isCompact && activeThread?.thread_id === t.thread_id;
        return (
          <button
            key={t.thread_id}
            type="button"
            className={`a2a-thread-item ${active ? "is-active" : ""} ${t.unread_count > 0 ? "has-unread" : ""}`}
            onClick={() => openThread(t.thread_id)}
          >
            <div className="a2a-thread-top">
              <span className="a2a-thread-peer">{t.peer_key}</span>
              <span className="a2a-thread-time">{t.last_at ? fmtRelative(t.last_at) : ""}</span>
            </div>
            <div className="a2a-thread-preview">{t.last_preview || "（无摘要）"}</div>
            <div className="a2a-thread-meta">
              <span>{KIND_LABELS[t.last_kind] || t.last_kind} · {t.message_count} 条</span>
              {t.unread_count > 0 ? (
                <span className="a2a-unread-pill">{t.unread_count} 新</span>
              ) : isCompact ? (
                <span className="a2a-chev">›</span>
              ) : null}
            </div>
          </button>
        );
      })}
    </div>
  );

  const renderThreadDetail = () => {
    if (!activeThread) return null;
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
            <strong className="a2a-detail-peer">{activeThread.peer_address || activeThread.peer_key}</strong>
            <span className="a2a-hop-pill">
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
                <option value="auto_readonly">自动只读</option>
                <option value="blocked">拉黑拒收</option>
              </select>
            </label>
          ) : (
            <span className="a2a-sub-hint">收到对方回信后可配置自动回复</span>
          )}
        </div>

        <div className="a2a-msg-scroll">
          {(activeThread.messages || []).map((m) => {
            const env = m.envelope || {};
            const isOut = m.direction === "out";
            const hasSeparateLlm = Boolean(m.for_llm && m.for_llm !== m.for_user);
            const llmOpen = Boolean(expandedLlmIds[m.id]);
            return (
              <div key={m.id} className={`a2a-msg-card ${isOut ? "is-out" : "is-in"}`}>
                <div className="a2a-msg-meta">
                  <div className="a2a-msg-badges">
                    <strong>
                      {isOut
                        ? m.source === "auto_assistant"
                          ? `⚡ ${assistantLabel}自动回复`
                          : m.source === "assistant_ctl"
                          ? `💬 ${assistantLabel}代发`
                          : "我方发信"
                        : `${env.from || m.contact_key}`}
                    </strong>
                    <span className="tag-chip">{KIND_LABELS[env.kind] || env.kind}</span>
                    {env.meta?.status && <span className="tag-chip">{env.meta.status}</span>}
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

                <div className="a2a-msg-body">
                  {!m.has_explicit_for_user && (
                    <span className="a2a-sub-hint" style={{ display: "block", marginBottom: 4 }}>
                      （对方未单独填写 for_user，以下为自动摘要）
                    </span>
                  )}
                  {m.for_user || "（空正文）"}
                </div>

                {m.owner_note && <div className="a2a-owner-note">💡 {m.owner_note}</div>}

                <div className="a2a-msg-actions">
                  {(hasSeparateLlm || !m.has_explicit_for_user) && m.for_llm && (
                    <button type="button" className="btn btn-xs btn-ghost" onClick={() => toggleLlm(m.id)}>
                      {llmOpen ? "▾ 收起 for_llm" : "▸ 📎 查看 for_llm"}
                    </button>
                  )}
                  {!isOut && m.local_status !== "blocked" && (
                    <button
                      type="button"
                      className="btn btn-xs btn-accent"
                      onClick={() => {
                        if (handoffMsgId === m.id) {
                          setHandoffMsgId("");
                        } else {
                          setHandoffMsgId(m.id);
                          setHandoffInstruction("");
                        }
                      }}
                    >
                      {handoffMsgId === m.id ? "收起" : `✨ 转给${assistantLabel}`}
                    </button>
                  )}
                </div>

                {handoffMsgId === m.id && (
                  <div className="a2a-handoff-box">
                    <div className="a2a-sub-hint">
                      交代{assistantLabel}怎么处理（留空则默认查核后处理）：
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

                {llmOpen && m.for_llm && <pre className="a2a-llm-pre">{m.for_llm}</pre>}
              </div>
            );
          })}
        </div>

        <form onSubmit={handleSendReply} className="a2a-reply-form">
          <textarea
            rows={2}
            value={replyForUser}
            onChange={(e) => setReplyForUser(e.target.value)}
            placeholder="回复正文（给对方用户看 · for_user）…"
          />
          <textarea
            rows={2}
            value={replyForLlm}
            onChange={(e) => setReplyForLlm(e.target.value)}
            placeholder="可选：给对方助理看的上下文/约束（for_llm）…"
            style={{ fontSize: 12 }}
          />
          <div className="a2a-reply-foot">
            <label className="a2a-check-label">
              <input
                type="checkbox"
                checked={replyExpectReply}
                onChange={(e) => setReplyExpectReply(e.target.checked)}
              />
              <span>期待对方继续回复</span>
            </label>
            <button type="submit" className="btn btn-sm btn-primary" disabled={sending || !a2aState?.configured}>
              {sending ? "发送中…" : "发送回复"}
            </button>
          </div>
        </form>
      </div>
    );
  };

  return (
    <div className="modal-backdrop" {...backdropHandlers}>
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
            <button type="button" className="btn btn-xs btn-icon" onClick={onClose} aria-label="关闭">
              ✕
            </button>
          </div>
        </div>

        <div className="a2a-tabs" role="tablist">
          <button
            type="button"
            className={`a2a-tab ${tab === "inbox" ? "active" : ""}`}
            onClick={() => {
              setTab("inbox");
              if (isCompact) setMobileDetailOpen(false);
            }}
          >
            信箱{a2aState?.unread_count > 0 ? ` (${a2aState.unread_count})` : ""}
          </button>
          <button type="button" className={`a2a-tab ${tab === "compose" ? "active" : ""}`} onClick={() => setTab("compose")}>
            发信
          </button>
          <button type="button" className={`a2a-tab ${tab === "contacts" ? "active" : ""}`} onClick={() => setTab("contacts")}>
            联系人 ({contacts.length})
          </button>
          <button type="button" className={`a2a-tab ${tab === "activity" ? "active" : ""}`} onClick={() => setTab("activity")}>
            记录 ({activityLog.length})
          </button>
        </div>

        <div className="modal-body a2a-body">
          {!a2aState?.configured && (
            <div className="a2a-warn-banner">
              当前节点尚未配置 <code>relay.json</code>，配置公网中继后即可与其他节点助理互通。
            </div>
          )}

          {tab === "inbox" && (
            threads.length === 0 ? (
              <div className="a2a-empty-box">
                <div className="a2a-empty-text">信箱还是空的。你可以给同中继上的其他节点打个招呼。</div>
                <button type="button" className="btn btn-sm btn-primary" onClick={() => setTab("compose")}>
                  ✍️ 发送第一封站内信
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
            <form onSubmit={handleSendNew} className="a2a-compose-form">
              <div>
                <label className="field-label">收件人节点</label>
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
                        {p.online ? "🟢" : "⚪"} {p.node_id}
                      </button>
                    ))}
                  </div>
                ) : null}
              </div>

              <div>
                <label className="field-label">给对方用户看（for_user）</label>
                <textarea
                  rows={3}
                  value={newForUser}
                  onChange={(e) => setNewForUser(e.target.value)}
                  placeholder="简短直白、对方主人一眼看懂的话…"
                />
              </div>

              <div>
                <label className="field-label">给对方助理看（for_llm，可选）</label>
                <textarea
                  rows={3}
                  value={newForLlm}
                  onChange={(e) => setNewForLlm(e.target.value)}
                  placeholder="精确背景、约束、期望动作；留空则对方助理直接读 for_user"
                  style={{ fontSize: 12 }}
                />
              </div>

              <div className="a2a-reply-foot">
                {newKind !== "notify" ? (
                  <label className="a2a-check-label">
                    <input
                      type="checkbox"
                      checked={newExpectReply}
                      onChange={(e) => setNewExpectReply(e.target.checked)}
                    />
                    <span>期待对方回复</span>
                  </label>
                ) : (
                  <span />
                )}
                <button type="submit" className="btn btn-sm btn-primary" disabled={sending || !a2aState?.configured}>
                  {sending ? "发送中…" : "发送站内信"}
                </button>
              </div>
            </form>
          )}

          {tab === "contacts" && (
            <div className="a2a-list-stack">
              <div className="a2a-sub-hint">
                仅收到过对方来信的节点才会成为联系人，默认均为「先审后发」。开启自动回复后可单独写一段放行标准，不满足时静默拦截留草稿。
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
                          <option value="auto_readonly">自动只读</option>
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
            <div className="a2a-list-stack">
              {activityLog.length === 0 ? (
                <div className="a2a-empty-box">暂无处理记录。</div>
              ) : (
                activityLog.map((item) => {
                  const meta = ACTIVITY_META[item.action] || { label: item.action, color: "var(--text)" };
                  const llmOpen = Boolean(expandedLlmIds[item.id]);
                  const hasSeparateLlm = Boolean(item.for_llm && item.for_llm !== item.for_user);
                  return (
                    <div key={item.id} className="a2a-msg-card is-in">
                      <div className="a2a-msg-meta">
                        <div className="a2a-msg-badges">
                          <strong style={{ color: meta.color }}>{meta.label}</strong>
                          <span className="tag-chip">{ACTOR_LABELS[item.actor] || item.actor}</span>
                          <span className="tag-chip mono">{item.peer}</span>
                        </div>
                        <span className="a2a-msg-time">{item.ts ? fmtRelative(item.ts) : ""}</span>
                      </div>
                      {item.for_user && <div className="a2a-msg-body">{item.for_user}</div>}
                      {item.note && <div className="a2a-owner-note">{item.note}</div>}
                      <div className="a2a-msg-actions">
                        {hasSeparateLlm && (
                          <button type="button" className="btn btn-xs btn-ghost" onClick={() => toggleLlm(item.id)}>
                            {llmOpen ? "▾ 收起 for_llm" : "▸ 📎 查看 for_llm"}
                          </button>
                        )}
                        {item.thread_id && (
                          <button type="button" className="btn btn-xs btn-ghost" onClick={() => openThread(item.thread_id)}>
                            查看会话 →
                          </button>
                        )}
                      </div>
                      {llmOpen && item.for_llm && <pre className="a2a-llm-pre">{item.for_llm}</pre>}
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
