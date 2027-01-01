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

/**
 * Refined monochrome-first geometric SVG emblems for engines.
 * Uses currentColor + subtle accent token class so Light (Xuan Paper) and Dark (Ink Obsidian)
 * themes stay crisp, restrained, and cohesive without emoji clutter.
 */
function EngineMark({ engineId, size = 16 }) {
  const id = String(engineId || "agy").trim().toLowerCase();
  const glyphs = {
    agy: (
      <>
        <polygon points="12,2.6 20,7.2 20,16.8 12,21.4 4,16.8 4,7.2" fill="currentColor" fillOpacity="0.11" />
        <path d="M12 6.8 L13.4 10.6 L17.2 12 L13.4 13.4 L12 17.2 L10.6 13.4 L6.8 12 L10.6 10.6 Z" fill="currentColor" stroke="none" />
      </>
    ),
    codex: (
      <>
        <rect x="3.5" y="3.5" width="17" height="17" rx="4.5" fill="currentColor" fillOpacity="0.1" />
        <polyline points="8.5,9 11.5,12 8.5,15" />
        <line x1="13" y1="15" x2="16.2" y2="15" />
      </>
    ),
    opencode: (
      <>
        <path d="M8.5 7 L4.2 12 L8.5 17" />
        <path d="M15.5 7 L19.8 12 L15.5 17" />
        <line x1="13.6" y1="5.8" x2="10.4" y2="18.2" />
      </>
    ),
    kiro: (
      <>
        <path d="M6.5 19.5 V10.5 A5.5 5.5 0 0 1 17.5 10.5 V19.5 L14.8 17.3 L12 19.5 L9.2 17.3 Z" fill="currentColor" fillOpacity="0.11" />
        <circle cx="10" cy="10.6" r="1.15" fill="currentColor" stroke="none" />
        <circle cx="14" cy="10.6" r="1.15" fill="currentColor" stroke="none" />
      </>
    ),
    claude: (
      <>
        <line x1="12" y1="3.4" x2="12" y2="20.6" />
        <line x1="3.4" y1="12" x2="20.6" y2="12" />
        <line x1="5.9" y1="5.9" x2="18.1" y2="18.1" />
        <line x1="18.1" y1="5.9" x2="5.9" y2="18.1" />
        <circle cx="12" cy="12" r="2.6" fill="var(--bg-card)" stroke="currentColor" />
      </>
    ),
    gemini: (
      <>
        <path d="M12 3.2 C13.2 8.4 15.6 10.8 20.8 12 C15.6 13.2 13.2 15.6 12 20.8 C10.8 15.6 8.4 13.2 3.2 12 C8.4 10.8 10.8 8.4 12 3.2 Z" fill="currentColor" fillOpacity="0.14" />
      </>
    ),
    qwen: (
      <>
        <polygon points="12,3.4 20.2,8.1 12,12.8 3.8,8.1" fill="currentColor" fillOpacity="0.14" />
        <polyline points="4.4,12.6 12,17 19.6,12.6" />
        <polyline points="4.4,16.4 12,20.6 19.6,16.4" />
      </>
    ),
  };

  return (
    <span className={`eng-emblem is-${id}`} aria-hidden="true">
      <svg
        width={size}
        height={size}
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
      >
        {glyphs[id] || glyphs.opencode}
      </svg>
    </span>
  );
}

/**
 * Crisp inline vector emblem / subtle geometric mark for OpenAI-compatible API providers.
 */
function ProviderMark({ providerId, presetId, size = 14 }) {
  const key = String(presetId || providerId || "custom").trim().toLowerCase();
  const glyphs = {
    xai: (
      <>
        <line x1="5.2" y1="18.8" x2="18.8" y2="5.2" />
        <line x1="6.4" y1="5.8" x2="11.2" y2="10.6" />
        <line x1="13.2" y1="12.6" x2="18.2" y2="18.2" />
      </>
    ),
    openrouter: (
      <>
        <circle cx="5.5" cy="12" r="2.2" />
        <circle cx="18.5" cy="6.5" r="2.2" />
        <circle cx="18.5" cy="17.5" r="2.2" />
        <path d="M7.7 12 H11.5 C13.5 12 14.2 6.5 16.3 6.5" />
        <path d="M11.5 12 C13.5 12 14.2 17.5 16.3 17.5" />
      </>
    ),
    openai: (
      <>
        <polygon points="12,3.4 19.4,7.7 19.4,16.3 12,20.6 4.6,16.3 4.6,7.7" fill="currentColor" fillOpacity="0.1" />
        <circle cx="12" cy="12" r="3" />
      </>
    ),
    deepseek: (
      <>
        <path d="M4.2 14.2 C6.8 8.4 12.6 6.2 18.8 8.2 C16.6 11.4 16.4 14.8 18.6 17 C13.4 18.6 7.4 17.6 4.2 14.2 Z" fill="currentColor" fillOpacity="0.12" />
        <circle cx="12.6" cy="11.6" r="1.2" fill="currentColor" stroke="none" />
      </>
    ),
    qwen: (
      <>
        <circle cx="11.5" cy="11.5" r="6.8" fill="currentColor" fillOpacity="0.1" />
        <line x1="15.2" y1="15.2" x2="20" y2="20" />
        <circle cx="11.5" cy="11.5" r="2.3" />
      </>
    ),
    zhipu: (
      <>
        <polyline points="5.5,6.2 18.5,6.2 5.5,17.8 18.5,17.8" />
      </>
    ),
    moonshot: (
      <>
        <path d="M17.8 14.8 A7 7 0 1 1 10.6 4.4 A5.6 5.6 0 0 0 17.8 14.8 Z" fill="currentColor" fillOpacity="0.13" />
      </>
    ),
    minimax: (
      <>
        <polyline points="4,16.5 7.5,7.5 12,14.5 16.5,7.5 20,16.5" />
      </>
    ),
    ollama: (
      <>
        <rect x="4.8" y="6.8" width="14.4" height="12.2" rx="4.2" fill="currentColor" fillOpacity="0.1" />
        <line x1="9" y1="6.8" x2="8.2" y2="3.8" />
        <line x1="15" y1="6.8" x2="15.8" y2="3.8" />
        <circle cx="9.6" cy="12.6" r="1.15" fill="currentColor" stroke="none" />
        <circle cx="14.4" cy="12.6" r="1.15" fill="currentColor" stroke="none" />
      </>
    ),
    lmstudio: (
      <>
        <rect x="4" y="4.5" width="16" height="11.5" rx="2.5" fill="currentColor" fillOpacity="0.1" />
        <line x1="8.5" y1="19.5" x2="15.5" y2="19.5" />
        <line x1="12" y1="16" x2="12" y2="19.5" />
        <polyline points="8.8,8.5 11.2,10.3 8.8,12.1" />
        <line x1="12.8" y1="12.1" x2="15.4" y2="12.1" />
      </>
    ),
    custom: (
      <>
        <line x1="4.5" y1="8" x2="19.5" y2="8" />
        <circle cx="9" cy="8" r="2.1" fill="var(--bg-card)" />
        <line x1="4.5" y1="16" x2="19.5" y2="16" />
        <circle cx="15" cy="16" r="2.1" fill="var(--bg-card)" />
      </>
    ),
  };

  const matched = glyphs[key];
  if (matched) {
    return (
      <span className={`oc-prov-mark is-${key}`} aria-hidden="true">
        <svg
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.9"
          strokeLinecap="round"
          strokeLinejoin="round"
        >
          {matched}
        </svg>
      </span>
    );
  }
  const monogram = String(providerId || "?").replace(/[^a-zA-Z0-9]/g, "").slice(0, 2).toUpperCase() || "AI";
  return (
    <span className="oc-prov-mark is-custom oc-prov-monogram" aria-hidden="true">
      {monogram}
    </span>
  );
}

/**
 * Refined pill toggle switch matching Swarmunity studio palette.
 */
function StudioSwitch({ checked, disabled = false, onChange, ariaLabel }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={Boolean(checked)}
      aria-label={ariaLabel}
      disabled={disabled}
      className={`eng-switch ${checked ? "is-on" : ""}`}
      onClick={(e) => {
        e.stopPropagation();
        if (!disabled) onChange?.(!checked);
      }}
    >
      <span className="eng-switch-thumb" />
    </button>
  );
}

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
  const [installTargetEng, setInstallTargetEng] = useState("");
  const [installLoading, setInstallLoading] = useState(false);
  const [installSending, setInstallSending] = useState(false);
  const [installMsg, setInstallMsg] = useState({ ok: false, text: "" });
  const [installPreviewOpen, setInstallPreviewOpen] = useState(false);

  // Remote SSH hosts state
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

  // Global overview metrics
  const overviewStats = useMemo(() => {
    let enabled = 0;
    let installed = 0;
    let running = 0;
    for (const e of engineEntries) {
      const d = diagnostics?.[e.id] || {};
      const cfg = engineSettings?.[e.id];
      const isEn = cfg ? cfg.enabled !== false : e.enabled !== false;
      const isAl = Boolean(d.alive ?? e.alive);
      const isIn = Boolean(d.installed ?? e.installed ?? isAl);
      if (isEn) enabled += 1;
      if (isIn) installed += 1;
      if (isAl && isEn) running += 1;
    }
    return {
      total: engineEntries.length,
      enabled,
      installed,
      running,
      providers: ocProviders.length,
    };
  }, [engineEntries, diagnostics, engineSettings, ocProviders.length]);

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
  const ocDiag = diagnostics?.opencode || {};
  const ocSnapEntry = engineEntries.find((e) => e.id === "opencode") || {};
  const ocInstalled = Boolean(ocDiag.installed ?? ocSnapEntry.installed);
  const ocAlive = Boolean(ocDiag.alive ?? ocSnapEntry.alive);

  useEffect(() => {
    setCwdDraft(String(curCfg.default_cwd || ""));
    setSaveNotice("");
    setSaveError("");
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

  const patchEngine = async (engId, patchObj) => {
    setSaveNotice("");
    setSaveError("");
    const d = diagnostics?.[engId] || {};
    const entry = engineEntries.find((e) => e.id === engId) || {};
    const runCnt = Number(d.running_sessions ?? entry.sessions?.running ?? 0);
    const ok = await onUpdateEngine?.(engId, patchObj);
    if (ok) {
      setSaveNotice(tr("已保存", "Saved"));
      setTimeout(() => setSaveNotice(""), 1800);
    } else if ("enabled" in patchObj && patchObj.enabled === false && runCnt > 0) {
      setSaveError(
        tr(
          `${engineDisplayName(engId, snapshot)} 当前有 ${runCnt} 个运行中会话，已阻止停用（HTTP 409）`,
          `Blocked: ${runCnt} running session(s) active on ${engineDisplayName(engId, snapshot)} (HTTP 409)`
        )
      );
    }
  };

  const patchCur = (patchObj) => patchEngine(activeEng, patchObj);

  const handleRefreshCatalog = async (engId = activeEng) => {
    if (engId === "codex") {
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
    } else if (engId === "opencode") {
      await onRefreshOpenCodeModels?.(true);
      setSaveNotice(tr("已刷新 OpenCode 模型目录", "OpenCode model catalog refreshed"));
    }
  };

  const handleOpenInstallPreview = async (targetEngId = activeEng) => {
    const engId = String(targetEngId || activeEng).trim().toLowerCase();
    if (installPreviewOpen && installGuide?.engine_id === engId) {
      setInstallPreviewOpen(false);
      return;
    }
    setInstallTargetEng(engId);
    setInstallLoading(true);
    setInstallMsg({ ok: false, text: "" });
    try {
      const uiLang = String(lang || "zh").toLowerCase().startsWith("en") ? "en" : "zh";
      const res = await api(
        `/api/engines/${encodeURIComponent(engId)}/install-guide?lang=${encodeURIComponent(uiLang)}`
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
          engine_id: installGuide.engine_id || installTargetEng || activeEng,
          lang: uiLang,
          confirm: true,
        }),
      });
      setInstallMsg({
        ok: true,
        text: tr(
          "已将官方白名单安装指令发送给常驻助理！安装完成后点「重新检测」刷新状态。",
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

  // --- OpenCode Custom API Provider Wizard Handlers ---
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

  const handleToggleOcProvider = async (prov, nextEnabled) => {
    if (ocSaving) return;
    setOcSaving(true);
    setOcNotice({ ok: false, text: "" });
    try {
      const res = await patchOpenCodeProvider(prov.id, { enabled: Boolean(nextEnabled) });
      if (Array.isArray(res?.providers)) {
        setOcProviders(res.providers);
      } else {
        await loadOpenCodeProviders();
      }
      setOcNotice({
        ok: true,
        text:
          res?.reload?.message ||
          (nextEnabled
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

  // --- Remote SSH Hosts Handlers ---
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

  const presetShortLabel = (preset) => {
    const id = String(preset?.id || "");
    const zhMap = {
      xai: "Grok",
      openrouter: "OpenRouter",
      openai: "OpenAI",
      deepseek: "DeepSeek",
      qwen: "Qwen",
      zhipu: "GLM 智谱",
      moonshot: "Kimi",
      minimax: "MiniMax",
      ollama: "Ollama",
      lmstudio: "LM Studio",
      custom: "自定义",
    };
    const enMap = {
      xai: "Grok",
      openrouter: "OpenRouter",
      openai: "OpenAI",
      deepseek: "DeepSeek",
      qwen: "Qwen",
      zhipu: "GLM",
      moonshot: "Kimi",
      minimax: "MiniMax",
      ollama: "Ollama",
      lmstudio: "LM Studio",
      custom: "Custom",
    };
    return tr(zhMap[id] || preset?.name || id, enMap[id] || preset?.name || id);
  };

  const activeError = String(curDiag.error || meta.error || "").trim();

  return (
    <div className="eng-panel">
      {/* 1. Compact Studio Overview Bar */}
      <div className="eng-overview-bar">
        <div className="eng-overview-metrics">
          <div className="eng-metric">
            <span className="eng-metric-label">{tr("已启用", "Enabled")}</span>
            <strong className="eng-metric-val">
              <span>
                {overviewStats.enabled}
                <span className="eng-metric-sub">/{overviewStats.total}</span>
              </span>
            </strong>
          </div>
          <span className="eng-metric-sep" aria-hidden="true" />
          <div className="eng-metric">
            <span className="eng-metric-label">{tr("已安装", "Installed")}</span>
            <strong className="eng-metric-val">{overviewStats.installed}</strong>
          </div>
          <span className="eng-metric-sep" aria-hidden="true" />
          <div className="eng-metric">
            <span className="eng-metric-label">{tr("运行中", "Running")}</span>
            <strong className={`eng-metric-val ${overviewStats.running > 0 ? "is-live" : ""}`}>
              {overviewStats.running > 0 && <span className="eng-dot is-alive is-breathing" />}
              {overviewStats.running}
            </strong>
          </div>
          <span className="eng-metric-sep" aria-hidden="true" />
          <div className="eng-metric">
            <span className="eng-metric-label">{tr("API 厂商", "Providers")}</span>
            <strong className="eng-metric-val">{overviewStats.providers}</strong>
          </div>
        </div>
        <button
          type="button"
          className="btn btn-xs btn-ghost eng-reprobe-btn"
          disabled={loading}
          onClick={() => onRefreshProbe?.(true)}
        >
          <Icon name="radar" size={12} />
          <span>{loading ? tr("检测中…", "Probing…") : tr("重新检测", "Re-probe")}</span>
        </button>
      </div>

      {/* 2. Local Engines 2-Column Studio Card Grid */}
      <section className="eng-section">
        <div className="eng-section-head">
          <div className="eng-section-title">
            <span>{tr("本机托管引擎", "Local Managed Engines")}</span>
            <span className="eng-section-hint">
              {tr("点选卡片配置默认参数 · 开关免重启即时生效", "Select a card to edit defaults · toggles apply live")}
            </span>
          </div>
          {(saveNotice || saveError) && (
            <span className={`eng-inline-feedback ${saveError ? "is-err" : "is-ok"}`}>
              <Icon name={saveError ? "alert" : "check"} size={12} />
              <span>{saveError || saveNotice}</span>
            </span>
          )}
        </div>

        <div className="eng-card-grid" role="tablist" aria-label={tr("托管引擎网格", "Managed Engines Grid")}>
          {engineEntries.map((e) => {
            const d = diagnostics?.[e.id] || {};
            const cfg = engineSettings?.[e.id];
            const isEnabled = cfg ? cfg.enabled !== false : e.enabled !== false;
            const alive = Boolean(d.alive ?? e.alive);
            const installed = Boolean(d.installed ?? e.installed ?? alive);
            const pid = d.pid ?? e.pid ?? null;
            const version = String(d.version || "").trim();
            const errText = String(d.error || e.error || "").trim();
            const proto = String(d.protocol || e.protocol || "acp");
            const activeSess = Number(d.active_sessions ?? e.sessions?.active ?? 0);
            const runningSess = Number(d.running_sessions ?? e.sessions?.running ?? 0);
            const modelCount = getEngineModels(snapshot, e.id, null, e.id === "opencode" ? opencodeModels : null).length;
            const isSelected = activeEng === e.id;

            let stateKey = "missing";
            let stateText = tr("未安装", "Not Installed");
            if (!isEnabled) {
              stateKey = "disabled";
              stateText = tr("已停用 · 只读", "Disabled");
            } else if (errText) {
              stateKey = "error";
              stateText = tr("异常隔离", "Isolated Error");
            } else if (alive) {
              stateKey = "alive";
              stateText = pid ? tr(`运行中 · PID ${pid}`, `Running · PID ${pid}`) : tr("运行中", "Running");
            } else if (installed) {
              stateKey = "ready";
              stateText = version ? tr(`已就绪 · ${version}`, `Ready · ${version}`) : tr("已就绪 · 待命", "Ready · Standby");
            }

            return (
              <div
                key={e.id}
                role="tab"
                tabIndex={0}
                aria-selected={isSelected}
                className={`eng-card is-state-${stateKey} ${isSelected ? "is-selected" : ""}`}
                onClick={() => setActiveEng(e.id)}
                onKeyDown={(ev) => {
                  if (ev.key === "Enter" || ev.key === " ") {
                    ev.preventDefault();
                    setActiveEng(e.id);
                  }
                }}
              >
                <div className="eng-card-body">
                  <div className="eng-card-top">
                    <div className="eng-card-id">
                      <EngineMark engineId={e.id} size={16} />
                      <div className="eng-card-name-wrap">
                        <div className="eng-card-name-row">
                          <strong className="eng-card-name">{engineDisplayName(e.id, snapshot)}</strong>
                          <span className={`eng-proto-badge is-${proto}`}>{engineProtocolLabel(proto)}</span>
                        </div>
                        <div className={`eng-state-line is-${stateKey}`}>
                          <span
                            className={`eng-dot is-${stateKey === "disabled" ? "missing" : stateKey} ${
                              stateKey === "alive" ? "is-breathing" : ""
                            }`}
                          />
                          <span className="eng-state-text" title={stateText}>
                            {stateText}
                          </span>
                        </div>
                      </div>
                    </div>
                    <StudioSwitch
                      checked={isEnabled}
                      ariaLabel={tr(`切换 ${engineDisplayName(e.id, snapshot)} 启用状态`, `Toggle ${engineDisplayName(e.id, snapshot)}`)}
                      onChange={(nextVal) => patchEngine(e.id, { enabled: nextVal })}
                    />
                  </div>

                  <div className="eng-card-stats">
                    <span>
                      {tr(`活跃会话 ${activeSess}`, `${activeSess} active`)}
                      {runningSess > 0 ? tr(` (${runningSess} 运行)`, ` (${runningSess} live)`) : ""}
                    </span>
                    <span className="eng-stat-dot" aria-hidden="true">·</span>
                    <span>{tr(`模型 ${modelCount}`, `${modelCount} models`)}</span>
                  </div>

                  {errText && (
                    <div className="eng-card-err" title={errText}>
                      <Icon name="alert" size={11} />
                      <span>{errText}</span>
                    </div>
                  )}
                </div>

                <div className="eng-card-foot">
                  <div className="eng-card-roles">
                    <span className="eng-role-pill">{tr("会话", "Chat")}</span>
                    {e.supports_assistant && <span className="eng-role-pill">{tr("助理", "Asst")}</span>}
                    {e.supports_usage_monitor && <span className="eng-role-pill">{tr("额度", "Usage")}</span>}
                  </div>
                  <div className="eng-card-actions">
                    {!installed && !alive ? (
                      <button
                        type="button"
                        className="eng-install-link-btn"
                        disabled={installLoading && installTargetEng === e.id}
                        onClick={(ev) => {
                          ev.stopPropagation();
                          setActiveEng(e.id);
                          handleOpenInstallPreview(e.id);
                        }}
                      >
                        <Icon name="bot" size={11} />
                        <span>
                          {installLoading && installTargetEng === e.id
                            ? tr("读取中…", "Loading…")
                            : tr("让助理帮我安装", "Install via Asst")}
                        </span>
                      </button>
                    ) : (
                      <>
                        {(e.id === "codex" || e.id === "opencode") && (
                          <button
                            type="button"
                            className="eng-micro-btn"
                            title={tr("刷新模型目录", "Refresh model catalog")}
                            disabled={(e.id === "codex" && codexRefreshing) || (e.id === "opencode" && opencodeModelsLoading)}
                            onClick={(ev) => {
                              ev.stopPropagation();
                              setActiveEng(e.id);
                              handleRefreshCatalog(e.id);
                            }}
                          >
                            <Icon name="refresh" size={11} />
                          </button>
                        )}
                        <span className={`eng-select-hint ${isSelected ? "is-active" : ""}`}>
                          {isSelected ? tr("配置中", "Active") : tr("默认参数", "Defaults")}
                        </span>
                      </>
                    )}
                  </div>
                </div>
              </div>
            );
          })}
        </div>

        {/* Whitelisted Assistant Install Confirmation Drawer */}
        {installPreviewOpen && installGuide && (
          <div className="eng-install-preview" role="region" aria-label={tr("安装指令确认预览", "Install Command Preview")}>
            <div className="eng-install-preview-head">
              <div style={{ display: "flex", alignItems: "center", gap: 7, flexWrap: "wrap", minWidth: 0 }}>
                <EngineMark engineId={installGuide.engine_id} size={14} />
                <strong>
                  {tr(
                    `官方白名单安装确认 · ${installGuide.engine_name}`,
                    `Whitelisted Install Preview · ${installGuide.engine_name}`
                  )}
                </strong>
                <span className="eng-proto-badge">{installGuide.os_label}</span>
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
              <div className="eng-install-cmd-list">
                {(installGuide.install_commands || []).map((cmd, idx) => (
                  <code key={idx} className="eng-install-cmd-line">
                    {cmd}
                  </code>
                ))}
              </div>
              <div className="eng-install-inline-meta">
                <span className="muted-sm">
                  {tr("校验命令：", "Verify: ")}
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

            <pre className="eng-install-prompt-pre">{installGuide.assistant_prompt}</pre>

            <div className="eng-install-preview-actions">
              <button
                type="button"
                className="btn btn-xs btn-primary"
                disabled={installSending}
                onClick={handleDispatchInstallAssist}
              >
                <Icon name="send" size={12} />
                <span>{installSending ? tr("发送中…", "Sending…") : tr("确认发给助理", "Confirm & Send")}</span>
              </button>
              <button type="button" className="btn btn-xs btn-ghost" onClick={handleCopyInstallPrompt}>
                <Icon name="copy" size={12} />
                <span>{tr("复制提示词", "Copy Prompt")}</span>
              </button>
              <button type="button" className="btn btn-xs btn-ghost" onClick={() => setInstallPreviewOpen(false)}>
                {tr("收起", "Close")}
              </button>
            </div>
          </div>
        )}

        {installMsg.text && (
          <div className={`eng-inline-feedback ${installMsg.ok ? "is-ok" : "is-err"}`}>
            <Icon name={installMsg.ok ? "check" : "alert"} size={12} />
            <span>{installMsg.text}</span>
          </div>
        )}
      </section>

      {/* 3. Selected Engine Defaults Configuration Card */}
      <section className="eng-studio-card">
        <div className="eng-studio-head">
          <div className="eng-studio-head-left">
            <EngineMark engineId={activeEng} size={15} />
            <div style={{ minWidth: 0 }}>
              <div className="eng-studio-title">
                <strong>
                  {tr(
                    `${engineDisplayName(activeEng, snapshot)} · 新建会话默认参数`,
                    `${engineDisplayName(activeEng, snapshot)} · Session Defaults`
                  )}
                </strong>
              </div>
              <div className="eng-studio-sub mono" title={curDiag.binary_path || ""}>
                {curDiag.binary_path || tr(meta.desc_zh || "尚未检测到本机可执行文件", meta.desc_en || "CLI not detected in PATH")}
              </div>
            </div>
          </div>
          {(activeEng === "codex" || activeEng === "opencode") && (
            <button
              type="button"
              className="btn btn-xs btn-ghost"
              disabled={codexRefreshing || opencodeModelsLoading}
              onClick={() => handleRefreshCatalog(activeEng)}
            >
              <Icon name="refresh" size={12} />
              <span>
                {codexRefreshing || opencodeModelsLoading ? tr("刷新中…", "Refreshing…") : tr("刷新模型", "Refresh Models")}
              </span>
            </button>
          )}
        </div>

        {activeError && (
          <div className="eng-error-banner" role="alert">
            <Icon name="alert" size={13} />
            <span>
              {tr("单引擎故障隔离：", "Isolated Notice: ")}
              {activeError}
            </span>
          </div>
        )}

        <div className="eng-form-grid">
          <div className="eng-field">
            <label className="field-label">{tr("默认模型", "Default Model")}</label>
            <select
              value={curCfg.default_model || ""}
              onChange={(e) => patchCur({ default_model: e.target.value, default_effort: "" })}
            >
              <option value="">
                {tr(`跟随 ${engineDisplayName(activeEng, snapshot)} 默认`, `Follow ${engineDisplayName(activeEng, snapshot)} default`)}
              </option>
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

          <div className="eng-field">
            <label className="field-label">{tr("默认权限 / 沙箱模式", "Default Permission / Sandbox")}</label>
            <select value={curCfg.default_mode || ""} onChange={(e) => patchCur({ default_mode: e.target.value })}>
              {modes.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name}
                </option>
              ))}
            </select>
          </div>

          {efforts.length > 0 && (
            <div className="eng-field">
              <label className="field-label">{tr("默认推理强度", "Default Effort")}</label>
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

          <div className={`eng-field ${efforts.length > 0 ? "" : "is-span-2"}`}>
            <label className="field-label">{tr("默认工作目录（可选）", "Default Working Directory")}</label>
            <div className="eng-input-inline">
              <input
                type="text"
                value={cwdDraft}
                onChange={(e) => setCwdDraft(e.target.value)}
                onBlur={() => {
                  if (cwdDraft.trim() !== String(curCfg.default_cwd || "")) {
                    patchCur({ default_cwd: cwdDraft.trim() });
                  }
                }}
                placeholder={tr("留空沿用最近目录，如 ~/workspace", "Leave blank to follow recent path")}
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

        <div className="eng-switch-list">
          <div className="eng-switch-row">
            <div className="eng-switch-copy">
              <div className="eng-switch-title">{tr("新建会话默认自动审批工具调用", "Auto-approve tool calls")}</div>
              <div className="muted-sm">
                {tr("关闭后，每次执行命令或改动文件前都会先弹窗确认。", "When off, tool calls prompt for approval before running.")}
              </div>
            </div>
            <StudioSwitch
              checked={curCfg.default_auto_approve !== false}
              ariaLabel={tr("默认自动审批工具调用", "Auto-approve tool calls")}
              onChange={(v) => patchCur({ default_auto_approve: v })}
            />
          </div>

          {codexFastTier && (
            <div className="eng-switch-row">
              <div className="eng-switch-copy">
                <div className="eng-switch-title">
                  {tr(`默认开启 ${codexFastTier.name || "Fast"} 快速模式`, `Enable ${codexFastTier.name || "Fast"} tier by default`)}
                </div>
                <div className="muted-sm">
                  {curCfg.default_model
                    ? tr("新建 Codex 会话时自动启用快速档位。", "Auto-applies fast service tier on new Codex sessions.")
                    : tr("需同时在上方选定支持的默认模型才会自动生效。", "Also select a supported Default Model above to auto-apply.")}
                </div>
              </div>
              <StudioSwitch
                checked={Boolean(curCfg.default_fast)}
                ariaLabel={tr("默认开启快速模式", "Enable fast mode")}
                onChange={(v) => patchCur({ default_fast: v })}
              />
            </div>
          )}
        </div>
      </section>

      {/* 4. OpenCode Custom OpenAI-Compatible API Provider Wizard */}
      <section className="eng-studio-card oc-studio-card">
        <div className="eng-studio-head">
          <div className="eng-studio-head-left">
            <EngineMark engineId="opencode" size={15} />
            <div style={{ minWidth: 0 }}>
              <div className="eng-studio-title">
                <strong>{tr("OpenCode 自定义 API 厂商", "OpenCode Custom API Providers")}</strong>
                <span className="eng-proto-badge is-acp">OpenAI-Compatible</span>
              </div>
              <div className="eng-studio-sub">
                {tr(
                  "密钥独立落盘 0600 隔离存储，仅经环境变量注入，零改动 ~/.config/opencode/",
                  "Keys isolated at 0600 and injected via env only; ~/.config/opencode/ untouched"
                )}
              </div>
            </div>
          </div>
          <button
            type="button"
            className={`btn btn-xs ${ocFormOpen ? "btn-ghost" : "btn-primary"}`}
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
              tr("收起表单", "Close Form")
            ) : (
              <>
                <Icon name="plus" size={12} />
                <span>{tr("添加厂商", "Add Provider")}</span>
              </>
            )}
          </button>
        </div>

        {/* Friendly non-blocking notice if OpenCode CLI is not installed yet */}
        {!ocInstalled && !ocAlive && (
          <div className="oc-uninstall-strip">
            <div style={{ minWidth: 0, flex: "1 1 200px" }}>
              <span className="oc-uninstall-title">
                <Icon name="alert" size={12} />{" "}
                {tr("本机尚未安装 OpenCode CLI", "OpenCode CLI not installed yet")}
              </span>
              <span className="muted-sm">
                {" · "}
                {tr("现在即可预配厂商与密钥，安装后自动生效。", "Pre-configure providers now; active once installed.")}
              </span>
            </div>
            <button
              type="button"
              className="eng-install-link-btn"
              disabled={installLoading && installTargetEng === "opencode"}
              onClick={() => handleOpenInstallPreview("opencode")}
            >
              <Icon name="bot" size={11} />
              <span>{tr("让助理帮我安装 OpenCode", "Install OpenCode")}</span>
            </button>
          </div>
        )}

        {/* Horizontal-Scrollable / Clean Preset Capsule Rail */}
        {ocPresets.length > 0 && (
          <div className="oc-preset-rail-wrap">
            <div className="oc-preset-rail" role="list" aria-label={tr("常用厂商预设", "Provider Presets")}>
              {ocPresets.map((preset) => {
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
                    role="listitem"
                    className={`oc-preset-chip ${isSelected ? "is-selected" : ""} ${saved ? "is-configured" : ""}`}
                    onClick={() => handleSelectOcPreset(preset)}
                    title={preset.base_url || tr("自定义 OpenAI 兼容接口", "Custom OpenAI-compatible API")}
                  >
                    <ProviderMark providerId={preset.id} presetId={preset.id} size={13} />
                    <span>{presetShortLabel(preset)}</span>
                    {saved && (
                      <span
                        className={`eng-dot ${saved.enabled !== false ? "is-alive" : "is-missing"}`}
                        aria-hidden="true"
                      />
                    )}
                  </button>
                );
              })}
            </div>
          </div>
        )}

        {/* Configured Providers Studio Rows */}
        {ocProviders.length > 0 ? (
          <div className="oc-provider-list">
            {ocProviders.map((prov) => {
              const enabled = prov.enabled !== false;
              const isEditingThis = ocFormOpen && ocEditingId === prov.id;
              return (
                <div
                  key={prov.id}
                  className={`oc-provider-row ${enabled ? "" : "is-disabled"} ${isEditingThis ? "is-editing" : ""}`}
                >
                  <div className="oc-provider-main">
                    <ProviderMark providerId={prov.id} presetId={prov.preset_id} size={15} />
                    <div className="oc-provider-info">
                      <div className="oc-provider-title-line">
                        <strong className="oc-provider-name">{prov.name || prov.id}</strong>
                        <code className="oc-provider-id">{prov.id}</code>
                        {prov.has_key ? (
                          <span className="oc-key-pill is-saved">
                            <Icon name="shield" size={10} />
                            <span>{prov.masked_key}</span>
                          </span>
                        ) : (
                          <span className="oc-key-pill">
                            {prov.requires_api_key ? tr("未设密钥", "No Key") : tr("本地免 Key", "Keyless")}
                          </span>
                        )}
                      </div>
                      <div className="oc-provider-url mono" title={prov.base_url}>
                        {prov.base_url}
                      </div>
                      {Array.isArray(prov.models) && prov.models.length > 0 && (
                        <div className="oc-provider-models">
                          {prov.models.slice(0, 5).map((m) => (
                            <span key={m} className="oc-model-badge mono">
                              {m}
                            </span>
                          ))}
                          {prov.models.length > 5 && (
                            <span className="oc-model-more">+{prov.models.length - 5}</span>
                          )}
                        </div>
                      )}
                    </div>
                  </div>
                  <div className="oc-provider-controls">
                    <StudioSwitch
                      checked={enabled}
                      disabled={ocSaving}
                      ariaLabel={tr(`启停厂商 ${prov.name || prov.id}`, `Toggle ${prov.name || prov.id}`)}
                      onChange={(nextVal) => handleToggleOcProvider(prov, nextVal)}
                    />
                    <button
                      type="button"
                      className="eng-micro-btn"
                      title={tr("编辑厂商", "Edit provider")}
                      disabled={ocSaving}
                      onClick={() => openProviderEditorFromExisting(prov)}
                    >
                      <Icon name="edit" size={12} />
                    </button>
                    <button
                      type="button"
                      className="eng-micro-btn is-danger"
                      title={tr("删除厂商", "Delete provider")}
                      disabled={ocSaving}
                      onClick={() => handleDeleteOcProvider(prov)}
                    >
                      <Icon name="trash" size={12} />
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        ) : (
          !ocFormOpen && (
            <div className="oc-empty-hint">
              {ocProvidersLoading
                ? tr("正在读取已配置厂商…", "Loading configured providers…")
                : tr("点选上方任意厂商胶囊（如 DeepSeek、Grok、Ollama）即可一键填表配置。", "Click any preset pill above (DeepSeek, Grok, Ollama…) to configure in seconds.")}
            </div>
          )
        )}

        {/* Studio Provider Configuration Drawer Form */}
        {ocFormOpen && (
          <form className="oc-wizard-form" onSubmit={handleSaveOcProvider}>
            <div className="oc-wizard-form-head">
              <div style={{ display: "flex", alignItems: "center", gap: 7, minWidth: 0 }}>
                <ProviderMark providerId={ocDraft.id || ocDraft.preset_id} presetId={ocDraft.preset_id} size={14} />
                <strong>
                  {ocEditingId
                    ? tr(`编辑 · ${ocDraft.name || ocEditingId}`, `Edit · ${ocDraft.name || ocEditingId}`)
                    : tr(`配置 · ${ocDraft.name || "自定义兼容接口"}`, `Configure · ${ocDraft.name || "Custom Provider"}`)}
                </strong>
              </div>
              <button
                type="button"
                className="eng-micro-btn"
                aria-label={tr("关闭表单", "Close form")}
                onClick={() => {
                  setOcFormOpen(false);
                  setOcEditingId("");
                  setOcTestResult(null);
                }}
              >
                <Icon name="close" size={12} />
              </button>
            </div>

            <div className="eng-form-grid">
              <div className="eng-field">
                <label className="field-label">{tr("厂商名称 *", "Display Name *")}</label>
                <input
                  type="text"
                  required
                  value={ocDraft.name}
                  onChange={(e) => setOcDraft((d) => ({ ...d, name: e.target.value }))}
                  placeholder={tr("例如：DeepSeek / 公司网关", "e.g. DeepSeek / Local Gateway")}
                />
              </div>
              <div className="eng-field">
                <label className="field-label">{tr("厂商 ID（模型前缀）*", "Provider ID *")}</label>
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
                  placeholder="deepseek / xai / ollama"
                  className="mono"
                />
              </div>

              <div className="eng-field is-span-2">
                <label className="field-label">{tr("Base URL（OpenAI 兼容地址）*", "Base URL *")}</label>
                <input
                  type="url"
                  required
                  value={ocDraft.base_url}
                  onChange={(e) => setOcDraft((d) => ({ ...d, base_url: e.target.value }))}
                  placeholder="https://api.deepseek.com/v1 或 http://127.0.0.1:11434/v1"
                  className="mono"
                />
              </div>

              <div className="eng-field is-span-2">
                <div className="oc-key-label-bar">
                  <label className="field-label" style={{ margin: 0 }}>
                    {tr("API Key", "API Key")}
                    {!ocDraft.requires_api_key && (
                      <span className="oc-field-opt">{tr(" · 可选免填", " · Optional")}</span>
                    )}
                  </label>
                  {ocEditingKeyInfo.has_key && (
                    <span className="oc-key-pill is-saved">
                      <Icon name="shield" size={10} />
                      <span>{tr(`已存 ${ocEditingKeyInfo.masked_key}`, `Saved ${ocEditingKeyInfo.masked_key}`)}</span>
                    </span>
                  )}
                </div>
                <div className="eng-input-inline">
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
                        ? tr(`已保存 (${ocEditingKeyInfo.masked_key})，留空保留原密钥`, `Saved (${ocEditingKeyInfo.masked_key}); leave blank to keep`)
                        : ocDraft.requires_api_key
                        ? "sk-..."
                        : tr("本地免 Key，可留空", "Leave blank if keyless")
                    }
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
                  <div className="oc-clear-key-bar">
                    <span className="muted-sm">{tr("保存时显式清空已存储密钥", "Clear stored API key on save")}</span>
                    <StudioSwitch
                      checked={Boolean(ocDraft.clear_api_key)}
                      ariaLabel={tr("清空已保存密钥", "Clear stored API key")}
                      onChange={(checked) =>
                        setOcDraft((d) => ({
                          ...d,
                          clear_api_key: checked,
                          api_key: checked ? "" : d.api_key,
                        }))
                      }
                    />
                  </div>
                )}
              </div>

              <div className="eng-field is-span-2">
                <label className="field-label">{tr("模型列表", "Models")}</label>
                <div className="oc-tag-composer">
                  {(ocDraft.models || []).length > 0 && (
                    <div className="oc-model-tags">
                      {ocDraft.models.map((mid) => (
                        <span key={mid} className="oc-model-chip">
                          <code className="mono">{mid}</code>
                          <button
                            type="button"
                            className="oc-chip-remove"
                            aria-label={tr(`移除 ${mid}`, `Remove ${mid}`)}
                            onClick={() => handleRemoveOcModelTag(mid)}
                          >
                            <Icon name="close" size={10} />
                          </button>
                        </span>
                      ))}
                    </div>
                  )}
                  <div className="eng-input-inline">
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
                      placeholder={tr("输入模型 ID 回车添加（支持逗号分隔），如 deepseek-chat", "Type model ID and press Enter (comma-separated)")}
                    />
                    <button type="button" className="btn btn-xs btn-ghost" onClick={() => handleAddOcModelTag()}>
                      <Icon name="plus" size={12} />
                      <span>{tr("添加", "Add")}</span>
                    </button>
                  </div>
                </div>
              </div>
            </div>

            {ocTestResult && (
              <div className={`oc-test-result ${ocTestResult.ok ? "is-ok" : "is-err"}`}>
                <div className="oc-test-result-head">
                  <Icon name={ocTestResult.ok ? "check" : "alert"} size={13} />
                  <span>{ocTestResult.ok ? ocTestResult.message : ocTestResult.error}</span>
                </div>
                {ocTestResult.ok && Array.isArray(ocTestResult.models_preview) && ocTestResult.models_preview.length > 0 && (
                  <div className="oc-discovered-wrap">
                    <div className="oc-discovered-bar">
                      <span className="muted-sm">{tr("点选发现的模型加入列表：", "Click discovered models to add:")}</span>
                      <button
                        type="button"
                        className="btn btn-xs btn-ghost"
                        onClick={() => handleAddOcModelTag(ocTestResult.models_preview.slice(0, 5).join(","))}
                      >
                        {tr("填入前 5 个", "Add top 5")}
                      </button>
                    </div>
                    <div className="oc-discovered-chips">
                      {ocTestResult.models_preview.map((mid) => {
                        const exists = (ocDraft.models || []).includes(mid);
                        return (
                          <button
                            key={mid}
                            type="button"
                            className={`oc-discover-chip ${exists ? "is-added" : ""}`}
                            onClick={() => !exists && handleAddOcModelTag(mid)}
                          >
                            <Icon name={exists ? "check" : "plus"} size={10} />
                            <span>{mid}</span>
                          </button>
                        );
                      })}
                    </div>
                  </div>
                )}
              </div>
            )}

            <div className="oc-wizard-form-foot">
              <button
                type="button"
                className="btn btn-xs btn-ghost"
                disabled={ocTesting || !ocDraft.base_url.trim()}
                onClick={handleTestOcProvider}
              >
                <Icon name="radar" size={12} />
                <span>{ocTesting ? tr("测试中…", "Testing…") : tr("测试连通", "Test Connection")}</span>
              </button>
              <div className="oc-wizard-foot-right">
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
                  <Icon name="save" size={12} />
                  <span>{ocSaving ? tr("保存中…", "Saving…") : tr("保存并刷新模型", "Save & Refresh")}</span>
                </button>
              </div>
            </div>
          </form>
        )}

        {ocNotice.text && (
          <div className={`eng-inline-feedback ${ocNotice.ok ? "is-ok" : "is-err"}`}>
            <Icon name={ocNotice.ok ? "check" : "alert"} size={12} />
            <span>{ocNotice.text}</span>
          </div>
        )}
      </section>

      {/* 5. Remote SSH Hosts Card (Cohesive Studio Style) */}
      <section className="eng-studio-card">
        <div className="eng-studio-head">
          <div className="eng-studio-head-left">
            <span className="eng-emblem is-ssh" aria-hidden="true">
              <Icon name="remote-host" size={15} />
            </span>
            <div style={{ minWidth: 0 }}>
              <div className="eng-studio-title">
                <strong>{tr("远程 SSH 主机", "Remote SSH Hosts")}</strong>
                {Array.isArray(sshHosts) && sshHosts.length > 0 && (
                  <span className="eng-proto-badge">{sshHosts.length}</span>
                )}
              </div>
              <div className="eng-studio-sub">
                {tr(
                  "免密 SSH 远程拉起 agy / Codex / OpenCode / Kiro 会话，远程机无需装 Swarmunity",
                  "Launch remote agy / Codex / OpenCode / Kiro sessions over passwordless SSH"
                )}
              </div>
            </div>
          </div>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap", flexShrink: 0 }}>
            <button type="button" className="btn btn-xs btn-ghost" disabled={sshBusy} onClick={handleLoadSshAliases}>
              {tr("导入 ~/.ssh/config", "Import Config")}
            </button>
            <button
              type="button"
              className={`btn btn-xs ${sshFormOpen ? "btn-ghost" : "btn-primary"}`}
              onClick={() => {
                setSshDraft({ id: "", label: "", target: "", port: "22", default_cwd: "", identity_file: "", proxy_jump: "" });
                setSshFormOpen((v) => !v);
                setSshMsg({ ok: false, text: "" });
              }}
            >
              {sshFormOpen ? (
                tr("收起", "Close")
              ) : (
                <>
                  <Icon name="plus" size={12} />
                  <span>{tr("添加主机", "Add Host")}</span>
                </>
              )}
            </button>
          </div>
        </div>

        {sshAliasesOpen && sshAliases.length > 0 && (
          <div className="ssh-alias-box">
            <div className="muted-sm" style={{ marginBottom: 5 }}>
              {tr("点选 ~/.ssh/config 别名自动填入：", "Click an alias from ~/.ssh/config:")}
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
          <form className="oc-wizard-form" onSubmit={handleSaveSshHost}>
            <div className="eng-form-grid">
              <div className="eng-field">
                <label className="field-label">{tr("显示名称", "Label")}</label>
                <input
                  type="text"
                  value={sshDraft.label}
                  onChange={(e) => setSshDraft((d) => ({ ...d, label: e.target.value }))}
                  placeholder={tr("如：实验室 4090", "e.g. Lab GPU")}
                />
              </div>
              <div className="eng-field">
                <label className="field-label">{tr("SSH 目标 *", "SSH Target *")}</label>
                <input
                  type="text"
                  required
                  value={sshDraft.target}
                  onChange={(e) => setSshDraft((d) => ({ ...d, target: e.target.value }))}
                  placeholder="user@192.168.1.50"
                  className="mono"
                />
              </div>
              <div className="eng-field">
                <label className="field-label">{tr("默认远程目录", "Default Remote Path")}</label>
                <input
                  type="text"
                  value={sshDraft.default_cwd}
                  onChange={(e) => setSshDraft((d) => ({ ...d, default_cwd: e.target.value }))}
                  placeholder="/home/user/workspace"
                  className="mono"
                />
              </div>
              <div className="eng-field">
                <label className="field-label">{tr("端口", "Port")}</label>
                <input
                  type="text"
                  value={sshDraft.port}
                  onChange={(e) => setSshDraft((d) => ({ ...d, port: e.target.value }))}
                  placeholder="22"
                  className="mono"
                />
              </div>
              <div className="eng-field">
                <label className="field-label">{tr("私钥路径（可选）", "Identity File")}</label>
                <input
                  type="text"
                  value={sshDraft.identity_file}
                  onChange={(e) => setSshDraft((d) => ({ ...d, identity_file: e.target.value }))}
                  placeholder="~/.ssh/id_ed25519"
                  className="mono"
                />
              </div>
              <div className="eng-field">
                <label className="field-label">{tr("跳板机 ProxyJump", "ProxyJump")}</label>
                <input
                  type="text"
                  value={sshDraft.proxy_jump}
                  onChange={(e) => setSshDraft((d) => ({ ...d, proxy_jump: e.target.value }))}
                  placeholder="bastion@jump-host"
                  className="mono"
                />
              </div>
            </div>
            <div className="oc-wizard-form-foot" style={{ justifyContent: "flex-end" }}>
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
          <div className="oc-provider-list">
            {sshHosts.map((h) => {
              const probe = sshProbes[h.id];
              const testing = testingHostId === h.id;
              return (
                <div key={h.id} className="oc-provider-row">
                  <div className="oc-provider-main">
                    <span className="oc-prov-mark is-custom" aria-hidden="true">
                      <Icon name="remote-host" size={13} />
                    </span>
                    <div className="oc-provider-info">
                      <div className="oc-provider-title-line">
                        <strong className="oc-provider-name">{h.label || h.id}</strong>
                        <code className="oc-provider-id">
                          {h.target}
                          {h.port && Number(h.port) !== 22 ? `:${h.port}` : ""}
                        </code>
                      </div>
                      {h.default_cwd && <div className="oc-provider-url mono">{h.default_cwd}</div>}
                      {probe && (
                        <div className={`eng-inline-feedback ${probe.ok ? "is-ok" : "is-err"}`} style={{ marginTop: 4 }}>
                          <Icon name={probe.ok ? "check" : "alert"} size={11} />
                          <span>
                            {probe.ok
                              ? `${probe.os_name || "Remote"} · ${probe.home_dir || "~"} · ${
                                  Object.entries(probe.engines || {})
                                    .filter(([, p]) => Boolean(p))
                                    .map(([k]) => engineDisplayName(k, snapshot))
                                    .join(" / ") || tr("未检测到引擎 CLI", "No CLI found")
                                }`
                              : probe.error || tr("连接失败", "Connection failed")}
                          </span>
                        </div>
                      )}
                    </div>
                  </div>
                  <div className="oc-provider-controls">
                    <button
                      type="button"
                      className="btn btn-xs btn-ghost"
                      disabled={testing || sshBusy}
                      onClick={() => handleTestSshHost(h)}
                    >
                      {testing ? tr("测试中…", "Testing…") : tr("测试", "Test")}
                    </button>
                    <button
                      type="button"
                      className="eng-micro-btn"
                      title={tr("编辑", "Edit")}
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
                      <Icon name="edit" size={12} />
                    </button>
                    <button
                      type="button"
                      className="eng-micro-btn is-danger"
                      title={tr("删除", "Delete")}
                      disabled={sshBusy}
                      onClick={() => handleDeleteSshHost(h)}
                    >
                      <Icon name="trash" size={12} />
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        ) : (
          <div className="oc-empty-hint">
            {tr("暂未配置远程 SSH 主机。添加后可在新建对话中选择远程环境。", "No remote SSH hosts configured yet.")}
          </div>
        )}

        {sshMsg.text && (
          <div className={`eng-inline-feedback ${sshMsg.ok ? "is-ok" : "is-err"}`}>
            <Icon name={sshMsg.ok ? "check" : "alert"} size={12} />
            <span>{sshMsg.text}</span>
          </div>
        )}
      </section>
    </div>
  );
}
