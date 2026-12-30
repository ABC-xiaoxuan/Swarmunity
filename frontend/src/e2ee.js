/* Browser-side End-to-End Encryption (E2EE) transport for Swarmunity Trusted Frontend.
 *
 * Wire-compatible with `zhongling/e2ee.py` (PBKDF2-SHA256 + HKDF-SHA256 + AES-256-GCM).
 * In Trusted E2EE Shell mode (GitHub Pages or ?e2ee=1), all `/api/*` HTTP traffic and
 * `/api/events` SSE streams are encrypted end-to-end between the browser and the local PC.
 */

import { BASE_PATH, appUrl } from "./api";

export const E2EE_VERSION = 1;
export const E2EE_GITHUB_PAGES_URL = "https://swfly.github.io/Swarmunity/";
export const E2EE_REPO_URL = "https://github.com/swfly/Swarmunity";
export const E2EE_COMMIT_SHA = String(import.meta.env.VITE_COMMIT_SHA || "").trim();

const STORAGE_KEY_PERSIST = "smu_e2ee_session_v1";
const STORAGE_KEY_SESSION = "smu_e2ee_session_tmp_v1";

const te = new TextEncoder();
const td = new TextDecoder();

export function isTrustedE2eeShell() {
  if (import.meta.env.VITE_TRUSTED_E2EE_SHELL === "1") return true;
  try {
    if (window.location.hostname.endsWith(".github.io")) return true;
    if (new URLSearchParams(window.location.search).get("e2ee") === "1") return true;
  } catch (_) {}
  return false;
}

function bytesToB64(bytes) {
  const arr = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  let bin = "";
  const chunk = 0x8000;
  for (let i = 0; i < arr.length; i += chunk) {
    bin += String.fromCharCode(...arr.subarray(i, i + chunk));
  }
  return btoa(bin);
}

function b64ToBytes(b64) {
  const bin = atob(String(b64 || ""));
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

function bytesToHex(bytes) {
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

function randomId(bytesLen = 12) {
  const b = new Uint8Array(bytesLen);
  crypto.getRandomValues(b);
  return bytesToHex(b);
}

async function hkdfExpand(masterKeyRaw, infoStr, lengthBytes) {
  const baseKey = await crypto.subtle.importKey("raw", masterKeyRaw, "HKDF", false, ["deriveBits"]);
  const bits = await crypto.subtle.deriveBits(
    { name: "HKDF", hash: "SHA-256", salt: new Uint8Array(0), info: te.encode(infoStr) },
    baseKey,
    lengthBytes * 8
  );
  return new Uint8Array(bits);
}

export async function deriveMasterKeyFromPassphrase(passphrase, saltB64, iterations = 310000) {
  const pwKey = await crypto.subtle.importKey("raw", te.encode(String(passphrase || "")), "PBKDF2", false, [
    "deriveBits",
  ]);
  const salt = b64ToBytes(saltB64);
  const bits = await crypto.subtle.deriveBits(
    { name: "PBKDF2", hash: "SHA-256", salt, iterations: Number(iterations || 310000) },
    pwKey,
    256
  );
  return new Uint8Array(bits);
}

export async function deriveSubkeysFromMaster(masterKeyRaw) {
  const mk = masterKeyRaw instanceof Uint8Array ? masterKeyRaw : new Uint8Array(masterKeyRaw);
  const keyIdBytes = await hkdfExpand(mk, "swarmunity-e2ee-v1-key-id", 16);
  const c2sRaw = await hkdfExpand(mk, "swarmunity-e2ee-v1-c2s", 32);
  const s2cRaw = await hkdfExpand(mk, "swarmunity-e2ee-v1-s2c", 32);
  const sseRaw = await hkdfExpand(mk, "swarmunity-e2ee-v1-sse", 32);

  const [c2sKey, s2cKey, sseKey] = await Promise.all([
    crypto.subtle.importKey("raw", c2sRaw, { name: "AES-GCM" }, false, ["encrypt"]),
    crypto.subtle.importKey("raw", s2cRaw, { name: "AES-GCM" }, false, ["decrypt"]),
    crypto.subtle.importKey("raw", sseRaw, { name: "AES-GCM" }, false, ["decrypt"]),
  ]);

  return {
    masterKeyB64: bytesToB64(mk),
    keyId: bytesToHex(keyIdBytes).slice(0, 16),
    c2sRaw,
    s2cRaw,
    c2sKey,
    s2cKey,
    sseKey,
  };
}

function packInnerFrame(headerObj, bodyBytes) {
  const hdrBytes = te.encode(JSON.stringify(headerObj));
  const body = bodyBytes instanceof Uint8Array ? bodyBytes : new Uint8Array(0);
  const out = new Uint8Array(4 + hdrBytes.length + body.length);
  const view = new DataView(out.buffer);
  view.setUint32(0, hdrBytes.length, false);
  out.set(hdrBytes, 4);
  if (body.length) out.set(body, 4 + hdrBytes.length);
  return out;
}

function unpackInnerFrame(raw) {
  const buf = raw instanceof Uint8Array ? raw : new Uint8Array(raw);
  if (buf.length < 4) throw new Error("Invalid E2EE inner frame");
  const view = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
  const hdrLen = view.getUint32(0, false);
  if (hdrLen <= 0 || 4 + hdrLen > buf.length) throw new Error("Invalid E2EE inner header length");
  const hdr = JSON.parse(td.decode(buf.subarray(4, 4 + hdrLen)));
  const body = buf.subarray(4 + hdrLen);
  return { hdr, body };
}

export async function encryptRpcRequest(c2sKey, hdrObj, bodyBytes) {
  const plain = packInnerFrame(hdrObj, bodyBytes);
  const iv = new Uint8Array(12);
  crypto.getRandomValues(iv);
  const ctBuf = await crypto.subtle.encrypt(
    { name: "AES-GCM", iv, additionalData: te.encode("swarmunity-e2ee-v1:c2s") },
    c2sKey,
    plain
  );
  const ct = new Uint8Array(ctBuf);
  const packet = new Uint8Array(1 + 12 + ct.length);
  packet[0] = E2EE_VERSION;
  packet.set(iv, 1);
  packet.set(ct, 13);
  return packet;
}

export async function decryptRpcResponse(s2cKey, reqId, packetBytes) {
  const raw = packetBytes instanceof Uint8Array ? packetBytes : new Uint8Array(packetBytes);
  if (raw.length < 29 || raw[0] !== E2EE_VERSION) {
    throw new Error("Invalid E2EE response packet");
  }
  const iv = raw.subarray(1, 13);
  const ct = raw.subarray(13);
  const plainBuf = await crypto.subtle.decrypt(
    { name: "AES-GCM", iv, additionalData: te.encode(`swarmunity-e2ee-v1:s2c:${reqId}`) },
    s2cKey,
    ct
  );
  const { hdr, body } = unpackInnerFrame(new Uint8Array(plainBuf));
  if (String(hdr.id || "") !== String(reqId)) {
    throw new Error("E2EE response ID mismatch");
  }
  return {
    status: Number(hdr.status || 200),
    headers: hdr.headers && typeof hdr.headers === "object" ? hdr.headers : {},
    body,
  };
}

export async function decryptSseEnvelope(sseKey, streamId, envObj) {
  const seq = Number(envObj?.seq || 0);
  const iv = b64ToBytes(envObj?.iv || "");
  const ct = b64ToBytes(envObj?.ct || "");
  const plainBuf = await crypto.subtle.decrypt(
    { name: "AES-GCM", iv, additionalData: te.encode(`swarmunity-e2ee-v1:sse:${streamId}:${seq}`) },
    sseKey,
    ct
  );
  return JSON.parse(td.decode(plainBuf));
}

// --- Session Persistence ---

export function saveE2eeSession(sessionObj, persist = false) {
  try {
    const serialized = JSON.stringify(sessionObj);
    if (persist) {
      localStorage.setItem(STORAGE_KEY_PERSIST, serialized);
      sessionStorage.removeItem(STORAGE_KEY_SESSION);
    } else {
      sessionStorage.setItem(STORAGE_KEY_SESSION, serialized);
      localStorage.removeItem(STORAGE_KEY_PERSIST);
    }
  } catch (_) {}
}

export function loadSavedE2eeSession() {
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY_SESSION) || localStorage.getItem(STORAGE_KEY_PERSIST);
    if (!raw) return null;
    const obj = JSON.parse(raw);
    if (obj && obj.relayBase && obj.nodeId && obj.sessionToken && obj.masterKeyB64 && obj.keyId) {
      return obj;
    }
  } catch (_) {}
  return null;
}

export function clearSavedE2eeSession() {
  try {
    sessionStorage.removeItem(STORAGE_KEY_SESSION);
    localStorage.removeItem(STORAGE_KEY_PERSIST);
  } catch (_) {}
}

// --- Active Runtime Transport ---

let _nativeFetch = null;
let _activeTransport = null;

export function getActiveE2eeTransport() {
  return _activeTransport;
}

export function isE2eeTransportActive() {
  return Boolean(_activeTransport);
}

export function nativeFetch(input, init) {
  const fn = _nativeFetch || window.fetch.bind(window);
  return fn(input, init);
}

function normalizeRelayBase(raw) {
  return String(raw || "").trim().replace(/\/+$/, "");
}

function extractBodyBytes(body) {
  if (body == null) return Promise.resolve(new Uint8Array(0));
  if (typeof body === "string") return Promise.resolve(te.encode(body));
  if (body instanceof Uint8Array) return Promise.resolve(body);
  if (body instanceof ArrayBuffer) return Promise.resolve(new Uint8Array(body));
  if (ArrayBuffer.isView(body)) return Promise.resolve(new Uint8Array(body.buffer, body.byteOffset, body.byteLength));
  if (body instanceof Blob) return body.arrayBuffer().then((ab) => new Uint8Array(ab));
  if (body instanceof URLSearchParams) return Promise.resolve(te.encode(body.toString()));
  return new Response(body).arrayBuffer().then((ab) => new Uint8Array(ab));
}

function headersToPlainObject(hdrs) {
  const out = {};
  if (!hdrs) return out;
  if (hdrs instanceof Headers) {
    hdrs.forEach((v, k) => {
      out[k.toLowerCase()] = v;
    });
    return out;
  }
  if (Array.isArray(hdrs)) {
    for (const [k, v] of hdrs) out[String(k).toLowerCase()] = String(v);
    return out;
  }
  for (const [k, v] of Object.entries(hdrs)) {
    if (v !== undefined && v !== null) out[String(k).toLowerCase()] = String(v);
  }
  return out;
}

function parseInterceptedApiPath(inputUrl) {
  try {
    const resolved = new URL(inputUrl, window.location.href);
    if (resolved.origin !== window.location.origin) return null;
    let rel = resolved.pathname;
    if (BASE_PATH && BASE_PATH !== "/" && rel.startsWith(BASE_PATH)) {
      rel = "/" + rel.slice(BASE_PATH.length);
    }
    if (!rel.startsWith("/api/")) return null;
    return { path: rel, query: resolved.search ? resolved.search.slice(1) : "" };
  } catch (_) {
    return null;
  }
}

async function syncKeysToServiceWorker(cfg) {
  if (!("serviceWorker" in navigator)) return false;
  try {
    const swUrl = `${BASE_PATH}sw-e2ee.js`;
    const reg = await navigator.serviceWorker.register(swUrl, { scope: BASE_PATH });
    const target = reg.active || reg.waiting || reg.installing;
    const postCfg = (worker) => {
      if (!worker) return;
      worker.postMessage(
        cfg
          ? {
              type: "E2EE_CONFIG",
              relayBase: cfg.relayBase,
              sessionToken: cfg.sessionToken,
              unlockToken: cfg.unlockToken || "",
              c2sRaw: Array.from(cfg.c2sRaw),
              s2cRaw: Array.from(cfg.s2cRaw),
              basePath: BASE_PATH,
            }
          : { type: "E2EE_CLEAR" }
      );
    };
    if (target) postCfg(target);
    if (navigator.serviceWorker.controller) postCfg(navigator.serviceWorker.controller);
    navigator.serviceWorker.ready
      .then((readyReg) => {
        postCfg(readyReg.active);
      })
      .catch(() => {});
    return true;
  } catch (_) {
    return false;
  }
}

function isEncryptedRpcResponse(res) {
  if (!res || !res.ok) return false;
  if (res.headers.get("x-swarmunity-e2ee") === "1") return true;
  const ct = String(res.headers.get("content-type") || "").toLowerCase();
  return ct.includes("application/octet-stream");
}

export async function encryptedSingleRpc({
  relayBase,
  sessionToken,
  c2sKey,
  s2cKey,
  method = "POST",
  path,
  bodyObj = null,
  unlockToken = "",
}) {
  const base = normalizeRelayBase(relayBase);
  const reqId = randomId(12);
  const headers = {};
  let bodyBytes = new Uint8Array(0);
  if (bodyObj !== null && bodyObj !== undefined) {
    headers["content-type"] = "application/json";
    bodyBytes = te.encode(JSON.stringify(bodyObj));
  }
  if (unlockToken) headers["x-e2ee-unlock-token"] = unlockToken;
  const packet = await encryptRpcRequest(
    c2sKey,
    { id: reqId, ts: Math.floor(Date.now() / 1000), method, path, query: "", headers },
    bodyBytes
  );
  const res = await nativeFetch(`${base}/api/e2ee/rpc`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${sessionToken}`,
      "Content-Type": "application/octet-stream",
      "X-Swarmunity-E2EE": "1",
    },
    body: packet,
  });
  if (!isEncryptedRpcResponse(res)) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || `HTTP ${res.status}`);
  }
  const decrypted = await decryptRpcResponse(s2cKey, reqId, new Uint8Array(await res.arrayBuffer()));
  let data = null;
  try {
    data = JSON.parse(td.decode(decrypted.body));
  } catch (_) {}
  return { status: decrypted.status, data };
}

export function setE2eeUnlockToken(token) {
  if (!_activeTransport) return;
  _activeTransport.unlockToken = String(token || "").trim();
  const saved = loadSavedE2eeSession();
  if (saved) {
    const isPersist = Boolean(localStorage.getItem(STORAGE_KEY_PERSIST));
    saveE2eeSession({ ...saved, unlockToken: _activeTransport.unlockToken }, isPersist);
  }
  syncKeysToServiceWorker(_activeTransport).catch(() => {});
}

export async function installE2eeTransport(cfg) {
  const relayBase = normalizeRelayBase(cfg.relayBase);
  if (!_nativeFetch) {
    _nativeFetch = window.fetch.bind(window);
  }
  _activeTransport = {
    relayBase,
    nodeId: cfg.nodeId,
    sessionToken: cfg.sessionToken,
    unlockToken: String(cfg.unlockToken || "").trim(),
    keyId: cfg.keyId,
    c2sKey: cfg.c2sKey,
    s2cKey: cfg.s2cKey,
    sseKey: cfg.sseKey,
    c2sRaw: cfg.c2sRaw,
    s2cRaw: cfg.s2cRaw,
    onAuthExpired: cfg.onAuthExpired || null,
  };

  window.fetch = async function e2eePatchedFetch(input, init = {}) {
    const active = _activeTransport;
    const rawUrl = typeof input === "string" ? input : input instanceof URL ? input.href : input?.url || "";
    const parsed = active ? parseInterceptedApiPath(rawUrl) : null;
    if (!parsed) {
      return _nativeFetch(input, init);
    }

    // Handle logout cleanly in E2EE shell mode
    if (parsed.path === "/api/auth/logout") {
      try {
        await _nativeFetch(`${active.relayBase}/api/auth/logout`, {
          method: "POST",
          headers: { Authorization: `Bearer ${active.sessionToken}` },
        });
      } catch (_) {}
      active.onAuthExpired?.();
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }

    const method = String(init?.method || (typeof input === "object" && input?.method) || "GET").toUpperCase();
    const reqHeaders = {
      ...(typeof input === "object" && input?.headers ? headersToPlainObject(input.headers) : {}),
      ...headersToPlainObject(init?.headers),
    };
    if (active.unlockToken) {
      reqHeaders["x-e2ee-unlock-token"] = active.unlockToken;
    }
    const bodySource =
      init?.body !== undefined ? init.body : typeof input === "object" && input?.body ? input.body : null;
    const bodyBytes = method === "GET" || method === "HEAD" ? new Uint8Array(0) : await extractBodyBytes(bodySource);

    const reqId = randomId(12);
    const packet = await encryptRpcRequest(
      active.c2sKey,
      {
        id: reqId,
        ts: Math.floor(Date.now() / 1000),
        method,
        path: parsed.path,
        query: parsed.query,
        headers: reqHeaders,
      },
      bodyBytes
    );

    const relayRes = await _nativeFetch(`${active.relayBase}/api/e2ee/rpc`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${active.sessionToken}`,
        "Content-Type": "application/octet-stream",
        "X-Swarmunity-E2EE": "1",
      },
      body: packet,
      signal: init?.signal,
    });

    if (relayRes.status === 401) {
      active.onAuthExpired?.();
      return relayRes;
    }

    if (!isEncryptedRpcResponse(relayRes)) {
      return relayRes;
    }

    const encBuf = new Uint8Array(await relayRes.arrayBuffer());
    const decrypted = await decryptRpcResponse(active.s2cKey, reqId, encBuf);
    const respHeaders = new Headers();
    for (const [k, v] of Object.entries(decrypted.headers || {})) {
      try {
        respHeaders.set(k, String(v));
      } catch (_) {}
    }
    const status = decrypted.status;
    const noBodyStatus = status === 204 || status === 304 || method === "HEAD";
    return new Response(noBodyStatus ? null : decrypted.body, {
      status,
      headers: respHeaders,
    });
  };

  await syncKeysToServiceWorker(_activeTransport);
  return _activeTransport;
}

export function uninstallE2eeTransport() {
  _activeTransport = null;
  if (_nativeFetch) {
    window.fetch = _nativeFetch;
  }
  syncKeysToServiceWorker(null).catch(() => {});
}

// --- Encrypted EventSource (fetch-based SSE stream) ---

class E2eeEventSource {
  constructor(pathWithQuery, transport) {
    this._transport = transport;
    this._listeners = new Map();
    this._closed = false;
    this._abort = null;
    this._retryTimer = null;
    this.onerror = null;
    this.onopen = null;
    this.onmessage = null;
    this.readyState = 0;

    const qIdx = pathWithQuery.indexOf("?");
    this._query = qIdx >= 0 ? pathWithQuery.slice(qIdx + 1) : "";
    this._connect();
  }

  addEventListener(type, fn) {
    if (!this._listeners.has(type)) this._listeners.set(type, new Set());
    this._listeners.get(type).add(fn);
  }

  removeEventListener(type, fn) {
    this._listeners.get(type)?.delete(fn);
  }

  _emit(type, data) {
    const evt = { type, data };
    if (type === "message" && typeof this.onmessage === "function") this.onmessage(evt);
    const set = this._listeners.get(type);
    if (set) {
      for (const fn of [...set]) {
        try {
          fn(evt);
        } catch (_) {}
      }
    }
  }

  _emitError(err) {
    if (typeof this.onerror === "function") {
      try {
        this.onerror(err);
      } catch (_) {}
    }
  }

  close() {
    this._closed = true;
    this.readyState = 2;
    if (this._retryTimer) clearTimeout(this._retryTimer);
    try {
      this._abort?.abort();
    } catch (_) {}
  }

  async _connect() {
    if (this._closed) return;
    const t = this._transport;
    if (!t || _activeTransport !== t) return;

    const streamId = randomId(8);
    const params = new URLSearchParams(this._query);
    params.set("stream_id", streamId);
    if (t.unlockToken) params.set("unlock_token", t.unlockToken);
    const url = `${t.relayBase}/api/e2ee/events?${params.toString()}`;

    const abort = new AbortController();
    this._abort = abort;
    this.readyState = 0;

    try {
      const res = await nativeFetch(url, {
        method: "GET",
        headers: {
          Authorization: `Bearer ${t.sessionToken}`,
          Accept: "text/event-stream",
        },
        signal: abort.signal,
      });

      if (res.status === 401) {
        t.onAuthExpired?.();
        this.close();
        return;
      }
      if (!res.ok || !res.body) {
        throw new Error(`SSE HTTP ${res.status}`);
      }

      this.readyState = 1;
      if (typeof this.onopen === "function") this.onopen({ type: "open" });

      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = "";
      let activeStreamId = streamId;
      let lastSeq = 0;

      while (!this._closed) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        buf = buf.replace(/\r\n/g, "\n");
        let sepIdx;
        while ((sepIdx = buf.indexOf("\n\n")) !== -1) {
          const rawBlock = buf.slice(0, sepIdx);
          buf = buf.slice(sepIdx + 2);
          if (!rawBlock.trim() || rawBlock.trim().startsWith(":")) continue;

          let evName = "message";
          const dataLines = [];
          for (const line of rawBlock.split("\n")) {
            if (line.startsWith("event:")) evName = line.slice(6).trim() || "message";
            else if (line.startsWith("data:")) dataLines.push(line.slice(5).replace(/^ /, ""));
          }
          const dataStr = dataLines.join("\n");
          if (!dataStr) continue;

          if (evName === "e2ee_hello") {
            try {
              const hello = JSON.parse(dataStr);
              if (hello?.stream_id) activeStreamId = String(hello.stream_id);
              lastSeq = 0;
            } catch (_) {}
            continue;
          }
          if (evName === "daemon_status") {
            this._emit("daemon_status", dataStr);
            continue;
          }
          if (evName === "e2ee") {
            try {
              const env = JSON.parse(dataStr);
              const seq = Number(env?.seq || 0);
              if (seq <= lastSeq) continue;
              const inner = await decryptSseEnvelope(t.sseKey, activeStreamId, env);
              lastSeq = seq;
              this._emit(String(inner?.event || "message"), String(inner?.data ?? ""));
            } catch (_) {
              // Drop undecryptable frame
            }
          }
        }
      }
    } catch (err) {
      if (!this._closed) {
        this._emitError(err);
      }
    }

    if (!this._closed) {
      this.readyState = 0;
      this._retryTimer = setTimeout(() => this._connect(), 2500);
    }
  }
}

export function createAppEventSource(pathWithQuery) {
  if (_activeTransport) {
    return new E2eeEventSource(pathWithQuery, _activeTransport);
  }
  return new EventSource(appUrl(pathWithQuery));
}
