import { useCallback, useEffect, useState } from "react";

const STORAGE_KEY = "zl_lang";
const listeners = new Set();

function detectInitialLang() {
  try {
    const saved = (localStorage.getItem(STORAGE_KEY) || "").trim().toLowerCase();
    if (saved === "en" || saved === "zh") return saved;
  } catch (_) {}
  try {
    const nav = (navigator.language || navigator.userLanguage || "zh").toLowerCase();
    return nav.startsWith("zh") ? "zh" : "en";
  } catch (_) {
    return "zh";
  }
}

let currentLang = detectInitialLang();

function syncDocumentLang(lang) {
  try {
    document.documentElement.lang = lang === "en" ? "en" : "zh-CN";
  } catch (_) {}
}
syncDocumentLang(currentLang);

export function getLang() {
  return currentLang;
}

export function isEnglish() {
  return currentLang === "en";
}

export function setLang(next) {
  const norm = String(next || "").toLowerCase().startsWith("en") ? "en" : "zh";
  if (norm === currentLang) return norm;
  currentLang = norm;
  syncDocumentLang(norm);
  try {
    localStorage.setItem(STORAGE_KEY, norm);
  } catch (_) {}
  listeners.forEach((fn) => {
    try {
      fn(norm);
    } catch (_) {}
  });
  return norm;
}

export function toggleLang() {
  return setLang(currentLang === "en" ? "zh" : "en");
}

export function tr(zh, en) {
  return currentLang === "en" ? en : zh;
}

export function useI18n() {
  const [lang, setLocalLang] = useState(currentLang);
  useEffect(() => {
    const onChange = (next) => setLocalLang(next);
    listeners.add(onChange);
    if (lang !== currentLang) setLocalLang(currentLang);
    return () => {
      listeners.delete(onChange);
    };
  }, []);
  const translate = useCallback((zh, en) => (lang === "en" ? en : zh), [lang]);
  return {
    lang,
    isEn: lang === "en",
    setLang,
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
  return map[state] || state || "";
}
