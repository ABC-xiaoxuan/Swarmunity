/* Subpath-aware API & utilities for Zhongling (works identically at `/` and `/zl/`). */

export const STATE_LABELS = {
  waiting_input: "等你输入",
  waiting_approval: "等你批准",
  error: "执行报错",
  running: "运行中",
  hibernated: "已休眠",
  manual: "手动计划",
};

export const IDEA_STATUS_LABELS = {
  draft: "草稿",
  ready: "排队待发",
  sent: "已发出",
  done: "已完成",
};

export const BASE_PATH = (() => {
  const p = window.location.pathname || "/";
  const idx = p.lastIndexOf("/");
  return idx >= 0 ? p.slice(0, idx + 1) : "/";
})();

export function appUrl(path) {
  const s = String(path || "");
  if (/^https?:\/\//i.test(s) || s.startsWith("data:")) return s;
  return BASE_PATH + s.replace(/^\/+/, "");
}

let _activeBrandConfig = null;

export function setActiveBrandConfig(cfg) {
  _activeBrandConfig = cfg && typeof cfg === "object" ? cfg : null;
}

export function getBrandAssets(undercover = false, overrideCfg = null) {
  const cfg = overrideCfg || _activeBrandConfig || {};
  const hidePortrait = Boolean(cfg.hide_portrait);
  const hideTvhead = Boolean(cfg.hide_tvhead);
  const tvheadRaw = hideTvhead ? "" : String(cfg.tvhead_url || "").trim();
  const tvhead = tvheadRaw ? appUrl(tvheadRaw) : "";
  if (undercover) {
    const ucPortraitRaw = hidePortrait ? "" : String(cfg.undercover_portrait_url || "").trim();
    return {
      name: cfg.undercover_name || "工作台",
      assistantName: cfg.undercover_assistant_name || "系统助理",
      shortTab: cfg.undercover_short_tab || "助理",
      railTag: cfg.undercover_rail_tag || "💼 WORKSPACE",
      docTitle: cfg.undercover_doc_title || "Swarmunity Workspace — 多代理工作台",
      avatar: appUrl(cfg.undercover_avatar_url || "static/assets/swarmunity_undercover.svg"),
      portrait: ucPortraitRaw ? appUrl(ucPortraitRaw) : "",
      tvhead,
      hideTvhead: hideTvhead || !tvhead,
    };
  }
  const portraitRaw = hidePortrait ? "" : String(cfg.portrait_url || "").trim();
  return {
    name: cfg.name || "Swarmunity",
    assistantName: cfg.assistant_name || "Swarmunity 助理",
    shortTab: cfg.short_tab || "助理",
    railTag: cfg.rail_tag || "⚡ SWARMUNITY",
    docTitle: cfg.doc_title || "Swarmunity — 多 Agent 托管指挥台",
    avatar: appUrl(cfg.avatar_url || "static/assets/swarmunity_avatar.svg"),
    portrait: portraitRaw ? appUrl(portraitRaw) : "",
    tvhead,
    hideTvhead: hideTvhead || !tvhead,
  };
}

export async function api(url, options = {}) {
  const res = await fetch(appUrl(url), {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (res.status === 401) {
    window.location.href = appUrl("login");
    throw new Error("登录已失效，正在跳转验证页…");
  }
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const err = await res.json();
      if (err.detail) msg = err.detail;
    } catch (_) {}
    const error = new Error(msg);
    error.status = res.status;
    throw error;
  }
  return res.json();
}

export function isAgentSource(it) {
  return Boolean(
    it && (it.source_type === "agy" || it.source_type === "codex" || it.source_type === "opencode" || it.source_type === "kiro")
  );
}

export function engineDisplayName(engine) {
  const e = String(engine || "").trim().toLowerCase();
  if (e === "codex") return "Codex";
  if (e === "opencode") return "OpenCode";
  if (e === "kiro") return "Kiro";
  return "agy";
}

export function hasKiroSupport(snap) {
  if (!snap) return false;
  if (snap.kiro_available || snap.kiro_alive) return true;
  return Boolean((snap.items || []).some((it) => it?.source_type === "kiro"));
}

export function pickAlternativeEngine(sourceEngine, snap = null) {
  const src = String(sourceEngine || "agy").trim().toLowerCase();
  const pool = ["agy", "codex", "opencode"];
  if (hasKiroSupport(snap)) pool.push("kiro");
  const candidates = pool.filter((e) => e !== src);
  const aliveMap = {
    agy: Boolean(snap?.acp_alive),
    codex: Boolean(snap?.codex_alive),
    opencode: Boolean(snap?.opencode_alive),
    kiro: Boolean(snap?.kiro_alive),
  };
  const livePick = candidates.find((e) => aliveMap[e]);
  return livePick || candidates[0] || "agy";
}

/** Unified "放一放 / 已休眠" predicate: merges hibernated + paused/archived/done into one concept. */
export function isHibernatedItem(it) {
  if (!it) return false;
  const stage = it.memory?.user_stage || "active";
  if (it.source_type === "manual") return stage !== "active";
  if (it.state === "running" || it.worker?.status === "running") return false;
  return it.state === "hibernated" || stage !== "active";
}

export function getEngineModels(snap, engine) {
  if (!snap) return [];
  if (engine === "codex") return snap.codex_models || [];
  if (engine === "opencode") return snap.opencode_models || [];
  if (engine === "kiro") return snap.kiro_models || [];
  return snap.available_models || [];
}

export function getEngineModes(snap, engine) {
  if (engine === "opencode") {
    return snap?.opencode_modes?.length ? snap.opencode_modes : [{ id: "build", name: "Build" }, { id: "plan", name: "Plan" }];
  }
  if (engine === "kiro") {
    return snap?.kiro_modes?.length
      ? snap.kiro_modes
      : [
          { id: "vibe", name: "Default" },
          { id: "spec", name: "Spec" },
          { id: "plan", name: "Plan" },
          { id: "autonomous", name: "Autonomous" },
        ];
  }
  if (engine === "codex") {
    return snap?.codex_modes?.length
      ? snap.codex_modes
      : [
          { id: "auto", name: "自动执行" },
          { id: "workspace-write", name: "仅改工作区" },
          { id: "read-only", name: "只读模式" },
        ];
  }
  return snap?.available_modes?.length
    ? snap.available_modes
    : [
        { id: "auto", name: "auto" },
        { id: "accept-edits", name: "accept-edits" },
        { id: "plan", name: "plan" },
        { id: "default", name: "default" },
      ];
}

export function sortStableItems(items) {
  return [...(items || [])].sort((a, b) => {
    const ta = Date.parse(a.created_at || a.memory?.created_at || "") || 0;
    const tb = Date.parse(b.created_at || b.memory?.created_at || "") || 0;
    if (ta !== tb) return ta - tb;
    return String(a.work_id || "").localeCompare(String(b.work_id || ""));
  });
}

export const HANDOFF_SUGGEST_MIN_MESSAGES = 120;

export function getHandoffSuggestion(it) {
  if (!it || it.source_type === "manual" || isHibernatedItem(it)) return null;
  if (/[（(]旧[·・]交接[^）)]*[）)]\s*$/.test(String(it.title || ""))) return null;
  // Token window compaction is handled natively by agy/Codex/OpenCode.
  // Swarmunity handoff specifically targets ultra-long multi-compaction conversations (~60+ turns).
  const msgCount = Number(it.message_count || 0);
  if (msgCount >= HANDOFF_SUGGEST_MIN_MESSAGES) {
    return {
      reason: `对话已超长（${msgCount} 条消息）`,
      short: `${msgCount} 条消息`,
      bucket: `${it.work_id}:${Math.floor(msgCount / 60)}`,
    };
  }
  return null;
}

export function fmtRelative(iso) {
  if (!iso) return "";
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return "";
  const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (diffSec < 15) return "刚刚";
  if (diffSec < 60) return `${diffSec} 秒前`;
  const min = Math.floor(diffSec / 60);
  if (min < 60) return `${min} 分钟前`;
  const hr = Math.floor(min / 60);
  if (hr < 24) return `${hr} 小时前`;
  return `${Math.floor(hr / 24)} 天前`;
}

export function fmtDuration(sec) {
  if (!sec || sec < 60) return `${Math.max(0, sec || 0)}秒`;
  const m = Math.floor(sec / 60);
  if (m < 60) return `${m}分钟`;
  return `${Math.floor(m / 60)}小时${m % 60 ? `${m % 60}分` : ""}`;
}

let _bellAudioCtx = null;

export function playBellChime(enabled) {
  if (!enabled) return;
  try {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return;
    if (!_bellAudioCtx || _bellAudioCtx.state === "closed") {
      _bellAudioCtx = new Ctx();
    }
    const ctx = _bellAudioCtx;
    if (ctx.state === "suspended") {
      ctx.resume().catch(() => {});
    }
    const now = ctx.currentTime;
    [880, 1318.5, 1760].forEach((f, idx) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = idx === 0 ? "sine" : "triangle";
      osc.frequency.setValueAtTime(f, now);
      gain.gain.setValueAtTime(0.0001, now);
      gain.gain.exponentialRampToValueAtTime(0.08 / (idx + 1), now + 0.015);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + 1.15 - idx * 0.2);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now);
      osc.stop(now + 1.2);
    });
  } catch (_) {}
}

export function getBrowserNotificationPermission() {
  if (typeof window === "undefined" || !("Notification" in window)) return "unsupported";
  return Notification.permission || "default";
}

export async function requestBrowserNotificationPermission() {
  if (typeof window === "undefined" || !("Notification" in window)) return "unsupported";
  try {
    return await Notification.requestPermission();
  } catch (_) {
    return Notification.permission || "denied";
  }
}

export function notifyDesktop(enabled, title, body, opts = {}) {
  if (!enabled || typeof window === "undefined" || !("Notification" in window)) return;
  if (Notification.permission === "granted") {
    try {
      const n = new Notification(title, {
        body: String(body || "").slice(0, 220),
        icon: opts.icon || undefined,
        tag: opts.tag || undefined,
      });
      if (typeof opts.onClick === "function") {
        n.onclick = () => {
          try {
            window.focus();
          } catch (_) {}
          try {
            n.close();
          } catch (_) {}
          opts.onClick();
        };
      }
    } catch (_) {}
  }
}

export function sniffImageMimeFromBase64(b64, fallback = "image/png") {
  const s = String(b64 || "").trim();
  if (s.startsWith("iVBORw0KGgo")) return "image/png";
  if (s.startsWith("/9j/")) return "image/jpeg";
  if (s.startsWith("R0lGODdh") || s.startsWith("R0lGODlh")) return "image/gif";
  if (s.startsWith("UklGR") && s.length >= 16) {
    try {
      const hdr = atob(s.slice(0, 16));
      if (hdr.slice(0, 4) === "RIFF" && hdr.slice(8, 12) === "WEBP") return "image/webp";
    } catch (_) {}
  }
  if (s.startsWith("Qk")) {
    try {
      const hdr = atob(s.slice(0, 4));
      if (hdr.startsWith("BM")) return "image/bmp";
    } catch (_) {}
  }
  const norm = String(fallback || "image/png").split(";")[0].trim().toLowerCase();
  return norm === "image/jpg" ? "image/jpeg" : norm || "image/png";
}

export function readImageFileToPending(file) {
  return new Promise((resolve) => {
    if (!file || !file.type?.startsWith("image/")) return resolve(null);
    if (file.size > 12 * 1024 * 1024) return resolve({ error: "单张图片不能超过 12MB" });
    const reader = new FileReader();
    reader.onload = () => {
      const rawDataUrl = String(reader.result || "");
      const idx = rawDataUrl.indexOf(",");
      if (idx === -1) return resolve(null);
      const base64 = rawDataUrl.slice(idx + 1);
      const realMime = sniffImageMimeFromBase64(base64, file.type);
      const dataUrl = `data:${realMime};base64,${base64}`;
      resolve({
        id: `img-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
        name: file.name || `粘贴图片.${(realMime.split("/")[1] || "png").replace("jpeg", "jpg")}`,
        mime_type: realMime,
        dataUrl,
        base64,
      });
    };
    reader.onerror = () => resolve(null);
    reader.readAsDataURL(file);
  });
}
