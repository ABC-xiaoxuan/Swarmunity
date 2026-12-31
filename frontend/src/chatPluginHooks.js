import { useCallback, useEffect, useLayoutEffect, useRef } from "react";

/**
 * Lightweight, universal plugin integration hooks for chat composers.
 * Allows community plugins (e.g. quote tools, slash commands, templates)
 * to insert text at the user's cursor or intercept slash commands cleanly
 * without hardcoding plugin-specific UI into Swarmunity's core.
 */
export function useComposerPluginHooks(scope, inputRef, value, updateValue, options = {}) {
  const { onReveal } = options;
  const valueRef = useRef(value);
  const updateRef = useRef(updateValue);
  const revealRef = useRef(onReveal);
  const caretRef = useRef(null);
  const posRef = useRef(null);

  valueRef.current = value;
  updateRef.current = updateValue;
  revealRef.current = onReveal;

  const rememberCaret = useCallback((e) => {
    const field = e?.currentTarget;
    if (!field) return;
    try {
      if (window.getSelection()?.isCollapsed) {
        posRef.current = { value: field.value, index: field.selectionStart };
      }
    } catch (_) {}
  }, []);

  useLayoutEffect(() => {
    if (caretRef.current !== null && inputRef.current) {
      const targetCaret = caretRef.current;
      caretRef.current = null;
      try {
        inputRef.current.focus({ preventScroll: true });
        inputRef.current.setSelectionRange(targetCaret, targetCaret);
        posRef.current = { value: inputRef.current.value, index: targetCaret };
      } catch (_) {}
    }
  });

  useEffect(() => {
    if (!scope || typeof window === "undefined") return;
    const onInsertDraft = (ev) => {
      const detail = ev?.detail;
      if (!detail || detail.scope !== scope || typeof detail.text !== "string") return;
      const field = inputRef.current;
      const cur = typeof field?.value === "string" ? field.value : String(valueRef.current || "");
      const index =
        posRef.current && posRef.current.value === cur
          ? posRef.current.index
          : typeof field?.selectionStart === "number"
          ? field.selectionStart
          : cur.length;
      const before = cur.slice(0, index);
      const after = cur.slice(index);
      let insertText = detail.text;
      if (detail.quote) {
        const block = insertText
          .replace(/\r\n?/g, "\n")
          .split("\n")
          .map((line) => "> " + line)
          .join("\n");
        insertText = (before && !before.endsWith("\n") ? "\n" : "") + block + "\n\n";
      }
      const next = before + insertText + after;
      caretRef.current = before.length + insertText.length;
      revealRef.current?.();
      updateRef.current?.(next);
      ev.preventDefault();
    };
    window.addEventListener("zl:insert-draft", onInsertDraft);
    return () => window.removeEventListener("zl:insert-draft", onInsertDraft);
  }, [scope, inputRef]);

  const dispatchComposerSubmit = useCallback(
    (text, { clear, isOverride = false } = {}) => {
      if (isOverride || !scope || typeof window === "undefined") return false;
      const ev = new CustomEvent("zl:composer-submit", {
        cancelable: true,
        detail: { scope, text: String(text || ""), clear },
      });
      window.dispatchEvent(ev);
      return ev.defaultPrevented;
    },
    [scope]
  );

  return { rememberCaret, dispatchComposerSubmit };
}
