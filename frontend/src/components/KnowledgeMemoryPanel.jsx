import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Icon } from "./Icons";
import { api, fmtRelative } from "../api";
import { useI18n } from "../i18n";
import { renderMarkdown } from "../markdown";

const SOURCE_LABELS = {
  assistant_chat: ["主助理聊天", "Assistant Chat"],
  a2a_mail: ["A2A 站内信", "A2A Mail"],
  sessions_and_handoffs: ["会话进度与交接", "Sessions & Handoffs"],
  plugin_events: ["插件投递事件", "Plugin Events"],
};

function scopeLabel(scope, tr) {
  const s = String(scope || "assistant_only");
  if (s === "assistant_only") return tr("仅主助理", "Assistant Only");
  if (s === "routines_read") return tr("助理 + 例程", "Assistant + Routines");
  if (s === "workers_read") return tr("Worker 可读", "Workers Readable");
  if (s.startsWith("project:")) return `${tr("项目", "Project")}: ${s.slice(8)}`;
  return s;
}

export function KnowledgeMemoryPanel({ active }) {
  const { tr } = useI18n();
  const [snap, setSnap] = useState(null);
  const [loading, setLoading] = useState(false);
  const [selectedPath, setSelectedPath] = useState("people.md");
  const [pageData, setPageData] = useState(null);
  const [pageLoading, setPageLoading] = useState(false);
  const [editing, setEditing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState({ text: "", kind: "" });

  // Editor drafts
  const [draftTitle, setDraftTitle] = useState("");
  const [draftSummary, setDraftSummary] = useState("");
  const [draftTags, setDraftTags] = useState("");
  const [draftBody, setDraftBody] = useState("");
  const [draftScope, setDraftScope] = useState("assistant_only");
  const [customProjectScope, setCustomProjectScope] = useState("");

  // Search state
  const [searchQ, setSearchQ] = useState("");
  const [includeArchive, setIncludeArchive] = useState(false);
  const [searchResults, setSearchResults] = useState(null);

  // New page modal-inline state
  const [creating, setCreating] = useState(false);
  const [newPath, setNewPath] = useState("");
  const [newTitle, setNewTitle] = useState("");
  const [newSummary, setNewSummary] = useState("");

  // Sources / Runs collapsible section
  const [showMetaDrawer, setShowMetaDrawer] = useState(false);

  const pollTimerRef = useRef(null);

  const flash = useCallback((text, kind = "ok") => {
    setNotice({ text, kind });
    setTimeout(() => {
      setNotice((prev) => (prev.text === text ? { text: "", kind: "" } : prev));
    }, 3500);
  }, []);

  const fetchSnapshot = useCallback(async (quiet = false) => {
    if (!quiet) setLoading(true);
    try {
      const data = await api("/api/memory");
      setSnap(data);
      return data;
    } catch (err) {
      if (!quiet) flash(err?.message || tr("读取个人档案失败", "Failed to load memory"), "error");
      return null;
    } finally {
      if (!quiet) setLoading(false);
    }
  }, [flash, tr]);

  const fetchPage = useCallback(async (path) => {
    if (!path) {
      setPageData(null);
      return;
    }
    setPageLoading(true);
    try {
      const res = await api(`/api/memory/page?path=${encodeURIComponent(path)}`);
      const p = res?.page || null;
      setPageData(p);
      if (p) {
        setDraftTitle(p.title || "");
        setDraftSummary(p.summary || "");
        setDraftTags((p.tags || []).join(", "));
        setDraftBody(p.body || "");
        const sc = p.scope || "assistant_only";
        if (sc.startsWith("project:")) {
          setDraftScope("project:");
          setCustomProjectScope(sc.slice(8));
        } else {
          setDraftScope(sc);
          setCustomProjectScope("");
        }
      }
    } catch (_) {
      setPageData(null);
    } finally {
      setPageLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!active) return;
    fetchSnapshot(false).then((data) => {
      const pages = data?.pages || [];
      if (pages.length && !pages.some((p) => p.path === selectedPath)) {
        setSelectedPath(pages[0].path);
      }
    });
  }, [active]);

  useEffect(() => {
    if (!active || !selectedPath) return;
    setEditing(false);
    fetchPage(selectedPath);
  }, [active, selectedPath, fetchPage]);

  // Poll while hydrating in background
  useEffect(() => {
    if (pollTimerRef.current) {
      clearInterval(pollTimerRef.current);
      pollTimerRef.current = null;
    }
    if (!active || !snap?.hydrating) return;
    pollTimerRef.current = setInterval(async () => {
      const next = await fetchSnapshot(true);
      if (next && !next.hydrating) {
        clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
        if (selectedPath) fetchPage(selectedPath);
        if (next.last_error) {
          flash(next.last_error, "error");
        } else if (next.last_run_summary) {
          flash(next.last_run_summary, "ok");
        }
      }
    }, 2000);
    return () => {
      if (pollTimerRef.current) clearInterval(pollTimerRef.current);
    };
  }, [active, snap?.hydrating, fetchSnapshot, fetchPage, selectedPath, flash]);

  // Debounced local 0-token search
  useEffect(() => {
    const q = searchQ.trim();
    if (!q) {
      setSearchResults(null);
      return;
    }
    const t = setTimeout(async () => {
      try {
        const res = await api(
          `/api/memory/search?q=${encodeURIComponent(q)}&archive=${includeArchive ? "1" : "0"}&limit=12`
        );
        setSearchResults(res?.results || []);
      } catch (_) {
        setSearchResults([]);
      }
    }, 180);
    return () => clearTimeout(t);
  }, [searchQ, includeArchive]);

  const pages = snap?.pages || [];
  const groupedPages = useMemo(() => {
    const groups = new Map();
    for (const p of pages) {
      const branch = p.branch || "general";
      if (!groups.has(branch)) groups.set(branch, []);
      groups.get(branch).push(p);
    }
    return Array.from(groups.entries());
  }, [pages]);

  const effectiveScopeValue = () => {
    if (draftScope === "project:") {
      const slug = customProjectScope.trim();
      return slug ? `project:${slug}` : "assistant_only";
    }
    return draftScope;
  };

  const handleSavePage = async () => {
    if (!pageData || saving) return;
    setSaving(true);
    try {
      const tags = draftTags
        .split(/[,，]/)
        .map((x) => x.trim())
        .filter(Boolean);
      const res = await api("/api/memory/page", {
        method: "PUT",
        body: JSON.stringify({
          path: pageData.path,
          title: draftTitle.trim() || pageData.title,
          summary: draftSummary.trim(),
          scope: effectiveScopeValue(),
          tags,
          body: draftBody,
        }),
      });
      setPageData(res.page);
      if (res.memory) setSnap(res.memory);
      setEditing(false);
      flash(tr("已保存并同步目录", "Saved and synced index"), "ok");
    } catch (err) {
      flash(err?.message || tr("保存失败", "Save failed"), "error");
    } finally {
      setSaving(false);
    }
  };

  const handleQuickPatchPage = async (patch) => {
    if (!pageData) return;
    try {
      const res = await api("/api/memory/page", {
        method: "PUT",
        body: JSON.stringify({ path: pageData.path, ...patch }),
      });
      setPageData(res.page);
      if (res.memory) setSnap(res.memory);
    } catch (err) {
      flash(err?.message || tr("更新失败", "Update failed"), "error");
    }
  };

  const handleArchivePage = async () => {
    if (!pageData) return;
    try {
      const res = await api("/api/memory/page/archive", {
        method: "POST",
        body: JSON.stringify({ path: pageData.path, reason: "manual archive" }),
      });
      if (res.memory) {
        setSnap(res.memory);
        const remaining = res.memory.pages || [];
        setSelectedPath(remaining[0]?.path || "");
      }
      flash(tr(`已归档 ${pageData.path}`, `Archived ${pageData.path}`), "ok");
    } catch (err) {
      flash(err?.message || tr("归档失败", "Archive failed"), "error");
    }
  };

  const handleCreatePage = async (e) => {
    e.preventDefault();
    const rawP = newPath.trim();
    if (!rawP) return;
    try {
      const res = await api("/api/memory/page", {
        method: "PUT",
        body: JSON.stringify({
          path: rawP,
          title: newTitle.trim() || undefined,
          summary: newSummary.trim(),
          body: "",
        }),
      });
      if (res.memory) setSnap(res.memory);
      setCreating(false);
      setNewPath("");
      setNewTitle("");
      setNewSummary("");
      setSelectedPath(res.page.path);
      setEditing(true);
      flash(tr(`已创建 ${res.page.path}`, `Created ${res.page.path}`), "ok");
    } catch (err) {
      flash(err?.message || tr("创建失败", "Create failed"), "error");
    }
  };

  const handleHydrate = async (force = false) => {
    try {
      const res = await api("/api/memory/hydrate", {
        method: "POST",
        body: JSON.stringify({ force, sync: false }),
      });
      if (res?.busy) {
        flash(res.detail || tr("正在整理中…", "Hydration already running…"), "ok");
      } else {
        setSnap((prev) => (prev ? { ...prev, hydrating: true } : prev));
        flash(
          force
            ? tr("已启动全量重整，完成后自动刷新…", "Started full re-hydration…")
            : tr("已启动整页刷新整理（无变化将 0 消耗跳过）…", "Started memory refresh ($0 if unchanged)…"),
          "ok"
        );
      }
    } catch (err) {
      flash(err?.message || tr("启动整理失败", "Failed to start hydration"), "error");
    }
  };

  const handleToggleSource = async (srcKey, enabled) => {
    try {
      const next = await api("/api/memory/config", {
        method: "PATCH",
        body: JSON.stringify({ sources: { [srcKey]: enabled } }),
      });
      setSnap(next);
    } catch (err) {
      flash(err?.message || tr("保存配置失败", "Failed to update config"), "error");
    }
  };

  const handleRestoreSnapshot = async (snapId) => {
    if (!snapId) return;
    try {
      const res = await api(`/api/memory/snapshots/${encodeURIComponent(snapId)}/restore`, {
        method: "POST",
      });
      if (res.memory) {
        setSnap(res.memory);
        if (selectedPath) fetchPage(selectedPath);
      }
      flash(tr("已回滚到选定快照", "Restored snapshot"), "ok");
    } catch (err) {
      flash(err?.message || tr("回滚失败", "Restore failed"), "error");
    }
  };

  const renderedHtml = useMemo(() => {
    if (!pageData?.body) return "";
    try {
      return renderMarkdown(pageData.body);
    } catch (_) {
      return pageData.body;
    }
  }, [pageData?.body]);

  const hydrating = Boolean(snap?.hydrating);
  const sourcesCfg = snap?.config?.sources || {};
  const snapshots = snap?.snapshots || [];
  const runs = snap?.runs || [];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10, minHeight: 0, flex: 1 }}>
      {/* Metrics & Action Toolbar */}
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 8,
          flexWrap: "wrap",
          padding: "8px 14px",
          borderBottom: "1px solid var(--border)",
          background: "var(--bg-subtle)",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", fontSize: 12 }}>
          <span className="tag-chip">
            {tr(`活跃 ${snap?.enabled_count ?? 0}/${snap?.page_count ?? 0} 页`, `${snap?.enabled_count ?? 0}/${snap?.page_count ?? 0} active`)}
          </span>
          {(snap?.archived_count || 0) > 0 && (
            <span className="tag-chip">
              {tr(`归档 ${snap.archived_count}`, `${snap.archived_count} archived`)}
            </span>
          )}
          <span style={{ color: "var(--text-muted)" }}>
            {snap?.last_hydrated_at
              ? `${tr("上次整理", "Last run")} ${fmtRelative(snap.last_hydrated_at)}`
              : tr("尚未整理过", "Not hydrated yet")}
          </span>
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
          <button
            type="button"
            className="btn btn-xs btn-ghost"
            onClick={() => setShowMetaDrawer((v) => !v)}
          >
            <Icon name="settings" size={13} /> {tr("数据源与记录", "Sources & Runs")}
          </button>
          {snapshots.length > 0 && (
            <select
              className="btn btn-xs btn-ghost"
              value=""
              onChange={(e) => {
                if (e.target.value) handleRestoreSnapshot(e.target.value);
              }}
              style={{ maxWidth: 138 }}
              title={tr("一键回滚到之前的快照", "Restore an earlier memory snapshot")}
            >
              <option value="">{tr("快照回滚…", "Snapshots…")}</option>
              {snapshots.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.reason || s.id} ({s.created_at ? fmtRelative(s.created_at) : ""})
                </option>
              ))}
            </select>
          )}
          <button
            type="button"
            className="btn btn-xs btn-ghost"
            disabled={hydrating}
            onClick={() => handleHydrate(true)}
            title={tr("忽略水位线，对当前数据做一次完整梳理", "Re-scan all enabled sources from scratch")}
          >
            <Icon name="refresh" size={13} spin={hydrating} /> {tr("全量重整", "Full Sync")}
          </button>
          <button
            type="button"
            className="btn btn-xs btn-primary"
            disabled={hydrating}
            onClick={() => handleHydrate(false)}
          >
            {hydrating ? (
              <><Icon name="hourglass" size={13} /> {tr("整理中…", "Hydrating…")}</>
            ) : (
              <><Icon name="sparkle" size={13} /> {tr("刷新整理", "Refresh Memory")}</>
            )}
          </button>
        </div>
      </div>

      {notice.text && (
        <div
          style={{
            margin: "0 14px",
            padding: "7px 10px",
            borderRadius: 8,
            fontSize: 12,
            background: notice.kind === "error" ? "rgba(248,113,113,0.14)" : "rgba(52,211,153,0.12)",
            color: notice.kind === "error" ? "var(--coral)" : "var(--jade)",
            border: `1px solid ${notice.kind === "error" ? "rgba(248,113,113,0.35)" : "rgba(52,211,153,0.3)"}`,
          }}
        >
          {notice.text}
        </div>
      )}

      {showMetaDrawer && (
        <div
          style={{
            margin: "0 14px",
            padding: 12,
            borderRadius: 10,
            background: "var(--bg-subtle)",
            border: "1px solid var(--border)",
            display: "flex",
            flexDirection: "column",
            gap: 10,
            fontSize: 12,
          }}
        >
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
            <strong>{tr("刷新数据源开关（仅检测到新变化时才消耗模型整页刷新）", "Refresh Sources ($0 when unchanged)")}</strong>
            <label style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
              <input
                type="checkbox"
                checked={Boolean(snap?.config?.auto_hydrate ?? true)}
                onChange={async (e) => {
                  const next = await api("/api/memory/config", {
                    method: "PATCH",
                    body: JSON.stringify({ auto_hydrate: e.target.checked }),
                  });
                  setSnap(next);
                }}
              />
              {tr(`每 ${snap?.config?.hydrate_interval_hours || 12} 小时后台自动整理`, `Auto-hydrate every ${snap?.config?.hydrate_interval_hours || 12}h`)}
            </label>
          </div>
          <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
            {Object.entries(SOURCE_LABELS).map(([k, [zh, en]]) => (
              <label key={k} style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
                <input
                  type="checkbox"
                  checked={sourcesCfg[k] !== false}
                  onChange={(e) => handleToggleSource(k, e.target.checked)}
                />
                {tr(zh, en)}
              </label>
            ))}
          </div>
          {runs.length > 0 && (
            <div style={{ borderTop: "1px solid var(--border)", paddingTop: 8, display: "flex", flexDirection: "column", gap: 4 }}>
              <span style={{ color: "var(--text-muted)", fontWeight: 600 }}>{tr("最近整理记录", "Recent Hydration Runs")}</span>
              {runs.slice(-4).reverse().map((r, idx) => (
                <div key={idx} style={{ color: "var(--text-soft)", display: "flex", gap: 8, flexWrap: "wrap" }}>
                  <span className="mono" style={{ opacity: 0.7 }}>{r.at ? fmtRelative(r.at) : ""}</span>
                  <span style={{ color: r.status === "error" ? "var(--coral)" : r.status === "skipped" ? "var(--text-muted)" : "var(--jade)" }}>
                    [{r.status}]
                  </span>
                  <span>{r.summary}</span>
                  {Array.isArray(r.changed) && r.changed.length > 0 && (
                    <span className="mono" style={{ opacity: 0.75 }}>({r.changed.join(", ")})</span>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* Main 2-Pane Tree + Transparent Editor */}
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "minmax(210px, 260px) 1fr",
          gap: 12,
          padding: "0 14px 14px",
          flex: 1,
          minHeight: 420,
          overflow: "hidden",
        }}
        className="knowledge-memory-grid"
      >
        {/* Left Tree & Search */}
        <div
          style={{
            display: "flex",
            flexDirection: "column",
            gap: 8,
            borderRight: "1px solid var(--border)",
            paddingRight: 10,
            overflowY: "auto",
            minHeight: 0,
          }}
        >
          <div style={{ display: "flex", gap: 6 }}>
            <input
              type="text"
              className="field-input"
              style={{ flex: 1, padding: "5px 8px", fontSize: 12 }}
              value={searchQ}
              onChange={(e) => setSearchQ(e.target.value)}
              placeholder={tr("秒搜人名/项目/关键词…", "Search people, projects…")}
            />
            <button
              type="button"
              className="btn btn-xs btn-ghost"
              onClick={() => setCreating((v) => !v)}
              title={tr("新建主题页或子页", "New topic or subpage")}
            >
              +
            </button>
          </div>

          {searchQ.trim() && (
            <label style={{ fontSize: 11.5, color: "var(--text-muted)", display: "inline-flex", alignItems: "center", gap: 5 }}>
              <input type="checkbox" checked={includeArchive} onChange={(e) => setIncludeArchive(e.target.checked)} />
              {tr("同时搜索历史归档", "Include cold archive")}
            </label>
          )}

          {creating && (
            <form
              onSubmit={handleCreatePage}
              style={{
                display: "flex",
                flexDirection: "column",
                gap: 6,
                padding: 8,
                borderRadius: 8,
                background: "var(--bg-subtle)",
                border: "1px solid var(--border)",
              }}
            >
              <input
                type="text"
                className="field-input"
                style={{ fontSize: 12, padding: "4px 7px" }}
                value={newPath}
                onChange={(e) => setNewPath(e.target.value)}
                placeholder={tr("路径如 people/alice.md", "Path e.g. people/alice.md")}
                required
              />
              <input
                type="text"
                className="field-input"
                style={{ fontSize: 12, padding: "4px 7px" }}
                value={newTitle}
                onChange={(e) => setNewTitle(e.target.value)}
                placeholder={tr("标题（可选）", "Title (optional)")}
              />
              <input
                type="text"
                className="field-input"
                style={{ fontSize: 12, padding: "4px 7px" }}
                value={newSummary}
                onChange={(e) => setNewSummary(e.target.value)}
                placeholder={tr("一句话摘要", "One-line summary")}
              />
              <div style={{ display: "flex", gap: 6, justifyContent: "flex-end" }}>
                <button type="button" className="btn btn-xs btn-ghost" onClick={() => setCreating(false)}>
                  {tr("取消", "Cancel")}
                </button>
                <button type="submit" className="btn btn-xs btn-primary">
                  {tr("创建", "Create")}
                </button>
              </div>
            </form>
          )}

          {/* Search results or Page Tree */}
          {searchResults !== null ? (
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              <div style={{ fontSize: 11.5, color: "var(--text-muted)" }}>
                {tr(`命中 ${searchResults.length} 条`, `${searchResults.length} hit(s)`)}
              </div>
              {searchResults.map((hit) => (
                <button
                  key={hit.path}
                  type="button"
                  onClick={() => {
                    if (!hit.archived) {
                      setSelectedPath(hit.path);
                      setSearchQ("");
                    }
                  }}
                  style={{
                    textAlign: "left",
                    padding: "7px 8px",
                    borderRadius: 8,
                    border: "1px solid var(--border)",
                    background: "var(--bg-subtle)",
                    cursor: hit.archived ? "default" : "pointer",
                    color: "var(--text)",
                  }}
                >
                  <div style={{ fontSize: 12.5, fontWeight: 600 }}>
                    {hit.title} {hit.archived && <span className="tag-chip">{tr("归档", "Archived")}</span>}
                  </div>
                  <div className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>{hit.path}</div>
                  {hit.snippet && (
                    <div style={{ fontSize: 11.5, color: "var(--text-soft)", marginTop: 3, lineHeight: 1.4 }}>
                      {hit.snippet}
                    </div>
                  )}
                </button>
              ))}
            </div>
          ) : loading && !pages.length ? (
            <div style={{ fontSize: 12, color: "var(--text-muted)", padding: 12 }}>{tr("加载档案树…", "Loading memory tree…")}</div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              {groupedPages.map(([branch, list]) => (
                <div key={branch} style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                  <div
                    className="mono"
                    style={{
                      fontSize: 10.5,
                      textTransform: "uppercase",
                      letterSpacing: "0.06em",
                      color: "var(--text-muted)",
                      paddingLeft: 4,
                    }}
                  >
                    {branch}
                  </div>
                  {list.map((p) => {
                    const isSel = p.path === selectedPath;
                    return (
                      <button
                        key={p.path}
                        type="button"
                        onClick={() => setSelectedPath(p.path)}
                        style={{
                          textAlign: "left",
                          padding: "7px 9px",
                          borderRadius: 8,
                          border: isSel ? "1px solid var(--amber)" : "1px solid transparent",
                          background: isSel ? "var(--amber-bg, rgba(245,158,11,0.12))" : "transparent",
                          color: "var(--text)",
                          opacity: p.enabled ? 1 : 0.5,
                          cursor: "pointer",
                        }}
                      >
                        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 4 }}>
                          <span style={{ fontSize: 12.5, fontWeight: 600, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                            {p.title}
                          </span>
                          <span style={{ display: "inline-flex", gap: 4, alignItems: "center", flexShrink: 0 }}>
                            {p.locked && <Icon name="lock" size={11} />}
                            {!p.enabled && <span style={{ fontSize: 10, color: "var(--coral)" }}>{tr("关", "OFF")}</span>}
                          </span>
                        </div>
                        <div className="mono" style={{ fontSize: 10.5, color: "var(--text-muted)", marginTop: 2 }}>
                          {p.path} · {p.chars}c
                        </div>
                      </button>
                    );
                  })}
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Right Detail / Markdown Editor */}
        <div style={{ display: "flex", flexDirection: "column", gap: 10, minHeight: 0, overflowY: "auto" }}>
          {pageLoading && !pageData ? (
            <div style={{ padding: 20, color: "var(--text-muted)", fontSize: 13 }}>{tr("读取中…", "Loading page…")}</div>
          ) : !pageData ? (
            <div style={{ padding: 20, color: "var(--text-muted)", fontSize: 13 }}>
              {tr("请从左侧选择一页档案查看或编辑。", "Select a memory page on the left to inspect or edit.")}
            </div>
          ) : (
            <>
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 8,
                  flexWrap: "wrap",
                  paddingBottom: 8,
                  borderBottom: "1px solid var(--border)",
                }}
              >
                <div style={{ minWidth: 0 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <h4 style={{ margin: 0, fontSize: 15 }}>{pageData.title}</h4>
                    <span className="tag-chip mono">{pageData.path}</span>
                    <span className="tag-chip">{scopeLabel(pageData.scope, tr)}</span>
                  </div>
                  {pageData.summary && (
                    <div style={{ fontSize: 12, color: "var(--text-soft)", marginTop: 4 }}>{pageData.summary}</div>
                  )}
                </div>

                <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                  <button
                    type="button"
                    className={`btn btn-xs ${pageData.enabled ? "btn-primary" : "btn-ghost"}`}
                    onClick={() => handleQuickPatchPage({ enabled: !pageData.enabled })}
                    title={tr("关闭后主助理将完全不读取这一页", "When disabled, the assistant will not read this page")}
                  >
                    {pageData.enabled ? tr("已启用", "Enabled") : tr("已停用", "Disabled")}
                  </button>
                  <button
                    type="button"
                    className={`btn btn-xs ${pageData.locked ? "btn-accent" : "btn-ghost"}`}
                    onClick={() => handleQuickPatchPage({ locked: !pageData.locked })}
                    title={tr("锁定后后台自动整理绝不会覆盖这一页", "Locked pages are never modified by auto-hydration")}
                  >
                    <Icon name="lock" size={12} /> {pageData.locked ? tr("已锁定", "Locked") : tr("未锁定", "Unlocked")}
                  </button>
                  <button
                    type="button"
                    className="btn btn-xs btn-ghost"
                    onClick={() => setEditing((v) => !v)}
                  >
                    <Icon name="edit" size={12} /> {editing ? tr("预览", "Preview") : tr("编辑", "Edit")}
                  </button>
                  {!["people.md", "projects.md", "commitments.md", "assistant.md", "profile.md"].includes(pageData.path) && (
                    <button
                      type="button"
                      className="btn btn-xs btn-ghost"
                      onClick={handleArchivePage}
                      title={tr("移入冷归档（不占日常注意力，仍可搜索）", "Move to cold archive (searchable, excluded from active index)")}
                    >
                      {tr("归档", "Archive")}
                    </button>
                  )}
                </div>
              </div>

              {editing ? (
                <div style={{ display: "flex", flexDirection: "column", gap: 8, flex: 1 }}>
                  <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
                    <input
                      type="text"
                      className="field-input"
                      value={draftTitle}
                      onChange={(e) => setDraftTitle(e.target.value)}
                      placeholder={tr("页面标题", "Page Title")}
                    />
                    <div style={{ display: "flex", gap: 6 }}>
                      <select
                        className="field-input"
                        value={draftScope}
                        onChange={(e) => setDraftScope(e.target.value)}
                        style={{ flex: 1 }}
                      >
                        <option value="assistant_only">{tr("仅主助理可见（默认隐私）", "Assistant Only (Private)")}</option>
                        <option value="routines_read">{tr("主助理 + 后台例程可读", "Assistant + Routines")}</option>
                        <option value="workers_read">{tr("允许编程 Worker 读取", "Workers Readable")}</option>
                        <option value="project:">{tr("仅指定项目 Worker 可读…", "Specific Project Only…")}</option>
                      </select>
                      {draftScope === "project:" && (
                        <input
                          type="text"
                          className="field-input"
                          style={{ width: 120 }}
                          value={customProjectScope}
                          onChange={(e) => setCustomProjectScope(e.target.value)}
                          placeholder={tr("项目名", "Project")}
                        />
                      )}
                    </div>
                  </div>
                  <input
                    type="text"
                    className="field-input"
                    value={draftSummary}
                    onChange={(e) => setDraftSummary(e.target.value)}
                    placeholder={tr("一句话摘要（显示在总目录 INDEX.md）", "One-line summary (shown in INDEX.md)")}
                  />
                  <input
                    type="text"
                    className="field-input"
                    value={draftTags}
                    onChange={(e) => setDraftTags(e.target.value)}
                    placeholder={tr("标签（逗号分隔，如 people, a2a）", "Tags (comma-separated)")}
                  />
                  <textarea
                    className="field-input mono"
                    style={{ flex: 1, minHeight: 240, lineHeight: 1.55, fontSize: 12.5, resize: "vertical" }}
                    value={draftBody}
                    onChange={(e) => setDraftBody(e.target.value)}
                    placeholder={tr("支持标准 Markdown，建议每条关键事实末尾保留溯源如 [src:owner 2026-12-27]", "Markdown body…")}
                  />
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                    <span className="mono" style={{ fontSize: 11.5, color: draftBody.length > 9000 ? "var(--coral)" : "var(--text-muted)" }}>
                      {draftBody.length} / 10000 {tr("字", "chars")}
                    </span>
                    <div style={{ display: "flex", gap: 8 }}>
                      <button type="button" className="btn btn-xs btn-ghost" onClick={() => setEditing(false)}>
                        {tr("取消", "Cancel")}
                      </button>
                      <button type="button" className="btn btn-xs btn-primary" disabled={saving} onClick={handleSavePage}>
                        {saving ? tr("保存中…", "Saving…") : tr("保存更改", "Save Changes")}
                      </button>
                    </div>
                  </div>
                </div>
              ) : (
                <div
                  className="md-body"
                  style={{
                    padding: "4px 2px 16px",
                    fontSize: 13.5,
                    lineHeight: 1.68,
                  }}
                  dangerouslySetInnerHTML={{ __html: renderedHtml }}
                />
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
