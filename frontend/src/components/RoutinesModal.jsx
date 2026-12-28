import React, { useEffect, useState } from "react";
import { Icon } from "./Icons";
import { api } from "../api";
import { useBackdropClose } from "../hooks/useBackdropClose";
import { useI18n } from "../i18n";

function formatLocalTomorrow9() {
  const d = new Date();
  d.setDate(d.getDate() + 1);
  const yyyy = d.getFullYear();
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  return `${yyyy}-${mm}-${dd} 09:00`;
}

export function RoutinesModal({
  open,
  routinesState,
  watchers = [],
  onClose,
  onRefreshRoutines,
  onCancelWatcher,
  toast,
}) {
  const { tr } = useI18n();
  const backdrop = useBackdropClose(onClose);
  const [tab, setTab] = useState("routines"); // "routines" | "watchers" | "history"
  const [kind, setKind] = useState("once"); // "once" | "recurring"
  const [onceType, setOnceType] = useState("delay"); // "delay" | "at"
  const [delay, setDelay] = useState("30m");
  const [runAt, setRunAt] = useState("");
  const [scheduleType, setScheduleType] = useState("daily"); // "daily" | "weekdays" | "interval"
  const [timeOfDay, setTimeOfDay] = useState("09:00");
  const [intervalMinutes, setIntervalMinutes] = useState(60);
  const [actionMode, setActionMode] = useState("notify"); // "notify" | "assistant_prompt"
  const [title, setTitle] = useState("");
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [busyId, setBusyId] = useState("");

  useEffect(() => {
    if (!open) return;
    onRefreshRoutines?.();
  }, [open]);

  if (!open) return null;

  const pausedAll = Boolean(routinesState?.paused_all);
  const routines = Array.isArray(routinesState?.routines) ? routinesState.routines : [];
  const history = Array.isArray(routinesState?.history) ? routinesState.history : [];
  const watcherList = Array.isArray(watchers) ? watchers : [];

  const scheduleLabel = (r) => {
    if (r.kind === "once") return tr("一次性", "One-shot");
    if (r.schedule_type === "daily") return tr(`每天 ${r.time_of_day || ""}`, `Daily ${r.time_of_day || ""}`);
    if (r.schedule_type === "weekdays") return tr(`工作日 ${r.time_of_day || ""}`, `Weekdays ${r.time_of_day || ""}`);
    if (r.schedule_type === "interval") return tr(`每 ${r.interval_minutes} 分钟`, `Every ${r.interval_minutes}m`);
    return r.schedule_type || "";
  };

  const statusLabel = (st) => {
    if (st === "ok" || st === "manual_ok") return tr("已触发", "Triggered");
    if (st === "missed_coalesced") return tr("离线顺延", "Coalesced");
    if (st === "expired") return tr("已过期", "Expired");
    if (st === "error") return tr("失败", "Error");
    return st || "";
  };

  async function handleCreate(e) {
    e?.preventDefault?.();
    if (busy) return;
    const cleanText = text.trim();
    if (!cleanText) {
      toast?.(tr("请输入提醒内容或提示词", "Please enter reminder text or prompt"), "warn");
      return;
    }
    setBusy(true);
    try {
      const payload = {
        kind,
        title: title.trim(),
        text: cleanText,
        action_mode: actionMode,
      };
      if (kind === "once") {
        if (onceType === "delay") payload.delay = delay.trim();
        else payload.run_at = runAt.trim();
      } else {
        payload.schedule_type = scheduleType;
        if (scheduleType === "interval") payload.interval_minutes = Number(intervalMinutes) || 60;
        else payload.time_of_day = timeOfDay.trim();
      }
      await api("/api/routines", { method: "POST", body: JSON.stringify(payload) });
      setTitle("");
      setText("");
      await onRefreshRoutines?.();
      toast?.(tr("已添加定时提醒", "Scheduled reminder added"), "ok");
    } catch (err) {
      toast?.(err?.message || tr("添加失败", "Failed to add"), "warn");
    } finally {
      setBusy(false);
    }
  }

  async function handleToggle(r) {
    if (busyId) return;
    setBusyId(r.id);
    try {
      await api(`/api/routines/${encodeURIComponent(r.id)}`, {
        method: "PATCH",
        body: JSON.stringify({ enabled: !r.enabled }),
      });
      await onRefreshRoutines?.();
    } catch (err) {
      toast?.(err?.message || tr("切换状态失败", "Failed to toggle"), "warn");
    } finally {
      setBusyId("");
    }
  }

  async function handleDelete(id) {
    if (busyId) return;
    setBusyId(id);
    try {
      await api(`/api/routines/${encodeURIComponent(id)}`, { method: "DELETE" });
      await onRefreshRoutines?.();
      toast?.(tr("已删除", "Deleted"), "ok");
    } catch (err) {
      toast?.(err?.message || tr("删除失败", "Failed to delete"), "warn");
    } finally {
      setBusyId("");
    }
  }

  async function handleRunNow(id) {
    if (busyId) return;
    setBusyId(id);
    try {
      const res = await api(`/api/routines/${encodeURIComponent(id)}/run-now`, { method: "POST" });
      await onRefreshRoutines?.();
      toast?.(
        res?.ok ? tr("已手动触发一次", "Triggered manually") : tr(`触发异常：${res?.history?.detail || ""}`, `Trigger error: ${res?.history?.detail || ""}`),
        res?.ok ? "ok" : "warn"
      );
    } catch (err) {
      toast?.(err?.message || tr("手动触发失败", "Run failed"), "warn");
    } finally {
      setBusyId("");
    }
  }

  async function handleTogglePauseAll() {
    if (busy) return;
    setBusy(true);
    try {
      await api("/api/routines/pause-all", {
        method: "POST",
        body: JSON.stringify({ paused: !pausedAll }),
      });
      await onRefreshRoutines?.();
      toast?.(
        !pausedAll ? tr("已全局暂停全部定时提醒", "All scheduled routines paused") : tr("已恢复定时提醒（逾期周期已自动顺延）", "Routines resumed"),
        "ok"
      );
    } catch (err) {
      toast?.(err?.message || tr("操作失败", "Action failed"), "warn");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="modal-backdrop" {...backdrop}>
      <div className="modal modal-wide" style={{ maxWidth: 640 }}>
        <div className="modal-head">
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <h3><Icon name="clock" size={15} /> {tr("盯盘与定时", "Watchers & Routines")}</h3>
            <button
              type="button"
              className={`btn btn-xs ${pausedAll ? "btn-handoff-suggest" : "btn-ghost"}`}
              disabled={busy}
              onClick={handleTogglePauseAll}
              title={tr("一键暂停或恢复所有定时提醒与周期例程", "Pause or resume all scheduled routines")}
            >
              {pausedAll ? tr("已全局暂停 · 点击恢复", "Paused All · Resume") : tr("全局暂停", "Pause All")}
            </button>
          </div>
          <button type="button" className="btn btn-sm btn-icon" onClick={onClose}>
            <Icon name="close" size={15} />
          </button>
        </div>

        <div className="modal-tabs">
          <button type="button" className={`mtab ${tab === "routines" ? "active" : ""}`} onClick={() => setTab("routines")}>
            <Icon name="clock" size={13} /> {tr(`定时 (${routines.filter((r) => r.enabled && r.status === "scheduled").length})`, `Routines (${routines.filter((r) => r.enabled && r.status === "scheduled").length})`)}
          </button>
          <button type="button" className={`mtab ${tab === "watchers" ? "active" : ""}`} onClick={() => setTab("watchers")}>
            <Icon name="eye" size={13} /> {tr(`后台盯盘 (${watcherList.length})`, `Watchers (${watcherList.length})`)}
          </button>
          <button type="button" className={`mtab ${tab === "history" ? "active" : ""}`} onClick={() => setTab("history")}>
            <Icon name="file-text" size={13} /> {tr(`触发记录 (${history.length})`, `History (${history.length})`)}
          </button>
        </div>

        <div className="modal-body" style={{ display: "flex", flexDirection: "column", gap: 12, maxHeight: "72vh", overflowY: "auto" }}>
          {tab === "routines" && (
            <>
              <form className="card-block subtle" onSubmit={handleCreate} style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center", justifyContent: "space-between" }}>
                  <div style={{ display: "flex", gap: 6 }}>
                    <button
                      type="button"
                      className={`btn btn-xs ${kind === "once" ? "btn-primary" : "btn-ghost"}`}
                      onClick={() => setKind("once")}
                    >
                      {tr("一次性提醒", "One-shot")}
                    </button>
                    <button
                      type="button"
                      className={`btn btn-xs ${kind === "recurring" ? "btn-primary" : "btn-ghost"}`}
                      onClick={() => setKind("recurring")}
                    >
                      {tr("周期例程", "Recurring")}
                    </button>
                  </div>
                  <div style={{ display: "flex", gap: 6 }}>
                    <button
                      type="button"
                      className={`btn btn-xs ${actionMode === "notify" ? "btn-accent" : "btn-ghost"}`}
                      onClick={() => setActionMode("notify")}
                      title={tr("到点直接弹出提醒消息，零模型 Token 消耗", "Zero-token system reminder notice")}
                    >
                      {tr("零消耗提醒", "0-Token Notify")}
                    </button>
                    <button
                      type="button"
                      className={`btn btn-xs ${actionMode === "assistant_prompt" ? "btn-accent" : "btn-ghost"}`}
                      onClick={() => setActionMode("assistant_prompt")}
                      title={tr("到点发给主助理自动执行（附带只读安全约束）", "Dispatch prompt to assistant (read-only guard)")}
                    >
                      {tr("触发助理", "Run Assistant")}
                    </button>
                  </div>
                </div>

                {kind === "once" ? (
                  <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                    <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                      {[
                        { label: tr("30分钟后", "In 30m"), type: "delay", val: "30m" },
                        { label: tr("1小时后", "In 1h"), type: "delay", val: "1h" },
                        { label: tr("2小时后", "In 2h"), type: "delay", val: "2h" },
                        { label: tr("明早 9:00", "Tomorrow 09:00"), type: "at", val: formatLocalTomorrow9() },
                      ].map((p) => (
                        <button
                          key={p.label}
                          type="button"
                          className="btn btn-xs btn-ghost"
                          onClick={() => {
                            setOnceType(p.type);
                            if (p.type === "delay") setDelay(p.val);
                            else setRunAt(p.val);
                          }}
                        >
                          {p.label}
                        </button>
                      ))}
                    </div>
                    <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                      <select
                        value={onceType}
                        onChange={(e) => setOnceType(e.target.value)}
                        style={{ width: 120 }}
                      >
                        <option value="delay">{tr("相对延迟", "Delay")}</option>
                        <option value="at">{tr("指定时间", "Exact Time")}</option>
                      </select>
                      {onceType === "delay" ? (
                        <input
                          type="text"
                          value={delay}
                          onChange={(e) => setDelay(e.target.value)}
                          placeholder={tr("如 30m、2h、1h30m", "e.g. 30m, 2h, 1h30m")}
                          style={{ flex: 1, minWidth: 160 }}
                        />
                      ) : (
                        <input
                          type="text"
                          value={runAt}
                          onChange={(e) => setRunAt(e.target.value)}
                          placeholder={tr("如 11:00 或 2026-12-29 11:00", "e.g. 11:00 or 2026-12-29 11:00")}
                          style={{ flex: 1, minWidth: 160 }}
                        />
                      )}
                    </div>
                  </div>
                ) : (
                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                    <select
                      value={scheduleType}
                      onChange={(e) => setScheduleType(e.target.value)}
                      style={{ width: 140 }}
                    >
                      <option value="daily">{tr("每天", "Daily")}</option>
                      <option value="weekdays">{tr("工作日 (一~五)", "Weekdays")}</option>
                      <option value="interval">{tr("固定间隔 (≥15分)", "Interval (≥15m)")}</option>
                    </select>
                    {scheduleType === "interval" ? (
                      <input
                        type="number"
                        min={15}
                        max={10080}
                        value={intervalMinutes}
                        onChange={(e) => setIntervalMinutes(e.target.value)}
                        placeholder={tr("分钟数 (≥15)", "Minutes (≥15)")}
                        style={{ width: 140 }}
                      />
                    ) : (
                      <input
                        type="time"
                        value={timeOfDay}
                        onChange={(e) => setTimeOfDay(e.target.value)}
                        style={{ width: 140 }}
                      />
                    )}
                    <input
                      type="text"
                      value={title}
                      onChange={(e) => setTitle(e.target.value)}
                      placeholder={tr("简短标题（可选）", "Short title (optional)")}
                      maxLength={80}
                      style={{ flex: 1, minWidth: 140 }}
                    />
                  </div>
                )}

                <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                  <input
                    type="text"
                    value={text}
                    onChange={(e) => setText(e.target.value)}
                    placeholder={
                      actionMode === "assistant_prompt"
                        ? tr("输入到点让助理执行的只读巡检/汇总指令…", "Read-only prompt for assistant…")
                        : tr("输入到点提醒内容，如：上午11点开会 / 检查实验结果…", "Reminder text, e.g. Standup at 11:00…")
                    }
                    style={{ flex: 1 }}
                  />
                  <button type="submit" className="btn btn-sm btn-primary" disabled={busy}>
                    {busy ? "…" : tr("添加", "Add")}
                  </button>
                </div>
              </form>

              {routines.length === 0 ? (
                <div className="muted-sm" style={{ textAlign: "center", padding: "18px 8px" }}>
                  {tr(
                    "暂无定时提醒或周期例程。也可以直接对助理说「明天11点提醒我……」由它帮你设定。",
                    "No reminders or routines yet. You can also ask the assistant to set one in chat."
                  )}
                </div>
              ) : (
                <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  {routines.map((r) => {
                    const isDone = r.status === "completed" || r.status === "expired";
                    return (
                      <div
                        key={r.id}
                        className="card-block"
                        style={{
                          padding: "10px 12px",
                          opacity: isDone || !r.enabled ? 0.72 : 1,
                          display: "flex",
                          flexDirection: "column",
                          gap: 6,
                        }}
                      >
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 8, flexWrap: "wrap" }}>
                          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", minWidth: 0 }}>
                            <strong style={{ fontSize: 13.5 }}>{r.title || r.text}</strong>
                            <span className="tag-chip">{scheduleLabel(r)}</span>
                            <span className="tag-chip">
                              {r.action_mode === "assistant_prompt" ? tr("助理执行", "Assistant") : tr("0 Token 提醒", "0-Token")}
                            </span>
                            {isDone && <span className="tag-chip">{statusLabel(r.status === "completed" ? "ok" : r.status)}</span>}
                            {!isDone && !r.enabled && <span className="tag-chip">{tr("已暂停", "Paused")}</span>}
                          </div>
                          <div style={{ display: "flex", gap: 4, flexShrink: 0 }}>
                            {!isDone && (
                              <button
                                type="button"
                                className="btn btn-xs btn-ghost"
                                disabled={busyId === r.id}
                                onClick={() => handleToggle(r)}
                              >
                                {r.enabled ? tr("暂停", "Pause") : tr("启用", "Enable")}
                              </button>
                            )}
                            <button
                              type="button"
                              className="btn btn-xs btn-ghost"
                              disabled={busyId === r.id}
                              onClick={() => handleRunNow(r.id)}
                              title={tr("立即测试触发一次", "Test trigger now")}
                            >
                              {tr("测试", "Test")}
                            </button>
                            <button
                              type="button"
                              className="btn btn-xs btn-ghost"
                              style={{ color: "var(--coral)" }}
                              disabled={busyId === r.id}
                              onClick={() => handleDelete(r.id)}
                            >
                              {tr("删除", "Delete")}
                            </button>
                          </div>
                        </div>
                        {r.text && r.text !== r.title && (
                          <div className="muted-sm" style={{ fontSize: 12.5 }}>{r.text}</div>
                        )}
                        <div className="muted-sm" style={{ fontSize: 11.5, display: "flex", gap: 12, flexWrap: "wrap" }}>
                          {r.next_run_local && !isDone && (
                            <span>{tr(`下次触发：${r.next_run_local}`, `Next: ${r.next_run_local}`)}</span>
                          )}
                          {r.last_run_local && (
                            <span>{tr(`上次：${r.last_run_local}`, `Last: ${r.last_run_local}`)}</span>
                          )}
                          {r.last_detail && <span>{r.last_detail}</span>}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </>
          )}

          {tab === "watchers" && (
            watcherList.length === 0 ? (
              <div className="muted-sm" style={{ textAlign: "center", padding: "22px 8px" }}>
                {tr(
                  "当前没有活跃的后台盯盘任务。你可以在助理对话里说「等 XX 跑完提醒我 / 通知 YY」。",
                  "No active background watchers. Ask the assistant to watch any running session."
                )}
              </div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {watcherList.map((w) => (
                  <div key={w.id} className="card-block" style={{ padding: "10px 12px", display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10 }}>
                    <div style={{ minWidth: 0 }}>
                      <div style={{ fontSize: 13 }}>
                        <strong>{w.source_title || w.source_work_id?.slice(0, 8)}</strong>
                        {w.target_title ? (
                          <span className="muted-sm">{tr(` 结束后通知 → ${w.target_title}`, ` finishes → notify ${w.target_title}`)}</span>
                        ) : (
                          <span className="muted-sm">{tr(" 结束后提醒我", " finishes → remind me")}</span>
                        )}
                      </div>
                      {w.prompt && <div className="muted-sm" style={{ marginTop: 4, fontSize: 12 }}>{w.prompt}</div>}
                    </div>
                    {onCancelWatcher && (
                      <button type="button" className="btn btn-xs btn-ghost" onClick={() => onCancelWatcher(w.id)}>
                        {tr("取消", "Cancel")}
                      </button>
                    )}
                  </div>
                ))}
              </div>
            )
          )}

          {tab === "history" && (
            history.length === 0 ? (
              <div className="muted-sm" style={{ textAlign: "center", padding: "22px 8px" }}>
                {tr("暂无触发记录", "No trigger history yet")}
              </div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                {history.map((h) => (
                  <div key={h.id} className="card-block subtle" style={{ padding: "8px 12px", fontSize: 12.5 }}>
                    <div style={{ display: "flex", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                      <strong>{h.title || h.routine_id}</strong>
                      <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                        <span className="tag-chip">{statusLabel(h.status)}</span>
                        <span className="muted-sm">{h.triggered_local || ""}</span>
                      </div>
                    </div>
                    {h.detail && <div className="muted-sm" style={{ marginTop: 3 }}>{h.detail}</div>}
                  </div>
                ))}
              </div>
            )
          )}
        </div>
      </div>
    </div>
  );
}
