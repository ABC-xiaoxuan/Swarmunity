import React, { useEffect, useState } from 'react';
import { useI18n } from '../i18n';
import { api } from '../api';

export default function CodexOptions({ models, model, settings, patch, mobile }) {
  const { tr } = useI18n();
  const [failed, setFailed] = useState(false);

  // Refresh on opening, returning to the tab and while the picker is visible.
  // The daemon publishes the catalog through the existing dashboard stream.
  // Back off cleanly when Codex is unavailable so machines without Codex aren't spammed.
  useEffect(() => {
    let disposed = false;
    let pending = false;
    let timer = null;
    async function refresh() {
      if (document.hidden || pending || disposed) return;
      pending = true;
      let ok = false;
      try {
        const res = await api('/api/codex/models');
        ok = !(res && res.error);
        if (!disposed) setFailed(!ok);
      } catch {
        if (!disposed) setFailed(true);
      } finally {
        pending = false;
        if (!disposed) {
          clearTimeout(timer);
          timer = setTimeout(refresh, ok ? 60000 : 300000);
        }
      }
    }

    refresh();
    const onVis = () => {
      if (!document.hidden) refresh();
    };
    document.addEventListener('visibilitychange', onVis);
    return () => {
      disposed = true;
      clearTimeout(timer);
      document.removeEventListener('visibilitychange', onVis);
    };
  }, []);

  // Only offer paid tiers for an explicitly selected, supported model.
  const spec = models.find((entry) => entry.id === model);
  const tiers = spec?.tiers || [];
  const tier = tiers.find((entry) => entry.id === settings?.service_tier);
  const label = tr('速度', 'Speed');
  const select = (
    <select
      aria-label={label}
      title={tier?.description || tr('跟随 Codex 速度设置', 'Use Codex speed')}
      value={tier?.id || ''}
      onChange={(e) => patch({ service_tier: e.target.value })}
    >
      <option value="">{tr('默认速度', 'Default speed')}</option>
      {tiers.map(({ id, name, description }) => (
        <option key={id} value={id} title={description}>
          {name || id}{id === 'priority' ? tr(' · 用量增加', ' · Higher usage') : ''}
        </option>
      ))}
    </select>
  );

  return (
    <>
      {tiers.length > 0 && (mobile ? (
        <div className="m-opt-row"><span>{label}</span>{select}</div>
      ) : select)}
      {failed && <small>{tr('模型列表刷新失败', 'Model refresh failed')}</small>}
    </>
  );
}
