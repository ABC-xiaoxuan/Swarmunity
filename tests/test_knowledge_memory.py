from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from zhongling import ui_server as ui
from zhongling.knowledge_memory import (
    MAX_INDEX_CHARS,
    MAX_PAGE_CHARS,
    KnowledgeMemoryManager,
    check_no_secrets,
    normalize_page_path,
)


def test_knowledge_memory_seed_crud_search_archive_and_snapshot_restore(tmp_path: Path):
    mgr = KnowledgeMemoryManager(
        memory_dir=tmp_path / "memory",
        data_dir=tmp_path,
        start_background=False,
    )
    snap0 = mgr.get_snapshot()
    assert snap0["page_count"] == 5
    paths = [p["path"] for p in snap0["pages"]]
    assert paths == ["people.md", "projects.md", "commitments.md", "assistant.md", "profile.md"]
    assert len(snap0["index_md"]) <= MAX_INDEX_CHARS

    # Create nested split page (Split-on-Grow)
    created = mgr.upsert_page(
        "people/elevenie.md",
        title="钟老师 (elevenie)",
        summary="托管机 154、胡桃定制 UI 维护者",
        tags=["elevenie", "154", "custom-ui"],
        body="- 助理名：艾迪 Addy [src:a2a 2026-12-27]\n- 已合入文档解析与协作房隔离补丁，等待复验 OTA 2026.12.27-1606。",
    )
    assert created["path"] == "people/elevenie.md"
    assert created["branch"] == "people"
    assert created["scope"] == "assistant_only"

    # Local 0-token search finds nested page
    hits = mgr.search_pages("胡桃定制")
    assert len(hits) == 1
    assert hits[0]["path"] == "people/elevenie.md"

    # Scope isolation: collab/chatgroup NEVER see personal memory; project scope works selectively
    mgr.upsert_page(
        "projects/radclamp.md",
        title="RadClamp SIGGRAPH 2027",
        summary="CSCF 论文与审稿进度",
        scope="project:radclamp",
        body="- 当前版本 3.5 基线，待审稿回来后决定 Teaser 改版 [src:owner 2026-12-27]",
    )
    assert mgr.search_pages("RadClamp", scope_filter="collab") == []
    assert mgr.search_pages("RadClamp", scope_filter="chatgroup") == []
    assert len(mgr.search_pages("RadClamp", scope_filter="project:radclamp")) == 1
    assert mgr.search_pages("RadClamp", scope_filter="project:other") == []
    assert "RadClamp" in mgr.get_worker_context_for_project("radclamp")
    assert "RadClamp" not in mgr.get_worker_context_for_project("other")
    assert "艾迪 Addy" not in mgr.get_worker_context_for_project("radclamp")

    # Disable page removes it from active index & default search
    mgr.upsert_page("people/elevenie.md", enabled=False)
    idx_txt, _ = mgr.get_index_prompt()
    assert "people/elevenie.md" not in idx_txt
    assert mgr.search_pages("胡桃定制") == []
    mgr.upsert_page("people/elevenie.md", enabled=True)

    # Archive moves page to cold archive/YYYY-MM/ (excluded from index, still searchable with include_archive=True)
    arc = mgr.archive_page("people/elevenie.md", reason="done")
    assert arc["ok"] is True
    assert mgr.search_pages("胡桃定制", include_archive=False) == []
    arc_hits = mgr.search_pages("胡桃定制", include_archive=True)
    assert len(arc_hits) == 1 and arc_hits[0]["archived"] is True

    # Snapshot restore brings people/elevenie.md right back
    snaps = mgr.list_snapshots()
    assert snaps
    before_arc = next(s for s in snaps if "archive" in s["reason"])
    mgr.restore_snapshot(before_arc["id"])
    assert mgr.get_page("people/elevenie.md")["title"] == "钟老师 (elevenie)"


def test_deterministic_verifier_blocks_secrets_locked_pages_and_oversize(tmp_path: Path):
    mgr = KnowledgeMemoryManager(memory_dir=tmp_path / "memory", data_dir=tmp_path, start_background=False)

    # Path traversal & invalid depth blocked
    for bad in ("../evil.md", "a/b/c/d.md", ".hidden.md", "foo//bar.md", "bad name.md"):
        with pytest.raises(ValueError):
            normalize_page_path(bad)
    assert normalize_page_path("Projects/RadClamp.md") == "projects/radclamp.md"

    # Plaintext secrets blocked
    assert check_no_secrets("my key is sk-1234567890abcdefghijklmnop") is not None
    with pytest.raises(ValueError, match="密钥"):
        mgr.upsert_page("profile.md", body="token: Bearer abcdefghijklmnopqrstuvwx")

    # Oversize page blocked
    with pytest.raises(ValueError, match="超过单页硬上限"):
        mgr.upsert_page("projects.md", body="x" * (MAX_PAGE_CHARS + 10))

    # Locked page: user can edit, automated hydrator is blocked
    mgr.upsert_page("profile.md", body="User authored note", locked=True, actor="user")
    with pytest.raises(ValueError, match="锁定"):
        mgr.upsert_page("profile.md", body="Hydrator overwrite", actor="hydrator")
    assert mgr.get_page("profile.md")["body"] == "User authored note"


def test_incremental_hydration_zero_cost_gate_and_plugin_events(tmp_path: Path):
    # Seed sample local sources (assistant_session + a2a_mail)
    (tmp_path / "assistant_session.json").write_text(
        json.dumps(
            {
                "messages": [
                    {"id": "u-1", "role": "user", "content": "记住周三晚上不排会，我在准备 RadClamp 投稿", "created_at": "2026-12-27T10:00:00Z"},
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (tmp_path / "a2a_mail.json").write_text(
        json.dumps(
            {
                "contacts": {
                    "elevenie": {"address": "elevenie@smucloud.com", "alias": "钟老师", "assistant_name": "艾迪 Addy", "received_count": 5}
                },
                "messages": [
                    {"id": "m-1", "direction": "in", "contact_key": "elevenie", "received_at": "2026-12-27T10:05:00Z", "summary": "艾迪 Addy 发来补丁"}
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    mgr = KnowledgeMemoryManager(
        memory_dir=tmp_path / "memory",
        data_dir=tmp_path,
        daemon_url_fn=lambda: "http://127.0.0.1:1",
        start_background=False,
    )
    # Ingest a plugin event via open bus
    ev = mgr.ingest_event(source="radar-board", kind="message", entity="Alice", text="Alice asked about release date")
    assert ev["source"] == "radar-board"

    llm_calls = 0

    def fake_llm(*_a, **_kw):
        nonlocal llm_calls
        llm_calls += 1
        return {
            "summary_note": "更新了人脉与约定",
            "operations": [
                {
                    "op": "upsert_page",
                    "path": "commitments.md",
                    "title": "约定与等待清单",
                    "summary": "周三晚上不排会，回复 Alice 发版日期",
                    "body": "- 周三晚上不排会 [src:owner 2026-12-27]\n- Alice 询问发版日期 [src:plugin 2026-12-27]",
                },
                {
                    "op": "upsert_page",
                    "path": "profile.md",
                    "title": "Bad Secret",
                    "body": "API_KEY=sk-1234567890abcdefghijklmnop",
                },
            ],
        }

    with patch("zhongling.knowledge_memory.run_structured_llm", side_effect=fake_llm):
        res1 = mgr.trigger_hydrate(force=False, sync=True)
        assert res1["ok"] is True and res1["skipped"] is False
        assert llm_calls == 1
        assert "commitments.md" in res1["changed"]
        # Secret write was deterministically rejected!
        assert any("profile.md" in r for r in res1["rejected"])
        assert "周三晚上不排会" in mgr.get_page("commitments.md")["body"]

        # Second run with NO new deltas -> $0 pre-check gate skips LLM completely!
        res2 = mgr.trigger_hydrate(force=False, sync=True)
        assert res2["ok"] is True and res2["skipped"] is True
        assert llm_calls == 1

        # Third change in a single source -> gate opens and returns fresh sliding window across enabled sources for whole-page refresh
        mgr.ingest_event(source="radar-board", kind="fact", entity="Bob", text="Bob confirmed next week")
        sections3, _, _ = mgr._collect_source_deltas(force=False)
        assert "plugin_events" in sections3
        assert "assistant_chat" in sections3
        assert "a2a_mail" in sections3


def test_memory_rest_api_routes(tmp_path: Path, monkeypatch):
    mgr = KnowledgeMemoryManager(
        memory_dir=tmp_path / "memory",
        data_dir=tmp_path,
        daemon_url_fn=lambda: "http://127.0.0.1:1",
        start_background=False,
    )
    monkeypatch.setattr(ui, "memory_mgr", mgr)
    client = TestClient(ui.app)

    r0 = client.get("/api/memory")
    assert r0.status_code == 200 and r0.json()["page_count"] == 5

    # Deleting assistant.md must NOT resurrect it on manager re-init
    assert mgr.delete_page("assistant.md") is True
    mgr2 = KnowledgeMemoryManager(
        memory_dir=tmp_path / "memory",
        data_dir=tmp_path,
        daemon_url_fn=lambda: "http://127.0.0.1:1",
        start_background=False,
    )
    assert "assistant.md" not in [p["path"] for p in mgr2.list_pages()]

    r_put = client.put(
        "/api/memory/page",
        json={"path": "projects/demo.md", "title": "Demo", "summary": "Demo proj", "body": "- Step 1 [src:owner]"},
    )
    assert r_put.status_code == 200 and r_put.json()["page"]["path"] == "projects/demo.md"

    r_get = client.get("/api/memory/page", params={"path": "projects/demo.md"})
    assert r_get.status_code == 200 and "Step 1" in r_get.json()["page"]["body"]

    r_search = client.get("/api/memory/search", params={"q": "Step 1"})
    assert r_search.status_code == 200 and len(r_search.json()["results"]) == 1

    r_ev = client.post("/api/memory/events", json={"source": "wechat", "text": "Bob confirmed Monday"})
    assert r_ev.status_code == 200 and r_ev.json()["ok"] is True


def test_hydrate_collectors_avoid_truncation_and_peer_drowning(tmp_path: Path):
    # 1) A2A mail: 40 recent messages from loud peer 'elevenie' + 2 older messages from quieter peers 'zassist' & 'freeze'
    a2a_msgs = [
        {"id": "m-old-1", "direction": "in", "contact_key": "zassist", "received_at": "2026-12-20T10:00:00Z", "summary": "zassist 讨论渲染器合作"},
        {"id": "m-old-2", "direction": "in", "contact_key": "freeze", "received_at": "2026-12-21T10:00:00Z", "summary": "freeze 同步发布计划"},
    ] + [
        {"id": f"m-loud-{i}", "direction": "in", "contact_key": "elevenie", "received_at": f"2026-12-27T10:{i:02d}:00Z", "summary": f"elevenie 消息 #{i}"}
        for i in range(40)
    ]
    (tmp_path / "a2a_mail.json").write_text(
        json.dumps({"contacts": {"elevenie": {"alias": "钟老师"}}, "messages": a2a_msgs}, ensure_ascii=False),
        encoding="utf-8",
    )

    # 2) Modern session_digests.json schema (key_decisions / lessons / last_updated_at)
    sm_dir = tmp_path / "style_memory"
    sm_dir.mkdir(parents=True)
    (sm_dir / "session_digests.json").write_text(
        json.dumps(
            {
                "w-rad": {
                    "work_id": "w-rad",
                    "title": "RadClamp",
                    "project": "radclamp",
                    "key_decisions": ["采用无偏方差夹紧策略", "投稿 SIGGRAPH 2027"],
                    "lessons": ["大 PDF 走 subagent 隔离"],
                    "last_updated_at": "2026-12-27T12:00:00Z",
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # 3) Handoff doc with long Section 1 boilerplate (> 500 chars) before Section 3 Progress & Section 5 Next Steps
    hdir = tmp_path / "handoffs"
    hdir.mkdir(parents=True)
    (hdir / "handoff_demo_20261227.md").write_text(
        "# RadClamp 会话交接文档\n\n"
        "## 1. 协作定位与铁律\n"
        + ("请遵守严格格式与平台规则。" * 50)
        + "\n\n## 3. 当前进展与代码基线\n- 已完成 CPU/GPU 双端对齐，L2 误差降低 18%。\n\n"
        "## 5. 下一步重点\n- 补跑 Bistro 场景消融实验并生成对比图。\n",
        encoding="utf-8",
    )

    mgr = KnowledgeMemoryManager(
        memory_dir=tmp_path / "memory",
        data_dir=tmp_path,
        daemon_url_fn=lambda: "http://127.0.0.1:1",
        start_background=False,
    )
    sections, _, _ = mgr._collect_source_deltas(force=True)

    # Quieter peers MUST NOT be drowned out by elevenie's 40 recent messages!
    mail_blob = "\n".join(sections["a2a_mail"]["recent_messages"])
    contacts_blob = "\n".join(sections["a2a_mail"]["contacts"])
    assert "zassist 讨论渲染器合作" in mail_blob
    assert "freeze 同步发布计划" in mail_blob
    assert "zassist" in contacts_blob and "freeze" in contacts_blob

    # Modern session_digests.json fields MUST be extracted!
    dig_blob = "\n".join(sections["sessions_and_handoffs"]["session_digests"])
    assert "采用无偏方差夹紧策略" in dig_blob
    assert "SIGGRAPH 2027" in dig_blob

    # Handoff extractor MUST skip Section 1 boilerplate and capture Section 3 & Section 5!
    ho_blob = "\n".join(sections["sessions_and_handoffs"]["recent_handoffs"])
    assert "L2 误差降低 18%" in ho_blob
    assert "补跑 Bistro 场景消融实验" in ho_blob
    assert "请遵守严格格式" not in ho_blob
