import React, { useCallback, useEffect, useRef, useState } from "react";
import { Icon } from "./Icons";
import { appUrl } from "../api";
import { isTrustedE2eeShell } from "../e2ee";
import { useIsMobile } from "../hooks/useMediaQuery";
import { useI18n } from "../i18n";
import { MessageList } from "./MessageList";

function engineDisplay(src) {
  if (src === "codex") return "Codex";
  if (src === "opencode") return "OpenCode";
  if (src === "kiro") return "Kiro";
  return "agy";
}

function normalizeRelayHint(raw) {
  const s = String(raw || "").trim();
  if (!s) return "";
  if (/^https?:\/\//i.test(s)) {
    try {
      return (new URL(s).host || "").trim().toLowerCase();
    } catch (_) {
      return "";
    }
  }
  return s.toLowerCase();
}

function isGenericNotFoundDetail(detail) {
  const s = String(detail || "").trim().toLowerCase();
  return !s || s === "not found" || s === "404 not found" || s === "http 404";
}

function isLocalUiOrigin() {
  try {
    const h = String(window.location.hostname || "").trim().toLowerCase();
    return h === "127.0.0.1" || h === "localhost" || h === "::1" || h === "[::1]";
  } catch (_) {
    return false;
  }
}

function resolveBestRelayHint(candidates, shareUrl) {
  let picked = "";
  for (const raw of candidates) {
    const norm = normalizeRelayHint(raw);
    if (norm) {
      picked = norm;
      break;
    }
  }
  const shareHost = normalizeRelayHint(shareUrl);
  if (!picked) return shareHost;
  if (shareHost && shareHost !== picked) {
    const shareHostname = shareHost.split(":")[0];
    const pickedHostname = picked.split(":")[0];
    if (shareHostname.endsWith(`.${pickedHostname}`)) {
      return shareHost;
    }
  }
  return picked;
}

function getValidHttpUrl(raw) {
  const s = String(raw || "").trim();
  if (!s) return "";
  try {
    const u = new URL(s);
    if (u.protocol === "http:" || u.protocol === "https:") {
      return u.toString();
    }
  } catch (_) {}
  return "";
}

export default function CollabRoomView({
  token,
  relay = "",
  initialRoom = null,
  onBack = null,
  onCopyText = null,
  inDrawer = false,
}) {
  const isMobile = useIsMobile();
  const { lang, setLang, tr } = useI18n();

  const [data, setData] = useState(null);
  const [closedMsg, setClosedMsg] = useState("");
  const [errMsg, setErrMsg] = useState("");
  const [promptText, setPromptText] = useState("");
  const [sending, setSending] = useState(false);
  const [scrollBottomTick, setScrollBottomTick] = useState(0);
  const [showSheet, setShowSheet] = useState(false);
  const [nick, setNick] = useState(() => {
    try {
      return localStorage.getItem("zl_collab_nick") || "";
    } catch (_) {
      return "";
    }
  });
  const [toastMsg, setToastMsg] = useState("");
  const pollTimerRef = useRef(null);
  const pollNowRef = useRef(null);
  const inFlightOptRef = useRef(null);
  const mountedRef = useRef(true);
  const closedRef = useRef(false);
  const trRef = useRef(tr);
  trRef.current = tr;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const showToast = useCallback((text) => {
    setToastMsg(text);
    setTimeout(() => {
      if (mountedRef.current) setToastMsg("");
    }, 1800);
  }, []);

  const handleCopy = useCallback(
    async (text) => {
      if (onCopyText) {
        onCopyText(text);
        return;
      }
      try {
        await navigator.clipboard.writeText(text || "");
        showToast(tr("已复制", "Copied"));
      } catch (_) {}
    },
    [onCopyText, showToast, tr]
  );

  // Sync theme when mounted standalone (?collab_room=...)
  useEffect(() => {
    if (onBack) return; // App.jsx already manages theme
    try {
      const cached = localStorage.getItem("zl_theme");
      if (cached === "light" || cached === "dark") {
        document.documentElement.setAttribute("data-theme", cached);
      }
    } catch (_) {}
    fetch(appUrl("/api/preferences"), { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : null))
      .then((prefs) => {
        if (prefs?.theme === "light" || prefs?.theme === "dark") {
          document.documentElement.setAttribute("data-theme", prefs.theme);
          try {
            localStorage.setItem("zl_theme", prefs.theme);
          } catch (_) {}
        }
      })
      .catch(() => {});
  }, [onBack]);

  const urlRelayHint = (() => {
    try {
      return new URLSearchParams(window.location.search).get("relay") || "";
    } catch (_) {
      return "";
    }
  })();
  const relayHint = resolveBestRelayHint(
    [relay, initialRoom?.host_relay, initialRoom?.host_relay_id, initialRoom?.relay, urlRelayHint],
    initialRoom?.share_url || ""
  );
  const relayQuerySuffix = relayHint ? `&relay=${encodeURIComponent(relayHint)}` : "";
  const relaySendQuery = relayHint ? `?relay=${encodeURIComponent(relayHint)}` : "";

  useEffect(() => {
    let effectCancelled = false;
    let inFlight = false;
    closedRef.current = false;
    inFlightOptRef.current = null;
    setClosedMsg("");
    setErrMsg("");

    const poll = async () => {
      if (effectCancelled || !mountedRef.current || closedRef.current || !token) return;
      if (inFlight) return;
      if (document.hidden) {
        pollTimerRef.current = setTimeout(poll, 2500);
        return;
      }
      inFlight = true;
      clearTimeout(pollTimerRef.current);
      try {
        const res = await fetch(appUrl(`/api/room/${encodeURIComponent(token)}/state?limit=120${relayQuerySuffix}`), {
          cache: "no-store",
        });
        if (effectCancelled || !mountedRef.current) return;
        const body = await res.json().catch(() => ({}));
        if (res.status === 401) {
          if (isTrustedE2eeShell() || isLocalUiOrigin()) {
            setErrMsg(
              body?.detail ||
                trRef.current(
                  "中继鉴权失败（HTTP 401），请检查本机 relay.json 凭证，或点击右侧直接打开房主原链接",
                  "Relay authentication failed (HTTP 401). Check local relay.json credentials or open the host link directly."
                )
            );
            pollTimerRef.current = setTimeout(poll, 10000);
            return;
          }
          const nextTarget = `/room/${encodeURIComponent(token)}${relaySendQuery}`;
          window.location.href = appUrl(`/login?next=${encodeURIComponent(nextTarget)}`);
          return;
        }
        if (res.status === 426) {
          setErrMsg(
            trRef.current(
              "房主节点已开启强制全加密模式（Strict E2EE），其本机桥接版本暂未放行协作房间通道（HTTP 426），请提醒房主更新并重启 Swarmunity 后重试",
              "Host node has Strict E2EE enabled and its local bridge has not yet allowlisted the collab room channel (HTTP 426). Ask the host to update and restart Swarmunity."
            )
          );
          pollTimerRef.current = setTimeout(poll, 10000);
          return;
        }
        if (res.status === 404 && isGenericNotFoundDetail(body?.detail)) {
          setErrMsg(
            trRef.current(
              "当前中继或节点未找到该协作接口/房间路由（HTTP 404），并非房主已结束协作；请检查服务端或网关配置，或直接打开房主原分享链接",
              "Collab room route/endpoint not found on current relay or node (HTTP 404) — this does not mean the host ended the session. Check your relay/server setup or open the host's original share link."
            )
          );
          pollTimerRef.current = setTimeout(poll, 10000);
          return;
        }
        if (res.status === 404 || res.status === 410) {
          closedRef.current = true;
          setClosedMsg(
            body.detail ||
              trRef.current("房主已切回普通 Session，本次协作已结束", "Host switched back to Solo mode; collaboration ended")
          );
          return;
        }
        if (!res.ok) {
          setErrMsg(body.detail || trRef.current(`连接失败 (HTTP ${res.status})`, `Connection error (HTTP ${res.status})`));
        } else {
          setErrMsg("");
          const inflight = inFlightOptRef.current;
          if (inflight?.optMsg && Array.isArray(body?.messages)) {
            const nonStream = body.messages.filter((m) => !m.streaming);
            const streamTail = body.messages.filter((m) => m.streaming);
            const caughtUp =
              nonStream.length > inflight.baseCount &&
              nonStream.slice(-3).some((m) => m.role === "user");
            if (caughtUp) {
              inFlightOptRef.current = null;
              setData(body);
            } else {
              setData({ ...body, messages: [...nonStream, inflight.optMsg, ...streamTail] });
            }
          } else {
            setData(body);
          }
        }
        const running = body?.worker_status === "running" || body?.state === "running";
        pollTimerRef.current = setTimeout(poll, running ? 1200 : 2800);
      } catch (err) {
        if (effectCancelled || !mountedRef.current) return;
        setErrMsg(
          trRef.current(`网络波动：${err?.message || "正在重试…"}`, `Network issue: ${err?.message || "retrying…"}`)
        );
        pollTimerRef.current = setTimeout(poll, 3000);
      } finally {
        inFlight = false;
      }
    };

    pollNowRef.current = () => {
      if (!effectCancelled && !closedRef.current) {
        clearTimeout(pollTimerRef.current);
        poll();
      }
    };

    poll();
    const onVis = () => {
      if (!document.hidden && !closedRef.current && !effectCancelled) {
        clearTimeout(pollTimerRef.current);
        poll();
      }
    };
    document.addEventListener("visibilitychange", onVis);
    return () => {
      effectCancelled = true;
      pollNowRef.current = null;
      clearTimeout(pollTimerRef.current);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [token, relayQuerySuffix]);

  const title = data?.title || initialRoom?.title || token || tr("协作 Session", "Collab Session");
  const hostLabel = data?.host_name || data?.host_node || initialRoom?.host_node_id || "";
  const shareUrl = getValidHttpUrl(data?.share_url || initialRoom?.share_url);
  const engineLabel = engineDisplay(data?.source_type || initialRoom?.source_type);
  const isRunning = data?.worker_status === "running" || data?.state === "running";
  const displayState = closedMsg
    ? "hibernated"
    : isRunning
    ? "running"
    : errMsg || data?.last_error
    ? "error"
    : "waiting_input";
  const statusText = closedMsg
    ? tr("已结束", "Closed")
    : isRunning
    ? data?.status_detail || tr("运行中…", "Running…")
    : errMsg || data?.last_error
    ? tr("异常", "Error")
    : tr("在线", "Online");

  const effectiveSpeaker = nick.trim() || data?.visitor_node || tr("协作者", "Guest");

  useEffect(() => {
    if (!onBack) {
      document.title = `${title} · Swarmunity`;
    }
  }, [title, onBack]);

  useEffect(() => {
    if (!inDrawer || !onBack) return;
    const onKey = (e) => {
      if (e.key === "Escape") onBack();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [inDrawer, onBack]);

  const handleNickChange = (val) => {
    setNick(val);
    try {
      localStorage.setItem("zl_collab_nick", val.trim());
    } catch (_) {}
  };

  const handleBack = () => {
    if (onBack) {
      onBack();
    } else {
      window.location.href = appUrl("/");
    }
  };

  const handleSend = async (e) => {
    if (e) e.preventDefault();
    const text = promptText.trim();
    if (!text || sending || isRunning || closedMsg || !token) return;
    setSending(true);
    setErrMsg("");
    const prevText = promptText;
    const optId = `opt-collab-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    const optMsg = {
      id: optId,
      role: "user",
      text: `${effectiveSpeaker}: ${text}`,
      created_at: new Date().toISOString(),
      streaming: false,
      _optimistic: true,
    };
    const baseCount = Array.isArray(data?.messages)
      ? data.messages.filter((m) => !m.streaming && !m._optimistic).length
      : 0;
    inFlightOptRef.current = { optId, optMsg, baseCount };
    setPromptText("");
    setData((prev) => {
      if (!prev) return prev;
      const nonStream = (Array.isArray(prev.messages) ? prev.messages : []).filter((m) => !m.streaming);
      return { ...prev, messages: [...nonStream, optMsg] };
    });
    setScrollBottomTick((n) => n + 1);
    try {
      const res = await fetch(appUrl(`/api/room/${encodeURIComponent(token)}/send${relaySendQuery}`), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ prompt: text, sender: effectiveSpeaker }),
      });
      const body = await res.json().catch(() => ({}));
      if (res.status === 401) {
        if (isTrustedE2eeShell() || isLocalUiOrigin()) {
          throw new Error(
            body?.detail ||
              tr(
                "中继鉴权失败（HTTP 401），请检查本机 relay.json 凭证，或直接打开房主原链接",
                "Relay authentication failed (HTTP 401). Check local relay.json credentials or open the host link directly."
              )
          );
        }
        const nextTarget = `/room/${encodeURIComponent(token)}${relaySendQuery}`;
        window.location.href = appUrl(`/login?next=${encodeURIComponent(nextTarget)}`);
        return;
      }
      if (!res.ok) {
        if (res.status === 426) {
          throw new Error(
            tr(
              "房主节点已开启强制全加密模式（Strict E2EE），其本机桥接版本暂未放行协作房间通道（HTTP 426），请提醒房主更新并重启 Swarmunity",
              "Host node has Strict E2EE enabled and its local bridge has not yet allowlisted the collab room channel (HTTP 426). Ask the host to update and restart Swarmunity."
            )
          );
        }
        if (res.status === 404 && isGenericNotFoundDetail(body?.detail)) {
          throw new Error(
            tr(
              "当前中继或节点未找到协作发送接口（HTTP 404），请直接打开房主原分享链接",
              "Collab send endpoint not found on current relay or node (HTTP 404); try opening the host's original share link"
            )
          );
        }
        throw new Error(body.detail || tr(`发送失败 (HTTP ${res.status})`, `Send failed (HTTP ${res.status})`));
      }
      setSending(false);
      // Trigger an immediate refresh on the active poll loop
      if (pollNowRef.current) {
        pollNowRef.current();
      }
    } catch (err) {
      if (inFlightOptRef.current?.optId === optId) {
        inFlightOptRef.current = null;
      }
      setData((prev) => {
        if (!prev || !Array.isArray(prev.messages)) return prev;
        return { ...prev, messages: prev.messages.filter((m) => m.id !== optId) };
      });
      setPromptText((cur) => (cur ? cur : prevText));
      setErrMsg(err?.message || tr("发送失败", "Send failed"));
    } finally {
      if (mountedRef.current) setSending(false);
    }
  };

  const messages = Array.isArray(data?.messages) ? data.messages : [];

  // Mobile: 100% reuse normal Swarmunity MobileApp session layout (m-screen / m-chat-header / MessageList / m-composer)
  if (isMobile) {
    return (
      <div className="m-screen">
        <header className="m-chat-header">
          <button type="button" className="m-icon-btn" onClick={handleBack} aria-label={tr("返回", "Back")}>
            ←
          </button>
          <div className="m-chat-title-wrap" onClick={() => setShowSheet(true)}>
            <div className="m-chat-title">
              <span className={`m-dot st-${displayState}`} />
              <span>{title}</span>
            </div>
            <div className="m-chat-sub">
              <Icon name="users" size={14} /> {hostLabel ? `${hostLabel} · ` : ""}
              {engineLabel} · {statusText}
            </div>
          </div>
          <div className="m-chat-actions">
            <button
              type="button"
              className="m-icon-btn"
              onClick={() => setShowSheet(true)}
              aria-label={tr("协作设置", "Room Settings")}
            >
              ⋯
            </button>
          </div>
        </header>

        {(closedMsg || errMsg || data?.last_error) && (
          <div className="m-error-handoff-bar" style={{ gap: 8, flexWrap: "wrap" }}>
            <span className="m-error-handoff-text">
              {closedMsg ? <><Icon name="user" size={14} /> {closedMsg}</> : <><Icon name="alert" size={14} /> {errMsg || data?.last_error}</>}
            </span>
            {!closedMsg && shareUrl && (
              <a
                href={shareUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="btn btn-xs btn-primary"
                style={{ textDecoration: "none", whiteSpace: "nowrap", flexShrink: 0 }}
              >
                {tr("直接打开房主原链接 ↗", "Open host link ↗")}
              </a>
            )}
          </div>
        )}

        <MessageList
          messages={messages}
          scrollSignal={token}
          scrollBottomTick={scrollBottomTick}
          emptyText={
            data
              ? tr("多人协作已就绪，直接在下方发言即可。", "Collab session ready. Type below to join the conversation.")
              : tr("正在连接房主协作 Session…", "Connecting to host collab session…")
          }
          onCopyText={handleCopy}
          extraClass="m-chat-scroll"
        />

        <form className="m-composer" onSubmit={handleSend}>
          <div className="m-composer-row">
            <textarea
              className="m-input"
              rows={1}
              value={promptText}
              disabled={Boolean(closedMsg)}
              onChange={(e) => setPromptText(e.target.value)}
              placeholder={
                closedMsg
                  ? tr("协作已结束", "Collaboration ended")
                  : isRunning
                  ? tr("Agent 回复中…", "Agent is replying…")
                  : tr(`以「${effectiveSpeaker}」发言…`, `Message as "${effectiveSpeaker}"…`)
              }
            />
            <button
              type="submit"
              className="btn btn-primary m-send-btn"
              disabled={sending || isRunning || Boolean(closedMsg) || !promptText.trim()}
            >
              {sending ? "…" : tr("发送", "Send")}
            </button>
          </div>
        </form>

        {showSheet && (
          <div
            className="modal-backdrop"
            onClick={(e) => {
              if (e.target === e.currentTarget) setShowSheet(false);
            }}
          >
            <div className="modal m-sheet">
              <div className="modal-head">
                <h3><Icon name="users" size={14} /> {tr("协作 Session 信息", "Collab Session Info")}</h3>
                <button type="button" className="btn btn-sm btn-icon" onClick={() => setShowSheet(false)}>
                  <Icon name="close" size={15} />
                </button>
              </div>
              <div className="modal-body" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                <div className="muted-sm">
                  {tr(
                    `房主：${hostLabel || "—"} · 引擎：${engineLabel} · 仅共享当前单个 Session`,
                    `Host: ${hostLabel || "—"} · Engine: ${engineLabel} · Scoped to this session only`
                  )}
                </div>
                <div>
                  <label className="field-label">{tr("我的发言署名", "My Speaker Name")}</label>
                  <input
                    type="text"
                    maxLength={32}
                    value={nick}
                    onChange={(e) => handleNickChange(e.target.value)}
                    placeholder={data?.visitor_node || tr("你的称呼", "Your name")}
                  />
                </div>
                <div style={{ display: "flex", gap: 8, justifyContent: "space-between", alignItems: "center" }}>
                  <button
                    type="button"
                    className="btn btn-sm btn-ghost"
                    onClick={() => setLang(lang === "en" ? "zh" : "en")}
                  >
                    <Icon name="network" size={14} /> {lang === "en" ? "切换中文" : "Switch to EN"}
                  </button>
                  <button type="button" className="btn btn-sm btn-primary" onClick={() => setShowSheet(false)}>
                    {tr("完成", "Done")}
                  </button>
                </div>
              </div>
            </div>
          </div>
        )}

        {toastMsg && <div className="toast-pill">{toastMsg}</div>}
      </div>
    );
  }

  // Desktop slide-over drawer mode (matches normal session drawer pixel-for-pixel!)
  if (inDrawer) {
    return (
      <aside className="drawer" aria-label={tr("外部协作会话", "External Collab Session")}>
        <div className="drawer-header">
          <div className="drawer-title-col">
            <div className="drawer-badges">
              <span className="tag-chip collab-chip">
                <Icon name="users" size={13} />{" "}
                {data?.guest_mirror ? tr("助理会客厅", "Assistant Lounge") : tr("外部协作", "External Collab")}
              </span>
              {data?.is_public && <span className="tag-chip">{tr("公开", "Public")}</span>}
              <span className="tag-chip">{data?.guest_mirror ? tr("只读记忆镜像", "Read-Only Mirror") : engineLabel}</span>
              <span className={`state-badge state-${displayState}`}>{statusText}</span>
              {hostLabel && (
                <span className="tag-chip">{tr(`房主：${hostLabel}`, `Host: ${hostLabel}`)}</span>
              )}
            </div>
            <div className="drawer-title-row">
              <h2 className="drawer-title" title={title}>{title}</h2>
            </div>
          </div>
          <div className="drawer-actions" style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <label className="muted-sm" style={{ display: "flex", alignItems: "center", gap: 6 }}>
              <span>{tr("署名", "Name")}</span>
              <input
                type="text"
                maxLength={32}
                value={nick}
                onChange={(e) => handleNickChange(e.target.value)}
                placeholder={data?.visitor_node || tr("你的称呼", "Your name")}
                style={{ width: 112, padding: "4px 8px", fontSize: 12.5 }}
              />
            </label>
            <button type="button" className="btn btn-sm btn-icon" onClick={handleBack} aria-label={tr("关闭", "Close")}>
              <Icon name="close" size={15} />
            </button>
          </div>
        </div>

        {(closedMsg || errMsg || data?.last_error) && (
          <div
            style={{
              padding: "8px 18px",
              background: "var(--coral-bg)",
              color: "var(--coral)",
              fontSize: 12.5,
              borderBottom: "1px solid var(--border)",
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 10,
              flexWrap: "wrap",
            }}
          >
            <span>
              {closedMsg ? <><Icon name="user" size={14} /> {closedMsg}</> : <><Icon name="alert" size={14} /> {errMsg || data?.last_error}</>}
            </span>
            {!closedMsg && shareUrl && (
              <a
                href={shareUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="btn btn-xs btn-primary"
                style={{ textDecoration: "none", whiteSpace: "nowrap", flexShrink: 0 }}
              >
                {tr("直接打开房主原链接 ↗", "Open host link ↗")}
              </a>
            )}
          </div>
        )}

        <div className="drawer-session-layout">
          <MessageList
            messages={messages}
            scrollSignal={token}
            emptyText={
              data
                ? tr("多人协作已就绪，直接在下方发言即可。", "Collab session ready. Type below to join the conversation.")
                : tr("正在连接房主协作 Session…", "Connecting to host collab session…")
            }
            onCopyText={handleCopy}
          />

          <form className="composer-box" onSubmit={handleSend} style={{ padding: "12px 16px 14px", borderTop: "1px solid var(--border)" }}>
            <div style={{ display: "flex", gap: 10, alignItems: "flex-end" }}>
              <textarea
                rows={2}
                value={promptText}
                disabled={Boolean(closedMsg)}
                onChange={(e) => setPromptText(e.target.value)}
                onKeyDown={(e) => {
                  if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    handleSend();
                  }
                }}
                placeholder={
                  closedMsg
                    ? tr("协作已结束", "Collaboration ended")
                    : isRunning
                    ? tr("Agent 正在回复中…", "Agent is replying…")
                    : tr(
                        `以「${effectiveSpeaker}」发言… (Enter 发送)`,
                        `Message as "${effectiveSpeaker}"… (Enter)`
                      )
                }
                style={{ flex: 1, resize: "vertical" }}
              />
              <button
                type="submit"
                className="btn btn-primary"
                disabled={sending || isRunning || Boolean(closedMsg) || !promptText.trim()}
              >
                {sending ? tr("发送中…", "Sending…") : <><Icon name="send" size={14} /> {tr("发送", "Send")}</>}
              </button>
            </div>
          </form>
        </div>
        {toastMsg && <div className="toast-pill">{toastMsg}</div>}
      </aside>
    );
  }

  // Desktop standalone (?collab_room=...): Clean full-height Swarmunity session layout reusing MessageList + workbench styling
  return (
    <div
      style={{
        height: "100dvh",
        display: "flex",
        flexDirection: "column",
        background: "var(--bg)",
        color: "var(--text)",
      }}
    >
      <div
        className="drawer-head"
        style={{
          padding: "12px 20px",
          borderBottom: "1px solid var(--border)",
          background: "var(--bg-elev)",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 12,
          flexWrap: "wrap",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 10, minWidth: 0, flex: 1 }}>
          <button type="button" className="btn btn-sm btn-ghost" onClick={handleBack}>
            ← {tr("返回指挥台", "Back")}
          </button>
          <span className={`state-dot ${displayState}`} />
          <div style={{ minWidth: 0 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <strong style={{ fontSize: 15, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                {title}
              </strong>
              <span className="pill-badge" style={{ borderColor: "var(--amber-border)", color: "var(--amber)" }}>
                <Icon name="users" size={14} /> {tr("协作 Session", "Collab Session")}
              </span>
              <span className="pill-badge">{engineLabel}</span>
            </div>
            <div className="muted-sm" style={{ marginTop: 2 }}>
              {tr(
                `房主：${hostLabel || "—"} · ${statusText} · 仅共享当前单个 Session`,
                `Host: ${hostLabel || "—"} · ${statusText} · Scoped to this session only`
              )}
            </div>
          </div>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <label className="muted-sm" style={{ display: "flex", alignItems: "center", gap: 6 }}>
            <span>{tr("我的署名", "Name")}</span>
            <input
              type="text"
              maxLength={32}
              value={nick}
              onChange={(e) => handleNickChange(e.target.value)}
              placeholder={data?.visitor_node || tr("你的称呼", "Your name")}
              style={{ width: 130, padding: "5px 9px", fontSize: 12.5 }}
            />
          </label>
          <button
            type="button"
            className="btn btn-xs btn-ghost"
            onClick={() => setLang(lang === "en" ? "zh" : "en")}
          >
            <Icon name="network" size={14} /> {lang === "en" ? "中文" : "EN"}
          </button>
        </div>
      </div>

      {(closedMsg || errMsg || data?.last_error) && (
        <div
          style={{
            padding: "8px 20px",
            background: "var(--coral-bg)",
            color: "var(--coral)",
            fontSize: 12.5,
            borderBottom: "1px solid var(--border)",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 10,
            flexWrap: "wrap",
          }}
        >
          <span>
            {closedMsg ? <><Icon name="user" size={14} /> {closedMsg}</> : <><Icon name="alert" size={14} /> {errMsg || data?.last_error}</>}
          </span>
          {!closedMsg && shareUrl && (
            <a
              href={shareUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="btn btn-xs btn-primary"
              style={{ textDecoration: "none", whiteSpace: "nowrap", flexShrink: 0 }}
            >
              {tr("直接打开房主原链接 ↗", "Open host link ↗")}
            </a>
          )}
        </div>
      )}

      <div
        style={{
          flex: 1,
          minHeight: 0,
          maxWidth: 980,
          width: "100%",
          margin: "0 auto",
          display: "flex",
          flexDirection: "column",
        }}
      >
        <MessageList
          messages={messages}
          scrollSignal={token}
          scrollBottomTick={scrollBottomTick}
          emptyText={
            data
              ? tr("多人协作已就绪，直接在下方发言即可。", "Collab session ready. Type below to join the conversation.")
              : tr("正在连接房主协作 Session…", "Connecting to host collab session…")
          }
          onCopyText={handleCopy}
        />

        <form
          className="composer-box"
          onSubmit={handleSend}
          style={{
            padding: "12px 16px 16px",
            borderTop: "1px solid var(--border)",
            background: "var(--bg)",
          }}
        >
          <div style={{ display: "flex", gap: 10, alignItems: "flex-end" }}>
            <textarea
              rows={2}
              value={promptText}
              disabled={Boolean(closedMsg)}
              onChange={(e) => setPromptText(e.target.value)}
              onKeyDown={(e) => {
                if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  handleSend();
                }
              }}
              placeholder={
                closedMsg
                  ? tr("协作已结束", "Collaboration ended")
                  : isRunning
                  ? tr("Agent 正在回复中…", "Agent is replying…")
                  : tr(
                      `以「${effectiveSpeaker}」发言… (Enter 发送)`,
                      `Message as "${effectiveSpeaker}"… (Enter)`
                    )
              }
              style={{ flex: 1, resize: "vertical" }}
            />
            <button
              type="submit"
              className="btn btn-primary"
              disabled={sending || isRunning || Boolean(closedMsg) || !promptText.trim()}
            >
              {sending ? tr("发送中…", "Sending…") : tr("发送", "Send")}
            </button>
          </div>
        </form>
      </div>

      {toastMsg && <div className="toast-pill">{toastMsg}</div>}
    </div>
  );
}
