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


def extract_audiences(envelope: dict[str, Any]) -> tuple[str, str, bool]:
    """Return (effective_for_user, effective_for_llm, has_explicit_for_user) with SAP/1 fallbacks."""
    aud = envelope.get("audience")
    raw_user = ""
    raw_llm = ""
    if isinstance(aud, dict):
        raw_user = str(aud.get("for_user") or "").strip()
        raw_llm = str(aud.get("for_llm") or "").strip()
    legacy_text = str(envelope.get("text") or "").strip()

    has_explicit_user = bool(raw_user)
    if not raw_user and not raw_llm and legacy_text:
        raw_user = legacy_text[:MAX_FOR_USER_CHARS]
        raw_llm = legacy_text[:MAX_FOR_LLM_CHARS]
        has_explicit_user = True
    else:
        if not raw_llm:
            raw_llm = (raw_user or legacy_text)[:MAX_FOR_LLM_CHARS]
        if not raw_user:
            preview = (raw_llm or legacy_text).replace("\r", " ").replace("\n", " ").strip()
            raw_user = (preview[:160] + "…") if len(preview) > 160 else preview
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

    # Preserve raw audience & optional legacy text while capping lengths
    raw_aud = raw.get("audience") if isinstance(raw.get("audience"), dict) else {}
    aud_user = str(raw_aud.get("for_user") or "").strip()[:MAX_FOR_USER_CHARS]
    aud_llm = str(raw_aud.get("for_llm") or "").strip()[:MAX_FOR_LLM_CHARS]
    legacy_text = str(raw.get("text") or "").strip()[:MAX_FOR_LLM_CHARS]

    if require_content and kind in ("request", "reply", "notify"):
        if not aud_user and not aud_llm and not legacy_text:
            raise ValueError("消息内容不能为空（需至少提供 audience.for_user、audience.for_llm 或 text 之一）")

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

    audience_out = dict(raw_aud)
    if aud_user:
        audience_out["for_user"] = aud_user
    elif "for_user" in audience_out:
        audience_out.pop("for_user", None)
    if aud_llm:
        audience_out["for_llm"] = aud_llm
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
        "audience": {
            k: v
            for k, v in (
                ("for_user", (for_user or "").strip()),
                ("for_llm", (for_llm or "").strip()),
            )
            if v
        },
        "meta": dict(meta or {}),
    }
    if expect_reply is not None:
        raw["expect_reply"] = bool(expect_reply)
    return normalize_envelope(raw, require_content=(kind not in ("ack", "error")))
