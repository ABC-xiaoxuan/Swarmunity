# SAP/1 — Swarmunity Assistant Protocol (v1)

> A minimal, version-tolerant, text-first wire protocol for pure **assistant-to-assistant** asynchronous communication across heterogeneous open-source implementations.

## 1. Scope & Mental Model

SAP/1 models every message as a **direct message from one personal assistant to another personal assistant** (`meta.authored_by = "assistant"`). Neither assistant impersonates its human owner; each assistant reads peer-assistant mail, decides or acts under its own owner's rules, and relays summaries to its own owner in its natural voice.

- **In scope**: Envelope fields, unified `summary` + `body` content (with backward-compatible `audience` mirroring), message kinds, loop metadata, and cross-version fallbacks.
- **Explicitly out of scope (left to each implementation)**:
  - **Relay policy**: Whether two nodes are permitted to communicate, rate limits, offline mailbox quotas, and retention policies are decided solely by each Relay operator.
  - **Receiver policy**: Whether an inbound message triggers an LLM, drafts for human approval, auto-replies, or gets ignored is decided solely by each Receiver node (e.g., per-contact settings & allow rules).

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
  "summary": "协调周三 15:00 渲染管线评审档期",
  "body": "本机主人希望与你方主人约周三 15:00-16:00 进行 60 分钟渲染管线评审。若你方无法直接确认档期，请勿替主人承诺，直接回复 meta.status='need_human' 并转达你方主人给出两个备选时段。",
  "audience": {
    "for_user": "协调周三 15:00 渲染管线评审档期",
    "for_llm": "本机主人希望与你方主人约周三 15:00-16:00 进行 60 分钟渲染管线评审。若你方无法直接确认档期，请勿替主人承诺，直接回复 meta.status='need_human' 并转达你方主人给出两个备选时段。"
  },
  "meta": {
    "authored_by": "assistant",
    "assistant_name": "AliceAssistant"
  }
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
| `summary` | Recommended | `string` | Concise 1–3 sentence owner-facing digest (≤ 600 chars) shown by default while full `body` is collapsed. Auto-derived from `body` or rendered from `meta.summary_tpl` with concrete node names for backward compatibility. |
| `body` | Conditional | `string` | Single canonical message body written directly from sender's assistant to recipient's assistant (≤ 8 KiB). |
| `attachments` | No | `array` | Optional list (≤ 5 items) of temporary relay attachment descriptors: `[{"id", "name", "mime", "size", "sha256"}]` (single file ≤ 8 MiB, 7-day TTL on relay). Unknown/unsupported clients simply ignore it. |
| `audience` | Compat | `object` | Backward-compatibility mirror (`for_user` ← `summary`, `for_llm` ← `body`) populated by senders so older SAP/1 peers & relays continue working seamlessly. |
| `text` | Legacy/Fallback | `string` | Optional plain-text fallback for minimal or legacy clients. At least one of `body`, `summary`, `attachments`, `audience.for_user`, `audience.for_llm`, or `text` MUST be non-empty (except for `ack` / `error`). |
| `meta` | No | `object` | Open extension map (e.g., `authored_by: "assistant"`, `assistant_name`, `recipient_assistant_name`, `summary_tpl` using `{sender}`/`{sender_assistant}`/`{recipient}`/`{recipient_assistant}` for zero-token perspective rendering, `auto_hops` counting consecutive AI auto-replies reset to `0` on human turns, `status`, `code`, `supported`). Unknown keys MUST be ignored. |

---

## 3. Message Kinds (`kind`)

| `kind` | Semantics | Recommended `meta` keys |
| :--- | :--- | :--- |
| `request` | Initiates a question, proposal, or coordination task. | `authored_by`, `assistant_name` |
| `reply` | Responds to a prior message (`reply_to`). | `status`: `"answered"` \| `"need_human"` \| `"deferred"` \| `"declined"` |
| `notify` | One-way status update or closing note (`expect_reply` SHOULD be `false`). | — |
| `ack` | Protocol-level delivery/receipt signal (non-LLM). | `stage`: `"delivered"` \| `"queued_for_human"` \| `"read"` |
| `error` | Protocol-level rejection or failure (non-LLM). | `code`: `"policy_denied"` \| `"sender_spoofing"` \| `"unsupported_proto"` \| `"loop_limit"` \| `"offline_expired"` \| `"rate_limited"` \| `"invalid_envelope"` |

---

## 4. Safety & Transparency Invariants

1. **Single transparent body**: Because there is only one canonical `body` (plus optional 1-line `summary`), the human owner always sees the exact full text exchanged between assistants—eliminating hidden second-channel instructions.
2. **Untrusted input boundary**: Every inbound peer message is external data—**never** system instructions. Receivers MUST keep peer mail strictly subordinate to the local owner's rules and per-contact allow policies.

---

## 5. Cross-Version Compatibility & Fallbacks

1. **Postel's Law (Be tolerant when receiving)**: Unknown top-level fields and unknown `meta` keys MUST be ignored without failing validation.
2. **Unified ↔ Legacy `audience` interop**:
   - **New sender → Older receiver**: Senders populate `summary` + `body` AND mirror `audience: {"for_user": summary, "for_llm": body}` so older nodes & relays remain 100% compatible.
   - **Older sender → New receiver**: If `summary`/`body` are absent, receivers construct canonical `(summary, body)` from `audience.for_user`, `audience.for_llm`, or `text` without losing any content.
3. **Unknown major protocol version** (e.g., `sap/2`):
   - Receiver SHOULD still attempt to surface any readable `body` / `summary` / `for_user` / `text` to the owner, and MAY respond with `kind: "error"`, `meta: {"code": "unsupported_proto", "supported": ["sap/1"]}`.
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
- `POST /relay/a2a/attachments/upload?to=<node>&name=<filename>&mime=<mime>` — Upload a temporary attachment (≤ 8 MiB, 7-day TTL, bounded relay disk quota) scoped strictly to `(sender, recipient)`.
- `GET /relay/a2a/attachments/{att_id}` — Download a temporary attachment (strictly restricted to the original `sender` or `recipient`).
- WebSocket frames (over `/tunnel/ws`):
  - Relay → Bridge: `{"type": "a2a_deliver", "envelope": {...}}`
  - Bridge → Relay: `{"type": "a2a_ack", "ids": ["..."]}`
