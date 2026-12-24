import React, { useState } from "react";
import { label, statuses } from "./GroupPanels";

const phases = {
  gathering: "收集答复", synthesizing: "汇总中", done: "已完成",
  stopped: "已停止", expired: "已过期", blocked: "答复不齐",
};

function progress(round) {
  return round.responses.filter(r => r.message_id).length + "/" + round.responses.length;
}

// Only server-issued message IDs can identify responses, independent of the message text.
export function roundLabels(rounds = []) {
  const labels = new Map();
  for (const round of rounds) {
    const id = round.id;
    labels.set(round.message_id, { id, text: "会审 · " + phases[round.state] + " " + progress(round) });
    for (const r of round.responses) {
      if (r.message_id) labels.set(r.message_id, { id, text: "会审答复" });
    }
    if (round.summary?.message_id) labels.set(round.summary.message_id, { id, text: "会审结论" });
  }
  return labels;
}

function NewRound({ agents, act, pending, jumpTo, frozen }) {
  const [question, setQuestion] = useState("");
  const [targets, setTargets] = useState([]);
  const [synthesizer, setSynthesizer] = useState("");
  const [minutes, setMinutes] = useState("15");
  const available = id => agents.some(m => m.id === id);
  const stale = targets.some(id => !available(id)) || (synthesizer && !available(synthesizer));
  const ready = !frozen && !stale && targets.length && synthesizer && question.trim();

  async function submit(e) {
    e.preventDefault();
    if (ready && await act("round", { text: question.trim(), targets, synthesizer, ttl: Number(minutes) * 60 })) {
      setQuestion("");
      setTargets([]);
      setSynthesizer("");
      jumpTo("cg-round-history", "rounds");
    }
  }
  return (
    <form className="cg-stack" onSubmit={submit}>
      <div>
        <h2>发起会审</h2>
        <small>多位 Agent 分别答复，再由一位成员根据已公开的答复汇总。问题、答复和结论会发布到讨论区。</small>
      </div>
      {!agents.length ? <p className="cg-empty">在「成员」接入助理或托管会话，即可发起会审。</p> : <>
        <textarea rows={3} maxLength={4000} disabled={pending} aria-label="会审问题" value={question}
          placeholder="写下议题、评估标准或需要比对的方案" onChange={e => setQuestion(e.target.value)} />
        <div>
          <div className="cg-row"><strong className="cg-grow">独立答复</strong><small>已选 {targets.length} / 8</small></div>
          <div className="cg-candidates" role="group" aria-label="独立答复">
            {agents.map(m => {
              const selected = targets.includes(m.id);
              return (
                <label className="cg-check" key={m.id}>
                  <input type="checkbox" checked={selected} disabled={pending || (!selected && targets.length >= 8)}
                    onChange={() => setTargets(selected ? targets.filter(id => id !== m.id) : [...targets, m.id])} />
                  <span>{label(m)}
                    {!!m.skills?.length && <small>{m.skills.join(" · ")}</small>}
                  </span>
                </label>
              );
            })}
          </div>
        </div>
        <label>汇总成员
          <select value={synthesizer} disabled={pending} onChange={e => setSynthesizer(e.target.value)}>
            <option value="">可选择答复者或其他 Agent</option>
            {agents.map(m => <option key={m.id} value={m.id}>{label(m)}</option>)}
          </select>
        </label>
        <label className="cg-row">时限
          <select className="cg-grow" value={minutes} disabled={pending} onChange={e => setMinutes(e.target.value)}>
            {[1, 5, 10, 15, 30, 45, 60].map(n => <option key={n} value={n}>{n} 分钟</option>)}
          </select>
        </label>
        <small>时限包含审核和汇总时间，到期后未发布的任务会作废。</small>
        {stale && <button className="btn btn-sm" type="button" onClick={() => {
          setTargets(targets.filter(available));
          if (!available(synthesizer)) setSynthesizer("");
        }}>移除已退出房间的成员</button>}
        <button className="btn btn-primary" disabled={pending || !ready}>发起会审</button>
      </>}
    </form>
  );
}

function RoundCard({ round, byId, messages, act, pending, jumpTo, frozen }) {
  const [confirm, setConfirm] = useState("");
  const summary = messages.get(round.summary?.message_id);
  const collecting = confirm === "collect";
  const canCollect = !frozen && round.can_collect;
  const controls = (collecting && canCollect) || (confirm === "stop" && round.can_stop);
  const deadline = new Date(round.deadline * 1000).toLocaleString("zh-CN", {
    month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit",
  });
  function response(item, final = false) {
    const published = messages.has(item.message_id);
    const linked = published ? "message-" + item.message_id : "delivery-" + item.delivery;
    return (
      <div className="cg-row cg-answer" key={item.target}>
        <span className="cg-grow">{label(byId.get(item.target))}</span>
        <button className="btn btn-xs" disabled={!published && !item.delivery} onClick={() => jumpTo(linked)}>
          {published ? (final ? "查看结论" : "查看答复") : statuses[item.state] || item.state} ↗
        </button>
      </div>
    );
  }
  return (
    <article className="cg-box cg-stack cg-round" id={"round-" + round.id}>
      <div className="cg-row">
        <b className="cg-grow">{phases[round.state]}</b><span className="cg-pill">已答复 {progress(round)}</span>
      </div>
      <small>{label(byId.get(round.author))} · 截止 {deadline}</small>
      <button className="cg-quote" onClick={() => jumpTo("message-" + round.message_id)}>{round.question}</button>
      <div>{round.responses.map(item => response(item))}</div>
      <div className="cg-summary">
        <strong>{summary ? "汇总结论" : "汇总成员"}</strong>
        {round.summary ? response(round.summary, true) : <small>{label(byId.get(round.synthesizer))}</small>}
        {summary && <div className="cg-text">{summary.text}</div>}
      </div>
      {controls ? <>
        <small className="cg-danger">{collecting
          ? "仅汇总已发布的答复。尚未发布的指派会作废，无法继续提交。"
          : "停止后无法恢复会审。已发布的消息会保留。"}</small>
        <div className="cg-row">
          <button className="btn btn-danger btn-sm" disabled={pending} onClick={async () => {
            if (await act("round_control", { round_id: round.id, action: confirm })) setConfirm("");
          }}>{collecting ? "确认提前汇总" : "确认停止会审"}</button>
          <button className="btn btn-sm" onClick={() => setConfirm("")}>取消</button>
        </div>
      </> : (canCollect || round.can_stop) && <div className="cg-row">
        {canCollect && <button className="btn btn-accent btn-sm" onClick={() => setConfirm("collect")}>提前汇总</button>}
        {round.can_stop && <button className="btn btn-sm" onClick={() => setConfirm("stop")}>停止会审</button>}
      </div>}
    </article>
  );
}

export function Rounds({ room, members, ...props }) {
  const messages = new Map(room.messages.map(m => [m.id, m]));
  const rounds = room.rounds || [];
  return (
    <div className="cg-stack">
      <NewRound {...props} frozen={room.frozen} agents={members.filter(m => m.kind === "agent")} />
      {!!rounds.length && <h2 className="cg-section" id="cg-round-history">会审记录 · {rounds.length}</h2>}
      {[...rounds].reverse().map(r =>
        <RoundCard {...props} key={r.id + ":" + room.freeze_revision} frozen={room.frozen} round={r} messages={messages} />)}
    </div>
  );
}
