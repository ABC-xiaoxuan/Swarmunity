/* Guaranteed O(N) Markdown renderer (zero catastrophic backtracking / ReDoS). */

export function esc(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

const POSIX_LOCAL_PATH_RE = /^\/(?:Users|home|Volumes|opt|srv|workspace|workspaces|projects|tmp|var|mnt|data|etc)\//i;

function buildLinkHtml(rawUrl, renderedLabel, forceLocal = false, extraClass = "") {
  const url = String(rawUrl || "").trim();
  const isLocal = forceLocal || /^file:/i.test(url) || /^[a-zA-Z]:[\\/]/.test(url) || POSIX_LOCAL_PATH_RE.test(url);
  const cls = ["md-local-link", extraClass].filter(Boolean).join(" ");
  if (isLocal) {
    return `<a href="#" class="${cls}" data-local-url="${esc(url)}" title="点击打开（Shift+点击定位目录）：${esc(url)}">${renderedLabel}</a>`;
  }
  const safeUrl = /^(https?:|mailto:|\/)/i.test(url) ? url : "#";
  return `<a href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer">${renderedLabel}</a>`;
}

function parseCitationAttrs(rawAttrs) {
  const attrs = {};
  let i = 0;
  const n = rawAttrs.length;
  while (i < n) {
    while (i < n && (rawAttrs[i] === " " || rawAttrs[i] === "\t")) i++;
    if (i >= n) break;
    const keyStart = i;
    while (i < n && /[a-zA-Z0-9_-]/.test(rawAttrs[i])) i++;
    const key = rawAttrs.slice(keyStart, i).toLowerCase();
    while (i < n && (rawAttrs[i] === " " || rawAttrs[i] === "\t")) i++;
    if (!key || rawAttrs[i] !== "=") {
      while (i < n && rawAttrs[i] !== " " && rawAttrs[i] !== "\t") i++;
      continue;
    }
    i++; // skip '='
    while (i < n && (rawAttrs[i] === " " || rawAttrs[i] === "\t")) i++;
    let val = "";
    if (i < n && (rawAttrs[i] === '"' || rawAttrs[i] === "'")) {
      const quote = rawAttrs[i++];
      while (i < n && rawAttrs[i] !== quote) {
        if (rawAttrs[i] === "\\" && i + 1 < n && rawAttrs[i + 1] === quote) {
          val += quote;
          i += 2;
        } else {
          val += rawAttrs[i++];
        }
      }
      if (i < n && rawAttrs[i] === quote) i++;
    } else {
      const vStart = i;
      while (i < n && rawAttrs[i] !== " " && rawAttrs[i] !== "\t") i++;
      val = rawAttrs.slice(vStart, i);
    }
    attrs[key] = val;
  }
  return attrs;
}

/* Linear O(N) scanner for Codex file citations:
   :codex-file-citation{path="C:/.../file.docx" purpose="output"}
   ::codex-file-citation{path="..." purpose="source" page_number="4"} */
function replaceCodexFileCitations(str, pushCitation) {
  const MARKER = ":codex-file-citation{";
  let out = "";
  let i = 0;
  const n = str.length;
  while (i < n) {
    const pos = str.indexOf(MARKER, i);
    if (pos === -1) {
      out += str.slice(i);
      break;
    }
    const start = pos > i && str[pos - 1] === ":" ? pos - 1 : pos;
    let j = pos + MARKER.length;
    let quote = "";
    let closeBrace = -1;
    while (j < n) {
      const ch = str[j];
      if (ch === "\n" || ch === "\r") break;
      if (quote) {
        if (ch === "\\" && j + 1 < n && str[j + 1] === quote) {
          j += 2;
          continue;
        }
        if (ch === quote) quote = "";
      } else if (ch === '"' || ch === "'") {
        quote = ch;
      } else if (ch === "}") {
        closeBrace = j;
        break;
      }
      j++;
    }
    if (closeBrace === -1) {
      out += str.slice(i, pos + MARKER.length);
      i = pos + MARKER.length;
      continue;
    }
    const attrs = parseCitationAttrs(str.slice(pos + MARKER.length, closeBrace));
    const rawPath = (attrs.path || "").trim();
    if (!rawPath) {
      out += str.slice(i, closeBrace + 1);
      i = closeBrace + 1;
      continue;
    }
    const lineNum = attrs.line || attrs.start_line || attrs.line_number || "";
    const endLine = attrs.end_line || "";
    const pageNum = attrs.page_number || attrs.page || "";
    let targetUrl = rawPath;
    if (/^\d+$/.test(lineNum) && !/#L?\d+/i.test(targetUrl)) {
      targetUrl = `${targetUrl}#L${lineNum}`;
    }
    const parts = rawPath.replace(/^file:\/+/i, "").split(/[\\/]+/).filter(Boolean);
    const baseName = (attrs.label || "").trim() || parts[parts.length - 1] || rawPath;
    let display = baseName;
    if (/^\d+$/.test(lineNum)) {
      display += /^\d+$/.test(endLine) ? `:${lineNum}-${endLine}` : `:${lineNum}`;
    } else if (pageNum) {
      display += ` (p.${pageNum})`;
    }
    out += str.slice(i, start) + pushCitation(targetUrl, display, attrs.purpose || "");
    i = closeBrace + 1;
  }
  return out;
}

function replaceMarkdownLinks(str, pushLink) {
  let out = "";
  let i = 0;
  const n = str.length;
  while (i < n) {
    const openB = str.indexOf("[", i);
    if (openB === -1) {
      out += str.slice(i);
      break;
    }
    const closeB = str.indexOf("]", openB + 1);
    if (closeB === -1 || str[closeB + 1] !== "(") {
      out += str.slice(i, openB + 1);
      i = openB + 1;
      continue;
    }
    let j = closeB + 2;
    let depth = 0;
    let valid = false;
    while (j < n) {
      const ch = str[j];
      if (ch === " " || ch === "\t" || ch === "\n" || ch === "\r") break;
      if (ch === "(") depth++;
      else if (ch === ")") {
        if (depth === 0) {
          valid = true;
          break;
        }
        depth--;
      }
      j++;
    }
    const label = str.slice(openB + 1, closeB);
    const url = str.slice(closeB + 2, j);
    if (valid && label && url && !label.includes("\n")) {
      out += str.slice(i, openB) + pushLink(url, label);
      i = j + 1;
    } else {
      out += str.slice(i, openB + 1);
      i = openB + 1;
    }
  }
  return out;
}

export function renderInlineMd(raw) {
  const codeTokens = [];
  let s = String(raw || "").replace(/`([^`\n]+)`/g, (_, code) => {
    const idx = codeTokens.length;
    codeTokens.push(`<code>${esc(code)}</code>`);
    return `\u0000CODE${idx}\u0000`;
  });

  const linkTokens = [];
  const pushLink = (url, labelRaw) => {
    const idx = linkTokens.length;
    const labelHtml = esc(labelRaw).replace(/\u0000CODE(\d+)\u0000/g, (_, ci) => codeTokens[Number(ci)] || "");
    linkTokens.push(buildLinkHtml(url, labelHtml));
    return `\u0000LINK${idx}\u0000`;
  };
  const pushCitation = (url, labelRaw, purpose) => {
    const idx = linkTokens.length;
    const icon = purpose === "output" ? "📎" : "📄";
    linkTokens.push(buildLinkHtml(url, `${icon} ${esc(labelRaw)}`, true, "md-citation-link"));
    return `\u0000LINK${idx}\u0000`;
  };

  s = replaceCodexFileCitations(s, pushCitation);
  s = replaceMarkdownLinks(s, pushLink);
  s = s.replace(/<((?:https?:|file:|mailto:)[^>\s]+)>/gi, (_, url) => pushLink(url, url));
  s = esc(s);

  s = s.replace(/(https?:\/\/[^\s<>"'`\u3000-\u303F\uFF00-\uFFEF]+)/g, (match) => {
    let url = match;
    let tail = "";
    while (/[.,;:!?)\]]$/.test(url)) {
      const ch = url.slice(-1);
      if (ch === ")" && (url.match(/\(/g) || []).length >= (url.match(/\)/g) || []).length) break;
      tail = ch + tail;
      url = url.slice(0, -1);
    }
    const rawUrl = url.replaceAll("&amp;", "&");
    const idx = linkTokens.length;
    linkTokens.push(buildLinkHtml(rawUrl, url));
    return `\u0000LINK${idx}\u0000${tail}`;
  });

  s = s.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/__([^_\n]+)__/g, "<strong>$1</strong>");
  s = s.replace(/~~([^~\n]+)~~/g, "<del>$1</del>");
  s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
  s = s.replace(/\u0000LINK(\d+)\u0000/g, (_, i) => linkTokens[Number(i)] || "");
  s = s.replace(/\u0000CODE(\d+)\u0000/g, (_, i) => codeTokens[Number(i)] || "");
  return s;
}

export function renderMarkdown(mdText) {
  const src = String(mdText || "").replace(/\r\n/g, "\n").trim();
  if (!src) return "";

  const blocks = [];
  const textWithPlaceholders = src.replace(/```([a-zA-Z0-9_+-]*)\n([\s\S]*?)```/g, (_, lang, code) => {
    const idx = blocks.length;
    const cleanCode = code.replace(/\n$/, "");
    blocks.push(
      `<div class="md-code-wrap"><div class="md-code-bar"><span>${esc(lang || "code")}</span><button type="button" class="btn btn-sm btn-ghost" data-copy-code="1">复制</button></div><pre><code>${esc(cleanCode)}</code></pre></div>`
    );
    return `\n\u0000FENCE${idx}\u0000\n`;
  });

  const lines = textWithPlaceholders.split("\n");
  const html = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();
    if (!trimmed) {
      i++;
      continue;
    }

    const fenceMatch = trimmed.match(/^\u0000FENCE(\d+)\u0000$/);
    if (fenceMatch) {
      html.push(blocks[Number(fenceMatch[1])]);
      i++;
      continue;
    }
    if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      html.push("<hr />");
      i++;
      continue;
    }

    const hMatch = line.match(/^(#{1,4})\s+(.+)$/);
    if (hMatch) {
      const level = hMatch[1].length;
      html.push(`<h${level}>${renderInlineMd(hMatch[2].trim())}</h${level}>`);
      i++;
      continue;
    }

    if (trimmed.startsWith(">")) {
      const qLines = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        qLines.push(lines[i].trim().replace(/^>\s?/, ""));
        i++;
      }
      html.push(`<blockquote>${qLines.map(renderInlineMd).join("<br />")}</blockquote>`);
      continue;
    }

    if (
      trimmed.includes("|") &&
      i + 1 < lines.length &&
      /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/.test(lines[i + 1])
    ) {
      const parseCells = (row) => row.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
      const headers = parseCells(line);
      i += 2;
      const bodyRows = [];
      while (i < lines.length && lines[i].trim().includes("|") && !lines[i].trim().startsWith("\u0000FENCE")) {
        bodyRows.push(parseCells(lines[i]));
        i++;
      }
      html.push(
        `<div class="md-table-wrap"><table><thead><tr>${headers.map((h) => `<th>${renderInlineMd(h)}</th>`).join("")}</tr></thead><tbody>${bodyRows.map((r) => `<tr>${r.map((c) => `<td>${renderInlineMd(c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`
      );
      continue;
    }

    const getIndent = (s) => {
      let n = 0;
      for (let k = 0; k < s.length; k++) {
        if (s[k] === " ") n += 1;
        else if (s[k] === "\t") n += 2;
        else break;
      }
      return n;
    };

    if (/^[-*+]\s+/.test(trimmed)) {
      const baseIndent = getIndent(line);
      const items = [];
      while (i < lines.length) {
        const curRaw = lines[i];
        const curTrim = curRaw.trim();
        const curIndent = getIndent(curRaw);
        if (!curTrim) {
          // Allow single blank line between list items if next line continues same list
          if (i + 1 < lines.length && /^[-*+]\s+/.test(lines[i + 1].trim()) && getIndent(lines[i + 1]) <= baseIndent) {
            i++;
            continue;
          }
          break;
        }
        if (/^[-*+]\s+/.test(curTrim) && curIndent <= baseIndent) {
          let body = renderInlineMd(curTrim.replace(/^[-*+]\s+/, ""));
          i++;
          // Collect nested indented sub-bullets under this item
          const subBullets = [];
          while (i < lines.length) {
            const subRaw = lines[i];
            const subTrim = subRaw.trim();
            const subIndent = getIndent(subRaw);
            if (subTrim && subIndent > baseIndent && /^[-*+]\s+/.test(subTrim)) {
              subBullets.push(`<li>${renderInlineMd(subTrim.replace(/^[-*+]\s+/, ""))}</li>`);
              i++;
            } else {
              break;
            }
          }
          if (subBullets.length) body += `<ul>${subBullets.join("")}</ul>`;
          items.push(`<li>${body}</li>`);
        } else {
          break;
        }
      }
      html.push(`<ul>${items.join("")}</ul>`);
      continue;
    }

    const olStartMatch = trimmed.match(/^(\d+)\.\s+/);
    if (olStartMatch) {
      const baseIndent = getIndent(line);
      const startNum = parseInt(olStartMatch[1], 10);
      const items = [];
      let expectedNum = startNum;
      while (i < lines.length) {
        const curRaw = lines[i];
        const curTrim = curRaw.trim();
        const curIndent = getIndent(curRaw);
        if (!curTrim) {
          if (i + 1 < lines.length && /^\d+\.\s+/.test(lines[i + 1].trim()) && getIndent(lines[i + 1]) <= baseIndent) {
            i++;
            continue;
          }
          break;
        }
        const m = curTrim.match(/^(\d+)\.\s+(.*)$/);
        if (m && curIndent <= baseIndent) {
          const num = parseInt(m[1], 10);
          const valAttr = num !== expectedNum ? ` value="${num}"` : "";
          expectedNum = num + 1;
          let body = renderInlineMd(m[2]);
          i++;
          // Collect nested sub-bullets (indented OR immediate unindented sub-bullets before next numbered item)
          const subBullets = [];
          while (i < lines.length) {
            const subRaw = lines[i];
            const subTrim = subRaw.trim();
            if (!subTrim) {
              if (
                i + 1 < lines.length &&
                (/^[-*+]\s+/.test(lines[i + 1].trim()) ||
                  (/^\d+\.\s+/.test(lines[i + 1].trim()) && getIndent(lines[i + 1]) <= baseIndent))
              ) {
                i++;
                continue;
              }
              break;
            }
            if (/^[-*+]\s+/.test(subTrim)) {
              subBullets.push(`<li>${renderInlineMd(subTrim.replace(/^[-*+]\s+/, ""))}</li>`);
              i++;
            } else {
              break;
            }
          }
          if (subBullets.length) body += `<ul>${subBullets.join("")}</ul>`;
          items.push(`<li${valAttr}>${body}</li>`);
        } else {
          break;
        }
      }
      const startAttr = startNum !== 1 ? ` start="${startNum}"` : "";
      html.push(`<ol${startAttr}>${items.join("")}</ol>`);
      continue;
    }

    const paraLines = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !lines[i].trim().startsWith("\u0000FENCE") &&
      !/^(#{1,4}\s+|[-*+]\s+|\d+\.\s+|>\s?|(-{3,}|\*{3,}|_{3,})$)/.test(lines[i].trim())
    ) {
      paraLines.push(renderInlineMd(lines[i]));
      i++;
    }
    html.push(`<p>${paraLines.join("<br />")}</p>`);
  }

  return html.join("\n");
}
