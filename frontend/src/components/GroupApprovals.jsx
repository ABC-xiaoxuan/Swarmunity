import React, { useEffect, useRef, useState } from "react";

const stages = { requests: "外部讨论请求", results: "公开结果", development: "开发请求" };
const modes = { manual: "沿用原审批", auto: "自动批准", assistant: "委托助理" };
const outcomes = { pending: "审核中", approved: "已批准", manual: "转人工" };
const initial = { requests: "manual", results: "manual", development: "manual", sources: [], minutes: 30, limit: 3 };

export function localApprovals(room, member) {
  return room.node_approval_version === 1 && room.approval_version === 1 &&
    member?.kind === "agent" && member.engine !== "inbox" && member.active !== false &&
    member.node_id === room.node_id ? member.approvals : null;
}

function time(stamp) {
  return new Date(stamp * 1000).toLocaleString("zh-CN", {
    month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit",
  });
}

export function ApprovalStatus({ approvals }) {
  if (!approvals) return null;
  const { rules, active, detail, expires, used } = approvals;
  return <>
    {rules && <small className={active ? "cg-online" : ""}>
      {active ? "限时审批中" : "限时审批已结束"} · 已用 {used} / {rules.limit} 次
      {!!expires && " · " + time(expires) + " 到期"}
    </small>}
    {detail && <small>{detail}</small>}
  </>;
}

function ApprovalLog({ log, room, jumpTo, close, pending }) {
  const available = new Set(room.deliveries.map(d => d.id));
  return <details className="cg-history cg-approval-history">
    <summary>审批记录 · {log.length}</summary>
    {!log.length && <small>暂无审批记录</small>}
    {log.map((entry, index) => <div key={index}>
      <time>{time(entry.at)} · {stages[entry.stage]} · {modes[entry.mode]} · v{entry.revision}</time>
      <strong>{outcomes[entry.outcome]}</strong> {entry.detail}
      {available.has(entry.delivery) && <button type="button" className="cg-pill" disabled={pending}
        onClick={() => { close(); jumpTo("delivery-" + entry.delivery); }}>查看投递 ↗</button>}
    </div>)}
  </details>;
}

export function ApprovalEditor({ member, members, room, pending, act, fault, label, jumpTo, close }) {
  const ref = useRef(null);
  // Keep the authorization and local path seen on open, even as polling refreshes usage and logs.
  const [base] = useState(member);
  const [rules, setRules] = useState(() => ({ ...initial, ...base.approvals.rules }));
  const [confirmed, setConfirmed] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const current = member.approvals;
  const revision = base.approvals.revision;
  const policyRevision = base.policy_revision ?? 0;
  const stale = current.revision !== revision || (member.policy_revision ?? 0) !== policyRevision;
  const assistant = base.role === "assistant";
  const codex = base.engine === "codex";
  const request = assistant ? !base.policy?.trust_remote : !codex;
  const canDevelop = codex && !assistant && !!base.policy?.allow_development;
  const reasons = {
    requests: request ? "" : assistant ? "房间授权已允许外部请求自动执行。" : "托管 Codex 的只读讨论无需逐条批准。",
    results: base.auto_publish ? "房间授权已允许自动发布。如需限制来源，请先关闭自动发布。" : "",
    development: !canDevelop ? "仅开放给已在房间授权中允许申请开发的托管 Codex。"
      : !base.local_cwd ? "无法核实本机工作目录，请检查会话后重新打开。" : "",
  };
  const scope = members.filter(m => m.id !== member.id);
  const departed = rules.sources.filter(id => !scope.some(m => m.id === id));
  const projects = (room.projects || []).filter(p => p.author === room.me && !p.archived);
  const project = projects.find(p => p.id === rules.project_id);
  const discussion = rules.requests !== "manual" || rules.results !== "manual";
  const development = rules.development !== "manual";
  const delegated = Object.keys(stages).some(stage => rules[stage] === "assistant");
  const invalidStage = Object.keys(stages).some(stage => rules[stage] !== "manual" && reasons[stage]);
  const invalidCwd = !base.local_cwd || base.local_cwd !== member.local_cwd;
  const invalidSources = discussion && (!rules.sources.length || rules.sources.length > 16 || !!departed.length);
  const blocked = pending || stale || room.frozen || invalidStage || invalidSources ||
    (!development && !discussion) || (delegated && !room.assistant_available) ||
    (development && (!project || !confirmed || invalidCwd));

  function change(key, value) {
    setRules(prev => ({ ...prev, [key]: value }));
    if (key === "development" || key === "project_id") setConfirmed(false);
  }
  function toggle(id, checked) {
    change("sources", checked ? [...rules.sources, id] : rules.sources.filter(s => s !== id));
  }
  useEffect(() => {
    const dialog = ref.current;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  async function save(revoke) {
    if (pending || stale || (!revoke && blocked)) return;
    setSubmitted(true);
    const updated = await act("approvals", {
      member: base.id, revision, policy_revision: policyRevision,
      rules: revoke ? null : {
        requests: rules.requests, results: rules.results, development: rules.development,
        minutes: Number(rules.minutes), limit: Number(rules.limit),
        sources: discussion ? rules.sources : [],
        ...(development ? { project_id: project.id } : {}),
      },
      ...(!revoke && development ? { expected_cwd: base.local_cwd } : {}),
    });
    if (updated) close();
  }

  return <dialog className="cg-editor cg-policy cg-approval" aria-label="审批设置" ref={ref}
    onCancel={e => { e.preventDefault(); if (!pending) close(); }}>
    <form className="cg-stack" onSubmit={e => { e.preventDefault(); save(false); }}>
      <header className="cg-row">
        <div className="cg-grow">
          <h2>审批设置 · {member.name}</h2>
          <small>{room.title} · {member.node_id} · {member.id.slice(-5)} · 仅本机可见</small>
        </div>
        <button type="button" className="btn btn-sm" onClick={close} disabled={pending}>关闭</button>
      </header>
      <div className="cg-limits cg-stack">
        <ApprovalStatus approvals={current} />
        <small>仅适用于保存后的新投递。未授权的步骤继续按房间原有方式处理。更改房间授权或暂停全群派单后，审批规则失效。</small>
        <ApprovalLog log={current.log || []} {...{ room, jumpTo, close, pending }} />
      </div>
      <fieldset className="cg-stack cg-fields" disabled={pending || stale || room.frozen}>
        {Object.entries(stages).map(([stage, title]) => <div key={stage}>
          <label className="cg-row">
            <span className="cg-grow">{title}</span>
            <select aria-label={title} value={rules[stage]} disabled={!!reasons[stage] && rules[stage] === "manual"}
              onChange={e => change(stage, e.target.value)}>
              {Object.entries(modes).map(([mode, text]) => <option key={mode} value={mode}
                disabled={(mode === "assistant" && !room.assistant_available) || (mode !== "manual" && !!reasons[stage])}>
                {text}
              </option>)}
            </select>
          </label>
          {reasons[stage] && <small>{reasons[stage]}</small>}
        </div>)}
        <small className={!room.assistant_available && delegated ? "cg-danger" : ""}>{room.assistant_available
          ? "委托助理由本机独立的隔离 Codex 审核，无需助理入群。可能产生费用，无法判定时转人工。"
          : "本机隔离 Codex 暂不可用，无法委托助理。"}</small>
        {discussion && <section className="cg-limits cg-stack">
          <strong>允许来源 · 已选 {rules.sources.length} / 16</strong>
          <small>勾选自己可审核自己发起的讨论结果。勾选 Agent 可接收它交来的讨论。纠偏、会审、附件和主动跟进沿用原审批。</small>
          <div className="cg-candidates" role="group" aria-label="允许来源">
            {scope.map(m => <label key={m.id} className="cg-check">
              <input type="checkbox" aria-label={"允许来源 " + label(m)}
                checked={rules.sources.includes(m.id)} disabled={rules.sources.length >= 16 && !rules.sources.includes(m.id)}
                onChange={e => toggle(m.id, e.target.checked)} />
              {label(m)} {m.id === room.me ? "（我）" : m.kind === "human" ? "（人类）" : ""}
            </label>)}
            {departed.map(id => <label key={id} className="cg-danger cg-check">
              <input type="checkbox" checked onChange={() => toggle(id, false)} />
              已退出 · {id.slice(-5)}，请取消选择
            </label>)}
          </div>
          {invalidSources && <small className="cg-danger">请手选 1 至 16 位在群成员。</small>}
          {rules.requests !== "manual" && <small className="cg-danger">{assistant
            ? "获批的外部讨论将启动隔离 Codex，可能产生费用。"
            : "获批的外部讨论会进入原会话，沿用其工具权限。"}</small>}
          {rules.results !== "manual" && <small className="cg-danger">只代发结构化纯文字结果，内容会在群里公开，可能包含敏感信息。旧收件箱升级、开发结果和要求继续交接的回复仍需人工处理。</small>}
        </section>}
        {development && <section className="cg-limits cg-stack">
          <label>开发项目
            <select aria-label="开发项目" required value={project?.id || ""} onChange={e => change("project_id", e.target.value)}>
              <option value="">请选择你创建的未归档项目</option>
              {projects.map(p => <option key={p.id} value={p.id}>{p.name} · {p.id.slice(-5)}</option>)}
            </select>
          </label>
          {!projects.length && <small className="cg-danger">请先在项目看板创建项目。</small>}
          <small>仅限你在本机新建并亲自派发、未经他人编辑的任务。开发结果仍由你审核。</small>
          <div>本机工作目录<code dir="ltr">{base.local_cwd || "不可用"}</code></div>
          <small className="cg-danger">{invalidCwd ? "工作目录不可用或已变化，请关闭并重新核对。"
            : "批准后 Codex 可在此工作区运行命令、写入文件。收回审批无法撤销已执行的操作。"}</small>
          <label className="cg-check">
            <input type="checkbox" checked={confirmed && !invalidCwd} required disabled={invalidCwd}
              onChange={e => setConfirmed(e.target.checked)} />
            我已核对工作目录并接受写入风险
          </label>
        </section>}
        <div className="cg-fields-grid">
          <label>有效期（分钟）
            <input type="number" min="1" max="1440" step="1" required inputMode="numeric"
              value={rules.minutes} onChange={e => change("minutes", e.target.value)} />
          </label>
          <label>审批额度（次）
            <input type="number" min="1" max="100" step="1" required inputMode="numeric"
              value={rules.limit} onChange={e => change("limit", e.target.value)} />
          </label>
        </div>
        <small>保存后重新计时计数。有效期 1 至 1440 分钟，额度 1 至 100 次。每步占 1 次，请求与结果分开计数。</small>
      </fieldset>
      {room.frozen && <small className="cg-danger">已暂停全群派单，仅可收回审批。</small>}
      {stale && <div className="cg-notice">授权或审批规则已变更，请关闭并重新核对。</div>}
      {submitted && fault && <div role="alert" className="cg-error">{fault}</div>}
      <footer className="cg-row cg-wrap">
        {current.rules && <button type="button" className="btn btn-sm btn-danger"
          disabled={pending || stale} onClick={() => save(true)}>收回审批</button>}
        {!discussion && !development && !current.rules && <small>选择要委托或自动批准的步骤。</small>}
        <button className="btn btn-primary" disabled={blocked}>保存审批设置</button>
      </footer>
    </form>
  </dialog>;
}
