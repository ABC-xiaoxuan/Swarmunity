import React, { useEffect, useMemo, useState } from "react";
import { api, fmtRelative } from "../api";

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

export function A2AMailModal({ open, onClose, a2aState, onRefreshA2A, toast }) {
  const [tab, setTab] = useState("inbox"); // "inbox" | "compose" | "contacts"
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

  // Thread reply state
  const [replyForUser, setReplyForUser] = useState("");
  const [replyForLlm, setReplyForLlm] = useState("");
  const [replyExpectReply, setReplyExpectReply] = useState(false);
  const [replyTargetMsgId, setReplyTargetMsgId] = useState("");
  const [draftingId, setDraftingId] = useState("");
  const [updatingContact, setUpdatingContact] = useState("");

  const threads = a2aState?.threads || [];
  const contacts = a2aState?.contacts || [];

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
    if (activeThread.unread_count > 0) {
      api(`/api/a2a/threads/${encodeURIComponent(activeThread.thread_id)}/read`, { method: "POST" })
        .then(() => onRefreshA2A?.())
        .catch(() => {});
    }
  }, [open, activeThread?.thread_id]);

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
    if (!newTo.trim()) {
      toast?.("请填写或选择收件人节点 ID", "warn");
      return;
    }
    if (!newForUser.trim() && !newForLlm.trim()) {
      toast?.("请至少填写「给用户看」或「给助理看」内容之一", "warn");
      return;
    }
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
      setSending(false);
    }
  };

  const handleSendReply = async (e) => {
    e.preventDefault();
    if (!activeThread) return;
    if (!replyForUser.trim() && !replyForLlm.trim()) {
      toast?.("请输入回复内容", "warn");
      return;
    }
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
        }),
      });
      setReplyForUser("");
      setReplyForLlm("");
      await onRefreshA2A?.();
      toast?.(res.pushed ? "✉️ 回复已实时送达" : "✉️ 回复已入中继信箱");
    } catch (err) {
      toast?.(`回复失败：${err.message}`, "error");
    } finally {
      setSending(false);
    }
  };

  const handleDraftReply = async (msgId) => {
    setDraftingId(msgId);
    try {
      const res = await api("/api/a2a/draft", {
        method: "POST",
        body: JSON.stringify({ msg_id: msgId }),
      });
      const d = res.draft || {};
      setReplyTargetMsgId(msgId);
      setReplyForUser(d.for_user || "");
      setReplyForLlm(d.for_llm || "");
      setReplyExpectReply(Boolean(d.expect_reply));
      await onRefreshA2A?.();
      toast?.("✨ 助理已生成回复草稿，确认或修改后点击发送");
    } catch (err) {
      toast?.(`拟稿失败：${err.message}`, "error");
    } finally {
      setDraftingId("");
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

  const toggleLlm = (id) => {
    setExpandedLlmIds((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        className="modal-card"
        style={{ width: "min(920px, 95vw)", maxHeight: "88vh", display: "flex", flexDirection: "column" }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-header" style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10, minWidth: 0 }}>
            <h3 style={{ margin: 0 }}>✉️ 助理间通信 (SAP/1)</h3>
            {a2aState?.self_node ? (
              <span className="tag-chip mono" title="当前节点 ID">
                本机: {a2aState.self_node}
              </span>
            ) : (
              <span className="tag-chip" style={{ opacity: 0.75 }}>
                未配置中继
              </span>
            )}
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
            <button type="button" className="btn btn-xs btn-ghost" disabled={syncing} onClick={handleSync}>
              {syncing ? "同步中…" : "🔄 同步信箱"}
            </button>
            <button type="button" className="btn btn-xs btn-icon" onClick={onClose}>
              ✕
            </button>
          </div>
        </div>

        <div className="drawer-tabs" style={{ padding: "0 16px", flexShrink: 0 }}>
          <button type="button" className={`dtab ${tab === "inbox" ? "active" : ""}`} onClick={() => setTab("inbox")}>
            📥 信箱{a2aState?.unread_count > 0 ? ` (${a2aState.unread_count})` : ""}
          </button>
          <button type="button" className={`dtab ${tab === "compose" ? "active" : ""}`} onClick={() => setTab("compose")}>
            ✍️ 发邮件
          </button>
          <button type="button" className={`dtab ${tab === "contacts" ? "active" : ""}`} onClick={() => setTab("contacts")}>
            👥 联系人策略 ({contacts.length})
          </button>
        </div>

        <div className="modal-body" style={{ overflowY: "auto", flex: 1, padding: 16 }}>
          {!a2aState?.configured && (
            <div className="empty-state" style={{ marginBottom: 14 }}>
              当前节点尚未配置 <code>relay.json</code>，配置公网中继后即可与其他节点助理互通。
            </div>
          )}

          {tab === "inbox" && (
            threads.length === 0 ? (
              <div className="empty-state" style={{ padding: "36px 16px" }}>
                <div style={{ marginBottom: 10 }}>信箱还是空的。你可以点「✍️ 发邮件」给中继上的其他节点打个招呼。</div>
                <button type="button" className="btn btn-sm btn-primary" onClick={() => setTab("compose")}>
                  ✍️ 发送第一封助理邮件
                </button>
              </div>
            ) : (
              <div style={{ display: "grid", gridTemplateColumns: "minmax(200px, 250px) 1fr", gap: 14, minHeight: 380 }}>
                {/* Left Thread List */}
                <div style={{ display: "flex", flexDirection: "column", gap: 6, borderRight: "1px solid var(--border)", paddingRight: 10 }}>
                  {threads.map((t) => {
                    const active = activeThread?.thread_id === t.thread_id;
                    return (
                      <button
                        key={t.thread_id}
                        type="button"
                        onClick={() => setSelectedThreadId(t.thread_id)}
                        style={{
                          textAlign: "left",
                          padding: "9px 10px",
                          borderRadius: 10,
                          border: active ? "1px solid var(--accent)" : "1px solid var(--border)",
                          background: active ? "rgba(245, 158, 11, 0.12)" : "var(--bg-card)",
                          color: "var(--text-primary)",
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
                        <div className="muted-sm" style={{ fontSize: 11, marginTop: 3, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                          {t.last_preview || "（无摘要）"}
                        </div>
                        <div className="muted-sm" style={{ fontSize: 10, marginTop: 4, display: "flex", justifyContent: "space-between" }}>
                          <span>{KIND_LABELS[t.last_kind] || t.last_kind} · {t.message_count} 条</span>
                          <span>{t.last_at ? fmtRelative(t.last_at) : ""}</span>
                        </div>
                      </button>
                    );
                  })}
                </div>

                {/* Right Thread Detail & Reply */}
                {activeThread && (
                  <div style={{ display: "flex", flexDirection: "column", gap: 10, minWidth: 0 }}>
                    <div
                      style={{
                        display: "flex",
                        flexWrap: "wrap",
                        alignItems: "center",
                        justifyContent: "space-between",
                        gap: 8,
                        paddingBottom: 8,
                        borderBottom: "1px solid var(--border)",
                      }}
                    >
                      <div>
                        <strong style={{ fontSize: 14 }}>{activeThread.peer_address || activeThread.peer_key}</strong>
                        <span className="muted-sm" style={{ marginLeft: 8, fontSize: 11 }}>
                          轮次 {activeThread.last_hop}/{activeThread.max_hops}
                        </span>
                      </div>
                      {activeThread.contact ? (
                        <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12 }}>
                          <span className="muted-sm">此联系人策略:</span>
                          <select
                            value={activeThread.contact.reply_mode}
                            disabled={updatingContact === activeThread.contact.contact_key}
                            onChange={(e) => handleChangeContactMode(activeThread.contact.contact_key, e.target.value)}
                            style={{ fontSize: 12, padding: "3px 6px" }}
                          >
                            <option value="manual">先审后发（默认）</option>
                            <option value="auto_readonly">自动只读回复</option>
                            <option value="blocked">拉黑拒收</option>
                          </select>
                        </label>
                      ) : (
                        <span className="muted-sm" style={{ fontSize: 11 }}>
                          尚未收到对方回信（收到来信后可配置自动回复）
                        </span>
                      )}
                    </div>

                    <div style={{ display: "flex", flexDirection: "column", gap: 10, maxHeight: 300, overflowY: "auto", paddingRight: 4 }}>
                      {(activeThread.messages || []).map((m) => {
                        const env = m.envelope || {};
                        const isOut = m.direction === "out";
                        const hasSeparateLlm = Boolean(m.for_llm && m.for_llm !== m.for_user);
                        const llmOpen = Boolean(expandedLlmIds[m.id]);
                        return (
                          <div
                            key={m.id}
                            style={{
                              padding: "10px 12px",
                              borderRadius: 10,
                              border: "1px solid var(--border)",
                              background: isOut ? "rgba(245, 158, 11, 0.08)" : "var(--bg-card)",
                            }}
                          >
                            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, marginBottom: 6, fontSize: 11 }}>
                              <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                                <strong>{isOut ? "我方发信" : `来自 ${env.from || m.contact_key}`}</strong>
                                <span className="tag-chip">{KIND_LABELS[env.kind] || env.kind}</span>
                                <span className="tag-chip">hop {env.hop || 1}</span>
                                {env.meta?.status && <span className="tag-chip">{env.meta.status}</span>}
                                {m.auto_replied && <span className="tag-chip">🤖 已自动回复</span>}
                                {m.local_status === "blocked" && <span className="tag-chip">🚫 已拦截</span>}
                              </div>
                              <span className="muted-sm">{m.received_at ? fmtRelative(m.received_at) : ""}</span>
                            </div>

                            <div style={{ whiteSpace: "pre-wrap", fontSize: 13, lineHeight: 1.55 }}>
                              {!m.has_explicit_for_user && (
                                <span className="muted-sm" style={{ display: "block", fontSize: 11, marginBottom: 4 }}>
                                  （对方未单独填写 for_user，以下为自动摘要）
                                </span>
                              )}
                              {m.for_user || "（空正文）"}
                            </div>

                            {m.owner_note && (
                              <div className="muted-sm" style={{ marginTop: 6, fontSize: 12, color: "var(--accent)" }}>
                                💡 助理备注：{m.owner_note}
                              </div>
                            )}

                            <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 8, flexWrap: "wrap" }}>
                              {(hasSeparateLlm || !m.has_explicit_for_user) && m.for_llm && (
                                <button type="button" className="btn btn-xs btn-ghost" onClick={() => toggleLlm(m.id)}>
                                  {llmOpen ? "▾ 收起 for_llm 原文" : "▸ 🤖 查看发给助理原文 (for_llm)"}
                                </button>
                              )}
                              {!isOut && m.local_status !== "blocked" && (
                                <button
                                  type="button"
                                  className="btn btn-xs btn-accent"
                                  disabled={draftingId === m.id}
                                  onClick={() => handleDraftReply(m.id)}
                                >
                                  {draftingId === m.id ? "拟稿中…" : "✨ 让助理拟稿"}
                                </button>
                              )}
                            </div>

                            {llmOpen && m.for_llm && (
                              <pre
                                style={{
                                  marginTop: 8,
                                  padding: "8px 10px",
                                  borderRadius: 8,
                                  background: "rgba(0,0,0,0.22)",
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
                    <form onSubmit={handleSendReply} style={{ display: "flex", flexDirection: "column", gap: 8, paddingTop: 8, borderTop: "1px solid var(--border)" }}>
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
                        <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12 }}>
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
            <form onSubmit={handleSendNew} style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              <div>
                <label className="field-label">收件人节点（中继校验身份防伪造）</label>
                <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", marginBottom: 6 }}>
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
                  <div className="muted-sm">正在查询同中继可达节点…</div>
                ) : peers.length > 0 ? (
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 6, alignItems: "center" }}>
                    <span className="muted-sm" style={{ fontSize: 11 }}>同中继节点：</span>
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
                <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12 }}>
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
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              <div className="muted-sm" style={{ fontSize: 12, lineHeight: 1.5 }}>
                只有<strong>实际收到过对方邮件</strong>的节点才会出现在这里。每位联系人默认是「先审后发」，你可以按联系人单独开启「自动只读回复」（纯只读无工具、拿不准自动转你拍板）或「拉黑拒收」。
              </div>
              {contacts.length === 0 ? (
                <div className="empty-state" style={{ padding: 28 }}>
                  还没有收到过任何其他节点的邮件，暂未生成联系人。
                </div>
              ) : (
                contacts.map((c) => (
                  <div
                    key={c.contact_key}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: 12,
                      flexWrap: "wrap",
                      padding: "10px 12px",
                      borderRadius: 10,
                      border: "1px solid var(--border)",
                      background: "var(--bg-card)",
                    }}
                  >
                    <div>
                      <div style={{ fontWeight: 600, fontSize: 14 }}>{c.address || c.node_id}</div>
                      <div className="muted-sm" style={{ fontSize: 11, marginTop: 2 }}>
                        累计收信 {c.received_count || 1} 封 · 最近来信 {c.last_seen_at ? fmtRelative(c.last_seen_at) : "—"}
                      </div>
                    </div>
                    <select
                      value={c.reply_mode}
                      disabled={updatingContact === c.contact_key}
                      onChange={(e) => handleChangeContactMode(c.contact_key, e.target.value)}
                    >
                      <option value="manual">先审后发（默认）</option>
                      <option value="auto_readonly">自动只读回复</option>
                      <option value="blocked">拉黑拒收</option>
                    </select>
                  </div>
                ))
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
