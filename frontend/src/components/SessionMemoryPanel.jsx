import React, { useEffect, useState } from "react";
import { appUrl, IDEA_STATUS_LABELS } from "../api";

export function SessionMemoryPanel({
  item,
  onSaveMemory,
  onAddIdea,
  onPopDraft,
  onPushDraftToQueue,
  onRecallQueued,
  onDeleteIdea,
}) {
  const mem = item?.memory || {};
  const [recapOne, setRecapOne] = useState(mem.recap_one_line || "");
  const [recapPara, setRecapPara] = useState(mem.recap_paragraph || "");
  const [statusNote, setStatusNote] = useState(mem.current_status_note || "");
  const [nextStep, setNextStep] = useState(mem.suggested_next || "");
  const [newIdea, setNewIdea] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    setRecapOne(item?.memory?.recap_one_line || "");
    setRecapPara(item?.memory?.recap_paragraph || "");
    setStatusNote(item?.memory?.current_status_note || "");
    setNextStep(item?.memory?.suggested_next || "");
  }, [item?.work_id, item?.memory?.last_distilled_at]);

  const handleSave = async () => {
    setSaving(true);
    try {
      await onSaveMemory(item.work_id, {
        recap_one_line: recapOne.trim(),
        recap_paragraph: recapPara.trim(),
        current_status_note: statusNote.trim(),
        suggested_next: nextStep.trim(),
        // Clear last_distilled_at on manual save so auto-recap never overwrites user-authored memo;
        // clearing recap_one_line back to empty re-enables automatic battle-status recap!
        last_distilled_at: "",
      });
    } finally {
      setSaving(false);
    }
  };

  const handleAddIdeaSubmit = async (e) => {
    e.preventDefault();
    if (!newIdea.trim()) return;
    await onAddIdea(item.work_id, newIdea.trim());
    setNewIdea("");
  };

  const isRunning = item?.worker?.status === "running" || item?.state === "running";
  const allIdeas = mem.ideas || [];
  const activeIdeas = allIdeas.filter((i) => i.status === "draft" || i.status === "ready");
  const historyIdeas = allIdeas.filter((i) => i.status === "sent" || i.status === "done");

  return (
    <div className="memory-panel">
      <div className="card-block">
        <div className="block-head">
          <h3>💡 草稿便签</h3>
          <span className="muted-sm">草稿永不自动发送；点「取出」即移回输入框</span>
        </div>
        <form className="idea-add-form" onSubmit={handleAddIdeaSubmit}>
          <input
            type="text"
            value={newIdea}
            onChange={(e) => setNewIdea(e.target.value)}
            placeholder="随手记一条草稿…"
          />
          <button type="submit" className="btn btn-primary btn-sm">
            + 存草稿
          </button>
        </form>
        <div className="idea-list">
          {activeIdeas.length === 0 ? (
            <div className="muted-sm">暂无草稿。</div>
          ) : (
            activeIdeas.map((idea) => (
              <div key={idea.id} className={`idea-row ${idea.status}`}>
                {(idea.images || []).length > 0 && (
                  <div className="queue-imgs" style={{ marginBottom: 4 }}>
                    {idea.images.map((im, ii) => (
                      <img key={ii} src={appUrl(im.url)} alt={im.name || "图"} className="queue-thumb lg" />
                    ))}
                  </div>
                )}
                <div className="idea-text">{idea.text || `[图片×${(idea.images || []).length}]`}</div>
                <div className="idea-row-foot">
                  <span className={`tag-chip ${idea.status === "ready" ? "queue-tag" : ""}`}>
                    {idea.status === "ready" ? "⏳ 排队待发" : IDEA_STATUS_LABELS[idea.status] || idea.status}
                  </span>
                  <div className="card-quick-actions">
                    {idea.status === "ready" ? (
                      <button type="button" className="btn btn-xs btn-ghost" onClick={() => onRecallQueued?.(item.work_id, idea.id)}>
                        ↩ 撤回为草稿
                      </button>
                    ) : (
                      <>
                        <button type="button" className="btn btn-xs btn-primary" onClick={() => onPopDraft?.(idea)}>
                          取出到输入框
                        </button>
                        {isRunning && (
                          <button type="button" className="btn btn-xs btn-accent" onClick={() => onPushDraftToQueue?.(item.work_id, idea.id)}>
                            ⏳ 排队发
                          </button>
                        )}
                      </>
                    )}
                    <button type="button" className="btn btn-xs btn-danger" onClick={() => onDeleteIdea(item.work_id, idea.id)}>
                      删
                    </button>
                  </div>
                </div>
              </div>
            ))
          )}
          {historyIdeas.length > 0 && (
            <details className="older-turns-box" style={{ marginTop: 4 }}>
              <summary className="older-turns-summary">已发出的历史记录（{historyIdeas.length}）</summary>
              <div className="idea-list" style={{ marginTop: 8 }}>
                {historyIdeas.map((idea) => (
                  <div key={idea.id} className="idea-row sent">
                    <div className="idea-text">{idea.text}</div>
                    <div className="idea-row-foot">
                      <span className="tag-chip">已发出</span>
                      <button type="button" className="btn btn-xs btn-ghost" onClick={() => onDeleteIdea(item.work_id, idea.id)}>
                        清除
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            </details>
          )}
        </div>
      </div>

      <div className="card-block">
        <div className="block-head">
          <h3>📌 卡片战报 & 手动备忘</h3>
          <span className="muted-sm">
            {mem.last_distilled_at ? "当前由后台随预判自动更新" : recapOne.trim() ? "已手动锁定（不被自动覆盖）" : "留空时自动随预判更新"}
          </span>
        </div>
        <label className="field-label">一句话战报（显示在外层卡片；留空则自动更新）</label>
        <input type="text" value={recapOne} onChange={(e) => setRecapOne(e.target.value)} placeholder="留空自动生成；手动填写后锁定" />
        <label className="field-label">详细备忘（展开态）</label>
        <textarea rows={4} value={recapPara} onChange={(e) => setRecapPara(e.target.value)} placeholder="关键结论、改过的文件、卡点或交接说明" />
        <label className="field-label">现状标签</label>
        <input type="text" value={statusNote} onChange={(e) => setStatusNote(e.target.value)} />
        <label className="field-label">建议下一步</label>
        <input type="text" value={nextStep} onChange={(e) => setNextStep(e.target.value)} />
        <div className="block-actions">
          <button type="button" className="btn btn-primary btn-sm" disabled={saving} onClick={handleSave}>
            {saving ? "保存中…" : "💾 保存备忘"}
          </button>
        </div>
      </div>

      <div className="card-block subtle">
        <div>
          <strong>会话 ID</strong>：<code>{item.work_id}</code>
        </div>
        <div>
          引擎：<strong>{item.source_type}</strong> · 目录：<code>{item.cwd || "—"}</code> · 已用 Token：
          {(item.worker?.used_tokens || 0).toLocaleString()}
        </div>
      </div>
    </div>
  );
}
