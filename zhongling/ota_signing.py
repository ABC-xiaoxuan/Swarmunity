"""Ed25519 OTA signature verification with public trust anchors only."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

SIGNATURE_ALGORITHM = "Ed25519"
PRODUCTION_KEY_ID = "ota-prod-2026-12"
PRODUCTION_PUBLIC_KEY_B64 = "ZeIIU2jymBN5y6PVcYuLWEkq17tE0aFDwOjwaT8COnU="
PRODUCTION_PUBLIC_KEY_SHA256 = "8c4c0087e433a62439d656b64909d6a6bef425f19940dae22180dd1723a37757"
BUILTIN_PUBLIC_KEYS_B64 = {PRODUCTION_KEY_ID: PRODUCTION_PUBLIC_KEY_B64}
SIGNED_FIELDS = ("version", "sha256", "size", "file_count", "published_at", "notes")
_KEY_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def canonical_ota_payload(manifest: dict[str, Any]) -> bytes:
    fields = {name: manifest.get(name) for name in SIGNED_FIELDS}
    return json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def signature_required() -> bool:
    return os.environ.get("SWARMUNITY_OTA_REQUIRE_SIGNATURE", "").strip().lower() in ("1", "true", "yes", "on")


def trusted_public_keys() -> dict[str, bytes]:
    keys: dict[str, bytes] = {}
    for key_id, encoded in BUILTIN_PUBLIC_KEYS_B64.items():
        try:
            key_bytes = base64.b64decode(encoded, validate=True)
        except Exception as exc:
            raise RuntimeError(f"Invalid built-in OTA public key for {key_id}") from exc
        if len(key_bytes) != 32:
            raise RuntimeError(f"Built-in Ed25519 OTA public key {key_id} must be 32 bytes")
        if key_id == PRODUCTION_KEY_ID and hashlib.sha256(key_bytes).hexdigest() != PRODUCTION_PUBLIC_KEY_SHA256:
            raise RuntimeError("Built-in production OTA public key fingerprint mismatch")
        keys[key_id] = key_bytes

    raw = os.environ.get("SWARMUNITY_OTA_TRUSTED_PUBLIC_KEYS_JSON", "").strip()
    if not raw:
        return keys
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("SWARMUNITY_OTA_TRUSTED_PUBLIC_KEYS_JSON must be a JSON object") from exc
    if not isinstance(value, dict):
        raise ValueError("SWARMUNITY_OTA_TRUSTED_PUBLIC_KEYS_JSON must be a JSON object")
    for raw_id, encoded in value.items():
        key_id = str(raw_id)
        if not _KEY_ID_RE.fullmatch(key_id) or not isinstance(encoded, str):
            raise ValueError("OTA trusted key entries must map valid key ids to Base64 public keys")
        try:
            key_bytes = base64.b64decode(encoded, validate=True)
        except Exception as exc:
            raise ValueError(f"Invalid Base64 OTA public key for key id {key_id}") from exc
        if len(key_bytes) != 32:
            raise ValueError(f"Ed25519 OTA public key {key_id} must be 32 bytes")
        existing = keys.get(key_id)
        if existing is not None and existing != key_bytes:
            raise ValueError(f"OTA public key {key_id} conflicts with a built-in trust anchor")
        keys[key_id] = key_bytes
    return keys


def revoked_key_ids() -> frozenset[str]:
    raw = os.environ.get("SWARMUNITY_OTA_REVOKED_KEY_IDS", "")
    return frozenset(part for part in re.split(r"[\s,;]+", raw.strip()) if part)


def verify_ota_signature(
    manifest: dict[str, Any],
    *,
    public_keys: dict[str, bytes] | None = None,
    require_signature: bool | None = None,
    revoked: frozenset[str] | None = None,
) -> dict[str, str] | None:
    signature = manifest.get("signature")
    required = signature_required() if require_signature is None else bool(require_signature)
    if signature is None:
        if required:
            raise ValueError("OTA release signature is required")
        return None
    if not isinstance(signature, dict):
        raise ValueError("OTA manifest signature must be an object")
    algorithm = str(signature.get("algorithm") or "")
    key_id = str(signature.get("key_id") or "")
    encoded = signature.get("value")
    if algorithm != SIGNATURE_ALGORITHM or not _KEY_ID_RE.fullmatch(key_id) or not isinstance(encoded, str):
        raise ValueError("OTA release signature metadata is invalid")
    blocked = revoked_key_ids() if revoked is None else revoked
    if key_id in blocked:
        raise ValueError(f"OTA signing key {key_id} has been revoked")
    keys = trusted_public_keys() if public_keys is None else public_keys
    key_bytes = keys.get(key_id)
    if key_bytes is None:
        raise ValueError(f"OTA signing key {key_id} is not trusted")
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:
        raise RuntimeError("OTA Ed25519 signature verification requires the 'cryptography' package") from exc
    try:
        signature_bytes = base64.b64decode(encoded, validate=True)
        Ed25519PublicKey.from_public_bytes(key_bytes).verify(signature_bytes, canonical_ota_payload(manifest))
    except (ValueError, InvalidSignature) as exc:
        raise ValueError("OTA Ed25519 signature verification failed") from exc
    except Exception as exc:
        raise ValueError("OTA signature encoding is invalid") from exc
    return {"algorithm": SIGNATURE_ALGORITHM, "key_id": key_id, "value": encoded}


def sign_ota_manifest(manifest: dict[str, Any], key_id: str, private_key: Ed25519PrivateKey) -> dict[str, str]:
    if not _KEY_ID_RE.fullmatch(str(key_id)):
        raise ValueError("OTA signing key id is invalid")
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey as _Ed25519PrivateKey
    except ImportError as exc:
        raise RuntimeError("OTA Ed25519 signing requires the 'cryptography' package") from exc
    if not isinstance(private_key, _Ed25519PrivateKey):
        raise ValueError("OTA signing private key must be an Ed25519PrivateKey")
    signature = base64.b64encode(private_key.sign(canonical_ota_payload(manifest))).decode("ascii")
    return {"algorithm": SIGNATURE_ALGORITHM, "key_id": str(key_id), "value": signature}
