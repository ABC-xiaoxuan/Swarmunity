import React, { useMemo } from "react";
import { Icon } from "./Icons";
import { useBackdropClose } from "../hooks/useBackdropClose";
import { tr, useI18n } from "../i18n";

function fmtTokens(n) {
  const v = Number(n || 0);
  if (v >= 1_000_000_000) return `${(v / 1_000_000_000).toFixed(2)}B`;
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(1)}M`;
  if (v >= 1_000) return `${(v / 1_000).toFixed(1)}K`;
  return String(v);
}

function fmtUsd(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
  const n = Number(v);
  if (n >= 100) return `$${n.toFixed(1)}`;
  return `$${n.toFixed(2)}`;
}

function pctLevelClass(pct) {
  if (pct < 20) return "low";
  if (pct < 45) return "mid";
  return "ok";
}

export function formatUsagePillText(usage, compact = false) {
  const s = usage?.summary;
  if (!s) {
    return compact ? tr("用量", "Usage") : <><Icon name="chart" size={13} /> {tr("用量", "Usage")}</>;
  }
  const parts = [];
  const gemPct =
    s.gemini_weekly_pct !== null && s.gemini_weekly_pct !== undefined
      ? s.gemini_weekly_pct
      : s.gemini_5h_pct;
  if (gemPct !== null && gemPct !== undefined) {
    parts.push(`${gemPct}%`);
  }
  if (s.codex_balance !== null && s.codex_balance !== undefined) {
    const bal = Number(s.codex_balance);
    parts.push(compact ? `$${Math.round(bal)}` : `$${bal.toFixed(1)}`);
  }
  if (parts.length === 0) {
    return compact ? tr("用量", "Usage") : <><Icon name="chart" size={13} /> {tr("用量", "Usage")}</>;
  }
  return compact ? parts.join("·") : <><Icon name="chart" size={13} /> {parts.join(" · ")}</>;
}

export function formatUsagePillTitle(usage) {
  const s = usage?.summary;
  if (!s) return tr("点击查看 agy & Codex 用量与额度", "Click to view agy & Codex usage and quotas");
  const lines = [];
  if (
    (s.gemini_weekly_pct !== null && s.gemini_weekly_pct !== undefined) ||
    (s.gemini_5h_pct !== null && s.gemini_5h_pct !== undefined)
  ) {
    lines.push(
      tr(
        `Gemini: 周 ${s.gemini_weekly_pct ?? "—"}% / 5h ${s.gemini_5h_pct ?? "—"}%`,
        `Gemini: Weekly ${s.gemini_weekly_pct ?? "—"}% / 5h ${s.gemini_5h_pct ?? "—"}%`
      )
    );
  }
  if (
    (s.claude_weekly_pct !== null && s.claude_weekly_pct !== undefined) ||
    (s.claude_5h_pct !== null && s.claude_5h_pct !== undefined)
  ) {
    lines.push(
      tr(
        `Claude/GPT: 周 ${s.claude_weekly_pct ?? "—"}% / 5h ${s.claude_5h_pct ?? "—"}%`,
        `Claude/GPT: Weekly ${s.claude_weekly_pct ?? "—"}% / 5h ${s.claude_5h_pct ?? "—"}%`
      )
    );
  }
  if (s.codex_balance !== null && s.codex_balance !== undefined) {
    lines.push(
      tr(
        `Codex 余额: $${Number(s.codex_balance).toFixed(2)}（今日 $${Number(s.codex_today_cost || 0).toFixed(2)}）`,
        `Codex Balance: $${Number(s.codex_balance).toFixed(2)} (Today $${Number(s.codex_today_cost || 0).toFixed(2)})`
      )
    );
  }
  if (usage?.fetched_local) {
    lines.push(tr(`缓存于 ${usage.fetched_local}（10 分钟缓存）`, `Cached at ${usage.fetched_local} (10m cache)`));
  }
  return lines.join("\n") + "\n" + tr("点击展开详情", "Click to view details");
}

export function UsageModal({ open, usage, loading, snapshot, onClose, onRefresh }) {
  const { tr } = useI18n();
  const backdropHandlers = useBackdropClose(onClose);
  const activeContexts = useMemo(() => {
    const items = snapshot?.items || [];
    return items
      .filter((it) => {
        if (it.source_type !== "agy" && it.source_type !== "codex" && it.source_type !== "kiro") return false;
        if ((it.memory?.user_stage || "active") !== "active") return false;
        const used = Number(it.worker?.used_tokens || 0);
        const ctx = Number(it.worker?.context_size || 0);
        return used > 0 || ctx > 0;
      })
      .map((it) => {
        const used = Number(it.worker?.used_tokens || 0);
        const ctx = Number(it.worker?.context_size || 0);
        const pct = ctx > 0 ? Math.min(100, Math.round((used / ctx) * 100)) : 0;
        return {
          work_id: it.work_id,
          title: it.title || it.work_id.slice(0, 8),
          engine: it.source_type,
          used,
          ctx,
          pct,
        };
      })
      .sort((a, b) => b.pct - a.pct || b.used - a.used)
      .slice(0, 10);
  }, [snapshot]);

  if (!open) return null;

  const agy = usage?.agy;
  const codex = usage?.codex;
  const daily = codex?.daily || [];
  const maxDailyCost = Math.max(0.01, ...daily.map((d) => Number(d.actual_cost || 0)));

  return (
    <div className="modal-backdrop" {...backdropHandlers}>
      <div className="modal modal-lg usage-modal">
        <div className="modal-head">
          <div>
            <h3><Icon name="chart" size={14} /> {tr("额度与用量监控", " Quota & Usage Monitor")}</h3>
            <div className="muted-sm" style={{ marginTop: 2 }}>
              {usage?.fetched_local
                ? tr(
                    `最近更新：${usage.fetched_local}（后台 10 分钟缓存，零 Token 消耗）`,
                    `Updated: ${usage.fetched_local} (10m background cache, zero token cost)`
                  )
                : tr("按需查询，不频繁轮询", "Fetched on demand, no frequent polling")}
            </div>
          </div>
          <div className="usage-head-acts">
            <button type="button" className="btn btn-sm btn-ghost" disabled={loading} onClick={onRefresh}>
              {loading ? <><Icon name="refresh" size={13} spin /> {tr("刷新中…", "Refreshing…")}</> : <><Icon name="refresh" size={13} /> {tr("刷新", "Refresh")}</>}
            </button>
            <button type="button" className="btn btn-sm btn-icon" onClick={onClose}>
              <Icon name="close" size={15} />
            </button>
          </div>
        </div>

        <div className="modal-body usage-body">
          {!usage && loading ? (
            <div className="empty-state">{tr("正在读取 agy 与 Codex 用量…", "Loading agy & Codex usage…")}</div>
          ) : (
            <>
              {/* Section 1: agy Account Quota */}
              <section className="usage-sec">
                <div className="usage-sec-head">
                  <span className="usage-sec-title"><Icon name="swarm" size={14} /> {tr("agy 账号配额", " agy Account Quota")}</span>
                  <span className="muted-sm">{tr("5 小时 + 周窗口", "5h + Weekly windows")}</span>
                </div>
                {agy?.ok ? (
                  <div className="usage-agy-grid">
                    {(agy.groups || []).map((g) => (
                      <div key={g.name} className="usage-card">
                        <div className="usage-card-title">{g.short_name || g.name}</div>
                        <div className="usage-bars">
                          {(g.buckets || []).map((b) => {
                            const pct = Number(b.remaining_pct ?? 0);
                            return (
                              <div key={b.id} className="usage-bar-row">
                                <div className="usage-bar-meta">
                                  <span>{b.label}</span>
                                  <span className="usage-bar-val">
                                    <strong>{pct.toFixed(0)}%</strong>
                                    {b.reset_in ? (
                                      <span className="muted-sm">{tr(` · ${b.reset_in}重置`, ` · resets ${b.reset_in}`)}</span>
                                    ) : null}
                                  </span>
                                </div>
                                <div className="usage-track">
                                  <div
                                    className={`usage-fill ${pctLevelClass(pct)}`}
                                    style={{ width: `${Math.max(2, Math.min(100, pct))}%` }}
                                  />
                                </div>
                              </div>
                            );
                          })}
                        </div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="usage-err-box">{agy?.error || tr("暂未获取到 agy 配额", "Unable to fetch agy quota")}</div>
                )}
              </section>

              {/* Section 2: Codex Balance & Spend */}
              <section className="usage-sec">
                <div className="usage-sec-head">
                  <span className="usage-sec-title"><Icon name="bolt" size={14} /> {tr("Codex 账单余额", " Codex Billing & Balance")}</span>
                  {codex?.ok && (
                    <span className="muted-sm">
                      {codex.provider}
                      {codex.group_name ? ` · ${codex.group_name}` : ""}
                      {codex.rate_multiplier ? ` (${codex.rate_multiplier}×)` : ""}
                    </span>
                  )}
                </div>
                {codex?.ok ? (
                  <div className="usage-codex-wrap">
                    <div className="usage-kpi-row">
                      <div className={`usage-kpi ${Number(codex.balance || 0) < 5 ? "warn" : ""}`}>
                        <span className="usage-kpi-lbl">{codex.plan_name || tr("剩余余额", "Balance")}</span>
                        <strong className="usage-kpi-num">{fmtUsd(codex.balance)}</strong>
                        <span className="muted-sm">{codex.unit || "USD"}</span>
                      </div>
                      <div className="usage-kpi">
                        <span className="usage-kpi-lbl">{tr("今日实付", "Today Spend")}</span>
                        <strong className="usage-kpi-num">{fmtUsd(codex.today?.actual_cost)}</strong>
                        <span className="muted-sm">{tr(`${codex.today?.requests || 0} 次请求`, `${codex.today?.requests || 0} reqs`)}</span>
                      </div>
                      <div className="usage-kpi">
                        <span className="usage-kpi-lbl">{tr("累计实付", "Total Spend")}</span>
                        <strong className="usage-kpi-num">{fmtUsd(codex.total?.actual_cost)}</strong>
                        <span className="muted-sm">{fmtTokens(codex.total?.total_tokens)} tok</span>
                      </div>
                      <div className="usage-kpi">
                        <span className="usage-kpi-lbl">{tr("缓存命中率", "Cache Hit Rate")}</span>
                        <strong className="usage-kpi-num">{Number(codex.total?.cache_hit_pct || 0).toFixed(1)}%</strong>
                        <span className="muted-sm">
                          {tr(
                            `今日 ${Number(codex.today?.cache_hit_pct || 0).toFixed(1)}%`,
                            `Today ${Number(codex.today?.cache_hit_pct || 0).toFixed(1)}%`
                          )}
                        </span>
                      </div>
                    </div>

                    {daily.length > 0 && (
                      <div className="usage-card" style={{ marginTop: 10 }}>
                        <div className="usage-card-title">{tr("每日实际消费", "Daily Actual Spend")}</div>
                        <div className="usage-daily-list">
                          {[...daily].reverse().slice(0, 7).map((d) => {
                            const wPct = Math.max(2, Math.round((Number(d.actual_cost || 0) / maxDailyCost) * 100));
                            return (
                              <div key={d.date} className="usage-daily-row">
                                <span className="usage-daily-date">{d.date.slice(5)}</span>
                                <div className="usage-daily-track">
                                  <div className="usage-daily-bar" style={{ width: `${wPct}%` }} />
                                </div>
                                <span className="usage-daily-val">
                                  <strong>{fmtUsd(d.actual_cost)}</strong>
                                  <span className="muted-sm">{tr(` · ${d.requests}次`, ` · ${d.requests} reqs`)}</span>
                                </span>
                              </div>
                            );
                          })}
                        </div>
                      </div>
                    )}

                    {(codex.models || []).length > 0 && (
                      <div className="usage-card" style={{ marginTop: 10 }}>
                        <div className="usage-card-title">{tr("按模型统计", "By Model")}</div>
                        <div className="usage-model-list">
                          {codex.models.slice(0, 6).map((m) => (
                            <div key={m.model} className="usage-model-row">
                              <span className="mono">{m.model}</span>
                              <span className="muted-sm">
                                {tr(
                                  `${m.requests}次 · ${fmtTokens(m.total_tokens)} · 命中 ${m.cache_hit_pct}%`,
                                  `${m.requests} reqs · ${fmtTokens(m.total_tokens)} · Hit ${m.cache_hit_pct}%`
                                )}
                              </span>
                              <strong>{fmtUsd(m.actual_cost)}</strong>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>
                ) : (
                  <div className="usage-err-box">{codex?.error || tr("暂未获取到 Codex 余额", "Unable to fetch Codex balance")}</div>
                )}
              </section>

              {/* Section 3: Active Managed Session Context Watermark (zero extra API call!) */}
              {activeContexts.length > 0 && (
                <section className="usage-sec">
                  <div className="usage-sec-head">
                    <span className="usage-sec-title"><Icon name="brain" size={14} /> {tr("活跃会话上下文水位", " Active Session Context Usage")}</span>
                    <span className="muted-sm">{tr("来自当前快照，零额外请求", "From live snapshot, zero extra requests")}</span>
                  </div>
                  <div className="usage-card">
                    <div className="usage-ctx-list">
                      {activeContexts.map((c) => (
                        <div key={c.work_id} className="usage-ctx-row">
                          <span className="usage-ctx-name" title={c.title}>
                            <span className={`usage-eng-dot ${c.engine}`} />
                            {c.title}
                          </span>
                          <div className="usage-track sm">
                            <div
                              className={`usage-fill ${c.pct >= 80 ? "low" : c.pct >= 55 ? "mid" : "ok"}`}
                              style={{ width: `${Math.max(3, c.pct || 8)}%` }}
                            />
                          </div>
                          <span className="usage-ctx-val mono">
                            {fmtTokens(c.used)}
                            {c.ctx ? `/${fmtTokens(c.ctx)}` : ""}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                </section>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
