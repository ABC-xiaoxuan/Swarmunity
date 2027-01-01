from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import time

import pytest

from zhongling.a2a import A2AManager, MAX_STORED_MESSAGES
from zhongling.assistant_session import ASSISTANT_CAP_VERSION, _CAPABILITY_DELTAS


def _iso_days_ago(days: float) -> str:
    dt = datetime.now(timezone.utc) - timedelta(days=days)
    return dt.isoformat().replace("+00:00", "Z")


def _make_msg(
    msg_id: str,
    thread_id: str,
    *,
    peer: str = "alice",
    direction: str = "in",
    read: bool = True,
    local_status: str = "received",
    days_ago: float = 0.5,
    draft: dict | None = None,
) -> dict:
    ts = _iso_days_ago(days_ago)
    return {
        "id": msg_id,
        "direction": direction,
        "contact_key": peer,
        "received_at": ts,
        "read": read,
        "local_status": local_status,
        "summary": f"summary {msg_id}",
        "body": f"body {msg_id}",
        "draft": draft,
        "envelope": {
            "proto": "sap/1",
            "id": msg_id,
            "thread_id": thread_id,
            "from": f"{peer}@smucloud.com" if direction == "in" else "me@smucloud.com",
            "to": "me@smucloud.com" if direction == "in" else f"{peer}@smucloud.com",
            "ts": ts,
            "kind": "request",
            "summary": f"summary {msg_id}",
            "body": f"body {msg_id}",
        },
    }


def _seed_att(mgr: A2AManager, msg_id: str, filename: str = "doc.pdf", size: int = 2048) -> Path:
    d = mgr._attachments_dir / msg_id
    d.mkdir(parents=True, exist_ok=True)
    fp = d / f"att_1_{filename}"
    fp.write_bytes(b"x" * size)
    return fp


def _make_mgr(tmp_path: Path) -> A2AManager:
    return A2AManager(
        store_path=tmp_path / "a2a_mail.json",
        relay_cfg_fn=lambda: {"relay_url": "https://r1.smucloud.com", "node_id": "me", "secret": "sec"},
        enable_bg_sync=False,
    )


def test_storage_stats_and_orphan_detection(tmp_path: Path):
    mgr = _make_mgr(tmp_path)
    mgr._messages = [
        _make_msg("msg_1", "thr_1", read=True, days_ago=10),
        _make_msg("msg_2", "thr_1", read=False, days_ago=1),
        _make_msg("msg_3", "thr_2", read=True, local_status="policy_held", days_ago=40),
    ]
    mgr._activity_log = [{"id": "a1", "ts": _iso_days_ago(1), "action": "received"}]
    mgr._save_disk_locked()

    _seed_att(mgr, "msg_1", "a.png", 1000)
    _seed_att(mgr, "msg_orphan_old", "ghost.zip", 4096)
    staged = mgr._attachments_dir / "_staged" / "stg_1_tmp.bin"
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_bytes(b"y" * 512)

    st = mgr.get_storage_stats()
    assert st["message_count"] == 3
    assert st["thread_count"] == 2
    assert st["unread_count"] == 1
    assert st["protected_count"] == 2  # unread msg_2 + policy_held msg_3
    assert st["activity_count"] == 1
    assert st["attachment_files"] == 2
    assert st["attachment_bytes"] == 5096
    assert st["orphan_attachment_files"] == 1
    assert st["orphan_attachment_bytes"] == 4096
    assert st["staged_files"] == 1
    assert st["staged_bytes"] == 512

    # Dry run orphans_only must not delete
    dry = mgr.cleanup_mail(mode="orphans_only", dry_run=True)
    assert dry["dry_run"] is True
    assert dry["freed_files"] == 1
    assert dry["freed_bytes"] == 4096
    assert (mgr._attachments_dir / "msg_orphan_old").exists()

    # Real orphans_only removes orphan dir, keeps fresh staged & referenced msg_1
    res = mgr.cleanup_mail(mode="orphans_only", dry_run=False)
    assert res["freed_files"] == 1
    assert res["freed_bytes"] == 4096
    assert not (mgr._attachments_dir / "msg_orphan_old").exists()
    assert (mgr._attachments_dir / "msg_1").exists()
    assert staged.exists()


def test_delete_message_and_thread_removes_attachments(tmp_path: Path):
    mgr = _make_mgr(tmp_path)
    mgr._messages = [
        _make_msg("msg_a", "thr_x", days_ago=1),
        _make_msg("msg_b", "thr_x", days_ago=1),
        _make_msg("msg_c", "thr_y", days_ago=1),
    ]
    mgr._save_disk_locked()
    _seed_att(mgr, "msg_a", "a.bin", 1024)
    _seed_att(mgr, "msg_b", "b.bin", 2048)
    _seed_att(mgr, "msg_c", "c.bin", 4096)

    r1 = mgr.delete_message("msg_a")
    assert r1["deleted_messages"] == 1
    assert r1["freed_bytes"] == 1024
    assert not (mgr._attachments_dir / "msg_a").exists()
    assert (mgr._attachments_dir / "msg_b").exists()

    with pytest.raises(KeyError):
        mgr.delete_message("msg_a")

    r2 = mgr.delete_thread("thr_x")
    assert r2["deleted_messages"] == 1
    assert r2["freed_bytes"] == 2048
    assert not (mgr._attachments_dir / "msg_b").exists()
    assert (mgr._attachments_dir / "msg_c").exists()

    with pytest.raises(KeyError):
        mgr.delete_thread("thr_x")


def test_cleanup_old_read_protects_unread_policy_held_and_drafts(tmp_path: Path):
    mgr = _make_mgr(tmp_path)
    mgr._messages = [
        _make_msg("m_old_read", "t1", peer="alice", read=True, days_ago=45),
        _make_msg("m_old_bob", "t2", peer="bob", read=True, days_ago=45),
        _make_msg("m_old_unread", "t3", peer="alice", read=False, days_ago=45),
        _make_msg("m_old_held", "t4", peer="alice", read=True, local_status="policy_held", days_ago=45),
        _make_msg("m_old_draft", "t5", peer="alice", read=True, draft={"body": "hi"}, days_ago=45),
        _make_msg("m_recent_read", "t6", peer="alice", read=True, days_ago=5),
    ]
    mgr._save_disk_locked()
    for m in mgr._messages:
        _seed_att(mgr, m["id"], "f.bin", 500)

    # Peer-scoped dry run
    dry = mgr.cleanup_mail(mode="old_read", older_than_days=30, peer="alice@smucloud.com", dry_run=True)
    assert dry["deleted_messages"] == 1
    assert dry["skipped_protected"] == 3
    assert len(mgr._messages) == 6

    # Execute full old_read (>30 days)
    res = mgr.cleanup_mail(mode="old_read", older_than_days=30, dry_run=False)
    assert res["deleted_messages"] == 2
    assert res["deleted_threads"] == 2
    assert res["skipped_protected"] == 3
    assert res["freed_bytes"] == 1000
    remaining_ids = {m["id"] for m in mgr._messages}
    assert remaining_ids == {"m_old_unread", "m_old_held", "m_old_draft", "m_recent_read"}
    assert not (mgr._attachments_dir / "m_old_read").exists()
    assert not (mgr._attachments_dir / "m_old_bob").exists()
    assert (mgr._attachments_dir / "m_old_unread").exists()


def test_cleanup_attachments_only_and_activity_log(tmp_path: Path):
    mgr = _make_mgr(tmp_path)
    mgr._messages = [
        _make_msg("m1", "t1", days_ago=20),
        _make_msg("m2", "t2", days_ago=2),
    ]
    mgr._activity_log = [{"id": "a1"}, {"id": "a2"}]
    mgr._save_disk_locked()
    _seed_att(mgr, "m1", "old.pdf", 3000)
    _seed_att(mgr, "m2", "new.pdf", 2000)

    # Clean attachments older than 10 days only
    r1 = mgr.cleanup_mail(mode="attachments_only", older_than_days=10)
    assert r1["freed_files"] == 1
    assert r1["freed_bytes"] == 3000
    assert len(mgr._messages) == 2
    assert not (mgr._attachments_dir / "m1").exists()
    assert (mgr._attachments_dir / "m2").exists()

    # Clean all remaining cached attachments
    r2 = mgr.cleanup_mail(mode="attachments_only")
    assert r2["freed_files"] == 1
    assert r2["freed_bytes"] == 2000
    assert len(mgr._messages) == 2
    assert not (mgr._attachments_dir / "m2").exists()

    # Clear activity log
    r3 = mgr.cleanup_mail(mode="activity_log")
    assert r3["deleted_activity"] >= 2
    assert mgr._activity_log == []


def test_retention_persistence_and_auto_cleanup(tmp_path: Path):
    mgr = _make_mgr(tmp_path)
    ret = mgr.update_retention(auto_cleanup_days=14, attachment_retention_days=7)
    assert ret["retention"]["auto_cleanup_days"] == 14
    assert ret["retention"]["attachment_retention_days"] == 7

    with pytest.raises(ValueError):
        mgr.update_retention(auto_cleanup_days=-1)

    # Reload from disk verifies persistence
    mgr2 = _make_mgr(tmp_path)
    assert mgr2.get_storage_stats()["retention"]["auto_cleanup_days"] == 14
    assert mgr2.get_storage_stats()["retention"]["attachment_retention_days"] == 7

    mgr2._messages = [
        _make_msg("m_20d", "t1", read=True, days_ago=20),
        _make_msg("m_10d", "t2", read=True, days_ago=10),
        _make_msg("m_2d", "t3", read=True, days_ago=2),
    ]
    mgr2._save_disk_locked()
    _seed_att(mgr2, "m_20d", "a.bin", 1000)
    _seed_att(mgr2, "m_10d", "b.bin", 2000)
    _seed_att(mgr2, "m_2d", "c.bin", 3000)
    stale_staged = mgr2._attachments_dir / "_staged" / "stg_old.bin"
    stale_staged.parent.mkdir(parents=True, exist_ok=True)
    stale_staged.write_bytes(b"z" * 400)
    old_mtime = time.time() - 48 * 3600
    os.utime(stale_staged, (old_mtime, old_mtime))

    auto = mgr2.run_auto_cleanup()
    assert auto["deleted_messages"] == 1  # m_20d removed (>14d)
    assert auto["freed_bytes"] == 1000 + 2000 + 400  # m_20d + m_10d att (>7d) + stale staged
    remaining = {m["id"] for m in mgr2._messages}
    assert remaining == {"m_10d", "m_2d"}
    assert not (mgr2._attachments_dir / "m_10d").exists()
    assert (mgr2._attachments_dir / "m_2d").exists()
    assert not stale_staged.exists()


def test_trim_messages_evicts_attachments(tmp_path: Path):
    mgr = _make_mgr(tmp_path)
    mgr._messages = [_make_msg(f"m_{i}", f"t_{i}", days_ago=1) for i in range(MAX_STORED_MESSAGES + 2)]
    _seed_att(mgr, "m_0", "evicted.bin", 1024)
    _seed_att(mgr, "m_1", "evicted2.bin", 1024)
    _seed_att(mgr, "m_2", "kept.bin", 1024)

    freed_files, freed_bytes = mgr._trim_messages_locked()
    assert len(mgr._messages) == MAX_STORED_MESSAGES
    assert freed_files == 2
    assert freed_bytes == 2048
    assert not (mgr._attachments_dir / "m_0").exists()
    assert not (mgr._attachments_dir / "m_1").exists()
    assert (mgr._attachments_dir / "m_2").exists()


def test_assistant_capability_guide_includes_a2a_cleanup():
    assert ASSISTANT_CAP_VERSION >= 20
    guide = _CAPABILITY_DELTAS[20]
    assert "a2a-storage" in guide
    assert "a2a-cleanup" in guide
    assert "a2a-delete-thread" in guide
    assert "a2a-retention" in guide
    assert "--dry-run" in guide
