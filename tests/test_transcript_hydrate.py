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
