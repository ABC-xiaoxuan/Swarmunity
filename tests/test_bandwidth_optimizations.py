from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace

from zhongling.assistant_session import AssistantSessionManager
from zhongling.daemon import DaemonRuntime
from zhongling.models import DashboardSnapshot, ManagedRecord, ManagedWorkSnapshot
from zhongling.ui_server import _etag_json_response


class _FakeReq:
    def __init__(self, headers: dict[str, str] | None = None):
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}


def test_etag_json_response_returns_304_when_unchanged():
    payload = {"threads": [{"id": "t1", "body": "hello world" * 100}]}
    r1 = _etag_json_response(_FakeReq(), payload)
    assert r1.status_code == 200
    etag = r1.headers["etag"]
    assert etag.startswith('W/"')
    assert json.loads(r1.body.decode("utf-8")) == payload

    r2 = _etag_json_response(_FakeReq({"if-none-match": etag}), payload)
    assert r2.status_code == 304
    assert r2.body == b""

    r3 = _etag_json_response(_FakeReq({"if-none-match": etag}), {"threads": []})
    assert r3.status_code == 200
    assert r3.headers["etag"] != etag


def test_assistant_get_state_stream_only_omits_history():
    mgr = AssistantSessionManager.__new__(AssistantSessionManager)
    mgr._lock = threading.RLock()
    mgr._messages = [{"id": "m1", "role": "user", "content": "hi"}, {"id": "m2", "role": "assistant", "content": "big" * 500}]
    mgr._streaming_message = {"id": "m3", "role": "assistant", "content": "typing..."}
    mgr._running = True
    mgr._voice_summarizing = False
    mgr._status_detail = "生成中"
    mgr._last_error = None
    mgr._connected = True
    mgr._session_id = "sid-1"
    mgr._codex_thread_id = ""
    mgr._opencode_session_id = ""
    mgr._codex_client = None
    mgr._opencode_client = None
    mgr._used_tokens = 1234
    mgr._context_size = 100000
    mgr._is_acp_alive = lambda: True  # type: ignore[method-assign]
    mgr.get_engine_config = lambda: {  # type: ignore[method-assign]
        "engine": "agy",
        "effective_engine": "agy",
        "codex_model": "",
        "opencode_model": "",
        "available_engines": {"agy": True, "codex": False, "opencode": False},
    }

    full = mgr.get_state(include_messages=True)
    lite = mgr.get_state(include_messages=False)

    assert full["message_count"] == 2
    assert len(full["messages"]) == 2
    assert "messages" not in lite
    assert lite["message_count"] == 2
    assert lite["last_message_id"] == "m2"
    assert lite["streaming_message"]["content"] == "typing..."


def test_daemon_sse_dedup_and_coalescing():
    rt = DaemonRuntime.__new__(DaemonRuntime)
    rt.shutting_down = False
    rt._restoring_awake = True  # skip awake snapshot disk write in test
    rt._broadcast_timer = None
    rt._last_broadcast_mono = 0.0
    rt._last_broadcast_digest = ""
    rt._broadcast_coalesce_sec = 0.05
    q: asyncio.Queue[str] = asyncio.Queue(maxsize=8)
    rt.subscribers = {q}

    wait_val = [10]

    def _build():
        rec = ManagedRecord(work_id="w1", source_type="agy", title="T")
        return DashboardSnapshot(
            generated_at=f"2026-12-24T00:00:{wait_val[0]:02d}Z",
            acp_alive=True,
            counts={},
            projects=["p"],
            items=[ManagedWorkSnapshot(work_id="w1", source_type="agy", title="T", project="p", wait_sec=wait_val[0], memory=rec)],
        )

    rt.build_snapshot = _build  # type: ignore[method-assign]

    # First push goes through
    rt.broadcast_now(force=False)
    assert q.qsize() == 1

    # Second push with only generated_at / wait_sec drift is deduplicated
    wait_val[0] = 11
    rt.broadcast_now(force=False)
    assert q.qsize() == 1

    # Force push always emits
    rt.broadcast_now(force=True)
    assert q.qsize() == 2
