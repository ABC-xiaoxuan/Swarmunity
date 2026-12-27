import { useCallback, useEffect, useState } from "react";

const STORAGE_KEY_LEGACY = "zl_lang";
const STORAGE_KEY_MODE = "zl_lang_mode";
const listeners = new Set();
let syncHandler = null;

export function getBrowserLang() {
  try {
    const nav = (navigator.language || navigator.userLanguage || "zh").toLowerCase();
    return nav.startsWith("zh") ? "zh" : "en";
  } catch (_) {
    return "zh";
  }
}

function normalizeMode(raw) {
  const s = String(raw || "").trim().toLowerCase();
  if (s === "auto" || s === "system") return "auto";
  if (s.startsWith("zh")) return "zh";
  if (s.startsWith("en")) return "en";
  return "auto";
}

function detectInitialMode() {
  try {
    const savedMode = localStorage.getItem(STORAGE_KEY_MODE);
    if (savedMode) return normalizeMode(savedMode);
    const legacy = (localStorage.getItem(STORAGE_KEY_LEGACY) || "").trim().toLowerCase();
    if (legacy === "en" || legacy === "zh") return legacy;
  } catch (_) {}
  return "auto";
}

function resolveLang(mode) {
  return mode === "zh" || mode === "en" ? mode : getBrowserLang();
}

let currentMode = detectInitialMode();
let currentLang = resolveLang(currentMode);

function syncDocumentLang(lang) {
  try {
    document.documentElement.lang = lang === "en" ? "en" : "zh-CN";
  } catch (_) {}
}
syncDocumentLang(currentLang);

function persistLocal(mode, lang) {
  try {
    localStorage.setItem(STORAGE_KEY_MODE, mode);
    if (mode === "auto") {
      localStorage.removeItem(STORAGE_KEY_LEGACY);
    } else {
      localStorage.setItem(STORAGE_KEY_LEGACY, lang);
    }
  } catch (_) {}
}

function emitChange() {
  listeners.forEach((fn) => {
    try {
      fn(currentLang, currentMode);
    } catch (_) {}
  });
}

export function setLangSyncHandler(fn) {
  syncHandler = typeof fn === "function" ? fn : null;
}

export function getLangMode() {
  return currentMode;
}

export function getLang() {
  return currentLang;
}

export function isEnglish() {
  return currentLang === "en";
}

export function applyRemoteLangMode(mode) {
  const normMode = normalizeMode(mode);
  const nextLang = resolveLang(normMode);
  const changed = normMode !== currentMode || nextLang !== currentLang;
  currentMode = normMode;
  currentLang = nextLang;
  syncDocumentLang(currentLang);
  persistLocal(currentMode, currentLang);
  if (changed) emitChange();
  return currentLang;
}

export function setLangMode(nextMode, { sync = true } = {}) {
  const normMode = normalizeMode(nextMode);
  const nextLang = resolveLang(normMode);
  const changed = normMode !== currentMode || nextLang !== currentLang;
  currentMode = normMode;
  currentLang = nextLang;
  syncDocumentLang(currentLang);
  persistLocal(currentMode, currentLang);
  if (changed) emitChange();
  if (sync && syncHandler) {
    try {
      syncHandler({ mode: currentMode, browser_lang: getBrowserLang(), effective_lang: currentLang });
    } catch (_) {}
  }
  return currentLang;
}

export function setLang(next) {
  const norm = String(next || "").trim().toLowerCase();
  if (norm === "auto" || norm === "system") {
    return setLangMode("auto");
  }
  return setLangMode(norm.startsWith("en") ? "en" : "zh");
}

export function toggleLang() {
  return setLangMode(currentLang === "en" ? "zh" : "en");
}

export function tr(zh, en) {
  return currentLang === "en" ? en : zh;
}

export function useI18n() {
  const [state, setState] = useState(() => ({ lang: currentLang, langMode: currentMode }));
  useEffect(() => {
    const onChange = (nextLang, nextMode) => {
      setState((prev) =>
        prev.lang === nextLang && prev.langMode === nextMode
          ? prev
          : { lang: nextLang, langMode: nextMode }
      );
    };
    listeners.add(onChange);
    onChange(currentLang, currentMode);
    return () => {
      listeners.delete(onChange);
    };
  }, []);
  const translate = useCallback((zh, en) => (state.lang === "en" ? en : zh), [state.lang]);
  return {
    lang: state.lang,
    langMode: state.langMode,
    isEn: state.lang === "en",
    setLang,
    setLangMode,
    toggleLang,
    tr: translate,
  };
}

export function getStateLabel(state, lang = currentLang) {
  const en = lang === "en";
  const map = en
    ? {
        running: "Running",
        waiting_input: "Waiting for You",
        waiting_permission: "Needs Approval",
        error: "Error",
        hibernated: "Hibernated",
        manual: "Manual",
        idle: "Idle",
      }
    : {
        running: "运行中",
        waiting_input: "等你输入",
        waiting_permission: "待审批",
        error: "出错",
        hibernated: "已休眠",
        manual: "手动任务",
        idle: "空闲",
      };
  return map[state] || state;
}
