/* 钟灵 (Zhongling) — Managed ACP Swarm Frontend */

const state = {
  snapshot: null,
  activeTab: "active",
  selectedProject: "__ALL__",
  search: "",
  selectedWorkId: null,
  sessionDetail: null,
  recapExpanded: false,
  showOlderTurns: false,
  drawerTab: "session",
  pendingIdeaIdToSend: null,
  pendingImages: [],  // [{id, name, mime_type, dataUrl, base64}]
  soundEnabled: true,
  notificationsEnabled: true,
  agenticModel: "",
  seenAlertIds: new Set(),
  chatMessages: [],
  discoveredSessions: [],
  dirPath: "",
  sendingNow: false,
  fetchingWorkId: null,
};

const STATE_LABELS = {
  waiting_input: "等你输入",
  waiting_approval: "等你批准权限",
  error: "执行报错",
  running: "运行中",
  hibernated: "已休眠",
  manual: "手动计划",
};

const IDEA_STATUS_LABELS = {
  draft: "想法草稿",
  ready: "准备发送",
  sent: "已发送",
  done: "已完成",
};

function esc(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function _buildLinkHtml(rawUrl, renderedLabel) {
  const url = String(rawUrl || "").trim();
  const isLocal = /^file:/i.test(url) || /^[a-zA-Z]:[\\/]/.test(url);
  if (isLocal) {
    return `<a href="#" class="md-local-link" data-local-url="${esc(url)}" title="点击本地打开（Shift+点击在资源管理器中定位）：${esc(url)}">${renderedLabel}</a>`;
  }
  const safeUrl = /^(https?:|mailto:|\/)/i.test(url) ? url : "#";
  return `<a href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer">${renderedLabel}</a>`;
}

function _replaceMarkdownLinks(str, pushLink) {
  let out = "";
  let i = 0;
  const n = str.length;
  while (i < n) {
    const openB = str.indexOf("[", i);
    if (openB === -1) {
      out += str.slice(i);
      break;
    }
    const closeB = str.indexOf("]", openB + 1);
    if (closeB === -1 || str[closeB + 1] !== "(") {
      out += str.slice(i, openB + 1);
      i = openB + 1;
      continue;
    }
    // Scan URL linearly with balanced parentheses; abort on whitespace/newline (guaranteed O(N), zero backtracking)
    let j = closeB + 2;
    let depth = 0;
    let valid = false;
    while (j < n) {
      const ch = str[j];
      if (ch === " " || ch === "\t" || ch === "\n" || ch === "\r") break;
      if (ch === "(") {
        depth++;
      } else if (ch === ")") {
        if (depth === 0) {
          valid = true;
          break;
        }
        depth--;
      }
      j++;
    }
    const label = str.slice(openB + 1, closeB);
    const url = str.slice(closeB + 2, j);
    if (valid && label && url && !label.includes("\n")) {
      out += str.slice(i, openB) + pushLink(url, label);
      i = j + 1;
    } else {
      out += str.slice(i, openB + 1);
      i = openB + 1;
    }
  }
  return out;
}

function renderInlineMd(raw) {
  const codeTokens = [];
  let s = String(raw || "").replace(/`([^`\n]+)`/g, (_, code) => {
    const idx = codeTokens.length;
    codeTokens.push(`<code>${esc(code)}</code>`);
    return `\u0000CODE${idx}\u0000`;
  });

  // Tokenize markdown links BEFORE escaping & bold/italic formatting so URLs with __ or * never break!
  const linkTokens = [];
  const pushLink = (url, labelRaw) => {
    const idx = linkTokens.length;
    const labelHtml = esc(labelRaw).replace(/\u0000CODE(\d+)\u0000/g, (_, ci) => codeTokens[Number(ci)] || "");
    linkTokens.push(_buildLinkHtml(url, labelHtml));
    return `\u0000LINK${idx}\u0000`;
  };

  // Linear O(N) [label](url) parser — immune to catastrophic regex backtracking (ReDoS)
  s = _replaceMarkdownLinks(s, pushLink);
  // <https://...> or <file:///...>
  s = s.replace(/<((?:https?:|file:|mailto:)[^>\s]+)>/gi, (_, url) => pushLink(url, url));

  s = esc(s);

  // Bare http(s):// URLs in plain text
  s = s.replace(/(https?:\/\/[^\s<>"'`\u3000-\u303F\uFF00-\uFFEF]+)/g, (match) => {
    let url = match;
    let tail = "";
    while (/[.,;:!?)\]]$/.test(url)) {
      const ch = url.slice(-1);
      if (ch === ")" && (url.match(/\(/g) || []).length >= (url.match(/\)/g) || []).length) break;
      tail = ch + tail;
      url = url.slice(0, -1);
    }
    const rawUrl = url.replaceAll("&amp;", "&");
    const idx = linkTokens.length;
    linkTokens.push(_buildLinkHtml(rawUrl, url));
    return `\u0000LINK${idx}\u0000${tail}`;
  });

  s = s.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/__([^_\n]+)__/g, "<strong>$1</strong>");
  s = s.replace(/~~([^~\n]+)~~/g, "<del>$1</del>");
  s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
  s = s.replace(/\u0000LINK(\d+)\u0000/g, (_, i) => linkTokens[Number(i)] || "");
  s = s.replace(/\u0000CODE(\d+)\u0000/g, (_, i) => codeTokens[Number(i)] || "");
  return s;
}

function renderMarkdown(mdText) {
  const src = String(mdText || "").replace(/\r\n/g, "\n").trim();
  if (!src) return "";

  const blocks = [];
  const textWithPlaceholders = src.replace(/```([a-zA-Z0-9_+-]*)\n([\s\S]*?)```/g, (_, lang, code) => {
    const idx = blocks.length;
    const cleanCode = code.replace(/\n$/, "");
    blocks.push(
      `<div class="md-code-wrap"><div class="md-code-bar"><span>${esc(lang || "code")}</span><button type="button" class="btn btn-sm btn-ghost" data-copy-code="${idx}">复制</button></div><pre><code data-code-block="${idx}">${esc(cleanCode)}</code></pre></div>`
    );
    return `\n\u0000FENCE${idx}\u0000\n`;
  });

  const lines = textWithPlaceholders.split("\n");
  const html = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();
    if (!trimmed) { i++; continue; }

    const fenceMatch = trimmed.match(/^\u0000FENCE(\d+)\u0000$/);
    if (fenceMatch) { html.push(blocks[Number(fenceMatch[1])]); i++; continue; }
    if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) { html.push("<hr />"); i++; continue; }

    const hMatch = line.match(/^(#{1,4})\s+(.+)$/);
    if (hMatch) {
      const level = hMatch[1].length;
      html.push(`<h${level}>${renderInlineMd(hMatch[2].trim())}</h${level}>`);
      i++; continue;
    }

    if (trimmed.startsWith(">")) {
      const qLines = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        qLines.push(lines[i].trim().replace(/^>\s?/, ""));
        i++;
      }
      html.push(`<blockquote>${qLines.map(renderInlineMd).join("<br />")}</blockquote>`);
      continue;
    }

    if (
      trimmed.includes("|") &&
      i + 1 < lines.length &&
      /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/.test(lines[i + 1])
    ) {
      const parseCells = (row) => row.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
      const headers = parseCells(line);
      i += 2;
      const bodyRows = [];
      while (i < lines.length && lines[i].trim().includes("|") && !lines[i].trim().startsWith("\u0000FENCE")) {
        bodyRows.push(parseCells(lines[i]));
        i++;
      }
      html.push(
        `<div class="md-table-wrap"><table><thead><tr>${headers.map((h) => `<th>${renderInlineMd(h)}</th>`).join("")}</tr></thead><tbody>${bodyRows.map((r) => `<tr>${r.map((c) => `<td>${renderInlineMd(c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`
      );
      continue;
    }

    if (/^\s*[-*+]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
        items.push(`<li>${renderInlineMd(lines[i].replace(/^\s*[-*+]\s+/, ""))}</li>`);
        i++;
      }
      html.push(`<ul>${items.join("")}</ul>`);
      continue;
    }

    if (/^\s*\d+\.\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(`<li>${renderInlineMd(lines[i].replace(/^\s*\d+\.\s+/, ""))}</li>`);
        i++;
      }
      html.push(`<ol>${items.join("")}</ol>`);
      continue;
    }

    const pLines = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^\u0000FENCE\d+\u0000$/.test(lines[i].trim()) &&
      !/^(#{1,4})\s+/.test(lines[i]) &&
      !lines[i].trim().startsWith(">") &&
      !/^\s*[-*+]\s+/.test(lines[i]) &&
      !/^\s*\d+\.\s+/.test(lines[i]) &&
      !/^(-{3,}|\*{3,}|_{3,})$/.test(lines[i].trim())
    ) {
      pLines.push(lines[i]);
      i++;
    }
    html.push(`<p>${pLines.map(renderInlineMd).join("<br />")}</p>`);
  }
  return html.join("\n");
}

function fmtRelative(iso) {
  if (!iso) return "—";
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return "—";
  const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (diffSec < 15) return "刚刚";
  if (diffSec < 60) return `${diffSec} 秒前`;
  const min = Math.floor(diffSec / 60);
  if (min < 60) return `${min} 分钟前`;
  const hr = Math.floor(min / 60);
  if (hr < 24) return `${hr} 小时前`;
  return `${Math.floor(hr / 24)} 天前`;
}

function fmtDuration(sec) {
  if (!sec || sec < 60) return `${Math.max(0, sec || 0)}秒`;
  const m = Math.floor(sec / 60);
  if (m < 60) return `${m}分钟`;
  return `${Math.floor(m / 60)}小时${m % 60 ? (m % 60) + "分" : ""}`;
}

function toast(msg, kind = "") {
  const stack = document.getElementById("toast-stack");
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  stack.appendChild(el);
  setTimeout(() => el.remove(), 3500);
}

function playBellChime() {
  if (!state.soundEnabled) return;
  try {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return;
    const ctx = new Ctx();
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

function notifyDesktop(title, body) {
  if (!state.notificationsEnabled || !("Notification" in window)) return;
  if (Notification.permission === "granted") {
    try { new Notification(title, { body }); } catch (_) {}
  }
}

const BASE_PATH = (() => {
  const p = location.pathname || "/";
  const idx = p.lastIndexOf("/");
  return idx >= 0 ? p.slice(0, idx + 1) : "/";
})();

function appUrl(path) {
  const s = String(path || "");
  if (/^https?:\/\//i.test(s) || s.startsWith("data:")) return s;
  return BASE_PATH + s.replace(/^\/+/, "");
}

async function api(url, options = {}) {
  const res = await fetch(appUrl(url), {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (res.status === 401) {
    location.href = appUrl("login");
    throw new Error("登录已失效，正在跳转验证页…");
  }
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const err = await res.json();
      if (err.detail) msg = err.detail;
    } catch (_) {}
    throw new Error(msg);
  }
  return res.json();
}

function getItemById(workId) {
  return state.snapshot?.items?.find((i) => i.work_id === workId) || null;
}

function isAgentSource(it) {
  return it && (it.source_type === "agy" || it.source_type === "codex");
}

function getEngineModels(engine) {
  const snap = state.snapshot;
  if (!snap) return [];
  return engine === "codex" ? (snap.codex_models || []) : (snap.available_models || []);
}

function getEngineModes(engine) {
  const snap = state.snapshot;
  if (engine === "codex") {
    return (snap?.codex_modes?.length ? snap.codex_modes : [
      { id: "auto", name: "全自动无沙箱 (Full Auto)" },
      { id: "workspace-write", name: "工作区写入 (Workspace)" },
      { id: "read-only", name: "只读模式 (Read Only)" },
    ]);
  }
  return (snap?.available_modes?.length ? snap.available_modes : [
    { id: "auto", name: "auto" },
    { id: "accept-edits", name: "accept-edits" },
    { id: "plan", name: "plan" },
    { id: "default", name: "default" },
  ]);
}

function syncEngineDropdowns(modelSelectId, modeSelectId, engine, preferredModel = "", preferredMode = "auto") {
  const models = getEngineModels(engine);
  const modes = getEngineModes(engine);
  const mSel = document.getElementById(modelSelectId);
  if (mSel) {
    const sig = `${engine}:` + models.map((m) => m.id).join(",");
    if (mSel.dataset.modelSig !== sig) {
      const prev = preferredModel || mSel.value;
      mSel.innerHTML =
        `<option value="">默认（跟随 ${engine === "codex" ? "Codex" : "agy"} 设置）</option>` +
        models.map((m) => `<option value="${esc(m.id)}">${esc(m.name)}</option>`).join("");
      mSel.dataset.modelSig = sig;
      if (prev && [...mSel.options].some((o) => o.value === prev)) mSel.value = prev;
    } else if (preferredModel && [...mSel.options].some((o) => o.value === preferredModel)) {
      mSel.value = preferredModel;
    }
  }
  const mdSel = document.getElementById(modeSelectId);
  if (mdSel) {
    const sig = `${engine}:` + modes.map((m) => m.id).join(",");
    if (mdSel.dataset.modeSig !== sig) {
      const prev = preferredMode || mdSel.value || "auto";
      mdSel.innerHTML = modes.map((m) => `<option value="${esc(m.id)}">${esc(m.name)}</option>`).join("");
      mdSel.dataset.modeSig = sig;
      if ([...mdSel.options].some((o) => o.value === prev)) mdSel.value = prev;
    } else if (preferredMode && [...mdSel.options].some((o) => o.value === preferredMode)) {
      mdSel.value = preferredMode;
    }
  }
}

function populateModelSelects(models) {
  if (!models || !models.length) return;
  const sig = models.map((m) => m.id).join(",");
  ["chat-agentic-model", "settings-agentic-model"].forEach((id) => {
    const sel = document.getElementById(id);
    if (!sel || sel.dataset.modelSig === sig) return;
    const cur = state.agenticModel;
    sel.innerHTML =
      `<option value="">默认（跟随 agy 设置）</option>` +
      models.map((m) => `<option value="${esc(m.id)}">${esc(m.name)}</option>`).join("");
    sel.dataset.modelSig = sig;
    if (cur) sel.value = cur;
  });
  const freshEng = document.getElementById("fresh-engine")?.value || "agy";
  syncEngineDropdowns("fresh-model", "fresh-mode", freshEng);
}

// --- Main Render ---
function updateMascotSpeech(counts) {
  const el = document.getElementById("mascot-speech");
  if (!el) return;
  const total = Number(counts.total || 0);
  const attn = Number(counts.needs_attention || 0);
  const run = Number(counts.running || 0);
  const ideas = Number(counts.ideas_pending || 0);
  if (total === 0) {
    el.textContent = "👋 这里还空着呢，点右上角「+ 新建 agy」拉起第一个线程吧～";
  } else if (attn > 0) {
    el.textContent = `🔔 有 ${attn} 个会话等你回复，先看右边最上面哦～`;
  } else if (run > 0) {
    el.textContent = `⚡ ${run} 个 agy 正在干活，我帮你盯着，跑完叫你。`;
  } else if (ideas > 0) {
    el.textContent = `💡 当前都挺稳，还有 ${ideas} 条未发想法存在草稿箱里。`;
  } else {
    el.textContent = "☕ 当前所有线程都稳着呢，有新想法点我聊聊～";
  }
}

function applyMascotCollapsed(collapsed) {
  const shell = document.getElementById("dashboard-shell");
  const fab = document.getElementById("btn-expand-mascot");
  if (!shell || !fab) return;
  shell.classList.toggle("mascot-collapsed", Boolean(collapsed));
  fab.classList.toggle("hidden", !collapsed);
  try {
    localStorage.setItem("zl_mascot_collapsed", collapsed ? "1" : "0");
  } catch (_) {}
}

function renderAll() {
  const snap = state.snapshot;
  if (!snap) return;

  document.getElementById("stat-total").textContent = snap.counts.total ?? 0;
  document.getElementById("stat-attn").textContent = snap.counts.needs_attention ?? 0;
  document.getElementById("stat-run").textContent = snap.counts.running ?? 0;
  document.getElementById("stat-ideas").textContent = snap.counts.ideas_pending ?? 0;
  const mBadge = document.getElementById("mnav-attn-badge");
  if (mBadge) {
    const attnCount = Number(snap.counts.needs_attention ?? 0);
    mBadge.textContent = attnCount > 99 ? "99+" : String(attnCount);
    mBadge.classList.toggle("hidden", attnCount <= 0);
  }
  const engineParts = [];
  if (snap.acp_alive) engineParts.push(`agy(${snap.acp_pid})`);
  if (snap.codex_alive) engineParts.push(`Codex(${snap.codex_pid})`);
  document.getElementById("last-sync-text").textContent = engineParts.length
    ? `Swarm 在线 [${engineParts.join(" + ")}] · ${new Date(snap.generated_at).toLocaleTimeString()}`
    : "托管 agy / Codex 多 Agent 指挥台";
  updateMascotSpeech(snap.counts || {});

  populateModelSelects(snap.available_models);

  // Bell chime on turn completion alerts
  for (const al of snap.recent_alerts || []) {
    if (!state.seenAlertIds.has(al.id)) {
      state.seenAlertIds.add(al.id);
      if (Date.now() - Date.parse(al.at) < 15000) {
        playBellChime();
        toast(`🔔 钟灵提醒：「${al.title}」${al.reason}`, "warn");
        notifyDesktop(`钟灵提醒：${al.title}`, al.reason);
      }
    }
  }

  const hasItems = (snap.items || []).length > 0;
  document.getElementById("empty-hero").classList.toggle("hidden", hasItems);
  document.getElementById("workspace-sections").classList.toggle("hidden", !hasItems);

  if (hasItems) {
    renderAttentionHero(snap);
    renderProjectPills(snap);
    renderWorkGrid(snap);
  }

  // Live sync open session drawer!
  if (state.selectedWorkId) {
    const item = getItemById(state.selectedWorkId);
    if (item) {
      renderDrawerLiveState(item);
      syncOpenSessionMessages(item);
    }
  }
}

function sortStableItems(items) {
  return [...items].sort((a, b) => {
    const ta = Date.parse(a.created_at || a.memory?.created_at || "") || 0;
    const tb = Date.parse(b.created_at || b.memory?.created_at || "") || 0;
    if (ta !== tb) return ta - tb;
    return String(a.work_id || "").localeCompare(String(b.work_id || ""));
  });
}

function renderAttentionHero(snap) {
  const section = document.getElementById("attention-section");
  const grid = document.getElementById("attention-grid");
  const attnItems = sortStableItems(snap.items.filter((i) => i.needs_attention));
  document.getElementById("attn-count-chip").textContent = attnItems.length;

  if (!attnItems.length) {
    section.classList.add("all-clear");
    grid.innerHTML = `<div class="clear-banner">✨ 所有托管工作均在推进或已安顿，目前没有等待你输入的会话。</div>`;
    return;
  }
  section.classList.remove("all-clear");
  grid.innerHTML = attnItems.map((it) => buildCardHtml(it)).join("");
}

function renderProjectPills(snap) {
  const wrap = document.getElementById("project-pills");
  const projects = ["__ALL__", ...(snap.projects || [])];
  wrap.innerHTML = projects
    .map((p) => `<button class="proj-pill ${state.selectedProject === p ? "active" : ""}" data-project="${esc(p)}">${esc(p === "__ALL__" ? "全部项目" : p)}</button>`)
    .join("");
}

function filterItems(items) {
  const q = state.search.trim().toLowerCase();
  return items.filter((it) => {
    const stage = it.memory?.user_stage || "active";
    if (state.activeTab === "active") {
      if (stage !== "active") return false;
    } else if (state.activeTab === "attention") {
      if (!it.needs_attention) return false;
    } else if (state.activeTab === "running") {
      if (it.state !== "running") return false;
    } else if (state.activeTab === "hibernated") {
      if (it.state !== "hibernated") return false;
    } else if (state.activeTab === "ideas") {
      if (!(it.memory?.ideas || []).some((i) => i.status === "draft" || i.status === "ready")) return false;
    } else if (state.activeTab === "archived") {
      if (stage === "active") return false;
    }

    if (state.selectedProject !== "__ALL__" && it.project !== state.selectedProject) return false;
    if (q) {
      const hay = [it.title, it.project, it.cwd, it.memory?.recap_one_line, it.last_agent_preview, it.last_user_preview]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function buildCardHtml(it) {
  const pendingIdeas = (it.memory?.ideas || []).filter((i) => i.status === "draft" || i.status === "ready");
  const stateCls = it.state === "error" ? "is-error" : it.needs_attention ? "is-attention" : it.state === "running" ? "is-running" : "";
  const stateLabel = STATE_LABELS[it.state] || it.state;
  const waitStr = it.waiting_seconds > 0 && it.needs_attention ? ` · ${fmtDuration(it.waiting_seconds)}` : "";
  const snippet = it.last_agent_preview || it.last_user_preview || "（空白会话，点开直接开始对话）";
  const recap = it.memory?.recap_one_line ? `<div class="card-memory">📌 ${esc(it.memory.recap_one_line)}</div>` : "";
  const ideaHtml = pendingIdeas.length
    ? `<div class="card-idea-preview"><span><strong>💡 ${pendingIdeas.length} 条未发想法：</strong>${esc(pendingIdeas[0].text.slice(0, 56))}</span></div>`
    : "";

  return `
    <article class="work-card ${stateCls}" data-open-work="${esc(it.work_id)}">
      <div class="card-top">
        <h3 class="card-title">${esc(it.title)}</h3>
        <span class="state-badge state-${esc(it.state)}">${esc(stateLabel)}${esc(waitStr)}</span>
      </div>
      <div class="card-meta-tags">
        ${it.source_type === "codex" ? `<span class="tag-chip engine-codex">⚡ Codex</span>` : it.source_type === "agy" ? `<span class="tag-chip engine-agy">🐝 agy</span>` : `<span class="tag-chip">📝 手动</span>`}
        <span class="tag-chip">${esc(it.project)}</span>
        ${it.connected ? `<span class="tag-chip swarm">热连接</span>` : isAgentSource(it) ? `<span class="tag-chip offline">💤 已休眠</span>` : ""}
        ${it.cwd ? `<span class="tag-chip mono">${esc(it.cwd)}</span>` : ""}
      </div>
      ${recap}
      <div class="card-snippet">${esc(snippet)}</div>
      ${ideaHtml}
      <div class="card-footer">
        <span>${fmtRelative(it.updated_at)} · ${it.message_count} 条消息</span>
        <div class="card-quick-actions" onclick="event.stopPropagation()">
          ${it.state === "hibernated" ? `<button class="btn btn-sm btn-primary" data-quick-wake="${esc(it.work_id)}" title="热唤醒此休眠会话">⚡ 唤醒</button>` : ""}
          <button class="btn btn-sm btn-accent" data-quick-distill="${esc(it.work_id)}" title="提炼前情提要">✨</button>
        </div>
      </div>
    </article>`;
}

function renderWorkGrid(snap) {
  const grid = document.getElementById("work-grid");
  const filtered = sortStableItems(filterItems(snap.items));
  if (!filtered.length) {
    grid.innerHTML = `<div class="empty-state">当前筛选下没有会话。</div>`;
    return;
  }
  grid.innerHTML = filtered.map((it) => buildCardHtml(it)).join("");
}

// --- Session Drawer (Conventional Chat + Collapsible Recap) ---
async function openWorkDrawer(workId) {
  const item = getItemById(workId);
  if (!item) return;
  state.selectedWorkId = workId;
  state.sessionDetail = null;
  state.recapExpanded = false;
  state.showOlderTurns = false;
  state.pendingIdeaIdToSend = null;
  state.pendingImages = [];
  renderPendingImages();

  closeChatDrawer();
  document.getElementById("drawer-backdrop").classList.remove("hidden");
  document.getElementById("detail-drawer").classList.remove("hidden");

  populateDrawerForm(item);
  renderDrawerLiveState(item);
  switchDrawerTab("session");

  await fetchSessionMessages(workId, true);
  if (isAgentSource(item)) {
    document.getElementById("dispatch-prompt").focus();
  }
}

function closeDetailDrawer() {
  state.selectedWorkId = null;
  state.sessionDetail = null;
  document.getElementById("detail-drawer").classList.add("hidden");
  if (document.getElementById("chat-drawer").classList.contains("hidden")) {
    document.getElementById("drawer-backdrop").classList.add("hidden");
  }
}

function populateDrawerForm(item) {
  document.getElementById("drawer-title-input").value = item.title || "";
  document.getElementById("drawer-project-input").value = item.project || "";
  document.getElementById("drawer-stage-select").value = item.memory?.user_stage || "active";
  document.getElementById("drawer-priority-select").value = item.memory?.priority || "normal";

  document.getElementById("mem-recap-one-line").value = item.memory?.recap_one_line || "";
  document.getElementById("mem-recap-paragraph").value = item.memory?.recap_paragraph || "";
  document.getElementById("mem-status-note").value = item.memory?.current_status_note || "";
  document.getElementById("mem-suggested-next").value = item.memory?.suggested_next || "";

  const eng = item.source_type === "codex" ? "codex" : "agy";
  syncEngineDropdowns("dispatch-model", "dispatch-mode", eng, item.model || "", item.mode || "auto");
  document.getElementById("dispatch-auto-approve").checked = Boolean(item.memory?.auto_approve ?? true);
  document.getElementById("dispatch-auto-queue").checked = Boolean(item.memory?.auto_queue_ideas ?? false);

  document.getElementById("reply-composer").classList.toggle("hidden", item.source_type === "manual");
  document.getElementById("recap-expanded").classList.add("hidden");
  document.getElementById("recap-chevron").textContent = "展开 ▾";

  renderIdeaList(item);
  renderComposerIdeas(item);
}

function renderDrawerLiveState(item) {
  const w = item.worker;
  const eng = item.source_type === "codex" ? "codex" : "agy";
  if (w?.available_models?.length && eng === "agy") populateModelSelects(w.available_models);
  syncEngineDropdowns("dispatch-model", "dispatch-mode", eng, item.model || "", item.mode || "auto");

  document.getElementById("drawer-badges").innerHTML = `
    ${item.source_type === "codex" ? `<span class="tag-chip engine-codex">⚡ Codex</span>` : item.source_type === "agy" ? `<span class="tag-chip engine-agy">🐝 agy</span>` : `<span class="tag-chip">📝 手动</span>`}
    <span class="state-badge state-${esc(item.state)}">${esc(STATE_LABELS[item.state] || item.state)}</span>
    ${item.connected ? `<span class="tag-chip swarm">常驻热连接</span>` : isAgentSource(item) ? `<span class="tag-chip offline">💤 休眠（发消息自动秒级唤醒）</span>` : ""}
    ${item.cwd ? `<span class="tag-chip mono">${esc(item.cwd)}</span>` : ""}
  `;

  document.getElementById("btn-worker-wake").classList.toggle("hidden", !(isAgentSource(item) && item.state === "hibernated"));
  document.getElementById("btn-worker-cancel").classList.toggle("hidden", !(w && w.status === "running"));
  document.getElementById("btn-worker-hibernate").classList.toggle("hidden", !(w && w.connected));

  const liveBar = document.getElementById("composer-live-status");
  if (w && (w.status === "running" || w.status === "waiting_permission" || w.status === "error")) {
    liveBar.classList.remove("hidden");
    liveBar.classList.toggle("error", w.status === "error");
    liveBar.textContent = `${w.status === "error" ? "✗" : w.status === "waiting_permission" ? "🔐" : "⚡"} ${w.status_detail || w.last_error || w.status}`;
  } else {
    liveBar.classList.add("hidden");
  }

  // Interactive permission prompt if auto_approve is unchecked
  const permBox = document.getElementById("pending-permission-box");
  if (w && w.pending_permission) {
    const p = w.pending_permission;
    permBox.classList.remove("hidden");
    permBox.innerHTML = `
      <div class="pq-item-q">🔐 等待你批准工具权限：${esc(p.tool_title)}</div>
      <div class="pq-opts">
        ${(p.options || []).map((o) => `<button type="button" class="pq-opt-btn" data-perm-id="${esc(p.perm_id)}" data-opt-id="${esc(o.option_id)}">${esc(o.name || o.kind)}</button>`).join("")}
      </div>`;
  } else {
    permBox.classList.add("hidden");
    permBox.innerHTML = "";
  }

  document.getElementById("drawer-mech-info").innerHTML = `
    <div><strong>会话 ID</strong>：<code>${esc(item.work_id)}</code></div>
    <div>目录：<code>${esc(item.cwd || "—")}</code> · 模型：${esc(item.model || "默认")} · 已用 Token：${(w?.used_tokens || 0).toLocaleString()}</div>
  `;

  renderIdeaList(item);
  renderComposerIdeas(item);
}

// Keep the open chat timeline smoothly updated on every SSE streaming tick!
function syncOpenSessionMessages(item) {
  if (!state.sessionDetail) return;
  const w = item.worker;
  const cachedCount = state.sessionDetail.messages.length;

  // If worker is streaming live, patch/append the streaming assistant bubble immediately without refetching!
  if (w && w.streaming_message) {
    const msgs = state.sessionDetail.messages.filter((m) => !m.streaming);
    msgs.push(w.streaming_message);
    state.sessionDetail.messages = msgs;
    renderSessionMessages(msgs, true);
    return;
  }

  // If message count changed (e.g. turn completed or new message arrived), refresh cleanly
  if (item.message_count !== cachedCount || (state.sessionDetail.messages.some((m) => m.streaming) && !(w && w.streaming_message))) {
    fetchSessionMessages(item.work_id, true);
  }
}

async function fetchSessionMessages(workId, scrollBottom = false) {
  if (state.fetchingWorkId === workId) return;
  state.fetchingWorkId = workId;
  try {
    const detail = await api(`/api/managed/${encodeURIComponent(workId)}/messages`);
    if (state.selectedWorkId !== workId) return;
    state.sessionDetail = detail;

    document.getElementById("recap-one-line").textContent = detail.recap_one_line || "";
    document.getElementById("recap-paragraph").textContent = detail.recap_paragraph || "";
    document.getElementById("recap-source-label").textContent =
      detail.recap_source === "memory" ? "来源：钟灵记忆 / 手动编辑" : "来源：对话自动摘录（点右侧可 AI 精炼）";

    renderSessionMessages(detail.messages || [], scrollBottom);
  } catch (err) {
    if (state.selectedWorkId === workId) {
      document.getElementById("session-messages").innerHTML = `<div class="msg-bubble-error">加载会话失败：${esc(err.message)}</div>`;
    }
  } finally {
    if (state.fetchingWorkId === workId) state.fetchingWorkId = null;
  }
}

function renderSingleMessageHtml(m) {
  if (m.role === "user") {
    const imgsHtml = (m.images || []).length
      ? `<div class="msg-images-grid">${m.images
          .map((img) => {
            const src = appUrl(img.url || img.dataUrl || "");
            return `<a href="${esc(src || "#")}" target="_blank" class="msg-image-link" title="${esc(img.name || "点击查看大图")}"><img src="${esc(src)}" alt="${esc(img.name || "图片")}" /></a>`;
          })
          .join("")}</div>`
      : "";
    return `
      <div class="msg-row user">
        <div class="msg-role-head"><span>你 · ${fmtRelative(m.created_at)}</span></div>
        <div class="msg-bubble-user">${imgsHtml}${m.text ? esc(m.text) : ""}</div>
      </div>`;
  }
  if (m.role === "error") {
    return `
      <div class="msg-row error">
        <div class="msg-role-head"><span>⚠️ 错误 · ${fmtRelative(m.created_at)}</span></div>
        <div class="msg-bubble-error">${esc(m.text)}</div>
      </div>`;
  }

  const thinkingHtml = m.thinking
    ? `<details class="msg-thinking"><summary>💭 思考过程</summary><div class="msg-thinking-body">${esc(m.thinking)}</div></details>`
    : "";
  const toolsHtml = m.tools && m.tools.length
    ? `<div class="msg-tools">${m.tools.map((t) => `<span class="tool-pill ${t.status === "in_progress" ? "running" : ""}">${t.status === "completed" ? "✓" : t.status === "failed" ? "✗" : "⚡"} ${esc(t.title)}</span>`).join("")}</div>`
    : "";
  const mdHtml = m.text
    ? `<div class="md-body">${renderMarkdown(m.text)}</div>`
    : m.streaming
    ? `<div class="streaming-dots">⚡ 正在思考并生成回复…</div>`
    : "";

  return `
    <div class="msg-row assistant">
      <div class="msg-role-head">
        <span>Agent · ${m.streaming ? "实时输出中…" : fmtRelative(m.created_at)}</span>
        ${m.text ? `<button type="button" class="btn btn-sm btn-ghost" data-copy-msg="${esc(m.id)}">复制</button>` : ""}
      </div>
      <div class="msg-bubble-assistant ${m.streaming ? "streaming" : ""}">
        ${thinkingHtml}
        ${toolsHtml}
        ${mdHtml}
      </div>
    </div>`;
}

function renderSessionMessages(messages, scrollBottom = false) {
  const wrap = document.getElementById("session-messages");
  const scroller = document.getElementById("session-chat-scroll");
  const nearBottom = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 120;

  if (!messages.length) {
    wrap.innerHTML = `<div class="empty-state">新会话已就绪，直接在下方输入消息按 <strong>Enter</strong> 开始对话。</div>`;
    return;
  }

  // Only show the latest turn by default; collapse earlier turns neatly so the view never grows infinitely!
  let lastUserIdx = -1;
  for (let i = messages.length - 1; i >= 0; i--) {
    if (messages[i].role === "user") {
      lastUserIdx = i;
      break;
    }
  }
  const splitIdx = lastUserIdx >= 0 ? lastUserIdx : Math.max(0, messages.length - 1);
  const older = messages.slice(0, splitIdx);
  const currentTurn = messages.slice(splitIdx);

  const olderHtml = older.length
    ? `<details class="older-turns-toggle" id="older-turns-toggle" ${state.showOlderTurns ? "open" : ""}>
         <summary>📜 更早对话记录（已收起 ${older.length} 条，点此展开查看）</summary>
         <div class="older-turns-body">${older.map(renderSingleMessageHtml).join("")}</div>
       </details>`
    : "";

  wrap.innerHTML = olderHtml + currentTurn.map(renderSingleMessageHtml).join("");

  const det = document.getElementById("older-turns-toggle");
  if (det) {
    det.addEventListener("toggle", () => {
      state.showOlderTurns = det.open;
    });
  }

  if (scrollBottom || nearBottom) {
    scroller.scrollTop = scroller.scrollHeight;
  }
}

function renderPendingImages() {
  const bar = document.getElementById("composer-images-bar");
  if (!bar) return;
  if (!state.pendingImages.length) {
    bar.classList.add("hidden");
    bar.innerHTML = "";
    return;
  }
  bar.classList.remove("hidden");
  bar.innerHTML = state.pendingImages
    .map(
      (img) => `
      <div class="img-thumb-wrap" title="${esc(img.name)}">
        <img src="${esc(img.dataUrl)}" alt="${esc(img.name)}" />
        <button type="button" class="img-thumb-remove" data-remove-img="${esc(img.id)}" title="移除">✕</button>
      </div>`
    )
    .join("");
}

function addImageFiles(files) {
  const list = Array.from(files || []).filter((f) => f && f.type && f.type.startsWith("image/"));
  if (!list.length) return;
  for (const file of list) {
    if (state.pendingImages.length >= 8) {
      toast("单次最多贴 8 张图片", "warn");
      break;
    }
    const reader = new FileReader();
    reader.onload = () => {
      const dataUrl = String(reader.result || "");
      const base64 = dataUrl.includes(",") ? dataUrl.split(",", 2)[1] : "";
      if (!base64) return;
      state.pendingImages.push({
        id: `pimg-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
        name: file.name || `截图-${state.pendingImages.length + 1}.png`,
        mime_type: file.type || "image/png",
        dataUrl,
        base64,
      });
      renderPendingImages();
    };
    reader.readAsDataURL(file);
  }
}

function renderComposerIdeas(item) {
  const bar = document.getElementById("composer-ideas-bar");
  const pending = (item.memory?.ideas || []).filter((i) => i.status === "draft" || i.status === "ready");
  if (!pending.length) {
    bar.classList.add("hidden");
    bar.innerHTML = "";
    return;
  }
  bar.classList.remove("hidden");
  bar.innerHTML =
    `<span class="muted-sm">💡 未发想法：</span>` +
    pending.slice(0, 5).map((idea) => `<button type="button" class="composer-idea-chip" data-idea-fill="${esc(idea.id)}" title="${esc(idea.text)}">${esc(idea.text)}</button>`).join("");
}

function renderIdeaList(item) {
  const list = document.getElementById("idea-list");
  const ideas = item.memory?.ideas || [];
  if (!ideas.length) {
    list.innerHTML = `<div class="muted-sm">还没有记下未发想法。</div>`;
    return;
  }
  list.innerHTML = ideas
    .map(
      (idea) => `
      <div class="idea-row ${esc(idea.status)}">
        <div class="idea-text">${esc(idea.text)}</div>
        <div class="idea-row-foot">
          <span class="muted-sm">${esc(IDEA_STATUS_LABELS[idea.status] || idea.status)} · ${fmtRelative(idea.updated_at)}</span>
          <div class="card-quick-actions">
            ${idea.status !== "sent" ? `<button class="btn btn-sm btn-primary" data-idea-fill="${esc(idea.id)}">填入发送</button>` : ""}
            ${idea.status === "draft" ? `<button class="btn btn-sm btn-accent" data-idea-ready="${esc(idea.id)}">标就绪</button>` : ""}
            <button class="btn btn-sm btn-ghost" data-idea-copy="${esc(idea.id)}">复制</button>
            <button class="btn btn-sm btn-ghost" data-idea-del="${esc(idea.id)}">删</button>
          </div>
        </div>
      </div>`
    )
    .join("");
}

function switchDrawerTab(tab) {
  state.drawerTab = tab;
  document.querySelectorAll(".dtab").forEach((b) => b.classList.toggle("active", b.dataset.dtab === tab));
  document.getElementById("dpanel-session").classList.toggle("hidden", tab !== "session");
  document.getElementById("dpanel-memory").classList.toggle("hidden", tab !== "memory");
}

async function saveDrawerMemory() {
  if (!state.selectedWorkId) return;
  const ind = document.getElementById("memory-save-indicator");
  ind.textContent = "保存中…";
  try {
    await api(`/api/managed/${encodeURIComponent(state.selectedWorkId)}/memory`, {
      method: "PATCH",
      body: JSON.stringify({
        title: document.getElementById("drawer-title-input").value.trim() || null,
        project: document.getElementById("drawer-project-input").value.trim() || null,
        user_stage: document.getElementById("drawer-stage-select").value,
        priority: document.getElementById("drawer-priority-select").value,
        recap_one_line: document.getElementById("mem-recap-one-line").value,
        recap_paragraph: document.getElementById("mem-recap-paragraph").value,
        current_status_note: document.getElementById("mem-status-note").value,
        suggested_next: document.getElementById("mem-suggested-next").value,
      }),
    });
    ind.textContent = "✓ 已保存";
    fetchSessionMessages(state.selectedWorkId, false);
  } catch (err) {
    ind.textContent = "保存失败";
    toast(`保存失败: ${err.message}`, "warn");
  }
}

async function triggerDistill(workId) {
  const modelLabel = state.agenticModel || "默认模型";
  toast(`✨ 钟灵正在提炼前情提要（${modelLabel}）…`);
  try {
    const res = await api(`/api/managed/${encodeURIComponent(workId)}/distill`, {
      method: "POST",
      body: JSON.stringify({ model: state.agenticModel || null }),
    });
    toast(`✓ 前情提要已更新（${res.model_used || modelLabel}）`);
    if (state.selectedWorkId === workId) {
      if (res.memory) {
        document.getElementById("mem-recap-one-line").value = res.memory.recap_one_line || "";
        document.getElementById("mem-recap-paragraph").value = res.memory.recap_paragraph || "";
      }
      fetchSessionMessages(workId, false);
    }
  } catch (err) {
    toast(`提炼失败: ${err.message}`, "warn");
  }
}

// --- New agy Modal (Fresh Path Picker + Adopt Existing Session) ---
function openNewAgyModal(initialTab = "fresh") {
  document.getElementById("modal-new-agy").classList.remove("hidden");
  switchNewAgyTab(initialTab);
}

function switchNewAgyTab(tab) {
  document.querySelectorAll(".mtab").forEach((b) => b.classList.toggle("active", b.dataset.mtab === tab));
  document.getElementById("form-fresh-agy").classList.toggle("hidden", tab !== "fresh");
  document.getElementById("panel-adopt-agy").classList.toggle("hidden", tab !== "adopt");
  if (tab === "adopt") {
    loadDiscoveredSessions();
  } else {
    document.getElementById("fresh-cwd").focus();
  }
}

async function loadDirBrowser(path = "") {
  try {
    const data = await api(`/api/fs/dirs?path=${encodeURIComponent(path)}`);
    state.dirPath = data.current || "";
    document.getElementById("dir-current-label").textContent = data.current || "选择磁盘或常用目录";
    document.getElementById("btn-dir-up").disabled = !data.current;
    document.getElementById("btn-dir-up").dataset.parent = data.parent || "";

    const recentBar = document.getElementById("dir-recent-bar");
    recentBar.innerHTML = (data.recent || [])
      .map((r) => `<button type="button" class="proj-pill" data-pick-cwd="${esc(r)}">🕒 ${esc(r)}</button>`)
      .join("");

    const entries = document.getElementById("dir-entries");
    entries.innerHTML = (data.entries || [])
      .map((d) => `<button type="button" class="dir-item" data-browse-dir="${esc(d)}" title="${esc(d)}">📁 ${esc(d.split("\\").filter(Boolean).pop() || d)}</button>`)
      .join("") || `<span class="muted-sm">此目录下无子文件夹</span>`;
  } catch (err) {
    toast(`读取目录失败: ${err.message}`, "warn");
  }
}

async function loadDiscoveredSessions() {
  const list = document.getElementById("discover-list");
  list.innerHTML = `<div class="muted-sm">正在读取本机历史 agy 会话…</div>`;
  try {
    const data = await api("/api/discover/sessions?limit=60");
    state.discoveredSessions = data.sessions || [];
    renderDiscoveredSessions();
  } catch (err) {
    list.innerHTML = `<div class="msg-bubble-error">读取失败: ${esc(err.message)}</div>`;
  }
}

function renderDiscoveredSessions() {
  const q = document.getElementById("adopt-search").value.trim().toLowerCase();
  const engFilter = document.getElementById("adopt-engine-filter")?.value || "all";
  const list = document.getElementById("discover-list");
  const filtered = state.discoveredSessions.filter((s) => {
    const sEng = s.engine || "agy";
    if (engFilter !== "all" && sEng !== engFilter) return false;
    if (!q) return true;
    return [s.title, s.project, s.cwd, s.preview, s.session_id, sEng].join(" ").toLowerCase().includes(q);
  });
  if (!filtered.length) {
    list.innerHTML = `<div class="muted-sm">没有匹配的历史 session。</div>`;
    return;
  }
  list.innerHTML = filtered
    .map((s) => {
      const sEng = s.engine || "agy";
      const engBadge = sEng === "codex"
        ? `<span class="tag-chip engine-codex" style="margin-right:6px">⚡ Codex</span>`
        : `<span class="tag-chip engine-agy" style="margin-right:6px">🐝 agy</span>`;
      const extBadge = s.external_pid
        ? s.external_active
          ? `<span class="discover-ext-badge hot" title="外部子进程运行中：${esc((s.external_children || []).join(", "))}">⚡ 外部 PID ${s.external_pid} 运行中</span>`
          : `<span class="discover-ext-badge" title="有外部终端打开但当前待机">💻 外部 PID ${s.external_pid} 待机</span>`
        : "";

      let actionBtns = "";
      if (s.already_managed) {
        actionBtns = `<button type="button" class="btn btn-sm btn-ghost" data-open-managed="${esc(s.session_id)}">已托管 · 打开</button>`;
      } else if (s.external_pid && s.external_active) {
        actionBtns = `
          <button type="button" class="btn btn-sm btn-primary" data-fork-sid="${esc(s.session_id)}" data-engine="${esc(sEng)}" title="不打断运行中的外部终端，直接 Fork 一份独立副本接入钟灵">🔀 Fork 副本</button>
          <button type="button" class="btn btn-sm btn-danger" data-adopt-sid="${esc(s.session_id)}" data-engine="${esc(sEng)}" data-release-pid="${s.external_pid}" data-force-confirm="1" title="强行终止运行中的外部终端并接管">强制接管</button>`;
      } else if (s.external_pid) {
        actionBtns = `
          <button type="button" class="btn btn-sm btn-primary" data-adopt-sid="${esc(s.session_id)}" data-engine="${esc(sEng)}" data-release-pid="${s.external_pid}" title="优雅关闭待机中的外部终端并接管进钟灵（零冲突）">🐝 关旧终端接管</button>
          <button type="button" class="btn btn-sm btn-ghost" data-fork-sid="${esc(s.session_id)}" data-engine="${esc(sEng)}" title="保留原终端，Fork 一份副本">🔀 Fork</button>`;
      } else {
        actionBtns = `
          <button type="button" class="btn btn-sm btn-primary" data-adopt-sid="${esc(s.session_id)}" data-engine="${esc(sEng)}">接入继续</button>
          <button type="button" class="btn btn-sm btn-ghost" data-fork-sid="${esc(s.session_id)}" data-engine="${esc(sEng)}" title="Fork 一份副本">🔀 Fork</button>`;
      }

      const subBadge = s.is_subagent ? `<span class="tag-chip" style="margin-right:6px">🤖 子Agent</span>` : "";
      const countText = s.message_count
        ? `${s.message_count} 条消息${s.step_count ? ` (${s.step_count} 步)` : ""}`
        : s.step_count
        ? `${s.step_count} 步`
        : "";
      return `
      <div class="discover-row">
        <div class="discover-info">
          <div class="discover-title">${engBadge}${subBadge}${esc(s.title)}${extBadge}</div>
          <div class="discover-meta">${esc(s.project)} ${s.cwd ? `· ${esc(s.cwd)}` : ""} · ${fmtRelative(s.updated_at)}${countText ? ` · ${countText}` : ""}</div>
          ${s.preview ? `<div class="discover-preview">${esc(s.preview)}</div>` : ""}
        </div>
        <div class="card-quick-actions">
          <button type="button" class="btn btn-sm btn-ghost" data-preview-sid="${esc(s.session_id)}" data-engine="${esc(sEng)}" title="只读预览会话具体对话内容">👁 预览</button>
          ${actionBtns}
          <button type="button" class="btn btn-sm btn-danger" data-delete-sid="${esc(s.session_id)}" data-engine="${esc(sEng)}" title="永久删除此磁盘 session">🗑 删除</button>
        </div>
      </div>`;
    })
    .join("");
}

// --- Chat Drawer (Talk to Zhongling) ---
async function openChatDrawer() {
  closeDetailDrawer();
  document.getElementById("drawer-backdrop").classList.remove("hidden");
  document.getElementById("chat-drawer").classList.remove("hidden");
  try {
    const data = await api("/api/chat");
    state.chatMessages = data.messages || [];
    renderChatMessages();
  } catch (_) {}
  document.getElementById("chat-input").focus();
}

function closeChatDrawer() {
  document.getElementById("chat-drawer").classList.add("hidden");
  if (document.getElementById("detail-drawer").classList.contains("hidden")) {
    document.getElementById("drawer-backdrop").classList.add("hidden");
  }
}

function renderChatMessages() {
  const box = document.getElementById("chat-messages");
  if (!state.chatMessages.length) {
    box.innerHTML = `<div class="chat-bubble assistant">你好，我是钟灵。我可以帮你看管已托管和本机未托管的全部 agy session——查列表、接管/分叉未托管会话、新建/唤醒/休眠/打断/发消息、清理无用 session，或者记下未发想法。直接吩咐就行。</div>`;
    return;
  }
  box.innerHTML = state.chatMessages
    .map((m) => {
      const acts = (m.actions || [])
        .map((a) => {
          const isErr = String(a.type || "").endsWith("_error");
          return `<div class="action-pill ${isErr ? "error" : ""}">${isErr ? "✗" : "✓"} ${esc(a.label)}${a.detail ? `：${esc(a.detail.slice(0, 70))}` : ""}</div>`;
        })
        .join("");
      const bodyHtml = m.role === "assistant"
        ? `<div class="md-body">${renderMarkdown(m.content)}</div>`
        : `<div>${renderInlineMd(m.content)}</div>`;
      return `<div class="chat-bubble ${esc(m.role)}">${bodyHtml}${acts ? `<div class="chat-actions-applied">${acts}</div>` : ""}</div>`;
    })
    .join("");
  box.scrollTop = box.scrollHeight;
}

async function sendChatMessage(text) {
  const trimmed = text.trim();
  if (!trimmed) return;
  const btn = document.getElementById("btn-chat-send");
  btn.disabled = true;
  state.chatMessages.push({ role: "user", content: trimmed, actions: [] });
  state.chatMessages.push({ role: "assistant", content: "钟灵正在思考…", actions: [] });
  renderChatMessages();
  try {
    const res = await api("/api/chat", { method: "POST", body: JSON.stringify({ message: trimmed }) });
    state.chatMessages.pop();
    state.chatMessages.push(res.message || { role: "assistant", content: res.reply, actions: res.applied_actions || [] });
    renderChatMessages();
    if ((res.applied_actions || []).length > 0) {
      try {
        state.snapshot = await api("/api/snapshot");
        renderAll();
      } catch (_) {}
    }
  } catch (err) {
    state.chatMessages.pop();
    state.chatMessages.push({ role: "assistant", content: `调用失败：${err.message}`, actions: [] });
    renderChatMessages();
  } finally {
    btn.disabled = false;
  }
}

async function runBriefing() {
  await openChatDrawer();
  state.chatMessages.push({ role: "assistant", content: "✨ 正在盘点托管工作…", actions: [] });
  renderChatMessages();
  try {
    const res = await api("/api/briefing", { method: "POST", body: JSON.stringify({}) });
    state.chatMessages.pop();
    state.chatMessages.push({ role: "assistant", content: res.reply, actions: [] });
    renderChatMessages();
  } catch (err) {
    state.chatMessages.pop();
    state.chatMessages.push({ role: "assistant", content: `巡检失败：${err.message}`, actions: [] });
    renderChatMessages();
  }
}

// --- Event Bindings ---
function bindEvents() {
  document.getElementById("btn-new-agy").addEventListener("click", () => openNewAgyModal("fresh"));
  document.getElementById("btn-empty-new").addEventListener("click", () => openNewAgyModal("fresh"));
  document.getElementById("btn-empty-adopt").addEventListener("click", () => openNewAgyModal("adopt"));
  document.getElementById("btn-new-manual").addEventListener("click", () => {
    document.getElementById("modal-new-manual").classList.remove("hidden");
    document.getElementById("mt-title").focus();
  });
  document.getElementById("btn-briefing").addEventListener("click", runBriefing);
  document.getElementById("btn-chat-briefing").addEventListener("click", runBriefing);
  document.getElementById("btn-open-chat").addEventListener("click", openChatDrawer);
  document.getElementById("btn-close-chat").addEventListener("click", closeChatDrawer);
  document.getElementById("btn-close-drawer").addEventListener("click", closeDetailDrawer);
  document.getElementById("drawer-backdrop").addEventListener("click", () => { closeDetailDrawer(); closeChatDrawer(); });

  document.getElementById("btn-sound").addEventListener("click", () => {
    state.soundEnabled = !state.soundEnabled;
    updatePrefButtons();
    if (state.soundEnabled) {
      playBellChime();
      if ("Notification" in window && Notification.permission === "default") Notification.requestPermission().catch(() => {});
    }
    api("/api/preferences", { method: "PATCH", body: JSON.stringify({ sound_enabled: state.soundEnabled }) }).catch(() => {});
  });
  document.getElementById("btn-sound").addEventListener("contextmenu", (e) => {
    e.preventDefault();
    const prev = state.soundEnabled;
    state.soundEnabled = true;
    playBellChime();
    state.soundEnabled = prev;
  });
  document.getElementById("btn-theme").addEventListener("click", () => {
    const next = (document.documentElement.getAttribute("data-theme") || "dark") === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    api("/api/preferences", { method: "PATCH", body: JSON.stringify({ theme: next }) }).catch(() => {});
  });

  // Settings modal & Agentic model picker
  const syncAgenticModel = async (val) => {
    state.agenticModel = val || "";
    const s1 = document.getElementById("chat-agentic-model");
    const s2 = document.getElementById("settings-agentic-model");
    if (s1) s1.value = state.agenticModel;
    if (s2) s2.value = state.agenticModel;
    await api("/api/preferences", { method: "PATCH", body: JSON.stringify({ agentic_model: state.agenticModel }) });
    toast(`✓ 钟灵总结/助理模型已设为：${state.agenticModel || "跟随 agy 默认"}`);
  };
  document.getElementById("chat-agentic-model").addEventListener("change", (e) => syncAgenticModel(e.target.value));
  document.getElementById("settings-agentic-model").addEventListener("change", (e) => syncAgenticModel(e.target.value));

  document.getElementById("btn-settings").addEventListener("click", async () => {
    document.getElementById("modal-settings").classList.remove("hidden");
    const stEl = document.getElementById("settings-daemon-status");
    stEl.textContent = "检查中…";
    try {
      const h = await api("/api/health");
      stEl.textContent = h.daemon_ok
        ? `🟢 在线（Daemon PID ${h.daemon?.pid} · UI PID ${h.ui_pid} · ACP ${h.daemon?.acp_alive ? "已热连" : "按需启动"}）`
        : `🔴 离线（${h.daemon_url}）`;
    } catch (err) {
      stEl.textContent = `检查失败：${err.message}`;
    }
  });

  document.getElementById("btn-stop-daemon").addEventListener("click", async () => {
    if (!confirm("确定关闭底层 Swarm Daemon？这会停止所有正在运行的托管 agy Worker。")) return;
    try {
      await api("/daemon/shutdown", { method: "POST" });
      toast("已发送关闭指令给底层 Swarm Daemon");
      document.getElementById("modal-settings").classList.add("hidden");
    } catch (err) {
      toast(`关闭失败：${err.message}`, "warn");
    }
  });

  document.getElementById("btn-reload-ui").addEventListener("click", async () => {
    const btn = document.getElementById("btn-reload-ui");
    const origText = btn.textContent;
    btn.disabled = true;
    btn.textContent = "🔄 重载中…";
    try {
      const res = await api("/api/ui/reload", { method: "POST" });
      if (state.selectedWorkId) sessionStorage.setItem("zl_reopen_work", state.selectedWorkId);
      if (res && res.reloading) {
        const oldPid = res.old_pid;
        for (let i = 0; i < 32; i++) {
          await new Promise((r) => setTimeout(r, 250));
          try {
            const h = await fetch(appUrl("/api/health"), { cache: "no-store" });
            if (h.ok) {
              const info = await h.json();
              if (!oldPid || info.ui_pid !== oldPid) {
                location.reload();
                return;
              }
            }
          } catch (_) {}
        }
      }
      location.reload();
    } catch (err) {
      toast(err.message || "重新加载失败", "warn");
      btn.disabled = false;
      btn.textContent = origText;
    }
  });

  // Filters
  document.getElementById("status-tabs").addEventListener("click", (e) => {
    const btn = e.target.closest(".tab");
    if (!btn) return;
    state.activeTab = btn.dataset.tab;
    document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t === btn));
    if (state.snapshot) renderWorkGrid(state.snapshot);
  });
  document.getElementById("project-pills").addEventListener("click", (e) => {
    const btn = e.target.closest(".proj-pill");
    if (!btn) return;
    state.selectedProject = btn.dataset.project;
    if (state.snapshot) { renderProjectPills(state.snapshot); renderWorkGrid(state.snapshot); }
  });
  document.getElementById("search-input").addEventListener("input", (e) => {
    state.search = e.target.value;
    if (state.snapshot) renderWorkGrid(state.snapshot);
  });

  // Delegated card & modal clicks
  document.body.addEventListener("click", (e) => {
    const closeModal = e.target.closest("[data-close-modal]");
    if (closeModal) {
      document.getElementById(closeModal.dataset.closeModal).classList.add("hidden");
      return;
    }
    const qWake = e.target.closest("[data-quick-wake]");
    if (qWake) {
      const wid = qWake.dataset.quickWake;
      qWake.disabled = true;
      qWake.textContent = "唤醒中…";
      api(`/api/managed/${encodeURIComponent(wid)}/wake`, { method: "POST" })
        .then(() => toast("⚡ Worker 已热唤醒"))
        .catch((err) => {
          toast(`唤醒失败: ${err.message}`, "warn");
          qWake.disabled = false;
          qWake.textContent = "⚡ 唤醒";
        });
      return;
    }
    const qDistill = e.target.closest("[data-quick-distill]");
    if (qDistill) {
      triggerDistill(qDistill.dataset.quickDistill);
      return;
    }
    const openEl = e.target.closest("[data-open-work]");
    if (openEl) {
      openWorkDrawer(openEl.dataset.openWork);
    }
  });

  // Drawer tabs & header controls
  document.getElementById("drawer-tabs").addEventListener("click", (e) => {
    const btn = e.target.closest(".dtab");
    if (btn) switchDrawerTab(btn.dataset.dtab);
  });
  document.getElementById("recap-toggle").addEventListener("click", (e) => {
    if (e.target.closest("button")) return;
    state.recapExpanded = !state.recapExpanded;
    document.getElementById("recap-expanded").classList.toggle("hidden", !state.recapExpanded);
    document.getElementById("recap-chevron").textContent = state.recapExpanded ? "收起 ▴" : "展开 ▾";
  });
  document.getElementById("btn-recap-edit").addEventListener("click", (e) => {
    e.stopPropagation();
    switchDrawerTab("memory");
    document.getElementById("mem-recap-one-line").focus();
  });
  document.getElementById("btn-recap-distill").addEventListener("click", () => {
    if (state.selectedWorkId) triggerDistill(state.selectedWorkId);
  });
  document.getElementById("btn-drawer-distill").addEventListener("click", () => {
    if (state.selectedWorkId) triggerDistill(state.selectedWorkId);
  });
  document.getElementById("btn-worker-wake").addEventListener("click", async () => {
    if (!state.selectedWorkId) return;
    const btn = document.getElementById("btn-worker-wake");
    btn.disabled = true;
    btn.textContent = "唤醒中…";
    try {
      await api(`/api/managed/${encodeURIComponent(state.selectedWorkId)}/wake`, { method: "POST" });
      toast("⚡ 已热唤醒，随时可直接对话");
    } catch (err) {
      toast(`唤醒失败: ${err.message}`, "warn");
    } finally {
      btn.disabled = false;
      btn.textContent = "⚡ 唤醒";
    }
  });
  document.getElementById("btn-worker-cancel").addEventListener("click", async () => {
    if (!state.selectedWorkId) return;
    await api(`/api/managed/${encodeURIComponent(state.selectedWorkId)}/cancel`, { method: "POST" });
    toast("⏹ 已发送打断指令");
  });
  document.getElementById("btn-worker-hibernate").addEventListener("click", async () => {
    if (!state.selectedWorkId) return;
    await api(`/api/managed/${encodeURIComponent(state.selectedWorkId)}/hibernate`, { method: "POST" });
    toast("💤 已休眠释放内存");
  });
  document.getElementById("btn-worker-remove").addEventListener("click", async () => {
    if (!state.selectedWorkId) return;
    if (!confirm("确定仅从钟灵管理列表移出？（不会删除硬盘上的原始会话记录）")) return;
    await api(`/api/managed/${encodeURIComponent(state.selectedWorkId)}`, { method: "DELETE" });
    closeDetailDrawer();
    toast("已移出钟灵管理列表");
  });

  document.getElementById("btn-worker-delete").addEventListener("click", async () => {
    if (!state.selectedWorkId) return;
    if (!confirm("确定【彻底删除】这个 session？（会永久删除磁盘上的对话记录，不可恢复）")) return;
    try {
      await api(`/api/sessions/${encodeURIComponent(state.selectedWorkId)}`, { method: "DELETE" });
      closeDetailDrawer();
      toast("🗑 已彻底删除该 session");
    } catch (err) {
      toast(`删除失败: ${err.message}`, "warn");
    }
  });

  // Memory autosave triggers
  document.getElementById("btn-save-memory").addEventListener("click", saveDrawerMemory);
  ["drawer-stage-select", "drawer-priority-select"].forEach((id) => document.getElementById(id).addEventListener("change", saveDrawerMemory));
  document.getElementById("drawer-title-input").addEventListener("blur", saveDrawerMemory);
  document.getElementById("drawer-project-input").addEventListener("blur", saveDrawerMemory);

  document.getElementById("dispatch-auto-approve").addEventListener("change", (e) => {
    if (!state.selectedWorkId) return;
    api(`/api/managed/${encodeURIComponent(state.selectedWorkId)}/memory`, {
      method: "PATCH",
      body: JSON.stringify({ auto_approve: e.target.checked }),
    }).catch(() => {});
  });
  document.getElementById("dispatch-auto-queue").addEventListener("change", (e) => {
    if (!state.selectedWorkId) return;
    api(`/api/managed/${encodeURIComponent(state.selectedWorkId)}/memory`, {
      method: "PATCH",
      body: JSON.stringify({ auto_queue_ideas: e.target.checked }),
    }).catch(() => {});
  });

  // Copy code block or full message
  document.getElementById("session-messages").addEventListener("click", async (e) => {
    const codeBtn = e.target.closest("[data-copy-code]");
    if (codeBtn) {
      const el = document.querySelector(`[data-code-block="${codeBtn.dataset.copyCode}"]`);
      if (el) { await navigator.clipboard.writeText(el.textContent || ""); toast("📋 代码已复制"); }
      return;
    }
    const msgBtn = e.target.closest("[data-copy-msg]");
    if (msgBtn && state.sessionDetail) {
      const m = state.sessionDetail.messages.find((x) => x.id === msgBtn.dataset.copyMsg);
      if (m) { await navigator.clipboard.writeText(m.text || ""); toast("📋 回复已复制"); }
    }
  });

  // Permission approval buttons
  document.getElementById("pending-permission-box").addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-perm-id]");
    if (!btn || !state.selectedWorkId) return;
    await api(`/api/managed/${encodeURIComponent(state.selectedWorkId)}/permission`, {
      method: "POST",
      body: JSON.stringify({ perm_id: btn.dataset.permId, option_id: btn.dataset.optId }),
    });
    toast("✓ 已回应权限请求");
  });

  // Paste image (Ctrl+V), drag-drop image, and image picker button
  document.getElementById("dispatch-prompt").addEventListener("paste", (e) => {
    const items = Array.from(e.clipboardData?.items || []);
    const imgFiles = items.filter((it) => it.kind === "file" && it.type.startsWith("image/")).map((it) => it.getAsFile()).filter(Boolean);
    if (imgFiles.length) {
      e.preventDefault();
      addImageFiles(imgFiles);
      toast(`🖼️ 已粘贴 ${imgFiles.length} 张图片`);
    }
  });

  const composerEl = document.getElementById("reply-composer");
  composerEl.addEventListener("dragover", (e) => {
    if (Array.from(e.dataTransfer?.types || []).includes("Files")) {
      e.preventDefault();
      composerEl.classList.add("drag-over");
    }
  });
  composerEl.addEventListener("dragleave", () => composerEl.classList.remove("drag-over"));
  composerEl.addEventListener("drop", (e) => {
    e.preventDefault();
    composerEl.classList.remove("drag-over");
    if (e.dataTransfer?.files?.length) {
      addImageFiles(e.dataTransfer.files);
    }
  });

  document.getElementById("btn-pick-images").addEventListener("click", () => {
    document.getElementById("dispatch-image-input").click();
  });
  document.getElementById("dispatch-image-input").addEventListener("change", (e) => {
    if (e.target.files?.length) {
      addImageFiles(e.target.files);
      e.target.value = "";
    }
  });
  document.getElementById("composer-images-bar").addEventListener("click", (e) => {
    const rm = e.target.closest("[data-remove-img]");
    if (!rm) return;
    state.pendingImages = state.pendingImages.filter((i) => i.id !== rm.dataset.removeImg);
    renderPendingImages();
  });

  // Composer: Enter sends on desktop (Shift+Enter newline); on touchscreens Enter inserts newline (tap 发送)
  const isTouchDevice = () => window.matchMedia && window.matchMedia("(pointer: coarse)").matches;
  document.getElementById("dispatch-prompt").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229 && !isTouchDevice()) {
      e.preventDefault();
      document.getElementById("btn-send-now").click();
    }
  });

  document.getElementById("btn-send-now").addEventListener("click", async () => {
    if (!state.selectedWorkId || state.sendingNow) return;
    const box = document.getElementById("dispatch-prompt");
    const btn = document.getElementById("btn-send-now");
    const prompt = box.value.trim();
    const attached = state.pendingImages.slice();
    if (!prompt && !attached.length) return;

    state.sendingNow = true;
    btn.disabled = true;
    btn.textContent = "发送中…";

    // Optimistic 0ms render of user bubble (with thumbnails!) + thinking placeholder
    state.showOlderTurns = false;
    const wid = state.selectedWorkId;
    if (state.sessionDetail) {
      state.sessionDetail.messages.push({
        id: `opt-u-${Date.now()}`,
        role: "user",
        text: prompt,
        images: attached.map((img) => ({ dataUrl: img.dataUrl, mime_type: img.mime_type, name: img.name })),
        created_at: new Date().toISOString(),
      });
      state.sessionDetail.messages.push({ id: `opt-a-${Date.now()}`, role: "assistant", text: "", created_at: new Date().toISOString(), streaming: true });
      renderSessionMessages(state.sessionDetail.messages, true);
    }
    box.value = "";
    state.pendingImages = [];
    renderPendingImages();

    try {
      await api(`/api/managed/${encodeURIComponent(wid)}/send`, {
        method: "POST",
        body: JSON.stringify({
          prompt,
          images: attached.map((img) => ({ mime_type: img.mime_type, data: img.base64, name: img.name })),
          model: document.getElementById("dispatch-model").value || null,
          mode: document.getElementById("dispatch-mode").value,
          auto_approve: document.getElementById("dispatch-auto-approve").checked,
          idea_id: state.pendingIdeaIdToSend,
        }),
      });
      state.pendingIdeaIdToSend = null;
    } catch (err) {
      box.value = prompt;
      state.pendingImages = attached;
      renderPendingImages();
      toast(`发送失败: ${err.message}`, "warn");
      fetchSessionMessages(wid, true);
    } finally {
      state.sendingNow = false;
      btn.disabled = false;
      btn.textContent = "🚀 发送";
    }
  });

  document.getElementById("btn-save-as-idea").addEventListener("click", async () => {
    if (!state.selectedWorkId) return;
    const box = document.getElementById("dispatch-prompt");
    const text = box.value.trim();
    if (!text) return;
    await api(`/api/managed/${encodeURIComponent(state.selectedWorkId)}/ideas`, {
      method: "POST",
      body: JSON.stringify({ text, status: "draft" }),
    });
    box.value = "";
    toast("💡 已存为未发想法");
  });

  // Ideas clicks
  document.getElementById("composer-ideas-bar").addEventListener("click", (e) => {
    const chip = e.target.closest("[data-idea-fill]");
    if (!chip || !state.selectedWorkId) return;
    const idea = getItemById(state.selectedWorkId)?.memory?.ideas?.find((i) => i.id === chip.dataset.ideaFill);
    if (idea) {
      state.pendingIdeaIdToSend = idea.id;
      const box = document.getElementById("dispatch-prompt");
      box.value = idea.text;
      box.focus();
    }
  });

  document.getElementById("idea-add-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.selectedWorkId) return;
    const input = document.getElementById("idea-add-input");
    const text = input.value.trim();
    if (!text) return;
    input.value = "";
    await api(`/api/managed/${encodeURIComponent(state.selectedWorkId)}/ideas`, {
      method: "POST",
      body: JSON.stringify({ text, status: "draft" }),
    });
    toast("💡 已记下未发想法");
  });

  document.getElementById("idea-list").addEventListener("click", async (e) => {
    if (!state.selectedWorkId) return;
    const item = getItemById(state.selectedWorkId);
    if (!item) return;

    const fillBtn = e.target.closest("[data-idea-fill]");
    if (fillBtn) {
      const idea = item.memory.ideas.find((i) => i.id === fillBtn.dataset.ideaFill);
      if (idea) {
        state.pendingIdeaIdToSend = idea.id;
        document.getElementById("dispatch-prompt").value = idea.text;
        switchDrawerTab("session");
        document.getElementById("dispatch-prompt").focus();
      }
      return;
    }
    const readyBtn = e.target.closest("[data-idea-ready]");
    if (readyBtn) {
      await api(`/api/managed/${encodeURIComponent(state.selectedWorkId)}/ideas/${readyBtn.dataset.ideaReady}`, {
        method: "PATCH",
        body: JSON.stringify({ status: "ready" }),
      });
      return;
    }
    const copyBtn = e.target.closest("[data-idea-copy]");
    if (copyBtn) {
      const idea = item.memory.ideas.find((i) => i.id === copyBtn.dataset.ideaCopy);
      if (idea) { await navigator.clipboard.writeText(idea.text); toast("📋 已复制"); }
      return;
    }
    const delBtn = e.target.closest("[data-idea-del]");
    if (delBtn) {
      await api(`/api/managed/${encodeURIComponent(state.selectedWorkId)}/ideas/${delBtn.dataset.ideaDel}`, { method: "DELETE" });
    }
  });

  // New agy modal events
  document.getElementById("new-agy-tabs").addEventListener("click", (e) => {
    const btn = e.target.closest(".mtab");
    if (btn) switchNewAgyTab(btn.dataset.mtab);
  });

  document.getElementById("btn-toggle-dir-browser").addEventListener("click", () => {
    const b = document.getElementById("dir-browser");
    const willShow = b.classList.contains("hidden");
    b.classList.toggle("hidden", !willShow);
    if (willShow) loadDirBrowser(document.getElementById("fresh-cwd").value.trim());
  });
  document.getElementById("btn-dir-up").addEventListener("click", (e) => {
    loadDirBrowser(e.currentTarget.dataset.parent || "");
  });
  document.getElementById("dir-browser").addEventListener("click", (e) => {
    const pick = e.target.closest("[data-pick-cwd]");
    if (pick) {
      document.getElementById("fresh-cwd").value = pick.dataset.pickCwd;
      loadDirBrowser(pick.dataset.pickCwd);
      return;
    }
    const browse = e.target.closest("[data-browse-dir]");
    if (browse) {
      document.getElementById("fresh-cwd").value = browse.dataset.browseDir;
      loadDirBrowser(browse.dataset.browseDir);
    }
  });

  document.getElementById("fresh-engine-group").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-engine]");
    if (!btn) return;
    const eng = btn.dataset.engine;
    document.getElementById("fresh-engine").value = eng;
    document.querySelectorAll("#fresh-engine-group .engine-opt").forEach((b) => b.classList.toggle("active", b === btn));
    syncEngineDropdowns("fresh-model", "fresh-mode", eng, "", "auto");
  });

  document.getElementById("adopt-engine-filter")?.addEventListener("change", renderDiscoveredSessions);

  document.getElementById("form-fresh-agy").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = document.getElementById("btn-submit-fresh");
    btn.disabled = true;
    btn.textContent = "启动中…";
    try {
      const rec = await api("/api/managed/new", {
        method: "POST",
        body: JSON.stringify({
          engine: document.getElementById("fresh-engine").value || "agy",
          cwd: document.getElementById("fresh-cwd").value.trim(),
          title: document.getElementById("fresh-title").value.trim(),
          project: document.getElementById("fresh-project").value.trim(),
          model: document.getElementById("fresh-model").value || null,
          mode: document.getElementById("fresh-mode").value,
          prompt: document.getElementById("fresh-prompt").value.trim() || null,
          auto_approve: true,
        }),
      });
      document.getElementById("modal-new-agy").classList.add("hidden");
      e.target.reset();
      state.snapshot = await api("/api/snapshot");
      renderAll();
      openWorkDrawer(rec.work_id);
      toast("🐝 全新 agy 已启动并打开");
    } catch (err) {
      toast(`创建失败: ${err.message}`, "warn");
    } finally {
      btn.disabled = false;
      btn.textContent = "🚀 创建并打开";
    }
  });

  document.getElementById("adopt-search").addEventListener("input", renderDiscoveredSessions);
  document.getElementById("btn-reload-discover").addEventListener("click", loadDiscoveredSessions);
  document.getElementById("discover-list").addEventListener("click", async (e) => {
    const pvBtn = e.target.closest("[data-preview-sid]");
    if (pvBtn) {
      const sid = pvBtn.dataset.previewSid;
      const sEng = pvBtn.dataset.engine || "";
      const modal = document.getElementById("modal-session-preview");
      const titleEl = document.getElementById("preview-modal-title");
      const metaEl = document.getElementById("preview-modal-meta");
      const box = document.getElementById("preview-modal-messages");
      titleEl.textContent = `👁 正在加载 ${sid.slice(0, 8)}…`;
      metaEl.innerHTML = "";
      box.innerHTML = `<div class="muted-sm">正在只读读取会话记录…</div>`;
      modal.classList.remove("hidden");
      try {
        const pv = await api(`/api/sessions/${encodeURIComponent(sid)}/preview?engine=${encodeURIComponent(sEng)}&limit=30`);
        titleEl.textContent = `👁 ${pv.title || sid.slice(0, 8)}`;
        metaEl.innerHTML = `
          ${pv.engine === "codex" ? `<span class="tag-chip engine-codex">⚡ Codex</span>` : `<span class="tag-chip engine-agy">🐝 agy</span>`}
          ${pv.is_subagent ? `<span class="tag-chip">🤖 子Agent</span>` : ""}
          <span class="tag-chip">${esc(pv.project || "未归类")}</span>
          ${pv.cwd ? `<span class="tag-chip mono">${esc(pv.cwd)}</span>` : ""}
          <span class="tag-chip">${pv.message_count || 0} 条消息</span>
          <span class="tag-chip mono">${esc(sid.slice(0, 12))}</span>
        `;
        const msgs = pv.messages || [];
        box.innerHTML = msgs.length
          ? msgs.map((m) => renderSingleMessageHtml(m)).join("")
          : `<div class="empty-state">该会话暂无可展示的文本消息。</div>`;
      } catch (err) {
        titleEl.textContent = "👁 预览失败";
        box.innerHTML = `<div class="msg-bubble-error">${esc(err.message)}</div>`;
      }
      return;
    }

    const delBtn = e.target.closest("[data-delete-sid]");
    if (delBtn) {
      const sid = delBtn.dataset.deleteSid;
      if (delBtn.dataset.confirming !== "1") {
        delBtn.dataset.confirming = "1";
        delBtn.textContent = "确认删除?";
        setTimeout(() => {
          if (delBtn.isConnected && delBtn.dataset.confirming === "1") {
            delBtn.dataset.confirming = "0";
            delBtn.textContent = "🗑 删除";
          }
        }, 3500);
        return;
      }
      delBtn.disabled = true;
      delBtn.textContent = "删除中…";
      try {
        const sEng = delBtn.dataset.engine || "agy";
        await api(`/api/sessions/${encodeURIComponent(sid)}?engine=${encodeURIComponent(sEng)}`, { method: "DELETE" });
        state.discoveredSessions = state.discoveredSessions.filter((s) => s.session_id !== sid);
        renderDiscoveredSessions();
        toast("🗑 已永久删除该 session");
      } catch (err) {
        toast(`删除失败: ${err.message}`, "warn");
        delBtn.disabled = false;
        delBtn.dataset.confirming = "0";
        delBtn.textContent = "🗑 删除";
      }
      return;
    }

    const openBtn = e.target.closest("[data-open-managed]");
    if (openBtn) {
      document.getElementById("modal-new-agy").classList.add("hidden");
      openWorkDrawer(openBtn.dataset.openManaged);
      return;
    }
    const forkBtn = e.target.closest("[data-fork-sid]");
    if (forkBtn) {
      const sid = forkBtn.dataset.forkSid;
      const meta = state.discoveredSessions.find((s) => s.session_id === sid);
      forkBtn.disabled = true;
      forkBtn.textContent = "Fork中…";
      try {
        const rec = await api("/api/managed/fork", {
          method: "POST",
          body: JSON.stringify({
            session_id: sid,
            engine: forkBtn.dataset.engine || meta?.engine || "agy",
            cwd: meta?.cwd || "",
            title: meta?.title || "",
            project: meta?.project || "",
            auto_approve: true,
          }),
        });
        document.getElementById("modal-new-agy").classList.add("hidden");
        state.snapshot = await api("/api/snapshot");
        renderAll();
        openWorkDrawer(rec.work_id);
        toast("🔀 已 Fork 独立副本并打开（原终端不受影响）");
      } catch (err) {
        toast(`Fork 失败: ${err.message}`, "warn");
        forkBtn.disabled = false;
        forkBtn.textContent = "🔀 Fork";
      }
      return;
    }

    const adoptBtn = e.target.closest("[data-adopt-sid]");
    if (!adoptBtn) return;
    const sid = adoptBtn.dataset.adoptSid;
    const releasePid = adoptBtn.dataset.releasePid ? Number(adoptBtn.dataset.releasePid) : null;
    if (adoptBtn.dataset.forceConfirm === "1" && adoptBtn.dataset.confirmed !== "1") {
      adoptBtn.dataset.confirmed = "1";
      adoptBtn.textContent = "确认关终端?";
      setTimeout(() => {
        if (adoptBtn.isConnected && adoptBtn.dataset.confirmed === "1") {
          adoptBtn.dataset.confirmed = "0";
          adoptBtn.textContent = "强制接管";
        }
      }, 3500);
      return;
    }
    const meta = state.discoveredSessions.find((s) => s.session_id === sid);
    adoptBtn.disabled = true;
    adoptBtn.textContent = releasePid ? "关终端并接入…" : "接入中…";
    try {
      const rec = await api("/api/managed/adopt", {
        method: "POST",
        body: JSON.stringify({
          session_id: sid,
          engine: adoptBtn.dataset.engine || meta?.engine || "agy",
          cwd: meta?.cwd || "",
          title: meta?.title || "",
          project: meta?.project || "",
          auto_approve: true,
          release_pid: releasePid,
        }),
      });
      document.getElementById("modal-new-agy").classList.add("hidden");
      state.snapshot = await api("/api/snapshot");
      renderAll();
      openWorkDrawer(rec.work_id);
      toast(releasePid ? `🐝 已关闭旧终端 PID ${releasePid} 并接入钟灵` : "🐝 已接入钟灵管理并打开对话");
    } catch (err) {
      toast(`接入失败: ${err.message}`, "warn");
      adoptBtn.disabled = false;
      adoptBtn.textContent = releasePid ? "🐝 关旧终端接管" : "接入继续";
    }
  });

  // Manual task modal
  document.getElementById("form-new-manual").addEventListener("submit", async (e) => {
    e.preventDefault();
    const rec = await api("/api/manual-tasks", {
      method: "POST",
      body: JSON.stringify({
        title: document.getElementById("mt-title").value.trim(),
        project: document.getElementById("mt-project").value.trim() || "个人计划",
        priority: document.getElementById("mt-priority").value,
        current_status_note: document.getElementById("mt-note").value.trim(),
        first_idea: document.getElementById("mt-idea").value.trim(),
      }),
    });
    document.getElementById("modal-new-manual").classList.add("hidden");
    e.target.reset();
    state.snapshot = await api("/api/snapshot");
    renderAll();
    openWorkDrawer(rec.work_id);
  });

  // Zhongling assistant chat
  document.getElementById("chat-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const input = document.getElementById("chat-input");
    const msg = input.value;
    input.value = "";
    sendChatMessage(msg);
  });
  document.getElementById("chat-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229 && !isTouchDevice()) {
      e.preventDefault();
      document.getElementById("chat-form").requestSubmit();
    }
  });
  document.getElementById("btn-clear-chat").addEventListener("click", async () => {
    await api("/api/chat", { method: "DELETE" });
    state.chatMessages = [];
    renderChatMessages();
  });

  // Mobile bottom navigation dock
  const setMobileNavActive = (id) => {
    document.querySelectorAll(".mnav-btn").forEach((b) => b.classList.toggle("active", b.id === id));
  };
  document.getElementById("mnav-board").addEventListener("click", () => {
    closeDetailDrawer();
    closeChatDrawer();
    state.activeTab = "active";
    document.querySelectorAll("#status-tabs .tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === "active"));
    setMobileNavActive("mnav-board");
    renderAll();
    window.scrollTo({ top: 0, behavior: "smooth" });
  });
  document.getElementById("mnav-attn").addEventListener("click", () => {
    closeDetailDrawer();
    closeChatDrawer();
    state.activeTab = "attention";
    document.querySelectorAll("#status-tabs .tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === "attention"));
    setMobileNavActive("mnav-attn");
    renderAll();
    window.scrollTo({ top: 0, behavior: "smooth" });
  });
  document.getElementById("mnav-new").addEventListener("click", () => openNewAgyModal("fresh"));
  document.getElementById("mnav-chat").addEventListener("click", () => {
    setMobileNavActive("mnav-chat");
    openChatDrawer();
  });
  document.getElementById("mnav-brief").addEventListener("click", () => {
    setMobileNavActive("mnav-chat");
    runBriefing();
  });

  // Remote logout button (visible only when accessed via public Relay)
  document.getElementById("btn-logout-remote").addEventListener("click", async () => {
    try { await fetch(appUrl("/api/auth/logout"), { method: "POST" }); } catch (_) {}
    location.href = appUrl("login");
  });

  // Left full-body mascot interactions
  document.getElementById("mascot-stage").addEventListener("click", openChatDrawer);
  document.getElementById("mascot-speech").addEventListener("click", openChatDrawer);
  document.getElementById("btn-toggle-mascot").addEventListener("click", () => applyMascotCollapsed(true));
  document.getElementById("btn-expand-mascot").addEventListener("click", () => applyMascotCollapsed(false));

  // Global local file link interceptor (browsers block file:/// links on http:// pages)
  document.addEventListener("click", async (e) => {
    const link = e.target.closest("a.md-local-link, a[href^='file:']");
    if (!link) return;
    e.preventDefault();
    e.stopPropagation();
    const localUrl = link.dataset.localUrl || link.getAttribute("href") || "";
    if (!localUrl) return;
    try {
      const res = await api("/api/local/open", {
        method: "POST",
        body: JSON.stringify({ url: localUrl, reveal: Boolean(e.shiftKey || e.altKey) }),
      });
      const loc = res.line ? `${res.name}:${res.line}` : res.name;
      if (res.action === "remote_copy") {
        try { await navigator.clipboard.writeText(res.path || localUrl); } catch (_) {}
        toast(`📋 远程模式：已复制文件路径 ${res.name}`);
      } else if (res.action === "browser") {
        toast(`🌐 已在浏览器新标签页打开 ${res.name}`);
      } else if (res.action === "vscode") {
        toast(`📂 已在 VS Code 打开 ${loc}`);
      } else if (res.action === "explorer") {
        toast(`📂 已在资源管理器定位 ${res.name}`);
      } else {
        toast(`📂 已打开 ${loc}`);
      }
    } catch (err) {
      toast(`无法打开本地链接：${err.message}`, "warn");
    }
  });

  // Shortcuts
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openChatDrawer(); }
    else if (e.key === "Escape") {
      closeDetailDrawer();
      closeChatDrawer();
      document.querySelectorAll(".modal-backdrop").forEach((m) => m.classList.add("hidden"));
    } else if (e.key === "/" && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) {
      e.preventDefault();
      document.getElementById("search-input")?.focus();
    }
  });
}

function updatePrefButtons() {
  const sBtn = document.getElementById("btn-sound");
  sBtn.textContent = state.soundEnabled ? "🔔" : "🔕";
  sBtn.classList.toggle("btn-muted-off", !state.soundEnabled);
}

function connectSSE() {
  const dot = document.getElementById("conn-dot");
  const es = new EventSource(appUrl("/api/events"));
  es.addEventListener("snapshot", (ev) => {
    dot.classList.add("online");
    try {
      const snap = JSON.parse(ev.data);
      if (!state.snapshot) {
        for (const al of snap.recent_alerts || []) state.seenAlertIds.add(al.id);
      }
      state.snapshot = snap;
      renderAll();
    } catch (_) {}
  });
  es.addEventListener("daemon_status", (ev) => {
    try {
      const st = JSON.parse(ev.data);
      if (st.alive === false) {
        dot.classList.remove("online");
        document.getElementById("last-sync-text").textContent = st.remote_offline
          ? `🌐 家里主机（${st.node_id || ""}）桥接未在线，等待重连…`
          : "底层 Swarm Daemon 连接断开，重连中…";
      }
    } catch (_) {}
  });
  es.onerror = () => dot.classList.remove("online");
}

async function init() {
  bindEvents();
  try {
    if (localStorage.getItem("zl_mascot_collapsed") === "1") {
      applyMascotCollapsed(true);
    }
  } catch (_) {}
  try {
    const h = await api("/api/health");
    if (h && h.remote_mode) {
      document.getElementById("btn-logout-remote")?.classList.remove("hidden");
      if (h.node_online === false) {
        document.getElementById("last-sync-text").textContent = `🌐 家里主机（${h.node_id || ""}）桥接未在线，等待重连…`;
      }
    }
  } catch (_) {}
  try {
    const prefs = await api("/api/preferences");
    if (typeof prefs.sound_enabled === "boolean") state.soundEnabled = prefs.sound_enabled;
    if (prefs.theme) document.documentElement.setAttribute("data-theme", prefs.theme);
    if (typeof prefs.agentic_model === "string") {
      state.agenticModel = prefs.agentic_model;
      document.getElementById("chat-agentic-model").value = state.agenticModel;
      document.getElementById("settings-agentic-model").value = state.agenticModel;
    }
    updatePrefButtons();
  } catch (_) {}

  try {
    state.snapshot = await api("/api/snapshot");
    for (const al of state.snapshot.recent_alerts || []) state.seenAlertIds.add(al.id);
    renderAll();
    // Restore open drawer seamlessly after a hot-reload!
    const reopen = sessionStorage.getItem("zl_reopen_work");
    if (reopen) {
      sessionStorage.removeItem("zl_reopen_work");
      if (getItemById(reopen)) openWorkDrawer(reopen);
    }
  } catch (err) {
    toast(`初始化失败: ${err.message}`, "warn");
  }
  connectSSE();
}

window.addEventListener("error", (ev) => {
  try { toast(`前端异常: ${ev.message}`, "warn"); } catch (_) {}
});

init();
