"""Isolated replay-state persistence, admission concurrency and storage failures."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient

from zhongling import e2ee, ui_server


def _manager(tmp_path: Path) -> e2ee.E2EEManager:
    mgr = e2ee.E2EEManager(tmp_path / "e2ee.json")
    mgr.configure(passphrase="isolated-replay-state-test", iterations=100_000)
    return mgr


def test_replay_retains_future_timestamp_for_entire_acceptance_window(tmp_path, monkeypatch):
    mgr = _manager(tmp_path)
    clock = [2_000_000_000.0]
    monkeypatch.setattr(e2ee.time, "time", lambda: clock[0])
    ts = int(clock[0]) + e2ee.E2EE_MAX_CLOCK_SKEW_SEC
    mgr._check_and_record_req_id("ahead", ts)
    clock[0] += 181
    restarted = e2ee.E2EEManager(mgr._config_file)
    with pytest.raises(PermissionError, match="重放"):
        restarted._check_and_record_req_id("ahead", ts)
    clock[0] += 59  # Still admissible at the exact timestamp-skew boundary.
    with pytest.raises(PermissionError, match="重放"):
        restarted._check_and_record_req_id("ahead", ts)
    clock[0] += 1
    with pytest.raises(PermissionError, match="时间戳"):
        restarted._check_and_record_req_id("ahead", ts)


def test_replay_old_schema_cleanup_global_capacity_and_key_rotation(tmp_path, monkeypatch):
    mgr = _manager(tmp_path)
    now = int(time.time())
    # This is the schema written by the previous PR head: upgrade without DROP.
    with sqlite3.connect(mgr._replay_db_file) as conn:
        conn.execute(
            "CREATE TABLE e2ee_seen_request_ids (key_id TEXT NOT NULL, "
            "request_id TEXT NOT NULL, seen_at REAL NOT NULL, PRIMARY KEY(key_id, request_id))"
        )
        conn.execute(
            "INSERT INTO e2ee_seen_request_ids VALUES (?, ?, ?)",
            (mgr.get_public_status()["key_id"], "before-upgrade", now),
        )
    monkeypatch.setattr(e2ee, "E2EE_MAX_NONCE_CACHE", 2)
    with pytest.raises(PermissionError, match="重放"):
        mgr._check_and_record_req_id("before-upgrade", now)
    mgr._check_and_record_req_id("second", now)
    mgr.configure(passphrase="rotated-isolated-replay-test", iterations=100_000)
    # Rotating the key must not create another independent storage budget.
    with pytest.raises(PermissionError, match="full"):
        mgr._check_and_record_req_id("third", now)
    with sqlite3.connect(mgr._replay_db_file) as conn:
        conn.execute("UPDATE e2ee_seen_request_ids SET seen_at = ?", (now - 241,))
    mgr._check_and_record_req_id("after-cleanup", now)
    with sqlite3.connect(mgr._replay_db_file) as conn:
        assert conn.execute("SELECT COUNT(*) FROM e2ee_seen_request_ids").fetchone()[0] == 1


@pytest.mark.parametrize("duplicate", [True, False], ids=["duplicate", "global-capacity"])
def test_replay_multi_process_admission_is_atomic(tmp_path, duplicate):
    mgr = _manager(tmp_path)
    gate = tmp_path / "start"
    code = """
import pathlib, sys, time
from zhongling import e2ee
e2ee.E2EE_MAX_NONCE_CACHE = 2
E2EEManager = e2ee.E2EEManager
m = E2EEManager(pathlib.Path(sys.argv[1]))
gate = pathlib.Path(sys.argv[2])
deadline = time.monotonic() + 10
while not gate.exists():
    if time.monotonic() > deadline: raise SystemExit('gate timeout')
    time.sleep(0.01)
try:
    m._check_and_record_req_id(sys.argv[3], int(time.time()))
    print('accepted')
except PermissionError:
    print('replayed')
"""
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", code, str(mgr._config_file), str(gate),
             "same-request" if duplicate else f"request-{idx}"],
            cwd=Path(__file__).resolve().parents[1],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, creationflags=flags,
        )
        for idx in range(4)
    ]
    try:
        gate.touch()
        results = [p.communicate(timeout=20) for p in processes]
        assert all(p.returncode == 0 for p in processes), results
        expected = ["accepted", "replayed", "replayed", "replayed"] if duplicate else [
            "accepted", "accepted", "replayed", "replayed",
        ]
        assert sorted(out.strip() for out, _ in results) == expected
    finally:
        for p in processes:
            if p.poll() is None:
                p.kill()
                p.wait()


def test_replay_database_busy_and_corrupt_fail_closed(tmp_path, monkeypatch):
    mgr = _manager(tmp_path)
    mgr._check_and_record_req_id("seed", int(time.time()))
    conn = sqlite3.connect(mgr._replay_db_file)
    try:
        conn.execute("BEGIN IMMEDIATE")
        with pytest.raises(e2ee.E2EEReplayStoreError, match="unavailable"):
            e2ee.E2EEManager(mgr._config_file)._check_and_record_req_id("blocked", int(time.time()))
    finally:
        conn.rollback()
        conn.close()
    # Failed admissions were not accidentally recorded as successful.
    mgr._check_and_record_req_id("blocked", int(time.time()))
    mgr._replay_db_file.write_bytes(b"not-a-sqlite-database")
    monkeypatch.setattr(ui_server, "e2ee_mgr", mgr)
    raw = json.loads(mgr._config_file.read_text(encoding="utf-8"))
    key = e2ee.derive_subkeys(base64.b64decode(raw["master_key_b64"]))["c2s"]
    packet = e2ee.encrypt_packet(
        key, e2ee.pack_inner_frame(
            {"id": "never-dispatched", "ts": int(time.time()), "method": "GET", "path": "/api/language"}
        ), aad=b"swarmunity-e2ee-v1:c2s",
    )
    response = TestClient(ui_server.app).post("/api/e2ee/rpc", content=packet)
    assert response.status_code == 503
    assert response.json()["detail"] == "E2EE replay storage is unavailable"


def test_replay_storage_reuses_pages_after_expiry(tmp_path, monkeypatch):
    mgr = _manager(tmp_path)
    monkeypatch.setattr(e2ee, "E2EE_MAX_NONCE_CACHE", 16)
    clock = [2_000_000_000.0]
    monkeypatch.setattr(e2ee.time, "time", lambda: clock[0])
    page_counts = []
    for cycle in range(8):
        for idx in range(16):
            mgr._check_and_record_req_id(f"request-{cycle:04d}-{idx:04d}", int(clock[0]))
        with sqlite3.connect(mgr._replay_db_file) as conn:
            assert conn.execute("SELECT COUNT(*) FROM e2ee_seen_request_ids").fetchone()[0] == 16
            page_counts.append(conn.execute("PRAGMA page_count").fetchone()[0])
        clock[0] += e2ee.E2EE_REPLAY_RETENTION_SEC + 1
    assert len(set(page_counts)) == 1
