"""WebSocket 并发广播超时隔离与断连清理回归测试。"""

import asyncio
import json
import unittest
from unittest.mock import AsyncMock

from ws import ConnectionManager


class WebSocketBroadcastIsolationTests(unittest.IsolatedAsyncioTestCase):
    async def test_broadcast_is_concurrent_and_evicts_stalled_socket_cleanly(self):
        mgr = ConnectionManager()
        mgr._send_timeout = 0.30

        slow_ws = AsyncMock()
        fast_ws = AsyncMock()
        slow_entered = asyncio.Event()
        release_slow = asyncio.Event()
        fast_delivered = asyncio.Event()

        async def slow_send(_msg: str):
            slow_entered.set()
            await release_slow.wait()

        async def fast_send(_msg: str):
            fast_delivered.set()

        slow_ws.send_text.side_effect = slow_send
        fast_ws.send_text.side_effect = fast_send

        await mgr.connect(slow_ws)
        mgr.register_client_id(slow_ws, "phone-stalled")
        mgr.set_tts_state(slow_ws, True, "voice-a", active_at=10)
        mgr.set_pet_state(slow_ws, True)

        await mgr.connect(fast_ws)
        mgr.register_client_id(fast_ws, "desktop-ok")

        task = asyncio.create_task(mgr.broadcast({"type": "unit_ping", "data": {"n": 1}}))
        # 先确认 slow_ws 已阻塞在 send_text 里，再断言健康端能在超时（0.30s）前立刻并发收到消息
        await asyncio.wait_for(slow_entered.wait(), timeout=2.0)
        await asyncio.wait_for(fast_delivered.wait(), timeout=0.10)
        await asyncio.wait_for(task, timeout=1.0)

        release_slow.set()
        self.assertEqual(fast_ws.send_text.await_count, 1)
        payload = json.loads(fast_ws.send_text.call_args.args[0])
        self.assertEqual(payload["type"], "unit_ping")

        self.assertNotIn(slow_ws, mgr.active)
        self.assertNotIn(slow_ws, mgr.tts_clients)
        self.assertNotIn(slow_ws, mgr.client_ids)
        self.assertNotIn(slow_ws, mgr.pet_clients)
        self.assertFalse(mgr.has_active_pet())
        self.assertFalse(mgr.any_tts_enabled())
        self.assertIn(fast_ws, mgr.active)

    async def test_send_to_client_handles_timeout_and_concurrent_delivery(self):
        mgr = ConnectionManager()
        mgr._send_timeout = 0.08

        dead_ws = AsyncMock()
        live_ws = AsyncMock()
        live_delivered = asyncio.Event()

        async def hang(_msg: str):
            await asyncio.Future()

        async def deliver(_msg: str):
            live_delivered.set()

        dead_ws.send_text.side_effect = hang
        live_ws.send_text.side_effect = deliver

        await mgr.connect(dead_ws)
        await mgr.connect(live_ws)
        mgr.register_client_id(dead_ws, "shared-client")
        mgr.register_client_id(live_ws, "shared-client")
        mgr.set_pet_state(dead_ws, True)

        ok = await mgr.send_to_client("shared-client", {"type": "unit_ping", "data": {"ok": True}})
        self.assertTrue(ok)
        self.assertTrue(live_delivered.is_set())
        self.assertNotIn(dead_ws, mgr.active)
        self.assertNotIn(dead_ws, mgr.client_ids)
        self.assertNotIn(dead_ws, mgr.pet_clients)
        self.assertIn(live_ws, mgr.active)

        # 全失效后返回 False
        live_ws.send_text.side_effect = RuntimeError("closed")
        ok_after = await mgr.send_to_client("shared-client", {"type": "unit_ping", "data": {"ok": False}})
        self.assertFalse(ok_after)
        self.assertNotIn(live_ws, mgr.client_ids)

    async def test_send_tts_event_timeout_evicts_stalled_phone_and_fails_over(self):
        mgr = ConnectionManager()
        mgr._send_timeout = 0.06

        phone_ws = AsyncMock()
        desktop_ws = AsyncMock()

        async def hang(_msg: str):
            await asyncio.Future()

        phone_ws.send_text.side_effect = hang

        await mgr.connect(phone_ws)
        mgr.register_client_id(phone_ws, "phone")
        mgr.set_tts_state(phone_ws, True, "v1", active_at=30)
        mgr.set_pet_state(phone_ws, True)

        await mgr.connect(desktop_ws)
        mgr.register_client_id(desktop_ws, "desktop")
        mgr.set_tts_state(desktop_ws, True, "v1", active_at=10)

        sent_payload = await mgr.send_tts_event({"type": "tts_chunk", "data": {"msg_id": "m1", "seq": 0}})
        self.assertIsNotNone(sent_payload)
        self.assertEqual(sent_payload["data"]["target_client_id"], "desktop")
        self.assertEqual(desktop_ws.send_text.await_count, 1)
        self.assertNotIn(phone_ws, mgr.active)
        self.assertNotIn(phone_ws, mgr.tts_clients)
        self.assertNotIn(phone_ws, mgr.client_ids)
        self.assertNotIn(phone_ws, mgr.pet_clients)


if __name__ == "__main__":
    unittest.main()
