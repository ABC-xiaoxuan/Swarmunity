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
import sqlite3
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
# A timestamp accepted 120 seconds ahead remains acceptable for 240 seconds
# after receipt. Retain its ID throughout that complete admission window.
E2EE_REPLAY_RETENTION_SEC = max(E2EE_NONCE_TTL_SEC, 2 * E2EE_MAX_CLOCK_SKEW_SEC)
E2EE_MAX_NONCE_CACHE = 8192
E2EE_HEADER_STRUCT = struct.Struct(">I")
E2EE_MAX_INNER_HEADER_BYTES = 256 * 1024
E2EE_TOTP_PERIOD_SEC = 30
E2EE_TOTP_DIGITS = 6
E2EE_TOTP_WINDOW = 1
E2EE_UNLOCK_TOKEN_TTL_SEC = 7 * 86400
E2EE_TOTP_MAX_FAILS = 5
E2EE_TOTP_LOCKOUT_SEC = 300

E2EE_CONFIG_FILE = DATA_DIR / "e2ee.json"


class E2EEReplayStoreError(RuntimeError):
    """Replay admission could not be persisted; do not dispatch this request."""


def generate_totp_secret() -> str:
    """Generate a 160-bit Base32 TOTP secret (RFC 6238 / Google Authenticator compatible)."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def compute_totp(secret_b32: str, *, for_time: float | None = None, step_offset: int = 0) -> str:
    """Compute a 6-digit RFC 6238 TOTP code using pure Python stdlib HMAC-SHA1."""
    clean = str(secret_b32 or "").strip().upper().replace(" ", "")
    if not clean:
        raise ValueError("缺少 TOTP 密钥")
    pad = "=" * ((8 - len(clean) % 8) % 8)
    key = base64.b32decode(clean + pad, casefold=True)
    ts = time.time() if for_time is None else float(for_time)
    counter = int(ts // E2EE_TOTP_PERIOD_SEC) + int(step_offset)
    if counter < 0:
        counter = 0
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(code_int % (10**E2EE_TOTP_DIGITS)).zfill(E2EE_TOTP_DIGITS)


def verify_totp_code(
    secret_b32: str,
    code: str,
    *,
    for_time: float | None = None,
    last_used_step: int = -1,
) -> tuple[bool, int]:
    """Verify a 6-digit TOTP code within ±1 step window and enforce anti-replay step monotonicity."""
    digits = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(digits) != E2EE_TOTP_DIGITS:
        return False, last_used_step
    ts = time.time() if for_time is None else float(for_time)
    base_step = int(ts // E2EE_TOTP_PERIOD_SEC)
    for offset in range(-E2EE_TOTP_WINDOW, E2EE_TOTP_WINDOW + 1):
        step = base_step + offset
        if step <= last_used_step:
            continue
        expected = compute_totp(secret_b32, for_time=ts, step_offset=offset)
        if hmac.compare_digest(digits, expected):
            return True, step
    return False, last_used_step


def build_otpauth_uri(secret_b32: str, account: str = "Swarmunity", issuer: str = "Swarmunity") -> str:
    from urllib.parse import quote

    clean_acc = str(account or "Swarmunity").strip()[:64] or "Swarmunity"
    clean_iss = str(issuer or "Swarmunity").strip()[:48] or "Swarmunity"
    label = quote(f"{clean_iss}:{clean_acc}", safe=":")
    return (
        f"otpauth://totp/{label}"
        f"?secret={quote(secret_b32, safe='')}"
        f"&issuer={quote(clean_iss, safe='')}"
        f"&algorithm=SHA1&digits={E2EE_TOTP_DIGITS}&period={E2EE_TOTP_PERIOD_SEC}"
    )


def render_qr_svg_data_uri(text: str) -> str:
    """Best-effort local SVG data URI using `segno` if installed; returns empty string if unavailable."""
    try:
        import segno  # type: ignore
        import io

        qr = segno.make(text, error="m")
        buf = io.BytesIO()
        qr.save(buf, kind="svg", scale=4, border=2, xmldecl=False)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/svg+xml;base64,{b64}"
    except Exception:
        return ""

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
        self._replay_db_file = self._config_file.with_suffix(".replay.sqlite3")
        self._lock = threading.RLock()
        self._enabled: bool = False
        self._strict: bool = False
        self._iterations: int = E2EE_DEFAULT_ITERATIONS
        self._salt_b64: str = ""
        self._master_key: bytes | None = None
        self._subkeys: dict[str, Any] | None = None
        self._totp_enabled: bool = False
        self._totp_secret_b32: str = ""
        self._totp_pending_secret: str = ""
        self._totp_last_step: int = -1
        self._totp_fail_times: list[float] = []
        self._unlock_tokens: dict[str, float] = {}  # sha256(token) -> expires_at_unix
        self._updated_at: str = ""
        self._load()

    def _load(self) -> None:
        with self._lock:
            self._enabled = False
            self._strict = False
            self._iterations = E2EE_DEFAULT_ITERATIONS
            self._salt_b64 = ""
            self._master_key = None
            self._subkeys = None
            self._totp_enabled = False
            self._totp_secret_b32 = ""
            self._totp_pending_secret = ""
            self._totp_last_step = -1
            self._unlock_tokens = {}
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
                        totp_sec = str(raw.get("totp_secret_b32") or "").strip().upper()
                        self._totp_secret_b32 = totp_sec
                        self._totp_enabled = bool(raw.get("totp_enabled", False)) and bool(totp_sec) and self._enabled
                        now = time.time()
                        raw_ut = raw.get("unlock_tokens")
                        if isinstance(raw_ut, dict):
                            self._unlock_tokens = {
                                str(k): float(v) for k, v in raw_ut.items() if isinstance(v, (int, float)) and float(v) > now
                            }
                        self._updated_at = str(raw.get("updated_at") or "")
            except Exception:
                pass

    def _save_locked(self) -> None:
        self._config_file.parent.mkdir(parents=True, exist_ok=True)
        now = time.time()
        self._unlock_tokens = {k: v for k, v in self._unlock_tokens.items() if v > now}
        payload = {
            "version": E2EE_VERSION,
            "enabled": self._enabled,
            "strict": self._strict if self._enabled else False,
            "kdf": E2EE_KDF,
            "iterations": self._iterations,
            "salt_b64": self._salt_b64,
            "master_key_b64": base64.b64encode(self._master_key).decode("ascii") if self._master_key else "",
            "key_id": self._subkeys["key_id"] if self._subkeys else "",
            "totp_enabled": self._totp_enabled if self._enabled else False,
            "totp_secret_b32": self._totp_secret_b32 if (self._enabled and self._totp_enabled) else "",
            "unlock_tokens": self._unlock_tokens if (self._enabled and self._totp_enabled) else {},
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
            active = self._enabled and self._subkeys is not None
            return {
                "ok": True,
                "version": E2EE_VERSION,
                "enabled": active,
                "strict": self._strict if active else False,
                "totp_enabled": self._totp_enabled if active else False,
                "kdf": E2EE_KDF,
                "iterations": self._iterations,
                "salt_b64": self._salt_b64 if active else "",
                "key_id": self._subkeys["key_id"] if active else "",
                "updated_at": self._updated_at,
            }

    def is_totp_enabled(self) -> bool:
        with self._lock:
            return bool(self._enabled and self._subkeys is not None and self._totp_enabled and self._totp_secret_b32)

    def begin_totp_setup(self, account: str = "Swarmunity") -> dict[str, Any]:
        with self._lock:
            if not (self._enabled and self._subkeys is not None):
                raise ValueError("请先开启端到端全加密再配置 2FA")
            sec = generate_totp_secret()
            self._totp_pending_secret = sec
            uri = build_otpauth_uri(sec, account=account)
            qr_data_uri = render_qr_svg_data_uri(uri)
            return {
                "ok": True,
                "secret_b32": sec,
                "otpauth_uri": uri,
                "qr_svg_data_uri": qr_data_uri,
            }

    def confirm_totp_setup(self, code: str) -> dict[str, Any]:
        with self._lock:
            if not (self._enabled and self._subkeys is not None):
                raise ValueError("请先开启端到端全加密")
            sec = self._totp_pending_secret
            if not sec:
                raise ValueError("请先点击开启 2FA 生成密钥二维码")
            ok, step = verify_totp_code(sec, code, last_used_step=-1)
            if not ok:
                raise ValueError("6 位动态验证码不正确，请核对验证器时间后重试")
            self._totp_secret_b32 = sec
            self._totp_pending_secret = ""
            self._totp_enabled = True
            self._totp_last_step = step
            self._totp_fail_times.clear()
            self._unlock_tokens.clear()
            tok = self._mint_unlock_token_locked()
            self._updated_at = _utc_now_iso()
            self._save_locked()
            st = self.get_public_status()
            st["unlock_token"] = tok
            return st

    def disable_totp(self) -> dict[str, Any]:
        with self._lock:
            self._totp_enabled = False
            self._totp_secret_b32 = ""
            self._totp_pending_secret = ""
            self._totp_last_step = -1
            self._totp_fail_times.clear()
            self._unlock_tokens.clear()
            self._updated_at = _utc_now_iso()
            self._save_locked()
            return self.get_public_status()

    def _mint_unlock_token_locked(self) -> str:
        raw = secrets.token_urlsafe(32)
        h = hashlib.sha256(raw.encode("ascii")).hexdigest()
        self._unlock_tokens[h] = time.time() + E2EE_UNLOCK_TOKEN_TTL_SEC
        if len(self._unlock_tokens) > 32:
            oldest = sorted(self._unlock_tokens.items(), key=lambda kv: kv[1])[:-32]
            for k, _ in oldest:
                self._unlock_tokens.pop(k, None)
        return raw

    def verify_totp_and_issue_unlock_token(self, code: str) -> str:
        with self._lock:
            if not self.is_totp_enabled():
                return ""
            now = time.time()
            cutoff = now - E2EE_TOTP_LOCKOUT_SEC
            self._totp_fail_times = [t for t in self._totp_fail_times if t >= cutoff]
            if len(self._totp_fail_times) >= E2EE_TOTP_MAX_FAILS:
                raise PermissionError("2FA 验证码错误次数过多，请 5 分钟后再试")
            ok, step = verify_totp_code(self._totp_secret_b32, code, for_time=now, last_used_step=self._totp_last_step)
            if not ok:
                self._totp_fail_times.append(now)
                raise PermissionError("6 位动态验证码不正确或已被使用")
            self._totp_last_step = step
            self._totp_fail_times.clear()
            tok = self._mint_unlock_token_locked()
            self._save_locked()
            return tok

    def is_unlock_token_valid(self, token: str) -> bool:
        clean = str(token or "").strip()
        if not clean:
            return False
        h = hashlib.sha256(clean.encode("ascii", errors="ignore")).hexdigest()
        now = time.time()
        with self._lock:
            if not self.is_totp_enabled():
                return True
            exp = self._unlock_tokens.get(h)
            return bool(exp is not None and exp > now)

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
                # Once opted-in with a passphrase, default to strict E2EE (only accessible via E2EE channel)
                if strict is not None:
                    self._strict = bool(strict) if self._enabled else False
                else:
                    self._strict = bool(self._enabled)
                self._unlock_tokens.clear()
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
            self._totp_enabled = False
            self._totp_secret_b32 = ""
            self._totp_pending_secret = ""
            self._unlock_tokens.clear()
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
            if self._subkeys is None:
                raise RuntimeError("E2EE key is unavailable")
            key_id = str(self._subkeys["key_id"])
            conn = None
            try:
                self._replay_db_file.parent.mkdir(parents=True, exist_ok=True)
                # O_CREAT without O_TRUNC preserves existing state and applies
                # restrictive POSIX permissions from the moment of creation.
                fd = os.open(self._replay_db_file, os.O_CREAT | os.O_RDWR, 0o600)
                os.close(fd)
                conn = sqlite3.connect(self._replay_db_file, timeout=2.0)
                conn.execute("PRAGMA busy_timeout = 2000")
                try:
                    os.chmod(self._replay_db_file, 0o600)
                except OSError:
                    pass
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS e2ee_seen_request_ids ("
                    "key_id TEXT NOT NULL, request_id TEXT NOT NULL, seen_at REAL NOT NULL, "
                    "PRIMARY KEY(key_id, request_id))"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS e2ee_seen_request_ids_time "
                    "ON e2ee_seen_request_ids(seen_at)"
                )
                try:
                    os.chmod(self._replay_db_file, 0o600)
                except OSError:
                    pass
                conn.execute("BEGIN IMMEDIATE")
                cutoff = now - E2EE_REPLAY_RETENTION_SEC
                conn.execute("DELETE FROM e2ee_seen_request_ids WHERE seen_at < ?", (cutoff,))
                exists = conn.execute(
                    "SELECT 1 FROM e2ee_seen_request_ids WHERE key_id = ? AND request_id = ?",
                    (key_id, clean_id),
                ).fetchone()
                if exists is not None:
                    raise PermissionError("检测到重放的 E2EE 请求，已拦截")
                count = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM e2ee_seen_request_ids",
                    ).fetchone()[0]
                )
                if count >= E2EE_MAX_NONCE_CACHE:
                    raise PermissionError("E2EE replay cache is full; retry after the replay window expires")
                conn.execute(
                    "INSERT INTO e2ee_seen_request_ids(key_id, request_id, seen_at) VALUES (?, ?, ?)",
                    (key_id, clean_id, now),
                )
                conn.commit()
            except PermissionError:
                if conn is not None:
                    conn.rollback()
                raise
            except (sqlite3.Error, OSError) as exc:
                if conn is not None:
                    conn.rollback()
                raise E2EEReplayStoreError("E2EE replay storage is unavailable") from exc
            except Exception:
                if conn is not None:
                    conn.rollback()
                raise
            finally:
                if conn is not None:
                    conn.close()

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
