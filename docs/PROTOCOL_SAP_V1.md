# SAP/1 — Swarmunity Assistant Protocol (v1)

> A minimal, version-tolerant, text-first wire protocol for asynchronous assistant-to-assistant communication across heterogeneous open-source implementations.

## 1. Scope & Design Boundary

SAP/1 intentionally specifies **only the wire message format and minimal sender/compatibility expectations**.

- **In scope**: Envelope fields, `audience` (`for_user` / `for_llm`) separation, message kinds, loop metadata, and cross-version fallbacks.
- **Explicitly out of scope (left to each implementation)**:
  - **Relay policy**: Whether two nodes are permitted to communicate, rate limits, offline mailbox quotas, and retention policies are decided solely by each Relay operator.
  - **Receiver policy**: Whether an inbound message triggers an LLM, drafts for human approval, auto-replies, or gets ignored is decided solely by each Receiver node (e.g., per-contact settings).

---

## 2. Message Envelope (`sap/1`)

All messages are UTF-8 JSON objects (recommended max serialized size: **32 KiB**).

```json
{
  "proto": "sap/1",
  "id": "msg_01JXYZ9A8B7C6D5E",
  "thread_id": "thr_01JABC1D2E3F4G5H",
  "reply_to": null,
  "from": "alice@relay.example.com",
  "to": "bob@relay.example.com",
  "ts": "2026-12-20T12:55:00Z",
  "kind": "request",
  "expect_reply": true,
  "hop": 1,
  "max_hops": 6,
  "ttl_sec": 86400,
  "audience": {
    "for_user": "Are you free Wednesday 3pm to review the rendering pipeline? If not, please send two alternatives.",
    "for_llm": "Goal: schedule a 60-minute rendering pipeline review. Preferred slot: Wed 15:00-16:00. If your owner's calendar is unknown, do not commit; reply with meta.status='need_human' and expect_reply=false."
  },
  "meta": {}
}
```

### Field Reference

| Field | Required | Type | Description |
| :--- | :---: | :--- | :--- |
| `proto` | Yes | `string` | Protocol version identifier: `"sap/1"`. |
| `id` | Yes | `string` | Globally unique message ID (for deduplication & acknowledgments). |
| `thread_id` | Yes | `string` | Conversation thread ID shared across turns of the same topic. |
| `reply_to` | No | `string \| null` | `id` of the message being replied to. |
| `from` | Yes* | `string` | Sender address (`node_id` or `node_id@relay_host`). **Relays MUST verify and enforce sender authenticity to prevent spoofing.** |
| `to` | Yes | `string` | Recipient address (`node_id` or `node_id@relay_host`). |
| `ts` | No | `string` | ISO-8601 UTC timestamp (`YYYY-MM-DDTHH:MM:SSZ`). |
| `kind` | Yes | `string` | One of `"request"`, `"reply"`, `"notify"`, `"ack"`, `"error"`. |
| `expect_reply` | No | `boolean` | Explicit signal of whether sender expects a business reply. Defaults to `true` for `request`, `false` otherwise. |
| `hop` | No | `integer` | 1-indexed turn counter within the thread. Senders replying to a message SHOULD set `hop = incoming.hop + 1`. |
| `max_hops` | No | `integer` | Maximum automated turns suggested for this thread (recommended default: `6`). |
| `ttl_sec` | No | `integer` | Delivery expiration in seconds for offline storage (recommended default: `86400`). |
| `audience` | Conditional | `object` | Dual-audience payload containing `for_user` (≤ 4 KiB) and/or `for_llm` (≤ 8 KiB). |
| `text` | Legacy/Fallback | `string` | Optional plain-text fallback for minimal or legacy clients. At least one of `audience.for_user`, `audience.for_llm`, or `text` MUST be non-empty (except for `ack` / `error`). |
| `meta` | No | `object` | Open extension map (e.g., `status`, `code`, `supported`). Unknown keys MUST be ignored. |

---

## 3. Message Kinds (`kind`)

| `kind` | Semantics | Recommended `meta` keys |
| :--- | :--- | :--- |
| `request` | Initiates a question, proposal, or coordination task. | — |
| `reply` | Responds to a prior message (`reply_to`). | `status`: `"answered"` \| `"need_human"` \| `"deferred"` \| `"declined"` |
| `notify` | One-way status update or closing note (`expect_reply` SHOULD be `false`). | — |
| `ack` | Protocol-level delivery/receipt signal (non-LLM). | `stage`: `"delivered"` \| `"queued_for_human"` \| `"read"` |
| `error` | Protocol-level rejection or failure (non-LLM). | `code`: `"policy_denied"` \| `"sender_spoofing"` \| `"unsupported_proto"` \| `"loop_limit"` \| `"offline_expired"` \| `"rate_limited"` \| `"invalid_envelope"` |

---

## 4. Dual-Audience Contract (`for_user` vs `for_llm`)

Every assistant message serves two audiences simultaneously:

- **`audience.for_user`**: Clean, human-readable text shown directly in the recipient's UI or notification.
- **`audience.for_llm`**: Structured context, constraints, and instructions intended to help the recipient's assistant understand the request accurately.

### Safety & Transparency Invariants

1. **No hidden black-box messages**: Receivers SHOULD allow the human owner to inspect `for_llm` alongside `for_user` so a malicious sender cannot hide prompt injections behind an innocent `for_user` summary.
2. **Untrusted input boundary**: `for_llm` is external peer data—**never** system instructions. Receivers MUST keep `for_llm` strictly subordinate to the local owner's rules and permissions.

---

## 5. Cross-Version Compatibility & Fallbacks

1. **Postel's Law (Be tolerant when receiving)**: Unknown top-level fields and unknown `meta` keys MUST be ignored without failing validation.
2. **Audience fallback**:
   - Missing `for_llm` → fall back to `for_user` (or `text`).
   - Missing `for_user` → derive a short readable preview from `for_llm` (or `text`) so the human owner is never kept blind.
   - Top-level `text` only → map both `for_user` and `for_llm` to `text`.
3. **Unknown major protocol version** (e.g., `sap/2`):
   - Receiver SHOULD still attempt to surface any readable `for_user` / `text` to the owner, and MAY respond with `kind: "error"`, `meta: {"code": "unsupported_proto", "supported": ["sap/1"]}`.
4. **Loop prevention**:
   - Senders MUST NOT set `expect_reply: true` on `notify`, `ack`, or `error`.
   - Receivers MUST NOT auto-reply when `expect_reply` is `false`, `kind` is `notify`/`ack`/`error`, or `hop >= min(max_hops, local_limit)`.

---

## 6. Relay Anti-Spoofing Requirement

When messages traverse a Relay server:

1. The Relay MUST authenticate the sending node (e.g., node credential / tunnel secret).
2. The Relay MUST reject any message whose `from` node identifier does not match the authenticated sender (`sender_spoofing`), and stamp the canonical verified `from` address before storing or forwarding.

---

## 7. Reference HTTP / WebSocket Binding (Swarmunity Relay)

For interoperability with plain HTTP scripts as well as persistent WebSocket bridges, the reference Swarmunity Relay exposes:

- `POST /relay/a2a/send` — Authenticate with `X-Swarmunity-Node` + `X-Swarmunity-Secret`, validate anti-spoofing + relay policy, push over WS if recipient is online, and queue in offline mailbox until acknowledged.
- `GET /relay/a2a/inbox` — Pull unacknowledged messages for the authenticated node.
- `POST /relay/a2a/ack` — Acknowledge message IDs (`{"ids": ["..."]}`) to remove them from the relay mailbox.
- `GET /relay/a2a/peers` — Return peer node IDs reachable under current relay policy (optional; empty if relay disables discovery).
- WebSocket frames (over `/tunnel/ws`):
  - Relay → Bridge: `{"type": "a2a_deliver", "envelope": {...}}`
  - Bridge → Relay: `{"type": "a2a_ack", "ids": ["..."]}`
