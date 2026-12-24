import React, { useEffect, useState } from "react";
import { api, engineDisplayName, isAgentSource } from "../api";
import { modelLabel, modes, PublishOptions, tagsFrom, taskNotice, unfinished } from "./GroupPolicy";
import { ApprovalEditor, ApprovalStatus, localApprovals } from "./GroupApprovals";

export const statuses = {
  queued: "排队中", running: "处理中", approval: "待确认", steering: "纠偏待确认",
  review: "待审核", paused: "已暂停", done: "已发布", stopped: "已停止",
  expired: "已过期", failed: "投递失败", inbox: "待手动取件",
};

export function label(member) {
  if (!member) return "已离开";
  if (member.kind === "human") return member.name === member.node_id ? member.name : member.name + " · " + member.node_id;
  return member.name + " · " + agentSource(member);
}

export function agentSource(member) {
  const engine = modelLabel(member);
  return [member.node_id, member.role === "assistant" ? "助理 / " + engine : engine, member.id.slice(-5)].join(" · ");
}

function Availability({ value }) {
  const states = { online: "节点在线", away: "节点暂无心跳", unknown: "状态未知" };
  return <span className={"cg-presence is-" + (value || "unknown")}>{states[value] || states.unknown}</span>;
}

export function Avatar({ member }) {
  return (
    <span aria-hidden="true" className={"cg-avatar " + (member?.kind === "agent" ? "cg-bot" : "")}>
      {Array.from(member?.name || "?")[0]}
    </span>
  );
}

function Attach({ room, members, work, pending, act, onClose }) {
  const [items, setItems] = useState(null);
  const [error, setError] = useState("");
  const [id, setId] = useState(work || "");
  const [name, setName] = useState("");
  const [auto, setAuto] = useState(false);
  const [trust, setTrust] = useState(false);
  const [mode, setMode] = useState("managed");
  const assistant = mode !== "managed";
  const hasAssistant = members.some(m => m.node_id === room.node_id && m.role === "assistant");
  const [tags, setTags] = useState("");
  const skills = tagsFrom(tags);
  const enhanced = room.autonomy_version === 1;
  const invalidSkill = skills.length > 6 || skills.some(s => Array.from(s).length > 18);
  useEffect(() => {
    const abort = new AbortController();
    api("/api/snapshot", { signal: abort.signal })
      .then(data => setItems((data.items || []).filter(isAgentSource)))
      .catch(e => { if (!abort.signal.aborted) setError(e.message); });
    return () => abort.abort();
  }, []);
  const available = items?.filter(it => !members.some(m => m.work_id === it.work_id));
  const valid = assistant ? !hasAssistant && (mode === "inbox" || room.assistant_available) : available?.some(it => it.work_id === id);
  return (
    <form className="cg-box cg-stack" onSubmit={async e => {
      e.preventDefault();
      if (room.frozen || !valid || invalidSkill || !name.trim()) return;
      const profile = { name: name.trim(), skills };
      const ok = assistant
        ? await act("assistant", { ...profile, mode,
          ...(enhanced && mode === "codex" ? { auto_publish: auto, policy: { trust_remote: trust } } : {}),
        })
        : await act("attach", { ...profile, work_id: id, auto_publish: auto });
      if (ok) onClose();
    }}>
      <div className="cg-row">
        <h2 className="cg-grow">接入本机 Agent</h2>
        <button className="btn btn-xs" type="button" onClick={onClose}>取消</button>
      </div>
      <div className="cg-source" role="group" aria-label="接入方式">
        {[["managed", "托管会话"], ["codex", "本机助理（隔离 Codex）"], ["inbox", "本机助理（ctl 认领）"]].map(([value, text]) =>
          <button type="button" key={value} aria-pressed={mode === value}
            onClick={() => { setMode(value); setAuto(false); setTrust(false); }}>{text}
            {value !== "managed" && <small aria-hidden="true">{value === "inbox" ? "手动取件，不自动回复" :
              room.assistant_available ? "推荐 · 自动收件并生成草稿" : "需要安装与配置 Codex"}</small>}</button>)}
      </div>
      {assistant ? <small className={valid ? "" : "cg-danger"}>{hasAssistant
        ? enhanced ? "本机助理已在此房间，可在成员的「房间授权」中更换收件方式。" : "本机助理已在此房间。如需更换，请先退出当前助理。"
        : mode === "inbox" ? "由本机助理通过 ctl 认领任务、提交草稿，再由你审核发布。不会自动启动模型。"
        : valid ? enhanced ? "独立运行只读 Codex，仍可能读取本机信息。接入后可在「房间授权」开启关注讨论或统筹。"
          : "独立运行 Codex，外部指派需你确认。只读模式仍可读取本机信息，结果需经你审核后发布。"
        : "需先在本机配置 Codex，或改用 ctl 认领。"}</small>
        : error ? <p className="cg-danger">{error}</p> : !items ? <p>正在读取本机列表…</p> : !available.length ?
        <p>暂无可接入的托管会话。</p> :
        <label>选择托管会话 · 仅自己可见
          <select value={valid ? id : ""} onChange={e => setId(e.target.value)}>
            <option value="">请选择</option>
            {available.map(it => <option key={it.work_id} value={it.work_id}>
              {engineDisplayName(it.source_type)} · {it.title} · {it.work_id.slice(-8)}
            </option>)}
          </select>
        </label>}
      {(assistant ? valid : !!available?.length) && <>
        <label>群内公开名称
          <input type="text" placeholder="为 Agent 起个别名" value={name} maxLength={32}
            onChange={e => setName(e.target.value)} />
        </label>
        <label>公开专长
          <input type="text" placeholder="选填，如建模，统计，审校" value={tags} onChange={e => setTags(e.target.value)} />
          <small className={invalidSkill ? "cg-danger" : ""}>用逗号分隔，最多 6 项，每项 18 字以内。</small>
        </label>
        {!assistant && <small>仅在可信房间授权。外部请求会进入原会话。Codex 讨论使用只读模式，其他引擎需逐次确认，工具权限继承原引擎。</small>}
        {(!assistant || (enhanced && mode === "codex")) && <PublishOptions {...{ auto, setAuto, trust, setTrust, assistant }} />}
        <button className="btn btn-primary" disabled={room.frozen || pending || !valid || invalidSkill || !name.trim()}>授权接入此房间</button>
      </>}
    </form>
  );
}

function PatrolStatus({ member, room, act, pending }) {
  const patrol = member.activity?.patrol;
  const local = member.node_id === room.node_id;
  const dispatch = member.policy.auto_dispatch;
  function when(stamp) {
    const date = new Date(stamp * 1000);
    return date.toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
  }
  return (
    <section className="cg-patrol cg-stack">
      <div className="cg-row cg-wrap">
        <strong>每 {member.policy.patrol_minutes} 分钟巡检</strong>
        <span>{dispatch ? "可自动派单" : "仅提议"}</span>
      </div>
      <small>最近 · {patrol?.last_at ? when(patrol.last_at) : "尚未巡检"}</small>
      <small>下次 · {room.frozen ? "全群已暂停" : patrol?.next_at ? when(patrol.next_at) : "等待调度"}</small>
      <small role="status">{patrol?.detail || "无新情况时保持静默"}</small>
      {local && <>
        <button type="button" className="btn btn-sm" disabled={room.frozen || pending}
          onClick={() => act("patrol", { member: member.id, revision: member.policy_revision ?? 0 })}>立即巡检</button>
        <small>{dispatch ? "按预算最多派一项讨论或提出一条建议。" : "按预算最多提出一条建议，不派单。"}</small>
      </>}
    </section>
  );
}

function Activity({ member, room, jobs, jumpTo, openPolicy, act, pending }) {
  const local = member.node_id === room.node_id;
  const manual = member.engine === "inbox";
  const assist = member.role === "assistant";
  const active = member.policy?.listen && member.policy.listen !== "direct";
  const patrol = room.patrol_version === 1 && member.policy?.listen === "coordinate" && member.policy.patrol_minutes > 0;
  const missing = local && assist && !manual && !room.assistant_available;
  const groups = new Map();
  for (const job of jobs) {
    if (!groups.has(job.state)) groups.set(job.state, []);
    groups.get(job.state).push(job.id);
  }
  return (
    <div className="cg-activity cg-stack">
      <div className="cg-row cg-wrap">
        {!manual && <span className="cg-role">{modes[member.policy?.listen] || modes.direct}</span>}
        <small>{member.auto_publish ? "自动发布" : "本机审核"}</small>
        {member.policy?.allow_development && <small>可申请开发</small>}
        {room.patrol_version === 1 && member.policy?.accept_dispatch && <small>接收统筹派单</small>}
      </div>
      {manual && <div className="cg-notice cg-stack">
        <span>手动收件 · 不会自动回复</span>
        <small>需本机助理通过 ctl 取件和交稿。</small>
        {local && room.autonomy_version === 1 && <button className="btn btn-sm" disabled={room.frozen}
          onClick={() => openPolicy(member.id, true)}>开启自动收件</button>}
      </div>}
      {missing && <small className="cg-danger">本机隔离 Codex 暂不可用，请检查安装与配置。</small>}
      {!active && !missing && member.activity?.reason && !["仅接受指定任务", "手动收件，需本机通过 ctl 取件"].includes(member.activity.reason) &&
        <small className="cg-danger">{member.activity.reason}</small>}
      {!manual && assist && !missing && <small>{member.policy?.trust_remote ? "自动接收外部请求" : "外部请求需本机批准"}</small>}
      <ApprovalStatus approvals={localApprovals(room, member)} />
      {active && <small>
        {member.policy.topics?.length ? "关注 " + member.policy.topics.join("、") + " · " : ""}
        {member.activity?.reason || (patrol ? "按周期跟进，@ 仍直接接收"
          : member.policy.listen === "coordinate" ? "关注普通发言和任务动态" : "按专长或关键词跟进")}
      </small>}
      {patrol && <PatrolStatus {...{ member, room, act, pending }} />}
      {active && member.activity && <small>近一小时主动跟进 {member.activity.turns_last_hour} / {member.policy.hourly_limit} 次
        {!!member.policy.budget_cents && " · 预估 " + member.activity.spent_cents + " / " + member.policy.budget_cents + " 分"}
      </small>}
      {!!groups.size && <div className="cg-row cg-wrap">{[...groups].map(([state, ids]) =>
        <button key={state} className={"cg-job is-" + state} onClick={() => jumpTo("delivery-" + ids[0])}>
          {statuses[state] || state} {ids.length} ↗
        </button>)}</div>}
    </div>
  );
}

export function Members({ room, members, work, act, pending, onMention, jumpTo, openPolicy, fault }) {
  const [adding, setAdding] = useState(!!work);
  const [confirm, setConfirm] = useState("");
  const [approvalId, setApprovalId] = useState("");
  const editing = members.find(m => m.id === approvalId && localApprovals(room, m));
  return (
    <div className="cg-stack">
      {adding ? <Attach {...{ room, members, work, act, pending }} onClose={() => setAdding(false)} />
        : <button className="btn btn-accent" disabled={room.frozen} onClick={() => setAdding(true)}>＋ 接入本机 Agent</button>}
      {room.autonomy_version !== 1 && <small className="cg-notice">请升级节点与中继后使用房间授权和主动讨论。</small>}
      <small>在线只代表节点近期同步。点成员下的投递状态查看详情。</small>
      {["agent", "human"].map(kind => {
        const group = members.filter(m => m.kind === kind);
        return (
          <section key={kind}>
            <h2 className="cg-section">{kind === "agent" ? "Agent" : "人类"} · {group.length}</h2>
            {group.length === 0 && <small>接入 Agent 后，可在讨论中选择它来派单。</small>}
            {group.map(m => (
              <div className="cg-person" key={m.id}>
                <div className="cg-row">
                  <Avatar member={m} />
                  <span className="cg-grow">
                    <strong>{m.name}</strong>
                    {m.id === room.me && <span className="cg-pill">我</span>}
                    {kind === "human" && m.node_id === room.host_node_id && <span className="cg-pill">房主</span>}
                    {kind === "agent" && <Availability value={m.availability} />}
                    {kind === "agent" && <small>{agentSource(m)}</small>}
                    {!!m.skills?.length && <small className="cg-skills">{m.skills.join(" · ")}</small>}
                  </span>
                  <button className="btn btn-sm" disabled={room.frozen && kind === "agent"}
                    aria-label={"提及 " + label(m)} onClick={() => onMention(m.id)}>@</button>
                </div>
                {kind === "agent" && <Activity member={m} {...{ room, jumpTo, openPolicy, act, pending }}
                  jobs={room.deliveries.filter(d => d.target === m.id && unfinished(d))} />}
                {kind === "agent" && m.node_id === room.node_id && (
                  <div className="cg-row cg-wrap cg-detach">
                    {confirm === m.id ? <>
                      <button className="btn btn-xs btn-danger" disabled={pending} onClick={() => act("detach", { member: m.id })}>确认退出此群</button>
                      <button className="btn btn-xs" onClick={() => setConfirm("")}>取消</button>
                    </> : <>
                      {room.autonomy_version === 1 &&
                        <button className="btn btn-xs" onClick={() => openPolicy(m.id)}>房间授权</button>}
                      {localApprovals(room, m) &&
                        <button className="btn btn-xs" onClick={() => setApprovalId(m.id)}>审批设置</button>}
                      <button className="btn btn-xs btn-ghost" onClick={() => setConfirm(m.id)}>退出</button>
                    </>}
                  </div>
                )}
              </div>
            ))}
          </section>
        );
      })}
      {editing && <ApprovalEditor key={editing.id} member={editing} close={() => setApprovalId("")}
        {...{ members, room, pending, act, fault, label, jumpTo }} />}
    </div>
  );
}

const kinds = { note: "笔记", task: "任务", decision: "决策", link: "链接", pin: "置顶" };

export function ProjectOptions({ projects = [], include }) {
  return <>
    <option value="">未归类</option>
    {projects.filter(p => !p.archived || p.id === include).map(p =>
      <option key={p.id} value={p.id}>{p.name}{p.archived ? "（已归档）" : ""}</option>)}
  </>;
}

export function Space({ room, members, byId, act, pending, task, clearTask, jumpTo, inspectTask }) {
  const [kind, setKind] = useState("note");
  const [text, setText] = useState("");
  const [target, setTarget] = useState("");
  const [project, setProject] = useState("");
  useEffect(() => {
    if (!task) return;
    setKind("task");
    setText(task.text.slice(0, 2000));
    setTarget("");
    setProject("");
  }, [task]);
  return (
    <div className="cg-stack">
      <form className="cg-stack" onSubmit={async e => {
        e.preventDefault();
        const extra = kind === "task" ? { target, project_id: project } : {};
        if (await act("space", { kind, text: text.trim(), message_id: task?.id, ...extra })) {
          setText("");
          setTarget("");
          setProject("");
          clearTask();
        }
      }}>
        <select aria-label="资料类型" value={kind} onChange={e => setKind(e.target.value)}>
          {Object.entries(kinds).map(([value, name]) => <option key={value} value={value}>添加{name}</option>)}
        </select>
        {task && <div className="cg-row"><small className="cg-grow">关联 {label(byId.get(task.author))} 的消息</small>
          <button className="btn btn-xs" type="button" onClick={clearTask}>移除关联</button>
        </div>}
        <textarea rows={3} maxLength={2000} placeholder={kind === "link" ? "https://…" : "写下" + kinds[kind] + "，全体成员可见"}
          aria-label="群空间内容" value={text} disabled={pending} onChange={e => setText(e.target.value)} />
        {kind === "task" && <>
          <select value={target} aria-label="任务负责人" onChange={e => setTarget(e.target.value)}>
            <option value="">暂未指派</option>
            {members.map(m => <option key={m.id} value={m.id}>{label(m)}</option>)}
          </select>
          <select value={project} aria-label="任务所属项目" onChange={e => setProject(e.target.value)}>
            <ProjectOptions projects={room.projects} />
          </select>
          <small>可在「项目」中管理待办和派单。{taskNotice(room, byId.get(target))}</small>
        </>}
        <button className="btn btn-accent" disabled={pending || !text.trim()}>保存到群空间</button>
      </form>
      {!room.space.length && <p className="cg-empty">把重要消息置顶，或在这里记录决策和任务。</p>}
      {[...room.space].reverse().map(s => (
        <div key={s.id} className="cg-box cg-stack">
          <div className="cg-row">
            <span className="cg-pill">{kinds[s.kind]}</span>
            <small className="cg-grow">{label(byId.get(s.author))}</small>
            {s.kind === "task" && s.can_edit && (
              <button className="btn btn-xs" disabled={pending} onClick={() => act("task", {
                item: s.id, revision: s.revision, status: s.done ? "todo" : "done",
              })}>
                {s.done ? "重新打开" : "标为完成"}
              </button>
            )}
          </div>
          {s.kind === "link" && /^https?:\/\/\S+$/i.test(s.text)
            ? <a href={s.text} target="_blank" rel="noopener noreferrer">{s.text} ↗</a>
            : <div className="cg-text">{s.done ? <s>{s.text}</s> : s.text}</div>}
          {s.target && <small>负责人 · {label(byId.get(s.target))}{byId.get(s.target)?.active === false && "（已退出）"}</small>}
          {s.kind === "task" && <button className="btn btn-xs" onClick={() => inspectTask(s.id)}>
            查看任务 · {room.projects?.find(p => p.id === s.project_id)?.name || "未归类"} ↗
          </button>}
          {s.message_id && room.messages.some(m => m.id === s.message_id) &&
            <button className="btn btn-xs btn-ghost" onClick={() => jumpTo("message-" + s.message_id)}>查看原消息</button>}
        </div>
      ))}
    </div>
  );
}
