import React, { useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";

function fmtTokens(n) {
  const num = Number(n || 0);
  if (!Number.isFinite(num) || num <= 0) return "0";
  if (num >= 1_000_000) return `${(num / 1_000_000).toFixed(1)}M`;
  if (num >= 1_000) return `${(num / 1_000).toFixed(num >= 100_000 ? 0 : 1)}k`;
  return String(Math.round(num));
}

function fmtDuration(sec) {
  const s = Math.max(0, Math.floor(Number(sec || 0)));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const rem = s % 60;
  if (m < 60) return rem > 0 ? `${m}m ${rem}s` : `${m}m`;
  const h = Math.floor(m / 60);
  const rm = m % 60;
  return rm > 0 ? `${h}h ${rm}m` : `${h}h`;
}

const GOAL_STATUS_META = {
  active: { zh: "进行中", en: "Active", cls: "is-active" },
  paused: { zh: "已暂停", en: "Paused", cls: "is-paused" },
  blocked: { zh: "已阻塞", en: "Blocked", cls: "is-warn" },
  usageLimited: { zh: "额度受限", en: "Usage Limited", cls: "is-warn" },
  budgetLimited: { zh: "预算已达", en: "Budget Reached", cls: "is-warn" },
  complete: { zh: "已完成", en: "Complete", cls: "is-done" },
};

export function CodexGoalBar({
  workId,
  goal,
  compact = false,
  editorOpen = false,
  onCloseEditor = null,
  onChanged = null,
}) {
  const { tr } = useI18n();
  const [editing, setEditing] = useState(false);
  const [objective, setObjective] = useState("");
  const [budgetText, setBudgetText] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  useEffect(() => {
    setEditing(Boolean(editorOpen));
    setErr("");
    if (editorOpen) {
      setObjective(goal?.objective || "");
      setBudgetText(goal?.token_budget ? String(goal.token_budget) : "");
    }
  }, [editorOpen, workId]);

  const openEdit = () => {
    setObjective(goal?.objective || "");
    setBudgetText(goal?.token_budget ? String(goal.token_budget) : "");
    setErr("");
    setEditing(true);
  };

  const closeEdit = () => {
    setEditing(false);
    setErr("");
    onCloseEditor?.();
  };

  const handleSave = async (e) => {
    e?.preventDefault?.();
    const cleanObj = objective.trim();
    if (!cleanObj) {
      setErr(tr("请填写目标描述", "Please enter a goal objective"));
      return;
    }
    const rawBudget = budgetText.trim();
    let parsedBudget = null;
    if (rawBudget) {
      const m = rawBudget.toLowerCase().match(/^(\d+(?:\.\d+)?)\s*([km])?$/);
      if (!m) {
        setErr(tr("Token 预算格式如 500000 或 500k", "Use an integer or 500k / 2m"));
        return;
      }
      const mult = m[2] === "m" ? 1_000_000 : m[2] === "k" ? 1_000 : 1;
      parsedBudget = Math.round(parseFloat(m[1]) * mult);
      if (!Number.isFinite(parsedBudget) || parsedBudget <= 0) {
        setErr(tr("Token 预算必须大于 0", "Token budget must be > 0"));
        return;
      }
    }
    setBusy(true);
    setErr("");
    try {
      const payload = {
        objective: cleanObj,
        status: goal?.status === "paused" ? "paused" : "active",
      };
      if (parsedBudget !== null) {
        payload.token_budget = parsedBudget;
      } else if (goal?.token_budget) {
        payload.clear_token_budget = true;
      }
      const res = await api(`/api/managed/${encodeURIComponent(workId)}/goal`, {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setEditing(false);
      onCloseEditor?.();
      onChanged?.(res?.goal || null);
    } catch (ex) {
      setErr(ex?.message || tr("设置 Goal 失败", "Failed to save goal"));
    } finally {
      setBusy(false);
    }
  };

  const handleTogglePause = async () => {
    if (!goal || busy) return;
    const nextStatus = goal.status === "active" ? "paused" : "active";
    setBusy(true);
    setErr("");
    try {
      const res = await api(`/api/managed/${encodeURIComponent(workId)}/goal`, {
        method: "POST",
        body: JSON.stringify({ status: nextStatus }),
      });
      onChanged?.(res?.goal || null);
    } catch (ex) {
      setErr(ex?.message || tr("切换状态失败", "Failed to update goal status"));
    } finally {
      setBusy(false);
    }
  };

  const handleClear = async () => {
    if (busy) return;
    setBusy(true);
    setErr("");
    try {
      await api(`/api/managed/${encodeURIComponent(workId)}/goal`, { method: "DELETE" });
      setEditing(false);
      onCloseEditor?.();
      onChanged?.(null);
    } catch (ex) {
      setErr(ex?.message || tr("清除 Goal 失败", "Failed to clear goal"));
    } finally {
      setBusy(false);
    }
  };

  if (!goal && !editing) {
    if (!compact) return null;
    return (
      <div className="codex-goal-wrap is-compact">
        <button type="button" className="codex-goal-trigger-inline" onClick={openEdit}>
          <span className="codex-goal-tag">Goal</span>
          <span className="codex-goal-muted">{tr("目标长跑模式 · 点击设定", "Goal mode · Tap to set")}</span>
        </button>
      </div>
    );
  }

  if (editing) {
    return (
      <div className={`codex-goal-wrap ${compact ? "is-compact" : ""}`}>
        <form className="codex-goal-editor" onSubmit={handleSave}>
          <div className="codex-goal-editor-row">
            <span className="codex-goal-tag">Goal</span>
            <input
              type="text"
              className="codex-goal-input"
              value={objective}
              onChange={(e) => setObjective(e.target.value)}
              placeholder={tr("输入长期目标（Codex 将持续推进直至完成或触达预算）…", "Enter long-running goal objective…")}
              disabled={busy}
              autoFocus
            />
          </div>
          <div className="codex-goal-editor-foot">
            <input
              type="text"
              className="codex-goal-budget-input"
              value={budgetText}
              onChange={(e) => setBudgetText(e.target.value)}
              placeholder={tr("Token 预算（可选，如 500k）", "Token budget (opt, e.g. 500k)")}
              disabled={busy}
            />
            <div className="codex-goal-actions">
              <button type="submit" className="btn btn-xs btn-primary" disabled={busy}>
                {busy ? tr("保存中…", "Saving…") : goal ? tr("保存", "Save") : tr("开启 Goal", "Start Goal")}
              </button>
              <button type="button" className="btn btn-xs btn-ghost" onClick={closeEdit} disabled={busy}>
                {tr("取消", "Cancel")}
              </button>
            </div>
          </div>
          {err && <div className="codex-goal-err">{err}</div>}
        </form>
      </div>
    );
  }

  const meta = GOAL_STATUS_META[goal.status] || { zh: goal.status || "Goal", en: goal.status || "Goal", cls: "" };
  const tokenText = goal.token_budget
    ? `${fmtTokens(goal.tokens_used)} / ${fmtTokens(goal.token_budget)}`
    : fmtTokens(goal.tokens_used);
  const timeText = fmtDuration(goal.time_used_seconds);

  return (
    <div className={`codex-goal-wrap ${compact ? "is-compact" : ""}`}>
      <div className="codex-goal-bar">
        <span className={`codex-goal-badge ${meta.cls}`}>
          Goal · {tr(meta.zh, meta.en)}
        </span>
        <span className="codex-goal-obj" title={goal.objective}>
          {goal.objective}
        </span>
        <span className="codex-goal-stats" title={tr("已用时间 / 已耗 Token", "Time / Tokens used")}>
          {timeText} · {tokenText} tok
        </span>
        <div className="codex-goal-actions">
          {(goal.status === "active" || goal.status === "paused" || goal.status === "blocked") && (
            <button type="button" className="btn btn-xs btn-ghost" onClick={handleTogglePause} disabled={busy}>
              {goal.status === "active" ? tr("暂停", "Pause") : tr("继续", "Resume")}
            </button>
          )}
          <button type="button" className="btn btn-xs btn-ghost" onClick={openEdit} disabled={busy}>
            {tr("编辑", "Edit")}
          </button>
          <button type="button" className="btn btn-xs btn-ghost" onClick={handleClear} disabled={busy}>
            {tr("清除", "Clear")}
          </button>
        </div>
      </div>
      {err && <div className="codex-goal-err">{err}</div>}
    </div>
  );
}
