import React, { useEffect, useState } from "react";
import { Icon, fileTypeIconName } from "./Icons";
import { appUrl, fileKindIcon, formatFileSize, IDEA_STATUS_LABELS } from "../api";
import { useI18n } from "../i18n";

export function SessionMemoryPanel({
  item,
  onSaveMemory,
  onAddIdea,
  onPopDraft,
  onPushDraftToQueue,
  onRecallQueued,
  onDeleteIdea,
}) {
  const { tr } = useI18n();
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
      <div className="card-block subtle" style={{ padding: "10px 14px" }}>
        <div className="drawer-meta-row" style={{ marginTop: 0 }}>
          <label className="inline-field" style={{ flex: "1 1 180px" }}>
            <span>{tr("标题", "Title")}</span>
            <input
              key={`mem-title-${item.work_id}`}
              type="text"
              style={{ flex: 1, minWidth: 120 }}
              defaultValue={item.title || ""}
              onBlur={(e) => {
                const v = e.target.value.trim();
                if (v && v !== (item.title || "")) onSaveMemory(item.work_id, { title: v });
              }}
            />
          </label>
          <label className="inline-field">
            <span>{tr("项目", "Project")}</span>
            <input
              key={`mem-proj-${item.work_id}`}
              type="text"
              defaultValue={item.project || ""}
              onBlur={(e) => {
                const v = e.target.value.trim();
                if (v !== (item.project || "")) onSaveMemory(item.work_id, { project: v });
              }}
            />
          </label>
          <label className="inline-field">
            <span>{tr("优先级", "Priority")}</span>
            <select
              value={mem.priority || "normal"}
              onChange={(e) => onSaveMemory(item.work_id, { priority: e.target.value })}
            >
              <option value="high">{tr("高", "High")}</option>
              <option value="normal">{tr("普通", "Normal")}</option>
              <option value="low">{tr("低", "Low")}</option>
            </select>
          </label>
        </div>
      </div>

      <div className="card-block">
        <div className="block-head">
          <h3><Icon name="bulb" size={14} /> {tr("草稿便签", " Draft Notes")}</h3>
          <span className="muted-sm">{tr("草稿永不自动发送；点「取出」即移回输入框", "Drafts never auto-send; click \"Pop\" to move to composer")}</span>
        </div>
        <form className="idea-add-form" onSubmit={handleAddIdeaSubmit}>
          <input
            type="text"
            value={newIdea}
            onChange={(e) => setNewIdea(e.target.value)}
            placeholder={tr("随手记一条草稿…", "Jot down a quick draft…")}
          />
          <button type="submit" className="btn btn-primary btn-sm">
            {tr("+ 存草稿", "+ Save Draft")}
          </button>
        </form>
        <div className="idea-list">
          {activeIdeas.length === 0 ? (
            <div className="muted-sm">{tr("暂无草稿。", "No drafts yet.")}</div>
          ) : (
            activeIdeas.map((idea) => (
              <div key={idea.id} className={`idea-row ${idea.status}`}>
                {(idea.images || []).length > 0 && (
                  <div className="queue-imgs" style={{ marginBottom: 4 }}>
                    {idea.images.map((im, ii) => (
                      <img key={ii} src={appUrl(im.url)} alt={im.name || tr("图", "Image")} className="queue-thumb lg" />
                    ))}
                  </div>
                )}
                {(idea.files || []).length > 0 && (
                  <div className="msg-files-list" style={{ marginBottom: 4 }}>
                    {idea.files.map((f, fi) => (
                      <a
                        key={f.id || f.url || fi}
                        href={appUrl(f.url)}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="msg-file-card"
                        title={f.name}
                      >
                        <span className="msg-file-ico"><Icon name={fileTypeIconName(f.name, f.mime_type)} size={14} /></span>
                        <span className="msg-file-name">{f.name}</span>
                        {f.size ? <span className="msg-file-size">{formatFileSize(f.size)}</span> : null}
                      </a>
                    ))}
                  </div>
                )}
                <div className="idea-text">
                  {idea.text ||
                    ((idea.files || []).length > 0 && (idea.images || []).length > 0
                      ? tr(
                          `[图片×${idea.images.length} · 文件×${idea.files.length}]`,
                          `[Images ×${idea.images.length} · Files ×${idea.files.length}]`
                        )
                      : (idea.files || []).length > 0
                      ? tr(`[文件×${idea.files.length}]`, `[Files ×${idea.files.length}]`)
                      : tr(`[图片×${(idea.images || []).length}]`, `[Image ×${(idea.images || []).length}]`))}
                </div>
                <div className="idea-row-foot">
                  <span className={`tag-chip ${idea.status === "ready" ? "queue-tag" : ""}`}>
                    {idea.status === "ready" ? <><Icon name="hourglass" size={12} /> {tr("排队待发", "Queued")}</> : IDEA_STATUS_LABELS[idea.status] || idea.status}
                  </span>
                  <div className="card-quick-actions">
                    {idea.status === "ready" ? (
                      <button type="button" className="btn btn-xs btn-ghost" onClick={() => onRecallQueued?.(item.work_id, idea.id)}>
                        {tr("↩ 撤回为草稿", "↩ Recall to Draft")}
                      </button>
                    ) : (
                      <>
                        <button type="button" className="btn btn-xs btn-primary" onClick={() => onPopDraft?.(idea)}>
                          {tr("取出到输入框", "Pop to Input")}
                        </button>
                        {isRunning && (
                          <button type="button" className="btn btn-xs btn-accent" onClick={() => onPushDraftToQueue?.(item.work_id, idea.id)}>
                            <Icon name="hourglass" size={14} /> {tr("排队发", " Queue")}
                          </button>
                        )}
                      </>
                    )}
                    <button type="button" className="btn btn-xs btn-danger" onClick={() => onDeleteIdea(item.work_id, idea.id)}>
                      {tr("删", "Del")}
                    </button>
                  </div>
                </div>
              </div>
            ))
          )}
          {historyIdeas.length > 0 && (
            <details className="older-turns-box" style={{ marginTop: 4 }}>
              <summary className="older-turns-summary">
                {tr(`已发出的历史记录（${historyIdeas.length}）`, `Sent history (${historyIdeas.length})`)}
              </summary>
              <div className="idea-list" style={{ marginTop: 8 }}>
                {historyIdeas.map((idea) => (
                  <div key={idea.id} className="idea-row sent">
                    <div className="idea-text">{idea.text}</div>
                    <div className="idea-row-foot">
                      <span className="tag-chip">{tr("已发出", "Sent")}</span>
                      <button type="button" className="btn btn-xs btn-ghost" onClick={() => onDeleteIdea(item.work_id, idea.id)}>
                        {tr("清除", "Clear")}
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
          <h3><Icon name="pin" size={14} /> {tr("卡片战报 & 手动备忘", " Card Recap & Manual Memo")}</h3>
          <span className="muted-sm">
            {mem.last_distilled_at
              ? tr("当前由后台随预判自动更新", "Auto-updated in background")
              : recapOne.trim()
              ? tr("已手动锁定（不被自动覆盖）", "Manually locked (won't auto-overwrite)")
              : tr("留空时自动随预判更新", "Leave blank to auto-update")}
          </span>
        </div>
        <label className="field-label">
          {tr("一句话战报（显示在外层卡片；留空则自动更新）", "One-Line Recap (shown on card; leave blank to auto-update)")}
        </label>
        <input
          type="text"
          value={recapOne}
          onChange={(e) => setRecapOne(e.target.value)}
          placeholder={tr("留空自动生成；手动填写后锁定", "Auto-generated if empty; locks when edited manually")}
        />
        <label className="field-label">{tr("详细备忘（展开态）", "Detailed Memo (expanded)")}</label>
        <textarea
          rows={4}
          value={recapPara}
          onChange={(e) => setRecapPara(e.target.value)}
          placeholder={tr("关键结论、改过的文件、卡点或交接说明", "Key findings, changed files, blockers, or handoff notes")}
        />
        <label className="field-label">{tr("现状标签", "Status Note")}</label>
        <input type="text" value={statusNote} onChange={(e) => setStatusNote(e.target.value)} />
        <label className="field-label">{tr("建议下一步", "Suggested Next Step")}</label>
        <input type="text" value={nextStep} onChange={(e) => setNextStep(e.target.value)} />
        <div className="block-actions">
          <button type="button" className="btn btn-primary btn-sm" disabled={saving} onClick={handleSave}>
            {saving ? tr("保存中…", "Saving…") : <><Icon name="save" size={14} /> {tr("保存备忘", "Save Memo")}</>}
          </button>
        </div>
      </div>

      <div className="card-block subtle">
        <div>
          <strong>{tr("会话 ID", "Session ID")}</strong>
          {tr("：", ": ")}
          <code>{item.work_id}</code>
        </div>
        <div>
          {tr("引擎：", "Engine: ")}
          <strong>{item.source_type}</strong>
          {tr(" · 目录：", " · Dir: ")}
          <code>{item.cwd || "—"}</code>
          {tr(" · 已用 Token：", " · Used Tokens: ")}
          {(item.worker?.used_tokens || 0).toLocaleString()}
        </div>
      </div>
    </div>
  );
}
