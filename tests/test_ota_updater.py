"""Unit tests for Zhongling OTA self-updater (`zhongling.updater`)."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest

from zhongling.updater import (
    extract_and_validate_bundle,
    read_local_release_info,
    swap_extracted_bundle,
)


def _make_tar_gz(files: dict[str, bytes]) -> tuple[bytes, str]:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in files.items():
            ti = tarfile.TarInfo(name=name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    raw = buf.getvalue()
    return raw, hashlib.sha256(raw).hexdigest()


def test_rejects_sha256_mismatch(tmp_path: Path):
    raw, _ = _make_tar_gz({
        "zhongling/ui_server.py": b"x = 1\n",
        "web/index.html": b"<html>ok</html>",
    })
    with pytest.raises(ValueError, match="SHA-256"):
        extract_and_validate_bundle(raw, "0" * 64, tmp_path / "stage")


def test_rejects_forbidden_data_and_traversal(tmp_path: Path):
    raw1, sha1 = _make_tar_gz({
        "zhongling/ui_server.py": b"x = 1\n",
        "web/index.html": b"<html>ok</html>",
        "data/managed_sessions.json": b"{}",
    })
    with pytest.raises(ValueError, match="安全拦截"):
        extract_and_validate_bundle(raw1, sha1, tmp_path / "stage1")

    raw2, sha2 = _make_tar_gz({
        "zhongling/ui_server.py": b"x = 1\n",
        "web/index.html": b"<html>ok</html>",
        "relay.json": b"{}",
    })
    with pytest.raises(ValueError, match="安全拦截"):
        extract_and_validate_bundle(raw2, sha2, tmp_path / "stage2")

    raw3, sha3 = _make_tar_gz({
        "zhongling/ui_server.py": b"x = 1\n",
        "web/index.html": b"<html>ok</html>",
        "../outside.txt": b"boom",
    })
    with pytest.raises(ValueError, match="安全拦截"):
        extract_and_validate_bundle(raw3, sha3, tmp_path / "stage3")


def test_rejects_python_syntax_error(tmp_path: Path):
    raw, sha = _make_tar_gz({
        "zhongling/ui_server.py": b"def broken(:\n    pass\n",
        "web/index.html": b"<html>ok</html>",
    })
    with pytest.raises(RuntimeError, match="语法预检失败"):
        extract_and_validate_bundle(raw, sha, tmp_path / "stage")


def test_swap_preserves_data_and_detects_frontend_vs_backend_change(tmp_path: Path):
    target = tmp_path / "node"
    (target / "zhongling").mkdir(parents=True)
    (target / "web" / "dist").mkdir(parents=True)
    (target / "data" / "brand_assets").mkdir(parents=True)

    (target / "zhongling" / "ui_server.py").write_text("VER = 1\n", encoding="utf-8")
    (target / "web" / "index.html").write_text("<html>v1</html>", encoding="utf-8")
    (target / "web" / "dist" / "old.js").write_text("old", encoding="utf-8")
    (target / "run.py").write_text("RUN = 1\n", encoding="utf-8")
    (target / "data" / "managed_sessions.json").write_text('{"keep": true}', encoding="utf-8")
    (target / "relay.json").write_text('{"node_id": "remote-node"}', encoding="utf-8")

    # 1. Frontend-only update -> backend_changed must be False
    raw1, sha1 = _make_tar_gz({
        "zhongling/ui_server.py": b"VER = 1\n",
        "web/index.html": b"<html>v2</html>",
        "web/dist/new.js": b"new",
        "run.py": b"RUN = 1\n",
    })
    stage1 = extract_and_validate_bundle(raw1, sha1, tmp_path / "stage1")
    res1 = swap_extracted_bundle(
        staging_dir=stage1,
        target_dir=target,
        backup_root=target / "data" / "update_backup",
        manifest={"version": "2026.12.20-1400", "notes": "fe only"},
        bundle_sha256=sha1,
        install_requirements=False,
    )
    assert res1["backend_changed"] is False
    assert (target / "web" / "index.html").read_text(encoding="utf-8") == "<html>v2</html>"
    assert not (target / "web" / "dist" / "old.js").exists()
    assert (target / "web" / "dist" / "new.js").exists()
    # User data & relay.json completely untouched!
    assert json.loads((target / "data" / "managed_sessions.json").read_text(encoding="utf-8")) == {"keep": True}
    assert json.loads((target / "relay.json").read_text(encoding="utf-8")) == {"node_id": "remote-node"}
    assert read_local_release_info(target)["version"] == "2026.12.20-1400"

    # 2. Backend update -> backend_changed must be True
    raw2, sha2 = _make_tar_gz({
        "zhongling/ui_server.py": b"VER = 2\n",
        "web/index.html": b"<html>v3</html>",
        "web/dist/v3.js": b"v3",
        "run.py": b"RUN = 1\n",
    })
    stage2 = extract_and_validate_bundle(raw2, sha2, tmp_path / "stage2")
    res2 = swap_extracted_bundle(
        staging_dir=stage2,
        target_dir=target,
        backup_root=target / "data" / "update_backup",
        manifest={"version": "2026.12.20-1405", "notes": "be + fe"},
        bundle_sha256=sha2,
        install_requirements=False,
    )
    assert res2["backend_changed"] is True
    assert (target / "zhongling" / "ui_server.py").read_text(encoding="utf-8") == "VER = 2\n"
    assert read_local_release_info(target)["version"] == "2026.12.20-1405"
