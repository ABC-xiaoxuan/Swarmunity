import React, { useCallback, useEffect, useRef, useState } from "react";
import { api, appUrl } from "./api";
import { CUSTOM_UI_SDK, isCustomUiSafeMode } from "./customUi";

export function makePluginSdk(pluginId) {
  const pid = encodeURIComponent(String(pluginId || ""));
  return Object.freeze({
    ...CUSTOM_UI_SDK,
    pluginId: String(pluginId || ""),
    pluginApi: (path = "/", options = {}) => {
      const clean = String(path || "").startsWith("/") ? String(path) : `/${String(path || "")}`;
      return api(`/api/plugin-api/${pid}${clean}`, options);
    },
    pluginAssetUrl: (relPath = "") => {
      const clean = String(relPath || "").replace(/^\/+/, "");
      return appUrl(`/api/plugins/files/${pid}/${clean}`);
    },
  });
}

export class PluginErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error, info) {
    try {
      console.error(`[Swarmunity Plugin:${this.props.pluginId}] Render error:`, error, info?.componentStack || "");
      this.props.onError?.(this.props.pluginId, String(error?.message || error || "插件渲染异常"));
    } catch (_) {}
  }

  componentDidUpdate(prevProps) {
    if (prevProps.resetKey !== this.props.resetKey && this.state.error) {
      this.setState({ error: null });
    }
  }

  render() {
    if (this.state.error) {
      return this.props.fallback ?? null;
    }
    return this.props.children;
  }
}

export function usePlugins() {
  const safeMode = isCustomUiSafeMode();
  const [plugins, setPlugins] = useState([]);
  const [pluginsDir, setPluginsDir] = useState("");
  const [loadedMap, setLoadedMap] = useState({});
  const [runtimeErrors, setRuntimeErrors] = useState({});
  const [loading, setLoading] = useState(false);

  const cleanupsRef = useRef({});
  const styleElsRef = useRef({});
  const loadedUrlsRef = useRef({});

  const cleanupPlugin = useCallback((pid) => {
    const fn = cleanupsRef.current[pid];
    if (typeof fn === "function") {
      try {
        fn();
      } catch (_) {}
    }
    delete cleanupsRef.current[pid];

    const el = styleElsRef.current[pid];
    if (el && el.parentNode) {
      try {
        el.parentNode.removeChild(el);
      } catch (_) {}
    }
    delete styleElsRef.current[pid];
    delete loadedUrlsRef.current[pid];
  }, []);

  const syncLoadedPlugins = useCallback(
    async (list) => {
      const arr = Array.isArray(list) ? list : [];
      if (safeMode) {
        Object.keys(cleanupsRef.current).forEach(cleanupPlugin);
        Object.keys(styleElsRef.current).forEach(cleanupPlugin);
        setLoadedMap({});
        return;
      }

      const activeIds = new Set();
      for (const p of arr) {
        if (p?.enabled && !p.manifest_error) activeIds.add(p.id);
      }

      // Unload disabled or removed plugins
      const currentIds = new Set([
        ...Object.keys(loadedUrlsRef.current),
        ...Object.keys(styleElsRef.current),
      ]);
      for (const pid of currentIds) {
        if (!activeIds.has(pid)) {
          cleanupPlugin(pid);
          setLoadedMap((prev) => {
            if (!(pid in prev)) return prev;
            const next = { ...prev };
            delete next[pid];
            return next;
          });
          setRuntimeErrors((prev) => {
            if (!(pid in prev)) return prev;
            const next = { ...prev };
            delete next[pid];
            return next;
          });
        }
      }

      // Load or update enabled plugins
      for (const p of arr) {
        if (!p?.enabled || p.manifest_error) continue;
        const pid = p.id;
        const sig = `${p.entry_url || ""}|${p.style_url || ""}`;
        if (loadedUrlsRef.current[pid] === sig) continue;

        cleanupPlugin(pid);

        if (p.has_style && p.style_url) {
          const link = document.createElement("link");
          link.rel = "stylesheet";
          link.dataset.swarmunityPlugin = pid;
          link.href = appUrl(p.style_url);
          document.head.appendChild(link);
          styleElsRef.current[pid] = link;
        }

        if (p.has_frontend && p.entry_url) {
          try {
            window.__SWARMUNITY_SDK__ = CUSTOM_UI_SDK;
            const sdk = makePluginSdk(pid);
            const mod = await import(/* @vite-ignore */ appUrl(p.entry_url));
            if (typeof mod?.init === "function") {
              const ret = await mod.init(sdk);
              if (typeof ret === "function") {
                cleanupsRef.current[pid] = ret;
              }
            }
            loadedUrlsRef.current[pid] = sig;
            setLoadedMap((prev) => ({
              ...prev,
              [pid]: { meta: p, mod, sdk, versionKey: sig },
            }));
            setRuntimeErrors((prev) => {
              if (!(pid in prev)) return prev;
              const next = { ...prev };
              delete next[pid];
              return next;
            });
          } catch (err) {
            const msg = String(err?.message || err || "加载插件前端失败");
            console.error(`[Swarmunity Plugin:${pid}] Load error:`, err);
            setRuntimeErrors((prev) => ({ ...prev, [pid]: msg }));
            setLoadedMap((prev) => {
              if (!(pid in prev)) return prev;
              const next = { ...prev };
              delete next[pid];
              return next;
            });
          }
        } else {
          loadedUrlsRef.current[pid] = sig;
        }
      }
    },
    [safeMode, cleanupPlugin]
  );

  const refreshPlugins = useCallback(
    async (overrideList = null, overrideDir = null) => {
      if (Array.isArray(overrideList)) {
        setPlugins(overrideList);
        if (typeof overrideDir === "string") setPluginsDir(overrideDir);
        await syncLoadedPlugins(overrideList);
        return overrideList;
      }
      setLoading(true);
      try {
        const res = await api("/api/plugins");
        const list = Array.isArray(res?.plugins) ? res.plugins : [];
        setPlugins(list);
        if (typeof res?.dir === "string") setPluginsDir(res.dir);
        await syncLoadedPlugins(list);
        return list;
      } catch (_) {
        return [];
      } finally {
        setLoading(false);
      }
    },
    [syncLoadedPlugins]
  );

  useEffect(() => {
    refreshPlugins();
    return () => {
      Object.keys(cleanupsRef.current).forEach(cleanupPlugin);
      Object.keys(styleElsRef.current).forEach(cleanupPlugin);
    };
  }, [refreshPlugins, cleanupPlugin]);

  const reportPluginError = useCallback((pid, msg) => {
    setRuntimeErrors((prev) => ({ ...prev, [pid]: msg }));
  }, []);

  const loadedList = Object.values(loadedMap);

  return {
    safeMode,
    plugins,
    pluginsDir,
    loadedPlugins: loadedList,
    loadedMap,
    runtimeErrors,
    loading,
    refreshPlugins,
    reportPluginError,
  };
}

export function resolvePluginToolbarItems(loadedPlugins, sharedProps) {
  const out = [];
  for (const entry of loadedPlugins || []) {
    const { meta, mod, sdk } = entry || {};
    if (!meta?.id || !mod) continue;
    try {
      const raw =
        typeof mod.toolbarItems === "function"
          ? mod.toolbarItems({ ...sharedProps, sdk })
          : Array.isArray(mod.toolbarItems)
          ? mod.toolbarItems
          : [];
      for (let i = 0; i < (raw || []).length; i++) {
        const item = raw[i];
        if (!item || typeof item.onClick !== "function") continue;
        out.push({
          key: `${meta.id}:${item.id || i}`,
          pluginId: meta.id,
          pluginName: meta.name || meta.id,
          icon: item.icon || "🧩",
          label: item.label || meta.name || meta.id,
          title: item.title || item.label || meta.name || meta.id,
          badge: item.badge ?? null,
          onClick: () => {
            try {
              item.onClick({ ...sharedProps, sdk });
            } catch (err) {
              console.error(`[Swarmunity Plugin:${meta.id}] toolbar click error:`, err);
            }
          },
        });
      }
    } catch (err) {
      console.error(`[Swarmunity Plugin:${meta.id}] toolbarItems error:`, err);
    }
  }
  return out;
}

export function PluginToolbarSlot({ items = [], compact = false }) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef(null);

  useEffect(() => {
    if (!open) return;
    const onDoc = (e) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target)) {
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", onDoc);
    return () => document.removeEventListener("mousedown", onDoc);
  }, [open]);

  if (!items || items.length === 0) return null;

  if (items.length === 1) {
    const it = items[0];
    return (
      <button
        type="button"
        className={compact ? "m-icon-btn" : "topbar-flat-btn"}
        onClick={it.onClick}
        title={it.title}
      >
        {it.icon}
        {!compact && ` ${it.label}`}
        {it.badge ? <span className="a2a-nav-badge">{it.badge}</span> : null}
      </button>
    );
  }

  return (
    <div className="plugin-toolbar-wrap" ref={wrapRef}>
      <button
        type="button"
        className={compact ? "m-icon-btn" : "topbar-flat-btn"}
        onClick={() => setOpen((v) => !v)}
        title="已启用的扩展插件"
      >
        🧩{!compact ? ` 插件` : ""}
      </button>
      {open && (
        <div className="plugin-toolbar-menu">
          {items.map((it) => (
            <button
              key={it.key}
              type="button"
              className="plugin-toolbar-item"
              onClick={() => {
                setOpen(false);
                it.onClick();
              }}
            >
              <span>
                {it.icon} {it.label}
              </span>
              {it.badge ? <span className="a2a-nav-badge">{it.badge}</span> : null}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
