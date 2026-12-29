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

The first production public trust anchor is embedded in portal, relay, and updater source:

```text
key_id: ota-prod-2026-12
raw Ed25519 public key (Base64): ZeIIU2jymBN5y6PVcYuLWEkq17tE0aFDwOjwaT8COnU=
raw key SHA-256: 8c4c0087e433a62439d656b64909d6a6bef425f19940dae22180dd1723a37757
```

Tests cross-check the raw key length, SHA-256 fingerprint, and supplied SPKI PEM encoding. `SWARMUNITY_OTA_TRUSTED_PUBLIC_KEYS_JSON` adds keys for rotation; an entry using the built-in key id must match the compiled key exactly. The production key is public, but its authenticity remains security-critical. Keep the corresponding private key only on the offline release workstation. The publisher reads an operator-supplied Ed25519 PEM key locally via `SWARMUNITY_OTA_SIGNING_KEY_FILE`; `ota-prod-2026-12` is the default signing key id when signing is explicitly requested, and the private key is never uploaded. Test-generated keys are ephemeral and are not production keys.

For additional rotation keys, configure the same JSON mapping on the portal, every relay, and every client:

```text
SWARMUNITY_OTA_TRUSTED_PUBLIC_KEYS_JSON={"ota-next-2027":"BASE64_OF_32_RAW_PUBLIC_KEY_BYTES"}
```

Use a staged migration:

1. Configure the trusted public key on the portal, relays, and clients while `SWARMUNITY_OTA_REQUIRE_SIGNATURE` remains unset or `0`. Unknown or invalid signatures are rejected even in this compatibility phase; unsigned releases remain accepted for old-client compatibility.
2. Deploy relay and client versions that understand and verify Ed25519 signatures using the existing update chain. Do not restart the user’s local daemon as part of this code change.
3. Publish a signed release and verify it is visible through the portal and relay and can be verified by updated clients.
4. After confirming all active clients have the verifier, set `SWARMUNITY_OTA_REQUIRE_SIGNATURE=1` on the portal, every relay, and every client. From then on, unsigned releases are rejected.

For key rotation, add the new public key to every trust map while retaining the old key, publish with the new key id, and remove the old key after rollout is confirmed. To revoke a key, set `SWARMUNITY_OTA_REVOKED_KEY_IDS` to its key id on every verifier before publishing with a replacement key. A release signed by a revoked key will be rejected, including for rollback; republish or re-sign the desired rollback contents with an active key.

`SWARMUNITY_OTA_REQUIRE_SIGNATURE` remains unset or `0` by default for compatibility with existing unsigned releases. This source change installs the public trust anchor but does not enable strict enforcement or perform production deployment. Before strict enforcement, the release owner must create a signed interoperability fixture with the offline production key and confirm it verifies in portal, relay, and updater builds.
