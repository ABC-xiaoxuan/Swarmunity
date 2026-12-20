import React, { useEffect, useState } from "react";

const PRESET_TARGETS = ["微信", "QQ", "飞书", "企业微信", "钉钉"];

export function RadarBoard({
  radar,
  codexModels = [],
  compact = false,
  onTriggerScan,
  onCancelScan,
  onSaveConfig,
  onClearWatermarks,
  onDispatchAgent,
  onConvertManual,
  onDismissItem,
  onDeleteItem,
}) {
  const [showSettings, setShowSettings] = useState(false);
  const [showHistory, setShowHistory] = useState(false);
  const [viewFilter, setViewFilter] = useState("pending"); // "pending" | "scheduled" | "dismissed"

  const cfg = radar?.config || {
    targets: ["微信", "QQ"],
    auto_enabled: false,
    interval_minutes: 30,
    idle_minutes: 3,
    filter_rules: "",
    model: "",
  };

  const [targets, setTargets] = useState(cfg.targets || ["微信", "QQ"]);
  const [autoEnabled, setAutoEnabled] = useState(Boolean(cfg.auto_enabled));
  const [intervalMin, setIntervalMin] = useState(Number(cfg.interval_minutes || 30));
  const [idleMin, setIdleMin] = useState(Number(cfg.idle_minutes ?? 3));
  const [filterRules, setFilterRules] = useState(cfg.filter_rules || "");
  const [model, setModel] = useState(cfg.model || "");
  const [savingCfg, setSavingCfg] = useState(false);

  useEffect(() => {
    setTargets(cfg.targets || ["微信", "QQ"]);
    setAutoEnabled(Boolean(cfg.auto_enabled));
    setIntervalMin(Number(cfg.interval_minutes || 30));
    setIdleMin(Number(cfg.idle_minutes ?? 3));
    setFilterRules(cfg.filter_rules || "");
    setModel(cfg.model || "");
  }, [radar?.config?.targets?.join(","), radar?.config?.auto_enabled, radar?.config?.interval_minutes, radar?.config?.idle_minutes, radar?.config?.filter_rules, radar?.config?.model]);

  const items = radar?.items || [];
  const pendingCount = radar?.counts?.pending || 0;
  const scheduledCount = radar?.counts?.scheduled || 0;
  const dismissedCount = radar?.counts?.dismissed || 0;
  const visibleItems = items.filter((i) => i.status === viewFilter);
  const scanning = Boolean(radar?.scanning);

  const toggleTarget = (name) => {
    setTargets((prev) => {
      if (prev.includes(name)) {
        const next = prev.filter((x) => x !== name);
        return next.length > 0 ? next : prev;
      }
      return [...prev, name];
    });
  };

  const handleSaveCfg = async () => {
    setSavingCfg(true);
    try {
      await onSaveConfig({
        targets,
        auto_enabled: autoEnabled,
        interval_minutes: Number(intervalMin) || 30,
        idle_minutes: Number(idleMin) || 0,
        filter_rules: filterRules,
        model,
      });
      setShowSettings(false);
    } finally {
      setSavingCfg(false);
    }
  };

  const hasContent = scanning || pendingCount > 0 || showSettings || showHistory || !compact;

  return (
    <section className={`radar-panel ${compact ? "is-desktop" : "is-mobile"} ${pendingCount > 0 ? "has-items" : ""}`}>
      <div className="radar-head">
        <div className="radar-title-group">
          <span className={`radar-dot ${scanning ? "scanning" : pendingCount > 0 ? "active" : ""}`} />
          <h2>📡 聊天提示板</h2>
          <span className="radar-targets-chip">{(cfg.targets || ["微信", "QQ"]).join(" · ")}</span>
          {pendingCount > 0 && <span className="count-chip warn">{pendingCount} 待安排</span>}
          {!scanning && radar?.last_scan_local && (
            <span className="muted-sm radar-last-ts">上次：{radar.last_scan_local}</span>
          )}
        </div>
        <div className="radar-head-actions">
          {scanning ? (
            <button type="button" className="btn btn-sm btn-danger" onClick={onCancelScan}>
              ⏹ 停止巡检
            </button>
          ) : (
            <button type="button" className="btn btn-sm btn-primary" onClick={() => onTriggerScan()}>
              📡 扫一下
            </button>
          )}
          <button
            type="button"
            className={`btn btn-sm ${showSettings ? "btn-accent" : "btn-ghost"}`}
            onClick={() => setShowSettings((v) => !v)}
            title="巡逻设置"
          >
            ⚙ 设置
          </button>
        </div>
      </div>

      {/* Live scanning progress / last scan summary / error */}
      {scanning && (
        <div className="radar-live-bar">
          <span className="streaming-dots">⚡ {radar?.status_text || "临时 Codex 巡逻工正在检查聊天窗口…"}</span>
        </div>
      )}
      {!scanning && radar?.last_error && (
        <div className="radar-live-bar error">⚠️ 上次巡检异常：{radar.last_error}</div>
      )}
      {!scanning && !radar?.last_error && radar?.last_summary && (hasContent || !compact) && (
        <div className="radar-summary-line">
          <span>{radar.last_summary}</span>
          {(radar?.scan_history || []).length > 0 && (
            <button type="button" className="btn btn-xs btn-ghost" onClick={() => setShowHistory((v) => !v)}>
              {showHistory ? "收起记录" : `记录 (${radar.scan_history.length})`}
            </button>
          )}
        </div>
      )}

      {/* Inline Settings Panel */}
      {showSettings && (
        <div className="radar-settings-box">
          <div className="radar-cfg-row">
            <span className="field-label" style={{ margin: 0 }}>巡检目标</span>
            <div className="radar-target-pills">
              {PRESET_TARGETS.map((t) => (
                <button
                  key={t}
                  type="button"
                  className={`proj-pill ${targets.includes(t) ? "active" : ""}`}
                  onClick={() => toggleTarget(t)}
                >
                  {targets.includes(t) ? "✓ " : ""}
                  {t}
                </button>
              ))}
            </div>
          </div>

          <div className="two-col">
            <div>
              <label className="inline-check" style={{ marginBottom: 6 }}>
                <input type="checkbox" checked={autoEnabled} onChange={(e) => setAutoEnabled(e.target.checked)} />
                <span>开启定时自动巡逻（默认手动）</span>
              </label>
              {autoEnabled && (
                <div className="radar-inline-nums">
                  <span>每</span>
                  <select value={intervalMin} onChange={(e) => setIntervalMin(Number(e.target.value))}>
                    {[10, 15, 30, 60, 120].map((m) => (
                      <option key={m} value={m}>
                        {m} 分钟
                      </option>
                    ))}
                  </select>
                  <span>且键鼠空闲 ≥</span>
                  <select value={idleMin} onChange={(e) => setIdleMin(Number(e.target.value))}>
                    {[0, 1, 3, 5, 10].map((m) => (
                      <option key={m} value={m}>
                        {m === 0 ? "不限" : `${m} 分钟`}
                      </option>
                    ))}
                  </select>
                </div>
              )}
            </div>
            <div>
              <label className="field-label">Codex 巡逻模型</label>
              <select value={model} onChange={(e) => setModel(e.target.value)}>
                <option value="">默认（跟随 Codex 配置）</option>
                {codexModels.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.name}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div>
            <label className="field-label">筛选规则（自然语言，告诉 Codex 哪些要报、哪些忽略）</label>
            <textarea rows={2} value={filterRules} onChange={(e) => setFilterRules(e.target.value)} />
          </div>

          <div className="radar-cfg-foot">
            <button
              type="button"
              className="btn btn-xs btn-ghost"
              onClick={() => {
                if (window.confirm("确定重置所有聊天水位线与去重记录吗？下次巡检会重新扫描近期未读消息。")) {
                  onClearWatermarks?.();
                }
              }}
            >
              🔄 重置水位线（已记 {radar?.watermarks_count || 0} 个窗口）
            </button>
            <div className="card-quick-actions">
              <button type="button" className="btn btn-sm btn-ghost" onClick={() => setShowSettings(false)}>
                取消
              </button>
              <button type="button" className="btn btn-sm btn-primary" disabled={savingCfg} onClick={handleSaveCfg}>
                {savingCfg ? "保存中…" : "💾 保存设置"}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Recent Scan History */}
      {showHistory && (radar?.scan_history || []).length > 0 && (
        <div className="radar-history-box">
          {[...(radar.scan_history || [])].reverse().slice(0, 6).map((h, idx) => (
            <div key={idx} className={`radar-hist-row ${h.ok ? "" : "err"}`}>
              <span className="mono">{h.local || h.at}</span>
              <span>{h.trigger === "auto" ? "定时" : "手动"}</span>
              <span>{h.duration_s}s</span>
              <span className="radar-hist-msg">{h.ok ? `新增 ${h.found} 条 · ${h.summary}` : h.error}</span>
            </div>
          ))}
        </div>
      )}

      {/* Notice Board Items */}
      {(pendingCount > 0 || !compact || viewFilter !== "pending") && (
        <>
          <div className="radar-filter-row">
            <button
              type="button"
              className={`btn btn-xs ${viewFilter === "pending" ? "btn-primary" : "btn-ghost"}`}
              onClick={() => setViewFilter("pending")}
            >
              待安排 ({pendingCount})
            </button>
            <button
              type="button"
              className={`btn btn-xs ${viewFilter === "scheduled" ? "btn-accent" : "btn-ghost"}`}
              onClick={() => setViewFilter("scheduled")}
            >
              已安排 ({scheduledCount})
            </button>
            <button
              type="button"
              className={`btn btn-xs ${viewFilter === "dismissed" ? "btn-accent" : "btn-ghost"}`}
              onClick={() => setViewFilter("dismissed")}
            >
              已忽略 ({dismissedCount})
            </button>
          </div>

          {visibleItems.length === 0 ? (
            <div className="radar-empty">
              {viewFilter === "pending"
                ? "✨ 提示板清爽无积压。点右上角「📡 扫一下」，系统会拉起一次性 Codex 检查微信 / QQ 新消息，用完即删不留历史。"
                : "当前分类下暂无记录。"}
            </div>
          ) : (
            <div className="radar-grid">
              {visibleItems.map((it) => (
                <article key={it.id} className={`radar-card prio-${it.priority || "normal"}`}>
                  <div className="radar-card-top">
                    <div className="radar-card-meta">
                      <span className={`radar-src-tag ${it.source === "QQ" ? "qq" : "wx"}`}>{it.source}</span>
                      <strong>{it.chat_name}</strong>
                      {it.sender && it.sender !== it.chat_name && <span className="muted-sm">· {it.sender}</span>}
                      {it.msg_time && <span className="muted-sm">· {it.msg_time}</span>}
                    </div>
                    {it.priority === "high" && <span className="radar-prio-high">急</span>}
                  </div>
                  <div className="radar-card-title">{it.title}</div>
                  {it.summary && <div className="radar-card-summary">{it.summary}</div>}
                  {it.raw_excerpt && <div className="radar-card-quote">“{it.raw_excerpt}”</div>}
                  <div className="radar-card-actions">
                    {it.status === "pending" ? (
                      <>
                        <button type="button" className="btn btn-xs btn-primary" onClick={() => onDispatchAgent(it)}>
                          🚀 派给 Agent
                        </button>
                        <button type="button" className="btn btn-xs btn-accent" onClick={() => onConvertManual(it)}>
                          📝 转手动卡
                        </button>
                        <button type="button" className="btn btn-xs btn-ghost" onClick={() => onDismissItem(it)}>
                          ✓ 忽略
                        </button>
                      </>
                    ) : (
                      <>
                        <button type="button" className="btn btn-xs btn-ghost" onClick={() => onDispatchAgent(it)}>
                          🚀 重新派发
                        </button>
                        <button type="button" className="btn btn-xs btn-danger" onClick={() => onDeleteItem(it)}>
                          删
                        </button>
                      </>
                    )}
                  </div>
                </article>
              ))}
            </div>
          )}
        </>
      )}
    </section>
  );
}
