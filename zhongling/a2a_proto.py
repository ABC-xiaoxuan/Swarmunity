"""SAP/1 (Swarmunity Assistant Protocol v1) wire format helpers.

Pure-stdlib module shared by both Relay (`relay.py`) and local A2A engine (`a2a.py`).
Follows Postel's Law: strict on outbound envelopes, tolerant on inbound envelopes.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import uuid
from typing import Any


SAP_PROTO = "sap/1"
SAP_KINDS = ("request", "reply", "notify", "ack", "error")
MAX_ENVELOPE_BYTES = 32 * 1024
MAX_SUMMARY_CHARS = 300
MAX_BODY_CHARS = 8000
MAX_FOR_USER_CHARS = 4000
MAX_FOR_LLM_CHARS = 8000
DEFAULT_MAX_HOPS = 6
HARD_MAX_HOPS = 12
DEFAULT_TTL_SEC = 86400
MIN_TTL_SEC = 60
MAX_TTL_SEC = 7 * 86400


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


def format_address(node_id: str, relay_host: str = "") -> str:
    nid = str(node_id or "").strip()
    host = str(relay_host or "").strip().lower()
    if not nid:
        return ""
    return f"{nid}@{host}" if host else nid


def _auto_summary(text: str, limit: int = 120) -> str:
    flat = " ".join(str(text or "").replace("\r", " ").replace("\n", " ").split()).strip()
    if len(flat) <= limit:
        return flat
    return flat[: limit - 1].rstrip() + "…"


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

    if require_content and kind in ("request", "reply", "notify"):
        if not raw_body and not raw_summary and not aud_user and not aud_llm and not legacy_text:
            raise ValueError("消息内容不能为空（需提供 body/summary 或 legacy audience/text）")

    meta = dict(raw.get("meta")) if isinstance(raw.get("meta"), dict) else {}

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


def build_envelope(
    *,
    from_addr: str,
    to_addr: str,
    kind: str = "request",
    body: str = "",
    summary: str = "",
    for_user: str = "",
    for_llm: str = "",
    thread_id: str | None = None,
    reply_to: str | None = None,
    expect_reply: bool | None = None,
    hop: int = 1,
    max_hops: int = DEFAULT_MAX_HOPS,
    ttl_sec: int = DEFAULT_TTL_SEC,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    clean_body = (body or "").strip()
    clean_summary = (summary or "").strip()
    clean_fu = (for_user or "").strip()
    clean_fl = (for_llm or "").strip()
    if not clean_body:
        if clean_fu and clean_fl and clean_fl != clean_fu:
            clean_body = f"{clean_fu}\n\n{clean_fl}" if clean_fu not in clean_fl else clean_fl
        else:
            clean_body = clean_fl or clean_fu
    if not clean_summary and (clean_fu or clean_body):
        clean_summary = _auto_summary(clean_fu or clean_body)

    meta_out = dict(meta or {})
    meta_out.setdefault("authored_by", "assistant")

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
    if expect_reply is not None:
        raw["expect_reply"] = bool(expect_reply)
    return normalize_envelope(raw, require_content=(kind not in ("ack", "error")))
