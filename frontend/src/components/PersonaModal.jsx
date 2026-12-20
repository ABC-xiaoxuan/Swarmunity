import React, { useEffect, useState } from "react";
import { getBrandAssets } from "../api";
import { useBackdropClose } from "../hooks/useBackdropClose";

export function PersonaModal({
  open,
  personaData,
  onClose,
  onSavePersona,
  onResetPersona,
  undercover = false,
}) {
  const p = personaData?.persona || {};

  const [enabled, setEnabled] = useState(Boolean(p.enabled));
  const [summary, setSummary] = useState(p.summary || "");
  const [addressUser, setAddressUser] = useState(p.address_user || "");
  const [toneText, setToneText] = useState((p.tone_rules || []).join("\n"));
  const [phrasesText, setPhrasesText] = useState((p.catchphrases || []).join("、"));
  const [avoidText, setAvoidText] = useState((p.avoid_rules || []).join("\n"));
  const [samples, setSamples] = useState(p.sample_dialogues || []);
  const [saving, setSaving] = useState(false);
  const backdropHandlers = useBackdropClose(onClose);

  useEffect(() => {
    if (!open || !personaData?.persona) return;
    const cur = personaData.persona;
    setEnabled(Boolean(cur.enabled));
    setSummary(cur.summary || "");
    setAddressUser(cur.address_user || "");
    setToneText((cur.tone_rules || []).join("\n"));
    setPhrasesText((cur.catchphrases || []).join("、"));
    setAvoidText((cur.avoid_rules || []).join("\n"));
    setSamples(cur.sample_dialogues || []);
  }, [open, personaData?.persona?.version, personaData?.persona?.updated_at]);

  if (!open) return null;

  const splitLines = (txt) =>
    String(txt || "")
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean);

  const splitPhrases = (txt) =>
    String(txt || "")
      .split(/[、,，\n/]+/)
      .map((s) => s.trim())
      .filter(Boolean);

  const handleSave = async () => {
    setSaving(true);
    try {
      await onSavePersona?.({
        enabled,
        summary: summary.trim(),
        address_user: addressUser.trim(),
        tone_rules: splitLines(toneText),
        catchphrases: splitPhrases(phrasesText),
        avoid_rules: splitLines(avoidText),
        sample_dialogues: samples
          .map((s) => ({ context: (s.context || "").trim(), reply: (s.reply || "").trim() }))
          .filter((s) => s.reply),
      });
    } finally {
      setSaving(false);
    }
  };

  const brand = getBrandAssets(undercover);
  return (
    <div className="modal-backdrop" {...backdropHandlers}>
      <div className="modal modal-lg persona-modal">
        <div className="modal-head">
          <div>
            <h3>{undercover ? "🎙 助理回复风格" : `🎙 ${brand.name}说话风格`}</h3>
            <div className="muted-sm" style={{ marginTop: 2 }}>
              v{p.version || 0} · {undercover ? "自定义风格" : p.source_label || "默认风格"}
              {p.enabled ? ` · 已生效于${brand.name}日常回复与巡检简报` : " · 当前未启用"}
            </div>
          </div>
          <button type="button" className="btn btn-sm btn-icon" onClick={onClose}>
            ✕
          </button>
        </div>

        <div className="modal-body persona-body">
          <div className="persona-enable-row">
            <label className="inline-check">
              <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
              <span>
                <strong>启用自定义说话风格</strong>（应用于{brand.assistantName}回复与巡检简报；技术状态、路径与报错保持 100% 客观准确）
              </span>
            </label>
          </div>

          <label className="field-label">核心气场与人设底色</label>
          <textarea
            rows={3}
            value={summary}
            onChange={(e) => setSummary(e.target.value)}
            placeholder={undercover ? "概括助理的回复语气与回应节奏…" : `概括${brand.name}的说话气质、性格底色与回应节奏…`}
          />

          <label className="field-label">对你的称呼习惯</label>
          <input
            type="text"
            value={addressUser}
            onChange={(e) => setAddressUser(e.target.value)}
            placeholder="例如：通常不加称呼直接开口"
          />

          <label className="field-label">表达节奏与语气规则（每行一条）</label>
          <textarea
            rows={4}
            value={toneText}
            onChange={(e) => setToneText(e.target.value)}
            placeholder={"多用短句，不写客套开场白\n标点与断句习惯…"}
          />

          <label className="field-label">标志性口头禅 / 惯用词 / 表情（用顿号、逗号或换行分隔）</label>
          <input
            type="text"
            value={phrasesText}
            onChange={(e) => setPhrasesText(e.target.value)}
            placeholder="例如：行吧、离谱、别折腾了"
          />

          <label className="field-label">禁止出现的违和腔调（每行一条）</label>
          <textarea
            rows={2}
            value={avoidText}
            onChange={(e) => setAvoidText(e.target.value)}
            placeholder={"禁用官方客服腔\n不要长篇大论说教"}
          />

          <div className="persona-samples-head">
            <label className="field-label" style={{ margin: 0 }}>
              典型回复范例
            </label>
            <button
              type="button"
              className="btn btn-xs btn-ghost"
              onClick={() => setSamples((prev) => [...prev, { context: "", reply: "" }])}
            >
              + 添加一条
            </button>
          </div>
          {samples.length === 0 ? (
            <div className="muted-sm">暂无范例，点击右上角添加。</div>
          ) : (
            <div className="persona-samples-list">
              {samples.map((s, idx) => (
                <div key={idx} className="persona-sample-row">
                  <input
                    type="text"
                    value={s.context || ""}
                    onChange={(e) =>
                      setSamples((prev) => prev.map((it, i) => (i === idx ? { ...it, context: e.target.value } : it)))
                    }
                    placeholder="情境"
                    className="persona-sample-ctx"
                  />
                  <input
                    type="text"
                    value={s.reply || ""}
                    onChange={(e) =>
                      setSamples((prev) => prev.map((it, i) => (i === idx ? { ...it, reply: e.target.value } : it)))
                    }
                    placeholder={undercover ? "示例回复…" : `${brand.name}式回复原话…`}
                    className="persona-sample-rep"
                  />
                  <button
                    type="button"
                    className="btn btn-xs btn-ghost"
                    onClick={() => setSamples((prev) => prev.filter((_, i) => i !== idx))}
                    title="删除"
                  >
                    ×
                  </button>
                </div>
              ))}
            </div>
          )}

          <div className="persona-foot">
            <button
              type="button"
              className="btn btn-sm btn-ghost"
              onClick={() => {
                if (window.confirm("确定恢复为默认回复风格吗？")) onResetPersona?.();
              }}
            >
              恢复默认
            </button>
            <button type="button" className="btn btn-primary" disabled={saving} onClick={handleSave}>
              {saving ? "保存中…" : "💾 保存并生效"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
