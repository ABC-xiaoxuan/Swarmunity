import React, { useEffect, useMemo, useState } from "react";
import { Icon } from "./Icons";
import {
  api,
  deleteOpenCodeProvider,
  engineDisplayName,
  engineProtocolLabel,
  fetchOpenCodeProviders,
  getEngineEfforts,
  getEngineModels,
  getEngineModes,
  getSnapshotEngines,
  patchOpenCodeProvider,
  saveOpenCodeProvider,
  testOpenCodeProvider,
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

  // OpenCode Custom OpenAI-Compatible API Provider Wizard state
  const [ocPresets, setOcPresets] = useState([]);
  const [ocProviders, setOcProviders] = useState([]);
  const [ocProvidersLoading, setOcProvidersLoading] = useState(false);
  const [ocFormOpen, setOcFormOpen] = useState(false);
  const [ocEditingId, setOcEditingId] = useState("");
  const [ocEditingKeyInfo, setOcEditingKeyInfo] = useState({ has_key: false, masked_key: "" });
  const [ocDraft, setOcDraft] = useState({
    id: "",
    name: "",
    preset_id: "custom",
    base_url: "",
    api_key: "",
    clear_api_key: false,
    models: [],
    enabled: true,
    requires_api_key: false,
  });
  const [ocShowKey, setOcShowKey] = useState(false);
  const [ocModelInput, setOcModelInput] = useState("");
  const [ocTesting, setOcTesting] = useState(false);
  const [ocTestResult, setOcTestResult] = useState(null);
  const [ocSaving, setOcSaving] = useState(false);
  const [ocNotice, setOcNotice] = useState({ ok: false, text: "" });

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

  const loadOpenCodeProviders = async () => {
    setOcProvidersLoading(true);
    try {
      const res = await fetchOpenCodeProviders();
      if (Array.isArray(res?.presets)) setOcPresets(res.presets);
      if (Array.isArray(res?.providers)) setOcProviders(res.providers);
    } catch (_) {
      // Silently ignore if backend is older or offline; never block EngineSettingsPanel
    } finally {
      setOcProvidersLoading(false);
    }
  };

  useEffect(() => {
    loadOpenCodeProviders();
  }, []);

  useEffect(() => {
    if (activeEng === "opencode") {
      loadOpenCodeProviders();
    }
  }, [activeEng]);

  const ocPresetGroups = useMemo(() => {
    const groups = [
      { key: "overseas", labelZh: "海外厂商", labelEn: "Global", items: [] },
      { key: "domestic", labelZh: "国内厂商", labelEn: "China", items: [] },
      { key: "local", labelZh: "本地免 Key", labelEn: "Local Keyless", items: [] },
      { key: "custom", labelZh: "自定义", labelEn: "Custom", items: [] },
    ];
    const byKey = Object.fromEntries(groups.map((g) => [g.key, g]));
    for (const p of ocPresets) {
      const bucket = byKey[p?.category] || byKey.custom;
      bucket.items.push(p);
    }
    return groups.filter((g) => g.items.length > 0);
  }, [ocPresets]);

  const openProviderEditorFromExisting = (prov) => {
    setOcEditingId(prov.id);
    setOcEditingKeyInfo({
      has_key: Boolean(prov.has_key),
      masked_key: String(prov.masked_key || ""),
    });
    setOcDraft({
      id: prov.id,
      name: prov.name || prov.id,
      preset_id: prov.preset_id || "custom",
      base_url: prov.base_url || "",
      api_key: "",
      clear_api_key: false,
      models: Array.isArray(prov.models) ? [...prov.models] : [],
      enabled: prov.enabled !== false,
      requires_api_key: Boolean(prov.requires_api_key),
    });
    setOcShowKey(false);
    setOcModelInput("");
    setOcTestResult(null);
    setOcNotice({ ok: false, text: "" });
    setOcFormOpen(true);
  };

  const handleSelectOcPreset = (preset) => {
    if (!preset) return;
    const existing = !preset.is_custom_template
      ? ocProviders.find((p) => p.id === preset.id)
      : null;
    if (existing) {
      openProviderEditorFromExisting(existing);
      return;
    }
    setOcEditingId("");
    setOcEditingKeyInfo({ has_key: false, masked_key: "" });
    setOcDraft({
      id: preset.is_custom_template ? "" : preset.id,
      name: preset.is_custom_template ? "" : preset.name,
      preset_id: preset.id,
      base_url: preset.base_url || "",
      api_key: "",
      clear_api_key: false,
      models: Array.isArray(preset.default_models) ? [...preset.default_models] : [],
      enabled: true,
      requires_api_key: Boolean(preset.requires_api_key),
    });
    setOcShowKey(false);
    setOcModelInput("");
    setOcTestResult(null);
    setOcNotice({ ok: false, text: "" });
    setOcFormOpen(true);
  };

  const handleAddOcModelTag = (rawOverride = null) => {
    const raw = String(rawOverride !== null ? rawOverride : ocModelInput || "").trim();
    if (!raw) return;
    const parts = raw
      .split(/[\r\n,]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (!parts.length) return;
    setOcDraft((prev) => {
      const next = [...(prev.models || [])];
      for (const m of parts) {
        if (!next.includes(m)) next.push(m);
      }
      return { ...prev, models: next };
    });
    if (rawOverride === null) setOcModelInput("");
  };

  const handleRemoveOcModelTag = (mid) => {
    setOcDraft((prev) => ({
      ...prev,
      models: (prev.models || []).filter((m) => m !== mid),
    }));
  };

  const handleTestOcProvider = async () => {
    if (ocTesting) return;
    setOcTesting(true);
    setOcTestResult(null);
    setOcNotice({ ok: false, text: "" });
    try {
      const res = await testOpenCodeProvider({
        provider_id: ocEditingId || ocDraft.id.trim().toLowerCase() || "",
        base_url: ocDraft.base_url.trim(),
        api_key: ocDraft.api_key.trim(),
        use_stored_key: Boolean(ocEditingId) && !ocDraft.clear_api_key,
        clear_api_key: Boolean(ocDraft.clear_api_key),
      });
      setOcTestResult(res);
    } catch (err) {
      setOcTestResult({
        ok: false,
        error: err?.message || tr("连通测试失败", "Connectivity test failed"),
        models_preview: [],
      });
    } finally {
      setOcTesting(false);
    }
  };

  const handleSaveOcProvider = async (e) => {
    e?.preventDefault?.();
    if (ocSaving) return;
    setOcSaving(true);
    setOcNotice({ ok: false, text: "" });
    try {
      const pendingModels = [...(ocDraft.models || [])];
      const extraInput = ocModelInput.trim();
      if (extraInput) {
        for (const piece of extraInput.split(/[\r\n,]+/).map((s) => s.trim()).filter(Boolean)) {
          if (!pendingModels.includes(piece)) pendingModels.push(piece);
        }
      }
      const payload = {
        id: (ocEditingId || ocDraft.id).trim().toLowerCase(),
        name: ocDraft.name.trim(),
        preset_id: ocDraft.preset_id || "custom",
        base_url: ocDraft.base_url.trim(),
        models: pendingModels,
        enabled: ocDraft.enabled !== false,
        requires_api_key: Boolean(ocDraft.requires_api_key),
        clear_api_key: Boolean(ocDraft.clear_api_key),
      };
      if (ocDraft.api_key.trim()) {
        payload.api_key = ocDraft.api_key.trim();
      }
      const res = await saveOpenCodeProvider(payload);
      if (Array.isArray(res?.providers)) {
        setOcProviders(res.providers);
      } else {
        await loadOpenCodeProviders();
      }
      setOcModelInput("");
      setOcFormOpen(false);
      setOcEditingId("");
      setOcTestResult(null);
      setOcNotice({
        ok: true,
        text:
          res?.reload?.message ||
          tr("已保存厂商配置并刷新 OpenCode 模型列表。", "Provider saved and OpenCode models refreshed."),
      });
      await onRefreshOpenCodeModels?.(true);
    } catch (err) {
      setOcNotice({
        ok: false,
        text: err?.message || tr("保存厂商失败", "Failed to save provider"),
      });
    } finally {
      setOcSaving(false);
    }
  };

  const handleToggleOcProvider = async (prov) => {
    if (ocSaving) return;
    setOcSaving(true);
    setOcNotice({ ok: false, text: "" });
    try {
      const res = await patchOpenCodeProvider(prov.id, { enabled: prov.enabled === false });
      if (Array.isArray(res?.providers)) {
        setOcProviders(res.providers);
      } else {
        await loadOpenCodeProviders();
      }
      setOcNotice({
        ok: true,
        text:
          res?.reload?.message ||
          (prov.enabled === false
            ? tr(`已启用 ${prov.name}`, `Enabled ${prov.name}`)
            : tr(`已停用 ${prov.name}`, `Disabled ${prov.name}`)),
      });
      await onRefreshOpenCodeModels?.(true);
    } catch (err) {
      setOcNotice({
        ok: false,
        text: err?.message || tr("切换启用状态失败", "Failed to toggle provider"),
      });
    } finally {
      setOcSaving(false);
    }
  };

  const handleDeleteOcProvider = async (prov) => {
    if (
      !window.confirm(
        tr(
          `确定删除自定义厂商「${prov.name || prov.id}」及其隔离存储的 API Key 吗？`,
          `Delete provider "${prov.name || prov.id}" and its stored API key?`
        )
      )
    ) {
      return;
    }
    setOcSaving(true);
    setOcNotice({ ok: false, text: "" });
    try {
      const res = await deleteOpenCodeProvider(prov.id);
      if (Array.isArray(res?.providers)) {
        setOcProviders(res.providers);
      } else {
        await loadOpenCodeProviders();
      }
      if (ocEditingId === prov.id) {
        setOcFormOpen(false);
        setOcEditingId("");
      }
      setOcNotice({
        ok: true,
        text: res?.reload?.message || tr("已删除厂商配置并清除密钥。", "Provider and stored key deleted."),
      });
      await onRefreshOpenCodeModels?.(true);
    } catch (err) {
      setOcNotice({
        ok: false,
        text: err?.message || tr("删除厂商失败", "Failed to delete provider"),
      });
    } finally {
      setOcSaving(false);
    }
  };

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

      {/* OpenCode Custom API Providers Quick Wizard */}
      {activeEng === "opencode" ? (
        <div className="card-block subtle oc-prov-card">
          <div className="oc-prov-head">
            <div style={{ minWidth: 0, flex: "1 1 240px" }}>
              <div className="oc-prov-title-row">
                <Icon name="plug" size={14} />
                <strong style={{ fontSize: 13 }}>
                  {tr("自定义 API 模型厂商（OpenCode 快捷向导）", "Custom API Providers (OpenCode Wizard)")}
                </strong>
                {ocProviders.length > 0 && (
                  <span className="tag-chip mono">
                    {tr(`已配 ${ocProviders.length} 个`, `${ocProviders.length} configured`)}
                  </span>
                )}
              </div>
              <div className="muted-sm" style={{ marginTop: 2 }}>
                {tr(
                  "一键接入 Grok / DeepSeek / Qwen / GLM / Kimi / MiniMax / Ollama / 自定义兼容接口；密钥严格隔离存在本机 engine_secrets.json (0600)，仅经子进程环境变量注入，绝不改动 ~/.config/opencode/。",
                  "Connect Grok / DeepSeek / Qwen / GLM / Kimi / MiniMax / Ollama / Custom OpenAI-compatible APIs. Keys are isolated in engine_secrets.json (0600) and injected via env only without modifying ~/.config/opencode/."
                )}
              </div>
            </div>
            <div className="oc-prov-head-actions">
              <button
                type="button"
                className="btn btn-xs btn-primary"
                onClick={() => {
                  if (ocFormOpen) {
                    setOcFormOpen(false);
                    setOcEditingId("");
                    setOcTestResult(null);
                  } else {
                    const customPreset = ocPresets.find((p) => p.is_custom_template) || {
                      id: "custom",
                      name: "Custom OpenAI-Compatible",
                      base_url: "",
                      default_models: [],
                      requires_api_key: false,
                      is_custom_template: true,
                    };
                    handleSelectOcPreset(customPreset);
                  }
                }}
              >
                {ocFormOpen ? (
                  tr("收起向导", "Close")
                ) : (
                  <>
                    <Icon name="plus" size={12} /> {tr("自定义兼容接口", "Custom Endpoint")}
                  </>
                )}
              </button>
            </div>
          </div>

          {/* Friendly notice when OpenCode CLI is not installed locally (reuses Phase 2 whitelisted install guide) */}
          {!isInstalled && !isAlive && (
            <div className="oc-prov-uninstall-banner">
              <div style={{ minWidth: 0, flex: "1 1 200px" }}>
                <div style={{ fontWeight: 600, fontSize: 12 }}>
                  <Icon name="alert" size={12} />{" "}
                  {tr("本机暂未检测到 OpenCode CLI", "OpenCode CLI is not installed yet")}
                </div>
                <div className="muted-sm" style={{ marginTop: 2 }}>
                  {tr(
                    "你可以先完成 API 厂商与密钥配置，再通过官方白名单指引安装 OpenCode，装完后模型会自动加载。",
                    "You can configure providers now and install OpenCode via the official whitelisted guide; models load automatically once installed."
                  )}
                </div>
              </div>
              <button
                type="button"
                className="btn btn-xs btn-ghost"
                disabled={installLoading}
                onClick={handleOpenInstallPreview}
              >
                <Icon name="bot" size={12} />{" "}
                {installPreviewOpen
                  ? tr("收起安装预览", "Hide Install Guide")
                  : tr("让助理帮我安装 OpenCode", "Ask Assistant to Install OpenCode")}
              </button>
            </div>
          )}

          {/* One-click Preset Pills */}
          {ocPresetGroups.length > 0 && (
            <div className="oc-prov-presets">
              {ocPresetGroups.map((grp) => (
                <div key={grp.key} className="oc-prov-preset-group">
                  <span className="oc-prov-preset-cat">{tr(grp.labelZh, grp.labelEn)}</span>
                  <div className="oc-prov-preset-pills">
                    {grp.items.map((preset) => {
                      const saved = !preset.is_custom_template
                        ? ocProviders.find((p) => p.id === preset.id)
                        : null;
                      const isSelected =
                        ocFormOpen &&
                        ((saved && ocEditingId === saved.id) ||
                          (!ocEditingId && ocDraft.preset_id === preset.id));
                      return (
                        <button
                          key={preset.id}
                          type="button"
                          className={`oc-prov-pill ${isSelected ? "is-selected" : ""} ${saved ? "is-configured" : ""}`}
                          onClick={() => handleSelectOcPreset(preset)}
                          title={preset.base_url || tr("自定义 OpenAI 兼容接口", "Custom OpenAI-compatible API")}
                        >
                          {saved && <span className={`eng-dot ${saved.enabled !== false ? "is-alive" : "is-missing"}`} />}
                          <span>{tr(preset.name_zh || preset.name, preset.name_en || preset.name)}</span>
                        </button>
                      );
                    })}
                  </div>
                </div>
              ))}
            </div>
          )}

          {/* Wizard Form */}
          {ocFormOpen && (
            <form className="oc-prov-form" onSubmit={handleSaveOcProvider}>
              <div className="oc-prov-form-head">
                <strong>
                  {ocEditingId
                    ? tr(`编辑厂商：${ocDraft.name || ocEditingId}`, `Edit Provider: ${ocDraft.name || ocEditingId}`)
                    : tr("配置 OpenCode API 厂商", "Configure OpenCode API Provider")}
                </strong>
                <button
                  type="button"
                  className="btn btn-xs btn-ghost"
                  onClick={() => {
                    setOcFormOpen(false);
                    setOcEditingId("");
                    setOcTestResult(null);
                  }}
                >
                  <Icon name="close" size={12} />
                </button>
              </div>

              <div className="two-col" style={{ gap: 8 }}>
                <div>
                  <label className="field-label">{tr("厂商显示名称 *", "Display Name *")}</label>
                  <input
                    type="text"
                    required
                    value={ocDraft.name}
                    onChange={(e) => setOcDraft((d) => ({ ...d, name: e.target.value }))}
                    placeholder={tr("例如：DeepSeek / 公司内网网关", "e.g. DeepSeek / Local Gateway")}
                  />
                </div>
                <div>
                  <label className="field-label">
                    {tr("厂商 ID（用于 provider/model 前缀）*", "Provider ID (provider/model prefix) *")}
                  </label>
                  <input
                    type="text"
                    required
                    disabled={Boolean(ocEditingId)}
                    value={ocDraft.id}
                    onChange={(e) =>
                      setOcDraft((d) => ({
                        ...d,
                        id: e.target.value.toLowerCase().replace(/[^a-z0-9_-]/g, ""),
                      }))
                    }
                    placeholder="deepseek / xai / ollama / my-proxy"
                  />
                </div>
              </div>

              <div>
                <label className="field-label">{tr("Base URL（OpenAI 兼容接口地址）*", "Base URL (OpenAI-Compatible) *")}</label>
                <input
                  type="url"
                  required
                  value={ocDraft.base_url}
                  onChange={(e) => setOcDraft((d) => ({ ...d, base_url: e.target.value }))}
                  placeholder="https://api.deepseek.com/v1 或 http://127.0.0.1:11434/v1"
                />
                <div className="muted-sm" style={{ marginTop: 3 }}>
                  {tr(
                    "仅允许 http/https；支持本地 Ollama (11434) / LM Studio (1234) 等端口，自动拦截 3721/3722 与云元数据内网地址。",
                    "HTTP/HTTPS only; supports local Ollama (11434) & LM Studio (1234); blocks 3721/3722 & cloud metadata endpoints."
                  )}
                </div>
              </div>

              <div>
                <div className="oc-prov-key-label-row">
                  <label className="field-label" style={{ margin: 0 }}>
                    {tr("API Key", "API Key")}{" "}
                    {!ocDraft.requires_api_key && (
                      <span className="muted-sm">{tr("（可选 · 本地接口可免填）", "(Optional for local endpoints)")}</span>
                    )}
                  </label>
                  {ocEditingKeyInfo.has_key && (
                    <span className="tag-chip mono oc-prov-key-saved">
                      {tr(`已保存 ${ocEditingKeyInfo.masked_key}`, `Saved ${ocEditingKeyInfo.masked_key}`)}
                    </span>
                  )}
                </div>
                <div className="oc-prov-key-input-row">
                  <input
                    type={ocShowKey ? "text" : "password"}
                    autoComplete="new-password"
                    value={ocDraft.api_key}
                    disabled={Boolean(ocDraft.clear_api_key)}
                    onChange={(e) =>
                      setOcDraft((d) => ({ ...d, api_key: e.target.value, clear_api_key: false }))
                    }
                    placeholder={
                      ocEditingKeyInfo.has_key
                        ? tr(
                            `已保存 (${ocEditingKeyInfo.masked_key})，留空保留原密钥`,
                            `Saved (${ocEditingKeyInfo.masked_key}); leave blank to keep`
                          )
                        : ocDraft.requires_api_key
                        ? "sk-..."
                        : tr("本地免 Key，可留空", "Optional — leave blank if keyless")
                    }
                    style={{ flex: 1, minWidth: 0 }}
                  />
                  <button
                    type="button"
                    className="btn btn-xs btn-ghost"
                    title={ocShowKey ? tr("隐藏密钥", "Hide key") : tr("显示密钥", "Show key")}
                    onClick={() => setOcShowKey((v) => !v)}
                  >
                    <Icon name={ocShowKey ? "eye-off" : "eye"} size={13} />
                  </button>
                </div>
                {ocEditingKeyInfo.has_key && (
                  <label className="oc-prov-clear-key-row">
                    <input
                      type="checkbox"
                      checked={Boolean(ocDraft.clear_api_key)}
                      onChange={(e) =>
                        setOcDraft((d) => ({
                          ...d,
                          clear_api_key: e.target.checked,
                          api_key: e.target.checked ? "" : d.api_key,
                        }))
                      }
                    />
                    <span className="muted-sm">
                      {tr("保存时显式清空已存储的 API Key", "Explicitly clear stored API key on save")}
                    </span>
                  </label>
                )}
              </div>

              <div>
                <label className="field-label">{tr("模型列表（标签式增删）", "Models (Tag List)")}</label>
                <div className="oc-prov-model-tags">
                  {(ocDraft.models || []).length > 0 ? (
                    ocDraft.models.map((mid) => (
                      <span key={mid} className="oc-prov-model-chip">
                        <code className="mono">{mid}</code>
                        <button
                          type="button"
                          className="oc-prov-chip-del"
                          aria-label={tr(`移除模型 ${mid}`, `Remove model ${mid}`)}
                          onClick={() => handleRemoveOcModelTag(mid)}
                        >
                          <Icon name="close" size={10} />
                        </button>
                      </span>
                    ))
                  ) : (
                    <span className="muted-sm">
                      {tr("暂未添加模型，可下方手动输入或先「测试连通」自动发现。", "No models added yet; type below or run Test Connection to discover.")}
                    </span>
                  )}
                </div>
                <div className="oc-prov-model-add-row">
                  <input
                    type="text"
                    value={ocModelInput}
                    onChange={(e) => setOcModelInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        handleAddOcModelTag();
                      }
                    }}
                    placeholder={tr("输入模型 ID（回车添加，支持逗号分隔），如 deepseek-chat", "Enter model ID (press Enter; comma-separated supported)")}
                    style={{ flex: 1, minWidth: 0 }}
                  />
                  <button
                    type="button"
                    className="btn btn-xs btn-ghost"
                    onClick={() => handleAddOcModelTag()}
                  >
                    <Icon name="plus" size={12} /> {tr("添加", "Add")}
                  </button>
                </div>
              </div>

              {ocTestResult && (
                <div className={`oc-prov-test-box ${ocTestResult.ok ? "is-ok" : "is-err"}`}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    <Icon name={ocTestResult.ok ? "check" : "alert"} size={13} />
                    <span>{ocTestResult.ok ? ocTestResult.message : ocTestResult.error}</span>
                  </div>
                  {ocTestResult.ok && Array.isArray(ocTestResult.models_preview) && ocTestResult.models_preview.length > 0 && (
                    <div className="oc-prov-discovered">
                      <div className="oc-prov-discovered-head">
                        <span className="muted-sm">
                          {tr("点击下方发现的模型可直接加入列表：", "Click discovered models to add:")}
                        </span>
                        <button
                          type="button"
                          className="btn btn-xs btn-ghost"
                          onClick={() => handleAddOcModelTag(ocTestResult.models_preview.slice(0, 5).join(","))}
                        >
                          {tr("一键填入前 5 个", "Add top 5")}
                        </button>
                      </div>
                      <div className="oc-prov-discovered-chips">
                        {ocTestResult.models_preview.map((mid) => {
                          const exists = (ocDraft.models || []).includes(mid);
                          return (
                            <button
                              key={mid}
                              type="button"
                              className={`oc-prov-discover-chip ${exists ? "is-added" : ""}`}
                              onClick={() => !exists && handleAddOcModelTag(mid)}
                            >
                              {exists ? <Icon name="check" size={10} /> : <Icon name="plus" size={10} />}
                              <span>{mid}</span>
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </div>
              )}

              <div className="oc-prov-form-actions">
                <button
                  type="button"
                  className="btn btn-xs btn-ghost"
                  disabled={ocTesting || !ocDraft.base_url.trim()}
                  onClick={handleTestOcProvider}
                >
                  <Icon name="radar" size={12} />{" "}
                  {ocTesting ? tr("测试中…", "Testing…") : tr("测试连通", "Test Connection")}
                </button>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                  <button
                    type="button"
                    className="btn btn-xs btn-ghost"
                    onClick={() => {
                      setOcFormOpen(false);
                      setOcEditingId("");
                      setOcTestResult(null);
                    }}
                  >
                    {tr("取消", "Cancel")}
                  </button>
                  <button type="submit" className="btn btn-xs btn-primary" disabled={ocSaving}>
                    <Icon name="save" size={12} />{" "}
                    {ocSaving ? tr("保存中…", "Saving…") : tr("保存并刷新模型", "Save & Refresh Models")}
                  </button>
                </div>
              </div>
            </form>
          )}

          {/* Configured Providers List */}
          {ocProviders.length > 0 ? (
            <div className="oc-prov-list">
              {ocProviders.map((prov) => {
                const enabled = prov.enabled !== false;
                return (
                  <div key={prov.id} className={`oc-prov-item ${enabled ? "" : "is-disabled"}`}>
                    <div className="oc-prov-item-top">
                      <div style={{ minWidth: 0, flex: "1 1 200px" }}>
                        <div className="oc-prov-item-title">
                          <span className={`eng-dot ${enabled ? "is-alive" : "is-missing"}`} />
                          <strong>{prov.name || prov.id}</strong>
                          <code className="tag-chip mono">{prov.id}</code>
                          {prov.has_key ? (
                            <span className="tag-chip mono oc-prov-key-saved">
                              {tr(`密钥 ${prov.masked_key}`, `Key ${prov.masked_key}`)}
                            </span>
                          ) : (
                            <span className="tag-chip">
                              {prov.requires_api_key
                                ? tr("未设密钥", "No Key")
                                : tr("免 Key", "Keyless")}
                            </span>
                          )}
                        </div>
                        <div className="oc-prov-item-url mono">{prov.base_url}</div>
                        {Array.isArray(prov.models) && prov.models.length > 0 && (
                          <div className="oc-prov-item-models">
                            {prov.models.slice(0, 6).map((m) => (
                              <span key={m} className="tag-chip mono">
                                {prov.id}/{m}
                              </span>
                            ))}
                            {prov.models.length > 6 && (
                              <span className="muted-sm">+{prov.models.length - 6}</span>
                            )}
                          </div>
                        )}
                      </div>
                      <div className="oc-prov-item-actions">
                        <button
                          type="button"
                          className="btn btn-xs btn-ghost"
                          disabled={ocSaving}
                          onClick={() => handleToggleOcProvider(prov)}
                        >
                          {enabled ? tr("停用", "Disable") : tr("启用", "Enable")}
                        </button>
                        <button
                          type="button"
                          className="btn btn-xs btn-ghost"
                          disabled={ocSaving}
                          onClick={() => openProviderEditorFromExisting(prov)}
                        >
                          <Icon name="edit" size={11} /> {tr("编辑", "Edit")}
                        </button>
                        <button
                          type="button"
                          className="btn btn-xs btn-ghost"
                          disabled={ocSaving}
                          onClick={() => handleDeleteOcProvider(prov)}
                        >
                          <Icon name="trash" size={11} /> {tr("删除", "Delete")}
                        </button>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          ) : (
            <div className="muted-sm">
              {ocProvidersLoading
                ? tr("正在读取已配置厂商…", "Loading configured providers…")
                : tr(
                    "尚未添加自定义 API 厂商。点选上方任意厂商预设胶囊即可一键填表配置。",
                    "No custom API providers yet. Click any preset pill above to get started."
                  )}
            </div>
          )}

          {ocNotice.text && (
            <div className="muted-sm" style={{ color: ocNotice.ok ? "var(--jade)" : "var(--coral)" }}>
              <Icon name={ocNotice.ok ? "check" : "alert"} size={12} /> {ocNotice.text}
            </div>
          )}
        </div>
      ) : (
        <div className="card-block subtle oc-prov-shortcut">
          <div style={{ minWidth: 0, flex: "1 1 200px" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
              <Icon name="plug" size={13} />
              <strong style={{ fontSize: 12.5 }}>
                {tr("OpenCode 自定义 API 模型厂商（Grok / DeepSeek / Qwen / GLM / Kimi / Ollama …）", "OpenCode Custom API Providers (Grok / DeepSeek / Qwen / GLM / Kimi / Ollama …)")}
              </strong>
              {ocProviders.length > 0 && (
                <span className="tag-chip mono">
                  {tr(`已配 ${ocProviders.length} 个`, `${ocProviders.length} configured`)}
                </span>
              )}
            </div>
          </div>
          <button
            type="button"
            className="btn btn-xs btn-ghost"
            onClick={() => {
              setActiveEng("opencode");
            }}
          >
            {tr("前往配置 →", "Configure →")}
          </button>
        </div>
      )}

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
