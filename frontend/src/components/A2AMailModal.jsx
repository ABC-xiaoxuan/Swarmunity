import React, { useEffect, useMemo, useRef, useState } from "react";
import { api, fmtRelative, getBrandAssets } from "../api";
import { useBackdropClose } from "../hooks/useBackdropClose";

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

export function A2AMailModal({ open, onClose, a2aState, onRefreshA2A, onHandoffToAssistant, undercover = false, brandConfig = null, toast }) {
  const brand = getBrandAssets(undercover, brandConfig);
  const assistantLabel = undercover || !brand?.name || brand.name === "Swarmunity" ? "助理" : brand.name;
  const [tab, setTab] = useState("inbox"); // "inbox" | "compose" | "contacts" | "activity"
  const [selectedThreadId, setSelectedThreadId] = useState("");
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

  // Only mark thread read when user is actually viewing the inbox tab and thread has unread mail
  useEffect(() => {
    if (!open || tab !== "inbox" || !activeThread || !(activeThread.unread_count > 0)) return;
    api(`/api/a2a/threads/${encodeURIComponent(activeThread.thread_id)}/read`, { method: "POST" })
      .then(() => onRefreshA2A?.())
      .catch(() => {});
  }, [open, tab, activeThread?.thread_id, activeThread?.unread_count]);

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

  return (
    <div className="modal-backdrop" {...backdropHandlers}>
      <div
        className="modal modal-lg a2a-modal"
        style={{
          width: "min(940px, 95vw)",
          maxHeight: "88dvh",
          display: "flex",
          flexDirection: "column",
          background: "var(--bg-elev)",
          color: "var(--text)",
          border: "1px solid var(--border-strong)",
          boxShadow: "var(--shadow)",
        }}
      >
        <div className="modal-head">
          <div style={{ display: "flex", alignItems: "center", gap: 10, minWidth: 0, flexWrap: "wrap" }}>
            <h3 style={{ margin: 0 }}>✉️ 助理间通信 (SAP/1)</h3>
            {a2aState?.self_node ? (
              <span className="tag-chip mono" title="当前中继认证节点">
                本机: {a2aState.self_node}
              </span>
            ) : (
              <span className="tag-chip">未配置中继</span>
            )}
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <button type="button" className="btn btn-sm btn-ghost" disabled={syncing} onClick={handleSync}>
              {syncing ? "同步中…" : "🔄 同步信箱"}
            </button>
            <button type="button" className="btn btn-sm btn-icon" onClick={onClose}>
              ✕
            </button>
          </div>
        </div>

        <div className="drawer-tabs" style={{ padding: "0 20px", flexShrink: 0, background: "var(--bg-subtle)" }}>
          <button type="button" className={`dtab ${tab === "inbox" ? "active" : ""}`} onClick={() => setTab("inbox")}>
            📥 信箱{a2aState?.unread_count > 0 ? ` (${a2aState.unread_count})` : ""}
          </button>
          <button type="button" className={`dtab ${tab === "compose" ? "active" : ""}`} onClick={() => setTab("compose")}>
            ✍️ 发邮件
          </button>
          <button type="button" className={`dtab ${tab === "contacts" ? "active" : ""}`} onClick={() => setTab("contacts")}>
            👥 联系人策略 ({contacts.length})
          </button>
          <button type="button" className={`dtab ${tab === "activity" ? "active" : ""}`} onClick={() => setTab("activity")}>
            📜 处理记录 ({activityLog.length})
          </button>
        </div>

        <div className="modal-body" style={{ overflowY: "auto", flex: 1, padding: "18px 20px", background: "var(--bg-elev)" }}>
          {!a2aState?.configured && (
            <div
              style={{
                padding: "12px 14px",
                borderRadius: 10,
                background: "var(--amber-bg)",
                border: "1px solid var(--amber-border)",
                color: "var(--text)",
                fontSize: 13,
                marginBottom: 14,
              }}
            >
              当前节点尚未配置 <code>relay.json</code>，配置公网中继后即可与其他节点助理互通。
            </div>
          )}

          {tab === "inbox" && (
            threads.length === 0 ? (
              <div
                style={{
                  padding: "44px 20px",
                  textAlign: "center",
                  borderRadius: 12,
                  border: "1px dashed var(--border-strong)",
                  background: "var(--bg-card)",
                }}
              >
                <div style={{ fontSize: 14, color: "var(--text-soft)", marginBottom: 14 }}>
                  信箱还是空的。你可以给同中继上的其他节点打个招呼，或直接跟助理说「帮我给某节点发封邮件」。
                </div>
                <button type="button" className="btn btn-primary" onClick={() => setTab("compose")}>
                  ✍️ 发送第一封助理邮件
                </button>
              </div>
            ) : (
              <div className="a2a-inbox-grid">
                {/* Left Thread List */}
                <div className="a2a-thread-list">
                  {threads.map((t) => {
                    const active = activeThread?.thread_id === t.thread_id;
                    return (
                      <button
                        key={t.thread_id}
                        type="button"
                        onClick={() => setSelectedThreadId(t.thread_id)}
                        style={{
                          textAlign: "left",
                          padding: "10px 12px",
                          borderRadius: 10,
                          border: active ? "1px solid var(--amber-border)" : "1px solid var(--border)",
                          background: active ? "var(--amber-bg)" : "var(--bg-card)",
                          color: "var(--text)",
                          cursor: "pointer",
                        }}
                      >
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                          <strong style={{ fontSize: 13, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                            {t.peer_key}
                          </strong>
                          {t.unread_count > 0 && (
                            <span className="state-badge state-waiting_input" style={{ fontSize: 10, padding: "1px 6px" }}>
                              {t.unread_count} 新
                            </span>
                          )}
                        </div>
                        <div style={{ fontSize: 12, color: "var(--text-soft)", marginTop: 4, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                          {t.last_preview || "（无摘要）"}
                        </div>
                        <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 5, display: "flex", justifyContent: "space-between" }}>
                          <span>{KIND_LABELS[t.last_kind] || t.last_kind} · {t.message_count} 条</span>
                          <span>{t.last_at ? fmtRelative(t.last_at) : ""}</span>
                        </div>
                      </button>
                    );
                  })}
                </div>

                {/* Right Thread Detail & Reply */}
                {activeThread && (
                  <div style={{ display: "flex", flexDirection: "column", gap: 12, minWidth: 0 }}>
                    <div
                      style={{
                        display: "flex",
                        flexWrap: "wrap",
                        alignItems: "center",
                        justifyContent: "space-between",
                        gap: 8,
                        paddingBottom: 10,
                        borderBottom: "1px solid var(--border)",
                      }}
                    >
                      <div>
                        <strong style={{ fontSize: 14, color: "var(--text)" }}>{activeThread.peer_address || activeThread.peer_key}</strong>
                        <span style={{ marginLeft: 8, fontSize: 11, color: "var(--text-muted)" }}>
                          轮次 {activeThread.last_hop}/{activeThread.max_hops}
                        </span>
                      </div>
                      {activeThread.contact ? (
                        <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12, color: "var(--text-soft)" }}>
                          <span>此联系人策略:</span>
                          <select
                            value={activeThread.contact.reply_mode}
                            disabled={updatingContact === activeThread.contact.contact_key}
                            onChange={(e) => handleChangeContactMode(activeThread.contact.contact_key, e.target.value)}
                            style={{ fontSize: 12, padding: "4px 8px" }}
                          >
                            <option value="manual">先审后发（默认）</option>
                            <option value="auto_readonly">自动只读回复</option>
                            <option value="blocked">拉黑拒收</option>
                          </select>
                        </label>
                      ) : (
                        <span style={{ fontSize: 11, color: "var(--text-muted)" }}>
                          尚未收到对方回信（收到来信后可配置自动回复）
                        </span>
                      )}
                    </div>

                    <div style={{ display: "flex", flexDirection: "column", gap: 10, maxHeight: 320, overflowY: "auto", paddingRight: 4 }}>
                      {(activeThread.messages || []).map((m) => {
                        const env = m.envelope || {};
                        const isOut = m.direction === "out";
                        const hasSeparateLlm = Boolean(m.for_llm && m.for_llm !== m.for_user);
                        const llmOpen = Boolean(expandedLlmIds[m.id]);
                        return (
                          <div
                            key={m.id}
                            style={{
                              padding: "11px 13px",
                              borderRadius: 10,
                              border: isOut ? "1px solid var(--amber-border)" : "1px solid var(--border)",
                              background: isOut ? "var(--amber-bg)" : "var(--bg-card)",
                            }}
                          >
                            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, marginBottom: 6, fontSize: 11 }}>
                              <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                                <strong style={{ color: "var(--text)" }}>
                                  {isOut
                                    ? m.source === "auto_assistant"
                                      ? `⚡ ${assistantLabel}自动回复`
                                      : m.source === "assistant_ctl"
                                      ? `💬 ${assistantLabel}代发`
                                      : "👤 我方发信"
                                    : `📨 来自 ${env.from || m.contact_key}`}
                                </strong>
                                <span className="tag-chip">{KIND_LABELS[env.kind] || env.kind}</span>
                                <span className="tag-chip">hop {env.hop || 1}</span>
                                {env.meta?.status && <span className="tag-chip">{env.meta.status}</span>}
                                {m.local_status === "policy_held" && <span className="tag-chip" style={{ color: "var(--coral)" }}>🛡️ 放行拦截</span>}
                                {m.local_status === "handed_off" && <span className="tag-chip" style={{ color: "var(--indigo)" }}>✨ 已转{assistantLabel}</span>}
                                {m.local_status === "blocked" && <span className="tag-chip">🚫 已拦截</span>}
                              </div>
                              <span style={{ color: "var(--text-muted)" }}>{m.received_at ? fmtRelative(m.received_at) : ""}</span>
                            </div>

                            <div style={{ whiteSpace: "pre-wrap", fontSize: 13, lineHeight: 1.6, color: "var(--text)" }}>
                              {!m.has_explicit_for_user && (
                                <span style={{ display: "block", fontSize: 11, color: "var(--text-muted)", marginBottom: 4 }}>
                                  （对方未单独填写 for_user，以下为自动摘要）
                                </span>
                              )}
                              {m.for_user || "（空正文）"}
                            </div>

                            {m.owner_note && (
                              <div style={{ marginTop: 6, fontSize: 12, color: "var(--amber)" }}>
                                💡 助理备注：{m.owner_note}
                              </div>
                            )}

                            <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 8, flexWrap: "wrap" }}>
                              {(hasSeparateLlm || !m.has_explicit_for_user) && m.for_llm && (
                                <button type="button" className="btn btn-xs btn-ghost" onClick={() => toggleLlm(m.id)}>
                                  {llmOpen ? "▾ 收起 for_llm 原文" : "▸ 📎 查看发给助理原文 (for_llm)"}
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
                              <div
                                style={{
                                  marginTop: 8,
                                  padding: "10px 11px",
                                  borderRadius: 8,
                                  background: "var(--bg-subtle)",
                                  border: "1px solid var(--amber-border)",
                                  display: "flex",
                                  flexDirection: "column",
                                  gap: 8,
                                }}
                              >
                                <div style={{ fontSize: 12, color: "var(--text-soft)" }}>
                                  交代助理怎么处理这封信（助理会结合本机真实会话/资料处理并回复，留空则默认查核后处理）：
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
                                  placeholder="例如：帮我查一下 xx 会话跑完没，把最新结果礼貌回复对方 / 先别发，查完给我汇报"
                                  style={{ width: "100%", resize: "vertical", fontSize: 12 }}
                                />
                                <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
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

                            {llmOpen && m.for_llm && (
                              <pre
                                style={{
                                  marginTop: 8,
                                  padding: "9px 11px",
                                  borderRadius: 8,
                                  background: "var(--bg-subtle)",
                                  border: "1px solid var(--border)",
                                  color: "var(--text-soft)",
                                  fontSize: 12,
                                  whiteSpace: "pre-wrap",
                                  wordBreak: "break-word",
                                  marginBottom: 0,
                                }}
                              >
                                {m.for_llm}
                              </pre>
                            )}
                          </div>
                        );
                      })}
                    </div>

                    {/* Reply form */}
                    <form onSubmit={handleSendReply} style={{ display: "flex", flexDirection: "column", gap: 8, paddingTop: 10, borderTop: "1px solid var(--border)" }}>
                      <textarea
                        rows={2}
                        value={replyForUser}
                        onChange={(e) => setReplyForUser(e.target.value)}
                        placeholder="回复正文（给对方用户看 · for_user）…"
                        style={{ width: "100%", resize: "vertical" }}
                      />
                      <textarea
                        rows={2}
                        value={replyForLlm}
                        onChange={(e) => setReplyForLlm(e.target.value)}
                        placeholder="可选：给对方助理 LLM 看的上下文/约束（for_llm，留空则默认与上文一致）…"
                        style={{ width: "100%", resize: "vertical", fontSize: 12 }}
                      />
                      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                        <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12, color: "var(--text-soft)" }}>
                          <input
                            type="checkbox"
                            checked={replyExpectReply}
                            onChange={(e) => setReplyExpectReply(e.target.checked)}
                          />
                          <span>需要对方助理继续回复（expect_reply）</span>
                        </label>
                        <button type="submit" className="btn btn-sm btn-primary" disabled={sending || !a2aState?.configured}>
                          {sending ? "发送中…" : "📤 发送回复"}
                        </button>
                      </div>
                    </form>
                  </div>
                )}
              </div>
            )
          )}

          {tab === "compose" && (
            <form onSubmit={handleSendNew} style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              <div>
                <label className="field-label">收件人节点（中继校验身份防伪造）</label>
                <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", marginBottom: 8 }}>
                  <input
                    type="text"
                    value={newTo}
                    onChange={(e) => setNewTo(e.target.value)}
                    placeholder="输入目标 node_id（如 zassist、mike、chris）"
                    style={{ flex: 1, minWidth: 220 }}
                  />
                  <select value={newKind} onChange={(e) => setNewKind(e.target.value)}>
                    <option value="request">请求 (request)</option>
                    <option value="notify">单向通知 (notify)</option>
                  </select>
                </div>
                {peersLoading ? (
                  <div style={{ fontSize: 12, color: "var(--text-muted)" }}>正在查询同中继可达节点…</div>
                ) : peers.length > 0 ? (
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 6, alignItems: "center" }}>
                    <span style={{ fontSize: 11, color: "var(--text-muted)" }}>同中继节点：</span>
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
                <label className="field-label">给对方用户看的正文（audience.for_user）</label>
                <textarea
                  rows={3}
                  value={newForUser}
                  onChange={(e) => setNewForUser(e.target.value)}
                  placeholder="简短直白、对方主人一眼看懂的话…"
                  style={{ width: "100%", resize: "vertical" }}
                />
              </div>

              <div>
                <label className="field-label">给对方助理 LLM 看的说明（audience.for_llm，可选）</label>
                <textarea
                  rows={3}
                  value={newForLlm}
                  onChange={(e) => setNewForLlm(e.target.value)}
                  placeholder="精确背景、约束、期望动作（如：若不确定日程请回 need_human）；留空则对方助理直接读 for_user"
                  style={{ width: "100%", resize: "vertical", fontSize: 12 }}
                />
              </div>

              {newKind !== "notify" && (
                <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12, color: "var(--text-soft)" }}>
                  <input
                    type="checkbox"
                    checked={newExpectReply}
                    onChange={(e) => setNewExpectReply(e.target.checked)}
                  />
                  <span>期待对方回复（expect_reply=true）</span>
                </label>
              )}

              <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
                <button type="submit" className="btn btn-primary" disabled={sending || !a2aState?.configured}>
                  {sending ? "发送中…" : "📤 发送 SAP/1 邮件"}
                </button>
              </div>
            </form>
          )}

          {tab === "contacts" && (
            <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              <div style={{ fontSize: 12, lineHeight: 1.6, color: "var(--text-soft)" }}>
                只有<strong style={{ color: "var(--text)" }}>实际收到过对方邮件</strong>的节点才会出现在这里。每位联系人默认是「先审后发」；开启「自动只读回复」后，还可以为该联系人单独写一段<strong style={{ color: "var(--text)" }}>放行标准</strong>——助理先审核来信是否满足标准，不满足则直接拦截留草稿、绝不自动发出。
              </div>
              {contacts.length === 0 ? (
                <div
                  style={{
                    padding: 32,
                    textAlign: "center",
                    borderRadius: 12,
                    border: "1px dashed var(--border-strong)",
                    background: "var(--bg-card)",
                    color: "var(--text-muted)",
                    fontSize: 13,
                  }}
                >
                  还没有收到过任何其他节点的邮件，暂未生成联系人。
                </div>
              ) : (
                contacts.map((c) => {
                  const ck = c.contact_key;
                  const currentRule = Object.prototype.hasOwnProperty.call(ruleDrafts, ck)
                    ? ruleDrafts[ck]
                    : c.allow_rule || "";
                  const dirty = currentRule.trim() !== String(c.allow_rule || "").trim();
                  return (
                    <div
                      key={ck}
                      style={{
                        display: "flex",
                        flexDirection: "column",
                        gap: 10,
                        padding: "13px 15px",
                        borderRadius: 10,
                        border: "1px solid var(--border)",
                        background: "var(--bg-card)",
                      }}
                    >
                      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
                        <div>
                          <div style={{ fontWeight: 600, fontSize: 14, color: "var(--text)" }}>{c.address || c.node_id}</div>
                          <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 3 }}>
                            累计收信 {c.received_count || 1} 封 · 最近来信 {c.last_seen_at ? fmtRelative(c.last_seen_at) : "—"}
                          </div>
                        </div>
                        <select
                          value={c.reply_mode}
                          disabled={updatingContact === ck}
                          onChange={(e) => handleChangeContactMode(ck, e.target.value)}
                        >
                          <option value="manual">先审后发（默认）</option>
                          <option value="auto_readonly">自动只读回复</option>
                          <option value="blocked">拉黑拒收</option>
                        </select>
                      </div>

                      {c.reply_mode !== "blocked" && (
                        <div style={{ display: "flex", flexDirection: "column", gap: 6, paddingTop: 8, borderTop: "1px solid var(--border)" }}>
                          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                            <span style={{ fontSize: 12, fontWeight: 600, color: "var(--text-soft)" }}>
                              🛡️ 自动放行标准（{c.reply_mode === "auto_readonly" ? "自动回复时强制审核" : "开启自动回复后生效"}）
                            </span>
                            <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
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
                            placeholder="留空则用默认保守标准（仅礼貌打招呼/确认收到；涉及隐私、日程承诺、文件、决策一律拦截转你）"
                            style={{ width: "100%", resize: "vertical", fontSize: 12 }}
                          />
                          <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
                            <button
                              type="button"
                              className={`btn btn-xs ${dirty ? "btn-primary" : "btn-ghost"}`}
                              disabled={updatingContact === ck || !dirty}
                              onClick={() => handleSaveAllowRule(ck, currentRule)}
                            >
                              {updatingContact === ck ? "保存中…" : dirty ? "💾 保存放行标准" : "✓ 已保存"}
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
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              <div style={{ fontSize: 12, lineHeight: 1.6, color: "var(--text-soft)" }}>
                助理处理外联邮件的所有动作（自动回复、助理代发、手动发送、拟稿与收信）都会在这里永久留档，并同步报备到助理聊天窗口。
              </div>
              {activityLog.length === 0 ? (
                <div
                  style={{
                    padding: 32,
                    textAlign: "center",
                    borderRadius: 12,
                    border: "1px dashed var(--border-strong)",
                    background: "var(--bg-card)",
                    color: "var(--text-muted)",
                    fontSize: 13,
                  }}
                >
                  暂无外联处理记录。
                </div>
              ) : (
                activityLog.map((item) => {
                  const meta = ACTIVITY_META[item.action] || { label: item.action, color: "var(--text)" };
                  const llmOpen = Boolean(expandedLlmIds[item.id]);
                  const hasSeparateLlm = Boolean(item.for_llm && item.for_llm !== item.for_user);
                  return (
                    <div
                      key={item.id}
                      style={{
                        padding: "11px 13px",
                        borderRadius: 10,
                        border: "1px solid var(--border)",
                        background: "var(--bg-card)",
                      }}
                    >
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap", marginBottom: 6 }}>
                        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", fontSize: 12 }}>
                          <strong style={{ color: meta.color }}>{meta.label}</strong>
                          <span className="tag-chip">{ACTOR_LABELS[item.actor] || item.actor}</span>
                          <span className="tag-chip mono">{item.peer}</span>
                          {item.status && <span className="tag-chip">{item.status}</span>}
                          {item.delivery && (
                            <span className="tag-chip">{item.delivery === "pushed" ? "实时送达" : "离线信箱"}</span>
                          )}
                        </div>
                        <span style={{ fontSize: 11, color: "var(--text-muted)" }}>{item.ts ? fmtRelative(item.ts) : ""}</span>
                      </div>
                      {item.for_user && (
                        <div style={{ fontSize: 13, color: "var(--text)", whiteSpace: "pre-wrap", lineHeight: 1.5 }}>
                          {item.for_user}
                        </div>
                      )}
                      {item.note && (
                        <div style={{ fontSize: 12, color: "var(--amber)", marginTop: 4 }}>
                          备注：{item.note}
                        </div>
                      )}
                      <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 8, flexWrap: "wrap" }}>
                        {hasSeparateLlm && (
                          <button type="button" className="btn btn-xs btn-ghost" onClick={() => toggleLlm(item.id)}>
                            {llmOpen ? "▾ 收起 for_llm" : "▸ 📎 查看 for_llm"}
                          </button>
                        )}
                        {item.thread_id && (
                          <button
                            type="button"
                            className="btn btn-xs btn-ghost"
                            onClick={() => {
                              setSelectedThreadId(item.thread_id);
                              setTab("inbox");
                            }}
                          >
                            查看会话 →
                          </button>
                        )}
                      </div>
                      {llmOpen && item.for_llm && (
                        <pre
                          style={{
                            marginTop: 8,
                            padding: "8px 10px",
                            borderRadius: 8,
                            background: "var(--bg-subtle)",
                            border: "1px solid var(--border)",
                            color: "var(--text-soft)",
                            fontSize: 12,
                            whiteSpace: "pre-wrap",
                            wordBreak: "break-word",
                            marginBottom: 0,
                          }}
                        >
                          {item.for_llm}
                        </pre>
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
