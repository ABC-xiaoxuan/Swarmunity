/* Swarmunity Trusted E2EE Service Worker
 *
 * Transparently encrypts same-origin subresource requests (<img>, <audio>, <video>,
 * PDF/HTML <iframe>) targeting `<basePath>api/*` through `POST <relayBase>/api/e2ee/rpc`.
 * Keys live strictly in Service Worker memory and are wiped on lock/logout.
 */

const E2EE_VERSION = 1;
const te = new TextEncoder();
const td = new TextDecoder();

let _cfg = null;

function randomId() {
  const b = new Uint8Array(12);
  crypto.getRandomValues(b);
  return Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
}

function packInnerFrame(hdrObj, bodyBytes) {
  const hdrBytes = te.encode(JSON.stringify(hdrObj));
  const body = bodyBytes instanceof Uint8Array ? bodyBytes : new Uint8Array(0);
  const out = new Uint8Array(4 + hdrBytes.length + body.length);
  new DataView(out.buffer).setUint32(0, hdrBytes.length, false);
  out.set(hdrBytes, 4);
  if (body.length) out.set(body, 4 + hdrBytes.length);
  return out;
}

function unpackInnerFrame(raw) {
  const buf = raw instanceof Uint8Array ? raw : new Uint8Array(raw);
  if (buf.length < 4) throw new Error("Invalid inner frame");
  const hdrLen = new DataView(buf.buffer, buf.byteOffset, buf.byteLength).getUint32(0, false);
  if (hdrLen <= 0 || 4 + hdrLen > buf.length) throw new Error("Invalid inner header");
  return {
    hdr: JSON.parse(td.decode(buf.subarray(4, 4 + hdrLen))),
    body: buf.subarray(4 + hdrLen),
  };
}

async function importKeys(c2sArr, s2cArr) {
  const [c2sKey, s2cKey] = await Promise.all([
    crypto.subtle.importKey("raw", new Uint8Array(c2sArr), { name: "AES-GCM" }, false, ["encrypt"]),
    crypto.subtle.importKey("raw", new Uint8Array(s2cArr), { name: "AES-GCM" }, false, ["decrypt"]),
  ]);
  return { c2sKey, s2cKey };
}

self.addEventListener("install", () => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("message", (event) => {
  const data = event.data || {};
  if (data.type === "E2EE_CLEAR") {
    _cfg = null;
    return;
  }
  if (data.type === "E2EE_CONFIG" && data.relayBase && data.sessionToken && data.c2sRaw && data.s2cRaw) {
    importKeys(data.c2sRaw, data.s2cRaw)
      .then(({ c2sKey, s2cKey }) => {
        _cfg = {
          relayBase: String(data.relayBase).replace(/\/+$/, ""),
          sessionToken: String(data.sessionToken),
          unlockToken: String(data.unlockToken || ""),
          basePath: String(data.basePath || "/"),
          c2sKey,
          s2cKey,
        };
      })
      .catch(() => {});
  }
});

async function handleEncryptedSubresource(request, relPath, query) {
  const cfg = _cfg;
  const reqId = randomId();
  const fwdHeaders = {};
  for (const h of ["range", "if-range", "if-none-match", "accept"]) {
    const val = request.headers.get(h);
    if (val) fwdHeaders[h] = val;
  }
  if (cfg.unlockToken) {
    fwdHeaders["x-e2ee-unlock-token"] = cfg.unlockToken;
  }
  const plain = packInnerFrame(
    {
      id: reqId,
      ts: Math.floor(Date.now() / 1000),
      method: request.method.toUpperCase(),
      path: relPath,
      query,
      headers: fwdHeaders,
    },
    new Uint8Array(0)
  );
  const iv = new Uint8Array(12);
  crypto.getRandomValues(iv);
  const ctBuf = await crypto.subtle.encrypt(
    { name: "AES-GCM", iv, additionalData: te.encode("swarmunity-e2ee-v1:c2s") },
    cfg.c2sKey,
    plain
  );
  const ct = new Uint8Array(ctBuf);
  const packet = new Uint8Array(1 + 12 + ct.length);
  packet[0] = E2EE_VERSION;
  packet.set(iv, 1);
  packet.set(ct, 13);

  const relayRes = await fetch(`${cfg.relayBase}/api/e2ee/rpc`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${cfg.sessionToken}`,
      "Content-Type": "application/octet-stream",
      "X-Swarmunity-E2EE": "1",
    },
    body: packet,
  });
  const isEnc =
    relayRes.ok &&
    (relayRes.headers.get("x-swarmunity-e2ee") === "1" ||
      String(relayRes.headers.get("content-type") || "").toLowerCase().includes("application/octet-stream"));
  if (!isEnc) {
    return relayRes;
  }
  const enc = new Uint8Array(await relayRes.arrayBuffer());
  if (enc.length < 29 || enc[0] !== E2EE_VERSION) {
    return new Response("Bad E2EE packet", { status: 502 });
  }
  const rIv = enc.subarray(1, 13);
  const rCt = enc.subarray(13);
  const plainRes = await crypto.subtle.decrypt(
    { name: "AES-GCM", iv: rIv, additionalData: te.encode(`swarmunity-e2ee-v1:s2c:${reqId}`) },
    cfg.s2cKey,
    rCt
  );
  const { hdr, body } = unpackInnerFrame(new Uint8Array(plainRes));
  if (String(hdr.id || "") !== reqId) {
    return new Response("E2EE ID mismatch", { status: 502 });
  }
  const respHeaders = new Headers();
  for (const [k, v] of Object.entries(hdr.headers || {})) {
    try {
      respHeaders.set(k, String(v));
    } catch (_) {}
  }
  const st = Number(hdr.status || 200);
  return new Response(st === 204 || st === 304 ? null : body, { status: st, headers: respHeaders });
}

self.addEventListener("fetch", (event) => {
  if (!_cfg) return;
  const req = event.request;
  if (req.method !== "GET" && req.method !== "HEAD") return;
  let u;
  try {
    u = new URL(req.url);
  } catch (_) {
    return;
  }
  if (u.origin !== self.location.origin) return;
  let rel = u.pathname;
  if (_cfg.basePath && _cfg.basePath !== "/" && rel.startsWith(_cfg.basePath)) {
    rel = "/" + rel.slice(_cfg.basePath.length);
  }
  if (!rel.startsWith("/api/")) return;
  event.respondWith(handleEncryptedSubresource(req, rel, u.search ? u.search.slice(1) : ""));
});
