# E2EE handoff and replay protection

The verifiable GitHub Pages client receives a short-lived relay bearer in the URL fragment. The fragment is read by the client and is not sent in the HTTP request for the static page.

Relay handoff bearers use the versioned `e2ee1|node_id|expiry|password_updated_at|HMAC-SHA256` payload and a 15-minute lifetime. The HMAC key is the same relay cookie-signing key, with the version string included in the signed payload for domain separation. Relay authorization accepts this token only for:

- `GET /api/e2ee/status`
- `POST /api/e2ee/rpc`
- `GET /api/e2ee/events`

The token is not a `zl_relay_session` cookie and cannot authorize other Relay endpoints. The signed password-update epoch must exactly match the node?s current `password_updated_at`, so revocation works even in the issuance second and does not rely on signer clock padding. Expiry is exclusive. The Portal signer and Relay verifier must keep this wire format, key derivation, and TTL aligned.

For rollout, deploy Relay verification support before deploying Portal/Gateway signers. An older Relay rejects the new token format, so new handoffs cannot authenticate until its verifier is upgraded. Bearers issued by the previous implementation remain valid as general session tokens until their original expiry, unless existing password-update revocation invalidates them; this change does not provide a central revocation list for those legacy tokens.

E2EE RPC request IDs are retained in a local SQLite replay cache (`e2ee.replay.sqlite3`) for at least 240 seconds, covering the entire ?120-second timestamp acceptance window even when the client clock is ahead, including across UI process restarts. The cache stores only the derived key id, request id, and receipt timestamp; it is created with restrictive local file permissions. Expired entries are removed in the same `BEGIN IMMEDIATE` transaction as global capacity admission (8192 IDs across all key IDs) and insertion. Concurrent processes sharing the same local data directory admit a duplicate ID at most once. SQLite pages are reused after expiry; no per-request files are created. If the cache remains full after expired entries are removed, new request IDs are rejected until capacity becomes available. It must not evict still-valid IDs to make room, because doing so would permit captured ciphertext to be replayed.

The relay proxy and local UI BFF enforce the 32 MiB E2EE RPC body cap while streaming input. A declared oversized `Content-Length` is rejected before reading, and chunked or inaccurate-length streams stop as soon as the cap is crossed.

Replay database busy/corrupt/unwritable errors return 503 without dispatching the inner request. The additive time index preserves the previous three-column schema. Preserve the replay database alongside the E2EE config on upgrade and rollback, on a local filesystem with working SQLite locks. POSIX mode is best effort 0600; on Windows keep the data directory restricted by its ACL. All UI workers must share that directory; replay state does not make concurrent E2EE configuration writes supported. Stop configuration writers during key changes and restart all UI workers to load the same key.

The first deployment cannot reconstruct IDs accepted by older in-memory caches or already evicted by the earlier 180-second implementation. If uninterrupted anti-replay coverage across that boundary is required, quiesce E2EE RPC admission for at least 240 seconds before the switch. Never delete the replay database as an error recovery shortcut. Code rollback to pre-persistence versions loses restart protection; retain the database for forward recovery. Roll back the Portal signer before rolling back Relay verifier support; new-format tokens fail closed on older relays. Four-field prerelease scoped tokens from earlier PR heads are deliberately not accepted; obtain a fresh handoff. The legacy general seven-day token limitation above remains. No production switch is performed by this PR.

Tests must cover valid cross-component token verification, endpoint scope, expiry, password-update revocation, replay-cache saturation, and bounded body reads in both layers. Do not test against a live relay or publish test manifests or credentials.
