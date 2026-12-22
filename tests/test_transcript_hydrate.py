"""Regression tests for hydrating `<truncated N bytes>` entries from transcript_full.jsonl."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from zhongling import swarm
from zhongling.ui_server import _enrich_agy_messages_with_progress


def test_load_messages_hydrates_truncated_content_from_full_transcript(tmp_path: Path) -> None:
    sid = "test-trunc-session"
    logs = tmp_path / sid / ".system_generated" / "logs"
    logs.mkdir(parents=True, exist_ok=True)

    full_body = "HEAD_REPORT\n\n" + ("| col1 | col2 |\n" * 600) + "\nTAIL_REPORT"
    compact_body = "HEAD_REPORT\n<truncated 10000 bytes>\nTAIL_REPORT"

    compact_rows = [
        {"step_index": 1, "type": "USER_INPUT", "status": "DONE", "created_at": "2026-12-21T00:00:00Z", "content": "请给我完整报告"},
        {"step_index": 2, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": "2026-12-21T00:01:00Z", "content": compact_body, "truncated_fields": ["content"]},
    ]
    full_rows = [
        {"step_index": 1, "type": "USER_INPUT", "status": "DONE", "created_at": "2026-12-21T00:00:00Z", "content": "请给我完整报告"},
        {"step_index": 2, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": "2026-12-21T00:01:00Z", "content": full_body},
    ]
    (logs / "transcript.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in compact_rows), encoding="utf-8")
    (logs / "transcript_full.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in full_rows), encoding="utf-8")

    with patch.object(swarm, "AGY_BRAIN_DIR", tmp_path):
        msgs = swarm.load_messages_from_transcript(sid, limit=20)
        assert len(msgs) == 2
        assert "<truncated " not in msgs[1].text
        assert msgs[1].text == full_body

        # Also verify 3721 enrichment repairs truncated payload coming from an older 3722 daemon
        stale_payload = {
            "memory": {"source_type": "agy"},
            "messages": [
                {"id": "tr-1", "role": "user", "text": "请给我完整报告"},
                {"id": "tr-2", "role": "assistant", "text": compact_body, "progress_logs": []},
            ],
        }
        repaired = _enrich_agy_messages_with_progress(sid, stale_payload)
        assert "<truncated " not in repaired["messages"][1]["text"]
        assert repaired["messages"][1]["text"] == full_body


def test_trailing_wakeup_ack_does_not_demote_final_report_into_progress_logs(tmp_path: Path) -> None:
    sid = "test-progress-split"
    logs = tmp_path / sid / ".system_generated" / "logs"
    logs.mkdir(parents=True, exist_ok=True)

    rows = [
        # Turn 1: pre-tool narration -> tools -> final report -> trailing background task ack (NO tools)
        {"step_index": 1, "type": "USER_INPUT", "status": "DONE", "created_at": "2026-12-22T08:00:00Z", "content": "改文案并发布"},
        {"step_index": 2, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": "2026-12-22T08:00:01Z", "content": "先检查代码并修改。", "tool_calls": [{"name": "edit_file", "args": {"Path": "a.jsx"}}]},
        {"step_index": 3, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": "2026-12-22T08:00:10Z", "content": "已全部改完推送 main，刷新即可生效。"},
        {"step_index": 4, "type": "SYSTEM_MESSAGE", "status": "DONE", "created_at": "2026-12-22T08:00:25Z", "content": "Task finished"},
        {"step_index": 5, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": "2026-12-22T08:00:26Z", "content": "OTA 2026.12.22-1657 已上传完成。"},
        # Turn 2: waiting note (no tools) -> wakeup -> MORE tools -> real final report
        {"step_index": 6, "type": "USER_INPUT", "status": "DONE", "created_at": "2026-12-22T08:01:00Z", "content": "跑单测后提交"},
        {"step_index": 7, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": "2026-12-22T08:01:02Z", "content": "等待单测跑完后继续提交。"},
        {"step_index": 8, "type": "SYSTEM_MESSAGE", "status": "DONE", "created_at": "2026-12-22T08:01:15Z", "content": "pytest passed"},
        {"step_index": 9, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": "2026-12-22T08:01:16Z", "content": "", "tool_calls": [{"name": "run_command", "args": {"CommandLine": "git push"}}]},
        {"step_index": 10, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": "2026-12-22T08:01:20Z", "content": "单测全过，已提交推送！"},
        # Turn 3: short bridge note ("uploading OTA, wait a few seconds") -> wakeup -> NO more tools -> full final report
        {"step_index": 11, "type": "USER_INPUT", "status": "DONE", "created_at": "2026-12-22T08:02:00Z", "content": "修 bug 发版"},
        {"step_index": 12, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": "2026-12-22T08:02:05Z", "content": "正在上传 OTA，稍等几秒完成后统一汇报。"},
        {"step_index": 13, "type": "SYSTEM_MESSAGE", "status": "DONE", "created_at": "2026-12-22T08:02:20Z", "content": "OTA uploaded"},
        {"step_index": 14, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": "2026-12-22T08:02:21Z", "content": "是真 Bug，已经精准定位修掉并热重载 3721 生效（已推 main 并发布 OTA 2026.12.22-1700）：\n\n### 根因\n之前没有区分过程旁白和正式汇报，导致后台唤醒后的尾随确认把正式汇报折叠了。\n\n### 验证\n全量 pytest 77 passed，已实测恢复正常。"},
    ]
    (logs / "transcript.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")

    with patch.object(swarm, "AGY_BRAIN_DIR", tmp_path):
        msgs = swarm.load_messages_from_transcript(sid, limit=20)
        assert len(msgs) == 6
        # Turn 1: pre-tool narration stays in progress_logs; full report + trailing OTA ack stay together in final text!
        asst1 = msgs[1]
        assert asst1.progress_logs == ["先检查代码并修改。"]
        assert "已全部改完推送 main，刷新即可生效。" in asst1.text
        assert "OTA 2026.12.22-1657 已上传完成。" in asst1.text

        # Turn 2: waiting note followed by MORE tool calls properly moves to progress_logs; final report stays clean!
        asst2 = msgs[3]
        assert asst2.progress_logs == ["等待单测跑完后继续提交。"]
        assert asst2.text == "单测全过，已提交推送！"

        # Turn 3: short bridge note followed by wakeup + substantial final report (even with no extra tools) moves bridge to progress_logs!
        asst3 = msgs[5]
        assert asst3.progress_logs == ["正在上传 OTA，稍等几秒完成后统一汇报。"]
        assert asst3.text.startswith("是真 Bug，已经精准定位修掉")
        assert "稍等几秒" not in asst3.text

        # Also verify 3721 enrichment upgrades a live message that already had partial progress_logs from 3722
        live_payload = {
            "memory": {"source_type": "agy"},
            "messages": [
                {"id": "u-3", "role": "user", "text": "修 bug 发版"},
                {
                    "id": "a-live-3",
                    "role": "assistant",
                    "progress_logs": [],
                    "text": "正在上传 OTA，稍等几秒完成后统一汇报。\n\n" + asst3.text,
                },
            ],
        }
        enriched = _enrich_agy_messages_with_progress(sid, live_payload)
        assert enriched["messages"][1]["progress_logs"] == ["正在上传 OTA，稍等几秒完成后统一汇报。"]
        assert enriched["messages"][1]["text"] == asst3.text
