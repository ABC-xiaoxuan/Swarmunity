"""SAP/1 (Swarmunity Assistant Protocol v1) wire format helpers.

Pure-stdlib module shared by both Relay (`relay.py`) and local A2A engine (`a2a.py`).
Follows Postel's Law: strict on outbound envelopes, tolerant on inbound envelopes.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import re
import uuid
from typing import Any


SAP_PROTO = "sap/1"
SAP_KINDS = ("request", "reply", "notify", "ack", "error")
MAX_ENVELOPE_BYTES = 32 * 1024
MAX_SUMMARY_CHARS = 600
MAX_BODY_CHARS = 8000
MAX_FOR_USER_CHARS = 4000
MAX_FOR_LLM_CHARS = 8000
MAX_ATTACHMENTS_PER_MAIL = 5
MAX_ATTACHMENT_BYTES = 8 * 1024 * 1024
ATTACHMENT_TTL_SEC = 7 * 86400
DEFAULT_MAX_HOPS = 6
HARD_MAX_HOPS = 12
DEFAULT_TTL_SEC = 86400
MIN_TTL_SEC = 60
MAX_TTL_SEC = 7 * 86400

_SUMMARY_TPL_RE = re.compile(
    r"\{\{?\s*(sender|sender_assistant|recipient|recipient_assistant|from_owner|from_assistant|to_owner|to_assistant)\s*\}?\}",
    re.IGNORECASE,
)
_ATT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
_ATT_SHA_RE = re.compile(r"^[0-9a-f]{64}$", re.IGNORECASE)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_address(raw: str) -> tuple[str, str]:
    """Parse 'node_id@relay_host' or 'node_id' into (node_id, host)."""
    s = str(raw or "").strip()
    if not s:
        return "", ""
    if "@" in s:
        node, host = s.split("@", 1)
        return node.strip(), host.strip().lower()
    return s, ""


def normalize_node_id(raw: str) -> str:
    node, _ = parse_address(raw)
    return node


_SECOND_LEVEL_TLDS = frozenset(
    {
        "com.cn",
        "net.cn",
        "org.cn",
        "gov.cn",
        "edu.cn",
        "co.uk",
        "org.uk",
        "ac.uk",
        "co.jp",
        "ne.jp",
        "or.jp",
        "com.hk",
        "com.tw",
        "com.au",
        "com.sg",
    }
)
_IPV4_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")


def to_apex_domain(host: str) -> str:
    """Collapse shard subdomains (e.g. r1.smucloud.com, v.smucloud.com) to their apex domain (smucloud.com)."""
    clean = str(host or "").strip().lower()
    if not clean:
        return ""
    if "://" in clean:
        clean = clean.split("://", 1)[1].split("/", 1)[0]
    if clean.startswith("[") and "]" in clean:
        return clean
    if ":" in clean:
        head, tail = clean.rsplit(":", 1)
        if tail.isdigit():
            clean = head
    if not clean or _IPV4_RE.match(clean) or ":" in clean or "." not in clean:
        return clean
    parts = [p for p in clean.split(".") if p]
    if len(parts) <= 2:
        return clean
    last2 = ".".join(parts[-2:])
    if last2 in _SECOND_LEVEL_TLDS and len(parts) >= 3:
        return ".".join(parts[-3:])
    return last2


def format_apex_address(raw: str) -> str:
    """Normalize 'user@sub.example.com' -> 'user@example.com' while preserving bare names, IPs, and LAN relay IDs."""
    node, host = parse_address(raw)
    if not node:
        return ""
    if not host:
        return node
    return format_address(node, to_apex_domain(host))


def format_address(node_id: str, relay_host: str = "") -> str:
    nid = str(node_id or "").strip()
    host = str(relay_host or "").strip().lower()
    if not nid:
        return ""
    return f"{nid}@{host}" if host else nid


_NODE_PART_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_DOMAIN_PART_RE = re.compile(r"^[a-z0-9](?:[a-z0-9._-]{0,126}[a-z0-9])?$|^[a-z0-9]$")


def normalize_node_address(raw: Any) -> str:
    """Validate and normalize a strict canonical 'node@domain' address.

    Collapses shard subdomains (e.g. alice@r1.example.com -> alice@example.com)
    while preserving LAN relay IDs (e.g. bob@relay-b), IPs, and localhost.
    Rejects bare node IDs without '@domain'.
    """
    if not isinstance(raw, str):
        raise ValueError("节点地址必须使用 节点@域名 格式，例如 alice@example.com")
    s = raw.strip()
    if not s or "@" not in s:
        raise ValueError(f"节点地址「{s}」缺少域名，必须使用 节点@域名 格式（例如 alice@example.com）")
    node, raw_host = s.split("@", 1)
    node = node.strip()
    host = raw_host.strip().lower()
    if not _NODE_PART_RE.fullmatch(node):
        raise ValueError(f"无效的节点名「{node}」")
    if not host or "@" in host or ".." in host or not _DOMAIN_PART_RE.fullmatch(host):
        raise ValueError(f"无效的节点域名「{raw_host}」")
    apex = to_apex_domain(host)
    if not apex or not _DOMAIN_PART_RE.fullmatch(apex):
        raise ValueError(f"无效的节点域名「{raw_host}」")
    return f"{node}@{apex}"


def normalize_node_address_list(values: Any, *, limit: int = 64) -> list[str]:
    """Validate, normalize, and deduplicate a list of strict 'node@domain' addresses."""
    if not isinstance(values, list) or len(values) > limit:
        raise ValueError(f"白名单节点列表无效（最多 {limit} 项）")
    out: list[str] = []
    seen: set[str] = set()
    for item in values:
        addr = normalize_node_address(item)
        if addr not in seen:
            seen.add(addr)
            out.append(addr)
    return out


def _auto_summary(text: str, limit: int = 160) -> str:
    flat = " ".join(str(text or "").replace("\r", " ").replace("\n", " ").split()).strip()
    if len(flat) <= limit:
        return flat
    return flat[: limit - 1].rstrip() + "…"


def has_summary_template_tokens(text: str) -> bool:
    return bool(_SUMMARY_TPL_RE.search(str(text or "")))


def render_summary_template(
    template: str,
    *,
    sender: str,
    sender_assistant: str,
    recipient: str,
    recipient_assistant: str,
) -> str:
    """Render a 4-role A2A summary template deterministically with zero LLM cost."""
    tpl = str(template or "").strip()
    if not tpl:
        return ""
    mapping = {
        "sender": sender or "发件人",
        "from_owner": sender or "发件人",
        "sender_assistant": sender_assistant or "发件方助理",
        "from_assistant": sender_assistant or "发件方助理",
        "recipient": recipient or "收件人",
        "to_owner": recipient or "收件人",
        "recipient_assistant": recipient_assistant or "收件方助理",
        "to_assistant": recipient_assistant or "收件方助理",
    }

    def _repl(m: re.Match[str]) -> str:
        key = m.group(1).lower()
        return mapping.get(key, m.group(0))

    return _SUMMARY_TPL_RE.sub(_repl, tpl).strip()[:MAX_SUMMARY_CHARS]


def sanitize_attachment_filename(name: str, fallback: str = "attachment.bin") -> str:
    raw = str(name or "").replace("\\", "/").split("/")[-1].strip()
    cleaned = "".join(ch if ch not in '<>:"/\\|?*\x00' and ord(ch) >= 32 else "_" for ch in raw).strip(". ")
    if not cleaned:
        cleaned = fallback
    if len(cleaned) > 120:
        stem, dot, ext = cleaned.rpartition(".")
        if dot and len(ext) <= 16:
            cleaned = f"{stem[: 119 - len(ext)]}.{ext}"
        else:
            cleaned = cleaned[:120]
    return cleaned


def normalize_attachments(raw: Any) -> list[dict[str, Any]]:
    """Validate and normalize optional SAP/1 top-level `attachments` descriptors."""
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if len(out) >= MAX_ATTACHMENTS_PER_MAIL:
            break
        if not isinstance(item, dict):
            continue
        att_id = str(item.get("id") or "").strip()
        if not att_id or not _ATT_ID_RE.match(att_id) or att_id in seen:
            continue
        seen.add(att_id)
        name = sanitize_attachment_filename(str(item.get("name") or ""), fallback=f"{att_id}.bin")
        mime = str(item.get("mime") or "application/octet-stream").split(";", 1)[0].strip().lower()[:128]
        if "/" not in mime:
            mime = "application/octet-stream"
        try:
            size = int(item.get("size") or 0)
        except Exception:
            size = 0
        size = max(0, min(size, MAX_ATTACHMENT_BYTES))
        sha256 = str(item.get("sha256") or "").strip().lower()
        if sha256 and not _ATT_SHA_RE.match(sha256):
            sha256 = ""
        entry: dict[str, Any] = {
            "id": att_id,
            "name": name,
            "mime": mime,
            "size": size,
        }
        if sha256:
            entry["sha256"] = sha256
        out.append(entry)
    return out


def extract_mail_content(envelope: dict[str, Any]) -> tuple[str, str]:
    """Return canonical (summary, body) for pure Assistant-to-Assistant SAP/1 envelopes.

    Reads top-level `summary` + `body` first; transparently upgrades legacy
    `audience.for_user` / `audience.for_llm` / `text` envelopes without data loss.
    """
    raw_summary = str(envelope.get("summary") or "").strip()[:MAX_SUMMARY_CHARS]
    raw_body = str(envelope.get("body") or "").strip()[:MAX_BODY_CHARS]
    if raw_body:
        return (raw_summary or _auto_summary(raw_body)), raw_body

    aud = envelope.get("audience") if isinstance(envelope.get("audience"), dict) else {}
    raw_user = str(aud.get("for_user") or "").strip()[:MAX_FOR_USER_CHARS]
    raw_llm = str(aud.get("for_llm") or "").strip()[:MAX_FOR_LLM_CHARS]
    legacy_text = str(envelope.get("text") or "").strip()[:MAX_BODY_CHARS]

    if raw_user and raw_llm:
        if raw_llm == raw_user or raw_user in raw_llm:
            body = raw_llm
        elif raw_llm in raw_user:
            body = raw_user
        else:
            body = f"{raw_user}\n\n{raw_llm}"[:MAX_BODY_CHARS]
        summary = raw_summary or _auto_summary(raw_user)
        return summary, body

    body = raw_llm or raw_user or legacy_text
    summary = raw_summary or _auto_summary(body)
    return summary, body


def extract_audiences(envelope: dict[str, Any]) -> tuple[str, str, bool]:
    """Return (effective_for_user, effective_for_llm, has_explicit_for_user) with SAP/1 fallbacks."""
    aud = envelope.get("audience")
    raw_user = ""
    raw_llm = ""
    if isinstance(aud, dict):
        raw_user = str(aud.get("for_user") or "").strip()
        raw_llm = str(aud.get("for_llm") or "").strip()
    raw_summary = str(envelope.get("summary") or "").strip()
    raw_body = str(envelope.get("body") or "").strip()
    legacy_text = str(envelope.get("text") or "").strip()

    has_explicit_user = bool(raw_user or raw_summary)
    if not raw_user and not raw_llm:
        eff_body = raw_body or legacy_text
        eff_user = raw_summary or _auto_summary(eff_body, 160) or eff_body[:MAX_FOR_USER_CHARS]
        return eff_user[:MAX_FOR_USER_CHARS], eff_body[:MAX_FOR_LLM_CHARS], bool(raw_summary or legacy_text)
    if not raw_llm:
        raw_llm = (raw_body or raw_user or legacy_text)[:MAX_FOR_LLM_CHARS]
    if not raw_user:
        raw_user = raw_summary or _auto_summary(raw_llm or raw_body or legacy_text, 160)
    return raw_user[:MAX_FOR_USER_CHARS], raw_llm[:MAX_FOR_LLM_CHARS], has_explicit_user


def normalize_envelope(
    raw: dict[str, Any],
    *,
    require_content: bool = True,
    allow_unknown_proto: bool = True,
) -> dict[str, Any]:
    """Validate and normalize a SAP/1 envelope while preserving unknown fields (Postel's Law)."""
    if not isinstance(raw, dict):
        raise ValueError("消息体必须是 JSON 对象")

    try:
        encoded = json.dumps(raw, ensure_ascii=False).encode("utf-8")
    except Exception as exc:
        raise ValueError(f"消息体无法序列化：{exc}") from exc
    if len(encoded) > MAX_ENVELOPE_BYTES:
        raise ValueError(f"单条消息超过 {MAX_ENVELOPE_BYTES // 1024}KB 上限")

    proto = str(raw.get("proto") or SAP_PROTO).strip() or SAP_PROTO
    if not allow_unknown_proto and proto != SAP_PROTO:
        raise ValueError(f"不支持的协议版本：{proto}")

    kind = str(raw.get("kind") or "request").strip().lower()
    if kind not in SAP_KINDS:
        raise ValueError(f"无效的 kind：{kind}（允许：{', '.join(SAP_KINDS)}）")

    msg_id = str(raw.get("id") or f"msg_{uuid.uuid4().hex[:16]}").strip()[:128]
    thread_id = str(raw.get("thread_id") or f"thr_{uuid.uuid4().hex[:16]}").strip()[:128]
    reply_to_raw = raw.get("reply_to")
    reply_to = str(reply_to_raw).strip()[:128] if reply_to_raw else None

    from_addr = str(raw.get("from") or "").strip()[:192]
    to_addr = str(raw.get("to") or "").strip()[:192]
    if not to_addr:
        raise ValueError("缺少收件人地址 to")

    ts = str(raw.get("ts") or utc_now_iso()).strip()[:64]

    if kind in ("notify", "ack", "error"):
        expect_reply = False
    elif "expect_reply" in raw and raw.get("expect_reply") is not None:
        expect_reply = bool(raw.get("expect_reply"))
    else:
        expect_reply = kind == "request"

    try:
        hop = int(raw.get("hop") if raw.get("hop") is not None else 1)
    except Exception:
        hop = 1
    hop = max(1, min(hop, 1000))

    try:
        max_hops = int(raw.get("max_hops") if raw.get("max_hops") is not None else DEFAULT_MAX_HOPS)
    except Exception:
        max_hops = DEFAULT_MAX_HOPS
    max_hops = max(1, min(max_hops, HARD_MAX_HOPS))

    try:
        ttl_sec = int(raw.get("ttl_sec") if raw.get("ttl_sec") is not None else DEFAULT_TTL_SEC)
    except Exception:
        ttl_sec = DEFAULT_TTL_SEC
    ttl_sec = max(MIN_TTL_SEC, min(ttl_sec, MAX_TTL_SEC))

    # Preserve canonical body/summary + legacy audience/text while capping lengths
    raw_aud = raw.get("audience") if isinstance(raw.get("audience"), dict) else {}
    aud_user = str(raw_aud.get("for_user") or "").strip()[:MAX_FOR_USER_CHARS]
    aud_llm = str(raw_aud.get("for_llm") or "").strip()[:MAX_FOR_LLM_CHARS]
    raw_summary = str(raw.get("summary") or "").strip()[:MAX_SUMMARY_CHARS]
    raw_body = str(raw.get("body") or "").strip()[:MAX_BODY_CHARS]
    legacy_text = str(raw.get("text") or "").strip()[:MAX_BODY_CHARS]
    attachments = normalize_attachments(raw.get("attachments"))

    if require_content and kind in ("request", "reply", "notify"):
        if not raw_body and not raw_summary and not aud_user and not aud_llm and not legacy_text and not attachments:
            raise ValueError("消息内容不能为空（需提供 body/summary 或 legacy audience/text）")

    meta = dict(raw.get("meta")) if isinstance(raw.get("meta"), dict) else {}
    raw_tpl = str(meta.get("summary_tpl") or "").strip()[:MAX_SUMMARY_CHARS]
    if not raw_tpl and has_summary_template_tokens(raw_summary):
        raw_tpl = raw_summary
    if raw_tpl:
        meta["summary_tpl"] = raw_tpl
        if not raw_summary or has_summary_template_tokens(raw_summary):
            s_node = normalize_node_id(from_addr) or from_addr or "发件方"
            r_node = normalize_node_id(to_addr) or to_addr or "收件方"
            s_asst = str(meta.get("assistant_name") or "").strip() or f"{s_node}助理"
            r_asst = str(meta.get("recipient_assistant_name") or "").strip() or f"{r_node}助理"
            raw_summary = render_summary_template(
                raw_tpl,
                sender=s_node,
                sender_assistant=s_asst,
                recipient=r_node,
                recipient_assistant=r_asst,
            )

    # Preserve unknown top-level fields for forward compatibility (Postel's Law)
    out = dict(raw)
    out["proto"] = proto
    out["id"] = msg_id
    out["thread_id"] = thread_id
    out["reply_to"] = reply_to
    out["from"] = from_addr
    out["to"] = to_addr
    out["ts"] = ts
    out["kind"] = kind
    out["expect_reply"] = expect_reply
    out["hop"] = hop
    out["max_hops"] = max_hops
    out["ttl_sec"] = ttl_sec
    if attachments:
        out["attachments"] = attachments
    elif "attachments" in out:
        out.pop("attachments", None)

    if raw_body:
        out["body"] = raw_body
    if raw_summary:
        out["summary"] = raw_summary
    elif raw_body:
        out["summary"] = _auto_summary(raw_body)

    # Mirror into audience for 100% compatibility with older SAP/1 peers & relays
    audience_out = dict(raw_aud)
    if aud_user:
        audience_out["for_user"] = aud_user
    elif raw_body or raw_summary:
        audience_out["for_user"] = (raw_summary or _auto_summary(raw_body))[:MAX_FOR_USER_CHARS]
    elif "for_user" in audience_out:
        audience_out.pop("for_user", None)
    if aud_llm:
        audience_out["for_llm"] = aud_llm
    elif raw_body:
        audience_out["for_llm"] = raw_body[:MAX_FOR_LLM_CHARS]
    elif "for_llm" in audience_out:
        audience_out.pop("for_llm", None)
    if not audience_out and legacy_text:
        audience_out["for_user"] = legacy_text[:MAX_FOR_USER_CHARS]
        audience_out["for_llm"] = legacy_text[:MAX_FOR_LLM_CHARS]
    out["audience"] = audience_out
    out["meta"] = meta
    return out


_CHUNK_MARKER_RE = re.compile(
    r"(?:patch|diff|part|chunk|segment|file|tar|zip|base64|分段|分片|片段)\s*[:#：]?\s*(\d{1,3})\s*/\s*(\d{1,3})"
    r"|(?<!\d)(\d{1,3})\s*/\s*(\d{1,3})(?!\d)",
    re.IGNORECASE,
)
_BASE64_LINE_RE = re.compile(r"^[A-Za-z0-9+/=_-]{60,}$")
_LONG_BLOB_RE = re.compile(r"[A-Za-z0-9+/=]{400,}")


def detect_bulk_payload_abuse(summary: str, body: str) -> str | None:
    """Detect agents abusing A2A mail to smuggle raw patches, multi-part chunk dumps, or base64 blobs.

    Returns a short human-readable rejection reason if abuse is detected, else None.
    Normal human/assistant messages and Markdown proposals (even 2-3KB) are NOT affected.
    """
    s = str(summary or "").strip()
    b = str(body or "").strip()
    if len(b) < 1000:
        return None

    # 1. Multi-part chunked payload transfer (e.g. "OpenCode patch 1/13", "分段 2/13", "part 3/10")
    head = f"{s}\n{b[:260]}"
    if len(b) >= 1200:
        for m in _CHUNK_MARKER_RE.finditer(head):
            a_str = m.group(1) or m.group(3)
            t_str = m.group(2) or m.group(4)
            if not a_str or not t_str:
                continue
            idx, total = int(a_str), int(t_str)
            # Avoid matching dates like 12/22 or small ratios like 1/2
            if 1 <= idx <= total and total >= 3:
                low_head = head.lower()
                if any(
                    kw in low_head
                    for kw in ("patch", "diff", "part", "chunk", "base64", "分段", "分片", "拼接", "围栏", "```diff")
                ):
                    return f"检测到分片传输大块数据（{idx}/{total}）"

    # 2. Raw unified diff / git patch dump (>= 1.5KB)
    if len(b) >= 1500:
        has_diff_header = (
            "diff --git " in b
            or ("--- a/" in b and "+++ b/" in b)
            or "```diff" in b.lower()
        )
        lines = b.splitlines()
        diff_lines = sum(
            1
            for ln in lines
            if (ln.startswith("+") and not ln.startswith("+++"))
            or (ln.startswith("-") and not ln.startswith("---"))
        )
        if (has_diff_header and diff_lines >= 10) or ("@@ -" in b and diff_lines >= 15):
            return "检测到直接灌入大段 git diff / patch 源码"

    # 3. Base64 / binary blob smuggling
    if _LONG_BLOB_RE.search(b):
        return "检测到超长连续编码数据块（疑似 base64/二进制转文本传输）"
    b64_lines = sum(1 for ln in b.splitlines() if _BASE64_LINE_RE.match(ln.strip()))
    if b64_lines >= 6:
        return "检测到多行连续 base64/编码载荷（疑似文件转文本传输）"

    return None


def build_envelope(
    *,
    from_addr: str,
    to_addr: str,
    kind: str = "request",
    body: str = "",
    summary: str = "",
    summary_tpl: str = "",
    for_user: str = "",
    for_llm: str = "",
    thread_id: str | None = None,
    reply_to: str | None = None,
    expect_reply: bool | None = None,
    hop: int = 1,
    max_hops: int = DEFAULT_MAX_HOPS,
    ttl_sec: int = DEFAULT_TTL_SEC,
    attachments: list[dict[str, Any]] | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    clean_body = (body or "").strip()
    clean_summary = (summary or "").strip()
    clean_tpl = (summary_tpl or "").strip()
    clean_fu = (for_user or "").strip()
    clean_fl = (for_llm or "").strip()
    if not clean_body:
        if clean_fu and clean_fl and clean_fl != clean_fu:
            clean_body = f"{clean_fu}\n\n{clean_fl}" if clean_fu not in clean_fl else clean_fl
        else:
            clean_body = clean_fl or clean_fu

    meta_out = dict(meta or {})
    meta_out.setdefault("authored_by", "assistant")
    if not clean_tpl and has_summary_template_tokens(clean_summary):
        clean_tpl = clean_summary
    if clean_tpl:
        meta_out["summary_tpl"] = clean_tpl[:MAX_SUMMARY_CHARS]
        if not clean_summary or has_summary_template_tokens(clean_summary):
            s_node = normalize_node_id(from_addr) or from_addr.strip() or "发件方"
            r_node = normalize_node_id(to_addr) or to_addr.strip() or "收件方"
            s_asst = str(meta_out.get("assistant_name") or "").strip() or f"{s_node}助理"
            r_asst = str(meta_out.get("recipient_assistant_name") or "").strip() or f"{r_node}助理"
            clean_summary = render_summary_template(
                clean_tpl,
                sender=s_node,
                sender_assistant=s_asst,
                recipient=r_node,
                recipient_assistant=r_asst,
            )

    if not clean_summary and (clean_fu or clean_body):
        clean_summary = _auto_summary(clean_fu or clean_body)

    norm_atts = normalize_attachments(attachments)

    raw: dict[str, Any] = {
        "proto": SAP_PROTO,
        "id": f"msg_{uuid.uuid4().hex[:16]}",
        "thread_id": (thread_id or f"thr_{uuid.uuid4().hex[:16]}").strip(),
        "reply_to": (reply_to or None),
        "from": from_addr.strip(),
        "to": to_addr.strip(),
        "ts": utc_now_iso(),
        "kind": kind.strip().lower(),
        "hop": hop,
        "max_hops": max_hops,
        "ttl_sec": ttl_sec,
        "summary": clean_summary,
        "body": clean_body,
        "audience": {
            k: v
            for k, v in (
                ("for_user", clean_fu or clean_summary or _auto_summary(clean_body)),
                ("for_llm", clean_fl or clean_body),
            )
            if v
        },
        "meta": meta_out,
    }
    if norm_atts:
        raw["attachments"] = norm_atts
    if expect_reply is not None:
        raw["expect_reply"] = bool(expect_reply)
    return normalize_envelope(raw, require_content=(kind not in ("ack", "error")))
