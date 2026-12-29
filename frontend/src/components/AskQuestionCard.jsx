import React, { useEffect, useMemo, useState } from "react";
import { Icon } from "./Icons";
import { useI18n } from "../i18n";

const OPTION_LINE_RE = /^\s*[-*]\s*\[(\d+)\]\s+(.+)$/;
const REC_PREFIX_RE = /^\s*(?:\(\s*recommended\s*\)|（\s*推荐\s*）|\(\s*推荐\s*\))\s*/i;
const REC_SUFFIX_RE = /\s*(?:\(\s*recommended\s*\)|（\s*推荐\s*）|\(\s*推荐\s*\))\s*$/i;

/**
 * Parse agy ACP's formatted `ask_question` markdown message when structured
 * transcript metadata isn't attached yet (or on non-agy ACP engines).
 */
export function parseAskQuestionsText(rawText) {
  const lines = String(rawText || "").replace(/\r\n/g, "\n").split("\n");
  const questions = [];
  let pendingHeading = [];
  let curQ = null;

  const flushCurrent = () => {
    if (curQ && curQ.options.length > 0) {
      questions.push(curQ);
    }
    curQ = null;
  };

  for (const rawLine of lines) {
    const line = rawLine.trim();
    const m = rawLine.match(OPTION_LINE_RE);
    if (m) {
      if (!curQ) {
        const headingText = pendingHeading
          .filter((s) => s && !/^[-=]{3,}$/.test(s))
          .slice(-2)
          .join(" ")
          .replace(/^#+\s*/, "")
          .replace(/^(?:Q\d+[:：.\s]+|\d+[.)、]\s*)/i, "")
          .trim();
        pendingHeading = [];
        curQ = {
          id: `q${questions.length + 1}`,
          header: "",
          question: headingText || `问题 ${questions.length + 1}`,
          is_multi_select: /多选|select all|multi[- ]?select/i.test(headingText),
          is_other: true,
          options: [],
        };
      }
      curQ.options.push({ label: m[2].trim(), description: "" });
      continue;
    }

    if (!line) {
      if (curQ) flushCurrent();
      continue;
    }

    if (curQ) {
      // A new non-option line after options starts the next question block
      flushCurrent();
    }
    pendingHeading.push(line);
  }
  flushCurrent();

  return questions.filter((q) => q.question && q.options.length >= 2);
}

/**
 * Detect whether the latest assistant message in a session is an unanswered `ask_question`.
 */
export function extractPendingAskQuestions(messages, isRunning) {
  if (isRunning || !Array.isArray(messages) || messages.length === 0) return null;
  const last = messages[messages.length - 1];
  if (!last || last.role !== "assistant" || last.streaming) return null;

  if (Array.isArray(last.ask_questions) && last.ask_questions.length > 0) {
    return { messageId: last.id || "ask", questions: last.ask_questions };
  }

  const tools = Array.isArray(last.tools) ? last.tools : [];
  const hasPendingAskTool = tools.some(
    (t) =>
      t &&
      String(t.title || "").toLowerCase().includes("ask_question") &&
      String(t.status || "").toLowerCase() !== "completed"
  );
  if (!hasPendingAskTool) return null;

  const parsed = parseAskQuestionsText(last.text || last.content || "");
  if (parsed.length === 0) return null;
  return { messageId: last.id || "ask", questions: parsed };
}

function splitOptionDisplay(opt) {
  let rawLabel = String(opt?.label || "").trim();
  const explicitDesc = String(opt?.description || "").trim();
  const recommended = REC_PREFIX_RE.test(rawLabel) || REC_SUFFIX_RE.test(rawLabel);
  rawLabel = rawLabel.replace(REC_PREFIX_RE, "").replace(REC_SUFFIX_RE, "").trim();

  if (explicitDesc) {
    return { title: rawLabel, desc: explicitDesc, recommended };
  }

  // Split long "Title：detail..." options for crisp visual hierarchy
  const zhIdx = rawLabel.indexOf("：");
  const enIdx = rawLabel.indexOf(": ");
  let splitIdx = -1;
  let sepLen = 1;
  if (zhIdx > 0 && zhIdx <= 60) {
    splitIdx = zhIdx;
    sepLen = 1;
  } else if (enIdx > 0 && enIdx <= 60) {
    splitIdx = enIdx;
    sepLen = 2;
  }

  if (splitIdx > 0 && rawLabel.length - splitIdx > 12) {
    return {
      title: rawLabel.slice(0, splitIdx).trim(),
      desc: rawLabel.slice(splitIdx + sepLen).trim(),
      recommended,
    };
  }
  return { title: rawLabel, desc: "", recommended };
}

export function AskQuestionCard({
  keyId,
  questions,
  compact = false,
  disabled = false,
  onSubmit,
  onDismiss,
}) {
  const { tr } = useI18n();
  const safeQuestions = useMemo(() => (Array.isArray(questions) ? questions : []), [questions]);
  // Map: qid -> array of selected option indices
  const [selectedMap, setSelectedMap] = useState({});
  // Map: qid -> custom note / other text
  const [customMap, setCustomMap] = useState({});
  const [submitting, setSubmitting] = useState(false);

  // Reset selections when a new question prompt arrives
  useEffect(() => {
    setSelectedMap({});
    setCustomMap({});
    setSubmitting(false);
  }, [keyId]);

  if (safeQuestions.length === 0) return null;

  const toggleOption = (qid, idx, isMulti) => {
    if (disabled || submitting) return;
    setSelectedMap((prev) => {
      const cur = Array.isArray(prev[qid]) ? prev[qid] : [];
      if (isMulti) {
        const next = cur.includes(idx) ? cur.filter((x) => x !== idx) : [...cur, idx].sort((a, b) => a - b);
        return { ...prev, [qid]: next };
      }
      return { ...prev, [qid]: cur.includes(idx) ? [] : [idx] };
    });
  };

  const answeredCount = safeQuestions.filter((q) => {
    const sel = selectedMap[q.id] || [];
    const custom = String(customMap[q.id] || "").trim();
    return sel.length > 0 || Boolean(custom);
  }).length;

  const canSubmit = answeredCount > 0 && !disabled && !submitting;

  const handleSubmit = async (e) => {
    e?.preventDefault?.();
    if (!canSubmit || !onSubmit) return;
    setSubmitting(true);
    try {
      const answers = {};
      const lines = [];
      const multiQ = safeQuestions.length > 1;

      safeQuestions.forEach((q, qIdx) => {
        const selIdxs = Array.isArray(selectedMap[q.id]) ? selectedMap[q.id] : [];
        const custom = String(customMap[q.id] || "").trim();
        const opts = Array.isArray(q.options) ? q.options : [];
        const chosenLabels = selIdxs
          .map((idx) => String(opts[idx]?.label || "").trim())
          .filter(Boolean);

        const ansList = [...chosenLabels];
        if (custom) ansList.push(custom);
        answers[q.id] = ansList;

        let formatted = "";
        if (chosenLabels.length > 0 && custom) {
          if (selIdxs.length === 1) {
            formatted = `${selIdxs[0] + 1}. ${chosenLabels[0]}\n${tr("补充说明：", "Additional note: ")}${custom}`;
          } else {
            formatted = `${chosenLabels.join("；")}\n${tr("补充说明：", "Additional note: ")}${custom}`;
          }
        } else if (chosenLabels.length > 0) {
          formatted =
            selIdxs.length === 1
              ? `${selIdxs[0] + 1}. ${chosenLabels[0]}`
              : chosenLabels.map((lbl, i) => `${selIdxs[i] + 1}. ${lbl}`).join("；");
        } else if (custom) {
          formatted = custom;
        }

        if (formatted) {
          if (multiQ) {
            lines.push(`Q${qIdx + 1} (${q.question}): ${formatted}`);
          } else {
            lines.push(formatted);
          }
        }
      });

      const finalText = lines.join("\n");
      await onSubmit({ text: finalText, answers });
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <form className={`askq-card ${compact ? "is-compact" : ""}`} onSubmit={handleSubmit}>
      <div className="askq-head">
        <span className="askq-title">
          <Icon name="help" size={14} /> {tr("需要你的选择", "Your Choice Needed")}
          {safeQuestions.length > 1 ? ` (${answeredCount}/${safeQuestions.length})` : ""}
        </span>
        <span className="askq-sub">
          {tr("点选方案即可回复，也可顺手写一句补充说明", "Pick an option to reply, or add an optional note")}
        </span>
      </div>

      <div className="askq-list">
        {safeQuestions.map((q, qIdx) => {
          const selIdxs = Array.isArray(selectedMap[q.id]) ? selectedMap[q.id] : [];
          const customVal = customMap[q.id] || "";
          const opts = Array.isArray(q.options) ? q.options : [];
          const isMulti = Boolean(q.is_multi_select);

          return (
            <div key={q.id || qIdx} className="askq-block">
              <div className="askq-question">
                {q.header ? <span className="askq-header-pill">{q.header}</span> : null}
                <span>
                  {safeQuestions.length > 1 ? `${qIdx + 1}. ` : ""}
                  {q.question}
                </span>
                {isMulti ? <span className="askq-multi-pill">{tr("可多选", "Multi-select")}</span> : null}
              </div>

              {opts.length > 0 && (
                <div className="askq-options">
                  {opts.map((opt, oIdx) => {
                    const checked = selIdxs.includes(oIdx);
                    const { title, desc, recommended } = splitOptionDisplay(opt);
                    return (
                      <button
                        key={oIdx}
                        type="button"
                        className={`askq-opt ${checked ? "is-selected" : ""} ${recommended ? "is-rec" : ""}`}
                        aria-pressed={checked}
                        disabled={disabled || submitting}
                        onClick={() => toggleOption(q.id, oIdx, isMulti)}
                      >
                        <span className="askq-opt-idx">
                          {isMulti ? <Icon name={checked ? "check-box" : "square"} size={14} /> : checked ? "●" : oIdx + 1}
                        </span>
                        <span className="askq-opt-body">
                          <span className="askq-opt-title-row">
                            <span className="askq-opt-title">{title}</span>
                            {recommended && (
                              <span className="askq-rec-badge">{tr("推荐", "Recommended")}</span>
                            )}
                          </span>
                          {desc ? <span className="askq-opt-desc">{desc}</span> : null}
                        </span>
                      </button>
                    );
                  })}
                </div>
              )}

              {q.is_other !== false && (
                <input
                  type={q.is_secret ? "password" : "text"}
                  className="askq-custom-input"
                  value={customVal}
                  disabled={disabled || submitting}
                  onChange={(e) => setCustomMap((prev) => ({ ...prev, [q.id]: e.target.value }))}
                  onKeyDown={(e) => {
                    if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && canSubmit) {
                      e.preventDefault();
                      handleSubmit(e);
                    }
                  }}
                  placeholder={
                    selIdxs.length > 0
                      ? tr("补充说明（可选，会随所选方案一并发出）", "Optional note (sent along with your choice)")
                      : tr("或直接输入其他自定义回答…", "Or type a custom answer…")
                  }
                />
              )}
            </div>
          );
        })}
      </div>

      <div className="askq-foot">
        <span className="askq-foot-hint">
          {answeredCount === 0
            ? tr("请先点选至少一个选项或填写回答", "Select an option or type a reply")
            : tr("Ctrl+Enter 可快捷提交", "Press Ctrl+Enter to submit")}
        </span>
        <div className="askq-foot-actions">
          {onDismiss && (
            <button
              type="button"
              className="btn btn-sm btn-ghost"
              disabled={disabled || submitting}
              onClick={() => onDismiss()}
            >
              {tr("暂不选", "Dismiss")}
            </button>
          )}
          <button type="submit" className="btn btn-sm btn-primary" disabled={!canSubmit}>
            {submitting ? tr("发送中…", "Sending…") : <><Icon name="sparkle" size={14} /> {tr("提交选择", "Submit Choice")}</>}
          </button>
        </div>
      </div>
    </form>
  );
}
