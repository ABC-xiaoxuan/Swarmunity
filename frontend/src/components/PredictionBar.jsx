import React, { useEffect, useRef, useState } from "react";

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
        <span className="pred-tag">🔮</span>
        <span className="muted-sm">正在判断是否需要推进…</span>
      </div>
    );
  }

  // Calm "Park / Hold" hint — default expanded with full reason, click outside to auto-collapse
  if (isParkReady) {
    const parkReason = prediction.park_reason || "当前阶段已收口，继续发消息易造成空转";
    if (!expanded) {
      return (
        <div ref={barRef} className={`pred-bar is-park is-collapsed ${compact ? "compact" : ""}`}>
          <div className="pred-collapsed-row">
            <button
              type="button"
              className="pred-collapsed-trigger"
              onClick={() => setExpanded(true)}
              title="展开查看休眠建议与操作"
            >
              <span className="pred-park-tag">💤 建议先休眠</span>
              <span className="pred-collapsed-preview">{parkReason}</span>
            </button>
            <div className="pred-acts">
              {onParkSession && (
                <button type="button" className="btn btn-xs btn-ghost" onClick={onParkSession} title="先休眠放一放，随时发消息或点唤醒即可回来">
                  💤 休眠
                </button>
              )}
              <button
                type="button"
                className="btn btn-xs btn-ghost"
                onClick={() => setExpanded(true)}
                title="展开详情"
              >
                展开 ▴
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
            <span className="pred-park-tag">💤 建议先休眠</span>
          </div>
          <div className="pred-acts">
            {onParkSession && (
              <button type="button" className="btn btn-xs btn-accent" onClick={onParkSession} title="先休眠放一放，随时发消息或点唤醒即可回来">
                💤 休眠
              </button>
            )}
            <button type="button" className="btn btn-xs btn-ghost" onClick={onRefresh} title="重新评估">
              ↻
            </button>
            <button
              type="button"
              className="btn btn-xs btn-ghost"
              onClick={() => setExpanded(false)}
              title="先收起（保留提示，随时可再展开）"
            >
              收起 ▾
            </button>
            <button type="button" className="btn btn-xs btn-ghost pred-dismiss-btn" onClick={onDismiss} title="不再提示本轮建议">
              忽略
            </button>
          </div>
        </div>
        <div className="pred-park-reason">{parkReason}</div>
      </div>
    );
  }

  const cur = suggestions[idx % suggestions.length] || suggestions[0];
  const confPct = Math.round(Number(cur.confidence || 0.7) * 100);

  // Collapsed 1-line pill (triggered automatically when tapping outside, or clicking "收起")
  if (!expanded) {
    return (
      <div ref={barRef} className={`pred-bar is-collapsed ${compact ? "compact" : ""}`}>
        <div className="pred-collapsed-row">
          <button
            type="button"
            className="pred-collapsed-trigger"
            onClick={() => setExpanded(true)}
            title="展开查看完整猜测回复"
          >
            <span className="pred-tag">🔮 猜你会说</span>
            {suggestions.length > 1 && <span className="pred-count-pill">{suggestions.length}</span>}
            {prediction.based_on_notes && <span className="pred-note-pill">含笔记</span>}
            <span className="pred-collapsed-preview">{cur.text}</span>
          </button>
          <div className="pred-acts">
            <button
              type="button"
              className="btn btn-xs btn-ghost"
              onClick={() => setExpanded(true)}
              title="展开猜测回复"
            >
              展开 ▴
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
          <span className="pred-tag">🔮 猜你会说</span>
          {prediction.based_on_notes && <span className="pred-note-pill">含笔记</span>}
          <span className="muted-sm">{confPct}%</span>
          {cur.reason && !compact && <span className="pred-reason">· {cur.reason}</span>}
        </div>
        <div className="pred-acts">
          {suggestions.length > 1 && (
            <button
              type="button"
              className="btn btn-xs btn-ghost"
              onClick={() => setIdx((n) => (n + 1) % suggestions.length)}
              title="切换另一个预判角度"
            >
              换一条 ({(idx % suggestions.length) + 1}/{suggestions.length})
            </button>
          )}
          <button type="button" className="btn btn-xs btn-ghost" onClick={onRefresh} title="结合最新笔记重新预判">
            ↻
          </button>
          <button
            type="button"
            className="btn btn-xs btn-ghost"
            onClick={() => setExpanded(false)}
            title="先收起不挡字（不会删除，随时可再展开）"
          >
            收起 ▾
          </button>
          <button type="button" className="btn btn-xs btn-ghost pred-dismiss-btn" onClick={onDismiss} title="无视并删除本轮建议">
            忽略
          </button>
        </div>
      </div>

      <div className="pred-body">
        <div className="pred-text" onClick={() => onFill(cur.text)} title="点一下填入输入框">
          {cur.text}
        </div>
        <div className="pred-cta">
          <button type="button" className="btn btn-xs btn-accent" onClick={() => onFill(cur.text)}>
            填入
          </button>
          <button type="button" className="btn btn-xs btn-primary" onClick={() => onSendDirect(cur.text)}>
            ⚡ 直接发
          </button>
        </div>
      </div>
      {cur.reason && compact && <div className="pred-reason-sm">{cur.reason}</div>}
    </div>
  );
}
