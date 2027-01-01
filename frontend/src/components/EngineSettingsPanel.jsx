import React, { useEffect, useMemo, useState } from "react";
import { Icon } from "./Icons";
import {
  api,
  engineDisplayName,
  engineProtocolLabel,
  getEngineEfforts,
  getEngineModels,
  getEngineModes,
  getSnapshotEngines,
} from "../api";
import { useI18n } from "../i18n";

export function EngineSettingsPanel({
  snapshot,
  engineSettings,
  diagnostics,
  loading = false,
  opencodeModels = [],
  opencodeModelsLoading = false,
  onRefreshOpenCodeModels,
  onRefreshProbe,
  onUpdateEngine,
  onInstallAssistDispatched,
  sshHosts = [],
  onRefreshSshHosts,
}) {
  const { lang, tr } = useI18n();
  const [activeEng, setActiveEng] = useState("agy");
  const [codexRefreshing, setCodexRefreshing] = useState(false);
  const [cwdDraft, setCwdDraft] = useState("");
  const [saveNotice, setSaveNotice] = useState("");
  const [saveError, setSaveError] = useState("");

  // Whitelisted "Ask Assistant to Install" preview state (never silently executes scripts)
  const [installGuide, setInstallGuide] = useState(null);
  const [installLoading, setInstallLoading] = useState(false);
  const [installSending, setInstallSending] = useState(false);
  const [installMsg, setInstallMsg] = useState({ ok: false, text: "" });
  const [installPreviewOpen, setInstallPreviewOpen] = useState(false);

  const [sshFormOpen, setSshFormOpen] = useState(false);
  const [sshDraft, setSshDraft] = useState({
    id: "",
    label: "",
    target: "",
    port: "22",
    default_cwd: "",
    identity_file: "",
    proxy_jump: "",
  });
  const [sshBusy, setSshBusy] = useState(false);
  const [sshMsg, setSshMsg] = useState({ ok: false, text: "" });
  const [sshAliases, setSshAliases] = useState([]);
  const [sshAliasesOpen, setSshAliasesOpen] = useState(false);
  const [sshProbes, setSshProbes] = useState({});
  const [testingHostId, setTestingHostId] = useState("");

  const engineEntries = useMemo(() => getSnapshotEngines(snapshot), [snapshot]);
  const meta = useMemo(
    () =>
      engineEntries.find((e) => e.id === activeEng) ||
      engineEntries[0] || { id: "agy", protocol: "acp", icon: "sparkle", default_mode: "auto" },
    [engineEntries, activeEng]
  );

  const curCfg = engineSettings?.[activeEng] || {
    enabled: meta.enabled !== false,
    default_model: "",
    default_mode: meta.default_mode || "auto",
    default_effort: "",
    default_fast: false,
    default_auto_approve: true,
    default_cwd: "",
  };
  const curDiag = diagnostics?.[activeEng] || {};
  const engineError = String(curDiag.error || meta.error || "").trim();
  const isDisabled = curCfg.enabled === false;
  const isAlive = Boolean(curDiag.alive ?? meta.alive);
  const isInstalled = Boolean(curDiag.installed ?? meta.installed);
  const curPid = curDiag.pid ?? meta.pid ?? null;
  const curProtocol = String(curDiag.protocol || meta.protocol || "acp");
  const totalSessions = Number(curDiag.total_sessions ?? meta.sessions?.total ?? 0);
  const activeSessions = Number(curDiag.active_sessions ?? meta.sessions?.active ?? 0);
  const runningSessions = Number(curDiag.running_sessions ?? meta.sessions?.running ?? 0);

  useEffect(() => {
    setCwdDraft(String(curCfg.default_cwd || ""));
    setSaveNotice("");
    setSaveError("");
    setInstallPreviewOpen(false);
    setInstallGuide(null);
    setInstallMsg({ ok: false, text: "" });
  }, [activeEng, curCfg.default_cwd]);

  const models = useMemo(
    () => getEngineModels(snapshot, activeEng, null, opencodeModels),
    [snapshot, activeEng, opencodeModels]
  );
  const modes = useMemo(() => getEngineModes(snapshot, activeEng), [snapshot, activeEng]);
  const efforts = useMemo(
    () => getEngineEfforts(snapshot, activeEng, curCfg.default_model || ""),
    [snapshot, activeEng, curCfg.default_model]
  );

  const codexFastTier = useMemo(() => {
    if (activeEng !== "codex") return null;
    const list = Array.isArray(snapshot?.codex_models) ? snapshot.codex_models : [];
    const matched =
      (curCfg.default_model && list.find((m) => m?.id === curCfg.default_model)) ||
      list.find((m) => m?.is_default) ||
      list[0];
    if (!matched) return { id: "priority", name: "Fast" };
    const tiers = Array.isArray(matched.tiers) ? matched.tiers : [];
    const hit = tiers.find((t) => {
      const id = String(t?.id || "").toLowerCase();
      const nm = String(t?.name || "").toLowerCase();
      return id === "fast" || id === "priority" || nm.includes("fast");
    });
    return hit || null;
  }, [activeEng, snapshot?.codex_models, curCfg.default_model]);

  const patchCur = async (patchObj) => {
    setSaveNotice("");
    setSaveError("");
    const ok = await onUpdateEngine?.(activeEng, patchObj);
    if (ok) {
      setSaveNotice(tr("已保存", "Saved"));
      setTimeout(() => setSaveNotice(""), 1800);
    } else if ("enabled" in patchObj && patchObj.enabled === false && runningSessions > 0) {
      setSaveError(
        tr(
          `当前有 ${runningSessions} 个运行中会话，已阻止停用（HTTP 409）`,
          `Blocked: ${runningSessions} running session(s) active (HTTP 409)`
        )
      );
    }
  };

  const handleRefreshCatalog = async () => {
    if (activeEng === "codex") {
      if (codexRefreshing) return;
      setCodexRefreshing(true);
      try {
        const res = await api("/api/codex/models");
        if (res?.error) {
          setSaveError(tr(`刷新失败：${res.error}`, `Refresh failed: ${res.error}`));
        } else {
          setSaveNotice(tr(`已刷新 ${(res?.models || []).length} 个 Codex 模型`, `Refreshed ${(res?.models || []).length} Codex models`));
          onRefreshProbe?.(false);
        }
      } catch (err) {
        setSaveError(err?.message || tr("刷新失败", "Refresh failed"));
      } finally {
        setCodexRefreshing(false);
      }
    } else if (activeEng === "opencode") {
      await onRefreshOpenCodeModels?.(true);
      setSaveNotice(tr("已触发 OpenCode 模型探测", "OpenCode model probe triggered"));
    }
  };

  const handleOpenInstallPreview = async () => {
    if (installPreviewOpen && installGuide?.engine_id === activeEng) {
      setInstallPreviewOpen(false);
      return;
    }
    setInstallLoading(true);
    setInstallMsg({ ok: false, text: "" });
    try {
      const uiLang = String(lang || "zh").toLowerCase().startsWith("en") ? "en" : "zh";
      const res = await api(
        `/api/engines/${encodeURIComponent(activeEng)}/install-guide?lang=${encodeURIComponent(uiLang)}`
      );
      setInstallGuide(res);
      setInstallPreviewOpen(true);
    } catch (err) {
      setInstallMsg({
        ok: false,
        text: err?.message || tr("读取官方安装指引失败", "Failed to load official install guide"),
      });
    } finally {
      setInstallLoading(false);
    }
  };

  const handleCopyInstallPrompt = async () => {
    const promptText = String(installGuide?.assistant_prompt || "").trim();
    if (!promptText) return;
    try {
      await navigator.clipboard.writeText(promptText);
      setInstallMsg({
        ok: true,
        text: tr("已复制官方白名单安装提示词，可粘贴到助理或终端参考。", "Copied official whitelisted prompt to clipboard."),
      });
    } catch (_) {
      setInstallMsg({
        ok: false,
        text: tr("浏览器未授予剪贴板权限，请手动选中上方提示词复制。", "Clipboard unavailable; please select and copy the text above."),
      });
    }
  };

  const handleDispatchInstallAssist = async () => {
    if (installSending || !installGuide) return;
    setInstallSending(true);
    setInstallMsg({ ok: false, text: "" });
    try {
      const uiLang = String(lang || "zh").toLowerCase().startsWith("en") ? "en" : "zh";
      const res = await api("/api/engines/install-assist", {
        method: "POST",
        body: JSON.stringify({
          engine_id: activeEng,
          lang: uiLang,
          confirm: true,
        }),
      });
      setInstallMsg({
        ok: true,
        text: tr(
          "已将官方白名单安装指令发送给常驻助理！安装完成后点「重测本机」即可刷新状态。",
          "Sent whitelisted install instructions to the assistant! Click Re-probe once installed."
        ),
      });
      onInstallAssistDispatched?.(res);
    } catch (err) {
      setInstallMsg({
        ok: false,
        text: err?.message || tr("发送给常驻助理失败，可改用一键复制提示词。", "Failed to dispatch to assistant; try copying the prompt instead."),
      });
    } finally {
      setInstallSending(false);
    }
  };

  const handleLoadSshAliases = async () => {
    setSshMsg({ ok: false, text: "" });
    try {
      const res = await api("/api/ssh/config-aliases");
      const list = Array.isArray(res?.aliases) ? res.aliases : [];
      setSshAliases(list);
      setSshAliasesOpen(true);
      if (list.length === 0) {
        setSshMsg({ ok: false, text: tr("未在本机 ~/.ssh/config 找到可导入的 Host 别名", "No importable Host aliases found in ~/.ssh/config") });
      }
    } catch (err) {
      setSshMsg({ ok: false, text: err?.message || tr("读取 ~/.ssh/config 失败", "Failed to read ~/.ssh/config") });
    }
  };

  const handleSaveSshHost = async (e) => {
    e?.preventDefault?.();
    if (sshBusy) return;
    setSshBusy(true);
    setSshMsg({ ok: false, text: "" });
    try {
      await api("/api/ssh/hosts", {
        method: "POST",
        body: JSON.stringify({
          id: sshDraft.id || "",
          label: sshDraft.label.trim(),
          target: sshDraft.target.trim(),
          port: Number(sshDraft.port || 22) || 22,
          default_cwd: sshDraft.default_cwd.trim(),
          identity_file: sshDraft.identity_file.trim(),
          proxy_jump: sshDraft.proxy_jump.trim(),
        }),
      });
      await onRefreshSshHosts?.();
      setSshFormOpen(false);
      setSshAliasesOpen(false);
      setSshDraft({ id: "", label: "", target: "", port: "22", default_cwd: "", identity_file: "", proxy_jump: "" });
      setSshMsg({ ok: true, text: tr("远程主机已保存（新建对话可直接选择该环境）", "Remote SSH host saved") });
    } catch (err) {
      setSshMsg({ ok: false, text: err?.message || tr("保存失败", "Failed to save") });
    } finally {
      setSshBusy(false);
    }
  };

  const handleDeleteSshHost = async (h) => {
    if (!window.confirm(tr(`确定移除远程主机「${h.label || h.id}」吗？`, `Remove remote host "${h.label || h.id}"?`))) return;
    setSshBusy(true);
    setSshMsg({ ok: false, text: "" });
    try {
      await api(`/api/ssh/hosts/${encodeURIComponent(h.id)}`, { method: "DELETE" });
      await onRefreshSshHosts?.();
      setSshMsg({ ok: true, text: tr("已移除远程主机", "Remote host removed") });
    } catch (err) {
      setSshMsg({ ok: false, text: err?.message || tr("移除失败", "Failed to remove") });
    } finally {
      setSshBusy(false);
    }
  };

  const handleTestSshHost = async (h) => {
    if (testingHostId) return;
    setTestingHostId(h.id);
    setSshMsg({ ok: false, text: "" });
    try {
      const res = await api(`/api/ssh/hosts/${encodeURIComponent(h.id)}/test`, { method: "POST" });
      setSshProbes((prev) => ({ ...prev, [h.id]: res }));
    } catch (err) {
      setSshProbes((prev) => ({ ...prev, [h.id]: { ok: false, error: err?.message || "连接测试失败" } }));
    } finally {
      setTestingHostId("");
    }
  };

  const statusBadgeText = isDisabled
    ? tr("已停用 · 历史只读", "Disabled · Read-Only")
    : isAlive
    ? tr(`运行中${curPid ? ` · PID ${curPid}` : ""}`, `Running${curPid ? ` · PID ${curPid}` : ""}`)
    : isInstalled
    ? tr(
        `已安装${curDiag.version ? ` · ${curDiag.version}` : " · 懒加载待命"}`,
        `Installed${curDiag.version ? ` · ${curDiag.version}` : " · Lazy Standby"}`
      )
    : tr("未安装", "Not Installed");

  const statusBadgeClass = isDisabled
    ? "eng-status-disabled"
    : engineError
    ? "eng-status-error"
    : isAlive
    ? "swarm eng-status-alive"
    : isInstalled
    ? "eng-status-ready"
    : "eng-status-missing";

  return (
    <div className="eng-panel">
      {/* Engine Selector Strip */}
      <div className="eng-tab-strip" role="tablist" aria-label={tr("托管引擎列表", "Managed Engines")}>
        {engineEntries.map((e) => {
          const d = diagnostics?.[e.id] || {};
          const cfg = engineSettings?.[e.id];
          const hidden = (cfg && cfg.enabled === false) || e.enabled === false;
          const alive = Boolean(d.alive ?? e.alive);
          const installed = Boolean(d.installed ?? e.installed);
          const hasErr = Boolean(String(d.error || e.error || "").trim());
          const dotCls = hidden
            ? "is-missing"
            : hasErr
            ? "is-error"
            : alive
            ? "is-alive"
            : installed
            ? "is-ready"
            : "is-missing";
          const sessCnt = Number(d.active_sessions ?? e.sessions?.active ?? 0);
          return (
            <button
              key={e.id}
              type="button"
              role="tab"
              aria-selected={activeEng === e.id}
              className={`eng-pill ${activeEng === e.id ? "is-active" : ""} ${hidden ? "is-disabled" : ""}`}
              onClick={() => setActiveEng(e.id)}
            >
              <span className={`eng-dot ${dotCls}`} />
              <span>{engineDisplayName(e.id, snapshot)}</span>
              {sessCnt > 0 && <span className="eng-count">{sessCnt}</span>}
            </button>
          );
        })}
      </div>

      {/* Diagnostics & Runtime Status Card */}
      <div className="card-block subtle eng-diag-card">
        <div className="eng-diag-head">
          <div style={{ minWidth: 0, flex: "1 1 240px" }}>
            <div className="eng-diag-title-row">
              <Icon name={meta.icon || "plug"} size={14} />
              <strong>{engineDisplayName(activeEng, snapshot)}</strong>
              <span className={`tag-chip eng-proto-chip is-${curProtocol}`}>
                {engineProtocolLabel(curProtocol)}
              </span>
              <span className={`tag-chip ${statusBadgeClass}`}>{statusBadgeText}</span>
              {isAlive && curDiag.version && <span className="tag-chip mono">{curDiag.version}</span>}
            </div>
            <div className="eng-role-row">
              <span className="tag-chip">{tr("工作会话", "Work Sessions")}</span>
              {meta.supports_assistant && <span className="tag-chip">{tr("常驻助理", "Assistant")}</span>}
              {meta.supports_usage_monitor && <span className="tag-chip">{tr("额度监控", "Usage")}</span>}
            </div>
            <div className="muted-sm" style={{ marginTop: 4 }}>
              {tr(meta.desc_zh || "", meta.desc_en || "")}
            </div>
            {engineError && (
              <div className="eng-error-banner" role="alert">
                <Icon name="alert" size={13} />
                <span>
                  {tr("单引擎故障隔离提示：", "Isolated Engine Notice: ")}
                  {engineError}
                </span>
              </div>
            )}
          </div>
          <div className="eng-diag-actions">
            {(activeEng === "codex" || activeEng === "opencode") && (
              <button
                type="button"
                className="btn btn-xs btn-ghost"
                disabled={codexRefreshing || opencodeModelsLoading}
                onClick={handleRefreshCatalog}
              >
                <Icon name="refresh" size={12} />{" "}
                {codexRefreshing || opencodeModelsLoading ? tr("刷新中…", "Refreshing…") : tr("刷新模型", "Refresh Models")}
              </button>
            )}
            <button
              type="button"
              className="btn btn-xs btn-ghost"
              disabled={loading}
              onClick={() => onRefreshProbe?.(true)}
            >
              <Icon name="radar" size={12} /> {loading ? tr("探测中…", "Probing…") : tr("重测本机", "Re-probe")}
            </button>
          </div>
        </div>

        <div className="eng-diag-meta">
          <div>
            <span className="muted-sm">{tr("可执行路径：", "Binary: ")}</span>
            <code>{curDiag.binary_path || tr("未在 PATH 中找到", "Not found in PATH")}</code>
          </div>
          <div className="muted-sm">
            {tr(
              `托管会话：${totalSessions} 个（活跃 ${activeSessions} · 运行中 ${runningSessions}） · 已知模型：${models.length} 个`,
              `Sessions: ${totalSessions} (${activeSessions} active · ${runningSessions} running) · Models: ${models.length}`
            )}
          </div>
        </div>

        {/* Not-Installed Whitelisted "Ask Assistant to Install" Banner */}
        {!isInstalled && !isAlive && (
          <div className="eng-install-cta">
            <div className="eng-install-cta-text">
              <div style={{ fontWeight: 600, fontSize: 12.5 }}>
                <Icon name="download" size={13} />{" "}
                {tr(
                  `本机尚未检测到 ${engineDisplayName(activeEng, snapshot)} CLI`,
                  `${engineDisplayName(activeEng, snapshot)} CLI is not installed on this machine`
                )}
              </div>
              <div className="muted-sm" style={{ marginTop: 2 }}>
                {tr(
                  "不执行任何静默脚本；点击后先预览官方白名单安装清单，确认后再发给常驻助理协助安装。",
                  "No background scripts are executed; preview the official whitelisted install steps before sending to your assistant."
                )}
              </div>
            </div>
            <button
              type="button"
              className="btn btn-xs btn-primary"
              disabled={installLoading}
              onClick={handleOpenInstallPreview}
            >
              <Icon name="bot" size={12} />{" "}
              {installLoading
                ? tr("读取清单…", "Loading…")
                : installPreviewOpen
                ? tr("收起预览", "Hide Preview")
                : tr("让助理帮我安装", "Ask Assistant to Install")}
            </button>
          </div>
        )}

        {/* Confirmation Preview Drawer (Strict Code-Whitelisted Manifest) */}
        {installPreviewOpen && installGuide && (
          <div className="eng-install-preview" role="region" aria-label={tr("安装指令确认预览", "Install Command Preview")}>
            <div className="eng-install-preview-head">
              <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                <Icon name="shield" size={13} />
                <strong>{tr("官方白名单安装确认预览", "Official Whitelisted Install Preview")}</strong>
                <span className="tag-chip mono">{installGuide.os_label}</span>
                <span className="tag-chip mono">{installGuide.package_name}</span>
              </div>
              <button
                type="button"
                className="btn btn-xs btn-ghost"
                onClick={() => setInstallPreviewOpen(false)}
              >
                <Icon name="close" size={12} />
              </button>
            </div>

            <div className="eng-install-meta-grid">
              <div>
                <span className="muted-sm">{tr("官方安装命令：", "Install command: ")}</span>
                <div className="eng-install-cmd-list">
                  {(installGuide.install_commands || []).map((cmd, idx) => (
                    <code key={idx} className="eng-install-cmd-line">
                      {cmd}
                    </code>
                  ))}
                </div>
              </div>
              <div className="eng-install-inline-meta">
                <span>
                  <span className="muted-sm">{tr("校验命令：", "Verify: ")}</span>
                  <code>{installGuide.verify_command}</code>
                </span>
                {installGuide.docs_url && (
                  <a
                    href={installGuide.docs_url}
                    target="_blank"
                    rel="noreferrer"
                    className="eng-install-doc-link"
                  >
                    <Icon name="external" size={11} /> {tr("官方文档", "Official Docs")}
                  </a>
                )}
              </div>
            </div>

            <div>
              <div className="muted-sm" style={{ marginBottom: 4 }}>
                {tr("确认后将发送给常驻助理的完整提示词（只读白名单模板）：", "Exact prompt to send to the persistent assistant (read-only whitelisted template):")}
              </div>
              <pre className="eng-install-prompt-pre">{installGuide.assistant_prompt}</pre>
            </div>

            <div className="eng-install-preview-actions">
              <button
                type="button"
                className="btn btn-xs btn-primary"
                disabled={installSending}
                onClick={handleDispatchInstallAssist}
              >
                <Icon name="send" size={12} />{" "}
                {installSending ? tr("发送中…", "Sending…") : tr("确认发给助理", "Confirm & Send to Assistant")}
              </button>
              <button
                type="button"
                className="btn btn-xs btn-ghost"
                onClick={handleCopyInstallPrompt}
              >
                <Icon name="copy" size={12} /> {tr("一键复制提示词", "Copy Prompt")}
              </button>
              <button
                type="button"
                className="btn btn-xs btn-ghost"
                onClick={() => setInstallPreviewOpen(false)}
              >
                {tr("取消", "Cancel")}
              </button>
            </div>
          </div>
        )}

        {installMsg.text && (
          <div className="muted-sm" style={{ color: installMsg.ok ? "var(--jade)" : "var(--coral)" }}>
            <Icon name={installMsg.ok ? "check" : "alert"} size={12} /> {installMsg.text}
          </div>
        )}
      </div>

      {/* Per-Engine Defaults Card */}
      <div className="card-block subtle" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
          <strong style={{ fontSize: 13 }}>{tr("启停与新建会话默认参数", "Lifecycle & New Session Defaults")}</strong>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            {saveNotice && (
              <span className="muted-sm" style={{ color: "var(--jade)" }}>
                <Icon name="check" size={12} /> {saveNotice}
              </span>
            )}
            {saveError && (
              <span className="muted-sm" style={{ color: "var(--coral)" }}>
                <Icon name="alert" size={12} /> {saveError}
              </span>
            )}
          </div>
        </div>

        <label className="eng-toggle-row">
          <input
            type="checkbox"
            checked={curCfg.enabled !== false}
            onChange={(e) => patchCur({ enabled: e.target.checked })}
          />
          <div>
            <div style={{ fontWeight: 500 }}>{tr("启用此引擎（免重启即时生效）", "Enable this engine (takes effect immediately)")}</div>
            <div className="muted-sm">
              {tr(
                "停用将停止其常驻子进程释放内存并隐藏新建入口，历史休眠会话仍可只读预览；若当前有运行中会话会自动拒绝停用（HTTP 409）。",
                "Disabling stops its resident subprocess to free RAM and hides it from New Session while keeping historical sessions read-only; refused if any session is running (HTTP 409)."
              )}
            </div>
          </div>
        </label>

        <div className="two-col" style={{ gap: 10 }}>
          <div>
            <label className="field-label">{tr("默认模型", "Default Model")}</label>
            <select
              value={curCfg.default_model || ""}
              onChange={(e) => {
                const nextModel = e.target.value;
                patchCur({ default_model: nextModel, default_effort: "" });
              }}
            >
              <option value="">{tr(`跟随 ${engineDisplayName(activeEng, snapshot)} 默认`, `Follow ${engineDisplayName(activeEng, snapshot)} default`)}</option>
              {curCfg.default_model && !models.some((m) => m.id === curCfg.default_model) && (
                <option value={curCfg.default_model}>{curCfg.default_model}</option>
              )}
              {models.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name || m.id}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="field-label">{tr("默认权限 / 沙箱模式", "Default Permission / Sandbox")}</label>
            <select
              value={curCfg.default_mode || ""}
              onChange={(e) => patchCur({ default_mode: e.target.value })}
            >
              {modes.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name}
                </option>
              ))}
            </select>
          </div>
        </div>

        {efforts.length > 0 && (
          <div>
            <label className="field-label">{tr("默认推理强度 (Effort)", "Default Reasoning Effort")}</label>
            <select
              value={curCfg.default_effort || ""}
              onChange={(e) => patchCur({ default_effort: e.target.value })}
            >
              <option value="">{tr("跟随引擎默认", "Follow engine default")}</option>
              {efforts.map((ef) => (
                <option key={ef.id} value={ef.id}>
                  {ef.name}
                </option>
              ))}
            </select>
          </div>
        )}

        {codexFastTier && (
          <label className="eng-toggle-row">
            <input
              type="checkbox"
              checked={Boolean(curCfg.default_fast)}
              onChange={(e) => patchCur({ default_fast: e.target.checked })}
            />
            <div>
              <div style={{ fontWeight: 500 }}>
                {tr(`默认开启 ${codexFastTier.name || "Fast"} 快速模式`, `Enable ${codexFastTier.name || "Fast"} tier by default`)}
              </div>
              <div className="muted-sm">
                {curCfg.default_model
                  ? tr("新建 Codex 会话时自动开启快速档位（与推理强度/Persistent 互不冲突）。", "Auto-enables the fast service tier on new Codex sessions.")
                  : tr("提示：同时在上方指定支持的默认模型，新建会话时才会自动勾选此档位。", "Tip: also select a supported Default Model above so this tier auto-applies on new sessions.")}
              </div>
            </div>
          </label>
        )}

        <label className="eng-toggle-row">
          <input
            type="checkbox"
            checked={curCfg.default_auto_approve !== false}
            onChange={(e) => patchCur({ default_auto_approve: e.target.checked })}
          />
          <div>
            <div style={{ fontWeight: 500 }}>{tr("新建会话默认自动审批工具调用", "Auto-approve tool calls on new sessions")}</div>
            <div className="muted-sm">
              {tr("关闭后，每次需要执行命令或修改文件前都会先弹窗等你确认。", "When off, tool calls prompt for approval before executing.")}
            </div>
          </div>
        </label>

        <div>
          <label className="field-label">{tr("默认工作目录（可选）", "Default Working Directory (Optional)")}</label>
          <div style={{ display: "flex", gap: 6 }}>
            <input
              type="text"
              value={cwdDraft}
              onChange={(e) => setCwdDraft(e.target.value)}
              onBlur={() => {
                if (cwdDraft.trim() !== String(curCfg.default_cwd || "")) {
                  patchCur({ default_cwd: cwdDraft.trim() });
                }
              }}
              placeholder={tr("留空则自动沿用最近使用的目录，如 G:\\my-project", "Leave blank to use recent directory")}
              style={{ flex: 1, minWidth: 0 }}
            />
            {cwdDraft.trim() !== String(curCfg.default_cwd || "") ? (
              <button
                type="button"
                className="btn btn-xs btn-primary"
                onClick={() => patchCur({ default_cwd: cwdDraft.trim() })}
              >
                {tr("保存", "Save")}
              </button>
            ) : cwdDraft ? (
              <button
                type="button"
                className="btn btn-xs btn-ghost"
                onClick={() => {
                  setCwdDraft("");
                  patchCur({ default_cwd: "" });
                }}
              >
                {tr("清空", "Clear")}
              </button>
            ) : null}
          </div>
        </div>
      </div>

      {/* Remote SSH Hosts Card */}
      <div className="card-block subtle" style={{ display: "flex", flexDirection: "column", gap: 9 }}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
          <div>
            <strong style={{ fontSize: 13 }}>
              <Icon name="remote-host" size={14} /> {tr("远程 SSH 主机（Remote-SSH）", "Remote SSH Hosts")}
            </strong>
            <div className="muted-sm" style={{ marginTop: 2 }}>
              {tr(
                "通过免密 SSH 直接在远程机拉起 agy / Codex / OpenCode / Kiro 等支持远程协议的会话，无需在远程机安装 Swarmunity。",
                "Launch remote agy / Codex / OpenCode / Kiro sessions over passwordless SSH without installing Swarmunity remotely."
              )}
            </div>
          </div>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            <button type="button" className="btn btn-xs btn-ghost" disabled={sshBusy} onClick={handleLoadSshAliases}>
              {tr("读取 ~/.ssh/config", "Import ~/.ssh/config")}
            </button>
            <button
              type="button"
              className="btn btn-xs btn-primary"
              onClick={() => {
                setSshDraft({ id: "", label: "", target: "", port: "22", default_cwd: "", identity_file: "", proxy_jump: "" });
                setSshFormOpen((v) => !v);
                setSshMsg({ ok: false, text: "" });
              }}
            >
              {sshFormOpen ? tr("收起", "Close") : <><Icon name="plus" size={12} /> {tr("添加主机", "Add Host")}</>}
            </button>
          </div>
        </div>

        {sshAliasesOpen && sshAliases.length > 0 && (
          <div className="ssh-alias-box">
            <div className="muted-sm" style={{ marginBottom: 5 }}>
              {tr("点选以下本机 ~/.ssh/config 别名自动填入：", "Click an alias from ~/.ssh/config to prefill:")}
            </div>
            <div className="ssh-alias-chips">
              {sshAliases.map((a) => (
                <button
                  key={a.alias}
                  type="button"
                  className="btn btn-xs btn-ghost"
                  onClick={() => {
                    setSshDraft({
                      id: "",
                      label: a.alias,
                      target: a.alias,
                      port: String(a.port || 22),
                      default_cwd: "",
                      identity_file: "",
                      proxy_jump: "",
                    });
                    setSshFormOpen(true);
                  }}
                >
                  <Icon name="remote-host" size={11} /> {a.alias}
                  {a.hostname ? <span className="muted-sm"> ({a.hostname})</span> : null}
                </button>
              ))}
            </div>
          </div>
        )}

        {sshFormOpen && (
          <form className="ssh-form" onSubmit={handleSaveSshHost}>
            <div className="two-col" style={{ gap: 8 }}>
              <div>
                <label className="field-label">{tr("显示名称", "Label")}</label>
                <input
                  type="text"
                  value={sshDraft.label}
                  onChange={(e) => setSshDraft((d) => ({ ...d, label: e.target.value }))}
                  placeholder={tr("如：实验室 4090", "e.g. Lab GPU")}
                />
              </div>
              <div>
                <label className="field-label">{tr("SSH 目标（user@host 或别名）*", "SSH Target (user@host or alias) *")}</label>
                <input
                  type="text"
                  required
                  value={sshDraft.target}
                  onChange={(e) => setSshDraft((d) => ({ ...d, target: e.target.value }))}
                  placeholder="user@192.168.1.50"
                />
              </div>
            </div>
            <div className="two-col" style={{ gap: 8 }}>
              <div>
                <label className="field-label">{tr("默认远程目录（可选）", "Default Remote Path (Optional)")}</label>
                <input
                  type="text"
                  value={sshDraft.default_cwd}
                  onChange={(e) => setSshDraft((d) => ({ ...d, default_cwd: e.target.value }))}
                  placeholder="/home/user/workspace"
                />
              </div>
              <div>
                <label className="field-label">{tr("端口", "Port")}</label>
                <input
                  type="text"
                  value={sshDraft.port}
                  onChange={(e) => setSshDraft((d) => ({ ...d, port: e.target.value }))}
                  placeholder="22"
                />
              </div>
            </div>
            <div className="two-col" style={{ gap: 8 }}>
              <div>
                <label className="field-label">{tr("私钥路径（可选，留空走默认密钥）", "Identity File (Optional)")}</label>
                <input
                  type="text"
                  value={sshDraft.identity_file}
                  onChange={(e) => setSshDraft((d) => ({ ...d, identity_file: e.target.value }))}
                  placeholder="~/.ssh/id_ed25519"
                />
              </div>
              <div>
                <label className="field-label">{tr("跳板机 ProxyJump（可选）", "ProxyJump (Optional)")}</label>
                <input
                  type="text"
                  value={sshDraft.proxy_jump}
                  onChange={(e) => setSshDraft((d) => ({ ...d, proxy_jump: e.target.value }))}
                  placeholder="bastion@jump-host"
                />
              </div>
            </div>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 6 }}>
              <button type="button" className="btn btn-xs btn-ghost" onClick={() => setSshFormOpen(false)}>
                {tr("取消", "Cancel")}
              </button>
              <button type="submit" className="btn btn-xs btn-primary" disabled={sshBusy}>
                {sshBusy ? tr("保存中…", "Saving…") : tr("保存远程主机", "Save Host")}
              </button>
            </div>
          </form>
        )}

        {Array.isArray(sshHosts) && sshHosts.length > 0 ? (
          <div className="ssh-card-list">
            {sshHosts.map((h) => {
              const probe = sshProbes[h.id];
              const testing = testingHostId === h.id;
              return (
                <div key={h.id} className="ssh-host-item">
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                    <div style={{ minWidth: 0 }}>
                      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                        <span className="tag-chip tag-ssh">
                          <Icon name="remote-host" size={12} /> {h.label || h.id}
                        </span>
                        <code style={{ fontSize: 12 }}>
                          {h.target}
                          {h.port && Number(h.port) !== 22 ? `:${h.port}` : ""}
                        </code>
                        {h.default_cwd && <span className="muted-sm mono">{h.default_cwd}</span>}
                      </div>
                    </div>
                    <div style={{ display: "flex", gap: 5, flexShrink: 0 }}>
                      <button
                        type="button"
                        className="btn btn-xs btn-ghost"
                        disabled={testing || sshBusy}
                        onClick={() => handleTestSshHost(h)}
                      >
                        {testing ? tr("测试中…", "Testing…") : tr("测试连接", "Test")}
                      </button>
                      <button
                        type="button"
                        className="btn btn-xs btn-ghost"
                        disabled={sshBusy}
                        onClick={() => {
                          setSshDraft({
                            id: h.id,
                            label: h.label || "",
                            target: h.target || "",
                            port: String(h.port || 22),
                            default_cwd: h.default_cwd || "",
                            identity_file: h.identity_file || "",
                            proxy_jump: h.proxy_jump || "",
                          });
                          setSshFormOpen(true);
                        }}
                      >
                        {tr("编辑", "Edit")}
                      </button>
                      <button
                        type="button"
                        className="btn btn-xs btn-ghost"
                        disabled={sshBusy}
                        onClick={() => handleDeleteSshHost(h)}
                      >
                        {tr("删除", "Delete")}
                      </button>
                    </div>
                  </div>
                  {probe && (
                    <div className="muted-sm" style={{ marginTop: 5, color: probe.ok ? "var(--jade)" : "var(--coral)" }}>
                      {probe.ok ? (
                        <>
                          <Icon name="check" size={12} /> {probe.os_name || "Remote"} · {probe.home_dir || "~"} ·{" "}
                          {Object.entries(probe.engines || {})
                            .filter(([, p]) => Boolean(p))
                            .map(([k]) => engineDisplayName(k, snapshot))
                            .join(" / ") || tr("未检测到已安装引擎 CLI", "No engine CLI detected in PATH")}
                        </>
                      ) : (
                        <>
                          <Icon name="alert" size={12} /> {probe.error || tr("连接失败", "Connection failed")}
                        </>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        ) : (
          <div className="muted-sm">
            {tr("暂未配置远程 SSH 主机。添加后即可在「新建对话」中一键创建远程会话，并在任务卡上显示远程角标。", "No remote SSH hosts configured yet.")}
          </div>
        )}

        {sshMsg.text && (
          <div className="muted-sm" style={{ color: sshMsg.ok ? "var(--jade)" : "var(--coral)" }}>
            <Icon name={sshMsg.ok ? "check" : "alert"} size={12} /> {sshMsg.text}
          </div>
        )}
      </div>
    </div>
  );
}
