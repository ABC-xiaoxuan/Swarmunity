import React, { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { useBackdropClose } from "../hooks/useBackdropClose";

const CATEGORIES = ["产品与交互", "工程与实验", "沟通风格", "优先级与止损", "个人偏好"];

const OUTCOME_BADGE = {
  accepted_direct: { label: "✓ 直接采纳", cls: "ok" },
  accepted_edited: { label: "✏️ 微调采纳", cls: "mid" },
  ignored_overridden: { label: "✗ 猜歪改写", cls: "miss" },
  dismissed: { label: "× 忽略", cls: "mute" },
};

export function StyleMirrorModal({
  open,
  onClose,
  styleData,
  models = [],
  onTriggerLearn,
  onTriggerRollup,
  onSaveConfig,
  onSaveSummary,
  onAddRule,
  onUpdateRule,
  onRestoreRule,
  onDeleteRule,
  onDeleteExemplar,
}) {
  const [tab, setTab] = useState("rules"); // "rules" | "reviews" | "feedback" | "config"
  const [summaryDraft, setSummaryDraft] = useState("");
  const [savingSummary, setSavingSummary] = useState(false);

  // Rules search & filter
  const [ruleCatFilter, setRuleCatFilter] = useState("ALL");
  const [ruleSearch, setRuleSearch] = useState("");

  // Add new rule form
  const [newCat, setNewCat] = useState("个人偏好");
  const [newTrigger, setNewTrigger] = useState("");
  const [newPattern, setNewPattern] = useState("");
  const [addingRule, setAddingRule] = useState(false);

  // Full paginated feedback state (zero hard truncation!)
  const [fbOutcome, setFbOutcome] = useState("");
  const [fbSearch, setFbSearch] = useState("");
  const [fbItems, setFbItems] = useState([]);
  const [fbTotal, setFbTotal] = useState(0);
  const [fbLoading, setFbLoading] = useState(false);

  // Full paginated reviews state
  const [revItems, setRevItems] = useState([]);
  const [revTotal, setRevTotal] = useState(0);
  const [revLoading, setRevLoading] = useState(false);

  // Config state
  const cfg = styleData?.config || {};
  const [autoPredict, setAutoPredict] = useState(true);
  const [autoLearn, setAutoLearn] = useState(true);
  const [intervalHours, setIntervalHours] = useState(6);
  const [predictModel, setPredictModel] = useState("");
  const backdropHandlers = useBackdropClose(onClose);

  useEffect(() => {
    if (!open) return;
    setSummaryDraft(styleData?.profile?.identity_summary || "");
    setAutoPredict(Boolean(cfg.auto_predict ?? true));
    setAutoLearn(Boolean(cfg.auto_learn ?? true));
    setIntervalHours(Number(cfg.learn_interval_hours || 6));
    setPredictModel(cfg.predict_model || "");
  }, [open, styleData?.profile?.identity_summary, cfg.auto_predict, cfg.auto_learn, cfg.learn_interval_hours, cfg.predict_model]);

  const loadFeedbackPage = useCallback(
    async (reset = true, offsetOverride = 0) => {
      setFbLoading(true);
      try {
        const qs = new URLSearchParams({
          outcome: fbOutcome,
          q: fbSearch.trim(),
          limit: "40",
          offset: String(reset ? 0 : offsetOverride),
        });
        const res = await api(`/api/style/feedback?${qs.toString()}`);
        setFbTotal(Number(res.total || 0));
        setFbItems((prev) => (reset ? res.items || [] : [...prev, ...(res.items || [])]));
      } catch (_) {
      } finally {
        setFbLoading(false);
      }
    },
    [fbOutcome, fbSearch]
  );

  const loadReviewsPage = useCallback(async (reset = true, offsetOverride = 0) => {
    setRevLoading(true);
    try {
      const qs = new URLSearchParams({
        limit: "25",
        offset: String(reset ? 0 : offsetOverride),
      });
      const res = await api(`/api/style/reviews?${qs.toString()}`);
      setRevTotal(Number(res.total || 0));
      setRevItems((prev) => (reset ? res.items || [] : [...prev, ...(res.items || [])]));
    } catch (_) {
    } finally {
      setRevLoading(false);
    }
  }, []);

  useEffect(() => {
    if (open && tab === "feedback") {
      loadFeedbackPage(true, 0);
    }
  }, [open, tab, fbOutcome, fbSearch, styleData?.metrics?.total_feedback, loadFeedbackPage]);

  useEffect(() => {
    if (open && tab === "reviews") {
      loadReviewsPage(true, 0);
    }
  }, [open, tab, styleData?.profile?.version, loadReviewsPage]);

  if (!open) return null;

  const prof = styleData?.profile || {};
  const rules = prof.rules || [];
  const archivedRules = prof.archived_rules || [];
  const exemplars = prof.exemplars || [];
  const milestones = prof.milestone_reviews || [];
  const projectPatterns = prof.project_patterns || [];
  const sessionDigests = styleData?.session_digests || [];
  const stats = prof.stats || {};
  const metrics = styleData?.metrics || {};
  const learning = Boolean(styleData?.learning);

  const filteredRules = rules.filter((r) => {
    if (ruleCatFilter !== "ALL" && r.category !== ruleCatFilter) return false;
    if (ruleSearch.trim()) {
      const q = ruleSearch.trim().toLowerCase();
      if (!`${r.trigger || ""} ${r.pattern || ""} ${r.category || ""}`.toLowerCase().includes(q)) return false;
    }
    return true;
  });

  const handleAddRuleSubmit = async (e) => {
    e.preventDefault();
    if (!newTrigger.trim() || !newPattern.trim() || addingRule) return;
    setAddingRule(true);
    try {
      await onAddRule({
        category: newCat,
        trigger: newTrigger.trim(),
        pattern: newPattern.trim(),
        locked: true,
      });
      setNewTrigger("");
      setNewPattern("");
    } finally {
      setAddingRule(false);
    }
  };

  return (
    <div className="modal-backdrop" {...backdropHandlers}>
      <div className="modal modal-wide style-mirror-modal">
        <div className="modal-head">
          <div className="style-head-title">
            <h3>🧠 思维镜像 · 长期风格复盘</h3>
            <span className="tag-chip">v{prof.version || 0}</span>
          </div>
          <div className="card-quick-actions">
            <button
              type="button"
              className="btn btn-xs btn-accent"
              disabled={learning}
              onClick={() => onTriggerRollup?.()}
              title="跨全部历史会话、全量反馈与历次复盘做一次深度金字塔总复盘"
            >
              📚 深度总复盘
            </button>
            <button
              type="button"
              className="btn btn-xs btn-primary"
              disabled={learning}
              onClick={() => onTriggerLearn(false)}
            >
              {learning ? "⏳ 提炼中…" : "🧠 增量学习"}
            </button>
            <button type="button" className="btn btn-sm btn-icon" onClick={onClose}>
              ✕
            </button>
          </div>
        </div>

        {/* Live learn status / metrics strip */}
        <div className="style-metrics-strip">
          <div className="sm-stat">
            <strong>
              {rules.length}
              {archivedRules.length ? <span className="muted-sm">+{archivedRules.length}归档</span> : null}
            </strong>
            <span>决策规则</span>
          </div>
          <div className="sm-stat">
            <strong>{metrics.session_digests_count || stats.total_sessions_analyzed || 0}</strong>
            <span>沉淀会话卡</span>
          </div>
          <div className="sm-stat">
            <strong>{metrics.total_reviews || 0}</strong>
            <span>历史复盘</span>
          </div>
          <div className="sm-stat hi">
            <strong>{metrics.total_feedback ? `${metrics.adoption_rate}%` : "—"}</strong>
            <span>
              全量命中{metrics.total_feedback >= 10 ? ` (近20次 ${metrics.recent_adoption_rate}%)` : ""}
            </span>
          </div>
        </div>

        {(learning || styleData?.learn_status) && (
          <div className={`style-status-bar ${learning ? "live" : ""}`}>
            {styleData?.learn_status || "正在后台提炼风格…"}
            {stats.last_learned_local && !learning ? ` · 上次：${stats.last_learned_local}` : ""}
          </div>
        )}

        <div className="modal-tabs">
          <button type="button" className={`mtab ${tab === "rules" ? "active" : ""}`} onClick={() => setTab("rules")}>
            📜 风格档案 ({rules.length})
          </button>
          <button type="button" className={`mtab ${tab === "reviews" ? "active" : ""}`} onClick={() => setTab("reviews")}>
            📚 长期复盘 ({milestones.length}/{metrics.total_reviews || 0})
          </button>
          <button type="button" className={`mtab ${tab === "feedback" ? "active" : ""}`} onClick={() => setTab("feedback")}>
            🎯 预测闭环 ({metrics.total_feedback || 0})
          </button>
          <button type="button" className={`mtab ${tab === "config" ? "active" : ""}`} onClick={() => setTab("config")}>
            ⚙️ 长效设置
          </button>
        </div>

        <div className="modal-body" style={{ maxHeight: "64dvh" }}>
          {tab === "rules" && (
            <>
              <div className="card-block">
                <div className="block-head">
                  <h3>总体办事风格</h3>
                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    <button
                      type="button"
                      className={`btn btn-xs ${styleData?.profile?.identity_summary_locked ? "btn-accent" : "btn-ghost"}`}
                      disabled={savingSummary}
                      title={
                        styleData?.profile?.identity_summary_locked
                          ? "已锁定：自动总复盘不会覆写总体风格（点击解锁）"
                          : "未锁定：总复盘默认不动，仅高证据量新特质时微调（点击锁定）"
                      }
                      onClick={async () => {
                        setSavingSummary(true);
                        try {
                          await onSaveSummary({ locked: !styleData?.profile?.identity_summary_locked });
                        } finally {
                          setSavingSummary(false);
                        }
                      }}
                    >
                      {styleData?.profile?.identity_summary_locked ? "🔒 已锁定" : "🔓 锁定总览"}
                    </button>
                    <button
                      type="button"
                      className="btn btn-xs btn-ghost"
                      disabled={savingSummary}
                      onClick={async () => {
                        setSavingSummary(true);
                        try {
                          await onSaveSummary({ text: summaryDraft, locked: true });
                        } finally {
                          setSavingSummary(false);
                        }
                      }}
                    >
                      {savingSummary ? "保存中…" : "💾 保存并锁定"}
                    </button>
                  </div>
                </div>
                <textarea
                  rows={3}
                  value={summaryDraft}
                  onChange={(e) => setSummaryDraft(e.target.value)}
                  placeholder="总体决策画像…"
                />
              </div>

              <form className="card-block" onSubmit={handleAddRuleSubmit}>
                <div className="block-head">
                  <h3>+ 手动添加一条铁律（也可直接跟助理说）</h3>
                </div>
                <div className="style-add-grid">
                  <select value={newCat} onChange={(e) => setNewCat(e.target.value)}>
                    {CATEGORIES.map((c) => (
                      <option key={c} value={c}>
                        {c}
                      </option>
                    ))}
                  </select>
                  <input
                    type="text"
                    value={newTrigger}
                    onChange={(e) => setNewTrigger(e.target.value)}
                    placeholder="当什么情况发生时…"
                  />
                </div>
                <div className="idea-add-form">
                  <input
                    type="text"
                    value={newPattern}
                    onChange={(e) => setNewPattern(e.target.value)}
                    placeholder="我会怎么做 / 怎么要求…"
                  />
                  <button type="submit" className="btn btn-sm btn-primary" disabled={addingRule || !newTrigger.trim() || !newPattern.trim()}>
                    锁定写入
                  </button>
                </div>
              </form>

              <div className="style-filter-bar">
                <select value={ruleCatFilter} onChange={(e) => setRuleCatFilter(e.target.value)}>
                  <option value="ALL">全部分类 ({rules.length})</option>
                  {CATEGORIES.map((c) => (
                    <option key={c} value={c}>
                      {c} ({rules.filter((r) => r.category === c).length})
                    </option>
                  ))}
                </select>
                <input
                  type="search"
                  value={ruleSearch}
                  onChange={(e) => setRuleSearch(e.target.value)}
                  placeholder="筛选规则关键词…"
                />
              </div>

              <div className="style-rules-list">
                {filteredRules.length === 0 ? (
                  <div className="radar-empty">没有匹配的活跃规则。</div>
                ) : (
                  filteredRules.map((r) => (
                    <div key={r.id} className={`style-rule-card ${r.locked ? "is-locked" : ""}`}>
                      <div className="style-rule-top">
                        <div className="card-quick-actions">
                          <span className="tag-chip">{r.category || "个人偏好"}</span>
                          <span className="muted-sm">
                            {r.locked ? "🔒 铁律" : `置信 ${Math.round(Number(r.confidence || 0.6) * 100)}%`} · 印证 {r.evidence_count || 1} 次
                            {r.source === "rollup" ? " · 归并升维" : ""}
                          </span>
                        </div>
                        <div className="card-quick-actions">
                          <button
                            type="button"
                            className="btn btn-xs btn-ghost"
                            title={r.locked ? "解锁（允许衰减/归并）" : "锁定为铁律"}
                            onClick={() => onUpdateRule(r.id, { locked: !r.locked })}
                          >
                            {r.locked ? "🔒" : "🔓"}
                          </button>
                          <button type="button" className="btn btn-xs btn-danger" onClick={() => onDeleteRule(r.id)}>
                            删
                          </button>
                        </div>
                      </div>
                      <div className="style-rule-trig">当：{r.trigger}</div>
                      <div className="style-rule-pat">→ {r.pattern}</div>
                    </div>
                  ))
                )}
              </div>

              {archivedRules.length > 0 && (
                <details className="older-turns-box">
                  <summary className="older-turns-summary">
                    📦 已归档/已归并规则（{archivedRules.length} 条，永不丢弃，随时可恢复）
                  </summary>
                  <div className="style-rules-list" style={{ marginTop: 8 }}>
                    {archivedRules.map((r) => (
                      <div key={r.id} className="style-rule-card">
                        <div className="style-rule-top">
                          <span className="muted-sm">
                            [{r.category}] {r.archive_reason || "archived"}
                          </span>
                          <div className="card-quick-actions">
                            <button type="button" className="btn btn-xs btn-primary" onClick={() => onRestoreRule?.(r.id)}>
                              恢复
                            </button>
                            <button type="button" className="btn btn-xs btn-ghost" onClick={() => onDeleteRule(r.id)}>
                              删
                            </button>
                          </div>
                        </div>
                        <div className="style-rule-trig">当：{r.trigger}</div>
                        <div className="style-rule-pat">→ {r.pattern}</div>
                      </div>
                    ))}
                  </div>
                </details>
              )}

              {exemplars.length > 0 && (
                <details className="older-turns-box">
                  <summary className="older-turns-summary">💬 真实语感范例（{exemplars.length} 条）</summary>
                  <div className="style-rules-list" style={{ marginTop: 8 }}>
                    {exemplars.map((ex) => (
                      <div key={ex.id} className="style-rule-card">
                        <div className="style-rule-top">
                          <span className="muted-sm">{ex.context}</span>
                          <button type="button" className="btn btn-xs btn-ghost" onClick={() => onDeleteExemplar(ex.id)}>
                            ×
                          </button>
                        </div>
                        <div className="style-rule-pat">「{ex.user_quote}」</div>
                        {ex.takeaway && <div className="muted-sm">要点：{ex.takeaway}</div>}
                      </div>
                    ))}
                  </div>
                </details>
              )}
            </>
          )}

          {tab === "reviews" && (
            <div className="style-rules-list">
              {prof.long_term_chronicle && (
                <div className="card-block">
                  <div className="block-head">
                    <h3>🏛 长期演进年鉴</h3>
                    {stats.last_rollup_local && <span className="muted-sm">上次总复盘：{stats.last_rollup_local}</span>}
                  </div>
                  <div style={{ fontSize: 13, lineHeight: 1.65 }}>{prof.long_term_chronicle}</div>
                </div>
              )}

              {projectPatterns.length > 0 && (
                <div className="card-block">
                  <div className="block-head">
                    <h3>🗂 分项目专属工作法（预测时自动按项目召回）</h3>
                  </div>
                  <div className="style-rules-list">
                    {projectPatterns.map((pp, idx) => (
                      <div key={idx} className="style-rule-card">
                        <div className="style-rule-trig">📁 {pp.project}</div>
                        <div className="style-rule-pat">{pp.pattern}</div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Pyramidal Milestone Rollups */}
              <div className="card-block">
                <div className="block-head">
                  <h3>🏔 阶段总复盘里程碑（{milestones.length}）</h3>
                  <button type="button" className="btn btn-xs btn-accent" disabled={learning} onClick={() => onTriggerRollup?.()}>
                    {learning ? "复盘中…" : "🔄 立即汇总总复盘"}
                  </button>
                </div>
                {milestones.length === 0 ? (
                  <div className="muted-sm">
                    每累积 6 轮增量复盘会自动生成阶段总复盘，也可以点右上角立刻对全部历史数据做一次深度汇总复盘。
                  </div>
                ) : (
                  <div className="style-rules-list">
                    {milestones.map((ms) => (
                      <div key={ms.id} className="style-rule-card is-locked">
                        <div className="style-rule-top">
                          <strong>{ms.title}</strong>
                          <span className="muted-sm">
                            {ms.local} · {ms.sessions_covered} 会话 / {ms.feedback_covered} 反馈 · 命中 {ms.adoption_rate}%
                          </span>
                        </div>
                        {(ms.core_insights || []).length > 0 && (
                          <div className="style-ms-block">
                            <div className="muted-sm">核心高杠杆规律：</div>
                            {ms.core_insights.map((ins, ii) => (
                              <div key={ii} className="style-rule-pat">
                                • {ins}
                              </div>
                            ))}
                          </div>
                        )}
                        {(ms.anti_patterns || []).length > 0 && (
                          <div className="style-ms-block" style={{ marginTop: 4 }}>
                            <div className="muted-sm">预测误区与避坑：</div>
                            {ms.anti_patterns.map((ap, ai) => (
                              <div key={ai} className="style-rule-trig">
                                ⚠ {ap}
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>

              {/* Per-Session Permanent Chronicles */}
              {sessionDigests.length > 0 && (
                <details className="older-turns-box" open={milestones.length === 0}>
                  <summary className="older-turns-summary">
                    🧾 永久会话决策记忆卡（共 {sessionDigests.length} 个会话，不随时间截断）
                  </summary>
                  <div className="style-rules-list" style={{ marginTop: 8 }}>
                    {sessionDigests.map((dg) => (
                      <div key={dg.work_id} className="style-rule-card">
                        <div className="style-rule-top">
                          <strong>
                            {dg.title} <span className="tag-chip">{dg.project || dg.engine}</span>
                          </strong>
                          <span className="muted-sm">
                            累计 {dg.turns_covered || 0} 轮 · {dg.last_updated_local || ""}
                          </span>
                        </div>
                        {(dg.key_decisions || []).map((d, di) => (
                          <div key={di} className="style-rule-pat">
                            • {d}
                          </div>
                        ))}
                        {(dg.lessons || []).map((l, li) => (
                          <div key={li} className="muted-sm">
                            ↳ 教训：{l}
                          </div>
                        ))}
                      </div>
                    ))}
                  </div>
                </details>
              )}

              {/* Full Incremental Review Timeline */}
              <div className="card-block">
                <div className="block-head">
                  <h3>🕒 完整历史复盘日志（共 {revTotal} 条，永不截断）</h3>
                </div>
                {revItems.length === 0 ? (
                  <div className="muted-sm">每次增量学习或深度总复盘都会在这里永久留档。</div>
                ) : (
                  <div className="style-rules-list">
                    {revItems.map((rv) => (
                      <div key={rv.id} className="style-rule-card">
                        <div className="style-rule-top">
                          <span className="tag-chip">{rv.kind === "deep_rollup" ? "📚 总复盘" : `v${rv.version} 增量复盘`}</span>
                          <span className="muted-sm">
                            {rv.local} · {rv.turns_added || 0} 轮 / {rv.feedback_count || 0} 反馈
                            {rv.adoption_rate !== null && rv.adoption_rate !== undefined ? ` · 命中 ${rv.adoption_rate}%` : ""}
                          </span>
                        </div>
                        <div className="style-rule-pat">{rv.summary}</div>
                        {rv.hits_analysis && <div className="muted-sm">✓ 亮点：{rv.hits_analysis}</div>}
                        {rv.misses_analysis && <div className="muted-sm">⚠ 纠偏：{rv.misses_analysis}</div>}
                      </div>
                    ))}
                    {revItems.length < revTotal && (
                      <button
                        type="button"
                        className="btn btn-sm btn-ghost"
                        disabled={revLoading}
                        onClick={() => loadReviewsPage(false, revItems.length)}
                      >
                        {revLoading ? "加载中…" : `加载更多（剩余 ${revTotal - revItems.length} 条）`}
                      </button>
                    )}
                  </div>
                )}
              </div>
            </div>
          )}

          {tab === "feedback" && (
            <div className="style-rules-list">
              <div className="card-block subtle">
                <div>
                  全量统计：共 <strong>{metrics.total_feedback || 0}</strong> 条 · 直接采纳{" "}
                  <strong>{metrics.accepted_direct || 0}</strong> · 微调采纳{" "}
                  <strong>{metrics.accepted_edited || 0}</strong> · 猜歪改写{" "}
                  <strong>{metrics.ignored_overridden || 0}</strong> · 手动忽略{" "}
                  <strong>{metrics.dismissed || 0}</strong> · 待消化{" "}
                  <strong>{metrics.unlearned_feedback || 0}</strong> 条
                </div>
              </div>

              <div className="style-filter-bar">
                <select value={fbOutcome} onChange={(e) => setFbOutcome(e.target.value)}>
                  <option value="">全部结果 ({metrics.total_feedback || 0})</option>
                  <option value="accepted_direct">✓ 直接采纳</option>
                  <option value="accepted_edited">✏️ 微调采纳</option>
                  <option value="ignored_overridden">✗ 猜歪改写</option>
                  <option value="dismissed">× 手动忽略</option>
                </select>
                <input
                  type="search"
                  value={fbSearch}
                  onChange={(e) => setFbSearch(e.target.value)}
                  placeholder="搜索会话名、项目或发言内容…"
                />
              </div>

              {fbItems.length === 0 ? (
                <div className="radar-empty">{fbLoading ? "加载历史反馈中…" : "暂无匹配的预测反馈记录。"}</div>
              ) : (
                <>
                  {fbItems.map((fb) => {
                    const b = OUTCOME_BADGE[fb.outcome] || { label: fb.outcome, cls: "mute" };
                    return (
                      <div key={fb.id} className="style-rule-card">
                        <div className="style-rule-top">
                          <span className={`fb-badge ${b.cls}`}>{b.label}</span>
                          <span className="muted-sm">
                            {fb.title || fb.work_id?.slice(0, 8)} {fb.project ? `(${fb.project})` : ""} · {fb.local || ""}
                          </span>
                        </div>
                        {(fb.predicted_options || []).map((opt, oi) => (
                          <div key={oi} className="muted-sm">
                            🔮 猜{oi + 1}：「{opt}」
                          </div>
                        ))}
                        {fb.actual_user_text && <div className="style-rule-pat">🧑 你实际发：「{fb.actual_user_text}」</div>}
                      </div>
                    );
                  })}
                  {fbItems.length < fbTotal && (
                    <button
                      type="button"
                      className="btn btn-sm btn-ghost"
                      disabled={fbLoading}
                      onClick={() => loadFeedbackPage(false, fbItems.length)}
                    >
                      {fbLoading ? "加载中…" : `加载更多历史记录（已显示 ${fbItems.length} / ${fbTotal}）`}
                    </button>
                  )}
                </>
              )}
            </div>
          )}

          {tab === "config" && (
            <div className="card-block">
              <label className="inline-check">
                <input type="checkbox" checked={autoPredict} onChange={(e) => setAutoPredict(e.target.checked)} />
                <span>每次会话进入「等你输入」时，后台自动悄悄预测好下一步（推荐开启）</span>
              </label>
              <label className="inline-check">
                <input type="checkbox" checked={autoLearn} onChange={(e) => setAutoLearn(e.target.checked)} />
                <span>长效增量学习 + 金字塔总复盘：不截断历史对话，每累积 6 轮自动沉淀里程碑</span>
              </label>
              <div className="two-col">
                <div>
                  <label className="field-label">自动进化周期（小时）</label>
                  <select value={intervalHours} onChange={(e) => setIntervalHours(Number(e.target.value))}>
                    {[2, 4, 6, 12, 24, 48].map((h) => (
                      <option key={h} value={h}>
                        每 {h} 小时
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="field-label">预测 / 学习所用模型</label>
                  <select value={predictModel} onChange={(e) => setPredictModel(e.target.value)}>
                    <option value="">默认（跟随助理设置）</option>
                    {models.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.name}
                      </option>
                    ))}
                  </select>
                </div>
              </div>
              <div className="card-quick-actions" style={{ marginTop: 10, justifyContent: "space-between" }}>
                <div className="card-quick-actions">
                  <button type="button" className="btn btn-sm btn-ghost" disabled={learning} onClick={() => onTriggerLearn(true)}>
                    🔄 分批全量重学全部会话
                  </button>
                  <button type="button" className="btn btn-sm btn-accent" disabled={learning} onClick={() => onTriggerRollup?.()}>
                    📚 执行阶段总复盘
                  </button>
                </div>
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  onClick={() =>
                    onSaveConfig({
                      auto_predict: autoPredict,
                      auto_learn: autoLearn,
                      learn_interval_hours: intervalHours,
                      predict_model: predictModel,
                    })
                  }
                >
                  💾 保存长效设置
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
