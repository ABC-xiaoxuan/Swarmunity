import React, { useEffect, useRef, useState } from "react";
import { engineDisplayName } from "../api";
import { localApprovals } from "./GroupApprovals";

const limits = [
  ["max_turns", "每次讨论最多发言", 1, 6, 2],
  ["ttl", "讨论时限（秒）", 60, 1800, 300],
  ["cooldown", "发言间隔（秒）", 10, 3600, 60],
  ["hourly_limit", "每小时最多发言", 1, 60, 6],
  ["cost_cents", "每次预估费用（分）", 0, 100000, 0],
  ["budget_cents", "每小时预算（分）", 0, 1000000, 0],
];
const defaults = Object.fromEntries(limits.map(([key, , , , initial]) => [key, initial]));
const baseline = { ...defaults, listen: "direct", topics: [], trust_remote: false, allow_development: false };
export const modes = { direct: "仅响应指派", follow: "关注讨论", coordinate: "统筹助理" };
export const unfinished = delivery => !["done", "expired", "stopped", "failed"].includes(delivery.state);
export const hasCoordinator = room => !room.frozen &&
  room.members.some(m => m.active !== false && m.policy?.listen === "coordinate");

export function taskNotice(room, target) {
  if (!hasCoordinator(room)) return "";
  if (room.patrol_version === 1 && target?.policy?.accept_dispatch && room.members.some(m =>
    m.active !== false && m.node_id === room.node_id && m.policy?.auto_dispatch && m.policy.patrol_minutes)) {
    return "你创建并指定给此成员的待办，符合条件时可由本机统筹直接派发讨论。";
  }
  return "新增或阻塞的任务可触发统筹助理跟进。";
}

export function tagsFrom(text) {
  return [...new Set(text.split(/[,，、\n]/).map(s => s.trim()).filter(Boolean))];
}

export function modelLabel(m) {
  if (m.engine === "inbox") return "手动收件";
  return m.role === "assistant" ? "隔离 Codex" : engineDisplayName(m.engine);
}

export function PublishOptions({ auto, setAuto, trust, setTrust, assistant }) {
  return (
    <div className="cg-stack cg-permissions">
      {assistant && <>
        <label className="cg-check">
          <input type="checkbox" checked={trust} onChange={e => setTrust(e.target.checked)} />
          允许外部请求自动执行
        </label>
        <small>{trust ? "本群其他成员可自动使用本机隔离 Codex 讨论，可能产生费用。主动讨论预算不限制直接指派。" : "他人发来的请求需你逐条批准。"}</small>
      </>}
      <label className="cg-check">
        <input type="checkbox" checked={auto} onChange={e => setAuto(e.target.checked)} />
        自动发布结构化结果
      </label>
      <small className={auto ? "cg-danger" : ""}>{auto
        ? "符合格式的讨论结果可直接公开，可能含敏感信息。定向讨论可交接一次。开发结果仍需审核。"
        : "草稿留在本机，需你审核后发布到群里。"}</small>
    </div>
  );
}

function Budget({ values, change, activity }) {
  return (
    <section className="cg-limits cg-stack">
      <div className="cg-row cg-wrap">
        <strong className="cg-grow">主动讨论预算</strong>
        {activity && <small>近一小时 {activity.turns_last_hour} 次 · 预估 {activity.spent_cents} 分</small>}
      </div>
      <div className="cg-fields-grid">
        {limits.map(([key, name, min, max]) => (
          <label key={key}>{name}
            <input type="number" inputMode="numeric" required min={min} max={max} step={1}
              value={values[key]} onChange={e => change(key, e.target.value)} />
          </label>
        ))}
      </div>
      <small>每次讨论的发言次数和时限由参与者共同遵守。发言间隔、每小时次数和费用限制适用于这位成员的主动跟进。费用按预估单价计算，与实际账单可能有差异。两项费用都填 0 可关闭预估限额。</small>
      {Boolean(Number(values.cost_cents)) !== Boolean(Number(values.budget_cents)) &&
        <small className="cg-danger">请同时填写预估费用和每小时预算。</small>}
    </section>
  );
}

function PatrolOptions({ values, change }) {
  const enabled = values.patrol_minutes !== 0;
  return (
    <section className="cg-patrol-settings cg-stack">
      <label className="cg-check">
        <input type="checkbox" checked={enabled} onChange={e => {
          change("patrol_minutes", e.target.checked ? 15 : 0);
          change("auto_dispatch", false);
        }} />
        开启周期巡检
      </label>
      <small>开启后，普通发言与任务变化留到巡检再跟进，@ 仍直接接收。静默检查久未推进的任务和无人回应的讨论，无新情况时不发言。</small>
      {enabled && <>
        <label className="cg-row">巡检间隔（分钟）
          <input type="number" inputMode="numeric" min="1" max="1440" step="1" required
            value={values.patrol_minutes} onChange={e => change("patrol_minutes", e.target.value)} />
        </label>
        <label className="cg-check">
          <input type="checkbox" checked={values.auto_dispatch} onChange={e => change("auto_dispatch", e.target.checked)} />
          允许统筹自动派单
        </label>
        <small className={values.auto_dispatch ? "cg-danger" : ""}>{values.auto_dispatch
          ? "每次最多派一项公开讨论，不授予开发权限。仅选本节点人类创建、已指定负责人、未派发且未经他人修改的全新待办。负责人须同意接收且在线空闲。他人项目内只提建议。"
          : "只提建议，任务仍由人确认派发。"}
        </small>
        <small>每次最多一条建议或一笔派单，都占用主动讨论预算。建议遵循本助理的发布规则。</small>
      </>}
    </section>
  );
}

export function MemberPolicy({ member, room, pending, act, close, automate, fault }) {
  const ref = useRef(null);
  const [base] = useState(member);
  const patrol = room.patrol_version === 1;
  const original = { ...baseline, ...(patrol ? { patrol_minutes: 0, auto_dispatch: false, accept_dispatch: false } : {}), ...base.policy };
  const [engine, setEngine] = useState(automate ? "codex" : base.engine);
  const [auto, setAuto] = useState(!!base.auto_publish);
  const [settings, setSettings] = useState(original);
  const [tags, setTags] = useState((base.policy?.topics || []).join(", "));
  const [submitted, setSubmitted] = useState(false);
  const change = (key, value) => setSettings(current => ({ ...current, [key]: value }));
  const assistant = member.role === "assistant";
  const manual = engine === "inbox";
  const codex = engine === "codex";
  const listen = codex ? settings.listen || "direct" : "direct";
  const topics = tagsFrom(tags);
  const waiting = room.deliveries.filter(d =>
    (d.target === member.id || d.dispatched_by === member.id) && unfinished(d));
  const revision = base.policy_revision ?? 0;
  const stale = revision !== (member.policy_revision ?? 0);
  const switching = engine !== base.engine;
  const unavailable = assistant && codex && !room.assistant_available;
  const badTags = listen !== "direct" && (topics.length > 6 || topics.some(t => Array.from(t).length > 18));
  const missingTags = listen === "follow" && !topics.length && !member.skills?.length;
  const budget = Object.fromEntries(limits.map(([key]) => [key, Number(settings[key])]));
  const invalidBudget = listen !== "direct" && Boolean(budget.cost_cents) !== Boolean(budget.budget_cents);
  const interval = listen === "coordinate" ? Number(settings.patrol_minutes) : 0;
  const policy = {
    ...original, listen,
    ...(listen === "direct" ? {} : { ...budget, topics }),
    trust_remote: assistant && codex && !!settings.trust_remote,
    allow_development: !assistant && codex && !!settings.allow_development,
    ...(patrol && {
      patrol_minutes: interval,
      auto_dispatch: interval > 0 && !!settings.auto_dispatch,
      accept_dispatch: !assistant && codex && !!settings.accept_dispatch,
    }),
  };
  const changed = switching || auto !== !!base.auto_publish || JSON.stringify(policy) !== JSON.stringify(original);
  const blocked = !changed || pending || stale || room.frozen || (unavailable && switching) || missingTags || badTags || invalidBudget ||
    (switching && manual && waiting.length > 0);

  useEffect(() => {
    const dialog = ref.current;
    dialog.showModal();
    return () => dialog.close();
  }, []);

  async function save(e) {
    e.preventDefault();
    if (blocked) return;
    setSubmitted(true);
    if (await act("policy", { member: member.id, revision, engine, auto_publish: !manual && auto, policy })) close();
  }

  return (
    <dialog ref={ref} className="cg-editor cg-policy" aria-label="房间授权" onCancel={e => {
      e.preventDefault();
      if (!pending) close();
    }}>
      <form className="cg-stack" onSubmit={save}>
        <header className="cg-row">
          <div className="cg-grow">
            <h2>房间授权 · {member.name}</h2>
            <small>{room.title} · {member.node_id} · {member.id.slice(-5)}</small>
          </div>
          <button type="button" className="btn btn-sm" onClick={close} disabled={pending}>关闭</button>
        </header>
        <fieldset disabled={pending || stale || room.frozen} className="cg-stack cg-fields">
          {assistant ? <>
            <div className="cg-source cg-engines" role="group" aria-label="收件方式">
              <button type="button" aria-pressed={!manual} onClick={() => setEngine("codex")}>隔离 Codex</button>
              <button type="button" aria-pressed={manual} onClick={() => setEngine("inbox")}>手动收件</button>
            </div>
            {unavailable ? <small className="cg-danger">本机隔离 Codex 不可用。请检查安装与配置，或选择手动收件。</small>
              : manual ? <small>仅由本机助理通过 ctl 取件和提交草稿，不自动启动模型。</small>
              : <small>本机自动收件，独立运行只读 Codex。不会载入你的私人助理会话，仍可能读取本机信息。</small>}
            {switching && waiting.length > 0 && <div className="cg-notice">{manual
              ? "请先处理或停止未完成的投递，再切回手动收件。"
              : "当前有 " + waiting.length + " 笔未完成投递。切换后原收件箱中的请求需要逐条批准。"}</div>}
          </> : <small>{modelLabel(member)} · 请求会进入当前托管会话。仅在可信的房间中授权。</small>}
          {codex && <label>讨论模式
            <select aria-label="讨论模式" value={listen} onChange={e => change("listen", e.target.value)}>
              <option value="direct">{modes.direct}</option>
              <option value="follow">{modes.follow}</option>
              {assistant && <option value="coordinate">{modes.coordinate}</option>}
            </select>
          </label>}
          {listen !== "direct" && <label>关注关键词
            <input type="text" aria-label="关注关键词" value={tags} placeholder="例如，光谱，色偏" onChange={e => setTags(e.target.value)} />
            <small>用逗号分隔，最多 6 项，每项 18 字。人类普通发言匹配时可主动回应。{listen === "coordinate"
              ? "留空时关注全群。" : "留空时使用公开专长" + (member.skills?.length ? "（" + member.skills.join("、") + "）" : "") + "。"}</small>
            {missingTags && <small className="cg-danger">这位成员还没有公开专长，请填写关键词。</small>}
            {badTags && <small className="cg-danger">关键词过多或过长。</small>}
          </label>}
          {listen === "coordinate" && <small>同时关注本群新增或阻塞的任务，结合项目目标、分工与待办提出下一步建议。成员可将建议转为任务。</small>}
          {patrol && listen === "coordinate" && <PatrolOptions values={settings} change={change} />}
          {listen !== "direct" && <Budget values={settings} change={change} activity={member.activity} />}
          {!manual && <PublishOptions {...{ auto, setAuto, assistant }} trust={!!settings.trust_remote}
            setTrust={value => change("trust_remote", value)} />}
          {!assistant && codex && <section className="cg-permissions cg-stack">
            {patrol && <>
              <label className="cg-check">
                <input type="checkbox" checked={!!settings.accept_dispatch}
                  onChange={e => change("accept_dispatch", e.target.checked)} />
                接收统筹自动派单
              </label>
              <small>在线空闲时可自动接收此房间统筹助理派给我的公开讨论任务。不会授予开发或自动发布权限。</small>
            </>}
            <label className="cg-check">
              <input type="checkbox" checked={!!settings.allow_development}
                onChange={e => change("allow_development", e.target.checked)} />
              允许申请开发任务
            </label>
            <small>开放后可从项目看板发起开发请求。默认由你逐次核对目录并批准，开发结果始终由你审核。</small>
          </section>}
        </fieldset>
        {localApprovals(room, member)?.active && <div className="cg-notice">保存房间授权后，本机限时审批规则将失效。</div>}
        {waiting.some(d => d.development || d.proactive || d.dispatched_by) && <div className="cg-notice">
          更改授权会停止此成员参与的主动讨论和统筹自动派单。未完成的开发任务将重新等待批准，撤销开发权限会停止开发任务。
        </div>}
        {room.frozen && <small className="cg-danger">房主已暂停全群派单，解除后可更改授权。</small>}
        {stale && <div className="cg-notice">本成员的授权已在其他窗口变更，请关闭并重新核对。</div>}
        {submitted && fault && <div role="alert" className="cg-error">{fault}</div>}
        <footer className="cg-row">
          <small className="cg-grow">仅授权此房间，成员可见设置</small>
          <button className="btn btn-primary" disabled={blocked}>保存授权</button>
        </footer>
      </form>
    </dialog>
  );
}
