import React, { useCallback, useEffect, useState } from "react";
import { Icon } from "./Icons";
import { KnowledgeMemoryPanel } from "./KnowledgeMemoryPanel";
import { api } from "../api";
import { useBackdropClose } from "../hooks/useBackdropClose";
import { useI18n } from "../i18n";

const CATEGORIES = ["产品与交互", "工程与实验", "沟通风格", "优先级与止损", "个人偏好"];

function categoryLabel(c, tr) {
  switch (c) {
    case "产品与交互":
      return tr("产品与交互", "Product & UX");
    case "工程与实验":
      return tr("工程与实验", "Engineering & Experiments");
    case "沟通风格":
      return tr("沟通风格", "Communication Style");
    case "优先级与止损":
      return tr("优先级与止损", "Priorities & Stop-Loss");
    case "个人偏好":
      return tr("个人偏好", "Personal Preferences");
    default:
      return c || tr("个人偏好", "Personal Preferences");
  }
}

const OUTCOME_BADGE = {
  accepted_direct: { icon: "check", zh: "直接采纳", en: "Accepted As-Is", cls: "ok" },
  accepted_edited: { icon: "edit", zh: "微调采纳", en: "Edited & Accepted", cls: "mid" },
  manual_aligned: { icon: "check", zh: "手打意同", en: "Manual (Aligned)", cls: "ok" },
  manual_partial: { icon: "edit", zh: "手打部分认同", en: "Manual (Partial)", cls: "mid" },
  ignored_overridden: { icon: "chat", zh: "自主手打", en: "Manual Override", cls: "miss" },
  dismissed: { zh: "× 忽略", en: "× Dismissed", cls: "mute" },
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
  const { tr } = useI18n();
  const [section, setSection] = useState("knowledge"); // "knowledge" | "style"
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
        <div className="modal-head sm-modal-head">
          <div className="sm-head-top">
            <div className="style-head-title">
              <h3><Icon name="brain" size={14} /> {tr("记忆中心", "Memory Center")}</h3>
            </div>
            <div className="sm-section-switch">
              <button
                type="button"
                className={`btn btn-xs ${section === "knowledge" ? "btn-primary" : "btn-ghost"}`}
                onClick={() => setSection("knowledge")}
              >
                <Icon name="book" size={12} /> {tr("个人档案", "Knowledge")}
              </button>
              <button
                type="button"
                className={`btn btn-xs ${section === "style" ? "btn-primary" : "btn-ghost"}`}
                onClick={() => setSection("style")}
              >
                <Icon name="brain" size={12} /> {tr("思维镜像", "Style Mirror")}
                <span className="mono" style={{ opacity: 0.75, marginLeft: 4 }}>v{prof.version || 0}</span>
              </button>
            </div>
            <button type="button" className="btn btn-sm btn-icon sm-close-btn" onClick={onClose} aria-label={tr("关闭", "Close")}>
              <Icon name="close" size={15} />
            </button>
          </div>
          {section === "style" && (
            <div className="card-quick-actions sm-style-actions">
              <button
                type="button"
                className="btn btn-xs btn-accent"
                disabled={learning}
                onClick={() => onTriggerRollup?.()}
                title={tr(
                  "跨全部历史会话、全量反馈与历次复盘做一次深度金字塔总复盘",
                  "Run a deep pyramidal rollup across all session history, feedback, and past reviews"
                )}
              >
                <Icon name="book" size={14} /> {tr("深度总复盘", " Deep Rollup")}
              </button>
              <button
                type="button"
                className="btn btn-xs btn-primary"
                disabled={learning}
                onClick={() => onTriggerLearn(false)}
              >
                {learning ? <><Icon name="hourglass" size={13} /> {tr("提炼中…", " Learning…")}</> : <><Icon name="brain" size={13} /> {tr("增量学习", " Incremental Learn")}</>}
              </button>
            </div>
          )}
        </div>

        {section === "knowledge" ? (
          <KnowledgeMemoryPanel active={open && section === "knowledge"} />
        ) : (
        <>
        {/* Live learn status / metrics strip */}
        <div className="style-metrics-strip">
          <div className="sm-stat">
            <strong>
              {rules.length}
              {archivedRules.length ? (
                <span className="muted-sm">
                  {tr(`+${archivedRules.length}归档`, `+${archivedRules.length} archived`)}
                </span>
              ) : null}
            </strong>
            <span>{tr("决策规则", "Decision Rules")}</span>
          </div>
          <div className="sm-stat">
            <strong>{metrics.session_digests_count || stats.total_sessions_analyzed || 0}</strong>
            <span>{tr("沉淀会话卡", "Session Digests")}</span>
          </div>
          <div className="sm-stat">
            <strong>{metrics.total_reviews || 0}</strong>
            <span>{tr("历史复盘", "Past Reviews")}</span>
          </div>
          <div className="sm-stat hi">
            <strong>{metrics.total_feedback ? `${metrics.intent_hit_rate ?? metrics.adoption_rate}%` : "—"}</strong>
            <span>
              {tr("意图命中", "Intent Hit")}
              {metrics.total_feedback >= 10
                ? tr(
                    ` (近20次 ${metrics.recent_intent_hit_rate ?? metrics.recent_adoption_rate}% · 点选 ${metrics.adoption_rate}%)`,
                    ` (Last 20: ${metrics.recent_intent_hit_rate ?? metrics.recent_adoption_rate}% · Click ${metrics.adoption_rate}%)`
                  )
                : ""}
            </span>
          </div>
        </div>

        {(learning || styleData?.learn_status) && (
          <div className={`style-status-bar ${learning ? "live" : ""}`}>
            {styleData?.learn_status || tr("正在后台提炼风格…", "Distilling style in background…")}
            {stats.last_learned_local && !learning
              ? tr(` · 上次：${stats.last_learned_local}`, ` · Last: ${stats.last_learned_local}`)
              : ""}
          </div>
        )}

        <div className="modal-tabs">
          <button type="button" className={`mtab ${tab === "rules" ? "active" : ""}`} onClick={() => setTab("rules")}>
            <Icon name="file-text" size={13} /> {tr(`风格档案 (${rules.length})`, ` Style Profile (${rules.length})`)}
          </button>
          <button type="button" className={`mtab ${tab === "reviews" ? "active" : ""}`} onClick={() => setTab("reviews")}>
            <Icon name="book" size={13} /> {tr(
              `长期复盘 (${milestones.length}/${metrics.total_reviews || 0})`,
              `Reviews (${milestones.length}/${metrics.total_reviews || 0})`
            )}
          </button>
          <button type="button" className={`mtab ${tab === "feedback" ? "active" : ""}`} onClick={() => setTab("feedback")}>
            <Icon name="target" size={13} /> {tr(`预测闭环 (${metrics.total_feedback || 0})`, ` Prediction Loop (${metrics.total_feedback || 0})`)}
          </button>
          <button type="button" className={`mtab ${tab === "config" ? "active" : ""}`} onClick={() => setTab("config")}>
            <Icon name="settings" size={14} /> {tr("长效设置", " Settings")}
          </button>
        </div>

        <div className="modal-body" style={{ maxHeight: "64dvh" }}>
          {tab === "rules" && (
            <>
              <div className="card-block">
                <div className="block-head">
                  <h3>{tr("总体办事风格", "Overall Working Style")}</h3>
                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    <button
                      type="button"
                      className={`btn btn-xs ${styleData?.profile?.identity_summary_locked ? "btn-accent" : "btn-ghost"}`}
                      disabled={savingSummary}
                      title={
                        styleData?.profile?.identity_summary_locked
                          ? tr(
                              "已锁定：自动总复盘不会覆写总体风格（点击解锁）",
                              "Locked: auto rollups will not overwrite your overall style (click to unlock)"
                            )
                          : tr(
                              "未锁定：总复盘默认不动，仅高证据量新特质时微调（点击锁定）",
                              "Unlocked: rollups preserve this by default and only refine with strong new evidence (click to lock)"
                            )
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
                      {styleData?.profile?.identity_summary_locked
                        ? <><Icon name="lock" size={13} /> {tr("已锁定", " Locked")}</>
                        : <><Icon name="unlock" size={13} /> {tr("锁定总览", " Lock Summary")}</>}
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
                      {savingSummary ? tr("保存中…", "Saving…") : <><Icon name="save" size={13} /> {tr("保存并锁定", " Save & Lock")}</>}
                    </button>
                  </div>
                </div>
                <textarea
                  rows={3}
                  value={summaryDraft}
                  onChange={(e) => setSummaryDraft(e.target.value)}
                  placeholder={tr("总体决策画像…", "Overall decision-making profile…")}
                />
              </div>

              <form className="card-block" onSubmit={handleAddRuleSubmit}>
                <div className="block-head">
                  <h3>{tr("+ 手动添加一条铁律（也可直接跟助理说）", "+ Add an Iron Rule Manually (or just tell your assistant)")}</h3>
                </div>
                <div className="style-add-grid">
                  <select value={newCat} onChange={(e) => setNewCat(e.target.value)}>
                    {CATEGORIES.map((c) => (
                      <option key={c} value={c}>
                        {categoryLabel(c, tr)}
                      </option>
                    ))}
                  </select>
                  <input
                    type="text"
                    value={newTrigger}
                    onChange={(e) => setNewTrigger(e.target.value)}
                    placeholder={tr("当什么情况发生时…", "When this situation occurs…")}
                  />
                </div>
                <div className="idea-add-form">
                  <input
                    type="text"
                    value={newPattern}
                    onChange={(e) => setNewPattern(e.target.value)}
                    placeholder={tr("我会怎么做 / 怎么要求…", "How I act / what I require…")}
                  />
                  <button type="submit" className="btn btn-sm btn-primary" disabled={addingRule || !newTrigger.trim() || !newPattern.trim()}>
                    {tr("锁定写入", "Lock & Add")}
                  </button>
                </div>
              </form>

              <div className="style-filter-bar">
                <select value={ruleCatFilter} onChange={(e) => setRuleCatFilter(e.target.value)}>
                  <option value="ALL">{tr(`全部分类 (${rules.length})`, `All Categories (${rules.length})`)}</option>
                  {CATEGORIES.map((c) => (
                    <option key={c} value={c}>
                      {categoryLabel(c, tr)} ({rules.filter((r) => r.category === c).length})
                    </option>
                  ))}
                </select>
                <input
                  type="search"
                  value={ruleSearch}
                  onChange={(e) => setRuleSearch(e.target.value)}
                  placeholder={tr("筛选规则关键词…", "Filter rules by keyword…")}
                />
              </div>

              <div className="style-rules-list">
                {filteredRules.length === 0 ? (
                  <div className="radar-empty">{tr("没有匹配的活跃规则。", "No matching active rules.")}</div>
                ) : (
                  filteredRules.map((r) => (
                    <div key={r.id} className={`style-rule-card ${r.locked ? "is-locked" : ""}`}>
                      <div className="style-rule-top">
                        <div className="card-quick-actions">
                          <span className="tag-chip">{categoryLabel(r.category || "个人偏好", tr)}</span>
                          <span className="muted-sm">
                            {r.locked
                              ? <><Icon name="lock" size={13} /> {tr("铁律", " Iron Rule")}</>
                              : tr(
                                  `置信 ${Math.round(Number(r.confidence || 0.6) * 100)}%`,
                                  `Conf ${Math.round(Number(r.confidence || 0.6) * 100)}%`
                                )}{" "}
                            · {tr(`印证 ${r.evidence_count || 1} 次`, `${r.evidence_count || 1}× evidenced`)}
                            {r.source === "rollup" ? tr(" · 归并升维", " · Rollup") : ""}
                          </span>
                        </div>
                        <div className="card-quick-actions">
                          <button
                            type="button"
                            className="btn btn-xs btn-ghost"
                            title={
                              r.locked
                                ? tr("解锁（允许衰减/归并）", "Unlock (allow decay/merging)")
                                : tr("锁定为铁律", "Lock as Iron Rule")
                            }
                            onClick={() => onUpdateRule(r.id, { locked: !r.locked })}
                          >
                            <Icon name={r.locked ? "lock" : "unlock"} size={14} />
                          </button>
                          <button type="button" className="btn btn-xs btn-danger" onClick={() => onDeleteRule(r.id)}>
                            {tr("删", "Del")}
                          </button>
                        </div>
                      </div>
                      <div className="style-rule-trig">{tr("当：", "When: ")}{r.trigger}</div>
                      <div className="style-rule-pat">→ {r.pattern}</div>
                    </div>
                  ))
                )}
              </div>

              {archivedRules.length > 0 && (
                <details className="older-turns-box">
                  <summary className="older-turns-summary">
                    <Icon name="package" size={13} /> {tr(
                      `已归档/已归并规则（${archivedRules.length} 条，永不丢弃，随时可恢复）`,
                      `Archived / Merged Rules (${archivedRules.length}, never discarded, restorable anytime)`
                    )}
                  </summary>
                  <div className="style-rules-list" style={{ marginTop: 8 }}>
                    {archivedRules.map((r) => (
                      <div key={r.id} className="style-rule-card">
                        <div className="style-rule-top">
                          <span className="muted-sm">
                            [{categoryLabel(r.category, tr)}] {r.archive_reason || "archived"}
                          </span>
                          <div className="card-quick-actions">
                            <button type="button" className="btn btn-xs btn-primary" onClick={() => onRestoreRule?.(r.id)}>
                              {tr("恢复", "Restore")}
                            </button>
                            <button type="button" className="btn btn-xs btn-ghost" onClick={() => onDeleteRule(r.id)}>
                              {tr("删", "Del")}
                            </button>
                          </div>
                        </div>
                        <div className="style-rule-trig">{tr("当：", "When: ")}{r.trigger}</div>
                        <div className="style-rule-pat">→ {r.pattern}</div>
                      </div>
                    ))}
                  </div>
                </details>
              )}

              {exemplars.length > 0 && (
                <details className="older-turns-box">
                  <summary className="older-turns-summary">
                    <Icon name="chat" size={13} /> {tr(`真实语感范例（${exemplars.length} 条）`, ` Real Tone Exemplars (${exemplars.length})`)}
                  </summary>
                  <div className="style-rules-list" style={{ marginTop: 8 }}>
                    {exemplars.map((ex) => (
                      <div key={ex.id} className="style-rule-card">
                        <div className="style-rule-top">
                          <span className="muted-sm">{ex.context}</span>
                          <button type="button" className="btn btn-xs btn-ghost" onClick={() => onDeleteExemplar(ex.id)}>
                            ×
                          </button>
                        </div>
                        <div className="style-rule-pat">{tr(`「${ex.user_quote}」`, `"${ex.user_quote}"`)}</div>
                        {ex.takeaway && <div className="muted-sm">{tr("要点：", "Takeaway: ")}{ex.takeaway}</div>}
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
                    <h3><Icon name="building" size={14} /> {tr("长期演进年鉴", " Long-Term Evolution Chronicle")}</h3>
                    {stats.last_rollup_local && (
                      <span className="muted-sm">
                        {tr(`上次总复盘：${stats.last_rollup_local}`, `Last rollup: ${stats.last_rollup_local}`)}
                      </span>
                    )}
                  </div>
                  <div style={{ fontSize: 13, lineHeight: 1.65 }}>{prof.long_term_chronicle}</div>
                </div>
              )}

              {projectPatterns.length > 0 && (
                <div className="card-block">
                  <div className="block-head">
                    <h3><Icon name="folder" size={14} /> {tr("分项目专属工作法（预测时自动按项目召回）", " Per-Project Playbooks (auto-recalled during prediction)")}</h3>
                  </div>
                  <div className="style-rules-list">
                    {projectPatterns.map((pp, idx) => (
                      <div key={idx} className="style-rule-card">
                        <div className="style-rule-trig"><Icon name="folder" size={14} /> {pp.project}</div>
                        <div className="style-rule-pat">{pp.pattern}</div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Pyramidal Milestone Rollups */}
              <div className="card-block">
                <div className="block-head">
                  <h3><Icon name="mountain" size={13} /> {tr(`阶段总复盘里程碑（${milestones.length}）`, ` Milestone Rollups (${milestones.length})`)}</h3>
                  <button type="button" className="btn btn-xs btn-accent" disabled={learning} onClick={() => onTriggerRollup?.()}>
                    {learning ? tr("复盘中…", "Rolling up…") : <><Icon name="refresh" size={13} /> {tr("立即汇总总复盘", " Run Rollup Now")}</>}
                  </button>
                </div>
                {milestones.length === 0 ? (
                  <div className="muted-sm">
                    {tr(
                      "每累积 6 轮增量复盘会自动生成阶段总复盘，也可以点右上角立刻对全部历史数据做一次深度汇总复盘。",
                      "A milestone rollup is generated automatically every 6 incremental reviews, or click the button above to run a deep rollup across all historical data now."
                    )}
                  </div>
                ) : (
                  <div className="style-rules-list">
                    {milestones.map((ms) => (
                      <div key={ms.id} className="style-rule-card is-locked">
                        <div className="style-rule-top">
                          <strong>{ms.title}</strong>
                          <span className="muted-sm">
                            {ms.local} ·{" "}
                            {tr(
                              `${ms.sessions_covered} 会话 / ${ms.feedback_covered} 反馈 · 命中 ${ms.adoption_rate}%`,
                              `${ms.sessions_covered} sessions / ${ms.feedback_covered} feedback · ${ms.adoption_rate}% hit`
                            )}
                          </span>
                        </div>
                        {(ms.core_insights || []).length > 0 && (
                          <div className="style-ms-block">
                            <div className="muted-sm">{tr("核心高杠杆规律：", "High-Leverage Core Insights:")}</div>
                            {ms.core_insights.map((ins, ii) => (
                              <div key={ii} className="style-rule-pat">
                                • {ins}
                              </div>
                            ))}
                          </div>
                        )}
                        {(ms.anti_patterns || []).length > 0 && (
                          <div className="style-ms-block" style={{ marginTop: 4 }}>
                            <div className="muted-sm">{tr("预测误区与避坑：", "Prediction Pitfalls & Anti-Patterns:")}</div>
                            {ms.anti_patterns.map((ap, ai) => (
                              <div key={ai} className="style-rule-trig">
                                <Icon name="alert" size={14} /> {ap}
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
                    <Icon name="receipt" size={13} /> {tr(
                      `永久会话决策记忆卡（共 ${sessionDigests.length} 个会话，不随时间截断）`,
                      `Permanent Session Decision Digests (${sessionDigests.length} sessions, never truncated)`
                    )}
                  </summary>
                  <div className="style-rules-list" style={{ marginTop: 8 }}>
                    {sessionDigests.map((dg) => (
                      <div key={dg.work_id} className="style-rule-card">
                        <div className="style-rule-top">
                          <strong>
                            {dg.title} <span className="tag-chip">{dg.project || dg.engine}</span>
                          </strong>
                          <span className="muted-sm">
                            {tr(`累计 ${dg.turns_covered || 0} 轮`, `${dg.turns_covered || 0} turns`)} · {dg.last_updated_local || ""}
                          </span>
                        </div>
                        {(dg.key_decisions || []).map((d, di) => (
                          <div key={di} className="style-rule-pat">
                            • {d}
                          </div>
                        ))}
                        {(dg.lessons || []).map((l, li) => (
                          <div key={li} className="muted-sm">
                            {tr("↳ 教训：", "↳ Lesson: ")}{l}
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
                  <h3>
                    <Icon name="clock" size={14} /> {tr(
                      `完整历史复盘日志（共 ${revTotal} 条，永不截断）`,
                      `Full Review History (${revTotal} total, never truncated)`
                    )}
                  </h3>
                </div>
                {revItems.length === 0 ? (
                  <div className="muted-sm">
                    {tr("每次增量学习或深度总复盘都会在这里永久留档。", "Every incremental learning run and deep rollup is permanently archived here.")}
                  </div>
                ) : (
                  <div className="style-rules-list">
                    {revItems.map((rv) => (
                      <div key={rv.id} className="style-rule-card">
                        <div className="style-rule-top">
                          <span className="tag-chip">
                            {rv.kind === "deep_rollup"
                              ? <><Icon name="book" size={13} /> {tr("总复盘", " Deep Rollup")}</>
                              : tr(`v${rv.version} 增量复盘`, `v${rv.version} Incremental`)}
                          </span>
                          <span className="muted-sm">
                            {rv.local} ·{" "}
                            {tr(
                              `${rv.turns_added || 0} 轮 / ${rv.feedback_count || 0} 反馈`,
                              `${rv.turns_added || 0} turns / ${rv.feedback_count || 0} feedback`
                            )}
                            {rv.adoption_rate !== null && rv.adoption_rate !== undefined
                              ? tr(` · 命中 ${rv.adoption_rate}%`, ` · ${rv.adoption_rate}% hit`)
                              : ""}
                          </span>
                        </div>
                        <div className="style-rule-pat">{rv.summary}</div>
                        {rv.hits_analysis && <div className="muted-sm"><Icon name="check" size={13} /> {tr("亮点：", " Hits: ")}{rv.hits_analysis}</div>}
                        {rv.misses_analysis && <div className="muted-sm"><Icon name="alert" size={13} /> {tr("纠偏：", " Misses: ")}{rv.misses_analysis}</div>}
                      </div>
                    ))}
                    {revItems.length < revTotal && (
                      <button
                        type="button"
                        className="btn btn-sm btn-ghost"
                        disabled={revLoading}
                        onClick={() => loadReviewsPage(false, revItems.length)}
                      >
                        {revLoading
                          ? tr("加载中…", "Loading…")
                          : tr(`加载更多（剩余 ${revTotal - revItems.length} 条）`, `Load More (${revTotal - revItems.length} remaining)`)}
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
                  {tr("全量统计：共 ", "Totals: ")}
                  <strong>{metrics.total_feedback || 0}</strong>
                  {tr(" 条 · 直接采纳 ", " total · Direct ")}
                  <strong>{metrics.accepted_direct || 0}</strong>
                  {tr(" · 微调采纳 ", " · Edited ")}
                  <strong>{metrics.accepted_edited || 0}</strong>
                  {tr(" · 手打意同 ", " · Manual Aligned ")}
                  <strong>{metrics.manual_aligned || 0}</strong>
                  {tr(" · 部分认同 ", " · Partial ")}
                  <strong>{metrics.manual_partial || 0}</strong>
                  {tr(" · 其余手打 ", " · Other Manual ")}
                  <strong>
                    {Math.max(
                      0,
                      (metrics.ignored_overridden || 0) - (metrics.manual_aligned || 0) - (metrics.manual_partial || 0)
                    )}
                  </strong>
                  {tr(" · 手动忽略 ", " · Dismissed ")}
                  <strong>{metrics.dismissed || 0}</strong>
                  {tr(" · 待消化 ", " · Pending learn ")}
                  <strong>{metrics.unlearned_feedback || 0}</strong>
                  {tr(" 条", "")}
                </div>
              </div>

              <div className="style-filter-bar">
                <select value={fbOutcome} onChange={(e) => setFbOutcome(e.target.value)}>
                  <option value="">{tr(`全部结果 (${metrics.total_feedback || 0})`, `All Outcomes (${metrics.total_feedback || 0})`)}</option>
                  <option value="accepted_direct">{tr("直接采纳", "Accepted As-Is")}</option>
                  <option value="accepted_edited">{tr("微调采纳", "Edited & Accepted")}</option>
                  <option value="manual_aligned">{tr("手打意同", "Manual (Aligned)")}</option>
                  <option value="manual_partial">{tr("手打部分认同", "Manual (Partial)")}</option>
                  <option value="ignored_overridden">{tr("全部自主手打", "All Manual")}</option>
                  <option value="dismissed">{tr("× 手动忽略", "× Dismissed")}</option>
                </select>
                <input
                  type="search"
                  value={fbSearch}
                  onChange={(e) => setFbSearch(e.target.value)}
                  placeholder={tr("搜索会话名、项目或发言内容…", "Search session, project, or text…")}
                />
              </div>

              {fbItems.length === 0 ? (
                <div className="radar-empty">
                  {fbLoading
                    ? tr("加载历史反馈中…", "Loading feedback history…")
                    : tr("暂无匹配的预测反馈记录。", "No matching prediction feedback records.")}
                </div>
              ) : (
                <>
                  {fbItems.map((fb) => {
                    const badgeKey =
                      fb.outcome === "ignored_overridden" && fb.effective_alignment === "aligned"
                        ? "manual_aligned"
                        : fb.outcome === "ignored_overridden" && fb.effective_alignment === "partial"
                        ? "manual_partial"
                        : fb.outcome;
                    const meta = OUTCOME_BADGE[badgeKey] || OUTCOME_BADGE[fb.outcome];
                    const b = meta
                      ? { icon: meta.icon, label: tr(meta.zh, meta.en), cls: meta.cls }
                      : { icon: "", label: fb.outcome, cls: "mute" };
                    return (
                      <div key={fb.id} className="style-rule-card">
                        <div className="style-rule-top">
                          <span className={`fb-badge ${b.cls}`}>
                            {b.icon ? <Icon name={b.icon} size={12} /> : null} {b.label}
                          </span>
                          <span className="muted-sm">
                            {fb.title || fb.work_id?.slice(0, 8)} {fb.project ? `(${fb.project})` : ""} · {fb.local || ""}
                          </span>
                        </div>
                        {(fb.predicted_options || []).map((opt, oi) => (
                          <div key={oi} className="muted-sm">
                            <Icon name="orb" size={12} /> {tr(`猜${oi + 1}：「${opt}」`, `Pred ${oi + 1}: "${opt}"`)}
                          </div>
                        ))}
                        {fb.actual_user_text && (
                          <div className="style-rule-pat">
                            <Icon name="user" size={12} /> {tr(`你实际发：「${fb.actual_user_text}」`, `You actually sent: "${fb.actual_user_text}"`)}
                          </div>
                        )}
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
                      {fbLoading
                        ? tr("加载中…", "Loading…")
                        : tr(
                            `加载更多历史记录（已显示 ${fbItems.length} / ${fbTotal}）`,
                            `Load More (${fbItems.length} / ${fbTotal} shown)`
                          )}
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
                <span>
                  {tr(
                    "每次会话进入「等你输入」时，后台自动悄悄预测好下一步（推荐开启）",
                    "Silently predict the next reply in the background whenever a session enters \"Waiting for You\" (recommended)"
                  )}
                </span>
              </label>
              <label className="inline-check">
                <input type="checkbox" checked={autoLearn} onChange={(e) => setAutoLearn(e.target.checked)} />
                <span>
                  {tr(
                    "长效增量学习 + 金字塔总复盘：不截断历史对话，每累积 6 轮自动沉淀里程碑",
                    "Long-term incremental learning + pyramidal rollups: never truncate history; auto-distill a milestone every 6 rounds"
                  )}
                </span>
              </label>
              <div className="two-col">
                <div>
                  <label className="field-label">{tr("自动进化周期（小时）", "Auto-Evolution Interval (hours)")}</label>
                  <select value={intervalHours} onChange={(e) => setIntervalHours(Number(e.target.value))}>
                    {[2, 4, 6, 12, 24, 48].map((h) => (
                      <option key={h} value={h}>
                        {tr(`每 ${h} 小时`, `Every ${h} hours`)}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="field-label">{tr("预测 / 学习所用模型", "Prediction / Learning Model")}</label>
                  <select value={predictModel} onChange={(e) => setPredictModel(e.target.value)}>
                    <option value="">{tr("默认（跟随助理设置）", "Default (follow assistant settings)")}</option>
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
                    <Icon name="refresh" size={14} /> {tr("分批全量重学全部会话", " Re-Learn All Sessions")}
                  </button>
                  <button type="button" className="btn btn-sm btn-accent" disabled={learning} onClick={() => onTriggerRollup?.()}>
                    <Icon name="book" size={14} /> {tr("执行阶段总复盘", " Run Milestone Rollup")}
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
                  <Icon name="save" size={14} /> {tr("保存长效设置", " Save Settings")}
                </button>
              </div>
            </div>
          )}
        </div>
        </>
        )}
      </div>
    </div>
  );
}
