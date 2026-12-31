import React, { useEffect, useRef, useState } from "react";
import { Icon } from "./Icons";
import { useI18n } from "../i18n";

const INTENT_META = {
  push: { zh: "推进", en: "Push" },
  pivot: { zh: "换招", en: "Pivot" },
  clarify: { zh: "问清", en: "Clarify" },
  verify: { zh: "核查", en: "Verify" },
};

function getIntentKey(sug) {
  const k = String(sug?.intent || "").trim().toLowerCase();
  return Object.prototype.hasOwnProperty.call(INTENT_META, k) ? k : "";
}

export function PredictionBar({
  prediction,
  predicting = false,
  compact = false,
  onFill,
  onSendDirect,
  onParkSession,
  onDismiss,
  onRefresh,
}) {
  const { tr } = useI18n();
  const [idx, setIdx] = useState(0);
  const [expanded, setExpanded] = useState(true);
  const barRef = useRef(null);
  const decision = prediction?.decision || ((prediction?.suggestions || []).length > 0 ? "reply" : "skip");
  const suggestions = prediction?.suggestions || [];
  const isReplyReady = prediction?.status === "ready" && decision === "reply" && suggestions.length > 0;
  const isParkReady = prediction?.status === "ready" && decision === "park";

  useEffect(() => {
    setIdx(0);
    setExpanded(true);
  }, [prediction?.turn_key]);

  useEffect(() => {
    setIdx(0);
  }, [prediction?.generated_at]);

  // Auto-collapse (non-destructively) whenever the user clicks/taps anywhere outside the prediction bar
  useEffect(() => {
    if (!expanded || (!isReplyReady && !isParkReady)) return;
    const onPointerDown = (e) => {
      const el = barRef.current;
      if (el && !el.contains(e.target)) {
        setExpanded(false);
      }
    };
    document.addEventListener("pointerdown", onPointerDown, true);
    return () => document.removeEventListener("pointerdown", onPointerDown, true);
  }, [expanded, isReplyReady, isParkReady]);

  if (!isReplyReady && !isParkReady) {
    if (!predicting) return null;
    return (
      <div className={`pred-bar is-loading ${compact ? "compact" : ""}`}>
        <span className="pred-tag"><Icon name="orb" size={14} /></span>
        <span className="muted-sm">{tr("正在判断是否需要推进…", "Checking if a follow-up is needed…")}</span>
      </div>
    );
  }

  // Calm "Park / Hold" hint — default expanded with full reason, click outside to auto-collapse
  if (isParkReady) {
    const parkReason =
      prediction.park_reason || tr("当前阶段已收口，继续发消息易造成空转", "Current phase looks wrapped up; further prompts may spin idle");
    if (!expanded) {
      return (
        <div ref={barRef} className={`pred-bar is-park is-collapsed ${compact ? "compact" : ""}`}>
          <div className="pred-collapsed-row">
            <button
              type="button"
              className="pred-collapsed-trigger"
              onClick={() => setExpanded(true)}
              title={tr("展开查看休眠建议与操作", "Expand to view hibernate suggestion & actions")}
            >
              <span className="pred-park-tag"><Icon name="sleep" size={14} /> {tr("建议先休眠", " Suggest Hibernate")}</span>
              <span className="pred-collapsed-preview">{parkReason}</span>
            </button>
            <div className="pred-acts">
              {onParkSession && (
                <button
                  type="button"
                  className="btn btn-xs btn-ghost"
                  onClick={onParkSession}
                  title={tr("先休眠放一放，随时发消息或点唤醒即可回来", "Hibernate for now; resume anytime by sending a message or clicking Wake")}
                >
                  <Icon name="sleep" size={14} /> {tr("休眠", " Hibernate")}
                </button>
              )}
              <button
                type="button"
                className="btn btn-xs btn-ghost"
                onClick={() => setExpanded(true)}
                title={tr("展开详情", "Expand details")}
              >
                {tr("展开 ▴", "Expand ▴")}
              </button>
            </div>
          </div>
        </div>
      );
    }

    return (
      <div ref={barRef} className={`pred-bar is-park ${compact ? "compact" : ""}`}>
        <div className="pred-top">
          <div className="pred-meta">
            <span className="pred-park-tag"><Icon name="sleep" size={14} /> {tr("建议先休眠", " Suggest Hibernate")}</span>
          </div>
          <div className="pred-acts">
            {onParkSession && (
              <button
                type="button"
                className="btn btn-xs btn-accent"
                onClick={onParkSession}
                title={tr("先休眠放一放，随时发消息或点唤醒即可回来", "Hibernate for now; resume anytime by sending a message or clicking Wake")}
              >
                <Icon name="sleep" size={14} /> {tr("休眠", " Hibernate")}
              </button>
            )}
            <button type="button" className="btn btn-xs btn-ghost" onClick={onRefresh} title={tr("重新评估", "Re-evaluate")}>
              ↻
            </button>
            <button
              type="button"
              className="btn btn-xs btn-ghost"
              onClick={() => setExpanded(false)}
              title={tr("先收起（保留提示，随时可再展开）", "Collapse for now (stays available to reopen)")}
            >
              {tr("收起 ▾", "Collapse ▾")}
            </button>
            <button
              type="button"
              className="btn btn-xs btn-ghost pred-dismiss-btn"
              onClick={onDismiss}
              title={tr("不再提示本轮建议", "Dismiss this suggestion")}
            >
              {tr("忽略", "Dismiss")}
            </button>
          </div>
        </div>
        <div className="pred-park-reason">{parkReason}</div>
      </div>
    );
  }

  const activeIdx = suggestions.length > 0 ? idx % suggestions.length : 0;
  const cur = suggestions[activeIdx] || suggestions[0];
  const curIntent = getIntentKey(cur);
  const confPct = Math.round(Number(cur.confidence || 0.7) * 100);

  // Build disambiguated short labels for multi-suggestion intent pills (e.g. 推进 / 换招 / 问清 / 核查)
  const intentTotals = {};
  for (const s of suggestions) {
    const k = getIntentKey(s);
    if (k) intentTotals[k] = (intentTotals[k] || 0) + 1;
  }
  const intentSeen = {};
  const pillLabels = suggestions.map((s, i) => {
    const k = getIntentKey(s);
    if (!k) return tr(`方案 ${i + 1}`, `#${i + 1}`);
    const base = tr(INTENT_META[k].zh, INTENT_META[k].en);
    if (intentTotals[k] > 1) {
      intentSeen[k] = (intentSeen[k] || 0) + 1;
      return `${base}${intentSeen[k]}`;
    }
    return base;
  });

  // Collapsed 1-line pill (triggered automatically when tapping outside, or clicking "收起")
  if (!expanded) {
    return (
      <div ref={barRef} className={`pred-bar is-collapsed ${compact ? "compact" : ""}`}>
        <div className="pred-collapsed-row">
          <button
            type="button"
            className="pred-collapsed-trigger"
            onClick={() => setExpanded(true)}
            title={tr("展开查看完整猜测回复", "Expand to view full suggested reply")}
          >
            <span className="pred-tag"><Icon name="orb" size={14} /> {tr("猜你会说", " Suggested Reply")}</span>
            {curIntent && (
              <span className={`pred-intent-badge intent-${curIntent}`}>
                {tr(INTENT_META[curIntent].zh, INTENT_META[curIntent].en)}
              </span>
            )}
            {suggestions.length > 1 && <span className="pred-count-pill">{suggestions.length}</span>}
            {prediction.based_on_notes && <span className="pred-note-pill">{tr("含笔记", "With Notes")}</span>}
            <span className="pred-collapsed-preview">{cur.text}</span>
          </button>
          <div className="pred-acts">
            <button
              type="button"
              className="btn btn-xs btn-ghost"
              onClick={() => setExpanded(true)}
              title={tr("展开猜测回复", "Expand suggested reply")}
            >
              {tr("展开 ▴", "Expand ▴")}
            </button>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div ref={barRef} className={`pred-bar ${compact ? "compact" : ""}`}>
      <div className="pred-top">
        <div className="pred-meta">
          <span className="pred-tag"><Icon name="orb" size={14} /> {tr("猜你会说", " Suggested Reply")}</span>
          {suggestions.length === 1 && curIntent && (
            <span className={`pred-intent-badge intent-${curIntent}`}>
              {tr(INTENT_META[curIntent].zh, INTENT_META[curIntent].en)}
            </span>
          )}
          {suggestions.length > 1 && (
            <div className="pred-intent-tabs" role="tablist" aria-label={tr("切换预判角度", "Switch prediction angle")}>
              {suggestions.map((s, i) => {
                const k = getIntentKey(s);
                const isActive = i === activeIdx;
                return (
                  <button
                    key={`${k || "opt"}-${i}`}
                    type="button"
                    role="tab"
                    aria-selected={isActive}
                    className={`pred-intent-pill ${k ? `intent-${k}` : ""} ${isActive ? "is-active" : ""}`}
                    onClick={() => setIdx(i)}
                    title={s.reason || pillLabels[i]}
                  >
                    {pillLabels[i]}
                  </button>
                );
              })}
            </div>
          )}
          {prediction.based_on_notes && <span className="pred-note-pill">{tr("含笔记", "With Notes")}</span>}
          <span className="muted-sm">{confPct}%</span>
          {cur.reason && !compact && <span className="pred-reason">· {cur.reason}</span>}
        </div>
        <div className="pred-acts">
          <button type="button" className="btn btn-xs btn-ghost" onClick={onRefresh} title={tr("结合最新笔记重新预判", "Re-predict with latest notes")}>
            ↻
          </button>
          <button
            type="button"
            className="btn btn-xs btn-ghost"
            onClick={() => setExpanded(false)}
            title={tr("先收起不挡字（不会删除，随时可再展开）", "Collapse without dismissing (can reopen anytime)")}
          >
            {tr("收起 ▾", "Collapse ▾")}
          </button>
          <button
            type="button"
            className="btn btn-xs btn-ghost pred-dismiss-btn"
            onClick={onDismiss}
            title={tr("无视并删除本轮建议", "Dismiss and clear this suggestion")}
          >
            {tr("忽略", "Dismiss")}
          </button>
        </div>
      </div>

      <div className="pred-body">
        <div className="pred-text" onClick={() => onFill(cur.text)} title={tr("点一下填入输入框", "Click to fill into composer")}>
          {cur.text}
        </div>
        <div className="pred-cta">
          <button type="button" className="btn btn-xs btn-accent" onClick={() => onFill(cur.text)}>
            {tr("填入", "Fill")}
          </button>
          <button type="button" className="btn btn-xs btn-primary" onClick={() => onSendDirect(cur.text)}>
            <Icon name="bolt" size={14} /> {tr("直接发", " Send")}
          </button>
        </div>
      </div>
      {cur.reason && compact && <div className="pred-reason-sm">{cur.reason}</div>}
    </div>
  );
}
