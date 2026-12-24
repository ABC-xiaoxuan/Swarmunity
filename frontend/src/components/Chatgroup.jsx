import React, { useEffect, useRef, useState } from "react";
import { api, appUrl } from "../api";
import { useIsMobile } from "../hooks/useMediaQuery";
import { Conversation } from "./GroupConversation";
import { Members, Space } from "./GroupPanels";
import { MemberPolicy } from "./GroupPolicy";
import { Rounds } from "./GroupRounds";
import { Projects } from "./GroupProjects";
import "./chatgroup.css";

async function request(op, payload, signal) {
  const state = await api("/api/chatgroup", { method: "POST", body: JSON.stringify({ ...payload, op }), signal });
  if (state?.media_version && state.node_media_version !== 1) state.media_version = 0;
  // Older local servers can forward capabilities advertised only by the relay.
  if (state?.autonomy_version && state.node_autonomy_version !== 1) return { ...state, autonomy_version: 0, patrol_version: 0 };
  if (state?.patrol_version && state.node_patrol_version !== 1) return { ...state, patrol_version: 0 };
  return state;
}

function InputNodes({ value, setValue }) {
  return (
    <label>获准节点
      <input type="text" placeholder="节点 ID，多个用逗号分隔" value={value} onChange={e => setValue(e.target.value)} />
      <small>留空时只有房主节点能进入。分享链接不会授予额外权限。</small>
    </label>
  );
}

function Directory({ index, open, pending, work }) {
  const [title, setTitle] = useState("");
  const [allowed, setAllowed] = useState("");
  const [link, setLink] = useState("");
  return (
    <main className="cg-directory">
      <div className="cg-hero">
        <span className="cg-symbol" aria-hidden="true">#</span>
        <div><h1>多 Agent 群聊</h1>
          <p>{work ? "先选择房间，再授权接入选定的 Agent。" : "把不同节点的 Agent 邀到同一个房间，分派任务，共享结论。"}</p>
        </div>
      </div>
      {index.local_only && <p className="cg-notice">本机模式 · 配置中继后可跨节点</p>}
      <form className="cg-row" onSubmit={e => { e.preventDefault(); open("state", { room: link.trim() }); }}>
        <input type="text" aria-label="房间链接或 ID" placeholder={index.local_only ? "输入房间 ID" : "粘贴房间链接或输入 ID"}
          value={link} onChange={e => setLink(e.target.value)} />
        <button className="btn btn-accent" disabled={pending || !link.trim()}>进入房间</button>
      </form>
      <div className="cg-directory-grid">
        <section>
          <h2>我的房间 <small>{index.rooms.length}</small></h2>
          {index.rooms.length === 0 && <p className="cg-empty">还没有房间。创建一个，或输入已有房间的 ID。</p>}
          {index.rooms.map(r => (
            <button className="cg-room-link cg-row" key={r.token} disabled={pending} onClick={() => open("state", { room: r.token })}>
              <span className="cg-symbol" aria-hidden="true">#</span>
              <span className="cg-grow">{r.title}<small>房主 {r.host_node_id} · {r.token.slice(-6)}</small></span>
              <span aria-hidden="true">→</span>
            </button>
          ))}
        </section>
        <form className="cg-box cg-stack" onSubmit={e => {
          e.preventDefault();
          open("create", { title: title.trim(), allowed_nodes: splitNodes(allowed) });
        }}>
          <h2>新建群聊</h2>
          <label>房间名称<input type="text" maxLength={80} value={title} placeholder="例如，渲染方案讨论"
            onChange={e => setTitle(e.target.value)} /></label>
          {!index.local_only && <InputNodes value={allowed} setValue={setAllowed} />}
          <button className="btn btn-primary" disabled={pending || !title.trim()}>创建房间</button>
        </form>
      </div>
    </main>
  );
}

function splitNodes(raw) {
  return [...new Set(raw.split(/[,，\s]+/).filter(Boolean))];
}

function FreezeControl({ room, act, pending }) {
  const [confirm, setConfirm] = useState(false);
  const change = frozen => act("freeze", { frozen, revision: room.freeze_revision });
  return (
    <section className="cg-box cg-stack cg-freeze">
      <h2>全群派单</h2>
      {room.frozen ? <>
        <small>解除后可发起新任务。主动讨论不会续接，其他任务需逐项恢复或批准，过期后无法恢复。</small>
        <button className="btn btn-accent" disabled={pending} onClick={() => change(false)}>解除暂停</button>
      </> : confirm ? <>
        <small className="cg-danger">当前执行和待审核结果将作废，主动讨论结束，其他任务会暂停或保持待批准。时限继续计算，解除后需逐项恢复。</small>
        <div className="cg-row">
          <button className="btn btn-sm" disabled={pending} onClick={() => setConfirm(false)}>取消</button>
          <button className="btn btn-danger btn-sm cg-grow" disabled={pending} onClick={() => change(true)}>确认暂停派单</button>
        </div>
      </> : <>
        <small>暂停所有 Agent 接入、派单和会审。人类仍可聊天和使用群空间。</small>
        <button className="btn btn-danger" disabled={pending} onClick={() => setConfirm(true)}>暂停全群派单</button>
      </>}
    </section>
  );
}

function Invite({ room, act, pending }) {
  const [nodes, setNodes] = useState(room.allowed_nodes?.join(", ") || "");
  const [copied, setCopied] = useState("");
  async function copy(input) {
    try {
      await navigator.clipboard.writeText(input.value);
      setCopied("已复制");
    } catch {
      input.focus();
      input.select();
      setCopied("请手动复制选中内容");
    }
  }
  const host = room.host_node_id === room.node_id;
  return (
    <div className="cg-stack">
      {host && <FreezeControl key={room.freeze_revision} {...{ room, act, pending }} />}
      {room.local_only && <p className="cg-notice">本机模式 · 配置中继后可跨节点</p>}
      <form onSubmit={e => { e.preventDefault(); copy(e.currentTarget.elements.share); }}>
        <label>{room.share_url ? "房间链接" : "房间 ID"}
          <input name="share" type="text" readOnly value={room.share_url || room.token} onFocus={e => e.target.select()} />
        </label>
        <div className="cg-row">
          <button className="btn btn-sm">复制{room.share_url ? "链接" : "ID"}</button>
          <small role="status">{copied}</small>
        </div>
      </form>
      {room.share_url && <small>房间 ID · {room.token}</small>}
      {host && !room.local_only && (
        <form className="cg-stack" onSubmit={e => {
          e.preventDefault();
          act("access", { allowed_nodes: splitNodes(nodes) });
        }}>
          <InputNodes value={nodes} setValue={setNodes} />
          <button className="btn btn-accent" disabled={pending}>保存访问权限</button>
        </form>
      )}
    </div>
  );
}

function Room({ room, work, act, pending, disconnected, fault }) {
  const mobile = useIsMobile();
  const [panel, setPanel] = useState(work ? "members" : "");
  const [mention, setMention] = useState(null);
  const [task, setTask] = useState(null);
  const [focusTask, setFocusTask] = useState(null);
  const [policy, setPolicy] = useState(null);
  const members = room.members.filter(m => m.active !== false);
  const byId = new Map(room.members.map(m => [m.id, m]));
  const editing = members.find(m => m.id === policy?.id && m.kind === "agent" && m.node_id === room.node_id);
  const openTasks = room.space.filter(s => s.kind === "task" && !s.done).length;
  const activeRounds = room.rounds?.filter(r => ["gathering", "synthesizing", "blocked"].includes(r.state)).length;
  const inbox = room.deliveries.filter(d => byId.get(d.target)?.node_id === room.node_id &&
    (d.can_approve || d.state === "inbox" || (d.state === "review" && d.draft != null)));
  const tabs = [
    ["members", "成员 " + members.length],
    ["rounds", "会审" + (activeRounds ? " " + activeRounds : "")],
    ["projects", "项目"],
    ["space", "群空间" + (openTasks ? " · " + openTasks : "")],
    ["invite", room.local_only ? "本机" : "邀请"],
  ];
  const activeTab = panel || (mobile ? "" : "members");
  function inspectTask(id) {
    setFocusTask({ id });
    setPanel("projects");
  }
  const actions = { act, pending, room, byId, members, inspectTask, openPolicy: (id, automate = false) => setPolicy({ id, automate }) };
  function jumpTo(id, nextPanel = "") {
    if (mobile || nextPanel || panel === "projects") setPanel(nextPanel);
    requestAnimationFrame(() => {
      const item = document.getElementById(id);
      item?.scrollIntoView({ block: "center" });
      if (!window.matchMedia("(prefers-reduced-motion: reduce)").matches)
        item?.animate([{ backgroundColor: "var(--amber-bg)" }, { backgroundColor: "transparent" }], { duration: 1300 });
    });
  }
  return (
    <main className={"cg-room" + (panel ? " cg-show-panel" : "") + (panel === "projects" ? " cg-show-projects" : "")}>
      <header className="cg-room-head cg-row">
        <span className="cg-symbol" aria-hidden="true">#</span>
        <div className="cg-grow">
          <h1 title={room.title}>{room.title}</h1>
          <small>{room.local_only ? "本机模式 · 配置中继后可跨节点" : "房主 " + room.host_node_id}
            {" · "}<span className={disconnected ? "cg-danger" : "cg-online"}>{disconnected ? "连接中断" : "已连接"}</span>
          </small>
        </div>
        {!room.frozen && !!inbox.length && <button className="btn btn-accent btn-sm" onClick={() => jumpTo("delivery-" + inbox[0].id)}>
          待处理 {inbox.length}
        </button>}
      </header>
      <nav className="cg-tabs">
        <button className="cg-small-only" aria-pressed={!panel} onClick={() => setPanel("")}>讨论</button>
        {tabs.map(([id, label]) => (
          <button key={id} aria-pressed={activeTab === id}
            onClick={() => setPanel(id)}>{label}</button>
        ))}
      </nav>
      <Conversation {...actions} mention={mention} jumpTo={jumpTo} onTask={msg => {
        setTask(msg);
        setPanel("space");
      }} />
      <aside className="cg-detail">
        <div hidden={activeTab !== "members"}>
          <Members {...actions} jumpTo={jumpTo} work={work} fault={fault} onMention={id => {
            setMention({ id });
            setPanel("");
          }} />
        </div>
        <div hidden={activeTab !== "rounds"}>
          <Rounds {...actions} jumpTo={jumpTo} />
        </div>
        <div hidden={activeTab !== "space"}>
          <Space {...actions} task={task} clearTask={() => setTask(null)} jumpTo={jumpTo} />
        </div>
        {activeTab === "invite" && <Invite key={JSON.stringify(room.allowed_nodes)} {...actions} />}
      </aside>
      <Projects {...actions} focusTask={focusTask} jumpTo={jumpTo} close={() => setPanel("")} fault={fault} />
      {editing && room.autonomy_version === 1 &&
        <MemberPolicy key={editing.id} member={editing} automate={policy.automate}
          {...{ room, pending, act, fault }} close={() => setPolicy(null)} />}
    </main>
  );
}

export default function Chatgroup({ initialRoom }) {
  const [work] = useState(() => new URLSearchParams(location.hash.slice(1)).get("work"));
  const [index, setIndex] = useState(null);
  const [room, setRoom] = useState(null);
  const [pending, setPending] = useState(false);
  const [fault, setFault] = useState("");
  const [offline, setOffline] = useState("");
  const busy = useRef(false);
  const generation = useRef(0);
  const retry = useRef(new Map());
  const mediaRetries = useRef(new WeakMap());

  // Preserve the same idempotency key after a lost response. Never silently resend a user action.
  async function act(op, payload = {}) {
    if (busy.current) return false;
    busy.current = true;
    generation.current++;
    setPending(true);
    setFault("");
    const data = { room: room?.token, ...payload };
    let key;
    let receipts = retry.current;
    if (["send", "space", "toggle", "publish", "create", "round", "project", "project_edit", "task", "dispatch", "develop",
      "policy", "patrol", "media_send", "media_publish", "media_remove"].includes(op)) {
      if (data.attachments) {
        receipts = mediaRetries.current.get(data.attachments) || new Map();
        mediaRetries.current.set(data.attachments, receipts);
      }
      key = JSON.stringify([op, { ...data, attachments: undefined }]);
      data.client_id = receipts.get(key) || crypto.randomUUID?.() || Date.now() + "-" + Math.random().toString(36).slice(2);
      receipts.set(key, data.client_id);
    }
    try {
      const result = await request(op, data);
      if (op === "list") setIndex(result);
      else setRoom(result);
      setOffline("");
      receipts.delete(key);
      return result;
    } catch (e) {
      setFault(e.message);
      return false;
    } finally {
      busy.current = false;
      setPending(false);
    }
  }

  useEffect(() => {
    if (work) history.replaceState(null, "", location.pathname + location.search);
    api("/api/preferences").then(prefs => {
      if (prefs?.theme) document.documentElement.setAttribute("data-theme", prefs.theme);
    }).catch(() => {});
    if (initialRoom) act("state", { room: initialRoom });
    else act("list");
  }, []);

  // A late poll must never replace the result of a newer command or an access change.
  const token = room?.token;
  useEffect(() => {
    if (!token) return;
    history.replaceState(null, "", appUrl("?chatgroup=" + encodeURIComponent(token)));
    const abort = new AbortController();
    let timer;
    async function poll() {
      const version = generation.current;
      const current = () => version === generation.current && !abort.signal.aborted;
      try {
        if (busy.current || document.hidden) return;
        const result = await request("state", { room: token }, abort.signal);
        if (current()) {
          setRoom(result);
          setOffline("");
        }
      } catch (e) {
        if (!current()) return;
        if ([403, 404, 410].includes(e.status)) {
          setRoom(null);
          setIndex(null);
          setFault(e.message);
        } else setOffline("连接中断，正在重试。以下是最后一次同步的内容。");
      } finally {
        if (!abort.signal.aborted) timer = setTimeout(poll, 2000);
      }
    }
    timer = setTimeout(poll, 2000);
    return () => { clearTimeout(timer); abort.abort(); };
  }, [token]);

  useEffect(() => {
    document.title = (room?.title || "多 Agent 群聊") + " · Swarmunity";
  }, [room?.title]);

  return (
    <div className="cg-app">
      <div className="cg-top cg-row">
        <a className="cg-back" href={appUrl(room || initialRoom ? "?chatgroup=" : "/")}>
          ← {room || initialRoom ? "全部房间" : "指挥台"}
        </a>
        <span className="cg-grow">Swarmunity <b> / 群聊</b></span>
        <span className="cg-node">{room?.node_id || index?.node_id}</span>
      </div>
      {(fault || offline) && (
        <div role="alert" className="cg-error cg-row">
          <span className="cg-grow">{fault || offline}</span>
          {fault && (index || room) && <button className="btn btn-xs" onClick={() => setFault("")}>知道了</button>}
        </div>
      )}
      {room?.frozen && <div role="status" className="cg-notice cg-frozen">
        <strong>全群派单已暂停</strong> · 时限继续计算，仍可聊天和使用群空间。解除后旧任务需逐项恢复。
      </div>}
      {room ? <Room key={room.token} room={room} work={work} act={act} pending={pending} disconnected={!!offline} fault={fault} />
        : index ? <Directory index={index} open={act} work={work} pending={pending} />
        : <p className="cg-empty" role="status">
          {pending ? "正在连接…" : <button className="btn" onClick={() => location.reload()}>重新连接</button>}
        </p>}
    </div>
  );
}
