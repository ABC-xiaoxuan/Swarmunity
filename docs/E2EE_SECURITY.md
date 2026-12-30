# E2EE handoff and replay protection

The verifiable GitHub Pages client receives a short-lived relay bearer in the URL fragment. The fragment is read by the client and is not sent in the HTTP request for the static page.

Relay handoff bearers use the versioned `e2ee1|node_id|expiry|HMAC-SHA256` payload and a 15-minute lifetime. The HMAC key is the same relay cookie-signing key, with the version string included in the signed payload for domain separation. Relay authorization accepts this token only for:

- `GET /api/e2ee/status`
- `POST /api/e2ee/rpc`
- `GET /api/e2ee/events`

The token is not a `zl_relay_session` cookie and cannot authorize other Relay endpoints. The issue time is checked against `password_updated_at`, so password/session revocation invalidates earlier handoff tokens. The Portal signer and Relay verifier must keep this wire format, key derivation, and TTL aligned.

For rollout, deploy Relay verification support before deploying Portal/Gateway signers. An older Relay rejects the new token format, so new handoffs cannot authenticate until its verifier is upgraded. Bearers issued by the previous implementation remain valid as general session tokens until their original expiry, unless existing password-update revocation invalidates them; this change does not provide a central revocation list for those legacy tokens.

E2EE RPC request IDs are retained for the full replay window. The bounded replay cache removes only expired entries. If it remains full after expired entries are removed, new request IDs are rejected until capacity becomes available. It must not evict still-valid IDs to make room, because doing so would permit captured ciphertext to be replayed.

The relay proxy and local UI BFF enforce the 32 MiB E2EE RPC body cap while streaming input. A declared oversized `Content-Length` is rejected before reading, and chunked or inaccurate-length streams stop as soon as the cap is crossed.

Tests must cover valid cross-component token verification, endpoint scope, expiry, password-update revocation, replay-cache saturation, and bounded body reads in both layers. Do not test against a live relay or publish test manifests or credentials.
