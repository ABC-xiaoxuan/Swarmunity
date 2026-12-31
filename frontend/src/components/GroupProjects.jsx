import React, { useEffect, useRef, useState } from "react";
import { label, ProjectOptions, statuses } from "./GroupPanels";
import { hasCoordinator, taskNotice } from "./GroupPolicy";
import { localApprovals } from "./GroupApprovals";
import "./group-projects.css";

const stages = { todo: "待办", doing: "进行中", blocked: "阻塞", review: "待验收", done: "已完成" };
const importance = { high: "高", normal: "普通", low: "低" };

function options(names) {
  return Object.entries(names).map(([id, text]) => <option key={id} value={id}>{text}</option>);
}

function ownerLabel(member) {
  return label(member) + (member?.active === false ? "（已退出）" : "");
}

function overdue(item) {
  if (!item.due || item.done) return false;
  const d = new Date();
  const today = [d.getFullYear(), d.getMonth() + 1, d.getDate()].map(n => String(n).padStart(2, "0")).join("-");
  return item.due < today;
}

function TaskCard({ item, byId, project, open, edit, room, pending }) {
  const owner = byId.get(item.target);
  return (
    <article className="cg-work-card cg-box cg-stack">
      <div className="cg-row cg-wrap">
        <span className={"cg-priority is-" + item.priority}>{importance[item.priority]}优先级</span>
        {item.due && <time className={overdue(item) ? "cg-danger" : ""}>{overdue(item) ? "逾期 " : ""}{item.due}</time>}
      </div>
      <button className="cg-work-title" onClick={open} title={item.text}>{item.text}</button>
      {item.note && <small className="cg-work-note">{item.note}</small>}
      {project && <small>{project.name}</small>}
      <small className="cg-work-owner">{item.target ? ownerLabel(owner) : "未认领"}</small>
      {item.execution && <span className="cg-status">{item.execution.development ? "开发任务" : "执行"} · {statuses[item.execution.state] || item.execution.state}</span>}
      <div className="cg-row cg-wrap">
        {item.can_edit && <select className="cg-grow" aria-label="快速变更状态" value={item.status} disabled={pending}
          onChange={e => edit(item, { status: e.target.value })}>{options(stages)}</select>}
        {item.can_claim && <button className="btn btn-sm" disabled={pending}
          onClick={() => edit(item, { target: room.me })}>认领</button>}
        <button className="btn btn-sm" onClick={open}>查看详情</button>
      </div>
    </article>
  );
}

function TaskExecution({ item, room, byId, go }) {
  const run = item.execution;
  const delivery = run && room.deliveries.find(d => d.id === run.delivery);
  const find = id => room.messages.find(m => m.id === id);
  const source = find(item.message_id);
  const result = find(run?.result_id);
  return <>
    {source && <button type="button" className="cg-quote" onClick={() => go("message-" + source.id)}>
      原消息 · {label(byId.get(source.author))} · {source.text}
    </button>}
    {run && <section className="cg-run cg-stack">
      <div className="cg-row cg-wrap">
        <strong className="cg-grow">{run.development ? "开发任务" : "执行"} · {statuses[run.state] || run.state}</strong>
        {find(run.message_id) && <button type="button" className="btn btn-xs"
          onClick={() => go("message-" + run.message_id)}>查看派发消息 ↗</button>}
      </div>
      <small>{run.detail}</small>
      {delivery?.approval_note && localApprovals(room, byId.get(delivery.target)) &&
        <small>本机审批 · {delivery.approval_note}</small>}
      {delivery?.can_approve && !room.frozen && <button type="button" className="btn btn-accent btn-sm"
        onClick={() => go("delivery-" + delivery.id)}>前往审批 ↗</button>}
      {result && <>
        <div className="cg-text">{result.text}</div>
        <button type="button" className="btn btn-sm" onClick={() => go("message-" + result.id)}>查看公开结果 ↗</button>
      </>}
    </section>}
    {!!item.history?.length && <details className="cg-history">
      <summary>变更记录 · {item.history.length}</summary>
      {[...item.history].reverse().map((h, i) => <div key={i}>
        <time>{new Date(h.ts * 1000).toLocaleString("zh-CN")} · {h.by === "system" ? "系统" : label(byId.get(h.by))}</time>
        {stages[h.status]} · {h.target ? ownerLabel(byId.get(h.target)) : "未认领"}
        {h.note && <div className="cg-text">{h.note}</div>}
      </div>)}
    </details>}
  </>;
}

function TaskFields({ value, change, members, room, creating, editable }) {
  return (
    <fieldset className="cg-fields cg-stack" disabled={!editable}>
      <label>任务内容
        <textarea rows={3} maxLength={2000} value={value.text} required onChange={e => change("text", e.target.value)} />
      </label>
      <div className="cg-fields-grid">
        <label>所属项目
          <select aria-label="所属项目" value={value.project_id} onChange={e => change("project_id", e.target.value)}>
            <ProjectOptions projects={room.projects} include={value.project_id} />
          </select>
        </label>
        <label>负责人
          <select aria-label="负责人" value={value.target} onChange={e => change("target", e.target.value)}>
            <option value="">未认领</option>
            {value.target && !members.some(m => m.id === value.target) &&
              <option value={value.target}>{ownerLabel(room.members.find(m => m.id === value.target))}</option>}
            {members.map(m => <option key={m.id} value={m.id}>{label(m)}</option>)}
          </select>
        </label>
        <label>优先级
          <select aria-label="优先级" value={value.priority} onChange={e => change("priority", e.target.value)}>{options(importance)}</select>
        </label>
        <label>截止日期
          <input type="date" value={value.due} onChange={e => change("due", e.target.value)} />
        </label>
      </div>
      {!creating && <label>任务状态
        <select aria-label="任务状态" value={value.status} onChange={e => change("status", e.target.value)}>{options(stages)}</select>
      </label>}
      <label>进展或阻塞说明
        <textarea rows={2} maxLength={500} value={value.note} onChange={e => change("note", e.target.value)} />
      </label>
    </fieldset>
  );
}

function ProjectFields({ value, change, editable }) {
  return (
    <fieldset className="cg-stack cg-fields" disabled={!editable}>
      <label>项目名称
        <input type="text" value={value.name} maxLength={48} required onChange={e => change("name", e.target.value)} />
      </label>
      <label>项目目标
        <textarea rows={3} value={value.goal} maxLength={500} onChange={e => change("goal", e.target.value)} />
      </label>
    </fieldset>
  );
}

function Editor({ project, current, defaults, pending, act, fault, byId, room, members, openCount, close, saved, jumpTo }) {
  const ref = useRef(null);
  const [base, setBase] = useState(current || defaults);
  const [changes, setChanges] = useState({});
  const [dispatchRevision, setDispatchRevision] = useState(null);
  const [development, setDevelopment] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const creating = !current;
  const editable = creating || current.can_edit;
  const stale = !creating && current.revision !== base.revision;
  const dirty = Object.keys(changes).length > 0;
  const value = { ...base, ...changes };
  const canDispatch = !project && !room.frozen && current?.can_dispatch && !dirty && !stale;
  const confirming = canDispatch && dispatchRevision === current.revision;
  const developer = byId.get(current?.target);
  const canDevelop = room.autonomy_version === 1 && developer?.engine === "codex" &&
    developer.role !== "assistant" && developer.policy?.allow_development;
  function change(key, next) {
    setDispatchRevision(null);
    const patch = { ...changes, [key]: next };
    if (base[key] === next) delete patch[key];
    setChanges(patch);
  }
  useEffect(() => {
    const dialog = ref.current;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  useEffect(() => {
    if (!dirty && stale) setBase(current);
  }, [current, dirty, stale]);

  async function commit(extra, op = project ? "project_edit" : "task", stay = false) {
    setSubmitted(true);
    const id = project ? { project_id: current.id } : { item: current.id };
    if (await act(op, { ...id, revision: base.revision, ...extra }) && !stay) close();
  }
  async function submit(e) {
    e.preventDefault();
    if (pending || stale || !editable || confirming) return;
    if (!creating) {
      if (dirty) await commit(changes);
    } else {
      setSubmitted(true);
      const result = await act(project ? "project" : "space", project ? value : { ...value, kind: "task" });
      if (result) saved(result);
    }
  }
  const go = id => { close(); jumpTo(id); };
  const heading = project ? (creating ? "新建项目" : "项目设置") : (creating ? "新增任务" : "任务详情");
  return (
    <dialog ref={ref} className="cg-editor" aria-label={heading} onCancel={e => {
      e.preventDefault();
      if (!pending) close();
    }}>
      <form className="cg-stack" onSubmit={submit}>
        <div className="cg-row">
          <h2 className="cg-grow">{heading}</h2>
          <button type="button" className="btn btn-sm" disabled={pending} onClick={close}>关闭</button>
        </div>
        {stale && dirty && <div className="cg-notice cg-stack">
          <strong>其他成员已更新，草稿已保留。</strong>
          <div className="cg-text">{project ? current.name + " · " + current.goal : current.text + "\n" +
            [stages[current.status], current.target ? label(byId.get(current.target)) : "未认领",
              room.projects?.find(p => p.id === current.project_id)?.name || "未归类", importance[current.priority],
              current.due, current.note].filter(Boolean).join(" · ")}</div>
          <button type="button" className="btn btn-sm" onClick={() => setBase(current)}>基于最新版本继续编辑</button>
        </div>}
        {project ? <ProjectFields {...{ value, change }} editable={editable && !pending} />
          : <TaskFields {...{ value, change, room, members, creating }} editable={editable && !pending && !confirming} />}
        {editable && !project && <small>任务与进展在群内可见。{taskNotice(room, byId.get(value.target))}</small>}
        {submitted && fault && <div role="alert" className="cg-error">{fault}</div>}
        {!confirming && <div className="cg-row cg-wrap">
          {editable && <button className="btn btn-primary cg-grow"
            disabled={pending || stale || (!creating && !dirty) || !(project ? value.name : value.text).trim()}>
            {creating ? (project ? "创建项目" : "创建任务") : "保存更改"}
          </button>}
          {project && !creating && editable && <button type="button" className="btn"
            disabled={pending || stale || dirty || (!current.archived && !!openCount)}
            onClick={() => commit({ archived: !current.archived })}>{current.archived ? "取消归档" : "归档项目"}</button>}
          {!project && current?.can_claim && <button type="button" className="btn" disabled={pending || dirty || stale}
            onClick={() => commit({ target: room.me })}>认领</button>}
          {!project && current?.status === "review" && editable && <button type="button" className="btn btn-accent"
            disabled={pending || dirty || stale} onClick={() => commit({ status: "done" })}>验收完成</button>}
          {canDispatch && <button type="button" className="btn btn-accent" disabled={pending}
            onClick={() => { setDevelopment(false); setDispatchRevision(current.revision); }}>派发给 Agent</button>}
        </div>}
        {confirming && <div className="cg-notice cg-stack">
          <strong>派发给 {label(byId.get(current.target))}</strong>
          <span>群内派发消息将展示任务标题和备注。{development
            ? "开发轮次仅收到任务正文和备注。请写明需要修改与验证的内容。"
            : "负责人会收到任务正文、备注、所属项目名称与目标、优先级、截止日期和来源消息。不会附带其他项目或最近聊天。"}</span>
          {(canDevelop || development) && <label className="cg-check">
            <input type="checkbox" checked={development} disabled={pending}
              onChange={e => setDevelopment(e.target.checked)} />
            申请开发任务
          </label>}
          {development ? <small className="cg-danger">{canDevelop
            ? "申请在目标工作区修改文件。节点所有者核对工作目录并批准后才会执行，结果须人工审核。"
            : "开发权限已撤销。取消勾选后可派发讨论任务。"}</small>
            : <small>仅讨论 · 不授权修改代码。{!canDevelop && room.autonomy_version === 1 &&
              "如需开发，请由托管 Codex 的所属用户在「成员 → 房间授权」中开启申请。"}</small>}
          <div className="cg-row">
            <button type="button" className="btn" disabled={pending} onClick={() => setDispatchRevision(null)}>取消</button>
            <button type="button" className="btn btn-primary" disabled={pending || (development && !canDevelop)}
              onClick={() => commit({}, development ? "develop" : "dispatch", true)}>
              {development ? "确认申请开发" : "确认派发"}
            </button>
          </div>
        </div>}
        {project && !creating && !!openCount && <small>完成或移出剩余 {openCount} 项任务后可归档。</small>}
        {!project && current && <TaskExecution item={current} {...{ room, byId, go }} />}
      </form>
    </dialog>
  );
}

export function Projects({ room, byId, pending, act, inspectTask, focusTask, close, ...props }) {
  const projects = room.projects || [];
  const [scope, setScope] = useState("all");
  const [mine, setMine] = useState(false);
  const [stage, setStage] = useState("");
  const [late, setLate] = useState(false);
  const [editor, setEditor] = useState(null);
  const [quick, setQuick] = useState("");
  const [query, setQuery] = useState("");
  const selected = projects.find(p => p.id === scope);
  const tasks = room.space.filter(s => s.kind === "task");
  const scoped = tasks.filter(t => scope === "all" || (t.project_id || "") === scope);
  const done = scoped.filter(t => t.done).length;
  const blocked = scoped.filter(t => t.status === "blocked").length;
  const expired = scoped.filter(overdue).length;
  const visible = scoped.filter(t =>
    (!mine || byId.get(t.target)?.node_id === room.node_id) && (!late || overdue(t)) &&
    (!stage || t.status === stage) && [t.text, t.note, byId.get(t.target)?.name].some(
      s => s?.toLowerCase().includes(query.trim().toLowerCase())));
  const rank = { high: 1, normal: 2, low: 3 };
  visible.sort((a, b) => Number(overdue(b)) - Number(overdue(a)) ||
    rank[a.priority] - rank[b.priority] || (a.due || "z").localeCompare(b.due || "z") || b.ts - a.ts);
  const needsProject = editor?.kind === "project";
  const current = (needsProject ? projects : tasks).find(t => t.id === editor?.id);
  const projectId = !selected || selected.archived ? "" : selected.id;
  const defaults = needsProject ? { name: "", goal: "" } :
    { text: quick, project_id: projectId, priority: "normal", note: "", due: "", target: "" };

  useEffect(() => {
    if (focusTask) setEditor({ kind: "task", id: focusTask.id });
  }, [focusTask]);
  function edit(item, patch) {
    return act("task", { item: item.id, revision: item.revision, ...patch });
  }
  function clearFilters() {
    setMine(false);
    setLate(false);
    setStage("");
    setQuery("");
  }
  function saved(result) {
    if (needsProject && !current) {
      const created = result.projects.find(p => !projects.some(o => o.id === p.id) && p.author === room.me);
      if (created) setScope(created.id);
    } else if (!current) {
      const created = result.space.find(t => t.kind === "task" && !tasks.some(o => o.id === t.id) && t.author === room.me);
      if (created && scope !== "all") setScope(created.project_id);
      setQuick("");
    }
    clearFilters();
    setEditor(null);
  }
  return (
    <section className="cg-projects" aria-label="群项目与待办">
      <header className="cg-project-head cg-row cg-wrap">
        <button type="button" className="btn btn-sm cg-desktop" onClick={close}>← 返回讨论</button>
        <h2>群待办</h2>
        <select className="cg-grow" aria-label="项目筛选" value={scope} onChange={e => { setScope(e.target.value); clearFilters(); }}>
          <option value="all">全部项目</option>
          <ProjectOptions projects={projects} />
          {projects.filter(p => p.archived).map(p => <option key={p.id} value={p.id}>{p.name}（已归档）</option>)}
        </select>
        {selected?.can_edit && <button className="btn btn-sm" onClick={() => setEditor({ kind: "project", id: selected.id })}>项目设置</button>}
        <button className="btn btn-sm" onClick={() => setEditor({ kind: "project" })}>新建项目</button>
      </header>
      {selected?.goal && <p className="cg-project-goal">{selected.goal}</p>}
      <div className="cg-stats cg-row cg-wrap">
        <strong>完成 {done} / {scoped.length}</strong>
        <progress max={scoped.length || 1} value={done} aria-label="完成进度" />
        <button aria-pressed={stage === "blocked"} onClick={() => setStage(stage === "blocked" ? "" : "blocked")}>阻塞 {blocked}</button>
        <button aria-pressed={late} onClick={() => setLate(!late)}>逾期 {expired}</button>
      </div>
      {!selected?.archived && <form className="cg-quick cg-stack" onSubmit={async e => {
        e.preventDefault();
        if (quick.trim() && await act("space", { kind: "task", text: quick.trim(), project_id: projectId })) {
          setQuick("");
          clearFilters();
        }
      }}>
        <div className="cg-row">
          <input className="cg-grow" type="text" aria-label="快速添加待办" maxLength={2000} disabled={pending}
            placeholder={selected ? "快速添加到当前项目" : "快速添加到未归类"} value={quick} onChange={e => setQuick(e.target.value)} />
          <button className="btn btn-accent" disabled={pending || !quick.trim()}>添加</button>
          <button className="btn btn-primary" type="button" onClick={() => setEditor({ kind: "task" })}>新增任务</button>
        </div>
        {hasCoordinator(room) && <small>统筹助理可跟进新增或阻塞的任务。未指定负责人的任务不会自动派发。</small>}
      </form>}
      <div className="cg-row cg-filters">
        <input type="text" placeholder="搜索内容、备注或负责人" aria-label="搜索待办" value={query} onChange={e => setQuery(e.target.value)} />
        <select aria-label="状态筛选" value={stage} onChange={e => setStage(e.target.value)}>
          <option value="">全部状态</option>{options(stages)}
        </select>
        <button aria-pressed={mine} title="包括本节点的人类、Agent 和助理" onClick={() => setMine(!mine)}>我负责</button>
        {(stage || mine || late || query) && <button onClick={clearFilters}>重置</button>}
      </div>
      {visible.length ? <div className={"cg-board" + (stage ? " is-filtered" : "")}>
        {Object.keys(stages).filter(s => !stage || stage === s).map(s => {
          const items = visible.filter(t => t.status === s);
          return (
            <section key={s} className={"cg-lane cg-stack is-" + s + (items.length ? "" : " is-empty")}>
              <h2>{stages[s]} <span>{items.length}</span></h2>
              {items.map(t => <TaskCard key={t.id} item={t} project={scope === "all" && projects.find(p => p.id === t.project_id)}
                {...{ pending, edit, byId, room }} open={() => inspectTask(t.id)} />)}
            </section>
          );
        })}
      </div> : <p className="cg-empty">{scoped.length ? "没有符合筛选条件的任务。" : "还没有待办。可以快速添加，或从讨论区把消息转为任务。"}</p>}
      {editor && <Editor {...props} {...{ room, byId, pending, act, current, defaults }} project={needsProject}
        openCount={scoped.length - done} close={() => setEditor(null)} saved={saved} />}
    </section>
  );
}
