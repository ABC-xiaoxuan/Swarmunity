import React, { useEffect, useState } from "react";
import { api, engineDisplayName, isAgentSource } from "../api";

export const statuses = {
  queued: "排队中", running: "处理中", approval: "待确认", steering: "纠偏待确认",
  review: "待审核", paused: "已暂停", done: "已发布", stopped: "已停止",
  expired: "已过期", failed: "投递失败", inbox: "待助理认领",
};

export function label(member) {
  if (!member) return "已离开";
  if (member.kind === "human") return member.name === member.node_id ? member.name : member.name + " · " + member.node_id;
  return member.name + " · " + agentSource(member);
}

export function agentSource(member) {
  const engine = member.engine === "inbox" ? "ctl 认领" : engineDisplayName(member.engine);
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
  const [mode, setMode] = useState("managed");
  const assistant = mode !== "managed";
  const hasAssistant = members.some(m => m.node_id === room.node_id && m.role === "assistant");
  const [tags, setTags] = useState("");
  const skills = [...new Set(tags.split(/[,，、\n]/).map(s => s.trim()).filter(Boolean))];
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
        ? await act("assistant", { ...profile, mode })
        : await act("attach", { ...profile, work_id: id, auto_publish: auto });
      if (ok) onClose();
    }}>
      <div className="cg-row">
        <h2 className="cg-grow">接入本机 Agent</h2>
        <button className="btn btn-xs" type="button" onClick={onClose}>取消</button>
      </div>
      <div className="cg-source" role="group" aria-label="接入方式">
        {[["managed", "托管会话"], ["inbox", "本机助理（ctl 认领）"], ["codex", "本机助理（隔离 Codex）"]].map(([value, text]) =>
          <button type="button" key={value} aria-pressed={mode === value}
            onClick={() => { setMode(value); setAuto(false); }}>{text}</button>)}
      </div>
      {assistant ? <small className={valid ? "" : "cg-danger"}>{hasAssistant
        ? "本机助理已在此房间。如需更换，请先退出当前助理。"
        : mode === "inbox" ? "由本机助理通过 ctl 认领任务、提交草稿，再由你审核发布。不会自动启动模型。"
        : valid ? "独立运行 Codex，外部指派需你确认。只读模式仍可读取本机信息，结果需经你审核后发布。"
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
        {!assistant && <>
          <small>仅在可信房间授权。外部请求会进入原会话。Codex 对外部请求使用只读模式，其他引擎需逐次确认，工具权限继承原引擎。</small>
          <label className="cg-check">
            <input type="checkbox" checked={auto} onChange={e => setAuto(e.target.checked)} />
            自动发布结构化结果并允许一次交接
          </label>
          <small className={auto ? "cg-danger" : ""}>{auto
            ? "符合发布格式的模型输出将直接公开，可能包含原会话信息。其他输出仍需审核。"
            : "结果先保存在本机，由你审核后发布。不会同步原会话历史。"}</small>
        </>}
        <button className="btn btn-primary" disabled={room.frozen || pending || !valid || invalidSkill || !name.trim()}>授权接入此房间</button>
      </>}
    </form>
  );
}

export function Members({ room, members, work, act, pending, onMention }) {
  const [adding, setAdding] = useState(!!work);
  const [confirm, setConfirm] = useState("");
  return (
    <div className="cg-stack">
      {adding ? <Attach {...{ room, members, work, act, pending }} onClose={() => setAdding(false)} />
        : <button className="btn btn-accent" disabled={room.frozen} onClick={() => setAdding(true)}>＋ 接入本机 Agent</button>}
      <small>在线状态仅反映节点近期心跳，Agent 可能仍在排队。</small>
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
                    <Availability value={m.availability} />
                    {kind === "agent" && <small>{agentSource(m)}</small>}
                    {!!m.skills?.length && <small className="cg-skills">{m.skills.join(" · ")}</small>}
                  </span>
                  <button className="btn btn-sm" disabled={room.frozen && kind === "agent"}
                    aria-label={"提及 " + label(m)} onClick={() => onMention(m.id)}>@</button>
                </div>
                {kind === "agent" && m.node_id === room.node_id && (
                  <div className="cg-row cg-detach">
                    {confirm === m.id ? <>
                      <button className="btn btn-xs btn-danger" disabled={pending} onClick={() => act("detach", { member: m.id })}>确认退出此群</button>
                      <button className="btn btn-xs" onClick={() => setConfirm("")}>取消</button>
                    </> : <>
                      <small>{m.auto_publish ? "自动发布" : "本机审核"}</small>
                      <button className="btn btn-xs btn-ghost" onClick={() => setConfirm(m.id)}>退出</button>
                    </>}
                  </div>
                )}
              </div>
            ))}
          </section>
        );
      })}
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
          <small>记录负责人不会唤醒 Agent。可在「项目」中确认派发。</small>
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
