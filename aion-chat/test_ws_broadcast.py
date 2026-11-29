"""WebSocket 并发广播超时隔离与断连清理回归测试。"""

import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

from ws import ConnectionManager


class WebSocketBroadcastIsolationTests(unittest.IsolatedAsyncioTestCase):
    async def test_monitor_alert_respects_device_opt_out_on_legacy_android(self):
        mgr = ConnectionManager()
        browser, android, unknown_native = AsyncMock(), AsyncMock(), AsyncMock()
        browser.headers = {"origin": "http://localhost"}
        android.headers = unknown_native.headers = {}
        for ws in (browser, android, unknown_native):
            await mgr.connect(ws)
        mgr.register_client_id(android, "android-push:fixture")

        alert = {
            "type": "monitor_alert",
            "data": {"content": "测试唤醒提醒", "device_context_enabled": False},
        }
        await mgr.broadcast(alert)
        self.assertEqual(alert, json.loads(browser.send_text.await_args.args[0]))
        android_payload = json.loads(android.send_text.await_args.args[0])
        self.assertEqual("monitor_alert", android_payload["type"])
        self.assertIs(android_payload["data"]["phone_camera_native_capture"], True)
        self.assertIs(android_payload["data"]["device_context_enabled"], False)
        self.assertNotIn("phone_camera_native_capture", alert["data"])
        unknown_native.send_text.assert_not_awaited()

        for ws in (browser, android, unknown_native):
            ws.send_text.reset_mock()
        default_alert = {"type": "monitor_alert", "data": {"content": "原有监控提醒"}}
        await mgr.broadcast(default_alert)
        for ws in (browser, android, unknown_native):
            self.assertEqual(default_alert, json.loads(ws.send_text.await_args.args[0]))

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
        self.assertGreaterEqual(phone_ws.close.await_count, 1)

    async def test_eviction_closes_socket_with_bounded_timeout_and_stops_ping_pong_loop(self):
        import main
        from fastapi import WebSocketDisconnect

        async def hang_forever(*_args, **_kwargs):
            await asyncio.Future()

        mgr = ConnectionManager()
        mgr._send_timeout = 0.05
        mgr._close_timeout = 0.05

        stalled_ws = AsyncMock()
        healthy_ws = AsyncMock()
        stalled_ws.send_text.side_effect = hang_forever
        stalled_ws.close.side_effect = hang_forever  # close 本身也卡死时须有超时上限
        healthy_delivered = asyncio.Event()

        async def fast_send(_m: str):
            healthy_delivered.set()

        healthy_ws.send_text.side_effect = fast_send

        await mgr.connect(stalled_ws)
        await mgr.connect(healthy_ws)

        await asyncio.wait_for(mgr.broadcast({"type": "ping_check", "data": {}}), timeout=0.4)
        await asyncio.wait_for(healthy_delivered.wait(), timeout=0.1)
        # 重复逐出幂等，且 close() 只发起一次并被后台任务有界超时收尾
        mgr.evict(stalled_ws)
        self.assertEqual(stalled_ws.close.call_count, 1)
        await asyncio.sleep(0.08)
        self.assertEqual(stalled_ws.close.call_count, 1)
        self.assertNotIn(stalled_ws, mgr._closing)

        # 验证 websocket_endpoint：一旦连接先在发送/广播路径被逐出，再收到 ping 绝不回 pong 且退出循环
        evicted_ws = AsyncMock()
        evicted_ws.send_text.side_effect = hang_forever
        ep_mgr = ConnectionManager()
        ep_mgr._send_timeout = 0.04
        ep_mgr._close_timeout = 0.04

        ready = asyncio.Event()

        async def fake_receive_after_evict():
            ready.set()
            await asyncio.sleep(0.08)
            return json.dumps({"type": "ping"})

        evicted_ws.receive_text.side_effect = fake_receive_after_evict
        with patch.object(main, "manager", ep_mgr):
            ep_task = asyncio.create_task(main.websocket_endpoint(evicted_ws))
            await asyncio.wait_for(ready.wait(), timeout=1.0)
            ep_mgr.register_client_id(evicted_ws, "c_evict")
            ok_send = await ep_mgr.send_to_client("c_evict", {"type": "unit_ping", "data": {}})
            self.assertFalse(ok_send)
            self.assertNotIn(evicted_ws, ep_mgr.active)
            evicted_ws.send_text.reset_mock()
            await asyncio.wait_for(ep_task, timeout=1.0)
        self.assertNotIn(evicted_ws, ep_mgr.active)
        self.assertEqual(evicted_ws.send_text.call_count, 0)
        self.assertGreaterEqual(evicted_ws.close.call_count, 1)

        # 以及 pong 发送自身卡死时也主动逐出并退出循环
        pong_hang_ws = AsyncMock()
        pong_hang_ws.send_text.side_effect = hang_forever
        pong_mgr = ConnectionManager()
        pong_mgr._send_timeout = 0.04
        pong_mgr._close_timeout = 0.04
        ping_sent = asyncio.Event()

        async def fake_receive_pong_hang():
            if not ping_sent.is_set():
                ping_sent.set()
                return json.dumps({"type": "ping"})
            await asyncio.sleep(0.1)
            raise WebSocketDisconnect(code=1000)

        pong_hang_ws.receive_text.side_effect = fake_receive_pong_hang
        with patch.object(main, "manager", pong_mgr):
            await asyncio.wait_for(main.websocket_endpoint(pong_hang_ws), timeout=0.5)
        self.assertNotIn(pong_hang_ws, pong_mgr.active)
        self.assertEqual(pong_hang_ws.close.call_count, 1)

    async def test_eviction_interrupts_blocked_receive_even_when_close_times_out_and_stays_idempotent(self):
        import main

        async def hang_forever(*_args, **_kwargs):
            await asyncio.Future()

        mgr = ConnectionManager()
        mgr._send_timeout = 0.03
        mgr._close_timeout = 0.03

        stalled_ws = AsyncMock()
        stalled_ws.send_text.side_effect = hang_forever
        stalled_ws.close.side_effect = hang_forever
        entered_rx = asyncio.Event()

        async def blocked_receive():
            entered_rx.set()
            await asyncio.Future()

        stalled_ws.receive_text.side_effect = blocked_receive

        healthy_ws = AsyncMock()
        healthy_received = asyncio.Event()

        async def healthy_send(_msg: str):
            healthy_received.set()

        healthy_ws.send_text.side_effect = healthy_send
        await mgr.connect(healthy_ws)
        mgr.register_client_id(healthy_ws, "healthy")

        with patch.object(main, "manager", mgr):
            ep_task = asyncio.create_task(main.websocket_endpoint(stalled_ws))
            await asyncio.wait_for(entered_rx.wait(), timeout=1.0)
            mgr.register_client_id(stalled_ws, "stalled")

            # 客户端既发送超时、close 也卡死、且永远不再发送下一帧：接收协程必须在限定时间内自动退出
            sent_ok = await mgr.send_to_client("stalled", {"type": "ping_probe"})
            self.assertFalse(sent_ok)
            await asyncio.wait_for(ep_task, timeout=0.35)

        # 等待 close 超时收尾并再次调用 evict/disconnect 验证幂等（close 只执行一次）
        await asyncio.sleep(0.06)
        mgr.evict(stalled_ws)
        mgr.disconnect(stalled_ws)
        self.assertEqual(stalled_ws.close.call_count, 1)
        self.assertFalse(mgr._close_tasks)
        self.assertNotIn(stalled_ws, mgr.active)

        # 健康连接仍可正常接收广播
        await mgr.broadcast({"type": "still_alive", "data": {"ok": True}})
        self.assertTrue(healthy_received.is_set())
        self.assertIn(healthy_ws, mgr.active)


if __name__ == "__main__":
    unittest.main()
