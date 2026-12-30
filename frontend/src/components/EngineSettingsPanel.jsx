import React, { useEffect, useMemo, useState } from "react";
import { Icon } from "./Icons";
import { api, engineDisplayName, getEngineEfforts, getEngineModels, getEngineModes } from "../api";
import { useI18n } from "../i18n";

const ENGINE_LIST = [
  { id: "agy", icon: "sparkle", descZh: "Antigravity ACP 常驻引擎，支持多模态与直传音频", descEn: "Antigravity ACP engine with native audio & multimodal support" },
  { id: "codex", icon: "bolt", descZh: "OpenAI Codex app-server，支持精细推理强度、Fast 与沙箱控制", descEn: "OpenAI Codex app-server with effort, Fast tier & sandbox controls" },
  { id: "opencode", icon: "plug", descZh: "OpenCode ACP 引擎，接入多厂商模型生态", descEn: "OpenCode ACP engine with multi-provider model ecosystem" },
  { id: "kiro", icon: "ghost", descZh: "Kiro CLI ACP 引擎（检测到本机安装后自动启用）", descEn: "Kiro CLI ACP engine (auto-enabled when installed locally)" },
];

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
}) {
  const { tr } = useI18n();
  const [activeEng, setActiveEng] = useState("agy");
  const [codexRefreshing, setCodexRefreshing] = useState(false);
  const [cwdDraft, setCwdDraft] = useState("");
  const [saveNotice, setSaveNotice] = useState("");

  const curCfg = engineSettings?.[activeEng] || {
    enabled: true,
    default_model: "",
    default_mode: activeEng === "opencode" ? "build" : activeEng === "kiro" ? "vibe" : "auto",
    default_effort: "",
    default_fast: false,
    default_auto_approve: true,
    default_cwd: "",
  };
  const curDiag = diagnostics?.[activeEng] || {};
  const meta = ENGINE_LIST.find((e) => e.id === activeEng) || ENGINE_LIST[0];

  useEffect(() => {
    setCwdDraft(String(curCfg.default_cwd || ""));
    setSaveNotice("");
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
    const ok = await onUpdateEngine?.(activeEng, patchObj);
    if (ok) {
      setSaveNotice(tr("已保存", "Saved"));
      setTimeout(() => setSaveNotice(""), 1600);
    }
  };

  const handleRefreshCatalog = async () => {
    if (activeEng === "codex") {
      if (codexRefreshing) return;
      setCodexRefreshing(true);
      try {
        const res = await api("/api/codex/models");
        if (res?.error) {
          setSaveNotice(tr(`刷新失败：${res.error}`, `Refresh failed: ${res.error}`));
        } else {
          setSaveNotice(tr(`已刷新 ${(res?.models || []).length} 个 Codex 模型`, `Refreshed ${(res?.models || []).length} Codex models`));
          onRefreshProbe?.(false);
        }
      } catch (err) {
        setSaveNotice(err?.message || tr("刷新失败", "Refresh failed"));
      } finally {
        setCodexRefreshing(false);
      }
    } else if (activeEng === "opencode") {
      await onRefreshOpenCodeModels?.(true);
      setSaveNotice(tr("已触发 OpenCode 模型探测", "OpenCode model probe triggered"));
    }
  };

  return (
    <div className="eng-panel">
      <div className="eng-tab-strip">
        {ENGINE_LIST.map((e) => {
          const d = diagnostics?.[e.id] || {};
          const cfg = engineSettings?.[e.id];
          const hidden = cfg && cfg.enabled === false;
          const dotCls = d.alive ? "is-alive" : d.installed ? "is-ready" : "is-missing";
          return (
            <button
              key={e.id}
              type="button"
              className={`eng-pill ${activeEng === e.id ? "is-active" : ""} ${hidden ? "is-disabled" : ""}`}
              onClick={() => setActiveEng(e.id)}
            >
              <span className={`eng-dot ${dotCls}`} />
              <span>{engineDisplayName(e.id)}</span>
              {Number(d.active_sessions || 0) > 0 && (
                <span className="eng-count">{d.active_sessions}</span>
              )}
            </button>
          );
        })}
      </div>

      {/* Diagnostics & Runtime Status Card */}
      <div className="card-block subtle eng-diag-card">
        <div className="eng-diag-head">
          <div>
            <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
              <Icon name={meta.icon} size={14} />
              <strong>{engineDisplayName(activeEng)}</strong>
              <span className={`tag-chip ${curDiag.alive ? "swarm" : ""}`}>
                {curDiag.alive
                  ? tr(`常驻在线${curDiag.pid ? ` · PID ${curDiag.pid}` : ""}`, `Online${curDiag.pid ? ` · PID ${curDiag.pid}` : ""}`)
                  : curDiag.installed
                  ? tr("已安装 · 按需启动", "Installed · On-Demand")
                  : tr("未检测到 CLI", "CLI Not Found")}
              </span>
              {curDiag.version && <span className="tag-chip mono">{curDiag.version}</span>}
            </div>
            <div className="muted-sm" style={{ marginTop: 3 }}>
              {tr(meta.descZh, meta.descEn)}
            </div>
          </div>
          <div style={{ display: "flex", gap: 6, flexShrink: 0, flexWrap: "wrap" }}>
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
              {loading ? tr("探测中…", "Probing…") : tr("重测本机", "Re-probe")}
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
              `托管会话：${curDiag.total_sessions || 0} 个（活跃 ${curDiag.active_sessions || 0} · 运行中 ${curDiag.running_sessions || 0}） · 已知模型：${models.length} 个`,
              `Sessions: ${curDiag.total_sessions || 0} (${curDiag.active_sessions || 0} active · ${curDiag.running_sessions || 0} running) · Models: ${models.length}`
            )}
          </div>
        </div>
      </div>

      {/* Per-Engine Defaults Card */}
      <div className="card-block subtle" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
          <strong style={{ fontSize: 13 }}>{tr("新建会话默认参数", "New Session Defaults")}</strong>
          {saveNotice && (
            <span className="muted-sm" style={{ color: "var(--jade)" }}>
              <Icon name="check" size={12} /> {saveNotice}
            </span>
          )}
        </div>

        <label className="eng-toggle-row">
          <input
            type="checkbox"
            checked={curCfg.enabled !== false}
            onChange={(e) => patchCur({ enabled: e.target.checked })}
          />
          <div>
            <div style={{ fontWeight: 500 }}>{tr("在「新建会话」中显示此引擎", "Show this engine in New Session")}</div>
            <div className="muted-sm">
              {tr("关闭后可隐藏不常用的引擎，不影响已有会话。", "Hide unused engines from the New Session picker without affecting existing sessions.")}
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
              <option value="">{tr(`跟随 ${engineDisplayName(activeEng)} 默认`, `Follow ${engineDisplayName(activeEng)} default`)}</option>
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
              style={{ flex: 1 }}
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
    </div>
  );
}
