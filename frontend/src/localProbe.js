/* Same-PC zero-relay loopback probe:
 * When opened from a remote *.smucloud.com relay on desktop (non-mobile, non-PWA),
 * race a 250ms probe to http://127.0.0.1:3721/api/local-probe against /api/auth/me.
 * If node_id matches and local_ui_url is strictly http://127.0.0.1 or http://localhost,
 * redirect directly to the local workbench preserving pathname + search + hash.
 */

import { appUrl } from "./api";

export const FORCE_RELAY_STORAGE_KEY = "zl_force_relay";
export const LOCAL_PROBE_URL = "http://127.0.0.1:3721/api/local-probe";
export const LOCAL_PROBE_TIMEOUT_MS = 250;

const REMOTE_RELAY_HOST_RE = /^(www|v|r\d+)\.smucloud\.com$/i;
const MOBILE_OR_INAPP_UA_RE = /MicroMessenger|WeCom|QQ\/|iPhone|iPad|iPod|Android|Mobile/i;

export function getForceRelayPref(storage = null) {
  try {
    const store = storage || (typeof window !== "undefined" ? window.localStorage : null);
    return store?.getItem?.(FORCE_RELAY_STORAGE_KEY) === "1";
  } catch (_) {
    return false;
  }
}

export function setForceRelayPref(enabled, storage = null) {
  try {
    const store = storage || (typeof window !== "undefined" ? window.localStorage : null);
    if (!store) return;
    if (enabled) store.setItem(FORCE_RELAY_STORAGE_KEY, "1");
    else store.removeItem(FORCE_RELAY_STORAGE_KEY);
  } catch (_) {}
}

export function isLoopbackHostname(hostname) {
  const h = String(hostname || "").trim().toLowerCase();
  return h === "127.0.0.1" || h === "localhost" || h === "::1" || h === "[::1]";
}

export function isValidLoopbackOriginUrl(rawUrl) {
  try {
    const parsed = new URL(String(rawUrl || "").trim());
    if (parsed.protocol !== "http:") return null;
    if (parsed.username || parsed.password) return null;
    const h = (parsed.hostname || "").toLowerCase();
    if (h !== "127.0.0.1" && h !== "localhost") return null;
    return parsed.origin;
  } catch (_) {
    return null;
  }
}

export function shouldRunLocalProbe(env = null) {
  const win = env?.window || (typeof window !== "undefined" ? window : null);
  const nav = env?.navigator || (typeof navigator !== "undefined" ? navigator : null);
  const storage = env?.storage || win?.localStorage || null;
  if (!win || !win.location) return false;

  const host = String(win.location.hostname || "").trim().toLowerCase();
  if (!host || isLoopbackHostname(host)) return false;
  if (!REMOTE_RELAY_HOST_RE.test(host)) return false;

  try {
    const qs = new URLSearchParams(win.location.search || "");
    if (qs.get("force_relay") === "1") return false;
    if (qs.get("force_relay") === "0") setForceRelayPref(false, storage);
  } catch (_) {}

  if (getForceRelayPref(storage)) return false;

  const ua = String(nav?.userAgent || "");
  if (MOBILE_OR_INAPP_UA_RE.test(ua)) return false;

  const isStandalone = Boolean(
    win.matchMedia?.("(display-mode: standalone)")?.matches || nav?.standalone === true
  );
  if (isStandalone) return false;

  return true;
}

export async function tryRedirectToLocalWorkbench(env = null) {
  if (!shouldRunLocalProbe(env)) return false;

  const win = env?.window || window;
  const fetchFn = env?.fetch || fetch;
  const timeoutMs = Number(env?.timeoutMs ?? LOCAL_PROBE_TIMEOUT_MS);
  const authMeUrl = env?.authMeUrl || appUrl("/api/auth/me");
  const probeUrl = env?.probeUrl || LOCAL_PROBE_URL;

  const ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
  const timer = ctrl ? setTimeout(() => ctrl.abort(), timeoutMs) : null;

  try {
    const [meResp, probeResp] = await Promise.all([
      fetchFn(authMeUrl, {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
        signal: ctrl ? ctrl.signal : undefined,
      }),
      fetchFn(probeUrl, {
        method: "GET",
        mode: "cors",
        credentials: "omit",
        cache: "no-store",
        signal: ctrl ? ctrl.signal : undefined,
      }),
    ]);

    if (!meResp?.ok || !probeResp?.ok) return false;
    const [meData, probeData] = await Promise.all([meResp.json(), probeResp.json()]);
    if (!meData?.authenticated || !probeData?.ok) return false;

    const expectedNodeId = String(meData.node_id || "").trim().toLowerCase();
    const localNodeId = String(probeData.node_id || "").trim().toLowerCase();
    if (!expectedNodeId || !localNodeId || expectedNodeId !== localNodeId) return false;

    const localOrigin = isValidLoopbackOriginUrl(probeData.local_ui_url || "http://127.0.0.1:3721");
    if (!localOrigin) return false;

    const target = `${localOrigin}${win.location.pathname || "/"}${win.location.search || ""}${win.location.hash || ""}`;
    if (typeof env?.onRedirect === "function") {
      env.onRedirect(target);
    } else {
      win.location.replace(target);
    }
    return true;
  } catch (_) {
    return false;
  } finally {
    if (timer) clearTimeout(timer);
  }
}
