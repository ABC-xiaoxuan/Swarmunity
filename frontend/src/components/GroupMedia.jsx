import React, { useEffect, useRef, useState } from "react";
import { Icon } from "./Icons";
import { api } from "../api";
import "./group-media.css";

const types = {
  png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", webp: "image/webp",
  pdf: "application/pdf", txt: "text/plain", md: "text/markdown", csv: "text/csv",
  wav: "audio/wav", mp3: "audio/mpeg", m4a: "audio/mp4", ogg: "audio/ogg",
  mp4: "video/mp4", mov: "video/quicktime", webm: "video/webm",
};
const accept = Object.keys(types).map(ext => "." + ext).join(",");
const maxBytes = 8 * 1024 * 1024;
const limits = "最多 4 个附件，合计不超过 8 MiB";
function mime(name) {
  const ext = /\.([a-z0-9]+)$/i.exec(name)?.[1].toLowerCase();
  return Object.hasOwn(types, ext) ? types[ext] : "";
}
function bytes(n) {
  if (n >= 1024 * 1024) return (n / (1024 * 1024)).toFixed(2) + " MiB";
  return n >= 1024 ? Math.ceil(n / 1024) + " KiB" : n + " B";
}

function encode(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = reader.onabort = reject;
    reader.onload = () => resolve({
      name: file.name, mime_type: mime(file.name), data: reader.result.split(",")[1],
    });
    reader.readAsDataURL(file);
  });
}

export function useAttachments(enabled, pending) {
  const [files, setFiles] = useState([]);
  const [error, setError] = useState("");
  const [working, setWorking] = useState(false);
  const encoded = useRef(null);
  const busy = pending || working;
  function replace(next) {
    setFiles(next);
    encoded.current = null;
    setError("");
  }
  useEffect(() => {
    if (!enabled && (files.length || error)) replace([]);
    return () => { encoded.current = null; };
  }, [enabled]);
  function add(items) {
    if (!enabled || busy || !items.length) return;
    const next = [...files, ...items];
    if (next.length > 4 || next.reduce((sum, f) => sum + f.size, 0) > maxBytes) return setError(limits);
    if (next.some(f => !f.size)) return setError("无法添加空文件或文件夹");
    if (next.some(f => !mime(f.name))) return setError("仅支持 PNG、JPG、WebP、PDF、TXT、MD、CSV、WAV、MP3、M4A、OGG、MP4、MOV、WebM");
    replace(next);
  }
  async function submit(act, op, fields) {
    if (busy) return false;
    if (!files.length) return act(op, fields);
    if (!enabled) return false;
    setWorking(true);
    try {
      // Retain the selected array identity for retries. A closed review cancels any pending read.
      const read = encoded.current ??= Promise.all(files.map(encode));
      let attachments;
      try {
        attachments = await read;
      } catch {
        if (encoded.current !== read) return false;
        encoded.current = null;
        setError("读取附件失败，请重新选择");
        return false;
      }
      if (encoded.current !== read) return false;
      const done = await act("media_" + op, { ...fields, attachments });
      if (done) replace([]);
      return done;
    } finally {
      setWorking(false);
    }
  }
  const events = enabled ? {
    onPaste(e) {
      if (!e.clipboardData.files.length) return;
      e.preventDefault();
      add(e.clipboardData.files);
    },
    onDragOver(e) {
      if (e.dataTransfer.types.includes("Files")) e.preventDefault();
    },
    onDrop(e) {
      if (!e.dataTransfer.files.length) return;
      e.preventDefault();
      add(e.dataTransfer.files);
    },
  } : {};
  return { enabled, error, files, events, busy, add, submit, remove: i => replace(files.filter((_, j) => i !== j)) };
}

export function MediaPicker({ media, review = false }) {
  const input = useRef(null);
  if (!media.enabled) return null;
  return <>
    <input hidden multiple type="file" accept={accept} ref={input} disabled={media.busy}
      aria-label={review ? "选择发布附件" : "选择群聊附件"}
      onChange={e => { media.add(e.target.files); e.target.value = ""; }} />
    <button type="button" className="btn btn-sm cg-media-picker" title={"可粘贴图片或拖入文件 · " + limits}
      disabled={media.busy || media.files.length >= 4} onClick={() => input.current.click()}>
      {review ? "添加发布附件" : "添加附件"}
    </button>
  </>;
}

function LocalImage({ file }) {
  const [src, setSrc] = useState("");
  useEffect(() => {
    const url = URL.createObjectURL(file.slice(0, file.size, mime(file.name)));
    setSrc(url);
    return () => URL.revokeObjectURL(url);
  }, [file]);
  return src && <img alt="" src={src} />;
}

export function MediaSelection({ media }) {
  if (!media.enabled) return null;
  return <>
    {media.error && <small role="alert" className="cg-danger">{media.error}</small>}
    {!!media.files.length && <div className="cg-selection">
      <div className="cg-row">
        {media.files.map((file, index) => <div className="cg-row" key={index}>
          {mime(file.name).startsWith("image/") && <LocalImage file={file} />}
          <span className="cg-grow"><bdi title={file.name}>{file.name}</bdi><small>{bytes(file.size)}</small></span>
          <button type="button" className="btn btn-xs" disabled={media.busy}
            aria-label={"移除 " + file.name} onClick={() => media.remove(index)}><Icon name="close" size={14} /></button>
        </div>)}
      </div>
      <small>群成员可下载原件，可能含定位等元数据。仅本条定向发送的图片供 Codex 和 agy 识别。附件不作指令。</small>
    </div>}
  </>;
}

async function fetchMedia(room, attachment, thumbnail, signal) {
  const result = await api("/api/chatgroup", {
    method: "POST", signal,
    body: JSON.stringify({ op: "media_get", room, attachment, ...(thumbnail ? { thumbnail: true } : {}) }),
  });
  if (!result.data || result.data.length > 4 * Math.ceil(maxBytes / 3)) throw new Error();
  const raw = atob(result.data);
  const data = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) data[i] = raw.charCodeAt(i);
  return { data, type: result.mime_type };
}

function Thumbnail({ token, id }) {
  const host = useRef(null);
  const [src, setSrc] = useState("");
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let url;
    const controller = new AbortController();
    async function load() {
      try {
        const { data, type } = await fetchMedia(token, id, true, controller.signal);
        if (controller.signal.aborted) return;
        if (![types.png, types.jpg, types.webp].includes(type)) throw new Error();
        url = URL.createObjectURL(new Blob([data], { type }));
        setSrc(url);
      } catch {
        if (!controller.signal.aborted) setFailed(true);
      }
    }
    let observer;
    if (window.IntersectionObserver) {
      observer = new IntersectionObserver(entries => {
        if (entries.some(e => e.isIntersecting)) { observer.disconnect(); load(); }
      }, { rootMargin: "150px" });
      observer.observe(host.current);
    } else load();
    return () => {
      observer?.disconnect();
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [token, id]);
  return <span className="cg-media-thumbnail" ref={host}>
    {failed ? "缩略图不可用" : src ? <img alt="" src={src} onError={() => setFailed(true)} /> : "图片"}
  </span>;
}

function Preview({ file, value, close }) {
  const dialog = useRef(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const el = dialog.current;
    el.showModal();
    return () => el.close();
  }, []);
  const props = { src: value.url, onError: () => setFailed(true) };
  return <dialog className="cg-media-preview" ref={dialog} aria-label="附件预览"
    onCancel={e => { e.preventDefault(); close(); }}>
    <div className="cg-row">
      <bdi className="cg-grow">{file.name}</bdi>
      <button className="btn btn-sm" onClick={close}>关闭预览</button>
    </div>
    {failed ? <p>浏览器无法预览，请下载后查看。</p>
      : file.kind === "image" ? <img {...props} alt={file.name} />
      : file.kind === "audio" ? <audio {...props} controls />
      : file.kind === "video" ? <video {...props} controls playsInline />
      : <pre>{value.text}</pre>}
  </dialog>;
}

const actions = { image: "查看原图", audio: "播放", video: "播放", text: "预览" };

function MediaItem({ file, token, pending, remove }) {
  const [preview, setPreview] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const request = useRef(null);
  const action = Object.hasOwn(actions, file.kind) && actions[file.kind];
  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => () => { if (preview?.url) URL.revokeObjectURL(preview.url); }, [preview]);
  async function open(download) {
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setError(false);
    try {
      const { data, type } = await fetchMedia(token, file.id, false, controller.signal);
      if (controller.signal.aborted) return;
      if (download) {
        const a = document.createElement("a");
        a.href = URL.createObjectURL(new Blob([data], { type: "application/octet-stream" }));
        a.download = file.name;
        a.click();
        window.setTimeout(() => URL.revokeObjectURL(a.href), 30000);
      } else if (file.kind === "text") {
        const limit = 65536;
        setPreview({ text: new TextDecoder().decode(data.subarray(0, limit)) +
          (data.length > limit ? "\n… 仅预览前 64 KiB" : "") });
      } else {
        if (!mime(file.name) || type !== mime(file.name) || !type.startsWith(file.kind + "/")) throw new Error();
        setPreview({ url: URL.createObjectURL(new Blob([data], { type })) });
      }
    } catch {
      if (!controller.signal.aborted) setError(true);
    } finally {
      setBusy(false);
    }
  }
  return <div className="cg-media-item">
    {file.kind === "image" && <button className="cg-media-open" disabled={busy}
      aria-label={action + " " + file.name} onClick={() => open(false)}>
      <Thumbnail token={token} id={file.id} />
    </button>}
    <div className="cg-row">
      <div className="cg-grow"><bdi>{file.name}</bdi>
        <small>{busy ? "读取中…" : bytes(file.size)}{file.width && file.height ? " · " + file.width + "×" + file.height : ""}</small>
      </div>
      {action && file.kind !== "image" && <button className="btn btn-xs" disabled={busy}
        aria-label={action + " " + file.name} onClick={() => open(false)}>{action}</button>}
      <button className="btn btn-xs" disabled={busy} aria-label={"下载 " + file.name} onClick={() => open(true)}>下载</button>
      {remove && <button className="btn btn-xs" disabled={busy || pending} aria-label={"移除附件 " + file.name}
        onClick={() => {
          if (window.confirm("确认移除「" + file.name + "」？\n仅移除群内原件，无法撤回已下载的副本。")) remove(file.id);
        }}>移除</button>}
    </div>
    {error && <small role="alert" className="cg-danger">附件读取失败，请重试</small>}
    {preview && <Preview file={file} value={preview} close={() => setPreview(null)} />}
  </div>;
}

export function MediaList({ token, files, pending, remove }) {
  return <div className="cg-media">
    {files.map(file => <MediaItem key={file.id} file={file} token={token} pending={pending} remove={remove} />)}
  </div>;
}
