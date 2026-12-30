"""End-to-End Encryption (E2EE) primitives and local key store for Swarmunity.

Threat model:
- Browser (served from verifiable GitHub Pages) <-> Local PC (`ui_server.py` / `bridge.py`).
- The public Relay Server is treated as an untrusted blind pipe: it never sees the
  user's passphrase, derived keys, HTTP paths/queries, JSON payloads, uploaded media,
  or SSE event contents.
- Raw user passphrases are NEVER written to disk; only the PBKDF2-SHA256 derived
  32-byte master key and public KDF parameters are stored in `data/e2ee.json`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from .config import DATA_DIR

E2EE_VERSION = 1
E2EE_KDF = "pbkdf2-sha256"
E2EE_DEFAULT_ITERATIONS = 310_000
E2EE_MIN_PASSPHRASE_LEN = 8
E2EE_MAX_PASSPHRASE_LEN = 256
E2EE_MAX_CLOCK_SKEW_SEC = 120
E2EE_NONCE_TTL_SEC = 180
E2EE_MAX_NONCE_CACHE = 8192
E2EE_HEADER_STRUCT = struct.Struct(">I")
E2EE_MAX_INNER_HEADER_BYTES = 256 * 1024

E2EE_CONFIG_FILE = DATA_DIR / "e2ee.json"

_STRICT_CACHE_LOCK = threading.Lock()
_STRICT_CACHE: dict[str, Any] = {"path": "", "mtime": -1.0, "strict": False, "checked_at": 0.0}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def derive_master_key(passphrase: str, salt: bytes, iterations: int = E2EE_DEFAULT_ITERATIONS) -> bytes:
    """Derive a 32-byte master key from user passphrase via PBKDF2-HMAC-SHA256."""
    if not isinstance(passphrase, str) or len(passphrase) < E2EE_MIN_PASSPHRASE_LEN:
        raise ValueError(f"加密口令至少需要 {E2EE_MIN_PASSPHRASE_LEN} 个字符")
    if len(passphrase) > E2EE_MAX_PASSPHRASE_LEN:
        raise ValueError(f"加密口令长度不能超过 {E2EE_MAX_PASSPHRASE_LEN} 个字符")
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=int(iterations),
    )
    return kdf.derive(passphrase.encode("utf-8"))


def _hkdf_expand(master_key: bytes, info: bytes, length: int = 32) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=length,
        salt=None,
        info=info,
    ).derive(master_key)


def derive_subkeys(master_key: bytes) -> dict[str, Any]:
    """Derive domain-separated AES-256-GCM subkeys and public key fingerprint."""
    if not isinstance(master_key, (bytes, bytearray)) or len(master_key) != 32:
        raise ValueError("无效的 32 字节主密钥")
    mk = bytes(master_key)
    key_id = _hkdf_expand(mk, b"swarmunity-e2ee-v1-key-id", 16).hex()[:16]
    return {
        "key_id": key_id,
        "c2s": _hkdf_expand(mk, b"swarmunity-e2ee-v1-c2s", 32),
        "s2c": _hkdf_expand(mk, b"swarmunity-e2ee-v1-s2c", 32),
        "sse": _hkdf_expand(mk, b"swarmunity-e2ee-v1-sse", 32),
    }


def pack_inner_frame(header: dict[str, Any], payload: bytes = b"") -> bytes:
    hdr_bytes = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(hdr_bytes) > E2EE_MAX_INNER_HEADER_BYTES:
        raise ValueError("E2EE 内部头部过大")
    return E2EE_HEADER_STRUCT.pack(len(hdr_bytes)) + hdr_bytes + (payload or b"")


def unpack_inner_frame(raw: bytes) -> tuple[dict[str, Any], bytes]:
    if len(raw) < 4:
        raise ValueError("E2EE 内部帧格式无效")
    (hdr_len,) = E2EE_HEADER_STRUCT.unpack_from(raw, 0)
    if hdr_len <= 0 or hdr_len > E2EE_MAX_INNER_HEADER_BYTES or 4 + hdr_len > len(raw):
        raise ValueError("E2EE 内部头部长度异常")
    hdr = json.loads(raw[4 : 4 + hdr_len].decode("utf-8"))
    if not isinstance(hdr, dict):
        raise ValueError("E2EE 内部头部必须是 JSON 对象")
    return hdr, raw[4 + hdr_len :]


def encrypt_packet(key: bytes, plaintext: bytes, *, aad: bytes) -> bytes:
    """Encrypt bytes into `[1B version=1][12B iv][ciphertext+16B tag]`."""
    iv = os.urandom(12)
    ct = AESGCM(key).encrypt(iv, plaintext, aad)
    return bytes([E2EE_VERSION]) + iv + ct


def decrypt_packet(key: bytes, packet: bytes, *, aad: bytes) -> bytes:
    """Decrypt `[1B version=1][12B iv][ciphertext+16B tag]`."""
    if not isinstance(packet, (bytes, bytearray, memoryview)):
        raise ValueError("无效的密文包")
    raw = bytes(packet)
    if len(raw) < 1 + 12 + 16:
        raise ValueError("密文包长度不足")
    if raw[0] != E2EE_VERSION:
        raise ValueError(f"不支持的 E2EE 协议版本: {raw[0]}")
    iv = raw[1:13]
    ct = raw[13:]
    try:
        return AESGCM(key).decrypt(iv, ct, aad)
    except Exception as exc:
        raise PermissionError("E2EE 解密失败：密钥不匹配或密文被篡改") from exc


def is_e2ee_strict_enabled(config_file: Path | None = None) -> bool:
    """Fast mtime-cached check used by `bridge.py` to block plaintext relay forwarding in strict mode."""
    p = config_file or E2EE_CONFIG_FILE
    p_str = str(p)
    now = time.monotonic()
    with _STRICT_CACHE_LOCK:
        if _STRICT_CACHE["path"] == p_str and (now - _STRICT_CACHE["checked_at"]) < 0.5:
            return bool(_STRICT_CACHE["strict"])
    strict = False
    mtime = -1.0
    try:
        if p.is_file():
            st = p.stat()
            mtime = float(st.st_mtime)
            with _STRICT_CACHE_LOCK:
                if _STRICT_CACHE["path"] == p_str and _STRICT_CACHE["mtime"] == mtime:
                    _STRICT_CACHE["checked_at"] = now
                    return bool(_STRICT_CACHE["strict"])
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                strict = bool(data.get("enabled")) and bool(data.get("strict")) and bool(data.get("master_key_b64"))
    except Exception:
        strict = False
    with _STRICT_CACHE_LOCK:
        _STRICT_CACHE.update(path=p_str, mtime=mtime, strict=strict, checked_at=now)
    return strict


def invalidate_strict_cache() -> None:
    with _STRICT_CACHE_LOCK:
        _STRICT_CACHE.update(path="", mtime=-1.0, strict=False, checked_at=0.0)


class E2EEManager:
    """Manages local E2EE passphrase key derivation, persistence, RPC crypto, and anti-replay."""

    def __init__(self, config_file: Path | None = None) -> None:
        self._config_file = config_file or E2EE_CONFIG_FILE
        self._lock = threading.RLock()
        self._enabled: bool = False
        self._strict: bool = False
        self._iterations: int = E2EE_DEFAULT_ITERATIONS
        self._salt_b64: str = ""
        self._master_key: bytes | None = None
        self._subkeys: dict[str, Any] | None = None
        self._updated_at: str = ""
        self._seen_ids: dict[str, float] = {}
        self._load()

    def _load(self) -> None:
        with self._lock:
            self._enabled = False
            self._strict = False
            self._iterations = E2EE_DEFAULT_ITERATIONS
            self._salt_b64 = ""
            self._master_key = None
            self._subkeys = None
            self._updated_at = ""
            if not self._config_file.is_file():
                return
            try:
                raw = json.loads(self._config_file.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    return
                mk_b64 = str(raw.get("master_key_b64") or "").strip()
                salt_b64 = str(raw.get("salt_b64") or "").strip()
                iters = int(raw.get("iterations") or E2EE_DEFAULT_ITERATIONS)
                if mk_b64 and salt_b64:
                    mk = base64.b64decode(mk_b64)
                    if len(mk) == 32:
                        self._master_key = mk
                        self._subkeys = derive_subkeys(mk)
                        self._salt_b64 = salt_b64
                        self._iterations = max(100_000, min(iters, 2_000_000))
                        self._enabled = bool(raw.get("enabled", False))
                        self._strict = bool(raw.get("strict", False)) if self._enabled else False
                        self._updated_at = str(raw.get("updated_at") or "")
            except Exception:
                pass

    def _save_locked(self) -> None:
        self._config_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": E2EE_VERSION,
            "enabled": self._enabled,
            "strict": self._strict if self._enabled else False,
            "kdf": E2EE_KDF,
            "iterations": self._iterations,
            "salt_b64": self._salt_b64,
            "master_key_b64": base64.b64encode(self._master_key).decode("ascii") if self._master_key else "",
            "key_id": self._subkeys["key_id"] if self._subkeys else "",
            "updated_at": self._updated_at,
        }
        tmp = self._config_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self._config_file)
        invalidate_strict_cache()

    def get_public_status(self) -> dict[str, Any]:
        """Return ONLY non-secret KDF parameters and key fingerprint safe to expose via Relay."""
        with self._lock:
            return {
                "ok": True,
                "version": E2EE_VERSION,
                "enabled": self._enabled and self._subkeys is not None,
                "strict": self._strict if (self._enabled and self._subkeys is not None) else False,
                "kdf": E2EE_KDF,
                "iterations": self._iterations,
                "salt_b64": self._salt_b64 if (self._enabled and self._subkeys is not None) else "",
                "key_id": self._subkeys["key_id"] if (self._enabled and self._subkeys is not None) else "",
                "updated_at": self._updated_at,
            }

    def configure(
        self,
        *,
        passphrase: str | None = None,
        enabled: bool | None = None,
        strict: bool | None = None,
        iterations: int | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if passphrase is not None:
                clean_pw = str(passphrase)
                if len(clean_pw) < E2EE_MIN_PASSPHRASE_LEN:
                    raise ValueError(f"加密口令至少需要 {E2EE_MIN_PASSPHRASE_LEN} 个字符")
                if len(clean_pw) > E2EE_MAX_PASSPHRASE_LEN:
                    raise ValueError(f"加密口令长度不能超过 {E2EE_MAX_PASSPHRASE_LEN} 个字符")
                iters = int(iterations or E2EE_DEFAULT_ITERATIONS)
                iters = max(100_000, min(iters, 2_000_000))
                salt = secrets.token_bytes(16)
                mk = derive_master_key(clean_pw, salt, iterations=iters)
                self._master_key = mk
                self._subkeys = derive_subkeys(mk)
                self._salt_b64 = base64.b64encode(salt).decode("ascii")
                self._iterations = iters
                self._enabled = True if enabled is None else bool(enabled)
                # Default to compatible mode (strict=False) unless explicitly requested
                if strict is not None:
                    self._strict = bool(strict) if self._enabled else False
                self._seen_ids.clear()
            else:
                if enabled is not None:
                    if enabled and self._subkeys is None:
                        raise ValueError("请先设置加密口令再开启全加密模式")
                    self._enabled = bool(enabled)
                    if not self._enabled:
                        self._strict = False
                if strict is not None:
                    if strict and not (self._enabled and self._subkeys is not None):
                        raise ValueError("请先开启全加密模式再启用强制模式")
                    self._strict = bool(strict)

            self._updated_at = _utc_now_iso()
            self._save_locked()
            return self.get_public_status()

    def disable(self) -> dict[str, Any]:
        with self._lock:
            self._enabled = False
            self._strict = False
            self._updated_at = _utc_now_iso()
            self._save_locked()
            return self.get_public_status()

    def _check_and_record_req_id(self, req_id: str, ts: int) -> None:
        now = time.time()
        if abs(now - float(ts)) > E2EE_MAX_CLOCK_SKEW_SEC:
            raise PermissionError("E2EE 请求时间戳偏差过大，请检查设备系统时间")
        clean_id = str(req_id or "").strip()
        if not clean_id or len(clean_id) > 96:
            raise ValueError("缺少有效的 E2EE 请求 ID")
        with self._lock:
            cutoff = now - E2EE_NONCE_TTL_SEC
            if len(self._seen_ids) >= E2EE_MAX_NONCE_CACHE:
                stale = [k for k, v in self._seen_ids.items() if v < cutoff]
                for k in stale:
                    self._seen_ids.pop(k, None)
                if len(self._seen_ids) >= E2EE_MAX_NONCE_CACHE:
                    for k in list(self._seen_ids.keys())[: E2EE_MAX_NONCE_CACHE // 2]:
                        self._seen_ids.pop(k, None)
            prev = self._seen_ids.get(clean_id)
            if prev is not None and prev >= cutoff:
                raise PermissionError("检测到重放的 E2EE 请求，已拦截")
            self._seen_ids[clean_id] = now

    def decrypt_rpc_request(self, packet: bytes) -> tuple[dict[str, Any], bytes]:
        with self._lock:
            if not (self._enabled and self._subkeys is not None):
                raise RuntimeError("本机尚未开启 E2EE 全加密模式")
            c2s_key = self._subkeys["c2s"]
        plain = decrypt_packet(c2s_key, packet, aad=b"swarmunity-e2ee-v1:c2s")
        hdr, body = unpack_inner_frame(plain)
        req_id = str(hdr.get("id") or "")
        try:
            ts = int(hdr.get("ts") or 0)
        except Exception as exc:
            raise ValueError("无效的 E2EE 时间戳") from exc
        self._check_and_record_req_id(req_id, ts)
        return hdr, body

    def encrypt_rpc_response(
        self,
        *,
        req_id: str,
        status: int,
        headers: dict[str, str],
        body: bytes,
    ) -> bytes:
        with self._lock:
            if not (self._enabled and self._subkeys is not None):
                raise RuntimeError("本机尚未开启 E2EE 全加密模式")
            s2c_key = self._subkeys["s2c"]
        inner = pack_inner_frame(
            {"id": str(req_id), "status": int(status), "headers": headers},
            body,
        )
        aad = f"swarmunity-e2ee-v1:s2c:{req_id}".encode("utf-8")
        return encrypt_packet(s2c_key, inner, aad=aad)

    def encrypt_sse_event(self, stream_id: str, seq: int, event_name: str, data_str: str) -> str:
        """Encrypt a single SSE event into a JSON string `{v, seq, iv, ct}` bound to `(stream_id, seq)`."""
        with self._lock:
            if not (self._enabled and self._subkeys is not None):
                raise RuntimeError("本机尚未开启 E2EE 全加密模式")
            sse_key = self._subkeys["sse"]
        iv = os.urandom(12)
        payload = json.dumps({"event": event_name or "message", "data": data_str}, ensure_ascii=False).encode("utf-8")
        aad = f"swarmunity-e2ee-v1:sse:{stream_id}:{int(seq)}".encode("utf-8")
        ct = AESGCM(sse_key).encrypt(iv, payload, aad)
        return json.dumps(
            {
                "v": E2EE_VERSION,
                "seq": int(seq),
                "iv": base64.b64encode(iv).decode("ascii"),
                "ct": base64.b64encode(ct).decode("ascii"),
            },
            separators=(",", ":"),
        )
