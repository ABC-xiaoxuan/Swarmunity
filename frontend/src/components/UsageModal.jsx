import React, { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../api";
import { useBackdropClose } from "../hooks/useBackdropClose";

function fmtTokens(n) {
  const v = Number(n || 0);
  if (v >= 1_000_000_000) return `${(v / 1_000_000_000).toFixed(2)}B`;
  if (v >= 1_000_000) return v < 10_000_000 ? `${(v / 1_000_000).toFixed(2)}M` : `${(v / 1_000_000).toFixed(1)}M`;
  if (v >= 1_000) return `${(v / 1_000).toFixed(1)}K`;
  return String(Math.round(v));
}

function fmtUsd(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
  const n = Number(v);
  if (n >= 100) return `$${n.toFixed(2)}`;
  return `$${n.toFixed(2)}`;
}

function pctLevelClass(pct) {
  if (pct < 20) return "low";
  if (pct < 45) return "mid";
  return "ok";
}

function engineShortTag(eng) {
  if (eng === "codex") return "CDX";
  if (eng === "opencode") return "OPC";
  return "AGY";
}

function buildBarcodeBars(code) {
  const str = String(code || "SWARMUNITY").trim() || "SWARMUNITY";
  const bars = [];
  let x = 0;
  // Guard bars
  bars.push({ x, w: 2 });
  x += 4;
  bars.push({ x, w: 1 });
  x += 3;
  for (let i = 0; i < str.length; i += 1) {
    const c = str.charCodeAt(i);
    const bits = [
      ((c >> 0) & 1) ? 2.5 : 1.1,
      ((c >> 1) & 1) ? 2.0 : 1.0,
      ((c >> 2) & 1) ? 2.6 : 1.1,
      ((c >> 3) & 1) ? 1.8 : 1.0,
      ((c >> 4) & 1) ? 2.2 : 1.1,
      ((c >> 5) & 1) ? 1.6 : 1.0,
    ];
    for (let j = 0; j < bits.length; j += 2) {
      bars.push({ x, w: bits[j] });
      x += bits[j] + bits[j + 1];
    }
  }
  // End guard bars
  bars.push({ x, w: 1 });
  x += 3;
  bars.push({ x, w: 2 });
  x += 2;
  return { bars, totalWidth: Math.max(120, x) };
}

function SerratedEdge({ flip = false, fill = "#fbf8f1" }) {
  const teeth = 26;
  const w = 360;
  const h = 10;
  const step = w / teeth;
  const pts = [];
  if (!flip) {
    pts.push(`0,${h}`);
    for (let i = 0; i < teeth; i += 1) {
      const x1 = (i * step).toFixed(2);
      const xm = ((i + 0.5) * step).toFixed(2);
      const x2 = ((i + 1) * step).toFixed(2);
      pts.push(`${x1},${h}`, `${xm},0`, `${x2},${h}`);
    }
  } else {
    pts.push(`0,0`);
    for (let i = 0; i < teeth; i += 1) {
      const x1 = (i * step).toFixed(2);
      const xm = ((i + 0.5) * step).toFixed(2);
      const x2 = ((i + 1) * step).toFixed(2);
      pts.push(`${x1},0`, `${xm},${h}`, `${x2},0`);
    }
  }
  return (
    <svg
      className={`receipt-zig ${flip ? "bottom" : "top"}`}
      viewBox={`0 0 ${w} ${h}`}
      preserveAspectRatio="none"
      aria-hidden="true"
    >
      <polygon points={pts.join(" ")} fill={fill} />
    </svg>
  );
}

function ReceiptBarcode({ text, color = "#18181b" }) {
  const { bars, totalWidth } = useMemo(() => buildBarcodeBars(text), [text]);
  return (
    <div className="receipt-barcode-wrap">
      <svg
        className="receipt-barcode-svg"
        viewBox={`0 0 ${totalWidth} 38`}
        preserveAspectRatio="none"
        aria-label={text}
      >
        {bars.map((b, idx) => (
          <rect key={idx} x={b.x} y={0} width={b.w} height={38} fill={color} />
        ))}
      </svg>
      <div className="receipt-barcode-caption">* {text} *</div>
    </div>
  );
}

function exportReceiptPng(receipt, quota, theme) {
  if (!receipt) return false;
  const isDark = theme === "dark";
  const isSession = receipt.range === "session";
  const models = Array.isArray(receipt.models) ? receipt.models.slice(0, 8) : [];
  const hasQuota = Boolean(
    quota &&
      (quota.gemini_5h_pct != null ||
        quota.gemini_weekly_pct != null ||
        quota.claude_5h_pct != null ||
        quota.claude_weekly_pct != null)
  );

  // Measure dynamic height cleanly
  const padX = 28;
  const cardW = 420;
  const outerPad = 24;
  const zigH = 10;

  let innerH = 112; // Header + meta
  if (isSession) {
    innerH += 136; // 4 breakdown rows + header
    if (models.length > 0) innerH += 22 + Math.min(models.length, 4) * 34;
  } else {
    innerH += 34 + Math.max(1, models.length) * 46;
  }
  innerH += 56; // Cache saved highlight box
  if (hasQuota && !isSession) innerH += 94;
  innerH += 94; // Totals section
  innerH += 126; // Fun comparison + barcode + footer

  const canvasW = cardW + outerPad * 2;
  const canvasH = innerH + zigH * 2 + outerPad * 2;
  const dpr = 2;

  const canvas = document.createElement("canvas");
  canvas.width = canvasW * dpr;
  canvas.height = canvasH * dpr;
  const ctx = canvas.getContext("2d");
  if (!ctx) return false;
  ctx.scale(dpr, dpr);

  const monoFont = '"JetBrains Mono", "Cascadia Code", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
  const uiFont = 'system-ui, -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif';

  // Background frame
  ctx.fillStyle = isDark ? "#0b1120" : "#181d2c";
  ctx.fillRect(0, 0, canvasW, canvasH);

  const cx = outerPad;
  const cy = outerPad;
  const bg = isDark ? "#131c31" : "#fbf8f1";
  const fg = isDark ? "#f1f5f9" : "#18181b";
  const muted = isDark ? "#94a3b8" : "#6b7280";
  const rule = isDark ? "rgba(148, 163, 184, 0.25)" : "#d6d0c4";
  const accent = isDark ? "#60a5fa" : "#18181b";
  const greenBg = isDark ? "rgba(16, 185, 129, 0.14)" : "#e8f8ef";
  const greenBorder = isDark ? "#10b981" : "#34d399";
  const greenText = isDark ? "#34d399" : "#047857";

  // Draw paper body + serrated top & bottom edges
  const teeth = 24;
  const step = cardW / teeth;
  ctx.save();
  ctx.shadowColor = "rgba(0,0,0,0.35)";
  ctx.shadowBlur = 22;
  ctx.shadowOffsetY = 8;
  ctx.fillStyle = bg;
  ctx.beginPath();
  ctx.moveTo(cx, cy + zigH);
  for (let i = 0; i < teeth; i += 1) {
    ctx.lineTo(cx + (i + 0.5) * step, cy);
    ctx.lineTo(cx + (i + 1) * step, cy + zigH);
  }
  ctx.lineTo(cx + cardW, cy + zigH + innerH);
  for (let i = teeth - 1; i >= 0; i -= 1) {
    ctx.lineTo(cx + (i + 0.5) * step, cy + zigH * 2 + innerH);
    ctx.lineTo(cx + i * step, cy + zigH + innerH);
  }
  ctx.closePath();
  ctx.fill();
  ctx.restore();

  const left = cx + padX;
  const right = cx + cardW - padX;
  const innerW = right - left;
  let y = cy + zigH + 30;

  const drawDashed = (yy) => {
    ctx.save();
    ctx.strokeStyle = rule;
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 3]);
    ctx.beginPath();
    ctx.moveTo(left, yy);
    ctx.lineTo(right, yy);
    ctx.stroke();
    ctx.restore();
  };

  const drawDoubleRule = (yy) => {
    ctx.save();
    ctx.strokeStyle = fg;
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    ctx.moveTo(left, yy);
    ctx.lineTo(right, yy);
    ctx.moveTo(left, yy + 3.5);
    ctx.lineTo(right, yy + 3.5);
    ctx.stroke();
    ctx.restore();
  };

  // Header
  ctx.fillStyle = fg;
  ctx.font = `700 20px ${monoFont}`;
  ctx.textAlign = "center";
  ctx.fillText("S W A R M U N I T Y", cx + cardW / 2, y);
  y += 18;
  ctx.fillStyle = muted;
  ctx.font = `500 10.5px ${monoFont}`;
  ctx.fillText(isSession ? "SESSION RECEIPT · 单会话模式" : "LOCAL AI AGENT TOKEN RECEIPT", cx + cardW / 2, y);
  y += 22;

  // Meta rows
  ctx.textAlign = "left";
  ctx.font = `500 11px ${monoFont}`;
  ctx.fillStyle = muted;
  if (isSession) {
    const title = String(receipt.session_title || receipt.session_id || "当前会话").slice(0, 26);
    ctx.fillStyle = fg;
    ctx.fillText(`会话: ${title}`, left, y);
    ctx.textAlign = "right";
    ctx.fillStyle = muted;
    const dur = receipt.duration_minutes ? `${receipt.duration_minutes}m` : "";
    ctx.fillText(`${receipt.session_engine || receipt.engine}${dur ? ` · ${dur}` : ""}`, right, y);
    y += 16;
  } else {
    ctx.fillText(`NODE: ${receipt.node || "local"}`, left, y);
    ctx.textAlign = "right";
    ctx.fillText(`${receipt.date_label || ""} · ${receipt.range_label || ""}`, right, y);
    y += 16;
    ctx.textAlign = "left";
    ctx.fillText(`RECEIPT ${receipt.receipt_no || ""}`, left, y);
    ctx.textAlign = "right";
    ctx.fillText(`SESSIONS: ${receipt.sessions_count || 0}`, right, y);
    y += 16;
  }

  drawDashed(y);
  y += 20;

  // Breakdown / Model list
  if (isSession) {
    ctx.textAlign = "left";
    ctx.fillStyle = muted;
    ctx.font = `600 10.5px ${monoFont}`;
    ctx.fillText("TOKEN BREAKDOWN", left, y);
    ctx.textAlign = "right";
    ctx.fillText("COUNT", right, y);
    y += 22;

    const rows = [
      ["Uncached Input", fmtTokens(receipt.input_tokens), fg],
      [`Cache Read (Hit ${Number(receipt.cache_hit_rate || 0).toFixed(1)}%)`, fmtTokens(receipt.cache_read_tokens), greenText],
      ["Output + Thinking", fmtTokens(receipt.output_tokens), fg],
      ["Tool Calls / Turns", `${receipt.tool_calls_count || 0} / ${receipt.turns_count || 0}`, fg],
    ];
    for (const [label, val, col] of rows) {
      ctx.textAlign = "left";
      ctx.fillStyle = muted;
      ctx.font = `500 12px ${monoFont}`;
      ctx.fillText(label, left, y);
      ctx.textAlign = "right";
      ctx.fillStyle = col;
      ctx.font = `700 12.5px ${monoFont}`;
      ctx.fillText(val, right, y);
      y += 24;
    }

    if (models.length > 0) {
      drawDashed(y - 4);
      y += 14;
      for (const m of models.slice(0, 4)) {
        ctx.textAlign = "left";
        ctx.fillStyle = fg;
        ctx.font = `600 11px ${monoFont}`;
        ctx.fillText(`[${engineShortTag(m.engine)}] ${String(m.label || m.model).slice(0, 24)}`, left, y);
        ctx.textAlign = "right";
        ctx.fillText(fmtUsd(m.estimated_api_value_usd), right, y);
        y += 15;
        ctx.textAlign = "left";
        ctx.fillStyle = muted;
        ctx.font = `500 10px ${monoFont}`;
        ctx.fillText(
          `IN ${fmtTokens(m.input_tokens)} · CACHE ${fmtTokens(m.cache_read_tokens)} · OUT ${fmtTokens(m.output_tokens)}`,
          left,
          y
        );
        ctx.textAlign = "right";
        ctx.fillText(`${m.turns_count || 0} 轮次`, right, y);
        y += 18;
      }
    }
  } else {
    ctx.textAlign = "left";
    ctx.fillStyle = muted;
    ctx.font = `600 10.5px ${monoFont}`;
    ctx.fillText("ENGINE / MODEL", left, y);
    ctx.textAlign = "right";
    ctx.fillText("LIST EST.", right, y);
    y += 20;

    if (models.length === 0) {
      ctx.textAlign = "center";
      ctx.fillStyle = muted;
      ctx.font = `500 12px ${uiFont}`;
      ctx.fillText("当前筛选范围暂无本地 Token 记录", cx + cardW / 2, y + 10);
      y += 40;
    } else {
      for (const m of models) {
        const tag = engineShortTag(m.engine);
        // Chip
        ctx.save();
        ctx.fillStyle = isDark ? "rgba(148,163,184,0.16)" : "#ede8dc";
        ctx.strokeStyle = isDark ? "rgba(148,163,184,0.35)" : "#c9c1b2";
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.roundRect(left, y - 11, 30, 15, 3);
        ctx.fill();
        ctx.stroke();
        ctx.fillStyle = fg;
        ctx.font = `700 9.5px ${monoFont}`;
        ctx.textAlign = "center";
        ctx.fillText(tag, left + 15, y);
        ctx.restore();

        ctx.textAlign = "left";
        ctx.fillStyle = fg;
        ctx.font = `700 12.5px ${monoFont}`;
        ctx.fillText(String(m.label || m.model).slice(0, 23), left + 36, y);

        ctx.textAlign = "right";
        ctx.fillText(fmtUsd(m.estimated_api_value_usd), right, y);
        y += 16;

        ctx.textAlign = "left";
        ctx.fillStyle = muted;
        ctx.font = `500 10.5px ${monoFont}`;
        ctx.fillText(
          `IN ${fmtTokens(m.input_tokens)} · CACHE ${fmtTokens(m.cache_read_tokens)} · OUT ${fmtTokens(m.output_tokens)}`,
          left,
          y
        );
        ctx.textAlign = "right";
        ctx.fillText(`${m.turns_count || 0} 轮次`, right, y);
        y += 28;
      }
    }
  }

  // Green Cache Savings Callout Box
  y += 4;
  ctx.save();
  ctx.fillStyle = greenBg;
  ctx.strokeStyle = greenBorder;
  ctx.lineWidth = 1.2;
  ctx.setLineDash([4, 3]);
  ctx.beginPath();
  ctx.roundRect(left, y, innerW, 34, 7);
  ctx.fill();
  ctx.stroke();
  ctx.restore();

  ctx.textAlign = "left";
  ctx.fillStyle = greenText;
  ctx.font = `700 11.5px ${uiFont}`;
  ctx.fillText(
    isSession
      ? `⚡ 本会话缓存省费 (命中 ${Number(receipt.cache_hit_rate || 0).toFixed(1)}%)`
      : `⚡ Prompt 缓存命中 ${Number(receipt.cache_hit_rate || 0).toFixed(1)}%`,
    left + 12,
    y + 21
  );
  ctx.textAlign = "right";
  ctx.font = `700 12.5px ${monoFont}`;
  ctx.fillText(
    isSession ? `-${fmtUsd(receipt.cache_saved_usd)}` : `已省 ${fmtUsd(receipt.cache_saved_usd)}`,
    right - 12,
    y + 21
  );
  y += 48;

  // Live Quota Snapshot (when available in non-session mode)
  if (hasQuota && !isSession) {
    drawDashed(y);
    y += 18;
    ctx.textAlign = "left";
    ctx.fillStyle = muted;
    ctx.font = `600 10px ${monoFont}`;
    ctx.fillText("LIVE QUOTA SNAPSHOT", left, y);
    ctx.textAlign = "right";
    ctx.fillText("REMAINING", right, y);
    y += 18;

    const qRows = [
      ["agy · Gemini (5h / 周)", quota.gemini_5h_pct, quota.gemini_weekly_pct],
      ["agy · Claude/GPT (5h / 周)", quota.claude_5h_pct, quota.claude_weekly_pct],
    ];
    for (const [qlbl, p5, pw] of qRows) {
      if (p5 == null && pw == null) continue;
      ctx.textAlign = "left";
      ctx.fillStyle = fg;
      ctx.font = `500 11px ${monoFont}`;
      ctx.fillText(qlbl, left, y);
      ctx.textAlign = "right";
      ctx.font = `700 11px ${monoFont}`;
      ctx.fillText(`${p5 ?? "—"}% / ${pw ?? "—"}%`, right, y);
      y += 8;
      const pctBar = Math.max(0, Math.min(100, Number(p5 ?? pw ?? 0)));
      ctx.fillStyle = isDark ? "rgba(148,163,184,0.2)" : "#e5dfd3";
      ctx.beginPath();
      ctx.roundRect(left, y, innerW, 5, 3);
      ctx.fill();
      ctx.fillStyle = pctBar < 20 ? "#ef4444" : pctBar < 45 ? "#f59e0b" : "#10b981";
      ctx.beginPath();
      ctx.roundRect(left, y, Math.max(4, (innerW * pctBar) / 100), 5, 3);
      ctx.fill();
      y += 18;
    }
    y += 4;
  }

  // Totals
  drawDoubleRule(y);
  y += 24;
  ctx.textAlign = "left";
  ctx.fillStyle = fg;
  ctx.font = `700 14px ${monoFont}`;
  ctx.fillText(isSession ? "SESSION TOTAL" : "TOTAL TOKENS", left, y);
  ctx.textAlign = "right";
  ctx.font = `700 16px ${monoFont}`;
  ctx.fillText(fmtTokens(receipt.total_tokens), right, y);
  y += 22;

  ctx.textAlign = "left";
  ctx.fillStyle = accent;
  ctx.font = `700 13px ${monoFont}`;
  ctx.fillText(isSession ? "LIST API EQUIV." : "EQUIV. API VALUE", left, y);
  ctx.textAlign = "right";
  ctx.font = `700 15px ${monoFont}`;
  ctx.fillText(fmtUsd(receipt.estimated_api_value_usd), right, y);
  y += 18;

  ctx.textAlign = "left";
  ctx.fillStyle = muted;
  ctx.font = `500 10.5px ${uiFont}`;
  ctx.fillText(
    `工具调用 ${receipt.tool_calls_count || 0} 次 · 共 ${receipt.turns_count || 0} 轮`,
    left,
    y
  );
  ctx.textAlign = "right";
  ctx.fillText("列表价估算 · 非实付", right, y);
  y += 16;

  drawDashed(y);
  y += 20;

  // Fun comparison + Footer + Barcode
  ctx.textAlign = "center";
  ctx.fillStyle = muted;
  ctx.font = `500 11px ${uiFont}`;
  ctx.fillText(`☕ ${receipt.fun_comparison || ""}`, cx + cardW / 2, y);
  y += 16;
  ctx.font = `600 10px ${monoFont}`;
  ctx.fillText(
    isSession ? "NO REFUNDS · BURNED WITH PRECISION" : "THANK YOU FOR BUILDING WITH SWARMUNITY!",
    cx + cardW / 2,
    y
  );
  y += 14;

  const { bars, totalWidth } = buildBarcodeBars(receipt.barcode_text || receipt.receipt_no);
  const bcW = innerW * 0.72;
  const bcX = cx + (cardW - bcW) / 2;
  const scaleX = bcW / totalWidth;
  ctx.fillStyle = isDark ? "#e2e8f0" : "#18181b";
  for (const b of bars) {
    ctx.fillRect(bcX + b.x * scaleX, y, Math.max(1, b.w * scaleX), 36);
  }
  y += 50;
  ctx.fillStyle = muted;
  ctx.font = `500 10px ${monoFont}`;
  ctx.fillText(`* ${receipt.barcode_text || receipt.receipt_no || "SWARMUNITY"} *`, cx + cardW / 2, y);

  const link = document.createElement("a");
  const safeRange = receipt.range || "today";
  const safeDate = receipt.date_label || "receipt";
  link.download = `swarmunity-receipt-${safeDate}-${safeRange}.png`;
  link.href = canvas.toDataURL("image/png");
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  return true;
}

export function formatUsagePillText(usage, compact = false) {
  const s = usage?.summary;
  if (!s) return compact ? "用量" : "📊 用量";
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
  if (parts.length === 0) return compact ? "用量" : "📊 用量";
  return compact ? parts.join("·") : `📊 ${parts.join(" · ")}`;
}

export function formatUsagePillTitle(usage) {
  const s = usage?.summary;
  if (!s) return "点击查看 agy & Codex 用量与额度";
  const lines = [];
  if (
    (s.gemini_weekly_pct !== null && s.gemini_weekly_pct !== undefined) ||
    (s.gemini_5h_pct !== null && s.gemini_5h_pct !== undefined)
  ) {
    lines.push(`Gemini: 周 ${s.gemini_weekly_pct ?? "—"}% / 5h ${s.gemini_5h_pct ?? "—"}%`);
  }
  if (
    (s.claude_weekly_pct !== null && s.claude_weekly_pct !== undefined) ||
    (s.claude_5h_pct !== null && s.claude_5h_pct !== undefined)
  ) {
    lines.push(`Claude/GPT: 周 ${s.claude_weekly_pct ?? "—"}% / 5h ${s.claude_5h_pct ?? "—"}%`);
  }
  if (s.codex_balance !== null && s.codex_balance !== undefined) {
    lines.push(`Codex 余额: $${Number(s.codex_balance).toFixed(2)}（今日 $${Number(s.codex_today_cost || 0).toFixed(2)}）`);
  }
  if (usage?.fetched_local) lines.push(`缓存于 ${usage.fetched_local}（10 分钟缓存）`);
  return lines.join("\n") + "\n点击展开详情";
}

export function UsageModal({ open, usage, loading, snapshot, selectedWorkId = "", onClose, onRefresh, toast }) {
  const backdropHandlers = useBackdropClose(onClose);
  const [activeTab, setActiveTab] = useState("dashboard");
  const [receiptRange, setReceiptRange] = useState("today");
  const [receiptEngine, setReceiptEngine] = useState("all");
  const [receiptTheme, setReceiptTheme] = useState("paper");
  const [receiptSessionId, setReceiptSessionId] = useState("");
  const [receiptData, setReceiptData] = useState(null);
  const [receiptLoading, setReceiptLoading] = useState(false);
  const [receiptError, setReceiptError] = useState("");

  const managedSessions = useMemo(() => {
    const items = snapshot?.items || [];
    return items
      .filter((it) => it && (it.source_type === "agy" || it.source_type === "codex" || it.source_type === "opencode"))
      .map((it) => ({
        work_id: it.work_id,
        title: it.title || it.work_id.slice(0, 8),
        engine: it.source_type,
      }));
  }, [snapshot]);

  const activeContexts = useMemo(() => {
    const items = snapshot?.items || [];
    return items
      .filter((it) => {
        if (it.source_type !== "agy" && it.source_type !== "codex" && it.source_type !== "opencode") return false;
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

  // Auto-select sensible session when switching into single-session mode
  useEffect(() => {
    if (receiptRange !== "session") return;
    if (receiptSessionId && managedSessions.some((s) => s.work_id === receiptSessionId)) return;
    if (selectedWorkId && managedSessions.some((s) => s.work_id === selectedWorkId)) {
      setReceiptSessionId(selectedWorkId);
    } else if (managedSessions.length > 0) {
      setReceiptSessionId(managedSessions[0].work_id);
    }
  }, [receiptRange, receiptSessionId, selectedWorkId, managedSessions]);

  const fetchReceipt = useCallback(
    async (force = false) => {
      if (receiptRange === "session" && !receiptSessionId) {
        setReceiptData(null);
        return;
      }
      setReceiptLoading(true);
      setReceiptError("");
      try {
        const qs = new URLSearchParams();
        qs.set("range", receiptRange);
        qs.set("engine", receiptRange === "session" ? "all" : receiptEngine);
        if (receiptRange === "session" && receiptSessionId) {
          qs.set("session_id", receiptSessionId);
          const found = managedSessions.find((s) => s.work_id === receiptSessionId);
          if (found?.title) qs.set("session_title", found.title);
        }
        if (force) qs.set("force", "1");
        const data = await api(`/api/usage/receipt?${qs.toString()}`);
        setReceiptData(data);
      } catch (err) {
        setReceiptError(err?.message || "读取本地 Token 小票失败");
      } finally {
        setReceiptLoading(false);
      }
    },
    [receiptRange, receiptEngine, receiptSessionId, managedSessions]
  );

  useEffect(() => {
    if (!open || activeTab !== "receipt") return;
    fetchReceipt(false);
  }, [open, activeTab, fetchReceipt]);

  const mergedQuota = useMemo(() => {
    if (receiptData?.quota_snapshot) return receiptData.quota_snapshot;
    const s = usage?.summary;
    if (!s) return null;
    if (
      s.gemini_5h_pct == null &&
      s.gemini_weekly_pct == null &&
      s.claude_5h_pct == null &&
      s.claude_weekly_pct == null
    ) {
      return null;
    }
    return {
      gemini_5h_pct: s.gemini_5h_pct,
      gemini_weekly_pct: s.gemini_weekly_pct,
      claude_5h_pct: s.claude_5h_pct,
      claude_weekly_pct: s.claude_weekly_pct,
    };
  }, [receiptData, usage]);

  const handleCopyAscii = useCallback(async () => {
    const txt = receiptData?.ascii_receipt || "";
    if (!txt) {
      toast?.("暂无可复制的小票内容", "warn");
      return;
    }
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(txt);
      } else {
        const ta = document.createElement("textarea");
        ta.value = txt;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        document.body.removeChild(ta);
      }
      toast?.("✓ 已复制 ASCII 小票");
    } catch (_) {
      toast?.("复制失败，请检查剪贴板权限", "warn");
    }
  }, [receiptData, toast]);

  const handleExportPng = useCallback(() => {
    if (!receiptData) {
      toast?.("暂无可导出的小票内容", "warn");
      return;
    }
    try {
      const ok = exportReceiptPng(receiptData, mergedQuota, receiptTheme);
      if (ok) toast?.("✓ 已导出高清 PNG 小票");
    } catch (err) {
      toast?.(`导出 PNG 失败: ${err?.message || "未知错误"}`, "warn");
    }
  }, [receiptData, mergedQuota, receiptTheme, toast]);

  if (!open) return null;

  const agy = usage?.agy;
  const codex = usage?.codex;
  const daily = codex?.daily || [];
  const maxDailyCost = Math.max(0.01, ...daily.map((d) => Number(d.actual_cost || 0)));
  const isReceipt = activeTab === "receipt";
  const isDarkTicket = receiptTheme === "dark";
  const ticketFill = isDarkTicket ? "#131c31" : "#fbf8f1";

  return (
    <div className="modal-backdrop" {...backdropHandlers}>
      <div className={`modal modal-lg usage-modal ${isReceipt ? "is-receipt" : ""}`}>
        <div className="modal-head usage-modal-head">
          <div className="usage-head-title">
            <h3>📊 额度与用量监控</h3>
            <div className="muted-sm" style={{ marginTop: 2 }}>
              {isReceipt
                ? "本地全引擎日志聚合 · 零额外 Token 消耗"
                : usage?.fetched_local
                ? `最近更新：${usage.fetched_local}（后台 10 分钟缓存，零 Token 消耗）`
                : "按需查询，不频繁轮询"}
            </div>
          </div>

          <div className="usage-tab-switch" role="tablist" aria-label="用量视图切换">
            <button
              type="button"
              role="tab"
              aria-selected={!isReceipt}
              className={`usage-tab-btn ${!isReceipt ? "active" : ""}`}
              onClick={() => setActiveTab("dashboard")}
            >
              📊 实时看板
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={isReceipt}
              className={`usage-tab-btn ${isReceipt ? "active" : ""}`}
              onClick={() => setActiveTab("receipt")}
            >
              🧾 Token 小票
            </button>
          </div>

          <div className="usage-head-acts">
            {isReceipt ? (
              <>
                <button
                  type="button"
                  className="btn btn-sm btn-ghost"
                  disabled={!receiptData || receiptLoading}
                  onClick={handleCopyAscii}
                  title="复制纯文本热敏小票"
                >
                  📋 复制 ASCII
                </button>
                <button
                  type="button"
                  className="btn btn-sm receipt-export-btn"
                  disabled={!receiptData || receiptLoading}
                  onClick={handleExportPng}
                  title="导出 2x 高清 PNG 小票"
                >
                  🖼 导出 PNG
                </button>
                <button
                  type="button"
                  className="btn btn-sm btn-ghost"
                  disabled={receiptLoading}
                  onClick={() => fetchReceipt(true)}
                  title="绕过 60 秒缓存重新扫描本地日志"
                >
                  {receiptLoading ? "…" : "🔄"}
                </button>
              </>
            ) : (
              <button type="button" className="btn btn-sm btn-ghost" disabled={loading} onClick={onRefresh}>
                {loading ? "刷新中…" : "🔄 刷新"}
              </button>
            )}
            <button type="button" className="btn btn-sm btn-icon" onClick={onClose}>
              ✕
            </button>
          </div>
        </div>

        <div className="modal-body usage-body">
          {isReceipt ? (
            <div className="receipt-view">
              {/* Filter Bar */}
              <div className="receipt-toolbar">
                <div className="receipt-filter-group">
                  <span className="receipt-filter-lbl">周期</span>
                  <div className="receipt-pill-group">
                    {[
                      ["today", "今日"],
                      ["7d", "近 7 天"],
                      ["30d", "近 30 天"],
                      ["session", "单会话"],
                    ].map(([k, lbl]) => (
                      <button
                        key={k}
                        type="button"
                        className={`receipt-pill ${receiptRange === k ? "active" : ""}`}
                        onClick={() => setReceiptRange(k)}
                      >
                        {lbl}
                      </button>
                    ))}
                  </div>
                </div>

                {receiptRange === "session" ? (
                  <div className="receipt-filter-group receipt-session-picker">
                    <span className="receipt-filter-lbl">会话</span>
                    <select
                      className="receipt-session-select"
                      value={receiptSessionId}
                      onChange={(e) => setReceiptSessionId(e.target.value)}
                    >
                      {managedSessions.length === 0 ? (
                        <option value="">暂无可选托管会话</option>
                      ) : (
                        managedSessions.map((s) => (
                          <option key={s.work_id} value={s.work_id}>
                            [{engineShortTag(s.engine)}] {s.title}
                          </option>
                        ))
                      )}
                    </select>
                  </div>
                ) : (
                  <div className="receipt-filter-group">
                    <span className="receipt-filter-lbl">引擎</span>
                    <div className="receipt-pill-group">
                      {[
                        [
                          "all",
                          receiptData?.active_engines_count
                            ? `全部 (${receiptData.active_engines_count})`
                            : "全部",
                        ],
                        ["agy", "🐝 agy"],
                        ["codex", "⚡ Codex"],
                        ["opencode", "🧩 OpenCode"],
                      ].map(([k, lbl]) => (
                        <button
                          key={k}
                          type="button"
                          className={`receipt-pill ${receiptEngine === k ? "active" : ""}`}
                          onClick={() => setReceiptEngine(k)}
                        >
                          {lbl}
                        </button>
                      ))}
                    </div>
                  </div>
                )}

                <div className="receipt-filter-group">
                  <span className="receipt-filter-lbl">票面</span>
                  <div className="receipt-pill-group">
                    <button
                      type="button"
                      className={`receipt-pill ${receiptTheme === "paper" ? "active" : ""}`}
                      onClick={() => setReceiptTheme("paper")}
                    >
                      📄 经典热敏纸
                    </button>
                    <button
                      type="button"
                      className={`receipt-pill ${receiptTheme === "dark" ? "active" : ""}`}
                      onClick={() => setReceiptTheme("dark")}
                    >
                      🌙 暗夜票
                    </button>
                  </div>
                </div>
              </div>

              {/* Receipt Body */}
              {receiptError ? (
                <div className="usage-err-box">{receiptError}</div>
              ) : receiptLoading && !receiptData ? (
                <div className="empty-state">正在本地聚合三引擎日志（零 Token 消耗）…</div>
              ) : !receiptData ? (
                <div className="empty-state">请选择会话或时间周期以生成小票</div>
              ) : (
                <div className="receipt-stage">
                  <div className={`receipt-ticket ${isDarkTicket ? "theme-dark" : "theme-paper"}`}>
                    <SerratedEdge flip={false} fill={ticketFill} />
                    <div className="receipt-ticket-inner">
                      <div className="receipt-brand-head">
                        <div className="receipt-brand-title">SWARMUNITY</div>
                        <div className="receipt-brand-sub">
                          {receiptData.range === "session"
                            ? "SESSION RECEIPT · 单会话模式"
                            : "LOCAL AI AGENT TOKEN RECEIPT"}
                        </div>
                      </div>

                      <div className="receipt-meta">
                        {receiptData.range === "session" ? (
                          <div className="receipt-meta-row">
                            <span className="receipt-meta-ellipsis">
                              会话: {receiptData.session_title || receiptData.session_id || "当前会话"}
                            </span>
                            <span>
                              {receiptData.session_engine || receiptData.engine}
                              {receiptData.duration_minutes ? ` · ${receiptData.duration_minutes}m` : ""}
                            </span>
                          </div>
                        ) : (
                          <>
                            <div className="receipt-meta-row">
                              <span>NODE: {receiptData.node}</span>
                              <span>
                                {receiptData.date_label} · {receiptData.range_label}
                              </span>
                            </div>
                            <div className="receipt-meta-row">
                              <span>RECEIPT {receiptData.receipt_no}</span>
                              <span>SESSIONS: {receiptData.sessions_count}</span>
                            </div>
                          </>
                        )}
                      </div>

                      <div className="receipt-divider dashed" />

                      {receiptData.range === "session" ? (
                        <div className="receipt-breakdown">
                          <div className="receipt-col-head">
                            <span>TOKEN BREAKDOWN</span>
                            <span>COUNT</span>
                          </div>
                          <div className="receipt-kv-row">
                            <span>Uncached Input</span>
                            <strong>{fmtTokens(receiptData.input_tokens)}</strong>
                          </div>
                          <div className="receipt-kv-row highlight-green">
                            <span>Cache Read (Hit {Number(receiptData.cache_hit_rate || 0).toFixed(1)}%)</span>
                            <strong>{fmtTokens(receiptData.cache_read_tokens)}</strong>
                          </div>
                          <div className="receipt-kv-row">
                            <span>Output + Thinking</span>
                            <strong>{fmtTokens(receiptData.output_tokens)}</strong>
                          </div>
                          <div className="receipt-kv-row">
                            <span>Tool Calls / Files Read</span>
                            <strong>
                              {receiptData.tool_calls_count || 0} / {receiptData.files_read_count || 0}
                            </strong>
                          </div>
                        </div>
                      ) : (
                        <div className="receipt-items">
                          <div className="receipt-col-head">
                            <span>ENGINE / MODEL</span>
                            <span>LIST EST.</span>
                          </div>
                          {(receiptData.models || []).length === 0 ? (
                            <div className="receipt-empty">当前筛选范围暂无本地 Token 记录</div>
                          ) : (
                            (receiptData.models || []).slice(0, 8).map((m) => (
                              <div key={`${m.engine}:${m.model}`} className="receipt-item">
                                <div className="receipt-item-top">
                                  <span className="receipt-item-name">
                                    <span className={`receipt-eng-chip eng-${m.engine}`}>
                                      {engineShortTag(m.engine)}
                                    </span>
                                    <span className="receipt-model-txt" title={m.model}>
                                      {m.label || m.model}
                                    </span>
                                  </span>
                                  <strong className="receipt-item-price">{fmtUsd(m.estimated_api_value_usd)}</strong>
                                </div>
                                <div className="receipt-item-sub">
                                  <span>
                                    IN {fmtTokens(m.input_tokens)} · CACHE {fmtTokens(m.cache_read_tokens)} · OUT{" "}
                                    {fmtTokens(m.output_tokens)}
                                  </span>
                                  <span>{m.turns_count || 0} 轮次</span>
                                </div>
                              </div>
                            ))
                          )}
                        </div>
                      )}

                      <div className="receipt-cache-box">
                        <span>
                          ⚡{" "}
                          {receiptData.range === "session"
                            ? `本会话缓存省费 (命中 ${Number(receiptData.cache_hit_rate || 0).toFixed(1)}%)`
                            : `Prompt 缓存命中 ${Number(receiptData.cache_hit_rate || 0).toFixed(1)}%`}
                        </span>
                        <strong>
                          {receiptData.range === "session"
                            ? `-${fmtUsd(receiptData.cache_saved_usd)}`
                            : `已省 ${fmtUsd(receiptData.cache_saved_usd)}`}
                        </strong>
                      </div>

                      {mergedQuota && receiptData.range !== "session" && (
                        <>
                          <div className="receipt-divider dashed" />
                          <div className="receipt-quota">
                            <div className="receipt-col-head">
                              <span>LIVE QUOTA SNAPSHOT</span>
                              <span>REMAINING</span>
                            </div>
                            {(mergedQuota.gemini_5h_pct != null || mergedQuota.gemini_weekly_pct != null) && (
                              <div className="receipt-quota-item">
                                <div className="receipt-quota-row">
                                  <span>agy · Gemini (5h / 周)</span>
                                  <strong>
                                    {mergedQuota.gemini_5h_pct ?? "—"}% / {mergedQuota.gemini_weekly_pct ?? "—"}%
                                  </strong>
                                </div>
                                <div className="receipt-quota-track">
                                  <div
                                    className={`receipt-quota-fill ${pctLevelClass(
                                      Number(mergedQuota.gemini_5h_pct ?? mergedQuota.gemini_weekly_pct ?? 0)
                                    )}`}
                                    style={{
                                      width: `${Math.max(
                                        2,
                                        Math.min(100, Number(mergedQuota.gemini_5h_pct ?? mergedQuota.gemini_weekly_pct ?? 0))
                                      )}%`,
                                    }}
                                  />
                                </div>
                              </div>
                            )}
                            {(mergedQuota.claude_5h_pct != null || mergedQuota.claude_weekly_pct != null) && (
                              <div className="receipt-quota-item">
                                <div className="receipt-quota-row">
                                  <span>agy · Claude/GPT (5h / 周)</span>
                                  <strong>
                                    {mergedQuota.claude_5h_pct ?? "—"}% / {mergedQuota.claude_weekly_pct ?? "—"}%
                                  </strong>
                                </div>
                                <div className="receipt-quota-track">
                                  <div
                                    className={`receipt-quota-fill ${pctLevelClass(
                                      Number(mergedQuota.claude_5h_pct ?? mergedQuota.claude_weekly_pct ?? 0)
                                    )}`}
                                    style={{
                                      width: `${Math.max(
                                        2,
                                        Math.min(100, Number(mergedQuota.claude_5h_pct ?? mergedQuota.claude_weekly_pct ?? 0))
                                      )}%`,
                                    }}
                                  />
                                </div>
                              </div>
                            )}
                          </div>
                        </>
                      )}

                      <div className="receipt-divider double" />

                      <div className="receipt-totals">
                        <div className="receipt-total-row main">
                          <span>{receiptData.range === "session" ? "SESSION TOTAL" : "TOTAL TOKENS"}</span>
                          <strong>{fmtTokens(receiptData.total_tokens)}</strong>
                        </div>
                        <div className="receipt-total-row value">
                          <span>{receiptData.range === "session" ? "LIST API EQUIV." : "EQUIV. API VALUE"}</span>
                          <strong>{fmtUsd(receiptData.estimated_api_value_usd)}</strong>
                        </div>
                        <div className="receipt-total-sub">
                          <span>
                            工具调用 {receiptData.tool_calls_count || 0} 次 · 共 {receiptData.turns_count || 0} 轮
                          </span>
                          <span>列表价估算 · 非实付</span>
                        </div>
                      </div>

                      <div className="receipt-divider dashed" />

                      <div className="receipt-footer">
                        <div className="receipt-fun">
                          {receiptData.range === "session"
                            ? `🎯 平均每轮 ${fmtTokens(receiptData.avg_tokens_per_turn)} tokens · ${receiptData.fun_comparison || ""}`
                            : `☕ ${receiptData.fun_comparison || ""}`}
                        </div>
                        <div className="receipt-thanks">
                          {receiptData.range === "session"
                            ? "NO REFUNDS · BURNED WITH PRECISION"
                            : "THANK YOU FOR BUILDING WITH SWARMUNITY!"}
                        </div>
                        <ReceiptBarcode
                          text={receiptData.barcode_text || receiptData.receipt_no || "SWARMUNITY"}
                          color={isDarkTicket ? "#e2e8f0" : "#18181b"}
                        />
                      </div>
                    </div>
                    <SerratedEdge flip={true} fill={ticketFill} />
                  </div>
                </div>
              )}
            </div>
          ) : !usage && loading ? (
            <div className="empty-state">正在读取 agy 与 Codex 用量…</div>
          ) : (
            <>
              {/* Section 1: agy Account Quota */}
              <section className="usage-sec">
                <div className="usage-sec-head">
                  <span className="usage-sec-title">🐝 agy 账号配额</span>
                  <span className="muted-sm">5 小时 + 周窗口</span>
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
                                    {b.reset_in ? <span className="muted-sm"> · {b.reset_in}重置</span> : null}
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
                  <div className="usage-err-box">{agy?.error || "暂未获取到 agy 配额"}</div>
                )}
              </section>

              {/* Section 2: Codex Balance & Spend */}
              <section className="usage-sec">
                <div className="usage-sec-head">
                  <span className="usage-sec-title">⚡ Codex 账单余额</span>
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
                        <span className="usage-kpi-lbl">{codex.plan_name || "剩余余额"}</span>
                        <strong className="usage-kpi-num">{fmtUsd(codex.balance)}</strong>
                        <span className="muted-sm">{codex.unit || "USD"}</span>
                      </div>
                      <div className="usage-kpi">
                        <span className="usage-kpi-lbl">今日实付</span>
                        <strong className="usage-kpi-num">{fmtUsd(codex.today?.actual_cost)}</strong>
                        <span className="muted-sm">{codex.today?.requests || 0} 次请求</span>
                      </div>
                      <div className="usage-kpi">
                        <span className="usage-kpi-lbl">累计实付</span>
                        <strong className="usage-kpi-num">{fmtUsd(codex.total?.actual_cost)}</strong>
                        <span className="muted-sm">{fmtTokens(codex.total?.total_tokens)} tok</span>
                      </div>
                      <div className="usage-kpi">
                        <span className="usage-kpi-lbl">缓存命中率</span>
                        <strong className="usage-kpi-num">{Number(codex.total?.cache_hit_pct || 0).toFixed(1)}%</strong>
                        <span className="muted-sm">今日 {Number(codex.today?.cache_hit_pct || 0).toFixed(1)}%</span>
                      </div>
                    </div>

                    {daily.length > 0 && (
                      <div className="usage-card" style={{ marginTop: 10 }}>
                        <div className="usage-card-title">每日实际消费</div>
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
                                  <span className="muted-sm"> · {d.requests}次</span>
                                </span>
                              </div>
                            );
                          })}
                        </div>
                      </div>
                    )}

                    {(codex.models || []).length > 0 && (
                      <div className="usage-card" style={{ marginTop: 10 }}>
                        <div className="usage-card-title">按模型统计</div>
                        <div className="usage-model-list">
                          {codex.models.slice(0, 6).map((m) => (
                            <div key={m.model} className="usage-model-row">
                              <span className="mono">{m.model}</span>
                              <span className="muted-sm">
                                {m.requests}次 · {fmtTokens(m.total_tokens)} · 命中 {m.cache_hit_pct}%
                              </span>
                              <strong>{fmtUsd(m.actual_cost)}</strong>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>
                ) : (
                  <div className="usage-err-box">{codex?.error || "暂未获取到 Codex 余额"}</div>
                )}
              </section>

              {/* Section 3: Active Managed Session Context Watermark (zero extra API call!) */}
              {activeContexts.length > 0 && (
                <section className="usage-sec">
                  <div className="usage-sec-head">
                    <span className="usage-sec-title">🧠 活跃会话上下文水位</span>
                    <span className="muted-sm">来自当前快照，零额外请求</span>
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
