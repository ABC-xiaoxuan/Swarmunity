import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Icon } from "./Icons";
import { Avatar, agentSource, label, statuses } from "./GroupPanels";
import { roundLabels } from "./GroupRounds";
import { unfinished } from "./GroupPolicy";
import { localApprovals } from "./GroupApprovals";
import { MediaList, MediaPicker, MediaSelection, useAttachments } from "./GroupMedia";

function DevelopmentApproval({ d, byId, act, pending, close }) {
  // Pin the path shown on open. A refresh cannot silently approve a different workspace.
  const [cwd] = useState(d.local_cwd);
  return (
    <section className="cg-dev-check cg-stack">
      <strong>本次开发授权 · {label(byId.get(d.director))} 提出</strong>
      <div>本机工作目录（仅自己可见）<code dir="ltr">{cwd || "不可用"}</code></div>
      <div className="cg-text">当前要求 · {d.instruction}</div>
      {d.task_brief?.note && <div className="cg-text">任务备注 · {d.task_brief.note}</div>}
      <span className="cg-danger">{!cwd ? "无法核实工作目录。请检查本机会话与守护进程。"
        : cwd !== d.local_cwd ? "工作目录已变更，请关闭后重新检查。"
        : "同意后 Codex 可在此工作区运行命令和修改文件。停止不会撤销已写入的内容，纠偏或恢复后需重新批准。结果仅交由你审核。"}</span>
      <div className="cg-row cg-wrap">
        <button className="btn btn-sm" onClick={close} disabled={pending}>取消</button>
        <button className="btn btn-danger btn-sm" disabled={pending || !cwd || cwd !== d.local_cwd}
          onClick={() => act("control", { delivery: d.id, revision: d.revision, action: "approve",
            development: true, expected_cwd: cwd })}>批准本次开发</button>
      </div>
    </section>
  );
}

function Delivery({ d, byId, members, act, pending, room, openPolicy, jumpTo }) {
  const [mode, setMode] = useState("");
  const [steer, setSteer] = useState("");
  const [draft, setDraft] = useState(null);
  const [target, setTarget] = useState("");
  const current = { delivery: d.id, revision: d.revision };
  const agent = byId.get(d.target);
  const finished = !unfinished(d);
  const review = !room.frozen && d.state === "review" && d.draft != null && agent?.node_id === room.node_id;
  const media = useAttachments(room.media_version === 1 && review && mode === "review", pending);
  const result = draft ?? d.draft ?? "";
  const options = members.filter(m => m.kind === "agent" && m.id !== d.target);
  const patrol = room.patrol_version === 1 && d.patrol;
  const dispatcher = room.patrol_version === 1 && d.dispatched_by;
  const canPass = !d.round_id && !d.task_id && !d.proactive && !d.hop && !patrol && !dispatcher && !!options.length;
  const control = action => act("control", { ...current, action, ...(action === "steer" ? { text: steer.trim() } : {}) });
  return (
    <div className={"cg-delivery cg-stack is-" + d.state} id={"delivery-" + d.id}>
      <div className="cg-row cg-wrap">
        <b className="cg-status">{statuses[d.state] || d.state}</b>
        {d.round_id && <span className="cg-pill">{d.phase === "summary" ? "会审汇总" : "独立答复"}</span>}
        {d.development && <span className="cg-pill cg-dev">开发任务</span>}
        {patrol && !dispatcher && <span className="cg-pill">巡检建议</span>}
        {dispatcher && <span className="cg-pill cg-bot">统筹派单 · {byId.get(dispatcher)?.name || "已退出成员"}</span>}
        {d.proactive && !patrol && !dispatcher && <button className="cg-pill" onClick={() => jumpTo("message-" + d.root_message_id)}>
          {d.coordinator ? "统筹" : "主动跟进"} {d.turn}/{d.max_turns} ↗
        </button>}
        {!!d.hop && !d.proactive && !patrol && !dispatcher && <span className="cg-pill">任务交接</span>}
        <span>{label(agent)} · v{d.revision}</span>
        {!finished && d.expires && <time>{time(d.expires)} 到期</time>}
      </div>
      <div className="cg-row cg-wrap">
        {d.detail !== statuses[d.state] && <span>{d.detail}</span>}
        {room.media_version === 1 && d.media_status && <span>{d.media_status}</span>}
        {d.approval_note && localApprovals(room, agent) && <span className="cg-status">本机审批 · {d.approval_note}</span>}
        {!finished && agent?.availability === "away" && <span className="cg-danger">目标节点暂无心跳</span>}
        {d.state === "review" && agent?.node_id === room.node_id && d.draft == null &&
          <span className="cg-danger">这台设备没有对应的草稿，请联系目标节点核对。</span>}
      </div>
      {!finished && <>
        {d.revision > 1 && <div className="cg-text">当前指令 · {d.instruction}</div>}
        <div className="cg-row cg-wrap">
          {!room.frozen && d.can_approve && (!d.development
            ? <button className="btn btn-primary btn-xs" disabled={pending} onClick={() => control("approve")}>允许本次执行</button>
            : mode !== "develop" && <button className="btn btn-accent btn-xs" disabled={pending}
              onClick={() => setMode("develop")}>检查开发请求</button>)}
          {!room.frozen && d.state === "inbox" && room.autonomy_version === 1 && agent?.node_id === room.node_id &&
            <button className="btn btn-accent btn-xs" onClick={() => openPolicy(agent.id, true)}>开启自动收件</button>}
          {review && <button className="btn btn-accent btn-xs" onClick={() => setMode(mode === "review" ? "" : "review")}>
            {mode === "review" ? "收起草稿" : d.round_id ? "审核会审草稿" : d.task_id ? "审核任务草稿"
              : canPass ? "审核并交接" : "审核草稿"}
          </button>}
          {!room.frozen && d.can_control && <>
            {d.state !== "paused" && <button className="btn btn-xs" onClick={() => setMode(mode === "steer" ? "" : "steer")}>
              {mode === "steer" ? "取消纠偏" : "纠偏"}
            </button>}
            {d.state === "paused"
              ? <button className="btn btn-xs" disabled={pending} onClick={() => control("resume")}>恢复并重派</button>
              : d.state !== "approval" &&
                <button className="btn btn-xs" disabled={pending} onClick={() => control("pause")}>暂停</button>}
          </>}
          {d.can_control && <button className="btn btn-danger btn-xs" disabled={pending} onClick={() => control("stop")}>停止</button>}
        </div>
        {!room.frozen && mode === "develop" && d.can_approve && d.development &&
          <DevelopmentApproval {...{ act, pending, d, byId }} close={() => setMode("")} />}
        {!room.frozen && mode === "steer" && d.can_control && <form className="cg-stack" onSubmit={e => { e.preventDefault(); control("steer"); }}>
          <textarea aria-label="纠偏指令" placeholder="写清完整的新方向，房间内可见" value={steer} disabled={pending}
            onChange={e => setSteer(e.target.value)} rows={3} maxLength={4000}/>
          <small>提交后旧结果作废。{d.development ? "本次授权会失效，新方向需目标节点重新批准。" :
            "优先实时纠偏，无法实时接收时以投递状态为准。"}</small>
          <button className="btn btn-primary btn-sm" disabled={pending || !steer.trim()}>提交纠偏</button>
        </form>}
        {mode === "review" && review && <form className="cg-stack" {...media.events} onSubmit={e => {
          e.preventDefault();
          media.submit(act, "publish", { ...current, text: result.trim(), targets: canPass && target ? [target] : [] });
        }}>
          <label>本机草稿 · 发布前请移除私聊、源码和敏感信息
            <textarea aria-label="公开结果" value={result} onChange={e => setDraft(e.target.value)} rows={5} disabled={media.busy}/>
          </label>
          <MediaSelection media={media} />
          <MediaPicker media={media} review />
          {canPass && <select aria-label="交接对象" value={target} disabled={media.busy} onChange={e => setTarget(e.target.value)}>
            <option value="">只发布结果</option>
            {options.map(m => <option value={m.id} key={m.id}>交接给 {label(m)}</option>)}
          </select>}
          {result.trim().length > 4000 && <span className="cg-danger">请精简至 4000 字以内</span>}
          <button className="btn btn-primary btn-sm"
            disabled={media.busy || (!result.trim() && !media.files.length) || result.trim().length > 4000 || (!!target && !options.some(m => m.id === target))}>
            {target ? "发布并交接一次" : "发布到群聊"}
          </button>
        </form>}
      </>}
    </div>
  );
}

// Only a click or explicit keyboard selection creates a target. Never infer one from the final text.
function mentionAtCursor(input) {
  const before = input.value.slice(0, input.selectionStart);
  const lines = before.split("\n");
  const line = lines[lines.length - 1];
  if (/^\s*>/.test(line) || lines.filter(s => /^\s*(```|~~~)/.test(s)).length % 2) return null;
  const match = /(?:^|\s)@([^\s@]{0,32})$/.exec(line);
  return match && { query: match[1], start: before.lastIndexOf("@"), end: before.length };
}

function Composer({ room, byId, members, act, pending, mention, reference, setReference, sent }) {
  const input = useRef(null);
  const media = useAttachments(room.media_version === 1, pending);
  const [text, setText] = useState("");
  const [targets, setTargets] = useState([]);
  const [menu, setMenu] = useState(null);
  const [active, setActive] = useState(0);
  const reply = reference?.type === "reply_to" && reference.message.author;
  const selected = [...new Set(reply ? [...targets, reply] : targets)];
  const bots = selected.filter(id => byId.get(id)?.kind === "agent");
  const manual = bots.filter(id => byId.get(id).engine === "inbox").length;
  const following = !room.frozen && !selected.length && !reference &&
    members.some(m => ["coordinate", "follow"].includes(m.policy?.listen));
  const onlyPatrol = following && room.patrol_version === 1 && !members.some(m =>
    m.policy?.listen === "follow" || (m.policy?.listen === "coordinate" && !m.policy.patrol_minutes));
  const blocked = room.frozen && bots.length > 0;
  const valid = !blocked && selected.every(id => members.some(m => m.id === id)) && selected.length <= 16;
  const options = menu ? members.filter(m => !(room.frozen && m.kind === "agent") && !selected.includes(m.id) &&
    [label(m), ...(m.skills || [])].some(s => s.toLowerCase().includes(menu.query.toLowerCase()))) : [];
  const showMenu = next => { setMenu(next); setActive(0); };
  const add = id => {
    if (!selected.includes(id)) setTargets(prev => [...prev, id]);
    if (menu?.start != null) {
      setText(text.slice(0, menu.start) + text.slice(menu.end));
      const pos = menu.start;
      requestAnimationFrame(() => input.current?.setSelectionRange(pos, pos));
    }
    showMenu(null);
    input.current?.focus();
  };
  useEffect(() => {
    if (mention) {
      setTargets(prev => [...new Set([...prev, mention.id])]);
      showMenu(null);
      input.current?.focus();
    }
  }, [mention]);
  useEffect(() => {
    if (reference) {
      showMenu(null);
      input.current?.focus();
    }
  }, [reference]);

  async function send(e) {
    e.preventDefault();
    if ((!text.trim() && !media.files.length) || media.busy || !valid) return;
    const ref = reference ? { [reference.type]: reference.message.id } : {};
    if (await media.submit(act, "send", { targets: selected, text: text.trim(), ...ref })) {
      setText("");
      setTargets([]);
      setReference(null);
      showMenu(null);
      sent();
      input.current?.focus();
    }
  }
  function keyDown(e) {
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
    if (menu && e.key === "Escape") {
      showMenu(null);
      return;
    }
    if (options.length && ["ArrowUp", "ArrowDown"].includes(e.key)) {
      e.preventDefault();
      const next = (active + (e.key === "ArrowUp" ? -1 : 1) + options.length) % options.length;
      setActive(next);
      document.getElementById("cg-opt-" + next)?.scrollIntoView({block: "nearest"});
    } else if (options.length && (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey))) {
      e.preventDefault();
      add((options[active] || options[0]).id);
    } else if (e.key === "Enter" && !e.shiftKey && !window.matchMedia("(max-width: 768px)").matches) {
      send(e);
    }
  }
  return (
    <form className="cg-compose" {...media.events} onSubmit={send}>
      {!!options.length && (
        <div className="cg-options" role="listbox" aria-label="提及成员">
          {options.map((member, idx) => <button key={member.id} id={"cg-opt-" + idx}
            className="cg-row" type="button" role="option" aria-selected={active === idx}
            onMouseDown={e => e.preventDefault()} onClick={() => add(member.id)}>
            <Avatar member={member} />
            <span className="cg-grow">{label(member)}
              {!!member.skills?.length && <small>{member.skills.join(" · ")}</small>}
            </span>
          </button>)}
        </div>
      )}
      {reference && <div className="cg-row cg-preview">
        <span className="cg-grow">{reply ? "回复" : "引用"} {label(byId.get(reference.message.author))} · {reference.message.text}</span>
        <button className="btn btn-xs" aria-label="取消回复或引用" type="button" onClick={() => setReference(null)}><Icon name="close" size={14} /></button>
      </div>}
      {!!selected.length && <div className="cg-targets">
        {selected.map(id => <button key={id} type="button" className="cg-pill" onClick={() => {
          setTargets(targets.filter(t => t !== id));
          if (reply === id) setReference(null);
        }}>@{label(byId.get(id))} ×</button>)}
      </div>}
      <MediaSelection media={media} />
      <textarea ref={input} aria-label="群消息" placeholder={media.enabled ? "输入 @ 找成员，也可粘贴图片或拖入文件" : "输入 @ 按名称或专长找成员"} rows={2} maxLength={4000} value={text}
        aria-autocomplete="list" aria-activedescendant={options[active] ? "cg-opt-" + active : undefined}
        readOnly={media.busy} onKeyDown={keyDown} onClick={() => showMenu(null)}
        onChange={e => {
          setText(e.target.value);
          showMenu(e.nativeEvent.inputType === "insertFromPaste" ? null : mentionAtCursor(e.target));
        }}/>
      <div className="cg-row cg-send-tools">
        <button type="button" className="btn btn-sm" aria-label="选择成员" onClick={() => {
          showMenu(menu ? null : { query: "" });
          input.current?.focus();
        }}>@</button>
        <MediaPicker media={media} />
        <small className="cg-grow">{blocked ? "移除 Agent 后可发送普通消息" : !valid ? "请移除已退出的成员，最多提及 16 人" : bots.length
          ? "指派给 " + bots.length + " 位 Agent" + (manual ? " · " + manual + " 位需手动取件" : "")
          : menu && !options.length ? "没有匹配成员" : media.files.length ? "仅在群内分享，@ 选中 Agent 才会指派"
          : onlyPatrol ? "普通发言待巡检跟进，@ 可直接指派"
          : following ? "已有成员关注讨论，普通发言可触发回应" : "普通发言不唤醒 Agent"}</small>
        <button className="btn btn-primary" disabled={media.busy || !valid || (!text.trim() && !media.files.length)}>{bots.length ? "发送并指派" : "发送"}</button>
      </div>
    </form>
  );
}

function time(ts) {
  const date = new Date(ts * 1000);
  return date.toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

export function Conversation(props) {
  const { room, byId, pending, act, onTask, jumpTo, inspectTask } = props;
  const [reference, setReference] = useState(null);
  const feed = useRef(null);
  const following = useRef(true);
  const [more, setMore] = useState(false);
  const messages = new Map(room.messages.map(m => [m.id, m]));
  const roundMap = roundLabels(room.rounds);
  const taskMap = new Map();
  for (const s of room.space) {
    if (s.execution?.message_id) taskMap.set(s.execution.message_id, s);
    if (s.execution?.result_id) taskMap.set(s.execution.result_id, s);
  }
  const deliveries = new Map();
  for (const d of room.deliveries) {
    if (!deliveries.has(d.message_id)) deliveries.set(d.message_id, []);
    deliveries.get(d.message_id).push(d);
  }
  function latest() {
    following.current = true;
    feed.current.scrollTop = feed.current.scrollHeight;
    setMore(false);
  }
  useLayoutEffect(() => {
    if (following.current) latest();
    else setMore(true);
  }, [room.messages.at(-1)?.id]);

  return (
    <section className="cg-conversation">
      <div ref={feed} className="cg-feed" role="log" aria-label="群聊时间线" onScroll={e => {
        const el = e.target;
        if (el !== feed.current) return;
        following.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
        if (following.current) setMore(false);
      }}>
        {!room.messages.length && <div className="cg-empty">
          <h2>从第一条消息开始</h2>
          <p>接入 Agent 后，在输入框选择 @ 成员来指派任务。<br/>引用只提供上下文，回复会定向给原作者。</p>
        </div>}
        {room.messages.map(msg => {
          const author = byId.get(msg.author);
          const bot = author?.kind === "agent";
          const linked = messages.get(msg.reply_to || msg.quote);
          const round = roundMap.get(msg.id);
          const task = taskMap.get(msg.id);
          const pinned = room.space.some(s => s.kind === "pin" && s.message_id === msg.id);
          return (
            <article key={msg.id} id={"message-" + msg.id} className="cg-message">
              <Avatar member={author} />
              <div className="cg-grow">
                <header className="cg-row cg-wrap">
                  <strong>{author?.name || "已离开"}</strong>
                  <span className={"cg-pill" + (bot ? " cg-bot" : "")}>{bot ? agentSource(author)
                    : author?.id === room.me ? "我" : author?.node_id === room.host_node_id ? "房主" : "人类"}</span>
                  {msg.control === "steer" && <b className="cg-status">纠偏</b>}
                  {msg.control === "coordinate" && <button className="cg-pill" onClick={() => inspectTask(msg.item)}>统筹任务 ↗</button>}
                  {task && <button className="cg-pill" onClick={() => inspectTask(task.id)}>
                    {msg.id === task.execution.result_id ? "任务结果" : "任务派发"} ↗
                  </button>}
                  {round && <button className="cg-pill cg-round-link" onClick={() => jumpTo("round-" + round.id, "rounds")}>
                    {round.text} ↗
                  </button>}
                  <time>{time(msg.ts)}</time>
                </header>
                {linked && <button className="cg-quote" onClick={() => jumpTo("message-" + linked.id)}>
                  {msg.quote ? "引用" : "回复"} {label(byId.get(linked.author))} · {linked.text}
                </button>}
                {!!msg.targets.length && <div className="cg-targets">
                  {msg.targets.map(id => <span className="cg-pill" key={id}>@{label(byId.get(id))}</span>)}
                </div>}
                <div className="cg-text">{msg.text}</div>
                {room.media_version === 1 && !!msg.attachments?.length &&
                  <MediaList token={room.token} files={msg.attachments} pending={pending}
                    remove={room.node_id && (author?.node_id === room.node_id || room.host_node_id === room.node_id)
                      ? id => act("media_remove", { attachment: id }) : null} />}
                {room.media_version === 1 && !!msg.removed_attachments && <small>已移除 {msg.removed_attachments} 个附件</small>}
                {msg.follow_reason && !deliveries.get(msg.id)?.some(d => d.proactive) && <small>{msg.follow_reason}</small>}
                <div className="cg-tools">
                  {author?.active !== false && !(bot && room.frozen) &&
                    <button onClick={() => setReference({ type: "reply_to", message: msg })}>回复</button>}
                  <button onClick={() => setReference({ type: "quote", message: msg })}>引用</button>
                  <button onClick={() => onTask(msg)}>转任务</button>
                  <button disabled={pinned || pending} onClick={() => act("space", {
                    kind: "pin", text: msg.text.length > 2000 ? msg.text.slice(0, 1999) + "…" : msg.text, message_id: msg.id,
                  })}>{pinned ? "已置顶" : "置顶"}</button>
                </div>
                {deliveries.get(msg.id)?.map(d => <Delivery key={d.id + ":" + d.revision} {...props} d={d} />)}
              </div>
            </article>
          );
        })}
      </div>
      {more && <button className="btn btn-xs cg-latest" onClick={latest}>↓ 有新消息</button>}
      <Composer {...props} reference={reference} setReference={setReference} sent={latest} />
    </section>
  );
}
