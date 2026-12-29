# OTA Ed25519 signature rollout

The OTA manifest keeps its existing version, SHA-256, size, timestamp, and notes fields and may add:

```json
{
  "signature": {
    "algorithm": "Ed25519",
    "key_id": "operator-assigned-key-id",
    "value": "Base64 signature bytes"
  }
}
```

The signature covers the canonical UTF-8 JSON object containing `version`, `sha256`, `size`, `file_count`, `published_at`, and `notes` (sorted keys, compact separators, non-ASCII preserved). Portal, relay, and updater use the same canonical form. The relay verifies before accepting a control-plane release and the updater verifies before downloading/extracting a strict-mode release. SHA-256 and the archive allowlist remain required.

No production key is embedded in this change. The release owner must provide and authenticate the production Ed25519 public key before strict enforcement can be enabled. Configure the same JSON mapping on the portal, every relay, and every client:

```text
SWARMUNITY_OTA_TRUSTED_PUBLIC_KEYS_JSON={"key-id":"BASE64_OF_32_RAW_PUBLIC_KEY_BYTES"}
```

The public key is not confidential, but its authenticity is security-critical. Deliver it through an independently authenticated operations channel. Keep the private key only on the offline release workstation. The publisher reads an unencrypted Ed25519 PEM key locally via `SWARMUNITY_OTA_SIGNING_KEY_FILE` and uses `SWARMUNITY_OTA_SIGNING_KEY_ID`; it does not upload the private key. Test-generated keys are ephemeral and are not production keys.

Use a staged migration:

1. Configure the trusted public key on the portal, relays, and clients while `SWARMUNITY_OTA_REQUIRE_SIGNATURE` remains unset or `0`. Unknown or invalid signatures are rejected even in this compatibility phase; unsigned releases remain accepted for old-client compatibility.
2. Deploy relay and client versions that understand and verify Ed25519 signatures using the existing update chain. Do not restart the user’s local daemon as part of this code change.
3. Publish a signed release and verify it is visible through the portal and relay and can be verified by updated clients.
4. After confirming all active clients have the verifier, set `SWARMUNITY_OTA_REQUIRE_SIGNATURE=1` on the portal, every relay, and every client. From then on, unsigned releases are rejected.

For key rotation, add the new public key to every trust map while retaining the old key, publish with the new key id, and remove the old key after rollout is confirmed. To revoke a key, set `SWARMUNITY_OTA_REVOKED_KEY_IDS` to its key id on every verifier before publishing with a replacement key. A release signed by a revoked key will be rejected, including for rollback; republish or re-sign the desired rollback contents with an active key.

`SWARMUNITY_OTA_REQUIRE_SIGNATURE` defaults to compatibility mode until the production trust key is provisioned and the client rollout is complete. Production activation, key installation, and key rotation are operational steps and are not performed by this code PR.
