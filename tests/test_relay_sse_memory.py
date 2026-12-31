"""Tests for Relay SSE queue cleanup on reconnect and per-stream byte cap."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import zhongling.relay as relay_mod


def test_bounded_sse_queue_enforces_byte_and_item_caps():
    async def _run():
        q = relay_mod._BoundedSSEQueue(max_items=32, max_bytes=1024)
        # Push 10 x 256-byte chunks -> only newest 4 (1024 bytes) should remain
        for i in range(10):
            payload = f"{i:02d}" + ("x" * 254)
            assert q.put_chunk(payload) is True
        assert q.qsize() == 4
        assert q.total_bytes == 1024

        # Single chunk larger than max_bytes must be rejected without exceeding cap
        assert q.put_chunk("y" * 2048) is False
        assert q.total_bytes <= 1024

        got = [await q.get(timeout=0.1) for _ in range(4)]
        assert [g[:2] for g in got] == ["06", "07", "08", "09"]
        assert q.total_bytes == 0

        # put_eof drains remaining chunks then signals None; clear() drops immediately
        q.put_chunk("a" * 512)
        assert q.total_bytes == 512
        q.put_eof()
        assert await q.get(timeout=0.1) == "a" * 512
        assert q.total_bytes == 0
        assert await q.get(timeout=0.1) is None

        q2 = relay_mod._BoundedSSEQueue(max_items=32, max_bytes=1024)
        q2.put_chunk("b" * 512)
        assert q2.total_bytes == 512
        q2.clear()
        assert q2.total_bytes == 0
        assert q2.qsize() == 0
        assert await q2.get(timeout=0.1) is None

    asyncio.run(_run())


class _FakeTunnel:
    def __init__(self, *, fail_opens: int = 0) -> None:
        self.sse_queues: dict[str, relay_mod._BoundedSSEQueue] = {}
        self.sent: list[dict[str, Any]] = []
        self._fail_opens = fail_opens

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.sent.append(dict(payload))
        if payload.get("type") == "sse_open" and self._fail_opens > 0:
            self._fail_opens -= 1
            raise RuntimeError("ws write failed")


def test_stream_relayed_sse_cleans_old_stream_ids_on_reconnect_and_open_failure(monkeypatch):
    async def _run():
        nid = "test-sse-node"
        t1 = _FakeTunnel(fail_opens=1)
        t2 = _FakeTunnel()
        monkeypatch.setattr(relay_mod, "_require_authed_node", lambda _req: nid)
        orig_tunnels = dict(relay_mod.relay_state.tunnels)
        relay_mod.relay_state.tunnels[nid] = t1  # type: ignore[assignment]

        # Speed up retry sleep inside _stream_relayed_sse
        real_sleep = asyncio.sleep
        monkeypatch.setattr(relay_mod.asyncio, "sleep", lambda _sec: real_sleep(0))

        disconnected = False

        class _FakeReq:
            url = SimpleNamespace(query="")

            async def is_disconnected(self) -> bool:
                return disconnected

        try:
            resp = await relay_mod._stream_relayed_sse(_FakeReq(), upstream_path="/api/e2ee/events")  # type: ignore[arg-type]
            ait = resp.body_iterator.__aiter__()

            async def _driver():
                # Wait for 1st failed sse_open (must NOT leak) and 2nd succeeded sse_open
                for _ in range(50):
                    if len(t1.sent) >= 2 and len(t1.sse_queues) == 1:
                        break
                    await real_sleep(0.01)
                assert len(t1.sse_queues) == 1
                sid1 = next(iter(t1.sse_queues))
                q1 = t1.sse_queues[sid1]
                q1.put_chunk("data: first\n\n")
                # Trigger sse_end -> forces reconnect on same tunnel
                q1.put_eof()

                # Wait for reconnect with new stream_id; old sid1 must already be evicted
                for _ in range(50):
                    if len(t1.sse_queues) == 1 and sid1 not in t1.sse_queues:
                        break
                    await real_sleep(0.01)
                assert sid1 not in t1.sse_queues
                assert len(t1.sse_queues) == 1
                sid2 = next(iter(t1.sse_queues))

                # Swap active tunnel to t2 and end sid2 -> t1 must end up completely empty
                relay_mod.relay_state.tunnels[nid] = t2  # type: ignore[assignment]
                t1.sse_queues[sid2].put_eof()

                for _ in range(50):
                    if len(t2.sse_queues) == 1:
                        break
                    await real_sleep(0.01)
                assert len(t1.sse_queues) == 0
                assert len(t2.sse_queues) == 1
                sid3 = next(iter(t2.sse_queues))
                t2.sse_queues[sid3].put_chunk("data: second\n\n")

            driver_task = asyncio.create_task(_driver())
            c1 = await asyncio.wait_for(ait.__anext__(), timeout=2.0)
            c2 = await asyncio.wait_for(ait.__anext__(), timeout=2.0)
            await driver_task
            assert c1 == "data: first\n\n"
            assert c2 == "data: second\n\n"

            disconnected = True
            await resp.body_iterator.aclose()
            assert len(t1.sse_queues) == 0
            assert len(t2.sse_queues) == 0
        finally:
            relay_mod.relay_state.tunnels.clear()
            relay_mod.relay_state.tunnels.update(orig_tunnels)

    asyncio.run(_run())
