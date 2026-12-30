from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import json
import os
import sys
import tarfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from zhongling import relay as relay_mod
from zhongling import updater as updater_mod
from zhongling.ota_signing import (
    PRODUCTION_KEY_ID,
    PRODUCTION_PUBLIC_KEY_B64,
    PRODUCTION_PUBLIC_KEY_SHA256,
    canonical_ota_payload,
    signature_required,
    sign_ota_manifest,
    trusted_public_keys,
    verify_ota_signature,
)


def _load_publish_module():
    script_path = Path(__file__).resolve().parent.parent / "scripts" / "publish_release.py"
    spec = importlib.util.spec_from_file_location("publish_release_under_test", script_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_tar_gz(entries: list[tuple[str, bytes | None, int | None]]) -> bytes:
    """Create an in-memory .tar.gz archive.

    Each entry is (name, content_bytes_or_None, optional_tar_type).
    """
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data, ttype in entries:
            info = tarfile.TarInfo(name=name)
            if ttype is not None:
                info.type = ttype
                if ttype in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                    info.linkname = "/etc/passwd"
                info.size = 0
                tf.addfile(info)
            else:
                raw = data if data is not None else b""
                info.size = len(raw)
                tf.addfile(info, io.BytesIO(raw))
    return buf.getvalue()


def _setup_relay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cfg: dict[str, Any]) -> Path:
    cfg_path = tmp_path / "relay_server.json"
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    releases_dir = tmp_path / "releases"
    monkeypatch.setenv("ZHONGLING_RELAY_SERVER_CONFIG", str(cfg_path))
    monkeypatch.delenv("RELAY_MGMT_TOKEN", raising=False)
    monkeypatch.delenv("RELAY_BOOTSTRAP_URL", raising=False)
    monkeypatch.delenv("ZHONGLING_NODES", raising=False)
    monkeypatch.delenv("ZHONGLING_NODE_ID", raising=False)
    monkeypatch.delenv("ZHONGLING_ACCESS_PASSWORD", raising=False)
    monkeypatch.delenv("ZHONGLING_TUNNEL_SECRET", raising=False)
    monkeypatch.setattr(relay_mod, "RELEASES_DIR", releases_dir)
    relay_mod.relay_state.tunnels.clear()
    relay_mod.relay_state._load_config()
    return releases_dir


def _manifest_for(tar_bytes: bytes, *, version: str = "2026.12.29-1000", notes: str = "test build") -> dict[str, Any]:
    return {
        "version": version,
        "sha256": hashlib.sha256(tar_bytes).hexdigest(),
        "size": len(tar_bytes),
        "file_count": 2,
        "published_at": "2026-12-29T02:00:00Z",
        "notes": notes,
    }


def test_relay_requires_and_verifies_ed25519_release_signatures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from base64 import b64encode

    key = Ed25519PrivateKey.generate()
    public_bytes = key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    monkeypatch.setenv(
        "SWARMUNITY_OTA_TRUSTED_PUBLIC_KEYS_JSON",
        json.dumps({"release-test": b64encode(public_bytes).decode("ascii")}),
    )
    monkeypatch.setenv("SWARMUNITY_OTA_REQUIRE_SIGNATURE", "1")
    _setup_relay(
        tmp_path,
        monkeypatch,
        {
            "mgmt_token": "ota-mgmt-secret",
            "nodes": [{"node_id": "alice", "access_password": "pw", "tunnel_secret": "sec"}],
        },
    )
    client = TestClient(relay_mod.app)
    headers = {"Authorization": "Bearer ota-mgmt-secret"}
    tar_bytes = _make_tar_gz([("run.py", b"print('signed')\n", None)])
    manifest = _manifest_for(tar_bytes, version="2026.12.29-signed")
    manifest["signature"] = sign_ota_manifest(manifest, "release-test", key)

    accepted = client.put(
        "/internal/mgmt/release",
        headers=headers,
        files={"file": ("latest.tar.gz", tar_bytes, "application/gzip")},
        data={"manifest": json.dumps(manifest)},
    )
    assert accepted.status_code == 200, accepted.text
    latest = client.get(
        "/relay/release/latest",
        headers={"X-Zhongling-Node-Id": "alice", "X-Zhongling-Tunnel-Secret": "sec"},
    )
    assert latest.status_code == 200
    assert latest.json()["signature"]["key_id"] == "release-test"

    tampered = dict(manifest, notes="changed after signing")
    rejected = client.put(
        "/internal/mgmt/release",
        headers=headers,
        files={"file": ("latest.tar.gz", tar_bytes, "application/gzip")},
        data={"manifest": json.dumps(tampered)},
    )
    assert rejected.status_code == 400
    assert client.get("/internal/mgmt/release", headers=headers).json()["version"] == "2026.12.29-signed"


def test_publisher_signing_helper_uses_only_operator_supplied_private_key(tmp_path: Path) -> None:
    publisher = _load_publish_module()
    key = Ed25519PrivateKey.generate()
    key_path = tmp_path / "test-only-key.pem"
    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    manifest = {
        "version": "2026.12.29-signed",
        "sha256": "a" * 64,
        "size": 1024,
        "file_count": 5,
        "published_at": "2026-12-29T12:00:00Z",
        "notes": "test only",
    }
    signed = publisher._sign_release_manifest(manifest, str(key_path), "test-key")
    public_bytes = key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    assert verify_ota_signature(
        signed,
        public_keys={"test-key": public_bytes},
        require_signature=True,
    ) == signed["signature"]


def test_portal_relay_canonical_signature_payload_interop_vector() -> None:
    manifest = {
        "version": "2026.12.29",
        "sha256": "a" * 64,
        "size": 1234,
        "file_count": 3,
        "published_at": "2026-12-29T10:00:00Z",
        "notes": "interop",
    }
    expected = (
        '{"file_count":3,"notes":"interop","published_at":"2026-12-29T10:00:00Z",'
        f'"sha256":"{"a" * 64}","size":1234,"version":"2026.12.29"}}'
    )
    assert canonical_ota_payload(manifest) == expected.encode("utf-8")


def test_ota_builtin_production_public_key_anchor_and_rotation_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SWARMUNITY_OTA_TRUSTED_PUBLIC_KEYS_JSON", raising=False)
    monkeypatch.delenv("SWARMUNITY_OTA_REQUIRE_SIGNATURE", raising=False)
    assert signature_required() is False
    expected_pem = (
        "-----BEGIN PUBLIC KEY-----\n"
        "MCowBQYDK2VwAyEAZeIIU2jymBN5y6PVcYuLWEkq17tE0aFDwOjwaT8COnU=\n"
        "-----END PUBLIC KEY-----\n"
    )
    pem_key = serialization.load_pem_public_key(expected_pem.encode("ascii"))
    raw_key = pem_key.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    assert len(raw_key) == 32
    assert hashlib.sha256(raw_key).hexdigest() == PRODUCTION_PUBLIC_KEY_SHA256
    assert raw_key == base64.b64decode(PRODUCTION_PUBLIC_KEY_B64, validate=True)
    assert trusted_public_keys()[PRODUCTION_KEY_ID] == raw_key

    # Rotation adds a distinct key id while retaining this built-in anchor.
    rotated_raw = bytes(range(32))
    monkeypatch.setenv(
        "SWARMUNITY_OTA_TRUSTED_PUBLIC_KEYS_JSON",
        json.dumps({"ota-next-test": base64.b64encode(rotated_raw).decode("ascii")}),
    )
    keys = trusted_public_keys()
    assert keys[PRODUCTION_KEY_ID] == raw_key
    assert keys["ota-next-test"] == rotated_raw

    # Configuration cannot silently replace a compiled trust anchor under the same id.
    monkeypatch.setenv(
        "SWARMUNITY_OTA_TRUSTED_PUBLIC_KEYS_JSON",
        json.dumps({PRODUCTION_KEY_ID: base64.b64encode(b"\0" * 32).decode("ascii")}),
    )
    with pytest.raises(ValueError, match="conflicts with a built-in trust anchor"):
        trusted_public_keys()


def test_ota_production_interoperability_fixture_and_rejection_matrix(monkeypatch: pytest.MonkeyPatch) -> None:
    canonical = (
        b'{"file_count":0,"notes":"interop fixture only","published_at":"2026-12-29T00:00:00Z",'
        b'"sha256":"0000000000000000000000000000000000000000000000000000000000000000",'
        b'"size":0,"version":"ota-prod-2026-12-interop-fixture"}'
    )
    manifest = {
        "version": "ota-prod-2026-12-interop-fixture",
        "sha256": "0" * 64,
        "size": 0,
        "file_count": 0,
        "published_at": "2026-12-29T00:00:00Z",
        "notes": "interop fixture only",
        "signature": {
            "algorithm": "Ed25519",
            "key_id": "ota-prod-2026-12",
            "value": "UfbJMaRA5WV7MsWUnLuXZ70gwvgr4nOlcDYnucItie/wR5wxKiyId5SlgFiPrRm9mb00vjgHq/ZgYEpjUycADg==",
        },
    }
    assert canonical_ota_payload(manifest) == canonical
    assert hashlib.sha256(canonical).hexdigest() == "d459aca3cf88da3b41aabcfed2b9812e9db0e8cb117e33c9380a3944d9af851f"
    monkeypatch.delenv("SWARMUNITY_OTA_TRUSTED_PUBLIC_KEYS_JSON", raising=False)
    assert relay_mod.verify_ota_signature(manifest, require_signature=True) == manifest["signature"]
    assert updater_mod.verify_ota_signature(manifest, require_signature=True) == manifest["signature"]

    tampered = {**manifest, "notes": "tampered"}
    with pytest.raises(ValueError, match="signature verification failed"):
        relay_mod.verify_ota_signature(tampered, require_signature=True)
    unknown_key = {**manifest, "signature": {**manifest["signature"], "key_id": "unknown-prod-key"}}
    with pytest.raises(ValueError, match="not trusted"):
        verify_ota_signature(unknown_key, require_signature=True)
    bad_algorithm = {**manifest, "signature": {**manifest["signature"], "algorithm": "RSA"}}
    with pytest.raises(ValueError, match="metadata is invalid"):
        verify_ota_signature(bad_algorithm, require_signature=True)
    bad_signature = {**manifest, "signature": {**manifest["signature"], "value": "not-base64"}}
    with pytest.raises(ValueError, match="encoding is invalid|verification failed"):
        verify_ota_signature(bad_signature, require_signature=True)

    monkeypatch.setenv("SWARMUNITY_OTA_TRUSTED_PUBLIC_KEYS_JSON", '{"bad-key":"not-base64"}')
    with pytest.raises(ValueError, match="Invalid Base64 OTA public key"):
        verify_ota_signature(manifest, require_signature=True)
    monkeypatch.delenv("SWARMUNITY_OTA_TRUSTED_PUBLIC_KEYS_JSON", raising=False)
    unsigned = {key: value for key, value in manifest.items() if key != "signature"}
    monkeypatch.setenv("SWARMUNITY_OTA_REQUIRE_SIGNATURE", "0")
    assert verify_ota_signature(unsigned) is None
    monkeypatch.setenv("SWARMUNITY_OTA_REQUIRE_SIGNATURE", "1")
    with pytest.raises(ValueError, match="signature is required"):
        verify_ota_signature(unsigned)


def test_mgmt_release_auth_404_401_403(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Unconfigured mgmt_token -> 404 (never expose management plane)
    _setup_relay(
        tmp_path,
        monkeypatch,
        {"nodes": [{"node_id": "alice", "access_password": "pw", "tunnel_secret": "sec"}]},
    )
    client = TestClient(relay_mod.app)
    assert client.get("/internal/mgmt/release").status_code == 404
    assert client.put("/internal/mgmt/release", content=b"").status_code == 404

    # Configured mgmt_token -> 401 when missing/bad scheme, 403 when wrong token
    _setup_relay(
        tmp_path,
        monkeypatch,
        {
            "mgmt_token": "ota-mgmt-secret",
            "nodes": [{"node_id": "alice", "access_password": "pw", "tunnel_secret": "sec"}],
        },
    )
    assert client.get("/internal/mgmt/release").status_code == 401
    assert client.get("/internal/mgmt/release", headers={"Authorization": "Basic abc"}).status_code == 401
    assert client.get("/internal/mgmt/release", headers={"Authorization": "Bearer wrong"}).status_code == 403
    assert client.put("/internal/mgmt/release").status_code == 401
    assert client.put("/internal/mgmt/release", headers={"Authorization": "Bearer wrong"}).status_code == 403


def test_mgmt_release_put_atomic_replace_and_nodes_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    releases_dir = _setup_relay(
        tmp_path,
        monkeypatch,
        {
            "mgmt_token": "ota-mgmt-secret",
            "nodes": [{"node_id": "alice", "access_password": "pw", "tunnel_secret": "sec"}],
        },
    )
    client = TestClient(relay_mod.app)
    hdrs = {"Authorization": "Bearer ota-mgmt-secret"}

    # Before any release exists
    r0 = client.get("/internal/mgmt/release", headers=hdrs)
    assert r0.status_code == 200
    expected_empty = {
        "available": False,
        "version": "",
        "sha256": "",
        "size": 0,
        "published_at": "",
        "notes": "",
    }
    assert r0.json() == expected_empty

    n0 = client.get("/internal/mgmt/nodes", headers=hdrs)
    assert n0.status_code == 200
    n0_body = n0.json()
    assert n0_body["ok"] is True
    assert n0_body["configured_nodes"] == 1
    assert n0_body["release"] == expected_empty

    # Build a tar.gz containing binary bytes with \n, \r\n, \x00 to guarantee byte-exact multipart parsing
    tar_v1 = _make_tar_gz(
        [
            ("zhongling/version.py", b'__version__ = "2026.12.29-1000"\n', None),
            ("web/assets/bin.dat", b"\x00\x01\n\r\n\xff\xfe" * 256, None),
        ]
    )
    man_v1 = _manifest_for(tar_v1, version="2026.12.29-1000", notes="first release")

    r_put1 = client.put(
        "/internal/mgmt/release",
        headers=hdrs,
        files={"file": ("latest.tar.gz", tar_v1, "application/gzip")},
        data={"manifest": json.dumps(man_v1)},
    )
    assert r_put1.status_code == 200, r_put1.text
    put1_body = r_put1.json()
    assert put1_body["ok"] is True
    assert put1_body["release"] == {
        "available": True,
        "version": "2026.12.29-1000",
        "sha256": man_v1["sha256"],
        "size": len(tar_v1),
        "published_at": "2026-12-29T02:00:00Z",
        "notes": "first release",
    }

    # Verify files on disk and zero leftover temp files
    assert (releases_dir / "latest.tar.gz").read_bytes() == tar_v1
    assert sorted(p.name for p in releases_dir.iterdir()) == ["latest.tar.gz", "manifest.json"]

    # GET /internal/mgmt/release, GET /internal/mgmt/nodes, and /relay/release/latest all agree
    r1 = client.get("/internal/mgmt/release", headers=hdrs)
    assert r1.status_code == 200
    assert r1.json() == put1_body["release"]

    n1 = client.get("/internal/mgmt/nodes", headers=hdrs)
    assert n1.status_code == 200
    assert n1.json()["release"] == put1_body["release"]

    pub_latest = client.get(
        "/relay/release/latest",
        headers={"X-Zhongling-Node-Id": "alice", "X-Zhongling-Tunnel-Secret": "sec"},
    )
    assert pub_latest.status_code == 200
    assert pub_latest.json() == put1_body["release"]

    # Atomic replacement with v2
    tar_v2 = _make_tar_gz([("zhongling/version.py", b'__version__ = "2026.12.29-1100"\n', None)])
    man_v2 = _manifest_for(tar_v2, version="2026.12.29-1100", notes="second release")
    r_put2 = client.put(
        "/internal/mgmt/release",
        headers=hdrs,
        files={"file": ("latest.tar.gz", tar_v2, "application/gzip")},
        data={"manifest": json.dumps(man_v2)},
    )
    assert r_put2.status_code == 200
    assert r_put2.json()["release"]["version"] == "2026.12.29-1100"
    assert r_put2.json()["release"]["sha256"] == man_v2["sha256"]
    assert (releases_dir / "latest.tar.gz").read_bytes() == tar_v2
    assert sorted(p.name for p in releases_dir.iterdir()) == ["latest.tar.gz", "manifest.json"]


def test_mgmt_release_put_validation_rejects_bad_inputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _setup_relay(tmp_path, monkeypatch, {"mgmt_token": "ota-mgmt-secret", "nodes": []})
    client = TestClient(relay_mod.app)
    hdrs = {"Authorization": "Bearer ota-mgmt-secret"}

    valid_tar = _make_tar_gz([("zhongling/a.py", b"print(1)\n", None)])
    valid_man = _manifest_for(valid_tar)

    # 1. Wrong Content-Type
    r = client.put("/internal/mgmt/release", headers={**hdrs, "Content-Type": "application/json"}, content=b"{}")
    assert r.status_code == 400

    # 2. Empty file
    r = client.put(
        "/internal/mgmt/release",
        headers=hdrs,
        files={"file": ("latest.tar.gz", b"", "application/gzip")},
        data={"manifest": json.dumps(valid_man)},
    )
    assert r.status_code == 400

    # 3. SHA-256 mismatch
    bad_sha_man = dict(valid_man, sha256="0" * 64)
    r = client.put(
        "/internal/mgmt/release",
        headers=hdrs,
        files={"file": ("latest.tar.gz", valid_tar, "application/gzip")},
        data={"manifest": json.dumps(bad_sha_man)},
    )
    assert r.status_code == 400
    assert "sha256" in r.json()["detail"].lower()

    # 4. Uppercase / invalid sha256 format
    upper_sha_man = dict(valid_man, sha256=valid_man["sha256"].upper())
    r = client.put(
        "/internal/mgmt/release",
        headers=hdrs,
        files={"file": ("latest.tar.gz", valid_tar, "application/gzip")},
        data={"manifest": json.dumps(upper_sha_man)},
    )
    assert r.status_code == 400

    # 5. Missing required version / published_at
    for missing_field in ("version", "published_at"):
        m = dict(valid_man)
        m[missing_field] = ""
        r = client.put(
            "/internal/mgmt/release",
            headers=hdrs,
            files={"file": ("latest.tar.gz", valid_tar, "application/gzip")},
            data={"manifest": json.dumps(m)},
        )
        assert r.status_code == 400

    # 6. Non-gzip corrupt bytes (even with matching sha256)
    corrupt = b"not a gzip archive at all"
    r = client.put(
        "/internal/mgmt/release",
        headers=hdrs,
        files={"file": ("latest.tar.gz", corrupt, "application/gzip")},
        data={"manifest": json.dumps(_manifest_for(corrupt))},
    )
    assert r.status_code == 400

    # 7. Path traversal, absolute path, Windows drive path, symlink, and empty tar
    unsafe_archives = [
        _make_tar_gz([("../escape.py", b"bad", None)]),
        _make_tar_gz([("zhongling/../../escape.py", b"bad", None)]),
        _make_tar_gz([("/etc/passwd", b"bad", None)]),
        _make_tar_gz([("C:/Windows/win.ini", b"bad", None)]),
        _make_tar_gz([("zhongling/sym", None, tarfile.SYMTYPE)]),
        _make_tar_gz([]),
    ]
    for bad_tar in unsafe_archives:
        r = client.put(
            "/internal/mgmt/release",
            headers=hdrs,
            files={"file": ("latest.tar.gz", bad_tar, "application/gzip")},
            data={"manifest": json.dumps(_manifest_for(bad_tar))},
        )
        assert r.status_code == 400

    # 8. Oversize cap (413)
    monkeypatch.setattr(relay_mod, "MAX_OTA_BUNDLE_BYTES", 64)
    r = client.put(
        "/internal/mgmt/release",
        headers=hdrs,
        files={"file": ("latest.tar.gz", valid_tar, "application/gzip")},
        data={"manifest": json.dumps(valid_man)},
    )
    assert r.status_code == 413


def test_mgmt_release_put_oserror_cleans_tmp_and_preserves_existing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    releases_dir = _setup_relay(tmp_path, monkeypatch, {"mgmt_token": "ota-mgmt-secret", "nodes": []})
    client = TestClient(relay_mod.app)
    hdrs = {"Authorization": "Bearer ota-mgmt-secret"}

    # Seed valid v1 first
    tar_v1 = _make_tar_gz([("zhongling/a.py", b"v1\n", None)])
    man_v1 = _manifest_for(tar_v1, version="2026.12.29-1000")
    assert client.put(
        "/internal/mgmt/release",
        headers=hdrs,
        files={"file": ("latest.tar.gz", tar_v1, "application/gzip")},
        data={"manifest": json.dumps(man_v1)},
    ).status_code == 200

    # Force os.replace to fail with PermissionError on v2 upload
    def _boom(_src, _dst):
        raise PermissionError("Permission denied")

    monkeypatch.setattr(os, "replace", _boom)

    tar_v2 = _make_tar_gz([("zhongling/a.py", b"v2\n", None)])
    man_v2 = _manifest_for(tar_v2, version="2026.12.29-1100")
    r = client.put(
        "/internal/mgmt/release",
        headers=hdrs,
        files={"file": ("latest.tar.gz", tar_v2, "application/gzip")},
        data={"manifest": json.dumps(man_v2)},
    )
    assert r.status_code == 500
    assert "RELEASES_DIR" in r.json()["detail"]

    # Temp files cleaned up and v1 intact
    assert sorted(p.name for p in releases_dir.iterdir()) == ["latest.tar.gz", "manifest.json"]
    assert (releases_dir / "latest.tar.gz").read_bytes() == tar_v1
    assert client.get("/internal/mgmt/release", headers=hdrs).json()["version"] == "2026.12.29-1000"


def test_publish_release_portal_mode_and_table_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    pub = _load_publish_module()
    tar_bytes = _make_tar_gz([("zhongling/x.py", b"print('ok')\n", None)])
    manifest = _manifest_for(tar_bytes, version="2026.12.29-1200", notes="portal test")

    captured: dict[str, Any] = {}

    class _FakeResp:
        status_code = 200
        text = "ok"

        def json(self) -> dict[str, Any]:
            return {
                "ok": True,
                "release": {
                    "version": manifest["version"],
                    "sha256": manifest["sha256"],
                    "size": len(tar_bytes),
                },
                "relays": [
                    {"relay_id": "r1", "ok": True, "version": manifest["version"], "elapsed_ms": 142, "error": ""},
                    {"relay_id": "r2", "ok": False, "version": "", "elapsed_ms": 5002, "error": "timeout"},
                ],
            }

    class _FakeClient:
        def __init__(self, **kwargs):
            captured["client_kwargs"] = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url: str, headers: dict[str, str], content: bytes):
            captured["url"] = url
            captured["headers"] = headers
            captured["content"] = content
            return _FakeResp()

    monkeypatch.setattr(httpx, "Client", _FakeClient)

    res = pub._publish_to_portal(
        tar_bytes,
        manifest,
        portal_url="https://portal.example.com/",
        portal_token="tok-123",
        sync_relays=True,
    )
    assert res["ok"] is True
    assert captured["url"] == "https://portal.example.com/api/admin/ota/publish"
    assert captured["headers"]["Authorization"] == "Bearer tok-123"
    assert captured["client_kwargs"]["trust_env"] is False

    # Parse multipart payload with relay's own parser to verify end-to-end wire compatibility
    parsed = relay_mod._parse_multipart_form_bytes(captured["headers"]["Content-Type"], captured["content"])
    assert parsed["file"] == tar_bytes
    assert json.loads(parsed["manifest"].decode("utf-8")) == manifest
    assert parsed["sync_relays"] == b"1"

    out = capsys.readouterr().out
    assert "r1" in out and "OK" in out and "142" in out
    assert "r2" in out and "FAIL" in out and "timeout" in out


def test_publish_release_main_portal_vs_direct_ssh_and_sync_relay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    pub = _load_publish_module()
    tar_bytes = _make_tar_gz([("zhongling/x.py", b"x = 1\n", None)])
    manifest = _manifest_for(tar_bytes, version="2026.12.29-1300", notes="cli test")

    monkeypatch.setattr(pub, "ROOT", tmp_path)
    monkeypatch.setattr(pub, "_compile_check", lambda: None)
    monkeypatch.setattr(pub, "_pack_bundle", lambda ver, notes: (tar_bytes, dict(manifest, version=ver, notes=notes)))
    monkeypatch.delenv("SWARMUNITY_PORTAL_URL", raising=False)
    monkeypatch.delenv("SWARMUNITY_OTA_TOKEN", raising=False)

    base_cfg = {
        "portal_url": "https://portal.example.com",
        "portal_token": "cfg-token",
        "targets": [
            {"name": "r1", "host": "10.0.0.1", "user": "root", "releases_dir": "/opt/zhongling/releases"},
        ],
    }
    monkeypatch.setattr(pub, "_load_publish_config", lambda: dict(base_cfg))

    calls: list[tuple[str, dict[str, Any]]] = []

    def _fake_portal(tb, man, **kw):
        calls.append(("portal", {"version": man["version"], **kw}))
        return {"ok": True}

    def _fake_ssh(tb, man, **kw):
        calls.append(("ssh", {"version": man["version"], **kw}))

    def _fake_sync_relay(**kw):
        calls.append(("sync_relay", kw))

    monkeypatch.setattr(pub, "_publish_to_portal", _fake_portal)
    monkeypatch.setattr(pub, "_upload_to_vps", _fake_ssh)
    monkeypatch.setattr(pub, "_sync_relay_files_only", _fake_sync_relay)

    # Case 1: Portal mode with env token override + --no-sync-relays + --sync-relay (decoupled)
    monkeypatch.setenv("SWARMUNITY_OTA_TOKEN", "env-override-token")
    monkeypatch.setattr(
        sys,
        "argv",
        ["publish_release.py", "--version", "2026.12.29-1301", "--no-sync-relays", "--sync-relay"],
    )
    pub.main()
    assert [c[0] for c in calls] == ["sync_relay", "portal"]
    assert calls[0][1]["host"] == "10.0.0.1"
    assert calls[1][1]["portal_url"] == "https://portal.example.com"
    assert calls[1][1]["portal_token"] == "env-override-token"
    assert calls[1][1]["sync_relays"] is False
    local_info = json.loads((tmp_path / "release_info.json").read_text(encoding="utf-8"))
    assert local_info["version"] == "2026.12.29-1301"

    # Case 2: --direct-ssh forces legacy SSH direct upload even when portal_url is configured
    calls.clear()
    monkeypatch.setattr(sys, "argv", ["publish_release.py", "--version", "2026.12.29-1302", "--direct-ssh"])
    pub.main()
    assert [c[0] for c in calls] == ["ssh"]
    assert calls[0][1]["host"] == "10.0.0.1"

    # Case 3: No portal_url in config -> falls back to SSH direct upload automatically
    calls.clear()
    monkeypatch.setattr(
        pub,
        "_load_publish_config",
        lambda: {"targets": [{"name": "r1", "host": "10.0.0.1", "user": "root"}]},
    )
    monkeypatch.setattr(sys, "argv", ["publish_release.py", "--version", "2026.12.29-1303"])
    pub.main()
    assert [c[0] for c in calls] == ["ssh"]
    assert calls[0][1]["host"] == "10.0.0.1"


def test_publish_release_ssh_scripts_chown_releases_dir_for_zhongling_user():
    script_text = (Path(__file__).resolve().parent.parent / "scripts" / "publish_release.py").read_text(encoding="utf-8")
    assert "chown -R zhongling:zhongling {releases_dir}" in script_text
    assert '"zhongling/ota_signing.py"' in script_text


def test_ota_signing_module_defers_cryptography_import_until_verify(monkeypatch: pytest.MonkeyPatch):
    import builtins
    import importlib

    real_import = builtins.__import__

    def _block_cryptography(name, *args, **kwargs):
        if name == "cryptography" or name.startswith("cryptography."):
            raise ImportError("simulated missing cryptography")
        return real_import(name, *args, **kwargs)

    for key in list(sys.modules):
        if key == "cryptography" or key.startswith("cryptography."):
            monkeypatch.delitem(sys.modules, key, raising=False)
    monkeypatch.setattr(builtins, "__import__", _block_cryptography)

    import zhongling.ota_signing as ota_mod

    reloaded = importlib.reload(ota_mod)
    assert reloaded.verify_ota_signature({"version": "1.0"}, require_signature=False) is None
    with pytest.raises(RuntimeError, match="cryptography"):
        reloaded.verify_ota_signature(
            {
                "version": "1.0",
                "sha256": "0" * 64,
                "size": 1,
                "file_count": 1,
                "published_at": "2026-12-30T00:00:00Z",
                "notes": "",
                "signature": {
                    "algorithm": "Ed25519",
                    "key_id": reloaded.PRODUCTION_KEY_ID,
                    "value": "AAAA",
                },
            },
            require_signature=True,
        )
