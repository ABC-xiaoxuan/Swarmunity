import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  STATE_LABELS,
  appUrl,
  fmtRelative,
  getBrandAssets,
  getEngineModels,
  getEngineModes,
  getHandoffSuggestion,
  isAgentSource,
  isHibernatedItem,
  pickAlternativeEngine,
  readImageFileToPending,
  sortStableItems,
} from "../api";
import { renderInlineMd, renderMarkdown } from "../markdown";
import { PluginToolbarSlot } from "../plugins";
import { useBackdropClose } from "../hooks/useBackdropClose";
import { AssistantAttachmentsPreview, AssistantChatTimeline, WatchersStrip } from "./AssistantChatBody";
import { MessageList } from "./MessageList";
import { PredictionBar } from "./PredictionBar";
import { RadarBoard } from "./RadarBoard";
import { SessionMemoryPanel } from "./SessionMemoryPanel";
import { formatUsagePillText, formatUsagePillTitle } from "./UsageModal";

export function MobileApp({
  snapshot,
  connected,
  remoteMode,
  appVersion,
  syncText,
  theme,
  undercover,
  onToggleUndercover,
  onToggleTheme,
  onReloadUi,
  onLogout,
  onOpenNewModal,
  onConvertManualToAgent,
  onOpenSettings,
  onOpenStyleMirror,
  onOpenA2A,
  a2aUnreadCount,
  jumpAssistantSeq,
  onOpenPersona,
  usageData,
  onOpenUsage,
  drainState,
  onArmDrain,
  onCancelDrain,
  watchers,
  onCancelWatcher,
  brandConfig,
  assistantEngineCfg,
  onChangeAssistantEngine,
  opencodeModels = [],
  opencodeModelsLoading = false,
  onRefreshOpenCodeModels,
  pluginToolbarItems = [],
  predictionsState,
  onRefreshPrediction,
  onStyleFeedback,
  radar,
  onTriggerRadarScan,
  onCancelRadarScan,
  onSaveRadarConfig,
  onClearRadarWatermarks,
  onDispatchRadarItem,
  onConvertRadarManual,
  onDismissRadarItem,
  onDeleteRadarItem,
  selectedWorkId,
  sessionDetail,
  loadingOlderMessages,
  onLoadOlderMessages,
  onSelectWork,
  onCloseWork,
  onSendPrompt,
  onWake,
  onCancel,
  onHibernate,
  forkingWorkId,
  onForkManaged,
  handoffJobs,
  onOpenHandoff,
  collabMap,
  joinedCollabRooms = [],
  onOpenCollab,
  onOpenJoinedCollab,
  onRemoveJoinedCollab,
  onRemoveManaged,
  onDeletePermanent,
  onResolvePermission,
  onPatchMemory,
  onAddIdea,
  onPopDraft,
  onQueuePrompt,
  onPushDraftToQueue,
  onRecallQueued,
  onDeleteIdea,
  chatMessages,
  chatBusy,
  chatStreaming,
  chatStatusDetail,
  onOpenChatTab,
  onOpenVoiceCall,
  onSendChat,
  onCancelChat,
  onUploadChatFile,
  onRunBriefing,
  onClearChat,
  onCopyText,
  onLocalLink,
  onPreviewMedia,
  toast,
}) {
  const [navTab, setNavTab] = useState("inbox"); // "inbox" | "radar" | "assistant"
  useEffect(() => {
    if (jumpAssistantSeq > 0) {
      onCloseWork?.();
      setNavTab("assistant");
      onOpenChatTab?.();
    }
  }, [jumpAssistantSeq]);
  const [filterTab, setFilterTab] = useState("all"); // "attention" | "all" | "running" | "hibernated" | "ideas"
  const [search, setSearch] = useState("");
  const [showManual, setShowManual] = useState(() => {
    try {
      return localStorage.getItem("zl_show_manual") === "1";
    } catch {
      return false;
    }
  });
  const [recapOpen, setRecapOpen] = useState(false);
  const moreSheetBackdrop = useBackdropClose(() => setShowMoreSheet(false));

  // Composer state for mobile session view
  const [promptText, setPromptText] = useState("");
  const [pendingImages, setPendingImages] = useState([]);
  const [sending, setSending] = useState(false);
  const [showOptSheet, setShowOptSheet] = useState(false);
  const [showMoreSheet, setShowMoreSheet] = useState(false);
  const [moreTab, setMoreTab] = useState("actions"); // "actions" | "memory"
  const [confirmDel, setConfirmDel] = useState(false);
  const [atBottom, setAtBottom] = useState(true);
  const [composerFocused, setComposerFocused] = useState(false);
  const [scrollBottomTick, setScrollBottomTick] = useState(0);
  const [composerEl, setComposerEl] = useState(null);
  const [composerHeight, setComposerHeight] = useState(56);
  const pickedPredRef = useRef("");
  const fileInputRef = useRef(null);
  const handleNearBottomChange = useCallback((near) => setAtBottom(near), []);

  useEffect(() => {
    if (!composerEl) return;
    const syncHeight = () => {
      const h = Math.ceil(composerEl.offsetHeight || composerEl.getBoundingClientRect().height || 0);
      if (h > 0) setComposerHeight((prev) => (Math.abs(prev - h) >= 1 ? h : prev));
    };
    syncHeight();
    if (typeof ResizeObserver !== "undefined") {
      const ro = new ResizeObserver(syncHeight);
      ro.observe(composerEl);
      return () => ro.disconnect();
    }
    window.addEventListener("resize", syncHeight);
    return () => window.removeEventListener("resize", syncHeight);
  }, [composerEl]);

  // Assistant chat input, multimodal attachments & scroll tracking
  const [chatInput, setChatInput] = useState("");
  const [chatAtts, setChatAtts] = useState([]);
  const [chatUploading, setChatUploading] = useState(false);
  const chatFileInputRef = useRef(null);
  const chatScrollRef = useRef(null);
  const chatStickBottomRef = useRef(true);
  const prevNavTabRef = useRef("inbox");

  const handleAddChatFilesMobile = async (fileList) => {
    const arr = Array.from(fileList || []);
    if (!arr.length || !onUploadChatFile) return;
    setChatUploading(true);
    try {
      let currentCount = chatAtts.length;
      for (const f of arr) {
        if (currentCount >= 4) {
          toast("单条最多附带 4 个文件", "warn");
          break;
        }
        const saved = await onUploadChatFile(f);
        if (saved) {
          currentCount += 1;
          setChatAtts((prev) => (prev.length >= 4 ? prev : [...prev, saved]));
        }
      }
    } finally {
      setChatUploading(false);
    }
  };

  useEffect(() => {
    setPromptText("");
    setPendingImages([]);
    setSending(false);
    setShowOptSheet(false);
    setShowMoreSheet(false);
    setConfirmDel(false);
    setRecapOpen(false);
    pickedPredRef.current = "";
  }, [selectedWorkId]);

  useEffect(() => {
    const justEntered = navTab === "assistant" && prevNavTabRef.current !== "assistant";
    prevNavTabRef.current = navTab;
    if (navTab !== "assistant") return;
    if (justEntered) {
      chatStickBottomRef.current = true;
    }
    if (justEntered || chatStickBottomRef.current) {
      requestAnimationFrame(() => {
        const el = chatScrollRef.current;
        if (el) el.scrollTop = el.scrollHeight;
      });
    }
  }, [navTab, chatMessages, chatStreaming?.content]);

  const toggleShowManual = () => {
    setShowManual((prev) => {
      const next = !prev;
      try {
        localStorage.setItem("zl_show_manual", next ? "1" : "0");
      } catch (_) {}
      return next;
    });
  };

  const items = snapshot?.items || [];
  const counts = snapshot?.counts || {};
  const brand = getBrandAssets(undercover, brandConfig);
  const selectedItem = useMemo(() => items.find((i) => i.work_id === selectedWorkId) || null, [items, selectedWorkId]);

  const manualCount = useMemo(
    () => items.filter((i) => i.source_type === "manual" && !isHibernatedItem(i)).length,
    [items]
  );

  const visiblePool = useMemo(
    () => (showManual ? items : items.filter((i) => i.source_type !== "manual")),
    [items, showManual]
  );

  const activeCount = useMemo(
    () => visiblePool.filter((i) => !isHibernatedItem(i)).length,
    [visiblePool]
  );

  const visibleAttnCount = useMemo(
    () => visiblePool.filter((i) => i.source_type !== "manual" && !isHibernatedItem(i) && i.needs_attention).length,
    [visiblePool]
  );

  const hibernatedCount = useMemo(
    () => visiblePool.filter((i) => isHibernatedItem(i)).length,
    [visiblePool]
  );

  const collabCount = useMemo(() => {
    const localCollab = visiblePool.filter(
      (i) => !isHibernatedItem(i) && collabMap?.[i.work_id]?.mode === "collab"
    ).length;
    return localCollab + (joinedCollabRooms || []).length;
  }, [visiblePool, collabMap, joinedCollabRooms]);

  const visibleExternalCollab = useMemo(() => {
    if (filterTab !== "all" && filterTab !== "collab") return [];
    const q = (search || "").trim().toLowerCase();
    return (joinedCollabRooms || []).filter((rm) => {
      if (!q) return true;
      return (
        String(rm.title || "").toLowerCase().includes(q) ||
        String(rm.host_node_id || "").toLowerCase().includes(q)
      );
    });
  }, [filterTab, search, joinedCollabRooms]);

  const filteredItems = useMemo(() => {
    const q = search.trim().toLowerCase();
    const list = visiblePool.filter((it) => {
      const hibernated = isHibernatedItem(it);
      if (filterTab === "attention" && (it.source_type === "manual" || hibernated || !it.needs_attention)) return false;
      if (filterTab === "all" && hibernated) return false;
      if (filterTab === "running" && it.state !== "running") return false;
      if (filterTab === "collab" && collabMap?.[it.work_id]?.mode !== "collab") return false;
      if (filterTab === "hibernated" && !hibernated) return false;
      if (filterTab === "ideas" && !(it.memory?.ideas || []).some((x) => x.status === "draft" || x.status === "ready")) {
        return false;
      }
      if (q) {
        const hay = [it.title, it.project, it.cwd, it.memory?.recap_one_line, it.last_agent_preview]
          .filter(Boolean)
          .join(" ")
          .toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    return sortStableItems(list);
  }, [visiblePool, filterTab, search, collabMap]);

  const handleAttachFiles = async (fileList) => {
    const arr = Array.from(fileList || []);
    for (const f of arr) {
      if (pendingImages.length >= 4) {
        toast("最多附带 4 张图片", "warn");
        break;
      }
      const res = await readImageFileToPending(f);
      if (res?.error) toast(res.error, "warn");
      else if (res) setPendingImages((prev) => [...prev.slice(0, 3), res]);
    }
  };

  const handleSendSession = async (overrideText = null, forcedOutcome = null) => {
    if (!selectedItem || sending) return;
    const finalPrompt = (overrideText !== null ? overrideText : promptText).trim();
    if (!finalPrompt && pendingImages.length === 0) return;
    const isRun = selectedItem.worker?.status === "running" || selectedItem.state === "running";
    const curPred = predictionsState?.predictions?.[selectedItem.work_id];
    const hasReadyPred = curPred?.status === "ready" && (curPred?.suggestions || []).length > 0;

    setSending(true);
    try {
      if (isRun && overrideText === null) {
        const ok = await onQueuePrompt(selectedItem.work_id, finalPrompt, pendingImages);
        if (ok !== false) {
          setPromptText("");
          setPendingImages([]);
        }
      } else {
        if (forcedOutcome) {
          onStyleFeedback?.(selectedItem.work_id, {
            outcome: forcedOutcome,
            chosen_text: finalPrompt,
            actual_user_text: finalPrompt,
            title: selectedItem.title,
            project: selectedItem.project,
          });
        } else if (pickedPredRef.current) {
          const same = finalPrompt === pickedPredRef.current.trim();
          onStyleFeedback?.(selectedItem.work_id, {
            outcome: same ? "accepted_direct" : "accepted_edited",
            chosen_text: pickedPredRef.current,
            actual_user_text: finalPrompt,
            title: selectedItem.title,
            project: selectedItem.project,
          });
        } else if (hasReadyPred && finalPrompt) {
          onStyleFeedback?.(selectedItem.work_id, {
            outcome: "ignored_overridden",
            actual_user_text: finalPrompt,
            title: selectedItem.title,
            project: selectedItem.project,
          });
        }
        pickedPredRef.current = "";

        await onSendPrompt(selectedItem.work_id, {
          prompt: finalPrompt,
          images: pendingImages.map((i) => ({ mime_type: i.mime_type, data: i.base64 || "", url: i.url || "", name: i.name })),
          model: selectedItem.model || null,
          mode: selectedItem.mode || "auto",
          idea_id: null,
          auto_approve: Boolean(selectedItem.memory?.auto_approve ?? true),
        });
        setPromptText("");
        setPendingImages([]);
      }
    } finally {
      setSending(false);
    }
  };

  const handlePopDraftMobile = async (idea) => {
    if (!selectedItem) return;
    const popped = await onPopDraft(selectedItem.work_id, idea, promptText, pendingImages);
    if (typeof popped === "string") {
      setPromptText(popped);
    } else if (popped) {
      setPromptText(popped.text || "");
      setPendingImages(popped.images || []);
    }
    setShowMoreSheet(false);
  };

  // --- Full-Screen Mobile Session Chat View ---
  if (selectedItem) {
    const w = selectedItem.worker;
    const eng = selectedItem.source_type || "agy";
    const models = getEngineModels(snapshot, eng);
    const modes = getEngineModes(snapshot, eng);
    const allIdeas = selectedItem.memory?.ideas || [];
    const queuedIdeas = allIdeas.filter((i) => i.status === "ready");
    const draftIdeas = allIdeas.filter((i) => i.status === "draft");
    const isRun = w?.status === "running" || selectedItem.state === "running";
    const composerVisible =
      atBottom || composerFocused || Boolean(promptText.trim()) || pendingImages.length > 0 || showOptSheet;
    const isSelectedHibernated = isHibernatedItem(selectedItem);
    const displaySelectedState = isSelectedHibernated ? "hibernated" : selectedItem.state;
    const statusText =
      w?.status === "running"
        ? w.status_detail || "运行中…"
        : STATE_LABELS[displaySelectedState] || displaySelectedState;

    return (
      <div className="m-screen">
        {/* Ultra-slim 48px single-row header */}
        <header className="m-chat-header">
          <button
            type="button"
            className="m-icon-btn"
            onClick={() => {
              setRecapOpen(false);
              setShowMoreSheet(false);
              setShowOptSheet(false);
              onCloseWork();
            }}
            aria-label="返回"
          >
            ←
          </button>
          <div className="m-chat-title-wrap" onClick={() => { setMoreTab("actions"); setShowMoreSheet(true); }}>
            <div className="m-chat-title">
              <span className={`m-dot st-${displaySelectedState}`} />
              <span>{selectedItem.title}</span>
            </div>
            <div className="m-chat-sub">
              {selectedItem.source_type === "codex" ? "Codex" : selectedItem.source_type === "opencode" ? "OpenCode" : selectedItem.source_type === "kiro" ? "Kiro" : selectedItem.source_type === "agy" ? "agy" : "手动"} ·{" "}
              {statusText}
            </div>
          </div>
          <div className="m-chat-actions">
            {selectedItem.cwd && (
              <button
                type="button"
                className="m-icon-btn"
                onClick={() => onPreviewMedia?.(selectedItem.cwd)}
                title="浏览目录结果画廊（图片/EXR/HTML）"
                aria-label="结果画廊"
              >
                🖼
              </button>
            )}
            {selectedItem.source_type === "manual" ? (
              <button type="button" className="btn btn-xs btn-primary" onClick={() => onConvertManualToAgent(selectedItem)}>
                🚀 转 Agent
              </button>
            ) : isAgentSource(selectedItem) && isHibernatedItem(selectedItem) ? (
              <button type="button" className="btn btn-xs btn-primary" onClick={() => onWake(selectedItem.work_id)}>
                ⚡ 唤醒
              </button>
            ) : w?.status === "running" ? (
              <button type="button" className="btn btn-xs btn-danger" onClick={() => onCancel(selectedItem.work_id)}>
                ⏹
              </button>
            ) : null}
            <button
              type="button"
              className="m-icon-btn"
              onClick={() => {
                setMoreTab("actions");
                setConfirmDel(false);
                setShowMoreSheet(true);
              }}
              aria-label="更多"
            >
              ⋯
            </button>
          </div>
        </header>

        {/* Error state quick cross-engine handoff bar */}
        {selectedItem.source_type !== "manual" && (selectedItem.state === "error" || w?.status === "error") && (
          <div className="m-error-handoff-bar">
            <span className="m-error-handoff-text">
              ✗ {w?.last_error || w?.status_detail || "当前会话异常或额度受限"}
            </span>
            <button
              type="button"
              className="btn btn-xs btn-primary"
              disabled={handoffJobs?.[selectedItem.work_id]?.status === "running"}
              onClick={() =>
                onOpenHandoff?.(selectedItem, {
                  targetEngine: pickAlternativeEngine(selectedItem.source_type, snapshot),
                  directFallback: true,
                })
              }
            >
              🔀 换其他引擎接力
            </button>
          </div>
        )}

        {/* Slim 1-line collapsible memo strip (only shown when a memo is saved) */}
        {sessionDetail && sessionDetail.recap_source === "memory" && sessionDetail.recap_one_line && (
          <div className={`m-recap-strip ${recapOpen ? "open" : ""}`} onClick={() => setRecapOpen((v) => !v)}>
            <div className="m-recap-line">
              <span className="recap-pill-sm">备忘</span>
              <span className="m-recap-text">{sessionDetail.recap_one_line}</span>
              <span className="m-recap-chev">{recapOpen ? "▴" : "▾"}</span>
            </div>
            {recapOpen && sessionDetail.recap_paragraph && <div className="m-recap-body">{sessionDetail.recap_paragraph}</div>}
          </div>
        )}

        {/* Interactive Permission Prompt if auto-approve is off */}
        {w?.pending_permission && (
          <div className="m-perm-bar">
            <div className="pq-item-q">🔐 等待批准：{w.pending_permission.tool_title}</div>
            <div className="pq-opts">
              {(w.pending_permission.options || []).map((o) => (
                <button
                  key={o.option_id}
                  type="button"
                  className="pq-opt-btn"
                  onClick={() => onResolvePermission(selectedItem.work_id, w.pending_permission.perm_id, o.option_id)}
                >
                  {o.name || o.kind}
                </button>
              ))}
            </div>
          </div>
        )}

        {/* Main Chat Timeline or Manual Card Convert Panel */}
        {selectedItem.source_type === "manual" ? (
          <div className="manual-convert-wrap" style={{ padding: 14 }}>
            <div className="manual-convert-card">
              <h3>📝 手动任务卡</h3>
              <p className="muted-sm">
                准备好交给 AI 时，点下方即可<strong>就地转为 agy / Codex 会话</strong>，自动继承现状备注与所有草稿。
              </p>
              {selectedItem.memory?.current_status_note && (
                <div className="manual-note-preview">
                  <strong>现状：</strong>
                  {selectedItem.memory.current_status_note}
                </div>
              )}
              {draftIdeas.length > 0 && (
                <div className="manual-note-preview">
                  <strong>草稿（{draftIdeas.length}）：</strong>
                  {draftIdeas.map((d) => d.text).join(" / ")}
                </div>
              )}
              <div className="card-quick-actions" style={{ marginTop: 6 }}>
                <button type="button" className="btn btn-primary" onClick={() => onConvertManualToAgent(selectedItem)}>
                  🚀 转为 agy / Codex 会话
                </button>
                <button
                  type="button"
                  className="btn btn-ghost"
                  onClick={() => {
                    setMoreTab("memory");
                    setShowMoreSheet(true);
                  }}
                >
                  ✏️ 编辑草稿
                </button>
              </div>
            </div>
          </div>
        ) : (
          <MessageList
            messages={sessionDetail?.messages || []}
            hasMoreOlder={Boolean(sessionDetail?.has_more)}
            totalMessages={Number(sessionDetail?.total_messages || 0)}
            loadingOlder={loadingOlderMessages}
            onLoadOlder={onLoadOlderMessages}
            onCopyText={onCopyText}
            onLocalLink={onLocalLink}
            onPreviewMedia={onPreviewMedia}
            scrollSignal={selectedItem.work_id}
            onNearBottomChange={handleNearBottomChange}
            scrollBottomTick={scrollBottomTick}
            bottomPadPx={composerHeight + 10}
            extraClass="m-chat-scroll"
          />
        )}

        {/* Floating Jump-to-Bottom / Reply pill when composer slides away while reading */}
        {selectedItem.source_type !== "manual" && !composerVisible && (
          <button
            type="button"
            className="m-jump-reply-fab"
            onClick={() => setScrollBottomTick((n) => n + 1)}
            aria-label="回到底部并回复"
          >
            ↓ 回复
          </button>
        )}

        {/* Auto-hiding Mobile Bottom Composer (visible at bottom, slides out smoothly when reading upward) */}
        {selectedItem.source_type !== "manual" && (
          <div ref={setComposerEl} className={`m-composer m-composer-float ${composerVisible ? "is-open" : "is-hidden"}`}>
            {!isRun && (
              <PredictionBar
                key={selectedItem.work_id}
                compact={true}
                prediction={predictionsState?.predictions?.[selectedItem.work_id]}
                predicting={(predictionsState?.predicting_ids || []).includes(selectedItem.work_id)}
                onFill={(txt) => {
                  pickedPredRef.current = txt;
                  setPromptText(txt);
                }}
                onSendDirect={(txt) => handleSendSession(txt, "accepted_direct")}
                onParkSession={async () => {
                  await onHibernate(selectedItem.work_id);
                  onStyleFeedback?.(selectedItem.work_id, {
                    outcome: "accepted_direct",
                    chosen_text: "[休眠放一放]",
                    actual_user_text: "[休眠放一放]",
                    title: selectedItem.title,
                    project: selectedItem.project,
                  });
                }}
                onDismiss={() =>
                  onStyleFeedback?.(selectedItem.work_id, {
                    outcome: "dismissed",
                    title: selectedItem.title,
                    project: selectedItem.project,
                  })
                }
                onRefresh={() => onRefreshPrediction?.(selectedItem.work_id)}
              />
            )}
            {pendingImages.length > 0 && (
              <div className="composer-images-bar">
                {pendingImages.map((img) => (
                  <div key={img.id} className="img-thumb-wrap">
                    <img src={img.dataUrl} alt={img.name} />
                    <button
                      type="button"
                      className="img-thumb-rm"
                      onClick={() => setPendingImages((prev) => prev.filter((x) => x.id !== img.id))}
                    >
                      ×
                    </button>
                  </div>
                ))}
              </div>
            )}

            {queuedIdeas.length > 0 && (
              <div className="queue-strip compact">
                {queuedIdeas.map((q) => (
                  <div key={q.id} className="queue-strip-row">
                    <span className="queue-idx">{isRun ? `⏳ 跑完发` : `⏳ 待发`}</span>
                    {(q.images || []).length > 0 && (
                      <span className="queue-imgs">
                        {q.images.slice(0, 2).map((im, ii) => (
                          <img key={ii} src={appUrl(im.url)} alt={im.name || "图"} className="queue-thumb" />
                        ))}
                        {q.images.length > 2 && <span className="queue-img-more">+{q.images.length - 2}</span>}
                      </span>
                    )}
                    <span className="queue-text">{q.text || `[图片×${(q.images || []).length}]`}</span>
                    <div className="queue-row-btns">
                      {!isRun && (
                        <button
                          type="button"
                          className="btn btn-xs btn-primary"
                          onClick={async () => {
                            await onSendPrompt(selectedItem.work_id, {
                              prompt: q.text || "",
                              images: (q.images || []).map((im) => ({
                                mime_type: im.mime_type || "image/png",
                                url: im.url || "",
                                data: "",
                                name: im.name || "",
                              })),
                              model: selectedItem.model || null,
                              mode: selectedItem.mode || "auto",
                              idea_id: q.id,
                              auto_approve: Boolean(selectedItem.memory?.auto_approve ?? true),
                            });
                          }}
                        >
                          发
                        </button>
                      )}
                      <button type="button" className="btn btn-xs btn-ghost" onClick={() => onRecallQueued(selectedItem.work_id, q.id)}>
                        撤回
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}

            {(draftIdeas.length > 0 || promptText.trim() || pendingImages.length > 0) && (
              <div className="m-idea-strip">
                {(promptText.trim() || pendingImages.length > 0) && (
                  <button
                    type="button"
                    className="m-save-draft-pill"
                    onClick={async () => {
                      const ok = await onAddIdea(selectedItem.work_id, promptText.trim(), pendingImages);
                      if (ok !== false) {
                        setPromptText("");
                        setPendingImages([]);
                      }
                    }}
                  >
                    + 存草稿
                  </button>
                )}
                {draftIdeas.map((idea) => (
                  <div key={idea.id} className="draft-chip">
                    <button
                      type="button"
                      className="draft-chip-main"
                      onClick={() => handlePopDraftMobile(idea)}
                    >
                      💡 {(idea.images || []).length > 0 ? `🖼×${idea.images.length} ` : ""}
                      {idea.text ? idea.text.slice(0, 22) : "图片草稿"}
                    </button>
                    {isRun && (
                      <button
                        type="button"
                        className="draft-chip-act"
                        onClick={() => onPushDraftToQueue(selectedItem.work_id, idea.id)}
                        title="排队发"
                      >
                        ⏳
                      </button>
                    )}
                    <button
                      type="button"
                      className="draft-chip-act del"
                      onClick={() => onDeleteIdea(selectedItem.work_id, idea.id)}
                      title="删除"
                    >
                      ×
                    </button>
                  </div>
                ))}
              </div>
            )}

            {showOptSheet && (
              <div className="m-opt-popover">
                <div className="m-opt-row">
                  <span>模型</span>
                  <select
                    value={selectedItem.model || ""}
                    onChange={(e) => onPatchMemory(selectedItem.work_id, { model: e.target.value })}
                  >
                    <option value="">默认</option>
                    {models.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.name}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="m-opt-row">
                  <span>模式</span>
                  <select
                    value={selectedItem.mode || "auto"}
                    onChange={(e) => onPatchMemory(selectedItem.work_id, { mode: e.target.value })}
                  >
                    {modes.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.name}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="m-opt-checks">
                  <label className="inline-check">
                    <input
                      type="checkbox"
                      checked={Boolean(selectedItem.memory?.auto_approve ?? true)}
                      onChange={(e) => onPatchMemory(selectedItem.work_id, { auto_approve: e.target.checked })}
                    />
                    <span>自动放行权限</span>
                  </label>
                </div>
              </div>
            )}

            <div className="m-composer-row">
              <input
                ref={fileInputRef}
                type="file"
                accept="image/*"
                multiple
                className="hidden"
                onChange={(e) => {
                  handleAttachFiles(e.target.files);
                  e.target.value = "";
                }}
              />
              <button type="button" className="m-icon-btn" onClick={() => fileInputRef.current?.click()} title="贴图">
                🖼
              </button>
              <textarea
                className="m-input"
                rows={1}
                value={promptText}
                onFocus={() => setComposerFocused(true)}
                onBlur={() => setComposerFocused(false)}
                onChange={(e) => setPromptText(e.target.value)}
                placeholder={isRun ? "运行中… 输入后可排队发" : "发消息给 Agent…"}
              />
              <button
                type="button"
                className={`m-icon-btn ${showOptSheet ? "active" : ""}`}
                onClick={() => setShowOptSheet((v) => !v)}
                title="模型与选项"
              >
                ⚙
              </button>
              <button
                type="button"
                className="btn btn-primary m-send-btn"
                disabled={sending || (!promptText.trim() && pendingImages.length === 0)}
                onClick={() => handleSendSession()}
              >
                {sending ? "…" : isRun ? "⏳ 排队" : "发送"}
              </button>
            </div>
          </div>
        )}

        {/* `⋯` Bottom Sheet for Metadata, Actions & Memory/Ideas */}
        {showMoreSheet && (
          <div className="modal-backdrop" {...moreSheetBackdrop}>
            <div className="modal m-sheet">
              <div className="modal-head">
                <h3>会话管理</h3>
                <button type="button" className="btn btn-sm btn-icon" onClick={() => setShowMoreSheet(false)}>
                  ✕
                </button>
              </div>
              <div className="modal-tabs">
                <button type="button" className={`mtab ${moreTab === "actions" ? "active" : ""}`} onClick={() => setMoreTab("actions")}>
                  ⚙️ 操作与信息
                </button>
                <button type="button" className={`mtab ${moreTab === "memory" ? "active" : ""}`} onClick={() => setMoreTab("memory")}>
                  🧠 记忆 & 草稿箱
                </button>
              </div>
              <div className="modal-body" style={{ maxHeight: "68dvh", overflowY: "auto" }}>
                {moreTab === "actions" ? (
                  <>
                    <label className="field-label">标题</label>
                    <input
                      type="text"
                      defaultValue={selectedItem.title}
                      onBlur={(e) => {
                        const v = e.target.value.trim();
                        if (v && v !== selectedItem.title) onPatchMemory(selectedItem.work_id, { title: v });
                      }}
                    />
                    <div className="two-col">
                      <div>
                        <label className="field-label">项目</label>
                        <input
                          type="text"
                          defaultValue={selectedItem.project}
                          onBlur={(e) => {
                            const v = e.target.value.trim();
                            if (v !== selectedItem.project) onPatchMemory(selectedItem.work_id, { project: v });
                          }}
                        />
                      </div>
                      <div>
                        <label className="field-label">优先级</label>
                        <select
                          value={selectedItem.memory?.priority || "normal"}
                          onChange={(e) => onPatchMemory(selectedItem.work_id, { priority: e.target.value })}
                        >
                          <option value="high">高</option>
                          <option value="normal">普通</option>
                          <option value="low">低</option>
                        </select>
                      </div>
                    </div>
                    <div className="m-sheet-btn-grid">
                      {selectedItem.cwd && (
                        <button
                          type="button"
                          className="btn btn-primary"
                          onClick={() => {
                            setShowMoreSheet(false);
                            onPreviewMedia?.(selectedItem.cwd);
                          }}
                        >
                          🖼 浏览目录结果画廊
                        </button>
                      )}
                      {selectedItem.source_type !== "manual" && (
                        <button
                          type="button"
                          className="btn btn-ghost"
                          disabled={Boolean(forkingWorkId)}
                          onClick={() => {
                            setShowMoreSheet(false);
                            onForkManaged?.(selectedItem);
                          }}
                        >
                          {forkingWorkId === selectedItem.work_id ? "🔀 正在分支…" : "🔀 分支新聊 (Fork)"}
                        </button>
                      )}
                      {selectedItem.source_type !== "manual" && (
                        <button
                          type="button"
                          className={`btn ${
                            collabMap?.[selectedItem.work_id]?.mode === "collab" ? "btn-handoff-suggest" : "btn-ghost"
                          }`}
                          onClick={() => {
                            setShowMoreSheet(false);
                            onOpenCollab?.(selectedItem);
                          }}
                        >
                          {collabMap?.[selectedItem.work_id]?.mode === "collab"
                            ? "👥 协作设置（当前：协作 Session）"
                            : "👥 转换为协作 Session"}
                        </button>
                      )}
                      {selectedItem.source_type !== "manual" && (
                        <button
                          type="button"
                          className={`btn ${
                            selectedItem.state === "error" ||
                            w?.status === "error" ||
                            getHandoffSuggestion(selectedItem)
                              ? "btn-handoff-suggest"
                              : "btn-ghost"
                          }`}
                          disabled={handoffJobs?.[selectedItem.work_id]?.status === "running"}
                          onClick={() => {
                            setShowMoreSheet(false);
                            onOpenHandoff?.(selectedItem);
                          }}
                        >
                          {handoffJobs?.[selectedItem.work_id]?.status === "running"
                            ? "⏳ 正在交接…"
                            : "🔁 交接开新（支持换引擎）"}
                        </button>
                      )}
                      {selectedItem.source_type === "manual" && (
                        <button
                          type="button"
                          className="btn btn-primary"
                          onClick={() => {
                            setShowMoreSheet(false);
                            onConvertManualToAgent(selectedItem);
                          }}
                        >
                          🚀 转为 Agent 会话
                        </button>
                      )}
                      {isHibernatedItem(selectedItem) ? (
                        <button
                          type="button"
                          className="btn btn-primary"
                          onClick={() => {
                            setShowMoreSheet(false);
                            onWake(selectedItem.work_id);
                          }}
                        >
                          {selectedItem.source_type === "manual" ? "⚡ 恢复活跃" : "⚡ 唤醒回活跃区"}
                        </button>
                      ) : (
                        <button
                          type="button"
                          className="btn btn-ghost"
                          onClick={() => {
                            setShowMoreSheet(false);
                            onHibernate(selectedItem.work_id);
                          }}
                        >
                          💤 休眠（放一放）
                        </button>
                      )}
                      <button
                        type="button"
                        className="btn btn-ghost"
                        onClick={() => {
                          setShowMoreSheet(false);
                          onRemoveManaged(selectedItem.work_id);
                        }}
                      >
                        移出列表
                      </button>
                      <button
                        type="button"
                        className="btn btn-danger"
                        onClick={() => {
                          if (!confirmDel) {
                            setConfirmDel(true);
                            return;
                          }
                          setShowMoreSheet(false);
                          onDeletePermanent(selectedItem);
                        }}
                      >
                        {confirmDel ? "再点确认永久删除" : "🗑 永久删除"}
                      </button>
                    </div>
                  </>
                ) : (
                  <SessionMemoryPanel
                    item={selectedItem}
                    onSaveMemory={onPatchMemory}
                    onAddIdea={onAddIdea}
                    onPopDraft={handlePopDraftMobile}
                    onPushDraftToQueue={onPushDraftToQueue}
                    onRecallQueued={onRecallQueued}
                    onDeleteIdea={onDeleteIdea}
                  />
                )}
              </div>
            </div>
          </div>
        )}
      </div>
    );
  }

  // --- Full-Screen Mobile Radar Notice Board View ---
  if (navTab === "radar") {
    return (
      <div className="m-screen">
        <header className="m-topbar">
          <div className="m-brand">
            <img src={brand.avatar} alt={brand.name} className="brand-avatar sm" />
            <div>
              <div className="m-brand-name">📡 聊天提示板</div>
              <div className="m-brand-sub">远程触发家里电脑 Codex 扫微信 / QQ</div>
            </div>
          </div>
          <div className="m-top-actions">
            {radar?.scanning ? (
              <button type="button" className="btn btn-xs btn-danger" onClick={onCancelRadarScan}>
                ⏹ 停止
              </button>
            ) : (
              <button type="button" className="btn btn-xs btn-primary" onClick={() => onTriggerRadarScan()}>
                📡 扫一下
              </button>
            )}
          </div>
        </header>

        <div className="m-inbox-list" style={{ padding: "10px 10px calc(76px + env(safe-area-inset-bottom))" }}>
          <RadarBoard
            radar={radar}
            codexModels={snapshot?.codex_models || []}
            compact={false}
            onTriggerScan={onTriggerRadarScan}
            onCancelScan={onCancelRadarScan}
            onSaveConfig={onSaveRadarConfig}
            onClearWatermarks={onClearRadarWatermarks}
            onDispatchAgent={onDispatchRadarItem}
            onConvertManual={onConvertRadarManual}
            onDismissItem={onDismissRadarItem}
            onDeleteItem={onDeleteRadarItem}
          />
        </div>

        <MobileBottomDock
          navTab={navTab}
          attnCount={visibleAttnCount}
          radarCount={radar?.counts?.pending || 0}
          radarScanning={Boolean(radar?.scanning)}
          a2aUnreadCount={a2aUnreadCount}
          onSwitchTab={(t) => {
            setNavTab(t);
            if (t === "assistant") onOpenChatTab();
          }}
          onNew={() => onOpenNewModal("fresh")}
          onSettings={onOpenSettings}
          assistantTabLabel={brand.shortTab}
        />
      </div>
    );
  }

  // --- Full-Screen Mobile Zhongling Assistant View ---
  if (navTab === "assistant") {
    const effAsstEng = assistantEngineCfg?.effective_engine || "agy";
    const asstEngLabel =
      effAsstEng === "codex" ? "⚡ Codex" : effAsstEng === "opencode" ? "🧩 OpenCode" : "🐝 agy";
    const activeOcModel = assistantEngineCfg?.opencode_model || "";
    return (
      <div className="m-screen">
        <header className="m-topbar">
          <div className="m-brand">
            <img src={brand.avatar} alt={brand.name} className="brand-avatar sm" />
            <div className="m-brand-text">
              <div className="m-brand-name">{brand.assistantName}</div>
              <div className="m-brand-sub">
                {asstEngLabel}
                {effAsstEng === "opencode" && activeOcModel ? ` · ${activeOcModel}` : ""}
              </div>
            </div>
          </div>
          <div className="m-top-actions">
            {effAsstEng === "agy" && (
              <button type="button" className="btn btn-xs btn-primary" onClick={() => onOpenVoiceCall?.()} title="车载/免提语音聊">
                📞 语音
              </button>
            )}
            <button
              type="button"
              className={`btn btn-xs ${a2aUnreadCount > 0 ? "btn-accent" : "btn-ghost"}`}
              onClick={onOpenA2A}
              title="助理间通信 (SAP/1)"
            >
              ✉️{a2aUnreadCount > 0 ? <span className="a2a-nav-badge">{a2aUnreadCount > 99 ? "99+" : a2aUnreadCount}</span> : null}
            </button>
          </div>
        </header>

        <div className="m-quick-chips">
          <select
            className="m-chip-btn"
            aria-label="切换助理引擎"
            value={assistantEngineCfg?.engine || "auto"}
            onChange={(e) => onChangeAssistantEngine?.({ engine: e.target.value })}
          >
            <option value="auto">自动 ({asstEngLabel})</option>
            <option value="agy">🐝 agy</option>
            <option value="codex">⚡ Codex</option>
            <option value="opencode">🧩 OpenCode</option>
          </select>
          {effAsstEng === "opencode" && (
            <select
              className="m-chip-btn"
              aria-label="切换 OpenCode 助理模型"
              value={activeOcModel}
              onChange={(e) => onChangeAssistantEngine?.({ opencode_model: e.target.value })}
            >
              <option value="">
                {opencodeModelsLoading && opencodeModels.length === 0 ? "探测模型中…" : "OpenCode 默认模型"}
              </option>
              {activeOcModel && !opencodeModels.some((m) => m.id === activeOcModel) && (
                <option value={activeOcModel}>{activeOcModel}</option>
              )}
              {opencodeModels.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name}
                </option>
              ))}
            </select>
          )}
          <button type="button" className="m-chip-btn" disabled={chatBusy} onClick={onRunBriefing}>
            ✨ 巡检简报
          </button>
          <button
            type="button"
            className="m-chip-btn"
            disabled={chatBusy}
            onClick={() => onSendChat("看看我还有哪些未托管的 agy / Codex / OpenCode session")}
          >
            📂 查未托管
          </button>
          <button
            type="button"
            className="m-chip-btn"
            disabled={chatBusy}
            onClick={() => onSendChat("现在哪些会话在等我回复？给我排个优先级")}
          >
            🔔 谁在等我
          </button>
          <button type="button" className="m-chip-btn" onClick={() => onOpenPersona?.()}>
            🎙 语气
          </button>
          <button type="button" className="m-chip-btn" onClick={onOpenStyleMirror}>
            🧠 镜像
          </button>
          <button type="button" className="m-chip-btn" onClick={onClearChat}>
            🧹 清空
          </button>
        </div>

        <WatchersStrip watchers={watchers} onCancelWatcher={onCancelWatcher} compact={true} />

        <div
          ref={chatScrollRef}
          className="chat-messages"
          style={{ flex: 1 }}
          onScroll={(e) => {
            const el = e.currentTarget;
            chatStickBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 64;
          }}
          onClick={(e) => {
            const localLink = e.target.closest("a.md-local-link, a[href^='file:']");
            if (localLink) {
              e.preventDefault();
              onLocalLink?.(localLink.dataset.localUrl || localLink.getAttribute("href"), false);
            }
          }}
        >
          <AssistantChatTimeline
            messages={chatMessages}
            streamingMessage={chatStreaming}
            running={chatBusy}
            statusDetail={chatStatusDetail}
            undercover={undercover}
          />
        </div>

        <form
          className="m-composer"
          style={{ paddingBottom: "calc(64px + env(safe-area-inset-bottom))" }}
          onSubmit={(e) => {
            e.preventDefault();
            if ((!chatInput.trim() && chatAtts.length === 0) || chatUploading) return;
            const txt = chatInput.trim();
            const atts = chatAtts;
            setChatInput("");
            setChatAtts([]);
            onSendChat(txt, atts, { interruptIfRunning: chatBusy });
          }}
        >
          <AssistantAttachmentsPreview
            attachments={chatAtts}
            onRemove={(id) => setChatAtts((prev) => prev.filter((a) => (a.id || a.url) !== id))}
          />
          <div className="m-composer-row">
            <input
              ref={chatFileInputRef}
              type="file"
              accept="audio/*,image/*,.mp3,.wav,.m4a,.flac,.ogg,.aac,.opus"
              multiple
              style={{ display: "none" }}
              onChange={(e) => {
                handleAddChatFilesMobile(e.target.files);
                e.target.value = "";
              }}
            />
            <button
              type="button"
              className="m-icon-btn"
              disabled={chatUploading}
              onClick={() => chatFileInputRef.current?.click()}
              title="上传歌曲/音频或图片"
              aria-label="上传歌曲或图片"
            >
              {chatUploading ? "…" : "🎵"}
            </button>
            <textarea
              className="m-input"
              rows={1}
              value={chatInput}
              onChange={(e) => setChatInput(e.target.value)}
              placeholder="闲聊、发首歌给我听，或直接吩咐…"
            />
            {chatBusy && (
              <button type="button" className="btn btn-danger m-send-btn" onClick={onCancelChat} title="停止当前生成/等待">
                ⏹
              </button>
            )}
            {(!chatBusy || chatInput.trim() || chatAtts.length > 0) && (
              <button
                type="submit"
                className="btn btn-primary m-send-btn"
                disabled={chatUploading || (!chatInput.trim() && chatAtts.length === 0)}
                title={chatBusy ? "打断当前等待并发送新消息" : "发送"}
              >
                发送
              </button>
            )}
          </div>
        </form>

        <MobileBottomDock
          navTab={navTab}
          attnCount={visibleAttnCount}
          radarCount={radar?.counts?.pending || 0}
          radarScanning={Boolean(radar?.scanning)}
          a2aUnreadCount={a2aUnreadCount}
          onSwitchTab={(t) => {
            setNavTab(t);
            if (t === "assistant") onOpenChatTab();
          }}
          onNew={() => onOpenNewModal("fresh")}
          onSettings={onOpenSettings}
          assistantTabLabel={brand.shortTab}
        />
      </div>
    );
  }

  // --- Mobile Home: Clean Native-Style Session Inbox ---
  return (
    <div className="m-screen">
      <header className="m-topbar">
        <div className="m-brand">
          <img src={brand.avatar} alt={brand.name} className="brand-avatar sm" />
          <div className="m-brand-text">
            <div className="m-brand-name">
              <span className="m-brand-title">{brand.name}</span>
              <span className={`conn-dot ${connected ? "online" : ""}`} />
            </div>
            <div className="m-brand-sub" title={syncText}>
              {!connected ? "连接中…" : appVersion || "在线"}
            </div>
          </div>
        </div>
        <div className="m-top-actions">
          <button
            type="button"
            className={`m-icon-btn ${a2aUnreadCount > 0 ? "has-badge" : ""}`}
            onClick={onOpenA2A}
            title="站内信"
          >
            ✉️{a2aUnreadCount > 0 ? <span className="a2a-nav-badge">{a2aUnreadCount > 99 ? "99+" : a2aUnreadCount}</span> : null}
          </button>
          <button
            type="button"
            className={`usage-pill-btn compact ${usageData?.summary?.low_alert ? "is-low" : ""}`}
            onClick={onOpenUsage}
            title={formatUsagePillTitle(usageData)}
          >
            {formatUsagePillText(usageData, true)}
          </button>
          <PluginToolbarSlot items={pluginToolbarItems} compact={true} />
          <button
            type="button"
            className={`m-icon-btn ${undercover ? "is-undercover" : ""}`}
            onClick={onToggleUndercover}
            title={undercover ? "卧底模式已开启（点击恢复）" : "开启卧底模式"}
          >
            {undercover ? "👓" : "🕶️"}
          </button>
        </div>
      </header>

      {(drainState?.armed || drainState?.phase === "restarting") && (
        <div className={`drain-banner compact ${drainState.phase === "countdown" ? "is-countdown" : ""}`}>
          <div className="drain-banner-text">
            {drainState.phase === "restarting" ? (
              <span>🔄 正在无感重启 3722 Daemon…</span>
            ) : drainState.phase === "countdown" ? (
              <span>
                🕒 全员空闲，<strong>{Math.max(1, (drainState.quiet_window_sec || 12) - (drainState.idle_elapsed_sec || 0))}s</strong> 后自动重启…
              </span>
            ) : (
              <span>
                🕒 已预约跑完重启 · 等 {drainState.busy_count || 0} 个任务
                {drainState.queued_count > 0 ? ` + ${drainState.queued_count} 排队` : ""}
              </span>
            )}
          </div>
          {drainState.phase !== "restarting" && (
            <button type="button" className="btn btn-xs btn-ghost" onClick={onCancelDrain}>
              取消
            </button>
          )}
        </div>
      )}

      <WatchersStrip watchers={watchers} onCancelWatcher={onCancelWatcher} compact={true} />

      {/* Clean single-row filter pills */}
      <div className="m-filter-bar">
        {[
          ["attention", `🔔 待处理${visibleAttnCount ? ` (${visibleAttnCount})` : ""}`],
          ["all", `活跃 (${activeCount})`],
          ["running", `⚡ 运行中${counts.running ? ` (${counts.running})` : ""}`],
          ["collab", `👥 多人${collabCount ? ` (${collabCount})` : ""}`],
          ["ideas", "💡 有草稿"],
          ["hibernated", `💤 已休眠${hibernatedCount ? ` (${hibernatedCount})` : ""}`],
        ].map(([key, label]) => (
          <button
            key={key}
            type="button"
            className={`m-filter-pill ${filterTab === key ? "active" : ""} ${key === "attention" && visibleAttnCount > 0 ? "warn" : ""}`}
            onClick={() => setFilterTab(key)}
          >
            {label}
          </button>
        ))}
        <button
          type="button"
          className={`m-filter-pill m-filter-toggle ${showManual ? "is-on" : ""}`}
          onClick={toggleShowManual}
        >
          {showManual ? "✓ " : ""}📝 显示手动{manualCount > 0 ? ` (${manualCount})` : ""}
        </button>
      </div>

      <div className="m-search-bar">
        <input type="search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="搜索会话、项目或内容…" />
      </div>

      {/* Unified Clean Inbox List (zero duplicate cards!) */}
      <div className="m-inbox-list">
        {filterTab === "collab" && (
          <a className="btn btn-primary" href={appUrl("?chatgroup=")}># 多 Agent 群聊 · 创建或加入</a>
        )}
        {visibleExternalCollab.map((rm) => (
              <div
                key={`m-ext-collab-${rm.token}`}
                className="m-inbox-row is-external-collab"
                onClick={() => onOpenJoinedCollab?.(rm)}
              >
                <div className="m-inbox-top">
                  <span className="m-inbox-title">👥 {rm.title || rm.token}</span>
                  <button
                    type="button"
                    className="btn btn-xs btn-ghost"
                    onClick={(e) => {
                      e.stopPropagation();
                      onRemoveJoinedCollab?.(rm.token);
                    }}
                  >
                    ✕
                  </button>
                </div>
                <div className="m-inbox-meta">
                  <span className="m-eng-tag collab">外部协作</span>
                  <span className="m-proj-name">房主：{rm.host_node_id}</span>
                  <span className="m-state-txt">
                    · {!rm.active ? "已结束" : rm.host_online ? "在线" : "房主离线"}
                  </span>
                </div>
                <div className="m-inbox-snip">
                  {rm.active ? "点击直接回到该协作 Session 继续对话" : "房主已结束协作，点右侧 ✕ 移出"}
                </div>
              </div>
            ))}
        {items.length === 0 && visibleExternalCollab.length === 0 ? (
          <div className="m-empty-box">
            <img src={brand.avatar} alt={brand.name} className="empty-avatar" />
            <h3>{brand.name}已就位</h3>
            <p className="muted-sm">还没有进行中的对话，点下方「新建」开始吧。</p>
            <button type="button" className="btn btn-primary" onClick={() => onOpenNewModal("fresh")}>
              ✨ 新建对话
            </button>
          </div>
        ) : filteredItems.length === 0 && visibleExternalCollab.length === 0 ? (
          <div className="empty-state" style={{ margin: 16 }}>
            {filterTab === "attention" ? "✨ 当前没有等待你输入的会话" : "当前筛选下没有会话"}
          </div>
        ) : (
          filteredItems.map((it) => {
            const hibernated = isHibernatedItem(it);
            const displayState = hibernated ? "hibernated" : it.state;
            const snippet = it.memory?.recap_one_line || it.last_agent_preview || it.last_user_preview || "空白会话，点开直接聊";
            const handoffHint = getHandoffSuggestion(it);
            const hJob = handoffJobs?.[it.work_id];
            const hRunning = hJob?.status === "running";
            return (
              <div
                key={it.work_id}
                className={`m-inbox-row ${it.source_type !== "manual" && !hibernated && it.needs_attention ? "is-attn" : ""} ${displayState === "running" ? "is-run" : ""}`}
                onClick={() => {
                  setRecapOpen(false);
                  onSelectWork(it.work_id);
                }}
              >
                <span className={`m-dot st-${displayState}`} />
                <div className="m-inbox-body">
                  <div className="m-inbox-top">
                    <span className="m-inbox-title">{it.title}</span>
                    <span className="m-inbox-time">{fmtRelative(it.updated_at)}</span>
                  </div>
                  <div className="m-inbox-meta">
                    <span className={`m-eng-tag ${it.source_type === "codex" ? "codex" : it.source_type === "opencode" ? "opencode" : it.source_type === "kiro" ? "kiro" : "agy"}`}>
                      {it.source_type === "codex" ? "Codex" : it.source_type === "opencode" ? "OpenCode" : it.source_type === "kiro" ? "Kiro" : it.source_type === "agy" ? "agy" : "手动"}
                    </span>
                    <span className="m-proj-name">{it.project}</span>
                    <span className="m-state-txt">· {STATE_LABELS[displayState] || displayState}</span>
                  </div>
                  <div className="m-inbox-snippet">{snippet}</div>
                  {hRunning ? (
                    <div className="m-handoff-hint is-running" onClick={(e) => e.stopPropagation()}>
                      ⏳ {hJob.phase_label || "正在交接…"}
                    </div>
                  ) : it.source_type !== "manual" && (it.state === "error" || it.worker?.status === "error") ? (
                    <button
                      type="button"
                      className="m-handoff-hint is-error"
                      onClick={(e) => {
                        e.stopPropagation();
                        onOpenHandoff?.(it, {
                          targetEngine: pickAlternativeEngine(it.source_type, snapshot),
                          directFallback: true,
                        });
                      }}
                    >
                      ⚠️ 会话异常 · 换其他引擎接力 →
                    </button>
                  ) : handoffHint ? (
                    <button
                      type="button"
                      className="m-handoff-hint"
                      onClick={(e) => {
                        e.stopPropagation();
                        onOpenHandoff?.(it);
                      }}
                    >
                      🔁 对话较长（{handoffHint.short}）· 可交接开新
                    </button>
                  ) : null}
                </div>
                {hibernated ? (
                  <button
                    type="button"
                    className="btn btn-xs btn-primary m-wake-mini"
                    title={it.source_type === "manual" ? "恢复到活跃区" : "唤醒并回到活跃区"}
                    onClick={(e) => {
                      e.stopPropagation();
                      onWake(it.work_id);
                    }}
                  >
                    ⚡
                  </button>
                ) : it.source_type === "manual" ? (
                  <button
                    type="button"
                    className="btn btn-xs btn-primary m-wake-mini"
                    title="转为 Agent 会话"
                    onClick={(e) => {
                      e.stopPropagation();
                      onConvertManualToAgent(it);
                    }}
                  >
                    🚀
                  </button>
                ) : (
                  <span className="m-chev">›</span>
                )}
              </div>
            );
          })
        )}
      </div>

      <MobileBottomDock
        navTab={navTab}
        attnCount={visibleAttnCount}
        radarCount={radar?.counts?.pending || 0}
        radarScanning={Boolean(radar?.scanning)}
        onSwitchTab={(t) => {
          setNavTab(t);
          if (t === "assistant") onOpenChatTab();
        }}
        onNew={() => onOpenNewModal("fresh")}
        onSettings={onOpenSettings}
        assistantTabLabel={brand.shortTab}
        a2aUnreadCount={a2aUnreadCount}
      />
    </div>
  );
}

function MobileBottomDock({ navTab, attnCount, radarCount, radarScanning, a2aUnreadCount = 0, onSwitchTab, onNew, onSettings, assistantTabLabel = "助理" }) {
  return (
    <nav className="m-bottom-dock five-cols" aria-label="移动端导航">
      <button type="button" className={`mnav-btn ${navTab === "inbox" ? "active" : ""}`} onClick={() => onSwitchTab("inbox")}>
        <span className="mnav-ico">
          💬
          {attnCount > 0 && <em className="mnav-badge">{attnCount > 99 ? "99+" : attnCount}</em>}
        </span>
        <span>会话</span>
      </button>
      <button type="button" className={`mnav-btn ${navTab === "radar" ? "active" : ""}`} onClick={() => onSwitchTab("radar")}>
        <span className="mnav-ico">
          📡
          {radarScanning ? (
            <em className="mnav-badge live">…</em>
          ) : radarCount > 0 ? (
            <em className="mnav-badge">{radarCount > 99 ? "99+" : radarCount}</em>
          ) : null}
        </span>
        <span>提示板</span>
      </button>
      <button type="button" className="mnav-btn mnav-primary" onClick={onNew}>
        <span className="mnav-ico">➕</span>
        <span>新建</span>
      </button>
      <button
        type="button"
        className={`mnav-btn ${navTab === "assistant" ? "active" : ""}`}
        onClick={() => onSwitchTab("assistant")}
      >
        <span className="mnav-ico">
          ✨
          {a2aUnreadCount > 0 && <em className="mnav-badge">{a2aUnreadCount > 99 ? "99+" : a2aUnreadCount}</em>}
        </span>
        <span>{assistantTabLabel}</span>
      </button>
      <button type="button" className="mnav-btn" onClick={onSettings}>
        <span className="mnav-ico">⚙️</span>
        <span>设置</span>
      </button>
    </nav>
  );
}
